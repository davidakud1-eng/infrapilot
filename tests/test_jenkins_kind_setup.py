import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from infrapilot import jenkins_kind_setup as setup, local_kind_setup as local_kind
from infrapilot.jenkins_eks import ExistingJenkinsConnection

BASE = "https://jenkins.example.test"


class JenkinsKindSetupTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.settings = setup.JenkinsKindSetup(
            cluster_name="preview-app", namespace="infrapilot-preview", repository="team/app",
            jenkins_job="team/preview", image_repository="ghcr.io/team/app",
        )
        self.ready = self.enterContext(patch.object(
            setup, "ready_existing_job", return_value=(BASE, BASE + "/job/team/job/preview", "fixture"),
        ))
        self.enterContext(patch.object(local_kind.shutil, "which", return_value="/usr/bin/tool"))
        self.manifest = self.root / "project.json"
        self.run = self.root / "run"
        with ZipFile(io.BytesIO(setup.setup_bundle(self.settings))) as archive:
            self.assertEqual(set(archive.namelist()), {"project.json", "README.md"})
            self.manifest.write_bytes(archive.read("project.json"))
            self.assertNotIn(b"fixture", self.manifest.read_bytes())

    @unittest.skipUnless(os.name == "posix", "kind worker provisioning uses a POSIX file lock.")
    def test_resumes_at_namespace_after_cluster_is_created(self):
        commands = []
        blocked = True

        def command(*args, **kwargs):
            nonlocal blocked
            commands.append(args)
            if args[:3] == ("kind", "get", "clusters"):
                return "preview-app\n" if (self.run / "kubeconfig").exists() else ""
            if args[:3] == ("kind", "create", "cluster"):
                (self.run / "kubeconfig").write_text("test kubeconfig")
                return ""
            if "apply" in args and blocked:
                blocked = False
                raise ValueError("Namespace API temporarily unavailable")
            if "get" in args:
                return "test-uid"
            return ""

        with (patch.object(local_kind, "command", side_effect=command),
              patch.object(local_kind, "validate_local_api") as local):
            with self.assertRaisesRegex(ValueError, "temporarily unavailable"):
                setup.provision_kind(self.manifest, self.run)
            result = setup.provision_kind(self.manifest, self.run)
        self.assertEqual(sum(args[:3] == ("kind", "create", "cluster") for args in commands), 1)
        self.assertEqual(result["stage"], "ready")
        worker = ExistingJenkinsConnection.model_validate_json(Path(result["connection_config"]).read_bytes())
        self.assertEqual(worker.namespace_uid, "test-uid")
        self.assertEqual(worker.jenkins_url, BASE)
        self.assertEqual(worker.context, "kind-preview-app")
        self.assertEqual(worker.jenkins_job, "team/preview")
        self.assertEqual((self.run / "kubeconfig").stat().st_mode & 0o777, 0o600)
        local.assert_called_with("kind-preview-app", kubeconfig=str(self.run / "kubeconfig"))
        self.assertEqual(json.loads((self.run / "preview-namespace.json").read_bytes())["metadata"]["name"],
                         "infrapilot-preview")

    @unittest.skipUnless(os.name == "posix", "kind worker provisioning uses a POSIX file lock.")
    def test_refuses_to_adopt_an_existing_cluster_and_checks_job_before_creating(self):
        with patch.object(local_kind, "command", return_value="preview-app\n") as command:
            with self.assertRaisesRegex(ValueError, "already in use"):
                setup.provision_kind(self.manifest, self.run)
        command.assert_called_once_with("kind", "get", "clusters", timeout=20)
        self.ready.side_effect = ValueError("Job unavailable")
        with patch.object(local_kind, "command") as command:
            with self.assertRaisesRegex(ValueError, "Job unavailable"):
                setup.provision_kind(self.manifest, self.run)
        command.assert_not_called()
