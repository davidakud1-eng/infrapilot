"""Prepare one isolated Jenkins job from an approved onboarding manifest."""

import json
import re
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_PREVIEW_SCRIPT = "Jenkinsfile.infrapilot"
JOB_XML = "roles/jenkins/templates/jobs/pipeline-job.xml.j2"
JOB_TASKS = "roles/jenkins/tasks/jobs.yml"
JOB_DEFAULTS = "roles/jenkins/defaults/main.yml"
CASC_JOBS = "roles/jenkins/templates/casc/50-jobs.yaml.j2"
SCM_TRIGGER = re.compile(
    r"(?s)^[ \t]*<org\.jenkinsci\.plugins\.workflow\.job\.properties\.PipelineTriggersJobProperty>"
    r".*?</org\.jenkinsci\.plugins\.workflow\.job\.properties\.PipelineTriggersJobProperty>\s*\n",
    re.MULTILINE,
)
DESCRIPTION = re.compile(r"(?m)^([ \t]*)<description>[^\r\n]*</description>")


class PreviewJob(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(max_length=180, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
    repository: str = Field(max_length=181, pattern=r"^[A-Za-z0-9_-]+/[A-Za-z0-9][A-Za-z0-9_.-]*$")
    script_path: str = Field(max_length=180, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$")
    ansible_commit: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")

    @property
    def ansible_variables(self):
        return {
            "jenkins_pipeline_jobs": [{
                "name": self.name,
                "repository_url": f"https://github.com/{self.repository}.git",
                "infrapilot_parameters": True,
                "script_path": self.script_path,
            }],
            "jenkins_pipeline_branch": "*/main",
            "jenkins_pipeline_script_path": self.script_path,
            "infrapilot_job_owner": f"InfraPilot preview job for {self.repository} ({self.name})",
        }


def read_preview_job(manifest):
    if manifest is None:
        return None
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Use the downloaded InfraPilot project.json.")
    raw = data.get("preview_job")
    if raw is None:
        return None
    job = PreviewJob.model_validate(raw)
    jenkins = data.get("jenkins") or {}
    ansible = (data.get("platform_sources") or {}).get("ansible") or {}
    if (data.get("existing_pair") or {}).get("managed_jenkins"):
        ansible = {}  # The managed job is generated separately from the pinned playbook.
    if (job.repository, job.name, job.script_path, job.ansible_commit) != (
        data.get("repository"), jenkins.get("job"), jenkins.get("pipeline_path"), ansible.get("commit"),
    ):
        raise ValueError("The preview job does not match the application or Ansible source recorded in project.json.")
    return job


def check_preview_job_source(read, job, *, reused):
    defaults = yaml.safe_load(read(JOB_DEFAULTS))
    existing = defaults.get("jenkins_pipeline_jobs", [])
    if reused and any(row.get("name") == job.name for row in existing):
        raise ValueError(f"Ansible already defines a job named {job.name}. Choose a distinct preview job name.")
    try:
        jobs = read(CASC_JOBS)
    except (KeyError, ValueError):
        jobs = None
    if jobs is not None:
        required = (
            "pipelineJob('{{ item.name }}')", "{{ item.repository_url }}",
            "{{ jenkins_pipeline_branch }}", "{{ jenkins_pipeline_credentials_id }}",
            "{{ item.script_path | default(jenkins_pipeline_script_path) }}",
            "GIT_COMMIT", "INFRAPILOT_RUN_ID",
        )
        if any(value not in jobs for value in required):
            raise ValueError("The selected Ansible role does not use the supported JCasC pipeline job template.")
        return None
    template = read(JOB_XML)
    uses_script_path = "{{ jenkins_pipeline_script_path" in template or "default(jenkins_pipeline_script_path)" in template
    if ("{{ item.name }}" not in template or "{{ item.repository_url }}" not in template
            or "{{ jenkins_pipeline_branch }}" not in template or not uses_script_path
            or not DESCRIPTION.search(template)):
        raise ValueError("The selected Ansible role does not use the supported parameterized Jenkins job template.")
    tasks = yaml.safe_load(read(JOB_TASKS))
    if not isinstance(tasks, list):
        raise ValueError("The selected Ansible role does not define a supported Jenkins job task list.")
    discovery = [
        index for index, task in enumerate(tasks)
        if isinstance(task, dict) and task.get("register") == "jenkins_job_status"
        and task.get("loop") == "{{ jenkins_pipeline_jobs }}" and "ansible.builtin.uri" in task
    ]
    if len(discovery) != 1 or any(not isinstance(task, dict) for task in tasks):
        raise ValueError("The Jenkins job role must check the selected job before trying to create or update it.")
    # The guard must run before either Jenkins job write in the supported role.
    writes = [
        index for index, task in enumerate(tasks)
        if any(endpoint in json.dumps(task) for endpoint in ("/createItem", "/config.xml"))
    ]
    if len(writes) != 2 or any(index <= discovery[0] for index in writes):
        raise ValueError("The selected Ansible role has an unsupported Jenkins job write sequence.")
    return discovery[0]


def read_checkout_file(checkout, path):
    checkout = checkout.resolve()
    file = (checkout / path).resolve()
    if not file.is_relative_to(checkout):
        raise ValueError(f"The Jenkins role file must stay inside the selected checkout: {path}")
    try:
        return file.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"The selected Ansible checkout is missing {path}.") from error


def verify_preview_checkout(checkout, job):
    if job.ansible_commit:
        try:
            head = subprocess.check_output(
                ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True,
                stderr=subprocess.DEVNULL, timeout=10,
            ).strip()
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError("Check out the selected Ansible commit before bootstrapping.") from error
        if head != job.ansible_commit:
            raise ValueError("The Ansible checkout does not match the commit selected in Platform.")
        clean = subprocess.run(
            ["git", "-C", str(checkout), "-c", "core.safecrlf=false", "diff", "--quiet", "--ignore-cr-at-eol",
             "HEAD", "--", "roles/jenkins"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        if clean.returncode:
            raise ValueError("Commit the Jenkins role changes and select the updated Ansible commit in Platform.")
    check_preview_job_source(lambda path: read_checkout_file(checkout, path), job, reused=bool(job.ansible_commit))


def preview_job_vault_variables(checkout, job):
    if job is None or not job.ansible_commit:
        return []
    from infrapilot.jenkins_compatibility import ansible_vault_variables

    return ansible_vault_variables(lambda path: read_checkout_file(checkout, path))


@contextmanager
def stage_preview_job(checkout, job):
    if job is None:
        yield checkout
        return
    verify_preview_checkout(checkout, job)
    try:
        read_checkout_file(checkout, CASC_JOBS)
    except ValueError:
        pass
    else:
        yield checkout
        return
    with TemporaryDirectory(prefix="infrapilot-preview-job-") as tmp:
        working = Path(tmp) / "ansible"
        shutil.copytree(checkout, working, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        def read(path):
            return read_checkout_file(working, path)

        discovery = check_preview_job_source(read, job, reused=bool(job.ansible_commit))
        template = SCM_TRIGGER.sub("", read(JOB_XML))
        template = DESCRIPTION.sub(r'\1<description>{{ infrapilot_job_owner }}</description>', template, count=1)
        (working / JOB_XML).write_text(template, encoding="utf-8")
        tasks = yaml.safe_load(read(JOB_TASKS))
        tasks.insert(discovery + 1, {
            "name": "Keep unrelated Jenkins jobs intact",
            "ansible.builtin.assert": {
                "that": ["existing_job.json.description | default('') == infrapilot_job_owner"],
                "fail_msg": "The preview job name belongs to an existing Jenkins job. Choose a distinct name.",
            },
            "loop": "{{ jenkins_job_status.results }}",
            "loop_control": {"loop_var": "existing_job"},
            "when": "existing_job.status == 200",
        })
        (working / JOB_TASKS).write_text(yaml.safe_dump(tasks, sort_keys=False), encoding="utf-8")
        yield working
