"use strict";

const runsElement = document.querySelector("#runs");
const content = document.querySelector("#content");
const title = document.querySelector("#details-title");
const placeholder = document.querySelector("#placeholder");
const notice = document.querySelector("#notice");
const input = document.querySelector("#run-id");
const previewSetup = new URLSearchParams(location.search);
const repositoryPattern = /^[A-Za-z0-9_-]+\/[A-Za-z0-9_.-]+$/;
const historyParams = new URLSearchParams();
const appRepo = previewSetup.get("app_repo") ?? "";
const appProject = previewSetup.get("app_project") ?? "";
if (appRepo.length <= 180 && repositoryPattern.test(appRepo)) {
  historyParams.set("repository", appRepo);
  if (appProject.length <= 80 && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(appProject)) {
    historyParams.set("project_id", appProject);
  }
  const appSetup = previewSetup.get("app_setup") ?? "";
  if (/^[a-f0-9-]{36}$/i.test(appSetup)) historyParams.set("setup_id", appSetup);
  const name = (previewSetup.get("app_name") ?? "").trim().slice(0, 80);
  document.querySelector("#run-project-label").textContent = `Runs for ${name || appRepo}${name && name !== appRepo ? ` · ${appRepo}` : ""}`;
  document.querySelector("#run-project-scope").hidden = false;
  document.querySelector("#create-panel").hidden = true;
}
let selected = previewSetup.get("run");
let refreshVersion = 0;
let listSnapshot = "";
let detailSnapshot = "";
let polling = false;
const endingRuns = new Set();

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

const runStatuses = {
  recovery_review: ["Recovery needs review", "bad", "attention", "Needs review"],
  cleaned: ["Cleaned up", "good", "cleaned"],
  cleanup_failed: ["Cleanup failed", "bad", "attention", "Cleanup failed"],
  cleaning: ["Cleaning up", "", "active"],
  cleanup_requested: ["Cleanup requested", "", "active"],
  expired: ["Awaiting cleanup", "", "active"],
  ready: ["Ready", "good", "ready"],
  deployment_failed: ["Deployment failed", "bad", "attention", "Deployment failed"],
  deploying: ["Deploying", "", "active"],
  eligible: ["Eligible", "good", "active"],
  blocked: ["Release blocked", "bad", "attention", "Release blocked"],
  build_failed: ["Build failed", "bad", "attention", "Build failed"],
  cancelled: ["Build cancelled", "bad", "attention", "Build cancelled"],
  submission_review: ["Submission needs review", "bad", "attention", "Needs review"],
  needs_review: ["Needs review", "bad", "attention", "Needs review"],
  assigned: ["Build assigned", "", "active"],
  queued: ["Build queued", "", "active"],
  retrying_report: ["Retrying build report download", "", "active"],
  dispatching: ["Requesting build", "", "active"],
  waiting: ["Waiting for Jenkins", "", "active"],
  building: ["Building", "", "active"],
  planned: ["Planned", "", "active"],
  requested: ["Request queued", "", "active"],
};

function summary(run) {
  if (run.recovery_status === "needs_review") return runStatuses.recovery_review;
  if (run.cleanup_status === "cleaned") return runStatuses.cleaned;
  if (run.cleanup_status === "failed") return runStatuses.cleanup_failed;
  if (run.cleanup_status === "cleaning") return runStatuses.cleaning;
  if (run.end_requested_at) return runStatuses.cleanup_requested;
  if (run.deployment_status === "ready") {
    return Date.parse(run.expires_at) <= Date.now() ? runStatuses.expired : runStatuses.ready;
  }
  if (run.deployment_status === "failed") return runStatuses.deployment_failed;
  if (run.queue_state === "cancelled" || run.build_result === "ABORTED") return runStatuses.cancelled;
  if (Object.hasOwn(runStatuses, run.automation_stage)) return runStatuses[run.automation_stage];
  if (run.deployment_status === "deploying") return runStatuses.deploying;
  if (run.eligible === true) return runStatuses.eligible;
  if (run.eligible === false) return runStatuses.blocked;
  if (run.build_result) return runStatuses.build_failed;
  if (run.submission_status === "needs_review") return runStatuses.submission_review;
  if (run.queue_state === "assigned") return runStatuses.assigned;
  if (run.submission_status === "queued") return runStatuses.queued;
  if (run.setup_name) return [`Waiting for ${run.setup_name} worker`, "", "active"];
  return run.status === "planned" ? runStatuses.planned : runStatuses.requested;
}

const overview = document.querySelector("#run-overview");
const overviewScope = document.querySelector("#overview-scope");
const reasonList = document.querySelector("#attention-reasons");
const timingValue = document.querySelector("#report-time");
const timingScope = document.querySelector("#report-time-scope");
const recentHeading = document.querySelector("#recent");
const filterButtons = [...overview.querySelectorAll("[data-run-filter]")];
const attentionOrder = ["Build failed", "Build cancelled", "Release blocked", "Deployment failed", "Cleanup failed", "Needs review"];
let recentRuns = [];
let runFilter = "all";
let overviewSnapshot = "";

for (const button of filterButtons) {
  button.addEventListener("click", () => {
    runFilter = button.dataset.runFilter;
    renderList(recentRuns);
    updateFilterControls();
  });
}

function updateFilterControls() {
  let label = "";
  for (const button of filterButtons) {
    const active = button.dataset.runFilter === runFilter;
    button.setAttribute("aria-pressed", String(active));
    if (active && runFilter !== "all") label = button.querySelector(".overview-label").textContent;
  }
  recentHeading.textContent = label ? `Recent runs · ${label}` : "Recent runs";
}

function elapsedLabel(seconds) {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  const remaining = seconds % 60;
  return hours ? `${hours}h ${minutes}m` : minutes ? `${minutes}m ${remaining}s` : `${remaining}s`;
}

function renderOverview(runs) {
  const counts = { all: runs.length, active: 0, attention: 0, ready: 0, cleaned: 0 };
  const reasons = new Map();
  const timings = [];
  for (const run of runs) {
    const [, , group, reason] = summary(run);
    counts[group]++;
    if (reason) reasons.set(reason, (reasons.get(reason) ?? 0) + 1);
    const elapsed = (Date.parse(run.build_evidence_recorded_at) - Date.parse(run.created_at)) / 1000;
    if (Number.isFinite(elapsed) && elapsed >= 0) timings.push(elapsed);
  }
  overview.hidden = false;
  overviewScope.textContent = runs.length ? `Latest ${runs.length} ${runs.length === 1 ? "run" : "runs"}` : "No runs yet";
  for (const button of filterButtons) {
    button.querySelector(".overview-count").textContent = counts[button.dataset.runFilter];
  }
  updateFilterControls();
  reasonList.replaceChildren();
  if (!reasons.size) {
    reasonList.append(node("li", "No issues in this view.", "overview-empty"));
  } else {
    const ranked = attentionOrder.filter(reason => reasons.has(reason))
      .sort((a, b) => reasons.get(b) - reasons.get(a));
    const peak = reasons.get(ranked[0]);
    for (const reason of ranked) {
      const count = reasons.get(reason);
      const row = node("li", undefined, "attention-row");
      const bar = node("progress");
      bar.max = peak;
      bar.value = count;
      bar.setAttribute("aria-hidden", "true");
      row.append(node("span", reason), bar, node("strong", String(count)));
      reasonList.append(row);
    }
  }
  if (!timings.length) {
    timingValue.textContent = "Awaiting build reports";
    timingScope.textContent = "";
    return;
  }
  timings.sort((a, b) => a - b);
  const middle = Math.floor(timings.length / 2);
  const median = timings.length % 2 ? timings[middle] : (timings[middle - 1] + timings[middle]) / 2;
  timingValue.textContent = elapsedLabel(Math.round(median));
  timingScope.textContent = `Median across ${timings.length} ${timings.length === 1 ? "recorded report" : "recorded reports"}`;
}

function renderList(runs) {
  runsElement.replaceChildren();
  const visible = runFilter === "all" ? runs : runs.filter(run => summary(run)[2] === runFilter);
  if (!visible.length) runsElement.append(node("li", runFilter === "all" ? "No runs yet." : "No runs match this status.", "empty"));
  for (const run of visible) {
    const item = node("li");
    const button = node("button", run.repository, "run");
    button.type = "button";
    button.setAttribute("aria-current", String(run.id === selected));
    button.append(node("span", `${run.commit.slice(0, 8)} · ${time(run.created_at)}`, "meta"));
    if (run.setup_name) button.append(node("span", run.setup_name, "meta"));
    button.append(badge(...summary(run)));
    button.addEventListener("click", () => openRun(run.id));
    item.append(button);
    runsElement.append(item);
  }
}

function panel(name, className) {
  const element = node("section", undefined, className);
  element.append(node("h3", name));
  content.append(element);
  return element;
}

function section(name, fields, id) {
  const list = node("dl");
  for (const [label, value] of fields) {
    if (value === undefined || value === null || value === "") continue;
    list.append(node("dt", label), node("dd", String(value)));
  }
  if (list.childElementCount) {
    const element = panel(name);
    if (id) {
      element.id = id;
      element.tabIndex = -1;
    }
    element.append(list);
  }
}

const checkNames = {
  tests: "Tests", jacoco: "JaCoCo coverage", sonar: "Sonar quality gate",
  snyk: "Snyk dependency scan", image_scan: "Image vulnerability scan", artifactory: "Artifactory publication",
  policy: "Release policy", image: "Published image",
};
const checkOutcomes = {
  pass: ["Passed", "good"], fail: ["Failed", "bad"], error: ["Error", "bad"], skipped: ["Skipped"],
};
const blockerReasons = {
  missing: "Required evidence is missing.", fail: "The required check failed.",
  error: "The check reported an error.", skipped: "The required check was skipped.",
  no_tests_executed: "No tests were recorded as executed.",
  missing_coverage: "Required coverage measurements are missing.",
  below_minimum: "Coverage is below the approved minimum.",
  digest_mismatch: "The scanned digest differs from the published image.",
  provider_mismatch: "The evidence policy does not match the build provider.",
  unapproved_or_changed: "The reported release policy differs from the approved policy.",
  version_mismatch: "The evidence format does not support the approved policy.",
};

function labelFor(labels, key) {
  return Object.hasOwn(labels, key) ? labels[key] : String(key).replaceAll("_", " ");
}

function providerBuildLink(provider, automation, submission, provenance) {
  if (provider === "GitHub Actions") {
    const saved = automation?.github_url;
    const attempt = automation?.github_attempt;
    const pinned = saved && Number.isSafeInteger(attempt) && attempt > 0 ? `${saved}/attempts/${attempt}` : null;
    for (const value of [provenance?.build_url, pinned, saved]) {
      if (/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/actions\/runs\/\d+(?:\/attempts\/\d+)?$/.test(value ?? "")) {
        return value;
      }
    }
  } else if (provider === "Jenkins") {
    const recorded = provenance?.source === "jenkins-api" ? provenance.build_url : null;
    const submitted = Number.isSafeInteger(submission?.build_number) && submission.build_number > 0
      && submission.job_url ? `${submission.job_url.replace(/\/$/, "")}/${submission.build_number}/` : null;
    for (const value of [recorded, submitted]) {
      if (!value) continue;
      try {
        const url = new URL(value);
        if (url.protocol === "https:" && !url.username && !url.password && !url.search && !url.hash
            && /^\/(?:[^/]+\/)*job\/[^/]+\/\d+\/?$/.test(url.pathname)) return url.href;
      } catch {
        // A saved link can be missing or malformed in older runs.
      }
    }
  }
  return null;
}

function renderProgress(run, provider) {
  const { automation, build_evidence: evidence, deployment, jenkins_submission: submission } = run;
  const stage = automation?.stage;
  const recovery = deployment?.result?.recovery === "needs_review";
  const status = summary({
    status: run.status, automation_stage: stage, eligible: evidence?.decision?.eligible,
    deployment_status: deployment?.status, cleanup_status: deployment?.cleanup_status,
    end_requested_at: deployment?.end_requested_at, expires_at: deployment?.expires_at, setup_name: run.setup?.name, recovery_status: deployment?.result?.recovery,
    queue_state: submission?.queue_state, submission_status: submission?.status, build_result: submission?.build_result,
  });
  const section = panel("Run progress", "run-progress");
  const overview = node("div", undefined, "run-overview");
  const request = run.request;
  const target = request.profile?.endsWith("-eks") ? "EKS"
    : request.profile?.includes("kind") || request.profile === "local-preview" ? "kind" : null;
  overview.append(badge(...status), node("span", [provider, target, request.commit.slice(0, 8)].filter(Boolean).join(" · ")));
  const href = providerBuildLink(provider, automation, submission, evidence?.provenance);
  if (href) {
    const link = node("a", `Open ${provider} build`, "ci-build-link");
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    overview.append(link);
  }
  section.append(overview);
  const detail = deployment?.cleanup_error ?? (recovery ? deployment.result.reason : null) ?? automation?.detail ?? submission?.detail;
  if (detail) section.append(node("p", detail, "run-feedback"));

  const waiting = ["Not started", "pending"];
  const build = evidence ? ["Report received", "good"]
    : stage === "build_failed" || submission?.build_result ? ["Failed", "bad"]
    : stage === "cancelled" || submission?.queue_state === "cancelled" ? ["Cancelled", "bad"]
    : stage === "retrying_report" ? ["Waiting for report", "active"]
    : stage === "building" ? ["Running", "active"]
    : stage === "blocked" || stage === "needs_review" || submission?.status === "needs_review" ? ["Needs review", "bad"]
    : stage === "queued" || stage === "waiting" || submission?.status === "queued" ? ["Queued", "active"]
    : stage === "dispatching" || submission?.status === "submitting" ? ["Dispatching", "active"]
    : request.profile === "local-preview" ? ["Local demo", "pending"] : waiting;
  const gate = evidence?.decision?.eligible === true ? ["Eligible", "good"]
    : evidence?.decision?.eligible === false || stage === "blocked" ? ["Blocked", "bad"]
    : request.profile === "local-preview" && run.plan?.release_gate?.outcome
      ? [run.plan.release_gate.outcome === "pass" ? "Demo pass" : "Demo gate", "pending"] : ["Awaiting evidence", "pending"];
  const deploy = deployment?.status === "ready" ? ["Ready", "good"]
    : deployment?.status === "failed" || stage === "deployment_failed" ? ["Failed", "bad"]
    : recovery ? ["Needs review", "bad"]
    : deployment?.status === "deploying" || stage === "deploying" ? ["Deploying", "active"] : waiting;
  const health = deployment?.result?.http_check === "passed" ? ["Verified", "good"]
    : deploy[1] === "bad" && deployment?.result?.step === "http_check" ? ["Failed", "bad"]
    : deployment?.status === "ready" ? ["Not reported", "pending"]
    : deploy[1] === "active" ? ["Waiting for rollout", "pending"] : waiting;
  const cleanup = deployment?.cleanup_status === "cleaned" ? ["Complete", "good"]
    : deployment?.cleanup_status === "failed" ? ["Failed", "bad"]
    : deployment?.cleanup_status === "cleaning" ? ["Running", "active"]
    : deployment?.end_requested_at ? ["Requested", "active"]
    : deployment?.status === "ready" && deployment?.expires_at ? ["Scheduled", "pending"] : waiting;

  const timeline = node("ol", undefined, "run-timeline");
  for (const [label, [state, tone]] of [
    ["Request", run.status === "planned" ? ["Planned", "good"] : ["Queued", "active"]],
    ["Build", build], ["Release gate", gate], ["Deploy", deploy], ["Health", health], ["Cleanup", cleanup],
  ]) {
    const step = node("li", undefined, `phase phase-${tone}`);
    step.append(node("strong", label), node("span", state));
    timeline.append(step);
  }
  section.append(timeline);
}

function addCoverage(card, check, kind) {
  const covered = check[`covered_${kind}`];
  const missed = check[`missed_${kind}`];
  if (!Number.isFinite(covered) || !Number.isFinite(missed) || covered + missed <= 0) return;
  const percent = 100 * covered / (covered + missed);
  const formatted = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(percent);
  const label = `${formatted}% of ${kind} covered`;
  const measurement = node("div", undefined, "check-measurement");
  const meter = node("meter");
  meter.min = 0;
  meter.max = 100;
  meter.value = percent;
  meter.setAttribute("aria-label", label);
  measurement.append(node("span", label), meter);
  card.append(measurement);
}

const ciViews = new Map();

function ciLink(label, href) {
  if (!href) return null;
  try {
    const url = new URL(href);
    if (url.protocol !== "https:" || url.username || url.password) return null;
  } catch {
    return null;
  }
  const link = node("a", label);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function ciViewKey(run) {
  return JSON.stringify([
    run.id, run.automation?.github_run_id, run.automation?.github_attempt, run.jenkins_submission?.build_number,
  ]);
}

function inspectAvailable(run) {
  const stage = run.automation?.stage;
  return run.build_evidence
    || run.jenkins_submission?.build_result || ["build_failed", "cancelled", "needs_review", "retrying_report"].includes(stage);
}

async function inspectCI(run, action) {
  const key = ciViewKey(run);
  const state = ciViews.get(key) ?? {};
  if (state[action]?.pending) return;
  state[action] = {pending: true};
  ciViews.set(key, state);
  const active = () => document.querySelector(".release-checks")?.dataset.ciKey === key;
  const update = () => {
    const panel = document.querySelector(".release-checks");
    if (active()) updateCIControls(panel, state);
  };
  update();
  try {
    const response = await fetch(`/runs/${encodeURIComponent(run.id)}/inspect-ci?action=${action}`, {
      method: "POST", cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : `Inspection failed (HTTP ${response.status}).`);
    state[action] = {data};
  } catch (error) {
    state[action] = {error: error.message};
  }
  update();
}

function updateCIControls(section, state) {
  const btn = section.querySelector("[data-ci-artifacts]");
  const analyze = section.querySelector("[data-ci-log]");
  btn.disabled = Boolean(state.artifacts?.pending);
  analyze.disabled = Boolean(state.log?.pending);
  const artifacts = section.querySelector("[data-artifact-results]");
  const analysis = section.querySelector("[data-log-results]");
  artifacts.replaceChildren();
  analysis.replaceChildren();
  if (state.artifacts?.pending) artifacts.append(node("p", "Checking artifacts for this build…"));
  if (state.artifacts?.error) artifacts.append(node("p", state.artifacts.error));
  const matches = state.artifacts?.data?.artifacts;
  if (matches?.length) {
    const list = node("ul", undefined, "ci-artifact-list");
    for (const artifact of matches) {
      const link = ciLink(artifact.label, artifact.url);
      if (!link) continue;
      const item = node("li");
      item.append(link);
      list.append(item);
    }
    artifacts.append(list);
  } else if (matches) {
    artifacts.append(node("p", "No supported artifacts were confirmed for this build. Open the CI run for available results."));
  }

  for (const links of section.querySelectorAll("[data-check-links]")) {
    links.querySelectorAll("[data-artifact-link]").forEach(link => link.remove());
    for (const artifact of matches ?? []) {
      if (!artifact.checks.includes(links.dataset.checkLinks)) continue;
      const link = ciLink(artifact.label, artifact.url);
      if (!link) continue;
      link.dataset.artifactLink = "";
      links.prepend(link);
    }
  }

  if (state.log?.pending) analysis.append(node("p", "Reading and checking the recorded CI log…"));
  if (state.log?.error) analysis.append(node("p", state.log.error));
  const result = state.log?.data;
  if (!result) return;
  const count = new Intl.NumberFormat().format(result.lines_scanned);
  analysis.append(node("p", `Scanned ${count} log ${result.lines_scanned === 1 ? "line" : "lines"}. ${result.findings.length
    ? "These messages may explain the failure." : "No recognized failure messages were found. Check the original CI console."}`));
  if (!result.findings.length) return;
  const list = node("ul", undefined, "ci-finding-list");
  for (const item of result.findings) {
    const finding = node("li");
    finding.append(node("strong", item.check), node("span", `Log ${item.log} · line ${item.line}`), node("p", item.hint));
    list.append(finding);
  }
  analysis.append(list);
}

function renderCIControls(section, run, buildUrl, consoleUrl) {
  if (!buildUrl) return;
  section.dataset.ciKey = ciViewKey(run);
  const actions = node("div", undefined, "ci-inspection-actions");
  const full = ciLink("Open CI console", consoleUrl);
  if (full) actions.append(full);
  if (!inspectAvailable(run)) {
    section.append(actions);
    return;
  }
  for (const [action, label] of [["artifacts", "Find build artifacts"], ["log", "Analyze CI log"]]) {
    const button = node("button", label);
    button.type = "button";
    button.setAttribute(`data-ci-${action}`, "");
    button.addEventListener("click", () => inspectCI(run, action));
    actions.append(button);
  }
  const artifacts = node("div", undefined, "ci-inspection-results");
  artifacts.dataset.artifactResults = "";
  artifacts.setAttribute("aria-live", "polite");
  const analysis = node("div", undefined, "ci-inspection-results");
  analysis.dataset.logResults = "";
  analysis.setAttribute("aria-live", "polite");
  section.append(actions, artifacts, analysis);
  updateCIControls(section, ciViews.get(section.dataset.ciKey) ?? {});
}

function renderDeploymentArtifact(image) {
  if (typeof image !== "string" || !/@sha256:[a-f0-9]{64}$/.test(image)) return;
  const actions = node("div", undefined, "ci-inspection-actions image-actions");
  const copy = node("button", "Copy deployed image reference");
  copy.type = "button";
  const feedback = node("span", undefined, "copy-feedback");
  feedback.setAttribute("role", "status");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(image);
      feedback.textContent = "Image reference copied.";
    } catch {
      feedback.textContent = "Copy the image reference from the deployment details.";
    }
  });
  actions.append(copy);
  const docker = /^(?:docker\.io|index\.docker\.io)\/([a-z0-9_.-]+)\/([a-z0-9_.-]+)@sha256:/.exec(image);
  if (docker) actions.append(ciLink("Open Docker Hub repository", `https://hub.docker.com/r/${docker[1]}/${docker[2]}`));
  actions.append(feedback);
  content.lastElementChild.append(actions);
}

function renderEvidence(run, provider) {
  const evidence = run.build_evidence;
  const report = evidence?.report;
  const decision = evidence?.decision;
  const section = panel("Release checks", "release-checks");
  section.id = "run-release-checks";
  section.tabIndex = -1;
  const buildUrl = providerBuildLink(provider, run.automation, run.jenkins_submission, evidence?.provenance);
  const consoleUrl = buildUrl && provider === "Jenkins" ? `${buildUrl.replace(/\/?$/, "/")}console` : buildUrl;
  if (!report) {
    const stage = run.automation?.stage;
    const stopped = ["build_failed", "cancelled", "blocked", "needs_review"].includes(stage)
      || run.jenkins_submission?.build_result || run.jenkins_submission?.queue_state === "cancelled";
    const message = stopped ? "No build report was recorded. Open the CI build for available logs and results."
      : run.request.profile === "local-preview" ? "This demo uses a simulated release gate."
      : "Check results appear after InfraPilot receives the CI build report.";
    section.append(node("p", message, "run-feedback"));
    renderCIControls(section, run, buildUrl, consoleUrl);
    return;
  }
  const summary = node("div", undefined, "evidence-summary");
  if (decision) summary.append(decision.eligible ? badge("Release eligible", "good") : badge("Release blocked", "bad"));
  if (run.build_evidence_recorded_at) {
    summary.append(node("span", `Report recorded ${time(run.build_evidence_recorded_at)}`));
    const elapsed = Math.floor((Date.parse(run.build_evidence_recorded_at) - Date.parse(run.created_at)) / 1000);
    if (Number.isFinite(elapsed) && elapsed >= 0) {
      summary.append(node("span", `Request to report: ${elapsedLabel(elapsed)}`));
    }
  }
  section.append(summary);

  const blockers = decision?.blockers ?? {};
  const checks = report.checks ?? {};
  const optional = ["sonar", "snyk", "artifactory"];
  const keys = new Set([...Object.keys(checks), ...Object.keys(blockers), ...optional]);
  const policy = run.plan?.release_policy;
  const grid = node("ul", undefined, "check-grid");
  for (const key of keys) {
    const check = Object.hasOwn(checks, key) ? checks[key] : null;
    const blocker = Object.hasOwn(blockers, key) ? blockers[key] : null;
    const name = labelFor(checkNames, key);
    const result = check && Object.hasOwn(checkOutcomes, check.outcome) ? checkOutcomes[check.outcome]
      : blocker ? ["Blocked", "bad"] : optional.includes(key) && policy?.[key] === false ? ["Not selected"] : ["Not reported"];
    const card = node("li", undefined, "check-card");
    const heading = node("div", undefined, "check-heading");
    heading.append(node("strong", name), blocker ? badge("Blocked", "bad") : badge(...result));
    card.append(heading);
    if (blocker) {
      card.append(node("p", labelFor(blockerReasons, blocker), "check-blocker"));
      if (check) card.append(node("p", `CI reported ${result[0].toLowerCase()}.`));
    }
    if (check && Number.isSafeInteger(check.executed)) {
      card.append(node("p", `Tests executed: ${check.executed.toLocaleString()}`));
    }
    if (key === "jacoco" && check) {
      addCoverage(card, check, "lines");
      addCoverage(card, check, "branches");
    }
    if (consoleUrl && (check || blocker)) {
      const links = node("div", undefined, "check-links");
      links.dataset.checkLinks = key;
      links.append(ciLink("CI output", consoleUrl));
      card.append(links);
    }
    grid.append(card);
  }
  section.append(grid);
  renderCIControls(section, run, buildUrl, consoleUrl);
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
  const profile = run.request.profile ?? "";
  const provider = report?.provider === "github-actions" || profile.startsWith("github-actions-") ? "GitHub Actions"
    : report?.provider === "jenkins" || profile.startsWith("jenkins-") || build ? "Jenkins" : "Local demo";
  renderProgress(run, provider);
  previewWorkflow.renderRecovery(run);
  renderEvidence(run, provider);
  section("Run context", [
    ["Preview setup", run.setup?.name], ["Setup cluster", run.setup?.eks_cluster_arn ?? run.setup?.context],
    ["Setup namespace", run.setup?.namespace], ["Setup Jenkins job", run.setup?.jenkins_job],
    ["Setup workflow repository", run.setup?.workflow_repository],
    ["Project", run.request.project?.name], ["Run ID", run.id], ["Commit", run.request.commit], ["Requested", time(run.created_at)],
    ["Duration", `${run.request.expires_in_hours} hours`],
    ["Build ID", report?.build_id ?? build?.build_number ?? run.automation?.github_run_id],
    ["Build result", build?.build_result],
    ["Report source", evidence?.provenance?.source === "jenkins-api" ? "Jenkins API"
      : evidence?.provenance ? provider : report ? "Imported report" : null],
    ["Report policy", report?.policy],
    ["Reported image", report?.image],
  ]);
  section("Deployment and cleanup", [
    ["Context", target?.context], ["Namespace", target?.namespace], ["Release", target?.release],
    ["Deployed image", target?.image],
    ["Rollout check", deployment?.result?.rollout], ["Image check", deployment?.result?.image_check],
    ["HTTP health check", deployment?.result?.http_check], ["Stopped at", deployment?.result?.step],
    ["Deployment error", deployment?.result?.error], ["Recovery", deployment?.result?.recovery],
    ["Expires", deployment?.expires_at ? time(deployment.expires_at) : null],
    ["Cleanup", deployment?.end_requested_at && deployment.cleanup_status === "pending" ? "Cleanup requested" : deployment?.cleanup_status],
    ["End requested", deployment?.end_requested_at ? time(deployment.end_requested_at) : null],
  ], "deployment-details");
  if (deployment?.status === "ready") renderDeploymentArtifact(target?.image);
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
  previewWorkflow.renderRegistry(run);
  previewWorkflow.renderSavedButton(run);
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
  if (response.status === 404) throw new Error(historyParams.size ? "Run not found in this project." : "Run not found.");
  if (!response.ok) throw new Error(`Request failed (HTTP ${response.status}).`);
  return response.json();
}

async function refresh(quiet = false) {
  const version = ++refreshVersion;
  polling = true;
  if (!quiet) notice.textContent = "Loading runs…";
  try {
    const params = new URLSearchParams(historyParams);
    params.set("limit", "30");
    const runs = await get(`/runs?${params}`);
    if (version !== refreshVersion) return;
    selected ??= runs[0]?.id ?? null;
    recentRuns = runs;
    const overviewKey = JSON.stringify(runs.map(run => [run, summary(run)[0]]));
    if (overviewKey !== overviewSnapshot) {
      renderOverview(runs);
      overviewSnapshot = overviewKey;
    }
    const snapshot = JSON.stringify([selected, overviewKey]);
    let changed = snapshot !== listSnapshot;
    if (changed) {
      renderList(runs);
      listSnapshot = snapshot;
    }
    if (selected) {
      const run = await get(`/runs/${encodeURIComponent(selected)}${historyParams.size ? `?${historyParams}` : ""}`);
      if (version !== refreshVersion) return;
      const { updated_at, ...detail } = run;
      const snapshot = JSON.stringify([detail, Date.parse(run.deployment?.expires_at) > Date.now()]);
      if (snapshot !== detailSnapshot) {
        renderDetails(run);
        detailSnapshot = snapshot;
        changed = true;
      }
    }
    if (!quiet || changed || !notice.textContent.startsWith("Updated")) {
      notice.textContent = `Updated ${new Date().toLocaleTimeString()}`;
    }
  } catch (error) {
    if (version === refreshVersion) notice.textContent = error.message;
  } finally {
    if (version === refreshVersion) polling = false;
  }
}

function openRun(runId) {
  selected = runId;
  detailSnapshot = "";
  const url = new URL(location.href);
  url.searchParams.set("run", selected);
  history.replaceState(null, "", url);
  title.textContent = "Run details";
  title.focus();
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
document.querySelector("#refresh").addEventListener("click", () => refresh());
refresh();

setInterval(() => {
  if (!document.hidden && !polling) refresh(true);
}, 5000);

const createForm = document.querySelector("#create-preview");
const createStatus = document.querySelector("#create-status");
const submitPreview = document.querySelector("#submit-preview");
const profileSelect = document.querySelector("#profile");
let pendingSubmission = null;
let lockedSetup = null;

const projectSelect = document.querySelector("#project-id");
const repositoryInput = document.querySelector("#repository");
const workflowMode = document.querySelector("#github-workflow-mode");
let projectCatalog;
let projectFieldsVersion = 0;

const setupProfile = previewSetup.get("profile");
const setupProject = previewSetup.get("project");
const registeredId = previewSetup.get("setup");
const githubProfiles = ["github-actions-kind", "github-actions-eks"];
const catalogProfiles = ["jenkins-kind", ...githubProfiles];
const connectedJenkinsProfiles = ["jenkins-eks", "jenkins-kind-connected"];
const setupRepository = previewSetup.get("repository") || "";
const launchedSetup = !historyParams.size && [...catalogProfiles, ...connectedJenkinsProfiles].includes(setupProfile);
if (launchedSetup) {
  profileSelect.value = setupProfile;
  if (githubProfiles.includes(setupProfile) && previewSetup.get("workflow") === "generated") {
    workflowMode.value = "generated";
  }
  if ((connectedJenkinsProfiles.includes(setupProfile) || workflowMode.value === "generated") && repositoryPattern.test(setupRepository)) {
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
  if (lockedSetup) return;
  const version = ++projectFieldsVersion;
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
    if (version !== projectFieldsVersion || !catalogProfiles.includes(profileSelect.value) || usesGeneratedWorkflow()) return;
    const options = projectCatalog
      .filter(project => (project.profiles ?? [project.profile]).includes(profileSelect.value))
      .map(project => new Option(project.name, project.id));
    projectSelect.replaceChildren(...options);
    if (options.some(option => option.value === selectedProject)) projectSelect.value = selectedProject;
    if (!options.length) createStatus.textContent = "No project is configured for this workflow.";
  } catch {
    if (version === projectFieldsVersion && catalogProfiles.includes(profileSelect.value) && !usesGeneratedWorkflow()) {
      createStatus.textContent = "Could not load the project catalog. Refresh the page and try again.";
    }
  }
}

profileSelect.addEventListener("change", () => updateProjectFields());
workflowMode.addEventListener("change", () => updateProjectFields());
function showSetupLock(app = "Preview setup", workflow = "") {
  createForm.dataset.setupLocked = "";
  document.querySelector("#preview-setup-lock").hidden = false;
  document.querySelector("#preview-setup-app").textContent = app;
  document.querySelector("#preview-setup-route").textContent = workflow;
}

function lockPreviewSetup({name, repository, projectId}) {
  const profile = profileSelect.value;
  const generated = usesGeneratedWorkflow();
  lockedSetup = Object.freeze({
    profile, repository,
    ...(projectId ? {project_id: projectId} : {}),
    ...(generated ? {generated_workflow: true} : {}),
  });
  const title = name && name !== repository ? `${name} · ${repository}` : repository;
  const source = generated ? " · Generated workflow" : "";
  showSetupLock(title, `${profileSelect.selectedOptions[0].textContent}${source}`);
  for (const field of [profileSelect, projectSelect, repositoryInput, workflowMode]) field.disabled = true;
  submitPreview.disabled = false;
  createStatus.textContent = "Enter the commit you want to preview.";
  document.querySelector("#commit").focus();
}

function setupUnavailable(message) {
  showSetupLock("Preview setup unavailable");
  createStatus.textContent = message;
  submitPreview.disabled = true;
}

async function useSavedSetup(project) {
  showSetupLock("Loading the saved setup…");
  submitPreview.disabled = true;
  profileSelect.value = project.profile;
  workflowMode.value = project.generated_workflow ? "generated" : "approved";
  repositoryInput.value = project.repository;
  document.querySelector("#expiry").value = project.expires_in_hours;
  document.querySelector("#commit").value = "";
  await updateProjectFields(project.project_id);
  const catalogEntry = projectCatalog?.find(item => item.id === project.project_id);
  const validCatalog = projectSelect.disabled || (projectSelect.value === project.project_id
    && catalogEntry?.repository?.toLowerCase() === project.repository.toLowerCase());
  if (!profileSelect.value || !repositoryPattern.test(project.repository) || !validCatalog) {
    setupUnavailable("Choose another setup in Projects.");
    return;
  }
  lockPreviewSetup({name: project.name, repository: project.repository, projectId: project.project_id});
}

function useRegisteredSetup(setup) {
  lockedSetup = Object.freeze({setup_id: setup.id});
  profileSelect.value = setup.profile;
  const workflow = profileSelect.selectedOptions[0]?.textContent ?? setup.profile;
  const target = [setup.context, setup.namespace].filter(Boolean).join(" / ");
  showSetupLock(`${setup.name} · ${setup.repository}`, [workflow, target].filter(Boolean).join(" · "));
  document.querySelector("#registered-preview-controls").hidden = true;
  document.querySelector("#expiry").value = setup.expires_in_hours;
  const commit = document.querySelector("#commit");
  commit.value = "";
  for (const field of [profileSelect, projectSelect, repositoryInput, workflowMode]) field.disabled = true;
  document.querySelector("#worker-hint").textContent = `Queued previews wait for the worker registered for ${setup.name}.`;
  createStatus.textContent = "Enter the commit you want to preview.";
  submitPreview.disabled = false;
  commit.focus();
}

async function registeredSetups() {
  const response = await fetch("/preview-setups/list", {method: "POST", cache: "no-store"});
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw Error(typeof data.detail === "string" ? data.detail : "Could not load registered preview setups.");
  }
  return response.json();
}

async function chooseRegisteredSetup() {
  const controls = document.querySelector("#registered-preview-controls");
  const select = document.querySelector("#registered-preview-setup");
  const feedback = document.querySelector("#registered-preview-status");
  createForm.dataset.setupLocked = "";
  submitPreview.disabled = true;
  controls.hidden = false;
  document.querySelector("#worker-hint").textContent = "";
  const manual = document.querySelector("#manual-preview");
  manual.addEventListener("click", async () => {
    delete createForm.dataset.setupLocked;
    controls.hidden = true;
    submitPreview.disabled = false;
    await updateProjectFields();
    await previewWorkflow.init(useSavedSetup);
  }, {once: true});
  try {
    const setups = await registeredSetups();
    if (controls.hidden) return;
    select.replaceChildren(new Option("Choose a setup", ""));
    for (const setup of setups) select.add(new Option(`${setup.name} · ${setup.repository}`, setup.id));
    select.disabled = setups.length === 0;
    if (!setups.length) feedback.textContent = "Set up an app and start its worker to register a preview setup.";
    select.addEventListener("change", () => {
      const setup = setups.find(item => item.id === select.value);
      if (setup) useRegisteredSetup(setup);
    });
  } catch (error) {
    if (controls.hidden) return;
    select.disabled = true;
    feedback.textContent = error.message;
  }
}

async function initializePreviewForm() {
  if (historyParams.size) {
    await previewWorkflow.init(useSavedSetup);
    return;
  }
  if (registeredId) {
    document.querySelector("#create-panel").open = true;
    showSetupLock("Loading the registered setup…");
    submitPreview.disabled = true;
    try {
      const setup = (await registeredSetups()).find(item => item.id === registeredId);
      if (!setup) throw Error("This registered setup could not be found. Choose a setup in Projects.");
      useRegisteredSetup(setup);
    } catch (error) {
      setupUnavailable(error.message);
    }
    return;
  }
  const savedId = previewSetup.get("saved");
  if (!savedId && !launchedSetup) {
    await chooseRegisteredSetup();
    return;
  }
  document.querySelector("#create-panel").open = true;
  showSetupLock("Loading the preview setup…");
  submitPreview.disabled = true;
  if (savedId) {
    const saved = await previewWorkflow.init(useSavedSetup);
    const preset = saved.find(item => item.id === savedId);
    if (preset) await useSavedSetup(preset);
    else setupUnavailable("This saved project could not be loaded. Choose another setup in Projects.");
    return;
  }
  await updateProjectFields(catalogProfiles.includes(setupProfile) ? setupProject : undefined);
  const catalogEntry = projectSelect.disabled ? null : projectCatalog?.find(item => item.id === setupProject);
  const repository = projectSelect.disabled ? setupRepository : catalogEntry?.repository;
  const matchesCatalog = projectSelect.disabled || (projectSelect.value === setupProject
    && (!setupRepository || repository?.toLowerCase() === setupRepository.toLowerCase()));
  if (!repositoryPattern.test(repository ?? "") || !matchesCatalog) {
    setupUnavailable("This application and workflow could not be loaded. Choose another setup in Projects.");
  } else {
    lockPreviewSetup({name: catalogEntry?.name, repository, projectId: catalogEntry?.id});
  }
}
initializePreviewForm();

createForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submitPreview.disabled) return;
  const fields = new FormData(createForm);
  const projectId = fields.get("project_id");
  const profile = fields.get("profile");
  const repository = fields.get("repository")?.trim();
  const generated = usesGeneratedWorkflow();
  if (!lockedSetup && !projectId && !repositoryPattern.test(repository ?? "")) {
    createStatus.textContent = generated || !catalogProfiles.includes(profile)
      ? "Enter the repository as owner/name."
      : "Select an approved project.";
    return;
  }
  const catalogRepository = projectCatalog?.find(project => project.id === projectId)?.repository;
  const route = lockedSetup ?? {
    profile,
    ...(projectId ? { project_id: projectId, ...(catalogRepository ? {repository: catalogRepository} : {}) } : { repository }),
    ...(generated ? { generated_workflow: true } : {}),
  };
  const body = JSON.stringify({
    ...route,
    commit: fields.get("commit").trim().toLowerCase(),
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
