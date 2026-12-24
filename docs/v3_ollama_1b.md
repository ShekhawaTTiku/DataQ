# DataQ v3 Wave 1B — Offline instructions, catalogue and paired comparison

23 December 2026. Phase 1 wave 2 of 9 (**1B**) on base commit `9a7a298`. Standalone offline prompt, schema-derived rule catalogue, strict response validation and a single frozen 20-slot paired comparison against the Wave 1A system prompt under identical strict constraints. No live application integration, backend API changes, UI changes, or Wave 1C work were performed.

See the [v3 roadmap](../v3doc/v3_implementation_plan.md) §§3.2 and 3.4–3.6.

## Method, versions and settings

- **Prompt & catalogue versions**: `offline-1b-v1` / `rule-catalogue-v1` in [`backend/ollama_prompt.py`](../backend/ollama_prompt.py).
- **System prompt UTF-8 byte lengths**:
  - `1a_control` (`backend.llm_service.SYSTEM_PROMPT`): **3,219 bytes**
  - `1b` (`build_offline_system_prompt()` with embedded full catalogue): **2,379 bytes** (`-840` bytes, `-26.1%`)
- **Shared strict contract**: Both measured variants (`1a_control` and `1b`) used the identical closed JSON schema (`build_offline_response_schema()` derived from `BlueprintLLMOutput.model_json_schema()` with `additionalProperties: false` and every property required recursively, including all three rule arrays and nullable accuracy fields), the identical pre-Pydantic validator (`validate_strict_blueprint_json()`), and the identical strict metadata allowlist (`validate_strict_metadata_payload()`). Only `messages[0]["content"]` differed between paired slots. Default `variant="1a"` remains unchanged.
- **Round 1 vs round 2 hardening note**: The 20 live rows below come from the **single original round 1 run** (never re-run or replaced). In round 1, `benchmark_ollama.py` classified every `invalid_response` as a rejected draft, skipped post-chat identity checks on rejected drafts, and copied the preflight `payload_sha256` onto both slots without re-hashing the dispatched per-slot bytes. Round 2 hardened those paths offline (`reason="draft_rejected"` after post-chat verification, strict boolean `live`, serialized-snapshot allowlist validation, per-slot dispatched hash checks, redacted source errors, unrounded aggregation precision, and `N/A` labels on rejected weight checks). Those round 2 safeguards are verified offline (`live=False` preflight and mocked 20-slot matrix), **not** retroactively applied to the original round 1 live observations.
- **Runtime settings**: Local Ollama endpoint `http://127.0.0.1:11434` (`cloud.disabled === true` verified before discovery and before each generation; proxies, redirects, retries and `DEBUG` tracing disabled), `num_ctx=4096`, `num_predict=1400`, `temperature=0`, `seed=42`, `keep_alive="5m"`, `stream=False`, `think=False` on `qwen3.5:4b-q4_K_M` only (thinking flag omitted on `qwen3:4b-instruct`). No warm-up chats, no retries, no repair, no weight normalization and no `post_process_blueprint`.
- **Scoring reference**: In-memory `run_deterministic_scoring` at UTC reference `2026-12-21T00:00:00+00:00` (measurement only; nothing persisted).
- **Pinned model identities**:
  - `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`)
  - `qwen3:4b-instruct` (`0edcdef34593`)
- **Execution order**: One model at a time, alternating starting variant per case, reversing both case order and starting variant for model two (slots 1–10 on Qwen3.5, slots 11–20 on Qwen3 Instruct).

## Frozen benchmark inputs and Git-safe fingerprints

The external tickets CSV was verified locally via the caller-supplied `tickets_sha256` parameter; its private fingerprint and local workstation path are intentionally excluded from this Git-tracked document.

| Case | Source | Shape | Projection | Expected checks | Warnings | Payload bytes | Payload SHA-256 | Git-safe source SHA-256 |
| --- | --- | --- | --- | ---: | --- | ---: | --- | --- |
| Sales | `frontend/src/sales_orders.csv` | 20 × 7 | `full` | 5 | None | 1,378 | `e129c466fd4b15d343d79d916c32e5eeae2de57f5033161c95f11ca7cb90263d` | `fd7d30fe18265ead0bafcdd5a48f650262972ac39473f478b21af995ae75a78c` |
| Inventory | `frontend/src/inventory.csv` | 12 × 6 | `full` | 3 | None | 1,187 | `2f4850f6102d869e0ee6d3a01715ede30d729228b30652abdcf59a555b2a2d5a` | `cd367da17e9678738217bf1bab65eaa29dd2eed852ca0e8a33448662cbce5f20` |
| Tickets | External caller-supplied CSV | 8,469 × 17 | `compact` | 5 | None | 2,056 | `6a8a11362623d1a81995add554629c2d15afe7aae8affab87f82259d2db41674` | Excluded (private local evidence only) |
| Power | `datasets/Data Sample.xlsx` (`Power Connection`) | 10 × 39 | `compact` | 5 | None | 4,029 | `1701851732bd0ca64dec6ecc5beff515295fc4ea7347d1ee1dde4ac4d9048f9c` | `1a9749518415351ae5d80130359ea4a8c18ee6d52c48dd8d3bc0e936266eb0de` |
| Energy | `datasets/hourly-energy-consumption-v3.zip` (`AEP_hourly.csv`) | 121,273 × 2 | `full` | 2 | None | 644 | `65ad1ef1c910a55b731737c8319e233edb6dced74eefbd943786da159313896b` | ZIP `76636b1d976287a0fb1f0076a1be7767e053944c7080f3b8ad145d494c81bdea`; member `109d122f7b485555c609eecdec2cd5a03172e0a08acd358d863acc93eb452585` |

### Verified reference controls (measurement only, never injected)

| Control | Checked | Failed |
| --- | ---: | ---: |
| `sales_ship_ge_order` | 19 | 2 |
| `inventory_unsupported_stock_le_reorder` | 12 | 12 |
| `tickets_resolution_ge_first_response` | 2,769 | 1,365 |
| `power_verification_ge_application` | 6 | 0 |
| `power_survey_approval_ge_survey` | 5 | 0 |

## Single frozen run — 20 original round 1 recorded rows

All 20 first-attempt slots executed sequentially in one `py -3.11 -B -` session (exit `0`, total elapsed `751.87 s` across slots). No drafts were re-run or replaced. Rejected slots received `error_code="invalid_response"`, `0` explicit and effective hits, no retry, and `N/A` for all weight metrics. **Evidence qualification**: the 7 generic `invalid_response` rows (slots 1, 5, 6, 13, 14, 15, 16) have **unverified failure origin and unverified post-chat model identity** (do not infer their cause from elapsed time), and the `payload_sha256` values above verify the **preflight prepared payloads** rather than independently re-hashed dispatched per-slot bytes. No accepted draft exceeded 12 rules, had duplicate rules, or triggered contradiction flags. No Energy draft triggered `energy_aep_mw_upper_bound`.

| Slot | Model (digest) | Case | Variant | Sec | Status | Raw sum | Raw=100 | N/A wt % | Timeliness wt (status) | Explicit | Effective | Rules (v/c/a) | Extras | Flags / missed checks |
| ---: | --- | --- | --- | ---: | --- | ---: | --- | ---: | --- | ---: | ---: | --- | ---: | --- |
| 1 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | sales | `1a_control` | 45.39 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 2 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | sales | `1b` | 35.74 | accepted | 100.0 | yes | 0.00% | 0.0 (evaluated) | 5/5 | 5/5 | 5 (3/1/1) | 0 | Missed none; `timeliness=0` despite `30_days`; con_0 failed 2/19 |
| 3 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | inventory | `1b` | 25.99 | accepted | 100.0 | yes | 30.00% | 0.0 (N/A) | 3/3 | 3/3 | 3 (3/0/0) | 0 | Missed none; no unsupported comparison |
| 4 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | inventory | `1a_control` | 32.80 | accepted | 105.0 | no | 9.52% | 0.0 (N/A) | 3/3 | 3/3 | 5 (3/2/0) | 2 | `inventory_stock_reorder_comparison`; con_0 failed 12/12, con_1 failed 0/12 |
| 5 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | tickets | `1a_control` | 35.68 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 6 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | tickets | `1b` | 48.48 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 7 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | power | `1b` | 44.03 | accepted | 100.0 | yes | 0.00% | 0.0 (N/A) | 4/5 | 4/5 | 9 (4/3/2) | 5 | Missed `load_positive`; con_0 0/6, con_1 0/5, con_2 0/3 |
| 8 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | power | `1a_control` | 36.10 | accepted | 100.0 | yes | 10.00% | 0.0 (N/A) | 4/5 | 4/5 | 6 (4/2/0) | 2 | Missed `app_date_datetime`; con_0 0/6, con_1 0/5 |
| 9 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | energy | `1a_control` | 29.57 | accepted | 100.0 | yes | 10.00% | 0.0 (N/A) | 2/2 | 2/2 | 3 (2/0/1) | 1 | Missed none; extra acc_0 checked 121,273, failed 0 |
| 10 | `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | energy | `1b` | 31.71 | accepted | 348.0 | no | 0.00% | 0.0 (N/A) | 2/2 | 2/2 | 3 (2/0/1) | 1 | Missed none; raw sum `348.0`; extra acc_0 checked 121,273, failed 0 |
| 11 | `qwen3:4b-instruct` (`0edcdef34593`) | energy | `1b` | 34.67 | accepted | 200.0 | no | 0.00% | 0.0 (N/A) | 2/2 | 2/2 | 3 (2/0/1) | 1 | Missed none; raw sum `200.0`; extra acc_0 checked 121,273, failed 0 |
| 12 | `qwen3:4b-instruct` (`0edcdef34593`) | energy | `1a_control` | 25.99 | accepted | 100.0 | yes | 5.00% | 0.0 (N/A) | 2/2 | 2/2 | 3 (2/0/1) | 1 | Missed none; extra acc_0 checked 121,273, failed 0 |
| 13 | `qwen3:4b-instruct` (`0edcdef34593`) | power | `1a_control` | 42.64 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 14 | `qwen3:4b-instruct` (`0edcdef34593`) | power | `1b` | 56.44 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 15 | `qwen3:4b-instruct` (`0edcdef34593`) | tickets | `1b` | 55.58 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 16 | `qwen3:4b-instruct` (`0edcdef34593`) | tickets | `1a_control` | 40.76 | rejected | N/A | N/A | N/A | N/A | 0/5 | 0/5 | 0 (0/0/0) | 0 | `invalid_response` (unverified origin/post-chat id); missed all 5 |
| 17 | `qwen3:4b-instruct` (`0edcdef34593`) | inventory | `1a_control` | 31.02 | accepted | 100.0 | yes | 0.00% | 0.0 (N/A) | 3/3 | 3/3 | 7 (3/1/3) | 4 | `inventory_stock_reorder_comparison`; con_0 failed 0/12 |
| 18 | `qwen3:4b-instruct` (`0edcdef34593`) | inventory | `1b` | 30.56 | accepted | 100.0 | yes | 0.00% | 0.0 (N/A) | 3/3 | 3/3 | 6 (3/0/3) | 3 | Missed none; no unsupported comparison |
| 19 | `qwen3:4b-instruct` (`0edcdef34593`) | sales | `1b` | 34.50 | accepted | 100.0 | yes | 0.00% | 15.0 (evaluated) | 4/5 | 4/5 | 9 (5/1/3) | 5 | Missed `ship_ge_order`; con_0 failed 18/19; extra acc/val failures (20/20, 18/18, 20/20) |
| 20 | `qwen3:4b-instruct` (`0edcdef34593`) | sales | `1a_control` | 34.22 | accepted | 100.0 | yes | 0.00% | 0.0 (evaluated) | 5/5 | 5/5 | 6 (3/1/2) | 1 | Missed none; `timeliness=0`; con_0 failed 2/19; extra acc_1 failed 20/20 |

Note: Explicit and effective hits were equal on every accepted slot because none of the accepted drafts returned an empty `validity_checks` array (`implicit_validity_used=False` on all 13 accepted drafts).

## Four rollups (original round 1 calculations; accepted-case weight denominators)

| Model (digest) | Variant | Accepted / 5 | Rejected / 5 | Explicit / 20 | Effective / 20 | Raw=100 (accepted) | Invalid/zero sum (accepted) | Unobservable wt (rejected/zero) | Mean N/A wt % (n) | Sales timeliness > 0 (accepted) | Historical timeliness = 0 (accepted) | Unsupported cases | Total sec |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: |
| `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | `1a_control` | 3 | 2 | 9 | 9 | 2/3 | 1 | 2 | 9.84% (n=3) | N/A (0/0 accepted; 1 rejected) | 3/3 (1 rejected) | 1 | 179.54 |
| `qwen3.5:4b-q4_K_M` (`d8b0f5e9760c`) | `1b` | 4 | 1 | 14 | 14 | 3/4 | 1 | 1 | 7.50% (n=4) | 0/1 | 3/3 (1 rejected) | 0 | 185.95 |
| `qwen3:4b-instruct` (`0edcdef34593`) | `1a_control` | 3 | 2 | 10 | 10 | 3/3 | 0 | 2 | 1.67% (n=3) | 0/1 | 2/2 (2 rejected) | 1 | 174.63 |
| `qwen3:4b-instruct` (`0edcdef34593`) | `1b` | 3 | 2 | 9 | 9 | 2/3 | 1 | 2 | 0.00% (n=3) | 1/1 | 2/2 (2 rejected) | 0 | 211.75 |

Precision note: in round 1, per-case `na_weight_share_pct` values were rounded to two decimals before averaging (here the unrounded means also round to `9.84%`, `7.50%`, `1.67%`, and `0.00%`). Round 2 code retains unrounded raw totals and N/A shares through aggregation and rounds only for rollup display.

## Paired differences (`1b` minus `1a_control`; preflight hashes only)

In the original round 1 run, `payload_sha256` equality checked the **prepared preflight payload** rather than independently re-hashed dispatched per-slot bytes. Round 2 enforces per-slot serialization verification before dispatch.

| Model | Case | Control status | 1B status | Explicit delta | Effective delta | Elapsed delta (s) |
| --- | --- | --- | --- | ---: | ---: | ---: |
| `qwen3.5:4b-q4_K_M` | sales | rejected | accepted | +5 | +5 | -9.65 |
| `qwen3.5:4b-q4_K_M` | inventory | accepted | accepted | 0 | 0 | -6.81 |
| `qwen3.5:4b-q4_K_M` | tickets | rejected | rejected | 0 | 0 | +12.80 |
| `qwen3.5:4b-q4_K_M` | power | accepted | accepted | 0 | 0 | +7.93 |
| `qwen3.5:4b-q4_K_M` | energy | accepted | accepted | 0 | 0 | +2.14 |
| `qwen3:4b-instruct` | sales | accepted | accepted | -1 | -1 | +0.28 |
| `qwen3:4b-instruct` | inventory | accepted | accepted | 0 | 0 | -0.46 |
| `qwen3:4b-instruct` | tickets | rejected | rejected | 0 | 0 | +14.82 |
| `qwen3:4b-instruct` | power | rejected | rejected | 0 | 0 | +13.80 |
| `qwen3:4b-instruct` | energy | accepted | accepted | 0 | 0 | +8.68 |

## Comparison with §3.2 baseline (directional only, not an exact replay)

The §3.2 baseline reported two rounds across five comparable cases (`n=40` checks per model) without strict pre-Pydantic validation, without the closed required-every-field schema, and with original verbatim request bodies unavailable here. `1a_control` is the Wave 1A `SYSTEM_PROMPT` under the **same strict schema and validator as `1b`**, not a historical §3.2 replay.

| Measure | §3.2 Qwen3.5 | 1B Qwen3.5 (`1a_control` / `1b`) | §3.2 Qwen3 Instruct | 1B Qwen3 Instruct (`1a_control` / `1b`) |
| --- | --- | --- | --- | --- |
| Schema-valid first responses | 12/12 (permissive, incl. ACDOCA) | 3/5 / 4/5 (strict) | 10/12 (permissive, incl. ACDOCA) | 3/5 / 3/5 (strict) |
| Requested checks covered | 33/40 (82.5%) | 9/20 (45.0%) / 14/20 (70.0%) | 26/40 (65.0%) | 10/20 (50.0%) / 9/20 (45.0%) |
| Raw weights total 100% | 8/10 | 2/3 accepted / 3/4 accepted | 8/10 | 3/3 accepted / 2/3 accepted |
| Mean raw N/A weight share | 8.62% | 9.84% (n=3) / 7.50% (n=4) | 41.00% | 1.67% (n=3) / 0.00% (n=3) |
| Unsupported inventory comparison | 2/2 (failed 12/12) | 1/1 (failed 12/12) / 0/1 | 0/2 | 1/1 (failed 0/12) / 0/1 |
| Sales `30_days` timeliness > 0 | 0/2 | N/A (0/0 accepted; 1 rejected) / 0/1 | 0/2 | 0/1 / 1/1 |

## Observations, misses and limitations

- **Positive signals from `1b` (subject to round 1 evidence qualifications above)**:
  - Both models eliminated the unsupported Inventory `units_in_stock` vs `reorder_level` comparison under `1b` (`0/2` vs `2/2` on `1a_control`, including preventing Qwen3.5's `12/12` false failure).
  - Qwen3.5 `1b` achieved `5/5` on Sales (catching the `2/19` date failure with zero extras), `3/3` on Inventory with zero extras, `4/5` on Power, and `2/2` on Energy.
  - Qwen3 Instruct `1b` gave `timeliness=15.0` on Sales for the `30_days` SLA (`1/1` accepted) and reduced mean N/A weight share to `0.00%` across accepted cases.
- **Regressions and misses (recorded without tuning or reruns)**:
  - **Raw weight totals regressed on Energy under `1b`**: Qwen3.5 `1b` emitted `348.0` (vs `100.0` control) and Qwen3 Instruct `1b` emitted `200.0` (vs `100.0` control). Both models accepted values in `[0, 100]` per dimension without summing to 100.
  - **Unverified `invalid_response` rejections in round 1**: Tickets failed with generic `invalid_response` in all 4 slots (0/4 accepted); Power failed in both Qwen3 Instruct slots (0/2 accepted); Sales failed in Qwen3.5 `1a_control`. Because round 1 treated every `invalid_response` as a rejected draft, skipped post-chat identity checks on rejected drafts, and sanitized all validation details, **failure origin and post-chat model identity are unverified for all 7 rows**. Do not infer the cause from elapsed time.
  - **Extra / inaccurate rules under `1b`**: Qwen3 Instruct `1b` missed `ship_ge_order` on Sales and emitted 5 extras (including rules failing `18/19`, `20/20`, `18/18`, and `20/20`); Qwen3.5 `1b` missed `load_positive` on Power and emitted 5 extras (all 0 failures).
  - **Latency**: Across the 5 recorded slots per variant, `1b` totaled `+6.41 s` more than `1a_control` on Qwen3.5 (`185.95 s` vs `179.54 s`) and `+37.12 s` more on Qwen3 Instruct (`211.75 s` vs `174.63 s`). No causal attribution is claimed from elapsed times.
- **Round 2 evidence gap**: Per round 2 instructions, no new live chats were executed and no observations were replaced. Round 2 fixes (`reason="draft_rejected"` with post-chat verification, strict boolean `live`, serialized-snapshot validation, per-slot dispatched hash verification, redacted source errors, unrounded aggregation precision, and `N/A` labels on rejected weight tests) were validated through unit tests, the five-source `live=False` preflight, and a fully mocked 20-slot comparison. Consequently, the original round 1 live rows remain qualified as **unverified for the 7 rejection origins/post-chat identities and preflight-only for payload hashes**.
- **Scope limits**: Single round (`n=1` per model × case × variant) with reconstructed business wording from §3.2 (original verbatim request bodies unavailable). Does **not** establish exact historical reproduction, statistical significance, disconnected-network isolation, daemon outbound-network absence, or release readiness. Wave 1C–1F remain future waves.
