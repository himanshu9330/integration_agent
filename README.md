# AI Integration Builder

AI Integration Builder turns API documentation URLs or OpenAPI specifications (JSON/YAML) into validated, read-only Python API clients, tests them against a local mock server with simulated failure scenarios, and gates production execution behind a human review step.

## Architecture

```text
ai-integration-builder/
├── pipeline/
│   ├── __init__.py        # Package-wide logging (time, level, module, message)
│   ├── models.py          # Pydantic schemas (Spec, Endpoint, Auth, Pagination, CheckResult, ScenarioResult)
│   ├── llm.py             # Single OpenRouter (OpenAI-compatible) LLM client, retries, & output cleaning
│   ├── ingest.py          # HTML doc fetching (BeautifulSoup), OpenAPI summary loader, keyword trimmer
│   ├── extract_spec.py    # OpenRouter structured Spec extraction with JSON/schema retry
│   ├── generate_code.py   # OpenRouter client generation, targeted fix loop, and file saving
│   ├── validate.py        # AST static analysis, secret/URL checks, pyflakes, and feature checks
│   ├── sandbox.py         # Scrubbed-env subprocess runner (normal, rate_limit, server_error)
│   └── orchestrator.py    # End-to-end pipeline & regenerate_from_spec (up to 3 fix attempts)
├── mock_server/
│   └── server.py          # FastAPI mock Calendly API on port 8001 with failure injection
├── prompts/
│   ├── extract_spec.txt   # System prompt + Spec JSON schema for extraction
│   └── generate_code.txt  # System prompt with 10 client generation rules
├── templates/
│   └── client_template.py # Reference ApiClient style (Session, backoff, paginate, logging)
├── tests/                 # Unit, mock server, frontend (AppTest), and safety pytest suite
├── generated/             # Output directory for generated <app_name>_client.py files
├── app.py                 # Minimal centered Streamlit frontend (Source, Spec, Code, Run)
├── run_cli.py             # CLI entry point for running the pipeline from the terminal
├── requirements.txt       # Pinned Python dependencies
├── .env.example           # Environment variable template (OPENROUTER_API_KEY, OPENROUTER_MODEL, etc.)
└── .gitignore             # Excludes .env, .venv/, __pycache__/, and generated/*.py
```

## Setup (Python 3.11+ Virtual Environment)

Run all commands from inside the `ai-integration-builder/` directory:

1. **Create a virtual environment**

   On Windows (PowerShell):
   ```powershell
   python -m venv .venv
   ```

   On macOS / Linux:
   ```bash
   python3 -m venv .venv
   ```

2. **Activate the virtual environment**

   On Windows (PowerShell):
   ```powershell
   .\.venv\Scripts\Activate.ps1
   ```

   On Windows (Command Prompt):
   ```cmd
   .venv\Scripts\activate.bat
   ```

   On macOS / Linux:
   ```bash
   source .venv/bin/activate
   ```

3. **Install dependencies**

   ```bash
   pip install --upgrade pip
   pip install -r requirements.txt
   ```

4. **Configure OpenRouter environment variables**

   Create an API key on [OpenRouter](https://openrouter.ai/) and choose an NVIDIA model ID from [openrouter.ai/models](https://openrouter.ai/models) (for example, `nvidia/llama-3.1-nemotron-70b-instruct`).

   Copy `.env.example` to `.env`:

   On Windows (PowerShell):
   ```powershell
   Copy-Item .env.example .env
   ```

   On macOS / Linux:
   ```bash
   cp .env.example .env
   ```

   Edit `.env` and set:
   ```env
   OPENROUTER_API_KEY=<your-openrouter-api-key>
   OPENROUTER_MODEL=<nvidia-model-id>
   OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
   LLM_TIMEOUT_SECONDS=90
   LLM_MAX_INPUT_CHARS=40000
   ```

## How to Run

1. **Start the mock server** (required for sandbox verification, runs on port `8001`):

   ```bash
   python mock_server/server.py
   ```

2. **Run the Streamlit UI** (in a second terminal with the virtual environment activated):

   ```bash
   streamlit run app.py
   ```

   Or **run via CLI**:

   ```bash
   python run_cli.py
   ```

3. **Run the test suite** (requires `pytest` installed in `.venv`):

   ```bash
   pytest -v tests
   ```

## Safeguards Implemented

- **Read-only calls only**: Both extraction and generation prompts restrict integrations to `GET` endpoints; static AST validation fails on `.post()`, `.put()`, `.patch()`, `.delete()`, and non-GET `.request()` calls; and the sandbox verifies via `GET /__requests` that only `GET` requests were sent to the mock server.
- **Static code scan**: `pipeline/validate.py` checks Python syntax (`ast.parse`), blocks dangerous imports/calls (`subprocess`, `socket`, `os.system`, `shutil.rmtree`, `eval`, `exec`, write-mode `open()`), flags hardcoded secret-like literals or `"Bearer ..."` strings, warns on unexpected URL domains and `pyflakes` issues, and checks for retry, pagination, and logging presence. Validation failures block sandbox execution.
- **Sandbox with mock API and failure scenarios**: `pipeline/sandbox.py` executes the generated script in a scrubbed subprocess environment (stripping host credentials such as `OPENROUTER_API_KEY` and supplying only `BASE_URL=http://localhost:8001` and `API_TOKEN=test-token`) with a 30-second timeout (killing the process on timeout) across three scenarios: `normal`, `rate_limit` (`429` with `Retry-After: 1`), and `server_error` (`500`), verifying 25 users, 60 events, and retry behavior in logs.
- **Human review gate**: Production execution in Tab 4 (`4. Run`) remains locked until all sandbox scenarios pass **and** the user ticks `"I have reviewed the generated code"`.
- **Dry-run default**: The `"Dry run"` toggle defaults to **ON**, printing the planned `GET` requests from the extracted spec without making live network calls.
- **Token never stored or logged**: The production API token is entered in a masked password field (`type="password"`), passed only in-memory to the subprocess environment during live execution, and never saved to `st.session_state`, disk, or logs.
- **Audit log**: Tab 4 maintains a session audit table (`Time`, `Action`, `Result`) recording code generation, sandbox runs, human approval, and production runs.

## Model Choice

- **Provider**: OpenRouter (`https://openrouter.ai/api/v1`) via the `openai` Python SDK, routed through a single module ([pipeline/llm.py](pipeline/llm.py)).
- **Why an NVIDIA model via OpenRouter**: OpenRouter provides one OpenAI-compatible API across many hosted models, making it easy to benchmark or swap NVIDIA models (such as Nemotron) simply by changing `OPENROUTER_MODEL` in `.env` without modifying any application code.
- **Prompt & output handling**: `pipeline/llm.py` strips `<think>...</think>` reasoning blocks and markdown fences, extracts balanced `{...}` JSON objects without relying on model-specific `response_format` modes, and retries transient `429`/5xx/timeout errors with exponential backoff.

## Limitations

- **JavaScript-rendered documentation**: Pages that render API docs purely client-side cannot be scraped with `requests` + `BeautifulSoup`; users should upload an OpenAPI JSON/YAML file instead.
- **Read-only scope**: Only `GET` endpoints (`current_user`, `list_users`, `list_usage`) are modeled and permitted.
- **Mock server scope**: `mock_server/server.py` currently simulates Calendly-style endpoints (`/users/me`, `/organization_memberships`, `/scheduled_events`) and Bearer token auth.
- **Process-level sandbox**: `pipeline/sandbox.py` uses `subprocess.Popen` with a scrubbed environment, 30s timeout, and static AST checks rather than OS/container isolation.

## Next Steps

- **Docker isolation**: Run generated clients inside ephemeral, network-restricted Docker containers for stronger runtime sandboxing.
- **More apps**: Expand the mock server and test suite to cover additional SaaS APIs (e.g., Slack, GitHub, Jira, HubSpot).
- **Template library per auth type**: Provide dedicated reference templates for OAuth2 token refresh, custom API key headers, and cursor/offset pagination styles.
- **Monitoring API doc changes**: Schedule periodic doc/OpenAPI re-ingestion and diffing to alert when upstream endpoints, schemas, or rate-limit headers change.
