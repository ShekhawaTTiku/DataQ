# Data used for evaluation

The [v2 smoke tests](../backend/test_v2_smoke.py) generate synthetic CSV inputs in isolated storage. Browser journeys use synthetic fixtures. The private acceptance workbook remains optional.

## Included examples

- `demo_orders.csv` is a fictional clean control with 20 records and six columns. The addresses use the reserved `example.invalid` domain. It mirrors the clean half of `backend.validate_mvp.controlled_pair`.
- The DataQ upload screen bundles two synthetic examples inside `frontend/src/`:
  - `frontend/src/sales_orders.csv` — 20 synthetic order records with intentional missing values, malformed contact strings, duplicate keys, and reversed dates.
  - `frontend/src/inventory.csv` — 12 fictional products with distinct SKUs and no missing values.
  Both follow the exact same local upload and scoring path as a file uploaded from disk.

## Local evaluation files

Use only authorized local inputs for optional workbook checks and benchmarks. Keep all private files outside Git. This directory ignores additional files by default. The sample CSV above and this guide are the only public files here.

The optional scripts [validate_mvp](../backend/validate_mvp.py) and [benchmark](../backend/benchmark.py) describe the file formats and validation checks. Keep generated reports local and review their contents before sharing.
