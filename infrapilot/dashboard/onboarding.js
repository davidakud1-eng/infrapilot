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
const firstZone = form.elements.az_a;
const secondZone = form.elements.az_b;
const existingKey = form.elements.key_pair;
const keySource = form.elements.key_source;
const publicKeyText = form.elements.ssh_public_key;
const publicKeyFile = document.querySelector("#public-key-file");
const registeredKeyHelp = document.querySelector("#registered-key-help");
const publicKeyHelp = document.querySelector("#public-key-help");
let publicKeyFromFile;
let fileRevision = 0;
let availableZones = ["us-east-2a", "us-east-2b"];
let awsAccount;
let awsRevision = 0;
const computeDetails = document.querySelector("#compute-settings");
const computeStatus = document.querySelector("#compute-options-status");
const computeRefresh = document.querySelector("#load-compute-options");
const computeSelectors = [...form.querySelectorAll("[data-compute-placement]")];
const amiMode = form.elements.ami_mode;
const regionalAmis = document.querySelector("#regional-ami-options");
const amiStatus = document.querySelector("#ami-options-status");
let amiRegion = awsRegion.value;
let loadedAmiRegion;
let pendingAmiRegion;
let amiRevision = 0;
const exampleInstanceTypes = ["t3.medium", "t3.large", "t3.xlarge", "m6i.large", "m6i.xlarge", "c6i.large"];
let computeRevision = 0;
let loadedComputeLocation;
let pendingComputeLocation;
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
  for (const input of form.querySelectorAll("input:not([type=file])")) {
    input.value = input.value.trim();
  }
  const {
    artifact_mode, artifact_url, artifact_user, terraform_mode, ansible_mode, github_owner, github_visibility,
    validation_target, key_source, manual_key_pair, ami_mode,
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
  if (key_source === "manual") settings.key_pair = manual_key_pair;
  if (key_source === "file") settings.ssh_public_key = publicKeyFromFile;
  if (key_source === "paste") settings.ssh_public_key = publicKeyValue(publicKeyText.value);
  if (ami_mode?.startsWith("ami-")) settings.ami_id = ami_mode;
  else if (ami_mode !== "custom") delete settings.ami_id;
  for (const select of computeSelectors) {
    const manualField = `${select.name}_manual`;
    if (settings[select.name] === "manual") settings[select.name] = settings[manualField];
    delete settings[manualField];
  }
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

function showCustomValue(input, enabled) {
  input.parentElement.hidden = input.disabled = !enabled;
  input.required = enabled;
}

function fillComputeOptions(offerings) {
  for (const select of computeSelectors) {
    const previous = select.value;
    const choices = offerings ? offerings[select.dataset.computePlacement] : exampleInstanceTypes;
    const options = choices.map(value => new Option(value));
    if (previous && previous !== "manual" && !choices.includes(previous)) {
      const note = offerings ? "unlisted in these zones" : "current selection";
      options.unshift(new Option(`${previous} (${note})`, previous));
    }
    options.push(new Option("Enter a custom instance type", "manual"));
    select.replaceChildren(...options);
    select.value = previous;
  }
}

function resetComputeChoices() {
  computeRevision++;
  loadedComputeLocation = pendingComputeLocation = undefined;
  computeRefresh.disabled = false;
  fillComputeOptions();
  computeStatus.textContent = "Showing preset sizes. AWS offerings depend on the selected zones.";
}

function computeLocation() {
  if (!awsRegion.value || !firstZone.value || !secondZone.value) return;
  return new URLSearchParams({region: awsRegion.value, az_a: firstZone.value, az_b: secondZone.value}).toString();
}

async function loadComputeChoices(refresh = false) {
  if (terraformSettings.disabled) return;
  const location = computeLocation();
  if (!location) {
    if (refresh) computeStatus.textContent = "Select a region and two Availability Zones first.";
    return;
  }
  if (pendingComputeLocation === location || (!refresh && loadedComputeLocation === location)) return;
  const revision = ++computeRevision;
  pendingComputeLocation = location;
  computeRefresh.disabled = true;
  computeStatus.textContent = "Reading instance type offerings from AWS…";
  try {
    const response = await post(`/onboarding/aws-instance-types?${location}`, {});
    const options = await response.json();
    if (revision !== computeRevision || location !== computeLocation()) return;
    fillComputeOptions(options);
    loadedComputeLocation = location;
    computeStatus.textContent = `Found ${options.first_zone.length} types for Jenkins, `
      + `${options.second_zone.length} for Platform Ops, and ${options.both_zones.length} across both EKS zones.`;
  } catch (error) {
    if (revision === computeRevision) {
      const fallback = loadedComputeLocation === location ? "Showing the last loaded sizes." : "Showing preset sizes.";
      computeStatus.textContent = `${error.message} ${fallback}`;
    }
  } finally {
    if (revision === computeRevision) {
      pendingComputeLocation = undefined;
      computeRefresh.disabled = false;
    }
  }
}

function syncAmiRegion() {
  if (amiRegion === awsRegion.value) return;
  amiRegion = awsRegion.value;
  loadedAmiRegion = pendingAmiRegion = undefined;
  amiRevision++;
  if (amiMode.value.startsWith("ami-")) amiMode.value = "";
  regionalAmis.replaceChildren();
  amiStatus.textContent = "";
}

async function loadAmiChoices(refresh = false) {
  syncAmiRegion();
  const region = amiRegion;
  if (terraformSettings.disabled || !region || pendingAmiRegion === region
      || (!refresh && loadedAmiRegion === region)) return;
  const revision = ++amiRevision;
  pendingAmiRegion = region;
  amiStatus.textContent = "Loading Amazon Linux 2023 AMIs…";
  try {
    const result = await (await post(`/onboarding/aws-amis?region=${encodeURIComponent(region)}`, {})).json();
    if (revision !== amiRevision || region !== awsRegion.value) return;
    const selected = amiMode.value;
    regionalAmis.replaceChildren(...result.images.map(image =>
      new Option(`Kernel ${image.kernel} · ${image.created_at.slice(0, 10)} · ${image.id}`, image.id)));
    amiMode.value = selected.startsWith("ami-") && !result.images.some(image => image.id === selected)
      ? "" : selected;
    if (amiMode.value !== selected) form.dispatchEvent(new Event("input"));
    loadedAmiRegion = region;
    amiStatus.textContent = result.images.length ? `Recent x86-64 images in ${region}.`
      : `No Amazon Linux 2023 images returned for ${region}.`;
  } catch (error) {
    if (revision === amiRevision) amiStatus.textContent = error.message;
  } finally {
    if (revision === amiRevision) pendingAmiRegion = undefined;
  }
}

function loadOpenComputeChoices() {
  if (computeDetails.open) {
    loadComputeChoices();
    loadAmiChoices();
  }
}

for (const select of computeSelectors) {
  select.addEventListener("change", () =>
    showCustomValue(form.elements[`${select.name}_manual`], select.value === "manual"));
}
amiMode.addEventListener("change", () => showCustomValue(form.elements.ami_id, amiMode.value === "custom"));
computeDetails.addEventListener("toggle", loadOpenComputeChoices);
computeRefresh.addEventListener("click", () => {
  loadComputeChoices(true);
  loadAmiChoices(true);
});
terraformMode.addEventListener("change", loadOpenComputeChoices);
resetComputeChoices();

function setSelectOptions(select, values, selected, placeholder) {
  select.replaceChildren(new Option(placeholder, ""), ...values.map(value => new Option(value)));
  select.value = values.includes(selected) ? selected : "";
}

function updateSecondZone(previous = secondZone.value) {
  const choices = availableZones.filter(zone => zone !== firstZone.value);
  setSelectOptions(secondZone, choices, choices.includes(previous) ? previous : choices[0], "Select a zone");
}

function publicKeyValue(text) {
  const match = text.trim().match(/^(ssh-ed25519|ssh-rsa)[ \t]+([A-Za-z0-9+/]+={0,2})(?:[ \t]+[^\r\n]*)?$/);
  return match ? `${match[1]} ${match[2]}` : undefined;
}

function updateKeySource() {
  for (const field of form.querySelectorAll("[data-key-source]")) {
    const enabled = field.dataset.keySource === keySource.value;
    field.hidden = !enabled;
    const control = field.querySelector("input, select, textarea");
    control.disabled = !enabled;
    control.required = enabled;
  }
  const importsPublicKey = ["file", "paste"].includes(keySource.value);
  publicKeyHelp.hidden = !importsPublicKey;
  registeredKeyHelp.hidden = importsPublicKey;
}

keySource.addEventListener("change", updateKeySource);
updateKeySource();
publicKeyText.addEventListener("input", () => {
  publicKeyText.setCustomValidity(publicKeyText.value && !publicKeyValue(publicKeyText.value)
    ? "Paste one OpenSSH public key beginning with ssh-ed25519 or ssh-rsa." : "");
});
publicKeyFile.addEventListener("change", async () => {
  const current = ++fileRevision;
  const file = publicKeyFile.files[0];
  publicKeyFromFile = undefined;
  publicKeyFile.setCustomValidity(file ? "Reading the public key file…" : "");
  if (!file) return;
  try {
    if (file.size <= 8192) {
      const publicKey = publicKeyValue(await file.text());
      if (current !== fileRevision) return;
      publicKeyFromFile = publicKey;
    }
  } catch {
    if (current !== fileRevision) return;
  }
  publicKeyFile.setCustomValidity(publicKeyFromFile ? "" : "Choose an OpenSSH public key file (.pub).");
  if (!publicKeyFromFile && keySource.value === "file") publicKeyFile.reportValidity();
});

firstZone.addEventListener("change", () => {
  updateSecondZone();
  resetComputeChoices();
  loadOpenComputeChoices();
});
secondZone.addEventListener("change", () => {
  resetComputeChoices();
  loadOpenComputeChoices();
});
awsRegion.addEventListener("change", () => {
  syncAmiRegion();
  loadAwsChoices(false);
});
document.querySelector("#refresh-aws-choices").addEventListener("click", () => loadAwsChoices(true));

async function loadAwsChoices(refreshRegions) {
  form.dispatchEvent(new Event("input"));
  const revision = ++awsRevision;
  let region = awsRegion.value;
  const previousRegion = region;
  const previousFirst = firstZone.value;
  const previousSecond = secondZone.value;
  const previousKey = existingKey.value;
  availableZones = [];
  for (const select of [firstZone, secondZone, existingKey]) {
    setSelectOptions(select, [], "", "Loading AWS choices…");
  }
  resetComputeChoices();
  awsStatus.textContent = "Reading AWS choices…";
  try {
    if (refreshRegions) {
      const regions = await (await post("/onboarding/aws-options", {})).json();
      if (revision !== awsRevision) return;
      awsAccount = regions.account;
      region = regions.regions.includes(region) ? region : regions.regions[0];
      setSelectOptions(awsRegion, regions.regions, region, "Select a region");
      syncAmiRegion();
    }
    if (!region) throw new Error("No enabled AWS regions are available.");
    const result = await (await post(`/onboarding/aws-options?region=${encodeURIComponent(region)}`, {})).json();
    if (revision !== awsRevision) return;
    availableZones = result.zones;
    const keepChoices = refreshRegions && previousRegion === region;
    const selectedFirst = keepChoices && availableZones.includes(previousFirst) ? previousFirst : availableZones[0];
    setSelectOptions(firstZone, availableZones, selectedFirst, "Select a zone");
    updateSecondZone(keepChoices ? previousSecond : "");
    setSelectOptions(existingKey, result.key_pairs, keepChoices ? previousKey : "", "Select an EC2 key pair");
    const accountLabel = awsAccount ? `AWS account ${awsAccount}. ` : "";
    const keyStatus = result.key_pairs_unavailable ? "EC2 key pairs could not be listed."
      : `${result.key_pairs.length} registered EC2 key pairs.`;
    awsStatus.textContent = `${accountLabel}${availableZones.length} available zones in ${region}. ${keyStatus}`;
    loadOpenComputeChoices();
  } catch (error) {
    if (revision !== awsRevision) return;
    // Keep the existing offline Ohio preset usable for local bundle validation.
    availableZones = awsRegion.value === "us-east-2" ? ["us-east-2a", "us-east-2b"] : [];
    setSelectOptions(firstZone, availableZones, availableZones[0], "Select a zone");
    updateSecondZone("");
    setSelectOptions(existingKey, [], "", "Select an EC2 key pair");
    awsStatus.textContent = error.message;
  }
}

let awsChoicesStarted = false;
function startAwsChoices() {
  if (!awsChoicesStarted && terraformMode.value === "generate") {
    awsChoicesStarted = true;
    loadAwsChoices(true);
  }
}
terraformMode.addEventListener("change", startAwsChoices);
startAwsChoices();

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
