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
  const vault = component === "vault";
  const repository = form.elements[vault ? "vault_github_repository" : platform ? `${component}_repository` : "repository"];
  const commit = form.elements[vault ? "vault_github_commit" : `${component}_commit`];
  const vaultPath = vault ? form.elements.vault_github_path : null;
  const root = form.elements[`${component}_directory`];
  const playbook = form.elements.ansible_playbook;
  const branch = picker.querySelector("[data-picker-branch]");
  const status = picker.querySelector("[data-picker-status]");
  const buttons = [...picker.querySelectorAll("[data-picker-action]")];
  const reposButton = picker.querySelector('[data-picker-action="repositories"]');
  const branchesButton = picker.querySelector('[data-picker-action="branches"]');
  const pathsButton = picker.querySelector('[data-picker-action="paths"]');
  const sourceOwner = form.elements.github_source_owner;
  const lists = new Map();
  const choiceLists = new Map([...picker.querySelectorAll("datalist")].map(datalist => {
    const input = form.querySelector(`input[list="${datalist.id}"]`);
    return [datalist.id, createSourceCombobox(datalist, input)];
  }));
  let roots = [];
  let revision = 0;
  let vaultLookupTimer;
  const vaultRequests = {repositories: 0, branches: 0, paths: 0};

  function fill(id, values) {
    choiceLists.get(id)(values);
  }

  function updatePlaybooks() {
    if (component !== "ansible") return;
    const selected = roots.find(item => item.directory === root.value.trim());
    const choices = selected?.playbooks ?? [];
    fill("ansible-playbooks", choices);
    document.querySelector("#ansible-inventories").replaceChildren(
      ...(selected?.inventories ?? []).map(path => new Option(path, path))
    );
    return choices;
  }

  function resetPaths() {
    roots = [];
    if (platform) fill(`${component}-roots`, []);
    if (component === "jenkins") fill("jenkins-files", []);
    if (vault) fill("vault-files", []);
    updatePlaybooks();
  }

  function scheduleVaultLookup() {
    if (!vault) return;
    clearTimeout(vaultLookupTimer);
    const selected = form.elements.vault_source_mode.value === "github";
    if (!selected || repository.disabled || !verifiedConnection
        || !/^[A-Za-z0-9_-]+\/[A-Za-z0-9][A-Za-z0-9_.-]*$/.test(repository.value.trim())) return;
    vaultLookupTimer = setTimeout(() => {
      if (/^[a-f0-9]{40}$/i.test(commit.value.trim())) pathsButton.click();
      else if (!lists.has("branches")) branchesButton.click();
    }, 300);
  }

  if (vault) {
    let previousRepository = repository.value.trim().toLowerCase();
    let previousCommit = commit.value.trim().toLowerCase();
    repository.addEventListener("input", () => {
      const name = repository.value.trim().toLowerCase();
      if (name === previousRepository) return;
      previousRepository = name;
      vaultRequests.branches++;
      lists.delete("branches");
      branch.replaceChildren();
      branch.parentElement.hidden = true;
      branchesButton.textContent = branchesButton.dataset.defaultLabel;
      resetPaths();
      vaultPath.value = "";
      commit.value = "";
      commit.dispatchEvent(new Event("input", {bubbles: true}));
    });
    commit.addEventListener("input", () => {
      const sha = commit.value.trim().toLowerCase();
      if (sha !== previousCommit) vaultPath.value = "";
      previousCommit = sha;
      scheduleVaultLookup();
    });
  } else if (component !== "application") {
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
    if (vault) vaultRequests.paths++;
    else revision++;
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
    if (!vault) pathsButton.click();
  });

  for (const button of buttons) {
    const action = button.dataset.pickerAction;
    const label = button.textContent;
    button.dataset.defaultLabel = label;
    button.addEventListener("click", async () => {
      const current = vault ? ++vaultRequests[action] : ++revision;
      const isCurrent = () => current === (vault ? vaultRequests[action] : revision);
      const previous = lists.get(action);
      const page = previous?.next ?? 1;
      const description = action === "paths" ? "files" : action;
      button.disabled = true;
      status.textContent = `Loading ${description} from GitHub…`;
      try {
        const data = await (await post("/onboarding/source-choices", {
          component, action, page,
          ...(component === "ansible" && terraformMode.value === "existing" && action === "paths"
            ? {existing_pair: true} : {}),
          github_connection: verifiedConnection,
          ...(action === "repositories" && !vault && sourceOwner.value.trim() ? {owner: sourceOwner.value.trim()} : {}),
          ...(action === "repositories" ? {} : {repository: repository.value.trim()}),
          ...(action === "paths" && (platform || vault) ? {commit: commit.value.trim().toLowerCase()} : {}),
        })).json();
        if (!isCurrent()) return;
        if (action === "paths") {
          if (vault) {
            fill("vault-files", data.paths);
            if (!data.partial && data.paths.length === 1 && !vaultPath.value.trim()) {
              vaultPath.value = data.paths[0];
              vaultPath.dispatchEvent(new Event("input", {bubbles: true}));
            }
            status.textContent = data.partial
              ? "Only part of the repository could be checked. Choose a result or enter the path manually."
              : data.paths.length ? `${data.paths.length} encrypted Vault file(s) found at this commit.`
                : "No encrypted Vault YAML files found at this commit. You can enter a path manually.";
          } else if (platform) {
            roots = data.roots;
            fill(`${component}-roots`, roots.map(item => item.directory));
            if (roots.length && !roots.some(item => item.directory === root.value.trim())) {
              status.textContent = "Choose a listed root or confirm the current path manually.";
            } else {
              status.textContent = roots.length ? "Root choices are available." : "No matching roots found. You can enter the path manually.";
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
          status.textContent = choices.length && vault && action === "branches"
            ? "Select a branch to fill the pinned commit SHA."
            : choices.length ? `${choices.length} ${description} loaded. Open the field’s dropdown or type a value.`
            : data.next_page ? `No matching ${description} on this page. Load more to continue.`
            : `No ${description} found. You can enter the source manually.`;
        }
      } catch (error) {
        if (isCurrent()) status.textContent = error.message;
      } finally {
        button.disabled = !verifiedConnection;
        if (vault && action !== "repositories" && !isCurrent()) scheduleVaultLookup();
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
    if (vault) return;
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
    if (vault) {
      clearTimeout(vaultLookupTimer);
      for (const action of Object.keys(vaultRequests)) vaultRequests[action]++;
    }
    status.textContent = "Verify a GitHub connection in Application to load choices.";
  });
  document.addEventListener("infrapilot:github-verified", () => {
    for (const button of buttons) button.disabled = false;
    status.textContent = "";
    loadRepositoriesIfNeeded();
    scheduleVaultLookup();
  });

  function loadRepositoriesIfNeeded() {
    if (!reposButton || reposButton.disabled || !verifiedConnection || lists.has("repositories")) return;
    if (component === "application" || (vault && form.elements.vault_source_mode.value === "github")
        || form.elements[`${component}_mode`]?.value === "existing") {
      reposButton.click();
    }
  }

  form.addEventListener("change", event => {
    if (event.target.name === `${component}_mode` || (vault && event.target.name === "vault_source_mode")
        || (!vault && event.target === sourceOwner)) {
      loadRepositoriesIfNeeded();
      scheduleVaultLookup();
    }
  });
  for (const button of buttons) button.disabled = !verifiedConnection;
  loadRepositoriesIfNeeded();
  scheduleVaultLookup();
}
