"""Persistent bridge state: workspace + QQ conversation -> DSH session mapping.

Deliberately free of AstrBot imports so it can be exercised by tests/selfcheck.py.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _now() -> float:
    return time.time()


class StateStore:
    """A tiny JSON document with atomic replace-on-write semantics."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._data: dict[str, Any] = {
            "version": 1,
            "workspace": "",
            "sessions": {},
        }
        self.load()

    # ---------------- load / save ----------------

    def load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return
        self._data["version"] = int(data.get("version") or 1)
        workspace = data.get("workspace")
        self._data["workspace"] = str(workspace) if isinstance(workspace, str) else ""
        sessions = data.get("sessions")
        self._data["sessions"] = sessions if isinstance(sessions, dict) else {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------------- workspace ----------------

    @property
    def workspace(self) -> str:
        return self._data.get("workspace") or ""

    def set_workspace(self, workspace: str) -> None:
        """Switching workspace invalidates every mapping (DSH binds a session to its cwd)."""
        self._data["workspace"] = str(workspace)
        self._data["sessions"] = {}
        self.save()

    # ---------------- sessions ----------------

    def session_for(self, umo: str) -> dict[str, Any] | None:
        entry = self._data["sessions"].get(umo)
        return entry if isinstance(entry, dict) else None

    def set_session(self, umo: str, session_id: str, cwd: str) -> None:
        entry = self._data["sessions"].get(umo)
        created = entry.get("createdAt") if isinstance(entry, dict) else None
        self._data["sessions"][umo] = {
            "sessionId": str(session_id),
            "cwd": str(cwd),
            "createdAt": created or _now(),
            "lastUsedAt": _now(),
        }
        self.save()

    def touch_session(self, umo: str) -> None:
        entry = self._data["sessions"].get(umo)
        if isinstance(entry, dict):
            entry["lastUsedAt"] = _now()
            self.save()

    def drop_session(self, umo: str) -> None:
        if umo in self._data["sessions"]:
            self._data["sessions"].pop(umo, None)
            self.save()

    def drop_all_sessions(self) -> None:
        self._data["sessions"] = {}
        self.save()

    def session_count(self) -> int:
        return len(self._data["sessions"])

    def iter_sessions(self):
        """Yield (key, entry) pairs for every mapped conversation."""
        for key, entry in list(self._data["sessions"].items()):
            if isinstance(entry, dict):
                yield key, entry
