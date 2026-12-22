# DataQ v3 offline AI setup and verification

22 December 2026. Native Windows Ollama 0.40.25 installed successfully on the target laptop. This is the Phase 1 environment setup and initial model comparison. See the [v3 roadmap](../v3doc/v3_implementation_plan.md).

## Installation

- Windows 11 Home, Intel i5-11400H, 16 GB RAM, NVIDIA RTX 3050 Laptop GPU (4 GB VRAM), driver 621.24.
- Application: `D:\Ollama\app\ollama.exe` (approximately 4.0 GB installed).
- Models: `D:\Ollama\models` (approximately 5.82 GB combined).
- Installer, installation/pull logs and synthetic benchmark JSON: `D:\Ollama\setup`.
- Installer was obtained from the official Ollama Windows download and verified against the published v0.40.25 SHA-256 checksum. Windows Authenticode reported a valid Ollama Inc. signature. Installation exited with code 0.
- Both Ollama model pulls verified the blob digests and completed successfully.
- Remaining D: drive space at the final check was approximately 76.36 GiB.

| Model | Ollama model identifier | Digest prefix | Download size |
|---|---|---|---:|
| Qwen3 4B Instruct | `qwen3:4b-instruct` | `0edcdef34593` | 2.50 GB |
| Qwen3.5 4B | `qwen3.5:4b-q4_K_M` | `d8b0f5e9760c` | 3.32 GB |

## Persisted local settings

All settings were saved as Windows user environment variables. The running Ollama server log confirmed their effective values.

| Setting | Value |
|---|---|
| OLLAMA_MODELS | `D:\Ollama\models` |
| OLLAMA_HOST | `127.0.0.1:11434` |
| OLLAMA_NO_CLOUD | `1` |
| OLLAMA_CONTEXT_LENGTH | `4096` |
| OLLAMA_MAX_LOADED_MODELS | `1` |
| OLLAMA_NUM_PARALLEL | `1` |
| OLLAMA_FLASH_ATTENTION | `1` |
| OLLAMA_KV_CACHE_TYPE | `q8_0` |

Flash Attention and the 8-bit context cache reduce memory pressure. They were tried on the laptop with both models before being persisted. The application remains installed with its Windows startup shortcut and the user's PATH includes its installation directory. For the current session the native server was started directly after the tray application's server restart timed out. Verify availability with `ollama list` in a new PowerShell window, or start the server manually if required:

```powershell
& 'D:\Ollama\app\ollama.exe' serve
```

The default endpoint is `http://127.0.0.1:11434`. It was confirmed running after both final smoke tests. Both models were unloaded afterward to release memory.

## Initial DataQ blueprint test

The same synthetic 5,000-row sales profile, questionnaire, DataQ system prompt and current `BlueprintLLMOutput` Pydantic JSON schema were submitted directly to the local Ollama API. The input contained aggregate metadata, explicit business rules and no private company records. The response was parsed as the existing blueprint contract and passed through DataQ's existing weight normalization and rule validation. The prompt was approximately 1,100 tokens, the context window was 4,096 tokens, and Qwen3.5 thinking mode was disabled. Each run started with the target model unloaded.

| Model | Server settings | Total time (s) | Load (s) | Generation tokens/s | GPU allocation reported by Ollama | Valid suggested rules |
|---|---|---:|---:|---:|---:|---:|
| Qwen3 4B | Initial | 106.51 | 51.78 | 24.15 | 66% | 4 |
| Qwen3.5 4B | Initial | 77.11 | 24.79 | 16.80 | 50% | 4 |
| Qwen3 4B | Flash Attention + q8_0 cache | 36.92 | 8.29 | 18.43 | 72% | 2 |
| Qwen3.5 4B | Flash Attention + q8_0 cache | 40.64 | 10.51 | 18.76 | 52% | 5 |

All four responses completed normally, parsed successfully, assigned six weights totalling 100%, set historical timeliness weight to 0, and referenced only known columns. The terminal had an encoding error printing the first response's Unicode character after successful validation and writing its JSON evidence. The repeated test completed cleanly.

The final configuration uses the tuned settings. The tuned runs had GPU process memory samples of approximately 2,752 MiB for Qwen3 and 3,021 MiB for Qwen3.5 (total GPU memory usage at sampling, including other processes). Both models used a mixture of GPU and CPU/RAM. The timing comparison includes OS/file-cache effects, prompt evaluation, generation and loading. It is an initial experiment rather than a controlled throughput benchmark.

### Quality observations

The four explicit rule requirements were positive amount, syntactically valid email, ship date on or after order date, and an exact status allowlist. The primary-key uniqueness requirement is separately handled by the existing deterministic engine.

- Qwen3 produced the positive-amount and email-format checks, but omitted the executable date comparison and status allowlist even when its explanations mentioned them. Its weights included consistency and accuracy despite empty rule lists.
- Qwen3.5 produced the positive-amount check, correct date comparison and exact status allowlist. It proposed a non-empty string check for email instead of the required email-format check. In the repeat it also suggested a redundant non-empty status check.
- Both models require business-rule review. Qwen3.5 is the provisional preferred planning model on this laptop based on this example. Qwen3 remains selectable and used less runtime memory. A broader test including accounting data, ambiguous rules and wide profiles is still needed for a final default.

### Local/offline verification

- The running server reported `Ollama cloud disabled: true` and bound only to `127.0.0.1:11434`. Both models were served from the local model directory.
- Both also passed the same structured-JSON tests on a fresh loopback-only verification server with cloud features disabled. Sampled TCP connections for that server and its runner processes were loopback-only during inference.
- Both models then returned the expected small JSON response from the final endpoint on port 11434. The fresh verification server was stopped and the final server remains running.
- A temporary application-level HTTP(S) proxy isolation test was rejected by the execution environment, so the laptop's internet connection stayed enabled. A non-loopback HTTPS connection was observed on the final server while the desktop application was active. Its purpose was not established. The tests verify local model execution and disabled cloud features; they do not establish complete machine-level network isolation. A physically disconnected test remains the strict offline acceptance check.

Sources: [Ollama Windows setup](https://docs.ollama.com/windows), [local-only settings and memory controls](https://docs.ollama.com/faq), [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs).

No DataQ application code changed during installation and verification.

