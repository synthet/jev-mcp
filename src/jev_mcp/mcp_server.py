"""Maintained-SDK MCP adapter exposing TypeSafe System One judgments."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any

import anyio.to_thread
from mcp.server import MCPServer
from mcp.types import CallToolResult, Icon, TextContent, ToolAnnotations
from pydantic import Field, WithJsonSchema

from .client import JevClient, default_model, default_timeout, resolve_api_key
from .dotenv_util import ENV_FILE_POINTERS, load_credential_env, service_settings
from .errors import JevMcpError, error
from .http_mode import http_settings, run_http
from .icon import PNG
from .images import MAX_TOTAL_BYTES
from .models import ToolEnvelope
from .packs import PACKS

INSTRUCTIONS = (
    "Jev evaluates bounded semantic questions using a paid external TypeSafe service. "
    "Use raw evidence as state and one narrow judgment per question. Question IDs are labels; "
    "put the full meaning in instructions. Batch independent questions over shared state. "
    "Include a no-match option when a Choice may have no suitable answer. Score criteria are "
    "ordered from low to high and scores range from 0 to N-1. A Noul near 0.5 is uncertainty. "
    "Confidence is not proof of correctness or authorization to act. Keep arithmetic, tests, "
    "permissions, and execution in host code. Read jev://packs/verify or "
    "jev://packs/rerank for examples. "
    "Images and Box are experimental: set allow_images=true and pass assets as "
    "{alias: absolute path} or {alias: {type: image, data_base64: ..., format: png|jpeg}}. "
    "Local paths require JEV_IMAGE_ROOTS. Reference {{image:alias}} anywhere in nested "
    "state, instructions, or criteria, including inside text. Images require Jev 1.13+; "
    "Box requires 1.14+. Box always returns a box; gate optional targets with a Noul "
    "presence question in host code. long_context=true enables bounded larger text requests."
)
# The images of one request as base64, and the longest text next to them.
MAX_BODY_BYTES = MAX_TOTAL_BYTES * 4 // 3 + 8 * 1024 * 1024
# The client code checks that these are strings, and stops at the first one that is not. The MCP
# library would describe every wrong entry, and 1.2 MiB of them took 145 MiB.
ImagePath = Annotated[Any, WithJsonSchema({"type": "string"})]
Images = Annotated[
    dict[str, ImagePath] | None,
    Field(description=(
        'Optional {alias: local PNG/JPEG path}; reference as "{{image:alias}}" in state.'
    )),
]
ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=True,
)
State = Annotated[
    Any, Field(description="Raw text or structured evidence to judge; omit secrets.")
]
Instructions = Annotated[
    Any, Field(description="One self-contained question, not a desired verdict.")
]


def _icon() -> Icon:
    """The icon of this server, for the server info. It is embedded, so a client needs no download.

    It names no sizes, because some versions of Cursor refused a server that did.
    """
    return Icon(src=f"data:image/png;base64,{PNG}", mime_type="image/png")


def _failed(payload: ToolEnvelope) -> CallToolResult:
    """The same answer as before, with the mark of MCP that tells a client that the call failed."""
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=payload, is_error=True,
    )


def create_server(
    *,
    client: JevClient | None = None,
    client_factory: Callable[[], JevClient] | None = None,
    max_response_bytes: int = 512_000,
) -> MCPServer:
    mcp = MCPServer(
        "jev-mcp", version=version("jev-mcp"), instructions=INSTRUCTIONS, icons=[_icon()]
    )

    def get_client() -> JevClient:
        if client is not None:
            return client
        if client_factory is not None:
            return client_factory()
        return JevClient()

    async def result(**kwargs: Any) -> Any:
        try:
            try:
                # In a thread, because it can read the key file, and that can be on a slow drive.
                service = await anyio.to_thread.run_sync(get_client)
                payload: ToolEnvelope = {"ok": True, "result": await service.asystem_one(**kwargs)}
            except JevMcpError as exc:
                payload = {"ok": False, "error": exc.as_dict()}
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            if len(encoded) > max_response_bytes:
                raise error(
                    "response_too_large",
                    "Response exceeded the configured MCP size limit.",
                    next_steps=["Narrow state or ask fewer questions in one call."],
                )
        except JevMcpError as exc:
            payload = {"ok": False, "error": exc.as_dict()}
        except Exception:
            payload = {
                "ok": False,
                "error": {
                    "code": "internal_error",
                    "message": "The operation failed internally.",
                    "details": {},
                    "retryable": False,
                    "next_steps": [],
                },
            }
        return payload if payload["ok"] else _failed(payload)

    @mcp.tool(annotations=ANNOTATIONS)
    async def jev_choice(
        state: State,
        instructions: Instructions,
        criteria: dict[str, Any],
        model: str | None = None,
        question_id: str = "answer",
        images: Images = None,
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
    ) -> ToolEnvelope:
        """Evaluate one Choice question against text/structured state and optional images."""
        return await result(
            state=state,
            questions={
                question_id: {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": criteria,
                }
            },
            model=model,
            images=images, assets=assets, allow_images=allow_images, long_context=long_context,
        )

    @mcp.tool(annotations=ANNOTATIONS)
    async def jev_score(
        state: State,
        instructions: Instructions,
        criteria: Annotated[list[Any], Field(description="Ordered rubric, low to high; 0 to N-1.")],
        model: str | None = None,
        question_id: str = "answer",
        images: Images = None,
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
    ) -> ToolEnvelope:
        """Evaluate one Score question against text/structured state and optional images."""
        return await result(
            state=state,
            questions={
                question_id: {
                    "type": "score",
                    "instructions": instructions,
                    "criteria": criteria,
                }
            },
            model=model,
            images=images, assets=assets, allow_images=allow_images, long_context=long_context,
        )

    @mcp.tool(annotations=ANNOTATIONS)
    async def jev_noul(
        state: State,
        instructions: Instructions,
        criteria: dict[str, Any] | None = None,
        model: str | None = None,
        question_id: str = "answer",
        images: Images = None,
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
    ) -> ToolEnvelope:
        """Evaluate one Noul (yes/no probability) question against state and optional images."""
        spec: dict[str, Any] = {"type": "noul", "instructions": instructions}
        if criteria is not None:
            spec["criteria"] = criteria
        return await result(
            state=state,
            questions={question_id: spec},
            model=model,
            images=images, assets=assets, allow_images=allow_images, long_context=long_context,
        )

    @mcp.tool(annotations=ANNOTATIONS)
    async def jev_system_one(
        state: State,
        questions: dict[str, Any],
        model: str | None = None,
        images: Images = None,
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
    ) -> ToolEnvelope:
        """Evaluate several typed Choice/Score/Noul/Box questions against one state.

        Box questions need images and return one box each."""
        return await result(state=state, questions=questions, model=model, images=images,
                            assets=assets, allow_images=allow_images, long_context=long_context)

    @mcp.tool(annotations=ANNOTATIONS)
    async def jev_box(
        state: State,
        instructions: Instructions,
        model: str | None = None,
        question_id: str = "answer",
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
        images: Images = None,
    ) -> ToolEnvelope:
        """Locate a target as normalized edges; pair optional targets with Noul in host code."""
        return await result(
            state=state, questions={question_id: {"type": "box", "instructions": instructions}},
            model=model, assets=assets, images=images,
            allow_images=allow_images, long_context=long_context,
        )

    @mcp.resource("jev://packs/verify", mime_type="application/json")
    def verification_pack() -> str:
        """Example evidence verification questions; no provider request."""
        return json.dumps(PACKS["verify"])

    @mcp.resource("jev://packs/rerank", mime_type="application/json")
    def reranking_pack() -> str:
        """Example independent relevance questions; sort scores in host code."""
        return json.dumps(PACKS["rerank"])

    return mcp


def _project_root() -> Path:
    source_root = Path(__file__).resolve().parents[1]
    return source_root.parent if source_root.name == "src" else Path.cwd()


def run_stdio(
    *,
    client: JevClient | None = None,
    client_factory: Callable[[], JevClient] | None = None,
) -> None:
    load_credential_env(project_root=_project_root())
    server = create_server(client=client, client_factory=client_factory)
    server.run(transport="stdio")


def _http_client() -> JevClient:
    env = service_settings()
    return JevClient(
        api_key=resolve_api_key(env),
        model=default_model(env),
        timeout_seconds=default_timeout(env),
    )


def run_server(*, project_root: Path | None = None) -> None:
    """Serve one client over stdio, or many over HTTP when ``JEV_MCP_TRANSPORT=http``.

    ``project_root`` is a folder whose ``.env`` file counts first in stdio mode.
    """
    try:
        # Before any .env file is loaded.
        settings = http_settings("JEV_MCP")
        if settings:
            for pointer in ENV_FILE_POINTERS:
                raw = os.environ.get(pointer)
                if raw and not Path(raw).is_absolute():
                    raise ValueError(f"{pointer} must be a full path in HTTP mode.")
    except ValueError as exc:
        sys.exit(f"jev-mcp: {exc}")
    if settings:
        server = create_server(client_factory=_http_client)
        run_http(server, settings, max_body_bytes=MAX_BODY_BYTES)
        return
    load_credential_env(project_root=project_root or _project_root())
    run_stdio()
