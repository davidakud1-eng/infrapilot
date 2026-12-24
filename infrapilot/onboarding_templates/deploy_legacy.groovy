                        mvn -B --settings "$settings" deploy -DskipTests \
                            '-DaltDeploymentRepository=infrapilot-artifacts::@@ARTIFACTORY_URL@@'
