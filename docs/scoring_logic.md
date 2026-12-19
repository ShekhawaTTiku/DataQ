# Scoring reference for MVP v1.0.1

The local engine in [scoring.py](../backend/scoring.py) evaluates the selected sheet in full. For repeatable results, hold the input bytes, worksheet, answers, enabled checks, weights, scoring version and UTC reference time constant. Generating another plan can change the checks.

## Normalization

- Nulls include Python and Pandas missing values, whitespace-only strings and the case-insensitive strings `n/a`, `na`, `null`, `none`, `nan` and `-`. Unicode spaces, including non-breaking and zero-width spaces, are normalized before testing. Zero and false are populated values. A genuine code such as NA will count as missing under this convention.
- CSV fields are read as text so key strings with leading zeros remain distinct. Excel values retain their underlying stored types. Display formatting alone cannot recover zeros lost in a numeric Excel cell.
- The numeric parser strips whitespace, grouping commas and common currency signs, requires a finite result and uses a decimal point. It does not implement a locale-specific decimal comma.
- A date needs a complete date pattern or a native datetime. Mixed formats are parsed in UTC. Naive times are treated as UTC. Numeric codes and isolated clock times do not imply dates. Years 1678 through 2261 are supported to keep a consistent Pandas nanosecond range. Prefer unambiguous ISO dates, especially with day/month ambiguity.
- For the profile, `unique_percentage` divides distinct populated entries by populated entries only. The dataset uniqueness score uses all rows. Inference prioritizes Boolean text, numeric and datetime parsing, then low-cardinality categories or text. Numeric and datetime inference uses at least 80% parseability among populated values.

## Dimension calculations

All dimension scores use `round(100 × passed / checked, 2)` when a denominator is available. Each result records its status, counts, score, assigned and effective weights, summary and issue messages.

| Dimension | Checked | Passed | Special cases |
|---|---|---|---|
| Completeness | All cells | Populated cells | Includes optional fields and unfinished process stages. |
| Uniqueness | All rows | Distinct populated primary keys, or distinct rows if no key | Missing keys and extra duplicates cost one each. Full-row comparison normalizes missing tokens. |
| Validity | Each enabled check on each populated value | Values satisfying the selected format | With zero enabled validity rules, automatic checks run on inferred numeric and datetime columns. No eligible evaluations gives N/A. |
| Timeliness | Populated entries of the selected date field | Parsed instants in the inclusive UTC interval from reference minus threshold to reference | Historical or no date gives N/A. A selected field with all values missing scores zero with a warning. |
| Consistency | Each enabled comparison on each pair with both sides populated | Pairs satisfying the operator | No usable comparisons gives N/A. |
| Accuracy | Each enabled constraint on each populated cell | Values in the approved range or list | No eligible evaluations gives N/A. This measures conformity to stated rules. |

The API rejects empty and header-only uploads. When called internally with an empty frame, completeness and uniqueness return zero. A cell subject to multiple checks contributes one evaluation to each check. A diagnostic counts finding messages. The affected-value count is inside each message.

### Formats and comparisons

- Validity supports `numeric`, `datetime`, `boolean`, `email`, `non_negative`, `positive` and `non_empty_string`. Boolean tokens are true, false, yes, no, y, n, 1 and 0, ignoring case. The email check uses `^[^@\s]+@[^@\s]+\.[^@\s]+$`. A non-empty-string check skips blanks just like all other validity checks.
- Timeliness offers 1, 7, 30 or 90 days. A one-day limit is exactly 24 hours. A record 24 hours and one second old fails. Malformed, stale and future dates count as failures. Missing entries appear under completeness. Whole-day age is for display only.
- Consistency supports `<=`, `<`, `>=`, `>`, `==` and `!=` on distinct columns. When each side parses as a date at least 80% of the time, the engine compares UTC timestamps. Otherwise it attempts numeric parsing with the same threshold on both sides, then stripped text. Malformed pairs in a selected typed comparison fail. Text ordering is lexicographic. Confirm the units and date granularity before accepting a rule.
- Accuracy accepts inclusive numeric bounds with at least one endpoint, or a nonempty allowed list matched after trimming and lowercasing. A pass gives no independent evidence that a real-world fact is true.

## Overall score

1. Configure six weights in the range 0–100 and total 100. The API allows a floating-point tolerance of 0.000001. The review screen includes normalization.
2. Set the effective weight of each N/A dimension to zero. Divide every evaluated weight by the sum of evaluated weights and multiply by 100. If the evaluated weights sum to zero, distribute weight equally among those dimensions.
3. Round effective weights to two decimals. Apply the residual to the largest effective weight, breaking ties by dimension order. Compute `round(sum(score × effective_weight / 100), 2)`. If nothing is evaluated, return zero.
4. **Excellent** begins at 85, **Good** at 70 and **Needs Attention** at 50. Below 50 is **Critical**. A structural warning adds a provisional label in the dashboard.

## Cleaning and rescoring

The initial score evaluates every row. Its findings offer optional local filters. A missing primary key or entirely blank date field uses its completeness fix, so the analyst only needs to decide once. Checks without a failure produce no suggestions.

| Finding | Action |
|---|---|
| Missing values | Remove matching rows or drop the named column. The UI suggests the column when more than 50% of its values are missing. The key and selected date stay in the table. |
| Duplicate keys or full rows | Keep the first surviving occurrence in source order. With a key, leave missing keys to the completeness choice. Without a key, compare the retained columns using the same normalized blanks as scoring. |
| Invalid format, failed comparison or range/list violation | Remove rows failing that specific check. Dropping a column excludes dependent checks and prevents redundant row filtering on that column. |
| Freshness failure | Remove malformed, stale or future entries separately using the original UTC reference. |

The analyst selects fixes explicitly. **Select all fixes** uses the current choices for all eligible findings. A row filter matching every record requires manual review. Entirely missing, removable columns can still be dropped. The server blocks results with no rows, no columns or no populated data. It never invents missing values, shifts headers or edits retained measurements.

Row filters use the original failure masks. Overlaps count toward the first selected check in scoring order, independent of click order. Deduplication runs last so a valid later occurrence can survive when an earlier one fails a selected filter. Changes can expose new duplicates or affect the comparison type threshold. The cleaned dashboard shows the checks that still fail.

The server profiles the retained table again. It reuses the approved weights, enabled rules, context and scoring time. If automatic type checks applied, their columns and expected formats come from the original profile. Removed columns are absent from cell counts and their checks are listed as excluded. N/A weights are redistributed as usual. A score can decrease or stay the same, and a high score on a small subset needs a coverage review.

## Worked example

Power Connection has 302 populated cells out of 390. With a local historical plan and `Receipt No` as key, completeness is 77.44, uniqueness 100 and validity 100. Timeliness, consistency and accuracy are N/A. The active assigned weights of 25, 20 and 25 total 70. Their effective weights are 35.72%, 28.57% and 35.71% after rounding.

```text
(77.44 × 35.72 + 100 × 28.57 + 100 × 35.71) / 100 = 91.941568
Displayed score = 91.94
```

A plan can receive an Excellent badge while important fields are blank. Review evidence and coverage before making a decision.

## Local analytics v1

Each numeric summary uses finite parsed float64 values, which may round long identifiers. Missing and invalid observations are counted separately. Quantiles interpolate linearly, variance uses n−1, skew and Fisher excess use sample corrections. Histogram intervals include the left endpoint and only the last includes the right. Strict absolute sample Z above 3 and values outside Q1−1.5 IQR through Q3+1.5 IQR are informational. Union counts each position once. Missing bands partition up to 64 contiguous groups in displayed order. These aggregates never enter the grade, fixes or planner.
