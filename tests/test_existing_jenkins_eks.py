import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from infrapilot.automation import tick_preview
from infrapilot.cli import main
from infrapilot.jenkins_eks import configuration, verify_existing_cluster

ARN = "arn:aws:eks:us-east-2:123456789012:cluster/existing"
CONTEXT = "existing-eks"
NAMESPACE = "infrapilot-preview"
ENDPOINT = "https://existing.example.test"
JENKINS = ("https://jenkins.example.test", "https://jenkins.example.test/job/team/job/preview", "auth")
IMAGE = "docker.io/team/app"
ENV = {"INFRAPILOT_JENKINS_REPOSITORY": "team/app", "INFRAPILOT_JENKINS_JOB": "team/preview"}


class ExistingJenkinsEksTest(unittest.TestCase):
    def test_existing_cluster_is_matched_to_the_context_endpoint_and_arn(self):
        cluster = {"arn": ARN, "status": "ACTIVE", "endpoint": ENDPOINT}
        target = {"clusters": [{"cluster": {"server": ENDPOINT}}]}
        with patch("infrapilot.jenkins_eks.command", side_effect=map(json.dumps, ({"cluster": cluster}, target))) as run:
            verify_existing_cluster(ARN, CONTEXT)
        self.assertIn("us-east-2", run.call_args_list[0].args)
        self.assertIn("existing", run.call_args_list[0].args)
        self.assertIn(CONTEXT, run.call_args_list[1].args)
        for suspect in ({"server": "https://wrong.example.test"},
                        {"server": ENDPOINT, "insecure-skip-tls-verify": True}):
            with self.subTest(suspect=suspect), patch(
                "infrapilot.jenkins_eks.command",
                side_effect=map(json.dumps, ({"cluster": cluster}, {"clusters": [{"cluster": suspect}]})),
            ), self.assertRaisesRegex(ValueError, "verified EKS endpoint"):
                verify_existing_cluster(ARN, CONTEXT)
        cluster["arn"] = ARN.replace("123456789012", "222222222222")
        with patch("infrapilot.jenkins_eks.command", return_value=json.dumps({"cluster": cluster})), \
             self.assertRaisesRegex(ValueError, "requested active EKS cluster"):
            verify_existing_cluster(ARN, CONTEXT)

    def test_adopts_jenkins_and_eks_without_bootstrap_and_preserves_the_reviewed_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "project.json"
            manifest.write_text(json.dumps({
                "repository": "team/app",
                "jenkins": {"job": "team/preview", "image_repository": IMAGE, "pipeline_mode": "existing"},
                "release_policy": {"sonar": False, "snyk": False},
            }), encoding="utf-8")
            with patch.dict("os.environ", ENV, clear=True), \
                 patch("infrapilot.jenkins_eks.jenkins_settings", return_value=JENKINS) as settings, \
                 patch("infrapilot.jenkins_eks.verify_existing_cluster") as cluster, \
                 patch("infrapilot.jenkins_eks.bootstrap_state") as bootstrap, \
                 patch("infrapilot.jenkins_eks.check_jenkins_ready") as job, \
                 patch("infrapilot.jenkins_eks.check_target", return_value={"authorization": "allowed"}), \
                 patch("infrapilot.jenkins_eks.namespace_uid", return_value="namespace-id"):
                result = configuration(None, CONTEXT, NAMESPACE, IMAGE, project_config=manifest, existing_cluster_arn=ARN)
            settings.assert_called_once_with("team/preview")
            cluster.assert_called_once_with(ARN, CONTEXT)
            job.assert_called_once_with(JENKINS)
            bootstrap.assert_not_called()
            self.assertEqual(result["preview_job_name"], "team/preview")
            self.assertEqual(result["eks_cluster_arn"], ARN)
            self.assertEqual(result["namespace_uid"], "namespace-id")
            self.assertFalse(result["release_policy"]["sonar"])

    def test_cli_check_only_does_not_start_the_worker(self):
        args = [
            "infrapilot", "worker-jenkins-eks", "--context", CONTEXT, "--namespace", NAMESPACE,
            "--image-repository", IMAGE, "--existing-cluster-arn", ARN, "--check-only",
        ]
        with patch("sys.argv", args), patch("builtins.print"), \
             patch("infrapilot.jenkins_eks.configuration") as configure, \
             patch("infrapilot.automation.tick_preview") as tick:
            main()
        configure.assert_called_once_with(None, CONTEXT, NAMESPACE, IMAGE,
                                          project_config=None, existing_cluster_arn=ARN)
        tick.assert_not_called()

    def test_durable_worker_target_excludes_runtime_token_file(self):
        token_file = Path("/private/jenkins-api-token")
        run = {"id": "run-id", "automation": None}
        connection = MagicMock()
        connection.__enter__.return_value.execute.side_effect = [
            MagicMock(**{"fetchone.return_value": {"acquired": True}}),
            MagicMock(**{"fetchone.return_value": run}),
        ]
        with patch("infrapilot.automation.connect", return_value=connection), \
             patch("infrapilot.automation.namespace_uid", return_value="namespace-id"), \
             patch("infrapilot.automation.cleanup_one"), patch("infrapilot.automation.run_once"), \
             patch("infrapilot.automation.save_stage") as save, \
             patch("infrapilot.automation.advance_preview", return_value={"stage": "queued"}) as advance:
            tick_preview(CONTEXT, NAMESPACE, IMAGE, eks={"namespace_uid": "namespace-id", "jenkins_token_file": token_file})
        self.assertEqual(advance.call_args.args[1]["jenkins_token_file"], token_file)
        for call in save.call_args_list:
            self.assertNotIn("jenkins_token_file", call.args[2])
