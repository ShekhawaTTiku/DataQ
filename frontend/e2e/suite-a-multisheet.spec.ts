import { expect, test } from "@playwright/test";
import {
  assertNoHorizontalOverflow,
  attachRuntimeMonitors,
  hasWorkbook, DATA_SAMPLE_XLSX,
} from "./helpers";

interface ExpectedSheetSpec {
  name: string;
  rows: number;
  cols: number;
  shifted: boolean;
}

const EXPECTED_SHEETS: ExpectedSheetSpec[] = [
  { name: "ZMM_PRPO_DATA", rows: 16, cols: 25, shifted: true },
  { name: "CEPC", rows: 14, cols: 50, shifted: true },
  { name: "ACDOCA", rows: 17, cols: 194, shifted: true },
  { name: "Water Connection", rows: 9, cols: 25, shifted: false },
  { name: "Observations", rows: 10, cols: 24, shifted: false },
  { name: "Power Connection", rows: 10, cols: 39, shifted: false },
  { name: "Complaint Req", rows: 9, cols: 67, shifted: true },
  { name: "Dept Master", rows: 9, cols: 28, shifted: true },
  { name: "Zone Master", rows: 7, cols: 12, shifted: true },
];

test.describe("Suite A — All 9 Sheets of Data Sample.xlsx", () => {
  test.skip(!hasWorkbook, "Private workbook is available only on the internship machine.");
  test("inspects, profiles, validates warnings/nulls/wide layout, and runs real scoring across all 9 sheets", async ({
    page,
  }) => {
    const monitor = attachRuntimeMonitors(page);

    // Use the real local planner and real score API on every worksheet.

    await page.goto("/");
    await expect(page.getByRole("img",{name:"DataQ"})).toBeVisible();

    const fileInput = page.locator('input[type="file"]');
    await fileInput.setInputFiles(DATA_SAMPLE_XLSX);

    const selector = page.getByTestId("sheet-selector");
    await expect(selector).toBeVisible();

    for (const sheet of EXPECTED_SHEETS) {
      await expect(
        selector.getByRole("radio", { name: new RegExp(`^${sheet.name}\\b`) })
      ).toBeVisible();
    }

    for (let idx = 0; idx < EXPECTED_SHEETS.length; idx++) {
      const sheet = EXPECTED_SHEETS[idx];
      if (idx > 0) {
        const sheetBtn = selector.getByRole("radio", { name: new RegExp(`^${sheet.name}\\b`) });
        await sheetBtn.click();
        await expect(page.locator(".file-context").getByText(sheet.name, { exact: true })).toBeVisible();
      }

      // The file line reflects the dimensions of the active worksheet.
      const context = page.locator(".file-context");
      await expect(context).toContainText(sheet.rows + " rows");
      await expect(context).toContainText(sheet.cols + " columns");

      // Verify chart renders without horizontal page overflow
      const chart = page.getByTestId("column-profile-chart");
      await expect(chart).toBeVisible();
      await assertNoHorizontalOverflow(page, `${sheet.name} Step 1`);

      // Verify shifted SAP/MIS warning presence vs absence
      if (sheet.shifted) {
        await expect(page.getByTestId("dataset-warnings")).toBeVisible();
        await expect(page.getByTestId("dataset-warnings")).toContainText(/header shift/i);
      } else {
        await expect(page.getByTestId("dataset-warnings")).toHaveCount(0);
      }

      // Verify \xa0 remark columns on Water Connection are 100.0% null
      if (sheet.name === "Water Connection") {
        const landRemarkMissing = chart.locator("tr").filter({ hasText: "Remark (Hold after land survey)" }).first();
        await expect(landRemarkMissing).toContainText("100.0%");
        await expect(chart).toContainText("Hold at Offer letter/Billing approval");
      }

      // Verify ACDOCA (194 cols) bounded vertical scroll inside chart without horizontal overflow
      if (sheet.name === "ACDOCA") {
        const scrollCheck = await chart.getByRole("region", { name: "Column profiles" }).evaluate((el) => ({
          scrollHeight: el.scrollHeight,
          clientHeight: el.clientHeight,
        }));
        expect(scrollCheck.scrollHeight).toBeGreaterThan(scrollCheck.clientHeight);
      }

      // Expand collapsed-by-default 10-row Data Preview and verify valid cells render
      const preview = page.locator("details.preview-disclosure");
      await expect(preview).not.toHaveAttribute("open");
      await preview.locator("summary").click();
      await expect(preview).toHaveAttribute("open");
      await expect(preview.getByRole("table")).toBeVisible();
      await assertNoHorizontalOverflow(page, `${sheet.name} Data Preview`);

      // Step 2 -> Step 3 -> Step 4 deterministic scoring against real FastAPI backend
      await page.getByRole("button", { name: /Continue to Context Questions/i }).click();
      await page.getByLabel(/1\. Business Domain/i).selectOption("Other");
      await page.getByRole("radio", { name: "Plan on this computer" }).check();
      await page.getByLabel(/Dataset Purpose/i).fill(`Automated validation for ${sheet.name}`);
      await page.getByRole("button", { name: /Generate Local Blueprint/i }).click();
      await expect(page.getByText(/Scoring Blueprint Review/i)).toBeVisible();

      await page.getByRole("button", { name: /Run quality checks/i }).click();
      await expect(page.getByText(/Overall Quality Score/i)).toBeVisible();
      await assertNoHorizontalOverflow(page, `${sheet.name} Dashboard`);
      await page.getByText("Saved run settings").click();
      await expect(page.locator("details.settings")).toContainText(sheet.name);
      await expect(page.locator("details.settings")).toContainText("Source file SHA-256");

      // Return to Step 1 for next sheet
      if (idx < EXPECTED_SHEETS.length - 1) {
        await page.getByRole("button", { name: /Upload & Profile/i }).click();
        await expect(selector).toBeVisible();
      }
    }

    monitor.assertClean();
  });
});
