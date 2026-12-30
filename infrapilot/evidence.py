"""Normalize reports from an operator-selected local file."""

import json
from typing import Literal

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from infrapilot.db import connect
from infrapilot.release_policy import ReleasePolicy

REQUIRED_CHECKS = ("tests", "jacoco", "sonar", "snyk", "image_scan")
LOCAL_CHECKS = ("tests", "jacoco", "image_scan")
NAME_PART = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
REPOSITORY_PART = rf"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?(?:/{NAME_PART})+"
IMAGE_REPOSITORY = rf"^{REPOSITORY_PART}$"
IMAGE_REF = rf"^{REPOSITORY_PART}@sha256:[0-9a-f]{{64}}$"
Outcome = Literal["pass", "fail", "error", "skipped"]


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    outcome: Outcome
    image: str | None = Field(default=None, pattern=IMAGE_REF, max_length=512)


class BuildReport(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    schema_version: Literal[1]
    policy: Literal["local-jenkins", "local-github-actions"] | None = None
    provider: Literal["jenkins", "github-actions"]
    build_id: str = Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9._:/#-]+$")
    repository: str = Field(max_length=180, pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$")
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    image: str | None = Field(default=None, pattern=IMAGE_REF, max_length=512)
    checks: dict[str, Check] = Field(max_length=25)


class MeasuredCheck(Check):
    executed: int | None = Field(default=None, ge=0)
    covered_lines: int | None = Field(default=None, ge=0)
    missed_lines: int | None = Field(default=None, ge=0)
    covered_branches: int | None = Field(default=None, ge=0)
    missed_branches: int | None = Field(default=None, ge=0)


class JenkinsReleaseReport(BuildReport):
    schema_version: Literal[2]
    policy: None = None
    provider: Literal["jenkins"]
    release_policy_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    run_id: str = Field(pattern=r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")
    checks: dict[str, MeasuredCheck] = Field(max_length=25)


def parse_jenkins_report(data):
    report = json.loads(data) if isinstance(data, (str, bytes)) else data
    schema = JenkinsReleaseReport if isinstance(report, dict) and report.get("schema_version") == 2 else BuildReport
    return schema.model_validate(report)


def evaluate(report, approved_policy=None):
    policy = ReleasePolicy.model_validate(approved_policy) if approved_policy is not None else None
    required = policy.required_checks if policy else LOCAL_CHECKS if report.policy else REQUIRED_CHECKS
    blockers = {
        name: report.checks[name].outcome if name in report.checks else "missing"
        for name in required
        if name not in report.checks or report.checks[name].outcome != "pass"
    }
    if report.policy and report.policy != f"local-{report.provider}":
        blockers["policy"] = "provider_mismatch"
    if report.schema_version == 2:
        if policy is None or report.release_policy_id != policy.fingerprint:
            blockers["policy"] = "unapproved_or_changed"
        tests = report.checks.get("tests")
        if tests and tests.outcome == "pass" and not tests.executed:
            blockers["tests"] = "no_tests_executed"
        coverage = report.checks.get("jacoco")
        if coverage and coverage.outcome == "pass":
            limits = {
                "lines": policy.minimum_line if policy else None,
                "branches": policy.minimum_branch if policy else None,
            }
            for counter, minimum in limits.items():
                if counter == "branches" and minimum is None:
                    continue
                covered, missed = getattr(coverage, f"covered_{counter}"), getattr(coverage, f"missed_{counter}")
                if covered is None or missed is None or not covered + missed:
                    blockers["jacoco"] = "missing_coverage"
                elif minimum is not None and covered * 100 < minimum * (covered + missed):
                    blockers["jacoco"] = "below_minimum"
    elif policy is not None:
        blockers["policy"] = "version_mismatch"
    if report.image is None:
        blockers["image"] = "missing"
    scan = report.checks.get("image_scan")
    if scan and scan.outcome == "pass" and (scan.image is None or scan.image != report.image):
        blockers["image_scan"] = "digest_mismatch"
    return {"eligible": not blockers, "blockers": blockers}


def record_evidence(run_id, report, provenance=None):
    exclude = {"policy"} if report.policy is None else set()
    with connect() as conn:
        run = conn.execute(
            "SELECT request, plan FROM runs WHERE id = %s AND status = 'planned' FOR UPDATE",
            (run_id,),
        ).fetchone()
        if run is None:
            raise ValueError("Build evidence requires an existing planned run.")
        if (report.repository, report.commit) != (run["request"]["repository"], run["request"]["commit"]):
            raise ValueError("The report repository or commit does not match the run.")
        if report.schema_version == 2 and report.run_id != str(run_id):
            raise ValueError("The build report belongs to another preview run.")
        policy = (run.get("plan") or {}).get("release_policy")
        evidence = {"report": report.model_dump(exclude=exclude), "decision": evaluate(report, policy)}
        if provenance is not None:
            evidence["provenance"] = provenance
        existing = conn.execute(
            "SELECT evidence FROM ci_evidence WHERE run_id = %s", (run_id,)
        ).fetchone()
        if existing:
            if existing["evidence"] != evidence:
                raise ValueError("Different evidence is already recorded. Submit a new run for another build.")
        else:
            conn.execute(
                "INSERT INTO ci_evidence (run_id, evidence) VALUES (%s, %s)",
                (run_id, Jsonb(evidence)),
            )
    return evidence
