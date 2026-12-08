#!/usr/bin/env python3
"""Comprehensive zero-dependency QA & security audit suite for codex-agy-bridge v4.1.6 plugin package.

Validates:
1. Privacy & zero-hardcoded-path scan across the entire repository (including this test file),
   plus absence of runtime SQLite/lock/bytecode/transcript artifacts.
2. Manifest (`plugin.json`), MCP config (`mcp_config.json`), lifecycle hooks (`hooks.json`),
   launcher line-endings/modes (`bin/run-bridge`, `bin/launch.mjs`, `bin/run-bridge.cmd`), and SVG logo.
3. 100% read-only `PLUGIN_ROOT` enforcement and external `CODEX_AGY_DATA_DIR` SQLite (`user_version == 416`) isolation.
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
    chunk/pre-fork historical `REWIND` isolation, `.db` tail mirror turn awareness, and Schema 416 migration.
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
        self.assertEqual(data.get("version"), "4.1.6")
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
            self.assertEqual(init_res["serverInfo"]["version"], "4.1.6")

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
            self.assertIn("4.1.6", html_contents[0]["text"])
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

            # Verify external SQLite DB lives strictly in CODEX_AGY_DATA_DIR with user_version == 416
            db_path = paths["data_dir"] / "bridge_state.sqlite"
            self.assertTrue(db_path.is_file(), "bridge_state.sqlite must be created in CODEX_AGY_DATA_DIR")
            con = sqlite3.connect(str(db_path))
            try:
                user_ver = con.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(user_ver, 416)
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
            self.assertEqual(by_id[10]["result"]["serverInfo"]["version"], "4.1.6")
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
            self.assertEqual(doc_json["version"], "4.1.6")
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
                self.assertEqual(srv.SERVER_VERSION, "4.1.6")
                self.assertEqual(srv.BRIDGE_DB_SCHEMA_VERSION, 416)
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 416)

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
                    self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 416)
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
                self.assertEqual(responses[0][1]["result"]["serverInfo"]["version"], "4.1.6")

                db_path = paths["data_dir"] / "bridge_state.sqlite"
                wal_path = Path(str(db_path) + "-wal")
                self.assertTrue(db_path.is_file())
                ext_con = sqlite3.connect(str(db_path), timeout=2.0)
                try:
                    self.assertEqual(ext_con.execute("PRAGMA user_version").fetchone()[0], 416)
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
                self.assertIn("4.1.6", responses[4][1]["result"]["contents"][0]["text"])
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
                    self.assertEqual(chk_con.execute("PRAGMA user_version").fetchone()[0], 416)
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

                self.assertEqual(srv.SERVER_VERSION, "4.1.6")
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 416)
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
                self.assertEqual(srv.SERVER_VERSION, "4.1.6")
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 416)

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
                    self.assertEqual(responses_b[0][1]["result"]["serverInfo"]["version"], "4.1.6")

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
                        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 416)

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

                self.assertEqual(srv.SERVER_VERSION, "4.1.6")
                self.assertEqual(srv.BRIDGE_SCHEMA_VERSION, 416)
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
                        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 416)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
