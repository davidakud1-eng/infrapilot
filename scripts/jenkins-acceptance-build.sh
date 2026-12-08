#!/usr/bin/env bash
set -euo pipefail
test "$GIT_COMMIT" = "$INFRAPILOT_ACCEPTANCE_COMMIT"
git init source
git -C source fetch --depth=1 https://github.com/davidakud1-eng/dp-mywebapp.git "$GIT_COMMIT"
git -C source checkout --detach FETCH_HEAD
test "$(git -C source rev-parse HEAD)" = "$GIT_COMMIT"
mvn -B -f source/pom.xml verify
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
