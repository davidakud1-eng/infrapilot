/* Run with Node and Playwright Chromium. All wizard requests stay in this fixture. */
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const dashboard = path.join(__dirname, "../infrapilot/dashboard");
const sha = "a".repeat(40);
const fixtures = {
  "github-connections": { connections: [{ name: "fixture", label: "Fixture" }] },
  "github-connection": { name: "fixture", login: "fixture", host: "github.com" },
  "aws-profiles": { profiles: [] },
  "aws-options": {
    account: "000000000000", arn: "fixture", regions: ["us-east-2"],
    zones: ["us-east-2a", "us-east-2b"], key_pairs: ["fixture-key"],
  },
  "aws-state-buckets": { buckets: ["fixture-state-741"] },
  "inventory-vault": { path: null },
  "pipeline-compatibility": { bindings: {}, agent_labels: ["build-agent"] },
  "jenkins-job-choices": { status: "none", jobs: [] },
  "terraform-discovery": {
    status: "configured", evidence: [], notes: [], outputs: ["ips", "nodes", "aws_region", "cluster_name"],
    handoff: { detail: "Fixture outputs" }, host_handoff: { detail: "Fixture hosts" },
  },
};

async function intercept(route, errors) {
  const request = route.request();
  const name = path.basename(new URL(request.url()).pathname);
  if (request.method() === "GET" && (name === "onboarding" || /\.(css|js)$/.test(name))) {
    return route.fulfill({ path: path.join(dashboard, name === "onboarding" ? "onboarding.html" : name) });
  }
  if (name === "source-choices") {
    const { action } = request.postDataJSON();
    if (action === "paths") return route.fulfill({ json: {
      roots: [{ directory: "platform", playbooks: ["site.yml", "deploy.yml"], inventories: ["inventory/hosts.yml"] }],
    } });
    const choices = action === "branches" ? [{ name: "main", commit: sha }] : ["fixture/infra", "fixture/config"];
    return route.fulfill({ json: { choices } });
  }
  if (fixtures[name]) return route.fulfill({ json: fixtures[name] });
  errors.push("Unexpected request " + name);
  return route.abort();
}

async function source(page, component, repository) {
  const picker = page.locator(`[data-source-picker="${component}"]`);
  const load = action => picker.locator(`[data-picker-action="${action}"]`).click();
  await load("repositories");
  await page.fill("#" + component + "_repository", repository);
  await load("branches");
  await page.selectOption("#" + component + "-branch", "main");
  assert.equal(await page.inputValue("#" + component + "_commit"), sha);
  await load("paths");
  await page.locator("#" + component + "_directory").locator("..").locator("button").click();
  await page.getByRole("option", { name: "platform", exact: true }).click();
}

async function reject(page, id, bad, good, message) {
  const input = page.locator("#" + id);
  const error = page.locator("#" + id + "-error");
  await input.fill(bad);
  for (const button of ["#setup-next", '[data-setup-step="4"]']) {
    await page.click(button);
    assert(await input.isVisible(), id + " left Platform");
    assert(await error.isVisible(), id + " has no inline error");
    assert.match(await error.innerText(), message);
    assert.equal(await input.getAttribute("aria-invalid"), "true");
    assert((await input.getAttribute("aria-describedby")).split(" ").includes(id + "-error"));
    assert(await page.locator("#review-heading").isHidden());
  }
  await input.fill(good);
  assert(await error.isHidden());
  assert(await input.evaluate(field => field.validity.valid));
}

async function verify(browser, mode) {
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => intercept(route, errors));
  await page.goto("http://127.0.0.1/onboarding");
  await page.getByText(/Connected as fixture/).waitFor();
  const next = () => page.click("#setup-next");
  const choose = (name, value) => page.check(`[name="${name}"][value="${value}"]`);
  await page.fill("#name", "fixture-app");
  await page.fill("#repository", "fixture/app");
  await next();
  await choose("setup_path", "provision");
  await choose("build_provider", "jenkins");
  await choose("deployment_target", "eks");
  await next();

  const pair = ["discovery", "explicit", "mapped"].includes(mode);
  const expected = ["fixture/app"];
  if (mode === "generated") {
    assert(await page.locator('[name="ansible_mode"][value="existing"]').isDisabled());
    await page.fill("#state_bucket", "fixture-state-741");
    await page.selectOption("#key_pair", "fixture-key");
    for (const bad of ["not-a-cidr", "300.0.0.0/24", "0.0.0.0/0", "192.0.2.1/24", "192.0.2.1/33"]) {
      await reject(page, "admin_cidr", bad, "192.0.2.10/32", /IPv4|network/);
    }
    expected.push("fixture-state-741", "Terraform\nGenerate files");
  } else {
    await choose("terraform_mode", "existing");
    if (pair) await choose("ansible_mode", "existing");
    await source(page, "terraform", "fixture/infra");
    if (pair) await source(page, "ansible", "fixture/config");
    await choose("eks_source", "terraform");
    expected.push("fixture/infra", "platform");
    if (pair) {
      await page.fill("#pair_region", "aws_region");
      await page.fill("#pair_cluster", "cluster_name");
      await page.check("#pair_confirmed");
      const inventory = mode === "discovery" ? "" : "inventory/hosts.yml";
      await page.fill("#ansible_playbook", "deploy.yml");
      if (mode === "discovery") {
        await reject(page, "ansible_playbook", "../outside.yml", "deploy.yml", /relative/);
        await reject(page, "ansible_directory", "../other", "platform", /directory/);
        await reject(page, "pair_inventory", "../hosts.yml", "", /inventory/);
        await reject(page, "ansible_commit", "z".repeat(40), sha, /hexadecimal/);
      }
      await page.fill("#pair_inventory", inventory);
      expected.push("fixture/config", "deploy.yml", inventory || "Configured in ansible.cfg");
      if (mode === "mapped") {
        await page.selectOption("#pair_inventory_mode", "mapped");
        await page.fill("#pair_inventory_map", "web=ips.0\nops=ips.1");
        await reject(page, "pair_inventory", "hosts.ini", inventory, /YAML/);
        expected.push("web=ips.0", "ops=ips.1");
      } else expected.push("Resolved by the selected inventory");
    } else if (mode === "custom") {
      await page.selectOption("#handoff_mode", "mapped");
      for (const role of ["controller", "agent", "ops"]) {
        for (const address of ["public", "private"]) {
          const output = `nodes.${role}.${address}`;
          await page.fill(`#handoff_${role}_${address}`, output);
          expected.push(output);
        }
      }
    } else assert.equal(await page.inputValue("#handoff_mode"), "standard");
  }
  await next();
  if (pair) {
    await page.fill("#connection-job", "preview-build");
    await page.fill("#connection-image", "docker.io/fixture/app");
  } else {
    await page.fill("#dockerhub_repository", "fixture/app");
    await page.fill("#dockerhub_username", "fixture");
    expected.push("Ansible\nGenerate files");
  }
  await next();
  await page.locator("#review-heading").waitFor();
  const summary = await page.innerText("#review-summary");
  for (const item of expected) assert(summary.includes(item), mode + " missing " + item);
  assert.deepEqual(errors, []);
  await page.close();
  console.log("PASS", mode);
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const mode of ["discovery", "explicit", "mapped", "standard", "custom", "generated"]) {
      await verify(browser, mode);
    }
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
