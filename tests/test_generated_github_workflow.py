import base64
import io
import json
import os
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import yaml

from infrapilot import github_actions, github_eks_setup, github_flow
from infrapilot.generated_github_workflow import TEMPLATE, WORKFLOW_PATH, generated_project

REPO = "team/app"
SHA = "a" * 40
NEXT_SHA = "b" * 40
APP_SHA = "c" * 40


def workflow_file(content=None):
    return {
        "type": "file", "encoding": "base64",
        "content": base64.b64encode(TEMPLATE.read_bytes() if content is None else content).decode(),
    }


class GeneratedWorkflowTest(unittest.TestCase):
    def test_generated_bundle_includes_reviewable_workflow_without_requiring_a_catalog_entry(self):
        settings = github_eks_setup.ActionsEKSSetup(
            repository=REPO, workflow_mode="generated", namespace="preview",
            cluster={"cluster_name": "preview-app", "aws_account": "123456789012",
                     "region": "us-east-2", "api_cidrs": ["192.0.2.10/32"]},
        )
        with patch.object(github_eks_setup, "review_workflow") as review:
            archive = ZipFile(io.BytesIO(github_eks_setup.setup_bundle(settings)))
            self.enterContext(archive)
        review.assert_not_called()
        self.assertEqual(archive.read(WORKFLOW_PATH), TEMPLATE.read_bytes())
        self.assertNotIn("workflow_sha", json.loads(archive.read("project.json")))
        workflow = yaml.load(archive.read(WORKFLOW_PATH), Loader=yaml.BaseLoader)
        self.assertEqual(list(workflow["on"]["workflow_dispatch"]["inputs"]), ["app_commit"])
        self.assertNotIn("push", workflow["on"])

    @unittest.skipUnless(os.name == "posix", "Cluster planning uses a POSIX lock.")
    def test_cluster_plan_pins_the_generated_file_after_merge(self):
        settings = github_eks_setup.ActionsEKSSetup(
            repository=REPO, workflow_mode="generated", namespace="preview",
            cluster={"cluster_name": "preview-app", "aws_account": "123456789012",
                     "region": "us-east-2", "api_cidrs": ["192.0.2.10/32"]},
        )
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = root / "project.json"
        config.write_text(settings.model_dump_json())

        def terraform(directory, state, operation, *args, **kwargs):
            self.assertTrue(kwargs["separate_eks"])
            if operation == "plan":
                (directory / "eks.tfplan").write_bytes(b"approved-plan")

        with (patch.object(github_flow, "api", side_effect=[
            {"commit": {"sha": SHA}}, workflow_file(), {"path": WORKFLOW_PATH, "state": "active"},
        ]), patch.object(github_eks_setup, "terraform", side_effect=terraform)):
            result = github_eks_setup.plan_cluster(config, root / "run")

        self.assertEqual(result["github_eks_setup"]["workflow_mode"], "generated")
        self.assertEqual(result["github_eks_setup"]["workflow_sha"], SHA)
        self.assertEqual(result["github_eks_setup"]["project_id"], generated_project(REPO)[0])

    def test_worker_approval_validates_both_pinned_and_current_template(self):
        key, _ = generated_project(REPO)
        connection = github_flow.EksConnection(
            repository=REPO, workflow_mode="generated", namespace="preview",
            context="eks-preview", cluster_arn="arn:aws:eks:us-east-2:123456789012:cluster/preview-app",
            project_id=key, workflow_repository=REPO, workflow_sha=SHA, namespace_uid="fixture-uid",
        )

        def metadata(path):
            if path.endswith("/branches/main"):
                return {"commit": {"sha": NEXT_SHA}}
            if "/contents/" in path:
                return workflow_file()
            return {"path": WORKFLOW_PATH, "state": "active"}

        with patch.object(github_flow, "api", side_effect=metadata) as api:
            result = github_flow.review_workflow(connection)
        self.assertEqual(result["workflow_sha"], SHA)
        for pin in (SHA, NEXT_SHA):
            api.assert_any_call(f"repos/{REPO}/contents/{WORKFLOW_PATH}?ref={pin}")
        with patch.object(github_flow, "api", side_effect=[
            {"commit": {"sha": NEXT_SHA}}, workflow_file(b"name: modified"),
        ]):
            with self.assertRaisesRegex(ValueError, "differs"):
                github_flow.review_workflow(connection)

    def test_dispatch_receipt_binds_evidence_to_verified_dispatch_commit(self):
        key, project = generated_project(REPO)
        run = {"request": {"repository": REPO, "commit": APP_SHA, "project_id": key, "project": project}}
        config = {"repository": REPO, "workflow_sha": SHA, "workflow_mode": "generated"}
        checkpoint = Mock()
        with patch.object(github_flow, "api", side_effect=[
            {"commit": {"sha": NEXT_SHA}}, workflow_file(), {"status": "ahead"}, {"workflow_run_id": 7},
        ]) as api:
            queued = github_flow.advance(run, config, {"stage": "planning_complete"}, checkpoint, project)
        self.assertEqual(queued["github_workflow_sha"], NEXT_SHA)
        self.assertEqual(checkpoint.call_args.args[0]["github_workflow_sha"], NEXT_SHA)
        api.assert_called_with(
            "repos/team/app/actions/workflows/infrapilot-preview-build.yml/dispatches",
            {"ref": "main", "inputs": {"app_commit": APP_SHA}},
        )
        build = {"id": 7, "run_attempt": 1, "path": WORKFLOW_PATH, "event": "workflow_dispatch",
                 "head_branch": "main", "head_sha": SHA, "repository": {"full_name": REPO},
                 "head_repository": {"full_name": REPO}, "status": "completed", "conclusion": "success"}
        with patch.object(github_flow, "api", return_value=build):
            with self.assertRaisesRegex(ValueError, "does not match"):
                github_flow.advance(run, config, queued, checkpoint, project)

        build["head_sha"] = NEXT_SHA
        with (patch.object(github_flow, "api", return_value=build),
              patch.object(github_flow, "fetch_report", return_value=(Mock(), {})) as report,
              patch.object(github_flow, "record_evidence", return_value={"decision": {"eligible": True}})):
            self.assertEqual(github_flow.advance({**run, "id": "fixture"}, config, queued, checkpoint, project),
                             {"stage": "eligible"})
        self.assertEqual(report.call_args.kwargs["workflow_pin"], (REPO, NEXT_SHA, WORKFLOW_PATH))
