const form = document.querySelector("#onboarding-form");
const artifactMode = form.elements.artifact_mode;
const status = document.querySelector("#onboarding-status");
const button = document.querySelector("#generate");
const formatHelp = {
  name: "Use a lowercase name such as payments-api.",
  repository: "Use owner/repository, for example davidakud1-eng/dp-mywebapp.",
  environment: "Use a lowercase name such as preview.",
  state_bucket: "Use the S3 bucket name with lowercase letters, digits, or hyphens.",
  key_pair: "Use the EC2 key pair name without spaces.",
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

artifactMode.addEventListener("change", updateArtifactFields);
updateArtifactFields();

function validationMessage(error) {
  const field = error.loc.at(-1);
  const inputName = {repository_url: "artifact_url", username: "artifact_user"}[field] ?? field;
  const input = form.elements.namedItem(inputName);
  const label = input?.labels?.[0]?.textContent ?? "Project settings";
  const message = error.type === "string_pattern_mismatch"
    ? (formatHelp[field] ?? "Check the format and remove any spaces inside the value.")
    : error.msg.replace(/^Value error, /, "");
  return `${label} — ${message.replace(/\.$/, "")}.`;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  for (const input of form.querySelectorAll("input")) {
    input.value = input.value.trim();
  }
  const {artifact_mode, artifact_url, artifact_user, ...settings} = Object.fromEntries(new FormData(form));
  settings.duration = Number(settings.duration);
  if (artifact_mode === "artifactory") {
    settings.artifactory = {repository_url: artifact_url, username: artifact_user};
  }

  button.disabled = true;
  status.textContent = "Generating bundle…";
  try {
    const response = await fetch("/onboarding/bundle", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(settings),
    });
    if (!response.ok) {
      const {detail} = await response.json();
      const description = Array.isArray(detail)
        ? detail.map(validationMessage).join(" ")
        : detail;
      throw new Error(description || "Could not generate the bundle.");
    }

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
