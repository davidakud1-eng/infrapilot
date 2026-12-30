const handoffPath = "[A-Za-z_][A-Za-z0-9_-]*(?:\\.[A-Za-z0-9_-]+)*";
const handoffAlias = "[A-Za-z0-9_][A-Za-z0-9_.-]*";

function readHostOverrides(value = "") {
  return Object.fromEntries(value.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
    .map(line => line.split("=").map(part => part.trim())));
}

(() => {
  const section = document.querySelector("#terraform-handoff-section");
  const custom = document.querySelector("#handoff-mapped-fields");
  const cluster = document.querySelector("#handoff_cluster");
  const mode = form.elements.handoff_mode;
  const pairFields = document.querySelector("#existing-pair-fields");
  const pairInventory = form.elements.pair_inventory;
  const pairMap = form.elements.pair_inventory_map;
  const managedChoice = document.querySelector("#managed-handoff-choice");
  const choices = document.querySelector("#handoff-output-options");
  const fields = form.elements;
  const path = new RegExp("^" + handoffPath + "$");
  const entry = new RegExp("^" + handoffAlias + "\\s*=\\s*" + handoffPath + "$");

  function checkInventory() {
    const lines = pairMap.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    const valid = lines.length <= 60 && lines.every(line => entry.test(line))
      && Object.keys(readHostOverrides(pairMap.value)).length === lines.length;
    pairMap.setCustomValidity(valid ? "" : "Enter one unique inventory alias and Terraform output per line, up to 60 aliases.");
  }

  function update() {
    const existingTerraform = !usesExistingPlatform() && terraformMode.value === "existing";
    const pair = usesExistingPair();
    const managed = existingTerraform && ansibleMode.value === "generate";
    section.hidden = section.disabled = !existingTerraform;
    managedChoice.hidden = mode.disabled = !managed;
    custom.hidden = custom.disabled = !managed || mode.value !== "mapped";
    cluster.disabled = cluster.parentElement.hidden = fields.eks_source.value !== "terraform";
    pairFields.hidden = pairFields.disabled = !pair;
    const mapping = pair && fields.pair_inventory_mode.value === "mapped";
    document.querySelector("#pair-inventory-mapping").hidden = pairMap.disabled = !mapping;
    pairMap.required = pairInventory.required = mapping;
    pairInventory.setCustomValidity(mapping && !/\.ya?ml$/.test(pairInventory.value.trim())
      ? "Choose an explicit YAML inventory for host mapping." : "");
    const clusterFromTerraform = fields.eks_source.value === "terraform";
    for (const input of [fields.pair_region, fields.pair_cluster]) {
      input.disabled = input.parentElement.hidden = !clusterFromTerraform;
    }
    checkInventory();
    updateSetupChoices();
    updatePipelineFields();
    if (pair) {
      validationTargetFields.hidden = true;
      document.querySelector("#jenkinsfile-preview").hidden = true;
    }
    updateSetupSummary();
  }

  for (const input of section.querySelectorAll('input[list="handoff-output-options"]')) {
    const validate = () => input.setCustomValidity(path.test(input.value.trim()) ? "" : "Enter a Terraform output name or dot-separated path.");
    input.addEventListener("input", validate);
    validate();
  }
  fields.handoff_switch.addEventListener("input", () => {
    fields.handoff_switch.setCustomValidity(/^(?:[A-Za-z_][A-Za-z0-9_-]*)?$/.test(fields.handoff_switch.value.trim())
      ? "" : "Enter a Terraform variable name or leave this blank.");
  });
  fields.pair_switch.addEventListener("input", () => {
    fields.pair_switch.setCustomValidity(/^(?:[A-Za-z_][A-Za-z0-9_-]*)?$/.test(fields.pair_switch.value.trim())
      ? "" : "Enter a Terraform variable name or leave this blank.");
  });
  pairMap.addEventListener("input", checkInventory);
  pairInventory.addEventListener("input", update);
  document.addEventListener("infrapilot:setup-path", update);
  form.addEventListener("change", event => {
    if (["terraform_mode", "ansible_mode", "eks_source", "handoff_mode", "pair_inventory_mode"].includes(event.target.name)) update();
  });
  document.addEventListener("infrapilot:terraform-outputs", event => {
    choices.replaceChildren(...event.detail.map(name => new Option(name, name)));
    update();
  });
  update();
})();
