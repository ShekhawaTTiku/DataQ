# DataQ v3 Opt-In Offline AI Demonstration (Pinned Qwen3.5)

25 December 2026. Task `20261224-181915-cbe1f7` (round 3, base `494291a`, preserving all 12 baseline dirty paths including approved Wave 1D). Documents the opt-in single-model local Ollama integration, Round 2 and Round 3 security/integrity hardening, API and UI review workflow, recorded Round 1, Round 2, investigation, and verified Round 3 live demonstration observations on `frontend/src/inventory.csv`, GPU/CUDA evidence, recovery procedures, and open verification gaps.

**Not a release-readiness claim.** Deferred items remain out of scope: Wave 1E wide-sheet optimization, Wave 1F tuning, worked examples, second-model support, model picker, comparative benchmarking, GCP, and SQL Server.

## Opt-in and pinned identity

- **Server toggle**: `OFFLINE_AI_ENABLED` in `backend/config.py` defaults to `false`. When absent or `false`, `GET /api/health` reports `offline_ai_enabled: false`, the UI hides the Offline AI radio option, and `POST .../blueprint?mode=offline...` fails closed with `409 offline_disabled`.
- **No background probing**: importing the backend, starting FastAPI, calling `/api/health`, uploading datasets, switching sheets, and calling baseline/cloud/template planning routes never contact Ollama.
- **UI default unchanged**: even when `OFFLINE_AI_ENABLED=true`, the Context step starts on **Plan on this computer** (deterministic baseline). The analyst must explicitly opt in to **Plan offline with local Qwen3.5**. The UI clearly states that server capability means configured, not verified ready — Ollama readiness is checked only when generating a draft.
- **Fixed pinned identity** (server-side only, never client-configurable):
  - Endpoint: `http://127.0.0.1:11434` (`trust_env=False`, `follow_redirects=False`, `retries=0`, no proxies)
  - Model name: `qwen3.5:4b-q4_K_M`
  - Full SHA-256 digest: `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`
  - Prompt / catalogue / evidence / review versions: `offline-1c-v1` (optional `offline-1d-correction-v1` on at most one retry), `rule-catalogue-v1`, `offline-evidence-v1`, `offline-review-v1`
  - Runtime settings: `num_ctx=4096`, `num_predict=1400`, `temperature=0`, `seed=42`, `keep_alive="5m"`, `stream=false`, `think=false`
- **Verified shared CUDA runtime settings**: `OLLAMA_FLASH_ATTENTION=false` (`llama_context: flash_attn = disabled`), `OLLAMA_KV_CACHE_TYPE=f16`, `OLLAMA_NO_CLOUD=true`, `OLLAMA_HOST=http://127.0.0.1:11434`, partial CUDA offload on `NVIDIA GeForce RTX 3050 Laptop GPU` (4096 MiB VRAM, driver `621.24`).
- **No cloud fallback and no benchmark imports**: `backend/ollama_demo.py` constructs `OllamaProvider(LocalModel(...))` directly and calls `backend.ollama_planner.plan_offline`. Offline failures never fall back to Gemini, Groq, another local model, or the baseline silently.

## Data boundary and approval workflow

1. **Preflight and secret guard before traffic**: `validate_profile_shape` validates stored profile JSON structure, required keys, and exact `str` column names/`inferred_type` values before any column lookup on planning, preview, revision, and offline approval (`409 stale_profile`). Full profile, ordered column types, statistics, warnings, `schema_hash`, reader sheet, and analytics snapshots are verified against the loaded DataFrame before inference. Allowed column names and questionnaire answers are checked with the existing sensitive-text guard before any provider traffic (`422 sensitive_input`). Structural warnings, invalid profiles, and oversized packets (`>1,544` UTF-8 user bytes) stop with `422` before any Ollama request.
2. **Aggregate-only local packet**: sends table dimensions, column names, inferred types, null/unique counts, bounded prefix aggregates (`<=4,096` rows, optional verified full-column IQR outlier count), and questionnaire answers. Never sends raw rows, cell values, previews, extrema, filenames, worksheet names, or cloud requests.
3. **Database connection release and source binding**: transactions are committed and the pooled session closed before file reads and Ollama I/O. `source_binding` hashes the dataset ID, file SHA-256, selected sheet, reader spec (including CSV encoding), profile ID, schema hash, row/column counts, overall null percentage, column stats, warnings, and analytics hash, and is persisted inside `offline_meta`. Planning, preview, revisions, and approval re-verify `source_binding` and fresh DB state before writes (catching races and A–B–A sheet switches).
4. **Review before scoring**: `POST .../blueprint?mode=offline...` stores `Blueprint` (`provider_used="ollama"`, `fallback_triggered=false`) and `offline_meta` inside `Blueprint.rationale_json` with no schema changes, no grade, and no run row. The review panel separates **Current configured weights (analyst choice)** from **Initial raw proposed weights** and **Initial normalized weights**, hides outdated previews, automatic-check status, coverage, redistribution, and unresolved issues whenever the review is dirty, pending, invalidated, or failed, and validates offline identity/pin/settings/fingerprint **plus** four-field `approved_config` agreement (`blueprint_id`, `weights`, `rules`, `questionnaire`) on the client before accepting plans, revisions, previews, or scores.
5. **Re-preview, Rule Studio, and atomicity**: `POST .../blueprints/{blueprint_id}/preview` re-runs `reverify_draft` read-only with strict `ScoreInput` (explicit Boolean `enabled` switches required; `32 MiB` body limit supporting legal Rule Studio ranges) and returns a fresh canonical `review_fingerprint`. Rule Studio revisions defer `db.commit()` until `offline_review`, typed response, and fresh source SHA-256 verification succeed, rolling back every failure cleanly.
6. **Explicit approval and integrity**: scoring requires explicit confirmation and `X-DataQ-Offline-Review: <64-hex fingerprint>`. Python (`backend/scoring.py`) remains authoritative. Changing offline context, mode, or template clears prior offline reports even if values later revert.
7. **Provenance, retrieval, OpenAPI, and exports**: `evidence.offline_provenance` is included in `_approval_hash` when present (omitted when absent so legacy v2 hashes remain unchanged). `GET .../runs/{id}` and PDF/HTML/XLSX exports validate offline approval integrity, pin settings, parent-child lineage, original schema hash, and cleaned-run parity, always emitting verified saved identity rather than mutable blueprint labels. Request models (`ContextQuestionnaire`, `ScoreInput`, `Revision`) are registered under `components.schemas` with root-resolvable `#/components/schemas/...` references, and `POST /api/datasets/{dataset_id}/score` documents the optional `X-DataQ-Offline-Review` header parameter. Saved runs, history, cleaning replay, templates (local, without `offline_provenance`), and exports work with `OFFLINE_AI_ENABLED=false` and Ollama stopped. HTML and PDF escape markup as inert text; XLSX marks strings `data_type="s"` and prefixes spreadsheet formula triggers with `'`.

## Feature-off and failure recovery

- **Feature off** (`OFFLINE_AI_ENABLED=false` or absent): default local baseline, cloud (if keys set), and templates behave unchanged. No Offline AI radio option appears. Legacy no-mode `use_cloud` Boolean inputs (including `use_cloud=n`) remain accepted.
- **On error** (context or review step): DataQ shows a fixed safe message and code with zero raw prompt, reply, request text, or exception trace, and never switches providers silently. Protected planner/provider sanitized internal-call and unsuccessful-service failures map to generic actionable `503 service_failure` without inspecting raw errors or claiming a specific cause. Genuine unusable drafts remain `502` and timeouts remain `504`.
- **Common status codes**: `409 offline_disabled`, `409 model_unavailable`, `409 model_changed`, `409 stale_profile`, `409 stale_source`, `409 stale_review`, `409 invalid_approval`, `409 pin_mismatch`, `422 invalid_request`, `422 sensitive_input`, `422 structure_warning`, `422 invalid_profile`, `422 budget_exceeded`, `422 no_usable_weight` (score), `502 invalid_response` / `no_usable_weight` / `draft_exhausted`, `503 unavailable` / `busy` / `unsafe_runtime` / `service_failure` / `storage_busy`, `504 timeout`.

## Local reproduction

Build first, then run the dedicated live test with `OFFLINE_AI_ENABLED=true` and `DQ_OLLAMA_DEMO=1` scoped only to that child process (leaving `DQ_LIVE` and `DG_V1_FIXTURE_DIR` unset, cloud keys blanked by `frontend/playwright.config.ts`, `retries=0`, isolated temp DB/uploads on `127.0.0.1:18761`, real Chrome, no server reuse, and an already running cloud-disabled CUDA local Ollama daemon with the pinned model):

```powershell
npm --prefix frontend run build
$env:OFFLINE_AI_ENABLED = "true"
$env:DQ_OLLAMA_DEMO = "1"
try {
  npm --prefix frontend run test:e2e -- tests/offline-demo.spec.ts
} finally {
  Remove-Item Env:OFFLINE_AI_ENABLED, Env:DQ_OLLAMA_DEMO -ErrorAction SilentlyContinue
}
```

## Recorded live demonstration observations (`frontend/src/inventory.csv`)

Fixture: unchanged `frontend/src/inventory.csv` (12 rows, 6 columns). Inputs: `Supply Chain / Inventory`, purpose `"Audit inventory records."`, primary key `sku`, no date column (`historical`), notes `"Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level."`

### Round 1 outcomes (preserved verbatim)

1. **First live Playwright run** (`task-212`, cold model state): returned `502 invalid_response` after `16.5s`. Follow-up read-only metadata probe passed `/api/status`, `/api/tags`, and `/api/show`. Identical offline packet check produced `1,397` UTF-8 bytes with zero warnings. **The cause and exact failure point of this initial `16.5s` `502` remain UNKNOWN.**
2. **Single sanitized diagnostic `plan_offline` invocation** (`task-223`, unchanged Round 1 code): HTTP `200` on `/api/status`, `/api/tags`, `/api/show`, `/api/chat` (`41.61s`, `done=true`, `done_reason="stop"`, `prompt_eval_count=1165`, `eval_count=474`, `content_len=1913`), and post-chat `/api/tags`. Result: `accepted_with_corrections`, `retries=0`, total `42.39s`.
3. **Final Round 1 E2E live Playwright run** (`task-229`, unchanged Round 1 code, fresh isolated DB/uploads on `127.0.0.1:18761`, zero mocks): **PASS** (`38.5s` harness, `33.0s` test, `30,451 ms` planning request, `30.344s` attempt 1, `retry_count=0`, `prompt_eval_count=1165`, `eval_count=474`, `done=true`, `done_reason="stop"`, `final_status="accepted_with_corrections"`). 3/3 executable requirements covered (`units_in_stock` `non_negative`, `reorder_level` `non_negative`, `price` `positive`), `consistency_rules=[]`, `accuracy_rules=[]`, weights `completeness=33.33`, `uniqueness=22.22`, `validity=44.45`, review fingerprint `06d872194ac5cfda87b0947847896e0ce9cadf2eb3c6f562067577d9de350578`, score `100` (`Excellent`, `run_id=9f3740ec-839d-4af5-95f1-4a8c1a5a4bee`), HTML `156,435` B / PDF `17,294` B / XLSX `15,229` B (format/identity inspection was not yet present in Round 1), `0` non-loopback browser requests across `12` `/api/` calls.

### Round 2 outcome and subsequent investigation (preserved verbatim)

- **Single Round 2 live Playwright run** (`task-385`, `16.0s` test, `22s` harness, exit `1`): failed with `Offline blueprint returned HTTP 503 (code=service_failure)` before a draft appeared. No raw body was dumped and no retries or diagnostic inference calls were run in Round 2.
- **Investigation correlation (sanitized)**: the isolated Round 2 run window correlated to a single Ollama chat HTTP `500` during CUDA Flash Attention warm-up; the server logged shared object initialization failed and process exit `0xc0000409`. No separate DataQ request timestamp or deeper CUDA cause was established.
- **Prior cold-start draft-only evidence (not a live gate)**: after a user-approved restart with `OLLAMA_FLASH_ATTENTION=0` and `OLLAMA_KV_CACHE_TYPE=f16`, an isolated cold-start draft succeeded in `77.219s` with `14/33` CUDA layers, HTTP `200`, `3/3` executable coverage, and zero retries. (That standalone check was not repeated in Round 3.)

### Round 3 verified live gate outcome (single attempt, fresh build)

- **Read-only pre-live readiness** (non-inference): `GET /api/status` HTTP `200` (`{"cloud": {"disabled": true, "source": "env"}}`), `GET /api/tags` HTTP `200` (`MATCH_COUNT=1`, exact pinned name/digest, `remote_host=null`, `remote_model=null`), `GET /api/ps` HTTP `200` (`models=[]`, cold start), `server.log` startup config (`2026-12-25T03:13:07.473+05:30`, Ollama `0.40.25`): `OLLAMA_FLASH_ATTENTION=false`, `OLLAMA_KV_CACHE_TYPE=f16`, `OLLAMA_NO_CLOUD=true`, `OLLAMA_HOST=http://127.0.0.1:11434`. Pre-run `nvidia-smi`: `NVIDIA GeForce RTX 3050 Laptop GPU`, `4096 MiB` total, `632 MiB` used, driver `621.24`. (An earlier `03:19:51` log entry noted a GPU discovery watchdog timeout warning; no restart or preload was performed.)
- **Single live Playwright run** (`task-467`, `retries=0`, fresh build `2.57s`, `OFFLINE_AI_ENABLED=true`, `DQ_OLLAMA_DEMO=1`, `DQ_LIVE` and `DG_V1_FIXTURE_DIR` unset, isolated temp DB/uploads on `127.0.0.1:18761`, zero mocks): **PASS** (`54.1s` harness, `50.2s` test, exit `0`, `3` hermetic tests skipped by live mode).
- **Time window**: `2026-12-24T22:12:29.2413514Z` to `2026-12-24T22:13:24.3787099Z` (`2026-12-25T03:42:29.2468759+05:30` to `03:43:24.3787099+05:30`).
- **Model, attempts, and tokens**: `qwen3.5:4b-q4_K_M`, digest `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`, endpoint `http://127.0.0.1:11434`, `elapsed_ms=46337`, `used_attempt=1`, `retry_count=0`, `attempt_1=accepted` (`46.234s`, `prompt_eval_count=1165`, `eval_count=419`, `done=true`, `done_reason="stop"`, `raw_weight_sum=100`, `final_status="accepted_with_corrections"`).
- **Sanitized CUDA/runner evidence (matched strictly to run window)**:
  - `server.log` lines added after line `402` (`375` lines): `03:42:35` `GET /api/status` `200`, `GET /api/tags` `200`, `POST /api/show` `200`; `load_tensors: offloaded 14/33 layers to GPU`; `CUDA0 model buffer size = 1318.24 MiB`, `CUDA0 KV buffer size = 64.00 MiB`, `CUDA0 RS buffer size = 18.84 MiB`, `CUDA0 compute buffer size = 197.25 MiB`, `CUDA_Host model buffer size = 1694.51 MiB`; `llama_context: flash_attn = disabled`; `03:43:20` `POST /api/chat` `200` (`45.45s`); `03:43:21` `GET /api/tags` `200`.
  - Post-live read-only `GET /api/ps` (`03:43:33`): `qwen3.5:4b-q4_K_M` resident with exact digest, `size=8489397121`, `size_vram=6529702951`, `context_length=4096`.
  - Post-live `nvidia-smi`: `NVIDIA GeForce RTX 3050 Laptop GPU, 4096 MiB, 3843 MiB, 621.24`.
- **Pre-confirmation review (verified via shared `evaluateInventoryReview` and visible UI assertions BEFORE checking `#offline-review-confirm`)**:
  - Coverage: `3/3` executable requirements covered plus `req_1` (`unique_key` / `covered_builtin`) and `req_5` (`forbidden_comparison` / `unresolved_exception`).
  - Enabled explicit checks: `units_in_stock` (`non_negative`), `reorder_level` (`non_negative`), `price` (`positive`); `consistency_rules=[]`; `accuracy_rules=[]`; `excluded_rules=[]`; `omitted_rules=0`.
  - All 3 rule previews: `evaluated`, `12` checked, `0` failed, `0%` (`val_453b8607`, `val_0dbfdcf3`, `val_90baf696`).
  - Initial corrections: `weights_on_unavailable` (`consistency`) and `weight_adjusted` (`completeness`, `uniqueness`, `validity`, `consistency`).
  - Unresolved warning: `implicit_validity_displaced` (displaced numeric checks on `units_in_stock`, `reorder_level`, `price`).
  - Weights: `completeness=33.33`, `uniqueness=22.22`, `validity=44.45`, `consistency=0`, `accuracy=0`, `timeliness=0`.
  - Review fingerprint: `d0b25431b7e419d11ae5b6c5a35d18d390c2cafa83a5e56bbc1bdd9666a99471`.
  - `GET /api/runs` before confirmation returned `0` runs; **Run quality checks** disabled until explicit checkbox confirmation.
- **Approval, deterministic scoring, and history**: outgoing `X-DataQ-Offline-Review`, `blueprint_id`, `weights`, `rules`, and normalized `questionnaire` matched both reviewed selection and `approved_config`. Python deterministic score: **`100`** (`Excellent`, `run_id=26ec42b3-8481-4cdb-987d-f5ad773b5f75`). Reopened History displayed `provider_used="ollama"` and `Offline AI: qwen3.5:4b-q4_K_M`.
- **Downloaded report format and identity verification** (all HTTP `200`, parsed directly via `verifyHtmlReport`, `verifyPdfReport`, and `BytesIO`-based `verifyXlsxReport` with zero formulas):
  - HTML: `156,435` B (`inventory_26ec42b3-8481-4cdb-987d-f5ad773b5f75_quality_report.html`, `identity_verified=true`)
  - PDF: `17,294` B (`inventory_26ec42b3-8481-4cdb-987d-f5ad773b5f75_quality_report.pdf`, `identity_verified=true`)
  - XLSX: `15,226` B (`inventory_26ec42b3-8481-4cdb-987d-f5ad773b5f75_quality_report.xlsx`, `identity_verified=true`)
- **Browser network listener**: `0` non-loopback browser requests across `12` `/api/` calls.

## Network observations vs. open verification gaps

- **What WAS established**:
  - Round 3 live Playwright browser listener recorded `0` non-loopback browser requests across `12` `/api/` calls (matching Round 1's `0` across `12`).
  - Backend hermetic transport tests (`test_ollama_provider.py`, `test_ollama_demo_api.py`, `test_ollama_demo_approval.py`) enforce fixed `http://127.0.0.1:11434`, `trust_env=False`, `follow_redirects=False`, `retries=0`, no cloud SDK invocation, sensitive-metadata rejection before transport, and zero Ollama calls when disabled or on non-offline routes.
  - Real loopback Ollama CUDA inference succeeded in Round 3 (`task-467`, `46.234s`) with `GET /api/status` confirming `cloud.disabled=true` and `server.log` + `GET /api/ps` confirming `14/33` CUDA layers, `flash_attn = disabled`, `f16` KV cache, and `size_vram=6529702951`.
- **What remains OPEN / DEFERRED**:
  - **Physically disconnected end-to-end verification** (air-gapped / network-disabled machine test) has **not** been run.
  - **Independent OS- or machine-wide outbound-attempt monitoring** (packet capture / firewall egress audit covering Ollama and child processes) has **not** been run.
  - **Round 1 `16.5s` `502 invalid_response` cause and exact failure point remain UNKNOWN.** (Round 2 `503 service_failure` was correlated to CUDA Flash Attention warm-up HTTP `500` / `0xc0000409`, without a separate DataQ timestamp or deeper CUDA root cause.)
  - No adapter, firewall, proxy, driver, or daemon setting was altered by this task.
