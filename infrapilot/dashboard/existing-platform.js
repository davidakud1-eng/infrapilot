(() => {
  const review = document.querySelector("#connection-review");
  const status = document.querySelector("#connection-status");
  const ready = document.querySelector("#connection-ready");
  const validate = document.querySelector("#validate-connection");
  const downloadButton = document.querySelector("#download-connection");
  let verified;
  let downloadedConnection;
  let revision = 0;
  const checksList = document.querySelector("#connection-checks");
  const contextInput = document.querySelector("#connection-context");
  const clusterInput = document.querySelector("#connection-cluster");
  const arnHelp = document.querySelector("#eks-arn-help");
  const defaultArnHelp = arnHelp.textContent;
  const setContexts = createSourceCombobox(document.querySelector("#eks-context-options"), contextInput);
  const setJobs = createSourceCombobox(document.querySelector("#jenkins-job-options"), document.querySelector("#connection-job"));
  let contexts = new Map();
  let inferredArn;

  function applyContextHint() {
    if (usesKindTarget()) return;
    const suggested = contexts.get(contextInput.value.trim());
    if (suggested) {
      if (!clusterInput.value || clusterInput.value === inferredArn) {
        clusterInput.value = inferredArn = suggested;
      }
      arnHelp.textContent = `Kubeconfig points to ${suggested}. Review checks it against AWS.`;
    } else {
      if (inferredArn && clusterInput.value === inferredArn) clusterInput.value = "";
      inferredArn = undefined;
      arnHelp.textContent = defaultArnHelp;
    }
  }

  contextInput.addEventListener("input", applyContextHint);

  function addLookup(buttonId, statusId, endpoint, receive) {
    const button = document.querySelector(buttonId);
    const feedback = document.querySelector(statusId);
    button.addEventListener("click", async () => {
      button.disabled = true;
      feedback.textContent = "Loading…";
      try {
        const result = await (await post(endpoint, {})).json();
        feedback.textContent = receive(result);
      } catch (error) {
        feedback.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  }

  addLookup("#load-eks-contexts", "#eks-context-status", "/onboarding/existing-eks-contexts", result => {
    contexts = new Map(result.contexts.map(entry => [entry.context, entry.cluster_arn]));
    if (!usesKindTarget()) {
      setContexts([...contexts.keys()]);
      const previousArn = clusterInput.value;
      applyContextHint();
      if (clusterInput.value !== previousArn) reset();
    }
    if (!contexts.size) return "No contexts found. Configure kubeconfig or enter an existing context.";
    return result.truncated
      ? "Showing the first 250 contexts. You can also enter a context manually."
      : "Open the context list or enter a context manually.";
  });

  addLookup("#load-jenkins-jobs", "#jenkins-controller-status", "/onboarding/existing-jenkins-jobs", result => {
    setJobs(result.jobs);
    const message = result.jobs.length
      ? "Open the job list or enter a path manually."
      : "No buildable jobs found in the returned list. You can enter a job path manually.";
    return `Connected to ${result.jenkins_url}. ${message}`;
  });

  const discovery = document.querySelector("#playbook-jenkins-discovery");
  const skipSettings = document.querySelector("#pair-jenkins-skip-settings");
  const jenkinsMode = form.elements.pair_jenkins_mode;
  const skipTag = form.elements.pair_jenkins_skip_tag;
  const managedSettings = document.querySelector("#pair-managed-jenkins");
  const jobLabel = document.querySelector('label[for="connection-job"]');
  const jobHelp = document.querySelector("#pair-jenkins-job-help");
  const imageHelp = document.querySelector("#pair-jenkins-image-help");
  const connectionHelp = document.querySelector("#pair-jenkins-connection-help");
  const imageInput = form.elements.image_repository;
  const loadJobs = document.querySelector("#load-jenkins-jobs");

  function validateManagedJenkinsFields() {
    const managed = usesExistingPair() && jenkinsMode.value === "managed";
    jobInput.setCustomValidity(managed && !/^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(jobInput.value.trim())
      ? "Enter a top-level name for the new Jenkins job." : "");
    imageInput.setCustomValidity(managed && !/^docker\.io\/[a-z0-9]+(?:[._-][a-z0-9]+)*\/[a-z0-9]+(?:[._-][a-z0-9]+)*$/.test(imageInput.value.trim())
      ? "Enter a Docker Hub repository such as docker.io/company/app." : "");
  }

  const discoveryStatus = document.querySelector("#playbook-jenkins-status");
  const playbookJobs = document.querySelector("#playbook-jenkins-jobs");
  const checkPlaybook = document.querySelector("#check-playbook-jenkins");
  const jobInput = document.querySelector("#connection-job");
  const buildPanel = discovery.closest("[data-setup-panel]");
  const playbookFields = ["repository", "ansible_repository", "ansible_commit", "ansible_directory", "ansible_playbook"];
  let sourceKey;
  let requestedKey;
  let discoveryRevision = 0;

  function playbookSource() {
    const fields = form.elements;
    return {
      repository: fields.repository.value.trim(),
      existing_ansible: {
        repository: fields.ansible_repository.value.trim(),
        commit: fields.ansible_commit.value.trim().toLowerCase(),
        directory: fields.ansible_directory.value.trim(),
        playbook: fields.ansible_playbook.value.trim(),
      },
      github_connection: verifiedConnection,
    };
  }

  function showPlaybookJobs(result) {
    if (result.status === "detected") {
      const paths = [...new Set(result.references.map(entry => entry.path))];
      const source = paths.slice(0, 3).join(", ") + (paths.length > 3 ? " and other files" : "");
      const jobs = jenkinsMode.value !== "playbook"
        ? " The selected tag is checked in Review."
        : result.jobs.length
        ? " Choose a job from the role defaults below."
        : " Enter the job path if your project defines it elsewhere.";
      discoveryStatus.textContent = `Jenkins role referenced in ${source}.${jobs}`;
    } else if (result.status === "inconclusive") {
      discoveryStatus.textContent = "Jenkins could not be confirmed from the playbook files checked. Some imports or role names could not be resolved. Enter the job path manually.";
    } else {
      discoveryStatus.textContent = "No Jenkins role reference found in the playbook files checked. Enter a job path or load jobs from the configured Jenkins controller.";
    }
    playbookJobs.replaceChildren(...result.jobs.map(name => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button subtle";
      button.textContent = `Use ${name}`;
      button.addEventListener("click", () => {
        jobInput.value = name;
        jobInput.dispatchEvent(new Event("input", {bubbles: true}));
        jobInput.focus();
      });
      return button;
    }));
    playbookJobs.hidden = jenkinsMode.value !== "playbook" || !result.jobs.length;
  }

  async function inspectPlaybook({refresh = false} = {}) {
    const pair = usesExistingPair();
    discovery.hidden = !pair;
    jenkinsMode.disabled = !pair;
    const managed = pair && jenkinsMode.value === "managed";
    managedSettings.hidden = managedSettings.disabled = !managed;
    skipSettings.hidden = skipTag.disabled = !pair || jenkinsMode.value === "playbook";
    skipTag.required = pair && jenkinsMode.value === "skip";
    document.querySelector("#pair-jenkins-skip-help").textContent = managed
      ? "If the existing playbook configures Jenkins, tag those plays and enter the tag here."
      : "Use a tag on every play that configures Jenkins. The whole tagged play is skipped.";
    loadJobs.hidden = managed;
    jobLabel.textContent = managed ? "New Jenkins job name" : "Jenkins job path";
    jobHelp.textContent = managed ? "InfraPilot creates this job on the new controller." : "Include the folder path if the job is in a folder.";
    imageHelp.textContent = managed ? "Enter a Docker Hub repository such as docker.io/company/app." : "Enter the registry and repository without a tag or digest.";
    connectionHelp.textContent = managed ? "Configure HTTPS for the new controller before bootstrap verifies Jenkins." : "Use the Jenkins HTTPS connection configured on the machine running InfraPilot.";
    validateManagedJenkinsFields();
    const source = pair ? playbookSource() : undefined;
    const key = JSON.stringify(source);
    if (sourceKey !== key) {
      sourceKey = key;
      requestedKey = undefined;
      discoveryRevision++;
      checkPlaybook.disabled = false;
      playbookJobs.replaceChildren();
      playbookJobs.hidden = true;
      discoveryStatus.textContent = "";
    }
    if (!pair || buildPanel.hidden) return;
    if (!source.github_connection) {
      discoveryStatus.textContent = "Verify the GitHub connection in Application to inspect the playbook. You can also enter the Jenkins job manually.";
      checkPlaybook.disabled = true;
      return;
    }
    if (!refresh && requestedKey === key) return;
    requestedKey = key;
    const current = ++discoveryRevision;
    discoveryStatus.textContent = "Checking the pinned Ansible playbook…";
    checkPlaybook.disabled = true;
    playbookJobs.hidden = true;
    try {
      const response = await post("/onboarding/jenkins-job-choices", source);
      const result = await response.json();
      if (current === discoveryRevision) showPlaybookJobs(result);
    } catch (error) {
      if (current === discoveryRevision) discoveryStatus.textContent = error.message;
    } finally {
      if (current === discoveryRevision) checkPlaybook.disabled = false;
    }
  }

  jobInput.addEventListener("input", validateManagedJenkinsFields);
  imageInput.addEventListener("input", validateManagedJenkinsFields);
  jenkinsMode.addEventListener("change", () => inspectPlaybook({refresh: true}));
  checkPlaybook.addEventListener("click", () => inspectPlaybook({refresh: true}));
  for (const event of ["infrapilot:setup-step", "infrapilot:setup-path", "infrapilot:github-verified", "infrapilot:github-changed"]) {
    document.addEventListener(event, () => inspectPlaybook());
  }
  form.addEventListener("input", event => {
    if (playbookFields.includes(event.target.name) && buildPanel.hidden) inspectPlaybook();
  });
  form.addEventListener("change", event => {
    if (playbookFields.includes(event.target.name) || ["terraform_mode", "ansible_mode"].includes(event.target.name)) {
      inspectPlaybook();
    }
  });
  inspectPlaybook();

  function showChecks(checks) {
    checksList.hidden = !checks;
    checksList.replaceChildren();
    if (!checks) return;
    const labels = {
      cluster: usesKindTarget() ? "Local kind context" : "EKS cluster and kubeconfig",
      namespace: "Namespace access", jenkins: "Jenkins job and parameters",
      workflow: "Approved GitHub Actions workflow", registry: "Registry pull secret",
    };
    const states = {passed: "Passed", failed: "Failed", skipped: "Waiting"};
    for (const [key, check] of Object.entries(checks)) {
      const label = labels[key];
      const item = document.createElement("li");
      const title = document.createElement("strong");
      const state = document.createElement("span");
      title.textContent = label;
      state.dataset.checkStatus = check.status;
      state.textContent = states[check.status];
      item.append(title, state);
      if (check.detail) {
        const detail = document.createElement("p");
        detail.textContent = check.detail;
        item.append(detail);
      }
      checksList.append(item);
    }
  }

  function settings() {
    const fields = new FormData(form);
    const keys = ["repository", "context", "namespace"];
    if (!usesKindTarget()) keys.push("cluster_arn");
    if (usesGitHubActions()) keys.push("image_pull_secret");
    else keys.push("jenkins_job", "image_repository");
    return Object.fromEntries(keys.map(key => [key, fields.get(key)?.trim() || ""])
      .filter(([key, value]) => key !== "image_pull_secret" || value));
  }

  function showReview() {
    if (!usesExistingPlatform() || setupStep !== reviewStep) return;
    const values = verified ?? settings();
    const entries = [
      ["Application repository", values.repository],
      ["Preview duration", `${form.elements.duration.value} hours`],
      ["Build provider", usesGitHubActions() ? "GitHub Actions" : "Jenkins"],
      ["Deployment target", usesKindTarget() ? "kind" : "EKS"],
      ["Kubeconfig context", values.context],
      ["Preview namespace", values.namespace],
    ];
    if (!usesKindTarget()) entries.push(["EKS cluster ARN", values.cluster_arn]);
    if (usesGitHubActions()) {
      if (values.image_pull_secret) entries.push(["Registry pull secret", values.image_pull_secret]);
      if (verified) entries.push(
        ["Catalog project", verified.project_name],
        ["Workflow", `${verified.workflow_repository} · ${verified.workflow_path}`],
        ["Workflow revision", verified.workflow_sha],
        ["Image repository", verified.image_repository],
      );
    } else {
      entries.push(["Jenkins job", values.jenkins_job],
        ["Image repository", values.image_repository]);
      if (verified) entries.push(["Jenkins endpoint", verified.jenkins_url]);
    }
    renderSummary(review, entries);
  }

  function reset() {
    revision++;
    verified = downloadedConnection = undefined;
    ready.hidden = true;
    validate.disabled = false;
    status.textContent = "";
    status.removeAttribute("data-result");
    showChecks();
    showReview();
  }

  function previewProfile() {
    if (usesGitHubActions()) return usesKindTarget() ? "github-actions-kind" : "github-actions-eks";
    return usesKindTarget() ? "jenkins-kind-connected" : "jenkins-eks";
  }

  function connectionFilename() {
    const files = {"jenkins-eks": "existing-platform.json", "jenkins-kind-connected": "jenkins-kind.json",
      "github-actions-eks": "github-actions-eks.json"};
    return files[previewProfile()];
  }

  function showNextSteps(actions) {
    const profile = previewProfile();
    const command = downloadedConnection
      ? `infrapilot worker-${profile} --connection-config ${connectionFilename()}`
      : `infrapilot worker-github-actions-kind --context ${verified.context} --namespace ${verified.namespace}`
        + (verified.image_pull_secret ? ` --image-pull-secret ${verified.image_pull_secret}` : "");
    document.querySelector("#connection-worker-command").textContent = command;
    document.querySelector("#connection-next-instructions").textContent = downloadedConnection
      ? "Download the settings and start the worker on the machine with the verified connection. Then open Preview runs and enter the app commit."
      : "Start the worker on the machine with the verified kind context and approved GitHub workflow settings. Then open Preview runs and enter the app commit.";
    const params = new URLSearchParams({
      profile, hours: form.elements.duration.value,
      ...(actions ? {project: verified.project_id} : {repository: verified.repository}),
    });
    document.querySelector("#connection-preview-link").href = `/dashboard?${params}`;
    downloadButton.hidden = !downloadedConnection;
    ready.hidden = false;
  }

  document.addEventListener("infrapilot:setup-step", showReview);
  document.addEventListener("infrapilot:setup-path", () => {
    const kind = usesKindTarget();
    contextInput.parentElement.querySelector(".source-combobox-toggle").hidden = kind;
    if (kind) setContexts([]);
    else {
      setContexts([...contexts.keys()]);
      applyContextHint();
    }
    reset();
  });
  form.addEventListener("input", event => {
    if (event.target.closest("[data-connected-only]") || ["repository", "duration"].includes(event.target.name)) reset();
  });

  document.addEventListener("infrapilot:validate-connection", async () => {
    if (validate.disabled) return;
    reset();
    const submitted = revision;
    const actions = usesGitHubActions();
    const kind = usesKindTarget();
    const provider = actions ? "GitHub Actions" : "Jenkins";
    const target = kind ? "kind" : "EKS";
    validate.disabled = true;
    status.textContent = `Checking ${provider} and ${target}…`;
    try {
      const endpoint = actions && kind
        ? "/onboarding/check-github-actions-kind"
        : `/onboarding/review-existing-${actions ? "github-actions" : "jenkins"}-${target.toLowerCase()}`;
      const result = await (await post(endpoint, settings())).json();
      if (submitted !== revision) return;
      if (result.checks) {
        showChecks(result.checks);
        if (!result.connection) {
          status.dataset.result = "error";
          status.textContent = "Resolve the connection checks before continuing.";
          return;
        }
        downloadedConnection = result.connection;
      }
      verified = downloadedConnection ? {...downloadedConnection, ...result.workflow} : result;
      showReview();
      showNextSteps(actions);
      status.dataset.result = "success";
      status.textContent = `${provider} and ${target} verified.`;
    } catch (error) {
      if (submitted === revision) {
        status.dataset.result = "error";
        status.textContent = error.message;
      }
    } finally {
      if (submitted === revision) validate.disabled = false;
    }
  });

  downloadButton.addEventListener("click", () => {
    if (!downloadedConnection) return;
    const download = document.createElement("a");
    download.href = URL.createObjectURL(new Blob([JSON.stringify(downloadedConnection, null, 2) + "\n"], {type: "application/json"}));
    download.download = connectionFilename();
    download.click();
    setTimeout(() => URL.revokeObjectURL(download.href), 1000);
  });
})();
