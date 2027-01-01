        stage('@@IMAGE_STAGE@@') {
            steps {
                script {
                    if (currentBuild.currentResult != 'SUCCESS') {
                        error('The InfraPilot build checks must pass before publishing.')
                    }
                }
                withCredentials([
                    usernamePassword(
                        credentialsId: '@@DOCKER_CREDENTIAL@@',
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
                        docker tag @@IMAGE_TO_PUSH@@ "$image_tag"
                        docker push "$image_tag" > "$temp_dir/push.log"
                        cat "$temp_dir/push.log"

                        digest=$(awk '$2 == "digest:" && $4 == "size:" { print $3 }' "$temp_dir/push.log")
                        test "${#digest}" -eq 71
                        printf '%s\\n' "$digest" | grep -qxE 'sha256:[0-9a-f]{64}'
                        image="$image_repository@$digest"

@@IMAGE_SCAN@@
                    '''
                }
@@ARCHIVE@@
            }
@@SCAN_POST@@        }
