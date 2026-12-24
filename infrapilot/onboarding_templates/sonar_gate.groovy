        stage('SonarCloud quality gate') {
            steps {
                withSonarQubeEnv(installationName: '@@SONAR_INSTALLATION@@', credentialsId: '@@SONAR_CREDENTIAL@@') {
                    sh 'mvn -B sonar:sonar -Dsonar.qualitygate.wait=true -Dsonar.projectKey=@@SONAR_PROJECT@@ -Dsonar.organization=@@SONAR_ORGANIZATION@@'
                }
                script { env.INFRAPILOT_SONAR_PASSED = 'true' }
            }
        }
