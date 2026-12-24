const secretsForm = document.querySelector("#bootstrap-secrets-form");
const secretsButton = secretsForm.querySelector('button[type="submit"]');
const vaultTestPassword = document.querySelector("#vault-test-password");
const sourceForm = document.querySelector("#onboarding-form");
const secretsDialog = document.querySelector("#bootstrap-secrets-dialog");
const vaultSourceSummary = document.querySelector("#vault-source-summary");
const vaultDialogSource = document.querySelector("#vault-dialog-source");
const vaultFeedback = document.querySelectorAll("[data-vault-feedback]");
const vaultStates = {
  checking: {icon: "…", title: "Testing Vault access"},
  passed: {icon: "✓", title: "Vault test passed"},
  failed: {icon: "!", title: "Vault test failed"},
};

let secretsRevision = 0;
let vaultSelection = "";

function vaultTestSettings() {
  const fields = sourceForm.elements;
  const settings = {
    variables: jenkinsVaultVariables(),
  };
  const vaultFile = fields.vault_file.value.trim();
  if (vaultFile) settings.vault_file = vaultFile;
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
  return settings;
}

function showVaultResult(state, detail = "") {
  const result = vaultStates[state];
  for (const feedback of vaultFeedback) {
    feedback.hidden = !result;
    feedback.dataset.state = state;
    feedback.querySelector(".vault-feedback-icon").textContent = result?.icon ?? "";
    feedback.querySelector("[data-vault-title]").textContent = result?.title ?? "";
    feedback.querySelector("[data-vault-detail]").textContent = detail;
  }
  secretsButton.textContent = state === "passed" || state === "failed" ? "Test again" : "Test Vault access";
}

function updateVaultSelection() {
  const settings = vaultTestSettings();
  const signature = JSON.stringify(settings);
  if (signature === vaultSelection) return;
  vaultSelection = signature;
  secretsRevision++;
  showVaultResult("");
  vaultSourceSummary.textContent = settings.vault_file
    ? "Using an external encrypted Vault file"
    : "Using the Vault in the Ansible checkout";
  vaultDialogSource.textContent = settings.vault_file
    ? settings.vault_file
    : "Vault in inventory/group_vars/all/vault.yml";
}

for (const button of document.querySelectorAll("[data-open-secrets]")) {
  button.addEventListener("click", () => {
    updateVaultSelection();
    secretsDialog.showModal();
    vaultTestPassword.focus();
  });
}
for (const button of secretsDialog.querySelectorAll("[data-close-secrets]")) {
  button.addEventListener("click", () => secretsDialog.close());
}
secretsDialog.addEventListener("close", () => {
  vaultTestPassword.value = "";
});

sourceForm.addEventListener("input", updateVaultSelection);
sourceForm.addEventListener("change", updateVaultSelection);
updateVaultSelection();

secretsForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (secretsButton.disabled) return;
  updateVaultSelection();
  const revision = ++secretsRevision;
  const settings = vaultTestSettings();
  if (settings.variables.some(variable => !/^[A-Za-z_][A-Za-z0-9_]*$/.test(variable))) {
    showVaultResult("failed", "Enter valid Vault variable names for the enabled services in Delivery.");
    return;
  }
  if (vaultTestPassword.value) settings.password = vaultTestPassword.value;
  vaultTestPassword.value = "";
  secretsButton.disabled = true;
  showVaultResult("checking", "Waiting for the bootstrap runner.");
  try {
    const response = await fetch("/onboarding/check-vault", {
      method: "POST", cache: "no-store", headers: {"Content-Type": "application/json"}, body: JSON.stringify(settings),
    });
    if (revision !== secretsRevision) return;
    if (response.status === 404) {
      showVaultResult("failed", "Restart InfraPilot from the updated checkout, then refresh this page.");
      return;
    }
    const result = await response.json();
    if (revision !== secretsRevision) return;
    if (response.ok) {
      showVaultResult("passed", settings.variables.length
        ? "The Vault opened and contains the required variables."
        : "The encrypted Vault opened successfully.");
    } else {
      showVaultResult("failed", typeof result.detail === "string" ? result.detail
        : "Check the absolute Vault file path and the variable names in Delivery.");
    }
  } catch {
    if (revision === secretsRevision) {
      showVaultResult("failed", "The Vault check could not reach the bootstrap runner.");
    }
  } finally {
    secretsButton.disabled = false;
  }
});
