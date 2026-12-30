"""Check namespace-scoped authorization for the bundled preview chart."""

import re
import subprocess

# Cover install, Helm release storage, rollout, HTTP verification and teardown.
CHECKS = (
    ("secrets", None, ("get", "list", "create", "update", "delete")),
    ("deployments.apps", None, ("get", "list", "watch", "create", "delete")),
    ("replicasets.apps", None, ("get", "list")),
    ("pods", None, ("get", "list")),
    ("configmaps", None, ("get", "list", "watch", "create", "delete")),
    ("services", None, ("get", "list", "watch", "create", "delete")),
    ("services", "proxy", ("get",)),
)


NAMESPACE = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
KUBECONFIG_CONTEXT = r"[^\x00-\x1f\x7f-][^\x00-\x1f\x7f]*"


def validate_target(context, namespace):
    if not context.strip() or not re.fullmatch(KUBECONFIG_CONTEXT, context):
        raise ValueError("Provide an explicit kubeconfig context.")
    if not re.fullmatch(NAMESPACE, namespace):
        raise ValueError("Provide a Kubernetes namespace name of at most 63 characters.")



def check_target(context, namespace):
    validate_target(context, namespace)
    base = ("kubectl", "--context", context, "--namespace", namespace, "--request-timeout=10s")
    checks = []
    required = ((f"namespaces/{namespace}", None, ("get",)), *CHECKS)
    for resource, subresource, verbs in required:
        for verb in verbs:
            args = (*base, "auth", "can-i", verb, resource)
            if subresource:
                args += ("--subresource", subresource)
            result = subprocess.run(args, capture_output=True, text=True, timeout=15)
            answer = result.stdout.strip()
            status = "error"
            if result.returncode == 0 and answer == "yes":
                status = "allowed"
            elif result.returncode == 1 and answer == "no":
                status = "denied"
            checks.append({
                "verb": verb,
                "resource": f"{resource}/{subresource}" if subresource else resource,
                "status": status,
            })
            if status == "error":
                return report(context, namespace, checks, "error")

    outcome = "allowed" if all(check["status"] == "allowed" for check in checks) else "denied"
    return report(context, namespace, checks, outcome)


def report(context, namespace, checks, outcome):
    return {
        "context": context,
        "namespace": namespace,
        "profile": "preview-chart-helm-secrets",
        "authorization": outcome,
        "checks": checks,
    }
