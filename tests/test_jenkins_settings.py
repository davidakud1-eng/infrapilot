import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from infrapilot.jenkins import jenkins_settings


class JenkinsSettingsTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Requires POSIX secret file permissions")
    def test_generated_token_file_is_used_with_the_bot_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "jenkins-api-token"
            token_file.write_text("generated-token\n", encoding="utf-8")
            token_file.chmod(0o600)
            with patch.dict(os.environ, {
                "INFRAPILOT_JENKINS_URL": "https://jenkins.example.test",
                "INFRAPILOT_JENKINS_JOB": "team/preview",
                "INFRAPILOT_JENKINS_USER": "legacy-admin",
                "INFRAPILOT_JENKINS_TOKEN": "legacy-token",
                "INFRAPILOT_JENKINS_TOKEN_FILE": "",
            }, clear=True):
                base, job, auth = jenkins_settings(token_file=token_file)
            self.assertEqual(base, "https://jenkins.example.test")
            self.assertEqual(job, "https://jenkins.example.test/job/team/job/preview")
            self.assertEqual(base64.b64decode(auth).decode(), "infrapilot-bot:generated-token")

    @unittest.skipUnless(os.name == "posix", "Requires POSIX secret file permissions")
    def test_token_file_must_be_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "jenkins-api-token"
            token_file.write_text("generated-token\n", encoding="utf-8")
            token_file.chmod(0o640)
            with patch.dict(os.environ, {
                "INFRAPILOT_JENKINS_URL": "https://jenkins.example.test",
                "INFRAPILOT_JENKINS_JOB": "preview",
            }, clear=True):
                with self.assertRaisesRegex(ValueError, "group or other users"):
                    jenkins_settings(token_file=token_file)

    def test_endpoint_can_be_resolved_before_the_token_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / "jenkins-api-token"
            token_file.write_text("generated-token\n", encoding="utf-8")
            token_file.chmod(0o644)
            with patch.dict(os.environ, {
                "INFRAPILOT_JENKINS_URL": "https://jenkins.example.test",
                "INFRAPILOT_JENKINS_JOB": "preview",
                "INFRAPILOT_JENKINS_TOKEN_FILE": str(token_file),
            }, clear=True):
                base, job, auth = jenkins_settings(require_auth=False)
        self.assertEqual((base, job, auth), (
            "https://jenkins.example.test",
            "https://jenkins.example.test/job/preview",
            "",
        ))
