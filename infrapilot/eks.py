"""Deploy an eligible, Jenkins-sourced Java build to an approved namespace."""

import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from infrapilot.db import connect
from infrapilot.evidence import BuildReport, evaluate
from infrapilot.preflight import validate_target
from infrapilot.preview import command, lock_run, namespace_uid, record_result

CHART = Path(__file__).parent / "eks_chart"


def accepted_build(evidence, image_repository, kind_ci=False):
    if not evidence or evidence.get("provenance", {}).get("source") != "jenkins-api":
        raise ValueError("EKS deployment requires evidence fetched from Jenkins.")
    report = BuildReport.model_validate(evidence["report"])
    if report.policy != ("local-jenkins" if kind_ci else None):
        raise ValueError("Build report policy does not match this deployment target.")
    if report.provider != "jenkins" or not evaluate(report)["eligible"]:
        raise ValueError("EKS deployment requires passing build evidence.")
    if report.image.split("@", 1)[0] != image_repository:
        raise ValueError("The build image is outside the approved image repository.")
    return report


def deploy_eks(run_id, context, namespace, image_repository, *, kind_ci=False):
    validate_target(context, namespace)
    if kind_ci != context.startswith("kind-"):
        raise ValueError("Use a kind context for local CI or an approved EKS context for cloud deployment.")
    release = f"preview-{run_id.hex}"
    with connect() as conn:
        lock_run(conn, run_id)
        row = conn.execute(
            "SELECT evidence FROM ci_evidence WHERE run_id = %s", (run_id,)
        ).fetchone()
        report = accepted_build(row["evidence"] if row else None, image_repository, kind_ci)
        if kind_ci:
            server = command(
                "kubectl", "--context", context, "config", "view", "--minify",
                "-o", "jsonpath={.clusters[0].cluster.server}", timeout=10,
            )
            endpoint = urlsplit(server.strip())
            if endpoint.scheme != "https" or endpoint.hostname not in {"127.0.0.1", "::1", "localhost"}:
                raise ValueError("Local CI requires a loopback kind Kubernetes API endpoint.")
        target = {
            "profile": "kind-ci" if kind_ci else "eks-java", "context": context, "namespace": namespace,
            "release": release, "image": report.image,
            "namespace_uid": namespace_uid(context, namespace),
        }
        claimed = conn.execute(
            """
            INSERT INTO preview_deployments (run_id, status, target)
            VALUES (%s, 'deploying', %s)
            ON CONFLICT (run_id) DO NOTHING RETURNING run_id
            """,
            (run_id, Jsonb(target)),
        ).fetchone()
        conn.commit()
        if claimed is None:
            raise ValueError("A deployment attempt already exists for this run.")

        step = "helm_install"
        try:
            command(
                "helm", "install", release, str(CHART),
                "--kube-context", context, "--namespace", namespace,
                "--wait", "--timeout", "120s",
                "--set-string", f"image={report.image}",
                "--set-string", f"ownerRun={run_id}",
            )
            for step, check in VERIFICATION:
                check(target)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            record_result(run_id, "failed", {"step": step, "error": type(error).__name__})
            raise

        record_result(run_id, "ready", {name: "passed" for name, _ in VERIFICATION})
    return target


def recover_eks(run_id, context, namespace, *, kind_ci=False):
    validate_target(context, namespace)
    if kind_ci != context.startswith("kind-"):
        raise ValueError("Use the recorded Kubernetes context for this command.")

    with connect() as conn:
        lock_run(conn, run_id)
        row = conn.execute(
            """
            SELECT target FROM preview_deployments
            WHERE run_id = %s AND status = 'deploying' AND target->>'profile' = %s
            """,
            (run_id, "kind-ci" if kind_ci else "eks-java"),
        ).fetchone()
        conn.commit()
        if row is None:
            raise ValueError("Recovery requires an interrupted deployment attempt for this profile.")

        target = row["target"]
        release = f"preview-{run_id.hex}"
        if (target.get("context"), target.get("namespace"), target.get("release")) != (
            context, namespace, release
        ):
            raise ValueError("Recovery target does not match the recorded EKS deployment.")

        step = "namespace_identity"
        try:
            if not target.get("namespace_uid") or target["namespace_uid"] != namespace_uid(context, namespace):
                raise ValueError("The original namespace identity cannot be verified.")
            flags = ("--kube-context", context, "--namespace", namespace)
            step = "helm_status"
            status = json.loads(command("helm", "status", release, *flags, "-o", "json"))
            info = status.get("info") if isinstance(status, dict) else None
            if not isinstance(info, dict) or info.get("status") != "deployed":
                raise ValueError("Helm has no completed deployment for this run.")
            step = "helm_ownership"
            values = json.loads(command("helm", "get", "values", release, *flags, "-o", "json"))
            if not isinstance(values, dict) or values.get("ownerRun") != str(run_id):
                raise ValueError("Helm release ownership could not be verified.")
            for step, check in VERIFICATION:
                check(target)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            detail = type(error).__name__
            if isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError):
                detail = str(error)
            record_result(run_id, "deploying", {
                "recovery": "needs_review", "step": step, "reason": detail,
            })
            raise ValueError("Recovery needs review. See deployment.result in run status.") from error

        evidence = {name: "passed" for name, _ in VERIFICATION}
        record_result(run_id, "ready", {**evidence, "recovery": "verified"})
        return target


def kubectl_for(target):
    return ("kubectl", "--context", target["context"], "--namespace", target["namespace"])


def check_rollout(target):
    command(
        *kubectl_for(target), "rollout", "status", f"deployment/{target['release']}",
        "--timeout=30s",
    )


def check_image(target):
    image = command(
        *kubectl_for(target), "--request-timeout=15s", "get", f"deployment/{target['release']}",
        "-o", "jsonpath={.spec.template.spec.containers[?(@.name=='application')].image}",
        timeout=20,
    )
    if image.strip() != target["image"]:
        raise ValueError("The live Deployment template has a different image.")


def check_health(target):
    path = (
        f"/api/v1/namespaces/{target['namespace']}/services/"
        f"{target['release']}:http/proxy/actuator/health"
    )
    health = json.loads(command(
        *kubectl_for(target), "--request-timeout=15s", "get", "--raw", path, timeout=20,
    ))
    if not isinstance(health, dict) or health.get("status") != "UP":
        raise ValueError("The application health endpoint did not report UP.")


VERIFICATION = (("rollout", check_rollout), ("image_check", check_image), ("http_check", check_health))
