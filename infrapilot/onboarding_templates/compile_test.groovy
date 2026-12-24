        stage('Compile and test') {
            steps {
                sh '''
                    set -eu
                    rm -rf .infrapilot-release
                    rm -f infrapilot-build-report.json
                    mkdir .infrapilot-release
                    mvn -B clean test
                '''
            }
            post {
                always {
                    junit testResults: 'target/surefire-reports/TEST-*.xml', allowEmptyResults: false
                }
            }
        }
