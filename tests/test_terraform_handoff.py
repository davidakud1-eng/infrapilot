import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from infrapilot import bootstrap_flow, bootstrap_inventory
from infrapilot.github_onboarding import GitHubResponse, existing_source_checks
from infrapilot.github_sources import source_paths
from infrapilot.onboarding import ExistingSource
from infrapilot.terraform_handoff import HandoffMapping, stage_mapped_inventory

MAPPING = HandoffMapping.model_validate({
    "jenkins_controller": {"public_ip": "controller.public", "private_ip": "controller.private"},
    "build_agent": {"public_ip": "agents.0.public", "private_ip": "agents.0.private"},
    "platform_ops": {"public_ip": "ops.public", "private_ip": "ops.private"},
    "aws_region": "deployment_region", "eks_cluster_name": "cluster_name", "eks_switch": None,
    "inventory_hosts": {"additional-worker": "agents.1.private", "another-worker": "agents.2.private"},
})


def outputs():
    values = {
        "controller": {"public": "198.51.100.11", "private": "10.0.0.11"},
        "agents": [
            {"public": "198.51.100.12", "private": "10.0.0.12"},
            {"public": "198.51.100.14", "private": "10.0.0.14"},
            {"public": "198.51.100.15", "private": "10.0.0.15"},
        ],
        "ops": {"public": "198.51.100.13", "private": "10.0.0.13"},
        "deployment_region": "us-east-2",
        "cluster_name": "mapped-preview",
    }
    return {key: {"sensitive": False, "value": value} for key, value in values.items()}


INVENTORY = """all:
  children:
    custom_workers:
      vars:
        ansible_user: ubuntu
      hosts:
        additional-worker:
          ansible_host: 192.0.2.44
          rack: east
        another-worker:
          ansible_host: 192.0.2.45
"""


class TerraformHandoffTest(unittest.TestCase):
    def test_outputs_normalize_into_standard_contract_and_additional_host_aliases(self):
        normalized, inventory = MAPPING.resolve(outputs(), require_eks=True)
        self.assertEqual(normalized["hosts"]["build_agent"]["private_ip"], "10.0.0.12")
        self.assertEqual(normalized["eks"], {"cluster_name": "mapped-preview"})
        self.assertEqual(inventory, {"additional-worker": "10.0.0.14", "another-worker": "10.0.0.15"})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "terraform-output.json"
            path.write_text(json.dumps(normalized))
            values = json.loads(bootstrap_inventory.render_inventory_vars(path, require_eks=True))
        self.assertEqual(values["aws_lbc_cluster_name"], "mapped-preview")

    def test_sensitive_invalid_and_missing_outputs_fail_before_ansible(self):
        payload = outputs()
        payload["ops"]["sensitive"] = True
        with self.assertRaisesRegex(ValueError, "non-sensitive"):
            MAPPING.resolve(payload, require_eks=True)
        payload = outputs()
        payload["agents"]["value"][1]["private"] = "127.0.0.1"
        with self.assertRaisesRegex(ValueError, "routable IPv4"):
            MAPPING.resolve(payload, require_eks=True)
        payload = outputs()
        payload["agents"]["value"] = payload["agents"]["value"][:1]
        with self.assertRaisesRegex(ValueError, r"agents\.1\.private"):
            MAPPING.resolve(payload, require_eks=True)

    def test_plan_accepts_unknown_after_apply_addresses_and_rejects_sensitive_outputs(self):
        changes = {name: {"actions": ["create"], "after_sensitive": False, "after_unknown": True}
                   for name in outputs()}
        MAPPING.check_plan({"output_changes": changes}, require_eks=True)
        changes["agents"]["after_sensitive"] = True
        with self.assertRaisesRegex(ValueError, "sensitive"):
            MAPPING.check_plan({"output_changes": changes}, require_eks=True)

    def test_inventory_overrides_only_replace_chosen_addresses_in_staged_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inventory = root / "inventory/hosts-dev.yml"
            inventory.parent.mkdir()
            inventory.write_text(INVENTORY)
            with stage_mapped_inventory(root, {"additional-worker": "10.0.0.14"}) as staged:
                content = yaml.safe_load((staged / "inventory/hosts-dev.yml").read_text())
                group = content["all"]["children"]["custom_workers"]
                self.assertEqual(group["vars"]["ansible_user"], "ubuntu")
                self.assertEqual(group["hosts"]["additional-worker"], {"ansible_host": "10.0.0.14", "rack": "east"})
                self.assertEqual(group["hosts"]["another-worker"]["ansible_host"], "192.0.2.45")
                self.assertEqual(inventory.read_text(), INVENTORY)
            self.assertFalse(staged.exists())
            with self.assertRaisesRegex(ValueError, "aliases were not found"):
                with stage_mapped_inventory(root, {"missing-worker": "10.0.0.19"}):
                    self.fail("An invalid alias must prevent staging.")

    def test_existing_terraform_can_decline_the_default_eks_switch(self):
        self.assertEqual(bootstrap_flow.eks_switch_args(MAPPING, True), ())
        changed = MAPPING.model_copy(update={"eks_switch": "my_eks_enabled"})
        self.assertEqual(bootstrap_flow.eks_switch_args(changed, False), ("-var=my_eks_enabled=false",))
        self.assertEqual(bootstrap_flow.eks_switch_args(None, True), ("-var=enable_eks_runtime=true",))

    def test_root_picker_surfaces_custom_main_next_to_existing_standard_stack(self):
        self.assertEqual(source_paths("terraform", {"standard/outputs.tf", "standard/variables.tf", "env/dev/main.tf.json"}),
                         {"roots": [{"directory": "standard"}, {"directory": "env/dev"}]})

    def test_github_source_review_accepts_a_mapped_root_without_outputs_tf(self):
        source = ExistingSource(repository="example/platform", commit="a" * 40, directory="live")
        tree = "b" * 40

        def get(endpoint):
            if "/git/commits/" in endpoint:
                return GitHubResponse(200, {"sha": source.commit, "tree": {"sha": tree}})
            return GitHubResponse(200, {"tree": [{"path": "live/main.tf", "type": "blob", "mode": "100644"}]})

        self.assertEqual(existing_source_checks(get, "Terraform", source)[0]["status"], "blocked")
        checking = existing_source_checks(get, "Terraform", source, mapped_terraform=True)
        self.assertEqual(checking[0]["status"], "passed")

    def test_approved_apply_reads_mapped_outputs_and_runs_ansible_with_overrides(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan = root / "platform.tfplan"
            plan.write_bytes(b"reviewed")
            inventory = root / "inventory/hosts-dev.yml"
            inventory.parent.mkdir()
            inventory.write_text(INVENTORY)
            checksum = bootstrap_flow.plan_digest(plan)
            bootstrap_flow.save_progress(root, {
                "terraform_handoff": MAPPING.model_dump(), "enable_eks": True, "ansible_repo": str(root),
            }, "planned", plan_sha256=checksum)
            with (
                patch.object(bootstrap_flow, "ansible_checkout", return_value=root),
                patch.object(bootstrap_flow, "jenkins_settings", return_value=("url", "https://ci.example.org/job/app", "auth")),
                patch.object(bootstrap_flow, "runner_password_file", return_value=None),
                patch.object(bootstrap_flow.shutil, "which", return_value="/usr/bin/ansible-playbook"),
                patch.object(bootstrap_flow, "run_playbook") as playbook,
                patch.object(bootstrap_flow, "check_jenkins_ready"),
                patch.object(bootstrap_flow, "terraform", return_value=json.dumps(outputs()).encode()) as terraform,
            ):
                result = bootstrap_flow.apply_plan(root, checksum)
            self.assertEqual(result["stage"], "ready")
            terraform.assert_any_call(root, result, "output", "-json", capture=True)
            self.assertEqual(playbook.call_args.kwargs["inventory_host_addresses"]["another-worker"], "10.0.0.15")
            self.assertEqual(json.loads((root / "terraform-output.json").read_text())["eks"]["cluster_name"], "mapped-preview")
