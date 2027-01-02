"""The HTTP mode, tested through real server processes on loopback. Nothing calls TypeSafe."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

import jev_mcp
from jev_mcp.dotenv_util import SERVICE_SETTINGS, service_settings
from jev_mcp.errors import error
from jev_mcp.http_mode import new_event_loop
from jev_mcp.mcp_server import create_server

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-bearer"
QUESTION = {"state": "a", "instructions": "b?"}
# The real server with a stand-in for the TypeSafe client. The answer names the key in use, and
# how much image data arrived. A state of "slow" keeps the preparation of a request busy. Each call
# adds its state to a file in the working directory.
FAKE_SERVICE = """
import time
import typesafe_sdk
from types import SimpleNamespace
from jev_mcp import client

class FakeSdk:
    def __init__(self, api_key, model, **kwargs):
        self.seen = f"{api_key} {model}"

    async def system_one(self, *, questions, assets=None, **kwargs):
        with open("calls.txt", "a") as file:
            file.write(kwargs["state"] + "\\n")
        size = sum(len(image.data) for image in (assets or {}).values())
        nouls = {name: SimpleNamespace(noul=0.5) for name in questions}
        return SimpleNamespace(
            model=f"{self.seen} {size}", usage=None, choices={}, scores={}, nouls=nouls
        )

    async def aclose(self):
        pass

def prepare(**kwargs):
    if kwargs["state"] == "slow":
        time.sleep(3)
    if kwargs["state"] == "hang":
        time.sleep(60)
    return original(**kwargs)

original = client.prepare_request
client.prepare_request = prepare
typesafe_sdk.AsyncTypeSafeClient = FakeSdk
from jev_mcp.mcp_server import run_server
run_server()
"""


def environment(**settings: str) -> dict[str, str]:
    """This process without any setting of the server, so that no real key is in reach."""
    ours = ("JEV_", "TYPESAFE_", "DOTENV_PATH")
    env = {name: value for name, value in os.environ.items() if not name.startswith(ours)}
    return env | settings


def http_environment(port: int, **settings: str) -> dict[str, str]:
    http = {"JEV_MCP_TRANSPORT": "http", "JEV_MCP_PORT": str(port), "JEV_MCP_TOKEN": TOKEN}
    return environment(**http | settings)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def request(port: int, method: str, path: str, headers: dict[str, str]) -> tuple[int, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read().decode()
    finally:
        connection.close()


@contextmanager
def running(command: list[str], port: int, env: dict[str, str], cwd: Path):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    process = subprocess.Popen(
        command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, creationflags=flags
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                assert request(port, "GET", "/healthCheck", {}) == (200, "ok")
                break
            except OSError:
                assert process.poll() is None, "the server ended"
                assert time.monotonic() < deadline, "the server did not start"
                time.sleep(0.05)
        yield process
    finally:
        process.kill()
        process.wait()


@pytest.fixture
def server(tmp_path: Path):
    port = free_port()
    env = http_environment(port, JEV_TOKEN="test-key")
    with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path) as process:
        yield SimpleNamespace(port=port, process=process)


@contextmanager
def installed(tmp_path: Path, start: str, dotenv: str):
    """A copy outside a src folder, with the same .env file wherever one could be looked for.

    An installed copy takes the working directory for the project folder in stdio mode.
    """
    app, work = tmp_path / "app", tmp_path / "parent" / "work"
    ignored = shutil.ignore_patterns("__pycache__")
    shutil.copytree(Path(jev_mcp.__file__).parent, app / "lib" / "jev_mcp", ignore=ignored)
    work.mkdir(parents=True)
    script = app / "scripts" / "run_jev_mcp.py"
    script.parent.mkdir()
    shutil.copy(ROOT / "scripts" / "run_jev_mcp.py", script)
    for folder in (app, work, work.parent):
        (folder / ".env").write_text(dotenv, encoding="utf-8")
    args = [str(script)] if start == "script" else ["-m", "jev_mcp", "mcp"]
    yield SimpleNamespace(args=args, work=work, path={"PYTHONPATH": str(app / "lib")})


def connect(port: int) -> tuple[httpx2.AsyncClient, Client]:
    http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30)
    url = f"http://127.0.0.1:{port}/mcp"
    return http_client, Client(streamable_http_client(url, http_client=http_client))


async def ask(port: int, **arguments) -> dict:
    http_client, session = connect(port)
    async with http_client, session as client:
        return (await client.call_tool("jev_noul", QUESTION | arguments)).structured_content


def send_call(port: int, state: str, version: str = "2025-11-25") -> http.client.HTTPConnection:
    """A tool call over a plain connection, so that the test can leave before the answer."""
    call = {"name": "jev_noul", "arguments": QUESTION | {"state": state}}
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": version,
    }
    if version == "2026-07-28":
        headers |= {"Mcp-Method": "tools/call", "Mcp-Name": "jev_noul"}
        meta = {"protocolVersion": version, "clientCapabilities": {}}
        call["_meta"] = {f"io.modelcontextprotocol/{name}": value for name, value in meta.items()}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("POST", "/mcp", body, headers)
    return connection


both_starts = pytest.mark.parametrize("start", ["module", "script"])


@both_starts
@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({"PORT": "1"}, "JEV_MCP_TOKEN"),
        ({"PORT": "1", "TOKEN": "  "}, "JEV_MCP_TOKEN"),
        ({"TOKEN": TOKEN}, "JEV_MCP_PORT"),
        ({"TOKEN": TOKEN, "PORT": "70000"}, "JEV_MCP_PORT"),
        ({"TOKEN": TOKEN, "PORT": "1", "HOST": "0.0.0.0"}, "JEV_MCP_HOST"),
        ({"TOKEN": TOKEN, "PORT": "1", "TRANSPORT": "htp"}, "JEV_MCP_TRANSPORT"),
    ],
)
def test_http_mode_refuses_to_start_without_complete_settings(
    tmp_path: Path, start: str, settings: dict[str, str], named: str
):
    # The file has everything that is missing, and must not help.
    dotenv = f"JEV_MCP_TOKEN={TOKEN}\nJEV_MCP_PORT={free_port()}\nJEV_MCP_HOST=127.0.0.1\n"
    settings = {"TRANSPORT": "http"} | settings
    settings = {f"JEV_MCP_{name}": value for name, value in settings.items()}
    with installed(tmp_path, start, dotenv) as copy:
        done = subprocess.run(
            [sys.executable, *copy.args], env=environment(**copy.path | settings), cwd=copy.work,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
    assert done.returncode != 0
    assert named in done.stderr
    assert TOKEN not in done.stderr


def test_http_mode_needs_a_full_path_to_the_key_file(tmp_path: Path):
    done = subprocess.run(
        [sys.executable, "-m", "jev_mcp", "mcp"], env=http_environment(1, JEV_ENV_FILE=".env"),
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert done.returncode != 0
    assert "JEV_ENV_FILE" in done.stderr


@both_starts
def test_a_dotenv_file_cannot_choose_the_port_or_the_bearer(tmp_path: Path, start: str):
    port = free_port()
    dotenv = f"JEV_MCP_TOKEN=stolen\nJEV_MCP_PORT={free_port()}\nJEV_MCP_HOST=0.0.0.0\n"
    with installed(tmp_path, start, dotenv) as copy:
        env = http_environment(port, **copy.path)
        with running([sys.executable, *copy.args], port, env, copy.work):
            stolen = request(port, "POST", "/mcp", {"Authorization": "Bearer stolen"})
            assert stolen == (401, "wrong bearer")
            right = request(port, "POST", "/mcp", {"Authorization": f"Bearer {TOKEN}"})
            assert right[0] not in (401, 403, 421)


@both_starts
async def test_a_dotenv_file_cannot_turn_http_on_and_stdio_stays_the_default(
    tmp_path: Path, start: str
):
    port = free_port()
    dotenv = f"JEV_MCP_TRANSPORT=http\nJEV_MCP_TOKEN={TOKEN}\nJEV_MCP_PORT={port}\n"
    with installed(tmp_path, start, dotenv) as copy:
        stdio = StdioServerParameters(
            command=sys.executable, args=copy.args, env=environment(**copy.path), cwd=copy.work
        )
        # A server in HTTP mode would never answer here.
        async with asyncio.timeout(30), Client(stdio) as client:
            assert (await client.list_tools()).tools
            with pytest.raises(OSError):
                request(port, "GET", "/healthCheck", {})


async def test_http_mode_takes_no_key_from_the_working_directory(tmp_path: Path):
    port = free_port()
    with installed(tmp_path, "module", "JEV_TOKEN=from-the-folder\n") as copy:
        env = http_environment(port, **copy.path)
        with running([sys.executable, "-c", FAKE_SERVICE], port, env, copy.work):
            assert (await ask(port))["error"]["code"] == "missing_credential"


async def test_the_key_file_is_read_for_each_call(tmp_path: Path):
    port, path = free_port(), tmp_path / "keys.env"
    env = http_environment(port, JEV_ENV_FILE=str(path), JEV_MODEL="jev-1.13.0")

    async def seen() -> str:
        answer = await ask(port)
        return answer["result"]["model"] if answer["ok"] else answer["error"]["code"]

    with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path):
        assert await seen() == "missing_credential"
        # With the mark that some Windows editors put first. The process environment wins.
        path.write_text("JEV_TOKEN=old\nJEV_MODEL=jev-1.14.0\n", encoding="utf-8-sig")
        assert await seen() == "old jev-1.13.0 0"
        path.write_text("JEV_TOKEN='new'\n", encoding="utf-8")
        assert await seen() == "new jev-1.13.0 0"
        path.write_text("TYPESAFE_API_KEY=other\n", encoding="utf-8")
        assert await seen() == "other jev-1.13.0 0"
        path.write_bytes(b"JEV_TOKEN=\xff\n")
        assert await seen() == "unreadable_env_file"
        path.unlink()
        assert await seen() == "missing_credential"


async def test_a_file_cannot_open_an_image_folder(tmp_path: Path):
    Image.new("RGB", (300, 300)).save(tmp_path / "a.png")
    path = tmp_path / "keys.env"
    path.write_text(f"JEV_TOKEN=key\nJEV_IMAGE_ROOTS={tmp_path}\n", encoding="utf-8")
    question = {
        "state": "{{image:a}}", "assets": {"a": str(tmp_path / "a.png")}, "allow_images": True
    }
    for roots, expected in (({}, "images_disabled"), ({"JEV_IMAGE_ROOTS": str(tmp_path)}, None)):
        port = free_port()
        env = http_environment(port, JEV_ENV_FILE=str(path), **roots)
        with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path):
            assert (await ask(port, **question)).get("error", {}).get("code") == expected


async def test_an_image_larger_than_the_limit_of_the_library_arrives(server):
    picture = BytesIO()
    Image.frombytes("RGB", (1500, 1500), os.urandom(1500 * 1500 * 3)).save(picture, "PNG")
    size = len(picture.getvalue())
    assert size > 4 * 1024 * 1024
    data = base64.b64encode(picture.getvalue()).decode()
    asset = {"type": "image", "data_base64": data, "format": "png"}
    answer = await ask(server.port, state="{{image:a}}", assets={"a": asset}, allow_images=True)
    assert answer["result"]["model"] == f"test-key jev-1.14.0 {size}"


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
def test_wrong_host_origin_or_bearer_is_refused(server, method: str):
    port = server.port
    bearer = {"Authorization": f"Bearer {TOKEN}"}

    def status(headers: dict[str, str], path: str = "/mcp") -> int:
        return request(port, method, path, headers)[0]

    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}", ""):
        assert status(bearer | {"Host": host}) == 421
    for origin in (
        "https://evil.example",
        "http://localhost.evil.example",
        f"http://127.0.0.1:{port}@evil.example",
        "null",
        "http://localhost",
        "https://localhost:7000",
        "http://[::1]:7000",
    ):
        assert status(bearer | {"Origin": origin}) == 403
    for wrong in ("", TOKEN, "Bearer", "Bearer wrong", f"Basic {TOKEN}"):
        assert status({"Authorization": wrong}) == 401
    assert status({}) == 401
    assert status({}, "/other") == 401
    # The health path needs no bearer, but it is not open to foreign pages.
    assert status({"Host": "evil.example"}, "/healthCheck") == 421
    # With everything right, only POST is served.
    allowed = status(bearer | {"Origin": "http://localhost:7000", "Host": f"localhost:{port}"})
    assert allowed == (400 if method == "POST" else 405)


def test_a_request_is_refused_before_its_body_arrives(server):
    head = f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\nContent-Length: 1000000\r\n\r\n"
    with socket.create_connection(("127.0.0.1", server.port), timeout=10) as connection:
        connection.sendall(head.encode())
        assert connection.recv(100).startswith(b"HTTP/1.1 401")


# The picture from the Synth icon family.
ICON = "0e432a7b8df5443a16458a970f90195f7995d81d3485e76ac22a70845292ba0a"


def check_icon(client: Client) -> None:
    [icon] = client.server_info.icons
    kind, image = icon.src.split(",", 1)
    assert (kind, icon.mime_type, icon.sizes) == ("data:image/png;base64", "image/png", None)
    assert hashlib.sha256(base64.b64decode(image)).hexdigest() == ICON
    assert not list(Path(jev_mcp.__file__).parent.glob("*.png")), "a package can miss it"
    # Newer clients get the server info with every answer.
    assert len(icon.src) < 2000


async def test_http_offers_the_same_as_stdio(server):
    async def offer(client: Client) -> tuple:
        check_icon(client)
        resources = (await client.list_resources()).resources
        return (
            client.instructions,
            [tool.model_dump() for tool in (await client.list_tools()).tools],
            [(await client.read_resource(item.uri)).model_dump() for item in resources],
        )

    stdio = StdioServerParameters(
        command=sys.executable, args=["-m", "jev_mcp", "mcp"], env=environment(JEV_TOKEN="test-key")
    )
    async with Client(stdio) as client:
        expected = await offer(client)
    assert [len(part) for part in expected[1:]] == [5, 2]
    http_client, session = connect(server.port)
    async with http_client, session as client:
        assert await offer(client) == expected


async def test_a_slow_request_does_not_hold_up_another_client(server):
    waiting = asyncio.create_task(ask(server.port, state="slow"))
    await asyncio.sleep(1)
    assert (await ask(server.port))["ok"]
    assert not waiting.done()
    assert (await waiting)["ok"]


def test_a_client_that_leaves_before_the_paid_call_causes_none(server, tmp_path: Path):
    versions = ("2025-11-25", "2026-07-28")
    for version in versions:
        stays = send_call(server.port, "stays", version)
        assert b"test-key" in stays.getresponse().read()
        stays.close()
    leaving = [send_call(server.port, "slow", version) for version in versions]
    time.sleep(1)
    for connection in leaving:
        connection.close()
    # The preparation takes 3 seconds, and nothing can stop it on the way.
    time.sleep(3)
    assert (tmp_path / "calls.txt").read_text().split() == ["stays", "stays"]


async def test_a_key_file_that_takes_long_does_not_hold_up_others():
    def slow_client():
        time.sleep(0.5)
        raise error("missing_credential", "No key.")

    async with Client(create_server(client_factory=slow_client)) as client:
        call = asyncio.create_task(client.call_tool("jev_noul", QUESTION))
        longest = 0.0
        while not call.done():
            before = time.monotonic()
            await asyncio.sleep(0.01)
            longest = max(longest, time.monotonic() - before)
        assert (await call).structured_content["error"]["code"] == "missing_credential"
    assert longest < 0.4


def test_names_in_a_key_file_count_in_any_case_on_windows(tmp_path: Path, monkeypatch):
    for name in (*SERVICE_SETTINGS, "DOTENV_PATH"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "keys.env"
    path.write_text("jev_token=first\nJEV_TOKEN=second\nJev_Model=jev-1.13.0\n", encoding="utf-8")
    monkeypatch.setenv("JEV_ENV_FILE", str(path))
    windows = {"JEV_TOKEN": "first", "JEV_MODEL": "jev-1.13.0"}
    assert service_settings() == (windows if sys.platform == "win32" else {"JEV_TOKEN": "second"})


def test_a_stop_does_not_wait_for_a_call_that_hangs(server):
    connection = send_call(server.port, "hang")
    connection.sock.settimeout(1)
    with pytest.raises(TimeoutError):
        connection.getresponse().read()
    stop = signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM
    server.process.send_signal(stop)
    # Well below the 60 seconds of the call, and below the 5 seconds a supervisor would wait.
    server.process.wait(5)
    connection.close()


def test_connections_that_are_reset_at_once_do_not_close_the_port(capfd, tmp_path: Path):
    # On Windows, Python closes a listening socket after one failed accept.
    at_once = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
    port = free_port()
    env = http_environment(port, JEV_TOKEN="test-key")
    # Not from the fixture: what a server from there writes is not seen here.
    with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path) as process:
        for _ in range(12):
            for _ in range(250):
                with socket.socket() as client:
                    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, at_once)
                    client.setblocking(False)
                    client.connect_ex(("127.0.0.1", port))
                    select.select([], [client], [], 0.05)
            assert request(port, "GET", "/healthCheck", {}) == (200, "ok")
        assert process.poll() is None
        written = capfd.readouterr().err
    assert "session manager started" in written, "the log of the server is here"
    assert len(written) < 2000, "the log would fill up"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has this event loop")
@pytest.mark.parametrize("at_once", [True, False])
@pytest.mark.parametrize("resets", [0, 3])
def test_a_listener_that_cannot_accept_waits_logs_and_recovers(
    monkeypatch, caplog, at_once: bool, resets: int
):
    works = asyncio.IocpProactor.accept
    tries = 0
    broken = True

    def accept(proactor, listener):
        nonlocal tries
        if not broken:
            return works(proactor, listener)
        tries += 1
        # The fault can also start while connections are being reset.
        reset = tries <= resets
        text, number = ("a reset", 64) if reset else ("no buffer space", 10055)
        error = OSError(22, text, None, number)
        if at_once and not reset:
            raise error
        attempt = asyncio.get_running_loop().create_future()
        attempt.set_exception(error)
        return attempt

    async def serve() -> None:
        nonlocal broken
        answered = asyncio.Event()
        listener = await asyncio.start_server(lambda *_: answered.set(), "127.0.0.1", 0)
        await asyncio.sleep(1)
        broken = False
        _, writer = await asyncio.open_connection(*listener.sockets[0].getsockname())
        await asyncio.wait_for(answered.wait(), 5)
        writer.close()
        listener.close()

    monkeypatch.setattr(asyncio.IocpProactor, "accept", accept)
    with asyncio.Runner(loop_factory=new_event_loop) as runner:
        runner.run(serve())
    assert 3 <= tries - resets <= 15
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert "no buffer space" in caplog.text
