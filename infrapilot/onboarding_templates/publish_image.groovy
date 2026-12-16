        stage('Publish Verified InfraPilot Image') {
            steps {
                script {
                    if (currentBuild.currentResult != 'SUCCESS') {
                        error('The InfraPilot build checks must pass before publishing.')
                    }
                }
                withCredentials([
                    usernamePassword(
                        credentialsId: 'dockerhub-credentials',
                        usernameVariable: 'DOCKERHUB_USERNAME',
                        passwordVariable: 'DOCKERHUB_TOKEN'
                    )
                ]) {
                    sh '''
                        set +x
                        set -eu
                        command -v python3 >/dev/null

                        temp_dir=$(mktemp -d)
                        trap 'rm -rf "$temp_dir"' EXIT
                        export DOCKER_CONFIG="$temp_dir/docker"
                        mkdir -p "$DOCKER_CONFIG" "$HOME/trivy-tmp"

                        printf '%s\\n' "$DOCKERHUB_TOKEN" |
                            docker login --username "$DOCKERHUB_USERNAME" --password-stdin
                        image_repository="docker.io/$DOCKERHUB_REPOSITORY"
                        image_tag="$image_repository:infrapilot-$INFRAPILOT_REQUEST_ID"
                        docker tag "infrapilot-app:$BUILD_NUMBER" "$image_tag"
                        docker push "$image_tag" > "$temp_dir/push.log"
                        cat "$temp_dir/push.log"

                        digest=$(awk '$2 == "digest:" && $4 == "size:" { print $3 }' "$temp_dir/push.log")
                        test "${#digest}" -eq 71
                        printf '%s\\n' "$digest" | grep -qxE 'sha256:[0-9a-f]{64}'
                        image="$image_repository@$digest"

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
                    '''
                }
                archiveArtifacts artifacts: 'infrapilot-build-report.json', onlyIfSuccessful: true
            }
        }
