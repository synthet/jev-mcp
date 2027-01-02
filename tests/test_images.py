from __future__ import annotations

import builtins
import io
import json
import logging
import os
import struct
import sys
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import Client

from jev_mcp.client import JevClient
from jev_mcp.errors import JevMcpError
from jev_mcp.images import (
    IMAGES_HEADER,
    image_roots,
    image_size,
    load_images,
    substitute_images,
)
from jev_mcp.mcp_server import create_server


def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def jpeg(width: int, height: int) -> bytes:
    from io import BytesIO

    from PIL import Image
    stream = BytesIO()
    Image.new("RGB", (width, height), "blue").save(stream, "JPEG")
    return stream.getvalue()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (allowed / "a.png").write_bytes(png(300, 400))
    (allowed / "b.jpg").write_bytes(jpeg(640, 480))
    (allowed / "tiny.png").write_bytes(png(100, 400))
    (allowed / "fake.png").write_bytes(b"not an image at all")
    (tmp_path / "outside.png").write_bytes(png(300, 300))
    return allowed


def test_image_size_reads_png_and_jpeg_headers(root: Path):
    assert image_size((root / "a.png").read_bytes()) == ("png", 300, 400)
    assert image_size((root / "b.jpg").read_bytes()) == ("jpeg", 640, 480)


def test_images_are_disabled_without_allowed_roots(root: Path):
    with pytest.raises(JevMcpError) as exc:
        load_images({"a": str(root / "a.png")}, roots=[])
    assert exc.value.code == "images_disabled"


@pytest.mark.parametrize("name", ["../outside.png", "fake.png", "tiny.png", "missing.png"])
def test_unsafe_or_invalid_images_are_rejected(root: Path, name: str):
    with pytest.raises(JevMcpError) as exc:
        load_images({"a": str(root / name)}, roots=[root])
    assert exc.value.code == "invalid_input"


def test_placeholders_must_match_aliases_exactly(root: Path):
    loaded = load_images({"a": str(root / "a.png")}, roots=[root])
    with pytest.raises(JevMcpError):
        substitute_images({"x": "{{image:b}}"}, loaded)  # unknown alias
    with pytest.raises(JevMcpError):
        substitute_images({"x": "no images here"}, loaded)  # unused alias
    state, assets = substitute_images({"x": "{{image:a}}", "note": "see {{image:a}}"}, loaded)
    assert state["x"].__class__.__name__ == "Image"
    assert "{{image:a}}" not in state["note"]
    assert str(list(assets.values())[0]) in state["note"]


class FakeImageSdk:
    calls: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    async def aclose(self) -> None:
        return None

    async def system_one(self, state: Any, questions: Any, *, model: str | None = None,
                         **kwargs: Any) -> Any:
        FakeImageSdk.calls.append(
            {"state": state, "questions": questions, "model": model, **kwargs})
        return SimpleNamespace(
            model=model, usage=SimpleNamespace(input_tokens=1500, output_tokens=3),
            choices={}, scores={},
            nouls={q: SimpleNamespace(noul=0.2) for q, v in questions.items()
                   if v.__class__.__name__ == "Noul"},
            boxes={q: SimpleNamespace(box=SimpleNamespace(top=0.1, bottom=0.6, left=0.2, right=0.7),
                                      confidence=0.8)
                   for q, v in questions.items() if v.__class__.__name__ == "Box"},
        )


def _payload(raw: Any) -> dict[str, Any]:
    value = raw.structured_content
    assert raw.is_error is not value["ok"]
    return value["result"] if set(value) == {"result"} else value


@pytest.mark.asyncio
async def test_image_request_sends_assets_header_and_normalizes_box(root: Path, monkeypatch):
    monkeypatch.setenv("JEV_IMAGE_ROOTS", str(root))
    FakeImageSdk.calls.clear()
    client = JevClient(api_key="test-key", async_sdk_factory=FakeImageSdk)
    async with Client(create_server(client=client)) as mcp_client:
        raw = await mcp_client.call_tool("jev_system_one", {
            "state": {"a": "{{image:a}}", "b": "{{image:b}}"},
            "images": {"a": str(root / "a.png"), "b": str(root / "b.jpg")},
            "questions": {
                "same_head": {"type": "noul",
                              "instructions": "Does the bird face the same way in `a` and `b`?"},
                "bird": {"type": "box", "instructions": "the bird in `a`"},
            },
            "model": "jev-1.14.0",
            "allow_images": True,
        })
    payload = _payload(raw)
    assert payload["ok"] is True, payload
    answers = payload["result"]["answers"]
    assert answers["same_head"] == {"type": "noul", "noul": 0.2}
    assert answers["bird"]["type"] == "box"
    assert answers["bird"]["box"] == {"top": 0.1, "bottom": 0.6, "left": 0.2, "right": 0.7}
    call = FakeImageSdk.calls[-1]
    assert call["extra_headers"] == {IMAGES_HEADER: "true"}
    assert call["state"]["a"].__class__.__name__ == "Image"


@pytest.mark.asyncio
async def test_image_request_requires_a_pinned_image_model(root: Path, monkeypatch):
    monkeypatch.setenv("JEV_IMAGE_ROOTS", str(root))
    client = JevClient(api_key="test-key", model="jev-1.12.0", async_sdk_factory=FakeImageSdk)
    async with Client(create_server(client=client)) as mcp_client:
        raw = await mcp_client.call_tool("jev_noul", {
            "state": {"a": "{{image:a}}"}, "images": {"a": str(root / "a.png")},
            "allow_images": True,
            "instructions": "Is a bird visible in `a`?",
        })
    payload = _payload(raw)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_box_without_images_is_rejected(monkeypatch):
    client = JevClient(api_key="test-key", async_sdk_factory=FakeImageSdk)
    async with Client(create_server(client=client)) as mcp_client:
        raw = await mcp_client.call_tool("jev_system_one", {
            "state": "text only",
            "allow_images": True,
            "questions": {"bird": {"type": "box", "instructions": "the bird"}},
        })
    assert _payload(raw)["error"]["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_text_only_requests_send_no_image_header():
    FakeImageSdk.calls.clear()
    client = JevClient(api_key="test-key", async_sdk_factory=FakeImageSdk)
    async with Client(create_server(client=client)) as mcp_client:
        raw = await mcp_client.call_tool(
            "jev_noul", {"state": "hi", "instructions": "Is this a greeting?"})
    assert _payload(raw)["ok"] is True
    assert "extra_headers" not in FakeImageSdk.calls[-1]


# Nothing may open these. The name cannot exist (RFC 2606), and the stand-in below stops every try.
NETWORK = [
    r"\\host.invalid\share\a.png",
    "//host.invalid/share/a.png",
    r"\/host.invalid/share\a.png",
    r"\\?\UNC\host.invalid\share\a.png",
    "//?/UNC/host.invalid/share/a.png",
    r"\\.\UNC\host.invalid\share\a.png",
    r"\\?\GLOBALROOT\Device\Mup\host.invalid\share\a.png",
    r"\??\UNC\host.invalid\share\a.png",
    r"\\.\pipe\a.png",
    r"\\.\C:\a.png",
]


# The names of links in these tests. The system follows a link by itself when it gets a longer path.
LINKS = {"net", "out", "first", "in", "x ", "y..", "NUL"}


class Touched(BaseException):
    """Something opened a path that it must not. A handler for ordinary errors does not catch it."""


@pytest.fixture
def secret(tmp_path: Path, monkeypatch) -> Path:
    """A folder next to the allowed one. Opening it, or a network path, ends the test.

    So does a path that goes on below a link, because that opens the target of the link.
    The stand-in comes before the functions that Python, and so pathlib, asks the system with.
    """
    folder = tmp_path / "secret"
    folder.mkdir()
    (folder / "a.png").write_bytes(png(300, 300))
    allowed = tmp_path / "allowed"

    def below_a_link(path: Path) -> bool:
        return path.is_relative_to(allowed) and not LINKS.isdisjoint(
            path.parent.parts[len(allowed.parts):])

    def guarded(function):
        def call(path, *args, **kwargs):
            if isinstance(path, str | os.PathLike):
                text = os.fspath(path).replace("/", "\\")
                if (text.startswith(("\\\\", "\\??\\")) or Path(path).is_relative_to(folder)
                        or below_a_link(Path(path))):
                    raise Touched(f"{function.__name__}: {path}")
            return function(path, *args, **kwargs)
        return call

    for module, names in (
        (os, ("stat", "lstat", "readlink", "open", "access", "listdir", "scandir")),
        (os.path, ("realpath", "exists", "lexists", "isfile", "isdir", "islink", "isjunction")),
        (io, ("open",)),
        (builtins, ("open",)),
    ):
        for name in names:
            if hasattr(module, name):
                monkeypatch.setattr(module, name, guarded(getattr(module, name)))
    return folder


def link(at: Path, to: Path) -> None:
    """A link to a folder. On Windows a junction, because a symlink needs a special right there."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(to), str(at))
    else:
        at.symlink_to(to, target_is_directory=True)


def refusal(source: Any, *roots: Path) -> dict[str, Any]:
    with pytest.raises(JevMcpError) as caught:
        load_images({"a": source}, roots=list(roots))
    return caught.value.as_dict()


@pytest.mark.parametrize("touch", [
    lambda path: Path(path).resolve(strict=True),
    lambda path: Path(path).stat(),
    lambda path: Path(path).exists(),
    lambda path: Path(path).is_file(),
    lambda path: Path(path).read_bytes(),
    lambda path: os.lstat(path),
    lambda path: os.readlink(path),
    lambda path: builtins.open(path, "rb").close(),
], ids=["resolve", "stat", "exists", "is_file", "read", "lstat", "readlink", "open"])
def test_the_stand_in_stops_every_way_to_open_a_path(root: Path, secret: Path, touch):
    for path in (*NETWORK, str(secret / "a.png"), str(root / "net" / "a.png")):
        with pytest.raises(Touched):
            touch(path)


@pytest.mark.parametrize("path", NETWORK)
def test_a_network_path_is_refused_before_anything_opens_it(root: Path, secret: Path, path: str):
    expected = refusal(str(root / "missing.png"), root)
    assert refusal(path, root) == expected
    assert refusal({"path": path}, root) == expected


@pytest.mark.skipif(sys.platform != "win32", reason="elsewhere these are names of local files")
@pytest.mark.parametrize("path", [path for path in NETWORK if not path.startswith("\\??")])
def test_a_network_path_is_not_an_allowed_folder(root: Path, secret: Path, path: str):
    folder = path.removesuffix("a.png")
    assert image_roots({"JEV_IMAGE_ROOTS": folder}) == []
    both = image_roots({"JEV_IMAGE_ROOTS": os.pathsep.join([folder, str(root)])})
    assert refusal(path, *both)["code"] == "invalid_input"
    assert load_images({"a": str(root / "a.png")}, both)["a"].width == 300


def test_one_error_for_every_path_that_cannot_be_used(root: Path, secret: Path):
    expected = refusal(str(root / "missing.png"), root)
    assert expected["code"] == "invalid_input"
    for path in (
        secret / "a.png",
        secret / "missing.png",
        secret,
        root.parent / "allowed-too" / "a.png",
        f"{root}/../secret/a.png",
        root,
        root / "missing" / "a.png",
        root / "a.png" / "b.png",
        root / "a\0.png",
        root / "a.png::$DATA",
        root / "NUL",
        "a.png",
        "",
    ):
        assert refusal(str(path), root) == expected, path


def test_a_link_out_of_the_allowed_folder_is_not_followed(root: Path, secret: Path):
    link(root / "out", secret)
    link(root / "first", root / "out")
    expected = refusal(str(root / "missing.png"), root)
    for path in ("out/a.png", "out/missing.png", "out", "first/a.png"):
        assert refusal(str(root / path), root) == expected, path


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows changes such names")
@pytest.mark.parametrize("name", ["x ", "y..", "NUL"])
def test_a_link_with_a_name_that_windows_changes_is_not_followed(
    root: Path, secret: Path, name: str
):
    import _winapi

    # For "x " Windows looks at the folder "x" when the name is the last one of a path, and at the
    # link when more follows. Only the long form of a path can create such a name.
    if name != "NUL":
        (root / name.rstrip(" .")).mkdir()
    at = f"\\\\?\\{root}\\{name}"
    _winapi.CreateJunction(str(secret), at)
    try:
        expected = refusal(str(root / "missing.png"), root)
        for file in ("a.png", "missing.png"):
            assert refusal(f"{root}\\{name}\\{file}", root) == expected
    finally:
        os.rmdir(at)


def test_a_very_long_path_is_refused_quickly(root: Path, secret: Path):
    expected = refusal(str(root / "missing.png"), root)
    start = time.perf_counter()
    for folder in (root, root.parent):
        assert refusal(f"{folder}/" + "a/" * 30_000 + "a.png", root) == expected
    # It took more than 10 s when the time grew with the square of the length.
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize("target", [*NETWORK, r"\host.invalid\share", "..", "../.."])
def test_the_target_of_a_link_is_checked_before_it_is_followed(
    root: Path, secret: Path, monkeypatch, target: str
):
    # A real link to a network path could make Windows ask for that path, so only its text is real.
    (root / "sub").mkdir()
    link(root / "net", root / "sub")
    asked = []
    monkeypatch.setattr(os, "readlink", lambda path: asked.append(Path(path)) or target)
    expected = refusal(str(root / "missing.png"), root)
    assert refusal(str(root / "net" / "a.png"), root) == expected
    assert set(asked) == {root / "net"}


def test_links_that_stay_in_the_allowed_folder_work(root: Path, secret: Path):
    (root / "sub").mkdir()
    (root / "sub" / "c.png").write_bytes(png(320, 300))
    link(root / "in", root / "sub")
    link(root / "first", root / "in")
    for path in ("in/c.png", "first/c.png", "in/../a.png"):
        assert load_images({"a": str(root / path)}, [root])["a"].height in (300, 400)


def test_links_in_a_circle_are_refused(root: Path, secret: Path):
    (root / "two").mkdir()
    link(root / "one", root / "two")
    (root / "two").rmdir()
    link(root / "two", root / "one")
    assert refusal(str(root / "one" / "a.png"), root) == refusal(str(root / "missing.png"), root)


def test_an_allowed_folder_can_be_a_link(root: Path, secret: Path):
    alias = root.parent / "alias"
    link(alias, root)
    for folder in (alias, root):
        assert load_images({"a": str(folder / "a.png")}, [alias])["a"].width == 300


def many(value: Any) -> dict[str, Any]:
    return {f"k{number}": value for number in range(5000)}


@pytest.mark.parametrize("sources", [
    {"images": many(1)},
    {"images": many(["a"])},
    {"images": many("C:/a.png")},
    {"images": json.dumps(many(1))},
    {"images": {"a": 1}},
    {"images": {"a": "C:/a.png", "b": many(1)}},
    {"images": {"a": {"path": "C:/a.png"}}},
    {"images": {}},
    {"assets": many(1)},
    {"assets": json.dumps(many(1))},
    {"assets": {"a": 1}},
    {"assets": {"a": many(1)}},
], ids=lambda value: f"{next(iter(value))}-{str(value)[10:40]}")
async def test_wrong_image_entries_get_a_short_answer(
    root: Path, monkeypatch, caplog, sources: dict[str, Any]
):
    monkeypatch.setenv("JEV_IMAGE_ROOTS", str(root))
    caplog.set_level(logging.DEBUG)
    FakeImageSdk.calls.clear()
    client = JevClient(api_key="test-key", async_sdk_factory=FakeImageSdk)
    async with Client(create_server(client=client)) as mcp_client:
        raw = await mcp_client.call_tool("jev_noul", {
            "state": "{{image:a}}", "instructions": "b?", "allow_images": True, **sources,
        })
    assert _payload(raw)["error"]["code"] == "invalid_input"
    assert len(raw.content[0].text) < 1000
    assert len(caplog.text) < 10_000
    assert FakeImageSdk.calls == []


async def test_the_schema_still_says_that_images_are_paths():
    async with Client(create_server(client=JevClient(api_key="test-key"))) as mcp_client:
        tools = (await mcp_client.list_tools()).tools
    for tool in tools:
        shape = tool.input_schema["properties"]["images"]["anyOf"][0]
        assert shape == {"type": "object", "additionalProperties": {"type": "string"}}
