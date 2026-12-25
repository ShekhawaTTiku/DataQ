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

## Privacy and recovery

DataQ sends a bounded summary and your context to the local service. Keep sensitive details out of headings and notes. Local operation alone does not establish machine-wide network isolation.

- If the model is missing or its digest differs, check the approved local installation. Keep the identity checks in place.
- For service or GPU errors, inspect local service status and sanitized logs. Keep raw prompts, replies, file paths and run identifiers out of public issues.
- If a sheet or profile changes, generate a fresh draft. If a review changes, preview the new selection before approval.
- If local AI is unavailable, you can explicitly return to the baseline. DataQ never silently changes providers on an offline request.

The [API examples](api_contract.md#opt-in-offline-ai-local-ollama) cover planning and approval. The [operations guide](handover.md) covers storage and cleanup.
