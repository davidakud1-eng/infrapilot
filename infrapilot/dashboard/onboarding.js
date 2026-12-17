const form = document.querySelector("#onboarding-form");
const artifactMode = form.elements.artifact_mode;
const status = document.querySelector("#onboarding-status");
const button = document.querySelector("#generate");
const validateButton = document.querySelector("#validate-setup");
const validationStatus = document.querySelector("#validation-status");
const validationResult = document.querySelector("#validation-result");
let validationRevision = 0;
const reviewButton = document.querySelector("#review-github");
const reviewStatus = document.querySelector("#github-review-status");
const reviewResult = document.querySelector("#github-review-result");
const githubDestinations = document.querySelector("#github-destinations");
const prepareButton = document.querySelector("#prepare-publish");
const publishButton = document.querySelector("#confirm-publish");
const publishStatus = document.querySelector("#publish-status");
const publishResult = document.querySelector("#publish-result");
const publishActions = document.querySelector("#publish-actions");
const publishActionStatus = document.querySelector("#publish-action-status");
const publishLabel = publishButton.textContent;
const prepareLabel = prepareButton.textContent;
const publishLinks = document.querySelector("#publish-links");
let confirmedPlan;
let publishInProgress = false;
let reviewRevision = 0;
const terraformMode = form.elements.terraform_mode;
const ansibleMode = form.elements.ansible_mode;
const sourceFields = {
  terraform: document.querySelector("#existing-terraform-fields"),
  ansible: document.querySelector("#existing-ansible-fields"),
};
const terraformSettings = document.querySelector("#generated-terraform-fields");
const ansibleSettings = document.querySelector("#generated-ansible-fields");
const awsRegion = form.elements.region;
const awsStatus = document.querySelector("#aws-options-status");
const awsRegions = document.querySelector("#aws-regions");
const awsZones = document.querySelector("#aws-zones");
const awsKeyPairs = document.querySelector("#aws-key-pairs");
let lastRegion = awsRegion.value;
let awsRevision = 0;
const computeStatus = document.querySelector("#compute-options-status");
const computeLists = {
  first_zone: document.querySelector("#compute-first"),
  second_zone: document.querySelector("#compute-second"),
  both_zones: document.querySelector("#compute-both"),
};
const exampleInstanceTypes = ["t3.medium", "t3.large", "t3.xlarge", "m6i.large", "m6i.xlarge", "c6i.large"];
let computeRevision = 0;
const instanceTypeHelp = "Use an EC2 instance type such as t3.medium or m6i.large.";
const formatHelp = {
  name: "Use a lowercase name such as payments-api.",
  github_owner: "Enter the GitHub account or organization name.",
  repository: "Use owner/repository, for example davidakud1-eng/dp-mywebapp.",
  environment: "Use a lowercase name such as preview.",
  state_bucket: "Use the S3 bucket name with lowercase letters, digits, or hyphens.",
  region: "Use a region code such as us-east-2.",
  az_a: "Use a standard Availability Zone such as us-east-2a.",
  az_b: "Use a standard Availability Zone such as us-east-2b.",
  host_type: instanceTypeHelp,
  build_agent_type: instanceTypeHelp,
  ops_type: instanceTypeHelp,
  eks_node_type: instanceTypeHelp,
  ami_id: "Use an AMI ID such as ami-028ba4d4ccb4b7b72.",
  dockerhub_repository: "Use a lowercase namespace/image name.",
  repository_url: "Use the HTTPS URL of the Artifactory Maven repository.",
};

function updateArtifactFields() {
  const enabled = artifactMode.value === "artifactory";
  for (const field of form.querySelectorAll("[data-artifactory]")) {
    field.hidden = !enabled;
    const input = field.querySelector("input");
    input.disabled = !enabled;
    input.required = enabled;
  }
}

function updateSourceFields() {
  const useExistingTerraform = terraformMode.value === "existing";
  const useExistingAnsible = ansibleMode.value === "existing";
  sourceFields.terraform.hidden = sourceFields.terraform.disabled = !useExistingTerraform;
  sourceFields.ansible.hidden = sourceFields.ansible.disabled = !useExistingAnsible;
  terraformSettings.hidden = terraformSettings.disabled = useExistingTerraform;
  ansibleSettings.hidden = form.elements.dockerhub_username.disabled = useExistingAnsible;
  githubDestinations.hidden = useExistingTerraform && useExistingAnsible;
}

terraformMode.addEventListener("change", updateSourceFields);
ansibleMode.addEventListener("change", updateSourceFields);
updateSourceFields();

artifactMode.addEventListener("change", updateArtifactFields);
updateArtifactFields();

function validationMessage(error) {
  const field = error.loc.at(-1);
  const source = {existing_terraform: "terraform", existing_ansible: "ansible"}[error.loc[1]];
  const inputName = source ? `${source}_${field}`
    : ({repository_url: "artifact_url", username: "artifact_user"}[field] ?? field);
  const input = form.elements.namedItem(inputName);
  const label = input?.labels?.[0]?.textContent ?? "Project settings";
  const message = error.type === "string_pattern_mismatch"
    ? (formatHelp[field] ?? "Check the format and remove any spaces inside the value.")
    : error.msg.replace(/^Value error, /, "");
  return `${label} — ${message.replace(/\.$/, "")}.`;
}

function readSettings() {
  for (const input of form.querySelectorAll("input")) {
    input.value = input.value.trim();
  }
  const {
    artifact_mode, artifact_url, artifact_user, terraform_mode, ansible_mode, github_owner, github_visibility,
    validation_target,
    terraform_repository, terraform_commit, terraform_directory,
    ansible_repository, ansible_commit, ansible_directory, ansible_jenkins_job, ...settings
  } = Object.fromEntries(new FormData(form));
  if (terraform_mode === "existing") {
    settings.existing_terraform = {
      repository: terraform_repository, commit: terraform_commit.toLowerCase(), directory: terraform_directory,
    };
  }
  if (ansible_mode === "existing") {
    settings.existing_ansible = {
      repository: ansible_repository, commit: ansible_commit.toLowerCase(),
      directory: ansible_directory, jenkins_job: ansible_jenkins_job,
    };
  }
  if (!settings.ami_id) delete settings.ami_id;
  settings.duration = Number(settings.duration);
  if (artifact_mode === "artifactory") {
    settings.artifactory = {repository_url: artifact_url, username: artifact_user};
  }
  return settings;
}

async function post(path, data) {
  const response = await fetch(path, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
  if (!response.ok) {
    const {detail} = await response.json();
    const description = Array.isArray(detail) ? detail.map(validationMessage).join(" ") : detail;
    throw new Error(description || "The onboarding request could not be completed.");
  }
  return response;
}

function setAwsSuggestions(list, values) {
  list.replaceChildren(...values.map(value => new Option(value)));
}

function resetComputeChoices() {
  computeRevision++;
  for (const list of Object.values(computeLists)) setAwsSuggestions(list, exampleInstanceTypes);
  computeStatus.textContent = "Load AWS offerings for the selected zones, or enter instance types manually.";
}

function computeLocation() {
  return new URLSearchParams({
    region: awsRegion.value.trim(),
    az_a: form.elements.az_a.value.trim(),
    az_b: form.elements.az_b.value.trim(),
  });
}

async function loadComputeChoices(event) {
  const button = event.currentTarget;
  const location = computeLocation();
  const revision = ++computeRevision;
  button.disabled = true;
  computeStatus.textContent = "Reading instance type offerings from AWS…";
  try {
    const response = await post(`/onboarding/aws-instance-types?${location}`, {});
    const options = await response.json();
    if (revision !== computeRevision || String(location) !== String(computeLocation())) return;
    for (const [placement, list] of Object.entries(computeLists)) {
      setAwsSuggestions(list, options[placement]);
    }
    computeStatus.textContent = `Found ${options.first_zone.length} types for Jenkins, `
      + `${options.second_zone.length} for Platform Ops, and ${options.both_zones.length} across both EKS zones.`;
  } catch (error) {
    if (revision === computeRevision) computeStatus.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

resetComputeChoices();
for (const zone of [form.elements.az_a, form.elements.az_b]) {
  zone.addEventListener("change", resetComputeChoices);
}
document.querySelector("#load-compute-options").addEventListener("click", loadComputeChoices);

awsRegion.addEventListener("change", () => {
  if (awsRegion.value.trim() === lastRegion) return;
  lastRegion = awsRegion.value.trim();
  awsRevision++;
  form.elements.az_a.value = "";
  form.elements.az_b.value = "";
  form.elements.key_pair.value = "";
  setAwsSuggestions(awsZones, []);
  setAwsSuggestions(awsKeyPairs, []);
  resetComputeChoices();
  awsStatus.textContent = "Load zones and key pairs for this region, or enter their names.";
});

async function loadAwsChoices(loadRegions, button) {
  const region = awsRegion.value.trim();
  if (!loadRegions && !/^[a-z]{2}-[a-z]+-[0-9]+$/.test(region)) {
    awsStatus.textContent = "Enter an AWS region code first.";
    return;
  }
  const revision = ++awsRevision;
  button.disabled = true;
  awsStatus.textContent = "Reading available choices from AWS…";
  try {
    const suffix = loadRegions ? "" : `?region=${encodeURIComponent(region)}`;
    const choices = await (await post(`/onboarding/aws-options${suffix}`, {})).json();
    if (revision !== awsRevision || (!loadRegions && region !== awsRegion.value.trim())) return;
    if (loadRegions) {
      setAwsSuggestions(awsRegions, choices.regions);
      awsStatus.textContent = `${choices.regions.length} enabled EC2 regions in AWS account ${choices.account}.`;
    } else {
      setAwsSuggestions(awsZones, choices.zones);
      setAwsSuggestions(awsKeyPairs, choices.key_pairs);
      const keyStatus = choices.key_pairs.length ? `${choices.key_pairs.length} key pairs` : "no key pairs";
      awsStatus.textContent = `${region} has ${choices.zones.length} available zones and ${keyStatus}.`;
    }
  } catch (error) {
    if (revision === awsRevision) awsStatus.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

document.querySelector("#load-aws-regions").addEventListener("click", event =>
  loadAwsChoices(true, event.currentTarget));
document.querySelector("#load-aws-options").addEventListener("click", event =>
  loadAwsChoices(false, event.currentTarget));

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const settings = readSettings();

  button.disabled = true;
  status.textContent = "Generating bundle…";
  try {
    const response = await post("/onboarding/bundle", settings);

    const download = document.createElement("a");
    download.href = URL.createObjectURL(await response.blob());
    download.download = `${settings.name}-${settings.environment}-onboarding.zip`;
    download.click();
    setTimeout(() => URL.revokeObjectURL(download.href), 1000);
    status.textContent = "Bundle generated.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function appendText(parent, tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  parent.append(element);
  return element;
}

function appendChecks(parent, checks) {
  if (checks.length === 0) return;
  const list = document.createElement("ul");
  const labels = {passed: "Verified", review: "Review", blocked: "Blocked"};
  for (const item of checks) {
    appendText(list, "li", `${labels[item.status]} — ${item.detail}`);
  }
  parent.append(list);
}

function showValidation(result) {
  const labels = {passed: "Passed", blocked: "Blocked", needs_checkout: "Local checkout needed"};
  for (const check of result.checks) {
    appendText(validationResult, "h3", check.component);
    appendText(validationResult, "p", `${labels[check.status]} — ${check.detail}`);
    if (check.sample_hosts) {
      const list = document.createElement("ul");
      for (const [host, addresses] of Object.entries(check.sample_hosts.dev)) {
        const production = check.sample_hosts.prod[host].ansible_host;
        appendText(list, "li", `${host} · Initial ${addresses.ansible_host} · Platform Ops ${production}`);
      }
      validationResult.append(list);
    }
  }
}

validateButton.addEventListener("click", async () => {
  if (!form.reportValidity()) return;
  const current = ++validationRevision;
  const target = form.elements.validation_target.value;
  validateButton.disabled = true;
  validateButton.textContent = "Validating setup…";
  validationResult.replaceChildren();
  validationStatus.textContent = "Checking the selected files with sample addresses…";
  try {
    const response = await post(`/onboarding/validate?target=${encodeURIComponent(target)}`, readSettings());
    const result = await response.json();
    if (current === validationRevision) {
      showValidation(result);
      validationStatus.textContent = result.checks.every(check => check.status === "passed")
        ? "Offline setup validation passed."
        : "Offline validation finished. Review the checks below.";
    }
  } catch (error) {
    if (current === validationRevision) validationStatus.textContent = error.message;
  } finally {
    validateButton.disabled = false;
    validateButton.textContent = "Validate setup";
  }
});

function showReview(result) {
  const destination = result.owner ? ` · Destination: ${result.owner}` : "";
  appendText(reviewResult, "p", `GitHub connection: ${result.login}${destination}`);
  appendChecks(reviewResult, result.owner_checks);
  for (const entry of result.entries) {
    appendText(reviewResult, "h3", `${entry.component} · ${entry.repository}`);
    const description = {
      create: `Proposed new ${entry.visibility} repository`,
      reuse: `Reuse commit ${entry.commit ?? ""} · Directory ${entry.directory ?? ""}`,
      pull_request: `Proposed pull request for ${entry.path ?? ""} on ${entry.branch ?? ""}`,
    };
    appendText(reviewResult, "p", description[entry.action]);
    if (entry.jenkins_job) appendText(reviewResult, "p", `Jenkins job: ${entry.jenkins_job}`);
    appendChecks(reviewResult, entry.checks);
  }
}

form.addEventListener("input", () => {
  validationRevision++;
  validationResult.replaceChildren();
  validationStatus.textContent = "";
  reviewRevision++;
  reviewResult.replaceChildren();
  reviewStatus.textContent = "";
  confirmedPlan = undefined;
  if (!publishInProgress) {
    publishResult.replaceChildren();
    publishLinks.replaceChildren();
    publishStatus.textContent = "";
    publishActionStatus.textContent = "";
    publishActions.hidden = publishButton.disabled = true;
  }
});

reviewButton.addEventListener("click", async () => {
  const {name, repository, existing_terraform, existing_ansible} = readSettings();
  const current = ++reviewRevision;
  reviewResult.replaceChildren();
  reviewStatus.textContent = "Checking GitHub…";
  reviewButton.disabled = true;
  try {
    const response = await post("/onboarding/github-review", {
      name, repository, existing_terraform, existing_ansible,
      github_owner: githubDestinations.hidden ? undefined : form.elements.github_owner.value || undefined,
      visibility: form.elements.github_visibility.value,
    });
    const result = await response.json();
    if (current === reviewRevision) {
      showReview(result);
      reviewStatus.textContent = "Read-only review complete.";
    }
  } catch (error) {
    if (current === reviewRevision) reviewStatus.textContent = error.message;
  } finally {
    reviewButton.disabled = false;
  }
});

function showPublishPlan(plan) {
  appendText(publishResult, "p", `Publishing as ${plan.login}`);
  for (const repo of plan.repositories) {
    const action = plan.existing_repositories.includes(repo)
      ? "Use private repository already created for this plan" : "Create private repository";
    appendText(publishResult, "p", `${action} · ${repo}`);
  }
  for (const repo of plan.reused) appendText(publishResult, "p", `Reuse existing repository ${repo}`);
  appendText(publishResult, "p", `Open a draft pull request in ${plan.app} (${plan.app_visibility}) for ${plan.pipeline_path}.`);
  if (plan.existing_ansible) {
    appendText(publishResult, "p", `Configure the existing Ansible-managed Jenkins job to use ${plan.pipeline_path} if you adopt it.`);
  }
  const diff = appendText(publishResult, "pre", plan.diff);
  diff.classList.add("publish-diff");
}

prepareButton.addEventListener("click", async () => {
  if (!form.reportValidity()) return;
  const settings = readSettings();
  const current = ++reviewRevision;
  const payload = {
    settings,
    github_owner: githubDestinations.hidden ? undefined : form.elements.github_owner.value || undefined,
    visibility: githubDestinations.hidden ? "private" : form.elements.github_visibility.value,
  };
  confirmedPlan = undefined;
  publishActions.hidden = publishButton.disabled = true;
  prepareButton.disabled = true;
  prepareButton.textContent = "Preparing publishing plan…";
  publishButton.textContent = publishLabel;
  delete publishButton.dataset.publishState;
  publishResult.replaceChildren();
  publishLinks.replaceChildren();
  publishStatus.textContent = "Preparing publishing plan…";
  publishActionStatus.textContent = "";
  try {
    const response = await post("/onboarding/github-publish-preview", payload);
    const plan = await response.json();
    if (current === reviewRevision) {
      confirmedPlan = {...payload, approval: plan.approval};
      showPublishPlan(plan);
      publishStatus.textContent = "Review these changes before publishing.";
      publishActions.hidden = publishButton.disabled = false;
    }
  } catch (error) {
    if (current === reviewRevision) publishStatus.textContent = error.message;
  } finally {
    prepareButton.disabled = false;
    prepareButton.textContent = prepareLabel;
  }
});

publishButton.addEventListener("click", async () => {
  if (publishInProgress) return;
  if (!confirmedPlan) {
    publishActionStatus.textContent = "Prepare the publishing plan again before confirming.";
    return;
  }
  const plan = confirmedPlan;
  publishInProgress = true;
  prepareButton.disabled = publishButton.disabled = true;
  publishButton.textContent = "Publishing to GitHub…";
  publishButton.dataset.publishState = "busy";
  publishButton.setAttribute("aria-busy", "true");
  publishActionStatus.textContent = "GitHub is processing the confirmed plan. Keep this tab open.";
  try {
    const response = await post("/onboarding/github-publish", plan);
    const result = await response.json();
    publishLinks.replaceChildren();
    for (const [label, href] of [
      ...result.repositories.map(url => [
        result.reused_repositories.includes(url) ? "Existing private repository" : "Private repository", url,
      ]),
      [result.reused_pull_request ? "Existing pull request" : "Draft pull request", result.pull_request],
    ]) {
      const line = document.createElement("p");
      const link = appendText(line, "a", `${label} · ${href}`);
      link.href = href;
      publishLinks.append(line);
    }
    confirmedPlan = undefined;
    const alreadyPublished = result.reused_pull_request
      && result.reused_repositories.length === result.repositories.length;
    publishButton.textContent = alreadyPublished ? "Already published" : "Published";
    publishButton.dataset.publishState = "complete";
    publishStatus.textContent = "";
    publishActionStatus.textContent = alreadyPublished
      ? "This plan was already published. The links below are the existing GitHub results."
      : "GitHub publishing complete. The links below open the repository and pull request results.";
  } catch (error) {
    publishButton.textContent = "Retry publishing";
    publishButton.dataset.publishState = "error";
    publishActionStatus.textContent = `${error.message} Check GitHub for partial results before retrying.`;
    publishActions.hidden = publishButton.disabled = confirmedPlan !== plan;
    if (confirmedPlan !== plan) publishStatus.textContent = publishActionStatus.textContent;
  } finally {
    publishButton.removeAttribute("aria-busy");
    publishInProgress = false;
    prepareButton.disabled = false;
  }
});
