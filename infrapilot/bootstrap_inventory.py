"""Translate the DP Terraform bootstrap output into approved Ansible variables."""

import json
from ipaddress import IPv4Address
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class HostAddresses(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    public_ip: IPv4Address
    private_ip: IPv4Address


class BootstrapHosts(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    jenkins_controller: HostAddresses
    build_agent: HostAddresses
    platform_ops: HostAddresses


class Cluster(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    cluster_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")


class TerraformBootstrap(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    schema_version: int = Field(ge=1, le=1)
    aws_region: str = Field(pattern=r"^[a-z]{2}(?:-[a-z]+)+-[0-9]+$", max_length=30)
    hosts: BootstrapHosts
    eks: Cluster | None


def render_inventory_vars(source: Path, *, require_eks: bool = False) -> str:
    with source.open("rb") as stream:
        contents = stream.read(16385)
    if len(contents) > 16384:
        raise ValueError("Expected the named infrapilot_bootstrap output, at most 16 KiB.")
    try:
        bootstrap = TerraformBootstrap.model_validate_json(contents)
    except ValidationError as error:
        fields = ", ".join(
            ".".join(map(str, item["loc"])) or "root"
            for item in error.errors(include_input=False, include_context=False, include_url=False)
        )
        raise ValueError(f"Invalid infrapilot_bootstrap output at {fields}.") from None

    if require_eks and bootstrap.eks is None:
        raise ValueError("This handoff requires EKS, but Terraform reported no EKS cluster.")

    extra_vars = {"eks_runtime_enabled": bootstrap.eks is not None}
    addresses = set()
    for role, host in bootstrap.hosts:
        for name, address in host:
            if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:
                raise ValueError(f"{role}.{name} must be a routable host address.")
            if address in addresses:
                raise ValueError("The bootstrap output contains duplicate host addresses.")
            addresses.add(address)
            extra_vars[f"{role}_{name}"] = str(address)
    if bootstrap.eks:
        extra_vars["aws_lbc_region"] = bootstrap.aws_region
        extra_vars["aws_lbc_cluster_name"] = bootstrap.eks.cluster_name
    return json.dumps(extra_vars, indent=2) + "\n"
