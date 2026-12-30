# How InfraPilot works so far

## 1. Submit and plan

`cli.py` turns a terminal command into an HTTP request. `api.py` checks
the repository, commit and duration formats. PostgreSQL stores the request
and its idempotency key. A repeated key with the same inputs returns the
same run ID. The worker locks one queued row, writes a draft plan and
commits the change. Restarting the API leaves the plan in PostgreSQL.

## 2. Check the release gate

The local operator chooses a simulated result when starting the worker.
The worker records it in the plan as pass, fail, or unavailable. The
deployment command reads that saved result before contacting Kubernetes.
A failed, unavailable, or missing result stops the command. A passing
result allows it to continue. Real CI evidence will replace the simulation
when the build integration is added.

## 3. Deploy and verify

`preview.py` takes a planned run and records a deployment attempt with
the context, cluster identity, namespace and release name. It passes the
run ID to Helm as an ownership value. The bundled chart starts an NGINX
sample and creates a Service. InfraPilot waits for the Deployment to roll
out and checks that the Service returns the run-specific page. PostgreSQL
records the outcome. The duration starts when the preview is marked ready.

## 4. Expire and clean up

The worker only looks for expired previews when an operator supplies
`--cleanup-context`. `cleanup.py` selects ready previews whose expiry has
passed. A PostgreSQL session lock gives one connected worker responsibility
for a run. Before uninstalling, the worker compares the recorded cluster
identity and checks the Helm release's ownership value. Afterward it
checks that the sample Deployment, Service, and ConfigMap are gone.

If the release is already gone, the verification still runs. A missing
cluster, ownership mismatch or remaining resource leaves a visible
cleanup failure. The worker can retry after one minute. If it is
interrupted, a later worker can recheck the recorded release and resources.

## 5. Read status

The top-level `status` follows planning. `deployment.status` follows
the application rollout. `deployment.expires_at` and
`deployment.cleanup_status` follow expiry and removal. Keeping these
separate lets the API show that a deployment succeeded and was later removed.

Earlier releases lack ownership and expiry data. Failed or interrupted
deployments still need operator inspection. The cleanup scope is the
three objects in the sample chart and its Helm release. The namespace
is shared and kept for later previews.

## 6. Recover after an interruption

The deploy command holds a database session lock and commits the deployment
record before calling Helm. If the process stops, the session ends and the
record survives. The recovery command takes the same lock and checks the
saved target plus the release status and ownership. If rollout and HTTP
verification pass, it can mark the original run ready and start its expiry
clock. If it cannot verify the outcome, it records `needs_review` inside
the deployment result and leaves the attempt available for reinspection.

## 7. How we test the complete local workflow

`scripts/accept-kind.sh` creates a cluster and database dedicated to a test run,
then starts the API and invokes `scripts/check_preview.py`. The Python script
uses the CLI to submit and plan real runs. Its one injected fault is an
interruption just after a real Helm install returns. Recovery must find and
verify that existing release. Finally the test advances one expiry and checks
that the worker removes that release while another preview still responds.

## 8. Run the same check in GitHub Actions

`.github/workflows/local-acceptance.yml` runs on pull requests and can be
started manually. It uses a hosted Ubuntu runner, installs InfraPilot in a
Python virtual environment, and records the runner's tool versions. The job
invokes the same shell script used for local acceptance. The test's exit
status determines whether the job passes, and GitHub retains the combined
test log for inspection. The workflow uses a disposable local cluster and
database and needs no AWS credentials.

## 9. Check permissions before targeting EKS

The operator selects a kubeconfig context and namespace explicitly. InfraPilot
runs Kubernetes authorization reviews for the operations needed by the current
sample chart. It checks Helm's release storage, creation and removal of chart
objects, and the watches and Service proxy access used for verification.
Kubernetes evaluates the checks as the caller configured in kubeconfig.
InfraPilot prints each result so the operator can distinguish missing access
from a cluster connection or authentication error.

## 10. Connect a build to the deployment request

`evidence.py` parses a structured JSON report. It checks the repository and
commit against the run before writing anything. The proposed Java release
profile requires test, JaCoCo, Sonar, Snyk and image-scan outcomes. The scan
must refer to the same digest-pinned image listed in the build result.
PostgreSQL stores the report and the decision together. Resubmitting identical
evidence is safe. A different report needs a separate run, which keeps the
first decision auditable.

A report is imported by an operator at this stage. Calling the decision
`eligible` means it meets these checks. A later provider adapter will verify
that the actual CI service produced the evidence before enabling deployment.

## 11. Read build evidence from Jenkins

The operator selects a numbered build within the configured Jenkins job.
`jenkins.py` reads the build's API metadata using a Jenkins API token.
The token may come from `INFRAPILOT_JENKINS_TOKEN` or a protected
`INFRAPILOT_JENKINS_TOKEN_FILE` generated by bootstrap.
It checks that the build completed successfully and archived the named
report, then fetches the report from that same build. The adapter
requires HTTPS and refuses redirects so the credential stays on the
configured endpoint. The report must name Jenkins and match the
selected build number. The evidence module then checks the requested
repository, commit, required checks, and image digest before recording
the result and its Jenkins build URL.

## 12. Produce the same evidence Jenkins will serve

Jenkins checks out the application and runs the required stages. A final
stage sends the checkout commit, build number, check results and digest
references to `make-jenkins-report`. The producer uses the same schema and
release policy as the importer. This catches missing checks and cases where a
pipeline reports a scan for a different image. The stage archives that JSON
under the filename the importer already knows. A failed producer command
stops the stage before Jenkins archives a report.

## 13. Hand the Jenkins image to Helm

`eks.py` checks whether the saved report came through the Jenkins adapter
and still meets the release policy. The operator supplies an approved
image repository and an existing cluster context and namespace. InfraPilot
uses the digest from the report, records the target, and runs Helm against
that namespace. It waits for rollout, checks the live Deployment template
references the approved image, and asks the application for its health
status. The bundled Java chart uses the app's existing Actuator health path.


## 14. Expire an EKS preview safely

Before Helm installs, InfraPilot records the UID of the pre-created
namespace. That UID lets the cleanup worker distinguish the original
namespace from a replacement using the same name. The worker must be
explicitly configured for both the context and namespace. It selects
expired EKS releases, checks the namespace UID and the Helm ownership value,
then uninstalls the matching release and verifies its Deployment and Service
are gone. It keeps the shared namespace. Previous releases without a
recorded expiry still need manual inspection.

## 15. Recover an interrupted EKS release

`recover-eks` takes the same PostgreSQL lock as EKS deployment, so it can
inspect an interrupted run once the original process releases its lock.
It reads the recorded context, namespace UID, Helm release and approved
image. It checks Helm status and ownership before running the same
rollout, image and health checks used by the original deploy command.
If all pass, it marks the original run ready and starts its expiry. If a
check cannot establish what happened, it records the stage and reason
for review. The command performs no new install or cleanup.

## 16. Queue a Jenkins build

The operator starts a build for a planned run. InfraPilot checks that the
requested repository matches the dedicated job, then saves a submission
intent before making the Jenkins API call. The job receives the exact
commit plus the InfraPilot run ID. A successful response stores the queue
URL, and repeating the same command returns the existing receipt. If the
call times out, Jenkins may already have queued it. The saved intent
blocks a second submission while the operator checks what happened.

## 17. Follow a Jenkins queue receipt to a build

`sync-jenkins-build` reads the saved queue item from the same configured
controller and checks the returned queue ID. It records waiting or cancelled
status, or saves the assigned build number once Jenkins links it to the
configured job. Terminal results are kept so later status checks can use
them even if Jenkins drops the queue item. For builds submitted through
InfraPilot, the evidence command uses that recorded build number. A
manually supplied number must match the recorded assignment.

## 18. Advance the Jenkins workflow from the saved run

`advance-jenkins` reads the submission and evidence records first. On a
new run it calls the same guarded submission function. On a queued run
it uses its saved receipt and checks the assigned build. A running build
simply returns `building`. A failed build's Jenkins result is saved so
later checks can report it from PostgreSQL. A successful build goes
through report validation and records its release decision. The command
stops at that decision. EKS deployment still needs a separate command
with the approved cluster, namespace, and image repository.

## 19. Run real Jenkins and Kubernetes on one runner

The manual Jenkins-to-kind workflow brings up the existing disposable
API, database and kind cluster, then adds a registry and Jenkins server.
`start-acceptance-jenkins.sh` configures the registry mirror inside kind,
sets up a short-lived TLS certificate, and starts Jenkins. The Groovy
bootstrap creates one authenticated build job for the pinned Java commit.
The job builds the JAR and container, runs the required checks, and
archives an image digest report. InfraPilot queues and polls the real job,
fetches the report, and deploys the reported digest to the cluster. The
test exercises verification and scoped cleanup. The local evidence
profile is rejected by the EKS deploy command.

## 20. Read a run in the dashboard

FastAPI serves the dashboard at `/dashboard`. The browser reads a bounded,
newest-first list from `GET /runs`. Selecting a run calls the same
`GET /runs/{run_id}` route the CLI uses. The page reads the saved request,
Jenkins submission, policy results, deployment and expiry. It displays
missing evidence as pending work or an absent record. It never infers a
successful release from a planned request. Refresh reads PostgreSQL again
through the API. The dashboard has no controls that mutate a run.

## 21. Let the worker carry a preview from request to expiry

A request with `--profile jenkins-kind` opts into automatic execution.
The worker saves the selected context, namespace and registry repository in
the run. It calls the existing Jenkins workflow until evidence is eligible.
Then it calls the existing digest-pinned deployment path. A worker restart
uses the saved submission and deployment records. An interrupted deployment
is inspected through recovery, and uncertainty appears on the dashboard as
`needs_review`. The same worker checks for expired releases in its namespace.
The browser refreshes workflow state from the existing API.

## 22. Submit a preview from the dashboard

The form sends the same fields as the CLI to `POST /runs`. The API validates
the request and stores it in PostgreSQL. If the browser cannot confirm the
response, retrying unchanged fields reuses its request key while the page
stays open. This lets the API return the existing run if the first call
already saved it. Once the browser receives the run ID, it opens that
run and continues showing the worker's saved progress.

## 23. Verify the browser path with real Jenkins and kind

The Jenkins acceptance workflow starts the same local API and PostgreSQL as
before. Playwright opens the dashboard and submits the pinned Java commit
through the form, then returns the ID from the selected run's URL. The
acceptance runner uses that ID to test worker restart, health, exact image
and scoped expiry cleanup. It also opens that same run in the browser at
ready and after cleanup to verify those results are visible to the user.

## 24. Open the running sample app

The dashboard offers a link for ready, unexpired local runs. The API checks
expiry and cleanup state again when the link is opened. It checks the
recorded cluster or namespace identity, then reads the exact run's Service
homepage through kubectl. It returns the response as plain text so sample
content cannot execute scripts on the dashboard origin. The live test
opens the Java homepage in Chromium and checks that the old URL returns
HTTP 410 after cleanup.

## 25. End a preview from the browser

The dashboard asks for confirmation and sends a local request for that run.
The API records its end time and moves expiry to the present in one
database update. A repeat returns the original request time. The preview
link stops working at that point. The worker picks up the expired release
using the existing ownership checks. The browser acceptance test now
requests cleanup through the form and verifies that the old link is gone
and the neighboring preview still responds.

## 26. Produce build evidence with GitHub Actions

The application build workflow checks out the exact Java SHA, runs Maven
and JaCoCo, then publishes a candidate image to GHCR. Buildx reports the
published manifest digest. Trivy reads that exact image from the registry.
When the checks pass, InfraPilot emits a report using the same schema as
Jenkins. The GitHub run ID and attempt identify the build. The report carries
the local GitHub Actions policy, which is distinct from the Jenkins and
EKS policies. Import that verifies a GitHub run against GitHub itself will
come next.

## 27. Verify the GitHub build artifact before importing it

`fetch-github-actions-build` reads the public GitHub run metadata and checks
the approved repository, workflow path and exact workflow revision. It
selects the single report artifact and compares the ZIP bytes to GitHub's
SHA-256. The report must name the selected run and attempt and use the
approved image repository. The existing evidence service matches its app
commit to the planned InfraPilot request and records the decision and
provenance. Passing local evidence is still scoped to its provider policy.

## 28. Deploy a GitHub Actions build to kind

`deploy-kind-github-actions` takes an InfraPilot run ID, explicit kind
context, namespace and approved image repository. It checks the recorded
GitHub Actions provenance, evaluates the local GitHub Actions policy and
checks the exact image repository before it records a deployment attempt.

The same Helm chart used by the Jenkins path installs the image by digest.
For private GHCR packages, a pre-created pull secret lets Kubernetes
authenticate to the registry. InfraPilot passes Helm the name of the
secret. The chart does not put registry credentials into the application
container.

InfraPilot verifies the rollout, the image in the Deployment template
and the Java health endpoint before marking the preview ready. The dashboard
shows the GitHub Actions build ID and evidence and lets the user open or end
the preview. A cleanup worker checks the release and namespace identity,
uninstalls the owned release and verifies its resources are gone.

The GitHub Actions acceptance job provisions disposable PostgreSQL and kind
services, imports the report from GitHub, opens the Java app in Chromium,
ends the preview and checks that the URL returns HTTP 410. It also verifies
that a neighboring preview still responds and the registry secret remains.

## 29. Start a GitHub Actions preview from the dashboard

Selecting **GitHub Actions to kind** queues a request for that profile.
The worker confirms that the application commit is reachable from the
app's main branch and that the build repository's main branch matches the
operator's approved revision. It records dispatch intent in PostgreSQL
before calling GitHub's workflow dispatch endpoint.

GitHub returns a run ID, which the worker saves and shows on the dashboard.
A restarted worker polls that exact ID. A stopped or failed build never
reaches Helm. If dispatch might have succeeded but the worker has no run
ID, the run stops for operator review to avoid duplicate builds.

Once GitHub reports success, the worker verifies the pinned workflow
revision and report artifact through the existing importer. It then checks
the release policy and deploys the approved digest to kind. The dashboard
opens and ends the same owned preview used by the manual deployment path.

## 30. Onboard two applications through the catalog

Both the API and the pinned GitHub Actions workflow resolve the same
catalog entry. The browser submits a project ID, commit and lifetime. The
API stores the resolved source, build and deployment settings with the run,
and the worker compares that snapshot with the current catalog before
dispatching. The build produces evidence for the selected source and GHCR
package. The worker verifies both when importing the report.

The Helm release uses the catalog port and health path. Recovery reads
the original health path from the stored deployment target. The hosted
acceptance flow checks both applications in Chromium, ends one preview,
and verifies that the remaining project still responds.

## Terraform-to-Ansible bootstrap handoff

The Terraform output packages six host addresses and the optional EKS
cluster name with an explicit schema version. The CLI validates that version,
requires all expected addresses, and rejects duplicate or unusable addresses.
An EKS workflow can require a cluster using `--require-eks`.

The result contains the variables already referenced by the DP Ansible
inventory. The same JSON works with the developer inventory, which selects
public SSH addresses, and with the Platform Operations inventory, which
selects private addresses. Ansible still reads the existing inventory and
roles. When EKS is disabled, the emitted flag stays false and no stale
cluster name is emitted.
