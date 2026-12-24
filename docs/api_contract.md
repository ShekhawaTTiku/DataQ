# HTTP API for DataQ v2.0.0

The default base URL is `http://127.0.0.1:8000`. The running server exposes [interactive API documentation](http://127.0.0.1:8000/docs) and [OpenAPI JSON](http://127.0.0.1:8000/openapi.json). Successful operations return HTTP 200 and JSON except downloads. The upload uses multipart form data. Other POST bodies are JSON.

## Health

`GET /api/health` returns `status`, `gemini_configured`, `gemini_model`, `groq_configured`, `groq_model` and `offline_ai_enabled` (Boolean, defaults to `false`). Configuration flags only check for a non-placeholder key or server toggle. This request makes no provider or Ollama calls.

## Upload and worksheet selection

- `POST /api/datasets/upload` accepts one file under the field `file`. Accepted extensions are CSV, XLSX, XLS, TXT, JSON, XML and Parquet. The default and maximum size is 52,428,800 bytes. For Excel the first nonempty worksheet is selected.
- `POST /api/datasets/{dataset_id}/select-sheet` accepts a `sheet_name` string containing the exact worksheet name. It re-profiles the selected sheet and keeps the same dataset ID. Only Excel supports this call.

Both return `DatasetUploadResponse`. It contains `dataset_id`, `filename`, `sheet_name`, `selected_sheet`, `available_sheets`, `warnings`, `row_count`, `col_count`, `overall_null_percentage`, `columns` and up to ten `preview_rows`. The sheet fields are null and the sheet list empty for CSV. A sheet entry includes name, row_count, col_count and is_empty. A column includes name, inferred_type, null_count, null_percentage, unique_count, unique_percentage, min_value and max_value. The preview and extrema stay local.

## Plan a blueprint

`POST /api/datasets/{dataset_id}/blueprint?use_cloud=false` always uses the local baseline. The query parameter defaults to true for API clients. When enabled, the server attempts Gemini, Groq and the baseline in order, subject to the privacy filter. Review headers and answers before allowing cloud requests.

For the clean demo file this is a complete request.

```json
{
  "business_domain": "Other",
  "custom_business_domain": "Order fulfilment",
  "business_purpose": "Check order tracking",
  "primary_key_column": "id",
  "date_column": "ordered",
  "freshness": "historical",
  "critical_rules_notes": null
}
```

Domain and purpose are required, with maximum lengths of 120 and 1,000. Custom domain is optional up to 200 characters and used only with Other. Optional notes allow 2,000. Blank optional strings normalize to null. Key and date must refer to this profile. Supported freshness values are `1_day`, `7_days`, `30_days`, `90_days` and `historical`. Omitting a date forces historical. Unknown questionnaire fields are rejected.

The response includes `blueprint_id`, `dataset_id`, `provider_used`, `model_used`, `fallback_triggered`, `fallback_reason`, `weights`, `overall_strategy`, `dimension_rationales` and `suggested_rules`. Provider values are `gemini`, `groq` and `default_fallback`. An explicit local plan uses `default_fallback` with `fallback_triggered = false`. An automatic switch records a reason. The weights object has exactly the six named dimensions. See [typed models](../backend/schemas.py).

## Score and retrieve

`POST /api/datasets/{dataset_id}/score` takes four fields. Copy `blueprint_id` from planning, supply the same `questionnaire`, copy or edit `weights`, and copy `suggested_rules` into `rules`. The weights must each be between 0 and 100 and total 100. Keep the three rule lists in full and in their original order. Only the `enabled` flags are editable.

- `validity_checks` use id, enabled, column, expected_format and description.
- `consistency_rules` use id, enabled, left_col, operator, right_col and description.
- `accuracy_rules` use id, enabled, column, rule_type, min_val, max_val, allowed_values and description.

Each submission creates a new run. `GET /api/datasets/{dataset_id}/runs/{run_id}` retrieves its stored result without scoring again. Both return the following data.

| Fields | Meaning |
|---|---|
| `run_id`, `dataset_id`, `blueprint_id` | Identifiers needed for retrieval |
| `overall_score`, `health_status`, `created_at` | Numeric result, band and UTC instant |
| `provider_used`, `model_used` | Origin of the plan |
| `dimensions` | Six entries with dimension, status, score, configured_weight, effective_weight, summary, checked_count, failed_count and issues |
| `column_diagnostics` | Column name, inferred_type, null_percentage, unique_percentage, issue_count and issues |
| `approved_config` | Full score request plus selected_sheet, filename, file_sha256, reference_utc, scoring_version and warnings. Null on earlier legacy runs. |

A dimension status is `evaluated` or `not_applicable`. The latter carries a null score and zero effective weight. Each dimension issue has an optional column and a message. Each column diagnostic holds an array of message strings.

## Clean and download

Read `dimensions[].issues[].fix` on an original score. Each non-null suggestion has an opaque `id`, a `label`, `columns`, `affected_rows` and `can_remove_column`. The missing-key and missing-date warnings share the completeness finding. Old reports can lack suggestions. Score again to generate them.

`POST /api/datasets/{dataset_id}/runs/{run_id}/clean` takes a nonempty list of actions for the original score. Use `remove_rows` for affected records or `remove_column` for an eligible incomplete column. To apply all fixes, send one action per eligible finding, omitting filters on dropped columns. Use returned IDs from the same run. For example, these two actions apply to the local sample scored with `order_id` as key.

```json
{
  "actions": [
    { "id": "missing:1", "action": "remove_rows" },
    { "id": "duplicates", "action": "remove_rows" }
  ]
}
```

The response is a new `QualityReportResponse`. Its `approved_config.cleaning` includes `source_run_id`, `original_score`, `original_rows`, `original_columns`, `remaining_rows`, `remaining_columns`, `retained_rows_sha256`, `filename`, `changes` and `skipped_checks`. Each change includes its ID, action, label, actual rows removed and optional removed column. The approval’s top-level filename and SHA-256 still identify the source. Use the original run for another selection. No raw rows or client-provided rules enter the request.

`GET /api/datasets/{dataset_id}/runs/{cleaned_run_id}/download` returns an attachment named `<original-stem>_cleaned<extension>` with `Cache-Control: no-store`. CSV uses UTF-8 with BOM and XLSX contains the selected sheet's values. Retrieval of a saved cleaned run uses the same JSON endpoint as other runs. Download replays the selection against the verified original even if the current worksheet has changed.

Missing sources and mismatched dataset/run IDs return 404. Unverified approvals, changed files, cleaning a cleaned run, a stale sheet during cleaning or downloading an original run return 409. Unknown, conflicting, repeated or empty actions and selections leaving no populated data return 422.

## Complete offline example

Run this PowerShell example in the project root with a demo server running. It saves a new demo upload and report. It prints only the score and identifiers.

```powershell
$base = "http://127.0.0.1:8000/api/datasets"
$source = (Resolve-Path -LiteralPath "datasets\demo_orders.csv").Path
$profile = curl.exe --silent --show-error --fail --form "file=@$source" "$base/upload" | ConvertFrom-Json
$root = "$base/$($profile.dataset_id)"
$answers = @{business_domain="Other"; business_purpose="Check order tracking"; primary_key_column="id"}
$plan = Invoke-RestMethod -Uri "$root/blueprint?use_cloud=false" -Method Post -ContentType "application/json" -Body ($answers | ConvertTo-Json)
$approval = @{
    blueprint_id = $plan.blueprint_id
    weights = $plan.weights
    rules = $plan.suggested_rules
    questionnaire = $answers
}
$run = Invoke-RestMethod -Uri "$root/score" -Method Post -ContentType "application/json" -Body ($approval | ConvertTo-Json -Depth 12)
Invoke-RestMethod -Uri "$root/runs/$($run.run_id)" | Select-Object run_id, dataset_id, overall_score
```

## Errors

HTTP errors contain a `detail` string or validation list. Avoid logging entire validation bodies because invalid inputs can include questionnaire text.

| HTTP | Recovery |
|---:|---|
| 400 | Supply a readable, populated supported table. Check quoting, header-only input, encrypted workbooks or an empty worksheet. |
| 404 | Check dataset, worksheet, blueprint, run and file existence. Re-upload if the stored source is unavailable. |
| 409 | Refresh a stale profile, upload the original again or generate a new blueprint after a context or worksheet change. |
| 413 | Reduce the file or split the workbook. Expanded XLSX content over 512 MiB is rejected. |
| 422 | Correct invalid input, field names, total weight or altered rule definitions. |

## Local v2 operations

Let D be /api/datasets/{dataset_id} and R be D/runs/{run_id}. The [wire contract and statistical definitions](v2_implementation_plan.md#5-api-rule-approval-and-privacy) describe the response fields. Scoring stays at 1.0.1. Upload and sheet selection add profile_id, schema_hash, reader and analytics_available. Send expected_profile_id when selecting or planning. Cleaned XLS becomes XLSX and new non-workbook formats become CSV.

| Route | Input and result |
|---|---|
| GET D/analytics or R/analytics | Current requires profile_id. Both page by offset and limit 1–64, default 16. Legacy absence returns 409. |
| POST D/blueprints/{blueprint_id}/revisions | Send profile_id, questionnaire, weights, one switch per immutable rule and up to 100 custom drafts. Review the returned child before using the unchanged score request. |
| POST /api/templates or /api/templates/{id}/versions | Send dataset_id and approved original run_id with name for creation or expected_version for append. Conflicts return 409. |
| GET /api/templates, /api/templates/{id}/versions, /api/templates/{id}/versions/{version} | Latest versions with optional q, version history or one detail. Lists take cursor and limit up to 100. |
| DELETE /api/templates/{id}?expected_version=N | Delete all versions only when the latest version matches and no blueprints or runs reference the template. |
| POST D/template-match or D/apply-template | Send profile_id, template_id, version. Apply adds questionnaire and acknowledge_type_changes. Missing operands block local reuse. |
| GET R/report | Required format pdf, html or xlsx. Uses saved evidence only. GET R/download still requires verified cleaned replay. |
| GET /api/runs | Filter q, sheet, dataset_id, kind, health_status, template_id and version. Newest first, limit 1–100. |
| GET /api/trends | group_by source, schema or template and corresponding group_key. Optional template version, kind original or cleaned. Oldest first, limit 1–250. |

Both history queries accept from_utc inclusive, to_utc exclusive and a filter-bound cursor. Continue with next_cursor until null. Analytics, rules, templates, reports and history remain local. Template notes survive source retention.

## Opt-in Offline AI (local Ollama)

Offline AI planning is **disabled by default**. To enable it on the server, set `OFFLINE_AI_ENABLED=true` in the server process environment (or `.env`) alongside an already running, cloud-disabled (`OLLAMA_NO_CLOUD=1`) local Ollama daemon at `http://127.0.0.1:11434` holding the pinned model `qwen3.5:4b-q4_K_M` (`d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`). `GET /api/health` reports `offline_ai_enabled: true` when configured, without probing Ollama; model readiness is verified only during an explicit offline planning request.

| Route | Contract |
|---|---|
| `POST /api/datasets/{dataset_id}/blueprint?mode=offline&use_cloud=false&expected_profile_id=<profile_id>` | Same `ContextQuestionnaire` JSON body. `use_cloud` may be omitted or `false`; `use_cloud=true`, unknown/blank/duplicate query params (including arbitrary `model`, `digest`, `url`, `base_url`, `ollama_url`, `provider` overrides), or missing/blank `expected_profile_id` return `422`. Disabled mode returns `409` (`offline_disabled`). Returns `BlueprintResponse` with `provider_used: "ollama"`, exact `model_used`, `fallback_triggered: false`, and typed `offline_review` (including `review_fingerprint`). No grade or run is created. |
| `POST /api/datasets/{dataset_id}/blueprints/{blueprint_id}/preview` | Strict `ScoreInput` body for offline drafts only (no query params). Re-runs `reverify_draft` against the verified source bytes and current weights/rule switches without model calls, writes, or scoring. Returns updated `OfflineReview` with a new canonical `review_fingerprint`. Preserves original `initial_draft`, `initial_corrections`, `excluded_rules`, and `omitted_rules`, and never silently replaces analyst weights. |
| `POST /api/datasets/{dataset_id}/score` | For `provider_used: "ollama"` drafts (including Rule Studio children), requires header `X-DataQ-Offline-Review: <64-hex review_fingerprint>`. Recomputes the fingerprint server-side and rejects missing, malformed, duplicate, or stale headers (`409 stale_review`) and unusable all-unavailable weights (`422 no_usable_weight`) without saving a run. Persists `evidence.offline_provenance` atomically inside `approval_hash`. Non-offline blueprints reject this header (`422`). |

`POST /api/datasets/{dataset_id}/blueprints/{blueprint_id}/revisions` preserves `provider_used: "ollama"`, `model_used`, and original `offline_meta` atomically (rolling back child rows on any review or source-verification failure), and returns the child blueprint with a fresh `offline_review` and fingerprint covering custom rules. Preview, approval scoring, verified cleaning, replay, saved templates, history, and PDF/HTML/XLSX exports operate without a running Ollama daemon. Template applications remain local `provider_used: "template"` plans without `offline_provenance`.

Offline safeguards enforced across endpoints:
- Allowed column names and questionnaire answers are checked for sensitive patterns before any provider traffic (`422 sensitive_input`).
- `source_binding` verifies the original file bytes, worksheet, reader settings (including CSV encoding), profile metadata, schema hash, warnings, and analytics snapshot on planning, preview, revisions, and approval (including fresh state before writes).
- Stored offline runs verify `approval_hash`, pinned provenance/settings, parent-child lineage, and schema integrity on retrieval and all three report exports (`pdf`, `html`, `xlsx`), using verified saved identity instead of mutable blueprint labels.
- Offline `/preview` and `/score` require explicit Boolean `enabled` switches on every rule; omitting `enabled` returns `422 invalid_request`.
- Request body limits accommodate legal Rule Studio payloads (`128 KiB` for `/blueprint`; `32 MiB` for `/preview`, `/revisions`, and `/score`). Legacy no-mode `use_cloud` Boolean inputs (including `use_cloud=n`) remain accepted, while `mode=offline` accepts only omitted or `false`.
- All four endpoints preserve typed OpenAPI `requestBody` schemas registered under `components.schemas` (with zero unresolved `#/$defs/` references) and query parameter schemas; `POST /api/datasets/{dataset_id}/score` documents optional header `X-DataQ-Offline-Review` (required for `provider_used: "ollama"` blueprints).

Errors return `{"detail": "<fixed safe message>", "code": "<machine code>"}` with no raw prompt, model reply, request body, or exception trace echoed: `404` missing resource, `409` disabled feature / stale profile / stale source / stale review / invalid approval / missing or changed pin, `422` invalid request / `sensitive_input` / preflight (`structure_warning`, `invalid_profile`, `budget_exceeded`, `no_usable_weight` on score), `502` unusable/exhausted model output (`invalid_response`, `no_usable_weight`, `draft_exhausted`), `503` `unavailable` / `busy` / `unsafe_runtime` / `service_failure` / `storage_busy`, `504` `timeout`.

### Synthetic PowerShell example

```powershell
$base = "http://127.0.0.1:8000/api"
$source = (Resolve-Path -LiteralPath "frontend\src\inventory.csv").Path
$profile = curl.exe --silent --show-error --fail --form "file=@$source" "$base/datasets/upload" | ConvertFrom-Json
$root = "$base/datasets/$($profile.dataset_id)"
$answers = @{
    business_domain = "Supply Chain / Inventory"
    business_purpose = "Audit inventory records."
    primary_key_column = "sku"
    date_column = $null
    freshness = "historical"
    critical_rules_notes = "Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level."
}
$bp = Invoke-RestMethod -Uri "$root/blueprint?mode=offline&use_cloud=false&expected_profile_id=$($profile.profile_id)" -Method Post -ContentType "application/json" -Body ($answers | ConvertTo-Json)
$approval = @{
    blueprint_id = $bp.blueprint_id
    weights = $bp.weights
    rules = $bp.suggested_rules
    questionnaire = $answers
}
# After inspecting $bp.offline_review (or calling .../blueprints/$($bp.blueprint_id)/preview after edits):
$run = Invoke-RestMethod -Uri "$root/score" -Method Post -ContentType "application/json" -Headers @{ "X-DataQ-Offline-Review" = $bp.offline_review.review_fingerprint } -Body ($approval | ConvertTo-Json -Depth 12)
Invoke-RestMethod -Uri "$root/runs/$($run.run_id)/report?format=html" -OutFile "inventory_report.html"
```

See [docs/v3_ollama_demo.md](v3_ollama_demo.md) for reproduction steps, failure recovery, recorded live observations, and open verification gaps.
