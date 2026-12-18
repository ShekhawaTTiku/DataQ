import path from "node:path";
import fs from "node:fs";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { expect, type Page } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const PROJECT_ROOT = path.resolve(__dirname, "../..");
export const DATA_SAMPLE_XLSX = path.join(PROJECT_ROOT, "datasets", "Data Sample.xlsx");
export const hasWorkbook = fs.existsSync(DATA_SAMPLE_XLSX);
if (hasWorkbook && process.env.DQ_LIVE === "1" &&
    createHash("sha256").update(fs.readFileSync(DATA_SAMPLE_XLSX)).digest("hex") !==
      "1a9749518415351ae5d80130359ea4a8c18ee6d52c48dd8d3bc0e936266eb0de") {
  throw new Error("The private workbook changed. Review its headers before running live tests.");
}
const ROOT_SAMPLE_CSV = path.join(PROJECT_ROOT, "sample_test_data.csv");
const BUNDLED_SALES_CSV = path.join(PROJECT_ROOT, "frontend", "src", "sales_orders.csv");
export const SAMPLE_CSV = fs.existsSync(ROOT_SAMPLE_CSV) ? ROOT_SAMPLE_CSV : BUNDLED_SALES_CSV;
export const BUNDLED_INVENTORY_CSV = path.join(PROJECT_ROOT, "frontend", "src", "inventory.csv");
export const TEST_ARTIFACTS_DIR = path.join(PROJECT_ROOT, "frontend", "test-results", "artifacts");

export interface RuntimeMonitor {
  assertClean: () => void;
}

export function attachRuntimeMonitors(
  page: Page,
  options: { allow4xx?: boolean } = {}
): RuntimeMonitor {
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  const badResponses: string[] = [];

  page.on("pageerror", (err) => {
    pageErrors.push(err.message || String(err));
  });

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      if (options.allow4xx && /^Failed to load resource: the server responded with a status of 4\d\d\b/.test(msg.text())) return;
      consoleErrors.push(msg.text());
    }
  });

  page.on("response", (res) => {
    const status = res.status();
    if (status >= 500) {
      badResponses.push(`${status} ${res.url()}`);
    } else if (status >= 400 && !options.allow4xx) {
      badResponses.push(`${status} ${res.url()}`);
    }
  });

  return {
    assertClean: () => {
      expect(pageErrors, `Uncaught page errors: ${pageErrors.join("; ")}`).toEqual([]);
      expect(consoleErrors, `Console errors: ${consoleErrors.join("; ")}`).toEqual([]);
      expect(badResponses, `Unexpected HTTP errors: ${badResponses.join("; ")}`).toEqual([]);
    },
  };
}

export async function assertNoHorizontalOverflow(page: Page, contextLabel: string): Promise<void> {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(
    dims.scrollWidth,
    `Horizontal overflow on ${contextLabel}: scrollWidth=${dims.scrollWidth}, innerWidth=${dims.innerWidth}`
  ).toBeLessThanOrEqual(dims.innerWidth + 2);
}

export function ensureArtifactsDir(): void {
  fs.mkdirSync(TEST_ARTIFACTS_DIR, { recursive: true });
}
