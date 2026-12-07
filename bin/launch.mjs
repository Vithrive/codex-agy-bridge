#!/usr/bin/env node
/**
 * Cross-platform zero-hardcoded-path launcher for codex-agy-bridge (v4.1.5).
 * Works identically on Windows (cmd.exe / CreateProcess), macOS, and Linux
 * for both mcp_config.json stdio servers and hooks.json lifecycle hooks.
 */
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const SERVER_PY = path.join(__dirname, "server.py");

function resolveDataDir() {
  const envData = (process.env.CODEX_AGY_DATA_DIR || "").trim();
  if (envData) return envData;
  const envDb = (process.env.CODEX_AGY_BRIDGE_DB || "").trim();
  if (envDb) return path.dirname(envDb);
  const envAgy = (process.env.ANTIGRAVITY_HOME || "").trim();
  if (envAgy) return path.join(envAgy, "codex-agy-bridge");
  const home = os.homedir();
  for (const sub of ["antigravity", "antigravity-ide", "antigravity-cli"]) {
    const cand = path.join(home, ".gemini", sub);
    if (fs.existsSync(cand)) {
      return path.join(cand, "codex-agy-bridge");
    }
  }
  return path.join(home, ".gemini", "antigravity", "codex-agy-bridge");
}

function isWindowsStoreStub(candPath) {
  return process.platform === "win32" && candPath.toLowerCase().includes("\\windowsapps\\");
}

function probePython310Plus(cmd, extraArgs = []) {
  if (!cmd) return "";
  if (isWindowsStoreStub(cmd)) return "";
  try {
    const res = spawnSync(
      cmd,
      [
        ...extraArgs,
        "-B",
        "-c",
        "import sys; sys.stdout.write(sys.executable if sys.version_info >= (3, 10) else '')",
      ],
      {
        encoding: "utf8",
        timeout: 4000,
        windowsHide: true,
        stdio: ["ignore", "pipe", "ignore"],
      }
    );
    if (res.status === 0 && res.stdout) {
      const exe = res.stdout.trim();
      if (exe && !isWindowsStoreStub(exe) && fs.existsSync(exe)) {
        return exe;
      }
    }
  } catch {
    // Ignore invalid candidate
  }
  return "";
}

function resolvePythonExecutable() {
  const explicit = (process.env.CODEX_AGY_PYTHON || "").trim();
  if (explicit && fs.existsSync(explicit) && !isWindowsStoreStub(explicit)) {
    return explicit;
  }

  const dataDir = resolveDataDir();
  const cacheFile = path.join(dataDir, ".python_runtime.json");
  try {
    if (fs.existsSync(cacheFile)) {
      const cached = JSON.parse(fs.readFileSync(cacheFile, "utf8"));
      if (
        cached &&
        typeof cached.executable === "string" &&
        cached.executable &&
        !isWindowsStoreStub(cached.executable) &&
        fs.existsSync(cached.executable)
      ) {
        return cached.executable;
      }
    }
  } catch {
    // Re-probe on corrupt cache
  }

  const candidates = [];
  const home = os.homedir();

  if (process.platform === "win32") {
    try {
      const whereRes = spawnSync("where.exe", ["python"], {
        encoding: "utf8",
        timeout: 2500,
        windowsHide: true,
        stdio: ["ignore", "pipe", "ignore"],
      });
      if (whereRes.status === 0 && whereRes.stdout) {
        for (const line of whereRes.stdout.split(/\r?\n/)) {
          const p = line.trim();
          if (p && !isWindowsStoreStub(p)) {
            candidates.push([p, []]);
          }
        }
      }
    } catch {
      // Ignore where.exe failure
    }

    const localAppData = process.env.LOCALAPPDATA || path.join(home, "AppData", "Local");
    const progFiles = process.env.ProgramFiles || "C:\\Program Files";
    const sysDrive = process.env.SystemDrive || "C:";

    for (let minor = 19; minor >= 10; minor--) {
      const tag = `Python3${minor}`;
      candidates.push([path.join(localAppData, "Programs", "Python", tag, "python.exe"), []]);
      candidates.push([path.join(`${sysDrive}\\`, tag, "python.exe"), []]);
      candidates.push([path.join(progFiles, tag, "python.exe"), []]);
    }
    if (process.env.CONDA_PREFIX) {
      candidates.push([path.join(process.env.CONDA_PREFIX, "python.exe"), []]);
    }
    candidates.push(["py", ["-3"]]);
  } else {
    candidates.push(["python3", []]);
    candidates.push(["python", []]);
    candidates.push(["/opt/homebrew/bin/python3", []]);
    candidates.push(["/usr/local/bin/python3", []]);
    candidates.push(["/opt/local/bin/python3", []]);
    candidates.push([path.join(home, ".pyenv", "shims", "python3"), []]);
    candidates.push([path.join(home, ".local", "bin", "python3"), []]);
    if (process.env.CONDA_PREFIX) {
      candidates.push([path.join(process.env.CONDA_PREFIX, "bin", "python3"), []]);
    }
    candidates.push(["/usr/bin/python3", []]);
  }

  const seen = new Set();
  for (const [cmd, extra] of candidates) {
    const key = `${cmd}::${extra.join(" ")}`;
    if (seen.has(key)) continue;
    seen.add(key);
    if (cmd.includes(path.sep) && !fs.existsSync(cmd)) continue;
    const resolved = probePython310Plus(cmd, extra);
    if (resolved) {
      try {
        fs.mkdirSync(dataDir, { recursive: true });
        fs.writeFileSync(
          cacheFile,
          JSON.stringify({ executable: resolved, updatedAt: Date.now() }),
          "utf8"
        );
      } catch {
        // Non-fatal if data dir cannot be written yet
      }
      return resolved;
    }
  }

  process.stderr.write(
    "[codex-agy-bridge] Error: Python 3.10+ not found. Install Python >= 3.10 or set CODEX_AGY_PYTHON.\n"
  );
  process.exit(1);
}

const pyExe = resolvePythonExecutable();
const childEnv = {
  ...process.env,
  PYTHONUTF8: process.env.PYTHONUTF8 || "1",
  PYTHONDONTWRITEBYTECODE: "1",
};

const child = spawn(pyExe, ["-B", "-u", SERVER_PY, ...process.argv.slice(2)], {
  stdio: "inherit",
  env: childEnv,
  windowsHide: true,
});

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    try {
      child.kill(sig);
    } catch {
      // Ignore if already exited
    }
  });
}

child.on("error", (err) => {
  process.stderr.write(`[codex-agy-bridge] Failed to spawn Python (${pyExe}): ${err.message}\n`);
  process.exit(1);
});

child.on("exit", (code, signal) => {
  if (signal) {
    process.exit(1);
  }
  process.exit(code ?? 0);
});
