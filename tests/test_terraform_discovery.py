import base64
from types import SimpleNamespace
from unittest import TestCase
from urllib.parse import unquote
from unittest.mock import patch

from fastapi import HTTPException, Request, Response

from infrapilot import api
from infrapilot.onboarding import ExistingSource
from infrapilot.terraform_discovery import TerraformDiscoveryRequest, discover_terraform

COMMIT = "a" * 40
TREE = "b" * 40
SOURCE = ExistingSource(repository="example/platform", commit=COMMIT, directory="stacks/preview")


class TerraformDiscoveryTest(TestCase):
    def inspect(self, files):
        def get(path):
            if path == f"repos/example/platform/git/commits/{COMMIT}":
                data = {"sha": COMMIT, "tree": {"sha": TREE}}
            elif path == f"repos/example/platform/git/trees/{TREE}?recursive=1":
                data = {"tree": [{"path": name, "type": "blob", "mode": "100644"} for name in files]}
            else:
                prefix, query = path.split("?")
                self.assertEqual(query, f"ref={COMMIT}")
                source = unquote(prefix.removeprefix("repos/example/platform/contents/"))
                self.assertIn(source, files)
                content = base64.b64encode(files[source].encode()).decode()
                data = {"encoding": "base64", "content": content}
            return SimpleNamespace(status=200, data=data)

        return discover_terraform(SOURCE, get)

    def test_detects_eks_in_linked_local_module_at_the_selected_commit(self):
        result = self.inspect({
            "stacks/preview/main.tf": 'module "preview" { source = "../../modules/preview" }',
            "stacks/other/main.tf": 'resource "aws_eks_cluster" "unrelated" {}',
            "modules/preview/main.tf.json": '{"resource": {"aws_eks_cluster": {"team": {}}}}',
        })
        self.assertEqual(result["status"], "configured")
        self.assertEqual(result["evidence"], [
            {"kind": "cluster", "path": "modules/preview/main.tf.json", "address": "aws_eks_cluster.team"},
        ])
        self.assertEqual(result["handoff"]["status"], "review")

    def test_registry_module_and_current_handoff_are_reported_separately(self):
        result = self.inspect({
            "stacks/preview/main.tf": (
                'module "eks" {\n'
                '  source = "terraform-aws-modules/eks/aws"\n'
                '  count = var.enable_eks_runtime ? 1 : 0\n}'
            ),
            "stacks/preview/variables.tf": 'variable "enable_eks_runtime" { default = false }',
            "stacks/preview/outputs.tf": (
                'output "infrapilot_bootstrap" {\n'
                '  value = {\n'
                '    schema_version = 1\n'
                '    aws_region = "us-east-2"\n'
                '    hosts = {\n'
                '      jenkins_controller = { public_ip = null, private_ip = null }\n'
                '      build_agent = { public_ip = null, private_ip = null }\n'
                '      platform_ops = { public_ip = null, private_ip = null }\n'
                '    }\n'
                '    eks = { cluster_name = "preview" }\n'
                '  }\n}'
            ),
        })
        self.assertEqual(result["status"], "configured")
        self.assertEqual(result["evidence"][0]["kind"], "module")
        self.assertEqual(result["handoff"]["status"], "found")

    def test_existing_cluster_lookup_and_unchecked_modules(self):
        result = self.inspect({
            "stacks/preview/main.tf": (
                'data "aws_eks_cluster" "existing" {}\n'
                'module "unknown" { source = "git::https://example.test/infra.git" }'
            ),
        })
        self.assertEqual(result["status"], "referenced")
        self.assertEqual(result["evidence"][0]["kind"], "lookup")
        self.assertTrue(result["notes"])

    def test_distinguishes_absent_from_incomplete_inspection(self):
        absent = self.inspect({
            "stacks/preview/main.tf": 'resource "aws_vpc" "preview" {}',
            "stacks/unrelated/main.tf": 'resource "aws_eks_cluster" "other" {}',
        })
        self.assertEqual(absent["status"], "not_detected")
        incomplete = self.inspect({
            "stacks/preview/a.tf": 'module "remote" { source = "example/another/aws" }',
            "stacks/preview/b.tf": 'module "outside" { source = "../../../escape" }',
            "stacks/preview/c.tf": 'resource "aws_eks_cluster" {',
        })
        self.assertEqual(incomplete["status"], "inconclusive")
        self.assertEqual(len(incomplete["notes"]), 3)

    def test_discovery_is_local_and_uses_the_verified_connection(self):
        settings = TerraformDiscoveryRequest(
            existing_terraform=SOURCE, github_connection={"name": "default", "login": "operator"},
        )

        def request(origin):
            return Request({
                "type": "http", "scheme": "http", "path": "/onboarding/terraform-discovery",
                "headers": [(b"host", b"localhost:8003"), (b"origin", origin)],
                "client": ("127.0.0.1", 51234),
            })

        with (
            patch.object(api, "use_connection") as connection,
            patch.object(api, "discover_terraform", return_value={"status": "configured"}) as inspect,
        ):
            with self.assertRaises(HTTPException) as rejected:
                api.onboarding_terraform_discovery(settings, request(b"https://other.example.test"), Response())
            self.assertEqual(rejected.exception.status_code, 403)
            inspect.assert_not_called()
            response = Response()
            result = api.onboarding_terraform_discovery(settings, request(b"http://localhost:8003"), response)
            self.assertEqual(result["status"], "configured")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            connection.assert_called_once_with(settings.github_connection)
            inspect.assert_called_once_with(SOURCE)
