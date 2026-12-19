import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import {
  attachRuntimeMonitors,
  BUNDLED_INVENTORY_CSV,
  ensureArtifactsDir,
  PROJECT_ROOT,
  SAMPLE_CSV,
  TEST_ARTIFACTS_DIR,
} from "./helpers";

const DEMO_ORDERS_CSV = path.join(PROJECT_ROOT, "datasets", "demo_orders.csv");
const CLEAN_FIXTURE: readonly [string, string, number] = fs.existsSync(DEMO_ORDERS_CSV)
  ? [DEMO_ORDERS_CSV, "id", 100]
  : [BUNDLED_INVENTORY_CSV, "sku", 100];

test.use({ deviceScaleFactor: 3 });

test("standalone demo runs clean and defective orders, then retrieves the approved report", async ({page}) => {
  const monitor = attachRuntimeMonitors(page);
  await page.goto("/");
  ensureArtifactsDir();
  await page.getByRole("img", {name:"DataQ"}).screenshot({
    path: path.join(TEST_ARTIFACTS_DIR, "app-mark.png"), omitBackground: true,
  });
  for (const [file, key, expected] of [
    CLEAN_FIXTURE,
    [SAMPLE_CSV, "order_id", 96.89],
  ] as const) {
    await page.locator('input[type="file"]').setInputFiles(file);
    await page.getByRole("button", {name: /Continue to Context Questions/i}).click();
    await page.getByRole("radio", { name: "Plan on this computer" }).check();
    await page.getByLabel(/1\. Business Domain/i).selectOption("Other");
    await page.getByLabel(/Dataset Purpose/i).fill("Check order tracking");
    await page.locator("summary").filter({ hasText: "Optional questions" }).click();
    await page.getByLabel(/Primary Key/i).selectOption(key);
    await page.getByRole("button", {name: /Generate Local Blueprint/i}).click();
    await expect(page.getByText(/Local Scoring Blueprint Review/i)).toBeVisible();
    const scoring = page.waitForResponse((res) => res.url().endsWith("/score"));
    await page.getByRole("button", {name: /Run quality checks/i}).click();
    const report = await (await scoring).json();
    expect(report.overall_score).toBe(expected);
    await expect(page.getByText(expected.toFixed(2), {exact:true}).first()).toBeVisible();
    const saved = await page.request.get("/api/datasets/" + report.dataset_id + "/runs/" + report.run_id);
    expect(saved.ok()).toBeTruthy();
    expect(await saved.json()).toEqual(report);
    expect(report.approved_config.questionnaire.primary_key_column).toEqual(key);
    await page.getByRole("button", {name: /Analyze New Dataset/i}).click();
    await expect(page.getByRole("button", {name: /Quality Dashboard/i})).toBeDisabled();
  }
  monitor.assertClean();
});
