                        mvn -B --settings "$settings" org.apache.maven.plugins:maven-deploy-plugin:3.1.4:deploy-file \\
                            "-Dfile=$(cat .infrapilot-release/jar)" -DpomFile=pom.xml \\
                            -DrepositoryId=infrapilot-artifacts '-Durl=@@ARTIFACTORY_URL@@'
