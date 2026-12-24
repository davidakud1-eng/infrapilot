"""Read supported Jenkins contracts without executing the selected source."""

import re

import yaml

from infrapilot.jenkins_templates import CREDENTIALS, DEFAULTS, TOOLS, credential_entries
from infrapilot.release_policy import JenkinsBindings

NODES = "roles/jenkins/templates/casc/40-nodes.yaml.j2"
SERVICES = ("sonar", "snyk", "artifactory")
BRANCHES = {"main", "*/main", "refs/heads/main"}


def unique_literal(pattern, script, description):
    matches = set(re.findall(pattern, script))
    if len(matches) > 1:
        raise ValueError(f"The Jenkinsfile uses several {description}. Configure this pipeline separately.")
    return next(iter(matches), None)


def existing_pipeline_contract(script):
    script = re.sub(r"/\*.*?\*/|(?m:^[ \t]*//[^\n]*)", "", script, flags=re.S)
    if re.search(r"\b(?:rtUpload|rtDownload|rtServer|jfrogCLI)\b", script):
        raise ValueError("This Jenkinsfile uses JFrog-specific Jenkins steps. Supply an Ansible setup that provisions those tools.")
    defaults = JenkinsBindings()
    bindings = {"github": {}, "dockerhub": {}}
    services = []
    sonar = re.search(r"\bwithSonarQubeEnv\s*\(", script)
    snyk = re.search(r"\bsnykSecurity\b", script)
    artifact = "ARTIFACTORY_TOKEN" in script
    if sonar:
        services.append("sonar")
        installation = unique_literal(
            r"""\bwithSonarQubeEnv\s*\(\s*(?:installationName\s*:\s*)?['"]([^'"\n]+)['"]""",
            script, "SonarCloud installations",
        )
        credential = unique_literal(
            r"""\bwithSonarQubeEnv\s*\([^)]*?\bcredentialsId\s*:\s*['"]([^'"\n]+)['"]""",
            script, "SonarCloud credentials",
        )
        bindings["sonar"] = {"installation": installation, "credential_id": credential, "explicit_credential": bool(credential)}
    if snyk:
        services.append("snyk")
        bindings["snyk"] = {
            "credential_id": unique_literal(r"""\bsnykTokenId\s*:\s*['"]([^'"\n]+)['"]""", script, "Snyk credentials"),
            "installation": unique_literal(r"""\bsnykInstallation\s*:\s*['"]([^'"\n]+)['"]""", script, "Snyk installations"),
        }

    for name, variable in (("dockerhub", "DOCKERHUB_TOKEN"), ("artifactory", "ARTIFACTORY_TOKEN")):
        if name == "artifactory" and not artifact:
            continue
        if name == "artifactory":
            services.append(name)
        credential = unique_literal(
            rf"""\bcredentialsId\s*:\s*['"]([^'"\n]+)['"][^)]*?\b(?:passwordVariable|variable)\s*:\s*['"]{variable}['"]""",
            script, f"{name} credentials",
        )
        bindings[name] = {"credential_id": credential}

    for name, binding in bindings.items():
        fallback = getattr(defaults, name)
        # SonarCloud can inherit its credential from the configured installation.
        sonar_inherits = name == "sonar" and not re.search(r"\bwithSonarQubeEnv\s*\([^)]*?\bcredentialsId\s*:", script)
        if name == "github" or sonar_inherits:
            binding["credential_id"] = fallback.credential_id
        binding["vault_variable"] = fallback.vault_variable

    image = unique_literal(
        r"""\bDOCKERHUB_REPOSITORY\s*=\s*['"]([a-z0-9._-]+/[a-z0-9._-]+)['"]""", script, "Docker Hub repositories",
    )
    agent = re.search(r"""\bpipeline\s*\{\s*agent\s*\{\s*label\s+['"]([^'"\n]+)['"]""", script)
    remaining = set(re.findall(r"""\bcredentialsId\s*:\s*['"]([^'"\n]+)['"]""", script))
    remaining -= {binding.get("credential_id") for binding in bindings.values()}
    return {
        "services": services, "bindings": bindings, "image_repository": image,
        "agent": agent[1] if agent else None, "extra_credentials": sorted(remaining),
    }


def check_existing_contract(script, request):
    contract = existing_pipeline_contract(script)
    if contract["extra_credentials"]:
        raise ValueError("Generated Ansible needs a mapping for these Jenkinsfile credentials: "
                         + ", ".join(contract["extra_credentials"]) + ".")
    if set(request.existing_pipeline_services) != set(contract["services"]):
        raise ValueError("Read the Jenkinsfile settings again. The detected integrations have changed.")
    if contract["image_repository"] and contract["image_repository"] != request.dockerhub_repository:
        raise ValueError(f"The selected Jenkinsfile publishes to {contract['image_repository']}. Match the Docker Hub repository.")
    if contract["agent"] and contract["agent"] != request.jenkins_agent_label:
        raise ValueError(f"The selected Jenkinsfile requires agent label {contract['agent']}.")
    for service, expected in contract["bindings"].items():
        binding = getattr(request.bindings, service)
        for name in ("credential_id", "installation"):
            if expected.get(name) and getattr(binding, name) != expected[name]:
                raise ValueError(f"The selected Jenkinsfile requires {service} {name.replace('_', ' ')} {expected[name]}.")


def agent_labels(source):
    labels = set()
    for node in (yaml.safe_load(source) or {}).get("jenkins", {}).get("nodes", []):
        permanent = node.get("permanent", {})
        labels.update(permanent.get("labelString", "").split())
        if permanent.get("name"):
            labels.add(permanent["name"])
    return sorted(labels)


def ansible_vault_variables(read):
    defaults = yaml.safe_load(read(DEFAULTS))
    keys = {entry["variable"] for entry in credential_entries(read(CREDENTIALS), defaults).values()
            if entry["variable"] is not None}
    for name in ("jenkins_admin_password", "jenkins_api_token"):
        value = defaults.get(name)
        match = re.fullmatch(r"{{\s*([A-Za-z_][A-Za-z0-9_]*)\s*}}", value) if isinstance(value, str) else None
        if match:
            keys.add(match[1])
    return sorted(keys)


def check_reused_pipeline(read, script, request):
    contract = existing_pipeline_contract(script)
    defaults = yaml.safe_load(read(DEFAULTS))
    credentials = credential_entries(read(CREDENTIALS), defaults)
    tools = yaml.safe_load(read(TOOLS)) or {}
    if contract["image_repository"] and contract["image_repository"] != request.dockerhub_repository:
        raise ValueError(f"The existing Jenkinsfile publishes to {contract['image_repository']}. Match the Docker Hub repository.")
    if contract["agent"] and contract["agent"] not in agent_labels(read(NODES)):
        raise ValueError(f"The existing Jenkinsfile needs agent label {contract['agent']} in Ansible.")
    checkout_id = defaults.get("jenkins_pipeline_credentials_id")
    for service, expected in contract["bindings"].items():
        credential = checkout_id if service == "github" else expected.get("credential_id")
        if not credential:
            # Dynamic pipeline values are checked when Jenkins runs the selected file.
            continue
        entry = credentials.get(credential)
        if service == "sonar":
            installations = tools.get("unclassified", {}).get("sonarGlobalConfiguration", {}).get("installations", [])
            installation = next((item for item in installations if item.get("name") == expected.get("installation")), None)
            if expected.get("installation") and installation is None:
                raise ValueError(f"Ansible must configure SonarCloud installation {expected['installation']}.")
            if installation and not expected.get("explicit_credential"):
                credential = installation.get("credentialsId")
                entry = credentials.get(credential)
        if service == "snyk" and expected.get("installation"):
            installations = tools.get("tool", {}).get("snyk", {}).get("installations", [])
            if not any(item.get("name") == expected["installation"] for item in installations):
                raise ValueError(f"Ansible must configure Snyk installation {expected['installation']}.")
        kind = {"github":"usernamePassword", "dockerhub":"usernamePassword", "sonar":"string",
                "snyk":"defaultSnykApiToken", "artifactory":"string"}[service]
        if not entry or entry["type"] != kind:
            raise ValueError(f"The existing Jenkinsfile needs Jenkins credential {credential} of type {kind} in Ansible.")
    for credential in contract["extra_credentials"]:
        if credential not in credentials:
            raise ValueError(f"The existing Jenkinsfile needs Jenkins credential {credential} in Ansible.")


def ansible_contract(read):
    defaults = yaml.safe_load(read(DEFAULTS))
    credentials = credential_entries(read(CREDENTIALS), defaults)
    tools = yaml.safe_load(read(TOOLS)) or {}
    result = {}
    for name, field in (("github", "jenkins_pipeline_credentials_id"), ("dockerhub", "dockerhub_credentials_id")):
        credential = defaults.get(field)
        if credential in credentials:
            result[name] = {"credential_id": credential, "vault_variable": credentials[credential]["variable"]}
    sonar = tools.get("unclassified", {}).get("sonarGlobalConfiguration", {}).get("installations", [])
    if len(sonar) == 1 and sonar[0].get("credentialsId") in credentials:
        credential = sonar[0]["credentialsId"]
        result["sonar"] = {"credential_id": credential, "installation": sonar[0]["name"],
                           "vault_variable": credentials[credential]["variable"]}
    snyk = tools.get("tool", {}).get("snyk", {}).get("installations", [])
    tokens = [key for key, entry in credentials.items() if entry["type"] == "defaultSnykApiToken"]
    if len(snyk) == len(tokens) == 1:
        result["snyk"] = {"credential_id": tokens[0], "installation": snyk[0]["name"],
                          "vault_variable": credentials[tokens[0]]["variable"]}
    if "artifactory-token" in credentials:
        result["artifactory"] = {"credential_id": "artifactory-token",
                                 "vault_variable": credentials["artifactory-token"]["variable"]}
    return {"bindings": result, "agent_labels": agent_labels(read(NODES)),
            "script_path": defaults.get("jenkins_pipeline_script_path"),
            "branch": defaults.get("jenkins_pipeline_branch"), "vault_variables": ansible_vault_variables(read)}


def job_script_path(config, job):
    definitions = config.get("jenkins_pipeline_jobs", [])
    match = [row for row in definitions if isinstance(row, dict) and row.get("name") == job]
    if len(match) == 1 and match[0].get("script_path"):
        return match[0]["script_path"]
    return config.get("jenkins_pipeline_script_path")


JOB_XML = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
DEFAULT_SCRIPT = "{{ jenkins_pipeline_script_path }}"
JOB_SCRIPT_OVERRIDE = "{{ item.script_path | default(jenkins_pipeline_script_path) }}"


def ansible_job_path_patch(read, job, pipeline_path, directory):
    """Produce a local review patch for the recognized Ansible job layout."""
    from difflib import unified_diff
    from pathlib import PurePosixPath

    defaults = read(DEFAULTS)
    config = yaml.safe_load(defaults)
    if job_script_path(config, job) == pipeline_path:
        raise ValueError("The selected job already uses that script path.")
    block = re.search(r"(?ms)^jenkins_pipeline_jobs:\s*\n(.*?)(?=^\w|\Z)", defaults)
    if not block:
        raise ValueError("The Jenkins jobs use a format that needs a manual Ansible change.")
    pattern = re.compile(rf"""(?m)^  - name: (?:"{re.escape(job)}"|'{re.escape(job)}'|{re.escape(job)})[ \t]*(?=\r?$)""")
    matches = list(pattern.finditer(block[1]))
    if len(matches) != 1:
        raise ValueError("The selected job is not defined uniquely in the supported Ansible jobs list.")
    match = matches[0]
    newline = "\r\n" if "\r\n" in defaults else "\n"
    start = block.start(1) + match.end()
    job_tail = re.split(r"(?m)^  - ", block[1][match.end():], maxsplit=1)[0]
    override = re.search(r"(?m)^    script_path:[^\r\n]*", job_tail)
    replacement = f'    script_path: "{pipeline_path}"'
    if override:
        changed_defaults = defaults[:start + override.start()] + replacement + defaults[start + override.end():]
    else:
        changed_defaults = defaults[:start] + newline + replacement + defaults[start:]
    changed_jobs = yaml.safe_load(changed_defaults)["jenkins_pipeline_jobs"]
    expected_jobs = [dict(row, script_path=pipeline_path) if row.get("name") == job else row
                     for row in config["jenkins_pipeline_jobs"]]
    if expected_jobs != changed_jobs:
        raise ValueError("The generated change could not be limited to the selected Jenkins job.")

    job_xml = read(JOB_XML)
    if JOB_SCRIPT_OVERRIDE in job_xml:
        changed_xml = job_xml
    elif job_xml.count(f"<scriptPath>{DEFAULT_SCRIPT}</scriptPath>") == 1:
        changed_xml = job_xml.replace(f"<scriptPath>{DEFAULT_SCRIPT}</scriptPath>",
                                      f"<scriptPath>{JOB_SCRIPT_OVERRIDE}</scriptPath>")
    else:
        raise ValueError("The job template loads its script in an unsupported way. Review its path manually.")

    diffs = []
    for name, before, after in ((DEFAULTS, defaults, changed_defaults), (JOB_XML, job_xml, changed_xml)):
        if before != after:
            path = PurePosixPath(directory) / name
            diffs.extend(unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                      fromfile=f"a/{path}", tofile=f"b/{path}"))
    return "".join(diffs)
