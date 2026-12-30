import io
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import yaml

from infrapilot.onboarding import OnboardingRequest, bundle
from infrapilot.preview_job import CASC_JOBS, JOB_DEFAULTS, JOB_TASKS, JOB_XML, PreviewJob, read_preview_job, stage_preview_job


class DedicatedPreviewJobTest(unittest.TestCase):
    def setUp(self):
        self.job = PreviewJob(name="infrapilot-app-preview", repository="company/app",
                              script_path="ci/Jenkinsfile.infrapilot")
        self.defaults = ("jenkins_pipeline_script_path: Jenkinsfile\njenkins_pipeline_jobs:\n"
                         "  - name: regular\n    repository_url: https://github.com/company/app.git\n")
        self.template = """<flow-definition>
    <description>Job for {{ item.name }}</description>
    <properties>
      <org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>
        <triggers/>
      </org.jenkinsci.plugins.workflow.job.properties.PipelineTriggersJobProperty>
    </properties>
    <url>{{ item.repository_url }}</url>
    <name>{{ jenkins_pipeline_branch }}</name>
    <scriptPath>{{ jenkins_pipeline_script_path }}</scriptPath>
</flow-definition>
"""
        self.tasks = """
- name: Read jobs
  ansible.builtin.uri: {url: test}
  register: jenkins_job_status
  loop: "{{ jenkins_pipeline_jobs }}"
- name: Create jobs
  ansible.builtin.command: curl http://localhost/createItem
- name: Update jobs
  ansible.builtin.command: curl http://localhost/config.xml
"""
        self.files = {JOB_DEFAULTS: self.defaults, JOB_XML: self.template, JOB_TASKS: self.tasks}

    def test_private_working_job_keeps_source_files_and_regular_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            for filename, text in self.files.items():
                path = source / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            with stage_preview_job(source, self.job) as working:
                self.assertNotEqual(working, source)
                self.assertEqual((working / JOB_DEFAULTS).read_text(), self.defaults)
                job_xml = (working / JOB_XML).read_text()
                self.assertIn("{{ infrapilot_job_owner }}", job_xml)
                self.assertNotIn("<triggers", job_xml)
                tasks = yaml.safe_load((working / JOB_TASKS).read_text())
                self.assertEqual(tasks[1]["when"], "existing_job.status == 200")
                self.assertIn("infrapilot_job_owner", tasks[1]["ansible.builtin.assert"]["that"][0])
                self.assertEqual([job["name"] for job in self.job.ansible_variables["jenkins_pipeline_jobs"]],
                                 ["infrapilot-app-preview"])
            self.assertFalse(working.exists())
            self.assertEqual((source / JOB_XML).read_text(), self.template)
            self.assertEqual((source / JOB_TASKS).read_text(), self.tasks)

    def test_jcasc_managed_jobs_need_no_private_xml_patch(self):
        from infrapilot.preview_job import check_preview_job_source

        casc = (
            "jobs:\n  - script: |\n"
            "      pipelineJob('{{ item.name }}') {\n"
            "        description('{{ item.repository_url }}')\n"
            "        parameters { stringParam('GIT_COMMIT', '', '') stringParam('INFRAPILOT_RUN_ID', '', '') }\n"
            "        definition { cpsScm { scm { git { remote { url('{{ item.repository_url }}') "
            "credentials('{{ jenkins_pipeline_credentials_id }}') } branches('{{ jenkins_pipeline_branch }}') } } "
            "scriptPath('{{ item.script_path | default(jenkins_pipeline_script_path) }}') } }\n"
            "      }\n"
        )
        files = {JOB_DEFAULTS: self.defaults, CASC_JOBS: casc}
        self.assertIsNone(check_preview_job_source(files.__getitem__, self.job, reused=False))
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            for filename, text in files.items():
                path = source / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            with stage_preview_job(source, self.job) as working:
                self.assertEqual(working, source)
                self.assertEqual((working / CASC_JOBS).read_text(), casc)

    def test_manifest_and_bundle_share_the_generated_script_path(self):
        request = OnboardingRequest(
            name="app", environment="preview", repository="company/app", dedicated_preview_job=True,
            existing_terraform={"repository": "company/infra", "commit": "a" * 40},
            existing_ansible={"repository": "company/config", "commit": "b" * 40},
            generated_pipeline_path="ci/Jenkinsfile.infrapilot", dockerhub_repository="company/app",
            release_policy={"sonar": False, "snyk": False},
        )
        with ZipFile(io.BytesIO(bundle(request))) as archive:
            self.assertIn("app/ci/Jenkinsfile.infrapilot", archive.namelist())
            manifest = archive.read("project.json")
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "project.json"
            config.write_bytes(manifest)
            saved = read_preview_job(config)
            self.assertEqual(saved.name, "infrapilot-app-preview")
            self.assertEqual(saved.script_path, "ci/Jenkinsfile.infrapilot")
            self.assertEqual(saved.ansible_commit, "b" * 40)
            data = json.loads(manifest)
            data["jenkins"]["pipeline_path"] = "Jenkinsfile"
            config.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "does not match"):
                read_preview_job(config)

    def test_reused_ansible_cannot_replace_a_named_existing_job(self):
        from infrapilot.preview_job import check_preview_job_source

        with self.assertRaisesRegex(ValueError, "already defines"):
            check_preview_job_source(self.files.__getitem__, self.job.model_copy(update={"name": "regular"}), reused=True)
