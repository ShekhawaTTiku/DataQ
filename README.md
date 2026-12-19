<div align="center">

<h1><img alt="DataQ" src="docs/test-artifacts/dataq-logo.png" width="238"></h1>

### Hybrid AI & Deterministic Data Quality Auditing Platform

*Profile seven table formats locally, plan domain-aware rules without exposing raw rows, score six data quality dimensions in Python, and export verified cleaned copies.*

[![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![React](https://img.shields.io/badge/React-Web%20App-149ECA?style=for-the-badge&logo=react&logoColor=white)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-Frontend-3178C6?style=for-the-badge&logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Pandas](https://img.shields.io/badge/Pandas-Scoring%20Engine-150458?style=for-the-badge&logo=pandas&logoColor=white)](https://pandas.pydata.org/)
[![SQLite](https://img.shields.io/badge/SQLite-Local%20History-003B57?style=for-the-badge&logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![LLM APIs](https://img.shields.io/badge/LLM-Gemini%20%7C%20Groq-6C63FF?style=for-the-badge)](#-provider-configuration)

**[Overview](#-overview) · [Features](#-features) · [How It Works](#-how-it-works) · [Setup](#-installation) · [Usage](#-usage) · [Privacy](#-data-and-privacy)**

</div>

---

## ✨ Overview

**DataQ** (`v2.0.0`) is a local-first web application for auditing tabular datasets across six enterprise data quality dimensions: **Completeness**, **Uniqueness**, **Validity**, **Timeliness**, **Consistency**, and **Accuracy**.

Instead of letting an external language model compute scores or inspect raw records, DataQ separates **blueprint planning** from **deterministic scoring**. You inspect the worksheet locally, answer five business-context questions, optionally ask Gemini or Groq for a typed validation blueprint (or run completely offline with the local baseline), adjust weights and rules, and let auditable Python math evaluate every row. When issues are found, you can select fixes interactively to build, re-score, and download a clean copy without altering the original file.

| 📁 Input | 🎯 Context & Plan | 🧮 Deterministic Score | 🧹 Clean & Export |
|:---:|:---:|:---:|:---:|
| CSV, XLSX, XLS, TXT, JSON, XML or Parquet up to 50 MiB | 5-question context form + human-reviewed blueprint | Reproducible 6-dimension Python math with N/A handling | Selective row/column fixes, before/after comparison & `_cleaned` export |

<div align="center">

![DataQ upload workspace with built-in sample datasets](docs/test-artifacts/dataq-start.png)

[Phone layout](docs/test-artifacts/dataq-mobile.png) · [Design system](DESIGN.md) · [Architecture](docs/architecture.md)

</div>

---

## 🚀 Features

- **Local evidence and reuse.** Inspect statistics, missing values and outlier candidates. Author checks in Rule Studio or reuse a versioned template locally. Open History for trends and offline PDF, HTML and XLSX reports. See the [v2 verification log](docs/v2_progress.md) for limitations.

- 📂 **Local Profiling (seven formats):** Handles UTF-8/Latin-1 fallbacks, files up to **50 MiB** (with a 512 MiB workbook expansion guard), multi-sheet Excel selection, a searchable/expandable column profile ledger (tested on 194-column tables), and a collapsed-by-default 10-row preview.
- 🧽 **Real-World Export Hardening:** Treats Unicode non-breaking spaces (`\xa0`) and blank sentinel tokens (`N/A`, `na`, `null`, `-`) consistently as missing values, guards numeric identifiers from epoch-date misparsing, and emits non-blocking header-shift warnings on shifted SAP/MIS exports.
- 🧭 **Progressive 4-Step Wizard:** Guides analysts from **Upload & Profile** → **Dataset Context** (compulsory domain/purpose gating + optional key/date/freshness questions + custom `"Other"` domain prompt guardrail) → **Blueprint Review** → **Quality Dashboard**.
- 🤖 **Local Baseline + Privacy-Safe Cloud Planning:** Works 100% offline using deterministic local checks, or uses **Google Gemini (`gemini-4-hydrogen`)** with automatic **Groq (`openai/gpt-oss-120b`)** strict-JSON fallback—automatically reverting to local planning if sensitive column headers are detected.
- 🎛️ **Human-in-the-Loop Blueprint Review:** Shows the planner origin (`Planned by Gemini`, `Planned by Groq`, or `Planned on this computer`), lets analysts edit weights with one-click **Normalize weights**, and toggles validity, consistency, and accuracy rules before scoring.
- 📐 **Deterministic 6-Dimension Engine:** Re-normalizes weights automatically when dimensions are `not_applicable` (`N/A`), classifies dataset health (`Excellent`, `Good`, `Needs Attention`, `Critical`), binds each run to file SHA-256 and UTC reference time, and detects stale approvals.
- ✨ **Post-Score Cleaning & Export:** Links findings directly to **Clean a copy**, prevents empty outputs, protects chosen key and date columns, saves linked runs for side-by-side comparison, and downloads `<name>_cleaned.csv` or single-sheet `<name>_cleaned.xlsx`.
- 💾 **Isolated Demo & CLI Retention:** Runs a self-contained loopback demo mode (`backend.demo`) with separate SQLite/upload storage and provides a safe read-only-by-default cleanup utility (`backend.retention`).

---

## 🔄 How It Works

```text
React / TypeScript Wizard (Vite build served by FastAPI on 127.0.0.1:8000)
        │
        ▼
Upload CSV / XLSX (<= 50 MiB, SHA-256 digest)
        │
        ▼
Select Worksheet & Profile locally (Pandas + OpenPyXL, \xa0 & shift checks)
        │
        ▼
5-Question Context Form (Domain, Purpose, Key, Date, Freshness, Rule Notes)
        │
        ├── Local mode or sensitive header match ──────────────────────┐
        │                                                              ▼
        └── Cloud planning enabled (Allowlisted schema metadata) ──▶ Blueprint
                │                                                   Post-Processor
                ├── Primary: Gemini (gemini-4-hydrogen) ──────────────┤ (sum=100%,
                │     └── Error / Timeout / Missing Key               │  strip invalid
                │           └── Fallback: Groq (gpt-oss-120b) ────────┤  columns/rules)
                └─────────────────────────────────────────────────────┘
                                                                       │
                                                                       ▼
Human-in-the-Loop Blueprint Review (Adjust Weights & Toggle Validation Rules)
        │
        ▼
Deterministic Python Scoring Engine (6 Dimensions + Column Diagnostics + SQLite Run)
        │
        └── Review fixes ──▶ Filter Copy & Re-score ──▶ Download _cleaned CSV / XLSX
```

External model APIs **never** receive raw dataset rows, text samples, preview tables, filenames, worksheet names, or numeric/date min-max bounds.

---

## ⚙️ Requirements

- **Python 3.11** (tested with system Python `3.11.9`; `requirements.txt` installs directly into system Python)
- **Node.js 24** & **npm** (tested with Node `24.20.0` / npm `11.19` for frontend compilation and Vitest/Playwright checks)
- **Local Google Chrome** (only required when running the Playwright E2E suite)
- **Optional API Keys:** Gemini and/or Groq API keys if you want cloud blueprint planning (not required for offline/local usage or automated tests)

---

## 📦 Installation

### 1. Clone the Repository

```powershell
git clone https://github.com/ShekhawaTTiku/DataQ.git
cd DataQ
```

### 2. Install Backend Dependencies

```powershell
py -3.11 --version
py -3.11 -m pip install -r requirements.txt
```

### 3. Configure Environment Variables (Optional)

No API keys are required to run DataQ in **Local baseline** mode. To enable optional cloud planning, copy `.env.example` to `.env` and fill in your credentials locally (never commit `.env`):

```dotenv
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-4-hydrogen
GEMINI_THINKING_LEVEL=MEDIUM

GROQ_API_KEY=your_groq_api_key_here
GROQ_MODEL=openai/gpt-oss-120b

LLM_TIMEOUT_SECONDS=45
GROQ_TEMPERATURE=0.0

APP_ENV=development
DATABASE_URL=sqlite:///./data_quality.db
UPLOAD_DIR=./backend/uploads
MAX_UPLOAD_MB=50
```

### 4. Build the Frontend Interface

Build the React/TypeScript UI into `frontend/dist/` before starting `Start Demo.cmd` or `backend.demo`:

```powershell
cd frontend
npm ci
npm run build
cd ..
```

---

## ▶️ Usage

### Single-Command Demo Mode

Start the compiled single-origin app (`http://127.0.0.1:8000`) with isolated demo storage (`data_quality_demo.db` and `backend/uploads/demo/`):

```powershell
py -3.11 -m backend.demo
```

Useful flags: `--port 8010` to avoid port collisions, or `--no-browser` for headless launch.

### Standard Server / Development Mode

To run the standard server serving compiled static assets from `frontend/dist/`:

```powershell
py -3.11 -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

For active frontend development with hot reload (`http://127.0.0.1:5173`, proxying `/api` to `:8000`):

```powershell
# Terminal 1
py -3.11 -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000

# Terminal 2
cd frontend
npm run dev
```

### Built-In Demo Examples & Cleaning Walkthrough

1. Open **Upload & Profile** and pick **Sales orders** under *Try a sample dataset* (20 synthetic order rows with missing values, malformed contact strings, duplicate keys, and reversed dates).
2. In **Context**, choose **Sales / CRM**, enter `"Check order tracking"` as the purpose, expand **Optional questions**, set Primary Key to `order_id`, leave cloud AI unchecked, and choose **Generate local blueprint**.
3. Click **Run quality checks** to inspect the **`96.89`** baseline score and **`Review fixes (6)`**.
4. Choose **Review fixes**, test selective cleanup (removing missing-email rows gives **`97.13`**) or **Select all fixes** (retains 13 complete rows and raises the score to **`100.00`**), then download `sales_orders_cleaned.csv`.
5. Pick **Product inventory** with `sku` for a clean **`100.00`** control comparison.

<div align="center">

![Sales orders dashboard and cleaning checklist](docs/test-artifacts/dataq-sales.png)

[View the cleaned score and the full change breakdown](docs/test-artifacts/dataq-cleaned.png)

</div>

### Automated Verification Suites

All automated verification suites run against isolated temporary SQLite databases and temporary upload directories (no live LLM quota consumed by default):

```powershell
# Backend verification and regression/cleaning tests
py -3.11 backend/verify_backend.py
py -3.11 -m unittest backend.test_release backend.test_cleaning

# Frontend unit tests & production build
cd frontend
npm test
npm run build

# Offline Playwright Chromium E2E tests
npm run test:e2e
```

A public checkout runs the bundled synthetic fixtures. Tests that require the local internship workbook skip when it is absent.

---

## 🧠 Provider Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | `""` | Google GenAI key for primary blueprint planning (`gemini-4-hydrogen`) |
| `GEMINI_MODEL` | `gemini-4-hydrogen` | Primary Gemini model ID |
| `GEMINI_THINKING_LEVEL` | `MEDIUM` | Gemini 4 reasoning level (`LOW`, `MEDIUM`, `HIGH`, `XHIGH`) |
| `GROQ_API_KEY` | `""` | Groq key used automatically when Gemini fails or is unconfigured |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Strict JSON Schema fallback model (`max_completion_tokens=4096`) |
| `LLM_TIMEOUT_SECONDS` | `45` | Request timeout enforced on provider API calls (`1–180`) |
| `GROQ_TEMPERATURE` | `0.0` | Sampling temperature passed to Groq fallback |
| `DATABASE_URL` | `sqlite:///./data_quality.db` | SQLite storage location (`backend.demo` overrides to `data_quality_demo.db`) |
| `UPLOAD_DIR` | `./backend/uploads` | Local upload storage path (`backend.demo` uses `./backend/uploads/demo`) |
| `MAX_UPLOAD_MB` | `50` | Maximum allowed file size (`1–50` MiB) |

Defaults are defined in [backend/config.py](backend/config.py). Sensitive column names or questionnaire patterns automatically route requests to the local baseline instead of calling cloud APIs.

---

## 📁 Project Structure

```text
DataQ/
├── backend/
│   ├── main.py                # FastAPI REST API, CORS & compiled frontend/dist SPA serving
│   ├── config.py              # Pydantic settings loader reading local root .env
│   ├── database.py            # SQLAlchemy 2.0 ORM models + additive SQLite migrations
│   ├── schemas.py             # Pydantic v2 request/response contracts & locked rule Enums
│   ├── profiler.py            # CSV/XLSX parser, multi-sheet inspector, \xa0 & shift checks
│   ├── llm_service.py         # LLMProvider ABC, GeminiProvider, GroqProvider & local baseline
│   ├── scoring.py             # Deterministic 6-dimension scoring engine & diagnostics
│   ├── cleaning.py            # Verified post-score filtering, re-scoring & CSV/XLSX export
│   ├── demo.py                # Isolated loopback demo launcher
│   ├── retention.py           # Read-only-by-default dataset inspection & removal CLI
│   ├── verify_backend.py      # Core 5-suite backend verification script
│   ├── test_cleaning.py       # Post-score cleaning & export regression tests
│   ├── test_release.py        # Offline regression suite across scoring, privacy & contracts
│   ├── validate_mvp.py        # Optional workbook validation & shared controlled-pair fixture
│   ├── benchmark.py           # Optional large-CSV profiling benchmark script
│   └── uploads/               # Local uploaded datasets (.gitkeep tracked; uploads gitignored)
├── frontend/
│   ├── public/                # Local OFL licenses for Archivo Variable and IBM Plex Mono
│   ├── src/
│   │   ├── App.tsx            # 4-step gated wizard with scroll reset & sheet-switch resets
│   │   ├── api.ts             # Typed REST fetch client
│   │   ├── types.ts           # Shared TypeScript interfaces matching backend schemas
│   │   ├── sales_orders.csv   # Built-in sample dataset with intentional defects
│   │   ├── inventory.csv      # Built-in clean sample dataset
│   │   ├── components/        # UploadStep, ContextStep, BlueprintStep, DashboardStep, CleaningPanel & UI primitives
│   │   ├── dev/               # Development-only /__system design token gallery
│   │   └── __tests__/         # Vitest + React Testing Library unit & integration tests
│   ├── e2e/                   # Playwright Chromium end-to-end test suites & isolated runner
│   ├── tests/                 # Playwright design guards, motion, download & recovery checks
│   ├── dist/                  # Generated by `npm run build` (gitignored; served by FastAPI)
│   ├── package.json
│   ├── package-lock.json
│   └── vite.config.ts
├── scripts/
│   ├── design-lint.mjs        # Verifies frontend CSS/TSX tokens against DESIGN.md on build
│   └── design-preview.mjs     # Optional design token JSON exporter
├── datasets/
│   ├── demo_orders.csv        # Fictional clean control dataset for API examples & tests
│   └── README.md              # Notes on bundled examples & optional external benchmarks
├── docs/                      # Architecture, API contract, scoring logic, ADRs, E2E report & handover
├── DESIGN.md                  # Redline design system & YAML token contract
├── PRODUCT.md                 # Product scope, capabilities & privacy constraints
├── Start Demo.cmd             # One-click Windows demo launcher
├── .env.example               # Environment variable template (local .env stays gitignored)
├── .gitignore
└── requirements.txt           # Python 3.11+ dependencies
```

---

## 🔐 Data and Privacy

| Stays Strictly Local | May Go to Cloud Planners (When Enabled) |
|---|---|
| Raw files, row records, preview tables, filenames, sheet names | Aggregate row and column counts |
| Numeric/datetime min-max bounds, overall missing %, file SHA-256 digests | Per-column names, inferred types, null counts/%, distinct counts/% |
| Approved run configurations, local edits, scores & issue diagnostics | Context questionnaire fields (domain, purpose, key/date hints, rule notes) |

- Preview rows are only displayed locally in the browser (collapsed by default) and are never written to the LLM prompt.
- Uploaded files and quality reports persist locally in SQLite until removed cleanly with the [retention utility](docs/handover.md#retention) (`py -3.11 -m backend.retention --dataset-id <UUID> --delete`).

---

## ⚠️ Limitations

| Area | Current Scope |
|---|---|
| Deployment model | Designed for a single trusted local analyst on loopback; no multi-user auth or background queue. |
| Memory & size cap | Pandas/OpenPyXL parsing runs in memory, capped at **50 MiB** per upload (512 MiB expanded XLSX limit). |
| Shifted exports | Structural 1-column header offsets emit non-blocking warnings without mutating source column headers. |
| AI planning | Proposed weights and rules are domain suggestions that require human review before scoring. |
| Accuracy checks | Rule bounds and allowed-value lists validate formatting/range conformance, not external ground truth. |

---

## 🛠️ Technologies Used

| Technology | Purpose |
|---|---|
| **React / TypeScript / Vite** | Typed 4-step wizard interface and compiled production bundle |
| **Tailwind CSS / Lucide / Archivo Variable / IBM Plex Mono** | [Responsive design system](DESIGN.md), local icons and bundled typography |
| **FastAPI / Uvicorn** | REST API backend, input validation, and single-origin SPA serving |
| **SQLite / SQLAlchemy 2.0** | Local persistence across datasets, blueprints, and quality runs |
| **pandas / NumPy / OpenPyXL / defusedxml** | CSV/XLSX ingestion, profiling, deterministic 6-dimension math, and exports |
| **google-genai / groq / Pydantic v2** | Strict schema-enforced cloud blueprint planning with local deterministic fallback |
| **Vitest / React Testing Library / Playwright** | Component, integration, and automated Chromium end-to-end testing |

---

## 📚 Documentation

- [Project Map & Reading Order](docs/00_context_index.md)
- [Requirements](docs/requirements.md) · [Architecture](docs/architecture.md) · [API Contract](docs/api_contract.md) · [Scoring Logic](docs/scoring_logic.md)
- [Architectural Decision Records (`ADR-001`–`ADR-021`)](docs/decisions.md)
- [Release E2E Test Report](docs/e2e_test_report.md) · [Handover & Operations](docs/handover.md)

---

## 👤 Maintainer

**Digvijay Singh Shekhawat**

[![GitHub](https://img.shields.io/badge/GitHub-@ShekhawaTTiku-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/ShekhawaTTiku)

---

<div align="center">

*Built with React, TypeScript, FastAPI, pandas, and deterministic quality checks.*

</div>
