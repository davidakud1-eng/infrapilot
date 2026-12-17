import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import hcl2
from pydantic import ValidationError

from infrapilot.onboarding import ANSIBLE_NOTES, TERRAFORM_NOTES, OnboardingRequest, bundle, project_comments, terraform_files
from infrapilot.onboarding_aws import instance_type_options


class OnboardingInputTest(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "name": "payments-api", "repository": "company/payments-api",
            "environment": "preview", "state_bucket": "example-platform-state",
            "admin_cidr": "203.0.113.42/32", "key_pair": "preview-key",
            "dockerhub_repository": "company/payments-api", "dockerhub_username": "preview-ci",
            "sonar_project": "company_payments", "sonar_organization": "company",
            "snyk_organization": "company",
        }

    def test_pasted_spacing_is_removed_before_validation(self):
        padded = {name: f" \t{value}\u00a0 " for name, value in self.settings.items()}
        padded["artifactory"] = {"repository_url": " https://artifacts.example.com/maven ", "username": " preview-ci "}
        request = OnboardingRequest.model_validate(padded)
        self.assertEqual(request.model_dump(include=self.settings.keys()), self.settings)
        self.assertEqual(request.artifactory.model_dump(), {
            "repository_url": "https://artifacts.example.com/maven",
            "username": "preview-ci",
        })

    def test_invalid_patterns_and_unrestricted_access_still_fail(self):
        for name, value in (("repository", " company/payments api "), ("admin_cidr", " 0.0.0.0/0 ")):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                OnboardingRequest.model_validate({**self.settings, name: value})

    def test_existing_sources_can_omit_generated_settings(self):
        generated_settings = {"state_bucket", "admin_cidr", "key_pair", "dockerhub_username"}
        settings = {name: value for name, value in self.settings.items() if name not in generated_settings}
        settings["existing_terraform"] = {
            "repository": "company/platform", "commit": "a" * 40, "directory": "environments/preview",
        }
        settings["existing_ansible"] = {
            "repository": "company/config", "commit": "b" * 40, "jenkins_job": "apps/payments-api",
        }
        request = OnboardingRequest.model_validate(settings)
        self.assertEqual(request.existing_terraform.directory, "environments/preview")
        self.assertEqual(request.existing_ansible.jenkins_job, "apps/payments-api")
        for source in ("existing_terraform", "existing_ansible"):
            missing_source = {key: value for key, value in settings.items() if key != source}
            with self.subTest(source=source), self.assertRaises(ValidationError):
                OnboardingRequest.model_validate(missing_source)

    def test_existing_source_paths_cannot_leave_the_checkout(self):
        for directory in ("../preview", "platform/../preview", "/tmp/preview"):
            with self.subTest(directory=directory), self.assertRaises(ValidationError):
                OnboardingRequest.model_validate({
                    **self.settings,
                    "existing_terraform": {
                        "repository": "company/platform", "commit": "a" * 40, "directory": directory,
                    },
                })

    def test_generated_terraform_requires_two_distinct_zones_in_its_region(self):
        for first, second in ((None, None), ("eu-west-1a", "eu-west-1a"), ("eu-west-1a", "us-east-2b")):
            with self.subTest(first=first, second=second), self.assertRaises(ValidationError):
                OnboardingRequest(**self.settings, region="eu-west-1", az_a=first, az_b=second)

    def test_generated_aws_settings_reach_subnets_backend_and_ami(self):
        request = OnboardingRequest(
            **self.settings, region="eu-west-1", az_a="eu-west-1c", az_b="eu-west-1a",
            ami_id="ami-0123456789abcdef0",
        )
        source = {
            "backend.tf": b'region = "us-east-2"\n',
            "compute.tf": (
                b'default     = "ami-028ba4d4ccb4b7b72"\n'
                b'ami                         = var.amazon_linux_ami_id\n'
                b'subnet_id = aws_subnet.public["us-east-2b"].id\n'
            ),
            "eks.tf": b'subnet_ids = [aws_subnet.private["us-east-2a"].id, aws_subnet.private["us-east-2b"].id]\n',
        }
        with patch("infrapilot.onboarding.snapshot", return_value=source):
            files = terraform_files(Path("."), request, "payments-api-preview")
        values = json.loads(files["terraform.tfvars.json"])
        self.assertEqual(values["aws_region"], "eu-west-1")
        self.assertEqual(values["public_subnets"], {"eu-west-1c": "10.0.0.0/20", "eu-west-1a": "10.0.32.0/20"})
        self.assertEqual(values["private_subnets"], {"eu-west-1c": "10.0.16.0/20", "eu-west-1a": "10.0.48.0/20"})
        self.assertEqual(values["amazon_linux_ami_id"], request.ami_id)
        self.assertEqual(values["key_pair_name"], "preview-key")
        self.assertIn(b'region = "eu-west-1"', files["backend.tf"])
        self.assertIn(b'public["eu-west-1a"]', files["compute.tf"])
        self.assertIn(b'private["eu-west-1c"]', files["eks.tf"])
        self.assertIn(b'private["eu-west-1a"]', files["eks.tf"])
        self.assertIn(b"local.infrapilot_ec2_ami", files["compute.tf"])
        self.assertIn(b"var.amazon_linux_ami_id == null ? 1 : 0", files["ami.tf"])

    def test_compute_sizes_reach_each_generated_resource(self):
        source = {
            "compute.tf": (
                b'resource "aws_instance" "jenkins_controller" {\n  instance_type = var.instance_type\n}\n'
                b'resource "aws_instance" "build_agent" {\n  instance_type = var.instance_type\n}\n'
                b'resource "aws_instance" "platform_ops" {\n  instance_type = var.platform_ops_instance_type\n}\n'
            ),
            "eks.tf": b'instance_types = [\n    "t3.medium"\n  ]\n',
        }
        for build_agent in ("m6i.xlarge", None):
            with self.subTest(build_agent=build_agent):
                request = OnboardingRequest(
                    **self.settings, host_type="t3.large", build_agent_type=build_agent,
                    ops_type="m6i.large", eks_node_type="c6i.large",
                )
                with patch("infrapilot.onboarding.snapshot", return_value=source.copy()):
                    files = terraform_files(Path("."), request, "payments-api-preview")
                values = json.loads(files["terraform.tfvars.json"])
                self.assertEqual(values["instance_type"], "t3.large")
                self.assertEqual(values["build_agent_instance_type"], build_agent or "t3.large")
                self.assertEqual(values["platform_ops_instance_type"], "m6i.large")
                self.assertEqual(values["eks_node_instance_type"], "c6i.large")
                self.assertIn(b'"jenkins_controller" {\n  instance_type = var.instance_type', files["compute.tf"])
                self.assertIn(b'"build_agent" {\n  instance_type = var.build_agent_instance_type', files["compute.tf"])
                self.assertIn(b'"platform_ops" {\n  instance_type = var.platform_ops_instance_type', files["compute.tf"])
                self.assertIn(b"instance_types = [var.eks_node_instance_type]", files["eks.tf"])

    def test_instance_type_choices_use_zone_offerings_and_architecture_filter(self):
        with patch("infrapilot.onboarding_aws.aws_json", side_effect=[
            {"InstanceTypeOfferings": [
                {"Location": "eu-west-1c", "InstanceType": "c6i.large"},
                {"Location": "eu-west-1c", "InstanceType": "m6i.large"},
                {"Location": "eu-west-1a", "InstanceType": "m6i.large"},
                {"Location": "eu-west-1a", "InstanceType": "m6g.large"},
            ]},
            {"InstanceTypes": [{"InstanceType": name} for name in ("c6i.large", "m6i.large", "t3.medium")]},
        ]) as aws:
            choices = instance_type_options("eu-west-1", "eu-west-1c", "eu-west-1a")
        self.assertEqual(choices, {
            "first_zone": ["c6i.large", "m6i.large"],
            "second_zone": ["m6i.large"],
            "both_zones": ["m6i.large"],
        })
        self.assertIn("Name=processor-info.supported-architecture,Values=x86_64", aws.call_args.args)
        self.assertIn("Name=location,Values=eu-west-1c,eu-west-1a", aws.call_args_list[0].args)

    def test_generated_jenkins_ssh_is_scoped_to_controller_and_agents(self):
        request = OnboardingRequest(**self.settings)
        with patch("infrapilot.onboarding.snapshot", return_value={}):
            files = terraform_files(Path("."), request, "payments-api-preview")
        rules = hcl2.loads(files["jenkins_agent_ssh.tf"].decode())["resource"]
        self.assertEqual(rules, [{
            "aws_vpc_security_group_ingress_rule": {
                "jenkins_controller_to_agents": {
                    "for_each": {
                        "build_agent": "${aws_security_group.build_agent.id}",
                        "platform_ops": "${aws_security_group.platform_ops.id}",
                    },
                    "security_group_id": "${each.value}",
                    "referenced_security_group_id": "${aws_security_group.jenkins.id}",
                    "description": "SSH from the Jenkins controller",
                    "ip_protocol": "tcp",
                    "from_port": 22,
                    "to_port": 22,
                },
            },
        }])

    def test_bundled_pipeline_has_build_and_report_stages_only(self):
        request = OnboardingRequest.model_validate({
            **self.settings,
            "existing_terraform": {"repository": "company/platform", "commit": "a" * 40},
            "existing_ansible": {"repository": "company/config", "commit": "b" * 40, "jenkins_job": "payments"},
        })
        with patch.dict("os.environ", {"INFRAPILOT_ONBOARDING_TEMPLATES": ""}):
            with ZipFile(io.BytesIO(bundle(request))) as archive:
                pipeline = archive.read("app/Jenkinsfile").decode()
                self.assertNotIn("terraform/jenkins_agent_ssh.tf", archive.namelist())
        self.assertIn("stage('Publish Verified InfraPilot Image')", pipeline)
        self.assertIn("archiveArtifacts artifacts: 'infrapilot-build-report.json'", pipeline)
        self.assertIn('"repository": "company/payments-api"', pipeline)
        for inherited in ("env.INFRAPILOT_BUILD", "stage('Deploy to EKS')", "helm upgrade", "kubectl"):
            self.assertNotIn(inherited, pipeline)


    def test_generated_comments_name_the_target_and_leave_settings_intact(self):
        request = OnboardingRequest.model_validate({**self.settings, "name": "dp-payments"})
        terraform = {
            "eks.tf": b'# DP EKS\n# dp-eks-cluster\nresource "aws_eks_cluster" "dp_cluster" {}\n',
        }
        ansible = {"inventory/hosts-dev.yml": b'---\r\n# DP DevSecOps Platform Inventory\r\nall: {}\r\n'}
        project_comments(terraform, request, "Terraform", TERRAFORM_NOTES)
        project_comments(ansible, request, "Ansible", ANSIBLE_NOTES)
        self.assertIn(b"# dp-payments-preview-eks-cluster\n", terraform["eks.tf"])
        self.assertIn(b'# Terraform component for company/payments-api.\n', terraform["eks.tf"])
        self.assertIn(b'resource "aws_eks_cluster" "dp_cluster" {}\n', terraform["eks.tf"])
        inventory = ansible["inventory/hosts-dev.yml"]
        self.assertTrue(inventory.startswith(b"---\r\n# Generated by InfraPilot"))
        self.assertIn(b"current public and private addresses from Terraform", inventory)
        self.assertTrue(inventory.endswith(b"all: {}\r\n"))
