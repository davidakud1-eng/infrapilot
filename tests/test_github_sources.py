import unittest

from infrapilot.github_onboarding import GitHubResponse
from infrapilot.github_sources import SourceChoicesRequest, discover_sources, source_paths

COMMIT = "a" * 40
TREE = "b" * 40


class SourceChoicesTests(unittest.TestCase):
    def test_branch_pins_sha_and_terraform_lists_only_bootstrap_roots(self):
        request = SourceChoicesRequest(action="branches", component="terraform", repository="owner/infra")
        result = discover_sources(request, get_list=lambda endpoint: GitHubResponse(200, [
            {"name": "preview", "commit": {"sha": COMMIT}},
        ]))
        self.assertEqual(result["choices"], [{"name": "preview", "commit": COMMIT}])
        request = SourceChoicesRequest(action="paths", component="terraform", repository="owner/infra", commit=COMMIT)
        endpoints = {
            f"repos/owner/infra/git/commits/{COMMIT}": GitHubResponse(200, {"sha": COMMIT, "tree": {"sha": TREE}}),
            f"repos/owner/infra/git/trees/{TREE}?recursive=1": GitHubResponse(200, {"tree": [
                {"path": path, "type": "blob", "mode": mode}
                for path, mode in (
                    ("env/preview/outputs.tf", "100644"), ("env/preview/variables.tf", "100644"),
                    ("modules/app/outputs.tf", "100644"), ("modules/app/variables.tf", "120000"),
                )
            ]}),
        }
        self.assertEqual(discover_sources(request, get=endpoints.__getitem__), {
            "roots": [{"directory": "env/preview"}],
        })

    def test_repository_suggestions_keep_unclassified_repos_and_filter_by_owner(self):
        request = SourceChoicesRequest(action="repositories", component="ansible", owner="Company")
        result = discover_sources(request, get_list=lambda endpoint: GitHubResponse(200, [
            {"full_name": "company/bootstrap", "name": "bootstrap", "description": "Ansible roles"},
            {"full_name": "company/platform", "name": "platform", "description": None},
            {"full_name": "alice/ansible-config", "name": "ansible-config"},
        ]))
        self.assertEqual(result["choices"], ["company/bootstrap", "company/platform"])
        self.assertEqual(result["suggested"], ["company/bootstrap"])

    def test_ansible_playbooks_are_relative_to_their_own_root(self):
        files = {
            "platform/ansible.cfg", "platform/inventory/hosts-dev.yml", "platform/inventory/hosts-prod.yml",
            "platform/playbooks/site.yml", "platform/playbooks/env/stage.yaml", "other/playbooks/prod.yml",
        }
        self.assertEqual(source_paths("ansible", files), {
            "roots": [{"directory": "platform", "playbooks": ["playbooks/site.yml", "playbooks/env/stage.yaml"]}],
        })

    def test_jenkins_list_uses_main_and_surfaces_truncated_trees(self):
        request = SourceChoicesRequest(action="paths", component="jenkins", repository="owner/app")
        endpoints = {
            "repos/owner/app/commits/main": GitHubResponse(200, {"commit": {"tree": {"sha": TREE}}}),
            f"repos/owner/app/git/trees/{TREE}?recursive=1": GitHubResponse(200, {"truncated": True, "tree": []}),
        }
        with self.assertRaisesRegex(ValueError, "incomplete file list"):
            discover_sources(request, get=endpoints.__getitem__)
        self.assertEqual(source_paths("jenkins", {"Jenkinsfile", "ci/Jenkinsfile.preview", "pom.xml"}), {
            "paths": ["Jenkinsfile", "ci/Jenkinsfile.preview"],
        })
