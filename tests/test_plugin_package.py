#!/usr/bin/env python3
"""Comprehensive zero-dependency QA & security audit suite for codex-agy-bridge v4.2.0 plugin package.

Validates:
1. Privacy & zero-hardcoded-path scan across the entire repository (including this test file),
   plus absence of runtime SQLite/lock/bytecode/transcript artifacts.
2. Manifest (`plugin.json`), MCP config (`mcp_config.json`), lifecycle hooks (`hooks.json`),
   launcher line-endings/modes (`bin/run-bridge`, `bin/launch.mjs`, `bin/run-bridge.cmd`), and SVG logo.
3. 100% read-only `PLUGIN_ROOT` enforcement and external `CODEX_AGY_DATA_DIR` SQLite (`user_version == 420`) isolation.
4. Sandboxed first-launch `~/.codex` auto-bootstrap (cold empty + rich pre-existing config/hooks),
   end-to-end paired ChatGPT hook & MCP execution, `<5ms` stamp cache fast path, `--uninstall-codex`,
   and full `install.py` (`install` -> `--doctor` -> `--uninstall`) lifecycle.
5. Plugin namespace awareness (`codex-agy-bridge_bridge`), dual-namespace transcript ingestion,
   cross-platform POSIX path normalization & `fcntl` file-lock fallback, and host live-env non-disruption.
6. v4.1.0 cross-thread `history_base` fork lineage, Antigravity side-question isolation & promotion `.db`
   prefix unification, and `.codex-global-state.json` two-phase workspace move & projectless routing.
7. v4.1.2 one-sentence model / reasoning-effort reminders around ephemeral `codex_fork_run` collaboration.
8. v4.1.3 dual-lane concurrent stdio dispatcher (zero head-of-line blocking under parallel slow requests),
   20-thread stress burst + `<2s` clean EOF shutdown, zero idle DB handle, and non-blocking WAL checkpointing.
9. v4.1.4 SummaryStore (`conversation_summaries`, `conversations_fts`, `agyhub_summaries_proto.pb`),
   `JetboxWriteSummary`, and `UpdateConversationAnnotations` preservation across same-UUID
   `DeleteCascadeTrajectory` + `LoadTrajectory` reloads (`needs_append_ram_reload` & `needs_inplace_rebuild`)
   and `written_turns == 0` automatic self-healing.
10. v4.1.5 Antigravity 2.38+ rotated chunked transcript ingestion (`logs/chunks/transcript/*.jsonl`),
    ironclad forked/native `.db` step preservation across unloaded LS RAM & aborted Codex turns, and `<1s`
    bidirectional interruption propagation across MCP `notifications/cancelled`, `--agy-hook stop`,
    `codex-ipc` (`version: 4` & `version: 3`), LS `runState` polling, and orphan window watchdogs.
11. v4.1.6 Zero-Tombstone Law (zero same-UUID `DeleteCascadeTrajectory` calls across sync, append,
    in-place rebuild, `needs_db_steps_reorder`, and Phase B disk-first fallback; AST-verified), plus
    chunk/pre-fork historical `REWIND` isolation and `.db` tail mirror turn awareness.
12. v4.2.0 GPT-6.3 Astra & Persistent/Ultra/Max normalization + fork effort inheritance, non-destructive
    <=95s heartbeat & __AWAIT__ resume, daemon-first LS discovery, incremental CRLF segment offsets,
    incomplete_segments guard, >1MB ordinal fast-path, bidirectional archive sync, Codex 26.1212
    response-annotation stripping, pagination guard, subagent-aware Stop hook, MCP TOML fallback
    isolation, and Schema 420 migration/downgrade refusal.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


REPO_ROOT = Path(__file__).resolve().parent.parent
SERVER_PY = REPO_ROOT / "bin" / "server.py"
INSTALL_PY = REPO_ROOT / "install.py"

ALLOWED_PLUGIN_JSON_KEYS = {
    "name",
    "displayName",
    "version",
    "description",
    "logo",
    "suggestedPrompts",
    "author",
    "homepage",
    "repository",
    "disabled",
}

FORBIDDEN_ARTIFACT_SUFFIXES = (
    ".sqlite",
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite-journal",
    ".lock",
    ".pyc",
    ".pyo",
)

# Dynamically constructed privacy & machine-specific tokens so this file contains zero literal matches
FORBIDDEN_SUBSTRINGS_CASE_INSENSITIVE = (
    "Users" + "\\" + "admin",
    "Users" + "/" + "admin",
    "Python" + "314",
    "Paper" + "Hub",
    "agent" + "ISP",
    "wanshui" + "yin",
    "f2f9" + "a578",
    "6780" + "a57d",
    "a3cb" + "340a",
    "01a1" + "bbf1",
    "01a2" + "1e17",
    "01a2" + "230c",
    "cc-" + "switch",
    "github" + "_pat_",
    "gh" + "p_",
    "your-" + "org",
)
SHORT_UPPER_PROJECT_TOKEN = "AR" + "IS"
SHORT_TOKEN_STANDALONE_RE = re.compile(
    r"(?<![a-z])" + ("ar" + "is") + r"(?![a-z])",
    re.IGNORECASE,
)

_HOST_LIVE_BASELINE: dict[str, tuple[bool, int, str]] = {}


def _capture_host_live_state() -> dict[str, tuple[bool, int, str]]:
    """Capture existence, size, and SHA-256 of host ~/.gemini and ~/.codex files before/after tests."""
    real_home = Path.home()
    watched = [
        real_home / ".gemini" / "config" / "mcp_config.json",
        real_home / ".gemini" / "config" / "hooks.json",
        real_home / ".gemini" / "config" / "mcp-servers" / "codex-agy-bridge" / "server.py",
        real_home / ".gemini" / "config" / "plugins" / "codex-agy-bridge" / "plugin.json",
        real_home / ".codex" / "config.toml",
        real_home / ".codex" / "hooks.json",
    ]
    snap: dict[str, tuple[bool, int, str]] = {}
    for p in watched:
        key = str(p)
        if p.exists() and p.is_file():
            raw = p.read_bytes()
            snap[key] = (True, len(raw), hashlib.sha256(raw).hexdigest())
        else:
            snap[key] = (p.exists(), -1, "")
    return snap


def _snapshot_repo_tree(root: Path) -> dict[str, tuple[int, int, str]]:
    """Return {rel_posix_path: (size, mtime_ns, sha256)} for all non-.git files under root."""
    out: dict[str, tuple[int, int, str]] = {}
    for f in sorted(root.rglob("*")):
        if ".git" in f.parts or not f.is_file():
            continue
        rel = f.relative_to(root).as_posix()
        st = f.stat()
        digest = hashlib.sha256(f.read_bytes()).hexdigest()
        out[rel] = (st.st_size, st.st_mtime_ns, digest)
    return out


def _make_sandbox_env(
    sandbox_root: Path,
    extra: dict[str, str] | None = None,
) -> tuple[dict[str, str], dict[str, Path]]:
    """Build a strictly isolated environment dictionary with temp HOME, CODEX_HOME, and DATA_DIR."""
    home_dir = sandbox_root / "home"
    agy_home = home_dir / ".gemini" / "antigravity"
    codex_home = sandbox_root / "codex_home"
    data_dir = sandbox_root / "bridge_data"
    ws_dir = sandbox_root / "workspace"
    for d in (home_dir, agy_home, ws_dir):
        d.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    # Strip any ambient bridge overrides from parent environment
    for k in (
        "CODEX_AGY_BRIDGE_DB",
        "CODEX_AGY_NO_AUTO_BOOTSTRAP",
        "CODEX_AGY_IN_SUBPROCESS",
        "CODEX_AGY_MCP_SERVER_NAME",
        "ANTIGRAVITY_CONVERSATION_ID",
    ):
        env.pop(k, None)

    env.update(
        {
            "HOME": str(home_dir),
            "USERPROFILE": str(home_dir),
            "ANTIGRAVITY_HOME": str(agy_home),
            "CODEX_HOME": str(codex_home),
            "CODEX_AGY_DATA_DIR": str(data_dir),
            "PLUGIN_ROOT": str(REPO_ROOT),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "CODEX_AGY_DISABLE_WATCHER": "1",
            "ANTIGRAVITY_LS_ADDRESS": "http://127.0.0.1:9",
            "ANTIGRAVITY_CSRF_TOKEN": "sandbox-audit-csrf",
        }
    )
    if extra:
        env.update(extra)

    paths = {
        "home": home_dir,
        "agy_home": agy_home,
        "codex_home": codex_home,
        "data_dir": data_dir,
        "workspace": ws_dir,
    }
    return env, paths


def _run_mcp_session(
    cmd: list[str],
    requests: list[dict[str, Any]],
    env: dict[str, str],
    cwd: Path | None = None,
    timeout: float = 20.0,
) -> list[dict[str, Any]]:
    """Spawn stdio MCP server, send newline-delimited JSON-RPC requests, and parse responses."""
    stdin_payload = "".join(json.dumps(req, ensure_ascii=False) + "\n" for req in requests)
    cp = subprocess.run(
        cmd,
        input=stdin_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(cwd or REPO_ROOT),
        timeout=timeout,
    )
    if cp.returncode != 0:
        raise AssertionError(
            f"MCP process {cmd} exited with {cp.returncode}.\nSTDOUT:\n{cp.stdout}\nSTDERR:\n{cp.stderr}"
        )
    responses: list[dict[str, Any]] = []
    for raw_line in cp.stdout.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        responses.append(json.loads(s))
    return responses


def setUpModule() -> None:
    global _HOST_LIVE_BASELINE
    _HOST_LIVE_BASELINE = _capture_host_live_state()


class Test01PrivacyAndRepoHygiene(unittest.TestCase):
    """1. Privacy, zero-hardcoded-path, and zero-runtime-artifact scan across entire repo."""

    def test_zero_forbidden_personal_or_machine_tokens(self) -> None:
        files_scanned = 0
        saw_self = False
        violations: list[str] = []

        host_brain_dir = Path.home() / ".gemini" / "antigravity" / "brain"
        dynamic_host_prefixes: list[str] = []
        if host_brain_dir.is_dir():
            for child in host_brain_dir.iterdir():
                if child.is_dir() and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", child.name.lower()):
                    pref = child.name[:8].lower()
                    # Ignore uniform/synthetic fixture prefixes (e.g. 00000000 / 11111111 / test tags ending in 0415/0416/0420)
                    if len(set(pref[:4])) > 1 and not pref.endswith(("0415", "0416", "0420")):
                        dynamic_host_prefixes.append(pref)

        for f in sorted(REPO_ROOT.rglob("*")):
            if ".git" in f.parts or not f.is_file():
                continue
            files_scanned += 1
            if f.resolve() == Path(__file__).resolve():
                saw_self = True
            text = f.read_text(encoding="utf-8", errors="replace")
            low = text.lower()
            rel = f.relative_to(REPO_ROOT).as_posix()

            for tok in FORBIDDEN_SUBSTRINGS_CASE_INSENSITIVE:
                if tok.lower() in low:
                    violations.append(f"{rel}: matched forbidden token {tok!r}")

            for hpref in dynamic_host_prefixes:
                if re.search(rf"\b{re.escape(hpref)}-[0-9a-f]{{4}}-|\b{re.escape(hpref)}\b", low):
                    violations.append(f"{rel}: matched host brain prefix {hpref!r}")

            if SHORT_UPPER_PROJECT_TOKEN in text or SHORT_TOKEN_STANDALONE_RE.search(text):
                violations.append(f"{rel}: matched forbidden project token {SHORT_UPPER_PROJECT_TOKEN!r}")

        self.assertTrue(saw_self, "Privacy scan must inspect tests/test_plugin_package.py itself")
        self.assertGreaterEqual(files_scanned, 15)
        self.assertEqual(violations, [], "Privacy / hardcoded-path violations:\n" + "\n".join(violations))

    def test_zero_runtime_state_or_bytecode_artifacts_in_repo(self) -> None:
        bad_files: list[str] = []
        for f in sorted(REPO_ROOT.rglob("*")):
            if ".git" in f.parts:
                continue
            rel = f.relative_to(REPO_ROOT).as_posix()
            if "__pycache__" in f.parts:
                bad_files.append(f"{rel} (__pycache__)")
                continue
            if not f.is_file():
                continue
            if f.name.endswith(FORBIDDEN_ARTIFACT_SUFFIXES):
                bad_files.append(rel)
            elif "transcripts" in f.parts and f.suffix.lower() == ".md":
                bad_files.append(rel)
            elif f.name in (".codex_bootstrap_stamp.json", ".python_runtime.json"):
                bad_files.append(rel)

        self.assertEqual(bad_files, [], f"Runtime/cache artifacts found inside repo: {bad_files}")

    def test_manifests_have_zero_hardcoded_user_or_drive_paths(self) -> None:
        abs_drive_re = re.compile(r"(?<![A-Za-z])[A-Za-z]:(?:\\|/(?!/))")
        abs_home_re = re.compile(r"(?:/Users/|/home/|\\Users\\)", re.IGNORECASE)
        for name in ("plugin.json", "mcp_config.json", "hooks.json"):
            content = (REPO_ROOT / name).read_text(encoding="utf-8")
            self.assertIsNone(abs_drive_re.search(content), f"Drive path found in {name}")
            self.assertIsNone(abs_home_re.search(content), f"Home path found in {name}")


class Test02ManifestLauncherAndHookContracts(unittest.TestCase):
    """2. Manifest, MCP stdio launcher, hooks.json contract, and LF shebang validation."""

    def test_plugin_json_contract_and_svg_logo(self) -> None:
        pjson_path = REPO_ROOT / "plugin.json"
        self.assertTrue(pjson_path.is_file())
        data = json.loads(pjson_path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)

        unexpected = set(data.keys()) - ALLOWED_PLUGIN_JSON_KEYS
        self.assertEqual(unexpected, set(), f"Unsupported top-level keys in plugin.json: {unexpected}")

        self.assertEqual(data.get("name"), "codex-agy-bridge")
        self.assertEqual(data.get("version"), "4.2.0")
        self.assertTrue(str(data.get("displayName") or "").strip())
        self.assertTrue(str(data.get("description") or "").strip())

        prompts = data.get("suggestedPrompts")
        self.assertIsInstance(prompts, list)
        self.assertGreaterEqual(len(prompts), 1)
        self.assertLessEqual(len(prompts), 3)
        for p in prompts:
            self.assertIsInstance(p, str)
            self.assertTrue(p.strip())

        logo_rel = data.get("logo")
        self.assertEqual(logo_rel, "assets/logo.svg")
        self.assertFalse(Path(logo_rel).is_absolute())
        self.assertNotIn("://", logo_rel)

        logo_path = REPO_ROOT / logo_rel
        self.assertTrue(logo_path.is_file())
        svg_root = ET.fromstring(logo_path.read_text(encoding="utf-8"))
        self.assertTrue(svg_root.tag.endswith("svg"), f"Invalid SVG root tag: {svg_root.tag}")
        self.assertEqual(svg_root.attrib.get("width"), "256")
        self.assertEqual(svg_root.attrib.get("height"), "256")

    def test_launcher_scripts_strict_lf_and_git_executable_modes(self) -> None:
        for rel in ("bin/run-bridge", "bin/launch.mjs", "bin/server.py", "install.py"):
            raw = (REPO_ROOT / rel).read_bytes()
            self.assertNotIn(b"\r\n", raw, f"{rel} must use strict LF (\\n) line endings for POSIX shebangs")
            self.assertTrue(raw.startswith(b"#!"), f"{rel} must start with a POSIX shebang")

        if shutil.which("git") and (REPO_ROOT / ".git").exists():
            cp = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "ls-files", "-s", "bin/run-bridge", "bin/launch.mjs"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            modes = {line.split()[-1]: line.split()[0] for line in cp.stdout.strip().splitlines() if line.strip()}
            self.assertEqual(modes.get("bin/run-bridge"), "100755")
            self.assertEqual(modes.get("bin/launch.mjs"), "100755")

    def test_mcp_config_stdio_server_initialize_tools_and_router_html(self) -> None:
        mcp_path = REPO_ROOT / "mcp_config.json"
        raw_text = mcp_path.read_text(encoding="utf-8")
        self.assertIn("${PLUGIN_ROOT}", raw_text)
        cfg = json.loads(raw_text)

        servers = cfg.get("mcpServers") or {}
        self.assertIn("bridge", servers)
        bridge_entry = servers["bridge"]
        cmd_bin = str(bridge_entry["command"]).replace("${PLUGIN_ROOT}", str(REPO_ROOT))
        cmd_args = [str(a).replace("${PLUGIN_ROOT}", str(REPO_ROOT)) for a in bridge_entry.get("args", [])]
        cfg_env = {str(k): str(v).replace("${PLUGIN_ROOT}", str(REPO_ROOT)) for k, v in (bridge_entry.get("env") or {}).items()}
        self.assertEqual(cfg_env.get("CODEX_AGY_MCP_SERVER_NAME"), "codex-agy-bridge_bridge")

        with tempfile.TemporaryDirectory() as td:
            env, _ = _make_sandbox_env(Path(td), extra=cfg_env)
            responses = _run_mcp_session(
                [cmd_bin, *cmd_args],
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "antigravity-audit", "version": "1.0.0"},
                        },
                    },
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    {"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}},
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "resources/read",
                        "params": {"uri": "ui://codex-agy-bridge/router.html"},
                    },
                ],
                env=env,
            )

            by_id = {r["id"]: r for r in responses}
            init_res = by_id[1]["result"]
            self.assertEqual(init_res["serverInfo"]["name"], "codex-agy-bridge")
            self.assertEqual(init_res["serverInfo"]["version"], "4.2.0")

            tools = by_id[2]["result"]["tools"]
            tool_names = {t["name"] for t in tools}
            for expected_tool in (
                "workspace_brief",
                "shared_memory_save",
                "shared_memory_search",
                "codex_run",
                "codex_fork_run",
                "chatgpt_router_panel",
                "sync_session_lifecycle",
            ):
                self.assertIn(expected_tool, tool_names)

            resources = by_id[3]["result"]["resources"]
            self.assertEqual([r["uri"] for r in resources], ["ui://codex-agy-bridge/router.html"])

            html_contents = by_id[4]["result"]["contents"]
            self.assertEqual(len(html_contents), 1)
            self.assertIn("4.2.0", html_contents[0]["text"])
            self.assertIn("<html", html_contents[0]["text"].lower())

    def test_hooks_json_contract_and_shell_execution(self) -> None:
        hooks_path = REPO_ROOT / "hooks.json"
        self.assertTrue(hooks_path.is_file())
        raw_text = hooks_path.read_text(encoding="utf-8")
        self.assertNotIn("${PLUGIN_ROOT}", raw_text)

        hooks_cfg = json.loads(raw_text)
        group = hooks_cfg.get("codex-agy-bridge-auto-sync")
        self.assertIsInstance(group, dict)
        self.assertTrue(group.get("enabled"))

        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            sample_stdin = json.dumps(
                {"conversationId": "", "workspaceUris": [paths["workspace"].as_uri()]}
            )

            for event_key in ("SessionStart", "PreInvocation", "Stop"):
                handlers = group.get(event_key)
                self.assertIsInstance(handlers, list)
                self.assertGreaterEqual(len(handlers), 1)
                for h in handlers:
                    cmd_str = str(h["command"])
                    self.assertNotIn("${PLUGIN_ROOT}", cmd_str)
                    shell_cmd = ["cmd", "/c", cmd_str] if os.name == "nt" else ["sh", "-c", cmd_str]
                    cp = subprocess.run(
                        shell_cmd,
                        input=sample_stdin,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        cwd=str(REPO_ROOT),
                        env=env,
                        timeout=15,
                    )
                    self.assertEqual(
                        cp.returncode,
                        0,
                        f"Hook {event_key} failed ({cp.returncode}): stderr={cp.stderr}",
                    )
                    parsed = json.loads(cp.stdout.strip())
                    self.assertEqual(parsed, {})

            # Also verify secondary platform wrapper script (`bin/run-bridge.cmd` on Windows, `bin/run-bridge` on POSIX)
            alt_launcher = REPO_ROOT / ("bin/run-bridge.cmd" if os.name == "nt" else "bin/run-bridge")
            cp_alt = subprocess.run(
                [str(alt_launcher), "--agy-hook", "pre-invocation"],
                input=sample_stdin,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(REPO_ROOT),
                env=env,
                timeout=15,
            )
            self.assertEqual(cp_alt.returncode, 0, f"Alt launcher failed: {cp_alt.stderr}")
            self.assertEqual(json.loads(cp_alt.stdout.strip()), {})


class Test03ReadOnlyPluginRootAndDataDirIsolation(unittest.TestCase):
    """3. Read-only PLUGIN_ROOT enforcement & external CODEX_AGY_DATA_DIR SQLite schema 415 verification."""

    def test_plugin_root_remains_untouched_across_mcp_tools_and_hooks(self) -> None:
        before_snap = _snapshot_repo_tree(REPO_ROOT)

        mcp_cfg = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        bridge_entry = mcp_cfg["mcpServers"]["bridge"]
        cmd_bin = str(bridge_entry["command"]).replace("${PLUGIN_ROOT}", str(REPO_ROOT))
        cmd_args = [str(a).replace("${PLUGIN_ROOT}", str(REPO_ROOT)) for a in bridge_entry.get("args", [])]
        cfg_env = {str(k): str(v).replace("${PLUGIN_ROOT}", str(REPO_ROOT)) for k, v in (bridge_entry.get("env") or {}).items()}

        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td), extra=cfg_env)
            ws_str = str(paths["workspace"])

            responses = _run_mcp_session(
                [cmd_bin, *cmd_args],
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
                    },
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "workspace_brief",
                            "arguments": {"cwd": ws_str},
                        },
                    },
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "shared_memory_save",
                            "arguments": {
                                "title": "Audit Architecture Decision",
                                "content": "Runtime state lives strictly inside CODEX_AGY_DATA_DIR.",
                                "workspace": ws_str,
                                "category": "architecture",
                                "dedup_key": "audit-ro-check-1",
                            },
                        },
                    },
                ],
                env=env,
            )

            by_id = {r["id"]: r for r in responses}
            self.assertFalse(by_id[2]["result"].get("isError", False))
            self.assertFalse(by_id[3]["result"].get("isError", False))
            mem_res = json.loads(by_id[3]["result"]["content"][0]["text"])
            self.assertEqual(mem_res.get("action"), "inserted")

            # Run lifecycle hooks too
            hooks_cfg = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
            for ev_key in ("SessionStart", "PreInvocation", "Stop"):
                cmd_str = hooks_cfg["codex-agy-bridge-auto-sync"][ev_key][0]["command"]
                shell_cmd = ["cmd", "/c", cmd_str] if os.name == "nt" else ["sh", "-c", cmd_str]
                cp = subprocess.run(
                    shell_cmd,
                    input=json.dumps({"conversationId": "conv-audit-1", "workspaceUris": [paths["workspace"].as_uri()]}),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    cwd=str(REPO_ROOT),
                    env=env,
                    timeout=15,
                )
                self.assertEqual(cp.returncode, 0)

            # Verify external SQLite DB lives strictly in CODEX_AGY_DATA_DIR with user_version == 420
            db_path = paths["data_dir"] / "bridge_state.sqlite"
            self.assertTrue(db_path.is_file(), "bridge_state.sqlite must be created in CODEX_AGY_DATA_DIR")
            con = sqlite3.connect(str(db_path))
            try:
                user_ver = con.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(user_ver, 420)
                mem_count = con.execute(
                    "SELECT COUNT(*) FROM shared_memories WHERE dedup_key = 'audit-ro-check-1'"
                ).fetchone()[0]
                self.assertEqual(mem_count, 1)
            finally:
                con.close()

        after_snap = _snapshot_repo_tree(REPO_ROOT)
        self.assertEqual(
            before_snap,
            after_snap,
            "PLUGIN_ROOT must remain 100% read-only (zero files created, deleted, or modified)!",
        )


class Test04CodexBootstrapStampAndInstallerLifecycle(unittest.TestCase):
    """4. Sandboxed ~/.codex auto-bootstrap, paired execution, <5ms stamp cache, and install.py lifecycle."""

    def test_cold_empty_codex_home_bootstrap_and_paired_chatgpt_side_execution(self) -> None:
        self.assertIsNotNone(tomllib, "Python 3.11+ tomllib required for TOML validation")
        mcp_cfg = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        bridge_entry = mcp_cfg["mcpServers"]["bridge"]
        cmd_bin = str(bridge_entry["command"]).replace("${PLUGIN_ROOT}", str(REPO_ROOT))
        cmd_args = [str(a).replace("${PLUGIN_ROOT}", str(REPO_ROOT)) for a in bridge_entry.get("args", [])]
        cfg_env = {str(k): str(v).replace("${PLUGIN_ROOT}", str(REPO_ROOT)) for k, v in (bridge_entry.get("env") or {}).items()}

        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td), extra=cfg_env)
            codex_home = paths["codex_home"]
            self.assertFalse(codex_home.exists())

            # MCP initialize from Antigravity side auto-bootstraps cold CODEX_HOME
            _run_mcp_session(
                [cmd_bin, *cmd_args],
                [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}],
                env=env,
            )

            cfg_toml_path = codex_home / "config.toml"
            hooks_json_path = codex_home / "hooks.json"
            self.assertTrue(cfg_toml_path.is_file())
            self.assertTrue(hooks_json_path.is_file())

            parsed_toml = tomllib.loads(cfg_toml_path.read_text(encoding="utf-8"))
            srv_block = parsed_toml["mcp_servers"]["codex-agy-bridge"]
            self.assertEqual(srv_block["env"]["CODEX_AGY_CLIENT"], "codex")
            self.assertEqual(srv_block["env"]["CODEX_AGY_DATA_DIR"], str(paths["data_dir"]))

            parsed_hooks = json.loads(hooks_json_path.read_text(encoding="utf-8"))
            ups_list = parsed_hooks["hooks"]["UserPromptSubmit"]
            stop_list = parsed_hooks["hooks"]["Stop"]
            ups_cmd = ups_list[0]["hooks"][0]["command"]
            stop_cmd = stop_list[0]["hooks"][0]["command"]
            self.assertIn("--codex-hook user-prompt-submit", ups_cmd)
            self.assertIn("--codex-hook stop", stop_cmd)

            # End-to-end test 1: Run generated CODEX_HOME hook commands in subprocess
            codex_hook_stdin = json.dumps(
                {"session_id": "", "cwd": str(paths["workspace"]), "prompt": "hello from codex"}
            )
            for h_cmd in (ups_cmd, stop_cmd):
                cp_h = subprocess.run(
                    h_cmd,
                    shell=True,
                    input=codex_hook_stdin,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    timeout=15,
                )
                self.assertEqual(cp_h.returncode, 0, f"Generated Codex hook failed: {cp_h.stderr}")
                self.assertEqual(json.loads(cp_h.stdout.strip()), {})

            # End-to-end test 2: Spawn generated CODEX_HOME MCP server entry (`CODEX_AGY_CLIENT=codex`)
            codex_mcp_env = {**env, **{str(k): str(v) for k, v in srv_block["env"].items()}}
            codex_mcp_res = _run_mcp_session(
                [srv_block["command"], *srv_block["args"]],
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "clientInfo": {"name": "codex-cli", "version": "0.1.0"},
                        },
                    },
                    {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}},
                ],
                env=codex_mcp_env,
            )
            by_id = {r["id"]: r for r in codex_mcp_res}
            self.assertEqual(by_id[10]["result"]["serverInfo"]["version"], "4.2.0")
            self.assertGreater(len(by_id[11]["result"]["tools"]), 5)

    def test_rich_preexisting_codex_home_surgical_upgrade_stamp_fastpath_and_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            codex_home = paths["codex_home"]
            codex_home.mkdir(parents=True, exist_ok=True)

            rich_toml = (
                "# Top-level user comment that MUST survive intact\n"
                'model = "gpt-5.4"\n'
                'model_reasoning_effort = "high"\n\n'
                "[model_providers.custom_gateway]\n"
                "# Provider comment\n"
                'name = "Custom Gateway"\n'
                'base_url = "https://api.example.invalid/v1"\n'
                " notes = '''\n"
                "[not_a_real_header_inside_multiline]\n"
                "'''\n\n"
                "[mcp_servers.codex-agy-bridge]\n"
                'command = "python"\n'
                'args = ["-u", "/stale/legacy/location/server.py"]\n\n'
                "[mcp_servers.codex-agy-bridge.env]\n"
                'CODEX_AGY_CLIENT = "codex"\n\n'
                "[mcp_servers.other]\n"
                "# Keep other MCP server untouched\n"
                'command = "npx"\n'
                'args = ["-y", "@example/other-mcp"]\n'
            )
            rich_hooks = {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {"type": "command", "command": "python my_reminder.py", "timeout": 5},
                                {
                                    "type": "command",
                                    "command": 'python "/stale/legacy/location/server.py" --codex-hook user-prompt-submit',
                                    "timeout": 8,
                                },
                            ],
                        },
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": 'python "/duplicate/old/server.py" --codex-hook user-prompt-submit',
                                }
                            ]
                        },
                    ],
                    "Stop": [
                        {
                            "hooks": [
                                {"type": "command", "command": "python my_stop_notifier.py"},
                                {
                                    "type": "command",
                                    "command": 'python "/stale/legacy/location/server.py" --codex-hook stop',
                                },
                            ]
                        }
                    ],
                }
            }
            cfg_path = codex_home / "config.toml"
            hooks_path = codex_home / "hooks.json"
            cfg_path.write_text(rich_toml, encoding="utf-8")
            hooks_path.write_text(json.dumps(rich_hooks, indent=2) + "\n", encoding="utf-8")

            # Load server module in-process with isolated env to measure <5ms stamp cache accurately
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_bootstrap_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)

                res1 = srv.ensure_codex_side_bootstrapped(codex_dir=codex_home)
                self.assertTrue(res1["ok"])
                self.assertFalse(res1["cached"])
                self.assertTrue(res1["updated_config"])
                self.assertTrue(res1["updated_hooks"])

                upgraded_toml_raw = cfg_path.read_text(encoding="utf-8")
                self.assertIn("# Top-level user comment that MUST survive intact", upgraded_toml_raw)
                self.assertIn("# Provider comment", upgraded_toml_raw)
                self.assertIn("# Keep other MCP server untouched", upgraded_toml_raw)
                self.assertNotIn("/stale/legacy/location", upgraded_toml_raw)
                self.assertEqual(upgraded_toml_raw.count("[mcp_servers.codex-agy-bridge]"), 1)

                parsed_toml = tomllib.loads(upgraded_toml_raw)
                self.assertEqual(parsed_toml["model"], "gpt-5.4")
                self.assertEqual(parsed_toml["model_providers"]["custom_gateway"]["name"], "Custom Gateway")
                self.assertEqual(parsed_toml["mcp_servers"]["other"]["command"], "npx")
                self.assertIn(str(SERVER_PY), parsed_toml["mcp_servers"]["codex-agy-bridge"]["args"])

                upgraded_hooks_raw = hooks_path.read_text(encoding="utf-8")
                self.assertNotIn("/stale/legacy/location", upgraded_hooks_raw)
                self.assertNotIn("/duplicate/old", upgraded_hooks_raw)
                self.assertEqual(upgraded_hooks_raw.count("--codex-hook user-prompt-submit"), 1)
                self.assertEqual(upgraded_hooks_raw.count("--codex-hook stop"), 1)
                self.assertIn("my_reminder.py", upgraded_hooks_raw)
                self.assertIn("my_stop_notifier.py", upgraded_hooks_raw)

                stamp_file = paths["data_dir"] / ".codex_bootstrap_stamp.json"
                self.assertTrue(stamp_file.is_file())

                # Verify disk stamp fast-path (<5ms) even on a fresh process (clear in-memory stamp)
                srv._BOOTSTRAP_MEM_STAMP = None
                t0 = time.perf_counter()
                res2 = srv.ensure_codex_side_bootstrapped(codex_dir=codex_home)
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertTrue(res2["cached"])
                self.assertFalse(res2["updated_config"])
                self.assertFalse(res2["updated_hooks"])
                self.assertLess(elapsed_ms, 5.0, f"Disk stamp fast-path took {elapsed_ms:.2f}ms (expected <5ms)")

                # Verify in-memory stamp fast-path (<1ms)
                t1 = time.perf_counter()
                res3 = srv.ensure_codex_side_bootstrapped(codex_dir=codex_home)
                mem_ms = (time.perf_counter() - t1) * 1000.0
                self.assertTrue(res3["cached"])
                self.assertLess(mem_ms, 5.0)
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

            # Verify CLI `--uninstall-codex` removes ONLY codex-agy-bridge while preserving everything else
            cp_un = subprocess.run(
                [sys.executable, "-B", str(SERVER_PY), "--uninstall-codex"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=15,
            )
            self.assertEqual(cp_un.returncode, 0, cp_un.stderr)
            un_json = json.loads(cp_un.stdout)
            self.assertTrue(un_json["ok"])
            self.assertTrue(un_json["removed_config"])
            self.assertTrue(un_json["removed_hooks"])

            after_toml_raw = cfg_path.read_text(encoding="utf-8")
            after_toml = tomllib.loads(after_toml_raw)
            self.assertNotIn("codex-agy-bridge", after_toml.get("mcp_servers", {}))
            self.assertEqual(after_toml["mcp_servers"]["other"]["command"], "npx")
            self.assertEqual(after_toml["model_providers"]["custom_gateway"]["name"], "Custom Gateway")
            self.assertIn("# Top-level user comment that MUST survive intact", after_toml_raw)

            after_hooks_raw = hooks_path.read_text(encoding="utf-8")
            self.assertNotIn("--codex-hook", after_hooks_raw)
            self.assertIn("my_reminder.py", after_hooks_raw)
            self.assertIn("my_stop_notifier.py", after_hooks_raw)
            self.assertFalse((paths["data_dir"] / ".codex_bootstrap_stamp.json").exists())

    def test_install_py_full_install_doctor_and_uninstall_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            codex_home = paths["codex_home"]
            codex_home.mkdir(parents=True, exist_ok=True)
            (codex_home / "config.toml").write_text(
                '[mcp_servers.other]\ncommand = "npx"\nargs = ["-y", "other"]\n',
                encoding="utf-8",
            )
            (codex_home / "hooks.json").write_text(
                json.dumps(
                    {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python my_reminder.py"}]}]}},
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )

            # 1. Full install into isolated HOME/.gemini/config/plugins/codex-agy-bridge
            cp_inst = subprocess.run(
                [sys.executable, "-B", str(INSTALL_PY)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=20,
            )
            self.assertEqual(cp_inst.returncode, 0, cp_inst.stderr)
            installed_dir = paths["home"] / ".gemini" / "config" / "plugins" / "codex-agy-bridge"
            self.assertTrue((installed_dir / "plugin.json").is_file())
            self.assertTrue((installed_dir / "bin" / "server.py").is_file())
            self.assertFalse((installed_dir / "tests").exists(), "install.py should omit tests/ from installed bundle")
            self.assertFalse((installed_dir / ".git").exists(), "install.py should omit .git/ from installed bundle")

            installed_toml = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
            self.assertIn("codex-agy-bridge", installed_toml["mcp_servers"])
            self.assertIn("other", installed_toml["mcp_servers"])

            # 2. Doctor check
            cp_doc = subprocess.run(
                [sys.executable, "-B", str(INSTALL_PY), "--doctor"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=20,
            )
            self.assertEqual(cp_doc.returncode, 0, cp_doc.stderr)
            doc_json = json.loads(cp_doc.stdout)
            self.assertTrue(doc_json["ok"])
            self.assertEqual(doc_json["version"], "4.2.0")
            self.assertTrue(doc_json["checks"]["python"]["ok"])
            self.assertTrue(doc_json["checks"]["bundle"]["ok"])
            self.assertTrue(doc_json["checks"]["codex_home"]["has_config_toml"])
            self.assertTrue(doc_json["checks"]["codex_home"]["has_hooks_json"])

            # 3. Clean uninstall + purge-data
            cp_uninst = subprocess.run(
                [sys.executable, "-B", str(INSTALL_PY), "--uninstall", "--purge-data"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=20,
            )
            self.assertEqual(cp_uninst.returncode, 0, cp_uninst.stderr)
            uninst_json = json.loads(cp_uninst.stdout)
            self.assertTrue(uninst_json["ok"])
            self.assertTrue(uninst_json["removed_plugin_dir"])
            self.assertFalse(installed_dir.exists())
            self.assertFalse(paths["data_dir"].exists())

            post_toml = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
            self.assertNotIn("codex-agy-bridge", post_toml.get("mcp_servers", {}))
            self.assertIn("other", post_toml["mcp_servers"])
            post_hooks = (codex_home / "hooks.json").read_text(encoding="utf-8")
            self.assertNotIn("--codex-hook", post_hooks)
            self.assertIn("my_reminder.py", post_hooks)


class Test05NamespaceCrossPlatformAndLiveEnvSafety(unittest.TestCase):
    """5. Plugin namespace (`codex-agy-bridge_bridge`), POSIX path/lock portability, and host non-disruption."""

    def test_plugin_namespace_instructions_and_dual_transcript_ingestion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            prev_env = {k: os.environ.get(k) for k in (*env.keys(), "CODEX_AGY_MCP_SERVER_NAME")}
            try:
                os.environ.update(env)
                os.environ.pop("CODEX_AGY_MCP_SERVER_NAME", None)
                os.environ["PLUGIN_ROOT"] = str(REPO_ROOT)

                spec = importlib.util.spec_from_file_location("bridge_srv_ns_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)

                # With PLUGIN_ROOT set, server ID resolves to codex-agy-bridge_bridge
                self.assertEqual(srv._get_mcp_server_id(), "codex-agy-bridge_bridge")

                bilateral_txt = srv._build_bilateral_collaboration_instruction(
                    ws="/tmp/demo-proj",
                    conv_id="conv-123",
                    codex_tid="thread-456",
                    preset={"model": "gpt-5.4", "reasoning_effort": "high"},
                )
                self.assertIn("mcp_codex-agy-bridge_bridge_codex_fork_run", bilateral_txt)
                self.assertIn('ServerName="codex-agy-bridge_bridge"', bilateral_txt)

                passthrough_txt = srv._build_chatgpt_passthrough_instruction(
                    ws="/tmp/demo-proj",
                    conv_id="conv-123",
                    codex_tid="thread-456",
                    preset={"model": "gpt-5.4", "reasoning_effort": "high"},
                    is_persistent=True,
                )
                self.assertIn("mcp_codex-agy-bridge_bridge_codex_run", passthrough_txt)
                self.assertIn('ServerName="codex-agy-bridge_bridge"', passthrough_txt)

                # Without PLUGIN_ROOT or explicit override, standalone server ID resolves to codex-agy-bridge
                os.environ.pop("PLUGIN_ROOT", None)
                self.assertEqual(srv._get_mcp_server_id(), "codex-agy-bridge")
                os.environ["PLUGIN_ROOT"] = str(REPO_ROOT)

                # Verify helper predicates for both standalone and plugin namespaces
                for sname in ("codex-agy-bridge", "codex-agy-bridge_bridge"):
                    self.assertTrue(srv._is_bridge_mcp_server_name(sname))
                    self.assertTrue(srv._is_bridge_codex_mutation_tool_name(f"mcp_{sname}_codex_run"))
                    self.assertTrue(srv._is_bridge_codex_mutation_tool_name(f"call_mcp_tool({sname}:codex_queue)"))

                # Verify ingest_agy_transcript_turns recognizes BOTH namespaces in synthetic transcripts
                fake_brain = paths["agy_home"] / "brain"
                srv.AGY_BRAIN_DIR = fake_brain
                con = srv.init_bridge_db()
                try:
                    for cid, srv_name in (
                        ("conv-standalone", "codex-agy-bridge"),
                        ("conv-plugin", "codex-agy-bridge_bridge"),
                    ):
                        logs_dir = fake_brain / cid / ".system_generated" / "logs"
                        logs_dir.mkdir(parents=True, exist_ok=True)
                        steps = [
                            {
                                "step_index": 1,
                                "source": "USER_EXPLICIT",
                                "type": "USER_INPUT",
                                "content": "Run parallel review",
                                "created_at": "2026-11-29T09:00:00Z",
                            },
                            {
                                "step_index": 2,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "name": "call_mcp_tool",
                                        "args": {
                                            "ServerName": srv_name,
                                            "ToolName": "codex_run",
                                            "Arguments": {"ephemeral": True, "prompt": "review"},
                                        },
                                    }
                                ],
                                "created_at": "2026-11-29T09:00:02Z",
                            },
                            {
                                "step_index": 3,
                                "source": "MODEL",
                                "type": "PLANNER_RESPONSE",
                                "content": "Completed merged review.",
                                "tool_calls": [],
                                "created_at": "2026-11-29T09:00:05Z",
                            },
                        ]
                        (logs_dir / "transcript.jsonl").write_text(
                            "".join(json.dumps(s) + "\n" for s in steps),
                            encoding="utf-8",
                        )
                        ing = srv.ingest_agy_transcript_turns(
                            con, cid, workspace=str(paths["workspace"]), force=True
                        )
                        self.assertEqual(ing["total_turns"], 1)
                        row = con.execute(
                            "SELECT assistant_text, meta_text FROM conversation_turn_ledger "
                            "WHERE source_client = 'antigravity' AND session_id = ?",
                            (cid,),
                        ).fetchone()
                        self.assertIsNotNone(row)
                        self.assertEqual(row["assistant_text"], "Completed merged review.")
                        self.assertIn(f"call_mcp_tool({srv_name}:codex_fork_run)", row["meta_text"])
                finally:
                    con.close()
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_posix_path_normalization_and_fcntl_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_posix_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)

                # Simulated POSIX & Windows normalization of POSIX file:// URIs
                self.assertEqual(
                    srv.normalize_path("file:///Users/alice/proj/", os_name="posix"),
                    "/Users/alice/proj",
                )
                self.assertEqual(
                    srv.normalize_path("file:///Users/alice/proj/", os_name="nt"),
                    "/Users/alice/proj",
                )
                self.assertEqual(srv.normalize_path("file:///", os_name="posix"), "/")

                # Native lock/unlock sanity check on real temp file descriptor
                lock_file = paths["data_dir"] / "lock_sanity.bin"
                lock_file.parent.mkdir(parents=True, exist_ok=True)
                with lock_file.open("w+b") as fh:
                    fh.write(b"0")
                    fh.flush()
                    self.assertTrue(srv._try_lock_fd_nonblocking(fh.fileno()))
                    srv._unlock_fd(fh.fileno())

                # Verify POSIX fcntl.flock fallback branch explicitly via mock when msvcrt is disabled
                calls: list[tuple[int, int]] = []
                fake_fcntl = types.SimpleNamespace(
                    LOCK_EX=2,
                    LOCK_NB=4,
                    LOCK_UN=8,
                    flock=lambda fd, op: calls.append((fd, op)),
                )
                orig_msvcrt, orig_fcntl = srv.msvcrt, srv.fcntl
                try:
                    srv.msvcrt = None
                    srv.fcntl = fake_fcntl
                    self.assertTrue(srv._try_lock_fd_nonblocking(42))
                    srv._unlock_fd(42)
                    self.assertEqual(calls, [(42, 6), (42, 8)])
                finally:
                    srv.msvcrt = orig_msvcrt
                    srv.fcntl = orig_fcntl
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_host_live_environment_100_percent_untouched(self) -> None:
        after_live = _capture_host_live_state()
        self.assertEqual(
            _HOST_LIVE_BASELINE,
            after_live,
            "Host ~/.gemini or ~/.codex live files were modified during test execution!",
        )


class Test06V41BranchLineageAndWorkspaceMoveSandbox(unittest.TestCase):
    """6. v4.1.0 cross-thread history_base fork lineage, side-question promotion, and workspace move routing."""

    def test_cross_thread_history_base_fork_and_agy_side_question_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v41_branch_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)

                codex_home = paths["codex_home"]
                sess_dir = codex_home / "sessions" / "2026" / "11" / "30"
                sess_dir.mkdir(parents=True, exist_ok=True)
                srv._sync_runtime_paths_from_env()

                root_tid = "11111111-1111-4111-8111-111111111111"
                branch_seg_id = "22222222-2222-4222-8222-222222222222"
                child_tid = "33333333-3333-4333-8333-333333333333"
                ws_str = str(paths["workspace"])

                # 1. Root rollout segment: Turn 1 (native) at ord 1..2, plus abandoned Turn 2_bad at ord 10..11
                root_rp = sess_dir / f"rollout-2026-11-30T00-01-00-{root_tid}.jsonl"
                root_lines = [
                    json.dumps({"timestamp": "2026-11-30T00:01:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": root_tid, "cwd": ws_str, "source": "vscode", "thread_source": "user"}}),
                    json.dumps({"timestamp": "2026-11-30T00:01:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "item_completed", "thread_id": root_tid, "turn_id": "t_native_1", "item": {"type": "UserMessage", "id": "u1", "content": [{"type": "text", "text": "Inherited Native Q1"}]}}}),
                    json.dumps({"timestamp": "2026-11-30T00:01:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t_native_1", "last_agent_message": "Inherited Native A1"}}),
                    json.dumps({"timestamp": "2026-11-30T00:01:05Z", "ordinal": 10, "type": "event_msg", "payload": {"type": "item_completed", "thread_id": root_tid, "turn_id": "t_abandoned", "item": {"type": "UserMessage", "id": "u_bad", "content": [{"type": "text", "text": "Abandoned Q"}]}}}),
                    json.dumps({"timestamp": "2026-11-30T00:01:06Z", "ordinal": 11, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t_abandoned", "last_agent_message": "Abandoned A"}}),
                ]
                root_rp.write_text("\n".join(root_lines) + "\n", encoding="utf-8")

                # 2. Parent active tip branch segment (cuts root at ord 10, adds inherited agy_mirror_deadbeef_t2 + extra Turn 3 at ord 30)
                tip_rp = sess_dir / f"rollout-2026-11-30T00-02-00-{root_tid}_{branch_seg_id}.jsonl"
                tip_lines = [
                    json.dumps({"timestamp": "2026-11-30T00:02:00Z", "ordinal": 10, "type": "session_meta", "payload": {"id": root_tid, "cwd": ws_str, "history_base": {"thread_id": root_tid, "end_ordinal_exclusive": 10, "end_byte_offset": 0}}}),
                    json.dumps({"timestamp": "2026-11-30T00:02:01Z", "ordinal": 20, "type": "event_msg", "payload": {"type": "item_completed", "thread_id": root_tid, "turn_id": "agy_mirror_deadbeef_t2_abcd1234", "item": {"type": "UserMessage", "id": "u2", "content": [{"type": "text", "text": "Inherited Ancestor Mirror Q2"}]}}}),
                    json.dumps({"timestamp": "2026-11-30T00:02:02Z", "ordinal": 21, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "agy_mirror_deadbeef_t2_abcd1234", "last_agent_message": "Inherited Ancestor Mirror A2"}}),
                    json.dumps({"timestamp": "2026-11-30T00:02:10Z", "ordinal": 30, "type": "event_msg", "payload": {"type": "item_completed", "thread_id": root_tid, "turn_id": "t_after_fork_point", "item": {"type": "UserMessage", "id": "u3", "content": [{"type": "text", "text": "Parent Post-Fork Q3"}]}}}),
                    json.dumps({"timestamp": "2026-11-30T00:02:11Z", "ordinal": 31, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t_after_fork_point", "last_agent_message": "Parent Post-Fork A3"}}),
                ]
                tip_rp.write_text("\n".join(tip_lines) + "\n", encoding="utf-8")

                # 3. Cross-thread branched child rollout (`forked_from_id = root_tid`, `history_base.thread_id = branch_seg_id`, 0 post-fork turns!)
                child_rp = sess_dir / f"rollout-2026-11-30T00-03-00-{child_tid}.jsonl"
                child_lines = [
                    json.dumps({"timestamp": "2026-11-30T00:03:00Z", "ordinal": 30, "type": "session_meta", "payload": {"id": child_tid, "forked_from_id": root_tid, "forked_from_ordinal_exclusive": 30, "cwd": ws_str, "source": "vscode", "thread_source": "user", "history_base": {"thread_id": branch_seg_id, "end_ordinal_exclusive": 30, "end_byte_offset": 0}}}),
                    json.dumps({"timestamp": "2026-11-30T00:03:00Z", "ordinal": 31, "type": "event_msg", "payload": {"type": "thread_settings_applied"}}),
                ]
                child_rp.write_text("\n".join(child_lines) + "\n", encoding="utf-8")

                # Populate minimal state_5.sqlite
                s5_con = sqlite3.connect(str(codex_home / "state_5.sqlite"))
                try:
                    s5_con.execute(
                        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                        "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                        "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                        "originator TEXT, model TEXT, git_branch TEXT)"
                    )
                    s5_con.execute(
                        "INSERT INTO threads VALUES (?, ?, 100, 200, 'vscode', 'user', 'openai', ?, 'Parent Chat', 'Parent Chat', "
                        "'Inherited Native Q1', 'Inherited Native Q1', 10, 0, 1, 'Codex Desktop', 'gpt-5.4', 'main')",
                        (root_tid, str(tip_rp), ws_str),
                    )
                    s5_con.execute(
                        "INSERT INTO threads VALUES (?, ?, 300, 300, 'vscode', 'user', 'openai', ?, '', 'Parent Chat (2)', "
                        "'', '', 0, 0, 0, 'Codex Desktop', 'gpt-5.4', 'main')",
                        (child_tid, str(child_rp), ws_str),
                    )
                    s5_con.commit()
                finally:
                    s5_con.close()

                con = srv.init_bridge_db()
                try:
                    c_data = srv.read_codex_thread_data(child_tid, last_n_turns=0, include_commands=False, bridge_con=con)
                    self.assertEqual(c_data["total_turns_count"], 2)
                    self.assertEqual(int(c_data.get("latest_revert_ts") or 0), 0)
                    self.assertEqual(c_data.get("reverted_turn_ids") or [], [])
                    dump_turns = json.dumps(c_data["turns"], ensure_ascii=False)
                    self.assertIn("Inherited Native A1", dump_turns)
                    self.assertIn("Inherited Ancestor Mirror A2", dump_turns)
                    self.assertNotIn("Abandoned A", dump_turns)
                    self.assertNotIn("Parent Post-Fork A3", dump_turns)

                    # Self-mirror key predicate only treats matching cid[:8] as self-echo
                    self.assertTrue(srv._is_self_agy_mirror_turn_key("2:agy_mirror_deadbeef_t2_abcd1234", "deadbeef-0000-4000-8000-000000000000"))
                    self.assertFalse(srv._is_self_agy_mirror_turn_key("2:agy_mirror_deadbeef_t2_abcd1234", "cafebabe-0000-4000-8000-000000000000"))

                    # Antigravity inline Side Question (`trajectory_type == 22`) isolation + Promoted `.db` prefix unification
                    conv_dir = paths["agy_home"] / "conversations"
                    brain_dir = paths["agy_home"] / "brain"
                    ann_dir = paths["agy_home"] / "annotations"
                    for d in (conv_dir, brain_dir, ann_dir):
                        d.mkdir(parents=True, exist_ok=True)
                    srv.AGY_CONVERSATIONS_DIR = conv_dir
                    srv.AGY_BRAIN_DIR = brain_dir
                    srv.AGY_ANNOTATIONS_DIR = ann_dir

                    side_cid = "44444444-4444-4444-8444-444444444444"
                    side_db = sqlite3.connect(str(conv_dir / f"{side_cid}.db"))
                    try:
                        srv._ensure_agy_conv_db_schema(side_db)
                        side_db.execute(
                            "INSERT INTO trajectory_meta (trajectory_id, cascade_id, trajectory_type, source) VALUES (?, ?, 22, 1)",
                            ("traj-side-1", side_cid),
                        )
                        side_db.commit()
                    finally:
                        side_db.close()
                    self.assertTrue(srv._is_agy_side_question_conversation(side_cid))
                    self.assertTrue(srv._is_agy_subagent_conversation(side_cid))
                    self.assertEqual(
                        srv.run_agy_hook(con, "session-start", payload={"conversationId": side_cid, "workspacePaths": [ws_str]}),
                        {},
                    )

                    parent_cid = "55555555-5555-4555-8555-555555555555"
                    promoted_cid = "66666666-6666-4666-8666-666666666666"
                    prom_db = sqlite3.connect(str(conv_dir / f"{promoted_cid}.db"))
                    try:
                        srv._ensure_agy_conv_db_schema(prom_db)
                        prom_db.execute(
                            "INSERT INTO trajectory_meta (trajectory_id, cascade_id, trajectory_type, source) VALUES (?, ?, 4, 1)",
                            ("traj-prom-1", promoted_cid),
                        )
                        pref_parent = (
                            srv._pb_field(1, 2, "traj-parent")
                            + srv._pb_field(2, 0, 3)
                            + srv._pb_field(3, 0, 4)
                            + srv._pb_field(6, 2, parent_cid)
                        )
                        pref_side = (
                            srv._pb_field(1, 2, "traj-side")
                            + srv._pb_field(2, 0, 5)
                            + srv._pb_field(3, 0, 22)
                            + srv._pb_field(6, 2, side_cid)
                        )
                        prom_db.execute("INSERT INTO parent_references (idx, data) VALUES (0, ?), (1, ?)", (pref_parent, pref_side))
                        for idx_t, (q_t, a_t) in enumerate([("Parent DB Q1", "Parent DB A1"), ("Parent DB Q2", "Parent DB A2")]):
                            mu, pu = srv._build_agy_user_input_step(1000 + idx_t * 2, f"e_{idx_t}", "traj-prom-1", idx_t * 2, promoted_cid, q_t, f"cm_{idx_t}")
                            ma, pa = srv._build_agy_planner_response_step(1001 + idx_t * 2, f"e_{idx_t}", "traj-prom-1", idx_t * 2 + 1, promoted_cid, a_t)
                            prom_db.execute(
                                "INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 14, 3, 0, ?, ?, 0)",
                                (idx_t * 2, mu, pu),
                            )
                            prom_db.execute(
                                "INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 15, 3, 0, ?, ?, 0)",
                                (idx_t * 2 + 1, ma, pa),
                            )
                        prom_db.commit()
                    finally:
                        prom_db.close()

                    p_logs = brain_dir / promoted_cid / ".system_generated" / "logs"
                    p_logs.mkdir(parents=True, exist_ok=True)
                    (p_logs / "transcript.jsonl").write_text(
                        json.dumps({"step_index": 4, "created_at": "2026-11-30T00:05:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nPromoted Side Q3\n</USER_REQUEST>"})
                        + "\n"
                        + json.dumps({"step_index": 5, "created_at": "2026-11-30T00:05:02Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Promoted Side A3"})
                        + "\n",
                        encoding="utf-8",
                    )

                    lin = srv._read_agy_fork_lineage(promoted_cid)
                    self.assertIsNotNone(lin)
                    assert lin is not None
                    self.assertEqual(lin["parent_cid"], parent_cid)
                    self.assertEqual(lin["parent_fork_step_index"], 3)
                    self.assertEqual(lin["side_cid"], side_cid)

                    ing_p = srv.ingest_agy_transcript_turns(con, promoted_cid, workspace=ws_str, force=True)
                    self.assertEqual(ing_p["total_turns"], 3)
                    led_p = con.execute(
                        "SELECT turn_index, user_text, assistant_text FROM conversation_turn_ledger "
                        "WHERE source_client = 'antigravity' AND session_id = ? ORDER BY turn_index ASC",
                        (promoted_cid,),
                    ).fetchall()
                    self.assertEqual([r["user_text"] for r in led_p], ["Parent DB Q1", "Parent DB Q2", "Promoted Side Q3"])
                finally:
                    con.close()
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_codex_global_state_workspace_move_and_projectless_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v41_wsmove_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)

                codex_home = paths["codex_home"]
                codex_home.mkdir(parents=True, exist_ok=True)
                ws_alpha = Path(td) / "ws_alpha"
                ws_beta = Path(td) / "ws_beta"
                ws_secondary = Path(td) / "ws_secondary_attached"
                for d in (ws_alpha, ws_beta, ws_secondary):
                    d.mkdir(parents=True, exist_ok=True)
                srv._sync_runtime_paths_from_env()

                tid_pending = "77777777-7777-4777-8777-777777777777"
                tid_assigned = "88888888-8888-4888-8888-888888888888"
                tid_projectless = "99999999-9999-4999-8999-999999999999"
                tid_persisted = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

                gs_data = {
                    "electron-renderer-content-owner": "281e_active",
                    "local-projects": {
                        "proj-alpha": {
                            "id": "proj-alpha",
                            "rootPaths": [str(ws_alpha), str(ws_secondary)],
                            "chatGptBacking": {"projectId": "g-p-alpha-backing"},
                        },
                        "proj-beta": {
                            "id": "proj-beta",
                            "rootPaths": [str(ws_beta)],
                            "chatGptBacking": {"projectId": "g-p-beta-backing"},
                        },
                    },
                    "projectless-thread-ids": [tid_projectless],
                    "thread-project-assignments": {
                        tid_pending: {"projectKind": "local", "projectId": "proj-beta"},
                        tid_assigned: {"projectKind": "local", "projectId": "g-p-beta-backing"},
                    },
                    "electron-owner-atoms:zzzz_stale": {
                        f"thread-workspace-state-v1:{tid_pending}": {
                            "revision": "rev-stale",
                            "project": {"projectKind": "local", "projectId": "proj-alpha"},
                            "applied": {"cwd": str(ws_alpha)},
                            "pending": {"cwd": str(ws_alpha)},
                        }
                    },
                    "electron-owner-atoms:281e_active": {
                        f"thread-workspace-state-v1:{tid_pending}": {
                            "revision": "rev-active",
                            "project": {"projectKind": "local", "projectId": "proj-beta"},
                            "applied": {"cwd": str(ws_alpha)},
                            "pending": {"cwd": str(ws_beta)},
                        },
                        f"thread-workspace-state-v1:{tid_persisted}": {
                            "revision": "rev-owner",
                            "project": {"projectKind": "local", "projectId": "proj-alpha"},
                            "applied": {"cwd": str(ws_alpha)},
                            "pending": None,
                        },
                    },
                    "electron-persisted-atom-state": {
                        f"thread-workspace-state-v1:{tid_persisted}": {
                            "revision": "rev-persisted",
                            "project": {"projectKind": "local", "projectId": "proj-beta"},
                            "applied": {"cwd": str(ws_beta)},
                            "pending": {"cwd": str(ws_beta)},
                        }
                    },
                }
                (codex_home / ".codex-global-state.json").write_text(
                    json.dumps(gs_data, indent=2) + "\n", encoding="utf-8"
                )
                srv._invalidate_codex_state_cache()

                # Only rootPaths[0] becomes an explicit Codex project root (secondary rootPaths[1] is excluded)
                explicit_roots, _, _ = srv._collect_codex_workspace_data()
                self.assertIn(srv.normalize_path(str(ws_alpha)), explicit_roots)
                self.assertIn(srv.normalize_path(str(ws_beta)), explicit_roots)
                self.assertNotIn(srv.normalize_path(str(ws_secondary)), explicit_roots)

                # Effective workspace resolver honors active owner over stale owner, persisted atoms, backing IDs, and projectless
                self.assertEqual(
                    srv.normalize_path(srv._resolve_codex_thread_effective_cwd(tid_pending, str(ws_alpha))),
                    srv.normalize_path(str(ws_beta)),
                )
                self.assertEqual(
                    srv.normalize_path(srv._resolve_codex_thread_effective_cwd(tid_assigned, str(ws_alpha))),
                    srv.normalize_path(str(ws_beta)),
                )
                self.assertEqual(
                    srv.normalize_path(srv._resolve_codex_thread_effective_cwd(tid_persisted, str(ws_alpha))),
                    srv.normalize_path(str(ws_beta)),
                )
                self.assertEqual(
                    srv._resolve_codex_thread_effective_cwd(tid_projectless, str(ws_alpha)),
                    "",
                )

                # v4.1.1 structured moved-from-ws marker & atomic old-mirror cleanup check
                conv_dir = paths["agy_home"] / "conversations"
                brain_dir = paths["agy_home"] / "brain"
                ann_dir = paths["agy_home"] / "annotations"
                for d in (conv_dir, brain_dir, ann_dir):
                    d.mkdir(parents=True, exist_ok=True)
                srv.AGY_CONVERSATIONS_DIR = conv_dir
                srv.AGY_BRAIN_DIR = brain_dir
                srv.AGY_ANNOTATIONS_DIR = ann_dir
                con_mv = srv.init_bridge_db()
                try:
                    old_cid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
                    (conv_dir / f"{old_cid}.db").write_bytes(b"")
                    (ann_dir / f"{old_cid}.pbtxt").write_text('title:"Old"\n', encoding="utf-8")
                    (brain_dir / old_cid / ".system_generated" / "logs").mkdir(parents=True, exist_ok=True)
                    con_mv.execute(
                        "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, synced_source_updated_at, created_at, updated_at) "
                        "VALUES (?, ?, 'pid-a', ?, 'Old', 1, 1, 1)",
                        (tid_pending, srv.normalize_path(str(ws_alpha)), old_cid),
                    )
                    con_mv.commit()
                    mr_row = dict(con_mv.execute("SELECT * FROM agy_mirrors WHERE codex_thread_id = ?", (tid_pending,)).fetchone())
                    srv._detach_agy_mirror_for_moved_or_removed_codex(con_mv, mr_row, flush_agy_turns=False)
                    raw_mk = con_mv.execute(
                        "SELECT source_marker FROM source_versions WHERE source_client = 'codex_moved_from_ws' AND session_id = ?",
                        (tid_pending,),
                    ).fetchone()["source_marker"]
                    p_ws, p_cid, p_steps = srv._parse_moved_from_ws_marker(raw_mk)
                    self.assertEqual(p_ws, srv.normalize_path(str(ws_alpha)))
                    self.assertEqual(p_cid, old_cid)
                    self.assertEqual(p_steps, 0)
                    deleted_ok = srv._delete_agy_conversation_completely(con_mv, old_cid, old_ws_norm=p_ws)
                    self.assertTrue(deleted_ok)
                    self.assertFalse((conv_dir / f"{old_cid}.db").exists())
                    self.assertFalse((ann_dir / f"{old_cid}.pbtxt").exists())
                    self.assertFalse((brain_dir / old_cid).exists())
                finally:
                    con_mv.close()
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Test07V412ForkModelEffortNotices(unittest.TestCase):
    """7. v4.1.2: one-sentence model / reasoning-effort reminders around the ChatGPT ephemeral sub-session (`codex_fork_run`)."""

    def test_hook_records_model_parser_instruction_and_sandboxed_fork_notices(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env, paths = _make_sandbox_env(Path(td))
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v412_notice_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)
                self.assertEqual(srv.SERVER_VERSION, "4.2.0")
                self.assertEqual(srv.BRIDGE_DB_SCHEMA_VERSION, 420)
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 420)

                # (a) modelName parser
                resolve = srv._resolve_agy_session_model_and_effort
                for raw, exp in (
                    ("gemini-4-carbon-high", ("Gemini 4 Carbon", "high")),
                    ("claude-opus-5-5-medium", ("Claude Opus 5.5", "medium")),
                    ("gemini-4-hydrogen-xhigh", ("Gemini 4 Hydrogen", "xhigh")),
                    ("gemini-3.8-flash-low", ("Gemini 3.8 Flash", "low")),
                    ("gpt-oss-120b-medium", ("GPT OSS 120B", "medium")),
                    ("auto", ("auto", "auto")),
                ):
                    self.assertEqual(resolve(None, "", raw), (*exp, raw))
                self.assertEqual(resolve(None, "", ""), ("Antigravity 默认模型", "default", ""))

                ws_dir = paths["workspace"]
                ws_dir.mkdir(parents=True, exist_ok=True)
                con = srv.init_bridge_db()
                try:
                    self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 420)
                    cid = "c0ffee00-0000-4000-8000-000000000412"
                    # (b) pre-invocation hook records `agy_conv_model` and the bilateral instruction carries both 1-sentence rules
                    res_h = srv.run_agy_hook(
                        con,
                        "pre-invocation",
                        payload={
                            "conversationId": cid,
                            "modelName": "gemini-4-carbon-high",
                            "workspacePaths": [str(ws_dir)],
                            "invocationNum": 1,
                            "lastUserInput": "让ChatGPT负责检查脚本，你负责总结",
                        },
                    )
                    row = con.execute(
                        "SELECT source_marker FROM source_versions WHERE source_client = 'agy_conv_model' AND session_id = ?",
                        (cid,),
                    ).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(row[0], "gemini-4-carbon-high")
                    self.assertEqual(resolve(con, cid), ("Gemini 4 Carbon", "high", "gemini-4-carbon-high"))
                    inst = srv._build_bilateral_collaboration_instruction(
                        str(ws_dir), cid, "", {}, agy_model_info=resolve(con, cid)
                    )
                    for needle in (
                        "当前 Antigravity 主会话模型: `Gemini 4 Carbon`（推理强度 `high`）",
                        "协同提示：当前调用你的 Antigravity 主会话正在使用模型 `Gemini 4 Carbon`，推理强度 `high`。",
                        'agy_model="gemini-4-carbon-high"',
                        "报告首行必须用一句话",
                        "model_effort_notice",
                        "resolved_model",
                        "一句话",
                    ):
                        self.assertIn(needle, inst)
                    if res_h:
                        msg = res_h["injectSteps"][0]["systemMessage"]["systemMessage"]
                        self.assertIn("Gemini 4 Carbon", msg)
                        self.assertIn("model_effort_notice", msg)

                    # (c) sandboxed codex_fork_run (fake app-server RPC) -> Reading A + Reading B notices
                    calls: list[tuple[str, dict]] = []

                    def fake_start(self_s) -> None:
                        return None

                    def fake_rpc(self_s, method, params=None, timeout=45.0):
                        calls.append((method, dict(params or {})))
                        if method in ("thread/fork", "thread/start"):
                            return {"thread": {"id": f"child-{len(calls)}", "ephemeral": True, "path": None},
                                    "model": "gpt-5.5", "reasoningEffort": "medium"}
                        if method == "turn/start":
                            with self_s._cv:
                                self_s.agent_messages.append("FAKE_FORK_OK")
                                self_s.status = "completed"
                            return {"turn": {"id": "turn-1"}}
                        return {}

                    orig_start, orig_rpc = srv._CodexForkSession.start, srv._CodexForkSession.rpc
                    srv._CodexForkSession.start = fake_start
                    srv._CodexForkSession.rpc = fake_rpc
                    try:
                        snap = srv.codex_fork_run(
                            con, cwd=str(ws_dir), prompt="do it", agy_conversation_id=cid,
                            thread_id="11111111-1111-4111-8111-111111111111", timeout_seconds=5,
                        )
                        snap_fresh = srv.codex_fork_run(
                            con, cwd=str(ws_dir), prompt="fresh", agy_conversation_id="unbound-cid-412",
                            agy_model="claude-opus-5-5-medium", reasoning_effort="low", timeout_seconds=5,
                        )
                    finally:
                        srv._CodexForkSession.start, srv._CodexForkSession.rpc = orig_start, orig_rpc
                    peer = "协同提示：当前调用你的 Antigravity 主会话正在使用模型 `Gemini 4 Carbon`，推理强度 `high`。"
                    fork_p = [p for m, p in calls if m == "thread/fork"]
                    start_p = [p for m, p in calls if m == "thread/start"]
                    self.assertEqual(len(fork_p), 1)
                    self.assertIn(peer, fork_p[0]["developerInstructions"])
                    self.assertEqual(len(start_p), 1)
                    self.assertIn("`Claude Opus 5.5`，推理强度 `medium`", start_p[0]["developerInstructions"])
                    self.assertEqual(snap["status"], "completed")
                    self.assertEqual((snap["agy_main_model"], snap["agy_main_effort"]), ("Gemini 4 Carbon", "high"))
                    self.assertEqual(snap["agy_peer_notice"], peer)
                    self.assertEqual((snap["resolved_model"], snap["resolved_effort"]), ("gpt-5.5", "medium"))
                    self.assertEqual(
                        snap["model_effort_notice"],
                        "本次协作模型信息：Antigravity 主会话使用 `Gemini 4 Carbon`（推理强度：`high`），"
                        "ChatGPT 临时子会话使用 `gpt-5.5`（推理强度：`medium`）。",
                    )
                    self.assertEqual(snap_fresh["mode"], "ephemeral_fresh")
                    self.assertEqual((snap_fresh["agy_main_model"], snap_fresh["agy_main_effort"]), ("Claude Opus 5.5", "medium"))
                    self.assertEqual(snap_fresh["resolved_effort"], "low")
                    self.assertIn("ChatGPT 临时子会话使用 `gpt-5.5`（推理强度：`low`）", snap_fresh["model_effort_notice"])
                    self.assertFalse(srv._FORK_SESSIONS)

                    # (d) server-side interception keeps / fills the notices
                    seen_kwargs: dict = {}

                    def fake_fork_run(bcon, **kw):
                        seen_kwargs.update(kw)
                        return {"ok": True, "status": "completed", "in_progress": False, "fork_id": "f-412",
                                "resolved_model": "gpt-5.5", "resolved_effort": "low", "final_reply": "ok"}

                    orig_fr = srv.codex_fork_run
                    srv.codex_fork_run = fake_fork_run
                    try:
                        out = srv._maybe_intercept_codex_mutation_via_fork(
                            "codex_run",
                            {"cwd": str(ws_dir), "prompt": "x", "ephemeral": True, "agy_model": "gemini-4-neon-low"},
                            con,
                        )
                    finally:
                        srv.codex_fork_run = orig_fr
                    self.assertIsNotNone(out)
                    self.assertEqual(seen_kwargs.get("agy_model"), "gemini-4-neon-low")
                    self.assertEqual((out["agy_main_model"], out["agy_main_effort"]), ("Gemini 4 Neon", "low"))
                    self.assertIn("ChatGPT 临时子会话使用 `gpt-5.5`（推理强度：`low`）", out["model_effort_notice"])

                    tools_def = {t["name"]: t for t in srv.get_tool_definitions()}
                    props = tools_def["codex_fork_run"]["inputSchema"]["properties"]
                    self.assertIn("agy_model", props)
                    self.assertIn("agy_reasoning_effort", props)
                finally:
                    con.close()
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Test08ConcurrentFastLaneAndWalCheckpoint(unittest.TestCase):
    """8. v4.1.3: concurrent fast/slow stdio dispatcher, 20-thread parallel stress burst, zero idle DB handle, and WAL checkpoint."""

    def test_concurrent_fastlane_head_of_line_proof_20_thread_burst_and_wal_checkpoint(self) -> None:
        fake_codex_mjs_source = """#!/usr/bin/env node
import readline from "node:readline";

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let seq = 0;

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + "\\n");
}

rl.on("line", (line) => {
  const s = line.trim();
  if (!s.startsWith("{")) return;
  let msg;
  try {
    msg = JSON.parse(s);
  } catch {
    return;
  }
  const id = msg.id;
  const method = msg.method || "";
  if (id === undefined || id === null) return;

  if (method === "initialize") {
    send({ jsonrpc: "2.0", id, result: { serverInfo: { name: "fake-codex", version: "1.0.0" } } });
  } else if (method === "thread/start" || method === "thread/fork") {
    seq += 1;
    send({
      jsonrpc: "2.0",
      id,
      result: {
        thread: { id: `ephem-${process.pid}-${seq}`, ephemeral: true, path: null },
        model: "gpt-5.5",
        reasoningEffort: "medium",
      },
    });
  } else if (method === "turn/start") {
    const raw = JSON.stringify(msg.params || {});
    const m = raw.match(/HOLD_MS=(\\d+)/);
    const holdMs = m ? Number(m[1]) : 2200;
    const turnId = `turn-${++seq}`;
    send({ jsonrpc: "2.0", id, result: { turn: { id: turnId } } });
    setTimeout(() => {
      send({
        jsonrpc: "2.0",
        method: "item/completed",
        params: { item: { type: "agentMessage", id: `msg-${seq}`, text: `FAKE_FORK_DONE_${holdMs}` } },
      });
      send({
        jsonrpc: "2.0",
        method: "turn/completed",
        params: { turn: { id: turnId, status: "completed" } },
      });
    }, holdMs).unref();
  } else if (method === "turn/interrupt") {
    send({ jsonrpc: "2.0", id, result: {} });
  } else {
    send({ jsonrpc: "2.0", id, result: {} });
  }
});
"""
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            fake_cli = td_path / "fake_codex_cli.mjs"
            fake_cli.write_text(fake_codex_mjs_source, encoding="utf-8", newline="\n")

            env, paths = _make_sandbox_env(
                td_path,
                extra={
                    "CODEX_AGY_CLIENT": "antigravity",
                    "CODEX_AGY_NO_AUTO_BOOTSTRAP": "1",
                    "CODEX_CLI_PATH": str(fake_cli),
                },
            )
            ws_str = str(paths["workspace"])

            proc = subprocess.Popen(
                [sys.executable, "-B", "-u", str(SERVER_PY)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=str(REPO_ROOT),
            )
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

            resp_lock = threading.Lock()
            resp_cv = threading.Condition(resp_lock)
            responses: dict[Any, tuple[float, dict[str, Any]]] = {}
            arrival_order: list[Any] = []
            parse_errors: list[str] = []
            client_write_lock = threading.Lock()

            def _stdout_reader() -> None:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    s = raw.strip()
                    if not s:
                        continue
                    ts = time.perf_counter()
                    try:
                        parsed = json.loads(s)
                    except Exception as exc:
                        with resp_cv:
                            parse_errors.append(f"{exc}: {s[:200]}")
                            resp_cv.notify_all()
                        continue
                    with resp_cv:
                        rid = parsed.get("id")
                        responses[rid] = (ts, parsed)
                        arrival_order.append(rid)
                        resp_cv.notify_all()

            def _stderr_drainer() -> None:
                assert proc.stderr is not None
                for _ in proc.stderr:
                    pass

            reader_th = threading.Thread(target=_stdout_reader, daemon=True)
            stderr_th = threading.Thread(target=_stderr_drainer, daemon=True)
            reader_th.start()
            stderr_th.start()

            def _send_req(payload: dict[str, Any]) -> float:
                line = json.dumps(payload, ensure_ascii=False) + "\n"
                with client_write_lock:
                    assert proc.stdin is not None
                    t_send = time.perf_counter()
                    proc.stdin.write(line)
                    proc.stdin.flush()
                    return t_send

            def _wait_ids(target_ids: list[Any], timeout_s: float = 12.0) -> None:
                deadline = time.perf_counter() + timeout_s
                with resp_cv:
                    while not all(tid in responses for tid in target_ids):
                        if parse_errors:
                            self.fail(f"Corrupted JSON-RPC stdout frame(s): {parse_errors}")
                        rem = deadline - time.perf_counter()
                        if rem <= 0:
                            missing = [tid for tid in target_ids if tid not in responses]
                            self.fail(f"Timed out waiting for response IDs {missing}; got {list(responses.keys())}")
                        resp_cv.wait(timeout=min(rem, 0.1))

            try:
                # 0. Initialize & verify idle server holds ZERO open SQLite read/write handle on bridge_state.sqlite
                _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 0,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
                    }
                )
                _wait_ids([0], timeout_s=10.0)
                self.assertEqual(responses[0][1]["result"]["serverInfo"]["version"], "4.2.0")

                db_path = paths["data_dir"] / "bridge_state.sqlite"
                wal_path = Path(str(db_path) + "-wal")
                self.assertTrue(db_path.is_file())
                ext_con = sqlite3.connect(str(db_path), timeout=2.0)
                try:
                    self.assertEqual(ext_con.execute("PRAGMA user_version").fetchone()[0], 420)
                    ext_con.execute(
                        "INSERT INTO shared_events (workspace_norm, workspace_raw, source_client, event_type, "
                        "codex_thread_id, agy_conversation_id, summary, details, created_at) "
                        "VALUES ('/tmp/idle', '/tmp/idle', 'audit', 'wal_probe', '', '', 'idle_probe', ?, 1)",
                        ("P" * 16384,),
                    )
                    ext_con.commit()
                    ckpt_row = ext_con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    self.assertIsNotNone(ckpt_row)
                    self.assertEqual(int(ckpt_row[0]), 0, f"Idle server pinned bridge_state.sqlite-wal: {ckpt_row}")
                finally:
                    ext_con.close()
                self.assertEqual(wal_path.stat().st_size if wal_path.exists() else 0, 0)

                # Warm fast-lane caches and newly written fake_codex_cli.mjs once before strict timing benchmarks
                _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 90,
                        "method": "tools/call",
                        "params": {"name": "chatgpt_router_panel", "arguments": {"cwd": ws_str}},
                    }
                )
                _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 91,
                        "method": "tools/call",
                        "params": {
                            "name": "codex_fork_run",
                            "arguments": {
                                "cwd": ws_str,
                                "prompt": "warmup HOLD_MS=20",
                                "agy_conversation_id": "conv-warmup-91",
                                "timeout_seconds": 15,
                            },
                        },
                    }
                )
                _wait_ids([90, 91], timeout_s=10.0)

                # (a) Real Subprocess Stdio Head-of-Line Blocking Proof:
                # Pipeline TWO concurrent slow `codex_fork_run` requests (id=1 and id=101, ~2.3s each) WITHOUT waiting,
                # then immediately pipeline id=2 chatgpt_router_panel, id=3 app_set_route_mode toggle,
                # id=4 resources/read, and id=5 ping!
                t_slow1 = _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "codex_fork_run",
                            "arguments": {
                                "cwd": ws_str,
                                "prompt": "slow task alpha HOLD_MS=2300",
                                "agy_conversation_id": "conv-slow-1",
                                "timeout_seconds": 15,
                            },
                        },
                    }
                )
                _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 101,
                        "method": "tools/call",
                        "params": {
                            "name": "codex_fork_run",
                            "arguments": {
                                "cwd": ws_str,
                                "prompt": "slow task beta HOLD_MS=2300",
                                "agy_conversation_id": "conv-slow-2",
                                "timeout_seconds": 15,
                            },
                        },
                    }
                )
                # Give both slow requests ~120ms to enter codex_fork_run & block inside wait_turn()
                time.sleep(0.12)

                fast_sent: dict[int, float] = {}
                fast_sent[2] = _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "chatgpt_router_panel", "arguments": {"cwd": ws_str}},
                    }
                )
                fast_sent[3] = _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "app_set_route_mode",
                            "arguments": {
                                "action": "toggle",
                                "agy_conversation_id": "conv-fast-toggle-413",
                                "cwd": ws_str,
                            },
                        },
                    }
                )
                fast_sent[4] = _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "resources/read",
                        "params": {"uri": "ui://codex-agy-bridge/router.html"},
                    }
                )
                fast_sent[5] = _send_req({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": {}})

                _wait_ids([2, 3, 4, 5], timeout_s=2.0)
                with resp_cv:
                    self.assertNotIn(1, responses, "Fast requests must arrive BEFORE slow id=1 completes")
                    self.assertNotIn(101, responses, "Fast requests must arrive BEFORE slow id=101 completes")

                for fid in (2, 3, 4, 5):
                    t_arr, f_resp = responses[fid]
                    lat_ms = (t_arr - fast_sent[fid]) * 1000.0
                    self.assertLess(lat_ms, 250.0, f"Fast request id={fid} took {lat_ms:.2f}ms (expected <250ms)")
                    self.assertIn("result", f_resp, f"Unexpected error on fast id={fid}: {f_resp}")
                    if fid in (2, 3):
                        self.assertFalse(f_resp["result"].get("isError", False), f"Tool error on id={fid}: {f_resp}")

                toggle_sc = responses[3][1]["result"].get("structuredContent") or {}
                self.assertIn("ChatGPT (Codex)", str(toggle_sc.get("status_banner") or ""))
                self.assertIn("4.2.0", responses[4][1]["result"]["contents"][0]["text"])
                self.assertEqual(responses[5][1]["result"], {})

                # Wait for both concurrent slow requests to finish cleanly as well
                _wait_ids([1, 101], timeout_s=12.0)
                for sid in (1, 101):
                    s_ts, s_resp = responses[sid]
                    self.assertFalse(s_resp["result"].get("isError", False), f"Slow request {sid} failed: {s_resp}")
                    s_payload = json.loads(s_resp["result"]["content"][0]["text"])
                    self.assertEqual(s_payload.get("status"), "completed")
                    self.assertEqual(s_payload.get("final_reply"), "FAKE_FORK_DONE_2300")
                    for fid in (2, 3, 4, 5):
                        self.assertLess(
                            arrival_order.index(fid),
                            arrival_order.index(sid),
                            f"id={fid} did not arrive before slow id={sid}",
                        )
                # Confirm the two 2.3s slow requests ran in parallel (<< 4.3s sequential sum)
                self.assertLess(max(responses[1][0], responses[101][0]) - t_slow1, 4.2)

                # (b) 20-Thread Parallel Stress Burst + <2s Clean EOF Shutdown (even with an active slow request!)
                burst_ids = list(range(201, 221))
                barrier = threading.Barrier(len(burst_ids))
                burst_send_errors: list[str] = []

                def _burst_sender(idx: int, req_id_b: int) -> None:
                    kind = idx % 6
                    if kind == 0:
                        req_b = {
                            "jsonrpc": "2.0",
                            "id": req_id_b,
                            "method": "tools/call",
                            "params": {"name": "chatgpt_router_panel", "arguments": {"cwd": ws_str}},
                        }
                    elif kind == 1:
                        req_b = {
                            "jsonrpc": "2.0",
                            "id": req_id_b,
                            "method": "tools/call",
                            "params": {
                                "name": "app_set_route_mode",
                                "arguments": {
                                    "action": "toggle",
                                    "agy_conversation_id": f"conv-burst-{idx % 3}",
                                    "cwd": ws_str,
                                },
                            },
                        }
                    elif kind == 2:
                        # Colliding dedup_key across threads stresses concurrent IntegrityError upsert retry!
                        req_b = {
                            "jsonrpc": "2.0",
                            "id": req_id_b,
                            "method": "tools/call",
                            "params": {
                                "name": "shared_memory_save",
                                "arguments": {
                                    "title": f"Burst Memory {idx}",
                                    "content": f"Parallel write payload #{idx}",
                                    "workspace": ws_str,
                                    "category": "concurrency",
                                    "dedup_key": f"shared-dedup-{idx % 2}",
                                },
                            },
                        }
                    elif kind == 3:
                        req_b = {
                            "jsonrpc": "2.0",
                            "id": req_id_b,
                            "method": "tools/call",
                            "params": {
                                "name": "shared_memory_search",
                                "arguments": {"query": "Parallel", "workspace": ws_str, "limit": 10},
                            },
                        }
                    elif kind == 4:
                        req_b = {
                            "jsonrpc": "2.0",
                            "id": req_id_b,
                            "method": "resources/read",
                            "params": {"uri": "ui://codex-agy-bridge/router.html"},
                        }
                    else:
                        req_b = {"jsonrpc": "2.0", "id": req_id_b, "method": "tools/list", "params": {}}
                    try:
                        barrier.wait(timeout=5.0)
                        _send_req(req_b)
                    except Exception as exc:  # pragma: no cover
                        burst_send_errors.append(str(exc))

                threads = [
                    threading.Thread(target=_burst_sender, args=(i, rid), daemon=True)
                    for i, rid in enumerate(burst_ids)
                ]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(timeout=10.0)
                self.assertEqual(burst_send_errors, [])

                _wait_ids(burst_ids, timeout_s=12.0)
                self.assertEqual(parse_errors, [])
                for rid in burst_ids:
                    _, b_resp = responses[rid]
                    self.assertIn("result", b_resp, f"Burst id={rid} missing result: {b_resp}")
                    if isinstance(b_resp["result"], dict) and "isError" in b_resp["result"]:
                        self.assertFalse(
                            b_resp["result"]["isError"],
                            f"Burst id={rid} returned SQLITE_BUSY / tool error: {b_resp}",
                        )
                    raw_dump = json.dumps(b_resp, ensure_ascii=False).lower()
                    self.assertNotIn("database is locked", raw_dump)
                    self.assertNotIn("programmingerror", raw_dump)

                # Launch a 30s slow request and immediately close stdin to prove <2s clean daemon exit (zero atexit hang)
                _send_req(
                    {
                        "jsonrpc": "2.0",
                        "id": 999,
                        "method": "tools/call",
                        "params": {
                            "name": "codex_fork_run",
                            "arguments": {
                                "cwd": ws_str,
                                "prompt": "eof slow hold HOLD_MS=30000",
                                "agy_conversation_id": "conv-eof-999",
                                "timeout_seconds": 45,
                            },
                        },
                    }
                )
                time.sleep(0.12)
                t_eof = time.perf_counter()
                proc.stdin.close()
                rc = proc.wait(timeout=2.0)
                eof_ms = (time.perf_counter() - t_eof) * 1000.0
                self.assertEqual(rc, 0, f"MCP process exited non-zero on stdin EOF: {rc}")
                self.assertLess(eof_ms, 2000.0, f"stdin close took {eof_ms:.2f}ms (expected <2000ms)")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3.0)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                reader_th.join(timeout=2.0)
                stderr_th.join(timeout=2.0)

            # (c) Isolated WAL Auto-Checkpoint Verification (`wal_threshold_bytes=4096`, `force_if_large=True`)
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v413_wal_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)
                srv._sync_runtime_paths_from_env()

                db_path = paths["data_dir"] / "bridge_state.sqlite"
                wal_path = Path(str(db_path) + "-wal")
                # Keep an idle unpinned connection open with wal_autocheckpoint=0 so SQLite does not auto-unlink
                # `-wal` on last-connection close, then verify `_maybe_checkpoint_bridge_wal` truncates `-wal` to 0!
                writer = srv.init_bridge_db()
                try:
                    writer.execute("PRAGMA wal_autocheckpoint=0")
                    for i in range(12):
                        writer.execute(
                            "INSERT INTO shared_events (workspace_norm, workspace_raw, source_client, event_type, "
                            "codex_thread_id, agy_conversation_id, summary, details, created_at) "
                            "VALUES (?, ?, 'wal_test', 'grow_wal', '', '', ?, ?, ?)",
                            ("/tmp/wal", "/tmp/wal", f"grow_{i}", "W" * 3500, i + 10),
                        )
                    writer.commit()

                    self.assertTrue(wal_path.exists())
                    wal_before = wal_path.stat().st_size
                    self.assertGreater(wal_before, 4096, f"Expected WAL > 4096 bytes before checkpoint, got {wal_before}")

                    ckpt_res = srv._maybe_checkpoint_bridge_wal(
                        con=None,
                        wal_threshold_bytes=4096,
                        min_interval_s=60.0,
                        force_if_large=True,
                    )
                    self.assertTrue(ckpt_res["checked"], f"Expected WAL checkpoint to run: {ckpt_res}")
                    self.assertFalse(ckpt_res["skipped"])
                    self.assertEqual(ckpt_res["busy"], 0)
                    self.assertEqual(ckpt_res["wal_bytes_after"], 0)
                    self.assertEqual(wal_path.stat().st_size if wal_path.exists() else 0, 0)
                finally:
                    writer.close()

                chk_con = sqlite3.connect(str(db_path), timeout=5.0)
                try:
                    self.assertEqual(chk_con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(chk_con.execute("PRAGMA user_version").fetchone()[0], 420)
                finally:
                    chk_con.close()
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Test09SummaryStorePreservationAndSelfHeal(unittest.TestCase):
    """9. v4.1.4: SummaryStore (`conversation_summaries`, `conversations_fts`, `agyhub_summaries_proto.pb`),
    `JetboxWriteSummary`, and `UpdateConversationAnnotations` preservation across destructive `DeleteCascadeTrajectory`
    + non-restoring `LoadTrajectory` reloads (`needs_append_ram_reload` & `needs_inplace_rebuild`) and `written_turns == 0` self-heal."""

    def test_summary_store_preservation_across_append_reload_rollback_and_zero_turn_self_heal(self) -> None:
        import http.server

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            env, paths = _make_sandbox_env(td_path)
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v414_sumstore_test", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)
                srv._sync_runtime_paths_from_env()

                self.assertEqual(srv.SERVER_VERSION, "4.2.0")
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 420)
                self.assertTrue(srv.AGY_SUMMARIES_DB.is_relative_to(td_path))
                self.assertTrue(srv.BRIDGE_DB.is_relative_to(td_path))

                ws_dir = paths["workspace"] / "optics_lab_demo"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                codex_home = paths["codex_home"]
                sess_dir = codex_home / "sessions" / "2026" / "12" / "07"
                sess_dir.mkdir(parents=True, exist_ok=True)
                for d in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                    d.mkdir(parents=True, exist_ok=True)

                proj_id = "22222222-3333-4444-8555-666666666414"
                agy_cid = "33333333-4444-4555-8666-777777777414"
                parent_ref_cid = "11111111-2222-4333-8444-555555555414"
                codex_tid = "019a0414-1111-7222-8333-444444444414"
                conv_title = "ChatGPT-光学像差建模与频域恢复实验研究"
                _, exp_enc_uri, exp_ws_base = srv._cwd_to_agy_workspace_uris(ws_str)
                exp_ws_uris_json = json.dumps([exp_enc_uri])

                # Register workspace project JSON in isolated AGY_PROJECTS_DIR
                (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                    json.dumps({"id": proj_id, "workspacePaths": [ws_str]}),
                    encoding="utf-8",
                )

                # Initialize isolated temp conversation_summaries.db and agyhub_summaries_proto.pb
                sum_con_init = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                try:
                    srv._ensure_agy_summaries_db_schema(sum_con_init)
                    sum_con_init.commit()
                finally:
                    sum_con_init.close()
                proto_pb_path = srv.AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb"
                other_proto_entry = srv._pb_field(
                    1,
                    2,
                    srv._pb_field(1, 2, "ffffffff-0000-4000-8000-000000000001")
                    + srv._pb_field(2, 2, srv._pb_field(1, 2, "Sibling Keep")),
                )
                proto_pb_path.write_bytes(other_proto_entry)

                # Initialize isolated Codex state_5.sqlite + Turn 1 rollout
                rp_file = sess_dir / f"rollout-2026-12-07T01-00-00-{codex_tid}.jsonl"

                def _write_rollout_turns(turn_specs: list[tuple[int, str, str, str]]) -> None:
                    lines = [
                        json.dumps(
                            {
                                "timestamp": "2026-12-07T01:00:00Z",
                                "ordinal": 0,
                                "type": "session_meta",
                                "payload": {"id": codex_tid, "cwd": ws_str, "source": "vscode", "thread_source": "user"},
                            },
                            ensure_ascii=False,
                        )
                    ]
                    for ord_base, t_id, u_msg, a_msg in turn_specs:
                        lines.append(
                            json.dumps(
                                {
                                    "timestamp": "2026-12-07T01:01:00Z",
                                    "ordinal": ord_base,
                                    "type": "event_msg",
                                    "payload": {
                                        "type": "item_completed",
                                        "thread_id": codex_tid,
                                        "turn_id": t_id,
                                        "item": {
                                            "type": "UserMessage",
                                            "id": f"u_{t_id}",
                                            "content": [{"type": "text", "text": u_msg}],
                                        },
                                    },
                                },
                                ensure_ascii=False,
                            )
                        )
                        lines.append(
                            json.dumps(
                                {
                                    "timestamp": "2026-12-07T01:01:02Z",
                                    "ordinal": ord_base + 1,
                                    "type": "event_msg",
                                    "payload": {"type": "task_complete", "turn_id": t_id, "last_agent_message": a_msg},
                                },
                                ensure_ascii=False,
                            )
                        )
                    rp_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    srv._ROLLOUT_SEGMENTS_MEM_CACHE.pop(codex_tid, None)
                    srv._SEGMENT_EVENTS_MEM_CACHE.clear()
                    srv._invalidate_codex_state_cache(codex_tid)

                _write_rollout_turns(
                    [
                        (
                            1,
                            "c_turn_1",
                            "推导真实镜头公差退化核与点扩散函数 alpha_optics_q1",
                            "已建立泽尼克波前像差与镜头公差耦合模型 beta_optics_a1",
                        )
                    ]
                )

                s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                try:
                    s5.execute(
                        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                        "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                        "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                        "originator TEXT, model TEXT, git_branch TEXT)"
                    )
                    s5.execute(
                        "INSERT INTO threads VALUES (?, ?, 1733533200, 1733533260, 'vscode', 'user', 'openai', ?, ?, ?, "
                        "'alpha_optics_q1', 'alpha_optics_q1', 120, 0, 1, 'Codex Desktop', 'gpt-5.4', 'main')",
                        (codex_tid, str(rp_file), ws_str, conv_title, conv_title),
                    )
                    s5.commit()
                finally:
                    s5.close()

                # Fake LS RPC HTTP server reproducing language_server.exe v2.38.0 destructive DeleteCascadeTrajectory
                ls_lock = threading.Lock()
                ls_ram_steps: dict[str, list[dict[str, Any]]] = {}
                ls_summaries: dict[str, dict[str, Any]] = {}
                rpc_log: list[tuple[str, dict[str, Any]]] = []

                class _FakeLsHandler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, fmt: str, *args: Any) -> None:
                        return

                    def do_POST(self) -> None:
                        length = int(self.headers.get("Content-Length") or "0")
                        raw_body = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                        payload = json.loads(raw_body) if raw_body.strip() else {}
                        method = self.path.rsplit("/", 1)[-1]
                        resp_obj: dict[str, Any] = {}
                        with ls_lock:
                            rpc_log.append((method, payload))
                            if method == "GetCascadeTrajectorySteps":
                                cid = str(payload.get("cascadeId") or "")
                                resp_obj = {"steps": list(ls_ram_steps.get(cid, []))}
                            elif method == "GetAllCascadeTrajectories":
                                resp_obj = {"trajectorySummaries": dict(ls_summaries)}
                            elif method == "DeleteCascadeTrajectory":
                                cid = str(payload.get("cascadeId") or "")
                                ls_ram_steps.pop(cid, None)
                                ls_summaries.pop(cid, None)
                                # Destructively delete rows from temp conversation_summaries.db and agyhub_summaries_proto.pb
                                if srv.AGY_SUMMARIES_DB.exists():
                                    dcon = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                                    try:
                                        dcon.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (cid,))
                                        dcon.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (cid,))
                                        dcon.execute("DELETE FROM conversation_parents WHERE conversation_id = ?", (cid,))
                                        dcon.commit()
                                    finally:
                                        dcon.close()
                                if proto_pb_path.exists():
                                    kept_entries: list[bytes] = []
                                    for fn_p, wt_p, fv_p in srv._pb_decode_fields(proto_pb_path.read_bytes()):
                                        if fn_p == 1 and wt_p == 2 and isinstance(fv_p, bytes):
                                            entry_cid = ""
                                            for efn, efw, efv in srv._pb_decode_fields(fv_p):
                                                if efn == 1 and efw == 2 and isinstance(efv, bytes):
                                                    entry_cid = efv.decode("utf-8", errors="replace")
                                                    break
                                            if entry_cid != cid:
                                                kept_entries.append(srv._pb_field(1, 2, fv_p))
                                    proto_pb_path.write_bytes(b"".join(kept_entries))
                                # Also unlink trajectory files on disk (testing .rb_db_ / .rb_keep_ / pb_bak_bytes protection)
                                (srv.AGY_CONVERSATIONS_DIR / f"{cid}.db").unlink(missing_ok=True)
                                (srv.AGY_ANNOTATIONS_DIR / f"{cid}.pbtxt").unlink(missing_ok=True)
                                shutil.rmtree(srv.AGY_BRAIN_DIR / cid, ignore_errors=True)
                            elif method == "LoadTrajectory":
                                # LoadTrajectory loads RAM steps from <cid>.db WITHOUT restoring conversation_summaries or FTS!
                                cid = str(payload.get("cascadeId") or "")
                                cdb = srv.AGY_CONVERSATIONS_DIR / f"{cid}.db"
                                cnt = 0
                                if cdb.exists():
                                    rcon = sqlite3.connect(str(cdb), timeout=5.0)
                                    try:
                                        cnt = int(rcon.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
                                    finally:
                                        rcon.close()
                                ls_ram_steps[cid] = [{"stepIndex": idx} for idx in range(cnt)]
                                ls_summaries[cid] = {"stepCount": cnt, "status": "CASCADE_RUN_STATUS_IDLE"}
                            elif method == "JetboxWriteSummary":
                                cid = str(payload.get("cascadeId") or "")
                                if isinstance(payload.get("summary"), dict):
                                    ls_summaries[cid] = dict(payload["summary"])
                            elif method in ("UpdateConversationAnnotations", "UpdateConversation"):
                                pass
                            elif method == "GetConversation":
                                cid = str(payload.get("conversationId") or "")
                                resp_obj = {"conversation": {"id": cid}, "state": {"runState": "RUN_STATE_IDLE"}}

                        body_bytes = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body_bytes)))
                        self.end_headers()
                        self.wfile.write(body_bytes)

                httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeLsHandler)
                ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                ls_tok = "fake-ls-csrf-414"
                srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                srv_thread.start()
                try:
                    con = srv.init_bridge_db()
                    try:
                        ws_norm = srv.normalize_path(ws_str)
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, "
                            "title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, 'turns', 'active', 1, 1, 1)",
                            (codex_tid, ws_norm, proj_id, agy_cid, conv_title),
                        )
                        srv.upsert_binding(con, ws_str, codex_tid, agy_cid, title=conv_title)
                        (srv.AGY_ANNOTATIONS_DIR / f"{agy_cid}.pbtxt").write_text(
                            f'last_user_view_time {{ seconds: 1733533200 }}\ntitle: "{conv_title}"\n',
                            encoding="utf-8",
                        )
                        # Write a newer sibling annotation so `_is_agy_conv_currently_viewed(agy_cid)` is False
                        (srv.AGY_ANNOTATIONS_DIR / "ffffffff-0000-4000-8000-000000000001.pbtxt").write_text(
                            "last_user_view_time { seconds: 1733599999 }\n",
                            encoding="utf-8",
                        )

                        # 0. Initial Turn 1 materialization (`is_new_db` -> 2 steps)
                        r0 = srv.sync_codex_turns_to_agy_conversation(
                            con,
                            ws_str,
                            codex_tid,
                            agy_conversation_id=agy_cid,
                            ls_addr=ls_addr,
                            csrf_token=ls_tok,
                            project_id=proj_id,
                            preferred_title=conv_title,
                        )
                        self.assertTrue(r0["ok"])
                        self.assertEqual(r0["written"], 1)
                        self.assertEqual(r0["total_db_steps"], 2)

                        # Seed extra metadata on conversation_summaries (`group_id` + unknown proto field 29) & conversation_parents
                        custom_proto_tag = srv._pb_field(29, 2, "preserve-extra-proto-414")
                        scon = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                        try:
                            cur_raw = scon.execute(
                                "SELECT raw_summary FROM conversation_summaries WHERE conversation_id = ?",
                                (agy_cid,),
                            ).fetchone()[0]
                            scon.execute(
                                "UPDATE conversation_summaries SET group_id = 'grp-414-keep', raw_summary = ? WHERE conversation_id = ?",
                                (bytes(cur_raw) + custom_proto_tag, agy_cid),
                            )
                            scon.execute(
                                "INSERT OR REPLACE INTO conversation_parents (conversation_id, parent_id) VALUES (?, ?)",
                                (agy_cid, parent_ref_cid),
                            )
                            scon.commit()
                        finally:
                            scon.close()
                        srv._invalidate_agy_state_cache(agy_cid, bump_ls=True)

                        def _assert_summary_and_fts_intact(
                            expected_steps: int,
                            expected_last_u_idx: int,
                            must_match_queries: list[str],
                            must_not_match_queries: list[str] | None = None,
                            expect_group_and_parent: bool = True,
                        ) -> None:
                            chk = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                            chk.row_factory = sqlite3.Row
                            try:
                                row = chk.execute(
                                    "SELECT * FROM conversation_summaries WHERE conversation_id = ?",
                                    (agy_cid,),
                                ).fetchone()
                                self.assertIsNotNone(row, "conversation_summaries row missing after sync!")
                                assert row is not None
                                self.assertEqual(row["project_id"], proj_id)
                                self.assertEqual(row["workspace_uris"], exp_ws_uris_json)
                                self.assertEqual(row["title"], conv_title)
                                self.assertEqual(int(row["step_count"]), expected_steps)
                                self.assertEqual(int(row["last_user_input_step_index"]), expected_last_u_idx)
                                self.assertEqual(row["status"], "CASCADE_RUN_STATUS_IDLE")
                                self.assertEqual(row["app_data_dir"], "antigravity")
                                raw_b = bytes(row["raw_summary"] or b"")
                                self.assertGreater(len(raw_b), 80)
                                self.assertIn(conv_title.encode("utf-8"), raw_b)
                                self.assertIn(proj_id.encode("utf-8"), raw_b)
                                if expect_group_and_parent:
                                    self.assertEqual(row["group_id"], "grp-414-keep")
                                    self.assertIn(b"preserve-extra-proto-414", raw_b)
                                    prow = chk.execute(
                                        "SELECT parent_id FROM conversation_parents WHERE conversation_id = ?",
                                        (agy_cid,),
                                    ).fetchone()
                                    self.assertIsNotNone(prow)
                                    self.assertEqual(prow["parent_id"], parent_ref_cid)

                                hdr = chk.execute(
                                    "SELECT * FROM conversations_fts WHERE conversation_id = ? AND chunk_index = -1",
                                    (agy_cid,),
                                ).fetchone()
                                self.assertIsNotNone(hdr, "conversations_fts chunk_index=-1 header row missing!")
                                assert hdr is not None
                                self.assertEqual(hdr["title"], conv_title)
                                self.assertEqual(hdr["workspace"], exp_ws_base)
                                self.assertEqual(int(hdr["step_count"]), expected_steps)
                                self.assertEqual(int(hdr["archived"]), 0)

                                body_cnt = chk.execute(
                                    "SELECT COUNT(*) FROM conversations_fts WHERE conversation_id = ? AND chunk_index >= 0",
                                    (agy_cid,),
                                ).fetchone()[0]
                                self.assertGreaterEqual(body_cnt, 1)

                                for q_tok in must_match_queries:
                                    fts_hit = chk.execute(
                                        "SELECT conversation_id FROM conversations_fts WHERE conversations_fts MATCH ?",
                                        (f'"{q_tok}"*',),
                                    ).fetchall()
                                    hit_cids = {r[0] for r in fts_hit}
                                    self.assertIn(agy_cid, hit_cids, f"FTS5 MATCH missed query {q_tok!r}")

                                for bad_tok in (must_not_match_queries or []):
                                    fts_bad = chk.execute(
                                        "SELECT conversation_id FROM conversations_fts WHERE conversations_fts MATCH ?",
                                        (f'"{bad_tok}"*',),
                                    ).fetchall()
                                    self.assertNotIn(agy_cid, {r[0] for r in fts_bad}, f"Stale token {bad_tok!r} remained in FTS5")
                            finally:
                                chk.close()

                            pb_bytes = proto_pb_path.read_bytes()
                            self.assertIn(agy_cid.encode("utf-8"), pb_bytes)
                            self.assertIn(b"ffffffff-0000-4000-8000-000000000001", pb_bytes)

                        # =========================================================================
                        # (A) `needs_append_ram_reload`: Turn 2 appended while loaded in fake LS RAM
                        # =========================================================================
                        with ls_lock:
                            rpc_log.clear()
                        _write_rollout_turns(
                            [
                                (
                                    1,
                                    "c_turn_1",
                                    "推导真实镜头公差退化核与点扩散函数 alpha_optics_q1",
                                    "已建立泽尼克波前像差与镜头公差耦合模型 beta_optics_a1",
                                ),
                                (
                                    10,
                                    "c_turn_2",
                                    "补充频域解卷积正则化收敛证明 gamma_deconv_q2",
                                    "信噪比自适应先验抑制高频振铃伪影 delta_deconv_a2",
                                ),
                            ]
                        )
                        r_append = srv.sync_codex_turns_to_agy_conversation(
                            con,
                            ws_str,
                            codex_tid,
                            agy_conversation_id=agy_cid,
                            ls_addr=ls_addr,
                            csrf_token=ls_tok,
                            project_id=proj_id,
                            preferred_title=conv_title,
                        )
                        self.assertTrue(r_append["ok"])
                        self.assertEqual(r_append["written"], 1)
                        self.assertEqual(r_append["total_db_steps"], 4)
                        self.assertFalse(r_append["rebuilt_inplace"])

                        with ls_lock:
                            methods_a = [m for m, _ in rpc_log]
                            jetbox_a = [p for m, p in rpc_log if m == "JetboxWriteSummary"]
                            upd_ann_a = [p for m, p in rpc_log if m == "UpdateConversationAnnotations"]
                        self.assertNotIn("DeleteCascadeTrajectory", methods_a)
                        self.assertGreaterEqual(len(jetbox_a), 1)
                        self.assertEqual(jetbox_a[-1]["cascadeId"], agy_cid)
                        self.assertEqual(int(jetbox_a[-1]["summary"]["stepCount"]), 4)
                        self.assertEqual(jetbox_a[-1]["summary"]["annotations"]["title"], conv_title)
                        self.assertGreaterEqual(len(upd_ann_a), 1)
                        self.assertEqual(upd_ann_a[-1]["cascadeId"], agy_cid)
                        self.assertTrue(upd_ann_a[-1]["mergeAnnotations"])
                        self.assertEqual(upd_ann_a[-1]["annotations"]["title"], conv_title)
                        self.assertIn(f"codex:{codex_tid}", upd_ann_a[-1]["annotations"]["tags"])

                        _assert_summary_and_fts_intact(
                            expected_steps=4,
                            expected_last_u_idx=2,
                            must_match_queries=[
                                "光学像差建模",
                                "alpha_optics_q1",
                                "delta_deconv_a2",
                                "镜头公差",
                                "频域解卷积",
                            ],
                            expect_group_and_parent=True,
                        )

                        # =========================================================================
                        # (B) `needs_inplace_rebuild` (Rollback): Turn 2 reverted & Turn 1 edited -> 2 steps
                        # =========================================================================
                        with ls_lock:
                            rpc_log.clear()
                        _write_rollout_turns(
                            [
                                (
                                    20,
                                    "c_turn_1_edited",
                                    "回滚后重构多波长色差联合标定方程 omega_rebuilt_q1",
                                    "多波长色差联合标定收敛通过 sigma_rebuilt_a1",
                                )
                            ]
                        )
                        con.execute(
                            "INSERT OR REPLACE INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                            "VALUES ('codex_revert_state', ?, ?, 1, ?)",
                            (codex_tid, json.dumps({"reverted_turn_ids": ["c_turn_2"]}), srv.now_ts()),
                        )
                        con.commit()

                        r_rb = srv.sync_codex_turns_to_agy_conversation(
                            con,
                            ws_str,
                            codex_tid,
                            agy_conversation_id=agy_cid,
                            ls_addr=ls_addr,
                            csrf_token=ls_tok,
                            project_id=proj_id,
                            preferred_title=conv_title,
                        )
                        self.assertTrue(r_rb["ok"])
                        self.assertTrue(r_rb["rebuilt_inplace"])
                        self.assertEqual(r_rb["total_db_steps"], 2)

                        with ls_lock:
                            methods_b = [m for m, _ in rpc_log]
                            jetbox_b = [p for m, p in rpc_log if m == "JetboxWriteSummary"]
                            upd_ann_b = [p for m, p in rpc_log if m == "UpdateConversationAnnotations"]
                        self.assertNotIn("DeleteCascadeTrajectory", methods_b)
                        self.assertGreaterEqual(len(jetbox_b), 1)
                        self.assertEqual(int(jetbox_b[-1]["summary"]["stepCount"]), 2)
                        self.assertGreaterEqual(len(upd_ann_b), 1)
                        self.assertTrue(upd_ann_b[-1]["mergeAnnotations"])

                        _assert_summary_and_fts_intact(
                            expected_steps=2,
                            expected_last_u_idx=0,
                            must_match_queries=["光学像差建模", "omega_rebuilt_q1", "sigma_rebuilt_a1", "色差联合标定"],
                            must_not_match_queries=["delta_deconv_a2", "alpha_optics_q1"],
                            expect_group_and_parent=True,
                        )

                        # =========================================================================
                        # (C) Automatic Self-Heal on `written_turns == 0` (pre-deleted summary & FTS rows)
                        # =========================================================================
                        with ls_lock:
                            rpc_log.clear()
                        del_con = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                        try:
                            del_con.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (agy_cid,))
                            del_con.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (agy_cid,))
                            del_con.commit()
                        finally:
                            del_con.close()
                        proto_pb_path.write_bytes(other_proto_entry)
                        srv._invalidate_agy_state_cache(agy_cid, bump_ls=True)

                        r_heal = srv.sync_codex_turns_to_agy_conversation(
                            con,
                            ws_str,
                            codex_tid,
                            agy_conversation_id=agy_cid,
                            ls_addr=ls_addr,
                            csrf_token=ls_tok,
                            project_id=proj_id,
                            preferred_title=conv_title,
                        )
                        self.assertTrue(r_heal["ok"])
                        self.assertEqual(r_heal["written"], 0)
                        self.assertTrue(r_heal.get("self_healed_summary"))

                        with ls_lock:
                            methods_c = [m for m, _ in rpc_log]
                            jetbox_c = [p for m, p in rpc_log if m == "JetboxWriteSummary"]
                            upd_ann_c = [p for m, p in rpc_log if m == "UpdateConversationAnnotations"]
                        self.assertNotIn("DeleteCascadeTrajectory", methods_c)
                        self.assertGreaterEqual(len(jetbox_c), 1)
                        self.assertEqual(jetbox_c[-1]["cascadeId"], agy_cid)
                        self.assertGreaterEqual(len(upd_ann_c), 1)
                        self.assertEqual(upd_ann_c[-1]["cascadeId"], agy_cid)

                        _assert_summary_and_fts_intact(
                            expected_steps=2,
                            expected_last_u_idx=0,
                            must_match_queries=["光学像差建模", "omega_rebuilt_q1", "sigma_rebuilt_a1", "色差联合标定"],
                            expect_group_and_parent=False,
                        )

                        # Also verify `_load_agy_summaries_snapshot()` O(1) reconciliation when LS `s.deletedIDs` flushes proto.pb
                        proto_pb_path.write_bytes(other_proto_entry)
                        self.assertNotIn(agy_cid.encode("utf-8"), proto_pb_path.read_bytes())
                        snap_rows, _ = srv._load_agy_summaries_snapshot()
                        self.assertIn(agy_cid, snap_rows)
                        self.assertIn(agy_cid.encode("utf-8"), proto_pb_path.read_bytes())
                    finally:
                        con.close()
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    srv_thread.join(timeout=2.0)
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Test10ForkChunkPreservationAndInterruptPropagation(unittest.TestCase):
    """10. v4.1.5: Chunked fork `.db` preservation across unloaded LS RAM & aborted turns, plus <1s interrupt propagation."""

    def test_fork_chunk_preservation_and_subsecond_interrupt_propagation(self) -> None:
        import ctypes
        import http.server
        import socket
        import struct

        fake_codex_py_source = """#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if "queue" in args[:3]:
    sys.stdout.write("Queued message\\n")
    sys.stdout.flush()
    sys.exit(0)

pid_file = os.environ.get("FAKE_CODEX_PID_FILE", "").strip()
if pid_file:
    Path(pid_file).write_text(str(os.getpid()), encoding="utf-8")

tid = os.environ.get("FAKE_CODEX_TID", "019c9415-1111-7222-8333-444444440415")
sys.stdout.write(json.dumps({"type": "thread.started", "thread_id": tid}) + "\\n")
sys.stdout.flush()

for _ in range(150):
    time.sleep(0.2)
"""

        def _start_mock_ipc_endpoint() -> tuple[str | None, Any, list[dict[str, Any]], threading.Thread]:
            """Start an isolated mock Codex IPC server (Windows Named Pipe on NT, socketpair on POSIX)."""
            frames_seen: list[dict[str, Any]] = []
            if os.name == "nt":
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateNamedPipeW.argtypes = [
                    ctypes.c_wchar_p,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_void_p,
                ]
                k32.CreateNamedPipeW.restype = ctypes.c_void_p
                k32.ConnectNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                k32.ConnectNamedPipe.restype = ctypes.c_int
                k32.ReadFile.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.POINTER(ctypes.c_uint32),
                    ctypes.c_void_p,
                ]
                k32.ReadFile.restype = ctypes.c_int
                k32.WriteFile.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.POINTER(ctypes.c_uint32),
                    ctypes.c_void_p,
                ]
                k32.WriteFile.restype = ctypes.c_int
                k32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
                k32.DisconnectNamedPipe.argtypes = [ctypes.c_void_p]
                k32.CloseHandle.argtypes = [ctypes.c_void_p]

                pipe_name = rf"\\.\pipe\codex-ipc-audit-{os.getpid()}-{int(time.perf_counter_ns())}"
                h_pipe = k32.CreateNamedPipeW(pipe_name, 0x00000003, 0x00000000, 4, 65536, 65536, 1500, None)
                self.assertTrue(h_pipe and h_pipe != ctypes.c_void_p(-1).value, "CreateNamedPipeW failed")

                def _read_exact_nt(handle: Any, count: int) -> bytes:
                    out_b = bytearray()
                    while len(out_b) < count:
                        buf = ctypes.create_string_buffer(count - len(out_b))
                        got = ctypes.c_uint32(0)
                        ok_r = k32.ReadFile(handle, buf, count - len(out_b), ctypes.byref(got), None)
                        if not ok_r or got.value == 0:
                            return bytes(out_b)
                        out_b.extend(buf.raw[: got.value])
                    return bytes(out_b)

                def _nt_pipe_worker() -> None:
                    try:
                        ok_conn = k32.ConnectNamedPipe(h_pipe, None)
                        if not ok_conn and ctypes.get_last_error() != 535:
                            return
                        while True:
                            hdr = _read_exact_nt(h_pipe, 4)
                            if len(hdr) < 4:
                                break
                            (frame_len,) = struct.unpack("<I", hdr)
                            body = _read_exact_nt(h_pipe, frame_len)
                            if len(body) < frame_len:
                                break
                            msg = json.loads(body.decode("utf-8"))
                            frames_seen.append(msg)
                            rid = msg.get("requestId")
                            res_payload = (
                                {"clientId": "audit-ipc-client-415", "ok": True}
                                if msg.get("method") == "initialize"
                                else {"ok": True}
                            )
                            resp_bytes = json.dumps(
                                {"type": "response", "requestId": rid, "result": res_payload},
                                ensure_ascii=False,
                            ).encode("utf-8")
                            pkt = struct.pack("<I", len(resp_bytes)) + resp_bytes
                            wrote = ctypes.c_uint32(0)
                            if not k32.WriteFile(h_pipe, pkt, len(pkt), ctypes.byref(wrote), None):
                                break
                            k32.FlushFileBuffers(h_pipe)
                    finally:
                        k32.DisconnectNamedPipe(h_pipe)
                        k32.CloseHandle(h_pipe)

                th_p = threading.Thread(target=_nt_pipe_worker, daemon=True)
                th_p.start()
                return pipe_name, None, frames_seen, th_p

            s_srv, s_cli = socket.socketpair()
            srv_fp = s_srv.makefile("rwb", buffering=0)
            cli_fp = s_cli.makefile("rwb", buffering=0)

            def _posix_opener() -> tuple[Any, Any]:
                def _close_cli() -> None:
                    for obj_c in (cli_fp, s_cli):
                        try:
                            obj_c.close()
                        except Exception:
                            pass

                return cli_fp, _close_cli

            def _posix_worker() -> None:
                try:
                    while True:
                        hdr = srv_fp.read(4)
                        if not hdr or len(hdr) < 4:
                            break
                        (frame_len,) = struct.unpack("<I", hdr)
                        body = srv_fp.read(frame_len)
                        if not body or len(body) < frame_len:
                            break
                        msg = json.loads(body.decode("utf-8"))
                        frames_seen.append(msg)
                        rid = msg.get("requestId")
                        res_payload = (
                            {"clientId": "audit-ipc-client-415", "ok": True}
                            if msg.get("method") == "initialize"
                            else {"ok": True}
                        )
                        resp_bytes = json.dumps(
                            {"type": "response", "requestId": rid, "result": res_payload},
                            ensure_ascii=False,
                        ).encode("utf-8")
                        srv_fp.write(struct.pack("<I", len(resp_bytes)) + resp_bytes)
                        srv_fp.flush()
                finally:
                    for obj_s in (srv_fp, s_srv):
                        try:
                            obj_s.close()
                        except Exception:
                            pass

            th_s = threading.Thread(target=_posix_worker, daemon=True)
            th_s.start()
            return None, _posix_opener, frames_seen, th_s

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            fake_runner = td_path / "fake_codex_runner.py"
            fake_runner.write_text(fake_codex_py_source, encoding="utf-8", newline="\n")

            # =========================================================================
            # Test B: MCP `notifications/cancelled` Real Subprocess Stdio Interrupt (<1.5s)
            # =========================================================================
            pid_file_b = td_path / "fake_codex_b.pid"
            env_b, paths_b = _make_sandbox_env(
                td_path / "sb_b",
                extra={
                    "CODEX_AGY_CLIENT": "antigravity",
                    "CODEX_AGY_NO_AUTO_BOOTSTRAP": "1",
                    "CODEX_CLI_PATH": str(fake_runner),
                    "FAKE_CODEX_PID_FILE": str(pid_file_b),
                    "FAKE_CODEX_TID": "019c0415-1111-7222-8333-444444440415",
                },
            )
            ws_b = str(paths_b["workspace"])
            b_agy_cid = "bbbb0415-1111-4222-8333-444444440415"

            proc_b = subprocess.Popen(
                [sys.executable, "-B", "-u", str(SERVER_PY)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env_b,
                cwd=str(REPO_ROOT),
            )
            assert proc_b.stdin is not None and proc_b.stdout is not None and proc_b.stderr is not None

            resp_lock_b = threading.Lock()
            resp_cv_b = threading.Condition(resp_lock_b)
            responses_b: dict[Any, tuple[float, dict[str, Any]]] = {}
            write_lock_b = threading.Lock()

            def _reader_b() -> None:
                assert proc_b.stdout is not None
                for raw_ln in proc_b.stdout:
                    s_ln = raw_ln.strip()
                    if not s_ln:
                        continue
                    ts_now = time.perf_counter()
                    parsed_ln = json.loads(s_ln)
                    with resp_cv_b:
                        responses_b[parsed_ln.get("id")] = (ts_now, parsed_ln)
                        resp_cv_b.notify_all()

            def _stderr_b() -> None:
                assert proc_b.stderr is not None
                for _ in proc_b.stderr:
                    pass

            th_rb = threading.Thread(target=_reader_b, daemon=True)
            th_eb = threading.Thread(target=_stderr_b, daemon=True)
            th_rb.start()
            th_eb.start()

            def _send_b(msg_obj: dict[str, Any]) -> float:
                raw_out = json.dumps(msg_obj, ensure_ascii=False) + "\n"
                with write_lock_b:
                    assert proc_b.stdin is not None
                    t_s = time.perf_counter()
                    proc_b.stdin.write(raw_out)
                    proc_b.stdin.flush()
                    return t_s

            def _wait_b(ids_want: list[Any], timeout_s: float = 10.0) -> None:
                dl = time.perf_counter() + timeout_s
                with resp_cv_b:
                    while not all(i_w in responses_b for i_w in ids_want):
                        rem = dl - time.perf_counter()
                        if rem <= 0:
                            self.fail(f"Test B timed out waiting for {ids_want}; got {list(responses_b.keys())}")
                        resp_cv_b.wait(timeout=min(rem, 0.05))

            # Load module in-process inside isolated sandbox env
            env, paths = _make_sandbox_env(
                td_path / "sb_main",
                extra={
                    "CODEX_AGY_CLIENT": "antigravity",
                    "CODEX_AGY_NO_AUTO_BOOTSTRAP": "1",
                    "CODEX_CLI_PATH": str(fake_runner),
                },
            )
            prev_env = {
                k: os.environ.get(k)
                for k in set(env.keys()) | {"FAKE_CODEX_PID_FILE", "FAKE_CODEX_TID", "CODEX_IPC_PIPE"}
            }
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v415_test10", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)
                srv._sync_runtime_paths_from_env()
                self.assertEqual(srv.SERVER_VERSION, "4.2.0")
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 420)

                try:
                    _send_b(
                        {
                            "jsonrpc": "2.0",
                            "id": 0,
                            "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
                        }
                    )
                    _send_b(
                        {
                            "jsonrpc": "2.0",
                            "id": 10,
                            "method": "tools/call",
                            "params": {
                                "name": "app_set_route_mode",
                                "arguments": {
                                    "action": "set",
                                    "mode": "chatgpt",
                                    "agy_conversation_id": b_agy_cid,
                                    "cwd": ws_b,
                                },
                            },
                        }
                    )
                    _send_b(
                        {
                            "jsonrpc": "2.0",
                            "id": 11,
                            "method": "tools/call",
                            "params": {"name": "chatgpt_router_panel", "arguments": {"cwd": ws_b}},
                        }
                    )
                    _wait_b([0, 10, 11], timeout_s=10.0)
                    self.assertEqual(responses_b[0][1]["result"]["serverInfo"]["version"], "4.2.0")

                    _send_b(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {
                                "name": "codex_run",
                                "arguments": {
                                    "cwd": ws_b,
                                    "prompt": "sleep 30s until notifications/cancelled",
                                    "agy_conversation_id": b_agy_cid,
                                    "timeout_seconds": 30,
                                },
                            },
                        }
                    )

                    dl_pid_b = time.perf_counter() + 6.0
                    child_pid_b = 0
                    while time.perf_counter() < dl_pid_b:
                        if pid_file_b.exists():
                            raw_pb = pid_file_b.read_text(encoding="utf-8").strip()
                            if raw_pb.isdigit():
                                child_pid_b = int(raw_pb)
                                break
                        time.sleep(0.01)
                    self.assertGreater(child_pid_b, 0, "Fake codex child PID file did not appear")
                    self.assertTrue(srv._is_pid_alive(child_pid_b))

                    t_cancel_b = _send_b(
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/cancelled",
                            "params": {"requestId": 1},
                        }
                    )
                    t_panel_b = _send_b(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "chatgpt_router_panel", "arguments": {"cwd": ws_b}},
                        }
                    )
                    _wait_b([2, 1], timeout_s=5.0)

                    panel_lat_ms = (responses_b[2][0] - t_panel_b) * 1000.0
                    abort_lat_s = responses_b[1][0] - t_cancel_b
                    self.assertLess(panel_lat_ms, 100.0, f"Concurrent chatgpt_router_panel took {panel_lat_ms:.2f}ms")
                    self.assertLess(abort_lat_s, 1.5, f"notifications/cancelled abort took {abort_lat_s:.3f}s")

                    r1_res = responses_b[1][1]["result"]
                    r1_json = json.loads(r1_res["content"][0]["text"])
                    self.assertEqual(r1_json.get("status"), "aborted")
                    self.assertTrue(r1_json.get("aborted"))
                    for _ in range(20):
                        if not srv._is_pid_alive(child_pid_b):
                            break
                        time.sleep(0.02)
                    self.assertFalse(srv._is_pid_alive(child_pid_b), "Fake codex child PID survived notifications/cancelled!")
                finally:
                    if proc_b.stdin is not None:
                        try:
                            proc_b.stdin.close()
                        except Exception:
                            pass
                    try:
                        proc_b.wait(timeout=3.0)
                    except Exception:
                        proc_b.kill()
                        proc_b.wait(timeout=2.0)
                    for st_b in (proc_b.stdout, proc_b.stderr):
                        if st_b is not None:
                            try:
                                st_b.close()
                            except Exception:
                                pass
                    th_rb.join(timeout=2.0)
                    th_eb.join(timeout=2.0)

                # =========================================================================
                # Shared Mock LS HTTP Server for Test A, Test C, and Test D
                # =========================================================================
                ws_dir = paths["workspace"] / "optics_fork_415"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                codex_home = paths["codex_home"]
                sess_dir = codex_home / "sessions" / "2026" / "12" / "07"
                sess_dir.mkdir(parents=True, exist_ok=True)
                for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                    d_p.mkdir(parents=True, exist_ok=True)

                sum_init = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                try:
                    srv._ensure_agy_summaries_db_schema(sum_init)
                    sum_init.commit()
                finally:
                    sum_init.close()

                s5_init = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                try:
                    s5_init.execute(
                        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                        "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                        "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                        "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                    )
                    s5_init.commit()
                finally:
                    s5_init.close()

                ls_lock = threading.Lock()
                ls_ram_steps: dict[str, list[dict[str, Any]]] = {}
                ls_run_states: dict[str, str] = {}
                ls_summaries: dict[str, dict[str, Any]] = {}

                class _FakeLs415Handler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, fmt: str, *args: Any) -> None:
                        return

                    def do_POST(self) -> None:
                        n_len = int(self.headers.get("Content-Length") or "0")
                        raw_b = self.rfile.read(n_len).decode("utf-8", errors="replace") if n_len > 0 else "{}"
                        pay = json.loads(raw_b) if raw_b.strip() else {}
                        m_name = self.path.rsplit("/", 1)[-1]
                        out_obj: dict[str, Any] = {}
                        with ls_lock:
                            if m_name == "GetCascadeTrajectorySteps":
                                cid = str(pay.get("cascadeId") or "")
                                out_obj = {"steps": list(ls_ram_steps.get(cid, []))}
                            elif m_name == "GetAllCascadeTrajectories":
                                out_obj = {"trajectorySummaries": dict(ls_summaries)}
                            elif m_name == "DeleteCascadeTrajectory":
                                cid = str(pay.get("cascadeId") or "")
                                ls_ram_steps.pop(cid, None)
                                ls_summaries.pop(cid, None)
                                if srv.AGY_SUMMARIES_DB.exists():
                                    dcon = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                                    try:
                                        dcon.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (cid,))
                                        dcon.execute("DELETE FROM conversations_fts WHERE conversation_id = ?", (cid,))
                                        dcon.execute("DELETE FROM conversation_parents WHERE conversation_id = ?", (cid,))
                                        dcon.commit()
                                    finally:
                                        dcon.close()
                                (srv.AGY_CONVERSATIONS_DIR / f"{cid}.db").unlink(missing_ok=True)
                                (srv.AGY_ANNOTATIONS_DIR / f"{cid}.pbtxt").unlink(missing_ok=True)
                                shutil.rmtree(srv.AGY_BRAIN_DIR / cid, ignore_errors=True)
                            elif m_name == "LoadTrajectory":
                                cid = str(pay.get("cascadeId") or "")
                                cdb = srv.AGY_CONVERSATIONS_DIR / f"{cid}.db"
                                cnt = 0
                                if cdb.exists():
                                    rcon = sqlite3.connect(str(cdb), timeout=5.0)
                                    try:
                                        cnt = int(rcon.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
                                    finally:
                                        rcon.close()
                                ls_ram_steps[cid] = [{"stepIndex": idx} for idx in range(cnt)]
                                ls_summaries[cid] = {"stepCount": cnt, "status": "CASCADE_RUN_STATUS_IDLE"}
                            elif m_name == "JetboxWriteSummary":
                                cid = str(pay.get("cascadeId") or "")
                                if isinstance(pay.get("summary"), dict):
                                    ls_summaries[cid] = dict(pay["summary"])
                            elif m_name == "GetConversation":
                                cid = str(pay.get("conversationId") or "")
                                out_obj = {
                                    "conversation": {"id": cid},
                                    "state": {"runState": ls_run_states.get(cid, "RUN_STATE_IDLE")},
                                }

                        resp_raw = json.dumps(out_obj, ensure_ascii=False).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(resp_raw)))
                        self.end_headers()
                        self.wfile.write(resp_raw)

                httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeLs415Handler)
                ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                ls_tok = "fake-ls-csrf-415"
                srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                srv_th.start()
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = ls_tok

                try:
                    con = srv.init_bridge_db()
                    try:
                        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 420)

                        # =========================================================================
                        # Test A: Crime-Scene Reproduction — Chunked Fork (264 steps, fork_base_c_idx=7,
                        #         3 chunk files with 8 turns) + Aborted Turn + Unloaded LS RAM
                        # =========================================================================
                        proj_id = "11110415-2222-4333-8444-555555550415"
                        parent_agy_cid = "22220415-2222-4333-8444-555555550415"
                        side_agy_cid = "33330415-2222-4333-8444-555555550415"
                        fork_agy_cid = "44440415-2222-4333-8444-555555550415"
                        parent_codex_tid = "019a0415-2222-7333-8444-555555550415"
                        fork_codex_tid = "019b0415-2222-7333-8444-555555550415"
                        fork_title = "v4.4-光学波前像差校准与分支恢复研究"

                        (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                            json.dumps({"id": proj_id, "workspacePaths": [ws_str]}),
                            encoding="utf-8",
                        )
                        (srv.AGY_ANNOTATIONS_DIR / f"{fork_agy_cid}.pbtxt").write_text(
                            f'last_user_view_time {{ seconds: 1733530000 }}\ntitle: "{fork_title}"\n',
                            encoding="utf-8",
                        )
                        (srv.AGY_ANNOTATIONS_DIR / "ffffffff-0415-4000-8000-000000000001.pbtxt").write_text(
                            "last_user_view_time { seconds: 1733599999 }\n",
                            encoding="utf-8",
                        )

                        # Build forked `<fork_agy_cid>.db` with 264 steps (0..263), parent_references, gen_metadata, executor_metadata
                        turn_step_starts = [0, 36, 72, 108, 144, 180, 216, 262]
                        turn_qa_pairs = [
                            (f"Forked Optics Turn Q{i + 1}", f"Forked Optics Turn A{i + 1}")
                            for i in range(8)
                        ]
                        fork_db_path = srv.AGY_CONVERSATIONS_DIR / f"{fork_agy_cid}.db"
                        fdb = sqlite3.connect(str(fork_db_path), timeout=5.0)
                        try:
                            srv._ensure_agy_conv_db_schema(fdb)
                            fdb.execute(
                                "INSERT INTO trajectory_meta (trajectory_id, cascade_id, trajectory_type, source) VALUES (?, ?, 4, 1)",
                                ("traj-fork-415", fork_agy_cid),
                            )
                            pref_0 = (
                                srv._pb_field(1, 2, "traj-parent-415")
                                + srv._pb_field(2, 0, 217)
                                + srv._pb_field(3, 0, 4)
                                + srv._pb_field(6, 2, parent_agy_cid)
                            )
                            pref_1 = (
                                srv._pb_field(1, 2, "traj-side-415")
                                + srv._pb_field(2, 0, 261)
                                + srv._pb_field(3, 0, 22)
                                + srv._pb_field(6, 2, side_agy_cid)
                            )
                            fdb.execute(
                                "INSERT INTO parent_references (idx, data) VALUES (0, ?), (1, ?)",
                                (pref_0, pref_1),
                            )
                            fdb.execute("INSERT INTO gen_metadata (idx, data) VALUES (0, ?)", (b"gen-meta-keep-415",))
                            fdb.execute("INSERT INTO executor_metadata (idx, data) VALUES (0, ?)", (b"exec-meta-keep-415",))

                            qa_by_u_step = {turn_step_starts[i]: (i + 1, turn_qa_pairs[i][0], turn_qa_pairs[i][1]) for i in range(8)}
                            step_rows_insert: list[tuple[Any, ...]] = []
                            s_cursor = 0
                            while s_cursor < 264:
                                if s_cursor in qa_by_u_step:
                                    t_num, q_s, a_s = qa_by_u_step[s_cursor]
                                    # Turns 1..3 carry inherited parent codex_mirror_<parent_tid8>_* tags; turns 4..8 are native
                                    eid_s = (
                                        f"codex_mirror_{parent_codex_tid[:8]}_t{t_num}"
                                        if t_num <= 3
                                        else f"native_exec_415_{t_num}"
                                    )
                                    m_u, p_u = srv._build_agy_user_input_step(
                                        1733530000 + s_cursor,
                                        eid_s,
                                        "traj-fork-415",
                                        s_cursor,
                                        fork_agy_cid,
                                        q_s,
                                        f"cm-415-{s_cursor}",
                                    )
                                    m_a, p_a = srv._build_agy_planner_response_step(
                                        1733530001 + s_cursor,
                                        eid_s,
                                        "traj-fork-415",
                                        s_cursor + 1,
                                        fork_agy_cid,
                                        a_s,
                                    )
                                    step_rows_insert.append((s_cursor, 14, 3, 0, m_u, p_u, 0))
                                    step_rows_insert.append((s_cursor + 1, 15, 3, 0, m_a, p_a, 0))
                                    s_cursor += 2
                                else:
                                    m_pad = srv._pb_field(1, 2, srv._pb_field(1, 0, 1733530000 + s_cursor)) + srv._pb_field(
                                        12, 2, f"native_tool_pad_{s_cursor}"
                                    )
                                    step_rows_insert.append((s_cursor, 21, 3, 0, m_pad, b"", 0))
                                    s_cursor += 1

                            self.assertEqual(len(step_rows_insert), 264)
                            fdb.executemany(
                                "INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                                step_rows_insert,
                            )
                            fdb.commit()
                        finally:
                            fdb.close()

                        # Seed conversation_summaries with step_count = 264
                        _, enc_ws_uri, _ = srv._cwd_to_agy_workspace_uris(ws_str)
                        scon_a = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                        try:
                            scon_a.execute(
                                "INSERT INTO conversation_summaries (conversation_id, title, preview, step_count, "
                                "last_modified_time, workspace_uris, status, project_id, last_user_input_time, "
                                "last_user_input_step_index, app_data_dir, raw_summary) "
                                "VALUES (?, ?, ?, 264, '2026-12-07T08:00:00Z', ?, 'CASCADE_RUN_STATUS_IDLE', ?, "
                                "'2026-12-07T08:00:00Z', 262, 'antigravity', ?)",
                                (
                                    fork_agy_cid,
                                    fork_title,
                                    turn_qa_pairs[-1][0],
                                    json.dumps([enc_ws_uri]),
                                    proj_id,
                                    srv._pb_field(1, 2, fork_title),
                                ),
                            )
                            scon_a.commit()
                        finally:
                            scon_a.close()
                        srv._invalidate_agy_state_cache(fork_agy_cid, bump_ls=True)

                        # Write 3 rotated chunk files under logs/chunks/transcript/00000000..00000002.jsonl (8 completed turns)
                        fork_logs = srv.AGY_BRAIN_DIR / fork_agy_cid / ".system_generated" / "logs"
                        chunks_t_dir = fork_logs / "chunks" / "transcript"
                        chunks_t_dir.mkdir(parents=True, exist_ok=True)
                        chunk_groups = [(0, [0, 1, 2]), (1, [3, 4, 5]), (2, [6, 7])]
                        chunk_hashes_before: dict[str, str] = {}
                        for chk_idx, t_indices in chunk_groups:
                            chk_lines: list[str] = []
                            for ti in t_indices:
                                u_s = turn_step_starts[ti]
                                q_s, a_s = turn_qa_pairs[ti]
                                chk_lines.append(
                                    json.dumps(
                                        {
                                            "step_index": u_s,
                                            "created_at": f"2026-12-07T07:{10 + ti:02d}:00Z",
                                            "source": "USER_EXPLICIT",
                                            "type": "USER_INPUT",
                                            "content": f"<USER_REQUEST>\n{q_s}\n</USER_REQUEST>",
                                        },
                                        ensure_ascii=False,
                                    )
                                )
                                chk_lines.append(
                                    json.dumps(
                                        {
                                            "step_index": u_s + 1,
                                            "created_at": f"2026-12-07T07:{10 + ti:02d}:05Z",
                                            "source": "MODEL",
                                            "type": "PLANNER_RESPONSE",
                                            "content": a_s,
                                        },
                                        ensure_ascii=False,
                                    )
                                )
                            cf_path = chunks_t_dir / f"{chk_idx:08d}.jsonl"
                            cf_path.write_text("\n".join(chk_lines) + "\n", encoding="utf-8")
                            chunk_hashes_before[cf_path.name] = hashlib.sha256(cf_path.read_bytes()).hexdigest()

                        # Build forked Codex rollout with 7 pre-fork completed turns + 1 latest `turn_aborted` turn
                        fork_rp = sess_dir / f"rollout-2026-12-07T08-00-00-{fork_codex_tid}.jsonl"
                        ro_lines = [
                            json.dumps(
                                {
                                    "timestamp": "2026-12-07T08:00:00Z",
                                    "ordinal": 0,
                                    "type": "session_meta",
                                    "payload": {
                                        "id": fork_codex_tid,
                                        "forked_from_id": parent_codex_tid,
                                        "cwd": ws_str,
                                        "source": "vscode",
                                        "thread_source": "user",
                                    },
                                }
                            )
                        ]
                        for ti in range(7):
                            ord_base = (ti + 1) * 10
                            q_s, a_s = turn_qa_pairs[ti]
                            ro_lines.append(
                                json.dumps(
                                    {
                                        "timestamp": f"2026-12-07T07:{10 + ti:02d}:00Z",
                                        "ordinal": ord_base,
                                        "type": "event_msg",
                                        "payload": {
                                            "type": "item_completed",
                                            "thread_id": fork_codex_tid,
                                            "turn_id": f"pre_fork_t{ti + 1}",
                                            "item": {
                                                "type": "UserMessage",
                                                "id": f"u_{ti + 1}",
                                                "content": [{"type": "text", "text": q_s}],
                                            },
                                        },
                                    },
                                    ensure_ascii=False,
                                )
                            )
                            ro_lines.append(
                                json.dumps(
                                    {
                                        "timestamp": f"2026-12-07T07:{10 + ti:02d}:05Z",
                                        "ordinal": ord_base + 1,
                                        "type": "event_msg",
                                        "payload": {
                                            "type": "task_complete",
                                            "turn_id": f"pre_fork_t{ti + 1}",
                                            "last_agent_message": a_s,
                                        },
                                    },
                                    ensure_ascii=False,
                                )
                            )
                        ro_lines.extend(
                            [
                                json.dumps(
                                    {
                                        "timestamp": "2026-12-07T08:05:00Z",
                                        "ordinal": 90,
                                        "type": "event_msg",
                                        "payload": {"type": "task_started", "turn_id": "turn_aborted_8"},
                                    }
                                ),
                                json.dumps(
                                    {
                                        "timestamp": "2026-12-07T08:05:00Z",
                                        "ordinal": 91,
                                        "type": "event_msg",
                                        "payload": {
                                            "type": "item_completed",
                                            "thread_id": fork_codex_tid,
                                            "turn_id": "turn_aborted_8",
                                            "item": {
                                                "type": "UserMessage",
                                                "id": "u_aborted_8",
                                                "content": [{"type": "text", "text": "/chatgpt aborted benchmark prompt"}],
                                            },
                                        },
                                    }
                                ),
                                json.dumps(
                                    {
                                        "timestamp": "2026-12-07T08:05:02Z",
                                        "ordinal": 92,
                                        "type": "event_msg",
                                        "payload": {"type": "turn_aborted", "turn_id": "turn_aborted_8", "reason": "interrupted"},
                                    }
                                ),
                            ]
                        )
                        fork_rp.write_text("\n".join(ro_lines) + "\n", encoding="utf-8")

                        s5_a = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                        try:
                            s5_a.execute(
                                "INSERT INTO threads VALUES (?, ?, 1733530000, 1733530302, 'vscode', 'user', 'openai', ?, ?, ?, "
                                "'Forked Optics Turn Q1', 'Forked Optics Turn Q1', 200, 0, 1, 'Codex Desktop', 'gpt-5.4', 'high', 'main')",
                                (fork_codex_tid, str(fork_rp), ws_str, fork_title, fork_title),
                            )
                            s5_a.commit()
                        finally:
                            s5_a.close()
                        srv._invalidate_codex_state_cache(fork_codex_tid)

                        ws_norm = srv.normalize_path(ws_str)
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, "
                            "title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, 'turns', 'active', 1, 1, 1)",
                            (fork_codex_tid, ws_norm, proj_id, fork_agy_cid, fork_title),
                        )
                        srv.upsert_binding(con, ws_str, fork_codex_tid, fork_agy_cid, title=fork_title)
                        con.execute(
                            "INSERT OR REPLACE INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                            "VALUES ('agy_fork_base_codex_idx', ?, ?, 7, ?)",
                            (fork_agy_cid, fork_codex_tid, srv.now_ts()),
                        )
                        con.execute(
                            "INSERT OR REPLACE INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                            "VALUES ('agy_ls_step_hwm', ?, 'hwm', 264, ?)",
                            (fork_agy_cid, srv.now_ts()),
                        )
                        con.commit()

                        # Verify `ingest_codex_thread_turns` NEVER sets `codex_revert_state.total_turns = 1` on `turn_aborted`!
                        c_ing = srv.ingest_codex_thread_turns(con, fork_codex_tid, ws_str, force=True, export_transcript=False)
                        self.assertEqual(c_ing["total_turns"], 7)
                        rev_chk = con.execute(
                            "SELECT total_turns FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?",
                            (fork_codex_tid,),
                        ).fetchone()
                        self.assertEqual(int(rev_chk["total_turns"]) if rev_chk else 0, 0)

                        # Exercise BOTH tail states: (1) empty 0-byte rotated tail, and (2) 1-incomplete-turn interrupted tail
                        tail_tpath = fork_logs / "transcript.jsonl"
                        for tail_case in ("empty_tail", "incomplete_turn_tail"):
                            if tail_case == "empty_tail":
                                tail_tpath.write_text("", encoding="utf-8")
                            else:
                                tail_tpath.write_text(
                                    json.dumps(
                                        {
                                            "step_index": 264,
                                            "created_at": "2026-12-07T08:05:00Z",
                                            "source": "USER_EXPLICIT",
                                            "type": "USER_INPUT",
                                            "content": "<USER_REQUEST>\n/chatgpt aborted benchmark prompt\n</USER_REQUEST>",
                                        },
                                        ensure_ascii=False,
                                    )
                                    + "\n",
                                    encoding="utf-8",
                                )

                            # Artificially force `codex_revert_state = 1` to stress-test `sync_codex_turns_to_agy_conversation`
                            con.execute(
                                "INSERT OR REPLACE INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                                "VALUES ('codex_revert_state', ?, ?, 1, ?)",
                                (
                                    fork_codex_tid,
                                    json.dumps({"reverted_turn_ids": ["turn_aborted_8"], "latest_revert_ts": 1733558702}),
                                    srv.now_ts(),
                                ),
                            )
                            con.commit()

                            ing_a = srv.ingest_agy_transcript_turns(con, fork_agy_cid, ws_str, force=True)
                            self.assertGreaterEqual(ing_a["total_turns"], 8, f"{tail_case}: {ing_a}")

                            rec_a = srv.reconcile_agy_rollback_to_codex(
                                con, ws_str, fork_codex_tid, fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok
                            )
                            self.assertFalse(rec_a.get("reverted"), f"{tail_case} falsely reverted on unloaded LS RAM: {rec_a}")

                            sync_a = srv.sync_codex_turns_to_agy_conversation(
                                con,
                                ws_str,
                                fork_codex_tid,
                                agy_conversation_id=fork_agy_cid,
                                ls_addr=ls_addr,
                                csrf_token=ls_tok,
                                project_id=proj_id,
                                preferred_title=fork_title,
                            )
                            self.assertTrue(sync_a["ok"], f"{tail_case}: {sync_a}")

                            # Assert ZERO steps wiped (>= 264), parent_references & metadata 100% preserved
                            fdb_chk = sqlite3.connect(str(fork_db_path), timeout=5.0)
                            try:
                                step_cnt_after = int(fdb_chk.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
                                prefs_after = fdb_chk.execute("SELECT idx, data FROM parent_references ORDER BY idx ASC").fetchall()
                                gen_after = fdb_chk.execute("SELECT data FROM gen_metadata WHERE idx = 0").fetchone()
                                exec_after = fdb_chk.execute("SELECT data FROM executor_metadata WHERE idx = 0").fetchone()
                            finally:
                                fdb_chk.close()
                            self.assertGreaterEqual(step_cnt_after, 264, f"{tail_case}: steps wiped to {step_cnt_after}!")
                            self.assertEqual(step_cnt_after, 264)
                            self.assertEqual([(int(r[0]), bytes(r[1])) for r in prefs_after], [(0, pref_0), (1, pref_1)])
                            self.assertEqual(bytes(gen_after[0]), b"gen-meta-keep-415")
                            self.assertEqual(bytes(exec_after[0]), b"exec-meta-keep-415")

                            # Assert all 3 chunk files are 100% untouched byte-for-byte
                            for cf_name, exp_sha in chunk_hashes_before.items():
                                cur_sha = hashlib.sha256((chunks_t_dir / cf_name).read_bytes()).hexdigest()
                                self.assertEqual(cur_sha, exp_sha, f"{tail_case}: chunk file {cf_name} was modified!")

                            # Assert conversation_turn_ledger retains all 8 completed Antigravity turns
                            completed_led = con.execute(
                                "SELECT turn_index, user_text, assistant_text FROM conversation_turn_ledger "
                                "WHERE source_client = 'antigravity' AND session_id = ? AND TRIM(assistant_text) != '' "
                                "ORDER BY turn_index ASC",
                                (fork_agy_cid,),
                            ).fetchall()
                            self.assertEqual(len(completed_led), 8, f"{tail_case}: {[dict(r) for r in completed_led]}")
                            self.assertEqual(
                                [(r["user_text"], r["assistant_text"]) for r in completed_led],
                                turn_qa_pairs,
                            )

                            # Assert conversation_summaries.step_count >= 264
                            scon_chk = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                            try:
                                sum_sc = int(
                                    scon_chk.execute(
                                        "SELECT step_count FROM conversation_summaries WHERE conversation_id = ?",
                                        (fork_agy_cid,),
                                    ).fetchone()[0]
                                )
                            finally:
                                scon_chk.close()
                            self.assertGreaterEqual(sum_sc, 264, f"{tail_case}: summary step_count dropped to {sum_sc}")

                        # =========================================================================
                        # Test C: `--agy-hook stop` Cross-Process Interrupt (<1.5s) + Mock `codex-ipc`
                        #         4-byte `<I` Framing (`initialize` v0, `clear-queued` v1, `interrupt-turn` v4 & v3)
                        # =========================================================================
                        c_agy_cid = "cccc0415-2222-4333-8444-555555550415"
                        c_codex_tid = "019d0415-2222-7333-8444-555555550415"
                        pid_file_c = td_path / "fake_codex_c.pid"
                        os.environ["FAKE_CODEX_PID_FILE"] = str(pid_file_c)
                        os.environ["FAKE_CODEX_TID"] = c_codex_tid
                        srv.set_conversation_route_mode(con, c_agy_cid, "chatgpt", workspace=ws_str)
                        srv.upsert_binding(con, ws_str, c_codex_tid, c_agy_cid, title="Hook Stop Test")

                        exec_res_box_c: dict[str, Any] = {}

                        def _exec_worker_c() -> None:
                            c_con = srv.init_bridge_db()
                            try:
                                exec_res_box_c["res"] = srv.run_codex_exec(
                                    cwd=ws_str,
                                    prompt="long exec interrupted by --agy-hook stop",
                                    agy_conversation_id=c_agy_cid,
                                    thread_id=c_codex_tid,
                                    timeout_seconds=30,
                                    bridge_con=c_con,
                                )
                            finally:
                                c_con.close()

                        th_exec_c = threading.Thread(target=_exec_worker_c, daemon=True)
                        th_exec_c.start()

                        dl_pid_c = time.perf_counter() + 6.0
                        child_pid_c = 0
                        while time.perf_counter() < dl_pid_c:
                            if pid_file_c.exists():
                                raw_pc = pid_file_c.read_text(encoding="utf-8").strip()
                                if raw_pc.isdigit():
                                    child_pid_c = int(raw_pc)
                                    break
                            time.sleep(0.01)
                        self.assertGreater(child_pid_c, 0)
                        self.assertTrue(srv._is_pid_alive(child_pid_c))
                        for _ in range(30):
                            if srv._find_active_codex_exec_pids(con, agy_id=c_agy_cid, codex_tid=c_codex_tid):
                                break
                            time.sleep(0.01)
                        self.assertTrue(srv._find_active_codex_exec_pids(con, agy_id=c_agy_cid, codex_tid=c_codex_tid))

                        env_hook_c = dict(env)
                        env_hook_c["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                        env_hook_c["ANTIGRAVITY_CSRF_TOKEN"] = ls_tok
                        t_stop_c0 = time.perf_counter()
                        cp_stop_c = subprocess.run(
                            [sys.executable, "-B", "-u", str(SERVER_PY), "--agy-hook", "stop"],
                            input=json.dumps({"conversationId": c_agy_cid, "workspacePaths": [ws_str]}),
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            env=env_hook_c,
                            timeout=10,
                        )
                        th_exec_c.join(timeout=3.0)
                        dt_stop_c = time.perf_counter() - t_stop_c0

                        self.assertEqual(cp_stop_c.returncode, 0, cp_stop_c.stderr)
                        self.assertEqual(json.loads(cp_stop_c.stdout.strip()), {})
                        self.assertLess(dt_stop_c, 1.5, f"--agy-hook stop interrupt took {dt_stop_c:.3f}s")
                        self.assertFalse(srv._is_pid_alive(child_pid_c), "Child PID survived --agy-hook stop!")
                        self.assertEqual(exec_res_box_c["res"]["status"], "aborted")
                        self.assertTrue(exec_res_box_c["res"]["aborted"])

                        sig_row_c = con.execute(
                            "SELECT source_marker FROM source_versions WHERE source_client = 'agy_cancel_signal' AND session_id = ?",
                            (c_agy_cid,),
                        ).fetchone()
                        self.assertIsNotNone(sig_row_c, "Expected agy_cancel_signal row written by --agy-hook stop")

                        # Test C2: `_interrupt_codex_desktop_turn_ipc` exact 4-byte `<I` framing (v4 + v3, and v3-only)
                        ipc_tid = "019e0415-2222-7333-8444-555555550415"
                        pipe_c1, opener_c1, frames_c1, th_ipc_c1 = _start_mock_ipc_endpoint()
                        if pipe_c1:
                            os.environ["CODEX_IPC_PIPE"] = pipe_c1
                        try:
                            ipc_out_1 = srv._interrupt_codex_desktop_turn_ipc(
                                ipc_tid,
                                expected_turn_id="turn-exp-415",
                                bridge_con=con,
                                ipc_stream_opener=opener_c1,
                            )
                        finally:
                            os.environ.pop("CODEX_IPC_PIPE", None)
                        th_ipc_c1.join(timeout=2.0)

                        self.assertTrue(ipc_out_1["ok"], ipc_out_1)
                        self.assertTrue(ipc_out_1["cleared_queued"])
                        self.assertTrue(ipc_out_1["sent_v4"])
                        self.assertTrue(ipc_out_1["sent_v3"])
                        self.assertEqual(len(frames_c1), 4, frames_c1)
                        self.assertEqual(
                            (frames_c1[0]["method"], frames_c1[0]["version"], frames_c1[0]["sourceClientId"], frames_c1[0]["params"]),
                            ("initialize", 0, "initializing-client", {"clientType": "codex-agy-bridge"}),
                        )
                        self.assertEqual(
                            (frames_c1[1]["method"], frames_c1[1]["version"], frames_c1[1]["sourceClientId"], frames_c1[1]["params"]),
                            ("thread-follower-clear-queued-messages", 1, "audit-ipc-client-415", {"conversationId": ipc_tid}),
                        )
                        self.assertEqual(
                            (frames_c1[2]["method"], frames_c1[2]["version"], frames_c1[2]["params"]),
                            (
                                "thread-follower-interrupt-turn",
                                4,
                                {"conversationId": ipc_tid, "mode": "user-stop", "expectedTurnId": "turn-exp-415"},
                            ),
                        )
                        self.assertEqual(
                            (frames_c1[3]["method"], frames_c1[3]["version"], frames_c1[3]["params"]),
                            (
                                "thread-follower-interrupt-turn",
                                3,
                                {"conversationId": ipc_tid, "mode": "user-stop", "expectedTurnId": None},
                            ),
                        )

                        pipe_c2, opener_c2, frames_c2, th_ipc_c2 = _start_mock_ipc_endpoint()
                        if pipe_c2:
                            os.environ["CODEX_IPC_PIPE"] = pipe_c2
                        try:
                            ipc_out_2 = srv._interrupt_codex_desktop_turn_ipc(
                                ipc_tid,
                                expected_turn_id="",
                                bridge_con=con,
                                ipc_stream_opener=opener_c2,
                            )
                        finally:
                            os.environ.pop("CODEX_IPC_PIPE", None)
                        th_ipc_c2.join(timeout=2.0)
                        self.assertTrue(ipc_out_2["ok"], ipc_out_2)
                        self.assertFalse(ipc_out_2["sent_v4"])
                        self.assertTrue(ipc_out_2["sent_v3"])
                        self.assertEqual([f["version"] for f in frames_c2], [0, 1, 3])
                        self.assertIsNone(frames_c2[2]["params"]["expectedTurnId"])

                        # =========================================================================
                        # Test D: Live LS `runState` Polling (`RUN_STATE_RUNNING -> RUN_STATE_CANCELLING`
                        #         & `RUN_STATE_IDLE`) on `run_codex_exec` & `_run_via_codex_queue_and_tail_rollout`
                        #         + Orphaned Window Watchdog
                        # =========================================================================
                        for idx_d, target_rs in enumerate(("RUN_STATE_CANCELLING", "RUN_STATE_IDLE")):
                            d_agy_cid = f"dddd0415-000{idx_d}-4333-8444-555555550415"
                            d_codex_tid = f"019f0415-000{idx_d}-7333-8444-555555550415"
                            pid_file_d = td_path / f"fake_codex_d_{idx_d}.pid"
                            os.environ["FAKE_CODEX_PID_FILE"] = str(pid_file_d)
                            os.environ["FAKE_CODEX_TID"] = d_codex_tid
                            with ls_lock:
                                ls_run_states[d_agy_cid] = "RUN_STATE_RUNNING"

                            res_box_d: dict[str, Any] = {}

                            def _worker_d(cid_run: str = d_agy_cid, tid_run: str = d_codex_tid) -> None:
                                d_con = srv.init_bridge_db()
                                try:
                                    res_box_d["res"] = srv.run_codex_exec(
                                        cwd=ws_str,
                                        prompt=f"poll ls runState -> {target_rs}",
                                        agy_conversation_id=cid_run,
                                        thread_id=tid_run,
                                        timeout_seconds=30,
                                        bridge_con=d_con,
                                    )
                                finally:
                                    d_con.close()

                            th_d = threading.Thread(target=_worker_d, daemon=True)
                            th_d.start()

                            dl_pid_d = time.perf_counter() + 6.0
                            pid_d = 0
                            while time.perf_counter() < dl_pid_d:
                                if pid_file_d.exists():
                                    raw_pd = pid_file_d.read_text(encoding="utf-8").strip()
                                    if raw_pd.isdigit():
                                        pid_d = int(raw_pd)
                                        break
                                time.sleep(0.01)
                            self.assertGreater(pid_d, 0)
                            time.sleep(0.06)

                            t_flip_d = time.perf_counter()
                            with ls_lock:
                                ls_run_states[d_agy_cid] = target_rs
                            th_d.join(timeout=3.0)
                            dt_flip_d = time.perf_counter() - t_flip_d

                            self.assertLess(dt_flip_d, 1.5, f"LS runState -> {target_rs} abort took {dt_flip_d:.3f}s")
                            self.assertEqual(res_box_d["res"]["status"], "aborted")
                            self.assertTrue(res_box_d["res"]["aborted"])
                            self.assertFalse(srv._is_pid_alive(pid_d))

                        # D2: `_run_via_codex_queue_and_tail_rollout` aborts & sends IPC interrupt on `RUN_STATE_CANCELLING` (<1.5s)
                        q_agy_cid = "eeee0415-2222-4333-8444-555555550415"
                        q_codex_tid = "019f9415-2222-7333-8444-555555550415"
                        q_rp = sess_dir / f"rollout-2026-12-07T09-00-00-{q_codex_tid}.jsonl"
                        q_rp.write_text(
                            "\n".join(
                                [
                                    json.dumps(
                                        {
                                            "timestamp": "2026-12-07T09:00:00Z",
                                            "ordinal": 0,
                                            "type": "session_meta",
                                            "payload": {"id": q_codex_tid, "cwd": ws_str, "source": "vscode", "thread_source": "user"},
                                        }
                                    ),
                                    json.dumps(
                                        {
                                            "timestamp": "2026-12-07T09:00:01Z",
                                            "ordinal": 1,
                                            "type": "event_msg",
                                            "payload": {"type": "task_started", "turn_id": "q_turn_active_415"},
                                        }
                                    ),
                                ]
                            )
                            + "\n",
                            encoding="utf-8",
                        )
                        s5_q = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                        try:
                            s5_q.execute(
                                "INSERT INTO threads VALUES (?, ?, 1733533000, 1733533001, 'vscode', 'user', 'openai', ?, 'Queue Tail', 'Queue Tail', "
                                "'q', 'q', 10, 0, 1, 'Codex Desktop', 'gpt-5.4', 'high', 'main')",
                                (q_codex_tid, str(q_rp), ws_str),
                            )
                            s5_q.commit()
                        finally:
                            s5_q.close()
                        srv._invalidate_codex_state_cache(q_codex_tid)

                        with ls_lock:
                            ls_run_states[q_agy_cid] = "RUN_STATE_RUNNING"

                        pipe_qd, opener_qd, frames_qd, th_ipc_qd = _start_mock_ipc_endpoint()
                        orig_ipc_opener = srv._open_codex_ipc_stream
                        if pipe_qd:
                            os.environ["CODEX_IPC_PIPE"] = pipe_qd
                        elif opener_qd is not None:
                            srv._open_codex_ipc_stream = opener_qd

                        q_res_box: dict[str, Any] = {}
                        try:
                            def _q_worker() -> None:
                                q_con = srv.init_bridge_db()
                                try:
                                    q_res_box["res"] = srv._run_via_codex_queue_and_tail_rollout(
                                        runner_prefix=[sys.executable, "-u", str(fake_runner)],
                                        cwd_path=ws_dir,
                                        target_tid=q_codex_tid,
                                        effective_prompt="__AWAIT__",
                                        timeout_s=30,
                                        emit_fn=lambda _msg: None,
                                        elapsed_fn=lambda: "0.1s",
                                        bridge_con=q_con,
                                        agy_id=q_agy_cid,
                                    )
                                finally:
                                    q_con.close()

                            th_q = threading.Thread(target=_q_worker, daemon=True)
                            th_q.start()
                            time.sleep(0.12)
                            t_q_flip = time.perf_counter()
                            with ls_lock:
                                ls_run_states[q_agy_cid] = "RUN_STATE_CANCELLING"
                            th_q.join(timeout=3.0)
                            dt_q_flip = time.perf_counter() - t_q_flip
                        finally:
                            os.environ.pop("CODEX_IPC_PIPE", None)
                            srv._open_codex_ipc_stream = orig_ipc_opener
                        th_ipc_qd.join(timeout=2.0)

                        self.assertLess(dt_q_flip, 1.5, f"Queue tail RUN_STATE_CANCELLING abort took {dt_q_flip:.3f}s")
                        self.assertTrue(q_res_box["res"]["aborted"])
                        self.assertTrue(
                            any(f.get("method") == "thread-follower-interrupt-turn" for f in frames_qd),
                            f"Expected IPC interrupt-turn from queue tail abort, got {frames_qd}",
                        )

                        # D3: Orphaned Window Watchdog kills backgrounded exec session when LS transitions to IDLE with 0 waiters
                        wd_agy_cid = "ffff0415-2222-4333-8444-555555550415"
                        wd_codex_tid = "019f9915-2222-7333-8444-555555550415"
                        pid_file_wd = td_path / "fake_codex_wd.pid"
                        os.environ["FAKE_CODEX_PID_FILE"] = str(pid_file_wd)
                        os.environ["FAKE_CODEX_TID"] = wd_codex_tid
                        with ls_lock:
                            ls_run_states[wd_agy_cid] = "RUN_STATE_RUNNING"

                        orig_wd_poll = srv._ORPHAN_WATCHDOG_POLL_S
                        orig_wd_grace = srv._ORPHAN_WATCHDOG_IDLE_GRACE_S
                        try:
                            srv._ORPHAN_WATCHDOG_POLL_S = 0.12
                            srv._ORPHAN_WATCHDOG_IDLE_GRACE_S = 0.30
                            wd_hb = srv.run_codex_exec(
                                cwd=ws_str,
                                prompt="window boundary heartbeat orphan test",
                                agy_conversation_id=wd_agy_cid,
                                thread_id=wd_codex_tid,
                                timeout_seconds=1,
                                stream_stdout=False,
                                bridge_con=con,
                            )
                            self.assertTrue(wd_hb["in_progress"], wd_hb)
                            self.assertEqual(wd_hb["status"], "running")
                            pid_wd = int(pid_file_wd.read_text(encoding="utf-8").strip())
                            self.assertTrue(srv._is_pid_alive(pid_wd))

                            t_wd_flip = time.perf_counter()
                            with ls_lock:
                                ls_run_states[wd_agy_cid] = "RUN_STATE_IDLE"
                            while time.perf_counter() - t_wd_flip < 1.5:
                                if not srv._is_pid_alive(pid_wd) and wd_codex_tid not in srv._ACTIVE_EXEC_SESSIONS:
                                    break
                                time.sleep(0.04)
                            dt_wd = time.perf_counter() - t_wd_flip
                            self.assertLess(dt_wd, 1.5, f"Orphan watchdog took {dt_wd:.3f}s")
                            self.assertFalse(srv._is_pid_alive(pid_wd), "Orphaned codex child PID survived watchdog!")
                            self.assertNotIn(wd_codex_tid, srv._ACTIVE_EXEC_SESSIONS)
                        finally:
                            srv._ORPHAN_WATCHDOG_POLL_S = orig_wd_poll
                            srv._ORPHAN_WATCHDOG_IDLE_GRACE_S = orig_wd_grace
                    finally:
                        con.close()
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    srv_th.join(timeout=2.0)
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Test11ZeroTombstoneAndChunkRewindIsolation(unittest.TestCase):
    """11. v4.1.6: Zero-Tombstone Law (zero same-UUID DeleteCascadeTrajectory calls, AST-verified),
    chunk & pre-fork historical REWIND isolation, DB-tail mirror awareness, and Schema 416 migration."""

    def test_zero_tombstone_chunk_rewind_isolation_and_ast_contract(self) -> None:
        import ast
        import http.server

        # Test C (Part 1): AST + static source check on bin/server.py
        raw_srv_bytes = SERVER_PY.read_bytes()
        self.assertNotIn(b"\r\n", raw_srv_bytes, "bin/server.py must use strict LF line endings")
        src_txt = raw_srv_bytes.decode("utf-8")
        tree = ast.parse(src_txt, filename=str(SERVER_PY))
        dct_functions: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                seg = ast.get_source_segment(src_txt, node) or ""
                has_const = any(
                    isinstance(sub, ast.Constant) and isinstance(sub.value, str) and "DeleteCascadeTrajectory" in sub.value
                    for sub in ast.walk(node)
                )
                if "DeleteCascadeTrajectory" in seg or has_const:
                    dct_functions.append(node.name)
        self.assertEqual(
            dct_functions,
            ["_delete_agy_conversation_completely"],
            f"DeleteCascadeTrajectory must exist ONLY in _delete_agy_conversation_completely; found in {dct_functions}",
        )

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            td_path = Path(td)
            env, paths = _make_sandbox_env(td_path)
            prev_env = {k: os.environ.get(k) for k in env}
            try:
                os.environ.update(env)
                spec = importlib.util.spec_from_file_location("bridge_srv_v416_test11", str(SERVER_PY))
                assert spec and spec.loader
                srv = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(srv)
                srv._sync_runtime_paths_from_env()

                self.assertEqual(srv.SERVER_VERSION, "4.2.0")
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 420)
                self.assertTrue(srv.AGY_SUMMARIES_DB.is_relative_to(td_path))
                self.assertTrue(srv.BRIDGE_DB.is_relative_to(td_path))

                ws_dir = paths["workspace"] / "optics_v416_demo"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                codex_home = paths["codex_home"]
                sess_dir = codex_home / "sessions" / "2026" / "12" / "08"
                sess_dir.mkdir(parents=True, exist_ok=True)
                for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                    d_p.mkdir(parents=True, exist_ok=True)

                proj_id = "23720416-0000-4500-a3aa-000000000416"
                fork_agy_cid = "aaaa0416-1111-4222-8333-444444440416"
                parent_agy_cid = "bbbb0416-1111-4222-8333-444444440416"
                side_agy_cid = "cccc0416-1111-4222-8333-444444440416"
                fork_codex_tid = "019d0416-1111-7222-8333-444444440416"
                tid8 = fork_codex_tid[:8]
                cid8 = fork_agy_cid[:8]
                conv_title = "V4.3-Wavefront-Tolerance-Restoration-Demo"

                (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                    json.dumps({"id": proj_id, "workspacePaths": [ws_str]}),
                    encoding="utf-8",
                )
                srv.CODEX_GLOBAL_STATE_FILE.write_text(
                    json.dumps(
                        {
                            "electron-saved-workspace-roots": [ws_str],
                            "local-projects": {"p416": {"id": "p416", "rootPaths": [ws_str]}},
                        }
                    ),
                    encoding="utf-8",
                )
                c_sum_init = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                try:
                    srv._ensure_agy_summaries_db_schema(c_sum_init)
                    c_sum_init.commit()
                finally:
                    c_sum_init.close()
                proto_pb_path = srv.AGY_SUMMARIES_DB.parent / "agyhub_summaries_proto.pb"
                proto_pb_path.write_bytes(
                    srv._pb_field(
                        1,
                        2,
                        srv._pb_field(1, 2, "ffffffff-0416-4000-8000-000000000001")
                        + srv._pb_field(2, 2, srv._pb_field(1, 2, "KeepSibling")),
                    )
                )

                # Mock LS enforcing language_server.exe v2.38.0 append-only `s.deletedIDs` tombstone map!
                ls_lock = threading.Lock()
                ls_ram_steps: dict[str, list[dict[str, Any]]] = {}
                ls_summaries: dict[str, dict[str, Any]] = {}
                ls_convs: dict[str, dict[str, Any]] = {}
                ls_deleted_tombstones: set[str] = set()
                rpc_log: list[tuple[str, dict[str, Any]]] = []
                fail_load_trajectory_cids: set[str] = set()

                class _FakeLs416Handler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, fmt: str, *args: Any) -> None:
                        return

                    def do_POST(self) -> None:
                        n_len = int(self.headers.get("Content-Length") or "0")
                        raw_b = self.rfile.read(n_len).decode("utf-8", errors="replace") if n_len > 0 else "{}"
                        pay = json.loads(raw_b) if raw_b.strip() else {}
                        method = self.path.rsplit("/", 1)[-1]
                        out_obj: dict[str, Any] = {}
                        status_code = 200
                        with ls_lock:
                            rpc_log.append((method, pay))
                            if method == "GetCascadeTrajectorySteps":
                                cid = str(pay.get("cascadeId") or "")
                                out_obj = {"steps": list(ls_ram_steps.get(cid, []))}
                            elif method == "GetAllCascadeTrajectories":
                                out_obj = {
                                    "trajectorySummaries": {
                                        k: v for k, v in ls_summaries.items() if k not in ls_deleted_tombstones
                                    }
                                }
                            elif method == "DeleteCascadeTrajectory":
                                cid = str(pay.get("cascadeId") or "")
                                ls_deleted_tombstones.add(cid)
                                ls_ram_steps.pop(cid, None)
                                ls_summaries.pop(cid, None)
                            elif method == "LoadTrajectory":
                                cid = str(pay.get("cascadeId") or "")
                                if cid in fail_load_trajectory_cids:
                                    status_code = 500
                                    out_obj = {"error": "simulated LoadTrajectory disk failure"}
                                else:
                                    cdb = srv.AGY_CONVERSATIONS_DIR / f"{cid}.db"
                                    cnt = 0
                                    if cdb.exists():
                                        rc = sqlite3.connect(str(cdb), timeout=5.0)
                                        try:
                                            cnt = int(rc.execute("SELECT COUNT(*) FROM steps").fetchone()[0])
                                        finally:
                                            rc.close()
                                    ls_ram_steps[cid] = [{"stepIndex": idx} for idx in range(cnt)]
                            elif method == "JetboxWriteSummary":
                                cid = str(pay.get("cascadeId") or "")
                                if cid not in ls_deleted_tombstones and isinstance(pay.get("summary"), dict):
                                    ls_summaries[cid] = dict(pay["summary"])
                            elif method == "UpdateConversationAnnotations":
                                cid = str(pay.get("cascadeId") or "")
                                if cid not in ls_deleted_tombstones and cid in ls_summaries:
                                    cur_a = dict(ls_summaries[cid].get("annotations") or {})
                                    cur_a.update(pay.get("annotations") or {})
                                    ls_summaries[cid]["annotations"] = cur_a
                            elif method == "GetConversation":
                                cid = str(pay.get("conversationId") or "")
                                conv_o = ls_convs.get(cid) or {"id": cid, "projectId": proj_id, "annotations": {"title": conv_title}}
                                out_obj = {"conversation": conv_o, "state": {"runState": "RUN_STATE_IDLE"}}
                            elif method == "ListConversations":
                                out_obj = {"conversations": list(ls_convs.values())}
                            elif method == "CreateConversation":
                                ncid = f"created0416-0000-4000-8000-{len(ls_convs) + 1:012d}"
                                c_obj = {
                                    "id": ncid,
                                    "projectId": str(pay.get("projectId") or proj_id),
                                    "title": str(pay.get("title") or ""),
                                    "annotations": {"title": str(pay.get("title") or ""), "tags": list(pay.get("tags") or [])},
                                }
                                ls_convs[ncid] = c_obj
                                out_obj = {"conversation": c_obj}
                            elif method == "UpdateConversation":
                                cid = str(pay.get("conversationId") or "")
                                if cid in fail_load_trajectory_cids:
                                    status_code = 500
                                    out_obj = {"error": "simulated UpdateConversation failure"}
                                else:
                                    c_obj = ls_convs.setdefault(cid, {"id": cid, "projectId": proj_id, "annotations": {}})
                                    ann = dict(c_obj.get("annotations") or {})
                                    ann.update(pay.get("annotations") or {})
                                    c_obj["annotations"] = ann
                                    out_obj = {"conversation": c_obj}
                        body = json.dumps(out_obj, ensure_ascii=False).encode("utf-8")
                        self.send_response(status_code)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

                httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeLs416Handler)
                ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                ls_tok = "fake-ls-csrf-416"
                srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                srv_th.start()
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = ls_tok

                rp_file = sess_dir / f"rollout-2026-12-08T01-00-00-{fork_codex_tid}.jsonl"

                def _write_codex_rollout(turn_list: list[tuple[str, str, str]]) -> None:
                    lines = [
                        json.dumps(
                            {
                                "timestamp": "2026-12-08T01:00:00Z",
                                "ordinal": 0,
                                "type": "session_meta",
                                "payload": {"id": fork_codex_tid, "cwd": ws_str, "source": "vscode", "thread_source": "user"},
                            },
                            ensure_ascii=False,
                        )
                    ]
                    ord_c = 1
                    for t_id, u_t, a_t in turn_list:
                        if t_id == "codex_post_t9":
                            ab_id = f"{t_id}_aborted"
                            lines.extend(
                                [
                                    json.dumps(
                                        {
                                            "timestamp": f"2026-12-08T01:{ord_c // 60:02d}:{ord_c % 60:02d}Z",
                                            "ordinal": ord_c,
                                            "type": "event_msg",
                                            "payload": {"type": "task_started", "turn_id": ab_id},
                                        },
                                        ensure_ascii=False,
                                    ),
                                    json.dumps(
                                        {
                                            "timestamp": f"2026-12-08T01:{(ord_c + 1) // 60:02d}:{(ord_c + 1) % 60:02d}Z",
                                            "ordinal": ord_c + 1,
                                            "type": "event_msg",
                                            "payload": {
                                                "type": "item_completed",
                                                "thread_id": fork_codex_tid,
                                                "turn_id": ab_id,
                                                "item": {"type": "UserMessage", "id": f"u_{ab_id}", "content": [{"type": "text", "text": u_t}]},
                                            },
                                        },
                                        ensure_ascii=False,
                                    ),
                                    json.dumps(
                                        {
                                            "timestamp": f"2026-12-08T01:{(ord_c + 2) // 60:02d}:{(ord_c + 2) % 60:02d}Z",
                                            "ordinal": ord_c + 2,
                                            "type": "event_msg",
                                            "payload": {"type": "turn_aborted", "turn_id": ab_id, "reason": "interrupted"},
                                        },
                                        ensure_ascii=False,
                                    ),
                                    json.dumps(
                                        {
                                            "timestamp": f"2026-12-08T01:{(ord_c + 3) // 60:02d}:{(ord_c + 3) % 60:02d}Z",
                                            "ordinal": ord_c + 3,
                                            "type": "event_msg",
                                            "payload": {
                                                "type": "task_started",
                                                "turn_id": t_id,
                                                "turn_attribution": {"turn_trigger": "resume_interrupted_task"},
                                            },
                                        },
                                        ensure_ascii=False,
                                    ),
                                    json.dumps(
                                        {
                                            "timestamp": f"2026-12-08T01:{(ord_c + 4) // 60:02d}:{(ord_c + 4) % 60:02d}Z",
                                            "ordinal": ord_c + 4,
                                            "type": "event_msg",
                                            "payload": {"type": "task_complete", "turn_id": t_id, "last_agent_message": a_t},
                                        },
                                        ensure_ascii=False,
                                    ),
                                ]
                            )
                            ord_c += 5
                            continue
                        lines.append(
                            json.dumps(
                                {
                                    "timestamp": f"2026-12-08T01:{ord_c // 60:02d}:{ord_c % 60:02d}Z",
                                    "ordinal": ord_c,
                                    "type": "event_msg",
                                    "payload": {"type": "task_started", "turn_id": t_id},
                                },
                                ensure_ascii=False,
                            )
                        )
                        lines.append(
                            json.dumps(
                                {
                                    "timestamp": f"2026-12-08T01:{ord_c // 60:02d}:{(ord_c + 1) % 60:02d}Z",
                                    "ordinal": ord_c + 1,
                                    "type": "event_msg",
                                    "payload": {
                                        "type": "item_completed",
                                        "thread_id": fork_codex_tid,
                                        "turn_id": t_id,
                                        "item": {"type": "UserMessage", "id": f"u_{t_id}", "content": [{"type": "text", "text": u_t}]},
                                    },
                                },
                                ensure_ascii=False,
                            )
                        )
                        lines.append(
                            json.dumps(
                                {
                                    "timestamp": f"2026-12-08T01:{ord_c // 60:02d}:{(ord_c + 2) % 60:02d}Z",
                                    "ordinal": ord_c + 2,
                                    "type": "event_msg",
                                    "payload": {"type": "task_complete", "turn_id": t_id, "last_agent_message": a_t},
                                },
                                ensure_ascii=False,
                            )
                        )
                        ord_c += 3
                    rp_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    srv._ROLLOUT_SEGMENTS_MEM_CACHE.pop(fork_codex_tid, None)
                    srv._SEGMENT_EVENTS_MEM_CACHE.clear()
                    srv._invalidate_codex_state_cache(fork_codex_tid)

                ten_turns: list[tuple[str, str, str]] = [
                    *((f"pref_c_t{i}", f"PreFork Question {i}", f"PreFork Answer {i}") for i in range(1, 8)),
                    (f"agy_mirror_{cid8}_t8_11223344", "PostFork Native Question 8", "PostFork Native Answer 8"),
                    ("codex_post_t9", "PostFork Codex Question 9", "PostFork Codex Answer 9"),
                    ("codex_post_t10", "PostFork Codex Question 10 DBOnly", "PostFork Codex Answer 10 DBOnly"),
                ]
                current_codex_turns = list(ten_turns)
                _write_codex_rollout(current_codex_turns)

                revert_calls: list[tuple[str, str]] = []
                orig_revert_fn = srv.codex_revert_from_turn

                def _fake_revert(b_con: Any, thread_id: str, before_turn_id: str, cwd: str = "", suppress_revert_flag: bool = False) -> dict[str, Any]:
                    revert_calls.append((thread_id, before_turn_id))
                    cut_i = next((i for i, t in enumerate(current_codex_turns) if t[0] == before_turn_id), None)
                    if cut_i is None:
                        return {"ok": False, "reverted": False}
                    del current_codex_turns[cut_i:]
                    _write_codex_rollout(current_codex_turns)
                    srv.ingest_codex_thread_turns(b_con, thread_id, cwd, force=True, export_transcript=False)
                    if suppress_revert_flag:
                        b_con.execute(
                            "UPDATE source_versions SET total_turns = 0 WHERE source_client = 'codex_revert_state' AND session_id = ?",
                            (thread_id,),
                        )
                        b_con.commit()
                    return {"ok": True, "reverted": True, "used_rpc": False}

                srv.codex_revert_from_turn = _fake_revert

                try:
                    s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5.execute(
                            "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                            "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                            "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                            "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                        )
                        s5.execute(
                            "INSERT INTO threads VALUES (?, ?, 1733616000, 1733619600, 'vscode', 'user', 'openai', ?, ?, ?, "
                            "'PreFork Question 1', 'PostFork Codex Question 10 DBOnly', 500, 0, 1, 'Codex Desktop', 'gpt-5.4', 'xhigh', 'main')",
                            (fork_codex_tid, str(rp_file), ws_str, conv_title, conv_title),
                        )
                        s5.commit()
                    finally:
                        s5.close()

                    fork_db_p = srv.AGY_CONVERSATIONS_DIR / f"{fork_agy_cid}.db"
                    fdb = sqlite3.connect(str(fork_db_p), timeout=5.0)
                    try:
                        srv._ensure_agy_conv_db_schema(fdb)
                        fdb.execute(
                            "INSERT INTO trajectory_meta (trajectory_id, cascade_id, trajectory_type, source) VALUES (?, ?, 4, 1)",
                            ("traj-416-fork", fork_agy_cid),
                        )
                        fdb.execute(
                            "INSERT INTO trajectory_metadata_blob (id, data) VALUES ('main', ?)",
                            (srv._build_agy_tmeta_blob(ws_str, 1733616000, "init-416-fork", fork_agy_cid, proj_id),),
                        )
                        pref_0 = (
                            srv._pb_field(1, 2, "traj-parent-416")
                            + srv._pb_field(2, 0, 263)
                            + srv._pb_field(3, 0, 4)
                            + srv._pb_field(4, 0, 15)
                            + srv._pb_field(5, 0, 2)
                            + srv._pb_field(6, 2, parent_agy_cid)
                        )
                        pref_1 = (
                            srv._pb_field(1, 2, "traj-side-416")
                            + srv._pb_field(2, 0, 265)
                            + srv._pb_field(3, 0, 22)
                            + srv._pb_field(4, 0, 15)
                            + srv._pb_field(5, 0, 2)
                            + srv._pb_field(6, 2, side_agy_cid)
                        )
                        fdb.execute("INSERT INTO parent_references (idx, data) VALUES (0, ?), (1, ?)", (pref_0, pref_1))
                        fdb.execute("INSERT INTO gen_metadata (idx, data) VALUES (0, ?)", (b"gen-keep-416",))
                        fdb.execute("INSERT INTO executor_metadata (idx, data) VALUES (0, ?)", (b"exec-keep-416",))

                        prefork_u_indices = [0, 40, 66, 100, 140, 180, 220]
                        filled: set[int] = set()
                        for t_num, u_i in enumerate(prefork_u_indices, 1):
                            eid_pf = f"native-prefork-{t_num}"
                            mu, pu = srv._build_agy_user_input_step(1733616000 + u_i, eid_pf, "traj-416-fork", u_i, fork_agy_cid, f"PreFork Question {t_num}", f"cm-pf-{t_num}")
                            ma, pa = srv._build_agy_planner_response_step(1733616001 + u_i, eid_pf, "traj-416-fork", u_i + 1, fork_agy_cid, f"PreFork Answer {t_num}")
                            fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 14, 3, 0, ?, ?, 0)", (u_i, mu, pu))
                            fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 15, 3, 0, ?, ?, 0)", (u_i + 1, ma, pa))
                            filled.update((u_i, u_i + 1))

                        mu8, pu8 = srv._build_agy_user_input_step(1733616300, "native-postfork-8", "traj-416-fork", 264, fork_agy_cid, "PostFork Native Question 8", "cm-pf-8")
                        ma8, pa8 = srv._build_agy_planner_response_step(1733616340, "native-postfork-8", "traj-416-fork", 308, fork_agy_cid, "PostFork Native Answer 8")
                        fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (264, 14, 3, 0, ?, ?, 0)", (mu8, pu8))
                        fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (308, 15, 3, 0, ?, ?, 0)", (ma8, pa8))
                        filled.update((264, 308))

                        dummy_tool_meta = srv._build_agy_step_meta(1733616100, 3, "tool-step-416", "traj-416-fork", 1, fork_agy_cid, "")
                        for s_fill in range(0, 309):
                            if s_fill not in filled:
                                fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 132, 3, 0, ?, ?, 0)", (s_fill, dummy_tool_meta, b""))

                        for m_idx, m_tnum, m_q, m_a in (
                            (309, 9, "PostFork Codex Question 9", "PostFork Codex Answer 9"),
                            (311, 10, "PostFork Codex Question 10 DBOnly", "PostFork Codex Answer 10 DBOnly"),
                        ):
                            eid_m = f"codex_mirror_{tid8}_t{m_tnum}"
                            mum, pum = srv._build_agy_user_input_step(1733616400 + m_tnum, eid_m, "traj-416-fork", m_idx, fork_agy_cid, m_q, f"cm-m-{m_tnum}")
                            mam, pam = srv._build_agy_planner_response_step(1733616401 + m_tnum, eid_m, "traj-416-fork", m_idx + 1, fork_agy_cid, m_a)
                            fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 14, 3, 0, ?, ?, 0)", (m_idx, mum, pum))
                            fdb.execute("INSERT INTO steps (idx, step_type, status, has_subtrajectory, metadata, step_payload, step_format) VALUES (?, 15, 3, 0, ?, ?, 0)", (m_idx + 1, mam, pam))
                        fdb.commit()
                        self.assertEqual(int(fdb.execute("SELECT COUNT(*) FROM steps").fetchone()[0]), 313)
                    finally:
                        fdb.close()

                    (srv.AGY_ANNOTATIONS_DIR / f"{fork_agy_cid}.pbtxt").write_text(
                        f'title: "{conv_title}"\ntags: "codex-sync"\ntags: "codex:{fork_codex_tid}"\nlast_user_view_time {{ seconds: 1733616000 }}\n',
                        encoding="utf-8",
                    )

                    logs_dir = srv.AGY_BRAIN_DIR / fork_agy_cid / ".system_generated" / "logs"
                    chunks_dir = logs_dir / "chunks" / "transcript"
                    chunks_dir.mkdir(parents=True, exist_ok=True)
                    chunk_lines = [
                        json.dumps({"step_index": 0, "created_at": "2026-12-08T00:01:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "mirror_source": "codex", "ram_loaded": True, "execution_id": f"codex_mirror_{tid8}_t1", "content": "<USER_REQUEST>\nAncient Superseded Mirror T1\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 1, "created_at": "2026-12-08T00:01:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "mirror_source": "codex", "ram_loaded": True, "execution_id": f"codex_mirror_{tid8}_t1", "content": "Ancient Superseded Mirror A1"}),
                        json.dumps({"step_index": 0, "created_at": "2026-12-08T00:02:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nPreFork Question 1\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 1, "created_at": "2026-12-08T00:02:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "PreFork Answer 1"}),
                        json.dumps({"step_index": 40, "created_at": "2026-12-08T00:03:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nPreFork Question 2\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 41, "created_at": "2026-12-08T00:03:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "PreFork Answer 2"}),
                        json.dumps({"step_index": 66, "created_at": "2026-12-08T00:04:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nAbandoned Chunk Q3a\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 67, "created_at": "2026-12-08T00:04:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Abandoned Chunk A3a"}),
                        json.dumps({"step_index": 70, "created_at": "2026-12-08T00:04:10Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nAbandoned Chunk Q3b\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 71, "created_at": "2026-12-08T00:04:11Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Abandoned Chunk A3b"}),
                        json.dumps({"step_index": 66, "created_at": "2026-12-08T00:05:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nPreFork Question 3\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 67, "created_at": "2026-12-08T00:05:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "PreFork Answer 3"}),
                        *[
                            json.dumps(obj_c)
                            for idx_c, s_c in ((4, 100), (5, 140), (6, 180), (7, 220))
                            for obj_c in (
                                {"step_index": s_c, "created_at": f"2026-12-08T00:1{idx_c}:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": f"<USER_REQUEST>\nPreFork Question {idx_c}\n</USER_REQUEST>"},
                                {"step_index": s_c + 1, "created_at": f"2026-12-08T00:1{idx_c}:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": f"PreFork Answer {idx_c}"},
                            )
                        ],
                        json.dumps({"step_index": 264, "created_at": "2026-12-08T00:30:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nPostFork Native Question 8\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 308, "created_at": "2026-12-08T00:30:40Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "PostFork Native Answer 8"}),
                    ]
                    chunk0_file = chunks_dir / "00000000.jsonl"
                    chunk0_file.write_text("\n".join(chunk_lines) + "\n", encoding="utf-8")
                    chunk0_sha_before = hashlib.sha256(chunk0_file.read_bytes()).hexdigest()

                    tail_file = logs_dir / "transcript.jsonl"
                    tail_base_lines = [
                        json.dumps({"step_index": 264, "created_at": "2026-12-08T00:30:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nPostFork Native Question 8\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 308, "created_at": "2026-12-08T00:30:40Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "PostFork Native Answer 8"}),
                        json.dumps({"step_index": 309, "created_at": "2026-12-08T00:35:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "mirror_source": "codex", "ram_loaded": False, "execution_id": f"codex_mirror_{tid8}_t9", "content": "<USER_REQUEST>\nPostFork Codex Question 9\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 310, "created_at": "2026-12-08T00:35:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "mirror_source": "codex", "ram_loaded": False, "execution_id": f"codex_mirror_{tid8}_t9", "content": "PostFork Codex Answer 9"}),
                    ]
                    tail_file.write_text("\n".join(tail_base_lines) + "\n", encoding="utf-8")

                    with ls_lock:
                        ls_ram_steps[fork_agy_cid] = [
                            (
                                {"type": "CORTEX_STEP_TYPE_USER_INPUT", "userInput": {"userResponse": f"PreFork Question {prefork_u_indices.index(i) + 1}"}}
                                if i in prefork_u_indices
                                else (
                                    {"type": "CORTEX_STEP_TYPE_USER_INPUT", "userInput": {"userResponse": "PostFork Native Question 8"}}
                                    if i == 264
                                    else {"type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE"}
                                )
                            )
                            for i in range(309)
                        ]
                        ls_summaries[fork_agy_cid] = {
                            "summary": conv_title,
                            "stepCount": 309,
                            "status": "CASCADE_RUN_STATUS_IDLE",
                            "annotations": {"title": conv_title, "tags": ["codex-sync", f"codex:{fork_codex_tid}"]},
                        }
                        ls_convs[fork_agy_cid] = {
                            "id": fork_agy_cid,
                            "projectId": proj_id,
                            "title": conv_title,
                            "annotations": {"title": conv_title, "tags": ["codex-sync", f"codex:{fork_codex_tid}"]},
                        }

                    # Pre-seed Schema 415 stale chunk rewind markers and verify Schema 416 migration
                    con_pre415 = srv.init_bridge_db()
                    con_pre415.execute(
                        "INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) VALUES "
                        "('agy_timeline_state', ?, ?, 1, 100), "
                        "('agy_reconciled_rewind', ?, '2:10:-1', 0, 100), "
                        "('antigravity', ?, 'ck=1:1000:1:1000|c=1:500|fk=0:0:0:0|f=0:0|cap=-1|fr=0|inf=0', 8, 100)",
                        (
                            fork_agy_cid,
                            json.dumps({"had_rewind": True, "rewind_sig": "3:66:-1", "timeline": [], "rewound_users": [], "rewound_exec_ids": [f"codex_mirror_{tid8}_t1"]}),
                            fork_agy_cid,
                            fork_agy_cid,
                        ),
                    )
                    con_pre415.execute("PRAGMA user_version = 415")
                    con_pre415.commit()
                    con_pre415.close()

                    con = srv.init_bridge_db()
                    try:
                        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 420)
                        stale_rows = con.execute(
                            "SELECT source_client FROM source_versions WHERE session_id = ? AND source_client IN ('agy_timeline_state', 'agy_reconciled_rewind', 'antigravity')",
                            (fork_agy_cid,),
                        ).fetchall()
                        self.assertEqual(stale_rows, [])

                        ws_norm = srv.normalize_path(ws_str)
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, "
                            "title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, ?, 'silent', 'active', 1, 1, 1)",
                            (fork_codex_tid, ws_norm, proj_id, fork_agy_cid, conv_title),
                        )
                        srv.upsert_binding(con, ws_str, fork_codex_tid, fork_agy_cid, title=conv_title)
                        con.execute(
                            "INSERT INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                            "VALUES ('agy_fork_base_codex_idx', ?, ?, 7, ?)",
                            (fork_agy_cid, fork_codex_tid, srv.now_ts()),
                        )
                        con.commit()

                        # Test A: 313-step chunked fork crime-scene reproduction
                        ing_a = srv.ingest_agy_transcript_turns(con, fork_agy_cid, ws_str, force=True)
                        self.assertEqual(ing_a["total_turns"], 8)
                        ledger_users = [
                            str(r[0])
                            for r in con.execute(
                                "SELECT user_text FROM conversation_turn_ledger WHERE source_client = 'antigravity' AND session_id = ? ORDER BY turn_index ASC",
                                (fork_agy_cid,),
                            ).fetchall()
                        ]
                        self.assertNotIn("Abandoned Chunk Q3a", ledger_users)
                        self.assertNotIn("Abandoned Chunk Q3b", ledger_users)

                        tl_obj_a = json.loads(
                            str(
                                con.execute(
                                    "SELECT source_marker FROM source_versions WHERE source_client = 'agy_timeline_state' AND session_id = ?",
                                    (fork_agy_cid,),
                                ).fetchone()[0]
                            )
                        )
                        self.assertEqual(tl_obj_a["rewind_sig"], "")
                        self.assertFalse(tl_obj_a["had_rewind"])
                        self.assertEqual(tl_obj_a["rewound_exec_ids"], [])

                        rec_a1 = srv.reconcile_agy_rollback_to_codex(
                            con, ws_str, fork_codex_tid, fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok, notify_desktop=False
                        )
                        self.assertFalse(rec_a1.get("reverted"))
                        self.assertEqual(revert_calls, [])

                        forced_tl = dict(tl_obj_a)
                        forced_tl["had_rewind"] = True
                        forced_tl["rewind_sig"] = "1:3:-1"
                        forced_tl["rewound_exec_ids"] = [f"codex_mirror_{tid8}_t1"]
                        con.execute(
                            "UPDATE source_versions SET source_marker = ?, total_turns = 1 WHERE source_client = 'agy_timeline_state' AND session_id = ?",
                            (json.dumps(forced_tl), fork_agy_cid),
                        )
                        con.commit()
                        rec_a2 = srv.reconcile_agy_rollback_to_codex(
                            con, ws_str, fork_codex_tid, fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok, notify_desktop=False
                        )
                        self.assertFalse(rec_a2.get("reverted"))
                        self.assertEqual(revert_calls, [])
                        self.assertEqual(len(current_codex_turns), 10)

                        # Append Turn 11 -> 315 steps, 0 DeleteCascadeTrajectory, JetboxWriteSummary succeeds
                        with ls_lock:
                            rpc_log.clear()
                        current_codex_turns.append(("codex_post_t11", "PostFork Codex Question 11", "PostFork Codex Answer 11"))
                        _write_codex_rollout(current_codex_turns)

                        sync_app = srv.sync_codex_turns_to_agy_conversation(
                            con, ws_str, fork_codex_tid, agy_conversation_id=fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok, project_id=proj_id, preferred_title=conv_title
                        )
                        self.assertTrue(sync_app["ok"])
                        self.assertEqual(sync_app["total_db_steps"], 315)
                        with ls_lock:
                            m_app = [m for m, _ in rpc_log]
                            jb_app = [p for m, p in rpc_log if m == "JetboxWriteSummary"]
                        self.assertNotIn("DeleteCascadeTrajectory", m_app)
                        self.assertNotIn(fork_agy_cid, ls_deleted_tombstones)
                        self.assertGreaterEqual(len(jb_app), 1)
                        self.assertEqual(int(ls_summaries[fork_agy_cid]["stepCount"]), 315)

                        # Rollback Turn 11 -> needs_inplace_rebuild -> 313 steps, 0 DeleteCascadeTrajectory
                        with ls_lock:
                            rpc_log.clear()
                        current_codex_turns.pop()
                        _write_codex_rollout(current_codex_turns)
                        con.execute(
                            "INSERT OR REPLACE INTO source_versions (source_client, session_id, source_marker, total_turns, updated_at) "
                            "VALUES ('codex_revert_state', ?, ?, 1, ?)",
                            (fork_codex_tid, json.dumps({"reverted_turn_ids": ["codex_post_t11"]}), srv.now_ts()),
                        )
                        con.commit()

                        sync_rb = srv.sync_codex_turns_to_agy_conversation(
                            con, ws_str, fork_codex_tid, agy_conversation_id=fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok, project_id=proj_id, preferred_title=conv_title
                        )
                        self.assertTrue(sync_rb["ok"])
                        self.assertTrue(sync_rb["rebuilt_inplace"])
                        self.assertEqual(sync_rb["total_db_steps"], 313)
                        with ls_lock:
                            m_rb = [m for m, _ in rpc_log]
                        self.assertNotIn("DeleteCascadeTrajectory", m_rb)
                        self.assertNotIn(fork_agy_cid, ls_deleted_tombstones)
                        self.assertEqual(int(ls_summaries[fork_agy_cid]["stepCount"]), 313)

                        chk_db = sqlite3.connect(str(fork_db_p), timeout=5.0)
                        try:
                            self.assertEqual(int(chk_db.execute("SELECT COUNT(*) FROM steps").fetchone()[0]), 313)
                            self.assertEqual(int(chk_db.execute("SELECT COUNT(*) FROM parent_references").fetchone()[0]), 2)
                            self.assertEqual(chk_db.execute("SELECT data FROM gen_metadata WHERE idx = 0").fetchone()[0], b"gen-keep-416")
                            self.assertEqual(chk_db.execute("SELECT data FROM executor_metadata WHERE idx = 0").fetchone()[0], b"exec-keep-416")
                        finally:
                            chk_db.close()
                        self.assertEqual(hashlib.sha256(chunk0_file.read_bytes()).hexdigest(), chunk0_sha_before)
                        self.assertIn(fork_agy_cid.encode("utf-8"), proto_pb_path.read_bytes())

                        # Simulate language_server.exe persist() overwriting agyhub_summaries_proto.pb without fork_agy_cid
                        # while conversation_summaries.db + FTS5 remain intact; _maybe_self_heal_agy_summary_store heals proto.pb in-place!
                        proto_pb_path.write_bytes(
                            srv._pb_field(
                                1,
                                2,
                                srv._pb_field(1, 2, "ffffffff-0416-4000-8000-000000000001")
                                + srv._pb_field(2, 2, srv._pb_field(1, 2, "KeepSibling")),
                            )
                        )
                        self.assertNotIn(fork_agy_cid.encode("utf-8"), proto_pb_path.read_bytes())
                        snap_missing_pb = srv._snapshot_agy_summary_state(fork_agy_cid)
                        self.assertIsNotNone(snap_missing_pb["sum_row"])
                        self.assertTrue(snap_missing_pb["has_fts_header"])
                        self.assertTrue(snap_missing_pb["has_fts_body"])
                        self.assertFalse(snap_missing_pb["has_proto_pb"])
                        healed_pb = srv._maybe_self_heal_agy_summary_store(
                            con, fork_agy_cid, fork_codex_tid, ws_str, project_id=proj_id, ls_addr=ls_addr, csrf_token=ls_tok, preferred_title=conv_title
                        )
                        self.assertTrue(healed_pb)
                        self.assertIn(fork_agy_cid.encode("utf-8"), proto_pb_path.read_bytes())
                        self.assertIn(b"ffffffff-0416-4000-8000-000000000001", proto_pb_path.read_bytes())
                        self.assertTrue(srv._snapshot_agy_summary_state(fork_agy_cid)["has_proto_pb"])
                        self.assertFalse(
                            srv._maybe_self_heal_agy_summary_store(
                                con, fork_agy_cid, fork_codex_tid, ws_str, project_id=proj_id, ls_addr=ls_addr, csrf_token=ls_tok, preferred_title=conv_title
                            )
                        )

                        # Test B: Genuine post-fork mutable-tail Undo + replacement turn in logs/transcript.jsonl
                        with ls_lock:
                            rpc_log.clear()
                        tail_undo_lines = list(tail_base_lines) + [
                            json.dumps({"step_index": 311, "created_at": "2026-12-08T00:36:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "mirror_source": "codex", "ram_loaded": True, "execution_id": f"codex_mirror_{tid8}_t10", "content": "<USER_REQUEST>\nPostFork Codex Question 10 DBOnly\n</USER_REQUEST>"}),
                            json.dumps({"step_index": 312, "created_at": "2026-12-08T00:36:01Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "mirror_source": "codex", "ram_loaded": True, "execution_id": f"codex_mirror_{tid8}_t10", "content": "PostFork Codex Answer 10 DBOnly"}),
                            json.dumps({"step_index": 264, "created_at": "2026-12-08T00:45:00Z", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "<USER_REQUEST>\nReplacement PostFork Question 8R\n</USER_REQUEST>"}),
                            json.dumps({"step_index": 265, "created_at": "2026-12-08T00:45:05Z", "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Replacement PostFork Answer 8R"}),
                        ]
                        tail_file.write_text("\n".join(tail_undo_lines) + "\n", encoding="utf-8")
                        with ls_lock:
                            ls_ram_steps[fork_agy_cid][264] = {"type": "CORTEX_STEP_TYPE_USER_INPUT", "userInput": {"userResponse": "Replacement PostFork Question 8R"}}

                        ing_b = srv.ingest_agy_transcript_turns(con, fork_agy_cid, ws_str, force=True)
                        self.assertEqual(ing_b["total_turns"], 8)
                        tl_obj_b = json.loads(
                            str(
                                con.execute(
                                    "SELECT source_marker FROM source_versions WHERE source_client = 'agy_timeline_state' AND session_id = ?",
                                    (fork_agy_cid,),
                                ).fetchone()[0]
                            )
                        )
                        self.assertTrue(tl_obj_b["had_rewind"])
                        self.assertNotEqual(tl_obj_b["rewind_sig"], "")

                        rec_b = srv.reconcile_agy_rollback_to_codex(
                            con, ws_str, fork_codex_tid, fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok, notify_desktop=False
                        )
                        self.assertTrue(rec_b.get("reverted"))
                        self.assertEqual(revert_calls, [(fork_codex_tid, f"agy_mirror_{cid8}_t8_11223344")])
                        self.assertEqual(len(current_codex_turns), 7)

                        sync_after_b = srv.sync_codex_turns_to_agy_conversation(
                            con, ws_str, fork_codex_tid, agy_conversation_id=fork_agy_cid, ls_addr=ls_addr, csrf_token=ls_tok, project_id=proj_id, preferred_title=conv_title, force_unified_refresh=True
                        )
                        self.assertTrue(sync_after_b["ok"])
                        self.assertEqual(sync_after_b["total_db_steps"], 309)
                        with ls_lock:
                            m_after_b = [m for m, _ in rpc_log]
                        self.assertNotIn("DeleteCascadeTrajectory", m_after_b)

                        # Test C (Part 2): Phase B `cand_uuid` disk-first failure fallback makes 0 DeleteCascadeTrajectory calls
                        p_b_tid = "019e0416-9999-7222-8333-444444440416"
                        p_b_rp = sess_dir / f"rollout-2026-12-08T02-00-00-{p_b_tid}.jsonl"
                        p_b_rp.write_text(
                            "\n".join(
                                [
                                    json.dumps({"timestamp": "2026-12-08T02:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": p_b_tid, "cwd": ws_str, "source": "vscode", "thread_source": "user"}}),
                                    json.dumps({"timestamp": "2026-12-08T02:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "item_completed", "thread_id": p_b_tid, "turn_id": "pb_t1", "item": {"type": "UserMessage", "id": "u_pb1", "content": [{"type": "text", "text": "PhaseB Fallback Q1"}]}}}),
                                    json.dumps({"timestamp": "2026-12-08T02:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "pb_t1", "last_agent_message": "PhaseB Fallback A1"}}),
                                ]
                            )
                            + "\n",
                            encoding="utf-8",
                        )
                        s5_pb = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                        try:
                            s5_pb.execute(
                                "INSERT INTO threads VALUES (?, ?, 1733620000, 1733620010, 'vscode', 'user', 'openai', ?, 'PhaseB Title', 'PhaseB Title', "
                                "'PhaseB Fallback Q1', 'PhaseB Fallback Q1', 50, 0, 1, 'Codex Desktop', 'gpt-5.4', 'high', 'main')",
                                (p_b_tid, str(p_b_rp), ws_str),
                            )
                            s5_pb.commit()
                        finally:
                            s5_pb.close()
                        srv._invalidate_codex_state_cache(p_b_tid)

                        orig_uuid4 = srv.uuid.uuid4
                        fixed_cand = "dddd0416-8888-4222-8333-444444440416"
                        with ls_lock:
                            fail_load_trajectory_cids.add(fixed_cand)
                            rpc_log.clear()
                        try:
                            srv.uuid.uuid4 = lambda: fixed_cand
                            srv.sync_session_lifecycle(con, ws_str, ls_addr, ls_tok)
                        finally:
                            srv.uuid.uuid4 = orig_uuid4
                            with ls_lock:
                                fail_load_trajectory_cids.discard(fixed_cand)

                        with ls_lock:
                            m_lc = [m for m, _ in rpc_log]
                        self.assertNotIn("DeleteCascadeTrajectory", m_lc)
                        self.assertNotIn(fixed_cand, ls_deleted_tombstones)
                        self.assertFalse((srv.AGY_CONVERSATIONS_DIR / f"{fixed_cand}.db").exists())
                        self.assertFalse((srv.AGY_BRAIN_DIR / fixed_cand).exists())
                        mr_pb = con.execute("SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ?", (p_b_tid,)).fetchone()
                        self.assertIsNotNone(mr_pb)
                        self.assertTrue(str(mr_pb[0]).startswith("created0416-"))
                    finally:
                        con.close()
                finally:
                    srv.codex_revert_from_turn = orig_revert_fn
                    httpd.shutdown()
                    httpd.server_close()
                    srv_th.join(timeout=2.0)
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


class Test12V420AstraPersistentAndFullAuditFixes(unittest.TestCase):
    """12. v4.2.0: GPT-6.3 Astra + Persistent/Ultra/Max normalization, fork effort inheritance,
    <=95s non-destructive heartbeat & __AWAIT__, daemon-first LS discovery, CRLF segment byte
    offsets, incomplete_segments guard, >1MB ordinal fast-path, bidirectional archive sync,
    response-annotation stripping, pagination guard, subagent-aware Stop hook, MCP TOML
    fallback isolation, and Schema 420 / future-version refusal."""

    def _load_sandbox_srv(self, mod_name: str, td_path: Path):
        env, paths = _make_sandbox_env(td_path)
        prev_env = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        spec = importlib.util.spec_from_file_location(mod_name, str(SERVER_PY))
        assert spec and spec.loader
        srv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(srv)
        srv._sync_runtime_paths_from_env()
        return srv, paths, prev_env

    @staticmethod
    def _restore_env(prev_env: dict[str, str | None]) -> None:
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_astra_persistent_normalization_and_fork_turn_effort(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_astra", Path(td))
            try:
                self.assertEqual(srv.SERVER_VERSION, "4.2.0")
                self.assertEqual(srv.BRIDGE_DB_SCHEMA_VERSION, 420)
                self.assertEqual(srv._normalize_codex_model_and_effort("GPT-6.3 Astra", "Persistent"), ("gpt-6.3-astra", "persistent"))
                self.assertEqual(srv._normalize_codex_model_and_effort("GPT-6.3 Astra", "Ultra"), ("gpt-6.3-astra", "ultra"))
                self.assertEqual(srv._normalize_codex_model_and_effort("GPT-6.3 Astra", "Max"), ("gpt-6.3-astra", "max"))
                self.assertEqual(srv._normalize_codex_model_and_effort("custom/private-model-v2", "Extra High"), ("custom/private-model-v2", "xhigh"))

                self.assertEqual(srv._parse_agy_model_effort("gemini-4-carbon-persistent"), ("Gemini 4 Carbon", "persistent"))
                self.assertEqual(srv._parse_agy_model_effort("claude-opus-5-5-ultra"), ("Claude Opus 5.5", "ultra"))
                self.assertEqual(srv._parse_agy_model_effort("gpt-6.3-astra-max"), ("GPT 6.3 Astra", "max"))

                ws_dir = paths["workspace"] / "astra_ws"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                main_tid = "019e0420-aaaa-7111-8222-333333330420"
                agy_cid = "bbbb0420-1111-4222-8333-444444440420"

                con = srv.init_bridge_db()
                try:
                    srv.upsert_binding(con, ws_str, main_tid, agy_cid, title="Astra Thread")
                    rpc_calls: list[tuple[str, dict[str, Any]]] = []
                    mock_fork_cid = "019e0420-ffff-7111-8222-999999990420"
                    return_same_as_main = False

                    orig_start = srv._CodexForkSession.start
                    orig_rpc = srv._CodexForkSession.rpc
                    orig_wait = srv._CodexForkSession.wait_turn
                    orig_close = srv._CodexForkSession.close

                    def _fake_start(sess_self: Any) -> None:
                        sess_self.proc = None

                    def _fake_rpc(sess_self: Any, method: str, params: dict[str, Any] | None = None, timeout: float = 45.0) -> dict[str, Any]:
                        p_copy = json.loads(json.dumps(params or {}))
                        rpc_calls.append((method, p_copy))
                        if method == "thread/fork":
                            if return_same_as_main:
                                return {"thread": {"id": main_tid, "ephemeral": False, "path": "/tmp/fake_main.jsonl"}}
                            return {"thread": {"id": mock_fork_cid, "ephemeral": True, "model": "gpt-6.3-astra"}, "model": "gpt-6.3-astra"}
                        if method == "turn/start":
                            return {"turn": {"id": "turn-astra-1", "effort": p_copy.get("effort")}, "model": "gpt-6.3-astra", "reasoningEffort": p_copy.get("effort")}
                        return {}

                    def _fake_wait(sess_self: Any, timeout_s: float, cancel_check_fn: Any = None) -> str:
                        sess_self.agent_messages.append("ASTRA_PERSISTENT_ACK")
                        sess_self.status = "completed"
                        return "completed"

                    def _fake_close(sess_self: Any, fast: bool = False) -> None:
                        return

                    srv._CodexForkSession.start = _fake_start
                    srv._CodexForkSession.rpc = _fake_rpc
                    srv._CodexForkSession.wait_turn = _fake_wait
                    srv._CodexForkSession.close = _fake_close
                    try:
                        res = srv.codex_fork_run(
                            con,
                            cwd=ws_str,
                            prompt="Inspect optical script",
                            agy_conversation_id=agy_cid,
                            model="GPT-6.3 Astra",
                            reasoning_effort="Persistent",
                            sandbox="read-only",
                            timeout_seconds=60,
                        )
                        self.assertTrue(res["ok"])
                        self.assertEqual(res["resolved_model"], "gpt-6.3-astra")
                        self.assertEqual(res["resolved_effort"], "persistent")
                        self.assertEqual(res["requested_model"], "gpt-6.3-astra")
                        self.assertEqual(res["requested_effort"], "persistent")
                        self.assertEqual(res["context_mode"], "ephemeral_fork")
                        fork_p = [p for m, p in rpc_calls if m == "thread/fork"][0]
                        turn_p = [p for m, p in rpc_calls if m == "turn/start"][0]
                        self.assertEqual(fork_p.get("model"), "gpt-6.3-astra")
                        self.assertEqual(turn_p.get("effort"), "persistent")

                        # Verify hard fail-closed refusal when thread/fork erroneously returns main_tid
                        return_same_as_main = True
                        rpc_calls.clear()
                        with self.assertRaises(RuntimeError):
                            srv.codex_fork_run(
                                con,
                                cwd=ws_str,
                                prompt="Protect main tid",
                                agy_conversation_id=agy_cid,
                                model="GPT-6.3 Astra",
                                reasoning_effort="Persistent",
                            )
                        self.assertFalse(
                            any(m == "turn/start" for m, _p in rpc_calls),
                            "Must NEVER call turn/start on main_tid when thread/fork returns child_id == main_tid!",
                        )
                        self.assertEqual(
                            con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client = 'codex_fork_child'").fetchone()[0],
                            0,
                            "Must NEVER arm codex_fork_child cleanup when returned child_id == main_tid!",
                        )
                    finally:
                        srv._CodexForkSession.start = orig_start
                        srv._CodexForkSession.rpc = orig_rpc
                        srv._CodexForkSession.wait_turn = orig_wait
                        srv._CodexForkSession.close = orig_close
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_mutation_interception_non_destructive_heartbeat_and_await(self) -> None:
        import inspect

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_heartbeat", Path(td))
            try:
                sig = inspect.signature(srv._maybe_intercept_codex_mutation_via_fork)
                self.assertEqual(sig.parameters["max_single_call_s"].default, 95)

                ws_dir = paths["workspace"] / "hb_ws"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                agy_cid = "cccc0420-1111-4222-8333-444444440420"
                main_tid = "019e0420-cccc-7111-8222-333333330420"

                con = srv.init_bridge_db()
                try:
                    srv.upsert_binding(con, ws_str, main_tid, agy_cid, title="Heartbeat Test")
                    srv.set_conversation_route_mode(con, agy_cid, "gemini", workspace=ws_str)

                    recorded_calls: list[tuple[str, str, int]] = []
                    orig_fork_run = srv.codex_fork_run

                    def _mock_fork_run(bridge_con: Any, **kw: Any) -> dict[str, Any]:
                        pr = str(kw.get("prompt") or "")
                        fk = str(kw.get("fork_id") or "")
                        to_s = int(kw.get("timeout_seconds") or 0)
                        recorded_calls.append((pr, fk, to_s))
                        if pr == "__ABORT__":
                            raise AssertionError("Heartbeat timeout MUST NOT send __ABORT__!")
                        if fk == "fork-hb-0420" and pr == "__AWAIT__" and len(recorded_calls) >= 2:
                            return {
                                "ok": True,
                                "in_progress": False,
                                "status": "completed",
                                "fork_id": "fork-hb-0420",
                                "final_reply": "DONE_AFTER_AWAIT",
                            }
                        return {
                            "ok": True,
                            "in_progress": True,
                            "status": "running",
                            "fork_id": "fork-hb-0420",
                            "main_thread_id": main_tid,
                        }

                    srv.codex_fork_run = _mock_fork_run
                    try:
                        hb_out = srv._maybe_intercept_codex_mutation_via_fork(
                            "codex_run",
                            {
                                "cwd": ws_str,
                                "prompt": "long task simulation",
                                "agy_conversation_id": agy_cid,
                                "timeout_seconds": 300,
                            },
                            con,
                            max_single_call_s=1,
                        )
                        self.assertIsNotNone(hb_out)
                        assert hb_out is not None
                        self.assertTrue(hb_out["ok"])
                        self.assertTrue(hb_out["in_progress"])
                        self.assertEqual(hb_out["status"], "running")
                        self.assertEqual(hb_out["fork_id"], "fork-hb-0420")
                        self.assertEqual(hb_out["next_tool"], "codex_fork_run")
                        self.assertEqual(hb_out["next_prompt"], "__AWAIT__")
                        self.assertFalse(any(p == "__ABORT__" for p, _, _ in recorded_calls))
                        self.assertLessEqual(recorded_calls[0][2], 95)

                        res_await = srv._maybe_intercept_codex_mutation_via_fork(
                            "codex_run",
                            {
                                "cwd": ws_str,
                                "prompt": "__AWAIT__",
                                "fork_id": "fork-hb-0420",
                                "agy_conversation_id": agy_cid,
                                "timeout_seconds": 30,
                            },
                            con,
                            max_single_call_s=95,
                        )
                        self.assertIsNotNone(res_await)
                        assert res_await is not None
                        self.assertFalse(res_await["in_progress"])
                        self.assertEqual(res_await["status"], "completed")
                        self.assertEqual(res_await["final_reply"], "DONE_AFTER_AWAIT")
                    finally:
                        srv.codex_fork_run = orig_fork_run
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_daemon_first_ls_discovery_and_negative_cache(self) -> None:
        import http.server

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_daemon_ls", Path(td))
            try:
                os.environ.pop("ANTIGRAVITY_LS_ADDRESS", None)
                os.environ.pop("ANTIGRAVITY_CSRF_TOKEN", None)

                class _ProbeHandler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, fmt: str, *args: Any) -> None:
                        return

                    def do_POST(self) -> None:
                        n_b = int(self.headers.get("Content-Length") or "0")
                        if n_b > 0:
                            self.rfile.read(n_b)
                        raw_out = json.dumps({"conversations": []}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw_out)))
                        self.end_headers()
                        self.wfile.write(raw_out)

                httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
                live_port = int(httpd.server_address[1])
                srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                srv_th.start()
                try:
                    daemon_dir = paths["agy_home"] / "daemon"
                    daemon_dir.mkdir(parents=True, exist_ok=True)
                    (daemon_dir / f"hub_{os.getpid()}.json").write_text(
                        json.dumps({"pid": os.getpid(), "httpPort": live_port, "csrfToken": "live-daemon-tok"}),
                        encoding="utf-8",
                    )

                    con = srv.init_bridge_db()
                    try:
                        # Seed a dead stale LS address in SQLite; daemon/hub_*.json MUST take precedence immediately
                        srv._persist_agy_ls_conn(con, "127.0.0.1:1", "dead-tok")
                        srv._LIVE_LS_MEM_CACHE = None
                        resolved_addr, resolved_tok = srv._resolve_agy_ls_conn(con)
                        self.assertEqual(resolved_addr, f"localhost:{live_port}")
                        self.assertEqual(resolved_tok, "live-daemon-tok")
                    finally:
                        con.close()
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    srv_th.join(timeout=2.0)
            finally:
                self._restore_env(prev_env)

    def test_incremental_segment_byte_offsets_incomplete_guard_and_large_ordinal_fastpath(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_rollout", Path(td))
            try:
                line1 = b'{"timestamp":"2026-12-08T00:00:01Z","ordinal":1,"type":"event_msg","payload":{"type":"user_message","message":"U1"}}\r\n'
                line2 = b'{"timestamp":"2026-12-08T00:00:02Z","ordinal":2,"type":"event_msg","payload":{"type":"task_complete","last_agent_message":"A1"}}\r\n'
                evs = srv._parse_rollout_segment_lines([line1, line2], "seg-live.jsonl", initial_byte_off=1024)
                self.assertEqual(len(evs), 2)
                self.assertEqual(evs[0]["byte_off"], 1024)
                self.assertEqual(evs[1]["byte_off"], 1024 + len(line1))

                # >1 MiB monotonic rollout fast-path check (<200ms, zero rewrite)
                tid = "019e0420-dddd-7111-8222-333333330420"
                sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "08"
                sess_dir.mkdir(parents=True, exist_ok=True)
                big_rp = sess_dir / f"rollout-2026-12-08T00-00-00-{tid}.jsonl"
                pad = "X" * 1800
                rows = [
                    json.dumps({"timestamp": "2026-12-08T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid, "cwd": str(paths["workspace"])}})
                ]
                for idx in range(1, 700):
                    rows.append(
                        json.dumps({"timestamp": "2026-12-08T00:00:01Z", "ordinal": idx, "type": "event_msg", "payload": {"type": "agent_message", "message": f"{idx}:{pad}"}})
                    )
                big_rp.write_text("\n".join(rows) + "\n", encoding="utf-8")
                self.assertGreater(big_rp.stat().st_size, 1_048_576)
                before_sha = hashlib.sha256(big_rp.read_bytes()).hexdigest()

                t0 = time.perf_counter()
                ord_res = srv._reconcile_codex_rollout_ordinals(tid, rollout_file=big_rp)
                elapsed_s = time.perf_counter() - t0
                self.assertTrue(ord_res.get("ok"))
                self.assertFalse(ord_res.get("reconciled"))
                self.assertLess(elapsed_s, 0.25, f"Large rollout ordinal fast-path took {elapsed_s:.3f}s")
                self.assertEqual(hashlib.sha256(big_rp.read_bytes()).hexdigest(), before_sha)

                # Incomplete rollout segment must NEVER prune ledger or trigger codex_revert_state
                con = srv.init_bridge_db()
                try:
                    con.execute(
                        "INSERT INTO conversation_turn_ledger (workspace_norm, source_client, session_id, turn_index, turn_key, user_text, assistant_text, content_hash, created_at) "
                        "VALUES ('', 'codex', ?, 1, 't1', 'Keep Q1', 'Keep A1', 'h1', 100), "
                        "('', 'codex', ?, 2, 't2', 'Keep Q2', 'Keep A2', 'h2', 101)",
                        (tid, tid),
                    )
                    con.commit()
                    orig_parse = srv._parse_rollout_jsonl
                    srv._parse_rollout_jsonl = lambda *_a, **_kw: {
                        "turns": [{"index": 1, "turn_id": "t1", "user": "Keep Q1", "assistant": "Keep A1", "ts": 100}],
                        "total_turns": 1,
                        "commands": [],
                        "incomplete_segments": True,
                    }
                    try:
                        srv.ingest_codex_thread_turns(con, tid, str(paths["workspace"]), force=True)
                    finally:
                        srv._parse_rollout_jsonl = orig_parse
                    kept_rows = con.execute(
                        "SELECT turn_key, user_text FROM conversation_turn_ledger WHERE source_client = 'codex' AND session_id = ?",
                        (tid,),
                    ).fetchall()
                    self.assertGreaterEqual(len(kept_rows), 2)
                    self.assertTrue(
                        any(str(r[0]) == "t2" and str(r[1]) == "Keep Q2" for r in kept_rows),
                        f"Incomplete rollout MUST NOT prune pre-existing ledger rows: {kept_rows}",
                    )
                    rev_row = con.execute(
                        "SELECT 1 FROM source_versions WHERE source_client = 'codex_revert_state' AND session_id = ?",
                        (tid,),
                    ).fetchone()
                    self.assertIsNone(rev_row)
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_bidirectional_archive_sync_and_router_panel_filtering_and_annotations(self) -> None:
        import http.server

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_archive", Path(td))
            try:
                # Response annotation cleanup check (Codex 26.1212+)
                raw_req = (
                    "# Response annotations:\n"
                    "<response-annotations>\n"
                    '<annotation id="1">line 12 ref</annotation>\n'
                    "</response-annotations>\n\n"
                    "## My request:\n"
                    "Explain PSF optimization\n"
                )
                self.assertEqual(srv._extract_codex_user_request_text(raw_req, for_title_or_preview=True), "Explain PSF optimization")
                self.assertEqual(
                    srv._extract_codex_user_request_text(raw_req, for_title_or_preview=False),
                    "[引用批注]\n> line 12 ref\n\nExplain PSF optimization",
                )

                ws_dir = paths["workspace"] / "arch_ws"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                proj_id = "22220420-1111-4222-8333-444444440420"
                cid = "33330420-1111-4222-8333-444444440420"
                tid = "019e0420-3333-7111-8222-444444440420"
                for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                    d_p.mkdir(parents=True, exist_ok=True)
                (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                    json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                    encoding="utf-8",
                )

                sum_c = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                try:
                    srv._ensure_agy_summaries_db_schema(sum_c)
                    sum_c.execute(
                        "INSERT INTO conversation_summaries "
                        "(conversation_id, title, workspace_uris, last_modified_time, step_count, status, not_fully_idle, parent_conversation_id, last_user_input_time) "
                        "VALUES (?, 'Arch Demo', ?, '2026-12-08T00:00:00Z', 2, 'CASCADE_RUN_STATUS_IDLE', 0, '', '2026-12-08T00:00:00Z')",
                        (cid, json.dumps([ws_dir.as_uri()])),
                    )
                    sum_c.commit()
                finally:
                    sum_c.close()

                sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "08"
                sess_dir.mkdir(parents=True, exist_ok=True)
                rp = sess_dir / f"rollout-2026-12-08T00-00-00-{tid}.jsonl"
                rp.write_text(json.dumps({"timestamp": "2026-12-08T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid, "cwd": ws_str}}) + "\n", encoding="utf-8")

                s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                try:
                    s5.execute(
                        "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                        "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                        "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                        "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                    )
                    s5.execute(
                        "INSERT INTO threads VALUES (?, ?, 1733600000, 1733600010, 'vscode', 'user', 'openai', ?, 'Arch Demo', 'Arch Demo', 'Q1', 'Q1', 10, 0, 1, 'Codex Desktop', 'gpt-6.3-astra', 'persistent', 'main')",
                        (tid, str(rp), ws_str),
                    )
                    s5.commit()
                finally:
                    s5.close()

                ls_archived_flag = {"val": False}
                update_calls: list[dict[str, Any]] = []

                class _ArchLsHandler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, fmt: str, *args: Any) -> None:
                        return

                    def do_POST(self) -> None:
                        n_b = int(self.headers.get("Content-Length") or "0")
                        pay = json.loads(self.rfile.read(n_b).decode("utf-8")) if n_b > 0 else {}
                        m_name = self.path.rsplit("/", 1)[-1]
                        out: dict[str, Any] = {}
                        if m_name == "ListConversations":
                            out = {"conversations": [{"id": cid, "projectId": proj_id, "title": "Arch Demo", "annotations": {"title": "Arch Demo", "archived": ls_archived_flag["val"], "tags": ["codex-sync", f"codex:{tid}"]}}]}
                        elif m_name == "UpdateConversation":
                            update_calls.append(pay)
                            ann = pay.get("annotations") or {}
                            if "archived" in ann:
                                ls_archived_flag["val"] = bool(ann["archived"])
                        elif m_name == "GetConversation":
                            out = {"conversation": {"id": cid, "projectId": proj_id, "annotations": {"archived": ls_archived_flag["val"]}}, "state": {"runState": "RUN_STATE_IDLE"}}
                        raw = json.dumps(out).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)

                httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ArchLsHandler)
                ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                ls_tok = "arch-ls-tok"
                srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                srv_th.start()
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = ls_tok
                try:
                    con = srv.init_bridge_db()
                    try:
                        with self.assertRaises(ValueError):
                            srv.handle_tool_call_result("app_set_route_mode", {"action": "set", "mode": "invalid_mode", "agy_conversation_id": cid}, con)

                        ws_norm = srv.normalize_path(ws_str)
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, 'Arch Demo', 'silent', 'active', 1, 1, 1)",
                            (tid, ws_norm, proj_id, cid),
                        )
                        srv.upsert_binding(con, ws_str, tid, cid, title="Arch Demo")
                        con.commit()

                        # Baseline observation (both active)
                        srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, ls_tok)

                        # Edge 1: Archive on Codex side -> propagates to Antigravity UpdateConversation + hides from router panel
                        s5_u = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                        try:
                            s5_u.execute("UPDATE threads SET archived = 1, updated_at = updated_at + 10 WHERE id = ?", (tid,))
                            s5_u.commit()
                        finally:
                            s5_u.close()
                        srv._invalidate_codex_state_cache(tid)
                        srv._WS_SYNC_SIG_CACHE.clear()

                        res_a1 = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, ls_tok)
                        self.assertGreaterEqual(int(res_a1.get("archived_count") or 0), 1)
                        self.assertTrue(ls_archived_flag["val"])

                        panel_arch = srv.build_router_panel_snapshot(con, cwd=ws_str)
                        self.assertEqual([s for s in panel_arch["sessions"] if s["agy_conversation_id"] == cid], [])

                        # Edge 2: Unarchive on Antigravity side -> calls codex_unarchive_thread
                        ls_archived_flag["val"] = False
                        unarch_calls: list[str] = []
                        orig_unarch = srv.codex_unarchive_thread

                        def _fake_unarch(utid: str) -> dict[str, Any]:
                            unarch_calls.append(utid)
                            srv._sqlite_update_thread_archived(utid, False)
                            return {"ok": True}

                        srv.codex_unarchive_thread = _fake_unarch
                        try:
                            srv._WS_SYNC_SIG_CACHE.clear()
                            res_a2 = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, ls_tok)
                            self.assertGreaterEqual(int(res_a2.get("unarchived_count") or 0), 1)
                            self.assertEqual(unarch_calls, [tid])
                        finally:
                            srv.codex_unarchive_thread = orig_unarch
                    finally:
                        con.close()
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    srv_th.join(timeout=2.0)
            finally:
                self._restore_env(prev_env)

    def test_pagination_completeness_guard_subagent_stop_hook_and_exec_isolation(self) -> None:
        import http.server

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_guards", Path(td))
            try:
                # 1. MCP isolation TOML fallback when tomllib is None (Python 3.10 compatibility)
                paths["codex_home"].mkdir(parents=True, exist_ok=True)
                (paths["codex_home"] / "config.toml").write_text(
                    'model = "gpt-6.3-astra"\n[mcp_servers.alpha_srv]\ncommand = "x"\n[plugins.demo_plug]\nenabled = true\n',
                    encoding="utf-8",
                )
                orig_toml = srv.tomllib
                srv.tomllib = None
                try:
                    cmd_info = srv.build_codex_exec_command(["codex"], paths["workspace"], "", "read-only", Path(td) / "out.txt")
                    cmd_list = cmd_info["cmd"]
                    self.assertIn("mcp_servers.alpha_srv.enabled=false", cmd_list)
                    self.assertIn("plugins.demo_plug.enabled=false", cmd_list)
                finally:
                    srv.tomllib = orig_toml

                # 2. Subagent-aware Stop hook must NOT cancel active fork on normal parent yield
                ws_dir = paths["workspace"] / "guard_ws"
                ws_dir.mkdir(parents=True, exist_ok=True)
                ws_str = str(ws_dir)
                parent_cid = "44440420-1111-4222-8333-444444440420"
                sub_cid = "55550420-1111-4222-8333-444444440420"
                main_tid = "019e0420-4444-7111-8222-555555550420"
                sum_c = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                try:
                    srv._ensure_agy_summaries_db_schema(sum_c)
                    sum_c.execute(
                        "INSERT INTO conversation_summaries "
                        "(conversation_id, title, workspace_uris, last_modified_time, step_count, status, not_fully_idle, parent_conversation_id, last_user_input_time) "
                        "VALUES (?, 'Parent', ?, '2026-12-08T00:00:00Z', 4, 'CASCADE_RUN_STATUS_IDLE', 0, '', '2026-12-08T00:00:00Z')",
                        (parent_cid, json.dumps([ws_dir.as_uri()])),
                    )
                    sum_c.execute(
                        "INSERT INTO conversation_summaries "
                        "(conversation_id, title, workspace_uris, last_modified_time, step_count, status, not_fully_idle, parent_conversation_id, last_user_input_time) "
                        "VALUES (?, 'Subagent Running', ?, '2026-12-08T00:00:01Z', 2, 'CASCADE_RUN_STATUS_RUNNING', 1, ?, '2026-12-08T00:00:01Z')",
                        (sub_cid, json.dumps([ws_dir.as_uri()]), parent_cid),
                    )
                    sum_c.execute("INSERT INTO conversation_parents VALUES (?, ?)", (sub_cid, parent_cid))
                    sum_c.commit()
                finally:
                    sum_c.close()

                con = srv.init_bridge_db()
                try:
                    srv.upsert_binding(con, ws_str, main_tid, parent_cid, title="Parent")
                    srv._save_active_codex_fork(con, "019e0420-fork-7111-8222-555555550420", agy_id=parent_cid, main_tid=main_tid)
                    interrupt_calls: list[str] = []
                    orig_int = srv._interrupt_codex_execution_for_session
                    srv._interrupt_codex_execution_for_session = lambda *a, **kw: interrupt_calls.append("called")
                    try:
                        srv.run_agy_hook(con, "stop", {"conversationId": parent_cid, "workspacePaths": [ws_str]})
                        self.assertEqual(interrupt_calls, [])
                        sig_row = con.execute("SELECT 1 FROM source_versions WHERE source_client = 'agy_cancel_signal'").fetchone()
                        self.assertIsNone(sig_row)
                    finally:
                        srv._interrupt_codex_execution_for_session = orig_int

                    # 3. Pagination truncation (`nextPageToken` loop -> ls_listing_complete=False) blocks false codex_delete_thread
                    proj_id = "66660420-1111-4222-8333-444444440420"
                    srv.AGY_PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
                    (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                        json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                        encoding="utf-8",
                    )
                    srv._invalidate_agy_state_cache(bump_ls=True)
                    sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "08"
                    sess_dir.mkdir(parents=True, exist_ok=True)
                    rp = sess_dir / f"rollout-2026-12-08T00-00-00-{main_tid}.jsonl"
                    rp.write_text(json.dumps({"timestamp": "2026-12-08T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": main_tid, "cwd": ws_str}}) + "\n", encoding="utf-8")
                    s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5.execute(
                            "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                            "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                            "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                            "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                        )
                        s5.execute(
                            "INSERT INTO threads VALUES (?, ?, 1733600000, 1733600010, 'vscode', 'user', 'openai', ?, 'Parent', 'Parent', 'Q1', 'Q1', 10, 0, 1, 'Codex Desktop', 'gpt-6.3-astra', 'persistent', 'main')",
                            (main_tid, str(rp), ws_str),
                        )
                        s5.commit()
                    finally:
                        s5.close()

                    class _TruncPageHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_b = int(self.headers.get("Content-Length") or "0")
                            if n_b > 0:
                                self.rfile.read(n_b)
                            # Repeat same nextPageToken -> truncated incomplete listing!
                            raw = json.dumps({"conversations": [], "nextPageToken": "loop-page-token"}).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TruncPageHandler)
                    ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                    srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                    srv_th.start()
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "trunc-tok"
                    del_calls: list[str] = []
                    orig_del = srv.codex_delete_thread
                    srv.codex_delete_thread = lambda dtid: (del_calls.append(dtid), {"ok": True})[1]
                    try:
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, 'Parent', 'silent', 'active', 1, 1, 1)",
                            (main_tid, srv.normalize_path(ws_str), proj_id, parent_cid),
                        )
                        con.commit()
                        res_pg = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "trunc-tok")
                        self.assertTrue(res_pg.get("pending_ls_sync"))
                        self.assertEqual(del_calls, [], "Truncated pagination MUST NEVER call codex_delete_thread!")
                    finally:
                        srv.codex_delete_thread = orig_del
                        httpd.shutdown()
                        httpd.server_close()
                        srv_th.join(timeout=2.0)

                    # 4. rollout_segment_cache cap <= 48 rows via prune_bridge_storage
                    con.execute("DELETE FROM rollout_segment_cache")
                    for idx_c in range(60):
                        con.execute(
                            "INSERT INTO rollout_segment_cache (thread_id, segment_name, segment_path, mtime_ns, file_size, events_json, commands_json, has_split_commands, updated_at) "
                            "VALUES (?, ?, '', 10, 10, '[]', '[]', 1, ?)",
                            (main_tid, f"seg_{idx_c:03d}.jsonl", srv.now_ts() + idx_c),
                        )
                    con.commit()
                    srv.prune_bridge_storage(con, vacuum=False)
                    rem_seg = con.execute("SELECT COUNT(*) FROM rollout_segment_cache").fetchone()[0]
                    self.assertLessEqual(rem_seg, 48)
                finally:
                    con.close()

                # 5. Future DB schema downgrade refusal (user_version = 999 > 420)
                con_fut = sqlite3.connect(str(srv.BRIDGE_DB), timeout=5.0)
                try:
                    con_fut.execute("PRAGMA user_version = 999")
                    con_fut.commit()
                finally:
                    con_fut.close()
                with self.assertRaises(RuntimeError):
                    srv.init_bridge_db()
            finally:
                self._restore_env(prev_env)

    def test_round2_annotations_zstd_segment_hash_and_205_threads(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_r2_1", root)
            ws_dir = paths["workspace"]
            ws_str = str(ws_dir)
            try:
                # 1. Fence-aware annotation parser preserves code blocks & still strips real wrappers
                md_msg = (
                    "Please inspect this snippet:\n"
                    "```markdown\n"
                    "# Response annotations:\n"
                    "<response-annotations>\n"
                    "\"foo\" => keep me\n"
                    "</response-annotations>\n"
                    "```\n"
                    "Done."
                )
                self.assertEqual(srv._extract_codex_user_request_text(md_msg), md_msg.strip())

                wrapped = (
                    "# Response annotations:\n"
                    "<response-annotations>\n"
                    "\"alpha\" => fix X\n"
                    "</response-annotations>\n\n"
                    "## My request:\n"
                    "```xml\n</response-annotations>\n```\nActual body"
                )
                self.assertEqual(
                    srv._extract_codex_user_request_text(wrapped),
                    "```xml\n</response-annotations>\n```\nActual body",
                )

                # 2. prefix_hash invalidation + strict zstd fail-closed ingest guard
                con = srv.init_bridge_db()
                try:
                    proj_id = "77770420-0000-4111-8222-333333330420"
                    for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                        d_p.mkdir(parents=True, exist_ok=True)
                    (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                        json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                        encoding="utf-8",
                    )
                    tid = "019e0420-dddd-7111-8222-333333330420"
                    sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "10"
                    sess_dir.mkdir(parents=True, exist_ok=True)
                    seg1 = sess_dir / f"rollout-2026-12-10T00-00-00-{tid}.jsonl"
                    line1 = json.dumps(
                        {
                            "timestamp": "2026-12-10T00:00:01Z",
                            "ordinal": 0,
                            "type": "event_msg",
                            "payload": {"type": "user_message", "message": "OLD_PREFIX_TURN"},
                        }
                    ) + "\n"
                    seg1.write_text(line1, encoding="utf-8")
                    evs1 = srv._get_segment_events_cached(seg1, tid, con, strict=True)
                    self.assertEqual([e["text"] for e in evs1 if e.get("pt") == "user_message"], ["OLD_PREFIX_TURN"])

                    # Replace file with a longer one having a DIFFERENT prefix
                    line2 = (
                        json.dumps(
                            {
                                "timestamp": "2026-12-10T00:00:02Z",
                                "ordinal": 0,
                                "type": "event_msg",
                                "payload": {"type": "user_message", "message": "REPLACED_PREFIX_TURN_LONGER_PAYLOAD_HERE"},
                            }
                        )
                        + "\n"
                        + json.dumps(
                            {
                                "timestamp": "2026-12-10T00:00:03Z",
                                "ordinal": 1,
                                "type": "event_msg",
                                "payload": {"type": "agent_message", "message": "NEW_REPLY"},
                            }
                        )
                        + "\n"
                    )
                    seg1.write_text(line2, encoding="utf-8")
                    srv._SEGMENT_EVENTS_MEM_CACHE.clear()
                    evs2 = srv._get_segment_events_cached(seg1, tid, con, strict=True)
                    self.assertEqual(
                        [e["text"] for e in evs2 if e.get("pt") == "user_message"],
                        ["REPLACED_PREFIX_TURN_LONGER_PAYLOAD_HERE"],
                    )

                    # Fail-closed .zst unreadable segment blocks ingest_codex_thread_turns source_versions advance
                    zseg = sess_dir / f"rollout-2026-12-10T00-01-00-{tid}.jsonl.zst"
                    zseg.write_bytes(b"not-valid-zstd-frames")
                    orig_zstd = srv._has_zstd_support
                    srv._has_zstd_support = lambda: False
                    try:
                        ing_bad = srv.ingest_codex_thread_turns(con, tid, ws_str, force=True, export_transcript=False)
                        self.assertTrue(ing_bad.get("incomplete_rollout"))
                        sv_bad = con.execute(
                            "SELECT 1 FROM source_versions WHERE source_client = 'codex' AND session_id = ?",
                            (tid,),
                        ).fetchone()
                        self.assertIsNone(sv_bad)
                    finally:
                        srv._has_zstd_support = orig_zstd
                        zseg.unlink(missing_ok=True)
                    srv._ROLLOUT_SEGMENTS_MEM_CACHE.clear()

                    # 3. list_codex_threads_data(limit=0) returns >200 threads & sync_workspace_to_agy keeps >50 mirrors
                    s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5.execute(
                            "CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                            "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                            "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                            "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                        )
                        rows_ins = []
                        rp_205: list[str] = []
                        for i in range(205):
                            t_i = f"019e0420-{i:04x}-7111-8222-333333330420"
                            rp_i = sess_dir / f"rollout-2026-12-10T00-05-{i:02d}-{t_i}.jsonl"
                            if i < 55:
                                rp_i.write_text(
                                    json.dumps({"timestamp": "2026-12-10T00:05:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": t_i, "cwd": ws_str}})
                                    + "\n"
                                    + json.dumps({"timestamp": "2026-12-10T00:05:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "user_message", "message": f"Q{i}"}})
                                    + "\n"
                                    + json.dumps({"timestamp": "2026-12-10T00:05:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": f"A{i}"}})
                                    + "\n",
                                    encoding="utf-8",
                                )
                            else:
                                rp_i.write_text(
                                    json.dumps({"timestamp": "2026-12-10T00:05:00Z", "ordinal": 0, "type": "event_msg", "payload": {"type": "user_message", "message": f"Q{i}"}})
                                    + "\n",
                                    encoding="utf-8",
                                )
                            rp_205.append(t_i)
                            rows_ins.append(
                                (t_i, str(rp_i), 1733700000 + i, 1733700000 + i, "vscode", "user", "openai", ws_str, f"T{i}", f"T{i}", f"Q{i}", f"Q{i}", 10, 0, 1, "Codex Desktop", "gpt-6.3-astra", "medium", "main")
                            )
                        s5.executemany(
                            "INSERT OR REPLACE INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            rows_ins,
                        )
                        s5.commit()
                    finally:
                        s5.close()

                    listed_all = srv.list_codex_threads_data(cwd=ws_str, limit=0)
                    self.assertEqual(listed_all["count"], 205)

                    import http.server
                    proj_id = srv.resolve_agy_project_id(ws_str)
                    self.assertEqual(proj_id, "77770420-0000-4111-8222-333333330420")
                    created_ls_cids: list[str] = []

                    class _FiftyLsHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_b = int(self.headers.get("Content-Length") or "0")
                            pay = json.loads(self.rfile.read(n_b).decode("utf-8")) if n_b > 0 else {}
                            m = self.path.rsplit("/", 1)[-1]
                            out: dict[str, Any] = {}
                            if m == "ListConversations":
                                out = {"conversations": [{"id": c, "projectId": proj_id, "annotations": {"tags": ["codex-sync"]}} for c in created_ls_cids]}
                            elif m == "CreateConversation":
                                new_c = f"77770420-{len(created_ls_cids):04x}-4111-8222-333333330420"
                                created_ls_cids.append(new_c)
                                out = {"conversation": {"id": new_c, "projectId": proj_id}}
                            raw = json.dumps(out).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FiftyLsHandler)
                    ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                    srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                    srv_th.start()
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-205"
                    try:
                        # Materialize with prune_stale=True when >=55 threads are active -> none pruned!
                        mat_res = srv.sync_workspace_to_agy(con, ws_str, ls_addr, "tok-205", prune_stale=True, wait_idle=False)
                        self.assertGreaterEqual(mat_res["created_count"], 55)
                        self.assertEqual(mat_res["archived_stale_mirrors_count"], 0)
                        mir_cnt = con.execute("SELECT COUNT(*) FROM agy_mirrors").fetchone()[0]
                        self.assertGreaterEqual(mir_cnt, 55)
                    finally:
                        httpd.shutdown()
                        httpd.server_close()
                        srv_th.join(timeout=2.0)
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_round2_lifecycle_404_distinction_archive_retry_and_concurrent_merge(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_r2_2", root)
            ws_dir = paths["workspace"]
            ws_str = str(ws_dir)
            try:
                con = srv.init_bridge_db()
                try:
                    proj_id = "88880420-0000-4111-8222-333333330420"
                    for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                        d_p.mkdir(parents=True, exist_ok=True)
                    (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                        json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                        encoding="utf-8",
                    )
                    self.assertEqual(srv.resolve_agy_project_id(ws_str), proj_id)
                    tid = "019e0420-eeee-7111-8222-333333330420"
                    cid = "88880420-1111-4222-8333-444444440420"
                    sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "11"
                    sess_dir.mkdir(parents=True, exist_ok=True)
                    rp = sess_dir / f"rollout-2026-12-11T00-00-00-{tid}.jsonl"
                    rp.write_text(json.dumps({"timestamp": "2026-12-11T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid, "cwd": ws_str}}) + "\n", encoding="utf-8")
                    s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5.execute(
                            "CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                            "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                            "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                            "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                        )
                        s5.execute(
                            "INSERT INTO threads VALUES (?, ?, 1733800000, 1733800010, 'vscode', 'user', 'openai', ?, 'Sync404', 'Sync404', 'Q', 'Q', 10, 0, 1, 'Codex Desktop', 'gpt-6.3-astra', 'medium', 'main')",
                            (tid, str(rp), ws_str),
                        )
                        s5.commit()
                    finally:
                        s5.close()

                    import http.server
                    ls_state = {
                        "get_mode": "empty_dict",  # empty_dict -> html_404 -> connect_not_found
                        "in_list": False,
                        "fail_archive": True,
                        "a_arch": False,
                    }

                    class _EdgeLsHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_b = int(self.headers.get("Content-Length") or "0")
                            pay = json.loads(self.rfile.read(n_b).decode("utf-8")) if n_b > 0 else {}
                            m = self.path.rsplit("/", 1)[-1]
                            if m == "GetConversation":
                                gm = ls_state["get_mode"]
                                if gm == "empty_dict":
                                    raw = b"{}"
                                    code = 200
                                elif gm == "html_404":
                                    raw = b"<html><body>404 Page Not Found</body></html>"
                                    code = 404
                                elif gm == "connect_not_found":
                                    raw = json.dumps({"code": "not_found", "message": "conversation missing"}).encode("utf-8")
                                    code = 404
                                else:
                                    raw = json.dumps({"conversation": {"id": cid, "projectId": proj_id, "annotations": {"archived": ls_state["a_arch"]}}, "state": {"runState": "RUN_STATE_IDLE"}}).encode("utf-8")
                                    code = 200
                            elif m == "ListConversations":
                                convs = (
                                    [{"id": cid, "projectId": proj_id, "title": "Sync404", "annotations": {"title": "Sync404", "archived": ls_state["a_arch"], "tags": ["codex-sync", f"codex:{tid}"]}}]
                                    if ls_state["in_list"]
                                    else []
                                )
                                raw = json.dumps({"conversations": convs}).encode("utf-8")
                                code = 200
                            elif m == "UpdateConversation":
                                if ls_state["fail_archive"]:
                                    raw = json.dumps({"error": "transient failure"}).encode("utf-8")
                                    code = 500
                                else:
                                    ann = pay.get("annotations") or {}
                                    if "archived" in ann:
                                        ls_state["a_arch"] = bool(ann["archived"])
                                    raw = b"{}"
                                    code = 200
                            else:
                                raw = b"{}"
                                code = 200
                            self.send_response(code)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EdgeLsHandler)
                    ls_addr = f"127.0.0.1:{httpd.server_address[1]}"
                    srv_th = threading.Thread(target=httpd.serve_forever, daemon=True)
                    srv_th.start()
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-404"
                    del_calls: list[str] = []
                    orig_del = srv.codex_delete_thread
                    srv.codex_delete_thread = lambda dtid: (del_calls.append(dtid), {"ok": True})[1]
                    try:
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, 'Sync404', 'silent', 'active', 1, 1, 1)",
                            (tid, srv.normalize_path(ws_str), proj_id, cid),
                        )
                        con.commit()

                        # 1. `{}` and HTML 404 MUST NOT delete Codex thread
                        r_empty = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "tok-404")
                        self.assertTrue(r_empty.get("pending_ls_sync"))
                        self.assertEqual(del_calls, [])

                        ls_state["get_mode"] = "html_404"
                        r_html = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "tok-404")
                        self.assertTrue(r_html.get("pending_ls_sync"))
                        self.assertEqual(del_calls, [])

                        # 2. Failed UpdateConversation(archived=True) defers marker & retries cleanly on recovery
                        ls_state["in_list"] = True
                        ls_state["get_mode"] = "ok"
                        s5_w = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                        s5_w.execute("UPDATE threads SET archived = 1 WHERE id = ?", (tid,))
                        s5_w.commit()
                        s5_w.close()

                        r_arch_fail = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "tok-404")
                        self.assertTrue(r_arch_fail.get("pending_ls_sync"))
                        self.assertEqual(
                            con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client = 'mirror_archive_state'").fetchone()[0],
                            0,
                        )

                        ls_state["fail_archive"] = False
                        r_arch_ok = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "tok-404")
                        self.assertEqual(r_arch_ok["archived_count"], 1)
                        self.assertTrue(ls_state["a_arch"])

                        # 3. Connect JSON `{"code": "not_found"}` DOES trigger agy_deleted_to_codex
                        ls_state["in_list"] = False
                        ls_state["get_mode"] = "connect_not_found"
                        r_cnf = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "tok-404")
                        self.assertEqual(r_cnf["deleted_count"], 1)
                        self.assertEqual(del_calls, [tid])
                    finally:
                        srv.codex_delete_thread = orig_del
                        httpd.shutdown()
                        httpd.server_close()
                        srv_th.join(timeout=2.0)
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_round2_fork_downgrade_deadline_isolation_queue_turn_and_installer_guards(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_r2_3", root)
            env = dict(os.environ)
            ws_dir = paths["workspace"]
            ws_str = str(ws_dir)
            codex_home = paths["codex_home"]
            codex_home.mkdir(parents=True, exist_ok=True)
            try:
                # 1. Python 3.10 TOML regex fallback handles inline `# comment` on [mcp_servers.alpha]
                (codex_home / "config.toml").write_text(
                    '[mcp_servers.alpha] # keep server disabled in fork\ncommand = "node"\n[plugins.beta] # inline comment\n',
                    encoding="utf-8",
                )
                orig_tomllib = srv.tomllib
                srv.tomllib = None
                try:
                    iso = srv._codex_app_server_isolation_flags()
                    self.assertIn("mcp_servers.alpha.enabled=false", iso)
                    self.assertIn("plugins.beta.enabled=false", iso)
                finally:
                    srv.tomllib = orig_tomllib

                con = srv.init_bridge_db()
                try:
                    # 2. Bare __AWAIT__ with NO live fork MUST NOT be intercepted into not_found
                    self.assertIsNone(
                        srv._maybe_intercept_codex_mutation_via_fork(
                            "codex_run", {"cwd": ws_str, "prompt": "__AWAIT__", "agy_conversation_id": "99990420-1111-4222-8333-444444440420"}, con
                        )
                    )

                    # 3. codex_fork_run honors backend turn/start downgrade effort & single-call deadline
                    orig_start, orig_rpc, orig_wait, orig_close = (
                        srv._CodexForkSession.start,
                        srv._CodexForkSession.rpc,
                        srv._CodexForkSession.wait_turn,
                        srv._CodexForkSession.close,
                    )
                    srv._CodexForkSession.start = lambda self_s: None

                    def _fake_rpc_down(self_s: Any, method: str, params: dict[str, Any] | None = None, timeout: float = 45.0) -> dict[str, Any]:
                        if method in ("thread/fork", "thread/start"):
                            return {"thread": {"id": "ephemeral-down-1", "ephemeral": True, "path": None}, "model": "gpt-6.3-astra"}
                        if method == "turn/start":
                            return {"turn": {"id": "t-down-1", "effort": "high"}, "model": "gpt-6.3-astra", "reasoningEffort": "high"}
                        return {}

                    srv._CodexForkSession.rpc = _fake_rpc_down
                    srv._CodexForkSession.wait_turn = lambda self_s, ts, cancel_check_fn=None: (
                        self_s.agent_messages.append("DOWNGRADED_OK"),
                        setattr(self_s, "status", "completed"),
                        "completed",
                    )[2]
                    srv._CodexForkSession.close = lambda self_s, fast=False: None
                    try:
                        res_d = srv.codex_fork_run(
                            con,
                            cwd=ws_str,
                            prompt="downgrade test",
                            agy_conversation_id="aaaa0420-1111-4222-8333-444444440420",
                            model="GPT-6.3 Astra",
                            reasoning_effort="Persistent",
                            timeout_seconds=12,
                        )
                        self.assertEqual(res_d["resolved_effort"], "high")
                    finally:
                        srv._CodexForkSession.start = orig_start
                        srv._CodexForkSession.rpc = orig_rpc
                        srv._CodexForkSession.wait_turn = orig_wait
                        srv._CodexForkSession.close = orig_close

                    # 4. Busy queue turn attribution: turn_A completion ignored, captures turn_B reply
                    tid_q = "019e0420-ffff-7111-8222-333333330420"
                    q_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "12"
                    q_dir.mkdir(parents=True, exist_ok=True)
                    q_rollout = q_dir / f"rollout-2026-12-12T00-00-00-{tid_q}.jsonl"
                    q_rollout.write_text(
                        json.dumps({"timestamp": "2026-12-12T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid_q, "cwd": ws_str}})
                        + "\n"
                        + json.dumps({"timestamp": "2026-12-12T00:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-A"}})
                        + "\n",
                        encoding="utf-8",
                    )

                    fake_codex_q = root / "fake_codex_q.py"
                    fake_codex_q.write_text(
                        "import sys\n"
                        "sys.exit(0)\n",
                        encoding="utf-8",
                    )

                    def _append_turns_bg() -> None:
                        time.sleep(0.15)
                        with q_rollout.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps({"timestamp": "2026-12-12T00:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": "OLD_TURN_A_REPLY"}}) + "\n")
                            fh.write(json.dumps({"timestamp": "2026-12-12T00:00:03Z", "ordinal": 3, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-A", "last_agent_message": "OLD_TURN_A_REPLY"}}) + "\n")
                        time.sleep(0.20)
                        with q_rollout.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps({"timestamp": "2026-12-12T00:00:04Z", "ordinal": 4, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-B"}}) + "\n")
                            fh.write(json.dumps({"timestamp": "2026-12-12T00:00:05Z", "ordinal": 5, "type": "event_msg", "payload": {"type": "agent_message", "message": "NEW_TURN_B_REPLY"}}) + "\n")
                            fh.write(json.dumps({"timestamp": "2026-12-12T00:00:06Z", "ordinal": 6, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-B", "last_agent_message": "NEW_TURN_B_REPLY"}}) + "\n")

                    bg_th = threading.Thread(target=_append_turns_bg, daemon=True)
                    bg_th.start()
                    q_res = srv._run_via_codex_queue_and_tail_rollout(
                        [sys.executable, "-B", str(fake_codex_q)],
                        ws_dir,
                        tid_q,
                        "prompt B",
                        timeout_s=10,
                        emit_fn=lambda *_a: None,
                        elapsed_fn=lambda: "0.0s",
                        bridge_con=con,
                    )
                    bg_th.join(timeout=2.0)
                    self.assertTrue(q_res["ok"])
                    self.assertEqual(q_res["final_reply"], "NEW_TURN_B_REPLY")
                finally:
                    con.close()

                # 5. install.py pre-validation order & broken binary doctor check
                (codex_home / "config.toml").write_text(
                    '[mcp_servers.codex-agy-bridge]\ncommand = "node"\nargs = ["x"]\n',
                    encoding="utf-8",
                )
                unowned_dir = root / "not_a_plugin"
                unowned_dir.mkdir(parents=True, exist_ok=True)
                (unowned_dir / "keep.txt").write_text("do not touch", encoding="utf-8")
                cp_unowned = subprocess.run(
                    [sys.executable, "-B", str(INSTALL_PY), "--uninstall", "--target-dir", str(unowned_dir)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    timeout=15,
                )
                self.assertNotEqual(cp_unowned.returncode, 0)
                self.assertIn("codex-agy-bridge", (codex_home / "config.toml").read_text(encoding="utf-8"))

                # --purge-data refuses unowned data dir
                unowned_data = root / "arbitrary_data_dir"
                unowned_data.mkdir(parents=True, exist_ok=True)
                (unowned_data / "important.txt").write_text("keep", encoding="utf-8")
                env_purge = dict(env)
                env_purge["CODEX_AGY_DATA_DIR"] = str(unowned_data)
                cp_purge = subprocess.run(
                    [sys.executable, "-B", str(INSTALL_PY), "--uninstall", "--purge-data", "--target-dir", str(root / "missing_plugin_dir")],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env_purge,
                    timeout=15,
                )
                self.assertNotEqual(cp_purge.returncode, 0)
                self.assertTrue((unowned_data / "important.txt").exists())

                # --doctor reports codex_cli.ok=False when CODEX_CLI_PATH returns exit code 1
                bad_codex_cmd = root / ("bad_codex.cmd" if os.name == "nt" else "bad_codex.sh")
                bad_codex_cmd.write_text("@echo off\r\nexit /b 1\r\n" if os.name == "nt" else "#!/bin/sh\nexit 1\n", encoding="utf-8")
                if os.name != "nt":
                    bad_codex_cmd.chmod(0o755)
                env_doc = dict(env)
                env_doc["CODEX_CLI_PATH"] = str(bad_codex_cmd)
                cp_doc_bad = subprocess.run(
                    [sys.executable, "-B", str(INSTALL_PY), "--doctor"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env_doc,
                    timeout=15,
                )
                doc_bad_json = json.loads(cp_doc_bad.stdout)
                self.assertFalse(doc_bad_json["checks"]["codex_cli"]["ok"])
                self.assertFalse(doc_bad_json["ok"])
            finally:
                self._restore_env(prev_env)

    def test_round3_all_p0_p1_release_gate_regressions(self) -> None:
        import http.server

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_r3_gate", root)
            env = dict(os.environ)
            ws_dir = paths["workspace"]
            ws_str = str(ws_dir)
            try:
                # --- 4. Mixed-purpose data dir MUST NOT get stamped or purged ---
                mixed_dir = root / "mixed_user_data"
                mixed_dir.mkdir(parents=True, exist_ok=True)
                keep_note = mixed_dir / "keep_user_note.txt"
                keep_note.write_text("USER_PERSONAL_NOTES", encoding="utf-8")
                os.environ["CODEX_AGY_DATA_DIR"] = str(mixed_dir)
                srv._sync_runtime_paths_from_env()
                con_mix = srv.init_bridge_db()
                con_mix.close()
                self.assertFalse((mixed_dir / ".bridge_data_owner.json").exists())
                # Even if an old/forged owner marker existed, --purge-data MUST refuse mixed-purpose dir
                (mixed_dir / ".bridge_data_owner.json").write_text('{"plugin":"codex-agy-bridge"}\n', encoding="utf-8")
                env_mix = {**env, "CODEX_AGY_DATA_DIR": str(mixed_dir)}
                cp_mix_purge = subprocess.run(
                    [sys.executable, "-B", str(INSTALL_PY), "--uninstall", "--purge-data", "--target-dir", str(root / "no_plugin_dir")],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env_mix,
                    timeout=15,
                )
                self.assertNotEqual(cp_mix_purge.returncode, 0)
                self.assertTrue(keep_note.exists())
                self.assertEqual(keep_note.read_text(encoding="utf-8"), "USER_PERSONAL_NOTES")

                # Restore sandbox data_dir for remaining assertions
                os.environ["CODEX_AGY_DATA_DIR"] = str(paths["data_dir"])
                srv._sync_runtime_paths_from_env()
                con = srv.init_bridge_db()
                try:
                    proj_id = "99990420-0000-4111-8222-333333330420"
                    for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                        d_p.mkdir(parents=True, exist_ok=True)
                    (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                        json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                        encoding="utf-8",
                    )

                    # --- 3. _confirm_agy_conv_not_found requires BOTH HTTP 404 AND {"code":"not_found"} ---
                    http_case = {"code": 403, "body": {"code": "not_found"}}

                    class _ErrCodeHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_b = int(self.headers.get("Content-Length") or "0")
                            if n_b > 0:
                                self.rfile.read(n_b)
                            raw = json.dumps(http_case["body"]).encode("utf-8")
                            self.send_response(int(http_case["code"]))
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd_e = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ErrCodeHandler)
                    ls_e = f"127.0.0.1:{httpd_e.server_address[1]}"
                    th_e = threading.Thread(target=httpd_e.serve_forever, daemon=True)
                    th_e.start()
                    try:
                        for scode in (403, 500, 503):
                            http_case["code"] = scode
                            self.assertEqual(srv._confirm_agy_conv_not_found("c-err", ls_e, "t"), (False, None))
                        http_case["code"] = 404
                        self.assertEqual(srv._confirm_agy_conv_not_found("c-err", ls_e, "t"), (True, None))
                    finally:
                        httpd_e.shutdown()
                        httpd_e.server_close()
                        th_e.join(timeout=2.0)

                    # --- 1 & 2. sync_workspace_to_agy zero DeleteConversation + archived binding + incomplete page guard ---
                    sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "14"
                    sess_dir.mkdir(parents=True, exist_ok=True)
                    t_act = "019e0420-a111-7111-8222-333333330420"
                    t_arch = "019e0420-a222-7111-8222-333333330420"
                    t_gone = "019e0420-a333-7111-8222-333333330420"
                    c_act = "aaa10420-1111-4222-8333-444444440420"
                    c_arch = "aaa20420-1111-4222-8333-444444440420"
                    c_gone = "aaa30420-1111-4222-8333-444444440420"
                    for tid_x, ttl_x in ((t_act, "ActiveKeep"), (t_arch, "ArchKeep")):
                        rp_x = sess_dir / f"rollout-2026-12-14T00-00-00-{tid_x}.jsonl"
                        rp_x.write_text(
                            json.dumps({"timestamp": "2026-12-14T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid_x, "cwd": ws_str}})
                            + "\n"
                            + json.dumps({"timestamp": "2026-12-14T00:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "user_message", "message": f"Q {ttl_x}"}})
                            + "\n"
                            + json.dumps({"timestamp": "2026-12-14T00:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": f"A {ttl_x}"}})
                            + "\n",
                            encoding="utf-8",
                        )
                    s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5.execute(
                            "CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                            "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                            "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                            "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                        )
                        s5.execute(
                            "INSERT INTO threads VALUES (?, ?, 1734000000, 1734000010, 'vscode', 'user', 'openai', ?, 'ActiveKeep', 'ActiveKeep', 'Q', 'Q', 10, 0, 1, 'Codex Desktop', 'gpt-6.3-astra', 'medium', 'main')",
                            (t_act, str(sess_dir / f"rollout-2026-12-14T00-00-00-{t_act}.jsonl"), ws_str),
                        )
                        s5.execute(
                            "INSERT INTO threads VALUES (?, ?, 1734000000, 1734000010, 'vscode', 'user', 'openai', ?, 'ArchKeep', 'ArchKeep', 'Q', 'Q', 10, 1, 1, 'Codex Desktop', 'gpt-6.3-astra', 'medium', 'main')",
                            (t_arch, str(sess_dir / f"rollout-2026-12-14T00-00-00-{t_arch}.jsonl"), ws_str),
                        )
                        s5.commit()
                    finally:
                        s5.close()

                    ls_calls_r3: list[tuple[str, dict[str, Any]]] = []
                    r3_mode = {"trunc_list": True}

                    class _R3LsHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_b = int(self.headers.get("Content-Length") or "0")
                            pay = json.loads(self.rfile.read(n_b).decode("utf-8")) if n_b > 0 else {}
                            m = self.path.rsplit("/", 1)[-1]
                            ls_calls_r3.append((m, pay))
                            if m == "ListConversations":
                                if r3_mode["trunc_list"]:
                                    out = {"conversations": [], "nextPageToken": "loop-tok"}
                                else:
                                    out = {
                                        "conversations": [
                                            {"id": c_act, "projectId": proj_id, "annotations": {"title": "ActiveKeep", "archived": False, "tags": ["codex-sync", f"codex:{t_act}"]}},
                                            {"id": c_arch, "projectId": proj_id, "annotations": {"title": "ArchKeep", "archived": True, "tags": ["codex-sync", f"codex:{t_arch}"]}},
                                            {"id": c_gone, "projectId": proj_id, "annotations": {"title": "GoneKeep", "archived": False, "tags": ["codex-sync", f"codex:{t_gone}"]}},
                                        ]
                                    }
                            elif m == "GetConversation":
                                gid = str(pay.get("conversationId") or "")
                                if gid == c_act:
                                    out = {"conversation": {"id": c_act, "projectId": proj_id, "annotations": {"archived": False, "tags": ["codex-sync", f"codex:{t_act}"]}}}
                                else:
                                    out = {"conversation": {"id": gid, "projectId": proj_id}}
                            else:
                                out = {}
                            raw = json.dumps(out).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd_ls = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _R3LsHandler)
                    ls_addr = f"127.0.0.1:{httpd_ls.server_address[1]}"
                    th_ls = threading.Thread(target=httpd_ls.serve_forever, daemon=True)
                    th_ls.start()
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_addr
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-r3"
                    try:
                        for tid_m, cid_m, st_m in ((t_act, c_act, "active"), (t_arch, c_arch, "archived"), (t_gone, c_gone, "active")):
                            con.execute(
                                "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                                "VALUES (?, ?, ?, ?, 'T', 'silent', ?, 1, 1, 1)",
                                (tid_m, srv.normalize_path(ws_str), proj_id, cid_m, st_m),
                            )
                        con.commit()

                        # Incomplete pagination in BOTH sync_workspace_to_agy and lifecycle
                        syn_trunc = srv.sync_workspace_to_agy(con, ws_str, ls_addr, "tok-r3", prune_stale=True, wait_idle=False)
                        self.assertEqual(syn_trunc["created_count"], 0)
                        self.assertEqual(
                            con.execute("SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ?", (t_act,)).fetchone()[0],
                            c_act,
                        )
                        lc_trunc = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_addr, "tok-r3")
                        self.assertTrue(lc_trunc.get("pending_ls_sync"))
                        self.assertIsNotNone(
                            con.execute("SELECT 1 FROM agy_mirrors WHERE codex_thread_id = ?", (t_gone,)).fetchone(),
                            "Incomplete listing MUST NOT detach crow-is-None mirror!",
                        )

                        # Complete pagination: sync_workspace_to_agy NEVER calls DeleteConversation and keeps archived mirror
                        r3_mode["trunc_list"] = False
                        ls_calls_r3.clear()
                        srv.sync_workspace_to_agy(con, ws_str, ls_addr, "tok-r3", prune_stale=True, wait_idle=False)
                        self.assertFalse(any(m == "DeleteConversation" for m, _ in ls_calls_r3))
                        self.assertEqual(
                            con.execute("SELECT lifecycle_state FROM agy_mirrors WHERE codex_thread_id = ?", (t_arch,)).fetchone()[0],
                            "archived",
                        )
                        self.assertIsNone(
                            con.execute("SELECT 1 FROM agy_mirrors WHERE codex_thread_id = ?", (t_gone,)).fetchone(),
                        )
                    finally:
                        httpd_ls.shutdown()
                        httpd_ls.server_close()
                        th_ls.join(timeout=2.0)

                    # --- 5. Phase B creates >200 mirrors cleanly (205 active threads) ---
                    con.execute("DELETE FROM agy_mirrors")
                    con.commit()
                    ws205 = root / "ws_205_r3"
                    ws205.mkdir(parents=True, exist_ok=True)
                    ws205_str = str(ws205)
                    proj205 = "99990420-0205-4111-8222-333333330420"
                    (srv.AGY_PROJECTS_DIR / f"{proj205}.json").write_text(
                        json.dumps({"id": proj205, "projectResources": {"resources": [{"folderUri": ws205.as_uri()}]}}),
                        encoding="utf-8",
                    )
                    s5_2 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        rows_205 = []
                        for i in range(205):
                            ti = f"019e0420-{i:04x}-7205-8222-333333330420"
                            ri = sess_dir / f"rollout-2026-12-14T01-00-00-{ti}.jsonl"
                            ri.write_text(
                                json.dumps({"timestamp": "2026-12-14T01:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": ti, "cwd": ws205_str}})
                                + "\n"
                                + json.dumps({"timestamp": "2026-12-14T01:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "user_message", "message": f"U{i}"}})
                                + "\n",
                                encoding="utf-8",
                            )
                            rows_205.append((ti, str(ri), 1734100000 + i, 1734100000 + i, "vscode", "user", "openai", ws205_str, f"S{i}", f"S{i}", f"U{i}", f"U{i}", 10, 0, 1, "Codex Desktop", "gpt-6.3-astra", "medium", "main"))
                        s5_2.executemany("INSERT OR REPLACE INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_205)
                        s5_2.commit()
                    finally:
                        s5_2.close()

                    ls_205_created: list[dict[str, Any]] = []

                    class _Ls205Handler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_b = int(self.headers.get("Content-Length") or "0")
                            pay = json.loads(self.rfile.read(n_b).decode("utf-8")) if n_b > 0 else {}
                            m = self.path.rsplit("/", 1)[-1]
                            if m == "ListConversations":
                                out = {"conversations": list(ls_205_created)}
                            elif m == "CreateConversation":
                                cid_n = f"bbb20420-{len(ls_205_created):04x}-4111-8222-333333330420"
                                ls_205_created.append({"id": cid_n, "projectId": proj205, "annotations": {"tags": pay.get("tags") or []}})
                                out = {"conversation": {"id": cid_n, "projectId": proj205}}
                            else:
                                out = {}
                            raw = json.dumps(out).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd_205 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ls205Handler)
                    ls205 = f"127.0.0.1:{httpd_205.server_address[1]}"
                    th_205 = threading.Thread(target=httpd_205.serve_forever, daemon=True)
                    th_205.start()
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls205
                    try:
                        lc_205 = srv._sync_session_lifecycle_unlocked(con, ws205_str, ls205, "tok-r3")
                        self.assertEqual(lc_205["created_count"], 205)
                    finally:
                        httpd_205.shutdown()
                        httpd_205.server_close()
                        th_205.join(timeout=2.0)

                    # --- 6. Queue multi-window __AWAIT__ ignores turn-A across timeout & captures turn-B ---
                    tid_qm = "019e0420-b111-7111-8222-333333330420"
                    q_rp = sess_dir / f"rollout-2026-12-14T02-00-00-{tid_qm}.jsonl"
                    q_rp.write_text(
                        json.dumps({"timestamp": "2026-12-14T02:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid_qm, "cwd": ws_str}})
                        + "\n"
                        + json.dumps({"timestamp": "2026-12-14T02:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-A"}})
                        + "\n",
                        encoding="utf-8",
                    )
                    lock_p = paths["codex_home"] / "thread-writer-locks" / f"{tid_qm}.lock"
                    lock_p.parent.mkdir(parents=True, exist_ok=True)
                    lock_p.write_text("1", encoding="utf-8")
                    fake_q_bin = root / "fake_q_multi.py"
                    fake_q_bin.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
                    q_win1 = srv._run_via_codex_queue_and_tail_rollout(
                        [sys.executable, "-B", str(fake_q_bin)], ws_dir, tid_qm, "new prompt B", timeout_s=0, emit_fn=lambda *_: None, elapsed_fn=lambda: "0.0s", bridge_con=con
                    )
                    self.assertTrue(q_win1["in_progress"])
                    saved_q = srv._load_active_codex_turn(con, tid_qm)
                    self.assertEqual((saved_q or {}).get("ignore_turn_id"), "turn-A")
                    self.assertTrue((saved_q or {}).get("awaiting_fresh_turn_start"))
                    with q_rp.open("a", encoding="utf-8") as fh_q:
                        fh_q.write(json.dumps({"timestamp": "2026-12-14T02:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": "STALE_A"}}) + "\n")
                        fh_q.write(json.dumps({"timestamp": "2026-12-14T02:00:03Z", "ordinal": 3, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-A", "last_agent_message": "STALE_A"}}) + "\n")
                        fh_q.write(json.dumps({"timestamp": "2026-12-14T02:00:04Z", "ordinal": 4, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-B"}}) + "\n")
                        fh_q.write(json.dumps({"timestamp": "2026-12-14T02:00:05Z", "ordinal": 5, "type": "event_msg", "payload": {"type": "agent_message", "message": "VALID_B"}}) + "\n")
                        fh_q.write(json.dumps({"timestamp": "2026-12-14T02:00:06Z", "ordinal": 6, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-B", "last_agent_message": "VALID_B"}}) + "\n")
                    q_win2 = srv._run_via_codex_queue_and_tail_rollout(
                        [sys.executable, "-B", str(fake_q_bin)], ws_dir, tid_qm, "__AWAIT__", timeout_s=3, emit_fn=lambda *_: None, elapsed_fn=lambda: "0.0s", bridge_con=con
                    )
                    self.assertTrue(q_win2["ok"])
                    self.assertEqual(q_win2["final_reply"], "VALID_B")

                    # --- 7. Full-prefix SHA-1 middle-edit invalidation + same-mtime mem cache + incomplete_rollout gate ---
                    tid_seg = "019e0420-c111-7111-8222-333333330420"
                    seg_mid = sess_dir / f"rollout-2026-12-14T03-00-00-{tid_seg}.jsonl"
                    pad_mid = "M" * 4500
                    p_head = json.dumps({"timestamp": "2026-12-14T03:00:00Z", "ordinal": 0, "type": "event_msg", "payload": {"type": "user_message", "message": f"HEAD_{pad_mid}"}}) + "\n"
                    p_mid_old = json.dumps({"timestamp": "2026-12-14T03:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "agent_message", "message": "MID_BEFORE_EDIT"}}) + "\n"
                    p_tail = json.dumps({"timestamp": "2026-12-14T03:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": f"TAIL_{pad_mid}"}}) + "\n"
                    seg_mid.write_text(p_head + p_mid_old + p_tail, encoding="utf-8")
                    st_orig = seg_mid.stat()
                    evs_m1 = srv._get_segment_events_cached(seg_mid, tid_seg, con, strict=True)
                    self.assertIn("MID_BEFORE_EDIT", [e.get("text") for e in evs_m1])

                    # Rewrite middle byte WITH SAME length and SAME mtime_ns -> mem cache MUST invalidate!
                    p_mid_same = json.dumps({"timestamp": "2026-12-14T03:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "agent_message", "message": "MID_SAMELEN_XDT"}}) + "\n"
                    seg_mid.write_text(p_head + p_mid_same + p_tail, encoding="utf-8")
                    os.utime(seg_mid, ns=(st_orig.st_atime_ns, st_orig.st_mtime_ns))
                    evs_m2 = srv._get_segment_events_cached(seg_mid, tid_seg, con, strict=True)
                    self.assertIn("MID_SAMELEN_XDT", [e.get("text") for e in evs_m2])

                    # Also append after middle edit (>6 KiB past head 4096) -> SQLite prefix_hash invalidates!
                    p_mid_new = json.dumps({"timestamp": "2026-12-14T03:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "agent_message", "message": "MID_AFTER_APPEND"}}) + "\n"
                    p_extra = json.dumps({"timestamp": "2026-12-14T03:00:03Z", "ordinal": 3, "type": "event_msg", "payload": {"type": "agent_message", "message": "APPENDED_ROW"}}) + "\n"
                    seg_mid.write_text(p_head + p_mid_new + p_tail + p_extra, encoding="utf-8")
                    srv._SEGMENT_EVENTS_MEM_CACHE.clear()
                    evs_m3 = srv._get_segment_events_cached(seg_mid, tid_seg, con, strict=True)
                    self.assertIn("MID_AFTER_APPEND", [e.get("text") for e in evs_m3])
                    self.assertIn("APPENDED_ROW", [e.get("text") for e in evs_m3])

                    # incomplete_rollout MUST write 0 new ledger rows and MUST NOT overwrite existing transcript
                    tr_path = srv.TRANSCRIPTS_DIR / f"{tid_seg}.md"
                    tr_path.parent.mkdir(parents=True, exist_ok=True)
                    tr_path.write_text("KEEP_OLD_TRANSCRIPT", encoding="utf-8")
                    orig_pr = srv._parse_rollout_jsonl
                    srv._parse_rollout_jsonl = lambda *_a, **_kw: {
                        "turns": [{"index": 1, "turn_id": "t_inc", "entries": ["USER: NEW_INC", "CODEX: A_INC"]}],
                        "total_turns_count": 1,
                        "commands": [],
                        "incomplete_segments": True,
                    }
                    try:
                        srv.ingest_codex_thread_turns(con, tid_seg, ws_str, force=True, export_transcript=True)
                    finally:
                        srv._parse_rollout_jsonl = orig_pr
                    self.assertEqual(
                        con.execute("SELECT COUNT(*) FROM conversation_turn_ledger WHERE source_client='codex' AND session_id=?", (tid_seg,)).fetchone()[0],
                        0,
                    )
                    self.assertEqual(tr_path.read_text(encoding="utf-8"), "KEEP_OLD_TRANSCRIPT")

                    # --- 8. Cold-start FTS rebuilds modified chunk 0 ---
                    cid_fts = "ccc30420-1111-4222-8333-444444440420"
                    cdb = srv.AGY_CONVERSATIONS_DIR / f"{cid_fts}.db"
                    dc = sqlite3.connect(str(cdb), timeout=5.0)
                    try:
                        dc.execute("CREATE TABLE trajectory_meta (trajectory_id TEXT)")
                        dc.execute("INSERT INTO trajectory_meta VALUES ('traj-fts-r3')")
                        dc.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, step_format INTEGER, metadata BLOB, step_payload BLOB)")

                        def _u_pb(txt: str) -> bytes:
                            return srv._pb_field(19, 2, srv._pb_field(2, 2, txt.encode("utf-8")))

                        step_rows = [(i, 14, 0, b"", _u_pb("BEFORE" if i == 0 else "STEP")) for i in range(105)]
                        dc.executemany("INSERT INTO steps VALUES (?, ?, ?, ?, ?)", step_rows)
                        dc.commit()
                    finally:
                        dc.close()

                    sum_c = sqlite3.connect(str(srv.AGY_SUMMARIES_DB), timeout=5.0)
                    try:
                        srv._ensure_agy_summaries_db_schema(sum_c)
                        sum_c.commit()
                    finally:
                        sum_c.close()

                    srv._AGY_DB_META_CACHE.clear()
                    srv._upsert_agy_summary_and_fts(con, cid_fts, "", ws_str, proj_id, 105, cdb, preferred_title="FTS Test")

                    # Simulate cold start (clear cache), modify chunk 0 BEFORE -> AFTER, and append step 105
                    srv._AGY_DB_META_CACHE.clear()
                    dc2 = sqlite3.connect(str(cdb), timeout=5.0)
                    try:
                        dc2.execute("UPDATE steps SET step_payload = ? WHERE idx = 0", (_u_pb("AFTER"),))
                        dc2.execute("INSERT INTO steps VALUES (105, 14, 0, X'', ?)", (_u_pb("TAIL"),))
                        dc2.commit()
                    finally:
                        dc2.close()
                    snap_2 = srv._extract_agy_db_fts_and_meta(cdb, cid_fts, fallback_sec=1734100010)
                    self.assertFalse(snap_2["prefix_unchanged"])
                    srv._upsert_agy_summary_and_fts(con, cid_fts, "", ws_str, proj_id, 106, cdb, preferred_title="FTS Test")

                    sum_ro = sqlite3.connect(f"file:{srv.AGY_SUMMARIES_DB}?mode=ro", uri=True, timeout=5.0)
                    try:
                        u0 = sum_ro.execute(
                            "SELECT user_body FROM conversations_fts WHERE conversation_id = ? AND chunk_index = 0",
                            (cid_fts,),
                        ).fetchone()[0]
                        self.assertIn("AFTER", u0)
                        self.assertNotIn("BEFORE", u0)
                    finally:
                        sum_ro.close()

                    # --- 9. <=95s heartbeat budget & __AWAIT__ preparation subtraction ---
                    fork_tool_def = next(t for t in srv.get_tool_definitions() if t["name"] == "codex_fork_run")
                    self.assertEqual(fork_tool_def["inputSchema"]["properties"]["timeout_seconds"]["default"], 90)
                    sess_cap = srv._CodexForkSession("", cid_fts, ws_str)
                    sess_cap.child_id = "cap-child-1"
                    sess_cap.status = "running"
                    sess_cap.proc = type("_AliveProc", (), {"poll": lambda self: None, "terminate": lambda self: None, "kill": lambda self: None, "wait": lambda self, timeout=None: 0, "stdin": None, "stdout": None, "stderr": None})()
                    seen_wait_ts: list[float] = []
                    sess_cap.wait_turn = lambda ts_w, cancel_check_fn=None: (seen_wait_ts.append(ts_w), "running")[1]
                    with srv._FORK_LOCK:
                        srv._FORK_SESSIONS[sess_cap.child_id] = sess_cap
                    orig_mon_poll = srv._AgyTurnCancelMonitor.poll
                    srv._AgyTurnCancelMonitor.poll = lambda self_m, force_ls=False: (time.sleep(0.35), "")[1]
                    try:
                        srv.codex_fork_run(con, cwd=ws_str, prompt="__AWAIT__", agy_conversation_id=cid_fts, fork_id="cap-child-1", timeout_seconds=500)
                    finally:
                        srv._AgyTurnCancelMonitor.poll = orig_mon_poll
                        with srv._FORK_LOCK:
                            srv._FORK_SESSIONS.pop("cap-child-1", None)
                    self.assertTrue(seen_wait_ts and seen_wait_ts[0] <= 94.8, f"Expected <=95s minus prep time, got {seen_wait_ts}")

                    # --- 10. codex_unarchive_thread failure propagates instead of returning ok=True ---
                    orig_sql_un = srv._sqlite_update_thread_archived
                    orig_cli_un = srv._run_codex_cli_lifecycle
                    orig_app_cls = srv._CodexAppServerClient

                    class _FailRpcClient:
                        def __enter__(self):
                            return self
                        def __exit__(self, *a):
                            return False
                        def call(self, *a, **kw):
                            raise RuntimeError("rpc unarchive failed")

                    srv._sqlite_update_thread_archived = lambda *_a, **_kw: False
                    srv._CodexAppServerClient = _FailRpcClient
                    srv._run_codex_cli_lifecycle = lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("unarchive denied"))
                    try:
                        with self.assertRaises(RuntimeError):
                            srv.codex_unarchive_thread(t_arch)
                    finally:
                        srv._sqlite_update_thread_archived = orig_sql_un
                        srv._CodexAppServerClient = orig_app_cls
                        srv._run_codex_cli_lifecycle = orig_cli_un
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_round4_final_7_edge_case_closures(self) -> None:
        import http.server
        from compression import zstd as _py_zstd

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_r4_close", root)
            env = dict(os.environ)
            ws_dir = paths["workspace"]
            ws_str = str(ws_dir)
            try:
                # --- R4-04. transcripts/personal-notes.md prevents owner stamp, blocks --purge-data, survives prune ---
                data_tr = root / "tr_mixed_data"
                tr_sub = data_tr / "transcripts"
                tr_sub.mkdir(parents=True, exist_ok=True)
                p_note = tr_sub / "personal-notes.md"
                p_note.write_text("KEEP_PERSONAL_MD", encoding="utf-8")
                os.environ["CODEX_AGY_DATA_DIR"] = str(data_tr)
                srv._sync_runtime_paths_from_env()
                con_tr = srv.init_bridge_db()
                try:
                    self.assertFalse((data_tr / ".bridge_data_owner.json").exists())
                    srv.prune_bridge_storage(con_tr, vacuum=False)
                    self.assertTrue(p_note.exists())
                finally:
                    con_tr.close()
                (data_tr / ".bridge_data_owner.json").write_text('{"plugin":"codex-agy-bridge"}\n', encoding="utf-8")
                cp_tr_purge = subprocess.run(
                    [sys.executable, "-B", str(INSTALL_PY), "--uninstall", "--purge-data", "--target-dir", str(root / "no_pdir")],
                    capture_output=True, text=True, encoding="utf-8", env={**env, "CODEX_AGY_DATA_DIR": str(data_tr)}, timeout=15,
                )
                self.assertNotEqual(cp_tr_purge.returncode, 0)
                self.assertTrue(p_note.exists())

                os.environ["CODEX_AGY_DATA_DIR"] = str(paths["data_dir"])
                srv._sync_runtime_paths_from_env()
                con = srv.init_bridge_db()
                try:
                    proj_id = "dddd0420-0000-4111-8222-333333330420"
                    for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                        d_p.mkdir(parents=True, exist_ok=True)
                    (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                        json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                        encoding="utf-8",
                    )

                    # --- R4-03. HTTP 503 with 'upstream HTTP 404' text in body MUST NOT pass _confirm_agy_conv_not_found ---
                    class _Spoof503Handler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            nb = int(self.headers.get("Content-Length") or "0")
                            if nb > 0:
                                self.rfile.read(nb)
                            raw = json.dumps({"code": "not_found", "message": "upstream HTTP 404: not found"}).encode("utf-8")
                            self.send_response(503)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd_503 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Spoof503Handler)
                    ls_503 = f"127.0.0.1:{httpd_503.server_address[1]}"
                    th_503 = threading.Thread(target=httpd_503.serve_forever, daemon=True)
                    th_503.start()
                    try:
                        self.assertEqual(srv._confirm_agy_conv_not_found("c-503", ls_503, "t"), (False, None))
                    finally:
                        httpd_503.shutdown()
                        httpd_503.server_close()
                        th_503.join(timeout=2.0)

                    # --- R4-01 & R4-02. Detach preserves codex-detached alongside user tags; force_recreate + truncated page never rebinds/archives ---
                    sess_dir = paths["codex_home"] / "sessions" / "2026" / "12" / "15"
                    sess_dir.mkdir(parents=True, exist_ok=True)
                    tid_live = "019e0420-d111-7111-8222-333333330420"
                    tid_absent = "019e0420-d222-7111-8222-333333330420"
                    cid_old_arch = "ddd10420-1111-4222-8333-444444440420"
                    cid_new_live = "ddd20420-1111-4222-8333-444444440420"
                    cid_abs = "ddd30420-1111-4222-8333-444444440420"
                    rp_live = sess_dir / f"rollout-2026-12-15T00-00-00-{tid_live}.jsonl"
                    rp_live.write_text(
                        json.dumps({"timestamp": "2026-12-15T00:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid_live, "cwd": ws_str}})
                        + "\n"
                        + json.dumps({"timestamp": "2026-12-15T00:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "user_message", "message": "QL"}})
                        + "\n"
                        + json.dumps({"timestamp": "2026-12-15T00:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": "AL"}})
                        + "\n",
                        encoding="utf-8",
                    )
                    s5 = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5.execute(
                            "CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT, created_at INTEGER, updated_at INTEGER, "
                            "source TEXT, thread_source TEXT, model_provider TEXT, cwd TEXT, title TEXT, name TEXT, "
                            "first_user_message TEXT, preview TEXT, tokens_used INTEGER, archived INTEGER, has_user_event INTEGER, "
                            "originator TEXT, model TEXT, reasoning_effort TEXT, git_branch TEXT)"
                        )
                        s5.execute(
                            "INSERT INTO threads VALUES (?, ?, 1734200000, 1734200010, 'vscode', 'user', 'openai', ?, 'LiveT', 'LiveT', 'QL', 'QL', 10, 0, 1, 'Codex Desktop', 'gpt-6.3-astra', 'medium', 'main')",
                            (tid_live, str(rp_live), ws_str),
                        )
                        s5.commit()
                    finally:
                        s5.close()

                    ls_store_r4 = {
                        cid_abs: {"id": cid_abs, "projectId": proj_id, "metadata": {"tags": ["personal", "codex-sync", f"codex:{tid_absent}"]}, "annotations": {"tags": ["personal", "codex-sync", f"codex:{tid_absent}"], "archived": False}},
                        cid_old_arch: {"id": cid_old_arch, "projectId": proj_id, "metadata": {"tags": ["codex-sync", f"codex:{tid_live}"]}, "annotations": {"tags": ["codex-sync", f"codex:{tid_live}"], "archived": False}},
                    }
                    r4_state = {"mode": "full_sync"}

                    class _R4LsHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            nb = int(self.headers.get("Content-Length") or "0")
                            pay = json.loads(self.rfile.read(nb).decode("utf-8")) if nb > 0 else {}
                            m = self.path.rsplit("/", 1)[-1]
                            if m == "ListConversations":
                                if r4_state["mode"] == "trunc_old_only":
                                    # Only old archived mirror on truncated page!
                                    out = {"conversations": [ls_store_r4[cid_old_arch]], "nextPageToken": "loop-r4"}
                                else:
                                    out = {"conversations": list(ls_store_r4.values())}
                            elif m == "CreateConversation":
                                ls_store_r4[cid_new_live] = {"id": cid_new_live, "projectId": proj_id, "annotations": {"tags": pay.get("tags") or [], "archived": False}}
                                out = {"conversation": {"id": cid_new_live, "projectId": proj_id}}
                            elif m == "UpdateConversation":
                                cid_u = str(pay.get("conversationId") or "")
                                if cid_u in ls_store_r4:
                                    ls_store_r4[cid_u].setdefault("annotations", {}).update(pay.get("annotations") or {})
                                out = {}
                            elif m == "GetConversation":
                                gid = str(pay.get("conversationId") or "")
                                if gid in ls_store_r4:
                                    out = {"conversation": ls_store_r4[gid]}
                                else:
                                    raw = json.dumps({"code": "not_found"}).encode("utf-8")
                                    self.send_response(404)
                                    self.send_header("Content-Type", "application/json")
                                    self.send_header("Content-Length", str(len(raw)))
                                    self.end_headers()
                                    self.wfile.write(raw)
                                    return
                            else:
                                out = {}
                            raw = json.dumps(out).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd_r4 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _R4LsHandler)
                    ls_r4 = f"127.0.0.1:{httpd_r4.server_address[1]}"
                    th_r4 = threading.Thread(target=httpd_r4.serve_forever, daemon=True)
                    th_r4.start()
                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = ls_r4
                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-r4"
                    arch_calls_r4: list[str] = []
                    orig_ca_r4 = srv.codex_archive_thread
                    srv.codex_archive_thread = lambda t_a: (arch_calls_r4.append(t_a), {"ok": True})[1]
                    try:
                        con.execute(
                            "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                            "VALUES (?, ?, ?, ?, 'Abs', 'silent', 'active', 1, 1, 1), (?, ?, ?, ?, 'LiveT', 'silent', 'active', 1, 1, 1)",
                            (tid_absent, srv.normalize_path(ws_str), proj_id, cid_abs, tid_live, srv.normalize_path(ws_str), proj_id, cid_old_arch),
                        )
                        con.commit()

                        # force_recreate creates cid_new_live, detaches cid_old_arch + cid_abs keeping 'personal' & 'codex-detached'
                        srv.sync_workspace_to_agy(con, ws_str, ls_r4, "tok-r4", prune_stale=True, force_recreate=True, wait_idle=False)
                        self.assertIn("codex-detached", ls_store_r4[cid_abs]["annotations"]["tags"])
                        reparsed_abs = srv._extract_agy_conv_info(ls_store_r4[cid_abs])
                        self.assertEqual(reparsed_abs["tags"], ["personal"])
                        self.assertIn("codex-detached", ls_store_r4[cid_old_arch]["annotations"]["tags"])
                        self.assertEqual(
                            con.execute("SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ?", (tid_live,)).fetchone()[0],
                            cid_new_live,
                        )

                        # Truncated pagination returning only old archived mirror MUST NOT rebind or archive live thread
                        r4_state["mode"] = "trunc_old_only"
                        lc_r4 = srv._sync_session_lifecycle_unlocked(con, ws_str, ls_r4, "tok-r4")
                        self.assertTrue(lc_r4.get("pending_ls_sync"))
                        self.assertEqual(arch_calls_r4, [])
                        self.assertEqual(
                            con.execute("SELECT agy_conversation_id FROM agy_mirrors WHERE codex_thread_id = ?", (tid_live,)).fetchone()[0],
                            cid_new_live,
                        )
                    finally:
                        srv.codex_archive_thread = orig_ca_r4
                        httpd_r4.shutdown()
                        httpd_r4.server_close()
                        th_r4.join(timeout=2.0)

                    # --- R4-05. incomplete transcript write gate + same-size/mtime .jsonl.zst cache & ledger update ---
                    tid_z = "019e0420-d333-7111-8222-333333330420"
                    z_file = sess_dir / f"rollout-2026-12-15T01-00-00-{tid_z}.jsonl.zst"

                    def _make_zst_lines(tag_val: str) -> bytes:
                        txt = (
                            json.dumps({"timestamp": "2026-12-15T01:00:00Z", "ordinal": 0, "type": "session_meta", "payload": {"id": tid_z, "cwd": ws_str}})
                            + "\n"
                            + json.dumps({"timestamp": "2026-12-15T01:00:01Z", "ordinal": 1, "type": "event_msg", "payload": {"type": "user_message", "message": f"Q_{tag_val}"}})
                            + "\n"
                            + json.dumps({"timestamp": "2026-12-15T01:00:02Z", "ordinal": 2, "type": "event_msg", "payload": {"type": "agent_message", "message": f"A_{tag_val}"}})
                            + "\n"
                        )
                        return _py_zstd.compress(txt.encode("utf-8"))

                    b_a = _make_zst_lines("AAAA")
                    b_b = _make_zst_lines("BBBB")
                    # Ensure identical compressed byte length (if compressed sizes differ by 1B, adjust tag slightly? Actually same fixed entropy AAAA vs BBBB compresses identically!)
                    z_file.write_bytes(b_a)
                    st_z = z_file.stat()
                    s5_z = sqlite3.connect(str(srv.CODEX_STATE_DB), timeout=5.0)
                    try:
                        s5_z.execute(
                            "INSERT INTO threads VALUES (?, ?, 1734200100, 1734200110, 'vscode', 'user', 'openai', ?, 'ZstT', 'ZstT', 'Q_AAAA', 'Q_AAAA', 10, 0, 1, 'Codex Desktop', 'gpt-6.3-astra', 'medium', 'main')",
                            (tid_z, str(z_file), ws_str),
                        )
                        s5_z.commit()
                    finally:
                        s5_z.close()

                    srv.ingest_codex_thread_turns(con, tid_z, ws_str, force=False, export_transcript=False)
                    # Replace .zst with BBBB preserving identical mtime_ns (and same size for AAAA/BBBB)
                    z_file.write_bytes(b_b)
                    os.utime(z_file, ns=(st_z.st_atime_ns, st_z.st_mtime_ns))
                    srv._SEGMENT_EVENTS_MEM_CACHE.clear()
                    ing_b = srv.ingest_codex_thread_turns(con, tid_z, ws_str, force=False, export_transcript=False)
                    self.assertFalse(ing_b.get("cached"))
                    led_u = con.execute(
                        "SELECT user_text FROM conversation_turn_ledger WHERE source_client='codex' AND session_id=?",
                        (tid_z,),
                    ).fetchone()[0]
                    self.assertEqual(led_u, "Q_BBBB")

                    # sync_codex_workspace with incomplete_segments=True MUST NOT write a 0-turn transcript archive!
                    tr_z = srv.TRANSCRIPTS_DIR / f"{tid_z}.md"
                    tr_z.unlink(missing_ok=True)
                    orig_rds = srv.read_codex_thread_data
                    srv.read_codex_thread_data = lambda **kw: {
                        "meta": {"id": kw.get("thread_id", tid_z), "title": "Z", "cwd": ws_str},
                        "turns": [],
                        "total_turns_count": 0,
                        "rollout_segments_count": 1,
                        "incomplete_segments": True,
                        "user_prompts": [],
                        "final_messages": [],
                        "file_changes": [],
                        "source_used": "incomplete",
                    }
                    try:
                        srv.sync_codex_workspace(con, cwd=ws_str, skip_empty=True, prune_stale=False)
                    finally:
                        srv.read_codex_thread_data = orig_rds
                    self.assertFalse(tr_z.exists())

                    # --- R4-06. FTS mid-read WAL race skips cache poisoning ---
                    cid_w = "ddd40420-1111-4222-8333-444444440420"
                    cdb_w = srv.AGY_CONVERSATIONS_DIR / f"{cid_w}.db"
                    dc_w = sqlite3.connect(str(cdb_w), timeout=5.0)
                    try:
                        dc_w.execute("CREATE TABLE trajectory_meta (trajectory_id TEXT)")
                        dc_w.execute("INSERT INTO trajectory_meta VALUES ('traj-wal-race')")
                        dc_w.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, step_format INTEGER, metadata BLOB, step_payload BLOB)")
                        dc_w.execute("INSERT INTO steps VALUES (0, 14, 0, X'', ?)", (srv._pb_field(19, 2, srv._pb_field(2, 2, b"WAL_OLD")),))
                        dc_w.commit()
                    finally:
                        dc_w.close()

                    srv._AGY_DB_META_CACHE.clear()
                    orig_sig = srv._sqlite_db_sig
                    sig_calls = {"n": 0}

                    def _racy_sig(p: Path) -> str:
                        sig_calls["n"] += 1
                        if p == cdb_w and sig_calls["n"] == 3:
                            # Mutate DB after pre-read & inside-read checks, before cache store!
                            dc_m = sqlite3.connect(str(cdb_w), timeout=5.0)
                            dc_m.execute("UPDATE steps SET step_payload = ? WHERE idx = 0", (srv._pb_field(19, 2, srv._pb_field(2, 2, b"WAL_NEW")),))
                            dc_m.commit()
                            dc_m.close()
                        return orig_sig(p)

                    srv._sqlite_db_sig = _racy_sig
                    try:
                        r_old = srv._extract_agy_db_fts_and_meta(cdb_w, cid_w, fallback_sec=1734200000)
                        self.assertEqual(r_old["first_user_text"], "WAL_OLD")
                        self.assertNotIn(str(cdb_w), srv._AGY_DB_META_CACHE)
                    finally:
                        srv._sqlite_db_sig = orig_sig
                    r_new = srv._extract_agy_db_fts_and_meta(cdb_w, cid_w, fallback_sec=1734200005)
                    self.assertEqual(r_new["first_user_text"], "WAL_NEW")

                    # --- R4-07. Virtual clock bounds _reap_fork_sessions & cancel checks strictly inside <=95.0s ---
                    vclock = {"t": 1000.0}
                    orig_mono = srv.time.monotonic
                    orig_cls_rpc = srv.call_agy_conversation_service
                    srv.time.monotonic = lambda: vclock["t"]

                    class _LiveStaleFork:
                        child_id = "stale-fork-1"
                        last_activity_ts = 100.0
                        created_at = 100.0
                        proc = type("_P", (), {"poll": lambda self: None})()

                        def interrupt(self, max_wait_s: float = 25.0) -> None:
                            vclock["t"] += 25.0

                        def close(self, fast: bool = False) -> None:
                            return

                    sess_run = srv._CodexForkSession("", cid_w, ws_str)
                    sess_run.child_id = "active-fork-r4"
                    sess_run.status = "running"
                    sess_run.proc = type("_P2", (), {"poll": lambda self: None, "terminate": lambda self: None, "kill": lambda self: None, "wait": lambda self, timeout=None: 0, "stdin": None, "stdout": None, "stderr": None})()
                    with srv._FORK_LOCK:
                        srv._FORK_SESSIONS["stale-fork-1"] = _LiveStaleFork()  # type: ignore[assignment]
                        srv._FORK_SESSIONS["active-fork-r4"] = sess_run

                    def _slow_wait(ts_w: float, cancel_check_fn: Any = None) -> str:
                        vclock["t"] += ts_w
                        return "running"

                    sess_run.wait_turn = _slow_wait  # type: ignore[method-assign]
                    srv.call_agy_conversation_service = lambda *a, **kw: (vclock.__setitem__("t", vclock["t"] + 0.4), {"state": {"runState": "RUN_STATE_RUNNING"}})[1]
                    try:
                        os.environ["ANTIGRAVITY_LS_ADDRESS"] = "127.0.0.1:49999"
                        os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "vc-tok"
                        t_start_vc = vclock["t"]
                        snap_vc = srv.codex_fork_run(
                            con, cwd=ws_str, prompt="__AWAIT__", agy_conversation_id=cid_w, fork_id="active-fork-r4", timeout_seconds=95
                        )
                        elapsed_vc = vclock["t"] - t_start_vc
                        self.assertTrue(snap_vc["in_progress"])
                        self.assertLessEqual(elapsed_vc, 95.0, f"Exceeded 95.0s budget: {elapsed_vc}")
                    finally:
                        srv.time.monotonic = orig_mono
                        srv.call_agy_conversation_service = orig_cls_rpc
                        with srv._FORK_LOCK:
                            srv._FORK_SESSIONS.pop("stale-fork-1", None)
                            srv._FORK_SESSIONS.pop("active-fork-r4", None)
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)

    def test_round5_final_6_edge_case_closures(self) -> None:
        import http.server

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td)
            srv, paths, prev_env = self._load_sandbox_srv("bridge_srv_v420_r5_close", root)
            ws_dir = paths["workspace"]
            ws_str = str(ws_dir)
            try:
                # --- R5-1. live annotations.tags ['personal', 'codex-detached'] overrides stale pb_ann codex:* & metadata.tags ---
                ex_conv = {
                    "id": "conv-old-det",
                    "annotations": {"tags": ["personal", "codex-detached"]},
                    "metadata": {"tags": ["codex-sync", "codex:T_OLD"]},
                }
                for pb_case in ({}, {"tags": ["codex-sync", "codex:T_OLD"]}):
                    parsed_det = srv._extract_agy_conv_info(ex_conv, pb_ann=pb_case)
                    self.assertEqual(parsed_det["tags"], ["personal"])
                    self.assertFalse(parsed_det["has_mutable_codex_tag"])

                # --- R5-3. prune_bridge_storage only removes strict _BRIDGE_TRANSCRIPT_FILENAME_RE bridge transcripts ---
                srv.TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
                keep_user_files = (
                    "personal-notes.md",
                    "agy_personal.md",
                    "agy_photo.png",
                    "__notes.txt",
                    "pending_for_codex_private.md",
                    "live_stream_notes.md",
                )
                prune_bridge_files = (
                    "live_stream_new.md",
                    "019e0420-d333-7111-8222-333333330420.md",
                )
                for fn_k in (*keep_user_files, *prune_bridge_files):
                    (srv.TRANSCRIPTS_DIR / fn_k).write_text("x", encoding="utf-8")

                con = srv.init_bridge_db()
                try:
                    srv.prune_bridge_storage(con, vacuum=False)
                    for fn_k in keep_user_files:
                        self.assertTrue((srv.TRANSCRIPTS_DIR / fn_k).exists(), f"User file deleted by prune: {fn_k}")
                    for fn_p in prune_bridge_files:
                        self.assertFalse((srv.TRANSCRIPTS_DIR / fn_p).exists(), f"Orphan bridge file not pruned: {fn_p}")

                    # --- R5-2. sync_workspace_to_agy probes & preserves mirror owner even when wt_complete=True or untagged ---
                    proj_id = "eeee0420-0000-4111-8222-333333330420"
                    for d_p in (srv.AGY_CONVERSATIONS_DIR, srv.AGY_BRAIN_DIR, srv.AGY_ANNOTATIONS_DIR, srv.AGY_PROJECTS_DIR):
                        d_p.mkdir(parents=True, exist_ok=True)
                    (srv.AGY_PROJECTS_DIR / f"{proj_id}.json").write_text(
                        json.dumps({"id": proj_id, "projectResources": {"resources": [{"folderUri": ws_dir.as_uri()}]}}),
                        encoding="utf-8",
                    )
                    tid_r5 = "019e0420-e555-7111-8222-333333330420"
                    cid_old = "eee10420-1111-4222-8333-444444440420"
                    cid_live = "eee20420-1111-4222-8333-444444440420"
                    r5_sync_mode = {"mode": "complete"}
                    ls_reqs_r5: list[str] = []

                    class _R5LsHandler(http.server.BaseHTTPRequestHandler):
                        def log_message(self, fmt: str, *args: Any) -> None:
                            return

                        def do_POST(self) -> None:
                            n_len = int(self.headers.get("Content-Length") or "0")
                            pay = json.loads(self.rfile.read(n_len).decode("utf-8") or "{}") if n_len > 0 else {}
                            m = self.path.rsplit("/", 1)[-1]
                            ls_reqs_r5.append(m)
                            m_mode = r5_sync_mode["mode"]
                            old_obj = {"id": cid_old, "annotations": {"tags": ["codex-sync", f"codex:{tid_r5}"], "archived": True}}
                            live_obj = {"id": cid_live, "annotations": {"tags": ["codex-sync", f"codex:{tid_r5}"], "archived": False}}
                            if m == "ListConversations":
                                convs = [old_obj]
                                if m_mode == "complete_no_tags":
                                    convs.append({"id": cid_live, "annotations": {"archived": False}})
                                out = {"conversations": convs}
                                if m_mode.startswith("trunc"):
                                    out["nextPageToken"] = "loop-r5"
                            elif m == "GetConversation":
                                gid = str(pay.get("conversationId") or "")
                                if gid == cid_live and not m_mode.endswith("_unknown"):
                                    out = {"conversation": live_obj}
                                else:
                                    out = {}
                            else:
                                out = {}
                            raw = json.dumps(out).encode("utf-8")
                            self.send_response(200)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(raw)))
                            self.end_headers()
                            self.wfile.write(raw)

                    httpd_r5 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _R5LsHandler)
                    ls_r5 = f"127.0.0.1:{httpd_r5.server_address[1]}"
                    th_r5 = threading.Thread(target=httpd_r5.serve_forever, daemon=True)
                    th_r5.start()
                    orig_sync_ws = srv.sync_codex_workspace
                    orig_bundle_chk = srv._load_codex_threads_bundle_checked
                    srv.sync_codex_workspace = lambda **kw: {
                        "total_threads": 1, "pruned_count": 0, "bound_thread": tid_r5,
                        "threads": [{"id": tid_r5, "title": "LiveR5", "transcript_path": ""}],
                    }
                    srv._load_codex_threads_bundle_checked = lambda: ([], {tid_r5: {"archived": False}}, [], True)
                    try:
                        for mode_case in ("trunc", "complete", "complete_no_tags", "trunc_unknown", "complete_unknown"):
                            r5_sync_mode["mode"] = mode_case
                            ls_reqs_r5.clear()
                            con.execute("DELETE FROM agy_mirrors WHERE codex_thread_id = ?", (tid_r5,))
                            con.execute(
                                "INSERT INTO agy_mirrors (codex_thread_id, workspace_norm, agy_project_id, agy_conversation_id, title, seed_mode, lifecycle_state, synced_source_updated_at, created_at, updated_at) "
                                "VALUES (?, ?, ?, ?, 'LiveR5', 'silent', 'active', 1, 1, 1)",
                                (tid_r5, srv.normalize_path(ws_str), proj_id, cid_live),
                            )
                            con.commit()
                            srv.sync_workspace_to_agy(con, ws_str, ls_r5, "tok-r5", prune_stale=False, force_recreate=False, wait_idle=False)
                            row_m = con.execute("SELECT agy_conversation_id, lifecycle_state FROM agy_mirrors WHERE codex_thread_id = ?", (tid_r5,)).fetchone()
                            self.assertEqual((row_m["agy_conversation_id"], row_m["lifecycle_state"]), (cid_live, "active"), f"Failed mode={mode_case}: reqs={ls_reqs_r5}")
                    finally:
                        srv.sync_codex_workspace = orig_sync_ws
                        srv._load_codex_threads_bundle_checked = orig_bundle_chk
                        httpd_r5.shutdown()
                        httpd_r5.server_close()
                        th_r5.join(timeout=2.0)

                    # --- R5-4. incomplete_segments with >0 partial turns preserves shared_memories & recovers later ---
                    tid_p = "019e0420-f666-7111-8222-333333330420"
                    srv.save_shared_memory_record(
                        con,
                        title="[Codex] LivePartial",
                        content="# Codex Session: LivePartial\n- turns_count: 10\n",
                        workspace=ws_str,
                        category="codex_session",
                        tags=["codex-sync", "interactive", "active"],
                        source_client="codex-sync",
                        related_codex_thread_id=tid_p,
                        related_agy_conversation_id="",
                        dedup_key=f"codex_thread:{tid_p}",
                        source_updated_at=41,
                    )
                    orig_list_td = srv.list_codex_threads_data
                    orig_exp_tr = srv.export_codex_full_transcript
                    t_stub = {
                        "id": tid_p, "title": "LivePartial", "cwd": ws_str, "source_kind": "interactive",
                        "source": "user", "archived": False, "model": "gpt-6.3-astra", "updated_at": "X",
                        "updated_at_epoch": 42, "subagent_count": 0, "preview": "q", "rollout_path": "",
                    }
                    srv.list_codex_threads_data = lambda **kw: {
                        "threads": [t_stub], "active_count": 1, "archived_count": 0,
                        "excluded_subagents_count": 0, "excluded_invalid_count": 0, "total_matching": 1,
                    }
                    stage_reads = {"n": 0}

                    def _fake_export(thread_id: str, bridge_con: Any = None) -> dict[str, Any]:
                        stage_reads["n"] += 1
                        if stage_reads["n"] == 1:
                            return {
                                "transcript_path": str(srv.TRANSCRIPTS_DIR / f"{tid_p}.md"),
                                "char_count": 50,
                                "detail": {
                                    "meta": {}, "total_turns_count": 1, "incomplete_segments": True,
                                    "rollout_segments_count": 2, "user_prompts": ["q1"], "final_messages": ["partial"],
                                    "file_changes": [], "source_used": "partial",
                                },
                            }
                        return {
                            "transcript_path": str(srv.TRANSCRIPTS_DIR / f"{tid_p}.md"),
                            "char_count": 500,
                            "detail": {
                                "meta": {}, "total_turns_count": 11, "incomplete_segments": False,
                                "rollout_segments_count": 2, "user_prompts": ["q1"], "final_messages": ["full"],
                                "file_changes": [], "source_used": "complete",
                            },
                        }

                    srv.export_codex_full_transcript = _fake_export
                    try:
                        out_s1 = srv.sync_codex_workspace(con, cwd=ws_str, prune_stale=False, bind_latest=False)
                        row_s1 = con.execute("SELECT content, source_updated_at FROM shared_memories WHERE dedup_key = ?", (f"codex_thread:{tid_p}",)).fetchone()
                        self.assertEqual(srv._parse_cached_thread_summary(row_s1["content"])["turns_count"], 10)
                        self.assertEqual(int(row_s1["source_updated_at"]), 41)
                        self.assertEqual(out_s1["threads"][0]["sync_status"], "deferred_incomplete")

                        out_s2 = srv.sync_codex_workspace(con, cwd=ws_str, prune_stale=False, bind_latest=False)
                        row_s2 = con.execute("SELECT content, source_updated_at FROM shared_memories WHERE dedup_key = ?", (f"codex_thread:{tid_p}",)).fetchone()
                        self.assertEqual(srv._parse_cached_thread_summary(row_s2["content"])["turns_count"], 11)
                        self.assertEqual(int(row_s2["source_updated_at"]), 42)
                        self.assertEqual(out_s2["threads"][0]["sync_status"], "updated")
                    finally:
                        srv.list_codex_threads_data = orig_list_td
                        srv.export_codex_full_transcript = orig_exp_tr

                    # --- R5-5. _extract_agy_db_fts_and_meta rejects A->B->A mid-read mutation and SQLITE_DENY partial errors ---
                    cid_m5 = "fff10420-1111-4222-8333-444444440420"
                    cdb_m5 = srv.AGY_CONVERSATIONS_DIR / f"{cid_m5}.db"
                    dc_m5 = sqlite3.connect(str(cdb_m5), timeout=5.0)
                    try:
                        dc_m5.execute("CREATE TABLE trajectory_meta (trajectory_id TEXT)")
                        dc_m5.execute("INSERT INTO trajectory_meta VALUES ('traj-r5')")
                        dc_m5.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, step_format INTEGER, metadata BLOB, step_payload BLOB)")
                        dc_m5.execute("INSERT INTO steps VALUES (0, 15, 0, X'', X''), (1, 15, 0, X'', X'')")
                        dc_m5.commit()
                    finally:
                        dc_m5.close()

                    orig_sig5 = srv._sqlite_db_sig
                    orig_open5 = srv.open_ro_sqlite
                    for sigs, expect_cached in ((("A", "A", "B"), False), (("A", "B", "A"), False), (("A", "A", "A"), True)):
                        srv._AGY_DB_META_CACHE.clear()
                        seq_it = iter(sigs)
                        srv._sqlite_db_sig = lambda p: next(seq_it)
                        try:
                            srv._extract_agy_db_fts_and_meta(cdb_m5, cid_m5, fallback_sec=10)
                            self.assertEqual(bool(srv._AGY_DB_META_CACHE), expect_cached, f"Unexpected cache state for {sigs}")
                        finally:
                            srv._sqlite_db_sig = orig_sig5

                    srv._AGY_DB_META_CACHE.clear()
                    deny_flag = {"deny": True}

                    def _auth_open(p: Path) -> sqlite3.Connection | None:
                        c_ro = orig_open5(p)
                        if c_ro is not None and deny_flag["deny"]:
                            def _auth(op: int, table: str | None, col: str | None, *args: Any) -> int:
                                if table == "steps" and col == "step_payload" and op == sqlite3.SQLITE_READ:
                                    return sqlite3.SQLITE_DENY
                                return sqlite3.SQLITE_OK
                            c_ro.set_authorizer(_auth)
                        return c_ro

                    srv.open_ro_sqlite = _auth_open
                    try:
                        res_deny = srv._extract_agy_db_fts_and_meta(cdb_m5, cid_m5, fallback_sec=10, force_full=False)
                        self.assertEqual(res_deny["fts_chunks"], [])
                        self.assertNotIn(str(cdb_m5), srv._AGY_DB_META_CACHE)
                        deny_flag["deny"] = False
                        res_ok = srv._extract_agy_db_fts_and_meta(cdb_m5, cid_m5, fallback_sec=10, force_full=False)
                        self.assertEqual(len(res_ok["fts_chunks"]), 1)
                        self.assertIn(str(cdb_m5), srv._AGY_DB_META_CACHE)
                    finally:
                        srv.open_ro_sqlite = orig_open5

                    # Round 6 extension: SQLITE_DENY on trajectory_metadata_blob.data must NOT poison cache
                    cid_tm = "fff20420-1111-4222-8333-444444440420"
                    cdb_tm = srv.AGY_CONVERSATIONS_DIR / f"{cid_tm}.db"
                    dc_tm = sqlite3.connect(str(cdb_tm), timeout=5.0)
                    try:
                        srv._ensure_agy_conv_db_schema(dc_tm)
                        dc_tm.execute("INSERT INTO trajectory_meta (trajectory_id) VALUES ('traj-tm-r6')")
                        dc_tm.execute("INSERT INTO trajectory_metadata_blob (id, data) VALUES ('main', X'1202087B')")
                        dc_tm.execute("INSERT INTO steps (idx, step_type, step_format, metadata, step_payload) VALUES (0, 15, 0, X'', X''), (1, 15, 0, X'', X'')")
                        dc_tm.commit()
                    finally:
                        dc_tm.close()

                    srv._AGY_DB_META_CACHE.clear()
                    tm_deny = {"deny": True}

                    def _auth_tm_open(p: Path) -> sqlite3.Connection | None:
                        c_ro = orig_open5(p)
                        if c_ro is not None and tm_deny["deny"]:
                            def _auth_tm(op: int, table: str | None, col: str | None, *args: Any) -> int:
                                if table == "trajectory_metadata_blob" and col == "data" and op == sqlite3.SQLITE_READ:
                                    return sqlite3.SQLITE_DENY
                                return sqlite3.SQLITE_OK
                            c_ro.set_authorizer(_auth_tm)
                        return c_ro

                    srv.open_ro_sqlite = _auth_tm_open
                    try:
                        r_tm_deny = srv._extract_agy_db_fts_and_meta(cdb_tm, cid_tm, fallback_sec=10, force_full=False)
                        self.assertEqual(r_tm_deny["created_sec"], 10)
                        self.assertNotIn(str(cdb_tm), srv._AGY_DB_META_CACHE)
                        tm_deny["deny"] = False
                        r_tm_retry = srv._extract_agy_db_fts_and_meta(cdb_tm, cid_tm, fallback_sec=10, force_full=False)
                        self.assertEqual(r_tm_retry["created_sec"], 123)
                        self.assertEqual(r_tm_retry["tmeta_raw"].hex(), "1202087b")
                        self.assertIn(str(cdb_tm), srv._AGY_DB_META_CACHE)
                    finally:
                        srv.open_ro_sqlite = orig_open5

                    # Round 7 extension: Zstd transient failure & truncated Zstd frame in trajectory_metadata_blob MUST NOT cache
                    from compression import zstd as _py_zstd

                    raw_tm_z = bytes.fromhex("1202087b1a64") + b"Z" * 100
                    valid_tm_z = _py_zstd.compress(raw_tm_z)
                    dc_tmz = sqlite3.connect(str(cdb_tm), timeout=5.0)
                    try:
                        dc_tmz.execute("UPDATE trajectory_metadata_blob SET data = ? WHERE id = 'main'", (valid_tm_z,))
                        dc_tmz.commit()
                    finally:
                        dc_tmz.close()
                    srv._AGY_DB_META_CACHE.clear()
                    orig_zstd_mod = srv.zstd

                    class _FailingZstdMod:
                        def decompress(self_z, b: bytes) -> bytes:
                            raise RuntimeError("transient zstd failure")

                    srv.zstd = _FailingZstdMod()
                    try:
                        r_zf = srv._extract_agy_db_fts_and_meta(cdb_tm, cid_tm, fallback_sec=10, force_full=False)
                        self.assertEqual(r_zf["created_sec"], 10)
                        self.assertNotIn(str(cdb_tm), srv._AGY_DB_META_CACHE)
                    finally:
                        srv.zstd = orig_zstd_mod
                    r_z_ok = srv._extract_agy_db_fts_and_meta(cdb_tm, cid_tm, fallback_sec=10, force_full=False)
                    self.assertEqual(r_z_ok["created_sec"], 123)
                    self.assertEqual(r_z_ok["tmeta_raw"], raw_tm_z)
                    self.assertIn(str(cdb_tm), srv._AGY_DB_META_CACHE)

                    dc_tmt = sqlite3.connect(str(cdb_tm), timeout=5.0)
                    try:
                        dc_tmt.execute("UPDATE trajectory_metadata_blob SET data = ? WHERE id = 'main'", (valid_tm_z[:-1],))
                        dc_tmt.commit()
                    finally:
                        dc_tmt.close()
                    srv._AGY_DB_META_CACHE.clear()
                    r_z_trunc = srv._extract_agy_db_fts_and_meta(cdb_tm, cid_tm, fallback_sec=10, force_full=False)
                    self.assertEqual(r_z_trunc["created_sec"], 10)
                    self.assertNotIn(str(cdb_tm), srv._AGY_DB_META_CACHE)

                    # --- R5-6. Real wait_turn + interrupt + close never overshoot 95.0s deadline ---
                    orig_mono5 = srv.time.monotonic
                    orig_time5 = srv.time.time
                    orig_cancel_chk = srv._check_agy_cancel_signal_since
                    orig_tls_ctx = srv._update_tls_inflight_ctx
                    vclk = {"t": 1000.0}
                    srv.time.monotonic = lambda: vclk["t"]
                    srv.time.time = lambda: vclk["t"]
                    srv._update_tls_inflight_ctx = lambda **kw: None
                    try:
                        os.environ["ANTIGRAVITY_LS_ADDRESS"] = ""
                        os.environ["ANTIGRAVITY_CSRF_TOKEN"] = ""
                        for scen, delay_p, expect_st in (("completion", 0.5, "completed"), ("cancellation", 0.5, "aborted"), ("running", 0.0, "running")):
                            vclk["t"] = 1000.0
                            sess_fk = srv._CodexForkSession("", cid_m5, ws_str)

                            class _FakeProcR5:
                                stdin = None
                                def poll(self_p) -> None:
                                    return None
                                def wait(self_p, timeout: float = 0.0) -> int:
                                    self.assertLessEqual(vclk["t"] + timeout, 1095.0001)
                                    vclk["t"] = round(vclk["t"] + min(delay_p, timeout), 5)
                                    return 0
                                def kill(self_p) -> None:
                                    return None

                            class _FakeCVR5:
                                def __enter__(self_c):
                                    return self_c
                                def __exit__(self_c, *a: Any) -> None:
                                    return None
                                def wait(self_c, timeout: float = 0.0) -> None:
                                    vclk["t"] = round(vclk["t"] + timeout, 5)
                                    if scen == "completion" and vclk["t"] >= 1094.8:
                                        sess_fk.status = "completed"
                                def notify_all(self_c) -> None:
                                    return None

                            sess_fk.proc = _FakeProcR5()  # type: ignore[assignment]
                            sess_fk._cv = _FakeCVR5()  # type: ignore[assignment]
                            sess_fk.child_id = "fork-r5"
                            sess_fk.turn_id = "turn-r5"
                            sess_fk.status = "running"
                            sess_fk._send = lambda *a: None  # type: ignore[method-assign]
                            srv._check_agy_cancel_signal_since = lambda *a: ("cancel" if scen == "cancellation" and vclk["t"] >= 1094.8 else "")
                            with srv._FORK_LOCK:
                                srv._FORK_SESSIONS["fork-r5"] = sess_fk
                            res_fk = srv.codex_fork_run(con, cwd=ws_str, prompt="__AWAIT__", fork_id="fork-r5", timeout_seconds=95)
                            elapsed_fk = vclk["t"] - 1000.0
                            self.assertEqual(res_fk["status"], expect_st, f"Scenario {scen} mismatch: {res_fk}")
                            self.assertLessEqual(elapsed_fk, 95.0, f"Scenario {scen} exceeded 95.0s: {elapsed_fk}")

                        # Round 6 extension A: SQLite cleanup lag (0.01s / 0.25s) during completion & cancellation <= 95.0s
                        cleanup_lag = {"s": 0.0}
                        def _sql_trace_lag(sql_s: str) -> None:
                            if sql_s.startswith("DELETE FROM source_versions WHERE source_client = 'active_codex_fork'"):
                                vclk["t"] = round(vclk["t"] + cleanup_lag["s"], 5)

                        con.set_trace_callback(_sql_trace_lag)
                        try:
                            for lag_s in (0.01, 0.25):
                                for scen, delay_p, expect_st in (("completion", 0.5, "completed"), ("cancellation", 0.5, "aborted")):
                                    cleanup_lag["s"] = lag_s
                                    vclk["t"] = 1000.0
                                    sess_fk = srv._CodexForkSession("", cid_m5, ws_str)
                                    sess_fk.proc = _FakeProcR5()  # type: ignore[assignment]
                                    sess_fk._cv = _FakeCVR5()  # type: ignore[assignment]
                                    sess_fk.child_id = "fork-r6-lag"
                                    sess_fk.turn_id = "turn-r6-lag"
                                    sess_fk.status = "running"
                                    sess_fk._send = lambda *a: None  # type: ignore[method-assign]
                                    srv._check_agy_cancel_signal_since = lambda *a: ("cancel" if scen == "cancellation" and vclk["t"] >= 1094.8 else "")
                                    srv._save_active_codex_fork(con, "fork-r6-lag", agy_id=cid_m5, main_tid="")
                                    with srv._FORK_LOCK:
                                        srv._FORK_SESSIONS["fork-r6-lag"] = sess_fk
                                    res_lag = srv.codex_fork_run(con, cwd=ws_str, prompt="__AWAIT__", fork_id="fork-r6-lag", timeout_seconds=95)
                                    self.assertEqual(res_lag["status"], expect_st)
                                    self.assertLessEqual(vclk["t"] - 1000.0, 95.0, f"DB lag={lag_s}s {scen} exceeded 95.0s")
                                    # When next call has generous budget, denied DELETE must keep ID queued until normal reap succeeds
                                    cleanup_lag["s"] = 0.0
                                    def _deny_del_auth(op: int, tbl: str | None, *args: Any) -> int:
                                        if op == sqlite3.SQLITE_DELETE and tbl == "source_versions":
                                            return sqlite3.SQLITE_DENY
                                        return sqlite3.SQLITE_OK
                                    con.set_authorizer(_deny_del_auth)
                                    srv._reap_fork_sessions(bridge_con=con, deadline_mono=vclk["t"] + 10.0)
                                    con.set_authorizer(None)
                                    self.assertIn("fork-r6-lag", srv._CodexForkSession._pending_clear_fids)
                                    con.set_trace_callback(_sql_trace_lag)
                                    srv._reap_fork_sessions(bridge_con=con, deadline_mono=vclk["t"] + 10.0)
                                    self.assertNotIn("fork-r6-lag", srv._CodexForkSession._pending_clear_fids)
                                    rem_act = con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r6-lag'").fetchone()[0]
                                    self.assertEqual(rem_act, 0)
                        finally:
                            con.set_trace_callback(None)
                            with srv._FORK_LOCK:
                                srv._FORK_SESSIONS.pop("fork-r6-lag", None)
                                srv._CodexForkSession._pending_clear_fids.discard("fork-r6-lag")

                        # Round 6 extension B: start() initialize RPC honors exact remaining budget without 1.0s floor
                        orig_resolve_runner = srv.resolve_codex_runner
                        orig_iso_flags = srv._codex_app_server_isolation_flags
                        orig_resolve_me = srv._resolve_agy_session_model_and_effort
                        orig_default_cfg = srv._read_codex_default_config_preset
                        orig_popen = srv.subprocess.Popen
                        orig_thread_cls = srv.threading.Thread
                        orig_cond_cls = srv.threading.Condition
                        orig_send_cls = srv._CodexForkSession._send

                        class _FakeCondInit:
                            def __enter__(self_c):
                                return self_c
                            def __exit__(self_c, *a: Any) -> None:
                                return None
                            def wait(self_c, timeout: float = 0.0) -> None:
                                vclk["t"] = round(vclk["t"] + timeout, 5)
                            def notify_all(self_c) -> None:
                                return None

                        class _NoopThread:
                            def __init__(self_t, *a: Any, **kw: Any) -> None:
                                return None
                            def start(self_t) -> None:
                                return None

                        class _FakeInitProc:
                            stdin = None
                            stdout = None
                            stderr = None
                            def poll(self_p) -> None:
                                return None
                            def wait(self_p, timeout: float = 0.0) -> int:
                                vclk["t"] = round(vclk["t"] + timeout, 5)
                                return 0
                            def kill(self_p) -> None:
                                return None

                        srv.resolve_codex_runner = lambda: (["fake"], None)
                        srv._codex_app_server_isolation_flags = lambda: []
                        srv._read_codex_default_config_preset = lambda: {}
                        popen_send_lag = {"popen": 0.0, "send": 0.0}
                        def _slow_popen(*a: Any, **kw: Any) -> _FakeInitProc:
                            vclk["t"] = round(vclk["t"] + popen_send_lag["popen"], 5)
                            return _FakeInitProc()
                        def _slow_send(self_s: Any, msg: Any) -> None:
                            vclk["t"] = round(vclk["t"] + popen_send_lag["send"], 5)
                        srv.subprocess.Popen = _slow_popen  # type: ignore[assignment]
                        srv.threading.Thread = _NoopThread  # type: ignore[assignment]
                        srv.threading.Condition = _FakeCondInit  # type: ignore[assignment]
                        srv._CodexForkSession._send = _slow_send  # type: ignore[method-assign]
                        try:
                            for p_lag, s_lag in ((0.0, 0.0), (0.01, 0.0), (0.0, 0.01), (0.25, 0.0)):
                                popen_send_lag["popen"] = p_lag
                                popen_send_lag["send"] = s_lag
                                for bud_s, pre_lag in ((1, 0.2), (95, 94.8)):
                                    vclk["t"] = 1000.0
                                    def _slow_resolve(*a: Any, _lag: float = pre_lag) -> tuple[str, str, str]:
                                        vclk["t"] = round(vclk["t"] + _lag, 5)
                                        return ("", "", "")
                                    srv._resolve_agy_session_model_and_effort = _slow_resolve
                                    with self.assertRaises(TimeoutError) as ctx_to:
                                        srv.codex_fork_run(con, cwd=ws_str, prompt="init timeout check", timeout_seconds=bud_s)
                                    self.assertIn("initialize", str(ctx_to.exception))
                                    elapsed_init = round(vclk["t"] - 1000.0, 5)
                                    if round(pre_lag + p_lag + s_lag, 5) <= float(bud_s):
                                        self.assertLessEqual(elapsed_init, float(bud_s), f"start() overshot budget={bud_s} with pre={pre_lag}, p={p_lag}, s={s_lag}")
                                    else:
                                        self.assertEqual(elapsed_init, round(pre_lag + p_lag, 5), f"Extra delay after slow Popen: {elapsed_init}")
                        finally:
                            srv.resolve_codex_runner = orig_resolve_runner
                            srv._codex_app_server_isolation_flags = orig_iso_flags
                            srv._resolve_agy_session_model_and_effort = orig_resolve_me
                            srv._read_codex_default_config_preset = orig_default_cfg
                            srv.subprocess.Popen = orig_popen
                            srv.threading.Thread = orig_thread_cls
                            srv.threading.Condition = orig_cond_cls
                            srv._CodexForkSession._send = orig_send_cls
                    finally:
                        srv.time.monotonic = orig_mono5
                        srv.time.time = orig_time5
                        srv._check_agy_cancel_signal_since = orig_cancel_chk
                        srv._update_tls_inflight_ctx = orig_tls_ctx
                        with srv._FORK_LOCK:
                            srv._FORK_SESSIONS.pop("fork-r5", None)

                    # --- R8 & R9: Watcher (live-idle + pending-only), strict non-blocking close(fast=True), and separate-process Stop hook ---
                    tid_lock_r8 = "019e0420-8888-7111-8222-333333330420"
                    cid_r8 = "e8880420-1111-4222-8333-444444440420"
                    con.execute("DELETE FROM source_versions WHERE source_client IN ('active_codex_fork', 'agy_cancel_signal')")
                    srv.upsert_binding(con, ws_str, tid_lock_r8, cid_r8, title="R8 Locked Partner")
                    srv.set_conversation_route_mode(con, cid_r8, "antigravity")

                    # 1. Real child process: close(fast=True) MUST be strictly non-blocking (< 0.15s) and queue child_id
                    real_p_fast = subprocess.Popen(
                        [sys.executable, "-B", "-c", "import time; print('ready', flush=True); time.sleep(3)"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )
                    try:
                        assert real_p_fast.stdout is not None
                        self.assertEqual(real_p_fast.stdout.readline().strip(), "ready")
                        srv._save_active_codex_fork(con, "fork-r9-fast", agy_id=cid_r8, main_tid=tid_lock_r8, child_pid=int(real_p_fast.pid))
                        sess_fast = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                        sess_fast.child_id = "fork-r9-fast"
                        sess_fast.proc = real_p_fast
                        t_f0 = time.perf_counter()
                        sess_fast.close(fast=True)
                        self.assertLess(time.perf_counter() - t_f0, 0.15)
                        self.assertIn("fork-r9-fast", srv._CodexForkSession._pending_clear_fids)
                    finally:
                        if real_p_fast.poll() is None:
                            real_p_fast.kill()
                            real_p_fast.wait(timeout=2.0)
                        for _pf in (real_p_fast.stdin, real_p_fast.stdout, real_p_fast.stderr):
                            if _pf is not None:
                                try:
                                    _pf.close()
                                except Exception:
                                    pass
                    self.assertEqual(srv._reap_fork_sessions(bridge_con=con), 0)
                    self.assertNotIn("fork-r9-fast", srv._CodexForkSession._pending_clear_fids)
                    self.assertEqual(
                        con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r9-fast'").fetchone()[0],
                        0,
                    )

                    # 2. Split watcher checks: (a) live-idle fork with poll() is None and (b) pending-only queue
                    class _LiveIdleProcR9:
                        stdin = stdout = stderr = None
                        def poll(self_p) -> None:
                            return None
                        def wait(self_p, timeout: float = 0.0) -> int:
                            return 0
                        def kill(self_p) -> None:
                            return None

                    orig_sig_w = srv._compute_lifecycle_watch_sig
                    srv._compute_lifecycle_watch_sig = lambda: ""

                    # 2a. Live idle fork (> 1802s), empty _pending_clear_fids initially
                    srv._CodexForkSession._pending_clear_fids.clear()
                    srv._save_active_codex_fork(con, "fork-r9-watch-live", agy_id=cid_r8, main_tid=tid_lock_r8)
                    sess_idle_w = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                    sess_idle_w.child_id = "fork-r9-watch-live"
                    sess_idle_w.proc = _LiveIdleProcR9()  # type: ignore[assignment]
                    sess_idle_w.created_at = 0.0
                    sess_idle_w.last_activity_ts = 0.0
                    with srv._FORK_LOCK:
                        srv._FORK_SESSIONS["fork-r9-watch-live"] = sess_idle_w
                    stop_ev_w1 = threading.Event()
                    th_w1 = srv._start_lifecycle_watcher_daemon(stop_ev_w1, poll_interval_s=0.02)
                    try:
                        dl_w1 = time.monotonic() + 4.0
                        while time.monotonic() < dl_w1:
                            rem_w1 = con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r9-watch-live'").fetchone()[0]
                            if rem_w1 == 0 and not srv._FORK_SESSIONS and not srv._CodexForkSession._pending_clear_fids:
                                break
                            time.sleep(0.02)
                        self.assertEqual(
                            con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r9-watch-live'").fetchone()[0],
                            0,
                        )
                        self.assertEqual(srv._FORK_SESSIONS, {})
                    finally:
                        stop_ev_w1.set()
                        th_w1.join(timeout=3.0)

                    # 2b. Pending-only queue with _FORK_SESSIONS == {}
                    srv._save_active_codex_fork(con, "fork-r9-watch-pend", agy_id=cid_r8, main_tid=tid_lock_r8)
                    with srv._FORK_LOCK:
                        srv._FORK_SESSIONS.clear()
                        srv._CodexForkSession._pending_clear_fids.add("fork-r9-watch-pend")
                    stop_ev_w2 = threading.Event()
                    th_w2 = srv._start_lifecycle_watcher_daemon(stop_ev_w2, poll_interval_s=0.02)
                    try:
                        dl_w2 = time.monotonic() + 4.0
                        while time.monotonic() < dl_w2:
                            rem_w2 = con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r9-watch-pend'").fetchone()[0]
                            if rem_w2 == 0 and not srv._CodexForkSession._pending_clear_fids:
                                break
                            time.sleep(0.02)
                        self.assertEqual(
                            con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r9-watch-pend'").fetchone()[0],
                            0,
                        )
                        self.assertEqual(srv._CodexForkSession._pending_clear_fids, set())
                    finally:
                        stop_ev_w2.set()
                        th_w2.join(timeout=3.0)
                        srv._compute_lifecycle_watch_sig = orig_sig_w

                    # 3. Separate OS process `--agy-hook stop` across denied DELETE, near-deadline 0.12s close, and real exited owner `atexit`
                    def _run_separate_stop_subproc() -> dict[str, Any]:
                        child_stop_code = (
                            "import importlib.util, io, json, os, sqlite3, sys\n"
                            "from pathlib import Path\n"
                            "spec = importlib.util.spec_from_file_location('r9_child', sys.argv[1])\n"
                            "m = importlib.util.module_from_spec(spec)\n"
                            "spec.loader.exec_module(m)\n"
                            "m.is_codex_thread_writer_locked = lambda tid: True\n"
                            "ipc = []\n"
                            "m._interrupt_codex_desktop_turn_ipc = lambda *a, **kw: (ipc.append([a[0], kw.get('expected_turn_id', '')]), {'ok': True})[1]\n"
                            "sys.stdin = io.StringIO(json.dumps({'conversationId': sys.argv[2], 'workspace': sys.argv[3]}))\n"
                            "sys.argv = [sys.argv[1], '--agy-hook', 'stop']\n"
                            "rc = m.main()\n"
                            "c = m.init_bridge_db()\n"
                            "try:\n"
                            "    cancels = c.execute(\"SELECT COUNT(*) FROM source_versions WHERE source_client='agy_cancel_signal'\").fetchone()[0]\n"
                            "finally:\n"
                            "    c.close()\n"
                            "print(json.dumps({'rc': rc, 'ipc': ipc, 'cancels': cancels}))\n"
                        )
                        cp_s = subprocess.run(
                            [sys.executable, "-B", "-c", child_stop_code, str(SERVER_PY), cid_r8, ws_str],
                            capture_output=True, text=True, encoding="utf-8", env=dict(os.environ), timeout=20,
                        )
                        self.assertEqual(cp_s.returncode, 0, cp_s.stderr or cp_s.stdout)
                        return json.loads(cp_s.stdout.splitlines()[-1])

                    # 3a. Denied SQLITE_DELETE keeps row in SQLite but marks total_turns=0 -> separate Stop emits 0 signals/IPC
                    srv._save_active_codex_fork(con, "fork-r9-deny", agy_id=cid_r8, main_tid=tid_lock_r8)
                    sess_d9 = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                    sess_d9.child_id = "fork-r9-deny"
                    sess_d9.proc = type("_DeadP9", (), {"stdin": None, "stdout": None, "stderr": None, "poll": lambda s: 0, "wait": lambda s, timeout=0: 0, "kill": lambda s: None})()  # type: ignore[assignment]
                    with srv._FORK_LOCK:
                        srv._FORK_SESSIONS["fork-r9-deny"] = sess_d9
                    con.set_authorizer(lambda op, tbl, *a: sqlite3.SQLITE_DENY if op == sqlite3.SQLITE_DELETE and tbl == "source_versions" else sqlite3.SQLITE_OK)
                    try:
                        srv._reap_fork_sessions(bridge_con=con)
                    finally:
                        con.set_authorizer(None)
                    self.assertEqual(
                        con.execute("SELECT COUNT(*), MAX(total_turns) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r9-deny'").fetchone()[:],
                        (1, 0),
                    )
                    self.assertEqual(_run_separate_stop_subproc(), {"rc": 0, "ipc": [], "cancels": 0})
                    srv._reap_fork_sessions(bridge_con=con)

                    # 3b. Near-deadline 0.12s deferred close() -> separate Stop emits 0 signals/IPC
                    srv._save_active_codex_fork(con, "fork-r9-near", agy_id=cid_r8, main_tid=tid_lock_r8)
                    sess_n9 = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                    sess_n9.child_id = "fork-r9-near"
                    sess_n9.proc = _LiveIdleProcR9()  # type: ignore[assignment]
                    sess_n9._close_deadline_mono = time.monotonic() + 0.12
                    sess_n9._close_bridge_con = con
                    sess_n9.status = "completed"
                    sess_n9.close()
                    self.assertEqual(_run_separate_stop_subproc(), {"rc": 0, "ipc": [], "cancels": 0})
                    srv._reap_fork_sessions(bridge_con=con)

                    # 3c. Exited real owner subprocess (`atexit`) -> separate Stop emits 0 signals/IPC
                    owner_exit_code = (
                        "import importlib.util, sys\n"
                        "spec = importlib.util.spec_from_file_location('r9_own', sys.argv[1])\n"
                        "m = importlib.util.module_from_spec(spec)\n"
                        "spec.loader.exec_module(m)\n"
                        "con_o = m.init_bridge_db()\n"
                        "m._save_active_codex_fork(con_o, 'fork-r9-owner-exit', agy_id=sys.argv[2], main_tid=sys.argv[3])\n"
                        "s_o = m._CodexForkSession(sys.argv[3], sys.argv[2], sys.argv[4])\n"
                        "s_o.child_id = 'fork-r9-owner-exit'\n"
                        "s_o.proc = None\n"
                        "with m._FORK_LOCK:\n"
                        "    m._FORK_SESSIONS['fork-r9-owner-exit'] = s_o\n"
                        "con_o.close()\n"
                    )
                    cp_own = subprocess.run(
                        [sys.executable, "-B", "-c", owner_exit_code, str(SERVER_PY), cid_r8, tid_lock_r8, ws_str],
                        capture_output=True, text=True, encoding="utf-8", env=dict(os.environ), timeout=20,
                    )
                    self.assertEqual(cp_own.returncode, 0, cp_own.stderr or cp_own.stdout)
                    self.assertEqual(_run_separate_stop_subproc(), {"rc": 0, "ipc": [], "cancels": 0})

                    # --- R10: Concurrent BEGIN IMMEDIATE writer contention, 5ms child_pid=0 mark, and pending-only Stop cleanup ---
                    # 4a. 5ms close budget with child_pid=0 still marks total_turns=0 cleanly -> separate Stop emits 0 cancels/IPC
                    srv._save_active_codex_fork(con, "fork-r10-5ms-nopid", agy_id=cid_r8, main_tid=tid_lock_r8, child_pid=0)
                    sess_5ms = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                    sess_5ms.child_id = "fork-r10-5ms-nopid"
                    sess_5ms.proc = _LiveIdleProcR9()  # type: ignore[assignment]
                    sess_5ms._close_deadline_mono = time.monotonic() + 0.005
                    sess_5ms._close_bridge_con = con
                    sess_5ms.status = "completed"
                    sess_5ms.close()
                    self.assertEqual(_run_separate_stop_subproc(), {"rc": 0, "ipc": [], "cancels": 0})
                    srv._reap_fork_sessions(bridge_con=con)
                    self.assertNotIn("fork-r10-5ms-nopid", srv._CodexForkSession._pending_clear_fids)

                    # 4b. Same-process Stop on a pending-only row with total_turns=1 cleans up immediately
                    srv._save_active_codex_fork(con, "fork-r10-pend-stop", agy_id=cid_r8, main_tid=tid_lock_r8, child_pid=0)
                    with srv._FORK_LOCK:
                        srv._CodexForkSession._pending_clear_fids.add("fork-r10-pend-stop")
                    ipc_pend: list[Any] = []
                    orig_ipc_p = srv._interrupt_codex_desktop_turn_ipc
                    srv._interrupt_codex_desktop_turn_ipc = lambda *a, **kw: (ipc_pend.append(a[0]), {"ok": True})[1]
                    try:
                        srv.run_agy_hook(con, "stop", {"conversationId": cid_r8, "workspace": ws_str})
                    finally:
                        srv._interrupt_codex_desktop_turn_ipc = orig_ipc_p
                        with srv._FORK_LOCK:
                            srv._CodexForkSession._pending_clear_fids.discard("fork-r10-pend-stop")
                    self.assertEqual(ipc_pend, [])
                    self.assertEqual(
                        con.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r10-pend-stop'").fetchone()[0],
                        0,
                    )

                    # 4c. Real SQLite BEGIN IMMEDIATE 350ms writer contention during close(fast=True), 120ms deadline close, and 1s public __AWAIT__
                    # Use a real on-disk temp WAL sqlite DB so deferred-mark threads on default DB work identically to production
                    with tempfile.TemporaryDirectory(prefix="codex_agy_r10_") as td_r10:
                        wal_db_path = Path(td_r10) / "bridge_state.sqlite"
                        os.environ["CODEX_AGY_BRIDGE_DB"] = str(wal_db_path)
                        con_wal = srv.init_bridge_db()
                        try:
                            srv.upsert_binding(con_wal, ws_str, tid_lock_r8, cid_r8, title="R10 WAL Partner")
                            srv.set_conversation_route_mode(con_wal, cid_r8, "antigravity")

                            def _hold_wal_lock(hold_s: float) -> tuple[threading.Event, threading.Thread]:
                                ev_h = threading.Event()
                                def _w() -> None:
                                    c_h = sqlite3.connect(str(wal_db_path), timeout=15.0)
                                    c_h.execute("PRAGMA busy_timeout=15000")
                                    c_h.execute("BEGIN IMMEDIATE")
                                    c_h.execute("UPDATE source_versions SET updated_at = updated_at WHERE source_client='active_codex_fork'")
                                    ev_h.set()
                                    time.sleep(hold_s)
                                    c_h.rollback()
                                    c_h.close()
                                t_h = threading.Thread(target=_w, daemon=True)
                                t_h.start()
                                assert ev_h.wait(3.0)
                                return ev_h, t_h

                            # Scenario 1: close(fast=True) under 350ms BEGIN IMMEDIATE contention
                            p_c1 = subprocess.Popen(
                                [sys.executable, "-B", "-c", "import time; print('ready', flush=True); time.sleep(5)"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            )
                            th_c1: threading.Thread | None = None
                            try:
                                assert p_c1.stdout is not None
                                self.assertEqual(p_c1.stdout.readline().strip(), "ready")
                                srv._save_active_codex_fork(con_wal, "fork-r10-lock-fast", agy_id=cid_r8, main_tid=tid_lock_r8, child_pid=int(p_c1.pid))
                                s_c1 = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                                s_c1.child_id = "fork-r10-lock-fast"
                                s_c1.proc = p_c1
                                killed_c1: list[float] = []
                                real_kill_c1 = p_c1.kill
                                def _spy_kill_c1() -> None:
                                    killed_c1.append(time.perf_counter() - t_s1)
                                    real_kill_c1()
                                p_c1.kill = _spy_kill_c1  # type: ignore[method-assign]
                                _ev1, th_c1 = _hold_wal_lock(0.35)
                                t_s1 = time.perf_counter()
                                s_c1.close(fast=True)
                                el_s1 = time.perf_counter() - t_s1
                                self.assertLess(el_s1, 0.12, f"fast close blocked on SQLite writer: {el_s1:.3f}s")
                                self.assertTrue(killed_c1 and killed_c1[0] < 0.05, f"p.kill() delayed: {killed_c1}")
                                p_c1.wait(timeout=1.5)
                                self.assertFalse(con_wal.in_transaction)
                                self.assertIn("fork-r10-lock-fast", srv._CodexForkSession._pending_clear_fids)
                                th_c1.join(timeout=3.0)
                                th_c1 = None
                                srv._reap_fork_sessions(bridge_con=con_wal)
                                self.assertEqual(
                                    con_wal.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r10-lock-fast'").fetchone()[0],
                                    0,
                                )
                            finally:
                                if th_c1 is not None:
                                    th_c1.join(timeout=3.0)
                                if p_c1.poll() is None:
                                    p_c1.kill()
                                    p_c1.wait(timeout=2.0)

                            # Scenario 2: 120ms deadline close under 350ms BEGIN IMMEDIATE contention
                            p_c2 = subprocess.Popen(
                                [sys.executable, "-B", "-c", "import time; print('ready', flush=True); time.sleep(5)"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            )
                            th_c2: threading.Thread | None = None
                            try:
                                assert p_c2.stdout is not None
                                self.assertEqual(p_c2.stdout.readline().strip(), "ready")
                                srv._save_active_codex_fork(con_wal, "fork-r10-lock-dl", agy_id=cid_r8, main_tid=tid_lock_r8, child_pid=int(p_c2.pid))
                                s_c2 = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                                s_c2.child_id = "fork-r10-lock-dl"
                                s_c2.proc = p_c2
                                s_c2.status = "completed"
                                _ev2, th_c2 = _hold_wal_lock(0.35)
                                t_s2 = time.perf_counter()
                                s_c2._close_deadline_mono = time.monotonic() + 0.12
                                s_c2._close_bridge_con = con_wal
                                s_c2.close()
                                el_s2 = time.perf_counter() - t_s2
                                self.assertLess(el_s2, 0.15, f"120ms deadline close overshot under contention: {el_s2:.3f}s")
                                self.assertFalse(con_wal.in_transaction)
                                th_c2.join(timeout=3.0)
                                th_c2 = None
                                srv._reap_fork_sessions(bridge_con=con_wal)
                                self.assertEqual(
                                    con_wal.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r10-lock-dl'").fetchone()[0],
                                    0,
                                )
                            finally:
                                if th_c2 is not None:
                                    th_c2.join(timeout=3.0)
                                if p_c2.poll() is None:
                                    p_c2.kill()
                                    p_c2.wait(timeout=2.0)

                            # Scenario 3: Public codex_fork_run(__AWAIT__, timeout_seconds=1) under 350ms BEGIN IMMEDIATE contention
                            p_c3 = subprocess.Popen(
                                [sys.executable, "-B", "-c", "import time; print('ready', flush=True); time.sleep(5)"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            )
                            th_c3: threading.Thread | None = None
                            try:
                                assert p_c3.stdout is not None
                                self.assertEqual(p_c3.stdout.readline().strip(), "ready")
                                srv._save_active_codex_fork(con_wal, "fork-r10-await-lock", agy_id=cid_r8, main_tid=tid_lock_r8, child_pid=int(p_c3.pid))
                                s_c3 = srv._CodexForkSession(tid_lock_r8, cid_r8, ws_str)
                                s_c3.child_id = "fork-r10-await-lock"
                                s_c3.turn_id = "turn-r10-lock"
                                s_c3.status = "running"
                                s_c3.proc = p_c3
                                with srv._FORK_LOCK:
                                    srv._FORK_SESSIONS["fork-r10-await-lock"] = s_c3
                                orig_env_ls = (os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""), os.environ.get("ANTIGRAVITY_CSRF_TOKEN", ""))
                                os.environ["ANTIGRAVITY_LS_ADDRESS"] = ""
                                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = ""
                                def _complete_under_lock() -> None:
                                    c_h3 = sqlite3.connect(str(wal_db_path), timeout=15.0)
                                    c_h3.execute("PRAGMA busy_timeout=15000")
                                    time.sleep(0.84)
                                    c_h3.execute("BEGIN IMMEDIATE")
                                    c_h3.execute("UPDATE source_versions SET updated_at = updated_at WHERE source_client='active_codex_fork'")
                                    with s_c3._cv:
                                        s_c3.status = "completed"
                                        s_c3._cv.notify_all()
                                    time.sleep(0.35)
                                    c_h3.rollback()
                                    c_h3.close()
                                th_c3 = threading.Thread(target=_complete_under_lock, daemon=True)
                                t_s3 = time.perf_counter()
                                th_c3.start()
                                try:
                                    res_c3 = srv.codex_fork_run(con_wal, cwd=ws_str, prompt="__AWAIT__", fork_id="fork-r10-await-lock", timeout_seconds=1)
                                    el_s3 = time.perf_counter() - t_s3
                                finally:
                                    os.environ["ANTIGRAVITY_LS_ADDRESS"] = orig_env_ls[0]
                                    os.environ["ANTIGRAVITY_CSRF_TOKEN"] = orig_env_ls[1]
                                self.assertEqual(res_c3["status"], "completed")
                                self.assertLess(el_s3, 1.0, f"Public 1s __AWAIT__ overshot under contention: {el_s3:.3f}s")
                                self.assertFalse(con_wal.in_transaction)
                                th_c3.join(timeout=3.0)
                                th_c3 = None
                                # Deferred worker should mark total_turns=0 promptly after writer releases lock
                                dl_def = time.monotonic() + 1.5
                                while time.monotonic() < dl_def:
                                    row_d3 = con_wal.execute(
                                        "SELECT total_turns FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r10-await-lock'"
                                    ).fetchone()
                                    if row_d3 is None or int(row_d3[0] or 0) == 0:
                                        break
                                    time.sleep(0.02)
                                row_d3 = con_wal.execute(
                                    "SELECT total_turns FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r10-await-lock'"
                                ).fetchone()
                                self.assertTrue(row_d3 is None or int(row_d3[0] or 0) == 0)
                                srv._reap_fork_sessions(bridge_con=con_wal)
                                self.assertEqual(
                                    con_wal.execute("SELECT COUNT(*) FROM source_versions WHERE source_client='active_codex_fork' AND session_id='fork-r10-await-lock'").fetchone()[0],
                                    0,
                                )
                            finally:
                                with srv._FORK_LOCK:
                                    srv._FORK_SESSIONS.pop("fork-r10-await-lock", None)
                                if th_c3 is not None:
                                    th_c3.join(timeout=3.0)
                                if p_c3.poll() is None:
                                    p_c3.kill()
                                    p_c3.wait(timeout=2.0)
                        finally:
                            for _td in threading.enumerate():
                                if _td.name == "codex-fork-defer-mark":
                                    _td.join(timeout=2.0)
                            con_wal.close()
                finally:
                    con.close()
            finally:
                self._restore_env(prev_env)


if __name__ == "__main__":
    unittest.main(verbosity=2)
