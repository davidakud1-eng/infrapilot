(() => {
  const panel = document.querySelector("#existing-terraform-fields");
  const platform = panel.closest("[data-setup-panel]");
  const button = document.querySelector("#check-terraform-eks");
  const status = document.querySelector("#terraform-eks-status");
  const result = document.querySelector("#terraform-eks-result");
  const evidence = document.querySelector("#terraform-eks-evidence");
  const handoff = document.querySelector("#terraform-eks-handoff");
  const notes = document.querySelector("#terraform-eks-notes");
  const terraformChoice = form.querySelector('input[name="eks_source"][value="terraform"]');
  const sourceLabel = document.querySelector("#terraform-eks-choice-label");
  const sourceHint = document.querySelector("#terraform-eks-choice-hint");
  let currentKey;
  let inspected;
  let timer;
  let revision = 0;

  function selection() {
    const fields = form.elements;
    const repository = fields.terraform_repository.value.trim();
    const commit = fields.terraform_commit.value.trim().toLowerCase();
    const directory = fields.terraform_directory.value.trim();
    if (usesExistingPlatform() || panel.disabled) return null;
    if (!/^[A-Za-z0-9_-]+\/[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(repository) ||
        !/^[a-f0-9]{40}$/.test(commit) ||
        !/^(?:\.|[A-Za-z0-9_][A-Za-z0-9_.-]*(?:\/[A-Za-z0-9_][A-Za-z0-9_.-]*)*)$/.test(directory)) return null;
    return {existing_terraform: {repository, commit, directory}, github_connection: verifiedConnection};
  }

  function updateAvailability(data) {
    const existing = terraformMode.value === "existing";
    const lookup = data?.status === "referenced";
    const found = lookup || data?.status === "configured";
    terraformChoice.disabled = existing && !found;
    if (terraformChoice.disabled && terraformChoice.checked) {
      terraformChoice.checked = false;
      terraformChoice.dispatchEvent(new Event("change", {bubbles: true}));
    }
    sourceLabel.textContent = !existing ? "Use the generated EKS cluster"
      : lookup ? "Use the EKS cluster referenced by Terraform" : "Use EKS from this Terraform";
    sourceHint.textContent = !existing ? "Use EKS from the InfraPilot Terraform template."
      : found ? "Use the cluster this source supplies to InfraPilot."
        : "Available after InfraPilot finds an EKS definition or lookup in this source.";
  }

  function display(data) {
    inspected = data;
    document.dispatchEvent(new CustomEvent("infrapilot:terraform-outputs", {detail: data.outputs ?? []}));
    updateAvailability(data);
    const messages = {
      configured: "EKS definition found. Review the Terraform plan to see what will run.",
      referenced: "EKS lookup found. This source reads an existing cluster.",
      not_detected: "No EKS definition or lookup found in the files checked.",
      inconclusive: "EKS could not be confirmed from the source files checked.",
    };
    status.textContent = messages[data.status];
    evidence.replaceChildren(...data.evidence.map(entry => {
      const item = document.createElement("li");
      const address = document.createElement("code");
      address.textContent = entry.address;
      item.append(address, ` in ${entry.path}`);
      return item;
    }));
    evidence.hidden = !data.evidence.length;
    updateHandoff(data);
    notes.textContent = data.notes.join(" ");
    notes.hidden = !data.notes.length;
    result.hidden = false;
  }

  function updateHandoff(data) {
    const fromTerraform = form.elements.eks_source.value === "terraform";
    handoff.textContent = usesExistingPair()
      ? (fromTerraform ? "Use the Terraform outputs for the EKS cluster name and region."
        : "The Ansible inventory controls how the playbook finds its hosts.")
      : (fromTerraform || !form.elements.eks_source.value ? data.handoff : data.host_handoff).detail;
  }

  async function inspect(settings) {
    timer = undefined;
    const request = ++revision;
    button.disabled = true;
    status.textContent = "Checking the pinned Terraform source…";
    inspected = undefined;
    result.hidden = true;
    try {
      const response = await post("/onboarding/terraform-discovery", settings);
      const data = await response.json();
      if (request === revision) display(data);
    } catch (error) {
      if (request === revision) {
        status.textContent = error.message;
        updateAvailability();
      }
    } finally {
      if (request === revision) button.disabled = false;
    }
  }

  function schedule() {
    const settings = selection();
    const key = JSON.stringify([terraformMode.value, settings]);
    if (key === currentKey) {
      if (!platform.hidden && !inspected && settings?.github_connection && !button.disabled && !timer) {
        timer = setTimeout(() => inspect(settings), 400);
      }
      return;
    }
    currentKey = key;
    revision++;
    clearTimeout(timer);
    timer = undefined;
    inspected = undefined;
    updateAvailability();
    document.dispatchEvent(new CustomEvent("infrapilot:terraform-outputs", {detail: []}));
    result.hidden = true;
    button.disabled = !settings?.github_connection;
    if (!settings) status.textContent = "Choose the repository, commit and root to inspect.";
    else if (!settings.github_connection) status.textContent = "Verify the GitHub connection in Application to check this source.";
    else if (!platform.hidden) timer = setTimeout(() => inspect(settings), 400);
  }

  button.addEventListener("click", () => {
    clearTimeout(timer);
    const settings = selection();
    if (settings?.github_connection) inspect(settings);
  });
  form.addEventListener("input", event => {
    if (["terraform_repository", "terraform_commit", "terraform_directory"].includes(event.target.name)) schedule();
  });
  form.addEventListener("change", event => {
    if (event.target.name === "terraform_mode") schedule();
    if (["ansible_mode", "eks_source"].includes(event.target.name) && inspected) updateHandoff(inspected);
  });
  for (const event of ["infrapilot:setup-step", "infrapilot:setup-path", "infrapilot:github-changed", "infrapilot:github-verified"]) {
    document.addEventListener(event, schedule);
  }
  schedule();
})();
