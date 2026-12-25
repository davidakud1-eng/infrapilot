import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from zipfile import ZipFile

from infrapilot.bootstrap_vault import BUNDLED_VAULT, decode_uploaded_vault, project_vault_config
from infrapilot.onboarding import OnboardingRequest, bundle
from infrapilot.vault_wsl import check_vault_in_wsl


class DeviceVaultTest(unittest.TestCase):
    encrypted = b"$ANSIBLE_VAULT;1.2;AES256;jenkins\n0123456789abcdef\n"

    def test_uploaded_file_must_have_an_encrypted_vault_header_and_body(self):
        self.assertEqual(decode_uploaded_vault(base64.b64encode(self.encrypted).decode()), self.encrypted)
        for data in (b"vault_token: plaintext", b"$ANSIBLE_VAULT;1.1;AES256\nnot ciphertext"):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "encrypted file"):
                decode_uploaded_vault(base64.b64encode(data).decode())

    def test_only_private_download_contains_vault_and_manifest_resolves_it(self):
        request = OnboardingRequest(
            name="app", environment="preview", repository="team/app", dockerhub_repository="team/app",
            dockerhub_username="preview-ci", existing_terraform={"repository": "team/infra", "commit": "a" * 40},
            existing_pipeline_path="Jenkinsfile", existing_pipeline_services=[], dedicated_preview_job=True,
        )
        with patch.dict(os.environ, {"INFRAPILOT_ONBOARDING_TEMPLATES": "."}), \
             patch("infrapilot.onboarding.ansible_files", return_value={"ansible.cfg": b"[defaults]\n"}):
            normal = bundle(request)
            private = bundle(request, uploaded_vault=self.encrypted)
        with ZipFile(io.BytesIO(normal)) as archive:
            self.assertNotIn(BUNDLED_VAULT.as_posix(), archive.namelist())
            self.assertNotIn("bundled_vault", json.loads(archive.read("project.json")))
        with tempfile.TemporaryDirectory() as directory, ZipFile(io.BytesIO(private)) as archive:
            archive.extractall(directory)
            vault = Path(directory) / BUNDLED_VAULT
            self.assertEqual(vault.read_bytes(), self.encrypted)
            config = project_vault_config(Path(directory) / "project.json")
            self.assertEqual(config["vault_file"], str(vault.resolve()))
            self.assertEqual(archive.getinfo(BUNDLED_VAULT.as_posix()).external_attr >> 16 & 0o777, 0o600)

    def test_windows_test_sends_encrypted_bytes_over_stdin(self):
        completed = CompletedProcess([], 0, stdout=b'{"ok": true}')
        with patch("infrapilot.vault_wsl.subprocess.run", return_value=completed) as run, \
             patch("infrapilot.vault_wsl.fetch_github_vault") as github:
            check_vault_in_wsl(None, project=None, repository=None, environment=None, uploaded_vault=self.encrypted)
        github.assert_not_called()
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(base64.b64decode(request["encrypted_vault"]), self.encrypted)
        self.assertIsNone(request["vault_file"])
