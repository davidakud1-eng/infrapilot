import os
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from infrapilot import api, github_flow, registry_inventory, saved_projects


class OperatorWorkflowTest(unittest.TestCase):
    def test_docker_inventory_marks_manifest_and_platform_digest(self):
        digest = "sha256:" + "a" * 64
        run = {"deployment": {"status": "ready", "target": {"image": f"docker.io/team/image@{digest}"}}}
        response = {
            "next": "https://untrusted.example/ignored",
            "results": [
                {"name": "exact", "digest": digest},
                {"name": "multi", "digest": "sha256:" + "b" * 64, "images": [{"digest": digest}]},
                {"name": "../wrong"},
            ],
        }
        with patch.object(registry_inventory, "request_json", return_value=response) as request:
            result = registry_inventory.docker_inventory(run, 2)
        self.assertEqual([item["match"] for item in result["items"]], ["manifest", "platform"])
        self.assertTrue(result["has_more"])
        self.assertEqual(request.call_args.args[0],
                         "https://hub.docker.com/v2/namespaces/team/repositories/image/tags?page=2&page_size=20")

    def test_artifactory_inventory_enforces_project_and_path(self):
        settings = {
            "INFRAPILOT_ARTIFACTORY_INVENTORY_PROJECT": "team/app",
            "INFRAPILOT_ARTIFACTORY_INVENTORY_URL": "https://artifacts.example/artifactory",
            "INFRAPILOT_ARTIFACTORY_INVENTORY_REPOSITORY": "maven-releases",
            "INFRAPILOT_ARTIFACTORY_INVENTORY_PATH": "com/example/app",
            "INFRAPILOT_ARTIFACTORY_INVENTORY_TOKEN": "read-token",
        }
        run = {"request": {"repository": "team/app"}}
        allowed = {"repo": "maven-releases", "path": "com/example/app/1.0.0", "name": "app.jar"}
        with (patch.dict(os.environ, settings), patch.object(
            registry_inventory, "request_json",
            return_value={"results": [allowed, {**allowed, "path": "com/example/application"}, {**allowed, "name": "../leak"}]},
        ) as query):
            items = registry_inventory.artifactory_inventory(run, 2)["items"]
            with self.assertRaisesRegex(ValueError, "inventory scope"):
                registry_inventory.artifactory_inventory({"request": {"repository": "team/other"}}, 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://artifacts.example/artifactory/maven-releases/com/example/app/1.0.0/app.jar")
        self.assertIn('.offset(20).limit(21)', query.call_args.args[2])
        with self.assertRaisesRegex(ValueError, "token is invalid") as error:
            registry_inventory.request_json("https://artifacts.example", "private\nsecret")
        self.assertNotIn("private", str(error.exception))

    def test_saved_projects_only_use_ready_evidence_and_preserve_generated_eks(self):
        run = {
            "request": {"repository": "team/app", "profile": "github-actions-eks", "project_id": "repo-generated",
                        "expires_in_hours": 5, "project": {"name": "App"}},
            "deployment": {"status": "ready", "cleanup_status": "cleaned"},
            "build_evidence": {"decision": {"eligible": True}},
            "automation": {"target": {"workflow_mode": "generated"}},
        }
        self.assertEqual(saved_projects.defaults_from_run(run), ("team/app", "github-actions-eks", True, "", "App", 5))
        with self.assertRaisesRegex(ValueError, "reached Ready"):
            saved_projects.defaults_from_run({**run, "deployment": {"status": "failed"}})

    def test_old_report_retry_reads_only_the_recorded_attempt(self):
        sha = "a" * 40
        config = {"repository": "team/ci", "workflow_sha": sha}
        project = {"repository": "team/app"}
        run = {"id": uuid4(), "request": {"repository": "team/app", "commit": "b" * 40}}
        saved = {"stage": "retrying_report", "github_run_id": 42, "github_attempt": 1,
                 "github_started_at": time.time() - 86400}
        build = {"id": 42, "run_attempt": 1, "path": github_flow.WORKFLOW, "event": "workflow_dispatch",
                 "head_branch": "main", "head_sha": sha, "status": "completed", "conclusion": "success",
                 "repository": {"full_name": "team/ci"}, "head_repository": {"full_name": "team/ci"}}
        with (patch.object(github_flow, "api", return_value=build) as metadata,
              patch.object(github_flow, "fetch_report", return_value=(Mock(), {})) as fetch,
              patch.object(github_flow, "record_evidence", return_value={"decision": {"eligible": True}})):
            result = github_flow.advance(run, config, saved, Mock(), project)
        self.assertEqual(result["stage"], "eligible")
        metadata.assert_called_once_with("repos/team/ci/actions/runs/42")
        self.assertEqual(fetch.call_args.kwargs["expected_attempt"], 1)
        with (patch.object(github_flow, "api", return_value=build), patch.object(
            github_flow, "fetch_report", side_effect=github_flow.ReportDownloadUnavailable("Temporary failure."),
        )):
            stopped = github_flow.advance(
                run, config, {**saved, "github_report_retries": len(github_flow.REPORT_RETRY_DELAYS)}, Mock(), project,
            )
        self.assertTrue(stopped["report_retry_exhausted"])

    def test_retry_action_rejects_cross_origin_and_conflicting_state(self):
        identifier = uuid4()
        path = f"/runs/{identifier}/retry-report"
        with (TestClient(api.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5000)) as client,
              patch.object(api.run_recovery, "retry_report", side_effect=[{"id": identifier}, None]) as retry):
            self.assertEqual(client.post(path, headers={"Origin": "https://other.example"}).status_code, 403)
            retry.assert_not_called()
            headers = {"Origin": "http://127.0.0.1"}
            self.assertEqual(client.post(path, headers=headers).status_code, 202)
            self.assertEqual(client.post(path, headers=headers).status_code, 409)
