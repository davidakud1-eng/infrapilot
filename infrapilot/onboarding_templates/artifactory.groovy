        stage('Publish Maven artifact to Artifactory') {
            steps {
                withCredentials([string(credentialsId: '@@ARTIFACTORY_CREDENTIAL@@', variable: 'ARTIFACTORY_TOKEN')]) {
                    sh '''
                        set +x
                        set -eu
                        settings=$(mktemp)
                        trap 'rm -f "$settings"' EXIT
                        cat > "$settings" <<'MAVEN_SETTINGS'
<settings>
  <servers>
    <server>
      <id>infrapilot-artifacts</id>
      <username>@@ARTIFACTORY_USER@@</username>
      <password>${env.ARTIFACTORY_TOKEN}</password>
    </server>
  </servers>
</settings>
MAVEN_SETTINGS
@@MAVEN_DEPLOY@@
                    '''
                }
@@ARTIFACTORY_RESULT@@            }
        }
