import unittest

import yaml

from infrapilot.setup_validation import HOSTS, check_ansible, check_terraform, validation_check


class SetupValidationTest(unittest.TestCase):
    def test_inventory_uses_fixture_ips_and_rejects_a_swapped_host(self):
        files = {"ansible.cfg": "[defaults]", "playbooks/site.yml": "- hosts: all"}
        for profile, address_type in (("dev", "public"), ("prod", "private")):
            groups = {}
            for group, alias, role in HOSTS:
                target = {
                    "ansible_host": "{{ " + role + "_" + address_type + "_ip }}",
                    "private_ip": "{{ " + role + "_private_ip }}",
                }
                if profile == "prod" and role == "platform_ops":
                    target["ansible_connection"] = "local"
                groups[group] = {"hosts": {alias: target}}
            files[f"inventory/hosts-{profile}.yml"] = yaml.safe_dump({"all": {"children": groups}})

        _, hosts = check_ansible(files.__getitem__)
        self.assertEqual(hosts["dev"]["jenkins-controller"]["ansible_host"], "198.51.100.11")
        self.assertEqual(hosts["prod"]["jenkins-controller"]["ansible_host"], "10.20.1.11")
        files["inventory/hosts-dev.yml"] = files["inventory/hosts-dev.yml"].replace(
            "{{ jenkins_controller_public_ip }}", "{{ build_agent_public_ip }}",
        )
        result = validation_check("Ansible", lambda: check_ansible(files.__getitem__))
        self.assertEqual(result["status"], "blocked")
        self.assertIn("jenkins-controller ansible_host", result["detail"])

    def test_terraform_rejects_a_named_output_without_address_fields(self):
        files = {"outputs.tf": 'output "infrapilot_bootstrap" { value = { schema_version = 1, aws_region = "x", hosts = {}, eks = {} } }'}
        result = validation_check("Terraform", lambda: check_terraform(files.__getitem__))
        self.assertEqual(result["status"], "blocked")
        self.assertIn("public and private IPs", result["detail"])
