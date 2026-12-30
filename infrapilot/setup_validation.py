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
from infrapilot.ansible_jenkins import scan_jenkins_roles
from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK, MissingCheckout, git_read, pinned_checkout
from infrapilot.bootstrap_inventory import render_inventory_vars
from infrapilot.github_onboarding import app_file, check_existing_pipeline, get_from_github
from infrapilot.existing_pair import check_pair_jenkins_source
from infrapilot.github_sources import SourceChoicesRequest, repository_tree
from infrapilot.github_publish import PIPELINE_PATH, published_jenkins_defaults
from infrapilot.onboarding import JENKINS_JOB_PATH, bundle
from infrapilot.terraform_handoff import mapped_inventory, DEFAULT_INVENTORY
from infrapilot.preview_job import check_preview_job_source

REQUIRED_PARAMETERS = {"GIT_COMMIT", "INFRAPILOT_RUN_ID"}
DEFAULTS = "roles/jenkins/defaults/main.yml"
JOB_TEMPLATE = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
CASC_JOBS = "roles/jenkins/templates/casc/50-jobs.yaml.j2"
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


def check_terraform(read, *, require_eks=True):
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
    if require_eks and not ((isinstance(eks, dict) and "cluster_name" in eks)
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
    return compatible_job_names(config, repository)


def compatible_job_names(config, repository):
    return sorted({
        job["name"] for job in jenkins_job_repositories(config, repository)
        if job.get("infrapilot_parameters") is True and isinstance(job.get("name"), str)
        and len(job["name"]) <= 180 and re.fullmatch(JENKINS_JOB_PATH, job["name"])
    })


def inspect_playbook_jenkins(source, repository):
    files, read = pair_source_reader("ansible", source, github=True)
    playbook = source.playbook or BOOTSTRAP_PLAYBOOK
    paths = set(files)
    prefix = "" if source.directory == "." else f"{source.directory}/"

    def read_if_present(path):
        return read(path) if prefix + path in paths else None

    references, incomplete, _ = scan_jenkins_roles(read_if_present, playbook)
    jobs = set()
    local_roles = sorted({role for role, _ in references if "." not in role})
    incomplete = incomplete or len(local_roles) > 12
    for role in local_roles[:12]:
        content = read_if_present(f"roles/{role}/defaults/main.yml")
        if content is None:
            content = read_if_present(f"roles/{role}/defaults/main.yaml")
        if content is None:
            continue
        try:
            jobs.update(compatible_job_names(yaml_mapping(content), repository))
        except (ValueError, yaml.YAMLError):
            incomplete = True
    return {
        "status": "detected" if references else "inconclusive" if incomplete else "not_detected",
        "references": [{"role": role, "path": path} for role, path in references],
        "jobs": sorted(jobs)[:25],
        "incomplete": incomplete,
    }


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
    # Inspect the declared job source without evaluating the repository's Jinja.
    try:
        casc_jobs = read(CASC_JOBS)
    except (KeyError, ValueError):
        casc_jobs = None
    if casc_jobs is not None:
        required = (
            "pipelineJob('{{ item.name }}')", "{{ item.repository_url }}",
            "{{ jenkins_pipeline_branch }}", "{{ jenkins_pipeline_credentials_id }}",
            "{{ item.script_path | default(jenkins_pipeline_script_path) }}",
            "GIT_COMMIT", "INFRAPILOT_RUN_ID",
        )
        if any(value not in casc_jobs for value in required):
            raise ValueError("The JCasC job template does not declare the selected repository, branch, script and preview parameters.")
        parameters = REQUIRED_PARAMETERS
    else:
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


def pair_source_reader(component, source, github):
    if github:
        files = repository_tree(SourceChoicesRequest(
            action="paths", component=component, repository=source.repository, commit=source.commit,
        ), get_from_github)
        def read(path):
            content = app_file(get_from_github, source.repository, str(PurePosixPath(source.directory) / path), source.commit)
            if content is None:
                raise KeyError(path)
            return content
        return files, read
    checkout = pinned_checkout(source)
    files = git_read(checkout, "ls-tree", "-rz", "--name-only", source.commit).decode().split("\0")
    return files, reader(None, component, source)


def check_mapped_terraform(source, mapping, require_eks, *, github=False):
    prefix = "" if source.directory == "." else f"{source.directory}/"
    files, read = pair_source_reader("terraform", source, github)
    names = {"output": {}, "variable": {}}
    for path in files:
        name = path.removeprefix(prefix)
        if not path.startswith(prefix) or "/" in name or not name.endswith((".tf", ".tf.json")):
            continue
        text = read(name)
        document = json.loads(text) if name.endswith(".tf.json") else hcl2.loads(text)
        for kind, declarations in names.items():
            blocks = document.get(kind, [])
            for block in [blocks] if isinstance(blocks, dict) else blocks:
                declarations.update(block)
    if not any(path.startswith(prefix) and "/" not in path.removeprefix(prefix)
               and path.endswith((".tf", ".tf.json")) for path in files):
        raise ValueError("No Terraform configuration files were found directly in the selected root.")
    for path in mapping.paths(require_eks=require_eks):
        name = path.split(".", 1)[0]
        if name not in names["output"]:
            raise ValueError(f"The selected Terraform root does not declare output {name}.")
        if names["output"][name].get("sensitive") is True:
            raise ValueError(f"Terraform output {name} is marked sensitive.")
    if mapping.eks_switch and mapping.eks_switch not in names["variable"]:
        raise ValueError(f"The selected Terraform root does not declare variable {mapping.eks_switch}.")
    return ("The mapped root outputs are declared. Terraform checks the values after apply."
            if mapping.paths(require_eks=require_eks) else "Terraform root found. Ansible resolves its own inventory.")


def check_selected_ansible(read, playbook, mapping):
    if not mapping or not mapping.inventory_hosts:
        return check_ansible(read, playbook)
    read("ansible.cfg")
    plays = yaml.safe_load(read(playbook))
    if not isinstance(plays, list) or not plays:
        raise ValueError(f"{playbook} must contain the bootstrap plays.")
    sample = {alias: f"192.0.2.{index}" for index, alias in enumerate(mapping.inventory_hosts, start=11)}
    mapped_inventory(read(DEFAULT_INVENTORY), sample)
    return "Sample addresses mapped to the named aliases in inventory/hosts-dev.yml."


def check_pair_ansible(source, playbook, pair, *, github):
    files, read = pair_source_reader("ansible", source, github)
    prefix = "" if source.directory == "." else f"{source.directory}/"
    if prefix + playbook not in files:
        raise ValueError("The selected playbook is missing from the pinned Ansible root.")
    if pair.inventory:
        path = prefix + pair.inventory
        if path not in files and (pair.inventory_hosts or not any(file.startswith(path + "/") for file in files)):
            raise ValueError("The selected inventory is missing from the pinned Ansible root.")
        if pair.inventory_hosts:
            mapped_inventory(read(pair.inventory), dict.fromkeys(pair.inventory_hosts, "192.0.2.1"))
    elif prefix + "ansible.cfg" not in files:
        raise ValueError("Select an inventory path or include ansible.cfg for the default inventory.")
    check_pair_jenkins_source(lambda path: read(path) if prefix + path in files else None, playbook, pair)
    if pair.managed_jenkins:
        return "The pinned playbook can run separately from the managed Jenkins installation."
    if pair.jenkins_skip_tag:
        return f'Jenkins role references are covered by the "{pair.jenkins_skip_tag}" play tag. Bootstrap verifies the selected Jenkins job before apply.'
    return "The selected files are present. Bootstrap resolves the playbook's target hosts and checks connectivity."


def check_attached_eks(target):
    target.verify_target()
    return "The EKS cluster and preview namespace access were verified from the InfraPilot host."


def validate_setup(request, target):
    playbook = (request.existing_ansible.playbook if request.existing_ansible else None) or BOOTSTRAP_PLAYBOOK
    require_eks = request.separate_eks is None and request.attached_eks is None
    if request.existing_pair:
        pair = request.existing_pair
        checks = [
            validation_check("Terraform", lambda: check_mapped_terraform(
                request.existing_terraform, pair, require_eks, github=bool(request.github_connection),
            )),
            validation_check("Ansible", lambda: check_pair_ansible(
                request.existing_ansible, playbook, pair, github=bool(request.github_connection),
            )),
        ]
        if pair.managed_jenkins:
            def check_controller_bundle():
                bundle(request)
                return "The managed Jenkins controller, build agent and Jenkinsfile can be generated from the pinned templates."

            checks.append(validation_check("Managed Jenkins", check_controller_bundle))
        if request.attached_eks:
            checks.append(validation_check("Existing EKS", lambda: check_attached_eks(request.attached_eks)))
        return checks
    with ZipFile(io.BytesIO(bundle(request))) as archive:
        checks = [
            validation_check("Terraform", lambda: check_mapped_terraform(
                request.existing_terraform, request.terraform_handoff, require_eks,
            ) if request.terraform_handoff else check_terraform(
                reader(archive, "terraform", request.existing_terraform), require_eks=require_eks,
            )),
            validation_check("Ansible", lambda: check_selected_ansible(
                reader(archive, "ansible", request.existing_ansible), playbook, request.terraform_handoff,
            )),
            validation_check("Jenkins", lambda: check_jenkins(
                reader(archive, "ansible", request.existing_ansible),
                None if request.existing_pipeline_path else archive.read(request.pipeline_bundle_path).decode(),
                request, target,
            )),
        ]
        if request.attached_eks:
            checks.insert(1, validation_check("Existing EKS", lambda: check_attached_eks(request.attached_eks)))
        return checks
