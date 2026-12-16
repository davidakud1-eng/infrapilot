"""Check the onboarding handoff offline with sample infrastructure outputs."""

import io
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

import hcl2
import yaml
from lark.exceptions import LarkError

from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.github_publish import PIPELINE_PATH, published_jenkins_defaults
from infrapilot.onboarding import bundle

REQUIRED_PARAMETERS = {"GIT_COMMIT", "INFRAPILOT_RUN_ID"}
DEFAULTS = "roles/jenkins/defaults/main.yml"
JOB_TEMPLATE = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
HOSTS = (
    ("jenkins", "jenkins-controller", "jenkins_controller"),
    ("build_agents", "build-agent", "build_agent"),
    ("platform_ops", "platform-ops", "platform_ops"),
)


class MissingCheckout(ValueError):
    """A pinned source has to be made available to the local API."""


def git_read(checkout, *arguments):
    return subprocess.run(
        ["git", "-C", str(checkout), *arguments], check=True, capture_output=True, timeout=10,
    ).stdout


def reader(archive, component, source):
    if source is None:
        return lambda path: archive.read(f"{component}/{path}").decode("utf-8")
    root = os.environ.get("INFRAPILOT_ONBOARDING_TEMPLATES")
    name = source.repository.split("/")[1]
    checkout = Path(root) / name if root else None
    expected = source.repository.lower().removesuffix(".git")
    try:
        if checkout is None or not checkout.is_dir():
            raise OSError("Checkout directory missing")
        remote = git_read(checkout, "config", "--local", "--get", "remote.origin.url").decode().strip().lower()
        github_origin = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^?#]+)", remote)
        if github_origin is None or github_origin[1].removesuffix(".git") != expected:
            raise OSError("Checkout origin differs from selected repository")
        if git_read(checkout, "cat-file", "-t", source.commit).strip() != b"commit":
            raise OSError("Revision is not a commit")
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        raise MissingCheckout(
            f"Place a local checkout of {source.repository} named {name} in the templates directory and fetch the selected commit."
        ) from error

    def read(path):
        repo_path = str(PurePosixPath(source.directory) / path)
        try:
            return git_read(checkout, "show", f"{source.commit}:{repo_path}").decode("utf-8")
        except subprocess.CalledProcessError as error:
            raise KeyError(path) from error

    return read


def check_terraform(read):
    outputs = hcl2.loads(read("outputs.tf")).get("output", [])
    spec = next((entry["infrapilot_bootstrap"] for entry in outputs if "infrapilot_bootstrap" in entry), {})
    value = spec.get("value")
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not {"aws_region", "hosts", "eks"} <= value.keys():
        raise ValueError("outputs.tf must declare the version 1 infrapilot_bootstrap output with region, hosts, and EKS details.")
    hosts = value["hosts"]
    if not isinstance(hosts, dict) or any(
        not isinstance(hosts.get(role), dict) or not {"public_ip", "private_ip"} <= hosts[role].keys()
        for _, _, role in HOSTS
    ):
        raise ValueError("The output must include public and private IPs for the Jenkins controller, build agent, and Platform Ops.")
    eks = value["eks"]
    if not ((isinstance(eks, dict) and "cluster_name" in eks)
            or (isinstance(eks, str) and re.search(r"\bcluster_name\b", eks))):
        raise ValueError("The EKS output must supply a cluster name.")
    variables = hcl2.loads(read("variables.tf")).get("variable", [])
    if not any("enable_eks_runtime" in entry for entry in variables):
        raise ValueError("variables.tf must declare enable_eks_runtime for the bootstrap command.")
    return "Found the bootstrap output shape and EKS switch."


def fixture_variables():
    fixture = {
        "schema_version": 1, "aws_region": "us-east-2", "eks": {"cluster_name": "validation-fixture"},
        "hosts": {
            role: {"public_ip": f"198.51.100.{offset}", "private_ip": f"10.20.1.{offset}"}
            for offset, (_, _, role) in enumerate(HOSTS, start=11)
        },
    }
    with TemporaryDirectory(prefix="infrapilot-validation-") as directory:
        path = Path(directory) / "terraform-output.json"
        path.write_text(json.dumps(fixture), encoding="utf-8")
        return json.loads(render_inventory_vars(path, require_eks=True))


def yaml_mapping(source):
    result = yaml.safe_load(source)
    if not isinstance(result, dict):
        raise ValueError("Expected a YAML mapping.")
    return result


def check_ansible(read):
    read("ansible.cfg")
    plays = yaml.safe_load(read("playbooks/site.yml"))
    if not isinstance(plays, list) or not plays:
        raise ValueError("playbooks/site.yml must contain the bootstrap plays.")
    variables = fixture_variables()
    hosts = {}
    for profile, address_type in (("dev", "public"), ("prod", "private")):
        groups = yaml_mapping(read(f"inventory/hosts-{profile}.yml"))["all"]["children"]
        hosts[profile] = {}
        for group, alias, role in HOSTS:
            target = groups[group]["hosts"][alias]
            addresses = {}
            for field, suffix in (("ansible_host", f"{address_type}_ip"), ("private_ip", "private_ip")):
                reference = re.fullmatch(r"\s*{{\s*([a-z_]+)\s*}}\s*", str(target.get(field, "")))
                if reference is None or reference[1] != f"{role}_{suffix}":
                    raise ValueError(f"Inventory {profile} must bind {alias} {field} to {role}_{suffix}.")
                addresses[field] = variables[reference[1]]
            if profile == "prod" and role == "platform_ops" and target.get("ansible_connection") != "local":
                raise ValueError("Production inventory must configure Platform Ops locally.")
            hosts[profile][alias] = addresses
    return "Sample IPs reached all three hosts in the initial and production inventories.", hosts


def check_jenkins(read, pipeline, request, target):
    defaults = read(DEFAULTS)
    if target == "github" and request.existing_ansible is None:
        defaults = published_jenkins_defaults(defaults.encode()).decode()
    config = yaml_mapping(defaults)
    job = request.existing_ansible.jenkins_job if request.existing_ansible else request.name
    jobs = config.get("jenkins_pipeline_jobs", [])
    selected = next((item for item in jobs if item.get("name") == job), {})
    app_repository = str(selected.get("repository_url", "")).removesuffix(".git")
    if app_repository.lower() != f"https://github.com/{request.repository}".lower():
        raise ValueError(f"Jenkins job {job} must point to the selected app repository.")
    path = PIPELINE_PATH if target == "github" else "Jenkinsfile"
    if config.get("jenkins_pipeline_script_path") != path:
        raise ValueError(f"Jenkins job {job} must use {path} for this target.")
    if selected.get("infrapilot_parameters") is not True:
        raise ValueError(f"Jenkins job {job} must enable infrapilot_parameters.")
    # Inspect the declared XML without evaluating the source repository's Jinja.
    xml = ElementTree.fromstring(re.sub(r"(?m)^\s*{%[^\n]+%}\s*$", "", read(JOB_TEMPLATE)))
    parameters = {
        node.findtext("name")
        for node in xml.findall(".//hudson.model.ParametersDefinitionProperty/parameterDefinitions/*")
    }
    declared = set(re.findall(r"(?m)^\s*string\(name: '([A-Z_]+)'", pipeline))
    if not REQUIRED_PARAMETERS <= parameters or not REQUIRED_PARAMETERS <= declared:
        raise ValueError("The Jenkins job template and proposed pipeline both need GIT_COMMIT and INFRAPILOT_RUN_ID.")
    return f"Jenkins job {job} points to {path} and declares both InfraPilot parameters."


def validation_check(component, operation):
    try:
        result = operation()
        detail, hosts = result if isinstance(result, tuple) else (result, None)
        return {"component": component, "status": "passed", "detail": detail, "sample_hosts": hosts}
    except MissingCheckout as error:
        detail = str(error)
        status = "needs_checkout"
    except KeyError as error:
        detail = f"Missing required file or section {error.args[0]}."
        status = "blocked"
    except (yaml.YAMLError, LarkError, ElementTree.ParseError, TypeError, AttributeError, UnicodeError):
        detail = "A required file could not be parsed in the expected format."
        status = "blocked"
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        detail = str(error)
        status = "blocked"
    return {"component": component, "status": status, "detail": detail, "sample_hosts": None}


def validate_setup(request, target):
    with ZipFile(io.BytesIO(bundle(request))) as archive:
        return [
            validation_check("Terraform", lambda: check_terraform(reader(archive, "terraform", request.existing_terraform))),
            validation_check("Ansible", lambda: check_ansible(reader(archive, "ansible", request.existing_ansible))),
            validation_check("Jenkins", lambda: check_jenkins(
                reader(archive, "ansible", request.existing_ansible), archive.read("app/Jenkinsfile").decode(), request, target,
            )),
        ]
