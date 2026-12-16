import io
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from pydantic import ValidationError

from infrapilot.onboarding import ANSIBLE_NOTES, TERRAFORM_NOTES, OnboardingRequest, bundle, project_comments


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

    def test_bundled_pipeline_has_build_and_report_stages_only(self):
        request = OnboardingRequest.model_validate({
            **self.settings,
            "existing_terraform": {"repository": "company/platform", "commit": "a" * 40},
            "existing_ansible": {"repository": "company/config", "commit": "b" * 40, "jenkins_job": "payments"},
        })
        with patch.dict("os.environ", {"INFRAPILOT_ONBOARDING_TEMPLATES": ""}):
            with ZipFile(io.BytesIO(bundle(request))) as archive:
                pipeline = archive.read("app/Jenkinsfile").decode()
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
