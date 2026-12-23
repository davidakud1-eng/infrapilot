import base64
import unittest
from unittest.mock import Mock

from infrapilot.github_onboarding import GitHubResponse
from infrapilot.onboarding import ExistingSource
from infrapilot.setup_validation import discover_jenkins_jobs

COMMIT = "a" * 40


class JenkinsJobDiscoveryTest(unittest.TestCase):
    def test_uses_the_selected_commit_and_returns_only_matching_enabled_jobs(self):
        defaults = b"""jenkins_pipeline_jobs:
  - name: release
    repository_url: https://github.com/Company/api.git
    infrapilot_parameters: true
  - name: previews/build
    repository_url: https://github.com/company/api
    infrapilot_parameters: true
  - name: api
    repository_url: https://github.com/company/api
  - name: unrelated
    repository_url: https://github.com/company/other
    infrapilot_parameters: true
"""
        get = Mock(return_value=GitHubResponse(200, {
            "encoding": "base64", "content": base64.b64encode(defaults).decode(),
        }))
        source = ExistingSource(repository="company/config", commit=COMMIT, directory="platform")
        self.assertEqual(discover_jenkins_jobs(source, "company/api", get), ["previews/build", "release"])
        get.assert_called_once_with(
            f"repos/company/config/contents/platform/roles/jenkins/defaults/main.yml?ref={COMMIT}",
        )
        self.assertEqual(discover_jenkins_jobs(source, "company/missing", get), [])

    def test_missing_defaults_leave_a_manual_choice(self):
        source = ExistingSource(repository="company/config", commit=COMMIT)
        self.assertEqual(discover_jenkins_jobs(source, "company/api", lambda _: GitHubResponse(404, {})), [])
