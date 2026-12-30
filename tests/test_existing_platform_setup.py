import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, Request, Response

from infrapilot.api import check_existing_platform
from infrapilot.cli import main
from infrapilot.jenkins_eks import ExistingPlatform, configure_existing_platform

SETTINGS = {
    "repository": "team/app", "cluster_arn": "arn:aws:eks:us-east-2:123456789012:cluster/existing",
    "context": "existing", "namespace": "preview", "jenkins_job": "team/preview",
    "image_repository": "docker.io/team/app",
}
VERIFIED = {**SETTINGS, "jenkins_url": "https://jenkins.example.test", "namespace_uid": "approved-namespace"}
URL = "/onboarding/check-existing-platform"


class ExistingPlatformSetupTest(unittest.TestCase):
    def test_review_returns_only_safe_settings_and_requires_local_origin(self):
        def request(origin):
            return Request({
                "type": "http", "scheme": "http", "method": "POST", "path": URL,
                "server": ("127.0.0.1", 8003), "client": ("127.0.0.1", 5000),
                "headers": [(b"host", b"127.0.0.1:8003"), (b"origin", origin.encode())],
            })

        platform = ExistingPlatform.model_validate(SETTINGS)
        response = Response()
        with patch("infrapilot.api.configure_existing_platform", return_value={
            "namespace_uid": VERIFIED["namespace_uid"], "jenkins_url": VERIFIED["jenkins_url"],
        }) as configure:
            with self.assertRaises(HTTPException) as refused:
                check_existing_platform(platform, request("https://other.example.test"), response)
            self.assertEqual(refused.exception.status_code, 403)
            configure.assert_not_called()
            result = check_existing_platform(platform, request("http://127.0.0.1:8003"), response)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(result.model_dump(), {"schema_version": 1, **VERIFIED})

    def test_downloaded_connection_cannot_redirect_the_worker_to_another_controller(self):
        platform = ExistingPlatform.model_validate(VERIFIED)
        with patch("infrapilot.jenkins_eks.jenkins_settings",
                   return_value=("https://different.example.test", "https://different.example.test/job/preview", "auth")), \
             patch("infrapilot.jenkins_eks.check_jenkins_ready") as readiness, \
             self.assertRaisesRegex(ValueError, "differs from the reviewed connection"):
            configure_existing_platform(platform)
        readiness.assert_not_called()

    def test_worker_cannot_use_a_recreated_namespace_as_the_reviewed_target(self):
        platform = ExistingPlatform.model_validate(VERIFIED)
        with patch("infrapilot.jenkins_eks.jenkins_settings",
                   return_value=(VERIFIED["jenkins_url"], "https://jenkins.example.test/job/preview", "auth")), \
             patch("infrapilot.jenkins_eks.verify_existing_cluster"), patch("infrapilot.jenkins_eks.check_jenkins_ready"), \
             patch("infrapilot.jenkins_eks.check_target", return_value={"authorization": "allowed"}), \
             patch("infrapilot.jenkins_eks.namespace_uid", return_value="new-namespace"), \
             self.assertRaisesRegex(ValueError, "namespace identity changed"):
            configure_existing_platform(platform)

    def test_worker_uses_the_downloaded_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            download = Path(directory) / "existing-platform.json"
            download.write_text(json.dumps(VERIFIED), encoding="utf-8")
            args = ["infrapilot", "worker-jenkins-eks", "--connection-config", str(download), "--once"]
            config = {"jenkins_url": VERIFIED["jenkins_url"], "jenkins_repository": VERIFIED["repository"]}
            with patch("sys.argv", args), patch("infrapilot.jenkins_eks.configure_existing_platform", return_value=config) as configure, \
                 patch("infrapilot.automation.tick_preview") as tick:
                main()
            configure.assert_called_once_with(ExistingPlatform.model_validate(VERIFIED), project_config=None)
            tick.assert_called_once_with("existing", "preview", "docker.io/team/app", github=None, eks=config)
