"""Read GitHub repository, branch, and file choices for project setup."""

import base64
import re
from urllib.parse import quote
from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK, PLAYBOOK_PATH
from infrapilot.bootstrap_vault import MAX_VAULT_BASE64, validate_encrypted_vault
from infrapilot.existing_pair import INVENTORY_PATH
from infrapilot.github_connections import GitHubLogin, GitHubSelection
from infrapilot.github_onboarding import get_from_github, request_github
from infrapilot.onboarding import GITHUB_REPOSITORY, PIPELINE_FILE

COMMIT = r"^[a-f0-9]{40}$"


class SourceChoicesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    action: Literal["repositories", "branches", "paths"]
    component: Literal["application", "terraform", "ansible", "jenkins", "vault"]
    repository: str | None = Field(default=None, max_length=181, pattern=GITHUB_REPOSITORY)
    commit: str | None = Field(default=None, pattern=COMMIT)
    existing_pair: bool = False
    page: int = Field(default=1, ge=1, le=100)
    github_connection: GitHubSelection | None = None
    owner: GitHubLogin | None = None

    @model_validator(mode="after")
    def check_selection(self):
        if self.component == "application" and self.action != "repositories":
            raise ValueError("Application discovery lists GitHub repositories.")
        if self.action != "repositories" and not self.repository:
            raise ValueError("Enter or choose the GitHub repository first.")
        if self.action == "paths" and self.component != "jenkins" and not self.commit:
            raise ValueError("Choose a branch or enter a full commit SHA first.")
        return self


def require_metadata(response, shape, subject):
    if response.status != 200 or not isinstance(response.data, shape):
        raise ValueError(f"Could not read {subject} from GitHub (HTTP {response.status}).")
    return response.data


def repository_tree(request, get):
    prefix = f"repos/{request.repository}"
    ref = "commits/main" if request.component == "jenkins" else f"git/commits/{request.commit}"
    data = require_metadata(get(f"{prefix}/{ref}"), dict, "the selected commit")
    if request.component == "jenkins":
        data = data.get("commit", {})
    elif data.get("sha") != request.commit:
        raise ValueError("GitHub did not return the selected commit.")
    tree = data.get("tree", {}).get("sha", "")
    if not re.fullmatch(COMMIT, tree):
        raise ValueError("GitHub did not identify the selected commit's file tree.")
    listing = require_metadata(get(f"{prefix}/git/trees/{tree}?recursive=1"), dict, "the selected file tree")
    if listing.get("truncated") or not isinstance(listing.get("tree"), list):
        raise ValueError("GitHub returned an incomplete file list. Enter the path manually for this repository.")
    return {
        entry["path"] for entry in listing["tree"]
        if entry.get("type") == "blob" and entry.get("mode") in {"100644", "100755"}
        and isinstance(entry.get("path"), str)
    }


def source_paths(component, files, *, existing_pair=False):
    if component == "jenkins":
        return {"paths": sorted(
            path for path in files if len(path) <= 180 and re.fullmatch(PIPELINE_FILE, path)
            and PurePosixPath(path).name.lower().startswith("jenkinsfile")
        )}

    if component == "terraform":
        directories = {
            str(PurePosixPath(path).parent) for path in files
            if len(path) <= 200 and re.fullmatch(PIPELINE_FILE, path)
            and PurePosixPath(path).name in {"main.tf", "main.tf.json", "outputs.tf"}
        }

        def standard(directory):
            prefix = "" if directory == "." else directory + "/"
            return {prefix + "outputs.tf", prefix + "variables.tf"} <= files

        return {"roots": [
            {"directory": directory}
            for directory in sorted(directories, key=lambda value: (not standard(value), value))
            if len(directory) <= 180 and (
                standard(directory)
                or str(PurePosixPath(directory) / "main.tf") in files
                or str(PurePosixPath(directory) / "main.tf.json") in files
            )
        ]}

    if existing_pair:
        roots = {str(PurePosixPath(path).parent) for path in files if path.rsplit("/", 1)[-1] == "ansible.cfg"}
        for path in files:
            parts = PurePosixPath(path).parts
            if re.fullmatch(PLAYBOOK_PATH, path) and "playbooks" in parts[:-1]:
                roots.add(str(PurePosixPath(*parts[:parts.index("playbooks")])))
        choices = []
        for directory in sorted(roots or {"."}):
            prefix = "" if directory == "." else directory + "/"
            paths = {path.removeprefix(prefix) for path in files if path.startswith(prefix)}
            playbooks = sorted(path for path in paths if len(path) <= 180 and re.fullmatch(PLAYBOOK_PATH, path)
                               and ("/" not in path or path.startswith("playbooks/")))
            inventories = sorted(path for path in paths if len(path) <= 180 and re.fullmatch(INVENTORY_PATH, path) and (
                path.startswith(("inventory/", "inventories/")) or PurePosixPath(path).stem == "hosts"
            ))
            choices.append({"directory": directory, "playbooks": playbooks, "inventories": inventories})
        return {"roots": choices}

    marker, required = "ansible.cfg", ("inventory/hosts-dev.yml",)
    roots = []
    for path in sorted(files):
        parent, _, name = path.rpartition("/")
        if name != marker or len(parent) > 180 or (parent and not re.fullmatch(PIPELINE_FILE, parent)):
            continue
        prefix = parent + "/" if parent else ""
        if not all(prefix + filename in files for filename in required):
            continue
        root = {"directory": parent or "."}
        if component == "ansible":
            paths = [
                file.removeprefix(prefix) for file in files if file.startswith(prefix + "playbooks/")
                and len(file) - len(prefix) <= 180 and re.fullmatch(PLAYBOOK_PATH, file)
            ]
            if not paths:
                continue
            root["playbooks"] = sorted(paths, key=lambda file: (file != BOOTSTRAP_PLAYBOOK, file))
        roots.append(root)
    return {"roots": roots}


def vault_paths(request, files, get):
    candidates = sorted(
        (path for path in files if len(path) <= 180 and re.fullmatch(PIPELINE_FILE, path)
         and PurePosixPath(path).suffix in {".yml", ".yaml"}),
        key=lambda path: ("vault" not in PurePosixPath(path).stem.lower(), path),
    )
    limit = 20
    partial = len(candidates) > limit
    paths = []
    for path in candidates[:limit]:
        response = get(f"repos/{request.repository}/contents/{quote(path)}?ref={request.commit}")
        data = response.data
        if (response.status != 200 or data.get("type") != "file" or data.get("encoding") != "base64"
                or not isinstance(data.get("content"), str)):
            partial = True
            continue
        encoded = "".join(data["content"].split())
        if len(encoded) > MAX_VAULT_BASE64:
            continue
        try:
            validate_encrypted_vault(base64.b64decode(encoded, validate=True))
        except ValueError:
            continue
        paths.append(path)
    return {"paths": sorted(paths), "partial": partial}


def discover_sources(request, *, get=get_from_github, get_list=request_github):
    if request.component == "vault" and request.action != "repositories":
        metadata = require_metadata(get(f"repos/{request.repository}"), dict, "the selected Vault repository")
        if metadata.get("private") is not True:
            raise ValueError("Select a private GitHub repository for the Vault file.")
    if request.action == "paths":
        files = repository_tree(request, get)
        if request.component == "vault":
            return vault_paths(request, files, get)
        return source_paths(request.component, files, existing_pair=request.existing_pair and request.component == "ansible")
    if request.action == "repositories":
        endpoint = "user/repos?sort=full_name&direction=asc&"
        if request.component == "vault":
            endpoint += "visibility=private&"
    else:
        endpoint = f"repos/{request.repository}/branches?"
    entries = require_metadata(
        get_list(f"{endpoint}per_page=100&page={request.page}"), list, "the source choices",
    )
    if request.action == "repositories":
        matches = [
            entry for entry in entries if re.fullmatch(GITHUB_REPOSITORY, entry.get("full_name", ""))
            and (request.component != "vault" or entry.get("private") is True)
            and (request.owner is None or entry["full_name"].split("/", 1)[0].lower() == request.owner.lower())
        ]
        hints = {"terraform": ("terraform", "infra", "iac"), "ansible": ("ansible", "playbook")}
        terms = hints.get(request.component, ())
        suggested = [
            entry["full_name"] for entry in matches
            if any(term in " ".join(str(entry.get(field) or "") for field in ("name", "language", "description")).lower()
                   for term in terms)
        ]
        choices = [entry["full_name"] for entry in matches]
    else:
        suggested = []
        choices = [
            {"name": entry["name"], "commit": entry["commit"]["sha"]} for entry in entries
            if isinstance(entry.get("name"), str) and re.fullmatch(COMMIT, entry.get("commit", {}).get("sha", ""))
        ]
    next_page = request.page + 1 if len(entries) == 100 and request.page < 100 else None
    return {"choices": choices, "next_page": next_page, "suggested": suggested}
