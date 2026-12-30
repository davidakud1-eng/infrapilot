import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from infrapilot.jenkins_flow import advance_jenkins


class JenkinsFlowTokenFileTest(unittest.TestCase):
    def test_same_token_file_reaches_submission_polling_and_evidence_download(self):
        run_id = "preview-request"
        token_file = Path("jenkins-api-token")
        settings = ("https://jenkins.example.test", "https://jenkins.example.test/job/preview", "bot-auth")
        database = MagicMock()
        execute = database.__enter__.return_value.execute
        submit = {"status": "queued", "build_number": None, "build_result": None}
        execute.side_effect = [
            MagicMock(**{"fetchone.return_value": row}) for row in (None, None, None, submit)
        ]
        with patch("infrapilot.jenkins_flow.connect", return_value=database), \
             patch("infrapilot.jenkins_flow.start_jenkins", return_value={"queue_url": "queue"}) as start, \
             patch("infrapilot.jenkins_flow.sync_jenkins", return_value=("assigned", 7)) as sync, \
             patch("infrapilot.jenkins_flow.run_settings", return_value=settings) as resolve, \
             patch("infrapilot.jenkins_flow.fetch_build_report", return_value=(object(), {})) as report, \
             patch("infrapilot.jenkins_flow.record_evidence", return_value={
                 "decision": {"eligible": True}, "report": {"build_id": "7"},
             }):
            self.assertEqual(advance_jenkins(run_id, token_file=token_file)["stage"], "queued")
            self.assertEqual(advance_jenkins(run_id, token_file=token_file)["stage"], "eligible")
        start.assert_called_once_with(run_id, token_file=token_file)
        sync.assert_called_once_with(run_id, token_file=token_file)
        resolve.assert_called_once_with(run_id, token_file=token_file)
        report.assert_called_once_with(7, settings=settings)
