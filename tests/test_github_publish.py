import base64
import io
import itertools
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from infrapilot import github_publish as flow
from infrapilot.github_onboarding import GitHubResponse


class FakeGitHub:
    def __init__(self):
        self.ids = itertools.count(1)
        self.trees = {}
        self.commits = {}
        self.repos = {}
        self.pulls = []
        self.writes = []
        self.fail_create_once = False
        self.create_repo("owner/app", "Existing app", {"Jenkinsfile": "original pipeline"}, private=False)

    def sha(self):
        return f"{next(self.ids):040x}"

    def create_commit(self, files, parents, message):
        tree, commit = self.sha(), self.sha()
        self.trees[tree] = files
        self.commits[commit] = {
            "tree": {"sha": tree}, "parents": [{"sha": p} for p in parents], "message": message,
        }
        return commit

    def create_repo(self, name, description, files, private=True):
        head = self.create_commit(files, [], "Initial commit")
        self.repos[name] = {
            "info": {"full_name": name, "description": description, "private": private,
                     "visibility": "private" if private else "public",
                     "default_branch": "main", "permissions": {"push": True}},
            "refs": {"main": head},
        }
        return self.repos[name]["info"]

    def get(self, path):
        return self.request(path)

    def request(self, path, method="GET", payload=None):
        if method != "GET":
            self.writes.append((path, method, payload))
        if path == "user":
            return GitHubResponse(200, {"login": "owner"})
        if path == "users/owner":
            return GitHubResponse(200, {"login": "owner", "type": "User"})
        if path == "user/repos":
            info = self.create_repo("owner/" + payload["name"], payload["description"], {"README.md": "init"})
            if self.fail_create_once:
                self.fail_create_once = False
                return GitHubResponse(503, {})
            return GitHubResponse(201, info)
        base, _, query = path.partition("?")
        _, owner, name, *remaining = base.split("/")
        repo = self.repos.get(f"{owner}/{name}")
        if repo is None:
            return GitHubResponse(404, {})
        tail = "/".join(remaining)
        refs = repo["refs"]
        if not tail:
            return GitHubResponse(200, repo["info"])
        if tail == "branches/main":
            return GitHubResponse(200, {"commit": {"sha": refs["main"]}})
        if tail.startswith("contents/"):
            head = query.split("=")[-1]
            files = self.trees[self.commits[refs.get(head, head)]["tree"]["sha"]]
            name = tail.removeprefix("contents/")
            if name not in files:
                return GitHubResponse(404, {})
            content = files[name].encode()
            return GitHubResponse(200, {
                "sha": flow.blob_sha(content), "encoding": "base64",
                "content": base64.b64encode(content).decode(),
            })
        if tail.startswith("git/ref/heads/"):
            head = refs.get(tail.removeprefix("git/ref/heads/"))
            return GitHubResponse(200, {"object": {"sha": head}}) if head else GitHubResponse(404, {})
        if tail.startswith("git/commits/"):
            return GitHubResponse(200, self.commits[remaining[-1]])
        if tail.startswith("git/trees/"):
            files = self.trees[remaining[-1]]
            return GitHubResponse(200, {"tree": [{"path": name} for name in files]})
        if tail == "git/trees" and method == "POST":
            sha = self.sha()
            files = self.trees.get(payload.get("base_tree"), {}).copy()
            files.update({entry["path"]: entry["content"] for entry in payload["tree"]})
            self.trees[sha] = files
            return GitHubResponse(201, {"sha": sha})
        if tail == "git/commits" and method == "POST":
            sha = self.create_commit(self.trees[payload["tree"]], payload["parents"], payload["message"])
            return GitHubResponse(201, {"sha": sha})
        if tail.startswith("git/refs/heads/") and method == "PATCH":
            self.assert_fast_forward(payload, refs[remaining[-1]])
            refs[remaining[-1]] = payload["sha"]
            return GitHubResponse(200, {})
        if tail == "git/refs" and method == "POST":
            branch = payload["ref"].removeprefix("refs/heads/")
            assert branch not in refs
            refs[branch] = payload["sha"]
            return GitHubResponse(201, {})
        if tail == "pulls":
            if method == "POST":
                assert payload["draft"] is True
                self.pulls.append({"number": 1})
                return GitHubResponse(201, self.pulls[0])
            return GitHubResponse(200, self.pulls.copy())
        if tail.startswith("compare/"):
            _, head = remaining[-1].split("...")
            data = self.trees[self.commits[head]["tree"]["sha"]][flow.PIPELINE_PATH]
            return GitHubResponse(200, {"files": [{
                "filename": flow.PIPELINE_PATH, "status": "added", "sha": flow.blob_sha(data.encode()),
            }]})
        raise AssertionError(f"Unexpected request: {method} {path}")

    def assert_fast_forward(self, payload, before):
        assert payload["force"] is False
        assert self.commits[payload["sha"]]["parents"] == [{"sha": before}]


def fixture_bundle():
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("app/Jenkinsfile", "new preview pipeline\n")
        archive.writestr("terraform/outputs.tf", 'output "infrapilot_bootstrap" { value = {} }')
        archive.writestr("ansible/roles/jenkins/defaults/main.yml", 'jenkins_pipeline_script_path: "Jenkinsfile"')
        archive.writestr("README.md", "Example")
        archive.writestr("project.json", "{}")
    return output.getvalue()


class GitHubPublishTest(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        for name, replacement in (
            ("get_from_github", self.github.get),
            ("request_github", self.github.request),
            ("bundle", lambda request: fixture_bundle()),
        ):
            mock = patch.object(flow, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)
        self.inputs = {
            "github_owner": "owner",
            "settings": {
                "name": "payments-api", "repository": "owner/app", "environment": "preview",
                "state_bucket": "onboarding-state", "admin_cidr": "203.0.113.42/32", "key_pair": "preview",
                "dockerhub_repository": "owner/app", "dockerhub_username": "owner",
                "sonar_project": "owner_app", "sonar_organization": "owner", "snyk_organization": "owner",
            },
        }

    def prepare(self):
        return flow.prepare(flow.PublishRequest.model_validate(self.inputs))

    def confirm(self, plan):
        return flow.publish(flow.ConfirmedPublish.model_validate({**self.inputs, "approval": plan["approval"]}))

    def test_reused_pipeline_can_publish_platform_repositories_without_app_push_access(self):
        path = "ci/Jenkinsfile"
        metadata = self.github.create_repo("owner/app", "Existing app", {path: """
            parameters {
                string(name: 'GIT_COMMIT')
                string(name: 'INFRAPILOT_RUN_ID')
            }
            archiveArtifacts(
                artifacts: 'infrapilot-build-report.json'
            )
        """})
        metadata["permissions"]["push"] = False
        self.inputs["settings"]["existing_pipeline_path"] = path
        plan = self.prepare()
        self.assertEqual(plan["pipeline_path"], path)
        self.assertFalse(plan["creates_pull_request"])
        self.assertEqual(plan["diff"], "")
        self.assertEqual(self.github.writes, [])
        result = self.confirm(plan)
        self.assertEqual(len(result["repositories"]), 2)
        self.assertIsNone(result["pull_request"])
        self.assertTrue(all(not endpoint.startswith("repos/owner/app/") for endpoint, _, _ in self.github.writes))

    def test_confirmed_publish_preserves_main_and_can_be_retried(self):
        initial = self.github.repos["owner/app"]["refs"]["main"]
        plan = self.prepare()
        self.assertEqual(self.github.writes, [])
        self.assertIn(f"+++ b/{flow.PIPELINE_PATH}", plan["diff"])
        self.assertEqual(plan["app_visibility"], "public")
        result = self.confirm(plan)
        self.assertEqual(result["pull_request"], "https://github.com/owner/app/pull/1")
        self.assertEqual(len(result["repositories"]), 2)
        self.assertEqual(self.github.repos["owner/app"]["refs"]["main"], initial)
        configs = self.github.repos["owner/payments-api-ansible"]
        files = self.github.trees[self.github.commits[configs["refs"]["main"]]["tree"]["sha"]]
        self.assertIn(f'jenkins_pipeline_script_path: "{flow.PIPELINE_PATH}"', files["roles/jenkins/defaults/main.yml"])
        written = self.github.writes.copy()
        repeat_plan = self.prepare()
        self.assertEqual(repeat_plan["existing_repositories"], ["owner/payments-api-infra", "owner/payments-api-ansible"])
        repeated = self.confirm(repeat_plan)
        self.assertEqual(repeated["repositories"], result["repositories"])
        self.assertEqual(repeated["pull_request"], result["pull_request"])
        self.assertEqual(repeated["reused_repositories"], result["repositories"])
        self.assertTrue(repeated["reused_pull_request"])
        self.assertEqual(self.github.writes, written)

    def test_partial_repository_creation_is_resumed_without_duplicate(self):
        plan = self.prepare()
        self.github.fail_create_once = True
        with self.assertRaisesRegex(ValueError, "Could not create private repository"):
            self.confirm(plan)
        self.assertEqual(self.confirm(plan)["pull_request"], "https://github.com/owner/app/pull/1")
        creates = [body["name"] for url, method, body in self.github.writes if url == "user/repos"]
        self.assertEqual(creates, ["payments-api-infra", "payments-api-ansible"])

    def test_changed_inputs_and_changed_app_visibility_block_writes(self):
        plan = self.prepare()
        self.inputs["settings"]["duration"] = 8
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            self.confirm(plan)
        self.inputs["settings"].pop("duration")
        self.github.repos["owner/app"]["info"]["visibility"] = "private"
        with self.assertRaisesRegex(ValueError, "visibility changed"):
            self.confirm(plan)
        self.assertEqual(self.github.writes, [])

    def test_approval_cannot_change_connection_with_the_same_github_login(self):
        self.inputs["settings"]["github_connection"] = {"name": "preview", "login": "owner"}
        plan = self.prepare()
        self.inputs["settings"]["github_connection"] = {"name": "another", "login": "owner"}
        with self.assertRaisesRegex(ValueError, "expired or its inputs changed"):
            self.confirm(plan)
        self.assertEqual(self.github.writes, [])

    def test_unrelated_existing_name_blocks_before_any_writes(self):
        plan = self.prepare()
        self.github.create_repo("owner/payments-api-ansible", "Unrelated project", {"README.md": "existing"})
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.confirm(plan)
        self.assertEqual(self.github.writes, [])
