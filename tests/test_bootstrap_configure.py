import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrapilot.bootstrap_configure import check_jenkins_ready, configure_from_output

FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "bootstrap" / "terraform-output.json"
SETTINGS = ("https://jenkins.example.test", "https://jenkins.example.test/job/preview", "test-auth")


class ConfigureBootstrapTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.checkout = Path(directory.name)
        for name in ("ansible.cfg", "inventory/hosts-dev.yml", "inventory/hosts-prod.yml", "playbooks/site.yml"):
            path = self.checkout / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def test_offline_preview_passes_generated_variables_to_existing_inventory(self):
        def check_command(args, **options):
            self.assertEqual(options["cwd"], self.checkout.resolve())
            self.assertEqual(args[:5], ["ansible-playbook", "-i", "inventory/hosts-dev.yml", "playbooks/site.yml", "--extra-vars"])
            self.assertEqual(args[6:], ["--list-hosts"])
            path = Path(args[5][1:])
            variables = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(variables["jenkins_controller_public_ip"], "198.51.100.11")
            self.assertEqual(variables["build_agent_private_ip"], "10.20.1.12")
            self.assertTrue(variables["eks_runtime_enabled"])

        with patch("infrapilot.bootstrap_configure.subprocess.run", side_effect=check_command) as playbook, \
             patch("infrapilot.bootstrap_configure.jenkins_settings") as jenkins:
            configure_from_output(FIXTURE, self.checkout, require_eks=True)
        self.assertFalse(Path(playbook.call_args.args[0][5][1:]).exists())
        jenkins.assert_not_called()

    def test_production_preview_lists_hosts_without_running_address_check(self):
        with patch("infrapilot.bootstrap_configure.subprocess.run") as run:
            configure_from_output(FIXTURE, self.checkout, inventory="prod", require_eks=True)
        run.assert_called_once()
        args = run.call_args.args[0]
        self.assertEqual(args[:3], ["ansible-playbook", "-i", "inventory/hosts-prod.yml"])
        self.assertIn("--list-hosts", args)

    def test_production_execution_rejects_a_runner_with_the_wrong_private_address(self):
        address = subprocess.CompletedProcess([], 0, stdout='[{"addr_info":[{"local":"10.20.2.99"}]}]')
        with patch("infrapilot.bootstrap_configure.jenkins_settings", return_value=SETTINGS), \
             patch("infrapilot.bootstrap_configure.subprocess.run", return_value=address) as run:
            with self.assertRaisesRegex(ValueError, "Platform Ops host"):
                configure_from_output(FIXTURE, self.checkout, inventory="prod", execute=True)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["ip", "-j", "-4", "address", "show"])

    def test_production_execution_uses_private_inventory_on_platform_ops(self):
        address = subprocess.CompletedProcess([], 0, stdout='[{"addr_info":[{"local":"10.20.2.13"}]}]')
        with patch("infrapilot.bootstrap_configure.jenkins_settings", return_value=SETTINGS), \
             patch("infrapilot.bootstrap_configure.subprocess.run", side_effect=[address, None]) as run, \
             patch("infrapilot.bootstrap_configure.check_jenkins_ready", return_value=SETTINGS[1]):
            self.assertEqual(
                configure_from_output(FIXTURE, self.checkout, inventory="prod", execute=True),
                SETTINGS[1],
            )
        self.assertEqual(run.call_args.args[0][:3], ["ansible-playbook", "-i", "inventory/hosts-prod.yml"])
        self.assertNotIn("--list-hosts", run.call_args.args[0])

    def test_playbook_failure_skips_jenkins_and_readiness_failure_is_actionable(self):
        with patch("infrapilot.bootstrap_configure.jenkins_settings", return_value=SETTINGS), \
             patch("infrapilot.bootstrap_configure.subprocess.run") as playbook, \
             patch("infrapilot.bootstrap_configure.check_jenkins_ready") as readiness:
            playbook.side_effect = subprocess.CalledProcessError(2, "ansible-playbook")
            with self.assertRaises(subprocess.CalledProcessError):
                configure_from_output(FIXTURE, self.checkout, execute=True)
            readiness.assert_not_called()
            playbook.side_effect = None
            readiness.side_effect = ValueError("The job is not ready.")
            with self.assertRaisesRegex(ValueError, "Ansible completed.*bootstrap-check-jenkins"):
                configure_from_output(FIXTURE, self.checkout, execute=True)
            self.assertNotIn("--list-hosts", playbook.call_args.args[0])
            readiness.assert_called_once_with(SETTINGS)

    def test_jenkins_requires_enabled_job_and_both_parameters(self):
        with patch("infrapilot.bootstrap_configure.get") as get_metadata:
            get_metadata.return_value = b'{"buildable":false}'
            with self.assertRaisesRegex(ValueError, "not ready"):
                check_jenkins_ready(SETTINGS)
            get_metadata.return_value = b'{"buildable":true,"property":[{"parameterDefinitions":[{"name":"GIT_COMMIT"}]}]}'
            with self.assertRaisesRegex(ValueError, "INFRAPILOT_RUN_ID"):
                check_jenkins_ready(SETTINGS)
            get_metadata.return_value = b'{"buildable":true,"property":[{"parameterDefinitions":[{"name":"GIT_COMMIT"},{"name":"INFRAPILOT_RUN_ID"}]}]}'
            self.assertEqual(check_jenkins_ready(SETTINGS), SETTINGS[1])
            self.assertIn("/job/preview/api/json", get_metadata.call_args.args[1])
