# InfraPilot

InfraPilot is a self-service dashboard for temporary Kubernetes environments.
Choose an approved project and an exact source commit, then follow the build,
deployment, and cleanup in one run. InfraPilot verifies CI evidence before
deploying the approved image digest with Helm. Developers can open the
preview, end it early, or let it expire.

## See it work

| Verified workflow | What the live test proves |
|---|---|
| [GitHub Actions to kind #5](https://github.com/davidakud1-eng/infrapilot/actions/runs/48402286369) | Two catalog projects were built from the dashboard and deployed side by side. A restarted worker tracked the original build IDs. Ending one preview returned HTTP 410 for its old URL while the other stayed reachable. |
| [Jenkins to kind #13](https://github.com/davidakud1-eng/infrapilot/actions/runs/48341992508) | A browser request triggered Jenkins, the queue receipt survived a worker restart, and the approved image was deployed, opened, and safely removed. |

The [demo guide](docs/DEMO.md) shows how to record the real two-project test
on a GitHub-hosted runner. The [v0.17.0 release notes](docs/releases/v0.17.0.md)
summarize the portfolio milestone.

## Architecture

```mermaid
flowchart TD
    A["Dashboard or CLI"] --> B["FastAPI"]
    B --> D[("PostgreSQL run state")]
    C["Approved project catalog"] --> B
    D <--> W["Preview worker"]
    W --> CI{"Build provider"}
    CI --> J["Jenkins"]
    CI --> G["GitHub Actions"]
    J --> E["Build evidence and image digest"]
    G --> E
    E --> V{"Release gate"}
    V -->|Passed| H["Helm deployment on kind"]
    V -->|Blocked| X["Record failure"]
    H --> R["Verify and open preview"]
    R --> T["End or expire preview"]
    T --> F["Remove owned release"]
```

The catalog supplies source and deployment settings for GitHub Actions
projects. Jenkins uses operator configuration. PostgreSQL stores the request,
build receipt, release decision, and deployment state so the worker can
resume. Cleanup checks namespace identity and release ownership. The
[implementation walkthrough](WALKTHROUGH.md) follows the code path.

The live acceptance tests use kind and require no AWS credentials. The
dashboard is designed for a single local operator. EKS deployment awaits
live validation on AWS.

## Run the local planning demo

With Python 3.11+ and Docker Compose, run from this directory:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e .
docker compose up -d --wait
export INFRAPILOT_DATABASE_URL=postgresql://infrapilot:local-preview@127.0.0.1:55432/infrapilot
infrapilot init-db
uvicorn infrapilot.api:app --host 127.0.0.1
```

In a second shell with the same virtual environment and database URL:

```sh
infrapilot submit example/payments-service 0123456789abcdef0123456789abcdef01234567 --key payments-demo
infrapilot worker --once --demo-gate pass
infrapilot status RUN_ID
```

Replace `RUN_ID` with the ID from submission. Expect `queued` before worker
processing and `planned` afterwards. Restart the API and query the same ID.
Resubmit the same command and key to retrieve the existing run. Reusing the key
with different inputs returns HTTP 409. Run `infrapilot worker` to poll continuously.

The repository and commit above are example inputs. This slice validates their
format and stores them. It is a loopback-only development service without user
authentication. The local Helm slice below adds deployment and health
verification.

## Deploy and verify the local sample

Install Helm, kubectl and kind. Create a disposable cluster with
`kind create cluster --name infrapilot`. Run `infrapilot init-db` again after
updating an existing database. Once a run is planned, execute:

```sh
infrapilot deploy-local RUN_ID --context kind-infrapilot
infrapilot status RUN_ID
```

The launcher records the deployment target before running Helm. It installs an
NGINX sample with a run-specific response, waits for the rollout, then checks
the Service through the Kubernetes API. It records the outcome in
`deployment.status` and `deployment.result`. Use only a disposable local cluster.
The sample is independent of the repository and commit fields, which remain
metadata until CI is connected.

To visit the sample locally, use the release name printed by the command:

```sh
kubectl --context kind-infrapilot -n infrapilot-preview port-forward service/RELEASE 8080:80
```

Open http://127.0.0.1:8080/. To remove this preview, run
`helm uninstall RELEASE --kube-context kind-infrapilot --namespace infrapilot-preview`.
Use the recorded target to inspect and clean up an interrupted or failed
deployment. Each run accepts one deployment attempt. This sample uses the simulated gate. The Jenkins-to-kind workflow above uses real CI evidence.

## Enable expiration cleanup

After upgrading, rerun `infrapilot init-db` to add the cleanup fields. For
new previews, run a worker with the explicitly selected disposable cluster:

```sh
infrapilot worker --cleanup-context kind-infrapilot
```

Check `deployment.expires_at` and `deployment.cleanup_status` with the
status command. The worker cleans expired, successfully verified releases.
See [WALKTHROUGH.md](WALKTHROUGH.md) for the code path and failure handling.

## Demonstrate the release gate

For a fresh queued run, use `infrapilot worker --once --demo-gate fail`
and try `deploy-local`. The deploy command exits before contacting the
cluster. The status command shows the outcome in `plan.release_gate`.
Omitting the flag records `unavailable`, which also blocks deployment.
For a passing demo, submit a fresh run with a new request key and plan it
with `--demo-gate pass`. Earlier plans without gate evidence need a new run.
This simulates one required release check. It does not run a scanner.

## Recover an interrupted local deployment

If the deploy process was interrupted and status remains `deploying`:

```sh
infrapilot recover-local RUN_ID --context kind-infrapilot
infrapilot status RUN_ID
```

Recovery checks the recorded cluster, Helm release status and ownership, then
repeats rollout and endpoint verification. A verified release becomes ready.
If evidence is incomplete, read `deployment.result` for the review outcome.
The recovery command performs no install or delete operation.

## Run the live acceptance check

With the project installed and a running Docker daemon, install kind, kubectl,
and Helm, then run `bash scripts/accept-kind.sh`. The check creates a disposable
cluster, API, and PostgreSQL container. It demonstrates gate rejection, live
rollout, recovery after a deliberately injected interruption, and expiry
cleanup while a neighboring preview keeps serving traffic. The check advances
one expiry in the isolated database so the test takes minutes. It removes the
disposable cluster and database when it exits.

### Run the check in GitHub Actions

Place this project's files at the root of an InfraPilot repository, including
the hidden `.github` directory. The **Local preview acceptance** workflow runs
on pull requests. After the workflow is on the default branch, you can also
run it from the Actions tab. The `local-preview-acceptance` artifact contains
the combined test log.

## Check an existing EKS deployment target

With kubectl and an existing kubeconfig for the intended EKS deployment
identity, run:

```sh
infrapilot preflight-eks --context my-eks-context --namespace infrapilot-preview
```

Use the name of the namespace an operator will provision for previews. This
command asks Kubernetes to evaluate authorization for the bundled preview
chart with Helm's default Secret storage. It does not create or modify
workloads, namespaces, access entries, or IAM roles. It exits with 0 if all
checks are allowed, 1 for denied permissions, and 2 if checks cannot complete.
An allowed result is scoped to these authorization checks. Namespace existence,
admission policies, image pulls, and ingress still need live validation.

## Import a CI report

Rerun `infrapilot init-db` after upgrading. For a planned run whose repository
and commit match the report, run `infrapilot record-build RUN_ID REPORT.json`.
See `examples/build-report.json` for a synthetic report.

The command exits 0 for eligible evidence, 1 when required evidence blocks
the release, and 2 for an invalid or mismatched report. The status command
shows the imported report and decision as `build_evidence`. The import is
for a trusted local operator. Eligibility means that the supplied evidence
meets the contract. Provider authentication and deploying the accepted
digest are subsequent integrations. The local demo still deploys its own
sample image through the simulated gate.

## Fetch the report from Jenkins

Configure `INFRAPILOT_JENKINS_URL`, `INFRAPILOT_JENKINS_JOB`,
`INFRAPILOT_JENKINS_USER`, and `INFRAPILOT_JENKINS_TOKEN` in the
operator environment. For a token generated by the InfraPilot bootstrap, set
`INFRAPILOT_JENKINS_TOKEN_FILE` to the protected `jenkins-api-token` file
instead of `INFRAPILOT_JENKINS_TOKEN`; the user defaults to `infrapilot-bot`.
The token file must be mode 0600 or 0400. Use an HTTPS Jenkins endpoint and a
token with read access to the trusted build job. For jobs in folders, use a path
such as `team/payments-build`.

The job must archive `infrapilot-build-report.json` at the artifact root
and set `build_id` to the Jenkins build number as a string. After the
build completes successfully, run:

```sh
infrapilot fetch-jenkins-build RUN_ID BUILD_NUMBER
infrapilot status RUN_ID
```

InfraPilot checks the build metadata and archive before applying the same
evidence policy as the manual import. Use a fresh planned run if manual
evidence has already been recorded. The Jenkins job must use a trusted
pipeline when producing these reports. The fetch command neither starts
the build nor deploys the image.

### Produce the report in a Jenkins job

Use `examples/jenkins-report-stage.groovy` in a trusted, build-only Jenkins
job with InfraPilot installed on its agent. Wire the stage outcome variables
to real checks. The command prints archive-ready JSON when every required
check passes and the published and scanned digest references match. Missing,
failed or skipped checks fail the stage before archival.

For `dp-mywebapp`, keep the test, Snyk, SonarCloud and publishing logic as
building blocks. Verify JaCoCo coverage evidence and wait for the Sonar quality
gate. Publish a candidate image, resolve its registry digest, and run the
image scan against that exact digest. Record the real tool outcomes. Omit the
existing EKS deploy stage from the dedicated InfraPilot build job. The example
stage is an integration template and does not modify the existing job.

## Deploy an approved Jenkins image on an existing EKS cluster

Set up an approved EKS context, pre-create the preview namespace, and allow
image pulls from the intended registry. Run `preflight-eks`, then submit a
run, plan it, and fetch a passing Jenkins build for the same commit. Deploy:

```sh
infrapilot deploy-eks RUN_ID --context my-eks-context \
  --namespace infrapilot-preview --image-repository docker.io/example/payments
```

Use the exact repository prefix from the approved digest reference. This
operator command installs a single internal Java preview using port 8080
and `/actuator/health`. It never creates a namespace or provisions AWS
infrastructure. Status records the approved image and verifies the rollout,
the Deployment's image reference, and the application's health through the
Service proxy. New EKS previews record expiry when they become ready. Enable the worker for
the same context and namespace:

```sh
infrapilot worker --cleanup-context my-eks-context \
  --eks-cleanup-namespace infrapilot-preview
```

The deployment and cleanup identity must be able to get the named namespace
to verify its UID. The worker removes only matching, owned Helm releases
that have expired. Earlier EKS previews without recorded namespace identity and failed
attempts require operator inspection.

### Recover an interrupted EKS deployment

For a run still marked `deploying`:

```sh
infrapilot recover-eks RUN_ID --context my-eks-context --namespace infrapilot-preview
```

The command inspects the original namespace, owned Helm release, rollout,
digest and health. A verified run becomes ready and starts its expiry.
Incomplete outcomes are recorded under `deployment.result` as
`needs_review`. The command never installs, modifies, or deletes a
Kubernetes resource.

## Submit a build to the dedicated Jenkins job

Rerun `infrapilot init-db` after upgrading. Alongside the Jenkins settings,
set `INFRAPILOT_JENKINS_REPOSITORY` to the job's fixed application repository
in `OWNER/REPO` format. Point the adapter at a trusted build-only job with
`GIT_COMMIT` and `INFRAPILOT_RUN_ID` string parameters. Configure the job
to check out exactly `GIT_COMMIT`, and use a Jenkins identity permitted
to queue that job. Use the report-producing stage from `examples/`.

```sh
infrapilot start-jenkins-build RUN_ID
infrapilot status RUN_ID
```

A successful submission returns a queue receipt. Run
`infrapilot sync-jenkins-build RUN_ID` to check whether the queue is waiting,
was cancelled, or assigned a build. Once assigned and the build completes,
run `infrapilot fetch-jenkins-build RUN_ID`. For queued runs, a manually
supplied build number must match the saved assignment. If Jenkins no longer
serves the queue item before its assignment is captured, inspect it in
Jenkins. The command performs one check per invocation. If Jenkins times out or an interruption leaves the submission in
`submitting` or `needs_review`, inspect the job for the run ID before taking
further action. InfraPilot will not resubmit that run automatically.

## Advance the Jenkins workflow with one command

After updating the database with `infrapilot init-db`, invoke
`infrapilot advance-jenkins RUN_ID` for a planned run. The first invocation
queues a build. Later invocations check queue assignment and, once assigned,
check the build and import its report when ready. This command runs one
bounded check then returns. The output identifies the stage as queued,
waiting, building, eligible, blocked, cancelled, build_failed, or
needs_review. The existing deploy command remains an explicit operator
step. An eligible result means verified evidence is available for it.

## Run Jenkins to Kubernetes without AWS

From GitHub Actions, select **Jenkins to kind acceptance**, then **Run
workflow** on main. It uses a disposable GitHub-hosted Linux runner and
requires no AWS, Jenkins, or registry secrets. It starts kind,
PostgreSQL, a local registry, and an HTTPS Jenkins controller. Jenkins
builds a pinned commit of `davidakud1-eng/dp-mywebapp` with Java 21 and
Maven, verifies JaCoCo output, then scans the published image by digest
with Trivy. The demo blocks fixable critical image findings. It fails
if a required tool or dependency is unavailable.

The `local-jenkins` policy requires tests, JaCoCo, and image scan evidence.
Sonar and Snyk are outside this profile. The EKS path continues to require
its original policy and rejects reports marked `local-jenkins`. A passing
local report goes through the real Jenkins adapter and Helm kind deployment.
The check verifies the Java health endpoint, expires the release, and
checks that the neighboring sample still responds.

## Inspect a run in the dashboard

With the local API running, open http://127.0.0.1:8000 for **Projects**.
Choose **Add project** to start a separate setup draft. **Create preview**
opens the request form with the saved setup or catalog app selected.
**View runs** limits the history to that application. For the workspace-wide
history, open http://127.0.0.1:8000/dashboard.
The dashboard lists the latest 30 runs. Select a run or enter its full ID
to inspect the request, Jenkins status, CI evidence, deployment and
cleanup. Select **Refresh** to reload saved progress. Run IDs in the page
URL can be reopened on the same local InfraPilot instance.

The dashboard also supports creating and ending local previews. The CLI
remains available for operator workflows. Use the same loopback-only API
setup described above.

### Register a worker for an exact preview setup

Run `infrapilot init-db` against the dashboard's database and restart the API
and worker processes after updating. Complete Review for an existing
platform or finish provisioning and use the worker command in the bundle.
Add `--register-setup NAME` to the worker command, plus
`--setup-lifetime HOURS` if you want to set the default lifetime. For example:

```sh
infrapilot worker-jenkins-eks --connection-config existing-platform.json --register-setup payments-staging
```

The worker verifies the Jenkins job or GitHub workflow and the Kubernetes
target before it registers the setup. Use the same name and connection
settings to resume the same queue. A different target or build configuration
needs a different setup name. The setup appears in **Projects** after
registration. Select **Create preview**, enter the commit and lifetime, or
use `infrapilot submit FULL_COMMIT_SHA --setup-id SETUP_ID` with the ID the
worker prints.

A registered worker handles requests for its setup. To keep processing
previously queued requests without a setup ID, run the corresponding
legacy worker command without `--register-setup`. The manual workflow
form remains available for those launches and the catalog demos.

### Browse registry inventory and reuse a preview setup

Open a run in **Preview runs**. **Registry inventory** lists pages of Docker
Hub tags for the repository recorded on that run. Digest badges distinguish
an exact tag manifest match from a match within a multi-platform tag. The
optional API-host setting `INFRAPILOT_DOCKER_HUB_READ_TOKEN` accepts a Docker
Hub API bearer token with read access to the relevant repository. Public
repositories can be queried when Docker Hub permits anonymous access.

To list JFrog artifacts for one application, configure these API-host
environment variables and restart the API:

- `INFRAPILOT_ARTIFACTORY_INVENTORY_PROJECT` is the application repository as `owner/name`.
- `INFRAPILOT_ARTIFACTORY_INVENTORY_URL` is the HTTPS Artifactory base ending in `/artifactory`.
- `INFRAPILOT_ARTIFACTORY_INVENTORY_REPOSITORY` is the repository key.
- `INFRAPILOT_ARTIFACTORY_INVENTORY_PATH` is the Maven folder prefix, such as `com/example/payments`.
- `INFRAPILOT_ARTIFACTORY_INVENTORY_TOKEN` is an access token scoped to read that repository and path.

The JFrog listing shows the configured repository path. Use the original
CI output for the artifact reference associated with a build. Keep both
registry read tokens on the API host.

If a GitHub Actions report download exhausts its automatic retries,
**What to do next** offers **Retry report download**. The worker uses the
recorded build and attempt. A new workflow dispatch is unnecessary.

Run `infrapilot init-db` against the dashboard's database to enable saved
projects. Open a preview that reached Ready and select **Save preview project**.
In **Create preview**, select the saved project and choose **Use project**.
Enter the new commit and queue as usual. The saved defaults include the
repository, build route, workflow choice, and duration. The worker still
uses its configured deployment target and checks the current release policy.

## Submit one automated Jenkins preview

With the Jenkins and kind settings from the live acceptance workflow,
initialize the updated schema, then start the worker for that local target:

```sh
infrapilot init-db
infrapilot worker-jenkins-kind --context kind-infrapilot --namespace infrapilot-preview \
  --image-repository 172.18.0.3:5000/infrapilot/payments
```

Use your test registry's actual image repository. In another terminal, submit
one request using `infrapilot submit OWNER/REPO FULL_SHA --profile jenkins-kind`.
The default submit profile still uses the original local demo flow. The
dashboard refreshes active runs every five seconds. The Jenkins-to-kind
acceptance workflow provisions its own services, submits the real Java
commit, and verifies a worker restart, digest, health, and cleanup.

### Queue a preview from the browser

Start the local API and open `/dashboard`. Expand **Create preview** and
enter the repository, full commit SHA, duration, and workflow. **Queue
preview** submits the request and opens its run details. It uses the same
saved run and worker as CLI submission. A Jenkins-to-kind preview needs
the configured Jenkins-to-kind worker running. The local demo option uses
the original local worker. Browser submissions are limited to the local,
same-origin dashboard.

### Browser-to-deployment acceptance

The manual **Jenkins to kind acceptance** workflow installs Playwright and
submits through **Create preview** in Chromium. It captures the run ID from
the dashboard URL, verifies the Jenkins queue receipt survives the worker
restart, and checks the dashboard displays the approved image and both
the ready and cleaned states. The local CLI acceptance workflow continues
to cover the separate demo path.

### Open a ready local preview

When a local kind preview is ready, **Open preview** opens its live homepage
in a new tab. InfraPilot reads the recorded Kubernetes Service through the
local API and returns its homepage as plain text. This works for the bundled
demo and the Java sample. Keep InfraPilot and the kind cluster running while
using the link. Once the preview expires or cleanup starts, the endpoint
returns HTTP 410 and the dashboard stops showing the link.

### End a local preview early

Select a ready preview and choose **End preview**, then confirm. The API
records the request and expires the link. The same cleanup worker removes
the Helm release and verifies removal. It must be running for that kind
context. The dashboard shows the request and cleanup result. Run
`infrapilot init-db` after updating an existing database.

### Produce release evidence with GitHub Actions

Run **GitHub Actions application build** with the full Java commit in
`app_commit`. The build tests the app, verifies its JaCoCo report, publishes
a candidate image to GitHub Container Registry, and scans the published
digest. After the required checks pass, it uploads `infrapilot-build-report`
for the local GitHub Actions evidence policy. Coverage and scan output are
available in `java-check-results`. The workflow uses the repository's
`GITHUB_TOKEN` for package publishing.

### Verify and import the GitHub Actions build report

For the first successful application build, set:

```sh
export INFRAPILOT_GITHUB_REPOSITORY=davidakud1-eng/infrapilot
export INFRAPILOT_GITHUB_WORKFLOW_SHA=019e736c85fd60a965833187b6e548a74112223b
infrapilot fetch-github-actions-build INFRA_RUN_ID 48352761545 --archive infrapilot-build-report.zip
```

Use a planned InfraPilot run for the same app commit and the original artifact
ZIP downloaded from GitHub. Without `--archive`, an authenticated `gh` CLI can
download the archive. Verification uses GitHub's public metadata and checks
the workflow revision, successful run, artifact checksum, build attempt and
image repository. The recorded evidence must also match the InfraPilot
request's source commit. Set the workflow SHA to a revision you reviewed
when importing evidence from a newer workflow run.

### Deploy a verified GitHub Actions image to kind

After importing evidence, use an existing namespace on a loopback kind
cluster. Set the approved image repository to the GHCR package expected
by the importer.

```sh
infrapilot deploy-kind-github-actions INFRA_RUN_ID --context kind-infrapilot --namespace infrapilot-preview --image-repository ghcr.io/davidakud1-eng/infrapilot-java-preview
infrapilot worker --cleanup-context kind-infrapilot --kind-ci-cleanup-namespace infrapilot-preview
```

For a private package, add `--image-pull-secret SECRET_NAME` to deploy.
It must point to an existing `kubernetes.io/dockerconfigjson` Secret in the
preview namespace with read access to the package. The chart references the
secret by name. Cleanup removes the Helm release and leaves the secret
in place.

Deployment checks the rollout, immutable image and Java health endpoint.
Use the dashboard to open the preview or end it early. Keep the worker
running to remove ended and expired releases. If interrupted after Helm
creates the release, run `infrapilot recover-kind-ci INFRA_RUN_ID --context
kind-infrapilot --namespace infrapilot-preview` to verify that same release.

To test this on a disposable runner, open **GitHub Actions to kind
acceptance** and enter the successful app-build run ID, its InfraPilot
workflow SHA and the Java commit it built. The artifact must still exist.
The job uses the repository's `GITHUB_TOKEN` with Actions and package read
access. If GHCR denies the image pull, check that the package grants this
repository Actions access.

### Start a GitHub Actions preview from the dashboard

Configure the worker using the reviewed full commit SHA currently on
InfraPilot's `main`. This is the InfraPilot revision that runs the build.
The dashboard takes a separate Java commit from the application's `main`.
The worker uses authenticated `gh` with Actions write access to the
workflow repository. Keep the API on loopback for local use.

```sh
export INFRAPILOT_GITHUB_REPOSITORY=davidakud1-eng/infrapilot
export INFRAPILOT_GITHUB_WORKFLOW_SHA=REVIEWED_INFRAPILOT_MAIN_SHA
infrapilot worker-github-actions-kind --context kind-infrapilot --namespace infrapilot-preview --image-repository ghcr.io/davidakud1-eng/infrapilot-java-preview
```

For a private GHCR package, add `--image-pull-secret SECRET_NAME` using an
existing registry secret in the namespace. In **Project Setup**, enter a catalog application's repository and choose
**Use an existing platform**, **GitHub Actions** and **kind** in **Setup choices**.
Enter the local kubeconfig context and existing preview namespace in
**Platform**. Use **Build setup** to specify an existing registry pull secret
if the image is private. **Review** checks the catalog match, workflow revision
and target on the host running InfraPilot. It shows the worker command and
opens **Preview runs** with the profile, catalog project and duration filled in.
Enter the app's full commit SHA, then select **Queue preview**. Follow the build link and
wait for **Open preview**. This worker also removes ended and expired CI
previews in its configured namespace.

The worker tracks the recorded GitHub Actions run across restarts. A
dispatch without a confirmed run ID shows **Needs review**. Check the
repository's Actions page before submitting another request. If InfraPilot's
`main` moves, review the new revision before updating the worker pin.

To run the hosted browser-to-kind test, start **GitHub Actions to kind
acceptance** from `main`, supply the app commit, and leave `build_run_id`
and `workflow_sha` blank. The test dispatches a new build, verifies that a
restarted worker follows the same run ID, opens the app and checks cleanup.
To exercise an existing build, supply its run ID and reviewed workflow SHA.

### Onboard a second project

The versioned GitHub Actions project catalog lives in
`infrapilot/projects.json`. Each entry sets the approved source
repository, CI provider, GHCR package suffix, build directory, container
port, and health path. The shared Java workflow expects a Maven project
with a Dockerfile, a JaCoCo report in `target/site/jacoco`, and a health
endpoint returning `{"status":"UP"}`. Use `@workflow` for a project
stored in the workflow repository.

The included **InfraPilot Status** app lives in `examples/catalog-status`.
It builds to its own GHCR package, listens on port 8090, and uses
`/healthz`. The existing **DP DevSecOps Platform** project retains its
package and health settings. Both are selectable under **GitHub Actions
to kind**. Enter a full SHA reachable from the selected source's main
branch. For **InfraPilot Status**, use the InfraPilot main SHA.

A browser request records the resolved project settings with the run. A
changed catalog entry requires a fresh request. Review the catalog and
workflow together when updating the approved InfraPilot revision. The
GitHub Actions worker gets each image repository from the catalog. The
existing Jenkins workflow continues to use its operator configuration.

Run **GitHub Actions to kind acceptance** on main with the Java
`app_commit` and leave `build_run_id` and `workflow_sha` blank. The
workflow builds both projects, opens their previews in Chromium, ends the
DP preview, and checks that **InfraPilot Status** still responds.

### Choose a catalog project for Jenkins

Select **Jenkins to kind** and pick an approved project. **DP DevSecOps
Platform** has both CI providers. **InfraPilot Status** uses GitHub Actions.
For Jenkins, each configured catalog entry names a job on the worker's
Jenkins controller and the environment variable holding the approved image
repository. The worker uses the job and image settings for the selected project.

For the included DP project, configure a `preview-build` job and set
`INFRAPILOT_JENKINS_DP_IMAGE_REPOSITORY` to the exact image repository that
the job publishes to. For another controller setup, review and update the
catalog job path. Jenkins URL and credentials use the existing worker
settings. The per-project job accepts `GIT_COMMIT` and `INFRAPILOT_RUN_ID`
and must archive its normal build report.

The hosted **Jenkins to kind acceptance** workflow configures the job and
registry in a disposable environment. It selects the DP project in the
browser and checks that the original Jenkins queue receipt survives a worker
restart. Older CLI requests that supply a repository continue to use the
worker's original single-job settings.

## Prepare Ansible inventory from Terraform outputs

InfraPilot can turn the DP platform's saved Terraform output into the
variables used by the existing `dp-ansible` inventories. The generated
variables override the historical host addresses in `group_vars/all/hosts.yml`.
The inventory keeps its existing groups, SSH mode, roles and vault setup.

Try the handoff offline from the InfraPilot repository. Install the test
dependencies in the active virtual environment before running the suite:

```sh
python -m pip install -e '.[test]'
infrapilot bootstrap-inventory examples/bootstrap/terraform-output.json --out inventory-vars.json --require-eks
python -m unittest discover -s tests
```

The fixture uses documentation addresses. This command reads JSON and writes
a new file. It can also print JSON if you omit `--out`. To run the command
again, choose a new output filename. The CLI preserves an existing file.

A companion change to `dp-platform-infra` adds the named root output
`infrapilot_bootstrap`. It requires a reviewed state update before that
output is available in existing Terraform state. Once the output is present,
an authorized operator can export **only that output** from the Terraform
repository and generate variables from it:

```sh
terraform output -json infrapilot_bootstrap > /absolute/path/bootstrap-output.json
infrapilot bootstrap-inventory /absolute/path/bootstrap-output.json \
  --out /absolute/path/inventory-vars.json --require-eks
```

Use WSL or another shell on the Ansible control node for the export and
the inventory checks. From the `dp-ansible` repository, check how the playbook
selects the hosts:

```sh
ansible-playbook --list-hosts -i inventory/hosts-dev.yml playbooks/site.yml \
  --extra-vars @/absolute/path/inventory-vars.json
```

Use your existing vault settings if required by the playbook. For a later
authorized configuration run, the same extra-vars file is used with
`site.yml`. The production inventory connects to private addresses and
expects the playbook to run on the Platform Operations server.

The optional EKS entry enables the existing EKS roles and supplies the
cluster name and region to the load balancer controller role. Use
`--require-eks` for the EKS bootstrap path. If Terraform has EKS disabled,
omit the flag for an infrastructure-only handoff and the generated variables
will keep the EKS roles disabled.

The handoff validates the data shape. Live SSH access, EKS connectivity,
Jenkins readiness, and execution of Terraform or Ansible from the InfraPilot
worker belong to the following bootstrap stages.

### Check or configure the DP hosts from InfraPilot

Use a Linux Ansible control node or WSL with `ansible-playbook` in PATH.
Install the collections declared in `dp-ansible/requirements.yml` using
`ansible-galaxy collection install -r requirements.yml` from that checkout.
With the InfraPilot and dp-ansible repositories side by side, run:

```sh
infrapilot bootstrap-configure examples/bootstrap/terraform-output.json \
  --ansible-repo ../dp-ansible --require-eks
```

This runs Ansible in host-list mode. InfraPilot generates a temporary
extra-vars file and passes it to the existing `inventory/hosts-dev.yml`
and `playbooks/site.yml`. Ansible gives those host values precedence over
`inventory/group_vars/all/hosts.yml`. It runs from the checked-out Ansible
repository so the roles, group variables, and config load as usual.

For an authorized live run, use the real output saved from Terraform and
add `--execute`. Provide your reviewed SSH known-host keys and use
`--ssh-key-file PATH` or `--vault-password-file PATH` when needed. Apply
the companion dp-ansible patch first so the Jenkins verification role keeps
the check for the password file without printing its contents.

Set `INFRAPILOT_JENKINS_URL` to the trusted HTTPS endpoint for the controller
you are configuring. Generated Ansible uses JCasC and Job DSL to create the
preview job, then a Jenkins startup hook issues a token to `infrapilot-bot`.
Role-based authorization gives the bot Overall/Read and read/build access
to the configured preview job. The admin password remains Vault-backed.
The generated template needs no `vault_jenkins_api_token`.

`bootstrap-apply` exports the token as `jenkins-api-token` in the private run
directory and checks the job's ownership, readiness, and required parameters.
For a standalone `bootstrap-configure --execute` run, set
`--jenkins-token-file` to a local protected output path. Reused Ansible roles
that provision jobs through REST still use their configured Jenkins credential.
If generated-job readiness fails, correct the issue and repeat bootstrap apply
with the same plan approval. A completed Terraform apply is reused.

The current DP application Jenkinsfile still uses its existing Artifactory
address and deployment control. The future InfraPilot-compatible job
needs the pinned-commit inputs and verified build-report contract before
automated EKS deployment can use it.

### Run the bootstrap with a reviewed Terraform plan

Use WSL or Linux with Terraform and Ansible installed. Use checkouts that
include the `infrapilot_bootstrap` Terraform output and the Ansible change
that removes the Jenkins password from logs. Select an authorized backend
and workspace where InfraPilot is the designated Terraform apply path.
Keep the Jenkins infrastructure apply disabled for that state. For a new
environment, review the infrastructure variables as well as the backend
key to avoid conflicting with existing resources.

Create a plan, then review the exact plan file:

```sh
infrapilot bootstrap-plan --terraform-repo ../dp-platform-infra \
  --ansible-repo ../dp-ansible --run-dir ~/infra-runs/dp-bootstrap --enable-eks
TF_DATA_DIR="$HOME/infra-runs/dp-bootstrap/terraform-data" terraform -chdir=../dp-platform-infra show -no-color ~/infra-runs/dp-bootstrap/platform.tfplan
```

Choose a new run directory for each plan. Omit `--enable-eks` for
infrastructure only. The default Terraform workspace is `default`.
Pass `--workspace` or `--backend-config` when the approved environment
uses another workspace or backend configuration. Keep the run directory
private and outside Git. Terraform plan files and backend configuration
can contain sensitive data.

Test the selected checkout's Ansible Vault before planning or applying:

```sh
infrapilot bootstrap-check-vault --ansible-repo ../dp-ansible \
  --vault-password-file ~/.config/ansible/vault-pass
```

To test access from the onboarding UI, store the password in a regular file
owned by the Linux or WSL runner with mode `0600` or `0400`. Set
`INFRAPILOT_BOOTSTRAP_VAULT_PASSWORD_FILE` to its absolute path in the
environment that starts InfraPilot. A Windows server uses the WSL path,
such as `/home/operator/.config/ansible/vault-pass`. It runs the check with
Python 3 and `ansible-vault` in the default WSL distribution. Set
`INFRAPILOT_WSL_DISTRO` if the bootstrap checkout uses another distribution.

On **Platform**, optionally enter the absolute Linux or WSL path of an
existing encrypted Vault YAML file. Click **Test Ansible Vault access**
to check that it unlocks and contains the variable names selected in
Delivery. Enter the Vault password in the dialog for a one-time test, or
leave it blank to use the runner's configured password file. Bootstrap
uses the runner's password file or the explicit CLI password-file option. InfraPilot keeps the path in the downloaded `project.json`.
Pass that file to `bootstrap-plan --project-config ./project.json`.
During apply, InfraPilot copies the encrypted bytes into
`inventory/group_vars/all/vault.yml` in a temporary working copy and
verifies them before Terraform applies. The source checkout stays local
and the working copy is removed on exit. Direct `bootstrap-configure`
also accepts `--project-config`.

When using **Generate Ansible**, choose **Choose encrypted file from this
device** to select a Vault-encrypted YAML file and test it in the password
dialog. On **Review**, use **Download bundle** to get your private
`private/vault.yml` alongside `project.json`. Keep the extracted files
together on the bootstrap runner and pass `--project-config ./project.json`
to bootstrap. Publishing Terraform, Ansible, or the Jenkinsfile to GitHub
does not attach this file. With **Use existing Ansible**, InfraPilot checks
`inventory/group_vars/all` under the selected root and pinned commit. It
uses `vault.yml`, `vault.yaml`, or a single encrypted YAML file there.
If the pinned repository has no Vault, it also checks the matching
checkout on the runner before offering another source. **Test Vault access**
uses the discovered file and your one-time password or the runner's
protected password file.

To keep the encrypted file in a separate repository, choose **Private GitHub
repository** under **Platform → Ansible Vault access**. Enter the repository
as `owner/name`, its full commit SHA, and the repository-relative YAML file
path. InfraPilot uses the verified GitHub connection from **Application**.
The bundle records the pinned reference in `project.json`. The bootstrap
runner needs the same verified GitHub identity with read access and the
protected Vault password file. A Windows UI fetches the encrypted file
with its GitHub connection and passes the encrypted bytes to WSL for the
one-time test. At bootstrap the runner fetches and verifies the same pinned
file and stages it in the temporary Ansible inventory.

When the path is blank, InfraPilot finds `inventory/group_vars/all/vault.yml`
in the selected checkout. For
generated Ansible, extract its bundle in the runner's home or Downloads
directory, start InfraPilot from the bundle directory, or set
`INFRAPILOT_BOOTSTRAP_ANSIBLE_REPO` to the generated checkout with its
matching project manifest. The same password file setting is accepted by
the Linux or WSL bootstrap commands. An explicit `--vault-password-file`
takes precedence. Keep the password file outside both Git repositories and
the bundle.

For an authorized apply, configure the Jenkins HTTPS endpoint, job and
credentials before invoking the following command. Use the SHA-256 printed
by `bootstrap-plan` for the reviewed plan. Pass the SSH key or Vault password
file options from the configuration step if needed.

```sh
infrapilot bootstrap-apply --run-dir ~/infra-runs/dp-bootstrap \
  --approve-sha256 REVIEWED_PLAN_SHA256
```

InfraPilot applies the saved plan, exports only `infrapilot_bootstrap`, and
runs Ansible against those addresses. It then checks Jenkins readiness.
The `bootstrap.json` checkpoint distinguishes an interrupted or failed
Terraform apply from a completed apply followed by an Ansible or Jenkins
failure. If apply is interrupted, inspect Terraform state and generate a
new plan after reconciling it. After a downstream failure, running
`bootstrap-apply` with the same approved run resumes from the saved phase.
If Ansible failed partway, review its output before retrying the playbook.
If Ansible finished, only the Jenkins readiness check is retried.

The ready state ends this bootstrap command. The application build and
EKS deployment remain separate steps.

#### Configure from the Platform Ops host

After the initial bootstrap, the InfraPilot CLI on Platform Ops can run
the Ansible handoff through the production inventory. That inventory
uses the current Terraform private addresses for Jenkins and the build
agent. Its Platform Ops entry runs locally, so InfraPilot verifies that
the runner has the private address from the Terraform output before
executing the playbook.

Run the host listing first with current Terraform output. To execute from
Platform Ops, repeat with `--execute` and supply the existing Jenkins
readiness credentials, SSH key and Ansible Vault password file as needed.

```bash
infrapilot bootstrap-configure /path/to/bootstrap-output.json \
  --ansible-repo /path/to/dp-ansible --inventory prod --require-eks
```

See the InfraPilot section of the Ansible repository for the opt-in
systemd installation and dashboard access.

### Choose a build provider and Kubernetes target

For **Use an existing platform**, Project Setup supports Jenkins and GitHub
Actions with either EKS or kind. **Provision a platform** currently supports
Jenkins and EKS.

For **GitHub Actions → EKS**, select a catalog app and an existing EKS
namespace. Review verifies the AWS cluster, kubeconfig context, namespace
permissions and approved workflow. If a private GHCR package needs a registry
pull secret, use an existing secret from that namespace. Download the verified
settings and start the worker:

```sh
infrapilot worker-github-actions-eks --connection-config github-actions-eks.json
```

The workflow builds and publishes the image. The worker uses its AWS identity
and kubeconfig to deploy the verified digest and clean up expired previews.
AWS access to describe the cluster and Kubernetes access to manage preview
resources are both required. The dashboard reads the kubeconfig of the
process running InfraPilot. For an EKS context on another machine or in
another environment, configure access where the API and worker run.

For **Jenkins → kind**, select a local kind context and a Jenkins job that
accepts `GIT_COMMIT` and `INFRAPILOT_RUN_ID` and archives
`infrapilot-build-report.json`. Use the worker for the verified connection:

```sh
infrapilot worker-jenkins-kind-connected --connection-config jenkins-kind.json
```

Both commands accept `--check-only` to check the connection without processing
previews. Keep the worker running and use **Open Preview runs** in the wizard
to choose the requested app commit. The EKS deployment uses the existing
preview chart and records the release, namespace and health result. To reach
the preview locally, run `kubectl --context CONTEXT --namespace NAMESPACE
port-forward service/RELEASE 8080:80` with the context, namespace and release
shown in the run, then open `http://localhost:8080`.

### Provision EKS for an approved GitHub Actions workflow

In **Project Setup**, choose **Provision a platform**, **GitHub Actions**,
and **EKS**. This path uses the approved workflow and an application from
the InfraPilot catalog. Enter the cluster account and region, the deployment
runner's API access CIDRs, and a dedicated preview namespace. Review verifies
the workflow through the host's GitHub CLI and pins its approved revision.
The EKS template provisions the cluster network, managed nodes and add-ons.
GitHub Actions supplies build evidence, and InfraPilot manages previews.

Download and extract the bundle on a Linux or WSL runner. Follow its README
to save a Terraform plan, inspect it, and approve its SHA-256 before apply.
Bootstrap writes a cluster-scoped kubeconfig and
`github-actions-eks.json` in the private run directory. Use those files with
`worker-github-actions-eks --check-only` before processing previews. For a
private GHCR image, create the named registry pull secret in the preview
namespace after provisioning and before starting the worker.

### Generate a GitHub Actions workflow

In **Provision a platform → GitHub Actions**, choose kind or EKS, then **Generate a
GitHub Actions workflow** in **Build setup**. Use a Java 21 Maven application
with a root Dockerfile, JaCoCo output, and port 8080 with `/actuator/health`.
The bundle contains `.github/workflows/infrapilot-preview-build.yml`.
Review and merge that file at the same path in the application repository
before provisioning. kind provisioning and EKS planning verify the active workflow
and its exact contents. The worker verifies the file again before dispatch
and binds build evidence to the workflow commit that ran.

In **Preview runs**, choose **GitHub Actions to kind** or **GitHub Actions to EKS**,
select **Generated workflow**, and enter the application repository and a full commit SHA
reachable from main. This path uses the repository's GHCR package and
does not require editing the shared catalog.

### Provision a local kind cluster for GitHub Actions

In **Project Setup**, choose **Provision a platform → GitHub Actions → kind**.
Select a catalog application or generate a workflow for the app's repository,
then choose a new cluster name and preview namespace. Review checks the
approved GitHub workflow. For a private GHCR image, enter
the registry pull secret name and create that secret after provisioning.

Download the bundle and run `provision-github-kind` on the Linux or WSL
worker host. InfraPilot creates kind and the preview namespace and writes
a private kubeconfig and pinned connection file. Start
`worker-github-actions-kind --connection-config` with the generated settings.
The worker verifies the namespace identity, approved workflow revision and
optional registry pull secret, then processes previews for the selected
app and workflow source. No AWS hosts or Ansible setup are needed for this path.

### Provision a local kind cluster for Jenkins

In **Project Setup**, choose **Provision a platform → Jenkins → kind**.
Choose a new local cluster name, preview namespace, an existing Jenkins job
and the image repository it publishes to. The job needs the standard
InfraPilot parameters and build report, and the new cluster must be able to
pull its published image.

Review and download the bundle. Run `provision-jenkins-kind` from the Linux
or WSL worker host with Docker, kind, kubectl and Helm. InfraPilot verifies
the Jenkins job before creating the cluster, refuses to use an occupied
cluster name, then creates the namespace. The bundle README explains how to
start `worker-jenkins-kind-connected` with the scoped kubeconfig and
connection file created in the private run directory.

### Connect Jenkins to an existing EKS cluster

Use this path when your Jenkins controller, parameterized pipeline job, and
EKS cluster are already running. InfraPilot uses them directly, without a
Terraform plan, Ansible playbook, or bootstrap run directory.

In **Project Setup**, enter the app repository and preview duration under
**Application**. Under **Setup choices**, select **Use an existing platform**,
**Jenkins** and **EKS**. Under **Platform**, list kubeconfig contexts or enter
one manually, then select an existing preview namespace. A context linked to
an EKS ARN in kubeconfig can fill in that ARN. Under **Build setup**, load
buildable jobs visible to the configured Jenkins identity, or type the job
path. Enter the image repository that job publishes to. In **Review**, select
**Validate connection** to see separate results for the cluster, namespace
access and Jenkins job. On success, download `existing-platform.json` and
start the worker from a terminal:

```sh
infrapilot worker-jenkins-eks --connection-config existing-platform.json
```

The download records the Jenkins endpoint and Kubernetes namespace
identity that passed Review. The worker checks both again on startup.
No credential is included in the file. Use the same Jenkins credentials
and Kubernetes access on the worker host. The flag also accepts
`--check-only` for a read-only preflight.

To configure the worker and check the connection entirely from the CLI:

1. On the worker host, configure the Jenkins HTTPS URL, job path, username
   and token through the existing `INFRAPILOT_JENKINS_URL`,
   `INFRAPILOT_JENKINS_JOB`, `INFRAPILOT_JENKINS_USER`, and
   `INFRAPILOT_JENKINS_TOKEN` settings. On Linux or WSL you can use the
   protected `INFRAPILOT_JENKINS_TOKEN_FILE` setting instead of a token
   value. Set `INFRAPILOT_JENKINS_REPOSITORY` to the app's `owner/repo`.
2. Use an existing kubeconfig context and namespace. The worker's AWS
   identity must be able to describe the cluster. The worker compares the
   returned ARN and endpoint with the requested ARN and kubeconfig context,
   then checks Jenkins readiness, namespace identity and Kubernetes permissions.
3. Preview the connection checks before starting the worker:

   ```sh
   infrapilot worker-jenkins-eks \
     --existing-cluster-arn arn:aws:eks:us-east-2:123456789012:cluster/team-preview \
     --context team-preview \
     --namespace infrapilot-preview \
     --image-repository docker.io/team/app \
     --check-only
   ```

   Run the same command without `--check-only` to process requests.
   From the local dashboard, choose **Jenkins to EKS**, enter the approved
   repository and full commit SHA, then queue a preview. You can also submit
   with `infrapilot submit owner/repo FULL_SHA --profile jenkins-eks`.

The job must accept `GIT_COMMIT` and `INFRAPILOT_RUN_ID`, build the requested
commit, and archive `infrapilot-build-report.json`. The worker accepts
evidence from its assigned Jenkins build and deploys only the verified digest
from the approved image repository. Supply an operator-reviewed
`--project-config` for managed schema 2 release checks. Without a reviewed
policy, the existing cloud evidence requirements apply. The current Jenkins
EKS preset uses port 8080 and `/actuator/health`. The cluster must already be
able to pull the image.

### Run a Jenkins preview against bootstrapped EKS

Run the EKS worker on the InfraPilot host with its database settings,
trusted kubeconfig, and the same Jenkins URL, user and API token used for
bootstrap. When the token was generated by InfraPilot, the worker automatically
uses the recorded token file for readiness, submission, polling, and report
retrieval. If the worker runs on another host, securely transfer the token
file and set `INFRAPILOT_JENKINS_TOKEN_FILE` to its local path. The file must
be owned by the worker and private. The dedicated preview job
comes from the approved manifest. Set `INFRAPILOT_JENKINS_REPOSITORY` to the
source repository that job is configured to build. The worker uses the Java
chart defaults of port 8080 and `/actuator/health` for this path.

The worker needs `bootstrap.json` and `terraform-output.json` from a
completed EKS-enabled bootstrap. If bootstrap ran elsewhere, transfer
those two files to a private directory on the worker host. The kubeconfig
context name must be the full ARN for the cluster in the Terraform
output. Use an existing preview namespace with the permissions verified
by `preflight-eks`. The cluster must be able to pull the approved image.

The configured job builds the requested SHA and archives
`infrapilot-build-report.json`. A newly generated Jenkinsfile produces schema
2 evidence for tests, JaCoCo, Trivy on the published image digest, and any
enabled SonarCloud, Snyk, or Artifactory checks. Start the worker with the
reviewed `project.json` from the same onboarding bundle. Keep that file
under operator control on the worker. InfraPilot records the approved
policy in each preview plan and checks the assigned build's report against
it before deployment.

```sh
infrapilot worker-jenkins-eks --bootstrap-run-dir /path/to/bootstrap-run \
  --context EXPECTED_EKS_CLUSTER_ARN --namespace infrapilot-preview \
  --image-repository APPROVED_REGISTRY_IMAGE_REPOSITORY \
  --project-config /path/to/project.json
```

For a dedicated preview job using an existing Jenkinsfile, pass the
manifest even when the script produces schema 1 evidence. Older setups
without a dedicated preview job can omit `--project-config`. The existing
example in `examples/jenkins-report-stage.groovy` describes that contract,
which requires tests, JaCoCo, Sonar, Snyk, and an image scan for the exact
published digest.

In a second shell, with the InfraPilot API running, submit the request.

```sh
infrapilot submit davidakud1-eng/dp-mywebapp FULL_APP_COMMIT_SHA --profile jenkins-eks
```

The worker records the Jenkins queue receipt, checks the report from the
assigned build, and deploys the approved digest with Helm. It verifies
rollout, the live image and application health. Keep the worker running
to process expiry and cleanup. The dashboard displays progress for the
run. Submit EKS requests from the CLI for this version.

## Generate a Spring Boot onboarding bundle

The dashboard's **Set up a project** wizard guides you through Application,
Platform, Delivery, and Review. It exports a ZIP for the Spring Boot,
Jenkins and EKS preset. It uses an existing Docker Hub
repository. An existing HTTPS Artifactory Maven repository is optional.
Artifactory uses the `artifactory-token` Jenkins credential configured
through Vault. The ZIP contains project settings and files for the
components you choose to generate.

In **Delivery**, choose **Generate an InfraPilot pipeline** to include a
Jenkinsfile. During GitHub publishing, InfraPilot proposes it as
`Jenkinsfile.infrapilot` in a draft pull request. **Read settings from app repository**
can fill empty SonarCloud and Snyk fields from literal settings on the app's
`main` branch. Set `INFRAPILOT_SNYK_ORGANIZATION` on the InfraPilot host to supply
a default if the repository has no readable Snyk organization. Review the
values and enter any remaining fields.

With generated Ansible, **Delivery → Jenkins job to create** lets you
choose the top-level Jenkins job name. A blank field uses the project name.
The chosen job name goes into the generated Ansible role and the bundle’s
bootstrap settings. With existing Ansible, Delivery looks in the pinned
Jenkins role defaults for InfraPilot-enabled jobs pointing to the selected
app repository. It displays a single match directly and opens an editable
field if several jobs match or the lookup cannot resolve a job. The
Jenkinsfile source is available regardless of the Terraform or Ansible
source choice.

For a generated Jenkinsfile, Jenkins publishes JUnit results after
`mvn clean test`. If enabled, Snyk scans dependencies next. Maven then
packages the Spring Boot JAR and generates JaCoCo coverage. Jenkins checks
the executable JAR's health endpoint, runs the SonarCloud quality gate if
enabled, and publishes the verified JAR to Artifactory if enabled.
The Docker build follows. Trivy scans the local image before anything is
pushed to Docker Hub. Jenkins then scans the pushed digest and archives
the release report.

Delivery and Review show the Jenkins installation names, credential IDs and
Vault variable names used by each selected integration. Generated Ansible
uses these mappings to configure the controller. Put the actual token values
in the encrypted Vault. For reused Ansible, **Validate setup** checks the
selected job and inspects the matching JCasC references in your checkout.

Use **Preview generated Jenkinsfile** in Review to render the script
used in the ZIP and GitHub publishing. Keep the ZIP's `project.json`
for the EKS worker, including when publishing only a Jenkinsfile draft PR.

The wizard sets up a dedicated preview job for all four combinations of
generated or existing Ansible and Jenkinsfiles. Delivery reads supported
settings from the selected sources. Review the job name, script path,
registry and credential mappings before publishing.

For generated pipelines, InfraPilot uses the same script path in the bundle,
draft pull request and preview job. Add the file to the app's main branch
before bootstrap. Reused Ansible checkouts keep their pinned source. During
bootstrap, a private working copy supplies the preview job separately from
the role's regular jobs. The preview job uses main and has no automatic
polling triggers. Bootstrap refuses to update a Jenkins job with another
owner's configuration.

With generated Ansible and an existing Jenkinsfile, confirm the detected
credential IDs and their matching Vault variables. Test Vault access after
confirming the Jenkins administration fields. Pass the downloaded
`project.json` to both bootstrap planning and the EKS worker. The manifest
supplies the preview job and script path to bootstrap and the job identity
to the worker. Each preview request still has to pass its release evidence
checks.

Choose **Use an existing Jenkins pipeline** if your job already builds the
selected commit and produces the InfraPilot report. Supply its Jenkinsfile
path on `main`. Setup validation checks the selected Ansible job's script
path and parameters, and checks the app file for `GIT_COMMIT`,
`INFRAPILOT_RUN_ID`, and an archive step for `infrapilot-build-report.json`.
A real preview build still has to produce a verified report. Reuse takes
its build configuration from the chosen pipeline. You can publish any new
platform repositories, and the app repository is left untouched.

Before generating Terraform or Ansible, set `INFRAPILOT_ONBOARDING_TEMPLATES`
to an absolute directory with local Git checkouts of `dp-platform-infra`
and `dp-ansible`. Fetch the pinned revisions in `infrapilot/onboarding.py`.
The generator reads those exact revisions and excludes the template Vault.
The generated Jenkinsfile comes from InfraPilot’s bundled application-pipeline
templates. Its build stages publish the image by digest and archive
evidence for InfraPilot to deploy. Bundle export runs locally without
querying GitHub or AWS.

The generated Terraform form loads the enabled EC2 regions from the AWS CLI
profile on the InfraPilot host. Selecting a region updates the Availability
Zone and existing EC2 key pair dropdowns. Choose two standard zones in a
region permitted for your EKS deployment. The lookups require the AWS CLI
and access to EC2 DescribeRegions, DescribeAvailabilityZones and
DescribeKeyPairs. The form shows the account returned by STS GetCallerIdentity.
If the lookup fails, the Ohio preset can still be used for offline validation
with a manually entered EC2 key pair name or a supplied public key.

Select an existing EC2 key pair from AWS or type its registered name.
Alternatively, select a local OpenSSH public key file (`.pub`) or paste an
`ssh-ed25519` or `ssh-rsa` public key. The file and paste options add an EC2
key-pair import to the generated Terraform. The bundle
and any generated Terraform repository contain the public key. Bootstrap
still takes the matching private key from the local path passed to
`bootstrap-apply --ssh-key-file`. Supply an existing state bucket in the
selected region and a restricted administration CIDR.

Choose an **AWS connection** in Platform to use the host credential chain
or a named AWS CLI profile. InfraPilot displays the resolved account and
identity, then lists state buckets in the selected region. **Load S3
buckets** uses read-only bucket listing and requires `s3:ListAllMyBuckets`
and an AWS CLI that supports regional S3 bucket listing. You can enter a
bucket name without that permission. **Verify bucket** checks accessibility,
expected ownership and region, and reports versioning when the role has
permission to read it. Discovery and verification do not create a
bucket or write Terraform state.

Review shows the state bucket and the key for the default Terraform
workspace. The bundle records that location in `project.json`. A generated
provider with a verified account is scoped to that account. The bootstrap
runner uses its own configured AWS credentials and still needs the S3
permissions required by the Terraform backend.
By default, Terraform resolves the region’s Amazon Linux 2023 x86-64 AMI
from the public Systems Manager parameter at plan time. The Terraform
identity needs `ssm:GetParameter` for the lookup. An explicit custom AMI ID
skips the lookup. The AMI dropdown also lists recent standard Amazon
Linux 2023 x86-64 releases in the selected AWS region, grouped by kernel.
Picking a release pins that regional AMI ID in Terraform. Loading the list
requires `ec2:DescribeImages`. Review the resolved instance AMI in the saved
plan.
Set instance types independently for the Jenkins controller, build agent,
Platform Ops, and managed EKS nodes using the four dropdowns. Each role
offers preset sizes and a custom instance type entry. Opening **Compute
settings** loads AWS offerings for the selected zones. **Refresh AWS compute
choices** reloads the AMIs and instance types. The lookup uses
`ec2:DescribeInstanceTypeOfferings` and `ec2:DescribeInstanceTypes` to find
x86-64 virtualized On-Demand types with EBS root and ENA support. Jenkins
and its build agent use the first zone, Platform Ops uses the second, and
the EKS suggestions include types offered in both. AWS offerings describe
where a type is sold. Capacity and account quota checks happen separately.

Under **Advanced platform settings**, set the minimum, desired and maximum
size of the generated EKS managed node group. The defaults are 1, 2 and 2.
Use whole counts with at least one desired node and keep the desired count
between the minimum and maximum. InfraPilot writes the counts to
`terraform.tfvars.json` as `eks_node_scaling`. The bounds do not enable
workload-based scaling. An existing Terraform source supplies its own counts.

Generated Terraform adds TCP 22 ingress on the build-agent and Platform Ops
security groups, with the Jenkins controller security group as the source.
Jenkins uses that private SSH connection to launch the agents.
Under **Use existing Terraform**, the **EKS in this Terraform source** check
reads the selected commit and root. It looks for EKS cluster resources, EKS
data lookups, and the standard AWS EKS module. It follows referenced local
modules within the repository. Other remote modules and external state can make
the result inconclusive. Use **Review** to check the current bootstrap handoff
and the Terraform plan to see what will actually run. To create EKS with the
InfraPilot template, choose **Use generated Terraform**.

During provisioning, choose the **EKS source for previews**. The option to
use EKS supplied by existing Terraform becomes available when the pinned
source reveals a cluster declaration or an EKS lookup. With generated
Terraform, the wizard can use the EKS cluster in its template.

With **Connect to an existing EKS cluster**, the selected Terraform supplies
the hosts. Provide an existing cluster ARN, kubeconfig context and preview
namespace. Bootstrap verifies those settings before applying the base plan
and the worker checks the same namespace identity. InfraPilot leaves cluster
add-on management to the owner of the attached cluster.

With **Create a separate EKS cluster**, the existing Terraform source still
supplies the hosts. InfraPilot saves a separate cluster plan, VPC and local
Terraform state and requires approval of both plans. Set the node instance
type and scaling, the AWS account and region, and restricted IPv4 CIDRs for
the runner. The separate template uses the original EKS IAM pattern, Pod
Identity, EBS CSI and load balancer controller policy. Bootstrap installs
the controller using a temporary kubeconfig scoped to the new cluster.
InfraPilot passes the chosen cluster identity to Ansible and disables the
legacy Kubernetes add-on roles during host setup on these two independent
paths. See the generated bundle for worker setup and the saved plan approvals.

When you choose existing Terraform and existing Ansible, the handoff uses
the project's own inventory. Under **Terraform-to-Ansible handoff**, select the
playbook and inventory or use the inventory configured by the checkout. To
override addresses, select a YAML inventory and map its existing host aliases
to non-sensitive Terraform outputs. Review checks both pinned sources and
lists the selected mappings. The runner checks the connections using the
inventory, then runs the playbook without injecting InfraPilot role variables.
Choose the project's Jenkins job and image repository in **Build setup**.
InfraPilot inspects the pinned playbook and its static imports and includes for
Jenkins role references. It can suggest jobs declared in local role defaults
that match the app repository and enable the InfraPilot parameters. Conditional
roles, dynamically selected files, and inventory overrides can affect what
actually runs. You can enter a job path directly if it is defined elsewhere.

To connect to existing Jenkins while reusing the playbook, select **Skip
tagged Jenkins plays and use existing Jenkins**. Enter a dedicated tag that
your playbook applies to every Jenkins setup play. InfraPilot checks the
pinned playbook for detected Jenkins role references outside those tagged
plays. Prefer a dedicated play for Jenkins setup so skipping it does not
skip unrelated configuration. The check covers recognized roles and static
includes; do not rely on it to identify Jenkins commands hidden in scripts
or other roles. Bootstrap checks the existing Jenkins job before applying
Terraform and passes the selected tag to Ansible.

For an existing pair, **Provision Jenkins with InfraPilot** creates a
separate managed controller and build agent using non-sensitive Terraform
outputs. Use dedicated Amazon Linux 2023 x86-64 hosts, controller-to-agent
private SSH, a runner Vault with the three requested credentials, and a
trusted Jenkins HTTPS endpoint configured separately. If the existing
playbook configures Jenkins, provide a verified skip tag for its Jenkins
plays. Download the bundle, place its generated Jenkinsfile on the app's
main branch through review, and run bootstrap with both source checkouts.
Once the existing playbook succeeds, a retry resumes at the managed Jenkins
installation. The existing Terraform source provisions the hosts.

When you choose existing Terraform and generated Ansible, use the standard
InfraPilot output if the source exports it. For a repository with different
output names, select **Map custom Terraform outputs**. Map the public and private
IPv4 addresses for the three existing bootstrap roles, the AWS region, and
the EKS name when Terraform supplies EKS. Paths can use nested keys and
zero-based list indexes. Review checks the declared root outputs and the
saved Terraform plan is checked again before apply. Bootstrap extracts
non-sensitive values from the applied outputs and saves normalized addresses
for the Jenkins/EKS worker.

Generated Terraform is paired with generated Ansible in new setup requests.
To reuse an existing playbook, select its matching Terraform source as well.

When existing Terraform supplies hosts for generated Ansible, bootstrap
checks reachability over SSH, the configured Python interpreter, passwordless
sudo, Amazon Linux 2023 on x86_64, systemd and the Python DNF bindings before
running the generated roles. A failed host check stops Ansible configuration.
Correct the host or its access and retry with the saved Terraform approval.

When using an existing Terraform source, check its effective agent rules
against the configured Jenkins launcher before bootstrapping.

The ZIP README describes the encrypted Vault and runtime configuration
required to bootstrap and queue the preview.

Choose **Use existing repository** independently for Terraform and Ansible
to reference a GitHub repo at a full commit SHA and a repository-relative
root directory. Use **Load repositories** to browse through the host's
signed-in GitHub CLI. Open the repository field’s dropdown to see loaded
choices, or type in the field to filter them or enter a repository manually. Use **Load branches**
to select a branch and pin its current
SHA, and **Load roots** to list Terraform roots at that commit. Ansible lists
roots with the InfraPilot inventory layout and suggests YAML files under
`playbooks/`. Choose the bootstrap playbook and enter the configured Jenkins
job name. You can enter repositories, SHAs, and paths manually. **Load
Jenkinsfiles from main** suggests Jenkinsfile names from the selected app.

The selected Ansible playbook is recorded in the bundle and checked by setup
validation. For a custom playbook the bundle instructions pass
`--ansible-playbook` when creating a bootstrap plan. Apply uses the selection
saved with that plan, and earlier plans keep the default `playbooks/site.yml`.

The wizard saves its form settings on the current browser and origin. Vault
passwords, pasted public keys, and uploaded file contents stay out of the
draft. Use **Clear saved draft** to erase the browser copy.

The export records existing sources in `project.json` and adds checkout
instructions and a directory for each generated component. Verify the
Terraform outputs and the Ansible playbook contract before bootstrap.
For an existing Terraform source, its AWS region, state, and compute
settings are read from that checkout when you run Terraform.

### GitHub connections on the InfraPilot host

Application setup shows the verified connection and its GitHub.com identity.
On a workstation with no connection configuration, use the active GitHub CLI
credential or the host's `GH_TOKEN`. With multiple accounts, an operator can
set `INFRAPILOT_GITHUB_CONNECTIONS` to a JSON object of named connections:

```json
{
  "personal": {"label": "Personal GitHub", "login": "YOUR-PERSONAL-LOGIN"},
  "preview": {
    "label": "Preview automation",
    "login": "YOUR-AUTOMATION-LOGIN",
    "token_env": "INFRAPILOT_GITHUB_TOKEN_PREVIEW"
  }
}
```

Each `login` is the GitHub.com user the credential must authenticate as.
Without `token_env`, InfraPilot uses that account's saved GitHub CLI
credential from the service user's environment without switching accounts.
Use a GitHub CLI version that supports `gh auth token --user --no-refresh`.
For an expired saved credential, reauthenticate outside InfraPilot. With
`token_env`, provision the named token variable to the service through the
host's secret configuration. The token stays on the host. Never put token
values in the connection JSON, the wizard, or a repository.

On Platform Ops, set the connection configuration and credential variables
for the `infrapilot` systemd service, then restart it. Install GitHub CLI on
that host. The wizard verifies the chosen account, optionally filters repos
by owner, and suggests likely Terraform and Ansible matches among the
repositories the credential can read. The bundle records the connection
name and login alongside the pinned source commits. GitHub publishing
binds its approval to that connection. Private Git checkouts still need
appropriate Git credentials on the runner.

Use **GitHub publishing review** on the onboarding page to review repo
destinations independently of bundle export. Sign in with `gh auth login`
in the environment that runs the API. The review uses read-only GitHub
requests to check the account, visible repo name conflicts, pinned
source files, and either the existing Jenkinsfile or the proposed pull request on `main`.
A name that is unavailable to your connection can still belong to a
private repo. Organization policy and branch rules govern whether the
proposed changes can be published. This screen prepares a review.

**Prepare publishing plan** shows the private repository destinations and
the files to publish. When generating a Jenkins pipeline, it also shows the
exact diff for the separate `Jenkinsfile.infrapilot` and confirmation opens a
draft app pull request. Generated Ansible points the Jenkins job at the
selected script path. If you reuse Ansible, verify that path in your
existing job configuration. The publish action uses the GitHub CLI
connection in the API's environment and keeps the app's existing
`Jenkinsfile` unchanged.

Use disposable private test repositories for the first live check.
If publishing stops partway, retry the same plan. InfraPilot recognizes
the repositories and draft branch created by that operation. Re-prepare
the same settings if the approval expires. Review the draft before
merging. Provisioning and deployment run through the separate bootstrap
and worker commands.

**Validate setup** inspects the selected files with sample EC2 addresses
before bootstrap. When generating the pipeline, choose **GitHub publication**
to check the Jenkins job against `Jenkinsfile.infrapilot` or **Downloaded
bundle** to check the ZIP’s `Jenkinsfile`. Reuse checks the selected path
on `main`. The check verifies the Terraform output contract, maps
fixture addresses through both inventories, and checks the Jenkins job
repository, script path, and parameters.

For each reused source, put a checkout named after the repo in
`INFRAPILOT_ONBOARDING_TEMPLATES` with a matching GitHub origin and the
selected commit available. The validator reads that commit locally. It
parses source files and does not run Terraform, Ansible, or Jenkins.
When you run bootstrap with generated Ansible, use your SSH agent or
provide the actual key path with `--ssh-key-file`.
