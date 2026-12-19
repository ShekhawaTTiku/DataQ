# Handover and operations

Back up the matching SQLite store and uploads together while the service is stopped. Keep demo and standard stores separate. Saved template defaults, including notes, survive source removal. Report exports use snapshots while cleaned downloads still require the upload. See [v2 progress](v2_progress.md).

## Before a demonstration

1. Keep the workspace on a trusted Windows machine. A release copy needs the system Python 3.11 launcher and installed requirements. Use the [setup guide](../README.md).
2. Build the frontend and start it from the repository root with `py -3.11 -m backend.demo`. If the browser does not open, visit [the local application](http://127.0.0.1:8000). Keep the console open while presenting.
3. Try **Sales orders** with local planning and `order_id` to demonstrate [cleaning](../README.md#built-in-demo-examples--cleaning-walkthrough). For a clean control, use **Product inventory** with `sku`. It scores 100 under the local plan. If the private workbook is available and approved for the audience, switch to Power Connection for the main example.
4. Keep previews collapsed. Do not open the configuration file, developer tools, upload storage or the SQLite database on a shared screen.
5. Press Ctrl+C in the console after the demonstration. The server closes. History remains on disk.

## Storage and backups

| Mode | Default SQLite file | Default uploaded files | Inventory command |
|---|---|---|---|
| Demo | `data_quality_demo.db` | `backend/uploads/demo/` | `py -3.11 -m backend.retention --demo` |
| Standard Uvicorn | `data_quality.db` | `backend/uploads/` | `py -3.11 -m backend.retention` |

The standard mode reads `DATABASE_URL` and `UPLOAD_DIR` from the environment or root `.env`. Demo mode overrides just those storage settings. Both may read local provider keys. The demo folder is inside the normal default upload tree, so a full backup of that tree includes demo uploads too.

Stop the app before taking a consistent backup. Copy the matching database, any SQLite sidecars and the corresponding upload files to an authorized protected location. Keep credentials separate. To restore, stop the application, preserve the current copy, then restore a matched database and upload set at the same paths. Paths are stored as absolute paths. Re-upload files after moving an installation to a different location.

Normal startup adds missing SQLite columns. The upgrade was exercised twice against a disposable copy of the existing database. All 52 datasets, 60 blueprints and 61 saved runs survived. Each legacy report returned the original score with null approval settings. The original database was unchanged during validation.

## Retention

An upload and its reports persist until deliberately removed. Resetting the wizard or closing the browser preserves them. To identify one run, expand **Saved run settings** on the dashboard and record the dataset and run IDs. Scoring the same upload again creates another run. The dataset ID covers all worksheets and every linked run in that upload.

Cleaning saves a separate run with the chosen actions. Record its run ID to [download the cleaned table later](api_contract.md#clean-and-download). The application rebuilds downloads from the original upload. Deleting the dataset removes this ability. Copies already saved by the browser are separate files and require their own retention controls.

Use the appropriate inventory command above. For a read-only preview of a demo upload, run the following in the root and paste the dataset UUID at the prompt.

```powershell
$dataset = Read-Host "Dataset ID"
py -3.11 -m backend.retention --demo --dataset-id "$dataset"
```

Inspect the byte size and linked counts. **Deletion is permanent.** With the server stopped and a verified backup, append `--delete` to that exact command only if authorized to remove the upload, its profiles, blueprints and all linked runs. Omit `--demo` for standard storage. This utility never deletes the original file chosen in the upload dialog. If a `.pending` file exists after an interrupted deletion, keep the server stopped and compare the database and backup before restoring anything.

## Recovery guide

| Symptom | Next action |
|---|---|
| A different Python is selected | Run `py -3.11 --version` and install the root requirements with that interpreter. |
| Port already occupied | Use `py -3.11 -m backend.demo --port 8010`. Visit the printed URL. |
| Interface missing or stale | Run `npm ci` followed by `npm run build` in `frontend`. Restart the server. |
| Cloud planning disabled | A key is absent or the health check failed. The local plan needs no keys. To configure cloud planning privately, use the example environment file and restart. |
| HTTP 429, provider timeout or outage | Review the provider badge. Continue with local planning for a predictable demo. |
| Possible header shift | Confirm the mapping against the original export. Obtain a corrected file before acting on field-level findings. |
| Weight total differs from 100 | Click **Normalize to 100%** and review every effective weight after scoring. |
| File missing, sheet changed or context stale | Select the intended worksheet, regenerate the plan or re-upload the source. |
| Cleaning would leave no populated data | Clear some row filters. Consider dropping an incomplete optional column after reviewing how much useful data it contains. |
| Dates appear inconsistent | Check timezone, precision, source locale and freshness selection. A date without a time can compare as midnight. |
| Large workbook is slow | Wait for profiling to finish. Export the relevant sheet to CSV if the workbook is memory intensive. |
| An earlier report is needed | Use the saved dataset and run IDs with the [GET endpoint](api_contract.md). The UI has no history browser. |

## Distribution

The GitHub checkout contains the source and synthetic examples. Install the dependencies and build the interface as described in the [README](../README.md#4-build-the-frontend-interface). Use the built-in examples for public demonstrations.

The original MVP v1 ZIP includes the source, locked frontend dependencies manifest, prebuilt DataQ interface with two built-in examples, example configuration, two standalone demonstration CSVs and handover materials. It excludes keys, local databases, upload directories, raw workbook data, Kaggle downloads, package caches and installed dependencies. This file was produced for local handover. The public checkout includes aggregate evaluation results and schema examples. Check the data owner's sharing rules before distributing any internship evidence.
