// Insert in an InfraPilot-specific build job after the required checks.
// Install the reviewed InfraPilot package on the trusted build agent first.
// Populate these variables from the actual stage results and registry digest.
stage('Archive InfraPilot Evidence') {
    steps {
        sh '''
            set -eu
            : "${INFRAPILOT_REPOSITORY:?Set the approved OWNER/REPO}"
            : "${PUBLISHED_IMAGE:?Set the published digest reference}"
            : "${SCANNED_IMAGE:?Set the digest reference Trivy scanned}"
            : "${TESTS_OUTCOME:?Capture the test outcome}"
            : "${JACOCO_OUTCOME:?Capture the JaCoCo outcome}"
            : "${SONAR_OUTCOME:?Capture the Sonar quality gate result}"
            : "${SNYK_OUTCOME:?Capture the Snyk outcome}"
            : "${IMAGE_SCAN_OUTCOME:?Capture the image scan outcome}"

            git_commit=$(git rev-parse HEAD)
            infrapilot make-jenkins-report \
                --repository "$INFRAPILOT_REPOSITORY" \
                --commit "$git_commit" \
                --build-number "$BUILD_NUMBER" \
                --image "$PUBLISHED_IMAGE" \
                --scanned-image "$SCANNED_IMAGE" \
                --check "tests=$TESTS_OUTCOME" \
                --check "jacoco=$JACOCO_OUTCOME" \
                --check "sonar=$SONAR_OUTCOME" \
                --check "snyk=$SNYK_OUTCOME" \
                --check "image_scan=$IMAGE_SCAN_OUTCOME" \
                > infrapilot-build-report.json
        '''
        archiveArtifacts artifacts: 'infrapilot-build-report.json', allowEmptyArchive: false
    }
}
