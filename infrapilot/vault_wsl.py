"""Run the Windows onboarding Vault check in the local WSL distribution."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from infrapilot.bootstrap_vault import PASSWORD_FILE_SETTING, verify_selected_vault

# Load this checkout inside WSL without installing another copy of InfraPilot.
WSL_ENTRY = """import runpy, subprocess, sys
root = subprocess.check_output(["wslpath", "-u", sys.argv[1]], text=True).strip()
sys.path.insert(0, root)
runpy.run_module("infrapilot.vault_wsl", run_name="__main__")
"""


def check_vault_on_runner(source, *, project, repository, environment, password=None, vault_file=None, variables=()):
    selection = dict(project=project, repository=repository, environment=environment, vault_file=vault_file, variables=variables)
    if os.name != "nt":
        verify_selected_vault(source, **selection, password=password)
        return
    check_vault_in_wsl(source, **selection, password=password)


def check_vault_in_wsl(source, *, project, repository, environment, password=None, vault_file=None, variables=()):
    arguments = ["wsl.exe"]
    distro = os.environ.get("INFRAPILOT_WSL_DISTRO")
    if distro:
        arguments.extend(["--distribution", distro])
    arguments.extend(["--exec", "python3", "-c", WSL_ENTRY, str(Path(__file__).resolve().parents[1])])
    paths = {
        key: os.environ[key] for key in ("INFRAPILOT_ONBOARDING_TEMPLATES", "INFRAPILOT_BOOTSTRAP_ANSIBLE_REPO", PASSWORD_FILE_SETTING)
        if os.environ.get(key)
    }
    paths["INFRAPILOT_BOOTSTRAP_DOWNLOADS"] = str(Path.home() / "Downloads")
    request = {
        "source": source.model_dump() if source is not None else None,
        "selection": {"project": project, "repository": repository, "environment": environment},
        "paths": paths,
        "password": password,
        "vault_file": vault_file,
        "variables": variables,
    }
    try:
        result = subprocess.run(
            arguments, input=json.dumps(request).encode(), stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=90,
        )
        response = json.loads(result.stdout)
    except subprocess.TimeoutExpired as error:
        raise ValueError("The WSL Vault check timed out.") from error
    except (OSError, ValueError) as error:
        raise ValueError("Could not run the Vault check in WSL. Check that your WSL distribution and python3 are available.") from error
    if result.returncode == 0 and response == {"ok": True}:
        return
    if isinstance(response, dict) and isinstance(response.get("error"), str):
        raise ValueError(response["error"])
    raise ValueError("The WSL Vault check did not return a result.")


def main():
    try:
        request = json.load(sys.stdin)
        for key, path in request["paths"].items():
            if not path.startswith("/"):
                path = subprocess.check_output(
                    ["wslpath", "-u", path], text=True, stderr=subprocess.DEVNULL, timeout=10,
                ).strip()
            os.environ[key] = path
        if shutil.which("ansible-vault") is None:
            roots = (Path.home() / ".local/bin", Path.home() / ".venvs/infrapilot/bin")
            for root in roots:
                if (root / "ansible-vault").is_file():
                    os.environ["PATH"] = f"{root}{os.pathsep}{os.environ.get('PATH', '')}"
                    break
        source = SimpleNamespace(**request["source"]) if request["source"] is not None else None
        vault_file = request.get("vault_file")
        if vault_file and not vault_file.startswith("/"):
            vault_file = subprocess.check_output(["wslpath", "-u", vault_file], text=True, timeout=10).strip()
        verify_selected_vault(
            source, **request["selection"], password=request["password"],
            vault_file=vault_file, variables=request.get("variables", ()),
        )
    except (subprocess.SubprocessError, OSError):
        print(json.dumps({"error": "The selected Ansible checkout or Vault is unavailable in WSL."}))
        return 2
    except ValueError as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps({"ok": True}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
