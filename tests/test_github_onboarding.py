import base64
import subprocess
import unittest
from unittest.mock import Mock, patch

from infrapilot.github_onboarding import GitHubResponse, GitHubReviewRequest, get_from_github, read_release_settings, review

COMMIT = "a" * 40
TREE = "b" * 40


class GitHubOnboardingTest(unittest.TestCase):
    def setUp(self):
        self.request = {
            "name": "payments-api", "repository": "company/payments-api", "github_owner": "company",
            "existing_terraform": {"repository": "company/infra", "commit": COMMIT, "directory": "platform"},
        }
        self.responses = {
            "user": GitHubResponse(200, {"login": "engineer"}),
            "users/company": GitHubResponse(200, {"login": "company", "type": "Organization"}),
            "user/memberships/orgs/company": GitHubResponse(200, {"state": "active"}),
            f"repos/company/infra/git/commits/{COMMIT}": GitHubResponse(200, {"sha": COMMIT, "tree": {"sha": TREE}}),
            f"repos/company/infra/git/trees/{TREE}?recursive=1": GitHubResponse(200, {
                "truncated": False, "tree": [
                    {"path": "platform/outputs.tf", "type": "blob", "mode": "100644"},
                ],
            }),
            "repos/company/payments-api-ansible": GitHubResponse(404, {}),
            "repos/company/payments-api": GitHubResponse(200, {"permissions": {"push": True}}),
            "repos/company/payments-api/branches/main": GitHubResponse(200, {}),
            "repos/company/payments-api/contents/Jenkinsfile.infrapilot?ref=main": GitHubResponse(200, {}),
        }
        self.get = Mock(side_effect=self.responses.__getitem__)

    def test_mixed_review_uses_pinned_files_and_distinguishes_unknown_name_availability(self):
        result = review(GitHubReviewRequest.model_validate(self.request), self.get)
        terraform, ansible, app = result["entries"]
        self.assertEqual((terraform["action"], terraform["commit"]), ("reuse", COMMIT))
        self.assertEqual(terraform["checks"][0]["status"], "passed")
        self.assertEqual((ansible["action"], ansible["repository"]), ("create", "company/payments-api-ansible"))
        self.assertEqual(ansible["checks"][0]["status"], "review")
        self.assertEqual((app["action"], app["branch"]), ("pull_request", "main"))
        self.assertIn("already exists", app["checks"][-1]["detail"])
        self.assertEqual(result["owner_checks"][0]["status"], "review")

    @patch.dict("os.environ", {"INFRAPILOT_SNYK_ORGANIZATION": "runner-default"})
    def test_release_settings_reads_literal_values_without_returning_credentials(self):
        files = {
            "pom.xml": "<!-- <sonar.projectKey>obsolete</sonar.projectKey> -->",
            "Jenkinsfile": """
                sh 'mvn sonar:sonar -Dsonar.projectKey=company_api -Dsonar.organization=company'
                snykSecurity(organisation: 'app-team', snykTokenId: 'example-id')
            """,
        }

        def get(path):
            name = path.split("/contents/")[1].split("?")[0]
            if name not in files:
                return GitHubResponse(404, {})
            return GitHubResponse(200, {
                "encoding": "base64", "content": base64.b64encode(files[name].encode()).decode(),
            })

        self.assertEqual(read_release_settings("company/payments-api", get), {
            "sonar_project": "company_api", "sonar_organization": "company", "snyk_organization": "app-team",
        })
        del files["Jenkinsfile"]
        self.assertEqual(read_release_settings("company/payments-api", get), {"snyk_organization": "runner-default"})

    def test_name_collision_missing_files_and_missing_app_access_are_blocking(self):
        self.responses["repos/company/payments-api-ansible"] = GitHubResponse(200, {})
        self.responses["repos/company/payments-api"] = GitHubResponse(403, {})
        self.responses[f"repos/company/infra/git/trees/{TREE}?recursive=1"] = GitHubResponse(200, {"tree": []})
        result = review(GitHubReviewRequest.model_validate(self.request), self.get)
        for entry in result["entries"]:
            self.assertEqual(entry["checks"][0]["status"], "blocked")
        self.assertIn("outputs.tf", result["entries"][0]["checks"][0]["detail"])
        self.get.assert_any_call("repos/company/payments-api")
        self.assertNotIn("repos/company/payments-api/branches/main",
                         [call.args[0] for call in self.get.call_args_list])

    def test_reusing_both_sources_does_not_check_a_creation_owner(self):
        self.request.pop("github_owner")
        self.request["existing_ansible"] = {
            "repository": "company/config", "commit": COMMIT, "jenkins_job": "payments-api",
        }
        self.responses[f"repos/company/config/git/commits/{COMMIT}"] = GitHubResponse(200, {
            "sha": COMMIT, "tree": {"sha": TREE},
        })
        self.responses[f"repos/company/config/git/trees/{TREE}?recursive=1"] = GitHubResponse(200, {
            "tree": [{"path": path, "mode": "100644", "type": "blob"} for path in (
                "ansible.cfg", "inventory/hosts-dev.yml", "playbooks/site.yml",
            )],
        })
        result = review(GitHubReviewRequest.model_validate(self.request), self.get)
        self.assertIsNone(result["owner"])
        self.assertEqual(result["owner_checks"], [])
        self.assertEqual(result["entries"][1]["checks"][0]["status"], "passed")

    @patch("infrapilot.github_onboarding.subprocess.run")
    def test_cli_explicitly_uses_get_and_recognizes_404_from_response(self, run):
        run.return_value = subprocess.CompletedProcess(
            [], 1, stdout='HTTP/2.0 404 Not Found\nContent-Type: application/json\n\n{}',
        )
        self.assertEqual(get_from_github("repos/company/missing").status, 404)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--method") + 1], "GET")
        self.assertEqual(command[-1], "repos/company/missing")
