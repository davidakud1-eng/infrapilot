import base64
import io
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import hcl2
from pydantic import ValidationError

from infrapilot.github_onboarding import GitHubReviewRequest
from infrapilot.onboarding import ANSIBLE_NOTES, TERRAFORM_NOTES, OnboardingRequest, ansible_files, bundle, project_comments, render_jenkinsfile, terraform_files
from infrapilot.onboarding_aws import ami_options, aws_json, instance_type_options


EKS_SCALING = b"""  scaling_config {
    desired_size = 2
    min_size     = 1
    max_size     = 2
  }
"""


class OnboardingInputTest(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "name": "payments-api", "repository": "company/payments-api",
            "environment": "preview", "state_bucket": "example-platform-state",
            "admin_cidr": "203.0.113.42/32", "key_pair": "preview-key",
            "dockerhub_repository": "company/payments-api", "dockerhub_username": "preview-ci",
            "sonar_project": "company_payments", "sonar_organization": "company",
            "snyk_organization": "company",
        }

    def test_pasted_spacing_is_removed_before_validation(self):
        padded = {name: f" \t{value}\u00a0 " for name, value in self.settings.items()}
        padded["artifactory"] = {"repository_url": " https://artifacts.example.com/maven ", "username": " preview-ci "}
        request = OnboardingRequest.model_validate(padded)
        self.assertEqual(request.model_dump(include=self.settings.keys()), self.settings)
        self.assertEqual(request.artifactory.model_dump(), {
            "repository_url": "https://artifacts.example.com/maven",
            "username": "preview-ci",
        })

    def test_invalid_patterns_and_unrestricted_access_still_fail(self):
        for name, value in (("repository", " company/payments api "), ("admin_cidr", " 0.0.0.0/0 ")):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                OnboardingRequest.model_validate({**self.settings, name: value})

    def test_existing_sources_can_omit_generated_settings(self):
        generated_settings = {"state_bucket", "admin_cidr", "key_pair", "dockerhub_username"}
        settings = {name: value for name, value in self.settings.items() if name not in generated_settings}
        settings["existing_terraform"] = {
            "repository": "company/platform", "commit": "a" * 40, "directory": "environments/preview",
        }
        settings["existing_ansible"] = {
            "repository": "company/config", "commit": "b" * 40, "jenkins_job": "apps/payments-api",
        }
        request = OnboardingRequest.model_validate(settings)
        self.assertEqual(request.existing_terraform.directory, "environments/preview")
        self.assertEqual(request.existing_ansible.jenkins_job, "apps/payments-api")
        for source in ("existing_terraform", "existing_ansible"):
            missing_source = {key: value for key, value in settings.items() if key != source}
            with self.subTest(source=source), self.assertRaises(ValidationError):
                OnboardingRequest.model_validate(missing_source)

    def test_generated_terraform_rejects_existing_ansible_in_new_requests(self):
        ansible = {"repository": "company/config", "commit": "b" * 40, "jenkins_job": "payments"}
        with self.assertRaisesRegex(ValidationError, "Choose generated Ansible with generated Terraform"):
            OnboardingRequest.model_validate({**self.settings, "existing_ansible": ansible})
        with self.assertRaisesRegex(ValidationError, "Choose generated Ansible with generated Terraform"):
            GitHubReviewRequest(name="payments", repository="company/payments", github_owner="company",
                                existing_ansible=ansible)

    def test_generated_ansible_uses_selected_job_without_renaming_repository(self):
        from infrapilot.setup_validation import yaml_mapping

        request = OnboardingRequest(**self.settings, generated_jenkins_job="Payments-Build")
        self.assertEqual(OnboardingRequest(**self.settings).jenkins_job, self.settings["name"])
        fixture = {
            "inventory/group_vars/all/hosts.yml": b"",
            "inventory/hosts-dev.yml": b"",
            "playbooks/platform_ops.yml": b"",
            "roles/jenkins/defaults/main.yml": (
                b'jenkins_admin_password: "{{ vault_jenkins_admin_password }}"\n'
                b'jenkins_api_token: "{{ vault_jenkins_api_token }}"\n'
                b'jenkins_pipeline_jobs:\n  - name: "original"\n'
                b'# ==========================================================\n'
            ),
            "roles/jenkins/templates/jobs/pipeline-job.xml.j2": b"",
            "roles/jenkins/templates/casc/20-credentials.yaml.j2": b"",
            "roles/jenkins/templates/plugins.txt.j2": b"configuration-as-code\nworkflow-aggregator\n",
            "roles/jenkins/templates/casc/10-security.yaml.j2": (
                b'        - id: "{{ jenkins_admin_username }}"\n'
                b'          name: "{{ jenkins_admin_full_name }}"\n'
                b'          password: "{{ jenkins_admin_password }}"\n'
                b'  authorizationStrategy:\n    loggedInUsersCanDoAnything:\n      allowAnonymousRead: false\n'
            ),
            "roles/jenkins/tasks/jcasc.yml": b"  loop:\n    - 40-nodes.yaml.j2\n- name: Flush handlers\n",
            "playbooks/jenkins_controller.yml": (
                b"  gather_facts: true\n\n  roles:\n    - common\n"
                b"    - name: Configure Jenkins with JCasC\n"
                b"      ansible.builtin.include_role:\n"
                b"        name: jenkins\n"
                b"        tasks_from: jcasc.yml\n"
                b"    - name: Provision Jenkins pipeline jobs\n"
                b"      ansible.builtin.include_role:\n"
                b"        name: jenkins\n"
                b"        tasks_from: jobs.yml\n"
                b"    - name: Verify Jenkins\n"
                b"      ansible.builtin.include_role:\n"
                b"        name: jenkins\n"
                b"        tasks_from: verify.yml\n"
            ),
        }
        with patch("infrapilot.onboarding.snapshot", return_value=fixture):
            files = ansible_files(Path("."), request)
        jobs = yaml_mapping(files["roles/jenkins/defaults/main.yml"].decode())["jenkins_pipeline_jobs"]
        self.assertEqual(jobs, [{
            "name": "Payments-Build",
            "repository_url": "https://github.com/company/payments-api.git",
            "infrapilot_parameters": True,
        }])
        self.assertNotIn(b"vault_jenkins_api_token", files["roles/jenkins/defaults/main.yml"])
        self.assertIn(b"infrapilot_bot_username", files["roles/jenkins/defaults/main.yml"])
        self.assertIn(b"role-strategy", files["roles/jenkins/templates/plugins.txt.j2"])
        self.assertIn(b"job-dsl", files["roles/jenkins/templates/plugins.txt.j2"])
        self.assertIn(b"junit", files["roles/jenkins/templates/plugins.txt.j2"])
        self.assertIn(b"50-jobs.yaml.j2", files["roles/jenkins/tasks/jcasc.yml"])
        self.assertIn(b"infrapilot-token.groovy.j2", files["roles/jenkins/tasks/jcasc.yml"])
        self.assertNotIn(b"tasks_from: jobs.yml", files["playbooks/jenkins_controller.yml"])
        self.assertIn(b"public: true", files["playbooks/jenkins_controller.yml"])
        self.assertIn(b"infrapilot_token_destination", files["playbooks/jenkins_controller.yml"])
        self.assertIn(b"pipelineJob", files["roles/jenkins/templates/casc/50-jobs.yaml.j2"])
        hook = files["roles/jenkins/templates/infrapilot-token.groovy.j2"]
        self.assertIn(b"generateNewToken", hook)
        self.assertIn(b"StandardCopyOption.ATOMIC_MOVE", hook)
        self.assertNotIn(b"revokeAllTokens", hook)
        self.assertIn(b"already belongs to another job", files["roles/jenkins/templates/casc/50-jobs.yaml.j2"])
        self.assertIn(b'"Job/Read", "Job/Build"', files["roles/jenkins/templates/casc/10-security.yaml.j2"])
        self.assertNotIn(b"loggedInUsersCanDoAnything", files["roles/jenkins/templates/casc/10-security.yaml.j2"])
        self.assertNotIn(b"/createItem", files["roles/jenkins/tasks/jobs.yml"])

    def test_generated_template_does_not_require_a_pre_existing_api_token(self):
        request = OnboardingRequest(
            **self.settings, jenkins_admin_username="release-bot",
            jenkins_admin_password_variable="custom_admin_password",
            jenkins_admin_api_variable="legacy_token_reference",
        )
        self.assertIn("custom_admin_password", request.vault_variables)
        self.assertNotIn("legacy_token_reference", request.vault_variables)
        self.assertNotIn("vault_jenkins_api_token", request.vault_variables)

    def test_generated_job_requires_one_top_level_name(self):
        for name in ("folder/job", "name with spaces", "job?other=x", "../job"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                OnboardingRequest(**self.settings, generated_jenkins_job=name)

    def test_existing_source_paths_cannot_leave_the_checkout(self):
        for directory in ("../preview", "platform/../preview", "/tmp/preview"):
            with self.subTest(directory=directory), self.assertRaises(ValidationError):
                OnboardingRequest.model_validate({
                    **self.settings,
                    "existing_terraform": {
                        "repository": "company/platform", "commit": "a" * 40, "directory": directory,
                    },
                })

    def test_generated_terraform_requires_two_distinct_zones_in_its_region(self):
        for first, second in ((None, None), ("eu-west-1a", "eu-west-1a"), ("eu-west-1a", "us-east-2b")):
            with self.subTest(first=first, second=second), self.assertRaises(ValidationError):
                OnboardingRequest(**self.settings, region="eu-west-1", az_a=first, az_b=second)

    def test_generated_aws_settings_reach_subnets_backend_and_ami(self):
        request = OnboardingRequest(
            **self.settings, region="eu-west-1", az_a="eu-west-1c", az_b="eu-west-1a",
            ami_id="ami-0123456789abcdef0",
        )
        source = {
            "backend.tf": b'region = "us-east-2"\n',
            "compute.tf": (
                b'default     = "ami-028ba4d4ccb4b7b72"\n'
                b'ami                         = var.amazon_linux_ami_id\n'
                b'subnet_id = aws_subnet.public["us-east-2b"].id\n'
            ),
            "eks.tf": b'subnet_ids = [aws_subnet.private["us-east-2a"].id, aws_subnet.private["us-east-2b"].id]\n' + EKS_SCALING,
        }
        with patch("infrapilot.onboarding.snapshot", return_value=source):
            files = terraform_files(Path("."), request, "payments-api-preview")
        values = json.loads(files["terraform.tfvars.json"])
        self.assertEqual(values["aws_region"], "eu-west-1")
        self.assertEqual(values["public_subnets"], {"eu-west-1c": "10.0.0.0/20", "eu-west-1a": "10.0.32.0/20"})
        self.assertEqual(values["private_subnets"], {"eu-west-1c": "10.0.16.0/20", "eu-west-1a": "10.0.48.0/20"})
        self.assertEqual(values["amazon_linux_ami_id"], request.ami_id)
        self.assertEqual(values["key_pair_name"], "preview-key")
        self.assertNotIn("bootstrap_key_pair.tf", files)
        self.assertIn(b'region = "eu-west-1"', files["backend.tf"])
        self.assertIn(b'public["eu-west-1a"]', files["compute.tf"])
        self.assertIn(b'private["eu-west-1c"]', files["eks.tf"])
        self.assertIn(b'private["eu-west-1a"]', files["eks.tf"])
        self.assertIn(b"local.infrapilot_ec2_ami", files["compute.tf"])
        self.assertIn(b"var.amazon_linux_ami_id == null ? 1 : 0", files["ami.tf"])

    def test_compute_sizes_reach_each_generated_resource(self):
        source = {
            "compute.tf": (
                b'resource "aws_instance" "jenkins_controller" {\n  instance_type = var.instance_type\n}\n'
                b'resource "aws_instance" "build_agent" {\n  instance_type = var.instance_type\n}\n'
                b'resource "aws_instance" "platform_ops" {\n  instance_type = var.platform_ops_instance_type\n}\n'
            ),
            "eks.tf": b'instance_types = [\n    "t3.medium"\n  ]\n' + EKS_SCALING,
        }
        for build_agent in ("m6i.xlarge", None):
            with self.subTest(build_agent=build_agent):
                request = OnboardingRequest(
                    **self.settings, host_type="t3.large", build_agent_type=build_agent,
                    ops_type="m6i.large", eks_node_type="c6i.large",
                )
                with patch("infrapilot.onboarding.snapshot", return_value=source.copy()):
                    files = terraform_files(Path("."), request, "payments-api-preview")
                values = json.loads(files["terraform.tfvars.json"])
                self.assertEqual(values["instance_type"], "t3.large")
                self.assertEqual(values["build_agent_instance_type"], build_agent or "t3.large")
                self.assertEqual(values["platform_ops_instance_type"], "m6i.large")
                self.assertEqual(values["eks_node_instance_type"], "c6i.large")
                self.assertIn(b'"jenkins_controller" {\n  instance_type = var.instance_type', files["compute.tf"])
                self.assertIn(b'"build_agent" {\n  instance_type = var.build_agent_instance_type', files["compute.tf"])
                self.assertIn(b'"platform_ops" {\n  instance_type = var.platform_ops_instance_type', files["compute.tf"])
                self.assertIn(b"instance_types = [var.eks_node_instance_type]", files["eks.tf"])

    def test_eks_node_scaling_preserves_defaults_and_renders_selected_counts(self):
        default = OnboardingRequest(**self.settings)
        self.assertEqual(default.eks_node_scaling.model_dump(), {"minimum": 1, "desired": 2, "maximum": 2})

        counts = {"minimum": 0, "desired": 3, "maximum": 5}
        request = OnboardingRequest(**self.settings, eks_node_scaling=counts)
        with patch("infrapilot.onboarding.snapshot", return_value={"eks.tf": EKS_SCALING}):
            files = terraform_files(Path("."), request, "payments-api-preview")
        self.assertEqual(json.loads(files["terraform.tfvars.json"])["eks_node_scaling"], counts)
        config = hcl2.loads(files["eks.tf"].decode())["scaling_config"][0]
        self.assertEqual(config, {
            "desired_size": "${var.eks_node_scaling.desired}",
            "min_size": "${var.eks_node_scaling.minimum}",
            "max_size": "${var.eks_node_scaling.maximum}",
        })
        options = hcl2.loads(files["compute_options.tf"].decode())["variable"]
        self.assertEqual(options[-1]["eks_node_scaling"]["default"], default.eks_node_scaling.model_dump())

    def test_eks_node_scaling_rejects_invalid_counts(self):
        for counts in (
            {"minimum": 3, "desired": 2, "maximum": 4},
            {"minimum": 1, "desired": 3, "maximum": 2},
            {"minimum": 0, "desired": 0, "maximum": 2},
            {"minimum": -1, "desired": 2, "maximum": 2},
            {"minimum": 1, "desired": 1.5, "maximum": 2},
        ):
            with self.subTest(counts=counts), self.assertRaises(ValidationError):
                OnboardingRequest(**self.settings, eks_node_scaling=counts)

    def test_ami_choices_keep_recent_standard_releases_per_kernel(self):
        images = [
            {"id": f"ami-{day:017d}", "name": f"al2023-ami-2023.12.202612{day:02d}.0-kernel-6.18-x86_64",
             "created_at": f"2026-12-{day:02d}T00:00:00.000Z"}
            for day in range(1, 6)
        ]
        images.extend([
            {"id": "ami-0123456789abcdef0", "name": "al2023-ami-2023.10.20261120.0-kernel-6.1-x86_64",
             "created_at": "2026-11-20T00:00:00.000Z"},
            {"id": "ami-0123456789abcdef1", "name": "al2023-ami-minimal-2023.12.20261210.0-kernel-6.18-x86_64",
             "created_at": "2026-12-10T00:00:00.000Z"},
        ])
        with patch("infrapilot.onboarding_aws.aws_json", return_value=images) as aws:
            options = ami_options("eu-west-1")["images"]
        self.assertEqual([image["id"] for image in options], [item["id"] for item in (images[4], images[3], images[2], images[5])])
        self.assertEqual([image["kernel"] for image in options], ["6.18", "6.18", "6.18", "6.1"])
        self.assertIn("eu-west-1", aws.call_args.args)
        self.assertIn("Name=architecture,Values=x86_64", aws.call_args.args)

    def test_instance_type_choices_use_zone_offerings_and_architecture_filter(self):
        defaults = {"root": ["ebs"], "usage": ["on-demand"], "virtualization": ["hvm"],
                    "bare_metal": False, "ena": "required"}
        with patch("infrapilot.onboarding_aws.aws_json", side_effect=[
            [
                {"Location": "eu-west-1c", "InstanceType": "c6i.large"},
                {"Location": "eu-west-1c", "InstanceType": "m6i.large"},
                {"Location": "eu-west-1a", "InstanceType": "m6i.large"},
                {"Location": "eu-west-1a", "InstanceType": "m6g.large"},
                {"Location": "eu-west-1a", "InstanceType": "r7iz.metal-16xl"},
                {"Location": "eu-west-1c", "InstanceType": "t2.medium"},
            ],
            [
                *[{"name": name, **defaults} for name in ("c6i.large", "m6i.large", "t3.medium")],
                {"name": "r7iz.metal-16xl", **defaults, "bare_metal": True},
                {"name": "t2.medium", **defaults, "ena": "unsupported"},
            ],
        ]) as aws:
            choices = instance_type_options("eu-west-1", "eu-west-1c", "eu-west-1a")
        self.assertEqual(choices, {
            "first_zone": ["c6i.large", "m6i.large"],
            "second_zone": ["m6i.large"],
            "both_zones": ["m6i.large"],
        })
        self.assertIn("Name=processor-info.supported-architecture,Values=x86_64", aws.call_args.args)
        self.assertIn("Name=location,Values=eu-west-1c,eu-west-1a", aws.call_args_list[0].args)

    def test_aws_lookup_mentions_the_failed_operation_without_raw_stderr(self):
        error = subprocess.CalledProcessError(
            254, ["aws"], stderr="An error occurred (UnauthorizedOperation) when calling the "
            "DescribeInstanceTypes operation: aws-account-details",
        )
        with patch("infrapilot.onboarding_aws.subprocess.run", side_effect=error):
            with self.assertRaises(ValueError) as raised:
                aws_json("ec2", "describe-instance-types")
        self.assertIn("describe-instance-types reported UnauthorizedOperation", str(raised.exception))
        self.assertNotIn("aws-account-details", str(raised.exception))

    def test_public_key_is_imported_and_used_by_generated_ec2_hosts(self):
        algorithm = b"ssh-ed25519"
        raw = len(algorithm).to_bytes(4, "big") + algorithm + (32).to_bytes(4, "big") + b"x" * 32
        public_key = f"ssh-ed25519 {base64.b64encode(raw).decode()}"
        request = OnboardingRequest(
            **{**self.settings, "key_pair": None}, ssh_public_key=f"{public_key} operator-comment",
        )
        source = {"compute.tf": b'key_name = var.key_pair_name\n' * 3}
        with patch("infrapilot.onboarding.snapshot", return_value=source):
            files = terraform_files(Path("."), request, "payments-api-preview")
        resource = hcl2.loads(files["bootstrap_key_pair.tf"].decode())["resource"][0]
        self.assertEqual(resource["aws_key_pair"]["infrapilot_bootstrap"]["public_key"], public_key)
        values = json.loads(files["terraform.tfvars.json"])
        self.assertRegex(values["key_pair_name"], r"^payments-api-preview-bootstrap-[0-9a-f]{12}$")
        self.assertEqual(files["compute.tf"].count(b"key_name = aws_key_pair.infrapilot_bootstrap.key_name"), 3)

    def test_rejects_private_key_invalid_wire_data_and_two_key_sources(self):
        private_key = "-----BEGIN OPENSSH PRIVATE KEY-----\nexample\n-----END OPENSSH PRIVATE KEY-----"
        for value in (private_key, "ssh-ed25519 c2hvcnQ="):
            with self.assertRaises(ValidationError):
                OnboardingRequest(**{**self.settings, "key_pair": None}, ssh_public_key=value)
        algorithm = b"ssh-ed25519"
        raw = len(algorithm).to_bytes(4, "big") + algorithm + (32).to_bytes(4, "big") + b"x" * 32
        with self.assertRaises(ValidationError):
            OnboardingRequest(**self.settings, ssh_public_key=f"ssh-ed25519 {base64.b64encode(raw).decode()}")

    def test_generated_jenkins_ssh_is_scoped_to_controller_and_agents(self):
        request = OnboardingRequest(**self.settings)
        with patch("infrapilot.onboarding.snapshot", return_value={}):
            files = terraform_files(Path("."), request, "payments-api-preview")
        rules = hcl2.loads(files["jenkins_agent_ssh.tf"].decode())["resource"]
        self.assertEqual(rules, [{
            "aws_vpc_security_group_ingress_rule": {
                "jenkins_controller_to_agents": {
                    "for_each": {
                        "build_agent": "${aws_security_group.build_agent.id}",
                        "platform_ops": "${aws_security_group.platform_ops.id}",
                    },
                    "security_group_id": "${each.value}",
                    "referenced_security_group_id": "${aws_security_group.jenkins.id}",
                    "description": "SSH from the Jenkins controller",
                    "ip_protocol": "tcp",
                    "from_port": 22,
                    "to_port": 22,
                },
            },
        }])

    def test_bundled_pipeline_has_build_and_report_stages_only(self):
        request = OnboardingRequest.model_validate({
            **self.settings,
            "existing_terraform": {"repository": "company/platform", "commit": "a" * 40},
            "existing_ansible": {"repository": "company/config", "commit": "b" * 40, "jenkins_job": "payments"},
        })
        with patch.dict("os.environ", {"INFRAPILOT_ONBOARDING_TEMPLATES": ""}):
            with ZipFile(io.BytesIO(bundle(request))) as archive:
                pipeline = archive.read("app/Jenkinsfile").decode()
                self.assertNotIn("terraform/jenkins_agent_ssh.tf", archive.namelist())
        self.assertEqual(pipeline, render_jenkinsfile(request))
        self.assertNotIn("Publish Maven artifact to Artifactory", pipeline)
        for step in ("mvn -B clean verify", "jacoco.xml", "snykSecurity", "sonar.qualitygate.wait=true", "trivy image"):
            self.assertIn(step, pipeline)
        self.assertIn("stage('Publish Verified InfraPilot Image')", pipeline)
        self.assertIn("archiveArtifacts artifacts: 'infrapilot-build-report.json'", pipeline)
        self.assertIn('"repository": "company/payments-api"', pipeline)
        for inherited in ("env.INFRAPILOT_BUILD", "stage('Deploy to EKS')", "helm upgrade", "kubectl"):
            self.assertNotIn(inherited, pipeline)


    def test_jenkinsfile_preview_reflects_optional_artifactory_configuration(self):
        request = OnboardingRequest.model_validate({
            **self.settings,
            "existing_terraform": {"repository": "company/platform", "commit": "a" * 40},
            "existing_ansible": {"repository": "company/config", "commit": "b" * 40, "jenkins_job": "payments"},
            "artifactory": {"repository_url": "https://example.test/maven-release", "username": "ci"},
        })
        script = render_jenkinsfile(request)
        self.assertIn("Publish Maven artifact to Artifactory", script)
        self.assertIn("https://example.test/maven-release", script)
        self.assertIn("withCredentials", script)
        with ZipFile(io.BytesIO(bundle(request))) as archive:
            self.assertEqual(script, archive.read("app/Jenkinsfile").decode())

    def test_generated_comments_name_the_target_and_leave_settings_intact(self):
        request = OnboardingRequest.model_validate({**self.settings, "name": "dp-payments"})
        terraform = {
            "eks.tf": b'# DP EKS\n# dp-eks-cluster\nresource "aws_eks_cluster" "dp_cluster" {}\n' + EKS_SCALING,
        }
        ansible = {"inventory/hosts-dev.yml": b'---\r\n# DP DevSecOps Platform Inventory\r\nall: {}\r\n'}
        project_comments(terraform, request, "Terraform", TERRAFORM_NOTES)
        project_comments(ansible, request, "Ansible", ANSIBLE_NOTES)
        self.assertIn(b"# dp-payments-preview-eks-cluster\n", terraform["eks.tf"])
        self.assertIn(b'# Terraform component for company/payments-api.\n', terraform["eks.tf"])
        self.assertIn(b'resource "aws_eks_cluster" "dp_cluster" {}\n' + EKS_SCALING, terraform["eks.tf"])
        inventory = ansible["inventory/hosts-dev.yml"]
        self.assertTrue(inventory.startswith(b"---\r\n# Generated by InfraPilot"))
        self.assertIn(b"current public and private addresses from Terraform", inventory)
        self.assertTrue(inventory.endswith(b"all: {}\r\n"))
