(() => {
  "use strict";

  const filename = "provisioning-progress.json";
  const section = document.querySelector("#provisioning-progress");
  const followButton = section.querySelector("#follow-provision-directory");
  const openButton = section.querySelector("#open-provision-progress");
  const stopButton = section.querySelector("#stop-provision-follow");
  const input = section.querySelector("#provision-progress-file");
  const status = section.querySelector("#provision-progress-status");
  const result = section.querySelector("#provision-progress-result");
  const meta = section.querySelector("#provision-progress-meta");
  const stages = section.querySelector("#provision-progress-stages");

  const routes = {
    jenkins_eks: "Jenkins with EKS",
    jenkins_hosts: "Jenkins infrastructure",
    actions_eks: "GitHub Actions with EKS",
    jenkins_kind: "Jenkins with kind",
    actions_kind: "GitHub Actions with kind",
  };
  const states = {
    working: ["Started", "active"],
    waiting: ["Waiting for approval", "active"],
    stopped: ["Stopped", "bad"],
    complete: ["Complete", "good"],
  };

  let directory = null;
  let readVersion = 0;
  let polling = false;
  let lastSnapshot = "";

  function showStatus(message) {
    if (status.textContent !== message) status.textContent = message;
  }

  function phasesFor(snapshot) {
    if (snapshot.route.endsWith("_kind")) {
      return [
        ["preflight", "Cluster checks"], ["cluster", "Create kind cluster"],
        ["namespace", "Preview namespace"], ["readiness", "Worker settings"],
      ];
    }
    const phases = [
      ["plan", "Terraform plan"], ["approval", "Plan approval"],
      ["preflight", "Runner checks"], ["terraform", "Terraform apply"],
    ];
    if (snapshot.route === "actions_eks") {
      return [...phases, ["addons", "EKS add-ons"], ["readiness", "Namespace and worker settings"]];
    }
    if (snapshot.separate_eks) phases.push(["separate_eks", "Separate EKS cluster"]);
    phases.push(["ansible", "Ansible configuration"]);
    if (snapshot.managed_jenkins) phases.push(["managed_jenkins", "Configure managed Jenkins"]);
    phases.push(["readiness", "Jenkins job readiness"]);
    return phases;
  }

  function render(snapshot) {
    if (!snapshot || snapshot.schema_version !== 1
        || !Object.hasOwn(routes, snapshot.route) || !Object.hasOwn(states, snapshot.status)
        || typeof snapshot.separate_eks !== "boolean" || typeof snapshot.managed_jenkins !== "boolean"
        || typeof snapshot.updated_at !== "string" || !Number.isFinite(Date.parse(snapshot.updated_at))) {
      throw Error("Choose a provisioning-progress.json file created by InfraPilot.");
    }
    const phases = phasesFor(snapshot);
    const current = phases.findIndex(([phase]) => phase === snapshot.phase);
    if (current < 0) throw Error("This status file contains an unknown provisioning phase.");
    const key = JSON.stringify(snapshot);
    if (key !== lastSnapshot) {
      meta.textContent = `${routes[snapshot.route]} · Last checkpoint ${new Date(snapshot.updated_at).toLocaleString()}`;
      stages.replaceChildren();
      for (const [index, [, label]] of phases.entries()) {
        const [text, tone] = index < current ? states.complete
          : index === current ? states[snapshot.status] : ["Not started", "pending"];
        const item = document.createElement("li");
        const heading = document.createElement("strong");
        const state = document.createElement("span");
        item.className = `phase phase-${tone}`;
        heading.textContent = label;
        state.textContent = text;
        item.append(heading, state);
        stages.append(item);
      }
      lastSnapshot = key;
    }
    result.hidden = false;
    const message = {
      working: "Check the runner terminal for live command output.",
      waiting: "Review the saved plan on the runner and supply its approval to continue.",
      stopped: "The command stopped here. Check the runner terminal for the error and resume instructions.",
      complete: "The runner recorded setup completion. Follow the bundle instructions to start the preview worker.",
    }[snapshot.status];
    showStatus(directory ? `Following the selected run directory. ${message}` : `Snapshot loaded. ${message}`);
  }

  async function load(file, version) {
    if (file.name !== filename || file.size > 8192) {
      throw Error("Choose the runner’s provisioning-progress.json status file.");
    }
    let snapshot;
    try {
      snapshot = JSON.parse(await file.text());
    } catch {
      throw Error("The provisioning status file could not be read.");
    }
    if (version === readVersion) render(snapshot);
  }

  function selectDirectory(handle) {
    directory = handle;
    readVersion++;
    polling = false;
    result.hidden = true;
    stopButton.hidden = !handle;
    lastSnapshot = "";
  }

  async function pollDirectory() {
    if (!directory || polling) return;
    polling = true;
    const version = readVersion;
    try {
      const handle = await directory.getFileHandle(filename);
      const file = await handle.getFile();
      if (version === readVersion) await load(file, version);
    } catch (error) {
      if (version !== readVersion) return;
      if (error.name === "NotFoundError") showStatus("Waiting for a provisioning status file in this directory.");
      else if (error.name === "NotAllowedError") showStatus("Folder access ended. Choose the run directory again or open a status file.");
      else showStatus("The latest status could not be read. The browser will retry.");
    } finally {
      if (version === readVersion) polling = false;
    }
  }

  followButton.hidden = typeof window.showDirectoryPicker !== "function";
  followButton.addEventListener("click", async () => {
    try {
      const handle = await window.showDirectoryPicker({mode: "read"});
      selectDirectory(handle);
      await pollDirectory();
    } catch (error) {
      if (error.name !== "AbortError") showStatus("Folder access is unavailable. Open a status file instead.");
    }
  });
  stopButton.addEventListener("click", () => {
    const hasSnapshot = !result.hidden;
    selectDirectory(null);
    result.hidden = !hasSnapshot;
    showStatus(hasSnapshot ? "Folder updates stopped. Showing the last snapshot." : "Folder updates stopped.");
  });
  openButton.addEventListener("click", () => input.click());
  input.addEventListener("change", async () => {
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    selectDirectory(null);
    const version = readVersion;
    try {
      await load(file, version);
    } catch (error) {
      if (version === readVersion) showStatus(error.message);
    }
  });
  setInterval(() => {
    if (!document.hidden && !section.closest("[hidden]")) pollDirectory();
  }, 3000);
})();
