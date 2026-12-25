# AI Agents Configuration — Jev MCP

## Overview

This repo ships agent scaffolding for Claude Code, Cursor, and Codex: commands, skills, subagents,
safety rules, an `.agent/` governance hub, a project-memory subsystem, and OKF docs tooling. This
file is the **source of truth** for how agents build/test/run and which tools they may use.

## Authoring & skill source of truth

- **Canonical** assets are authored under `.claude/` (+ `.agent/`).
- The **`.cursor/`** tree and Codex-native **`.agents/skills/`** + **`.codex/agents/`** trees are
  **generated** by `python scripts/sync_assistant_trees.py` — do not hand-edit generated files.
- When you change a skill/command/agent, run the sync and commit all generated mirrors in the **same PR**
  (see [`.agent/SKILL_CHANGE_AST10_REVIEW.md`](.agent/SKILL_CHANGE_AST10_REVIEW.md)).

## Backlog

Work comes from the configured **backlog provider**, not from `TODO.md` notes. Projects with
`.agent-flow/config.json` use agent-flow (`agent-flow ready`, `agent-flow claim`).

1. Pick from the ready queue by priority. If it is empty, ask the maintainer instead of inventing work.
2. Claim the item (`/task-claim <item-ref>`), and move it to in progress on your first commit.
3. If blocked, mark it blocked and record what would unblock it.
4. Reference the item in the PR the way the provider expects (`Refs <ID>` or `Closes #<N>`).

Full contract: [`docs/project/00-backlog-workflow.md`](docs/project/00-backlog-workflow.md);
providers: [`.agent/backlog/`](.agent/backlog/README.md).

## Architecture

| Module | Role |
|--------|------|
| `src/jev_mcp/mcp_server.py` | MCP adapter, the public tool surface, and the start in stdio or HTTP mode |
| `src/jev_mcp/http_mode.py` | HTTP mode for many local clients: settings, request guard, stop |
| `src/jev_mcp/client.py`, `transport.py` | TypeSafe client wrapper, credentials, model pin, bounded response reads |
| `src/jev_mcp/normalize.py`, `models.py`, `errors.py` | Answer envelopes, published output types, structured errors |
| `src/jev_mcp/images.py`, `limits.py` | Opt-in images confined to `JEV_IMAGE_ROOTS`; local request and response budgets |
| `src/jev_mcp/cli.py`, `doctor.py` | `jev-mcp` command and offline readiness checks |
| `src/jev_mcp/vision/` | Image evaluation harness: prepare, run, metrics |
| `scripts/run_jev_mcp.py`, `install_jev_mcp_workstation.py` | MCP launcher and user-level installer |

## Commands

```bash
pip install -e ".[dev]"   # build + test deps
python -m pytest          # unit tests (mocked TypeSafe; no live API)
ruff check src tests      # lint
jev-mcp mcp               # stdio MCP server (requires JEV_TOKEN)
```

## MCP servers

- Define project servers in [`.mcp.json`](.mcp.json) (Claude Code), copy
  [`.cursor/mcp.example.json`](.cursor/mcp.example.json) → `.cursor/mcp.json` (gitignored) for Cursor,
  and use [`.codex/config.toml`](.codex/config.toml) or `~/.codex/config.toml` for Codex.
- **Naming:** `<scope>-<role>-*` (e.g. `jev-data`, `jev-diag`).
- **Surface:** prefer a compact **`search` + `dispatch`** pair over dozens of raw tools when the
  domain is large.
- **Secrets via env only**, never CLI args. Reload the MCP client after changing keys.
- User-level `~/.cursor/mcp.json` holds cross-repo tools; project keys live in this repo.

Optional search servers (fff, Graphify): [setup guide](docs/guides/optional-search-mcp.md).

## Available tools

<!-- BEGIN MCP TOOL INVENTORY -->
| Server (example key) | Tools (when connected) | Notes |
|----------------------|------------------------|-------|
| `jev-rw-systemone` | `jev_choice`, `jev_score`, `jev_noul`, `jev_system_one`, `jev_box` | TypeSafe System One; set `JEV_TOKEN`; `.mcp.json` and `.cursor/mcp.example.json` name this checkout's own copy `jev-rw-dev` |
| `fff-mcp` / `jev-fff` | `ffgrep`, `fffind`, `fff-multi-grep` | Opt-in; see `.cursor/mcp.example.json` |
| `graphify-mcp` / `jev-graphify` | `query_graph`, `get_node`, `get_neighbors`, `shortest_path`, … | Opt-in; needs `graphify-out/graph.json`; see `_examples.proj-ro-graphify` |
<!-- END MCP TOOL INVENTORY -->

## Tool permissions

- `.claude/settings.json` holds the tool allowlist; read it instead of assuming what is allowed. To let an
  agent commit, merge only the needed entries from `.claude/settings.write.example.json`. Don't broaden
  permissions by default.
- **Remote writes** (`gh pr`, `gh issue`, `gh project`) reach other people. Use them only for an explicit
  task, and check the target repository first.
- **Sending source, prompts, logs or artifacts to an external service** needs explicit approval and a
  secrets check.

## Common workflows

`/spec → /plan → /implement → /test-and-fix → /pr-ready`. See
[`docs/ai-workflow/README.md`](docs/ai-workflow/README.md) for the full asset map and loop, and
[`.agent/workflows/`](.agent/workflows/) for playbooks.

## Tests

Tests live in `tests/`. They mock TypeSafe, so they need no token and make no paid call. Anything that calls
the service is opt-in through `--live` (`jev-mcp doctor --live`, `jev-mcp vision run --live`) and costs money:
run it only when asked.

## Coding-agent contract

- **Code style:** match the surrounding code; follow the repo's formatter/linter.
- **Boundaries:** touch one module/package per task. Crossing one (UI ↔ data layer ↔ transport) needs an
  explicit contract change. Keep API paths, config keys, shared types and DB column names stable.
- **No hardcoded paths** (use a config module), and no `print()` in library code (use the logger).
- **Destructive operations** always need confirmation. Other side-effecting operations need it unless the
  owner's standing instructions already authorize them.
- **Never** commit secrets; they belong in the environment or a git-ignored `secrets.json`. Validate external
  inputs. Never modify `.git/config`.
- **Never** weaken tests to go green, or reformat code you aren't changing.

[`.claude/rules/`](.claude/rules/) covers minimal diffs and canonical sources. More detail: [`docs/security.md`](docs/security.md) and
[`.agent/SAFETY.md`](.agent/SAFETY.md).

## RCA / Failure Log

Append-only record of **non-obvious failures** and their root causes, so the next agent does not
re-debug them. Add an entry after `/test-and-fix` (or any debugging session) uncovers something
that was not obvious from the error message. Keep entries short: date, symptom, root cause, fix.

| Date | Symptom | Root cause | Fix / guard |
|------|---------|------------|-------------|
| 2026-10-16 | Workflow skills failed frontmatter validation with 186 findings | Command-derived wrappers omitted six metadata fields and retained command-relative/example links | Restore canonical command metadata, rebase real links, render hypothetical targets literally; validate before mirroring |

## AI workspace assets

| Asset | Location |
|-------|----------|
| Claude commands | `.claude/commands/*.md` |
| Claude skills | `.claude/skills/*/SKILL.md` |
| Claude subagents | `.claude/agents/*.md` |
| Claude rules | `.claude/rules/*.md` |
| Cursor mirror (generated) | `.cursor/{rules,commands,skills,agents}` |
| Codex skills (generated) | `.agents/skills/*/SKILL.md` |
| Codex subagents (generated) | `.codex/agents/*.toml` |
| Codex project config | `.codex/config.toml` |
| MCP templates/config | `.mcp.json`, `.cursor/mcp.example.json`, `.codex/config.toml` |
| Agent governance | `.agent/` |
| Project memory | `.agent-memory/` |
| Workflow playbooks | `.agent/workflows/*.md` |
| Workflow index | `docs/ai-workflow/README.md` |
