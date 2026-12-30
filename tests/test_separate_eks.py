import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from pydantic import ValidationError

from infrapilot import bootstrap_flow, separate_eks
from infrapilot.onboarding import ExistingSource, OnboardingRequest, bundle

COMMIT = "a" * 40
PLATFORM = {"repository": "example/infra", "commit": COMMIT, "directory": "."}
CONFIG = {
    "cluster_name": "team-preview", "aws_account": "123456789012", "region": "us-east-2",
    "api_cidrs": ["203.0.113.10/32"], "node_instance_type": "t3.medium",
}
ARN = "arn:aws:eks:us-east-2:123456789012:cluster/team-preview"
BOOTSTRAP = {
    "schema_version": 1, "aws_region": "us-east-1", "eks": {"cluster_name": "original"},
    "hosts": {
        name: {"public_ip": f"198.51.100.{index}", "private_ip": f"10.20.0.{index}"}
        for index, name in enumerate(("jenkins_controller", "build_agent", "platform_ops"), start=10)
    },
}


def resource(kind, actions, *, before=None):
    return {"type": kind, "mode": "managed", "change": {"actions": actions, "before": before}}


class SeparateEksTest(unittest.TestCase):
    def test_bundle_pins_existing_terraform_and_records_separate_choice(self):
        request = OnboardingRequest(
            name="team", repository="example/app", environment="preview",
            existing_terraform=PLATFORM, existing_ansible={"repository": "example/ansible", "commit": COMMIT, "directory": ".", "jenkins_job": "team-preview"},
            dockerhub_repository="example/app", existing_pipeline_path="Jenkinsfile", separate_eks=CONFIG,
        )
        with ZipFile(io.BytesIO(bundle(request))) as archive:
            project = json.loads(archive.read("project.json"))
            self.assertFalse(any(path.startswith("terraform/") for path in archive.namelist()))
            instructions = archive.read("README.md").decode()
        self.assertEqual(project["platform_sources"]["terraform"], {"mode": "existing", **PLATFORM})
        self.assertEqual(project["separate_eks"]["cluster_name"], "team-preview")
        self.assertIn("--enable-eks --project-config ./project.json", instructions)
        self.assertIn("--approve-eks-sha256", instructions)

    def test_rejects_unrestricted_endpoint_and_wrong_runner_account(self):
        for change in ({"api_cidrs": ["0.0.0.0/0"]}, {"api_cidrs": ["203.0.113.10/24"]},
                       {"runner_role_arn": "arn:aws:iam::999999999999:role/mismatch"}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                separate_eks.SeparateEKS.model_validate({**CONFIG, **change})

    def test_base_plan_disables_safe_fresh_cluster_and_protects_existing_cluster(self):
        result = separate_eks.base_plan_mode({
            "resource_changes": [resource("aws_instance", ["create"])],
            "output_changes": {"infrapilot_bootstrap": {"after": {"eks": None}, "after_unknown": {"hosts": True}}},
        })
        self.assertEqual(result, "original_eks_off")
        result = separate_eks.base_plan_mode({"resource_changes": [
            resource("aws_eks_cluster", ["delete"], before={"name": "original"}),
        ]})
        self.assertEqual(result, "preserve_existing")
        with self.assertRaisesRegex(ValueError, "EKS disabled"):
            separate_eks.base_plan_mode({
                "resource_changes": [],
                "output_changes": {"infrapilot_bootstrap": {"after": {"eks": None}, "after_unknown": {"eks": True}}},
            })
        for kind, actions in (("aws_eks_cluster", ["create"]), ("aws_vpc", ["delete", "create"])):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                separate_eks.base_plan_mode({"resource_changes": [resource(kind, actions)]})

    def test_existing_cluster_requires_a_no_change_base_plan(self):
        untouched = resource("aws_eks_cluster", ["no-op"], before={"name": "original"})
        separate_eks.verify_preservation_plan({"resource_changes": [untouched]})
        with self.assertRaisesRegex(ValueError, "no-change"):
            separate_eks.verify_preservation_plan({"resource_changes": [untouched, resource("aws_instance", ["update"])]})
        with self.assertRaisesRegex(ValueError, "keep the original EKS cluster"):
            separate_eks.verify_preservation_plan({"resource_changes": []})

    def test_planning_preserves_existing_cluster_and_uses_an_isolated_root(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)

            def terraform(directory, state, *args, **options):
                if args[0] == "plan":
                    path = next(arg.removeprefix("-out=") for arg in args if arg.startswith("-out="))
                    Path(path).write_bytes(b"separately saved plan")
                if args[0] == "show":
                    calls = [call for call in tf.call_args_list if call.args[2] == "show"]
                    action = ["delete"] if len(calls) == 1 else ["no-op"]
                    return json.dumps({"resource_changes": [
                        resource("aws_eks_cluster", action, before={"name": "original"}),
                    ]}).encode()

            with patch.object(bootstrap_flow, "terraform", side_effect=terraform) as tf:
                result = bootstrap_flow.plan_separate_eks(
                    folder, {}, folder / "platform.tfplan", separate_eks.SeparateEKS(**CONFIG),
                )
            self.assertEqual(result["base_eks_mode"], "preserve_existing")
            self.assertEqual(result["eks_plan_sha256"], bootstrap_flow.plan_digest(folder / "separate-eks.tfplan"))
            self.assertTrue((folder / "separate-eks" / ".terraform.lock.hcl").is_file())
            plans = [call for call in tf.call_args_list if call.args[2] == "plan"]
            self.assertIn("-var=enable_eks_runtime=false", plans[0].args)
            self.assertIn("-var=enable_eks_runtime=true", plans[1].args)
            self.assertTrue(plans[2].kwargs["separate_eks"])

    def test_bootstrap_requires_both_plan_hashes_before_acting(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            base, eks = folder / "platform.tfplan", folder / "separate-eks.tfplan"
            base.write_bytes(b"base")
            eks.write_bytes(b"eks")
            sha = bootstrap_flow.plan_digest(base)
            bootstrap_flow.save_progress(folder, {"separate_eks": CONFIG}, "planned",
                                         plan_sha256=sha, eks_plan_sha256=bootstrap_flow.plan_digest(eks))
            with patch.object(bootstrap_flow, "terraform") as tf:
                with self.assertRaisesRegex(ValueError, "own SHA-256"):
                    bootstrap_flow.apply_plan(folder, sha, approved_eks_sha256="wrong")
                tf.assert_not_called()

    def test_bootstrap_hands_ansible_the_separate_eks_and_original_hosts(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            base, eks = folder / "platform.tfplan", folder / "separate-eks.tfplan"
            base.write_bytes(b"base")
            eks.write_bytes(b"eks")
            sha, eks_sha = bootstrap_flow.plan_digest(base), bootstrap_flow.plan_digest(eks)
            bootstrap_flow.save_progress(folder, {"separate_eks": CONFIG, "enable_eks": True,
                                                   "ansible_repo": str(folder)}, "planned",
                                         plan_sha256=sha, eks_plan_sha256=eks_sha)

            def terraform(directory, state, *args, **options):
                if args[0] == "output":
                    value = {"cluster_name": "team-preview", "arn": ARN, "aws_region": "us-east-2"} if options.get("separate_eks") else BOOTSTRAP
                    return json.dumps(value).encode()

            with (
                patch.object(bootstrap_flow, "terraform", side_effect=terraform) as tf,
                patch.object(bootstrap_flow, "ansible_checkout", return_value=folder),
                patch.object(bootstrap_flow, "jenkins_settings", return_value=("url", "https://ci.example.org/job/app", "auth")),
                patch.object(bootstrap_flow, "runner_password_file", return_value=None),
                patch.object(bootstrap_flow.shutil, "which", return_value="/usr/bin/ansible-playbook"),
                patch.object(bootstrap_flow, "run_playbook") as playbook,
                patch.object(bootstrap_flow, "check_jenkins_ready"),
            ):
                result = bootstrap_flow.apply_plan(folder, sha, approved_eks_sha256=eks_sha)
            self.assertEqual(result["separate_eks_arn"], ARN)
            self.assertEqual(result["stage"], "ready")
            applied = [call for call in tf.call_args_list if call.args[2] == "apply"]
            self.assertEqual(len(applied), 2)
            self.assertFalse(applied[0].kwargs.get("separate_eks"))
            self.assertTrue(applied[1].kwargs.get("separate_eks"))
            merged = json.loads((folder / "terraform-output.json").read_text())
            self.assertEqual(merged["hosts"], BOOTSTRAP["hosts"])
            self.assertEqual(merged["eks"], {"cluster_name": "team-preview"})
            self.assertEqual(merged["aws_region"], "us-east-2")
            self.assertEqual(playbook.call_args.kwargs["separate_eks_arn"], ARN)

    def test_project_config_requires_the_existing_source_pin(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "project.json"
            path.write_text(json.dumps({"separate_eks": CONFIG, "platform_sources": {
                "terraform": {"mode": "existing", **PLATFORM},
            }}))
            settings, source = separate_eks.load_eks_selection(path)
        self.assertEqual(settings.cluster_name, "team-preview")
        self.assertEqual(source, ExistingSource(**PLATFORM))

    def test_attach_existing_choice_accepts_the_generated_host_template(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "project.json"
            path.write_text(json.dumps({
                "attached_eks": {"cluster_arn": ARN, "context": "company-preview", "namespace": "infrapilot-preview"},
                "platform_sources": {"terraform": {"mode": "generate", "directory": "terraform"}},
            }))
            selected, source = separate_eks.load_eks_selection(path)
        self.assertIsNone(source)
        self.assertEqual(selected.applied_identity().cluster_name, "team-preview")

    def test_attachment_rechecks_namespace_identity_before_applying_base(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            base = folder / "platform.tfplan"
            base.write_bytes(b"base")
            sha = bootstrap_flow.plan_digest(base)
            bootstrap_flow.save_progress(folder, {
                "attached_eks": {"cluster_arn": ARN, "context": "company-preview", "namespace": "preview"},
                "attached_namespace_uid": "approved-namespace", "enable_eks": True,
            }, "planned", plan_sha256=sha)
            with (
                patch.object(separate_eks.AttachedEKS, "verify_target", side_effect=ValueError("The namespace changed.")) as verify,
                patch.object(bootstrap_flow, "terraform") as tf,
            ):
                with self.assertRaisesRegex(ValueError, "namespace changed"):
                    bootstrap_flow.apply_plan(folder, sha)
                verify.assert_called_once_with("approved-namespace")
                tf.assert_not_called()

    def test_attachment_hands_ansible_the_existing_cluster_without_planning_another(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            base = folder / "platform.tfplan"
            base.write_bytes(b"base")
            sha = bootstrap_flow.plan_digest(base)
            bootstrap_flow.save_progress(folder, {
                "attached_eks": {"cluster_arn": ARN, "context": "company-preview", "namespace": "preview"},
                "attached_namespace_uid": "approved-namespace", "enable_eks": True, "ansible_repo": str(folder),
            }, "planned", plan_sha256=sha)
            with (
                patch.object(separate_eks.AttachedEKS, "verify_target", return_value="approved-namespace"),
                patch.object(bootstrap_flow, "ansible_checkout", return_value=folder),
                patch.object(bootstrap_flow, "jenkins_settings", return_value=("url", "https://ci.example.org/job/app", "auth")),
                patch.object(bootstrap_flow, "runner_password_file", return_value=None),
                patch.object(bootstrap_flow.shutil, "which", return_value="/usr/bin/ansible-playbook"),
                patch.object(bootstrap_flow, "run_playbook") as playbook,
                patch.object(bootstrap_flow, "check_jenkins_ready"),
                patch.object(bootstrap_flow, "terraform", return_value=json.dumps(BOOTSTRAP).encode()) as tf,
                patch.object(bootstrap_flow, "configure_managed_addons") as addons,
            ):
                result = bootstrap_flow.apply_plan(folder, sha)
            self.assertEqual(result["stage"], "ready")
            self.assertEqual(result["attached_namespace_uid"], "approved-namespace")
            merged = json.loads((folder / "terraform-output.json").read_text())
            self.assertEqual(merged["hosts"], BOOTSTRAP["hosts"])
            self.assertEqual(merged["eks"], {"cluster_name": "team-preview"})
            self.assertFalse(any(call.kwargs.get("separate_eks") for call in tf.call_args_list))
            playbook.assert_called_once()
            self.assertEqual(playbook.call_args.kwargs["separate_eks_arn"], ARN)
            addons.assert_not_called()

    def test_separate_addons_install_only_with_verified_private_kubeconfig(self):
        cluster = separate_eks.AppliedEKS(arn=ARN, cluster_name="team-preview", aws_region="us-east-2",
                                          vpc_id="vpc-012345")
        with patch("infrapilot.preview.command") as command, patch("infrapilot.jenkins_eks.verify_existing_cluster") as verify:
            separate_eks.configure_managed_addons(cluster)
        kubeconfig = command.call_args_list[0].args[command.call_args_list[0].args.index("--kubeconfig") + 1]
        self.assertIn("infrapilot-eks-", kubeconfig)
        verify.assert_called_once_with(ARN, ARN, kubeconfig=kubeconfig)
        helm = command.call_args_list[1].args
        self.assertEqual(helm[:3], ("helm", "upgrade", "--install"))
        self.assertIn(kubeconfig, helm)
        self.assertIn(ARN, helm)
        self.assertIn("vpcId=vpc-012345", helm)
        self.assertIn("serviceAccount.name=aws-load-balancer-controller", helm)

    def test_additional_nodes_are_validated_before_provisioning(self):
        with self.assertRaisesRegex(ValidationError, "minimum, desired, maximum"):
            separate_eks.SeparateEKS.model_validate({**CONFIG, "minimum_nodes": 3, "desired_nodes": 1})
