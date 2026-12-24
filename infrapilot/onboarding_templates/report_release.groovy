        stage('Archive InfraPilot release evidence') {
            steps {
                script {
                    if (currentBuild.currentResult != 'SUCCESS') {
                        error('All selected release checks must pass before archiving evidence.')
                    }
                }
                sh '''
                    set -eu
                    python3 - <<'PY_RELEASE'
import json
import os
from pathlib import Path

evidence = Path(".infrapilot-release")
checks = json.loads((evidence / "verify.json").read_text(encoding="utf-8"))
image = (evidence / "image").read_text(encoding="utf-8")
checks["image_scan"] = {"outcome": "pass", "image": image}
for check in @@OPTIONAL_CHECKS@@:
    if os.environ.get(f"INFRAPILOT_{check.upper()}_PASSED") != "true":
        raise SystemExit(f"Missing passing evidence for {check}.")
    checks[check] = {"outcome": "pass"}
report = {
    "schema_version": 2,
    "release_policy_id": "@@POLICY_ID@@",
    "provider": "jenkins",
    "build_id": os.environ["BUILD_NUMBER"],
    "run_id": os.environ["INFRAPILOT_REQUEST_ID"],
    "repository": "@@APP_REPOSITORY@@",
    "commit": os.environ["INFRAPILOT_COMMIT"],
    "image": image,
    "checks": checks,
}
Path("infrapilot-build-report.json").write_text(json.dumps(report), encoding="utf-8")
PY_RELEASE
                '''
                archiveArtifacts artifacts: 'infrapilot-build-report.json', onlyIfSuccessful: true
            }
        }
