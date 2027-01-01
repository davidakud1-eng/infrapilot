(() => {
  "use strict";

  const notice = document.querySelector("#projects-notice");
  const workflowNames = {
    "jenkins-kind": "Jenkins → kind (catalog)",
    "jenkins-kind-connected": "Jenkins → kind",
    "jenkins-eks": "Jenkins → EKS",
    "github-actions-kind": "GitHub Actions → kind",
    "github-actions-eks": "GitHub Actions → EKS",
  };

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  function link(label, url, appearance = "secondary") {
    const element = node("a", label, `button ${appearance}`);
    element.href = url;
    return element;
  }

  function card(name, repository) {
    const item = node("li", undefined, "panel project-card");
    item.append(node("h3", name));
    if (repository && repository !== name) item.append(node("p", repository, "project-repository"));
    return item;
  }

  function historyLink(repository, project, name, setupId) {
    if (!repository) return null;
    const params = new URLSearchParams({app_repo: repository, app_name: name});
    if (project) params.set("app_project", project);
    if (setupId) params.set("app_setup", setupId);
    return link("View runs", `/dashboard?${params}`);
  }

  function renderRegistered(setups) {
    const list = document.querySelector("#registered-setups-list");
    for (const setup of setups) {
      const item = card(setup.name, setup.repository);
      const detail = node("div", undefined, "project-route");
      const route = node("div");
      route.append(node("strong", workflowNames[setup.profile] ?? setup.profile));
      route.append(node("small", [setup.context, setup.namespace].filter(Boolean).join(" · ")));
      detail.append(route, link("Create preview", `/dashboard?setup=${encodeURIComponent(setup.id)}`));
      item.append(detail);
      const history = historyLink(setup.repository, null, setup.name, setup.id);
      if (history) item.append(history);
      list.append(item);
    }
    document.querySelector("#registered-setups").hidden = !setups.length;
  }

  function renderSaved(setups) {
    const groups = new Map();
    for (const setup of setups) {
      const key = JSON.stringify([setup.repository.toLowerCase(), setup.project_id]);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(setup);
    }
    const list = document.querySelector("#saved-setups-list");
    for (const group of groups.values()) {
      const {name, repository, project_id: project} = group[0];
      const item = card(name, repository);
      const routes = node("ul", undefined, "project-routes");
      for (const setup of group) {
        const route = node("li", undefined, "project-route");
        const detail = node("div");
        detail.append(node("strong", workflowNames[setup.profile] ?? setup.profile));
        const source = setup.generated_workflow ? "Generated workflow · " : "";
        detail.append(node("small", `${source}${setup.expires_in_hours}h preview`));
        route.append(detail, link("Create preview", `/dashboard?saved=${encodeURIComponent(setup.id)}`));
        routes.append(route);
      }
      item.append(routes);
      const history = historyLink(repository, project, name);
      if (history) item.append(history);
      list.append(item);
    }
    document.querySelector("#saved-setups").hidden = !groups.size;
  }

  function renderCatalog(entries) {
    const list = document.querySelector("#project-catalog-list");
    for (const project of entries) {
      const item = card(project.name, project.repository);
      const controls = node("div", undefined, "catalog-preview-controls");
      const select = node("select");
      select.setAttribute("aria-label", `Workflow for ${project.name}`);
      for (const profile of project.profiles) select.add(new Option(workflowNames[profile] ?? profile, profile));
      select.value = project.profile;
      const launch = link("Create preview", "/dashboard");
      function updateLink() {
        const params = new URLSearchParams({profile: select.value, project: project.id});
        if (project.repository) params.set("repository", project.repository);
        launch.href = `/dashboard?${params}`;
      }
      select.addEventListener("change", updateLink);
      updateLink();
      controls.append(select, launch);
      item.append(controls);
      const history = historyLink(project.repository, project.id, project.name);
      if (history) item.append(history);
      list.append(item);
    }
    document.querySelector("#project-catalog").hidden = !entries.length;
  }

  function renderDrafts() {
    const drafts = setupDrafts.drafts();
    const list = document.querySelector("#setup-drafts-list");
    for (const draft of drafts) {
      const item = card(draft.name, draft.repository);
      item.append(link("Continue setup", draft.url));
      list.append(item);
    }
    document.querySelector("#setup-drafts").hidden = !drafts.length;
    return drafts.length;
  }

  async function read(path, method = "GET") {
    const response = await fetch(path, {method, cache: "no-store"});
    const data = await response.json().catch(() => null);
    if (!response.ok || !Array.isArray(data)) {
      throw Error(typeof data?.detail === "string" ? data.detail : "Request failed.");
    }
    return data;
  }

  async function load() {
    let drafts = 0;
    try {
      drafts = renderDrafts();
    } catch {
      // Catalog and saved projects still work when local browser storage is unavailable.
    }
    const [registered, saved, catalog] = await Promise.allSettled([
      read("/preview-setups/list", "POST"), read("/saved-preview-projects/list", "POST"), read("/projects"),
    ]);
    const errors = [];
    if (registered.status === "fulfilled") renderRegistered(registered.value);
    else errors.push(`Registered setups unavailable. ${registered.reason.message}`);
    if (saved.status === "fulfilled") {
      renderSaved(saved.value);
      if (!saved.value.length && !drafts && registered.status === "fulfilled" && !registered.value.length) {
        document.querySelector("#projects-empty").hidden = false;
        document.querySelector("#add-project").textContent = "Set up your first project";
      }
    } else {
      errors.push(`Saved projects unavailable. ${saved.reason.message}`);
    }
    if (catalog.status === "fulfilled") renderCatalog(catalog.value);
    else errors.push("The project catalog could not be loaded.");
    notice.textContent = errors.join(" ");
  }

  load();
})();
