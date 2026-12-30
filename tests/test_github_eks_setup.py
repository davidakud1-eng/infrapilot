import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from infrapilot import github_eks_setup as setup
from infrapilot.github_flow import EksConnection

REPO = "team/app"
WORKFLOW = {
    "repository": REPO, "project_id": "app", "workflow_repository": "team/infra",
    "workflow_sha": "a" * 40, "workflow_path": ".github/workflows/github-app-build.yml",
}
ARN = "arn:aws:eks:us-east-2:123456789012:cluster/preview-app"


class GitHubEKSSetupTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.settings = setup.ActionsEKSSetup(
            repository=REPO, namespace="preview-test", image_pull_secret="registry",
            cluster={"cluster_name": "preview-app", "aws_account": "123456789012",
                     "region": "us-east-2", "api_cidrs": ["192.0.2.10/32"]},
        )
        self.review = self.enterContext(patch.object(setup, "review_workflow", return_value=WORKFLOW))
        self.settings_file = self.directory / "project.json"
        with ZipFile(io.BytesIO(setup.setup_bundle(self.settings))) as archive:
            self.assertEqual(set(archive.namelist()), {"project.json", "README.md"})
            self.settings_file.write_bytes(archive.read("project.json"))
        self.run_dir = self.directory / "run"

    @unittest.skipUnless(os.name == "posix", "Bootstrap uses a POSIX file lock.")
    def test_reviewed_plan_retries_post_apply_work_without_reapplying(self):
        commands = []

        def terraform(directory, state, operation, *args, **kwargs):
            commands.append(operation)
            self.assertTrue(kwargs["separate_eks"])
            if operation == "plan":
                (directory / "eks.tfplan").write_bytes(b"saved plan")
            if operation == "output":
                return json.dumps({"arn": ARN, "cluster_name": "preview-app",
                                   "aws_region": "us-east-2", "vpc_id": "vpc-123"})

        with (patch.object(setup, "terraform", side_effect=terraform),
              patch.object(setup.shutil, "which", return_value="/usr/bin/kubectl"),
              patch.object(setup, "configure_managed_addons") as addons,
              patch.object(setup, "write_connection", side_effect=[
                  ValueError("namespace unavailable"), (self.run_dir / "kubeconfig", self.run_dir / "github-actions-eks.json"),
              ])):
            plan = setup.plan_cluster(self.settings_file, self.run_dir)
            self.assertEqual(plan["stage"], "planned")
            self.assertTrue((self.run_dir / "separate-eks" / "main.tf").exists())
            with self.assertRaisesRegex(ValueError, "approved SHA-256"):
                setup.apply_cluster(self.run_dir, "b" * 64)
            self.assertNotIn("apply", commands)
            with self.assertRaisesRegex(ValueError, "namespace unavailable"):
                setup.apply_cluster(self.run_dir, plan["plan_sha256"])
            result = setup.apply_cluster(self.run_dir, plan["plan_sha256"])
        self.assertEqual(commands, ["init", "plan", "apply", "output", "output"])
        self.assertEqual(result["stage"], "ready")
        self.assertEqual(result["cluster_arn"], ARN)
        addons.assert_called_once()

    def test_workflow_drift_prevents_planning(self):
        self.review.return_value = {**WORKFLOW, "workflow_sha": "b" * 40}
        with self.assertRaisesRegex(ValueError, "approved GitHub Actions workflow"):
            setup.plan_cluster(self.settings_file, self.run_dir)
        self.assertFalse(self.run_dir.exists())

    def test_worker_config_binds_the_new_cluster_namespace_and_workflow(self):
        reviewed = setup.ReviewedActionsEKS.model_validate_json(self.settings_file.read_bytes())
        cluster = setup.AppliedEKS(arn=ARN, cluster_name="preview-app", aws_region="us-east-2", vpc_id="vpc-123")
        with (patch.object(setup, "verify_existing_cluster") as verify,
              patch.object(setup, "command", side_effect=["", "", "new-namespace-uid"]) as command):
            kubeconfig, config = setup.write_connection(self.directory, reviewed, cluster)
        worker = EksConnection.model_validate_json(config.read_bytes())
        self.assertEqual(worker.namespace_uid, "new-namespace-uid")
        self.assertEqual(worker.cluster_arn, ARN)
        self.assertEqual(worker.workflow_sha, WORKFLOW["workflow_sha"])
        self.assertEqual(worker.image_pull_secret, "registry")
        verify.assert_called_once_with(ARN, ARN, kubeconfig=str(kubeconfig))
        self.assertIn("--kubeconfig", command.call_args_list[1].args)
        self.assertEqual(json.loads((self.directory / "preview-namespace.json").read_text())["metadata"]["name"],
                         "preview-test")
