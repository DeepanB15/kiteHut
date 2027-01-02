# Installation

Requires **Python 3.11+**. No network access, API key, database, or LLM is needed for core analysis.

## From source (recommended)

```bash
git clone https://github.com/DeepanB15/kiteHut.git
cd kiteHut/backend
```

**Linux / macOS**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .                     # developers: pip install -e ".[dev]"
kitehut --version                    # kitehut, version 1.0.0
```

**Windows (PowerShell)**

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
kitehut --version
```

## Non-editable install
`pip install ./backend` installs the `kitehut` command and the `app` package. The release candidate's clean-environment validation is tracked in [RELEASE_READINESS.md](../RELEASE_READINESS.md).

> **Note:** the package's top-level import name is `app` (inherited from the project layout). Install KiteHut in its own virtualenv to avoid clashing with another package called `app`.

## Dependencies
Declared in `backend/pyproject.toml` and `backend/requirements.txt` (kept in sync). **All declared
dependencies are installed by default.** That currently includes packages used by the optional
legacy API/agent/dashboard components: FastAPI, uvicorn, LangGraph, SQLAlchemy, psycopg, httpx,
reportlab, GitPython and networkx. The core graph/context/evidence code uses only a subset
(standard library plus pydantic, click, colorama, mcp), but dependency separation is **not**
implemented and a lightweight core-only installation is **not** available. KiteHut currently
pins the MCP Python SDK to 1.30.0; MCP SDK 2.x is **not** supported.

## Locked developer setup

```bash
cd backend
uv sync --locked --extra dev
uv run --locked pytest -q
```

`backend/uv.lock` contains the cross-platform Python dependency resolution used by CI.

## Verify the installation

```bash
cp -R ../examples/demo_project /tmp/kh-demo
kitehut analyze /tmp/kh-demo
kitehut status /tmp/kh-demo --knowledge-only --strict && echo fresh
```

On Windows PowerShell, copy the sample with `Copy-Item -Recurse ..\examples\demo_project $env:TEMP\kh-demo`
and run the same `kitehut` commands. You can also run `../scripts/demo.sh`.

## Optional/legacy components
- **Legacy API/dashboard:** copy the repository-root `.env.example` to `.env`, set `POSTGRES_PASSWORD`, then run `docker compose up --build`. Never commit `.env`. These components are experimental and not required for the `.kitehut/` workflow.
- **LLM features** (`ask`, `review`, `fix`): need a local Ollama; not required for anything in this document.

## Docker network security boundary

The Compose stack publishes the frontend, backend API, PostgreSQL, and optional Ollama ports on `127.0.0.1` only. Other machines on the network cannot connect through those published ports by default. Containers communicate with one another over Compose's private network.

The legacy dashboard API does not have general user authentication. Loopback binding limits remote network access; it does not isolate the API from other processes running as the same user or from browser content that can reach localhost. Do not change the published bindings to `0.0.0.0` or forward these ports from a router.

Remote deployment is not currently a supported KiteHut mode. A future remote deployment must put the application behind a maintained authentication and authorization gateway with TLS, keep the backend and database ports private, and define repository-level access policy. The agent API's token and repository allowlist protect only its agent routes; they do not authenticate the rest of the API. Do not treat CORS as authentication.

## Uninstall
`pip uninstall kitehut`. To remove generated knowledge from a project, delete its `.kitehut/` folder; KiteHut never deletes it for you.
