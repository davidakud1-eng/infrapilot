"""Render managed Jenkins release steps and matching Ansible JCasC references."""

import re

import yaml

from infrapilot.release_policy import JenkinsBindings

CREDENTIALS = "roles/jenkins/templates/casc/20-credentials.yaml.j2"
TOOLS = "roles/jenkins/templates/casc/30-tools.yaml.j2"
DEFAULTS = "roles/jenkins/defaults/main.yml"
CREDENTIAL_ID = re.compile(r'^ +id: ["\']?(.+?)["\']?\s*$', re.MULTILINE)
DOCKER_DEFAULT = "{{ dockerhub_credentials_id }}"
CREDENTIAL_ENTRY = re.compile(r"(?m)(?=^ {10}- )")


def credential_entries(source, defaults):
    entries = {}
    for entry in CREDENTIAL_ENTRY.split(source):
        match = CREDENTIAL_ID.search(entry)
        if not match:
            continue
        credential = match.group(1)
        if credential == DOCKER_DEFAULT:
            credential = defaults.get("dockerhub_credentials_id")
        if not credential or credential in entries:
            raise ValueError("Ansible must define a unique Jenkins credential for each credential ID.")
        kind = re.search(r"(?m)^ {10}- (\w+):", entry)
        variable = re.search(r"(?m)^ +(?:token|password|secret):.*?{{\s*(\w+)\s*(?:[|}])", entry)
        entries[credential] = {"type": kind[1] if kind else None, "variable": variable[1] if variable else None}
    return entries


def configure_generated_casc(files, request):
    policy = request.binding_policy
    bindings = request.bindings.enabled(policy)
    original = JenkinsBindings().model_dump()
    managed_ids = {
        DOCKER_DEFAULT if name == "dockerhub" else binding["credential_id"]: name
        for name, binding in original.items()
    }

    # The pinned fixture contains an unrendered, multiline SSH key expression.
    # Split on YAML credential-entry indentation without evaluating any Jinja.
    source = re.sub(r"(?m)^ +#[^\n]*\n", "", files[CREDENTIALS].decode())
    sections = CREDENTIAL_ENTRY.split(source)
    result = [sections[0]]
    for section in sections[1:]:
        credential = CREDENTIAL_ID.search(section)
        credential_id = credential.group(1) if credential else None
        name = managed_ids.get(credential_id)
        if name in bindings:
            updated = bindings[name]
            variable = original[name]["vault_variable"]
            section = section.replace(f'"{{{{ {variable} }}}}"', f'{{{{ {updated.vault_variable} | to_json }}}}')
            if name == "github":
                owner = request.repository.split("/", 1)[0]
                section = section.replace('username: "davidakud1-eng"', f'username: "{owner}"', 1)
            if name != "dockerhub":
                section = section.replace(f'id: "{credential_id}"', f'id: "{updated.credential_id}"', 1)
        elif name is not None or credential_id == "ansible-vault-password":
            continue
        result.append(section)
    files[CREDENTIALS] = "".join(result).encode()
    files[DEFAULTS] = files[DEFAULTS].replace(
        b'dockerhub_credentials_id: "dockerhub-credentials"',
        f'dockerhub_credentials_id: "{bindings["dockerhub"].credential_id}"'.encode(),
    ).replace(
        b'jenkins_pipeline_credentials_id: "github-token"',
        f'jenkins_pipeline_credentials_id: "{bindings["github"].credential_id}"'.encode(),
    )

    tools = yaml.safe_load(files[TOOLS])
    sonar = tools["unclassified"]["sonarGlobalConfiguration"]
    snyk = tools["tool"]["snyk"]
    managed = {}
    if policy.sonar:
        sonar["installations"][0].update(
            name=bindings["sonar"].installation, credentialsId=bindings["sonar"].credential_id,
        )
        managed["unclassified"] = {"sonarGlobalConfiguration": sonar}
    if policy.snyk:
        snyk["installations"][0]["name"] = bindings["snyk"].installation
        managed["tool"] = {"snyk": snyk}
    files[TOOLS] = yaml.safe_dump(managed, sort_keys=False).encode()
    plugins_path = "roles/jenkins/templates/plugins.txt.j2"
    disabled_plugins = {"jfrog"}
    if not policy.sonar:
        disabled_plugins.add("sonar")
    if not policy.snyk:
        disabled_plugins.add("snyk-security-scanner")
    files[plugins_path] = "".join(
        row for row in files[plugins_path].decode().splitlines(keepends=True)
        if row.strip() not in disabled_plugins
    ).encode()
    if b"junit" not in files[plugins_path].splitlines():
        files[plugins_path] = files[plugins_path].rstrip() + b"\njunit\n"


def check_managed_casc(read, request, defaults):
    policy = request.binding_policy
    bindings = request.bindings.enabled(policy)
    credentials = credential_entries(read(CREDENTIALS), defaults)
    kinds = {"github": "usernamePassword", "dockerhub": "usernamePassword", "sonar": "string",
             "snyk": "defaultSnykApiToken", "artifactory": "string"}
    for name, binding in bindings.items():
        entry = credentials.get(binding.credential_id)
        if entry is None:
            raise ValueError(f"Ansible must provision Jenkins credential {binding.credential_id} for {name}.")
        if entry["type"] != kinds[name]:
            raise ValueError(f"Jenkins credential {binding.credential_id} must be of type {kinds[name]}.")
        if entry["variable"] != binding.vault_variable:
            raise ValueError(f"JCasC credential {binding.credential_id} must use Vault variable {binding.vault_variable}.")
    if defaults.get("jenkins_pipeline_credentials_id") != bindings["github"].credential_id:
        raise ValueError("The Jenkins job must use the selected GitHub credential for checkout.")

    if policy.sonar or policy.snyk:
        tools = yaml.safe_load(read(TOOLS)) or {}
        if policy.sonar:
            installations = tools.get("unclassified", {}).get("sonarGlobalConfiguration", {}).get("installations", [])
            sonar = bindings["sonar"]
            if not any(item.get("name") == sonar.installation and
                       item.get("credentialsId") == sonar.credential_id for item in installations):
                raise ValueError(f"JCasC must configure SonarCloud installation {sonar.installation} with {sonar.credential_id}.")
        if policy.snyk:
            installations = tools.get("tool", {}).get("snyk", {}).get("installations", [])
            if not any(item.get("name") == bindings["snyk"].installation for item in installations):
                raise ValueError(f"JCasC must configure Snyk installation {bindings['snyk'].installation}.")


def managed_pipeline_values(request, legacy, render):
    policy = request.release_policy
    bindings = request.bindings
    values = legacy | {
        "SONAR_INSTALLATION": bindings.sonar.installation,
        "SONAR_CREDENTIAL": bindings.sonar.credential_id,
        "SNYK_INSTALLATION": bindings.snyk.installation,
        "SNYK_CREDENTIAL": bindings.snyk.credential_id,
        "SNYK_SEVERITY": policy.snyk_severity,
        "SNYK_PROJECT": request.snyk_project or request.name,
        "SNYK_MONITOR": "true" if policy.snyk_monitor else "false",
        "TRIVY_TIMEOUT": str(policy.trivy_timeout),
        "TRIVY_IGNORE_FILE": policy.trivy_ignore_file or "/dev/null",
        "DOCKER_CREDENTIAL": bindings.dockerhub.credential_id,
        "IMAGE_STAGE": "Push candidate image and scan digest",
        "ARTIFACTORY_CREDENTIAL": bindings.artifactory.credential_id,
        "MINIMUM_LINE": repr(policy.minimum_line),
        "MINIMUM_BRANCH": repr(policy.minimum_branch),
        "TRIVY_SEVERITY": policy.trivy_severity,
        "TRIVY_IGNORE_UNFIXED": "--ignore-unfixed " if policy.trivy_ignore_unfixed else "",
        "POLICY_ID": policy.fingerprint,
        "OPTIONAL_CHECKS": repr([name for name in ("sonar", "snyk", "artifactory") if getattr(policy, name)]),
        "APP_REPOSITORY": request.repository,
    }
    verify = [render("compile_test.groovy", values).rstrip()]
    if policy.snyk:
        verify.append(render("snyk_gate.groovy", values).rstrip())
    verify.extend(render(file, values).rstrip() for file in ("verify_measured.groovy", "verify_jar.groovy"))
    if policy.sonar:
        verify.append(render("sonar_gate.groovy", values).rstrip())

    def scan(file, source):
        artifact = "trivy-local.json" if source == "docker" else "trivy-published.json"
        command = render("trivy_command.groovy", values | {
            "TRIVY_SOURCE": source, "TRIVY_ARTIFACT": artifact,
        }).rstrip()
        return render(file, values | {"TRIVY_COMMAND": command}).rstrip()

    artifactory = ""
    if policy.artifactory:
        artifactory = render("artifactory.groovy", values | {
            "MAVEN_DEPLOY": render("deploy_verified.groovy", values).rstrip(),
            "ARTIFACTORY_RESULT": "                script { env.INFRAPILOT_ARTIFACTORY_PASSED = 'true' }\n",
        })
    return {
        "VERIFY_APP": "\n\n".join(verify),
        "MANAGED_OPTIONS": "        skipStagesAfterUnstable()\n",
        "BEFORE_IMAGE": artifactory + "\n" if artifactory else "",
        "ARTIFACTORY_STAGE": "",
        "LOCAL_SCAN": scan("scan_local.groovy", "docker") + "\n\n",
        "PUBLISH_IMAGE": render("publish_image.groovy", values | {
            "ARCHIVE": "",
            "SCAN_POST": (
                "            post {\n"
                "                always {\n"
                "                    archiveArtifacts artifacts: '.infrapilot-release/trivy-published.json',"
                " allowEmptyArchive: true, followSymlinks: false\n"
                "                }\n"
                "            }\n"
            ),
            "IMAGE_SCAN": scan("scan_digest.groovy", "remote"),
            "IMAGE_TO_PUSH": '"$(cat .infrapilot-release/local-image)"',
        }).rstrip(),
        "REPORT_STAGE": "\n" + render("report_release.groovy", values),
    }
