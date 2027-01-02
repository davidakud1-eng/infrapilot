import hudson.model.FreeStyleProject
import hudson.model.ParametersDefinitionProperty
import hudson.model.StringParameterDefinition
import hudson.security.FullControlOnceLoggedInAuthorizationStrategy
import hudson.security.HudsonPrivateSecurityRealm
import hudson.tasks.ArtifactArchiver
import hudson.tasks.Shell
import jenkins.model.Jenkins
import jenkins.model.JenkinsLocationConfiguration
import jenkins.security.ApiTokenProperty

def server = Jenkins.get()
def realm = new HudsonPrivateSecurityRealm(false)
def user = realm.createAccount('infrapilot', UUID.randomUUID().toString())
server.setSecurityRealm(realm)
def auth = new FullControlOnceLoggedInAuthorizationStrategy()
auth.setAllowAnonymousRead(false)
server.setAuthorizationStrategy(auth)
JenkinsLocationConfiguration.get().setUrl(System.getenv('INFRAPILOT_JENKINS_URL') + '/')
def job = server.createProject(FreeStyleProject, 'preview-build')
job.addProperty(new ParametersDefinitionProperty(
    new StringParameterDefinition('GIT_COMMIT', ''),
    new StringParameterDefinition('INFRAPILOT_RUN_ID', '')
))
job.buildersList.add(new Shell('bash "$INFRAPILOT_JENKINS_BUILD_SCRIPT"'))
def reports = new ArtifactArchiver('infrapilot-build-report.json')
reports.setOnlyIfSuccessful(true)
job.publishersList.add(reports)
job.save()
server.save()
def token = user.getProperty(ApiTokenProperty).generateNewToken('acceptance')
user.save()
new File(System.getenv('JENKINS_HOME'), 'acceptance-token').text = token.plainValue
