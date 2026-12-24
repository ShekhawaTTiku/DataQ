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
- **Explicit exceptions & non-executable clauses**:
  - Forbidden comparisons (`can be below or above`, `do not compare`), signed/negative permissions (`Signed entries may be legitimate`), no-upper/no-lower bound statements, no-allowed-list notes, and optional-blank notes (`may lack`, `may be blank`).
  - Conditional clauses (`if ... then`, `when ...`, `unless ...`, `only when ...`) are **never** converted into unconditional executable rules.
  - Negations/exclusions that cannot be mapped unambiguously (e.g. `must not be zero`), unsupported expressions (regex, arithmetic, cross-table, relative date windows), ambiguous column/format references (including `amount` against `amount_a`/`amount_b`), internal questionnaire contradictions, and unrecognized clauses in `critical_rules_notes` are surfaced explicitly even when other clauses succeed.
- **Limits**: conservative regex/grammar extraction does not interpret arbitrary complex business prose, pronoun chains, multi-column arithmetic, or implicit units. Ambiguous references are never guessed.

## Verification, preview parity and weight handling

- **Authorization & filtering**:
  - Only authorizes executable rules backed by reliable explicit requirements or applicable type evidence (`numeric`/`datetime`/`boolean` format checks and email-named email checks).
  - Excludes speculative cross-column consistency comparisons, unrequested sign constraints (`positive`/`non_negative`), unrequested numeric bounds, unrequested allowed lists, and rules conflicting with explicit exceptions (`allow_negative`, `no_upper_bound`, `no_lower_bound`, `forbidden_comparison`, `optional_blank`).
  - Distinguishes strict `positive` (`> 0`) from `non_negative` (`>= 0`); rejects incomplete allowed lists and reversed comparison directions; never credits prose rationales.
  - Collapses duplicate validity checks, equivalent reversed consistency comparisons (`a >= b` vs `b <= a`), and trim/lowercase-normalized equivalent lists.
  - Detects disjoint numeric ranges, conflicting allowed lists, contradictory comparison operator pairs, and validity-sign vs range-max conflicts.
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
  - Flags missing active freshness priority (`timeliness == 0` when active date + freshness SLA is configured).

## Failure behavior and bounded correction

- **Zero model calls** before Wave 1C preflight: structural warnings, invalid profiles, forged packets, oversized packets (`budget_exceeded`), and non-`OllamaProvider` arguments fail closed with sanitized `OfflinePlanError(baseline_recommended=True)`.
- **Zero retries** on transport/runtime/identity/envelope/internal failures: `unavailable`, `timeout`, `unsafe_runtime`, `model_unavailable`, `model_changed`, `busy`, non-draft `invalid_response`, and unexpected exceptions raise immediately with `retry_count=0` and `first_attempt` preserved.
- **At most one targeted retry** on verified `draft_rejected`, unusable weights (`weights_zero_total` / `weights_on_unavailable`), `missing_freshness_priority`, clear omissions (`missing_validity_rule`, `missing_consistency_rule`, `missing_accuracy_range`, `missing_accuracy_list`, `missing_positive_strictness`), `wrong_comparison_direction`, `incomplete_allowed_values`, or `contradictory_rules`.
  - Sends exact unchanged `prepared` user bytes (`messages[1]`) and `offline-1d-correction-v1` system prompt (`messages[0]`) containing only sorted deduplicated allowlisted error codes (max `12` codes, `MAX_CORRECTION_SYSTEM_BYTES = 3840`).
  - Never replays raw model answers or free-form error text.
  - Re-verifies full model name and 64-hex digest before and after retry; any security/runtime/identity/transport error on Attempt 2 fails closed immediately.
  - Retains a usable Attempt 1 safe draft with explicit gaps if Attempt 2 is rejected or worse; raises sanitized `OfflinePlanError("draft_exhausted", baseline_recommended=True)` preserving both attempts if neither attempt is usable.
- All errors clear `__cause__` and `__context__` (`from None`) and redact untrusted text from messages, `repr`, and logs.

## Prompt and schema byte sizes

| Artifact | Version / note | Exact UTF-8 bytes | Budget cap |
| --- | --- | ---: | ---: |
| Wave 1B system prompt | `offline-1b-v1` (unchanged) | 2,379 | — |
| Wave 1C system prompt | `offline-1c-v1` (unchanged) | 3,138 | — |
| Wave 1D correction system prompt (1 code) | `offline-1d-correction-v1` (`draft_rejected`) | 3,527 | 3,840 |
| Closed response schema | `format` field (unchanged) | 3,850 | — |
| Synthetic budget smoke user payload | `offline-evidence-v1` (`12 × 8`, 4 details) | 1,517 | 1,544 |

## Reproducible live dual-model budget smoke (24 December 2026)

Executed per [`docs/v3_ollama_1c.md`](v3_ollama_1c.md) via a single sequential `py -3.11 -B -c ...` session against `http://127.0.0.1:11434` (`OLLAMA_NO_CLOUD=1`, zero retries, no model installs) using `make_budget_smoke_fixture()`, `prepare_local_evidence` once, `discover_models()` matching both full `PINNED_MODELS` identities, and `OllamaProvider(model).generate_with_evidence(prepared)` once per model with in-memory observation of `_request_json` returning original responses untouched.

| Model | Digest prefix | User bytes | `prompt_eval_count` | Cap | Headroom | `eval_count` | `done` / `done_reason` | Elapsed (s) | Outcome |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `qwen3.5:4b-q4_K_M` | `d8b0f5e9760c` | 1,517 | **1,188** | 2,568 | +1,380 | 558 | `true` / `stop` | 46.23 | `accepted` |
| `qwen3:4b-instruct` | `0edcdef34593` | 1,517 | **1,171** | 2,568 | +1,397 | 1,299 | `true` / `stop` | 55.72 | `error` (`invalid_response`, `reason="draft_rejected"`) |

Both pinned models satisfied `1400 <= user_bytes <= 1544` (`1,517`) and `0 < prompt_eval_count <= 2568` (`1,188` and `1,171`). The `qwen3:4b-instruct` draft rejection after `done_reason="stop"` (`eval_count=1299`, post-chat `/api/tags` check passed) is recorded separately from the prompt budget check with zero retries.

## Verification outcomes

- `py -3.11 -B -m unittest discover -s backend -t . -p "test_ollama*.py" -v` — exit `0`, **75 passed, 0 failed, 0 skipped** (includes new `test_ollama_verification.py` and `test_ollama_planner.py` plus unchanged 1A–1C suites).
- `py -3.11 -B backend/verify_backend.py` — exit `0`, **5 PASS sections**.
- `py -3.11 -B -m unittest backend.test_release backend.test_cleaning` — exit `0`, **32 passed, 0 failed, 0 skipped**.
- `py -3.11 -B -m unittest discover -s backend -t . -p "test_v2_*.py" -v` — exit `0`, **23 passed, 0 failed, 0 skipped**.
- Live dual-model synthetic budget smoke — exit `0`, both pinned models within `2,568` prompt tokens (`1,188` and `1,171`); `qwen3.5` accepted, `qwen3:4b-instruct` draft rejected (reported separately).

## Limits and next waves

- Wave 1D is isolated and does **not** wire into FastAPI routes, SQLite, frontend review UI, or cloud routing.
- Real-workbook end-to-end tuning, worked examples, compact wide-sheet grouping (1E), repeated §3.2 quality comparison (1F), and full application integration + disconnected-network acceptance (1G.1–1G.3) remain future waves.
- No rollout or quality claim is made from synthetic tests or the single budget smoke run.
