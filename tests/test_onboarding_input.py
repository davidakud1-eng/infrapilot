import unittest

from pydantic import ValidationError

from infrapilot.onboarding import OnboardingRequest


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
