        stage('Package and verify JaCoCo coverage') {
            steps {
                sh '''
                    set -eu
                    mvn -B verify -DskipTests
                    python3 - <<'PY_VERIFY'
import json
from pathlib import Path
from xml.etree import ElementTree

target = Path("target")
executed = 0
for report in (target / "surefire-reports").glob("TEST-*.xml"):
    suite = ElementTree.parse(report).getroot()
    if suite.tag != "testsuite" or any(int(suite.get(key, "0")) for key in ("errors", "failures")):
        raise SystemExit("A Maven test report is invalid or contains failures.")
    ran = int(suite.attrib["tests"]) - int(suite.get("skipped", "0"))
    if ran < 0:
        raise SystemExit("A Maven test report contains inconsistent counts.")
    executed += ran
if not executed:
    raise SystemExit("Maven verification must execute at least one test.")

report = ElementTree.parse(target / "site/jacoco/jacoco.xml").getroot()
if report.tag != "report":
    raise SystemExit("Expected a JaCoCo XML report.")
coverage = {"outcome": "pass"}
for counter, metric, minimum in (
    ("LINE", "lines", @@MINIMUM_LINE@@),
    ("BRANCH", "branches", @@MINIMUM_BRANCH@@),
):
    measured = report.find(f"counter[@type='{counter}']")
    if measured is None and counter == "BRANCH" and minimum is None:
        continue
    if measured is None:
        raise SystemExit(f"JaCoCo did not report {metric} coverage.")
    covered, missed = (int(measured.attrib[key]) for key in ("covered", "missed"))
    if covered < 0 or missed < 0 or not covered + missed:
        raise SystemExit(f"JaCoCo did not measure any {metric}.")
    if minimum is not None and covered * 100 < minimum * (covered + missed):
        raise SystemExit(f"JaCoCo {metric} coverage is below {minimum}%.")
    coverage[f"covered_{metric}"] = covered
    coverage[f"missed_{metric}"] = missed
checks = {"tests": {"outcome": "pass", "executed": executed}, "jacoco": coverage}
Path(".infrapilot-release/verify.json").write_text(json.dumps(checks), encoding="utf-8")
PY_VERIFY
                '''
            }
            post {
                always {
                    archiveArtifacts artifacts: 'target/site/jacoco/jacoco.xml', allowEmptyArchive: true, followSymlinks: false
                }
            }
        }
