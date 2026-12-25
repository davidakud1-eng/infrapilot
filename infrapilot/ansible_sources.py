"""Locate Ansible checkouts on the bootstrap runner using the standard library."""

import json
import os
import re
import subprocess
from pathlib import Path


BOOTSTRAP_PLAYBOOK = "playbooks/site.yml"
PLAYBOOK_PATH = r"^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.ya?ml$"


def ansible_checkout(repo: Path, playbook: str | None = BOOTSTRAP_PLAYBOOK) -> Path:
    checkout = repo.resolve()
    required = ["ansible.cfg", "inventory/hosts-dev.yml"]
    if playbook is not None:
        if len(playbook) > 180 or not re.fullmatch(PLAYBOOK_PATH, playbook):
            raise ValueError("Enter a repository-relative YAML path for the Ansible bootstrap playbook.")
        required.append(playbook)
    for path in required:
        candidate = checkout / path
        if not candidate.is_file() or not candidate.resolve().is_relative_to(checkout):
            raise ValueError(f"The Ansible checkout is missing a local {path}.")
    return checkout


class MissingCheckout(ValueError):
    """A pinned source has to be made available to the local API."""


def git_read(checkout, *arguments):
    return subprocess.run(
        ["git", "-C", str(checkout), *arguments], check=True, capture_output=True, timeout=10,
    ).stdout


def pinned_checkout(source, *, working_tree=False):
    root = os.environ.get("INFRAPILOT_ONBOARDING_TEMPLATES")
    name = source.repository.split("/")[1]
    candidates = [Path(root) / name] if root else []
    if working_tree:
        candidates.extend((Path.cwd() / name, Path.home() / name, Path.cwd()))
    expected = source.repository.lower().removesuffix(".git")
    for checkout in candidates:
        try:
            if not checkout.is_dir():
                continue
            remote = git_read(checkout, "config", "--local", "--get", "remote.origin.url").decode().strip().lower()
            github_origin = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^?#]+)", remote)
            if github_origin is None or github_origin[1].removesuffix(".git") != expected:
                continue
            if working_tree:
                if git_read(checkout, "rev-parse", "HEAD").strip() != source.commit.encode():
                    continue
            elif git_read(checkout, "cat-file", "-t", source.commit).strip() != b"commit":
                continue
            return checkout
        except (OSError, subprocess.SubprocessError, UnicodeError):
            continue
    if working_tree:
        raise MissingCheckout("The selected Ansible repository and commit need to be checked out on the bootstrap runner.")
    raise MissingCheckout(
        f"Place a local checkout of {source.repository} named {name} in the templates directory and fetch the selected commit."
    )


def onboarding_ansible_checkout(source, *, project, repository, environment):
    if source is not None:
        checkout = pinned_checkout(source, working_tree=True).resolve()
        directory = (checkout / source.directory).resolve()
        if not directory.is_relative_to(checkout):
            raise ValueError("The selected Ansible root must stay inside the pinned checkout.")
        return directory

    configured = os.environ.get("INFRAPILOT_BOOTSTRAP_ANSIBLE_REPO")
    if configured:
        candidates = [Path(configured)]
    else:
        roots = [Path.cwd(), Path.home(), Path.home() / "Downloads"]
        downloads = os.environ.get("INFRAPILOT_BOOTSTRAP_DOWNLOADS")
        if downloads:
            roots.append(Path(downloads))
        templates = os.environ.get("INFRAPILOT_ONBOARDING_TEMPLATES")
        if templates:
            roots.insert(0, Path(templates))
        candidates = [
            path for root in roots for path in (
                root, root / "ansible", root / f"{project}-ansible",
                root / f"{project}-{environment}-onboarding" / "ansible",
            )
        ]

    matches = set()
    for candidate in candidates:
        if not (candidate / "ansible.cfg").is_file():
            continue
        manifest = candidate / "project.json"
        if not manifest.is_file() and candidate.name == "ansible":
            manifest = candidate.parent / "project.json"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            identity = data["project"], data["repository"], data["environment"]
            mode = data["platform_sources"]["ansible"]["mode"]
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if identity == (project, repository, environment) and mode == "generate":
            matches.add(candidate.resolve())

    if len(matches) == 1:
        return matches.pop()
    if matches:
        raise MissingCheckout("More than one matching Ansible checkout exists. Set INFRAPILOT_BOOTSTRAP_ANSIBLE_REPO on the runner.")
    raise MissingCheckout(
        "Set up the generated Ansible checkout on the bootstrap runner first. "
        "Open InfraPilot from the extracted bundle or set INFRAPILOT_BOOTSTRAP_ANSIBLE_REPO."
    )
