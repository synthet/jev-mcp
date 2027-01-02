<img src="assets/icon-256.png" width="96" height="96" alt="Jev MCP icon">

# Jev MCP

MCP server exposing TypeSafe Jev (System One) judgments to AI agents.

## Quick start

```bash
pip install -e ".[dev]"
cp env.example .env   # set JEV_TOKEN
jev-mcp mcp           # stdio MCP server
```

Or via the checkout launcher used by [`.mcp.json`](.mcp.json):

```bash
uv run --project . python scripts/run_jev_mcp.py
```

### Tools

| Tool | Purpose |
|------|---------|
| `jev_choice` | One Choice question |
| `jev_score` | One Score question |
| `jev_noul` | One Noul (yes/no probability) question |
| `jev_box` | Experimental image localization; gate optional targets with Noul |
| `jev_system_one` | Multiple typed questions against one state |

Secrets via env only (`JEV_TOKEN` preferred, `TYPESAFE_API_KEY` fallback). Default model pin: **`jev-1.14.0`** (`JEV_MODEL`). To retain the previous model, set
`JEV_MODEL=jev-1.13.0` or pass `model` on a request.

Experimental images and long context require per-request opt-ins. See [API contracts](docs/api.md),
[image inputs](docs/images.md), and the [offline evaluation workflow](docs/evaluation.md).
Install optional support with `uv sync --extra dev --extra evaluation`.
`jev-mcp vision prepare|run|evaluate` provides preparation, offline validation and metrics;
paid runs require explicit live/export options and a sample limit.

### HTTP mode: one process for all sessions

By default every client starts its own copy over stdio. In HTTP mode one process serves many clients
on this computer. It is meant for a gateway that starts the server and gives it these variables:

| Variable | Meaning |
|---|---|
| `JEV_MCP_TRANSPORT` | `http` turns the mode on. The default is `stdio` |
| `JEV_MCP_PORT` | The port on `127.0.0.1` |
| `JEV_MCP_TOKEN` | The bearer that every request must have. Without it the server does not start |
| `JEV_MCP_HOST` | Optional. Only `127.0.0.1` is accepted |

The MCP path is `/mcp`. `/healthCheck` answers `ok` without a bearer. Two things differ from stdio:

- The API key comes from the process environment or from a file that `JEV_ENV_FILE` or `DOTENV_PATH`
  names with its full path. If both files set the same name, the one of `JEV_ENV_FILE` wins, and
  `JEV_TOKEN` always comes before `TYPESAFE_API_KEY`. The files are read for each call, so a changed
  key counts at once. No other `.env` file is read.
- Such a file can only set `JEV_TOKEN`, `TYPESAFE_API_KEY`, `JEV_MODEL` and `JEV_TIMEOUT_SECONDS`.
  `JEV_IMAGE_ROOTS` and the variables above count only in the process environment.
  Names in the file must be in upper case, except on Windows, where the case does not matter.

`mcp-gateway.json` tells such a gateway how to start this server. It expects the package in `.venv`. For an
install elsewhere, give the gateway your own start command.

The [security model](docs/security.md) says what is refused.

### Workstation MCP (user-level)

Wire `jev-rw-systemone` into Claude Code, Claude Desktop, Cursor, Codex, Gemini, and Antigravity,
and install the portable `jev-mcp` skill into active sibling projects:

```bash
python scripts/install_jev_mcp_workstation.py
```

Requires `uv` on PATH. The installer points `JEV_ENV_FILE` at the project's
`.env`, warns when that file is missing, and never writes the API key into config
files. Reload MCP in each client after running. Canonical skill: `.claude/skills/jev-mcp/`.

Agent scaffolding lives in `.claude/`, `.cursor/`, `.agents/`, `.codex/`, `.agent/`, and
`.agent-memory/`. Start with [`CLAUDE.md`](CLAUDE.md) and [`AGENTS.md`](AGENTS.md).
