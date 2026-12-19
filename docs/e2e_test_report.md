# Release verification for DataQ

## DataQ 2.0.0 · 19 December 2026

All 31 Chromium tests ran and passed offline with one worker and zero retries. This included the private nine-sheet workbook, all five additional input formats, download replay, analytics, report exports, templates, history, trends and responsive accessibility checks. The wordmark uses a 1.5× Q at every tested width. See the [v2 verification record](v2_progress.md) for timing, failures corrected and workload results. The older sections below document the v1 baseline.

## Proof sheets verification on 14 December 2026

The frontend used React 18, Tailwind 3, TypeScript and Vite 6 on Windows. Tests used system Python 3.11.9, Node 24.20.0 and local Chrome. The test server and the visual review used separate disposable SQLite databases and upload directories with both provider keys disabled.

| Check | Result |
| --- | --- |
| Frontend tests | 38 of 38 across five files. The nine additional cases cover focus, file drop and locking, combined filters, wide profiles, purpose errors, freshness, restoring and normalizing weights and diagnostic counts. |
| Production build | TypeScript and Vite passed. Both variable typefaces loaded from the same origin. |
| Chrome end-to-end suite | 8 of 8. All nine workbook sheets, the 194-column view, mobile navigation, saved report lookup and invalidation of stale scores passed. |
| Python checks | All five verification suites and 32 regression tests passed. The existing Starlette TestClient deprecation warning remains. |
| Synthetic walkthrough | Local Sales orders with `order_id` scored 96.89 originally, 97.13 after the missing-email fix and 100.00 after all six fixes on the original. Inventory scored 100.00 with no fixes. |
| Downloads | Reopened the CSV and the single-sheet XLSX. Each had all seven original headers, 13 retained source rows and 13 distinct keys. The two tables matched cell for cell. |

### Browser review beyond the automated suites

- The visual pass covered 18 states at 14 widths, from 320 to 1440 CSS pixels. All 252 combinations passed the page overflow and measured control checks. The preview scrolls within its own region. A separate text-size pass covered 75 combinations of five views and 15 viewport and font settings, including 200% text. See [WCAG reflow](https://www.w3.org/WAI/WCAG22/Understanding/reflow.html) and [text resizing](https://www.w3.org/WAI/WCAG22/Understanding/resize-text.html).
- The 36 axe-core scans covered the same 18 states at 1440×900 and 390×844 using WCAG A and AA tags through 2.2. No automated violations remained. Manual review of the unresolved contrast checks found ratios of 5.66:1 or better in Help and 6.25:1 or better in the preview and profile. The file target edge measures 3.06:1 on mint and 3.30:1 on paper. These checks do not constitute an accessibility certification.
- Verified the first Tab stop, skip link, file picker, focus after closing Help and after changing fixes, and keyboard travel from the first weight to scoring. Tested reduced motion, forced colors, a multiple-file drop and recovery from an invalid 108% total.
- A synthetic four-sheet workbook exercised an empty tab, inventory, orders and a wide table with a long header. Switching worksheets reset the preview and locked later steps. The table expanded to 194 profiles. The eleven-item fix and change lists expanded separately.
- Simulated unavailable health, upload, planning, scoring, cleaning and download endpoints inside the browser. The selected fixes survived a cleaning failure. The cloud control and failure path used simulated configuration. No live model or outside service received dataset content.

The four shared screenshots contain only the app and its bundled examples. The release package and Office material described below document the earlier interface.

## Interface and cleaning checks on 13 December 2026

The production build passed TypeScript and Vite checks. All five backend verification suites, 32 backend regression cases, 29 Vitest cases and eight offline Chrome journeys passed. The browser checks covered all nine workbook sheets and layouts at 1440×900, 1280×720 and 390×844. No live provider calls were made during this update.

With local planning, [Sales orders](test-artifacts/dataq-sales.png) and `order_id`, the original score was 96.89. Removing only rows with missing email addresses left 18 of 20 rows and scored 97.13. Applying all six fixes to the original retained 13 rows and scored 100.00. The downloaded `sales_orders_cleaned.csv` retained all seven headers, with no blank cells or duplicate keys. The mobile **Changes & download** control reached the change list and download. Product inventory scored 100.00 with `sku` and offered no fixes.

The updated name and screenshots were checked across the eight existing report pages and twelve slides. The chart workbook, notes and editable tables were preserved.

### DataQ distribution check

A fresh extraction of the original MVP v1 ZIP served the application, fonts, icon and API on loopback without credentials. Chrome completed the [cleaning and download](test-artifacts/dataq-cleaned.png) workflow without console errors. For both CSV and a two-sheet XLSX fixture, dropping just the incomplete email column kept 20 rows and six columns and scored 97.55. All six row fixes kept 13 rows and seven columns and scored 100.00. Both downloaded tables matched their saved results. The workbook contained only the selected worksheet. Both original uploads and scores were unchanged.

An offline install from the locked npm dependencies produced byte-identical frontend assets and passed 29 tests. Four backend suites and 31 regression tests passed in the extracted copy. One suite and one regression test skipped because the private acceptance workbook is excluded.

## Earlier release checks on 12 December 2026

**Windows · system Python 3.11.9 · Node 24.20.0 · npm 11.19 · local Chrome**

This record supersedes the original 11 December browser counts. Tests use disposable storage, keep browser traces disabled and leave the analyst's database and uploads untouched. The compiled frontend is served by an isolated FastAPI process on 127.0.0.1 port 18761. Live planning is a separate, explicit run.

### Acceptance results

| Check | Observed result | Scope |
|---|---|---|
| Original backend verification | 5/5 passed | Upload, exact math, provider failures, context, workbook selection |
| Offline backend regression | 21/21 passed | Dates, missingness, key handling, privacy, rules, contracts, retention, upgrades and stored reports |
| Frontend Vitest | 18/18 passed in four files | Required fields, wizard locks, navigation, upload, context, rule expansion |
| Production build | Passed | TypeScript and Vite 6.4.6 |
| Playwright with cloud keys disabled | 8/8 passed | Real application, full workbook, three operational journeys, visual checks and clean sample |
| Playwright with live keys | 3/3 passed | Suite B required an actual provider response on each sheet |
| Compatibility | Passed | Backend suites on Pandas 3.0.5 and 2.3.3. Fresh dependencies resolved Pandas 3.0.6 |
| Installation | Passed | Clean pip target under system Python with site packages disabled, fresh npm ci and compiled frontend |
| Launcher | Passed | Isolated storage, static assets, SPA fallback, JSON 404, saved report equality, busy port and cleanup |

The installed FastAPI/Starlette combination emits a test-only notice about its HTTPX TestClient adapter. npm reported a transitive package deprecation during the clean install. Neither prevented the tests or build.

### Distribution check

The release archive was extracted to a new directory without a private workbook, database or credentials. A fresh Python dependency set ran four core verification suites and 20 regression cases. One suite and one regression test correctly skipped the private input. An independent npm install passed all 18 frontend tests and recreated the built assets. Both CSV browser journeys passed, with six private workbook checks skipped. The launcher returned HTTP 200 for health and static assets, rejected a port collision and preserved the score across retrieval. The read-only inventory, deletion preview and actual removal were tested on a disposable upload only.

The Office handover check rendered all eight report pages and twelve slides. The presentation contains seven editable tables, an embedded workbook with nine completeness values, and notes with sources for all twelve slides. A temporary PowerPoint copy retained a chart resize and a shared layout change after reopening.

## Browser coverage

- **A** uploaded the private workbook, checked all nine worksheet profiles, warnings, chart bounds and previews, and exercised local planning and scoring on each sheet. This path uses the real blueprint endpoint.
- **B** exercised key/date selection, historical freshness, review, editing, normalization and scoring. Power Connection also produced a second run. Water Connection verified Unicode blank handling.
- **C** checked rejection of a text file, recovery with a CSV, required domain and purpose, step locks during a delayed real request, scroll position, saved settings, search and issue details, stale state and mobile layout. Desktop screenshots use 1440×900 and 1280×720. The phone check used 390×844. Workbook captures stay local. The published walkthrough screenshots use the bundled sales example.
- **D** used only the distributed samples. The clean orders scored 100.00 with `id`. The regression fixture scored 96.89 with `order_id`. The browser fetched each stored report by ID, required equality with the scoring response and reset the wizard.

### Suite B observations

| Sheet | Local plan | Live Gemini plan | Configuration |
|---|---:|---:|---|
| Power Connection | 91.94 | 95.49 | First result before adjusting weights |
| Water Connection | 84.25 | 89.04 | Set completeness to 35, then normalize |
| Observations | 93.30 | 92.37 | Historical, Visit ID selected |

The separate workbook study used explicit business notes and original provider weights. Its scores answer a different question. Expect cloud plans to vary. The unit tests use fixed inputs and times for exact score assertions.

## Arithmetic and errors

The original 20-row fixture with its fixed plan and reference time yielded 97.86 completeness, 95.00 uniqueness, 93.10 validity, 85.00 timeliness, 89.47 consistency, 92.50 accuracy and 92.49 overall. A second paired control introduced one failure per dimension and fell from 100 to 95.83. The user-facing local baseline has fewer active checks.

Regression cases include leading-zero CSV keys, Latin-1 decoding, malformed workbooks, empty files and headers, all-missing values, 24-hour boundaries, timezone offsets, archival dates, invalid dates, future dates, malformed comparisons, zero applicable weight, schema sanitization, sensitive headers, SDK error masking, stale plans, rule replacement, file changes, missing files, legacy report retrieval and rollback during cleanup.

## Workload measurements

One run per case on this machine. FastAPI TestClient measured wall-clock seconds for upload plus profiling and for scoring plus persistence. The intervals exclude AI request time, UI rendering and an external network. Each report was read back and compared to the returned result.

| Input | Bytes | Rows × columns | Upload and profile | Score and save | Overall |
|---|---:|---:|---:|---:|---:|
| PJME_hourly.csv | 4,070,265 | 145,366 × 2 | 0.857 s | 0.911 s | 100.00 |
| pjm_hourly_est.csv | 12,705,938 | 178,262 × 13 | 3.095 s | 4.570 s | 83.83 |
| Repeated combined rows | 52,428,800 | 753,193 × 13 | 12.043 s | 18.599 s | 61.30 |

The third case intentionally introduced 574,931 duplicate rows. Adding one byte produced HTTP 413. The first two cases had no exact duplicate rows. These timings cover the measured CSVs only. XLSX expansion, table width and available RAM affect runtime.

## Repeat the checks

Run the ordinary commands in the [README](../README.md). The private workbook is required for the full matrix. Without it, four original suites, 20 regression tests and two browser tests can run. A skip means the private input is unavailable.

```powershell
# From the DataQ root directory
py -3.11 -m backend.validate_mvp
py -3.11 -m backend.benchmark
```

The first command runs workbook validation if `datasets/Data Sample.xlsx` is present. The second reads the optional Kaggle ZIP if placed in `datasets/`. To exercise real providers, review the context in `backend/validate_mvp.py` first. The next commands use configured quotas and send the approved metadata fields and questionnaire answers only.

```powershell
# From the DataQ root directory
py -3.11 -m backend.validate_mvp --live
Set-Location -LiteralPath "frontend"
$env:DQ_LIVE = "1"
try { npm run test:e2e -- "suite-b-live-ai" }
finally { Remove-Item -LiteralPath "Env:DQ_LIVE" -ErrorAction SilentlyContinue }
```

The live browser assertions require at least one successful cloud provider per plan. A fallback to the local baseline is expected application behaviour during outages, and counts as a failed live-provider assertion.
