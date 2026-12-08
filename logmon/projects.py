"""Project and resumable-session metadata for logmon v2.

Projects are intentionally small folders containing one compact database per
session.  The database is the durable source; these JSON files only make the
project/session browser cheap to populate before opening a database.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

PROJECT_META = "project.json"
SESSION_META = "session.json"
SESSIONS_DIR = "sessions"


def _slug(text: str, fallback: str = "project") -> str:
    value = re.sub(r"[^0-9A-Za-z._ -]+", "", str(text)).strip()
    value = re.sub(r"\s+", "_", value)
    return value[:80] or fallback


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class ProjectInfo:
    path: Path
    name: str
    created_at: str = ""
    updated_at: str = ""


@dataclass
class SessionInfo:
    path: Path
    session_id: str
    name: str
    state: str
    started_at: str = ""
    updated_at: str = ""
    ended_at: str | None = None

    @property
    def resumable(self) -> bool:
        return self.state in ("active", "paused", "recoverable")


def create_project(root, name: str) -> ProjectInfo:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    base = root / _slug(name)
    path, n = base, 2
    while path.exists():
        path = root / f"{base.name}_{n}"
        n += 1
    now = _now()
    path.mkdir(parents=True)
    _write(path / PROJECT_META, {"name": name.strip() or path.name,
                                 "created_at": now, "updated_at": now})
    (path / SESSIONS_DIR).mkdir()
    return project_info(path)


def project_info(path) -> ProjectInfo:
    path = Path(path)
    data = _read(path / PROJECT_META)
    return ProjectInfo(path, str(data.get("name") or path.name),
                       str(data.get("created_at") or ""), str(data.get("updated_at") or ""))


def list_projects(root) -> list[ProjectInfo]:
    root = Path(root)
    if not root.is_dir():
        return []
    out = []
    for d in root.iterdir():
        if d.is_dir() and (d / PROJECT_META).is_file():
            out.append(project_info(d))
    return sorted(out, key=lambda p: (p.updated_at, p.name), reverse=True)


def create_session(project, name: str = "") -> SessionInfo:
    project = Path(project)
    sessions = project / SESSIONS_DIR
    sessions.mkdir(parents=True, exist_ok=True)
    sid = datetime.now().astimezone().strftime("session_%Y%m%d_%H%M%S") + "_" + uuid4().hex[:6]
    path = sessions / sid
    path.mkdir()
    now = _now()
    data = {"session_id": sid, "name": name.strip() or default_session_name(project), "state": "paused",
            "started_at": now, "updated_at": now, "ended_at": None}
    _write(path / SESSION_META, data)
    touch_project(project)
    return session_info(path)


def default_session_name(project) -> str:
    """Generate a stable human-readable name without asking the operator."""
    used = {s.name for s in list_sessions(project)}
    n = 1
    while f"Session {n:03d}" in used:
        n += 1
    return f"Session {n:03d}"


def session_info(path) -> SessionInfo:
    path = Path(path)
    data = _read(path / SESSION_META)
    return SessionInfo(path, str(data.get("session_id") or path.name),
                       str(data.get("name") or path.name), str(data.get("state") or "recoverable"),
                       str(data.get("started_at") or ""), str(data.get("updated_at") or ""),
                       data.get("ended_at"))


def list_sessions(project) -> list[SessionInfo]:
    base = Path(project) / SESSIONS_DIR
    if not base.is_dir():
        return []
    out = [session_info(d) for d in base.iterdir()
           if d.is_dir() and (d / SESSION_META).is_file()]
    return sorted(out, key=lambda s: (s.updated_at, s.started_at), reverse=True)


def update_session(path, state: str, **extra) -> SessionInfo:
    path = Path(path)
    data = _read(path / SESSION_META)
    data.update(extra)
    data["state"] = state
    data["updated_at"] = _now()
    if state == "ended" and not data.get("ended_at"):
        data["ended_at"] = data["updated_at"]
    _write(path / SESSION_META, data)
    touch_project(path.parent.parent)
    return session_info(path)


def touch_project(project) -> None:
    project = Path(project)
    data = _read(project / PROJECT_META)
    data["updated_at"] = _now()
    _write(project / PROJECT_META, data)


def unfinished_sessions(root) -> list[tuple[ProjectInfo, SessionInfo]]:
    out = []
    for project in list_projects(root):
        out.extend((project, session) for session in list_sessions(project.path) if session.resumable)
    return out
