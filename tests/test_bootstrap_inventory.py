import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from infrapilot.bootstrap_inventory import render_inventory_vars


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "bootstrap" / "terraform-output.json"


class BootstrapInventoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.saved_output = Path(directory.name) / "output.json"
        self.bootstrap = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def render(self, *, require_eks=False):
        self.saved_output.write_text(json.dumps(self.bootstrap), encoding="utf-8")
        return json.loads(render_inventory_vars(self.saved_output, require_eks=require_eks))

    def test_exports_ansible_variables_for_all_three_roles(self):
        self.assertEqual(self.render(require_eks=True), {
            "jenkins_controller_public_ip": "198.51.100.11",
            "jenkins_controller_private_ip": "10.20.1.11",
            "build_agent_public_ip": "198.51.100.12",
            "build_agent_private_ip": "10.20.1.12",
            "platform_ops_public_ip": "198.51.100.13",
            "platform_ops_private_ip": "10.20.2.13",
            "eks_runtime_enabled": True,
            "aws_lbc_region": "us-east-2",
            "aws_lbc_cluster_name": "dp-eks-demo",
        })

    def test_infrastructure_only_output(self):
        self.bootstrap["eks"] = None
        self.assertFalse(self.render()["eks_runtime_enabled"])
        with self.assertRaisesRegex(ValueError, "reported no EKS cluster"):
            self.render(require_eks=True)

    def test_blocks_bad_host_and_unsupported_contract(self):
        del self.bootstrap["hosts"]["build_agent"]["private_ip"]
        with self.assertRaisesRegex(ValueError, r"hosts\.build_agent\.private_ip"):
            self.render()
        self.bootstrap["hosts"]["build_agent"]["private_ip"] = "host-from-untrusted-output"
        with self.assertRaisesRegex(ValueError, r"hosts\.build_agent\.private_ip"):
            self.render()
        self.bootstrap["hosts"]["build_agent"]["private_ip"] = "10.20.1.11"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.render()
        self.bootstrap["schema_version"] = 2
        with self.assertRaisesRegex(ValueError, "schema_version"):
            self.render()

    def test_cli_writes_utf8_and_refuses_to_overwrite(self):
        output = self.saved_output.parent / "ansible.json"
        args = [
            sys.executable, "-m", "infrapilot.cli", "bootstrap-inventory", str(FIXTURE),
            "--out", str(output), "--require-eks",
        ]
        subprocess.run(args, check=True, capture_output=True)
        expected = output.read_bytes()
        self.assertEqual(json.loads(expected)["aws_lbc_cluster_name"], "dp-eks-demo")
        result = subprocess.run(args, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(output.read_bytes(), expected)
