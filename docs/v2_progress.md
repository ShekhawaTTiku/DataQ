# DataQ v2.0 progress

19 December 2026 · DataQ 2.0.0 · [Full local verification](#full-local-verification)

## Wave 1

The implementation uses the existing `main` checkout at baseline `fc63e7a` and follows [the v2 implementation plan](v2_implementation_plan.md). Both handoff decisions were approved. Cleaned XLS exports use XLSX. Cleaned TXT, JSON, XML and Parquet exports use CSV. The later Z-score and IQR work will be informational, outside the six-dimension grade and automatic cleaning actions.

## Phase 0 — Baseline

- Read the plan, context index, design specification and design lint script. The initial checkout had one untracked file, `docs/v2_implementation_plan.md`.
- Used Windows x64 system CPython 3.11.9, Pandas 3.0.5, NumPy 2.4.6, Node 24.20.0 and npm 11.19.0. No virtual environment was created.
- `py -3.11 backend/verify_backend.py` passed the four public verification groups. The private workbook group was skipped because its input was unavailable.
- `py -3.11 -m unittest backend.test_release backend.test_cleaning` ran 32 tests, with 31 passing and one private-workbook skip.
- Installed the existing frontend lockfile with `npm ci --prefix frontend`. The baseline `npm --prefix frontend run check` passed the production build, 47 Vitest tests and 11 Playwright tests. Six pre-existing private-workbook browser tests were skipped.
- Captured disposable synthetic v1 database and source fixtures in a temporary directory. They include CSV and XLSX originals and cleaned runs, a null-approval run, and an XLSX workbook with empty, populated and alternate sheets. The captured workbook's current sheet was switched after cleaning. The fixture directory contains the original response JSON and both expected download artifacts. Each original scored 96.89 and each cleaned run scored 100.00. The test copies the database and sources before each migration. Set `DG_V1_FIXTURE_DIR` to this directory to repeat the captured upgrade. Without it, the storage test creates a disposable v1-compatible fixture.

### Score parity

| Fixture or action | v1 baseline | Wave 1 |
|---|---:|---:|
| Sales orders with `order_id` | 96.89 | 96.89 |
| Sales orders, missing-email row filter | 97.13 | 97.13 |
| Sales orders, all six fixes | 100.00, 13 of 20 rows, 7 columns | 100.00, 13 of 20 rows, 7 columns |
| Inventory with `sku` | 100.00 | 100.00 |
| Fixed six-dimension verification fixture | 92.49 | 92.49 |

The inventory and partial-cleaning baseline were also reproduced against a disposable archive of `fc63e7a`. The v1 migration test compared the captured original and cleaned GET payloads, byte-identical CSV download and cell-equivalent XLSX download after two upgrades.

## Phase 1 — Foundations

- Verified binary wheels with `py -3.11 -m pip install --dry-run --only-binary=:all: xlrd==2.0.2 pyarrow==26.0.1 reportlab==5.1.3 pypdf` before installation. Installed the three production pins in system Python and pypdf 7.4.1 for tests only. `requirements.txt` contains the three production pins.
- Verified imports and PyArrow Snappy, gzip and Zstandard codec availability. ReportLab's required Pillow 13.0.0 initially conflicted with the system's existing Streamlit 1.66.0. A wheel-only dry run showed that Streamlit 1.66.1 accepts this Pillow version with no additional package upgrades. Applied that compatible patch update in system Python. The final `py -3.11 -m pip check` reported `No broken requirements found`. Streamlit is independent of DataQ and is absent from its dependency file.
- Added the five additive SQLite tables `dataset_analysis`, `blueprint_templates`, `blueprint_template_versions`, `blueprint_details` and `run_details`, including template version and kind constraints, foreign keys and the six required history indexes. Existing table columns and positional v1 inserts remain compatible.
- Added restartable, insert-if-absent summary backfill in batches of 100. Legacy scores and historic sheet references come from saved run evidence. Unknown legacy provenance stays null. Startup requires no source-file scans. Verified legacy profiles acquire profile identities on demand after digest and ordered-schema checks.
- Added canonical profile/schema/source/approval/comparison identities, paired transaction writes, profile token checks and short SQLite write locks. New planning and scoring reject an A→B→A stale worksheet profile. Run creation stores the approval, run and summary in one transaction. Failure tests cover upload, sheet selection, score, cleaning and retention commits.
- Defined the v2 wire contracts and TypeScript mirrors for readers, profiles, origins, approval evidence, summaries, analytics and templates. The existing score request retains its four fields with strict HTTP input validation. Analytics snapshots remain JSON null at this checkpoint. The template tables and contracts reserve storage for the later template phase.
- Integrated retention with the format registry and dependent-table deletion order, including transaction rollback of staged uploads and survival of independently stored template versions. Added storage documentation in [architecture.md](architecture.md). Disposable standard and demo stores passed separate restart checks.

## Phase 2 — File formats

Implemented `backend/formats.py` and integrated the registry into upload, workbook selection, profiling, scoring, cleaning, replay and retention.

| Input | Reader and output policy |
|---|---|
| CSV | Existing text reader and UTF-8 BOM CSV output, including filename suffix casing |
| XLSX | Existing OpenPyXL reader, multi-sheet selection and values-only XLSX output |
| XLS | On-demand BIFF sheet inspection with xlrd, shared workbook selection and values-only XLSX output |
| TXT | Strict delimited logical records, one qualifying dialect among tab, pipe, semicolon and comma, CSV encoding fallback and CSV output |
| JSON | Incremental flat-object array, duplicate-key detection, first-seen field union, exact numeric token text and CSV output |
| XML | Defused bounded start/end parsing with DTD, entities and external references forbidden, flat homogeneous records and CSV output |
| Parquet | Local PyArrow file handle, metadata and scalar-type validation, bounded batches, exact integer and decimal text, ISO dates and timestamps, and CSV output |

New readers enforce record, column, rectangular-cell, text-field and decoded-data limits. Verified scoring and replay parse a bounded temporary copy of the hashed bytes. Approval records save the effective versioned reader, sheet and cleaned format. Replay validates the reader, source digest, schema, original score and retained-position fingerprint. CSV/XLSX legacy approvals continue to use the legacy readers and existing writer conventions. The deterministic scoring version remains `1.0.1`.

The Upload picker and Help now cover all seven suffixes. The cleaning and download screens disclose the approved conversion. The unsupported browser fixture uses `.bin`; malformed TXT is exercised as a server error. `DESIGN.md` has an updated Upload content requirement for the approved format coverage. No token, icon, motion, CSS or design-linter exception was introduced.

Added synthetic `backend/fixtures/orders_biff8.xls` with provenance in `backend/fixtures/README.md`. The fixture was generated using xlwt 1.3.0 in a disposable package target with system Python. xlwt is unnecessary for running the tests and absent from production dependencies.

### Boundary and workload checks

- Verified the CSV loader at exactly 52,428,800 bytes and one byte over, plus the XLSX expansion guard at 512 MiB and one byte over using archive metadata. The existing API test also checks oversized streamed uploads with an injected 1 MiB cap.
- Verified new-format budget boundaries with injected limits, malformed and ambiguous input rejection, schema collisions, sparse expansion, exact native values, compressed Parquet, and external-column-path rejection.
- Measured the following synthetic workloads on Windows, using `psutil` peak working set. The measurement process includes imports and fixture generation, so the peak is cumulative across these cases.

| Workload | File bytes | Outcome | Profile or rejection time |
|---|---:|---|---:|
| 750,000 × 2 numeric Parquet, Zstandard | 2,228,364 | Profiled | 4.21 s |
| 1,000 × 194 Parquet, Snappy | 58,797 | Profiled | 0.81 s |
| Sparse JSON, 12,004,000 logical cells | 85,782 | 413 | 0.036 s |
| Parquet, 4,097 columns | 1,298,799 | 413 | 0.026 s |
| Compressed Parquet, 16 million logical cells | 77,100 | 413 | 0.008 s |

Peak working set was 311.4 MiB. All generated workload files were disposable. The full release workload matrix and the analytics, report, template and history performance gates belong to the later phases.

## Wave 1 verification

| Gate | Result |
|---|---|
| `py -3.11 -m pip check` | Pass, no broken requirements |
| `py -3.11 backend/verify_backend.py` | Pass, private workbook unavailable |
| `py -3.11 -m unittest backend.test_release backend.test_cleaning` | 31 passed, 1 existing skip |
| `py -3.11 -m unittest discover -s backend -t . -p "test_v2_*.py" -v` | 17 passed, including `test_v2_storage`, `test_v2_formats` and `test_v2_replay` |
| `npm --prefix frontend run design:lint` | Pass |
| `npm --prefix frontend run check` | Pass, TypeScript and production build, 56 Vitest tests, 17 Playwright tests and 6 existing skips |
| `frontend/tests/formats.spec.ts` | All five converted downloads reopened independently and malformed-input recovery passed |
| `git diff --check` | Pass |

The populated-storage migration test also passed independently with `DG_V1_FIXTURE_DIR` unset, using its generated disposable v1-compatible fixture.

The six existing Playwright skips are Suite A, the three private operational-sheet tests in Suite B, and the two private-workbook visual and phone tests in Suite C. The backend private acceptance and release cases also require the unavailable workbook. Synthetic CSV, BIFF8 and multi-sheet XLSX coverage ran. Windows did not permit creating a symbolic link in the test directory, so the retention symlink guard was exercised using a mocked link check alongside the real path and rollback tests. Pandas 3.0.5 was the available system version. Separate Pandas 2.x machine verification remains a release-matrix item.

## Changed files

- Dependencies and backend foundations: `requirements.txt`, `backend/database.py`, `backend/storage.py`, `backend/schemas.py`, `backend/main.py`, `backend/retention.py`.
- Reader and replay integration: `backend/formats.py`, `backend/profiler.py`, `backend/scoring.py`, `backend/cleaning.py`.
- Backend tests and fixture: `backend/test_v2_storage.py`, `backend/test_v2_formats.py`, `backend/test_v2_replay.py`, `backend/fixtures/orders_biff8.xls`, `backend/fixtures/README.md`.
- Frontend contracts and UI: `frontend/src/types.ts`, `frontend/src/api.ts`, `frontend/src/App.tsx`, `frontend/src/components/UploadStep.tsx`, `Method.tsx` and `CleaningPanel.tsx` in the same component directory.
- Frontend tests: `frontend/src/__tests__/App.test.tsx`, `frontend/src/components/__tests__/UploadStep.test.tsx`, `frontend/tests/formats.spec.ts`, `frontend/tests/design-guards.spec.ts`, `frontend/e2e/suite-c-ux-visual.spec.ts`, `frontend/e2e/helpers.ts`.
- Documentation: `DESIGN.md`, `docs/architecture.md`, `docs/v2_progress.md`.

## Wave 2 — Local analysis and review

## Phase 3 — Analytics and charts

Added local float64 summaries, strict outlier methods, band counts, current and saved snapshot routes, lazy SVG views and the fourth local privacy row. No provider projection or scoring formula changes.

## Phase 4 — Rule Studio

Added strict custom operands, duplicate detection, immutable idempotent revisions and local editing with a separate review and scoring action. Extended the existing approval hash and replay path with parent and template provenance.

## Phase 5 — Versioned templates

Implemented original approval capture, unique names, immutable versions, paged reads, exact schema matching, type acknowledgements and local application with remapped IDs. Context restores prior answers on exit. Saved defaults including notes survive retention.

## Phase 6 — Executive reports

Added saved-evidence ReportData, paginated PDF, escaped offline HTML, nine literal-safe XLSX tabs and separate report downloads. Static Archivo and IBM Plex Mono TTFs were absent from the checkout and Windows fonts. PDF uses registered ReportLab built-ins Helvetica and Courier with visible [U+XXXX] escapes and a footer legend. HTML embeds the existing local WOFF2 assets when installed.

## Phase 7 — History and trends

Added filtered summary projection, stable cursor paging, full-series configuration flags, saved evidence and replay, source/schema/template comparison and separate time plots with gaps. Browsing hides and makes the mounted wizard inert.

## Phase 8 — Version and documentation

Application and frontend package/lock roots now use 2.0.0. Scoring stays 1.0.1. Updated the context index, API contract and ADRs 022–025. Fast smoke coverage added. Full Chromium and workload validation remain deferred by request.

## Wave 2 fast gate · 18 December 2026

Used system Python 3.11 and the existing npm installation. The first build identified two ES target incompatibilities and a missing nullable field in an accuracy draft. Corrected both and repeated all five checks.

| Command | Final result |
|---|---|
| py -3.11 backend/verify_backend.py | Passed four public groups. Private acceptance workbook unavailable. |
| py -3.11 -m unittest backend.test_release backend.test_cleaning backend.test_v2_smoke | 35 run in 4.206 s, 34 passed, one private-workbook skip. |
| npm --prefix frontend run design:lint | Passed. Redline tokens matched and no banned patterns were found. |
| npm --prefix frontend run build | Passed TypeScript and Vite production build. Vite built 1,621 modules in 3.07 s. |
| npm --prefix frontend test | 58 passed across eight files in 11.14 s, including privacy, chart and rule review tests. |

Starlette emitted a TestClient/httpx deprecation warning. The smoke suite uses test-only pypdf. It checks numeric oracles, the planner allowlist, revision retries and validation, retained evidence, replay, template save, version conflicts, local reuse, protected deletion, cursor paging, comparison flags, PDF extraction, HTML isolation and XLSX literal cells. Template deletion is API-only and requires the latest version plus no saved references.

Prepared analytics-reports.spec.ts, studio-templates.spec.ts, history-trends.spec.ts and v2-design.spec.ts alongside formats.spec.ts and the existing regression suites. No Playwright or workload run was performed in Wave 2. Full browser coverage, visual inspection of reports, concurrent-write stress and the boundary and performance matrix remain release checks.

## Full local verification

19 December 2026 · Windows x64 · System CPython 3.11.9 · Pandas 3.0.5 · DataQ 2.0.0 · Scoring 1.0.1

Renamed the app, browser titles, package and lockfile, launcher, FastAPI title, help, export branding, assets, tests and documentation. The [wordmark](test-artifacts/dataq-logo.png) uses a baseline-aligned Q at 1.5× the size of Data. At 320px the wordmark stays visible and the stack icon is hidden. Refreshed the [desktop](test-artifacts/dataq-start.png), [phone](test-artifacts/dataq-mobile.png), [sales](test-artifacts/dataq-sales.png) and [cleaned](test-artifacts/dataq-cleaned.png) captures. The repository and local checkout now use DataQ. The existing demo upload paths were migrated locally and verified against the stored files. Run identifiers are unchanged.

### Release gates

| Check | Result |
|---|---|
| System Python dependency check | No broken requirements |
| backend/verify_backend.py | All five groups passed, including the private multi-sheet check |
| backend.test_release and backend.test_cleaning | 32 passed, no skips |
| Discovery of test_v2_*.py with DG_V1_FIXTURE_DIR | 23 passed, no skips. Includes the captured v1 migration, separate demo and standard restarts, report content and concurrent version writes |
| npm --prefix frontend run check | Redline lint, TypeScript, Vite and 58 Vitest cases passed. All 31 Playwright tests passed offline in 2.0 minutes with one worker and zero retries |

Both standard and demo processes served the DataQ title and OpenAPI metadata on two successive launches in disposable storage. The private workbook and Kaggle v3 archive matched their expected SHA-256 hashes. The test harness used disposable stores and disabled cloud credentials. No private rows or archive data are included here. Live provider calls and Pandas 2.x on a separate machine were outside this local run.

### Corrections verified

- Duplicate sibling keys left old profile tables mounted after worksheet changes. Analytics now uses separate keys on both profile and dashboard. The XLS journey and workbook suite passed.
- Targeted named comboboxes and the outer settings summary in the Playwright specs. The tests now identify the intended controls when labels contain options or disclosures are nested.
- A sparse JSON rejection left the generator holding a Windows file handle during rollback. JSON and XML readers now close on early exit. Both 16-million-cell sparse inputs, a 4,097-column Parquet file and a compressed 16-million-cell table returned 413 without leaving a staged upload.
- Two simultaneous template appends at the same version returned one success and one 409, leaving exactly two versions.

### Workload measurements

Single local runs with test activity on the same machine. Times are seconds, including HTTP processing in the isolated client.

| Input | Rows × columns | Upload and profile | Score and save | Score |
|---|---:|---:|---:|---:|
| PJME CSV | 145,366 × 2 | 1.280 | 0.949 | 100.00 |
| Combined energy CSV | 178,262 × 13 | 5.577 | 4.736 | 83.83 |
| Repeated combined CSV, 52,428,800 bytes | 753,193 × 13 | 21.453 | 19.608 | 61.30 |
| Zstandard numeric Parquet | 750,000 × 2 | 7.360 | 5.407 | 100.00 |
| Wide numeric Parquet | 1,000 × 194 | 1.679 | 1.321 | 100.00 |

The 50 MiB file scored and reloaded. One additional byte returned HTTP 413. Repetition introduced 574,931 duplicate rows by design. See [CSV benchmark results](benchmark_results.json) from py -3.11 -m backend.benchmark.

The disposable py -3.11 -m backend.benchmark_v2 process peaked at 481,525,760 bytes including fixture creation. The 750k-row database was 143,360 bytes before history replication. Its first analytics page was 9,604 bytes in 4 ms. The wide database was 1,548,288 bytes and its first page was 52,751 bytes in 80 ms. Every column reconciled with the histogram totals. Export times for PDF, XLSX and HTML were 0.118, 0.115 and 0.007 seconds for 750k rows, and 13.878, 3.206 and 0.083 seconds for 194 columns. The 1,000-run equal-time fixture used 17,227,776 database bytes. The first history page took 11 ms for 31,580 bytes and all pages returned 1,000 distinct IDs in 218 ms.

### Report inspection

Reopened original and cleaned Sales orders reports after deleting only the disposable source. The original scored 96.89 and the cleaned score was 100.00 with 13 of 20 rows retained. Inspected rendered PDF pages, offline HTML in Chrome and both nine-tab workbooks read-only in Excel. OpenPyXL checked literal cells, frozen headers and scores. The offline HTML test observed zero resource requests. Replaced an escaped minus in the PDF formula with a readable ASCII minus. The built-in PDF fallback still escapes unsupported user glyphs with a code-point legend. Rendering failure returned a safe 500 and left the saved report unchanged.

## Repository rename and checkout verification

The GitHub repository is [ShekhawaTTiku/DataQ](https://github.com/ShekhawaTTiku/DataQ). The local checkout is now named `DataQ` and `origin` uses `https://github.com/ShekhawaTTiku/DataQ.git` for fetch and push. The default branch remains `main`.

After the move, SQLite integrity checks passed, all six demo uploads matched their saved hashes, and all six saved reports reopened with unchanged scores. Backend verification, 55 Python tests, Redline lint, the production build, 58 Vitest tests and 31 Chromium tests passed from the new folder. Chromium ran with live cloud planning disabled and no skipped tests. The private workbook was removed from the checkout after testing. The benchmark and report inspection results above are from the full verification before the move.
