import base64
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from infrapilot.ansible_sources import MissingCheckout
from infrapilot.bootstrap_vault import VAULT_PATH, inventory_vault, pinned_inventory_vault, verify_selected_vault
from infrapilot.github_connections import GitHubSelection
from infrapilot.github_onboarding import GitHubResponse
from infrapilot.onboarding import ExistingSource
from infrapilot.vault_wsl import check_vault_in_wsl


class InventoryVaultTest(unittest.TestCase):
    encrypted = b"$ANSIBLE_VAULT;1.1;AES256\n0123456789abcdef\n"
    source = ExistingSource(repository="team/config", commit="f" * 40, directory="platform")
    connection = GitHubSelection(name="host", login="operator")

    def test_github_discovers_only_in_selected_root_and_exact_commit(self):
        repo = "repos/team/config"
        folder = f"{repo}/contents/platform/inventory/group_vars/all"
        revision = self.source.commit
        listing = GitHubResponse(200, [
            {"name": "vault.yml", "type": "file"},
            {"name": "vault.yml.example", "type": "file"},
            {"name": "defaults.yml", "type": "file"},
        ])
        files = {
            f"{repo}/git/commits/{revision}": GitHubResponse(200, {"sha": revision}),
            f"{folder}/vault.yml?ref={revision}": GitHubResponse(200, {
                "type": "file", "encoding": "base64", "content": base64.b64encode(self.encrypted).decode(),
            }),
        }
        with patch("infrapilot.github_onboarding.use_connection", return_value=nullcontext()) as connection, \
             patch("infrapilot.github_onboarding.request_github", return_value=listing) as request, \
             patch("infrapilot.github_onboarding.get_from_github", side_effect=files.__getitem__):
            self.assertEqual(pinned_inventory_vault(self.source, self.connection), (VAULT_PATH, self.encrypted))
        request.assert_called_once_with(f"{folder}?ref={revision}")
        connection.assert_called_once_with(self.connection)

    def test_runner_discovers_equivalent_ignores_examples_and_prefers_standard_name(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory).resolve()
            canonical = checkout / VAULT_PATH
            canonical.parent.mkdir(parents=True)
            canonical.with_suffix(".yml.example").write_bytes(self.encrypted)
            (canonical.parent / "plain.yml").write_text("token: plain")
            self.assertIsNone(inventory_vault(checkout))
            alternative = canonical.with_name("secrets.yaml")
            alternative.write_bytes(self.encrypted)
            self.assertEqual(inventory_vault(checkout), alternative)
            with patch("infrapilot.bootstrap_vault.onboarding_ansible_checkout", return_value=checkout), \
                 patch("infrapilot.bootstrap_vault.verify_vault_file") as verify:
                verify_selected_vault(self.source, project=None, repository=None, environment=None, password="test-only")
            verify.assert_called_once_with(alternative, None, checkout=checkout, password="test-only", variables=())
            canonical.write_bytes(self.encrypted)
            self.assertEqual(inventory_vault(checkout), canonical)

    def test_wsl_reports_found_and_missing_checkout_separately(self):
        args = {"project": None, "repository": None, "environment": None, "discover_inventory": True}
        good = CompletedProcess([], 0, stdout=b'{"inventory_vault":"inventory/group_vars/all/vault.yaml"}')
        missing = CompletedProcess([], 2, stdout=b'{"error":"Checkout unavailable.","missing_checkout":true}')
        with patch("infrapilot.vault_wsl.subprocess.run", return_value=good):
            self.assertEqual(check_vault_in_wsl(self.source, **args), "inventory/group_vars/all/vault.yaml")
        with patch("infrapilot.vault_wsl.subprocess.run", return_value=missing), self.assertRaises(MissingCheckout):
            check_vault_in_wsl(self.source, **args)
