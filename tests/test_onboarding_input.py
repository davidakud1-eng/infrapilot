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
