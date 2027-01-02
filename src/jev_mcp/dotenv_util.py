"""Load local .env files without logging values."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .errors import error

# What a file may set in HTTP mode. Everything else, such as the image folders, decides what the
# server is allowed to do and comes from the process environment only.
SERVICE_SETTINGS = ("JEV_TOKEN", "TYPESAFE_API_KEY", "JEV_MODEL", "JEV_TIMEOUT_SECONDS")
ENV_FILE_POINTERS = ("JEV_ENV_FILE", "DOTENV_PATH")


def read_dotenv(path: Path) -> dict[str, str]:
    """The KEY=VALUE pairs of a file. When a key is there twice, the first one counts."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        if sys.platform == "win32":
            # As in the environment there, where the case of a name does not count.
            key = key.upper()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            values.setdefault(key, value)
    return values


def load_dotenv(path: Path) -> int:
    """Load KEY=VALUE pairs without overriding existing process env.

    Returns the number of newly set keys. Values are never logged or returned.
    """
    if not path.is_file():
        return 0
    loaded = 0
    for key, value in read_dotenv(path).items():
        if key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


def service_settings() -> dict[str, str]:
    """The settings of the TypeSafe service for one call in HTTP mode.

    The process environment wins over the files that ``JEV_ENV_FILE`` and ``DOTENV_PATH`` name.
    The files are read for each call, so a changed or deleted key counts at once. Nothing is kept
    in the environment, and no other file is read.
    """
    values = {name: os.environ[name] for name in SERVICE_SETTINGS if name in os.environ}
    for pointer in ENV_FILE_POINTERS:
        raw = os.environ.get(pointer)
        if not raw:
            continue
        try:
            found = read_dotenv(Path(raw))
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError) as exc:
            raise error(
                "unreadable_env_file", f"The file that {pointer} names could not be read."
            ) from exc
        for name in SERVICE_SETTINGS:
            if name in found:
                values.setdefault(name, found[name])
    return values


def load_credential_env(*, project_root: Path) -> None:
    """Load credentials for MCP/CLI from project ``.env`` then optional env-file pointers.

    Existing process env always wins (``load_dotenv`` does not override). Project
    ``.env`` is preferred over ``JEV_ENV_FILE`` / ``DOTENV_PATH`` so a local key
    is what the TypeSafe client uses for the connection.
    """
    load_dotenv(project_root / ".env")
    for key in ENV_FILE_POINTERS:
        raw = os.environ.get(key)
        if raw:
            load_dotenv(Path(raw))
