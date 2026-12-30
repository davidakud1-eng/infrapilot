"""The repository-local workflow and project contract for generated EKS previews."""

import base64
import hashlib
import re
from pathlib import Path

from infrapilot.catalog import REPOSITORY
from infrapilot.evidence import IMAGE_REPOSITORY

WORKFLOW_PATH = ".github/workflows/infrapilot-preview-build.yml"
TEMPLATE = Path(__file__).with_name("onboarding_templates") / "github_preview_build.yml"


def generated_project(repository):
    if not re.fullmatch(REPOSITORY, repository):
        raise ValueError("Enter the application repository as owner/name.")
    repository = repository.lower()
    image = f"ghcr.io/{repository}-preview"
    if not re.fullmatch(IMAGE_REPOSITORY, image):
        raise ValueError("The application repository name cannot be used as a GHCR image path.")
    project_id = "repo-" + hashlib.sha256(repository.encode()).hexdigest()[:32]
    return project_id, {
        "name": repository.split("/", 1)[1], "repository": repository,
        "provider": "github-actions", "source_path": ".", "port": 8080,
        "health_path": "/actuator/health", "image_repository": image,
    }


def verify_workflow_file(api, repository, revision):
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("GitHub did not report a full commit SHA for the generated workflow.")
    try:
        file = api(f"repos/{repository}/contents/{WORKFLOW_PATH}?ref={revision}")
    except ValueError as error:
        raise ValueError(f"Commit the generated {WORKFLOW_PATH} to {repository}'s main branch first.") from error
    encoded = file.get("content")
    if (file.get("type") != "file" or file.get("encoding") != "base64"
            or not isinstance(encoded, str) or len(encoded) > 32_768):
        raise ValueError("GitHub could not read the generated workflow file at the reviewed commit.")
    try:
        content = base64.b64decode("".join(encoded.split()), validate=True)
    except ValueError as error:
        raise ValueError("GitHub returned invalid generated workflow content.") from error
    if content.replace(b"\r\n", b"\n") != TEMPLATE.read_bytes().replace(b"\r\n", b"\n"):
        raise ValueError("The workflow on GitHub differs from the reviewed InfraPilot template. Use the generated file.")


def current_generated_revision(api, repository):
    branch = api(f"repos/{repository}/branches/main")
    revision = (branch.get("commit") or {}).get("sha", "")
    verify_workflow_file(api, repository, revision)
    return revision
