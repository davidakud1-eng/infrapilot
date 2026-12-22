import json
import subprocess
import unittest
from unittest.mock import patch

from infrapilot.vault_wsl import check_vault_in_wsl


class WslVaultTest(unittest.TestCase):
    def test_windows_check_sends_password_only_on_stdin(self):
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b'{"ok": true}')
        with patch("infrapilot.vault_wsl.subprocess.run", return_value=completed) as run:
            check_vault_in_wsl(None, project="demo", repository="team/demo", environment="preview",
                               password="fixture-password")
        args, = run.call_args.args
        self.assertEqual(args[0], "wsl.exe")
        self.assertNotIn("fixture-password", " ".join(args))
        payload = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(payload["password"], "fixture-password")
        self.assertEqual(payload["selection"]["project"], "demo")
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_windows_check_reports_wsl_vault_failure(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=2, stdout=b'{"error": "Vault could not be unlocked."}',
        )
        with patch("infrapilot.vault_wsl.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(ValueError, "Vault could not be unlocked"):
                check_vault_in_wsl(None, project="demo", repository="team/demo", environment="preview",
                                   password="fixture-password")
