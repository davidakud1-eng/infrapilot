        stage('Publish Maven artifact to Artifactory') {
            steps {
                withCredentials([string(credentialsId: 'artifactory-token', variable: 'ARTIFACTORY_TOKEN')]) {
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
                        mvn -B --settings "$settings" deploy -DskipTests \
                            '-DaltDeploymentRepository=infrapilot-artifacts::@@ARTIFACTORY_URL@@'
                    '''
                }
            }
        }
