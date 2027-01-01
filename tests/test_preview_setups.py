import json
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from infrapilot import api, automation, cli, preview_setups


class PreviewSetupTest(unittest.TestCase):
    def setUp(self):
        self.setup_id = uuid4()
        self.commit = "a" * 40
        self.config = {
            "context": "staging", "namespace": "preview", "namespace_uid": "namespace-a",
            "image_repository": "docker.io/team/app", "jenkins_repository": "team/app",
            "jenkins_job": "https://ci.example.com/job/staging", "jenkins_token_file": "/private/token",
        }
        self.setup = {"id": self.setup_id, **preview_setups.registration("App Staging", "jenkins-eks", self.config, 6)}

    def test_binding_excludes_credentials_and_rejects_a_different_cluster(self):
        self.assertNotIn("jenkins_token_file", self.setup["target"])
        public = preview_setups.public_setup(self.setup)
        self.assertNotIn("target", public)
        self.assertEqual(public["context"], "staging")
        preview_setups.verify_worker(self.setup, "jenkins-eks", {**self.config, "jenkins_token_file": "/another/token"})
        with self.assertRaisesRegex(ValueError, "differs"):
            preview_setups.verify_worker(self.setup, "jenkins-eks", {**self.config, "namespace_uid": "namespace-b"})

    def test_registered_submit_uses_destination_and_default_lifetime(self):
        with (TestClient(api.app, base_url="http://127.0.0.1", client=("127.0.0.1", 5000)) as client,
              patch.object(preview_setups, "find", return_value=self.setup) as lookup,
              patch.object(api, "connect") as connect):
            execute = connect.return_value.__enter__.return_value.execute
            execute.return_value.fetchone.return_value = {"id": uuid4(), "setup_id": self.setup_id}
            response = client.post("/runs", headers={"Idempotency-Key": "test"},
                                   json={"setup_id": str(self.setup_id), "commit": self.commit})
            self.assertEqual(response.status_code, 202, response.text)
            lookup.assert_called_once_with(self.setup_id)
            execute.assert_called_once()
            args = execute.call_args.args[1]
            self.assertEqual(args[2].obj, {"repository": "team/app", "profile": "jenkins-eks",
                                          "commit": self.commit, "expires_in_hours": 6})
            self.assertEqual(args[3], self.setup_id)
            rejected = client.post("/runs", headers={"Idempotency-Key": "override"},
                                   json={"setup_id": str(self.setup_id), "commit": self.commit, "profile": "local-preview"})
            self.assertEqual(rejected.status_code, 422)
            execute.assert_called_once()

    def test_bound_worker_passes_setup_id_into_both_queue_queries(self):
        with (patch.object(automation, "namespace_uid", return_value="namespace-a"),
              patch.object(automation, "connect") as connect,
              patch.object(automation, "cleanup_one"),
              patch.object(automation, "run_once") as plan):
            execute = connect.return_value.__enter__.return_value.execute
            execute.side_effect = [Mock(**{"fetchone.return_value": {"acquired": True}}), Mock(**{"fetchone.return_value": None})]
            automation.tick_preview("staging", "preview", "docker.io/team/app", setup=self.setup,
                                    eks={key: value for key, value in self.config.items()
                                         if key not in {"context", "namespace", "image_repository"}})
        plan.assert_called_once_with(profile="jenkins-eks", repository="team/app", setup_id=self.setup_id)
        params = execute.call_args.args[1]
        self.assertEqual(params[:3], ("jenkins-eks", self.setup_id, "team/app"))

    def test_cli_can_submit_by_setup_id_without_a_workflow_override(self):
        reply = Mock()
        reply.__enter__ = Mock(return_value=reply)
        reply.__exit__ = Mock(return_value=False)
        reply.read.return_value = b'{"status":"queued"}'
        with (patch.object(cli, "urlopen", return_value=reply) as post, patch("builtins.print"),
              patch("sys.argv", ["infrapilot", "submit", self.commit, "--setup-id", str(self.setup_id)])):
            cli.main()
        self.assertEqual(json.loads(post.call_args.args[0].data),
                         {"setup_id": str(self.setup_id), "commit": self.commit})
