import path from "node:path";
import { expect, test } from "@playwright/test";
import {
  assertNoHorizontalOverflow,
  attachRuntimeMonitors,
  DATA_SAMPLE_XLSX,
  hasWorkbook,
  ensureArtifactsDir,
  SAMPLE_CSV,
  TEST_ARTIFACTS_DIR,
} from "./helpers";

test.describe("Suite C — Core Wizard UX, Stepper Locks, Scroll, Error Recovery & Visual Screenshots", () => {
  test("CSV live smoke test, Step 2 readiness & Other gating, stepper locks, scroll reset & error recovery", async ({
    page,
  }) => {
    const monitor = attachRuntimeMonitors(page, { allow4xx: true });
    await page.goto("/");

    const step1Btn = page.getByRole("button", { name: /Upload & Profile/i });
    const step2Btn = page.getByRole("button", { name: /Dataset Context/i });
    const step3Btn = page.getByRole("button", { name: /Blueprint Review/i });
    const step4Btn = page.getByRole("button", { name: /Quality Dashboard/i });

    await expect(step1Btn).toBeEnabled();
    await expect(step2Btn).toBeDisabled();
    await expect(step3Btn).toBeDisabled();
    await expect(step4Btn).toBeDisabled();

    // Error recovery: unsupported .bin file -> error banner -> valid CSV clears the error.
    await page.locator('input[type="file"]').setInputFiles({
      name: "invalid.bin",
      mimeType: "text/plain",
      buffer: Buffer.from("invalid content"),
    });
    await expect(page.getByText(/Unsupported file format/i)).toBeVisible();

    await page.locator('input[type="file"]').setInputFiles(SAMPLE_CSV);
    await expect(page.getByTestId("column-profile-chart")).toBeVisible();
    await expect(page.getByText(/Unsupported file format/i)).toHaveCount(0);
    // CSV must NOT display sheet selector
    await expect(page.getByTestId("sheet-selector")).toHaveCount(0);

    // Still locked on Step 2 until Continue is clicked
    await expect(step2Btn).toBeDisabled();

    // Scroll down to bottom of Step 1, then click Continue -> verify scroll resets to 0
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await page.getByRole("button", { name: /Continue to Context Questions/i }).click();
    await expect(page.getByTestId("context-card")).toBeVisible();
    const scrollAfterStep2 = await page.evaluate(() => window.scrollY);
    expect(scrollAfterStep2).toBe(0);

    // Step 2 readiness prompt and disabled action until compulsory filled
    const card = page.getByTestId("context-card");
    await page.getByRole("radio", { name: "Plan on this computer" }).check();
    const generateBtn = page.getByRole("button", { name: /Generate Local Blueprint/i });
    await expect(card).toContainText('Two required fields');
    await expect(generateBtn).toBeDisabled();

    // Select Other -> reveals optional custom domain input; ready once purpose is typed
    await page.getByLabel(/1\. Business Domain/i).selectOption("Other");
    await expect(page.getByLabel(/Specify Business Domain/i)).toBeVisible();
    await page.getByLabel(/Dataset Purpose/i).fill("E-commerce order quality verification");
    await expect(card).toContainText('Required fields complete');
    await expect(generateBtn).toBeEnabled();

    // Hold the real local request briefly so the in-flight UI can be asserted reliably.
    await page.route("**/blueprint*", async (route) => {
      await new Promise(resolve => setTimeout(resolve, 450));
      await route.continue();
    });
    const [bpResponse] = await Promise.all([
      page.waitForResponse((r) => r.url().includes("/blueprint") && r.request().method() === "POST"),
      (async () => {
        await generateBtn.click();
        await expect(step1Btn).toBeDisabled();
        await expect(step2Btn).toBeDisabled();
      })(),
    ]);
    expect(bpResponse.status()).toBe(200);
    await expect(page.getByText(/Scoring Blueprint Review/i)).toBeVisible({ timeout: 100_000 });
    expect(await page.evaluate(() => window.scrollY)).toBe(0);

    // Run deterministic scoring on sample_test_data.csv
    await page.getByRole("button", { name: /Run quality checks/i }).click();
    await expect(page.getByText(/Overall Quality Score/i)).toBeVisible();
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
    await expect(step4Btn).toBeEnabled();

    monitor.assertClean();
  });

  test("captures and verifies 1440x900 and 1280x720 screenshots across Steps 1-4 and ACDOCA", async ({
    page,
  }) => {
    test.skip(!hasWorkbook, "Private workbook required for visual checks.");
    ensureArtifactsDir();
    const monitor = attachRuntimeMonitors(page);

    for (const vp of [
      { name: "1440x900", width: 1440, height: 900 },
      { name: "1280x720", width: 1280, height: 720 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto("/");
      await page.locator('input[type="file"]').setInputFiles(DATA_SAMPLE_XLSX);

      const selector = page.getByTestId("sheet-selector");
      await expect(selector).toBeVisible();

      // ACDOCA wide chart screenshot
      await selector.getByRole("radio", { name: /^ACDOCA\b/ }).click();
      await expect(page.locator(".file-context").getByText("ACDOCA", { exact: true })).toBeVisible();
      await page.waitForTimeout(250);
      await assertNoHorizontalOverflow(page, `ACDOCA ${vp.name}`);
      await page.screenshot({
        path: path.join(TEST_ARTIFACTS_DIR, `step1-acdoca-${vp.name}.png`),
        fullPage: false,
      });

      // Power Connection Step 1
      await selector.getByRole("radio", { name: /^Power Connection\b/ }).click();
      await expect(page.locator(".file-context").getByText("Power Connection", { exact: true })).toBeVisible();
      await page.waitForTimeout(250);
      await assertNoHorizontalOverflow(page, `Power Connection Step 1 ${vp.name}`);
      await page.screenshot({
        path: path.join(TEST_ARTIFACTS_DIR, `step1-power-${vp.name}.png`),
        fullPage: false,
      });

      // Use the deterministic local baseline for consistent screenshots.
      await page.getByRole("button", { name: /Continue to Context Questions/i }).click();
      await page.getByLabel(/1\. Business Domain/i).selectOption("Other");
      await page.getByLabel(/Specify Business Domain/i).fill("Utility Operations");
      await page
        .getByLabel(/Dataset Purpose/i)
        .fill("Track power connection applications and cycle times");
      await page.waitForTimeout(250);
      await assertNoHorizontalOverflow(page, `Step 2 ${vp.name}`);
      await page.screenshot({
        path: path.join(TEST_ARTIFACTS_DIR, `step2-context-${vp.name}.png`),
        fullPage: false,
      });

      // Step 3
      await page.getByRole("radio", { name: "Plan on this computer" }).check();
      await page.getByRole("button", { name: /Generate Local Blueprint/i }).click();
      await expect(page.getByText(/Scoring Blueprint Review/i)).toBeVisible({ timeout: 100_000 });
      await page.waitForTimeout(250);
      await assertNoHorizontalOverflow(page, `Step 3 ${vp.name}`);
      await page.screenshot({
        path: path.join(TEST_ARTIFACTS_DIR, `step3-blueprint-${vp.name}.png`),
        fullPage: false,
      });

      // Step 4
      await page.getByRole("button", { name: /Run quality checks/i }).click();
      await expect(page.getByText(/Overall Quality Score/i)).toBeVisible();
      await page.waitForTimeout(250);
      await assertNoHorizontalOverflow(page, `Step 4 ${vp.name}`);
      if (vp.width === 1440) {
        await page.getByRole("region", { name: "Quality assessment" }).screenshot({
          path: path.join(TEST_ARTIFACTS_DIR, "power-score.png"),
        });
      }
      await page.screenshot({
        path: path.join(TEST_ARTIFACTS_DIR, `step4-power-dashboard-${vp.name}.png`),
        fullPage: true,
      });
    }

    monitor.assertClean();
  });
});

test("phone viewport, explicit local planning, score audit and stale-state locks", async ({ page }) => {
  const monitor = attachRuntimeMonitors(page);
  test.skip(!hasWorkbook, "Private workbook required for the phone worksheet check.");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.locator('input[type="file"]').setInputFiles(DATA_SAMPLE_XLSX);
  await page.getByRole("radio", { name: /^Power Connection\b/ }).click();
  await expect(page.locator(".file-context").getByText("Power Connection", { exact: true })).toBeVisible();
  await assertNoHorizontalOverflow(page, "Phone profile");
  await page.getByRole("button", { name: /Continue to Context Questions/i }).click();
  await page.getByRole("radio", { name: "Plan on this computer" }).check();
  await page.getByLabel(/Dataset Purpose/i).fill("Review local applications");
  await expect(page.getByRole("button", { name: /Generate Local Blueprint/i })).toBeDisabled();
  await page.getByLabel(/1\. Business Domain/i).selectOption("Other");
  await assertNoHorizontalOverflow(page, "Phone context");
  await page.locator("summary").filter({ hasText: "Optional questions" }).click();
  await page.getByLabel(/Primary Key/i).selectOption("Receipt No");
  await expect(page.getByLabel(/Date \/ Timestamp Column/i)).toHaveValue("");
  const query = page.waitForRequest((r) => r.url().includes("blueprint?use_cloud=false"));
  await page.getByRole("button", { name: /Generate Local Blueprint/i }).click();
  await query;
  await expect(page.getByText(/Local Scoring Blueprint Review/i)).toBeVisible();
  await expect(page.getByText(/Planning switched automatically/i)).toHaveCount(0);
  await assertNoHorizontalOverflow(page, "Phone blueprint");
  const run = page.getByRole("button", { name: /Run quality checks/i });
  await run.click();
  await expect(page.getByText("91.94", { exact: true })).toBeVisible();
  await page.getByText("Saved run settings").click();
  await expect(page.locator("details.settings")).toContainText("Receipt No");
  await assertNoHorizontalOverflow(page, "Phone audit");
  await page.getByLabel("Filter columns").fill("Application Verification Date");
  await page.getByLabel(/only columns with issues/i).check();
  await page.getByRole("button", { name: /View details/i }).click();
  await expect(page.getByText(/4 missing value/)).toBeVisible();
  await page.getByRole("button", { name: /Adjust Blueprint/i }).click();
  await page.getByRole("spinbutton", { name: /Completeness weight/i }).fill("33");
  await expect(page.getByRole("button", { name: /Quality Dashboard/i })).toBeDisabled();
  await expect(run).toBeDisabled();
  await page.getByRole("button", { name: /Normalize weights/i }).click();
  await expect(run).toBeEnabled();
  await page.getByRole("button", { name: /Back to Context/i }).click();
  await page.getByLabel(/Dataset Purpose/i).fill("New purpose");
  await expect(page.getByRole("button", { name: /Blueprint Review/i })).toBeDisabled();
  monitor.assertClean();
});
