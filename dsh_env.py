"""Locating the local `node` and the DeepSeek Harness CLI entry.

Free of AstrBot imports so it can be unit tested. All lookups are best effort;
the caller turns a ``None`` into an actionable configuration error.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

_DSH_REL = Path("node_modules") / "@deepseek-ai" / "dsh" / "lib" / "bin.js"


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def resolve_node(configured: str = "") -> str | None:
    """Return an executable node path, or None when it cannot be found."""
    if configured.strip():
        path = Path(configured.strip()).expanduser()
        return str(path) if _is_file(path) else None

    for name in ("node", "node.exe"):
        found = shutil.which(name)
        if found:
            return found

    home = Path.home()
    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "nodejs" / "node.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs" / "node.exe",
        Path("/usr/local/bin/node"),
        Path("/opt/homebrew/bin/node"),
        home / ".nvm" / "current" / "bin" / "node",
    ]
    for candidate in candidates:
        if candidate and _is_file(candidate):
            return str(candidate)
    return None


@lru_cache(maxsize=1)
def _npm_global_root() -> Path | None:
    npm = shutil.which("npm")
    if not npm:
        return None
    try:
        result = subprocess.run(
            [npm, "root", "-g"],
            capture_output=True,
            text=True,
            timeout=10,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = (result.stdout or "").strip()
    return Path(text) if text else None


def resolve_dsh_bin(configured: str = "", node_path: str | None = None) -> str | None:
    """Return the path of `@deepseek-ai/dsh/lib/bin.js`, or None."""
    if configured.strip():
        path = Path(configured.strip()).expanduser()
        return str(path) if _is_file(path) else None

    candidates: list[Path] = []

    shim = shutil.which("dsh")
    if shim:
        shim_dir = Path(shim).resolve().parent
        candidates += [
            shim_dir / _DSH_REL,
            shim_dir.parent / "lib" / _DSH_REL,
        ]

    if node_path:
        node_dir = Path(node_path).resolve().parent
        candidates += [
            node_dir / _DSH_REL,
            node_dir.parent / "lib" / _DSH_REL,
        ]

    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "npm" / _DSH_REL)

    home = Path.home()
    candidates += [
        home / ".npm-global" / "lib" / _DSH_REL,
        Path("/usr/local/lib") / _DSH_REL,
        Path("/opt/homebrew/lib") / _DSH_REL,
    ]

    npm_root = _npm_global_root()
    if npm_root:
        candidates.append(npm_root / _DSH_REL)

    for candidate in candidates:
        if candidate and _is_file(candidate):
            return str(candidate)
    return None
