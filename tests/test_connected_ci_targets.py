import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from infrapilot import automation, eks, github_flow, jenkins_eks
from infrapilot.cli import main
from infrapilot.jenkins_submit import resolved_job

ARN = "arn:aws:eks:us-east-2:123456789012:cluster/team"
NAMESPACE = "team-preview"
UID = "verified-namespace"
WORKFLOW_REPO = "example/infrapilot"
SHA = "a" * 40
JENKINS_URL = "https://jenkins.example.test"
JOB_PATH = "team/app"
JOB_URL = f"{JENKINS_URL}/job/team/job/app"
APP_REPO = "example/app"
IMAGE_REPO = "ghcr.io/example/infrapilot-status-preview"
JENKINS_SETTINGS = {
    "repository": APP_REPO, "context": "kind-infrapilot", "namespace": NAMESPACE,
    "jenkins_job": JOB_PATH, "image_repository": IMAGE_REPO,
}
GITHUB_SETTINGS = {
    "repository": WORKFLOW_REPO, "cluster_arn": ARN, "context": "team-eks", "namespace": NAMESPACE,
    "image_pull_secret": "registry",
}


class ConnectedTargetTest(unittest.TestCase):
    def test_jenkins_kind_uses_local_context_and_rechecks_namespace_identity(self):
        platform = jenkins_eks.ExistingJenkinsConnection.model_validate(JENKINS_SETTINGS)
        settings = (JENKINS_URL, JOB_URL, "auth")
        with (
            patch.object(jenkins_eks, "validate_local_api") as local_api,
            patch.object(jenkins_eks, "check_target", return_value={"authorization": "allowed"}),
            patch.object(jenkins_eks, "namespace_uid", return_value=UID) as namespace_uid,
            patch.object(jenkins_eks, "jenkins_settings", return_value=settings),
            patch.object(jenkins_eks, "check_jenkins_ready") as ready,
            patch.object(jenkins_eks, "verify_existing_cluster") as verify_eks,
        ):
            verified = jenkins_eks.review_existing_platform(platform)["connection"]
            self.assertIsNotNone(verified)
            self.assertEqual(verified.namespace_uid, UID)
            local_api.assert_called_once_with("kind-infrapilot")
            ready.assert_called_once_with(settings)
            verify_eks.assert_not_called()
            configured = jenkins_eks.configure_jenkins_kind(verified)
            self.assertEqual(configured["preview_job_name"], JOB_PATH)
            namespace_uid.return_value = "different-namespace"
            with self.assertRaisesRegex(ValueError, "namespace identity changed"):
                jenkins_eks.configure_jenkins_kind(verified)

    def test_github_actions_eks_approves_catalog_and_cloud_target_and_pins_download(self):
        platform = github_flow.EksConnection.model_validate(GITHUB_SETTINGS)
        with (
            patch.object(github_flow, "approved_workflow", return_value=(WORKFLOW_REPO, SHA)),
            patch.object(github_flow, "api", side_effect=[
                {"commit": {"sha": SHA}}, {"path": github_flow.WORKFLOW, "state": "active"},
            ] * 2) as github_api,
            patch.object(jenkins_eks, "verify_existing_cluster") as verify_eks,
            patch.object(jenkins_eks, "check_target", return_value={"authorization": "allowed"}),
            patch.object(jenkins_eks, "namespace_uid", return_value=UID),
            patch.object(github_flow, "validate_pull_secret") as pull_secret,
        ):
            result = github_flow.review_eks_connection(platform)
            verified = result["connection"]
            self.assertEqual(result["workflow"]["image_repository"], IMAGE_REPO)
            self.assertEqual(result["checks"]["workflow"]["status"], "passed")
            self.assertEqual(verified.project_id, "catalog-status")
            self.assertEqual(verified.workflow_sha, SHA)
            self.assertEqual(verified.namespace_uid, UID)
            self.assertTrue(all(len(call.args) == 1 for call in github_api.call_args_list))
            verify_eks.assert_called_once_with(ARN, "team-eks")
            pull_secret.assert_called_once_with(platform)
            github_config, eks_config = github_flow.configure_github_eks(verified)
            self.assertEqual(github_config["project_id"], "catalog-status")
            self.assertEqual(eks_config, {"namespace_uid": UID, "eks_cluster_arn": ARN})

    def test_connected_worker_cli_uses_download_and_scopes_profiles(self):
        cases = [
            ("jenkins-kind-connected", {**JENKINS_SETTINGS, "jenkins_url": JENKINS_URL, "namespace_uid": UID},
             "infrapilot.jenkins_eks.configure_jenkins_kind", {"jenkins_job": JOB_URL}, "jenkins"),
            ("github-actions-eks", {**GITHUB_SETTINGS, "namespace_uid": UID, "workflow_repository": WORKFLOW_REPO,
                                  "workflow_sha": SHA, "project_id": "catalog-status"},
             "infrapilot.github_flow.configure_github_eks",
             ({"image_repository": IMAGE_REPO}, {"namespace_uid": UID}), "github"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "connection.json"
            for profile, download, target, result, option in cases:
                with self.subTest(profile=profile):
                    path.write_text(json.dumps(download), encoding="utf-8")
                    args = ["infrapilot", f"worker-{profile}", "--connection-config", str(path), "--once"]
                    with patch("sys.argv", args), patch(target, return_value=result),                          patch("infrapilot.automation.tick_preview") as tick:
                        main()
                    self.assertEqual(tick.call_args.args, (download["context"], NAMESPACE, IMAGE_REPO))
                    self.assertTrue(tick.call_args.kwargs[option])

    def test_connected_kind_advances_only_the_planned_jenkins_job(self):
        run = {
            "id": uuid4(), "request": {"repository": APP_REPO, "profile": "jenkins-kind-connected"},
            "plan": {"preview_job_name": JOB_PATH}, "deployment_status": None,
        }
        config = {**JENKINS_SETTINGS, "jenkins_url": JENKINS_URL, "jenkins_repository": APP_REPO,
                  "jenkins_job": JOB_URL, "preview_job_name": JOB_PATH, "namespace_uid": UID}
        with patch("infrapilot.automation.advance_jenkins", return_value={"stage": "eligible"}) as advance,              patch("infrapilot.automation.deploy_eks") as deploy:
            self.assertEqual(automation.advance_preview(run, config, {}, MagicMock(), github=False), {"stage": "ready"})
            advance.assert_called_once_with(run["id"], catalog_job=False, repository=APP_REPO)
            deploy.assert_called_once_with(run["id"], "kind-infrapilot", NAMESPACE, IMAGE_REPO, kind_ci=True,
                                           approved_jenkins_job=JOB_URL, expected_namespace_uid=UID)
        self.assertEqual(resolved_job(run, None), JOB_PATH)

    def test_github_eks_deployment_checks_dispatched_run_and_keeps_chart_settings(self):
        image = f"{IMAGE_REPO}@sha256:{'b' * 64}"
        report = {"schema_version": 1, "provider": "github-actions", "policy": "local-github-actions",
                  "build_id": "41:1", "repository": WORKFLOW_REPO, "commit": SHA, "image": image,
                  "checks": {"tests": {"outcome": "pass"}, "jacoco": {"outcome": "pass"},
                             "image_scan": {"outcome": "pass", "image": image}}}
        provenance = {"source": "github-actions-api", "workflow_sha": SHA,
                      "build_url": f"https://github.com/{WORKFLOW_REPO}/actions/runs/41/attempts/1"}
        target = {"repository": WORKFLOW_REPO, "workflow_sha": SHA, "namespace_uid": UID,
                  "context": "team-eks", "namespace": NAMESPACE, "image_repository": IMAGE_REPO}
        row = {"profile": "github-actions-eks", "automation": {"target": target, "github_run_id": 42},
               "evidence": {"report": report, "provenance": provenance}}
        with (
            patch.object(eks, "connect") as connect,
            patch.object(eks, "lock_run"),
            patch.object(eks, "namespace_uid", return_value=UID),
            patch.object(eks, "command", return_value="kubernetes.io/dockerconfigjson") as command,
            patch.object(eks, "record_result"),
            patch.object(eks, "VERIFICATION", ()),
            patch.object(eks, "validate_local_api") as local_api,
        ):
            connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = row
            run_id = uuid4()

            def deploy():
                return eks.deploy_eks(run_id, "team-eks", NAMESPACE, IMAGE_REPO, provider="github-actions",
                                      expected_namespace_uid=UID, image_pull_secret="registry", port=8090,
                                      health_path="/healthz")

            with self.assertRaisesRegex(ValueError, "assigned to this run"):
                deploy()
            command.assert_not_called()
            row["automation"]["github_run_id"] = 41
            result = deploy()
            self.assertEqual(result["profile"], "eks-java")
            self.assertEqual(result["image"], image)
            self.assertEqual(result["namespace_uid"], UID)
            self.assertIn("containerPort=8090", command.call_args.args)
            self.assertIn("imagePullSecret=registry", command.call_args.args)
            local_api.assert_not_called()

    def test_workers_filter_project_queue_or_repository_and_keep_expiry_cleanup(self):
        configurations = [
            ({"jenkins": {"jenkins_repository": APP_REPO, "preview_job_name": JOB_PATH, "namespace_uid": UID}},
             "jenkins-kind-connected", {"repository": APP_REPO, "preview_job_name": JOB_PATH}),
            ({"github": {"repository": WORKFLOW_REPO, "project_id": "catalog-status"},
              "eks": {"namespace_uid": UID}},
             "github-actions-eks", {"project_id": "catalog-status"}),
        ]
        for config, profile, filter_values in configurations:
            with self.subTest(profile=profile), patch.object(automation, "validate_local_api"),                  patch.object(automation, "namespace_uid", return_value=UID),                  patch.object(automation, "connect") as db, patch.object(automation, "run_once") as plan,                  patch.object(automation, "cleanup_one") as cleanup:
                execute = db.return_value.__enter__.return_value.execute
                execute.return_value.fetchone.side_effect = [{"acquired": True}, None]
                automation.tick_preview("context", NAMESPACE, IMAGE_REPO, **config)
                plan.assert_called_once_with(profile=profile, **filter_values)
                cleanup.assert_called_once_with("context", NAMESPACE)
                params = execute.call_args.args[1]
                self.assertEqual(params[0], profile)
                self.assertIn(APP_REPO if "jenkins" in config else "catalog-status", params)
