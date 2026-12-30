import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from infrapilot.automation import advance_preview
from infrapilot.eks import deploy_eks
from infrapilot.jenkins_eks import configuration

CONTEXT = "arn:aws:eks:us-east-2:123456789012:cluster/dp-eks-demo"
NAMESPACE = "infrapilot-preview"
JOB = "https://jenkins.example.test/job/preview"
REPOSITORY = "example/app"
IMAGE_REPOSITORY = "123456789012.dkr.ecr.us-east-2.amazonaws.com/preview"
IMAGE = f"{IMAGE_REPOSITORY}@sha256:{'b' * 64}"
FIXTURE = Path(__file__).resolve().parents[1] / "examples/bootstrap/terraform-output.json"


class JenkinsEksTest(unittest.TestCase):
    def test_configuration_requires_completed_bootstrap_and_its_cluster_and_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "terraform-output.json").write_bytes(FIXTURE.read_bytes())
            state = {"stage": "ansible_configured", "enable_eks": True, "jenkins_job": JOB}
            checkpoint = directory / "bootstrap.json"
            checkpoint.write_text(json.dumps(state), encoding="utf-8")
            with patch("infrapilot.jenkins_eks.check_target", return_value={"authorization": "allowed"}) as preflight, \
                 patch("infrapilot.jenkins_eks.jenkins_settings") as settings, \
                 patch("infrapilot.jenkins_eks.check_jenkins_ready"), \
                 patch("infrapilot.jenkins_eks.namespace_uid", return_value="namespace-uid"), \
                 patch.dict("os.environ", {"INFRAPILOT_JENKINS_REPOSITORY": REPOSITORY}):
                with self.assertRaisesRegex(ValueError, "completed"):
                    configuration(directory, CONTEXT, NAMESPACE, IMAGE_REPOSITORY)
                state["stage"] = "ready"
                checkpoint.write_text(json.dumps(state), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "EKS ARN"):
                    configuration(directory, "kind-local", NAMESPACE, IMAGE_REPOSITORY)
                settings.return_value = ("https://jenkins.example.test", JOB + "-wrong", "auth")
                with self.assertRaisesRegex(ValueError, "recorded by bootstrap"):
                    configuration(directory, CONTEXT, NAMESPACE, IMAGE_REPOSITORY)
                preflight.assert_not_called()
                settings.return_value = ("https://jenkins.example.test", JOB, "auth")
                result = configuration(directory, CONTEXT, NAMESPACE, IMAGE_REPOSITORY)
                self.assertEqual(result["namespace_uid"], "namespace-uid")
                preflight.assert_called_once_with(CONTEXT, NAMESPACE)

    def test_dedicated_job_uses_the_manifest_instead_of_the_legacy_job_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            name = "infrapilot-app-preview"
            url = f"https://jenkins.example.test/job/{name}"
            preview = {"name": name, "repository": REPOSITORY, "script_path": "Jenkinsfile"}
            (directory / "terraform-output.json").write_bytes(FIXTURE.read_bytes())
            state = {"stage": "ready", "enable_eks": True, "jenkins_job": url, "preview_job": preview}
            (directory / "bootstrap.json").write_text(json.dumps(state), encoding="utf-8")
            config = directory / "project.json"
            manifest = {
                "repository": REPOSITORY, "preview_job": preview,
                "jenkins": {"job": name, "pipeline_path": "Jenkinsfile",
                            "image_repository": IMAGE_REPOSITORY, "pipeline_mode": "existing"},
            }
            config.write_text(json.dumps(manifest), encoding="utf-8")
            with patch("infrapilot.jenkins_eks.check_target", return_value={"authorization": "allowed"}), \
                 patch("infrapilot.jenkins_eks.jenkins_settings", return_value=("https://jenkins.example.test", url, "auth")) as settings, \
                 patch("infrapilot.jenkins_eks.check_jenkins_ready"), \
                 patch("infrapilot.jenkins_eks.namespace_uid", return_value="namespace-uid"), \
                 patch.dict("os.environ", {"INFRAPILOT_JENKINS_REPOSITORY": REPOSITORY, "INFRAPILOT_JENKINS_JOB": "old-job"}):
                result = configuration(directory, CONTEXT, NAMESPACE, IMAGE_REPOSITORY, project_config=config)
            settings.assert_called_once_with(name)
            self.assertEqual(result["preview_job_name"], name)
            self.assertNotIn("release_policy", result)

    def test_generated_token_file_is_used_for_readiness_and_kept_for_the_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            token = directory / "jenkins-api-token"
            (directory / "terraform-output.json").write_bytes(FIXTURE.read_bytes())
            (directory / "bootstrap.json").write_text(json.dumps({
                "stage": "ready", "enable_eks": True, "jenkins_job": JOB, "jenkins_token_file": str(token),
            }), encoding="utf-8")
            connection = ("https://jenkins.example.test", JOB, "bot-auth")
            with patch("infrapilot.jenkins_eks.check_target", return_value={"authorization": "allowed"}), \
                 patch("infrapilot.jenkins_eks.jenkins_settings", return_value=connection) as settings, \
                 patch("infrapilot.jenkins_eks.check_jenkins_ready") as readiness, \
                 patch("infrapilot.jenkins_eks.namespace_uid", return_value="namespace-uid"), \
                 patch.dict("os.environ", {"INFRAPILOT_JENKINS_REPOSITORY": REPOSITORY}, clear=True):
                result = configuration(directory, CONTEXT, NAMESPACE, IMAGE_REPOSITORY)
            settings.assert_called_once_with(None, token_file=token)
            readiness.assert_called_once_with(connection)
            self.assertEqual(result["jenkins_token_file"], token)

    def test_worker_waits_then_deploys_and_recovers_without_rebuilding(self):
        run = {"id": uuid4(), "request": {"repository": REPOSITORY, "profile": "jenkins-eks"},
               "deployment_status": None}
        config = {"context": CONTEXT, "namespace": NAMESPACE, "image_repository": IMAGE_REPOSITORY,
                  "jenkins_repository": REPOSITORY, "jenkins_job": JOB, "namespace_uid": "namespace-uid"}
        checkpoint = MagicMock()
        with patch("infrapilot.automation.advance_jenkins", side_effect=[
            {"stage": "queued"}, {"stage": "building"}, {"stage": "eligible"},
        ]) as advance, patch("infrapilot.automation.deploy_eks") as deploy, \
             patch("infrapilot.automation.recover_eks") as recover:
            for stage in ("queued", "building"):
                result = advance_preview(run, config, {}, checkpoint, github=False, kind_ci=False)
                self.assertEqual(result["stage"], stage)
                deploy.assert_not_called()
            result = advance_preview(run, config, {}, checkpoint, github=False, kind_ci=False)
            self.assertEqual(result["stage"], "ready")
            checkpoint.assert_called_once_with({"stage": "deploying"})
            deploy.assert_called_once_with(
                run["id"], CONTEXT, NAMESPACE, IMAGE_REPOSITORY, kind_ci=False,
                approved_jenkins_job=JOB, expected_namespace_uid="namespace-uid",
            )
            run["deployment_status"] = "deploying"
            advance_preview(run, config, {}, checkpoint, github=False, kind_ci=False)
            self.assertEqual(advance.call_count, 3)
            recover.assert_called_once_with(run["id"], CONTEXT, NAMESPACE, kind_ci=False)

    def test_helm_requires_full_evidence_from_the_assigned_build(self):
        run_id = uuid4()
        checks = {name: {"outcome": "pass"} for name in ("tests", "jacoco", "sonar", "snyk", "image_scan")}
        checks["image_scan"]["image"] = IMAGE
        report = {"schema_version": 1, "provider": "jenkins", "build_id": "23", "repository": REPOSITORY,
                  "commit": "a" * 40, "image": IMAGE, "checks": checks}
        row = {"profile": "jenkins-eks", "job_url": JOB, "queue_state": "assigned", "build_number": 22,
               "evidence": {"report": report, "provenance": {"source": "jenkins-api", "build_url": JOB + "/23/"}}}
        with patch("infrapilot.eks.connect") as connect, patch("infrapilot.eks.lock_run"), \
             patch("infrapilot.eks.namespace_uid", return_value="namespace-uid"), \
             patch("infrapilot.eks.command") as command, patch("infrapilot.eks.record_result"), \
             patch("infrapilot.eks.VERIFICATION", ()):
            query = connect.return_value.__enter__.return_value.execute
            query.return_value.fetchone.return_value = row

            def deploy():
                return deploy_eks(
                    run_id, CONTEXT, NAMESPACE, IMAGE_REPOSITORY,
                    approved_jenkins_job=JOB, expected_namespace_uid="namespace-uid",
                )

            with self.assertRaisesRegex(ValueError, "assigned to this run"):
                deploy()
            row["build_number"] = 23
            report["policy"] = "local-jenkins"
            with self.assertRaisesRegex(ValueError, "policy"):
                deploy()
            del report["policy"]
            report["checks"]["snyk"]["outcome"] = "fail"
            with self.assertRaisesRegex(ValueError, "passing build evidence"):
                deploy()
            report["checks"]["snyk"]["outcome"] = "pass"
            command.assert_not_called()
            target = deploy()
            args = command.call_args.args
            self.assertEqual(args[:2], ("helm", "install"))
            self.assertIn(f"image={IMAGE}", args)
            self.assertIn(CONTEXT, args)
            self.assertEqual(target["image"], IMAGE)
