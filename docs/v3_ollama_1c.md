# DataQ v3 Wave 1C — Local evidence, preflight and synthetic budget verification

24 December 2026. Phase 1 wave 3 of 9 (**1C**) on base commit `62ccbe4`. Standalone bounded evidence preparation, structural and size preflight, `offline-1c-v1` system prompt, closed-shape validation and explicit `OllamaProvider.generate_with_evidence(prepared)` dispatch. No backend API, UI, schema, scorer, storage, cloud allowlist, or legacy routing changes were made.

See the [v3 roadmap](../v3doc/v3_implementation_plan.md) §§3.4.2, 3.4.6 and 3.5, and the prior [Wave 1B record](v3_ollama_1b.md).

## Contract and prompt sizes

- **Versions**:
  - Evidence envelope: `offline-evidence-v1` ([`backend/ollama_evidence.py`](../backend/ollama_evidence.py))
  - System prompt: `offline-1c-v1` / `rule-catalogue-v1` ([`backend/ollama_prompt.py`](../backend/ollama_prompt.py))
  - Optional reused analytics: `analytics_version == "1"` (`AnalyticsSnapshot`)
- **Fixed prompt and schema UTF-8 byte lengths**:
  - Wave 1B system prompt (`offline-1b-v1`, unchanged): **2,379 bytes**
  - Wave 1C system prompt (`offline-1c-v1`, retains full 1B catalogue and rules plus tuple/index/scope/observation-only addendum): **3,138 bytes**
  - Closed response schema (`format` field, unchanged): **3,850 bytes**
- **Engineering budget**:
  - Existing Ollama settings: `num_ctx=4096`, `num_predict=1400`, `temperature=0`, `seed=42`, `keep_alive="5m"`, `stream=False`, `think=False` on `qwen3.5:4b-q4_K_M` only.
  - User message byte cap: **1,544 bytes** compact UTF-8 JSON (`4096 - 1400 - 1024 system - 128 framing = 1544`), reserving **2,568** prompt tokens total (`4096 - 1400 - 128`).
- **Preparation and dispatch safeguards**:
  - Validates exact DataFrame/profile row count and ordered column names, raw `ContextQuestionnaire` field types and shape (without Pydantic serialization), and required `warnings` list before calling `build_prompt_payload`.
  - Any warning raises sanitized `LocalEvidenceError(code="structure_warning")` with fixed header-verification guidance before projection, analytics checks, detail scans, locking, or transport.
  - Base packet (`details: []`) exceeding `1,544` bytes raises `LocalEvidenceError(code="budget_exceeded")` before any detail scan.
  - At most 8 distinct fields considered in priority order (selected key, selected date, then original profile order), reading at most the first `4,096` rows per considered field once. Skips detail if `< 5` populated sampled values or any sampled string/bytes value exceeds `256` characters.
  - Reuses optional `AnalyticsSnapshot` only for matching version, row count, ordered `(name, inferred_type)` identities, contiguous bands, summed missing counts, non-duplicate numeric entries, coherent `n + missing + invalid == row_count`, prefix-to-full `invalid_count` reconciliation (`sample_invalid <= full_invalid <= sample_invalid + unsampled_populated`, plus coherent prefix missing count), and evaluated IQR summary (`below + above == count`, `0 <= count <= n`). Otherwise omits `full_iqr_outlier_count` without recomputing analytics or discarding coherent prefix statistics.
  - Trims lowest-priority whole detail records from the tail until the exact UTF-8 byte count is `<= 1,544`, keeping key, date, all column names, counts, and full questionnaire answers intact.
  - `OllamaProvider.generate_with_evidence(prepared)` checks `type(prepared) is PreparedLocalEvidence`, immutable `bytes`, exact byte cap, strict UTF-8/JSON decoding (rejecting duplicate keys and non-finite constants), canonical compact UTF-8 re-encoding (rejecting lone surrogates and noncanonical escapes or whitespace), closed-shape validation, exact partition invariants (including omitted-category remainder feasibility under the third frequency, singleton count, and whole-sheet distinct count), priority ordering, and exact allowed output column names before acquiring `_INFERENCE_LOCK` or touching transport.

## Packet sizes and retained detail (public and synthetic inputs)

All sizes below are exact compact UTF-8 JSON bytes (`separators=(",", ":")`, `ensure_ascii=False`, `allow_nan=False`).

| Case | Source | Shape | User bytes | Limit | Details retained | Priority indices and kinds |
| --- | --- | --- | ---: | ---: | ---: | --- |
| Budget smoke | `make_budget_smoke_fixture()` (synthetic, non-ASCII + escaped names) | 12 × 8 | 1,517 | 1,544 | 4 | `[0, 1, 2, 3]` (`identifier`, `date`, `numeric`, `numeric`) |
| Sales | `frontend/src/sales_orders.csv` | 20 × 7 | 1,505 | 1,544 | 7 | `[0, 2, 1, 3, 4, 5, 6]` (`identifier`, `date`, `category`, `date`, `numeric`, `category`, `boolean`) |
| Inventory | `frontend/src/inventory.csv` | 12 × 6 | 1,385 | 1,544 | 6 | `[0, 1, 2, 3, 4, 5]` (`identifier`, `category`, `category`, `numeric`, `numeric`, `numeric`) |
| Synthetic 17-col | In-memory `f01..f17` | 12 × 17 | 1,495 | 1,544 | 5 | `[0, 1, 2, 3, 4]` (`identifier`, `category`, `numeric`, `category`, `category`) |
| Synthetic short 39-col | In-memory `c1..c39` (concise questionnaire) | 10 × 39 | 1,526 | 1,544 | 1 | `[0]` (`identifier`) |
| Synthetic longer 39-col | In-memory `Application Milestone Column 01..39` | 10 × 39 | 2,542 (base) | 1,544 | Pause (`budget_exceeded`) | Paused before any detail scan |

Note: with longer notes (`"Check dates."`), the synthetic short 39-column fixture still fits all 39 names and questionnaire metadata at `1,392` bytes with `0` detail records; omitting notes fits `1` key detail record at `1,526` bytes.

## Structural and privacy observations

- **Shifted 17 × 194 fixture**: Real `profile_dataframe` emitted the possible one-column header-shift warning; `prepare_local_evidence` raised `LocalEvidenceError("structure_warning")` before `build_prompt_payload`, missing/numeric/date helpers, locking, transport, or cloud SDKs ran. Warning sentinel text was absent from message, `repr`, and traceback.
- **Sentinel isolation**: Distinct sentinels in raw sample values, category labels, warning text, numeric extrema (`min_value`/`max_value`), filename, sheet name, analytics outlier/mode values, email, and phone strings were absent from captured local `/api/chat` requests, mocked `GeminiProvider` and `GroqProvider` payloads, `repr(prepared)`, error messages/tracebacks, and captured logs.
- **Safe context & legacy cloud guard**: Valid local packets retained explicit questionnaire notes while excluding `local_evidence` from cloud calls. `requires_local_planning` continued to block suspicious metadata on cloud routing.
- **Immutability & reuse**: `df`, `profile`, `questionnaire`, and `analytics` remained unmodified across preparation and dispatch. A single `PreparedLocalEvidence` instance dispatched to both model configurations without rescanning or reparsing sample data.

## Reproducible live budget smoke check

Run from the repository root (`D:\tsuisl\DataQ`) with the existing local Ollama runtime (`http://127.0.0.1:11434`, `OLLAMA_NO_CLOUD=1`, zero retries, no model installs) via a one-off `py -3.11 -B -` session:

1. Call `df, profile, questionnaire = make_budget_smoke_fixture()` from `backend.test_ollama_evidence` and `prepared = prepare_local_evidence(df, profile, questionnaire)` once.
2. Verify `1400 <= len(prepared.user_json_bytes) <= 1544` (`1,517` bytes, `4` details, `0` warnings).
3. Call `discover_models()` from `backend.ollama_provider` and confirm exact name + full 64-hex digest match against both `PINNED_MODELS` entries in `backend.benchmark_ollama`. Abort on mismatch.
4. Sequentially call `OllamaProvider(model).generate_with_evidence(prepared)` once per verified model, wrapping `backend.ollama_provider._request_json` in memory solely to capture `/api/chat` integer `prompt_eval_count`, optional integer `eval_count`, boolean `done`, and allowlisted `done_reason` (`stop`, `length`, `load`, `unload`, else `other`) while returning the original response untouched.
5. Verify `0 < prompt_eval_count <= 2568` for both models, recording any model draft rejection separately from the token budget result.

### Observed live results (24 December 2026, single sequential run, exit `0`)

| Model | Digest prefix | User bytes | `prompt_eval_count` | Cap | Headroom | `eval_count` | `done` / `done_reason` | Elapsed (s) | Outcome |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `qwen3.5:4b-q4_K_M` | `d8b0f5e9760c` | 1,517 | **1,188** | 2,568 | +1,380 | 558 | `true` / `stop` | 45.47 | `accepted` |
| `qwen3:4b-instruct` | `0edcdef34593` | 1,517 | **1,171** | 2,568 | +1,397 | 1,299 | `true` / `stop` | 55.18 | `error` (`invalid_response`, `reason="draft_rejected"`) |

Budget verification passed on both pinned models (`1,188 <= 2,568` and `1,171 <= 2,568`). The `qwen3:4b-instruct` call completed normally (`done_reason="stop"`, `eval_count=1299`, post-chat `/api/tags` check passed) and failed with sanitized `error_code="invalid_response"`, `reason="draft_rejected"`, which is recorded separately from the prompt budget check with zero retries. Because `draft_rejected` after a normal stop also covers empty content and malformed or contradictory JSON as well as strict blueprint validation, the exact rejection stage was not observed and is not attributed.

### Round 2 carry-forward check (no new live inference)

Round 2 hardened pre-serialization questionnaire validation, canonical compact UTF-8 verification (rejecting escaped lone surrogates and noncanonical bytes), category remainder partition feasibility, and above-limit `invalid_count` reconciliation offline. No changes affected the synthetic smoke fixture, prepared bytes, prompt, schema, or provider settings. Re-verifying offline confirmed identical inputs (`shape=[12, 8]`, `warnings=0`, `user_bytes=1517`, `detail_count=4`, `sys_1b_bytes=2379`, `sys_1c_bytes=3138`, `schema_bytes=3850`, `num_ctx=4096`, `num_predict=1400`, `temperature=0`, `seed=42`, `keep_alive="5m"`), so the single 24 December 2026 live observation table above is carried forward unchanged.

## Limits of this wave

- This record verifies the **synthetic** `1,517`-byte packet (`12 × 8`, non-ASCII and escaped names, 4 detail entries) against the `2,568`-token prompt allowance. It does **not** measure real-workbook quality, wider aligned sheets (17 / 39 / 194 columns), semantic verification/correction (Wave 1D), worked examples and wide-sheet grouping (Wave 1E), repeated quality comparisons (Wave 1F), backend/UI integration (Waves 1G.1–1G.3), disconnected-network isolation, or release readiness.
- Because `qwen3:4b-instruct` rejected the draft on this single synthetic call, draft quality/compliance for `offline-1c-v1` remains unassessed and belongs to Waves 1D–1F.
- The `1,544`-byte allowance keeps ordinary compact packets within budget; longer-name wide sheets (such as the synthetic 39-column `2,542`-byte base case) pause cleanly with `budget_exceeded` until Wave 1E wide-sheet grouping is added.
