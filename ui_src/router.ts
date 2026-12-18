import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

interface SessionItem {
  agy_conversation_id: string;
  agy_title: string;
  codex_thread_id: string;
  codex_title: string;
  workspace: string;
  workspace_name: string;
  preset_model: string;
  preset_effort: string;
  route_mode: "chatgpt" | "gemini";
  writer_locked: boolean;
  is_active: boolean;
}

interface RouterSnapshot {
  server_version?: string;
  updated_at?: string;
  active_conversation_id?: string;
  status_banner?: string;
  sessions?: SessionItem[];
}

const rootEl = document.getElementById("app") as HTMLElement;
const app = new App({ name: "ChatGPT 开关", version: "4.2.0" }, {});

let currentSnapshot: RouterSnapshot = {};
let busyId: string | null = null;
let errorText = "";
let callSeq = 0;

function applyThemeFromContext(ctx: any): void {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

function escapeHtml(raw: string): string {
  return String(raw || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function render(): void {
  const sessions = currentSnapshot.sessions || [];
  const activeId = currentSnapshot.active_conversation_id || "";
  const activeSession =
    (activeId ? sessions.find((s) => s.agy_conversation_id === activeId) : null) || sessions[0] || null;
  const activeMatched = Boolean(activeId && sessions.some((s) => s.agy_conversation_id === activeId));

  let html = "";

  const verHtml = currentSnapshot.server_version
    ? `<span class="ver-badge" title="当前常驻 codex-agy-bridge MCP 进程版本">v${escapeHtml(currentSnapshot.server_version)}</span>`
    : `<span class="upd-tag">(版本加载中…)</span>`;
  const updHtml = currentSnapshot.updated_at
    ? `<span class="upd-tag">更新: ${escapeHtml(currentSnapshot.updated_at)}</span>`
    : "";

  html += `
    <div class="header">
      <div>
        <div class="title-row">
          <span class="title">ChatGPT ⇄ Gemini 会话直通开关</span>
          ${verHtml}
          ${updHtml}
        </div>
        <div class="sub">开启后无需修改左下角模型或加前缀，直接提问即由 Codex + 原预设模型作答；支持静默共享上下文与双向会话同步</div>
      </div>
      <div class="header-actions">
        <button class="btn-ghost" id="btn-sync" ${busyId ? "disabled" : ""} title="双向同步新增/改名/归档/删除会话">⇄ 同步会话</button>
        <button class="btn-ghost" id="btn-refresh" ${busyId ? "disabled" : ""}>↻ 刷新</button>
      </div>
    </div>
  `;

  if (errorText) {
    html += `<div class="alert">${escapeHtml(errorText)}</div>`;
  }
  if (currentSnapshot.status_banner) {
    html += `<div class="banner">${escapeHtml(currentSnapshot.status_banner)}</div>`;
  }

  if (!activeSession) {
    html += `
      <div class="card empty">
        <div class="muted">当前工作区暂无已绑定的镜像会话。</div>
        <div class="muted small">同一工作区目录在 Antigravity 与 ChatGPT 同时建立后会自动双向同步会话；也可点击上方 <code>⇄ 同步会话</code> 立即同步。</div>
      </div>
    `;
  } else {
    const isGpt = activeSession.route_mode === "chatgpt";
    const presetDesc = [
      activeSession.preset_model || "thread_default",
      activeSession.preset_effort ? `effort=${activeSession.preset_effort}` : "",
    ]
      .filter(Boolean)
      .join(" · ");

    html += `
      <div class="card hero ${isGpt ? "is-gpt" : "is-gem"}">
        <div class="hero-top">
          <div class="pill ${isGpt ? "pill-gpt" : "pill-gem"}">
            ${isGpt ? "● ChatGPT (Codex) 直通中" : "● Antigravity (Gemini) 原生模式"}
          </div>
          ${
            activeSession.writer_locked
              ? `<span class="badge">Desktop 已打开 (队列直投)</span>`
              : `<span class="badge">CLI 独立续接</span>`
          }
        </div>
        <div class="hero-title">${escapeHtml(activeSession.agy_title || activeSession.codex_title)}</div>
        <div class="meta-line">
          <span>工作区: <b>${escapeHtml(activeSession.workspace_name)}</b></span>
          <span>·</span>
          <span>预设模型: <code>${escapeHtml(presetDesc)}</code></span>
        </div>
        <div class="meta-line">
          <span>Codex 会话: <code>${escapeHtml(activeSession.codex_thread_id.slice(0, 8))}…</code></span>
          <span>·</span>
          <span>Agy 会话: <code>${escapeHtml(activeSession.agy_conversation_id.slice(0, 8))}…</code></span>
        </div>
        <div class="hero-actions">
          <button
            class="btn-toggle ${isGpt ? "btn-active-gpt" : "btn-active-gem"}"
            data-toggle-id="${escapeHtml(activeSession.agy_conversation_id)}"
            data-target-mode="${isGpt ? "gemini" : "chatgpt"}"
            data-cwd="${escapeHtml(activeSession.workspace)}"
            ${busyId ? "disabled" : ""}
          >
            ${
              busyId === activeSession.agy_conversation_id
                ? "正在切换…"
                : isGpt
                ? "✕ 取消直通 · 切回 Gemini 模型"
                : "⚡ 转到 ChatGPT (使用原预设模型作答)"
            }
          </button>
        </div>
      </div>
    `;
  }

  if (sessions.length > 0) {
    html += `<div class="section-label">全部已同步会话快速切换 (${sessions.length})</div><div class="list">`;
    for (const s of sessions) {
      const isGpt = s.route_mode === "chatgpt";
      const isCur = activeSession && s.agy_conversation_id === activeSession.agy_conversation_id;
      const busy = busyId === s.agy_conversation_id;
      html += `
        <div class="row ${isCur ? "row-current" : ""}">
          <div class="row-info">
            <div class="row-name">
              ${escapeHtml(s.agy_title || s.codex_title)}
              ${activeMatched && isCur ? `<span class="cur-tag">当前</span>` : ""}
            </div>
            <div class="row-sub">
              ${escapeHtml(s.workspace_name)} · <code>${escapeHtml(s.preset_model || "default")}</code>
              ${s.preset_effort ? `(${escapeHtml(s.preset_effort)})` : ""}
            </div>
          </div>
          <button
            class="row-btn ${isGpt ? "row-btn-gpt" : "row-btn-gem"}"
            data-toggle-id="${escapeHtml(s.agy_conversation_id)}"
            data-target-mode="${isGpt ? "gemini" : "chatgpt"}"
            data-cwd="${escapeHtml(s.workspace)}"
            ${busyId ? "disabled" : ""}
            title="${isGpt ? "点击取消并切回 Gemini" : "点击切到 ChatGPT 直通"}"
          >
            ${busy ? "…" : isGpt ? "ChatGPT ✓" : "转 ChatGPT"}
          </button>
        </div>
      `;
    }
    html += `</div>`;
  }

  rootEl.innerHTML = html;

  document.getElementById("btn-refresh")?.addEventListener("click", () => {
    void callAppTool({
      action: "refresh",
      agy_conversation_id: activeId,
      cwd: activeSession?.workspace || "",
    });
  });

  document.getElementById("btn-sync")?.addEventListener("click", () => {
    void callAppTool({
      action: "sync_lifecycle",
      agy_conversation_id: activeId,
      cwd: activeSession?.workspace || "",
    });
  });

  document.querySelectorAll<HTMLButtonElement>("[data-toggle-id]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = btn.dataset.toggleId || "";
      const targetMode = (btn.dataset.targetMode as "chatgpt" | "gemini") || "chatgpt";
      const cwd = btn.dataset.cwd || "";
      void callAppTool({
        action: "set",
        agy_conversation_id: cid,
        mode: targetMode,
        cwd,
      });
    });
  });
}

async function callAppTool(args: {
  action: "refresh" | "set" | "toggle" | "sync_lifecycle";
  agy_conversation_id?: string;
  mode?: "chatgpt" | "gemini";
  cwd?: string;
}): Promise<void> {
  const mySeq = ++callSeq;
  busyId = args.agy_conversation_id || "__refresh__";
  errorText = "";
  render();
  try {
    const res = await app.callServerTool({
      name: "app_set_route_mode",
      arguments: args,
    });
    if (mySeq !== callSeq) return;
    if (res?.isError) {
      errorText = res.content?.map((c: any) => c?.text || "").join("\n") || "操作失败";
    } else if (res?.structuredContent) {
      currentSnapshot = res.structuredContent as RouterSnapshot;
    }
  } catch (err: any) {
    if (mySeq !== callSeq) return;
    errorText = err?.message || String(err);
  } finally {
    if (mySeq === callSeq) {
      busyId = null;
      render();
    }
  }
}

app.ontoolinput = () => {
  render();
};

app.ontoolresult = (result: any) => {
  if (result?.structuredContent) {
    currentSnapshot = result.structuredContent as RouterSnapshot;
  }
  errorText = "";
  render();
};

app.onhostcontextchanged = (ctx: any) => {
  applyThemeFromContext(ctx);
};

async function boot(): Promise<void> {
  render();
  await app.connect();
  applyThemeFromContext(app.getHostContext());
  if (!currentSnapshot.sessions) {
    await callAppTool({ action: "refresh" });
  }
}

void boot();
