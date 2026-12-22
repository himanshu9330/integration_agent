# AI Integration Builder
  Deployed Link:- https://integrationagent-uzenhwe5ljf4owqgystdqg.streamlit.app/

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Streamlit](https://img.shields.io/badge/Streamlit-1.68.0-FF4B4B?logo=streamlit&logoColor=white)](https://streamlit.io/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.168.1-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Pydantic](https://img.shields.io/badge/Pydantic-2.14.4-E92063?logo=pydantic&logoColor=white)](https://docs.pydantic.dev/)
[![OpenRouter](https://img.shields.io/badge/LLM-OpenRouter%20(NVIDIA)-76B900)](https://openrouter.ai/)

> **Turn any API documentation URL or OpenAPI specification into a validated, read-only, sandbox-tested Python integration client with normalized outputs and a human-in-the-loop production gate.**

---

## Table of Contents

- [Overview](#overview)
- [Features](#features)
- [Architecture](#architecture)
- [Technology Stack](#technology-stack)
- [Project Structure](#project-structure)
- [Installation](#installation)
- [Environment Variables](#environment-variables)
- [Execution Guide](#execution-guide)
- [Working Methodology](#working-methodology)
- [Mock Server API Documentation](#mock-server-api-documentation)
- [State & Persistence](#state--persistence)
- [Testing](#testing)
- [Deployment](#deployment)
- [Troubleshooting](#troubleshooting)
- [Future Improvements](#future-improvements)
- [Contributing](#contributing)
- [License & Author](#license--author)

---

## Overview

### Problem Statement
Building third-party API integrations manually requires reading inconsistent documentation, mapping varying authentication and pagination schemes, writing retry/backoff logic for rate limits, and normalizing heterogeneous payloads—all while avoiding unsafe code or leaked credentials when AI-assisted code generation is used.

### Solution
**AI Integration Builder** combines structured LLM extraction (via OpenRouter and NVIDIA Nemotron models) with deterministic hybrid code generation, AST static security scanning, and a spec-driven FastAPI mock sandbox:

1. **Ingest**: Fetches HTML docs (with automatic `/llms.txt` and OpenAPI spec discovery) or parses uploaded JSON/YAML OpenAPI specs.
2. **Extract**: Uses an LLM to extract a strict Pydantic `Spec` covering auth, `GET` endpoints, pagination, rate limits, usage semantics, and field mappings.
3. **Generate (Hybrid)**: Injects the extracted `Spec` and user component selections into a tested Python client template (`templates/client_template.py`).
4. **Validate**: Runs AST security checks (`GET`-only enforcement, forbidden imports/calls, hardcoded secrets, `pyflakes`, and structural checks) before any execution.
5. **Sandbox**: Runs the generated client in a credential-scrubbed subprocess against a spec-driven mock server across `normal`, `rate_limit` (`429`), and `server_error` (`500`) scenarios.
6. **Approve & Run**: Gates live production execution behind sandbox pass status, a human code-review checkbox, a `Dry run` default, request caps, and a session audit log.

---

## Features

- **Universal Documentation Ingestion**: Supports direct OpenAPI JSON/YAML uploads, OpenAPI URLs, multi-page HTML crawling (up to 10 same-prefix pages), and automatic OpenAPI discovery via `/llms.txt` path hierarchies and common spec paths.
- **Ask Step Customization**: Selectable components (`API client`, `Auth setup`, `Users retrieval`, `Usage retrieval`, `Error handling`, `Pagination`, `Logging`) plus optional `"Extra instructions"` (such as `"usage means scheduled events in the last 30 days"`).
- **Five Authentication Models**: `bearer_token`, `api_key_header`, `api_key_query`, `basic`, and `oauth2` (`client_credentials` and `refresh_token` with token caching and refresh on `401`).
- **Five Pagination Styles**: `page_token`, `cursor`, `offset`, `page_number`, and `link_header`.
- **Rate-Limit & Retry Handling**: Exponential backoff (up to 5 attempts) for `429` and `5xx`, honoring `Retry-After`, `X-RateLimit-Remaining`/`X-RateLimit-Reset`, and client-side throttling from spec rate limits.
- **Common Normalized Schema**: Maps provider-specific payloads via dot-paths into standardized `User` (`id`, `email`, `name`, `role`, `status`, `created_at`, `last_active_at`) and `UsageRecord` (`user_id`, `activity_type`, `timestamp`, `metadata`) structures.
- **Static & Runtime Safeguards**: AST-based security scanner, credential-scrubbed sandbox subprocesses, auto-fix loop (up to 3 attempts with identical-output early stop), masked password inputs, dry-run default, and session audit logging.

---

## Architecture

### System Architecture

```mermaid
flowchart TD
    UI["Streamlit Frontend (app.py)"] --> Orchestrator["Pipeline Orchestrator (pipeline/orchestrator.py)"]
    CLI["CLI Entry Point (run_cli.py)"] --> Orchestrator

    Orchestrator --> Ingest["Ingest & Crawler (pipeline/ingest.py)"]
    Ingest --> Extract["Spec Extractor (pipeline/extract_spec.py)"]
    Extract --> LLM["OpenRouter Client (pipeline/llm.py)"]
    LLM --> OpenRouter["OpenRouter API (NVIDIA Nemotron)"]

    Orchestrator --> Gen["Hybrid Generator (pipeline/generate_code.py)"]
    Gen --> Template["Reference Template (templates/client_template.py)"]
    Gen --> OutFile["Generated Client (generated/<app>_client.py)"]

    Orchestrator --> Validate["AST & Pyflakes Validator (pipeline/validate.py)"]
    Validate -->|Pass| Sandbox["Sandbox Runner (pipeline/sandbox.py)"]
    Validate -->|Fail| AutoFix["Auto-Fix Loop (max 3 attempts)"]
    AutoFix --> Gen

    Sandbox -->|Subprocess + Scrubbed Env| MockServer["Spec-Driven Mock Server (mock_server/server.py)"]
```

### Pipeline Execution Flow

```mermaid
flowchart LR
    A["1. Source URL or OpenAPI"] --> B["2. Ingest & Trim"]
    B --> C["3. Extract Spec JSON"]
    C --> D["4. Render Hybrid Client"]
    D --> E["5. Static AST Scan"]
    E -->|Fail| F["Fix Loop (up to 3x)"]
    F --> E
    E -->|Pass| G["6. Sandbox (normal, 429, 500)"]
    G -->|Fail| F
    G -->|Pass| H["7. Review Gate & Dry/Live Run"]
```

---

## Technology Stack

| Category | Technology | Purpose |
| --- | --- | --- |
| **Language** | Python 3.11+ | Core runtime |
| **Frontend UI** | Streamlit (`1.68.0`), Pandas (`3.1.2`) | 4-tab web interface, data tables, and previews |
| **LLM Provider** | OpenRouter via `openai` SDK (`>=1.0.0`) | OpenAI-compatible chat completions for NVIDIA models |
| **Schemas & Validation** | Pydantic (`2.14.4`), `pyflakes` (`4.1.0`), Python `ast` | Structured `Spec` models and static security checks |
| **Ingestion** | `requests` (`2.34.2`), `beautifulsoup4` (`4.15.0`), `pyyaml` (`6.0.5`) | HTML scraping, `/llms.txt` discovery, OpenAPI parsing |
| **Mock Server** | FastAPI (`0.168.1`), Uvicorn (`0.58.0`) | Spec-driven local mock API on port `8001` |
| **Configuration** | `python-dotenv` (`1.2.4`) | `.env` environment loading |
| **Testing** | `pytest` | Unit, mock server, safety, and Streamlit `AppTest` suite |

---

## Project Structure

```text
ai-integration-builder/
├── pipeline/
│   ├── __init__.py          # Package-wide logging configuration (time, level, module, message)
│   ├── models.py            # Pydantic models (Spec, Auth, Endpoint, Pagination, User, UsageRecord, etc.)
│   ├── llm.py               # Single OpenRouter client with retries, reasoning control, and JSON extraction
│   ├── ingest.py            # HTML fetching, /llms.txt & OpenAPI auto-discovery, OpenAPI summary, trim_text
│   ├── extract_spec.py      # Structured Spec extraction with schema validation retry
│   ├── generate_code.py     # Hybrid template rendering, fix_code, and file persistence
│   ├── validate.py          # AST security checks, GET-only enforcement, secret scan, pyflakes
│   ├── sandbox.py           # Scrubbed-env subprocess runner against mock_server (30s timeout)
│   └── orchestrator.py      # End-to-end run_pipeline & regenerate_from_spec orchestration
├── mock_server/
│   └── server.py            # Spec-driven FastAPI mock server (port 8001) with 429/500 simulation
├── prompts/
│   ├── extract_spec.txt     # Extraction system prompt, JSON schema, and one-shot example
│   └── generate_code.txt    # Code generation rules for LLM fix/customization calls
├── templates/
│   └── client_template.py   # Tested ApiClient supporting 5 auth types, 5 pagination styles, & normalization
├── tests/
│   ├── conftest.py          # Adds project root to sys.path
│   ├── test_app.py          # Streamlit AppTest UI, gating, and token-safety tests
│   ├── test_extract_spec.py # Mocked spec extraction and retry tests
│   ├── test_ingest.py       # HTML cleaning, /llms.txt discovery, OpenAPI parsing, and trim tests
│   ├── test_llm.py          # OpenRouter client retries (429/401/402/timeout), reasoning extraction, JSON repair
│   ├── test_mock_server.py  # FastAPI TestClient auth, pagination, mock modes, and reset tests
│   ├── test_models.py       # Pydantic Spec validation tests
│   ├── test_pagination_and_auth.py # Parameterized tests for all 5 pagination styles & 5 auth models
│   ├── test_safety.py       # Credential scrubbing, validation gating, and live template sandbox tests
│   └── test_validate.py     # AST check tests (syntax, forbidden ops, non-GET, hardcoded secrets)
├── generated/               # Output directory for generated <app_name>_client.py files
├── app.py                   # Centered 4-tab Streamlit application
├── run_cli.py               # CLI entry point
├── requirements.txt         # Pinned dependencies
├── .env.example             # Environment variable template
├── .gitignore               # Excludes .env, .venv/, __pycache__/, .pytest_cache/, generated/*.py
├── CHECKLIST.md             # QA verification checklist
└── README.md                # Project documentation
```

---

## Installation

### Prerequisites
- Python 3.11 or newer
- An [OpenRouter](https://openrouter.ai/) API key

### Steps

Run all commands inside the `ai-integration-builder/` directory:

1. **Create a virtual environment**

   On Windows (PowerShell):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

   On macOS / Linux:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies**

   ```bash
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

3. **Configure environment variables**

   On Windows (PowerShell):
   ```powershell
   Copy-Item .env.example .env
   ```

   On macOS / Linux:
   ```bash
   cp .env.example .env
   ```

   Open `.env` and fill in your `OPENROUTER_API_KEY` and desired `OPENROUTER_MODEL`.

---

## Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `OPENROUTER_API_KEY` | Yes | `""` | Your OpenRouter API key (never logged or stored in session state). |
| `OPENROUTER_MODEL` | Yes | `nvidia/nemotron-3-ultra-550b-a55b:free` | OpenRouter model ID (e.g., an NVIDIA Nemotron model from `openrouter.ai/models`). |
| `OPENROUTER_BASE_URL` | No | `https://openrouter.ai/api/v1` | OpenAI-compatible OpenRouter endpoint URL. |
| `LLM_TIMEOUT_SECONDS` | No | `90` | Request timeout in seconds for LLM calls. |
| `LLM_MAX_INPUT_CHARS` | No | `30000` | Maximum documentation character limit passed to `trim_text()`. |
| `LLM_REASONING_MODE` | No | `off` | Controls reasoning tokens via `extra_body` (`off`, `low`, or `default`). |

---

## Execution Guide

### 1. Start the Mock API Server (Optional — auto-started by sandbox if down)
```bash
python mock_server/server.py
```
Runs on `http://127.0.0.1:8001`.

### 2. Run the Streamlit Web Application
```bash
streamlit run app.py
```
Opens the 4-tab UI (`1. Source`, `2. Spec`, `3. Code`, `4. Run`) at `http://localhost:8501`.

### 3. Run via CLI
```bash
python run_cli.py https://developer.calendly.com/api-docs
```
Prints stage progress, final status (`sandbox_passed` or `failed`), extracted `Spec` JSON, and per-attempt validation/sandbox reports.

---

## Working Methodology

1. **Documentation Ingestion (`pipeline/ingest.py`)**:
   - Strips `script`, `style`, `nav`, `footer`, and `header` tags from HTML.
   - If the page is `< 500` chars or lacks `GET /...` endpoint definitions (or mentions `/llms.txt`), walks parent path prefixes to probe `/llms.txt`, page links, and common OpenAPI paths (`/openapi.json`, `/swagger.json`, `/api-docs`, `/openapi.yaml`).
   - Falls back to crawling up to 10 same-domain, same-prefix HTML pages.
   - `trim_text()` keeps paragraphs matching generic API keywords (`auth`, `token`, `oauth`, `users`, `members`, `accounts`, `usage`, `activity`, `events`, `logs`, `pagination`, `rate limit`, `429`) up to `LLM_MAX_INPUT_CHARS`.

2. **LLM Client & Model Choice (`pipeline/llm.py`)**:
   - All LLM calls route through `pipeline/llm.py` using OpenRouter's OpenAI-compatible API, allowing any NVIDIA or OpenRouter model to be swapped via `OPENROUTER_MODEL`.
   - Strips `<think>...</think>` blocks and markdown fences, extracts balanced `{...}` JSON objects without relying on model-specific `response_format` modes, and retries `429`, `5xx`, timeouts, and empty responses (escalating `max_tokens` on `finish_reason="length"`).
   - Raises clear `LLMError` messages immediately on `401`/`403` (invalid key), `402` (credit limit), and `404` (model unavailable).

3. **Hybrid Code Generation & Validation (`pipeline/generate_code.py`, `pipeline/validate.py`)**:
   - Injects `SPEC_CONFIG` and `GENERATION_OPTIONS` as Python literals into `templates/client_template.py`.
   - Validates syntax (`ast.parse`), blocks `subprocess`, `socket`, `os.system`, `shutil.rmtree`, `eval`, `exec`, write-mode `open()`, non-GET HTTP methods (except OAuth2 token `POST`), hardcoded secrets, missing `ApiClient`/`main` structure, and `pyflakes` undefined names.

4. **Spec-Driven Sandbox (`pipeline/sandbox.py`, `mock_server/server.py`)**:
   - Configures the mock server via `POST /__configure` with the extracted `Spec`, scrubs host credentials from the subprocess environment (`_build_sandbox_env`), and runs `normal`, `rate_limit` (`429`), and `server_error` (`500`) scenarios with a 30s timeout.
   - Verifies exit code `0`, full item counts against `GET /__stats`, retry logs, and `GET`-only requests.

---

## Mock Server API Documentation

`mock_server/server.py` exposes control endpoints and dynamic spec-driven API routes on port `8001`:

### Control Endpoints

| Method | Path | Description | Example Response |
| --- | --- | --- | --- |
| `POST` | `/__configure` | Loads an extracted `Spec` JSON into mock memory | `{"status": "configured"}` |
| `POST` | `/__reset` | Clears mode counters, request logs, and served IDs | `{"status": "reset"}` |
| `GET` | `/__stats` | Returns served user/usage counts and request log | `{"users_served": 25, "usage_served": 60, "requests": [...]}` |
| `GET` | `/__requests` | Returns request log and served summary | `{"requests": [...], "served": {"users": 25, "usage": 60}}` |

### Dynamic API Routes

- `GET /{current_user.path}`: Returns a mock authenticated user object.
- `GET /{list_users.path}`: Serves 25 generated user records shaped according to `spec.field_mapping.users` and paginated per `spec.pagination`.
- `GET /{list_usage.path}`: Serves 60 generated usage records shaped according to `spec.field_mapping.usage` and paginated per `spec.pagination`.
- `POST /{auth.token_url}` (or `/oauth/token`): Returns mock OAuth2 `access_token` and `refresh_token` payloads.
- Header `X-Mock-Mode`: `"rate_limit"` returns `429` (`Retry-After: 1`) for the first 2 calls per path; `"server_error"` returns `500` for the first call per path.

---

## State & Persistence

This project does **not** use an external database.

- **UI Session State (`app.py`)**: Stores `app_status` (`Draft` → `Generated` → `Sandbox passed` → `Approved`), `result`, `spec_text`, `gen_options`, `llm_connection`, and `audit_log` in `st.session_state`. API tokens entered in Tab 4 are never stored in `st.session_state` or logs.
- **Mock Server State (`mock_server/server.py`)**: Stores `_active_spec`, `_mode_counters`, `_request_log`, and `_served_ids` in memory.
- **Generated Artifacts**: Saved as Python files under `generated/<app_name>_client.py` (ignored by Git via `.gitignore`).

---

## Testing

Run the full test suite (requires `pytest` installed in `.venv`):

```bash
pip install pytest
pytest -v tests
```

### Test Coverage (`tests/`)
- `test_ingest.py`: HTML tag stripping, JS-rendered guard, `/llms.txt` OpenAPI discovery, JSON/YAML parsing, keyword trimming.
- `test_models.py`: Valid/invalid `Spec` schema checks.
- `test_llm.py`: Success, `429` retry, `401` no-retry, `402` credit error, empty-response retry, reasoning-field extraction, `finish_reason=length` escalation, timeout handling, `<think>` stripping, balanced JSON repair.
- `test_extract_spec.py`: Fence stripping and schema-validation retry.
- `test_validate.py`: Syntax errors, JSON-as-Python structure check, forbidden AST ops, non-GET HTTP methods, hardcoded secrets, foreign domains, clean template pass.
- `test_mock_server.py`: `401` auth guard, pagination, `rate_limit`, `server_error`, `/__reset`, `/__requests`.
- `test_pagination_and_auth.py`: All 5 pagination styles, all 5 auth models, and `User`/`UsageRecord` normalization.
- `test_safety.py`: Credential-scrubbed sandbox env, early-stop on empty endpoints, validation-failure blocking, unreachable mock server, and live 3-scenario template verification.
- `test_app.py`: Headless Streamlit `AppTest` covering layout, empty states, Ask checkboxes, status progression, review gate, dry-run default, and token non-leakage.

---

## Deployment

For local or containerized deployment:
1. Ensure Python 3.11+ and dependencies from `requirements.txt` are installed.
2. Provide environment variables (`OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, etc.) via `.env` or secret management.
3. Run `uvicorn mock_server.server:app --host 127.0.0.1 --port 8001` (or let `pipeline/sandbox.py` auto-start it locally) alongside `streamlit run app.py --server.port 8501 --server.headless true`.

---

## Troubleshooting

- **`OpenRouter credit limit reached (HTTP 402)`**: Your OpenRouter account lacks credits for the configured paid model or `max_tokens`. Switch `OPENROUTER_MODEL` in `.env` to a `:free` model (such as `nvidia/nemotron-3-ultra-550b-a55b:free`) or add credits.
- **`OpenRouter model '...' returned an empty response`**: Reasoning models can consume `max_tokens` on internal thinking tokens. Keep `LLM_REASONING_MODE=off` in `.env` (default) or use a non-reasoning model.
- **`No GET endpoints were found in the documentation`**: The target URL may be a pure client-side SPA with no `/llms.txt` or public OpenAPI file. Upload the API's OpenAPI `.json`/`.yaml` file directly in **Tab 1 (`1. Source`)** or edit the JSON in **Tab 2 (`2. Spec`)**.
- **`Mock server is not running`**: Ensure port `8001` is free or start `python mock_server/server.py` manually.

---

## Future Improvements

- **Docker Isolation**: Execute generated clients inside ephemeral, network-restricted containers instead of host subprocesses.
- **Additional SaaS Mock Profiles**: Expand mock fixtures and test suites across more third-party APIs.
- **Auth-Specific Template Variants**: Dedicated templates for OAuth2 PKCE/authorization-code flows and multi-region base URLs.
- **API Doc Change Monitoring**: Scheduled re-ingestion and schema diffing to detect upstream endpoint or rate-limit changes.

---

## Contributing

1. Fork the repository (`https://github.com/himanshu9330/integration_agent`).
2. Create a feature branch (`git checkout -b feature/your-change`).
3. Keep changes scoped, add or update tests in `tests/`, and ensure `pytest -v tests` and `python -m pyflakes` pass with zero errors.
4. Open a pull request with a clear description of the change and test results.

---

## License & Author

- **Author**: [himanshu9330](https://github.com/himanshu9330)
- **Repository**: [github.com/himanshu9330/integration_agent](https://github.com/himanshu9330/integration_agent)
- **License**: No `LICENSE` file is currently present in the repository.
