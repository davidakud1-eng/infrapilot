import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from infrapilot import bootstrap_flow
from infrapilot.existing_pair import ExistingPair, run_pair_playbook
from infrapilot.onboarding import OnboardingRequest, bundle


class ExistingPairTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.tf = self.root / "terraform"
        self.ansible = self.root / "ansible"
        self.playbook = "site.yml"
        self.sources = {
            "terraform": self.checkout(self.tf, "team/infra", {"platform.tf": 'output "addresses" { value = [] }'}),
            "ansible": self.checkout(self.ansible, "team/config", {
                self.playbook: "- hosts: workers\n  tasks: []\n",
                "ansible.cfg": "[defaults]\ninventory=hosts.yml\n",
                "hosts.yml": "workers:\n  hosts:\n    east:\n    west:\n",
            }),
        }
        self.sources["ansible"]["playbook"] = self.playbook

    def checkout(self, path, repo, files):
        path.mkdir()
        for name, content in files.items():
            (path / name).write_text(content)
        for args in (("init", "-q"), ("add", "."),
                     ("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", "Fixture"),
                     ("remote", "add", "origin", f"https://github.com/{repo}.git")):
            subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()
        return {"repository": repo, "commit": commit, "directory": "."}

    def test_approved_plan_runs_both_inventory_modes_without_platform_roles(self):
        for mapped in (False, True):
            with self.subTest(mapped=mapped):
                pair = ExistingPair(jenkins_job="team/preview", image_repository="ghcr.io/team/app", **(
                    {"inventory": "hosts.yml", "inventory_hosts": {"east": "addresses.0"}} if mapped else {}
                ))
                config = self.root / f"project-{mapped}.json"
                request = OnboardingRequest(
                    name="custom", repository="team/app", environment="preview",
                    existing_terraform=self.sources["terraform"], existing_ansible=self.sources["ansible"],
                    existing_pair=pair, attached_eks={
                        "cluster_arn": "arn:aws:eks:us-east-2:123456789012:cluster/existing",
                        "context": "existing", "namespace": "preview",
                    },
                )
                with ZipFile(io.BytesIO(bundle(request))) as archive:
                    self.assertEqual(set(archive.namelist()), {"project.json", "README.md"})
                    config.write_bytes(archive.read("project.json"))

                calls = []
                def terraform(directory, state, *args, capture=False, separate_eks=False):
                    calls.append(args[0])
                    if args[0] == "plan":
                        self.assertFalse(any(arg.startswith("-var=") for arg in args))
                        (directory / "platform.tfplan").write_bytes(b"approved plan")
                    if args[0] == "show":
                        return b'{"resource_changes":[],"output_changes":{"addresses":{"after_unknown":true}}}'
                    if args[0] == "output":
                        return b'{"addresses":{"sensitive":false,"value":["192.0.2.20"]}}'

                run_dir = self.root / f"run-{mapped}"
                with (patch.object(bootstrap_flow, "terraform", side_effect=terraform),
                      patch.object(bootstrap_flow.AttachedEKS, "verify_target", return_value="namespace-uid"),
                      patch.object(bootstrap_flow, "jenkins_settings", return_value=("url", "job-url", "auth")),
                      patch.object(bootstrap_flow.shutil, "which", return_value="/usr/bin/ansible-playbook"),
                      patch.object(bootstrap_flow, "run_pair_playbook") as run,
                      patch.object(bootstrap_flow, "check_jenkins_ready")):
                    plan = bootstrap_flow.create_plan(self.tf, self.ansible, run_dir, workspace="default",
                                                      backend_config=None, enable_eks=True, playbook=self.playbook,
                                                      project_config=config)
                    result = bootstrap_flow.apply_plan(run_dir, plan["plan_sha256"])
                self.assertEqual(result["stage"], "ready")
                self.assertEqual(run.call_args.args[2:], (self.playbook, pair, {"east": "192.0.2.20"} if mapped else {}))
                self.assertEqual("output" in calls, mapped)
                self.assertNotIn("hosts", json.loads((run_dir / "terraform-output.json").read_text()))

    def test_connection_failure_stops_before_playbook_and_preserves_inventory(self):
        pair = ExistingPair(inventory="hosts.yml", inventory_hosts={"east": "addresses.0"},
                            jenkins_job="team/preview", image_repository="ghcr.io/team/app")
        original = (self.ansible / "hosts.yml").read_text()
        def ansible(args, **kwargs):
            self.assertEqual(args[1:3], ["-i", "hosts.yml"])
            self.assertIn("ansible_host: 192.0.2.20", (kwargs["cwd"] / "hosts.yml").read_text())
            if args[-1] == "--list-hosts":
                return subprocess.CompletedProcess(args, 0, stdout="    hosts (2):\n      east\n      west\n")
            self.assertEqual(json.loads(Path(args[-1]).read_text())[0]["hosts"], ["east", "west"])
            raise subprocess.CalledProcessError(2, args)

        with patch("infrapilot.existing_pair.subprocess.run", side_effect=ansible) as runner:
            with self.assertRaises(subprocess.CalledProcessError):
                run_pair_playbook(self.ansible, self.ansible, self.playbook, pair, {"east": "192.0.2.20"},
                                  ssh_key_file=None, vault_password_file=None)
        self.assertEqual(runner.call_count, 2)
        self.assertEqual((self.ansible / "hosts.yml").read_text(), original)

    def test_skip_tag_filters_connectivity_hosts_and_is_passed_to_ansible(self):
        pair = ExistingPair(inventory="hosts.yml", jenkins_skip_tag="jenkins_setup",
                            jenkins_job="team/preview", image_repository="ghcr.io/team/app")
        def ansible(args, **kwargs):
            if args[-1] == "--list-hosts":
                self.assertEqual(args[-3:-1], ["--skip-tags", "jenkins_setup"])
                return subprocess.CompletedProcess(args, 0, stdout=(
                    "  play #1 (controller): Jenkins\tTAGS: [jenkins,jenkins_setup]\n"
                    "    hosts (1):\n      controller\n"
                    "  play #2 (workers): App\tTAGS: []\n"
                    "    hosts (1):\n      east\n"
                ))
            if args[-1].endswith("preflight.json"):
                self.assertEqual(json.loads(Path(args[-1]).read_text())[0]["hosts"], ["east"])
            else:
                self.assertEqual(args[-3:], [self.playbook, "--skip-tags", "jenkins_setup"])

        with patch("infrapilot.existing_pair.subprocess.run", side_effect=ansible) as runner:
            run_pair_playbook(self.ansible, self.ansible, self.playbook, pair, {},
                              ssh_key_file=None, vault_password_file=None)
        self.assertEqual(runner.call_count, 3)

    def test_bootstrap_does_not_apply_when_existing_jenkins_is_unavailable(self):
        ansible = self.root / "tagged-ansible"
        source = self.checkout(ansible, "team/config", {
            self.playbook: "- hosts: controller\n  tags: [jenkins_setup]\n  roles: [jenkins]\n",
            "hosts.yml": "controller:\n  hosts:\n    ci:\n",
        })
        pair = ExistingPair(inventory="hosts.yml", jenkins_skip_tag="jenkins_setup",
                            jenkins_job="team/preview", image_repository="ghcr.io/team/app")
        config = self.root / "tagged-project.json"
        config.write_text(json.dumps({
            "existing_pair": pair.model_dump(),
            "platform_sources": {"terraform": self.sources["terraform"], "ansible": {**source, "playbook": self.playbook}},
        }))

        def terraform(directory, state, command, *args, **kwargs):
            if command == "plan":
                (directory / "platform.tfplan").write_bytes(b"reviewed")
            if command == "show":
                return b'{"output_changes":{}}'
            self.assertNotEqual(command, "apply")

        run_dir = self.root / "skip-run"
        with (patch.object(bootstrap_flow, "terraform", side_effect=terraform) as tf,
              patch.object(bootstrap_flow.shutil, "which", return_value="/usr/bin/ansible-playbook"),
              patch.object(bootstrap_flow, "jenkins_settings", return_value=("url", "job", "auth")),
              patch.object(bootstrap_flow, "check_jenkins_ready", side_effect=ValueError("Job is unavailable"))):
            plan = bootstrap_flow.create_plan(self.tf, ansible, run_dir, workspace="default",
                                              backend_config=None, enable_eks=False, playbook=self.playbook,
                                              project_config=config)
            with self.assertRaisesRegex(ValueError, "Job is unavailable"):
                bootstrap_flow.apply_plan(run_dir, plan["plan_sha256"])
        self.assertEqual([call.args[2] for call in tf.call_args_list], ["init", "plan", "show"])

    def test_managed_jenkins_retries_without_replaying_the_existing_playbook(self):
        from contextlib import nullcontext

        managed = self.root / "managed-jenkins"
        for name in ("ansible.cfg", "inventory/hosts-dev.yml", "playbooks/site.yml",
                     "roles/jenkins/templates/infrapilot-token.groovy.j2"):
            file = managed / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        pair = ExistingPair(
            jenkins_job="preview", image_repository="docker.io/team/app",
            managed_jenkins={
                "controller_output": "controller", "agent_output": "agent",
                "agent_private_output": "agent_private", "dockerhub_username": "team",
                "vault_file": "/secure/jenkins.yml",
            },
        )
        config = self.root / "managed-project.json"
        config.write_text(json.dumps({
            "repository": "team/app",
            "jenkins": {"job": "preview", "pipeline_path": "Jenkinsfile.infrapilot"},
            "preview_job": {"name": "preview", "repository": "team/app", "script_path": "Jenkinsfile.infrapilot"},
            "existing_pair": pair.model_dump(),
            "platform_sources": self.sources,
        }))
        password = self.root / "vault-password"
        password.touch()
        calls = []
        resolved = {
            "jenkins_controller_public_ip": "192.0.2.10",
            "build_agent_public_ip": "192.0.2.20",
            "build_agent_private_ip": "10.0.0.20",
        }

        def terraform(directory, state, command, *args, **kwargs):
            calls.append(command)
            if command == "plan":
                (directory / "platform.tfplan").write_bytes(b"reviewed")
            if command == "show":
                return json.dumps({"output_changes": {
                    path: {"after_unknown": True} for path in pair.managed_jenkins.host_outputs.values()
                }})
            if command == "output":
                return json.dumps({
                    path: {"sensitive": False, "value": resolved[role]}
                    for role, path in pair.managed_jenkins.host_outputs.items()
                })

        def install(output, checkout, **kwargs):
            calls.append("install")
            self.assertEqual(checkout, managed)
            self.assertEqual(kwargs["managed_jenkins_addresses"], resolved)
            self.assertTrue(kwargs["check_managed_hosts"])
            if calls.count("install") == 1:
                raise ValueError("Controller preflight failed.")
            kwargs["token_output_file"].write_text("fixture-token")

        run_dir = self.root / "managed-run"
        with (patch.object(bootstrap_flow, "terraform", side_effect=terraform),
              patch.object(bootstrap_flow, "verify_preview_checkout"),
              patch.object(bootstrap_flow, "stage_bootstrap_vault", side_effect=lambda checkout, *_,
                           **__: nullcontext(checkout)),
              patch.object(bootstrap_flow.shutil, "which", return_value="/usr/bin/ansible-playbook"),
              patch.object(bootstrap_flow, "jenkins_settings", return_value=("url", "job", "auth")) as settings,
              patch.object(bootstrap_flow, "run_pair_playbook") as original,
              patch.object(bootstrap_flow, "run_playbook", side_effect=install),
              patch.object(bootstrap_flow, "check_jenkins_ready") as ready):
            plan = bootstrap_flow.create_plan(self.tf, self.ansible, run_dir, workspace="default",
                                              backend_config=None, enable_eks=False, playbook=self.playbook,
                                              project_config=config)
            with self.assertRaisesRegex(ValueError, "Controller preflight failed"):
                bootstrap_flow.apply_plan(run_dir, plan["plan_sha256"], vault_password_file=password)
            ready.assert_not_called()
            self.assertEqual(json.loads((run_dir / "bootstrap.json").read_text())["stage"], "ansible_configured")
            result = bootstrap_flow.apply_plan(run_dir, plan["plan_sha256"], vault_password_file=password)
        original.assert_called_once()
        self.assertEqual(calls, ["init", "plan", "show", "apply", "output", "install", "install"])
        self.assertEqual(result["stage"], "ready")
        self.assertEqual(settings.call_args.kwargs["token_file"], run_dir / "jenkins-api-token")
        ready.assert_called_once_with(("url", "job", "auth"), expected_owner="InfraPilot preview job for team/app (preview)")
