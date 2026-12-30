"""Drive the Jenkins part of a planned run one check at a time."""

from infrapilot.db import connect
from infrapilot.evidence import record_evidence
from infrapilot.jenkins import BuildIncomplete, BuildUnsuccessful, fetch_build_report
from infrapilot.jenkins_submit import run_settings, start_jenkins, sync_jenkins


def advance_jenkins(run_id, *, catalog_job=False, token_file=None, repository=None):
    credentials = {"token_file": token_file} if token_file else {}
    with connect() as conn:
        build = conn.execute(
            "SELECT evidence FROM ci_evidence WHERE run_id = %s", (run_id,)
        ).fetchone()
        submission = conn.execute(
            "SELECT status, build_number, build_result FROM jenkins_submissions WHERE run_id = %s",
            (run_id,),
        ).fetchone()

    if build:
        evidence = build["evidence"]
        if evidence.get("provenance", {}).get("source") != "jenkins-api":
            raise ValueError("This run already has locally imported evidence.")
        if catalog_job:
            _, job_url, _ = run_settings(run_id, **credentials)
            if evidence["provenance"].get("build_url") != f"{job_url}/{evidence['report']['build_id']}/":
                raise ValueError("The saved build evidence belongs to another Jenkins job.")
        return evidence_result(evidence)

    if submission is None:
        source = {"repository": repository} if repository is not None else {}
        receipt = start_jenkins(run_id, **credentials, **source)
        return {"stage": "queued", "queue_url": receipt["queue_url"]}
    if submission["status"] != "queued":
        return {"stage": "needs_review", "submission_status": submission["status"]}
    if submission["build_result"] is not None:
        return {
            "stage": "build_failed", "build_number": submission["build_number"],
            "jenkins_result": submission["build_result"],
        }

    state, number = sync_jenkins(run_id, **credentials)
    if state != "assigned":
        return {"stage": state}

    try:
        report, provenance = fetch_build_report(number, settings=run_settings(run_id, **credentials))
    except BuildIncomplete:
        return {"stage": "building", "build_number": number}
    except BuildUnsuccessful as error:
        with connect() as conn:
            conn.execute(
                """
                UPDATE jenkins_submissions SET build_result = %s, updated_at = now()
                WHERE run_id = %s AND build_number = %s
                """,
                (error.result, run_id, number),
            )
        return {"stage": "build_failed", "build_number": number, "jenkins_result": error.result}
    return evidence_result(record_evidence(run_id, report, provenance))


def evidence_result(evidence):
    decision = evidence["decision"]
    return {
        "stage": "eligible" if decision["eligible"] else "blocked",
        "build_id": evidence["report"]["build_id"],
        "decision": decision,
    }
