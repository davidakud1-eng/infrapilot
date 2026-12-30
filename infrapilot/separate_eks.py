"""Plan an InfraPilot preview cluster in a Terraform root with its own state."""

import json
import re
import subprocess
from ipaddress import IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from infrapilot.preflight import KUBECONFIG_CONTEXT, NAMESPACE

TEMPLATE = Path(__file__).parent / "onboarding_templates" / "separate_eks"
REGION = r"^[a-z]{2}(?:-[a-z]+)+-[0-9]+$"
EKS_ARN = re.compile(
    r"arn:aws(?:-[a-z]+)*:eks:([a-z]{2}(?:-[a-z]+)+-[0-9]+):[0-9]{12}:cluster/([A-Za-z0-9][A-Za-z0-9_-]{0,99})"
)
CLUSTER_TYPES = {"aws_eks_cluster", "awscc_eks_cluster"}
ROLE = r"^arn:(aws(?:-[a-z]+)*):iam::([0-9]{12}):role/[A-Za-z0-9+=,.@_/-]+$"


class SeparateEKS(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    cluster_name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,49}$")
    aws_account: str = Field(pattern=r"^[0-9]{12}$")
    region: str = Field(max_length=30, pattern=REGION)
    api_cidrs: list[str] = Field(min_length=1, max_length=10)
    runner_role_arn: str = Field(default="", max_length=210)
    node_instance_type: str = Field(default="t3.medium", pattern=r"^[a-z][a-z0-9-]*\.[a-z0-9]+$", max_length=32)
    minimum_nodes: int = Field(default=1, ge=1, le=10)
    desired_nodes: int = Field(default=2, ge=1, le=10)
    maximum_nodes: int = Field(default=3, ge=1, le=10)

    @field_validator("api_cidrs")
    @classmethod
    def restricted_endpoints(cls, cidrs):
        try:
            networks = [IPv4Network(cidr, strict=True) for cidr in cidrs if "/" in cidr]
        except ValueError as error:
            raise ValueError("Use canonical IPv4 CIDRs for EKS API access.") from error
        if len(networks) != len(cidrs) or any(network.prefixlen == 0 for network in networks):
            raise ValueError("Supply specific IPv4 CIDRs for EKS API access.")
        if sum(network.num_addresses for network in set(networks)) >= 2**32:
            raise ValueError("Supply restricted IPv4 CIDRs for EKS API access.")
        return sorted({str(network) for network in networks})

    @model_validator(mode="after")
    def cluster_settings(self):
        if not self.minimum_nodes <= self.desired_nodes <= self.maximum_nodes:
            raise ValueError("Set separate EKS node counts in minimum, desired, maximum order.")
        if self.runner_role_arn:
            role = re.fullmatch(ROLE, self.runner_role_arn)
            if role is None or role[2] != self.aws_account:
                raise ValueError("Use an IAM role ARN from the selected cluster account.")
        return self


class AttachedEKS(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    cluster_arn: str = Field(max_length=220, pattern=rf"^{EKS_ARN.pattern}$")
    context: str = Field(max_length=256, pattern=rf"^{KUBECONFIG_CONTEXT}$")
    namespace: str = Field(max_length=63, pattern=rf"^{NAMESPACE}$")

    def verify_target(self, expected_uid=None):
        from infrapilot.jenkins_eks import verified_namespace, verify_existing_cluster

        verify_existing_cluster(self.cluster_arn, self.context)
        try:
            return verified_namespace(self.context, self.namespace, expected_uid)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Could not verify preview namespace access on the attached EKS cluster.") from error

    def applied_identity(self):
        region, cluster_name = EKS_ARN.fullmatch(self.cluster_arn).groups()
        return AppliedEKS(arn=self.cluster_arn, cluster_name=cluster_name, aws_region=region)


class AppliedEKS(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    cluster_name: str
    arn: str
    aws_region: str
    vpc_id: str | None = Field(default=None, pattern=r"^vpc-[a-f0-9]+$")

    def verify_selection(self, selection):
        parts = self.arn.split(":")
        if (len(parts) != 6 or parts[:3] not in (
            ["arn", "aws", "eks"], ["arn", "aws-us-gov", "eks"], ["arn", "aws-cn", "eks"],
        ) or parts[3:] != [selection.region, selection.aws_account, f"cluster/{selection.cluster_name}"]
                or self.aws_region != selection.region or self.cluster_name != selection.cluster_name):
            raise ValueError("The separate EKS output does not match the reviewed cluster, region and account.")


def load_eks_selection(project_config):
    if project_config is None:
        return None
    project = json.loads(project_config.read_text(encoding="utf-8"))
    if not isinstance(project, dict):
        raise ValueError("Use a project.json downloaded from InfraPilot.")
    separate, attached = project.get("separate_eks"), project.get("attached_eks")
    if separate is not None and attached is not None:
        raise ValueError("Choose one EKS source in project.json.")
    if separate is None and attached is None:
        return None
    selection = SeparateEKS.model_validate(separate) if separate is not None else AttachedEKS.model_validate(attached)
    sources = project.get("platform_sources")
    source = sources.get("terraform") if isinstance(sources, dict) else None
    if isinstance(selection, AttachedEKS) and isinstance(source, dict) and source.get("mode") == "generate":
        return selection, None
    if not isinstance(source, dict) or source.get("mode") != "existing":
        raise ValueError("Use a Project Setup manifest with the selected Terraform source.")
    from infrapilot.onboarding import ExistingSource

    return selection, ExistingSource.model_validate({key: source.get(key) for key in ("repository", "commit", "directory")})


def verify_selected_root(directory, source):
    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(directory), *args], capture_output=True, text=True,
                                  timeout=15, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Check out the Terraform commit selected in Project Setup before planning.") from error

    root = Path(git("rev-parse", "--show-toplevel")).resolve()
    if (root / source.directory).resolve() != directory or git("rev-parse", "HEAD") != source.commit:
        raise ValueError("The Terraform checkout must match the pinned commit and root in project.json.")


def managed_changes(plan):
    try:
        return [item for item in plan.get("resource_changes", []) if item["mode"] == "managed"]
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError("Terraform returned an unreadable plan for EKS review.") from error



def base_plan_mode(plan, *, require_bootstrap_output=True):
    changes = managed_changes(plan)
    if any(item.get("type") in CLUSTER_TYPES and item["change"].get("before") is not None for item in changes):
        return "preserve_existing"
    for item in changes:
        actions = item["change"]["actions"]
        if actions not in (["no-op"], ["create"], ["update"]):
            raise ValueError("Using an independent EKS target requires a base plan without deletions, replacements or state removals.")
        if item.get("type") in CLUSTER_TYPES and actions != ["no-op"]:
            raise ValueError("The selected Terraform still makes changes to its EKS cluster when the EKS switch is off.")
    if require_bootstrap_output:
        output = plan.get("output_changes", {}).get("infrapilot_bootstrap") or {}
        after, unknown = output.get("after"), output.get("after_unknown")
        if not isinstance(after, dict) or "eks" not in after or after["eks"] is not None or (
            unknown is True or isinstance(unknown, dict) and unknown.get("eks")
        ):
            raise ValueError("The base plan must expose infrapilot_bootstrap with EKS disabled before using an independent cluster.")
    return "original_eks_off"


def verify_preservation_plan(plan):
    changes = managed_changes(plan)
    if not any(item.get("type") in CLUSTER_TYPES and item["change"].get("before") is not None for item in changes):
        raise ValueError("The preservation plan must keep the original EKS cluster in state.")
    if any(item["change"]["actions"] != ["no-op"] or item.get("previous_address")
           or item["change"].get("importing") for item in changes):
        raise ValueError("This Terraform state already manages EKS. Keeping that cluster requires a no-change plan for the original stack.")


def stage_cluster_root(directory, selection):
    root = directory / "separate-eks"
    root.mkdir(mode=0o700)
    for name in ("main.tf", "addons.tf", "aws-load-balancer-controller-policy.json"):
        (root / name).write_bytes((TEMPLATE / name).read_bytes())
    (root / ".terraform.lock.hcl").write_bytes((TEMPLATE / "aws-provider.lock").read_bytes())
    (root / "preview.tfvars.json").write_text(json.dumps({"settings": selection.model_dump()}, indent=2) + "\n",
                                              encoding="utf-8")
    return root


def configure_managed_addons(cluster):
    from infrapilot.jenkins_eks import verify_existing_cluster
    from infrapilot.preview import command

    if not cluster.vpc_id:
        raise ValueError("The new cluster did not report its VPC for the load balancer controller.")
    with TemporaryDirectory(prefix="infrapilot-eks-") as private:
        config = str(Path(private) / "kubeconfig")
        try:
            command(
                "aws", "eks", "update-kubeconfig", "--region", cluster.aws_region,
                "--name", cluster.cluster_name, "--alias", cluster.arn, "--kubeconfig", config,
                "--no-cli-pager", timeout=35,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Could not configure temporary kubeconfig for the new EKS cluster.") from error
        verify_existing_cluster(cluster.arn, cluster.arn, kubeconfig=config)
        try:
            command(
                "helm", "upgrade", "--install", "aws-load-balancer-controller", "aws-load-balancer-controller",
                "--repo", "https://aws.github.io/eks-charts", "--version", "1.14.0",
                "--kubeconfig", config, "--kube-context", cluster.arn, "--namespace", "kube-system",
                "--atomic", "--timeout", "5m",
                "--set-string", f"clusterName={cluster.cluster_name}",
                "--set-string", f"region={cluster.aws_region}",
                "--set-string", f"vpcId={cluster.vpc_id}",
                "--set", "serviceAccount.create=true",
                "--set-string", "serviceAccount.name=aws-load-balancer-controller", timeout=330,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("The load balancer controller could not be installed on the new cluster. Check cluster access and Pod Identity.") from error
