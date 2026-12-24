import unittest

from infrapilot.jenkins_compatibility import (
    DEFAULT_SCRIPT, JOB_SCRIPT_OVERRIDE, JOB_XML, ansible_job_path_patch, check_existing_contract,
    existing_pipeline_contract, job_script_path,
)
from infrapilot.jenkins_templates import DEFAULTS, credential_entries
from infrapilot.onboarding import OnboardingRequest

DEFAULT_YAML = '''jenkins_pipeline_script_path: "Jenkinsfile"
jenkins_pipeline_jobs:
  - name: "app"
    repository_url: "https://github.com/team/app.git"
    infrapilot_parameters: true
  - name: "other"
    repository_url: "https://github.com/team/other.git"
'''
PIPELINE = """
pipeline {
    agent { label 'build-agent' }
    environment { DOCKERHUB_REPOSITORY = 'team/app' }
    stages {
        stage('Audit') {
            steps {
                snykSecurity(snykInstallation: 'Security Snyk', snykTokenId: 'security-snyk')
                withSonarQubeEnv('Team Sonar') { echo 'analysis' }
                withCredentials([usernamePassword(
                    credentialsId: 'team-registry', passwordVariable: 'DOCKERHUB_TOKEN'
                )]) { echo 'publish' }
            }
        }
    }
}
"""
BASE = dict(name="app", repository="team/app", environment="preview",
            existing_terraform={"repository": "team/infra", "commit": "a" * 40},
            existing_pipeline_path="Jenkinsfile", dockerhub_username="ci",
            dockerhub_repository="team/app", existing_pipeline_services=["snyk", "sonar"],
            jenkins_bindings={
                "dockerhub": {"credential_id": "team-registry", "vault_variable": "team_registry_secret"},
                "snyk": {"installation": "Security Snyk", "credential_id": "security-snyk", "vault_variable": "team_snyk_secret"},
                "sonar": {"installation": "Team Sonar", "credential_id": "sonarcloud-token", "vault_variable": "team_sonar_secret"},
            })


class JenkinsCompatibilityTest(unittest.TestCase):
    def test_job_override_keeps_the_other_job_on_the_shared_path(self):
        files = {DEFAULTS: DEFAULT_YAML, JOB_XML: f"<scriptPath>{DEFAULT_SCRIPT}</scriptPath>\n"}
        patch = ansible_job_path_patch(files.__getitem__, "app", "ci/Jenkinsfile.infrapilot", "platform")
        self.assertIn("+++ b/platform/" + DEFAULTS, patch)
        self.assertIn('+    script_path: "ci/Jenkinsfile.infrapilot"', patch)
        self.assertIn("+<scriptPath>" + JOB_SCRIPT_OVERRIDE + "</scriptPath>", patch)
        self.assertNotIn('-jenkins_pipeline_script_path:', patch)
        self.assertNotIn('-  - name: "other"', patch)

    def test_job_explicit_path_and_fallback(self):
        config = {"jenkins_pipeline_script_path": "Jenkinsfile",
                  "jenkins_pipeline_jobs": [{"name": "app", "script_path": "Jenkinsfile.infrapilot"}, {"name": "other"}]}
        self.assertEqual(job_script_path(config, "app"), "Jenkinsfile.infrapilot")
        self.assertEqual(job_script_path(config, "other"), "Jenkinsfile")

    def test_existing_pipeline_bindings_use_the_users_vault_names(self):
        request = OnboardingRequest(**BASE)
        check_existing_contract(PIPELINE, request)
        self.assertEqual(existing_pipeline_contract(PIPELINE)["services"], ["sonar", "snyk"])
        self.assertIn("team_snyk_secret", request.vault_variables)
        self.assertIsNone(request.release_policy)
        with self.assertRaisesRegex(ValueError, "publishes to team/app"):
            check_existing_contract(PIPELINE, OnboardingRequest(**(BASE | {"dockerhub_repository": "team/wrong"})))
        with self.assertRaisesRegex(ValueError, "requires snyk credential id different-snyk"):
            check_existing_contract(PIPELINE.replace("security-snyk", "different-snyk"), request)


    def test_credential_entry_checks_type_and_vault_key_independently(self):
        data = '''          - defaultSnykApiToken:
              id: "security-snyk"
              token: {{ team_snyk_secret | to_json }}
'''
        entry = credential_entries(data, {})["security-snyk"]
        self.assertEqual(entry["type"], "defaultSnykApiToken")
        self.assertEqual(entry["variable"], "team_snyk_secret")
