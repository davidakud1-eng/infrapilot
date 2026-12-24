        stage('Snyk dependency scan') {
            steps {
                snykSecurity(organisation: '@@SNYK_ORGANIZATION@@', projectName: '@@SNYK_PROJECT@@',
                    severity: '@@SNYK_SEVERITY@@', snykInstallation: '@@SNYK_INSTALLATION@@', snykTokenId: '@@SNYK_CREDENTIAL@@',
                    failOnError: true, failOnIssues: true, monitorProjectOnBuild: @@SNYK_MONITOR@@)
                script { env.INFRAPILOT_SNYK_PASSED = 'true' }
            }
        }
