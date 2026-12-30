import base64
import unittest
from unittest.mock import Mock, patch

from infrapilot.ansible_jenkins import verify_jenkins_skip
from infrapilot.github_onboarding import GitHubResponse
from infrapilot.onboarding import ExistingAnsible, ExistingSource
from infrapilot.setup_validation import discover_jenkins_jobs, inspect_playbook_jenkins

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

    def inspect(self, files):
        source = ExistingAnsible(
            repository="company/config", commit=COMMIT, directory="platform", playbook="playbooks/site.yml",
        )
        with patch("infrapilot.setup_validation.pair_source_reader",
                   return_value=({f"platform/{path}" for path in files}, files.__getitem__)):
            return inspect_playbook_jenkins(source, "company/api")

    def test_role_must_be_referenced_from_the_selected_playbook(self):
        result = self.inspect({
            "playbooks/site.yml": "- hosts: app\n  roles: [common, jenkins_agent]\n",
            "playbooks/unused.yml": "- hosts: jenkins\n  roles: [jenkins]\n",
            "roles/jenkins/defaults/main.yml": "jenkins_pipeline_jobs: []\n",
        })
        self.assertEqual(result, {"status": "not_detected", "references": [], "jobs": [], "incomplete": False})

    def test_follows_playbook_and_task_imports_without_leaving_selected_root(self):
        result = self.inspect({
            "playbooks/site.yml": "- ansible.builtin.import_playbook: jenkins.yml\n",
            "playbooks/jenkins.yml": """- hosts: controller
  tasks:
    - block:
        - ansible.builtin.import_tasks: ../tasks/configure.yml
        - ansible.builtin.include_tasks: ../../../unrelated.yml
""",
            "tasks/configure.yml": """- ansible.builtin.include_role:
    name: jenkins
- ansible.builtin.import_role:
    name: team.platform.jenkins_controller
""",
            "roles/jenkins/defaults/main.yml": """jenkins_pipeline_jobs:
  - name: team/api-preview
    repository_url: https://github.com/company/api.git
    infrapilot_parameters: true
  - name: team/other-preview
    repository_url: https://github.com/company/other.git
    infrapilot_parameters: true
""",
        })
        self.assertEqual(result["status"], "detected")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["jobs"], ["team/api-preview"])
        self.assertEqual(result["references"], [
            {"role": "jenkins", "path": "tasks/configure.yml"},
            {"role": "team.platform.jenkins_controller", "path": "tasks/configure.yml"},
        ])

    def test_dynamic_imports_are_inconclusive(self):
        result = self.inspect({
            "playbooks/site.yml": '''- import_playbook: "{{ selected_playbook }}"
- hosts: app
  roles:
    - role: "{{ configured_role }}"
''',
        })
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["jobs"], [])

    def test_skip_requires_all_static_role_references_to_be_in_tagged_plays(self):
        files = {
            "site.yml": "- import_playbook: playbooks/controller.yml\n",
            "playbooks/controller.yml": """- hosts: controller
  tags: [infra, jenkins_setup]
  tasks:
    - import_tasks: tasks/jenkins.yml
""",
            "playbooks/tasks/jenkins.yml": "- include_role:\n    name: jenkins\n",
        }
        verify_jenkins_skip(files.get, "site.yml", "jenkins_setup")
        files["playbooks/controller.yml"] += """- hosts: other
  tasks:
    - import_tasks: tasks/jenkins.yml
"""
        with self.assertRaisesRegex(ValueError, "references outside tagged plays"):
            verify_jenkins_skip(files.get, "site.yml", "jenkins_setup")

    def test_skip_is_blocked_if_playbook_has_unresolved_includes(self):
        files = {"site.yml": """- hosts: controller
  tags: [jenkins_setup]
  roles: [jenkins]
- import_playbook: "{{ extra_playbook }}"
"""}
        with self.assertRaisesRegex(ValueError, "could not be resolved"):
            verify_jenkins_skip(files.get, "site.yml", "jenkins_setup")
