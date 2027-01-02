"""TypeSafe System One client wrapper for Jev MCP."""

from __future__ import annotations

import math
import os
from functools import partial
from typing import Any, Protocol

import anyio
import anyio.lowlevel
from pydantic import ValidationError

from .errors import JevMcpError, error
from .images import (
    IMAGES_HEADER,
    LONG_CONTEXT_HEADER,
    image_roots,
    load_images,
    require_image_model,
    substitute_images,
)
from .limits import validate_request
from .normalize import normalize_response
from .transport import BoundedAsyncClient, BoundedClient

API_KEY_ENVS = ("JEV_TOKEN", "TYPESAFE_API_KEY")
DEFAULT_MODEL = "jev-1.14.0"
DEFAULT_TIMEOUT_SECONDS = 30.0


class SystemOneClient(Protocol):
    def system_one(
        self,
        *,
        state: Any,
        questions: dict[str, Any],
        model: str | None = None,
    ) -> Any: ...


def resolve_api_key(environ: dict[str, str] | None = None) -> str:
    env = environ if environ is not None else os.environ
    for name in API_KEY_ENVS:
        value = env.get(name)
        if value:
            return value
    raise error(
        "missing_credential",
        "No TypeSafe API key found in the environment.",
        next_steps=[
            "Set JEV_TOKEN (preferred) or TYPESAFE_API_KEY in the environment, or in the file that "
            "JEV_ENV_FILE names with its full path.",
            "Only in stdio mode, a .env file in the project folder works too (see env.example). "
            "Never commit secrets.",
        ],
    )


def default_model(environ: dict[str, str] | None = None) -> str:
    env = environ if environ is not None else os.environ
    return (env.get("JEV_MODEL") or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def default_timeout(environ: dict[str, str] | None = None) -> float:
    env = environ if environ is not None else os.environ
    raw = env.get("JEV_TIMEOUT_SECONDS")
    if raw is None or raw == "":
        return DEFAULT_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise error(
            "invalid_input",
            "JEV_TIMEOUT_SECONDS must be a positive number.",
            next_steps=["Set JEV_TIMEOUT_SECONDS to a positive float, e.g. 30."],
        ) from exc
    if not math.isfinite(value) or value <= 0:
        raise error(
            "invalid_input",
            "JEV_TIMEOUT_SECONDS must be a positive number.",
            next_steps=["Set JEV_TIMEOUT_SECONDS to a positive float, e.g. 30."],
        )
    return value


def build_questions(raw_questions: dict[str, Any]) -> dict[str, Any]:
    """Build SDK question objects from a JSON-friendly mapping."""
    try:
        from typesafe_sdk import Choice, Noul, Score
    except ImportError as exc:
        raise error(
            "missing_typesafe_sdk",
            "Install typesafe-sdk to call System One.",
            next_steps=["pip install -e .  # or: pip install typesafe-sdk"],
        ) from exc

    if not isinstance(raw_questions, dict) or not raw_questions:
        raise error(
            "invalid_input",
            "questions must be a non-empty object keyed by question id.",
            next_steps=["Pass at least one question with type choice|score|noul."],
        )

    built: dict[str, Any] = {}
    for qid, spec in raw_questions.items():
        if not isinstance(qid, str) or not qid:
            raise error(
                "invalid_input",
                "Each question id must be a non-empty string.",
            )
        if not isinstance(spec, dict):
            raise error(
                "invalid_input",
                f"Question '{qid}' must be an object.",
                question_id=qid,
            )
        qtype = spec.get("type")
        instructions = spec.get("instructions")
        if (instructions is None or instructions == {} or instructions == []
                or isinstance(instructions, str) and not instructions.strip()):
            raise error(
                "invalid_input",
                f"Question '{qid}' requires non-empty instructions.",
                question_id=qid,
            )
        if qtype == "choice":
            criteria = spec.get("criteria")
            if not isinstance(criteria, dict) or not criteria:
                raise error(
                    "invalid_input",
                    f"Choice question '{qid}' requires a non-empty criteria object.",
                    question_id=qid,
                )
            built[qid] = Choice(instructions=instructions, criteria=criteria)
        elif qtype == "score":
            criteria = spec.get("criteria")
            if not isinstance(criteria, list) or not criteria:
                raise error(
                    "invalid_input",
                    f"Score question '{qid}' requires a non-empty criteria list.",
                    question_id=qid,
                )
            built[qid] = Score(instructions=instructions, criteria=criteria)
        elif qtype == "noul":
            criteria = spec.get("criteria")
            if criteria is None:
                built[qid] = Noul(instructions=instructions)
            elif isinstance(criteria, dict):
                built[qid] = Noul(instructions=instructions, criteria=criteria)
            else:
                raise error(
                    "invalid_input",
                    f"Noul question '{qid}' criteria must be an object when provided.",
                    question_id=qid,
                )
        elif qtype == "box":
            from typesafe_sdk import Box

            if "criteria" in spec:
                raise error("invalid_input", "Box questions do not accept criteria.")
            built[qid] = Box(instructions=instructions)
        else:
            raise error(
                "invalid_input",
                f"Question '{qid}' has unsupported type '{qtype}'.",
                question_id=qid,
                next_steps=["Use type: choice, score, noul, or box (box needs images)."],
            )
    return built


def validate_state(state: Any) -> Any:
    if isinstance(state, (str, dict)):
        return state
    if isinstance(state, list):
        return state
    raise error(
        "invalid_input",
        "state must be a string, object, or array of JSON evidence.",
        next_steps=[
            "Use assets and explicit allow_images for image references.",
        ],
    )


class JevClient:
    """Thin wrapper around typesafe_sdk.TypeSafeClient."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        sdk_factory: Any | None = None,
        async_sdk_factory: Any | None = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else resolve_api_key()
        self.model = model if model is not None else default_model()
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else default_timeout()
        )
        self._sdk_factory = sdk_factory
        self._async_sdk_factory = async_sdk_factory
        if (isinstance(self.timeout_seconds, bool)
                or not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0):
            raise error("invalid_input", "Timeout must be finite and positive.")

    def _open_sdk(self) -> Any:
        if self._sdk_factory is not None:
            return self._sdk_factory(
                api_key=self.api_key,
                model=self.model,
                timeout=self.timeout_seconds,
            )
        try:
            from typesafe_sdk import TypeSafeClient
        except ImportError as exc:
            raise error(
                "missing_typesafe_sdk",
                "Install typesafe-sdk to call System One.",
                next_steps=["pip install -e .  # or: pip install typesafe-sdk"],
            ) from exc
        return TypeSafeClient(
            api_key=self.api_key,
            model=self.model,
            timeout=self.timeout_seconds,
            http_client=BoundedClient(timeout=self.timeout_seconds),
        )

    def _prepare(self, **kwargs: Any):
        kwargs["model"] = kwargs.get("model") or self.model
        return prepare_request(**kwargs)

    def system_one(
        self, *, state: Any, questions: dict[str, Any], model: str | None = None,
        images: dict[str, str] | None = None,
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
    ) -> dict[str, Any]:
        validated_state, built, request_model, options = self._prepare(
            state=state, questions=questions, model=model, images=images,
            assets=assets, allow_images=allow_images, long_context=long_context,
        )
        try:
            with self._open_sdk() as client:
                response = client.system_one(
                    state=validated_state,
                    questions=built,
                    model=request_model,
                    **options,
                )
        except Exception as exc:  # noqa: BLE001 — map SDK failures to structured errors
            raise _sdk_error(exc) from exc
        return normalize_response(response, questions=questions)

    async def asystem_one(
        self, *, state: Any, questions: dict[str, Any], model: str | None = None,
        images: dict[str, str] | None = None,
        assets: dict[str, Any] | None = None,
        allow_images: bool = False,
        long_context: bool = False,
    ) -> dict[str, Any]:
        # In a thread, because a slow drive or large images would hold up every other client.
        validated_state, built, request_model, options = await anyio.to_thread.run_sync(
            partial(
                self._prepare, state=state, questions=questions, model=model, images=images,
                assets=assets, allow_images=allow_images, long_context=long_context,
            )
        )
        # A thread cannot be cancelled. If the client left in the meantime, end here, before the
        # call that costs money.
        await anyio.lowlevel.checkpoint_if_cancelled()
        from typesafe_sdk import AsyncTypeSafeClient

        kwargs = dict(api_key=self.api_key, model=self.model, timeout=self.timeout_seconds)
        sdk = (self._async_sdk_factory(**kwargs) if self._async_sdk_factory is not None
               else AsyncTypeSafeClient(
                   **kwargs, http_client=BoundedAsyncClient(timeout=self.timeout_seconds),
               ))
        try:
            with anyio.fail_after(self.timeout_seconds):
                response = await sdk.system_one(
                    state=validated_state, questions=built, model=request_model,
                    **options,
                )
            return normalize_response(response, questions=questions)
        except TimeoutError as exc:
            raise error("request_timeout", "The total request deadline expired.",
                        next_steps=["Reduce the request or check provider availability."]) from exc
        except Exception as exc:
            raise _sdk_error(exc) from exc
        finally:
            with anyio.CancelScope(shield=True):
                await sdk.aclose()


def _sdk_error(exc: Exception) -> JevMcpError:
    from typesafe_sdk import TypeSafeAPIConnectionError, TypeSafeAPIError

    if isinstance(exc, JevMcpError):
        return exc
    retryable = isinstance(exc, TypeSafeAPIConnectionError) or (
        isinstance(exc, TypeSafeAPIError)
        and (exc.status in {408, 429} or 500 <= exc.status < 600)
    )
    return error(
        "typesafe_error", "TypeSafe System One request failed.", retryable=retryable,
        next_steps=["Retry if transient; otherwise verify credentials and provider connectivity."],
    )

def prepare_request(
    *,
    state: Any,
    questions: dict[str, Any],
    model: str | None = None,
    images: dict[str, str] | None = None,
    assets: dict[str, Any] | None = None,
    allow_images: bool = False,
    long_context: bool = False,
) -> tuple[Any, dict[str, Any], str, dict[str, Any]]:
    validated_state = validate_state(state)
    if not isinstance(questions, dict) or not questions:
        raise error("invalid_input", "questions must be a non-empty object.")
    if type(allow_images) is not bool or type(long_context) is not bool:
        raise error("invalid_input", "Feature opt-ins must be booleans.")
    request_model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    validate_request(validated_state, questions, request_model, long_context=long_context)
    if images is not None and assets is not None:
        raise error("invalid_input", "Pass assets or the legacy images map, not both.")
    if isinstance(images, dict) and not all(isinstance(path, str) for path in images.values()):
        raise error("invalid_input", "images must map each alias to a path.",
                    next_steps=["Pass image data in assets."])
    sources = assets if assets is not None else images
    has_box = any(isinstance(spec, dict) and spec.get("type") == "box"
                  for spec in questions.values())
    if has_box and not sources:
        raise error("invalid_input", "Box questions need at least one image.")
    if sources is not None:
        require_image_model(request_model, box=has_box)
    if (sources or has_box) and not allow_images:
        raise error("images_disabled", "Images and Box require allow_images=true.")
    options: dict[str, Any] = {}
    headers = {}
    if allow_images:
        headers[IMAGES_HEADER] = "true"
    if long_context:
        headers[LONG_CONTEXT_HEADER] = "true"
    if headers:
        options["extra_headers"] = headers
    loaded = load_images(sources, image_roots()) if sources is not None else {}
    content, sdk_assets = substitute_images(
        {"state": validated_state, "questions": questions}, loaded)
    validated_state, raw_built = content["state"], content["questions"]
    if sdk_assets:
        options["assets"] = sdk_assets
    try:
        built = build_questions(raw_built)
    except ValidationError as exc:
        raise error(
            "invalid_input",
            "Question fields do not match the TypeSafe question schema.",
            next_steps=["Check criteria keys and value types for each question."],
        ) from exc
    return validated_state, built, request_model, options
