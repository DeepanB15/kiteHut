# Development

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                       # full suite (temp dirs only)
pytest tests/knowledge -q       # KiteHut knowledge/CLI/MCP suite
```
Frontend (optional legacy dashboard): `cd frontend && npm ci && npm run build`.

## Layout
- `backend/app/code_graph/` — Engine A: scanner, builder, models, queries, traversal, inheritance/relationship resolution, serialization, validation
- `backend/app/knowledge/` — `.kitehut/` generation, freshness, context (Engine B), evidence (Engine C), redaction, safe I/O
- `backend/app/mcp/` — MCP server and `knowledge_tools.py` (read-only `kitehut_*` tools)
- `backend/app/cli/` — Click CLI (`commands/knowledge_cmds.py`, `status_cmd.py`, `traverse_cmd.py`, `impact_cmd.py`)
- `examples/demo_project/`, `scripts/demo.sh`, `scripts/benchmark.py`
- `scripts/check_docs.py` — lightweight documentation consistency check (no network)

## Rules for changes
- Never write outside `.kitehut/`; go through `knowledge/safe_io.py`.
- Never overwrite/delete files lacking the generated marker.
- Tests use `tmp_path`; never real repos or databases. Don't loosen assertions to make tests pass.
- Don't make claims in docs that a test or smoke run doesn't back.
- Keep version declarations consistent (`backend/pyproject.toml`, `backend/app/__init__.py`) and run `python scripts/check_docs.py` after documentation changes.

See [../../CONTRIBUTING.md](../../CONTRIBUTING.md).
