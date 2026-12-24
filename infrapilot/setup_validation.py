"""Check the onboarding handoff offline with sample infrastructure outputs."""

import io
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

import hcl2
import yaml
from lark.exceptions import LarkError

from infrapilot.jenkins_templates import check_managed_casc
from infrapilot.jenkins_compatibility import (
    BRANCHES, JOB_SCRIPT_OVERRIDE, NODES, agent_labels, check_existing_contract, check_reused_pipeline, job_script_path,
)
from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK, MissingCheckout, git_read, pinned_checkout
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.github_onboarding import app_file, check_existing_pipeline, get_from_github
from infrapilot.github_publish import PIPELINE_PATH, published_jenkins_defaults
from infrapilot.onboarding import JENKINS_JOB_PATH, bundle
from infrapilot.preview_job import check_preview_job_source

REQUIRED_PARAMETERS = {"GIT_COMMIT", "INFRAPILOT_RUN_ID"}
DEFAULTS = "roles/jenkins/defaults/main.yml"
JOB_TEMPLATE = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
HOSTS = (
    ("jenkins", "jenkins-controller", "jenkins_controller"),
    ("build_agents", "build-agent", "build_agent"),
    ("platform_ops", "platform-ops", "platform_ops"),
)


def reader(archive, component, source):
    if source is None:
        return lambda path: archive.read(f"{component}/{path}").decode("utf-8")
    checkout = pinned_checkout(source)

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


def check_ansible(read, playbook=BOOTSTRAP_PLAYBOOK):
    read("ansible.cfg")
    plays = yaml.safe_load(read(playbook))
    if not isinstance(plays, list) or not plays:
        raise ValueError(f"{playbook} must contain the bootstrap plays.")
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


def jenkins_job_repositories(config, repository):
    jobs = config.get("jenkins_pipeline_jobs", [])
    if not isinstance(jobs, list):
        raise ValueError("The Jenkins job definitions must be a list.")
    expected = f"https://github.com/{repository}".lower()
    return [
        job for job in jobs if isinstance(job, dict)
        and str(job.get("repository_url", "")).lower().removesuffix(".git") == expected
    ]


def discover_jenkins_jobs(source, repository, get=get_from_github):
    path = str(PurePosixPath(source.directory) / DEFAULTS)
    content = app_file(get, source.repository, path, source.commit)
    if content is None:
        return []
    try:
        config = yaml_mapping(content)
    except yaml.YAMLError as error:
        raise ValueError("The pinned Ansible Jenkins defaults could not be parsed.") from error
    return sorted({
        job["name"] for job in jenkins_job_repositories(config, repository)
        if job.get("infrapilot_parameters") is True and isinstance(job.get("name"), str)
        and len(job["name"]) <= 180 and re.fullmatch(JENKINS_JOB_PATH, job["name"])
    })


def check_jenkins(read, pipeline, request, target):
    defaults = read(DEFAULTS)
    if target == "github" and request.existing_ansible is None and not request.existing_pipeline_path and not request.preview_job:
        defaults = published_jenkins_defaults(defaults.encode(), request.generated_pipeline_path or PIPELINE_PATH).decode()
    config = yaml_mapping(defaults)
    job = request.jenkins_job
    if request.preview_job:
        check_preview_job_source(read, request.preview_job, reused=request.existing_ansible is not None)
        path = request.preview_job.script_path
        selected = request.preview_job.ansible_variables["jenkins_pipeline_jobs"][0]
    else:
        candidates = jenkins_job_repositories(config, request.repository)
        selected = next((item for item in candidates if item.get("name") == job), None)
        if selected is None:
            raise ValueError(f"Jenkins job {job} must point to the selected app repository.")
        path = request.existing_pipeline_path or ((request.generated_pipeline_path or PIPELINE_PATH) if target == "github" else "Jenkinsfile")
        configured_path = job_script_path(config, job)
        if configured_path != path:
            raise ValueError(f"Jenkins job {job} currently uses {configured_path or 'an unresolved script path'}. "
                             f"Configure the preview job to use {path} or select its configured path if it is available.")
        if selected.get("infrapilot_parameters") is not True:
            raise ValueError(f"Jenkins job {job} must enable infrapilot_parameters.")
    if request.binding_policy is not None:
        if not request.preview_job and config.get("jenkins_pipeline_branch") not in BRANCHES:
            raise ValueError(f"Jenkins job {job} must load the reviewed pipeline from main.")
        if request.jenkins_agent_label not in agent_labels(read(NODES)):
            raise ValueError(f"Ansible must configure Jenkins agent label {request.jenkins_agent_label}.")
    # Inspect the declared XML without evaluating the source repository's Jinja.
    definition = read(JOB_TEMPLATE)
    if not request.preview_job and selected.get("script_path") and JOB_SCRIPT_OVERRIDE not in definition:
        raise ValueError(f"The Ansible job template must use the per-job script path for {job}.")
    xml = ElementTree.fromstring(re.sub(r"(?m)^\s*{%[^\n]+%}\s*$", "", definition))
    parameters = {
        node.findtext("name")
        for node in xml.findall(".//hudson.model.ParametersDefinitionProperty/parameterDefinitions/*")
    }
    if request.existing_pipeline_path:
        if not REQUIRED_PARAMETERS <= parameters:
            raise ValueError("The Jenkins job template must declare GIT_COMMIT and INFRAPILOT_RUN_ID.")
        existing = check_existing_pipeline(get_from_github, request.repository, path)
        if request.preview_job and request.existing_ansible is not None:
            check_reused_pipeline(read, existing, request)
            return f"InfraPilot will create {job} for {path}. The selected Ansible supplies its Jenkins references."
        if request.existing_pipeline_services is not None:
            check_existing_contract(existing, request)
            check_managed_casc(read, request, config)
            return f"Jenkins job {job} uses {path}. The detected pipeline references match generated JCasC."
        return f"Jenkins job {job} uses {path}. Found the preview parameters and report archive step on main."
    declared = set(re.findall(r"(?m)^\s*string\(name: '([A-Z_]+)'", pipeline))
    if not REQUIRED_PARAMETERS <= parameters or not REQUIRED_PARAMETERS <= declared:
        raise ValueError("The Jenkins job template and proposed pipeline both need GIT_COMMIT and INFRAPILOT_RUN_ID.")
    if request.release_policy is not None:
        check_managed_casc(read, request, config)
        if request.preview_job:
            return f"InfraPilot will create {job} for {path}, with matching preview parameters and Jenkins references."
        return f"Jenkins job {job} uses {path}, declares the preview parameters, and has matching JCasC references."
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
    playbook = (request.existing_ansible.playbook if request.existing_ansible else None) or BOOTSTRAP_PLAYBOOK
    with ZipFile(io.BytesIO(bundle(request))) as archive:
        return [
            validation_check("Terraform", lambda: check_terraform(reader(archive, "terraform", request.existing_terraform))),
            validation_check("Ansible", lambda: check_ansible(reader(archive, "ansible", request.existing_ansible), playbook)),
            validation_check("Jenkins", lambda: check_jenkins(
                reader(archive, "ansible", request.existing_ansible),
                None if request.existing_pipeline_path else archive.read(request.pipeline_bundle_path).decode(),
                request, target,
            )),
        ]
