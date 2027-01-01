import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from infrapilot.provisioning_progress import PROGRESS_FILE, track_provisioning


class ProvisioningProgressTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.report = self.directory / PROGRESS_FILE

    def test_receipt_does_not_copy_private_checkpoint_or_exception_text(self):
        checkpoint = self.directory / "bootstrap.json"
        private = '{"token": "private token", "stage": "terraform_applied"}'
        checkpoint.write_text(private, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "private error"):
            with track_provisioning(self.directory, "jenkins_eks", separate_eks=True) as progress:
                progress.update("approval", "waiting")
                waiting = json.loads(self.report.read_text(encoding="utf-8"))
                self.assertEqual(waiting["status"], "waiting")
                progress.update("ansible")
                raise ValueError("private error")
        raw = self.report.read_text(encoding="utf-8")
        receipt = json.loads(raw)
        self.assertEqual((receipt["phase"], receipt["status"]), ("ansible", "stopped"))
        self.assertTrue(receipt["separate_eks"])
        self.assertNotIn("private", raw)
        self.assertEqual(checkpoint.read_text(encoding="utf-8"), private)

    def test_retry_replaces_stopped_snapshot_without_leaving_temporary_files(self):
        with self.assertRaises(ValueError):
            with track_provisioning(self.directory, "actions_kind") as progress:
                progress.update("namespace")
                raise ValueError
        with track_provisioning(self.directory, "actions_kind") as progress:
            progress.update("readiness", "complete")
        snapshot = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual((snapshot["route"], snapshot["status"]), ("actions_kind", "complete"))
        self.assertEqual(list(self.directory.iterdir()), [self.report])

    def test_failed_monitor_write_does_not_block_provisioning(self):
        with patch.object(Path, "replace", side_effect=OSError), self.assertLogs(
            "infrapilot.provisioning_progress", level="WARNING",
        ):
            with track_provisioning(self.directory, "actions_eks") as progress:
                progress.update("terraform")
        self.assertEqual(list(self.directory.iterdir()), [])
