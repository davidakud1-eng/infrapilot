function createSourceCombobox(datalist, input) {
  const id = datalist.id;
  const label = input.labels[0].textContent;
  const wrapper = document.createElement("div");
  const toggle = document.createElement("button");
  const chevron = document.createElement("span");
  const menu = document.createElement("div");
  const list = document.createElement("ul");
  const empty = document.createElement("p");
  let choices = [];
  let matches = [];
  let active = -1;

  wrapper.className = "source-combobox";
  toggle.type = "button";
  toggle.className = "source-combobox-toggle";
  toggle.tabIndex = -1;
  toggle.disabled = true;
  chevron.className = "ui-chevron";
  chevron.setAttribute("aria-hidden", "true");
  toggle.append(chevron);
  menu.className = "source-combobox-menu";
  menu.hidden = true;
  list.id = id;
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", `Choices for ${label}`);
  empty.setAttribute("role", "status");
  empty.textContent = "No matches. Keep typing to enter a value manually.";
  menu.append(list, empty);
  datalist.remove();
  input.removeAttribute("list");
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", id);
  input.before(wrapper);
  wrapper.append(input, toggle, menu);

  function updateExpanded(isOpen) {
    menu.hidden = !isOpen;
    input.setAttribute("aria-expanded", String(isOpen));
    toggle.setAttribute("aria-label", `${isOpen ? "Hide" : "Show"} choices for ${label}`);
  }

  function setActive(index) {
    if (active >= 0) list.children[active]?.setAttribute("aria-selected", "false");
    active = index;
    if (active < 0) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    const option = list.children[active];
    option.setAttribute("aria-selected", "true");
    input.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView?.({block: "nearest"});
  }

  function close() {
    updateExpanded(false);
    setActive(-1);
  }

  function open({filter = false} = {}) {
    if (!choices.length) return;
    setActive(-1);
    const query = filter ? input.value.trim().toLowerCase() : "";
    matches = choices.filter(value => value.toLowerCase().includes(query));
    list.replaceChildren(...matches.map((value, index) => {
      const option = document.createElement("li");
      option.id = `${id}-option-${index}`;
      option.setAttribute("role", "option");
      option.setAttribute("aria-selected", "false");
      option.textContent = value;
      return option;
    }));
    list.hidden = !matches.length;
    empty.hidden = Boolean(matches.length);
    updateExpanded(true);
  }

  function pick(index) {
    if (index < 0 || index >= matches.length) return;
    input.value = matches[index];
    input.dispatchEvent(new Event("input", {bubbles: true}));
    close();
  }

  input.addEventListener("input", () => {
    if (document.activeElement === input) open({filter: true});
  });
  input.addEventListener("click", () => {
    if (menu.hidden) open();
  });
  input.addEventListener("keydown", event => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!choices.length) return;
      event.preventDefault();
      if (menu.hidden) open();
      if (!matches.length) return;
      const next = event.key === "ArrowDown" ? Math.min(active + 1, matches.length - 1)
        : active < 0 ? matches.length - 1 : Math.max(active - 1, 0);
      setActive(next);
    } else if (event.key === "Enter" && !menu.hidden && active >= 0) {
      event.preventDefault();
      pick(active);
    } else if (event.key === "Escape" && !menu.hidden) {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  });
  toggle.addEventListener("mousedown", event => event.preventDefault());
  toggle.addEventListener("click", () => {
    if (menu.hidden) {
      input.focus();
      open();
    } else {
      close();
    }
  });
  list.addEventListener("mousedown", event => event.preventDefault());
  list.addEventListener("click", event => {
    const option = event.target.closest('[role="option"]');
    if (option) pick([...list.children].indexOf(option));
  });
  wrapper.addEventListener("focusout", event => {
    if (!wrapper.contains(event.relatedTarget)) close();
  });
  close();

  return values => {
    choices = values;
    toggle.disabled = !choices.length;
    if (!choices.length) {
      close();
      matches = [];
      list.replaceChildren();
    } else if (!menu.hidden) {
      open({filter: true});
    }
  };
}

for (const picker of document.querySelectorAll("[data-source-picker]")) {
  const component = picker.dataset.sourcePicker;
  const platform = component === "terraform" || component === "ansible";
  const repository = form.elements[platform ? `${component}_repository` : "repository"];
  const commit = form.elements[`${component}_commit`];
  const root = form.elements[`${component}_directory`];
  const playbook = form.elements.ansible_playbook;
  const branch = picker.querySelector("[data-picker-branch]");
  const status = picker.querySelector("[data-picker-status]");
  const buttons = [...picker.querySelectorAll("[data-picker-action]")];
  const reposButton = picker.querySelector('[data-picker-action="repositories"]');
  const sourceOwner = form.elements.github_source_owner;
  const lists = new Map();
  const choiceLists = new Map([...picker.querySelectorAll("datalist")].map(datalist => {
    const input = form.querySelector(`input[list="${datalist.id}"]`);
    return [datalist.id, createSourceCombobox(datalist, input)];
  }));
  let roots = [];
  let revision = 0;

  function fill(id, values) {
    choiceLists.get(id)(values);
  }

  function updatePlaybooks() {
    if (component !== "ansible") return;
    const choices = roots.find(item => item.directory === root.value.trim())?.playbooks ?? [];
    fill("ansible-playbooks", choices);
    return choices;
  }

  function resetPaths() {
    roots = [];
    if (platform) fill(`${component}-roots`, []);
    if (component === "jenkins") fill("jenkins-files", []);
    updatePlaybooks();
  }

  if (component !== "application") {
    repository.addEventListener("input", () => {
      revision++;
      resetPaths();
      if (platform) {
        const pinned = branch.selectedOptions[0]?.dataset.commit === commit.value;
        branch.replaceChildren();
        branch.parentElement.hidden = true;
        picker.querySelector('[data-picker-action="branches"]').textContent = "Load branches";
        lists.delete("branches");
        if (pinned) {
          commit.value = "";
          commit.dispatchEvent(new Event("input", {bubbles: true}));
        }
      }
      status.textContent = "";
    });
  }
  commit?.addEventListener("input", () => {
    revision++;
    resetPaths();
    if (branch.selectedOptions[0]?.dataset.commit !== commit.value) branch.value = "";
    status.textContent = "";
  });
  root?.addEventListener("input", () => {
    const choices = updatePlaybooks();
    if (choices?.length && !choices.includes(playbook.value)) {
      playbook.value = choices[0];
      playbook.dispatchEvent(new Event("input", {bubbles: true}));
    }
  });
  branch?.addEventListener("change", () => {
    const sha = branch.selectedOptions[0]?.dataset.commit;
    if (!sha) return;
    commit.value = sha;
    commit.dispatchEvent(new Event("input", {bubbles: true}));
    picker.querySelector('[data-picker-action="paths"]').click();
  });

  for (const button of buttons) {
    const action = button.dataset.pickerAction;
    const label = button.textContent;
    button.dataset.defaultLabel = label;
    button.addEventListener("click", async () => {
      const current = ++revision;
      const previous = lists.get(action);
      const page = previous?.next ?? 1;
      const description = action === "paths" ? "files" : action;
      button.disabled = true;
      status.textContent = `Loading ${description} from GitHub…`;
      try {
        const data = await (await post("/onboarding/source-choices", {
          component, action, page,
          github_connection: verifiedConnection,
          ...(action === "repositories" && sourceOwner.value.trim() ? {owner: sourceOwner.value.trim()} : {}),
          ...(action === "repositories" ? {} : {repository: repository.value.trim()}),
          ...(action === "paths" && platform ? {commit: commit.value.trim().toLowerCase()} : {}),
        })).json();
        if (current !== revision) return;
        if (action === "paths") {
          if (platform) {
            roots = data.roots;
            fill(`${component}-roots`, roots.map(item => item.directory));
            if (roots.length && !roots.some(item => item.directory === root.value.trim())) {
              status.textContent = "Choose a listed root or confirm the current path manually.";
            } else {
              status.textContent = roots.length ? "Root choices are available." : "No compatible roots found. You can enter a path manually.";
            }
            updatePlaybooks();
          } else {
            fill("jenkins-files", data.paths);
            status.textContent = data.paths.length ? "Jenkinsfile choices are available."
              : "No Jenkinsfile names found on main. You can enter a different filename manually.";
          }
        } else {
          const choices = [...(page > 1 ? previous.choices : []), ...data.choices];
          const suggested = new Set([...(page > 1 ? previous.suggested : []), ...(data.suggested ?? [])]);
          lists.set(action, {choices, next: data.next_page, suggested});
          button.textContent = data.next_page ? `Load more ${description}` : label;
          if (action === "repositories") {
            const values = [...new Set(choices)];
            fill(`${component}-repositories`, [...suggested, ...values.filter(value => !suggested.has(value))]);
          } else {
            const active = branch.value;
            branch.replaceChildren(new Option("Choose a branch", ""), ...choices.map(item => {
              const option = new Option(item.name);
              option.dataset.commit = item.commit;
              return option;
            }));
            branch.value = choices.some(item => item.name === active) ? active : "";
            branch.parentElement.hidden = !choices.length;
          }
          status.textContent = choices.length ? `${choices.length} ${description} loaded. Open the field’s dropdown or type a value.`
            : data.next_page ? `No matching ${description} on this page. Load more to continue.`
            : `No ${description} found. You can enter the source manually.`;
        }
      } catch (error) {
        if (current === revision) status.textContent = error.message;
      } finally {
        button.disabled = !verifiedConnection;
      }
    });
  }

  function resetRepositories() {
    if (!reposButton) return;
    lists.delete("repositories");
    fill(`${component}-repositories`, []);
    reposButton.textContent = reposButton.dataset.defaultLabel;
  }

  sourceOwner.addEventListener("input", () => {
    revision++;
    resetRepositories();
    status.textContent = "";
  });
  document.addEventListener("infrapilot:github-changed", () => {
    revision++;
    lists.clear();
    resetRepositories();
    resetPaths();
    if (branch) {
      branch.replaceChildren();
      branch.parentElement.hidden = true;
    }
    for (const button of buttons) {
      button.textContent = button.dataset.defaultLabel;
      button.disabled = true;
    }
    status.textContent = "Verify a GitHub connection in Application to load choices.";
  });
  document.addEventListener("infrapilot:github-verified", () => {
    for (const button of buttons) button.disabled = false;
    status.textContent = "";
    loadRepositoriesIfNeeded();
  });

  function loadRepositoriesIfNeeded() {
    if (!reposButton || !verifiedConnection || lists.has("repositories")) return;
    if (component === "application" || form.elements[`${component}_mode`]?.value === "existing") {
      reposButton.click();
    }
  }

  form.addEventListener("change", event => {
    if (event.target.name === `${component}_mode` || event.target === sourceOwner) {
      loadRepositoriesIfNeeded();
    }
  });
  for (const button of buttons) button.disabled = !verifiedConnection;
  loadRepositoriesIfNeeded();
}

{
  const status = document.querySelector("#existing-jenkins-job-status");
  const resolved = document.querySelector("#resolved-jenkins-job");
  const resolvedName = document.querySelector("#resolved-jenkins-job-name");
  const manual = document.querySelector("#existing-jenkins-job-manual");
  const showJobs = createSourceCombobox(document.querySelector("#existing-jenkins-jobs"), existingJobName);
  const fields = form.elements;
  let scope;
  let revision = 0;
  let autoSelected;

  function resetJobChoices() {
    scope = undefined;
    revision++;
    showJobs([]);
    resolved.hidden = manual.hidden = true;
    existingJobName.readOnly = false;
    status.textContent = "";
    if (autoSelected && existingJobName.value === autoSelected) {
      existingJobName.value = "";
      existingJobName.dispatchEvent(new Event("input", {bubbles: true}));
    }
    autoSelected = undefined;
  }

  async function loadJobChoices() {
    if (!setupPanels[setupStep].querySelector("#delivery-heading") || ansibleMode.value !== "existing") return;
    if (!verifiedConnection) {
      manual.hidden = false;
      status.textContent = "Verify GitHub in Application to look up jobs, or enter the configured name manually.";
      return;
    }
    const settings = {
      repository: fields.repository.value.trim(),
      github_connection: verifiedConnection,
      existing_ansible: {
        repository: fields.ansible_repository.value.trim(),
        directory: fields.ansible_directory.value.trim(),
        commit: fields.ansible_commit.value.trim().toLowerCase(),
      },
    };
    if (!settings.repository || !settings.existing_ansible.repository ||
        !/^[a-f0-9]{40}$/.test(settings.existing_ansible.commit)) {
      manual.hidden = false;
      status.textContent = "Select an Ansible commit in Platform to look up jobs, or enter the configured name.";
      return;
    }
    const key = JSON.stringify(settings);
    if (scope === key) return;
    scope = key;
    const current = ++revision;
    resolved.hidden = manual.hidden = true;
    existingJobName.readOnly = false;
    status.textContent = "Looking for Jenkins jobs in the selected Ansible commit…";
    try {
      const {jobs} = await (await post("/onboarding/jenkins-job-choices", settings)).json();
      if (current !== revision) return;
      if (jobs.length === 1) {
        [autoSelected] = jobs;
        existingJobName.value = autoSelected;
        existingJobName.readOnly = true;
        resolvedName.textContent = autoSelected;
        resolved.hidden = false;
        existingJobName.dispatchEvent(new Event("input", {bubbles: true}));
        status.textContent = "Found in the selected Ansible commit.";
      } else {
        showJobs(jobs);
        manual.hidden = false;
        status.textContent = jobs.length
          ? "Choose a matching job or enter its configured name."
          : "No InfraPilot-enabled job matched this app in the pinned defaults. Enter the configured name manually.";
      }
    } catch (error) {
      if (current !== revision) return;
      manual.hidden = false;
      status.textContent = `${error.message} You can still enter the configured name manually.`;
    }
  }

  form.addEventListener("input", event => {
    if (["repository", "ansible_repository", "ansible_commit", "ansible_directory", "ansible_mode"].includes(event.target.name)) {
      resetJobChoices();
    }
  });
  document.addEventListener("infrapilot:github-changed", resetJobChoices);
  document.addEventListener("infrapilot:github-verified", loadJobChoices);
  document.addEventListener("infrapilot:setup-step", loadJobChoices);
}
