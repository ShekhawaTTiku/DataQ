# System architecture

Local analytics snapshots accompany profiles and saved runs. Template versions persist independently of source retention. Report renderers read saved evidence. History projects summary fields and uses filter-bound cursors. See [ADRs 022–025](decisions.md).

The React wizard uses one FastAPI origin in demo mode. FastAPI reads files with Pandas and OpenPyXL, persists metadata in SQLite and runs all score calculations locally. Optional providers return a typed proposal. A human can adjust its weights and enable or disable each proposed rule.

## Data flow

```mermaid
flowchart LR
    subgraph Computer["Analyst's Windows computer"]
        A["CSV or XLSX"] --> B["Upload and SHA-256"]
        B --> C["Select sheet and profile"]
        C --> D["Review preview and answer questions"]
        D --> E{"Cloud selected and metadata suitable?"}
        E -->|No| F["Local template"]
        G["Validate rules and weights"] --> H["Review, toggle and approve"]
        F --> G
        H --> I["Verify file, sheet, context and rules"]
        B --> J[("Local upload directory")]
        J --> I
        I --> K["Python checks every row"]
        K --> L[("SQLite history")]
        L --> M["Scorecard and column findings"]
        M --> P["Select fixes from the original score"]
        P --> Q["Verify source and filter a local copy"]
        Q --> R["Reprofile and score with the original approval"]
        R --> S["Save linked run and compare results"]
        S --> T["Replay verified selection for CSV or XLSX download"]
    end
    E -->|Allowlisted metadata only| N["Gemini"]
    N -->|Typed proposal| G
    N -->|Missing key or failure| O["Groq"]
    O -->|Typed proposal| G
    O -->|Missing key or failure| F
```

## DataQ interface

Vite bundles Archivo Variable, IBM Plex Mono, the application mark and two synthetic examples. The browser loads them from the app origin. Selecting an example creates a CSV file in the browser and uses the same upload endpoint as a file from disk. Both paths create a stored dataset. The [design system](../DESIGN.md) sets the presentation rules. The shared column filter changes only the rendered list. The profile and scoring engine continue to use the full table.

The four steps share the active dataset, context and approved plan. The header shows whether cloud planning is enabled. The blueprint records the planner that actually supplied the rules. Changing the worksheet or context invalidates subsequent results. After scoring, **Review fixes** focuses the checklist below the score. The client retains the original result while displaying a cleaned run, so **Change fixes** starts again from the same original. See [ADR-020](decisions.md#adr-020--proof-sheets-interface).

## Trust boundary

| Stays on the computer | May go to a planner with cloud mode enabled |
|---|---|
| Raw uploads, cell values, preview, filenames, sheet names, sample rows, min/max and overall missing rate | Row and column counts |
| File digest, storage paths, warnings, saved scores and issue details | Per-column name, inferred type, null count and percentage, unique count and percentage |
| Local rules and human edits after planning | Domain and purpose including optional custom domain, key, date, freshness and optional rule notes |

The browser sees up to ten preview rows after a local upload. The stored profile omits the preview but may contain sensitive bounds and headings. Headers and answers may themselves be private. The application checks common sensitive patterns before contacting either provider and uses local planning when a match occurs. Pattern checks cannot recognize every personal name or business secret. Analysts should choose local mode whenever the metadata itself must remain private. Both SDKs receive the same allowlisted data. Provider failures expose only a generic reason or HTTP status.

### Planning and review

The [Offline AI planner](v3_ollama_demo.md) requires a server opt-in and an explicit choice in the UI. FastAPI verifies the local model identity and uses a bounded summary of the selected profile. A failed request stops planning. The analyst can change rules and preview them without another model call. The server validates a fingerprint of the current review before saving a score. History and report downloads use saved evidence and do not require Ollama.

- The abstract `LLMProvider` interface defines a typed blueprint generator. Gemini uses Google Gen AI with `gemini-4-hydrogen`, JSON schema output and the configured thinking level. No sampling settings or thinking budget are supplied.
- Groq uses `openai/gpt-oss-120b`. Its schema builder resolves references, lists every key as required and forbids additional properties for each object. Groq has no client retries and a 4,096-token completion budget. Each provider has a configurable timeout. The entire chain may take longer than a single timeout.
- Rules must reference current columns. The filter rejects self-comparisons, empty ranges, reversed bounds and empty lists, removes exact duplicate suggestions and limits cloud plans to twelve checks. Proposals still require business review. The local plan covers numeric, date, Boolean and email formats. Business notes do not generate local comparison or accuracy rules.
- The UI resets dependent state on a new profile. Changing context or mode blocks a stale plan. Weight or rule edits invalidate the visible report. The API independently checks the upload, current sheet, original answers and rule definitions before scoring. It also detects sheet changes during a provider request.

## Storage

```mermaid
erDiagram
    DATASETS ||--o{ BLUEPRINTS : has
    DATASETS ||--o{ QUALITY_RUNS : records
    BLUEPRINTS ||--o{ QUALITY_RUNS : produces
    DATASETS {
        string id PK
        string file_path
        string file_sha256
        string selected_sheet
        text available_sheets_json
        text profile_json
    }
    BLUEPRINTS {
        string id PK
        string dataset_id FK
        string source_sheet
        string provider_used
        text questionnaire_json
        text weights_json
        text rules_json
    }
    QUALITY_RUNS {
        string id PK
        string dataset_id FK
        string blueprint_id FK
        float overall_score
        datetime created_at
        text approved_config_json
        text dimension_scores_json
        text column_diagnostics_json
    }
```

The diagram shows selected fields. [database.py](../backend/database.py) defines all fields. A dataset has one current profile and may have multiple blueprints, each with planner identity, fallback reason and rationale. A score operation appends a run containing the exact approved request, source identity, SHA-256, warnings, version, UTC clock and results. Selecting another worksheet changes the current profile. Existing runs retain their own settings.

Startup creates missing tables and adds missing SQLite columns using schema inspection. Legacy runs remain readable with `approved_config = null`. Re-upload an old source or reselect its worksheet before new planning. The digest detects modified input bytes on scoring or reselection. Local storage is ordinary SQLite and files with no automatic purge. Use the [handover procedure](handover.md) for backups, retention and restore.

V2 adds five tables without rebuilding the v1 tables. `dataset_analysis` stores one current profile identity, schema fingerprint and effective reader per dataset. An empty analytics snapshot is recorded as JSON null until the analytics phase. `blueprint_details` binds each new proposal to that profile and stores origin metadata. `run_details` stores the immutable summary linked to its saved run, including historical sheet, source identity and dimension results. The independently retained `blueprint_templates` and `blueprint_template_versions` tables reserve versioned defaults for the later template phase.

Startup backfills missing run summaries in batches of 100 using insert-if-absent. Historical approval settings determine the sheet and source, and unknown legacy evidence remains null. Existing verified profiles acquire a profile identity on demand after verifying their bytes and ordered schema. Uploads, new profiles, blueprints and runs commit with their linked details. Short SQLite write transactions recheck the active profile identity and digest after parsing or planning. Retention removes dependent details before their parent records and restores a staged source if the transaction fails. Independent saved templates and their notes survive source deletion.

### Cleaned copies

The score engine attaches aggregate suggestions to dimension issues. During cleaning a local callback receives each failing row mask directly from that engine. [cleaning.py](../backend/cleaning.py) applies the selected filters, counts overlaps once and deduplicates last. The server rebuilds the profile and stores a new `QualityRun` against the same dataset and blueprint. Its approval includes the source run ID, actions, removal counts, retained row position digest, filename and excluded checks. The scoring clock remains the original reference while the new run records its own creation time.

Download reconstructs the table from the verified original upload and the saved actions. It checks the source digest, worksheet, original score and reproduced summary, including the retained row positions. The application keeps no second permanent raw file, row masks or cleaned preview in SQLite. The browser receives the table on download. Neither endpoint calls a planner. See [ADR-018](decisions.md#adr-018--clean-copies-from-verified-scores).

The local format registry covers CSV, XLSX, XLS, TXT, JSON, XML and Parquet. All operations use the same normalized table and saved reader settings. Verified operations parse a temporary bounded copy of the bytes hashed during verification. XLS exports a values-only XLSX worksheet, while TXT, JSON, XML and Parquet export the retained flat table as UTF-8 BOM CSV. The original CSV and XLSX output conventions and scoring version remain the same.

## Processes

- **Demo** runs `backend.demo` on loopback, reserves the chosen port, selects separate demo storage, loads the built React assets from `frontend/dist` and opens the browser when health responds.
- **Normal** Uvicorn uses configured storage. At import, `backend.main` registers the SPA only when the build is present. Unknown API paths return JSON 404. The React development server proxies `/api` to the backend.
- **Tests** use independent temporary directories, SQLite databases and ports. The normal browser suite removes provider keys from the app environment. Explicit live tests validate the reviewed workbook's digest.
- **Limits** include one local analyst, memory-bound file parsing, a maximum original size of 50 MiB and a 512 MiB workbook expansion guard. The service has no multi-user authentication, queue or high-availability layer.
