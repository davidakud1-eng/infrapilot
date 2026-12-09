# InfraPilot portfolio demo

The two-project demo shows a developer requesting temporary previews and
ending one while the other stays reachable. The test opens the real running
applications on a disposable kind cluster.

## Record a fresh run

1. Open [GitHub Actions to kind acceptance](https://github.com/davidakud1-eng/infrapilot/actions/workflows/github-kind-acceptance.yml)
   and select **Run workflow** on `main`.
2. Set `app_commit` to `6af0ae36633ee5a45e040fd53cd57d8b520d24d5`.
   Leave `build_run_id` and `workflow_sha` blank, then enable **Record the
   browser demo**.
3. Open the successful run and download **infrapilot-portfolio-demo** under
   **Artifacts**. The ZIP contains `infrapilot-demo.mp4`.

The recording joins short browser clips from the test, skipping build
waits. The workflow records the project picker, both live previews, and
the cleanup result. The acceptance log records the worker restart and HTTP
410 assertions.

## Narration

| Scene | What to say |
|---|---|
| Request | “In InfraPilot I choose an approved project, enter a commit, and queue a temporary preview.” |
| Two live previews | “GitHub Actions built each project. InfraPilot verified the build evidence and deployed the approved image digest with Helm.” |
| End one preview | “I’m ending the DP preview from the same dashboard. InfraPilot removes only the release it owns.” |
| Verify cleanup | “The old DP URL returns HTTP 410. InfraPilot Status still opens on the same cluster.” |

[Passing GitHub Actions run](https://github.com/davidakud1-eng/infrapilot/actions/runs/48402286369)
· [Passing Jenkins run](https://github.com/davidakud1-eng/infrapilot/actions/runs/48341992508)
