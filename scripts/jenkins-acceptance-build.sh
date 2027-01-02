#!/usr/bin/env bash
set -euo pipefail
# Jenkins reuses the workspace even when the commit check fails.
rm -f -- infrapilot-build-report.json
test "$GIT_COMMIT" = "$INFRAPILOT_ACCEPTANCE_COMMIT"
git init source
git -C source fetch --depth=1 https://github.com/davidakud1-eng/dp-mywebapp.git "$GIT_COMMIT"
git -C source checkout --detach FETCH_HEAD
test "$(git -C source rev-parse HEAD)" = "$GIT_COMMIT"
verify_java() {
    local attempt log
    log=$(mktemp)
    for attempt in 1 2 3; do
        if mvn -B --no-transfer-progress -f source/pom.xml verify 2>&1 | tee "$log"; then
            rm -f "$log"
            return 0
        fi
        if (( attempt == 3 )) || ! grep -Eq '\[ERROR\].*repo\.maven\.apache\.org.*HTTP Status: 429' "$log"; then
            rm -f "$log"
            return 1
        fi
        printf 'Maven Central rate-limited the build. Retrying in %s seconds.\n' "$((attempt * 20))"
        sleep "$((attempt * 20))"
    done
}
verify_java
test -s source/target/site/jacoco/jacoco.xml

tag="$INFRAPILOT_ACCEPTANCE_IMAGE:$BUILD_NUMBER"
docker build -t "$tag" source
# Confirm the registry is reachable from inside the Jenkins build before publishing.
curl -fsS --max-time 5 "http://${INFRAPILOT_ACCEPTANCE_IMAGE%%/*}/v2/" >/dev/null
docker save -o candidate-image.tar "$tag"
skopeo copy --dest-tls-verify=false --digestfile candidate-image.digest \
    docker-archive:candidate-image.tar "docker://$tag"
digest=$(cat candidate-image.digest)
[[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
image="$INFRAPILOT_ACCEPTANCE_IMAGE@$digest"
trivy image --image-src remote --insecure --exit-code 1 \
    --severity CRITICAL --ignore-unfixed "$image"

python -m infrapilot.cli make-jenkins-report --policy local-jenkins \
    --repository "$INFRAPILOT_JENKINS_REPOSITORY" --commit "$GIT_COMMIT" \
    --build-number "$BUILD_NUMBER" --image "$image" --scanned-image "$image" \
    --check tests=pass --check jacoco=pass --check image_scan=pass \
    > infrapilot-build-report.json
