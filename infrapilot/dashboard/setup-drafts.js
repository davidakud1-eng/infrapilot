const setupDrafts = (() => {
  "use strict";

  const root = "infrapilot-onboarding-draft-v2";
  const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

  function currentKey() {
    const url = new URL(window.location.href);
    let id = url.searchParams.get("draft");
    if (url.searchParams.get("new") === "1") {
      const bytes = new Uint8Array(16);
      globalThis.crypto.getRandomValues(bytes);
      const hex = [...bytes].map(value => value.toString(16).padStart(2, "0")).join("");
      id = [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
      url.searchParams.delete("new");
      url.searchParams.set("draft", id);
      history.replaceState(null, "", url);
    }
    return uuid.test(id ?? "") ? `${root}:${id}` : root;
  }

  function drafts() {
    const result = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      const id = key?.startsWith(`${root}:`) ? key.slice(root.length + 1) : "";
      if (key !== root && !uuid.test(id)) continue;
      let values;
      try {
        values = JSON.parse(localStorage.getItem(key));
      } catch {
        continue;
      }
      if (!values || typeof values !== "object") continue;
      const name = typeof values.name === "string" ? values.name.trim() : "";
      const repository = typeof values.repository === "string" ? values.repository.trim() : "";
      result.push({
        name: name || repository || "Untitled project",
        repository,
        url: id ? `/onboarding?draft=${id}` : "/onboarding",
        updated: typeof values.saved_at === "number" ? values.saved_at : 0,
      });
    }
    return result.sort((a, b) => b.updated - a.updated);
  }

  return {currentKey, drafts};
})();
