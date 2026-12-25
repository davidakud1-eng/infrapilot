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
  const githubVault = readGitHubVault();
  if (githubVault) return {...settings, github_vault: githubVault};
  if (vaultSource.value === "device") return settings;
  const vaultFile = fields.vault_file.value.trim();
  if (vaultSource.value === "runner" && vaultFile) return {...settings, vault_file: vaultFile};
  if (fields.ansible_mode.value === "existing") {
    settings.existing_ansible = {
      repository: fields.ansible_repository.value.trim(),
      commit: fields.ansible_commit.value.trim().toLowerCase(),
      directory: fields.ansible_directory.value.trim() || ".",
    };
    if (verifiedConnection && !currentInventoryDetection()?.runner) settings.github_connection = verifiedConnection;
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
  const file = vaultDeviceFile.files[0];
  const path = currentInventoryDetection()?.path;
  const signature = JSON.stringify([vaultSource.value, settings, path, file?.name, file?.size, file?.lastModified]);
  if (signature === vaultSelection) return;
  vaultSelection = signature;
  secretsRevision++;
  showVaultResult("");
  if (settings.github_vault) {
    const {repository, commit, path} = settings.github_vault;
    vaultSourceSummary.textContent = "Using a private GitHub Vault repository";
    vaultDialogSource.textContent = repository && commit && path
      ? `${repository} @ ${commit} · ${path}` : "Select the private repository, commit, and encrypted file.";
    return;
  }
  if (vaultSource.value === "device") {
    vaultSourceSummary.textContent = file?.name || "Choose an encrypted Vault file";
    vaultDialogSource.textContent = file?.name || "Choose an encrypted file from this device first.";
    return;
  }
  if (vaultSource.value === "runner" && !settings.vault_file) {
    vaultSourceSummary.textContent = vaultDialogSource.textContent = "Enter the Vault file path on the bootstrap runner.";
    return;
  }
  vaultSourceSummary.textContent = settings.vault_file
    ? "Using an external encrypted Vault file"
    : "Using the Vault in the Ansible checkout";
  vaultDialogSource.textContent = settings.vault_file
    ? settings.vault_file
    : path || "Vault in the Ansible inventory";
}

for (const button of document.querySelectorAll("[data-open-secrets]")) {
  button.addEventListener("click", async () => {
    if (ansibleMode.value === "existing" && vaultSource.value === "inventory") {
      const request = inventoryVaultRequest();
      if (!request) {
        showVaultResult("failed", "Select the Ansible repository and full commit SHA first.");
        return;
      }
      if (button.disabled) return;
      button.disabled = true;
      const detection = await discoverInventoryVault({retry: true});
      button.disabled = false;
      if (detection !== currentInventoryDetection()) return;
      if (detection.state !== "found") {
        showVaultResult("failed", detection.message);
        return;
      }
    }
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

document.addEventListener("infrapilot:inventory-vault", updateVaultSelection);
document.addEventListener("infrapilot:github-changed", updateVaultSelection);
document.addEventListener("infrapilot:github-verified", updateVaultSelection);
sourceForm.addEventListener("input", updateVaultSelection);
sourceForm.addEventListener("change", updateVaultSelection);
updateVaultSelection();

secretsForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (secretsButton.disabled) return;
  updateVaultSelection();
  const revision = ++secretsRevision;
  const settings = vaultTestSettings();
  const github = settings.github_vault;
  if (github && (!github.connection || !github.repository || !/^[a-f0-9]{40}$/.test(github.commit) || !github.path)) {
    showVaultResult("failed", "Verify the GitHub connection and enter the Vault repository, full commit SHA, and encrypted file path.");
    return;
  }
  if (vaultSource.value === "runner" && !settings.vault_file) {
    showVaultResult("failed", "Enter the Vault file path on the bootstrap runner.");
    return;
  }
  if (settings.variables.some(variable => !/^[A-Za-z_][A-Za-z0-9_]*$/.test(variable))) {
    showVaultResult("failed", "Enter valid Vault variable names for the enabled services in Delivery.");
    return;
  }
  if (vaultTestPassword.value) settings.password = vaultTestPassword.value;
  vaultTestPassword.value = "";
  secretsButton.disabled = true;
  showVaultResult("checking", "Waiting for the bootstrap runner.");
  try {
    if (vaultSource.value === "device") {
      try {
        settings.encrypted_vault = await readEncryptedVaultFile();
      } catch (error) {
        if (revision === secretsRevision) showVaultResult("failed", error.message);
        return;
      }
    }
    if (revision !== secretsRevision) return;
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
      const detail = Array.isArray(result.detail) ? result.detail.map(validationMessage).join(" ") : result.detail;
      showVaultResult("failed", detail || "Check the selected Vault source and the variable names in Delivery.");
    }
  } catch {
    if (revision === secretsRevision) {
      showVaultResult("failed", "The Vault check could not reach the bootstrap runner.");
    }
  } finally {
    secretsButton.disabled = false;
  }
});
