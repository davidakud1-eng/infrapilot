import base64
import io
import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch
from zipfile import ZipFile

from infrapilot.bootstrap_vault import VAULT_PATH, fetch_github_vault, project_vault_config, stage_bootstrap_vault
from infrapilot.github_onboarding import GitHubResponse
from infrapilot.onboarding import GitHubVault, OnboardingRequest, bundle
from infrapilot.vault_wsl import check_vault_in_wsl


class GitHubVaultTest(unittest.TestCase):
    reference = {
        "repository": "team/secure-config",
        "commit": "b" * 40,
        "path": "vaults/jenkins.yml",
        "connection": {"name": "host", "login": "operator"},
    }
    encrypted = b"$ANSIBLE_VAULT;1.2;AES256;jenkins\n0123456789abcdef\n"

    def test_fetch_uses_verified_connection_and_pinned_file(self):
        responses = [
            GitHubResponse(200, {"private": True}),
            GitHubResponse(200, {"sha": self.reference["commit"]}),
            GitHubResponse(200, {
                "type": "file", "encoding": "base64", "content": base64.b64encode(self.encrypted).decode(),
            }),
        ]
        with patch("infrapilot.github_onboarding.use_connection", return_value=nullcontext()) as connection, \
             patch("infrapilot.github_onboarding.get_from_github", side_effect=responses) as get:
            self.assertEqual(fetch_github_vault(self.reference), self.encrypted)
        connection.assert_called_once_with(GitHubVault.model_validate(self.reference).connection)
        get.assert_called_with("repos/team/secure-config/contents/vaults/jenkins.yml?ref=" + "b" * 40)

    def test_fetch_rejects_public_repo_wrong_commit_and_plaintext(self):
        metadata = GitHubResponse(200, {"private": True})
        commit = GitHubResponse(200, {"sha": self.reference["commit"]})
        cases = (
            ([GitHubResponse(200, {"private": False})], "private"),
            ([metadata, GitHubResponse(200, {"sha": "a" * 40})], "commit"),
            ([metadata, commit, GitHubResponse(200, {
                "type": "file", "encoding": "base64", "content": "bm90IGVuY3J5cHRlZA==",
            })], "encrypted"),
        )
        for responses, message in cases:
            with self.subTest(message=message), \
                 patch("infrapilot.github_onboarding.use_connection", return_value=nullcontext()), \
                 patch("infrapilot.github_onboarding.get_from_github", side_effect=responses), \
                 self.assertRaisesRegex(ValueError, message):
                fetch_github_vault(self.reference)

    def test_bundle_and_stage_keep_reference_and_source_checkout_separate(self):
        request = OnboardingRequest(
            name="app", environment="preview", repository="team/app", dockerhub_repository="team/app",
            existing_terraform={"repository": "team/infra", "commit": "a" * 40},
            existing_ansible={"repository": "team/config", "commit": "c" * 40},
            existing_pipeline_path="Jenkinsfile", dedicated_preview_job=True, github_vault=self.reference,
        )
        with ZipFile(io.BytesIO(bundle(request))) as archive:
            manifest = archive.read("project.json")
            self.assertFalse(any(name.endswith("/vault.yml") for name in archive.namelist()))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "project.json"
            config.write_bytes(manifest)
            self.assertEqual(project_vault_config(config), {"github_vault": self.reference})
            checkout = root / "ansible"
            original = checkout / VAULT_PATH
            original.parent.mkdir(parents=True)
            original.write_bytes(b"original vault")
            with patch("infrapilot.bootstrap_vault.fetch_github_vault", return_value=self.encrypted), \
                 patch("infrapilot.bootstrap_vault.verify_vault_file") as verify, \
                 stage_bootstrap_vault(checkout, None, github_vault=self.reference,
                                       vault_variables=("vault_token",)) as working:
                staged = working / VAULT_PATH
                self.assertEqual(staged.read_bytes(), self.encrypted)
                verify.assert_called_once_with(staged, None, checkout=working, variables=("vault_token",))
            self.assertFalse(staged.exists())
            self.assertEqual(original.read_bytes(), b"original vault")

    def test_windows_passes_only_encrypted_file_content_to_wsl(self):
        completed = CompletedProcess([], 0, stdout=b'{"ok": true}')
        with patch("infrapilot.vault_wsl.fetch_github_vault", return_value=self.encrypted), \
             patch("infrapilot.vault_wsl.subprocess.run", return_value=completed) as run:
            check_vault_in_wsl(None, project=None, repository=None, environment=None, github_vault=self.reference)
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(base64.b64decode(request["encrypted_vault"]), self.encrypted)
        self.assertNotIn("github_vault", request)
