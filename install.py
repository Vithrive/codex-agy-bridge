#!/usr/bin/env python3
"""Zero-dependency installer, environment doctor, and clean uninstaller for codex-agy-bridge (v4.1.0).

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
import shutil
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


def _find_codex() -> str:
    explicit = os.environ.get("CODEX_CLI_PATH", "").strip()
    if explicit and Path(explicit).expanduser().exists():
        return str(Path(explicit).expanduser())
    found = shutil.which("codex")
    if found:
        return found
    home = Path.home()
    if os.name == "nt":
        wb_root = home / "Applications" / "Workbench"
        if wb_root.exists():
            matches = sorted(wb_root.glob("*/app/resources/codex.exe"), reverse=True)
            if matches:
                return str(matches[0])
        la = os.environ.get("LOCALAPPDATA", "").strip()
        if la:
            for app_name in ("Codex", "ChatGPT"):
                cand = Path(la) / "Programs" / app_name / "resources" / "codex.exe"
                if cand.exists():
                    return str(cand)
    else:
        for p in (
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
        out = (cp.stdout or cp.stderr or "").strip()
        return out.splitlines()[0].strip() if out else ""
    except Exception:
        return ""


def run_doctor() -> int:
    py_ok = sys.version_info >= (3, 10)
    node_path = _find_node()
    codex_path = _find_codex()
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

    report: dict[str, Any] = {
        "ok": bool(py_ok and not missing_files),
        "plugin": PLUGIN_NAME,
        "version": "4.1.0",
        "checks": {
            "python": {
                "ok": py_ok,
                "executable": sys.executable,
                "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            },
            "node": {
                "ok": bool(node_path),
                "executable": node_path,
                "version": _version_of(node_path) if node_path else "",
            },
            "codex_cli": {
                "ok": bool(codex_path),
                "executable": codex_path,
                "version": _version_of(codex_path) if codex_path else "",
            },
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


def _copy_plugin_bundle(src_root: Path, dst_root: Path) -> None:
    if src_root.resolve() == dst_root.resolve():
        return
    dst_root.parent.mkdir(parents=True, exist_ok=True)
    if dst_root.exists():
        shutil.rmtree(dst_root)

    def _ignore(dirpath: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for n in names:
            if n in IGNORE_NAMES or n.startswith(".codex_bootstrap") or n.startswith(".python_runtime"):
                ignored.add(n)
            elif n.endswith(IGNORE_SUFFIXES):
                ignored.add(n)
        return ignored

    shutil.copytree(src_root, dst_root, ignore=_ignore)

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
            sys.stderr.write(f"[codex-agy-bridge] Warning: --bootstrap-codex exited {cp.returncode}: {cp.stderr}\n")
        else:
            try:
                bootstrap_res = json.loads(cp.stdout)
            except Exception:
                bootstrap_res = {"raw": cp.stdout.strip()}

    dir_slug = install_dir.name
    sys.stdout.write(
        f"✅ Installed {PLUGIN_NAME} v4.1.0 to: {install_dir}\n"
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
        if cp.returncode == 0 and cp.stdout.strip():
            try:
                codex_res = json.loads(cp.stdout)
            except Exception:
                codex_res = {"raw": cp.stdout.strip()}

    removed_plugin_dir = False
    if install_dir.exists() and install_dir.resolve() != REPO_ROOT.resolve():
        shutil.rmtree(install_dir)
        removed_plugin_dir = True

    removed_data_dir = False
    data_dir = _resolve_data_dir()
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
    parser = argparse.ArgumentParser(description="codex-agy-bridge v4.1.0 installer & doctor")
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
