# Product Requirements — DataQ

The v1 scope below is historical. The [v2 plan](v2_implementation_plan.md) supersedes the format, analytics, rules, templates, reports and history deferrals. See [verification status](v2_progress.md).

## 1. Locked MVP v1 Scope

### 1.1 File Upload & Automated Profiling
- Offer two offline samples, **Sales orders** and **Product inventory**, using the standard upload and profile path.
- Accept `.csv` and `.xlsx` files up to **50 MiB** (`MAX_UPLOAD_MB=50`, 52,428,800 bytes). Reject empty or header-only tables. Limit expanded XLSX members to 512 MiB.
- Reject unsupported extensions with HTTP `400` and oversized files with HTTP `413`.
- CSV encoding fallback chain: `utf-8-sig` -> `utf-8` -> `latin-1`.
- Excel workbook handling: inspect all worksheets via OpenPyXL/Pandas (`name`, `row_count`, `col_count`, `is_empty`), default to the **first non-empty worksheet**, and expose an interactive **Workbook Sheet Selector** (`POST /api/datasets/{dataset_id}/select-sheet`) when multiple sheets are present.
- Unicode & header-shift hardening: normalize `\xa0` (`\u00a0`) and other Unicode whitespace as missing/null across profiling and scoring, and emit non-blocking structural `warnings` when 1-column header shifts are detected (e.g., SAP/MIS exports with sequential row index `1..N` + trailing `Unnamed_*` column).
- Clean column headers (strip leading/trailing whitespace; gracefully name unnamed columns such as `Unnamed_1`).
- Generate JSON-safe 10-row preview (collapsed by default in UI) and per-column profile metadata (`name`, `inferred_type`, `null_count`, `null_percentage`, `unique_count`, `unique_percentage`, `min_value`, `max_value`), displayed visually as a bounded scrollable bar chart (safe for 194+ column wide sheets).

### 1.2 Context Questionnaire (5 Questions)
1. **Business Domain & Purpose:** Preset domain dropdown (`Financial Reporting`, `Supply Chain / Inventory`, `Manufacturing / Operations`, `HR / Payroll`, `Sales / CRM`, `ML / Analytics Training`, `Other`) + short purpose description.
2. **Primary Key / Unique Identifier Column:** Optional column selector (or `None — check full-row duplicates`).
3. **Date / Timestamp Column (Timeliness):** Optional column selector prioritizing detected datetime columns (or `None`).
4. **Expected Data Freshness:** `1_day`, `7_days`, `30_days`, `90_days`, or `historical` (automatically defaults to `historical` if no date column is selected).
5. **Critical Columns or Business Rules (Optional):** Free-text user guidance for AI blueprint planning.

### 1.3 Privacy-Safe AI Blueprint Planning
- Cloud mode sends only row and column counts, column name, inferred type, null count and percentage, distinct count and percentage, and the five answers. File and sheet names, min/max, preview, overall missing rate and raw cells stay local.
- Offer explicit local planning and route common sensitive input patterns to the local baseline. The offline baseline is deterministic and uses no model.
- Primary provider: Google Gemini (`gemini-4-hydrogen` via `google-genai`).
- Automatic fallback: Groq (`openai/gpt-oss-120b` via `groq` Strict JSON Schema) if Gemini key is absent or Gemini errors/times out.
- Offline resilience: Graceful `default_fallback` blueprint if both external providers fail or are unconfigured.
- Output includes: 6 dimension weights summing to `100.0`, `overall_strategy`, 6 `dimension_rationales`, and typed `suggested_rules` (`validity_checks`, `consistency_rules`, `accuracy_rules`), filtered deterministically to eliminate hallucinated columns or invalid rules.

### 1.4 Human-in-the-Loop Blueprint Review
- Identify the planner as `Gemini`, `Fallback: Groq`, `Local baseline` or `Local fallback`. Include a fallback reason when applicable.
- Allow user adjustment of all 6 dimension weights via sliders/numeric inputs with live sum validation and one-click `Normalize to 100%`.
- Allow toggling individual suggested validity, consistency, and accuracy rules on/off.

### 1.5 Deterministic 6-Dimension Scoring & Executive Dashboard
- Execute pure Python/Pandas scoring across:
  1. **Completeness**
  2. **Uniqueness**
  3. **Validity**
  4. **Timeliness**
  5. **Consistency**
  6. **Accuracy**
- Re-normalize weights cleanly when any dimension is `not_applicable` (`N/A`).
- Display the overall score (0–100), its rating (`Excellent`, `Good`, `Needs Attention`, `Critical`) and six expandable rows with scores, effective weights and issue counts. Provide searchable, filterable column diagnostics.
- Persist datasets, blueprints and quality runs in SQLite. Bind approvals to file digest, sheet, questionnaire, rules, weights, scoring version and UTC time. Preserve older reports.
- Block stale plans, unapproved rule replacements and altered input files. Show saved settings, provisional warnings and the number of evaluated dimensions. Separate demo and test storage from analyst history.

### 1.6 Release evidence
The [acceptance record](e2e_test_report.md) covers local and live planners, all nine sheets, controlled defects, size boundaries, browser behaviour, fallback, upgrades and clean installation. See [handover](handover.md) for startup and retention.

### 1.7 Post-score cleaning extension
- Show **Review fixes** on the dashboard when the score has eligible findings. Link it to **Clean a copy** with affected row counts and no preselected fixes. Offer all eligible fixes or a subset. Let the analyst remove incomplete rows or individual incomplete columns and filter duplicate records and failed checks.
- Preserve the original file, worksheet selection, blueprint and score. Run cleaning and rescoring locally using the approved context, rules, configured weights and UTC reference time. Reject empty results.
- Show the new score, the change in points, actual removals, excluded checks and updated diagnostics. Save a linked run for each successful selection.
- Download the retained table as CSV or XLSX using the original filename with `_cleaned` inserted before its extension. A workbook export contains only the scored worksheet’s values.

---

## 2. Explicit Deferred Post-MVP Roadmap
The following capabilities are **intentionally out of scope** for MVP v1 and must NOT be implemented prematurely:

1. **Local Privacy Mode (Ollama):**
   - Implement `OllamaProvider` subclassing `LLMProvider` in `backend/llm_service.py`.
   - Target model: `qwen3:4b` (~2.5 GB, text-only, `options={"num_ctx": 4096}`) tuned for the target laptop's RTX 3050 4 GB VRAM budget.
   - Enables 100% air-gapped blueprint generation with zero external API calls.
2. **Statistical Profiling & Outlier Engine:**
   - Mean, median, mode, standard deviation, variance, quantiles/percentiles, skewness, kurtosis, and Z-score / IQR outlier detection.
3. **Visual Analytics & Executive Export:**
   - Interactive Plotly missing-value heatmaps, box plots, distribution histograms, and downloadable PDF / HTML / Excel executive quality reports.
4. **Rule-Based Validation Studio & Reusable Templates:**
   - Persist, version, and reapply approved scoring blueprints across recurring daily/weekly/monthly file drops to eliminate weight drift across runs.
5. **Enterprise Connectors & Historical Trends:**
   - Direct connectors for PostgreSQL, MySQL, Oracle, SAP, SharePoint, and Cloud Object Storage (S3/Azure Blob/GCS), plus multi-run longitudinal quality trend dashboards.
