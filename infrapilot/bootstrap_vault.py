"""Verify the bootstrap inventory's encrypted Ansible Vault on the runner."""

import base64
import json
import os
import re
import shutil
import stat
import subprocess
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode

from infrapilot.ansible_sources import ansible_checkout, onboarding_ansible_checkout

VAULT_HEADER = b"$ANSIBLE_VAULT;"
VAULT_PATH = Path("inventory/group_vars/all/vault.yml")
VAULT_EXAMPLE_PATH = VAULT_PATH.with_suffix(".yml.example")
VAULT_VARIABLE = r"^[A-Za-z_][A-Za-z0-9_]*$"
MAX_VAULT_BYTES = 1024 * 1024
MAX_VAULT_BASE64 = ((MAX_VAULT_BYTES + 2) // 3) * 4
BUNDLED_VAULT = Path("private") / "vault.yml"
PASSWORD_FILE_SETTING = "INFRAPILOT_BOOTSTRAP_VAULT_PASSWORD_FILE"


def runner_password_file(*, required=False):
    configured = os.environ.get(PASSWORD_FILE_SETTING)
    if not configured and not required:
        return None
    path = Path(configured or "")
    if not path.is_absolute():
        raise ValueError(f"Set {PASSWORD_FILE_SETTING} to an absolute path on the Linux or WSL runner.")
    try:
        path = path.resolve(strict=True)
        info = path.stat()
    except OSError as error:
        raise ValueError("The runner's Vault password file is unavailable.") from error
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o177
            or not os.access(path, os.R_OK)):
        raise ValueError("Use a readable Vault password file owned by the runner with permissions 0600 or 0400.")
    return path


def verify_bootstrap_vault(repo, password_file=None, *, password=None):
    checkout = ansible_checkout(repo, playbook=None)
    verify_vault_file(require_inventory_vault(checkout), password_file, checkout=checkout, password=password)


def encrypted_vault(path):
    if not path.is_absolute() or path.suffix.lower() not in {".yml", ".yaml"}:
        raise ValueError("Enter an absolute path to the encrypted .yml or .yaml file on the bootstrap runner.")
    try:
        path = path.resolve(strict=True)
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_VAULT_BYTES:
            raise ValueError("Select a regular Ansible Vault file of up to 1 MiB.")
        with path.open("rb") as source:
            if source.read(len(VAULT_HEADER)) != VAULT_HEADER:
                raise ValueError("The selected file must be encrypted with Ansible Vault.")
    except OSError:
        raise ValueError("The encrypted Vault file is unavailable on the bootstrap runner.") from None
    return path


def pick_inventory_vault(names, read):
    candidates = {name for name in names if isinstance(name, str)
                  and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml", name)}
    for name in ("vault.yml", "vault.yaml"):
        if name in candidates:
            content = read(name)
            if content is not None:
                return VAULT_PATH.parent / name, content
            candidates.remove(name)
    if len(candidates) > 20:
        raise ValueError("The Ansible inventory has too many YAML files to identify an alternate Vault automatically.")
    found = None
    for name in sorted(candidates):
        content = read(name)
        if content is not None:
            if found is not None:
                raise ValueError("The Ansible inventory contains multiple encrypted YAML files without a standard Vault name.")
            found = VAULT_PATH.parent / name, content
    return found


def inventory_vault(checkout):
    checkout = checkout.resolve()
    folder = checkout / VAULT_PATH.parent
    if not folder.is_dir():
        return None
    if not folder.resolve().is_relative_to(checkout):
        raise ValueError("The Ansible Vault directory must stay inside the selected checkout.")

    def read(name):
        path = folder / name
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as source:
            return True if source.read(len(VAULT_HEADER)) == VAULT_HEADER else None

    found = pick_inventory_vault((file.name for file in folder.iterdir()), read)
    return checkout / found[0] if found else None


def require_inventory_vault(checkout):
    vault = inventory_vault(checkout)
    if vault is None:
        raise ValueError("No encrypted Vault file was found in inventory/group_vars/all of the selected Ansible checkout.")
    return vault


def pinned_inventory_vault(source, connection):
    from infrapilot.github_onboarding import get_from_github, request_github, use_connection

    repo = f"repos/{source.repository}"
    prefix = "" if source.directory == "." else f"{source.directory}/"
    folder = f"{prefix}{VAULT_PATH.parent.as_posix()}"
    endpoint = f"{repo}/contents/{quote(folder)}"
    ref = urlencode({"ref": source.commit})
    with use_connection(connection):
        commit = get_from_github(f"{repo}/git/commits/{source.commit}")
        if commit.status != 200 or commit.data.get("sha") != source.commit:
            raise ValueError("The verified GitHub connection could not read the selected Ansible commit.")
        listing = request_github(f"{endpoint}?{ref}")
        if listing.status == 404:
            return None
        if listing.status != 200 or not isinstance(listing.data, list) or len(listing.data) >= 1000:
            raise ValueError("GitHub could not list the selected Ansible inventory completely.")
        names = [entry.get("name") for entry in listing.data if isinstance(entry, dict)
                 and entry.get("type") == "file"]

        def read(name):
            response = get_from_github(f"{endpoint}/{quote(name)}?{ref}")
            data = response.data
            if (response.status != 200 or data.get("type") != "file" or data.get("encoding") != "base64"
                    or not isinstance(data.get("content"), str)):
                raise ValueError("GitHub could not read a YAML file in the selected Ansible inventory.")
            encoded = "".join(data["content"].split())
            if len(encoded) > MAX_VAULT_BASE64:
                raise ValueError("A YAML file in the selected Ansible inventory exceeds the Vault file limit.")
            try:
                content = base64.b64decode(encoded, validate=True)
            except ValueError:
                raise ValueError("GitHub returned unreadable inventory content.") from None
            return validate_encrypted_vault(content) if content.startswith(VAULT_HEADER) else None

        return pick_inventory_vault(names, read)


def verify_vault_file(vault, password_file=None, *, checkout=None, password=None, variables=()):
    if os.name != "posix":
        raise ValueError("Run the Vault check on your Linux or WSL bootstrap runner.")
    if password is not None and (not password or any(char in password for char in "\r\n\0")):
        raise ValueError("Enter a single-line Vault password.")
    if checkout is not None and not vault.is_file():
        raise ValueError(f"The Ansible Vault file is missing: {VAULT_PATH.as_posix()}.")
    vault = encrypted_vault(vault)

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
        config = (checkout or Path(temporary)) / "ansible.cfg"
        env = dict(os.environ)
        cwd = checkout or Path(temporary)
        if checkout is None or password_file is not None or password is not None:
            cwd = Path(temporary)
            config = cwd / "ansible.cfg"
            config.write_text("[defaults]\n", encoding="utf-8")
            env = {key: value for key, value in env.items() if not key.startswith("ANSIBLE_")}
            if password is not None:
                args.append("--ask-vault-pass")
            elif password_file is not None:
                args.extend(["--vault-password-file", str(password_file)])
        args.append(str(vault))
        env["ANSIBLE_CONFIG"] = str(config)
        try:
            result = subprocess.run(
                args, cwd=cwd, env=env,
                input=(password + "\n").encode() if password is not None else None,
                stdin=subprocess.DEVNULL if password is None else None,
                stdout=subprocess.PIPE if variables else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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


    if variables:
        # Import lazily so the legacy Windows-to-WSL check remains usable with
        # just the standard library when it only verifies the password.
        try:
            import yaml
        except ImportError:
            raise ValueError("Install PyYAML for the Python 3 used by the bootstrap runner.") from None
        try:
            data = yaml.safe_load(result.stdout)
        except yaml.YAMLError:
            raise ValueError("The decrypted Vault must contain a YAML mapping of variables.") from None
        if not isinstance(data, dict):
            raise ValueError("The decrypted Vault must contain a YAML mapping of variables.")
        missing = sorted(name for name in set(variables) if not isinstance(data.get(name), str) or not data[name].strip())
        if missing:
            raise ValueError("Missing or empty Vault variables: " + ", ".join(missing) + ".")


def fetch_github_vault(reference):
    # Import lazily to avoid requiring GitHub/Pydantic in the WSL password check.
    from infrapilot.github_onboarding import get_from_github, use_connection
    from infrapilot.onboarding import GitHubVault

    reference = GitHubVault.model_validate(reference)
    repo = f"repos/{reference.repository}"
    with use_connection(reference.connection):
        metadata = get_from_github(repo)
        if metadata.status != 200 or metadata.data.get("private") is not True:
            raise ValueError("Choose a private Vault repository readable by the verified GitHub connection.")
        commit = get_from_github(f"{repo}/git/commits/{reference.commit}")
        if commit.status != 200 or commit.data.get("sha") != reference.commit:
            raise ValueError("GitHub could not verify the selected Vault commit.")
        endpoint = f"{repo}/contents/{quote(reference.path)}?{urlencode({'ref': reference.commit})}"
        response = get_from_github(endpoint)
    data = response.data
    if (response.status != 200 or data.get("type") != "file" or data.get("encoding") != "base64"
            or not isinstance(data.get("content"), str) or len(data["content"]) > MAX_VAULT_BYTES * 2):
        raise ValueError("GitHub could not read the encrypted Vault file at the selected commit.")
    try:
        encrypted = base64.b64decode("".join(data["content"].split()), validate=True)
    except ValueError:
        raise ValueError("GitHub returned unreadable Vault content.") from None
    return validate_encrypted_vault(encrypted)


def validate_encrypted_vault(encrypted):
    header, _, body = encrypted.partition(b"\n")
    if (len(encrypted) > MAX_VAULT_BYTES
            or not re.fullmatch(rb"\$ANSIBLE_VAULT;1\.[12];AES256(?:;[^;\r\n]+)?", header.rstrip(b"\r"))
            or not re.fullmatch(rb"[0-9a-fA-F\r\n]+", body.strip())):
        raise ValueError("Select an Ansible Vault encrypted file of up to 1 MiB.")
    return encrypted


def decode_uploaded_vault(encoded):
    if len(encoded) > MAX_VAULT_BASE64:
        raise ValueError("Select an Ansible Vault encrypted file of up to 1 MiB.")
    try:
        encrypted = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError("The selected Vault file could not be read.") from None
    return validate_encrypted_vault(encrypted)


@contextmanager
def temporary_vault_file(encrypted):
    with TemporaryDirectory(prefix="infrapilot-github-vault-") as directory:
        path = Path(directory) / "vault.yml"
        with path.open("xb") as output:
            path.chmod(0o600)
            output.write(encrypted)
        yield path


def verify_selected_vault(source, *, project, repository, environment, password=None, vault_file=None,
                          github_vault=None, uploaded_vault=None, variables=()):
    password_file = runner_password_file(required=True) if password is None else None
    if github_vault is not None:
        uploaded_vault = fetch_github_vault(github_vault)
    if uploaded_vault is not None:
        with temporary_vault_file(uploaded_vault) as path:
            verify_vault_file(path, password_file, password=password, variables=variables)
        return
    if vault_file:
        verify_vault_file(Path(vault_file), password_file, password=password, variables=variables)
        return
    checkout = onboarding_ansible_checkout(
        source, project=project, repository=repository, environment=environment,
    )
    verify_vault_file(require_inventory_vault(checkout), password_file, checkout=checkout,
                      password=password, variables=variables)


def project_vault_config(manifest):
    if manifest is None:
        return {}
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Use the project.json downloaded from InfraPilot.")
    source = data.get("vault_file")
    if source is not None and not isinstance(source, str):
        raise ValueError("The project Vault file reference must be a runner path.")
    github_vault = data.get("github_vault")
    if "bundled_vault" in data:
        if data["bundled_vault"] is not True or source is not None or github_vault is not None:
            raise ValueError("Invalid bundled Vault reference in project.json.")
        bundle_dir = manifest.resolve().parent
        bundled = encrypted_vault(bundle_dir / BUNDLED_VAULT)
        if not bundled.is_relative_to(bundle_dir):
            raise ValueError("The bundled Vault must stay inside the extracted bundle.")
        source = str(bundled)
    if github_vault is not None:
        from infrapilot.onboarding import GitHubVault

        if source:
            raise ValueError("Select one Vault source.")
        github_vault = GitHubVault.model_validate(github_vault).model_dump()
    bindings = data.get("jenkins_bindings") or {}
    if not isinstance(bindings, dict):
        raise ValueError("Invalid Jenkins Vault variable mappings in project.json.")
    variables = data.get("jenkins_vault_variables", [])
    if not isinstance(variables, list) or any(
        not isinstance(name, str) or re.fullmatch(VAULT_VARIABLE, name) is None for name in variables
    ):
        raise ValueError("Invalid Jenkins Vault variable names in project.json.")
    for binding in bindings.values():
        variable = binding.get("vault_variable") if isinstance(binding, dict) else None
        if not isinstance(variable, str) or re.fullmatch(VAULT_VARIABLE, variable) is None:
            raise ValueError("Invalid Jenkins Vault variable mapping in project.json.")
        variables.append(variable)
    return {
        **({"vault_file": str(encrypted_vault(Path(source)))} if source else {}),
        **({"github_vault": github_vault} if github_vault is not None else {}),
        **({"vault_variables": sorted(set(variables))} if variables else {}),
    }


@contextmanager
def stage_bootstrap_vault(checkout, password_file, *, vault_file=None, github_vault=None, vault_variables=()):
    if vault_file is None and github_vault is None:
        if vault_variables:
            verify_vault_file(require_inventory_vault(checkout), password_file, checkout=checkout,
                              variables=vault_variables)
        yield checkout
        return

    source = (temporary_vault_file(fetch_github_vault(github_vault)) if github_vault is not None
              else nullcontext(encrypted_vault(Path(vault_file))))
    # Use a private working inventory so the adopted Vault cannot be committed
    # by accident and so reused checkouts keep their original inventory.
    with TemporaryDirectory(prefix="infrapilot-ansible-vault-") as private:
        staged = Path(private) / "ansible"
        shutil.copytree(checkout, staged, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        target = staged / VAULT_PATH
        if not target.parent.resolve().is_relative_to(staged.resolve()):
            raise ValueError("The Ansible inventory Vault directory must be inside the checkout.")
        target.parent.mkdir(parents=True, exist_ok=True)
        for previous in (target, target.with_suffix(".yaml")):
            previous.unlink(missing_ok=True)
        with source as vault_path, vault_path.open("rb") as encrypted, target.open("xb") as output:
            target.chmod(0o600)
            shutil.copyfileobj(encrypted, output)
        verify_vault_file(target, password_file, checkout=staged, variables=vault_variables)
        yield staged
