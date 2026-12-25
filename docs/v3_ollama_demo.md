# Offline AI with Ollama

Use this optional planner to suggest checks on the same computer as DataQ. The default local baseline works without Ollama. Both paths use the same Python scorer.

## Setup

1. Install Ollama and prepare the local model `qwen3.5:4b-q4_K_M`. Check its full digest against [the API contract](api_contract.md#opt-in-offline-ai-local-ollama). DataQ never pulls a model automatically.
2. Run Ollama on `127.0.0.1:11434` with `OLLAMA_NO_CLOUD=1`. For a CUDA setup where Flash Attention fails during warm-up, the tested combination is `OLLAMA_FLASH_ATTENTION=0` and `OLLAMA_KV_CACHE_TYPE=f16`. Apply these to the Ollama process before startup. The cache can use more memory. Record prior values before changing a shared installation.
3. Follow the [installation guide](../README.md#-installation). In a new PowerShell session at the repository root, start DataQ with the feature enabled.

```powershell
$env:OFFLINE_AI_ENABLED = "true"
py -3.11 -m backend.demo
```

Stop the demo and close that shell to discard the temporary flag. The health endpoint reports whether DataQ offers the feature. It does not load the model.

## Review a synthetic inventory

1. Select **Product inventory**, choose **Supply Chain / Inventory** and enter “Audit inventory records.” Select `sku` as the key and choose historical data with no date column.
2. Enter “Units in stock and reorder level must each be non-negative. Price must be positive. Stock can be below or above the reorder level.”
3. Choose **Offline AI** and generate a draft. Check the model identity, three explicit checks, built-in key check and any warnings. Stock and reorder level must remain independent.
4. Inspect corrections, weights and per-rule impact. If you change the selection, preview it again. Confirm the current review before selecting **Run quality checks**.
5. Open the saved result in **History** and compare its identity with the HTML, PDF or XLSX report.

## Reliability checks and warnings (Wave 1)

After the pinned local model returns an accepted, usable draft, DataQ applies deterministic local verification before showing the review screen.

- **Technical validity completion:** Adds missing `numeric`, `datetime`, and `boolean` format checks on populated columns from the verified profile, and adds an `email` check only when local value-pattern evidence meets a conservative threshold (at least 5 populated values and at least 80% matching the scorer regex, independent of header name or language). Unrequested email checks proposed by the model must pass the same evidence threshold in the final offline selection (prior header-based exclusions are reconciled transparently when local evidence qualifies; explicit unconditional email requests stay enabled). Existing enabled `positive` or `non_negative` checks already verify numeric parsing, so no duplicate `numeric` check is added. Conditional validation clauses are never converted into unconditional derived checks; if implicit automatic mode still checks a conditionally scoped numeric/date target, `conditional_implicit_active` discloses that tension. DataQ never infers sign, range, allowed lists, keys, SLAs, or cross-column rules from data alone, and respects opt-outs and the 12-rule cap (prioritizing supported explicit technical requirements before optional derivations and deduplicating omissions by canonical rule identity).
- **Automatic validity mode & cap:** Because one enabled explicit validity check suppresses all automatic `numeric`/`datetime` checks in the scorer, DataQ preserves automatic mode when it is already sufficient, includes previously operative eligible technical checks when adding a first explicit check inside the cap, or retains automatic mode on wide schemas and surfaces the gap instead of silently losing coverage. Additions are recorded in `initial_corrections` as DataQ-derived checks, separate from model-proposed checks.
- **Grounded explanations & portable rule descriptions:** For new Offline AI drafts, the initial strategy and six dimension rationales are generated from verified dataset counts, real rule parameters, and preview results—not copied from unchecked model prose. Rule descriptions stay portable (parameters and scorer semantics only, with no dataset-specific counts, failures, or preview warnings) so saved templates remain accurate when applied to new datasets. Completeness uses all-cell semantics; optional or lifecycle-dependent blanks can be expected, and conditional completeness scoring is not implemented.
- **Direction diagnostics:** Proposed or active typed ordering comparisons (`<`, `<=`, `>`, `>=`) are evaluated against the mirrored operator on the same operands using full eligible pairs, scorer parsing, UTC dates, and missing-value rules. Equality, inequality, text fallbacks, incompatible types/units, forbidden pairs, and zero-eligible pairs receive no direction suggestion. A better fit never reverses or authorizes a rule.
- **Initial vs. current weight review:** The review panel separates the initial raw proposed weights (points, `pt`), initial unavailable share (`pt` and `% of raw total`), and initial normalized distribution (`%`) from the analyst’s current selection and fresh preview redistribution. Missing historical initial reports display unavailable evidence rather than fake zero, and unusable zero-usable-weight selections explicitly state weights cannot be redistributed.

### Acting on warnings

- `technical_coverage_gap`: Eligible formats lack an effective evaluated check (due to cap, opt-out, conditional scope, disabled switch, missing rule, or no eligible data). Note that `0/0` stated executable requirements does not mean complete technical coverage. Enable or add desired checks in Rule Studio, or adjust opt-outs in context.
- `conditional_implicit_active`: Automatic numeric/datetime checks remain active on a column scoped by a conditional instruction because conditional scoring is not implemented. Review whether to keep automatic checks or adjust explicit rules in Rule Studio.
- `suspect_comparison_direction`: An ordering rule fails at least 50% of eligible pairs while the opposite direction passes more pairs (with both counts, ties, parse failures, tiny-sample, and mixed-evidence notes shown). Confirm business intent before changing the rule; DataQ never flips it automatically.
- `weighted_unavailable_dimension`: A positively weighted dimension (including accuracy when no bounds exist) has no usable evaluated check. Supply explicit requirements in context, add checks in Rule Studio, or leave the weight redistributed.
- `zero_eligible_check`: An active rule has 0 eligible non-null values or pairs. This is distinct from 0 failures and does not assess the dimension.
- `no_validate_implicit_active` / `implicit_validity_displaced`: Automatic numeric/datetime checks remain active in tension with an opt-out, or were replaced by an explicit validity rule set. Review the resolved checks carefully before confirming.
- `extreme_impact` / `missing_freshness_priority` / `timeliness_all_blank`: Review high-failure counts without discarding genuine findings, confirm active freshness priority weights, or note that an all-blank active date column remains applicable and scores 0.

### Limitations

Wave 1 covers Offline AI planning review reliability only. It does not change the pinned model, scorer semantics, cloud planning defaults, or approval gates, and does not implement conditional completeness scoring or cross-provider default policy sharing.

## Privacy and recovery

DataQ sends a bounded summary and your context to the local service. Keep sensitive details out of headings and notes. Local operation alone does not establish machine-wide network isolation.

- If the model is missing or its digest differs, check the approved local installation. Keep the identity checks in place.
- For service or GPU errors, inspect local service status and sanitized logs. Keep raw prompts, replies, file paths and run identifiers out of public issues.
- If a sheet or profile changes, generate a fresh draft. If a review changes, preview the new selection before approval.
- If local AI is unavailable, you can explicitly return to the baseline. DataQ never silently changes providers on an offline request.

The [API examples](api_contract.md#opt-in-offline-ai-local-ollama) cover planning and approval. The [operations guide](handover.md) covers storage and cleanup.
