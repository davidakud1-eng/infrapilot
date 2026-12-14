"""Render the reviewed DP platform sources as an offline onboarding bundle."""

import io
import json
import os
import re
import subprocess
import tarfile
from ipaddress import IPv4Network
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SOURCES = {
    "dp-platform-infra": "98f24c34a0decf8ebc2793ec91cfc4b15442c2ee",
    "dp-ansible": "6f19fc4c00e7ed680dd39bdf12cfa04ff10f8f7b",
    "dp-mywebapp": "34bc8b59fe0145d8f1c5b88305d6ccd053a58007",
}
SLUG = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
NAME = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$"
GITHUB_REPOSITORY = r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9][a-zA-Z0-9_.-]*$"
InstanceType = Literal["t3.medium", "t3.large", "t3.xlarge"]
TEMPLATE = Path(__file__).with_name("onboarding_templates")


class Artifactory(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    repository_url: str = Field(max_length=300, pattern=r"^https://[a-zA-Z0-9.-]+(?::[0-9]+)?/(?:[a-zA-Z0-9_.-]+/)*[a-zA-Z0-9_.-]+$")
    username: str = Field(max_length=80, pattern=NAME)

    @field_validator("repository_url")
    @classmethod
    def repository_path(cls, value):
        if any(segment in {".", ".."} for segment in urlsplit(value).path.split("/")):
            raise ValueError("Use a direct HTTPS Artifactory repository URL.")
        return value


class ExistingSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    directory: str = Field(
        default=".", max_length=180,
        pattern=r"^(?:\.|[a-zA-Z0-9_][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*)$",
    )


class ExistingAnsible(ExistingSource):
    jenkins_job: str = Field(
        max_length=180,
        pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_. -]*(?:/[a-zA-Z0-9_-][a-zA-Z0-9_. -]*)*$",
    )


class OnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(max_length=24, pattern=SLUG)
    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    environment: str = Field(max_length=20, pattern=SLUG)
    existing_terraform: ExistingSource | None = None
    existing_ansible: ExistingAnsible | None = None
    region: Literal["us-east-2"] = "us-east-2"
    state_bucket: str | None = Field(default=None, min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
    admin_cidr: str | None = Field(default=None, max_length=18)
    key_pair: str | None = Field(default=None, max_length=100, pattern=NAME)
    ami_id: str = Field(default="ami-028ba4d4ccb4b7b72", pattern=r"^ami-[0-9a-f]{17}$")
    host_type: InstanceType = "t3.medium"
    ops_type: InstanceType = "t3.large"
    dockerhub_repository: str = Field(max_length=120, pattern=r"^[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*$")
    dockerhub_username: str | None = Field(default=None, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    sonar_project: str = Field(max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]*$")
    sonar_organization: str = Field(max_length=80, pattern=NAME)
    snyk_organization: str = Field(max_length=80, pattern=NAME)
    duration: int = Field(default=4, ge=1, le=24)
    artifactory: Artifactory | None = None

    @field_validator("admin_cidr")
    @classmethod
    def workstation_cidr(cls, value):
        if value is None:
            return value
        if not re.fullmatch(r"[0-9.]+/[0-9]+", value):
            raise ValueError("Enter an IPv4 CIDR for the bootstrap workstation.")
        if IPv4Network(value).prefixlen == 0:
            raise ValueError("Use a restricted IPv4 CIDR for administrative access.")
        return value

    @model_validator(mode="after")
    def generated_source_inputs(self):
        if self.existing_terraform is None:
            if any(value is None for value in (self.state_bucket, self.admin_cidr, self.key_pair)):
                raise ValueError("Generated Terraform requires a state bucket, administration CIDR, and EC2 key pair.")
            if len(f"{self.name}-{self.environment}") > 25:
                raise ValueError("Use at most 25 characters for project and environment combined, including the separator.")
        if self.existing_ansible is None and self.dockerhub_username is None:
            raise ValueError("Generated Ansible requires the Docker Hub login username for Jenkins.")
        return self


def snapshot(root, name, paths):
    try:
        archive = subprocess.run(
            ["git", "-C", str(root / name), "archive", SOURCES[name], "--", *paths],
            check=True, capture_output=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"The operator must install the reviewed {name} template checkout.") from error
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        return {
            member.name: source.extractfile(member).read()
            for member in source if member.isfile()
            and not any(part.lower() in {"vault.yml", "vault.yaml", ".ssh"}
                        for part in PurePosixPath(member.name).parts)
        }


def terraform_files(root, request, prefix):
    files = snapshot(root, "dp-platform-infra", [".terraform.lock.hcl", ".gitignore", "*.tf", "iam", "userdata"])
    for path in files:
        if path.endswith(".tf"):
            body = files[path].decode()
            body = body.replace("dp-platform/terraform.tfstate", "@STATE_KEY@")
            body = body.replace("/dp-platform/*", "/@STATE_PREFIX@/*")
            body = body.replace("dp-terraform-state-686953641182", "@STATE_BUCKET@")
            body = re.sub(r'(?<=[":/])dp-(?=[a-z])', f"{prefix}-", body)
            body = body.replace("@STATE_KEY@", f"{prefix}/terraform.tfstate")
            body = body.replace("@STATE_PREFIX@", prefix).replace("@STATE_BUCKET@", request.state_bucket)
            files[path] = body.encode()
    files["terraform.tfvars.json"] = encoded_json({
        "aws_region": request.region, "environment": request.environment, "vpc_cidr": "10.0.0.0/16",
        "public_subnets": {"us-east-2a": "10.0.0.0/20", "us-east-2b": "10.0.32.0/20"},
        "private_subnets": {"us-east-2a": "10.0.16.0/20", "us-east-2b": "10.0.48.0/20"},
        "admin_ip": request.admin_cidr, "key_pair_name": request.key_pair,
        "amazon_linux_ami_id": request.ami_id, "instance_type": request.host_type,
        "platform_ops_instance_type": request.ops_type,
    })
    return files


def ansible_files(root, request):
    files = snapshot(root, "dp-ansible", ["ansible.cfg", "requirements.yml", "inventory", "playbooks", "roles"])
    # Terraform outputs are required at runtime. Remove the original environment's addresses.
    files.pop("inventory/group_vars/all/hosts.yml")
    files[".gitignore"] = b"inventory/group_vars/all/vault.yml\n*.retry\n"
    path = "roles/jenkins/defaults/main.yml"
    defaults = files[path].decode()
    defaults = re.sub(r"(?ms)^jenkins_pipeline_jobs:.*?(?=^# ={10,})", (
        'jenkins_pipeline_jobs:\n'
        f'  - name: "{request.name}"\n'
        f'    repository_url: "https://github.com/{request.repository}.git"\n'
        '    infrapilot_parameters: true\n\n'
    ), defaults, count=1)
    defaults = defaults.replace('dockerhub_username: "kingdayve"',
                                f'dockerhub_username: "{request.dockerhub_username}"')
    files[path] = defaults.encode()
    path = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
    files[path] = re.sub(
        rb"(?s)    <org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>"
        rb".*?</org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>\n",
        b"", files[path], count=1,
    )
    path = "playbooks/platform_ops.yml"
    files[path] = files[path].replace(b"    - role: artifactory\n      tags:\n        - artifactory\n", b"")
    if request.artifactory is None:
        path = "roles/jenkins/templates/casc/20-credentials.yaml.j2"
        files[path] = re.sub(
            rb'(?m)^          - string:\n +scope: GLOBAL\n +id: "artifactory-token"\n'
            rb' +secret: "[^\n]+"\n +description: "[^\n]+"\n',
            b"", files[path], count=1,
        )
    return files


def encoded_json(value):
    return (json.dumps(value, indent=2) + "\n").encode()


def platform_source(component, source):
    if source is None:
        return {"mode": "generate", "directory": component}, component, ""
    checkout = f"{component}-source"
    directory = checkout if source.directory == "." else f"{checkout}/{source.directory}"
    instructions = (
        f"    git clone https://github.com/{source.repository}.git {checkout}\n"
        f"    git -C {checkout} checkout --detach {source.commit}\n"
    )
    return {"mode": "existing", **source.model_dump()}, directory, instructions


def bundle(request):
    configured = os.environ.get("INFRAPILOT_ONBOARDING_TEMPLATES")
    if not configured:
        raise ValueError("Ask the platform operator to configure the onboarding template checkouts.")
    root = Path(configured)
    prefix = f"{request.name}-{request.environment}"
    terraform, terraform_dir, terraform_checkout = platform_source("terraform", request.existing_terraform)
    ansible, ansible_dir, ansible_checkout = platform_source("ansible", request.existing_ansible)
    files = {}
    used_templates = {"dp-mywebapp": SOURCES["dp-mywebapp"]}
    if request.existing_terraform is None:
        used_templates["dp-platform-infra"] = SOURCES["dp-platform-infra"]
        files.update({f"terraform/{path}": data for path, data in terraform_files(root, request, prefix).items()})
    if request.existing_ansible is None:
        used_templates["dp-ansible"] = SOURCES["dp-ansible"]
        files.update({f"ansible/{path}": data for path, data in ansible_files(root, request).items()})
    jenkins_job = request.existing_ansible.jenkins_job if request.existing_ansible else request.name

    app = snapshot(root, "dp-mywebapp", ["Jenkinsfile"])["Jenkinsfile"].decode()
    publish = app.split("        stage('Publish Verified InfraPilot Image') {", 1)[1].split(
        "\n        // ==================================================================\n        // Deploy to EKS", 1,
    )[0]
    publish = "        stage('Publish Verified InfraPilot Image') {" + publish
    publish = publish.replace("            when {\n                expression { env.INFRAPILOT_BUILD == 'true' }\n            }\n", "")
    publish = publish.replace('"davidakud1-eng/dp-mywebapp"', f'"{request.repository}"')
    publish = publish.replace("dp-mywebapp:", "infrapilot-app:")
    values = {
        "IMAGE_REPOSITORY": request.dockerhub_repository, "PROJECT": request.name,
        "SONAR_PROJECT": request.sonar_project, "SONAR_ORGANIZATION": request.sonar_organization,
        "SNYK_ORGANIZATION": request.snyk_organization, "PUBLISH_IMAGE": publish.strip("\n"),
        "ARTIFACTORY_STAGE": "",
    }
    if request.artifactory:
        values.update(ARTIFACTORY_URL=request.artifactory.repository_url, ARTIFACTORY_USER=request.artifactory.username)
        values["ARTIFACTORY_STAGE"] = render("artifactory.groovy", values).rstrip()
    files["app/Jenkinsfile"] = render("pipeline.groovy", values).encode()
    files["project.json"] = encoded_json({
        "schema_version": 1, "preset": "spring-boot-jenkins-eks", "template_commits": used_templates,
        "platform_sources": {"terraform": terraform, "ansible": ansible},
        "repository": request.repository, "project": request.name, "environment": request.environment,
        "app": {"port": 8080, "health_path": "/actuator/health", "preview_duration": request.duration},
        "jenkins": {"job": jenkins_job, "image_repository": f"docker.io/{request.dockerhub_repository}"},
        "artifactory": request.artifactory.model_dump() if request.artifactory else None,
    })
    instructions = terraform_checkout + ansible_checkout
    checkout_steps = f"Check out the selected repositories from the extracted bundle directory.\n\n{instructions}\n" if instructions else ""
    files["README.md"] = f"""# {request.name} onboarding bundle

The preset expects a Maven project and Dockerfile at the app root on main,
with port 8080 and GET /actuator/health returning UP. Place app/Jenkinsfile
in the app repository through a reviewed change.

## Platform sources

Terraform directory: `{terraform_dir}`. Ansible directory: `{ansible_dir}`.
The selected modes and pinned sources are recorded in project.json.

{checkout_steps}Confirm the Terraform root exposes the named `infrapilot_bootstrap` output
and accepts `enable_eks_runtime`. Confirm the Ansible root uses the
InfraPilot inventory contract with `ansible.cfg`, `inventory/hosts-dev.yml`
and `playbooks/site.yml`. Configure the selected Ansible checkout with
its encrypted Vault and check that Jenkins provisions the configured app job
with `GIT_COMMIT` and `INFRAPILOT_RUN_ID`.

Configure the bootstrap Jenkins HTTPS endpoint and credentials, and set
`INFRAPILOT_JENKINS_JOB` to `{jenkins_job}`. From Linux or WSL, create a
reviewable plan using the selected directories:

    infrapilot bootstrap-plan --terraform-repo "{terraform_dir}" --ansible-repo "{ansible_dir}" --run-dir ./bootstrap-run --enable-eks

Generated Terraform inherits the DP platform’s Ohio region and network
defaults. Review the target account, state and permissions before applying.
Use dedicated test infrastructure if the existing repositories also serve
a separate environment.

## Preview requests

Configure the EKS worker with INFRAPILOT_JENKINS_REPOSITORY={request.repository}
and --image-repository docker.io/{request.dockerhub_repository}.
After the worker starts, submit the approved app commit using:

    infrapilot submit {request.repository} FULL_APP_COMMIT_SHA --profile jenkins-eks --expires-in-hours {request.duration}

Artifactory publishes Maven artifacts when enabled. Provide the Jenkins artifactory-token
secret text credential with access to the selected HTTPS Maven repository.
""".encode()
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path, data in sorted(files.items()):
            archive.writestr(path, data)
    return output.getvalue()


def render(filename, values):
    return re.sub(r"@@([A-Z_]+)@@", lambda match: values[match[1]],
                  (TEMPLATE / filename).read_text(encoding="utf-8"))
