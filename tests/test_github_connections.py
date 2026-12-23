import json
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from infrapilot.github_connections import (
    GitHubSelection, github_environment, public_connections, resolve_connection,
)
from infrapilot.github_onboarding import GitHubResponse, use_connection


class GitHubConnectionsTest(unittest.TestCase):
    def setUp(self):
        config = {
            "personal": {"label": "Personal", "login": "alice"},
            "company": {"label": "Company", "login": "builder", "token_env": "INFRAPILOT_GITHUB_TOKEN_COMPANY"},
        }
        env = patch.dict(os.environ, {
            "INFRAPILOT_GITHUB_CONNECTIONS": json.dumps(config),
            "INFRAPILOT_GITHUB_TOKEN_COMPANY": "company-test",
            "GH_TOKEN": "ambient-test",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)

    @patch("infrapilot.github_connections.subprocess.run")
    def test_resolves_explicit_user_without_ambient_or_other_tokens(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, stdout="local-test\n")
        credential = resolve_connection("personal")
        args = run.call_args.args[0]
        self.assertEqual(args[-2:], ["--user", "alice"])
        self.assertNotIn("GH_TOKEN", run.call_args.kwargs["env"])
        self.assertNotIn("INFRAPILOT_GITHUB_TOKEN_COMPANY", run.call_args.kwargs["env"])
        self.assertEqual(credential.environment["GH_TOKEN"], "local-test")
        self.assertEqual(os.environ["GH_TOKEN"], "ambient-test")
        self.assertNotIn("local-test", repr(credential))
        choices = json.dumps(public_connections())
        self.assertIn("company", choices)
        self.assertNotIn("company-test", choices)
        self.assertNotIn("token_env", choices)

    @patch("infrapilot.github_connections.stored_token", return_value="local-test")
    def test_concurrent_operations_keep_their_own_connections(self, _stored):
        identities = {"local-test": "alice", "company-test": "builder"}

        def get_identity(endpoint):
            self.assertEqual(endpoint, "user")
            return GitHubResponse(200, {"login": identities[github_environment.get()["GH_TOKEN"]]})

        def check(name, login):
            with use_connection(GitHubSelection(name=name, login=login)) as identity:
                return identity["login"], github_environment.get()["GH_TOKEN"]

        with patch("infrapilot.github_onboarding.get_from_github", side_effect=get_identity):
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(check, "personal", "alice")
                second = executor.submit(check, "company", "builder")
                self.assertEqual(first.result(), ("alice", "local-test"))
                self.assertEqual(second.result(), ("builder", "company-test"))
        self.assertIsNone(github_environment.get())

    def test_unavailable_or_changed_connection_does_not_fall_back(self):
        for selection in (None, GitHubSelection(name="host", login="alice")):
            with self.subTest(selection=selection), self.assertRaises(ValueError), use_connection(selection):
                self.fail("The request used an unselected credential.")
        with patch("infrapilot.github_onboarding.get_from_github", return_value=GitHubResponse(200, {"login": "different"})):
            with self.assertRaisesRegex(ValueError, "different account"), use_connection(check_name="company"):
                self.fail("A changed identity was accepted.")
        self.assertIsNone(github_environment.get())
