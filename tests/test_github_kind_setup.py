import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from infrapilot import automation, github_flow, github_kind_setup as setup, local_kind_setup

from infrapilot.generated_github_workflow import TEMPLATE, WORKFLOW_PATH, generated_project

WORKFLOW = {
    "repository": "team/app", "project_id": "app", "workflow_repository": "team/infra",
    "workflow_sha": "a" * 40, "workflow_path": ".github/workflows/github-app-build.yml",
    "image_repository": "ghcr.io/team/infra-app",
}


class GitHubKindSetupTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.settings = setup.GitHubKindSetup(
            cluster_name="preview-app", namespace="preview", repository="team/app", image_pull_secret="registry",
        )
        self.review = self.enterContext(patch.object(setup, "review_workflow", return_value=WORKFLOW))
        self.manifest = self.directory / "project.json"
        with ZipFile(io.BytesIO(setup.setup_bundle(self.settings))) as archive:
            self.assertEqual(set(archive.namelist()), {"project.json", "README.md"})
            self.manifest.write_bytes(archive.read("project.json"))
        self.run = self.directory / "kind"

    @unittest.skipUnless(os.name == "posix", "kind worker provisioning uses a POSIX file lock.")
    def test_cluster_handoff_keeps_the_approved_workflow_and_namespace(self):
        self.run.mkdir()
        progress_file = self.run / local_kind_setup.PROGRESS_FILE
        progress_file.write_text("{}", encoding="utf-8")

        def command(*args, **kwargs):
            if args[:3] == ("kind", "create", "cluster"):
                (self.run / "kubeconfig").write_text("test kubeconfig")
            if "get" in args and "namespace" in args:
                return "fixture-uid"
            return ""

        with (patch.object(local_kind_setup.shutil, "which", return_value="/usr/bin/tool"),
              patch.object(local_kind_setup, "command", side_effect=command),
              patch.object(local_kind_setup, "validate_local_api")):
            result = setup.provision_kind(self.manifest, self.run)
        self.assertEqual(result["stage"], "ready")
        self.assertEqual(json.loads(progress_file.read_text(encoding="utf-8"))["status"], "complete")
        connection = github_flow.ReviewedKindConnection.model_validate_json(Path(result["connection_config"]).read_bytes())
        self.assertEqual(connection.context, "kind-preview-app")
        self.assertEqual(connection.namespace_uid, "fixture-uid")
        self.assertEqual(connection.image_pull_secret, "registry")
        self.assertEqual(connection.workflow_repository, WORKFLOW["workflow_repository"])
        self.assertEqual(connection.workflow_sha, WORKFLOW["workflow_sha"])
        self.assertEqual(connection.project_id, "app")
        self.assertEqual(self.review.call_args.args[0].workflow_sha, WORKFLOW["workflow_sha"])

        with (patch.object(github_flow, "validate_local_api"),
              patch.object(github_flow, "review_workflow", return_value=WORKFLOW),
              patch.object(github_flow, "verified_namespace", return_value="fixture-uid") as namespace,
              patch.object(github_flow, "validate_pull_secret") as secret):
            config = github_flow.configure_reviewed_github_kind(connection)
        self.assertEqual(config["project_id"], "app")
        self.assertEqual(config["namespace_uid"], "fixture-uid")
        namespace.assert_called_once_with("kind-preview-app", "preview", "fixture-uid")
        secret.assert_called_once_with(connection)

    def test_workflow_verification_failure_stops_before_creating_a_cluster(self):
        self.review.side_effect = ValueError("The approved workflow SHA differs from main.")
        with patch.object(local_kind_setup, "command") as command:
            with self.assertRaisesRegex(ValueError, "approved workflow SHA"):
                setup.provision_kind(self.manifest, self.run)
        command.assert_not_called()
        self.assertFalse(self.run.exists())

    @unittest.skipUnless(os.name == "posix", "kind worker provisioning uses a POSIX file lock.")
    def test_generated_bundle_pins_workflow_before_creating_kind_and_keeps_it_on_retry(self):
        generated = self.settings.model_copy(update={"workflow_mode": "generated"})
        project_id, _ = generated_project(generated.repository)
        self.review.reset_mock()
        with ZipFile(io.BytesIO(setup.setup_bundle(generated))) as archive:
            self.assertEqual(archive.read(WORKFLOW_PATH), TEMPLATE.read_bytes())
            self.manifest.write_bytes(archive.read("project.json"))
        self.review.assert_not_called()
        self.review.return_value = {
            **WORKFLOW, "project_id": project_id, "workflow_repository": generated.repository,
            "workflow_path": WORKFLOW_PATH,
        }
        block_namespace = True

        def command(*args, **kwargs):
            nonlocal block_namespace
            if args[:3] == ("kind", "get", "clusters"):
                return "preview-app" if (self.run / "kubeconfig").exists() else ""
            if args[:3] == ("kind", "create", "cluster"):
                (self.run / "kubeconfig").write_text("test kubeconfig")
            if "apply" in args and block_namespace:
                block_namespace = False
                raise ValueError("Namespace unavailable")
            if "get" in args and "namespace" in args:
                return "fixture-uid"
            return ""

        with (patch.object(local_kind_setup.shutil, "which", return_value="/usr/bin/tool"),
              patch.object(local_kind_setup, "command", side_effect=command) as runner,
              patch.object(local_kind_setup, "validate_local_api")):
            with self.assertRaisesRegex(ValueError, "Namespace unavailable"):
                setup.provision_kind(self.manifest, self.run)
            self.review.return_value = {**self.review.return_value, "workflow_sha": "b" * 40}
            result = setup.provision_kind(self.manifest, self.run)

        self.assertEqual(sum(call.args[:3] == ("kind", "create", "cluster") for call in runner.call_args_list), 1)
        pinned = self.review.call_args.args[0]
        self.assertEqual(pinned.workflow_sha, WORKFLOW["workflow_sha"])
        connection = json.loads(Path(result["connection_config"]).read_bytes())
        self.assertEqual(connection["workflow_mode"], "generated")
        self.assertEqual(connection["project_id"], project_id)
        self.assertEqual(connection["workflow_sha"], WORKFLOW["workflow_sha"])

        with (patch.object(github_flow, "validate_local_api"),
              patch.object(github_flow, "review_workflow", return_value=WORKFLOW),
              patch.object(github_flow, "verified_namespace", return_value="fixture-uid"),
              patch.object(github_flow, "validate_pull_secret")):
            config = github_flow.configure_reviewed_github_kind(
                github_flow.ReviewedKindConnection.model_validate(connection),
            )
        self.assertEqual(config["workflow_mode"], "generated")

    def test_workers_claim_only_kind_requests_for_their_workflow_mode(self):
        for mode in ("approved", "generated"):
            connection = MagicMock()
            connection.__enter__.return_value = connection
            connection.execute.return_value.fetchone.side_effect = [{"acquired": True}, None]
            config = {"repository": "team/app", "project_id": "test", "workflow_mode": mode}
            with (self.subTest(mode=mode),
                patch.object(automation, "connect", return_value=connection),
                patch.object(automation, "run_once") as plan,
                patch.object(automation, "cleanup_one"),
            ):
                automation.tick_preview("kind-preview", "preview", "ghcr.io/team/app", github=config)
            self.assertEqual(plan.call_args.kwargs.get("generated_workflow", False), mode == "generated")
            clause, params = connection.execute.call_args.args
            self.assertIn("generated_workflow", clause)
            self.assertEqual(params[-3:-1], ("true", "true") if mode == "generated" else ("false", "false"))
