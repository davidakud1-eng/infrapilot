import io
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient

from infrapilot import api, ci_inspection


class BuildInspectionTest(unittest.TestCase):
    def setUp(self):
        self.sha = "a" * 40
        self.repository = "example/preview"
        self.run = {
            "request": {"profile": "github-actions-kind"},
            "automation": {"github_run_id": 23, "github_attempt": 1,
                           "target": {"repository": self.repository, "workflow_sha": self.sha}},
        }
        self.build = {
            "id": 23, "run_attempt": 1, "path": ci_inspection.WORKFLOW, "event": "workflow_dispatch",
            "head_branch": "main", "head_sha": self.sha, "status": "completed",
            "repository": {"full_name": self.repository}, "head_repository": {"full_name": self.repository},
        }

    def test_jenkins_rejects_unconfigured_host_and_encoded_job_segments(self):
        run = {"jenkins_submission": {"build_number": 23, "queue_state": "assigned",
                                      "job_url": "https://other.example/job/app"}}
        with patch.object(ci_inspection, "jenkins_connection", return_value=("https://ci.example", "")):
            with self.assertRaisesRegex(ValueError, "controller recorded"):
                ci_inspection.jenkins_build(run)
            run["jenkins_submission"]["job_url"] = "https://ci.example/job/team%2Fapp"
            with patch.object(ci_inspection, "jenkins_settings", return_value=(
                "https://ci.example", "https://ci.example/job/team/job/app", "auth",
            )), self.assertRaisesRegex(ValueError, "does not match"):
                ci_inspection.jenkins_build(run)

    def test_artifact_listing_scopes_links_and_omits_ambiguous_attempts(self):
        artifact = {"id": 91, "name": "java-check-results", "expired": False,
                    "workflow_run": {"id": 23, "head_sha": self.sha}}
        listing = {"artifacts": [artifact, {**artifact, "name": "other"}, {**artifact, "expired": True}]}
        with patch.object(ci_inspection, "github_api", side_effect=[self.build, listing]):
            items = ci_inspection.ci_artifacts(self.run)
        self.assertEqual(items, [{
            "label": "Coverage and image scan archive", "checks": ("jacoco", "image_scan"),
            "url": "https://github.com/example/preview/actions/runs/23/artifacts/91",
        }])
        with patch.object(ci_inspection, "github_api",
                          side_effect=[{**self.build, "run_attempt": 2}, self.build, listing]):
            self.assertEqual(ci_inspection.ci_artifacts(self.run), [])

    def test_analysis_reads_pinned_github_attempt_and_returns_no_log_text(self):
        archive = io.BytesIO()
        with ZipFile(archive, "w") as output:
            output.writestr("build/1_Test.txt", "secret fixture\nTests run: 5, Failures: 2, Errors: 0\n")
            output.writestr("build/2_Sonar.txt", "Sonar quality gate failed. private detail\n")
        with (patch.object(ci_inspection, "github_api", side_effect=[{**self.build, "run_attempt": 2}, self.build]),
              patch.object(ci_inspection, "download_github_logs", return_value=archive.getvalue()) as download):
            result = ci_inspection.analyze_ci_log(self.run)
        download.assert_called_once_with("repos/example/preview/actions/runs/23/attempts/1")
        self.assertEqual(result["lines_scanned"], 3)
        self.assertEqual([(row["check"], row["log"], row["line"]) for row in result["findings"]],
                         [("Test failures", 1, 2), ("Sonar quality gate", 2, 1)])
        self.assertNotIn("private detail", str(result))
        self.assertNotIn("secret fixture", str(result))

    def test_read_rejects_console_archive_over_uncompressed_budget(self):
        archive = io.BytesIO()
        with ZipFile(archive, "w") as output:
            output.writestr("console.txt", b"12345")
        with (patch.object(ci_inspection, "MAX_LOG", 4), patch.object(ci_inspection, "github_api", return_value=self.build),
              patch.object(ci_inspection, "download_github_logs", return_value=archive.getvalue()),
              self.assertRaisesRegex(ValueError, "analysis limit")):
            ci_inspection.analyze_ci_log(self.run)

    def test_browser_requires_local_origin_and_gets_only_analysis(self):
        path = f"/runs/{uuid4()}/inspect-ci?action=log"
        with (TestClient(api.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5000)) as client,
              patch.object(api, "get_run", return_value=self.run) as get_run,
              patch.object(ci_inspection, "analyze_ci_log", return_value={"lines_scanned": 1, "findings": []})):
            rejected = client.post(path, headers={"Origin": "https://other.example"})
            self.assertEqual(rejected.status_code, 403)
            get_run.assert_not_called()
            result = client.post(path, headers={"Origin": "http://127.0.0.1"})
        self.assertEqual(result.status_code, 200)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertEqual(result.json(), {"lines_scanned": 1, "findings": []})
