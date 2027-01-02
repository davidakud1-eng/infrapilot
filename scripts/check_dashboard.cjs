/* The kind acceptance tests drive this browser against the disposable API. */
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

async function submit(page, project, recording) {
  await page.getByText("Create preview", { exact: true }).click();
  await page.getByRole("button", { name: "Enter workflow manually", exact: true }).click();
  const workflow = project ? "github-actions-kind" : "jenkins-kind";
  const selection = project ?? "dp-mywebapp";
  await page.getByLabel("Workflow", { exact: true }).selectOption(workflow);
  await page.locator(`#project-id option[value="${selection}"]`).waitFor({ state: "attached" });
  await page.getByLabel("Project", { exact: true }).selectOption(selection);
  if (workflow === "jenkins-kind") {
    assert.equal(await page.locator('#project-id option[value="catalog-status"]').count(), 0);
  }
  await page.getByLabel("Full commit SHA").fill(process.env.INFRAPILOT_ACCEPTANCE_COMMIT);
  if (recording) await page.waitForTimeout(1800);
  await page.getByRole("button", { name: "Queue preview" }).click();
  await page.getByText("Preview queued.", { exact: true }).waitFor();
  const run = new URL(page.url()).searchParams.get("run");
  assert.match(run ?? "", /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/);
  await page.locator("#content").getByText(run, { exact: true }).waitFor();
  console.log(run);
}

async function verify(page, run, image, state, title, recording) {
  await page.locator("#content").getByText(run, { exact: true }).waitFor();
  const detail = page.getByRole("heading", { name: "Deployment and cleanup" }).locator("..");
  await page.locator(".run-timeline").getByText("Ready", { exact: true }).waitFor();
  await detail.getByText(image, { exact: true }).waitFor();
  await page.locator("#run-release-checks").getByText("Release eligible", { exact: true }).waitFor();
  if (state === "cleaned") {
    await detail.getByText("cleaned", { exact: true }).waitFor();
    await page.locator("#runs [aria-current=true]").getByText("Cleaned up", { exact: true }).waitFor();
    assert.equal(await page.getByRole("link", { name: "Open preview" }).count(), 0);
    const oldLink = new URL(`/runs/${run}/preview`, page.url());
    const response = await page.request.get(oldLink.href);
    assert.equal(response.status(), 410);
    if (recording) {
      await page.locator("#runs [aria-current=true]").scrollIntoViewIfNeeded();
      await page.waitForTimeout(1800);
      await page.goto(oldLink.href);
      await page.getByText("This preview has expired.", { exact: false }).waitFor();
    }
  } else if (recording) {
    const link = page.getByRole("link", { name: "Open preview" });
    await link.scrollIntoViewIfNeeded();
    await page.waitForTimeout(1800);
    // Record the application in the dashboard tab so the clip shows both.
    await link.evaluate(element => element.removeAttribute("target"));
    await link.click();
    await page.getByText(title ?? "DP DevSecOps Platform", { exact: true }).waitFor();
  } else {
    const popup = page.waitForEvent("popup");
    await page.getByRole("link", { name: "Open preview" }).click();
    const preview = await popup;
    await preview.getByText(title ?? "DP DevSecOps Platform", { exact: true }).waitFor();
    await preview.close();
  }
}

async function main() {
  const [action, run, image, title] = process.argv.slice(2);
  assert.ok(["submit", "submit-github-actions", "ready", "end", "cleaned"].includes(action));
  const url = new URL("/dashboard", process.env.INFRAPILOT_API_URL);
  if (run && action !== "submit-github-actions") url.searchParams.set("run", run);

  const clip = process.env.INFRAPILOT_DEMO_CLIP;
  const size = { width: 1280, height: 900 };
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage(clip ? {
      viewport: size, recordVideo: { dir: path.dirname(clip), size },
    } : {});
    page.setDefaultTimeout(15000);
    await page.goto(url.href);
    if (action === "submit" || action === "submit-github-actions") {
      await submit(page, action === "submit-github-actions" ? run ?? "dp-mywebapp" : undefined, Boolean(clip));
    } else if (action === "end") {
      await page.locator("#content").getByText(run, { exact: true }).waitFor();
      const end = page.getByRole("button", { name: "End preview" });
      if (clip) {
        await end.scrollIntoViewIfNeeded();
        await page.waitForTimeout(1500);
      }
      page.once("dialog", dialog => dialog.accept());
      const response = page.waitForResponse(r => r.url().endsWith(`/runs/${run}/end`) && r.request().method() === "POST");
      await end.click();
      assert.equal((await response).status(), 202);
    } else {
      await verify(page, run, image, action, title, Boolean(clip));
    }
    if (clip) {
      await page.waitForTimeout(2500);
      const video = page.video();
      await page.close();
      await video.saveAs(clip);
      await video.delete();
    }
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
