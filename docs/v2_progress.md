# DataGrade v2.0 progress — Wave 1

Checkpoint · 18 December 2026 · Phases 0, 1 and 2

The implementation uses the existing `main` checkout at baseline `fc63e7a` and follows [the v2 implementation plan](v2_implementation_plan.md). Both handoff decisions were approved. Cleaned XLS exports use XLSX. Cleaned TXT, JSON, XML and Parquet exports use CSV. The later Z-score and IQR work will be informational, outside the six-dimension grade and automatic cleaning actions.

## Phase 0 — Baseline

- Read the plan, context index, design specification and design lint script. The initial checkout had one untracked file, `docs/v2_implementation_plan.md`.
- Used Windows x64 system CPython 3.11.9, Pandas 3.0.5, NumPy 2.4.6, Node 24.20.0 and npm 11.19.0. No virtual environment was created.
- `py -3.11 backend/verify_backend.py` passed the four public verification groups. The private workbook group was skipped because its input was unavailable.
- `py -3.11 -m unittest backend.test_release backend.test_cleaning` ran 32 tests, with 31 passing and one private-workbook skip.
- Installed the existing frontend lockfile with `npm ci --prefix frontend`. The baseline `npm --prefix frontend run check` passed the production build, 47 Vitest tests and 11 Playwright tests. Six pre-existing private-workbook browser tests were skipped.
- Captured disposable synthetic v1 database and source fixtures in `C:\Users\GIGABYTE\AppData\Local\Temp\datagrade-v1-upgrade-lwrv6zd6`. They include CSV and XLSX originals and cleaned runs, a null-approval run, and an XLSX workbook with empty, populated and alternate sheets. The captured workbook's current sheet was switched after cleaning. The fixture directory contains the original response JSON and both expected download artifacts. Each original scored 96.89 and each cleaned run scored 100.00. The test copies the database and sources before each migration. Set `DG_V1_FIXTURE_DIR` to this directory to repeat the captured upgrade. Without it, the storage test creates a disposable v1-compatible fixture.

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
- Verified imports and PyArrow Snappy, gzip and Zstandard codec availability. ReportLab's required Pillow 13.0.0 initially conflicted with the system's existing Streamlit 1.66.0. A wheel-only dry run showed that Streamlit 1.66.1 accepts this Pillow version with no additional package upgrades. Applied that compatible patch update in system Python. The final `py -3.11 -m pip check` reported `No broken requirements found`. Streamlit is independent of DataGrade and is absent from its dependency file.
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

**Phase 2 is the Wave 1 stopping point.** Application and frontend release versions remain 1.0.1 until the release phase. Analytics computation and UI, custom rule revisions, templates operations, reports, and history/trends views are scheduled for Phases 3–8.
