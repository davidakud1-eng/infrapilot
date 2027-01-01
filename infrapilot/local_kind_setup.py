"""Shared local kind cluster creation and resume checkpoints."""

import json
import os
import shutil
from contextlib import ExitStack

from pydantic import BaseModel, ConfigDict, Field, field_validator

from infrapilot.bootstrap_flow import bootstrap_lock, save_progress
from infrapilot.eks import validate_local_api
from infrapilot.preflight import NAMESPACE
from infrapilot.preview import command
from infrapilot.provisioning_progress import PROGRESS_FILE, track_provisioning


class LocalKindSetup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    cluster_name: str = Field(max_length=40, pattern=r"^[a-z](?:[a-z0-9-]*[a-z0-9])?$")
    namespace: str = Field(default="infrapilot-preview", max_length=63, pattern=rf"^{NAMESPACE}$")

    @field_validator("namespace")
    @classmethod
    def preview_namespace(cls, namespace):
        if namespace == "default" or namespace.startswith("kube-"):
            raise ValueError("Choose a dedicated namespace for previews.")
        return namespace


def provision_local_kind(settings, connection, run_dir, *, connection_name, state_key):
    if os.name != "posix":
        raise ValueError("Run kind provisioning on the Linux or WSL worker host.")
    if not all(shutil.which(executable) for executable in ("kind", "docker", "kubectl", "helm")):
        raise ValueError("Install kind, Docker, kubectl and Helm on the preview worker host.")

    directory = run_dir.resolve()
    directory.mkdir(mode=0o700, exist_ok=True)
    checkpoint = directory / "bootstrap.json"
    kubeconfig = directory / "kubeconfig"
    connection_file = directory / connection_name
    with bootstrap_lock(directory), ExitStack() as cleanup:
        if checkpoint.exists():
            state = json.loads(checkpoint.read_text(encoding="utf-8"))
            if state.get(state_key) != settings.model_dump():
                raise ValueError("This run directory belongs to a different kind setup.")
        else:
            if any(path.name not in {".bootstrap.lock", PROGRESS_FILE} for path in directory.iterdir()):
                raise ValueError("Choose an empty run directory for the new kind cluster.")
            state = {state_key: settings.model_dump(), "stage": "planned"}

        route = "jenkins_kind" if state_key == "jenkins_kind_setup" else "actions_kind"
        progress = cleanup.enter_context(track_provisioning(directory, route))
        progress.update("preflight")
        clusters = set(command("kind", "get", "clusters", timeout=20).splitlines())
        if state["stage"] in {"planned", "creating"}:
            if settings.cluster_name in clusters or kubeconfig.exists():
                raise ValueError("This kind cluster name or kubeconfig is already in use. Review the existing cluster before choosing how to proceed.")
            progress.update("cluster")
            save_progress(directory, state, "creating")
            command("kind", "create", "cluster", "--name", settings.cluster_name,
                    "--kubeconfig", str(kubeconfig), "--wait", "180s", timeout=360)
            kubeconfig.chmod(0o600)
            save_progress(directory, state, "cluster_created")
        elif state["stage"] in {"cluster_created", "ready"}:
            if settings.cluster_name not in clusters or not kubeconfig.is_file():
                raise ValueError("The kind cluster or its scoped kubeconfig is missing. Create a new reviewed setup.")
            if state["stage"] == "ready" and connection_file.is_file():
                progress.update("readiness", "complete")
                return state
        else:
            raise ValueError("This run is not a resumable kind setup.")

        progress.update("namespace")
        validate_local_api(connection.context, kubeconfig=str(kubeconfig))
        kube = ("kubectl", "--kubeconfig", str(kubeconfig), "--context", connection.context, "--request-timeout=15s")
        namespace_file = directory / "preview-namespace.json"
        namespace_file.write_text(json.dumps({
            "apiVersion": "v1", "kind": "Namespace", "metadata": {"name": connection.namespace},
        }), encoding="utf-8")
        command(*kube, "apply", "-f", str(namespace_file), timeout=25)
        uid = command(*kube, "get", "namespace", connection.namespace, "-o", "jsonpath={.metadata.uid}", timeout=25).strip()
        if not uid:
            raise ValueError("Could not identify the created preview namespace.")
        progress.update("readiness")
        connection = connection.model_copy(update={"namespace_uid": uid})
        temporary = connection_file.with_suffix(".tmp")
        temporary.write_text(connection.model_dump_json(indent=2, exclude_none=True) + "\n", encoding="utf-8")
        temporary.replace(connection_file)
        save_progress(directory, state, "ready", kubeconfig=str(kubeconfig), connection_config=str(connection_file))
        progress.update("readiness", "complete")
        return state
