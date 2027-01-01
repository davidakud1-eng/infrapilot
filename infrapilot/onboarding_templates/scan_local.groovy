        stage('Scan local Docker image with Trivy') {
            steps {
                sh '''
                        set -eu
                        temp_dir=$(mktemp -d)
                        trap 'rm -rf "$temp_dir"' EXIT
                        mkdir -p "$HOME/trivy-tmp"
                        image=$(docker image inspect --format '{{.Id}}' "infrapilot-app:$BUILD_NUMBER")
                        printf '%s\\n' "$image" | grep -qxE 'sha256:[0-9a-f]{64}'
@@TRIVY_COMMAND@@
                        test -s "$temp_dir/trivy.json"
                        printf '%s' "$image" > .infrapilot-release/local-image
                '''
            }
            post {
                always {
                    archiveArtifacts artifacts: '.infrapilot-release/trivy-local.json', allowEmptyArchive: true, followSymlinks: false
                }
            }
        }
