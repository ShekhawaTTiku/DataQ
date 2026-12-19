# DataQ

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

An analyst reviews one table at a time on a Windows machine. Someone evaluating DataQ can use either built-in example without credentials. The same review must work in a mobile browser.

## Product Purpose

Help the analyst judge whether a CSV, TXT, JSON, XML, Parquet file or Excel worksheet is fit for its intended use. Show the evidence behind the score and the cost, in lost records or fields, of cleaning a copy.

## Operating Context

The React wizard shares a FastAPI origin in the local demo. People move from file inspection to business context, approve a scoring blueprint and inspect results. They can change the plan or compare and download a filtered copy. Starting over leaves stored files and runs on the host.

## Capabilities and Constraints

- The [requirements](docs/requirements.md) define formats, limits, five context questions and six dimensions. The [scoring reference](docs/scoring_logic.md) defines every denominator.
- A local planner works offline. Optional cloud planning receives only the [allowed metadata and answers](docs/architecture.md#trust-boundary). The server always scores and cleans locally.
- Keep raw cells behind an explicit preview. Preserve warning states, approval, navigation locks, explicit fix selection, retained counts and saved settings.
- The browser renders server results. Avoid promises about the correctness of the original data or a guaranteed improvement from cleaning.

Local statistics and outlier evidence support review. Rule Studio and saved templates require explicit approval. History preserves wizard drafts and offers comparison and report downloads from saved evidence.

## Evidence on Hand

The public walkthrough uses the synthetic CSV files in `frontend/src/`. Acceptance workbooks, stored runs and local settings are private.

## Accessibility & Inclusion

Target WCAG 2.2 AA. Support keyboard operation, a visible alternative to dropping a file, reduced motion, narrow viewports, understandable errors and non-color evidence for every result.
