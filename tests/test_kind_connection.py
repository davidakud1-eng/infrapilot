import subprocess
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Request, Response
from pydantic import ValidationError

from infrapilot import api, github_flow


class KindConnectionTest(unittest.TestCase):
    def setUp(self):
        self.connection = github_flow.KindConnection(
            repository="example/InfraPilot", context="kind-preview", namespace="infrapilot-preview",
        )

    def test_connection_resolves_workflow_and_catalog_with_read_only_checks(self):
        revision = "a" * 40
        with (
            patch.object(github_flow, "approved_workflow", return_value=("example/infrapilot", revision)),
            patch.object(github_flow, "api", side_effect=[
                {"commit": {"sha": revision}},
                {"state": "active", "path": github_flow.WORKFLOW},
            ]) as github,
            patch.object(github_flow, "validate_local_api") as loopback,
            patch.object(github_flow, "namespace_uid", return_value="namespace-id"),
            patch.object(github_flow, "check_target", return_value={"authorization": "allowed"}),
            patch.object(github_flow, "command", return_value="kubernetes.io/dockerconfigjson") as kubectl,
        ):
            settings = self.connection.model_copy(update={"image_pull_secret": "registry-pull"})
            result = github_flow.check_kind_connection(settings)
        self.assertEqual(result["project_id"], "catalog-status")
        self.assertEqual(result["repository"], "example/infrapilot")
        self.assertEqual(result["image_repository"], "ghcr.io/example/infrapilot-status-preview")
        self.assertEqual(result["workflow_sha"], revision)
        self.assertEqual(result["image_pull_secret"], "registry-pull")
        self.assertTrue(all(len(call.args) == 1 for call in github.call_args_list))
        loopback.assert_called_once_with("kind-preview")
        self.assertIn("jsonpath={.type}", kubectl.call_args.args)

    def test_unsupported_repository_and_non_kind_context_stop_before_host_calls(self):
        with (
            patch.object(github_flow, "approved_workflow", return_value=("example/infrapilot", "a" * 40)),
            patch.object(github_flow, "api") as github,
            patch.object(github_flow, "validate_local_api") as cluster,
        ):
            with self.assertRaisesRegex(ValueError, "catalog"):
                github_flow.check_kind_connection(self.connection.model_copy(update={"repository": "example/unknown"}))
            with self.assertRaisesRegex(ValueError, "local kind"):
                github_flow.check_kind_connection(self.connection.model_copy(update={"context": "production"}))
        github.assert_not_called()
        cluster.assert_not_called()

    def test_endpoint_checks_origin_and_omits_command_failure_details(self):
        def request(origin):
            return Request({
                "type": "http", "scheme": "http", "path": "/onboarding/check-github-actions-kind",
                "headers": [(b"host", b"localhost:8003"), (b"origin", origin)],
                "client": ("127.0.0.1", 51234),
            })

        with patch.object(api, "check_kind_connection") as check:
            with self.assertRaises(HTTPException) as rejected:
                api.onboarding_check_github_actions_kind(self.connection, request(b"https://example.test"), Response())
            self.assertEqual(rejected.exception.status_code, 403)
            check.assert_not_called()
            response = Response()
            check.return_value = {
                **self.connection.model_dump(), "project_id": "catalog-status",
                "workflow_repository": "team/ci", "workflow_sha": "a" * 40, "namespace_uid": "kind-uid",
            }
            result = api.onboarding_check_github_actions_kind(self.connection, request(b"http://localhost:8003"), response)
            self.assertEqual(result["project_id"], "catalog-status")
            self.assertEqual(result["connection"].namespace_uid, "kind-uid")
            self.assertEqual(result["connection"].repository, self.connection.repository)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            check.side_effect = subprocess.CalledProcessError(1, ["kubectl"], stderr="private command output")
            with self.assertRaises(HTTPException) as failure:
                api.onboarding_check_github_actions_kind(self.connection, request(b"http://localhost:8003"), Response())
            self.assertEqual(failure.exception.status_code, 422)
            self.assertNotIn("private command output", failure.exception.detail)

    def test_rejects_unexpected_connection_fields_and_malformed_repository(self):
        for update in ({"password": "unused"}, {"repository": "https://example/infrapilot"}):
            with self.assertRaises(ValidationError):
                github_flow.KindConnection.model_validate(self.connection.model_dump() | update)
