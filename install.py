#!/usr/bin/env python3
"""Zero-dependency installer, environment doctor, and clean uninstaller for codex-agy-bridge (v4.2.3).

Usage:
  python install.py               # Install plugin to ~/.gemini/config/plugins/codex-agy-bridge + pair ~/.codex
  python install.py --doctor      # Check Python >= 3.10, node, codex CLI, ~/.codex, and plugin bundle integrity
  python install.py --uninstall   # Cleanly remove ~/.codex bridge entries and uninstall plugin directory
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path
from typing import Any

PLUGIN_NAME = "codex-agy-bridge"
REPO_ROOT = Path(__file__).resolve().parent

IGNORE_NAMES = {
    ".git",
    ".github",
    "__pycache__",
    "node_modules",
    "tests",
    "transcripts",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".DS_Store",
    "Thumbs.db",
}
IGNORE_SUFFIXES = (".pyc", ".pyo", ".sqlite", ".sqlite-wal", ".sqlite-shm", ".db", ".lock")


def _resolve_plugins_base_dir() -> Path:
    explicit = os.environ.get("CODEX_AGY_PLUGINS_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".gemini" / "config" / "plugins"


def _resolve_codex_dir() -> Path:
    explicit = os.environ.get("CODEX_HOME", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".codex"


def _resolve_data_dir() -> Path:
    explicit = os.environ.get("CODEX_AGY_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    home = Path.home()
    for sub in ("antigravity", "antigravity-ide", "antigravity-cli"):
        cand = home / ".gemini" / sub
        if cand.exists():
            return cand / PLUGIN_NAME
    return home / ".gemini" / "antigravity" / PLUGIN_NAME


def _find_node() -> str:
    found = shutil.which("node")
    if found:
        return found
    home = Path.home()
    if os.name == "nt":
        for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(k, "").strip()
            if base and (Path(base) / "nodejs" / "node.exe").exists():
                return str(Path(base) / "nodejs" / "node.exe")
    else:
        for p in (
            Path("/opt/homebrew/bin/node"),
            Path("/usr/local/bin/node"),
            home / ".volta" / "bin" / "node",
            home / ".local" / "bin" / "node",
            Path("/usr/bin/node"),
        ):
            if p.exists():
                return str(p)
    return ""


def _version_sort_key(path_obj: Path) -> tuple[Any, ...]:
    nums = [int(m) for m in re.findall(r"\d+", str(path_obj))]
    return (tuple(nums), str(path_obj).lower())


def _safe_glob(base_dir: Path, pattern: str) -> list[Path]:
    if not base_dir.exists():
        return []
    try:
        return list(base_dir.glob(pattern))
    except OSError:
        return []


def _find_codex() -> str:
    explicit = os.environ.get("CODEX_CLI_PATH", "").strip()
    if explicit and Path(explicit).expanduser().exists():
        return str(Path(explicit).expanduser())
    found = shutil.which("codex")
    if found:
        return found
    home = Path.home()
    if os.name == "nt":
        candidates: list[Path] = []
        daemon_rel = _resolve_codex_dir() / "packages" / "app-server-daemon" / "releases"
        candidates.extend(sorted(_safe_glob(daemon_rel, "*/bin/codex.exe"), key=_version_sort_key, reverse=True))
        wb_root = home / "Applications" / "Workbench"
        candidates.extend(sorted(_safe_glob(wb_root, "*/app/resources/codex.exe"), key=_version_sort_key, reverse=True))
        for pf_k in ("ProgramW6432", "ProgramFiles"):
            pf = os.environ.get(pf_k, "").strip()
            if pf:
                candidates.extend(
                    sorted(
                        _safe_glob(Path(pf) / "WindowsApps", "OpenAI.Codex_*/app/resources/codex.exe"),
                        key=_version_sort_key,
                        reverse=True,
                    )
                )
        la = os.environ.get("LOCALAPPDATA", "").strip()
        if la:
            for app_name in ("Codex", "ChatGPT"):
                candidates.append(Path(la) / "Programs" / app_name / "resources" / "codex.exe")
        for cand in candidates:
            try:
                if cand.exists():
                    return str(cand)
            except OSError:
                continue
    else:
        daemon_posix = sorted(
            _safe_glob(_resolve_codex_dir() / "packages" / "app-server-daemon" / "releases", "*/bin/codex"),
            key=_version_sort_key,
            reverse=True,
        )
        for p in (
            *daemon_posix,
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
            Path("/Applications/Codex.app/Contents/Resources/codex"),
            Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
            home / ".local" / "bin" / "codex",
            Path("/snap/bin/codex"),
        ):
            if p.exists():
                return str(p)
    return ""


def _version_of(cmd: str) -> str:
    if not cmd:
        return ""
    try:
        cp = subprocess.run(
            [cmd, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if cp.returncode != 0:
            return ""
        out = (cp.stdout or cp.stderr or "").strip()
        return out.splitlines()[0].strip() if out else ""
    except Exception:
        return ""


def _check_zstd_support() -> dict[str, Any]:
    """Detect runtime support for zstd-compressed rollout segments."""
    try:
        from compression import zstd as _stdlib_zstd  # type: ignore[import-not-found]  # noqa: F401
        return {"ok": True, "backend": "python-stdlib-compression.zstd"}
    except Exception:
        pass
    try:
        import zstandard as _zstd_pkg  # type: ignore[import-not-found]  # noqa: F401
        return {"ok": True, "backend": "zstandard"}
    except Exception:
        pass
    zstd_bin = shutil.which("zstd") or ""
    if zstd_bin:
        return {"ok": True, "backend": f"zstd-cli:{zstd_bin}"}
    return {"ok": False, "backend": ""}


def run_doctor() -> int:
    py_ok = sys.version_info >= (3, 10)
    node_path = _find_node()
    node_ver = _version_of(node_path) if node_path else ""
    codex_path = _find_codex()
    codex_ver = _version_of(codex_path) if codex_path else ""
    zstd_info = _check_zstd_support()
    codex_dir = _resolve_codex_dir()
    data_dir = _resolve_data_dir()

    required_files = [
        REPO_ROOT / "plugin.json",
        REPO_ROOT / "mcp_config.json",
        REPO_ROOT / "hooks.json",
        REPO_ROOT / "assets" / "logo.svg",
        REPO_ROOT / "bin" / "launch.mjs",
        REPO_ROOT / "bin" / "run-bridge",
        REPO_ROOT / "bin" / "run-bridge.cmd",
        REPO_ROOT / "bin" / "server.py",
        REPO_ROOT / "ui" / "router_app.html",
        REPO_ROOT / "skills" / "codex-agy-bridge" / "SKILL.md",
        REPO_ROOT / "skills" / "chatgpt" / "SKILL.md",
    ]
    missing_files = [str(p.relative_to(REPO_ROOT)) for p in required_files if not p.exists()]

    node_ok = bool(node_path and node_ver)
    codex_ok = bool(codex_path and codex_ver)
    report: dict[str, Any] = {
        "ok": bool(py_ok and node_ok and codex_ok and not missing_files),
        "plugin": PLUGIN_NAME,
        "version": "4.2.3",
        "checks": {
            "python": {
                "ok": py_ok,
                "executable": sys.executable,
                "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            },
            "node": {
                "ok": node_ok,
                "executable": node_path,
                "version": node_ver,
            },
            "codex_cli": {
                "ok": codex_ok,
                "executable": codex_path,
                "version": codex_ver,
            },
            "zstd": zstd_info,
            "codex_home": {
                "path": str(codex_dir),
                "exists": codex_dir.exists(),
                "has_config_toml": (codex_dir / "config.toml").exists(),
                "has_hooks_json": (codex_dir / "hooks.json").exists(),
            },
            "data_dir": {
                "path": str(data_dir),
                "exists": data_dir.exists(),
            },
            "bundle": {
                "ok": not missing_files,
                "missing": missing_files,
            },
        },
    }
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()
    return 0 if report["ok"] else 1


def _validate_managed_target_dir(target: Path, allow_missing: bool = True, require_plugin_manifest: bool = False) -> None:
    resolved = target.resolve()
    if resolved == REPO_ROOT.resolve():
        raise ValueError(f"Refusing to overwrite/delete repository root: {resolved}")
    home_res = Path.home().resolve()
    if resolved == home_res or resolved == resolved.parent or resolved in home_res.parents:
        raise ValueError(f"Refusing unsafe directory target: {resolved}")
    if target.is_symlink():
        raise ValueError(f"Refusing symlink directory target: {target}")
    if not target.exists():
        if not allow_missing:
            raise ValueError(f"Target directory does not exist: {target}")
        return
    if require_plugin_manifest:
        pjson = target / "plugin.json"
        if not pjson.is_file():
            raise ValueError(f"Refusing destructive operation: {target} has no plugin.json ownership marker")
        try:
            obj = json.loads(pjson.read_text(encoding="utf-8", errors="replace"))
            if str(obj.get("name") or "") != PLUGIN_NAME:
                raise ValueError(f"Refusing destructive operation: {target} belongs to plugin '{obj.get('name')}'")
        except Exception as exc:
            if isinstance(exc, ValueError):
                raise
            raise ValueError(f"Invalid plugin manifest in target directory {target}: {exc}") from exc


_BRIDGE_MANAGED_DATA_NAMES = frozenset(
    {
        "bridge_state.sqlite",
        "bridge_state.sqlite-wal",
        "bridge_state.sqlite-shm",
        "bridge_state.sqlite-journal",
        ".bridge_data_owner.json",
        ".bridge_db_migrate.lock",
        ".lifecycle_sync.lock",
        ".codex_bootstrap_stamp.json",
        ".python_runtime.json",
        ".router-language",
        "transcripts",
    }
)


_BRIDGE_TRANSCRIPT_FILENAME_RE = re.compile(
    r"^(?:(?:agy_|live_stream_|pending_for_codex_)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|live_stream_(?:new|latest))\.md$",
    re.IGNORECASE,
)


def _is_exclusively_bridge_data_dir(target: Path) -> bool:
    if not target.exists():
        return True
    if target.is_symlink() or not target.is_dir():
        return False
    try:
        entries = list(target.iterdir())
    except OSError:
        return False
    for entry in entries:
        if entry.is_symlink() or entry.name not in _BRIDGE_MANAGED_DATA_NAMES:
            return False
        if entry.name == "transcripts":
            if not entry.is_dir():
                return False
            try:
                for sub in entry.iterdir():
                    if sub.is_symlink() or not sub.is_file() or not _BRIDGE_TRANSCRIPT_FILENAME_RE.match(sub.name):
                        return False
            except OSError:
                return False
        elif not entry.is_file():
            return False
    return True


def _validate_managed_data_dir(target: Path) -> None:
    _validate_managed_target_dir(target, allow_missing=True, require_plugin_manifest=False)
    if not target.exists():
        return
    has_owner_marker = False
    owner_file = target / ".bridge_data_owner.json"
    if owner_file.is_file():
        try:
            owner_obj = json.loads(owner_file.read_text(encoding="utf-8", errors="replace"))
            if str(owner_obj.get("plugin") or "") == PLUGIN_NAME:
                has_owner_marker = True
            else:
                raise ValueError(
                    f"Refusing --purge-data: {target} belongs to plugin '{owner_obj.get('plugin')}'"
                )
        except Exception as exc:
            if isinstance(exc, ValueError):
                raise
            raise ValueError(f"Invalid bridge ownership marker in {target}: {exc}") from exc
    if not has_owner_marker:
        stamp_file = target / ".codex_bootstrap_stamp.json"
        if stamp_file.is_file():
            try:
                st_obj = json.loads(stamp_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(st_obj, dict) and isinstance(st_obj.get("key"), list) and ("version" in st_obj or "updated_at" in st_obj):
                    has_owner_marker = True
            except Exception:
                pass
    if not has_owner_marker:
        db_file = target / "bridge_state.sqlite"
        if db_file.is_file():
            try:
                con = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=2.0)
                try:
                    row = con.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agy_mirrors' LIMIT 1"
                    ).fetchone()
                    if row is not None:
                        has_owner_marker = True
                finally:
                    con.close()
            except Exception:
                pass
    if not has_owner_marker:
        raise ValueError(
            f"Refusing --purge-data: {target} lacks .bridge_data_owner.json or bridge_state.sqlite ownership marker"
        )
    if not _is_exclusively_bridge_data_dir(target):
        raise ValueError(
            f"Refusing --purge-data on mixed-purpose directory {target}: contains non-bridge user files"
        )


def _copy_plugin_bundle(src_root: Path, dst_root: Path) -> None:
    if src_root.resolve() == dst_root.resolve():
        return
    _validate_managed_target_dir(dst_root, allow_missing=True, require_plugin_manifest=True)
    dst_root.parent.mkdir(parents=True, exist_ok=True)

    def _ignore(dirpath: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for n in names:
            if n in IGNORE_NAMES or n.startswith(".codex_bootstrap") or n.startswith(".python_runtime"):
                ignored.add(n)
            elif n.endswith(IGNORE_SUFFIXES):
                ignored.add(n)
        return ignored

    stage_dir = dst_root.parent / f".{dst_root.name}.stage_{os.getpid()}"
    backup_dir = dst_root.parent / f".{dst_root.name}.bak_{os.getpid()}"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    shutil.copytree(src_root, stage_dir, ignore=_ignore)
    moved_backup = False
    try:
        if dst_root.exists():
            os.replace(str(dst_root), str(backup_dir))
            moved_backup = True
        os.replace(str(stage_dir), str(dst_root))
        if moved_backup and backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    except Exception:
        if moved_backup and backup_dir.exists() and not dst_root.exists():
            try:
                os.replace(str(backup_dir), str(dst_root))
            except OSError:
                pass
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    # Ensure POSIX executable bits on launcher scripts
    for rel in ("bin/run-bridge", "bin/launch.mjs", "bin/server.py"):
        target = dst_root / rel
        if target.exists():
            try:
                cur_mode = target.stat().st_mode
                target.chmod(cur_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            except OSError:
                pass


def run_install(target_dir_override: str = "", skip_codex_bootstrap: bool = False) -> int:
    if sys.version_info < (3, 10):
        sys.stderr.write("[codex-agy-bridge] Error: Python 3.10+ is required.\n")
        return 1

    if target_dir_override:
        install_dir = Path(target_dir_override).expanduser()
    else:
        install_dir = _resolve_plugins_base_dir() / PLUGIN_NAME

    _copy_plugin_bundle(REPO_ROOT, install_dir)
    installed_server_py = install_dir / "bin" / "server.py"

    bootstrap_res: dict[str, Any] = {"skipped": True}
    if not skip_codex_bootstrap:
        cp = subprocess.run(
            [sys.executable, "-B", "-u", str(installed_server_py), "--bootstrap-codex"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        if cp.returncode != 0:
            raise RuntimeError(f"--bootstrap-codex failed ({cp.returncode}): {cp.stderr or cp.stdout}")
        try:
            bootstrap_res = json.loads(cp.stdout)
        except Exception:
            bootstrap_res = {"raw": cp.stdout.strip()}

    dir_slug = install_dir.name
    sys.stdout.write(
        f"✅ Installed {PLUGIN_NAME} v4.2.3 to: {install_dir}\n"
        f"🔗 Manage or toggle in Antigravity Customizations: [{PLUGIN_NAME}](customization://{dir_slug})\n"
        f"🔄 Codex pairing status: {json.dumps(bootstrap_res, ensure_ascii=False)}\n"
        "ℹ️ Note: If migrating from a legacy standalone setup, remove duplicate codex-agy-bridge entries from "
        "~/.gemini/config/mcp_config.json and ~/.gemini/config/hooks.json so only the plugin bundle runs.\n"
    )
    sys.stdout.flush()
    return 0


def run_uninstall(target_dir_override: str = "", purge_data: bool = False) -> int:
    if target_dir_override:
        install_dir = Path(target_dir_override).expanduser()
    else:
        install_dir = _resolve_plugins_base_dir() / PLUGIN_NAME

    if install_dir.exists() and install_dir.resolve() != REPO_ROOT.resolve():
        _validate_managed_target_dir(install_dir, allow_missing=True, require_plugin_manifest=True)
    elif install_dir.is_symlink():
        _validate_managed_target_dir(install_dir, allow_missing=True, require_plugin_manifest=False)

    data_dir = _resolve_data_dir()
    if purge_data and data_dir.resolve() != REPO_ROOT.resolve():
        _validate_managed_data_dir(data_dir)

    server_py = (
        install_dir / "bin" / "server.py"
        if (install_dir / "bin" / "server.py").exists()
        else (REPO_ROOT / "bin" / "server.py")
    )

    codex_res: dict[str, Any] = {}
    if server_py.exists():
        cp = subprocess.run(
            [sys.executable, "-B", "-u", str(server_py), "--uninstall-codex"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        if cp.returncode != 0:
            raise RuntimeError(f"--uninstall-codex failed ({cp.returncode}): {cp.stderr or cp.stdout}")
        if cp.stdout.strip():
            try:
                codex_res = json.loads(cp.stdout)
            except Exception:
                codex_res = {"raw": cp.stdout.strip()}

    removed_plugin_dir = False
    if install_dir.exists() and install_dir.resolve() != REPO_ROOT.resolve():
        shutil.rmtree(install_dir)
        removed_plugin_dir = True

    removed_data_dir = False
    if purge_data and data_dir.exists() and data_dir.resolve() != REPO_ROOT.resolve():
        shutil.rmtree(data_dir)
        removed_data_dir = True

    summary = {
        "ok": True,
        "codex_uninstalled": codex_res,
        "removed_plugin_dir": removed_plugin_dir,
        "plugin_dir": str(install_dir),
        "removed_data_dir": removed_data_dir,
        "customization_link": f"[{PLUGIN_NAME}](customization://{install_dir.name})",
    }
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="codex-agy-bridge v4.2.3 installer & doctor")
    parser.add_argument("--doctor", action="store_true", help="Inspect Python, Node.js, Codex CLI, and bundle health")
    parser.add_argument("--uninstall", action="store_true", help="Cleanly remove ~/.codex pairing and plugin copy")
    parser.add_argument("--purge-data", action="store_true", help="Also remove external runtime state directory on --uninstall")
    parser.add_argument("--target-dir", default="", help="Custom target plugin directory override")
    parser.add_argument("--skip-codex-bootstrap", action="store_true", help="Skip ~/.codex pairing during install")
    args = parser.parse_args()

    if args.doctor:
        return run_doctor()
    if args.uninstall:
        return run_uninstall(target_dir_override=args.target_dir, purge_data=args.purge_data)
    return run_install(target_dir_override=args.target_dir, skip_codex_bootstrap=args.skip_codex_bootstrap)


if __name__ == "__main__":
    raise SystemExit(main())
