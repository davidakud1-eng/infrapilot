        stage('Verify application') {
            steps {
                sh 'mvn -B clean verify'
                sh 'test -s target/site/jacoco/jacoco.xml'
                snykSecurity(organisation: '@@SNYK_ORGANIZATION@@', projectName: '@@PROJECT@@',
                    severity: 'high', snykInstallation: 'DP-Snyk', snykTokenId: 'snyk-token',
                    failOnError: true, failOnIssues: true, monitorProjectOnBuild: false)
                withSonarQubeEnv('DP-SonarCloud') {
                    sh 'mvn -B sonar:sonar -Dsonar.qualitygate.wait=true -Dsonar.projectKey=@@SONAR_PROJECT@@ -Dsonar.organization=@@SONAR_ORGANIZATION@@'
                }
            }
        }
