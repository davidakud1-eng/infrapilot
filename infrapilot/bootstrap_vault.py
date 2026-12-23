"""Verify the bootstrap inventory's encrypted Ansible Vault on the runner."""

import os
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from infrapilot.ansible_sources import ansible_checkout, onboarding_ansible_checkout

VAULT_HEADER = b"$ANSIBLE_VAULT;"
VAULT_PATH = Path("inventory/group_vars/all/vault.yml")
VAULT_EXAMPLE_PATH = VAULT_PATH.with_suffix(".yml.example")


def verify_bootstrap_vault(repo, password_file=None, *, password=None):
    if os.name != "posix":
        raise ValueError("Run the Vault check on your Linux or WSL bootstrap runner.")
    if password is not None and (not password or any(char in password for char in "\r\n\0")):
        raise ValueError("Enter a single-line Vault password.")
    checkout = ansible_checkout(repo, playbook=None)
    vault = checkout / VAULT_PATH
    if not vault.is_file():
        raise ValueError(f"The Ansible Vault file is missing: {VAULT_PATH.as_posix()}.")
    with vault.open("rb") as source:
        if source.read(len(VAULT_HEADER)) != VAULT_HEADER:
            raise ValueError("The bootstrap Vault file must be encrypted with Ansible Vault.")

    if password_file is not None:
        try:
            password_file = password_file.resolve(strict=True)
            mode = password_file.stat().st_mode
            if not stat.S_ISREG(mode) or not os.access(password_file, os.R_OK):
                raise ValueError("The Vault password file is unavailable.")
        except OSError as error:
            raise ValueError("The Vault password file is unavailable.") from error

    # An explicit password is tested by itself. An existing CLI run with no
    # explicit file uses the same environment and checkout config as Ansible.
    with TemporaryDirectory(prefix="infrapilot-vault-") as temporary:
        args = ["ansible-vault", "view"]
        config = checkout / "ansible.cfg"
        env = dict(os.environ)
        cwd = checkout
        if password_file is not None or password is not None:
            cwd = Path(temporary)
            config = cwd / "ansible.cfg"
            config.write_text("[defaults]\n", encoding="utf-8")
            env = {key: value for key, value in env.items() if not key.startswith("ANSIBLE_")}
            if password is not None:
                args.append("--ask-vault-pass")
            else:
                args.extend(["--vault-password-file", str(password_file)])
        args.append(str(vault))
        env["ANSIBLE_CONFIG"] = str(config)
        try:
            result = subprocess.run(
                args, cwd=cwd, env=env,
                input=(password + "\n").encode() if password is not None else None,
                stdin=subprocess.DEVNULL if password is None else None,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, timeout=30,
            )
        except FileNotFoundError as error:
            raise ValueError("Install ansible-vault on the Linux or WSL bootstrap runner.") from error
        except subprocess.TimeoutExpired as error:
            raise ValueError("The Ansible Vault check timed out.") from error
    if result.returncode:
        raise ValueError(
            "Vault could not be unlocked. Check that the password source and Vault ID match the encrypted file."
        )


def verify_selected_vault(source, *, project, repository, environment, password):
    checkout = onboarding_ansible_checkout(
        source, project=project, repository=repository, environment=environment,
    )
    verify_bootstrap_vault(checkout, password=password)
