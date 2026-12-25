import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "installer", Path(__file__).resolve().parents[1] / "scripts/install_jev_mcp_workstation.py",
)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


@pytest.mark.parametrize("header", [
    '[mcp_servers."jev-rw-systemone"]',
    "[mcp_servers.'jev-rw-systemone']",
    "[ mcp_servers.jev-rw-systemone ] # local server",
])
def test_codex_update_handles_valid_table_spelling(tmp_path, monkeypatch, header):
    path = tmp_path / "config.toml"
    path.write_text(
        'model = "keep-me"\n' + header + '\ncommand = "old"\n'
        '[mcp_servers.other]\ncommand = "keep-other"\n', encoding="utf-8",
    )
    monkeypatch.setattr(installer, "mcp_entry", lambda: {
        "command": "uv", "args": ["run", "server.py"], "env": {"JEV_ENV_FILE": "test.env"},
    })
    installer.upsert_codex_toml(path)
    installer.upsert_codex_toml(path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["model"] == "keep-me"
    assert data["mcp_servers"]["other"]["command"] == "keep-other"
    assert data["mcp_servers"][installer.SERVER_KEY]["command"] == "uv"


def test_json_update_accepts_windows_utf8_bom(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    path.write_text('{"mcpServers":{"other":{"command":"keep"}}}', encoding="utf-8-sig")
    monkeypatch.setattr(installer, "mcp_entry", lambda: {"command": "uv", "args": []})
    assert installer.upsert_json_mcp(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["other"]["command"] == "keep"


def test_codex_unsupported_layout_is_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    original = '[mcp_servers]\njev-rw-systemone = {command = "old"}\n'
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(installer, "mcp_entry", lambda: {"command": "uv", "args": []})
    with pytest.raises(ValueError):
        installer.upsert_codex_toml(path)
    assert path.read_text(encoding="utf-8") == original


def test_atomic_replace_failure_preserves_original(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    original = '{"mcpServers":{"other":{"command":"keep"}}}'
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(installer, "mcp_entry", lambda: {"command": "uv", "args": []})

    def fail(*args):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(installer.os, "replace", fail)
    with pytest.raises(OSError):
        installer.upsert_json_mcp(path)
    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.iterdir()) == [path]


def test_dry_run_does_not_create_files_or_directories(tmp_path, monkeypatch):
    path = tmp_path / "missing" / "mcp.json"
    monkeypatch.setattr(installer, "mcp_entry", lambda: {"command": "uv", "args": []})
    assert installer.upsert_json_mcp(path, create=True, dry_run=True)
    installer.upsert_codex_toml(tmp_path / "codex" / "config.toml", dry_run=True)
    assert list(tmp_path.iterdir()) == []


def test_new_project_cursor_config_starts_the_server_once(tmp_path, monkeypatch):
    template = Path(__file__).resolve().parents[1] / ".cursor/mcp.example.json"
    assert installer.TEMPLATE_KEY in json.loads(template.read_text(encoding="utf-8"))["mcpServers"]
    (tmp_path / ".cursor").mkdir()
    (tmp_path / ".cursor/mcp.example.json").write_bytes(template.read_bytes())
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    monkeypatch.setattr(installer, "TARGET_PROJECTS", [])
    monkeypatch.setattr(installer, "mcp_entry", lambda: {"command": "uv", "args": []})
    monkeypatch.setattr(installer, "write_skill", lambda dest: None)
    monkeypatch.setattr(installer.pathlib.Path, "home", lambda: home)
    assert installer.main() == 0
    data = json.loads((tmp_path / ".cursor/mcp.json").read_text(encoding="utf-8"))
    assert list(data["mcpServers"]) == [installer.SERVER_KEY]
