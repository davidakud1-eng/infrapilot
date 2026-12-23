const secretsForm = document.querySelector("#bootstrap-secrets-form");
const secretsButton = secretsForm.querySelector('button[type="submit"]');
const secretsStatus = document.querySelector("#bootstrap-secrets-status");
const sourceForm = document.querySelector("#onboarding-form");
const vaultPassword = secretsForm.elements.password;
let secretsRevision = 0;
const secretsDialog = document.querySelector("#bootstrap-secrets-dialog");

for (const button of document.querySelectorAll("[data-open-secrets]")) {
  button.addEventListener("click", () => {
    secretsDialog.showModal();
    vaultPassword.focus();
  });
}
for (const button of secretsDialog.querySelectorAll("[data-close-secrets]")) {
  button.addEventListener("click", () => secretsDialog.close());
}
secretsDialog.addEventListener("close", () => {
  vaultPassword.value = "";
  clearSecretsStatus();
});

function clearSecretsStatus() {
  secretsRevision++;
  secretsStatus.textContent = "";
}

secretsForm.addEventListener("input", clearSecretsStatus);
sourceForm.addEventListener("input", event => {
  if (["name", "repository", "environment", "ansible_mode", "ansible_repository",
       "ansible_commit", "ansible_directory"].includes(event.target.name)) clearSecretsStatus();
});

secretsForm.addEventListener("submit", async event => {
  event.preventDefault();
  const revision = ++secretsRevision;
  const fields = sourceForm.elements;
  const settings = {password: vaultPassword.value};
  vaultPassword.value = "";
  if (fields.ansible_mode.value === "existing") {
    settings.existing_ansible = {
      repository: fields.ansible_repository.value.trim(),
      commit: fields.ansible_commit.value.trim().toLowerCase(),
      directory: fields.ansible_directory.value.trim(),
    };
  } else {
    settings.project = fields.name.value.trim() || undefined;
    settings.repository = fields.repository.value.trim() || undefined;
    settings.environment = fields.environment.value.trim() || undefined;
  }
  secretsButton.disabled = true;
  secretsStatus.textContent = "Testing Ansible Vault access…";
  try {
    const response = await fetch("/onboarding/check-vault", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(settings),
    });
    if (revision !== secretsRevision) return;
    if (response.status === 404) {
      secretsStatus.textContent = "Restart InfraPilot from the updated checkout, then refresh this page.";
      return;
    }
    const result = await response.json();
    if (revision !== secretsRevision) return;
    secretsStatus.textContent = typeof result.detail === "string" ? result.detail
      : "Check the selected Ansible source settings.";
  } catch {
    if (revision === secretsRevision) secretsStatus.textContent = "The Vault check could not reach the bootstrap runner.";
  } finally {
    secretsButton.disabled = false;
  }
});
