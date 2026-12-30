(() => {
  const panel = document.querySelector("#attached-eks-settings");
  const context = document.querySelector("#attached_eks_context");
  const arn = document.querySelector("#attached_eks_arn");
  const namespace = document.querySelector("#attached_eks_namespace");
  const status = document.querySelector("#attached-eks-status");
  const load = document.querySelector("#load-attached-eks-contexts");
  const verify = document.querySelector("#verify-attached-eks");
  const setContexts = createSourceCombobox(document.querySelector("#attached-eks-context-options"), context);
  let contexts = new Map();
  let inferredArn;
  let revision = 0;

  function applyContextHint() {
    const suggestion = contexts.get(context.value.trim());
    if (suggestion && (!arn.value.trim() || arn.value === inferredArn)) arn.value = inferredArn = suggestion;
    if (!suggestion && inferredArn && arn.value === inferredArn) {
      arn.value = "";
      inferredArn = undefined;
    }
  }

  context.addEventListener("input", applyContextHint);
  panel.addEventListener("input", () => {
    revision++;
    status.textContent = "";
  });

  load.addEventListener("click", async () => {
    load.disabled = true;
    status.textContent = "Loading kubeconfig contexts…";
    const requested = ++revision;
    try {
      const result = await (await post("/onboarding/existing-eks-contexts", {})).json();
      contexts = new Map(result.contexts.map(entry => [entry.context, entry.cluster_arn]));
      setContexts([...contexts.keys()]);
      if (requested === revision) {
        applyContextHint();
        updateSetupSummary();
        status.textContent = contexts.size
          ? "Choose a context or enter it manually."
          : "No EKS contexts found on the InfraPilot host.";
      }
    } catch (error) {
      if (requested === revision) status.textContent = error.message;
    } finally {
      load.disabled = false;
    }
  });

  verify.addEventListener("click", async () => {
    for (const input of [context, arn, namespace]) {
      input.value = input.value.trim();
      if (!input.reportValidity()) return;
    }
    const requested = ++revision;
    verify.disabled = true;
    status.textContent = "Checking the cluster and namespace permissions…";
    try {
      await post("/onboarding/check-attached-eks", {context: context.value, cluster_arn: arn.value, namespace: namespace.value});
      if (requested === revision) status.textContent = "EKS cluster and preview namespace verified.";
    } catch (error) {
      if (requested === revision) status.textContent = error.message;
    } finally {
      verify.disabled = false;
    }
  });
})();
