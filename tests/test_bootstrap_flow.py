import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrapilot import bootstrap_flow as flow

FIXTURE = Path(__file__).resolve().parents[1] / "examples/bootstrap/terraform-output.json"


@unittest.skipUnless(os.name == "posix", "Bootstrap runs on Linux or WSL.")
class BootstrapFlowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "outputs.tf").touch()
        for name in ("ansible.cfg", "inventory/hosts-dev.yml", "playbooks/site.yml"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.touch()
        self.run = self.root / "run"
        self.events = []
        self.fail_at = None
        fixtures = {
            "terraform": self.terraform,
            "run_playbook": self.playbook,
            "check_jenkins_ready": self.jenkins,
        }
        for name, handler in fixtures.items():
            mock = patch.object(flow, name, side_effect=handler)
            mock.start()
            self.addCleanup(mock.stop)
        for target, value in (
            ("jenkins_settings", ("https://jenkins.test", "https://jenkins.test/job/dp", "auth")),
            ("shutil.which", "/usr/bin/ansible-playbook"),
        ):
            mock = patch("infrapilot.bootstrap_flow." + target, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def terraform(self, directory, state, stage, *args, **kwargs):
        self.events.append(stage)
        if stage == self.fail_at:
            raise ValueError("Terraform failed")
        if stage == "plan":
            (directory / "platform.tfplan").write_bytes(b"approved plan")
        if stage == "output":
            self.assertEqual(args, ("-json", "infrapilot_bootstrap"))
            return FIXTURE.read_bytes()

    def playbook(self, output, checkout, **kwargs):
        self.events.append("ansible")
        self.assertEqual(output.read_bytes(), FIXTURE.read_bytes())
        self.assertTrue(kwargs["require_eks"] and kwargs["execute"])

    def jenkins(self, settings):
        self.events.append("jenkins")
        if self.fail_at == "jenkins":
            raise ValueError("Jenkins is not ready")

    def plan(self):
        result = flow.create_plan(
            self.root, self.root, self.run, workspace="default", backend_config=None, enable_eks=True,
        )
        return result["plan_sha256"]

    def test_reviewed_plan_then_apply_export_ansible_and_jenkins(self):
        digest = self.plan()
        self.assertEqual(self.events, ["init", "plan"])
        result = flow.apply_plan(self.run, digest)
        self.assertEqual(result["stage"], "ready")
        self.assertEqual(self.events, ["init", "plan", "apply", "output", "ansible", "jenkins"])
        flow.apply_plan(self.run, digest)
        self.assertEqual(len(self.events), 6)

    def test_plan_uses_selected_playbook_after_apply(self):
        playbook = "playbooks/preview.yml"
        (self.root / playbook).touch()
        (self.root / "playbooks/site.yml").unlink()
        plan = flow.create_plan(
            self.root, self.root, self.run, workspace="default", backend_config=None,
            enable_eks=True, playbook=playbook,
        )
        self.assertEqual(plan["ansible_playbook"], playbook)
        self.assertEqual(flow.apply_plan(self.run, plan["plan_sha256"])["stage"], "ready")
        self.assertEqual(flow.run_playbook.call_args.kwargs["playbook"], playbook)

    def test_failed_vault_check_leaves_plan_ready_to_retry(self):
        digest = self.plan()
        vault = self.root / flow.VAULT_PATH
        vault.parent.mkdir(parents=True, exist_ok=True)
        vault.write_text("$ANSIBLE_VAULT;1.1;AES256\n", encoding="utf-8")
        password_file = self.root / "vault-pass"
        password_file.touch()
        with patch.object(flow, "verify_bootstrap_vault", side_effect=ValueError("Vault could not be unlocked.")) as check:
            with self.assertRaisesRegex(ValueError, "Vault could not be unlocked"):
                flow.apply_plan(self.run, digest, vault_password_file=password_file)
        check.assert_called_once_with(self.root, password_file)
        self.assertEqual(self.events, ["init", "plan"])
        checkpoint = json.loads((self.run / "bootstrap.json").read_text())
        self.assertEqual(checkpoint["stage"], "planned")
        with patch.object(flow, "verify_bootstrap_vault") as check:
            self.assertEqual(flow.apply_plan(self.run, digest, vault_password_file=password_file)["stage"], "ready")
        check.assert_called_once_with(self.root, password_file)
        self.assertEqual(self.events, ["init", "plan", "apply", "output", "ansible", "jenkins"])

    def test_changed_plan_stops_before_apply(self):
        digest = self.plan()
        (self.run / "platform.tfplan").write_bytes(b"different plan")
        with self.assertRaisesRegex(ValueError, "does not match"):
            flow.apply_plan(self.run, digest)
        self.assertEqual(self.events, ["init", "plan"])

    def test_terraform_failure_prevents_configuration_and_replay(self):
        digest = self.plan()
        self.fail_at = "apply"
        with self.assertRaisesRegex(ValueError, "Terraform failed"):
            flow.apply_plan(self.run, digest)
        with self.assertRaisesRegex(ValueError, "Review Terraform state"):
            flow.apply_plan(self.run, digest)
        self.assertEqual(self.events, ["init", "plan", "apply"])

    def test_jenkins_failure_resumes_at_readiness(self):
        digest = self.plan()
        self.fail_at = "jenkins"
        with self.assertRaisesRegex(ValueError, "Jenkins is not ready"):
            flow.apply_plan(self.run, digest)
        checkpoint = json.loads((self.run / "bootstrap.json").read_text())
        self.assertEqual(checkpoint["stage"], "ansible_configured")
        self.fail_at = None
        self.assertEqual(flow.apply_plan(self.run, digest)["stage"], "ready")
        self.assertEqual(self.events, ["init", "plan", "apply", "output", "ansible", "jenkins", "jenkins"])
