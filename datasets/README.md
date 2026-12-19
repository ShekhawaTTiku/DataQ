# Data used for evaluation

The [v2 smoke tests](../backend/test_v2_smoke.py) generate synthetic CSV inputs in isolated storage. Browser journeys use synthetic fixtures. The private acceptance workbook remains optional.

## Included examples

- `demo_orders.csv` is a fictional clean control with 20 records and six columns. The addresses use the reserved `example.invalid` domain. It mirrors the clean half of `backend.validate_mvp.controlled_pair`.
- The DataQ upload screen bundles two synthetic examples inside `frontend/src/`:
  - `frontend/src/sales_orders.csv` — 20 synthetic order records with intentional missing values, malformed contact strings, duplicate keys, and reversed dates.
  - `frontend/src/inventory.csv` — 12 fictional products with distinct SKUs and no missing values.
  Both follow the exact same local upload and scoring path as a file uploaded from disk.

## Optional external inputs (excluded from clean distribution)

Automated backend and browser tests run fully offline against the synthetic fixtures above. Optional workbook and scale-benchmark scripts (`backend.validate_mvp` and `backend.benchmark`) skip or look for local files placed in this directory:

- `Data Sample.xlsx` — optional private multi-sheet evaluation workbook (SHA-256 `1a9749518415351ae5d80130359ea4a8c18ee6d52c48dd8d3bc0e936266eb0de`).
- `hourly-energy-consumption-v3.zip` — optional Kaggle Hourly Energy Consumption v3 archive (SHA-256 `76636b1d976287a0fb1f0076a1be7767e053944c7080f3b8ad145d494c81bdea`) for running `py -3.11 -m backend.benchmark` from the project root.
