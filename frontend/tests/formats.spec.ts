import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { attachRuntimeMonitors } from "../e2e/helpers";

function python(script: string, ...paths: string[]) {
  const windows = process.platform === "win32";
  return execFileSync(windows ? "py" : "python3.11", [
    ...(windows ? ["-3.11"] : []), "-c", script, ...paths,
  ], { encoding: "utf8" });
}

for (const suffix of ["xls", "txt", "json", "xml", "parquet"]) {
  test(`${suffix} reaches verified cleaned download`, async ({page}, info) => {
    const monitor = attachRuntimeMonitors(page);
    const source = info.outputPath(`orders.${suffix}`);
    python(`
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd().parent))
from backend.test_v2_formats import equivalents
Path(sys.argv[1]).write_bytes(equivalents()[sys.argv[2]])
`, source, suffix);
    const bytes = readFileSync(source);
    const button = (name: RegExp) => page.getByRole("button", {name});
    await page.goto("/");
    const [picker] = await Promise.all([page.waitForEvent("filechooser"), button(/Browse files/).click()]);
    await picker.setFiles(source);
    if (suffix === "xls") {
      await expect(page.getByRole("radio", {name: /^Empty/})).toBeDisabled();
      const shifted = page.getByRole("radio", {name: /^Shifted/});
      await shifted.click();
      await expect(page.getByText(/Possible 1-column header shift/)).toBeVisible();
      const orders = page.getByRole("radio", {name: /^Orders/});
      await orders.click();
      await expect(orders).toBeChecked();
    }
    await expect(page.getByRole("table", {name: "Column profile"})).toBeVisible();
    await page.getByText(/Show data preview/).click();
    await expect(page.getByRole("region", {name: "Preview rows"})).toContainText("001");
    await button(/Continue to context/).click();
    await page.locator("#ctx-domain").selectOption("Sales / CRM");
    await page.locator("#ctx-purpose").fill("Check orders");
    await page.locator(".optional summary").click();
    await page.locator("#ctx-pk").selectOption("id");
    await button(/Generate local/).click();
    const scoring = page.waitForResponse(r => r.url().endsWith("/score"));
    await button(/Run quality checks/).click();
    const report = await (await scoring).json();
    expect(report.approved_config.evidence.reader.format).toBe(suffix);
    const target = suffix === "xls" ? "xlsx" : "csv";
    const notice = `${suffix.toUpperCase()} downloads as ${target.toUpperCase()}`;
    await expect(page.getByText(notice, {exact: false})).toBeVisible();
    await button(/Select all fixes/).click();
    await button(/Clean and re-score/).click();
    await expect(page.locator(".numeral")).toHaveText("100.00");
    await button(/Review changes/).click();
    await expect(page.getByText(notice, {exact: false})).toBeVisible();
    const [download] = await Promise.all([page.waitForEvent("download"), button(/Download cleaned dataset/).click()]);
    expect(download.suggestedFilename()).toBe(`orders_cleaned.${target}`);
    const saved = info.outputPath(download.suggestedFilename());
    await download.saveAs(saved);
    const result = python(`
import csv, sys, openpyxl
from pathlib import Path
file = Path(sys.argv[1])
if file.suffix == '.xlsx':
    book = openpyxl.load_workbook(file, read_only=True)
    assert book.sheetnames == ['Orders']
    rows = [list(r) for r in book.active.values]
    book.close()
else:
    with file.open(encoding='utf-8-sig', newline='') as stream: rows = list(csv.reader(stream))
assert rows == [['id','amount'],['001','10'],['003','20']], rows
print('verified')
`, saved);
    expect(result.trim()).toBe("verified");
    expect(readFileSync(source).equals(bytes)).toBe(true);
    const original = await page.request.get(`/api/datasets/${report.dataset_id}/runs/${report.run_id}`);
    expect(await original.json()).toEqual(report);
    monitor.assertClean();
  });
}

test("malformed TXT, JSON and XML recover to a valid file", async ({page}) => {
  const monitor = attachRuntimeMonitors(page, {allow4xx: true});
  await page.goto("/");
  const picker = page.locator("input[type=file]");
  for (const [name, content] of [["bad.txt", "free text"], ["bad.json", '[{"a":{}}]'], ["bad.xml", "<a><b><c><d/></c></b></a>"]]) {
    const response = page.waitForResponse(r => r.url().endsWith("/datasets/upload"));
    await picker.setInputFiles({name, mimeType: "text/plain", buffer: Buffer.from(content)});
    expect((await response).status()).toBe(400);
    await expect(page.getByRole("alert")).toBeVisible();
  }
  await picker.setInputFiles({name: "valid.txt", mimeType: "text/plain", buffer: Buffer.from("id|value\n001|10\n002|20")});
  await expect(page.getByRole("table", {name: "Column profile"})).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
  monitor.assertClean();
});
