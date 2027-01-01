const previewWorkflow = (() => {
  "use strict";

  const inventoryViews = new Map();
  const savedBox = document.querySelector("#saved-preview-controls");
  const savedSelect = document.querySelector("#saved-preview-project");
  const useButton = document.querySelector("#use-saved-preview");
  const removeButton = document.querySelector("#remove-saved-preview");
  const savedStatus = document.querySelector("#saved-preview-status");
  let saved = [];

  async function call(path, method = "POST") {
    const response = await fetch(path, { method, cache: "no-store" });
    if (response.status === 204) return null;
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : `Request failed (HTTP ${response.status}).`);
    return data;
  }

  function guidance(run) {
    const deployment = run.deployment;
    const automation = run.automation;
    const stage = automation?.stage;
    if (deployment?.cleanup_status === "failed") {
      return ["Check the recorded cleanup error and confirm the preview worker is using the original cluster and namespace.", "deployment-details"];
    }
    if (deployment?.result?.recovery === "needs_review") {
      return ["Inspect the original release and namespace before resuming the worker. InfraPilot needs to verify ownership first.", "deployment-details"];
    }
    if (automation?.report_retry_exhausted === true && stage === "needs_review") {
      return ["Check that the original workflow artifact is still available, then retry downloading its report from the same build.", "retry-report"];
    }
    if (run.build_evidence?.decision?.eligible === false) {
      return ["Open Release checks to see the policy blocker. Correct the failed check or missing evidence before queuing another preview.", "run-release-checks"];
    }
    if (stage === "blocked") {
      return ["Review the worker detail for the blocked request before changing the repository or selecting another commit.", "run-release-checks"];
    }
    if (stage === "build_failed" || stage === "cancelled" || run.jenkins_submission?.queue_state === "cancelled" || run.jenkins_submission?.build_result) {
      return ["Inspect the recorded CI build for the failed or cancelled step. Analyze its log for likely causes.", "run-release-checks"];
    }
    if (stage === "deployment_failed" || deployment?.status === "failed") {
      return ["Check which deployment or health step stopped, then inspect the recorded release on the intended cluster.", "deployment-details"];
    }
    if (stage === "needs_review" || run.jenkins_submission?.status === "needs_review") {
      return ["Check the worker detail and look for the original build in CI before starting another preview.", "run-release-checks"];
    }
    return null;
  }

  function renderRecovery(run) {
    const advice = guidance(run);
    if (!advice) return;
    const [message, action] = advice;
    const area = panel("What to do next", "recovery-guide");
    area.append(node("p", message));
    const linkOrButton = node("button", action === "retry-report" ? "Retry report download"
      : action === "deployment-details" ? "View deployment details" : "View release checks");
    linkOrButton.type = "button";
    const feedback = node("p", undefined, "workflow-status");
    feedback.setAttribute("role", "status");
    linkOrButton.addEventListener("click", async () => {
      if (action !== "retry-report") {
        document.getElementById(action)?.focus();
        return;
      }
      linkOrButton.disabled = true;
      try {
        await call(`/runs/${encodeURIComponent(run.id)}/retry-report`);
        feedback.textContent = "Report retry requested for the original build.";
        await refresh();
      } catch (error) {
        feedback.textContent = error.message;
        linkOrButton.disabled = false;
      }
    });
    area.append(linkOrButton, feedback);
  }

  function registryOptions(run) {
    const report = run.build_evidence?.report;
    const image = (run.deployment?.status === "ready" ? run.deployment.target?.image : null) ?? report?.image;
    const options = [];
    if (/^(?:docker\.io|index\.docker\.io)\/[a-z0-9][a-z0-9_.-]*\/[a-z0-9][a-z0-9_.-]*@sha256:/.test(image ?? "")) {
      options.push(["dockerhub", "Docker Hub tags"]);
    }
    if (report?.checks?.artifactory || run.plan?.release_policy?.artifactory === true || run.artifactory_inventory) {
      options.push(["artifactory", "JFrog artifacts"]);
    }
    return options;
  }

  function drawInventory(output, state, goTo) {
    output.replaceChildren();
    if (!state) return;
    if (state.pending || state.error) {
      output.append(node("p", state.pending ? "Reading registry inventory…" : state.error));
      return;
    }
    const data = state.data;
    const scope = node("p", data.scope, "inventory-scope");
    output.append(scope);
    if (data.image_digest) {
      output.append(node("p", `${data.image_source === "deployed" ? "Deployed" : "Reported"} digest ${data.image_digest}`));
    } else {
      output.append(node("p", "Files in the configured JFrog path. Use the CI output to identify the artifact published by this build."));
    }
    if (!data.items.length) output.append(node("p", "No items were returned on this page."));
    const list = node("ul", undefined, "inventory-list");
    for (const item of data.items) {
      const row = node("li");
      const headline = node("div", undefined, "inventory-item-title");
      headline.append(ciLink(item.name, item.url) ?? node("strong", item.name));
      if (item.match) headline.append(badge(item.match === "manifest" ? "Digest match" : "Contains the image digest", "good"));
      row.append(headline);
      if (item.path) row.append(node("p", item.path));
      if (item.digest) row.append(node("code", item.digest));
      if (item.updated_at && Number.isFinite(Date.parse(item.updated_at))) {
        row.append(node("p", `Updated ${time(item.updated_at)}`));
      }
      if (item.size !== null && item.size !== undefined && Number.isSafeInteger(Number(item.size)) && Number(item.size) >= 0) {
        row.append(node("p", `${Number(item.size).toLocaleString()} bytes`));
      }
      list.append(row);
    }
    if (list.childElementCount) output.append(list);
    if (data.page === 1 && !data.has_more) return;
    const nav = node("div", undefined, "ci-inspection-actions");
    for (const [label, page, disabled] of [
      ["Previous page", data.page - 1, data.page <= 1],
      ["Next page", data.page + 1, !data.has_more || data.page >= 100],
    ]) {
      const button = node("button", label);
      button.type = "button";
      button.disabled = disabled;
      button.addEventListener("click", () => goTo(state.registry, page));
      nav.append(button);
    }
    nav.append(node("span", `Page ${data.page}`));
    output.append(nav);
  }

  function renderRegistry(run) {
    const options = registryOptions(run);
    if (!options.length) return;
    const area = panel("Registry inventory", "registry-inventory");
    area.dataset.registryRun = run.id;
    const controls = node("div", undefined, "ci-inspection-actions");
    const output = node("div", undefined, "inventory-output");
    output.setAttribute("aria-live", "polite");
    area.append(controls, output);

    function update() {
      const current = document.querySelector(".registry-inventory");
      if (current?.dataset.registryRun !== run.id) return;
      const state = inventoryViews.get(run.id);
      for (const button of current.querySelectorAll("[data-registry]")) {
        button.setAttribute("aria-pressed", String(button.dataset.registry === state?.registry));
      }
      drawInventory(current.querySelector(".inventory-output"), state, load);
    }

    async function load(registry, page) {
      const state = {pending: true, registry};
      inventoryViews.set(run.id, state);
      update();
      try {
        state.data = await call(`/runs/${encodeURIComponent(run.id)}/registry-inventory?registry=${registry}&page=${page}`);
      } catch (error) {
        state.error = error.message;
      }
      state.pending = false;
      if (inventoryViews.get(run.id) === state) update();
    }

    for (const [registry, label] of options) {
      const button = node("button", label);
      button.type = "button";
      button.dataset.registry = registry;
      button.addEventListener("click", () => load(registry, 1));
      controls.append(button);
    }
    update();
  }

  function renderSavedButton(run) {
    if (run.deployment?.status !== "ready" || run.build_evidence?.decision?.eligible !== true || run.request.profile === "local-preview") return;
    const area = panel("Run this project again", "repeat-project");
    area.append(node("p", "Save the repository, build route and preview duration for the next commit."));
    const button = node("button", "Save preview project");
    button.type = "button";
    const feedback = node("p", undefined, "workflow-status");
    feedback.setAttribute("role", "status");
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const project = await call(`/runs/${encodeURIComponent(run.id)}/save-project`);
        saved = [project, ...saved.filter(item => item.id !== project.id)];
        updateSaved(project.id);
        feedback.textContent = "Saved. Choose it in Create preview to run another commit.";
      } catch (error) {
        feedback.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
    area.append(button, feedback);
  }

  function updateSaved(selection = savedSelect.value) {
    const profiles = document.querySelector("#profile");
    const label = item => [...profiles.options].find(option => option.value === item.profile)?.textContent ?? item.profile;
    savedSelect.replaceChildren(new Option("Choose a saved project", ""));
    for (const item of saved) {
      const mode = item.generated_workflow ? " · generated workflow" : "";
      savedSelect.append(new Option(`${item.repository} · ${label(item)}${mode}`, item.id));
    }
    if (saved.some(item => item.id === selection)) savedSelect.value = selection;
    savedBox.hidden = saved.length === 0;
    useButton.disabled = removeButton.disabled = !savedSelect.value;
  }

  async function init(usePreset) {
    savedSelect.addEventListener("change", () => {
      useButton.disabled = removeButton.disabled = !savedSelect.value;
    });
    useButton.addEventListener("click", () => {
      const match = saved.find(item => item.id === savedSelect.value);
      if (match) usePreset(match);
    });
    removeButton.addEventListener("click", async () => {
      const match = saved.find(item => item.id === savedSelect.value);
      if (!match || !window.confirm(`Remove the saved preview setup for ${match.repository}?`)) return;
      removeButton.disabled = true;
      try {
        await call(`/saved-preview-projects/${encodeURIComponent(match.id)}`, "DELETE");
        saved = saved.filter(item => item.id !== match.id);
        savedStatus.textContent = "Saved setup removed.";
      } catch (error) {
        savedStatus.textContent = error.message;
      }
      updateSaved();
    });
    try {
      const listing = await call("/saved-preview-projects/list");
      const latest = new Set(saved.map(item => item.id));
      saved.push(...listing.filter(item => !latest.has(item.id)));
    } catch {
      // Existing databases can still use the regular preview form before init-db.
    }
    updateSaved();
    return saved;
  }

  return { init, renderRecovery, renderRegistry, renderSavedButton };
})();
