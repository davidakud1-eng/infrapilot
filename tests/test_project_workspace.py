import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from infrapilot import api, catalog


class ProjectWorkspaceTest(unittest.TestCase):
    def test_root_opens_projects_and_dashboard_keeps_its_route(self):
        with TestClient(api.app) as client:
            root = client.get("/", follow_redirects=False)
            self.assertEqual(root.headers["location"], "/workspace/projects")
            self.assertIn("Saved preview setups", client.get("/workspace/projects").text)
            self.assertIn("Recent runs", client.get("/dashboard").text)
            catalog_entries = client.get("/projects").json()
        default = next(item for item in catalog_entries if item["id"] == catalog.DEFAULT_PROJECT)
        self.assertEqual(default["repository"], catalog.resolve(catalog.DEFAULT_PROJECT)["repository"])
        self.assertIn("jenkins-kind", default["profiles"])

    def test_project_history_filters_before_the_limit(self):
        with TestClient(api.app) as client, patch.object(api, "connect") as connect:
            query = connect.return_value.__enter__.return_value.execute
            query.return_value.fetchall.return_value = []
            response = client.get("/runs", params={"repository": "team/app", "project_id": "different-app", "limit": 3})
        self.assertEqual(response.status_code, 200)
        sql, params = query.call_args.args
        self.assertLess(sql.index("WHERE"), sql.index("LIMIT"))
        self.assertEqual(params, ("team/app", "team/app", "different-app", "different-app",
                                  "different-app", catalog.DEFAULT_PROJECT, None, None, 3))

    def test_run_outside_project_scope_is_not_returned(self):
        identifier = uuid4()
        with TestClient(api.app) as client, patch.object(api, "connect") as connect:
            query = connect.return_value.__enter__.return_value.execute
            query.return_value.fetchone.return_value = None
            response = client.get(f"/runs/{identifier}", params={"repository": "team/app"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(query.call_args.args[1],
                         (identifier, "team/app", "team/app", None, None, None, catalog.DEFAULT_PROJECT, None, None))
