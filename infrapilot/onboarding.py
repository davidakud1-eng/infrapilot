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
from typing import Annotated, Literal
from urllib.parse import urlsplit
from shlex import quote
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import yaml

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from infrapilot.terraform_handoff import HandoffMapping
from infrapilot.existing_pair import MANAGED_CHECKOUT, ExistingPair
from infrapilot.separate_eks import AttachedEKS, SeparateEKS
from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK, PLAYBOOK_PATH
from infrapilot.bootstrap_vault import BUNDLED_VAULT, validate_encrypted_vault
from infrapilot.github_connections import GitHubSelection
from infrapilot.onboarding_aws import AWS_ACCOUNT_ID, STATE_BUCKET_NAME
from infrapilot.preview_job import DEFAULT_PREVIEW_SCRIPT, PreviewJob
from infrapilot.release_policy import JenkinsBindings, ReleasePolicy
from infrapilot.jenkins_templates import configure_generated_casc, managed_pipeline_values

SOURCES = {
    "dp-platform-infra": "98f24c34a0decf8ebc2793ec91cfc4b15442c2ee",
    "dp-ansible": "6f19fc4c00e7ed680dd39bdf12cfa04ff10f8f7b",
}
SLUG = r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
NAME = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$"
GITHUB_REPOSITORY = r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9][a-zA-Z0-9_.-]*$"
PIPELINE_FILE = r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*$"
VaultFilePath = Annotated[str, Field(max_length=1024, pattern=r"^/[^\x00-\x1f]+\.ya?ml$")]
ExistingPipelinePath = Annotated[str, Field(max_length=180, pattern=PIPELINE_FILE)]
SONAR_KEY = r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]*$"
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


class GitHubVault(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    path: str = Field(max_length=180, pattern=PIPELINE_FILE)
    connection: GitHubSelection

    @field_validator("path")
    @classmethod
    def yaml_file(cls, value):
        if not value.endswith((".yml", ".yaml")):
            raise ValueError("Select a repository-relative encrypted .yml or .yaml file.")
        return value


JENKINS_JOB_PATH = r"^[a-zA-Z0-9_-][a-zA-Z0-9_. -]*(?:/[a-zA-Z0-9_-][a-zA-Z0-9_. -]*)*$"


class ExistingAnsible(ExistingSource):
    playbook: str | None = Field(default=None, max_length=180, pattern=PLAYBOOK_PATH)
    jenkins_job: str | None = Field(
        default=None,
        max_length=180,
        pattern=JENKINS_JOB_PATH,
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


class EKSNodeScaling(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    minimum: int = Field(default=1, ge=0)
    desired: int = Field(default=2, ge=1)
    maximum: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def validate_order(self):
        if not self.minimum <= self.desired <= self.maximum:
            raise ValueError("EKS node counts must satisfy minimum ≤ desired ≤ maximum.")
        return self


def validate_platform_sources(terraform, ansible):
    if terraform is None and ansible is not None:
        raise ValueError("Choose generated Ansible with generated Terraform, or select existing Terraform for this Ansible source.")


class OnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(max_length=24, pattern=SLUG)
    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    environment: str = Field(max_length=20, pattern=SLUG)
    existing_terraform: ExistingSource | None = None
    separate_eks: SeparateEKS | None = None
    attached_eks: AttachedEKS | None = None
    terraform_handoff: HandoffMapping | None = None
    existing_pair: ExistingPair | None = None
    existing_ansible: ExistingAnsible | None = None
    generated_jenkins_job: str | None = Field(
        default=None, max_length=180, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$",
    )
    region: str = Field(default=DEFAULT_REGION, max_length=32, pattern=AWS_REGION)
    az_a: str | None = Field(default=None, max_length=33, pattern=AWS_ZONE)
    az_b: str | None = Field(default=None, max_length=33, pattern=AWS_ZONE)
    state_bucket: str | None = Field(default=None, pattern=STATE_BUCKET_NAME)
    aws_account: str | None = Field(default=None, pattern=AWS_ACCOUNT_ID)
    admin_cidr: str | None = Field(default=None, max_length=18)
    key_pair: str | None = Field(default=None, min_length=1, max_length=255)
    ssh_public_key: str | None = Field(default=None, max_length=8192)
    ami_id: str | None = Field(default=None, pattern=r"^ami-[0-9a-f]{17}$")
    host_type: InstanceType = "t3.medium"
    build_agent_type: InstanceType | None = None
    ops_type: InstanceType = "t3.large"
    eks_node_type: InstanceType = "t3.medium"
    eks_node_scaling: EKSNodeScaling = Field(default_factory=EKSNodeScaling)
    dockerhub_repository: str | None = Field(default=None, max_length=120, pattern=r"^[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*$")
    dockerhub_username: str | None = Field(default=None, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    dedicated_preview_job: bool = False
    existing_pipeline_path: ExistingPipelinePath | None = None
    generated_pipeline_path: ExistingPipelinePath | None = None
    jenkins_agent_label: str = Field(default="build-agent", pattern=NAME, max_length=80)
    existing_pipeline_services: list[Literal["sonar", "snyk", "artifactory"]] | None = None
    jenkins_admin_username: str | None = Field(default=None, pattern=NAME, max_length=80)
    jenkins_admin_password_variable: str = Field(default="vault_jenkins_admin_password", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=100)
    jenkins_admin_api_variable: str = Field(
        default="vault_jenkins_api_token", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=100,
        description="Deprecated compatibility field. Generated templates create the InfraPilot token during bootstrap.",
    )
    github_connection: GitHubSelection | None = None
    sonar_project: str | None = Field(default=None, max_length=100, pattern=SONAR_KEY)
    sonar_organization: str | None = Field(default=None, max_length=80, pattern=NAME)
    snyk_organization: str | None = Field(default=None, max_length=80, pattern=NAME)
    snyk_project: str | None = Field(default=None, max_length=100, pattern=NAME)
    duration: int = Field(default=4, ge=1, le=24)
    artifactory: Artifactory | None = None
    release_policy: ReleasePolicy | None = None
    jenkins_bindings: JenkinsBindings | None = None
    vault_file: VaultFilePath | None = None
    github_vault: GitHubVault | None = None

    @field_validator("ssh_public_key")
    @classmethod
    def validate_public_key(cls, value):
        return normalize_public_key(value) if value is not None else None

    @field_validator("state_bucket")
    @classmethod
    def validate_state_bucket(cls, value):
        if value and (".." in value or re.fullmatch(r"(?:[0-9]+\.){3}[0-9]+", value)):
            raise ValueError("Enter an S3 bucket name without consecutive periods or an IPv4 address.")
        return value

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
        validate_platform_sources(self.existing_terraform, self.existing_ansible)
        if self.existing_pair:
            if not self.existing_terraform or not self.existing_ansible:
                raise ValueError("Select both existing sources for an existing pair.")
            if any((self.terraform_handoff, self.dedicated_preview_job, self.vault_file, self.github_vault,
                    self.existing_pipeline_path, self.generated_pipeline_path, self.release_policy)):
                raise ValueError("An existing pair uses its own playbook, inventory and Jenkins job.")
            self.existing_pair.paths(require_eks=not (self.separate_eks or self.attached_eks))
        if not self.existing_pair and self.dockerhub_repository is None:
            raise ValueError("Enter the Docker Hub image repository.")
        if self.terraform_handoff:
            if self.existing_terraform is None:
                raise ValueError("Mapped outputs are available with existing Terraform.")
            self.terraform_handoff.paths(require_eks=self.separate_eks is None and self.attached_eks is None)
            if self.terraform_handoff.inventory_hosts and self.existing_ansible is None:
                raise ValueError("Inventory host overrides apply to an existing Ansible inventory.")
        if self.separate_eks is not None and self.attached_eks is not None:
            raise ValueError("Choose a single existing or separate EKS target.")
        if self.separate_eks is not None and self.existing_terraform is None:
            raise ValueError("Separate EKS is available with an existing Terraform source.")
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
        if self.existing_ansible is None and (self.jenkins_admin_username or "").lower() == "infrapilot-bot":
            raise ValueError("Choose a Jenkins admin username different from the InfraPilot service account.")
        if self.vault_file and self.github_vault:
            raise ValueError("Select one Vault source.")
        if self.existing_pipeline_path and (self.artifactory or self.release_policy):
            raise ValueError("Manage release checks and artifact publishing in the existing Jenkins pipeline.")
        if self.dedicated_preview_job and self.existing_pipeline_path is None and self.release_policy is None:
            raise ValueError("Select the release settings for the generated preview pipeline.")
        if (self.dedicated_preview_job and self.existing_pipeline_path and self.existing_ansible is None
                and self.existing_pipeline_services is None):
            raise ValueError("Confirm the Jenkinsfile integration mappings before generating Ansible.")
        if self.existing_pipeline_path and self.generated_pipeline_path:
            raise ValueError("Select a path for the existing or generated Jenkinsfile.")
        if self.existing_pipeline_services is not None and (
            not self.existing_pipeline_path or self.existing_ansible is not None
        ):
            raise ValueError("Existing Jenkinsfile mappings apply when InfraPilot generates Ansible for that file.")
        if self.jenkins_bindings is not None and self.binding_policy is None:
            raise ValueError("Jenkins bindings require generated pipeline settings or an existing Jenkinsfile integration selection.")
        if self.binding_policy is not None:
            self.bindings.check_unique(self.binding_policy)
        if self.existing_ansible is None and self.jenkins_admin_username is not None:
            names = self.vault_variables
            if len(names) != len(set(names)):
                raise ValueError("Use distinct Vault variables for Jenkins administration and service credentials.")
        if self.existing_pipeline_path is None and not self.existing_pair:
            policy = self.release_policy or ReleasePolicy()
            if policy.sonar and not (self.sonar_project and self.sonar_organization):
                raise ValueError("SonarCloud requires a project key and organization.")
            if policy.snyk and not self.snyk_organization:
                raise ValueError("Snyk requires an organization.")
            if self.release_policy is not None:
                if policy.artifactory != (self.artifactory is not None):
                    raise ValueError("Artifactory policy and repository settings must agree.")
        if self.existing_ansible is None and self.dockerhub_username is None:
            raise ValueError("Generated Ansible requires the Docker Hub login username for Jenkins.")
        if self.existing_ansible is not None and not (self.dedicated_preview_job or self.existing_pair):
            if self.generated_jenkins_job is not None or self.existing_ansible.jenkins_job is None:
                raise ValueError("Use the job configured in the selected Ansible repository.")
        return self

    @property
    def binding_policy(self):
        if self.existing_pipeline_services is not None:
            return ReleasePolicy(**{name: name in self.existing_pipeline_services for name in ("sonar", "snyk", "artifactory")})
        return self.release_policy

    @property
    def vault_variables(self):
        names = [binding.vault_variable for binding in self.bindings.enabled(self.binding_policy).values()] if self.binding_policy else []
        if self.existing_ansible is None and self.jenkins_admin_username is not None:
            names.append(self.jenkins_admin_password_variable)
        return names

    @property
    def bindings(self):
        return self.jenkins_bindings or JenkinsBindings()

    @property
    def jenkins_job(self):
        if self.existing_pair:
            return self.existing_pair.jenkins_job
        if self.dedicated_preview_job:
            return self.generated_jenkins_job or f"infrapilot-{self.name}-{self.environment}"
        if self.existing_ansible is not None:
            return self.existing_ansible.jenkins_job
        return self.generated_jenkins_job or self.name



    @property
    def preview_job(self):
        if not self.dedicated_preview_job:
            return None
        return PreviewJob(
            name=self.jenkins_job, repository=self.repository,
            script_path=self.existing_pipeline_path or self.generated_pipeline_path or DEFAULT_PREVIEW_SCRIPT,
            ansible_commit=self.existing_ansible.commit if self.existing_ansible is not None else None,
        )

    @property
    def pipeline_bundle_path(self):
        return f"app/{self.preview_job.script_path}" if self.preview_job else "app/Jenkinsfile"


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


def terraform_state_key(prefix):
    return f"{prefix}/terraform.tfstate"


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
            if path == "providers.tf" and request.aws_account:
                body = body.replace(
                    'provider "aws" {',
                    f'provider "aws" {{\n  allowed_account_ids = ["{request.aws_account}"]',
                    1,
                )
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
                body, updated = re.subn(
                    r"(?m)^  scaling_config \{\n    desired_size = 2\n    min_size += 1\n    max_size += 2\n  \}",
                    "  scaling_config {\n"
                    "    desired_size = var.eks_node_scaling.desired\n"
                    "    min_size     = var.eks_node_scaling.minimum\n"
                    "    max_size     = var.eks_node_scaling.maximum\n"
                    "  }",
                    body,
                )
                if updated != 1:
                    raise ValueError("The pinned EKS template must contain the expected node group scaling block.")
            body = body.replace("dp-platform/terraform.tfstate", "@STATE_KEY@")
            body = body.replace("/dp-platform/*", "/@STATE_PREFIX@/*")
            body = body.replace("dp-terraform-state-686953641182", "@STATE_BUCKET@")
            body = "".join(
                line if line.lstrip().startswith("#") else re.sub(r'(?<=[":/])dp-(?=[a-z])', f"{prefix}-", line)
                for line in body.splitlines(keepends=True)
            )
            body = body.replace("@STATE_KEY@", terraform_state_key(prefix))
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

variable "eks_node_scaling" {
  description = "Minimum, desired and maximum size of the EKS managed node group"
  type = object({
    minimum = number
    desired = number
    maximum = number
  })
  nullable = false
  default = {
    minimum = 1
    desired = 2
    maximum = 2
  }

  validation {
    condition = try(
      var.eks_node_scaling.minimum >= 0 &&
      var.eks_node_scaling.desired >= 1 &&
      var.eks_node_scaling.minimum <= var.eks_node_scaling.desired &&
      var.eks_node_scaling.desired <= var.eks_node_scaling.maximum &&
      alltrue([for count in values(var.eks_node_scaling) : floor(count) == count]),
      false
    )
    error_message = "Use whole EKS node counts with minimum >= 0, desired >= 1, and minimum <= desired <= maximum."
  }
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
        "eks_node_scaling": request.eks_node_scaling.model_dump(),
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
        f'  - name: "{request.jenkins_job}"\n'
        f'    repository_url: "https://github.com/{request.repository}.git"\n'
        '    infrapilot_parameters: true\n\n'
    ), defaults, count=1)
    defaults = defaults.replace('dockerhub_username: "kingdayve"',
                                f'dockerhub_username: "{request.dockerhub_username}"')
    defaults = defaults.replace('jenkins_api_token: "{{ vault_jenkins_api_token }}"\n', '')
    if "infrapilot_bot_username:" not in defaults:
        defaults = defaults.replace(
            'jenkins_admin_password: "{{ vault_jenkins_admin_password }}"\n',
            'jenkins_admin_password: "{{ vault_jenkins_admin_password }}"\n'
            'infrapilot_bot_username: "infrapilot-bot"\n'
            'infrapilot_bot_password: "{{ infrapilot_bot_generated_password }}"\n'
            'infrapilot_bot_token_file: "{{ jenkins_home }}/.infrapilot/api-token"\n',
            1,
        )
    if request.existing_pipeline_path:
        defaults = defaults.replace('jenkins_pipeline_script_path: "Jenkinsfile"',
                                    f'jenkins_pipeline_script_path: "{request.existing_pipeline_path}"')
    if request.jenkins_admin_username is not None:
        defaults = defaults.replace("jenkins_admin_username: kingdayve", f'jenkins_admin_username: "{request.jenkins_admin_username}"')
        defaults = defaults.replace("jenkins_admin_full_name: David Aku", f'jenkins_admin_full_name: "{request.jenkins_admin_username}"')
        admin_variables = {
            "vault_jenkins_admin_password": request.jenkins_admin_password_variable,
        }
        defaults = re.sub(r"\bvault_jenkins_admin_password\b",
                          lambda match: admin_variables[match[0]], defaults)
    files[path] = defaults.encode()

    plugins_path = "roles/jenkins/templates/plugins.txt.j2"
    plugins = files[plugins_path].decode().replace("\r\n", "\n")
    plugin_rows = {row.strip() for row in plugins.splitlines()}
    missing_plugins = [name for name in ("job-dsl", "role-strategy") if name not in plugin_rows]
    if missing_plugins:
        plugins = plugins.replace(
            "configuration-as-code\n",
            "configuration-as-code\n" + "\n".join(missing_plugins) + "\n",
            1,
        )
    if "junit" not in {row.strip() for row in plugins.splitlines()}:
        plugins = plugins.rstrip() + "\njunit\n"
    files[plugins_path] = plugins.encode()

    security_path = "roles/jenkins/templates/casc/10-security.yaml.j2"
    security = files[security_path].decode().replace("\r\n", "\n")
    admin_user = (
        '        - id: "{{ jenkins_admin_username }}"\n'
        '          name: "{{ jenkins_admin_full_name }}"\n'
        '          password: "{{ jenkins_admin_password }}"\n'
    )
    bot_user = (
        '        - id: "{{ infrapilot_bot_username }}"\n'
        '          name: "InfraPilot Automation"\n'
        '          password: "{{ infrapilot_bot_password }}"\n'
    )
    if admin_user not in security:
        raise ValueError("The pinned Jenkins security template could not be extended with the InfraPilot bot user.")
    if bot_user not in security:
        security = security.replace(admin_user, admin_user + bot_user, 1)
    legacy_authorization = (
        "  authorizationStrategy:\n"
        "    loggedInUsersCanDoAnything:\n"
        "      allowAnonymousRead: false\n"
    )
    authorization = """  authorizationStrategy:
    roleBased:
      roles:
        global:
          - name: "jenkins-admin"
            permissions: ["Overall/Administer"]
            entries:
              - user: {{ jenkins_admin_username | to_json }}
          - name: "infrapilot-read"
            permissions: ["Overall/Read"]
            entries:
              - user: {{ infrapilot_bot_username | to_json }}
        items:
{% for item in jenkins_pipeline_jobs %}
          - name: {{ ("infrapilot-preview-" ~ loop.index) | to_json }}
            pattern: {{ ("^" ~ (item.name | regex_escape) ~ "$") | to_json }}
            permissions: ["Job/Read", "Job/Build"]
            entries:
              - user: {{ infrapilot_bot_username | to_json }}
{% endfor %}
"""
    if legacy_authorization not in security:
        raise ValueError("The pinned Jenkins authorization template could not be configured.")
    files[security_path] = security.replace(legacy_authorization, authorization, 1).encode()

    jcasc_path = "roles/jenkins/tasks/jcasc.yml"
    jcasc = files[jcasc_path].decode().replace("\r\n", "\n")
    jcasc = jcasc.replace("    - 40-nodes.yaml.j2\n", "    - 40-nodes.yaml.j2\n    - 50-jobs.yaml.j2\n", 1)
    hook_tasks = """- name: Prepare InfraPilot token storage
  ansible.builtin.file:
    path: "{{ infrapilot_bot_token_file | dirname }}"
    state: directory
    owner: jenkins
    group: jenkins
    mode: "0700"

- name: Prepare the Jenkins initialization hook directory
  ansible.builtin.file:
    path: "{{ jenkins_home }}/init.groovy.d"
    state: directory
    owner: root
    group: jenkins
    mode: "0750"

- name: Install the InfraPilot token initialization hook
  ansible.builtin.template:
    src: infrapilot-token.groovy.j2
    dest: "{{ jenkins_home }}/init.groovy.d/80-infrapilot-token.groovy"
    owner: root
    group: jenkins
    mode: "0640"
  notify:
    - Restart Jenkins

"""
    jcasc = jcasc.replace("- name: Flush handlers\n", hook_tasks + "- name: Flush handlers\n", 1)
    files[jcasc_path] = jcasc.encode()
    files["roles/jenkins/templates/casc/50-jobs.yaml.j2"] = (TEMPLATE / "jenkins_jobs.yaml.j2").read_bytes()
    files["roles/jenkins/templates/infrapilot-token.groovy.j2"] = (TEMPLATE / "jenkins_token.groovy.j2").read_bytes()

    controller_path = "playbooks/jenkins_controller.yml"
    controller = files[controller_path].decode().replace("\r\n", "\n")
    if "infrapilot_bot_generated_password" not in controller:
        controller = controller.replace(
            "  gather_facts: true\n\n  roles:\n",
            "  gather_facts: true\n\n  pre_tasks:\n"
            "    - name: Generate the InfraPilot bot password\n"
            "      ansible.builtin.set_fact:\n"
            "        infrapilot_bot_generated_password: \"{{ lookup('password', '/dev/null length=48 chars=ascii_letters,digits') }}\"\n"
            "      no_log: true\n"
            "      when: infrapilot_bot_generated_password is not defined\n\n"
            "  roles:\n",
            1,
        )
    controller, removed = re.subn(
        r"(?ms)^    - name: Provision Jenkins pipeline jobs\n"
        r"      ansible\.builtin\.include_role:\n"
        r"        name: jenkins\n"
        r"        tasks_from: jobs\.yml\n\n?",
        "", controller,
    )
    if removed > 1:
        raise ValueError("The pinned Jenkins controller playbook contained duplicate REST job provisioning steps.")
    jcasc_include = (
        "    - name: Configure Jenkins with JCasC\n"
        "      ansible.builtin.include_role:\n"
        "        name: jenkins\n"
        "        tasks_from: jcasc.yml\n"
    )
    if jcasc_include + "        public: true\n" not in controller:
        if jcasc_include not in controller:
            raise ValueError("The pinned Jenkins controller playbook did not contain the expected JCasC task.")
        controller = controller.replace(jcasc_include, jcasc_include + "        public: true\n", 1)
    if "infrapilot_token_destination" not in controller:
        export_anchor = (
            "    - name: Verify Jenkins\n"
            "      ansible.builtin.include_role:\n"
            "        name: jenkins\n"
            "        tasks_from: verify.yml"
        )
        export_tasks = (
            "\n\n    - name: Wait for the InfraPilot token initialization hook\n"
            "      ansible.builtin.wait_for:\n"
            "        path: \"{{ infrapilot_bot_token_file }}\"\n"
            "        timeout: 120\n"
            "      when: infrapilot_token_destination is defined\n"
            "      no_log: true\n"
            "    - name: Fetch the generated token for the bootstrap runner\n"
            "      ansible.builtin.fetch:\n"
            "        src: \"{{ infrapilot_bot_token_file }}\"\n"
            "        dest: \"{{ infrapilot_token_destination }}\"\n"
            "        flat: true\n"
            "        fail_on_missing: true\n"
            "      when: infrapilot_token_destination is defined\n"
            "      no_log: true\n"
            "    - name: Restrict the exported token on the bootstrap runner\n"
            "      ansible.builtin.file:\n"
            "        path: \"{{ infrapilot_token_destination }}\"\n"
            "        mode: \"0600\"\n"
            "      delegate_to: localhost\n"
            "      become: false\n"
            "      when: infrapilot_token_destination is defined\n"
            "      no_log: true\n"
        )
        if export_anchor not in controller:
            raise ValueError("The pinned Jenkins controller playbook did not contain the expected verification task.")
        controller = controller.replace(export_anchor, export_anchor + export_tasks, 1)
    files[controller_path] = controller.encode()
    files["roles/jenkins/tasks/jobs.yml"] = (
        "---\n"
        "# Jenkins pipeline jobs are declared in casc/50-jobs.yaml.j2.\n"
        "- name: Jenkins jobs are managed by JCasC\n"
        "  ansible.builtin.debug:\n"
        "    msg: \"Jenkins pipeline jobs are managed by JCasC; REST job provisioning is disabled.\"\n"
    ).encode()

    if request.jenkins_agent_label != "build-agent":
        nodes = "roles/jenkins/templates/casc/40-nodes.yaml.j2"
        source = files[nodes]
        pattern = rb'(?m)(labelString: ")(build-agent[^"\r\n]*)"'

        def add_agent_label(match):
            labels = match[2].split()
            label = request.jenkins_agent_label.encode()
            if label not in labels:
                labels.append(label)
            return match[1] + b" ".join(labels) + b'"'

        files[nodes], count = re.subn(pattern, add_agent_label, source, count=1)
        if count != 1:
            raise ValueError("The generated Ansible build agent label could not be set.")
    path = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
    files[path] = re.sub(
        rb"(?s)    <org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>"
        rb".*?</org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>\n",
        b"", files[path], count=1,
    )
    path = "playbooks/platform_ops.yml"
    files[path] = files[path].replace(b"    - role: artifactory\n      tags:\n        - artifactory\n", b"")
    if request.binding_policy is not None:
        configure_generated_casc(files, request)
    elif request.artifactory is None and request.existing_pipeline_path is None:
        path = "roles/jenkins/templates/casc/20-credentials.yaml.j2"
        files[path] = re.sub(
            rb'(?m)^          - string:\n +scope: GLOBAL\n +id: "artifactory-token"\n'
            rb' +secret: "[^\n]+"\n +description: "[^\n]+"\n',
            b"", files[path], count=1,
        )
    return project_comments(files, request, "Ansible", ANSIBLE_NOTES)


def managed_jenkins_request(request):
    pair = request.existing_pair
    return request.model_copy(update={
        "existing_pair": None, "existing_ansible": None, "dedicated_preview_job": True,
        "generated_jenkins_job": pair.jenkins_job, "jenkins_admin_username": "admin",
        "dockerhub_repository": pair.image_repository.removeprefix("docker.io/"),
        "dockerhub_username": pair.managed_jenkins.dockerhub_username,
        "release_policy": ReleasePolicy(sonar=False, snyk=False, artifactory=False),
    })


def managed_jenkins_files(root, request):
    files = ansible_files(root, request)
    inventory_path = "inventory/hosts-dev.yml"
    inventory = yaml.safe_load(files[inventory_path])
    inventory["all"]["children"]["jenkins"]["hosts"]["jenkins-controller"].pop("private_ip", None)
    inventory["all"]["children"]["platform_ops"] = {"hosts": {}}
    files[inventory_path] = yaml.safe_dump(inventory, sort_keys=False).encode()

    nodes = "roles/jenkins/templates/casc/40-nodes.yaml.j2"
    agent, marker, _ = files[nodes].replace(b"\r\n", b"\n").partition(b'    - permanent:\n        name: "platform-ops"')
    if not marker:
        raise ValueError("The pinned Jenkins node template does not match the managed controller and build agent layout.")
    files[nodes] = agent.rstrip() + b"\n"
    for path in ("distribute.yml", "known_hosts.yml", "verify.yml"):
        key = f"roles/jenkins_ssh/tasks/{path}"
        files[key] = files[key].replace(b"groups['build_agents'] + groups['platform_ops']", b"groups['build_agents']")
    files["playbooks/site.yml"] = (TEMPLATE / "managed_jenkins_site.yml").read_bytes()
    roles = {"common", "docker", "git", "java", "jenkins", "jenkins_agent", "jenkins_ssh",
             "maven", "node_exporter", "trivy"}
    playbooks = {"playbooks/site.yml", "playbooks/build_agent.yml", "playbooks/jenkins_controller.yml"}
    return {
        name: data for name, data in files.items()
        if name in playbooks or name in {"ansible.cfg", "requirements.yml", ".gitignore", inventory_path,
                                          "inventory/group_vars/all/main.yml"}
        or (name.startswith("roles/") and name.split("/", 2)[1] in roles)
    }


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
    return {"mode": "existing", **source.model_dump(exclude_none=True)}, directory, instructions


def render_jenkinsfile(request):
    if request.existing_pipeline_path:
        raise ValueError("Choose Generate an InfraPilot Jenkinsfile to preview the generated script.")
    prefix = f"{request.name}-{request.environment}"
    values = {
        "IMAGE_REPOSITORY": request.dockerhub_repository, "PROJECT": request.name,
        "SONAR_PROJECT": request.sonar_project, "SONAR_ORGANIZATION": request.sonar_organization,
        "SNYK_ORGANIZATION": request.snyk_organization, "ARTIFACTORY_STAGE": "",
        "ARTIFACTORY_CREDENTIAL": "artifactory-token",
        "REPORT_STAGE": "",
        "ARTIFACTORY_RESULT": "",
        "BEFORE_IMAGE": "",
        "MANAGED_OPTIONS": "",
        "JENKINS_AGENT_LABEL": request.jenkins_agent_label,
        "LOCAL_SCAN": "",
    }
    if request.artifactory:
        values.update(ARTIFACTORY_URL=request.artifactory.repository_url, ARTIFACTORY_USER=request.artifactory.username)
    if request.release_policy is not None:
        values.update(managed_pipeline_values(request, values, render))
    else:
        values["VERIFY_APP"] = render("verify_legacy.groovy", values).rstrip()
        values["PUBLISH_IMAGE"] = render("publish_image.groovy", {
            "DOCKER_CREDENTIAL": "dockerhub-credentials",
            "IMAGE_STAGE": "Publish Verified InfraPilot Image",
            "IMAGE_TO_PUSH": '"infrapilot-app:$BUILD_NUMBER"',
            "SCAN_POST": "",
            "IMAGE_SCAN": render("scan_legacy.groovy", {"APP_REPOSITORY": request.repository}).rstrip(),
            "ARCHIVE": "                archiveArtifacts artifacts: 'infrapilot-build-report.json', onlyIfSuccessful: true",
        }).rstrip()
        if request.artifactory:
            values["MAVEN_DEPLOY"] = render("deploy_legacy.groovy", values).rstrip()
            values["ARTIFACTORY_STAGE"] = render("artifactory.groovy", values).rstrip()
    pipeline_header = (
        f"// Generated by InfraPilot for {request.repository} ({prefix}).\n"
        "// Jenkins builds and reports the image digest. InfraPilot owns preview deployment.\n"
    )
    return pipeline_header + render("pipeline.groovy", values)


def bundle(request, *, uploaded_vault=None):
    if uploaded_vault is not None:
        if request.existing_ansible is not None or request.vault_file or request.github_vault:
            raise ValueError("Choose a local Vault file with generated Ansible and no other Vault source.")
        validate_encrypted_vault(uploaded_vault)
    configured = os.environ.get("INFRAPILOT_ONBOARDING_TEMPLATES")
    managed = bool(request.existing_pair and request.existing_pair.managed_jenkins)
    if not configured and (request.existing_terraform is None or request.existing_ansible is None or managed):
        raise ValueError("Ask the platform operator to configure the onboarding template checkouts.")
    root = Path(configured) if configured else Path(".")
    prefix = f"{request.name}-{request.environment}"
    terraform, terraform_dir, terraform_checkout = platform_source("terraform", request.existing_terraform)
    ansible, ansible_dir, ansible_checkout = platform_source("ansible", request.existing_ansible)
    files = {}
    if uploaded_vault is not None:
        files[BUNDLED_VAULT.as_posix()] = uploaded_vault
        files[(BUNDLED_VAULT.parent / ".gitignore").as_posix()] = b"*\n"
    playbook_path = (request.existing_ansible.playbook if request.existing_ansible else None) or BOOTSTRAP_PLAYBOOK
    has_vault_config = uploaded_vault is not None or request.vault_file or request.github_vault
    mixed_sources = request.existing_terraform is not None and request.existing_ansible is None
    needs_project_config = (
        has_vault_config or request.jenkins_admin_username or request.dedicated_preview_job
        or request.separate_eks or request.attached_eks or request.terraform_handoff or request.existing_pair
        or mixed_sources
    )
    vault_arg = " --project-config ./project.json" if needs_project_config else ""
    playbook_arg = f' --ansible-playbook "{playbook_path}"' if playbook_path != BOOTSTRAP_PLAYBOOK else ""
    used_templates = {}
    if request.existing_terraform is None:
        used_templates["dp-platform-infra"] = SOURCES["dp-platform-infra"]
        files.update({f"terraform/{path}": data for path, data in terraform_files(root, request, prefix).items()})
    if request.existing_ansible is None:
        used_templates["dp-ansible"] = SOURCES["dp-ansible"]
        files.update({f"ansible/{path}": data for path, data in ansible_files(root, request).items()})

    managed_request = managed_jenkins_request(request) if managed else None
    if managed_request:
        used_templates["dp-ansible"] = SOURCES["dp-ansible"]
        files.update({f"{MANAGED_CHECKOUT}/{path}": data
                      for path, data in managed_jenkins_files(root, managed_request).items()})
        files[managed_request.pipeline_bundle_path] = render_jenkinsfile(managed_request).encode()
        pipeline_instructions = ""
    elif request.existing_pair:
        pipeline_instructions = f"Use the Jenkins job `{request.jenkins_job}` configured for this project."
    elif request.existing_pipeline_path:
        pipeline_instructions = f"Configure the Jenkins job to use the existing `{request.existing_pipeline_path}` on main."
    else:
        files[request.pipeline_bundle_path] = render_jenkinsfile(request).encode()
        pipeline_instructions = f"Place {request.pipeline_bundle_path}\nin the app repository through a reviewed change."
    preview_job = (managed_request or request).preview_job
    files["project.json"] = encoded_json({
        "schema_version": 1, "preset": "spring-boot-jenkins-eks", "template_commits": used_templates,
        "platform_sources": {"terraform": terraform, "ansible": ansible},
        **({"separate_eks": request.separate_eks.model_dump()} if request.separate_eks else {}),
        **({"attached_eks": request.attached_eks.model_dump()} if request.attached_eks else {}),
        **({"existing_pair": request.existing_pair.model_dump()} if request.existing_pair else {}),
        **({"terraform_handoff": request.terraform_handoff.model_dump()} if request.terraform_handoff else {}),
        **({"terraform_state": {
            "bucket": request.state_bucket, "region": request.region,
            "key": terraform_state_key(prefix),
            **({"aws_account": request.aws_account} if request.aws_account else {}),
        }} if request.existing_terraform is None else {}),
        "repository": request.repository, "project": request.name, "environment": request.environment,
        "app": {"port": 8080, "health_path": "/actuator/health", "preview_duration": request.duration},
        "jenkins": {
            **({"pipeline_mode": "existing"} if request.existing_pair and not managed else {}),
            "job": request.jenkins_job, "image_repository": (request.existing_pair.image_repository if request.existing_pair
                                                            else f"docker.io/{request.dockerhub_repository}"),
            **({"api_token_mode": "generated", "bot_username": "infrapilot-bot"}
               if request.existing_ansible is None or managed else {}),
            **({"pipeline_path": preview_job.script_path} if preview_job else {}),
            **({"pipeline_mode": "existing", "pipeline_path": request.existing_pipeline_path}
               if request.existing_pipeline_path else {}),
        },
        "artifactory": request.artifactory.model_dump() if request.artifactory else None,
        **({"preview_job": preview_job.model_dump(exclude_none=True)} if preview_job else {}),
        **({"vault_file": request.vault_file} if request.vault_file else {}),
        **({"github_vault": request.github_vault.model_dump()} if request.github_vault else {}),
        **({"bundled_vault": True} if uploaded_vault is not None else {}),
        **({"jenkins_vault_variables": request.vault_variables} if request.jenkins_admin_username else {}),
        **({
            "jenkins_bindings": {name: binding.model_dump()
                                 for name, binding in request.bindings.enabled(request.binding_policy).items()},
        } if request.binding_policy is not None else {}),
        **({"release_policy": managed_request.release_policy.model_dump()} if managed_request else
           {"release_policy": request.release_policy.model_dump()} if request.release_policy is not None else {}),
        **({"github_connection": request.github_connection.model_dump()} if request.github_connection else {}),
    })
    instructions = terraform_checkout + ansible_checkout
    checkout_steps = f"Check out the selected repositories from the extracted bundle directory.\n\n{instructions}\n" if instructions else ""
    release_instructions = ""
    artifact_instructions = (
        "Artifactory publishes Maven artifacts when enabled. Provide the Jenkins artifactory-token\n"
        "secret text credential with access to the selected HTTPS Maven repository.\n"
    )
    if request.release_policy is not None:
        artifact_instructions = ""
        active = request.bindings.enabled(request.release_policy)
        mappings = "\n".join(
            f"- {name}: Jenkins credential `{binding.credential_id}`, Vault variable `{binding.vault_variable}`."
            for name, binding in active.items()
        )
        release_instructions = f"""
## Jenkins release policy

Supply this reviewed project.json to the EKS worker with `--project-config`.
The generated Jenkinsfile archives schema 2 evidence for the selected checks.
Store the following values in the encrypted Ansible Vault. Put the password
file on the bootstrap runner and set `INFRAPILOT_BOOTSTRAP_VAULT_PASSWORD_FILE`
to its absolute path.

{mappings}
"""
    if request.existing_ansible is None:
        jenkins_auth_instructions = (
            "Generated Ansible creates Jenkins jobs through JCasC and generates the\n"
            "`infrapilot-bot` API token during first startup. No `vault_jenkins_api_token`\n"
            "is required. `bootstrap-apply` saves the token as `jenkins-api-token` in\n"
            "the run directory with mode 0600. Configure `INFRAPILOT_JENKINS_JOB` to\n"
            f"`{request.jenkins_job}`, `INFRAPILOT_JENKINS_USER` to `infrapilot-bot`, and\n"
            "`INFRAPILOT_JENKINS_TOKEN_FILE` to that protected file.\n"
        )
    else:
        jenkins_auth_instructions = (
            "Configure the bootstrap Jenkins HTTPS endpoint and credentials, and set\n"
            f"`INFRAPILOT_JENKINS_JOB` to `{request.jenkins_job}`.\n"
        )
    handoff_instructions = (
        "Confirm that each mapped Terraform output in project.json is exported by the selected root."
        if request.terraform_handoff else
        "Confirm the Terraform root exposes the named `infrapilot_bootstrap` output and accepts `enable_eks_runtime`."
    )
    files["README.md"] = f"""# {request.name} onboarding bundle

Generated by InfraPilot for `{request.repository}` in the `{request.environment}` environment.
See `project.json` for the template revisions and the selected platform sources.

The preset expects a Maven project and Dockerfile at the app root on main,
with port 8080 and GET /actuator/health returning UP. {pipeline_instructions}

## Platform sources

Terraform directory: `{terraform_dir}`. Ansible directory: `{ansible_dir}`.
The selected modes and pinned sources are recorded in project.json.

{checkout_steps}{handoff_instructions} Confirm the Ansible root uses the
InfraPilot inventory contract with `ansible.cfg`, `inventory/hosts-dev.yml`
and `{playbook_path}`. Configure the selected Ansible checkout with
its encrypted Vault and check that Jenkins provisions the configured app job
with `GIT_COMMIT` and `INFRAPILOT_RUN_ID`.

{jenkins_auth_instructions}
From Linux or WSL, create a reviewable plan using the selected directories:

    infrapilot bootstrap-plan --terraform-repo "{terraform_dir}" --ansible-repo "{ansible_dir}" --run-dir ./bootstrap-run --enable-eks{playbook_arg}{vault_arg}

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
Start the worker with `--register-setup {request.name} --setup-lifetime {request.duration}`.
Open **Projects** and select **Create preview** for the registered setup. To
submit from the CLI, use the setup ID printed by the worker:

    infrapilot submit FULL_APP_COMMIT_SHA --setup-id SETUP_ID

{artifact_instructions}""".encode()
    if mixed_sources:
        files["README.md"] += b"""
## Host compatibility check

After applying Terraform, bootstrap checks SSH, Python, passwordless sudo,
Amazon Linux 2023 on x86_64, systemd and the Python DNF bindings on the three
hosts selected for the generated Ansible roles. If a check fails, correct
the host or its runner access before retrying `bootstrap-apply`.
"""
    if request.existing_pair:
        inventory = request.existing_pair.inventory or "the Ansible configuration's default inventory"
        skip_jenkins = (
            f'The reviewed configuration skips plays tagged `{request.existing_pair.jenkins_skip_tag}`. '
            'The selected Jenkins job must already exist before bootstrap can apply Terraform.'
            if request.existing_pair.jenkins_skip_tag and not managed else ""
        )
        jenkins_steps = (
            f"""Place `app/Jenkinsfile.infrapilot` at `Jenkinsfile.infrapilot` on the app repository's
main branch through a reviewed change. Provide `vault_jenkins_admin_password`,
`vault_github_token` and `vault_dockerhub_token` in the encrypted runner Vault
at `{request.existing_pair.managed_jenkins.vault_file}`. Supply its password file
with `--managed-jenkins-vault-password-file` if it differs from the existing playbook's.
Install the Ansible collections with `ansible-galaxy collection install -r managed-jenkins/requirements.yml`.
Bootstrap installs Jenkins and a build agent on the mapped Amazon Linux 2023
x86-64 hosts. The controller must reach the agent's private address over SSH.
Set `INFRAPILOT_JENKINS_URL` to the new controller's HTTPS endpoint. HTTPS needs
to be configured separately. Bootstrap exports its own Jenkins API token.
"""
            if managed else
            f"""Set the runner's Jenkins HTTPS connection and credentials for
`{request.jenkins_job}`. The job must accept `GIT_COMMIT` and
`INFRAPILOT_RUN_ID` and archive `infrapilot-build-report.json`.
"""
        )
        files["README.md"] = f"""# {request.name} onboarding bundle

{checkout_steps}
Use `{playbook_path}` with `{inventory}`. InfraPilot applies the saved Terraform
plan, resolves inventory overrides if configured, checks the playbook's
inventory connections, and runs the playbook with the project's own variables.
{skip_jenkins}

{jenkins_steps}
    infrapilot bootstrap-plan --terraform-repo "{terraform_dir}" --ansible-repo "{ansible_dir}" --run-dir ./bootstrap-run --enable-eks{playbook_arg}{vault_arg}

Review the saved plan and use the printed SHA-256 with `bootstrap-apply`.
Supply `--ssh-key-file` or `--vault-password-file` if your playbook needs them.
Put connection settings used by the preflight in the inventory or Ansible
configuration. For a separate EKS cluster, approve both plans.

Set `INFRAPILOT_JENKINS_REPOSITORY` to `{request.repository}` on the worker, then run:

    infrapilot worker-jenkins-eks --bootstrap-run-dir ./bootstrap-run --project-config ./project.json --context EKS_CONTEXT --namespace PREVIEW_NAMESPACE --image-repository {request.existing_pair.image_repository} --register-setup {request.name} --setup-lifetime {request.duration}

Use the reviewed context and namespace for an attached cluster. Otherwise,
use the cluster ARN as the kubeconfig context and an existing preview namespace.
""".encode()
    if release_instructions:
        files["README.md"] += release_instructions.encode()
    if request.terraform_handoff:
        files["README.md"] += b"""
## Mapped Terraform outputs

The reviewed project.json maps non-sensitive Terraform outputs to the
existing bootstrap roles. Use dot-separated keys and zero-based list indexes,
such as `hosts.controller.public_ip` and `worker_ips.0`.
When no EKS switch is specified, Terraform uses the source's own settings.
The worker consumes the normalized handoff written by bootstrap-apply.
Inventory address overrides target aliases in inventory/hosts-dev.yml
and apply to a private copy during Ansible bootstrap.
"""
    if request.attached_eks:
        target = request.attached_eks
        files["README.md"] += f"""
## Existing EKS attached to the provisioned platform

The bootstrap worker verifies the EKS ARN `{target.cluster_arn}`, the context
`{target.context}` and the existing namespace `{target.namespace}` before
applying the base plan. The selected Terraform supplies the platform hosts.
The bootstrap keeps legacy Kubernetes add-on roles idle for the attached
cluster. Use the reviewed target when starting the worker:

    infrapilot worker-jenkins-eks --bootstrap-run-dir ./bootstrap-run --project-config ./project.json --context {quote(target.context)} --namespace {target.namespace} --image-repository docker.io/{request.dockerhub_repository} --register-setup {request.name} --setup-lifetime {request.duration}
""".encode()
    if request.separate_eks:
        files["README.md"] += f"""
## Separate preview EKS cluster

Project Setup selected `{request.separate_eks.cluster_name}` in
`{request.separate_eks.region}`. The existing Terraform checkout supplies
the infrastructure hosts. InfraPilot plans the separate cluster in a dedicated
VPC with private worker subnets and a restricted API endpoint. It stores
the cluster Terraform state under `bootstrap-run/separate-eks/`.
Keep the run directory protected and available for future management.

Review the base and separate EKS plans printed by bootstrap-plan. The base
plan either leaves the original EKS switch off or keeps the existing stack
with a no-change plan. Approve both saved plans explicitly:

    infrapilot bootstrap-apply --run-dir ./bootstrap-run --approve-sha256 BASE_SHA --approve-eks-sha256 EKS_SHA

Supply the same SSH and Vault options described above. InfraPilot gives
Ansible the selected cluster ARN, name and region under
`infrapilot_selected_eks`, while the host bootstrap keeps legacy Kubernetes
add-on roles disabled. The separate cluster carries the original EKS Pod Identity, EBS CSI, and load
balancer controller policy setup. Bootstrap installs the controller with a
temporary kubeconfig pinned to the new cluster.

Use the AWS identity authorized on the new cluster to configure the worker
kubeconfig. Replace CLUSTER_ARN with separate_eks_arn from bootstrap.json.

    aws eks update-kubeconfig --region {request.separate_eks.region} --name {request.separate_eks.cluster_name} --alias CLUSTER_ARN
    kubectl --context CLUSTER_ARN create namespace infrapilot-preview
    infrapilot worker-jenkins-eks --bootstrap-run-dir ./bootstrap-run --project-config ./project.json --context CLUSTER_ARN --namespace infrapilot-preview --image-repository docker.io/{request.dockerhub_repository} --register-setup {request.name} --setup-lifetime {request.duration}

Use the namespace creation command if the namespace does not yet exist.
The cluster and its NAT gateway stay allocated after individual previews
expire. Keep the separate Terraform root and its state to manage their lifecycle.
""".encode()
    if uploaded_vault is not None:
        files["README.md"] += (
            b"\n## Private Vault file\n\n"
            b"Keep private/vault.yml next to project.json in the extracted bundle. "
            b"Extract the bundle on the bootstrap runner and use its protected password file. "
            b"Keep the private directory out of any repository.\n"
        )
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for path, data in sorted(files.items()):
            if path == BUNDLED_VAULT.as_posix():
                entry = ZipInfo(path)
                entry.create_system = 3
                entry.external_attr = 0o100600 << 16
                archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
            else:
                archive.writestr(path, data)
    return output.getvalue()


def render(filename, values):
    return re.sub(r"@@([A-Z_]+)@@", lambda match: values[match[1]],
                  (TEMPLATE / filename).read_text(encoding="utf-8"))
