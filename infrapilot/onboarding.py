"""Render the reviewed DP platform sources as an offline onboarding bundle."""

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
from ipaddress import IPv4Network
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SOURCES = {
    "dp-platform-infra": "98f24c34a0decf8ebc2793ec91cfc4b15442c2ee",
    "dp-ansible": "6f19fc4c00e7ed680dd39bdf12cfa04ff10f8f7b",
}
SLUG = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
NAME = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$"
GITHUB_REPOSITORY = r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9][a-zA-Z0-9_.-]*$"
AWS_REGION = r"^[a-z]{2}-[a-z]+-[0-9]+$"
AWS_ZONE = r"^[a-z]{2}-[a-z]+-[0-9]+[a-z]$"
DEFAULT_REGION = "us-east-2"
AL2023_PARAMETER = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
InstanceType = Annotated[str, Field(max_length=40, pattern=r"^[a-z][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$")]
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


def normalize_public_key(value):
    """Accept one OpenSSH EC2 public key and drop its local comment."""
    error = ValueError("Use one OpenSSH ssh-ed25519 or ssh-rsa public key.")
    match = re.fullmatch(r"(ssh-ed25519|ssh-rsa)[ \t]+([A-Za-z0-9+/]+={0,2})(?:[ \t]+[^\r\n]*)?", value)
    if not match:
        raise error
    algorithm, encoded = match.groups()
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise error from None
    parts = []
    while data and len(parts) < 3:
        if len(data) < 4:
            raise error
        size = int.from_bytes(data[:4], "big")
        if not size or size > len(data) - 4:
            raise error
        parts.append(data[4:4 + size])
        data = data[4 + size:]
    if data or not parts or parts[0] != algorithm.encode():
        raise error
    if algorithm == "ssh-ed25519":
        if len(parts) != 2 or len(parts[1]) != 32:
            raise error
    elif len(parts) != 3 or not 2048 <= int.from_bytes(parts[2], "big").bit_length() <= 4096:
        raise error
    return f"{algorithm} {encoded}"


class OnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(max_length=24, pattern=SLUG)
    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    environment: str = Field(max_length=20, pattern=SLUG)
    existing_terraform: ExistingSource | None = None
    existing_ansible: ExistingAnsible | None = None
    region: str = Field(default=DEFAULT_REGION, max_length=32, pattern=AWS_REGION)
    az_a: str | None = Field(default=None, max_length=33, pattern=AWS_ZONE)
    az_b: str | None = Field(default=None, max_length=33, pattern=AWS_ZONE)
    state_bucket: str | None = Field(default=None, min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
    admin_cidr: str | None = Field(default=None, max_length=18)
    key_pair: str | None = Field(default=None, min_length=1, max_length=255)
    ssh_public_key: str | None = Field(default=None, max_length=8192)
    ami_id: str | None = Field(default=None, pattern=r"^ami-[0-9a-f]{17}$")
    host_type: InstanceType = "t3.medium"
    build_agent_type: InstanceType | None = None
    ops_type: InstanceType = "t3.large"
    eks_node_type: InstanceType = "t3.medium"
    dockerhub_repository: str = Field(max_length=120, pattern=r"^[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*$")
    dockerhub_username: str | None = Field(default=None, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    sonar_project: str = Field(max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]*$")
    sonar_organization: str = Field(max_length=80, pattern=NAME)
    snyk_organization: str = Field(max_length=80, pattern=NAME)
    duration: int = Field(default=4, ge=1, le=24)
    artifactory: Artifactory | None = None

    @field_validator("ssh_public_key")
    @classmethod
    def validate_public_key(cls, value):
        return normalize_public_key(value) if value is not None else None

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
            if self.state_bucket is None or self.admin_cidr is None:
                raise ValueError("Generated Terraform requires a state bucket and administration CIDR.")
            if (self.key_pair is None) == (self.ssh_public_key is None):
                raise ValueError("Select an existing EC2 key pair or supply one SSH public key.")
            if self.az_a is None and self.az_b is None and self.region == DEFAULT_REGION:
                self.az_a, self.az_b = "us-east-2a", "us-east-2b"
            validate_aws_zones(self.region, self.az_a, self.az_b)
            if len(f"{self.name}-{self.environment}") > 25:
                raise ValueError("Use at most 25 characters for project and environment combined, including the separator.")
        if self.existing_ansible is None and self.dockerhub_username is None:
            raise ValueError("Generated Ansible requires the Docker Hub login username for Jenkins.")
        return self



def validate_aws_zones(region, az_a, az_b):
    if not az_a or not az_b or az_a == az_b or az_a[:-1] != region or az_b[:-1] != region:
        raise ValueError("Choose two distinct standard Availability Zones in the selected AWS region.")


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


TERRAFORM_NOTES = {
    "backend.tf": "State for this platform uses the project-specific S3 key below.",
    "compute.tf": "Terraform provisions these EC2 instances and exports their assigned addresses.",
    "outputs.tf": "InfraPilot reads infrapilot_bootstrap after apply and passes it to Ansible.",
    "eks.tf": "Terraform provisions EKS. InfraPilot deploys verified app images with Helm.",
    "bootstrap_key_pair.tf": "Terraform imports the SSH public key into EC2 during apply.",
    "jenkins_agent_ssh.tf": "The Jenkins controller launches both agents over private SSH.",
}
ANSIBLE_NOTES = {
    "inventory/hosts-dev.yml": "InfraPilot supplies the current public and private addresses from Terraform for initial bootstrap.",
    "inventory/hosts-prod.yml": "Use the Terraform private addresses when running Ansible from Platform Ops.",
    "playbooks/site.yml": "InfraPilot runs this playbook after Terraform applies the reviewed platform plan.",
    "roles/jenkins/defaults/main.yml": "Jenkins builds the selected app commit and archives evidence. InfraPilot owns preview deployment.",
}


def project_comments(files, request, component, notes):
    """Adapt inherited prose without editing resource names, settings, or tasks."""
    platform = f"{request.name}-{request.environment}"
    for path, data in files.items():
        if not path.endswith((".tf", ".yml", ".yaml", ".yml.j2", ".yaml.j2", ".txt.j2")):
            continue
        lines = []
        for line in data.splitlines(keepends=True):
            if line.lstrip().startswith(b"#") and not line.lstrip().startswith((b"#!", b"#jinja2:")):
                line = line.replace(b"Project 1 - Traditional DevSecOps Platform", b"InfraPilot-managed preview platform")
                line = line.replace(b"Cost-optimized Project 1 design:", b"Preview platform layout:")
                if component == "Terraform":
                    line = re.sub(rb"\bdp-(?=[a-z])", platform.encode() + b"-", line)
                line = re.sub(rb"\bDP-specific\b", platform.encode() + b"-specific", line)
                line = re.sub(rb"\bDP\b", platform.encode(), line)
            lines.append(line)
        if path in notes:
            newline = b"\r\n" if b"\r\n" in data else b"\n"
            header = newline.join(text.encode() for text in (
                f"# Generated by InfraPilot for {request.name} ({request.environment}).",
                f"# {component} component for {request.repository}.",
                f"# {notes[path]}",
                "",
            ))
            # Keep an existing YAML document marker first where the source includes one.
            if lines and lines[0].strip() == b"---":
                lines.insert(1, header)
            else:
                lines.insert(0, header)
        files[path] = b"".join(lines)
    return files


def terraform_files(root, request, prefix):
    files = snapshot(root, "dp-platform-infra", [".terraform.lock.hcl", ".gitignore", "*.tf", "iam", "userdata"])
    # Replace both original AZ names in one pass, including when the new order is reversed.
    zones = {"us-east-2a": request.az_a, "us-east-2b": request.az_b}
    for path in files:
        if path.endswith(".tf"):
            body = files[path].decode()
            body = re.sub(r"\bus-east-2[ab]\b", lambda match: zones[match[0]], body)
            if path in {"backend.tf", "variables.tf"}:
                body = body.replace('"us-east-2"', f'"{request.region}"')
            if path == "compute.tf":
                body = body.replace('default     = "ami-028ba4d4ccb4b7b72"', "default     = null")
                body = body.replace("ami                         = var.amazon_linux_ami_id",
                                    "ami                         = local.infrapilot_ec2_ami")
                controller, marker, agent = body.partition('resource "aws_instance" "build_agent" {')
                body = controller + marker + agent.replace("= var.instance_type", "= var.build_agent_instance_type", 1)
                if request.ssh_public_key:
                    body = body.replace("= var.key_pair_name", "= aws_key_pair.infrapilot_bootstrap.key_name")
            if path == "eks.tf":
                body = body.replace('instance_types = [\n    "t3.medium"\n  ]',
                                    "instance_types = [var.eks_node_instance_type]")
            body = body.replace("dp-platform/terraform.tfstate", "@STATE_KEY@")
            body = body.replace("/dp-platform/*", "/@STATE_PREFIX@/*")
            body = body.replace("dp-terraform-state-686953641182", "@STATE_BUCKET@")
            body = "".join(
                line if line.lstrip().startswith("#") else re.sub(r'(?<=[":/])dp-(?=[a-z])', f"{prefix}-", line)
                for line in body.splitlines(keepends=True)
            )
            body = body.replace("@STATE_KEY@", f"{prefix}/terraform.tfstate")
            body = body.replace("@STATE_PREFIX@", prefix).replace("@STATE_BUCKET@", request.state_bucket)
            files[path] = body.encode()
    files["ami.tf"] = f"""# Resolve the regional x86-64 image during planning unless an override was supplied.
data "aws_ssm_parameter" "infrapilot_al2023" {{
  count = var.amazon_linux_ami_id == null ? 1 : 0
  name  = "{AL2023_PARAMETER}"
}}

locals {{
  infrapilot_ec2_ami = var.amazon_linux_ami_id == null ? nonsensitive(data.aws_ssm_parameter.infrapilot_al2023[0].value) : var.amazon_linux_ami_id
}}
""".encode()
    files["compute_options.tf"] = b"""variable "build_agent_instance_type" {
  description = "EC2 instance type for the Jenkins build agent"
  type        = string
}

variable "eks_node_instance_type" {
  description = "EC2 instance type for the EKS managed node group"
  type        = string
}
"""
    files["jenkins_agent_ssh.tf"] = b"""resource "aws_vpc_security_group_ingress_rule" "jenkins_controller_to_agents" {
  for_each = {
    build_agent  = aws_security_group.build_agent.id
    platform_ops = aws_security_group.platform_ops.id
  }

  security_group_id            = each.value
  referenced_security_group_id = aws_security_group.jenkins.id
  description                  = "SSH from the Jenkins controller"
  ip_protocol                  = "tcp"
  from_port                    = 22
  to_port                      = 22
}
"""
    key_pair_name = request.key_pair
    if request.ssh_public_key:
        key_hash = hashlib.sha256(request.ssh_public_key.encode()).hexdigest()[:12]
        key_pair_name = f"{prefix}-bootstrap-{key_hash}"
        files["bootstrap_key_pair.tf"] = f"""resource "aws_key_pair" "infrapilot_bootstrap" {{
  key_name   = var.key_pair_name
  public_key = {json.dumps(request.ssh_public_key)}
}}
""".encode()
    files["terraform.tfvars.json"] = encoded_json({
        "aws_region": request.region, "environment": request.environment, "vpc_cidr": "10.0.0.0/16",
        "public_subnets": {request.az_a: "10.0.0.0/20", request.az_b: "10.0.32.0/20"},
        "private_subnets": {request.az_a: "10.0.16.0/20", request.az_b: "10.0.48.0/20"},
        "admin_ip": request.admin_cidr, "key_pair_name": key_pair_name,
        "amazon_linux_ami_id": request.ami_id, "instance_type": request.host_type,
        "build_agent_instance_type": request.build_agent_type or request.host_type,
        "platform_ops_instance_type": request.ops_type,
        "eks_node_instance_type": request.eks_node_type,
    })
    return project_comments(files, request, "Terraform", TERRAFORM_NOTES)


def ansible_files(root, request):
    files = snapshot(root, "dp-ansible", ["ansible.cfg", "requirements.yml", "inventory", "playbooks", "roles"])
    # Terraform outputs are required at runtime. Remove the original environment's addresses.
    files.pop("inventory/group_vars/all/hosts.yml")
    inventory = "inventory/hosts-dev.yml"
    files[inventory] = re.sub(
        rb"(?m)^[ \t]+ansible_ssh_private_key_file:[^\r\n]*(?:\r?\n|$)", b"", files[inventory],
    )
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
    return project_comments(files, request, "Ansible", ANSIBLE_NOTES)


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
    if not configured and (request.existing_terraform is None or request.existing_ansible is None):
        raise ValueError("Ask the platform operator to configure the onboarding template checkouts.")
    root = Path(configured) if configured else Path(".")
    prefix = f"{request.name}-{request.environment}"
    terraform, terraform_dir, terraform_checkout = platform_source("terraform", request.existing_terraform)
    ansible, ansible_dir, ansible_checkout = platform_source("ansible", request.existing_ansible)
    files = {}
    used_templates = {}
    if request.existing_terraform is None:
        used_templates["dp-platform-infra"] = SOURCES["dp-platform-infra"]
        files.update({f"terraform/{path}": data for path, data in terraform_files(root, request, prefix).items()})
    if request.existing_ansible is None:
        used_templates["dp-ansible"] = SOURCES["dp-ansible"]
        files.update({f"ansible/{path}": data for path, data in ansible_files(root, request).items()})
    jenkins_job = request.existing_ansible.jenkins_job if request.existing_ansible else request.name

    values = {
        "IMAGE_REPOSITORY": request.dockerhub_repository, "PROJECT": request.name,
        "SONAR_PROJECT": request.sonar_project, "SONAR_ORGANIZATION": request.sonar_organization,
        "SNYK_ORGANIZATION": request.snyk_organization, "ARTIFACTORY_STAGE": "",
    }
    values["PUBLISH_IMAGE"] = render("publish_image.groovy", {"APP_REPOSITORY": request.repository}).rstrip()
    if request.artifactory:
        values.update(ARTIFACTORY_URL=request.artifactory.repository_url, ARTIFACTORY_USER=request.artifactory.username)
        values["ARTIFACTORY_STAGE"] = render("artifactory.groovy", values).rstrip()
    pipeline_header = (
        f"// Generated by InfraPilot for {request.repository} ({prefix}).\n"
        "// Jenkins builds and reports the image digest. InfraPilot owns preview deployment.\n"
    )
    files["app/Jenkinsfile"] = (pipeline_header + render("pipeline.groovy", values)).encode()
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

Generated by InfraPilot for `{request.repository}` in the `{request.environment}` environment.
See `project.json` for the template revisions and the selected platform sources.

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

Generated Terraform uses the selected region and two zones. Its state bucket
must already exist in that account and region. It references the selected
EC2 key pair or imports the supplied public key on apply. Review the resolved
EC2 image, target account, state and permissions before applying.
At apply time, provide the local SSH private key with `--ssh-key-file` and
the local Ansible Vault password file with `--vault-password-file`. SSH
authenticates Ansible to the EC2 instances. The Vault password lets Ansible
decrypt the configuration during first bootstrap while Jenkins is being
installed. Keep both files outside the repositories and the bundle.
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
