# DataQ v3 Wave 1D — Planner verification, preview, coverage and bounded correction

24 December 2026. Phase 1 wave 4 of 9 (**1D**) on base commit `494291a`. Standalone verified local planning path combining Wave 1C evidence preflight, independent conservative requirement extraction, full-sheet read-only preview parity, deterministic verification and conflict resolution, weight checks, visible corrections/gaps, and at most one bounded targeted correction retry. No backend API, UI, schema, scorer, storage, cloud allowlist, or legacy routing changes were made.

See the [v3 roadmap](../v3doc/v3_implementation_plan.md) §§3.4.3, 3.4.5 and 3.5, and the prior [Wave 1C record](v3_ollama_1c.md).

## Contract and module layout

Entry point: `backend.ollama_planner.plan_offline(df, profile, questionnaire, provider, *, analytics=None) -> OfflinePlanDraft`.

| Module | Responsibility |
| --- | --- |
| [`backend/ollama_requirements.py`](../backend/ollama_requirements.py) | Independent, conservative requirement extraction and unambiguous column matching solely from profile metadata and `ContextQuestionnaire`. |
| [`backend/ollama_preview.py`](../backend/ollama_preview.py) | Full-sheet read-only rule impact preview reusing `backend.profiler` and `backend.scoring` predicates without calling `run_deterministic_scoring`. |
| [`backend/ollama_verification.py`](../backend/ollama_verification.py) | Rule authorization, exception/conflict/contradiction filtering, deduplication, 12-rule priority cap, coverage and implicit validity displacement, weight normalization, and reusable `reverify_draft`. |
| [`backend/ollama_prompt.py`](../backend/ollama_prompt.py) | Retains Wave 1B/1C prompts unchanged; adds `offline-1d-correction-v1` using only allowlisted short error codes. |
| [`backend/ollama_provider.py`](../backend/ollama_provider.py) | Retains legacy `generate`, `generate_with_evidence`, and `discover_models` contracts unchanged; adds bounded `generate_correction_with_evidence` and in-memory metric capture. |
| [`backend/ollama_planner.py`](../backend/ollama_planner.py) | Orchestrates preflight, primary attempt, verification, single targeted retry, safe errors (`OfflinePlanError`), provenance, and in-memory attempt diagnostics. |

### Return contract and provenance

- `OfflinePlanDraft` (frozen, sanitized `repr`) contains `suggested_rules` (unique signature-derived stable IDs with `enabled=True`), normalized `weights`, separate `raw_weights`, `overall_strategy`, `dimension_rationales`, `requirements`, `coverage`, `previews`, `resolved_validity_checks`, `implicit_validity_active`, `displaced_implicit_checks`, `corrections`, `excluded_rules`, `omitted_rules`, `unresolved_issues`, `weight_report`, `provenance`, and in-memory `attempts`.
- `PlanProvenance` records fixed loopback endpoint (`http://127.0.0.1:11434`), full model name and 64-hex digest, `prompt_version` (`offline-1c-v1`), optional `correction_prompt_version` (`offline-1d-correction-v1`), `catalogue_version` (`rule-catalogue-v1`), `evidence_version` (`offline-evidence-v1`), and runtime settings (`num_ctx=4096`, `num_predict=1400`, `temperature=0`, `seed=42`, `keep_alive="5m"`, `stream=False`, `think=False` on `qwen3.5:4b-q4_K_M` only).
- `AttemptDiagnostics` keeps `first_attempt` and optional `second_attempt` (status, sanitized error code/reason, elapsed time, integer `prompt_eval_count`/`eval_count`, boolean `done`, allowlisted `done_reason`, raw weight sum, usability, coverage counts, and repair codes), `final_status`, `retry_count` (`0` or `1`), `used_attempt`, `total_elapsed_s`, and `correction_codes_sent` strictly in memory with no model text persisted.
- No final grade, run history entry, file write, database write, source mutation, silent empty baseline rescue, or cloud fallback occurs.

## Supported requirement recognition and limits

- **No benchmark imports or case dispatch**: all matching uses general grammar, symbolic operators, and exact/unambiguous header resolution.
- **Built-ins**: derives `unique_key` from `primary_key_column` and `timeliness_freshness` from active `date_column` + non-historical `freshness`.
- **Supported executable forms**:
  - Validity: `numeric`, `datetime`, `boolean`, `email`, `positive` (`> 0`), `non_negative` (`>= 0`, `must not be negative`), `non_empty_string` (`must not be blank/empty/null`).
  - Consistency: distinct column comparisons with `<`, `<=`, `>`, `>=`, `==`, `!=` and natural phrases (`on or after`, `on or before`, `at least`, `at most`, `strictly after/before`, `equal to`, `not equal to`).
  - Accuracy `range`: inclusive bounds (`1 to 5 inclusive`, `between -20 and 50`, `1 <= col <= 5`, `at least X and at most Y`, single inclusive bounds).
  - Accuracy `allowed_values`: explicit lists (`must be A, B or C`, `in [a, b, c]`, `restricted to ...`) preserving multi-word entries and trim/lowercase matching.
- **Explicit exceptions, guards & non-executable clauses**:
  - Forbidden comparisons (`can be below or above`, `do not compare`), signed/negative permissions (`Signed entries may be legitimate`, `cost may be negative`, guarded against negations and scoped to subjects), no-upper/no-lower bound statements, no-allowed-list notes, optional-blank notes (`may lack`, `may be blank`), explicit validation opt-outs (`Do not validate customer email.`), and explicit unit annotations (`cost is in USD.`).
  - Conditional clauses — both leading (`if ... then`, `when ...`, `unless ...`, `for closed ...`) and trailing (`... if amt is positive`, `... when ...`, `... unless ...`, `... where ... is ...`, `... except for ...`) — are **never** converted into unconditional executable rules.
  - Compound clauses (`amt must be positive and cost may be negative.`) split safely so each sub-clause keeps its own subject scope without dropping independent requirements; leading conditionals are never split.
  - Allowed-value parsers guard against negative verbs and leaked conditional/comparison tokens.
  - Negations/exclusions that cannot be mapped unambiguously (e.g. `must not be zero`), unsupported expressions (regex, arithmetic, cross-table, relative date windows), ambiguous column/format references (including `amount` against `amount_a`/`amount_b`), internal questionnaire contradictions (including inverse consistency operands, 2-way/3-way operator conflicts, sign-vs-bound conflicts, disjoint ranges, conflicting lists, negated validation), and unrecognized clauses in `critical_rules_notes` are surfaced explicitly even when other clauses succeed.
- **Limits**: conservative regex/grammar extraction does not interpret arbitrary complex business prose, pronoun chains, multi-column arithmetic, or implicit units. Ambiguous references are never guessed.

## Verification, preview parity and weight handling

- **Authorization & filtering**:
  - Only authorizes executable rules backed by reliable explicit requirements or applicable type evidence (`numeric`/`datetime`/`boolean` format checks and email-named email checks).
  - Explicit validation opt-outs support subject-first (`"Do not check amt for positivity."`, `"Do not check customer email for format."`), format-first (`"Do not check positivity on amt."`), global format-only (`"Do not validate numeric format."`), and whole-column (`"Do not validate amt."`) forms before explicit or heuristic authorization. Whole-column exclusions apply to validity checks, numeric ranges, allowed lists, and cross-column comparisons involving that column while preserving unrelated columns; narrow aspect exclusions (`no_validate_column_validity`, `no_validate_column_formats`, `no_validate_range_columns`, `no_validate_list_columns`, `no_validate_comparison_columns`) stay scoped to the requested aspect. Direct sign negations (`"amt must not be positive."`, `"amt must not be non-negative."`) and `"No lower bound on ..."` conflict with `positive` (and `min_val > 0` / `non_negative` as applicable) before authorization with zero credit and no retry. When no explicit validity rule is enabled, `no_validate_implicit_active` truthfully warns whenever the scorer still activates an automatic check matching a column-level, column-validity, column-format, or global format-only opt-out (without modifying the scorer).
  - Questionnaire conflict sets (`conflicting_req_ids`: disjoint ranges, sign-vs-bound such as `positive` vs `<= 0`, no-lower vs `positive`/`non_negative`, negated positivity, negated validation, incompatible lists, 2-way/3-way contradictory comparisons including inverse operands, sign/bound/forbidden-pair conflicts) are resolved **before** matching model candidates. Every conflicting alternative is excluded regardless of which subset the model supplies, receives zero coverage credit (`unresolved_contradiction`), and does not trigger retries for business decisions. When the model itself supplies mutually contradictory rules, `verify_blueprint.repair_codes` still records `contradictory_rules`, while `retryable_repair_codes` suppresses retry when conflicts originate solely from the questionnaire.
  - Compares unit/currency compatibility from column headers, explicit unit annotations (`cost (USD)` vs `price (EUR)`, `weight_kg` vs `weight_lbs`, `amt_a` in USD vs `amt_b` in EUR), context-guarded delimited short units (`volume_l`, `weight_g`, `distance_m`, `temp_c`, `duration_s` via `_MEASURE_CONTEXT_FAMILIES`), and trailing peer-family short units (`box_ml` vs `box_l`, `size_mb` vs `size_b`). Arbitrary trailing letters out of context (e.g. `item_l`, `size_l`, `size_m`, `amt_a`, `amt_b`) remain unrecognized. Conflicting or header-vs-note units are excluded with `incompatible_units`, surface an error issue naming both exact operands without assuming conversion, and do not retry. Same-unit comparisons, unrelated identifiers, and chronology controls remain unaffected.
  - Excludes speculative cross-column consistency comparisons, unrequested sign constraints (`positive`/`non_negative`), unrequested numeric bounds, unrequested allowed lists, and rules conflicting with explicit exceptions (`allow_negative`, `no_upper_bound`, `no_lower_bound`, `forbidden_comparison`, `optional_blank`, `no_validate`).
  - Distinguishes strict `positive` (`> 0`) from `non_negative` (`>= 0`); rejects incomplete allowed lists and reversed comparison directions; never credits prose rationales.
  - Collapses duplicate validity checks, equivalent reversed consistency comparisons (`a >= b` vs `b <= a`), and trim/lowercase-normalized equivalent lists.
  - Keeps business rules ahead of type-evidence checks within the 12-rule cap and lists omitted rules.
  - Tracks `resolved_validity_checks` via `scoring.resolve_validity_checks` and surfaces every displaced automatic numeric/datetime check when any explicit validity rule is enabled.
- **Full-sheet preview parity**:
  - Reuses `is_missing_series`, `parse_numeric_series`, `parse_datetime_series`, `strip_unicode_ws_series`, `OPS_MAP`, `_evaluate_validity_format`, and `resolve_validity_checks`.
  - Distinguishes `zero_eligible` (`checked=0`, `failure_percent=None`) from evaluated zero failures (`checked>0`, `failed=0`, `failure_percent=0.0`).
  - Applies the 80% parse threshold on populated pairs and flags unintended lexicographic text ordering.
  - Flags extreme impact (`>= 50.0%` failure rate, plus `all_failed`) while retaining genuine findings.
  - `reverify_draft(...)` recomputes availability, previews, weights, coverage, and implicit displacement when enabled switches change.
- **Weights**:
  - Preserves `raw_weights` separately from `normalized_weights`.
  - Flags zero-total raw weights before normalization and non-100 sums (`105`, `348`, etc.).
  - Removes known unavailable shares from actual eligibility, keeping active all-blank date columns applicable (`timeliness_all_blank=True`, scoring 0) and marking historical/null dates N/A.
  - Normalizes positive usable remainder proportionally to `100.0` within `1e-6`, recording every adjusted dimension.
  - Never invents a weight distribution when zero usable weight remains (`is_usable=False`, `normalized_weights=None`).
  - Flags missing active freshness priority against both raw and final normalized timeliness (`0.00001 -> 0.0` is flagged without inventing priorities), while preserving historical/no-date and all-blank semantics.

## Failure behavior and bounded correction

- **Zero model calls** before Wave 1C preflight: structural warnings, invalid profiles, forged packets, oversized packets (`budget_exceeded`), and non-`OllamaProvider` arguments fail closed with sanitized `OfflinePlanError(baseline_recommended=True)`.
- **Zero retries** on transport/runtime/identity/envelope/internal failures **and** whenever a valid, identity-verified Attempt 1 leaves zero executable checks solely due to unresolved questionnaire conflicts, opt-outs, explicit exceptions, or unit conflicts (`_NON_RETRYABLE_EXCLUSION_REASONS`, `retry_count=0`, `second_attempt=None`, `correction_codes_sent=()`, accurate `first_attempt` diagnostics, `OfflinePlanError("draft_exhausted", baseline_recommended=True)`). `unavailable`, `timeout`, `unsafe_runtime`, `model_unavailable`, `model_changed`, `busy`, non-draft `invalid_response`, and unexpected exceptions likewise raise immediately with `retry_count=0` and `first_attempt` preserved.
- **At most one targeted retry** on verified `draft_rejected`, unusable weights (`weights_zero_total` / `weights_on_unavailable`), drafts stripped of all useful checks solely by invalid/unrequested model proposals (not business conflicts/opt-outs/unit guards), `missing_freshness_priority` (raw or rounded to zero), clear omissions (`missing_validity_rule`, `missing_consistency_rule`, `missing_accuracy_range`, `missing_accuracy_list`, `missing_positive_strictness`), `wrong_comparison_direction`, `incomplete_allowed_values`, or model-only `contradictory_rules`.
  - Sends exact unchanged `prepared` user bytes (`messages[1]`) and `offline-1d-correction-v1` system prompt (`messages[0]`) containing only sorted deduplicated allowlisted error codes (max `12` codes, `MAX_CORRECTION_SYSTEM_BYTES = 3840`).
  - Never replays raw model answers or free-form error text.
  - Re-verifies full model name and 64-hex digest before and after retry; on Attempt 2, **only** an identity-verified `invalid_response` with `reason="draft_rejected"` is treated as a recoverable bad draft. Every other provider, HTTP, envelope, remote-indicator, runtime, identity, or internal error fails closed immediately with sanitized diagnostics for both attempts.
  - Preserves safe observed per-attempt `prompt_eval_count`, `eval_count` (non-negative plain `int` only), `done`, and allowlisted `done_reason` (including `"length"`) on verified accepted drafts and verified `draft_rejected` responses **after** post-chat `/api/tags` verification passes, even when both attempts fail. Absent or invalid metrics stay `None`; infrastructure, envelope, and identity failures never attribute counts to a model.
  - Retains a genuinely usable Attempt 1 safe draft (explicit, implicit, or built-in checks with usable weights) with explicit gaps only if Attempt 2 is a verified `draft_rejected` or worse; raises sanitized `OfflinePlanError("draft_exhausted", baseline_recommended=True)` preserving both attempts if neither attempt is usable (weight availability alone never rescues an empty stripped proposal).
- All errors clear `__cause__` and `__context__` (`from None`) and redact untrusted text from messages, `repr`, and logs.

## Prompt and schema byte sizes

| Artifact | Version / note | Exact UTF-8 bytes | Budget cap |
| --- | --- | ---: | ---: |
| Wave 1B system prompt | `offline-1b-v1` (unchanged) | 2,379 | — |
| Wave 1C system prompt | `offline-1c-v1` (unchanged) | 3,138 | — |
| Wave 1D correction system prompt (1 code) | `offline-1d-correction-v1` (`draft_rejected`) | 3,527 | 3,840 |
| Closed response schema | `format` field (unchanged) | 3,850 | — |
| Synthetic budget smoke user payload | `offline-evidence-v1` (`12 × 8`, 4 details) | 1,517 | 1,544 |

## Reproducible live dual-model budget smoke (24 December 2026, Round 3 rerun)

Executed per [`docs/v3_ollama_1c.md`](v3_ollama_1c.md) via a single sequential `py -3.11 -B` equivalent (`C:\Users\GIGABYTE\AppData\Local\Programs\Python\Python311\python.exe -B`) session in the sandbox against `http://127.0.0.1:11434` (`OLLAMA_NO_CLOUD=1`, zero retries, no model installs) using `make_budget_smoke_fixture()`, `prepare_local_evidence` once, `discover_models()` matching both full `PINNED_MODELS` identities, and `OllamaProvider(model).generate_with_evidence(prepared)` once per model with in-memory observation of `_request_json` returning original responses untouched.

| Model | Digest prefix | User bytes | `prompt_eval_count` | Cap | Headroom | `eval_count` | `done` / `done_reason` | Elapsed (s) | Outcome |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `qwen3.5:4b-q4_K_M` | `d8b0f5e9760c` | 1,517 | **1,188** | 2,568 | +1,380 | 558 | `true` / `stop` | 43.31 | `accepted` |
| `qwen3:4b-instruct` | `0edcdef34593` | 1,517 | **1,171** | 2,568 | +1,397 | 1,299 | `true` / `stop` | 54.30 | `error` (`invalid_response`, `reason="draft_rejected"`) |

Both pinned models satisfied `1400 <= user_bytes <= 1544` (`1,517`) and `0 < prompt_eval_count <= 2568` (`1,188` and `1,171`). The `qwen3:4b-instruct` draft rejection after `done_reason="stop"` (`eval_count=1299`) is recorded separately from the prompt budget check with zero retries. (Round 2 timings were 45.47s and 57.27s; Round 1 timings were 46.23s and 55.72s with identical token counts.)

## Round 2 repairs

1. `plan_offline` Attempt 2 error branch now fails closed on every error except an identity-verified `invalid_response` with `reason="draft_rejected"` (mismatched model, `remote_host`, HTTP 500, malformed envelope, internal, and identity errors never fall back to Attempt 1).
2. `extract_requirements` and `verify_blueprint` now build full `conflicting_req_ids` conflict sets (disjoint ranges, sign vs bound, incompatible lists, 2-way/3-way comparisons incl. inverse operands, negated validation) before matching model candidates, exclude every conflicting subset without false credit or retry while preserving `contradictory_rules` evidence for model-emitted contradictions.
3. Broadened trailing/leading conditional guards, explicit validation opt-out parsing/enforcement (`no_validate_columns` / `no_validate_formats`), negated-list/negated-allow-negative guards, and subject-scoped compound clause splitting via `_parse_single_clause` so independent clauses are retained and exceptions stay scoped to their subjects.
4. Added conservative header and instruction unit/currency extraction (`extract_column_unit`, `detect_unit_conflict`) to block conflicting comparisons (e.g. `cost (USD)` vs `price (EUR)`, `weight_kg` vs `weight_lbs`, note-declared USD vs EUR) with `incompatible_units` issues keeping both exact operands and zero retries while preserving same-unit and chronology controls.
5. `plan_offline` now rejects drafts stripped of all useful checks after invalid suggestions or complete omission (weight availability alone does not rescue empty proposals), while preserving genuinely applicable implicit/built-in plans and usable partial drafts.
6. `OllamaProvider._generate_evidence_with_metrics` / `_generate_validated` publish caller-provided `metrics_out` only after post-chat `/api/tags` verification succeeds, preserving non-negative plain-int counts, `done`, and allowlisted `done_reason` (incl. `"length"`) on verified `draft_rejected` in both directions and when both attempts fail; absent/invalid metrics stay `None` and infra/envelope/identity failures stay unattributed.
7. `_evaluate_weights` checks both raw and final normalized `timeliness <= 0.0` so tiny raw priorities rounding to `0.0` (e.g. `0.00001 -> 0.0`) flag `missing_freshness_priority` and trigger a retry without inventing priorities, while preserving proportional totals and historical/all-blank date semantics.

## Round 3 repairs

1. `backend/ollama_requirements.py` and `backend/ollama_verification.py`:
   - Added `_NoValidateState` and `_parse_no_validate_aspects` to resolve subject-first (`"Do not check amt for positivity."`, `"Do not check customer email for format."`), format-first (`"Do not check positivity on amt."`), global format-only (`"Do not validate numeric format."`), and whole-column (`"Do not validate amt."`) opt-outs before explicit or heuristic authorization, plus passive `"must not be checked for/as ..."` clauses.
   - Added `no_lower_bound` vs `positive`/`non_negative` conflicts and direct sign negations (`"amt must not be positive."`, `"amt must not be non-negative."`) via `forbid_positive_columns` / `allow_neg_cols`, marking conflicts with zero credit and excluding `positive` (and `min_val > 0` / `non_negative`) with `contradicts_no_lower_bound` / `contradicts_sign_exception`.
   - Extended whole-column exclusions (`no_validate_columns`) to validity, ranges, allowed lists, and cross-column comparisons involving that column while preserving unrelated columns and narrow aspect scopes.
   - Fixed `_compute_coverage_and_displacement` so `no_validate_implicit_active` warns truthfully whenever the scorer still activates automatic checks matching `no_validate_columns`, `no_validate_column_validity`, `no_validate_formats`, or `no_validate_column_formats`.
2. `backend/ollama_requirements.py` and `backend/ollama_verification.py`:
   - Added `_MEASURE_CONTEXT_FAMILIES` in `extract_column_unit` and `_match_peer_short_unit` in `detect_unit_conflict` to detect clear delimited short units in context (`volume_ml` vs `volume_l`, `weight_kg` vs `weight_g`, `distance_km` vs `distance_m`, `box_ml` vs `box_l`, `size_mb` vs `size_b`, `duration_s` vs `duration_h`, `temp_c` vs `temp_f`, `length_in` vs `length_m`, header-vs-note conflicts) without treating arbitrary letters (`item_l`, `size_l`, `size_m`, `amt_a`, `amt_b`) as units.
3. `backend/ollama_planner.py`:
   - Added `_NON_RETRYABLE_EXCLUSION_REASONS` guard so a valid Attempt 1 left with zero executable checks solely because of unresolved business conflicts, opt-outs, explicit exceptions, or unit conflicts never invents `draft_rejected` or sends a second chat; fails safely with `OfflinePlanError("draft_exhausted", baseline_recommended=True, retry_count=0, first_attempt=rec1)` while retaining independently useful partials and preserving retry on genuine invalid/unrequested stripped drafts and verified `draft_rejected`.
4. Added Round 3 regressions in `backend/test_ollama_verification.py` (purpose and notes opt-outs, no-lower/sign conflicts, implicit format-only warnings, delimited short units and controls) and `backend/test_ollama_planner.py` (text-only conflicting `status` lists with one and both alternatives, opt-out, independent partial control, and genuine unrequested retry control).

## Verification outcomes

- `py -3.11 -B -m unittest discover -s backend -t . -p "test_ollama*.py" -v` (invoked directly via `C:\Users\GIGABYTE\AppData\Local\Programs\Python\Python311\python.exe` because the sandbox blocked `py -3.11` registry discovery) — exit `0`, **86 passed, 0 failed, 0 skipped** (includes Round 3 regressions plus unchanged 1A–1C suites).
- `py -3.11 -B backend/verify_backend.py` (same Python 3.11 binary) — exit `0`, **5 PASS sections**.
- `py -3.11 -B -m unittest backend.test_release backend.test_cleaning` (same Python 3.11 binary) — exit `0`, **32 passed, 0 failed, 0 skipped**.
- `py -3.11 -B -m unittest discover -s backend -t . -p "test_v2_*.py" -v` (same Python 3.11 binary) — exit `0`, **23 passed, 0 failed, 0 skipped**.
- Live dual-model synthetic budget smoke — exit `0`, both pinned models within `2,568` prompt tokens (`1,188` and `1,171`); `qwen3.5:4b-q4_K_M` accepted (`43.31s`), `qwen3:4b-instruct` draft rejected (`54.30s`, reported separately).

## Limits and next waves

- Wave 1D is isolated and does **not** wire into FastAPI routes, SQLite, frontend review UI, or cloud routing.
- Real-workbook end-to-end tuning, worked examples, compact wide-sheet grouping (1E), repeated §3.2 quality comparison (1F), and full application integration + disconnected-network acceptance (1G.1–1G.3) remain future waves.
- No rollout or quality claim is made from synthetic tests or the single budget smoke run.
