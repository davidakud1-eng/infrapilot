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
const generatedJobFields = document.querySelector("#generated-jenkins-job-fields");
const existingJobFields = document.querySelector("#existing-jenkins-job-fields");
const generatedJobName = form.elements.generated_jenkins_job;
const existingJobName = form.elements.ansible_jenkins_job;
const pipelineMode = form.elements.pipeline_mode;
const pipelineGeneration = document.querySelector("#pipeline-generation-fields");
const existingPipelineFields = document.querySelector("#existing-pipeline-fields");
const publicationNote = document.querySelector("#pipeline-publication-note");
const publishHeading = document.querySelector("#publish-heading");
const validationTargetFields = document.querySelector("#validation-target-fields");
const releaseButton = document.querySelector("#read-release-settings");
const releaseStatus = document.querySelector("#release-settings-status");
const setupPanels = [...document.querySelectorAll("[data-setup-panel]")];
const setupSteps = [...document.querySelectorAll("[data-setup-step]")];
const setupSummary = document.querySelector("#setup-summary");
const setupBack = document.querySelector("#setup-back");
const connectionSelect = form.elements.github_connection_name;
const connectionStatus = document.querySelector("#github-connection-status");
const connectionCheck = document.querySelector("#check-github-connection");
let verifiedConnection;
let savedConnection;
let connectionRevision = 0;
const setupNext = document.querySelector("#setup-next");
let setupStep = 0;
const awsRegion = form.elements.region;
const awsStatus = document.querySelector("#aws-options-status");
const awsProfile = form.elements.aws_profile;
const awsIdentityStatus = document.querySelector("#aws-connection-summary");
const stateBucket = form.elements.state_bucket;
const stateBucketChoices = document.querySelector("#state-bucket-choice");
const stateBucketPicker = document.querySelector("#state-bucket-picker");
const manualBucket = document.querySelector("#manual-state-bucket");
const stateBucketStatus = document.querySelector("#state-bucket-status");
const refreshBuckets = document.querySelector("#refresh-state-buckets");
const checkBucket = document.querySelector("#check-state-bucket");
let bucketRevision = 0;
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
const nodeCounts = {
  minimum: form.elements.eks_node_minimum,
  desired: form.elements.eks_node_desired,
  maximum: form.elements.eks_node_maximum,
};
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
  state_bucket: "Use the S3 bucket name with lowercase letters, digits, periods, or hyphens.",
  region: "Use a region code such as us-east-2.",
  az_a: "Use a standard Availability Zone such as us-east-2a.",
  az_b: "Use a standard Availability Zone such as us-east-2b.",
  generated_jenkins_job: "Use letters, digits, underscores, hyphens, or periods. Start with a letter, digit, or underscore.",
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

function updatePipelineFields() {
  const reuse = pipelineMode.value === "existing";
  pipelineGeneration.hidden = pipelineGeneration.disabled = reuse;
  existingPipelineFields.hidden = form.elements.existing_pipeline_path.disabled = !reuse;
  validationTargetFields.hidden = reuse;
  const publishable = !reuse || terraformMode.value !== "existing" || ansibleMode.value !== "existing";
  prepareButton.hidden = publishHeading.hidden = !publishable;
  publicationNote.textContent = reuse
    ? (publishable ? "Publish generated platform repositories and reuse the app’s Jenkinsfile."
      : "All sources are reused. Download the bundle to keep this configuration.")
    : "Publish generated repositories and open a draft PR for Jenkinsfile.infrapilot.";
  updateSetupSummary();
}

function updateSourceFields() {
  const useExistingTerraform = terraformMode.value === "existing";
  const useExistingAnsible = ansibleMode.value === "existing";
  sourceFields.terraform.hidden = sourceFields.terraform.disabled = !useExistingTerraform;
  sourceFields.ansible.hidden = sourceFields.ansible.disabled = !useExistingAnsible;
  terraformSettings.hidden = terraformSettings.disabled = useExistingTerraform;
  ansibleSettings.hidden = form.elements.dockerhub_username.disabled = useExistingAnsible;
  generatedJobFields.hidden = generatedJobName.disabled = useExistingAnsible;
  existingJobFields.hidden = existingJobName.disabled = !useExistingAnsible;
  githubDestinations.hidden = useExistingTerraform && useExistingAnsible;
  updatePipelineFields();
}

form.addEventListener("change", event => {
  const source = event.target.name;
  if (source !== "terraform_mode" && source !== "ansible_mode") return;
  updateSourceFields();
  if (source === "terraform_mode") {
    startAwsChoices();
    loadOpenComputeChoices();
  }
});
updateSourceFields();
pipelineMode.addEventListener("change", updatePipelineFields);

artifactMode.addEventListener("change", updateArtifactFields);
updateArtifactFields();

function validationMessage(error) {
  const field = error.loc.at(-1);
  const source = {existing_terraform: "terraform", existing_ansible: "ansible"}[error.loc[1]];
  const nodeCount = error.loc[1] === "eks_node_scaling" && Object.hasOwn(nodeCounts, field)
    ? nodeCounts[field].name : undefined;
  const inputName = nodeCount ?? (source ? `${source}_${field}`
    : ({repository_url: "artifact_url", username: "artifact_user"}[field] ?? field));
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
    validation_target, key_source, manual_key_pair, ami_mode, pipeline_mode,
    github_connection_name, github_source_owner, aws_profile,
    eks_node_minimum, eks_node_desired, eks_node_maximum,
    terraform_repository, terraform_commit, terraform_directory,
    ansible_repository, ansible_commit, ansible_directory, ansible_playbook, ansible_jenkins_job, generated_jenkins_job, ...settings
  } = Object.fromEntries(new FormData(form));
  if (terraform_mode === "existing") {
    settings.existing_terraform = {
      repository: terraform_repository, commit: terraform_commit.toLowerCase(), directory: terraform_directory,
    };
  } else {
    if (awsAccount) settings.aws_account = awsAccount;
    settings.eks_node_scaling = {
      minimum: Number(eks_node_minimum),
      desired: Number(eks_node_desired),
      maximum: Number(eks_node_maximum),
    };
  }
  if (ansible_mode === "existing") {
    settings.existing_ansible = {
      repository: ansible_repository, commit: ansible_commit.toLowerCase(),
      directory: ansible_directory, jenkins_job: ansible_jenkins_job,
      ...(ansible_playbook && ansible_playbook !== "playbooks/site.yml" ? {playbook: ansible_playbook} : {}),
    };
  } else if (generated_jenkins_job) {
    settings.generated_jenkins_job = generated_jenkins_job;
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
  if (verifiedConnection) settings.github_connection = verifiedConnection;
  if (artifact_mode === "artifactory") {
    settings.artifactory = {repository_url: artifact_url, username: artifact_user};
  }
  return settings;
}

async function post(path, data) {
  const route = path.split("?")[0];
  const needsGitHub = ["/onboarding/source-choices", "/onboarding/release-settings", "/onboarding/github-review",
    "/onboarding/github-publish-preview", "/onboarding/github-publish", "/onboarding/jenkins-job-choices"].includes(route)
    || route === "/onboarding/validate" && Boolean(data.existing_pipeline_path);
  if (needsGitHub && !verifiedConnection) {
    throw new Error("Verify a GitHub connection in Application first.");
  }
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
  return awsQuery({region: awsRegion.value, az_a: firstZone.value, az_b: secondZone.value});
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
    const result = await (await post(`/onboarding/aws-amis?${awsQuery({region})}`, {})).json();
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
function awsQuery(values = {}) {
  return new URLSearchParams({...(awsProfile.value ? {profile: awsProfile.value} : {}), ...values}).toString();
}

function clearBucketChoices({clearSelection = false} = {}) {
  if (clearSelection && stateBucketChoices.value) {
    stateBucket.value = "";
    stateBucket.dispatchEvent(new Event("input", {bubbles: true}));
  }
  bucketRevision++;
  stateBucketChoices.replaceChildren();
  stateBucketPicker.hidden = true;
  manualBucket.hidden = false;
  refreshBuckets.disabled = checkBucket.disabled = false;
  stateBucketStatus.textContent = "";
}

function checkBucketIdentity(result) {
  if (awsAccount && result.account !== awsAccount) {
    throw new Error("The AWS account changed. Refresh AWS choices before selecting a bucket.");
  }
  const previousAccount = awsAccount;
  awsAccount = result.account;
  awsIdentityStatus.textContent = `AWS account ${result.account} · ${result.arn}`;
  if (awsAccount !== previousAccount) form.dispatchEvent(new Event("input"));
  updateSetupSummary();
}

async function loadStateBuckets() {
  if (terraformSettings.disabled || !awsRegion.value) return;
  const revision = ++bucketRevision;
  const location = awsQuery({region: awsRegion.value});
  refreshBuckets.disabled = true;
  stateBucketStatus.textContent = "Loading S3 buckets…";
  try {
    const result = await (await post(`/onboarding/aws-state-buckets?${location}`, {})).json();
    if (revision !== bucketRevision || terraformSettings.disabled) return;
    checkBucketIdentity(result);
    stateBucketChoices.replaceChildren(
      new Option("Enter bucket name manually", ""),
      ...result.buckets.map(name => new Option(name)),
    );
    stateBucketPicker.hidden = !result.buckets.length;
    stateBucketChoices.value = result.buckets.includes(stateBucket.value.trim()) ? stateBucket.value.trim() : "";
    manualBucket.hidden = Boolean(stateBucketChoices.value);
    stateBucketStatus.textContent = result.buckets.length
      ? `${result.buckets.length} buckets in ${result.region}. Verify the selected bucket before bootstrapping.`
      : `No matching buckets in ${result.region}. You can enter a bucket name manually.`;
  } catch (error) {
    if (revision !== bucketRevision) return;
    stateBucketPicker.hidden = true;
    manualBucket.hidden = false;
    stateBucketStatus.textContent = `${error.message} You can enter a bucket name manually.`;
  } finally {
    if (revision === bucketRevision) refreshBuckets.disabled = false;
  }
}

async function verifyStateBucket() {
  if (!stateBucket.reportValidity() || !awsRegion.value) return;
  const bucket = stateBucket.value.trim();
  const location = awsQuery({region: awsRegion.value, bucket});
  const revision = ++bucketRevision;
  checkBucket.disabled = refreshBuckets.disabled = true;
  stateBucketStatus.textContent = "Checking bucket access, owner and region…";
  try {
    const result = await (await post(`/onboarding/aws-state-buckets?${location}`, {})).json();
    if (revision !== bucketRevision) return;
    checkBucketIdentity(result);
    const versioning = {Enabled: "Versioning is enabled.", Suspended: "Versioning is suspended.",
      not_enabled: "Versioning is disabled.", unavailable: "Versioning could not be checked."};
    stateBucketStatus.textContent = `Bucket verified in AWS account ${result.account}, ${result.region}. ${versioning[result.versioning] ?? ""}`.trim();
  } catch (error) {
    if (revision === bucketRevision) stateBucketStatus.textContent = error.message;
  } finally {
    if (revision === bucketRevision) checkBucket.disabled = refreshBuckets.disabled = false;
  }
}

stateBucketChoices.addEventListener("change", () => {
  const choice = stateBucketChoices.value;
  if (choice) stateBucket.value = choice;
  manualBucket.hidden = Boolean(choice);
  stateBucket.dispatchEvent(new Event("input", {bubbles: true}));
  if (choice) verifyStateBucket();
  else stateBucket.focus();
});
stateBucket.addEventListener("input", () => {
  bucketRevision++;
  checkBucket.disabled = refreshBuckets.disabled = false;
  stateBucketStatus.textContent = "";
});
refreshBuckets.addEventListener("click", loadStateBuckets);
checkBucket.addEventListener("click", verifyStateBucket);

awsRegion.addEventListener("change", () => {
  clearBucketChoices({clearSelection: true});
  syncAmiRegion();
  loadAwsChoices(false);
});
awsProfile.addEventListener("change", () => {
  clearBucketChoices({clearSelection: true});
  awsAccount = undefined;
  loadedAmiRegion = pendingAmiRegion = undefined;
  amiRevision++;
  loadAwsChoices(true);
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
      const regions = await (await post(`/onboarding/aws-options?${awsQuery()}`, {})).json();
      if (revision !== awsRevision || terraformSettings.disabled) return;
      const priorAccount = awsAccount;
      awsAccount = regions.account;
      awsIdentityStatus.textContent = `AWS account ${regions.account} · ${regions.arn}`;
      region = regions.regions.includes(region) ? region : regions.regions[0];
      if ((priorAccount && priorAccount !== awsAccount) || previousRegion !== region) {
        clearBucketChoices({clearSelection: true});
      }
      setSelectOptions(awsRegion, regions.regions, region, "Select a region");
      syncAmiRegion();
    }
    if (!region) throw new Error("No enabled AWS regions are available.");
    loadStateBuckets();
    const result = await (await post(`/onboarding/aws-options?${awsQuery({region})}`, {})).json();
    if (revision !== awsRevision || terraformSettings.disabled) return;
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
    updateSetupSummary();
    loadOpenComputeChoices();
  } catch (error) {
    if (revision !== awsRevision) return;
    if (!awsAccount) awsIdentityStatus.textContent = "AWS account could not be verified.";
    // Keep the existing offline Ohio preset usable for local bundle validation.
    availableZones = awsRegion.value === "us-east-2" ? ["us-east-2a", "us-east-2b"] : [];
    setSelectOptions(firstZone, availableZones, availableZones[0], "Select a zone");
    updateSecondZone("");
    setSelectOptions(existingKey, [], "", "Select an EC2 key pair");
    awsStatus.textContent = error.message;
  }
}

let awsChoicesStarted = false;
async function startAwsChoices() {
  if (awsChoicesStarted || terraformSettings.disabled) return;
  awsChoicesStarted = true;
  const prior = awsProfile.value;
  awsProfile.disabled = true;
  try {
    const result = await (await post("/onboarding/aws-profiles", {})).json();
    awsProfile.replaceChildren(new Option("Host AWS credentials", ""), ...result.profiles.map(name => new Option(name)));
    if (prior && !result.profiles.includes(prior)) awsProfile.add(new Option(`${prior} (unavailable)`, prior));
    awsProfile.value = prior;
  } catch {
    // The host credential chain can still work without a readable profile list.
  } finally {
    awsProfile.disabled = false;
  }
  if (!terraformSettings.disabled) loadAwsChoices(true);
  else awsChoicesStarted = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (setupStep !== 3) {
    goToStep(setupStep + 1);
    return;
  }
  if (!validateSetupFields()) return;
  const settings = readSettings();

  button.disabled = true;
  status.textContent = "Generating bundle…";
  try {
    if (!settings.github_connection && savedConnection) settings.github_connection = savedConnection;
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
  if (!validateSetupFields()) return;
  const current = ++validationRevision;
  const target = form.elements.validation_target.value;
  validateButton.disabled = true;
  validateButton.textContent = "Validating setup…";
  validationResult.replaceChildren();
  validationStatus.textContent = "Checking the selected sources and the preview configuration…";
  try {
    const response = await post(`/onboarding/validate?target=${encodeURIComponent(target)}`, readSettings());
    const result = await response.json();
    if (current === validationRevision) {
      showValidation(result);
      validationStatus.textContent = result.checks.every(check => check.status === "passed")
        ? "Setup validation passed."
        : "Review the setup checks below.";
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
      reuse_pipeline: `Use ${entry.path} on ${entry.branch}`,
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
  const {name, repository, existing_terraform, existing_ansible, existing_pipeline_path, github_connection} = readSettings();
  const current = ++reviewRevision;
  reviewResult.replaceChildren();
  reviewStatus.textContent = "Checking GitHub…";
  reviewButton.disabled = true;
  try {
    const response = await post("/onboarding/github-review", {
      name, repository, existing_terraform, existing_ansible, existing_pipeline_path, github_connection,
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
  appendText(publishResult, "p", plan.creates_pull_request
    ? `Open a draft pull request in ${plan.app} for ${plan.pipeline_path}.`
    : `Use ${plan.pipeline_path} in ${plan.app}.`);
  for (const [repository, paths] of Object.entries(plan.generated_files ?? {})) {
    const files = document.createElement("details");
    appendText(files, "summary", `${repository} · ${paths.length} files`);
    const list = document.createElement("ul");
    for (const path of paths) appendText(list, "li", path);
    files.append(list);
    publishResult.append(files);
  }
  if (plan.existing_ansible && plan.creates_pull_request) {
    appendText(publishResult, "p", `Configure the existing Ansible-managed Jenkins job to use ${plan.pipeline_path} if you adopt it.`);
  }
  if (plan.diff) {
    const diff = appendText(publishResult, "pre", plan.diff);
    diff.classList.add("publish-diff");
  }
}

prepareButton.addEventListener("click", async () => {
  if (!validateSetupFields()) return;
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
      publishButton.textContent = plan.creates_pull_request ? publishLabel : "Publish private repositories";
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
      ...(result.pull_request ? [[result.reused_pull_request ? "Existing pull request" : "Draft pull request", result.pull_request]] : []),
    ]) {
      const line = document.createElement("p");
      const link = appendText(line, "a", `${label} · ${href}`);
      link.href = href;
      publishLinks.append(line);
    }
    confirmedPlan = undefined;
    const alreadyPublished = (!result.pull_request || result.reused_pull_request)
      && result.reused_repositories.length === result.repositories.length;
    publishButton.textContent = alreadyPublished ? "Already published" : "Published";
    publishButton.dataset.publishState = "complete";
    publishStatus.textContent = "";
    publishActionStatus.textContent = alreadyPublished
      ? "This plan was already published. The links below are the existing GitHub results."
      : "GitHub publishing complete. Open the results below.";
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


function updateSetupSummary() {
  const fields = form.elements;
  const entries = [
    ["Project", fields.name.value || "—"],
    ["Repository", fields.repository.value || "—"],
    ["GitHub connection", verifiedConnection?.login || "—"],
    ["Environment", fields.environment.value || "—"],
    ["Terraform", terraformMode.value === "existing" ? fields.terraform_repository.value || "Existing repository" : "Generate files"],
    ["Ansible", ansibleMode.value === "existing" ? fields.ansible_repository.value || "Existing repository" : "Generate files"],
    ["Jenkins job", (ansibleMode.value === "existing" ? existingJobName.value.trim()
      : generatedJobName.value.trim() || fields.name.value.trim()) || "—"],
    ["Pipeline", pipelineMode.value === "existing" ? fields.existing_pipeline_path.value || "Existing Jenkinsfile" : "Generate InfraPilot pipeline"],
    ["GitHub changes", githubChanges()],
  ];
  generatedJobName.placeholder = fields.name.value.trim() || "Project name";
  if (terraformMode.value === "generate") {
    const project = fields.name.value.trim();
    const environment = fields.environment.value.trim();
    const key = project && environment ? `${project}-${environment}/terraform.tfstate` : "—";
    entries.splice(5, 0, ["AWS account", awsAccount || "Unverified"], ["AWS region", awsRegion.value || "—"],
      ["S3 state bucket", stateBucket.value.trim() || "—"], ["State key", key], [
      "EKS nodes", `${nodeCounts.desired.value || "—"} desired · ${nodeCounts.minimum.value || "—"}–${nodeCounts.maximum.value || "—"} allowed`,
    ]);
  } else {
    entries.splice(5, 0, ["Terraform root", fields.terraform_directory.value || "—"]);
  }
  if (ansibleMode.value === "existing") {
    entries.splice(-3, 0, ["Ansible root", fields.ansible_directory.value || "—"],
      ["Playbook", fields.ansible_playbook.value || "—"]);
  }
  renderSummary(setupSummary, entries);
  renderSummary(document.querySelector("#review-summary"), entries);
  document.querySelector("#heading-project-name").textContent = fields.name.value.trim() || "a project";
}

function githubChanges() {
  const count = Number(terraformMode.value === "generate") + Number(ansibleMode.value === "generate");
  const changes = [];
  if (count) changes.push(`${count} private ${count === 1 ? "repository" : "repositories"}`);
  if (pipelineMode.value === "generate") changes.push("1 draft pull request");
  return changes.join(" and ") || "None · reuse all sources";
}

function renderSummary(container, entries) {
  container.replaceChildren();
  for (const [label, value] of entries) {
    const row = document.createElement("div");
    appendText(row, "dt", label);
    appendText(row, "dd", value);
    container.append(row);
  }
}

function showSetupStep(step, focus = true) {
  setupStep = step;
  for (const [index, panel] of setupPanels.entries()) {
    panel.hidden = index !== step;
    setupSteps[index].parentElement.classList.toggle("is-active", index === step);
    setupSteps[index].parentElement.classList.toggle("is-complete", index < step);
    setupSteps[index].querySelector("span").textContent = index < step ? "✓" : String(index + 1);
    if (index === step) setupSteps[index].setAttribute("aria-current", "step");
    else setupSteps[index].removeAttribute("aria-current");
  }
  setupBack.hidden = step === 0;
  setupNext.hidden = step === setupPanels.length - 1;
  if (focus) setupPanels[step].querySelector("h2").focus();
  updateSetupSummary();
  document.dispatchEvent(new Event("infrapilot:setup-step"));
}

function validateNodeCounts() {
  const {minimum, desired, maximum} = nodeCounts;
  const counts = [minimum.valueAsNumber, desired.valueAsNumber, maximum.valueAsNumber];
  desired.setCustomValidity(counts.every(Number.isInteger) && !(counts[0] <= counts[1] && counts[1] <= counts[2])
    ? "EKS node counts must satisfy minimum ≤ desired ≤ maximum." : "");
}

function checkPanel(index) {
  validateNodeCounts();
  const panel = setupPanels[index];
  const invalid = [...panel.querySelectorAll("input, select, textarea")].find(control => control.willValidate && !control.validity.valid);
  if (!invalid) return true;
  showSetupStep(index, false);
  for (let parent = invalid.parentElement; parent !== panel; parent = parent.parentElement) {
    if (parent.tagName === "DETAILS") parent.open = true;
  }
  if (invalid === existingJobName && document.querySelector("#existing-jenkins-job-manual").hidden) {
    document.querySelector("#existing-jenkins-job-status").focus();
  } else {
    invalid.reportValidity();
  }
  return false;
}

function validateSetupFields() {
  return setupPanels.every((_, index) => checkPanel(index));
}

function goToStep(step) {
  for (let index = 0; index < step; index++) {
    if (!checkPanel(index)) return;
  }
  showSetupStep(step);
}

setupBack.addEventListener("click", () => showSetupStep(setupStep - 1));
setupNext.addEventListener("click", () => goToStep(setupStep + 1));
for (const step of setupSteps) step.addEventListener("click", () => goToStep(Number(step.dataset.setupStep)));
for (const input of Object.values(nodeCounts)) input.addEventListener("input", validateNodeCounts);
form.addEventListener("input", updateSetupSummary);
form.addEventListener("change", updateSetupSummary);
const draftKey = "infrapilot-onboarding-draft-v2";
const draftStatus = document.querySelector("#draft-status");
const clearDraft = document.querySelector("#clear-draft");
const draftFields = [
  "name", "repository", "environment", "duration", "terraform_mode", "ansible_mode", "pipeline_mode",
  "terraform_repository", "terraform_commit", "terraform_directory", "ansible_repository", "ansible_commit",
  "ansible_directory", "ansible_playbook", "ansible_jenkins_job", "generated_jenkins_job", "existing_pipeline_path", "state_bucket",
  "admin_cidr", "aws_profile", "region", "az_a", "az_b", "key_source", "key_pair", "manual_key_pair", "ami_mode", "ami_id",
  "host_type", "build_agent_type", "ops_type", "eks_node_type",
  "eks_node_minimum", "eks_node_desired", "eks_node_maximum",
  "host_type_manual", "build_agent_type_manual", "ops_type_manual", "eks_node_type_manual",
  "dockerhub_repository", "dockerhub_username", "artifact_mode", "artifact_url", "artifact_user",
  "sonar_project", "sonar_organization", "snyk_organization", "validation_target", "github_owner", "github_visibility",
  "github_source_owner",
];
const dynamicDraftOptions = {
  aws_profile: /^[A-Za-z0-9_][A-Za-z0-9_.@+=,-]{0,127}$/,
  region: /^[a-z]{2}-[a-z]+-[0-9]+$/,
  az_a: /^[a-z]{2}-[a-z]+-[0-9]+[a-z]$/,
  az_b: /^[a-z]{2}-[a-z]+-[0-9]+[a-z]$/,
  ami_mode: /^ami-[0-9a-f]{17}$/,
  key_pair: /^[^\r\n]{1,255}$/,
  ...Object.fromEntries(computeSelectors.map(control => [control.name, /^[a-z][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$/])),
};

function restoreDraft() {
  try {
    const raw = localStorage.getItem(draftKey);
    if (!raw) return;
    const draft = JSON.parse(raw);
    if (typeof draft.github_connection?.name === "string" && typeof draft.github_connection?.login === "string") {
      savedConnection = draft.github_connection;
    }
    for (const name of draftFields) {
      const control = form.elements.namedItem(name);
      const value = draft[name];
      if (!control || typeof value !== "string") continue;
      if (control.tagName === "SELECT" && ![...control.options].some(option => option.value === value)) {
        if (!dynamicDraftOptions[name]?.test(value)) continue;
        if (name === "ami_mode") regionalAmis.append(new Option(value));
        else control.add(new Option(value));
      }
      control.value = value;
    }
    amiRegion = awsRegion.value;
    for (const control of computeSelectors) {
      showCustomValue(form.elements[`${control.name}_manual`], control.value === "manual");
    }
    showCustomValue(form.elements.ami_id, amiMode.value === "custom");
    updateKeySource();
    updateArtifactFields();
    updateSourceFields();
    draftStatus.textContent = "Local draft restored";
    clearDraft.hidden = false;
  } catch {
    draftStatus.textContent = "Local draft could not be restored";
  }
}

function saveDraft(event) {
  if (!draftFields.includes(event.target.name) && event.target !== connectionSelect) return;
  try {
    const draft = Object.fromEntries(draftFields.map(name => [name, form.elements.namedItem(name)?.value ?? ""]));
    if (savedConnection) draft.github_connection = savedConnection;
    localStorage.setItem(draftKey, JSON.stringify(draft));
    draftStatus.textContent = "Draft saved locally";
    clearDraft.hidden = false;
  } catch {
    draftStatus.textContent = "Draft could not be saved locally";
  }
}

clearDraft.addEventListener("click", () => {
  try {
    localStorage.removeItem(draftKey);
    savedConnection = undefined;
    draftStatus.textContent = "Saved draft cleared";
    clearDraft.hidden = true;
  } catch {
    draftStatus.textContent = "Saved draft could not be cleared";
  }
});
form.addEventListener("input", saveDraft);
form.addEventListener("change", saveDraft);
document.querySelector("#help-button").addEventListener("click", () => {
  window.open("https://github.com/davidakud1-eng/infrapilot#generate-a-spring-boot-onboarding-bundle", "_blank", "noopener,noreferrer");
});
restoreDraft();
showSetupStep(0, false);
startAwsChoices();

releaseButton.addEventListener("click", async () => {
  const repository = form.elements.repository.value.trim();
  releaseButton.disabled = true;
  releaseStatus.textContent = "Reading documented settings on main…";
  try {
    const connection = verifiedConnection;
    const result = await (await post(`/onboarding/release-settings?repository=${encodeURIComponent(repository)}`, connection)).json();
    if (connection !== verifiedConnection) return;
    if (form.elements.repository.value.trim() !== repository || pipelineMode.value !== "generate") {
      releaseStatus.textContent = "Project settings changed during lookup.";
      return;
    }
    let filled = 0;
    for (const name of ["sonar_project", "sonar_organization", "snyk_organization"]) {
      if (!form.elements[name].value.trim() && typeof result[name] === "string") {
        form.elements[name].value = result[name];
        form.elements[name].dispatchEvent(new Event("input", {bubbles: true}));
        filled++;
      }
    }
    releaseStatus.textContent = filled
      ? `Filled ${filled} empty release check ${filled === 1 ? "field" : "fields"}. Review the values above.`
      : "No empty fields could be filled from the app repository.";
  } catch (error) {
    releaseStatus.textContent = error.message;
  } finally {
    releaseButton.disabled = false;
  }
});

async function listGitHubConnections() {
  const result = await (await post("/onboarding/github-connections", {})).json();
  connectionSelect.replaceChildren(new Option("Select a connection", ""), ...result.connections.map(item =>
    new Option(item.label, item.name)));
  const preferred = savedConnection?.name ?? (result.connections.length === 1 ? result.connections[0].name : "");
  connectionSelect.value = result.connections.some(item => item.name === preferred) ? preferred : "";
  connectionSelect.disabled = false;
}

async function verifyGitHubConnection({initial = false} = {}) {
  const revision = ++connectionRevision;
  const previous = savedConnection;
  verifiedConnection = undefined;
  document.dispatchEvent(new Event("infrapilot:github-changed"));
  connectionSelect.dispatchEvent(new Event("input", {bubbles: true}));
  connectionCheck.disabled = true;
  connectionStatus.textContent = "Checking GitHub connections…";
  try {
    if (connectionSelect.disabled) await listGitHubConnections();
    const name = connectionSelect.value;
    if (!name) {
      connectionStatus.textContent = previous
        ? "The saved connection is unavailable. Choose and verify a GitHub connection."
        : "Choose a GitHub connection.";
      return;
    }
    const result = await (await post(`/onboarding/github-connection?name=${encodeURIComponent(name)}`, {})).json();
    if (revision !== connectionRevision || name !== connectionSelect.value) return;
    if (initial && previous && previous.login.toLowerCase() !== result.login.toLowerCase()) {
      connectionStatus.textContent = "This connection now signs in as a different account. Verify it to continue.";
      return;
    }
    verifiedConnection = {name: result.name, login: result.login};
    savedConnection = verifiedConnection;
    connectionStatus.textContent = `Connected as ${result.login} on ${result.host}.`;
    connectionSelect.dispatchEvent(new Event("input", {bubbles: true}));
    document.dispatchEvent(new Event("infrapilot:github-verified"));
  } catch (error) {
    if (revision === connectionRevision) connectionStatus.textContent = error.message;
  } finally {
    if (revision === connectionRevision) connectionCheck.disabled = false;
  }
}

connectionSelect.addEventListener("change", () => verifyGitHubConnection());
connectionCheck.addEventListener("click", () => verifyGitHubConnection());
verifyGitHubConnection({initial: true});
