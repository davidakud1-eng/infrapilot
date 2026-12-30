"""Read-only checks for the GitHub destinations proposed by onboarding."""

import base64
import json
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, Field, model_validator

from infrapilot.ansible_sources import BOOTSTRAP_PLAYBOOK
from infrapilot.github_connections import (
    GitHubSelection, connection_configs, github_environment, resolve_connection,
)
from infrapilot.onboarding import (
    GITHUB_REPOSITORY, NAME, SLUG, SONAR_KEY, ExistingAnsible, ExistingPipelinePath, ExistingSource, validate_platform_sources,
)

PIPELINE_PATH = "Jenkinsfile.infrapilot"


class GitHubReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    name: str = Field(max_length=24, pattern=SLUG)
    repository: str = Field(max_length=181, pattern=GITHUB_REPOSITORY)
    github_owner: str | None = Field(default=None, pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
    visibility: Literal["private", "public"] = "private"
    existing_terraform: ExistingSource | None = None
    mapped_terraform: bool = False
    existing_ansible: ExistingAnsible | None = None
    existing_pipeline_path: ExistingPipelinePath | None = None
    generated_pipeline_path: ExistingPipelinePath | None = None
    github_connection: GitHubSelection | None = None

    @model_validator(mode="after")
    def owner_for_new_repositories(self):
        validate_platform_sources(self.existing_terraform, self.existing_ansible)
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
            env=github_environment.get(),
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


@contextmanager
def use_connection(selection=None, *, check_name=None):
    name = selection.name if selection else check_name
    if name is None:
        # Preserve existing single-credential API callers. A host with named
        # credentials requires an explicit selection for GitHub operations.
        if connection_configs():
            raise ValueError("Choose and verify a GitHub connection first.")
        yield None
        return

    credential = resolve_connection(name)
    handle = github_environment.set(credential.environment)
    try:
        identity = get_from_github("user")
        login = identity.data.get("login")
        if identity.status != 200 or not isinstance(login, str) or not login:
            raise ValueError("GitHub could not verify this connection. Reconnect it on the InfraPilot host.")
        expected_logins = (selection.login if selection else None, credential.expected_login)
        if any(expected and login.lower() != expected.lower() for expected in expected_logins):
            raise ValueError("The GitHub connection now signs in as a different account. Verify the intended connection.")
        yield {"name": name, "login": login, "host": "github.com"}
    finally:
        github_environment.reset(handle)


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


def existing_source_checks(get, component, source, *, mapped_terraform=False):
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
        "ansible.cfg", "inventory/hosts-dev.yml", getattr(source, "playbook", None) or BOOTSTRAP_PLAYBOOK,
    )
    files = {
        item.get("path") for item in tree.data["tree"]
        if item.get("type") == "blob" and item.get("mode") in {"100644", "100755"}
    }
    if component == "Terraform" and mapped_terraform:
        if not any(
            isinstance(path, str) and path.startswith(prefix) and "/" not in path.removeprefix(prefix)
            and path.endswith((".tf", ".tf.json"))
            for path in files
        ):
            return [check("blocked", "No Terraform configuration files were found directly in the selected root.")]
        required = ()
    missing = [path for path in required if f"{prefix}{path}" not in files]
    if missing:
        return [check("blocked", f"Missing under the selected root: {', '.join(missing)}.")]
    return [check("passed", "The pinned commit and required files are visible."),
            check("review", "Run bootstrap preflight to verify the Terraform and Ansible handoff contract.")]


def app_file(get, repository, path, ref="main"):
    response = get(f"repos/{repository}/contents/{quote(path)}?{urlencode({'ref': ref})}")
    if response.status == 404:
        return None
    data = response.data
    if (response.status != 200 or not isinstance(data, dict) or data.get("encoding") != "base64"
            or not isinstance(data.get("content"), str) or len(data["content"]) > 350_000):
        raise ValueError(f"GitHub could not read the application file {path}.")
    try:
        return base64.b64decode("".join(data["content"].split()), validate=True).decode("utf-8")
    except (ValueError, UnicodeError) as error:
        raise ValueError(f"GitHub returned unreadable content for {path}.") from error


def check_existing_pipeline(get, repository, path, ref="main"):
    pipeline = app_file(get, repository, path, ref)
    if pipeline is None:
        raise ValueError(f"The existing Jenkins pipeline {path} was not found on main.")
    pipeline_code = re.sub(r"/\*.*?\*/|(?m:^[ \t]*//[^\n]*)", "", pipeline, flags=re.S)
    required = {"GIT_COMMIT", "INFRAPILOT_RUN_ID"}
    declared = set(re.findall(r"""\bname\s*:\s*['"](GIT_COMMIT|INFRAPILOT_RUN_ID)['"]""", pipeline_code))
    if not required <= declared or not re.search(
        r"""\barchiveArtifacts\s*(?:\(\s*)?(?:artifacts\s*:\s*)?['"]infrapilot-build-report\.json['"]""", pipeline_code,
    ):
        raise ValueError("The existing pipeline must declare GIT_COMMIT and INFRAPILOT_RUN_ID and archive infrapilot-build-report.json.")
    return pipeline


def read_release_settings(repository, get=get_from_github):
    settings = {}
    for path in ("sonar-project.properties", "pom.xml", "Jenkinsfile"):
        text = app_file(get, repository, path)
        if not text:
            continue
        text = re.sub(r"<!--.*?-->|(?m:^[ \t]*//[^\n]*)", "", text, flags=re.S)
        for setting, property_name, pattern in (
            ("sonar_project", "sonar.projectKey", SONAR_KEY),
            ("sonar_organization", "sonar.organization", NAME),
            ("snyk_organization", None, NAME),
        ):
            if setting in settings:
                continue
            if property_name:
                key = re.escape(property_name)
                matches = re.findall(
                    rf"""(?m)^\s*{key}\s*=\s*([^\s#]+)|<{key}>\s*([^<]+)\s*</{key}>|(?:^|[\s"'])-D{key}=["']?([^"'\s]+)""",
                    text,
                )
                values = {part.strip() for match in matches for part in match if part}
            elif path == "Jenkinsfile" and "snykSecurity" in text:
                values = set(re.findall(r"""\borganisation\s*:\s*['"]([^'"]+)['"]""", text))
            else:
                continue
            if len(values) == 1:
                value = values.pop()
                if len(value) <= (100 if setting == "sonar_project" else 80) and re.fullmatch(pattern, value):
                    settings[setting] = value
    default_snyk = os.environ.get("INFRAPILOT_SNYK_ORGANIZATION", "").strip()
    if len(default_snyk) <= 80 and re.fullmatch(NAME, default_snyk):
        settings.setdefault("snyk_organization", default_snyk)
    return settings


def application_checks(get, repository, existing_pipeline_path=None, generated_pipeline_path=PIPELINE_PATH):
    repo = f"repos/{repository}"
    metadata = get(repo)
    if metadata.status != 200:
        return [unavailable(metadata, "Application repository")]
    if metadata.data.get("archived") or metadata.data.get("disabled"):
        return [check("blocked", "The app repository is archived or disabled.")]
    checks = [check("passed", "The app repository is visible.")]
    if existing_pipeline_path:
        try:
            check_existing_pipeline(get, repository, existing_pipeline_path)
        except ValueError as error:
            return checks + [check("blocked", str(error))]
        return checks + [check("passed", "Found the existing pipeline, its preview parameters, and report archive step.")]

    if metadata.data.get("permissions", {}).get("push") is True:
        checks.append(check("passed", "GitHub reports push access. Branch rules still apply."))
    else:
        checks.append(check("review", "This connection has no confirmed push access to the app repository."))
    branch = get(f"{repo}/branches/main")
    if branch.status != 200:
        return checks + [unavailable(branch, "The main branch required by the preset")]
    pipeline = get(f"{repo}/contents/{quote(generated_pipeline_path)}?ref=main")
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
                "checks": existing_source_checks(get, component, source, mapped_terraform=request.mapped_terraform),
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
        "component": "Application", "action": "reuse_pipeline" if request.existing_pipeline_path else "pull_request",
        "repository": request.repository, "branch": "main",
        "path": request.existing_pipeline_path or request.generated_pipeline_path or PIPELINE_PATH,
        "checks": application_checks(
            get, request.repository, request.existing_pipeline_path, request.generated_pipeline_path or PIPELINE_PATH,
        ),
    })
    owner = request.github_owner if any(entry["action"] == "create" for entry in entries) else None
    return {"login": login, "owner": owner, "owner_checks": owner_access(get, login, owner), "entries": entries}
