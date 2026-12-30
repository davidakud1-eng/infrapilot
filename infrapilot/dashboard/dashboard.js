"use strict";

const runsElement = document.querySelector("#runs");
const content = document.querySelector("#content");
const title = document.querySelector("#details-title");
const placeholder = document.querySelector("#placeholder");
const notice = document.querySelector("#notice");
const input = document.querySelector("#run-id");
let selected = new URLSearchParams(location.search).get("run");
let refreshVersion = 0;
let listSnapshot = "";
const endingRuns = new Set();
const automationLabels = {
  retrying_report: "Retrying build report download",
  dispatching: "Requesting build", queued: "Build queued", waiting: "Waiting for Jenkins", building: "Building",
  blocked: "Release blocked", cancelled: "Build cancelled", build_failed: "Build failed",
  needs_review: "Needs review", deployment_failed: "Deployment failed", deploying: "Deploying",
};

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function badge(text, tone = "") {
  return node("span", text, `badge ${tone}`);
}

function time(value) {
  return value ? new Date(value).toLocaleString() : "—";
}

function summary(run) {
  if (run.recovery_status === "needs_review") return ["Recovery needs review", "bad"];
  if (run.cleanup_status === "cleaned") return ["Cleaned up", "good"];
  if (run.cleanup_status === "failed") return ["Cleanup failed", "bad"];
  if (run.cleanup_status === "cleaning") return ["Cleaning up"];
  if (run.end_requested_at) return ["Cleanup requested"];
  if (automationLabels[run.automation_stage]) {
    const stage = run.automation_stage;
    const tone = ["blocked", "cancelled", "build_failed", "needs_review", "deployment_failed"].includes(stage) ? "bad" : "";
    return [automationLabels[stage], tone];
  }
  if (run.deployment_status === "ready") return ["Ready", "good"];
  if (run.deployment_status === "failed") return ["Deployment failed", "bad"];
  if (run.deployment_status === "deploying") return ["Deploying"];
  if (run.eligible === true) return ["Eligible", "good"];
  if (run.eligible === false) return ["Release blocked", "bad"];
  if (run.build_result) return ["Build failed", "bad"];
  if (run.queue_state === "cancelled") return ["Build cancelled", "bad"];
  if (run.submission_status === "needs_review") return ["Submission needs review", "bad"];
  if (run.queue_state === "assigned") return ["Build assigned"];
  if (run.submission_status === "queued") return ["Build queued"];
  return [run.status === "planned" ? "Planned" : "Request queued"];
}

function renderList(runs) {
  runsElement.replaceChildren();
  if (!runs.length) runsElement.append(node("li", "No runs yet.", "empty"));
  for (const run of runs) {
    const item = node("li");
    const button = node("button", run.repository, "run");
    button.type = "button";
    button.setAttribute("aria-current", String(run.id === selected));
    button.append(node("span", `${run.commit.slice(0, 8)} · ${time(run.created_at)}`, "meta"));
    button.append(badge(...summary(run)));
    button.addEventListener("click", () => openRun(run.id));
    item.append(button);
    runsElement.append(item);
  }
}

function section(name, fields, statusBadge) {
  const panel = node("section");
  panel.append(node("h3", name));
  if (statusBadge) panel.append(statusBadge);
  const list = node("dl");
  for (const [label, value] of fields) {
    if (value === undefined || value === null || value === "") continue;
    const field = node("dd", String(value));
    if (label === "GitHub Actions run"
        && /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/actions\/runs\/\d+$/.test(value)) {
      const link = node("a", "Open build run");
      link.href = value;
      link.target = "_blank";
      link.rel = "noopener";
      field.replaceChildren(link);
    }
    list.append(node("dt", label), field);
  }
  if (list.childElementCount) panel.append(list);
  content.append(panel);
}

function renderDetails(run) {
  title.textContent = run.request.repository;
  placeholder.hidden = true;
  content.replaceChildren();
  const build = run.jenkins_submission;
  const evidence = run.build_evidence;
  const report = evidence?.report;
  const deployment = run.deployment;
  const target = deployment?.target;
  section("Request", [
    ["Project", run.request.project?.name], ["Run ID", run.id], ["Commit", run.request.commit], ["Requested", time(run.created_at)],
    ["Duration", `${run.request.expires_in_hours} hours`],
  ], badge(run.status));
  if (run.automation) {
    section("Workflow", [
      ["GitHub Actions run", run.automation.github_url], ["Detail", run.automation.detail],
    ], badge(automationLabels[run.automation.stage] ?? run.automation.stage));
  }
  if ((!run.request.profile?.startsWith("github-actions-") && report?.provider !== "github-actions") || build) {
    section("Jenkins", [
      ["Queue state", build?.queue_state], ["Build number", build?.build_number ?? report?.build_id],
      ["Result", build?.build_result], ["Detail", build?.detail],
      ["Build URL", report?.provider === "jenkins" ? evidence?.provenance?.build_url : null],
    ], badge(build?.status ?? (report?.provider === "jenkins" ? "Evidence recorded" : "No submission")));
  }
  section("Release evidence", [
    ["Demo gate", report ? null : run.plan?.release_gate?.outcome],
    ["Provider", report?.provider === "github-actions" ? "GitHub Actions" : null],
    ["Build ID", report?.provider === "github-actions" ? report.build_id : null],
    ["Build URL", report?.provider === "github-actions" ? evidence?.provenance?.build_url : null],
    ["Policy", report ? report.policy ?? "Default" : null],
    ["Image", report?.image],
    ...Object.entries(report?.checks ?? {}).map(([key, value]) => [key, value.outcome]),
    ...Object.entries(evidence?.decision?.blockers ?? {}).map(([key, value]) => [`Blocked: ${key}`, value]),
  ], evidence ? badge(evidence.decision.eligible ? "Eligible" : "Blocked", evidence.decision.eligible ? "good" : "bad") : badge("No CI evidence"));
  section("Deployment and cleanup", [
    ["Context", target?.context], ["Namespace", target?.namespace], ["Release", target?.release],
    ["Deployed image", target?.image],
    ...Object.entries(deployment?.result ?? {}),
    ["Expires", deployment?.expires_at ? time(deployment.expires_at) : null],
    ["Cleanup", deployment?.end_requested_at && deployment.cleanup_status === "pending" ? "Cleanup requested" : deployment?.cleanup_status],
    ["End requested", deployment?.end_requested_at ? time(deployment.end_requested_at) : null],
    ["Cleanup error", deployment?.cleanup_error],
  ], badge(deployment?.status ?? "No deployment", deployment?.status === "ready" ? "good" : deployment?.status === "failed" ? "bad" : ""));
  if (deployment?.status === "ready" && deployment.cleanup_status === "pending"
      && ["local", "kind-ci"].includes(target?.profile ?? "local")
      && Date.parse(deployment.expires_at) > Date.now()) {
    const link = node("a", "Open preview", "preview-link");
    link.href = `/runs/${encodeURIComponent(run.id)}/preview`;
    link.target = "_blank";
    link.rel = "noopener";
    const end = node("button", "End preview", "end-preview");
    end.type = "button";
    end.disabled = endingRuns.has(run.id);
    end.addEventListener("click", () => endPreview(run, end));
    const actions = node("div", undefined, "preview-actions");
    actions.append(link, end);
    content.lastElementChild.append(actions);
  }
}

async function endPreview(run, button) {
  if (endingRuns.has(run.id)) return;
  if (!window.confirm(`End preview for ${run.request.repository}? The preview link will stop working.`)) return;
  endingRuns.add(run.id);
  button.disabled = true;
  try {
    const response = await fetch(`/runs/${encodeURIComponent(run.id)}/end`, { method: "POST" });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(typeof result.detail === "string" ? result.detail : `Request failed (HTTP ${response.status}).`);
    }
    await refresh();
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    endingRuns.delete(run.id);
    if (button.isConnected) button.disabled = false;
  }
}

async function get(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (response.status === 404) throw new Error("Run not found.");
  if (!response.ok) throw new Error(`Request failed (HTTP ${response.status}).`);
  return response.json();
}

async function refresh() {
  const version = ++refreshVersion;
  notice.textContent = "Loading runs…";
  try {
    const runs = await get("/runs?limit=30");
    if (version !== refreshVersion) return;
    selected ??= runs[0]?.id ?? null;
    const snapshot = JSON.stringify([selected, runs]);
    if (snapshot !== listSnapshot) {
      renderList(runs);
      listSnapshot = snapshot;
    }
    if (selected) {
      const run = await get(`/runs/${encodeURIComponent(selected)}`);
      if (version !== refreshVersion) return;
      renderDetails(run);
    }
    notice.textContent = `Updated ${new Date().toLocaleTimeString()}`;
  } catch (error) {
    if (version === refreshVersion) notice.textContent = error.message;
  }
}

function openRun(runId) {
  selected = runId;
  const url = new URL(location.href);
  url.searchParams.set("run", selected);
  history.replaceState(null, "", url);
  title.textContent = "Run details";
  placeholder.hidden = true;
  content.replaceChildren();
  refresh();
}

document.querySelector("#lookup").addEventListener("submit", (event) => {
  event.preventDefault();
  const value = input.value.trim();
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(value)) {
    notice.textContent = "Enter the full run ID.";
    return;
  }
  openRun(value);
});
document.querySelector("#refresh").addEventListener("click", refresh);
refresh();

setInterval(() => {
  if (!document.hidden && !notice.textContent.startsWith("Loading")) refresh();
}, 5000);

const createForm = document.querySelector("#create-preview");
const createStatus = document.querySelector("#create-status");
const submitPreview = document.querySelector("#submit-preview");
const profileSelect = document.querySelector("#profile");
let pendingSubmission = null;

const projectSelect = document.querySelector("#project-id");
const repositoryInput = document.querySelector("#repository");
const workflowMode = document.querySelector("#github-workflow-mode");
let projectCatalog;

const previewSetup = new URLSearchParams(window.location.search);
const setupProfile = previewSetup.get("profile");
const setupProject = previewSetup.get("project");
const githubProfiles = ["github-actions-kind", "github-actions-eks"];
const catalogProfiles = ["jenkins-kind", ...githubProfiles];
const connectedJenkinsProfiles = ["jenkins-eks", "jenkins-kind-connected"];
if ([...connectedJenkinsProfiles, ...githubProfiles].includes(setupProfile)) {
  profileSelect.value = setupProfile;
  const setupRepository = previewSetup.get("repository") || "";
  if (githubProfiles.includes(setupProfile) && previewSetup.get("workflow") === "generated") {
    workflowMode.value = "generated";
  }
  if ((connectedJenkinsProfiles.includes(setupProfile) || workflowMode.value === "generated") && /^[A-Za-z0-9_-]+\/[A-Za-z0-9_.-]+$/.test(setupRepository)) {
    repositoryInput.value = setupRepository.slice(0, 180);
  }
  const hours = previewSetup.get("hours") || "";
  if (/^(?:[1-9]|1[0-9]|2[0-4])$/.test(hours)) document.querySelector("#expiry").value = hours;
  document.querySelector("#create-panel").open = true;
}

function usesGeneratedWorkflow() {
  return githubProfiles.includes(profileSelect.value) && workflowMode.value === "generated";
}

async function updateProjectFields(preferredProject) {
  const generated = usesGeneratedWorkflow();
  const catalogWorkflow = catalogProfiles.includes(profileSelect.value) && !generated;
  document.querySelector("#github-workflow-field").hidden = workflowMode.disabled = !githubProfiles.includes(profileSelect.value);
  document.querySelector("#repository-field").hidden = catalogWorkflow;
  repositoryInput.disabled = catalogWorkflow;
  document.querySelector("#project-field").hidden = !catalogWorkflow;
  projectSelect.disabled = !catalogWorkflow;
  const hints = {
    "jenkins-kind": "Requires a running Jenkins-to-kind worker.",
    "jenkins-kind-connected": "Requires the connected Jenkins-to-kind worker for this repository.",
    "github-actions-eks": "Requires the configured GitHub Actions-to-EKS worker for the selected project.",
    "jenkins-eks": "Requires a configured Jenkins-to-EKS worker for this repository.",
    "github-actions-kind": "Requires a running GitHub Actions-to-kind worker.",
    "local-preview": "Use the local demo worker to plan this request.",
  };
  document.querySelector("#worker-hint").textContent = generated
    ? "Requires the configured preview worker for this repository’s generated workflow." : hints[profileSelect.value];
  if (!catalogWorkflow) return;
  const selectedProject = preferredProject || projectSelect.value;
  projectSelect.replaceChildren();
  try {
    if (!projectCatalog) {
      const response = await fetch("/projects");
      if (!response.ok) throw new Error();
      projectCatalog = await response.json();
    }
    if (!catalogProfiles.includes(profileSelect.value) || usesGeneratedWorkflow()) return;
    const options = projectCatalog
      .filter(project => (project.profiles ?? [project.profile]).includes(profileSelect.value))
      .map(project => new Option(project.name, project.id));
    projectSelect.replaceChildren(...options);
    if (options.some(option => option.value === selectedProject)) projectSelect.value = selectedProject;
    if (!options.length) createStatus.textContent = "No project is configured for this workflow.";
  } catch {
    if (catalogProfiles.includes(profileSelect.value) && !usesGeneratedWorkflow()) {
      createStatus.textContent = "Could not load the project catalog. Refresh the page and try again.";
    }
  }
}

profileSelect.addEventListener("change", () => updateProjectFields());
workflowMode.addEventListener("change", () => updateProjectFields());
updateProjectFields(githubProfiles.includes(setupProfile) ? setupProject : undefined);

createForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submitPreview.disabled) return;
  const fields = new FormData(createForm);
  const projectId = fields.get("project_id");
  const repository = fields.get("repository")?.trim();
  if (!projectId && !/^[A-Za-z0-9_-]+\/[A-Za-z0-9_.-]+$/.test(repository ?? "")) {
    createStatus.textContent = usesGeneratedWorkflow() || !catalogProfiles.includes(fields.get("profile"))
      ? "Enter the repository as owner/name."
      : "Select an approved project.";
    return;
  }
  const body = JSON.stringify({
    ...(projectId ? { project_id: projectId } : { repository }),
    ...(usesGeneratedWorkflow() ? { generated_workflow: true } : {}),
    commit: fields.get("commit").trim().toLowerCase(),
    profile: fields.get("profile"),
    expires_in_hours: Number(fields.get("expiry")),
  });
  if (pendingSubmission?.body !== body) {
    pendingSubmission = { body, key: crypto.randomUUID() };
  }
  submitPreview.disabled = true;
  createStatus.textContent = "Submitting…";
  try {
    const response = await fetch("/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": pendingSubmission.key },
      body,
    });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(typeof result.detail === "string" ? result.detail : `Request rejected (HTTP ${response.status}).`);
    }
    const run = await response.json();
    pendingSubmission = null;
    createStatus.textContent = "Preview queued.";
    openRun(run.id);
  } catch (error) {
    createStatus.textContent = `Could not confirm the request. ${error.message}`;
  } finally {
    submitPreview.disabled = false;
  }
});
