"""Read evidence and diagnose saved CI builds without returning raw console logs."""

import io
import json
import re
import subprocess
from threading import Thread
from typing import NamedTuple
from urllib.error import URLError
from urllib.parse import quote, unquote
from urllib.request import Request, build_opener
from zipfile import BadZipFile, ZipFile

from infrapilot.catalog import REPOSITORY
from infrapilot.generated_github_workflow import WORKFLOW_PATH as GENERATED_WORKFLOW
from infrapilot.github_actions import WORKFLOW, validate_run
from infrapilot.github_flow import api as github_api
from infrapilot.jenkins import JOB_PATH, RejectRedirects, get, jenkins_connection, jenkins_settings

MAX_ARCHIVE = 4 * 1024 * 1024
MAX_LOG = 8 * 1024 * 1024
MAX_FILES = 100
JENKINS_ARTIFACTS = {
    "infrapilot-build-report.json": ("InfraPilot build report", ()),
    "target/site/jacoco/jacoco.xml": ("JaCoCo XML", ("jacoco",)),
    "trivy-report.json": ("Trivy scan report", ("image_scan",)),
    ".infrapilot-release/trivy-local.json": ("Trivy local image scan", ("image_scan",)),
    ".infrapilot-release/trivy-published.json": ("Trivy published digest scan", ("image_scan",)),
    "snyk-report.json": ("Snyk scan report", ("snyk",)),
}
GITHUB_ARTIFACTS = {
    "infrapilot-build-report": ("InfraPilot build report", ()),
    "java-check-results": ("Coverage and image scan archive", ("jacoco", "image_scan")),
}

# Match explicit failure messages. A log hint does not change the recorded release decision.
FAILURES = (
    ("Sonar quality gate", r"quality gate.{0,90}\b(?:failed|failure|error)\b", "Review the failed conditions in the Sonar quality gate."),
    ("JaCoCo coverage", r"(?:jacoco|coverage).{0,100}\b(?:below|did not report|missing)\b", "Check the generated coverage report and the configured minimum."),
    ("Snyk dependency scan", r"\bsnyk\b.{0,90}\b(?:failed|fatal|vulnerabilities found)\b|found [1-9]\d* vulnerabilit", "Review the dependency scan and the configured severity threshold."),
    ("Trivy image scan", r"\btrivy\b.{0,90}\b(?:failed|fatal)\b|\bcritical:\s*[1-9]\d*", "Inspect the image scan findings and scanner output."),
    ("Test failures", r"tests run:.{0,140}\b(?:failures|errors):\s*[1-9]\d*|there are test failures", "Open the failed test cases in the CI test report."),
    ("Compilation", r"compilation (?:error|failure)|failed to execute goal.{0,100}maven-compiler-plugin", "Inspect the compiler diagnostics for the requested commit."),
    ("Artifact publication", r"failed to (?:deploy|transfer) artifacts?|maven-deploy-plugin.{0,90}(?:failed|error)", "Check the artifact repository target and publication credentials."),
    ("Registry access", r"(?:denied: requested access|authorization failed|authentication required|no basic auth credentials)", "Check the image repository and the CI identity’s registry access."),
    ("Command exit", r"process completed with exit code [1-9]\d*|script returned exit code [1-9]\d*", "A command exited unsuccessfully. Inspect the preceding messages in CI."),
)
SIGNALS = [(label, re.compile(pattern, re.I), advice) for label, pattern, advice in FAILURES]


def positive(value):
    return type(value) is int and value > 0


def jenkins_build(run):
    submission = run.get("jenkins_submission") or {}
    number = submission.get("build_number")
    job_url = submission.get("job_url")
    if not positive(number) or not isinstance(job_url, str) or submission.get("queue_state") != "assigned":
        raise ValueError("No numbered Jenkins build is recorded for this run.")
    base, _ = jenkins_connection(require_auth=False)
    if not job_url.startswith(f"{base}/job/"):
        raise ValueError("Configure the Jenkins controller recorded for this build on the InfraPilot API host.")
    parts = job_url[len(base) + 1:].split("/")
    if len(parts) % 2 or any(tag != "job" for tag in parts[::2]):
        raise ValueError("The recorded Jenkins job path is invalid.")
    path = "/".join(unquote(part) for part in parts[1::2])
    if not re.fullmatch(JOB_PATH, path):
        raise ValueError("The recorded Jenkins job path is invalid.")
    _, approved, auth = jenkins_settings(path)
    if approved != job_url:
        raise ValueError("The recorded Jenkins job does not match the configured controller.")
    build_url = f"{approved}/{number}/"
    opener = build_opener(RejectRedirects())
    metadata = json.loads(get(opener, build_url + "api/json?tree=number,building,result,artifacts%5BrelativePath%5D", auth))
    if not isinstance(metadata, dict) or metadata.get("number") != number:
        raise ValueError("Jenkins returned metadata for a different build.")
    if metadata.get("building") is not False or not metadata.get("result"):
        raise ValueError("Wait for this Jenkins build to finish before inspecting it.")
    return build_url, opener, auth, metadata


class GitHubBuild(NamedTuple):
    repository: str
    run_id: int
    revision: str
    latest_attempt: int
    attempt: int
    run_path: str
    attempt_path: str
    provenance: dict


def github_build(run):
    automation = run.get("automation") or {}
    target = automation.get("target") or {}
    evidence = run.get("build_evidence") or {}
    provenance = evidence.get("provenance") or {}
    run_id, repository = automation.get("github_run_id"), target.get("repository", "")
    if not positive(run_id) or not re.fullmatch(REPOSITORY, repository):
        raise ValueError("No GitHub Actions run is recorded for this preview.")
    generated = target.get("workflow_mode") == "generated"
    revision = automation.get("github_workflow_sha") if generated else target.get("workflow_sha")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("The recorded GitHub run has no approved workflow revision.")
    workflow = GENERATED_WORKFLOW if generated else WORKFLOW
    run_path = f"repos/{repository}/actions/runs/{run_id}"
    latest = github_api(run_path)
    latest_attempt = validate_run(latest, run_id, repository, revision, workflow=workflow)
    attempt = automation.get("github_attempt")
    if provenance.get("source") == "github-actions-api":
        stamp = re.fullmatch(rf"{run_id}:([1-9][0-9]*)", (evidence.get("report") or {}).get("build_id", ""))
        if stamp:
            recorded = int(stamp[1])
            if attempt is not None and attempt != recorded:
                raise ValueError("The saved build report belongs to a different GitHub run attempt.")
            attempt = recorded
    if attempt is None and latest_attempt == 1:
        attempt = 1
    if not positive(attempt) or attempt > latest_attempt:
        raise ValueError("The original GitHub attempt was not recorded. Open the run in GitHub to choose the attempt.")
    attempt_path = f"{run_path}/attempts/{attempt}"
    selected = latest if attempt == latest_attempt else github_api(attempt_path)
    if validate_run(selected, run_id, repository, revision, workflow=workflow) != attempt or selected.get("status") != "completed":
        raise ValueError("Wait for the recorded GitHub run attempt to finish before inspecting it.")
    return GitHubBuild(repository, run_id, revision, latest_attempt, attempt, run_path, attempt_path, provenance)


def ci_artifacts(run):
    profile = run["request"].get("profile", "")
    if profile.startswith("jenkins-") or run.get("jenkins_submission"):
        build_url, _, _, metadata = jenkins_build(run)
        paths = {
            item["relativePath"] for item in metadata.get("artifacts") or []
            if isinstance(item, dict) and isinstance(item.get("relativePath"), str)
        }
        return [
            {"label": label, "checks": checks, "url": f"{build_url}artifact/{quote(path, safe='/')}"}
            for path, (label, checks) in JENKINS_ARTIFACTS.items() if path in paths
        ]
    if profile.startswith("github-actions-"):
        build = github_build(run)
        found = []
        listing = github_api(f"{build.run_path}/artifacts?per_page=100")
        for item in listing.get("artifacts") or []:
            if not isinstance(item, dict) or item.get("expired") is not False or not positive(item.get("id")):
                continue
            origin = item.get("workflow_run") or {}
            name = item.get("name")
            if (not isinstance(name, str) or name not in GITHUB_ARTIFACTS
                    or origin.get("id") != build.run_id or origin.get("head_sha") != build.revision):
                continue
            # Lists are scoped to a run, not an attempt. A verified report has its own recorded ID.
            recorded_report = name == "infrapilot-build-report" and item["id"] == build.provenance.get("artifact_id")
            if not (build.latest_attempt == build.attempt == 1 or recorded_report):
                continue
            label, checks = GITHUB_ARTIFACTS[name]
            url = f"https://github.com/{build.repository}/actions/runs/{build.run_id}/artifacts/{item['id']}"
            found.append({"label": label, "checks": checks, "url": url})
        return found
    raise ValueError("This preview has no connected CI build.")


def read_jenkins_log(run):
    build_url, opener, auth, _ = jenkins_build(run)
    request = Request(build_url + "consoleText", headers={"Authorization": f"Basic {auth}", "Accept": "text/plain"})
    try:
        with opener.open(request, timeout=15) as response:
            log = response.read(MAX_LOG + 1)
    except (URLError, OSError) as error:
        raise ValueError("Could not read the Jenkins console. Check the API host’s job read access.") from error
    if len(log) > MAX_LOG:
        raise ValueError("This Jenkins console exceeds 8 MiB. Open the build in Jenkins to inspect the full log.")
    return [log]


def download_github_logs(path):
    data = []
    try:
        with subprocess.Popen(
            ["gh", "api", "--hostname", "github.com", path + "/logs"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            def read():
                data.append(process.stdout.read(MAX_ARCHIVE + 1))
                if len(data[0]) > MAX_ARCHIVE:
                    process.kill()

            reader = Thread(target=read, daemon=True)
            reader.start()
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise ValueError("GitHub did not finish sending the console archive in time.") from None
            finally:
                reader.join()
            if data and len(data[0]) > MAX_ARCHIVE:
                raise ValueError("This GitHub console archive exceeds 4 MiB. Open GitHub to inspect the full logs.")
            if process.returncode != 0 or not data or not data[0]:
                raise ValueError("Could not read the GitHub console. Check gh Actions access and log retention.")
    except OSError as error:
        raise ValueError("Could not start gh on the InfraPilot API host.") from error
    return data[0]


def read_github_log(run):
    data = download_github_logs(github_build(run).attempt_path)
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = [entry for entry in archive.infolist() if not entry.is_dir() and entry.filename.lower().endswith(".txt")]
            if len(entries) > MAX_FILES or sum(entry.file_size for entry in entries) > MAX_LOG:
                raise ValueError("The GitHub console exceeds the log analysis limit. Inspect the run in GitHub.")
            remaining = MAX_LOG
            logs = []
            for entry in entries:
                with archive.open(entry) as stream:
                    log = stream.read(remaining + 1)
                if len(log) > remaining:
                    raise ValueError("The GitHub console exceeds the log analysis limit. Inspect the run in GitHub.")
                logs.append(log)
                remaining -= len(log)
            return logs
    except (BadZipFile, NotImplementedError, RuntimeError, OSError) as error:
        raise ValueError("GitHub did not return a readable console archive.") from error


def diagnose(logs):
    findings = {}
    total = 0
    for index, log in enumerate(logs, 1):
        for total_in_log, raw in enumerate(log.splitlines(), 1):
            total += 1
            line = raw[:1500].decode("utf-8", errors="replace")
            for label, pattern, advice in SIGNALS:
                if pattern.search(line):
                    findings[label] = {"check": label, "hint": advice, "log": index, "line": total_in_log}
    return {
        "findings": sorted(findings.values(), key=lambda item: (item["log"], item["line"])),
        "log_count": len(logs), "lines_scanned": total,
    }


def analyze_ci_log(run):
    profile = run["request"].get("profile", "")
    if profile.startswith("jenkins-") or run.get("jenkins_submission"):
        return diagnose(read_jenkins_log(run))
    if profile.startswith("github-actions-"):
        return diagnose(read_github_log(run))
    raise ValueError("This preview has no connected CI build.")
