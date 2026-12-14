pipeline {
    agent { label 'build-agent' }

    options {
        disableConcurrentBuilds()
        timestamps()
    }

    parameters {
        string(name: 'GIT_COMMIT', defaultValue: '', description: 'Exact app commit for an InfraPilot preview.')
        string(name: 'INFRAPILOT_RUN_ID', defaultValue: '', description: 'InfraPilot preview request UUID.')
        booleanParam(name: 'EKS_RUNTIME_ENABLED', defaultValue: false, description: 'InfraPilot manages deployment.')
    }

    environment {
        DOCKERHUB_REPOSITORY = '@@IMAGE_REPOSITORY@@'
    }

    stages {
        stage('Check out requested commit') {
            steps {
                script {
                    String commit = params.GIT_COMMIT
                    String runId = params.INFRAPILOT_RUN_ID
                    if (params.EKS_RUNTIME_ENABLED || !(commit ==~ /[0-9a-f]{40}/) ||
                        !(runId ==~ /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/)) {
                        error('Provide an InfraPilot run UUID and full commit SHA with Jenkins deployment disabled.')
                    }
                    env.INFRAPILOT_COMMIT = commit
                    env.INFRAPILOT_REQUEST_ID = runId
                }
                sh '''
                    git merge-base --is-ancestor "$INFRAPILOT_COMMIT" HEAD
                    git checkout --force --detach "$INFRAPILOT_COMMIT"
                    git clean -ffdx
                    test "$(git rev-parse HEAD)" = "$INFRAPILOT_COMMIT"
                '''
            }
        }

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

        stage('Build image') {
            steps {
                sh 'docker build --tag "infrapilot-app:$BUILD_NUMBER" .'
            }
        }

@@ARTIFACTORY_STAGE@@
@@PUBLISH_IMAGE@@
    }
}
