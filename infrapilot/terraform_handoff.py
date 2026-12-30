"""Map approved Terraform outputs to the preview bootstrap and inventory."""

import json
import re
import shutil
from contextlib import contextmanager
from ipaddress import IPv4Address
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field

from infrapilot.ansible_sources import PLAYBOOK_PATH

IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_-]*"
OutputPath = Annotated[str, Field(pattern=rf"^{IDENTIFIER}(?:\.[A-Za-z0-9_-]+)*$", max_length=180)]
HostAlias = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$", max_length=100)]
DEFAULT_INVENTORY = "inventory/hosts-dev.yml"


class HostOutputs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    public_ip: OutputPath
    private_ip: OutputPath


class HandoffMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    jenkins_controller: HostOutputs
    build_agent: HostOutputs
    platform_ops: HostOutputs
    aws_region: OutputPath
    eks_cluster_name: OutputPath | None = None
    eks_switch: str | None = Field(default="enable_eks_runtime", pattern=rf"^{IDENTIFIER}$", max_length=100)
    inventory_hosts: dict[HostAlias, OutputPath] = Field(default_factory=dict, max_length=60)

    @property
    def platform_hosts(self):
        return {role: getattr(self, role) for role in ("jenkins_controller", "build_agent", "platform_ops")}

    def paths(self, *, require_eks):
        paths = [self.aws_region, *self.inventory_hosts.values()]
        for host in self.platform_hosts.values():
            paths.extend((host.public_ip, host.private_ip))
        if require_eks:
            if not self.eks_cluster_name:
                raise ValueError("Map the EKS cluster name output or select an independent EKS target.")
            paths.append(self.eks_cluster_name)
        return paths

    def check_plan(self, plan, *, require_eks):
        check_output_paths(plan, self.paths(require_eks=require_eks))

    def resolve(self, payload, *, require_eks):
        if not isinstance(payload, dict):
            raise ValueError("Expected Terraform output -json with output names and metadata.")
        self.paths(require_eks=require_eks)

        def value(path):
            return read_output(payload, path)

        hosts = {
            role: {"public_ip": ipv4(value(host.public_ip), host.public_ip),
                   "private_ip": ipv4(value(host.private_ip), host.private_ip)}
            for role, host in self.platform_hosts.items()
        }
        region = value(self.aws_region)
        if not isinstance(region, str) or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", region):
            raise ValueError(f"Terraform output {self.aws_region} must resolve to an AWS region.")
        cluster = value(self.eks_cluster_name) if require_eks else None
        if require_eks and (not isinstance(cluster, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", cluster)):
            raise ValueError(f"Terraform output {self.eks_cluster_name} must resolve to an EKS cluster name.")
        return {
            "schema_version": 1, "aws_region": region, "hosts": hosts,
            "eks": {"cluster_name": cluster} if require_eks else None,
        }, {alias: ipv4(value(path), path) for alias, path in self.inventory_hosts.items()}


def check_output_paths(plan, paths):
    outputs = plan.get("output_changes") or {}
    for path in paths:
        root, _, remainder = path.partition(".")
        change = outputs.get(root)
        if not isinstance(change, dict) or change.get("actions") == ["delete"]:
            raise ValueError(f"The saved Terraform plan does not supply output {root}.")
        if change.get("after_sensitive"):
            raise ValueError(f"Terraform output {root} is marked sensitive.")
        value = change.get("after")
        if change.get("after_unknown"):
            continue  # Terraform supplies computed addresses after apply.
        if remainder:
            descend(value, remainder.split("."), path)
        elif value is None:
            raise ValueError(f"Terraform output {root} will be empty.")


def read_output(payload, path):
    name, *parts = path.split(".")
    entry = payload.get(name)
    if not isinstance(entry, dict) or "value" not in entry:
        raise ValueError(f"Terraform did not return mapped output {name}.")
    if entry.get("sensitive") is not False:
        raise ValueError(f"Terraform output {name} must be explicitly non-sensitive.")
    return descend(entry["value"], parts, path)


def ipv4(value, path):
    try:
        if not isinstance(value, str):
            raise ValueError()
        address = IPv4Address(value)
        if address.is_unspecified or address.is_loopback or address.is_link_local or address.is_multicast:
            raise ValueError()
    except ValueError:
        raise ValueError(f"Terraform output {path} must resolve to a routable IPv4 host address.") from None
    return str(address)


def descend(value, parts, path):
    for part in parts:
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError(f"Terraform output path {path} was not found.")
    if value is None:
        raise ValueError(f"Terraform output path {path} is empty.")
    return value


def read_handoff(project_config):
    if project_config is None:
        return None
    project = json.loads(project_config.read_text(encoding="utf-8"))
    mapping = project.get("terraform_handoff") if isinstance(project, dict) else None
    return HandoffMapping.model_validate(mapping) if mapping is not None else None


def mapped_inventory(text, overrides):
    try:
        inventory = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError("Host mapping needs a readable YAML inventory.") from error
    if not isinstance(inventory, dict):
        raise ValueError("Host mapping needs a YAML inventory of groups and hosts.")
    found = set()
    pending = list(inventory.values())
    visited = set()
    while pending:
        group = pending.pop()
        if not isinstance(group, dict) or id(group) in visited:
            continue
        visited.add(id(group))
        hosts = group.get("hosts")
        if isinstance(hosts, dict):
            for alias in overrides.keys() & hosts.keys():
                if hosts[alias] is None:
                    hosts[alias] = {}
                if not isinstance(hosts[alias], dict):
                    raise ValueError(f"The inventory entry for {alias} must be a YAML mapping.")
                hosts[alias]["ansible_host"] = overrides[alias]
                found.add(alias)
        children = group.get("children")
        if isinstance(children, dict):
            pending.extend(children.values())
    if missing := overrides.keys() - found:
        raise ValueError(f"Inventory aliases were not found: {', '.join(sorted(missing))}.")
    return yaml.safe_dump(inventory, sort_keys=False)


def read_inventory(checkout, inventory_path):
    path = checkout / inventory_path
    if not re.fullmatch(PLAYBOOK_PATH, inventory_path) or not path.is_file() or not path.resolve().is_relative_to(checkout):
        raise ValueError("The YAML inventory must be inside the selected Ansible checkout.")
    return path.read_text(encoding="utf-8")


@contextmanager
def stage_mapped_inventory(checkout, overrides, inventory_path=DEFAULT_INVENTORY):
    content = mapped_inventory(read_inventory(checkout, inventory_path), overrides)
    with TemporaryDirectory(prefix="infrapilot-mapped-inventory-") as directory:
        working = Path(directory) / "ansible"
        shutil.copytree(checkout, working, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        target = working / inventory_path
        if target.is_symlink() or not target.resolve().is_relative_to(working):
            raise ValueError("The mapped inventory must be a regular file in the private checkout copy.")
        target.write_text(content, encoding="utf-8")
        yield working
