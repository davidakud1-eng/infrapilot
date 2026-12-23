import unittest
from pathlib import Path
from unittest.mock import patch

import hcl2

from infrapilot.onboarding import OnboardingRequest, terraform_files
from infrapilot.onboarding_aws import aws_profiles, state_bucket_choices, verify_state_bucket

IDENTITY = {"Account": "012345678901", "Arn": "arn:aws:sts::012345678901:assumed-role/preview/runner"}


class StateBucketTests(unittest.TestCase):
    @patch("infrapilot.onboarding_aws.aws_output", return_value="default\npreview\npreview\nnot a profile\n")
    def test_load_host_profile_names(self, run):
        self.assertEqual(aws_profiles(), ["default", "preview"])
        run.assert_called_once_with("configure", "list-profiles")

    @patch("infrapilot.onboarding_aws.aws_json")
    def test_list_uses_same_profile_for_identity_and_regional_buckets(self, aws):
        aws.side_effect = [IDENTITY, {"Buckets": [
            {"Name": "state.preview", "BucketRegion": "us-east-2"},
            {"Name": "state-preview", "BucketRegion": "us-east-2"},
            {"Name": "wrong-region", "BucketRegion": "us-west-2"},
            {"Name": "unconfirmed-region"},
        ]}]
        result = state_bucket_choices("us-east-2", "preview")
        self.assertEqual(result["buckets"], ["state-preview", "state.preview"])
        self.assertEqual(result["account"], IDENTITY["Account"])
        self.assertTrue(all(call.kwargs["profile"] == "preview" for call in aws.call_args_list))
        self.assertIn("--bucket-region", aws.call_args.args)

    @patch("infrapilot.onboarding_aws.aws_json")
    def test_manual_bucket_verifies_region_and_owner_without_listing(self, aws):
        aws.side_effect = [IDENTITY, {"BucketRegion": "us-west-2"}]
        with self.assertRaisesRegex(ValueError, "The bucket is in us-west-2"):
            verify_state_bucket("state.preview", "us-east-2", "preview")
        self.assertEqual(aws.call_args.args, (
            "s3api", "head-bucket", "--bucket", "state.preview", "--region", "us-east-2",
            "--expected-bucket-owner", IDENTITY["Account"],
        ))
        self.assertEqual(aws.call_args.kwargs["profile"], "preview")
        aws.side_effect = [IDENTITY, {"BucketRegion": "us-east-2"}, {"Status": "Enabled"}]
        result = verify_state_bucket("state.preview", "us-east-2")
        self.assertEqual((result["bucket"], result["versioning"]), ("state.preview", "Enabled"))
        aws.side_effect = [IDENTITY, {"BucketRegion": "us-east-2"}, ValueError("AccessDenied")]
        self.assertEqual(verify_state_bucket("state.preview", "us-east-2")["versioning"], "unavailable")

    def test_generated_state_uses_selected_bucket_and_scopes_provider_account(self):
        request = OnboardingRequest(
            name="demo", repository="owner/demo", environment="preview",
            state_bucket="state.preview", aws_account=IDENTITY["Account"], key_pair="preview",
            admin_cidr="203.0.113.42/32", dockerhub_repository="owner/demo", dockerhub_username="owner",
            existing_pipeline_path="Jenkinsfile",
        )
        fixtures = {
            "providers.tf": b'provider "aws" {\n  region = var.aws_region\n}\n',
            "backend.tf": b'''terraform {
  backend "s3" {
    bucket = "dp-terraform-state-686953641182"
    key    = "dp-platform/terraform.tfstate"
    region = "us-east-2"
  }
}
''',
        }
        with patch("infrapilot.onboarding.snapshot", return_value=fixtures):
            files = terraform_files(Path("."), request, "demo-preview")
        backend = hcl2.loads(files["backend.tf"].decode())["terraform"][0]["backend"][0]["s3"]
        self.assertEqual((backend["bucket"], backend["key"]), ("state.preview", "demo-preview/terraform.tfstate"))
        provider = hcl2.loads(files["providers.tf"].decode())["provider"][0]["aws"]
        self.assertEqual(provider["allowed_account_ids"], [IDENTITY["Account"]])
