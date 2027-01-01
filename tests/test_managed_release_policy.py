import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from infrapilot.bootstrap_vault import (
    PASSWORD_FILE_SETTING, VAULT_PATH, project_vault_config, runner_password_file, stage_bootstrap_vault,
)
from infrapilot.eks import accepted_build
from infrapilot.evidence import evaluate, parse_jenkins_report, record_evidence
from infrapilot.onboarding import OnboardingRequest, render_jenkinsfile
from infrapilot.release_policy import ReleasePolicy

IMAGE_REPO = "docker.io/company/payments-api"
IMAGE = IMAGE_REPO + "@sha256:" + "a" * 64
RUN_ID = str(uuid4())
SETTINGS = {
    "name": "payments-api", "repository": "company/payments-api", "environment": "preview",
    "state_bucket": "example-platform-state", "admin_cidr": "203.0.113.42/32",
    "key_pair": "preview-key", "dockerhub_repository": "company/payments-api", "dockerhub_username": "ci-preview",
}


def report_data(policy):
    return {
        "schema_version": 2, "provider": "jenkins", "build_id": "42", "repository": SETTINGS["repository"],
        "commit": "c" * 40, "run_id": RUN_ID, "release_policy_id": policy.fingerprint, "image": IMAGE,
        "checks": {
            "tests": {"outcome": "pass", "executed": 2},
            "jacoco": {"outcome": "pass", "covered_lines": 8, "missed_lines": 2},
            "image_scan": {"outcome": "pass", "image": IMAGE},
        },
    }


class ManagedReleaseTest(unittest.TestCase):
    def test_worker_uses_reviewed_policy_and_measured_coverage(self):
        policy = ReleasePolicy(sonar=False, snyk=False, minimum_line=80)
        data = report_data(policy)
        report = parse_jenkins_report(data)
        evidence = {"report": data, "provenance": {"source": "jenkins-api"}}
        self.assertEqual(accepted_build(evidence, IMAGE_REPO, approved_policy=policy), report)
        self.assertEqual(evaluate(report)["blockers"]["policy"], "unapproved_or_changed")
        self.assertEqual(evaluate(report, ReleasePolicy())["blockers"]["sonar"], "missing")
        data["checks"]["jacoco"].update(covered_lines=7, missed_lines=3)
        data["checks"]["image_scan"]["image"] = IMAGE_REPO + "@sha256:" + "b" * 64
        data["checks"]["tests"]["executed"] = 0
        self.assertEqual(evaluate(parse_jenkins_report(data), policy)["blockers"], {
            "jacoco": "below_minimum", "image_scan": "digest_mismatch", "tests": "no_tests_executed",
        })

    def test_report_from_another_run_cannot_be_recorded(self):
        policy = ReleasePolicy(sonar=False, snyk=False)
        report = parse_jenkins_report(report_data(policy))
        with patch("infrapilot.evidence.connect") as connect:
            query = connect.return_value.__enter__.return_value.execute
            query.return_value.fetchone.return_value = {
                "request": {"repository": report.repository, "commit": report.commit},
                "plan": {"release_policy": policy.model_dump()},
            }
            with self.assertRaisesRegex(ValueError, "another preview run"):
                record_evidence(uuid4(), report)
            self.assertEqual(query.call_count, 1)

    def test_legacy_report_cannot_satisfy_managed_policy(self):
        policy = ReleasePolicy()
        data = report_data(policy)
        for name in ("run_id", "release_policy_id"):
            del data[name]
        data["schema_version"] = 1
        data["checks"] = {name: {"outcome": "pass"} for name in policy.required_checks}
        data["checks"]["image_scan"]["image"] = IMAGE
        report = parse_jenkins_report(data)
        self.assertTrue(evaluate(report)["eligible"])
        self.assertEqual(evaluate(report, policy)["blockers"], {"policy": "version_mismatch"})

    def test_generated_pipeline_only_archives_measured_evidence_after_selected_checks(self):
        policy = ReleasePolicy(sonar=False, snyk=False, artifactory=True, minimum_line=80)
        request = OnboardingRequest(
            **SETTINGS, release_policy=policy,
            artifactory={"repository_url": "https://artifacts.example.com/maven", "username": "ci"},
            jenkins_bindings={"artifactory": {"credential_id": "maven-ci", "vault_variable": "vault_maven_ci"}},
        )
        script = render_jenkinsfile(request)
        self.assertNotIn("withSonarQubeEnv", script)
        self.assertNotIn("snykSecurity", script)
        self.assertIn("credentialsId: 'maven-ci'", script)
        order = [
            "Compile and test", "Package and verify JaCoCo coverage", "Verify executable JAR",
            "Publish Maven artifact to Artifactory", "Build image", "Scan local Docker image with Trivy",
            "Push candidate image and scan digest", "Archive InfraPilot release evidence",
        ]
        positions = [script.index(f"stage('{stage}')") for stage in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("junit testResults", script)
        self.assertIn("deploy-plugin:3.1.4:deploy-file", script)
        self.assertIn('docker tag "$(cat .infrapilot-release/local-image)"', script)
        self.assertIn("--image-src docker", script)
        self.assertIn("--image-src remote", script)
        for report_path in ("target/site/jacoco/jacoco.xml", ".infrapilot-release/trivy-local.json",
                            ".infrapilot-release/trivy-published.json"):
            self.assertIn(f"archiveArtifacts artifacts: '{report_path}'", script)
        verify = script.split("<<'PY_VERIFY'\n", 1)[1].split("\nPY_VERIFY", 1)[0]
        finish = script.split("<<'PY_RELEASE'\n", 1)[1].split("\nPY_RELEASE", 1)[0]

        with tempfile.TemporaryDirectory() as temporary:
            cwd = Path(temporary)
            tests = cwd / "target/surefire-reports"
            tests.mkdir(parents=True)
            output = cwd / "target/site/jacoco"
            output.mkdir(parents=True)
            evidence = cwd / ".infrapilot-release"
            evidence.mkdir()
            (evidence / "image").write_text(IMAGE, encoding="utf-8")
            coverage = output / "jacoco.xml"
            coverage.write_text('<report><counter type="LINE" covered="8" missed="2"/></report>', encoding="utf-8")
            test_report = tests / "TEST-Payments.xml"
            test_report.write_text('<testsuite tests="2" skipped="2"/>', encoding="utf-8")

            def run(source, **env):
                return subprocess.run(
                    [sys.executable, "-c", source], cwd=cwd, env={**os.environ, **env},
                    check=False, capture_output=True, text=True,
                )

            self.assertIn("execute at least one test", run(verify).stderr)
            test_report.write_text('<testsuite tests="2" skipped="1"/>', encoding="utf-8")
            coverage.write_text('<report><counter type="LINE" covered="7" missed="3"/></report>', encoding="utf-8")
            self.assertIn("below 80%", run(verify).stderr)
            coverage.write_text('<report><counter type="LINE" covered="8" missed="2"/></report>', encoding="utf-8")
            self.assertEqual(run(verify).returncode, 0)
            self.assertIn("Missing passing evidence for artifactory", run(finish).stderr)
            result = run(finish, INFRAPILOT_ARTIFACTORY_PASSED="true", BUILD_NUMBER="42",
                         INFRAPILOT_REQUEST_ID=RUN_ID, INFRAPILOT_COMMIT="c" * 40)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = parse_jenkins_report(json.loads((cwd / "infrapilot-build-report.json").read_bytes()))
            self.assertTrue(evaluate(report, policy)["eligible"])

    @unittest.skipUnless(os.name == "posix", "Protected password file runs on Linux or WSL")
    def test_runner_password_file_must_be_private_and_nonexecutable(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "fixture-password-file"
            path.touch(mode=0o600)
            with patch.dict(os.environ, {PASSWORD_FILE_SETTING: str(path)}):
                self.assertEqual(runner_password_file(required=True), path.resolve())
                for mode in (0o644, 0o700):
                    with self.subTest(mode=mode):
                        path.chmod(mode)
                        with self.assertRaisesRegex(ValueError, "0600 or 0400"):
                            runner_password_file(required=True)


    def test_enabled_gates_use_editable_bindings_and_match_original_order(self):
        request = OnboardingRequest(
            **SETTINGS, sonar_organization="company", sonar_project="company_payments",
            snyk_organization="company", release_policy=ReleasePolicy(),
            jenkins_bindings={
                "snyk": {"installation": "Team Snyk", "credential_id": "team-snyk", "vault_variable": "team_snyk_api_token"},
                "sonar": {"installation": "Team Sonar", "credential_id": "team-sonar", "vault_variable": "team_sonar_token"},
            },
        )
        script = render_jenkinsfile(request)
        order = ("Compile and test", "Snyk dependency scan", "Package and verify JaCoCo coverage",
                 "Verify executable JAR", "SonarCloud quality gate", "Build image")
        positions = [script.index(f"stage('{stage}')") for stage in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("snykTokenId: 'team-snyk'", script)
        self.assertIn("credentialsId: 'team-sonar'", script)
        self.assertNotIn("team_snyk_api_token", script)
        self.assertNotIn("team_sonar_token", script)
        self.assertNotIn("Publish Maven artifact to Artifactory", script)

    @unittest.skipUnless(os.name == "posix", "Vault staging runs on Linux or WSL")
    def test_external_vault_is_checked_and_staged_without_changing_checkout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkout = root / "ansible"
            original = checkout / VAULT_PATH
            original.parent.mkdir(parents=True)
            original.write_bytes(b"original checkout file")
            source = root / "different-name.yaml"
            encrypted = b"$ANSIBLE_VAULT;1.1;AES256\nfixture"
            source.write_bytes(encrypted)
            manifest = root / "project.json"
            manifest.write_text(json.dumps({
                "vault_file": str(source),
                "jenkins_bindings": {"snyk": {"vault_variable": "team_snyk_api_token"}},
            }), encoding="utf-8")
            config = project_vault_config(manifest)
            completed = subprocess.CompletedProcess([], 0, b"team_snyk_api_token: fixture-value")
            with patch("infrapilot.bootstrap_vault.subprocess.run", return_value=completed):
                with stage_bootstrap_vault(checkout, None, **config) as staged:
                    self.assertEqual((staged / VAULT_PATH).read_bytes(), encrypted)
                    self.assertEqual((staged / VAULT_PATH).stat().st_mode & 0o777, 0o600)
                self.assertFalse(staged.exists())
                self.assertEqual(original.read_bytes(), b"original checkout file")
                completed.stdout = b"another_token: fixture-value"
                with self.assertRaisesRegex(ValueError, "Missing or empty Vault variables: team_snyk_api_token"):
                    with stage_bootstrap_vault(checkout, None, **config):
                        self.fail("An incomplete Vault must block bootstrap")
