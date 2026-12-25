import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";
import { attachRuntimeMonitors } from "../e2e/helpers";
import { evaluateInventoryReview } from "../src/offline";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const INVENTORY_CSV = path.resolve(__dirname, "../src/inventory.csv");
const PROJECT_ROOT = path.resolve(__dirname, "../..");
const PINNED_MODEL = "qwen3.5:4b-q4_K_M";
const PINNED_DIGEST = "d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04";
const IS_LIVE_DEMO = process.env.DQ_OLLAMA_DEMO === "1";

const PDF_VERIFIER_PY = [
  "import io, sys",
  "from pypdf import PdfReader",
  "raw = open(sys.argv[1], 'rb').read()",
  "assert raw[:5] == b'%PDF-', 'not pdf magic'",
  "txt = '\\n'.join(p.extract_text() or '' for p in PdfReader(io.BytesIO(raw)).pages)",
  "assert sys.argv[2] in txt, 'run_id missing in PDF'",
  "assert sys.argv[3] in txt, 'model missing in PDF'",
  "assert 'offline' in txt.lower(), 'offline mode missing in PDF'",
].join("\n");

const XLSX_VERIFIER_PY = [
  "import io, sys",
  "from openpyxl import load_workbook",
  "raw = open(sys.argv[1], 'rb').read()",
  "assert raw[:4] == b'PK\\x03\\x04', 'not xlsx zip magic'",
  "wb = load_workbook(io.BytesIO(raw), data_only=False)",
  "try:",
  "    assert all(c.data_type != 'f' for sh in wb for row in sh for c in row), 'formula cell found'",
  "    vals = {str(c.value) for row in wb['Summary'] for c in row if c.value is not None}",
  "finally:",
  "    wb.close()",
  "for needle in sys.argv[2:]:",
  "    assert needle in vals, f'missing {needle} in XLSX Summary'",
].join("\n");

function verifyHtmlReport(buf: Buffer, runId: string, model: string, digest: string, fingerprint: string) {
  const html = buf.toString("utf-8");
  expect(html.toLowerCase()).toContain("<!doctype html");
  expect(html).toContain("default-src 'none'");
  expect(html).toContain(runId);
  expect(html).toContain(model);
  expect(html).toContain(digest);
  expect(html).toContain(fingerprint);
  expect(html.toLowerCase()).not.toContain("<script");
}

function verifyPdfReport(filePath: string, runId: string, model: string) {
  execFileSync("py", ["-3.11", "-B", "-c", PDF_VERIFIER_PY, filePath, runId, model], { stdio: "pipe" });
}

function verifyXlsxReport(filePath: string, runId: string, model: string, digest: string, fingerprint: string) {
  execFileSync("py", ["-3.11", "-B", "-c", XLSX_VERIFIER_PY, filePath, runId, model, digest, fingerprint], {
    stdio: "pipe",
  });
}

async function checkNoOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth
  );
  expect(overflow, "Page must not overflow horizontally").toBe(false);
}

test.describe("Offline AI workflow (hermetic)", () => {
  test.skip(IS_LIVE_DEMO, "Skipped during dedicated live DQ_OLLAMA_DEMO=1 run.");

  test("keeps Offline AI hidden when capability flag is off and defaults to local", async ({ page }) => {
    const monitor = attachRuntimeMonitors(page);
    await page.goto("/");
    const health = await page.evaluate(async () => (await fetch("/api/health")).json());
    expect(health.offline_ai_enabled).toBe(false);
    await page.locator("input[type=file]").setInputFiles(INVENTORY_CSV);
    await page.getByRole("button", { name: /Continue to context/i }).click();
    await expect(page.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    await expect(page.getByRole("radio", { name: /local Qwen3\.5/i })).toHaveCount(0);
    monitor.assertClean();
  });

  test("exercises opt-in controls, failure recovery, review invalidation, inert text, and 320px/zoom/forced-colors", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    const unexpectedConsoleErrors: string[] = [];
    const expected503ConsoleErrors: string[] = [];
    const unexpectedBadResponses: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message || String(err)));
    page.on("console", (msg) => {
      if (msg.type() !== "error") return;
      if (msg.text() === "Failed to load resource: the server responded with a status of 503 (Service Unavailable)") {
        expected503ConsoleErrors.push(msg.text());
        return;
      }
      unexpectedConsoleErrors.push(msg.text());
    });
    page.on("response", (res) => {
      if (res.status() === 503 && res.url().includes("/blueprint?") && res.url().includes("mode=offline")) return;
      if (res.status() === 503 && res.url().includes("/preview")) return;
      if (res.status() >= 400) unexpectedBadResponses.push(`${res.status()} ${res.url()}`);
    });
    const fp1 = "1".repeat(64);
    const fp2 = "2".repeat(64);
    let scoreHeader: string | undefined;
    let mockDatasetId = "ds-hermetic";
    let mockProfileId = "prof-hermetic";

    await page.route("**/api/health", async (route) => {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "ok",
          gemini_configured: false,
          gemini_model: "gemini-4-hydrogen",
          groq_configured: false,
          groq_model: "openai/gpt-oss-120b",
          offline_ai_enabled: true,
        }),
      });
    });

    const initRawWeights = { completeness: 40, uniqueness: 30, validity: 25, consistency: 10, accuracy: 5, timeliness: 0 };
    const initNormWeights = { completeness: 42.11, uniqueness: 31.58, validity: 26.31, consistency: 0, accuracy: 0, timeliness: 0 };
    const mockWeights = initNormWeights;
    const mockRules = {
      validity_checks: [
        { id: "val_1", enabled: true, column: "price", expected_format: "positive", description: "<script>alert(1)</script>" },
      ],
      consistency_rules: [],
      accuracy_rules: [],
    };
    const makeMockReview = (fp: string, weights = mockWeights, isRefreshed = false) => {
      const curRemoved = isRefreshed ? weights.consistency + weights.accuracy + weights.timeliness : 0;
      const curUsable = 100 - curRemoved;
      return {
        review_version: "offline-review-v1",
        review_fingerprint: fp,
        blueprint_id: "bp-hermetic",
        profile_id: mockProfileId,
        provenance: {
          endpoint: "http://127.0.0.1:11434",
          model_name: PINNED_MODEL,
          model_digest: PINNED_DIGEST,
          prompt_version: "offline-1c-v1",
          correction_prompt_version: null,
          catalogue_version: "rule-catalogue-v1",
          evidence_version: "offline-evidence-v1",
          settings: { num_ctx: 4096, num_predict: 1400, temperature: 0, seed: 42, keep_alive: "5m", stream: false, think: false },
        },
        attempts: {
          first_attempt: {
            attempt_number: 1,
            status: "accepted",
            elapsed_s: 0.4,
            error_code: null,
            error_reason: null,
            prompt_eval_count: 500,
            eval_count: 150,
            done: true,
            done_reason: "stop",
            raw_weight_sum: 110,
            usable_after_verification: true,
            executable_covered_count: 1,
            executable_total_count: 1,
            repair_codes: [],
          },
          second_attempt: null,
          final_status: "accepted",
          retry_count: 0,
          used_attempt: 1,
          total_elapsed_s: 0.4,
          correction_codes_sent: [],
        },
        initial_draft: { suggested_rules: mockRules, weights: initNormWeights, raw_weights: initRawWeights },
        initial_corrections: [],
        initial_weight_report: {
          raw_weights: initRawWeights,
          raw_total: 110,
          raw_total_valid: false,
          zero_total: false,
          unavailable_dimensions: ["consistency", "accuracy", "timeliness"],
          na_raw_weight: 15,
          na_weight_share_pct: 13.6363636,
          normalized_weights: initNormWeights,
          usable_weight_sum: 95,
          is_usable: true,
          missing_freshness_priority: false,
          timeliness_all_blank: false,
          adjusted_dimensions: ["completeness", "uniqueness", "validity"],
        },
        current_weights: weights,
        current_rules: mockRules,
        current_corrections: [],
        weight_report: {
          raw_weights: weights,
          raw_total: 100,
          raw_total_valid: true,
          zero_total: false,
          unavailable_dimensions: ["consistency", "accuracy", "timeliness"],
          na_raw_weight: curRemoved,
          na_weight_share_pct: curRemoved,
          normalized_weights: isRefreshed
            ? { completeness: 35.71, uniqueness: 21.43, validity: 42.86, consistency: 0, accuracy: 0, timeliness: 0 }
            : initNormWeights,
          usable_weight_sum: curUsable,
          is_usable: curUsable > 0,
          missing_freshness_priority: false,
          timeliness_all_blank: false,
          adjusted_dimensions: isRefreshed ? ["completeness", "uniqueness", "validity"] : [],
        },
        resolved_validity_checks: mockRules.validity_checks,
        implicit_validity_active: false,
        displaced_implicit_checks: [{ column: "price", expected_format: "numeric" }],
        coverage: [{ req_id: "req_1", kind: "validity", status: "covered_explicit", matched_rule_id: "val_1", note: "price positive" }],
        previews: [{ rule_id: "val_1", rule_group: "validity_checks", status: "evaluated", checked: 12, failed: 0, failure_percent: 0, extreme_impact: false, all_failed: false, comparison_mode: null, unintended_text_ordering: false, is_implicit_auto: false, unavailable_reason: null }],
        excluded_rules: [],
        omitted_rules: [],
        unresolved_issues: [],
        repair_codes: [],
        executable_covered_count: 1,
        executable_total_count: 1,
      };
    };

    let blueprintAttempt = 0;
    await page.route("**/api/datasets/*/blueprint*", async (route) => {
      blueprintAttempt += 1;
      const reqUrl = new URL(route.request().url());
      expect(reqUrl.searchParams.get("mode")).toBe("offline");
      expect(reqUrl.searchParams.get("use_cloud")).toBe("false");
      const dsMatch = reqUrl.pathname.match(/\/api\/datasets\/([^/]+)\/blueprint/);
      if (dsMatch) mockDatasetId = decodeURIComponent(dsMatch[1]);
      mockProfileId = reqUrl.searchParams.get("expected_profile_id") ?? mockProfileId;
      if (blueprintAttempt === 1) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ code: "unavailable", detail: "Local Ollama service is unavailable." }),
        });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          blueprint_id: "bp-hermetic",
          dataset_id: mockDatasetId,
          provider_used: "ollama",
          model_used: PINNED_MODEL,
          fallback_triggered: false,
          fallback_reason: null,
          weights: mockWeights,
          overall_strategy: "Hermetic inventory review.",
          dimension_rationales: { completeness: "c", uniqueness: "u", validity: "v", consistency: "co", accuracy: "a", timeliness: "t" },
          suggested_rules: mockRules,
          profile_id: mockProfileId,
          origins: [{ id: "val_1", origin: "planner", editable: false, source_rule_id: null, original_origin: null }],
          offline_review: makeMockReview(fp1),
        }),
      });
    });

    let previewAttempt = 0;
    await page.route("**/api/datasets/*/blueprints/*/preview", async (route) => {
      previewAttempt += 1;
      if (previewAttempt === 1) {
        await route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ code: "unavailable", detail: "Preview temporarily unavailable." }),
        });
        return;
      }
      const body = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(makeMockReview(fp2, body.weights, true)),
      });
    });

    await page.route("**/api/datasets/*/score", async (route) => {
      scoreHeader = route.request().headers()["x-dataq-offline-review"];
      const reqBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          run_id: "run-hermetic",
          dataset_id: mockDatasetId,
          blueprint_id: reqBody.blueprint_id,
          overall_score: 100,
          health_status: "Excellent",
          dimensions: [
            { dimension: "completeness", status: "evaluated", score: 100, configured_weight: 25, effective_weight: 35.71, summary: "All populated.", checked_count: 72, failed_count: 0, issues: [] },
            { dimension: "uniqueness", status: "evaluated", score: 100, configured_weight: 15, effective_weight: 21.43, summary: "Unique.", checked_count: 12, failed_count: 0, issues: [] },
            { dimension: "validity", status: "evaluated", score: 100, configured_weight: 30, effective_weight: 42.86, summary: "Valid.", checked_count: 12, failed_count: 0, issues: [] },
            { dimension: "timeliness", status: "not_applicable", score: null, configured_weight: 0, effective_weight: 0, summary: "N/A", checked_count: 0, failed_count: 0, issues: [] },
            { dimension: "consistency", status: "not_applicable", score: null, configured_weight: 0, effective_weight: 0, summary: "N/A", checked_count: 0, failed_count: 0, issues: [] },
            { dimension: "accuracy", status: "not_applicable", score: null, configured_weight: 30, effective_weight: 0, summary: "N/A", checked_count: 0, failed_count: 0, issues: [] },
          ],
          column_diagnostics: [],
          provider_used: "ollama",
          model_used: PINNED_MODEL,
          created_at: "2026-12-25T00:00:00+00:00",
          approved_config: {
            blueprint_id: reqBody.blueprint_id,
            weights: reqBody.weights,
            rules: reqBody.rules,
            questionnaire: reqBody.questionnaire,
            selected_sheet: null,
            filename: "inventory.csv",
            file_sha256: "f".repeat(64),
            reference_utc: "2026-12-25T00:00:00+00:00",
            scoring_version: "1.0.1",
            warnings: [],
            evidence: {
              profile_id: mockProfileId,
              schema_hash: "e".repeat(64),
              reader: { format: "csv", reader_version: "1", encoding: "utf-8", delimiter: ",", selected_sheet: null, cleaned_format: "csv" },
              template: null,
              parent_blueprint_id: null,
              origins: [],
              resolved_validity_checks: [],
              approval_hash: "d".repeat(64),
              offline_provenance: {
                review_version: "offline-review-v1",
                review_fingerprint: fp2,
                mode: "offline",
                endpoint: "http://127.0.0.1:11434",
                model_name: PINNED_MODEL,
                model_digest: PINNED_DIGEST,
                prompt_version: "offline-1c-v1",
                correction_prompt_version: null,
                catalogue_version: "rule-catalogue-v1",
                evidence_version: "offline-evidence-v1",
                settings: { num_ctx: 4096, num_predict: 1400, temperature: 0, seed: 42, keep_alive: "5m", stream: false, think: false },
                final_status: "accepted",
                retry_count: 0,
                used_attempt: 1,
                total_elapsed_s: 0.4,
                first_attempt_status: "accepted",
                first_attempt_error_code: null,
                first_attempt_error_reason: null,
                second_attempt_status: null,
                correction_codes_sent: [],
                correction_count: 0,
                excluded_count: 0,
                omitted_count: 0,
                unresolved_issue_count: 0,
                executable_covered_count: 1,
                executable_total_count: 1,
                raw_weights: mockWeights,
                initial_normalized_weights: mockWeights,
                implicit_validity_active: false,
                displaced_implicit_checks: [],
              },
            },
          },
        }),
      });
    });

    await page.goto("/");
    await page.locator("input[type=file]").setInputFiles(INVENTORY_CSV);
    await page.getByRole("button", { name: /Continue to context/i }).click();
    await expect(page.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    await page.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }).check();
    await expect(page.getByText(/readiness is verified only when you request a draft/i)).toBeVisible();
    await page.locator("#ctx-domain").selectOption("Supply Chain / Inventory");
    await page.locator("#ctx-purpose").fill("Audit inventory records.");
    await page.getByRole("button", { name: /Generate offline AI blueprint/i }).click();

    await expect(page.getByRole("alert")).toContainText("Local Ollama service is unavailable.");
    await page.getByRole("button", { name: "Retry offline AI" }).click();
    await expect(page.getByRole("heading", { name: "Offline AI scoring blueprint review" })).toBeVisible();
    await expect(page.getByText(PINNED_DIGEST)).toBeVisible();
    // Distinct initial (110 pt raw, 15 pt / 13.64% removed) vs current (0 pt / 0.00% removed) bound to exact labeled elements
    const initRawDd = page.locator(".offline-kv > div").filter({ has: page.locator("dt", { hasText: "Initial raw proposed weights (sum 110.00 pt)" }) }).locator("dd").first();
    await expect(initRawDd).toContainText("completeness 40.00 pt");
    await expect(initRawDd).not.toContainText("%");
    const initUnavailDd = page.locator(".offline-kv > div").filter({ has: page.locator("dt", { hasText: "Initial unavailable share (original draft)" }) }).locator("dd").first();
    await expect(initUnavailDd).toContainText("consistency 10.00 pt, accuracy 5.00 pt");
    await expect(initUnavailDd).toContainText("15.00 pt removed (13.64% of raw total)");
    await expect(initUnavailDd).toContainText("usable 95.00 pt");
    const curUnavailDd = page.locator(".offline-kv > div").filter({ has: page.locator("dt", { hasText: "Current unavailable share (fresh preview)" }) }).locator("dd").first();
    await expect(curUnavailDd).toContainText("0.00 pt removed (0.00% of raw total)");
    await expect(curUnavailDd).toContainText("usable 100.00 pt");
    await expect(page.getByText("0 · N/A (add in Rule Studio)")).toHaveCount(2);
    expect(await page.locator(".weight-fill").nth(5).evaluate((el) => el.classList.contains("hatch"))).toBe(true);
    await expect(page.getByRole("button", { name: "Run quality checks" })).toBeDisabled();

    // Check untrusted script text stays inert.
    await page.locator(".rules summary").click();
    await expect(page.getByText("<script>alert(1)</script>", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.querySelectorAll("script:not([src])").length)).toBe(0);

    // Edit weights (put 20 on consistency, 10 on accuracy -> 30 pt current unavailable) -> invalidates review while keeping initial evidence
    await page.locator("#weight-completeness").fill("25");
    await page.locator("#weight-uniqueness").fill("15");
    await page.locator("#weight-validity").fill("30");
    await page.locator("#weight-consistency").fill("20");
    await page.locator("#weight-accuracy").fill("10");
    await expect(page.getByText(/Review invalidated/i)).toBeVisible();
    await expect(initUnavailDd).toContainText("15.00 pt removed (13.64% of raw total)");
    await expect(curUnavailDd).toContainText("Hidden until Preview current changes succeeds.");
    await expect(page.locator("#offline-review-confirm")).toBeDisabled();

    // First preview attempt fails with 503 -> initial evidence stays visible, current stays hidden, confirm stays disabled
    await page.getByRole("button", { name: "Preview current changes" }).click();
    await expect(page.getByRole("alert")).toContainText("Preview temporarily unavailable.");
    await expect(initUnavailDd).toContainText("15.00 pt removed (13.64% of raw total)");
    await expect(curUnavailDd).toContainText("Hidden until Preview current changes succeeds.");
    await expect(page.locator("#offline-review-confirm")).toBeDisabled();

    // Retry preview -> succeeds with distinct current 30.00 pt removed (30.00% of raw total), initial still 15.00 pt / 13.64%
    await page.getByRole("button", { name: "Preview current changes" }).click();
    await expect(page.getByText(fp2)).toBeVisible();
    await expect(initUnavailDd).toContainText("15.00 pt removed (13.64% of raw total)");
    await expect(curUnavailDd).toContainText("consistency 20.00 pt, accuracy 10.00 pt");
    await expect(curUnavailDd).toContainText("30.00 pt removed (30.00% of raw total)");
    await expect(curUnavailDd).toContainText("usable 70.00 pt");

    // Narrow 320px, 200% zoom, forced-colors, and keyboard focus check on review screen.
    await page.setViewportSize({ width: 320, height: 568 });
    await checkNoOverflow(page);
    await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
    await page.emulateMedia({ forcedColors: "active", reducedMotion: "reduce" });
    await page.getByRole("button", { name: "Preview current changes" }).focus();
    await expect(page.getByRole("button", { name: "Preview current changes" })).toHaveCSS("outline-width", "3px");
    await page.emulateMedia({ forcedColors: "none", reducedMotion: "no-preference" });
    await page.setViewportSize({ width: 1440, height: 900 });

    await page.locator("#offline-review-confirm").check();
    await page.getByRole("button", { name: "Run quality checks" }).click();
    await expect(page.getByRole("heading", { name: "Quality dashboard" })).toBeVisible();
    expect(scoreHeader).toBe(fp2);
    await page.locator(".settings > summary").click();
    await expect(page.getByText(`Offline AI · ${PINNED_MODEL}`)).toBeVisible();
    await expect(page.getByText(PINNED_DIGEST)).toBeVisible();
    expect(pageErrors).toEqual([]);
    expect(expected503ConsoleErrors).toHaveLength(2);
    expect(unexpectedConsoleErrors).toEqual([]);
    expect(unexpectedBadResponses).toEqual([]);
  });

  test("verifies extensionless HTML/PDF/XLSX report parsers and negative controls offline", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "dataq-report-verify-"));
    const runId = "run-verify-1234";
    const fp = "a".repeat(64);
    const xlsxPath = path.join(tmpDir, "download-xlsx");
    const formulaPath = path.join(tmpDir, "download-formula");
    const corruptPath = path.join(tmpDir, "download-corrupt");
    const pdfPath = path.join(tmpDir, "download-pdf");
    const htmlPath = path.join(tmpDir, "download-html");
    try {
      const genScript = [
        "import io, sys",
        "from pathlib import Path",
        "from openpyxl import Workbook",
        "from backend.reports import ReportData, html, pdf, xlsx",
        "from backend.schemas import ApprovedConfiguration, ApprovalEvidence, ContextQuestionnaire, DimensionResult, DimensionWeights, OfflineApprovalProvenance, QualityReportResponse, ReaderSpec, SuggestedRules",
        "out_dir = Path(sys.argv[1])",
        "run_id, model, digest, fp = sys.argv[2:6]",
        "w = DimensionWeights(completeness=50, uniqueness=50, validity=0, consistency=0, accuracy=0, timeliness=0)",
        "q = ContextQuestionnaire(business_domain='Supply Chain / Inventory', business_purpose='Audit.', primary_key_column='sku', date_column=None, freshness='historical', critical_rules_notes=None)",
        "op = OfflineApprovalProvenance(review_version='offline-review-v1', review_fingerprint=fp, mode='offline', endpoint='http://127.0.0.1:11434', model_name=model, model_digest=digest, prompt_version='offline-1c-v1', correction_prompt_version=None, catalogue_version='rule-catalogue-v1', evidence_version='offline-evidence-v1', settings={'num_ctx':4096,'num_predict':1400,'temperature':0,'seed':42,'keep_alive':'5m','stream':False,'think':False}, final_status='accepted', retry_count=0, used_attempt=1, total_elapsed_s=1.0, first_attempt_status='accepted', first_attempt_error_code=None, first_attempt_error_reason=None, second_attempt_status=None, correction_codes_sent=[], correction_count=0, excluded_count=0, omitted_count=0, unresolved_issue_count=0, executable_covered_count=3, executable_total_count=3, raw_weights=w, initial_normalized_weights=w, implicit_validity_active=False, displaced_implicit_checks=[])",
        "cfg = ApprovedConfiguration(blueprint_id='bp-v', weights=w, rules=SuggestedRules(), questionnaire=q, selected_sheet=None, filename='inventory.csv', file_sha256='f'*64, reference_utc='2026-12-25T00:00:00+00:00', scoring_version='1.0.1', warnings=[], evidence=ApprovalEvidence(profile_id='p-v', schema_hash='e'*64, reader=ReaderSpec(format='csv', reader_version='1', encoding='utf-8', delimiter=',', selected_sheet=None, cleaned_format='csv'), template=None, parent_blueprint_id=None, origins=[], resolved_validity_checks=[], approval_hash='d'*64, offline_provenance=op))",
        "rep = QualityReportResponse(run_id=run_id, dataset_id='ds-v', blueprint_id='bp-v', overall_score=100, health_status='Excellent', dimensions=[DimensionResult(dimension='completeness', status='evaluated', score=100, configured_weight=50, effective_weight=50, summary='ok', checked_count=12, failed_count=0, issues=[])], column_diagnostics=[], provider_used='ollama', model_used=model, created_at='2026-12-25T00:00:00+00:00', approved_config=cfg)",
        "data = ReportData.project(rep, None)",
        "xb = io.BytesIO(); xlsx(data, xb); (out_dir / 'download-xlsx').write_bytes(xb.getvalue())",
        "pb = io.BytesIO(); pdf(data, pb); (out_dir / 'download-pdf').write_bytes(pb.getvalue())",
        "hb = io.BytesIO(); html(data, hb); (out_dir / 'download-html').write_bytes(hb.getvalue())",
        "wb = Workbook(); ws = wb.active; ws.title = 'Summary'",
        "ws.append(['Run ID', run_id]); ws.append(['Model', model]); ws.append(['Model digest', digest]); ws.append(['Review fingerprint', fp]); ws.append(['Formula', '=1+1'])",
        "fb = io.BytesIO(); wb.save(fb); (out_dir / 'download-formula').write_bytes(fb.getvalue())",
        "(out_dir / 'download-corrupt').write_bytes(b'not-a-valid-file')",
      ].join("\n");
      execFileSync("py", ["-3.11", "-B", "-c", genScript, tmpDir, runId, PINNED_MODEL, PINNED_DIGEST, fp], {
        cwd: PROJECT_ROOT,
        stdio: "pipe",
      });

      // Valid extensionless exports pass.
      verifyHtmlReport(fs.readFileSync(htmlPath), runId, PINNED_MODEL, PINNED_DIGEST, fp);
      verifyPdfReport(pdfPath, runId, PINNED_MODEL);
      verifyXlsxReport(xlsxPath, runId, PINNED_MODEL, PINNED_DIGEST, fp);

      // Negative controls must reject corrupt, wrong-run, wrong-digest, and formula-bearing files.
      expect(() => verifyXlsxReport(corruptPath, runId, PINNED_MODEL, PINNED_DIGEST, fp)).toThrow();
      expect(() => verifyXlsxReport(xlsxPath, "wrong-run", PINNED_MODEL, PINNED_DIGEST, fp)).toThrow();
      expect(() => verifyXlsxReport(xlsxPath, runId, PINNED_MODEL, "0".repeat(64), fp)).toThrow();
      expect(() => verifyXlsxReport(formulaPath, runId, PINNED_MODEL, PINNED_DIGEST, fp)).toThrow();
      expect(() => verifyPdfReport(corruptPath, runId, PINNED_MODEL)).toThrow();
      expect(() => verifyPdfReport(pdfPath, "wrong-run", PINNED_MODEL)).toThrow();
      expect(() => verifyHtmlReport(Buffer.from("<script>x</script>"), runId, PINNED_MODEL, PINNED_DIGEST, fp)).toThrow();
      expect(() => verifyHtmlReport(fs.readFileSync(htmlPath), "wrong-run", PINNED_MODEL, PINNED_DIGEST, fp)).toThrow();
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });
});

test.describe("Offline AI live inventory demo", () => {
  test.skip(!IS_LIVE_DEMO, "Runs only with DQ_OLLAMA_DEMO=1 and OFFLINE_AI_ENABLED=true.");

  test("runs real pinned Qwen3.5 inventory workflow end to end with isolated storage", async ({ page }, testInfo) => {
    test.setTimeout(360_000);
    const nonLoopbackRequests: string[] = [];
    const apiRequests: { method: string; url: string; status: number }[] = [];
    page.on("request", (req) => {
      const url = new URL(req.url());
      if (url.hostname !== "127.0.0.1" && url.hostname !== "localhost" && !["data:", "blob:"].includes(url.protocol)) {
        nonLoopbackRequests.push(req.url());
      }
    });
    page.on("response", (res) => {
      if (res.url().includes("/api/")) {
        apiRequests.push({ method: res.request().method(), url: res.url(), status: res.status() });
      }
    });

    await page.goto("/");
    const health = await page.evaluate(async () => (await fetch("/api/health")).json());
    expect(health.offline_ai_enabled).toBe(true);
    expect(health.gemini_configured).toBe(false);
    expect(health.groq_configured).toBe(false);

    // Upload real unchanged inventory.csv (12 rows, 6 columns).
    await page.locator("input[type=file]").setInputFiles(INVENTORY_CSV);
    await expect(page.getByRole("button", { name: /Continue to context/i })).toBeVisible();
    await page.getByRole("button", { name: /Continue to context/i }).click();

    // Default stays local; opt in explicitly to Offline AI.
    await expect(page.getByRole("radio", { name: "Plan on this computer" })).toBeChecked();
    await page.getByRole("radio", { name: /Plan offline with local Qwen3\.5/i }).check();
    await page.locator("#ctx-domain").selectOption("Supply Chain / Inventory");
    await page.locator("#ctx-purpose").fill("Audit inventory records.");
    await page.locator(".optional summary").click();
    await page.locator("#ctx-pk").selectOption("sku");
    await page.locator("#ctx-notes").fill(
      "Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level."
    );

    const t0 = Date.now();
    const bpPromise = page.waitForResponse(
      (r) => r.url().includes("/blueprint?") && r.url().includes("mode=offline"),
      { timeout: 300_000 }
    );
    await page.getByRole("button", { name: /Generate offline AI blueprint/i }).click();
    const bpResp = await bpPromise;
    const elapsedMs = Date.now() - t0;
    const bpJson = await bpResp.json();
    const safeCode = typeof bpJson?.code === "string" ? bpJson.code : "unknown";
    expect(bpResp.status(), `Offline blueprint returned HTTP ${bpResp.status()} (code=${safeCode})`).toBe(200);

    // Shared review verification BEFORE confirming (checks exact pin, 3 enabled explicit checks,
    // sku built-in unique_key, forbidden_comparison exception, no stock comparison, 0 omissions,
    // weight usability, and 12 checked / 0 failed previews).
    const evalRes = evaluateInventoryReview(bpJson, 12);
    expect(evalRes.ok, evalRes.errors.join("; ")).toBe(true);
    const rev = bpJson.offline_review;
    const rules = bpJson.suggested_rules;

    // Record pre-confirmation review details BEFORE confirming.
    const preConfirmationReview = {
      model: bpJson.model_used,
      digest: rev.provenance.model_digest,
      endpoint: rev.provenance.endpoint,
      elapsed_ms: elapsedMs,
      attempts: rev.attempts,
      review_fingerprint: rev.review_fingerprint,
      executable_covered: rev.executable_covered_count,
      executable_total: rev.executable_total_count,
      coverage: rev.coverage.map((c: { req_id: string; kind: string; status: string }) => ({ req_id: c.req_id, kind: c.kind, status: c.status })),
      previews: rev.previews.map((p: { rule_id: string; rule_group: string; status: string; checked: number; failed: number; failure_percent: number | null; is_implicit_auto: boolean }) => ({
        rule_id: p.rule_id,
        rule_group: p.rule_group,
        status: p.status,
        checked: p.checked,
        failed: p.failed,
        failure_percent: p.failure_percent,
        is_implicit_auto: p.is_implicit_auto,
      })),
      initial_corrections: rev.initial_corrections.map((c: { code: string; dimension: string | null }) => ({ code: c.code, dimension: c.dimension })),
      excluded_rules: rev.excluded_rules.map((e: { reason_code: string; signature_label: string }) => ({ reason_code: e.reason_code, signature_label: e.signature_label })),
      omitted_rules: rev.omitted_rules.length,
      unresolved_issues: rev.unresolved_issues.map((i: { code: string; severity: string }) => ({ code: i.code, severity: i.severity })),
      displaced_implicit_checks: rev.displaced_implicit_checks,
      weights: bpJson.weights,
    };
    console.log("PRE_CONFIRM_REVIEW=" + JSON.stringify(preConfirmationReview));

    await expect(page.getByRole("heading", { name: "Offline AI scoring blueprint review" })).toBeVisible();
    await expect(page.getByText(PINNED_DIGEST)).toBeVisible();
    await expect(page.getByText(rev.review_fingerprint)).toBeVisible();
    await expect(page.getByText("3 / 3 executable requirements covered")).toBeVisible();
    await expect(page.getByText("12 checked, 0 failed (0.00%)").first()).toBeVisible();
    // Assert visible warnings, exclusions, coverage rows (unique_key & forbidden_comparison), and corrections BEFORE confirming.
    for (const wCode of evalRes.warningCodes) {
      await expect(page.getByText(new RegExp(wCode))).toBeVisible();
    }
    for (const exLabel of evalRes.excludedLabels) {
      await expect(page.getByText(exLabel, { exact: true })).toBeVisible();
    }
    await page.getByText(/Requirement coverage \(/).click();
    await expect(page.getByText(evalRes.builtinKeyItem!.req_id, { exact: true })).toBeVisible();
    await expect(page.getByText(evalRes.exceptionItem!.req_id, { exact: true })).toBeVisible();
    for (const cCode of evalRes.correctionCodes) {
      await expect(page.getByText(cCode, { exact: true }).first()).toBeVisible();
    }
    await expect(page.getByRole("button", { name: "Run quality checks" })).toBeDisabled();

    const runsBefore = await page.evaluate(async () => (await fetch("/api/runs")).json());
    expect(runsBefore.items).toHaveLength(0);

    // Explicit analyst confirmation + deterministic scoring.
    await page.locator("#offline-review-confirm").check();
    await expect(page.getByRole("button", { name: "Run quality checks" })).toBeEnabled();
    const scorePromise = page.waitForResponse((r) => r.url().endsWith("/score"));
    await page.getByRole("button", { name: "Run quality checks" }).click();
    const scoreResp = await scorePromise;
    expect(scoreResp.status()).toBe(200);
    const scoreReq = scoreResp.request();
    const scoreReqHeader = scoreReq.headers()["x-dataq-offline-review"];
    const scoreReqBody = scoreReq.postDataJSON();
    expect(scoreReqHeader).toBe(rev.review_fingerprint);
    expect(scoreReqBody.blueprint_id).toBe(bpJson.blueprint_id);
    expect(scoreReqBody.weights).toEqual(bpJson.weights);
    expect(scoreReqBody.rules).toEqual(bpJson.suggested_rules);
    expect(scoreReqBody.questionnaire).toEqual({
      business_domain: "Supply Chain / Inventory",
      custom_business_domain: null,
      business_purpose: "Audit inventory records.",
      primary_key_column: "sku",
      date_column: null,
      freshness: "historical",
      critical_rules_notes:
        "Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level.",
    });

    const scoreJson = await scoreResp.json();
    expect(scoreJson.provider_used).toBe("ollama");
    expect(scoreJson.model_used).toBe(PINNED_MODEL);
    expect(scoreJson.approved_config.blueprint_id).toBe(bpJson.blueprint_id);
    expect(scoreJson.approved_config.weights).toEqual(bpJson.weights);
    expect(scoreJson.approved_config.rules).toEqual(bpJson.suggested_rules);
    expect(scoreJson.approved_config.questionnaire).toEqual(scoreReqBody.questionnaire);
    expect(scoreJson.approved_config.evidence.offline_provenance.review_fingerprint).toBe(rev.review_fingerprint);
    expect(scoreJson.approved_config.evidence.offline_provenance.model_digest).toBe(PINNED_DIGEST);
    expect(scoreJson.approved_config.evidence.offline_provenance.model_name).toBe(PINNED_MODEL);
    await expect(page.getByRole("heading", { name: "Quality dashboard" })).toBeVisible();

    // Verify saved history contains the approved run.
    const runsAfter = await page.evaluate(async () => (await fetch("/api/runs")).json());
    expect(runsAfter.items).toHaveLength(1);
    expect(runsAfter.items[0].run_id).toBe(scoreJson.run_id);
    expect(runsAfter.items[0].provider_used).toBe("ollama");

    // Verify report downloads (HTML, PDF, XLSX) for format AND run identity directly from saved evidence.
    const downloads: Record<string, { status: number; bytes: number; contentDisposition: string | null; identity_verified: boolean }> = {};
    for (const fmt of ["html", "pdf", "xlsx"]) {
      await page.getByLabel("Report format").selectOption(fmt);
      const dlPromise = page.waitForEvent("download");
      const respPromise = page.waitForResponse(
        (r) => r.url().includes(`/runs/${scoreJson.run_id}/report?format=${fmt}`)
      );
      await page.getByRole("button", { name: "Download report" }).click();
      const [dl, resp] = await Promise.all([dlPromise, respPromise]);
      expect(resp.status()).toBe(200);
      const savedPath = await dl.path();
      expect(savedPath).toBeTruthy();
      const buf = fs.readFileSync(savedPath!);
      expect(buf.length).toBeGreaterThan(0);

      if (fmt === "html") {
        verifyHtmlReport(buf, scoreJson.run_id, PINNED_MODEL, PINNED_DIGEST, rev.review_fingerprint);
      } else if (fmt === "pdf") {
        verifyPdfReport(savedPath!, scoreJson.run_id, PINNED_MODEL);
      } else {
        verifyXlsxReport(savedPath!, scoreJson.run_id, PINNED_MODEL, PINNED_DIGEST, rev.review_fingerprint);
      }

      downloads[fmt] = {
        status: resp.status(),
        bytes: buf.length,
        contentDisposition: resp.headers()["content-disposition"] ?? null,
        identity_verified: true,
      };
    }

    // Open History and verify saved run displays offline provenance.
    await page.getByRole("button", { name: "History" }).click();
    await expect(page.getByText(/inventory\.csv/i).first()).toBeVisible();
    await page.getByRole("button", { name: "Open run" }).first().click();
    await expect(page.getByText(new RegExp(`Offline AI:.*${PINNED_MODEL}`))).toBeVisible();

    expect(nonLoopbackRequests).toEqual([]);

    const summary = {
      ...preConfirmationReview,
      validity_checks: rules.validity_checks.map((r: { column: string; expected_format: string; enabled: boolean }) => ({ column: r.column, expected_format: r.expected_format, enabled: r.enabled })),
      consistency_rules: rules.consistency_rules.map((r: { left_col: string; operator: string; right_col: string; enabled: boolean }) => ({ left_col: r.left_col, operator: r.operator, right_col: r.right_col, enabled: r.enabled })),
      accuracy_rules: rules.accuracy_rules.map((r: { column: string; rule_type: string; min_val: number | null; max_val: number | null; enabled: boolean }) => ({ column: r.column, rule_type: r.rule_type, min_val: r.min_val, max_val: r.max_val, enabled: r.enabled })),
      overall_score: scoreJson.overall_score,
      health_status: scoreJson.health_status,
      run_id: scoreJson.run_id,
      downloads,
      non_loopback_browser_requests: nonLoopbackRequests.length,
      api_request_count: apiRequests.length,
    };
    console.log("LIVE_DEMO_SUMMARY=" + JSON.stringify(summary));
    await testInfo.attach("live-demo-summary.json", {
      body: JSON.stringify(summary, null, 2),
      contentType: "application/json",
    });
  });
});
