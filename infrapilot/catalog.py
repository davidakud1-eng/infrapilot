"""Resolve operator-managed project entries shared by the API and build workflow."""

import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_PROJECT = "dp-mywebapp"
DEFAULT_WORKFLOW_REPOSITORY = "davidakud1-eng/infrapilot"
REPOSITORY = r"[A-Za-z0-9_-]+/[A-Za-z0-9][A-Za-z0-9_.-]*"


class JenkinsProject(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    job: str = Field(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9_. -]*(?:/[A-Za-z0-9_-][A-Za-z0-9_. -]*)*$")
    image_repository_env: str = Field(pattern=r"^INFRAPILOT_JENKINS_[A-Z0-9_]+_IMAGE_REPOSITORY$")


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    name: str = Field(min_length=1, max_length=80)
    repository: str = Field(pattern=rf"^(?:@workflow|{REPOSITORY})$")
    provider: Literal["github-actions"]
    jenkins: JenkinsProject | None = None
    image_package: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=100)
    source_path: str = Field(pattern=r"^(?:\.|[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)$")
    port: int = Field(ge=1, le=65535)
    health_path: str = Field(pattern=r"^/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$", max_length=100)


def projects():
    contents = json.loads(Path(__file__).with_name("projects.json").read_text(encoding="utf-8"))
    if contents["version"] != 1:
        raise ValueError("Unsupported project catalog version.")
    entries = contents["projects"]
    if any(not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", key) for key in entries):
        raise ValueError("Invalid project catalog ID.")
    parsed = {key: Project.model_validate(value) for key, value in entries.items()}
    if DEFAULT_PROJECT not in parsed or len({p.image_package for p in parsed.values()}) != len(parsed):
        raise ValueError("The catalog needs a default project and distinct image packages.")
    return parsed


def resolve(project_id, workflow_repository=None, *, profile="github-actions-kind"):
    workflow_repository = workflow_repository or os.environ.get(
        "INFRAPILOT_GITHUB_REPOSITORY", DEFAULT_WORKFLOW_REPOSITORY,
    )
    if not re.fullmatch(REPOSITORY, workflow_repository):
        raise ValueError("Configure a valid catalog workflow repository.")
    project = projects().get(project_id)
    if project is None:
        raise ValueError("Unknown project. Choose a project from the catalog.")
    repository = workflow_repository if project.repository == "@workflow" else project.repository
    if profile == "jenkins-kind":
        if project.jenkins is None:
            raise ValueError("The selected project has no Jenkins configuration.")
        return {
            "name": project.name, "repository": repository, "provider": "jenkins",
            "port": project.port, "health_path": project.health_path, **project.jenkins.model_dump(),
        }
    return {
        **project.model_dump(exclude={"jenkins"}),
        "repository": repository,
        "image_repository": f"ghcr.io/{workflow_repository.lower()}-{project.image_package}",
    }


def jenkins_project(request):
    project_id = request.get("project_id")
    if not project_id:
        return None
    if request.get("profile") != "jenkins-kind":
        raise ValueError("The selected project request does not use Jenkins.")
    project = resolve(project_id, profile="jenkins-kind")
    if project != request.get("project") or project["repository"] != request["repository"]:
        raise ValueError("The Jenkins catalog entry changed after submission. Review it and queue a new preview.")
    return project



if __name__ == "__main__":
    import sys

    if len(sys.argv) != 3:
        raise SystemExit("Usage: python -m infrapilot.catalog PROJECT_ID WORKFLOW_REPOSITORY")
    try:
        print(json.dumps(resolve(sys.argv[1], sys.argv[2])))
    except ValueError as error:
        raise SystemExit(str(error)) from error
