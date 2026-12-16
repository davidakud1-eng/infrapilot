"""Read-only checks for the GitHub destinations proposed by onboarding."""

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from infrapilot.onboarding import ExistingAnsible, ExistingSource, GITHUB_REPOSITORY, SLUG

PIPELINE_PATH = "Jenkinsfile.infrapilot"


class GitHubReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(max_length=24, pattern=SLUG)
    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    github_owner: str | None = Field(default=None, pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
    visibility: Literal["private", "public"] = "private"
    existing_terraform: ExistingSource | None = None
    existing_ansible: ExistingAnsible | None = None


    @model_validator(mode="after")
    def owner_for_new_repositories(self):
        if (self.existing_terraform is None or self.existing_ansible is None) and self.github_owner is None:
            raise ValueError("Enter the GitHub account or organization for the new repositories.")
        return self


@dataclass(frozen=True)
class GitHubResponse:
    status: int
    data: dict | list


def request_github(endpoint, method="GET", payload=None):
    command = [
        "gh", "api", "--hostname", "github.com", "--include", "--method", method,
        "--header", "X-GitHub-Api-Version: 2026-03-10", endpoint,
    ]
    body = None
    if payload is not None:
        command += ["--input", "-"]
        body = json.dumps(payload)
    try:
        result = subprocess.run(
            command, input=body, capture_output=True, text=True, encoding="utf-8", timeout=15,
        )
    except FileNotFoundError as error:
        raise ValueError("Install GitHub CLI and sign in with gh auth login on the InfraPilot host.") from error
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as error:
        raise ValueError("The GitHub request did not finish. Check the connection and retry the same operation.") from error

    raw_headers, _, body = result.stdout.partition("\n\n")
    status = re.match(r"^HTTP/\S+ +([0-9]{3})\b", raw_headers)
    if status is None:
        raise ValueError("Connect GitHub CLI on the InfraPilot host with gh auth login and retry.")
    code = int(status[1])
    if code not in {200, 201}:
        return GitHubResponse(code, {})
    try:
        metadata = json.loads(body)
    except ValueError as error:
        raise ValueError("GitHub returned unreadable review metadata.") from error
    if not isinstance(metadata, (dict, list)):
        raise ValueError("GitHub returned unexpected review metadata.")
    return GitHubResponse(code, metadata)


def get_from_github(endpoint):
    response = request_github(endpoint)
    if not isinstance(response.data, dict):
        raise ValueError("GitHub returned unexpected review metadata.")
    return response


def check(status, detail):
    return {"status": status, "detail": detail}


def unavailable(response, subject):
    return check("blocked", f"{subject} could not be read with this GitHub connection (HTTP {response.status}).")


def owner_access(get, login, owner):
    if owner is None:
        return []
    account = get(f"users/{owner}")
    if account.status != 200:
        return [unavailable(account, "Destination owner")]
    if account.data.get("type") == "Organization":
        membership = get(f"user/memberships/orgs/{owner}")
        if membership.status != 200 or membership.data.get("state") != "active":
            return [check("review", "The organization is visible. Active membership and repo creation access could not be confirmed.")]
        return [check("review", "Organization membership is active. Repo creation and visibility still depend on organization policy.")]
    if account.data.get("login", "").lower() == login.lower():
        return [check("passed", "The destination is your personal account."),
                check("review", "The connection’s ability to create repositories is checked when publishing.")]
    return [check("blocked", "Choose your signed-in account or an organization where you can create repositories.")]


def new_repository_checks(get, repository):
    response = get(f"repos/{repository}")
    if response.status == 200:
        return [check("blocked", "A repository already exists at this name.")]
    if response.status == 404:
        return [check("review", "No repository at this name is visible to this connection. Recheck availability before creating it.")]
    return [unavailable(response, "Repository name availability")]


def existing_source_checks(get, component, source):
    repo = f"repos/{source.repository}"
    commit = get(f"{repo}/git/commits/{source.commit}")
    if commit.status != 200:
        return [unavailable(commit, "Pinned commit")]
    tree_sha = commit.data.get("tree", {}).get("sha", "")
    if commit.data.get("sha") != source.commit or not re.fullmatch(r"[a-f0-9]{40}", tree_sha):
        return [check("blocked", "GitHub did not return the requested pinned commit and tree.")]
    tree = get(f"{repo}/git/trees/{tree_sha}?recursive=1")
    if tree.status != 200:
        return [unavailable(tree, "Pinned repository tree")]
    if tree.data.get("truncated") or not isinstance(tree.data.get("tree"), list):
        return [check("review", "GitHub returned an incomplete file list. Check the root directory in the pinned checkout.")]

    prefix = "" if source.directory == "." else f"{source.directory}/"
    required = ("outputs.tf",) if component == "Terraform" else (
        "ansible.cfg", "inventory/hosts-dev.yml", "playbooks/site.yml",
    )
    files = {
        item.get("path") for item in tree.data["tree"]
        if item.get("type") == "blob" and item.get("mode") in {"100644", "100755"}
    }
    missing = [path for path in required if f"{prefix}{path}" not in files]
    if missing:
        return [check("blocked", f"Missing under the selected root: {', '.join(missing)}.")]
    return [check("passed", "The pinned commit and required files are visible."),
            check("review", "Run bootstrap preflight to verify the Terraform and Ansible handoff contract.")]


def application_checks(get, repository):
    repo = f"repos/{repository}"
    metadata = get(repo)
    if metadata.status != 200:
        return [unavailable(metadata, "Application repository")]
    if metadata.data.get("archived") or metadata.data.get("disabled"):
        return [check("blocked", "The app repository is archived or disabled.")]
    checks = [check("passed", "The app repository is visible.")]
    if metadata.data.get("permissions", {}).get("push") is True:
        checks.append(check("passed", "GitHub reports push access. Branch rules still apply."))
    else:
        checks.append(check("review", "This connection has no confirmed push access to the app repository."))
    branch = get(f"{repo}/branches/main")
    if branch.status != 200:
        return checks + [unavailable(branch, "The main branch required by the preset")]
    pipeline = get(f"{repo}/contents/{PIPELINE_PATH}?ref=main")
    if pipeline.status == 200:
        checks.append(check("review", "The InfraPilot pipeline file already exists on main. Review the conflict before publishing."))
    elif pipeline.status == 404:
        checks.append(check("review", "The proposed pull request adds a separate InfraPilot pipeline on main."))
    else:
        checks.append(unavailable(pipeline, "The Jenkinsfile on main"))
    return checks


def review(request, get=get_from_github):
    identity = get("user")
    login = identity.data.get("login")
    if identity.status != 200 or not isinstance(login, str) or not login:
        raise ValueError("GitHub identity could not be verified. Sign in with gh auth login and retry.")

    entries = []
    for component, suffix, source in (
        ("Terraform", "infra", request.existing_terraform),
        ("Ansible", "ansible", request.existing_ansible),
    ):
        if source is not None:
            entries.append({
                "component": component, "action": "reuse", **source.model_dump(),
                "checks": existing_source_checks(get, component, source),
            })
        else:
            repository = f"{request.github_owner}/{request.name}-{suffix}"
            checks = ([check("blocked", "The proposed repo name is already used by the application.")]
                      if repository.lower() == request.repository.lower()
                      else new_repository_checks(get, repository))
            entries.append({
                "component": component, "action": "create", "repository": repository,
                "visibility": request.visibility, "checks": checks,
            })
    entries.append({
        "component": "Application", "action": "pull_request", "repository": request.repository,
        "branch": "main", "path": PIPELINE_PATH, "checks": application_checks(get, request.repository),
    })
    owner = request.github_owner if any(entry["action"] == "create" for entry in entries) else None
    return {"login": login, "owner": owner, "owner_checks": owner_access(get, login, owner), "entries": entries}
