import json
import subprocess
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Request, Response
from pydantic import ValidationError

from infrapilot import api, jenkins, jenkins_eks


ARN = "arn:aws:eks:us-east-2:123456789012:cluster/team-preview"
JENKINS_URL = "https://ci.example.test/jenkins"
SETTINGS = {
    "repository": "team/app", "cluster_arn": ARN, "context": "team-eks",
    "namespace": "preview", "jenkins_job": "team/app-preview", "image_repository": "registry.example.test:5000/team/app",
}


def request(path, origin=b"http://localhost:8003"):
    return Request({
        "type": "http", "scheme": "http", "path": path,
        "headers": [(b"host", b"localhost:8003"), (b"origin", origin)],
        "client": ("127.0.0.1", 51234),
    })


class PlatformConnectionDiscoveryTest(unittest.TestCase):
    def test_context_picker_returns_aliases_and_safe_arn_hints(self):
        config = {
            "contexts": [
                {"name": "team-eks", "context": {"cluster": ARN, "user": "private-user"}},
                {"name": "staging", "context": {"cluster": "alias-only"}},
                {"name": "kind-docker", "context": {"cluster": "local"}},
                {"name": "-flag", "context": {"cluster": ARN}},
            ],
            "users": [{"name": "private-user", "user": {"token": "hidden"}}],
        }
        with patch.object(jenkins_eks, "command", return_value=json.dumps(config)) as kubectl:
            result = jenkins_eks.list_eks_contexts()
        kubectl.assert_called_once_with("kubectl", "config", "view", "-o", "json", timeout=15)
        self.assertEqual(result, {"contexts": [
            {"context": "team-eks", "cluster_arn": ARN},
            {"context": "staging", "cluster_arn": None},
        ], "truncated": False})

    def test_job_picker_uses_only_the_configured_controller(self):
        payload = {"jobs": [
            {"name": "team", "jobs": [
                {"name": "app-preview", "buildable": True, "url": "https://other.example.test/"},
                {"name": "disabled", "buildable": False},
                {"name": "invalid/job", "buildable": True},
            ]},
            {"name": "root-job", "buildable": True},
        ]}
        with (
            patch.dict("os.environ", {
                "INFRAPILOT_JENKINS_URL": JENKINS_URL, "INFRAPILOT_JENKINS_USER": "preview-user",
                "INFRAPILOT_JENKINS_TOKEN": "fixture-token", "INFRAPILOT_JENKINS_JOB": "",
            }),
            patch.object(jenkins, "get", return_value=json.dumps(payload)) as fetch,
        ):
            result = jenkins.list_jenkins_jobs()
        self.assertEqual(result, {"jenkins_url": JENKINS_URL, "jobs": ["root-job", "team/app-preview"]})
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(fetch.call_args.args[1].startswith(f"{JENKINS_URL}/api/json?tree="))
        self.assertNotIn("fixture-token", str(result))

    def test_review_reports_missing_permissions_and_job_independently(self):
        platform = jenkins_eks.ExistingPlatform.model_validate(SETTINGS)
        settings = (JENKINS_URL, f"{JENKINS_URL}/job/team/job/app-preview", "private-auth")
        with (
            patch.object(jenkins_eks, "verify_existing_cluster"),
            patch.object(jenkins_eks, "check_target", return_value={
                "authorization": "denied", "checks": [{"status": "denied", "verb": "delete", "resource": "deployments.apps"}],
            }) as namespace,
            patch.object(jenkins_eks, "jenkins_settings", return_value=settings),
            patch.object(jenkins_eks, "check_jenkins_ready") as ready,
        ):
            result = jenkins_eks.review_existing_platform(platform)
        namespace.assert_called_once_with("team-eks", "preview")
        ready.assert_called_once_with(settings)
        self.assertIsNone(result["connection"])
        self.assertEqual(result["checks"]["cluster"]["status"], "passed")
        self.assertEqual(result["checks"]["jenkins"]["status"], "passed")
        self.assertIn("delete on deployments.apps", result["checks"]["namespace"]["detail"])

    def test_review_skips_namespace_for_wrong_cluster_and_sanitizes_job_failure(self):
        platform = jenkins_eks.ExistingPlatform.model_validate(SETTINGS)
        with (
            patch.object(jenkins_eks, "verify_existing_cluster", side_effect=ValueError("The context does not match the cluster.")),
            patch.object(jenkins_eks, "check_target") as namespace,
            patch.object(jenkins_eks, "jenkins_settings", side_effect=subprocess.TimeoutExpired(["private-command"], 10)),
        ):
            result = jenkins_eks.review_existing_platform(platform)
        namespace.assert_not_called()
        self.assertIsNone(result["connection"])
        self.assertEqual(result["checks"]["cluster"]["status"], "failed")
        self.assertEqual(result["checks"]["namespace"]["status"], "skipped")
        self.assertEqual(result["checks"]["jenkins"]["status"], "failed")
        self.assertNotIn("private-command", str(result))

    def test_review_returns_the_worker_connection_only_when_all_checks_pass(self):
        platform = jenkins_eks.ExistingPlatform.model_validate(SETTINGS)
        settings = (JENKINS_URL, f"{JENKINS_URL}/job/team/job/app-preview", "private-auth")
        with (
            patch.object(jenkins_eks, "verify_existing_cluster"),
            patch.object(jenkins_eks, "check_target", return_value={"authorization": "allowed"}),
            patch.object(jenkins_eks, "namespace_uid", return_value="namespace-id"),
            patch.object(jenkins_eks, "jenkins_settings", return_value=settings),
            patch.object(jenkins_eks, "check_jenkins_ready"),
        ):
            result = jenkins_eks.review_existing_platform(platform)
        self.assertEqual(result["connection"].model_dump(), {
            **SETTINGS, "schema_version": 1, "jenkins_url": JENKINS_URL, "namespace_uid": "namespace-id",
        })
        self.assertTrue(all(check["status"] == "passed" for check in result["checks"].values()))

    def test_malformed_connection_inputs_are_rejected(self):
        for field, invalid in (
            ("cluster_arn", "nm"), ("context", "--server"), ("namespace", "INVALID"),
            ("jenkins_job", "https://ci.example.test/job/app"), ("image_repository", "registry.example.test/team/app:latest"),
        ):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                jenkins_eks.ExistingPlatform.model_validate({**SETTINGS, field: invalid})

    def test_lookup_and_review_handlers_require_same_local_origin(self):
        platform = jenkins_eks.ExistingPlatform.model_validate(SETTINGS)
        for path, name, handler, args in (
            ("existing-eks-contexts", "list_eks_contexts", api.onboarding_eks_contexts, ()),
            ("existing-jenkins-jobs", "list_jenkins_jobs", api.onboarding_jenkins_jobs, ()),
            ("review-existing-jenkins-eks", "review_existing_platform", api.onboarding_review_existing_jenkins_eks, (platform,)),
        ):
            with self.subTest(path=path), patch.object(api, name, return_value={}) as operation:
                with self.assertRaises(HTTPException) as failure:
                    handler(*args, request(f"/onboarding/{path}", b"https://other.example.test"), Response())
                self.assertEqual(failure.exception.status_code, 403)
                operation.assert_not_called()
                response = Response()
                self.assertEqual(handler(*args, request(f"/onboarding/{path}"), response), {})
                self.assertEqual(response.headers["Cache-Control"], "no-store")
