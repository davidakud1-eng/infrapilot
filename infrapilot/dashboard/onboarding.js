const form = document.querySelector("#onboarding-form");
const artifactMode = form.elements.artifact_mode;
const status = document.querySelector("#onboarding-status");
const button = document.querySelector("#generate");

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

form.addEventListener("submit", async (event) => {
  event.preventDefault();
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
        ? detail.map((error) => `${error.loc.slice(1).join(" / ")} ${error.msg}`).join(". ")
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
