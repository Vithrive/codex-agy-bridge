#!/usr/bin/env python3
"""Cross-platform stdio MCP & lifecycle bridge between Antigravity (Gemini) and Codex (ChatGPT) — v4.1.6.

Features:
- Zero third-party dependencies (Python 3.10+ stdlib only; Windows, macOS, and Linux).
- Externalized runtime data directory (`~/.gemini/antigravity/codex-agy-bridge/` or `CODEX_AGY_DATA_DIR`)
  keeping `${PLUGIN_ROOT}` 100% read-only and free of user state.
- First-launch idempotent `~/.codex` (`config.toml` & `hooks.json`) surgical auto-bootstrap and clean uninstall.
- Shared-workspace 1:1 session lifecycle sync, pure Undo rollback sync, `/chatgpt` pass-through routing,
  and zero-persistence ephemeral subagent collaboration (`codex_fork_run`).
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

try:
    from compression import zstd
except ImportError:  # pragma: no cover - Python < 3.14 fallback
    zstd = None

try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]

import argparse
import atexit
import datetime as dt
import glob
import hashlib
import json
import ntpath
import os
import posixpath
if os.name == "nt":
    import msvcrt
    fcntl = None  # type: ignore[assignment]
else:
    msvcrt = None  # type: ignore[assignment]
    try:
        import fcntl
    except ImportError:  # pragma: no cover
        fcntl = None  # type: ignore[assignment]
import re
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

# Ensure clean UTF-8 newline-delimited JSON-RPC over stdio on all platforms
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", newline="\n", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SERVER_NAME = "codex-agy-bridge"
SERVER_VERSION = "4.1.6"
BRIDGE_DB_SCHEMA_VERSION = 416
BRIDGE_SCHEMA_VERSION = BRIDGE_DB_SCHEMA_VERSION
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
ROUTER_APP_URI = "ui://codex-agy-bridge/router.html"


def _get_mcp_server_id() -> str:
    explicit = os.environ.get("CODEX_AGY_MCP_SERVER_NAME", "").strip()
    if explicit:
        return explicit
    if os.environ.get("PLUGIN_ROOT", "").strip():
        return "codex-agy-bridge_bridge"
    return "codex-agy-bridge"


MCP_SERVER_ID = _get_mcp_server_id()

HOME_DIR = Path.home()
CODEX_DIR = Path(os.environ.get("CODEX_HOME", str(HOME_DIR / ".codex"))).expanduser()
_DEFAULT_CODEX_DIR = CODEX_DIR
CODEX_STATE_DB = CODEX_DIR / "state_5.sqlite"
CODEX_HISTORY_DB = CODEX_DIR / "thread_history_1.sqlite"
CODEX_MEMORIES_DB = CODEX_DIR / "memories_1.sqlite"
CODEX_SESSION_INDEX_FILE = CODEX_DIR / "session_index.jsonl"
CODEX_GLOBAL_STATE_FILE = CODEX_DIR / ".codex-global-state.json"
CODEX_CONFIG_TOML_FILE = CODEX_DIR / "config.toml"
_DEFAULT_CODEX_GLOBAL_STATE_FILE = CODEX_GLOBAL_STATE_FILE
_DEFAULT_CODEX_CONFIG_TOML_FILE = CODEX_CONFIG_TOML_FILE
CODEX_DESKTOP_CATALOG_DBS = (
    CODEX_DIR / "sqlite" / "codex.db",
    CODEX_DIR / "sqlite" / "codex-dev.db",
)


def _resolve_agy_dir() -> Path:
    env_agy = os.environ.get("ANTIGRAVITY_HOME", "").strip()
    if env_agy:
        return Path(env_agy).expanduser()
    default_dir = HOME_DIR / ".gemini" / "antigravity"
    if default_dir.exists():
        return default_dir
    for alt_name in ("antigravity-ide", "antigravity-cli"):
        alt_dir = HOME_DIR / ".gemini" / alt_name
        if alt_dir.exists():
            return alt_dir
    return default_dir


AGY_DIR = _resolve_agy_dir()
_DEFAULT_AGY_DIR = AGY_DIR
AGY_SUMMARIES_DB = AGY_DIR / "conversation_summaries.db"
AGY_BRAIN_DIR = AGY_DIR / "brain"
AGY_CONVERSATIONS_DIR = AGY_DIR / "conversations"
AGY_ANNOTATIONS_DIR = AGY_DIR / "annotations"
AGY_PROJECTS_DIR = HOME_DIR / ".gemini" / "config" / "projects"

BRIDGE_DIR = Path(__file__).resolve().parent


def _is_plugin_layout() -> bool:
    if os.environ.get("PLUGIN_ROOT", "").strip():
        return True
    return BRIDGE_DIR.name == "bin" and (BRIDGE_DIR.parent / "plugin.json").exists()


def _resolve_data_dir() -> Path:
    raw_dd = os.environ.get("CODEX_AGY_DATA_DIR", "").strip()
    if raw_dd:
        return Path(raw_dd).expanduser()
    raw_db = os.environ.get("CODEX_AGY_BRIDGE_DB", "").strip()
    if raw_db:
        return Path(raw_db).expanduser().parent
    if not _is_plugin_layout() and (BRIDGE_DIR / "bridge_state.sqlite").exists():
        return BRIDGE_DIR
    return _resolve_agy_dir() / "codex-agy-bridge"


def _resolve_router_app_html_path() -> Path:
    env_html = os.environ.get("CODEX_AGY_ROUTER_HTML", "").strip()
    if env_html:
        return Path(env_html).expanduser()
    parent_cand = BRIDGE_DIR.parent / "ui" / "router_app.html"
    if parent_cand.exists():
        return parent_cand
    flat_cand = BRIDGE_DIR / "ui" / "router_app.html"
    if flat_cand.exists():
        return flat_cand
    return parent_cand


DATA_DIR = _resolve_data_dir()
TRANSCRIPTS_DIR = DATA_DIR / "transcripts"
BRIDGE_DB = (
    Path(os.environ.get("CODEX_AGY_BRIDGE_DB", "").strip()).expanduser()
    if os.environ.get("CODEX_AGY_BRIDGE_DB", "").strip()
    else (DATA_DIR / "bridge_state.sqlite")
)
ROUTER_APP_HTML_PATH = _resolve_router_app_html_path()

_INIT_ENV_DATA_DIR = os.environ.get("CODEX_AGY_DATA_DIR", "").strip()
_INIT_ENV_BRIDGE_DB = os.environ.get("CODEX_AGY_BRIDGE_DB", "").strip()
_INIT_ENV_CODEX_HOME = os.environ.get("CODEX_HOME", "").strip()


def _sync_runtime_paths_from_env() -> None:
    global DATA_DIR, TRANSCRIPTS_DIR, BRIDGE_DB, LIFECYCLE_LOCK_FILE, MCP_SERVER_ID
    global CODEX_DIR, CODEX_STATE_DB, CODEX_HISTORY_DB, CODEX_MEMORIES_DB
    global CODEX_SESSION_INDEX_FILE, CODEX_GLOBAL_STATE_FILE, CODEX_CONFIG_TOML_FILE, CODEX_DESKTOP_CATALOG_DBS
    global _INIT_ENV_DATA_DIR, _INIT_ENV_BRIDGE_DB, _INIT_ENV_CODEX_HOME
    MCP_SERVER_ID = _get_mcp_server_id()
    cur_dd = os.environ.get("CODEX_AGY_DATA_DIR", "").strip()
    cur_db = os.environ.get("CODEX_AGY_BRIDGE_DB", "").strip()
    if cur_dd != _INIT_ENV_DATA_DIR or cur_db != _INIT_ENV_BRIDGE_DB:
        _INIT_ENV_DATA_DIR = cur_dd
        _INIT_ENV_BRIDGE_DB = cur_db
        DATA_DIR = _resolve_data_dir()
        TRANSCRIPTS_DIR = DATA_DIR / "transcripts"
        BRIDGE_DB = Path(cur_db).expanduser() if cur_db else (DATA_DIR / "bridge_state.sqlite")
        LIFECYCLE_LOCK_FILE = DATA_DIR / ".lifecycle_sync.lock"
    cur_ch = os.environ.get("CODEX_HOME", "").strip()
    if cur_ch != _INIT_ENV_CODEX_HOME:
        _INIT_ENV_CODEX_HOME = cur_ch
        CODEX_DIR = Path(cur_ch).expanduser() if cur_ch else (HOME_DIR / ".codex")
        CODEX_STATE_DB = CODEX_DIR / "state_5.sqlite"
        CODEX_HISTORY_DB = CODEX_DIR / "thread_history_1.sqlite"
        CODEX_MEMORIES_DB = CODEX_DIR / "memories_1.sqlite"
        CODEX_SESSION_INDEX_FILE = CODEX_DIR / "session_index.jsonl"
        CODEX_GLOBAL_STATE_FILE = CODEX_DIR / ".codex-global-state.json"
        CODEX_CONFIG_TOML_FILE = CODEX_DIR / "config.toml"
        CODEX_DESKTOP_CATALOG_DBS = (
            CODEX_DIR / "sqlite" / "codex.db",
            CODEX_DIR / "sqlite" / "codex-dev.db",
        )


CLIENT_MODE = os.environ.get("CODEX_AGY_CLIENT", "antigravity").strip().lower()
IN_SUBPROCESS = os.environ.get("CODEX_AGY_IN_SUBPROCESS", "").strip() == "1"
DEFAULT_SANDBOX = os.environ.get("CODEX_AGY_DEFAULT_SANDBOX", "workspace-write").strip()
ALLOWED_SANDBOXES = {"read-only", "workspace-write", "danger-full-access"}

_WIN_DRIVE_URI_RE = re.compile(r"^/([A-Za-z]:(?:/|$))")
_PATCH_FILE_LINE_RE = re.compile(r"^(?:[AMD]|\*\*\* (?:Update|Add|Delete) File:)\s+(.+)$")


def _try_lock_fd_nonblocking(fd: int) -> bool:
    """Portable non-blocking exclusive file lock across Windows (`msvcrt`) and POSIX (`fcntl.flock`)."""
    if os.name == "nt" and msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    return True


def _unlock_fd(fd: int) -> None:
    """Release a lock acquired via `_try_lock_fd_nonblocking`."""
    if os.name == "nt" and msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    elif fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def log_err(msg: str) -> None:
    sys.stderr.write(f"[{SERVER_NAME}] {msg}\n")
    sys.stderr.flush()


def now_ts() -> int:
    return int(time.time())


def fmt_ts(ts: int | float | str | None) -> str:
    if ts is None or ts == "":
        return ""
    if isinstance(ts, str):
        return ts
    val = float(ts)
    if val > 1e12:
        val /= 1000.0
    try:
        return dt.datetime.fromtimestamp(val, tz=dt.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


_WIN_CANON_PATH_CACHE: dict[str, str] = {}


def strip_win_extended_prefix(raw: str | None, os_name: str | None = None) -> str:
    if not raw:
        return ""
    is_win = (os_name or os.name) == "nt"
    s = str(raw).strip()
    if s.startswith("\\\\?\\UNC\\") or s.startswith("//?/UNC/"):
        s = "\\\\" + s[8:]
    elif s.startswith("\\\\?\\") or s.startswith("//?/"):
        s = s[4:]
    elif s.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(s)
        path_part = urllib.parse.unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() not in ("", "localhost"):
            s = f"\\\\{parsed.netloc}{path_part.replace('/', '\\')}" if is_win else f"//{parsed.netloc}{path_part}"
        else:
            if _WIN_DRIVE_URI_RE.match(path_part):
                path_part = path_part[1:]
                s = path_part.replace("/", "\\") if is_win else path_part
            else:
                s = path_part
    if is_win and len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        key = s.replace("/", "\\").lower()
        cached = _WIN_CANON_PATH_CACHE.get(key)
        if cached is not None:
            return cached
        if os.path.exists(s):
            try:
                resolved = str(Path(s).resolve())
                if resolved.startswith("\\\\?\\UNC\\"):
                    resolved = "\\\\" + resolved[8:]
                elif resolved.startswith("\\\\?\\"):
                    resolved = resolved[4:]
                if len(resolved) >= 2 and resolved[1] == ":" and resolved[0].isalpha():
                    resolved = resolved[0].upper() + resolved[1:]
                if len(_WIN_CANON_PATH_CACHE) > 4096:
                    _WIN_CANON_PATH_CACHE.clear()
                _WIN_CANON_PATH_CACHE[key] = resolved
                return resolved
            except OSError:
                pass
        s = s[0].upper() + s[1:].replace("/", "\\")
    return s


def normalize_path(raw: str | None, os_name: str | None = None) -> str:
    if not raw:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    is_win = (os_name or os.name) == "nt"
    s = strip_win_extended_prefix(s, os_name=os_name)
    if not s:
        return ""
    if is_win:
        # Preserve pure POSIX paths without drive letters if explicitly passed without Windows drive/UNC
        if s.startswith("/") and not s.startswith("//") and not _WIN_DRIVE_URI_RE.match(s):
            p_norm = posixpath.normpath(s)
            return "/" if p_norm == "/" else p_norm.rstrip("/")
        s = ntpath.normpath(s)
        s = ntpath.normcase(s)
        return s.rstrip("\\/") if len(s) > 3 else s
    s = posixpath.normpath(s)
    s = posixpath.normcase(s)
    return "/" if s == "/" else s.rstrip("/")


def match_workspace(item_path: str | None, target_cwd: str | None, mode: str = "subtree") -> bool:
    """Directional workspace matching.

    - exact: item == target
    - subtree (default): item == target or item is inside target
    - ancestors: item == target or item is inside target or target is inside item
    """
    ni = normalize_path(item_path)
    nt = normalize_path(target_cwd)
    if not ni or not nt:
        return False
    if ni == nt:
        return True
    if mode == "exact":
        return False
    sep = "/" if nt.startswith("/") else ("\\" if os.name == "nt" else "/")
    pref_t = nt if nt.endswith(sep) else nt + sep
    if mode == "subtree":
        return ni.startswith(pref_t)
    if mode == "ancestors":
        sep_i = "/" if ni.startswith("/") else sep
        pref_i = ni if ni.endswith(sep_i) else ni + sep_i
        return ni.startswith(pref_t) or nt.startswith(pref_i)
    raise ValueError(f"Unsupported match_mode: {mode}")


def compact_title(raw_title: str | None, fallback_preview: str | None = "", max_len: int = 120) -> str:
    for src in (raw_title, fallback_preview):
        if not src:
            continue
        for line in str(src).splitlines():
            clean = " ".join(line.strip().split())
            if clean:
                if len(clean) > max_len:
                    return clean[: max_len - 3] + "..."
                return clean
    return "(untitled)"


def truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def parse_subagent_info(row: dict[str, Any]) -> dict[str, Any] | None:
    src = (row.get("source") or "").strip()
    attached_parent = (row.get("attached_thread_parent_id") or "").strip()
    if src.startswith("{"):
        try:
            obj = json.loads(src)
            if isinstance(obj, dict) and "subagent" in obj:
                sub = obj.get("subagent") or {}
                ts = sub.get("thread_spawn") if isinstance(sub, dict) else {}
                if not isinstance(ts, dict):
                    ts = {}
                return {
                    "parent_thread_id": ts.get("parent_thread_id") or attached_parent or "",
                    "agent_path": ts.get("agent_path") or row.get("agent_path") or "",
                    "agent_nickname": ts.get("agent_nickname") or row.get("agent_nickname") or "",
                    "depth": ts.get("depth"),
                }
        except Exception:
            pass
    if attached_parent:
        return {
            "parent_thread_id": attached_parent,
            "agent_path": row.get("agent_path") or "",
            "agent_nickname": row.get("agent_nickname") or "",
            "depth": None,
        }
    # v3.9.6: forked/ephemeral collaboration children tagged via `threadSource` are subagents, never top-level sessions
    if (row.get("thread_source") or "").strip().lower() in _SUBAGENT_THREAD_SOURCES:
        return {
            "parent_thread_id": "",
            "agent_path": row.get("agent_path") or "",
            "agent_nickname": row.get("agent_nickname") or "",
            "depth": None,
        }
    return None


_SUBAGENT_THREAD_SOURCES = ("subagent", "agy_fork_collab")


def classify_source_kind(row: dict[str, Any], sub_info: dict[str, Any] | None) -> str:
    if sub_info is not None:
        return "subagent"
    tsrc = (row.get("thread_source") or "").strip().lower()
    if tsrc in _SUBAGENT_THREAD_SOURCES:
        return "subagent"
    if tsrc == "automation":
        return "automation"
    src = (row.get("source") or "").strip().lower()
    if src == "exec":
        return "exec"
    if src == "mcp":
        return "mcp"
    orig = (row.get("originator") or "").strip().lower()
    if orig.endswith("-probe"):
        return "probe"
    if orig == "codex" and not tsrc:
        return "cli_oneshot"
    return "interactive"


def open_ro_sqlite(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.exists():
        return None
    uri = db_path.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5.0)
    con.row_factory = sqlite3.Row
    return con


_BRIDGE_DB_INIT_LOCK = threading.Lock()
_LAST_WAL_CHECKPOINT_TS = 0.0
_WAL_CHECKPOINT_LOCK = threading.Lock()


def _commit_if_in_transaction(con: sqlite3.Connection | None) -> None:
    if con is not None and con.in_transaction:
        try:
            con.commit()
        except Exception:
            pass


def _maybe_checkpoint_bridge_wal(
    con: sqlite3.Connection | None = None,
    wal_threshold_bytes: int = 1_048_576,
    min_interval_s: float = 60.0,
    force_if_large: bool = False,
) -> dict[str, Any]:
    """Non-blocking WAL reclamation: truncates bridge_state.sqlite-wal when large without ever stalling requests."""
    global _LAST_WAL_CHECKPOINT_TS
    _sync_runtime_paths_from_env()
    db_path = BRIDGE_DB
    if con is not None:
        try:
            db_row = con.execute("PRAGMA database_list").fetchone()
            if db_row and db_row[2]:
                db_path = Path(str(db_row[2]))
        except Exception:
            db_path = BRIDGE_DB
    wal_path = Path(str(db_path) + "-wal")
    try:
        wal_before = wal_path.stat().st_size
    except OSError:
        return {
            "checked": False,
            "skipped": True,
            "reason": "no_wal",
            "wal_bytes_before": 0,
            "wal_bytes_after": 0,
        }
    threshold = max(0, int(wal_threshold_bytes))
    if wal_before < threshold:
        return {
            "checked": False,
            "skipped": True,
            "reason": "below_threshold",
            "wal_bytes_before": wal_before,
            "wal_bytes_after": wal_before,
        }
    now_m = time.monotonic()
    if not force_if_large and _LAST_WAL_CHECKPOINT_TS > 0.0 and (now_m - _LAST_WAL_CHECKPOINT_TS) < min_interval_s:
        return {
            "checked": False,
            "skipped": True,
            "reason": "throttled",
            "wal_bytes_before": wal_before,
            "wal_bytes_after": wal_before,
        }

    acquired = (
        _WAL_CHECKPOINT_LOCK.acquire(timeout=0.25)
        if force_if_large
        else _WAL_CHECKPOINT_LOCK.acquire(blocking=False)
    )
    if not acquired:
        return {
            "checked": False,
            "skipped": True,
            "reason": "in_progress",
            "wal_bytes_before": wal_before,
            "wal_bytes_after": wal_before,
        }
    try:
        try:
            wal_before = wal_path.stat().st_size
        except OSError:
            return {
                "checked": False,
                "skipped": True,
                "reason": "no_wal",
                "wal_bytes_before": 0,
                "wal_bytes_after": 0,
            }
        if wal_before < threshold:
            return {
                "checked": False,
                "skipped": True,
                "reason": "below_threshold",
                "wal_bytes_before": wal_before,
                "wal_bytes_after": wal_before,
            }
        now_m = time.monotonic()
        if not force_if_large and _LAST_WAL_CHECKPOINT_TS > 0.0 and (now_m - _LAST_WAL_CHECKPOINT_TS) < min_interval_s:
            return {
                "checked": False,
                "skipped": True,
                "reason": "throttled",
                "wal_bytes_before": wal_before,
                "wal_bytes_after": wal_before,
            }

        own_con: sqlite3.Connection | None = None
        use_con = con
        mode_used = "TRUNCATE"
        busy, log_frames, ckpt_frames = 0, 0, 0
        try:
            if use_con is None:
                own_con = sqlite3.connect(str(db_path), timeout=0.05)
                own_con.execute("PRAGMA busy_timeout=50")
                use_con = own_con
            else:
                _commit_if_in_transaction(use_con)
                use_con.execute("PRAGMA busy_timeout=50")

            try:
                row = use_con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if row is not None:
                    busy, log_frames, ckpt_frames = int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)
                if busy != 0:
                    mode_used = "PASSIVE"
                    prow = use_con.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                    if prow is not None:
                        busy, log_frames, ckpt_frames = int(prow[0] or 0), int(prow[1] or 0), int(prow[2] or 0)
            except sqlite3.OperationalError:
                mode_used = "PASSIVE"
                try:
                    prow = use_con.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                    if prow is not None:
                        busy, log_frames, ckpt_frames = int(prow[0] or 0), int(prow[1] or 0), int(prow[2] or 0)
                except sqlite3.OperationalError:
                    busy = 1
            _LAST_WAL_CHECKPOINT_TS = time.monotonic()
        finally:
            if own_con is not None:
                try:
                    own_con.close()
                except Exception:
                    pass
            elif con is not None:
                try:
                    con.execute("PRAGMA busy_timeout=15000")
                except Exception:
                    pass

        try:
            wal_after = wal_path.stat().st_size if wal_path.exists() else 0
        except OSError:
            wal_after = 0
        return {
            "checked": True,
            "skipped": False,
            "mode": mode_used,
            "busy": busy,
            "log_frames": log_frames,
            "checkpointed_frames": ckpt_frames,
            "wal_bytes_before": wal_before,
            "wal_bytes_after": wal_after,
        }
    finally:
        _WAL_CHECKPOINT_LOCK.release()


def init_bridge_db() -> sqlite3.Connection:
    _sync_runtime_paths_from_env()
    BRIDGE_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(BRIDGE_DB), timeout=15.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=15000")
    ver_row = con.execute("PRAGMA user_version").fetchone()
    cur_ver = int(ver_row[0] or 0) if ver_row else 0
    if cur_ver == BRIDGE_DB_SCHEMA_VERSION:
        return con
    _BRIDGE_DB_INIT_LOCK.acquire()
    try:
        ver_row = con.execute("PRAGMA user_version").fetchone()
        cur_ver = int(ver_row[0] or 0) if ver_row else 0
        if cur_ver == BRIDGE_DB_SCHEMA_VERSION:
            return con
        return _migrate_bridge_db_locked(con, cur_ver)
    finally:
        _BRIDGE_DB_INIT_LOCK.release()


def _migrate_bridge_db_locked(con: sqlite3.Connection, cur_ver: int) -> sqlite3.Connection:
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS session_bindings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_norm TEXT NOT NULL,
            workspace_raw TEXT NOT NULL,
            agy_conversation_id TEXT NOT NULL DEFAULT '',
            codex_thread_id TEXT NOT NULL,
            title TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(workspace_norm, agy_conversation_id)
        );
        CREATE INDEX IF NOT EXISTS idx_bindings_codex ON session_bindings(codex_thread_id);

        CREATE TABLE IF NOT EXISTS shared_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_norm TEXT NOT NULL DEFAULT '',
            workspace_raw TEXT NOT NULL DEFAULT '',
            source_client TEXT NOT NULL DEFAULT 'unknown',
            category TEXT NOT NULL DEFAULT 'general',
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            tags_json TEXT NOT NULL DEFAULT '[]',
            related_codex_thread_id TEXT DEFAULT '',
            related_agy_conversation_id TEXT DEFAULT '',
            dedup_key TEXT NOT NULL DEFAULT '',
            source_updated_at INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_memories_ws ON shared_memories(workspace_norm, updated_at DESC);

        CREATE TABLE IF NOT EXISTS shared_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_norm TEXT NOT NULL DEFAULT '',
            workspace_raw TEXT NOT NULL DEFAULT '',
            source_client TEXT NOT NULL DEFAULT 'unknown',
            event_type TEXT NOT NULL,
            codex_thread_id TEXT DEFAULT '',
            agy_conversation_id TEXT DEFAULT '',
            summary TEXT NOT NULL,
            details TEXT DEFAULT '',
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_events_ws ON shared_events(workspace_norm, created_at DESC);

        CREATE TABLE IF NOT EXISTS agy_mirrors (
            codex_thread_id TEXT PRIMARY KEY,
            workspace_norm TEXT NOT NULL,
            agy_project_id TEXT NOT NULL,
            agy_conversation_id TEXT NOT NULL,
            title TEXT NOT NULL,
            synced_source_updated_at INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agy_mirrors_ws ON agy_mirrors(workspace_norm, agy_conversation_id);

        CREATE TABLE IF NOT EXISTS conversation_turn_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_norm TEXT NOT NULL DEFAULT '',
            source_client TEXT NOT NULL,
            session_id TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            turn_key TEXT NOT NULL,
            user_text TEXT NOT NULL DEFAULT '',
            assistant_text TEXT NOT NULL DEFAULT '',
            meta_text TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL DEFAULT '',
            is_handoff_seed INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            UNIQUE(source_client, session_id, turn_key)
        );
        CREATE INDEX IF NOT EXISTS idx_ledger_lookup
            ON conversation_turn_ledger(source_client, session_id, turn_index);

        CREATE TABLE IF NOT EXISTS sync_watermarks (
            target_client TEXT NOT NULL,
            target_session_id TEXT NOT NULL,
            source_client TEXT NOT NULL,
            source_session_id TEXT NOT NULL,
            last_turn_index INTEGER NOT NULL DEFAULT 0,
            last_turn_hash TEXT NOT NULL DEFAULT '',
            last_memory_ts INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (target_client, target_session_id, source_client, source_session_id)
        );

        CREATE TABLE IF NOT EXISTS source_versions (
            source_client TEXT NOT NULL,
            session_id TEXT NOT NULL,
            source_marker TEXT NOT NULL DEFAULT '',
            total_turns INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (source_client, session_id)
        );

        CREATE TABLE IF NOT EXISTS rollout_segment_cache (
            thread_id TEXT NOT NULL,
            segment_name TEXT NOT NULL,
            segment_path TEXT NOT NULL DEFAULT '',
            mtime_ns INTEGER NOT NULL DEFAULT 0,
            file_size INTEGER NOT NULL DEFAULT 0,
            events_json TEXT NOT NULL DEFAULT '[]',
            commands_json TEXT NOT NULL DEFAULT '[]',
            has_split_commands INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (thread_id, segment_name)
        );
        """
    )
    # Schema migrations
    cols = {r[1] for r in con.execute("PRAGMA table_info(shared_memories)").fetchall()}
    if "dedup_key" not in cols:
        con.execute("ALTER TABLE shared_memories ADD COLUMN dedup_key TEXT NOT NULL DEFAULT ''")
    if "source_updated_at" not in cols:
        con.execute("ALTER TABLE shared_memories ADD COLUMN source_updated_at INTEGER NOT NULL DEFAULT 0")
    ledger_cols = {r[1] for r in con.execute("PRAGMA table_info(conversation_turn_ledger)").fetchall()}
    if "content_hash" not in ledger_cols:
        con.execute("ALTER TABLE conversation_turn_ledger ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''")
    wm_cols = {r[1] for r in con.execute("PRAGMA table_info(sync_watermarks)").fetchall()}
    if "last_turn_hash" not in wm_cols:
        con.execute("ALTER TABLE sync_watermarks ADD COLUMN last_turn_hash TEXT NOT NULL DEFAULT ''")
    seg_cols = {r[1] for r in con.execute("PRAGMA table_info(rollout_segment_cache)").fetchall()}
    if "commands_json" not in seg_cols:
        con.execute("ALTER TABLE rollout_segment_cache ADD COLUMN commands_json TEXT NOT NULL DEFAULT '[]'")
    if "has_split_commands" not in seg_cols:
        con.execute("ALTER TABLE rollout_segment_cache ADD COLUMN has_split_commands INTEGER NOT NULL DEFAULT 0")
    mir_cols = {r[1] for r in con.execute("PRAGMA table_info(agy_mirrors)").fetchall()}
    if "seed_mode" not in mir_cols:
        con.execute("ALTER TABLE agy_mirrors ADD COLUMN seed_mode TEXT NOT NULL DEFAULT 'handoff'")
    if "last_synced_codex_title" not in mir_cols:
        con.execute("ALTER TABLE agy_mirrors ADD COLUMN last_synced_codex_title TEXT NOT NULL DEFAULT ''")
    if "last_synced_agy_title" not in mir_cols:
        con.execute("ALTER TABLE agy_mirrors ADD COLUMN last_synced_agy_title TEXT NOT NULL DEFAULT ''")
    if "lifecycle_state" not in mir_cols:
        con.execute("ALTER TABLE agy_mirrors ADD COLUMN lifecycle_state TEXT NOT NULL DEFAULT 'active'")
    con.execute("UPDATE agy_mirrors SET last_synced_codex_title = title WHERE last_synced_codex_title = '' AND title != ''")
    con.execute("UPDATE agy_mirrors SET last_synced_agy_title = title WHERE last_synced_agy_title = '' AND title != ''")
    con.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_dedup "
        "ON shared_memories(dedup_key) WHERE dedup_key != ''"
    )
    if cur_ver < 380:
        con.execute("DELETE FROM source_versions WHERE source_client = 'antigravity'")
    if cur_ver < 394:
        con.execute("DELETE FROM rollout_segment_cache")
    if cur_ver < 395:
        con.execute("DELETE FROM source_versions WHERE source_client = 'superseded_agy_conv'")
        con.execute(
            """
            UPDATE sync_watermarks
            SET last_turn_index = 0,
                last_turn_hash = ''
            WHERE source_session_id != '__workspace__'
              AND last_turn_index > COALESCE((
                    SELECT MAX(turn_index) FROM conversation_turn_ledger
                    WHERE source_client = sync_watermarks.source_client
                      AND session_id = sync_watermarks.source_session_id
                ), 0)
            """
        )
    if cur_ver < 410:
        con.execute("DELETE FROM source_versions WHERE source_client = 'codex' AND total_turns = 0")
        try:
            act_rows = con.execute(
                "SELECT session_id, source_marker FROM source_versions WHERE source_client = 'active_agy_conv'"
            ).fetchall()
            for ar in act_rows:
                sm_cid = str(ar[1] or "").strip()
                if sm_cid and (_is_agy_side_question_conversation(sm_cid) or _is_agy_subagent_conversation(sm_cid)):
                    con.execute(
                        "DELETE FROM source_versions WHERE source_client = 'active_agy_conv' AND session_id = ?",
                        (str(ar[0]),),
                    )
        except Exception:
            pass
    if cur_ver < 415:
        con.execute("DELETE FROM rollout_segment_cache")
        con.execute(
            "DELETE FROM source_versions WHERE source_client IN ('active_codex_exec_pid', 'agy_cancel_signal', 'active_codex_fork')"
        )
    if cur_ver < 416:
        try:
            stale_rw_cids: set[str] = set()
            tl_rows_416 = con.execute(
                "SELECT session_id, source_marker, total_turns FROM source_versions WHERE source_client = 'agy_timeline_state'"
            ).fetchall()
            for tr_416 in tl_rows_416:
                sid_416 = str(tr_416[0] or "").strip()
                if not sid_416:
                    continue
                sm_416 = str(tr_416[1] or "")
                tt_416 = int(tr_416[2] or 0)
                has_stale_sig = tt_416 > 0
                if not has_stale_sig and sm_416:
                    try:
                        tl_o416 = json.loads(sm_416)
                        if isinstance(tl_o416, dict) and (
                            str(tl_o416.get("rewind_sig") or "").strip()
                            or bool(tl_o416.get("had_rewind"))
                            or bool(tl_o416.get("rewound_exec_ids"))
                            or bool(tl_o416.get("rewound_users"))
                        ):
                            has_stale_sig = True
                    except Exception:
                        has_stale_sig = True
                if has_stale_sig:
                    stale_rw_cids.add(sid_416)
            for rr_416 in con.execute(
                "SELECT session_id FROM source_versions WHERE source_client = 'agy_reconciled_rewind' AND TRIM(source_marker) != ''"
            ).fetchall():
                sid_rr = str(rr_416[0] or "").strip()
                if sid_rr:
                    stale_rw_cids.add(sid_rr)
            for ant_416 in con.execute(
                "SELECT session_id, source_marker FROM source_versions WHERE source_client = 'antigravity'"
            ).fetchall():
                sid_ant = str(ant_416[0] or "").strip()
                sm_ant = str(ant_416[1] or "")
                if sid_ant and not (sm_ant.startswith("ck=0:") and "|fk=0:" in sm_ant):
                    stale_rw_cids.add(sid_ant)
            if stale_rw_cids:
                con.executemany(
                    "DELETE FROM source_versions WHERE session_id = ? AND source_client IN ('agy_reconciled_rewind', 'agy_timeline_state', 'antigravity')",
                    [(sid_c,) for sid_c in sorted(stale_rw_cids)],
                )
        except Exception:
            pass
    if cur_ver < BRIDGE_DB_SCHEMA_VERSION:
        con.execute(f"PRAGMA user_version = {BRIDGE_DB_SCHEMA_VERSION}")
    con.commit()
    return con


def _find_node_executable() -> str:
    explicit = os.environ.get("CODEX_AGY_NODE", "").strip()
    if explicit and Path(explicit).expanduser().exists():
        return str(Path(explicit).expanduser())
    found = shutil.which("node")
    if found:
        return found
    if os.name == "nt":
        for env_k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA", "NVM_SYMLINK"):
            base = os.environ.get(env_k, "").strip()
            if not base:
                continue
            for cand in (Path(base) / "nodejs" / "node.exe", Path(base) / "node.exe"):
                if cand.exists():
                    return str(cand)
    else:
        nvm_nodes = sorted((HOME_DIR / ".nvm" / "versions" / "node").glob("*/bin/node"), reverse=True)
        for cand in (
            Path("/opt/homebrew/bin/node"),
            Path("/usr/local/bin/node"),
            Path("/opt/local/bin/node"),
            HOME_DIR / ".volta" / "bin" / "node",
            HOME_DIR / ".local" / "bin" / "node",
            *nvm_nodes,
            Path("/usr/bin/node"),
        ):
            if cand.exists() and os.access(cand, os.X_OK):
                return str(cand)
    return ""


_CONFIG_CATALOG_PATH_CACHE: tuple[tuple[str, int, int], str] | None = None
_SANITIZED_CATALOG_CACHE: tuple[tuple[str, int, int, str], list[str]] | None = None
_MODEL_CATALOG_TOML_RE = re.compile(
    r'^\s*model_catalog_json\s*=\s*(?:"((?:\\.|[^"\\])+)"|\'([^\']+)\')',
    re.MULTILINE,
)


def _get_codex_model_catalog_override_args(out_dir: Path) -> list[str]:
    """If `config.toml` points `model_catalog_json` to a JSON catalog whose `models[*].visibility` is a list,
    write an mtime-cached sanitized copy in `out_dir` and return `['-c', "model_catalog_json='...'"]`."""
    global _CONFIG_CATALOG_PATH_CACHE, _SANITIZED_CATALOG_CACHE
    cfg_path = _codex_config_toml_path()
    try:
        cfg_st = cfg_path.stat()
    except OSError:
        return []
    cfg_key = (str(cfg_path), int(cfg_st.st_mtime_ns), int(cfg_st.st_size))
    cfg_snap = _CONFIG_CATALOG_PATH_CACHE
    if cfg_snap is not None and cfg_snap[0] == cfg_key:
        raw_cat_str = cfg_snap[1]
    else:
        raw_cat_str = ""
        try:
            raw_toml = cfg_path.read_text(encoding="utf-8", errors="replace")
            if tomllib is not None:
                try:
                    parsed_toml = tomllib.loads(raw_toml)
                    if isinstance(parsed_toml, dict) and isinstance(parsed_toml.get("model_catalog_json"), str):
                        raw_cat_str = parsed_toml["model_catalog_json"].strip()
                except Exception:
                    pass
            if not raw_cat_str:
                m_cat = _MODEL_CATALOG_TOML_RE.search(raw_toml)
                if m_cat:
                    if m_cat.group(1) is not None:
                        raw_cat_str = m_cat.group(1).replace("\\\\", "\\").replace('\\"', '"').strip()
                    else:
                        raw_cat_str = (m_cat.group(2) or "").strip()
        except OSError:
            raw_cat_str = ""
        _CONFIG_CATALOG_PATH_CACHE = (cfg_key, raw_cat_str)

    if not raw_cat_str:
        return []
    cat_path = Path(strip_win_extended_prefix(raw_cat_str)).expanduser()
    if not cat_path.is_absolute():
        cat_path = cfg_path.parent / cat_path
    try:
        cat_st = cat_path.stat()
    except OSError:
        return []

    sanitized_path = out_dir / ".sanitized_model_catalog.json"
    cat_key = (str(cat_path), int(cat_st.st_mtime_ns), int(cat_st.st_size), str(sanitized_path))
    cat_snap = _SANITIZED_CATALOG_CACHE
    if cat_snap is not None and cat_snap[0] == cat_key:
        cached_args = cat_snap[1]
        if not cached_args or sanitized_path.exists():
            return list(cached_args)

    try:
        cat_obj = json.loads(cat_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    if not isinstance(cat_obj, dict) or not isinstance(cat_obj.get("models"), list):
        _SANITIZED_CATALOG_CACHE = (cat_key, [])
        return []

    needs_sanitize = False
    fixed_models: list[Any] = []
    for m_item in cat_obj["models"]:
        if isinstance(m_item, dict) and isinstance(m_item.get("visibility"), list):
            needs_sanitize = True
            vis_seq = m_item["visibility"]
            fixed_models.append({**m_item, "visibility": str(vis_seq[0]) if vis_seq else "list"})
        else:
            fixed_models.append(m_item)

    if not needs_sanitize:
        _SANITIZED_CATALOG_CACHE = (cat_key, [])
        return []

    try:
        sanitized_path.parent.mkdir(parents=True, exist_ok=True)
        sanitized_payload = json.dumps({**cat_obj, "models": fixed_models}, ensure_ascii=False, indent=2) + "\n"
        sanitized_path.write_text(sanitized_payload, encoding="utf-8", newline="\n")
    except OSError as exc:
        log_err(f"Warning: writing sanitized model catalog failed: {exc}")
        return []

    override_args = ["-c", f"model_catalog_json='{sanitized_path.as_posix()}'"]
    _SANITIZED_CATALOG_CACHE = (cat_key, override_args)
    return list(override_args)


def resolve_codex_runner() -> tuple[list[str], str]:
    """Return (command_prefix, description) for invoking Codex CLI across Windows, macOS, and Linux."""
    _sync_runtime_paths_from_env()
    cat_override = _get_codex_model_catalog_override_args(DATA_DIR)
    node_exe = _find_node_executable()

    explicit_cli = os.environ.get("CODEX_CLI_PATH", "").strip()
    if explicit_cli:
        cli_path = Path(strip_win_extended_prefix(explicit_cli)).expanduser()
        if cli_path.exists():
            sfx_low = cli_path.suffix.lower()
            if sfx_low in (".js", ".mjs", ".cjs") and node_exe:
                return [node_exe, str(cli_path), *cat_override], f"{node_exe} {cli_path}"
            if sfx_low == ".py":
                return [sys.executable, "-u", str(cli_path), *cat_override], f"{sys.executable} {cli_path}"
            if os.name == "nt" and sfx_low in (".cmd", ".bat"):
                return ["cmd.exe", "/d", "/s", "/c", str(cli_path), *cat_override], str(cli_path)
            return [str(cli_path), *cat_override], str(cli_path)

    codex_bin = shutil.which("codex")

    if os.name == "nt":
        npm_candidates: list[Path] = []
        for env_k in ("APPDATA", "LOCALAPPDATA"):
            val = os.environ.get(env_k, "").strip()
            if val:
                npm_candidates.append(Path(val) / "npm")
        if codex_bin:
            npm_candidates.append(Path(codex_bin).resolve().parent)
        npm_candidates.append(HOME_DIR / "AppData" / "Roaming" / "npm")

        for npm_dir in npm_candidates:
            codex_js = npm_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
            if codex_js.exists() and node_exe and Path(node_exe).exists():
                return [str(node_exe), str(codex_js), *cat_override], f"{node_exe} {codex_js}"

        if codex_bin and codex_bin.lower().endswith(".exe"):
            return [codex_bin, *cat_override], codex_bin

        win_app_candidates: list[Path] = []
        wb_root = HOME_DIR / "Applications" / "Workbench"
        if wb_root.exists():
            win_app_candidates.extend(sorted(wb_root.glob("*/app/resources/codex.exe"), reverse=True))
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            la_path = Path(local_app)
            win_app_candidates.extend(
                [
                    la_path / "Programs" / "Codex" / "resources" / "codex.exe",
                    la_path / "Programs" / "ChatGPT" / "resources" / "codex.exe",
                ]
            )
        for cand_exe in win_app_candidates:
            if cand_exe.exists():
                return [str(cand_exe), *cat_override], str(cand_exe)

        if codex_bin:
            return [codex_bin, *cat_override], codex_bin
    else:
        if codex_bin:
            return [codex_bin, *cat_override], codex_bin

        nvm_codex = sorted((HOME_DIR / ".nvm" / "versions" / "node").glob("*/bin/codex"), reverse=True)
        posix_candidates = [
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
            Path("/Applications/Codex.app/Contents/Resources/codex"),
            Path("/Applications/Codex.app/Contents/MacOS/codex"),
            Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
            HOME_DIR / "Applications" / "Codex.app" / "Contents" / "Resources" / "codex",
            HOME_DIR / ".local" / "bin" / "codex",
            HOME_DIR / ".npm-global" / "bin" / "codex",
            HOME_DIR / ".volta" / "bin" / "codex",
            HOME_DIR / ".bun" / "bin" / "codex",
            *nvm_codex,
            Path("/snap/bin/codex"),
            Path("/usr/bin/codex"),
        ]
        for cand in posix_candidates:
            if cand.exists() and os.access(cand, os.X_OK):
                return [str(cand), *cat_override], str(cand)

    raise RuntimeError("Codex CLI not found. Ensure `codex` (or Codex Desktop) and Node.js are installed.")


_RESOLVED_PYTHON_EXE = strip_win_extended_prefix(str(Path(sys.executable).resolve()))
_RESOLVED_SERVER_PY = strip_win_extended_prefix(str(Path(__file__).resolve()))
_BOOTSTRAP_MEM_STAMP: tuple[str, ...] | None = None


def _toml_basic_quote(val: str) -> str:
    escaped = (
        str(val)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _parse_toml_table_path(inner: str) -> list[str] | None:
    """Parse dotted TOML table header segments (`a.b`, `a."b-c".d`, `a.'C:\\p'`), returning None if not a table path."""
    s = inner.strip()
    if not s:
        return None
    segments: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        while i < n and s[i] in " \t":
            i += 1
        if i >= n:
            return None
        if s[i] == '"':
            i += 1
            buf: list[str] = []
            while i < n and s[i] != '"':
                if s[i] == "\\" and i + 1 < n:
                    i += 1
                    buf.append(s[i])
                else:
                    buf.append(s[i])
                i += 1
            if i >= n or s[i] != '"':
                return None
            i += 1
            segments.append("".join(buf))
        elif s[i] == "'":
            i += 1
            start = i
            while i < n and s[i] != "'":
                i += 1
            if i >= n or s[i] != "'":
                return None
            segments.append(s[start:i])
            i += 1
        else:
            start = i
            while i < n and (s[i].isalnum() or s[i] in "_-"):
                i += 1
            if i == start:
                return None
            segments.append(s[start:i])
        while i < n and s[i] in " \t":
            i += 1
        if i >= n:
            break
        if s[i] == ".":
            i += 1
            if i >= n:
                return None
        else:
            return None
    return segments if segments else None


_TOML_LINE_HEADER_RE = re.compile(r"^\s*(\[\[?)(.+?)(\]\]?)\s*(?:#.*)?$")


def _split_toml_blocks(raw_text: str) -> list[tuple[bool, list[str] | None, list[str]]]:
    """Split TOML document into `(is_array_table, header_segments_or_None, lines)` preserving every line verbatim."""
    blocks: list[tuple[bool, list[str] | None, list[str]]] = [(False, None, [])]
    in_multiline: str | None = None
    bracket_depth = 0

    for line in raw_text.splitlines(keepends=True):
        if in_multiline is None and bracket_depth == 0:
            m = _TOML_LINE_HEADER_RE.match(line)
            if m and len(m.group(1)) == len(m.group(3)):
                segs = _parse_toml_table_path(m.group(2))
                if segs is not None:
                    is_arr = len(m.group(1)) == 2
                    blocks.append((is_arr, segs, [line]))
                    continue

        blocks[-1][2].append(line)

        # Track multiline strings and unclosed inline arrays so inner `[...]` lines are never treated as headers
        idx = 0
        ln = len(line)
        while idx < ln:
            if in_multiline is not None:
                pos = line.find(in_multiline, idx)
                if pos == -1:
                    break
                idx = pos + 3
                in_multiline = None
                continue
            ch = line[idx]
            if ch == "#":
                break
            if line.startswith('"""', idx):
                end_pos = line.find('"""', idx + 3)
                if end_pos == -1:
                    in_multiline = '"""'
                    break
                idx = end_pos + 3
                continue
            if line.startswith("'''", idx):
                end_pos = line.find("'''", idx + 3)
                if end_pos == -1:
                    in_multiline = "'''"
                    break
                idx = end_pos + 3
                continue
            if ch == '"':
                idx += 1
                while idx < ln and line[idx] != '"':
                    idx += 2 if (line[idx] == "\\" and idx + 1 < ln) else 1
                idx += 1
                continue
            if ch == "'":
                idx += 1
                while idx < ln and line[idx] != "'":
                    idx += 1
                idx += 1
                continue
            if ch == "[":
                bracket_depth += 1
            elif ch == "]" and bracket_depth > 0:
                bracket_depth -= 1
            idx += 1

    return blocks


def _is_bridge_toml_section(is_arr: bool, segs: list[str] | None) -> bool:
    return (not is_arr) and bool(segs and len(segs) >= 2 and segs[0] == "mcp_servers" and segs[1] == "codex-agy-bridge")


def _build_codex_bridge_toml_section(py_exe: str, server_py: str, explicit_data_dir: str = "") -> str:
    lines = [
        "[mcp_servers.codex-agy-bridge]\n",
        f"command = {_toml_basic_quote(py_exe)}\n",
        f"args = [\"-u\", {_toml_basic_quote(server_py)}]\n",
        "\n",
        "[mcp_servers.codex-agy-bridge.env]\n",
        'CODEX_AGY_CLIENT = "codex"\n',
        'PYTHONUTF8 = "1"\n',
        'PYTHONDONTWRITEBYTECODE = "1"\n',
    ]
    if explicit_data_dir:
        lines.append(f"CODEX_AGY_DATA_DIR = {_toml_basic_quote(explicit_data_dir)}\n")
    return "".join(lines)


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, str(target))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _resolve_bootstrap_codex_dir(codex_dir: Path | None = None) -> Path:
    if codex_dir is not None:
        return Path(codex_dir).expanduser()
    if CODEX_DIR != _DEFAULT_CODEX_DIR:
        return CODEX_DIR
    env_ch = os.environ.get("CODEX_HOME", "").strip()
    if env_ch:
        return Path(env_ch).expanduser()
    return CODEX_DIR


def _upsert_codex_config_toml(cfg_path: Path, py_exe: str, server_py: str, explicit_data_dir: str = "") -> bool:
    existing = cfg_path.read_text(encoding="utf-8", errors="replace") if cfg_path.exists() else ""
    fresh_section = _build_codex_bridge_toml_section(py_exe, server_py, explicit_data_dir)
    if not existing.strip():
        new_text = fresh_section
    else:
        blocks = _split_toml_blocks(existing)
        insert_at: int | None = None
        kept: list[str] = []
        for is_arr, segs, b_lines in blocks:
            if _is_bridge_toml_section(is_arr, segs):
                if insert_at is None:
                    insert_at = len(kept)
                continue
            kept.append("".join(b_lines))

        if insert_at is None:
            prefix = "".join(kept)
            if prefix and not prefix.endswith("\n"):
                prefix += "\n"
            if prefix and not prefix.endswith("\n\n"):
                prefix += "\n"
            new_text = prefix + fresh_section
        else:
            before = "".join(kept[:insert_at])
            after = "".join(kept[insert_at:]).lstrip("\r\n")
            if before and not before.endswith("\n"):
                before += "\n"
            if before and not before.endswith("\n\n"):
                before += "\n"
            new_text = before + fresh_section + ("\n" + after if after else "")

    if tomllib is not None:
        tomllib.loads(new_text)
    if new_text == existing:
        return False
    _atomic_write_text(cfg_path, new_text)
    return True


def _remove_codex_config_toml_bridge(cfg_path: Path) -> bool:
    if not cfg_path.exists():
        return False
    existing = cfg_path.read_text(encoding="utf-8", errors="replace")
    blocks = _split_toml_blocks(existing)
    removed_any = False
    kept_parts: list[str] = []
    for is_arr, segs, b_lines in blocks:
        if _is_bridge_toml_section(is_arr, segs):
            removed_any = True
            continue
        kept_parts.append("".join(b_lines))
    if not removed_any:
        return False
    new_text = re.sub(r"\n{3,}", "\n\n", "".join(kept_parts))
    if new_text.strip():
        if not new_text.endswith("\n"):
            new_text += "\n"
        if tomllib is not None:
            tomllib.loads(new_text)
    else:
        new_text = ""
    _atomic_write_text(cfg_path, new_text)
    return True


def _is_bridge_codex_hook_handler(handler: Any) -> bool:
    if not isinstance(handler, dict):
        return False
    cmd = str(handler.get("command") or "")
    return "--codex-hook" in cmd


def _upsert_codex_hooks_event_list(raw_entries: Any, fresh_handler: dict[str, Any]) -> list[Any]:
    entries = list(raw_entries) if isinstance(raw_entries, list) else []
    upgraded = False
    out: list[Any] = []
    for item in entries:
        if isinstance(item, dict) and isinstance(item.get("hooks"), list):
            new_inner: list[Any] = []
            for h in item["hooks"]:
                if _is_bridge_codex_hook_handler(h):
                    if not upgraded:
                        new_inner.append(dict(fresh_handler))
                        upgraded = True
                else:
                    new_inner.append(h)
            if new_inner:
                new_group = dict(item)
                new_group["hooks"] = new_inner
                out.append(new_group)
        elif _is_bridge_codex_hook_handler(item):
            if not upgraded:
                out.append({"hooks": [dict(fresh_handler)]})
                upgraded = True
        else:
            out.append(item)
    if not upgraded:
        out.append({"hooks": [dict(fresh_handler)]})
    return out


def _upsert_codex_hooks_json(hooks_path: Path, py_exe: str, server_py: str) -> bool:
    existing_raw = ""
    data: dict[str, Any] = {}
    if hooks_path.exists():
        existing_raw = hooks_path.read_text(encoding="utf-8", errors="replace")
        if existing_raw.strip():
            loaded = json.loads(existing_raw)
            if isinstance(loaded, dict):
                data = loaded

    py_part = f'"{py_exe}"' if (" " in py_exe or os.name != "nt") else py_exe
    ups_handler: dict[str, Any] = {
        "type": "command",
        "command": f'{py_part} "{server_py}" --codex-hook user-prompt-submit',
        "timeout": 8,
        "statusMessage": "Syncing Antigravity session context",
        "additionalContextLimit": 12000,
    }
    stop_handler: dict[str, Any] = {
        "type": "command",
        "command": f'{py_part} "{server_py}" --codex-hook stop',
        "timeout": 10,
    }

    hooks_map = data.get("hooks")
    if not isinstance(hooks_map, dict):
        hooks_map = {}
        data["hooks"] = hooks_map

    hooks_map["UserPromptSubmit"] = _upsert_codex_hooks_event_list(hooks_map.get("UserPromptSubmit"), ups_handler)
    hooks_map["Stop"] = _upsert_codex_hooks_event_list(hooks_map.get("Stop"), stop_handler)

    new_raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if new_raw == existing_raw:
        return False
    _atomic_write_text(hooks_path, new_raw)
    return True


def _remove_codex_hooks_json_bridge(hooks_path: Path) -> bool:
    if not hooks_path.exists():
        return False
    existing_raw = hooks_path.read_text(encoding="utf-8", errors="replace")
    if not existing_raw.strip():
        return False
    data = json.loads(existing_raw)
    if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
        return False
    hooks_map: dict[str, Any] = data["hooks"]
    removed_any = False
    for ev_name in ("UserPromptSubmit", "Stop"):
        ev_list = hooks_map.get(ev_name)
        if not isinstance(ev_list, list):
            continue
        cleaned_ev: list[Any] = []
        for item in ev_list:
            if isinstance(item, dict) and isinstance(item.get("hooks"), list):
                kept_inner = [h for h in item["hooks"] if not _is_bridge_codex_hook_handler(h)]
                if len(kept_inner) != len(item["hooks"]):
                    removed_any = True
                if kept_inner:
                    new_grp = dict(item)
                    new_grp["hooks"] = kept_inner
                    cleaned_ev.append(new_grp)
            elif _is_bridge_codex_hook_handler(item):
                removed_any = True
            else:
                cleaned_ev.append(item)
        if cleaned_ev:
            hooks_map[ev_name] = cleaned_ev
        elif ev_name in hooks_map:
            del hooks_map[ev_name]
    if not removed_any:
        return False
    new_raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(hooks_path, new_raw)
    return True


def ensure_codex_side_bootstrapped(
    codex_dir: Path | None = None,
    force_create_dir: bool = False,
    ignore_stamp: bool = False,
) -> dict[str, Any]:
    """Idempotently pair `~/.codex/config.toml` and `~/.codex/hooks.json` with this bridge runtime."""
    global _BOOTSTRAP_MEM_STAMP
    _sync_runtime_paths_from_env()
    c_dir = _resolve_bootstrap_codex_dir(codex_dir)
    explicit_codex_home = (codex_dir is not None) or bool(os.environ.get("CODEX_HOME", "").strip())

    if not c_dir.exists():
        if force_create_dir or explicit_codex_home:
            c_dir.mkdir(parents=True, exist_ok=True)
        else:
            return {"ok": True, "skipped": True, "reason": "codex_dir_missing", "codex_dir": str(c_dir)}

    cfg_path = c_dir / "config.toml"
    hooks_path = c_dir / "hooks.json"
    explicit_dd = os.environ.get("CODEX_AGY_DATA_DIR", "").strip()
    stamp_path = DATA_DIR / ".codex_bootstrap_stamp.json"

    cfg_sig = _file_stat_sig(cfg_path)
    hooks_sig = _file_stat_sig(hooks_path)
    cur_key = (
        str(c_dir),
        _RESOLVED_PYTHON_EXE,
        _RESOLVED_SERVER_PY,
        explicit_dd,
        cfg_sig,
        hooks_sig,
    )

    if not ignore_stamp and cfg_sig and hooks_sig:
        if _BOOTSTRAP_MEM_STAMP == cur_key:
            return {"ok": True, "cached": True, "updated_config": False, "updated_hooks": False, "codex_dir": str(c_dir)}
        if stamp_path.exists():
            try:
                stamp_obj = json.loads(stamp_path.read_text(encoding="utf-8"))
                if isinstance(stamp_obj, dict) and tuple(stamp_obj.get("key") or ()) == cur_key:
                    _BOOTSTRAP_MEM_STAMP = cur_key
                    return {"ok": True, "cached": True, "updated_config": False, "updated_hooks": False, "codex_dir": str(c_dir)}
            except Exception:
                pass

    updated_cfg = _upsert_codex_config_toml(cfg_path, _RESOLVED_PYTHON_EXE, _RESOLVED_SERVER_PY, explicit_dd)
    updated_hooks = _upsert_codex_hooks_json(hooks_path, _RESOLVED_PYTHON_EXE, _RESOLVED_SERVER_PY)

    new_key = (
        str(c_dir),
        _RESOLVED_PYTHON_EXE,
        _RESOLVED_SERVER_PY,
        explicit_dd,
        _file_stat_sig(cfg_path),
        _file_stat_sig(hooks_path),
    )
    _BOOTSTRAP_MEM_STAMP = new_key
    try:
        _atomic_write_text(
            stamp_path,
            json.dumps({"key": list(new_key), "updated_at": now_ts(), "version": SERVER_VERSION}, ensure_ascii=False) + "\n",
        )
    except Exception:
        pass

    return {
        "ok": True,
        "cached": False,
        "updated_config": updated_cfg,
        "updated_hooks": updated_hooks,
        "codex_dir": str(c_dir),
        "config_toml": str(cfg_path),
        "hooks_json": str(hooks_path),
    }


def uninstall_codex_side(codex_dir: Path | None = None) -> dict[str, Any]:
    """Remove only `codex-agy-bridge` MCP and `--codex-hook` entries from `~/.codex`, leaving all other settings intact."""
    global _BOOTSTRAP_MEM_STAMP
    _sync_runtime_paths_from_env()
    c_dir = _resolve_bootstrap_codex_dir(codex_dir)
    cfg_path = c_dir / "config.toml"
    hooks_path = c_dir / "hooks.json"
    stamp_path = DATA_DIR / ".codex_bootstrap_stamp.json"

    removed_cfg = _remove_codex_config_toml_bridge(cfg_path) if c_dir.exists() else False
    removed_hooks = _remove_codex_hooks_json_bridge(hooks_path) if c_dir.exists() else False
    _BOOTSTRAP_MEM_STAMP = None
    try:
        stamp_path.unlink(missing_ok=True)
    except OSError:
        pass

    return {
        "ok": True,
        "removed_config": removed_cfg,
        "removed_hooks": removed_hooks,
        "codex_dir": str(c_dir),
    }


def upsert_binding(
    con: sqlite3.Connection,
    workspace: str,
    codex_thread_id: str,
    agy_conversation_id: str = "",
    title: str = "",
    notes: str = "",
    update_workspace_default: bool = True,
) -> None:
    ws_norm = normalize_path(workspace)
    ts = now_ts()
    agy_clean = agy_conversation_id.strip()
    keys = [agy_clean] if agy_clean else []
    if update_workspace_default or not agy_clean:
        keys.append("")
    seen: set[str] = set()
    for agy_id in keys:
        if agy_id in seen:
            continue
        seen.add(agy_id)
        con.execute(
            """
            INSERT INTO session_bindings (
                workspace_norm, workspace_raw, agy_conversation_id, codex_thread_id,
                title, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(workspace_norm, agy_conversation_id) DO UPDATE SET
                workspace_raw = excluded.workspace_raw,
                codex_thread_id = excluded.codex_thread_id,
                title = CASE WHEN excluded.title != '' THEN excluded.title ELSE session_bindings.title END,
                notes = CASE WHEN excluded.notes != '' THEN excluded.notes ELSE session_bindings.notes END,
                updated_at = excluded.updated_at
            """,
            (ws_norm, workspace, agy_id, codex_thread_id, title, notes, ts, ts),
        )
    con.commit()


def lookup_binding(con: sqlite3.Connection, workspace: str, agy_conversation_id: str = "") -> dict[str, Any] | None:
    ws_norm = normalize_path(workspace)
    agy_id = agy_conversation_id.strip()

    def _lookup_exact(cid: str) -> dict[str, Any] | None:
        row = con.execute(
            "SELECT * FROM session_bindings WHERE workspace_norm = ? AND agy_conversation_id = ?",
            (ws_norm, cid),
        ).fetchone()
        if row:
            return dict(row)
        mrow = con.execute(
            "SELECT * FROM agy_mirrors WHERE agy_conversation_id = ?",
            (cid,),
        ).fetchone()
        if mrow:
            return {
                "workspace_norm": mrow["workspace_norm"],
                "workspace_raw": workspace,
                "agy_conversation_id": mrow["agy_conversation_id"],
                "codex_thread_id": mrow["codex_thread_id"],
                "title": mrow["title"],
                "notes": "Resolved from agy_mirrors",
                "created_at": mrow["created_at"],
                "updated_at": mrow["updated_at"],
            }
        return None

    def _is_tid_owned_elsewhere(cand_tid: str, cid: str) -> bool:
        if not cand_tid or not cid:
            return False
        m_owner = con.execute(
            "SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ? AND agy_conversation_id != '' LIMIT 1",
            (cand_tid,),
        ).fetchone()
        if m_owner and m_owner["agy_conversation_id"] != cid:
            return True
        b_owner = con.execute(
            "SELECT agy_conversation_id FROM session_bindings WHERE codex_thread_id = ? AND agy_conversation_id != '' AND agy_conversation_id != ? LIMIT 1",
            (cand_tid, cid),
        ).fetchone()
        return b_owner is not None

    if agy_id:
        return _lookup_exact(agy_id)

    # Auto-resolve via the most recently active Antigravity conversation recorded by SessionStart/PreInvocation hooks
    active_row = con.execute(
        "SELECT source_marker, updated_at FROM source_versions "
        "WHERE source_client = 'active_agy_conv' AND session_id = ?",
        (ws_norm,),
    ).fetchone()
    if active_row and int(active_row["updated_at"] or 0) >= now_ts() - 600:
        active_cid = str(active_row["source_marker"] or "").strip()
        if active_cid:
            p_cid = _agy_parent_conversation_id(active_cid)
            if p_cid:
                active_cid = p_cid
            found = _lookup_exact(active_cid)
            if found:
                return found
            # v3.9.9: If active_cid is a real unbound top-level conversation (Turn 1 before Stop Hook creates its 1:1 thread),
            # do NOT leak another session's workspace-default thread (`agy_conversation_id = ''`)!
            if not _is_agy_subagent_conversation(active_cid) and (
                (AGY_BRAIN_DIR / active_cid).exists()
                or (AGY_CONVERSATIONS_DIR / f"{active_cid}.db").exists()
                or active_cid in _load_agy_summaries_snapshot()[0]
            ):
                return None

    row = con.execute(
        "SELECT * FROM session_bindings WHERE workspace_norm = ? AND agy_conversation_id = ''",
        (ws_norm,),
    ).fetchone()
    if row:
        d = dict(row)
        if not agy_id or not _is_tid_owned_elsewhere(str(d.get("codex_thread_id") or ""), agy_id):
            return d
    row = con.execute(
        "SELECT * FROM session_bindings WHERE workspace_norm = ? ORDER BY updated_at DESC LIMIT 1",
        (ws_norm,),
    ).fetchone()
    if row:
        d = dict(row)
        if not agy_id or not _is_tid_owned_elsewhere(str(d.get("codex_thread_id") or ""), agy_id):
            return d
    return None


def record_event(
    con: sqlite3.Connection,
    workspace: str,
    source_client: str,
    event_type: str,
    summary: str,
    details: str = "",
    codex_thread_id: str = "",
    agy_conversation_id: str = "",
) -> None:
    con.execute(
        """
        INSERT INTO shared_events (
            workspace_norm, workspace_raw, source_client, event_type,
            codex_thread_id, agy_conversation_id, summary, details, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            normalize_path(workspace),
            workspace,
            source_client,
            event_type,
            codex_thread_id,
            agy_conversation_id,
            truncate_text(summary, 500),
            truncate_text(details, 4000),
            now_ts(),
        ),
    )
    con.commit()


def save_shared_memory_record(
    con: sqlite3.Connection,
    title: str,
    content: str,
    workspace: str = "",
    category: str = "general",
    tags: list[str] | None = None,
    source_client: str = "unknown",
    memory_id: int | None = None,
    related_codex_thread_id: str = "",
    related_agy_conversation_id: str = "",
    dedup_key: str = "",
    source_updated_at: int = 0,
) -> dict[str, Any]:
    ws = (workspace or "").strip()
    ws_norm = normalize_path(ws) if ws else ""
    src = (source_client or CLIENT_MODE or "unknown").strip()
    cat = (category or "general").strip()
    tags_json = json.dumps(tags or [], ensure_ascii=False)
    dkey = (dedup_key or "").strip()
    supd = int(source_updated_at or 0)
    ts = now_ts()

    target_id = memory_id
    if target_id is None and dkey:
        existing = con.execute(
            "SELECT id FROM shared_memories WHERE dedup_key = ?",
            (dkey,),
        ).fetchone()
        if existing:
            target_id = int(existing["id"])

    def _do_update(upd_id: int) -> None:
        cur_u = con.execute(
            """
            UPDATE shared_memories
            SET workspace_norm=?, workspace_raw=?, source_client=?, category=?,
                title=?, content=?, tags_json=?, related_codex_thread_id=?,
                related_agy_conversation_id=?, dedup_key=?, source_updated_at=?, updated_at=?
            WHERE id=?
            """,
            (
                ws_norm,
                ws,
                src,
                cat,
                title,
                content,
                tags_json,
                related_codex_thread_id or "",
                related_agy_conversation_id or "",
                dkey,
                supd,
                ts,
                int(upd_id),
            ),
        )
        if cur_u.rowcount == 0:
            raise ValueError(f"Memory id {upd_id} not found")

    if target_id is not None:
        _do_update(int(target_id))
        saved_id = int(target_id)
        action = "updated"
    else:
        try:
            cur = con.execute(
                """
                INSERT INTO shared_memories (
                    workspace_norm, workspace_raw, source_client, category,
                    title, content, tags_json, related_codex_thread_id,
                    related_agy_conversation_id, dedup_key, source_updated_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ws_norm,
                    ws,
                    src,
                    cat,
                    title,
                    content,
                    tags_json,
                    related_codex_thread_id or "",
                    related_agy_conversation_id or "",
                    dkey,
                    supd,
                    ts,
                    ts,
                ),
            )
            saved_id = int(cur.lastrowid)
            action = "inserted"
        except sqlite3.IntegrityError:
            if not dkey:
                raise
            con.rollback()
            raced = con.execute("SELECT id FROM shared_memories WHERE dedup_key = ?", (dkey,)).fetchone()
            if not raced:
                raise
            saved_id = int(raced["id"])
            _do_update(saved_id)
            action = "updated"
    con.commit()
    return {
        "saved": True,
        "action": action,
        "id": saved_id,
        "workspace": ws or "(global)",
        "title": title,
        "dedup_key": dkey,
    }


# ---------------------------------------------------------------------------
# Codex SQLite & Rollout Readers
# ---------------------------------------------------------------------------

_AGY_LS_MUTATION_SEQ = 0
_CODEX_DB_MUTATION_SEQ = 0
_AGY_DB_MUTATION_SEQ = 0
_PAIR_SYNC_SIG_CACHE: dict[tuple[str, str, str], tuple[Any, ...]] = {}
_WS_LS_CONVS_CACHE: dict[tuple[str, str, str], tuple[str, list[dict[str, Any]]]] = {}
_WS_SYNC_SIG_CACHE: dict[tuple[str, str, str, str], str] = {}
_AGY_SUMMARIES_SNAP_CACHE: tuple[tuple[str, str, int], dict[str, dict[str, Any]], set[str]] | None = None
_CODEX_THREADS_SNAP_CACHE: tuple[tuple[str, str, int], list[dict[str, Any]], dict[str, dict[str, Any]], list[tuple[str, str, dict[str, Any]]]] | None = None
_AGY_WS_DISCOVERY_CACHE: tuple[tuple[Any, ...], set[str], set[str], dict[str, str]] | None = None
_CODEX_WS_DISCOVERY_CACHE: tuple[tuple[Any, ...], set[str], set[str], set[str]] | None = None


def _invalidate_codex_state_cache(tid: str = "") -> None:
    global _CODEX_DB_MUTATION_SEQ, _CODEX_THREADS_SNAP_CACHE, _CODEX_WS_DISCOVERY_CACHE
    _CODEX_DB_MUTATION_SEQ += 1
    _CODEX_THREADS_SNAP_CACHE = None
    _CODEX_WS_DISCOVERY_CACHE = None
    clean_t = (tid or "").strip()
    if clean_t:
        for k in [k for k in list(_PAIR_SYNC_SIG_CACHE.keys()) if k[1] == clean_t]:
            _PAIR_SYNC_SIG_CACHE.pop(k, None)


def _invalidate_agy_state_cache(cid: str = "", bump_ls: bool = False) -> None:
    global _AGY_DB_MUTATION_SEQ, _AGY_LS_MUTATION_SEQ, _AGY_SUMMARIES_SNAP_CACHE, _AGY_WS_DISCOVERY_CACHE
    _AGY_DB_MUTATION_SEQ += 1
    _AGY_SUMMARIES_SNAP_CACHE = None
    _AGY_WS_DISCOVERY_CACHE = None
    if bump_ls:
        _AGY_LS_MUTATION_SEQ += 1
        _WS_LS_CONVS_CACHE.clear()
    clean_c = (cid or "").strip()
    if clean_c:
        _AGY_PARENT_CACHE.pop(clean_c, None)
        _AGY_TRAJ_TYPE_CACHE.pop(clean_c, None)
        _AGY_FORK_LINEAGE_CACHE.pop(clean_c, None)
        _AGY_DB_STEP_TURNS_CACHE.pop(clean_c, None)
        for k in [k for k in list(_PAIR_SYNC_SIG_CACHE.keys()) if k[2] == clean_c]:
            _PAIR_SYNC_SIG_CACHE.pop(k, None)


def _bridge_db_key(bridge_con: sqlite3.Connection | None = None) -> str:
    if bridge_con is not None:
        try:
            row = bridge_con.execute("PRAGMA database_list").fetchone()
            if row and row[2]:
                return normalize_path(str(row[2])) or str(row[2])
            return f":memory:{id(bridge_con)}"
        except Exception:
            pass
    return normalize_path(str(BRIDGE_DB)) or str(BRIDGE_DB)


def _fast_str_stat_sig(p_str: str) -> str:
    try:
        st = os.stat(p_str)
        return f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return ""


def _sqlite_db_sig(db_path: Path) -> str:
    s = str(db_path)
    return f"{_fast_str_stat_sig(s)}:{_fast_str_stat_sig(s + '-wal')}"


def _codex_global_state_path() -> Path:
    if CODEX_GLOBAL_STATE_FILE != _DEFAULT_CODEX_GLOBAL_STATE_FILE or CODEX_DIR == _DEFAULT_CODEX_DIR:
        return CODEX_GLOBAL_STATE_FILE
    return CODEX_DIR / ".codex-global-state.json"


def _codex_config_toml_path() -> Path:
    if CODEX_CONFIG_TOML_FILE != _DEFAULT_CODEX_CONFIG_TOML_FILE or CODEX_DIR == _DEFAULT_CODEX_DIR:
        return CODEX_CONFIG_TOML_FILE
    return CODEX_DIR / "config.toml"


def _path_is_equal_or_under(target_norm: str, root_norm: str) -> bool:
    if not target_norm or not root_norm:
        return False
    if target_norm == root_norm:
        return True
    pref = root_norm if root_norm.endswith(os.sep) else root_norm + os.sep
    return target_norm.startswith(pref)


def _is_temp_or_scratch_dir(ws_norm: str) -> bool:
    if not ws_norm:
        return False
    temp_norm = normalize_path(tempfile.gettempdir())
    scratch_norm = normalize_path(str(AGY_DIR / "scratch"))
    return _path_is_equal_or_under(ws_norm, temp_norm) or _path_is_equal_or_under(ws_norm, scratch_norm)


def _is_codex_ephemeral_auto_dir(ws_norm: str) -> bool:
    if not ws_norm:
        return False
    doc_codex_norm = normalize_path(str(HOME_DIR / "Documents" / "Codex"))
    worktrees_norm = normalize_path(str(CODEX_DIR / "worktrees"))
    return _path_is_equal_or_under(ws_norm, doc_codex_norm) or _path_is_equal_or_under(ws_norm, worktrees_norm)


def _projects_dir_stat_sig(pdir: Path) -> tuple[tuple[str, int, int], ...]:
    if not pdir.exists():
        return ()
    items: list[tuple[str, int, int]] = []
    try:
        with os.scandir(pdir) as it:
            for e in it:
                if e.name.endswith(".json"):
                    try:
                        st = e.stat()
                        items.append((e.name, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
    except OSError:
        return ()
    items.sort(key=lambda x: x[0])
    return tuple(items)


def _is_agy_summary_subagent(
    srow: dict[str, Any] | sqlite3.Row | None,
    conv_parents: set[str] | None = None,
    cid: str = "",
) -> bool:
    if srow is not None:
        keys = srow.keys() if hasattr(srow, "keys") else ()
        if "parent_conversation_id" in keys and str(srow["parent_conversation_id"] or "").strip():
            return True
        if "nesting_depth" in keys and int(srow["nesting_depth"] or 0) > 0:
            return True
        if "agent_name" in keys and str(srow["agent_name"] or "").strip():
            return True
        if not cid and "conversation_id" in keys:
            cid = str(srow["conversation_id"] or "").strip()
    if cid and conv_parents and cid in conv_parents:
        return True
    if cid and _is_agy_side_question_conversation(cid):
        return True
    return False


_AGY_PROTO_PB_RECONCILE_CACHE: tuple[str, str, str] | None = None


def _load_agy_summaries_snapshot() -> tuple[dict[str, dict[str, Any]], set[str]]:
    global _AGY_SUMMARIES_SNAP_CACHE, _AGY_PROTO_PB_RECONCILE_CACHE
    key = (str(AGY_SUMMARIES_DB), _sqlite_db_sig(AGY_SUMMARIES_DB), _AGY_DB_MUTATION_SEQ)
    snap = _AGY_SUMMARIES_SNAP_CACHE
    if snap is not None and snap[0] == key:
        sum_rows, conv_parents = snap[1], snap[2]
    else:
        sum_rows = {}
        conv_parents = set()
        con = open_ro_sqlite(AGY_SUMMARIES_DB)
        if con is not None:
            try:
                tables = {
                    str(r[0])
                    for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                if "conversation_summaries" in tables:
                    for r in con.execute("SELECT * FROM conversation_summaries ORDER BY last_modified_time DESC"):
                        d = dict(r)
                        cid = str(d.get("conversation_id") or "").strip()
                        if cid:
                            sum_rows[cid] = d
                if "conversation_parents" in tables:
                    for r in con.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                        c_id = str(r[0] or "").strip()
                        p_id = str(r[1] or "").strip()
                        if c_id and p_id:
                            conv_parents.add(c_id)
            except Exception:
                pass
            finally:
                con.close()
        _AGY_SUMMARIES_SNAP_CACHE = (key, sum_rows, conv_parents)

    if sum_rows:
        pb_proto_path = AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb"
        pb_sig = _fast_str_stat_sig(str(pb_proto_path))
        if pb_sig:
            rec_key = (str(pb_proto_path), pb_sig, key[1])
            if _AGY_PROTO_PB_RECONCILE_CACHE != rec_key:
                try:
                    pb_bytes = pb_proto_path.read_bytes()
                    pb_keys: set[str] = set()
                    for fnum, wtype, fval in _pb_decode_fields(pb_bytes):
                        if fnum == 1 and wtype == 2 and isinstance(fval, bytes):
                            for efn, efw, efv in _pb_decode_fields(fval):
                                if efn == 1 and efw == 2 and isinstance(efv, bytes):
                                    pb_keys.add(efv.decode("utf-8", errors="replace"))
                                    break
                    missing_entries: list[bytes] = []
                    for c_id, s_row in sum_rows.items():
                        if c_id in pb_keys:
                            continue
                        raw_b = s_row.get("raw_summary")
                        if isinstance(raw_b, (bytes, bytearray)) and len(raw_b) > 0:
                            if (AGY_CONVERSATIONS_DIR / f"{c_id}.db").exists():
                                missing_entries.append(
                                    _pb_field(1, 2, _pb_field(1, 2, c_id) + _pb_field(2, 2, bytes(raw_b)))
                                )
                    if missing_entries:
                        tmp_pb = pb_proto_path.parent / f".{pb_proto_path.name}.tmp_{uuid.uuid4().hex[:8]}"
                        tmp_pb.write_bytes(pb_bytes + b"".join(missing_entries))
                        os.replace(tmp_pb, pb_proto_path)
                        pb_sig = _fast_str_stat_sig(str(pb_proto_path))
                except Exception:
                    pass
                _AGY_PROTO_PB_RECONCILE_CACHE = (str(pb_proto_path), pb_sig, key[1])
    return sum_rows, conv_parents


_CODEX_THREAD_DESIRED_COLS = (
    "id",
    "rollout_path",
    "created_at",
    "updated_at",
    "source",
    "thread_source",
    "originator",
    "model_provider",
    "cwd",
    "title",
    "first_user_message",
    "preview",
    "archived",
    "model",
    "reasoning_effort",
    "git_branch",
    "name",
    "agent_path",
    "agent_nickname",
    "attached_thread_parent_id",
)


_CODEX_GLOBAL_ROUTING_CACHE: tuple[tuple[str, str], dict[str, Any]] | None = None


def _load_codex_global_workspace_routing() -> dict[str, Any]:
    """Read `.codex-global-state.json` project routing & pending workspace moves (mtime-cached)."""
    global _CODEX_GLOBAL_ROUTING_CACHE
    gs_path = _codex_global_state_path()
    sig = _fast_str_stat_sig(str(gs_path))
    cache_key = (str(gs_path), sig)
    snap = _CODEX_GLOBAL_ROUTING_CACHE
    if snap is not None and snap[0] == cache_key:
        return snap[1]

    local_project_roots: dict[str, str] = {}
    projectless_tids: set[str] = set()
    proj_assignments: dict[str, Any] = {}
    ws_states: dict[str, dict[str, Any]] = {}

    if sig and gs_path.exists():
        try:
            data = json.loads(gs_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            data = {}
        if isinstance(data, dict):
            lp = data.get("local-projects")
            if isinstance(lp, dict):
                for pid, pmeta in lp.items():
                    pid_s = str(pid or "").strip()
                    if not pid_s or not isinstance(pmeta, dict):
                        continue
                    rpaths = pmeta.get("rootPaths")
                    first_root = ""
                    if isinstance(rpaths, list) and rpaths and isinstance(rpaths[0], str) and rpaths[0].strip():
                        first_root = strip_win_extended_prefix(rpaths[0].strip())
                    elif isinstance(pmeta.get("path"), str) and pmeta["path"].strip():
                        first_root = strip_win_extended_prefix(pmeta["path"].strip())
                    elif os.path.isabs(pid_s):
                        first_root = strip_win_extended_prefix(pid_s)
                    if first_root:
                        local_project_roots[pid_s] = first_root
                        inner_id = str(pmeta.get("id") or "").strip()
                        if inner_id and inner_id not in local_project_roots:
                            local_project_roots[inner_id] = first_root
                        cb = pmeta.get("chatGptBacking")
                        if isinstance(cb, dict):
                            cb_pid = str(cb.get("projectId") or "").strip()
                            if cb_pid and cb_pid not in local_project_roots:
                                local_project_roots[cb_pid] = first_root
            elif isinstance(lp, list):
                for item in lp:
                    if isinstance(item, dict):
                        pid_s = str(item.get("id") or "").strip()
                        rpaths = item.get("rootPaths")
                        first_root = ""
                        if isinstance(rpaths, list) and rpaths and isinstance(rpaths[0], str) and rpaths[0].strip():
                            first_root = strip_win_extended_prefix(rpaths[0].strip())
                        elif isinstance(item.get("path"), str) and item["path"].strip():
                            first_root = strip_win_extended_prefix(item["path"].strip())
                        if pid_s and first_root:
                            local_project_roots[pid_s] = first_root
                            cb = item.get("chatGptBacking")
                            if isinstance(cb, dict):
                                cb_pid = str(cb.get("projectId") or "").strip()
                                if cb_pid and cb_pid not in local_project_roots:
                                    local_project_roots[cb_pid] = first_root

            leg_by_host = data.get("app-server-project-id-by-legacy-project-id-by-host")
            if isinstance(leg_by_host, dict):
                for _host_k, leg_map in leg_by_host.items():
                    if isinstance(leg_map, dict):
                        for leg_id, app_id in leg_map.items():
                            ls_k, as_k = str(leg_id or "").strip(), str(app_id or "").strip()
                            if ls_k and as_k:
                                if ls_k in local_project_roots and as_k not in local_project_roots:
                                    local_project_roots[as_k] = local_project_roots[ls_k]
                                elif as_k in local_project_roots and ls_k not in local_project_roots:
                                    local_project_roots[ls_k] = local_project_roots[as_k]

            raw_pl = data.get("projectless-thread-ids")
            if isinstance(raw_pl, list):
                projectless_tids = {str(x).strip() for x in raw_pl if str(x or "").strip()}

            raw_pa = data.get("thread-project-assignments")
            if isinstance(raw_pa, dict):
                proj_assignments = raw_pa

            active_owner = str(data.get("electron-renderer-content-owner") or "").strip()
            active_owner_key = f"electron-owner-atoms:{active_owner}" if active_owner else ""

            def _atom_bucket_rank(name: str) -> tuple[int, str]:
                if name == "electron-persisted-atom-state":
                    return (3, name)
                if active_owner_key and name == active_owner_key:
                    return (2, name)
                if name.endswith(":signed-out"):
                    return (0, name)
                return (1, name)

            atom_keys = sorted(
                (
                    k
                    for k, v in data.items()
                    if (
                        k == "electron-persisted-atom-state"
                        or k == "electron-owner-atoms"
                        or k.startswith("electron-owner-atoms:")
                    )
                    and isinstance(v, dict)
                ),
                key=_atom_bucket_rank,
            )
            for ak_outer in atom_keys:
                atoms_obj = data.get(ak_outer)
                if not isinstance(atoms_obj, dict):
                    continue
                for ak, av in atoms_obj.items():
                    if ak.startswith("thread-workspace-state-v1:") and isinstance(av, dict):
                        t_key = ak[len("thread-workspace-state-v1:") :].strip()
                        if t_key:
                            ws_states[t_key] = av

    res = {
        "local_project_roots": local_project_roots,
        "projectless_tids": projectless_tids,
        "proj_assignments": proj_assignments,
        "ws_states": ws_states,
    }
    _CODEX_GLOBAL_ROUTING_CACHE = (cache_key, res)
    return res


def _resolve_codex_thread_effective_cwd(
    tid: str,
    raw_state5_cwd: str,
    routing: dict[str, Any] | None = None,
) -> str:
    """Resolve canonical effective workspace of a Codex thread across idle sidebar moves & 'Remove from project'."""
    clean_tid = (tid or "").strip()
    if not clean_tid:
        return strip_win_extended_prefix(raw_state5_cwd)
    rt = routing if routing is not None else _load_codex_global_workspace_routing()
    projectless_tids: set[str] = rt["projectless_tids"]
    if clean_tid in projectless_tids:
        return ""
    local_project_roots: dict[str, str] = rt["local_project_roots"]
    proj_assignments: dict[str, Any] = rt["proj_assignments"]
    ws_states: dict[str, dict[str, Any]] = rt["ws_states"]
    if clean_tid in ws_states:
        st = ws_states[clean_tid]
        pend = st.get("pending")
        pend_cwd = strip_win_extended_prefix(str(pend.get("cwd") or "")) if isinstance(pend, dict) else ""
        if pend_cwd:
            return pend_cwd
        proj = st.get("project")
        if isinstance(proj, dict) and proj.get("projectKind") == "local":
            p_root = local_project_roots.get(str(proj.get("projectId") or ""))
            if p_root:
                return p_root
        if "project" in st and proj is None and clean_tid not in proj_assignments:
            return ""
    pa = proj_assignments.get(clean_tid)
    if isinstance(pa, dict) and pa.get("projectKind") == "local":
        p_root = local_project_roots.get(str(pa.get("projectId") or ""))
        if p_root:
            return p_root
    return strip_win_extended_prefix(raw_state5_cwd)


def _load_codex_threads_bundle() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[tuple[str, str, dict[str, Any]]]]:
    """Return (all_rows, by_id_map, active_interactive_list[(tid, cwd_norm, row)]) cached by state_5 + global-state."""
    global _CODEX_THREADS_SNAP_CACHE
    gs_sig = _fast_str_stat_sig(str(_codex_global_state_path()))
    key = (str(CODEX_STATE_DB), _sqlite_db_sig(CODEX_STATE_DB), gs_sig, _CODEX_DB_MUTATION_SEQ)
    snap = _CODEX_THREADS_SNAP_CACHE
    if snap is not None and snap[0] == key:
        return snap[1], snap[2], snap[3]
    con = open_ro_sqlite(CODEX_STATE_DB)
    if con is None:
        return [], {}, []
    routing = _load_codex_global_workspace_routing()
    out: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    active_inter: list[tuple[str, str, dict[str, Any]]] = []
    try:
        avail_cols = {str(r[1]) for r in con.execute("PRAGMA table_info(threads)").fetchall()}
        if not avail_cols:
            return [], {}, []
        sel_cols = [c for c in _CODEX_THREAD_DESIRED_COLS if c in avail_cols]
        order_clause = " ORDER BY updated_at DESC" if "updated_at" in avail_cols else ""
        sql = f"SELECT {', '.join(sel_cols)} FROM threads{order_clause}"
        for r in con.execute(sql):
            d = dict(r)
            tid = str(d.get("id") or "").strip()
            raw_s5_cwd = str(d.get("cwd") or "")
            d["raw_state5_cwd"] = raw_s5_cwd
            eff_cwd = (
                _resolve_codex_thread_effective_cwd(tid, raw_s5_cwd, routing=routing)
                if tid
                else strip_win_extended_prefix(raw_s5_cwd)
            )
            d["cwd"] = eff_cwd
            out.append(d)
            if tid:
                by_id[tid] = d
                if not bool(d.get("archived")):
                    sub_i = parse_subagent_info(d)
                    if sub_i is None and classify_source_kind(d, None) == "interactive":
                        cn = normalize_path(eff_cwd)
                        if cn:
                            active_inter.append((tid, cn, d))
    except Exception:
        return [], {}, []
    finally:
        con.close()
    _CODEX_THREADS_SNAP_CACHE = (key, out, by_id, active_inter)
    return out, by_id, active_inter


def _load_codex_threads_snapshot() -> list[dict[str, Any]]:
    return _load_codex_threads_bundle()[0]


def _collect_agy_workspace_data() -> tuple[set[str], set[str], dict[str, str]]:
    """Return (explicit_agy_ws, inferred_agy_ws, pid_by_ws_norm), mtime-cached (<0.25ms warm, 0ms staleness)."""
    global _AGY_WS_DISCOVERY_CACHE
    cache_key = (
        str(AGY_PROJECTS_DIR),
        str(AGY_SUMMARIES_DB),
        _AGY_DB_MUTATION_SEQ,
        _projects_dir_stat_sig(AGY_PROJECTS_DIR),
        _sqlite_db_sig(AGY_SUMMARIES_DB),
    )
    snap = _AGY_WS_DISCOVERY_CACHE
    if snap is not None and snap[0] == cache_key:
        return snap[1], snap[2], snap[3]

    explicit_ws: set[str] = set()
    inferred_ws: set[str] = set()
    pid_by_ws: dict[str, str] = {}

    if AGY_PROJECTS_DIR.exists():
        for pfile in sorted(AGY_PROJECTS_DIR.glob("*.json")):
            try:
                data = json.loads(pfile.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("sidecar"):
                continue
            pid = str(data.get("id") or "").strip()
            if not pid or pid == "outside-of-project":
                continue
            for res in (data.get("projectResources") or {}).get("resources") or []:
                uri = res.get("folderUri") if isinstance(res, dict) else None
                if not uri:
                    continue
                p_clean = strip_win_extended_prefix(str(uri))
                wn = normalize_path(p_clean)
                if not wn:
                    continue
                if wn not in pid_by_ws:
                    pid_by_ws[wn] = pid
                if os.path.isdir(p_clean):
                    explicit_ws.add(wn)

    sum_rows, conv_parents = _load_agy_summaries_snapshot()
    for cid, sr in sum_rows.items():
        pid = str(sr.get("project_id") or "").strip()
        if not pid or pid == "outside-of-project":
            continue
        is_sub = _is_agy_summary_subagent(sr, conv_parents, cid)
        for uri in _parse_workspace_uris(sr.get("workspace_uris")):
            p_clean = strip_win_extended_prefix(uri)
            wn = normalize_path(p_clean)
            if not wn:
                continue
            if wn not in pid_by_ws:
                pid_by_ws[wn] = pid
            if not is_sub and os.path.isdir(p_clean) and not _is_temp_or_scratch_dir(wn):
                inferred_ws.add(wn)

    _AGY_WS_DISCOVERY_CACHE = (cache_key, explicit_ws, inferred_ws, pid_by_ws)
    return explicit_ws, inferred_ws, pid_by_ws


def discover_agy_workspaces() -> set[str]:
    """Discover normalized existing Antigravity project directories (<0.15ms warm, 0 HTTP RPCs)."""
    explicit_ws, inferred_ws, _ = _collect_agy_workspace_data()
    return explicit_ws | inferred_ws


def discover_codex_workspaces() -> set[str]:
    """Discover normalized existing ChatGPT / Codex workspaces (<0.15ms warm)."""
    explicit_codex, inferred_non_temp, inferred_all = _collect_codex_workspace_data()
    explicit_agy, _, _ = _collect_agy_workspace_data()
    return explicit_codex | inferred_non_temp | (inferred_all & explicit_agy)


def discover_shared_workspaces() -> set[str]:
    """Return normalized existing directories established in BOTH Antigravity AND ChatGPT/Codex (<0.15ms warm)."""
    explicit_agy, inferred_agy, _ = _collect_agy_workspace_data()
    explicit_codex, inferred_non_temp, inferred_all = _collect_codex_workspace_data()
    agy_cands = explicit_agy | inferred_agy
    codex_cands = explicit_codex | inferred_non_temp | (inferred_all & explicit_agy)
    return agy_cands & codex_cands


_TOML_PROJ_HDR_RE = re.compile(r'^\[projects\.(?:"((?:\\.|[^"\\])+)"|\'([^\']+)\')\]\s*$')
_TOML_TRUST_LINE_RE = re.compile(r'^trust_level\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)


def _parse_codex_config_projects(cfg_path: Path) -> list[str]:
    if not cfg_path.exists():
        return []
    try:
        raw_txt = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw_txt)
            projs = parsed.get("projects") if isinstance(parsed, dict) else None
            if isinstance(projs, dict):
                out_t: list[str] = []
                for p_key, p_meta in projs.items():
                    trust = str((p_meta or {}).get("trust_level") or "").strip().lower() if isinstance(p_meta, dict) else ""
                    if trust != "untrusted" and str(p_key).strip():
                        out_t.append(str(p_key).strip())
                return out_t
        except Exception:
            pass
    # Fallback line parser supporting both [projects."..."] and [projects.'...']
    out_fb: list[str] = []
    cur_proj = ""
    cur_untrusted = False
    for raw_ln in raw_txt.splitlines():
        s = raw_ln.strip()
        if s.startswith("["):
            if cur_proj and not cur_untrusted:
                out_fb.append(cur_proj)
            cur_proj = ""
            cur_untrusted = False
            m_hdr = _TOML_PROJ_HDR_RE.match(s)
            if m_hdr:
                if m_hdr.group(1) is not None:
                    cur_proj = m_hdr.group(1).replace("\\\\", "\\").replace('\\"', '"')
                else:
                    cur_proj = m_hdr.group(2) or ""
        elif cur_proj:
            m_tr = _TOML_TRUST_LINE_RE.match(s)
            if m_tr and m_tr.group(1).strip().lower() == "untrusted":
                cur_untrusted = True
    if cur_proj and not cur_untrusted:
        out_fb.append(cur_proj)
    return out_fb


_INTERNAL_SYNTH_WS_PREFIXES = ("bridge_p2_ws_", "bridge_v397_ws_", "__opus_", "bridge_auto_init_")


def _collect_codex_workspace_data() -> tuple[set[str], set[str], set[str]]:
    """Return (explicit_codex_ws, inferred_codex_non_temp, inferred_codex_all), mtime-cached (<0.25ms warm, 0ms staleness)."""
    global _CODEX_WS_DISCOVERY_CACHE
    gs_path = _codex_global_state_path()
    cfg_path = _codex_config_toml_path()
    cache_key = (
        str(gs_path),
        str(cfg_path),
        str(CODEX_STATE_DB),
        _CODEX_DB_MUTATION_SEQ,
        _fast_str_stat_sig(str(gs_path)),
        _fast_str_stat_sig(str(cfg_path)),
        _sqlite_db_sig(CODEX_STATE_DB),
    )
    snap = _CODEX_WS_DISCOVERY_CACHE
    if snap is not None and snap[0] == cache_key:
        return snap[1], snap[2], snap[3]

    raw_explicit: list[str] = []
    if gs_path.exists():
        try:
            gs = json.loads(gs_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            gs = {}
        if isinstance(gs, dict):
            lp = gs.get("local-projects")
            if isinstance(lp, dict):
                for k, v in lp.items():
                    if isinstance(v, dict):
                        rpaths = v.get("rootPaths")
                        if isinstance(rpaths, list) and rpaths:
                            if isinstance(rpaths[0], str) and rpaths[0].strip():
                                raw_explicit.append(rpaths[0])
                        elif isinstance(v.get("path"), str) and v["path"].strip():
                            raw_explicit.append(v["path"])
                        elif os.path.isabs(str(k)):
                            raw_explicit.append(str(k))
            elif isinstance(lp, list):
                for item in lp:
                    if isinstance(item, str) and item.strip():
                        raw_explicit.append(item)
                    elif isinstance(item, dict):
                        rpaths = item.get("rootPaths")
                        if isinstance(rpaths, list) and rpaths and isinstance(rpaths[0], str) and rpaths[0].strip():
                            raw_explicit.append(rpaths[0])
                        elif isinstance(item.get("path"), str) and item["path"].strip():
                            raw_explicit.append(item["path"])
            for k, v in gs.items():
                if k in ("active-workspace-roots", "electron-saved-workspace-roots") or k.startswith(
                    ("electron-owner-value:active-workspace-roots:", "electron-owner-value:electron-saved-workspace-roots:")
                ):
                    if isinstance(v, list):
                        for rp in v:
                            if isinstance(rp, str) and rp.strip():
                                raw_explicit.append(rp)

    raw_explicit.extend(_parse_codex_config_projects(cfg_path))

    explicit_ws: set[str] = set()
    for raw_p in raw_explicit:
        p_clean = strip_win_extended_prefix(raw_p)
        if not p_clean or not os.path.isdir(p_clean):
            continue
        wn = normalize_path(p_clean)
        if wn and not _is_codex_ephemeral_auto_dir(wn):
            explicit_ws.add(wn)

    fork_child_ids: set[str] = set()
    if BRIDGE_DB.exists():
        con_b = open_ro_sqlite(BRIDGE_DB)
        if con_b is not None:
            try:
                fork_child_ids = {
                    str(r[0])
                    for r in con_b.execute(
                        "SELECT session_id FROM source_versions WHERE source_client = 'codex_fork_child'"
                    ).fetchall()
                }
            except Exception:
                pass
            finally:
                con_b.close()

    inferred_non_temp: set[str] = set()
    inferred_all: set[str] = set()
    for tid, wn, d in _load_codex_threads_bundle()[2]:
        if not tid or tid in fork_child_ids or not wn or _is_codex_ephemeral_auto_dir(wn):
            continue
        if Path(wn).name.lower().startswith(_INTERNAL_SYNTH_WS_PREFIXES):
            continue
        p_clean = strip_win_extended_prefix(d.get("cwd") or "")
        if not p_clean or not os.path.isdir(p_clean):
            continue
        inferred_all.add(wn)
        if not _is_temp_or_scratch_dir(wn):
            inferred_non_temp.add(wn)

    _CODEX_WS_DISCOVERY_CACHE = (cache_key, explicit_ws, inferred_non_temp, inferred_all)
    return explicit_ws, inferred_non_temp, inferred_all


def resolve_owning_agy_workspace(item_path: str | None) -> str:
    """Return the deepest (longest-path) Antigravity workspace W that equals or is an ancestor of item_path."""
    ni = normalize_path(item_path)
    if not ni:
        return ""
    best = ""
    for ws in discover_agy_workspaces():
        if match_workspace(ni, ws, mode="subtree") and len(ws) > len(best):
            best = ws
    return best


def _get_nested_child_workspaces(target_cwd: str) -> list[str]:
    """Return normalized paths of other known Antigravity projects strictly nested inside target_cwd."""
    nt = normalize_path(target_cwd)
    if not nt:
        return []
    pref_t = nt if nt.endswith(os.sep) else nt + os.sep
    return sorted(
        ws for ws in discover_agy_workspaces()
        if ws and ws != nt and ws.startswith(pref_t)
    )


def _codex_thread_belongs_to_agy_ws(
    crow: dict[str, Any],
    ws_clean: str,
    all_codex_rows: list[dict[str, Any]] | None = None,
) -> bool:
    """Return True if `crow`'s effective `cwd` belongs to `ws_clean` (not moved out to Chats, another Agy ws, or a standalone unshared Codex project)."""
    _ = all_codex_rows
    eff_cwd = strip_win_extended_prefix(str(crow.get("cwd") or ""))
    target_norm = normalize_path(ws_clean)
    if not eff_cwd or not target_norm:
        return False
    if not match_workspace(eff_cwd, ws_clean, mode="subtree"):
        return False
    nc = normalize_path(eff_cwd)
    nested_roots = _get_nested_child_workspaces(ws_clean)
    nested_prefixes = [r if r.endswith(os.sep) else r + os.sep for r in nested_roots]
    if any(nc == nr or nc.startswith(np) for nr, np in zip(nested_roots, nested_prefixes)):
        return False
    if nc != target_norm and nc in _collect_codex_workspace_data()[0] and nc not in discover_agy_workspaces():
        return False
    return True


def list_codex_threads_data(
    cwd: str | None = None,
    query: str | None = None,
    include_archived: bool = False,
    include_subagents: bool = False,
    source_filter: str = "interactive",
    match_mode: str = "subtree",
    always_include_ids: set[str] | None = None,
    limit: int = 25,
    preloaded_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    rows = preloaded_rows if preloaded_rows is not None else _load_codex_threads_snapshot()
    if not rows and not CODEX_STATE_DB.exists():
        return {
            "count": 0,
            "total_matching": 0,
            "active_count": 0,
            "archived_count": 0,
            "excluded_subagents_count": 0,
            "excluded_invalid_count": 0,
            "threads": [],
        }
    if True:
        subagent_counts: dict[str, int] = {}
        parsed_rows: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        for r in rows:
            d = r if isinstance(r, dict) else dict(r)
            sub_info = parse_subagent_info(d)
            if sub_info and sub_info.get("parent_thread_id"):
                pid = sub_info["parent_thread_id"]
                subagent_counts[pid] = subagent_counts.get(pid, 0) + 1
            parsed_rows.append((d, sub_info))

        q_low = (query or "").strip().lower()
        src_filter = (source_filter or "interactive").strip().lower()
        pinned_ids = always_include_ids or set()
        target_norm = normalize_path(cwd) if cwd else ""
        nested_roots = _get_nested_child_workspaces(cwd) if (cwd and match_mode == "subtree") else []
        nested_prefixes = [r if r.endswith(os.sep) else r + os.sep for r in nested_roots]

        # When filtering interactive sessions on a parent workspace folder that directly owns
        # interactive threads, exclude threads belonging to nested child project subdirectories.
        has_exact_root_interactive = False
        if cwd and match_mode == "subtree" and src_filter == "interactive":
            for d, sub_info in parsed_rows:
                if sub_info is None and not d.get("archived") and classify_source_kind(d, None) == "interactive":
                    if normalize_path(d.get("cwd") or "") == target_norm:
                        has_exact_root_interactive = True
                        break

        excluded_subagents_count = 0
        excluded_invalid_count = 0
        matched_before_archive: list[dict[str, Any]] = []

        for d, sub_info in parsed_rows:
            clean_cwd = strip_win_extended_prefix(d.get("cwd") or "")
            if cwd:
                if not match_workspace(clean_cwd, cwd, mode=match_mode):
                    continue
                if match_mode == "subtree":
                    nc = normalize_path(clean_cwd)
                    if any(nc == nr or nc.startswith(np) for nr, np in zip(nested_roots, nested_prefixes)):
                        continue
                    if src_filter == "interactive" and nc != target_norm:
                        if has_exact_root_interactive:
                            continue
                        if nc in _collect_codex_workspace_data()[0] and nc not in discover_agy_workspaces():
                            continue

            if sub_info is not None and not include_subagents:
                excluded_subagents_count += 1
                continue

            source_kind = classify_source_kind(d, sub_info)
            is_pinned = d["id"] in pinned_ids
            if src_filter == "interactive":
                if source_kind != "interactive" and not is_pinned:
                    excluded_invalid_count += 1
                    continue
            elif src_filter == "exec":
                if source_kind != "exec":
                    excluded_invalid_count += 1
                    continue
            elif src_filter == "all":
                pass

            if q_low:
                hay = " ".join(
                    str(d.get(k) or "")
                    for k in ("id", "title", "name", "first_user_message", "preview", "cwd", "model")
                ).lower()
                if q_low not in hay:
                    continue

            raw_preview = d.get("first_user_message") or d.get("preview") or ""
            matched_before_archive.append(
                {
                    "id": d["id"],
                    "title": compact_title(d.get("name") or d.get("title"), raw_preview, max_len=120),
                    "cwd": clean_cwd,
                    "source": d.get("source"),
                    "thread_source": d.get("thread_source"),
                    "originator": d.get("originator"),
                    "source_kind": source_kind,
                    "is_subagent": sub_info is not None,
                    "subagent_parent_id": sub_info["parent_thread_id"] if sub_info else "",
                    "subagent_count": subagent_counts.get(d["id"], 0),
                    "model": d.get("model"),
                    "git_branch": d.get("git_branch"),
                    "created_at": fmt_ts(d.get("created_at")),
                    "updated_at": fmt_ts(d.get("updated_at")),
                    "updated_at_epoch": d.get("updated_at"),
                    "archived": bool(d.get("archived")),
                    "preview": truncate_text(raw_preview.strip(), 220),
                    "rollout_path": strip_win_extended_prefix(d.get("rollout_path") or ""),
                }
            )

        active_count = sum(1 for item in matched_before_archive if not item["archived"])
        archived_count = sum(1 for item in matched_before_archive if item["archived"])

        if not include_archived:
            excluded_invalid_count += archived_count
            filtered = [item for item in matched_before_archive if not item["archived"]]
        else:
            filtered = matched_before_archive

        capped = filtered[: max(1, min(int(limit or 25), 200))]
        return {
            "count": len(capped),
            "total_matching": len(filtered),
            "active_count": active_count,
            "archived_count": archived_count,
            "excluded_subagents_count": excluded_subagents_count,
            "excluded_invalid_count": excluded_invalid_count,
            "threads": capped,
        }


def _extract_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                txt = c.get("text")
                if txt:
                    parts.append(str(txt))
                    continue
                ctype = str(c.get("type") or "").lower()
                if "image" in ctype:
                    img_ref = str(c.get("path") or c.get("file_path") or c.get("image_url") or c.get("url") or "").strip()
                    if img_ref and not img_ref.startswith("data:"):
                        parts.append(f"[Attachment: image ({img_ref})]")
                    else:
                        parts.append("[Attachment: inline image]")
            elif isinstance(c, str) and c:
                parts.append(c)
        return "\n".join(parts).strip()
    return ""


def _parse_file_change_item(item: dict[str, Any]) -> list[tuple[str, str]]:
    """Return list of (kind, path) from FileChange / fileChange item."""
    out: list[tuple[str, str]] = []
    changes = item.get("changes")
    if isinstance(changes, dict):
        for fpath, info in changes.items():
            kind = info.get("type") if isinstance(info, dict) else str(info or "")
            out.append((str(kind or "edit"), strip_win_extended_prefix(str(fpath))))
    elif isinstance(changes, list):
        for ch in changes:
            if isinstance(ch, dict):
                kind = ch.get("kind")
                kname = kind.get("type") if isinstance(kind, dict) else str(kind or "edit")
                fpath = strip_win_extended_prefix(str(ch.get("path") or ""))
                if fpath:
                    out.append((kname, fpath))
    if not out and item.get("stdout"):
        for line in str(item["stdout"]).splitlines():
            m = _PATCH_FILE_LINE_RE.match(line.strip())
            if m:
                out.append(("patch", strip_win_extended_prefix(m.group(1).strip())))
    return out


def _extract_codex_item_structured(
    item_type: str,
    item: dict[str, Any],
    include_commands: bool,
) -> dict[str, Any] | None:
    lt = item_type.lower()
    if lt == "usermessage":
        txt = _extract_text_from_content(item.get("content"))
        return {"kind": "user", "text": txt, "line": f"USER: {txt}"} if (txt and txt != "[]") else None
    if lt == "agentmessage":
        txt = (item.get("text") or "").strip() or _extract_text_from_content(item.get("content"))
        if not txt:
            return None
        phase = str(item.get("phase") or "")
        prefix = f"CODEX ({phase}): " if phase and phase != "final_answer" else "CODEX: "
        return {"kind": "agent", "phase": phase, "text": txt, "line": prefix + txt}
    if lt == "plan":
        txt = (item.get("text") or "").strip()
        return {"kind": "plan", "text": txt, "line": f"PLAN:\n{txt}"} if txt else None
    if lt == "filechange":
        pairs = _parse_file_change_item(item)
        if not pairs:
            return None
        formatted = ", ".join(f"{k}:{p}" for k, p in pairs)
        return {
            "kind": "file_change",
            "files": [p for _, p in pairs],
            "pairs": pairs,
            "line": f"FILE_CHANGES: {formatted}",
        }
    if lt == "commandexecution" and include_commands:
        raw_cmd = item.get("command")
        cmd = " ".join(str(x) for x in raw_cmd) if isinstance(raw_cmd, list) else str(raw_cmd or "").strip()
        code = item.get("exit_code") if "exit_code" in item else item.get("exitCode")
        out = str(
            item.get("aggregated_output")
            if "aggregated_output" in item
            else item.get("aggregatedOutput") or ""
        ).strip()
        if len(out) > 400:
            out = out[:400] + "..."
        line = f"CMD (exit={code}): {cmd}" + (f"\n  output: {out}" if out else "")
        return {"kind": "command", "line": line}
    return None


_ROLLOUT_SEGMENTS_MEM_CACHE: dict[str, tuple[int, str, list[Path]]] = {}
_SEGMENT_EVENTS_MEM_CACHE: dict[tuple[str, int, int, bool], list[dict[str, Any]]] = {}


def _file_stat_sig(path: Path) -> str:
    try:
        st = path.stat()
        return f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return ""


def _dir_mtime_ns(path: Path) -> int:
    try:
        return int(path.stat().st_mtime_ns)
    except OSError:
        return 0


def is_codex_thread_writer_locked(thread_id: str) -> bool:
    """Detect in <1 ms whether Codex Desktop/CLI currently holds the active writer lock for thread_id."""
    tid = (thread_id or "").strip()
    if not tid:
        return False
    lock_path = CODEX_DIR / "thread-writer-locks" / f"{tid}.lock"
    if not lock_path.exists():
        return False
    fd = -1
    try:
        fd = os.open(str(lock_path), os.O_RDWR)
        if _try_lock_fd_nonblocking(fd):
            _unlock_fd(fd)
            return False
        return True
    except OSError:
        return False
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _get_codex_rollout_turn_state(thread_id: str, rollout_file: Path | None) -> dict[str, Any]:
    """Inspect rollout_file tail and writer lock to determine whether a Codex turn is actively running."""
    tid = (thread_id or "").strip()
    locked = is_codex_thread_writer_locked(tid) if tid else False
    out: dict[str, Any] = {
        "in_progress": False,
        "turn_id": "",
        "last_event": "",
        "last_turn_start_offset": -1,
        "writer_locked": locked,
    }
    if not rollout_file or not rollout_file.exists():
        return out
    try:
        st = rollout_file.stat()
        size = int(st.st_size)
        base_off = max(0, size - 131072)
        with rollout_file.open("rb") as f:
            if base_off > 0:
                f.seek(base_off)
            tail_bytes = f.read()
        cur_off = base_off
        last_ev = ""
        last_tid = ""
        last_start_off = -1
        for raw_b in tail_bytes.splitlines(keepends=True):
            line_off = cur_off
            cur_off += len(raw_b)
            if (
                b'"task_started"' not in raw_b
                and b'"task_complete"' not in raw_b
                and b'"turn_aborted"' not in raw_b
                and b'"task_aborted"' not in raw_b
            ):
                continue
            try:
                obj = json.loads(raw_b.decode("utf-8", errors="replace"))
            except Exception:
                continue
            if obj.get("type") == "event_msg":
                pay = obj.get("payload") or {}
                pt = str(pay.get("type") or "")
                if pt == "task_started":
                    last_ev = pt
                    last_tid = str(pay.get("turn_id") or "")
                    last_start_off = line_off
                elif pt in ("task_complete", "turn_aborted", "task_aborted"):
                    last_ev = pt
                    last_tid = str(pay.get("turn_id") or last_tid)
        # While writer-locked, silent `ultra` reasoning can pause disk flushes for >120s; do not apply a 120s mtime cutoff.
        is_recent = locked or (time.time() - st.st_mtime <= 1800.0)
        out["last_event"] = last_ev
        out["turn_id"] = last_tid
        out["last_turn_start_offset"] = last_start_off
        out["in_progress"] = bool(last_ev == "task_started" and is_recent)
        return out
    except Exception:
        return out


def _is_codex_thread_turn_in_progress(thread_id: str, rollout_file: Path | None) -> bool:
    """Return True if rollout_file shows an active mid-stream Codex turn (task_started without completion)."""
    return bool(_get_codex_rollout_turn_state(thread_id, rollout_file).get("in_progress"))


def _is_codex_thread_turn_active_anywhere(
    thread_id: str,
    bridge_con: sqlite3.Connection | None = None,
) -> bool:
    """Return True if thread_history_1.sqlite or the latest rollout JSONL indicates an in-progress Codex turn."""
    tid = (thread_id or "").strip()
    if not tid:
        return False
    con_h = open_ro_sqlite(CODEX_HISTORY_DB)
    if con_h is not None:
        try:
            row = con_h.execute(
                "SELECT 1 FROM thread_turns WHERE thread_id = ? AND status = 'inProgress' LIMIT 1",
                (tid,),
            ).fetchone()
            if row is not None:
                return True
        except Exception:
            pass
        finally:
            con_h.close()
    segs = [s for s in _list_rollout_segments(tid, bridge_con=bridge_con) if s.suffix == ".jsonl" and s.exists()]
    if segs and _is_codex_thread_turn_in_progress(tid, segs[-1]):
        return True
    return False


def _list_rollout_segments(
    thread_id: str,
    fallback_rollout_path: str = "",
    bridge_con: sqlite3.Connection | None = None,
) -> list[Path]:
    """List all chronological rollout files (.jsonl and .jsonl.zst) with parent-dir mtime & SQLite caching."""
    tid = (thread_id or "").strip()
    clean_fb = strip_win_extended_prefix(fallback_rollout_path)
    fb_path = Path(clean_fb) if clean_fb else None
    sessions_dir = CODEX_DIR / "sessions"

    def _cache_valid(cached_paths: list[Path], cached_dir_sig: str) -> bool:
        if not cached_paths:
            return False
        if fb_path is not None and fb_path.exists():
            if not any(str(p).lower() == str(fb_path).lower() for p in cached_paths):
                return False
        if not all(p.exists() for p in cached_paths):
            return False
        cur_sig = "|".join(
            str(_dir_mtime_ns(Path(d)))
            for d in sorted({str(sessions_dir), *(str(p.parent) for p in cached_paths)})
        )
        return cur_sig == cached_dir_sig

    mem_hit = _ROLLOUT_SEGMENTS_MEM_CACHE.get(tid) if tid else None
    if mem_hit is not None:
        _, mem_sig, mem_paths = mem_hit
        if _cache_valid(mem_paths, mem_sig):
            return list(mem_paths)

    if tid and bridge_con is not None:
        try:
            row = bridge_con.execute(
                "SELECT source_marker FROM source_versions WHERE source_client = 'rollout_segs' AND session_id = ?",
                (tid,),
            ).fetchone()
            if row and row["source_marker"]:
                payload = json.loads(row["source_marker"])
                db_paths = [Path(p) for p in (payload.get("paths") or [])]
                db_sig = str(payload.get("dir_sig") or "")
                if _cache_valid(db_paths, db_sig):
                    _ROLLOUT_SEGMENTS_MEM_CACHE[tid] = (now_ts(), db_sig, db_paths)
                    return list(db_paths)
        except Exception:
            pass

    found: dict[str, Path] = {}
    if tid and (fb_path is None or not fb_path.exists()):
        con_s5 = open_ro_sqlite(CODEX_STATE_DB)
        if con_s5 is not None:
            try:
                r_s5 = con_s5.execute("SELECT rollout_path FROM threads WHERE id = ?", (tid,)).fetchone()
                if r_s5 and r_s5["rollout_path"]:
                    fb_cand = Path(strip_win_extended_prefix(str(r_s5["rollout_path"])))
                    if fb_cand.exists():
                        fb_path = fb_cand
            except Exception:
                pass
            finally:
                con_s5.close()
    if tid and fb_path is not None and fb_path.exists() and fb_path.parent.name.lower() == "archived_sessions":
        found[str(fb_path).lower()] = fb_path
        for ext in ("*.jsonl", "*.jsonl.zst"):
            for p in fb_path.parent.glob(f"*{tid}{ext}"):
                clean_p = Path(strip_win_extended_prefix(str(p)))
                found[str(clean_p).lower()] = clean_p
        if sessions_dir.exists():
            for ext in ("*.jsonl", "*.jsonl.zst"):
                for raw in glob.glob(str(sessions_dir / "**" / f"*{tid}{ext}"), recursive=True):
                    p = Path(strip_win_extended_prefix(raw))
                    found[str(p).lower()] = p
    elif tid and sessions_dir.exists():
        for ext in ("*.jsonl", "*.jsonl.zst"):
            for raw in glob.glob(str(sessions_dir / "**" / f"*{tid}{ext}"), recursive=True):
                p = Path(strip_win_extended_prefix(raw))
                found[str(p).lower()] = p
    if tid and not found and (CODEX_DIR / "archived_sessions").exists():
        arch_d = CODEX_DIR / "archived_sessions"
        for ext in ("*.jsonl", "*.jsonl.zst"):
            for p in arch_d.glob(f"*{tid}{ext}"):
                clean_p = Path(strip_win_extended_prefix(str(p)))
                found[str(clean_p).lower()] = clean_p
    if not found and fb_path is not None and fb_path.exists():
        found[str(fb_path).lower()] = fb_path
    result = sorted(found.values(), key=lambda x: x.name)

    if tid and result:
        dir_sig = "|".join(
            str(_dir_mtime_ns(Path(d)))
            for d in sorted({str(sessions_dir), *(str(p.parent) for p in result)})
        )
        _ROLLOUT_SEGMENTS_MEM_CACHE[tid] = (now_ts(), dir_sig, result)
        if bridge_con is not None:
            try:
                marker_json = json.dumps(
                    {"dir_sig": dir_sig, "paths": [str(p) for p in result]},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                bridge_con.execute(
                    """
                    INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                    VALUES ('rollout_segs', ?, ?, ?, ?)
                    ON CONFLICT(source_client, session_id) DO UPDATE SET
                        source_marker = excluded.source_marker,
                        total_turns = excluded.total_turns,
                        updated_at = excluded.updated_at
                    """,
                    (tid, marker_json, len(result), now_ts()),
                )
                bridge_con.commit()
            except Exception:
                pass

    return result


def _count_rollout_segments(
    thread_id: str,
    fallback_rollout_path: str = "",
    bridge_con: sqlite3.Connection | None = None,
) -> int:
    if not thread_id:
        return 0
    return len(_list_rollout_segments(thread_id, fallback_rollout_path, bridge_con=bridge_con))


def _open_rollout_text(seg_path: Path):
    if seg_path.suffix == ".zst":
        if zstd is None:
            raise RuntimeError(f"zstd module unavailable for compressed rollout: {seg_path}")
        return zstd.open(seg_path, "rt", encoding="utf-8", errors="replace")
    return seg_path.open("r", encoding="utf-8", errors="replace")


def _parse_rollout_segment_lines(lines_iter: Any, seg_label: str) -> list[dict[str, Any]]:
    """Parse relevant event_msg and session_meta.history_base records from a rollout segment stream."""
    events: list[dict[str, Any]] = []
    cur_byte_off = 0
    for raw in lines_iter:
        line_off = cur_byte_off
        cur_byte_off += len(raw.encode("utf-8", errors="replace")) + (0 if raw.endswith("\n") else 1)
        if (
            '"item_completed"' not in raw
            and '"task_complete"' not in raw
            and '"user_message"' not in raw
            and '"agent_message"' not in raw
            and '"history_base"' not in raw
            and '"turn_aborted"' not in raw
            and '"task_aborted"' not in raw
        ):
            continue
        raw_s = raw.strip()
        if not raw_s:
            continue
        try:
            obj = json.loads(raw_s)
        except Exception:
            continue
        rec_type = obj.get("type")
        pay = obj.get("payload")
        if not isinstance(pay, dict):
            continue
        ev_ts = int(_iso_to_epoch(str(obj.get("timestamp") or "")))
        ro_ord = int(obj["ordinal"]) if isinstance(obj.get("ordinal"), int) else None
        if rec_type == "session_meta":
            hb = pay.get("history_base")
            if isinstance(hb, dict) and isinstance(hb.get("end_ordinal_exclusive"), int):
                end_ord = int(hb["end_ordinal_exclusive"])
                ev_hb: dict[str, Any] = {
                    "pt": "history_base",
                    "seg": seg_label,
                    "hb_tid": str(hb.get("thread_id") or ""),
                    "end_ord": end_ord,
                    "end_bytes": int(hb.get("end_byte_offset") or 0),
                }
                if pay.get("forked_from_id"):
                    ev_hb["forked_from_id"] = str(pay.get("forked_from_id") or "")
                if ev_ts > 0:
                    ev_hb["ts"] = ev_ts
                ev_hb["ro_ord"] = ro_ord if ro_ord is not None else end_ord
                events.append(ev_hb)
            continue
        if rec_type != "event_msg":
            continue
        pt = pay.get("type")
        if pt == "item_completed":
            tid = str(pay.get("turn_id") or "turn_0")
            it = pay.get("item")
            if not isinstance(it, dict):
                continue
            parsed = _extract_codex_item_structured(str(it.get("type") or ""), it, include_commands=True)
            if not parsed:
                continue
            ev: dict[str, Any] = {
                "pt": "item",
                "tid": tid,
                "seg": seg_label,
                "kind": parsed["kind"],
                "line": parsed.get("line") or "",
                "byte_off": line_off,
            }
            if ro_ord is not None:
                ev["ro_ord"] = ro_ord
            if ev_ts > 0:
                ev["ts"] = ev_ts
            if "text" in parsed:
                ev["text"] = parsed["text"]
            if "phase" in parsed:
                ev["phase"] = parsed["phase"]
            if "pairs" in parsed:
                ev["pairs"] = parsed["pairs"]
            events.append(ev)
        elif pt == "task_complete":
            tid = str(pay.get("turn_id") or "turn_0")
            msg = (pay.get("last_agent_message") or "").strip()
            comp_ts = int(pay.get("completed_at") or pay.get("started_at") or ev_ts or 0)
            if msg:
                ev_tc: dict[str, Any] = {"pt": "task_complete", "tid": tid, "seg": seg_label, "msg": msg, "byte_off": line_off}
                if ro_ord is not None:
                    ev_tc["ro_ord"] = ro_ord
                if comp_ts > 0:
                    ev_tc["ts"] = comp_ts
                events.append(ev_tc)
        elif pt == "user_message" and pay.get("message"):
            tid = str(pay.get("turn_id") or "turn_legacy")
            txt = str(pay["message"]).strip()
            if txt and txt != "[]":
                ev_um: dict[str, Any] = {"pt": "user_message", "tid": tid, "seg": seg_label, "text": txt, "byte_off": line_off}
                if ro_ord is not None:
                    ev_um["ro_ord"] = ro_ord
                if ev_ts > 0:
                    ev_um["ts"] = ev_ts
                events.append(ev_um)
        elif pt == "agent_message" and pay.get("message"):
            tid = str(pay.get("turn_id") or "turn_legacy")
            txt = str(pay["message"]).strip()
            if txt:
                ev_am: dict[str, Any] = {"pt": "agent_message", "tid": tid, "seg": seg_label, "text": txt, "byte_off": line_off}
                if ro_ord is not None:
                    ev_am["ro_ord"] = ro_ord
                if ev_ts > 0:
                    ev_am["ts"] = ev_ts
                events.append(ev_am)
        elif pt in ("turn_aborted", "task_aborted"):
            tid = str(pay.get("turn_id") or "turn_0")
            ev_ab: dict[str, Any] = {"pt": "turn_aborted", "tid": tid, "seg": seg_label, "byte_off": line_off}
            if ro_ord is not None:
                ev_ab["ro_ord"] = ro_ord
            if ev_ts > 0:
                ev_ab["ts"] = ev_ts
            events.append(ev_ab)
    return events


def _split_segment_events(events: list[dict[str, Any]], start_ord: int = 0) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split events into core non-command events and command events while preserving chronological order tags."""
    core: list[dict[str, Any]] = []
    cmds: list[dict[str, Any]] = []
    for idx, ev in enumerate(events):
        if "ord" not in ev:
            ev = {**ev, "ord": start_ord + idx}
        if ev.get("pt") == "item" and ev.get("kind") == "command":
            cmds.append(ev)
        else:
            core.append(ev)
    return core, cmds


def _get_segment_events_cached(
    seg: Path,
    thread_id: str,
    bridge_con: sqlite3.Connection | None = None,
    include_commands: bool = False,
) -> list[dict[str, Any]]:
    """Load parsed rollout segment events using split core/command SQLite & memory caching."""
    try:
        st = seg.stat()
    except OSError:
        return []
    mtime_ns = int(st.st_mtime_ns)
    file_size = int(st.st_size)
    inc_cmd = bool(include_commands)
    mem_key = (str(seg), mtime_ns, file_size, inc_cmd)
    mem_hit = _SEGMENT_EVENTS_MEM_CACHE.get(mem_key)
    if mem_hit is not None:
        return mem_hit

    seg_label = seg.name.replace("rollout-", "")[:19]
    cached_core: list[dict[str, Any]] | None = None
    cached_cmds: list[dict[str, Any]] | None = None
    cached_size = -1

    own_con = False
    con = bridge_con
    if con is None:
        try:
            con = init_bridge_db()
            own_con = True
        except Exception:
            con = None

    def _merge_and_cache(
        c_events: list[dict[str, Any]],
        cmd_events: list[dict[str, Any]],
        parsed_off: int,
    ) -> list[dict[str, Any]]:
        _SEGMENT_EVENTS_MEM_CACHE[(str(seg), mtime_ns, parsed_off, False)] = c_events
        _SEGMENT_EVENTS_MEM_CACHE[(str(seg), mtime_ns, file_size, False)] = c_events
        if inc_cmd:
            merged = (
                sorted(c_events + cmd_events, key=lambda x: int(x.get("ord", 0)))
                if cmd_events
                else c_events
            )
            _SEGMENT_EVENTS_MEM_CACHE[(str(seg), mtime_ns, parsed_off, True)] = merged
            _SEGMENT_EVENTS_MEM_CACHE[(str(seg), mtime_ns, file_size, True)] = merged
            return merged
        return c_events

    try:
        if con is not None and thread_id:
            try:
                crow = con.execute(
                    "SELECT mtime_ns, file_size, has_split_commands, events_json "
                    "FROM rollout_segment_cache WHERE thread_id = ? AND segment_name = ?",
                    (thread_id, seg.name),
                ).fetchone()
                if crow:
                    c_mtime = int(crow["mtime_ns"] or 0)
                    c_size = int(crow["file_size"] or 0)
                    has_split = int(crow["has_split_commands"] or 0)
                    if c_mtime == mtime_ns and c_size == file_size:
                        if has_split == 1:
                            c_events = json.loads(crow["events_json"] or "[]")
                            if not inc_cmd:
                                _SEGMENT_EVENTS_MEM_CACHE[mem_key] = c_events
                                return c_events
                            cmd_row = con.execute(
                                "SELECT commands_json FROM rollout_segment_cache WHERE thread_id = ? AND segment_name = ?",
                                (thread_id, seg.name),
                            ).fetchone()
                            cmd_events = json.loads((cmd_row["commands_json"] if cmd_row else "[]") or "[]")
                            return _merge_and_cache(c_events, cmd_events, file_size)
                        # One-time upgrade of unsplit v2.9.0 cache row
                        raw_events = json.loads(crow["events_json"] or "[]")
                        c_events, cmd_events = _split_segment_events(raw_events)
                        con.execute(
                            "UPDATE rollout_segment_cache SET events_json=?, commands_json=?, has_split_commands=1, updated_at=? "
                            "WHERE thread_id=? AND segment_name=?",
                            (
                                json.dumps(c_events, ensure_ascii=False, separators=(",", ":")),
                                json.dumps(cmd_events, ensure_ascii=False, separators=(",", ":")),
                                now_ts(),
                                thread_id,
                                seg.name,
                            ),
                        )
                        con.commit()
                        return _merge_and_cache(c_events, cmd_events, file_size)

                    if seg.suffix == ".jsonl" and 0 < c_size < file_size:
                        if has_split == 1:
                            cached_core = json.loads(crow["events_json"] or "[]")
                            cmd_row = con.execute(
                                "SELECT commands_json FROM rollout_segment_cache WHERE thread_id = ? AND segment_name = ?",
                                (thread_id, seg.name),
                            ).fetchone()
                            cached_cmds = json.loads((cmd_row["commands_json"] if cmd_row else "[]") or "[]")
                        else:
                            raw_events = json.loads(crow["events_json"] or "[]")
                            cached_core, cached_cmds = _split_segment_events(raw_events)
                        cached_size = c_size
            except Exception as exc:
                log_err(f"Warning: cache read failed for {seg.name}: {exc}")

        parsed_offset = file_size
        if cached_core is not None and cached_cmds is not None and seg.suffix == ".jsonl" and 0 < cached_size < file_size:
            with seg.open("rb") as bf:
                bf.seek(cached_size)
                tail_bytes = bf.read()
            last_nl = tail_bytes.rfind(b"\n")
            if last_nl >= 0:
                complete_bytes = tail_bytes[: last_nl + 1]
                parsed_offset = cached_size + len(complete_bytes)
                tail_text = complete_bytes.decode("utf-8", errors="replace")
                new_raw = _parse_rollout_segment_lines(tail_text.splitlines(), seg_label)
                start_ord = len(cached_core) + len(cached_cmds) + 1
                new_core, new_cmds = _split_segment_events(new_raw, start_ord=start_ord)
                core_events = cached_core + new_core
                cmd_events = cached_cmds + new_cmds
            else:
                core_events = cached_core
                cmd_events = cached_cmds
                parsed_offset = cached_size
        else:
            if seg.suffix == ".jsonl":
                raw_bytes = seg.read_bytes()
                last_nl = raw_bytes.rfind(b"\n")
                if last_nl >= 0 and last_nl + 1 < len(raw_bytes):
                    parsed_offset = last_nl + 1
                    raw_text = raw_bytes[:parsed_offset].decode("utf-8", errors="replace")
                else:
                    parsed_offset = len(raw_bytes)
                    raw_text = raw_bytes.decode("utf-8", errors="replace")
                raw_events = _parse_rollout_segment_lines(raw_text.splitlines(), seg_label)
            else:
                with _open_rollout_text(seg) as f:
                    raw_events = _parse_rollout_segment_lines(f, seg_label)
            core_events, cmd_events = _split_segment_events(raw_events, start_ord=0)

        if con is not None and thread_id:
            try:
                con.execute(
                    """
                    INSERT INTO rollout_segment_cache (
                        thread_id, segment_name, segment_path, mtime_ns, file_size,
                        events_json, commands_json, has_split_commands, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(thread_id, segment_name) DO UPDATE SET
                        segment_path = excluded.segment_path,
                        mtime_ns = excluded.mtime_ns,
                        file_size = excluded.file_size,
                        events_json = excluded.events_json,
                        commands_json = excluded.commands_json,
                        has_split_commands = 1,
                        updated_at = excluded.updated_at
                    """,
                    (
                        thread_id,
                        seg.name,
                        str(seg),
                        mtime_ns,
                        parsed_offset,
                        json.dumps(core_events, ensure_ascii=False, separators=(",", ":")),
                        json.dumps(cmd_events, ensure_ascii=False, separators=(",", ":")),
                        now_ts(),
                    ),
                )
                con.commit()
            except Exception as exc:
                log_err(f"Warning: cache write failed for {seg.name}: {exc}")

        return _merge_and_cache(core_events, cmd_events, parsed_offset)
    finally:
        if own_con and con is not None:
            con.close()


def _slice_and_filter_turns(
    all_turns: list[dict[str, Any]],
    last_n_turns: int,
    turn_start: int | None,
    turn_end: int | None,
    query: str | None,
) -> list[dict[str, Any]]:
    """Filter turns by substring query and slice either by turn range or last_n_turns."""
    q_low = (query or "").strip().lower()
    matched = all_turns
    if q_low:
        matched = [
            t for t in all_turns if q_low in "\n".join(t.get("entries") or []).lower()
        ]
    if turn_start is not None or turn_end is not None:
        lo = int(turn_start) if turn_start is not None else 1
        hi = int(turn_end) if turn_end is not None else len(all_turns) + 1
        return [t for t in matched if lo <= int(t["index"]) <= hi]
    if last_n_turns > 0:
        return matched[-last_n_turns:]
    return matched


_SEG_HDR_META_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_SEG_BRANCH_SUFFIX_RE = re.compile(r"([0-9a-fA-F]{8}-[0-9a-fA-F-]{27})_([0-9a-fA-F]{8}-[0-9a-fA-F-]{27})$")


def _read_rollout_segment_header_meta(seg: Path) -> dict[str, Any]:
    """Read line-1 `session_meta` header fields (`id`, `forked_from_id`, `history_base`) with mtime+size caching."""
    try:
        st = seg.stat()
    except OSError:
        return {}
    ck = (str(seg), int(st.st_mtime_ns), int(st.st_size))
    hit = _SEG_HDR_META_CACHE.get(ck)
    if hit is not None:
        return hit
    meta_out: dict[str, Any] = {}
    try:
        with _open_rollout_text(seg) as f:
            line1 = f.readline().strip()
        if line1 and line1.startswith("{"):
            obj = json.loads(line1)
            if isinstance(obj, dict) and obj.get("type") == "session_meta":
                pay = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                hb = pay.get("history_base") if isinstance(pay.get("history_base"), dict) else None
                meta_out = {
                    "payload_id": str(pay.get("id") or "").strip(),
                    "forked_from_id": str(pay.get("forked_from_id") or "").strip(),
                    "hb_tid": str(hb.get("thread_id") or "").strip() if hb else "",
                    "hb_end_ord": int(hb["end_ordinal_exclusive"]) if (hb and isinstance(hb.get("end_ordinal_exclusive"), int)) else None,
                    "hb_end_bytes": int(hb.get("end_byte_offset") or 0) if hb else 0,
                    "ro_ord": int(obj["ordinal"]) if isinstance(obj.get("ordinal"), int) else None,
                    "timestamp_epoch": int(_iso_to_epoch(str(obj.get("timestamp") or ""))),
                }
    except Exception:
        meta_out = {}
    if len(_SEG_HDR_META_CACHE) > 4096:
        _SEG_HDR_META_CACHE.clear()
    _SEG_HDR_META_CACHE[ck] = meta_out
    return meta_out


def _extract_seg_branch_id_v41(sp: Path, payload_id: str = "", owner_tid: str = "") -> str:
    nm = sp.name
    if nm.endswith(".jsonl.zst"):
        nm = nm[:-10]
    elif nm.endswith(".jsonl"):
        nm = nm[:-6]
    for cand_root in (payload_id, owner_tid):
        cr = (cand_root or "").strip()
        if cr and cr in nm:
            tail = nm.split(cr, 1)[1]
            if tail.startswith("_") and len(tail) > 1:
                return tail[1:]
            return cr
    m_sfx = _SEG_BRANCH_SUFFIX_RE.search(nm)
    if m_sfx:
        return m_sfx.group(2)
    return (payload_id or owner_tid or nm).strip()


def _parse_rollout_jsonl(
    rollout_path: str,
    thread_id: str,
    last_n_turns: int = 20,
    include_commands: bool = False,
    include_commentary: bool = False,
    turn_start: int | None = None,
    turn_end: int | None = None,
    query: str | None = None,
    bridge_con: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    own_segments = _list_rollout_segments(thread_id, rollout_path, bridge_con=bridge_con)
    segments_count = len(own_segments)
    if not own_segments:
        return {
            "turns": [],
            "total_turns_count": 0,
            "user_prompts": [],
            "final_messages": [],
            "file_changes": [],
            "rollout_segments_count": 0,
            "source_used": "none",
        }

    turn_order: list[str] = []
    turn_segment: dict[str, str] = {}
    turn_user_msgs: dict[str, list[str]] = {}
    turn_plans: dict[str, list[str]] = {}
    turn_file_changes: dict[str, list[str]] = {}
    turn_commands: dict[str, list[str]] = {}
    turn_commentary: dict[str, list[str]] = {}
    turn_final_answer: dict[str, str] = {}
    turn_task_complete: dict[str, str] = {}
    turn_last_agent: dict[str, str] = {}
    turn_ts_epoch: dict[str, int] = {}
    user_prompts: list[str] = []
    file_changes_seen: dict[str, str] = {}
    parsed_own_seg_names: list[str] = []

    def ensure_turn(tid: str, seg_label: str) -> None:
        if tid not in turn_segment:
            turn_segment[tid] = seg_label
            turn_user_msgs[tid] = []
            turn_plans[tid] = []
            turn_file_changes[tid] = []
            turn_commands[tid] = []
            turn_commentary[tid] = []
            turn_order.append(tid)

    # Entry tuple: (seg_path, branch_id, events, hb_ev, hdr_meta, seg_owner_tid, is_own_seg)
    seg_events_list: list[tuple[Path, str, list[dict[str, Any]], dict[str, Any] | None, dict[str, Any], str, bool]] = []
    seg_by_branch_id: dict[str, int] = {}
    loaded_seg_paths: set[str] = set()
    anc_queue: list[str] = []

    def _load_one_seg(seg: Path, cache_tid: str, is_own: bool) -> None:
        p_key = str(seg).lower()
        if p_key in loaded_seg_paths:
            return
        loaded_seg_paths.add(p_key)
        hdr = _read_rollout_segment_header_meta(seg)
        eff_owner = str(hdr.get("payload_id") or cache_tid or thread_id or "").strip()
        events = _get_segment_events_cached(
            seg,
            eff_owner or cache_tid,
            bridge_con=bridge_con,
            include_commands=include_commands,
        )
        if is_own:
            parsed_own_seg_names.append(seg.name)
        hb_ev = next((e for e in events if e.get("pt") == "history_base"), None)
        if hb_ev is None and hdr.get("hb_end_ord") is not None:
            hb_ev = {
                "pt": "history_base",
                "seg": seg.name.replace("rollout-", "")[:19],
                "hb_tid": str(hdr.get("hb_tid") or ""),
                "end_ord": int(hdr["hb_end_ord"]),
                "end_bytes": int(hdr.get("hb_end_bytes") or 0),
                "ts": int(hdr.get("timestamp_epoch") or 0),
                "ro_ord": int(hdr["ro_ord"]) if hdr.get("ro_ord") is not None else int(hdr["hb_end_ord"]),
            }
            events = [hb_ev, *events]
        b_id = _extract_seg_branch_id_v41(seg, str(hdr.get("payload_id") or ""), eff_owner)
        seg_by_branch_id[b_id] = len(seg_events_list)
        seg_events_list.append((seg, b_id, events, hb_ev, hdr, eff_owner, is_own))
        for cand_anc in (str(hdr.get("forked_from_id") or "").strip(), str(hdr.get("hb_tid") or "").strip()):
            if cand_anc and cand_anc not in seg_by_branch_id:
                anc_queue.append(cand_anc)

    for seg in own_segments:
        try:
            _load_one_seg(seg, thread_id, is_own=True)
        except Exception as exc:
            log_err(f"Warning: failed reading rollout segment {seg}: {exc}")

    # Recursively load cross-thread ancestor root/branch rollout segments (`forked_from_id` / `history_base.thread_id`)
    seen_anc_tids: set[str] = {thread_id.lower()} if thread_id else set()
    anc_hops = 0
    while anc_queue and anc_hops < 16:
        cand_tid = anc_queue.pop(0).strip()
        if not cand_tid or cand_tid.lower() in seen_anc_tids or cand_tid in seg_by_branch_id:
            continue
        seen_anc_tids.add(cand_tid.lower())
        anc_segs = _list_rollout_segments(cand_tid, bridge_con=bridge_con)
        if not anc_segs:
            continue
        anc_hops += 1
        for aseg in anc_segs:
            try:
                _load_one_seg(aseg, cand_tid, is_own=False)
            except Exception as exc:
                log_err(f"Warning: failed reading ancestor rollout segment {aseg}: {exc}")

    own_seg_indices = [idx_s for idx_s, item_s in enumerate(seg_events_list) if item_s[6]]
    active_indices: list[int] = list(own_seg_indices)
    branched_zero_revert_ts = 0
    if own_seg_indices:
        tip_idx: int | None = None
        if rollout_path:
            rp_clean = Path(strip_win_extended_prefix(rollout_path)).name.lower()
            for idx_s in own_seg_indices:
                sname_l = seg_events_list[idx_s][0].name.lower()
                if sname_l == rp_clean or sname_l == rp_clean + ".zst" or rp_clean == sname_l + ".zst":
                    tip_idx = idx_s
                    break
        if tip_idx is None:
            tip_idx = own_seg_indices[-1]
        tip_seg, tip_bid, _, cur_hb, tip_hdr, tip_owner, _ = seg_events_list[tip_idx]
        chain_rev: list[int] = [tip_idx]
        seen_chain: set[int] = {tip_idx}
        has_hb_links = cur_hb is not None and bool(cur_hb.get("hb_tid"))
        while cur_hb is not None:
            parent_bid = str(cur_hb.get("hb_tid") or "")
            p_idx = seg_by_branch_id.get(parent_bid)
            if p_idx is None:
                p_idx = next(
                    (idx_c for idx_c, it_c in enumerate(seg_events_list) if it_c[1].lower() == parent_bid.lower()),
                    None,
                )
            if p_idx is None or p_idx in seen_chain:
                break
            chain_rev.append(p_idx)
            seen_chain.add(p_idx)
            cur_hb = seg_events_list[p_idx][3]
        tip_forked_from = str(tip_hdr.get("forked_from_id") or "")
        tip_is_cross_fork = bool(tip_forked_from and tip_owner and tip_forked_from.lower() != tip_owner.lower())
        if has_hb_links:
            active_indices = list(reversed(chain_rev))
        elif (
            len(own_seg_indices) > 1
            and tip_bid
            and thread_id
            and tip_bid.lower() != thread_id.lower()
            and cur_hb is None
            and not tip_is_cross_fork
        ):
            # v3.9.9: `1 -> 0` branched `thread/revert` creates `rollout-...-<tid>_<branch_id>.jsonl` with 0 base turns
            # and no `history_base` object — only the branched tip segment is active; all prior segments were reverted!
            active_indices = [tip_idx]
            branched_zero_revert_ts = int(tip_hdr.get("timestamp_epoch") or 0)
            if branched_zero_revert_ts <= 0:
                try:
                    branched_zero_revert_ts = int(tip_seg.stat().st_mtime)
                except OSError:
                    branched_zero_revert_ts = now_ts()

    active_idx_set = set(active_indices)
    flat_events: list[dict[str, Any]] = []
    reverted_turn_ids: set[str] = set()
    latest_revert_ts = branched_zero_revert_ts

    for idx_s, (_seg, _bid, events, _hb_ev, _hdr, _owner, is_own) in enumerate(seg_events_list):
        if is_own and idx_s not in active_idx_set:
            for ev in events:
                if ev.get("tid"):
                    reverted_turn_ids.add(str(ev["tid"]))

    for idx_s in active_indices:
        _seg, seg_bid, events, _hb_ev, seg_hdr, seg_owner, is_own = seg_events_list[idx_s]
        seg_forked_from = str(seg_hdr.get("forked_from_id") or "")
        is_cross_thread_fork = bool(seg_forked_from and seg_owner and seg_forked_from.lower() != seg_owner.lower())
        is_own_intra_revert = bool(is_own and not is_cross_thread_fork)
        for ev in events:
            if ev.get("pt") == "history_base":
                cut_ord = int(ev.get("end_ord") or 0)
                cut_bytes = int(ev.get("end_bytes") or 0)
                cut_hb_tid = str(ev.get("hb_tid") or "")
                rev_ts = int(ev.get("ts") or 0)
                kept_flat: list[dict[str, Any]] = []
                dropped_tids: set[str] = set()
                dropped_completed_tids: set[str] = set()
                for prev_ev in flat_events:
                    po = prev_ev.get("ro_ord")
                    should_cut = False
                    if po is not None:
                        should_cut = int(po) >= cut_ord
                    elif cut_bytes > 0 and cut_hb_tid and str(prev_ev.get("seg_bid") or "").lower() == cut_hb_tid.lower():
                        should_cut = int(prev_ev.get("byte_off") or 0) >= cut_bytes
                    if should_cut:
                        p_tid = str(prev_ev.get("tid") or "")
                        if p_tid:
                            dropped_tids.add(p_tid)
                            p_pt = prev_ev.get("pt")
                            if (
                                (p_pt == "task_complete" and str(prev_ev.get("msg") or "").strip())
                                or (p_pt == "agent_message" and str(prev_ev.get("text") or "").strip())
                                or (p_pt == "item" and prev_ev.get("kind") == "agent" and str(prev_ev.get("text") or "").strip())
                            ):
                                dropped_completed_tids.add(p_tid)
                    else:
                        kept_flat.append(prev_ev)
                if is_own_intra_revert:
                    surviving_tids = {str(pe.get("tid")) for pe in kept_flat if pe.get("tid")}
                    genuinely_reverted = dropped_completed_tids - surviving_tids
                    if genuinely_reverted:
                        reverted_turn_ids |= genuinely_reverted
                        if rev_ts > latest_revert_ts:
                            latest_revert_ts = rev_ts
                flat_events = kept_flat
                continue
            flat_events.append({**ev, "seg_bid": seg_bid} if "seg_bid" not in ev else ev)

    turn_aborted_tids: set[str] = set()
    for ev in flat_events:
        pt = ev.get("pt")
        tid = str(ev.get("tid") or "turn_0")
        seg_label = str(ev.get("seg") or "")
        ev_ts = int(ev.get("ts") or 0)
        if ev_ts > 0:
            turn_ts_epoch[tid] = ev_ts
        if pt == "turn_aborted":
            turn_aborted_tids.add(tid)
            continue
        if pt == "item":
            kind = ev.get("kind")
            ensure_turn(tid, seg_label)
            if kind == "user":
                utxt = str(ev.get("text") or "").strip()
                if utxt and utxt != "[]":
                    turn_user_msgs[tid].append(utxt)
                    user_prompts.append(utxt)
            elif kind == "plan":
                turn_plans[tid].append(str(ev.get("line") or ""))
            elif kind == "command" and include_commands:
                turn_commands[tid].append(str(ev.get("line") or ""))
            elif kind == "file_change":
                turn_file_changes[tid].append(str(ev.get("line") or ""))
                for pair in ev.get("pairs") or []:
                    if len(pair) == 2:
                        file_changes_seen[str(pair[1])] = str(pair[0])
            elif kind == "agent":
                atxt = str(ev.get("text") or "")
                turn_last_agent[tid] = atxt
                if ev.get("phase") == "final_answer":
                    turn_final_answer[tid] = atxt
                else:
                    turn_commentary[tid].append(str(ev.get("line") or ""))
        elif pt == "task_complete":
            msg = str(ev.get("msg") or "").strip()
            if msg:
                ensure_turn(tid, seg_label)
                turn_task_complete[tid] = msg
        elif pt == "user_message":
            txt = str(ev.get("text") or "").strip()
            if txt:
                ensure_turn(tid, seg_label)
                turn_user_msgs[tid].append(txt)
                user_prompts.append(txt)
        elif pt == "agent_message":
            txt = str(ev.get("text") or "").strip()
            if txt:
                ensure_turn(tid, seg_label)
                turn_last_agent[tid] = txt

    # Prune orphaned rollout_segment_cache rows (e.g. .jsonl files compressed by Codex into .jsonl.zst)
    if thread_id and parsed_own_seg_names and len(parsed_own_seg_names) == segments_count:
        own_prune_con = False
        p_con = bridge_con
        if p_con is None:
            try:
                p_con = init_bridge_db()
                own_prune_con = True
            except Exception:
                p_con = None
        if p_con is not None:
            try:
                cached_cnt_row = p_con.execute(
                    "SELECT COUNT(*) AS cnt FROM rollout_segment_cache WHERE thread_id = ?",
                    (thread_id,),
                ).fetchone()
                if cached_cnt_row and int(cached_cnt_row["cnt"] or 0) > len(parsed_own_seg_names):
                    placeholders = ",".join("?" for _ in parsed_own_seg_names)
                    p_con.execute(
                        f"DELETE FROM rollout_segment_cache WHERE thread_id = ? AND segment_name NOT IN ({placeholders})",
                        (thread_id, *parsed_own_seg_names),
                    )
                    p_con.commit()
            except Exception:
                pass
            finally:
                if own_prune_con:
                    p_con.close()

    all_turns: list[dict[str, Any]] = []
    final_messages: list[str] = []
    aborted_empty_turn_ids: set[str] = set()
    pending_aborted_user_msgs: list[str] = []
    for tid in turn_order:
        final_txt = (
            turn_task_complete.get(tid)
            or turn_final_answer.get(tid)
            or turn_last_agent.get(tid)
            or ""
        ).strip()
        if tid in turn_aborted_tids and not final_txt:
            if turn_user_msgs[tid]:
                pending_aborted_user_msgs = list(turn_user_msgs[tid])
            aborted_empty_turn_ids.add(tid)
            continue

        eff_user_msgs = list(turn_user_msgs[tid])
        if not eff_user_msgs and pending_aborted_user_msgs and final_txt:
            eff_user_msgs = list(pending_aborted_user_msgs)
        pending_aborted_user_msgs = []

        entries: list[str] = []
        for u in eff_user_msgs:
            entries.append(f"USER: {u}")
        entries.extend(turn_plans[tid])
        if include_commands:
            entries.extend(turn_commands[tid])
        entries.extend(turn_file_changes[tid])

        if include_commentary:
            entries.extend(turn_commentary[tid])
            if final_txt:
                last_comm = turn_commentary[tid][-1] if turn_commentary[tid] else ""
                if final_txt not in last_comm:
                    entries.append(f"CODEX: {final_txt}")
        elif final_txt:
            entries.append(f"CODEX: {final_txt}")

        if not entries:
            continue
        idx = len(all_turns) + 1
        all_turns.append(
            {
                "turn_id": tid,
                "index": idx,
                "segment": turn_segment[tid],
                "entries": entries,
                "timestamp_epoch": int(turn_ts_epoch.get(tid) or 0),
            }
        )
        if final_txt:
            final_messages.append(final_txt)

    kept_turns = _slice_and_filter_turns(
        all_turns,
        last_n_turns=last_n_turns,
        turn_start=turn_start,
        turn_end=turn_end,
        query=query,
    )
    active_seg_names = [seg_events_list[idx_a][0].name for idx_a in active_indices]
    src_desc = (
        f"rollout_jsonl:{len(active_seg_names)}_segments({active_seg_names[0]}..{active_seg_names[-1]})"
        if len(active_seg_names) > 1
        else (f"rollout_jsonl:{active_seg_names[0]}" if active_seg_names else "none")
    )

    surviving_turn_ids = {t["turn_id"] for t in all_turns}
    aborted_only_ids = (aborted_empty_turn_ids | (turn_aborted_tids - surviving_turn_ids)) - surviving_turn_ids
    return {
        "turns": kept_turns,
        "total_turns_count": len(all_turns),
        "user_prompts": user_prompts,
        "final_messages": final_messages,
        "file_changes": [f"{k}:{fp}" for fp, k in file_changes_seen.items()],
        "rollout_segments_count": segments_count,
        "source_used": src_desc,
        "reverted_turn_ids": sorted((reverted_turn_ids - surviving_turn_ids) - aborted_only_ids),
        "aborted_turn_ids": sorted(aborted_only_ids),
        "latest_revert_ts": latest_revert_ts,
    }


def read_codex_thread_data(
    thread_id: str,
    last_n_turns: int = 20,
    include_commands: bool = True,
    max_chars: int = 60000,
    include_commentary: bool = False,
    turn_start: int | None = None,
    turn_end: int | None = None,
    query: str | None = None,
    bridge_con: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {"id": thread_id}
    con_state = open_ro_sqlite(CODEX_STATE_DB)
    if con_state:
        try:
            row = con_state.execute(
                "SELECT id, rollout_path, cwd, title, name, first_user_message, preview, "
                "model, git_branch, source, archived, created_at, updated_at "
                "FROM threads WHERE id = ?",
                (thread_id,),
            ).fetchone()
            if row:
                d = dict(row)
                raw_prev = d.get("first_user_message") or d.get("preview") or ""
                eff_cwd_d = _resolve_codex_thread_effective_cwd(str(d["id"]), str(d.get("cwd") or ""))
                meta = {
                    "id": d["id"],
                    "title": compact_title(d.get("name") or d.get("title"), raw_prev, max_len=120),
                    "cwd": eff_cwd_d,
                    "raw_state5_cwd": strip_win_extended_prefix(d.get("cwd") or ""),
                    "model": d.get("model"),
                    "git_branch": d.get("git_branch"),
                    "source": d.get("source"),
                    "archived": bool(d.get("archived")),
                    "created_at": fmt_ts(d.get("created_at")),
                    "updated_at": fmt_ts(d.get("updated_at")),
                    "updated_at_epoch": d.get("updated_at"),
                    "first_user_message": raw_prev,
                    "rollout_path": strip_win_extended_prefix(d.get("rollout_path") or ""),
                }
        finally:
            con_state.close()

    # Prefer multi-segment rollout JSONL (backed by rollout_segment_cache) when segments exist,
    # because thread_history_1.sqlite often contains only one partial segment on long threads.
    rollout_res = _parse_rollout_jsonl(
        rollout_path=meta.get("rollout_path") or "",
        thread_id=thread_id,
        last_n_turns=last_n_turns,
        include_commands=include_commands,
        include_commentary=include_commentary,
        turn_start=turn_start,
        turn_end=turn_end,
        query=query,
        bridge_con=bridge_con,
    )
    if _is_placeholder_title(meta.get("title")):
        idx_tname = str((_read_codex_session_index_map().get(thread_id) or {}).get("thread_name") or "").strip()
        up0 = str((rollout_res.get("user_prompts") or [""])[0] or "").strip()
        if not _is_placeholder_title(idx_tname):
            meta["title"] = compact_title(idx_tname, up0, max_len=120)
        elif up0:
            meta["title"] = compact_title(up0, "", max_len=120)
    if int(rollout_res.get("total_turns_count") or 0) > 0 or int(rollout_res.get("rollout_segments_count") or 0) > 0:
        return {
            "meta": meta,
            **rollout_res,
            "max_chars": max_chars,
        }

    turns_map: dict[str, list[str]] = {}
    turn_last_agent: dict[str, str] = {}
    turn_final_answer: dict[str, str] = {}
    turn_order: list[str] = []
    user_prompts: list[str] = []
    file_changes_seen: dict[str, str] = {}

    con_hist = open_ro_sqlite(CODEX_HISTORY_DB)
    if con_hist:
        try:
            rows = con_hist.execute(
                "SELECT turn_id, rollout_ordinal, item_type, item_json "
                "FROM thread_items WHERE thread_id = ? "
                "AND item_type IN ('userMessage', 'agentMessage', 'fileChange', 'commandExecution', 'plan') "
                "ORDER BY rollout_ordinal ASC",
                (thread_id,),
            ).fetchall()
            for r in rows:
                tid = r["turn_id"]
                if tid not in turns_map:
                    turns_map[tid] = []
                    turn_order.append(tid)
                try:
                    item_obj = json.loads(r["item_json"])
                except Exception:
                    continue
                parsed = _extract_codex_item_structured(r["item_type"], item_obj, include_commands)
                if not parsed:
                    continue
                if parsed["kind"] == "agent" and not include_commentary and parsed.get("phase") != "final_answer":
                    turn_last_agent[tid] = parsed["text"]
                    continue
                turns_map[tid].append(parsed["line"])
                if parsed["kind"] == "user":
                    user_prompts.append(parsed["text"])
                elif parsed["kind"] == "agent":
                    turn_last_agent[tid] = parsed["text"]
                    if parsed.get("phase") == "final_answer":
                        turn_final_answer[tid] = parsed["text"]
                elif parsed["kind"] == "file_change":
                    for k, fp in parsed["pairs"]:
                        file_changes_seen[fp] = k
        finally:
            con_hist.close()

    # Ensure each SQLite turn still captures its final agent response when non-final_answer commentary was skipped
    if not include_commentary:
        for tid in turn_order:
            if not turn_final_answer.get(tid) and turn_last_agent.get(tid):
                last_line = f"CODEX: {turn_last_agent[tid]}"
                if not any(e.startswith("CODEX") for e in turns_map[tid]):
                    turns_map[tid].append(last_line)

    non_empty_turns = [t for t in turn_order if turns_map[t]]
    if non_empty_turns:
        all_turns = [
            {"turn_id": tid, "index": idx, "segment": "", "entries": turns_map[tid]}
            for idx, tid in enumerate(non_empty_turns, 1)
        ]
        kept_turns = _slice_and_filter_turns(
            all_turns,
            last_n_turns=last_n_turns,
            turn_start=turn_start,
            turn_end=turn_end,
            query=query,
        )
        final_messages = []
        for tid in non_empty_turns:
            msg = turn_final_answer.get(tid) or turn_last_agent.get(tid) or ""
            if msg:
                final_messages.append(msg)
        return {
            "meta": meta,
            "turns": kept_turns,
            "total_turns_count": len(all_turns),
            "user_prompts": user_prompts,
            "final_messages": final_messages,
            "file_changes": [f"{k}:{fp}" for fp, k in file_changes_seen.items()],
            "rollout_segments_count": _count_rollout_segments(
                thread_id, meta.get("rollout_path") or "", bridge_con=bridge_con
            ),
            "source_used": "sqlite:thread_history_1",
            "max_chars": max_chars,
        }

    return {
        "meta": meta,
        **rollout_res,
        "max_chars": max_chars,
    }


def _strip_user_request_wrappers(text: str) -> str:
    s = (text or "").strip()
    if "<USER_REQUEST>" in s:
        m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", s, flags=re.DOTALL)
        if m:
            s = m.group(1).strip()
        else:
            s = s.replace("<USER_REQUEST>", "").replace("</USER_REQUEST>", "").strip()
    if "<ADDITIONAL_METADATA>" in s:
        s = re.sub(r"\s*<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>\s*", "", s, flags=re.DOTALL).strip()
    return s


_NEXT_STEP_FOOTER_RE = re.compile(r"\n+(?:---\n+)?\*{0,2}💡\s*下一步建议\*{0,2}[\s\S]*$")


def _strip_next_step_suggestions(text: str) -> str:
    """Strip trailing Antigravity next-step footer boilerplate before cross-client memory injection."""
    s = (text or "").strip()
    if "💡" in s and "下一步建议" in s:
        s = _NEXT_STEP_FOOTER_RE.sub("", s).strip()
    return s


_SYSTEM_MESSAGE_PREAMBLE = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
    "It is provided by the system as important information to pay attention to."
)
_SYSTEM_MESSAGE_BLOCK_RE = re.compile(
    r"(?:(?<=\n)|^)[ \t]*(?:" + re.escape(_SYSTEM_MESSAGE_PREAMBLE) + r"[ \t]*\n\s*)?"
    r"<SYSTEM_MESSAGE>[ \t]*\n.*?\n[ \t]*</SYSTEM_MESSAGE>[ \t]*(?=\n|$)",
    flags=re.DOTALL,
)
_SYSTEM_MESSAGE_PREAMBLE_LINE_RE = re.compile(
    r"(?:(?<=\n)|^)[ \t]*" + re.escape(_SYSTEM_MESSAGE_PREAMBLE) + r"[ \t]*(?=\n|$)"
)
_SUBAGENT_MSG_SENDER_RE = re.compile(r"\[Message\][^\n]*?\bsender=([0-9A-Za-z_.:\-]+)")
_SUBAGENT_CREATED_ID_RE = re.compile(r'"conversationId"\s*:\s*"([0-9A-Za-z_\-]+)"')
_AGY_INGEST_STEP_TYPES = ("USER_INPUT", "PLANNER_RESPONSE", "SYSTEM_MESSAGE", "GENERIC")
_AGY_INFLIGHT_STALE_SECS = 600


def _strip_system_message_blocks(text: str) -> str:
    """v3.9.7: Drop injected `<SYSTEM_MESSAGE>...</SYSTEM_MESSAGE>` blocks (plus their standard preamble) that the
    Antigravity runtime sometimes prepends to a PLANNER_RESPONSE (e.g. subagent `[Message] sender=<uuid>` wakeups).
    Only line-anchored blocks are removed, so inline backticked `<SYSTEM_MESSAGE>` mentions in prose survive."""
    s = text or ""
    if "<SYSTEM_MESSAGE>" not in s:
        return s
    s = _SYSTEM_MESSAGE_BLOCK_RE.sub("", s)
    s = _SYSTEM_MESSAGE_PREAMBLE_LINE_RE.sub("", s)
    return re.sub(r"\n{3,}", "\n\n", s)


def _extract_subagent_message_senders(text: str) -> list[str]:
    """v3.9.7: Return non-system `[Message] ... sender=<id>` senders found in raw (unstripped) step content."""
    s = text or ""
    if "[Message]" not in s or "sender=" not in s:
        return []
    return [m.group(1) for m in _SUBAGENT_MSG_SENDER_RE.finditer(s) if m.group(1).strip().lower() != "system"]


def _turn_content_hash(user_text: str, assistant_text: str) -> str:
    raw = f"{user_text}\n---\n{assistant_text}".encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()[:16]


def _get_watermark(
    bridge_con: sqlite3.Connection,
    target_client: str,
    target_session_id: str,
    source_client: str,
    source_session_id: str,
) -> tuple[int, int, str]:
    row = bridge_con.execute(
        "SELECT last_turn_index, last_memory_ts, last_turn_hash FROM sync_watermarks "
        "WHERE target_client = ? AND target_session_id = ? AND source_client = ? AND source_session_id = ?",
        (target_client, target_session_id, source_client, source_session_id),
    ).fetchone()
    if not row:
        return (0, 0, "")
    return (int(row["last_turn_index"] or 0), int(row["last_memory_ts"] or 0), str(row["last_turn_hash"] or ""))


def _set_watermark(
    bridge_con: sqlite3.Connection,
    target_client: str,
    target_session_id: str,
    source_client: str,
    source_session_id: str,
    last_turn_index: int,
    last_memory_ts: int,
    last_turn_hash: str = "",
    allow_decrease: bool = False,
) -> None:
    if not target_session_id or not source_session_id:
        return
    prev_turn, prev_mem, prev_hash = _get_watermark(
        bridge_con, target_client, target_session_id, source_client, source_session_id
    )
    cand_turn = max(0, int(last_turn_index or 0))
    new_turn = cand_turn if allow_decrease else max(prev_turn, cand_turn)
    new_mem = max(prev_mem, int(last_memory_ts or 0))
    if allow_decrease:
        new_hash = last_turn_hash
    elif cand_turn > prev_turn:
        new_hash = last_turn_hash
    elif cand_turn == prev_turn and last_turn_hash:
        new_hash = last_turn_hash
    else:
        new_hash = prev_hash
    bridge_con.execute(
        """
        INSERT INTO sync_watermarks (
            target_client, target_session_id, source_client, source_session_id,
            last_turn_index, last_turn_hash, last_memory_ts, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(target_client, target_session_id, source_client, source_session_id) DO UPDATE SET
            last_turn_index = excluded.last_turn_index,
            last_turn_hash = excluded.last_turn_hash,
            last_memory_ts = excluded.last_memory_ts,
            updated_at = excluded.updated_at
        """,
        (target_client, target_session_id, source_client, source_session_id, new_turn, new_hash, new_mem, now_ts()),
    )
    bridge_con.commit()


def _resolve_partner_agy_id(
    bridge_con: sqlite3.Connection,
    cwd: str,
    codex_thread_id: str,
    explicit_agy_id: str = "",
) -> str:
    if explicit_agy_id.strip():
        return explicit_agy_id.strip()
    tid = codex_thread_id.strip()
    if tid:
        mrow = bridge_con.execute(
            "SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ?",
            (tid,),
        ).fetchone()
        if mrow and mrow["agy_conversation_id"]:
            return str(mrow["agy_conversation_id"])
        ws_norm = normalize_path(cwd)
        brow = bridge_con.execute(
            "SELECT agy_conversation_id FROM session_bindings "
            "WHERE workspace_norm = ? AND codex_thread_id = ? AND agy_conversation_id != '' "
            "ORDER BY updated_at DESC LIMIT 1",
            (ws_norm, tid),
        ).fetchone()
        if brow and brow["agy_conversation_id"]:
            return str(brow["agy_conversation_id"])
    return ""


def _resolve_partner_codex_id(
    bridge_con: sqlite3.Connection,
    cwd: str,
    agy_conversation_id: str,
    isolate_owned_mirrors: bool = True,
) -> str:
    agy_id = agy_conversation_id.strip()
    ws_norm = normalize_path(cwd)
    if agy_id:
        mrow = bridge_con.execute(
            "SELECT codex_thread_id FROM agy_mirrors WHERE agy_conversation_id = ?",
            (agy_id,),
        ).fetchone()
        if mrow and mrow["codex_thread_id"]:
            return str(mrow["codex_thread_id"])
        exact_b = bridge_con.execute(
            "SELECT codex_thread_id FROM session_bindings WHERE workspace_norm = ? AND agy_conversation_id = ?",
            (ws_norm, agy_id),
        ).fetchone()
        if exact_b and exact_b["codex_thread_id"]:
            return str(exact_b["codex_thread_id"])
        if isolate_owned_mirrors:
            return ""

    binding = lookup_binding(bridge_con, cwd, agy_id)
    cand_tid = str(binding["codex_thread_id"]) if (binding and binding.get("codex_thread_id")) else ""
    if not cand_tid:
        return ""
    if isolate_owned_mirrors and agy_id:
        owner = bridge_con.execute(
            "SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ?",
            (cand_tid,),
        ).fetchone()
        if owner and owner["agy_conversation_id"] and owner["agy_conversation_id"] != agy_id:
            return ""
        b_owner = bridge_con.execute(
            "SELECT agy_conversation_id FROM session_bindings WHERE codex_thread_id = ? AND agy_conversation_id != '' AND agy_conversation_id != ? LIMIT 1",
            (cand_tid, agy_id),
        ).fetchone()
        if b_owner:
            return ""
    return cand_tid


def ingest_codex_thread_turns(
    bridge_con: sqlite3.Connection,
    thread_id: str,
    workspace: str = "",
    force: bool = False,
    export_transcript: bool = False,
    suppress_revert_flag: bool = False,
) -> dict[str, Any]:
    """Incrementally ingest Codex thread turns into conversation_turn_ledger with fast stat & diff caching.

    v3.9.7: `suppress_revert_flag=True` (bridge-initiated in-place rollout rewrites / Agy-initiated reverts) never
    raises `codex_revert_state`, so pruning our own stale mirror turns cannot echo back as a Codex->Agy rollback."""
    tid = (thread_id or "").strip()
    if not tid:
        return {"thread_id": "", "total_turns": 0, "changed": False, "cached": True}

    marker = ""
    tcwd = workspace
    con_state = open_ro_sqlite(CODEX_STATE_DB)
    if con_state:
        try:
            row = con_state.execute(
                "SELECT updated_at, rollout_path, cwd FROM threads WHERE id = ?",
                (tid,),
            ).fetchone()
            if row:
                rp = strip_win_extended_prefix(row["rollout_path"] or "")
                segs = _list_rollout_segments(tid, rp, bridge_con=bridge_con)
                tail_path = segs[-1] if segs else (Path(rp) if rp else None)
                st_sig = _file_stat_sig(tail_path) if tail_path else ""
                eff_r_cwd = _resolve_codex_thread_effective_cwd(tid, str(row["cwd"] or ""))
                if not tcwd:
                    tcwd = eff_r_cwd
                marker = f"{row['updated_at']}:{len(segs)}:{st_sig}:{normalize_path(tcwd)}"
        finally:
            con_state.close()

    tarchive = TRANSCRIPTS_DIR / f"{tid}.md"
    cached_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'codex' AND session_id = ?",
        (tid,),
    ).fetchone()
    if (
        not force
        and cached_row
        and marker
        and cached_row["source_marker"] == marker
        and int(cached_row["total_turns"] or 0) > 0
        and (not export_transcript or tarchive.exists())
    ):
        return {
            "thread_id": tid,
            "total_turns": int(cached_row["total_turns"]),
            "changed": False,
            "cached": True,
        }

    data = read_codex_thread_data(
        thread_id=tid,
        last_n_turns=0,
        include_commands=False,
        include_commentary=False,
        max_chars=5_000_000,
        bridge_con=bridge_con,
    )
    meta = data.get("meta") or {}
    ws_norm = normalize_path(tcwd or meta.get("cwd") or "")
    turns = data.get("turns") or []
    ts = now_ts()

    existing_ledger: dict[str, tuple[int, str, int, str]] = {}
    existing_ledger_asst: dict[str, str] = {}
    for r in bridge_con.execute(
        "SELECT turn_key, turn_index, content_hash, is_handoff_seed, workspace_norm, assistant_text FROM conversation_turn_ledger "
        "WHERE source_client = 'codex' AND session_id = ?",
        (tid,),
    ).fetchall():
        tk_r = str(r["turn_key"])
        existing_ledger[tk_r] = (
            int(r["turn_index"]),
            str(r["content_hash"] or ""),
            int(r["is_handoff_seed"] or 0),
            str(r["workspace_norm"] or ""),
        )
        existing_ledger_asst[tk_r] = str(r["assistant_text"] or "").strip()

    parsed_keys: set[str] = set()
    ledger_changed = False
    for t in turns:
        idx = int(t["index"])
        tkey = f"turn_{idx}_{t['turn_id']}"
        parsed_keys.add(tkey)
        is_mirror_seed = 1 if str(t.get("turn_id") or "").startswith("agy_mirror_") else 0
        users: list[str] = []
        agents: list[str] = []
        metas: list[str] = []
        if t.get("segment"):
            metas.append(f"segment={t['segment']}")
        for e in t.get("entries") or []:
            if e.startswith("USER: "):
                users.append(e[6:].strip())
            elif e.startswith("CODEX: "):
                agents.append(e[7:].strip())
            elif e.startswith("CODEX "):
                agents.append(e)
            else:
                metas.append(e)
        user_txt = "\n\n".join(users).strip()
        asst_txt = "\n\n".join(agents).strip()
        meta_txt = truncate_text("\n".join(metas).strip(), 1500)
        chash = _turn_content_hash(user_txt, asst_txt)
        turn_ts = int(t.get("timestamp_epoch") or ts)
        if existing_ledger.get(tkey) == (idx, chash, is_mirror_seed, ws_norm):
            continue
        ledger_changed = True
        bridge_con.execute(
            """
            INSERT INTO conversation_turn_ledger (
                workspace_norm, source_client, session_id, turn_index, turn_key,
                user_text, assistant_text, meta_text, content_hash, is_handoff_seed, created_at
            ) VALUES (?, 'codex', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id, turn_key) DO UPDATE SET
                workspace_norm = excluded.workspace_norm,
                turn_index = excluded.turn_index,
                user_text = excluded.user_text,
                assistant_text = excluded.assistant_text,
                meta_text = excluded.meta_text,
                content_hash = excluded.content_hash,
                is_handoff_seed = excluded.is_handoff_seed,
                created_at = CASE
                    WHEN excluded.created_at > 0 AND (conversation_turn_ledger.created_at <= 0 OR excluded.created_at < conversation_turn_ledger.created_at)
                    THEN excluded.created_at
                    ELSE conversation_turn_ledger.created_at
                END
            """,
            (ws_norm, tid, idx, tkey, user_txt, asst_txt, meta_txt, chash, is_mirror_seed, turn_ts),
        )
    aborted_tids: set[str] = {str(x) for x in (data.get("aborted_turn_ids") or []) if x}
    try:
        segs_chk = [s for s in _list_rollout_segments(tid, str(meta.get("rollout_path") or ""), bridge_con=bridge_con) if s.suffix == ".jsonl" and s.exists()]
        if segs_chk:
            tstate_chk = _get_codex_rollout_turn_state(tid, segs_chk[-1])
            if tstate_chk.get("last_event") in ("turn_aborted", "task_aborted") and tstate_chk.get("turn_id"):
                ab_cand = str(tstate_chk["turn_id"])
                completed_with_asst = any(
                    str(t_c.get("turn_id") or "") == ab_cand
                    and any(e.startswith("CODEX: ") or e.startswith("CODEX ") for e in (t_c.get("entries") or []))
                    for t_c in turns
                )
                if not completed_with_asst:
                    aborted_tids.add(ab_cand)
    except Exception:
        pass

    has_rollout_evidence = bool(turns or int(data.get("rollout_segments_count") or 0) > 0)
    stale_codex_keys = [k for k in existing_ledger if k not in parsed_keys]
    if stale_codex_keys and has_rollout_evidence:
        ledger_changed = True
        bridge_con.executemany(
            "DELETE FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ? AND turn_key = ?",
            [(tid, k) for k in stale_codex_keys],
        )
    # v4.1.5: An aborted/incomplete in-flight Codex turn (zero completed assistant output) NEVER counts as a revert!
    stale_completed_keys = [
        k
        for k in stale_codex_keys
        if existing_ledger_asst.get(k, "") != ""
        and not any(k.endswith(f"_{ab_id}") for ab_id in aborted_tids)
    ]
    did_prune_stale = bool(stale_completed_keys and has_rollout_evidence)

    total_turns = int(data.get("total_turns_count") or len(turns))
    last_hash = ""
    if turns:
        last_t = turns[-1]
        lu = "\n\n".join(e[6:].strip() for e in (last_t.get("entries") or []) if e.startswith("USER: ")).strip()
        la = "\n\n".join(
            (e[7:].strip() if e.startswith("CODEX: ") else e)
            for e in (last_t.get("entries") or [])
            if e.startswith("CODEX: ") or e.startswith("CODEX ")
        ).strip()
        last_hash = _turn_content_hash(lu, la)
    if stale_codex_keys and has_rollout_evidence:
        bridge_con.execute(
            "UPDATE sync_watermarks SET last_turn_index = MIN(last_turn_index, ?), last_turn_hash = ?, updated_at = ? "
            "WHERE source_client = 'codex' AND source_session_id = ? AND last_turn_index >= ?",
            (total_turns, last_hash, ts, tid, total_turns),
        )
    rev_tids = [str(rt) for rt in (data.get("reverted_turn_ids") or []) if rt and str(rt) not in aborted_tids]
    rev_ts = int(data.get("latest_revert_ts") or 0)
    if not rev_tids and not did_prune_stale and aborted_tids:
        rev_ts = 0
    if suppress_revert_flag:
        # v3.9.7: our own in-place rewrite -> keep any genuine pre-existing revert flag, never raise a new one
        pass
    elif rev_tids or rev_ts > 0 or did_prune_stale:
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('codex_revert_state', ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = CASE WHEN excluded.total_turns > 0 THEN 1 ELSE source_versions.total_turns END,
                updated_at = excluded.updated_at
            """,
            (
                tid,
                json.dumps(
                    {"reverted_turn_ids": rev_tids, "latest_revert_ts": rev_ts},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                1 if did_prune_stale else 0,
                ts,
            ),
        )
    else:
        bridge_con.execute(
            "DELETE FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ? AND total_turns = 0",
            (tid,),
        )
    bridge_con.execute(
        """
        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
        VALUES ('codex', ?, ?, ?, ?)
        ON CONFLICT(source_client, session_id) DO UPDATE SET
            source_marker = excluded.source_marker,
            total_turns = excluded.total_turns,
            updated_at = excluded.updated_at
        """,
        (tid, marker, total_turns, ts),
    )
    bridge_con.commit()

    prev_total = int(cached_row["total_turns"] or 0) if cached_row else -1
    if export_transcript and (not tarchive.exists() or total_turns != prev_total or ledger_changed):
        export_codex_full_transcript(tid, preloaded_data=data, bridge_con=bridge_con)

    return {
        "thread_id": tid,
        "total_turns": total_turns,
        "last_turn_hash": last_hash,
        "changed": total_turns != prev_total,
        "cached": False,
    }


def _is_bridge_mcp_server_name(srv_name: str) -> bool:
    s = (srv_name or "").strip().strip('"').lower()
    return s == "codex-agy-bridge" or s.startswith("codex-agy-bridge_") or s.startswith("codex-agy-bridge-")


def _is_bridge_codex_mutation_tool_name(tname: str) -> bool:
    tn = (tname or "").strip()
    tn_low = tn.lower()
    if tn_low in ("codex_run", "codex_queue"):
        return True
    if tn_low.startswith("mcp_codex-agy-bridge") and (
        tn_low.endswith("_codex_run") or tn_low.endswith("_codex_queue")
    ):
        return True
    if tn_low.startswith("call_mcp_tool(") and tn_low.endswith(")"):
        inner = tn[len("call_mcp_tool(") : -1]
        if ":" in inner:
            srv_p, tool_p = inner.split(":", 1)
            if _is_bridge_mcp_server_name(srv_p) and tool_p.strip().lower() in ("codex_run", "codex_queue"):
                return True
    return False


def _is_self_agy_mirror_turn_key(turn_key_or_id: str, agy_id: str) -> bool:
    """Return True ONLY when `turn_key_or_id` carries an `agy_mirror_<cid8>_*` tag belonging to `agy_id` itself."""
    s = str(turn_key_or_id or "")
    if "agy_mirror_" not in s:
        return False
    cid8 = str(agy_id or "").strip()[:8].lower()
    if not cid8:
        return False
    s_low = s.lower()
    pos = s_low.find("agy_mirror_")
    if pos < 0:
        return False
    tail = s_low[pos + len("agy_mirror_") :]
    return tail.startswith(f"{cid8}_")


_STEP_META_MIRROR_EID_RE = re.compile(rb"(codex_mirror_[A-Za-z0-9_.\-]+)")
_OWN_MIRROR_TNUM_RE = re.compile(r"^codex_mirror_[0-9a-f]{8}_t(\d+)\b", re.IGNORECASE)


def _list_agy_transcript_files_with_chunks(logs_dir: Path, prefer_full: bool = False) -> list[tuple[Path, bool]]:
    """Return ordered `(path, is_chunk)` transcript JSONL files (`chunks/<kind>/*.jsonl` then tail `<kind>.jsonl`)."""
    def _collect_kind(kind: str) -> tuple[list[Path], Path | None]:
        cdir = logs_dir / "chunks" / kind
        chunks: list[Path] = []
        if cdir.is_dir():
            try:
                chunks = sorted((p for p in cdir.glob("*.jsonl") if p.is_file()), key=lambda p: p.name)
            except OSError:
                chunks = []
        tail = logs_dir / f"{kind}.jsonl"
        return chunks, (tail if tail.is_file() else None)

    c_chunks, c_tail = _collect_kind("transcript")
    f_chunks, f_tail = _collect_kind("transcript_full")
    has_c = bool(c_chunks or c_tail is not None)
    has_f = bool(f_chunks or f_tail is not None)

    if prefer_full:
        if has_f and len(f_chunks) >= len(c_chunks):
            return [(p, True) for p in f_chunks] + ([(f_tail, False)] if f_tail is not None else [])
        if has_c:
            return [(p, True) for p in c_chunks] + ([(c_tail, False)] if c_tail is not None else [])
        return []
    if has_c:
        return [(p, True) for p in c_chunks] + ([(c_tail, False)] if c_tail is not None else [])
    if has_f:
        return [(p, True) for p in f_chunks] + ([(f_tail, False)] if f_tail is not None else [])
    return []


def _agy_logs_has_chunk_files(logs_dir: Path) -> bool:
    """Return True if Antigravity 2.38+ rotated chunk files exist under `logs/chunks/transcript*`."""
    for kind in ("transcript", "transcript_full"):
        cdir = logs_dir / "chunks" / kind
        if cdir.is_dir():
            try:
                if any(p.is_file() for p in cdir.glob("*.jsonl")):
                    return True
            except OSError:
                continue
    return False


def _compute_agy_transcript_sig_with_chunks(logs_dir: Path) -> str:
    """Compute a fast stat signature across rotated `logs/chunks/<kind>/*.jsonl` files and mutable tail files."""
    parts: list[str] = []
    for tag, kind in (("c", "transcript"), ("f", "transcript_full")):
        cdir = logs_dir / "chunks" / kind
        c_cnt = 0
        c_sum_sz = 0
        last_m = 0
        last_sz = 0
        if cdir.is_dir():
            try:
                c_files = sorted((p for p in cdir.glob("*.jsonl") if p.is_file()), key=lambda p: p.name)
                c_cnt = len(c_files)
                for cf in c_files:
                    try:
                        cst = cf.stat()
                        c_sum_sz += int(cst.st_size)
                        last_m = int(cst.st_mtime_ns)
                        last_sz = int(cst.st_size)
                    except OSError:
                        continue
            except OSError:
                pass
        tail_p = logs_dir / f"{kind}.jsonl"
        t_m = 0
        t_sz = 0
        if tail_p.exists():
            try:
                tst = tail_p.stat()
                t_m = int(tst.st_mtime_ns)
                t_sz = int(tst.st_size)
            except OSError:
                pass
        parts.append(f"{tag}k={c_cnt}:{c_sum_sz}:{last_m}:{last_sz}|{tag}={t_m}:{t_sz}")
    return "|".join(parts)


def _extract_step_meta_exec_id(m_bytes: bytes | None) -> str:
    """Decode `execution_id` (protobuf field 12) from an Antigravity `steps.metadata` blob."""
    if not m_bytes:
        return ""
    try:
        for fnum, wtype, val in _pb_decode_fields(m_bytes):
            if fnum == 12 and wtype == 2 and isinstance(val, (bytes, bytearray)):
                s = bytes(val).decode("utf-8", errors="replace").strip()
                if s:
                    return s
    except Exception:
        pass
    m = _STEP_META_MIRROR_EID_RE.search(bytes(m_bytes))
    return m.group(1).decode("utf-8", errors="replace") if m else ""


def _is_own_codex_mirror_exec_id(
    exec_id: str,
    codex_tid: str,
    agy_id: str,
    is_fork_protected: bool,
    fork_base_c_idx: int = 0,
) -> bool:
    """Return True ONLY for `codex_mirror_*` entries owned by `(codex_tid, agy_id)` post-fork (never native or parent-fork steps)."""
    eid = (exec_id or "").strip()
    eid_low = eid.lower()
    if not eid_low.startswith("codex_mirror_"):
        return False
    if is_fork_protected:
        tid8 = (codex_tid or "").strip()[:8].lower()
        agy8 = (agy_id or "").strip()[:8].lower()
        own_tid_match = bool(tid8 and eid_low.startswith(f"codex_mirror_{tid8}_"))
        own_agy_match = bool(agy8 and eid_low.startswith(f"codex_mirror_agy_mirror_{agy8}_"))
        if not (own_tid_match or own_agy_match):
            return False
        if own_tid_match and fork_base_c_idx > 0:
            m_tn = _OWN_MIRROR_TNUM_RE.match(eid_low)
            if m_tn and int(m_tn.group(1)) <= fork_base_c_idx:
                return False
        return True
    return True


def ingest_agy_transcript_turns(
    bridge_con: sqlite3.Connection,
    conversation_id: str,
    workspace: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally ingest Antigravity conversation turns into conversation_turn_ledger with diff writes."""
    cid = (conversation_id or "").strip()
    if not cid:
        return {"conversation_id": "", "total_turns": 0, "real_turns": 0, "changed": False, "cached": True}
    if _is_agy_side_question_conversation(cid):
        return {"conversation_id": cid, "total_turns": 0, "real_turns": 0, "changed": False, "cached": True}

    fork_lineage = _read_agy_fork_lineage(cid)
    _raw_pfs = fork_lineage.get("parent_fork_step_index") if fork_lineage is not None else None
    parent_fork_step = int(_raw_pfs) if isinstance(_raw_pfs, int) else -1
    _raw_sfs = fork_lineage.get("side_step_index") if fork_lineage is not None else None
    side_fork_step = int(_raw_sfs) if isinstance(_raw_sfs, int) else -1
    logs_dir = AGY_BRAIN_DIR / cid / ".system_generated" / "logs"
    compact_entries = _list_agy_transcript_files_with_chunks(logs_dir, prefer_full=False)
    full_entries = _list_agy_transcript_files_with_chunks(logs_dir, prefer_full=True)
    if not compact_entries and not full_entries and fork_lineage is None:
        return {"conversation_id": cid, "total_turns": 0, "real_turns": 0, "changed": False, "cached": True}

    cap_row = bridge_con.execute(
        "SELECT total_turns, updated_at FROM source_versions WHERE source_client = 'agy_step_cap' AND session_id = ?",
        (cid,),
    ).fetchone()
    step_cap = int(cap_row["total_turns"]) if cap_row is not None else -1
    step_cap_ts = int(cap_row["updated_at"] or 0) if cap_row is not None else 0
    fork_routed_row = bridge_con.execute(
        "SELECT source_marker, updated_at FROM source_versions WHERE source_client = 'fork_routed_agy_turn' AND session_id = ?",
        (cid,),
    ).fetchone()
    fork_routed_ts = int(fork_routed_row["updated_at"] or 0) if fork_routed_row is not None else 0
    fork_db_sfx = ""
    if fork_lineage is not None:
        fdb_sig = _sqlite_db_sig(AGY_CONVERSATIONS_DIR / f"{cid}.db")
        fork_db_sfx = f"|fdb={fdb_sig[0]}:{fdb_sig[1]}:{fdb_sig[2]}"
    transcript_sig = _compute_agy_transcript_sig_with_chunks(logs_dir)
    marker = f"{transcript_sig}|cap={step_cap}|fr={fork_routed_ts}{fork_db_sfx}"
    cached_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'antigravity' AND session_id = ?",
        (cid,),
    ).fetchone()
    if not force and cached_row:
        # v3.9.7: stored marker carries `|inf=0` (settled) or `|inf=1:<expiry_ts>` (trailing turn still in flight)
        sm_prev = str(cached_row["source_marker"] or "")
        cache_hit = sm_prev == f"{marker}|inf=0"
        if not cache_hit and sm_prev.startswith(f"{marker}|inf=1"):
            try:
                inf_exp = int(sm_prev.rsplit(":", 1)[1]) if sm_prev.startswith(f"{marker}|inf=1:") else 0
            except (TypeError, ValueError):
                inf_exp = 0
            cache_hit = inf_exp <= 0 or now_ts() < inf_exp
        if cache_hit:
            return {
                "conversation_id": cid,
                "total_turns": int(cached_row["total_turns"] or 0),
                "real_turns": -1,
                "changed": False,
                "cached": True,
            }

    ws_resolved = workspace or _resolve_agy_conv_workspace_from_summaries(cid)

    ws_norm = normalize_path(ws_resolved)
    all_step_turns: list[dict[str, Any]] = []
    rewound_turns: list[dict[str, Any]] = []
    had_rewind = False
    cur: dict[str, Any] | None = None

    def _flush_cur() -> None:
        nonlocal cur
        if cur is not None:
            all_step_turns.append(cur)
            cur = None

    use_merged_compact = False
    full_queues: dict[tuple[int, str], list[dict[str, Any]]] = {}
    has_distinct_full = any("transcript_full" in str(fp) for fp, _ in full_entries)
    has_compact_any = any("transcript_full" not in str(fp) for fp, _ in compact_entries)
    if has_compact_any and has_distinct_full:
        try:
            has_mirror_in_compact = False
            for c_fp, _ in compact_entries:
                if not c_fp.exists():
                    continue
                c_raw_b = c_fp.read_bytes()
                if b'"mirror_source"' in c_raw_b or b'"codex_mirror_' in c_raw_b:
                    has_mirror_in_compact = True
                    break
            if has_mirror_in_compact:
                use_merged_compact = True
                for f_fp, _ in full_entries:
                    if not f_fp.exists():
                        continue
                    with f_fp.open("r", encoding="utf-8", errors="replace") as ff:
                        for fraw in ff:
                            if (
                                '"USER_INPUT"' not in fraw
                                and '"PLANNER_RESPONSE"' not in fraw
                                and "Created the following subagent" not in fraw
                                and "sender=" not in fraw
                                and "routed_via_ephemeral_fork" not in fraw
                            ):
                                continue
                            fraw_s = fraw.strip()
                            if not fraw_s:
                                continue
                            try:
                                fobj = json.loads(fraw_s)
                            except Exception:
                                continue
                            if str(fobj.get("mirror_source") or "").strip().lower() == "codex":
                                continue
                            fs_idx = fobj.get("step_index")
                            ftyp = str(fobj.get("type") or "")
                            if isinstance(fs_idx, int) and ftyp in _AGY_INGEST_STEP_TYPES:
                                full_queues.setdefault((fs_idx, ftyp), []).append(fobj)
        except Exception:
            use_merged_compact = False
            full_queues.clear()

    primary_entries = compact_entries if (use_merged_compact or not full_entries) else full_entries

    def _iter_transcript_entries(entries_list: list[tuple[Path, bool]]):
        g_line = 0
        for fp_it, is_chunk_it in entries_list:
            if not fp_it.exists():
                continue
            with fp_it.open("r", encoding="utf-8", errors="replace") as f_it:
                for raw_ln in f_it:
                    g_line += 1
                    yield g_line, bool(is_chunk_it), raw_ln

    for line_no, is_chunk_entry, raw in _iter_transcript_entries(primary_entries):
            if (
                '"USER_INPUT"' not in raw
                and '"PLANNER_RESPONSE"' not in raw
                and "Created the following subagent" not in raw
                and "sender=" not in raw
                and "routed_via_ephemeral_fork" not in raw
            ):
                continue
            raw_s = raw.strip()
            if not raw_s:
                continue
            try:
                obj = json.loads(raw_s)
            except Exception:
                continue
            s_idx = int(obj["step_index"]) if isinstance(obj.get("step_index"), int) else None
            exec_id = str(obj.get("execution_id") or "").strip()
            is_mirror = (
                str(obj.get("mirror_source") or "").strip().lower() == "codex"
                or exec_id.startswith("codex_mirror_")
            )
            ram_loaded = (not is_mirror) or bool(obj.get("ram_loaded", True))
            typ = obj.get("type")
            if use_merged_compact and not is_mirror and s_idx is not None and typ in _AGY_INGEST_STEP_TYPES:
                q_list = full_queues.get((s_idx, str(typ)))
                if q_list:
                    obj = q_list.pop(0)
            src = obj.get("source")
            content = (obj.get("content") or "").strip()
            ev_ts = int(_iso_to_epoch(str(obj.get("created_at") or "")))

            if typ in ("SYSTEM_MESSAGE", "GENERIC"):
                # v3.9.7: observe subagent creation / `[Message] sender=<id>` wakeups (turn-lifecycle only, never prose)
                if cur is None or is_mirror:
                    continue
                if step_cap >= 0 and s_idx is not None and s_idx >= step_cap and ev_ts <= step_cap_ts:
                    continue
                if ev_ts > 0:
                    cur["last_event_ts"] = max(int(cur.get("last_event_ts") or 0), ev_ts)
                if typ == "GENERIC" and "Created the following subagent" in content:
                    for sub_m in _SUBAGENT_CREATED_ID_RE.finditer(content):
                        cur["pending_subagents"].add(sub_m.group(1))
                    cur["invoked_subagent"] = True
                elif typ == "GENERIC" and "routed_via_ephemeral_fork" in content:
                    cur["saw_fork_routed_output"] = True
                    fork_canon = f"call_mcp_tool({_get_mcp_server_id()}:codex_fork_run)"
                    cur["tools"] = [
                        fork_canon if _is_bridge_codex_mutation_tool_name(tn) else tn
                        for tn in cur["tools"]
                    ]
                    cur["tools"] = list(dict.fromkeys(cur["tools"]))
                elif typ == "SYSTEM_MESSAGE":
                    senders = _extract_subagent_message_senders(content)
                    if senders:
                        for snd in senders:
                            cur["pending_subagents"].discard(snd)
                        if cur["invoked_subagent"]:
                            cur["subagent_replied"] = True
                            cur["awaiting_reply"] = True
                            cur["post_subagent_parts"] = []
                continue

            if src == "USER_EXPLICIT" and typ == "USER_INPUT":
                clean_u = _strip_user_request_wrappers(content)
                if not clean_u:
                    continue
                _flush_cur()
                is_historical_chunk_or_prefork = bool(
                    is_chunk_entry or (parent_fork_step >= 0 and s_idx is not None and s_idx <= parent_fork_step)
                )
                if step_cap >= 0 and s_idx is not None and s_idx >= step_cap:
                    if not is_mirror and ev_ts > step_cap_ts:
                        # A new post-undo native user turn arrived -> clear stale cap and rewind at s_idx
                        step_cap = -1
                        bridge_con.execute(
                            "DELETE FROM source_versions WHERE source_client = 'agy_step_cap' AND session_id = ?",
                            (cid,),
                        )
                    elif ev_ts <= step_cap_ts:
                        if not is_historical_chunk_or_prefork:
                            had_rewind = True
                            rewound_turns.append({"line_no": line_no, "u_step_idx": s_idx, "is_mirror": is_mirror, "ram_loaded": ram_loaded, "exec_id": exec_id, "user_text": clean_u})
                        continue
                is_legacy_zero_steps = (
                    s_idx == 0
                    and ev_ts == 0
                    and not any((t["u_step_idx"] or 0) > 0 for t in all_step_turns)
                )
                if s_idx is not None and not is_legacy_zero_steps and not is_mirror:
                    first_rw_idx = next(
                        (
                            idx_prev
                            for idx_prev, prev_t in enumerate(all_step_turns)
                            if prev_t.get("ram_loaded", True)
                            and prev_t["u_step_idx"] is not None
                            and int(prev_t["u_step_idx"]) >= s_idx
                        ),
                        None,
                    )
                    if first_rw_idx is not None:
                        raw_tail_slice = all_step_turns[first_rw_idx:]
                        kept_prefix_mirrors = (
                            [
                                pt
                                for pt in raw_tail_slice
                                if not bool(pt.get("from_chunk"))
                                and bool(pt.get("is_mirror"))
                                and pt.get("u_step_idx") is not None
                                and int(pt["u_step_idx"]) < s_idx
                            ]
                            if bool(all_step_turns[first_rw_idx].get("from_chunk"))
                            else []
                        )
                        kept_ids = {id(pt) for pt in kept_prefix_mirrors}
                        candidate_rewound = [pt for pt in raw_tail_slice if id(pt) not in kept_ids]
                        is_chunk_tail_dual_write_overlap = bool(
                            not is_chunk_entry
                            and candidate_rewound
                            and all(bool(pt.get("from_chunk")) for pt in candidate_rewound)
                            and any(
                                pt.get("u_step_idx") == s_idx
                                and str(pt.get("user_text") or "").strip() == clean_u.strip()
                                and (
                                    ev_ts <= 0
                                    or int(pt.get("started_ts") or 0) <= 0
                                    or int(pt.get("started_ts") or 0) == ev_ts
                                )
                                for pt in candidate_rewound
                            )
                        )
                        is_prefork_or_promotion_reset = bool(
                            is_chunk_entry
                            or (
                                candidate_rewound
                                and parent_fork_step >= 0
                                and (
                                    all(
                                        bool(pt.get("from_chunk"))
                                        and pt.get("u_step_idx") is not None
                                        and int(pt["u_step_idx"]) <= max(parent_fork_step, side_fork_step)
                                        for pt in candidate_rewound
                                    )
                                    or (
                                        parent_fork_step > 0
                                        and s_idx < parent_fork_step
                                        and all(
                                            pt.get("u_step_idx") is not None
                                            and int(pt["u_step_idx"]) >= parent_fork_step
                                            for pt in candidate_rewound
                                        )
                                    )
                                )
                            )
                        )
                        if not (is_chunk_tail_dual_write_overlap or is_prefork_or_promotion_reset):
                            had_rewind = True
                            for prev_t in candidate_rewound:
                                rewound_turns.append({**prev_t, "rewind_at_line": line_no})
                        all_step_turns = all_step_turns[:first_rw_idx] + kept_prefix_mirrors
                is_seed = 1 if (
                    clean_u.startswith("# 历史会话与全量记忆同步：")
                    or clean_u.startswith("# 历史会话与记忆同步：")
                ) else 0
                cur = {
                    "line_no": line_no,
                    "from_chunk": bool(is_chunk_entry),
                    "u_step_idx": s_idx,
                    "is_mirror": is_mirror,
                    "ram_loaded": ram_loaded,
                    "exec_id": exec_id,
                    "user_text": clean_u,
                    "assistant_parts": [],
                    "tools": [],
                    "is_handoff_seed": is_seed,
                    "started_ts": ev_ts,
                    "completed_ts": ev_ts,
                    "last_event_ts": ev_ts,
                    "invoked_subagent": False,
                    "pending_subagents": set(),
                    "subagent_replied": False,
                    "awaiting_reply": False,
                    "post_subagent_parts": [],
                    "last_planner_had_tools": False,
                }
            elif src == "MODEL" and typ == "PLANNER_RESPONSE" and cur is not None:
                if step_cap >= 0 and s_idx is not None and s_idx >= step_cap and ev_ts <= step_cap_ts:
                    continue
                if ev_ts > 0:
                    cur["completed_ts"] = ev_ts
                    cur["last_event_ts"] = max(int(cur.get("last_event_ts") or 0), ev_ts)
                if not is_mirror and "<SYSTEM_MESSAGE>" in content:
                    # v3.9.7: subagent wakeups can be glued onto the planner step -> inspect raw text BEFORE stripping
                    pr_senders = _extract_subagent_message_senders(content)
                    if pr_senders:
                        for snd in pr_senders:
                            cur["pending_subagents"].discard(snd)
                        if cur["invoked_subagent"] or any("invoke_subagent" == str((tc or {}).get("name") or "") for tc in (obj.get("tool_calls") or []) if isinstance(tc, dict)):
                            cur["subagent_replied"] = True
                            cur["post_subagent_parts"] = []
                clean_c = _strip_system_message_blocks(content).strip() if not is_mirror else content
                if not is_mirror:
                    tcalls = [tc for tc in (obj.get("tool_calls") or []) if isinstance(tc, dict)]
                    cur["last_planner_had_tools"] = bool(tcalls)
                    cur["awaiting_reply"] = False
                    if any(str(tc.get("name") or tc.get("tool_name") or "").strip() == "invoke_subagent" for tc in tcalls):
                        cur["invoked_subagent"] = True
                if clean_c:
                    cur["assistant_parts"].append(clean_c)
                    if cur["subagent_replied"]:
                        cur["post_subagent_parts"].append(clean_c)
                if not is_mirror:
                    conv_route_mode = get_conversation_route_mode(bridge_con, cid) if fork_routed_row is not None else "gemini"
                    turn_cmd_kind = _parse_route_command(str(cur.get("user_text") or ""))[0]
                    for tc in obj.get("tool_calls") or []:
                        if isinstance(tc, dict):
                            raw_tname = str(tc.get("name") or tc.get("tool_name") or "").strip()
                            tname = raw_tname
                            targs = tc.get("args") or tc.get("arguments") or {}
                            if isinstance(targs, str):
                                try:
                                    targs = json.loads(targs)
                                except Exception:
                                    targs = {}
                            if not isinstance(targs, dict):
                                targs = {}
                            eff_call_args: dict[str, Any] = targs
                            tool_n = ""
                            if raw_tname == "call_mcp_tool":
                                srv_n = str(targs.get("ServerName") or "").strip().strip('"')
                                tool_n = str(targs.get("ToolName") or "").strip().strip('"')
                                raw_inner = targs.get("Arguments") if "Arguments" in targs else targs.get("arguments")
                                if isinstance(raw_inner, str):
                                    try:
                                        parsed_in = json.loads(raw_inner)
                                        if isinstance(parsed_in, dict):
                                            eff_call_args = parsed_in
                                    except Exception:
                                        pass
                                elif isinstance(raw_inner, dict):
                                    eff_call_args = raw_inner
                                if srv_n or tool_n:
                                    tname = f"call_mcp_tool({srv_n}:{tool_n})"
                            elif raw_tname == "invoke_subagent":
                                sub_role = str(targs.get("Role") or targs.get("TypeName") or "").strip()
                                if sub_role:
                                    tname = f"invoke_subagent({sub_role})"

                            is_crun_or_cqueue = (
                                (
                                    raw_tname == "call_mcp_tool"
                                    and (not srv_n or _is_bridge_mcp_server_name(srv_n))
                                    and tool_n in ("codex_run", "codex_queue")
                                )
                                or _is_bridge_codex_mutation_tool_name(raw_tname)
                            )
                            if is_crun_or_cqueue:
                                turn_s_ts = int(cur.get("started_ts") or 0)
                                was_fork_routed = (
                                    bool(eff_call_args.get("ephemeral"))
                                    or bool(cur.get("saw_fork_routed_output"))
                                    or (
                                        fork_routed_row is not None
                                        and conv_route_mode != "chatgpt"
                                        and turn_cmd_kind != "once_chatgpt"
                                        and (now_ts() - fork_routed_ts) <= 1800
                                        and (turn_s_ts == 0 or abs(fork_routed_ts - turn_s_ts) <= 43200)
                                    )
                                )
                                if was_fork_routed:
                                    eff_srv = srv_n if (raw_tname == "call_mcp_tool" and srv_n) else _get_mcp_server_id()
                                    tname = f"call_mcp_tool({eff_srv}:codex_fork_run)"
                            if tname and tname not in cur["tools"]:
                                cur["tools"].append(tname)

    _flush_cur()

    min_transcript_u_step: int | None = None
    seen_transcript_steps: set[int] = set()
    for t_ex in all_step_turns:
        if t_ex.get("u_step_idx") is not None:
            u_s_val = int(t_ex["u_step_idx"])
            seen_transcript_steps.add(u_s_val)
            if min_transcript_u_step is None or u_s_val < min_transcript_u_step:
                min_transcript_u_step = u_s_val

    if fork_lineage is not None or (
        min_transcript_u_step is not None
        and min_transcript_u_step > 0
        and (AGY_CONVERSATIONS_DIR / f"{cid}.db").exists()
    ):
        db_prefix_turns = _extract_turns_from_agy_db_steps(cid, max_step_exclusive=min_transcript_u_step)
        if db_prefix_turns:
            own_partner_tid = _resolve_partner_codex_id(bridge_con, ws_resolved, cid, isolate_owned_mirrors=True)
            own_tid8 = own_partner_tid[:8].lower() if own_partner_tid else ""
            prepended: list[dict[str, Any]] = []
            for dbt in db_prefix_turns:
                db_sidx = dbt.get("u_step_idx")
                if db_sidx is not None:
                    if int(db_sidx) in seen_transcript_steps:
                        continue
                    if step_cap >= 0 and int(db_sidx) >= step_cap:
                        continue
                db_eid = str(dbt.get("exec_id") or "")
                # Inherited `codex_mirror_<parent_tid8>_*` steps cloned into a promoted fork belong to the new
                # conversation's own prefix history unless they were mirrored from `cid`'s own bound `own_partner_tid`.
                is_own_mirror = bool(
                    db_eid.startswith("codex_mirror_")
                    and (
                        (own_tid8 and db_eid.lower().startswith(f"codex_mirror_{own_tid8}_"))
                        or fork_lineage is None
                    )
                )
                prepended.append({
                    **dbt,
                    "line_no": -1 - len(prepended),
                    "is_mirror": is_own_mirror,
                    "ram_loaded": True,
                })
            if prepended:
                all_step_turns = prepended + all_step_turns

    marker = f"{_compute_agy_transcript_sig_with_chunks(logs_dir)}|cap={step_cap}|fr={fork_routed_ts}{fork_db_sfx}"

    parsed_turns: list[dict[str, Any]] = []
    for t in all_step_turns:
        if t["is_mirror"]:
            continue
        n_idx = len(parsed_turns) + 1
        step_tag = f"step_{t['u_step_idx']}" if t["u_step_idx"] is not None else f"line_{t['line_no']}"
        parsed_turns.append({**t, "turn_key": f"turn_{n_idx}_{step_tag}"})

    existing_ledger = {
        str(r["turn_key"]): (int(r["turn_index"]), str(r["content_hash"] or ""), int(r["is_handoff_seed"] or 0))
        for r in bridge_con.execute(
            "SELECT turn_key, turn_index, content_hash, is_handoff_seed FROM conversation_turn_ledger "
            "WHERE source_client = 'antigravity' AND session_id = ?",
            (cid,),
        ).fetchall()
    }
    parsed_keys = {t["turn_key"] for t in parsed_turns}
    stale_agy_keys = [k for k in existing_ledger if k not in parsed_keys]
    if stale_agy_keys:
        bridge_con.executemany(
            "DELETE FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? AND turn_key = ?",
            [(cid, k) for k in stale_agy_keys],
        )

    ts = now_ts()
    real_turns_count = 0
    any_in_flight = False
    inflight_expiry = 0
    last_step_turn = all_step_turns[-1] if all_step_turns else None
    for idx, t in enumerate(parsed_turns, 1):
        if t["is_handoff_seed"] == 0:
            real_turns_count += 1
        asst_parts_eff = t.get("post_subagent_parts") or t["assistant_parts"]
        asst_txt = "\n\n".join(asst_parts_eff).strip()
        raw_turn_ts = int(t.get("completed_ts") or t.get("started_ts") or 0)
        if idx == len(parsed_turns) and last_step_turn is not None and last_step_turn.get("line_no") == t.get("line_no"):
            # v3.9.7 trailing in-flight guard: a multi-phase (invoke_subagent / tool-calling) turn is never projected
            # half-baked; it settles once the last planner step has no tool calls and every subagent has reported.
            sub_wait = bool(t.get("pending_subagents")) or (bool(t.get("invoked_subagent")) and not bool(t.get("subagent_replied")))
            in_flight = sub_wait or bool(t.get("awaiting_reply")) or bool(t.get("last_planner_had_tools"))
            last_ev_ts = max(raw_turn_ts, int(t.get("last_event_ts") or 0))
            if in_flight:
                if last_ev_ts > 0:
                    in_flight = (ts - last_ev_ts) <= _AGY_INFLIGHT_STALE_SECS
                    if in_flight:
                        inflight_expiry = last_ev_ts + _AGY_INFLIGHT_STALE_SECS + 1
                else:
                    in_flight = sub_wait
            if in_flight:
                any_in_flight = True
                asst_txt = ""
        t["effective_assistant_text"] = asst_txt
        meta_txt = f"tools: {', '.join(t['tools'])}" if t["tools"] else ""
        chash = _turn_content_hash(t["user_text"], asst_txt)
        turn_ts = int(t.get("completed_ts") or t.get("started_ts") or ts)
        if existing_ledger.get(t["turn_key"]) == (idx, chash, t["is_handoff_seed"]):
            continue
        bridge_con.execute(
            """
            INSERT INTO conversation_turn_ledger (
                workspace_norm, source_client, session_id, turn_index, turn_key,
                user_text, assistant_text, meta_text, content_hash, is_handoff_seed, created_at
            ) VALUES (?, 'antigravity', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id, turn_key) DO UPDATE SET
                workspace_norm = excluded.workspace_norm,
                turn_index = excluded.turn_index,
                user_text = excluded.user_text,
                assistant_text = excluded.assistant_text,
                meta_text = excluded.meta_text,
                content_hash = excluded.content_hash,
                is_handoff_seed = excluded.is_handoff_seed,
                created_at = CASE WHEN excluded.created_at > 0 THEN excluded.created_at ELSE conversation_turn_ledger.created_at END
            """,
            (
                ws_norm,
                cid,
                idx,
                t["turn_key"],
                t["user_text"],
                asst_txt,
                meta_txt,
                chash,
                t["is_handoff_seed"],
                turn_ts,
            ),
        )

    total_turns = len(parsed_turns)
    prev_total = int(cached_row["total_turns"] or 0) if cached_row else -1
    effective_rewind = bool(had_rewind or (prev_total > 0 and total_turns < prev_total))
    if effective_rewind:
        last_agy_hash = ""
        if parsed_turns:
            lt = parsed_turns[-1]
            last_agy_hash = _turn_content_hash(lt["user_text"], str(lt.get("effective_assistant_text") or ""))
        bridge_con.execute(
            "UPDATE sync_watermarks SET last_turn_index = MIN(last_turn_index, ?), last_turn_hash = ?, updated_at = ? "
            "WHERE source_client = 'antigravity' AND source_session_id = ? AND last_turn_index >= ?",
            (total_turns, last_agy_hash, ts, cid, total_turns),
        )
    last_rw = rewound_turns[-1] if rewound_turns else {}
    rewind_sig = (
        f"{len(rewound_turns)}:{last_rw.get('rewind_at_line') or last_rw.get('line_no') or 0}:{step_cap}"
        if rewound_turns
        else (f"cap:{step_cap}" if step_cap >= 0 else "")
    )
    tl_payload = {
        "had_rewind": effective_rewind,
        "rewind_sig": rewind_sig,
        "timeline": [
            {
                "is_mirror": bool(t["is_mirror"]),
                "exec_id": str(t["exec_id"] or ""),
                "user_text": str(t["user_text"] or ""),
                "step_idx": t["u_step_idx"],
            }
            for t in all_step_turns
            if int(t.get("is_handoff_seed") or 0) == 0
        ],
        "rewound_users": list(dict.fromkeys(str(rt.get("user_text") or "") for rt in rewound_turns if rt.get("user_text"))),
        "rewound_exec_ids": list(dict.fromkeys(str(rt.get("exec_id") or "") for rt in rewound_turns if rt.get("exec_id"))),
    }
    bridge_con.execute(
        """
        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
        VALUES ('agy_timeline_state', ?, ?, ?, ?)
        ON CONFLICT(source_client, session_id) DO UPDATE SET
            source_marker = excluded.source_marker,
            total_turns = excluded.total_turns,
            updated_at = excluded.updated_at
        """,
        (
            cid,
            json.dumps(tl_payload, ensure_ascii=False, separators=(",", ":")),
            1 if effective_rewind else 0,
            ts,
        ),
    )
    marker_stored = f"{marker}|inf=1:{inflight_expiry}" if any_in_flight else f"{marker}|inf=0"
    bridge_con.execute(
        """
        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
        VALUES ('antigravity', ?, ?, ?, ?)
        ON CONFLICT(source_client, session_id) DO UPDATE SET
            source_marker = excluded.source_marker,
            total_turns = excluded.total_turns,
            updated_at = excluded.updated_at
        """,
        (cid, marker_stored, total_turns, ts),
    )
    bridge_con.commit()

    return {
        "conversation_id": cid,
        "total_turns": total_turns,
        "real_turns": real_turns_count,
        "changed": total_turns != prev_total or real_turns_count > 0,
        "cached": False,
        "in_flight": any_in_flight,
    }


def compute_codex_to_agy_delta(
    bridge_con: sqlite3.Connection,
    cwd: str,
    agy_conversation_id: str,
    advance_watermark: bool = True,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Return formatted delta of new Codex turns & Codex memories unconsumed by agy_conversation_id."""
    agy_id = (agy_conversation_id or "").strip()
    if not agy_id:
        return {"text": "", "turns_count": 0, "memories_count": 0, "codex_thread_id": ""}

    codex_tid = _resolve_partner_codex_id(bridge_con, cwd, agy_id, isolate_owned_mirrors=True)
    if not codex_tid:
        return {"text": "", "turns_count": 0, "memories_count": 0, "codex_thread_id": ""}

    # Ensure bound conversations register an exact 1:1 row without hijacking mirrors owned by another conversation
    if cwd:
        existing_exact = bridge_con.execute(
            "SELECT 1 FROM session_bindings WHERE workspace_norm = ? AND agy_conversation_id = ?",
            (normalize_path(cwd), agy_id),
        ).fetchone()
        if not existing_exact:
            upsert_binding(
                bridge_con,
                workspace=cwd,
                codex_thread_id=codex_tid,
                agy_conversation_id=agy_id,
                notes="Auto-bound on Antigravity PreInvocation",
                update_workspace_default=False,
            )

    ingest_res = ingest_codex_thread_turns(bridge_con, codex_tid, cwd)
    total_turns = int(ingest_res.get("total_turns") or 0)

    last_turn, last_mem_ts, last_hash = _get_watermark(
        bridge_con, "antigravity", agy_id, "codex", codex_tid
    )

    # Guard for legacy prompt-seeded mirrors without a watermark row (never skip empty 'silent' mirrors)
    if last_turn == 0 and total_turns > 0:
        mrow = bridge_con.execute(
            "SELECT synced_source_updated_at, seed_mode FROM agy_mirrors WHERE codex_thread_id = ? AND agy_conversation_id = ?",
            (codex_tid, agy_id),
        ).fetchone()
        if mrow and int(mrow["synced_source_updated_at"] or 0) > 0 and str(mrow["seed_mode"] or "handoff") != "silent":
            max_r = bridge_con.execute(
                "SELECT turn_index, content_hash FROM conversation_turn_ledger "
                "WHERE source_client = 'codex' AND session_id = ? ORDER BY turn_index DESC LIMIT 1",
                (codex_tid,),
            ).fetchone()
            base_idx = int(max_r["turn_index"]) if max_r else total_turns
            base_hash = str(max_r["content_hash"] or "") if max_r else ""
            _set_watermark(bridge_con, "antigravity", agy_id, "codex", codex_tid, base_idx, now_ts(), base_hash)
            return {
                "text": "",
                "user_markdown": "",
                "turns_count": 0,
                "memories_count": 0,
                "codex_thread_id": codex_tid,
                "baseline_initialized": True,
            }

    raw_turn_rows = bridge_con.execute(
        "SELECT turn_index, turn_key, user_text, assistant_text, meta_text, content_hash, created_at, is_handoff_seed "
        "FROM conversation_turn_ledger "
        "WHERE source_client = 'codex' AND session_id = ? "
        "AND (turn_index > ? OR (turn_index = ? AND content_hash != ? AND content_hash != '')) "
        "ORDER BY turn_index ASC",
        (codex_tid, last_turn, last_turn, last_hash),
    ).fetchall()
    turn_rows = [
        r
        for r in raw_turn_rows
        if not _is_self_agy_mirror_turn_key(str(r["turn_key"] or ""), agy_id)
        and not (int(r["is_handoff_seed"] or 0) != 0 and "agy_mirror_" not in str(r["turn_key"] or ""))
    ]

    mem_rows = bridge_con.execute(
        "SELECT title, category, content, updated_at FROM shared_memories "
        "WHERE (related_codex_thread_id = ? OR related_agy_conversation_id = ?) "
        "AND source_client LIKE '%codex%' "
        "AND category NOT IN ('codex_session', 'workspace_index', 'agy_session') "
        "AND updated_at > ? "
        "ORDER BY updated_at ASC",
        (codex_tid, agy_id, last_mem_ts),
    ).fetchall()
    native_mems: list[dict[str, Any]] = []

    if not turn_rows and not mem_rows and not native_mems:
        return {"text": "", "user_markdown": "", "turns_count": 0, "memories_count": 0, "codex_thread_id": codex_tid}

    header_parts = [
        "[Codex 同会话实时增量上下文自动注入]",
        f"- 来源 Codex 会话: `{codex_tid}`（全量归档 `{TRANSCRIPTS_DIR / (codex_tid + '.md')}`）",
    ]
    ui_parts = [
        f"### 🔄 Codex 会话同步输出（`{codex_tid[:8]}...`）",
    ]
    mem_parts: list[str] = []
    if native_mems:
        mem_parts.append("- Codex 原生提炼记忆摘要：")
        for nm in native_mems:
            mem_parts.append(f"  - **{nm['title']}**: {truncate_text(nm['rollout_summary'], 350)}")

    max_mem_seen = last_mem_ts
    if mem_rows:
        mem_parts.append(f"- 新增共享记忆 {len(mem_rows)} 条：")
        ui_parts.append("**新增共享记忆:**")
        for mr in mem_rows:
            uts = int(mr["updated_at"] or 0)
            if uts > max_mem_seen:
                max_mem_seen = uts
            mem_parts.append(f"  - [{mr['category']}] **{mr['title']}**: {truncate_text(mr['content'], 800)}")
            ui_parts.append(f"- [{mr['category']}] **{mr['title']}**: {truncate_text(mr['content'], 500)}")

    max_turn_seen = last_turn
    max_hash_seen = last_hash
    turn_blocks: list[str] = []
    if turn_rows:
        for r in turn_rows:
            t_idx = int(r["turn_index"])
            if t_idx > max_turn_seen:
                max_turn_seen = t_idx
                max_hash_seen = str(r["content_hash"] or "")
            elif t_idx == max_turn_seen and r["content_hash"]:
                max_hash_seen = str(r["content_hash"] or "")
            ts_str = fmt_ts(r["created_at"])
            ts_sfx = f" ({ts_str})" if ts_str else ""
            t_lines = [f"  ### Turn {t_idx}{ts_sfx}"]
            ui_parts.append(f"#### Turn {t_idx}{ts_sfx}")
            if r["user_text"]:
                t_lines.append(f"  USER: {truncate_text(r['user_text'], 1200)}")
                ui_parts.append(f"**User:** {truncate_text(r['user_text'], 600)}")
            elif r["assistant_text"] and t_idx > 1:
                prev_r = bridge_con.execute(
                    "SELECT user_text, assistant_text FROM conversation_turn_ledger "
                    "WHERE source_client = 'codex' AND session_id = ? AND turn_index = ?",
                    (codex_tid, t_idx - 1),
                ).fetchone()
                if prev_r and (prev_r["user_text"] or "").strip() and not (prev_r["assistant_text"] or "").strip():
                    prev_u = truncate_text((prev_r["user_text"] or "").strip(), 400)
                    t_lines.append(f"  USER (续接上一轮 Turn {t_idx - 1} 恢复执行): {prev_u}")
                    ui_parts.append(f"**User (续接上一轮恢复执行):** {prev_u}")
                else:
                    t_lines.append("  USER: *(续接执行 / Continuation)*")
                    ui_parts.append("**User:** *(续接执行 / Continuation)*")
            if r["meta_text"]:
                t_lines.append(f"  [{truncate_text(r['meta_text'], 400)}]")
            if r["assistant_text"]:
                clean_a = _strip_next_step_suggestions(r["assistant_text"])
                t_lines.append(f"  CODEX: {truncate_text(clean_a, 2500)}")
                ui_parts.append(f"**Codex:**\n{truncate_text(clean_a, 3000)}")
            turn_blocks.append("\n".join(t_lines))

    # Pack most recent turns first inside max_chars so long silent threads retain latest state
    overhead_len = sum(len(x) + 1 for x in header_parts + mem_parts) + 200
    turn_budget = max(2000, max_chars - overhead_len)
    kept_blocks: list[str] = []
    used_len = 0
    for blk in reversed(turn_blocks):
        blen = len(blk) + 1
        if used_len + blen > turn_budget and kept_blocks:
            break
        kept_blocks.append(blk)
        used_len += blen
    kept_blocks.reverse()

    parts = list(header_parts)
    if turn_rows:
        omitted = len(turn_blocks) - len(kept_blocks)
        note = f"（已优先保留最近 {len(kept_blocks)} 轮，更早 {omitted} 轮见全量归档）" if omitted > 0 else ""
        parts.append(f"- 新增/更新 Codex 对话 {len(turn_rows)} 轮（Turn {turn_rows[0]['turn_index']}–{turn_rows[-1]['turn_index']}）{note}：")
        parts.extend(kept_blocks)
        last_cr = turn_rows[-1]
        last_cu = truncate_text(" ".join(str(last_cr["user_text"] or "").split()), 300)
        if last_cu:
            parts.append(
                f"- 【时序锚点】：在本轮提问之前，用户在 ChatGPT/Codex 端向你提出的最新一轮问题是：`{last_cu}`（{fmt_ts(last_cr['created_at'])}），请将其视为同一会话中紧接在前的上下文直接衔接。"
            )
        # Dual-client concurrent/interleaved time-window overlap detection
        agy_latest = bridge_con.execute(
            "SELECT turn_index, user_text, created_at FROM conversation_turn_ledger "
            "WHERE source_client = 'antigravity' AND session_id = ? AND is_handoff_seed = 0 AND TRIM(user_text) != '' "
            "ORDER BY turn_index DESC LIMIT 1",
            (agy_id,),
        ).fetchone()
        if agy_latest:
            c_first_ts = int(turn_rows[0]["created_at"] or 0)
            c_last_ts = int(last_cr["created_at"] or 0)
            a_last_ts = int(agy_latest["created_at"] or 0)
            if a_last_ts > 0 and c_last_ts > 0 and (a_last_ts >= c_first_ts - 5 or abs(c_last_ts - a_last_ts) <= 90):
                agy_u = truncate_text(" ".join(str(agy_latest["user_text"] or "").split()), 240)
                if c_last_ts >= a_last_ts:
                    conc_line = (
                        f"  - [双端并发/交错时序校准]：Antigravity 轮次 `{agy_u}` ({fmt_ts(a_last_ts)}) 与 ChatGPT 轮次 `{last_cu}` ({fmt_ts(c_last_ts)}) 在相近时间窗并发发生；按真实时间戳先后，**`{last_cu}` 为更晚发生的最新提问**，二者均为同一会话有效上下文。"
                    )
                else:
                    conc_line = (
                        f"  - [双端并发/交错时序校准]：ChatGPT 轮次 `{last_cu}` ({fmt_ts(c_last_ts)}) 与 Antigravity 轮次 `{agy_u}` ({fmt_ts(a_last_ts)}) 在相近时间窗并发发生；按真实时间戳先后，**`{agy_u}` 为更晚发生的最新提问**，`{last_cu}` 为其并发前序提问。"
                    )
                parts.append(conc_line)
                ui_parts.append(conc_line.strip())
    if turn_rows:
        ram_mat_row = bridge_con.execute(
            "SELECT total_turns FROM source_versions WHERE source_client = 'agy_ui_materialized_ram' AND session_id = ?",
            (agy_id,),
        ).fetchone()
        ram_mat_turn = int(ram_mat_row["total_turns"] or 0) if ram_mat_row else 0
        unrendered_rows = [r for r in turn_rows if int(r["turn_index"]) > ram_mat_turn]
        if unrendered_rows:
            preview_lines = ["[界面可视同步回显要求 — 必须输出在本次正式回答最顶部]"]
            preview_lines.append(
                "以下 ChatGPT/Codex 端对话轮次是在你上次回复之后新增的，且尚未渲染到当前 Antigravity 聊天窗口中；"
                "请在正式回答用户问题前，先用如下精简引用卡片展示同步记录（不要遗漏用户提问与结论）："
            )
            for ur in unrendered_rows[-3:]:
                ut = truncate_text(" ".join(str(ur["user_text"] or "").split()), 240)
                at = truncate_text(_strip_next_step_suggestions(str(ur["assistant_text"] or "")), 400)
                preview_lines.append(f"> 🔄 **ChatGPT Turn #{ur['turn_index']}** | **问**: {ut}")
                if at:
                    preview_lines.append(f"> **答**: {at}")
            parts.append("\n".join(preview_lines))
    parts.extend(mem_parts)

    delta_text = truncate_text("\n".join(parts), max_chars)
    user_markdown = truncate_text("\n\n".join(ui_parts), max_chars)
    if advance_watermark:
        _set_watermark(
            bridge_con,
            "antigravity",
            agy_id,
            "codex",
            codex_tid,
            max_turn_seen,
            max_mem_seen,
            max_hash_seen,
        )

    return {
        "text": delta_text,
        "user_markdown": user_markdown,
        "turns_count": len(turn_rows),
        "memories_count": len(mem_rows),
        "codex_thread_id": codex_tid,
        "max_turn_index": max_turn_seen,
        "max_turn_hash": max_hash_seen,
        "max_mem_ts": max_mem_seen,
    }


_BRIDGE_CONTROL_TOOL_TOKENS = (
    "codex_queue",
    "sync_session_lifecycle",
    "chatgpt_router_panel",
    "app_set_route_mode",
    "codex_sync_workspace",
)
_FORK_COLLAB_META_TOKENS = (
    "codex_fork_run",
    "invoke_subagent(chatgpt fork collaborator",
    "invoke_subagent(codex monitor",
)


def _is_codex_delegation_echo_turn(user_text: str, assistant_text: str, meta_text: str) -> bool:
    """Return True if an Antigravity turn was a legacy Codex delegation echo or a bridge control/sync turn.

    v3.9.6 rules (in order):
      1. Pure routing/control turns (`/chatgpt on|off|status|<prompt>`, `codex同步`) -> echo.
      2. Legacy direct `codex_run` on the bound thread (Codex already recorded that turn) -> echo, even if
         fork-collab subagent tokens also appear in the same turn's tool metadata.
      3. Same-turn fork collaboration (`codex_fork_run` / `invoke_subagent(ChatGPT Fork Collaborator)`) is a REAL
         unified Q&A turn (nothing was written into main_tid) -> never echo, even alongside other bridge tools.
      4. Only explicit bridge CONTROL tools make a turn an echo (informational bridge tools such as
         `workspace_brief` / `shared_memory_save` / `codex_read_thread` no longer drop real Q&A turns).
    """
    u = (user_text or "").strip()
    a = (assistant_text or "").strip()
    m = (meta_text or "").lower()
    u_low = u.lower()
    if u_low in ("codex同步", "同步codex", "同步会话", "codex sync", "codex sync workspace"):
        return True
    cmd_kind, _ = _parse_route_command(u)
    if cmd_kind in ("set_chatgpt", "set_gemini", "status", "once_chatgpt"):
        return True
    used_invoke_subagent = "invoke_subagent" in m
    if "codex_run" in m:
        return True
    if any(tok in m for tok in _FORK_COLLAB_META_TOKENS):
        return False
    if any(tok in m for tok in _BRIDGE_CONTROL_TOOL_TOKENS):
        return True
    bridge_banners = (
        "### 同步状态概览",
        "已完成 Codex 桌面端工作空间会话同步",
        "已切换为 **ChatGPT (Codex) 直通模式**",
        "已切回 **Antigravity (Gemini) 原生模式**",
        "当前问答模型路由状态",
    )
    if any(tok in a for tok in bridge_banners):
        return True
    if len(u) <= 120 and not used_invoke_subagent:
        echo_markers = (
            "已成功通过桥接调度 Codex",
            "Codex 执行全过程追踪",
            "Codex 回复:",
            "Codex 回复：",
            "codex_queue",
        )
        if ("调用codex" in u_low or "让codex" in u_low or "用codex" in u_low) and any(tok in a for tok in echo_markers):
            return True
    return False


def _mark_codex_queue_inflight(bridge_con: sqlite3.Connection | None, thread_id: str) -> None:
    """Record a short-lived marker so Codex Desktop UserPromptSubmit hook skips injecting context on forwarded prompts."""
    tid = (thread_id or "").strip()
    if not tid:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        ts_val = now_ts()
        con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('codex_queue_inflight', ?, ?, 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                updated_at = excluded.updated_at
            """,
            (tid, str(ts_val), ts_val),
        )
        con.commit()
    except Exception as exc:
        log_err(f"Warning: _mark_codex_queue_inflight failed for {tid}: {exc}")
    finally:
        if own_con is not None:
            own_con.close()


def _consume_codex_queue_inflight(bridge_con: sqlite3.Connection, thread_id: str, max_age_s: int = 20) -> bool:
    tid = (thread_id or "").strip()
    if not tid:
        return False
    row = bridge_con.execute(
        "SELECT updated_at FROM source_versions WHERE source_client = 'codex_queue_inflight' AND session_id = ?",
        (tid,),
    ).fetchone()
    if not row:
        return False
    bridge_con.execute(
        "DELETE FROM source_versions WHERE source_client = 'codex_queue_inflight' AND session_id = ?",
        (tid,),
    )
    bridge_con.commit()
    return (now_ts() - int(row["updated_at"] or 0)) <= max_age_s


def _get_clamped_agy_watermark(
    bridge_con: sqlite3.Connection,
    codex_thread_id: str,
    partner_agy: str,
) -> tuple[int, int, str]:
    wm_src = partner_agy or "__workspace__"
    last_turn, last_mem_ts, last_hash = _get_watermark(
        bridge_con, "codex", codex_thread_id, "antigravity", wm_src
    )
    if last_turn > 0 and partner_agy:
        max_row = bridge_con.execute(
            "SELECT MAX(turn_index) AS max_idx FROM conversation_turn_ledger "
            "WHERE source_client = 'antigravity' AND session_id = ?",
            (partner_agy,),
        ).fetchone()
        max_idx = int(max_row["max_idx"] or 0) if max_row else 0
        if last_turn > max_idx:
            _set_watermark(
                bridge_con,
                "codex",
                codex_thread_id,
                "antigravity",
                partner_agy,
                0,
                last_mem_ts,
                "",
                allow_decrease=True,
            )
            return (0, last_mem_ts, "")
    return (last_turn, last_mem_ts, last_hash)


def compute_agy_to_codex_delta(
    bridge_con: sqlite3.Connection,
    cwd: str,
    codex_thread_id: str,
    agy_conversation_id: str = "",
    advance_watermark: bool = True,
    exclude_incomplete_user_only: bool = False,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Return formatted delta of new Antigravity turns & memories unconsumed by codex_thread_id."""
    tid = (codex_thread_id or "").strip()
    if not tid:
        return {"text": "", "turns_count": 0, "memories_count": 0, "agy_conversation_id": ""}

    partner_agy = _resolve_partner_agy_id(bridge_con, cwd, tid, agy_conversation_id)
    if partner_agy:
        ingest_agy_transcript_turns(bridge_con, partner_agy, cwd)

    last_turn, last_mem_ts, last_hash = _get_clamped_agy_watermark(bridge_con, tid, partner_agy)

    turn_rows: list[sqlite3.Row] = []
    if partner_agy:
        sql = (
            "SELECT turn_index, user_text, assistant_text, meta_text, content_hash, created_at "
            "FROM conversation_turn_ledger "
            "WHERE source_client = 'antigravity' AND session_id = ? "
            "AND is_handoff_seed = 0 "
            "AND (turn_index > ? OR (turn_index = ? AND content_hash != ? AND content_hash != ''))"
        )
        if exclude_incomplete_user_only:
            sql += " AND TRIM(assistant_text) != ''"
        sql += " ORDER BY turn_index ASC"
        turn_rows = bridge_con.execute(sql, (partner_agy, last_turn, last_turn, last_hash)).fetchall()

    mem_rows = bridge_con.execute(
        "SELECT title, category, content, updated_at FROM shared_memories "
        "WHERE (related_codex_thread_id = ? OR (related_agy_conversation_id != '' AND related_agy_conversation_id = ?)) "
        "AND source_client LIKE '%antigravity%' "
        "AND category NOT IN ('codex_session', 'workspace_index', 'agy_session') "
        "AND updated_at > ? "
        "ORDER BY updated_at ASC",
        (tid, partner_agy, last_mem_ts),
    ).fetchall()

    max_turn_seen = last_turn
    max_hash_seen = last_hash
    kept_turn_rows: list[sqlite3.Row] = []
    skipped_echo_turns = 0
    for r in turn_rows:
        t_idx = int(r["turn_index"])
        if t_idx > max_turn_seen:
            max_turn_seen = t_idx
            max_hash_seen = str(r["content_hash"] or "")
        elif t_idx == max_turn_seen and r["content_hash"]:
            max_hash_seen = str(r["content_hash"] or "")
        if _is_codex_delegation_echo_turn(r["user_text"] or "", r["assistant_text"] or "", r["meta_text"] or ""):
            skipped_echo_turns += 1
            continue
        kept_turn_rows.append(r)

    pending_file = TRANSCRIPTS_DIR / f"pending_for_codex_{tid}.md"
    if not kept_turn_rows and not mem_rows:
        if advance_watermark:
            if max_turn_seen > last_turn or (max_turn_seen == last_turn and max_hash_seen != last_hash):
                _set_watermark(
                    bridge_con,
                    "codex",
                    tid,
                    "antigravity",
                    partner_agy or "__workspace__",
                    max_turn_seen,
                    last_mem_ts,
                    max_hash_seen,
                )
            if pending_file.exists():
                try:
                    pending_file.unlink()
                except Exception:
                    pass
        return {
            "text": "",
            "turns_count": 0,
            "memories_count": 0,
            "skipped_echo_turns": skipped_echo_turns,
            "agy_conversation_id": partner_agy,
            "max_turn_index": max_turn_seen,
            "max_turn_hash": max_hash_seen,
            "max_mem_ts": last_mem_ts,
        }

    parts = [
        "<unified_session_history_sync>",
        "[同一会话跨端实时记忆同步 — 你的真实历史对话更新]",
        f"- 说明: Antigravity 侧与本 Codex 会话（绑定源 `{partner_agy or '(workspace shared memory)'}`）共享同一会话记忆与连续身份。以下轮次**在时间线上发生在上面那些更早消息之后、且紧接在本轮用户最新提问之前**。",
    ]
    if kept_turn_rows:
        parts.append(
            f"- 刚完成的同步对话 {len(kept_turn_rows)} 轮"
            f"（同步轮次 #{kept_turn_rows[0]['turn_index']}–#{kept_turn_rows[-1]['turn_index']}）："
        )
        for r in kept_turn_rows:
            t_idx = int(r["turn_index"])
            ts_str = fmt_ts(r["created_at"])
            ts_sfx = f" | {ts_str}" if ts_str else ""
            parts.append(f"  ### [同会话最新历史轮次 #{t_idx}{ts_sfx}]")
            if r["user_text"]:
                parts.append(f"  用户 (USER) 问你: {truncate_text(r['user_text'], 1200)}")
            if r["assistant_text"]:
                clean_a = _strip_next_step_suggestions(r["assistant_text"])
                parts.append(f"  你的回答 (ASSISTANT): {truncate_text(clean_a, 2200)}")

    max_mem_seen = last_mem_ts
    if mem_rows:
        parts.append(f"- 新增共享记忆 {len(mem_rows)} 条：")
        for mr in mem_rows:
            uts = int(mr["updated_at"] or 0)
            if uts > max_mem_seen:
                max_mem_seen = uts
            parts.append(f"  - [{mr['category']}] **{mr['title']}**: {truncate_text(mr['content'], 800)}")

    if kept_turn_rows:
        latest_r = kept_turn_rows[-1]
        latest_u = truncate_text(" ".join(str(latest_r["user_text"] or "").split()), 400)
        latest_a = truncate_text(" ".join(_strip_next_step_suggestions(str(latest_r["assistant_text"] or "")).split()), 400)
        latest_ts = fmt_ts(latest_r["created_at"])
        parts.extend([
            "- 【强制时序与身份锚点】：",
            "  1. 本条开发者消息由外部 Hook 在用户提交本轮问题后追加注入，因此**这里列出的轮次才是时间上最新发生的真实历史**（比消息流前文中更早的对话更晚发生）。",
            f"  2. 在用户本轮提问之前，**用户向你提出的最新一轮（上一个）问题是**：`“{latest_u}”`" + (f"（时间: `{latest_ts}`）" if latest_ts else "") + f"；你当时的回答摘要：`“{latest_a}”`。",
            f"  3. 若用户本轮询问“我问你的上一个问题是什么”、“刚才我们聊了什么”或基于上文追问，**必须明确回答 `“{latest_u}”`** 并基于上述最新轮次直接延续作答，严禁回答更早的历史问题或声称不记得。",
        ])
        # Dual-client concurrent/interleaved time-window overlap detection
        codex_latest = bridge_con.execute(
            "SELECT turn_index, user_text, created_at FROM conversation_turn_ledger "
            "WHERE source_client = 'codex' AND session_id = ? AND is_handoff_seed = 0 AND TRIM(user_text) != '' "
            "ORDER BY turn_index DESC LIMIT 1",
            (tid,),
        ).fetchone()
        if codex_latest:
            a_first_ts = int(kept_turn_rows[0]["created_at"] or 0)
            a_last_ts = int(latest_r["created_at"] or 0)
            c_last_ts = int(codex_latest["created_at"] or 0)
            if c_last_ts > 0 and a_last_ts > 0 and (c_last_ts >= a_first_ts - 5 or abs(a_last_ts - c_last_ts) <= 90):
                codex_u = truncate_text(" ".join(str(codex_latest["user_text"] or "").split()), 240)
                if a_last_ts >= c_last_ts:
                    parts.append(
                        f"  4. [双端并发/交错时序校准]：Codex 轮次 `“{codex_u}”` ({fmt_ts(c_last_ts)}) 与 Antigravity 轮次 `“{latest_u}”` ({latest_ts}) 处于同一并发时间窗；按真实壁钟时间，**`“{latest_u}”` 晚于前者完成，为紧接本轮之前的最新一问**，二者请一并保留上下文。"
                    )
                else:
                    parts.append(
                        f"  4. [双端并发/交错时序校准]：Antigravity 轮次 `“{latest_u}”` ({latest_ts}) 与 Codex 轮次 `“{codex_u}”` ({fmt_ts(c_last_ts)}) 处于同一并发时间窗；按真实壁钟时间，**`“{codex_u}”` 更新，Antigravity 轮次为其并发前序问答**。"
                    )
    parts.append("</unified_session_history_sync>")

    delta_text = truncate_text("\n".join(parts), max_chars)
    if advance_watermark:
        _set_watermark(
            bridge_con,
            "codex",
            tid,
            "antigravity",
            partner_agy or "__workspace__",
            max_turn_seen,
            max_mem_seen,
            max_hash_seen,
        )
        if pending_file.exists():
            try:
                pending_file.unlink()
            except Exception:
                pass
    else:
        TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        pending_file.write_text(delta_text, encoding="utf-8")

    return {
        "text": delta_text,
        "turns_count": len(kept_turn_rows),
        "memories_count": len(mem_rows),
        "skipped_echo_turns": skipped_echo_turns,
        "agy_conversation_id": partner_agy,
        "max_turn_index": max_turn_seen,
        "max_turn_hash": max_hash_seen,
        "max_mem_ts": max_mem_seen,
        "pending_file": str(pending_file),
    }


def _reconcile_codex_rollout_ordinals(thread_id: str, rollout_file: Path | None = None) -> dict[str, Any]:
    """Ensure rollout JSONL `ordinal` values are strictly monotonic and match `thread_history_1.sqlite`."""
    tid = (thread_id or "").strip()
    if not tid:
        return {"ok": False, "reconciled": False, "reason": "missing_thread_id"}
    rf = rollout_file
    if rf is None:
        segs = [s for s in _list_rollout_segments(tid) if s.suffix == ".jsonl" and s.exists()]
        if segs:
            rf = segs[-1]
    if rf is None or not rf.exists():
        return {"ok": False, "reconciled": False, "reason": "missing_rollout"}
    if _is_codex_thread_turn_in_progress(tid, rf):
        return {"ok": True, "reconciled": False, "reason": "turn_in_progress"}

    try:
        raw_lines = rf.read_bytes().splitlines(keepends=True)
    except OSError as exc:
        return {"ok": False, "reconciled": False, "error": str(exc)}

    base_ord = 0
    is_hb_seg = False
    if raw_lines:
        try:
            obj0 = json.loads(raw_lines[0].decode("utf-8", errors="replace"))
            if isinstance(obj0, dict) and obj0.get("type") == "session_meta":
                pay0 = obj0.get("payload") or {}
                if isinstance(pay0, dict) and isinstance(pay0.get("history_base"), dict):
                    is_hb_seg = True
                    hb_end = pay0["history_base"].get("end_ordinal_exclusive")
                    if isinstance(hb_end, int):
                        base_ord = hb_end
                if isinstance(obj0.get("ordinal"), int) and int(obj0["ordinal"]) > base_ord:
                    base_ord = int(obj0["ordinal"])
        except Exception:
            pass

    prev_ord = base_ord - 1
    needs_fix = False
    for raw_b in raw_lines:
        if b'"ordinal"' not in raw_b:
            continue
        try:
            obj = json.loads(raw_b.decode("utf-8", errors="replace"))
        except Exception:
            continue
        cur_ord = obj.get("ordinal")
        if isinstance(cur_ord, int):
            if cur_ord <= prev_ord:
                needs_fix = True
                break
            prev_ord = cur_ord
    if not needs_fix:
        return {"ok": True, "reconciled": False, "lines": len(raw_lines)}

    out_chunks: list[bytes] = []
    cur_byte = 0
    ord_idx = base_ord
    turn_spans: dict[str, list[int]] = {}
    item_ords: list[tuple[int, int, str, str]] = []
    for raw_b in raw_lines:
        s = raw_b.decode("utf-8", errors="replace").strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except Exception:
            b_keep = s.encode("utf-8") + b"\n"
            cur_byte += len(b_keep)
            out_chunks.append(b_keep)
            continue
        if isinstance(obj, dict) and "ordinal" in obj:
            obj["ordinal"] = ord_idx
        line_start = cur_byte
        b_out = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        out_chunks.append(b_out)
        cur_byte += len(b_out)
        line_end = cur_byte

        if isinstance(obj, dict) and obj.get("type") == "event_msg":
            pay = obj.get("payload") or {}
            pt = pay.get("type") if isinstance(pay, dict) else None
            turn_id = str(pay.get("turn_id") or "") if isinstance(pay, dict) else ""
            if turn_id:
                if pt == "task_started":
                    turn_spans[turn_id] = [ord_idx, line_start, ord_idx, line_end]
                elif pt == "item_completed":
                    if turn_id in turn_spans:
                        turn_spans[turn_id][2] = ord_idx
                        turn_spans[turn_id][3] = line_end
                    it = pay.get("item") if isinstance(pay.get("item"), dict) else {}
                    item_id = str(it.get("id") or "")
                    if item_id:
                        item_ords.append((ord_idx, ord_idx, tid, item_id))
                elif pt in ("task_complete", "turn_aborted", "task_aborted") and turn_id in turn_spans:
                    turn_spans[turn_id][2] = ord_idx
                    turn_spans[turn_id][3] = line_end
        ord_idx += 1

    try:
        rf.write_bytes(b"".join(out_chunks))
    except OSError as exc:
        return {"ok": False, "reconciled": False, "error": str(exc)}

    if CODEX_HISTORY_DB.exists() and not is_hb_seg:
        try:
            con_hw = sqlite3.connect(str(CODEX_HISTORY_DB), timeout=5.0)
            try:
                con_hw.execute("PRAGMA busy_timeout=5000")
                if turn_spans:
                    con_hw.executemany(
                        "UPDATE thread_turns SET rollout_ordinal = ?, rollout_byte_offset = ?, "
                        "rollout_end_ordinal = ?, rollout_end_byte_offset = ? "
                        "WHERE thread_id = ? AND turn_id = ?",
                        [(sp[0], sp[1], sp[2], sp[3], tid, t_id) for t_id, sp in turn_spans.items()],
                    )
                if item_ords:
                    con_hw.executemany(
                        "UPDATE thread_items SET rollout_ordinal = ?, updated_at_ordinal = ? "
                        "WHERE thread_id = ? AND item_id = ?",
                        item_ords,
                    )
                con_hw.execute(
                    "UPDATE thread_history_projection_state SET next_rollout_byte_offset = ?, next_rollout_ordinal = ? "
                    "WHERE thread_id = ?",
                    (cur_byte, ord_idx, tid),
                )
                con_hw.commit()
            finally:
                con_hw.close()
        except Exception as exc:
            log_err(f"Warning: updating thread_history_1.sqlite after ordinal reconcile failed: {exc}")

    return {"ok": True, "reconciled": True, "lines": ord_idx, "bytes": cur_byte}


def _find_turn_cut_in_jsonl(fp: Path, target_turn_id: str) -> tuple[int, int] | None:
    """Return `(byte_offset, ordinal)` of the first JSONL record belonging to `target_turn_id` in `fp`."""
    try:
        raw_lines = fp.read_bytes().splitlines(keepends=True)
    except OSError:
        return None
    target_b = target_turn_id.encode("utf-8", errors="replace")
    byte_off = 0
    for idx, raw_b in enumerate(raw_lines):
        if target_b in raw_b:
            try:
                obj = json.loads(raw_b.decode("utf-8", errors="replace"))
                if isinstance(obj, dict):
                    pay = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                    l_tid = str(pay.get("turn_id") or "")
                    if not l_tid and isinstance(pay.get("turn_attribution"), dict):
                        l_tid = str(pay["turn_attribution"].get("turn_id") or "")
                    if l_tid == target_turn_id:
                        l_ord = int(obj["ordinal"]) if isinstance(obj.get("ordinal"), int) else idx
                        return (byte_off, l_ord)
            except Exception:
                pass
        byte_off += len(raw_b)
    return None


def _prune_thread_history_after_rpc_revert(thread_id: str, before_turn_id: str, new_rollout_path: str = "") -> int:
    """v3.9.6: After an unlocked `thread/revert` RPC (which starts a `history_base` segment), drop stale reverted
    rows (`rollout_ordinal >= end_ordinal_exclusive`) from `thread_history_1.sqlite` so no reverted turn lingers."""
    tid = (thread_id or "").strip()
    if not tid or not CODEX_HISTORY_DB.exists():
        return 0
    cut_ord: int | None = None
    rp = Path(strip_win_extended_prefix(new_rollout_path or "")) if new_rollout_path else None
    if rp is not None and rp.exists() and rp.suffix == ".jsonl":
        try:
            with rp.open("rb") as fh:
                first_b = fh.readline()
            if b'"history_base"' in first_b:
                meta_obj = json.loads(first_b.decode("utf-8", errors="replace"))
                hb_o = (meta_obj.get("payload") or {}).get("history_base") if isinstance(meta_obj, dict) else None
                if isinstance(hb_o, dict) and isinstance(hb_o.get("end_ordinal_exclusive"), int):
                    cut_ord = int(hb_o["end_ordinal_exclusive"])
            elif f"{tid.lower()}_" in rp.stem.lower():
                # v3.9.9: `1 -> 0` branched revert segment has no `history_base` -> prune all prior turns (`ordinal >= 0`)
                cut_ord = 0
        except Exception as exc:
            log_err(f"Warning: reading history_base header of {rp} failed: {exc}")
    removed = 0
    try:
        con_hw = sqlite3.connect(str(CODEX_HISTORY_DB), timeout=5.0)
        try:
            con_hw.execute("PRAGMA busy_timeout=5000")
            if cut_ord is None and before_turn_id:
                row = con_hw.execute(
                    "SELECT rollout_ordinal FROM thread_turns WHERE thread_id = ? AND turn_id = ?",
                    (tid, before_turn_id),
                ).fetchone()
                if row and row[0] is not None:
                    cut_ord = int(row[0])
            if cut_ord is None:
                return 0
            removed += con_hw.execute(
                "DELETE FROM thread_items WHERE thread_id = ? AND rollout_ordinal >= ?", (tid, cut_ord)
            ).rowcount or 0
            removed += con_hw.execute(
                "DELETE FROM thread_turns WHERE thread_id = ? AND rollout_ordinal >= ?", (tid, cut_ord)
            ).rowcount or 0
            con_hw.commit()
        finally:
            con_hw.close()
    except Exception as exc:
        log_err(f"Warning: pruning thread_history_1 after RPC revert failed for {tid}: {exc}")
    return removed


def codex_revert_from_turn(
    bridge_con: sqlite3.Connection,
    thread_id: str,
    before_turn_id: str,
    cwd: str = "",
    suppress_revert_flag: bool = False,
) -> dict[str, Any]:
    """Revert `thread_id` in Codex to the state strictly before `before_turn_id` (both unlocked RPC & writer-locked disk paths).

    v3.9.7: Agy-initiated reverts (reconcile_agy_rollback_to_codex) pass `suppress_revert_flag=True` so the resulting
    ledger prune never raises `codex_revert_state` (no echo Codex->Agy `needs_inplace_rebuild`)."""
    tid = (thread_id or "").strip()
    b_tid = (before_turn_id or "").strip()
    if not tid or not b_tid:
        return {"ok": False, "reverted": False}

    pre_turn_ids = {
        str(r["turn_key"]).split("_", 2)[2]
        for r in bridge_con.execute(
            "SELECT turn_key FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ?",
            (tid,),
        ).fetchall()
        if str(r["turn_key"]).count("_") >= 2
    }

    used_rpc = False
    reverted_ok = False
    if not is_codex_thread_writer_locked(tid):
        try:
            with _CodexAppServerClient() as rpc:
                rpc.call("thread/resume", {"threadId": tid})
                rev_res = rpc.call("thread/revert", {"threadId": tid, "beforeTurnId": b_tid})
                new_rp = strip_win_extended_prefix(str(((rev_res.get("thread") or {}).get("path")) or "")).strip()
                if new_rp and CODEX_STATE_DB.exists():
                    con_sw = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
                    try:
                        con_sw.execute("PRAGMA busy_timeout=5000")
                        ts_s = now_ts()
                        con_sw.execute(
                            "UPDATE threads SET rollout_path = ?, updated_at = MAX(updated_at, ?), updated_at_ms = MAX(updated_at_ms, ?) WHERE id = ?",
                            (new_rp, ts_s, ts_s * 1000, tid),
                        )
                        con_sw.commit()
                    finally:
                        con_sw.close()
                used_rpc = True
                reverted_ok = True
                _prune_thread_history_after_rpc_revert(tid, b_tid, new_rp)
        except Exception as exc:
            log_err(f"Warning: codex app-server thread/revert fallback to disk truncate for {tid} ({b_tid}): {exc}")

    if not reverted_ok:
        active_rp: Path | None = None
        con_ro = open_ro_sqlite(CODEX_STATE_DB)
        if con_ro:
            try:
                tr = con_ro.execute("SELECT rollout_path FROM threads WHERE id = ?", (tid,)).fetchone()
                if tr and tr["rollout_path"]:
                    cand = Path(strip_win_extended_prefix(tr["rollout_path"]))
                    if cand.exists() and cand.suffix == ".jsonl":
                        active_rp = cand
            finally:
                con_ro.close()
        segs = [s for s in _list_rollout_segments(tid, str(active_rp or ""), bridge_con=bridge_con) if s.suffix == ".jsonl" and s.exists()]
        if active_rp is None and segs:
            active_rp = segs[-1]
        if active_rp is not None and active_rp.exists():
            cut_active = _find_turn_cut_in_jsonl(active_rp, b_tid)
            first_line_b = active_rp.read_bytes().splitlines()[0] if active_rp.stat().st_size > 0 else b""
            active_is_hb = b'"history_base"' in first_line_b
            if cut_active is not None:
                cut_off, cut_ord = cut_active
                with active_rp.open("r+b") as f:
                    f.truncate(cut_off)
                if CODEX_HISTORY_DB.exists() and (
                    not active_is_hb or _extract_seg_branch_id_v41(active_rp, tid, tid).lower() == tid.lower()
                ):
                    con_hw = sqlite3.connect(str(CODEX_HISTORY_DB), timeout=5.0)
                    try:
                        con_hw.execute("PRAGMA busy_timeout=5000")
                        con_hw.execute("DELETE FROM thread_items WHERE thread_id = ? AND rollout_ordinal >= ?", (tid, cut_ord))
                        con_hw.execute("DELETE FROM thread_turns WHERE thread_id = ? AND rollout_ordinal >= ?", (tid, cut_ord))
                        con_hw.execute(
                            "UPDATE thread_history_projection_state SET next_rollout_byte_offset = ?, next_rollout_ordinal = ? WHERE thread_id = ?",
                            (cut_off, cut_ord, tid),
                        )
                        con_hw.commit()
                    finally:
                        con_hw.close()
                elif active_is_hb:
                    _prune_thread_history_after_rpc_revert(tid, b_tid, str(active_rp))
                reverted_ok = True
            elif active_is_hb:
                search_segs = list(segs)
                seen_anc_r: set[str] = {tid}
                cur_hdr = _read_rollout_segment_header_meta(active_rp)
                anc_q = [str(cur_hdr.get("forked_from_id") or "").strip(), str(cur_hdr.get("hb_tid") or "").strip()]
                for _d_anc in range(16):
                    nxt_anc = ""
                    while anc_q:
                        cand_a = anc_q.pop(0)
                        if cand_a and cand_a not in seen_anc_r:
                            nxt_anc = cand_a
                            break
                    if not nxt_anc:
                        break
                    seen_anc_r.add(nxt_anc)
                    for sp_a in _list_rollout_segments(nxt_anc, bridge_con=bridge_con):
                        if sp_a.suffix == ".jsonl" and sp_a.exists() and sp_a not in search_segs:
                            search_segs.insert(0, sp_a)
                            ah = _read_rollout_segment_header_meta(sp_a)
                            if ah.get("forked_from_id"):
                                anc_q.append(str(ah["forked_from_id"]))
                base_cut: tuple[int, int] | None = None
                base_seg: Path | None = None
                for sp in reversed(search_segs):
                    if sp == active_rp:
                        continue
                    c_sp = _find_turn_cut_in_jsonl(sp, b_tid)
                    if c_sp is not None:
                        base_cut = c_sp
                        base_seg = sp
                        break
                if base_cut is not None and base_seg is not None:
                    cut_off, cut_ord = base_cut
                    bh = _read_rollout_segment_header_meta(base_seg)
                    parent_bid = _extract_seg_branch_id_v41(base_seg, str(bh.get("payload_id") or ""), tid)
                    try:
                        meta_obj = json.loads(first_line_b.decode("utf-8", errors="replace"))
                        meta_obj["ordinal"] = cut_ord
                        if isinstance(meta_obj.get("payload"), dict):
                            meta_obj["payload"]["history_base"] = {
                                "thread_id": parent_bid,
                                "end_ordinal_exclusive": cut_ord,
                                "end_byte_offset": cut_off,
                            }
                        active_rp.write_bytes((json.dumps(meta_obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
                        _prune_thread_history_after_rpc_revert(tid, b_tid, str(active_rp))
                        reverted_ok = True
                    except Exception as exc:
                        log_err(f"Warning: updating history_base header for {active_rp} failed: {exc}")

    if reverted_ok:
        _invalidate_codex_state_cache(tid)
        _ROLLOUT_SEGMENTS_MEM_CACHE.pop(tid, None)
        _SEGMENT_EVENTS_MEM_CACHE.clear()
        bridge_con.execute("DELETE FROM rollout_segment_cache WHERE thread_id = ?", (tid,))
        bridge_con.execute("DELETE FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?", (tid,))
        bridge_con.commit()
        ingest_codex_thread_turns(bridge_con, tid, cwd, force=True, export_transcript=False, suppress_revert_flag=suppress_revert_flag)
        if not suppress_revert_flag:
            post_turn_ids = {
                str(r["turn_key"]).split("_", 2)[2]
                for r in bridge_con.execute(
                    "SELECT turn_key FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ?",
                    (tid,),
                ).fetchall()
                if str(r["turn_key"]).count("_") >= 2
            }
            dropped_ids = sorted((pre_turn_ids - post_turn_ids) | {b_tid})
            prev_rs = bridge_con.execute(
                "SELECT source_marker FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?",
                (tid,),
            ).fetchone()
            merged_rev_ids: set[str] = set(dropped_ids)
            rev_ts_now = now_ts()
            if prev_rs and prev_rs["source_marker"]:
                try:
                    prev_obj = json.loads(str(prev_rs["source_marker"]))
                    merged_rev_ids |= {str(x) for x in (prev_obj.get("reverted_turn_ids") or []) if x}
                    rev_ts_now = max(rev_ts_now, int(prev_obj.get("latest_revert_ts") or 0))
                except Exception:
                    pass
            bridge_con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('codex_revert_state', ?, ?, 1, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    total_turns = 1,
                    updated_at = excluded.updated_at
                """,
                (
                    tid,
                    json.dumps(
                        {"reverted_turn_ids": sorted(merged_rev_ids), "latest_revert_ts": rev_ts_now},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    now_ts(),
                ),
            )
            bridge_con.commit()
    return {"ok": reverted_ok, "reverted": reverted_ok, "used_rpc": used_rpc}


def _parse_agy_jsonl_turn_spans(tpath: Path, include_chunks: bool = True) -> tuple[list[str], list[dict[str, Any]]]:
    """Parse mutable tail JSONL lines and non-handoff-seed user turn spans across rotated chunks + tail."""
    logs_dir = tpath.parent
    is_Known_Transcript = tpath.name in ("transcript.jsonl", "transcript_full.jsonl")
    entries: list[tuple[Path, bool]] = []
    if include_chunks and is_Known_Transcript:
        kind = "transcript_full" if tpath.name == "transcript_full.jsonl" else "transcript"
        cdir = logs_dir / "chunks" / kind
        if cdir.is_dir():
            try:
                entries.extend((p, True) for p in sorted((x for x in cdir.glob("*.jsonl") if x.is_file()), key=lambda x: x.name))
            except OSError:
                pass
        if tpath.exists():
            entries.append((tpath, False))
        elif not entries:
            entries = _list_agy_transcript_files_with_chunks(logs_dir, prefer_full=(kind == "transcript_full"))
    elif tpath.exists():
        entries.append((tpath, False))

    tail_raw_lines = tpath.read_text(encoding="utf-8", errors="replace").splitlines() if tpath.exists() else []
    if not entries:
        return tail_raw_lines, []

    turns: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    global_ln = 0
    for fp_e, is_chunk in entries:
        file_lines = tail_raw_lines if (not is_chunk and fp_e == tpath) else (
            fp_e.read_text(encoding="utf-8", errors="replace").splitlines() if fp_e.exists() else []
        )
        for idx_ln, raw in enumerate(file_lines):
            cur_g_ln = global_ln
            global_ln += 1
            if '"USER_INPUT"' not in raw and '"PLANNER_RESPONSE"' not in raw:
                continue
            s = raw.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            src = obj.get("source")
            typ = obj.get("type")
            content = str(obj.get("content") or "").strip()
            exec_id = str(obj.get("execution_id") or "").strip()
            is_mirror = str(obj.get("mirror_source") or "").strip().lower() == "codex" or exec_id.startswith("codex_mirror_")
            ram_loaded = (not is_mirror) or bool(obj.get("ram_loaded", True))
            if src == "USER_EXPLICIT" and typ == "USER_INPUT":
                clean_u = _strip_user_request_wrappers(content).strip()
                if not clean_u:
                    continue
                if clean_u.startswith("# 历史会话与全量记忆同步：") or clean_u.startswith("# 历史会话与记忆同步："):
                    cur = None
                    continue
                s_idx_sp = int(obj["step_index"]) if isinstance(obj.get("step_index"), int) else None
                ev_ts_sp = int(_iso_to_epoch(str(obj.get("created_at") or "")))
                is_legacy_zero_sp = (
                    s_idx_sp == 0
                    and ev_ts_sp == 0
                    and not any((t.get("u_step_idx") or 0) > 0 for t in turns)
                )
                if s_idx_sp is not None and not is_legacy_zero_sp and not is_mirror:
                    first_rw_sp = next(
                        (
                            idx_p
                            for idx_p, prev_sp in enumerate(turns)
                            if prev_sp.get("ram_loaded", True)
                            and prev_sp.get("u_step_idx") is not None
                            and int(prev_sp["u_step_idx"]) >= s_idx_sp
                        ),
                        None,
                    )
                    if first_rw_sp is not None:
                        kept_prefix_sp = (
                            [
                                pt_sp
                                for pt_sp in turns[first_rw_sp:]
                                if not bool(pt_sp.get("from_chunk_file"))
                                and bool(pt_sp.get("is_mirror"))
                                and pt_sp.get("u_step_idx") is not None
                                and int(pt_sp["u_step_idx"]) < s_idx_sp
                            ]
                            if bool(turns[first_rw_sp].get("from_chunk_file"))
                            else []
                        )
                        turns = turns[:first_rw_sp] + kept_prefix_sp
                cur = {
                    "line_idx": cur_g_ln if is_chunk else idx_ln,
                    "from_chunk_file": bool(is_chunk),
                    "tail_line_idx": None if is_chunk else idx_ln,
                    "u_step_idx": s_idx_sp,
                    "is_mirror": is_mirror,
                    "ram_loaded": ram_loaded,
                    "exec_id": exec_id,
                    "user_text": clean_u,
                    "assistant_parts": [],
                    "has_assistant": False,
                    "created_at": ev_ts_sp,
                }
                turns.append(cur)
            elif src == "MODEL" and typ == "PLANNER_RESPONSE" and cur is not None:
                clean_c = _strip_system_message_blocks(content).strip() if not is_mirror else content.strip()
                if clean_c:
                    cur["assistant_parts"].append(clean_c)
                    cur["has_assistant"] = True
                ev_ts = int(_iso_to_epoch(str(obj.get("created_at") or "")))
                if ev_ts > 0:
                    cur["created_at"] = ev_ts
    return tail_raw_lines, turns


def _load_agy_turn_spans_with_fork_prefix(agy_id: str, tpath: Path, own_partner_tid: str = "") -> tuple[list[str], list[dict[str, Any]]]:
    """Load `transcript.jsonl` (plus rotated chunks) turn spans prepended with any `.db`-inherited prefix turns on promoted forks."""
    raw_lines, jsonl_turns = _parse_agy_jsonl_turn_spans(tpath, include_chunks=True)
    fork_lineage = _read_agy_fork_lineage(agy_id)
    min_u_step: int | None = None
    seen_steps: set[int] = set()
    for jt in jsonl_turns:
        if jt.get("u_step_idx") is not None:
            us = int(jt["u_step_idx"])
            seen_steps.add(us)
            if min_u_step is None or us < min_u_step:
                min_u_step = us
    if fork_lineage is None and not (
        min_u_step is not None and min_u_step > 0 and (AGY_CONVERSATIONS_DIR / f"{agy_id}.db").exists()
    ):
        return raw_lines, jsonl_turns
    db_turns = _extract_turns_from_agy_db_steps(agy_id, max_step_exclusive=min_u_step)
    if not db_turns:
        return raw_lines, jsonl_turns
    own_tid8 = own_partner_tid[:8].lower() if own_partner_tid else ""
    prefix_spans: list[dict[str, Any]] = []
    for dbt in db_turns:
        s_idx = dbt.get("u_step_idx")
        if s_idx is not None and int(s_idx) in seen_steps:
            continue
        if int(dbt.get("is_handoff_seed") or 0) != 0:
            continue
        db_eid = str(dbt.get("exec_id") or "")
        is_own_mirror = bool(
            db_eid.startswith("codex_mirror_")
            and (
                (own_tid8 and db_eid.lower().startswith(f"codex_mirror_{own_tid8}_"))
                or fork_lineage is None
            )
        )
        asst_parts = list(dbt.get("post_subagent_parts") or dbt.get("assistant_parts") or [])
        prefix_spans.append({
            "line_idx": 0,
            "from_db_prefix": True,
            "from_chunk_file": False,
            "tail_line_idx": None,
            "u_step_idx": s_idx,
            "is_mirror": is_own_mirror,
            "ram_loaded": True,
            "exec_id": db_eid,
            "user_text": str(dbt.get("user_text") or "").strip(),
            "assistant_parts": asst_parts,
            "has_assistant": bool("\n\n".join(asst_parts).strip()),
            "created_at": int(dbt.get("completed_ts") or dbt.get("started_ts") or 0),
        })
    return raw_lines, prefix_spans + jsonl_turns


def reconcile_agy_rollback_to_codex(
    bridge_con: sqlite3.Connection,
    cwd: str,
    codex_thread_id: str,
    agy_conversation_id: str,
    ls_addr: str = "",
    csrf_token: str = "",
    notify_desktop: bool = True,
) -> dict[str, Any]:
    """Detect Antigravity 'Undo to this point' (both pure UI step revert and post-undo replacement turns) and revert Codex to match."""
    tid = (codex_thread_id or "").strip()
    agy_id = (agy_conversation_id or "").strip()
    if not tid or not agy_id:
        return {"reverted": False}

    mr_mode_row = bridge_con.execute(
        "SELECT seed_mode FROM agy_mirrors WHERE codex_thread_id = ? AND agy_conversation_id = ?",
        (tid, agy_id),
    ).fetchone()
    if mr_mode_row and str(mr_mode_row["seed_mode"] or "") == "handoff":
        return {"reverted": False}

    # v3.9.9: Pure UI 'Undo to this point' detection by matching live LS `userInput.userResponse` against `ram_loaded`
    # turns in `transcript.jsonl` (only when idle; preserving `ram_loaded=False` turns per v3.9.5).
    if ls_addr and csrf_token:
        try:
            is_idle = True
            sum_step_cnt = -1
            con_sum = open_ro_sqlite(AGY_SUMMARIES_DB)
            if con_sum:
                try:
                    srow = con_sum.execute(
                        "SELECT status, step_count FROM conversation_summaries WHERE conversation_id = ?",
                        (agy_id,),
                    ).fetchone()
                    if srow:
                        sum_step_cnt = int(srow["step_count"] or 0)
                        if str(srow["status"] or "") == "CASCADE_RUN_STATUS_RUNNING":
                            is_idle = False
                finally:
                    con_sum.close()
            if is_idle:
                try:
                    g_conv = call_agy_conversation_service("GetConversation", {"conversationId": agy_id}, ls_addr, csrf_token, timeout=4)
                    if str(((g_conv.get("state") or {}).get("runState")) or "").strip() == "RUN_STATE_RUNNING":
                        is_idle = False
                except Exception:
                    pass
            if is_idle:
                ls_steps = _call_agy_ls_rpc("GetCascadeTrajectorySteps", {"cascadeId": agy_id}, ls_addr, csrf_token, timeout=4).get("steps") or []
                cur_ls_len = len(ls_steps)
                logs_dir = AGY_BRAIN_DIR / agy_id / ".system_generated" / "logs"
                has_chunk_files = _agy_logs_has_chunk_files(logs_dir)
                # v4.1.5 Unloaded LS RAM Guard: GetCascadeTrajectorySteps returns [] when LS unloads an idle conversation!
                if cur_ls_len == 0 and (
                    _count_agy_conv_db_steps(agy_id) > 0
                    or sum_step_cnt > 0
                    or has_chunk_files
                ):
                    return {"reverted": False}

                ls_user_inputs: list[str] = []
                for st in ls_steps:
                    if not isinstance(st, dict):
                        continue
                    ui_obj = st.get("userInput") if isinstance(st.get("userInput"), dict) else {}
                    raw_ur = str(ui_obj.get("userResponse") or "")
                    if st.get("type") == "CORTEX_STEP_TYPE_USER_INPUT" or raw_ur.strip():
                        u_clean = _strip_user_request_wrappers(raw_ur).strip()
                        if u_clean:
                            ls_user_inputs.append(u_clean)

                tpath_c = logs_dir / "transcript.jsonl"
                tpath_f = logs_dir / "transcript_full.jsonl"
                has_c_chunks = (logs_dir / "chunks" / "transcript").is_dir()
                raw_c_lines, disk_turns = _load_agy_turn_spans_with_fork_prefix(
                    agy_id, tpath_c if (tpath_c.exists() or has_c_chunks) else tpath_f, own_partner_tid=tid
                )
                ram_positions = [pos for pos, dt_it in enumerate(disk_turns) if dt_it["ram_loaded"]]
                m_ram = len(ram_positions)
                k_ls = len(ls_user_inputs)

                hwm_row = bridge_con.execute(
                    "SELECT total_turns FROM source_versions WHERE source_client = 'agy_ls_step_hwm' AND session_id = ?",
                    (agy_id,),
                ).fetchone()
                prev_hwm = int(hwm_row["total_turns"] or 0) if hwm_row else 0

                if cur_ls_len > prev_hwm and k_ls >= m_ram:
                    bridge_con.execute(
                        """
                        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                        VALUES ('agy_ls_step_hwm', ?, '', ?, ?)
                        ON CONFLICT(source_client, session_id) DO UPDATE SET
                            total_turns = excluded.total_turns,
                            updated_at = excluded.updated_at
                        """,
                        (agy_id, cur_ls_len, now_ts()),
                    )
                    bridge_con.commit()
                elif k_ls < m_ram and (k_ls > 0 or sum_step_cnt == 0):
                    prefix_ok = all(
                        disk_turns[ram_positions[j]]["user_text"] == ls_user_inputs[j]
                        for j in range(k_ls)
                    )
                    if prefix_ok:
                        first_undone_pos = ram_positions[k_ls]
                        first_undone = disk_turns[first_undone_pos]
                        c_data_pre = read_codex_thread_data(
                            thread_id=tid,
                            last_n_turns=0,
                            include_commands=False,
                            include_commentary=False,
                            max_chars=2_000_000,
                            bridge_con=bridge_con,
                        )
                        c_parsed_pre = [
                            (
                                str(ct.get("turn_id") or ""),
                                "\n\n".join(e[6:].strip() for e in (ct.get("entries") or []) if e.startswith("USER: ")).strip(),
                            )
                            for ct in (c_data_pre.get("turns") or [])
                        ]
                        in_codex_already = any(
                            (ct_u and ct_u == first_undone["user_text"])
                            or (first_undone["exec_id"] and first_undone["exec_id"] in (f"codex_mirror_{ct_id}", ct_id))
                            for ct_id, ct_u in c_parsed_pre
                        )
                        if k_ls == 0:
                            ls_shrank_proof = prev_hwm > 0 and cur_ls_len == 0 and sum_step_cnt == 0 and not has_chunk_files
                        else:
                            # v4.1.5/v4.1.6: Never treat an interrupted turn (`not first_undone["has_assistant"]`), a Codex mirror turn,
                            # or a rotated chunk turn as UI Undo unless loaded LS RAM step count genuinely decreased!
                            genuine_ram_shrink = bool(cur_ls_len > 0 and prev_hwm > 0 and cur_ls_len < prev_hwm)
                            if first_undone.get("is_mirror") or first_undone.get("from_chunk_file"):
                                ls_shrank_proof = genuine_ram_shrink
                            else:
                                ls_shrank_proof = genuine_ram_shrink or in_codex_already
                        if ls_shrank_proof:
                            # 1. Truncate mutable tail transcript.jsonl & transcript_full.jsonl ONLY at tail_line_idx (never touch chunks/)
                            if (
                                tpath_c.exists()
                                and raw_c_lines
                                and not first_undone.get("from_chunk_file")
                                and not first_undone.get("from_db_prefix")
                                and first_undone.get("tail_line_idx") is not None
                            ):
                                kept_c = raw_c_lines[: int(first_undone["tail_line_idx"])]
                                tpath_c.write_text(("\n".join(kept_c) + "\n") if kept_c else "", encoding="utf-8")
                            if tpath_f.exists():
                                raw_f_lines, full_turns = _load_agy_turn_spans_with_fork_prefix(
                                    agy_id, tpath_f, own_partner_tid=tid
                                )
                                if first_undone_pos < len(full_turns):
                                    fu_f = full_turns[first_undone_pos]
                                    if (
                                        not fu_f.get("from_chunk_file")
                                        and not fu_f.get("from_db_prefix")
                                        and fu_f.get("tail_line_idx") is not None
                                    ):
                                        kept_f = raw_f_lines[: int(fu_f["tail_line_idx"])]
                                        tpath_f.write_text(("\n".join(kept_f) + "\n") if kept_f else "", encoding="utf-8")

                            ts_undo = now_ts()
                            bridge_con.execute(
                                "DELETE FROM source_versions WHERE source_client = 'agy_step_cap' AND session_id = ?",
                                (agy_id,),
                            )
                            bridge_con.execute(
                                """
                                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                                VALUES ('agy_ls_step_hwm', ?, '', ?, ?)
                                ON CONFLICT(source_client, session_id) DO UPDATE SET
                                    total_turns = excluded.total_turns,
                                    updated_at = excluded.updated_at
                                """,
                                (agy_id, cur_ls_len, ts_undo),
                            )
                            bridge_con.commit()

                            # 2. Re-ingest truncated Antigravity transcript in-place (prunes undone ledger turns)
                            ingest_agy_transcript_turns(bridge_con, agy_id, cwd, force=True)

                            # 3. Revert Codex from the first undone turn (plus any chronologically later turns)
                            surviving_turns = disk_turns[:first_undone_pos]
                            k_c = 0
                            max_cp = min(len(surviving_turns), len(c_parsed_pre))
                            while k_c < max_cp:
                                ct_id, ct_u = c_parsed_pre[k_c]
                                st_it = surviving_turns[k_c]
                                st_exec = str(st_it.get("exec_id") or "")
                                st_u = str(st_it.get("user_text") or "").strip()
                                if (st_exec and st_exec in (f"codex_mirror_{ct_id}", f"codex_mirror_{tid[:8]}_t{k_c + 1}")) or (ct_u and st_u and ct_u == st_u):
                                    k_c += 1
                                else:
                                    break
                            reverted_before_id = ""
                            if k_c < len(c_parsed_pre):
                                reverted_before_id = c_parsed_pre[k_c][0]
                                codex_revert_from_turn(
                                    bridge_con, tid, reverted_before_id, cwd=cwd, suppress_revert_flag=True
                                )

                            # 4. Truncate / rebuild conversations/<agy_id>.db & conversation_summaries in-place
                            db_p = AGY_CONVERSATIONS_DIR / f"{agy_id}.db"
                            rem_steps_cnt = 0
                            if db_p.exists() or surviving_turns:
                                AGY_CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)
                                eff_pid = resolve_agy_project_id(cwd) or ""
                                ca_w = sqlite3.connect(str(db_p), timeout=5.0)
                                try:
                                    _ensure_agy_conv_db_schema(ca_w)
                                    meta_r = ca_w.execute("SELECT trajectory_id FROM trajectory_meta LIMIT 1").fetchone()
                                    if meta_r and meta_r[0]:
                                        traj_id_u = str(meta_r[0])
                                    else:
                                        traj_id_u = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_traj:{agy_id}"))
                                        ca_w.execute(
                                            "INSERT OR IGNORE INTO trajectory_meta (trajectory_id, cascade_id, trajectory_type, source) VALUES (?, ?, 4, 19)",
                                            (traj_id_u, agy_id),
                                        )
                                    if not ca_w.execute("SELECT 1 FROM trajectory_metadata_blob WHERE id = 'main'").fetchone():
                                        init_u = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_init:{agy_id}"))
                                        first_s_ts = int(surviving_turns[0]["created_at"] or ts_undo) if surviving_turns else ts_undo
                                        ca_w.execute(
                                            "INSERT OR IGNORE INTO trajectory_metadata_blob (id, data) VALUES ('main', ?)",
                                            (_build_agy_tmeta_blob(cwd, first_s_ts, init_u, agy_id, eff_pid),),
                                        )
                                    ex_steps = ca_w.execute("SELECT idx, metadata FROM steps ORDER BY idx ASC").fetchall()
                                    has_mirror_db = any(b"codex_mirror_" in (r[1] or b"") for r in ex_steps)
                                    has_native_db = any(b"codex_mirror_" not in (r[1] or b"") for r in ex_steps)
                                    is_forked_agy_db = _read_agy_fork_lineage(agy_id) is not None
                                    has_parent_refs_db = ca_w.execute("SELECT 1 FROM parent_references LIMIT 1").fetchone() is not None
                                    fb_row_u = bridge_con.execute(
                                        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'agy_fork_base_codex_idx' AND session_id = ?",
                                        (agy_id,),
                                    ).fetchone()
                                    fork_base_u = (
                                        int(fb_row_u["total_turns"] or 0)
                                        if fb_row_u and (str(fb_row_u["source_marker"] or "") == tid or str(fb_row_u["source_marker"] or "").startswith(f"{tid}:"))
                                        else 0
                                    )
                                    is_protected_fork_u = bool(has_parent_refs_db or is_forked_agy_db or fork_base_u > 0 or has_chunk_files)
                                    if not surviving_turns:
                                        if is_protected_fork_u:
                                            own_drop_u = [
                                                int(r[0])
                                                for r in ex_steps
                                                if _is_own_codex_mirror_exec_id(
                                                    _extract_step_meta_exec_id(r[1]), tid, agy_id, True, fork_base_u
                                                )
                                            ]
                                            if own_drop_u:
                                                ca_w.executemany("DELETE FROM steps WHERE idx = ?", [(di,) for di in own_drop_u])
                                            rem_steps_cnt = int(ca_w.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
                                        else:
                                            for tbl_c in ("steps", "gen_metadata", "executor_metadata", "parent_references", "battle_mode_infos"):
                                                ca_w.execute(f"DELETE FROM {tbl_c}")
                                            rem_steps_cnt = 0
                                    elif (is_forked_agy_db or is_protected_fork_u or (has_native_db and not has_mirror_db)) and cur_ls_len > 0:
                                        ca_w.execute("DELETE FROM steps WHERE idx >= ?", (cur_ls_len,))
                                        rem_steps_cnt = int(ca_w.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
                                    if surviving_turns and rem_steps_cnt == 0 and not is_protected_fork_u:
                                        for tbl_c in ("steps", "gen_metadata", "executor_metadata", "parent_references", "battle_mode_infos"):
                                            ca_w.execute(f"DELETE FROM {tbl_c}")
                                        rb_rows: list[tuple[Any, ...]] = []
                                        for pos_s, s_it in enumerate(surviving_turns):
                                            s_eid = str(s_it["exec_id"] or f"agy_native_{agy_id[:8]}_t{pos_s + 1}")
                                            s_u = str(s_it["user_text"] or "").strip()
                                            s_a = "\n\n".join(s_it["assistant_parts"]).strip()
                                            s_sec = int(s_it["created_at"] or ts_undo)
                                            c_mid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{s_eid}:client"))
                                            u_idx = pos_s * 2
                                            m_u, p_u = _build_agy_user_input_step(s_sec, s_eid, traj_id_u, u_idx, agy_id, s_u, c_mid)
                                            m_a, p_a = _build_agy_planner_response_step(s_sec + 1, s_eid, traj_id_u, u_idx + 1, agy_id, s_a)
                                            rb_rows.append((u_idx, 14, 3, 0, m_u, p_u, 0))
                                            rb_rows.append((u_idx + 1, 15, 3, 0, m_a, p_a, 0))
                                        ca_w.executemany(
                                            "INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) "
                                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                            rb_rows,
                                        )
                                        rem_steps_cnt = len(rb_rows)
                                    ca_w.commit()
                                finally:
                                    ca_w.close()
                                if AGY_SUMMARIES_DB.exists():
                                    csum_w = sqlite3.connect(str(AGY_SUMMARIES_DB), timeout=5.0)
                                    try:
                                        csum_w.execute("PRAGMA busy_timeout=5000")
                                        last_u_sidx = max(0, rem_steps_cnt - 2) if rem_steps_cnt >= 2 else -1
                                        last_prev = (
                                            truncate_text(" ".join(str(surviving_turns[-1]["user_text"]).split()), 140)
                                            if surviving_turns
                                            else ""
                                        )
                                        csum_w.execute(
                                            "UPDATE conversation_summaries SET step_count = ?, last_user_input_step_index = ?, "
                                            "preview = CASE WHEN ? != '' THEN ? ELSE preview END WHERE conversation_id = ?",
                                            (rem_steps_cnt, last_u_sidx, last_prev, last_prev, agy_id),
                                        )
                                        csum_w.commit()
                                    finally:
                                        csum_w.close()
                                    _invalidate_agy_state_cache(agy_id)
                                if is_forked_agy_db:
                                    ingest_agy_transcript_turns(bridge_con, agy_id, cwd, force=True)

                            # 5. Reconcile both directional watermarks & mirror hash state
                            surv_native_cnt = sum(1 for s_it in surviving_turns if not s_it["is_mirror"])
                            surv_native_hash = ""
                            if surv_native_cnt > 0:
                                nrow_u = bridge_con.execute(
                                    "SELECT content_hash FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? AND turn_index = ?",
                                    (agy_id, surv_native_cnt),
                                ).fetchone()
                                if nrow_u:
                                    surv_native_hash = str(nrow_u["content_hash"] or "")
                            _set_watermark(
                                bridge_con, "codex", tid, "antigravity", agy_id, surv_native_cnt, 0, surv_native_hash, allow_decrease=True
                            )
                            c_top_u = bridge_con.execute(
                                "SELECT turn_index, content_hash FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ? ORDER BY turn_index DESC LIMIT 1",
                                (tid,),
                            ).fetchone()
                            c_max_u = int(c_top_u["turn_index"]) if c_top_u else 0
                            c_hash_u = str(c_top_u["content_hash"] or "") if c_top_u else ""
                            _, prev_ac_mem_u, _ = _get_watermark(bridge_con, "antigravity", agy_id, "codex", tid)
                            _set_watermark(
                                bridge_con, "antigravity", agy_id, "codex", tid, c_max_u, prev_ac_mem_u, c_hash_u, allow_decrease=True
                            )
                            bridge_con.execute(
                                "UPDATE source_versions SET total_turns = MIN(total_turns, ?), updated_at = ? "
                                "WHERE source_client = 'agy_fork_base_codex_idx' AND session_id = ? AND total_turns > ?",
                                (c_max_u, ts_undo, agy_id, c_max_u),
                            )
                            u_turns_after, _ = _collect_unified_turns_for_agy_ui(bridge_con, cwd, tid, agy_id)
                            codex_hashes_after = {
                                str(it["exec_id"]): _turn_content_hash(str(it["user_text"] or "").strip(), str(it["assistant_text"] or "").strip())
                                for it in u_turns_after
                                if str(it["exec_id"]).startswith("codex_mirror_")
                            }
                            bridge_con.execute(
                                """
                                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                                VALUES ('agy_codex_mirror_hashes', ?, ?, ?, ?)
                                ON CONFLICT(source_client, session_id) DO UPDATE SET
                                    source_marker = excluded.source_marker,
                                    total_turns = excluded.total_turns,
                                    updated_at = excluded.updated_at
                                """,
                                (agy_id, json.dumps(codex_hashes_after, ensure_ascii=False, separators=(",", ":")), len(codex_hashes_after), ts_undo),
                            )
                            u_sig_after = hashlib.sha1(
                                "|".join(
                                    f"{it['exec_id']}:{_turn_content_hash(str(it['user_text']), str(it['assistant_text']))}"
                                    for it in u_turns_after
                                ).encode("utf-8", errors="replace")
                            ).hexdigest()[:16]
                            bridge_con.execute(
                                """
                                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                                VALUES ('agy_ui_materialized_ram', ?, ?, ?, ?)
                                ON CONFLICT(source_client, session_id) DO UPDATE SET
                                    source_marker = excluded.source_marker,
                                    total_turns = excluded.total_turns,
                                    updated_at = excluded.updated_at
                                """,
                                (agy_id, f"{tid}:{u_sig_after}", len(u_turns_after), ts_undo),
                            )
                            bridge_con.commit()
                            if notify_desktop:
                                _sync_codex_desktop_catalog_db(tid, action="upsert")
                                _notify_codex_desktop_ipc(tid, event="updated", cwd=cwd)
                            return {"reverted": True, "kept_turns": len(surviving_turns), "before_turn_id": reverted_before_id}
        except Exception as exc:
            log_err(f"Warning: live LS pure Undo check failed for {agy_id}: {exc}")

    pure_ls_undo_triggered = False

    ingest_agy_transcript_turns(bridge_con, agy_id, cwd)
    tl_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'agy_timeline_state' AND session_id = ?",
        (agy_id,),
    ).fetchone()
    if not tl_row:
        return {"reverted": False}
    try:
        tl_obj = json.loads(str(tl_row["source_marker"] or "{}"))
    except Exception:
        return {"reverted": False}

    rec_row = bridge_con.execute(
        "SELECT source_marker FROM source_versions WHERE source_client = 'agy_reconciled_rewind' AND session_id = ?",
        (agy_id,),
    ).fetchone()
    prev_rec_sig = str(rec_row["source_marker"] or "") if rec_row else ""
    cur_rewind_sig = str(tl_obj.get("rewind_sig") or "")
    has_unreconciled_sig = bool(cur_rewind_sig and cur_rewind_sig != prev_rec_sig)
    had_rewind = bool(pure_ls_undo_triggered or has_unreconciled_sig or bool(tl_obj.get("had_rewind")))
    if not had_rewind:
        return {"reverted": False}

    timeline = list(tl_obj.get("timeline") or [])
    rewound_users = set(tl_obj.get("rewound_users") or [])
    rewound_exec_ids = set(tl_obj.get("rewound_exec_ids") or [])

    def _mark_rewind_reconciled() -> None:
        ts_r = now_ts()
        tl_obj["had_rewind"] = False
        tl_obj["rewound_users"] = []
        tl_obj["rewound_exec_ids"] = []
        bridge_con.execute(
            "UPDATE source_versions SET source_marker = ?, total_turns = 0, updated_at = ? "
            "WHERE source_client = 'agy_timeline_state' AND session_id = ?",
            (json.dumps(tl_obj, ensure_ascii=False, separators=(",", ":")), ts_r, agy_id),
        )
        if cur_rewind_sig:
            bridge_con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('agy_reconciled_rewind', ?, ?, 0, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    updated_at = excluded.updated_at
                """,
                (agy_id, cur_rewind_sig, ts_r),
            )
        bridge_con.commit()

    if rec_row is None and not pure_ls_undo_triggered and not bool(tl_obj.get("had_rewind")):
        _mark_rewind_reconciled()
        return {"reverted": False}

    # v4.1.6: DB tail mirror awareness — include any `.db`-materialized `codex_mirror_<tid8>_*` turns after `timeline`'s
    # max `step_idx` so `.db`-only Codex turns are never mistaken for missing/undone turns.
    if (AGY_CONVERSATIONS_DIR / f"{agy_id}.db").exists():
        cap_r_tl = bridge_con.execute(
            "SELECT total_turns FROM source_versions WHERE source_client = 'agy_step_cap' AND session_id = ?",
            (agy_id,),
        ).fetchone()
        eff_cap_tl = int(cap_r_tl["total_turns"]) if cap_r_tl is not None else -1
        max_tl_step = -1
        existing_tl_eids: set[str] = set()
        for tl_e in timeline:
            s_v = tl_e.get("step_idx")
            if isinstance(s_v, int) and s_v > max_tl_step:
                max_tl_step = s_v
            e_v = str(tl_e.get("exec_id") or "").strip()
            if e_v:
                existing_tl_eids.add(e_v)
        tid8_low = tid[:8].lower()
        for dbt_tail in _extract_turns_from_agy_db_steps(agy_id):
            db_u_s = dbt_tail.get("u_step_idx")
            db_eid_t = str(dbt_tail.get("exec_id") or "").strip()
            if not db_eid_t or not db_eid_t.lower().startswith(f"codex_mirror_{tid8_low}_"):
                continue
            if db_eid_t in existing_tl_eids or db_eid_t in rewound_exec_ids:
                continue
            if db_u_s is not None:
                if int(db_u_s) <= max_tl_step:
                    continue
                if eff_cap_tl >= 0 and int(db_u_s) >= eff_cap_tl:
                    continue
            timeline.append(
                {
                    "is_mirror": True,
                    "exec_id": db_eid_t,
                    "user_text": str(dbt_tail.get("user_text") or ""),
                    "step_idx": db_u_s,
                }
            )
            existing_tl_eids.add(db_eid_t)

    c_data = read_codex_thread_data(
        thread_id=tid,
        last_n_turns=0,
        include_commands=False,
        include_commentary=False,
        max_chars=2_000_000,
        bridge_con=bridge_con,
    )
    c_turns = c_data.get("turns") or []
    if not c_turns:
        _mark_rewind_reconciled()
        return {"reverted": False}

    c_parsed: list[tuple[str, str]] = []
    for ct in c_turns:
        ct_id = str(ct.get("turn_id") or "")
        ct_u = "\n\n".join(e[6:].strip() for e in (ct.get("entries") or []) if e.startswith("USER: ")).strip()
        c_parsed.append((ct_id, ct_u))

    k = 0
    max_pref = min(len(timeline), len(c_parsed))
    while k < max_pref:
        ct_id, ct_u = c_parsed[k]
        tl_it = timeline[k]
        tl_exec = str(tl_it.get("exec_id") or "")
        tl_u = str(tl_it.get("user_text") or "").strip()
        if (tl_exec and tl_exec in (f"codex_mirror_{ct_id}", f"codex_mirror_{tid[:8]}_t{k + 1}")) or (ct_u and tl_u and ct_u == tl_u):
            k += 1
        else:
            break

    if k >= len(c_parsed):
        _mark_rewind_reconciled()
        return {"reverted": False}

    cand_ct_id, cand_ct_u = c_parsed[k]
    is_undone_in_agy = (
        pure_ls_undo_triggered
        or cand_ct_id.startswith(f"agy_mirror_{agy_id[:8]}_")
        or k < len(timeline)
        or cand_ct_u in rewound_users
        or f"codex_mirror_{cand_ct_id}" in rewound_exec_ids
        or f"codex_mirror_{tid[:8]}_t{k + 1}" in rewound_exec_ids
        or any(cand_ct_id and cand_ct_id in eid for eid in rewound_exec_ids)
    )
    if not is_undone_in_agy:
        return {"reverted": False}

    rev_res = codex_revert_from_turn(bridge_con, tid, cand_ct_id, cwd=cwd, suppress_revert_flag=True)
    if not rev_res.get("reverted"):
        return {"reverted": False}

    _mark_rewind_reconciled()

    surviving_native_cnt = sum(1 for item in timeline[:k] if not item.get("is_mirror"))
    surviving_native_hash = ""
    if surviving_native_cnt > 0:
        nrow = bridge_con.execute(
            "SELECT content_hash FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? AND turn_index = ?",
            (agy_id, surviving_native_cnt),
        ).fetchone()
        if nrow:
            surviving_native_hash = str(nrow["content_hash"] or "")
    _set_watermark(
        bridge_con,
        "codex",
        tid,
        "antigravity",
        agy_id,
        surviving_native_cnt,
        0,
        surviving_native_hash,
        allow_decrease=True,
    )

    # Clean stale reverted codex_mirror_* rows in conversations/<agy_id>.db and sync step_count downward
    db_p_after = AGY_CONVERSATIONS_DIR / f"{agy_id}.db"
    if db_p_after.exists():
        try:
            u_turns_keep, _ = _collect_unified_turns_for_agy_ui(bridge_con, cwd, tid, agy_id)
            keep_exec_tags = {str(it["exec_id"]).encode("utf-8") for it in u_turns_keep}
            fb_row_af = bridge_con.execute(
                "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'agy_fork_base_codex_idx' AND session_id = ?",
                (agy_id,),
            ).fetchone()
            fb_idx_af = (
                int(fb_row_af["total_turns"] or 0)
                if fb_row_af and (str(fb_row_af["source_marker"] or "") == tid or str(fb_row_af["source_marker"] or "").startswith(f"{tid}:"))
                else 0
            )
            ca_clean = sqlite3.connect(str(db_p_after), timeout=5.0)
            try:
                ca_clean.execute("PRAGMA busy_timeout=5000")
                has_pref_af = ca_clean.execute("SELECT 1 FROM parent_references LIMIT 1").fetchone() is not None
                is_fork_af = bool(fb_idx_af > 0 or has_pref_af or _read_agy_fork_lineage(agy_id) is not None)
                drop_indices = [
                    int(sr[0])
                    for sr in ca_clean.execute("SELECT idx, metadata FROM steps").fetchall()
                    if b"codex_mirror_" in (sr[1] or b"")
                    and _is_own_codex_mirror_exec_id(_extract_step_meta_exec_id(sr[1]), tid, agy_id, is_fork_af, fb_idx_af)
                    and not any(kt in (sr[1] or b"") for kt in keep_exec_tags)
                ]
                if drop_indices:
                    ca_clean.executemany("DELETE FROM steps WHERE idx = ?", [(di,) for di in drop_indices])
                    ca_clean.commit()
                rem_steps_cnt = int(ca_clean.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
            finally:
                ca_clean.close()
            if AGY_SUMMARIES_DB.exists():
                csum_w = sqlite3.connect(str(AGY_SUMMARIES_DB), timeout=5.0)
                try:
                    csum_w.execute("PRAGMA busy_timeout=5000")
                    csum_w.execute(
                        "UPDATE conversation_summaries SET step_count = ? WHERE conversation_id = ?",
                        (rem_steps_cnt, agy_id),
                    )
                    csum_w.commit()
                finally:
                    csum_w.close()
                _invalidate_agy_state_cache(agy_id)
        except Exception:
            pass

    # When Antigravity only undid without adding a replacement turn (`len(timeline) == k`), update RAM signature & notify ChatGPT immediately!
    if len(timeline) == k:
        u_turns_after, _ = _collect_unified_turns_for_agy_ui(bridge_con, cwd, tid, agy_id)
        if pure_ls_undo_triggered:
            u_sig_after = hashlib.sha1(
                "|".join(
                    f"{it['exec_id']}:{_turn_content_hash(str(it['user_text']), str(it['assistant_text']))}"
                    for it in u_turns_after
                ).encode("utf-8", errors="replace")
            ).hexdigest()[:16]
            bridge_con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('agy_ui_materialized_ram', ?, ?, ?, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    total_turns = excluded.total_turns,
                    updated_at = excluded.updated_at
                """,
                (agy_id, f"{tid}:{u_sig_after}", len(u_turns_after), now_ts()),
            )
            bridge_con.commit()
        if notify_desktop:
            _sync_codex_desktop_catalog_db(tid, action="upsert")
            _notify_codex_desktop_ipc(tid, event="updated", cwd=cwd)
    return {"reverted": True, "kept_turns": k, "before_turn_id": cand_ct_id}


def sync_agy_turns_to_codex_rollout(
    bridge_con: sqlite3.Connection,
    cwd: str,
    codex_thread_id: str,
    agy_conversation_id: str = "",
    notify_desktop: bool = True,
    ls_addr: str = "",
    csrf_token: str = "",
) -> dict[str, Any]:
    """Materialize unconsumed Antigravity (Gemini) turns directly into Codex rollout JSONL & history DB."""
    tid = (codex_thread_id or "").strip()
    if not tid:
        return {"ok": True, "written": 0, "pending_turns": 0, "locked": False}
    partner_agy = _resolve_partner_agy_id(bridge_con, cwd, tid, agy_conversation_id)
    if not partner_agy:
        return {"ok": True, "written": 0, "pending_turns": 0, "locked": False}

    reconcile_agy_rollback_to_codex(
        bridge_con,
        cwd,
        tid,
        partner_agy,
        ls_addr=ls_addr,
        csrf_token=csrf_token,
        notify_desktop=notify_desktop,
    )
    ingest_agy_transcript_turns(bridge_con, partner_agy, cwd)
    last_turn, last_mem_ts, last_hash = _get_clamped_agy_watermark(bridge_con, tid, partner_agy)
    turn_rows = bridge_con.execute(
        "SELECT turn_index, user_text, assistant_text, meta_text, content_hash, created_at "
        "FROM conversation_turn_ledger "
        "WHERE source_client = 'antigravity' AND session_id = ? "
        "AND is_handoff_seed = 0 AND TRIM(assistant_text) != '' "
        "AND (turn_index > ? OR (turn_index = ? AND content_hash != ? AND content_hash != '')) "
        "ORDER BY turn_index ASC",
        (partner_agy, last_turn, last_turn, last_hash),
    ).fetchall()

    if not turn_rows:
        return {"ok": True, "written": 0, "pending_turns": 0, "locked": is_codex_thread_writer_locked(tid)}

    max_turn_seen = last_turn
    max_hash_seen = last_hash
    kept: list[sqlite3.Row] = []
    for r in turn_rows:
        t_idx = int(r["turn_index"])
        if t_idx > max_turn_seen:
            max_turn_seen = t_idx
            max_hash_seen = str(r["content_hash"] or "")
        elif t_idx == max_turn_seen and r["content_hash"]:
            max_hash_seen = str(r["content_hash"] or "")
        if _is_codex_delegation_echo_turn(r["user_text"] or "", r["assistant_text"] or "", r["meta_text"] or ""):
            continue
        kept.append(r)

    was_writer_locked = is_codex_thread_writer_locked(tid)
    if not kept:
        if not was_writer_locked and (
            max_turn_seen > last_turn or (max_turn_seen == last_turn and max_hash_seen != last_hash)
        ):
            _set_watermark(bridge_con, "codex", tid, "antigravity", partner_agy, max_turn_seen, last_mem_ts, max_hash_seen)
        return {"ok": True, "written": 0, "pending_turns": 0, "locked": was_writer_locked}

    rollout_file: Path | None = None
    con_ro = open_ro_sqlite(CODEX_STATE_DB)
    if con_ro:
        try:
            tr = con_ro.execute("SELECT rollout_path FROM threads WHERE id = ?", (tid,)).fetchone()
            if tr and tr["rollout_path"]:
                cand = Path(strip_win_extended_prefix(tr["rollout_path"]))
                if cand.exists() and cand.suffix == ".jsonl":
                    rollout_file = cand
        finally:
            con_ro.close()
    if rollout_file is None:
        segs = [s for s in _list_rollout_segments(tid, bridge_con=bridge_con) if s.suffix == ".jsonl" and s.exists()]
        if segs:
            rollout_file = segs[-1]
    if rollout_file is None or not rollout_file.exists():
        return {"ok": False, "written": 0, "pending_turns": len(kept), "locked": was_writer_locked, "reason": "missing_rollout"}

    if _is_codex_thread_turn_in_progress(tid, rollout_file):
        return {"ok": False, "written": 0, "pending_turns": len(kept), "locked": True, "reason": "turn_in_progress"}

    _reconcile_codex_rollout_ordinals(tid, rollout_file)

    def _load_rollout_view() -> tuple[bytes, list[bytes], bool, int | None, int, set[str], dict[str, int]]:
        """(raw_bytes, raw_lines, is_history_base_seg, hb_end_ord, max_file_ord, existing_turn_ids, projected_ts)."""
        rb_v = rollout_file.read_bytes()
        rl_list = rb_v.splitlines()
        first_raw = rl_list[0] if rl_list else b""
        is_hb = b'"history_base"' in first_raw
        hb_end: int | None = None
        max_ord = -1
        for rl_b in rl_list:
            if b'"ordinal"' in rl_b or b'"history_base"' in rl_b:
                try:
                    rl_obj = json.loads(rl_b.decode("utf-8", errors="replace"))
                    if isinstance(rl_obj, dict):
                        if isinstance(rl_obj.get("ordinal"), int) and int(rl_obj["ordinal"]) > max_ord:
                            max_ord = int(rl_obj["ordinal"])
                        if rl_obj.get("type") == "session_meta" and isinstance(rl_obj.get("payload"), dict):
                            hb_o = rl_obj["payload"].get("history_base")
                            if isinstance(hb_o, dict) and isinstance(hb_o.get("end_ordinal_exclusive"), int):
                                hb_end = int(hb_o["end_ordinal_exclusive"])
                except Exception:
                    pass
        ex_ids: set[str] = set()
        proj_ts: dict[str, int] = {}
        if CODEX_HISTORY_DB.exists():
            con_h = open_ro_sqlite(CODEX_HISTORY_DB)
            if con_h:
                try:
                    if hb_end is not None:
                        hist_rows = con_h.execute(
                            "SELECT turn_id, started_at FROM thread_turns WHERE thread_id = ? AND rollout_ordinal < ?",
                            (tid, hb_end),
                        ).fetchall()
                    else:
                        hist_rows = con_h.execute(
                            "SELECT turn_id, started_at FROM thread_turns WHERE thread_id = ?", (tid,)
                        ).fetchall()
                    for hr in hist_rows:
                        h_tid = str(hr["turn_id"])
                        ex_ids.add(h_tid)
                        if h_tid.startswith("agy_mirror_") and hr["started_at"] is not None:
                            try:
                                proj_ts[h_tid] = int(hr["started_at"])
                            except (TypeError, ValueError):
                                pass
                finally:
                    con_h.close()
        if b"agy_mirror_" in rb_v:
            for rl_b in rl_list:
                if b'"task_started"' not in rl_b or b"agy_mirror_" not in rl_b:
                    continue
                try:
                    ts_obj = json.loads(rl_b.decode("utf-8", errors="replace"))
                    ts_pay = ts_obj.get("payload") or {}
                    p_tid = str(ts_pay.get("turn_id") or "")
                    if p_tid.startswith("agy_mirror_") and p_tid not in proj_ts:
                        proj_ts[p_tid] = int(_iso_to_epoch(str(ts_obj.get("timestamp") or "")))
                except Exception:
                    pass
        return rb_v, rl_list, is_hb, hb_end, max_ord, ex_ids, proj_ts

    try:
        (
            raw_bytes,
            raw_lines_list,
            is_history_base_seg,
            hb_end_ord,
            max_file_ord,
            existing_turn_ids,
            projected_ts,
        ) = _load_rollout_view()
    except OSError as exc:
        return {"ok": False, "written": 0, "pending_turns": len(kept), "locked": was_writer_locked, "error": str(exc)}

    def _resolve_mirror_turn_id(r_row: sqlite3.Row, chash_v: str) -> tuple[str, bool]:
        """v3.9.6: (turn_id, already_projected). A legacy id that exists but was projected at a different time
        (e.g. an identical-text Agy turn after a rollback restarted turn_index) gets a `_r<ts>` disambiguator."""
        base_id = f"agy_mirror_{partner_agy[:8]}_t{int(r_row['turn_index'])}_{chash_v[:8]}"
        base_present = base_id in existing_turn_ids or f'"turn_id":"{base_id}"'.encode("utf-8") in raw_bytes
        if not base_present:
            return base_id, False
        rec_ts_v = int(r_row["created_at"] or 0)
        proj_v = projected_ts.get(base_id)
        if rec_ts_v <= 0 or not proj_v or abs(int(proj_v) - rec_ts_v) <= 5:
            return base_id, True
        alt_id = f"{base_id}_r{rec_ts_v}"
        alt_present = alt_id in existing_turn_ids or f'"turn_id":"{alt_id}"'.encode("utf-8") in raw_bytes
        return alt_id, alt_present

    # Fast short-circuit (<0.3ms) when every turn in `kept` is already in active history / rollout
    all_already_projected = True
    for r in kept:
        u_txt = str(r["user_text"] or "").strip()
        a_txt = str(r["assistant_text"] or "").strip()
        chash = str(r["content_hash"] or _turn_content_hash(u_txt, a_txt))
        if not _resolve_mirror_turn_id(r, chash)[1]:
            all_already_projected = False
            break
    if all_already_projected:
        if not was_writer_locked:
            _set_watermark(bridge_con, "codex", tid, "antigravity", partner_agy, max_turn_seen, now_ts(), max_hash_seen)
        return {
            "ok": True,
            "written": 0,
            "pending_turns": len(kept) if was_writer_locked else 0,
            "locked": was_writer_locked,
            "rollout_path": str(rollout_file),
        }

    # v3.9.7 defense-in-depth: an earlier interim projection of the SAME Agy turn (stale content hash) sitting at the
    # very tail of the rollout (no native Codex turn after it) is replaced in place instead of appending a duplicate.
    tail_replaced = False
    tail_removed_ids: list[str] = []
    agy8 = partner_agy[:8]
    missing_users: dict[int, str] = {}
    missing_hash8: dict[int, str] = {}
    tail_eligible = True
    for r in kept:
        u_m = str(r["user_text"] or "").strip()
        ch_m = str(r["content_hash"] or _turn_content_hash(u_m, str(r["assistant_text"] or "").strip()))
        tgt_id, tgt_present = _resolve_mirror_turn_id(r, ch_m)
        if not tgt_present:
            if "_r" in tgt_id[len(f"agy_mirror_{agy8}_t{int(r['turn_index'])}_{ch_m[:8]}"):]:
                tail_eligible = False  # identical text re-projected after a rollback -> keep the old epoch's turn
            missing_users[int(r["turn_index"])] = u_m
            missing_hash8[int(r["turn_index"])] = ch_m[:8]
    if tail_eligible and missing_users and f"agy_mirror_{agy8}_t".encode("utf-8") in raw_bytes:
        mirror_id_re = re.compile(r"^agy_mirror_" + re.escape(agy8) + r"_t(\d+)_([0-9a-f]{8})(?:_r(\d+))?$")
        turn_order: list[str] = []
        turn_seen: set[str] = set()
        turn_users: dict[str, str] = {}
        for rl_b in raw_lines_list:
            if b'"turn_id"' not in rl_b:
                continue
            try:
                l_obj = json.loads(rl_b.decode("utf-8", errors="replace"))
            except Exception:
                continue
            l_pay = l_obj.get("payload") if isinstance(l_obj, dict) and isinstance(l_obj.get("payload"), dict) else {}
            l_tid = str(l_pay.get("turn_id") or "")
            if not l_tid and isinstance(l_pay.get("turn_attribution"), dict):
                l_tid = str(l_pay["turn_attribution"].get("turn_id") or "")
            if not l_tid:
                continue
            if l_tid not in turn_seen:
                turn_seen.add(l_tid)
                turn_order.append(l_tid)
            l_item = l_pay.get("item") if isinstance(l_pay.get("item"), dict) else {}
            if l_pay.get("type") == "item_completed" and l_item.get("type") == "UserMessage" and l_tid not in turn_users:
                turn_users[l_tid] = "\n".join(
                    str(c.get("text") or "") for c in (l_item.get("content") or []) if isinstance(c, dict)
                ).strip()
        min_missing = min(missing_users)
        first_stale = next(
            (
                pos
                for pos, o_tid in enumerate(turn_order)
                if (m_o := mirror_id_re.match(o_tid)) is not None and int(m_o.group(1)) >= min_missing
            ),
            None,
        )
        if first_stale is not None:
            tail_ids = turn_order[first_stale:]
            tail_ok = True
            for o_tid in tail_ids:
                m_o = mirror_id_re.match(o_tid)
                if m_o is None or int(m_o.group(1)) not in missing_users:
                    tail_ok = False  # a native Codex turn (or an unrelated mirror turn) follows -> never rewrite
                    break
                if m_o.group(2) == missing_hash8[int(m_o.group(1))]:
                    tail_ok = False  # same content already projected (other epoch) -> not a stale interim copy
                    break
                if m_o.group(3) and turn_users.get(o_tid, "") != missing_users[int(m_o.group(1))]:
                    tail_ok = False
                    break
            cut_res = _find_turn_cut_in_jsonl(rollout_file, tail_ids[0]) if tail_ok else None
            if cut_res is not None:
                t_cut_off, t_cut_ord = cut_res
                truncated_ok = False
                try:
                    with rollout_file.open("r+b") as tf:
                        tf.truncate(t_cut_off)
                    truncated_ok = True
                except OSError as exc:
                    log_err(f"Warning: in-place tail replacement truncate of {rollout_file} failed: {exc}")
                if truncated_ok:
                    tail_replaced = True
                    tail_removed_ids = list(tail_ids)
                    if CODEX_HISTORY_DB.exists() and (
                        not is_history_base_seg or _extract_seg_branch_id_v41(rollout_file, tid, tid).lower() == tid.lower()
                    ):
                        try:
                            con_hx = sqlite3.connect(str(CODEX_HISTORY_DB), timeout=5.0)
                            try:
                                con_hx.execute("PRAGMA busy_timeout=5000")
                                con_hx.execute("DELETE FROM thread_items WHERE thread_id = ? AND rollout_ordinal >= ?", (tid, t_cut_ord))
                                con_hx.execute("DELETE FROM thread_turns WHERE thread_id = ? AND rollout_ordinal >= ?", (tid, t_cut_ord))
                                con_hx.execute(
                                    "UPDATE thread_history_projection_state SET next_rollout_byte_offset = ?, next_rollout_ordinal = ? WHERE thread_id = ?",
                                    (t_cut_off, t_cut_ord, tid),
                                )
                                con_hx.commit()
                            finally:
                                con_hx.close()
                        except Exception as exc:
                            log_err(f"Warning: pruning thread_history_1 after in-place tail replacement failed for {tid}: {exc}")
                    try:
                        (
                            raw_bytes,
                            raw_lines_list,
                            is_history_base_seg,
                            hb_end_ord,
                            max_file_ord,
                            existing_turn_ids,
                            projected_ts,
                        ) = _load_rollout_view()
                    except OSError as exc:
                        return {"ok": False, "written": 0, "pending_turns": len(kept), "locked": was_writer_locked, "error": str(exc)}

    needs_leading_nl = bool(raw_bytes and not raw_bytes.endswith(b"\n"))
    cur_byte = len(raw_bytes) + (1 if needs_leading_nl else 0)
    next_ord = (max_file_ord + 1) if max_file_ord >= 0 else len(raw_lines_list)

    append_chunks: list[bytes] = [b"\n"] if needs_leading_nl else []
    proj_turns: list[tuple[Any, ...]] = []
    proj_items: list[tuple[Any, ...]] = []
    written_count = 0
    first_user_preview = ""

    base_ts = int(time.time())
    for offset_idx, r in enumerate(kept):
        t_idx = int(r["turn_index"])
        u_txt = str(r["user_text"] or "").strip()
        a_txt_raw = str(r["assistant_text"] or "").strip()
        chash = str(r["content_hash"] or _turn_content_hash(u_txt, a_txt_raw))
        a_txt = _strip_next_step_suggestions(a_txt_raw)
        turn_id, already_projected = _resolve_mirror_turn_id(r, chash)
        if not first_user_preview and u_txt:
            first_user_preview = compact_title(u_txt, "", max_len=120)
        if already_projected:
            continue
        rec_ts = int(r["created_at"] or 0)
        sec = rec_ts if rec_ts > 0 else (base_ts + offset_idx)
        ms = sec * 1000
        ts_iso = dt.datetime.fromtimestamp(sec, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        u_item_id = f"{turn_id}_u"
        a_item_id = f"{turn_id}_a"
        u_cli_id = f"{turn_id}_c"

        evs = [
            {
                "timestamp": ts_iso,
                "ordinal": next_ord,
                "type": "event_msg",
                "payload": {
                    "type": "task_started",
                    "turn_attribution": {
                        "turn_id": turn_id,
                        "turn_trigger": "composer",
                        "parent_turn_id": None,
                        "initiating_agent_path": None,
                        "root_turn_id": turn_id,
                    },
                    "turn_id": turn_id,
                },
            },
            {
                "timestamp": ts_iso,
                "ordinal": next_ord + 1,
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "id": u_item_id,
                    "role": "user",
                    "content": [{"type": "input_text", "text": u_txt}],
                },
            },
            {
                "timestamp": ts_iso,
                "ordinal": next_ord + 2,
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "thread_id": tid,
                    "turn_id": turn_id,
                    "item": {
                        "type": "UserMessage",
                        "id": u_item_id,
                        "client_id": u_cli_id,
                        "content": [{"type": "text", "text": u_txt}],
                    },
                    "started_at_ms": ms,
                    "completed_at_ms": ms,
                },
            },
            {
                "timestamp": ts_iso,
                "ordinal": next_ord + 3,
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "thread_id": tid,
                    "turn_id": turn_id,
                    "item": {
                        "type": "AgentMessage",
                        "id": a_item_id,
                        "content": [{"type": "Text", "text": a_txt}],
                    },
                    "started_at_ms": ms + 5,
                    "completed_at_ms": ms + 20,
                },
            },
            {
                "timestamp": ts_iso,
                "ordinal": next_ord + 4,
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "status": "completed",
                    "id": a_item_id,
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": a_txt, "annotations": []}],
                },
            },
            {
                "timestamp": ts_iso,
                "ordinal": next_ord + 5,
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "root_turn_id": turn_id,
                    "turn_id": turn_id,
                    "last_agent_message": a_txt,
                    "started_at": sec,
                    "completed_at": sec,
                    "duration_ms": 20,
                },
            },
        ]

        start_ord = next_ord
        start_byte = cur_byte
        for ev in evs:
            line_b = (json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            append_chunks.append(line_b)
            cur_byte += len(line_b)
            next_ord += 1
        end_ord = next_ord - 1
        end_byte = cur_byte

        u_item_json = json.dumps(
            {
                "type": "userMessage",
                "id": u_item_id,
                "clientId": u_cli_id,
                "content": [{"type": "text", "text": u_txt, "text_elements": []}],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        a_item_json = json.dumps(
            {
                "type": "agentMessage",
                "id": a_item_id,
                "text": a_txt,
                "phase": None,
                "memoryCitation": None,
                "delivery": None,
                "questions": None,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        proj_turns.append((tid, turn_id, turn_id, start_ord, start_byte, end_ord, end_byte, "completed", None, sec, sec, 20, u_item_id, a_item_id))
        proj_items.append((tid, turn_id, u_item_id, start_ord + 2, ms, u_item_json, "userMessage", start_ord + 2, ms, ms))
        proj_items.append((tid, turn_id, a_item_id, start_ord + 3, ms + 5, a_item_json, "agentMessage", start_ord + 3, ms + 5, ms + 20))
        written_count += 1

    if append_chunks:
        with rollout_file.open("ab") as bf:
            bf.write(b"".join(append_chunks))

        if CODEX_HISTORY_DB.exists() and (
            not is_history_base_seg or _extract_seg_branch_id_v41(rollout_file, tid, tid).lower() == tid.lower()
        ):
            try:
                con_hw = sqlite3.connect(str(CODEX_HISTORY_DB), timeout=5.0)
                try:
                    con_hw.execute("PRAGMA busy_timeout=5000")
                    con_hw.executemany(
                        """
                        INSERT OR REPLACE INTO thread_turns (
                            thread_id, turn_id, root_turn_id, rollout_ordinal, rollout_byte_offset,
                            rollout_end_ordinal, rollout_end_byte_offset, status, error_json,
                            started_at, completed_at, duration_ms, first_user_item_id, final_agent_item_id
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        proj_turns,
                    )
                    con_hw.executemany(
                        """
                        INSERT OR REPLACE INTO thread_items (
                            thread_id, turn_id, item_id, rollout_ordinal, created_at_ms,
                            item_json, item_type, updated_at_ordinal, started_at_ms, completed_at_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        proj_items,
                    )
                    if tail_replaced:
                        # v3.9.7: after an in-place tail rewrite the projection cursor must equal the real new EOF
                        con_hw.execute(
                            """
                            INSERT INTO thread_history_projection_state (thread_id, next_rollout_byte_offset, next_rollout_ordinal)
                            VALUES (?, ?, ?)
                            ON CONFLICT(thread_id) DO UPDATE SET
                                next_rollout_byte_offset = excluded.next_rollout_byte_offset,
                                next_rollout_ordinal = excluded.next_rollout_ordinal
                            """,
                            (tid, cur_byte, next_ord),
                        )
                    else:
                        con_hw.execute(
                            """
                            INSERT INTO thread_history_projection_state (thread_id, next_rollout_byte_offset, next_rollout_ordinal)
                            VALUES (?, ?, ?)
                            ON CONFLICT(thread_id) DO UPDATE SET
                                next_rollout_byte_offset = MAX(thread_history_projection_state.next_rollout_byte_offset, excluded.next_rollout_byte_offset),
                                next_rollout_ordinal = MAX(thread_history_projection_state.next_rollout_ordinal, excluded.next_rollout_ordinal)
                            """,
                            (tid, cur_byte, next_ord),
                        )
                    con_hw.commit()
                finally:
                    con_hw.close()
            except Exception as exc:
                log_err(f"Warning: projecting Antigravity turns into thread_history_1.sqlite failed: {exc}")

        if CODEX_STATE_DB.exists() and first_user_preview:
            try:
                con_sw = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
                try:
                    con_sw.execute("PRAGMA busy_timeout=5000")
                    now_s = now_ts()
                    now_ms = now_s * 1000
                    con_sw.execute(
                        """
                        UPDATE threads SET
                            title = CASE WHEN title = '' THEN ? ELSE title END,
                            preview = CASE WHEN preview = '' THEN ? ELSE preview END,
                            first_user_message = CASE WHEN first_user_message = '' THEN ? ELSE first_user_message END,
                            has_user_event = 1,
                            thread_source = COALESCE(NULLIF(thread_source, ''), 'user'),
                            originator = CASE WHEN originator IS NULL OR originator = '' OR originator = 'codex-agy-bridge' THEN 'Codex Desktop' ELSE originator END,
                            updated_at = MAX(updated_at, ?),
                            updated_at_ms = MAX(updated_at_ms, ?),
                            recency_at = MAX(recency_at, ?),
                            recency_at_ms = MAX(recency_at_ms, ?)
                        WHERE id = ?
                        """,
                        (first_user_preview, first_user_preview, first_user_preview, now_s, now_ms, now_s, now_ms, tid),
                    )
                    con_sw.commit()
                    _invalidate_codex_state_cache(tid)
                finally:
                    con_sw.close()
            except Exception as exc:
                log_err(f"Warning: updating threads in state_5.sqlite failed: {exc}")
        if notify_desktop:
            _sync_codex_desktop_catalog_db(tid, action="upsert")
            _notify_codex_desktop_ipc(tid, event="updated", cwd=cwd)

    # Only advance Codex->Agy watermark when Codex is NOT currently writer-locked in RAM;
    # while writer-locked, leave the delta unconsumed so UserPromptSubmit injects it into live RAM too.
    if not was_writer_locked:
        _set_watermark(bridge_con, "codex", tid, "antigravity", partner_agy, max_turn_seen, now_ts(), max_hash_seen)
        pending_file = TRANSCRIPTS_DIR / f"pending_for_codex_{tid}.md"
        if pending_file.exists():
            try:
                pending_file.unlink()
            except OSError:
                pass
    if tail_replaced:
        _ROLLOUT_SEGMENTS_MEM_CACHE.pop(tid, None)
        _SEGMENT_EVENTS_MEM_CACHE.clear()
        try:
            bridge_con.execute("DELETE FROM rollout_segment_cache WHERE thread_id = ?", (tid,))
            bridge_con.commit()
        except Exception:
            pass
        try:
            ingest_codex_thread_turns(bridge_con, tid, cwd, force=True, export_transcript=True, suppress_revert_flag=True)
        except Exception as exc:
            log_err(f"Warning: re-ingesting {tid} after in-place tail replacement failed: {exc}")
    elif append_chunks:
        try:
            ingest_codex_thread_turns(bridge_con, tid, cwd, force=True, export_transcript=False)
        except Exception:
            pass
    return {
        "ok": True,
        "written": written_count,
        "pending_turns": len(kept) if was_writer_locked else 0,
        "locked": was_writer_locked,
        "rollout_path": str(rollout_file),
        "tail_replaced": tail_replaced,
        "replaced_turn_ids": tail_removed_ids,
    }


# ---------------------------------------------------------------------------
# ChatGPT/Codex -> Antigravity Conversation DB & UI Materialization
# ---------------------------------------------------------------------------

def _pb_varint(value: int) -> bytes:
    out = bytearray()
    v = int(value)
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v & 0x7F)
    return bytes(out)


def _pb_field(fnum: int, wtype: int, data: int | str | bytes) -> bytes:
    tag = _pb_varint((fnum << 3) | wtype)
    if wtype == 0:
        return tag + _pb_varint(int(data))
    if wtype == 2:
        b = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        return tag + _pb_varint(len(b)) + b
    raise ValueError(f"Unsupported protobuf wire type: {wtype}")


def _pb_ts(sec: int, nanos: int = 0) -> bytes:
    return _pb_field(1, 0, max(0, int(sec))) + (_pb_field(2, 0, int(nanos)) if nanos else b"")


def _pb_decode_fields(buf: bytes | None) -> list[tuple[int, int, int | bytes]]:
    """Minimal zero-dependency protobuf wire-format decoder returning `(field_num, wire_type, value)` tuples."""
    if not buf:
        return []
    out: list[tuple[int, int, int | bytes]] = []
    i = 0
    n = len(buf)
    while i < n:
        tag = 0
        shift = 0
        while i < n:
            b = buf[i]
            i += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
            if shift > 63:
                return out
        fnum = tag >> 3
        wtype = tag & 0x7
        if fnum <= 0:
            break
        if wtype == 0:
            val = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
                if shift > 63:
                    return out
            out.append((fnum, 0, val))
        elif wtype == 2:
            ln = 0
            shift = 0
            while i < n:
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
                if shift > 63:
                    return out
            if ln < 0 or i + ln > n:
                break
            out.append((fnum, 2, buf[i : i + ln]))
            i += ln
        elif wtype == 1:
            if i + 8 > n:
                break
            out.append((fnum, 1, buf[i : i + 8]))
            i += 8
        elif wtype == 5:
            if i + 4 > n:
                break
            out.append((fnum, 5, buf[i : i + 4]))
            i += 4
        else:
            break
    return out


def _maybe_decompress_agy_blob(buf: bytes | None, step_format: int = 0) -> bytes:
    if not buf:
        return b""
    raw = bytes(buf)
    if (step_format != 0 or raw.startswith(b"\x28\xb5\x2f\xfd")) and zstd is not None and raw.startswith(b"\x28\xb5\x2f\xfd"):
        try:
            return zstd.decompress(raw)
        except Exception:
            return raw
    return raw


_AGY_TRAJ_TYPE_CACHE: dict[str, tuple[tuple[int, int, int], int]] = {}
_AGY_FORK_LINEAGE_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, Any] | None]] = {}
_AGY_DB_STEP_TURNS_CACHE: dict[str, tuple[tuple[int, int, int], list[dict[str, Any]]]] = {}


def _get_agy_db_trajectory_type(cid: str) -> int:
    """Return `trajectory_meta.trajectory_type` from `conversations/<cid>.db` (`22` = inline Side Question, `4` = Cascade)."""
    clean_id = (cid or "").strip()
    if not clean_id:
        return 0
    db_path = AGY_CONVERSATIONS_DIR / f"{clean_id}.db"
    if not db_path.exists():
        _AGY_TRAJ_TYPE_CACHE.pop(clean_id, None)
        return 0
    sig = _sqlite_db_sig(db_path)
    hit = _AGY_TRAJ_TYPE_CACHE.get(clean_id)
    if hit is not None and hit[0] == sig:
        return hit[1]
    traj_type = 0
    con = open_ro_sqlite(db_path)
    if con is not None:
        try:
            row = con.execute("SELECT trajectory_type FROM trajectory_meta LIMIT 1").fetchone()
            if row and row[0] is not None:
                traj_type = int(row[0])
        except Exception:
            traj_type = 0
        finally:
            con.close()
    if len(_AGY_TRAJ_TYPE_CACHE) > 2048:
        _AGY_TRAJ_TYPE_CACHE.clear()
    _AGY_TRAJ_TYPE_CACHE[clean_id] = (sig, traj_type)
    return traj_type


def _get_agy_side_question_cids_from_annotations() -> set[str]:
    """Return all inline `side_question_cascade_ids` referenced across active `annotations/*.pbtxt` files."""
    _get_agy_annotations_snapshot()
    out: set[str] = set()
    for _cid, (_sig, parsed) in list(_PB_ANN_MEM_CACHE.items()):
        for sq_id in parsed.get("side_question_cascade_ids") or ():
            if sq_id:
                out.add(str(sq_id))
    return out


def _is_agy_side_question_conversation(cid: str) -> bool:
    clean_id = (cid or "").strip()
    if not clean_id:
        return False
    if _get_agy_db_trajectory_type(clean_id) == 22:
        return True
    if clean_id in _get_agy_side_question_cids_from_annotations():
        return True
    return False


def _read_agy_fork_lineage(cid: str) -> dict[str, Any] | None:
    """Decode `parent_references` of `conversations/<cid>.db` for promoted/forked top-level Antigravity sessions."""
    clean_id = (cid or "").strip()
    if not clean_id:
        return None
    db_path = AGY_CONVERSATIONS_DIR / f"{clean_id}.db"
    if not db_path.exists():
        _AGY_FORK_LINEAGE_CACHE.pop(clean_id, None)
        return None
    sig = _sqlite_db_sig(db_path)
    hit = _AGY_FORK_LINEAGE_CACHE.get(clean_id)
    if hit is not None and hit[0] == sig:
        return hit[1]

    res: dict[str, Any] | None = None
    con = open_ro_sqlite(db_path)
    if con is not None:
        try:
            tm_row = con.execute("SELECT trajectory_type FROM trajectory_meta LIMIT 1").fetchone()
            own_ttype = int(tm_row[0]) if (tm_row and tm_row[0] is not None) else 4
            if own_ttype != 22:
                has_pref = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='parent_references'"
                ).fetchone()
                if has_pref is not None:
                    rows = con.execute("SELECT idx, data FROM parent_references ORDER BY idx ASC").fetchall()
                    parent_cid = ""
                    parent_fork_step = -1
                    side_cid = ""
                    side_step = -1
                    for _idx, blob in rows:
                        if not blob:
                            continue
                        f_step = 0
                        f_ttype = 0
                        f_cid = ""
                        for fnum, wtype, fval in _pb_decode_fields(bytes(blob)):
                            if fnum == 2 and wtype == 0 and isinstance(fval, int):
                                f_step = int(fval)
                            elif fnum == 3 and wtype == 0 and isinstance(fval, int):
                                f_ttype = int(fval)
                            elif fnum == 6 and wtype == 2 and isinstance(fval, bytes):
                                f_cid = fval.decode("utf-8", errors="replace").strip()
                        if not f_cid or f_cid.lower() == clean_id.lower():
                            continue
                        if f_ttype == 4:
                            parent_cid = f_cid
                            parent_fork_step = f_step
                        elif f_ttype == 22:
                            side_cid = f_cid
                            side_step = f_step
                    if parent_cid:
                        res = {
                            "cid": clean_id,
                            "parent_cid": parent_cid,
                            "parent_fork_step_index": parent_fork_step,
                            "side_cid": side_cid,
                            "side_step_index": side_step,
                        }
        except Exception:
            res = None
        finally:
            con.close()

    if len(_AGY_FORK_LINEAGE_CACHE) > 2048:
        _AGY_FORK_LINEAGE_CACHE.clear()
    _AGY_FORK_LINEAGE_CACHE[clean_id] = (sig, res)
    return res


def _extract_turns_from_agy_db_steps(
    cid: str,
    max_step_exclusive: int | None = None,
) -> list[dict[str, Any]]:
    """Read-only extractor of completed Q&A turns from `conversations/<cid>.db` `steps` table (mtime-cached)."""
    clean_id = (cid or "").strip()
    if not clean_id:
        return []
    db_path = AGY_CONVERSATIONS_DIR / f"{clean_id}.db"
    if not db_path.exists():
        _AGY_DB_STEP_TURNS_CACHE.pop(clean_id, None)
        return []
    sig = _sqlite_db_sig(db_path)
    hit = _AGY_DB_STEP_TURNS_CACHE.get(clean_id)
    all_turns: list[dict[str, Any]] | None = hit[1] if (hit is not None and hit[0] == sig) else None

    if all_turns is None:
        parsed_list: list[dict[str, Any]] = []
        con = open_ro_sqlite(db_path)
        if con is not None:
            try:
                has_steps = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'"
                ).fetchone()
                if has_steps is not None:
                    rows = con.execute(
                        "SELECT idx, step_type, status, step_format, metadata, step_payload "
                        "FROM steps WHERE step_type IN (14, 15) ORDER BY idx ASC"
                    ).fetchall()
                    cur: dict[str, Any] | None = None

                    def _flush_db_cur() -> None:
                        nonlocal cur
                        if cur is not None:
                            asst_eff = cur["post_subagent_parts"] or cur["assistant_parts"]
                            if "\n\n".join(asst_eff).strip():
                                parsed_list.append(cur)
                            cur = None

                    for idx_r, stype_r, _status_r, sfmt_r, meta_b, pay_b in rows:
                        step_idx = int(idx_r)
                        stype = int(stype_r or 0)
                        sfmt = int(sfmt_r or 0)
                        m_raw = _maybe_decompress_agy_blob(meta_b, 0)
                        p_raw = _maybe_decompress_agy_blob(pay_b, sfmt)
                        sec = 0
                        src_code = 0
                        exec_id = ""
                        for fnum, wtype, fval in _pb_decode_fields(m_raw):
                            if fnum == 1 and wtype == 2 and isinstance(fval, bytes):
                                for tf_n, tf_w, tf_v in _pb_decode_fields(fval):
                                    if tf_n == 1 and tf_w == 0 and isinstance(tf_v, int):
                                        sec = int(tf_v)
                            elif fnum == 3 and wtype == 0 and isinstance(fval, int):
                                src_code = int(fval)
                            elif fnum == 12 and wtype == 2 and isinstance(fval, bytes):
                                exec_id = fval.decode("utf-8", errors="replace").strip()

                        if stype == 14:
                            if src_code not in (0, 4):
                                continue
                            raw_u = ""
                            chunk_parts: list[str] = []
                            for pf_n, pf_w, pf_v in _pb_decode_fields(p_raw):
                                if pf_n == 19 and pf_w == 2 and isinstance(pf_v, bytes):
                                    for uf_n, uf_w, uf_v in _pb_decode_fields(pf_v):
                                        if uf_n == 2 and uf_w == 2 and isinstance(uf_v, bytes):
                                            raw_u = uf_v.decode("utf-8", errors="replace")
                                        elif uf_n == 3 and uf_w == 2 and isinstance(uf_v, bytes):
                                            for cf_n, cf_w, cf_v in _pb_decode_fields(uf_v):
                                                if cf_n == 1 and cf_w == 2 and isinstance(cf_v, bytes):
                                                    chunk_parts.append(cf_v.decode("utf-8", errors="replace"))
                            if not raw_u and chunk_parts:
                                raw_u = "".join(chunk_parts)
                            clean_u = _strip_user_request_wrappers(raw_u)
                            if not clean_u:
                                continue
                            _flush_db_cur()
                            is_mirror = exec_id.startswith("codex_mirror_")
                            is_seed = 1 if (
                                clean_u.startswith("# 历史会话与全量记忆同步：")
                                or clean_u.startswith("# 历史会话与记忆同步：")
                            ) else 0
                            cur = {
                                "u_step_idx": step_idx,
                                "last_step_idx": step_idx,
                                "is_mirror": is_mirror,
                                "ram_loaded": True,
                                "exec_id": exec_id,
                                "user_text": clean_u,
                                "assistant_parts": [],
                                "tools": [],
                                "is_handoff_seed": is_seed,
                                "started_ts": sec,
                                "completed_ts": sec,
                                "last_event_ts": sec,
                                "invoked_subagent": False,
                                "pending_subagents": set(),
                                "subagent_replied": False,
                                "awaiting_reply": False,
                                "post_subagent_parts": [],
                                "last_planner_had_tools": False,
                            }
                        elif stype == 15 and cur is not None:
                            cur["last_step_idx"] = step_idx
                            if sec > 0:
                                cur["completed_ts"] = sec
                                cur["last_event_ts"] = max(int(cur.get("last_event_ts") or 0), sec)
                            resp_1 = ""
                            resp_8 = ""
                            raw_tcalls: list[tuple[str, str]] = []
                            for pf_n, pf_w, pf_v in _pb_decode_fields(p_raw):
                                if pf_n == 20 and pf_w == 2 and isinstance(pf_v, bytes):
                                    for rf_n, rf_w, rf_v in _pb_decode_fields(pf_v):
                                        if rf_n == 1 and rf_w == 2 and isinstance(rf_v, bytes):
                                            resp_1 = rf_v.decode("utf-8", errors="replace")
                                        elif rf_n == 8 and rf_w == 2 and isinstance(rf_v, bytes):
                                            resp_8 = rf_v.decode("utf-8", errors="replace")
                                        elif rf_n == 7 and rf_w == 2 and isinstance(rf_v, bytes):
                                            tc_name = ""
                                            tc_args = ""
                                            for tf_n, tf_w, tf_v in _pb_decode_fields(rf_v):
                                                if tf_n == 2 and tf_w == 2 and isinstance(tf_v, bytes):
                                                    tc_name = tf_v.decode("utf-8", errors="replace").strip()
                                                elif tf_n == 3 and tf_w == 2 and isinstance(tf_v, bytes):
                                                    tc_args = tf_v.decode("utf-8", errors="replace").strip()
                                            if tc_name:
                                                raw_tcalls.append((tc_name, tc_args))
                            raw_a = resp_8 if resp_8 else resp_1
                            if not cur["is_mirror"] and "<SYSTEM_MESSAGE>" in raw_a:
                                pr_senders = _extract_subagent_message_senders(raw_a)
                                if pr_senders:
                                    for snd in pr_senders:
                                        cur["pending_subagents"].discard(snd)
                                    if cur["invoked_subagent"] or any(tn == "invoke_subagent" for tn, _ in raw_tcalls):
                                        cur["subagent_replied"] = True
                                        cur["post_subagent_parts"] = []
                            clean_a = _strip_system_message_blocks(raw_a).strip() if not cur["is_mirror"] else raw_a.strip()
                            if not cur["is_mirror"]:
                                for raw_tname, raw_targs in raw_tcalls:
                                    if raw_tname == "invoke_subagent":
                                        cur["invoked_subagent"] = True
                                    tname = raw_tname
                                    if raw_tname in ("call_mcp_tool", "invoke_subagent") and raw_targs:
                                        try:
                                            tobj = json.loads(raw_targs)
                                            if isinstance(tobj, list) and tobj and isinstance(tobj[0], dict):
                                                tobj = tobj[0]
                                            if isinstance(tobj, dict):
                                                if raw_tname == "call_mcp_tool":
                                                    sn = str(tobj.get("ServerName") or "").strip().strip('"')
                                                    tn = str(tobj.get("ToolName") or "").strip().strip('"')
                                                    if sn or tn:
                                                        tname = f"call_mcp_tool({sn}:{tn})"
                                                elif raw_tname == "invoke_subagent":
                                                    sr = str(tobj.get("Role") or tobj.get("TypeName") or "").strip()
                                                    if sr:
                                                        tname = f"invoke_subagent({sr})"
                                        except Exception:
                                            pass
                                    if tname and tname not in cur["tools"]:
                                        cur["tools"].append(tname)
                            if clean_a:
                                cur["assistant_parts"].append(clean_a)
                                if cur["subagent_replied"]:
                                    cur["post_subagent_parts"].append(clean_a)
                    _flush_db_cur()
            except Exception as exc:
                log_err(f"Warning: extracting steps from {db_path.name} failed: {exc}")
            finally:
                con.close()
        all_turns = parsed_list
        if len(_AGY_DB_STEP_TURNS_CACHE) > 512:
            _AGY_DB_STEP_TURNS_CACHE.clear()
        _AGY_DB_STEP_TURNS_CACHE[clean_id] = (sig, all_turns)

    if max_step_exclusive is not None:
        return [
            dict(t)
            for t in all_turns
            if t.get("u_step_idx") is not None and int(t["u_step_idx"]) < int(max_step_exclusive)
        ]
    return [dict(t) for t in all_turns]


def _build_agy_step_meta(
    sec: int,
    source: int,
    exec_id: str,
    traj_id: str,
    step_idx: int,
    cascade_id: str,
    tool_id: str,
) -> bytes:
    tinfo = (
        _pb_field(1, 2, traj_id)
        + (_pb_field(2, 0, step_idx) if step_idx > 0 else b"")
        + _pb_field(4, 2, cascade_id)
    )
    status_trans = _pb_field(1, 2, _pb_field(1, 0, 3) + _pb_field(2, 2, _pb_ts(sec, 2000000)))
    return b"".join([
        _pb_field(1, 2, _pb_ts(sec, 1000000)),
        _pb_field(3, 0, source),
        _pb_field(8, 2, _pb_ts(sec, 2000000)),
        _pb_field(12, 2, exec_id),
        _pb_field(20, 2, tinfo),
        _pb_field(26, 2, status_trans),
        _pb_field(32, 2, _pb_ts(sec, 2000000)),
        _pb_field(35, 2, tool_id),
    ])


def _build_agy_user_input_step(
    sec: int,
    exec_id: str,
    traj_id: str,
    step_idx: int,
    cascade_id: str,
    user_text: str,
    client_msg_id: str,
) -> tuple[bytes, bytes]:
    tool_id = hashlib.sha256(f"{exec_id}:u:{step_idx}".encode("utf-8")).hexdigest()[:32]
    meta = _build_agy_step_meta(sec, 4, exec_id, traj_id, step_idx, cascade_id, tool_id)
    ui_msg = (
        _pb_field(2, 2, user_text)
        + _pb_field(3, 2, _pb_field(1, 2, user_text))
        + _pb_field(19, 2, client_msg_id)
    )
    payload = _pb_field(1, 0, 14) + _pb_field(4, 0, 3) + _pb_field(5, 2, meta) + _pb_field(19, 2, ui_msg)
    return meta, payload


def _build_agy_planner_response_step(
    sec: int,
    exec_id: str,
    traj_id: str,
    step_idx: int,
    cascade_id: str,
    reply_text: str,
) -> tuple[bytes, bytes]:
    resp_id = hashlib.sha256(f"{exec_id}:a:{step_idx}".encode("utf-8")).hexdigest()[:24]
    meta = _build_agy_step_meta(sec, 2, exec_id, traj_id, step_idx, cascade_id, resp_id)
    pr_msg = (
        _pb_field(1, 2, reply_text)
        + _pb_field(6, 2, resp_id)
        + _pb_field(8, 2, reply_text)
        + _pb_field(12, 0, 2)
        + _pb_field(15, 2, resp_id)
    )
    payload = _pb_field(1, 0, 15) + _pb_field(4, 0, 3) + _pb_field(5, 2, meta) + _pb_field(20, 2, pr_msg)
    return meta, payload


def _build_agy_tmeta_blob(cwd: str, sec: int, init_state_id: str, cascade_id: str, project_id: str) -> bytes:
    parts: list[bytes] = []
    if cwd:
        p_uri = Path(strip_win_extended_prefix(cwd)).as_uri()
        parts.append(_pb_field(1, 2, _pb_field(1, 2, p_uri)))
    parts.append(_pb_field(2, 2, _pb_ts(sec, 1000)))
    parts.append(_pb_field(3, 2, init_state_id))
    parts.append(_pb_field(6, 2, cascade_id))
    if project_id:
        parts.append(_pb_field(18, 2, project_id))
    return b"".join(parts)


def _is_unreachable_dummy_ls_addr(ls_addr: str) -> bool:
    a = (ls_addr or "").strip().rstrip("/")
    return not a or a.endswith(":9")


def _call_agy_ls_rpc(method: str, payload: dict[str, Any], ls_address: str, csrf_token: str, timeout: int | float = 10) -> dict[str, Any]:
    if _is_unreachable_dummy_ls_addr(ls_address):
        raise urllib.error.URLError(f"Unreachable dummy LS address: {ls_address}")
    addr_clean = (ls_address or "").strip().rstrip("/")
    base_url = addr_clean if addr_clean.startswith(("http://", "https://")) else f"http://{addr_clean}"
    url = f"{base_url}/exa.language_server_pb.LanguageServerService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-codeium-csrf-token": csrf_token,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            out = json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        finally:
            exc.close()
        raise RuntimeError(f"LanguageServerService/{method} HTTP {exc.code}: {err_body}") from None
    if method not in ("GetCascadeTrajectorySteps", "LoadTrajectory", "GetAllCascadeTrajectories"):
        _invalidate_agy_state_cache(
            str(payload.get("cascadeId") or payload.get("conversationId") or ""),
            bump_ls=True,
        )
    return out


def _ensure_agy_conv_db_schema(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA busy_timeout=5000")
    uv_row = con.execute("PRAGMA user_version").fetchone()
    if uv_row and int(uv_row[0] or 0) >= 1:
        has_steps = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'"
        ).fetchone()
        if has_steps is not None:
            return
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS `trajectory_meta` (`trajectory_id` text,`cascade_id` text,`trajectory_type` integer,`source` integer,PRIMARY KEY (`trajectory_id`));
        CREATE TABLE IF NOT EXISTS `steps` (`idx` integer,`step_type` integer NOT NULL DEFAULT 0,`status` integer NOT NULL DEFAULT 0,`has_subtrajectory` numeric NOT NULL DEFAULT false,`metadata` blob,`error_details` blob,`permissions` blob,`task_details` blob,`render_info` blob,`step_payload` blob,`step_format` integer NOT NULL DEFAULT 0,PRIMARY KEY (`idx`));
        CREATE TABLE IF NOT EXISTS `gen_metadata` (`idx` integer,`data` blob,`size` integer NOT NULL DEFAULT 0,PRIMARY KEY (`idx`));
        CREATE TABLE IF NOT EXISTS `executor_metadata` (`idx` integer,`data` blob,PRIMARY KEY (`idx`));
        CREATE TABLE IF NOT EXISTS `parent_references` (`idx` integer,`data` blob,PRIMARY KEY (`idx`));
        CREATE TABLE IF NOT EXISTS `trajectory_metadata_blob` (`id` text DEFAULT "main",`data` blob,PRIMARY KEY (`id`));
        CREATE TABLE IF NOT EXISTS `battle_mode_infos` (`idx` integer,`data` blob,PRIMARY KEY (`idx`));
        """
    )
    if not uv_row or int(uv_row[0] or 0) < 1:
        con.execute("PRAGMA user_version = 1")
    con.commit()


def _strip_codex_sync_quote_header(text: str) -> str:
    """Strip fallback `> 🔄 **ChatGPT Turn #...` quote header when turns are materialized as native bubbles."""
    raw = (text or "").strip()
    if not raw.startswith("> 🔄 **ChatGPT Turn #"):
        return raw
    lines = raw.splitlines()
    idx = 0
    while idx < len(lines):
        s = lines[idx].strip()
        if s.startswith(">") or s == "" or s == "---":
            idx += 1
        else:
            break
    rest = "\n".join(lines[idx:]).strip()
    return rest if rest else raw


def _collect_unified_turns_for_agy_ui(
    bridge_con: sqlite3.Connection,
    cwd: str,
    tid: str,
    agy_id: str,
) -> tuple[list[dict[str, Any]], int]:
    """Build a deduplicated chronological turn list merging both Codex and Antigravity turns for native UI rendering."""
    ingest_codex_thread_turns(bridge_con, tid, cwd, export_transcript=False)
    if agy_id:
        ingest_agy_transcript_turns(bridge_con, agy_id, cwd)

    codex_rows = bridge_con.execute(
        "SELECT turn_index, turn_key, user_text, assistant_text, is_handoff_seed, created_at "
        "FROM conversation_turn_ledger "
        "WHERE source_client = 'codex' AND session_id = ? "
        "AND TRIM(user_text) != '' AND TRIM(assistant_text) != '' "
        "ORDER BY turn_index ASC",
        (tid,),
    ).fetchall()

    unified: list[dict[str, Any]] = []
    max_native_codex_idx = 0
    seen_mirror_tags: set[str] = set()
    seen_pair_hashes: set[str] = set()

    for r in codex_rows:
        t_idx = int(r["turn_index"])
        t_key = str(r["turn_key"] or "")
        is_seed = int(r["is_handoff_seed"] or 0)
        u_txt = str(r["user_text"] or "").strip()
        a_raw = str(r["assistant_text"] or "").strip()
        a_txt = _strip_codex_sync_quote_header(_strip_next_step_suggestions(a_raw))
        sec = int(r["created_at"] or 0) or now_ts()

        is_self_mirror = ("_agy_mirror_" in t_key or t_key.startswith("agy_mirror_")) and _is_self_agy_mirror_turn_key(t_key, agy_id)
        is_legacy_seed = bool(is_seed != 0 and "agy_mirror_" not in t_key)
        if not is_legacy_seed and not is_self_mirror:
            if t_idx > max_native_codex_idx:
                max_native_codex_idx = t_idx
            if "agy_mirror_" in t_key:
                m_tag_anc = t_key[t_key.index("agy_mirror_") :]
                exec_id = f"codex_mirror_{m_tag_anc}"
            else:
                exec_id = f"codex_mirror_{tid[:8]}_t{t_idx}"
            unified.append({
                "exec_id": exec_id,
                "origin": "codex",
                "codex_turn_index": t_idx,
                "user_text": u_txt,
                "assistant_text": a_txt,
                "created_at": sec,
                "sort_ord": len(unified),
            })
            seen_pair_hashes.add(_turn_content_hash(u_txt, a_txt))
        elif is_self_mirror:
            m_tag = t_key[t_key.index("agy_mirror_") :]
            seen_mirror_tags.add(m_tag)
            seen_pair_hashes.add(_turn_content_hash(u_txt, a_txt))
            seen_pair_hashes.add(_turn_content_hash(u_txt, _strip_next_step_suggestions(a_raw)))
            unified.append({
                "exec_id": f"codex_mirror_{m_tag}",
                "origin": "antigravity",
                "user_text": u_txt,
                "assistant_text": a_txt,
                "created_at": sec,
                "sort_ord": len(unified),
            })

    rev_state_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?",
        (tid,),
    ).fetchone()
    reverted_tids_set: set[str] = set()
    latest_revert_ts = 0
    codex_just_reverted = False
    if rev_state_row:
        codex_just_reverted = int(rev_state_row["total_turns"] or 0) > 0
        try:
            rso = json.loads(str(rev_state_row["source_marker"] or "{}"))
            reverted_tids_set = set(rso.get("reverted_turn_ids") or [])
            latest_revert_ts = int(rso.get("latest_revert_ts") or 0)
        except Exception:
            pass

    if max_native_codex_idx == 0 and not codex_just_reverted and not reverted_tids_set:
        return [], 0

    if agy_id:
        pre_wm_idx = 0
        if codex_just_reverted:
            pre_wm_idx, _, _ = _get_watermark(bridge_con, "codex", tid, "antigravity", agy_id)
        agy_rows = bridge_con.execute(
            "SELECT turn_index, user_text, assistant_text, meta_text, content_hash, created_at "
            "FROM conversation_turn_ledger "
            "WHERE source_client = 'antigravity' AND session_id = ? "
            "AND is_handoff_seed = 0 AND TRIM(user_text) != '' AND TRIM(assistant_text) != '' "
            "ORDER BY turn_index ASC",
            (agy_id,),
        ).fetchall()
        extra_agy: list[dict[str, Any]] = []
        for ar in agy_rows:
            u_a = str(ar["user_text"] or "").strip()
            a_raw_a = str(ar["assistant_text"] or "").strip()
            if _is_codex_delegation_echo_turn(u_a, a_raw_a, str(ar["meta_text"] or "")):
                continue
            a_clean_a = _strip_codex_sync_quote_header(_strip_next_step_suggestions(a_raw_a))
            a_idx = int(ar["turn_index"])
            chash = str(ar["content_hash"] or _turn_content_hash(u_a, a_raw_a))
            cand_tag = f"agy_mirror_{agy_id[:8]}_t{a_idx}_{chash[:8]}"
            sec_a = int(ar["created_at"] or 0) or now_ts()
            if (
                cand_tag in seen_mirror_tags
                or _turn_content_hash(u_a, a_clean_a) in seen_pair_hashes
                or _turn_content_hash(u_a, _strip_next_step_suggestions(a_raw_a)) in seen_pair_hashes
                or cand_tag in reverted_tids_set
                or (latest_revert_ts > 0 and sec_a <= latest_revert_ts)
                or (codex_just_reverted and pre_wm_idx > 0 and a_idx <= pre_wm_idx)
            ):
                continue
            extra_agy.append({
                "exec_id": f"codex_mirror_{cand_tag}",
                "origin": "antigravity",
                "user_text": u_a,
                "assistant_text": a_clean_a,
                "created_at": sec_a,
                "sort_ord": 10000 + a_idx,
            })
        if extra_agy:
            unified.extend(extra_agy)
            unified.sort(key=lambda item: (int(item["created_at"]), int(item["sort_ord"])))

    eff_max_idx = max(
        max_native_codex_idx,
        len(unified) if (codex_just_reverted or reverted_tids_set) else 0,
        1 if codex_just_reverted else 0,
    )
    return unified, eff_max_idx


_CJK_FTS_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{3,}")


def _build_cjk_fts_suffix_tokens(text: str, max_chars: int = 24000) -> str:
    """Generate space-separated CJK suffix tokens so FTS5 unicode61 prefix queries match mid-phrase CJK terms."""
    if not text:
        return ""
    seen: set[str] = set()
    out: list[str] = []
    total = 0
    for m in _CJK_FTS_RUN_RE.finditer(text):
        run = m.group(0)
        n = len(run)
        for i in range(1, n - 1):
            tok = run[i : min(n, i + 12)]
            if len(tok) >= 2 and tok not in seen:
                seen.add(tok)
                out.append(tok)
                total += len(tok) + 1
                if total >= max_chars:
                    return " ".join(out)
    return " ".join(out)


def _cwd_to_agy_workspace_uris(cwd: str) -> tuple[str, str, str]:
    """Return (plain_file_uri, vscode_encoded_file_uri, workspace_basename) for a workspace path."""
    clean = strip_win_extended_prefix(cwd or "").strip()
    if not clean:
        return ("", "", "")
    if re.match(r"^[A-Za-z]:[\\/]", clean):
        drive = clean[0].lower()
        rest = clean[2:].replace("\\", "/").lstrip("/")
        parts_enc = "/".join(urllib.parse.quote(seg, safe="._-~") for seg in rest.split("/") if seg)
        plain_uri = f"file:///{drive}:/{parts_enc}" if parts_enc else f"file:///{drive}:/"
        enc_uri = f"file:///{drive}%3A/{parts_enc}" if parts_enc else f"file:///{drive}%3A/"
        ws_base = rest.rstrip("/").rsplit("/", 1)[-1] if rest.rstrip("/") else f"{drive}:"
        return (plain_uri, enc_uri, ws_base)
    if clean.startswith("/"):
        norm_p = "/" + "/".join(seg for seg in clean.replace("\\", "/").split("/") if seg)
        parts_enc = "/".join(urllib.parse.quote(seg, safe="._-~") for seg in norm_p.split("/") if seg)
        plain_uri = f"file:///{parts_enc}" if parts_enc else "file:///"
        ws_base = norm_p.rstrip("/").rsplit("/", 1)[-1] if norm_p != "/" else "/"
        return (plain_uri, plain_uri, ws_base)
    try:
        p_obj = Path(clean)
        p_uri = p_obj.resolve().as_uri()
        return (p_uri, p_uri, p_obj.name)
    except Exception:
        return ("", "", Path(clean).name)


def _parse_iso_or_sqlite_ts_to_ns(ts_str: str, fallback_sec: int = 0) -> tuple[int, int]:
    s = str(ts_str or "").strip()
    if not s:
        sec = fallback_sec if fallback_sec > 0 else now_ts()
        return (sec, 0)
    if s.endswith("Z"):
        s = s[:-1]
    for tz_sep in ("+", "-"):
        if tz_sep in s[10:]:
            s = s[: 10 + s[10:].index(tz_sep)]
            break
    s = s.replace(" ", "T")
    nanos = 0
    if "." in s:
        base, frac = s.split(".", 1)
        digits = "".join(ch for ch in frac if ch.isdigit())
        nanos = int((digits + "000000000")[:9]) if digits else 0
    else:
        base = s
    try:
        dt_obj = dt.datetime.strptime(base, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc)
        return (int(dt_obj.timestamp()), nanos)
    except Exception:
        sec = fallback_sec if fallback_sec > 0 else now_ts()
        return (sec, 0)


def _fmt_agy_sqlite_ts(sec: int, nanos: int = 0) -> str:
    eff_sec = sec if sec > 0 else now_ts()
    base = dt.datetime.fromtimestamp(eff_sec, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if nanos > 0:
        frac = f"{nanos:09d}".rstrip("0")
        return f"{base}.{frac}+00:00"
    return f"{base}+00:00"


def _fmt_agy_proto_iso_ts(sec: int, nanos: int = 0) -> str:
    eff_sec = sec if sec > 0 else now_ts()
    base = dt.datetime.fromtimestamp(eff_sec, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if nanos > 0:
        frac = f"{nanos:09d}".rstrip("0")
        return f"{base}.{frac}Z"
    return f"{base}Z"


def _upsert_agy_proto_pb_entry(pb_path: Path, cid: str, raw_summary_blob: bytes) -> None:
    """Atomically upsert (cid, raw_summary_blob) into agyhub_summaries_proto.pb when the file exists."""
    global _AGY_PROTO_PB_RECONCILE_CACHE
    if not cid or not raw_summary_blob or not pb_path.exists():
        return
    try:
        cur_pb = pb_path.read_bytes()
        kept: list[bytes] = []
        for fnum, wtype, fval in _pb_decode_fields(cur_pb):
            if fnum == 1 and wtype == 2 and isinstance(fval, bytes):
                ekey = ""
                for efn, efw, efv in _pb_decode_fields(fval):
                    if efn == 1 and efw == 2 and isinstance(efv, bytes):
                        ekey = efv.decode("utf-8", errors="replace")
                        break
                if ekey == cid:
                    continue
            kept.append(_pb_field(fnum, wtype, fval))
        kept.append(_pb_field(1, 2, _pb_field(1, 2, cid) + _pb_field(2, 2, raw_summary_blob)))
        tmp_pb = pb_path.parent / f".{pb_path.name}.tmp_{uuid.uuid4().hex[:8]}"
        tmp_pb.write_bytes(b"".join(kept))
        os.replace(tmp_pb, pb_path)
        _AGY_PROTO_PB_RECONCILE_CACHE = None
    except Exception:
        pass


def _delete_agy_proto_pb_entry(pb_path: Path, cid: str) -> None:
    """Atomically delete cid from agyhub_summaries_proto.pb when intentionally deleting an obsolete mirror."""
    global _AGY_PROTO_PB_RECONCILE_CACHE
    if not cid or not pb_path.exists():
        return
    try:
        cur_pb = pb_path.read_bytes()
        if cid.encode("utf-8") not in cur_pb:
            return
        kept: list[bytes] = []
        removed = False
        for fnum, wtype, fval in _pb_decode_fields(cur_pb):
            if fnum == 1 and wtype == 2 and isinstance(fval, bytes):
                ekey = ""
                for efn, efw, efv in _pb_decode_fields(fval):
                    if efn == 1 and efw == 2 and isinstance(efv, bytes):
                        ekey = efv.decode("utf-8", errors="replace")
                        break
                if ekey == cid:
                    removed = True
                    continue
            kept.append(_pb_field(fnum, wtype, fval))
        if removed:
            tmp_pb = pb_path.parent / f".{pb_path.name}.tmp_{uuid.uuid4().hex[:8]}"
            tmp_pb.write_bytes(b"".join(kept))
            os.replace(tmp_pb, pb_path)
            _AGY_PROTO_PB_RECONCILE_CACHE = None
    except Exception:
        pass


def _snapshot_agy_summary_state(
    agy_id: str,
    ls_addr: str = "",
    csrf_token: str = "",
    include_ls: bool = False,
) -> dict[str, Any]:
    """Snapshot conversation_summaries, conversations_fts, conversation_parents, and optional LS trajectorySummary."""
    sum_row: dict[str, Any] | None = None
    fts_rows: list[dict[str, Any]] = []
    parent_rows: list[tuple[str, str]] = []
    has_fts_header = False
    has_fts_body = False
    con = open_ro_sqlite(AGY_SUMMARIES_DB)
    if con is not None:
        try:
            tables = {
                str(r[0])
                for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "conversation_summaries" in tables:
                r_s = con.execute(
                    "SELECT * FROM conversation_summaries WHERE conversation_id = ?",
                    (agy_id,),
                ).fetchone()
                if r_s is not None:
                    sum_row = dict(r_s)
            if "conversations_fts" in tables:
                for r_f in con.execute(
                    "SELECT * FROM conversations_fts WHERE conversation_id = ?",
                    (agy_id,),
                ).fetchall():
                    fd = dict(r_f)
                    fts_rows.append(fd)
                    try:
                        cidx = int(fd.get("chunk_index", -99))
                        if cidx == -1:
                            has_fts_header = True
                        elif cidx >= 0:
                            has_fts_body = True
                    except Exception:
                        has_fts_body = True
            if "conversation_parents" in tables:
                for r_p in con.execute(
                    "SELECT conversation_id, parent_id FROM conversation_parents WHERE conversation_id = ?",
                    (agy_id,),
                ).fetchall():
                    if r_p[0] and r_p[1]:
                        parent_rows.append((str(r_p[0]), str(r_p[1])))
        except Exception:
            pass
        finally:
            con.close()

    has_proto_pb = True
    proto_pb_path = AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb"
    if agy_id and proto_pb_path.exists():
        try:
            cur_pb = proto_pb_path.read_bytes()
            cid_b = agy_id.encode("utf-8")
            has_proto_pb = False
            if cid_b in cur_pb:
                for fnum, wtype, fval in _pb_decode_fields(cur_pb):
                    if fnum == 1 and wtype == 2 and isinstance(fval, bytes) and cid_b in fval:
                        for efn, efw, efv in _pb_decode_fields(fval):
                            if efn == 1 and efw == 2 and efv == cid_b:
                                has_proto_pb = True
                                break
                        if has_proto_pb:
                            break
        except Exception:
            has_proto_pb = True

    ls_summary: dict[str, Any] | None = None
    if include_ls and ls_addr and csrf_token:
        try:
            all_resp = _call_agy_ls_rpc("GetAllCascadeTrajectories", {}, ls_addr, csrf_token, timeout=5)
            cand_s = (all_resp.get("trajectorySummaries") or {}).get(agy_id)
            if isinstance(cand_s, dict):
                ls_summary = cand_s
        except Exception:
            pass

    return {
        "sum_row": sum_row,
        "fts_rows": fts_rows,
        "parent_rows": parent_rows,
        "has_fts_header": has_fts_header,
        "has_fts_body": has_fts_body,
        "has_proto_pb": has_proto_pb,
        "ls_summary": ls_summary,
    }


def _resolve_agy_summary_title_and_tags(
    bridge_con: sqlite3.Connection,
    agy_id: str,
    tid: str,
    preferred_title: str = "",
    pre_sum_row: dict[str, Any] | None = None,
    pre_ls_summary: dict[str, Any] | None = None,
    fallback_first_user: str = "",
) -> tuple[str, list[str]]:
    pb_info = _read_agy_annotation_pbtxt(agy_id)
    mr_row = bridge_con.execute(
        "SELECT title FROM agy_mirrors WHERE agy_conversation_id = ? OR codex_thread_id = ? ORDER BY CASE WHEN agy_conversation_id = ? THEN 0 ELSE 1 END LIMIT 1",
        (agy_id, tid, agy_id),
    ).fetchone()
    sb_row = bridge_con.execute(
        "SELECT title FROM session_bindings WHERE agy_conversation_id = ? AND TRIM(COALESCE(title, '')) != '' LIMIT 1",
        (agy_id,),
    ).fetchone()

    ls_ann = (pre_ls_summary.get("annotations") or {}) if isinstance(pre_ls_summary, dict) else {}
    codex_title = ""
    if tid:
        try:
            _, codex_by_id, _ = _load_codex_threads_bundle()
            cr = codex_by_id.get(tid)
            if cr:
                codex_title = compact_title(cr.get("name") or cr.get("title"), "", max_len=100)
        except Exception:
            pass

    candidates = [
        preferred_title,
        pb_info.get("title"),
        mr_row["title"] if mr_row else "",
        pre_sum_row.get("title") if isinstance(pre_sum_row, dict) else "",
        ls_ann.get("title") if isinstance(ls_ann, dict) else "",
        pre_ls_summary.get("summary") if isinstance(pre_ls_summary, dict) else "",
        sb_row["title"] if sb_row else "",
        codex_title,
        compact_title(fallback_first_user, "", max_len=100) if fallback_first_user else "",
    ]
    resolved_title = ""
    for c in candidates:
        s = str(c or "").strip()
        if s and s != "(untitled)":
            resolved_title = s
            break
    if not resolved_title:
        resolved_title = "ChatGPT Sync"

    raw_tags: list[str] = []
    for t_src in (
        pb_info.get("tags") or [],
        (ls_ann.get("tags") or []) if isinstance(ls_ann, dict) else [],
    ):
        for tg in t_src:
            t_s = str(tg or "").strip()
            if t_s and not t_s.startswith("codex:"):
                raw_tags.append(t_s)
    raw_tags.append("codex-sync")
    if tid:
        raw_tags.append(f"codex:{tid}")
    resolved_tags = list(dict.fromkeys(raw_tags))
    return (resolved_title, resolved_tags)


def _extract_agy_db_fts_and_meta(db_path: Path, agy_id: str, fallback_sec: int = 0) -> dict[str, Any]:
    """Read-only extraction of trajectory metadata, step timestamps, previews, and chunked FTS5 payloads from <agy_id>.db."""
    eff_fb_sec = fallback_sec if fallback_sec > 0 else now_ts()
    traj_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_traj:{agy_id}"))
    tmeta_raw = b""
    total_steps = 0
    created_sec, created_nanos = (eff_fb_sec, 0)
    last_mod_sec, last_mod_nanos = (eff_fb_sec, 0)
    last_u_sec, last_u_nanos = (eff_fb_sec, 0)
    last_u_step_idx = -1
    first_user_text = ""
    last_user_preview = ""
    chunks_map: dict[int, dict[str, Any]] = {}

    con = open_ro_sqlite(db_path)
    if con is not None:
        try:
            tm_row = con.execute("SELECT trajectory_id FROM trajectory_meta LIMIT 1").fetchone()
            if tm_row and tm_row[0]:
                traj_id = str(tm_row[0])
            tb_row = con.execute("SELECT data FROM trajectory_metadata_blob WHERE id = 'main'").fetchone()
            if tb_row and tb_row[0]:
                tmeta_raw = _maybe_decompress_agy_blob(tb_row[0], 0)
                for fnum, wtype, fval in _pb_decode_fields(tmeta_raw):
                    if fnum == 2 and wtype == 2 and isinstance(fval, bytes):
                        t_s, t_n = (0, 0)
                        for tfn, tfw, tfv in _pb_decode_fields(fval):
                            if tfn == 1 and tfw == 0 and isinstance(tfv, int):
                                t_s = int(tfv)
                            elif tfn == 2 and tfw == 0 and isinstance(tfv, int):
                                t_n = int(tfv)
                        if t_s > 0:
                            created_sec, created_nanos = (t_s, t_n)

            step_rows = con.execute(
                "SELECT idx, step_type, step_format, metadata, step_payload FROM steps ORDER BY idx ASC"
            ).fetchall()
            total_steps = len(step_rows)
            saw_first_ts = False
            max_step_ns = 0
            max_u_ns = 0

            for idx_r, stype_r, sfmt_r, meta_b, pay_b in step_rows:
                s_idx = int(idx_r)
                stype = int(stype_r or 0)
                sfmt = int(sfmt_r or 0)
                m_raw = _maybe_decompress_agy_blob(meta_b, 0)
                p_raw = _maybe_decompress_agy_blob(pay_b, sfmt)

                step_sec, step_nanos = (0, 0)
                for fnum, wtype, fval in _pb_decode_fields(m_raw):
                    if fnum in (1, 8, 32) and wtype == 2 and isinstance(fval, bytes):
                        t_s, t_n = (0, 0)
                        for tfn, tfw, tfv in _pb_decode_fields(fval):
                            if tfn == 1 and tfw == 0 and isinstance(tfv, int):
                                t_s = int(tfv)
                            elif tfn == 2 and tfw == 0 and isinstance(tfv, int):
                                t_n = int(tfv)
                        if t_s > 0 and (t_s * 1_000_000_000 + t_n) > (step_sec * 1_000_000_000 + step_nanos):
                            step_sec, step_nanos = (t_s, t_n)

                if step_sec > 0:
                    ns_cur = step_sec * 1_000_000_000 + step_nanos
                    if not saw_first_ts:
                        saw_first_ts = True
                        if created_sec == eff_fb_sec and created_nanos == 0:
                            created_sec, created_nanos = (step_sec, step_nanos)
                    if ns_cur >= max_step_ns:
                        max_step_ns = ns_cur
                        last_mod_sec, last_mod_nanos = (step_sec, step_nanos)

                c_idx = max(0, s_idx) // 100
                ch = chunks_map.get(c_idx)
                if ch is None:
                    ch = {
                        "chunk_index": c_idx,
                        "first_step": s_idx,
                        "last_step": s_idx,
                        "u_offsets": [],
                        "u_parts": [],
                        "u_bytes_len": 0,
                        "a_offsets": [],
                        "a_parts": [],
                        "a_bytes_len": 0,
                    }
                    chunks_map[c_idx] = ch
                else:
                    if s_idx < ch["first_step"]:
                        ch["first_step"] = s_idx
                    if s_idx > ch["last_step"]:
                        ch["last_step"] = s_idx

                if stype == 14:
                    raw_u = ""
                    chunk_parts: list[str] = []
                    for pf_n, pf_w, pf_v in _pb_decode_fields(p_raw):
                        if pf_n == 19 and pf_w == 2 and isinstance(pf_v, bytes):
                            for uf_n, uf_w, uf_v in _pb_decode_fields(pf_v):
                                if uf_n == 2 and uf_w == 2 and isinstance(uf_v, bytes):
                                    raw_u = uf_v.decode("utf-8", errors="replace")
                                elif uf_n == 3 and uf_w == 2 and isinstance(uf_v, bytes):
                                    for cf_n, cf_w, cf_v in _pb_decode_fields(uf_v):
                                        if cf_n == 1 and cf_w == 2 and isinstance(cf_v, bytes):
                                            chunk_parts.append(cf_v.decode("utf-8", errors="replace"))
                    if not raw_u and chunk_parts:
                        raw_u = "".join(chunk_parts)
                    clean_u = _strip_user_request_wrappers(raw_u).strip()
                    if clean_u:
                        if not first_user_text:
                            first_user_text = clean_u
                        last_user_preview = truncate_text(" ".join(clean_u.split()), 140)
                        last_u_step_idx = s_idx
                        if step_sec > 0:
                            ns_u = step_sec * 1_000_000_000 + step_nanos
                            if ns_u >= max_u_ns:
                                max_u_ns = ns_u
                                last_u_sec, last_u_nanos = (step_sec, step_nanos)
                        piece = clean_u + "\n"
                        ch["u_offsets"].append([s_idx, ch["u_bytes_len"]])
                        ch["u_parts"].append(piece)
                        ch["u_bytes_len"] += len(piece.encode("utf-8"))
                elif stype == 15:
                    resp_1 = ""
                    resp_8 = ""
                    for pf_n, pf_w, pf_v in _pb_decode_fields(p_raw):
                        if pf_n == 20 and pf_w == 2 and isinstance(pf_v, bytes):
                            for rf_n, rf_w, rf_v in _pb_decode_fields(pf_v):
                                if rf_n == 1 and rf_w == 2 and isinstance(rf_v, bytes):
                                    resp_1 = rf_v.decode("utf-8", errors="replace")
                                elif rf_n == 8 and rf_w == 2 and isinstance(rf_v, bytes):
                                    resp_8 = rf_v.decode("utf-8", errors="replace")
                    raw_a = (resp_8 if resp_8 else resp_1).strip()
                    piece = raw_a + "\n"
                    ch["a_offsets"].append([s_idx, ch["a_bytes_len"]])
                    ch["a_parts"].append(piece)
                    ch["a_bytes_len"] += len(piece.encode("utf-8"))

            if max_u_ns == 0 and max_step_ns > 0:
                last_u_sec, last_u_nanos = (last_mod_sec, last_mod_nanos)
            if last_u_step_idx < 0 and total_steps >= 2:
                last_u_step_idx = total_steps - 2
        except Exception:
            pass
        finally:
            con.close()

    fts_chunks: list[dict[str, Any]] = []
    for c_idx in sorted(chunks_map.keys()):
        ch = chunks_map[c_idx]
        u_body = "".join(ch["u_parts"])
        a_body = "".join(ch["a_parts"])
        u_off = json.dumps(ch["u_offsets"], separators=(",", ":")).encode("utf-8") if ch["u_offsets"] else None
        a_off = json.dumps(ch["a_offsets"], separators=(",", ":")).encode("utf-8") if ch["a_offsets"] else None
        fts_chunks.append(
            {
                "chunk_index": c_idx,
                "chunk_first_step": ch["first_step"],
                "chunk_last_step": ch["last_step"],
                "user_step_byte_offsets": u_off,
                "agent_step_byte_offsets": a_off,
                "user_body": u_body,
                "agent_body": a_body,
                "cjk_tokens": _build_cjk_fts_suffix_tokens(u_body + "\n" + a_body),
            }
        )

    return {
        "traj_id": traj_id,
        "tmeta_raw": tmeta_raw,
        "total_steps": total_steps,
        "created_sec": created_sec,
        "created_nanos": created_nanos,
        "last_mod_sec": last_mod_sec,
        "last_mod_nanos": last_mod_nanos,
        "last_u_sec": last_u_sec,
        "last_u_nanos": last_u_nanos,
        "last_u_step_idx": last_u_step_idx,
        "first_user_text": first_user_text,
        "last_user_preview": last_user_preview,
        "fts_chunks": fts_chunks,
    }


def _ensure_agy_summaries_db_schema(con_sum: sqlite3.Connection) -> set[str]:
    tables = {
        str(r[0])
        for r in con_sum.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "conversation_summaries" not in tables:
        con_sum.executescript(
            """
            CREATE TABLE IF NOT EXISTS `conversation_summaries` (
                `conversation_id` text,
                `title` text NOT NULL DEFAULT "",
                `preview` text NOT NULL DEFAULT "",
                `step_count` integer NOT NULL DEFAULT 0,
                `last_modified_time` datetime NOT NULL,
                `workspace_uris` text NOT NULL,
                `status` text NOT NULL DEFAULT "",
                `source` text NOT NULL DEFAULT "",
                `project_id` text NOT NULL DEFAULT "",
                `agent_name` text NOT NULL DEFAULT "",
                `parent_conversation_id` text NOT NULL DEFAULT "",
                `nesting_depth` integer NOT NULL DEFAULT 0,
                `battle_id` text NOT NULL DEFAULT "",
                `winning_conversation_id` text NOT NULL DEFAULT "",
                `not_fully_idle` numeric NOT NULL DEFAULT false,
                `killed` numeric NOT NULL DEFAULT false,
                `last_user_input_time` datetime NOT NULL,
                `last_user_input_step_index` integer NOT NULL DEFAULT -1,
                `app_data_dir` text NOT NULL DEFAULT "",
                `raw_summary` blob,
                `group_id` text NOT NULL DEFAULT "",
                PRIMARY KEY (`conversation_id`)
            );
            CREATE INDEX IF NOT EXISTS `idx_conversation_summaries_last_modified_time` ON `conversation_summaries`(`last_modified_time`);
            CREATE INDEX IF NOT EXISTS `idx_conversation_summaries_last_user_input_time` ON `conversation_summaries`(`last_user_input_time`);
            """
        )
        tables.add("conversation_summaries")
    if "conversations_fts" not in tables:
        con_sum.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(
                conversation_id UNINDEXED,
                chunk_index UNINDEXED,
                chunk_first_step UNINDEXED,
                chunk_last_step UNINDEXED,
                last_modified_time UNINDEXED,
                step_count UNINDEXED,
                last_step_created_at UNINDEXED,
                archived UNINDEXED,
                user_step_byte_offsets UNINDEXED,
                agent_step_byte_offsets UNINDEXED,
                title,
                workspace,
                project,
                user_body,
                agent_body,
                tokenize = 'unicode61 remove_diacritics 2',
                prefix = '1 2 3'
            )
            """
        )
        tables.add("conversations_fts")
    if "conversation_parents" not in tables:
        con_sum.execute(
            "CREATE TABLE IF NOT EXISTS conversation_parents (conversation_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL) WITHOUT ROWID"
        )
        tables.add("conversation_parents")
    return tables


def _upsert_agy_summary_and_fts(
    bridge_con: sqlite3.Connection,
    agy_id: str,
    tid: str,
    cwd: str,
    project_id: str,
    total_db_steps: int,
    db_path: Path,
    pre_snap: dict[str, Any] | None = None,
    preferred_title: str = "",
    is_rollback: bool = False,
) -> tuple[bytes, dict[str, Any], str, list[str]]:
    """Schema-aware UPSERT of conversation_summaries, conversations_fts, conversation_parents, and agyhub_summaries_proto.pb."""
    snap = pre_snap or {}
    pre_sum_row: dict[str, Any] | None = snap.get("sum_row") if isinstance(snap.get("sum_row"), dict) else None
    pre_ls_summary: dict[str, Any] | None = snap.get("ls_summary") if isinstance(snap.get("ls_summary"), dict) else None
    pre_parent_rows: list[tuple[str, str]] = list(snap.get("parent_rows") or [])

    db_meta = _extract_agy_db_fts_and_meta(db_path, agy_id, fallback_sec=now_ts()) if db_path.exists() else {
        "traj_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_traj:{agy_id}")),
        "tmeta_raw": b"",
        "total_steps": total_db_steps,
        "created_sec": now_ts(),
        "created_nanos": 0,
        "last_mod_sec": now_ts(),
        "last_mod_nanos": 0,
        "last_u_sec": now_ts(),
        "last_u_nanos": 0,
        "last_u_step_idx": max(0, total_db_steps - 2) if total_db_steps >= 2 else -1,
        "first_user_text": "",
        "last_user_preview": "",
        "fts_chunks": [],
    }

    eff_steps = int(total_db_steps if total_db_steps >= 0 else int(db_meta["total_steps"]))
    if not is_rollback and pre_sum_row is not None:
        try:
            eff_steps = max(eff_steps, int(pre_sum_row.get("step_count") or 0))
        except Exception:
            pass

    title, tags = _resolve_agy_summary_title_and_tags(
        bridge_con,
        agy_id,
        tid,
        preferred_title=preferred_title,
        pre_sum_row=pre_sum_row,
        pre_ls_summary=pre_ls_summary,
        fallback_first_user=str(db_meta.get("first_user_text") or ""),
    )

    plain_uri, enc_uri, ws_basename = _cwd_to_agy_workspace_uris(cwd)
    pre_ws_uris = str(pre_sum_row.get("workspace_uris") or "").strip() if pre_sum_row else ""
    if pre_ws_uris and pre_ws_uris != "[]":
        workspace_uris_json = pre_ws_uris
        parsed_u = _parse_workspace_uris(pre_ws_uris)
        if parsed_u and not plain_uri:
            plain_uri, enc_uri, ws_basename = _cwd_to_agy_workspace_uris(normalize_path(parsed_u[0]))
        elif parsed_u and not ws_basename:
            ws_basename = Path(normalize_path(parsed_u[0])).name
    else:
        workspace_uris_json = json.dumps([enc_uri]) if enc_uri else "[]"

    eff_pid = str(
        project_id
        or (pre_sum_row.get("project_id") if pre_sum_row else "")
        or resolve_agy_project_id(cwd)
        or ""
    ).strip()
    if not eff_pid:
        mr_pid = bridge_con.execute(
            "SELECT agy_project_id FROM agy_mirrors WHERE agy_conversation_id = ? OR codex_thread_id = ? LIMIT 1",
            (agy_id, tid),
        ).fetchone()
        if mr_pid and mr_pid["agy_project_id"]:
            eff_pid = str(mr_pid["agy_project_id"]).strip()

    lmt_sec, lmt_nanos = int(db_meta["last_mod_sec"]), int(db_meta["last_mod_nanos"])
    luit_sec, luit_nanos = int(db_meta["last_u_sec"]), int(db_meta["last_u_nanos"])
    ct_sec, ct_nanos = int(db_meta["created_sec"]), int(db_meta["created_nanos"])
    if pre_sum_row and eff_steps == int(pre_sum_row.get("step_count") or -1) and not is_rollback:
        if pre_sum_row.get("last_modified_time"):
            p_s, p_n = _parse_iso_or_sqlite_ts_to_ns(str(pre_sum_row["last_modified_time"]), lmt_sec)
            if (p_s * 1_000_000_000 + p_n) > (lmt_sec * 1_000_000_000 + lmt_nanos):
                lmt_sec, lmt_nanos = (p_s, p_n)
        if pre_sum_row.get("last_user_input_time"):
            pu_s, pu_n = _parse_iso_or_sqlite_ts_to_ns(str(pre_sum_row["last_user_input_time"]), luit_sec)
            if (pu_s * 1_000_000_000 + pu_n) > (luit_sec * 1_000_000_000 + luit_nanos):
                luit_sec, luit_nanos = (pu_s, pu_n)

    last_u_idx = int(db_meta["last_u_step_idx"])
    if last_u_idx < 0 and eff_steps >= 2:
        last_u_idx = eff_steps - 2

    last_prev_db = str(db_meta.get("last_user_preview") or "").strip()
    pre_prev = str(pre_sum_row.get("preview") or "").strip() if pre_sum_row else ""
    if is_rollback:
        preview_val = last_prev_db or title
    else:
        preview_val = pre_prev if (pre_prev and pre_prev != "(untitled)") else (last_prev_db or title)

    pb_ann = _read_agy_annotation_pbtxt(agy_id)
    luvt_sec, luvt_nanos = (0, 0)
    if pre_ls_summary and isinstance(pre_ls_summary.get("annotations"), dict):
        luvt_str = str(pre_ls_summary["annotations"].get("lastUserViewTime") or "").strip()
        if luvt_str:
            luvt_sec, luvt_nanos = _parse_iso_or_sqlite_ts_to_ns(luvt_str, 0)
    if luvt_sec == 0 and pb_ann.get("last_user_view_sec"):
        luvt_sec = int(pb_ann.get("last_user_view_sec") or 0)

    traj_id = str(db_meta["traj_id"])
    tmeta_raw = bytes(db_meta["tmeta_raw"] or b"")
    ws_meta_msg = (_pb_field(1, 2, plain_uri) + _pb_field(3, 2, b"")) if plain_uri else b""
    if not tmeta_raw:
        init_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_init:{agy_id}"))
        tmeta_parts = []
        if ws_meta_msg:
            tmeta_parts.append(_pb_field(1, 2, ws_meta_msg))
        tmeta_parts.append(_pb_field(2, 2, _pb_ts(ct_sec, ct_nanos)))
        tmeta_parts.append(_pb_field(3, 2, init_id))
        tmeta_parts.append(_pb_field(6, 2, agy_id))
        if enc_uri:
            tmeta_parts.append(_pb_field(7, 2, enc_uri))
        if eff_pid:
            tmeta_parts.append(_pb_field(18, 2, eff_pid))
        tmeta_parts.append(_pb_field(25, 0, 1))
        tmeta_raw = b"".join(tmeta_parts)

    extra_top_fields: list[bytes] = []
    extra_ann_fields: list[bytes] = []
    pre_raw_b = pre_sum_row.get("raw_summary") if pre_sum_row else None
    if isinstance(pre_raw_b, (bytes, bytearray)) and len(pre_raw_b) > 0:
        replaced_top = {1, 2, 3, 4, 5, 7, 9, 10, 15, 16, 17, 22, 28}
        for fnum, wtype, fval in _pb_decode_fields(bytes(pre_raw_b)):
            if fnum == 7 and wtype == 2 and isinstance(fval, bytes):
                for tfn, tfw, tfv in _pb_decode_fields(fval):
                    if tfn == 1 and tfw == 0 and isinstance(tfv, int) and int(tfv) > 0:
                        ct_sec = int(tfv)
                    elif tfn == 2 and tfw == 0 and isinstance(tfv, int):
                        ct_nanos = int(tfv)
            elif fnum == 15 and wtype == 2 and isinstance(fval, bytes):
                for afn, afw, afv in _pb_decode_fields(fval):
                    if afn not in (1, 3):
                        if afn == 7 and luvt_sec > 0:
                            continue
                        extra_ann_fields.append(_pb_field(afn, afw, afv))
            elif fnum not in replaced_top:
                extra_top_fields.append(_pb_field(fnum, wtype, fval))

    ann_msg_parts = [_pb_field(1, 2, title)] + [_pb_field(3, 2, tg) for tg in tags]
    if luvt_sec > 0:
        ann_msg_parts.append(_pb_field(7, 2, _pb_ts(luvt_sec, luvt_nanos)))
    ann_msg_parts.extend(extra_ann_fields)
    ann_msg = b"".join(ann_msg_parts)

    raw_parts = [
        _pb_field(1, 2, title),
        _pb_field(2, 0, max(0, eff_steps)),
        _pb_field(3, 2, _pb_ts(lmt_sec, lmt_nanos)),
        _pb_field(4, 2, traj_id),
        _pb_field(5, 0, 1),
        _pb_field(7, 2, _pb_ts(ct_sec, ct_nanos)),
    ]
    if ws_meta_msg:
        raw_parts.append(_pb_field(9, 2, ws_meta_msg))
    raw_parts.append(_pb_field(10, 2, _pb_ts(luit_sec, luit_nanos)))
    raw_parts.append(_pb_field(15, 2, ann_msg))
    if last_u_idx >= 0:
        raw_parts.append(_pb_field(16, 0, last_u_idx))
    raw_parts.append(_pb_field(17, 2, tmeta_raw))
    raw_parts.extend(extra_top_fields)
    raw_parts.append(_pb_field(22, 0, 4))
    raw_parts.append(_pb_field(28, 0, 4))
    raw_summary_blob = b"".join(raw_parts)

    summary_json: dict[str, Any] = dict(pre_ls_summary) if isinstance(pre_ls_summary, dict) else {}
    summary_json.update(
        {
            "summary": title,
            "stepCount": max(0, eff_steps),
            "lastModifiedTime": _fmt_agy_proto_iso_ts(lmt_sec, lmt_nanos),
            "trajectoryId": traj_id,
            "status": "CASCADE_RUN_STATUS_IDLE",
            "createdTime": summary_json.get("createdTime") or _fmt_agy_proto_iso_ts(ct_sec, ct_nanos),
            "lastUserInputTime": _fmt_agy_proto_iso_ts(luit_sec, luit_nanos),
            "trajectoryType": summary_json.get("trajectoryType") or "CORTEX_TRAJECTORY_TYPE_CASCADE",
        }
    )
    if last_u_idx >= 0:
        summary_json["lastUserInputStepIndex"] = last_u_idx
    if plain_uri and not summary_json.get("workspaces"):
        summary_json["workspaces"] = [{"workspaceFolderAbsoluteUri": plain_uri, "repository": {}}]
    ann_json = dict(summary_json.get("annotations") or {})
    ann_json["title"] = title
    ann_json["tags"] = tags
    if luvt_sec > 0 and "lastUserViewTime" not in ann_json:
        ann_json["lastUserViewTime"] = _fmt_agy_proto_iso_ts(luvt_sec, luvt_nanos)
    summary_json["annotations"] = ann_json
    tmeta_json = dict(summary_json.get("trajectoryMetadata") or {})
    tmeta_json.setdefault("createdAt", _fmt_agy_proto_iso_ts(ct_sec, ct_nanos))
    tmeta_json.setdefault("initializationStateId", str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_init:{agy_id}")))
    tmeta_json["rootConversationId"] = agy_id
    if enc_uri:
        tmeta_json["workspaceUris"] = _parse_workspace_uris(workspace_uris_json) or [enc_uri]
    if plain_uri and not tmeta_json.get("workspaces"):
        tmeta_json["workspaces"] = [{"workspaceFolderAbsoluteUri": plain_uri, "repository": {}}]
    if eff_pid:
        tmeta_json["projectId"] = eff_pid
    tmeta_json.setdefault("interactionMode", "INTERACTION_MODE_INTERACTIVE")
    summary_json["trajectoryMetadata"] = tmeta_json

    if AGY_SUMMARIES_DB.exists():
        try:
            con_sum_w = sqlite3.connect(str(AGY_SUMMARIES_DB), timeout=5.0)
            try:
                con_sum_w.execute("PRAGMA busy_timeout=5000")
                tables = _ensure_agy_summaries_db_schema(con_sum_w)
                actual_sum_cols = [
                    str(r[1])
                    for r in con_sum_w.execute("PRAGMA table_info(conversation_summaries)").fetchall()
                ]
                lmt_sqlite = _fmt_agy_sqlite_ts(lmt_sec, lmt_nanos)
                luit_sqlite = _fmt_agy_sqlite_ts(luit_sec, luit_nanos)

                base_vals: dict[str, Any] = dict(pre_sum_row) if pre_sum_row else {}
                base_vals.update(
                    {
                        "conversation_id": agy_id,
                        "title": title,
                        "preview": preview_val,
                        "step_count": max(0, eff_steps),
                        "last_modified_time": lmt_sqlite,
                        "workspace_uris": workspace_uris_json,
                        "status": str((pre_sum_row or {}).get("status") or "CASCADE_RUN_STATUS_IDLE") or "CASCADE_RUN_STATUS_IDLE",
                        "source": str((pre_sum_row or {}).get("source") or ""),
                        "project_id": eff_pid,
                        "agent_name": str((pre_sum_row or {}).get("agent_name") or ""),
                        "parent_conversation_id": str((pre_sum_row or {}).get("parent_conversation_id") or ""),
                        "nesting_depth": int((pre_sum_row or {}).get("nesting_depth") or 0),
                        "battle_id": str((pre_sum_row or {}).get("battle_id") or ""),
                        "winning_conversation_id": str((pre_sum_row or {}).get("winning_conversation_id") or ""),
                        "not_fully_idle": int((pre_sum_row or {}).get("not_fully_idle") or 0),
                        "killed": int((pre_sum_row or {}).get("killed") or 0),
                        "last_user_input_time": luit_sqlite,
                        "last_user_input_step_index": last_u_idx,
                        "app_data_dir": str((pre_sum_row or {}).get("app_data_dir") or "antigravity") or "antigravity",
                        "raw_summary": raw_summary_blob,
                        "group_id": str((pre_sum_row or {}).get("group_id") or ""),
                    }
                )
                if base_vals["status"] == "CASCADE_RUN_STATUS_RUNNING":
                    base_vals["status"] = "CASCADE_RUN_STATUS_IDLE"

                ins_cols = [c for c in actual_sum_cols if c in base_vals]
                if "conversation_id" in ins_cols:
                    placeholders = ", ".join("?" for _ in ins_cols)
                    upd_clauses: list[str] = []
                    for col_nm in ins_cols:
                        if col_nm == "conversation_id":
                            continue
                        if col_nm == "step_count" and not is_rollback:
                            upd_clauses.append("step_count = MAX(conversation_summaries.step_count, excluded.step_count)")
                        elif col_nm in ("group_id", "parent_conversation_id", "project_id"):
                            upd_clauses.append(
                                f"{col_nm} = CASE WHEN excluded.{col_nm} != '' THEN excluded.{col_nm} ELSE conversation_summaries.{col_nm} END"
                            )
                        elif col_nm == "workspace_uris":
                            upd_clauses.append(
                                "workspace_uris = CASE WHEN excluded.workspace_uris != '' AND excluded.workspace_uris != '[]' "
                                "THEN excluded.workspace_uris ELSE conversation_summaries.workspace_uris END"
                            )
                        else:
                            upd_clauses.append(f"{col_nm} = excluded.{col_nm}")
                    sql_upsert = (
                        f"INSERT INTO conversation_summaries ({', '.join(ins_cols)}) "
                        f"VALUES ({placeholders}) "
                        f"ON CONFLICT(conversation_id) DO UPDATE SET {', '.join(upd_clauses)}"
                    )
                    con_sum_w.execute(sql_upsert, tuple(base_vals[c] for c in ins_cols))

                if "conversations_fts" in tables:
                    actual_fts_cols = [
                        str(r[1])
                        for r in con_sum_w.execute("PRAGMA table_info(conversations_fts)").fetchall()
                    ]
                    if "conversation_id" in actual_fts_cols:
                        con_sum_w.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (agy_id,))
                        lmt_ns = lmt_sec * 1_000_000_000 + lmt_nanos
                        hdr_map: dict[str, Any] = {
                            "conversation_id": agy_id,
                            "chunk_index": -1,
                            "chunk_first_step": 0,
                            "chunk_last_step": 0,
                            "last_modified_time": lmt_ns,
                            "step_count": max(0, eff_steps),
                            "last_step_created_at": lmt_ns,
                            "archived": 0,
                            "user_step_byte_offsets": "",
                            "agent_step_byte_offsets": "",
                            "title": title,
                            "workspace": ws_basename,
                            "project": ws_basename,
                            "user_body": "",
                            "agent_body": "",
                        }
                        f_cols = [c for c in actual_fts_cols if c in hdr_map]
                        f_ph = ", ".join("?" for _ in f_cols)
                        con_sum_w.execute(
                            f"INSERT INTO conversations_fts ({', '.join(f_cols)}) VALUES ({f_ph})",
                            tuple(hdr_map[c] for c in f_cols),
                        )
                        for ch in db_meta["fts_chunks"]:
                            body_map: dict[str, Any] = {
                                "conversation_id": agy_id,
                                "chunk_index": int(ch["chunk_index"]),
                                "chunk_first_step": int(ch["chunk_first_step"]),
                                "chunk_last_step": int(ch["chunk_last_step"]),
                                "last_modified_time": 0,
                                "step_count": 0,
                                "last_step_created_at": 0,
                                "archived": 0,
                                "user_step_byte_offsets": ch["user_step_byte_offsets"],
                                "agent_step_byte_offsets": ch["agent_step_byte_offsets"],
                                "title": "",
                                "workspace": "",
                                "project": str(ch.get("cjk_tokens") or ""),
                                "user_body": str(ch["user_body"]),
                                "agent_body": str(ch["agent_body"]),
                            }
                            b_cols = [c for c in actual_fts_cols if c in body_map]
                            b_ph = ", ".join("?" for _ in b_cols)
                            con_sum_w.execute(
                                f"INSERT INTO conversations_fts ({', '.join(b_cols)}) VALUES ({b_ph})",
                                tuple(body_map[c] for c in b_cols),
                            )

                if pre_parent_rows and "conversation_parents" in tables:
                    con_sum_w.executemany(
                        "INSERT OR IGNORE INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
                        pre_parent_rows,
                    )

                con_sum_w.commit()
                _upsert_agy_proto_pb_entry(
                    AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb",
                    agy_id,
                    raw_summary_blob,
                )
                _invalidate_agy_state_cache(agy_id)
            finally:
                con_sum_w.close()
        except Exception as exc:
            log_err(f"Warning: upserting conversation_summaries.db failed for {agy_id}: {exc}")

    return (raw_summary_blob, summary_json, title, tags)


def _push_agy_ls_summary_and_annotations(
    agy_id: str,
    summary_json: dict[str, Any],
    title: str,
    tags: list[str],
    ls_addr: str,
    csrf_token: str,
    is_rollback: bool = False,
) -> None:
    """Best-effort post-sync / post-heal JetboxWriteSummary + UpdateConversationAnnotations + UpdateConversation sync."""
    if not agy_id or not ls_addr or not csrf_token:
        return
    eff_summary = dict(summary_json or {})
    try:
        all_resp = _call_agy_ls_rpc("GetAllCascadeTrajectories", {}, ls_addr, csrf_token, timeout=5)
        live_s = (all_resp.get("trajectorySummaries") or {}).get(agy_id)
        if isinstance(live_s, dict) and live_s:
            merged_s = dict(live_s)
            if title:
                merged_s["summary"] = title
            if eff_summary.get("stepCount") is not None:
                if is_rollback:
                    merged_s["stepCount"] = int(eff_summary["stepCount"])
                else:
                    merged_s["stepCount"] = max(int(live_s.get("stepCount") or 0), int(eff_summary["stepCount"]))
            for ts_k in ("lastModifiedTime", "lastUserInputTime", "lastUserInputStepIndex"):
                if ts_k in eff_summary:
                    merged_s[ts_k] = eff_summary[ts_k]
            ann_m = dict(merged_s.get("annotations") or {})
            if title:
                ann_m["title"] = title
            if tags:
                ann_m["tags"] = tags
            merged_s["annotations"] = ann_m
            eff_summary = merged_s
    except Exception:
        pass

    try:
        _call_agy_ls_rpc(
            "JetboxWriteSummary",
            {"cascadeId": agy_id, "summary": eff_summary},
            ls_addr,
            csrf_token,
            timeout=5,
        )
    except Exception:
        pass

    ann_payload: dict[str, Any] = {}
    if title:
        ann_payload["title"] = title
    if tags:
        ann_payload["tags"] = tags
    if ann_payload:
        try:
            _call_agy_ls_rpc(
                "UpdateConversationAnnotations",
                {"cascadeId": agy_id, "annotations": ann_payload, "mergeAnnotations": True},
                ls_addr,
                csrf_token,
                timeout=5,
            )
        except Exception:
            pass
        try:
            call_agy_conversation_service(
                "UpdateConversation",
                {"conversationId": agy_id, "annotations": ann_payload},
                ls_addr,
                csrf_token,
            )
        except Exception:
            pass


def _maybe_self_heal_agy_summary_store(
    bridge_con: sqlite3.Connection,
    agy_id: str,
    tid: str,
    cwd: str,
    project_id: str = "",
    ls_addr: str = "",
    csrf_token: str = "",
    preferred_title: str = "",
) -> bool:
    """Self-heal missing conversation_summaries / conversations_fts / JetboxWriteSummary for an existing <agy_id>.db."""
    if not agy_id or not AGY_SUMMARIES_DB.exists():
        return False
    db_path = AGY_CONVERSATIONS_DIR / f"{agy_id}.db"
    if not db_path.exists():
        return False
    db_steps = _count_agy_conv_db_steps(agy_id)
    if db_steps <= 0:
        return False
    snap = _snapshot_agy_summary_state(agy_id, ls_addr, csrf_token, include_ls=False)
    if snap["sum_row"] is not None and snap["has_fts_header"] and snap["has_fts_body"]:
        if snap.get("has_proto_pb", True):
            return False
        raw_sum = snap["sum_row"].get("raw_summary")
        if isinstance(raw_sum, (bytes, bytearray)) and len(raw_sum) > 0:
            _upsert_agy_proto_pb_entry(AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb", agy_id, bytes(raw_sum))
            _invalidate_agy_state_cache(agy_id)
            return True
    if ls_addr and csrf_token and snap["ls_summary"] is None:
        try:
            all_resp = _call_agy_ls_rpc("GetAllCascadeTrajectories", {}, ls_addr, csrf_token, timeout=5)
            cand_s = (all_resp.get("trajectorySummaries") or {}).get(agy_id)
            if isinstance(cand_s, dict):
                snap["ls_summary"] = cand_s
        except Exception:
            pass
    _, summary_json, res_title, res_tags = _upsert_agy_summary_and_fts(
        bridge_con,
        agy_id,
        tid,
        cwd,
        project_id,
        db_steps,
        db_path,
        pre_snap=snap,
        preferred_title=preferred_title,
        is_rollback=False,
    )
    if ls_addr and csrf_token:
        _push_agy_ls_summary_and_annotations(agy_id, summary_json, res_title, res_tags, ls_addr, csrf_token)
    return True


def sync_codex_turns_to_agy_conversation(
    bridge_con: sqlite3.Connection,
    cwd: str,
    codex_thread_id: str,
    agy_conversation_id: str = "",
    ls_addr: str = "",
    csrf_token: str = "",
    project_id: str = "",
    load_if_unloaded: bool = True,
    force_unified_refresh: bool = False,
    preferred_title: str = "",
) -> dict[str, Any]:
    """Materialize unified Codex + Antigravity turns in-place into Antigravity's conversation DB & transcript (zero UUID rotation)."""
    tid = (codex_thread_id or "").strip()
    if not tid:
        return {"ok": True, "written": 0}
    agy_id = _resolve_partner_agy_id(bridge_con, cwd, tid, agy_conversation_id)
    if not agy_id:
        return {"ok": True, "written": 0}

    is_agy_busy = False
    con_busy_chk = open_ro_sqlite(AGY_SUMMARIES_DB)
    if con_busy_chk:
        try:
            tables_b = {
                str(r[0])
                for r in con_busy_chk.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "conversation_summaries" in tables_b:
                brow_chk = con_busy_chk.execute(
                    "SELECT status FROM conversation_summaries WHERE conversation_id = ?",
                    (agy_id,),
                ).fetchone()
                if brow_chk and str(brow_chk["status"] or "") == "CASCADE_RUN_STATUS_RUNNING":
                    is_agy_busy = True
        finally:
            con_busy_chk.close()
    if not is_agy_busy and ls_addr and csrf_token:
        try:
            g_busy = call_agy_conversation_service("GetConversation", {"conversationId": agy_id}, ls_addr, csrf_token, timeout=3)
            if str(((g_busy.get("state") or {}).get("runState")) or "").strip() == "RUN_STATE_RUNNING":
                is_agy_busy = True
        except Exception:
            pass
    if is_agy_busy:
        return {"ok": True, "written": 0, "agy_conversation_id": agy_id, "deferred_busy": True}

    mr_mode_row = bridge_con.execute(
        "SELECT seed_mode FROM agy_mirrors WHERE codex_thread_id = ? AND agy_conversation_id = ?",
        (tid, agy_id),
    ).fetchone()
    if mr_mode_row and str(mr_mode_row["seed_mode"] or "") == "handoff":
        healed_h = _maybe_self_heal_agy_summary_store(
            bridge_con, agy_id, tid, cwd, project_id=project_id, ls_addr=ls_addr, csrf_token=csrf_token, preferred_title=preferred_title
        )
        return {"ok": True, "written": 0, "agy_conversation_id": agy_id, "self_healed_summary": healed_h}

    ingest_codex_thread_turns(bridge_con, tid, cwd, export_transcript=False)
    rev_flag_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?",
        (tid,),
    ).fetchone()
    codex_just_reverted = bool(rev_flag_row and int(rev_flag_row["total_turns"] or 0) > 0)
    reverted_tids_set: set[str] = set()
    if rev_flag_row and rev_flag_row["source_marker"]:
        try:
            rso = json.loads(str(rev_flag_row["source_marker"] or "{}"))
            reverted_tids_set = {str(x) for x in (rso.get("reverted_turn_ids") or []) if x}
        except Exception:
            pass

    unified_turns, max_codex_idx = _collect_unified_turns_for_agy_ui(bridge_con, cwd, tid, agy_id)
    if not codex_just_reverted and not reverted_tids_set and (not unified_turns or max_codex_idx == 0):
        healed_e0 = _maybe_self_heal_agy_summary_store(
            bridge_con, agy_id, tid, cwd, project_id=project_id, ls_addr=ls_addr, csrf_token=csrf_token, preferred_title=preferred_title
        )
        return {"ok": True, "written": 0, "agy_conversation_id": agy_id, "self_healed_summary": healed_e0}

    fork_lineage_sync = _read_agy_fork_lineage(agy_id)
    fork_base_c_idx = 0
    fb_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'agy_fork_base_codex_idx' AND session_id = ?",
        (agy_id,),
    ).fetchone()
    if fb_row:
        fb_marker = str(fb_row["source_marker"] or "").strip()
        if fb_marker == tid or fb_marker.startswith(f"{tid}:"):
            fork_base_c_idx = int(fb_row["total_turns"] or 0)
    if fork_base_c_idx > 0 and (AGY_CONVERSATIONS_DIR / f"{agy_id}.db").exists():
        # v4.1.5 Bug Fix B: NEVER bypass fork_base_c_idx filtering when codex_just_reverted / reverted_tids_set / force_unified_refresh!
        unified_turns = [
            it
            for it in unified_turns
            if str(it.get("origin")) == "codex" and int(it.get("codex_turn_index") or 0) > fork_base_c_idx
        ]
        if (
            not codex_just_reverted
            and not reverted_tids_set
            and not force_unified_refresh
            and (max_codex_idx <= fork_base_c_idx or not unified_turns)
        ):
            healed_fb0 = _maybe_self_heal_agy_summary_store(
                bridge_con, agy_id, tid, cwd, project_id=project_id, ls_addr=ls_addr, csrf_token=csrf_token, preferred_title=preferred_title
            )
            return {"ok": True, "written": 0, "agy_conversation_id": agy_id, "self_healed_summary": healed_fb0}

    AGY_CONVERSATIONS_DIR.mkdir(parents=True, exist_ok=True)
    db_path = AGY_CONVERSATIONS_DIR / f"{agy_id}.db"
    is_new_db = not db_path.exists()
    first_ts = int(unified_turns[0]["created_at"] or now_ts()) if unified_turns else now_ts()
    eff_pid = project_id or resolve_agy_project_id(cwd) or ""

    ls_steps: list[Any] = []
    was_loaded_in_ls_ram = False
    if not is_new_db and ls_addr and csrf_token:
        try:
            st_resp0 = _call_agy_ls_rpc("GetCascadeTrajectorySteps", {"cascadeId": agy_id}, ls_addr, csrf_token, timeout=5)
            ls_steps = st_resp0.get("steps") or []
            was_loaded_in_ls_ram = len(ls_steps) > 0
        except Exception:
            pass

    logs_dir = AGY_BRAIN_DIR / agy_id / ".system_generated" / "logs"
    has_chunk_files = _agy_logs_has_chunk_files(logs_dir)
    compact_file_entries = _list_agy_transcript_files_with_chunks(logs_dir, prefer_full=False)
    chunk_compact_txt = "\n".join(
        fp_c.read_text(encoding="utf-8", errors="replace")
        for fp_c, is_chk_c in compact_file_entries
        if is_chk_c and fp_c.exists()
    )
    tpath_compact_chk = logs_dir / "transcript.jsonl"
    existing_tail_compact_txt = (
        tpath_compact_chk.read_text(encoding="utf-8", errors="replace") if tpath_compact_chk.exists() else ""
    )
    existing_compact_txt = (
        f"{chunk_compact_txt}\n{existing_tail_compact_txt}"
        if (chunk_compact_txt and existing_tail_compact_txt)
        else (chunk_compact_txt or existing_tail_compact_txt)
    )
    if is_new_db and not unified_turns and not existing_compact_txt and not has_chunk_files:
        if codex_just_reverted:
            bridge_con.execute(
                "UPDATE source_versions SET total_turns = 0, updated_at = ? WHERE source_client = 'codex_revert_state' AND session_id = ?",
                (now_ts(), tid),
            )
            bridge_con.commit()
        return {"ok": True, "written": 0, "agy_conversation_id": agy_id}

    is_fork_pre = bool(fork_base_c_idx > 0 or fork_lineage_sync is not None)
    expected_exec_ids = {str(it["exec_id"]) for it in unified_turns}
    expected_exec_tags = {eid.encode("utf-8") for eid in expected_exec_ids}
    expected_mirror_pairs: dict[str, tuple[str, str]] = {
        str(it["exec_id"]): (str(it["user_text"] or "").strip(), str(it["assistant_text"] or "").strip())
        for it in unified_turns
    }
    cur_mirror_hashes: dict[str, str] = {
        eid: _turn_content_hash(pair[0], pair[1]) for eid, pair in expected_mirror_pairs.items()
    }

    needs_inplace_rebuild = bool((not is_new_db or existing_compact_txt) and (codex_just_reverted or force_unified_refresh))
    if not is_new_db and not needs_inplace_rebuild:
        for rtid in reverted_tids_set:
            if rtid in existing_compact_txt:
                needs_inplace_rebuild = True
                break
        if not needs_inplace_rebuild:
            prev_mh_row = bridge_con.execute(
                "SELECT source_marker FROM source_versions WHERE source_client = 'agy_codex_mirror_hashes' AND session_id = ?",
                (agy_id,),
            ).fetchone()
            if prev_mh_row and prev_mh_row["source_marker"]:
                try:
                    prev_mh = json.loads(str(prev_mh_row["source_marker"]))
                    if isinstance(prev_mh, dict) and any(
                        cur_mirror_hashes.get(k) != v
                        for k, v in prev_mh.items()
                        if _is_own_codex_mirror_exec_id(str(k), tid, agy_id, is_fork_pre, fork_base_c_idx)
                    ):
                        needs_inplace_rebuild = True
                except Exception:
                    pass
        if not needs_inplace_rebuild and existing_compact_txt:
            for ln_m in existing_compact_txt.splitlines():
                if "codex_mirror_" not in ln_m:
                    continue
                try:
                    obj_m = json.loads(ln_m)
                except Exception:
                    continue
                if not isinstance(obj_m, dict):
                    continue
                m_eid = str(obj_m.get("execution_id") or "")
                if not _is_own_codex_mirror_exec_id(m_eid, tid, agy_id, is_fork_pre, fork_base_c_idx):
                    continue
                if m_eid not in expected_mirror_pairs:
                    needs_inplace_rebuild = True
                    break
                exp_u, exp_a = expected_mirror_pairs[m_eid]
                m_type = str(obj_m.get("type") or "")
                m_cont = str(obj_m.get("content") or "")
                if m_type == "USER_INPUT" and m_cont != f"<USER_REQUEST>\n{exp_u}\n</USER_REQUEST>":
                    needs_inplace_rebuild = True
                    break
                if m_type == "PLANNER_RESPONSE" and m_cont.strip() != exp_a:
                    needs_inplace_rebuild = True
                    break

    # v4.1.6 Zero-Tombstone Law: NEVER unload same-UUID trajectories via LS delete-trajectory RPC!
    # In language_server.exe v2.38.0, deleting a trajectory summary permanently inserts s.deletedIDs[agy_id] = true in memory,
    # pushing a live sidebar deletion and causing all subsequent JetboxWriteSummary calls on that UUID to silently no-op.
    con_a = sqlite3.connect(str(db_path), timeout=5.0)
    written_turns = 0
    to_insert_transcript: list[dict[str, Any]] = []
    preserved_prefix_mirror_u_idx: dict[str, int] = {}
    try:
        _ensure_agy_conv_db_schema(con_a)
        meta_row = con_a.execute("SELECT trajectory_id FROM trajectory_meta LIMIT 1").fetchone()
        if meta_row and meta_row[0]:
            traj_id = str(meta_row[0])
        else:
            traj_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_traj:{agy_id}"))
            con_a.execute(
                "INSERT OR IGNORE INTO trajectory_meta (trajectory_id, cascade_id, trajectory_type, source) VALUES (?, ?, 4, 19)",
                (traj_id, agy_id),
            )
        tblob_row = con_a.execute("SELECT 1 FROM trajectory_metadata_blob WHERE id = 'main'").fetchone()
        if not tblob_row:
            init_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agy_init:{agy_id}"))
            tmeta_blob = _build_agy_tmeta_blob(cwd, first_ts, init_id, agy_id, eff_pid)
            con_a.execute("INSERT OR IGNORE INTO trajectory_metadata_blob (id, data) VALUES ('main', ?)", (tmeta_blob,))

        db_has_parent_refs = con_a.execute("SELECT 1 FROM parent_references LIMIT 1").fetchone() is not None
        existing_rows = con_a.execute("SELECT idx, metadata, step_type FROM steps ORDER BY idx ASC").fetchall()
        existing_exec_tags: set[bytes] = set()
        has_native_agy_steps = False
        max_idx = -1
        is_fork_protected = bool(fork_base_c_idx > 0 or db_has_parent_refs or fork_lineage_sync is not None)
        for er in existing_rows:
            idx_val = int(er[0])
            if idx_val > max_idx:
                max_idx = idx_val
            m_bytes = er[1] or b""
            if b"codex_mirror_" in m_bytes:
                existing_exec_tags.add(m_bytes)
                if (
                    not needs_inplace_rebuild
                    and _is_own_codex_mirror_exec_id(_extract_step_meta_exec_id(m_bytes), tid, agy_id, is_fork_protected, fork_base_c_idx)
                    and not any(et in m_bytes for et in expected_exec_tags)
                ):
                    needs_inplace_rebuild = True
            else:
                has_native_agy_steps = True

        # v3.9.6: also treat native Antigravity turns visible in transcript.jsonl / chunks / turn ledger as "native present",
        # so post-rebuild Agy turns (whose LS steps may not be in `.db` yet) are never re-mirrored into transcript.jsonl.
        has_native_agy_turns_any = has_native_agy_steps or has_chunk_files
        if not has_native_agy_turns_any and not is_new_db:
            for ln_chk in existing_compact_txt.splitlines():
                if '"USER_INPUT"' in ln_chk and '"mirror_source"' not in ln_chk and "codex_mirror_" not in ln_chk:
                    has_native_agy_turns_any = True
                    break
            if not has_native_agy_turns_any and existing_compact_txt.strip():
                try:
                    has_native_agy_turns_any = bridge_con.execute(
                        "SELECT 1 FROM conversation_turn_ledger WHERE source_client = 'antigravity' "
                        "AND session_id = ? AND is_handoff_seed = 0 LIMIT 1",
                        (agy_id,),
                    ).fetchone() is not None
                except Exception:
                    pass

        # v4.1.5 Bug Fix C: Ironclad non-destructive protection for forked, chunked, and tool-rich native Antigravity sessions
        # while allowing genuine ChatGPT `agy_mirror_*` / 1->0 rollbacks on plain non-fork bilateral sessions (`v3.9.9` pure Undo).
        has_rich_native_tool_steps = any(int(er[2] or 0) not in (14, 15) for er in existing_rows)
        reverted_any_agy_mirror = any("agy_mirror_" in str(rt) for rt in reverted_tids_set)
        is_protected_fork_or_native = bool(
            fork_base_c_idx > 0
            or db_has_parent_refs
            or fork_lineage_sync is not None
            or has_chunk_files
            or (
                has_native_agy_steps
                and has_rich_native_tool_steps
                and not reverted_any_agy_mirror
                and bool(unified_turns)
            )
        )

        # Check if LS RAM overwrote an earlier own `codex_mirror_*` step in `.db` while loaded (requiring `.db`-only order repair)
        needs_db_steps_reorder = False
        if not is_new_db and not needs_inplace_rebuild and has_native_agy_steps and unified_turns:
            seen_later_present = False
            for item_rev in reversed(unified_turns):
                rev_eid = str(item_rev["exec_id"])
                etag = rev_eid.encode("utf-8")
                rev_origin = str(item_rev["origin"])
                is_present = any(etag in m for m in existing_exec_tags) or rev_origin == "antigravity"
                if is_present and rev_origin == "antigravity":
                    seen_later_present = True
                elif (
                    rev_origin == "codex"
                    and _is_own_codex_mirror_exec_id(rev_eid, tid, agy_id, is_fork_protected, fork_base_c_idx)
                    and not any(etag in m for m in existing_exec_tags)
                    and seen_later_present
                ):
                    needs_db_steps_reorder = True
                    break

        if needs_inplace_rebuild or needs_db_steps_reorder:
            if is_protected_fork_or_native:
                # NEVER execute global DELETE FROM steps / gen_metadata / executor_metadata / parent_references!
                max_non_mirror_idx = -1
                for er in existing_rows:
                    er_idx = int(er[0])
                    er_eid = _extract_step_meta_exec_id(er[1])
                    if not _is_own_codex_mirror_exec_id(er_eid, tid, agy_id, is_fork_protected, fork_base_c_idx):
                        if er_idx > max_non_mirror_idx:
                            max_non_mirror_idx = er_idx
                own_mirror_indices: set[int] = set()
                max_preserved_idx = max_non_mirror_idx
                for er in existing_rows:
                    er_idx = int(er[0])
                    er_eid = _extract_step_meta_exec_id(er[1])
                    er_stype = int(er[2] or 0)
                    if _is_own_codex_mirror_exec_id(er_eid, tid, agy_id, is_fork_protected, fork_base_c_idx):
                        if er_idx < max_non_mirror_idx and er_eid in expected_exec_ids:
                            if er_stype == 14 and er_eid not in preserved_prefix_mirror_u_idx:
                                preserved_prefix_mirror_u_idx[er_eid] = er_idx
                            if er_idx > max_preserved_idx:
                                max_preserved_idx = er_idx
                        else:
                            own_mirror_indices.add(er_idx)
                    elif er_idx > max_preserved_idx:
                        max_preserved_idx = er_idx
                if own_mirror_indices:
                    con_a.executemany("DELETE FROM steps WHERE idx = ?", [(di,) for di in sorted(own_mirror_indices)])
                rebuilt_steps = []
                in_place_prefix_updates = 0
                next_p_idx = max_preserved_idx + 1
                for item in unified_turns:
                    exec_id = str(item["exec_id"])
                    origin = str(item["origin"])
                    if exec_id in preserved_prefix_mirror_u_idx:
                        if needs_inplace_rebuild:
                            u_txt = str(item["user_text"] or "").strip()
                            a_txt = str(item["assistant_text"] or "").strip()
                            sec = int(item["created_at"] or 0) or now_ts()
                            client_msg_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{exec_id}:client"))
                            u_sidx_p = preserved_prefix_mirror_u_idx[exec_id]
                            m_u, p_u = _build_agy_user_input_step(sec, exec_id, traj_id, u_sidx_p, agy_id, u_txt, client_msg_id)
                            m_a, p_a = _build_agy_planner_response_step(sec + 1, exec_id, traj_id, u_sidx_p + 1, agy_id, a_txt)
                            rebuilt_steps.append((u_sidx_p, 14, 3, 0, m_u, p_u, 0))
                            rebuilt_steps.append((u_sidx_p + 1, 15, 3, 0, m_a, p_a, 0))
                            in_place_prefix_updates += 1
                        continue
                    if origin == "antigravity" and (has_native_agy_steps or has_native_agy_turns_any or is_fork_protected):
                        continue
                    u_txt = str(item["user_text"] or "").strip()
                    a_txt = str(item["assistant_text"] or "").strip()
                    sec = int(item["created_at"] or 0) or now_ts()
                    client_msg_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{exec_id}:client"))
                    u_sidx = next_p_idx
                    next_p_idx += 2
                    m_u, p_u = _build_agy_user_input_step(sec, exec_id, traj_id, u_sidx, agy_id, u_txt, client_msg_id)
                    m_a, p_a = _build_agy_planner_response_step(sec + 1, exec_id, traj_id, u_sidx + 1, agy_id, a_txt)
                    rebuilt_steps.append((u_sidx, 14, 3, 0, m_u, p_u, 0))
                    rebuilt_steps.append((u_sidx + 1, 15, 3, 0, m_a, p_a, 0))
                    if f'"execution_id":"{exec_id}"' not in chunk_compact_txt:
                        ts_u_iso = dt.datetime.fromtimestamp(sec, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        ts_a_iso = dt.datetime.fromtimestamp(sec + 1, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        item_ram_loaded = (not was_loaded_in_ls_ram) or (u_sidx < len(ls_steps))
                        to_insert_transcript.append({
                            "step_index": u_sidx,
                            "source": "USER_EXPLICIT",
                            "type": "USER_INPUT",
                            "status": "DONE",
                            "created_at": ts_u_iso,
                            "mirror_source": "codex",
                            "ram_loaded": item_ram_loaded,
                            "execution_id": exec_id,
                            "content": f"<USER_REQUEST>\n{u_txt}\n</USER_REQUEST>",
                        })
                        to_insert_transcript.append({
                            "step_index": u_sidx + 1,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "created_at": ts_a_iso,
                            "mirror_source": "codex",
                            "ram_loaded": item_ram_loaded,
                            "execution_id": exec_id,
                            "model": "codex-chatgpt-sync" if origin == "codex" else "gemini-unified-sync",
                            "content": a_txt,
                        })
                if rebuilt_steps:
                    con_a.executemany(
                        "INSERT OR REPLACE INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        rebuilt_steps,
                    )
                written_turns = (len(rebuilt_steps) // 2) - in_place_prefix_updates + (in_place_prefix_updates if needs_inplace_rebuild else 0)
            else:
                for tbl_clr in ("steps", "gen_metadata", "executor_metadata", "battle_mode_infos"):
                    con_a.execute(f"DELETE FROM {tbl_clr}")
                rebuilt_steps = []
                for s_pos, item in enumerate(unified_turns):
                    exec_id = str(item["exec_id"])
                    origin = str(item["origin"])
                    u_txt = str(item["user_text"] or "").strip()
                    a_txt = str(item["assistant_text"] or "").strip()
                    sec = int(item["created_at"] or 0) or now_ts()
                    client_msg_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{exec_id}:client"))
                    u_sidx = s_pos * 2
                    m_u, p_u = _build_agy_user_input_step(sec, exec_id, traj_id, u_sidx, agy_id, u_txt, client_msg_id)
                    m_a, p_a = _build_agy_planner_response_step(sec + 1, exec_id, traj_id, u_sidx + 1, agy_id, a_txt)
                    rebuilt_steps.append((u_sidx, 14, 3, 0, m_u, p_u, 0))
                    rebuilt_steps.append((u_sidx + 1, 15, 3, 0, m_a, p_a, 0))
                    if needs_inplace_rebuild:
                        ts_u_iso = dt.datetime.fromtimestamp(sec, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        ts_a_iso = dt.datetime.fromtimestamp(sec + 1, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        item_ram_loaded = (not was_loaded_in_ls_ram) or (u_sidx < len(ls_steps))
                        to_insert_transcript.append({
                            "step_index": u_sidx,
                            "source": "USER_EXPLICIT",
                            "type": "USER_INPUT",
                            "status": "DONE",
                            "created_at": ts_u_iso,
                            "mirror_source": "codex",
                            "ram_loaded": item_ram_loaded,
                            "execution_id": exec_id,
                            "content": f"<USER_REQUEST>\n{u_txt}\n</USER_REQUEST>",
                        })
                        to_insert_transcript.append({
                            "step_index": u_sidx + 1,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "created_at": ts_a_iso,
                            "mirror_source": "codex",
                            "ram_loaded": item_ram_loaded,
                            "execution_id": exec_id,
                            "model": "codex-chatgpt-sync" if origin == "codex" else "gemini-unified-sync",
                            "content": a_txt,
                        })
                    elif origin == "codex" and f'"execution_id":"{exec_id}"' not in existing_compact_txt:
                        ts_u_iso = dt.datetime.fromtimestamp(sec, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        ts_a_iso = dt.datetime.fromtimestamp(sec + 1, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        to_insert_transcript.append({
                            "step_index": u_sidx,
                            "source": "USER_EXPLICIT",
                            "type": "USER_INPUT",
                            "status": "DONE",
                            "created_at": ts_u_iso,
                            "mirror_source": "codex",
                            "ram_loaded": not was_loaded_in_ls_ram,
                            "execution_id": exec_id,
                            "content": f"<USER_REQUEST>\n{u_txt}\n</USER_REQUEST>",
                        })
                        to_insert_transcript.append({
                            "step_index": u_sidx + 1,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "status": "DONE",
                            "created_at": ts_a_iso,
                            "mirror_source": "codex",
                            "ram_loaded": not was_loaded_in_ls_ram,
                            "execution_id": exec_id,
                            "model": "codex-chatgpt-sync",
                            "content": a_txt,
                        })
                if rebuilt_steps:
                    con_a.executemany(
                        "INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        rebuilt_steps,
                    )
                written_turns = len(unified_turns)
        else:
            next_idx = max_idx + 1
            to_insert_steps: list[tuple[Any, ...]] = []
            for item in unified_turns:
                exec_id = str(item["exec_id"])
                origin = str(item["origin"])
                if not is_new_db and has_native_agy_steps and origin == "antigravity":
                    continue
                # v3.9.6: native Agy lines already live in transcript.jsonl (or the ledger) -> never append duplicate mirror lines
                skip_transcript_dup = bool(not is_new_db and origin == "antigravity" and has_native_agy_turns_any)
                exec_tag = exec_id.encode("utf-8")
                if any(exec_tag in m for m in existing_exec_tags):
                    continue
                u_txt = str(item["user_text"] or "").strip()
                a_txt = str(item["assistant_text"] or "").strip()
                sec = int(item["created_at"] or 0) or now_ts()
                client_msg_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{exec_id}:client"))

                m_u, p_u = _build_agy_user_input_step(sec, exec_id, traj_id, next_idx, agy_id, u_txt, client_msg_id)
                m_a, p_a = _build_agy_planner_response_step(sec + 1, exec_id, traj_id, next_idx + 1, agy_id, a_txt)
                to_insert_steps.append((next_idx, 14, 3, 0, m_u, p_u, 0))
                to_insert_steps.append((next_idx + 1, 15, 3, 0, m_a, p_a, 0))

                ts_u_iso = dt.datetime.fromtimestamp(sec, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                ts_a_iso = dt.datetime.fromtimestamp(sec + 1, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                item_ram_loaded = True if is_new_db else (not was_loaded_in_ls_ram)
                if not skip_transcript_dup:
                    to_insert_transcript.append({
                        "step_index": next_idx,
                        "source": "USER_EXPLICIT",
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": ts_u_iso,
                        "mirror_source": "codex",
                        "ram_loaded": item_ram_loaded,
                        "execution_id": exec_id,
                        "content": f"<USER_REQUEST>\n{u_txt}\n</USER_REQUEST>",
                    })
                    to_insert_transcript.append({
                        "step_index": next_idx + 1,
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": ts_a_iso,
                        "mirror_source": "codex",
                        "ram_loaded": item_ram_loaded,
                        "execution_id": exec_id,
                        "model": "codex-chatgpt-sync" if origin == "codex" else "gemini-unified-sync",
                        "content": a_txt,
                    })
                next_idx += 2
                written_turns += 1

            if to_insert_steps:
                con_a.executemany(
                    "INSERT OR IGNORE INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    to_insert_steps,
                )
        con_a.commit()
        total_db_steps = int(con_a.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
    finally:
        con_a.close()

    # Sync transcript.jsonl & transcript_full.jsonl (non-destructive mirror-only prune on protected sessions)
    if needs_inplace_rebuild:
        if is_protected_fork_or_native:
            for tfname in ("transcript.jsonl", "transcript_full.jsonl"):
                tpath_rb = logs_dir / tfname
                if tfname == "transcript_full.jsonl" and not tpath_rb.exists():
                    continue
                if not tpath_rb.exists() and not to_insert_transcript:
                    continue
                logs_dir.mkdir(parents=True, exist_ok=True)
                ex_lines_rb = tpath_rb.read_text(encoding="utf-8", errors="replace").splitlines() if tpath_rb.exists() else []
                kept_lines_rb: list[str] = []
                for ln_rb in ex_lines_rb:
                    drop_ln = False
                    if "codex_mirror_" in ln_rb:
                        try:
                            obj_rb = json.loads(ln_rb)
                            if isinstance(obj_rb, dict):
                                rb_eid = str(obj_rb.get("execution_id") or "")
                                if (
                                    rb_eid not in preserved_prefix_mirror_u_idx
                                    and _is_own_codex_mirror_exec_id(rb_eid, tid, agy_id, is_fork_protected, fork_base_c_idx)
                                ):
                                    drop_ln = True
                        except Exception:
                            pass
                    if not drop_ln:
                        kept_lines_rb.append(ln_rb)
                kept_joined = "\n".join(kept_lines_rb)
                new_lines_rb = [
                    json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                    for item in to_insert_transcript
                    if f'"execution_id":"{item["execution_id"]}"' not in chunk_compact_txt
                    and f'"execution_id":"{item["execution_id"]}"' not in kept_joined
                ]
                merged_lines_rb = kept_lines_rb + new_lines_rb
                if merged_lines_rb != ex_lines_rb or (not tpath_rb.exists() and merged_lines_rb):
                    tpath_rb.write_text(
                        ("\n".join(merged_lines_rb) + "\n") if merged_lines_rb else "",
                        encoding="utf-8",
                    )
        else:
            logs_dir.mkdir(parents=True, exist_ok=True)
            rebuilt_body = (
                "\n".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in to_insert_transcript) + "\n"
                if to_insert_transcript
                else ""
            )
            (logs_dir / "transcript.jsonl").write_text(rebuilt_body, encoding="utf-8")
            tpath_full_rb = logs_dir / "transcript_full.jsonl"
            if tpath_full_rb.exists():
                tpath_full_rb.write_text(rebuilt_body, encoding="utf-8")
    elif to_insert_transcript:
        logs_dir.mkdir(parents=True, exist_ok=True)
        for tfname in ("transcript.jsonl", "transcript_full.jsonl"):
            tpath = logs_dir / tfname
            if tfname == "transcript_full.jsonl" and not tpath.exists():
                continue
            existing_txt = tpath.read_text(encoding="utf-8", errors="replace") if tpath.exists() else ""
            add_lines = [
                json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                for item in to_insert_transcript
                if f'"execution_id":"{item["execution_id"]}"' not in existing_txt
                and f'"execution_id":"{item["execution_id"]}"' not in chunk_compact_txt
            ]
            if add_lines:
                needs_nl = bool(existing_txt and not existing_txt.endswith("\n"))
                with tpath.open("a", encoding="utf-8") as af:
                    if needs_nl:
                        af.write("\n")
                    af.write("\n".join(add_lines) + "\n")

    # v4.1.4/v4.1.6: Complete schema-aware SummaryStore + FTS5 + proto.pb UPSERT & automatic self-heal (zero tombstone RPCs!)
    cur_summary_snap = _snapshot_agy_summary_state(agy_id, ls_addr, csrf_token, include_ls=False) if AGY_SUMMARIES_DB.exists() else None
    needs_summary_self_heal = bool(
        total_db_steps > 0
        and AGY_SUMMARIES_DB.exists()
        and cur_summary_snap is not None
        and (
            cur_summary_snap.get("sum_row") is None
            or not cur_summary_snap.get("has_fts_header")
            or not cur_summary_snap.get("has_fts_body")
            or not cur_summary_snap.get("has_proto_pb", True)
        )
    )
    did_summary_mutation = bool(
        written_turns > 0 or is_new_db or needs_inplace_rebuild or needs_db_steps_reorder or needs_summary_self_heal
    )
    upserted_summary_json: dict[str, Any] = {}
    resolved_sum_title = ""
    resolved_sum_tags: list[str] = []
    if did_summary_mutation:
        if cur_summary_snap is not None and cur_summary_snap.get("ls_summary") is None and ls_addr and csrf_token:
            try:
                all_sh = _call_agy_ls_rpc("GetAllCascadeTrajectories", {}, ls_addr, csrf_token, timeout=5)
                cand_sh = (all_sh.get("trajectorySummaries") or {}).get(agy_id)
                if isinstance(cand_sh, dict):
                    cur_summary_snap["ls_summary"] = cand_sh
            except Exception:
                pass
        _, upserted_summary_json, resolved_sum_title, resolved_sum_tags = _upsert_agy_summary_and_fts(
            bridge_con,
            agy_id,
            tid,
            cwd,
            eff_pid,
            total_db_steps,
            db_path,
            pre_snap=cur_summary_snap,
            preferred_title=preferred_title,
            is_rollback=needs_inplace_rebuild,
        )

    if needs_inplace_rebuild:
        ts_rb = now_ts()
        bridge_con.execute(
            "DELETE FROM source_versions WHERE source_client = 'agy_step_cap' AND session_id = ?",
            (agy_id,),
        )
        ingest_agy_transcript_turns(bridge_con, agy_id, cwd, force=True)
        if is_protected_fork_or_native:
            # Preserve existing Codex<-Agy watermark clamped to current Antigravity ledger count (never zero out a fork/chunked session!)
            prev_ca_turn, prev_ca_mem, _ = _get_watermark(bridge_con, "codex", tid, "antigravity", agy_id)
            agy_top_rb = bridge_con.execute(
                "SELECT turn_index FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? ORDER BY turn_index DESC LIMIT 1",
                (agy_id,),
            ).fetchone()
            cur_agy_max_rb = int(agy_top_rb["turn_index"]) if agy_top_rb else 0
            clamped_ca_idx = min(prev_ca_turn, cur_agy_max_rb)
            ca_hash_rb = ""
            if clamped_ca_idx > 0:
                ca_h_row = bridge_con.execute(
                    "SELECT content_hash FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? AND turn_index = ?",
                    (agy_id, clamped_ca_idx),
                ).fetchone()
                if ca_h_row:
                    ca_hash_rb = str(ca_h_row["content_hash"] or "")
            _set_watermark(bridge_con, "codex", tid, "antigravity", agy_id, clamped_ca_idx, prev_ca_mem, ca_hash_rb, allow_decrease=True)
        else:
            # All surviving turns in rebuilt transcript.jsonl are tagged mirror_source='codex', so native ledger count is 0:
            # reset Codex<-Agy watermark to 0 so the very next Antigravity turn (turn_index=1) syncs immediately!
            _set_watermark(bridge_con, "codex", tid, "antigravity", agy_id, 0, 0, "", allow_decrease=True)
        # Reconcile Agy<-Codex watermark on the same permanent agy_id
        prev_ac_turn, prev_ac_mem, _ = _get_watermark(bridge_con, "antigravity", agy_id, "codex", tid)
        codex_total_row = bridge_con.execute(
            "SELECT turn_index, content_hash FROM conversation_turn_ledger "
            "WHERE source_client = 'codex' AND session_id = ? ORDER BY turn_index DESC LIMIT 1",
            (tid,),
        ).fetchone()
        cur_codex_max = int(codex_total_row["turn_index"]) if codex_total_row else 0
        if was_loaded_in_ls_ram and unified_turns and str(unified_turns[-1]["origin"]) == "codex" and cur_codex_max > 0:
            # Leave edited/replacement Codex tip unconsumed so PreInvocation injects it into the already-open Agy pane!
            prior_c_row = bridge_con.execute(
                "SELECT turn_index, content_hash FROM conversation_turn_ledger "
                "WHERE source_client = 'codex' AND session_id = ? AND turn_index < ? ORDER BY turn_index DESC LIMIT 1",
                (tid, cur_codex_max),
            ).fetchone()
            base_c_idx = int(prior_c_row["turn_index"]) if prior_c_row else 0
            base_c_hash = str(prior_c_row["content_hash"] or "") if prior_c_row else ""
            _set_watermark(
                bridge_con, "antigravity", agy_id, "codex", tid, base_c_idx, prev_ac_mem, base_c_hash, allow_decrease=True
            )
            bridge_con.execute(
                "DELETE FROM source_versions WHERE source_client = 'agy_ui_materialized_ram' AND session_id = ?",
                (agy_id,),
            )
        else:
            clamped_c_idx = min(prev_ac_turn, cur_codex_max) if was_loaded_in_ls_ram else cur_codex_max
            c_hash_row = bridge_con.execute(
                "SELECT content_hash FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ? AND turn_index = ?",
                (tid, clamped_c_idx),
            ).fetchone() if clamped_c_idx > 0 else None
            _set_watermark(
                bridge_con,
                "antigravity",
                agy_id,
                "codex",
                tid,
                clamped_c_idx,
                prev_ac_mem,
                str(c_hash_row["content_hash"] or "") if c_hash_row else "",
                allow_decrease=True,
            )
        bridge_con.execute(
            "UPDATE source_versions SET total_turns = 0, updated_at = ? WHERE source_client = 'codex_revert_state' AND session_id = ?",
            (ts_rb, tid),
        )
        bridge_con.commit()

    # Persist per-exec_id content hashes of mirrored Codex turns for defense-in-depth edit/revert detection
    codex_only_hashes = {
        str(it["exec_id"]): cur_mirror_hashes[str(it["exec_id"])]
        for it in unified_turns
        if str(it["exec_id"]).startswith("codex_mirror_")
    }
    if written_turns > 0 or is_new_db or needs_inplace_rebuild:
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('agy_codex_mirror_hashes', ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = excluded.total_turns,
                updated_at = excluded.updated_at
            """,
            (
                agy_id,
                json.dumps(codex_only_hashes, ensure_ascii=False, separators=(",", ":")),
                len(codex_only_hashes),
                now_ts(),
            ),
        )
        bridge_con.commit()

    # Load into LS RAM only when trajectory is currently unloaded (NEVER rotate/archive UUID!)
    ram_verified = False
    expected_unified_steps = total_db_steps if is_protected_fork_or_native else (len(unified_turns) * 2)
    unified_sig = hashlib.sha1(
        "|".join(
            f"{it['exec_id']}:{_turn_content_hash(str(it['user_text']), str(it['assistant_text']))}"
            for it in unified_turns
        ).encode("utf-8", errors="replace")
    ).hexdigest()[:16]
    target_sig_marker = f"{tid}:{unified_sig}"

    ram_mat_row = bridge_con.execute(
        "SELECT source_marker, total_turns FROM source_versions WHERE source_client = 'agy_ui_materialized_ram' AND session_id = ?",
        (agy_id,),
    ).fetchone()
    if not is_new_db and written_turns > 0 and ram_mat_row is None and was_loaded_in_ls_ram:
        bridge_con.execute(
            "INSERT OR IGNORE INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
            "VALUES ('agy_ui_materialized_ram', ?, ?, 0, ?)",
            (agy_id, tid, now_ts()),
        )
        bridge_con.commit()
        ram_mat_row = {"source_marker": tid, "total_turns": 0}

    ls_summary_pushed = False
    if load_if_unloaded and ls_addr and csrf_token:
        try:
            if total_db_steps > 0 and not was_loaded_in_ls_ram:
                try:
                    _call_agy_ls_rpc("LoadTrajectory", {"cascadeId": agy_id}, ls_addr, csrf_token, timeout=5)
                except Exception:
                    pass
                st_resp2 = _call_agy_ls_rpc("GetCascadeTrajectorySteps", {"cascadeId": agy_id}, ls_addr, csrf_token, timeout=5)
                ls_steps = st_resp2.get("steps") or []

            if did_summary_mutation:
                _push_agy_ls_summary_and_annotations(
                    agy_id,
                    upserted_summary_json,
                    resolved_sum_title,
                    resolved_sum_tags,
                    ls_addr,
                    csrf_token,
                    is_rollback=needs_inplace_rebuild,
                )
                ls_summary_pushed = True

            if len(ls_steps) > 0:
                bridge_con.execute(
                    """
                    INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                    VALUES ('agy_ls_step_hwm', ?, '', ?, ?)
                    ON CONFLICT(source_client, session_id) DO UPDATE SET
                        total_turns = excluded.total_turns,
                        updated_at = excluded.updated_at
                    """,
                    (agy_id, len(ls_steps), now_ts()),
                )
                bridge_con.commit()

            if (
                not (needs_inplace_rebuild and was_loaded_in_ls_ram)
                and len(ls_steps) >= total_db_steps
                and (
                    is_new_db
                    or not was_loaded_in_ls_ram
                    or len(ls_steps) >= expected_unified_steps
                    or (written_turns == 0 and ram_mat_row is None and not force_unified_refresh)
                )
            ):
                ram_verified = True
        except Exception as exc:
            log_err(f"Warning: LS step verification for {agy_id} failed: {exc}")

    if not ls_summary_pushed and did_summary_mutation and ls_addr and csrf_token:
        _push_agy_ls_summary_and_annotations(
            agy_id,
            upserted_summary_json,
            resolved_sum_title,
            resolved_sum_tags,
            ls_addr,
            csrf_token,
            is_rollback=needs_inplace_rebuild,
        )

    if ram_verified and max_codex_idx > 0:
        ts_ram = now_ts()
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('agy_ui_materialized_ram', ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = excluded.total_turns,
                updated_at = excluded.updated_at
            """,
            (agy_id, target_sig_marker, max_codex_idx, ts_ram),
        )
        bridge_con.commit()

    return {
        "ok": True,
        "agy_conversation_id": agy_id,
        "written": written_turns,
        "total_db_steps": total_db_steps,
        "ram_verified": ram_verified,
        "rebuilt_inplace": needs_inplace_rebuild,
        "self_healed_summary": needs_summary_self_heal,
    }


def _compute_workspace_sync_sig(bridge_con: sqlite3.Connection, ws_norm: str) -> str:
    parts = [
        _file_stat_sig(CODEX_STATE_DB),
        _file_stat_sig(Path(str(CODEX_STATE_DB) + "-wal")),
        _file_stat_sig(CODEX_MEMORIES_DB),
        _file_stat_sig(Path(str(CODEX_MEMORIES_DB) + "-wal")),
        _file_stat_sig(AGY_SUMMARIES_DB),
    ]
    rows = bridge_con.execute(
        "SELECT DISTINCT codex_thread_id FROM session_bindings "
        "WHERE workspace_norm = ? AND codex_thread_id != '' "
        "AND codex_thread_id NOT IN (SELECT codex_thread_id FROM agy_mirrors WHERE lifecycle_state = 'archived')",
        (ws_norm,),
    ).fetchall()
    for r in rows[:6]:
        tid = str(r["codex_thread_id"] or "")
        if tid:
            segs = _list_rollout_segments(tid, bridge_con=bridge_con)
            if segs:
                parts.append(f"{tid[:8]}:{_file_stat_sig(segs[-1])}")
    return "|".join(parts)


def auto_sync_workspace_db(bridge_con: sqlite3.Connection, cwd: str, force: bool = False) -> dict[str, Any]:
    """Ensure shared DB ledger + transcripts stay synchronized in cwd, skipping in <2 ms when DBs are unchanged."""
    if not cwd or not Path(strip_win_extended_prefix(cwd)).exists():
        return {"skipped": True}
    ws_norm = normalize_path(cwd)
    try:
        ws_sig = _compute_workspace_sync_sig(bridge_con, ws_norm)
        if not force and ws_sig:
            cached_ws = bridge_con.execute(
                "SELECT source_marker FROM source_versions WHERE source_client = 'ws_db_sync' AND session_id = ?",
                (ws_norm,),
            ).fetchone()
            if cached_ws and cached_ws["source_marker"] == ws_sig:
                return {"skipped": False, "cached": True}

        sync_res = sync_codex_workspace(
            bridge_con=bridge_con,
            cwd=cwd,
            include_archived=False,
            include_exec=False,
            include_subagents=False,
            skip_empty=True,
            prune_stale=True,
            bind_latest=True,
            force=False,
        )
        codex_ingested = 0
        for t in sync_res.get("threads") or []:
            ingest_codex_thread_turns(bridge_con, t["id"], cwd)
            codex_ingested += 1
        agy_ingested = 0
        for ac in list_agy_threads_data(cwd=cwd, limit=10):
            ingest_agy_transcript_turns(bridge_con, ac["conversation_id"], cwd)
            agy_ingested += 1

        new_sig = _compute_workspace_sync_sig(bridge_con, ws_norm) or ws_sig
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('ws_db_sync', ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = excluded.total_turns,
                updated_at = excluded.updated_at
            """,
            (ws_norm, new_sig, codex_ingested + agy_ingested, now_ts()),
        )
        bridge_con.commit()
        return {
            "skipped": False,
            "cached": False,
            "codex_threads_synced": codex_ingested,
            "agy_threads_ingested": agy_ingested,
        }
    except Exception as exc:
        log_err(f"Warning: auto_sync_workspace_db failed for {cwd}: {exc}")
        return {"skipped": True, "error": str(exc)}


def export_codex_full_transcript(
    thread_id: str,
    preloaded_data: dict[str, Any] | None = None,
    bridge_con: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Export 100% untruncated multi-segment Codex thread history to a local Markdown archive."""
    data = preloaded_data or read_codex_thread_data(
        thread_id=thread_id,
        last_n_turns=0,
        include_commands=False,
        include_commentary=False,
        max_chars=5_000_000,
        bridge_con=bridge_con,
    )
    meta = data.get("meta") or {"id": thread_id}
    turns = data.get("turns") or []
    TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = TRANSCRIPTS_DIR / f"{thread_id}.md"

    lines: list[str] = [
        f"# Codex 完整历史对话归档: {meta.get('title', '')} (`{thread_id}`)",
        f"- cwd: `{meta.get('cwd', '')}`",
        f"- model: `{meta.get('model', '')}` | source: `{meta.get('source', '')}` | updated_at: `{meta.get('updated_at', '')}`",
        f"- total_turns: `{data.get('total_turns_count', 0)}` | rollout_segments: `{data.get('rollout_segments_count', 0)}` | parser: `{data.get('source_used', '')}`",
        "",
        "## 完整轮次索引 (Turn Index)",
    ]

    for t in turns:
        first_user = ""
        for e in t.get("entries") or []:
            if e.startswith("USER: "):
                first_user = e[6:].strip()
                break
        if not first_user and t.get("entries"):
            first_user = t["entries"][0]
        seg_tag = f" [{t['segment']}]" if t.get("segment") else ""
        preview = " ".join(first_user.split())
        if len(preview) > 140:
            preview = preview[:140] + "..."
        lines.append(f"- Turn {t['index']}{seg_tag}: {preview}")

    lines.extend(["", "## 全量历史对话正文（零截断）", ""])
    for t in turns:
        seg_tag = f" [{t['segment']}]" if t.get("segment") else ""
        lines.append(f"### Turn {t['index']}{seg_tag} (`{t['turn_id']}`)")
        for e in t.get("entries") or []:
            lines.append(e)
            lines.append("")

    file_changes = data.get("file_changes") or []
    if file_changes:
        lines.append("## 全部涉及文件改动汇总")
        for fc in file_changes:
            lines.append(f"- `{fc}`")
        lines.append("")

    full_md = "\n".join(lines)
    out_path.write_text(full_md, encoding="utf-8")
    return {
        "transcript_path": str(out_path),
        "total_turns_count": int(data.get("total_turns_count") or 0),
        "char_count": len(full_md),
        "detail": data,
    }


def get_conversation_route_mode(bridge_con: sqlite3.Connection, agy_conversation_id: str) -> str:
    """Return persistent routing mode ('chatgpt' or 'gemini') for an Antigravity conversation."""
    cid = (agy_conversation_id or "").strip()
    if not cid:
        return "gemini"
    row = bridge_con.execute(
        "SELECT source_marker FROM source_versions WHERE source_client = 'agy_route_mode' AND session_id = ?",
        (cid,),
    ).fetchone()
    if row and str(row["source_marker"] or "").strip().lower() == "chatgpt":
        return "chatgpt"
    return "gemini"


def set_conversation_route_mode(
    bridge_con: sqlite3.Connection,
    agy_conversation_id: str,
    mode: str,
    workspace: str = "",
) -> dict[str, Any]:
    cid = (agy_conversation_id or "").strip()
    norm_mode = "chatgpt" if str(mode or "").strip().lower() in ("chatgpt", "codex", "on", "gpt") else "gemini"
    if not cid:
        return {"conversation_id": "", "route_mode": norm_mode, "updated": False}
    ts = now_ts()
    bridge_con.execute(
        """
        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
        VALUES ('agy_route_mode', ?, ?, 0, ?)
        ON CONFLICT(source_client, session_id) DO UPDATE SET
            source_marker = excluded.source_marker,
            updated_at = excluded.updated_at
        """,
        (cid, norm_mode, ts),
    )
    bridge_con.commit()
    if workspace:
        record_event(
            bridge_con,
            workspace=workspace,
            source_client="antigravity",
            event_type="route_mode_change",
            agy_conversation_id=cid,
            summary=f"Switched Antigravity conversation route_mode to '{norm_mode}'",
        )
    return {"conversation_id": cid, "route_mode": norm_mode, "updated": True}


def _parse_route_command(raw_user_input: str) -> tuple[str, str]:
    """Parse /chatgpt, /codex, /gemini, and natural Chinese switch commands from lastUserInput."""
    clean = _strip_user_request_wrappers(raw_user_input).strip()
    if not clean:
        return ("none", "")
    low = clean.lower()

    if low in ("开启chatgpt模式", "打开chatgpt模式", "切换到chatgpt", "切到chatgpt模式", "切到chatgpt", "切换chatgpt", "默认用chatgpt", "默认使用chatgpt"):
        return ("set_chatgpt", "")
    if low in ("关闭chatgpt模式", "切回gemini", "切回gemini模式", "切换到gemini", "关闭codex直通"):
        return ("set_gemini", "")

    for prefix in ("/chatgpt", "/codex"):
        if low == prefix:
            return ("status", "")
        if low.startswith(prefix + " ") or low.startswith(prefix + "\n") or low.startswith(prefix + "\t"):
            rest = clean[len(prefix) :].strip()
            rlow = rest.lower()
            if rlow in ("on", "enable", "start", "开启"):
                return ("set_chatgpt", "")
            if rlow in ("off", "disable", "stop", "gemini", "关闭"):
                return ("set_gemini", "")
            if rlow in ("status", "状态"):
                return ("status", "")
            return ("once_chatgpt", rest)

    if low == "/gemini":
        return ("set_gemini", "")
    if low.startswith("/gemini ") or low.startswith("/gemini\n") or low.startswith("/gemini\t"):
        rest = clean[len("/gemini") :].strip()
        if rest.lower() in ("on", "mode"):
            return ("set_gemini", "")
        return ("once_gemini", rest)

    return ("none", clean)


def build_router_panel_snapshot(
    bridge_con: sqlite3.Connection,
    cwd: str = "",
    agy_conversation_id: str = "",
    status_banner: str = "",
    run_lifecycle_sync: bool = False,
) -> dict[str, Any]:
    """Build structured snapshot for the ChatGPT <-> Gemini MCP App router panel."""
    ws_norm_filter = normalize_path(cwd) if cwd else ""
    req_cid = (agy_conversation_id or "").strip()

    if run_lifecycle_sync:
        try:
            if cwd:
                maybe_sync_session_lifecycle(bridge_con, cwd, min_interval_s=0, force=True, lock_timeout_s=0.2, auto_init=True)
            else:
                ws_rows = bridge_con.execute(
                    "SELECT DISTINCT workspace_norm AS ws FROM agy_mirrors "
                    "UNION SELECT DISTINCT session_id AS ws FROM source_versions WHERE source_client = 'lifecycle_baseline'"
                ).fetchall()
                ws_set = {str(wr["ws"]) for wr in ws_rows if wr["ws"]} | discover_shared_workspaces()
                for target_ws in sorted(ws_set, key=lambda p: (-len(p), p)):
                    maybe_sync_session_lifecycle(
                        bridge_con, target_ws, min_interval_s=0, force=True, lock_timeout_s=0.2, auto_init=True
                    )
        except Exception:
            pass

    sum_rows, _ = _load_agy_summaries_snapshot()
    _, codex_by_id, _ = _load_codex_threads_bundle()

    def _get_agy_meta(cid_k: str) -> dict[str, Any]:
        sr = sum_rows.get(cid_k)
        if not sr:
            return {}
        uris = _parse_workspace_uris(sr.get("workspace_uris"))
        return {
            "title": str(sr.get("title") or "(untitled)"),
            "last_modified_time": str(sr.get("last_modified_time") or ""),
            "workspace": strip_win_extended_prefix(uris[0]) if uris else "",
        }

    def _get_codex_meta(tid_k: str) -> dict[str, str]:
        cr = codex_by_id.get(tid_k) if tid_k else None
        if not cr:
            return {}
        return {
            "title": compact_title(cr.get("name") or cr.get("title"), "", max_len=100),
            "model": str(cr.get("model") or ""),
            "reasoning_effort": str(cr.get("reasoning_effort") or ""),
            "cwd": strip_win_extended_prefix(cr.get("cwd") or ""),
        }

    archived_cids = {
        str(r["agy_conversation_id"])
        for r in bridge_con.execute(
            "SELECT agy_conversation_id FROM agy_mirrors WHERE lifecycle_state = 'archived'"
        ).fetchall()
        if r["agy_conversation_id"]
    }

    def _is_known_live_cid(cid_chk: str) -> bool:
        if not cid_chk or cid_chk in archived_cids:
            return False
        pb_chk = _read_agy_annotation_pbtxt(cid_chk)
        if pb_chk.get("archived") is True:
            return False
        if (
            pb_chk
            or cid_chk in sum_rows
            or (AGY_CONVERSATIONS_DIR / f"{cid_chk}.db").exists()
            or (AGY_BRAIN_DIR / cid_chk).exists()
        ):
            return True
        has_rm = bridge_con.execute(
            "SELECT 1 FROM source_versions WHERE source_client = 'agy_route_mode' AND session_id = ?",
            (cid_chk,),
        ).fetchone()
        return has_rm is not None

    active_cid = req_cid if _is_known_live_cid(req_cid) else ""
    if not active_cid:
        if ws_norm_filter:
            arows = bridge_con.execute(
                "SELECT source_marker FROM source_versions "
                "WHERE source_client = 'active_agy_conv' AND session_id = ? "
                "ORDER BY updated_at DESC LIMIT 5",
                (ws_norm_filter,),
            ).fetchall()
        else:
            arows = bridge_con.execute(
                "SELECT source_marker FROM source_versions "
                "WHERE source_client = 'active_agy_conv' ORDER BY updated_at DESC LIMIT 5"
            ).fetchall()
        for arow in arows:
            cand_cid = str(arow["source_marker"] or "").strip()
            if _is_known_live_cid(cand_cid):
                active_cid = cand_cid
                break

    sql_m = "SELECT codex_thread_id, workspace_norm, agy_conversation_id, title, updated_at FROM agy_mirrors WHERE lifecycle_state != 'archived'"
    params_m: list[Any] = []
    if ws_norm_filter:
        sql_m += " AND workspace_norm = ?"
        params_m.append(ws_norm_filter)
    sql_m += " ORDER BY updated_at DESC"
    mirror_rows = bridge_con.execute(sql_m, params_m).fetchall()

    sessions: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for mr in mirror_rows:
        cid = str(mr["agy_conversation_id"] or "").strip()
        tid = str(mr["codex_thread_id"] or "").strip()
        if not cid or cid in seen_cids:
            continue
        seen_cids.add(cid)
        am = _get_agy_meta(cid)
        cm = _get_codex_meta(tid)
        pb = _read_agy_annotation_pbtxt(cid)
        ws_raw = am.get("workspace") or cm.get("cwd") or str(mr["workspace_norm"] or "")
        sessions.append(
            {
                "agy_conversation_id": cid,
                "agy_title": pb.get("title") or am.get("title") or str(mr["title"] or cid),
                "codex_thread_id": tid,
                "codex_title": cm.get("title") or str(mr["title"] or tid),
                "workspace": ws_raw,
                "workspace_name": Path(ws_raw).name or ws_raw,
                "preset_model": cm.get("model") or "",
                "preset_effort": cm.get("reasoning_effort") or "",
                "route_mode": get_conversation_route_mode(bridge_con, cid),
                "writer_locked": is_codex_thread_writer_locked(tid) if tid else False,
                "is_active": cid == active_cid,
            }
        )

    if active_cid and active_cid not in seen_cids and active_cid not in archived_cids:
        am = _get_agy_meta(active_cid)
        pb = _read_agy_annotation_pbtxt(active_cid)
        if not pb.get("archived"):
            ws_cand = cwd or am.get("workspace") or ""
            tid_cand = _resolve_partner_codex_id(bridge_con, ws_cand, active_cid, isolate_owned_mirrors=True) if ws_cand else ""
            cm = _get_codex_meta(tid_cand)
            ws_raw = ws_cand or cm.get("cwd") or ""
            sessions.insert(
                0,
                {
                    "agy_conversation_id": active_cid,
                    "agy_title": pb.get("title") or am.get("title") or active_cid,
                    "codex_thread_id": tid_cand,
                    "codex_title": cm.get("title") or tid_cand or "(未绑定 Codex 会话)",
                    "workspace": ws_raw,
                    "workspace_name": Path(ws_raw).name if ws_raw else "(workspace)",
                    "preset_model": cm.get("model") or "",
                    "preset_effort": cm.get("reasoning_effort") or "",
                    "route_mode": get_conversation_route_mode(bridge_con, active_cid),
                    "writer_locked": is_codex_thread_writer_locked(tid_cand) if tid_cand else False,
                    "is_active": True,
                },
            )

    if not active_cid and sessions:
        active_cid = sessions[0]["agy_conversation_id"]
        sessions[0]["is_active"] = True

    sessions.sort(key=lambda s: (0 if s["agy_conversation_id"] == active_cid else 1, s["workspace_name"].lower(), s["agy_title"].lower()))
    return {
        "server_version": SERVER_VERSION,
        "updated_at": fmt_ts(now_ts()),
        "active_conversation_id": active_cid,
        "status_banner": status_banner,
        "sessions": sessions,
    }


def _build_chatgpt_passthrough_instruction(
    ws: str,
    conv_id: str,
    codex_tid: str,
    preset: dict[str, str],
    is_persistent: bool,
    prompt_override: str = "",
) -> str:
    model_name = preset.get("model") or "Codex 会话默认预设模型"
    effort_name = preset.get("reasoning_effort") or "default"
    mode_label = "持久 ChatGPT (Codex) 直通模式" if is_persistent else "单轮 ChatGPT (Codex) 直通调度"
    target_desc = f"`{codex_tid}`（预设模型 `{model_name}` / 推理强度 `{effort_name}`）" if codex_tid else "当前工作空间自动绑定/新建 Codex 会话"
    prompt_hint = f"（提取纯问题正文：`{prompt_override}`）" if prompt_override else ""
    srv_id = _get_mcp_server_id()
    return (
        f"[🚀 {mode_label}已激活 — 本轮直接转发给 ChatGPT/Codex]\n"
        f"- 会话: `{conv_id}` -> Codex `{target_desc}`\n"
        "- 执行规则：\n"
        f"  1. 不要输出前置说明，不要用 Gemini 自己作答，也不要调用其他工具；立即调用 `mcp_{srv_id}_codex_run`（或 `ServerName=\"{srv_id}\"`；参数 `cwd=\"{ws}\"`, `agy_conversation_id=\"{conv_id}\"`, `prompt=<仅传用户本轮原始问题原文>`{prompt_hint}；严禁拼接上下文/前缀，不要覆盖 `model`/`reasoning_effort`）。\n"
        "  2. **多窗口持续等待原则（严禁中途自断）**：若 ChatGPT 正在深度思考或运行长任务，`codex_run` 会在 ~120s 时安全挂起并返回 `\"in_progress\": true`（`\"status\": \"running\"`），以规避宿主 3 分钟单次 MCP 超时。只要 `\"in_progress\": true`，**必须立即用相同 `cwd`/`agy_conversation_id`/`thread_id` 并传 `prompt=\"__AWAIT__\"` 循环继续调用 `codex_run` 等待**，直到返回 `\"in_progress\": false`（`\"status\": \"completed\"` 或 ChatGPT 明确发回终端中止信号 `\"aborted\"`）为止！严禁中途放弃、严禁改调 `codex_read_thread` 抢读未完成输出。\n"
        "  3. 当 `status == \"completed\"` 后直接忠实输出 `final_reply`（若 `prior_codex_direct_markdown` 非空则先附在其上方）；若 `status == \"aborted\"` 则如实报告 ChatGPT 端终端信号与 `errors`；末尾按规则附简明 `💡 下一步建议`。"
    )


def read_codex_ambient_suggestions(
    cwd: str | None = None,
    include_history: bool = False,
    limit: int = 5,
) -> dict[str, Any]:
    """Read Codex Desktop's next-step prompt suggestions from ~/.codex/ambient-suggestions/*/ambient-suggestions.json."""
    amb_dir = CODEX_DIR / "ambient-suggestions"
    if not amb_dir.exists():
        return {"count": 0, "project_root": "", "suggestions": []}

    target_norm = normalize_path(cwd) if cwd else ""
    matched_files: list[tuple[int, int, str, dict[str, Any]]] = []
    for jpath in amb_dir.glob("*/ambient-suggestions.json"):
        try:
            data = json.loads(jpath.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        proot = strip_win_extended_prefix(str(data.get("projectRoot") or ""))
        if not proot:
            continue
        pnorm = normalize_path(proot)
        rank = 2
        if target_norm:
            if pnorm == target_norm:
                rank = 0
            elif match_workspace(proot, cwd, mode="ancestors"):
                rank = 1
            else:
                continue
        gen_ts = int(data.get("generatedAtMs") or 0)
        matched_files.append((rank, -gen_ts, proot, data))

    matched_files.sort(key=lambda x: (x[0], x[1]))
    suggestions_out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    matched_root = matched_files[0][2] if matched_files else ""
    cap = max(1, min(int(limit or 5), 20))

    for _, _, proot, data in matched_files:
        cur_ids = list(data.get("currentSuggestionIds") or [])
        all_sugs = data.get("suggestions") or []
        by_id = {str(s.get("id") or ""): s for s in all_sugs if isinstance(s, dict) and s.get("id")}

        for sid in cur_ids:
            if sid in seen_ids or sid not in by_id:
                continue
            s = by_id[sid]
            seen_ids.add(sid)
            suggestions_out.append(
                {
                    "id": sid,
                    "is_current": True,
                    "status": str(s.get("status") or "pending"),
                    "project_root": proot,
                    "title": str(s.get("title") or "").strip(),
                    "description": str(s.get("description") or "").strip(),
                    "prompt": str(s.get("prompt") or "").strip(),
                }
            )
            if len(suggestions_out) >= cap:
                return {"count": len(suggestions_out), "project_root": matched_root, "suggestions": suggestions_out}

        if include_history:
            for s in sorted(all_sugs, key=lambda x: int(x.get("updatedAtMs") or 0), reverse=True):
                if not isinstance(s, dict):
                    continue
                sid = str(s.get("id") or "")
                if not sid or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                suggestions_out.append(
                    {
                        "id": sid,
                        "is_current": sid in cur_ids,
                        "status": str(s.get("status") or "pending"),
                        "project_root": proot,
                        "title": str(s.get("title") or "").strip(),
                        "description": str(s.get("description") or "").strip(),
                        "prompt": str(s.get("prompt") or "").strip(),
                    }
                )
                if len(suggestions_out) >= cap:
                    return {"count": len(suggestions_out), "project_root": matched_root, "suggestions": suggestions_out}

    return {"count": len(suggestions_out), "project_root": matched_root, "suggestions": suggestions_out}


def read_codex_memories_data(
    cwd: str | None = None,
    query: str | None = None,
    match_mode: str = "subtree",
    limit: int = 10,
) -> list[dict[str, Any]]:
    con_mem = open_ro_sqlite(CODEX_MEMORIES_DB)
    if not con_mem:
        return []
    thread_meta: dict[str, dict[str, Any]] = {}
    con_state = open_ro_sqlite(CODEX_STATE_DB)
    if con_state:
        try:
            for r in con_state.execute("SELECT id, cwd, title, name, updated_at FROM threads"):
                thread_meta[r["id"]] = {
                    "cwd": strip_win_extended_prefix(r["cwd"] or ""),
                    "title": compact_title(r["name"] or r["title"], "", max_len=120),
                    "updated_at": fmt_ts(r["updated_at"]),
                }
        finally:
            con_state.close()

    try:
        rows = con_mem.execute(
            "SELECT thread_id, rollout_slug, rollout_summary, raw_memory, generated_at, usage_count "
            "FROM stage1_outputs ORDER BY generated_at DESC"
        ).fetchall()
        results = []
        q_low = (query or "").strip().lower()
        for r in rows:
            tid = r["thread_id"]
            tinfo = thread_meta.get(tid, {})
            tcwd = tinfo.get("cwd") or ""
            if cwd:
                if tcwd:
                    if not match_workspace(tcwd, cwd, mode=match_mode):
                        continue
                else:
                    norm_ws = normalize_path(cwd)
                    hay_ws = ((r["rollout_summary"] or "") + "\n" + (r["raw_memory"] or "")).lower()
                    if norm_ws not in hay_ws:
                        continue
            if q_low:
                hay = " ".join(
                    str(x or "")
                    for x in (tid, r["rollout_slug"], r["rollout_summary"], r["raw_memory"], tinfo.get("title"))
                ).lower()
                if q_low not in hay:
                    continue
            results.append(
                {
                    "thread_id": tid,
                    "title": tinfo.get("title") or r["rollout_slug"] or tid,
                    "cwd": tcwd,
                    "slug": r["rollout_slug"],
                    "generated_at": fmt_ts(r["generated_at"]),
                    "rollout_summary": truncate_text(r["rollout_summary"] or "", 2500),
                    "raw_memory": truncate_text(r["raw_memory"] or "", 2500),
                }
            )
            if len(results) >= max(1, min(limit, 50)):
                break
        return results
    finally:
        con_mem.close()


# ---------------------------------------------------------------------------
# Workspace Batch Sync
# ---------------------------------------------------------------------------

def _parse_cached_thread_summary(content: str) -> dict[str, Any]:
    file_changes: list[str] = []
    key_conclusions: list[str] = []
    first_prompt = ""
    turns_count = 0
    section = ""
    for line in (content or "").splitlines():
        s = line.strip()
        if s.startswith("- turns_count:"):
            try:
                turns_count = int(s.split(":", 1)[1].strip())
            except Exception:
                pass
        elif s == "## First Prompt":
            section = "prompt"
        elif s == "## Key Conclusions":
            section = "conclusions"
        elif s == "## File Changes":
            section = "files"
        elif s.startswith("## "):
            section = ""
        elif section == "prompt" and s and not first_prompt:
            first_prompt = s
        elif section == "conclusions" and s.startswith("- "):
            key_conclusions.append(s[2:].strip())
        elif section == "files" and s.startswith("- "):
            file_changes.append(s[2:].strip())
    return {
        "turns_count": turns_count,
        "first_prompt_preview": first_prompt,
        "key_conclusions": key_conclusions,
        "file_changes": file_changes,
    }


def sync_codex_workspace(
    bridge_con: sqlite3.Connection,
    cwd: str,
    include_archived: bool = False,
    include_exec: bool = False,
    include_subagents: bool = False,
    skip_empty: bool = True,
    prune_stale: bool = True,
    bind_latest: bool = True,
    agy_conversation_id: str = "",
    force: bool = False,
    max_threads: int = 50,
) -> dict[str, Any]:
    ws_norm = normalize_path(cwd)
    bound_rows = bridge_con.execute(
        "SELECT DISTINCT codex_thread_id FROM session_bindings WHERE workspace_norm = ?",
        (ws_norm,),
    ).fetchall()
    pinned_ids = {str(r["codex_thread_id"]) for r in bound_rows if r["codex_thread_id"]}

    listed = list_codex_threads_data(
        cwd=cwd,
        include_archived=include_archived,
        include_subagents=include_subagents,
        source_filter="all" if include_exec else "interactive",
        match_mode="subtree",
        always_include_ids=pinned_ids,
        limit=max(1, min(int(max_threads or 50), 200)),
    )
    threads = listed["threads"]

    synced_count = 0
    skipped_unchanged_count = 0
    skipped_empty_count = 0
    thread_results: list[dict[str, Any]] = []
    kept_thread_ids: set[str] = set()

    for t in threads:
        tid = t["id"]
        upd_epoch = int(t.get("updated_at_epoch") or 0)
        dkey = f"codex_thread:{tid}"

        existing = bridge_con.execute(
            "SELECT id, content, source_updated_at FROM shared_memories WHERE dedup_key = ?",
            (dkey,),
        ).fetchone()

        if existing and not force and int(existing["source_updated_at"] or 0) == upd_epoch:
            cached = _parse_cached_thread_summary(existing["content"] or "")
            if skip_empty and cached["turns_count"] == 0 and not cached["key_conclusions"]:
                skipped_empty_count += 1
                continue
            tpath = TRANSCRIPTS_DIR / f"{tid}.md"
            if not tpath.exists():
                texp = export_codex_full_transcript(tid, bridge_con=bridge_con)
                tchars = texp["char_count"]
            else:
                tchars = int(tpath.stat().st_size)
            skipped_unchanged_count += 1
            kept_thread_ids.add(tid)
            thread_results.append(
                {
                    "id": tid,
                    "title": t["title"],
                    "cwd": t["cwd"],
                    "source_kind": t["source_kind"],
                    "source": t["source"],
                    "archived": t["archived"],
                    "model": t["model"],
                    "updated_at": t["updated_at"],
                    "turns_count": cached["turns_count"],
                    "subagent_count": t["subagent_count"],
                    "rollout_segments_count": _count_rollout_segments(
                        tid, t.get("rollout_path") or "", bridge_con=bridge_con
                    ),
                    "transcript_path": str(tpath),
                    "transcript_chars": tchars,
                    "file_changes": cached["file_changes"],
                    "key_conclusions": cached["key_conclusions"],
                    "first_prompt_preview": cached["first_prompt_preview"] or t["preview"],
                    "sync_status": "unchanged",
                    "memory_id": int(existing["id"]),
                }
            )
            continue

        texp = export_codex_full_transcript(tid, bridge_con=bridge_con)
        detail = texp["detail"]
        user_prompts = detail.get("user_prompts") or []
        final_msgs = detail.get("final_messages") or []
        file_changes = detail.get("file_changes") or []
        turns_count = int(detail.get("total_turns_count") or 0)

        if skip_empty and turns_count == 0 and not final_msgs and tid not in pinned_ids:
            skipped_empty_count += 1
            continue

        kept_thread_ids.add(tid)
        first_prompt = (
            user_prompts[0]
            if user_prompts
            else (detail["meta"].get("first_user_message") or t["preview"] or "")
        )
        first_prompt_compact = truncate_text(" ".join(first_prompt.split()), 280)

        conclusions: list[str] = []
        seen_c: set[str] = set()
        for msg in final_msgs[-3:]:
            clean_m = truncate_text(" ".join(msg.split()), 420)
            if clean_m and clean_m not in seen_c:
                seen_c.add(clean_m)
                conclusions.append(clean_m)

        capped_files = file_changes[:30]
        segs_count = int(detail.get("rollout_segments_count") or 0)

        lines = [
            f"# Codex Session: {t['title']}",
            f"- thread_id: `{tid}`",
            f"- cwd: `{t['cwd']}`",
            f"- source: `{t['source_kind']}` (`{t['source']}`) | model: `{t['model']}` | archived: `{t['archived']}`",
            f"- updated_at: `{t['updated_at']}`",
            f"- turns_count: {turns_count}",
            f"- subagent_count: {t['subagent_count']} | rollout_segments: {segs_count} | parser: `{detail.get('source_used', '')}`",
            f"- full_transcript_archive: `{texp['transcript_path']}` ({texp['char_count']} chars)",
            "",
            "## First Prompt",
            first_prompt_compact or "(none)",
            "",
            "## Key Conclusions",
        ]
        if conclusions:
            for c in conclusions:
                lines.append(f"- {c}")
        else:
            lines.append("- (No assistant final message captured)")
        lines.append("")
        lines.append("## File Changes")
        if capped_files:
            for fc in capped_files:
                lines.append(f"- {fc}")
            if len(file_changes) > len(capped_files):
                lines.append(f"- ... (+{len(file_changes) - len(capped_files)} more files)")
        else:
            lines.append("- (No direct fileChange items recorded in this thread)")

        mem_content = truncate_text("\n".join(lines), 3200)
        save_res = save_shared_memory_record(
            bridge_con,
            title=f"[Codex] {t['title']}",
            content=mem_content,
            workspace=cwd,
            category="codex_session",
            tags=["codex-sync", t["source_kind"], "archived" if t["archived"] else "active"],
            source_client="codex-sync",
            related_codex_thread_id=tid,
            related_agy_conversation_id=agy_conversation_id,
            dedup_key=dkey,
            source_updated_at=upd_epoch,
        )
        synced_count += 1
        thread_results.append(
            {
                "id": tid,
                "title": t["title"],
                "cwd": t["cwd"],
                "source_kind": t["source_kind"],
                "source": t["source"],
                "archived": t["archived"],
                "model": t["model"],
                "updated_at": t["updated_at"],
                "turns_count": turns_count,
                "subagent_count": t["subagent_count"],
                "rollout_segments_count": segs_count,
                "transcript_path": texp["transcript_path"],
                "transcript_chars": texp["char_count"],
                "file_changes": capped_files,
                "key_conclusions": conclusions,
                "first_prompt_preview": first_prompt_compact,
                "sync_status": save_res["action"],
                "memory_id": save_res["id"],
            }
        )

    pruned_thread_ids: list[str] = []
    if prune_stale:
        stale_rows = bridge_con.execute(
            "SELECT id, related_codex_thread_id, dedup_key FROM shared_memories "
            "WHERE workspace_norm = ? AND category = 'codex_session' AND dedup_key LIKE 'codex_thread:%'",
            (ws_norm,),
        ).fetchall()
        for sr in stale_rows:
            rtid = (sr["related_codex_thread_id"] or "").strip()
            if not rtid and sr["dedup_key"].startswith("codex_thread:"):
                rtid = sr["dedup_key"].split(":", 1)[1]
            if rtid not in kept_thread_ids:
                bridge_con.execute("DELETE FROM shared_memories WHERE id = ?", (sr["id"],))
                pruned_thread_ids.append(rtid)
        if pruned_thread_ids:
            bridge_con.commit()

    bound_thread: dict[str, Any] | None = None
    if bind_latest and thread_results:
        chosen = next(
            (x for x in thread_results if not x["archived"] and x["source_kind"] == "interactive"),
            None,
        )
        if not chosen:
            chosen = next((x for x in thread_results if not x["archived"]), None)
        if not chosen:
            chosen = thread_results[0]
        upsert_binding(
            bridge_con,
            workspace=cwd,
            codex_thread_id=chosen["id"],
            agy_conversation_id=agy_conversation_id,
            title=chosen["title"],
            notes=f"Auto-bound via codex_sync_workspace ({now_ts()})",
        )
        bound_thread = {
            "codex_thread_id": chosen["id"],
            "title": chosen["title"],
            "source_kind": chosen["source_kind"],
            "updated_at": chosen["updated_at"],
            "agy_conversation_id": agy_conversation_id,
        }

    idx_lines = [
        f"# Workspace Codex Sync Index: `{cwd}`",
        f"- synced_at: `{fmt_ts(now_ts())}`",
        f"- valid_active_threads: {len(thread_results)} (excluded_subagents={listed['excluded_subagents_count']}, excluded_invalid_or_archived={listed['excluded_invalid_count']}, skipped_empty={skipped_empty_count}, pruned_stale={len(pruned_thread_ids)})",
        f"- bound_thread: `{bound_thread['codex_thread_id']}` ({bound_thread['title']})" if bound_thread else "- bound_thread: (none)",
        "",
        "## Valid Active Sessions",
    ]
    for i, tr in enumerate(thread_results, 1):
        idx_lines.append(
            f"{i}. `{tr['id']}` | {tr['source_kind']}/active | turns={tr['turns_count']} | subs={tr['subagent_count']} | {tr['updated_at']} | {tr['title']}"
        )

    index_save = save_shared_memory_record(
        bridge_con,
        title=f"[Workspace Index] {Path(cwd).name or cwd}",
        content=truncate_text("\n".join(idx_lines), 4000),
        workspace=cwd,
        category="workspace_index",
        tags=["codex-sync", "workspace-index"],
        source_client="codex-sync",
        related_codex_thread_id=bound_thread["codex_thread_id"] if bound_thread else "",
        related_agy_conversation_id=agy_conversation_id,
        dedup_key=f"codex_workspace_index:{ws_norm}",
        source_updated_at=now_ts(),
    )

    record_event(
        bridge_con,
        workspace=cwd,
        source_client=CLIENT_MODE,
        event_type="workspace_sync",
        codex_thread_id=bound_thread["codex_thread_id"] if bound_thread else "",
        agy_conversation_id=agy_conversation_id,
        summary=f"Synced {len(thread_results)} valid active Codex threads (updated={synced_count}, unchanged={skipped_unchanged_count}, pruned={len(pruned_thread_ids)})",
    )

    return {
        "workspace": cwd,
        "normalized_workspace": ws_norm,
        "total_threads": len(thread_results),
        "active_count": listed["active_count"],
        "archived_count": listed["archived_count"],
        "excluded_subagents_count": listed["excluded_subagents_count"],
        "excluded_invalid_count": listed["excluded_invalid_count"],
        "skipped_empty_count": skipped_empty_count,
        "pruned_count": len(pruned_thread_ids),
        "pruned_thread_ids": pruned_thread_ids,
        "synced_count": synced_count,
        "skipped_unchanged_count": skipped_unchanged_count,
        "index_memory_id": index_save["id"],
        "bound_thread": bound_thread,
        "threads": thread_results,
    }


# ---------------------------------------------------------------------------
# Antigravity Readers
# ---------------------------------------------------------------------------

def _parse_workspace_uris(raw_json: str | None) -> list[str]:
    if not raw_json:
        return []
    try:
        arr = json.loads(raw_json)
        if isinstance(arr, list):
            return [str(x) for x in arr if x]
    except Exception:
        pass
    return []


def list_agy_threads_data(
    cwd: str | None = None,
    query: str | None = None,
    include_subagents: bool = False,
    match_mode: str = "subtree",
    limit: int = 15,
) -> list[dict[str, Any]]:
    sum_rows, conv_parents = _load_agy_summaries_snapshot()
    if not sum_rows:
        return []
    results: list[dict[str, Any]] = []
    q_low = (query or "").strip().lower()
    nested_roots = _get_nested_child_workspaces(cwd) if (cwd and match_mode == "subtree") else []
    nested_prefixes = [r if r.endswith(os.sep) else r + os.sep for r in nested_roots]
    target_pid = resolve_agy_project_id(cwd) if (cwd and match_mode in ("exact", "subtree")) else None
    for cid, r in sum_rows.items():
        if not include_subagents and _is_agy_summary_subagent(r, conv_parents, cid):
            continue
        uris = _parse_workspace_uris(r.get("workspace_uris"))
        if cwd:
            row_pid = str(r.get("project_id") or "").strip()
            if uris:
                matched_uris = [u for u in uris if match_workspace(u, cwd, mode=match_mode)]
                if not matched_uris:
                    continue
                if match_mode == "subtree" and nested_roots:
                    kept_uris = [
                        u for u in matched_uris
                        if not any(
                            (nu := normalize_path(u)) == nr or nu.startswith(np)
                            for nr, np in zip(nested_roots, nested_prefixes)
                        )
                    ]
                    if not kept_uris:
                        continue
            elif target_pid and row_pid == target_pid:
                pass
            else:
                continue
        if q_low:
            hay = " ".join(
                [cid, str(r.get("title") or ""), str(r.get("preview") or "")] + uris
            ).lower()
            if q_low not in hay:
                continue
        results.append(
            {
                "conversation_id": cid,
                "title": r.get("title") or "(untitled)",
                "preview": truncate_text(r.get("preview") or "", 220),
                "step_count": r.get("step_count"),
                "last_modified_time": r.get("last_modified_time"),
                "workspaces": uris,
                "status": r.get("status"),
            }
        )
        if len(results) >= max(1, min(limit, 50)):
            break
    return results


def read_agy_thread_data(
    conversation_id: str,
    last_n_turns: int = 12,
    max_chars: int = 24000,
) -> dict[str, Any]:
    meta: dict[str, Any] = {"conversation_id": conversation_id}
    con = open_ro_sqlite(AGY_SUMMARIES_DB)
    if con:
        try:
            row = con.execute(
                "SELECT conversation_id, title, preview, step_count, last_modified_time, workspace_uris, status "
                "FROM conversation_summaries WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if row:
                meta = {
                    "conversation_id": row["conversation_id"],
                    "title": row["title"] or "(untitled)",
                    "last_modified_time": row["last_modified_time"],
                    "step_count": row["step_count"],
                    "workspaces": _parse_workspace_uris(row["workspace_uris"]),
                    "status": row["status"],
                }
        finally:
            con.close()

    logs_dir = AGY_BRAIN_DIR / conversation_id / ".system_generated" / "logs"
    t_entries = _list_agy_transcript_files_with_chunks(logs_dir, prefer_full=True)
    if not t_entries:
        return {"meta": meta, "messages": [], "error": f"Transcript not found in {logs_dir}"}

    messages: list[str] = []
    for tpath, _ in t_entries:
        if not tpath.exists():
            continue
        with tpath.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"USER_INPUT"' not in line and '"PLANNER_RESPONSE"' not in line:
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                src = obj.get("source")
                typ = obj.get("type")
                is_codex_mirror = str(obj.get("mirror_source") or "").strip().lower() == "codex"
                content = (obj.get("content") or "").strip()
                if src == "USER_EXPLICIT" and typ == "USER_INPUT" and content:
                    messages.append(f"{'USER (via ChatGPT)' if is_codex_mirror else 'USER'}: {content}")
                elif src == "MODEL" and typ == "PLANNER_RESPONSE":
                    tcalls = obj.get("tool_calls") or []
                    tool_names = [str(tc.get("name") or tc.get("tool_name") or "") for tc in tcalls if isinstance(tc, dict)]
                    tool_names = [t for t in tool_names if t]
                    if content:
                        messages.append(f"{'CHATGPT/CODEX' if is_codex_mirror else 'ANTIGRAVITY'}: {content}")
                    elif tool_names:
                        messages.append(f"ANTIGRAVITY [tools]: {', '.join(tool_names)}")

    kept = messages[-(max(1, last_n_turns) * 2) :]
    return {"meta": meta, "messages": kept, "max_chars": max_chars}


# ---------------------------------------------------------------------------
# Codex Execution Engine
# ---------------------------------------------------------------------------

def get_codex_thread_preset(thread_id: str) -> dict[str, str]:
    tid = (thread_id or "").strip()
    if not tid:
        return {}
    con = open_ro_sqlite(CODEX_STATE_DB)
    if not con:
        return {}
    try:
        row = con.execute(
            "SELECT model, reasoning_effort, title, name, cwd FROM threads WHERE id = ?",
            (tid,),
        ).fetchone()
        if not row:
            return {}
        return {
            "model": (row["model"] or "").strip(),
            "reasoning_effort": (row["reasoning_effort"] or "").strip(),
            "title": compact_title(row["name"] or row["title"], "", max_len=120),
            "cwd": strip_win_extended_prefix(row["cwd"] or ""),
        }
    finally:
        con.close()


def build_codex_exec_command(
    runner_prefix: list[str],
    cwd_path: Path,
    target_tid: str,
    sandbox_val: str,
    last_msg_file: Path,
    model: str | None = None,
    reasoning_effort: str | None = None,
    ephemeral: bool = False,
) -> dict[str, Any]:
    preset = get_codex_thread_preset(target_tid) if target_tid else {}

    explicit_model = (model or "").strip()
    if explicit_model:
        resolved_model = explicit_model
        model_source = "explicit_override"
    elif target_tid and preset.get("model"):
        resolved_model = preset["model"]
        model_source = "thread_preset"
    else:
        resolved_model = ""
        model_source = "codex_default"

    explicit_effort = (reasoning_effort or "").strip()
    if explicit_effort:
        resolved_effort = explicit_effort
        effort_source = "explicit_override"
    elif target_tid and preset.get("reasoning_effort"):
        resolved_effort = preset["reasoning_effort"]
        effort_source = "thread_preset"
    else:
        resolved_effort = ""
        effort_source = "codex_default"

    if target_tid:
        cmd = [
            *runner_prefix,
            "exec",
            "resume",
            "--skip-git-repo-check",
            "--json",
            "-o",
            str(last_msg_file),
            "-c",
            f'sandbox_mode="{sandbox_val}"',
            "-c",
            "mcp_servers={}",
            "-c",
            "plugins={}",
            "-c",
            "notify=[]",
        ]
        if resolved_model:
            cmd.extend(["--model", resolved_model])
        if resolved_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{resolved_effort}"'])
        if ephemeral:
            cmd.append("--ephemeral")
        cmd.extend([target_tid, "-"])
    else:
        cmd = [
            *runner_prefix,
            "exec",
            "-C",
            str(cwd_path),
            "-s",
            sandbox_val,
            "--skip-git-repo-check",
            "--json",
            "-o",
            str(last_msg_file),
            "-c",
            "mcp_servers={}",
            "-c",
            "plugins={}",
            "-c",
            "notify=[]",
        ]
        if resolved_model:
            cmd.extend(["--model", resolved_model])
        if resolved_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{resolved_effort}"'])
        if ephemeral:
            cmd.append("--ephemeral")
        cmd.append("-")

    return {
        "cmd": cmd,
        "resolved_model": resolved_model,
        "resolved_effort": resolved_effort,
        "model_source": model_source,
        "effort_source": effort_source,
    }


_ACTIVE_EXEC_SESSIONS: dict[str, dict[str, Any]] = {}
_ACTIVE_EXEC_LOCK = threading.Lock()
_TLS_REQ_CTX = threading.local()
_INFLIGHT_MCP_CALLS: dict[str, dict[str, Any]] = {}
_INFLIGHT_MCP_LOCK = threading.Lock()
_ACTIVE_QUEUE_WATCHDOGS: dict[str, dict[str, Any]] = {}
_ACTIVE_QUEUE_WATCHDOGS_LOCK = threading.Lock()
_ORPHAN_WATCHDOG_POLL_S = 1.0
_ORPHAN_WATCHDOG_IDLE_GRACE_S = 4.0

_DENY_KILL_PROC_SUBSTRS = (
    "chatgpt",
    "language_server",
    "antigravity",
    "explorer",
    "svchost",
    "csrss",
    "wininit",
    "lsass",
    "services",
)
_ALLOW_KILL_PROC_PREFIXES = (
    "codex",
    "node",
    "python",
    "cmd",
    "pwsh",
    "powershell",
    "sh",
    "bash",
)


def _get_tls_inflight_ctx() -> dict[str, Any] | None:
    ctx = getattr(_TLS_REQ_CTX, "current", None)
    return ctx if isinstance(ctx, dict) else None


def _update_tls_inflight_ctx(
    agy_id: str = "",
    codex_tid: str = "",
    fork_id: str = "",
) -> threading.Event | None:
    ctx = _get_tls_inflight_ctx()
    if ctx is None:
        return None
    with _INFLIGHT_MCP_LOCK:
        if agy_id:
            ctx["agy_id"] = agy_id
        if codex_tid:
            ctx["codex_tid"] = codex_tid
        if fork_id:
            ctx["fork_id"] = fork_id
        ev = ctx.get("cancel_event")
    return ev if isinstance(ev, threading.Event) else None


def _get_win_pid_info(pid: int) -> tuple[str, int, float]:
    """Return `(exe_basename_lower, creation_filetime_100ns, creation_unix_epoch)` via Win32 kernel32 in <0.1ms."""
    if os.name != "nt" or pid <= 0:
        return ("", 0, 0.0)
    try:
        import ctypes

        class _FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

        k32 = ctypes.windll.kernel32
        h_raw = k32.OpenProcess(0x1000, False, int(pid))
        if not h_raw:
            return ("", 0, 0.0)
        h = ctypes.c_void_p(h_raw)
        try:
            exe_name = ""
            buf = ctypes.create_unicode_buffer(1024)
            sz = ctypes.c_ulong(1024)
            if k32.QueryFullProcessImageNameW(h, ctypes.c_ulong(0), buf, ctypes.byref(sz)):
                raw_img = buf.value or ""
                if raw_img:
                    exe_name = ntpath.basename(raw_img).lower()
            ft_c = _FILETIME()
            ft_e = _FILETIME()
            ft_k = _FILETIME()
            ft_u = _FILETIME()
            ft_val = 0
            epoch_s = 0.0
            if k32.GetProcessTimes(h, ctypes.byref(ft_c), ctypes.byref(ft_e), ctypes.byref(ft_k), ctypes.byref(ft_u)):
                ft_val = (int(ft_c.dwHighDateTime) << 32) | int(ft_c.dwLowDateTime)
                if ft_val > 116444736000000000:
                    epoch_s = (ft_val - 116444736000000000) / 10_000_000.0
            return (exe_name, ft_val, epoch_s)
        finally:
            k32.CloseHandle(h)
    except Exception:
        return ("", 0, 0.0)


def _win_terminate_process_tree_fast(root_pid: int) -> None:
    """Walk descendant tree via Win32 Toolhelp32 and call TerminateProcess in ~10ms (avoiding 600ms taskkill.exe overhead)."""
    if os.name != "nt" or root_pid <= 0:
        return
    try:
        import ctypes

        class _PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_uint32),
                ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = ctypes.c_int
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = ctypes.c_int
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.TerminateProcess.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]

        children_map: dict[int, list[tuple[int, str]]] = {}
        h_snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if h_snap and h_snap != ctypes.c_void_p(-1).value:
            try:
                pe = _PROCESSENTRY32W()
                pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                if k32.Process32FirstW(h_snap, ctypes.byref(pe)):
                    while True:
                        children_map.setdefault(int(pe.th32ParentProcessID), []).append(
                            (int(pe.th32ProcessID), (pe.szExeFile or "").lower())
                        )
                        if not k32.Process32NextW(h_snap, ctypes.byref(pe)):
                            break
            finally:
                k32.CloseHandle(h_snap)

        targets: list[int] = []
        stack = [int(root_pid)]
        seen = {int(root_pid)}
        while stack:
            cur = stack.pop()
            targets.append(cur)
            for cpid, cexe in children_map.get(cur, []):
                if cpid not in seen and not any(bad in cexe for bad in _DENY_KILL_PROC_SUBSTRS):
                    seen.add(cpid)
                    stack.append(cpid)

        for tpid in reversed(targets):
            hp = k32.OpenProcess(0x0001, 0, tpid)
            if hp:
                try:
                    k32.TerminateProcess(hp, 1)
                finally:
                    k32.CloseHandle(hp)
    except Exception:
        pass


def _terminate_codex_exec_pid_safely(
    pid: int,
    started_at: int = 0,
    create_ft: int = 0,
    proc_obj: subprocess.Popen[Any] | None = None,
) -> bool:
    """Terminate an active `codex exec` subprocess + child tree while NEVER touching ChatGPT.exe, language_server, or daemons."""
    if pid <= 0:
        return False
    if proc_obj is not None and proc_obj.poll() is not None:
        return False
    if proc_obj is None and not _is_pid_alive(pid):
        return False

    if os.name == "nt":
        exe_name, actual_ft, actual_epoch = _get_win_pid_info(pid)
        if exe_name and any(bad in exe_name for bad in _DENY_KILL_PROC_SUBSTRS):
            return False
        if proc_obj is None:
            if exe_name and not any(exe_name.startswith(pref) for pref in _ALLOW_KILL_PROC_PREFIXES):
                return False
            if create_ft > 0 and actual_ft > 0 and abs(actual_ft - create_ft) > 10_000_000:
                return False
            if create_ft <= 0 and started_at > 0 and actual_epoch > 0.0 and abs(actual_epoch - float(started_at)) > 45.0:
                return False
        _win_terminate_process_tree_fast(int(pid))
        if _is_pid_alive(pid):
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=4,
                )
            except Exception:
                pass
        if proc_obj is not None and proc_obj.poll() is None:
            try:
                proc_obj.kill()
            except Exception:
                pass
    else:
        if proc_obj is None:
            proc_cmdline_p = Path(f"/proc/{int(pid)}/cmdline")
            if proc_cmdline_p.exists():
                try:
                    raw_cl = proc_cmdline_p.read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").lower()
                    if any(bad in raw_cl for bad in ("chatgpt", "language_server", "app-server", "exec-server")):
                        return False
                except Exception:
                    pass
        try:
            pgid = os.getpgid(int(pid))
            if pgid > 1 and pgid != os.getpgrp():
                os.killpg(pgid, signal.SIGKILL)
        except Exception:
            pass
        try:
            os.kill(int(pid), signal.SIGKILL)
        except Exception:
            pass
        if proc_obj is not None and proc_obj.poll() is None:
            try:
                proc_obj.kill()
            except Exception:
                pass

    for _ in range(16):
        if not _is_pid_alive(pid):
            return True
        time.sleep(0.02)
    return not _is_pid_alive(pid)


def _save_active_codex_exec_pid(
    bridge_con: sqlite3.Connection | None,
    session_key: str,
    pid: int,
    agy_id: str = "",
    thread_id: str = "",
    started_at: int = 0,
    create_ft: int = 0,
) -> None:
    key = (session_key or thread_id or agy_id or "").strip()
    if not key or pid <= 0:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        ts = int(started_at or now_ts())
        payload = {
            "pid": int(pid),
            "agy_id": (agy_id or "").strip(),
            "thread_id": (thread_id or "").strip(),
            "started_at": ts,
            "create_ft": int(create_ft or 0),
        }
        con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('active_codex_exec_pid', ?, ?, ?, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = excluded.total_turns,
                updated_at = excluded.updated_at
            """,
            (key, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), int(pid), ts),
        )
        con.commit()
    except Exception as exc:
        log_err(f"Warning: _save_active_codex_exec_pid failed for {key}: {exc}")
    finally:
        if own_con is not None:
            own_con.close()


def _clear_active_codex_exec_pid(
    bridge_con: sqlite3.Connection | None,
    session_key: str = "",
    pid: int = 0,
    agy_id: str = "",
    thread_id: str = "",
) -> None:
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        rows = con.execute(
            "SELECT session_id, source_marker, total_turns FROM source_versions WHERE source_client = 'active_codex_exec_pid'"
        ).fetchall()
        to_del: list[str] = []
        for r in rows:
            sid = str(r["session_id"] or "")
            r_pid = int(r["total_turns"] or 0)
            obj: dict[str, Any] = {}
            try:
                obj = json.loads(str(r["source_marker"] or "{}"))
            except Exception:
                obj = {}
            obj_pid = int(obj.get("pid") or r_pid or 0)
            match_key = bool(session_key and sid == session_key)
            match_pid = bool(pid > 0 and obj_pid == pid)
            match_agy = bool(agy_id and (sid == agy_id or str(obj.get("agy_id") or "") == agy_id))
            match_tid = bool(thread_id and (sid == thread_id or str(obj.get("thread_id") or "") == thread_id))
            if match_pid or (pid <= 0 and (match_key or match_agy or match_tid)):
                to_del.append(sid)
        if to_del:
            con.executemany(
                "DELETE FROM source_versions WHERE source_client = 'active_codex_exec_pid' AND session_id = ?",
                [(s,) for s in to_del],
            )
            con.commit()
    except Exception:
        pass
    finally:
        if own_con is not None:
            own_con.close()


def _find_active_codex_exec_pids(
    bridge_con: sqlite3.Connection,
    agy_id: str = "",
    codex_tid: str = "",
) -> list[tuple[str, dict[str, Any]]]:
    clean_a = (agy_id or "").strip()
    clean_t = (codex_tid or "").strip()
    if not clean_a and not clean_t:
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    try:
        rows = bridge_con.execute(
            "SELECT session_id, source_marker, total_turns, updated_at FROM source_versions WHERE source_client = 'active_codex_exec_pid'"
        ).fetchall()
        for r in rows:
            sid = str(r["session_id"] or "")
            try:
                obj = json.loads(str(r["source_marker"] or "{}"))
                if not isinstance(obj, dict):
                    obj = {}
            except Exception:
                obj = {}
            if "pid" not in obj and int(r["total_turns"] or 0) > 0:
                obj["pid"] = int(r["total_turns"])
            if "started_at" not in obj:
                obj["started_at"] = int(r["updated_at"] or 0)
            if (
                (clean_a and (sid == clean_a or str(obj.get("agy_id") or "") == clean_a))
                or (clean_t and (sid == clean_t or str(obj.get("thread_id") or "") == clean_t))
            ):
                out.append((sid, obj))
    except Exception:
        pass
    return out


def _save_active_codex_fork(
    bridge_con: sqlite3.Connection | None,
    fork_id: str,
    agy_id: str = "",
    main_tid: str = "",
) -> None:
    fid = (fork_id or "").strip()
    if not fid:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        payload = json.dumps({"fork_id": fid, "agy_id": (agy_id or "").strip(), "main_tid": (main_tid or "").strip()}, ensure_ascii=False, separators=(",", ":"))
        con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('active_codex_fork', ?, ?, 1, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = 1,
                updated_at = excluded.updated_at
            """,
            (fid, payload, now_ts()),
        )
        con.commit()
    except Exception:
        pass
    finally:
        if own_con is not None:
            own_con.close()


def _clear_active_codex_fork(bridge_con: sqlite3.Connection | None, fork_id: str) -> None:
    fid = (fork_id or "").strip()
    if not fid:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        con.execute("DELETE FROM source_versions WHERE source_client = 'active_codex_fork' AND session_id = ?", (fid,))
        con.commit()
    except Exception:
        pass
    finally:
        if own_con is not None:
            own_con.close()


def _record_agy_cancel_signal(
    bridge_con: sqlite3.Connection | None,
    agy_id: str = "",
    codex_tid: str = "",
    reason: str = "agy_stop",
) -> None:
    keys = [k for k in dict.fromkeys([(agy_id or "").strip(), (codex_tid or "").strip()]) if k]
    if not keys:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        ts = now_ts()
        ts_ms = int(time.time() * 1000)
        marker = json.dumps({"reason": reason, "ts_ms": ts_ms, "agy_id": (agy_id or "").strip(), "codex_tid": (codex_tid or "").strip()}, ensure_ascii=False, separators=(",", ":"))
        for k in keys:
            con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('agy_cancel_signal', ?, ?, 1, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    total_turns = 1,
                    updated_at = excluded.updated_at
                """,
                (k, marker, ts),
            )
        con.commit()
    except Exception as exc:
        log_err(f"Warning: _record_agy_cancel_signal failed: {exc}")
    finally:
        if own_con is not None:
            own_con.close()


def _clear_agy_cancel_signal(
    bridge_con: sqlite3.Connection | None,
    agy_id: str = "",
    codex_tid: str = "",
) -> None:
    keys = [k for k in dict.fromkeys([(agy_id or "").strip(), (codex_tid or "").strip()]) if k]
    if not keys:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        con.executemany(
            "DELETE FROM source_versions WHERE source_client = 'agy_cancel_signal' AND session_id = ?",
            [(k,) for k in keys],
        )
        con.commit()
    except Exception:
        pass
    finally:
        if own_con is not None:
            own_con.close()


def _check_agy_cancel_signal_since(agy_id: str, codex_tid: str, start_ms: int) -> str:
    keys = [k for k in dict.fromkeys([(agy_id or "").strip(), (codex_tid or "").strip()]) if k]
    if not keys:
        return ""
    _sync_runtime_paths_from_env()
    con_ro = open_ro_sqlite(BRIDGE_DB)
    if con_ro is None:
        return ""
    try:
        placeholders = ",".join("?" for _ in keys)
        rows = con_ro.execute(
            f"SELECT source_marker, updated_at FROM source_versions WHERE source_client = 'agy_cancel_signal' AND session_id IN ({placeholders})",
            tuple(keys),
        ).fetchall()
        start_epoch = max(0, int(start_ms // 1000))
        for r in rows:
            upd = int(r["updated_at"] or 0)
            sig_ms = 0
            rsn = "agy_cancel_signal"
            try:
                obj = json.loads(str(r["source_marker"] or "{}"))
                if isinstance(obj, dict):
                    sig_ms = int(obj.get("ts_ms") or 0)
                    rsn = str(obj.get("reason") or rsn)
            except Exception:
                pass
            if (sig_ms > 0 and sig_ms >= start_ms - 500) or (sig_ms <= 0 and upd >= start_epoch):
                return f"agy_cancel_signal:{rsn}"
    except Exception:
        return ""
    finally:
        con_ro.close()
    return ""


def _extract_agy_conv_run_state(g_conv: Any) -> str:
    if not isinstance(g_conv, dict):
        return ""
    for sub_k in ("state", "conversation"):
        sub = g_conv.get(sub_k)
        if isinstance(sub, dict) and sub.get("runState"):
            return str(sub["runState"]).strip()
    if g_conv.get("runState"):
        return str(g_conv["runState"]).strip()
    return ""


class _AgyTurnCancelMonitor:
    """Fast non-blocking cancellation monitor checking MCP cancel_event, SQLite agy_cancel_signal, and live LS runState."""

    def __init__(
        self,
        agy_id: str = "",
        codex_tid: str = "",
        start_ms: int = 0,
        started_at: int = 0,
        tls_cancel_event: threading.Event | None = None,
        sess_cancel_event: threading.Event | None = None,
        initial_saw_running: bool = False,
        bridge_con: sqlite3.Connection | None = None,
    ) -> None:
        self.agy_id = (agy_id or "").strip()
        self.codex_tid = (codex_tid or "").strip()
        eff_ms = int(start_ms) if start_ms else (int(started_at) * 1000 if started_at else int(time.time() * 1000))
        self.start_ms = eff_ms
        self.tls_cancel_event = tls_cancel_event
        self.sess_cancel_event = sess_cancel_event
        self.saw_agy_running = bool(initial_saw_running)
        self._last_db_chk = 0.0
        self._last_ls_chk = 0.0
        self._ls_backoff_until = 0.0
        self.ls_addr = ""
        self.csrf_token = ""
        if self.agy_id:
            env_a = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
            env_t = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
            if env_a and env_t:
                self.ls_addr, self.csrf_token = (env_a, env_t)
            else:
                try:
                    self.ls_addr, self.csrf_token = _resolve_agy_ls_conn(bridge_con)
                except Exception:
                    self.ls_addr, self.csrf_token = ("", "")

    def check(self) -> str:
        return self.poll(force_db=True, force_ls=True)

    def poll(self, force_db: bool = False, force_ls: bool = False) -> str:
        if self.tls_cancel_event is not None and self.tls_cancel_event.is_set():
            return "mcp_notifications_cancelled"
        if self.sess_cancel_event is not None and self.sess_cancel_event.is_set():
            return "exec_session_cancelled"
        now_m = time.monotonic()
        if force_db or (now_m - self._last_db_chk) >= 0.2:
            self._last_db_chk = now_m
            sig = _check_agy_cancel_signal_since(self.agy_id, self.codex_tid, self.start_ms)
            if sig:
                return sig
        if self.agy_id and now_m >= self._ls_backoff_until and (force_ls or (now_m - self._last_ls_chk) >= 0.5):
            self._last_ls_chk = now_m
            if not (self.ls_addr and self.csrf_token):
                env_a = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
                env_t = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
                if env_a and env_t:
                    self.ls_addr, self.csrf_token = (env_a, env_t)
            if self.ls_addr and self.csrf_token and not _is_unreachable_dummy_ls_addr(self.ls_addr):
                try:
                    g_conv = call_agy_conversation_service(
                        "GetConversation", {"conversationId": self.agy_id}, self.ls_addr, self.csrf_token, timeout=0.45
                    )
                    run_st = _extract_agy_conv_run_state(g_conv)
                    if run_st == "RUN_STATE_RUNNING":
                        self.saw_agy_running = True
                    elif run_st == "RUN_STATE_CANCELLING":
                        return "ls_run_state:RUN_STATE_CANCELLING"
                    elif self.saw_agy_running and run_st == "RUN_STATE_IDLE":
                        return "ls_run_state:RUN_STATE_IDLE"
                except Exception as exc_ls:
                    if " HTTP " not in str(exc_ls):
                        self._ls_backoff_until = now_m + 10.0
        return ""


def _save_active_codex_turn(bridge_con: sqlite3.Connection | None, thread_id: str, info: dict[str, Any]) -> None:
    tid = (thread_id or "").strip()
    if not tid:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('active_codex_turn', ?, ?, 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                updated_at = excluded.updated_at
            """,
            (tid, json.dumps(info, ensure_ascii=False, separators=(",", ":")), now_ts()),
        )
        con.commit()
    except Exception as exc:
        log_err(f"Warning: _save_active_codex_turn failed for {tid}: {exc}")
    finally:
        if own_con is not None:
            own_con.close()


def _load_active_codex_turn(bridge_con: sqlite3.Connection | None, thread_id: str, max_age_s: int = 7200) -> dict[str, Any] | None:
    tid = (thread_id or "").strip()
    if not tid:
        return None
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        row = con.execute(
            "SELECT source_marker, updated_at FROM source_versions WHERE source_client = 'active_codex_turn' AND session_id = ?",
            (tid,),
        ).fetchone()
        if not row:
            return None
        if (now_ts() - int(row["updated_at"] or 0)) > max_age_s:
            con.execute("DELETE FROM source_versions WHERE source_client = 'active_codex_turn' AND session_id = ?", (tid,))
            con.commit()
            return None
        obj = json.loads(str(row["source_marker"] or "{}"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None
    finally:
        if own_con is not None:
            own_con.close()


def _clear_active_codex_turn(bridge_con: sqlite3.Connection | None, thread_id: str) -> None:
    tid = (thread_id or "").strip()
    if not tid:
        return
    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con
        con.execute("DELETE FROM source_versions WHERE source_client = 'active_codex_turn' AND session_id = ?", (tid,))
        con.commit()
    except Exception:
        pass
    finally:
        if own_con is not None:
            own_con.close()


def _run_via_codex_queue_and_tail_rollout(
    runner_prefix: list[str],
    cwd_path: Path,
    target_tid: str,
    effective_prompt: str,
    timeout_s: int,
    emit_fn: Any,
    elapsed_fn: Any,
    include_resume_flag: bool = False,
    bridge_con: sqlite3.Connection | None = None,
    skip_inflight_mark: bool = False,
    prompt_hash: str = "",
    agy_id: str = "",
) -> dict[str, Any]:
    """Queue into an open Codex Desktop session and tail its rollout JSONL in non-destructive wait windows."""
    with _ACTIVE_QUEUE_WATCHDOGS_LOCK:
        prev_qwd = _ACTIVE_QUEUE_WATCHDOGS.pop(target_tid, None)
        if isinstance(prev_qwd, dict) and isinstance(prev_qwd.get("stop_event"), threading.Event):
            prev_qwd["stop_event"].set()
    tls_ev_q = _update_tls_inflight_ctx(agy_id=agy_id, codex_tid=target_tid)
    segs = _list_rollout_segments(target_tid, bridge_con=bridge_con)
    rollout_file = segs[-1] if segs else None
    size_at_entry = rollout_file.stat().st_size if (rollout_file and rollout_file.exists()) else 0

    is_await_cmd = effective_prompt.strip() in ("__AWAIT__", "__AWAIT_ACTIVE_TURN__")
    rollout_state = _get_codex_rollout_turn_state(target_tid, rollout_file)
    saved_turn = _load_active_codex_turn(bridge_con, target_tid)
    same_prompt_active = bool(
        saved_turn and prompt_hash and str(saved_turn.get("prompt_hash") or "") == prompt_hash
    )
    attach_existing = is_await_cmd or bool(rollout_state.get("in_progress")) or same_prompt_active
    turn_start_ms_q = (
        int(saved_turn.get("started_ms") or (int(saved_turn.get("started_at") or now_ts()) * 1000))
        if (attach_existing and saved_turn)
        else int(time.time() * 1000)
    )
    if not attach_existing:
        _clear_agy_cancel_signal(bridge_con, agy_id=agy_id, codex_tid=target_tid)

    q_stdout = ""
    q_stderr = ""
    if attach_existing:
        if saved_turn and isinstance(saved_turn.get("start_offset"), int) and int(saved_turn["start_offset"]) >= 0:
            start_offset = min(int(saved_turn["start_offset"]), size_at_entry)
        elif int(rollout_state.get("last_turn_start_offset") or -1) >= 0:
            start_offset = int(rollout_state["last_turn_start_offset"])
        else:
            start_offset = max(0, size_at_entry - 65536)
        emit_fn(
            f"[{elapsed_fn()}] 🔄 检测到 ChatGPT/Codex 正在执行或思考当前轮次，挂载持续监听（不重复投递）..."
        )
    else:
        start_offset = size_at_entry
        emit_fn(
            f"[{elapsed_fn()}] ⚡ 会话已在 Codex 桌面端打开 (active writer)，直走队列直投 + 实时监听桌面端输出..."
        )
        if not skip_inflight_mark:
            _mark_codex_queue_inflight(bridge_con, target_tid)

        q_cmd = [
            *runner_prefix,
            "queue",
            "-C",
            str(cwd_path),
            "--thread",
            target_tid,
            "--message",
            effective_prompt,
        ]
        if include_resume_flag:
            q_cmd.append("--resume")
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"
        _commit_if_in_transaction(bridge_con)

        q_proc = subprocess.run(
            q_cmd,
            cwd=str(cwd_path),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=max(15, min(60, timeout_s)),
            env=child_env,
        )
        q_stdout = (q_proc.stdout or "").strip()
        q_stderr = (q_proc.stderr or "").strip()
        queued_ok = q_proc.returncode == 0 or ("Queued message" in q_stdout)
        if not queued_ok:
            return {
                "ok": False,
                "status": "aborted",
                "in_progress": False,
                "aborted": True,
                "returncode": q_proc.returncode,
                "timed_out": False,
                "reasoning_steps": [],
                "agent_messages": [],
                "file_changes": [],
                "commands_run": [],
                "errors": [f"codex queue fallback failed: {q_stderr or q_stdout}"],
                "final_reply": "",
                "stderr_tail": q_stderr,
                "last_activity": "队列投递失败",
            }
        _save_active_codex_turn(
            bridge_con,
            target_tid,
            {
                "start_offset": start_offset,
                "prompt_hash": prompt_hash,
                "started_at": now_ts(),
                "started_ms": turn_start_ms_q,
                "agy_id": agy_id,
                "turn_id": "",
            },
        )
        if q_stdout:
            emit_fn(f"[{elapsed_fn()}] 📬 {q_stdout}")

    reasoning_steps: list[str] = []
    agent_messages: list[str] = []
    file_changes: list[str] = []
    commands_run: list[str] = []
    errors: list[str] = []
    final_reply = ""
    new_turn_id = str((saved_turn or {}).get("turn_id") or rollout_state.get("turn_id") or "")
    aborted = False
    completed = False
    timed_out = False
    pos = start_offset
    buf = ""
    last_activity = "⏳ 等待 ChatGPT/Codex 响应（可能处于深度思考或工具调用中）..."
    last_lock_true_ts = time.monotonic()
    last_heartbeat_check = time.monotonic()
    last_cancel_check_q = 0.0
    cancel_mon_q = _AgyTurnCancelMonitor(
        agy_id=agy_id,
        codex_tid=target_tid,
        start_ms=turn_start_ms_q,
        tls_cancel_event=tls_ev_q,
        initial_saw_running=bool((saved_turn or {}).get("saw_agy_running")),
        bridge_con=bridge_con,
    )
    cancel_mon_q.poll(force_ls=True)
    deadline = time.perf_counter() + timeout_s
    _commit_if_in_transaction(bridge_con)

    while time.perf_counter() < deadline:
        if rollout_file is None or not rollout_file.exists():
            segs_now = _list_rollout_segments(target_tid, bridge_con=bridge_con)
            if segs_now:
                rollout_file = segs_now[-1]
                pos = 0
        if rollout_file is not None and rollout_file.exists():
            size_now = rollout_file.stat().st_size
            if size_now > pos:
                with rollout_file.open("r", encoding="utf-8", errors="replace") as rf:
                    rf.seek(pos)
                    chunk = rf.read()
                    pos = rf.tell()
                buf += chunk
                lines = buf.splitlines(keepends=True)
                if lines and not lines[-1].endswith("\n"):
                    buf = lines.pop()
                else:
                    buf = ""

                for raw in lines:
                    s = raw.strip()
                    if not s or not s.startswith("{"):
                        continue
                    try:
                        obj = json.loads(s)
                    except Exception:
                        continue
                    el = elapsed_fn()
                    top_type = obj.get("type")
                    pay = obj.get("payload")
                    if not isinstance(pay, dict):
                        continue
                    pt = pay.get("type")

                    # Track response_item events as live thinking/tool activity heartbeats
                    if top_type == "response_item":
                        if pt == "reasoning":
                            last_activity = "🧠 ChatGPT 正在深度思考 (reasoning)..."
                        elif pt in ("function_call", "custom_tool_call"):
                            fn_name = str(pay.get("name") or "tool")
                            last_activity = f"🔧 ChatGPT 正在调用工具: {fn_name}"
                        elif pt in ("function_call_output", "custom_tool_call_output"):
                            last_activity = "📥 工具执行完成，继续思考/分析..."
                        elif pt == "message" and pay.get("role") == "assistant":
                            last_activity = "✍️ ChatGPT 正在撰写回复..."
                        continue

                    if top_type != "event_msg":
                        continue

                    if pt == "task_started":
                        tid_ev = str(pay.get("turn_id") or "")
                        if tid_ev and (not new_turn_id or not attach_existing or tid_ev == rollout_state.get("turn_id")):
                            new_turn_id = tid_ev
                            last_activity = f"🆔 Turn `{new_turn_id}` 执行中"
                            emit_fn(f"[{el}] 🆔 Codex 桌面端开始执行Turn: `{new_turn_id}`")
                            _save_active_codex_turn(
                                bridge_con,
                                target_tid,
                                {
                                    "start_offset": start_offset,
                                    "prompt_hash": prompt_hash or str((saved_turn or {}).get("prompt_hash") or ""),
                                    "started_at": int((saved_turn or {}).get("started_at") or now_ts()),
                                    "started_ms": turn_start_ms_q,
                                    "agy_id": agy_id,
                                    "saw_agy_running": cancel_mon_q.saw_agy_running,
                                    "turn_id": new_turn_id,
                                },
                            )
                    elif pt in ("agent_reasoning", "agent_reasoning_delta"):
                        last_activity = "🧠 ChatGPT 正在连续推理中..."
                    elif pt == "item_started":
                        it = pay.get("item") if isinstance(pay.get("item"), dict) else {}
                        itype = str(it.get("type") or "").lower()
                        if itype == "commandexecution":
                            raw_cmd = it.get("command")
                            cmd_s = " ".join(str(x) for x in raw_cmd) if isinstance(raw_cmd, list) else str(raw_cmd or "")
                            last_activity = f"▶️ 正在执行命令: {truncate_text(cmd_s, 120)}"
                    elif pt == "item_completed":
                        ev_tid = str(pay.get("turn_id") or "")
                        if new_turn_id and ev_tid and ev_tid != new_turn_id:
                            continue
                        it = pay.get("item")
                        if not isinstance(it, dict):
                            continue
                        itype = str(it.get("type") or "").lower()
                        if itype == "reasoning":
                            rtxt = _extract_text_from_content(it.get("summary_text") or it.get("content") or it.get("text"))
                            if rtxt:
                                reasoning_steps.append(rtxt)
                                last_activity = f"🧠 思考进展: {truncate_text(' '.join(rtxt.split()), 120)}"
                                emit_fn(f"[{el}] 🧠 Codex 思考:\n{truncate_text(rtxt, 1500)}")
                        elif itype == "agentmessage":
                            atxt = (it.get("text") or "").strip() or _extract_text_from_content(it.get("content"))
                            if atxt:
                                agent_messages.append(atxt)
                                last_activity = f"💬 输出进展: {truncate_text(' '.join(atxt.split()), 120)}"
                                if str(it.get("phase") or "") != "final_answer":
                                    emit_fn(f"[{el}] 💬 Codex 进展: {truncate_text(atxt, 1500)}")
                        elif itype == "filechange":
                            pairs = _parse_file_change_item(it)
                            for k, fp in pairs:
                                file_changes.append(f"{k}:{fp}")
                            if pairs:
                                last_activity = f"📝 已修改文件 ({len(pairs)} 项)"
                                emit_fn(f"[{el}] 📝 文件改动: {', '.join(f'{k}:{fp}' for k, fp in pairs)}")
                        elif itype == "contextcompaction":
                            last_activity = "🧹 正在压缩上下文..."
                            emit_fn(f"[{el}] 🧹 Codex 桌面端正在压缩长上下文 (ContextCompaction)...")
                        elif itype == "commandexecution":
                            raw_cmd = it.get("command")
                            cmd_s = " ".join(str(x) for x in raw_cmd) if isinstance(raw_cmd, list) else str(raw_cmd or "")
                            code = it.get("exit_code") if "exit_code" in it else it.get("exitCode")
                            commands_run.append(f"exit={code} | {cmd_s}")
                            last_activity = f"💻 命令完成 (exit={code}): {truncate_text(cmd_s, 100)}"
                            emit_fn(f"[{el}] 💻 命令完成 (exit={code}): {cmd_s}")
                        elif itype == "subagentactivity":
                            last_activity = "🤝 子代理运行中..."
                    elif pt in ("turn_aborted", "task_aborted"):
                        ev_tid = str(pay.get("turn_id") or "")
                        if new_turn_id and ev_tid and ev_tid != new_turn_id:
                            continue
                        reason = str(pay.get("reason") or pay.get("message") or "Turn aborted by ChatGPT/Codex")
                        errors.append(f"ChatGPT terminal abort ({pt}): {reason}")
                        last_activity = f"🛑 ChatGPT 发送终止信号 ({pt}): {reason}"
                        emit_fn(f"[{el}] {last_activity}")
                        aborted = True
                        break
                    elif pt == "error" and pay.get("will_retry") is False:
                        emsg = str(pay.get("message") or "Codex error")
                        errors.append(emsg)
                        last_activity = f"❌ Codex 错误: {emsg}"
                        emit_fn(f"[{el}] {last_activity}")
                    elif pt == "task_complete":
                        ev_tid = str(pay.get("turn_id") or "")
                        if new_turn_id and ev_tid and ev_tid != new_turn_id:
                            continue
                        final_reply = (pay.get("last_agent_message") or "").strip()
                        if not final_reply and agent_messages:
                            final_reply = agent_messages[-1]
                        if final_reply:
                            emit_fn(f"[{el}] ✅ Codex 桌面端最终回复:\n{final_reply}")
                        completed = True
                        break
                if completed or aborted:
                    break

        now_m = time.monotonic()
        if (tls_ev_q is not None and tls_ev_q.is_set()) or (now_m - last_cancel_check_q >= 0.35):
            last_cancel_check_q = now_m
            cancel_rsn_q = cancel_mon_q.poll()
            if cancel_rsn_q:
                _interrupt_codex_execution_for_session(
                    bridge_con,
                    agy_id=agy_id,
                    codex_tid=target_tid,
                    expected_turn_id=new_turn_id,
                    reason=cancel_rsn_q,
                )
                errors.append(f"Execution interrupted ({cancel_rsn_q})")
                last_activity = f"🛑 已同步终止 Codex 桌面端轮次 ({cancel_rsn_q})"
                emit_fn(f"[{elapsed_fn()}] {last_activity}")
                aborted = True
                break
        if now_m - last_heartbeat_check >= 1.0:
            last_heartbeat_check = now_m
            if is_codex_thread_writer_locked(target_tid):
                last_lock_true_ts = now_m
            elif new_turn_id and (now_m - last_lock_true_ts) > 5.0:
                errors.append("Codex writer lock released unexpectedly without task_complete")
                last_activity = "🛑 Codex 桌面端写入锁已释放且未收到完成信号，判定为终端终止"
                emit_fn(f"[{elapsed_fn()}] {last_activity}")
                aborted = True
                break

        time.sleep(0.025)

    if completed:
        _clear_active_codex_turn(bridge_con, target_tid)
        return {
            "ok": True,
            "status": "completed",
            "in_progress": False,
            "aborted": False,
            "turn_id": new_turn_id,
            "last_activity": "completed",
            "returncode": 0,
            "timed_out": False,
            "reasoning_steps": reasoning_steps,
            "agent_messages": agent_messages,
            "file_changes": file_changes,
            "commands_run": commands_run,
            "errors": errors,
            "final_reply": final_reply,
            "stderr_tail": q_stderr,
        }

    if aborted:
        _clear_active_codex_turn(bridge_con, target_tid)
        return {
            "ok": False,
            "status": "aborted",
            "in_progress": False,
            "aborted": True,
            "turn_id": new_turn_id,
            "last_activity": last_activity,
            "returncode": 1,
            "timed_out": False,
            "reasoning_steps": reasoning_steps,
            "agent_messages": agent_messages,
            "file_changes": file_changes,
            "commands_run": commands_run,
            "errors": errors,
            "final_reply": final_reply or (agent_messages[-1] if agent_messages else ""),
            "stderr_tail": q_stderr,
        }

    # Window elapsed without completion/abort while Codex is still alive -> return non-destructive in_progress heartbeat
    if is_codex_thread_writer_locked(target_tid) or _is_codex_thread_turn_in_progress(target_tid, rollout_file):
        _save_active_codex_turn(
            bridge_con,
            target_tid,
            {
                "start_offset": start_offset,
                "prompt_hash": prompt_hash or str((saved_turn or {}).get("prompt_hash") or ""),
                "started_at": int((saved_turn or {}).get("started_at") or now_ts()),
                "started_ms": turn_start_ms_q,
                "agy_id": agy_id,
                "saw_agy_running": cancel_mon_q.saw_agy_running,
                "turn_id": new_turn_id,
            },
        )
        if agy_id or cancel_mon_q.saw_agy_running:
            _spawn_orphan_queue_watchdog(
                target_tid=target_tid,
                agy_id=agy_id,
                turn_id=new_turn_id,
                start_ms=turn_start_ms_q,
                saw_agy_running=cancel_mon_q.saw_agy_running,
                ls_addr=cancel_mon_q.ls_addr,
                csrf_token=cancel_mon_q.csrf_token,
            )
        emit_fn(f"[{elapsed_fn()}] ⏳ 等待窗结束，ChatGPT/Codex 仍在运行（{last_activity}），安全挂起等待下个窗口续听")
        return {
            "ok": True,
            "status": "running",
            "in_progress": True,
            "aborted": False,
            "turn_id": new_turn_id,
            "last_activity": last_activity,
            "returncode": 0,
            "timed_out": False,
            "reasoning_steps": reasoning_steps,
            "agent_messages": agent_messages,
            "file_changes": file_changes,
            "commands_run": commands_run,
            "errors": errors,
            "final_reply": "",
            "stderr_tail": q_stderr,
        }

    _clear_active_codex_turn(bridge_con, target_tid)
    timed_out = True
    errors.append(f"Timed out waiting for Codex Desktop completion after {timeout_s}s (writer not active)")
    emit_fn(f"[{elapsed_fn()}] ⏱️ Codex 桌面端写入锁未活跃且超时 ({timeout_s}s)")
    return {
        "ok": False,
        "status": "aborted",
        "in_progress": False,
        "aborted": True,
        "turn_id": new_turn_id,
        "last_activity": last_activity,
        "returncode": 1,
        "timed_out": True,
        "reasoning_steps": reasoning_steps,
        "agent_messages": agent_messages,
        "file_changes": file_changes,
        "commands_run": commands_run,
        "errors": errors,
        "final_reply": final_reply,
        "stderr_tail": q_stderr,
    }


def _post_codex_run_sync_worker(
    cwd_str: str,
    parsed_tid: str,
    agy_id: str,
    target_tid: str,
    auto_inject_agy_context: bool,
    delta_info: dict[str, Any],
    built: dict[str, Any],
    used_queue_fallback: bool,
    prompt_preview: str,
    reply_preview: str,
    file_changes: list[str],
    own_con: sqlite3.Connection | None = None,
) -> None:
    con = own_con
    should_close = False
    try:
        if con is None:
            con = init_bridge_db()
            should_close = True
        if delta_info.get("text"):
            _set_watermark(
                con,
                "codex",
                parsed_tid,
                "antigravity",
                delta_info.get("agy_conversation_id") or "__workspace__",
                int(delta_info.get("max_turn_index") or 0),
                int(delta_info.get("max_mem_ts") or 0),
                str(delta_info.get("max_turn_hash") or ""),
            )
        elif not auto_inject_agy_context and agy_id:
            try:
                compute_agy_to_codex_delta(con, cwd_str, parsed_tid, agy_id, advance_watermark=True)
            except Exception:
                pass
        try:
            cingest = ingest_codex_thread_turns(con, parsed_tid, cwd_str, force=True)
            if agy_id:
                _set_watermark(
                    con,
                    "antigravity",
                    agy_id,
                    "codex",
                    parsed_tid,
                    int(cingest.get("total_turns") or 0),
                    now_ts(),
                    str(cingest.get("last_turn_hash") or ""),
                )
        except Exception as exc:
            log_err(f"Warning: post-run Codex ledger ingest failed: {exc}")

        if target_tid:
            try:
                maybe_sync_session_lifecycle(con, cwd_str, min_interval_s=0)
            except Exception:
                pass
        record_event(
            con,
            workspace=cwd_str,
            source_client="antigravity->codex",
            event_type="codex_run_queue_fallback" if used_queue_fallback else "codex_run",
            codex_thread_id=parsed_tid,
            agy_conversation_id=agy_id,
            summary=f"[{built['resolved_model'] or 'default'}/{built['resolved_effort'] or 'default'}] Prompt: {prompt_preview} | Reply: {reply_preview}",
            details="\n".join(file_changes[:20]),
        )
    except Exception as exc:
        log_err(f"Warning: async post-codex-run sync failed: {exc}")
    finally:
        if should_close and con is not None:
            con.close()


def run_codex_exec(
    cwd: str,
    prompt: str,
    thread_id: str | None = None,
    agy_conversation_id: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    sandbox: str | None = None,
    create_new: bool = False,
    timeout_seconds: int = 300,
    ephemeral: bool = False,
    auto_inject_agy_context: bool = False,
    stream_stdout: bool = False,
    bridge_con: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    cwd_path = Path(strip_win_extended_prefix(cwd))
    if not cwd_path.exists():
        raise ValueError(f"Workspace directory does not exist: {cwd}")

    sandbox_val = (sandbox or DEFAULT_SANDBOX or "workspace-write").strip()
    if sandbox_val not in ALLOWED_SANDBOXES:
        raise ValueError(f"Invalid sandbox '{sandbox_val}'. Must be one of {sorted(ALLOWED_SANDBOXES)}")

    target_tid = (thread_id or "").strip()
    raw_agy_id = (agy_conversation_id or "").strip()
    agy_id = (_agy_parent_conversation_id(raw_agy_id) or raw_agy_id) if raw_agy_id else ""
    if not target_tid and not create_new and bridge_con is not None:
        if agy_id:
            # v3.9.9: NEVER fall back to another session's workspace-default thread (agy_conversation_id == '')
            target_tid = _resolve_partner_codex_id(bridge_con, str(cwd_path), agy_id, isolate_owned_mirrors=True)
        else:
            binding = lookup_binding(bridge_con, str(cwd_path), "")
            if binding:
                target_tid = binding["codex_thread_id"]
                if not agy_id and binding.get("agy_conversation_id"):
                    agy_id = str(binding["agy_conversation_id"])

    is_await_cmd = (prompt or "").strip() in ("__AWAIT__", "__AWAIT_ACTIVE_TURN__")
    tls_cancel_ev = _update_tls_inflight_ctx(agy_id=agy_id, codex_tid=target_tid)
    if not is_await_cmd:
        _clear_agy_cancel_signal(bridge_con, agy_id=agy_id, codex_tid=target_tid)
    prior_codex_delta: dict[str, Any] = {"turns_count": 0, "user_markdown": "", "text": ""}
    if not ephemeral and not is_await_cmd and target_tid and bridge_con is not None:
        eff_agy_id = agy_id or _resolve_partner_agy_id(bridge_con, str(cwd_path), target_tid, "")
        if eff_agy_id:
            try:
                prior_codex_delta = compute_codex_to_agy_delta(
                    bridge_con, str(cwd_path), eff_agy_id, advance_watermark=True, max_chars=12000
                )
            except Exception as exc:
                log_err(f"Warning: pre-run prior_codex_delta failed: {exc}")

    delta_info: dict[str, Any] = {"text": "", "turns_count": 0, "memories_count": 0, "agy_conversation_id": agy_id}
    effective_prompt = prompt
    if (
        auto_inject_agy_context
        and not is_await_cmd
        and not ephemeral
        and target_tid
        and bridge_con is not None
    ):
        try:
            delta_info = compute_agy_to_codex_delta(
                bridge_con,
                str(cwd_path),
                target_tid,
                agy_id,
                advance_watermark=False,
                exclude_incomplete_user_only=True,
                max_chars=12000,
            )
            if delta_info.get("text"):
                effective_prompt = f"{delta_info['text']}\n\n---\n[当前 Antigravity 委派指令]\n{prompt}"
        except Exception as exc:
            log_err(f"Warning: auto_inject_agy_context skipped: {exc}")

    runner_prefix, _ = resolve_codex_runner()
    req_timeout = int(timeout_seconds or (120 if not stream_stdout else 300))
    timeout_s = max(1, min(req_timeout, 120)) if not stream_stdout else max(15, min(req_timeout, 900))
    prompt_hash = "" if is_await_cmd else _turn_content_hash((prompt or "").strip(), "")
    exec_session_key = target_tid or agy_id or "__default__"

    TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    live_log_path = TRANSCRIPTS_DIR / f"live_stream_{target_tid or 'new'}.md"
    live_latest_path = TRANSCRIPTS_DIR / "live_stream_latest.md"
    stream_timeline: list[str] = []

    def _emit_stream(msg: str, fh1: Any, fh2: Any) -> None:
        stream_timeline.append(msg)
        for fh in (fh1, fh2):
            if fh is not None:
                try:
                    fh.write(msg + "\n")
                    fh.flush()
                except Exception:
                    pass
        if stream_stdout:
            sys.stdout.write(msg + "\n")
            sys.stdout.flush()

    built = build_codex_exec_command(
        runner_prefix=runner_prefix,
        cwd_path=cwd_path,
        target_tid=target_tid,
        sandbox_val=sandbox_val,
        last_msg_file=live_log_path,  # placeholder for build_codex_exec_command signature; updated below if launching
        model=model,
        reasoning_effort=reasoning_effort,
        ephemeral=ephemeral,
    )
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"

    t0 = time.perf_counter()

    def _elapsed() -> str:
        dt_s = max(0.0, time.perf_counter() - t0)
        mm, ss = divmod(dt_s, 60.0)
        return f"{int(mm):02d}:{ss:04.1f}"

    parsed_tid = target_tid
    reasoning_steps: list[str] = []
    agent_messages: list[str] = []
    file_changes: list[str] = []
    commands_run: list[str] = []
    errors: list[str] = []
    usage_info: dict[str, Any] = {}
    timed_out = False
    in_progress_flag = False
    aborted_flag = False
    status_val = "completed"
    last_activity = ""
    turn_id_val = ""
    used_queue_fallback = False
    rc = 0
    final_reply = ""
    stderr_full = ""
    rollout_sync_res: dict[str, Any] = {"pending_turns": 0}
    if not ephemeral and target_tid and bridge_con is not None:
        try:
            rollout_sync_res = sync_agy_turns_to_codex_rollout(
                bridge_con, str(cwd_path), target_tid, agy_id
            )
        except Exception as exc:
            log_err(f"Warning: pre-run sync_agy_turns_to_codex_rollout failed: {exc}")

    pre_locked = bool(target_tid and not ephemeral and is_codex_thread_writer_locked(target_tid))
    has_pending_agy = int(rollout_sync_res.get("pending_turns") or 0) > 0

    existing_exec_sess: dict[str, Any] | None = None
    if not stream_stdout and not pre_locked:
        with _ACTIVE_EXEC_LOCK:
            cand = _ACTIVE_EXEC_SESSIONS.get(exec_session_key)
            if cand is not None and (is_await_cmd or (prompt_hash and cand.get("prompt_hash") == prompt_hash)):
                existing_exec_sess = cand

    with live_log_path.open("w", encoding="utf-8") as fh_tid, live_latest_path.open("w", encoding="utf-8") as fh_lat:
        if not is_await_cmd and int(prior_codex_delta.get("turns_count") or 0) > 0 and prior_codex_delta.get("user_markdown"):
            _emit_stream(
                "🔄 [检测到此前在 Codex 桌面端直接进行的问答，已自动同步至本会话]\n"
                + str(prior_codex_delta["user_markdown"]),
                fh_tid,
                fh_lat,
            )

        header_line = (
            f"[{_elapsed()}] 🔗 连接 Codex 会话: thread={target_tid or '(new)'} | "
            f"model={built['resolved_model'] or 'default'} ({built['model_source']}) | "
            f"effort={built['resolved_effort'] or 'default'} ({built['effort_source']}) | "
            f"sandbox={sandbox_val} | "
            f"auto_injected_agy_turns={int(delta_info.get('turns_count') or 0)}, "
            f"memories={int(delta_info.get('memories_count') or 0)}"
        )
        _emit_stream(header_line, fh_tid, fh_lat)
        _commit_if_in_transaction(bridge_con)

        if pre_locked:
            used_queue_fallback = True
            fb = _run_via_codex_queue_and_tail_rollout(
                runner_prefix=runner_prefix,
                cwd_path=cwd_path,
                target_tid=target_tid,
                effective_prompt=effective_prompt,
                timeout_s=timeout_s,
                emit_fn=lambda m: _emit_stream(m, fh_tid, fh_lat),
                elapsed_fn=_elapsed,
                include_resume_flag=False,
                bridge_con=bridge_con,
                skip_inflight_mark=has_pending_agy,
                prompt_hash=prompt_hash,
                agy_id=agy_id,
            )
            rc = int(fb["returncode"])
            timed_out = bool(fb["timed_out"])
            in_progress_flag = bool(fb.get("in_progress"))
            aborted_flag = bool(fb.get("aborted"))
            status_val = str(fb.get("status") or ("running" if in_progress_flag else ("aborted" if aborted_flag else "completed")))
            last_activity = str(fb.get("last_activity") or "")
            turn_id_val = str(fb.get("turn_id") or "")
            reasoning_steps.extend(fb["reasoning_steps"])
            agent_messages.extend(fb["agent_messages"])
            file_changes.extend(fb["file_changes"])
            commands_run.extend(fb["commands_run"])
            errors.extend(fb["errors"])
            final_reply = fb["final_reply"] or final_reply
            if fb.get("stderr_tail"):
                stderr_full = fb["stderr_tail"]
        else:
            if existing_exec_sess is not None:
                sess = existing_exec_sess
                with sess["lock"]:
                    sess["attach_seq"] = int(sess.get("attach_seq") or 0) + 1
                    sess["active_waiters"] = int(sess.get("active_waiters") or 0) + 1
                _emit_stream(f"[{_elapsed()}] 🔄 继续监听后台运行中的 Codex CLI 进程...", fh_tid, fh_lat)
            else:
                with tempfile.NamedTemporaryFile(prefix="codex_last_", suffix=".txt", delete=False) as tf:
                    last_msg_file = Path(tf.name)
                built = build_codex_exec_command(
                    runner_prefix=runner_prefix,
                    cwd_path=cwd_path,
                    target_tid=target_tid,
                    sandbox_val=sandbox_val,
                    last_msg_file=last_msg_file,
                    model=model,
                    reasoning_effort=reasoning_effort,
                    ephemeral=ephemeral,
                )
                cmd = built["cmd"]
                popen_kwargs: dict[str, Any] = {}
                if os.name == "nt":
                    popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                else:
                    popen_kwargs["start_new_session"] = True
                spawn_ts = now_ts()
                spawn_ms = int(time.time() * 1000)
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(cwd_path),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=child_env,
                    **popen_kwargs,
                )
                _, proc_create_ft, _ = _get_win_pid_info(proc.pid)
                sess = {
                    "proc": proc,
                    "pid": proc.pid,
                    "agy_id": agy_id,
                    "started_at": spawn_ts,
                    "started_ms": spawn_ms,
                    "create_ft": proc_create_ft,
                    "cancel_event": threading.Event(),
                    "saw_agy_running": False,
                    "active_waiters": 1,
                    "attach_seq": 1,
                    "watchdog_started": False,
                    "aborted_by_interrupt": "",
                    "last_msg_file": last_msg_file,
                    "prompt_hash": prompt_hash,
                    "parsed_tid": target_tid,
                    "reasoning_steps": [],
                    "agent_messages": [],
                    "file_changes": [],
                    "commands_run": [],
                    "errors": [],
                    "usage_info": {},
                    "stderr_chunks": [],
                    "timeline": [],
                    "last_activity": "🚀 已启动 Codex 执行进程...",
                    "turn_completed_seen": False,
                    "turn_failed_seen": False,
                    "rc": None,
                    "events_done": threading.Event(),
                    "lock": threading.Lock(),
                }
                if target_tid or agy_id:
                    _save_active_codex_exec_pid(
                        bridge_con,
                        session_key=target_tid or agy_id,
                        pid=proc.pid,
                        agy_id=agy_id,
                        thread_id=target_tid,
                        started_at=spawn_ts,
                        create_ft=proc_create_ft,
                    )
                if not stream_stdout:
                    with _ACTIVE_EXEC_LOCK:
                        _ACTIVE_EXEC_SESSIONS[exec_session_key] = sess

                def _drain_stderr_sess(s_obj: dict[str, Any]) -> None:
                    p = s_obj["proc"]
                    if p.stderr is None:
                        return
                    try:
                        for chunk in iter(p.stderr.readline, ""):
                            with s_obj["lock"]:
                                s_obj["stderr_chunks"].append(chunk)
                    finally:
                        try:
                            p.stderr.close()
                        except Exception:
                            pass

                def _exec_reader_worker(s_obj: dict[str, Any]) -> None:
                    p = s_obj["proc"]
                    try:
                        if p.stdin is not None:
                            p.stdin.write(effective_prompt)
                            p.stdin.flush()
                            p.stdin.close()
                        if p.stdout is not None:
                            for raw in iter(p.stdout.readline, ""):
                                line = raw.strip()
                                if not line or not line.startswith("{"):
                                    continue
                                try:
                                    ev = json.loads(line)
                                except Exception:
                                    continue
                                ev_type = ev.get("type") or ""
                                el = _elapsed()
                                new_started_tid = ""
                                with s_obj["lock"]:
                                    if ev_type == "thread.started":
                                        s_obj["parsed_tid"] = ev.get("thread_id") or (ev.get("thread") or {}).get("id") or s_obj["parsed_tid"]
                                        new_started_tid = str(s_obj["parsed_tid"] or "")
                                        s_obj["last_activity"] = f"🆔 会话就绪: `{s_obj['parsed_tid']}`"
                                        s_obj["timeline"].append(f"[{el}] {s_obj['last_activity']}")
                                    elif ev_type == "error":
                                        msg = str(ev.get("message") or ev)
                                        s_obj["errors"].append(msg)
                                        s_obj["last_activity"] = f"❌ 错误: {msg}"
                                        s_obj["timeline"].append(f"[{el}] {s_obj['last_activity']}")
                                    elif ev_type == "turn.completed":
                                        if isinstance(ev.get("usage"), dict):
                                            s_obj["usage_info"] = ev["usage"]
                                        s_obj["turn_completed_seen"] = True
                                        s_obj["last_activity"] = "completed"
                                        break
                                    elif ev_type == "turn.failed":
                                        err_obj = ev.get("error") if isinstance(ev.get("error"), dict) else {}
                                        emsg = str(err_obj.get("message") or ev.get("message") or "turn.failed")
                                        s_obj["errors"].append(emsg)
                                        s_obj["turn_failed_seen"] = True
                                        s_obj["last_activity"] = f"🛑 Turn 失败 ({emsg})"
                                        s_obj["timeline"].append(f"[{el}] {s_obj['last_activity']}")
                                        break
                                    elif ev_type in ("item.started", "item.completed", "item.updated"):
                                        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
                                        itype = str(item.get("type") or "").lower()
                                        if ev_type == "item.started":
                                            if itype == "command_execution":
                                                rcmd = item.get("command", "")
                                                s_obj["last_activity"] = f"▶️ 执行命令: {truncate_text(str(rcmd), 120)}"
                                                s_obj["timeline"].append(f"[{el}] {s_obj['last_activity']}")
                                            elif itype == "reasoning":
                                                s_obj["last_activity"] = "🧠 ChatGPT 正在思考 (reasoning)..."
                                            continue
                                        if itype == "reasoning":
                                            rtxt = str(item.get("text") or _extract_text_from_content(item.get("content")) or "").strip()
                                            if rtxt and ev_type == "item.completed":
                                                s_obj["reasoning_steps"].append(rtxt)
                                                s_obj["last_activity"] = f"🧠 思考: {truncate_text(' '.join(rtxt.split()), 120)}"
                                                s_obj["timeline"].append(f"[{el}] 🧠 Codex 思考:\n{truncate_text(rtxt, 1500)}")
                                        elif itype == "agent_message":
                                            atxt = str(item.get("text") or _extract_text_from_content(item.get("content")) or "").strip()
                                            if atxt and ev_type == "item.completed":
                                                s_obj["agent_messages"].append(atxt)
                                                s_obj["last_activity"] = f"💬 输出: {truncate_text(' '.join(atxt.split()), 120)}"
                                                if str(item.get("phase") or "") != "final_answer":
                                                    s_obj["timeline"].append(f"[{el}] 💬 Codex 进展: {truncate_text(atxt, 1500)}")
                                        elif itype == "file_change" and ev_type == "item.completed":
                                            pairs = _parse_file_change_item(item)
                                            for k, fp in pairs:
                                                s_obj["file_changes"].append(f"{k}:{fp}")
                                            if pairs:
                                                desc = ", ".join(f"{k}:{fp}" for k, fp in pairs)
                                                s_obj["timeline"].append(f"[{el}] 📝 文件改动: {desc}")
                                        elif itype == "command_execution" and ev_type == "item.completed":
                                            cmd_s = str(item.get("command") or "")
                                            code = item.get("exit_code")
                                            s_obj["commands_run"].append(f"exit={code} | {cmd_s}")
                                            s_obj["last_activity"] = f"💻 命令完成 (exit={code}): {truncate_text(cmd_s, 100)}"
                                            s_obj["timeline"].append(f"[{el}] {s_obj['last_activity']}")
                                        elif itype == "error" and item.get("message"):
                                            emsg = str(item["message"])
                                            s_obj["errors"].append(emsg)
                                            s_obj["timeline"].append(f"[{el}] ❌ 错误: {emsg}")
                                if new_started_tid and not target_tid:
                                    _save_active_codex_exec_pid(
                                        None,
                                        session_key=new_started_tid,
                                        pid=p.pid,
                                        agy_id=str(s_obj.get("agy_id") or ""),
                                        thread_id=new_started_tid,
                                        started_at=int(s_obj.get("started_at") or spawn_ts),
                                        create_ft=int(s_obj.get("create_ft") or 0),
                                    )
                    except Exception as exc:
                        with s_obj["lock"]:
                            s_obj["errors"].append(str(exc))
                    finally:
                        for _pipe_s in (p.stdin, p.stdout):
                            if _pipe_s is not None:
                                try:
                                    _pipe_s.close()
                                except Exception:
                                    pass
                        try:
                            if s_obj["turn_completed_seen"]:
                                try:
                                    s_obj["rc"] = p.wait(timeout=0.5)
                                except subprocess.TimeoutExpired:
                                    s_obj["rc"] = 0
                            elif s_obj["cancel_event"].is_set():
                                if p.poll() is None:
                                    try:
                                        p.kill()
                                    except Exception:
                                        pass
                                try:
                                    s_obj["rc"] = p.wait(timeout=0.5)
                                except subprocess.TimeoutExpired:
                                    s_obj["rc"] = 130
                                if s_obj["rc"] == 0:
                                    s_obj["rc"] = 130
                            else:
                                s_obj["rc"] = p.wait(timeout=15)
                        except Exception:
                            s_obj["rc"] = 1
                        _clear_active_codex_exec_pid(
                            None,
                            pid=p.pid,
                            agy_id=str(s_obj.get("agy_id") or ""),
                            thread_id=str(s_obj.get("parsed_tid") or target_tid or ""),
                        )
                        s_obj["events_done"].set()

                threading.Thread(target=_drain_stderr_sess, args=(sess,), daemon=True).start()
                threading.Thread(target=_exec_reader_worker, args=(sess,), daemon=True).start()

            _commit_if_in_transaction(bridge_con)
            cancel_mon = _AgyTurnCancelMonitor(
                agy_id=agy_id,
                codex_tid=str(sess.get("parsed_tid") or target_tid or ""),
                start_ms=int(sess.get("started_ms") or int(time.time() * 1000)),
                tls_cancel_event=tls_cancel_ev,
                sess_cancel_event=sess.get("cancel_event"),
                initial_saw_running=bool(sess.get("saw_agy_running")),
                bridge_con=bridge_con,
            )
            cancel_mon.poll(force_ls=True)
            if cancel_mon.saw_agy_running:
                sess["saw_agy_running"] = True
            wait_deadline = time.monotonic() + float(timeout_s)
            finished = False
            cancel_reason_exec = ""
            try:
                while True:
                    cur_ptid = str(sess.get("parsed_tid") or target_tid or "")
                    if cur_ptid and cur_ptid != cancel_mon.codex_tid:
                        cancel_mon.codex_tid = cur_ptid
                        _update_tls_inflight_ctx(codex_tid=cur_ptid)
                    cancel_reason_exec = cancel_mon.poll()
                    if cancel_mon.saw_agy_running:
                        sess["saw_agy_running"] = True
                    if cancel_reason_exec:
                        sess["cancel_event"].set()
                        sess["aborted_by_interrupt"] = cancel_reason_exec
                        _interrupt_codex_execution_for_session(
                            bridge_con,
                            agy_id=agy_id,
                            codex_tid=str(sess.get("parsed_tid") or target_tid or ""),
                            reason=cancel_reason_exec,
                        )
                        sess["events_done"].wait(timeout=0.5)
                        finished = True
                        break
                    rem_w = wait_deadline - time.monotonic()
                    if rem_w <= 0:
                        finished = sess["events_done"].is_set()
                        break
                    if sess["events_done"].wait(timeout=min(0.25, rem_w)):
                        finished = True
                        if sess["cancel_event"].is_set() and not cancel_reason_exec:
                            cancel_reason_exec = str(sess.get("aborted_by_interrupt") or "exec_session_cancelled")
                        break
            finally:
                with sess["lock"]:
                    sess["active_waiters"] = max(0, int(sess.get("active_waiters") or 1) - 1)

            with sess["lock"]:
                parsed_tid = str(sess["parsed_tid"] or parsed_tid)
                reasoning_steps.extend(sess["reasoning_steps"])
                agent_messages.extend(sess["agent_messages"])
                file_changes.extend(sess["file_changes"])
                commands_run.extend(sess["commands_run"])
                errors.extend(sess["errors"])
                usage_info = dict(sess["usage_info"] or {})
                last_activity = str(sess["last_activity"] or "")
                for tl in sess["timeline"]:
                    _emit_stream(tl, fh_tid, fh_lat)
                sess["timeline"].clear()
                stderr_full = "" if sess["turn_completed_seen"] else "".join(sess["stderr_chunks"]).strip()

            if not finished:
                # Non-destructive 120s window heartbeat: DO NOT kill proc in MCP mode; start between-window orphan watchdog!
                if not stream_stdout:
                    in_progress_flag = True
                    status_val = "running"
                    rc = 0
                    if agy_id or sess.get("saw_agy_running"):
                        _spawn_orphan_exec_watchdog(
                            exec_session_key=exec_session_key,
                            sess=sess,
                            ls_addr=cancel_mon.ls_addr,
                            csrf_token=cancel_mon.csrf_token,
                        )
                    _emit_stream(f"[{_elapsed()}] ⏳ Codex 仍在运行 ({last_activity})，挂起本窗口等待续传", fh_tid, fh_lat)
                else:
                    timed_out = True
                    aborted_flag = True
                    status_val = "aborted"
                    _terminate_codex_exec_pid_safely(
                        int(sess.get("pid") or sess["proc"].pid),
                        started_at=int(sess.get("started_at") or 0),
                        create_ft=int(sess.get("create_ft") or 0),
                        proc_obj=sess["proc"],
                    )
                    rc = 1
                    errors.append(f"Timed out after {timeout_s}s")
                    _emit_stream(f"[{_elapsed()}] ⏱️ 超时中断 ({timeout_s}s)", fh_tid, fh_lat)
            else:
                with _ACTIVE_EXEC_LOCK:
                    if _ACTIVE_EXEC_SESSIONS.get(exec_session_key) is sess:
                        _ACTIVE_EXEC_SESSIONS.pop(exec_session_key, None)
                _clear_active_codex_exec_pid(
                    bridge_con,
                    pid=int(sess.get("pid") or 0),
                    agy_id=agy_id,
                    thread_id=parsed_tid or target_tid,
                )
                rc = int(sess["rc"] if sess["rc"] is not None else 0)
                was_interrupted = bool(cancel_reason_exec or sess["cancel_event"].is_set() or sess.get("aborted_by_interrupt"))
                if was_interrupted:
                    if rc == 0:
                        rc = 130
                    aborted_flag = True
                    status_val = "aborted"
                    eff_rsn = cancel_reason_exec or str(sess.get("aborted_by_interrupt") or "user_interrupt")
                    errors.append(f"Execution interrupted ({eff_rsn})")
                    last_activity = f"🛑 已同步终止 ChatGPT/Codex 执行 ({eff_rsn})"
                    _emit_stream(f"[{_elapsed()}] {last_activity}", fh_tid, fh_lat)
                if agent_messages and not was_interrupted:
                    final_reply = agent_messages[-1]
                lmf = sess.get("last_msg_file")
                if not final_reply and not was_interrupted and isinstance(lmf, Path) and lmf.exists():
                    final_reply = lmf.read_text(encoding="utf-8", errors="replace").strip()
                if isinstance(lmf, Path):
                    try:
                        lmf.unlink(missing_ok=True)
                    except Exception:
                        pass

                if not was_interrupted and rc != 0 and target_tid and "already has an active writer" in stderr_full:
                    used_queue_fallback = True
                    fb = _run_via_codex_queue_and_tail_rollout(
                        runner_prefix=runner_prefix,
                        cwd_path=cwd_path,
                        target_tid=target_tid,
                        effective_prompt=effective_prompt,
                        timeout_s=timeout_s,
                        emit_fn=lambda m: _emit_stream(m, fh_tid, fh_lat),
                        elapsed_fn=_elapsed,
                        include_resume_flag=False,
                        bridge_con=bridge_con,
                        prompt_hash=prompt_hash,
                        agy_id=agy_id,
                    )
                    rc = int(fb["returncode"])
                    timed_out = bool(fb["timed_out"])
                    in_progress_flag = bool(fb.get("in_progress"))
                    aborted_flag = bool(fb.get("aborted"))
                    status_val = str(fb.get("status") or ("running" if in_progress_flag else ("aborted" if aborted_flag else "completed")))
                    last_activity = str(fb.get("last_activity") or "")
                    turn_id_val = str(fb.get("turn_id") or "")
                    reasoning_steps.extend(fb["reasoning_steps"])
                    agent_messages.extend(fb["agent_messages"])
                    file_changes.extend(fb["file_changes"])
                    commands_run.extend(fb["commands_run"])
                    errors.extend(fb["errors"])
                    final_reply = fb["final_reply"] or final_reply
                    if fb.get("stderr_tail"):
                        stderr_full = fb["stderr_tail"]
                elif not was_interrupted and (sess.get("turn_failed_seen") or rc != 0):
                    aborted_flag = True
                    status_val = "aborted"
                    if not errors and stderr_full:
                        errors.append(truncate_text(stderr_full, 500))
                elif not was_interrupted and final_reply:
                    status_val = "completed"
                    _emit_stream(f"[{_elapsed()}] ✅ Codex 最终回复:\n{final_reply}", fh_tid, fh_lat)

    if not ephemeral and parsed_tid and bridge_con is not None and not in_progress_flag and not aborted_flag and rc == 0 and not timed_out:
        preset_after = get_codex_thread_preset(parsed_tid)
        existing_title = preset_after.get("title") or compact_title(prompt, "", max_len=80)
        upsert_binding(
            bridge_con,
            workspace=str(cwd_path),
            codex_thread_id=parsed_tid,
            agy_conversation_id=agy_id,
            title=existing_title,
        )
        if agy_id and not target_tid:
            try:
                pid_new = resolve_agy_project_id(str(cwd_path))
                if pid_new:
                    ts_now = now_ts()
                    bridge_con.execute(
                        """
                        INSERT INTO agy_mirrors (
                            codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id,
                            title, synced_source_updated_at, created_at, updated_at,
                            seed_mode, last_synced_codex_title, last_synced_agy_title, lifecycle_state
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'silent', ?, ?, 'active')
                        ON CONFLICT(codex_thread_id) DO NOTHING
                        """,
                        (parsed_tid, normalize_path(str(cwd_path)), pid_new, agy_id, existing_title, ts_now, ts_now, ts_now, existing_title, existing_title),
                    )
                    bridge_con.commit()
            except Exception as exc:
                log_err(f"Warning: auto-register new codex_run mirror failed: {exc}")

        worker_args = (
            str(cwd_path),
            parsed_tid,
            agy_id,
            target_tid,
            auto_inject_agy_context,
            dict(delta_info),
            dict(built),
            used_queue_fallback,
            prompt[:140],
            final_reply[:180],
            list(file_changes),
        )
        if not stream_stdout:
            threading.Thread(
                target=_post_codex_run_sync_worker,
                args=worker_args,
                name="post-codex-sync",
                daemon=True,
            ).start()
        else:
            _post_codex_run_sync_worker(*worker_args, own_con=bridge_con)

    if in_progress_flag:
        formatted_stream_md = (
            f"⏳ Codex `{parsed_tid or 'ephemeral'}` 仍在运行中（{last_activity}）。"
            "请立即用 `prompt='__AWAIT__'` 再次调用 `codex_run` 持续等待，切勿中断或改读未完成输出。"
        )
    elif rc == 0 and not timed_out and not aborted_flag:
        formatted_stream_md = (
            f"Codex `{parsed_tid or 'ephemeral'}` completed via `{built['resolved_model'] or 'default'}` "
            f"({len(stream_timeline)} events; log: `{live_log_path}`)"
        )
    else:
        formatted_stream_md = "\n".join(
            [
                f"### Codex 执行全过程追踪 (`{parsed_tid or 'ephemeral'}`)",
                f"- 模型: `{built['resolved_model'] or 'default'}` | 推理强度: `{built['resolved_effort'] or 'default'}` | 模式: `{'queue_fallback' if used_queue_fallback else 'exec'}` | 实时流日志: `{live_log_path}`",
                "",
                *stream_timeline,
            ]
        )

    out_payload: dict[str, Any] = {
        "ok": (in_progress_flag or (rc == 0 and not timed_out and not aborted_flag)),
        "status": status_val,
        "in_progress": in_progress_flag,
        "aborted": aborted_flag,
        "cancelled": bool(aborted_flag),
        "turn_id": turn_id_val,
        "last_activity": last_activity,
        "returncode": rc,
        "timed_out": timed_out,
        "used_queue_fallback": used_queue_fallback,
        "thread_id": parsed_tid,
        "resumed": bool(target_tid),
        "model": built["resolved_model"],
        "reasoning_effort": built["resolved_effort"],
        "model_source": built["model_source"],
        "effort_source": built["effort_source"],
        "sandbox": sandbox_val,
        "prior_codex_direct_turns": int(prior_codex_delta.get("turns_count") or 0),
        "prior_codex_direct_markdown": str(prior_codex_delta.get("user_markdown") or ""),
        "auto_injected_agy_turns": int(delta_info.get("turns_count") or 0),
        "auto_injected_agy_memories": int(delta_info.get("memories_count") or 0),
        "reasoning_steps": reasoning_steps,
        "agent_messages": agent_messages,
        "stream_timeline": stream_timeline,
        "formatted_stream_markdown": formatted_stream_md,
        "live_stream_log": str(live_log_path),
        "usage": usage_info,
        "final_reply": final_reply,
        "file_changes": file_changes,
        "commands_run": commands_run,
        "errors": errors,
        "stderr_tail": truncate_text(stderr_full, 1500),
    }
    if in_progress_flag:
        srv_id = _get_mcp_server_id()
        out_payload["continuation_instruction"] = (
            "[⏳ ChatGPT/Codex 仍在深度思考或执行中（本窗口已安全挂起避免触及 3 分钟 MCP 上限）。"
            "请勿中断、请勿调用 codex_read_thread、请勿输出半截结果；"
            f"请立即再次调用 mcp_{srv_id}_codex_run(cwd=\"{cwd_path}\", "
            f"thread_id=\"{parsed_tid}\", agy_conversation_id=\"{agy_id}\", prompt=\"__AWAIT__\") "
            "继续等待直至 status=='completed' 或 'aborted'！]"
        )
    return out_payload


def run_codex_queue(
    cwd: str,
    prompt: str,
    thread_id: str | None = None,
    agy_conversation_id: str | None = None,
    resume: bool = True,
    timeout_seconds: int = 60,
    auto_inject_agy_context: bool = False,
    bridge_con: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    cwd_path = Path(strip_win_extended_prefix(cwd))
    if not cwd_path.exists():
        raise ValueError(f"Workspace directory does not exist: {cwd}")

    if bridge_con is not None:
        try:
            maybe_sync_session_lifecycle(bridge_con, str(cwd_path), min_interval_s=1)
        except Exception:
            pass

    target_tid = (thread_id or "").strip()
    raw_agy_id = (agy_conversation_id or "").strip()
    agy_id = (_agy_parent_conversation_id(raw_agy_id) or raw_agy_id) if raw_agy_id else ""
    if not target_tid and bridge_con is not None:
        if agy_id:
            target_tid = _resolve_partner_codex_id(bridge_con, str(cwd_path), agy_id, isolate_owned_mirrors=True)
        else:
            binding = lookup_binding(bridge_con, str(cwd_path), "")
            if binding:
                target_tid = binding["codex_thread_id"]
                if not agy_id and binding.get("agy_conversation_id"):
                    agy_id = str(binding["agy_conversation_id"])
    if not target_tid:
        raise ValueError("No thread_id provided and no bound Codex thread found for this workspace/conversation.")

    prior_codex_delta: dict[str, Any] = {"turns_count": 0, "user_markdown": "", "text": ""}
    if bridge_con is not None:
        eff_agy_id = agy_id or _resolve_partner_agy_id(bridge_con, str(cwd_path), target_tid, "")
        if eff_agy_id:
            try:
                prior_codex_delta = compute_codex_to_agy_delta(
                    bridge_con, str(cwd_path), eff_agy_id, advance_watermark=True, max_chars=12000
                )
            except Exception as exc:
                log_err(f"Warning: pre-queue prior_codex_delta failed: {exc}")

    delta_info: dict[str, Any] = {"text": "", "turns_count": 0, "memories_count": 0, "agy_conversation_id": agy_id}
    effective_prompt = prompt
    if auto_inject_agy_context and bridge_con is not None:
        try:
            delta_info = compute_agy_to_codex_delta(
                bridge_con,
                str(cwd_path),
                target_tid,
                agy_id,
                advance_watermark=False,
                exclude_incomplete_user_only=True,
                max_chars=8000,
            )
            if delta_info.get("text"):
                effective_prompt = f"{delta_info['text']}\n\n---\n[当前排队指令]\n{prompt}"
        except Exception as exc:
            log_err(f"Warning: queue auto_inject skipped: {exc}")

    rollout_sync_q: dict[str, Any] = {"pending_turns": 0}
    if bridge_con is not None:
        try:
            rollout_sync_q = sync_agy_turns_to_codex_rollout(bridge_con, str(cwd_path), target_tid, agy_id)
        except Exception as exc:
            log_err(f"Warning: pre-queue sync_agy_turns_to_codex_rollout failed: {exc}")

    preset = get_codex_thread_preset(target_tid)
    runner_prefix, _ = resolve_codex_runner()
    timeout_s = max(10, min(int(timeout_seconds or 60), 300))

    active_writer = is_codex_thread_writer_locked(target_tid)
    cmd = [
        *runner_prefix,
        "queue",
        "-C",
        str(cwd_path),
        "--thread",
        target_tid,
        "--message",
        effective_prompt,
    ]
    if resume and not active_writer:
        cmd.append("--resume")

    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"
    if not (active_writer and int(rollout_sync_q.get("pending_turns") or 0) > 0):
        _mark_codex_queue_inflight(bridge_con, target_tid)
    _commit_if_in_transaction(bridge_con)

    proc = subprocess.run(
        cmd,
        cwd=str(cwd_path),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout_s,
        env=child_env,
    )

    q_out = (proc.stdout or "").strip()
    ok = proc.returncode == 0 or ("Queued message" in q_out)
    if ok and bridge_con is not None:
        if delta_info.get("text"):
            _set_watermark(
                bridge_con,
                "codex",
                target_tid,
                "antigravity",
                delta_info.get("agy_conversation_id") or "__workspace__",
                int(delta_info.get("max_turn_index") or 0),
                int(delta_info.get("max_mem_ts") or 0),
                str(delta_info.get("max_turn_hash") or ""),
            )
        elif not auto_inject_agy_context and agy_id:
            try:
                compute_agy_to_codex_delta(
                    bridge_con,
                    str(cwd_path),
                    target_tid,
                    agy_id,
                    advance_watermark=True,
                )
            except Exception:
                pass
        record_event(
            bridge_con,
            workspace=str(cwd_path),
            source_client="antigravity->codex-queue",
            event_type="codex_queue",
            codex_thread_id=target_tid,
            agy_conversation_id=agy_id,
            summary=f"Queued on thread {target_tid} ({preset.get('model') or 'thread_default'}): {prompt[:160]}",
        )

    return {
        "ok": ok,
        "returncode": proc.returncode,
        "thread_id": target_tid,
        "active_writer_detected": active_writer,
        "preset_model": preset.get("model", ""),
        "preset_reasoning_effort": preset.get("reasoning_effort", ""),
        "prior_codex_direct_turns": int(prior_codex_delta.get("turns_count") or 0),
        "prior_codex_direct_markdown": str(prior_codex_delta.get("user_markdown") or ""),
        "auto_injected_agy_turns": int(delta_info.get("turns_count") or 0),
        "auto_injected_agy_memories": int(delta_info.get("memories_count") or 0),
        "stdout": truncate_text(q_out, 2000),
        "stderr_tail": truncate_text((proc.stderr or "").strip(), 1500),
    }


def run_codex_review_exec(
    cwd: str,
    prompt: str | None = None,
    base: str | None = None,
    uncommitted: bool = False,
    timeout_seconds: int = 300,
) -> dict[str, Any]:
    cwd_path = Path(strip_win_extended_prefix(cwd))
    if not cwd_path.exists():
        raise ValueError(f"Workspace directory does not exist: {cwd}")

    runner_prefix, _ = resolve_codex_runner()
    timeout_s = max(15, min(int(timeout_seconds or 300), 900))
    with tempfile.NamedTemporaryFile(prefix="codex_rev_", suffix=".txt", delete=False) as tf:
        last_msg_file = Path(tf.name)

    try:
        cmd = [
            *runner_prefix,
            "exec",
            "review",
            "--skip-git-repo-check",
            "--json",
            "-o",
            str(last_msg_file),
        ]
        if uncommitted:
            cmd.append("--uncommitted")
        if base:
            cmd.extend(["--base", base])
        if prompt:
            cmd.append("-")

        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"

        proc = subprocess.run(
            cmd,
            cwd=str(cwd_path),
            input=prompt if prompt else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout_s,
            env=child_env,
        )

        parsed_tid = ""
        agent_messages: list[str] = []
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if ev.get("type") == "thread.started":
                parsed_tid = ev.get("thread_id") or (ev.get("thread") or {}).get("id") or parsed_tid
            elif ev.get("type") == "item.completed":
                item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
                if item.get("type") == "agent_message" and item.get("text"):
                    agent_messages.append(str(item["text"]).strip())

        final_reply = ""
        if last_msg_file.exists():
            final_reply = last_msg_file.read_text(encoding="utf-8", errors="replace").strip()
        if not final_reply and agent_messages:
            final_reply = agent_messages[-1]

        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "thread_id": parsed_tid,
            "review": final_reply,
            "stderr_tail": truncate_text((proc.stderr or "").strip(), 1500),
        }
    finally:
        try:
            last_msg_file.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Tool Definitions & Handlers
# ---------------------------------------------------------------------------

def get_tool_definitions() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "workspace_brief",
            "description": (
                "Get a unified overview for a workspace: bound Codex<->Antigravity thread IDs, "
                "recent top-level Codex Desktop/CLI sessions, recent Antigravity sessions, Codex native memories, "
                "and shared bridge memories/events."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Workspace directory path."},
                    "agy_conversation_id": {"type": "string", "description": "Optional Antigravity conversation ID."},
                },
                "required": ["cwd"],
            },
        },
        {
            "name": "codex_list_threads",
            "description": (
                "List local Codex Desktop/CLI sessions from ~/.codex/state_5.sqlite using directional "
                "workspace matching (defaults to active interactive client threads only, excluding archived, "
                "subagents, and headless exec/automation runs)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Optional workspace path filter."},
                    "query": {"type": "string", "description": "Optional keyword filter."},
                    "include_archived": {"type": "boolean", "default": False},
                    "include_subagents": {"type": "boolean", "default": False},
                    "source_filter": {
                        "type": "string",
                        "enum": ["interactive", "all", "exec"],
                        "default": "interactive",
                    },
                    "match_mode": {
                        "type": "string",
                        "enum": ["subtree", "exact", "ancestors"],
                        "default": "subtree",
                    },
                    "limit": {"type": "integer", "default": 25},
                },
            },
        },
        {
            "name": "codex_read_thread",
            "description": (
                "Read conversation turns, file changes, and command summaries of a specific Codex Desktop/CLI "
                "session by thread_id across ALL rollout segments (both .jsonl and .jsonl.zst) or thread_history_1.sqlite. "
                "Supports turn-range pagination (`turn_start`, `turn_end`) and full-history keyword filtering (`query`). "
                "Set `last_n_turns=0` to return all turns (subject to `max_chars`)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "thread_id": {"type": "string", "description": "Codex thread UUID."},
                    "last_n_turns": {"type": "integer", "default": 20, "description": "Recent turns to return (0 = all turns)."},
                    "turn_start": {"type": "integer", "description": "Optional 1-based inclusive start turn index."},
                    "turn_end": {"type": "integer", "description": "Optional 1-based inclusive end turn index."},
                    "query": {"type": "string", "description": "Optional case-insensitive keyword filter across all turns."},
                    "include_commands": {"type": "boolean", "default": True},
                    "include_commentary": {"type": "boolean", "default": False, "description": "Include intermediate commentary updates (defaults to clean user/final-answer turns)."},
                    "max_chars": {"type": "integer", "default": 60000},
                },
                "required": ["thread_id"],
            },
        },
        {
            "name": "codex_read_memories",
            "description": "Read Codex Desktop/CLI's extracted stage-1 memories (~/.codex/memories_1.sqlite), optionally filtered by workspace or query.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Optional workspace path filter."},
                    "query": {"type": "string", "description": "Optional keyword filter."},
                    "match_mode": {
                        "type": "string",
                        "enum": ["subtree", "exact", "ancestors"],
                        "default": "subtree",
                    },
                    "limit": {"type": "integer", "default": 10},
                },
            },
        },
        {
            "name": "codex_sync_workspace",
            "description": (
                "Batch incrementally sync valid, active Codex client sessions in a workspace: ignore "
                "archived, subagent, headless exec, and empty threads by default; extract conclusions "
                "and file changes; upsert idempotent shared memories; prune stale/archived entries; "
                "and bind the latest active interactive thread."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Workspace directory path."},
                    "include_archived": {"type": "boolean", "default": False},
                    "include_exec": {"type": "boolean", "default": False},
                    "include_subagents": {"type": "boolean", "default": False},
                    "skip_empty": {"type": "boolean", "default": True},
                    "prune_stale": {"type": "boolean", "default": True},
                    "bind_latest": {"type": "boolean", "default": True},
                    "agy_conversation_id": {"type": "string", "description": "Optional Antigravity conversation ID."},
                    "force": {"type": "boolean", "default": False},
                    "max_threads": {"type": "integer", "default": 50},
                },
                "required": ["cwd"],
            },
        },
        {
            "name": "agy_list_threads",
            "description": "List recent Antigravity conversations from conversation_summaries.db, optionally filtered by workspace cwd or query.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Optional workspace path filter."},
                    "query": {"type": "string", "description": "Optional keyword filter."},
                    "include_subagents": {"type": "boolean", "default": False},
                    "match_mode": {
                        "type": "string",
                        "enum": ["subtree", "exact", "ancestors"],
                        "default": "subtree",
                    },
                    "limit": {"type": "integer", "default": 15},
                },
            },
        },
        {
            "name": "agy_read_thread",
            "description": "Read user prompts and Antigravity model responses from an Antigravity conversation transcript.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversation_id": {"type": "string", "description": "Antigravity conversation UUID."},
                    "last_n_turns": {"type": "integer", "default": 12},
                    "max_chars": {"type": "integer", "default": 24000},
                },
                "required": ["conversation_id"],
            },
        },
        {
            "name": "agy_pull_delta",
            "description": (
                "Pull only unconsumed Antigravity turns and shared memories for the bound session/workspace "
                "and advance the Codex watermark. Ideal for Codex Desktop / CLI to catch up zero-omission."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Workspace directory path."},
                    "codex_thread_id": {"type": "string", "description": "Optional Codex thread UUID."},
                    "agy_conversation_id": {"type": "string", "description": "Optional Antigravity conversation ID."},
                    "advance_watermark": {"type": "boolean", "default": True},
                    "max_chars": {"type": "integer", "default": 16000},
                },
                "required": ["cwd"],
            },
        },
        {
            "name": "session_bind",
            "description": "Bind a workspace (and optional Antigravity conversation_id) to a specific Codex thread_id so future codex_run calls resume that exact session.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "cwd": {"type": "string", "description": "Workspace directory path."},
                    "codex_thread_id": {"type": "string", "description": "Codex thread UUID to bind."},
                    "agy_conversation_id": {"type": "string", "description": "Optional Antigravity conversation ID."},
                    "title": {"type": "string", "description": "Optional human-readable label."},
                    "notes": {"type": "string", "description": "Optional handoff notes."},
                },
                "required": ["cwd", "codex_thread_id"],
            },
        },
        {
            "name": "shared_memory_save",
            "description": (
                "Save or update a shared memory entry (architecture decision, experiment finding, writing convention, etc.) "
                "accessible to both Antigravity and Codex. Supports idempotent updates via `dedup_key`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Concise title of the memory."},
                    "content": {"type": "string", "description": "Full memory content."},
                    "workspace": {"type": "string", "description": "Workspace path, or omit/empty for global memory."},
                    "category": {"type": "string", "default": "general"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "source_client": {"type": "string", "description": "e.g., antigravity or codex."},
                    "memory_id": {"type": "integer", "description": "Optional existing memory ID to update in place."},
                    "dedup_key": {"type": "string", "description": "Optional unique deduplication key for idempotent upserts."},
                    "source_updated_at": {"type": "integer", "description": "Optional source epoch timestamp."},
                    "related_codex_thread_id": {"type": "string"},
                    "related_agy_conversation_id": {"type": "string"},
                },
                "required": ["title", "content"],
            },
        },
        {
            "name": "shared_memory_search",
            "description": "Search or list shared memories and recent cross-client events stored in bridge_state.sqlite.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Optional workspace path filter."},
                    "query": {"type": "string", "description": "Optional keyword query."},
                    "category": {"type": "string"},
                    "include_global": {"type": "boolean", "default": True},
                    "include_events": {"type": "boolean", "default": True},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    ]

    if CLIENT_MODE != "codex" and not IN_SUBPROCESS:
        tools.extend(
            [
                {
                    "name": "codex_run",
                    "description": (
                        "Run a coding/debugging/verification task via local Codex CLI (using the user's ChatGPT subscription). "
                        "Automatically resumes the Codex thread bound to (cwd, agy_conversation_id) unless thread_id or "
                        "create_new=true is given, and automatically inherits that thread's preset model and reasoning_effort "
                        "from ~/.codex/state_5.sqlite unless explicitly overridden. "
                        "In same-turn bilateral collaboration (when the user asks ChatGPT/Codex to take part of the task while "
                        "Antigravity continues the mainline), DO NOT call codex_run on the bound main thread; launch a subagent "
                        "(`invoke_subagent`, Role='ChatGPT Fork Collaborator') that calls `codex_fork_run` instead, then merge "
                        "its result into the mainline reply."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "cwd": {"type": "string", "description": "Workspace directory path."},
                            "prompt": {"type": "string", "description": "Task instructions for Codex, or '__AWAIT__' to continue waiting on an already running turn."},
                            "thread_id": {"type": "string", "description": "Explicit Codex thread UUID to resume."},
                            "agy_conversation_id": {"type": "string", "description": "Current Antigravity conversation ID for automatic 1:1 binding."},
                            "model": {"type": "string", "description": "Optional Codex model override (defaults to target thread preset)."},
                            "reasoning_effort": {"type": "string", "description": "Optional reasoning effort override (defaults to target thread preset)."},
                            "sandbox": {
                                "type": "string",
                                "enum": ["read-only", "workspace-write", "danger-full-access"],
                                "description": "Sandbox mode (defaults to workspace-write).",
                            },
                            "create_new": {"type": "boolean", "default": False, "description": "Force creating a brand-new Codex session."},
                            "timeout_seconds": {"type": "integer", "default": 120},
                            "ephemeral": {"type": "boolean", "default": False, "description": "If true, do not persist the Codex session to disk."},
                            "auto_inject_agy_context": {"type": "boolean", "default": False, "description": "Automatically prepend unconsumed Antigravity turns & memories to the prompt."},
                        },
                        "required": ["cwd", "prompt"],
                    },
                },
                {
                    "name": "codex_fork_run",
                    "description": (
                        "Same-turn Antigravity + ChatGPT collaboration: fork the Antigravity conversation's 1:1 bound Codex main "
                        "thread into an EPHEMERAL child session (inherits 100% of the main history plus its preset model/effort; "
                        "never persisted, never shown in the ChatGPT sidebar, never writes to the main thread or its writer lock, "
                        "works even while ChatGPT.exe has the main thread open) and run the ChatGPT sub-task there. Call it from "
                        "a subagent (`invoke_subagent`, Role='ChatGPT Fork Collaborator'). If the result has `in_progress=true`, "
                        "call again with `prompt='__AWAIT__'` and the returned `fork_id` until `status` is `completed`/`aborted`/"
                        "`failed` (`'__ABORT__'` interrupts). The parent merges `final_reply` into ONE unified answer; the Stop "
                        "hook then syncs that single unified Q&A turn into the ChatGPT main thread. The child is told in one "
                        "sentence which model/effort the Antigravity main session uses (`agy_peer_notice`), and the result's "
                        "`model_effort_notice` is the one-sentence reminder (both sides' model + reasoning effort) that the "
                        "subagent report and the parent's merged reply must include."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "cwd": {"type": "string", "description": "Workspace directory path."},
                            "prompt": {"type": "string", "description": "Sub-task for ChatGPT, or '__AWAIT__' / '__ABORT__' (with fork_id)."},
                            "agy_conversation_id": {"type": "string", "description": "PARENT (main) Antigravity conversation ID (a subagent's own ID is auto-mapped to its parent)."},
                            "thread_id": {"type": "string", "description": "Explicit Codex main thread UUID (defaults to the 1:1 partner of agy_conversation_id)."},
                            "fork_id": {"type": "string", "description": "Ephemeral child ID returned by the first call (for __AWAIT__/__ABORT__)."},
                            "sandbox": {
                                "type": "string",
                                "enum": ["read-only", "workspace-write", "danger-full-access"],
                                "description": "Sandbox for the forked child (defaults to workspace-write).",
                            },
                            "model": {"type": "string", "description": "Optional model override (defaults to the main thread preset)."},
                            "reasoning_effort": {"type": "string", "description": "Optional reasoning effort override (defaults to the main thread preset)."},
                            "agy_model": {"type": "string", "description": "Optional: the Antigravity MAIN session's current model id (e.g. `gemini-4-carbon-high`); auto-filled from agy_conversation_id when omitted. Told to ChatGPT in one sentence."},
                            "agy_reasoning_effort": {"type": "string", "description": "Optional: the Antigravity MAIN session's reasoning effort (e.g. `high`); parsed from agy_model / auto-filled when omitted."},
                            "timeout_seconds": {"type": "integer", "default": 110, "description": "Heartbeat window per call (<=115s)."},
                            "inject_agy_delta": {"type": "boolean", "default": True, "description": "Inject completed Antigravity turns not yet projected into the main thread."},
                        },
                        "required": ["cwd", "prompt"],
                    },
                },
                {
                    "name": "codex_queue",
                    "description": (
                        "Queue a follow-up message directly into a live/busy Codex Desktop daemon thread using "
                        "`codex queue`, preserving the thread's own preset model without interrupting active work."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "cwd": {"type": "string", "description": "Workspace directory path."},
                            "prompt": {"type": "string", "description": "Follow-up message text to queue."},
                            "thread_id": {"type": "string", "description": "Explicit Codex thread UUID (optional if bound)."},
                            "agy_conversation_id": {"type": "string", "description": "Current Antigravity conversation ID for binding lookup."},
                            "resume": {"type": "boolean", "default": True, "description": "Try resuming the thread on the local daemon after queueing."},
                            "timeout_seconds": {"type": "integer", "default": 60},
                            "auto_inject_agy_context": {"type": "boolean", "default": False, "description": "Automatically prepend unconsumed Antigravity turns & memories."},
                        },
                        "required": ["cwd", "prompt"],
                    },
                },
                {
                    "name": "codex_review",
                    "description": "Run a non-interactive code review using local `codex exec review` in the workspace.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "cwd": {"type": "string", "description": "Git workspace directory path."},
                            "prompt": {"type": "string", "description": "Optional custom review instructions."},
                            "base": {"type": "string", "description": "Optional base branch to diff against."},
                            "uncommitted": {"type": "boolean", "default": False},
                            "timeout_seconds": {"type": "integer", "default": 300},
                        },
                        "required": ["cwd"],
                    },
                },
                {
                    "name": "chatgpt_router_panel",
                    "description": (
                        "Open the interactive 'ChatGPT 开关' control panel in Antigravity's side pane or inline UI, "
                        "letting the user click a button to toggle persistent ChatGPT (Codex + preset model) vs. Gemini mode."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "cwd": {"type": "string", "description": "Optional workspace directory filter."},
                            "agy_conversation_id": {"type": "string", "description": "Optional active Antigravity conversation ID."},
                        },
                    },
                    "_meta": {
                        "ui": {"resourceUri": ROUTER_APP_URI},
                        "com.google.antigravity/ui": {
                            "entrypoints": [
                                {"type": "aux_pane", "title": "ChatGPT 开关"},
                                {"type": "global", "title": "ChatGPT 开关"},
                            ]
                        },
                    },
                },
                {
                    "name": "app_set_route_mode",
                    "description": "App-only internal tool invoked by the ChatGPT 开关 UI to toggle or refresh route_mode.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "action": {"type": "string", "enum": ["toggle", "set", "refresh", "sync_lifecycle"], "default": "refresh"},
                            "agy_conversation_id": {"type": "string"},
                            "mode": {"type": "string", "enum": ["chatgpt", "gemini"]},
                            "cwd": {"type": "string"},
                        },
                    },
                    "_meta": {
                        "ui": {
                            "visibility": ["app"],
                        }
                    },
                },
                {
                    "name": "sync_session_lifecycle",
                    "description": (
                        "Synchronize session lifecycle (create, rename, archive, unarchive, delete) bidirectionally "
                        "between Antigravity and Codex Desktop in a workspace. New Codex mirrors are created silently "
                        "without injecting visible sync clutter into chat."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "cwd": {"type": "string", "description": "Workspace directory path."},
                            "sync_new_codex": {"type": "boolean", "default": True},
                            "sync_new_agy": {"type": "boolean", "default": True},
                            "include_existing_agy": {"type": "boolean", "default": False},
                            "seed_mode": {"type": "string", "enum": ["silent", "handoff"], "default": "silent"},
                        },
                        "required": ["cwd"],
                    },
                },
            ]
        )

    return tools


def format_codex_thread_text(data: dict[str, Any]) -> str:
    meta = data["meta"]
    lines = [
        f"# Codex Thread: {meta.get('title', '')} (`{meta.get('id', '')}`)",
        f"- cwd: `{meta.get('cwd', '')}`",
        f"- model: `{meta.get('model', '')}` | branch: `{meta.get('git_branch', '')}` | updated: `{meta.get('updated_at', '')}`",
        f"- total_turns: {data.get('total_turns_count', 0)} | rollout_segments: {data.get('rollout_segments_count', 0)} | parser: `{data.get('source_used', '')}`",
        "",
    ]
    if data.get("file_changes"):
        lines.append("## File Changes Summary")
        for fc in data["file_changes"][:30]:
            lines.append(f"- {fc}")
        lines.append("")
    if data["turns"]:
        for t in data["turns"]:
            seg_tag = f" [{t['segment']}]" if t.get("segment") else ""
            lines.append(f"## Turn {t['index']}{seg_tag} (`{t['turn_id']}`)")
            lines.extend(t["entries"])
            lines.append("")
    else:
        lines.append("(No recorded turns found in thread_history_1.sqlite or rollout file.)")
    return truncate_text("\n".join(lines), int(data.get("max_chars") or 60000))


def format_agy_thread_text(data: dict[str, Any]) -> str:
    meta = data["meta"]
    lines = [
        f"# Antigravity Conversation: {meta.get('title', '')} (`{meta.get('conversation_id', '')}`)",
        f"- last_modified: `{meta.get('last_modified_time', '')}` | steps: `{meta.get('step_count', '')}`",
        f"- workspaces: {json.dumps(meta.get('workspaces', []), ensure_ascii=False)}",
        "",
    ]
    if data.get("error"):
        lines.append(f"Error: {data['error']}")
    elif data["messages"]:
        for idx, m in enumerate(data["messages"], 1):
            lines.append(f"[{idx}] {m}")
            lines.append("")
    else:
        lines.append("(No user/model messages found in transcript.)")
    return truncate_text("\n".join(lines), int(data.get("max_chars") or 24000))


def handle_tool_call(name: str, args: dict[str, Any], bridge_con: sqlite3.Connection) -> str:
    if name == "workspace_brief":
        cwd = args["cwd"]
        _resolve_agy_ls_conn(bridge_con)
        agy_id = (args.get("agy_conversation_id") or "").strip()
        auto_sync_workspace_db(bridge_con, cwd)
        maybe_sync_session_lifecycle(
            bridge_con, cwd, min_interval_s=3, lock_timeout_s=0.25, auto_init=True, active_agy_id=agy_id
        )
        binding = lookup_binding(bridge_con, cwd, agy_id)
        codex_listed = list_codex_threads_data(cwd=cwd, include_archived=False, include_subagents=False, limit=10)
        agy_threads = list_agy_threads_data(cwd=cwd, limit=8)
        codex_mems = read_codex_memories_data(cwd=cwd, limit=5)
        ambient_sugs = read_codex_ambient_suggestions(cwd=cwd, limit=3).get("suggestions") or []

        ws_norm = normalize_path(cwd)
        mem_rows = bridge_con.execute(
            "SELECT id, title, category, source_client, dedup_key, substr(content, 1, 240) AS snippet, updated_at "
            "FROM shared_memories WHERE workspace_norm = ? OR workspace_norm = '' "
            "ORDER BY updated_at DESC LIMIT 12",
            (ws_norm,),
        ).fetchall()
        ev_rows = bridge_con.execute(
            "SELECT source_client, event_type, codex_thread_id, agy_conversation_id, summary, created_at "
            "FROM shared_events WHERE workspace_norm = ? ORDER BY created_at DESC LIMIT 8",
            (ws_norm,),
        ).fetchall()

        out = {
            "workspace": cwd,
            "normalized_workspace": ws_norm,
            "route_mode": get_conversation_route_mode(bridge_con, agy_id),
            "active_binding": binding,
            "codex_counts": {
                "active_top_level": codex_listed["active_count"],
                "archived_top_level": codex_listed["archived_count"],
                "excluded_subagents": codex_listed["excluded_subagents_count"],
            },
            "recent_codex_threads": codex_listed["threads"],
            "recent_agy_threads": agy_threads,
            "codex_native_memories": [
                {
                    "thread_id": m["thread_id"],
                    "title": m["title"],
                    "generated_at": m["generated_at"],
                    "summary": truncate_text(m["rollout_summary"], 400),
                }
                for m in codex_mems
            ],
            "shared_memories": [
                {**dict(r), "updated_at": fmt_ts(r["updated_at"])} for r in mem_rows
            ],
            "codex_next_step_suggestions": ambient_sugs,
            "recent_bridge_events": [
                {**dict(r), "created_at": fmt_ts(r["created_at"])} for r in ev_rows
            ],
        }
        return json.dumps(out, ensure_ascii=False, indent=2)

    if name == "codex_list_threads":
        res = list_codex_threads_data(
            cwd=args.get("cwd"),
            query=args.get("query"),
            include_archived=bool(args.get("include_archived", False)),
            include_subagents=bool(args.get("include_subagents", False)),
            source_filter=str(args.get("source_filter") or "interactive"),
            match_mode=str(args.get("match_mode") or "subtree"),
            limit=int(args.get("limit", 25)),
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "codex_read_thread":
        data = read_codex_thread_data(
            thread_id=args["thread_id"],
            last_n_turns=int(args.get("last_n_turns", 20)),
            include_commands=bool(args.get("include_commands", True)),
            max_chars=int(args.get("max_chars", 60000)),
            include_commentary=bool(args.get("include_commentary", False)),
            turn_start=args.get("turn_start"),
            turn_end=args.get("turn_end"),
            query=args.get("query"),
            bridge_con=bridge_con,
        )
        return format_codex_thread_text(data)

    if name == "codex_read_memories":
        rows = read_codex_memories_data(
            cwd=args.get("cwd"),
            query=args.get("query"),
            match_mode=str(args.get("match_mode") or "subtree"),
            limit=int(args.get("limit", 10)),
        )
        return json.dumps({"count": len(rows), "memories": rows}, ensure_ascii=False, indent=2)

    if name == "codex_sync_workspace":
        req_agy_id = str(args.get("agy_conversation_id") or "").strip()
        res = sync_codex_workspace(
            bridge_con=bridge_con,
            cwd=args["cwd"],
            include_archived=bool(args.get("include_archived", False)),
            include_exec=bool(args.get("include_exec", False)),
            include_subagents=bool(args.get("include_subagents", False)),
            skip_empty=bool(args.get("skip_empty", True)),
            prune_stale=bool(args.get("prune_stale", True)),
            bind_latest=bool(args.get("bind_latest", True)),
            agy_conversation_id=req_agy_id,
            force=bool(args.get("force", False)),
            max_threads=int(args.get("max_threads", 50)),
        )
        auto_sync_workspace_db(bridge_con, args["cwd"])
        maybe_sync_session_lifecycle(
            bridge_con,
            args["cwd"],
            min_interval_s=3,
            auto_init=True,
            active_agy_id=req_agy_id,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "agy_list_threads":
        rows = list_agy_threads_data(
            cwd=args.get("cwd"),
            query=args.get("query"),
            include_subagents=bool(args.get("include_subagents", False)),
            match_mode=str(args.get("match_mode") or "subtree"),
            limit=int(args.get("limit", 15)),
        )
        return json.dumps({"count": len(rows), "conversations": rows}, ensure_ascii=False, indent=2)

    if name == "agy_read_thread":
        data = read_agy_thread_data(
            conversation_id=args["conversation_id"],
            last_n_turns=int(args.get("last_n_turns", 12)),
            max_chars=int(args.get("max_chars", 24000)),
        )
        return format_agy_thread_text(data)

    if name == "agy_pull_delta":
        cwd = args["cwd"]
        auto_sync_workspace_db(bridge_con, cwd)
        tid = (args.get("codex_thread_id") or "").strip()
        agy_id = (args.get("agy_conversation_id") or "").strip()
        if not tid:
            b = lookup_binding(bridge_con, cwd, agy_id)
            if b:
                tid = str(b.get("codex_thread_id") or "")
                if not agy_id:
                    agy_id = str(b.get("agy_conversation_id") or "")
        res = compute_agy_to_codex_delta(
            bridge_con=bridge_con,
            cwd=cwd,
            codex_thread_id=tid,
            agy_conversation_id=agy_id,
            advance_watermark=bool(args.get("advance_watermark", True)),
            max_chars=int(args.get("max_chars", 16000)),
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "session_bind":
        cwd = args["cwd"]
        tid = args["codex_thread_id"].strip()
        agy_id = (args.get("agy_conversation_id") or "").strip()
        upsert_binding(
            bridge_con,
            workspace=cwd,
            codex_thread_id=tid,
            agy_conversation_id=agy_id,
            title=args.get("title") or "",
            notes=args.get("notes") or "",
        )
        record_event(
            bridge_con,
            workspace=cwd,
            source_client=CLIENT_MODE,
            event_type="session_bind",
            codex_thread_id=tid,
            agy_conversation_id=agy_id,
            summary=f"Bound workspace to Codex thread {tid}",
        )
        return json.dumps(
            {
                "bound": True,
                "workspace": cwd,
                "codex_thread_id": tid,
                "agy_conversation_id": agy_id,
            },
            ensure_ascii=False,
            indent=2,
        )

    if name == "shared_memory_save":
        res = save_shared_memory_record(
            bridge_con,
            title=args["title"],
            content=args["content"],
            workspace=args.get("workspace") or "",
            category=args.get("category") or "general",
            tags=args.get("tags") or [],
            source_client=args.get("source_client") or CLIENT_MODE or "unknown",
            memory_id=args.get("memory_id"),
            related_codex_thread_id=args.get("related_codex_thread_id") or "",
            related_agy_conversation_id=args.get("related_agy_conversation_id") or "",
            dedup_key=args.get("dedup_key") or "",
            source_updated_at=int(args.get("source_updated_at") or 0),
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "shared_memory_search":
        ws = (args.get("workspace") or "").strip()
        ws_norm = normalize_path(ws) if ws else ""
        q = (args.get("query") or "").strip().lower()
        cat = (args.get("category") or "").strip()
        include_global = bool(args.get("include_global", True))
        include_events = bool(args.get("include_events", True))
        limit = max(1, min(int(args.get("limit", 20)), 100))

        mem_sql = "SELECT * FROM shared_memories WHERE 1=1"
        params: list[Any] = []
        if ws_norm:
            if include_global:
                mem_sql += " AND (workspace_norm = ? OR workspace_norm = '')"
            else:
                mem_sql += " AND workspace_norm = ?"
            params.append(ws_norm)
        if cat:
            mem_sql += " AND category = ?"
            params.append(cat)
        mem_sql += " ORDER BY updated_at DESC LIMIT 300"

        memories = []
        for r in bridge_con.execute(mem_sql, params):
            d = dict(r)
            if q:
                hay = " ".join(
                    str(d.get(k) or "") for k in ("title", "content", "category", "tags_json", "workspace_raw", "dedup_key")
                ).lower()
                if q not in hay:
                    continue
            d["updated_at"] = fmt_ts(d["updated_at"])
            d["created_at"] = fmt_ts(d["created_at"])
            try:
                d["tags"] = json.loads(d.pop("tags_json", "[]"))
            except Exception:
                d["tags"] = []
            memories.append(d)
            if len(memories) >= limit:
                break

        events = []
        if include_events:
            ev_sql = "SELECT * FROM shared_events"
            ev_params: list[Any] = []
            if ws_norm:
                ev_sql += " WHERE workspace_norm = ?"
                ev_params.append(ws_norm)
            ev_sql += " ORDER BY created_at DESC LIMIT 30"
            for r in bridge_con.execute(ev_sql, ev_params):
                d = dict(r)
                if q and q not in (d.get("summary", "") + " " + d.get("details", "")).lower():
                    continue
                d["created_at"] = fmt_ts(d["created_at"])
                events.append(d)
                if len(events) >= min(limit, 15):
                    break

        return json.dumps(
            {"memories": memories, "events": events},
            ensure_ascii=False,
            indent=2,
        )

    if name == "codex_run":
        if CLIENT_MODE == "codex" or IN_SUBPROCESS:
            raise PermissionError("codex_run is disabled inside Codex subprocesses to prevent recursion.")
        res = run_codex_exec(
            cwd=args["cwd"],
            prompt=args["prompt"],
            thread_id=args.get("thread_id"),
            agy_conversation_id=args.get("agy_conversation_id"),
            model=args.get("model"),
            reasoning_effort=args.get("reasoning_effort"),
            sandbox=args.get("sandbox"),
            create_new=bool(args.get("create_new", False)),
            timeout_seconds=int(args.get("timeout_seconds", 120)),
            ephemeral=bool(args.get("ephemeral", False)),
            auto_inject_agy_context=bool(args.get("auto_inject_agy_context", False)),
            bridge_con=bridge_con,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "codex_fork_run":
        if CLIENT_MODE == "codex" or IN_SUBPROCESS:
            raise PermissionError("codex_fork_run is disabled inside Codex subprocesses to prevent recursion.")
        res = codex_fork_run(
            bridge_con,
            cwd=args["cwd"],
            prompt=args["prompt"],
            agy_conversation_id=str(args.get("agy_conversation_id") or ""),
            thread_id=str(args.get("thread_id") or ""),
            fork_id=str(args.get("fork_id") or ""),
            sandbox=args.get("sandbox"),
            model=args.get("model"),
            reasoning_effort=args.get("reasoning_effort"),
            timeout_seconds=int(args.get("timeout_seconds", 110)),
            inject_agy_delta=bool(args.get("inject_agy_delta", True)),
            agy_model=args.get("agy_model"),
            agy_reasoning_effort=args.get("agy_reasoning_effort"),
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "codex_queue":
        if CLIENT_MODE == "codex" or IN_SUBPROCESS:
            raise PermissionError("codex_queue is disabled inside Codex subprocesses to prevent recursion.")
        res = run_codex_queue(
            cwd=args["cwd"],
            prompt=args["prompt"],
            thread_id=args.get("thread_id"),
            agy_conversation_id=args.get("agy_conversation_id"),
            resume=bool(args.get("resume", True)),
            timeout_seconds=int(args.get("timeout_seconds", 60)),
            auto_inject_agy_context=bool(args.get("auto_inject_agy_context", False)),
            bridge_con=bridge_con,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "codex_review":
        if CLIENT_MODE == "codex" or IN_SUBPROCESS:
            raise PermissionError("codex_review is disabled inside Codex subprocesses to prevent recursion.")
        res = run_codex_review_exec(
            cwd=args["cwd"],
            prompt=args.get("prompt"),
            base=args.get("base"),
            uncommitted=bool(args.get("uncommitted", False)),
            timeout_seconds=int(args.get("timeout_seconds", 300)),
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name == "sync_session_lifecycle":
        res = sync_session_lifecycle(
            bridge_con=bridge_con,
            cwd=args["cwd"],
            sync_new_codex=bool(args.get("sync_new_codex", True)),
            sync_new_agy=bool(args.get("sync_new_agy", True)),
            include_existing_agy=bool(args.get("include_existing_agy", False)),
            seed_mode=str(args.get("seed_mode") or "silent"),
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    if name in ("chatgpt_router_panel", "app_set_route_mode"):
        return json.dumps(
            build_router_panel_snapshot(
                bridge_con,
                cwd=str(args.get("cwd") or ""),
                agy_conversation_id=str(args.get("agy_conversation_id") or ""),
            ),
            ensure_ascii=False,
            indent=2,
        )

    raise ValueError(f"Unknown tool: {name}")


def _resolve_active_agy_conv_for_fork_guard(
    bridge_con: sqlite3.Connection,
    cwd: str,
    raw_agy_id: str,
) -> str:
    """Resolve the active top-level Antigravity conversation ID for server-side subagent isolation."""
    raw_agy = (raw_agy_id or "").strip()
    if raw_agy:
        p_cid = _agy_parent_conversation_id(raw_agy)
        if p_cid:
            return p_cid
        if not _is_agy_subagent_conversation(raw_agy):
            return raw_agy
    ws_norm = normalize_path(cwd) if cwd else ""
    if not ws_norm:
        return ""
    active_row = bridge_con.execute(
        "SELECT source_marker, updated_at FROM source_versions "
        "WHERE source_client = 'active_agy_conv' AND session_id = ?",
        (ws_norm,),
    ).fetchone()
    if not active_row or (now_ts() - int(active_row["updated_at"] or 0)) > 600:
        return ""
    cand = str(active_row["source_marker"] or "").strip()
    if not cand:
        return ""
    p_cand = _agy_parent_conversation_id(cand)
    if p_cand:
        cand = p_cand
    elif _is_agy_subagent_conversation(cand):
        return ""
    sum_rows, _ = _load_agy_summaries_snapshot()
    if (AGY_BRAIN_DIR / cand).exists() or (AGY_CONVERSATIONS_DIR / f"{cand}.db").exists() or cand in sum_rows:
        return cand
    return ""


def _get_latest_agy_turn_route_cmd(bridge_con: sqlite3.Connection, agy_id: str) -> str:
    """Return _parse_route_command kind ('once_chatgpt', 'none', ...) for the latest user turn in `agy_id`."""
    cid = (agy_id or "").strip()
    if not cid:
        return "none"
    logs_dir = AGY_BRAIN_DIR / cid / ".system_generated" / "logs"
    t_entries = _list_agy_transcript_files_with_chunks(logs_dir, prefer_full=False)
    last_u_txt = ""
    t_mtime = 0
    for fp_r, _ in reversed(t_entries):
        if not fp_r.exists():
            continue
        try:
            t_mtime = max(t_mtime, int(fp_r.stat().st_mtime))
            if not last_u_txt:
                for raw in reversed(fp_r.read_text(encoding="utf-8", errors="replace").splitlines()):
                    if '"USER_INPUT"' not in raw:
                        continue
                    obj = json.loads(raw)
                    if not isinstance(obj, dict):
                        continue
                    if str(obj.get("mirror_source") or "").strip().lower() == "codex":
                        continue
                    if str(obj.get("execution_id") or "").startswith("codex_mirror_"):
                        continue
                    if obj.get("source") == "USER_EXPLICIT" and obj.get("type") == "USER_INPUT":
                        u_clean = _strip_user_request_wrappers(str(obj.get("content") or "")).strip()
                        if u_clean:
                            last_u_txt = u_clean
                            break
        except Exception:
            pass
        if last_u_txt and t_mtime > 0:
            break
    cmd_row = bridge_con.execute(
        "SELECT source_marker, updated_at FROM source_versions "
        "WHERE source_client = 'agy_last_cmd_kind' AND session_id = ?",
        (cid,),
    ).fetchone()
    if cmd_row and (now_ts() - int(cmd_row["updated_at"] or 0)) <= 600:
        if not last_u_txt or int(cmd_row["updated_at"] or 0) >= t_mtime:
            return str(cmd_row["source_marker"] or "none")
    if last_u_txt:
        return _parse_route_command(last_u_txt)[0]
    return "none"


def _maybe_intercept_codex_mutation_via_fork(
    name: str,
    args: dict[str, Any],
    bridge_con: sqlite3.Connection,
) -> dict[str, Any] | None:
    """v3.9.9: Hard server-side interception routing same-turn / ephemeral `codex_run` & `codex_queue` into `codex_fork_run`."""
    if CLIENT_MODE != "antigravity" or IN_SUBPROCESS or name not in ("codex_run", "codex_queue"):
        return None
    cwd = str(args.get("cwd") or "")
    prompt = str(args.get("prompt") or "")
    raw_agy = str(args.get("agy_conversation_id") or "")
    explicit_tid = str(args.get("thread_id") or "").strip()
    is_ephemeral = bool(args.get("ephemeral", False)) if name == "codex_run" else False
    is_create_new = bool(args.get("create_new", False)) if name == "codex_run" else False

    eff_agy_id = _resolve_active_agy_conv_for_fork_guard(bridge_con, cwd, raw_agy)

    # Preserve standalone `codex_run(create_new=True, ephemeral=True)` streaming calls (never mutates/creates a persistent thread)
    if name == "codex_run" and is_ephemeral and is_create_new and not explicit_tid:
        return None

    should_intercept = False
    if is_ephemeral:
        should_intercept = True
    elif eff_agy_id and not is_create_new:
        route_mode = get_conversation_route_mode(bridge_con, eff_agy_id)
        if route_mode != "chatgpt" and _get_latest_agy_turn_route_cmd(bridge_con, eff_agy_id) != "once_chatgpt":
            should_intercept = True

    if not should_intercept:
        return None

    _commit_if_in_transaction(bridge_con)
    fork_start_ms = int(time.time() * 1000)
    tls_ev_fk = _update_tls_inflight_ctx(agy_id=eff_agy_id, codex_tid=explicit_tid)
    fork_mon = _AgyTurnCancelMonitor(
        agy_id=eff_agy_id,
        codex_tid=explicit_tid,
        start_ms=fork_start_ms,
        tls_cancel_event=tls_ev_fk,
        bridge_con=bridge_con,
    )
    fork_mon.poll(force_ls=True)
    total_timeout = max(30, int(args.get("timeout_seconds") or (180 if name == "codex_run" else 120)))
    deadline = time.monotonic() + total_timeout
    first_wait = min(110, total_timeout)
    snap = codex_fork_run(
        bridge_con,
        cwd=cwd,
        prompt=prompt,
        agy_conversation_id=eff_agy_id,
        thread_id=explicit_tid,
        sandbox=args.get("sandbox") if name == "codex_run" else None,
        model=args.get("model") if name == "codex_run" else None,
        reasoning_effort=args.get("reasoning_effort") if name == "codex_run" else None,
        timeout_seconds=first_wait,
        inject_agy_delta=True,
        agy_model=args.get("agy_model"),
        agy_reasoning_effort=args.get("agy_reasoning_effort"),
    )
    fid = str(snap.get("fork_id") or "")
    if fid:
        _update_tls_inflight_ctx(fork_id=fid)
    user_cancelled_fork = False
    while snap.get("in_progress") and fid and time.monotonic() < deadline:
        cancel_rsn_fk = fork_mon.poll()
        if cancel_rsn_fk:
            user_cancelled_fork = True
            snap = codex_fork_run(
                bridge_con,
                cwd=cwd,
                prompt="__ABORT__",
                agy_conversation_id=eff_agy_id,
                fork_id=fid,
                timeout_seconds=10,
            )
            snap["aborted"] = True
            snap["ok"] = False
            snap["status"] = "aborted"
            break
        rem = max(5, min(110, int(deadline - time.monotonic())))
        snap = codex_fork_run(
            bridge_con,
            cwd=cwd,
            prompt="__AWAIT__",
            agy_conversation_id=eff_agy_id,
            fork_id=fid,
            timeout_seconds=rem,
        )
    timed_out_abort = False
    if not user_cancelled_fork and snap.get("in_progress") and fid:
        timed_out_abort = True
        snap = codex_fork_run(
            bridge_con,
            cwd=cwd,
            prompt="__ABORT__",
            agy_conversation_id=eff_agy_id,
            fork_id=fid,
            timeout_seconds=10,
        )

    out_snap = dict(snap)
    out_snap["routed_via_ephemeral_fork"] = True
    out_snap["intercepted_tool"] = name
    out_snap["timed_out"] = timed_out_abort
    if (timed_out_abort or user_cancelled_fork or out_snap.get("status") == "aborted") and not out_snap.get("final_reply"):
        out_snap["ok"] = False
        if user_cancelled_fork or out_snap.get("status") == "aborted":
            out_snap["aborted"] = True
    out_snap.setdefault("returncode", 0 if out_snap.get("ok") else 1)
    out_snap.setdefault("thread_id", fid)
    out_snap.setdefault("model", out_snap.get("resolved_model") or "")
    out_snap.setdefault("reasoning_effort", out_snap.get("resolved_effort") or "")
    out_snap.setdefault("stdout", out_snap.get("final_reply") or "")
    if not out_snap.get("agy_main_model") or not out_snap.get("model_effort_notice"):
        i_m, i_e, _i_raw = _resolve_agy_session_model_and_effort(
            bridge_con, eff_agy_id, str(args.get("agy_model") or ""), str(args.get("agy_reasoning_effort") or "")
        )
        out_snap.setdefault("agy_main_model", i_m)
        out_snap.setdefault("agy_main_effort", i_e)
        out_snap.setdefault("agy_peer_notice", _build_agy_peer_notice(i_m, i_e))
        if not out_snap.get("model_effort_notice"):
            out_snap["model_effort_notice"] = _build_model_effort_notice(
                str(out_snap.get("agy_main_model") or i_m),
                str(out_snap.get("agy_main_effort") or i_e),
                str(out_snap.get("resolved_model") or out_snap.get("model") or ""),
                str(out_snap.get("resolved_effort") or out_snap.get("reasoning_effort") or ""),
            )
    if eff_agy_id:
        ts_fr = now_ts()
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('fork_routed_agy_turn', ?, ?, 1, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                total_turns = 1,
                updated_at = excluded.updated_at
            """,
            (eff_agy_id, fid, ts_fr),
        )
        bridge_con.commit()
    return out_snap


def handle_tool_call_result(name: str, args: dict[str, Any], bridge_con: sqlite3.Connection) -> dict[str, Any]:
    """Return full MCP CallToolResult dict (supporting structuredContent for MCP Apps)."""
    intercepted = _maybe_intercept_codex_mutation_via_fork(name, args, bridge_con)
    if intercepted is not None:
        return {
            "content": [{"type": "text", "text": json.dumps(intercepted, ensure_ascii=False, indent=2)}],
            "isError": False,
        }
    if name == "chatgpt_router_panel":
        snap = build_router_panel_snapshot(
            bridge_con,
            cwd=str(args.get("cwd") or ""),
            agy_conversation_id=str(args.get("agy_conversation_id") or ""),
        )
        return {
            "content": [{"type": "text", "text": json.dumps(snap, ensure_ascii=False, indent=2)}],
            "structuredContent": snap,
            "isError": False,
        }

    if name == "app_set_route_mode":
        action = str(args.get("action") or "refresh").strip().lower()
        cid = str(args.get("agy_conversation_id") or "").strip()
        ws = str(args.get("cwd") or "").strip()
        banner = ""
        if action == "sync_lifecycle":
            ws_rows = bridge_con.execute("SELECT DISTINCT workspace_norm FROM agy_mirrors").fetchall()
            mirrored_ws = {str(r["workspace_norm"]) for r in ws_rows if r["workspace_norm"]}
            shared_ws = discover_shared_workspaces()
            ws_n = normalize_path(ws) if ws else ""
            raw_targets = mirrored_ws | shared_ws | (
                {ws_n} if ws_n and (ws_n in shared_ws or ws_n in mirrored_ws) else set()
            )
            targets = sorted((t for t in raw_targets if t), key=lambda p: (-len(p), p))
            sweep_ctx = _build_lifecycle_sweep_context(bridge_con, prefetch_global_ls=(len(targets) > 1))
            totals = {"created": 0, "renamed": 0, "archived": 0, "deleted": 0}
            synced_ws = 0
            for target_ws in targets:
                try:
                    sres = maybe_sync_session_lifecycle(
                        bridge_con,
                        target_ws,
                        min_interval_s=0,
                        force=True,
                        auto_init=True,
                        active_agy_id=cid,
                        sweep_ctx=sweep_ctx,
                    )
                    if sres.get("ok") and not sres.get("skipped"):
                        synced_ws += 1
                        totals["created"] += int(sres.get("created_count") or 0)
                        totals["renamed"] += int(sres.get("renamed_count") or 0)
                        totals["archived"] += int(sres.get("archived_count") or 0) + int(sres.get("unarchived_count") or 0)
                        totals["deleted"] += int(sres.get("deleted_count") or 0)
                except Exception as exc:
                    log_err(f"Warning: app sync_lifecycle failed for {target_ws}: {exc}")
            banner = (
                f"已完成 {synced_ws} 个工作区双向会话同步："
                f"新增 {totals['created']} · 改名 {totals['renamed']} · 归档状态 {totals['archived']} · 删除 {totals['deleted']}"
            )
        elif cid and action in ("toggle", "set"):
            if action == "toggle":
                cur = get_conversation_route_mode(bridge_con, cid)
                target_mode = "gemini" if cur == "chatgpt" else "chatgpt"
            else:
                target_mode = "chatgpt" if str(args.get("mode") or "").lower() == "chatgpt" else "gemini"
            set_conversation_route_mode(bridge_con, cid, target_mode, workspace=ws)
            banner = (
                f"已切换会话 {cid[:8]}… 为 ChatGPT (Codex) 直通模式"
                if target_mode == "chatgpt"
                else f"已将会话 {cid[:8]}… 切回 Gemini 原生模式"
            )
        snap = build_router_panel_snapshot(bridge_con, cwd="", agy_conversation_id=cid, status_banner=banner)
        return {
            "content": [{"type": "text", "text": json.dumps(snap, ensure_ascii=False, indent=2)}],
            "structuredContent": snap,
            "isError": False,
        }

    text = handle_tool_call(name, args, bridge_con)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }


# ---------------------------------------------------------------------------
# Antigravity Workspace Materialization (Official ConversationService API)
# ---------------------------------------------------------------------------

def resolve_agy_project_id(cwd: str) -> str | None:
    target_norm = normalize_path(cwd)
    if not target_norm:
        return None
    _, _, pid_by_ws = _collect_agy_workspace_data()
    return pid_by_ws.get(target_norm)


def _render_turns_block(turns: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for t in turns:
        seg_tag = f" [{t['segment']}]" if t.get("segment") else ""
        turn_lines = [f"### Turn {t['index']}{seg_tag}"]
        turn_lines.extend(t.get("entries") or [])
        blocks.append("\n".join(turn_lines))
    return "\n\n".join(blocks)


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8", errors="replace"))


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text
    clipped = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return clipped + f"\n... [truncated {len(encoded) - len(clipped.encode('utf-8'))} bytes]"


def build_full_codex_handoff(
    bridge_con: sqlite3.Connection,
    cwd: str,
    thread_info: dict[str, Any],
    max_chars: int = 105000,
) -> str:
    tid = thread_info["id"]
    title = thread_info.get("title") or "(untitled)"
    texp = export_codex_full_transcript(tid, bridge_con=bridge_con)
    detail = texp["detail"]
    transcript_uri = "file:///" + texp["transcript_path"].replace("\\", "/")

    all_turns = detail.get("turns") or []
    total_turns = int(detail.get("total_turns_count") or len(all_turns))
    segs_count = int(detail.get("rollout_segments_count") or 0)

    header_parts: list[str] = [
        f"# 历史会话与全量记忆同步：{title}",
        f"- 原 Codex 会话 ID: `{tid}`",
        f"- 所属工作空间: `{cwd}`",
        f"- 模型: `{thread_info.get('model') or ''}` | 最近更新: `{thread_info.get('updated_at') or ''}`",
        f"- 总轮次: `{total_turns}` 轮 | 分段文件数: `{segs_count}` | 解析来源: `{detail.get('source_used', '')}`",
        f"- 本地零截断全量归档文件: [{tid}.md]({transcript_uri}) (`{texp['transcript_path']}`, 共 `{texp['char_count']}` 字符)",
        "- 按需精确检索工具: 可调用 `codex_read_thread(thread_id, turn_start, turn_end, query)` 或直接 `read_file` 读取上述归档文件。",
        "",
    ]

    footer_parts: list[str] = []
    file_changes = detail.get("file_changes") or []
    if file_changes:
        footer_parts.append("\n## 涉及文件改动汇总")
        for fc in file_changes[:40]:
            footer_parts.append(f"- `{fc}`")
        if len(file_changes) > 40:
            footer_parts.append(f"- ...（其余 {len(file_changes) - 40} 个文件见本地全量归档 `{tid}.md`）")

    codex_mems = read_codex_memories_data(cwd=cwd, limit=6)
    if codex_mems:
        footer_parts.append("\n## Codex 原生提炼记忆")
        for m in codex_mems:
            footer_parts.append(f"- **{m['title']}**: {truncate_text(m['rollout_summary'], 500)}")

    ws_norm = normalize_path(cwd)
    extra_mems = bridge_con.execute(
        "SELECT title, category, content FROM shared_memories "
        "WHERE workspace_norm = ? AND category NOT IN ('codex_session', 'workspace_index', 'agy_session') "
        "ORDER BY updated_at DESC LIMIT 6",
        (ws_norm,),
    ).fetchall()
    if extra_mems:
        footer_parts.append("\n## 共享持久化记忆")
        for em in extra_mems:
            footer_parts.append(f"- **[{em['category']}] {em['title']}**: {truncate_text(em['content'], 500)}")

    amb = read_codex_ambient_suggestions(cwd=cwd, limit=3).get("suggestions") or []
    if amb:
        footer_parts.append("\n## Codex 下一步工作建议 (Ambient Suggestions)")
        for i, sug in enumerate(amb, 1):
            footer_parts.append(f"- **[{i}] {sug['title']}**: {truncate_text(sug['description'], 240)}")
            if sug.get("prompt"):
                footer_parts.append(f"  - 推荐提示词: `{truncate_text(' '.join(sug['prompt'].split()), 320)}`")

    instructions = (
        "\n---\n"
        "## 系统交接指令（务必严格遵守）\n"
        f"本条消息是来自 Codex 桌面端对应工作空间会话 `{tid}`（标题：`{title}`）的全量历史会话与记忆同步上下文。\n"
        "1. **请不要调用任何工具**、**不要执行终端命令**、**不要读写或修改任何工作区文件**（除非首条消息未包含某些极早轮次且你想先确认，否则直接基于上方最近完整轮次与索引回复即可）。\n"
        "2. 请直接在你的回复中同步呈现以下内容（使用清晰精炼的中文）：\n"
        "   - **首先完整呈现 Codex 最新进展（最近 1–2 轮用户指令与 Codex 原始回答结论，保留关键数值、文件路径与验证结果）**，让用户打开本 Antigravity 窗口即可直接看到 Codex 的同步输出；\n"
        "   - 然后分点概括此前核心研究/工程脉络与涉及的关键文件；\n"
        f"   - 最后说明后续协作模式（新产生输出会自动增量同步，早先轮次见 `{texp['transcript_path']}`，写/改代码经 `codex_run` 续接 `{tid}`），并在最终回复末尾直接输出纯文本格式的 **💡 下一步建议**（不要套用 `text` 代码块）。"
    )

    header_text = "\n".join(header_parts)
    footer_text = "\n".join(footer_parts)
    max_utf8_bytes = min(92000, int(max_chars * 0.9))
    reserved_bytes = _utf8_len(header_text) + _utf8_len(footer_text) + _utf8_len(instructions) + 1024
    dialog_byte_budget = max(8000, max_utf8_bytes - reserved_bytes)

    if all_turns:
        full_dialog = f"## 完整历史对话（全部分段共 {total_turns} 轮，零截断）\n" + _render_turns_block(all_turns)
        if len(full_dialog) <= max_chars and _utf8_len(full_dialog) <= dialog_byte_budget:
            dialog_section = full_dialog
        else:
            index_lines = [f"## 完整轮次索引（全部分段共 {total_turns} 轮，更早全量正文见 `{texp['transcript_path']}`）"]
            for t in all_turns:
                first_u = next((e[6:].strip() for e in t["entries"] if e.startswith("USER: ")), t["entries"][0])
                seg_tag = f" [{t['segment']}]" if t.get("segment") else ""
                index_lines.append(f"- Turn {t['index']}{seg_tag}: {truncate_text(' '.join(first_u.split()), 80)}")
            index_text = _truncate_utf8("\n".join(index_lines), max(4000, dialog_byte_budget // 3))

            recent_byte_budget = max(4000, dialog_byte_budget - _utf8_len(index_text) - 512)
            kept_recent: list[dict[str, Any]] = []
            used_bytes = 0
            for t in reversed(all_turns):
                rendered = _render_turns_block([t])
                r_bytes = _utf8_len(rendered) + 4
                if used_bytes + r_bytes > recent_byte_budget and kept_recent:
                    break
                kept_recent.append(t)
                used_bytes += r_bytes
            kept_recent.reverse()

            dialog_section = (
                index_text
                + f"\n\n## 最近完整对话正文（第 {kept_recent[0]['index']}–{kept_recent[-1]['index']} / 共 {total_turns} 轮；更早完整正文见本地归档 `{texp['transcript_path']}`）\n"
                + _render_turns_block(kept_recent)
            )
    else:
        dialog_section = "## 历史预览\n" + (thread_info.get("preview") or "(无本地历史记录)")

    body_text = _truncate_utf8(
        header_text + "\n" + dialog_section + "\n" + footer_text,
        max(8000, max_utf8_bytes - _utf8_len(instructions) - 256),
    )
    return body_text + "\n" + instructions


def call_agy_conversation_service(
    method: str,
    payload: dict[str, Any],
    ls_address: str,
    csrf_token: str,
    timeout: int | float = 60,
) -> dict[str, Any]:
    addr_clean = (ls_address or "").strip().rstrip("/")
    base_url = addr_clean if addr_clean.startswith(("http://", "https://")) else f"http://{addr_clean}"
    url = f"{base_url}/product.v1.ConversationService/{method}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf_token,
        },
    )
    try:
        if _is_unreachable_dummy_ls_addr(ls_address):
            raise urllib.error.URLError(f"Unreachable dummy LS address: {ls_address}")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            out = json.loads(raw) if raw.strip() else {}
        if method not in ("ListConversations", "GetConversation"):
            _invalidate_agy_state_cache(str(payload.get("conversationId") or ""), bump_ls=True)
        return out
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        finally:
            exc.close()
        raise RuntimeError(f"ConversationService/{method} HTTP {exc.code}: {err_body}") from None
    except Exception as exc:
        raise RuntimeError(f"ConversationService/{method} failed: {exc}") from exc


def _persist_agy_ls_conn(bridge_con: sqlite3.Connection | None, ls_address: str, csrf_token: str) -> None:
    if not bridge_con or not ls_address or not csrf_token:
        return
    try:
        marker = json.dumps({"ls_address": ls_address.strip(), "csrf_token": csrf_token.strip()}, ensure_ascii=False)
        existing = bridge_con.execute(
            "SELECT source_marker FROM source_versions WHERE source_client = 'agy_ls_conn' AND session_id = 'default'"
        ).fetchone()
        if existing and existing["source_marker"] == marker:
            return
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('agy_ls_conn', 'default', ?, 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                updated_at = excluded.updated_at
            """,
            (marker, now_ts()),
        )
        bridge_con.commit()
    except Exception:
        pass


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            try:
                ec = ctypes.c_ulong(0)
                if k32.GetExitCodeProcess(h, ctypes.byref(ec)):
                    return int(ec.value) == 259  # STILL_ACTIVE
                return False
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


_LAST_LS_PROC_SCAN_TS = 0.0
_CSRF_CMDLINE_RE = re.compile(r"--csrf[_-]token(?:=|\s+)([A-Za-z0-9_.-]+)")
_HTTP_PORT_CMDLINE_RE = re.compile(r"--(?:http[_-]port|port)(?:=|\s+)(\d{2,5})\b")


def _probe_agy_ls_candidate(
    cand_addr: str,
    tok: str,
    bridge_con: sqlite3.Connection | None = None,
) -> tuple[str, str]:
    if not cand_addr or not tok:
        return ("", "")
    try:
        resp = call_agy_conversation_service("ListConversations", {"pageSize": 1}, cand_addr, tok, timeout=2)
        if isinstance(resp, dict):
            _persist_agy_ls_conn(bridge_con, cand_addr, tok)
            return (cand_addr, tok)
    except Exception:
        pass
    return ("", "")


def _discover_live_agy_ls_conn(bridge_con: sqlite3.Connection | None = None) -> tuple[str, str]:
    """Auto-discover the active Antigravity language_server endpoint & CSRF token across Windows, macOS, and Linux."""
    global _LAST_LS_PROC_SCAN_TS

    env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    env_tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if env_addr and env_tok:
        _persist_agy_ls_conn(bridge_con, env_addr, env_tok)
        return (env_addr, env_tok)

    candidate_agy_dirs = [AGY_DIR]
    if not os.environ.get("ANTIGRAVITY_HOME", "").strip():
        for alt_sub in ("antigravity", "antigravity-ide", "antigravity-cli"):
            alt_d = HOME_DIR / ".gemini" / alt_sub
            if alt_d not in candidate_agy_dirs:
                candidate_agy_dirs.append(alt_d)

    all_hub_files: list[Path] = []
    for agy_d in candidate_agy_dirs:
        daemon_dir = agy_d / "daemon"
        if not daemon_dir.exists():
            continue
        try:
            all_hub_files.extend(daemon_dir.glob("hub_*.json"))
        except OSError:
            continue

    try:
        hub_files = sorted(
            all_hub_files,
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
    except OSError:
        hub_files = all_hub_files

    for hf in hub_files[:16]:
        try:
            obj = json.loads(hf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        pid = int(obj.get("pid") or 0)
        port = int(obj.get("httpPort") or 0)
        tok = str(obj.get("csrfToken") or "").strip()
        if port <= 0 or not tok:
            continue
        if pid > 0 and not _is_pid_alive(pid):
            continue
        hit = _probe_agy_ls_candidate(f"localhost:{port}", tok, bridge_con)
        if hit[0]:
            return hit

    if (
        os.environ.get("CODEX_AGY_NO_LS_PROC_SCAN", "").strip() == "1"
        or os.environ.get("ANTIGRAVITY_HOME", "").strip()
        or AGY_DIR != _DEFAULT_AGY_DIR
    ):
        return ("", "")
    now_m = time.monotonic()
    if _LAST_LS_PROC_SCAN_TS > 0.0 and (now_m - _LAST_LS_PROC_SCAN_TS) < 30.0:
        return ("", "")
    _LAST_LS_PROC_SCAN_TS = now_m

    proc_candidates: list[tuple[int, str]] = []
    if os.name == "nt":
        try:
            ps_exe = shutil.which("pwsh") or shutil.which("powershell")
            if ps_exe:
                ps_cmd = (
                    "Get-CimInstance Win32_Process -Filter \"Name LIKE 'language_server%'\" "
                    "| Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
                )
                cp = subprocess.run(
                    [ps_exe, "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=2.5,
                )
                if cp.returncode == 0 and cp.stdout.strip():
                    raw_j = json.loads(cp.stdout.strip())
                    items = raw_j if isinstance(raw_j, list) else ([raw_j] if isinstance(raw_j, dict) else [])
                    for it in items:
                        if isinstance(it, dict):
                            proc_candidates.append((int(it.get("ProcessId") or 0), str(it.get("CommandLine") or "")))
        except Exception:
            pass
    else:
        try:
            cp = subprocess.run(
                ["ps", "-axo", "pid=,args="],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=2.0,
            )
            if cp.returncode == 0:
                for line in cp.stdout.splitlines():
                    if "language_server" not in line:
                        continue
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2 and parts[0].isdigit():
                        proc_candidates.append((int(parts[0]), parts[1]))
        except Exception:
            pass

    for pid, cmdline in proc_candidates[:6]:
        m_tok = _CSRF_CMDLINE_RE.search(cmdline)
        if not m_tok:
            continue
        tok = m_tok.group(1).strip()
        ports: list[int] = [int(m.group(1)) for m in _HTTP_PORT_CMDLINE_RE.finditer(cmdline)]
        if not ports and pid > 0 and os.name != "nt" and shutil.which("lsof"):
            try:
                cp_lsof = subprocess.run(
                    ["lsof", "-Pan", "-p", str(pid), "-iTCP", "-sTCP:LISTEN"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=1.5,
                )
                for m_p in re.finditer(r"(?:127\.0\.0\.1|localhost|\*):(\d{2,5})\b", cp_lsof.stdout):
                    p_num = int(m_p.group(1))
                    if p_num not in ports:
                        ports.append(p_num)
            except Exception:
                pass
        for p_num in ports[:6]:
            hit = _probe_agy_ls_candidate(f"localhost:{p_num}", tok, bridge_con)
            if hit[0]:
                return hit

    return ("", "")


def _resolve_agy_ls_conn(
    bridge_con: sqlite3.Connection | None = None,
    ls_address: str = "",
    csrf_token: str = "",
) -> tuple[str, str]:
    explicit_addr = (ls_address or "").strip()
    explicit_tok = (csrf_token or "").strip()
    if explicit_addr and explicit_tok:
        return (explicit_addr, explicit_tok)
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if addr and tok:
        _persist_agy_ls_conn(bridge_con, addr, tok)
        return (addr, tok)
    if bridge_con is not None:
        row = bridge_con.execute(
            "SELECT source_marker FROM source_versions WHERE source_client = 'agy_ls_conn' AND session_id = 'default'"
        ).fetchone()
        if row and row["source_marker"]:
            try:
                obj = json.loads(row["source_marker"])
                addr = str(obj.get("ls_address") or "").strip()
                tok = str(obj.get("csrf_token") or "").strip()
                if addr and tok:
                    return (addr, tok)
            except Exception:
                pass
    return _discover_live_agy_ls_conn(bridge_con)


def _codex_app_server_isolation_flags() -> list[str]:
    """Build `-c` CLI flags for `codex app-server --stdio` that explicitly disable every configured MCP server and plugin.

    Codex CLI's `-c mcp_servers={}` / `-c plugins={}` perform a deep table merge with `~/.codex/config.toml` and do NOT
    clear existing `[mcp_servers.<name>]` or `[plugins.<name>]` entries, which otherwise causes every ephemeral fork or
    lifecycle RPC to spawn all configured MCP servers (including recursive `codex-agy-bridge` and plugin servers).
    Using bare TOML keys (`[A-Za-z0-9_-]+`) or TOML literal single quotes `'...'` avoids Windows `node codex.js` argv
    double-quote stripping while suppressing nested MCP startup completely (~1.5s total initialization + thread/start).
    """
    cfg_path = (
        CODEX_CONFIG_TOML_FILE
        if CODEX_CONFIG_TOML_FILE != _DEFAULT_CODEX_CONFIG_TOML_FILE or CODEX_DIR == _DEFAULT_CODEX_DIR
        else CODEX_DIR / "config.toml"
    )
    mcp_names: list[str] = []
    plugin_names: list[str] = []
    try:
        if cfg_path.exists():
            import tomllib

            cfg_obj = tomllib.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            mcp_tbl = cfg_obj.get("mcp_servers")
            if isinstance(mcp_tbl, dict):
                mcp_names = [str(k).strip() for k in mcp_tbl.keys() if str(k).strip()]
            plug_tbl = cfg_obj.get("plugins")
            if isinstance(plug_tbl, dict):
                plugin_names = [str(k).strip() for k in plug_tbl.keys() if str(k).strip()]
    except Exception:
        mcp_names = []
        plugin_names = []

    def _toml_key(raw_k: str) -> str:
        return raw_k if re.fullmatch(r"[A-Za-z0-9_-]+", raw_k) else "'" + raw_k.replace("'", "") + "'"

    flags: list[str] = []
    if mcp_names:
        for name in sorted(set(mcp_names)):
            flags.extend(["-c", f"mcp_servers.{_toml_key(name)}.enabled=false"])
    else:
        flags.extend(["-c", "mcp_servers={}"])
    if plugin_names:
        for pname in sorted(set(plugin_names)):
            flags.extend(["-c", f"plugins.{_toml_key(pname)}.enabled=false"])
    else:
        flags.extend(["-c", "plugins={}"])
    flags.extend(["-c", "notify=[]"])
    return flags


class _CodexForkSession:
    """v3.9.6: One private `codex app-server --stdio` process hosting exactly ONE ephemeral child thread forked from
    an Antigravity conversation's 1:1 bound Codex main thread (`thread/fork {ephemeral: true}`).

    Guarantees (verified live on codex-cli 0.166.0): the child inherits 100% of main_tid's rollout history plus its
    preset model/effort, works while ChatGPT.exe holds main_tid's writer lock (fork only READS the rollout), and is
    never persisted (`path: null`): no `state_5.threads` row, no rollout `.jsonl`, no `thread_history_1` rows, no
    `codex.db` catalog entry, no writer-lock file. The child dies with this process (`close()`)."""

    def __init__(self, main_tid: str, agy_cid: str, cwd: str):
        self.main_tid = main_tid
        self.agy_cid = agy_cid
        self.cwd = cwd
        self.proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._responses: dict[int, dict[str, Any]] = {}
        self._cv = threading.Condition()
        self._wlock = threading.Lock()
        self._stderr_tail: list[str] = []
        self.child_id = ""
        self.turn_id = ""
        self.mode = "ephemeral_fork"
        self.status = "idle"
        self.persisted = False
        self.resolved_model = ""
        self.resolved_effort = ""
        self.agy_main_model = ""
        self.agy_main_effort = ""
        self.agy_peer_notice = ""
        self.injected_delta_turns = 0
        self.agent_messages: list[str] = []
        self.file_changes: list[str] = []
        self.commands_run: list[str] = []
        self.errors: list[str] = []
        self.usage: dict[str, Any] = {}
        self.created_at = time.time()
        self.last_activity_ts = time.time()
        self.last_activity = "starting"

    # -- process & JSON-RPC plumbing -------------------------------------------------
    def start(self) -> None:
        runner_prefix, _ = resolve_codex_runner()
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"  # => Codex hooks are no-ops (no UPS injection / watermark consumption)
        self.proc = subprocess.Popen(
            [*runner_prefix, *_codex_app_server_isolation_flags(), "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
        threading.Thread(target=self._read_stdout, name="codex-fork-stdout", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="codex-fork-stderr", daemon=True).start()
        self.rpc("initialize", {"clientInfo": {"name": f"{SERVER_NAME}-fork", "version": SERVER_VERSION}})
        self._send({"jsonrpc": "2.0", "method": "initialized"})

    def _send(self, obj: dict[str, Any]) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        with self._wlock:
            self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _read_stderr(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for line in self.proc.stderr:
            s = line.rstrip()
            if s:
                self._stderr_tail.append(s[:400])
                del self._stderr_tail[:-20]

    def _read_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        for line in self.proc.stdout:
            s = line.strip()
            if not s.startswith("{"):
                continue
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            has_method = "method" in obj
            if "id" in obj and not has_method:
                with self._cv:
                    self._responses[obj["id"]] = obj
                    self._cv.notify_all()
            elif has_method and "id" in obj:
                self._on_server_request(obj)
            elif has_method:
                self._on_note(obj)
        with self._cv:
            if self.status in ("idle", "running"):
                self.status = "failed"
                self.errors.append("codex app-server exited: " + " | ".join(self._stderr_tail[-3:]))
            self._cv.notify_all()

    def rpc(self, method: str, params: dict[str, Any] | None = None, timeout: float = 45.0) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.monotonic() + timeout
        with self._cv:
            while req_id not in self._responses:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"codex app-server timed out during {method}")
                if self.proc is not None and self.proc.poll() is not None:
                    raise RuntimeError(f"codex app-server exited during {method}: {' | '.join(self._stderr_tail[-3:])}")
                self._cv.wait(timeout=min(remaining, 1.0))
            resp = self._responses.pop(req_id)
        if resp.get("error"):
            raise RuntimeError(f"codex app-server {method} failed: {resp['error']}")
        return resp.get("result") or {}

    def _on_server_request(self, obj: dict[str, Any]) -> None:
        """Never block the forked turn: decline approvals / user-input / elicitation requests."""
        method = str(obj.get("method") or "")
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            result: dict[str, Any] | None = {"decision": "decline"}
        elif method in ("execCommandApproval", "applyPatchApproval"):
            result = {"decision": "denied"}
        else:
            result = None
        try:
            if result is not None:
                self._send({"jsonrpc": "2.0", "id": obj.get("id"), "result": result})
            else:
                self._send({
                    "jsonrpc": "2.0",
                    "id": obj.get("id"),
                    "error": {"code": -32601, "message": f"{method} is not supported by codex-agy-bridge fork sessions"},
                })
        except Exception:
            pass
        self.last_activity = f"declined server request {method}"

    def _on_note(self, obj: dict[str, Any]) -> None:
        method = str(obj.get("method") or "")
        params = obj.get("params") or {}
        if not isinstance(params, dict):
            return
        n_tid = str(params.get("threadId") or "")
        if n_tid and self.child_id and n_tid != self.child_id:
            return
        self.last_activity_ts = time.time()
        if method == "item/started":
            itype = str((params.get("item") or {}).get("type") or "")
            if itype:
                self.last_activity = f"{itype} started"
        elif method == "item/completed":
            item = params.get("item") or {}
            itype = str(item.get("type") or "")
            if itype == "agentMessage":
                txt = str(item.get("text") or "").strip()
                if txt:
                    self.agent_messages.append(txt)
            elif itype == "fileChange":
                for ch in item.get("changes") or []:
                    if isinstance(ch, dict):
                        kind = ch.get("kind")
                        kind_s = str(kind.get("type") if isinstance(kind, dict) else kind or "update")
                        self.file_changes.append(f"{kind_s}: {ch.get('path') or ''}")
            elif itype == "commandExecution":
                cmd = item.get("command")
                cmd_s = " ".join(str(c) for c in cmd) if isinstance(cmd, list) else str(cmd or "")
                if cmd_s:
                    self.commands_run.append(f"{cmd_s} (exit={item.get('exitCode')})")
            if itype:
                self.last_activity = f"{itype} completed"
        elif method == "error":
            err = params.get("error") or {}
            msg_e = str(err.get("message") if isinstance(err, dict) else err)
            if msg_e and not params.get("willRetry"):
                self.errors.append(msg_e[:600])
        elif method == "thread/tokenUsage/updated":
            tu = params.get("tokenUsage")
            if isinstance(tu, dict):
                self.usage = tu
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            t_status = str(turn.get("status") or "completed")
            err = turn.get("error")
            if isinstance(err, dict) and err.get("message"):
                self.errors.append(str(err["message"])[:600])
            with self._cv:
                self.status = {"completed": "completed", "interrupted": "aborted", "failed": "failed"}.get(t_status, "completed")
                self._cv.notify_all()
            self.last_activity = f"turn {t_status}"

    # -- turn control -----------------------------------------------------------------
    def wait_turn(self, timeout_s: float, cancel_check_fn: Any = None) -> str:
        deadline = time.monotonic() + max(0.0, timeout_s)
        while True:
            with self._cv:
                if self.status != "running":
                    return self.status
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self.status
                self._cv.wait(timeout=min(remaining, 0.3))
                if self.status != "running":
                    return self.status
            if cancel_check_fn is not None:
                try:
                    rsn = cancel_check_fn()
                except Exception:
                    rsn = ""
                if rsn:
                    self.errors.append(f"Fork interrupted ({rsn})")
                    self.interrupt()
                    return self.status

    def interrupt(self) -> None:
        if self.child_id and self.turn_id and self.status == "running":
            try:
                self.rpc("turn/interrupt", {"threadId": self.child_id, "turnId": self.turn_id}, timeout=15)
            except Exception as exc:
                log_err(f"Warning: fork turn/interrupt failed for {self.child_id}: {exc}")
            self.wait_turn(10)
            with self._cv:
                if self.status == "running":
                    self.status = "aborted"

    def snapshot(self) -> dict[str, Any]:
        terminal = self.status in ("completed", "aborted", "failed")
        return {
            "ok": self.status not in ("failed", "aborted"),
            "aborted": self.status == "aborted",
            "cancelled": self.status == "aborted",
            "mode": self.mode,
            "fork_id": self.child_id,
            "main_thread_id": self.main_tid,
            "agy_conversation_id": self.agy_cid,
            "status": self.status,
            "in_progress": not terminal,
            "last_activity": self.last_activity,
            "elapsed_s": round(time.time() - self.created_at, 1),
            "resolved_model": self.resolved_model,
            "resolved_effort": self.resolved_effort,
            "agy_main_model": self.agy_main_model,
            "agy_main_effort": self.agy_main_effort,
            "agy_peer_notice": self.agy_peer_notice,
            "model_effort_notice": _build_model_effort_notice(
                self.agy_main_model, self.agy_main_effort, self.resolved_model, self.resolved_effort
            ),
            "injected_delta_turns": self.injected_delta_turns,
            "final_reply": self.agent_messages[-1] if self.agent_messages else "",
            "agent_messages": self.agent_messages[-6:],
            "file_changes": list(dict.fromkeys(self.file_changes))[:60],
            "commands_run": self.commands_run[-40:],
            "errors": self.errors[-10:],
            "usage": self.usage,
            "persisted": self.persisted,
            "main_thread_touched": False,
        }

    def close(self, fast: bool = False) -> None:
        with _FORK_LOCK:
            if self.child_id and _FORK_SESSIONS.get(self.child_id) is self:
                _FORK_SESSIONS.pop(self.child_id, None)
        if self.child_id and not fast:
            _clear_active_codex_fork(None, self.child_id)
        if self.persisted and self.child_id:
            _cleanup_persisted_fork_child(self.child_id)
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=0.3 if fast else 6)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None


_FORK_SESSIONS: dict[str, _CodexForkSession] = {}
_ACTIVE_FORK_SESSIONS = _FORK_SESSIONS
_FORK_LOCK = threading.Lock()
_FORK_IDLE_TTL_S = 1800
_FORK_AWAIT_CMDS = ("__AWAIT__", "__AWAIT_ACTIVE_TURN__")
_FORK_ABORT_CMDS = ("__ABORT__", "__CANCEL__", "__INTERRUPT__")
_FORK_DEV_INSTRUCTIONS = (
    "你是主会话 {main_tid} 的临时分叉子代理（ChatGPT Fork Collaborator），由 Antigravity 在同一轮对话中调度协作。"
    "你继承了主会话的全部历史上下文。只完成本轮下发的子任务，并给出结构化结论（改动文件、执行命令、验证结果、未决风险）。"
    "不要向用户提问或请求批准；你的输出会由 Antigravity 汇总进主会话本轮的统一回答。"
    "{agy_peer_notice}"
)
_FORK_FRESH_DEV_INSTRUCTIONS = (
    "你是当前新建会话 {agy_label} 的零持久化临时子代理（ChatGPT Ephemeral Collaborator），由 Antigravity 在首轮对话中调度协作。"
    "只完成本轮下发的子任务，并给出清晰结论（若有改动文件、执行命令、验证结果一并说明）。"
    "不要向用户提问或请求批准；你的输出会由 Antigravity 汇总进主会话的统一回答。"
    "{agy_peer_notice}"
)
_TOML_TOP_MODEL_RE = re.compile(r'^model\s*=\s*["\']([^"\']+)["\']\s*$')
_TOML_TOP_EFFORT_RE = re.compile(r'^model_reasoning_effort\s*=\s*["\']([^"\']+)["\']\s*$')


def _read_codex_default_config_preset() -> dict[str, str]:
    """Read default top-level `model` and `model_reasoning_effort` from ~/.codex/config.toml if configured."""
    cfg_p = _codex_config_toml_path()
    if not cfg_p.exists():
        return {}
    try:
        raw_txt = cfg_p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    if tomllib is not None:
        try:
            parsed = tomllib.loads(raw_txt)
            if isinstance(parsed, dict):
                out: dict[str, str] = {}
                if isinstance(parsed.get("model"), str) and parsed["model"].strip():
                    out["model"] = parsed["model"].strip()
                if isinstance(parsed.get("model_reasoning_effort"), str) and parsed["model_reasoning_effort"].strip():
                    out["reasoning_effort"] = parsed["model_reasoning_effort"].strip()
                return out
        except Exception:
            pass
    out_fb: dict[str, str] = {}
    for ln in raw_txt.splitlines():
        s = ln.strip()
        if s.startswith("["):
            break
        m_m = _TOML_TOP_MODEL_RE.match(s)
        if m_m:
            out_fb["model"] = m_m.group(1).strip()
        m_e = _TOML_TOP_EFFORT_RE.match(s)
        if m_e:
            out_fb["reasoning_effort"] = m_e.group(1).strip()
    return out_fb


# ---------------------------------------------------------------------------
# v4.1.2: Antigravity main-session model / reasoning-effort awareness for ChatGPT ephemeral sub-sessions
# ---------------------------------------------------------------------------
_AGY_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+?)-(?P<effort>xhigh|high|medium|low|minimal)$", re.IGNORECASE)
_AGY_MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._\-]*$")
_AGY_DB_MODEL_TOKEN_RE = re.compile(rb"(?<![A-Za-z0-9_.\-])((?:gemini|claude|gpt|o[134])-[a-z0-9.\-]{1,48}[a-z0-9])(?![A-Za-z0-9_.\-])")
_AGY_MODEL_TOKEN_UPPER = {"gpt": "GPT", "oss": "OSS", "ai": "AI", "xl": "XL"}
_AGY_DEFAULT_MODEL_LABEL = "Antigravity 默认模型"


def _humanize_agy_model_id(base_id: str) -> str:
    """`gemini-4-carbon` -> `Gemini 4 Carbon`, `claude-opus-5-5` -> `Claude Opus 5.5`, `gpt-oss-120b` -> `GPT OSS 120B`."""
    b = (base_id or "").strip()
    if not b or not _AGY_MODEL_ID_RE.match(b):
        return b
    toks = [t for t in b.split("-") if t]
    merged: list[str] = []
    for t in toks:
        if t.isdigit() and len(t) <= 2 and merged and merged[-1].replace(".", "").isdigit() and len(merged[-1].split(".")[-1]) <= 2:
            merged[-1] = f"{merged[-1]}.{t}"
        else:
            merged.append(t)
    out: list[str] = []
    for t in merged:
        low = t.lower()
        if low in _AGY_MODEL_TOKEN_UPPER:
            out.append(_AGY_MODEL_TOKEN_UPPER[low])
        elif t[0].isdigit():
            out.append(t.upper())
        else:
            out.append(t[:1].upper() + t[1:])
    return " ".join(out)


def _parse_agy_model_effort(raw_model: str) -> tuple[str, str]:
    """Split an Antigravity `modelName` (`gemini-4-carbon-high`) into (`Gemini 4 Carbon`, `high`); effort '' if absent."""
    r = (raw_model or "").strip()
    if not r:
        return "", ""
    if r.lower() == "auto":
        return "auto", "auto"
    m = _AGY_EFFORT_SUFFIX_RE.match(r)
    if m and _AGY_MODEL_ID_RE.match(r.lower()):
        return _humanize_agy_model_id(m.group("base").lower()), m.group("effort").lower()
    return _humanize_agy_model_id(r), ""


def _read_agy_conv_db_model(agy_cid: str) -> str:
    """Best-effort: latest generator model id recorded in `conversations/<cid>.db` (`gen_metadata`), '' if unknown."""
    cid = (agy_cid or "").strip()
    if not cid:
        return ""
    db_p = AGY_CONVERSATIONS_DIR / f"{cid}.db"
    if not db_p.exists():
        return ""
    try:
        con = sqlite3.connect(f"file:{db_p.as_posix()}?mode=ro", uri=True, timeout=1.0)
    except Exception:
        return ""
    try:
        rows = con.execute("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT 6").fetchall()
    except Exception:
        rows = []
    finally:
        try:
            con.close()
        except Exception:
            pass
    for (blob,) in rows:
        if isinstance(blob, str):
            blob = blob.encode("utf-8", errors="replace")
        if not isinstance(blob, (bytes, bytearray)):
            continue
        found = list(dict.fromkeys(m.decode("utf-8", errors="replace") for m in _AGY_DB_MODEL_TOKEN_RE.findall(bytes(blob))))
        if not found or len(found) > 2:
            continue  # a model catalog / tool-list blob, not the generator step
        with_effort = [f for f in found if _AGY_EFFORT_SUFFIX_RE.match(f)]
        return with_effort[0] if with_effort else found[0]
    return ""


def _record_agy_conv_model(bridge_con: sqlite3.Connection, conv_id: str, model_name: str) -> None:
    """Remember the Antigravity main session's current `modelName` (from hook stdin) in `source_versions('agy_conv_model')`."""
    cid = (conv_id or "").strip()
    mn = (model_name or "").strip()
    if not cid or not mn:
        return
    try:
        row = bridge_con.execute(
            "SELECT source_marker, updated_at FROM source_versions WHERE source_client = 'agy_conv_model' AND session_id = ?",
            (cid,),
        ).fetchone()
        ts_m = now_ts()
        if row and str(row[0] or "") == mn and ts_m - int(row[1] or 0) < 300:
            return
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('agy_conv_model', ?, ?, 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                updated_at = excluded.updated_at
            """,
            (cid, mn, ts_m),
        )
        bridge_con.commit()
    except Exception as exc:
        log_err(f"Warning: recording agy_conv_model for {cid} failed: {exc}")


def _resolve_agy_session_model_and_effort(
    bridge_con: sqlite3.Connection | None,
    agy_cid: str,
    explicit_agy_model: str = "",
    explicit_agy_effort: str = "",
) -> tuple[str, str, str]:
    """Return (model_display, effort_display, raw_id) of the Antigravity main session.
    Priority: explicit args -> source_versions('agy_conv_model') -> conversations/<cid>.db -> ('Antigravity 默认模型', 'default', '')."""
    raw_id = (explicit_agy_model or "").strip()
    cid = (agy_cid or "").strip()
    if not raw_id and cid and bridge_con is not None:
        try:
            row = bridge_con.execute(
                "SELECT source_marker FROM source_versions WHERE source_client = 'agy_conv_model' AND session_id = ?",
                (cid,),
            ).fetchone()
            if row and str(row[0] or "").strip():
                raw_id = str(row[0]).strip()
        except Exception:
            pass
    if not raw_id and cid:
        try:
            raw_id = _read_agy_conv_db_model(cid)
        except Exception:
            raw_id = ""
    model_disp, effort_parsed = _parse_agy_model_effort(raw_id)
    effort = (explicit_agy_effort or "").strip().lower() or effort_parsed or "default"
    if not model_disp:
        return _AGY_DEFAULT_MODEL_LABEL, effort, ""
    return model_disp, effort, raw_id


def _build_agy_peer_notice(agy_m: str, agy_e: str) -> str:
    """Reading A: one sentence telling the ChatGPT ephemeral sub-session which model/effort the Antigravity main session uses."""
    return f"协同提示：当前调用你的 Antigravity 主会话正在使用模型 `{agy_m or _AGY_DEFAULT_MODEL_LABEL}`，推理强度 `{agy_e or 'default'}`。"


def _build_model_effort_notice(agy_m: str, agy_e: str, c_m: str, c_e: str) -> str:
    """Reading B: one sentence for the Antigravity main session / user naming both sides' model and effort."""
    return (
        f"本次协作模型信息：Antigravity 主会话使用 `{agy_m or _AGY_DEFAULT_MODEL_LABEL}`（推理强度：`{agy_e or 'default'}`），"
        f"ChatGPT 临时子会话使用 `{c_m or 'codex-default'}`（推理强度：`{c_e or 'default'}`）。"
    )


def _cleanup_persisted_fork_child(child_id: str) -> None:
    """Defense in depth for a non-ephemeral (fallback/regression) fork child: hide + delete + forget it."""
    cid = (child_id or "").strip()
    if not cid:
        return
    try:
        _sync_codex_desktop_catalog_db(cid, action="remove")
    except Exception:
        pass
    try:
        codex_delete_thread(cid)
    except Exception as exc:
        log_err(f"Warning: deleting persisted fork child {cid} failed: {exc}")
    try:
        con = init_bridge_db()
        try:
            con.execute("DELETE FROM source_versions WHERE source_client = 'codex_fork_child' AND session_id = ?", (cid,))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _reap_fork_sessions(now: float | None = None, close_all: bool = False, fast_kill: bool = False) -> int:
    """Close fork sessions whose turn finished or that were abandoned (idle > TTL). Returns number closed."""
    ts = time.time() if now is None else now
    with _FORK_LOCK:
        cands = list(_FORK_SESSIONS.values())
    closed = 0
    for sess in cands:
        dead = sess.proc is None or sess.proc.poll() is not None
        idle = ts - max(sess.last_activity_ts, sess.created_at) > _FORK_IDLE_TTL_S
        if close_all or dead or idle:
            if not fast_kill:
                try:
                    if not dead:
                        sess.interrupt()
                except Exception:
                    pass
            sess.close(fast=fast_kill)
            closed += 1
    return closed


def _close_all_fork_sessions() -> None:
    try:
        _reap_fork_sessions(close_all=True, fast_kill=True)
    except Exception:
        pass


atexit.register(_close_all_fork_sessions)


def _collect_fork_residual_agy_delta(
    bridge_con: sqlite3.Connection,
    main_tid: str,
    agy_cid: str,
    max_chars: int = 12000,
) -> tuple[str, int]:
    """Completed Antigravity turns of `agy_cid` NOT yet projected into main_tid's rollout (read-only; no watermark
    advance, no pending-file write, no ingest -> the parent's in-flight turn is never leaked/projected early)."""
    if not agy_cid:
        return "", 0
    if main_tid:
        last_turn, _last_mem, last_hash = _get_clamped_agy_watermark(bridge_con, main_tid, agy_cid)
    else:
        last_turn, last_hash = 0, ""
    rows = bridge_con.execute(
        "SELECT turn_index, user_text, assistant_text, meta_text, content_hash, created_at "
        "FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? "
        "AND is_handoff_seed = 0 AND TRIM(assistant_text) != '' "
        "AND (turn_index > ? OR (turn_index = ? AND content_hash != ? AND content_hash != '')) "
        "ORDER BY turn_index ASC",
        (agy_cid, last_turn, last_turn, last_hash),
    ).fetchall()
    if not rows:
        return "", 0
    projected_blob = b""
    if main_tid:
        try:
            rp_path: Path | None = None
            con_ro = open_ro_sqlite(CODEX_STATE_DB)
            if con_ro:
                try:
                    tr = con_ro.execute("SELECT rollout_path FROM threads WHERE id = ?", (main_tid,)).fetchone()
                    if tr and tr["rollout_path"]:
                        rp_path = Path(strip_win_extended_prefix(tr["rollout_path"]))
                finally:
                    con_ro.close()
            if rp_path is not None and rp_path.exists() and rp_path.suffix == ".jsonl":
                projected_blob = rp_path.read_bytes()
        except Exception:
            projected_blob = b""
    kept: list[sqlite3.Row] = []
    for r in rows:
        u_t = str(r["user_text"] or "")
        a_t = str(r["assistant_text"] or "")
        if _is_codex_delegation_echo_turn(u_t, a_t, str(r["meta_text"] or "")):
            continue
        chash = str(r["content_hash"] or _turn_content_hash(u_t.strip(), a_t.strip()))
        base_id = f"agy_mirror_{agy_cid[:8]}_t{int(r['turn_index'])}_{chash[:8]}".encode("utf-8")
        if base_id in projected_blob:
            continue
        kept.append(r)
    if not kept:
        return "", 0
    parts = [
        "<unified_session_history_sync>",
        "[同一会话跨端实时记忆同步 — 以下 Antigravity 轮次发生在上文历史之后、紧接在本轮子任务之前]",
    ]
    for r in kept:
        ts_str = fmt_ts(r["created_at"])
        parts.append(f"### [同会话最新历史轮次 #{int(r['turn_index'])}{' | ' + ts_str if ts_str else ''}]")
        parts.append(f"用户 (USER): {truncate_text(str(r['user_text'] or ''), 1200)}")
        parts.append(f"助手 (ASSISTANT): {truncate_text(_strip_next_step_suggestions(str(r['assistant_text'] or '')), 2200)}")
    parts.append("</unified_session_history_sync>")
    return truncate_text("\n".join(parts), max_chars), len(kept)


def _build_fork_fallback_seed(bridge_con: sqlite3.Connection, main_tid: str, max_turns: int = 30, max_chars: int = 60000) -> str:
    """History seed for the fallback ephemeral `thread/start` when main_tid cannot be forked (archived / no rollout)."""
    rows = bridge_con.execute(
        "SELECT turn_index, user_text, assistant_text FROM conversation_turn_ledger "
        "WHERE source_client = 'codex' AND session_id = ? AND (is_handoff_seed = 0 OR turn_key LIKE '%agy_mirror_%') "
        "ORDER BY turn_index DESC LIMIT ?",
        (main_tid, max_turns),
    ).fetchall()
    if not rows:
        return ""
    parts = [f"<main_session_history thread_id=\"{main_tid}\">"]
    for r in reversed(rows):
        parts.append(f"### Turn #{int(r['turn_index'])}")
        if r["user_text"]:
            parts.append(f"USER: {truncate_text(str(r['user_text']), 1500)}")
        if r["assistant_text"]:
            parts.append(f"ASSISTANT: {truncate_text(_strip_next_step_suggestions(str(r['assistant_text'])), 2500)}")
    parts.append("</main_session_history>")
    return truncate_text("\n".join(parts), max_chars)


def codex_fork_run(
    bridge_con: sqlite3.Connection,
    cwd: str,
    prompt: str,
    agy_conversation_id: str = "",
    thread_id: str = "",
    fork_id: str = "",
    sandbox: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: int = 110,
    inject_agy_delta: bool = True,
    agy_model: str | None = None,
    agy_reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Run a same-turn collaboration sub-task in an EPHEMERAL child forked from the bound Codex main thread."""
    _reap_fork_sessions()
    p_clean = (prompt or "").strip()
    wait_s = float(max(5, min(int(timeout_seconds or 110), 115)))
    is_await = p_clean in _FORK_AWAIT_CMDS
    is_abort = p_clean in _FORK_ABORT_CMDS

    agy_cid = (agy_conversation_id or "").strip()
    parent_cid = _agy_parent_conversation_id(agy_cid) if agy_cid else ""
    if parent_cid:
        agy_cid = parent_cid  # a subagent passed its own id -> use the parent (main) conversation

    if is_await or is_abort:
        fid = (fork_id or "").strip()
        with _FORK_LOCK:
            sess = _FORK_SESSIONS.get(fid) if fid else None
            if sess is None and not fid:
                live = [s for s in list(_FORK_SESSIONS.values()) if not agy_cid or s.agy_cid == agy_cid]
                sess = max(live, key=lambda s: s.created_at) if live else None
        if sess is None:
            return {"ok": False, "mode": "ephemeral_fork", "status": "not_found", "in_progress": False, "fork_id": fid,
                    "error": "No live fork session (already finished and destroyed, or never started)."}
        _commit_if_in_transaction(bridge_con)
        if is_abort:
            sess.interrupt()
            snap = sess.snapshot()
            sess.close()
            return snap
        tls_ev_await = _update_tls_inflight_ctx(agy_id=sess.agy_cid or agy_cid, codex_tid=sess.main_tid, fork_id=sess.child_id)
        mon_await = _AgyTurnCancelMonitor(
            agy_id=sess.agy_cid or agy_cid,
            codex_tid=sess.main_tid,
            start_ms=int(sess.created_at * 1000),
            tls_cancel_event=tls_ev_await,
            bridge_con=bridge_con,
        )
        mon_await.poll(force_ls=True)
        sess.wait_turn(wait_s, cancel_check_fn=mon_await.poll)
        snap = sess.snapshot()
        if not snap["in_progress"]:
            sess.close()
        return snap

    if not p_clean:
        raise ValueError("prompt is required (or '__AWAIT__' / '__ABORT__' with fork_id).")
    cwd_clean = strip_win_extended_prefix(cwd)
    if not cwd_clean or not Path(cwd_clean).exists():
        raise ValueError(f"Workspace directory does not exist: {cwd}")
    explicit_tid = (thread_id or "").strip()
    if not agy_cid and not explicit_tid:
        active_row = bridge_con.execute(
            "SELECT source_marker, updated_at FROM source_versions "
            "WHERE source_client = 'active_agy_conv' AND session_id = ?",
            (normalize_path(cwd_clean),),
        ).fetchone()
        if active_row and (now_ts() - int(active_row["updated_at"] or 0)) <= 600:
            cand_cid = str(active_row["source_marker"] or "").strip()
            if cand_cid:
                p_cand = _agy_parent_conversation_id(cand_cid)
                if p_cand:
                    agy_cid = p_cand
                elif not _is_agy_subagent_conversation(cand_cid):
                    agy_cid = cand_cid

    if explicit_tid:
        main_tid = explicit_tid
    elif agy_cid:
        # v3.9.9: Strict 1:1 partner isolation — NEVER fall back to lookup_binding(cwd, "") (another session's thread)!
        main_tid = _resolve_partner_codex_id(bridge_con, cwd_clean, agy_cid, isolate_owned_mirrors=True)
    else:
        binding = lookup_binding(bridge_con, cwd_clean, "")
        main_tid = str((binding or {}).get("codex_thread_id") or "")
    if main_tid and not agy_cid:
        agy_cid = _resolve_partner_agy_id(bridge_con, cwd_clean, main_tid, "")
    _clear_agy_cancel_signal(bridge_con, agy_id=agy_cid, codex_tid=main_tid)

    sandbox_val = (sandbox or "workspace-write").strip()
    if sandbox_val not in ALLOWED_SANDBOXES:
        raise ValueError(f"Invalid sandbox '{sandbox_val}'. Must be one of {sorted(ALLOWED_SANDBOXES)}")
    preset = get_codex_thread_preset(main_tid) if main_tid else _read_codex_default_config_preset()
    # v4.1.2 Reading A: tell the ChatGPT child (1 sentence) which model / effort the Antigravity main session uses
    agy_m, agy_e, _agy_raw = _resolve_agy_session_model_and_effort(
        bridge_con, agy_cid, str(agy_model or ""), str(agy_reasoning_effort or "")
    )
    agy_peer_notice = _build_agy_peer_notice(agy_m, agy_e)
    dev_inst = (
        _FORK_DEV_INSTRUCTIONS.format(main_tid=main_tid, agy_peer_notice=agy_peer_notice)
        if main_tid
        else _FORK_FRESH_DEV_INSTRUCTIONS.format(agy_label=agy_cid or cwd_clean, agy_peer_notice=agy_peer_notice)
    )

    sess = _CodexForkSession(main_tid, agy_cid, cwd_clean)
    sess.agy_main_model = agy_m
    sess.agy_main_effort = agy_e
    sess.agy_peer_notice = agy_peer_notice
    fallback_reason = ""
    _commit_if_in_transaction(bridge_con)
    try:
        sess.start()
        if main_tid:
            fork_params: dict[str, Any] = {
                "threadId": main_tid,
                "ephemeral": True,
                "excludeTurns": True,
                "threadSource": "subagent",
                "approvalPolicy": "never",
                "sandbox": sandbox_val,
                "cwd": cwd_clean,
                "developerInstructions": dev_inst,
            }
            if (model or "").strip():
                fork_params["model"] = model.strip()
            try:
                res = sess.rpc("thread/fork", fork_params, timeout=60)
            except RuntimeError as exc:
                fallback_reason = str(exc)
                res = {}
            if fallback_reason:
                # Fallback: brand-new EPHEMERAL thread seeded with main_tid's history (still zero persistence)
                sess.mode = "ephemeral_seeded"
                start_params: dict[str, Any] = {
                    "cwd": cwd_clean,
                    "ephemeral": True,
                    "threadSource": "subagent",
                    "approvalPolicy": "never",
                    "sandbox": sandbox_val,
                    "developerInstructions": dev_inst,
                }
                eff_model = (model or "").strip() or preset.get("model") or ""
                if eff_model:
                    start_params["model"] = eff_model
                res = sess.rpc("thread/start", start_params, timeout=60)
        else:
            # v3.9.9 Turn-1 brand-new unbound session: zero-persistence `ephemeral_fresh` subagent
            sess.mode = "ephemeral_fresh"
            fresh_params: dict[str, Any] = {
                "cwd": cwd_clean,
                "ephemeral": True,
                "threadSource": "subagent",
                "approvalPolicy": "never",
                "sandbox": sandbox_val,
                "developerInstructions": dev_inst,
            }
            eff_model = (model or "").strip() or preset.get("model") or ""
            if eff_model:
                fresh_params["model"] = eff_model
            res = sess.rpc("thread/start", fresh_params, timeout=60)
        th = res.get("thread") or {}
        sess.child_id = str(th.get("id") or "").strip()
        if not sess.child_id:
            raise RuntimeError(f"fork/start returned no thread id: {str(res)[:300]}")
        # v4.1.2 Reading B: always-non-empty child model / effort for the one-sentence `model_effort_notice`
        cfg_preset = _read_codex_default_config_preset()
        sess.resolved_model = str(
            res.get("model") or th.get("model") or (model or "").strip() or preset.get("model")
            or cfg_preset.get("model") or "codex-default"
        )
        sess.resolved_effort = str(
            (reasoning_effort or "").strip() or res.get("reasoningEffort") or th.get("reasoningEffort")
            or preset.get("reasoning_effort") or cfg_preset.get("reasoning_effort") or "default"
        )
        if th.get("ephemeral") is not True or th.get("path"):
            sess.persisted = True
            bridge_con.execute(
                "INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                "VALUES ('codex_fork_child', ?, ?, 0, ?) ON CONFLICT(source_client, session_id) DO UPDATE SET "
                "source_marker = excluded.source_marker, updated_at = excluded.updated_at",
                (sess.child_id, json.dumps({"main_tid": main_tid, "agy_cid": agy_cid}), now_ts()),
            )
            bridge_con.commit()
            try:
                _sync_codex_desktop_catalog_db(sess.child_id, action="remove")
            except Exception:
                pass

        inject_items: list[dict[str, Any]] = []
        if sess.mode == "ephemeral_seeded" and main_tid:
            seed = _build_fork_fallback_seed(bridge_con, main_tid)
            if seed:
                inject_items.append({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": seed}]})
        if inject_agy_delta and agy_cid:
            try:
                delta_txt, delta_n = _collect_fork_residual_agy_delta(bridge_con, main_tid, agy_cid)
            except Exception as exc:
                log_err(f"Warning: fork residual delta failed: {exc}")
                delta_txt, delta_n = "", 0
            if delta_txt:
                sess.injected_delta_turns = delta_n
                inject_items.append({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": delta_txt}]})
        if inject_items:
            sess.rpc("thread/inject_items", {"threadId": sess.child_id, "items": inject_items}, timeout=30)

        turn_params: dict[str, Any] = {
            "threadId": sess.child_id,
            "input": [{"type": "text", "text": p_clean, "text_elements": []}],
        }
        if (reasoning_effort or "").strip():
            turn_params["effort"] = reasoning_effort.strip()
        elif sess.mode in ("ephemeral_seeded", "ephemeral_fresh") and preset.get("reasoning_effort"):
            turn_params["effort"] = preset["reasoning_effort"]
        with sess._cv:
            sess.status = "running"
        t_res = sess.rpc("turn/start", turn_params, timeout=60)
        sess.turn_id = str((t_res.get("turn") or {}).get("id") or "")
        with _FORK_LOCK:
            _FORK_SESSIONS[sess.child_id] = sess
        _save_active_codex_fork(bridge_con, sess.child_id, agy_id=agy_cid, main_tid=main_tid)
        tls_ev_new_fk = _update_tls_inflight_ctx(agy_id=agy_cid, codex_tid=main_tid, fork_id=sess.child_id)
    except Exception:
        sess.close()
        raise

    try:
        record_event(
            bridge_con,
            cwd_clean,
            CLIENT_MODE,
            "codex_fork_run",
            f"Ephemeral fork {sess.child_id} of {main_tid or '(fresh)'} ({sess.mode})",
            details=truncate_text(p_clean, 1500),
            codex_thread_id=main_tid,
            agy_conversation_id=agy_cid,
        )
    except Exception:
        pass
    _commit_if_in_transaction(bridge_con)

    mon_fk_new = _AgyTurnCancelMonitor(
        agy_id=agy_cid,
        codex_tid=main_tid,
        start_ms=int(sess.created_at * 1000),
        tls_cancel_event=tls_ev_new_fk,
        bridge_con=bridge_con,
    )
    mon_fk_new.poll(force_ls=True)
    sess.wait_turn(wait_s, cancel_check_fn=mon_fk_new.poll)
    snap = sess.snapshot()
    if fallback_reason:
        snap["fallback_reason"] = truncate_text(fallback_reason, 300)
    if not snap["in_progress"]:
        sess.close()
    return snap


class _CodexAppServerClient:
    """Official lightweight client for `codex app-server --stdio` thread lifecycle RPCs."""

    def __init__(self, timeout_s: int = 25):
        self.timeout_s = timeout_s
        self.proc: subprocess.Popen[str] | None = None
        self._next_id = 1

    def __enter__(self) -> "_CodexAppServerClient":
        runner_prefix, _ = resolve_codex_runner()
        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"
        self.proc = subprocess.Popen(
            [*runner_prefix, *_codex_app_server_isolation_flags(), "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
        self.call("initialize", {"clientInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}})
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()
        return self

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None and self.proc.stdout is not None
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            line = self.proc.stdout.readline()
            if not line:
                err_txt = self.proc.stderr.read() if self.proc.stderr else ""
                raise RuntimeError(f"codex app-server EOF during {method}: {err_txt[:300]}")
            s = line.strip()
            if not s or not s.startswith("{"):
                continue
            try:
                obj = json.loads(s)
            except Exception:
                continue
            if obj.get("id") == req_id:
                if "error" in obj and obj["error"]:
                    raise RuntimeError(f"codex app-server {method} failed: {obj['error']}")
                return obj.get("result") or {}
        raise TimeoutError(f"codex app-server timed out during {method}")

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=8)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass


def _run_codex_cli_lifecycle(subcmd: str, extra_args: list[str], timeout_s: int = 20) -> str:
    runner_prefix, _ = resolve_codex_runner()
    child_env = os.environ.copy()
    child_env["PYTHONUTF8"] = "1"
    child_env["CODEX_AGY_IN_SUBPROCESS"] = "1"
    proc = subprocess.run(
        [*runner_prefix, subcmd, *extra_args],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout_s,
        env=child_env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"codex {subcmd} failed: {(proc.stderr or proc.stdout).strip()}")
    return (proc.stdout or "").strip()


def _parse_codex_source_fields(raw_source: Any) -> tuple[str, str | None]:
    """Decode `threads.source` into `(source_kind, source_detail)` matching Codex Desktop catalog expectations."""
    s = str(raw_source or "").strip()
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and isinstance(obj.get("custom"), str):
                return ("custom", obj["custom"])
        except Exception:
            pass
    return (s or "vscode", None)


_RECONCILE_PING_TID = "__codex_agy_reconcile_ping__"


def _sync_codex_desktop_catalog_db(thread_id: str, action: str = "upsert") -> bool:
    """Keep Codex Desktop's `local_thread_catalog` SQLite (`codex.db` / `codex-dev.db`) in sync for live UI updates."""
    tid = (thread_id or "").strip()
    if not tid:
        return False

    eff_action = "remove" if action == "remove" else "upsert"
    row_data: dict[str, Any] | None = None
    if eff_action == "upsert" and tid != _RECONCILE_PING_TID:
        con_s = open_ro_sqlite(CODEX_STATE_DB)
        if not con_s:
            eff_action = "remove"
        else:
            try:
                r = con_s.execute(
                    "SELECT id, cwd, title, name, preview, first_user_message, created_at, updated_at, "
                    "recency_at, source, thread_source, model_provider, git_branch, archived "
                    "FROM threads WHERE id = ?",
                    (tid,),
                ).fetchone()
                if r is None or int(r["archived"] or 0) != 0:
                    eff_action = "remove"
                else:
                    row_data = dict(r)
            except Exception as exc:
                log_err(f"Warning: reading state_5.sqlite for catalog sync of {tid} failed: {exc}")
                return False
            finally:
                con_s.close()

    synced_any = False
    for db_path in CODEX_DESKTOP_CATALOG_DBS:
        if not db_path.exists():
            continue
        try:
            con_c = sqlite3.connect(str(db_path), timeout=5.0)
            try:
                con_c.execute("PRAGMA busy_timeout=5000")
                has_tbl = con_c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_thread_catalog'"
                ).fetchone()
                if not has_tbl:
                    continue
                with con_c:
                    con_c.execute("INSERT OR IGNORE INTO local_thread_catalog_sync_state (host_id) VALUES ('local')")
                    con_c.execute(
                        "INSERT INTO local_thread_catalog_hosts (host_id, host_kind) VALUES ('local', 'local') "
                        "ON CONFLICT(host_id) DO UPDATE SET host_kind = excluded.host_kind"
                    )
                    con_c.execute(
                        "UPDATE local_thread_catalog_sync_state SET observation_sequence = observation_sequence + 1 "
                        "WHERE host_id = 'local'"
                    )
                    seq_row = con_c.execute(
                        "SELECT observation_sequence FROM local_thread_catalog_sync_state WHERE host_id = 'local'"
                    ).fetchone()
                    obs_seq = int(seq_row[0]) if seq_row else 1

                    if eff_action == "remove":
                        con_c.execute(
                            "DELETE FROM local_thread_catalog WHERE host_id = 'local' AND thread_id = ?",
                            (tid,),
                        )
                        con_c.execute(
                            "DELETE FROM local_thread_catalog_scan_entries WHERE host_id = 'local' AND thread_id = ?",
                            (tid,),
                        )
                    else:
                        if tid == _RECONCILE_PING_TID:
                            now_val = float(now_ts())
                            ping_ts = max(1.0, now_val - 864000.0)
                            con_c.execute(
                                "DELETE FROM local_thread_catalog_scan_entries WHERE host_id = 'local' AND thread_id = ?",
                                (_RECONCILE_PING_TID,),
                            )
                            con_c.execute(
                                """
                                INSERT INTO local_thread_catalog (
                                    host_id, thread_id, display_title, source_created_at, source_updated_at,
                                    source_recency_at, cwd, source_kind, source_detail, thread_source,
                                    model_provider, git_branch, project_id, conversation_origin,
                                    trial_conversation_type, chatgpt_async_status, observation_sequence,
                                    pending_observed_title, missing_candidate
                                ) VALUES ('local', ?, '', ?, ?, ?, '', 'vscode', NULL, 'user', 'openai', NULL, NULL, NULL, NULL, NULL, ?, 0, 0)
                                ON CONFLICT(host_id, thread_id) DO UPDATE SET
                                    observation_sequence = excluded.observation_sequence,
                                    missing_candidate = 0
                                """,
                                (_RECONCILE_PING_TID, ping_ts, ping_ts, ping_ts, obs_seq),
                            )
                        else:
                            assert row_data is not None
                            display_title = compact_title(
                                row_data.get("name") or row_data.get("title"),
                                row_data.get("preview") or row_data.get("first_user_message") or "",
                                max_len=80,
                            )
                            if not display_title:
                                display_title = str(row_data.get("cwd") or tid)
                            now_val = float(now_ts())
                            created_at = float(row_data.get("created_at") or row_data.get("updated_at") or now_val)
                            updated_at = max(float(row_data.get("updated_at") or 0.0), now_val)
                            recency_at = float(row_data.get("recency_at") or updated_at)
                            cwd_str = strip_win_extended_prefix(str(row_data.get("cwd") or ""))
                            src_kind, src_detail = _parse_codex_source_fields(row_data.get("source"))
                            t_src = str(row_data.get("thread_source") or "user")
                            m_prov = str(row_data.get("model_provider") or "openai")
                            g_branch = row_data.get("git_branch")

                            con_c.execute(
                                "DELETE FROM local_thread_catalog_scan_entries WHERE host_id = 'local' AND thread_id = ? AND removed = 1",
                                (tid,),
                            )
                            con_c.execute(
                                """
                                INSERT INTO local_thread_catalog (
                                    host_id, thread_id, display_title, source_created_at, source_updated_at,
                                    source_recency_at, cwd, source_kind, source_detail, thread_source,
                                    model_provider, git_branch, project_id, conversation_origin,
                                    trial_conversation_type, chatgpt_async_status, observation_sequence,
                                    pending_observed_title, missing_candidate
                                ) VALUES ('local', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, 1, 0)
                                ON CONFLICT(host_id, thread_id) DO UPDATE SET
                                    display_title = excluded.display_title,
                                    source_created_at = excluded.source_created_at,
                                    source_updated_at = excluded.source_updated_at,
                                    source_recency_at = excluded.source_recency_at,
                                    cwd = excluded.cwd,
                                    source_kind = excluded.source_kind,
                                    source_detail = excluded.source_detail,
                                    thread_source = COALESCE(excluded.thread_source, local_thread_catalog.thread_source),
                                    model_provider = excluded.model_provider,
                                    git_branch = excluded.git_branch,
                                    observation_sequence = excluded.observation_sequence,
                                    pending_observed_title = 1,
                                    missing_candidate = 0
                                """,
                                (
                                    tid,
                                    display_title,
                                    created_at,
                                    updated_at,
                                    recency_at,
                                    cwd_str,
                                    src_kind,
                                    src_detail,
                                    t_src,
                                    m_prov,
                                    g_branch,
                                    obs_seq,
                                ),
                            )
                            # Arm a harmless ping row so thread-archived IPC forces ThreadCatalogService.publishStatus("local")
                            ping_ts = max(1.0, created_at - 864000.0)
                            con_c.execute(
                                """
                                INSERT INTO local_thread_catalog (
                                    host_id, thread_id, display_title, source_created_at, source_updated_at,
                                    source_recency_at, cwd, source_kind, source_detail, thread_source,
                                    model_provider, git_branch, project_id, conversation_origin,
                                    trial_conversation_type, chatgpt_async_status, observation_sequence,
                                    pending_observed_title, missing_candidate
                                ) VALUES ('local', ?, '', ?, ?, ?, ?, ?, NULL, 'user', 'openai', NULL, NULL, NULL, NULL, NULL, ?, 0, 0)
                                ON CONFLICT(host_id, thread_id) DO UPDATE SET
                                    cwd = excluded.cwd,
                                    observation_sequence = excluded.observation_sequence,
                                    missing_candidate = 0
                                """,
                                (_RECONCILE_PING_TID, ping_ts, ping_ts, ping_ts, cwd_str, src_kind, obs_seq),
                            )
                            con_c.execute(
                                "UPDATE local_thread_catalog_sync_state "
                                "SET watermark_updated_at = MAX(COALESCE(watermark_updated_at, 0), ?) "
                                "WHERE host_id = 'local'",
                                (updated_at,),
                            )

                    con_c.execute(
                        "UPDATE local_thread_catalog_metadata SET catalog_revision = catalog_revision + 1 WHERE id = 1"
                    )
                synced_any = True
            finally:
                con_c.close()
        except Exception as exc:
            log_err(f"Warning: syncing {db_path} for {tid} ({eff_action}) failed: {exc}")
    return synced_any


def _write_codex_ipc_frame(fp: Any, obj: dict[str, Any]) -> None:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fp.write(struct.pack("<I", len(raw)) + raw)


def _read_codex_ipc_frame(fp: Any) -> dict[str, Any] | None:
    hdr = fp.read(4)
    if len(hdr) < 4:
        return None
    length = struct.unpack("<I", hdr)[0]
    if length == 0 or length > 0x10000000:
        return None
    buf = bytearray()
    while len(buf) < length:
        chunk = fp.read(length - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    obj = json.loads(buf.decode("utf-8", errors="replace"))
    return obj if isinstance(obj, dict) else None


def _is_in_codex_desktop_catalog_db(thread_id: str) -> bool:
    tid = (thread_id or "").strip()
    if not tid:
        return False
    cat_db = CODEX_DESKTOP_CATALOG_DBS[0]
    if not cat_db.exists():
        return False
    con = open_ro_sqlite(cat_db)
    if not con:
        return False
    try:
        row = con.execute(
            "SELECT 1 FROM local_thread_catalog WHERE host_id = 'local' AND thread_id = ?",
            (tid,),
        ).fetchone()
        return row is not None
    finally:
        con.close()


def _wait_codex_desktop_catalog_removed(thread_id: str, timeout_s: float = 0.55) -> bool:
    deadline = time.monotonic() + max(0.05, float(timeout_s))
    while time.monotonic() < deadline:
        if not _is_in_codex_desktop_catalog_db(thread_id):
            return True
        time.sleep(0.025)
    return not _is_in_codex_desktop_catalog_db(thread_id)


def _resolve_codex_thread_cwd(thread_id: str, fallback_cwd: str = "") -> str:
    clean_fb = strip_win_extended_prefix(fallback_cwd).strip()
    if clean_fb:
        return clean_fb
    tid = (thread_id or "").strip()
    if tid and tid != _RECONCILE_PING_TID:
        raw_val = ""
        con_s = open_ro_sqlite(CODEX_STATE_DB)
        if con_s is not None:
            try:
                row = con_s.execute("SELECT cwd FROM threads WHERE id = ?", (tid,)).fetchone()
                if row and row["cwd"]:
                    raw_val = strip_win_extended_prefix(str(row["cwd"])).strip()
            except Exception:
                pass
            finally:
                con_s.close()
        if not raw_val:
            con_c = open_ro_sqlite(CODEX_DESKTOP_CATALOG_DBS[0])
            if con_c is not None:
                try:
                    row_c = con_c.execute(
                        "SELECT cwd FROM local_thread_catalog WHERE host_id = 'local' AND thread_id = ?",
                        (tid,),
                    ).fetchone()
                    if row_c and row_c["cwd"]:
                        raw_val = strip_win_extended_prefix(str(row_c["cwd"])).strip()
                except Exception:
                    pass
                finally:
                    con_c.close()
        eff_val = _resolve_codex_thread_effective_cwd(tid, raw_val).strip()
        if eff_val:
            return eff_val
        if raw_val:
            return raw_val
    return "/"


def _find_posix_codex_ipc_socket() -> Path | None:
    """Locate Codex Desktop's local AF_UNIX IPC socket on macOS / Linux if running."""
    candidates: list[Path] = []
    explicit = os.environ.get("CODEX_IPC_SOCKET", "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    tmpdir_env = os.environ.get("TMPDIR", "").strip()
    if tmpdir_env:
        candidates.append(Path(tmpdir_env) / "codex-ipc.sock")
    candidates.append(Path("/tmp/codex-ipc.sock"))
    if hasattr(os, "getuid"):
        try:
            candidates.append(Path(f"/tmp/codex-ipc-{os.getuid()}.sock"))
        except Exception:
            pass
    xdg_rt = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_rt:
        candidates.append(Path(xdg_rt) / "codex-ipc.sock")
    candidates.append(CODEX_DIR / "codex-ipc.sock")
    for cand in candidates:
        try:
            if cand.exists() and cand.is_socket():
                return cand
        except OSError:
            continue
    return None


def _is_sandboxed_codex_without_mock_ipc() -> bool:
    """Prevent temp-sandbox unit tests without `CODEX_IPC_PIPE` from touching a live host Codex IPC pipe."""
    if os.environ.get("CODEX_IPC_PIPE", "").strip() or os.environ.get("CODEX_IPC_SOCKET", "").strip():
        return False
    if CODEX_DIR != _DEFAULT_CODEX_DIR:
        return True
    try:
        tmp_root = Path(tempfile.gettempdir()).resolve()
        if CODEX_DIR.resolve().is_relative_to(tmp_root):
            return True
    except Exception:
        pass
    return False


def _open_codex_ipc_stream():
    """Return `(fp, closer)` for the local Codex Desktop IPC endpoint on Windows or POSIX."""
    if _is_sandboxed_codex_without_mock_ipc():
        raise FileNotFoundError("Sandboxed CODEX_DIR without CODEX_IPC_PIPE override")
    if os.name == "nt":
        pipe_name = os.environ.get("CODEX_IPC_PIPE", "").strip() or r"\\.\pipe\codex-ipc"
        fp = open(pipe_name, "r+b", buffering=0)
        return fp, fp.close
    if not hasattr(socket, "AF_UNIX"):
        raise OSError("AF_UNIX unavailable")
    sock_path = _find_posix_codex_ipc_socket()
    if sock_path is None:
        raise FileNotFoundError("codex-ipc.sock not found")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(2.0)
    sock.connect(str(sock_path))
    fp = sock.makefile("rwb", buffering=0)

    def _close_both() -> None:
        try:
            fp.close()
        finally:
            sock.close()

    return fp, _close_both


def _interrupt_codex_desktop_turn_ipc(
    thread_id: str,
    expected_turn_id: str = "",
    timeout_s: float = 1.5,
    bridge_con: sqlite3.Connection | None = None,
    ipc_stream_opener: Any = None,
) -> dict[str, Any]:
    """Interrupt an active ChatGPT / Codex Desktop turn over `\\\\.\\pipe\\codex-ipc` (`version: 4` & `version: 3`)."""
    tid = (thread_id or "").strip()
    eff_turn_id = (expected_turn_id or "").strip()
    if tid and not eff_turn_id:
        act = _load_active_codex_turn(bridge_con, tid)
        if act and str(act.get("turn_id") or "").strip():
            eff_turn_id = str(act["turn_id"]).strip()
    if tid and not eff_turn_id:
        try:
            segs_i = [s for s in _list_rollout_segments(tid, bridge_con=bridge_con) if s.suffix == ".jsonl" and s.exists()]
            if segs_i:
                t_st = _get_codex_rollout_turn_state(tid, segs_i[-1])
                if t_st.get("in_progress") or t_st.get("last_event") == "task_started":
                    eff_turn_id = str(t_st.get("turn_id") or "").strip()
        except Exception:
            pass

    out: dict[str, Any] = {
        "ok": False,
        "thread_id": tid,
        "expected_turn_id": eff_turn_id,
        "client_id": "",
        "cleared_queued": False,
        "sent_v4": False,
        "sent_v3": False,
        "timed_out": False,
    }
    if not tid:
        return out
    if ipc_stream_opener is None and os.name != "nt":
        if not hasattr(socket, "AF_UNIX") or _find_posix_codex_ipc_socket() is None:
            return out

    opener_fn = ipc_stream_opener or _open_codex_ipc_stream

    def _ipc_worker() -> None:
        closer = None
        try:
            fp, closer = opener_fn()

            def _rpc_req(src_cid: str, method: str, version: int, params: dict[str, Any]) -> dict[str, Any] | None:
                rid = str(uuid.uuid4())
                _write_codex_ipc_frame(
                    fp,
                    {
                        "type": "request",
                        "requestId": rid,
                        "sourceClientId": src_cid,
                        "version": version,
                        "method": method,
                        "params": params,
                    },
                )
                try:
                    fp.flush()
                except Exception:
                    pass
                for _ in range(10):
                    frm = _read_codex_ipc_frame(fp)
                    if not frm:
                        return None
                    if frm.get("type") == "response" and frm.get("requestId") == rid:
                        return frm
                return None

            init_resp = _rpc_req("initializing-client", "initialize", 0, {"clientType": "codex-agy-bridge"})
            client_id = str(((init_resp or {}).get("result") or {}).get("clientId") or "").strip()
            if not client_id:
                return
            out["client_id"] = client_id

            clr_resp = _rpc_req(client_id, "thread-follower-clear-queued-messages", 1, {"conversationId": tid})
            out["cleared_queued"] = clr_resp is not None and not clr_resp.get("error")

            v4_ok = False
            if eff_turn_id:
                out["sent_v4"] = True
                r_v4 = _rpc_req(
                    client_id,
                    "thread-follower-interrupt-turn",
                    4,
                    {"conversationId": tid, "mode": "user-stop", "expectedTurnId": eff_turn_id},
                )
                if isinstance(r_v4, dict) and not r_v4.get("error"):
                    res_v4 = r_v4.get("result")
                    if isinstance(res_v4, dict) and res_v4.get("ok") is True:
                        v4_ok = True
                        out["ok"] = True

            # Always send version 3 (expectedTurnId=None) as well (either primary when eff_turn_id is empty,
            # or defense-in-depth fallback if Desktop rotated turnId), tolerating early pipe close if v4 already succeeded.
            try:
                out["sent_v3"] = True
                r_v3 = _rpc_req(
                    client_id,
                    "thread-follower-interrupt-turn",
                    3,
                    {"conversationId": tid, "mode": "user-stop", "expectedTurnId": None},
                )
                if isinstance(r_v3, dict) and not r_v3.get("error"):
                    out["ok"] = True
                elif out["sent_v4"] and v4_ok:
                    out["ok"] = True
            except Exception:
                if v4_ok:
                    out["ok"] = True
        except Exception as exc_ipc:
            out["error"] = str(exc_ipc)
        finally:
            if closer is not None:
                try:
                    closer()
                except Exception:
                    pass

    th = threading.Thread(target=_ipc_worker, name="codex-ipc-interrupt", daemon=True)
    th.start()
    th.join(timeout=max(0.2, float(timeout_s)))
    if th.is_alive():
        out["timed_out"] = True
    return out


def _interrupt_codex_execution_for_session(
    bridge_con: sqlite3.Connection | None,
    agy_id: str = "",
    codex_tid: str = "",
    fork_id: str = "",
    expected_turn_id: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Unified <1s cancellation across `codex exec` subprocess tree, Codex Desktop IPC, and ephemeral fork subagents."""
    raw_agy = (agy_id or "").strip()
    clean_agy = (_agy_parent_conversation_id(raw_agy) or raw_agy).strip() if raw_agy else ""
    clean_tid = (codex_tid or "").strip()
    clean_fid = (fork_id or "").strip()

    own_con = None
    con = bridge_con
    try:
        if con is None:
            own_con = init_bridge_db()
            con = own_con

        if clean_agy and not clean_tid:
            mrow = con.execute(
                "SELECT codex_thread_id FROM agy_mirrors WHERE agy_conversation_id = ? LIMIT 1",
                (clean_agy,),
            ).fetchone()
            if mrow and mrow["codex_thread_id"]:
                clean_tid = str(mrow["codex_thread_id"]).strip()
            else:
                brow = con.execute(
                    "SELECT codex_thread_id FROM session_bindings WHERE agy_conversation_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (clean_agy,),
                ).fetchone()
                if brow and brow["codex_thread_id"]:
                    clean_tid = str(brow["codex_thread_id"]).strip()
        elif clean_tid and not clean_agy:
            mrow_a = con.execute(
                "SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ? LIMIT 1",
                (clean_tid,),
            ).fetchone()
            if mrow_a and mrow_a["agy_conversation_id"]:
                clean_agy = str(mrow_a["agy_conversation_id"]).strip()
            else:
                brow_a = con.execute(
                    "SELECT agy_conversation_id FROM session_bindings WHERE codex_thread_id = ? AND agy_conversation_id != '' ORDER BY updated_at DESC LIMIT 1",
                    (clean_tid,),
                ).fetchone()
                if brow_a and brow_a["agy_conversation_id"]:
                    clean_agy = str(brow_a["agy_conversation_id"]).strip()

        killed_pids: list[int] = []
        seen_pids: set[int] = set()

        # Backend 1A: In-process `_ACTIVE_EXEC_SESSIONS`
        matched_inproc: list[tuple[str, dict[str, Any]]] = []
        with _ACTIVE_EXEC_LOCK:
            for k_s, s_obj in list(_ACTIVE_EXEC_SESSIONS.items()):
                s_agy = str(s_obj.get("agy_id") or "")
                s_tid = str(s_obj.get("parsed_tid") or "")
                if (
                    (clean_tid and (k_s == clean_tid or s_tid == clean_tid))
                    or (clean_agy and (k_s == clean_agy or s_agy == clean_agy))
                ):
                    matched_inproc.append((k_s, s_obj))
        for k_s, s_obj in matched_inproc:
            ev_c = s_obj.get("cancel_event")
            if isinstance(ev_c, threading.Event):
                ev_c.set()
            s_obj["aborted_by_interrupt"] = reason or "user_interrupt"
            p_obj = s_obj.get("proc")
            p_id = int(s_obj.get("pid") or (p_obj.pid if p_obj is not None else 0))
            if p_id > 0 and p_id not in seen_pids:
                seen_pids.add(p_id)
                if _terminate_codex_exec_pid_safely(
                    p_id,
                    started_at=int(s_obj.get("started_at") or 0),
                    create_ft=int(s_obj.get("create_ft") or 0),
                    proc_obj=p_obj,
                ):
                    killed_pids.append(p_id)

        # Backend 1B: Cross-process `active_codex_exec_pid` in `bridge_state.sqlite`
        db_pid_rows = _find_active_codex_exec_pids(con, agy_id=clean_agy, codex_tid=clean_tid)
        for sid_r, info_r in db_pid_rows:
            r_pid = int(info_r.get("pid") or 0)
            if not clean_tid and str(info_r.get("thread_id") or "").strip():
                clean_tid = str(info_r["thread_id"]).strip()
            if r_pid > 0 and r_pid not in seen_pids:
                seen_pids.add(r_pid)
                if _terminate_codex_exec_pid_safely(
                    r_pid,
                    started_at=int(info_r.get("started_at") or 0),
                    create_ft=int(info_r.get("create_ft") or 0),
                    proc_obj=None,
                ):
                    killed_pids.append(r_pid)
            _clear_active_codex_exec_pid(con, session_key=sid_r)
        if clean_agy or clean_tid:
            _clear_active_codex_exec_pid(con, agy_id=clean_agy, thread_id=clean_tid)

        # Backend 2: Open ChatGPT / Codex Desktop session over `codex-ipc`
        ipc_res: dict[str, Any] = {}
        if clean_tid:
            saved_act = _load_active_codex_turn(con, clean_tid)
            eff_exp_turn = expected_turn_id or str((saved_act or {}).get("turn_id") or "")
            if (
                saved_act is not None
                or bool(expected_turn_id)
                or is_codex_thread_writer_locked(clean_tid)
                or _is_codex_thread_turn_active_anywhere(clean_tid, con)
                or bool(os.environ.get("CODEX_IPC_PIPE", "").strip())
            ):
                ipc_res = _interrupt_codex_desktop_turn_ipc(
                    clean_tid,
                    expected_turn_id=eff_exp_turn,
                    timeout_s=1.5,
                    bridge_con=con,
                )
            _clear_active_codex_turn(con, clean_tid)

        # Backend 3: Ephemeral subagent fork sessions (`_ACTIVE_FORK_SESSIONS`)
        aborted_forks: list[str] = []
        with _FORK_LOCK:
            fork_targets = [
                fs
                for fs in list(_ACTIVE_FORK_SESSIONS.values())
                if (clean_fid and fs.child_id == clean_fid)
                or (clean_agy and fs.agy_cid == clean_agy)
                or (clean_tid and not clean_agy and not clean_fid and fs.main_tid == clean_tid)
            ]
        for fs in fork_targets:
            fid_cur = fs.child_id
            try:
                codex_fork_run(
                    con,
                    cwd=fs.cwd or os.getcwd(),
                    prompt="__ABORT__",
                    agy_conversation_id=fs.agy_cid,
                    fork_id=fid_cur,
                    timeout_seconds=8,
                )
            except Exception:
                try:
                    fs.interrupt()
                    fs.close(fast=True)
                except Exception:
                    pass
            if fid_cur:
                aborted_forks.append(fid_cur)

        return {
            "ok": True,
            "agy_id": clean_agy,
            "codex_tid": clean_tid,
            "killed_exec_pids": killed_pids,
            "ipc_result": ipc_res,
            "aborted_forks": aborted_forks,
            "reason": reason,
        }
    finally:
        if own_con is not None:
            own_con.close()


def _spawn_orphan_exec_watchdog(
    exec_session_key: str,
    sess: dict[str, Any],
    ls_addr: str = "",
    csrf_token: str = "",
) -> None:
    """Trigger D: Watch a 120s-suspended `_ACTIVE_EXEC_SESSIONS` entry while no `__AWAIT__` caller is attached."""
    with sess["lock"]:
        if sess.get("watchdog_started"):
            return
        sess["watchdog_started"] = True

    def _wd_loop() -> None:
        agy_id = str(sess.get("agy_id") or "").strip()
        start_ms = int(sess.get("started_ms") or int(time.time() * 1000))
        eff_ls = ls_addr
        eff_tok = csrf_token
        idle_since: float | None = None
        idle_seq = -1
        while not sess["events_done"].is_set() and not sess["cancel_event"].is_set():
            time.sleep(max(0.05, float(_ORPHAN_WATCHDOG_POLL_S)))
            if sess["events_done"].is_set() or sess["cancel_event"].is_set():
                break
            with _ACTIVE_EXEC_LOCK:
                if _ACTIVE_EXEC_SESSIONS.get(exec_session_key) is not sess:
                    break
            with sess["lock"]:
                waiters = int(sess.get("active_waiters") or 0)
                cur_seq = int(sess.get("attach_seq") or 0)
                cur_tid = str(sess.get("parsed_tid") or "")
            if waiters > 0:
                idle_since = None
                continue
            fire_reason = _check_agy_cancel_signal_since(agy_id, cur_tid, start_ms)
            if not fire_reason and agy_id:
                if not (eff_ls and eff_tok):
                    eff_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
                    eff_tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
                if eff_ls and eff_tok and not _is_unreachable_dummy_ls_addr(eff_ls):
                    try:
                        g_conv = call_agy_conversation_service(
                            "GetConversation", {"conversationId": agy_id}, eff_ls, eff_tok, timeout=0.6
                        )
                        run_st = _extract_agy_conv_run_state(g_conv)
                        if run_st == "RUN_STATE_RUNNING":
                            sess["saw_agy_running"] = True
                            idle_since = None
                        elif run_st == "RUN_STATE_CANCELLING":
                            fire_reason = "orphan_watchdog:RUN_STATE_CANCELLING"
                        elif sess.get("saw_agy_running") and run_st == "RUN_STATE_IDLE":
                            if idle_since is None or idle_seq != cur_seq:
                                idle_since = time.monotonic()
                                idle_seq = cur_seq
                            elif (time.monotonic() - idle_since) >= float(_ORPHAN_WATCHDOG_IDLE_GRACE_S):
                                fire_reason = "orphan_watchdog:RUN_STATE_IDLE_persisted"
                        else:
                            idle_since = None
                    except Exception:
                        pass
            if fire_reason:
                with sess["lock"]:
                    if int(sess.get("active_waiters") or 0) > 0 and "IDLE" in fire_reason:
                        idle_since = None
                        continue
                sess["cancel_event"].set()
                sess["aborted_by_interrupt"] = fire_reason
                _interrupt_codex_execution_for_session(
                    None,
                    agy_id=agy_id,
                    codex_tid=cur_tid,
                    reason=fire_reason,
                )
                with _ACTIVE_EXEC_LOCK:
                    if _ACTIVE_EXEC_SESSIONS.get(exec_session_key) is sess:
                        _ACTIVE_EXEC_SESSIONS.pop(exec_session_key, None)
                lmf = sess.get("last_msg_file")
                if isinstance(lmf, Path):
                    try:
                        lmf.unlink(missing_ok=True)
                    except Exception:
                        pass
                break

    threading.Thread(target=_wd_loop, name=f"codex-orphan-wd-{exec_session_key[:8]}", daemon=True).start()


def _spawn_orphan_queue_watchdog(
    target_tid: str,
    agy_id: str,
    turn_id: str,
    start_ms: int,
    saw_agy_running: bool,
    ls_addr: str = "",
    csrf_token: str = "",
) -> None:
    """Trigger D (Desktop queue backend): Watch a 120s-suspended Desktop turn between `__AWAIT__` windows."""
    stop_ev = threading.Event()
    wd_entry = {"stop_event": stop_ev, "saw_running": bool(saw_agy_running)}
    with _ACTIVE_QUEUE_WATCHDOGS_LOCK:
        old = _ACTIVE_QUEUE_WATCHDOGS.get(target_tid)
        if isinstance(old, dict) and isinstance(old.get("stop_event"), threading.Event):
            old["stop_event"].set()
        _ACTIVE_QUEUE_WATCHDOGS[target_tid] = wd_entry

    def _qwd_loop() -> None:
        eff_ls = ls_addr
        eff_tok = csrf_token
        saw_run = bool(saw_agy_running)
        idle_since: float | None = None
        while not stop_ev.is_set():
            if stop_ev.wait(timeout=max(0.05, float(_ORPHAN_WATCHDOG_POLL_S))):
                break
            if _load_active_codex_turn(None, target_tid) is None:
                break
            fire_rsn = _check_agy_cancel_signal_since(agy_id, target_tid, start_ms)
            if not fire_rsn and agy_id:
                if not (eff_ls and eff_tok):
                    eff_ls = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
                    eff_tok = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
                if eff_ls and eff_tok and not _is_unreachable_dummy_ls_addr(eff_ls):
                    try:
                        g_conv = call_agy_conversation_service(
                            "GetConversation", {"conversationId": agy_id}, eff_ls, eff_tok, timeout=0.6
                        )
                        run_st = _extract_agy_conv_run_state(g_conv)
                        if run_st == "RUN_STATE_RUNNING":
                            saw_run = True
                            idle_since = None
                        elif run_st == "RUN_STATE_CANCELLING":
                            fire_rsn = "orphan_queue_watchdog:RUN_STATE_CANCELLING"
                        elif saw_run and run_st == "RUN_STATE_IDLE":
                            if idle_since is None:
                                idle_since = time.monotonic()
                            elif (time.monotonic() - idle_since) >= float(_ORPHAN_WATCHDOG_IDLE_GRACE_S):
                                fire_rsn = "orphan_queue_watchdog:RUN_STATE_IDLE_persisted"
                        else:
                            idle_since = None
                    except Exception:
                        pass
            if fire_rsn:
                _interrupt_codex_execution_for_session(
                    None,
                    agy_id=agy_id,
                    codex_tid=target_tid,
                    expected_turn_id=turn_id,
                    reason=fire_rsn,
                )
                break
        with _ACTIVE_QUEUE_WATCHDOGS_LOCK:
            if _ACTIVE_QUEUE_WATCHDOGS.get(target_tid) is wd_entry:
                _ACTIVE_QUEUE_WATCHDOGS.pop(target_tid, None)

    threading.Thread(target=_qwd_loop, name=f"codex-qwd-{target_tid[:8]}", daemon=True).start()


def _notify_codex_desktop_ipc(thread_id: str, event: str, cwd: str = "") -> bool:
    """Broadcast thread lifecycle changes over Codex IPC (`\\\\.\\pipe\\codex-ipc` on Windows, `AF_UNIX` on POSIX)."""
    tid = (thread_id or "").strip()
    if not tid or _is_sandboxed_codex_without_mock_ipc():
        return False
    if os.name == "nt":
        pipe_chk = os.environ.get("CODEX_IPC_PIPE", "").strip() or r"\\.\pipe\codex-ipc"
        if not os.environ.get("CODEX_IPC_PIPE", "").strip() and not Path(pipe_chk).exists():
            return False
    else:
        if not hasattr(socket, "AF_UNIX") or _find_posix_codex_ipc_socket() is None:
            return False

    eff_cwd = _resolve_codex_thread_cwd(tid, cwd)
    if event == "updated":
        # Non-destructive live refresh: NEVER send `thread-archived` for a real user `tid`!
        # Upsert `codex.db` catalog and broadcast `thread-unarchived` on `tid` + reconcile ping on `_RECONCILE_PING_TID`
        # so real user threads never flicker or get transiently evicted from `codex.db`.
        _sync_codex_desktop_catalog_db(tid, action="upsert")
        ok_unarch = _notify_codex_desktop_ipc(tid, event="unarchived", cwd=eff_cwd)
        if not _is_in_codex_desktop_catalog_db(tid):
            _sync_codex_desktop_catalog_db(tid, action="upsert")
        return bool(ok_unarch)

    result = [False]

    if event == "renamed":
        _sync_codex_desktop_catalog_db(tid, action="upsert")
    if event in ("created", "unarchived", "renamed") and not _is_in_codex_desktop_catalog_db(_RECONCILE_PING_TID):
        _sync_codex_desktop_catalog_db(_RECONCILE_PING_TID, action="upsert")

    def _worker() -> None:
        closer = None
        try:
            fp, closer = _open_codex_ipc_stream()
            init_id = str(uuid.uuid4())
            _write_codex_ipc_frame(
                fp,
                {
                    "type": "request",
                    "requestId": init_id,
                    "sourceClientId": "initializing-client",
                    "version": 0,
                    "method": "initialize",
                    "params": {"clientType": "codex-agy-bridge"},
                },
            )
            client_id = ""
            for _ in range(4):
                frame = _read_codex_ipc_frame(fp)
                if not frame:
                    break
                if (
                    frame.get("type") == "response"
                    and frame.get("method") == "initialize"
                    and frame.get("requestId") == init_id
                ):
                    client_id = str((frame.get("result") or {}).get("clientId") or "").strip()
                    break
            if not client_id:
                return

            def _bcast(method: str, version: int, params: dict[str, Any]) -> None:
                _write_codex_ipc_frame(
                    fp,
                    {
                        "type": "broadcast",
                        "method": method,
                        "sourceClientId": client_id,
                        "version": version,
                        "params": params,
                    },
                )

            if event in ("archived", "deleted"):
                _bcast("thread-archived", 2, {"hostId": "local", "conversationId": tid, "cwd": eff_cwd})
                _bcast("query-cache-invalidate", 0, {"queryKey": ["archived-threads", "local"]})
                _bcast("query-cache-invalidate", 0, {"queryKey": ["tasks"]})
                fp.flush()
                result[0] = True
                if not _wait_codex_desktop_catalog_removed(tid, timeout_s=0.85):
                    time.sleep(0.05)
            elif event in ("created", "unarchived", "renamed"):
                if event == "unarchived":
                    _bcast("thread-unarchived", 1, {"hostId": "local", "conversationId": tid})
                _bcast("thread-archived", 2, {"hostId": "local", "conversationId": _RECONCILE_PING_TID, "cwd": eff_cwd})
                _bcast("query-cache-invalidate", 0, {"queryKey": ["archived-threads", "local"]})
                _bcast("query-cache-invalidate", 0, {"queryKey": ["tasks"]})
                fp.flush()
                result[0] = True
                if not _wait_codex_desktop_catalog_removed(_RECONCILE_PING_TID, timeout_s=0.85):
                    _sync_codex_desktop_catalog_db(_RECONCILE_PING_TID, action="remove")
        except Exception:
            pass
        finally:
            if closer is not None:
                try:
                    closer()
                except Exception:
                    pass

    th = threading.Thread(target=_worker, name="codex-ipc-notify", daemon=True)
    th.start()
    th.join(timeout=3.5)
    return bool(result[0])


def codex_create_thread(
    cwd: str,
    title: str = "",
    first_user_message: str = "",
    notify_desktop: bool = True,
) -> dict[str, Any]:
    """Create a persistent Codex thread via official app-server RPC and materialize its name & UI visibility."""
    clean_cwd = strip_win_extended_prefix(cwd)
    clean_title = compact_title(title, first_user_message, max_len=120)
    if _is_placeholder_title(clean_title):
        clean_title = "New Antigravity Session"
    clean_preview = compact_title(first_user_message or clean_title, clean_title, max_len=120)
    with _CodexAppServerClient() as rpc:
        res = rpc.call("thread/start", {"cwd": clean_cwd, "ephemeral": False})
        tid = ((res.get("thread") or {}).get("id") or res.get("threadId") or "").strip()
        if not tid:
            raise RuntimeError(f"thread/start did not return thread id: {res}")
        rpc.call("thread/name/set", {"threadId": tid, "name": clean_title})
    if CODEX_STATE_DB.exists():
        con_w = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
        try:
            con_w.execute("PRAGMA busy_timeout=5000")
            ts_s = now_ts()
            ts_ms = ts_s * 1000
            con_w.execute(
                """
                UPDATE threads SET
                    title = CASE WHEN title = '' THEN ? ELSE title END,
                    name = ?,
                    cwd = ?,
                    preview = CASE WHEN preview = '' THEN ? ELSE preview END,
                    first_user_message = CASE WHEN first_user_message = '' THEN ? ELSE first_user_message END,
                    has_user_event = 1,
                    thread_source = COALESCE(NULLIF(thread_source, ''), 'user'),
                    originator = 'Codex Desktop',
                    updated_at = MAX(updated_at, ?),
                    updated_at_ms = MAX(updated_at_ms, ?),
                    recency_at = MAX(recency_at, ?),
                    recency_at_ms = MAX(recency_at_ms, ?)
                WHERE id = ?
                """,
                (clean_title, clean_title, clean_cwd, clean_preview, clean_preview, ts_s, ts_ms, ts_s, ts_ms, tid),
            )
            con_w.commit()
        except Exception as exc:
            log_err(f"Warning: updating state_5.sqlite visibility for {tid} failed: {exc}")
        finally:
            con_w.close()
        _invalidate_codex_state_cache(tid)
    _append_codex_session_index(tid, clean_title)
    if notify_desktop:
        _sync_codex_desktop_catalog_db(tid, action="upsert")
        _notify_codex_desktop_ipc(tid, event="created", cwd=clean_cwd)
    return {"thread_id": tid, "title": clean_title}


def codex_fork_persistent_thread(
    cwd: str,
    parent_thread_id: str,
    last_turn_id: str = "",
    exclude_turns: bool = False,
    title: str = "",
    first_user_message: str = "",
    notify_desktop: bool = True,
) -> dict[str, Any]:
    """Fork a persistent Codex thread at `last_turn_id` (`ephemeral=False, threadSource='user'`) for promoted Antigravity forks."""
    clean_cwd = strip_win_extended_prefix(cwd)
    parent_tid = (parent_thread_id or "").strip()
    if not parent_tid:
        raise ValueError("parent_thread_id is required for codex_fork_persistent_thread")
    clean_title = compact_title(title, first_user_message, max_len=120)
    if _is_placeholder_title(clean_title):
        clean_title = "New Antigravity Session"
    clean_preview = compact_title(first_user_message or clean_title, clean_title, max_len=120)
    fork_params: dict[str, Any] = {
        "threadId": parent_tid,
        "cwd": clean_cwd,
        "ephemeral": False,
        "threadSource": "user",
    }
    if exclude_turns:
        fork_params["excludeTurns"] = True
    elif (last_turn_id or "").strip():
        fork_params["lastTurnId"] = (last_turn_id or "").strip()
    with _CodexAppServerClient() as rpc:
        res = rpc.call("thread/fork", fork_params)
        tid = ((res.get("thread") or {}).get("id") or res.get("threadId") or "").strip()
        if not tid:
            raise RuntimeError(f"thread/fork did not return thread id: {res}")
        rpc.call("thread/name/set", {"threadId": tid, "name": clean_title})
    if CODEX_STATE_DB.exists():
        con_w = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
        try:
            con_w.execute("PRAGMA busy_timeout=5000")
            ts_s = now_ts()
            ts_ms = ts_s * 1000
            con_w.execute(
                """
                UPDATE threads SET
                    title = CASE WHEN title = '' THEN ? ELSE title END,
                    name = ?,
                    cwd = ?,
                    preview = CASE WHEN preview = '' THEN ? ELSE preview END,
                    first_user_message = CASE WHEN first_user_message = '' THEN ? ELSE first_user_message END,
                    has_user_event = 1,
                    thread_source = COALESCE(NULLIF(thread_source, ''), 'user'),
                    originator = 'Codex Desktop',
                    updated_at = MAX(updated_at, ?),
                    updated_at_ms = MAX(updated_at_ms, ?),
                    recency_at = MAX(recency_at, ?),
                    recency_at_ms = MAX(recency_at_ms, ?)
                WHERE id = ?
                """,
                (clean_title, clean_title, clean_cwd, clean_preview, clean_preview, ts_s, ts_ms, ts_s, ts_ms, tid),
            )
            con_w.commit()
        except Exception as exc:
            log_err(f"Warning: updating state_5.sqlite visibility for forked {tid} failed: {exc}")
        finally:
            con_w.close()
        _invalidate_codex_state_cache(tid)
    _append_codex_session_index(tid, clean_title)
    if notify_desktop:
        _sync_codex_desktop_catalog_db(tid, action="upsert")
        _notify_codex_desktop_ipc(tid, event="created", cwd=clean_cwd)
    return {"thread_id": tid, "title": clean_title, "forked_from_id": parent_tid}


_SESSION_INDEX_CACHE: tuple[str, dict[str, dict[str, Any]]] | None = None
_LIFECYCLE_MEM_SIG_CACHE: dict[Any, str] = {}


def _read_codex_session_index_map() -> dict[str, dict[str, Any]]:
    """Read ~/.codex/session_index.jsonl (cached by file mtime+size) for accurate rename timestamps."""
    global _SESSION_INDEX_CACHE
    sig = _file_stat_sig(CODEX_SESSION_INDEX_FILE)
    snap = _SESSION_INDEX_CACHE
    if snap is not None and snap[0] == sig:
        return snap[1]

    idx_map: dict[str, dict[str, Any]] = {}
    if CODEX_SESSION_INDEX_FILE.exists():
        try:
            with CODEX_SESSION_INDEX_FILE.open("r", encoding="utf-8", errors="replace") as f:
                for raw in f:
                    s = raw.strip()
                    if not s or not s.startswith("{"):
                        continue
                    try:
                        obj = json.loads(s)
                    except Exception:
                        continue
                    tid = str(obj.get("id") or "").strip()
                    if not tid:
                        continue
                    idx_map[tid] = {
                        "thread_name": str(obj.get("thread_name") or "").strip(),
                        "updated_epoch": _iso_to_epoch(str(obj.get("updated_at") or "")),
                    }
        except Exception as exc:
            log_err(f"Warning: reading {CODEX_SESSION_INDEX_FILE} failed: {exc}")

    _SESSION_INDEX_CACHE = (sig, idx_map)
    return idx_map


def _append_codex_session_index(thread_id: str, title: str) -> None:
    global _SESSION_INDEX_CACHE
    try:
        idx_map = _read_codex_session_index_map()
        if (idx_map.get(thread_id) or {}).get("thread_name") == title:
            return
        CODEX_SESSION_INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "id": thread_id,
            "thread_name": title,
            "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        }
        with CODEX_SESSION_INDEX_FILE.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
        _SESSION_INDEX_CACHE = None
    except Exception as exc:
        log_err(f"Warning: appending to {CODEX_SESSION_INDEX_FILE} failed: {exc}")


_PB_ANN_MEM_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}
_PBTXT_OCTAL_RE = re.compile(r"\\([0-7]{3})")
_PBTXT_TAGS_RE = re.compile(r'\btags:\s*"((?:\\.|[^"\\])*)"')
_PBTXT_SIDE_CIDS_RE = re.compile(r'\bside_question_cascade_ids:\s*"((?:\\.|[^"\\])*)"')


def _unescape_pbtxt_str(raw: str) -> str:
    if "\\" not in raw:
        return raw
    s = raw.replace('\\"', '"').replace("\\\\", "\\").replace("\\n", "\n").replace("\\t", "\t")
    if "\\" in s:
        raw_bytes = bytearray()
        i = 0
        b = s.encode("utf-8", errors="replace")
        while i < len(b):
            if b[i : i + 1] == b"\\" and i + 3 < len(b) and all(48 <= c <= 55 for c in b[i + 1 : i + 4]):
                raw_bytes.append(int(b[i + 1 : i + 4], 8))
                i += 4
            else:
                raw_bytes.append(b[i])
                i += 1
        return raw_bytes.decode("utf-8", errors="replace")
    return s


def _parse_pbtxt_annotation_text(text: str, mtime_epoch: float = 0.0) -> dict[str, Any]:
    title = ""
    m_title = re.search(r'\btitle:\s*"((?:\\.|[^"\\])*)"', text)
    if m_title:
        title = compact_title(_unescape_pbtxt_str(m_title.group(1)), "", max_len=120)
        if title == "(untitled)":
            title = ""
    archived = bool(re.search(r"\barchived:\s*true\b", text))
    tags = [_unescape_pbtxt_str(m) for m in _PBTXT_TAGS_RE.findall(text)]
    side_cids = [_unescape_pbtxt_str(m) for m in _PBTXT_SIDE_CIDS_RE.findall(text)]
    m_view = re.search(r"last_user_view_time:\s*\{\s*seconds:\s*(\d+)(?:\s+nanos:\s*(\d+))?", text)
    last_view_epoch = (
        float(m_view.group(1)) + (float(m_view.group(2)) * 1e-9 if m_view.group(2) else 0.0)
        if m_view
        else 0.0
    )
    return {
        "title": title,
        "archived": archived,
        "tags": list(dict.fromkeys(t for t in tags if t)),
        "side_question_cascade_ids": list(dict.fromkeys(c for c in side_cids if c)),
        "mtime_epoch": float(mtime_epoch or 0.0),
        "last_view_epoch": last_view_epoch,
    }


def _is_agy_conv_currently_viewed(cid: str) -> bool:
    """Return True if `cid` has the latest `last_user_view_time` across Antigravity's `.pbtxt` annotations."""
    clean_id = (cid or "").strip()
    if not clean_id or not AGY_ANNOTATIONS_DIR.exists():
        return False
    target_pb = _read_agy_annotation_pbtxt(clean_id)
    target_v = float(target_pb.get("last_view_epoch") or 0.0)
    if target_v <= 0.0:
        return False
    max_other = 0.0
    try:
        with os.scandir(AGY_ANNOTATIONS_DIR) as it:
            for e in it:
                if not e.name.endswith(".pbtxt"):
                    continue
                other_id = e.name[:-6]
                if other_id == clean_id:
                    continue
                opb = _read_agy_annotation_pbtxt(other_id)
                ov = float(opb.get("last_view_epoch") or 0.0)
                if ov > max_other:
                    max_other = ov
    except OSError:
        return False
    return target_v >= (max_other - 0.08)


def _gc_superseded_agy_convs(
    bridge_con: sqlite3.Connection,
    ls_addr: str = "",
    csrf_token: str = "",
    force_tid: str = "",
    force_new_id: str = "",
    min_age_s: int = 180,
) -> int:
    """Physically delete soft-retired superseded Antigravity snapshots once no longer viewed or when parent is deleted."""
    rows = bridge_con.execute(
        "SELECT session_id, source_marker, updated_at FROM source_versions WHERE source_client = 'superseded_agy_conv'"
    ).fetchall()
    if not rows:
        return 0
    now_val = now_ts()
    cleaned = 0
    for r in rows:
        old_id = str(r["session_id"] or "").strip()
        if not old_id:
            continue
        try:
            meta = json.loads(str(r["source_marker"] or "{}"))
            if not isinstance(meta, dict):
                meta = {}
        except Exception:
            meta = {}
        m_tid = str(meta.get("tid") or "")
        m_new = str(meta.get("new_id") or "")
        forced = bool(
            (force_tid and m_tid == force_tid)
            or (force_new_id and (m_new == force_new_id or old_id == force_new_id))
        )
        if not forced:
            if not (ls_addr and csrf_token):
                continue
            if (now_val - int(r["updated_at"] or 0)) < min_age_s:
                continue
            if _is_agy_conv_currently_viewed(old_id):
                continue
        if ls_addr and csrf_token:
            try:
                _delete_or_archive_agy_conv(old_id, ls_addr, csrf_token)
            except Exception:
                pass
        shutil.rmtree(AGY_BRAIN_DIR / old_id, ignore_errors=True)
        try:
            (AGY_CONVERSATIONS_DIR / f"{old_id}.db").unlink(missing_ok=True)
            (AGY_ANNOTATIONS_DIR / f"{old_id}.pbtxt").unlink(missing_ok=True)
        except OSError:
            pass
        bridge_con.execute(
            "DELETE FROM source_versions WHERE session_id = ? AND source_client IN ('superseded_agy_conv', 'lifecycle_ignored_agy', 'agy_ui_materialized_ram')",
            (old_id,),
        )
        cleaned += 1
    if cleaned > 0:
        bridge_con.commit()
    return cleaned


def _read_agy_annotation_pbtxt(cid: str) -> dict[str, Any]:
    clean_id = (cid or "").strip()
    if not clean_id:
        return {}
    pb_path = AGY_ANNOTATIONS_DIR / f"{clean_id}.pbtxt"
    try:
        st = pb_path.stat()
    except OSError:
        _PB_ANN_MEM_CACHE.pop(clean_id, None)
        return {}
    sig = f"{st.st_mtime_ns}:{st.st_size}"
    cached = _PB_ANN_MEM_CACHE.get(clean_id)
    if cached and cached[0] == sig:
        return cached[1]
    try:
        parsed = _parse_pbtxt_annotation_text(pb_path.read_text(encoding="utf-8", errors="replace"), st.st_mtime)
    except Exception:
        parsed = {"title": "", "archived": False, "tags": [], "mtime_epoch": float(st.st_mtime)}
    _PB_ANN_MEM_CACHE[clean_id] = (sig, parsed)
    return parsed


_ANN_DIR_SNAP_CACHE: tuple[str, dict[str, tuple[int, int]], str] | None = None
_AGY_CONV_DB_STEMS_CACHE: tuple[tuple[str, int], tuple[str, ...]] | None = None


def _get_agy_conv_db_stems() -> tuple[str, ...]:
    global _AGY_CONV_DB_STEMS_CACHE
    d_mtime = _dir_mtime_ns(AGY_CONVERSATIONS_DIR)
    key = (str(AGY_CONVERSATIONS_DIR), d_mtime)
    snap = _AGY_CONV_DB_STEMS_CACHE
    if snap is not None and snap[0] == key:
        return snap[1]
    stems: list[str] = []
    if AGY_CONVERSATIONS_DIR.exists():
        try:
            with os.scandir(AGY_CONVERSATIONS_DIR) as it:
                for e in it:
                    if e.name.endswith(".db"):
                        stems.append(e.name[:-3])
        except OSError:
            pass
    stems.sort()
    res = tuple(stems)
    _AGY_CONV_DB_STEMS_CACHE = (key, res)
    return res


def _get_agy_annotations_snapshot() -> tuple[str, dict[str, tuple[int, int]]]:
    """Return (semantic_ann_hash, {cid: (mtime_ns, size)}) in <0.15ms on NTFS without missing in-place .pbtxt edits."""
    global _ANN_DIR_SNAP_CACHE
    dir_key = str(AGY_ANNOTATIONS_DIR)
    raw_snap: dict[str, tuple[int, int]] = {}
    if AGY_ANNOTATIONS_DIR.exists():
        try:
            with os.scandir(AGY_ANNOTATIONS_DIR) as it:
                for e in it:
                    if e.name.endswith(".pbtxt"):
                        try:
                            st = e.stat()
                            raw_snap[e.name[:-6]] = (st.st_mtime_ns, st.st_size)
                        except OSError:
                            continue
        except OSError:
            pass
    snap = _ANN_DIR_SNAP_CACHE
    if snap is not None and snap[0] == dir_key and snap[1] == raw_snap:
        return snap[2], raw_snap

    ann_sigs: list[str] = []
    for cid in sorted(raw_snap):
        mtime_ns, sz = raw_snap[cid]
        sig = f"{mtime_ns}:{sz}"
        cached = _PB_ANN_MEM_CACHE.get(cid)
        if cached and cached[0] == sig:
            parsed = cached[1]
        else:
            pb_p = AGY_ANNOTATIONS_DIR / f"{cid}.pbtxt"
            try:
                parsed = _parse_pbtxt_annotation_text(pb_p.read_text(encoding="utf-8", errors="replace"), mtime_ns * 1e-9)
            except Exception:
                parsed = {"title": "", "archived": False, "tags": [], "side_question_cascade_ids": [], "mtime_epoch": mtime_ns * 1e-9}
            _PB_ANN_MEM_CACHE[cid] = (sig, parsed)
        ctags = ",".join(t for t in (parsed.get("tags") or ()) if str(t).startswith("codex:") or t == "codex-detached")
        sqids = ",".join(str(x)[:8] for x in (parsed.get("side_question_cascade_ids") or ()) if x)
        # Only include semantic lifecycle fields (ignore last_user_view_time noise)
        ann_sigs.append(f"{cid[:8]}:{parsed['title']}:{int(parsed['archived'])}:{ctags}:{sqids}")

    # Drop deleted .pbtxt entries from _PB_ANN_MEM_CACHE
    if len(_PB_ANN_MEM_CACHE) > len(raw_snap):
        for dead_cid in [k for k in list(_PB_ANN_MEM_CACHE.keys()) if k not in raw_snap]:
            _PB_ANN_MEM_CACHE.pop(dead_cid, None)

    ann_hash = hashlib.sha1("|".join(ann_sigs).encode("utf-8", errors="replace")).hexdigest()[:12] if ann_sigs else ""
    _ANN_DIR_SNAP_CACHE = (dir_key, raw_snap, ann_hash)
    return ann_hash, raw_snap


def _compute_lifecycle_watch_sig() -> str:
    ann_hash, _ = _get_agy_annotations_snapshot()
    proj_sig_items = _projects_dir_stat_sig(AGY_PROJECTS_DIR)
    proj_hash = (
        hashlib.sha1(repr(proj_sig_items).encode("utf-8")).hexdigest()[:10]
        if proj_sig_items
        else ""
    )
    rollout_max_mtime = 0
    rollout_total_sz = 0
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_loc = now_utc.astimezone()
    seen_sdirs: set[str] = set()
    for d_obj in (now_loc, now_utc):
        sdir = CODEX_DIR / "sessions" / f"{d_obj.year:04d}" / f"{d_obj.month:02d}" / f"{d_obj.day:02d}"
        skey = str(sdir)
        if skey in seen_sdirs or not sdir.exists():
            continue
        seen_sdirs.add(skey)
        try:
            with os.scandir(sdir) as sit:
                for se in sit:
                    if se.name.endswith(".jsonl"):
                        try:
                            sst = se.stat()
                            if sst.st_mtime_ns > rollout_max_mtime:
                                rollout_max_mtime = sst.st_mtime_ns
                            rollout_total_sz += sst.st_size
                        except OSError:
                            pass
        except OSError:
            pass
    s_state = str(CODEX_STATE_DB)
    s_hist = str(CODEX_HISTORY_DB)
    s_cat = str(CODEX_DESKTOP_CATALOG_DBS[0])
    s_sum = str(AGY_SUMMARIES_DB)
    return "|".join(
        [
            _fast_str_stat_sig(str(CODEX_SESSION_INDEX_FILE)),
            _fast_str_stat_sig(s_state),
            _fast_str_stat_sig(s_state + "-wal"),
            _fast_str_stat_sig(s_hist),
            _fast_str_stat_sig(s_hist + "-wal"),
            _fast_str_stat_sig(s_cat),
            _fast_str_stat_sig(s_cat + "-wal"),
            _fast_str_stat_sig(str(_codex_global_state_path())),
            _fast_str_stat_sig(str(_codex_config_toml_path())),
            _fast_str_stat_sig(s_sum),
            _fast_str_stat_sig(s_sum + "-wal"),
            _fast_str_stat_sig(str(AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb")),
            str(_dir_mtime_ns(AGY_CONVERSATIONS_DIR)),
            f"{rollout_max_mtime}:{rollout_total_sz}",
            proj_hash,
            ann_hash,
        ]
    )


def codex_rename_thread(thread_id: str, new_title: str) -> dict[str, Any]:
    global _SESSION_INDEX_CACHE
    tid = (thread_id or "").strip()
    clean_title = compact_title(new_title, "", max_len=120)
    if not tid or _is_placeholder_title(clean_title):
        return {"ok": False, "thread_id": tid, "title": clean_title}
    used_fallback = False
    try:
        with _CodexAppServerClient() as rpc:
            rpc.call("thread/name/set", {"threadId": tid, "name": clean_title})
    except Exception as exc:
        log_err(f"Warning: codex app-server thread/name/set failed for {tid}, trying SQLite fallback: {exc}")
        if not CODEX_STATE_DB.exists():
            raise
        used_fallback = True
    if CODEX_STATE_DB.exists():
        con_w = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
        try:
            con_w.execute("PRAGMA busy_timeout=5000")
            ts_s = now_ts()
            ts_ms = ts_s * 1000
            con_w.execute(
                "UPDATE threads SET name = ?, title = ?, updated_at = MAX(updated_at, ?), updated_at_ms = MAX(updated_at_ms, ?) WHERE id = ?",
                (clean_title, clean_title, ts_s, ts_ms, tid),
            )
            con_w.commit()
        finally:
            con_w.close()
        _invalidate_codex_state_cache(tid)
    _append_codex_session_index(tid, clean_title)
    _SESSION_INDEX_CACHE = None
    _sync_codex_desktop_catalog_db(tid, action="upsert")
    _notify_codex_desktop_ipc(tid, event="updated")
    return {"ok": True, "thread_id": tid, "title": clean_title, "sqlite_fallback": used_fallback}


def _sqlite_update_thread_archived(tid: str, archived: bool) -> bool:
    """Update threads.archived in CODEX_STATE_DB directly under SQLite WAL when app-server rejects active writer."""
    if not CODEX_STATE_DB.exists():
        return False
    ts_s = now_ts()
    ts_ms = ts_s * 1000
    con_w = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
    try:
        con_w.execute("PRAGMA busy_timeout=5000")
        if archived:
            cur = con_w.execute(
                "UPDATE threads SET archived = 1, archived_at = COALESCE(archived_at, ?), updated_at = MAX(updated_at, ?), updated_at_ms = MAX(updated_at_ms, ?) WHERE id = ?",
                (ts_s, ts_s, ts_ms, tid),
            )
        else:
            cur = con_w.execute(
                "UPDATE threads SET archived = 0, archived_at = NULL, updated_at = MAX(updated_at, ?), updated_at_ms = MAX(updated_at_ms, ?) WHERE id = ?",
                (ts_s, ts_ms, tid),
            )
        con_w.commit()
        _invalidate_codex_state_cache(tid)
        return cur.rowcount > 0
    finally:
        con_w.close()


def codex_archive_thread(thread_id: str) -> dict[str, Any]:
    tid = (thread_id or "").strip()
    resolved_cwd = _resolve_codex_thread_cwd(tid)
    used_fallback = False
    try:
        with _CodexAppServerClient() as rpc:
            rpc.call("thread/archive", {"threadId": tid})
    except Exception:
        try:
            _run_codex_cli_lifecycle("archive", [tid])
        except Exception as exc:
            log_err(f"Warning: codex archive RPC/CLI failed for {tid}, using SQLite WAL fallback: {exc}")
            if not _sqlite_update_thread_archived(tid, archived=True):
                raise
            used_fallback = True
    _notify_codex_desktop_ipc(tid, event="archived", cwd=resolved_cwd)
    if _is_in_codex_desktop_catalog_db(tid):
        _sync_codex_desktop_catalog_db(tid, action="remove")
    return {"ok": True, "thread_id": tid, "archived": True, "sqlite_fallback": used_fallback}


def codex_unarchive_thread(thread_id: str) -> dict[str, Any]:
    tid = (thread_id or "").strip()
    resolved_cwd = _resolve_codex_thread_cwd(tid)
    in_archived_dir = False
    if CODEX_STATE_DB.exists():
        con_r = open_ro_sqlite(CODEX_STATE_DB)
        if con_r is not None:
            try:
                row = con_r.execute("SELECT rollout_path FROM threads WHERE id = ?", (tid,)).fetchone()
                if row and row["rollout_path"]:
                    rp = strip_win_extended_prefix(str(row["rollout_path"])).replace("\\", "/").lower()
                    in_archived_dir = "/archived_sessions/" in rp
            finally:
                con_r.close()
    used_fallback = False
    if in_archived_dir:
        try:
            with _CodexAppServerClient() as rpc:
                rpc.call("thread/unarchive", {"threadId": tid})
        except Exception:
            try:
                _run_codex_cli_lifecycle("unarchive", [tid])
            except Exception as exc:
                log_err(f"Warning: codex unarchive RPC/CLI failed for {tid}, using SQLite WAL fallback: {exc}")
                if not _sqlite_update_thread_archived(tid, archived=False):
                    raise
                used_fallback = True
    else:
        used_fallback = _sqlite_update_thread_archived(tid, archived=False)
    _sync_codex_desktop_catalog_db(tid, action="upsert")
    _notify_codex_desktop_ipc(tid, event="unarchived", cwd=resolved_cwd)
    return {"ok": True, "thread_id": tid, "archived": False, "sqlite_fallback": used_fallback}


def codex_delete_thread(thread_id: str) -> dict[str, Any]:
    global _SESSION_INDEX_CACHE
    tid = (thread_id or "").strip()
    resolved_cwd = _resolve_codex_thread_cwd(tid)
    used_fallback = False
    segs: list[Path] = []
    if CODEX_STATE_DB.exists():
        con_r0 = open_ro_sqlite(CODEX_STATE_DB)
        if con_r0 is not None:
            try:
                row0 = con_r0.execute("SELECT rollout_path FROM threads WHERE id = ?", (tid,)).fetchone()
                if row0 and row0["rollout_path"]:
                    segs.append(Path(strip_win_extended_prefix(str(row0["rollout_path"]))))
            finally:
                con_r0.close()
    for sp_extra in _list_rollout_segments(tid):
        if sp_extra not in segs:
            segs.append(sp_extra)
    try:
        with _CodexAppServerClient() as rpc:
            rpc.call("thread/archive", {"threadId": tid})
    except Exception:
        used_fallback = True
    arch_dir = CODEX_DIR / "archived_sessions"
    if arch_dir.exists():
        for ap in arch_dir.glob(f"*{tid}*"):
            if ap not in segs:
                segs.append(ap)
    # Unlink all rollout segments + session_index + SQLite rows BEFORE broadcasting IPC to ChatGPT.exe,
    # otherwise ChatGPT.exe's disk scanner sees the .jsonl file still on disk and backfills it back into state_5.sqlite!
    for p in segs:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    sidx_p = CODEX_DIR / "session_index.jsonl"
    if sidx_p.exists():
        try:
            kept_idx = [
                ln for ln in sidx_p.read_text(encoding="utf-8", errors="replace").splitlines()
                if tid not in ln
            ]
            sidx_p.write_text("\n".join(kept_idx) + ("\n" if kept_idx else ""), encoding="utf-8")
            _SESSION_INDEX_CACHE = None
        except OSError:
            pass
    if CODEX_STATE_DB.exists():
        try:
            con_w = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
            try:
                con_w.execute("PRAGMA busy_timeout=5000")
                con_w.execute("DELETE FROM threads WHERE id = ?", (tid,))
                con_w.commit()
            finally:
                con_w.close()
        except Exception:
            pass
    if CODEX_HISTORY_DB.exists():
        try:
            con_h = sqlite3.connect(str(CODEX_HISTORY_DB), timeout=5.0)
            try:
                con_h.execute("PRAGMA busy_timeout=5000")
                for tbl in ("thread_items", "thread_turns", "thread_history_projection_state"):
                    con_h.execute(f"DELETE FROM {tbl} WHERE thread_id = ?", (tid,))
                con_h.commit()
            finally:
                con_h.close()
        except Exception:
            pass
    _ROLLOUT_SEGMENTS_MEM_CACHE.pop(tid, None)
    if _is_in_codex_desktop_catalog_db(tid):
        _sync_codex_desktop_catalog_db(tid, action="remove")
    _notify_codex_desktop_ipc(tid, event="deleted", cwd=resolved_cwd)
    if _is_in_codex_desktop_catalog_db(tid):
        _sync_codex_desktop_catalog_db(tid, action="remove")
    if CODEX_STATE_DB.exists():
        try:
            con_w2 = sqlite3.connect(str(CODEX_STATE_DB), timeout=5.0)
            try:
                con_w2.execute("PRAGMA busy_timeout=5000")
                con_w2.execute("DELETE FROM threads WHERE id = ?", (tid,))
                con_w2.commit()
            finally:
                con_w2.close()
        except Exception:
            pass
    _invalidate_codex_state_cache(tid)
    return {"ok": True, "thread_id": tid, "deleted": True, "sqlite_fallback": used_fallback}


def _is_placeholder_title(title: str | None) -> bool:
    t = " ".join(str(title or "").strip().split()).lower()
    return t in (
        "",
        "(untitled)",
        "untitled",
        "new conversation",
        "new chat",
        "new antigravity session",
        "untitled conversation",
    )


def _iso_to_epoch(raw_iso: str | None) -> float:
    s = (raw_iso or "").strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return float(dt.datetime.fromisoformat(s).timestamp())
    except Exception:
        return 0.0


def _extract_agy_conv_info(
    conv: dict[str, Any],
    sum_row: dict[str, Any] | sqlite3.Row | None = None,
    pb_ann: dict[str, Any] | None = None,
    conv_parents: set[str] | None = None,
    mirror_owner_by_tid: dict[str, str] | None = None,
) -> dict[str, Any]:
    cid = str(conv.get("id") or "").strip()
    ann = conv.get("annotations") if isinstance(conv.get("annotations"), dict) else {}
    meta = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
    state = conv.get("state") if isinstance(conv.get("state"), dict) else {}
    archived = bool(
        ann.get("archived")
        if "archived" in ann
        else (meta.get("archived") if "archived" in meta else (pb_ann.get("archived") if pb_ann else False))
    )
    ann_title = str(ann.get("title") or "").strip()
    meta_title = str(meta.get("title") or "").strip()
    pb_title = str((pb_ann or {}).get("title") or "").strip()
    sum_title = str(sum_row["title"] or "").strip() if sum_row else ""
    title = compact_title(ann_title or meta_title or pb_title or sum_title, "", max_len=120)

    mut_tags = [str(t) for t in (list(ann.get("tags") or []) + list((pb_ann or {}).get("tags") or [])) if t]
    meta_tags = [str(t) for t in (meta.get("tags") or []) if t]
    mut_codex_tags = [t for t in mut_tags if t.startswith("codex:")]
    is_detached_tag = "codex-detached" in mut_tags
    fork_lineage = _read_agy_fork_lineage(cid) if cid else None
    if mut_codex_tags:
        # Mutable annotations.tags / .pbtxt tags ALWAYS take precedence over immutable metadata.tags for codex:*
        meta_tags = [t for t in meta_tags if not t.startswith("codex:")]
    elif is_detached_tag:
        # Non-empty proto3 detach marker overrides immutable metadata.tags
        meta_tags = [t for t in meta_tags if t != "codex-sync" and not t.startswith("codex:")]
        mut_tags = [t for t in mut_tags if t != "codex-sync" and not t.startswith("codex:")]
    else:
        meta_codex_tids = [t[6:] for t in meta_tags if t.startswith("codex:") and t[6:]]
        foreign_mirror_owned = bool(
            mirror_owner_by_tid
            and any(
                mirror_owner_by_tid.get(mtid) and mirror_owner_by_tid.get(mtid) != cid
                for mtid in meta_codex_tids
            )
        )
        if meta_codex_tids and (fork_lineage is not None or foreign_mirror_owned):
            meta_tags = [t for t in meta_tags if t != "codex-sync" and not t.startswith("codex:")]

    tags = meta_tags + mut_tags
    dedup_tags = list(dict.fromkeys(str(t) for t in tags if t and t != "codex-detached"))
    root_id = str(meta.get("rootConversationId") or cid).strip()
    meta_parent = str(meta.get("parentConversationId") or "").strip()
    meta_agent = str(meta.get("agentName") or "").strip()
    is_subagent = (
        (bool(root_id) and root_id != cid)
        or bool(meta_parent)
        or bool(meta_agent)
        or _is_agy_summary_subagent(sum_row, conv_parents, cid)
    )
    updated_epoch = max(
        _iso_to_epoch(str(state.get("updateTime") or "")),
        _iso_to_epoch(str(meta.get("updateTime") or meta.get("lastModifiedTime") or meta.get("createTime") or "")),
        _iso_to_epoch(str(sum_row["last_modified_time"] if sum_row else "")),
    )
    run_state = str(state.get("runState") or "").strip()
    sum_keys = sum_row.keys() if (sum_row is not None and hasattr(sum_row, "keys")) else ()
    sum_status = str(sum_row["status"] or "").strip() if sum_row and "status" in sum_keys else ""
    sum_busy = bool(int(sum_row["not_fully_idle"] or 0) != 0) if sum_row and "not_fully_idle" in sum_keys else False
    is_running = run_state == "RUN_STATE_RUNNING" or sum_status == "CASCADE_RUN_STATUS_RUNNING" or sum_busy
    return {
        "id": cid,
        "title": title,
        "archived": archived,
        "tags": dedup_tags,
        "has_mutable_codex_tag": bool(mut_codex_tags),
        "fork_lineage": fork_lineage,
        "is_subagent": is_subagent,
        "is_running": is_running,
        "updated_epoch": updated_epoch,
    }


def _delete_or_archive_agy_conv(cid: str, ls_address: str, csrf_token: str) -> str:
    try:
        call_agy_conversation_service("DeleteConversation", {"conversationId": cid}, ls_address, csrf_token)
        return "deleted"
    except Exception:
        try:
            call_agy_conversation_service(
                "UpdateConversation",
                {"conversationId": cid, "annotations": {"archived": True}},
                ls_address,
                csrf_token,
            )
            return "archived"
        except Exception:
            return "failed"


def sync_workspace_to_agy(
    bridge_con: sqlite3.Connection,
    cwd: str,
    ls_address: str = "",
    csrf_token: str = "",
    model: str = "flash",
    prune_stale: bool = True,
    force_recreate: bool = False,
    wait_idle: bool = True,
    timeout_s: int = 120,
    seed_mode: str = "silent",
) -> dict[str, Any]:
    ls_address, csrf_token = _resolve_agy_ls_conn(bridge_con, ls_address, csrf_token)
    if not ls_address or not csrf_token:
        raise RuntimeError("Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN environment variables.")

    norm_seed = "handoff" if str(seed_mode or "silent").strip().lower() == "handoff" else "silent"

    sync_res = sync_codex_workspace(
        bridge_con=bridge_con,
        cwd=cwd,
        include_archived=False,
        include_exec=False,
        include_subagents=False,
        skip_empty=True,
        prune_stale=prune_stale,
        bind_latest=True,
        force=False,
    )

    project_id = resolve_agy_project_id(cwd)
    if not project_id:
        raise RuntimeError(f"Could not find Antigravity projectId for workspace: {cwd}")

    listed_agy = call_agy_conversation_service(
        "ListConversations",
        {"projectId": project_id, "pageSize": 200, "includeArchived": False},
        ls_address,
        csrf_token,
    )
    live_convs = listed_agy.get("conversations") or []
    live_ids = {c.get("id") for c in live_convs if c.get("id")}
    ws_norm = normalize_path(cwd)
    mirror_rows = bridge_con.execute(
        "SELECT * FROM agy_mirrors WHERE workspace_norm = ?",
        (ws_norm,),
    ).fetchall()
    mirror_by_tid = {r["codex_thread_id"]: dict(r) for r in mirror_rows}
    all_mirror_owner_by_tid = {
        str(r["codex_thread_id"]): str(r["agy_conversation_id"])
        for r in bridge_con.execute("SELECT codex_thread_id, agy_conversation_id FROM agy_mirrors").fetchall()
    }
    tag_to_conv_ids: dict[str, list[str]] = {}
    for c in live_convs:
        cid = c.get("id")
        if not cid:
            continue
        c_info = _extract_agy_conv_info(
            c,
            pb_ann=_read_agy_annotation_pbtxt(str(cid)),
            mirror_owner_by_tid=all_mirror_owner_by_tid,
        )
        for tg in c_info["tags"]:
            if isinstance(tg, str) and tg.startswith("codex:"):
                t_key = tg[6:]
                lst = tag_to_conv_ids.setdefault(t_key, [])
                if all_mirror_owner_by_tid.get(t_key) == cid:
                    lst.insert(0, cid)
                else:
                    lst.append(cid)

    mirrors_out: list[dict[str, Any]] = []
    created_ids: list[tuple[str, str]] = []
    created_count = 0
    already_mirrored_count = 0
    replaced_old_count = 0
    active_tids: set[str] = set()
    ts = now_ts()

    for t in sync_res["threads"]:
        tid = t["id"]
        title = t["title"]
        active_tids.add(tid)
        tag_key = f"codex:{tid}"

        matched_existing_ids: list[str] = list(dict.fromkeys(tag_to_conv_ids.get(tid, [])))
        if tid in mirror_by_tid:
            cand = mirror_by_tid[tid]["agy_conversation_id"]
            if cand in live_ids and cand not in matched_existing_ids:
                matched_existing_ids.append(cand)
        existing_agy_id = matched_existing_ids[0] if matched_existing_ids else ""

        if existing_agy_id and not force_recreate:
            bridge_con.execute(
                """
                INSERT INTO agy_mirrors (
                    codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id,
                    title, synced_source_updated_at, created_at, updated_at,
                    seed_mode, last_synced_codex_title, last_synced_agy_title, lifecycle_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
                ON CONFLICT(codex_thread_id) DO UPDATE SET
                    agy_project_id = excluded.agy_project_id,
                    agy_conversation_id = excluded.agy_conversation_id,
                    title = excluded.title,
                    last_synced_codex_title = CASE WHEN agy_mirrors.last_synced_codex_title = '' THEN excluded.title ELSE agy_mirrors.last_synced_codex_title END,
                    last_synced_agy_title = CASE WHEN agy_mirrors.last_synced_agy_title = '' THEN excluded.title ELSE agy_mirrors.last_synced_agy_title END,
                    lifecycle_state = 'active',
                    updated_at = excluded.updated_at
                """,
                (tid, ws_norm, project_id, existing_agy_id, title, ts, ts, ts, norm_seed, title, title),
            )
            bridge_con.commit()
            upsert_binding(
                bridge_con,
                workspace=cwd,
                codex_thread_id=tid,
                agy_conversation_id=existing_agy_id,
                title=title,
                notes="1:1 Antigravity UI mirror binding",
                update_workspace_default=False,
            )
            already_mirrored_count += 1
            mirrors_out.append(
                {
                    "codex_thread_id": tid,
                    "title": title,
                    "agy_conversation_id": existing_agy_id,
                    "transcript_path": t.get("transcript_path", ""),
                    "status": "already_mirrored",
                }
            )
            continue

        created: dict[str, Any] = {}
        seed_chars_used = 0
        if norm_seed == "silent":
            created = call_agy_conversation_service(
                "CreateConversation",
                {
                    "projectId": project_id,
                    "title": title,
                    "tags": ["codex-sync", tag_key],
                },
                ls_address,
                csrf_token,
            )
        else:
            last_err: Exception | None = None
            for cap in (105000, 65000, 40000):
                seed_prompt = build_full_codex_handoff(bridge_con, cwd, t, max_chars=cap)
                try:
                    created = call_agy_conversation_service(
                        "CreateConversation",
                        {
                            "projectId": project_id,
                            "title": title,
                            "tags": ["codex-sync", tag_key],
                            "model": model,
                            "prompt": [{"text": seed_prompt}],
                        },
                        ls_address,
                        csrf_token,
                    )
                    seed_chars_used = len(seed_prompt)
                    break
                except Exception as exc:
                    last_err = exc
            if not created and last_err is not None:
                raise last_err

        new_id = ((created.get("conversation") or {}).get("id") or "").strip()
        if not new_id:
            raise RuntimeError(f"CreateConversation did not return an id for {tid}: {created}")

        call_agy_conversation_service(
            "UpdateConversation",
            {
                "conversationId": new_id,
                "annotations": {"title": title, "tags": ["codex-sync", tag_key]},
            },
            ls_address,
            csrf_token,
        )

        if force_recreate:
            for old_cid in matched_existing_ids:
                if old_cid and old_cid != new_id:
                    _delete_or_archive_agy_conv(old_cid, ls_address, csrf_token)
                    replaced_old_count += 1

        bridge_con.execute(
            """
            INSERT INTO agy_mirrors (
                codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id,
                title, synced_source_updated_at, created_at, updated_at,
                seed_mode, last_synced_codex_title, last_synced_agy_title, lifecycle_state
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
            ON CONFLICT(codex_thread_id) DO UPDATE SET
                agy_project_id = excluded.agy_project_id,
                agy_conversation_id = excluded.agy_conversation_id,
                title = excluded.title,
                synced_source_updated_at = excluded.synced_source_updated_at,
                seed_mode = excluded.seed_mode,
                last_synced_codex_title = excluded.last_synced_codex_title,
                last_synced_agy_title = excluded.last_synced_agy_title,
                lifecycle_state = 'active',
                updated_at = excluded.updated_at
            """,
            (tid, ws_norm, project_id, new_id, title, ts, ts, ts, norm_seed, title, title),
        )
        bridge_con.commit()
        upsert_binding(
            bridge_con,
            workspace=cwd,
            codex_thread_id=tid,
            agy_conversation_id=new_id,
            title=title,
            notes=f"1:1 Antigravity UI mirror binding (seed_mode={norm_seed})",
            update_workspace_default=False,
        )
        if norm_seed == "handoff":
            try:
                cing = ingest_codex_thread_turns(bridge_con, tid, cwd)
                _set_watermark(
                    bridge_con,
                    "antigravity",
                    new_id,
                    "codex",
                    tid,
                    int(cing.get("total_turns") or t.get("turns_count") or 0),
                    ts,
                    str(cing.get("last_turn_hash") or ""),
                )
            except Exception as exc:
                log_err(f"Warning: mirror watermark init failed: {exc}")
        created_count += 1
        if norm_seed == "handoff":
            created_ids.append((new_id, title))
        mirrors_out.append(
            {
                "codex_thread_id": tid,
                "title": title,
                "agy_conversation_id": new_id,
                "seed_mode": norm_seed,
                "seed_chars": seed_chars_used,
                "transcript_path": t.get("transcript_path", ""),
                "status": "created",
            }
        )

    archived_stale_count = 0
    if prune_stale:
        for old_tid, mrow in mirror_by_tid.items():
            if old_tid not in active_tids:
                old_agy_id = mrow["agy_conversation_id"]
                if old_agy_id in live_ids:
                    _delete_or_archive_agy_conv(old_agy_id, ls_address, csrf_token)
                    archived_stale_count += 1
                bridge_con.execute("DELETE FROM agy_mirrors WHERE codex_thread_id = ?", (old_tid,))
        bridge_con.commit()

    idle_states: dict[str, str] = {}
    if wait_idle and created_ids:
        deadline = time.time() + max(10, timeout_s)
        pending = {cid for cid, _ in created_ids}
        while pending and time.time() < deadline:
            time.sleep(2.0)
            for cid in list(pending):
                info = call_agy_conversation_service(
                    "GetConversation",
                    {"conversationId": cid},
                    ls_address,
                    csrf_token,
                )
                rstate = ((info.get("state") or {}).get("runState") or "").strip()
                idle_states[cid] = rstate
                if rstate == "RUN_STATE_IDLE":
                    pending.discard(cid)
        for cid, title in created_ids:
            call_agy_conversation_service(
                "UpdateConversation",
                {"conversationId": cid, "annotations": {"title": title}},
                ls_address,
                csrf_token,
            )

    record_event(
        bridge_con,
        workspace=cwd,
        source_client="antigravity",
        event_type="agy_materialize",
        summary=(
            f"Mirrored {len(mirrors_out)} valid active Codex threads to Antigravity UI "
            f"(seed={norm_seed}, created={created_count}, existing={already_mirrored_count}, "
            f"replaced_old={replaced_old_count}, pruned={archived_stale_count})"
        ),
    )

    return {
        "workspace": cwd,
        "project_id": project_id,
        "seed_mode": norm_seed,
        "created_count": created_count,
        "already_mirrored_count": already_mirrored_count,
        "replaced_old_count": replaced_old_count,
        "archived_stale_mirrors_count": archived_stale_count,
        "idle_states": idle_states,
        "mirrors": mirrors_out,
        "sync_summary": {
            "total_threads": sync_res["total_threads"],
            "pruned_count": sync_res["pruned_count"],
            "bound_thread": sync_res["bound_thread"],
        },
    }


def _cleanup_mirror_db_rows(bridge_con: sqlite3.Connection, codex_tid: str, agy_cid: str) -> None:
    if codex_tid:
        bridge_con.execute("DELETE FROM agy_mirrors WHERE codex_thread_id = ?", (codex_tid,))
        bridge_con.execute("DELETE FROM session_bindings WHERE codex_thread_id = ?", (codex_tid,))
        bridge_con.execute("DELETE FROM shared_memories WHERE dedup_key = ?", (f"codex_thread:{codex_tid}",))
        bridge_con.execute("DELETE FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ?", (codex_tid,))
        bridge_con.execute("DELETE FROM sync_watermarks WHERE source_session_id = ? OR target_session_id = ?", (codex_tid, codex_tid))
        bridge_con.execute("DELETE FROM source_versions WHERE session_id = ?", (codex_tid,))
        bridge_con.execute("DELETE FROM rollout_segment_cache WHERE thread_id = ?", (codex_tid,))
        for fp in (
            TRANSCRIPTS_DIR / f"{codex_tid}.md",
            TRANSCRIPTS_DIR / f"live_stream_{codex_tid}.md",
            TRANSCRIPTS_DIR / f"pending_for_codex_{codex_tid}.md",
        ):
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
    if agy_cid:
        bridge_con.execute("DELETE FROM agy_mirrors WHERE agy_conversation_id = ?", (agy_cid,))
        bridge_con.execute("DELETE FROM session_bindings WHERE agy_conversation_id = ?", (agy_cid,))
        bridge_con.execute("DELETE FROM shared_memories WHERE dedup_key = ?", (f"agy_session:{agy_cid}",))
        bridge_con.execute("DELETE FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ?", (agy_cid,))
        bridge_con.execute("DELETE FROM sync_watermarks WHERE source_session_id = ? OR target_session_id = ?", (agy_cid, agy_cid))
        bridge_con.execute("DELETE FROM source_versions WHERE session_id = ?", (agy_cid,))
        try:
            (TRANSCRIPTS_DIR / f"agy_{agy_cid}.md").unlink(missing_ok=True)
        except OSError:
            pass


def prune_bridge_storage(bridge_con: sqlite3.Connection, vacuum: bool = False) -> dict[str, Any]:
    """Prune legacy v2.x-v3.6 orphaned rows & transcript files without touching active mirrored sessions."""
    mirror_tids = {str(r["codex_thread_id"]) for r in bridge_con.execute("SELECT codex_thread_id FROM agy_mirrors").fetchall()}
    mirror_cids = {str(r["agy_conversation_id"]) for r in bridge_con.execute("SELECT agy_conversation_id FROM agy_mirrors").fetchall()}
    mirror_ws = {str(r["workspace_norm"]) for r in bridge_con.execute("SELECT DISTINCT workspace_norm FROM agy_mirrors").fetchall()}

    existing_codex_tids: set[str] = set()
    con_state = open_ro_sqlite(CODEX_STATE_DB)
    if con_state:
        try:
            existing_codex_tids = {str(r["id"]) for r in con_state.execute("SELECT id FROM threads").fetchall()}
        finally:
            con_state.close()

    existing_agy_cids: set[str] = set()
    if AGY_CONVERSATIONS_DIR.exists():
        for p in AGY_CONVERSATIONS_DIR.glob("*.db"):
            existing_agy_cids.add(p.stem)
    con_sum = open_ro_sqlite(AGY_SUMMARIES_DB)
    if con_sum:
        try:
            existing_agy_cids |= {str(r["conversation_id"]) for r in con_sum.execute("SELECT conversation_id FROM conversation_summaries").fetchall()}
        finally:
            con_sum.close()

    default_tids = {
        str(r["codex_thread_id"])
        for r in bridge_con.execute("SELECT codex_thread_id FROM session_bindings WHERE agy_conversation_id = ''").fetchall()
        if str(r["codex_thread_id"]) in existing_codex_tids
    }
    keep_tids = mirror_tids | default_tids
    keep_cids = mirror_cids | existing_agy_cids
    counts: dict[str, int] = {}

    # 1. Stale session_bindings for deleted Antigravity/Codex conversations
    stale_bind_ids = [
        r["id"]
        for r in bridge_con.execute("SELECT id, agy_conversation_id, codex_thread_id FROM session_bindings").fetchall()
        if (r["agy_conversation_id"] and str(r["agy_conversation_id"]) not in keep_cids)
        or (existing_codex_tids and str(r["codex_thread_id"]) not in existing_codex_tids)
    ]
    if stale_bind_ids:
        bridge_con.executemany("DELETE FROM session_bindings WHERE id = ?", [(i,) for i in stale_bind_ids])
    counts["session_bindings"] = len(stale_bind_ids)

    # 2. Dead v3.4 agy_session memories + deleted/test workspace codex_session/workspace_index memories
    cur = bridge_con.execute("DELETE FROM shared_memories WHERE category = 'agy_session'")
    dead_mem_cnt = cur.rowcount
    if keep_tids:
        cur = bridge_con.execute(
            f"DELETE FROM shared_memories WHERE category = 'codex_session' AND related_codex_thread_id NOT IN ({','.join('?' for _ in keep_tids)})",
            tuple(keep_tids),
        )
        dead_mem_cnt += cur.rowcount
    if mirror_ws:
        cur = bridge_con.execute(
            f"DELETE FROM shared_memories WHERE category = 'workspace_index' AND workspace_norm NOT IN ({','.join('?' for _ in mirror_ws)})",
            tuple(mirror_ws),
        )
        dead_mem_cnt += cur.rowcount
    counts["shared_memories"] = dead_mem_cnt

    # 3. Non-active rollout_segment_cache rows (frees ~5MB+ of old one-off read caches)
    if keep_tids:
        cur = bridge_con.execute(
            f"DELETE FROM rollout_segment_cache WHERE thread_id NOT IN ({','.join('?' for _ in keep_tids)})",
            tuple(keep_tids),
        )
    else:
        cur = bridge_con.execute("DELETE FROM rollout_segment_cache")
    counts["rollout_segment_cache"] = cur.rowcount

    # 4. Stale conversation_turn_ledger rows
    led_cnt = 0
    if keep_tids:
        cur = bridge_con.execute(
            f"DELETE FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id NOT IN ({','.join('?' for _ in keep_tids)})",
            tuple(keep_tids),
        )
        led_cnt += cur.rowcount
    if keep_cids:
        cur = bridge_con.execute(
            f"DELETE FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id NOT IN ({','.join('?' for _ in keep_cids)})",
            tuple(keep_cids),
        )
        led_cnt += cur.rowcount
    counts["conversation_turn_ledger"] = led_cnt

    # 5. Stale sync_watermarks & source_versions
    keep_all = keep_tids | keep_cids | {"__workspace__"}
    wm_del = [
        (r["target_client"], r["target_session_id"], r["source_client"], r["source_session_id"])
        for r in bridge_con.execute("SELECT target_client, target_session_id, source_client, source_session_id FROM sync_watermarks").fetchall()
        if r["target_session_id"] not in keep_all or r["source_session_id"] not in keep_all
    ]
    if wm_del:
        bridge_con.executemany(
            "DELETE FROM sync_watermarks WHERE target_client = ? AND target_session_id = ? AND source_client = ? AND source_session_id = ?",
            wm_del,
        )
    counts["sync_watermarks"] = len(wm_del)

    sv_del = [
        (r["source_client"], r["session_id"])
        for r in bridge_con.execute("SELECT source_client, session_id, updated_at FROM source_versions").fetchall()
        if (r["source_client"] in ("codex", "rollout_segs") and r["session_id"] not in keep_tids)
        or (r["source_client"] in ("antigravity", "agy_route_mode", "lifecycle_ignored_agy", "fork_routed_agy_turn", "agy_last_cmd_kind", "agy_fork_base_codex_idx") and r["session_id"] not in keep_cids)
        or (r["source_client"] == "codex_queue_inflight" and (now_ts() - int(r["updated_at"] or 0)) > 3600)
        or (r["source_client"] == "codex_moved_from_ws" and (now_ts() - int(r["updated_at"] or 0)) > 86400)
    ]
    if sv_del:
        bridge_con.executemany("DELETE FROM source_versions WHERE source_client = ? AND session_id = ?", sv_del)
    counts["source_versions"] = len(sv_del)

    # 6. Trim old shared_events beyond latest 150
    ev_cur = bridge_con.execute(
        "DELETE FROM shared_events WHERE id NOT IN (SELECT id FROM shared_events ORDER BY id DESC LIMIT 150)"
    )
    counts["shared_events"] = ev_cur.rowcount
    bridge_con.commit()

    # 7. Clean orphaned files in transcripts/
    removed_files = 0
    if TRANSCRIPTS_DIR.exists():
        for fp in TRANSCRIPTS_DIR.iterdir():
            if not fp.is_file():
                continue
            name = fp.name
            remove = False
            if name.startswith("agy_") or name.startswith("__") or name in ("live_stream_new.md", "live_stream_latest.md"):
                remove = True
            elif name.startswith("pending_for_codex_") and name.endswith(".md"):
                tid = name[len("pending_for_codex_") : -3]
                if tid not in keep_tids:
                    remove = True
            elif name.startswith("live_stream_") and name.endswith(".md"):
                tid = name[len("live_stream_") : -3]
                if tid not in keep_tids:
                    remove = True
            elif name.endswith(".md"):
                tid = name[:-3]
                if tid not in keep_tids:
                    remove = True
            if remove:
                try:
                    fp.unlink()
                    removed_files += 1
                except OSError:
                    pass
    counts["transcript_files_removed"] = removed_files

    if vacuum:
        bridge_con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        bridge_con.execute("VACUUM")
    return counts


_LIFECYCLE_THREAD_LOCK = threading.Lock()
LIFECYCLE_LOCK_FILE = DATA_DIR / ".lifecycle_sync.lock"


def _prefetch_global_ls_conversations_by_pid(ls_addr: str, tok: str) -> dict[str, list[dict[str, Any]]] | None:
    """Fetch all top-level Antigravity conversations in 1 paginated RPC and partition by metadata.projectId."""
    if not ls_addr or not tok:
        return None
    all_convs: list[dict[str, Any]] = []
    page_token = ""
    try:
        for _ in range(12):
            req_p: dict[str, Any] = {"pageSize": 100, "includeArchived": True}
            if page_token:
                req_p["pageToken"] = page_token
            resp_p = call_agy_conversation_service("ListConversations", req_p, ls_addr, tok, timeout=10)
            if not isinstance(resp_p, dict):
                return None
            all_convs.extend(resp_p.get("conversations") or [])
            page_token = str(resp_p.get("nextPageToken") or "").strip()
            if not page_token:
                break
    except Exception:
        return None
    by_pid: dict[str, list[dict[str, Any]]] = {}
    for c in all_convs:
        if not isinstance(c, dict):
            continue
        pid = str(((c.get("metadata") or {}).get("projectId")) or "").strip()
        if pid:
            by_pid.setdefault(pid, []).append(c)
    return by_pid


def _build_lifecycle_sweep_context(
    bridge_con: sqlite3.Connection,
    ls_address: str = "",
    csrf_token: str = "",
    prefetch_global_ls: bool = False,
) -> dict[str, Any]:
    ls_addr, tok = _resolve_agy_ls_conn(bridge_con, ls_address, csrf_token)
    codex_rows, codex_all, active_inter = _load_codex_threads_bundle()
    agy_sum_rows, conv_parents = _load_agy_summaries_snapshot()
    session_index_map = _read_codex_session_index_map()
    ctx: dict[str, Any] = {
        "ls_conn": (ls_addr, tok),
        "codex_rows": codex_rows,
        "codex_all": codex_all,
        "codex_active_inter": active_inter,
        "agy_summaries": (agy_sum_rows, conv_parents),
        "session_index_map": session_index_map,
        "global_ls_by_pid": None,
        "global_ls_attempted": False,
    }
    if prefetch_global_ls and ls_addr and tok:
        ctx["global_ls_attempted"] = True
        ctx["global_ls_by_pid"] = _prefetch_global_ls_conversations_by_pid(ls_addr, tok)
    return ctx


def _compute_ws_agy_listing_sig(
    project_id: str,
    mirrored_agy_set: set[str],
    agy_sum_rows: dict[str, dict[str, Any]],
) -> str:
    ann_hash, raw_ann_snap = _get_agy_annotations_snapshot()
    proj_sig = _projects_dir_stat_sig(AGY_PROJECTS_DIR)
    db_stems = _get_agy_conv_db_stems()
    rel_sums = [
        f"{cid}:{sr.get('title') or ''}:{sr.get('project_id') or ''}:{sr.get('status') or ''}:{int(sr.get('not_fully_idle') or 0)}:{sr.get('last_user_input_step_index')}"
        for cid, sr in sorted(agy_sum_rows.items())
        if str(sr.get("project_id") or "") == project_id or cid in mirrored_agy_set
    ]
    payload = "|".join(
        [
            str(_AGY_LS_MUTATION_SEQ),
            ann_hash,
            str(len(raw_ann_snap)),
            repr(proj_sig),
            ",".join(db_stems),
            ";".join(rel_sums),
        ]
    )
    return hashlib.sha1(payload.encode("utf-8", errors="replace")).hexdigest()[:16]


def _compute_pair_turn_sync_sig(
    bridge_con: sqlite3.Connection,
    tid: str,
    agy_id: str,
    crow: dict[str, Any] | None,
    ainfo: dict[str, Any] | None,
    sum_row: dict[str, Any] | sqlite3.Row | None,
) -> tuple[Any, ...] | None:
    if crow is None or ainfo is None:
        return None
    rp_str = strip_win_extended_prefix(str(crow.get("rollout_path") or ""))
    rp_sig = _file_stat_sig(Path(rp_str)) if rp_str else ""
    tail_seg_sig = ""
    seg_cache = _ROLLOUT_SEGMENTS_MEM_CACHE.get(tid)
    if seg_cache and seg_cache[2]:
        tail_seg_sig = _file_stat_sig(seg_cache[2][-1])
    w_locked = is_codex_thread_writer_locked(tid)
    logs_dir = AGY_BRAIN_DIR / agy_id / ".system_generated" / "logs"
    tc_sig = _compute_agy_transcript_sig_with_chunks(logs_dir)
    tf_sig = ""
    adb_sig = _sqlite_db_sig(AGY_CONVERSATIONS_DIR / f"{agy_id}.db")
    sum_tup: tuple[Any, ...] | None = None
    if sum_row is not None:
        skeys = sum_row.keys() if hasattr(sum_row, "keys") else ()
        sum_tup = (
            int(sum_row["step_count"] or 0) if "step_count" in skeys else -1,
            str(sum_row["last_modified_time"] or "") if "last_modified_time" in skeys else "",
            str(sum_row["status"] or "") if "status" in skeys else "",
            int(sum_row["not_fully_idle"] or 0) if "not_fully_idle" in skeys else 0,
            int(sum_row["last_user_input_step_index"]) if ("last_user_input_step_index" in skeys and sum_row["last_user_input_step_index"] is not None) else -1,
        )
    sv_rows = bridge_con.execute(
        "SELECT source_client, session_id, source_marker, total_turns FROM source_versions "
        "WHERE (session_id = ? AND source_client IN ('codex_revert_state')) "
        "   OR (session_id = ? AND source_client IN ('agy_step_cap', 'agy_timeline_state', 'agy_reconciled_rewind', 'agy_ls_step_hwm', 'agy_ui_materialized_ram'))",
        (tid, agy_id),
    ).fetchall()
    sv_map = {(str(r["source_client"]), str(r["session_id"])): (str(r["source_marker"] or ""), int(r["total_turns"] or 0)) for r in sv_rows}
    wm_rows = bridge_con.execute(
        "SELECT target_client, last_turn_index, last_turn_hash FROM sync_watermarks "
        "WHERE (target_client = 'codex' AND target_session_id = ? AND source_session_id = ?) "
        "   OR (target_client = 'antigravity' AND target_session_id = ? AND source_session_id = ?)",
        (tid, agy_id, agy_id, tid),
    ).fetchall()
    wm_tup = tuple(sorted((str(r["target_client"]), int(r["last_turn_index"] or 0), str(r["last_turn_hash"] or "")) for r in wm_rows))
    c_top = bridge_con.execute(
        "SELECT turn_index, content_hash FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ? ORDER BY turn_index DESC LIMIT 1",
        (tid,),
    ).fetchone()
    a_top = bridge_con.execute(
        "SELECT turn_index, content_hash FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? ORDER BY turn_index DESC LIMIT 1",
        (agy_id,),
    ).fetchone()
    return (
        crow.get("updated_at"),
        bool(crow.get("archived")),
        rp_str,
        rp_sig,
        tail_seg_sig,
        w_locked,
        round(float(ainfo.get("updated_epoch") or 0.0), 3),
        bool(ainfo.get("is_running")),
        sum_tup,
        tc_sig,
        tf_sig,
        adb_sig,
        sv_map.get(("codex_revert_state", tid)),
        sv_map.get(("agy_step_cap", agy_id)),
        sv_map.get(("agy_timeline_state", agy_id)),
        sv_map.get(("agy_reconciled_rewind", agy_id)),
        sv_map.get(("agy_ls_step_hwm", agy_id)),
        sv_map.get(("agy_ui_materialized_ram", agy_id)),
        wm_tup,
        (int(c_top["turn_index"]), str(c_top["content_hash"] or "")) if c_top else None,
        (int(a_top["turn_index"]), str(a_top["content_hash"] or "")) if a_top else None,
    )


def _compute_ws_full_lifecycle_sig(
    bridge_con: sqlite3.Connection,
    ws_norm: str,
    project_id: str,
    mirror_rows: list[dict[str, Any]],
    codex_all: dict[str, dict[str, Any]],
    agy_sum_rows: dict[str, dict[str, Any]],
    session_index_map: dict[str, dict[str, Any]],
    ws_agy_list_sig: str,
) -> str:
    mirrored_tids = {str(r["codex_thread_id"]) for r in mirror_rows if r.get("codex_thread_id")}
    mirrored_cids = {str(r["agy_conversation_id"]) for r in mirror_rows if r.get("agy_conversation_id")}
    nested_roots = _get_nested_child_workspaces(ws_norm)
    nested_prefixes = [r if r.endswith(os.sep) else r + os.sep for r in nested_roots]
    ws_pref = ws_norm if ws_norm.endswith(os.sep) else ws_norm + os.sep

    mr_parts = [
        f"{r['codex_thread_id']}:{r['agy_conversation_id']}:{r.get('lifecycle_state') or 'active'}:{r.get('title') or ''}:{r.get('last_synced_codex_title') or ''}:{r.get('last_synced_agy_title') or ''}"
        for r in sorted(mirror_rows, key=lambda x: str(x["codex_thread_id"]))
    ]

    cand_codex_map: dict[str, dict[str, Any]] = {}
    for tid in mirrored_tids:
        d_m = codex_all.get(tid)
        if d_m is not None:
            cand_codex_map[tid] = d_m
    for tid, nc, d_a in _load_codex_threads_bundle()[2]:
        if tid in cand_codex_map or not nc:
            continue
        if nc == ws_norm or nc.startswith(ws_pref):
            if not any(nc == nr or nc.startswith(np) for nr, np in zip(nested_roots, nested_prefixes)):
                cand_codex_map[tid] = d_a

    lock_dir = CODEX_DIR / "thread-writer-locks"
    lock_stems: set[str] = set()
    if cand_codex_map:
        try:
            with os.scandir(lock_dir) as lit:
                for le in lit:
                    if le.name.endswith(".lock"):
                        lock_stems.add(le.name[:-5])
        except OSError:
            pass

    rel_codex_parts: list[str] = []
    for tid in sorted(cand_codex_map):
        d = cand_codex_map[tid]
        rp_s = strip_win_extended_prefix(str(d.get("rollout_path") or ""))
        rp_sig = _fast_str_stat_sig(rp_s) if rp_s else ""
        w_lck = int(is_codex_thread_writer_locked(tid)) if tid in lock_stems else 0
        idx_e = session_index_map.get(tid) or {}
        rel_codex_parts.append(
            f"{tid}:{normalize_path(d.get('cwd') or '')}:{d.get('updated_at')}:{int(bool(d.get('archived')))}:{d.get('name') or ''}:{d.get('title') or ''}:{d.get('first_user_message') or ''}:{d.get('preview') or ''}:{rp_sig}:{w_lck}:{idx_e.get('thread_name') or ''}:{idx_e.get('updated_epoch') or 0}"
        )

    foreign_mr_parts: list[str] = []
    unowned_cand_tids = [tid for tid in cand_codex_map if tid not in mirrored_tids]
    if unowned_cand_tids:
        f_rows = bridge_con.execute(
            f"SELECT codex_thread_id, workspace_norm, agy_conversation_id FROM agy_mirrors WHERE codex_thread_id IN ({','.join('?' for _ in unowned_cand_tids)})",
            tuple(unowned_cand_tids),
        ).fetchall()
        for fr in sorted(f_rows, key=lambda x: str(x["codex_thread_id"])):
            foreign_mr_parts.append(f"{fr['codex_thread_id']}:{fr['workspace_norm']}:{fr['agy_conversation_id']}")

    rel_cids = set(mirrored_cids)
    for cid, sr in agy_sum_rows.items():
        if str(sr.get("project_id") or "") == project_id:
            rel_cids.add(cid)
        else:
            for u in _parse_workspace_uris(sr.get("workspace_uris")):
                if match_workspace(u, ws_norm, mode="subtree"):
                    nu = normalize_path(u)
                    if not any(nu == nr or nu.startswith(np) for nr, np in zip(nested_roots, nested_prefixes)):
                        rel_cids.add(cid)
                        break

    rel_agy_parts: list[str] = []
    for cid in sorted(rel_cids):
        sr = agy_sum_rows.get(cid)
        logs_d = AGY_BRAIN_DIR / cid / ".system_generated" / "logs"
        tc_s = _compute_agy_transcript_sig_with_chunks(logs_d)
        tf_s = ""
        db_s = _sqlite_db_sig(AGY_CONVERSATIONS_DIR / f"{cid}.db")
        sr_s = (
            f"{sr.get('step_count')}:{sr.get('last_modified_time')}:{sr.get('status')}:{sr.get('not_fully_idle')}:{sr.get('last_user_input_step_index')}"
            if sr
            else ""
        )
        rel_agy_parts.append(f"{cid}:{sr_s}:{tc_s}:{tf_s}:{db_s}")

    ign_cnt = int(
        (
            bridge_con.execute(
                "SELECT COUNT(*) FROM source_versions WHERE source_client = 'lifecycle_ignored_agy' AND source_marker = ?",
                (ws_norm,),
            ).fetchone()
            or [0]
        )[0]
    )
    rev_rows = (
        bridge_con.execute(
            f"SELECT session_id, source_marker, total_turns FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id IN ({','.join('?' for _ in mirrored_tids)})",
            tuple(mirrored_tids),
        ).fetchall()
        if mirrored_tids
        else []
    )
    cap_rows = (
        bridge_con.execute(
            f"SELECT source_client, session_id, source_marker, total_turns FROM source_versions WHERE source_client IN ('agy_step_cap', 'agy_timeline_state') AND session_id IN ({','.join('?' for _ in rel_cids)})",
            tuple(rel_cids),
        ).fetchall()
        if rel_cids
        else []
    )
    led_c = (
        bridge_con.execute(
            f"SELECT session_id, MAX(turn_index), COUNT(*) FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id IN ({','.join('?' for _ in mirrored_tids)}) GROUP BY session_id",
            tuple(mirrored_tids),
        ).fetchall()
        if mirrored_tids
        else []
    )
    led_a = (
        bridge_con.execute(
            f"SELECT session_id, MAX(turn_index), COUNT(*) FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id IN ({','.join('?' for _ in rel_cids)}) GROUP BY session_id",
            tuple(rel_cids),
        ).fetchall()
        if rel_cids
        else []
    )
    has_baseline_sig = (
        bridge_con.execute(
            "SELECT 1 FROM source_versions WHERE source_client = 'lifecycle_baseline' AND session_id = ?",
            (ws_norm,),
        ).fetchone()
        is not None
    )
    raw_full = "|".join(
        [
            _bridge_db_key(bridge_con),
            _fast_str_stat_sig(str(_codex_global_state_path())),
            ws_agy_list_sig,
            str(int(has_baseline_sig)),
            str(int(ws_norm in discover_shared_workspaces())),
            str(ign_cnt),
            ";".join(mr_parts),
            ";".join(foreign_mr_parts),
            ";".join(rel_codex_parts),
            ";".join(rel_agy_parts),
            repr(sorted((str(r[0]), str(r[1]), int(r[2] or 0)) for r in rev_rows)),
            repr(sorted((str(r[0]), str(r[1]), str(r[2]), int(r[3] or 0)) for r in cap_rows)),
            repr(sorted((str(r[0]), int(r[1] or 0), int(r[2] or 0)) for r in led_c)),
            repr(sorted((str(r[0]), int(r[1] or 0), int(r[2] or 0)) for r in led_a)),
        ]
    )
    return hashlib.sha1(raw_full.encode("utf-8", errors="replace")).hexdigest()[:20]


def _agy_conv_has_completed_turn(bridge_con: sqlite3.Connection, cid: str, ws_clean: str) -> bool:
    ingest_agy_transcript_turns(bridge_con, cid, ws_clean)
    row = bridge_con.execute(
        "SELECT 1 FROM conversation_turn_ledger "
        "WHERE source_client = 'antigravity' AND session_id = ? AND is_handoff_seed = 0 "
        "AND TRIM(user_text) != '' AND TRIM(assistant_text) != '' LIMIT 1",
        (cid,),
    ).fetchone()
    return row is not None


def sync_session_lifecycle(
    bridge_con: sqlite3.Connection,
    cwd: str,
    ls_address: str = "",
    csrf_token: str = "",
    sync_new_codex: bool = True,
    sync_new_agy: bool = True,
    include_existing_agy: bool = False,
    seed_mode: str = "silent",
    lock_timeout_s: float = 10.0,
    active_agy_id: str = "",
    sweep_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bidirectionally reconcile session create, rename, archive, unarchive, and delete across Antigravity & Codex."""
    _sync_runtime_paths_from_env()
    LIFECYCLE_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    acquired_thread = _LIFECYCLE_THREAD_LOCK.acquire(timeout=max(0.05, float(lock_timeout_s)))
    if not acquired_thread:
        return {"ok": True, "skipped": True, "reason": "lock_busy"}
    lock_fh = None
    locked_file = False
    try:
        lock_fh = LIFECYCLE_LOCK_FILE.open("a+b")
        if os.name == "nt":
            try:
                if LIFECYCLE_LOCK_FILE.stat().st_size == 0:
                    lock_fh.write(b"0")
                    lock_fh.flush()
            except OSError:
                pass
        deadline = time.monotonic() + max(0.05, float(lock_timeout_s))
        while True:
            if _try_lock_fd_nonblocking(lock_fh.fileno()):
                locked_file = True
                break
            if time.monotonic() >= deadline:
                return {"ok": True, "skipped": True, "reason": "lock_busy"}
            time.sleep(0.025)
        return _sync_session_lifecycle_unlocked(
            bridge_con=bridge_con,
            cwd=cwd,
            ls_address=ls_address,
            csrf_token=csrf_token,
            sync_new_codex=sync_new_codex,
            sync_new_agy=sync_new_agy,
            include_existing_agy=include_existing_agy,
            seed_mode=seed_mode,
            active_agy_id=active_agy_id,
            sweep_ctx=sweep_ctx,
        )
    finally:
        if locked_file and lock_fh is not None:
            _unlock_fd(lock_fh.fileno())
        if lock_fh is not None:
            lock_fh.close()
        _LIFECYCLE_THREAD_LOCK.release()


def _count_agy_conv_db_steps(cid: str) -> int:
    clean_c = (cid or "").strip()
    if not clean_c:
        return 0
    db_p = AGY_CONVERSATIONS_DIR / f"{clean_c}.db"
    if not db_p.exists():
        return 0
    con_ro = open_ro_sqlite(db_p)
    if not con_ro:
        return 0
    try:
        row = con_ro.execute("SELECT COUNT(*) FROM steps").fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        con_ro.close()


def _parse_moved_from_ws_marker(raw_marker: str) -> tuple[str, str, int]:
    s = (raw_marker or "").strip()
    if not s:
        return ("", "", -1)
    if s.startswith("{"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                return (
                    normalize_path(str(obj.get("from_ws") or "")),
                    str(obj.get("old_agy_id") or "").strip(),
                    int(obj.get("old_steps") if obj.get("old_steps") is not None else -1),
                )
        except Exception:
            pass
    return (normalize_path(s), "", -1)


def _delete_agy_conversation_completely(
    bridge_con: sqlite3.Connection,
    old_agy_id: str,
    old_ws_norm: str = "",
    ls_addr: str = "",
    tok: str = "",
    sweep_ctx: dict[str, Any] | None = None,
) -> bool:
    """Delete an obsolete source-workspace Antigravity mirror after its Codex thread is confirmed materialized in a new shared workspace."""
    global _ANN_DIR_SNAP_CACHE
    cid = (old_agy_id or "").strip()
    if not cid:
        return False
    still_owned = bridge_con.execute(
        "SELECT 1 FROM agy_mirrors WHERE agy_conversation_id = ? LIMIT 1",
        (cid,),
    ).fetchone()
    if still_owned is not None:
        return False

    if ls_addr and tok:
        try:
            _call_agy_ls_rpc("DeleteCascadeTrajectory", {"cascadeId": cid}, ls_addr, tok, timeout=5)
        except Exception:
            pass
        try:
            call_agy_conversation_service("DeleteConversation", {"conversationId": cid}, ls_addr, tok, timeout=8)
        except Exception:
            pass

    for sfx in ("", "-wal", "-shm"):
        p_db = AGY_CONVERSATIONS_DIR / f"{cid}.db{sfx}"
        for _att in range(6):
            try:
                p_db.unlink(missing_ok=True)
                break
            except OSError:
                time.sleep(0.04)

    for p_aux in (AGY_ANNOTATIONS_DIR / f"{cid}.pbtxt", TRANSCRIPTS_DIR / f"agy_{cid}.md"):
        try:
            p_aux.unlink(missing_ok=True)
        except OSError:
            pass

    brain_sub = AGY_BRAIN_DIR / cid
    if brain_sub.exists():
        for _att in range(4):
            shutil.rmtree(brain_sub, ignore_errors=True)
            if not brain_sub.exists():
                break
            time.sleep(0.04)

    if AGY_SUMMARIES_DB.exists():
        try:
            con_sum_w = sqlite3.connect(str(AGY_SUMMARIES_DB), timeout=5.0)
            try:
                con_sum_w.execute("PRAGMA busy_timeout=5000")
                con_sum_w.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (cid,))
                con_sum_w.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (cid,))
                con_sum_w.commit()
            finally:
                con_sum_w.close()
            _delete_agy_proto_pb_entry(AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb", cid)
        except Exception as exc:
            log_err(f"Warning: deleting moved source summary {cid} failed: {exc}")

    bridge_con.execute("DELETE FROM session_bindings WHERE agy_conversation_id = ?", (cid,))
    bridge_con.execute("DELETE FROM sync_watermarks WHERE target_session_id = ? OR source_session_id = ?", (cid, cid))
    bridge_con.execute(
        "DELETE FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ?",
        (cid,),
    )
    bridge_con.execute(
        "DELETE FROM source_versions WHERE session_id = ? AND source_client IN "
        "('antigravity', 'agy_route_mode', 'lifecycle_ignored_agy', 'fork_routed_agy_turn', 'agy_last_cmd_kind', 'agy_fork_base_codex_idx')",
        (cid,),
    )
    bridge_con.execute(
        "DELETE FROM source_versions WHERE source_client = 'active_agy_conv' AND source_marker = ?",
        (cid,),
    )

    _AGY_TRAJ_TYPE_CACHE.pop(cid, None)
    _AGY_FORK_LINEAGE_CACHE.pop(cid, None)
    _AGY_DB_STEP_TURNS_CACHE.pop(cid, None)
    _PB_ANN_MEM_CACHE.pop(cid, None)
    _ANN_DIR_SNAP_CACHE = None
    _invalidate_agy_state_cache(cid, bump_ls=True)

    if sweep_ctx is not None:
        g_by_pid = sweep_ctx.get("global_ls_by_pid")
        if isinstance(g_by_pid, dict):
            for k_pid, c_list in list(g_by_pid.items()):
                if isinstance(c_list, list):
                    g_by_pid[k_pid] = [c for c in c_list if str(c.get("id") or "") != cid]
        try:
            sweep_ctx["agy_summaries"] = _load_agy_summaries_snapshot()
        except Exception:
            pass

    ws_n = normalize_path(old_ws_norm)
    if ws_n:
        db_k = _bridge_db_key(bridge_con)
        _LIFECYCLE_MEM_SIG_CACHE.pop((db_k, ws_n), None)
        for ws_k in [k for k in list(_WS_SYNC_SIG_CACHE.keys()) if len(k) >= 4 and k[0] == db_k and k[3] == ws_n]:
            _WS_SYNC_SIG_CACHE.pop(ws_k, None)
        bridge_con.execute(
            "DELETE FROM source_versions WHERE source_client = 'lifecycle_watch_sig' AND session_id = ?",
            (ws_n,),
        )
    bridge_con.commit()
    return True


def _detach_agy_mirror_for_moved_or_removed_codex(
    bridge_con: sqlite3.Connection,
    mr: dict[str, Any],
    ls_addr: str = "",
    tok: str = "",
    flush_agy_turns: bool = True,
    ainfo: dict[str, Any] | None = None,
) -> None:
    """Antigravity-Primary safe detach when a Codex thread moves out of `mr['workspace_norm']` or becomes projectless."""
    tid = str(mr.get("codex_thread_id") or "").strip()
    old_agy_id = str(mr.get("agy_conversation_id") or "").strip()
    mr_ws = normalize_path(str(mr.get("workspace_norm") or ""))
    ts_det = now_ts()
    if flush_agy_turns and tid and old_agy_id and mr_ws:
        try:
            sync_agy_turns_to_codex_rollout(
                bridge_con,
                mr_ws,
                tid,
                old_agy_id,
                notify_desktop=False,
                ls_addr=ls_addr,
                csrf_token=tok,
            )
        except Exception as exc:
            log_err(f"Warning: flushing Antigravity turns before detaching moved thread {tid} failed: {exc}")

    old_steps_cnt = _count_agy_conv_db_steps(old_agy_id) if old_agy_id else -1
    if old_agy_id and ls_addr and tok:
        cur_tags = list(ainfo.get("tags") or []) if ainfo is not None else list(_read_agy_annotation_pbtxt(old_agy_id).get("tags") or [])
        cleaned_tags = [tg for tg in cur_tags if tg not in ("codex-sync", "codex-detached") and not str(tg).startswith("codex:")]
        try:
            call_agy_conversation_service(
                "UpdateConversation",
                {"conversationId": old_agy_id, "annotations": {"tags": cleaned_tags or ["codex-detached"]}},
                ls_addr,
                tok,
            )
        except Exception:
            pass
    if tid:
        try:
            _gc_superseded_agy_convs(bridge_con, ls_addr, tok, force_tid=tid)
        except Exception:
            pass
        bridge_con.execute("DELETE FROM agy_mirrors WHERE codex_thread_id = ?", (tid,))
        if mr_ws:
            bridge_con.execute(
                "DELETE FROM session_bindings WHERE workspace_norm = ? AND (codex_thread_id = ? OR (? != '' AND agy_conversation_id = ?))",
                (mr_ws, tid, old_agy_id, old_agy_id),
            )
            moved_marker = json.dumps(
                {
                    "from_ws": mr_ws,
                    "old_agy_id": old_agy_id,
                    "old_steps": old_steps_cnt,
                    "detached_at": ts_det,
                },
                ensure_ascii=False,
            )
            bridge_con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('codex_moved_from_ws', ?, ?, 0, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    updated_at = excluded.updated_at
                """,
                (tid, moved_marker, ts_det),
            )
        bridge_con.execute(
            "DELETE FROM sync_watermarks WHERE target_session_id = ? AND source_session_id = '__workspace__'",
            (tid,),
        )
    if old_agy_id:
        bridge_con.execute("DELETE FROM session_bindings WHERE agy_conversation_id = ?", (old_agy_id,))
        if tid:
            bridge_con.execute(
                "DELETE FROM sync_watermarks WHERE (target_session_id = ? AND source_session_id = ?) OR (target_session_id = ? AND source_session_id = ?)",
                (tid, old_agy_id, old_agy_id, tid),
            )
            _PAIR_SYNC_SIG_CACHE.pop((_bridge_db_key(bridge_con), tid, old_agy_id), None)
        bridge_con.execute(
            "DELETE FROM source_versions WHERE source_client = 'agy_fork_base_codex_idx' AND session_id = ?",
            (old_agy_id,),
        )
        if mr_ws:
            bridge_con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('lifecycle_ignored_agy', ?, ?, 0, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    updated_at = excluded.updated_at
                """,
                (old_agy_id, mr_ws, ts_det),
            )
        _invalidate_agy_state_cache(old_agy_id, bump_ls=True)
    if mr_ws:
        db_k = _bridge_db_key(bridge_con)
        _LIFECYCLE_MEM_SIG_CACHE.pop((db_k, mr_ws), None)
        for ws_k in [k for k in list(_WS_SYNC_SIG_CACHE.keys()) if len(k) >= 4 and k[0] == db_k and k[3] == mr_ws]:
            _WS_SYNC_SIG_CACHE.pop(ws_k, None)
    bridge_con.commit()


def _sync_session_lifecycle_unlocked(
    bridge_con: sqlite3.Connection,
    cwd: str,
    ls_address: str = "",
    csrf_token: str = "",
    sync_new_codex: bool = True,
    sync_new_agy: bool = True,
    include_existing_agy: bool = False,
    seed_mode: str = "silent",
    active_agy_id: str = "",
    sweep_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ws_clean = strip_win_extended_prefix(cwd)
    ws_norm = normalize_path(ws_clean)
    project_id = resolve_agy_project_id(ws_clean)
    if not project_id:
        return {"ok": False, "skipped": True, "reason": f"No Antigravity projectId for {ws_clean}"}
    if not CODEX_STATE_DB.exists():
        return {"ok": False, "skipped": True, "reason": f"Missing {CODEX_STATE_DB}"}

    if sweep_ctx is not None and not (ls_address and ls_address.strip()):
        ls_addr, tok = sweep_ctx["ls_conn"]
        codex_rows = sweep_ctx["codex_rows"]
        codex_all = dict(sweep_ctx["codex_all"])
        agy_sum_rows, conv_parents = sweep_ctx["agy_summaries"]
        session_index_map = sweep_ctx["session_index_map"]
    else:
        ls_addr, tok = _resolve_agy_ls_conn(bridge_con, ls_address, csrf_token)
        codex_rows, _c_by_id, _ = _load_codex_threads_bundle()
        codex_all = dict(_c_by_id)
        agy_sum_rows, conv_parents = _load_agy_summaries_snapshot()
        session_index_map = _read_codex_session_index_map()

    mirror_rows = [
        dict(r)
        for r in bridge_con.execute("SELECT * FROM agy_mirrors WHERE workspace_norm = ?", (ws_norm,)).fetchall()
    ]
    mirrored_agy_set = {str(r["agy_conversation_id"]) for r in mirror_rows if r.get("agy_conversation_id")}

    baseline_row = bridge_con.execute(
        "SELECT source_marker FROM source_versions WHERE source_client = 'lifecycle_baseline' AND session_id = ?",
        (ws_norm,),
    ).fetchone()

    ws_agy_list_sig = _compute_ws_agy_listing_sig(project_id, mirrored_agy_set, agy_sum_rows)
    ws_full_sig = _compute_ws_full_lifecycle_sig(
        bridge_con,
        ws_norm,
        project_id,
        mirror_rows,
        codex_all,
        agy_sum_rows,
        session_index_map,
        ws_agy_list_sig,
    )

    db_key = _bridge_db_key(bridge_con)
    if (
        ls_addr
        and tok
        and baseline_row is not None
        and not include_existing_agy
        and sync_new_codex
        and sync_new_agy
    ):
        ws_sync_key = (db_key, ls_addr, tok, ws_norm)
        mem_sig_key = (db_key, ws_norm)
        if _WS_SYNC_SIG_CACHE.get(ws_sync_key) == ws_full_sig:
            if _LIFECYCLE_MEM_SIG_CACHE.get(mem_sig_key) != ws_full_sig:
                bridge_con.execute(
                    """
                    INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                    VALUES ('lifecycle_watch_sig', ?, ?, 0, ?)
                    ON CONFLICT(source_client, session_id) DO UPDATE SET
                        source_marker = excluded.source_marker,
                        updated_at = excluded.updated_at
                    """,
                    (ws_norm, ws_full_sig, now_ts()),
                )
                bridge_con.commit()
                _LIFECYCLE_MEM_SIG_CACHE[mem_sig_key] = ws_full_sig
            return {
                "ok": True,
                "skipped": False,
                "ls_available": True,
                "pending_ls_sync": False,
                "fast_cached": True,
                "workspace": ws_clean,
                "project_id": project_id,
                "created_count": 0,
                "renamed_count": 0,
                "archived_count": 0,
                "unarchived_count": 0,
                "deleted_count": 0,
                "actions": [],
            }

    ls_available = False
    listed_convs: list[dict[str, Any]] = []
    ls_cache_key = (ls_addr, tok, project_id)
    cached_ls_entry = _WS_LS_CONVS_CACHE.get(ls_cache_key) if (ls_addr and tok and baseline_row is not None) else None
    if cached_ls_entry is not None and cached_ls_entry[0] == ws_agy_list_sig:
        listed_convs = cached_ls_entry[1]
        ls_available = True
    elif (
        sweep_ctx is not None
        and not (ls_address and ls_address.strip())
        and sweep_ctx.get("global_ls_by_pid") is not None
        and ls_addr
        and tok
    ):
        listed_convs = list((sweep_ctx["global_ls_by_pid"] or {}).get(project_id) or [])
        ls_available = True
    elif ls_addr and tok:
        for _attempt in range(2):
            try:
                listed_convs = []
                page_token = ""
                for _ in range(10):
                    req_p: dict[str, Any] = {"projectId": project_id, "pageSize": 100, "includeArchived": True}
                    if page_token:
                        req_p["pageToken"] = page_token
                    resp_p = call_agy_conversation_service("ListConversations", req_p, ls_addr, tok, timeout=10)
                    if not isinstance(resp_p, dict):
                        raise RuntimeError("Malformed ListConversations response")
                    listed_convs.extend(resp_p.get("conversations") or [])
                    page_token = str(resp_p.get("nextPageToken") or "").strip()
                    if not page_token:
                        break
                ls_available = True
                break
            except Exception as exc:
                if _attempt == 0 and not (ls_address and ls_address.strip()):
                    new_addr, new_tok = _discover_live_agy_ls_conn(bridge_con)
                    if new_addr and new_tok and (new_addr != ls_addr or new_tok != tok):
                        ls_addr, tok = new_addr, new_tok
                        ls_cache_key = (ls_addr, tok, project_id)
                        if sweep_ctx is not None:
                            sweep_ctx["ls_conn"] = (ls_addr, tok)
                        continue
                log_err(f"Warning: ListConversations unavailable ({ls_addr}), using offline summaries fallback: {exc}")
                ls_available = False
                break

    agy_by_id: dict[str, dict[str, Any]] = {}
    agy_info_by_id: dict[str, dict[str, Any]] = {}
    tag_to_conv_id: dict[str, str] = {}
    all_mirror_owner_by_tid = {
        str(r["codex_thread_id"]): str(r["agy_conversation_id"])
        for r in bridge_con.execute("SELECT codex_thread_id, agy_conversation_id FROM agy_mirrors").fetchall()
    }
    if ls_available:
        for c in listed_convs:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            agy_by_id[cid] = c
            info = _extract_agy_conv_info(
                c,
                agy_sum_rows.get(cid),
                _read_agy_annotation_pbtxt(cid),
                conv_parents,
                mirror_owner_by_tid=all_mirror_owner_by_tid,
            )
            agy_info_by_id[cid] = info
            for tg in info["tags"]:
                if tg.startswith("codex:") and tg[6:]:
                    t_key = tg[6:]
                    cur_mapped = tag_to_conv_id.get(t_key, "")
                    owner_cid = all_mirror_owner_by_tid.get(t_key, "")
                    if not cur_mapped:
                        tag_to_conv_id[t_key] = cid
                    elif owner_cid == cid:
                        tag_to_conv_id[t_key] = cid
                    elif (
                        owner_cid != cur_mapped
                        and info.get("has_mutable_codex_tag")
                        and not (agy_info_by_id.get(cur_mapped) or {}).get("has_mutable_codex_tag")
                    ):
                        tag_to_conv_id[t_key] = cid
    else:
        for cid, sr in agy_sum_rows.items():
            if str(sr.get("project_id") or "") == project_id or cid in mirrored_agy_set:
                pb = _read_agy_annotation_pbtxt(cid)
                raw_pb_tags = [str(t) for t in (pb.get("tags") or []) if t]
                has_pb_codex = any(t.startswith("codex:") for t in raw_pb_tags)
                if "codex-detached" in raw_pb_tags and not has_pb_codex:
                    eff_pb_tags = [t for t in raw_pb_tags if t not in ("codex-sync", "codex-detached") and not t.startswith("codex:")]
                else:
                    eff_pb_tags = [t for t in raw_pb_tags if t != "codex-detached"]
                agy_info_by_id[cid] = {
                    "id": cid,
                    "title": compact_title(pb.get("title") or sr.get("title"), "", max_len=120),
                    "archived": bool(pb.get("archived", False)),
                    "tags": eff_pb_tags,
                    "has_mutable_codex_tag": has_pb_codex,
                    "fork_lineage": _read_agy_fork_lineage(cid),
                    "is_subagent": _is_agy_summary_subagent(sr, conv_parents, cid),
                    "updated_epoch": max(
                        _iso_to_epoch(str(sr.get("last_modified_time") or "")),
                        float(pb.get("mtime_epoch") or 0.0),
                    ),
                }

    ts = now_ts()
    stale_act_row = bridge_con.execute(
        "SELECT source_marker FROM source_versions WHERE source_client = 'active_agy_conv' AND session_id = ?",
        (ws_norm,),
    ).fetchone()
    if stale_act_row and stale_act_row["source_marker"]:
        act_cid_chk = str(stale_act_row["source_marker"]).strip()
        if act_cid_chk and _is_agy_side_question_conversation(act_cid_chk):
            bridge_con.execute(
                "DELETE FROM source_versions WHERE source_client = 'active_agy_conv' AND session_id = ? AND source_marker = ?",
                (ws_norm, act_cid_chk),
            )
            bridge_con.commit()
    is_shared_ws = ws_norm in discover_shared_workspaces()
    if baseline_row is None and ls_available:
        if not include_existing_agy:
            owned_agy_ids = {r["agy_conversation_id"] for r in mirror_rows}
            recent_active_row = bridge_con.execute(
                "SELECT source_marker, updated_at FROM source_versions "
                "WHERE source_client = 'active_agy_conv' AND session_id = ?",
                (ws_norm,),
            ).fetchone()
            recent_active_cid = (
                str(recent_active_row["source_marker"] or "").strip()
                if recent_active_row and (ts - int(recent_active_row["updated_at"] or 0)) <= 300
                else ""
            )
            recent_ledger_cids = {
                str(r["session_id"])
                for r in bridge_con.execute(
                    "SELECT DISTINCT session_id FROM conversation_turn_ledger "
                    "WHERE source_client = 'antigravity' AND workspace_norm = ? AND created_at >= ?",
                    (ws_norm, ts - 300),
                ).fetchall()
            }
            protect_cids = {c for c in ((active_agy_id or "").strip(), recent_active_cid) if c} | recent_ledger_cids
            for cid, info in agy_info_by_id.items():
                has_codex_tag = any(tg.startswith("codex:") for tg in info["tags"])
                is_recent_new = float(info.get("updated_epoch") or 0.0) >= float(ts - 180)
                if (
                    cid not in owned_agy_ids
                    and not has_codex_tag
                    and cid not in protect_cids
                    and not is_recent_new
                ):
                    # v3.9.8 Symmetric Initial Pairing: when W is a shared workspace (established in both clients),
                    # pre-existing valid top-level non-archived Antigravity sessions (>= 1 completed Q&A turn)
                    # are NOT ignored — Phase C pairs and syncs them to ChatGPT 1:1!
                    if is_shared_ws and not info["archived"] and not info["is_subagent"]:
                        if _agy_conv_has_completed_turn(bridge_con, cid, ws_clean):
                            continue
                    bridge_con.execute(
                        """
                        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                        VALUES ('lifecycle_ignored_agy', ?, ?, 0, ?)
                        ON CONFLICT(source_client, session_id) DO NOTHING
                        """,
                        (cid, ws_norm, ts),
                    )
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('lifecycle_baseline', ?, 'initialized', ?, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                total_turns = excluded.total_turns,
                updated_at = excluded.updated_at
            """,
            (ws_norm, len(agy_by_id), ts),
        )
        bridge_con.commit()

    ignored_agy_ids = {
        str(r["session_id"])
        for r in bridge_con.execute(
            "SELECT session_id FROM source_versions WHERE source_client = 'lifecycle_ignored_agy' AND source_marker = ?",
            (ws_norm,),
        ).fetchall()
    }

    actions: list[dict[str, Any]] = []
    created_count = 0
    renamed_count = 0
    archived_count = 0
    unarchived_count = 0
    deleted_count = 0
    pending_ls_sync = False

    norm_seed = "handoff" if str(seed_mode or "silent").strip().lower() == "handoff" else "silent"

    # Phase A: Reconcile existing 1:1 mirrored pairs (delete, archive/unarchive, rename, per-pair fast-skip turn sync)
    for mr in mirror_rows:
        tid = str(mr["codex_thread_id"])
        agy_id = str(mr["agy_conversation_id"])
        prev_state = str(mr.get("lifecycle_state") or "active")
        crow = codex_all.get(tid)
        ainfo = agy_info_by_id.get(agy_id)

        # Fallback: recover renamed/retagged conversation by codex:<tid> tag if present
        if ls_available and ainfo is None and tid in tag_to_conv_id:
            recovered_cid = tag_to_conv_id[tid]
            if recovered_cid != agy_id:
                agy_id = recovered_cid
                ainfo = agy_info_by_id.get(agy_id)
                bridge_con.execute(
                    "UPDATE agy_mirrors SET agy_conversation_id = ?, updated_at = ? WHERE codex_thread_id = ?",
                    (agy_id, ts, tid),
                )
                bridge_con.commit()

        # Deletions (only delete/infer deletions against LS when LS is reachable)
        if crow is None and ainfo is None:
            if ls_available:
                _gc_superseded_agy_convs(bridge_con, ls_addr, tok, force_tid=tid, force_new_id=agy_id)
                _cleanup_mirror_db_rows(bridge_con, tid, agy_id)
                for sfx in ("", "-wal", "-shm"):
                    try:
                        (AGY_CONVERSATIONS_DIR / f"{agy_id}.db{sfx}").unlink(missing_ok=True)
                    except OSError:
                        pass
                _invalidate_agy_state_cache(agy_id)
                bridge_con.commit()
                deleted_count += 1
                actions.append({"op": "cleanup_missing_both", "codex_thread_id": tid, "agy_conversation_id": agy_id})
            else:
                pending_ls_sync = True
            continue
        if crow is None and ainfo is not None:
            if ls_available:
                # Primary-client safety policy: Antigravity is primary, ChatGPT is secondary.
                # Deleting a session in ChatGPT MUST NEVER delete or archive the primary Antigravity session!
                cleaned_tags = [tg for tg in (ainfo.get("tags") or []) if tg not in ("codex-sync", "codex-detached") and not str(tg).startswith("codex:")]
                try:
                    call_agy_conversation_service(
                        "UpdateConversation",
                        {"conversationId": agy_id, "annotations": {"tags": cleaned_tags or ["codex-detached"]}},
                        ls_addr,
                        tok,
                    )
                except Exception:
                    pass
                _gc_superseded_agy_convs(bridge_con, ls_addr, tok, force_tid=tid)
                _cleanup_mirror_db_rows(bridge_con, tid, agy_id)
                bridge_con.execute(
                    """
                    INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                    VALUES ('lifecycle_ignored_agy', ?, ?, 0, ?)
                    ON CONFLICT(source_client, session_id) DO UPDATE SET
                        source_marker = excluded.source_marker,
                        updated_at = excluded.updated_at
                    """,
                    (agy_id, ws_norm, ts),
                )
                ignored_agy_ids.add(agy_id)
                _invalidate_agy_state_cache(agy_id, bump_ls=True)
                bridge_con.commit()
                actions.append({"op": "codex_deleted_detached_primary_kept", "codex_thread_id": tid, "agy_conversation_id": agy_id})
            else:
                pending_ls_sync = True
            continue
        if crow is not None and ainfo is None:
            if ls_available:
                codex_delete_thread(tid)
                codex_all.pop(tid, None)
                _gc_superseded_agy_convs(bridge_con, ls_addr, tok, force_tid=tid, force_new_id=agy_id)
                _cleanup_mirror_db_rows(bridge_con, tid, agy_id)
                for sfx in ("", "-wal", "-shm"):
                    try:
                        (AGY_CONVERSATIONS_DIR / f"{agy_id}.db{sfx}").unlink(missing_ok=True)
                    except OSError:
                        pass
                _invalidate_agy_state_cache(agy_id)
                bridge_con.commit()
                deleted_count += 1
                actions.append({"op": "agy_deleted_to_codex", "codex_thread_id": tid, "agy_conversation_id": agy_id})
            else:
                pending_ls_sync = True
            continue

        assert crow is not None and ainfo is not None
        c_arch = bool(crow.get("archived"))
        a_arch = bool(ainfo["archived"])
        if not c_arch and not _codex_thread_belongs_to_agy_ws(crow, ws_clean, codex_rows):
            if ls_available:
                _detach_agy_mirror_for_moved_or_removed_codex(
                    bridge_con, mr, ls_addr=ls_addr, tok=tok, flush_agy_turns=True, ainfo=ainfo
                )
                ignored_agy_ids.add(agy_id)
                actions.append(
                    {
                        "op": "codex_moved_out_detached_primary_kept",
                        "codex_thread_id": tid,
                        "agy_conversation_id": agy_id,
                        "to_cwd": strip_win_extended_prefix(str(crow.get("cwd") or "")),
                    }
                )
            else:
                pending_ls_sync = True
            continue
        new_state = prev_state

        # Archive / unarchive state matrix (Antigravity-Primary: only Antigravity -> Codex propagates archive/unarchive;
        # archiving/unarchiving in secondary ChatGPT never alters Antigravity's primary session state!)
        if ls_available:
            if prev_state == "archived":
                if not a_arch:
                    if c_arch:
                        codex_unarchive_thread(tid)
                        c_arch = False
                    new_state = "active"
                    unarchived_count += 1
                    actions.append({"op": "agy_unarchived_to_codex", "codex_thread_id": tid, "agy_conversation_id": agy_id})
            else:
                if a_arch:
                    if not c_arch:
                        codex_archive_thread(tid)
                        c_arch = True
                    new_state = "archived"
                    archived_count += 1
                    actions.append({"op": "agy_archived_to_codex", "codex_thread_id": tid, "agy_conversation_id": agy_id})

        # Rename reconciliation
        cur_c_title = compact_title(
            crow.get("name") or crow.get("title"),
            crow.get("first_user_message") or crow.get("preview") or "",
            max_len=120,
        )
        cur_a_title = ainfo["title"]
        prev_c_title = str(mr.get("last_synced_codex_title") or mr.get("title") or "").strip()
        prev_a_title = str(mr.get("last_synced_agy_title") or mr.get("title") or "").strip()

        c_changed = cur_c_title != prev_c_title and not _is_placeholder_title(cur_c_title)
        a_changed = cur_a_title != prev_a_title and not _is_placeholder_title(cur_a_title)

        synced_c = prev_c_title
        synced_a = prev_a_title
        eff_title = str(mr.get("title") or cur_c_title)

        if c_changed and a_changed and cur_c_title != cur_a_title:
            idx_entry = session_index_map.get(tid) or {}
            idx_title = compact_title(idx_entry.get("thread_name"), "", max_len=120) if idx_entry.get("thread_name") else ""
            if idx_title == cur_c_title and float(idx_entry.get("updated_epoch") or 0.0) > 0.0:
                c_epoch = float(idx_entry["updated_epoch"])
            else:
                c_epoch = float(crow.get("updated_at") or 0.0)
            a_epoch = float(ainfo.get("updated_epoch") or 0.0)
            if c_epoch >= a_epoch:
                a_changed = False
            else:
                c_changed = False

        if c_changed and cur_c_title != cur_a_title:
            if ls_available:
                call_agy_conversation_service(
                    "UpdateConversation",
                    {"conversationId": agy_id, "annotations": {"title": cur_c_title}},
                    ls_addr,
                    tok,
                )
                synced_c = cur_c_title
                synced_a = cur_c_title
                eff_title = cur_c_title
                renamed_count += 1
                actions.append({"op": "codex_renamed_to_agy", "codex_thread_id": tid, "agy_conversation_id": agy_id, "title": cur_c_title})
            else:
                pending_ls_sync = True
        elif a_changed and cur_a_title != cur_c_title:
            codex_rename_thread(tid, cur_a_title)
            synced_c = cur_a_title
            synced_a = cur_a_title
            eff_title = cur_a_title
            renamed_count += 1
            actions.append({"op": "agy_renamed_to_codex", "codex_thread_id": tid, "agy_conversation_id": agy_id, "title": cur_a_title})
        elif c_changed and a_changed and cur_c_title == cur_a_title:
            synced_c = cur_c_title
            synced_a = cur_a_title
            eff_title = cur_c_title

        if (
            new_state != prev_state
            or synced_c != prev_c_title
            or synced_a != prev_a_title
            or eff_title != mr.get("title")
        ):
            bridge_con.execute(
                """
                UPDATE agy_mirrors
                SET title = ?, last_synced_codex_title = ?, last_synced_agy_title = ?,
                    lifecycle_state = ?, updated_at = ?
                WHERE codex_thread_id = ?
                """,
                (eff_title, synced_c, synced_a, new_state, ts, tid),
            )
            upsert_binding(
                bridge_con,
                workspace=ws_clean,
                codex_thread_id=tid,
                agy_conversation_id=agy_id,
                title=eff_title,
                update_workspace_default=False,
            )
            bridge_con.commit()
        if new_state == "active":
            pair_cache_key = (db_key, tid, agy_id)
            pre_pair_sig = _compute_pair_turn_sync_sig(
                bridge_con, tid, agy_id, crow, ainfo, agy_sum_rows.get(agy_id)
            )
            if pre_pair_sig is not None and _PAIR_SYNC_SIG_CACHE.get(pair_cache_key) == pre_pair_sig:
                pass
            else:
                r_a2c: dict[str, Any] = {"ok": True}
                r_c2a: dict[str, Any] = {"ok": True}
                pair_exc = False
                try:
                    ingest_codex_thread_turns(bridge_con, tid, ws_clean, export_transcript=False)
                except Exception as exc:
                    log_err(f"Warning: Phase A pre-ingest failed for {tid}: {exc}")
                rev_pending_row = bridge_con.execute(
                    "SELECT total_turns FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?",
                    (tid,),
                ).fetchone()
                codex_rev_pending = bool(rev_pending_row and int(rev_pending_row["total_turns"] or 0) > 0)
                if codex_rev_pending:
                    try:
                        r_c2a = sync_codex_turns_to_agy_conversation(
                            bridge_con, ws_clean, tid, agy_id, ls_addr=ls_addr, csrf_token=tok, project_id=project_id
                        )
                    except Exception as exc:
                        pair_exc = True
                        log_err(f"Warning: Phase A sync_codex_turns_to_agy_conversation failed for {tid}: {exc}")
                    try:
                        r_a2c = sync_agy_turns_to_codex_rollout(
                            bridge_con, ws_clean, tid, agy_id, ls_addr=ls_addr, csrf_token=tok
                        )
                    except Exception as exc:
                        pair_exc = True
                        log_err(f"Warning: Phase A sync_agy_turns_to_codex_rollout failed for {tid}: {exc}")
                else:
                    try:
                        r_a2c = sync_agy_turns_to_codex_rollout(
                            bridge_con, ws_clean, tid, agy_id, ls_addr=ls_addr, csrf_token=tok
                        )
                    except Exception as exc:
                        pair_exc = True
                        log_err(f"Warning: Phase A sync_agy_turns_to_codex_rollout failed for {tid}: {exc}")
                    try:
                        r_c2a = sync_codex_turns_to_agy_conversation(
                            bridge_con, ws_clean, tid, agy_id, ls_addr=ls_addr, csrf_token=tok, project_id=project_id
                        )
                    except Exception as exc:
                        pair_exc = True
                        log_err(f"Warning: Phase A sync_codex_turns_to_agy_conversation failed for {tid}: {exc}")
                if (
                    not pair_exc
                    and r_a2c.get("ok", True) is not False
                    and not r_c2a.get("deferred_busy")
                ):
                    post_sum_rows, _ = _load_agy_summaries_snapshot()
                    post_codex_rows = _load_codex_threads_snapshot()
                    post_crow = next((d for d in post_codex_rows if str(d.get("id")) == tid), crow)
                    post_pair_sig = _compute_pair_turn_sync_sig(
                        bridge_con, tid, agy_id, post_crow, ainfo, post_sum_rows.get(agy_id)
                    )
                    if post_pair_sig is not None:
                        _PAIR_SYNC_SIG_CACHE[pair_cache_key] = post_pair_sig
                else:
                    pending_ls_sync = True

    # Refresh remaining mirrors map after Phase A
    owned_tids = {
        str(r["codex_thread_id"])
        for r in bridge_con.execute("SELECT codex_thread_id FROM agy_mirrors").fetchall()
    }
    owned_agy_ids = {
        str(r["agy_conversation_id"])
        for r in bridge_con.execute("SELECT agy_conversation_id FROM agy_mirrors").fetchall()
    }

    # Phase B: New valid active Codex session -> silent idle Antigravity mirror
    if sync_new_codex and ls_available:
        active_codex_rows = _load_codex_threads_snapshot() if deleted_count > 0 else codex_rows
        codex_active = list_codex_threads_data(
            cwd=ws_clean,
            include_archived=False,
            include_subagents=False,
            source_filter="interactive",
            match_mode="subtree",
            limit=200,
            preloaded_rows=active_codex_rows,
        )
        fork_child_ids = {
            str(r["session_id"])
            for r in bridge_con.execute(
                "SELECT session_id FROM source_versions WHERE source_client = 'codex_fork_child'"
            ).fetchall()
        }
        foreign_mirror_by_tid = {
            str(r["codex_thread_id"]): dict(r)
            for r in bridge_con.execute("SELECT * FROM agy_mirrors WHERE workspace_norm != ?", (ws_norm,)).fetchall()
        }
        for t in codex_active["threads"]:
            tid = t["id"]
            if tid in fork_child_ids:
                continue
            moved_from_ws = ""
            moved_old_agy_id = ""
            moved_old_steps = -1
            if tid in foreign_mirror_by_tid:
                f_mr = foreign_mirror_by_tid.pop(tid)
                moved_from_ws = normalize_path(str(f_mr.get("workspace_norm") or ""))
                moved_old_agy_id = str(f_mr.get("agy_conversation_id") or "").strip()
                _detach_agy_mirror_for_moved_or_removed_codex(
                    bridge_con, f_mr, ls_addr=ls_addr, tok=tok, flush_agy_turns=True
                )
                moved_old_steps = _count_agy_conv_db_steps(moved_old_agy_id) if moved_old_agy_id else -1
                owned_tids.discard(tid)
                if moved_old_agy_id:
                    owned_agy_ids.discard(moved_old_agy_id)
                    if tag_to_conv_id.get(tid) == moved_old_agy_id:
                        tag_to_conv_id.pop(tid, None)
            if tid in owned_tids:
                continue
            if not moved_from_ws:
                m_sv = bridge_con.execute(
                    "SELECT source_marker FROM source_versions WHERE source_client = 'codex_moved_from_ws' AND session_id = ?",
                    (tid,),
                ).fetchone()
                if m_sv and m_sv["source_marker"]:
                    p_ws, p_old_cid, p_old_steps = _parse_moved_from_ws_marker(str(m_sv["source_marker"]))
                    if p_ws:
                        moved_from_ws = p_ws
                        moved_old_agy_id = p_old_cid
                        moved_old_steps = p_old_steps
                        if moved_old_agy_id and tag_to_conv_id.get(tid) == moved_old_agy_id:
                            tag_to_conv_id.pop(tid, None)
            idx_t_name = str((session_index_map.get(tid) or {}).get("thread_name") or "").strip()
            raw_t_title = t["title"]
            if _is_placeholder_title(raw_t_title) and not _is_placeholder_title(idx_t_name):
                raw_t_title = compact_title(idx_t_name, "", max_len=120)
            has_content = not _is_placeholder_title(raw_t_title) or bool((t.get("preview") or "").strip())
            l_row = bridge_con.execute(
                "SELECT user_text FROM conversation_turn_ledger "
                "WHERE source_client = 'codex' AND session_id = ? "
                "AND (is_handoff_seed = 0 OR turn_key LIKE '%agy_mirror_%') "
                "ORDER BY turn_index ASC LIMIT 1",
                (tid,),
            ).fetchone()
            ledger_first_user = str(l_row["user_text"] or "") if l_row else ""
            if not has_content or _is_placeholder_title(raw_t_title):
                if ledger_first_user.strip():
                    has_content = True
                else:
                    detail_probe = read_codex_thread_data(tid, last_n_turns=1, include_commands=False, bridge_con=bridge_con)
                    if int(detail_probe.get("total_turns_count") or 0) == 0 and not has_content:
                        if ts - int(t.get("updated_at_epoch") or 0) < 180:
                            pending_ls_sync = True
                        continue
                    up_list = detail_probe.get("user_prompts") or []
                    if up_list:
                        ledger_first_user = str(up_list[0] or "")
                        if ledger_first_user.strip():
                            has_content = True
            if not has_content:
                continue
            title = raw_t_title
            if _is_placeholder_title(title) and ledger_first_user.strip():
                title = compact_title(ledger_first_user, "", max_len=120)
            tag_key = f"codex:{tid}"
            cand_cid = tag_to_conv_id.get(tid, "")
            if cand_cid and cand_cid not in owned_agy_ids and not (agy_info_by_id.get(cand_cid) or {}).get("archived"):
                new_cid = cand_cid
                call_agy_conversation_service(
                    "UpdateConversation",
                    {"conversationId": new_cid, "annotations": {"title": title, "tags": ["codex-sync", tag_key]}},
                    ls_addr,
                    tok,
                )
            else:
                try:
                    ingest_codex_thread_turns(bridge_con, tid, ws_clean, force=True, export_transcript=False)
                except Exception as exc:
                    log_err(f"Warning: Phase B pre-create ingest_codex_thread_turns failed for {tid}: {exc}")
                ui_turn_rows = bridge_con.execute(
                    "SELECT turn_key, is_handoff_seed FROM conversation_turn_ledger "
                    "WHERE source_client = 'codex' AND session_id = ? "
                    "AND TRIM(user_text) != '' AND TRIM(assistant_text) != ''",
                    (tid,),
                ).fetchall()
                has_codex_ui_turns = any(
                    not (int(r["is_handoff_seed"] or 0) != 0 and "agy_mirror_" not in str(r["turn_key"] or ""))
                    for r in ui_turn_rows
                )
                if not has_codex_ui_turns and (
                    _is_codex_thread_turn_active_anywhere(tid, bridge_con) or is_codex_thread_writer_locked(tid)
                ):
                    pending_ls_sync = True
                    continue
                loaded_disk_first = False
                new_cid = ""
                if norm_seed == "silent" and has_codex_ui_turns:
                    cand_uuid = str(uuid.uuid4())
                    try:
                        mat = sync_codex_turns_to_agy_conversation(
                            bridge_con,
                            ws_clean,
                            tid,
                            agy_conversation_id=cand_uuid,
                            ls_addr=ls_addr,
                            csrf_token=tok,
                            project_id=project_id,
                            load_if_unloaded=True,
                            preferred_title=title,
                        )
                        if mat.get("ok") and int(mat.get("written") or 0) > 0:
                            call_agy_conversation_service(
                                "UpdateConversation",
                                {"conversationId": cand_uuid, "annotations": {"title": title, "tags": ["codex-sync", tag_key]}},
                                ls_addr,
                                tok,
                            )
                            new_cid = cand_uuid
                            loaded_disk_first = True
                    except Exception as exc:
                        log_err(f"Warning: Phase B disk-first mirror creation failed for {tid}, falling back to CreateConversation: {exc}")
                        for _sfx_cand in ("", "-wal", "-shm"):
                            try:
                                (AGY_CONVERSATIONS_DIR / f"{cand_uuid}.db{_sfx_cand}").unlink(missing_ok=True)
                            except OSError:
                                pass
                        try:
                            (AGY_ANNOTATIONS_DIR / f"{cand_uuid}.pbtxt").unlink(missing_ok=True)
                        except OSError:
                            pass
                        shutil.rmtree(AGY_BRAIN_DIR / cand_uuid, ignore_errors=True)
                        if AGY_SUMMARIES_DB.exists():
                            try:
                                _cs_cand = sqlite3.connect(str(AGY_SUMMARIES_DB), timeout=5.0)
                                try:
                                    _cs_cand.execute("PRAGMA busy_timeout=5000")
                                    _cs_cand.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (cand_uuid,))
                                    _cs_cand.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (cand_uuid,))
                                    _cs_cand.commit()
                                finally:
                                    _cs_cand.close()
                                _delete_agy_proto_pb_entry(AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb", cand_uuid)
                            except Exception:
                                pass
                if not loaded_disk_first:
                    created = call_agy_conversation_service(
                        "CreateConversation",
                        {
                            "projectId": project_id,
                            "title": title,
                            "tags": ["codex-sync", tag_key],
                        },
                        ls_addr,
                        tok,
                    )
                    new_cid = str((created.get("conversation") or {}).get("id") or "").strip()
                    if not new_cid:
                        continue
                    call_agy_conversation_service(
                        "UpdateConversation",
                        {"conversationId": new_cid, "annotations": {"title": title, "tags": ["codex-sync", tag_key]}},
                        ls_addr,
                        tok,
                    )
                agy_info_by_id[new_cid] = {
                    "id": new_cid,
                    "title": title,
                    "archived": False,
                    "tags": ["codex-sync", tag_key],
                    "has_mutable_codex_tag": True,
                    "fork_lineage": None,
                    "is_subagent": False,
                    "updated_epoch": float(ts),
                }
            bridge_con.execute(
                """
                INSERT INTO agy_mirrors (
                    codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id,
                    title, synced_source_updated_at, created_at, updated_at,
                    seed_mode, last_synced_codex_title, last_synced_agy_title, lifecycle_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
                ON CONFLICT(codex_thread_id) DO UPDATE SET
                    workspace_norm = excluded.workspace_norm,
                    agy_project_id = excluded.agy_project_id,
                    agy_conversation_id = excluded.agy_conversation_id,
                    title = excluded.title,
                    seed_mode = excluded.seed_mode,
                    last_synced_codex_title = excluded.last_synced_codex_title,
                    last_synced_agy_title = excluded.last_synced_agy_title,
                    lifecycle_state = 'active',
                    updated_at = excluded.updated_at
                """,
                (tid, ws_norm, project_id, new_cid, title, ts, ts, ts, norm_seed, title, title),
            )
            bridge_con.execute(
                "DELETE FROM source_versions WHERE source_client = 'codex_moved_from_ws' AND session_id = ?",
                (tid,),
            )
            upsert_binding(
                bridge_con,
                workspace=ws_clean,
                codex_thread_id=tid,
                agy_conversation_id=new_cid,
                title=title,
                notes=f"Auto-created Antigravity silent mirror ({norm_seed})",
                update_workspace_default=False,
            )
            bridge_con.commit()
            try:
                sync_codex_turns_to_agy_conversation(
                    bridge_con, ws_clean, tid, new_cid, ls_addr=ls_addr, csrf_token=tok, project_id=project_id
                )
            except Exception as exc:
                log_err(f"Warning: Phase B sync_codex_turns_to_agy_conversation failed for {tid}: {exc}")
            owned_tids.add(tid)
            owned_agy_ids.add(new_cid)
            created_count += 1
            deleted_old_cid = ""
            if moved_old_agy_id and moved_old_agy_id != new_cid:
                cur_old_steps = _count_agy_conv_db_steps(moved_old_agy_id)
                old_diverged = moved_old_steps >= 0 and cur_old_steps > moved_old_steps
                if not old_diverged and _delete_agy_conversation_completely(
                    bridge_con,
                    moved_old_agy_id,
                    old_ws_norm=moved_from_ws,
                    ls_addr=ls_addr,
                    tok=tok,
                    sweep_ctx=sweep_ctx,
                ):
                    deleted_old_cid = moved_old_agy_id
                    ignored_agy_ids.discard(moved_old_agy_id)
                    agy_by_id.pop(moved_old_agy_id, None)
                    agy_info_by_id.pop(moved_old_agy_id, None)
                    deleted_count += 1
            if moved_from_ws:
                actions.append(
                    {
                        "op": "codex_moved_in_to_agy",
                        "codex_thread_id": tid,
                        "from_workspace": moved_from_ws,
                        "agy_conversation_id": new_cid,
                        "deleted_old_agy_conversation_id": deleted_old_cid,
                        "title": title,
                    }
                )
            else:
                actions.append({"op": "codex_created_to_agy", "codex_thread_id": tid, "agy_conversation_id": new_cid, "title": title})

    # Phase C: New non-mirror Antigravity conversation -> create 1:1 Codex thread
    if sync_new_agy and ls_available:
        for cid, info in agy_info_by_id.items():
            if cid in owned_agy_ids or cid in ignored_agy_ids or info["archived"] or info["is_subagent"]:
                continue
            codex_tags = [tg[6:] for tg in info["tags"] if tg.startswith("codex:") and tg[6:]]
            if any(ctid in codex_all for ctid in codex_tags):
                continue

            cur_a_title = info["title"]
            if info.get("is_running") and "codex-sync" not in info["tags"]:
                pending_ls_sync = True
                continue
            ingest_agy_transcript_turns(bridge_con, cid, ws_clean)
            first_row = bridge_con.execute(
                "SELECT user_text FROM conversation_turn_ledger "
                "WHERE source_client = 'antigravity' AND session_id = ? AND is_handoff_seed = 0 "
                "AND TRIM(assistant_text) != '' "
                "ORDER BY turn_index ASC LIMIT 1",
                (cid,),
            ).fetchone()
            first_u_txt = str(first_row["user_text"] or "") if first_row else ""
            existing_bind = bridge_con.execute(
                "SELECT codex_thread_id FROM session_bindings WHERE workspace_norm = ? AND agy_conversation_id = ?",
                (ws_norm, cid),
            ).fetchone()
            existing_tid = str(existing_bind["codex_thread_id"] or "") if existing_bind else ""
            created_fresh_codex = False
            forked_from_codex_tid = ""
            fork_matched_agy_k = 0
            fork_matched_codex_idx = 0
            if existing_tid and existing_tid in codex_all and existing_tid not in owned_tids:
                new_tid = existing_tid
                crow_b = codex_all[new_tid]
                used_c_title = compact_title(
                    crow_b.get("name") or crow_b.get("title"),
                    crow_b.get("first_user_message") or crow_b.get("preview") or "",
                    max_len=120,
                )
            else:
                is_older_preexisting = (ts - float(info.get("updated_epoch") or 0.0)) >= 180
                if not first_u_txt.strip() and "codex-sync" not in info["tags"] and (
                    _is_placeholder_title(cur_a_title) or is_older_preexisting
                ):
                    if not is_older_preexisting and (ts - float(info.get("updated_epoch") or 0.0)) < 300:
                        pending_ls_sync = True
                    continue
                create_title = (
                    compact_title(first_u_txt, "", max_len=80)
                    if (_is_placeholder_title(cur_a_title) and first_u_txt.strip())
                    else cur_a_title
                )
                fork_lin = info.get("fork_lineage") or _read_agy_fork_lineage(cid)
                parent_codex_tid = ""
                if isinstance(fork_lin, dict) and fork_lin.get("parent_cid"):
                    pm_row = bridge_con.execute(
                        "SELECT codex_thread_id FROM agy_mirrors WHERE agy_conversation_id = ? LIMIT 1",
                        (str(fork_lin["parent_cid"]),),
                    ).fetchone()
                    if pm_row and pm_row["codex_thread_id"]:
                        cand_ptid = str(pm_row["codex_thread_id"])
                        if cand_ptid in codex_all and not bool(codex_all[cand_ptid].get("archived")):
                            parent_codex_tid = cand_ptid
                created_c: dict[str, Any] = {}
                if parent_codex_tid and isinstance(fork_lin, dict):
                    try:
                        p_fork_step = int(fork_lin.get("parent_fork_step_index") if fork_lin.get("parent_fork_step_index") is not None else -1)
                        pre_fork_turns = (
                            _extract_turns_from_agy_db_steps(cid, max_step_exclusive=p_fork_step + 1)
                            if p_fork_step >= 0
                            else []
                        )
                        k_prefork = len(pre_fork_turns)
                        turn_k_id = ""
                        matched_agy_k = 0
                        matched_p_idx = 0
                        if k_prefork > 0:
                            p_detail = read_codex_thread_data(
                                parent_codex_tid, last_n_turns=0, include_commands=False, bridge_con=bridge_con
                            )
                            p_turns = p_detail.get("turns") or []
                            if p_turns:
                                found_match = False
                                for idx_pf in range(k_prefork - 1, -1, -1):
                                    pf_t = pre_fork_turns[idx_pf]
                                    pf_eid = str(pf_t.get("exec_id") or "")
                                    pf_u = " ".join(str(pf_t.get("user_text") or "").split())
                                    for p_pos in range(len(p_turns) - 1, -1, -1):
                                        pt = p_turns[p_pos]
                                        pt_id = str(pt.get("turn_id") or "")
                                        pt_u_raw = str(pt.get("user_text") or "").strip()
                                        if not pt_u_raw:
                                            pt_u_raw = "\n\n".join(
                                                str(e)[6:].strip()
                                                for e in (pt.get("entries") or [])
                                                if str(e).startswith("USER: ")
                                            )
                                        pt_u = " ".join(pt_u_raw.split())
                                        if (
                                            pf_eid.startswith("codex_mirror_")
                                            and pt_id
                                            and pf_eid.lower().endswith("_" + pt_id[:8].lower())
                                        ) or (pf_u and pt_u == pf_u):
                                            turn_k_id = pt_id
                                            matched_agy_k = idx_pf + 1
                                            matched_p_idx = p_pos + 1
                                            found_match = True
                                            break
                                    if found_match:
                                        break
                                if not found_match:
                                    pos_use = min(k_prefork, len(p_turns))
                                    turn_k_id = str(p_turns[pos_use - 1].get("turn_id") or "")
                                    matched_agy_k = pos_use
                                    matched_p_idx = pos_use
                        if k_prefork == 0 or turn_k_id:
                            created_c = codex_fork_persistent_thread(
                                ws_clean,
                                parent_codex_tid,
                                last_turn_id=turn_k_id,
                                exclude_turns=(matched_agy_k == 0),
                                title=create_title,
                                first_user_message=first_u_txt,
                                notify_desktop=False,
                            )
                            forked_from_codex_tid = parent_codex_tid
                            fork_matched_agy_k = matched_agy_k
                            fork_matched_codex_idx = matched_p_idx
                    except Exception as exc:
                        log_err(f"Warning: Phase C codex_fork_persistent_thread failed from {parent_codex_tid}, falling back to codex_create_thread: {exc}")
                        created_c = {}
                        forked_from_codex_tid = ""
                        fork_matched_agy_k = 0
                        fork_matched_codex_idx = 0
                if not created_c:
                    created_c = codex_create_thread(
                        ws_clean,
                        title=create_title,
                        first_user_message=first_u_txt,
                        notify_desktop=False,
                    )
                new_tid = created_c["thread_id"]
                used_c_title = created_c["title"]
                created_fresh_codex = True

            new_tags = list(dict.fromkeys([tg for tg in info["tags"] if tg != "codex-detached" and not tg.startswith("codex:")] + ["codex-sync", f"codex:{new_tid}"]))
            call_agy_conversation_service(
                "UpdateConversation",
                {"conversationId": cid, "annotations": {"tags": new_tags}},
                ls_addr,
                tok,
            )
            eff_t = cur_a_title if not _is_placeholder_title(cur_a_title) else used_c_title
            bridge_con.execute(
                """
                INSERT INTO agy_mirrors (
                    codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id,
                    title, synced_source_updated_at, created_at, updated_at,
                    seed_mode, last_synced_codex_title, last_synced_agy_title, lifecycle_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'silent', ?, ?, 'active')
                """,
                (new_tid, ws_norm, project_id, cid, eff_t, ts, ts, ts, used_c_title, cur_a_title),
            )
            upsert_binding(
                bridge_con,
                workspace=ws_clean,
                codex_thread_id=new_tid,
                agy_conversation_id=cid,
                title=eff_t,
                notes="Auto-created Codex thread from Antigravity session",
                update_workspace_default=False,
            )
            if forked_from_codex_tid:
                try:
                    c_fork_ing = ingest_codex_thread_turns(bridge_con, new_tid, ws_clean, force=True, export_transcript=False)
                    c_fork_top = int(c_fork_ing.get("total_turns") or fork_matched_codex_idx)
                    c_fork_hash = str(c_fork_ing.get("last_turn_hash") or "")
                except Exception:
                    c_fork_top = fork_matched_codex_idx
                    c_fork_hash = ""
                if fork_matched_agy_k > 0:
                    a_k_row = bridge_con.execute(
                        "SELECT content_hash FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? AND turn_index = ?",
                        (cid, fork_matched_agy_k),
                    ).fetchone()
                    a_k_hash = str(a_k_row["content_hash"] or "") if a_k_row else ""
                    _set_watermark(bridge_con, "codex", new_tid, "antigravity", cid, fork_matched_agy_k, ts, a_k_hash)
                if c_fork_top > 0:
                    _set_watermark(bridge_con, "antigravity", cid, "codex", new_tid, c_fork_top, ts, c_fork_hash)
                    bridge_con.execute(
                        """
                        INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                        VALUES ('agy_fork_base_codex_idx', ?, ?, ?, ?)
                        ON CONFLICT(source_client, session_id) DO UPDATE SET
                            source_marker = excluded.source_marker,
                            total_turns = excluded.total_turns,
                            updated_at = excluded.updated_at
                        """,
                        (cid, new_tid, c_fork_top, ts),
                    )
            bridge_con.commit()
            try:
                sync_agy_turns_to_codex_rollout(
                    bridge_con,
                    ws_clean,
                    new_tid,
                    cid,
                    notify_desktop=not created_fresh_codex,
                    ls_addr=ls_addr,
                    csrf_token=tok,
                )
            except Exception as exc:
                log_err(f"Warning: Phase C sync_agy_turns_to_codex_rollout failed for {new_tid}: {exc}")
            if created_fresh_codex:
                _sync_codex_desktop_catalog_db(new_tid, action="upsert")
                _notify_codex_desktop_ipc(new_tid, event="created", cwd=ws_clean)
            owned_tids.add(new_tid)
            owned_agy_ids.add(cid)
            created_count += 1
            actions.append({"op": "agy_created_to_codex", "agy_conversation_id": cid, "codex_thread_id": new_tid, "title": eff_t})

    if actions:
        record_event(
            bridge_con,
            workspace=ws_clean,
            source_client=CLIENT_MODE,
            event_type="lifecycle_sync",
            summary=(
                f"Lifecycle sync ({len(actions)} ops): created={created_count}, "
                f"renamed={renamed_count}, archived={archived_count}, "
                f"unarchived={unarchived_count}, deleted={deleted_count}"
            ),
        )

    if ls_available:
        try:
            _gc_superseded_agy_convs(
                bridge_con,
                ls_addr,
                tok,
                force_new_id=(active_agy_id or "").strip(),
            )
        except Exception:
            pass

    if ls_available and not pending_ls_sync:
        end_sum_rows, _ = _load_agy_summaries_snapshot()
        end_codex_rows = _load_codex_threads_snapshot()
        end_codex_all = {str(d["id"]): d for d in end_codex_rows if d.get("id")}
        end_mirror_rows = [
            dict(r)
            for r in bridge_con.execute("SELECT * FROM agy_mirrors WHERE workspace_norm = ?", (ws_norm,)).fetchall()
        ]
        end_mirrored_agy = {str(r["agy_conversation_id"]) for r in end_mirror_rows if r.get("agy_conversation_id")}
        end_list_sig = _compute_ws_agy_listing_sig(project_id, end_mirrored_agy, end_sum_rows)
        end_full_sig = _compute_ws_full_lifecycle_sig(
            bridge_con,
            ws_norm,
            project_id,
            end_mirror_rows,
            end_codex_all,
            end_sum_rows,
            _read_codex_session_index_map(),
            end_list_sig,
        )
        any_ls_running = any(
            str(((c.get("state") or {}).get("runState")) or "").strip() == "RUN_STATE_RUNNING"
            for c in listed_convs
            if isinstance(c, dict)
        )
        if not actions and not any_ls_running and ls_addr and tok:
            _WS_LS_CONVS_CACHE[(ls_addr, tok, project_id)] = (end_list_sig, listed_convs)
            if sync_new_codex and sync_new_agy and not include_existing_agy:
                _WS_SYNC_SIG_CACHE[(db_key, ls_addr, tok, ws_norm)] = end_full_sig
        if sync_new_codex and sync_new_agy and not include_existing_agy and end_full_sig:
            bridge_con.execute(
                """
                INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                VALUES ('lifecycle_watch_sig', ?, ?, 0, ?)
                ON CONFLICT(source_client, session_id) DO UPDATE SET
                    source_marker = excluded.source_marker,
                    updated_at = excluded.updated_at
                """,
                (ws_norm, end_full_sig, ts),
            )
            bridge_con.commit()
            _LIFECYCLE_MEM_SIG_CACHE[(db_key, ws_norm)] = end_full_sig

    return {
        "ok": True,
        "skipped": False,
        "ls_available": ls_available,
        "pending_ls_sync": pending_ls_sync,
        "workspace": ws_clean,
        "project_id": project_id,
        "created_count": created_count,
        "renamed_count": renamed_count,
        "archived_count": archived_count,
        "unarchived_count": unarchived_count,
        "deleted_count": deleted_count,
        "actions": actions,
    }


def maybe_sync_session_lifecycle(
    bridge_con: sqlite3.Connection,
    cwd: str,
    min_interval_s: int = 1,
    force: bool = False,
    lock_timeout_s: float = 10.0,
    auto_init: bool = False,
    active_agy_id: str = "",
    sweep_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run mtime-gated bidirectional lifecycle sync on shared/mirrored workspaces (<0.3ms when unchanged)."""
    ws_clean = strip_win_extended_prefix(cwd)
    ws_norm = normalize_path(ws_clean)
    if not ws_norm:
        return {"ok": False, "skipped": True, "reason": "empty workspace"}

    has_mirror = (
        bridge_con.execute(
            "SELECT 1 FROM agy_mirrors WHERE workspace_norm = ? LIMIT 1",
            (ws_norm,),
        ).fetchone()
        is not None
    )
    has_baseline = (
        bridge_con.execute(
            "SELECT 1 FROM source_versions WHERE source_client = 'lifecycle_baseline' AND session_id = ?",
            (ws_norm,),
        ).fetchone()
        is not None
    )
    is_shared = ws_norm in discover_shared_workspaces()

    # v3.9.8 Single-Client Isolation & Deferred Baseline Init:
    # A workspace without existing mirrors only auto-initializes & syncs once established in BOTH clients!
    if not has_mirror:
        if not is_shared or not resolve_agy_project_id(ws_clean):
            return {"ok": False, "skipped": True, "reason": "workspace not shared across both clients"}
        if not has_baseline and not auto_init:
            return {"ok": False, "skipped": True, "reason": "workspace not initialized for lifecycle mirror"}

    project_id = resolve_agy_project_id(ws_clean) or ""
    ws_sig = ""
    db_key = _bridge_db_key(bridge_con)
    mem_sig_key = (db_key, ws_norm)
    if not force and project_id and has_baseline:
        if sweep_ctx is not None:
            codex_all = sweep_ctx["codex_all"]
            agy_sum_rows, _ = sweep_ctx["agy_summaries"]
            session_index_map = sweep_ctx["session_index_map"]
        else:
            codex_all = _load_codex_threads_bundle()[1]
            agy_sum_rows, _ = _load_agy_summaries_snapshot()
            session_index_map = _read_codex_session_index_map()
        mirror_rows = [
            dict(r)
            for r in bridge_con.execute("SELECT * FROM agy_mirrors WHERE workspace_norm = ?", (ws_norm,)).fetchall()
        ]
        mirrored_agy_set = {str(r["agy_conversation_id"]) for r in mirror_rows if r.get("agy_conversation_id")}
        list_sig = _compute_ws_agy_listing_sig(project_id, mirrored_agy_set, agy_sum_rows)
        ws_sig = _compute_ws_full_lifecycle_sig(
            bridge_con, ws_norm, project_id, mirror_rows, codex_all, agy_sum_rows, session_index_map, list_sig
        )
        if ws_sig:
            if _LIFECYCLE_MEM_SIG_CACHE.get(mem_sig_key) == ws_sig:
                return {"ok": True, "skipped": True, "cached": True}
            sig_row = bridge_con.execute(
                "SELECT source_marker FROM source_versions WHERE source_client = 'lifecycle_watch_sig' AND session_id = ?",
                (ws_norm,),
            ).fetchone()
            if sig_row and sig_row["source_marker"] == ws_sig:
                _LIFECYCLE_MEM_SIG_CACHE[mem_sig_key] = ws_sig
                return {"ok": True, "skipped": True, "cached": True}

    now_val = now_ts()
    if min_interval_s > 0 and not force:
        last_row = bridge_con.execute(
            "SELECT updated_at FROM source_versions WHERE source_client = 'lifecycle_last_run' AND session_id = ?",
            (ws_norm,),
        ).fetchone()
        if last_row and (now_val - int(last_row["updated_at"] or 0)) < min_interval_s:
            return {"ok": False, "skipped": True, "reason": "throttled"}

    try:
        res = sync_session_lifecycle(
            bridge_con,
            ws_clean,
            lock_timeout_s=lock_timeout_s,
            active_agy_id=active_agy_id,
            sweep_ctx=sweep_ctx,
        )
    except Exception as exc:
        log_err(f"Warning: maybe_sync_session_lifecycle failed for {ws_clean}: {exc}")
        return {"ok": False, "skipped": True, "error": str(exc)}

    if (
        isinstance(res, dict)
        and res.get("ok")
        and not res.get("skipped")
        and res.get("ls_available", True) is not False
        and not res.get("pending_ls_sync")
    ):
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('lifecycle_last_run', ?, '', 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET updated_at = excluded.updated_at
            """,
            (ws_norm, now_ts()),
        )
        bridge_con.commit()
    return res


def _discover_recent_active_workspaces(max_age_s: int = 300) -> set[str]:
    """Discover all shared workspaces established in both Antigravity and ChatGPT/Codex."""
    _ = max_age_s
    return discover_shared_workspaces()


def _start_lifecycle_watcher_daemon(stop_event: threading.Event, poll_interval_s: float = 0.35) -> threading.Thread:
    """Zero-token background mtime watcher: stats DB/registry files every 0.35s and syncs shared workspaces."""
    def _worker() -> None:
        last_seen_sig = ""
        last_wal_check_ts = time.monotonic()
        _sync_runtime_paths_from_env()
        singleton_path = DATA_DIR / ".watcher_singleton.lock"
        singleton_fh = None
        try:
            while not stop_event.wait(poll_interval_s):
                try:
                    if _FORK_SESSIONS:
                        _reap_fork_sessions()
                except Exception:
                    pass
                if CLIENT_MODE != "antigravity":
                    break
                if singleton_fh is None:
                    fh_cand = None
                    try:
                        singleton_path.parent.mkdir(parents=True, exist_ok=True)
                        fh_cand = singleton_path.open("a+b")
                        fh_cand.seek(0)
                        if singleton_path.stat().st_size == 0:
                            fh_cand.write(b"0")
                            fh_cand.flush()
                            fh_cand.seek(0)
                        if not _try_lock_fd_nonblocking(fh_cand.fileno()):
                            fh_cand.close()
                            continue
                        singleton_fh = fh_cand
                    except OSError:
                        if fh_cand is not None:
                            try:
                                fh_cand.close()
                            except Exception:
                                pass
                        continue
                try:
                    cur_sig = _compute_lifecycle_watch_sig()
                    if not cur_sig or cur_sig == last_seen_sig:
                        now_idle = time.monotonic()
                        if now_idle - last_wal_check_ts >= 60.0:
                            last_wal_check_ts = now_idle
                            _maybe_checkpoint_bridge_wal()
                        continue
                    con_ro_ver = open_ro_sqlite(BRIDGE_DB)
                    if con_ro_ver is not None:
                        try:
                            db_uv = int((con_ro_ver.execute("PRAGMA user_version").fetchone() or [0])[0] or 0)
                        finally:
                            con_ro_ver.close()
                        if db_uv > BRIDGE_DB_SCHEMA_VERSION:
                            break
                    con = init_bridge_db()
                    try:
                        prow = con.execute(
                            "SELECT updated_at FROM source_versions WHERE source_client = 'lifecycle_watcher_pause' AND session_id = 'default'"
                        ).fetchone()
                        if prow and now_ts() < int(prow["updated_at"] or 0):
                            continue
                        ws_rows = con.execute("SELECT DISTINCT workspace_norm AS ws FROM agy_mirrors").fetchall()
                        ws_targets = {str(wr["ws"] or "").strip() for wr in ws_rows if str(wr["ws"] or "").strip()}
                        ws_targets |= discover_shared_workspaces()
                        ordered_ws = sorted(ws_targets, key=lambda p: (-len(p), p))
                        sweep_ctx = _build_lifecycle_sweep_context(con, prefetch_global_ls=False) if ordered_ws else None
                        if sweep_ctx is not None and len(ordered_ws) > 1:
                            ls_a, ls_t = sweep_ctx["ls_conn"]
                            agy_sums, _ = sweep_ctx["agy_summaries"]
                            need_ls_cnt = 0
                            for cand_ws in ordered_ws:
                                c_pid = resolve_agy_project_id(cand_ws)
                                if not c_pid:
                                    continue
                                c_mrs = con.execute("SELECT agy_conversation_id FROM agy_mirrors WHERE workspace_norm = ?", (cand_ws,)).fetchall()
                                c_mset = {str(r[0]) for r in c_mrs if r[0]}
                                c_lsig = _compute_ws_agy_listing_sig(c_pid, c_mset, agy_sums)
                                c_hit = _WS_LS_CONVS_CACHE.get((ls_a, ls_t, c_pid))
                                if c_hit is None or c_hit[0] != c_lsig:
                                    need_ls_cnt += 1
                            if need_ls_cnt > 1 and ls_a and ls_t:
                                sweep_ctx["global_ls_attempted"] = True
                                sweep_ctx["global_ls_by_pid"] = _prefetch_global_ls_conversations_by_pid(ls_a, ls_t)
                        all_ok = True
                        for ws_n in ordered_ws:
                            prow_mid = con.execute(
                                "SELECT updated_at FROM source_versions WHERE source_client = 'lifecycle_watcher_pause' AND session_id = 'default'"
                            ).fetchone()
                            if prow_mid and now_ts() < int(prow_mid["updated_at"] or 0):
                                all_ok = False
                                break
                            res = maybe_sync_session_lifecycle(
                                con,
                                ws_n,
                                min_interval_s=0,
                                lock_timeout_s=0.5,
                                auto_init=True,
                                sweep_ctx=sweep_ctx,
                            )
                            if (
                                not isinstance(res, dict)
                                or not res.get("ok")
                                or res.get("reason") in ("lock_busy", "throttled")
                                or res.get("ls_available") is False
                                or res.get("pending_ls_sync") is True
                            ):
                                if isinstance(res, dict) and res.get("reason") == "workspace not shared across both clients":
                                    continue
                                all_ok = False
                        if all_ok:
                            last_seen_sig = cur_sig
                    finally:
                        con.close()
                    now_after = time.monotonic()
                    if now_after - last_wal_check_ts >= 60.0:
                        last_wal_check_ts = now_after
                        _maybe_checkpoint_bridge_wal()
                except Exception as exc:
                    log_err(f"Warning: lifecycle watcher tick error: {exc}")
        finally:
            if singleton_fh is not None:
                _unlock_fd(singleton_fh.fileno())
                try:
                    singleton_fh.close()
                except Exception:
                    pass

    th = threading.Thread(target=_worker, name="lifecycle-watcher", daemon=True)
    th.start()
    return th


# ---------------------------------------------------------------------------
# Lifecycle Hook Runners (Antigravity hooks.json & Codex hooks.json)
# ---------------------------------------------------------------------------

def _read_hook_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        if raw and raw.strip():
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
    except Exception:
        pass
    return {}


_AGY_PARENT_CACHE: dict[str, tuple[float, str]] = {}


def _agy_parent_conversation_id(cid: str) -> str:
    """Return the parent conversation id of an Antigravity subagent/Swarm conversation ('' for top-level). Cached 60 s."""
    c = (cid or "").strip()
    if not c:
        return ""
    hit = _AGY_PARENT_CACHE.get(c)
    if hit is not None and time.time() - hit[0] < 60:
        return hit[1] if hit[1] not in ("__unknown_parent__", "__swarm_or_subagent__", "__side_question__") else ""
    if _is_agy_side_question_conversation(c):
        _AGY_PARENT_CACHE[c] = (time.time(), "__side_question__")
        return ""
    sum_rows, conv_parents = _load_agy_summaries_snapshot()
    srow = sum_rows.get(c)
    parent = ""
    found_row = srow is not None or c in conv_parents
    if srow is not None:
        parent = str(srow.get("parent_conversation_id") or "").strip()
        if not parent and _is_agy_summary_subagent(srow, conv_parents, c):
            parent = "__swarm_or_subagent__"
    elif c in conv_parents:
        parent = "__swarm_or_subagent__"
    if found_row:
        _AGY_PARENT_CACHE[c] = (time.time(), parent)
    else:
        _AGY_PARENT_CACHE.pop(c, None)
    return parent if parent not in ("__unknown_parent__", "__swarm_or_subagent__", "__side_question__") else ""


def _is_agy_subagent_conversation(cid: str) -> bool:
    c = (cid or "").strip()
    if not c:
        return False
    if _agy_parent_conversation_id(c):
        return True
    hit = _AGY_PARENT_CACHE.get(c)
    return bool(hit and hit[1])


def _resolve_agy_conv_workspace_from_summaries(cid: str) -> str:
    clean_cid = (cid or "").strip()
    if not clean_cid:
        return ""
    con_sum = open_ro_sqlite(AGY_SUMMARIES_DB)
    if not con_sum:
        return ""
    try:
        srow = con_sum.execute(
            "SELECT project_id, workspace_uris FROM conversation_summaries WHERE conversation_id = ?",
            (clean_cid,),
        ).fetchone()
        if not srow:
            return ""
        for uri in _parse_workspace_uris(srow["workspace_uris"]):
            p_ws = strip_win_extended_prefix(uri)
            if p_ws:
                return p_ws
        pid = str(srow["project_id"] or "").strip()
        if pid and pid != "outside-of-project":
            pfile = AGY_PROJECTS_DIR / f"{pid}.json"
            if pfile.exists():
                try:
                    pdata = json.loads(pfile.read_text(encoding="utf-8"))
                    for res in (pdata.get("projectResources") or {}).get("resources") or []:
                        uri = res.get("folderUri") if isinstance(res, dict) else None
                        if uri:
                            p_ws = strip_win_extended_prefix(str(uri))
                            if p_ws:
                                return p_ws
                except Exception:
                    pass
            sib = con_sum.execute(
                "SELECT workspace_uris FROM conversation_summaries "
                "WHERE project_id = ? AND workspace_uris IS NOT NULL AND workspace_uris != '' "
                "ORDER BY last_modified_time DESC LIMIT 1",
                (pid,),
            ).fetchone()
            if sib:
                for uri in _parse_workspace_uris(sib["workspace_uris"]):
                    p_ws = strip_win_extended_prefix(uri)
                    if p_ws:
                        return p_ws
    except Exception:
        pass
    finally:
        con_sum.close()
    return ""


def _extract_agy_hook_workspace(
    payload: dict[str, Any],
    bridge_con: sqlite3.Connection | None = None,
    conv_id: str = "",
) -> str:
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        for item in ws_paths:
            if item:
                return strip_win_extended_prefix(str(item))
    cwd_val = strip_win_extended_prefix(str(payload.get("cwd") or ""))
    if cwd_val:
        return cwd_val
    cid = (conv_id or str(payload.get("conversationId") or "")).strip()
    if cid and bridge_con is not None:
        try:
            mrow = bridge_con.execute(
                "SELECT workspace_norm FROM agy_mirrors WHERE agy_conversation_id = ? LIMIT 1",
                (cid,),
            ).fetchone()
            if mrow and mrow["workspace_norm"]:
                return strip_win_extended_prefix(str(mrow["workspace_norm"]))
            brow = bridge_con.execute(
                "SELECT COALESCE(NULLIF(workspace_raw, ''), workspace_norm) AS ws "
                "FROM session_bindings WHERE agy_conversation_id = ? ORDER BY updated_at DESC LIMIT 1",
                (cid,),
            ).fetchone()
            if brow and brow["ws"]:
                return strip_win_extended_prefix(str(brow["ws"]))
            arow = bridge_con.execute(
                "SELECT session_id FROM source_versions "
                "WHERE source_client = 'active_agy_conv' AND source_marker = ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (cid,),
            ).fetchone()
            if arow and arow["session_id"]:
                return strip_win_extended_prefix(str(arow["session_id"]))
        except Exception:
            pass
    if cid:
        return _resolve_agy_conv_workspace_from_summaries(cid)
    return ""


_BILATERAL_TARGET_RE = re.compile(r"(?:chatgpt|codex|\bgpt\b)", re.IGNORECASE)
_BILATERAL_MODEL_TARGET_PAT = r"(?:chatgpt|codex|\bgpt\b)(?!\s*(?:客户端|桌面端|侧边栏|开关|直通|模式))"
_BILATERAL_DELEGATE_ZH_RE = re.compile(
    r"(?:"
    r"(?:交给|交由|派给?|委托给?|让|请|叫|唤醒|由|调用)\s*" + _BILATERAL_MODEL_TARGET_PAT
    + r"|" + _BILATERAL_MODEL_TARGET_PAT
    + r".{0,18}(?:也|各自|分别)?\s*(?:负责|承担|完成|执行|进行|处理|编写|实现|出|写|给|讲|说|做|答|介绍|解释|分析|回答|生成|总结|对比|翻译|润色|检验|检查|测试|验证|调试|审阅|审查)"
    r"|(?:和|与|跟|同|联合|协同)\s*" + _BILATERAL_MODEL_TARGET_PAT
    + r".{0,18}(?:一起|联合|协作|协同|配合|各自|分别|对比|共同)"
    r"|双边协作|双边协同"
    r"|(?:启动|开启|用)\s*subagent.{0,24}(?:chatgpt|codex|\bgpt\b|监控)"
    r")",
    re.IGNORECASE | re.DOTALL,
)
_BILATERAL_DELEGATE_EN_RE = re.compile(
    r"(?:"
    r"(?:delegate|hand\s*off|assign).{0,24}(?:to\s+)?(?:chatgpt|codex|\bgpt\b)"
    r"|(?:have|let|ask|call|invoke|use)\s+(?:chatgpt|codex|\bgpt\b)\b"
    r"|(?:compare|collaborate)\s+with\s+(?:chatgpt|codex|\bgpt\b)\b"
    r"|spawn\s+a?\s*subagent.{0,30}(?:chatgpt|codex|\bgpt\b)"
    r"|monitor.{0,24}(?:chatgpt|codex|\bgpt\b)"
    r")",
    re.IGNORECASE | re.DOTALL,
)
_BILATERAL_META_ARCH_GUARD_RE = re.compile(
    r"(?:"
    r"\bcodex-agy-bridge\b"
    r"|(?:antigravity|gemini|chatgpt|codex).{0,24}(?:客户端|桌面端).{0,24}(?:会话同步|双向同步|共享.{0,6}会话|桥接)"
    r")",
    re.IGNORECASE | re.DOTALL,
)
_BILATERAL_EXPLICIT_DIRECT_CALL_RE = re.compile(
    r"(?:交给|交由|派给?|委托给?|让|请|叫|唤醒|调用|delegate\s+to|have|let|ask|call|invoke)\s*"
    + _BILATERAL_MODEL_TARGET_PAT,
    re.IGNORECASE,
)


def _detect_bilateral_codex_collaboration_intent(raw_user_input: str) -> bool:
    """Return True when the user in Antigravity delegates a subtask or parallel comparison to ChatGPT/Codex."""
    clean = _strip_user_request_wrappers(raw_user_input).strip()
    if not clean or _parse_route_command(clean)[0] != "none":
        return False
    if not _BILATERAL_TARGET_RE.search(clean):
        return False
    if _BILATERAL_META_ARCH_GUARD_RE.search(clean) and not _BILATERAL_EXPLICIT_DIRECT_CALL_RE.search(clean):
        return False
    return bool(_BILATERAL_DELEGATE_ZH_RE.search(clean) or _BILATERAL_DELEGATE_EN_RE.search(clean))


def _build_bilateral_collaboration_instruction(
    ws: str,
    conv_id: str,
    codex_tid: str,
    preset: dict[str, str],
    agy_model_info: tuple[str, str, str] | None = None,
) -> str:
    model_name = preset.get("model") or "Codex 会话预设默认模型"
    effort_name = preset.get("reasoning_effort") or "default"
    if agy_model_info and agy_model_info[0]:
        agy_m, agy_e, agy_raw = (str(agy_model_info[0]), str(agy_model_info[1] or "default"), str(agy_model_info[2] or ""))
    else:
        agy_m, agy_e, agy_raw = _AGY_DEFAULT_MODEL_LABEL, "default", ""
    agy_peer_notice = _build_agy_peer_notice(agy_m, agy_e)
    agy_args = (
        f", agy_model=\"{agy_raw}\", agy_reasoning_effort=\"{agy_e}\"" if agy_raw else ""
    )
    example_notice = _build_model_effort_notice(agy_m, agy_e, "<resolved_model>", "<resolved_effort>").rstrip("。")
    if codex_tid:
        target_desc = f"`{codex_tid}`（预设 `{model_name}` / `{effort_name}`）"
        tid_arg = f", thread_id=\"{codex_tid}\""
        fork_behavior_desc = (
            "该工具会从主会话分叉出**临时（ephemeral）子会话**，完整继承主会话上下文，"
            "绝不写入主会话、不触发写锁冲突、不出现在 ChatGPT 侧边栏。"
        )
        forbid_target_desc = f"`{codex_tid}`"
        stop_sync_desc = "本轮结束时 Stop Hook 会把这份统一问答作为**单独一轮**同步进 ChatGPT 主会话。"
    else:
        target_desc = (
            "尚未绑定 1:1 主会话（首轮新建会话：`codex_fork_run` 将以零持久化 `ephemeral_fresh` 模式启动临时 ChatGPT 子代理；"
            "Stop Hook 会在本轮结束时自动创建 1:1 ChatGPT 主会话并仅写入合并后的统一问答）"
        )
        tid_arg = ""
        fork_behavior_desc = (
            "当前为首轮未绑定新会话，`codex_fork_run` 会自动以 `ephemeral_fresh` 零持久化模式启动临时 ChatGPT 子代理"
            "（绝不落盘、绝不借用工作区旧默认会话、不出现在 ChatGPT 侧边栏）。"
        )
        forbid_target_desc = "(首轮待建 1:1 主会话)"
        stop_sync_desc = "本轮结束时 Stop Hook 会自动创建 1:1 ChatGPT 主会话，且**仅**把这份合并后的统一问答作为第 1 轮写入其中。"
    srv_id = _get_mcp_server_id()
    return (
        "[🤝 同轮双边协作（分叉子会话模式）已触发 — Antigravity 主线 + ChatGPT 临时分叉子会话]\n"
        f"- 当前主线会话: `{conv_id}` | ChatGPT 主会话: {target_desc}\n"
        f"- 当前 Antigravity 主会话模型: `{agy_m}`（推理强度 `{agy_e}`）\n"
        "- 执行规范：\n"
        "  1. **启动协作 Subagent**：调用 `invoke_subagent`（`TypeName=\"self\"`, `Role=\"ChatGPT Fork Collaborator\"`），"
        "Prompt 中写明：用户本轮原始请求全文、分配给 ChatGPT 的子任务、你自己负责的部分（供其避免重复）、下列调用参数，"
        f"以及一句话提醒 ChatGPT 主会话所用模型与推理强度：「{agy_peer_notice}」\n"
        "  2. **Subagent 只调用分叉工具**：\n"
        f"     - `mcp_{srv_id}_codex_fork_run(cwd=\"{ws}\", agy_conversation_id=\"{conv_id}\"{tid_arg}, prompt=<给 ChatGPT 的子任务>)` "
        f"（或 `ServerName=\"{srv_id}\"`, `ToolName=\"codex_fork_run\"`；`agy_conversation_id` 必须是上述主线会话 ID，而非 subagent 自己的 ID；不覆盖 ChatGPT 预设模型与推理强度；"
        f"`agy_model` / `agy_reasoning_effort` 传 Antigravity 主会话的模型与推理强度{agy_args and '（如 `' + agy_args.lstrip(', ') + '`）'}，"
        "省略时 `codex_fork_run` 会按 `agy_conversation_id` 自动补全并用一句话告知 ChatGPT）。"
        f"{fork_behavior_desc}\n"
        "     - 若返回 `\"in_progress\": true`，**必须立即用同一 `fork_id` 以 `prompt=\"__AWAIT__\"` 继续调用**，直到 `status` 为 `completed` / `aborted` / `failed`；"
        "然后核对 `file_changes`、`commands_run`、`final_reply` 并向主线回传结构化报告；"
        "**报告首行必须用一句话**写明 ChatGPT 临时子会话实际使用的模型 `resolved_model` 与推理强度 `resolved_effort`"
        "（直接引用返回的 `model_effort_notice`）。\n"
        f"  3. **严禁**本轮直接调用 `codex_run` / `codex_queue` 写入 ChatGPT 主会话 {forbid_target_desc}（会造成写锁冲突与主会话重复/污染）。\n"
        "  4. **并行推进与最终归并**：主线在等待期间完成你负责的部分；收到 subagent 报告后，把 ChatGPT 的成果与你的成果融合成**一份**最终回答"
        "（可标注“ChatGPT 子会话贡献”），并在最终回答中用**一句话**简单提醒 Antigravity 主会话与 ChatGPT 临时子会话各自的模型与推理强度"
        f"（直接使用 subagent 回传的 `model_effort_notice`，形如：{example_notice}）。{stop_sync_desc}\n"
        "  5. **真实异步唤醒守则**：调用 `invoke_subagent`（及完成本轮可立即并行的独立工作）后**必须立即结束当前轮次（不再调用工具）**等待真实的 Subagent 唤醒回调，**严禁**伪造、扮演或自行输出 `<SYSTEM_MESSAGE>` 块。"
    )


def run_agy_hook(
    bridge_con: sqlite3.Connection,
    event: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if payload is None:
        payload = _read_hook_stdin_json()
    conv_id = str(payload.get("conversationId") or "").strip()

    # v3.9.6 / v4.1.0: Antigravity subagent & inline side-question (`trajectory_type == 22`) conversations never participate in bridge sync:
    # they must not overwrite `active_agy_conv`, be ingested, create mirrors, or project prompts into main_tid.
    if conv_id and _is_agy_subagent_conversation(conv_id):
        try:
            cur_del = bridge_con.execute(
                "DELETE FROM source_versions WHERE source_client = 'active_agy_conv' AND source_marker = ?",
                (conv_id,),
            )
            if cur_del.rowcount > 0:
                bridge_con.commit()
        except Exception:
            pass
        return {}

    if (
        event == "session-start"
        and not IN_SUBPROCESS
        and os.environ.get("CODEX_AGY_NO_AUTO_BOOTSTRAP", "").strip() != "1"
        and (
            _is_plugin_layout()
            or bool(os.environ.get("CODEX_AGY_DATA_DIR", "").strip())
            or bool(os.environ.get("CODEX_HOME", "").strip())
        )
    ):
        try:
            ensure_codex_side_bootstrapped()
        except Exception as exc:
            log_err(f"Warning: session-start auto-bootstrap failed: {exc}")

    # v4.1.2: remember the top-level Antigravity main session's current model (hook stdin `modelName`)
    if conv_id and event in ("session-start", "pre-invocation"):
        _record_agy_conv_model(bridge_con, conv_id, str(payload.get("modelName") or payload.get("model_name") or ""))

    ws = _extract_agy_hook_workspace(payload, bridge_con=bridge_con, conv_id=conv_id)

    # Fast-path 1: Invocation #2+ inside the same agent turn (e.g., right after codex_run returned) -> <1ms no-op
    if event == "pre-invocation" and int(payload.get("invocationNum") or 1) > 1:
        return {}

    # v4.1.5 Trigger B: Clear stale cancel signal on new user turn (`pre-invocation` #1); propagate instant stop on `stop`!
    if event == "pre-invocation" and conv_id:
        partner_tid_clr = _resolve_partner_codex_id(bridge_con, ws, conv_id, isolate_owned_mirrors=True) if ws else ""
        _clear_agy_cancel_signal(bridge_con, agy_id=conv_id, codex_tid=partner_tid_clr)

    if event == "stop" and conv_id:
        partner_tid_stop = _resolve_partner_codex_id(bridge_con, ws, conv_id, isolate_owned_mirrors=True) if ws else ""
        if not partner_tid_stop:
            mr_st = bridge_con.execute(
                "SELECT codex_thread_id FROM agy_mirrors WHERE agy_conversation_id = ? LIMIT 1",
                (conv_id,),
            ).fetchone()
            if mr_st and mr_st["codex_thread_id"]:
                partner_tid_stop = str(mr_st["codex_thread_id"]).strip()
            else:
                sb_st = bridge_con.execute(
                    "SELECT codex_thread_id FROM session_bindings WHERE agy_conversation_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (conv_id,),
                ).fetchone()
                if sb_st and sb_st["codex_thread_id"]:
                    partner_tid_stop = str(sb_st["codex_thread_id"]).strip()
        active_pids_stop = _find_active_codex_exec_pids(bridge_con, agy_id=conv_id, codex_tid=partner_tid_stop)
        if not partner_tid_stop and active_pids_stop:
            for _sid_p, _pinfo in active_pids_stop:
                if str(_pinfo.get("thread_id") or "").strip():
                    partner_tid_stop = str(_pinfo["thread_id"]).strip()
                    break
        active_turn_stop = _load_active_codex_turn(bridge_con, partner_tid_stop) if partner_tid_stop else None
        active_fork_row = bridge_con.execute(
            "SELECT session_id, source_marker FROM source_versions WHERE source_client = 'active_codex_fork'"
        ).fetchall()
        has_active_fork_stop = any(
            conv_id in str(fr["source_marker"] or "") or (partner_tid_stop and partner_tid_stop in str(fr["source_marker"] or ""))
            for fr in active_fork_row
        )
        cur_mode_stop = get_conversation_route_mode(bridge_con, conv_id)
        lcmd_row = bridge_con.execute(
            "SELECT source_marker FROM source_versions WHERE source_client = 'agy_last_cmd_kind' AND session_id = ?",
            (conv_id,),
        ).fetchone()
        last_cmd_stop = str(lcmd_row["source_marker"] or "") if lcmd_row else ""
        _record_agy_cancel_signal(bridge_con, agy_id=conv_id, codex_tid=partner_tid_stop, reason="agy_stop_hook")
        should_interrupt_stop = bool(
            active_pids_stop
            or active_turn_stop is not None
            or has_active_fork_stop
            or (
                partner_tid_stop
                and (cur_mode_stop == "chatgpt" or last_cmd_stop == "once_chatgpt")
                and (
                    _is_codex_thread_turn_active_anywhere(partner_tid_stop, bridge_con)
                    or bool(os.environ.get("CODEX_IPC_PIPE", "").strip())
                )
            )
        )
        if should_interrupt_stop:
            _interrupt_codex_execution_for_session(
                bridge_con,
                agy_id=conv_id,
                codex_tid=partner_tid_stop,
                reason="agy_stop_hook",
            )

    # Fast-path 2: Stop hook in active ChatGPT pass-through mode -> ingest & flush any /gemini turns if present
    if event == "stop" and conv_id and get_conversation_route_mode(bridge_con, conv_id) == "chatgpt":
        if ws:
            ingest_agy_transcript_turns(bridge_con, conv_id, ws)
            codex_tid = _resolve_partner_codex_id(bridge_con, ws, conv_id, isolate_owned_mirrors=True)
            if codex_tid:
                sync_agy_turns_to_codex_rollout(bridge_con, ws, codex_tid, conv_id)
        return {}

    # Fast-path 3: Invocation #1 in ChatGPT pass-through mode or /chatgpt <prompt> -> <5ms immediate route without heavy sync
    if event == "pre-invocation" and conv_id:
        last_input = str(payload.get("lastUserInput") or "")
        cmd_kind, cmd_arg = _parse_route_command(last_input)
        cur_mode = get_conversation_route_mode(bridge_con, conv_id)
        ts_pi = now_ts()
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('agy_last_cmd_kind', ?, ?, 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                updated_at = excluded.updated_at
            """,
            (conv_id, cmd_kind, ts_pi),
        )
        bridge_con.commit()
        if cmd_kind == "once_chatgpt" or (cmd_kind == "none" and cur_mode == "chatgpt"):
            if ws:
                bridge_con.execute(
                    """
                    INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
                    VALUES ('active_agy_conv', ?, ?, 0, ?)
                    ON CONFLICT(source_client, session_id) DO UPDATE SET
                        source_marker = excluded.source_marker,
                        updated_at = excluded.updated_at
                    """,
                    (normalize_path(ws), conv_id, ts_pi),
                )
                bridge_con.commit()
            partner_tid = _resolve_partner_codex_id(bridge_con, ws, conv_id, isolate_owned_mirrors=True) if ws else ""
            preset = get_codex_thread_preset(partner_tid) if partner_tid else {}
            route_inst = _build_chatgpt_passthrough_instruction(
                ws=ws,
                conv_id=conv_id,
                codex_tid=partner_tid,
                preset=preset,
                is_persistent=(cmd_kind == "none" and cur_mode == "chatgpt"),
                prompt_override=cmd_arg if cmd_kind == "once_chatgpt" else "",
            )
            return {"injectSteps": [{"systemMessage": {"systemMessage": route_inst}}]}

    _resolve_agy_ls_conn(bridge_con)
    if conv_id and ws:
        bridge_con.execute(
            """
            INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at)
            VALUES ('active_agy_conv', ?, ?, 0, ?)
            ON CONFLICT(source_client, session_id) DO UPDATE SET
                source_marker = excluded.source_marker,
                updated_at = excluded.updated_at
            """,
            (normalize_path(ws), conv_id, now_ts()),
        )
        bridge_con.commit()
    if event == "stop":
        if conv_id:
            ingest_agy_transcript_turns(bridge_con, conv_id, ws, force=True)
        if ws:
            maybe_sync_session_lifecycle(
                bridge_con,
                ws,
                min_interval_s=0,
                force=True,
                auto_init=True,
                active_agy_id=conv_id,
            )
        if conv_id and ws:
            codex_tid = _resolve_partner_codex_id(bridge_con, ws, conv_id, isolate_owned_mirrors=True)
            if codex_tid:
                res_sync = sync_agy_turns_to_codex_rollout(bridge_con, ws, codex_tid, conv_id)
                if res_sync.get("locked") and int(res_sync.get("pending_turns") or 0) > 0:
                    compute_agy_to_codex_delta(
                        bridge_con,
                        ws,
                        codex_tid,
                        agy_conversation_id=conv_id,
                        advance_watermark=False,
                        max_chars=12000,
                    )
        return {}

    if conv_id:
        ingest_agy_transcript_turns(bridge_con, conv_id, ws)
    if ws:
        maybe_sync_session_lifecycle(
            bridge_con,
            ws,
            min_interval_s=3,
            force=False,
            auto_init=(event == "pre-invocation"),
            active_agy_id=conv_id,
        )

    if event == "session-start":
        return {}

    if event == "pre-invocation":
        if conv_id and ws:
            delta = compute_codex_to_agy_delta(
                bridge_con, ws, conv_id, advance_watermark=True, max_chars=14000
            )

            last_input = str(payload.get("lastUserInput") or "")
            cmd_kind, cmd_arg = _parse_route_command(last_input)
            partner_tid = _resolve_partner_codex_id(bridge_con, ws, conv_id, isolate_owned_mirrors=True)
            preset = get_codex_thread_preset(partner_tid) if partner_tid else {}
            preset_model = preset.get("model") or "thread_default"
            preset_effort = preset.get("reasoning_effort") or "default"
            cur_mode = get_conversation_route_mode(bridge_con, conv_id)

            if cmd_kind == "set_chatgpt":
                set_conversation_route_mode(bridge_con, conv_id, "chatgpt", workspace=ws)
                sys_text = (
                    (delta["text"] + "\n\n" if delta.get("text") else "")
                    + f"[模式切换完成：已开启 ChatGPT (Codex) 持久直通模式，绑定会话 `{partner_tid or '(将按工作区自动匹配)'}`，"
                    f"预设模型 `{preset_model}` / 推理强度 `{preset_effort}`。请用 1 句话向用户确认已切入直通模式，不要调用任何工具，末尾直接附纯文本 `💡 下一步建议`。]"
                )
                return {"injectSteps": [{"systemMessage": {"systemMessage": sys_text}}]}

            if cmd_kind == "set_gemini":
                set_conversation_route_mode(bridge_con, conv_id, "gemini", workspace=ws)
                sys_text = (
                    (delta["text"] + "\n\n" if delta.get("text") else "")
                    + "[模式切换完成：已切回 Antigravity (Gemini) 原生模式。请用 1 句话确认已切回 Gemini 模式，不要调用任何工具，末尾直接附纯文本 `💡 下一步建议`。]"
                )
                return {"injectSteps": [{"systemMessage": {"systemMessage": sys_text}}]}

            if cmd_kind == "status":
                sys_text = (
                    (delta["text"] + "\n\n" if delta.get("text") else "")
                    + f"[状态查询完成：当前 route_mode={cur_mode}，绑定线程={partner_tid}，预设模型={preset_model}，推理强度={preset_effort}。请简洁回复当前状态与 `/chatgpt on|off|<问题>` 用法即可，不要调用工具。]"
                )
                return {"injectSteps": [{"systemMessage": {"systemMessage": sys_text}}]}

            if cmd_kind == "once_chatgpt" or (cmd_kind == "none" and cur_mode == "chatgpt"):
                route_inst = _build_chatgpt_passthrough_instruction(
                    ws=ws,
                    conv_id=conv_id,
                    codex_tid=partner_tid,
                    preset=preset,
                    is_persistent=(cmd_kind == "none" and cur_mode == "chatgpt"),
                    prompt_override=cmd_arg if cmd_kind == "once_chatgpt" else "",
                )
                sys_parts = [p for p in (delta.get("text") or "", route_inst) if p]
                return {"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(sys_parts)}}]}

            collab_inst = ""
            if cmd_kind == "none" and cur_mode == "gemini" and _detect_bilateral_codex_collaboration_intent(last_input):
                collab_inst = _build_bilateral_collaboration_instruction(
                    ws=ws,
                    conv_id=conv_id,
                    codex_tid=partner_tid,
                    preset=preset,
                    agy_model_info=_resolve_agy_session_model_and_effort(
                        bridge_con, conv_id, str(payload.get("modelName") or payload.get("model_name") or "")
                    ),
                )

            sys_parts = [p for p in (delta.get("text") or "", collab_inst) if p]
            if sys_parts:
                return {"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(sys_parts)}}]}
        return {}

    return {}


def _resolve_codex_hook_workspace(bridge_con: sqlite3.Connection, cwd: str, tid: str) -> str:
    clean_cwd = strip_win_extended_prefix(cwd)
    clean_tid = (tid or "").strip()
    if clean_tid:
        routing = _load_codex_global_workspace_routing()
        if clean_tid in routing["projectless_tids"]:
            return ""
        eff_routed = _resolve_codex_thread_effective_cwd(clean_tid, clean_cwd, routing=routing)
        eff_routed_norm = normalize_path(eff_routed) if eff_routed else ""
        try:
            mrow = bridge_con.execute(
                "SELECT workspace_norm FROM agy_mirrors WHERE codex_thread_id = ? LIMIT 1",
                (clean_tid,),
            ).fetchone()
            if mrow and mrow["workspace_norm"]:
                m_ws_norm = normalize_path(str(mrow["workspace_norm"]))
                if not eff_routed_norm or m_ws_norm == eff_routed_norm or match_workspace(eff_routed, m_ws_norm, mode="subtree"):
                    if not (
                        eff_routed_norm
                        and eff_routed_norm != m_ws_norm
                        and resolve_owning_agy_workspace(eff_routed) not in ("", m_ws_norm)
                    ):
                        return strip_win_extended_prefix(str(mrow["workspace_norm"]))
            brow = bridge_con.execute(
                "SELECT COALESCE(NULLIF(workspace_raw, ''), workspace_norm) AS ws "
                "FROM session_bindings WHERE codex_thread_id = ? ORDER BY updated_at DESC LIMIT 1",
                (clean_tid,),
            ).fetchone()
            if brow and brow["ws"]:
                b_ws_norm = normalize_path(str(brow["ws"]))
                if not eff_routed_norm or b_ws_norm == eff_routed_norm:
                    return strip_win_extended_prefix(str(brow["ws"]))
        except Exception:
            pass
        if eff_routed:
            clean_cwd = eff_routed
    cwd_norm = normalize_path(clean_cwd)
    if cwd_norm:
        try:
            exact_b = bridge_con.execute(
                "SELECT 1 FROM session_bindings WHERE workspace_norm = ? LIMIT 1",
                (cwd_norm,),
            ).fetchone()
            if exact_b is not None:
                return clean_cwd
        except Exception:
            pass
        if cwd_norm in _collect_codex_workspace_data()[0]:
            return clean_cwd
        owner_ws = resolve_owning_agy_workspace(clean_cwd)
        if owner_ws:
            if cwd_norm == owner_ws:
                return clean_cwd
            has_exact_root_inter = any(
                cn == owner_ws and c_tid != clean_tid
                for c_tid, cn, _ in _load_codex_threads_bundle()[2]
            )
            if not has_exact_root_inter:
                return owner_ws
    return clean_cwd


def run_codex_hook(bridge_con: sqlite3.Connection, event: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if os.environ.get("CODEX_AGY_IN_SUBPROCESS", "").strip() == "1":
        return {}
    if payload is None:
        payload = _read_hook_stdin_json()
    cwd = strip_win_extended_prefix(str(payload.get("cwd") or os.getcwd()))
    tid = str(
        payload.get("thread_id")
        or payload.get("threadId")
        or payload.get("session_id")
        or payload.get("sessionId")
        or ""
    ).strip()
    eff_ws = _resolve_codex_hook_workspace(bridge_con, cwd, tid)

    if not tid and eff_ws:
        b = lookup_binding(bridge_con, eff_ws, "")
        if b:
            tid = str(b.get("codex_thread_id") or "")

    if event == "user-prompt-submit":
        if eff_ws:
            maybe_sync_session_lifecycle(bridge_con, eff_ws, min_interval_s=1, auto_init=True)
        if tid and _consume_codex_queue_inflight(bridge_con, tid):
            return {}
        if tid and eff_ws:
            delta = compute_agy_to_codex_delta(
                bridge_con,
                eff_ws,
                tid,
                advance_watermark=True,
                max_chars=6000,
            )
            if delta.get("text"):
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": delta["text"],
                    }
                }
        return {}

    if event == "stop":
        if tid:
            _reconcile_codex_rollout_ordinals(tid)
            ingest_codex_thread_turns(bridge_con, tid, eff_ws, force=True, export_transcript=False)
        if eff_ws:
            maybe_sync_session_lifecycle(bridge_con, eff_ws, min_interval_s=0, force=True, auto_init=True)
        if tid and eff_ws:
            try:
                sync_agy_turns_to_codex_rollout(bridge_con, eff_ws, tid, notify_desktop=False)
            except Exception:
                pass
            try:
                ls_a, ls_t = _resolve_agy_ls_conn(bridge_con)
                sync_codex_turns_to_agy_conversation(
                    bridge_con, eff_ws, tid, ls_addr=ls_a, csrf_token=ls_t, load_if_unloaded=True
                )
            except Exception as exc:
                log_err(f"Warning: Codex stop sync_codex_turns_to_agy_conversation failed for {tid}: {exc}")
        return {}

    return {}


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 Stdio Loop & CLI Entrypoint
# ---------------------------------------------------------------------------

_STDOUT_WRITE_LOCK = threading.Lock()
_FAST_LANE_MAX_WORKERS = 8
_SLOW_LANE_MAX_WORKERS = 8
_FAST_LANE_SEM = threading.Semaphore(_FAST_LANE_MAX_WORKERS)
_SLOW_LANE_SEM = threading.Semaphore(_SLOW_LANE_MAX_WORKERS)
_SLOW_LANE_TOOLS = frozenset(
    {
        "codex_run",
        "codex_fork_run",
        "codex_queue",
        "codex_review",
        "codex_sync_workspace",
        "sync_session_lifecycle",
    }
)


def _classify_tool_call_lane(tname: str, targs: dict[str, Any] | None = None) -> str:
    """Route fast UI/read/memory tools to `fast` lane and blocking Codex/lifecycle tools to `slow` lane."""
    clean_name = (tname or "").strip()
    if clean_name in _SLOW_LANE_TOOLS:
        return "slow"
    if clean_name == "app_set_route_mode":
        act = str((targs or {}).get("action") or "refresh").strip().lower()
        if act == "sync_lifecycle":
            return "slow"
    return "fast"


def write_jsonrpc(payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _STDOUT_WRITE_LOCK:
        try:
            sys.stdout.write(line)
            sys.stdout.flush()
        except (BrokenPipeError, ValueError, OSError):
            pass


def main() -> int:
    if len(sys.argv) > 1:
        parser = argparse.ArgumentParser(description="codex-agy-bridge MCP server and CLI")
        parser.add_argument("--sync-to-agy", dest="sync_to_agy", help="Materialize valid active Codex sessions into Antigravity workspace UI")
        parser.add_argument("--seed-mode", choices=["silent", "handoff"], default="silent", help="Mirror seeding mode (default: silent)")
        parser.add_argument("--sync-lifecycle", dest="sync_lifecycle", help="Run bidirectional session lifecycle sync (create/rename/archive/delete) in workspace")
        parser.add_argument("--include-existing-agy", action="store_true", help="Also mirror pre-existing unmirrored Antigravity chats on baseline init")
        parser.add_argument("--model", default="flash", help="Antigravity model alias/ID for new mirrored sessions (default: flash)")
        parser.add_argument("--no-wait", action="store_true", help="Do not wait for newly created conversations to finish initial reply")
        parser.add_argument("--force-recreate", action="store_true", help="Create fresh mirrors even if already mirrored")
        parser.add_argument("--agy-hook", choices=["session-start", "pre-invocation", "stop"], help="Run Antigravity lifecycle hook handler")
        parser.add_argument("--codex-hook", choices=["user-prompt-submit", "stop"], help="Run Codex lifecycle hook handler")
        parser.add_argument("--stream-run", action="store_true", help="Run Codex with real-time line-by-line streaming output to stdout")
        parser.add_argument("--cwd", default="", help="Workspace directory path for --stream-run")
        parser.add_argument("--prompt", default="", help="Task prompt for --stream-run")
        parser.add_argument("--thread-id", default="", help="Optional explicit Codex thread ID for --stream-run")
        parser.add_argument("--agy-id", default="", help="Optional Antigravity conversation ID for --stream-run")
        parser.add_argument("--sandbox", default="", help="Sandbox mode override for --stream-run")
        parser.add_argument("--timeout", type=int, default=300, help="Timeout seconds for --stream-run")
        parser.add_argument("--ephemeral", action="store_true", help="Run --stream-run without persisting Codex session")
        parser.add_argument("--create-new", action="store_true", help="Start a brand-new Codex session in --stream-run")
        parser.add_argument("--route-mode", choices=["on", "off", "status"], help="Set or inspect persistent ChatGPT pass-through mode for an Antigravity conversation")
        parser.add_argument("--prune-storage", action="store_true", help="Prune orphaned cache/ledger rows and old transcript files, then VACUUM bridge_state.sqlite")
        parser.add_argument("--bootstrap-codex", action="store_true", help="Non-destructively pair ~/.codex/config.toml and ~/.codex/hooks.json with this bridge")
        parser.add_argument("--uninstall-codex", action="store_true", help="Cleanly remove only codex-agy-bridge entries from ~/.codex/config.toml and ~/.codex/hooks.json")
        cli_args = parser.parse_args()
        if cli_args.bootstrap_codex:
            res = ensure_codex_side_bootstrapped(force_create_dir=True, ignore_stamp=True)
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            sys.stdout.flush()
            return 0
        if cli_args.uninstall_codex:
            res = uninstall_codex_side()
            sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            sys.stdout.flush()
            return 0
        if cli_args.prune_storage:
            bridge_con = init_bridge_db()
            try:
                res = prune_bridge_storage(bridge_con, vacuum=True)
                sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
                sys.stdout.flush()
                return 0
            finally:
                bridge_con.close()
        if cli_args.route_mode:
            conv = (cli_args.agy_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")).strip()
            if not conv:
                sys.stderr.write("[codex-agy-bridge] --route-mode requires --agy-id or ANTIGRAVITY_CONVERSATION_ID.\n")
                return 2
            bridge_con = init_bridge_db()
            try:
                if cli_args.route_mode == "status":
                    cur = get_conversation_route_mode(bridge_con, conv)
                    tid = _resolve_partner_codex_id(bridge_con, cli_args.cwd or os.getcwd(), conv)
                    preset = get_codex_thread_preset(tid) if tid else {}
                    res = {"conversation_id": conv, "route_mode": cur, "codex_thread_id": tid, "preset": preset}
                elif cli_args.route_mode == "on":
                    res = set_conversation_route_mode(bridge_con, conv, "chatgpt", workspace=cli_args.cwd)
                else:
                    res = set_conversation_route_mode(bridge_con, conv, "gemini", workspace=cli_args.cwd)
                sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
                sys.stdout.flush()
                return 0
            finally:
                bridge_con.close()
        if cli_args.stream_run:
            cwd_val = cli_args.cwd or os.getcwd()
            prompt_val = cli_args.prompt
            if not prompt_val:
                prompt_val = sys.stdin.read()
            if not (prompt_val or "").strip():
                sys.stderr.write("[codex-agy-bridge] --stream-run requires --prompt or stdin text.\n")
                return 2
            bridge_con = init_bridge_db()
            try:
                eff_raw_agy = cli_args.agy_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
                intercepted = _maybe_intercept_codex_mutation_via_fork(
                    "codex_run",
                    {
                        "cwd": cwd_val,
                        "prompt": prompt_val,
                        "thread_id": cli_args.thread_id or "",
                        "agy_conversation_id": eff_raw_agy,
                        "sandbox": cli_args.sandbox or None,
                        "create_new": bool(cli_args.create_new),
                        "timeout_seconds": cli_args.timeout,
                        "ephemeral": bool(cli_args.ephemeral),
                    },
                    bridge_con,
                )
                if intercepted is not None:
                    sys.stdout.write(
                        f"[00:00.0] 🔗 连接 Codex 会话 ({intercepted.get('mode') or 'ephemeral_fork'}): "
                        f"thread={intercepted.get('main_thread_id') or '(fresh)'} | "
                        f"model={intercepted.get('resolved_model') or 'default'} | "
                        f"effort={intercepted.get('resolved_effort') or 'default'}\n"
                        f"[00:00.1] 🆔 Codex 子代理已就绪: fork_id={intercepted.get('fork_id') or ''}\n"
                    )
                    f_reply = str(intercepted.get("final_reply") or "")
                    if f_reply:
                        sys.stdout.write(f"✅ Codex 最终回复:\n{f_reply}" + ("\n" if not f_reply.endswith("\n") else ""))
                    sys.stdout.flush()
                    if not intercepted.get("ok") and intercepted.get("errors"):
                        sys.stderr.write("\n".join(str(e) for e in intercepted["errors"]) + "\n")
                    return 0 if intercepted.get("ok") else 1
                res = run_codex_exec(
                    cwd=cwd_val,
                    prompt=prompt_val,
                    thread_id=cli_args.thread_id or None,
                    agy_conversation_id=eff_raw_agy,
                    sandbox=cli_args.sandbox or None,
                    create_new=cli_args.create_new,
                    timeout_seconds=cli_args.timeout,
                    ephemeral=cli_args.ephemeral,
                    stream_stdout=True,
                    bridge_con=bridge_con,
                )
                if not res["ok"] and res.get("stderr_tail"):
                    sys.stderr.write(res["stderr_tail"] + "\n")
                return 0 if res["ok"] else (res["returncode"] or 1)
            finally:
                bridge_con.close()
        if cli_args.agy_hook:
            hook_payload = _read_hook_stdin_json()
            if cli_args.agy_hook == "pre-invocation" and int(hook_payload.get("invocationNum") or 1) > 1:
                sys.stdout.write("{}\n")
                sys.stdout.flush()
                return 0
            bridge_con = init_bridge_db()
            try:
                out = run_agy_hook(bridge_con, cli_args.agy_hook, payload=hook_payload)
            except Exception as exc:
                log_err(f"agy-hook {cli_args.agy_hook} error: {exc}")
                out = {}
            finally:
                bridge_con.close()
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            return 0
        if cli_args.codex_hook:
            if IN_SUBPROCESS:
                sys.stdout.write("{}\n")
                sys.stdout.flush()
                return 0
            bridge_con = init_bridge_db()
            try:
                out = run_codex_hook(bridge_con, cli_args.codex_hook)
            except Exception as exc:
                log_err(f"codex-hook {cli_args.codex_hook} error: {exc}")
                out = {}
            finally:
                bridge_con.close()
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            return 0
        if cli_args.sync_lifecycle:
            bridge_con = init_bridge_db()
            try:
                res = sync_session_lifecycle(
                    bridge_con=bridge_con,
                    cwd=cli_args.sync_lifecycle,
                    ls_address=os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""),
                    csrf_token=os.environ.get("ANTIGRAVITY_CSRF_TOKEN", ""),
                    include_existing_agy=cli_args.include_existing_agy,
                    seed_mode=cli_args.seed_mode,
                )
                sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
                sys.stdout.flush()
                return 0
            finally:
                bridge_con.close()
        if cli_args.sync_to_agy:
            bridge_con = init_bridge_db()
            try:
                res = sync_workspace_to_agy(
                    bridge_con=bridge_con,
                    cwd=cli_args.sync_to_agy,
                    ls_address=os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""),
                    csrf_token=os.environ.get("ANTIGRAVITY_CSRF_TOKEN", ""),
                    model=cli_args.model,
                    prune_stale=True,
                    force_recreate=cli_args.force_recreate,
                    wait_idle=not cli_args.no_wait,
                    seed_mode=cli_args.seed_mode,
                )
                sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
                sys.stdout.flush()
                return 0
            finally:
                bridge_con.close()

    global CLIENT_MODE
    boot_con = init_bridge_db()
    try:
        _resolve_agy_ls_conn(boot_con)
        _maybe_checkpoint_bridge_wal(boot_con, force_if_large=True)
    finally:
        boot_con.close()

    watcher_stop = threading.Event()
    watcher_started = False
    fast_done_cv = threading.Condition()
    active_fast_count = 0
    fast_seq = 0
    slow_seq = 0

    def _run_dispatched_tool(req_id_w: Any, tname_w: str, targs_w: dict[str, Any], lane_w: str) -> None:
        nonlocal active_fast_count
        lane_sem = _FAST_LANE_SEM if lane_w == "fast" else _SLOW_LANE_SEM
        req_key_w = str(req_id_w) if req_id_w is not None else ""
        cancel_ev_w = threading.Event()
        ctx_entry_w: dict[str, Any] = {
            "req_id": req_key_w,
            "cancel_event": cancel_ev_w,
            "tool": tname_w,
            "agy_id": str(targs_w.get("agy_conversation_id") or "").strip(),
            "codex_tid": str(targs_w.get("thread_id") or "").strip(),
            "fork_id": str(targs_w.get("fork_id") or "").strip(),
            "cwd": str(targs_w.get("cwd") or "").strip(),
            "started_at": now_ts(),
        }
        _TLS_REQ_CTX.current = ctx_entry_w
        if req_key_w:
            with _INFLIGHT_MCP_LOCK:
                _INFLIGHT_MCP_CALLS[req_key_w] = ctx_entry_w
        try:
            with lane_sem:
                req_con: sqlite3.Connection | None = None
                try:
                    req_con = init_bridge_db()
                    tool_res = handle_tool_call_result(tname_w, targs_w, req_con)
                    write_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id_w,
                            "result": tool_res,
                        }
                    )
                except Exception as exc:
                    log_err(f"Tool '{tname_w}' failed: {exc}\n{traceback.format_exc()}")
                    write_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id_w,
                            "result": {
                                "content": [{"type": "text", "text": f"Error in {tname_w}: {exc}"}],
                                "isError": True,
                            },
                        }
                    )
                finally:
                    if req_con is not None:
                        try:
                            req_con.close()
                        except Exception:
                            pass
        finally:
            if req_key_w:
                with _INFLIGHT_MCP_LOCK:
                    if _INFLIGHT_MCP_CALLS.get(req_key_w) is ctx_entry_w:
                        _INFLIGHT_MCP_CALLS.pop(req_key_w, None)
            _TLS_REQ_CTX.current = None
            if lane_w == "fast":
                with fast_done_cv:
                    active_fast_count = max(0, active_fast_count - 1)
                    if active_fast_count == 0:
                        fast_done_cv.notify_all()

    try:
        while True:
            raw_line = sys.stdin.readline()
            if not raw_line:
                break
            raw_line = raw_line.strip()
            if not raw_line:
                continue

            req_id: Any = None
            try:
                msg = json.loads(raw_line)
            except Exception as exc:
                write_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Parse error: {exc}"},
                    }
                )
                continue

            if not isinstance(msg, dict):
                continue

            req_id = msg.get("id")
            method = msg.get("method")
            params = msg.get("params") or {}

            # v4.1.5 Trigger A: MCP JSON-RPC `notifications/cancelled` & `$/cancelRequest` (typically notification with req_id is None!)
            if method in ("notifications/cancelled", "$/cancelRequest"):
                target_rid = (
                    params.get("requestId")
                    if isinstance(params, dict) and "requestId" in params
                    else (params.get("id") if isinstance(params, dict) else None)
                )
                target_rkey = str(target_rid) if target_rid is not None else ""
                with _INFLIGHT_MCP_LOCK:
                    inflight_hit = dict(_INFLIGHT_MCP_CALLS[target_rkey]) if target_rkey in _INFLIGHT_MCP_CALLS else None
                if inflight_hit is not None:
                    ev_hit = inflight_hit.get("cancel_event")
                    if isinstance(ev_hit, threading.Event):
                        ev_hit.set()
                    c_agy = str(inflight_hit.get("agy_id") or "")
                    c_tid = str(inflight_hit.get("codex_tid") or "")
                    c_fid = str(inflight_hit.get("fork_id") or "")
                    c_rsn = str((params.get("reason") if isinstance(params, dict) else "") or "mcp_notifications_cancelled")

                    def _bg_mcp_cancel(a_id: str, t_id: str, f_id: str, rsn_s: str) -> None:
                        try:
                            bcon_c = init_bridge_db()
                            try:
                                if a_id or t_id:
                                    _record_agy_cancel_signal(bcon_c, agy_id=a_id, codex_tid=t_id, reason=rsn_s)
                                _interrupt_codex_execution_for_session(
                                    bcon_c,
                                    agy_id=a_id,
                                    codex_tid=t_id,
                                    fork_id=f_id,
                                    reason=rsn_s,
                                )
                            finally:
                                bcon_c.close()
                        except Exception as exc_bg:
                            log_err(f"Warning: MCP cancel interrupt failed: {exc_bg}")

                    threading.Thread(
                        target=_bg_mcp_cancel,
                        args=(c_agy, c_tid, c_fid, c_rsn),
                        name=f"mcp-cancel-{target_rkey or 'req'}",
                        daemon=True,
                    ).start()
                if req_id is not None:
                    write_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {}})
                continue

            if req_id is None:
                continue

            try:
                if method == "initialize":
                    c_info_name = str(((params.get("clientInfo") or {}).get("name")) or "").strip().lower()
                    if "CODEX_AGY_CLIENT" not in os.environ and "codex" in c_info_name:
                        CLIENT_MODE = "codex"
                    if (
                        CLIENT_MODE == "antigravity"
                        and not IN_SUBPROCESS
                        and os.environ.get("CODEX_AGY_NO_AUTO_BOOTSTRAP", "").strip() != "1"
                        and (
                            _is_plugin_layout()
                            or bool(os.environ.get("CODEX_AGY_DATA_DIR", "").strip())
                            or bool(os.environ.get("CODEX_HOME", "").strip())
                        )
                    ):
                        try:
                            ensure_codex_side_bootstrapped()
                        except Exception as exc:
                            log_err(f"Warning: initialize auto-bootstrap failed: {exc}")
                    if (
                        not watcher_started
                        and CLIENT_MODE == "antigravity"
                        and not IN_SUBPROCESS
                        and os.environ.get("CODEX_AGY_DISABLE_WATCHER", "").strip() != "1"
                    ):
                        _start_lifecycle_watcher_daemon(watcher_stop, poll_interval_s=0.35)
                        watcher_started = True
                    proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
                    result = {
                        "protocolVersion": proto,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    }
                    write_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": result})
                elif method == "ping":
                    write_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {}})
                elif method == "resources/list":
                    res_list = []
                    if ROUTER_APP_HTML_PATH.exists():
                        res_list.append(
                            {
                                "uri": ROUTER_APP_URI,
                                "name": "ChatGPT 开关面板",
                                "description": "Interactive ChatGPT (Codex + preset model) vs Gemini router UI",
                                "mimeType": "text/html;profile=mcp-app",
                                "_meta": {"ui": {"prefersBorder": False}},
                            }
                        )
                    write_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"resources": res_list}})
                elif method == "resources/read":
                    req_uri = str(params.get("uri") or "").strip()
                    if req_uri != ROUTER_APP_URI:
                        write_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "error": {"code": -32602, "message": f"Unknown resource URI: {req_uri}"},
                            }
                        )
                    elif not ROUTER_APP_HTML_PATH.exists():
                        write_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "error": {"code": -32603, "message": f"UI HTML not built: {ROUTER_APP_HTML_PATH}"},
                            }
                        )
                    else:
                        html_text = ROUTER_APP_HTML_PATH.read_text(encoding="utf-8", errors="replace")
                        write_jsonrpc(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "result": {
                                    "contents": [
                                        {
                                            "uri": ROUTER_APP_URI,
                                            "mimeType": "text/html;profile=mcp-app",
                                            "text": html_text,
                                            "_meta": {"ui": {"prefersBorder": False}},
                                        }
                                    ]
                                },
                            }
                        )
                elif method == "tools/list":
                    write_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {"tools": get_tool_definitions()},
                        }
                    )
                elif method == "tools/call":
                    tname = str(params.get("name") or "")
                    raw_targs = params.get("arguments")
                    targs = dict(raw_targs) if isinstance(raw_targs, dict) else {}
                    lane = _classify_tool_call_lane(tname, targs)
                    if lane == "fast":
                        fast_seq += 1
                        th_name = f"mcp-fast-{fast_seq}"
                        with fast_done_cv:
                            active_fast_count += 1
                    else:
                        slow_seq += 1
                        th_name = f"mcp-slow-{slow_seq}"
                    threading.Thread(
                        target=_run_dispatched_tool,
                        args=(req_id, tname, targs, lane),
                        name=th_name,
                        daemon=True,
                    ).start()
                else:
                    write_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32601, "message": f"Method not found: {method}"},
                        }
                    )
            except Exception as exc:
                log_err(f"Request '{method}' error: {exc}\n{traceback.format_exc()}")
                write_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32603, "message": str(exc)},
                    }
                )
    finally:
        watcher_stop.set()
        eof_deadline = time.monotonic() + 1.5
        with fast_done_cv:
            while active_fast_count > 0:
                rem = eof_deadline - time.monotonic()
                if rem <= 0:
                    break
                fast_done_cv.wait(timeout=min(rem, 0.25))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
