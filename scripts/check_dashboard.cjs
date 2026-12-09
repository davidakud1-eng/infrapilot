/* The kind acceptance tests drive this browser against the disposable API. */
const assert = require("node:assert/strict");
const { chromium } = require("playwright");

async function submit(page, profile = "jenkins-kind") {
  await page.getByText("Create preview", { exact: true }).click();
  await page.getByLabel("Repository (owner/name)").fill(profile === "github-actions-kind" ? "davidakud1-eng/dp-mywebapp" : process.env.INFRAPILOT_JENKINS_REPOSITORY);
  await page.getByLabel("Full commit SHA").fill(process.env.INFRAPILOT_ACCEPTANCE_COMMIT);
  await page.getByLabel("Workflow").selectOption(profile);
  await page.getByRole("button", { name: "Queue preview" }).click();
  await page.getByText("Preview queued.", { exact: true }).waitFor();
  const run = new URL(page.url()).searchParams.get("run");
  assert.match(run ?? "", /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/);
  await page.locator("#content").getByText(run, { exact: true }).waitFor();
  console.log(run);
}

async function verify(page, run, image, state) {
  await page.locator("#content").getByText(run, { exact: true }).waitFor();
  const detail = page.getByRole("heading", { name: "Deployment and cleanup" }).locator("..");
  await detail.getByText("ready", { exact: true }).waitFor();
  await detail.getByText(image, { exact: true }).waitFor();
  const evidence = page.getByRole("heading", { name: "Release evidence" }).locator("..");
  await evidence.getByText("Eligible", { exact: true }).waitFor();
  if (state === "cleaned") {
    await detail.getByText("cleaned", { exact: true }).waitFor();
    await page.locator("#runs [aria-current=true]").getByText("Cleaned up", { exact: true }).waitFor();
    assert.equal(await page.getByRole("link", { name: "Open preview" }).count(), 0);
    const oldLink = new URL(`/runs/${run}/preview`, page.url());
    const response = await page.request.get(oldLink.href);
    assert.equal(response.status(), 410);
  } else {
    const popup = page.waitForEvent("popup");
    await page.getByRole("link", { name: "Open preview" }).click();
    const preview = await popup;
    await preview.getByText("DP DevSecOps Platform", { exact: true }).waitFor();
    await preview.close();
  }
}

async function main() {
  const [action, run, image] = process.argv.slice(2);
  assert.ok(["submit", "submit-github-actions", "ready", "end", "cleaned"].includes(action));
  const url = new URL("/dashboard", process.env.INFRAPILOT_API_URL);
  if (run) url.searchParams.set("run", run);

  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    await page.goto(url.href);
    if (action === "submit" || action === "submit-github-actions") {
      await submit(page, action === "submit-github-actions" ? "github-actions-kind" : undefined);
    } else if (action === "end") {
      await page.locator("#content").getByText(run, { exact: true }).waitFor();
      page.once("dialog", dialog => dialog.accept());
      const response = page.waitForResponse(r => r.url().endsWith(`/runs/${run}/end`) && r.request().method() === "POST");
      await page.getByRole("button", { name: "End preview" }).click();
      assert.equal((await response).status(), 202);
    } else {
      await verify(page, run, image, action);
    }
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
