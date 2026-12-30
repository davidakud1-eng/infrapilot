"""Run a pinned Terraform and Ansible pair with its own inventory."""

import json
import os
import re
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from infrapilot.ansible_jenkins import scan_jenkins_roles, verify_jenkins_skip
from infrapilot.ansible_sources import PLAYBOOK_PATH, git_read
from infrapilot.jenkins import JOB_PATH
from infrapilot.evidence import IMAGE_REPOSITORY
from infrapilot.terraform_handoff import HostAlias, IDENTIFIER, OutputPath, ipv4, read_output, check_output_paths, stage_mapped_inventory

INVENTORY_PATH = r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*$"


MANAGED_VAULT_VARIABLES = ("vault_jenkins_admin_password", "vault_github_token", "vault_dockerhub_token")
MANAGED_CHECKOUT = "managed-jenkins"


class ManagedJenkins(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    controller_output: OutputPath
    agent_output: OutputPath
    agent_private_output: OutputPath
    dockerhub_username: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=80)
    vault_file: str = Field(pattern=r"^/[^\x00-\x1f]+\.ya?ml$", max_length=1024)

    @property
    def host_outputs(self):
        return {
            "jenkins_controller_public_ip": self.controller_output,
            "build_agent_public_ip": self.agent_output,
            "build_agent_private_ip": self.agent_private_output,
        }

    def addresses(self, payload):
        addresses = {key: ipv4(read_output(payload, path), path) for key, path in self.host_outputs.items()}
        controller = addresses["jenkins_controller_public_ip"]
        if controller in {addresses["build_agent_public_ip"], addresses["build_agent_private_ip"]}:
            raise ValueError("Choose different hosts for the Jenkins controller and build agent.")
        return addresses


class ExistingPair(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    inventory: Annotated[str, Field(pattern=INVENTORY_PATH, max_length=180)] | None = None
    inventory_hosts: dict[HostAlias, OutputPath] = Field(default_factory=dict, max_length=60)
    aws_region: OutputPath | None = None
    eks_cluster_name: OutputPath | None = None
    eks_switch: str | None = Field(default=None, pattern=rf"^{IDENTIFIER}$", max_length=100)
    managed_jenkins: ManagedJenkins | None = None
    jenkins_skip_tag: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_-]*$", max_length=80)
    jenkins_job: str = Field(pattern=JOB_PATH, max_length=240)
    image_repository: str = Field(pattern=IMAGE_REPOSITORY, max_length=400)

    @model_validator(mode="after")
    def explicit_yaml_for_mapping(self):
        if self.managed_jenkins:
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", self.jenkins_job):
                raise ValueError("Enter a top-level job name for the new Jenkins controller.")
            if not re.fullmatch(r"docker\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*/[a-z0-9]+(?:[._-][a-z0-9]+)*",
                                self.image_repository):
                raise ValueError("Provisioning Jenkins uses a Docker Hub image repository such as docker.io/company/app.")
        if self.jenkins_skip_tag in {"all", "always", "never", "tagged", "untagged"}:
            raise ValueError("Choose a dedicated Jenkins setup tag instead of a reserved Ansible tag.")
        if self.inventory_hosts and not (self.inventory and re.fullmatch(PLAYBOOK_PATH, self.inventory)):
            raise ValueError("Address mapping requires an explicit YAML inventory file.")
        return self

    def paths(self, *, require_eks):
        if require_eks and not (self.aws_region and self.eks_cluster_name):
            raise ValueError("Map the Terraform outputs for the EKS cluster name and AWS region.")
        paths = list(self.inventory_hosts.values())
        if self.managed_jenkins:
            paths.extend(self.managed_jenkins.host_outputs.values())
        if require_eks:
            paths.extend((self.aws_region, self.eks_cluster_name))
        return paths

    def check_plan(self, plan, *, require_eks):
        check_output_paths(plan, self.paths(require_eks=require_eks))

    def resolve(self, payload, *, require_eks):
        self.paths(require_eks=require_eks)
        addresses = {alias: ipv4(read_output(payload, path), path) for alias, path in self.inventory_hosts.items()}
        platform = {"managed_jenkins_hosts": self.managed_jenkins.addresses(payload)} if self.managed_jenkins else {}
        if not require_eks:
            return platform, addresses
        region = read_output(payload, self.aws_region)
        cluster = read_output(payload, self.eks_cluster_name)
        if not isinstance(region, str) or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", region):
            raise ValueError("The mapped AWS region output is invalid.")
        if not isinstance(cluster, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", cluster):
            raise ValueError("The mapped EKS cluster name output is invalid.")
        return {**platform, "aws_region": region, "eks": {"cluster_name": cluster}}, addresses


def checkout_root(directory, source, *, component):
    try:
        root = Path(os.fsdecode(git_read(directory, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))).resolve()
        commit = git_read(root, "rev-parse", "HEAD").decode().strip()
        origin = git_read(root, "config", "--local", "--get", "remote.origin.url").decode().strip()
        tracked_changes = git_read(root, "status", "--porcelain", "--untracked-files=no")
    except (OSError, subprocess.SubprocessError, UnicodeError) as error:
        raise ValueError(f"Check out the pinned {component} repository before bootstrap.") from error
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^?#]+)", origin, re.I)
    if (not match or match[1].lower().removesuffix(".git") != source["repository"].lower()
            or commit != source["commit"] or (root / source["directory"]).resolve() != directory
            or tracked_changes):
        raise ValueError(f"The {component} checkout must match the pinned repository, commit and root, with tracked changes committed.")
    return root


def checkout_path(checkout, path, *, file_only=False):
    candidate = checkout / path
    if not candidate.resolve().is_relative_to(checkout) or not (
        candidate.is_file() if file_only else candidate.exists()
    ):
        raise ValueError(f"The Ansible checkout is missing a local {path}.")
    return candidate


def verify_pair_ansible(checkout, playbook, pair, *, root=None, commit=None):
    if not re.fullmatch(PLAYBOOK_PATH, playbook):
        raise ValueError("Choose a repository-relative YAML playbook.")
    checkout_path(checkout, playbook, file_only=True)
    if pair.inventory:
        checkout_path(checkout, pair.inventory, file_only=bool(pair.inventory_hosts))
    if not pair.inventory or (checkout / "ansible.cfg").exists():
        checkout_path(checkout, "ansible.cfg", file_only=True)
    if pair.jenkins_skip_tag or pair.managed_jenkins:
        relative = checkout.relative_to(root)

        def read(path):
            try:
                return git_read(root, "show", f"{commit}:{(relative / path).as_posix()}").decode()
            except subprocess.CalledProcessError:
                return None

        check_pair_jenkins_source(read, playbook, pair)


def check_pair_jenkins_source(read, playbook, pair):
    if pair.jenkins_skip_tag:
        verify_jenkins_skip(read, playbook, pair.jenkins_skip_tag)
    elif pair.managed_jenkins:
        references, incomplete, _ = scan_jenkins_roles(read, playbook)
        if references:
            raise ValueError("Tag the playbook's Jenkins plays and provide their skip tag before provisioning a new Jenkins controller.")
        if incomplete:
            raise ValueError("The selected playbook has unresolved includes or role names. Verify its Jenkins setup with static playbook references before provisioning a new controller.")


def run_pair_playbook(checkout, root, playbook, pair, addresses, *, ssh_key_file, vault_password_file):
    with ExitStack() as stack:
        # Keep the repository layout available for playbooks that use sibling collections.
        if addresses:
            relative = checkout.relative_to(root)
            staged = stack.enter_context(stage_mapped_inventory(root, addresses, (relative / pair.inventory).as_posix()))
            checkout = staged / relative
        config = checkout / "ansible.cfg"
        env = {**os.environ, "LC_ALL": "C.UTF-8", "ANSIBLE_NOCOLOR": "1"}
        if config.is_file():
            env["ANSIBLE_CONFIG"] = str(config)
        else:
            env.pop("ANSIBLE_CONFIG", None)
        args = ["ansible-playbook"]
        if pair.inventory:
            args.extend(["-i", pair.inventory])
        if ssh_key_file:
            args.extend(["--private-key", str(ssh_key_file.resolve(strict=True))])
        if vault_password_file:
            args.extend(["--vault-password-file", str(vault_password_file.resolve(strict=True))])
        options = ["--skip-tags", pair.jenkins_skip_tag] if pair.jenkins_skip_tag else []
        result = subprocess.run([*args, playbook, *options, "--list-hosts"], cwd=checkout, env=env,
                                capture_output=True, text=True)
        if result.returncode:
            raise ValueError("Ansible could not list target hosts. Check the inventory, playbook and Vault access.")
        # Ansible's host listing includes plays even when all their tasks are skipped.
        hosts = set()
        skipped_plays = 0
        plays = re.split(r"(?m)^  play #\d+ ", result.stdout)[1:]
        for listed_play in plays:
            match = re.search(r"\bTAGS: \[([^\n]*)\]$", listed_play.splitlines()[0])
            tags = {tag.strip() for tag in match[1].split(",")} if match else set()
            if pair.jenkins_skip_tag and pair.jenkins_skip_tag in tags:
                skipped_plays += 1
                continue
            block = re.search(r"(?m)^ +hosts \(\d+\):[ \t]*\n((?: {6,}\S+ *\n)*)", listed_play)
            if block:
                hosts.update(block[1].split())
        if not plays and not pair.jenkins_skip_tag:
            # Some callbacks omit play headers.
            for block in re.finditer(r"(?m)^ +hosts \(\d+\):[ \t]*\n((?: {6,}\S+ *\n)*)", result.stdout):
                hosts.update(block[1].split())
        if pair.jenkins_skip_tag and not skipped_plays:
            raise ValueError("Ansible did not list any plays with the verified Jenkins skip tag.")
        if skipped_plays and skipped_plays == len(plays):
            return
        if not hosts or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:-]*", host) for host in hosts):
            raise ValueError("Ansible did not resolve usable hosts for the selected playbook and inventory after filtering.")
        pending = Path(stack.enter_context(TemporaryDirectory(prefix="infrapilot-connectivity-"))) / "preflight.json"
        pending.write_text(json.dumps([{
            "name": "Check preview infrastructure connectivity", "hosts": sorted(hosts), "gather_facts": False,
            "any_errors_fatal": True,
            "tasks": [{"name": "Wait for the inventory connection",
                       "ansible.builtin.wait_for_connection": {"timeout": 30}}],
        }]), encoding="utf-8")
        subprocess.run([*args, str(pending)], cwd=checkout, env=env, check=True)
        subprocess.run([*args, playbook, *options], cwd=checkout, env=env, check=True)
