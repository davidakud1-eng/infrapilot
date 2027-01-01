"""Deploy an eligible Java build to an approved namespace."""

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from infrapilot.db import connect, require_setup
from infrapilot.evidence import evaluate, parse_jenkins_report
from infrapilot.preflight import validate_target
from infrapilot.preview import command, lock_run, namespace_uid, record_result

CHART = Path(__file__).parent / "eks_chart"


def accepted_build(evidence, image_repository, kind_ci=False, *, provider="jenkins", approved_policy=None,
                   allow_release_report=False):
    if not evidence or evidence.get("provenance", {}).get("source") != f"{provider}-api":
        raise ValueError(f"Deployment requires verified {provider} evidence.")
    report = parse_jenkins_report(evidence["report"])
    expected_policy = f"local-{provider}" if kind_ci or provider == "github-actions" else None
    if report.policy != expected_policy and not (allow_release_report and report.policy is None):
        raise ValueError("Build report policy does not match this preview workflow.")
    if report.provider != provider or not evaluate(report, approved_policy)["eligible"]:
        raise ValueError("Deployment requires passing build evidence from the selected provider.")
    if report.image.split("@", 1)[0] != image_repository:
        raise ValueError("The build image is outside the approved image repository.")
    return report


def deploy_eks(
    run_id, context, namespace, image_repository, *,
    kind_ci=False, provider="jenkins", image_pull_secret=None,
    port=8080, health_path="/actuator/health", approved_jenkins_job=None, expected_namespace_uid=None,
):
    validate_target(context, namespace)
    if kind_ci != context.startswith("kind-"):
        raise ValueError("Use a kind context for local CI or an approved EKS context for cloud deployment.")
    if provider not in {"jenkins", "github-actions"}:
        raise ValueError("Choose Jenkins or GitHub Actions for a CI preview.")
    if image_pull_secret is not None:
        if provider != "github-actions":
            raise ValueError("A registry pull secret can only be selected for this GitHub Actions workflow.")
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", image_pull_secret):
            raise ValueError("Provide a registry pull secret name of at most 63 characters.")
    release = f"preview-{run_id.hex}"
    with connect() as conn:
        lock_run(conn, run_id)
        row = conn.execute(
            """
            SELECT runs.request->>'profile' AS profile, runs.plan, runs.automation, runs.setup_id, ci_evidence.evidence,
                   jenkins_submissions.job_url, jenkins_submissions.queue_state,
                   jenkins_submissions.build_number
            FROM runs LEFT JOIN ci_evidence ON ci_evidence.run_id = runs.id
            LEFT JOIN jenkins_submissions ON jenkins_submissions.run_id = runs.id
            WHERE runs.id = %s
            """, (run_id,)
        ).fetchone()
        require_setup(row)
        report = accepted_build(
            row["evidence"] if row else None, image_repository, kind_ci, provider=provider,
            approved_policy=(row.get("plan") or {}).get("release_policy") if row and not kind_ci else None,
            **({"allow_release_report": True} if row and row["profile"] == "jenkins-kind-connected" else {}),
        )
        if report.schema_version == 2 and report.run_id != str(run_id):
            raise ValueError("The build report belongs to another preview run.")
        if row["profile"] in {"jenkins-eks", "jenkins-kind-connected"}:
            provenance = row["evidence"]["provenance"]
            if (
                kind_ci != (row["profile"] == "jenkins-kind-connected")
                or not approved_jenkins_job or approved_jenkins_job != row["job_url"]
                or row["queue_state"] != "assigned" or str(row["build_number"]) != report.build_id
                or provenance.get("build_url") != f"{approved_jenkins_job}/{report.build_id}/"
            ):
                raise ValueError("Connected Jenkins previews require evidence from the build assigned to this run.")
        if row["profile"] == "github-actions-eks" or (provider == "github-actions" and not kind_ci):
            automation = row.get("automation") or {}
            target = automation.get("target") or {}
            build_id = automation.get("github_run_id")
            provenance = row["evidence"]["provenance"]
            if (
                row["profile"] != "github-actions-eks" or provider != "github-actions" or kind_ci
                or not expected_namespace_uid
                or (context, namespace, image_repository, expected_namespace_uid) != (
                    target.get("context"), target.get("namespace"), target.get("image_repository"), target.get("namespace_uid"),
                )
                or type(build_id) is not int
                or not report.build_id.startswith(f"{build_id}:") or not target.get("workflow_sha")
                or provenance.get("workflow_sha") != target["workflow_sha"]
                or provenance.get("build_url") != f"https://github.com/{target.get('repository')}/actions/runs/{build_id}/attempts/{report.build_id.split(':', 1)[-1]}"
            ):
                raise ValueError("EKS deployment requires the verified GitHub Actions build assigned to this run.")
        if kind_ci:
            validate_local_api(context)
        helm_values = (
            "--set-string", f"image={report.image}",
            "--set-string", f"ownerRun={run_id}",
            "--set", f"containerPort={port}",
            "--set-string", f"healthPath={health_path}",
        )
        if image_pull_secret:
            secret_type = command(
                "kubectl", "--context", context, "--namespace", namespace,
                "--request-timeout=10s", "get", "secret", image_pull_secret,
                "-o", "jsonpath={.type}", timeout=15,
            )
            if secret_type.strip() != "kubernetes.io/dockerconfigjson":
                raise ValueError("The pull secret must be a kubernetes.io/dockerconfigjson Secret.")
            helm_values += ("--set-string", f"imagePullSecret={image_pull_secret}")
        actual_namespace_uid = namespace_uid(context, namespace)
        if expected_namespace_uid is not None and actual_namespace_uid != expected_namespace_uid:
            raise ValueError("The Kubernetes namespace identity changed before deployment.")
        target = {
            "profile": "kind-ci" if kind_ci else "eks-java", "context": context, "namespace": namespace,
            "release": release, "image": report.image, "health_path": health_path,
            "namespace_uid": actual_namespace_uid,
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
                *helm_values,
            )
            for step, check in VERIFICATION:
                check(target)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            record_result(run_id, "failed", {"step": step, "error": type(error).__name__})
            raise

        record_result(run_id, "ready", {name: "passed" for name, _ in VERIFICATION})
    return target


def validate_local_api(context, *, kubeconfig=None):
    config_args = ("--kubeconfig", kubeconfig) if kubeconfig else ()
    server = command(
        "kubectl", *config_args, "--context", context, "config", "view", "--minify",
        "-o", "jsonpath={.clusters[0].cluster.server}", timeout=10,
    )
    endpoint = urlsplit(server.strip())
    if endpoint.scheme != "https" or endpoint.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("Local CI requires a loopback kind Kubernetes API endpoint.")


def recover_eks(run_id, context, namespace, *, kind_ci=False):
    validate_target(context, namespace)
    if kind_ci != context.startswith("kind-"):
        raise ValueError("Use the recorded Kubernetes context for this command.")
    if kind_ci:
        validate_local_api(context)

    with connect() as conn:
        lock_run(conn, run_id)
        row = conn.execute(
            """
            SELECT target, runs.setup_id FROM preview_deployments JOIN runs ON runs.id = preview_deployments.run_id
            WHERE run_id = %s AND preview_deployments.status = 'deploying' AND target->>'profile' = %s
            """,
            (run_id, "kind-ci" if kind_ci else "eks-java"),
        ).fetchone()
        conn.commit()
        if row is None:
            raise ValueError("Recovery requires an interrupted deployment attempt for this profile.")

        require_setup(row)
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
        f"{target['release']}:http/proxy{target.get('health_path', '/actuator/health')}"
    )
    health = json.loads(command(
        *kubectl_for(target), "--request-timeout=15s", "get", "--raw", path, timeout=20,
    ))
    if not isinstance(health, dict) or health.get("status") != "UP":
        raise ValueError("The application health endpoint did not report UP.")


VERIFICATION = (("rollout", check_rollout), ("image_check", check_image), ("http_check", check_health))
