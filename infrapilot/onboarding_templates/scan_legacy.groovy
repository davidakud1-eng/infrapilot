                        TMPDIR="$HOME/trivy-tmp" trivy image --image-src remote \
                            --severity HIGH,CRITICAL --exit-code 1 --ignore-unfixed "$image"

                        python3 - "$image" <<'PY_REPORT'
import json
import os
import sys

image = sys.argv[1]
report = {
    "schema_version": 1,
    "provider": "jenkins",
    "build_id": os.environ["BUILD_NUMBER"],
    "repository": "@@APP_REPOSITORY@@",
    "commit": os.environ["INFRAPILOT_COMMIT"],
    "image": image,
    "checks": {name: {"outcome": "pass"} for name in ("tests", "jacoco", "sonar", "snyk")},
}
report["checks"]["image_scan"] = {"outcome": "pass", "image": image}
with open("infrapilot-build-report.json", "w", encoding="utf-8") as output:
    json.dump(report, output)
PY_REPORT
