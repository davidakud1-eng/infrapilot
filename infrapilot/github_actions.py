"""Verify build evidence from an approved GitHub Actions workflow revision."""

import hashlib
import io
import json
import os
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from infrapilot import catalog
from infrapilot.evidence import BuildReport

ARTIFACT_NAME = "infrapilot-build-report"
REPORT_PATH = ARTIFACT_NAME + ".json"
WORKFLOW = ".github/workflows/github-app-build.yml"
MAX_ARCHIVE = 131_072
MAX_REPORT = 65_536


class ReportDownloadUnavailable(ValueError):
    """A temporary error fetching the verified artifact URL."""


def github_json(path):
    request = Request(
        f"https://api.github.com/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "InfraPilot"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            if not response.url.startswith("https://api.github.com/"):
                raise ValueError("Unexpected GitHub API response URL.")
            data = response.read(1_048_577)
    except HTTPError as error:
        raise ValueError(f"GitHub API returned HTTP {error.code}.") from error
    except (URLError, TimeoutError, OSError) as error:
        raise ValueError("Could not read the GitHub API.") from error
    if len(data) > 1_048_576:
        raise ValueError("GitHub metadata exceeds the allowed size.")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Unexpected GitHub API metadata.")
    return result


def approved_workflow():
    repository = os.environ.get("INFRAPILOT_GITHUB_REPOSITORY", "")
    revision = os.environ.get("INFRAPILOT_GITHUB_WORKFLOW_SHA", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9][A-Za-z0-9_.-]*", repository):
        raise ValueError("Configure the approved GitHub workflow repository as OWNER/REPO.")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Configure the approved InfraPilot workflow revision as a full commit SHA.")
    return repository, revision


def package_repository(repository):
    return catalog.resolve(catalog.DEFAULT_PROJECT, repository)["image_repository"]


def validate_run(run, run_id, repository, revision, *, workflow=WORKFLOW):
    attempt = run.get("run_attempt")
    if (
        run.get("id") != run_id or type(attempt) is not int or attempt < 1
        or run.get("path") != workflow or run.get("event") != "workflow_dispatch"
        or run.get("head_branch") != "main" or run.get("head_sha") != revision
        or (run.get("repository") or {}).get("full_name", "").lower() != repository.lower()
        or (run.get("head_repository") or {}).get("full_name", "").lower() != repository.lower()
    ):
        raise ValueError("The GitHub run does not match the approved workflow revision.")
    return attempt


def fetch_report(run_id, archive_path=None, *, metadata=github_json, project=None, workflow_pin=None, expected_attempt=None):
    if type(run_id) is not int or run_id < 1:
        raise ValueError("Enter a positive GitHub Actions run ID.")
    if workflow_pin:
        repository, revision, workflow = workflow_pin
    else:
        repository, revision = approved_workflow()
        workflow = WORKFLOW
    prefix = f"repos/{repository}/actions"
    run = metadata(f"{prefix}/runs/{run_id}")
    attempt = validate_run(run, run_id, repository, revision, workflow=workflow)
    if expected_attempt is not None and attempt != expected_attempt:
        raise ValueError("The GitHub run attempt changed before its report was downloaded.")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise ValueError("The GitHub Actions build must complete successfully.")

    listing = metadata(f"{prefix}/runs/{run_id}/artifacts?per_page=100")
    artifacts = listing.get("artifacts")
    if not isinstance(artifacts, list) or listing.get("total_count") != len(artifacts):
        raise ValueError("Could not verify the complete list of GitHub artifacts.")
    matches = [item for item in artifacts if isinstance(item, dict) and item.get("name") == ARTIFACT_NAME]
    if len(matches) != 1:
        raise ValueError("The run must contain exactly one InfraPilot report artifact.")
    artifact = matches[0]
    artifact_id, size, digest = (artifact.get(key) for key in ("id", "size_in_bytes", "digest"))
    workflow_run = artifact.get("workflow_run") or {}
    if (
        artifact.get("expired") is not False or type(artifact_id) is not int or artifact_id <= 0
        or type(size) is not int or not 0 < size <= MAX_ARCHIVE
        or not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
        or workflow_run.get("id") != run_id or workflow_run.get("head_sha") != revision
    ):
        raise ValueError("The InfraPilot artifact is expired or its metadata cannot be verified.")

    archive = load_archive(prefix, artifact_id, archive_path)
    if len(archive) != size or "sha256:" + hashlib.sha256(archive).hexdigest() != digest:
        raise ValueError("The report ZIP does not match GitHub's artifact size and SHA-256.")
    report = parse_archive(archive)
    project = project or catalog.resolve(catalog.DEFAULT_PROJECT, repository)
    if (
        report.provider != "github-actions" or report.policy != "local-github-actions"
        or report.build_id != f"{run_id}:{attempt}"
        or report.repository != project["repository"]
        or not report.image or report.image.split("@", 1)[0] != project["image_repository"]
    ):
        raise ValueError("The report does not match the approved run, policy, app, or image repository.")
    return report, {
        "source": "github-actions-api",
        "build_url": f"https://github.com/{repository}/actions/runs/{run_id}/attempts/{attempt}",
        "workflow_sha": revision,
        "artifact_id": artifact_id,
        "artifact_digest": digest,
    }


def load_archive(prefix, artifact_id, archive_path):
    if archive_path is not None:
        with archive_path.open("rb") as source:
            return source.read(MAX_ARCHIVE + 1)
    try:
        result = subprocess.run(
            ["gh", "api", "--hostname", "github.com", f"{prefix}/artifacts/{artifact_id}/zip"],
            capture_output=True, check=True, timeout=30,
        )
    except subprocess.TimeoutExpired as error:
        raise ReportDownloadUnavailable("GitHub did not finish sending the build report in time.") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or b"").decode("utf-8", errors="replace")
        if re.search(r"\b(?:HTTP(?: error)?|status(?: code)?)\s*[:=]?\s*(?:404|408|429|5[0-9]{2})\b", detail, re.I) or re.search(
            r"\b(?:connection reset|connection refused|timeout|timed out|temporary failure)\b", detail, re.I,
        ):
            raise ReportDownloadUnavailable("GitHub temporarily could not send the build report.") from error
        raise ValueError("Could not download the report. Check gh access or pass the downloaded ZIP with --archive.") from error
    except OSError as error:
        raise ValueError("Could not start gh. Check that it is installed and on PATH.") from error
    return result.stdout


def parse_archive(archive):
    try:
        with ZipFile(io.BytesIO(archive)) as zipped:
            entries = zipped.infolist()
            if len(entries) != 1 or entries[0].filename != REPORT_PATH or entries[0].file_size > MAX_REPORT:
                raise ValueError("Expected a single bounded InfraPilot JSON report in the ZIP.")
            with zipped.open(entries[0]) as source:
                return BuildReport.model_validate_json(source.read(MAX_REPORT + 1))
    except (BadZipFile, RuntimeError, NotImplementedError) as error:
        raise ValueError("Could not read the GitHub artifact ZIP.") from error
