# Architectural Decision Records (ADRs)

## ADR-021 — Redline in the isolated design demo
- **Date** 2026-12-15
- **Status** Accepted for the demo only, pending product review.
- **Context** The four-stage workflow must show how the reported grade relates to assessed dimensions, affected rows and a cleaned copy.
- **Decision** Keep one SPA, existing API and server calculations. Use local Archivo Variable and IBM Plex Mono, a shared ledger and functional marks. Enforce [DESIGN.md](../DESIGN.md) with build and browser checks. Keep the preview, captures and test storage inside the demo clone.
- **Consequences** The client validates only chart geometry against the returned score. Health and privacy text must mirror the provider payload. Do not invent hash progress, projected scores, point changes, assessment status or output formats. Historical captures still document the earlier product.

## ADR-020 — Proof sheets interface
- **Date** 2026-12-13
- **Status** Accepted. Updates the presentation in ADR-019.
- **Context** Analysts need a quick path from a wide table to the findings that matter. Distinct column values, duplicate records, effective weights and the number of rows retained have different denominators.
- **Decision** Use [DESIGN.md](../DESIGN.md) for the visual system. Bundle Bricolage Grotesque, Public Sans and SVG artwork with Vite. Keep common navigation, focus, controls and tokens in the global stylesheet. Scope file inspection, planning and results styles to their workflows. Share column filtering across profile and diagnostics. Restore weights from the original blueprint and use the existing invalidation path.
- **Consequences** Search and display changes stay in React. File selection, approval, scoring and cleaning continue to use the existing API. The build needs no third-party asset requests, chart library, new data store or migration. Use synthetic examples for public screenshots.
- **Verification on 14 December 2026** The interface uses font-relative container queries after text-only enlargement exposed a stepper overflow. A shared expansion control bounds long profile and cleaning lists without hiding short lists. The frontend formats counts and preserves the values that Python returns.

## ADR-019 — DataQ identity and local interface assets
- **Date** 2026-12-13
- **Status** Accepted. Updates the presentation choices in ADR-009 and ADR-010.
- **Context** Analysts need to find cleaning directly from a finished score and compare dimensions on small screens. The demo must also work without a network connection.
- **Decision** Bundle DM Sans, the DataQ mark, an upload illustration and two fictional CSV examples with Vite. Send examples through the standard upload endpoint. Use text for context readiness, aligned rows for weights and scores, and a direct link from the dashboard controls to the cleaning checklist. Keep the existing database names, file paths and API routes.
- **Consequences** The UI requires no font service, sample server or database migration. User uploads and run history stay in their existing locations. New examples must be synthetic and reviewed before inclusion in the public build.

## ADR-018 — Clean copies from verified scores
- **Date** 2026-12-12
- **Status** Accepted
- **Context** Analysts need to compare a selected cleanup against a scored table without overwriting the upload, changing the measurement time or trusting client-supplied row indices.
- **Decision** Reuse the deterministic scoring masks to filter a copy. Accept only finding IDs and supported actions. Keep the original automatic validity checks and protect selected key and date columns. Save a linked run in the existing approval JSON. Reproduce its download from the verified source and recorded decisions, checking a digest of retained row positions. Export Excel values for the scored worksheet only.
- **Consequences** No database migration, additional cloud call or permanent duplicate upload is required. Download requires the original source and repeats local evaluation. Removed columns can exclude rules and change effective weights. The dashboard shows skipped checks and retained size so analysts can interpret the new score.

## ADR-017 — Isolate verification and demo storage
- **Date** 2026-12-12
- **Status** Accepted. Replaces the database helper from ADR-013.
- **Context** Repeated browser tests and demos can clutter the analyst's upload folder and history. The original workbook is private.
- **Decision** Give each automated run its own temporary database and upload folder. Exercise the actual local blueprint endpoint. Require an explicit live environment switch and the reviewed workbook fingerprint for the live browser suite. Keep the demonstration database separate from normal storage and ship synthetic fixtures. Make retention a separate command with a read-only default.
- **Consequences** Running tests leaves no new entries in the normal database. The application retains data until the local operator removes a selected dataset and its linked history. Anyone copying an archive must still review the included aggregate business findings.

## ADR-014 — Reduce cloud inputs and retain a local baseline
- **Date** 2026-12-12
- **Status** Accepted. Supersedes the cloud bounds allowance in ADR-002.
- **Context** The Power Connection sheet treats Phone No as numeric. Minimum and maximum values can disclose real contact details, even when no preview is included. Shifted headers make name-based exclusions unreliable.
- **Decision** Construct both SDK payloads from explicit field allowlists without extrema. Keep bounds on the machine. Use the baseline if the analyst opts out or if a header or answer matches a common sensitive pattern. Never expose SDK exception text.
- **Consequences** Analysts must supply business bounds explicitly. Free text remains user-controlled and the pattern check is not a general anonymizer. Private datasets with sensitive headers or context require the local option.

## ADR-015 — Bind each approval to a source and scoring instant
- **Date** 2026-12-12
- **Status** Accepted
- **Context** A sheet change or edited rule could previously break the connection between a score and its recommendation.
- **Decision** Save the SHA-256 of the upload, the blueprint sheet and the run's edited rules, weights, answers, sheet, warnings and UTC reference instant. Reject stale context, changed files and rewritten rule definitions. Permit toggles and total weights of 100%. Use additive SQLite migrations.
- **Consequences** Earlier scores remain readable with a null approval. Older datasets need a new upload or sheet selection before new planning. Use the source digest to verify a retained input before comparing runs.

## ADR-016 — Preserve identifiers and make date tests repeatable
- **Date** 2026-12-12
- **Status** Accepted. Refines ADR-008.
- **Context** Pandas 3 could infer a fiscal code as year 1 on Complaint Req and overflow converting to nanoseconds. Truncated ages also admitted records older than 24 hours.
- **Decision** Read CSV fields as text and preserve native Excel types. Require complete date hints for strings, use UTC and a common supported year range. Compare timestamps to inclusive elapsed windows and count nonblank malformed dates as failures. Preserve the existing 80% per-side consistency threshold and all-cell completeness. Freeze the sample verification clock.
- **Consequences** Leading zero text keys remain distinct. Date-only fields represent midnight UTC. Optional blanks count in coverage, so analysts should review their business meaning separately.

## ADR-001: Hybrid AI Planner + Deterministic Python Scoring Engine
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Pure LLM data quality tools hallucinate numbers, produce inconsistent scores across runs, and cannot inspect 50 MB datasets within token limits. Conversely, rigid static rules fail to adapt weights and checks to differing business contexts (e.g., Financial Reporting vs. ML Training).
- **Decision:** Use the LLM strictly as a **Scoring Blueprint Planner** (assigning dimension weights, strategy rationale, and typed validation rules) and execute all 6 quality checks and score calculations deterministically in Python/Pandas (`backend/scoring.py`), with mandatory human-in-the-loop review before scoring.
- **Rationale:** Combines domain-aware prioritization from LLMs with 100% auditable, reproducible, zero-hallucination scoring math.
- **Consequences:** All AI outputs must conform to locked rule Enums (`ValidityFormatEnum`, `ComparisonOperatorEnum`, `AccuracyRuleTypeEnum`) so `scoring.py` can execute every rule deterministically.

## ADR-002: Zero Raw Rows Sent to External LLM APIs (Schema-Only Privacy Guardrail)
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Enterprise datasets often contain PII, financial transactions, or proprietary records that cannot be transmitted to external cloud APIs.
- **Decision:** Enforce a hard architectural boundary in `backend/llm_service.py`: the prompt payload includes only `row_count`, `col_count`, column names, inferred types, null/unique percentages, numeric/datetime min/max bounds, and the user's 5 questionnaire answers. Raw rows, preview rows, and text cell samples are strictly excluded.
- **Rationale:** Enables immediate cloud-assisted blueprint planning during MVP v1 while protecting confidential row-level data.
- **Consequences:** LLM rules relying on specific string enumerations (`allowed_values`) must come from the user's questionnaire notes or general domain conventions rather than sampled cell values.

## ADR-003: Primary `gemini-4-hydrogen` + Fallback `openai/gpt-oss-120b` (Groq) + Default Offline Fallback
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Executive demos and local developer workflows must stay reliable even if the primary API key is missing, rate-limited (HTTP 429), or offline.
- **Decision:** Configure `GeminiProvider` (`google-genai` SDK, `gemini-4-hydrogen`, `thinking_config=ThinkingConfig(thinking_level="MEDIUM")`, no `temperature`/`top_p`/`top_k`/`thinking_budget`) as primary, automatically falling back to `GroqProvider` (`groq` SDK, `openai/gpt-oss-120b`, Strict JSON Schema via `build_groq_strict_schema()`), and finally to an offline `default_fallback` blueprint if both fail.
- **Rationale:** Ensures zero dead-ends during demos while leveraging Gemini 4 structured outputs as the primary intelligence engine.
- **Consequences:** `build_groq_strict_schema()` must recursively set `"additionalProperties": False` and list every property in `"required"` to satisfy Groq Strict JSON Schema validation.

## ADR-004: Deferring Local Ollama (`qwen3:4b`) Behind `LLMProvider` ABC
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** The target laptop has an RTX 3050 (4 GB VRAM) and 16 GB RAM, making local `qwen3:4b` feasible for fully air-gapped deployments, but adding local Ollama management in MVP v1 increases setup complexity.
- **Decision:** Abstract all LLM calls behind `LLMProvider(ABC)` in `backend/llm_service.py`, document the `OllamaProvider` extension point (`qwen3:4b`, `options={"num_ctx": 4096}`), and defer implementation to Post-MVP.
- **Rationale:** Keeps MVP v1 fast, clean, and reliable while making Local Privacy Mode a drop-in single-class addition later.
- **Consequences:** MVP v1 uses Gemini/Groq/offline-default; future agents have an unambiguous plug-in contract.

## ADR-005: Local SQLite Persistence via SQLAlchemy 2.0
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** The platform targets local-first execution and executive demonstrations without requiring Docker, PostgreSQL, or external cloud databases.
- **Decision:** Use SQLite (`./data_quality.db`) with SQLAlchemy 2.0 ORM (`datasets`, `blueprints`, `quality_runs` tables) auto-created on FastAPI startup.
- **Rationale:** Zero external infrastructure setup, single-file portability, and full relational tracking across uploads, blueprints, and runs.
- **Consequences:** JSON blobs store variable-length profile/rule/diagnostic arrays; schema remains easy to migrate to PostgreSQL in Post-MVP.

## ADR-006: System Python 3.11 Without Virtual Environments
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** User engineering rules explicitly prohibit `venv`, `.venv`, `conda`, `poetry`, or `pipenv` in this workspace to keep local setup simple and direct.
- **Decision:** Verify Python 3.11 (`python --version`) and install dependencies directly via `pip install -r requirements.txt` into the system Python 3.11 environment.
- **Rationale:** Eliminates environment activation friction during live demos and adheres strictly to project constraints.
- **Consequences:** `requirements.txt` must pin clean, compatible versions for Python 3.11.

## ADR-007: Flat Project Structure & Single-Command Static Serving
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Presenting the platform to senior leadership is much smoother with one terminal command instead of juggling separate backend and frontend processes.
- **Decision:** Maintain a flat `backend/` + `frontend/` structure directly inside the project root, support Vite `/api` proxying on `:5173` in development, and automatically mount `frontend/dist` at `/` in `backend/main.py` (after `/api/*` routes) whenever the build folder exists.
- **Rationale:** Developers get hot reload in Dev Mode, and demonstrators get a single-command `uvicorn` experience on `http://127.0.0.1:8000`.
- **Consequences:** Must ensure `frontend/dist` mount is registered after all `/api/*` routes so SPA fallback never intercepts API calls.

## ADR-008: Implementation Refinements During Build (Groq Schema Inlining & Safe Date Parsing)
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** During Phase 1–2 verification, two library-specific behaviors were observed: (1) `pd.to_datetime` parses plain integers such as `"1001"` as epoch nanoseconds, which would misclassify numeric IDs as datetimes; (2) Groq's Strict JSON Schema validation (`strict: True`) rejects `$ref` with sibling keywords or unsupported numeric bounds (`minimum`/`maximum`), and `google-genai`'s `HttpOptions.timeout` expects milliseconds rather than seconds.
- **Decision:** (1) Guard `parse_datetime_series()` in `backend/profiler.py` so string values require date hints (`-`, `/`, `:`, or month names) before datetime parsing; (2) recursively inline `$defs`/`$ref` and strip `minimum`/`maximum`/`default`/`title` in `build_groq_strict_schema()` while setting `additionalProperties: False` and listing all properties in `required`; (3) pass `LLM_TIMEOUT_SECONDS * 1000` to `types.HttpOptions(timeout=...)`.
- **Rationale:** Prevents false-positive type inference and eliminates HTTP 400 schema validation errors across both Gemini and Groq SDKs.
- **Consequences:** Both live providers validate cleanly against `BlueprintLLMOutput` without custom text parsing workarounds.

## ADR-009: Wizard UX Refinements — Approach A Sliding Context, Profile Graph & Vitest Harness
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Executive demo feedback called for lower cognitive load across Steps 1–3: replacing the dense column profile table with a graph, hiding raw preview rows and validation rule checkboxes until expanded, showing context questions one-at-a-time with immediate red/green required-field cues, defaulting primary key to full-row deduplication, and preventing forward step skipping.
- **Decision:** (1) Render an intrinsic Horizontal Grouped Bar Chart (`Missing %` and `Unique %`, `0–100%`) in `UploadStep.tsx` without adding heavy external charting bundles; (2) implement Approach A single-panel sliding questions (`0..4`) with red/green card outline in `ContextStep.tsx`; (3) add a dedicated `frontend/vitest.config.ts` (decoupled from `vite.config.ts`) + React Testing Library + `jsdom` for TDD verification; (4) track `maxReachedStep` and `isBusy` in `App.tsx` with `primary_key_column: null` default.
- **Rationale:** Keeps the frontend bundle fast (~204 kB JS), guarantees horizontal label readability for wide datasets, prevents stale async step races, and preserves clean separation between Vite build config and Vitest test config.
- **Consequences:** Automated unit/integration coverage now guards all 4 wizard steps (`npm test`) alongside `npm run build` and `backend/verify_backend.py`.

## ADR-010: Viewport Scroll Reset & Optional Custom "Other" Domain Relevance Guardrail
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Users navigating from the bottom of a long step stayed scrolled down on the next step, and users selecting `"Other"` under Business Domain needed an optional way to describe niche domains without blocking submission or allowing irrelevant/prompt-like free text to corrupt AI blueprint weights.
- **Decision:** (1) Trigger `window.scrollTo(0, 0)` on `step` changes in `App.tsx`; (2) add optional `custom_business_domain: Optional[str] = None` (`max_length=200`) to `ContextQuestionnaire` instead of encoding `"Other: ..."` into `business_domain`, keeping `"Other"` optional in UI validation and clearing it when switching to preset domains; (3) instruct the LLM in `SYSTEM_PROMPT` to treat `custom_business_domain` as untrusted metadata (using it only when relevant, otherwise ignoring it and relying on `business_purpose` + schema inference or keeping `"Other"`).
- **Rationale:** Preserves backward compatibility with existing questionnaires and SQLite records, cleanly separates dropdown identity from user free text, and protects blueprint planning from off-topic or adversarial inputs.
- **Consequences:** All existing API payloads remain valid; frontend and backend test suites pin whitespace normalization, scroll reset, and prompt guardrail phrasing.

## ADR-011: Interactive Sheet Selector vs. Auto-Merging Multi-Sheet Workbooks
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Enterprise Excel workbooks like `datasets/Data Sample.xlsx` contain multiple heterogeneous sheets (9 distinct SAP exports, operational trackers, and master tables with different schemas from 12 to 194 columns) rather than homogeneous monthly splits of one table.
- **Decision:** Keep `.xlsx` upload defaulting to the first non-empty worksheet, return `available_sheets` metadata (`name`, `row_count`, `col_count`, `is_empty`), expose an interactive **Workbook Sheet Selector** backed by `POST /api/datasets/{dataset_id}/select-sheet` when `available_sheets.length > 1`, persist `selected_sheet` + `available_sheets_json` in SQLite (with idempotent `PRAGMA table_info` + `ALTER TABLE` startup migration), and reset downstream wizard steps (`2–4`) whenever a sheet is switched.
- **Rationale:** Auto-merging unrelated sheets produces meaningless sparse tables and mixes distinct business contexts, whereas interactive sheet selection lets analysts inspect and score any worksheet cleanly while preserving single-sheet simplicity.
- **Consequences:** `scoring.py` and `main.py` always load `dataset.selected_sheet` from SQLite; existing `data_quality.db` files migrate cleanly without deletion.

## ADR-012: Unicode `\xa0` Missing-Value Normalization & Non-Blocking Header-Shift Detection
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Live inspection of `Data Sample.xlsx` revealed two real-world anomalies: (1) `Water Connection` remark/hold columns store `'\xa0'` (non-breaking space) in blank cells, and (2) SAP/MIS sheets (`ZMM_PRPO_DATA`, `CEPC`, `ACDOCA`, `Complaint Req`, `Dept Master`, `Zone Master`) include a sequential `1..N` row-index column under the first header alongside a trailing `Unnamed_*` column, shifting headers by 1 position.
- **Decision:** (1) Normalize Unicode whitespace (`\u00a0`, `\u200b`, `\ufeff`, `\u3000`, etc.) across `profiler.py`, `scoring.py`, and `UploadStep.tsx` preview display so blank `\xa0` cells count as missing/null; (2) emit a non-blocking plain-English warning in `warnings` when a sheet has trailing `Unnamed_*` column(s) AND a non-index-named first column containing `1..N` sequential integers, without silently mutating user column headers.
- **Rationale:** Silently shifting headers would break user trust and cause unexpected column mismatches during demos; surfacing a clear warning informs reviewers while keeping deterministic profiling faithful to the file.
- **Consequences:** Blank `\xa0` remark columns report `100.0%` missing accurately, and shifted SAP exports warn users cleanly without false positives on `Sl No.` sheets (`Water Connection`).

## ADR-013: Two-Tier Playwright E2E Strategy & Groq Token Budget Hardening
- **Date:** 2026-12-11
- **Status:** Accepted
- **Context:** Running real Gemini/Groq API calls across all 9 sheets sequentially risks API rate limits and takes several minutes, while pure mock testing misses live LLM schema behavior. During live Playwright testing on `Power Connection` (39 columns), Groq's reasoning model hit a `max_completion_tokens` truncation error when Gemini returned a transient `503`.
- **Decision:** (1) Split Playwright E2E coverage into **Suite A** (all 9 sheets tested live against FastAPI `/upload`, `/select-sheet`, `/score` using a DB-backed `/blueprint` route helper), **Suite B** (unmocked live AI + deterministic scoring on `Power Connection`, `Water Connection`, and `Observations`), and **Suite C** (UX, stepper locks, scroll reset, error recovery, and `1440x900`/`1280x720` screenshots); (2) set `max_completion_tokens=4096` in `GroqProvider.generate()` and limit `SYSTEM_PROMPT` to at most 12 concise rules.
- **Rationale:** Verifies every sheet deterministically while proving live AI blueprint planning and fixing real-world wide-schema token truncation in Groq fallback.
- **Consequences:** `npm run test:e2e` validates the compiled Single-Command Demo app (`uvicorn backend.main:app` on `:8000`) end-to-end with zero console/page/HTTP errors.

## ADR-022 — Canonical input and cleaned formats

Accepted 2026-12-18. Bind the seven readers and selected sheet to verified bytes. Preserve CSV and XLSX writers. Convert XLS to XLSX and flat TXT, JSON, XML and Parquet tables to CSV. Export retains scored values and order without promising original formatting or structure.

## ADR-023 — Local descriptive analytics

Accepted 2026-12-18. Keep float64 summaries and banded missing counts in versioned local snapshots. Outlier candidates have no effect on scoring, findings or cleaning. ADR-014's explicit provider allowlist is unchanged.

## ADR-024 — Reviewed revisions and reusable approvals

Accepted 2026-12-18. Validate analyst rules in immutable children. Fingerprint approved definitions, lineage, reader and reference time. Derive independent immutable template versions from approved originals. Reuse requires exact operands, acknowledgement of type changes and fresh approval. Saved answers including notes survive dataset deletion.

## ADR-025 — Saved reports and comparable series

Accepted 2026-12-18. Project saved evidence into three offline report formats. Keep cleaned replay separate. Query indexed summaries by source, schema or template, separate populations and break lines at unknown or different configurations. Missing historical measurements stay unavailable.
