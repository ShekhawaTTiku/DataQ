# DataQ requirements

DataQ lets a single analyst inspect one table, review a quality plan, score it and verify a cleaned copy. Use the [built-in examples](../README.md#built-in-demo-examples--cleaning-walkthrough) to try the workflow without provider credentials.

## Input and profiling

- Accept CSV, TXT, JSON, XML, Parquet, XLS and XLSX up to 50 MiB. Reject empty, unreadable or unsupported input. Apply format-specific expansion and decoding limits.
- Allow worksheet selection for workbooks. Keep worksheets separate and invalidate dependent results when the selection changes.
- Show a local preview, column types, missing values and distinct counts. Warn about possible header shifts. Leave original files unchanged.

## Planning and review

- Start the UI on the local baseline. Cloud planning is optional. Send only the [allowed metadata and context](architecture.md#trust-boundary) to a configured cloud provider.
- Offer [Offline AI](v3_ollama_demo.md) only when enabled. Verify the pinned local model. Never silently substitute a different planner.
- Let analysts inspect suggested checks, change weights, edit rule selections and use reusable templates. Require a fresh review after relevant edits. A draft alone must never produce a grade.

## Scoring and evidence

- Use the [Python scoring rules](scoring_logic.md) for every planner. Explain each dimension, any inapplicable checks and the effective weights.
- Keep the approved configuration, profile identity and scoring instant with the run. Reject stale or inconsistent approvals.
- Support history, comparable trends and HTML, PDF and XLSX reports. Preserve a link from each cleaned result to its source. Reject a cleaned export if the original source fails verification.

## Operational boundaries

Run on a trusted local host. The application has no multi-user authentication. Protect uploads, SQLite data, downloaded reports and saved templates. See [operations and retention](handover.md) and the [API contract](api_contract.md).

Use the [verification suites](../README.md#automated-verification-suites) to check the application in disposable storage. Cloud and real-model verification require separate opt-in.
