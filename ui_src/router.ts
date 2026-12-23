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
  active_matched?: boolean;
  status_banner?: string;
  sessions?: SessionItem[];
}

interface CodexTurnItem {
  turn_id: string;
  index: number;
  source_index?: number;
  origin: string;
  placement?: "original" | "embedded" | "appended";
  status: string;
  started_at?: number;
  completed_at: number;
  question: string;
  answer: string;
  truncated?: boolean;
}

interface TimelineCounts {
  total: number;
  codex: number;
  antigravity: number;
  embedded: number;
  appended: number;
}

interface CodexTurnsResponse {
  kind?: string;
  schema_version?: number;
  status?: string;
  message?: string;
  agy_conversation_id?: string;
  codex_thread_id?: string;
  codex_title?: string;
  view?: "timeline" | "native";
  revision?: string;
  change?: "replace" | "prepend" | "none";
  cursor_expired?: boolean;
  updated_at?: string;
  counts?: Partial<TimelineCounts>;
  turns?: CodexTurnItem[];
  page?: {
    total_completed?: number;
    has_more?: boolean;
    next_cursor?: string | null;
  };
  runtime?: {
    state?: string;
    writer_locked?: boolean | null;
  };
}

interface TurnViewerState {
  openForAgyId: string;
  codexThreadId: string;
  workspace: string;
  title: string;
  viewMode: "timeline" | "native";
  loading: boolean;
  loadingMore: boolean;
  syncingDb: boolean;
  status: string;
  message: string;
  error: string;
  revision: string;
  turns: CodexTurnItem[];
  counts: TimelineCounts;
  totalCompleted: number;
  hasMore: boolean;
  nextCursor: string | null;
  runtimeState: string;
  updatedAt: string;
  copiedTurnId: string;
}

const rootEl = document.getElementById("app") as HTMLElement;
const app = new App({ name: "ChatGPT 开关", version: "4.2.2" }, {});

let currentSnapshot: RouterSnapshot = {};
let busyId: string | null = null;
let errorText = "";
let callSeq = 0;
let turnReqSeq = 0;

function emptyCounts(): TimelineCounts {
  return { total: 0, codex: 0, antigravity: 0, embedded: 0, appended: 0 };
}

function emptyTurnViewer(): TurnViewerState {
  return {
    openForAgyId: "",
    codexThreadId: "",
    workspace: "",
    title: "",
    viewMode: "timeline",
    loading: false,
    loadingMore: false,
    syncingDb: false,
    status: "",
    message: "",
    error: "",
    revision: "",
    turns: [],
    counts: emptyCounts(),
    totalCompleted: 0,
    hasMore: false,
    nextCursor: null,
    runtimeState: "unknown",
    updatedAt: "",
    copiedTurnId: "",
  };
}

let turnViewer: TurnViewerState = emptyTurnViewer();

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

function formatEpoch(sec: number): string {
  if (!sec || sec <= 0) return "";
  try {
    const d = new Date(sec * 1000);
    const pad = (n: number) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  } catch {
    return "";
  }
}

function statusLabel(status: string, message: string): string {
  if (message) return message;
  switch (status) {
    case "unbound":
      return "该会话尚未建立精确 1:1 Codex 绑定。";
    case "binding_conflict":
      return "检测到绑定冲突，已安全停止展示以防串会话。";
    case "binding_changed":
      return "会话绑定已变化，请先刷新列表后再打开。";
    case "archived":
      return "该会话已归档。";
    case "snapshot_unstable":
      return "数据库正在高频写入，请稍后点击刷新重试。";
    case "incomplete_rollout":
      return "Codex 历史分段不完整，已安全跳过展示。";
    case "unsupported_compression":
      return "当前运行环境不支持进程内 Zstd 解压，无法读取压缩分段。";
    case "bridge_uninitialized":
      return "桥接数据库尚未初始化，无法执行只读查询。";
    case "codex_db_missing":
      return "未找到 Codex 会话数据库。";
    default:
      return status || "暂无可展示的问答记录。";
  }
}

function renderTurnsDrawerInto(mount: HTMLElement): void {
  mount.textContent = "";
  if (!turnViewer.openForAgyId) return;

  const drawer = document.createElement("div");
  drawer.className = "turns-drawer";

  const header = document.createElement("div");
  header.className = "turns-header";

  const titleWrap = document.createElement("div");
  titleWrap.className = "turns-title-wrap";

  const titleEl = document.createElement("div");
  titleEl.className = "turns-title";
  titleEl.textContent =
    turnViewer.viewMode === "timeline"
      ? "会话问答时间线 · 按时间嵌入/追加（零覆盖只读视图）"
      : "Codex 问答视图 · 按时间排序（零写入只读）";
  titleWrap.appendChild(titleEl);

  const metaEl = document.createElement("div");
  metaEl.className = "turns-meta";
  const parts: string[] = [];
  if (turnViewer.title) parts.push(turnViewer.title);
  if (turnViewer.codexThreadId) parts.push(turnViewer.codexThreadId.slice(0, 8) + "…");
  if (turnViewer.totalCompleted > 0) {
    parts.push(
      `共 ${turnViewer.totalCompleted} 轮（原生 ${turnViewer.counts.antigravity} · Codex 嵌入 ${turnViewer.counts.embedded} · Codex 追加 ${turnViewer.counts.appended}）`
    );
  }
  if (turnViewer.updatedAt) parts.push(`同步 ${turnViewer.updatedAt}`);
  metaEl.textContent = parts.join(" · ");
  titleWrap.appendChild(metaEl);

  const actions = document.createElement("div");
  actions.className = "turns-header-actions";

  const curSessionStub = {
    agy_conversation_id: turnViewer.openForAgyId,
    codex_thread_id: turnViewer.codexThreadId,
    workspace: turnViewer.workspace,
    agy_title: turnViewer.title,
    codex_title: turnViewer.title,
  } as SessionItem;

  const btnSyncDb = document.createElement("button");
  btnSyncDb.className = "btn-mini btn-mini-sync";
  btnSyncDb.type = "button";
  btnSyncDb.disabled = turnViewer.loading || turnViewer.loadingMore || turnViewer.syncingDb;
  btnSyncDb.title = "仅按问答时间戳无损插入缺失的 Codex 问答，绝不覆盖或删除原有底层数据库记录";
  btnSyncDb.textContent = turnViewer.syncingDb ? "插入中…" : "📥 无损写入会话库";
  btnSyncDb.addEventListener("click", () => {
    void syncSessionTurnsToDb(curSessionStub);
  });

  const btnRefresh = document.createElement("button");
  btnRefresh.className = "btn-mini";
  btnRefresh.type = "button";
  btnRefresh.disabled = turnViewer.loading || turnViewer.loadingMore || turnViewer.syncingDb;
  btnRefresh.textContent = turnViewer.loading ? "读取中…" : "↻ 刷新";
  btnRefresh.addEventListener("click", () => {
    void loadCodexTurns(curSessionStub, { mode: "refresh" });
  });

  const btnClose = document.createElement("button");
  btnClose.className = "btn-mini";
  btnClose.type = "button";
  btnClose.textContent = "✕ 收起";
  btnClose.addEventListener("click", () => {
    turnReqSeq += 1;
    turnViewer = emptyTurnViewer();
    render();
  });

  actions.appendChild(btnSyncDb);
  actions.appendChild(btnRefresh);
  actions.appendChild(btnClose);
  header.appendChild(titleWrap);
  header.appendChild(actions);
  drawer.appendChild(header);

  const viewBar = document.createElement("div");
  viewBar.className = "turns-view-bar";
  for (const opt of [
    { key: "timeline" as const, label: "完整时间线 (嵌入+追加)" },
    { key: "native" as const, label: "仅 Codex 问答" },
  ]) {
    const vBtn = document.createElement("button");
    vBtn.type = "button";
    vBtn.className = `view-pill ${turnViewer.viewMode === opt.key ? "view-pill-active" : ""}`;
    vBtn.disabled = turnViewer.loading || turnViewer.loadingMore;
    vBtn.textContent = opt.label;
    vBtn.addEventListener("click", () => {
      if (turnViewer.viewMode !== opt.key) {
        void loadCodexTurns(curSessionStub, { mode: "open", viewMode: opt.key });
      }
    });
    viewBar.appendChild(vBtn);
  }
  drawer.appendChild(viewBar);

  if (turnViewer.error) {
    const errEl = document.createElement("div");
    errEl.className = "alert turns-alert";
    errEl.textContent = turnViewer.error;
    drawer.appendChild(errEl);
  }

  if (turnViewer.status && turnViewer.status !== "ok" && turnViewer.status !== "not_modified") {
    const warnEl = document.createElement("div");
    warnEl.className = "turns-empty";
    warnEl.textContent = statusLabel(turnViewer.status, turnViewer.message);
    drawer.appendChild(warnEl);
    mount.appendChild(drawer);
    return;
  }

  if (turnViewer.hasMore && turnViewer.nextCursor) {
    const moreBtn = document.createElement("button");
    moreBtn.className = "btn-load-more";
    moreBtn.type = "button";
    moreBtn.disabled = turnViewer.loading || turnViewer.loadingMore;
    moreBtn.textContent = turnViewer.loadingMore ? "加载更早问答中…" : "↑ 加载更早的 Codex 问答";
    moreBtn.addEventListener("click", () => {
      void loadCodexTurns(
        {
          agy_conversation_id: turnViewer.openForAgyId,
          codex_thread_id: turnViewer.codexThreadId,
          workspace: turnViewer.workspace,
          agy_title: turnViewer.title,
          codex_title: turnViewer.title,
        } as SessionItem,
        { mode: "more" }
      );
    });
    drawer.appendChild(moreBtn);
  }

  const listEl = document.createElement("div");
  listEl.className = "turns-list";

  if (turnViewer.loading && turnViewer.turns.length === 0) {
    const loadingEl = document.createElement("div");
    loadingEl.className = "turns-empty";
    loadingEl.textContent = "正在以零写入只读模式读取 Codex 已完成问答…";
    listEl.appendChild(loadingEl);
  } else if (turnViewer.turns.length === 0) {
    const emptyEl = document.createElement("div");
    emptyEl.className = "turns-empty";
    emptyEl.textContent = "暂无已完成的 Codex 原生问答（已过滤反向镜像与未完成回复）。";
    listEl.appendChild(emptyEl);
  } else {
    for (const t of turnViewer.turns) {
      const isAgy = t.origin === "antigravity";
      const placement = t.placement || (isAgy ? "original" : "appended");
      const card = document.createElement("div");
      card.className = `turn-card ${isAgy ? "turn-card-agy" : placement === "embedded" ? "turn-card-embedded" : "turn-card-appended"}`;

      const top = document.createElement("div");
      top.className = "turn-card-top";

      const leftTop = document.createElement("div");
      leftTop.className = "turn-card-top-left";

      const label = document.createElement("span");
      label.className = "turn-index";
      const tsStr = formatEpoch(t.started_at || t.completed_at);
      label.textContent = tsStr ? `Turn #${t.index} · ${tsStr}` : `Turn #${t.index}`;
      leftTop.appendChild(label);

      const badge = document.createElement("span");
      if (isAgy) {
        badge.className = "origin-badge origin-agy";
        badge.textContent = "Antigravity 原生";
      } else if (placement === "embedded") {
        badge.className = "origin-badge origin-codex-embed";
        badge.textContent = "Codex · ⏱ 按时间嵌入";
      } else {
        badge.className = "origin-badge origin-codex-append";
        badge.textContent = "Codex · ➕ 按时间追加";
      }
      leftTop.appendChild(badge);
      top.appendChild(leftTop);

      const copyBtn = document.createElement("button");
      copyBtn.className = "btn-mini";
      copyBtn.type = "button";
      copyBtn.textContent = turnViewer.copiedTurnId === `${t.origin}:${t.turn_id}` ? "已复制 ✓" : "复制回答";
      copyBtn.addEventListener("click", () => {
        const answerText = String(t.answer || "");
        const copyKey = `${t.origin}:${t.turn_id}`;
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          void navigator.clipboard
            .writeText(answerText)
            .then(() => {
              turnViewer.copiedTurnId = copyKey;
              renderTurnsDrawerInto(mount);
              window.setTimeout(() => {
                if (turnViewer.copiedTurnId === copyKey) {
                  turnViewer.copiedTurnId = "";
                  const curMount = document.getElementById("codex-turns-mount");
                  if (curMount) renderTurnsDrawerInto(curMount);
                }
              }, 1600);
            })
            .catch(() => {
              // Clipboard permission denied — keep plain text selectable in DOM
            });
        }
      });
      top.appendChild(copyBtn);
      card.appendChild(top);

      const qLabel = document.createElement("div");
      qLabel.className = "turn-role turn-role-q";
      qLabel.textContent = "你";
      card.appendChild(qLabel);

      const qBody = document.createElement("div");
      qBody.className = "turn-q";
      qBody.textContent = String(t.question || "");
      card.appendChild(qBody);

      const aLabel = document.createElement("div");
      aLabel.className = `turn-role ${isAgy ? "turn-role-agy" : "turn-role-a"}`;
      const baseRole = isAgy ? "Antigravity (Gemini)" : "Codex (ChatGPT)";
      aLabel.textContent = t.truncated ? `${baseRole}（内容过长已截断）` : baseRole;
      card.appendChild(aLabel);

      const aBody = document.createElement("div");
      aBody.className = "turn-a";
      aBody.textContent = String(t.answer || "");
      card.appendChild(aBody);

      listEl.appendChild(card);
    }
  }

  drawer.appendChild(listEl);

  if (turnViewer.runtimeState === "running") {
    const runBar = document.createElement("div");
    runBar.className = "turn-running-bar";
    runBar.textContent = "● Codex 端正在生成新一轮回复（仅展示已完成轮次，完成后点击刷新即可查看）";
    drawer.appendChild(runBar);
  }

  mount.appendChild(drawer);
}

function render(): void {
  const sessions = currentSnapshot.sessions || [];
  const activeId = currentSnapshot.active_conversation_id || "";
  const activeMatched =
    currentSnapshot.active_matched !== undefined
      ? Boolean(currentSnapshot.active_matched && activeId && sessions.some((s) => s.agy_conversation_id === activeId))
      : Boolean(activeId && sessions.some((s) => s.agy_conversation_id === activeId));
  const activeSession = activeMatched
    ? sessions.find((s) => s.agy_conversation_id === activeId) || null
    : null;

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
        <div class="sub">开启后直接提问即由 Codex + 原预设模型作答；每条会话支持只读零写入同步展示 Codex 问答</div>
      </div>
      <div class="header-actions">
        <button class="btn-ghost" id="btn-sync" ${busyId ? "disabled" : ""} title="工作区级双向同步新增/改名/归档/删除会话">⇄ 同步会话</button>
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

  if (sessions.length === 0) {
    html += `
      <div class="card empty">
        <div class="muted">当前工作区暂无已绑定的镜像会话。</div>
        <div class="muted small">同一工作区目录在 Antigravity 与 ChatGPT 同时建立后会自动双向同步会话；也可点击上方 <code>⇄ 同步会话</code> 立即同步。</div>
      </div>
    `;
  } else if (!activeSession) {
    html += `
      <div class="card empty">
        <div class="muted">未精确匹配当前打开会话窗口。</div>
        <div class="muted small">请直接在下方「全部已同步会话」列表中对应会话行切换模式或点击「🔄 同步问答」。</div>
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
    const heroCanReadTurns = activeMatched && Boolean(activeSession.codex_thread_id);

    html += `
      <div class="card hero ${isGpt ? "is-gpt" : "is-gem"}">
        <div class="hero-top">
          <div class="pill ${isGpt ? "pill-gpt" : "pill-gem"}">
            ${isGpt ? "● ChatGPT (Codex) 直通中" : "● Antigravity (Gemini) 原生模式"}
          </div>
          ${
            !activeMatched
              ? `<span class="badge">未精确匹配当前打开窗口，请从列表选择</span>`
              : activeSession.writer_locked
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
          <span>Codex 会话: <code>${escapeHtml((activeSession.codex_thread_id || "未绑定").slice(0, 8))}…</code></span>
          <span>·</span>
          <span>Agy 会话: <code>${escapeHtml(activeSession.agy_conversation_id.slice(0, 8))}…</code></span>
        </div>
        <div class="hero-actions hero-actions-split">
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
                ? "✕ 取消直通 · 切回 Gemini"
                : "⚡ 转到 ChatGPT (原预设模型)"
            }
          </button>
          <button
            class="btn-sync-turns"
            id="btn-hero-sync-turns"
            ${heroCanReadTurns ? "" : "disabled"}
            title="${heroCanReadTurns ? "只读展示该会话在 Codex 中已完成的问答（零写入底层数据库）" : "请先从下方已绑定会话列表中选择对应会话"}"
          >
            🔄 同步展示 Codex 问答
          </button>
        </div>
      </div>
    `;
  }

  html += `<div id="codex-turns-mount"></div>`;

  if (sessions.length > 0) {
    html += `<div class="section-label">全部已同步会话 (${sessions.length})</div><div class="list">`;
    for (const s of sessions) {
      const isGpt = s.route_mode === "chatgpt";
      const isCur = activeMatched && activeSession && s.agy_conversation_id === activeSession.agy_conversation_id;
      const isViewing = turnViewer.openForAgyId === s.agy_conversation_id;
      const busy = busyId === s.agy_conversation_id;
      const canReadRow = Boolean(s.codex_thread_id);
      html += `
        <div class="row ${isCur ? "row-current" : ""} ${isViewing ? "row-viewing" : ""}">
          <div class="row-info">
            <div class="row-name">
              ${escapeHtml(s.agy_title || s.codex_title)}
              ${isCur ? `<span class="cur-tag">当前</span>` : ""}
            </div>
            <div class="row-sub">
              ${escapeHtml(s.workspace_name)} · <code>${escapeHtml(s.preset_model || "default")}</code>
              ${s.preset_effort ? `(${escapeHtml(s.preset_effort)})` : ""}
            </div>
          </div>
          <div class="row-actions">
            <button
              class="row-btn row-btn-turns ${isViewing ? "row-btn-turns-active" : ""}"
              data-turns-id="${escapeHtml(s.agy_conversation_id)}"
              ${canReadRow ? "" : "disabled"}
              title="${canReadRow ? "只读同步展示该会话绑定的 Codex 问答" : "未绑定 Codex 会话"}"
            >
              ${isViewing ? "查看中" : "🔄 同步问答"}
            </button>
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
        </div>
      `;
    }
    html += `</div>`;
  }

  rootEl.innerHTML = html;

  const turnsMount = document.getElementById("codex-turns-mount");
  if (turnsMount) {
    renderTurnsDrawerInto(turnsMount);
  }

  document.getElementById("btn-refresh")?.addEventListener("click", () => {
    void callAppTool({
      action: "refresh",
      agy_conversation_id: activeId,
      cwd: activeSession?.workspace || sessions[0]?.workspace || "",
    });
  });

  document.getElementById("btn-sync")?.addEventListener("click", () => {
    void callAppTool({
      action: "sync_lifecycle",
      agy_conversation_id: activeId,
      cwd: activeSession?.workspace || sessions[0]?.workspace || "",
    });
  });

  document.getElementById("btn-hero-sync-turns")?.addEventListener("click", () => {
    if (activeMatched && activeSession && activeSession.codex_thread_id) {
      void loadCodexTurns(activeSession, { mode: "open" });
    }
  });

  document.querySelectorAll<HTMLButtonElement>("[data-turns-id]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = btn.dataset.turnsId || "";
      const target = sessions.find((s) => s.agy_conversation_id === cid);
      if (target && target.codex_thread_id) {
        void loadCodexTurns(target, { mode: "open" });
      }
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

async function syncSessionTurnsToDb(session: SessionItem): Promise<void> {
  if (turnViewer.syncingDb) return;
  const startAgyId = session.agy_conversation_id;
  const startSeq = turnReqSeq;
  turnViewer.syncingDb = true;
  turnViewer.error = "";
  render();
  try {
    await callAppTool({
      action: "sync_session_turns",
      agy_conversation_id: startAgyId,
      cwd: session.workspace,
    });
  } finally {
    turnViewer.syncingDb = false;
    if (turnViewer.openForAgyId === startAgyId && turnReqSeq === startSeq) {
      await loadCodexTurns(session, { mode: "refresh" });
    } else {
      render();
    }
  }
}

async function loadCodexTurns(
  session: SessionItem,
  opts: { mode: "open" | "refresh" | "more"; viewMode?: "timeline" | "native" }
): Promise<void> {
  const mySeq = ++turnReqSeq;
  const switchingSession = turnViewer.openForAgyId !== session.agy_conversation_id;
  const targetView: "timeline" | "native" =
    opts.viewMode || (switchingSession ? "timeline" : turnViewer.viewMode) || "timeline";
  const switchingView = !switchingSession && targetView !== turnViewer.viewMode;

  if (switchingSession || switchingView || opts.mode === "open") {
    const keepIfSame = !switchingSession && !switchingView && opts.mode === "open";
    turnViewer = {
      openForAgyId: session.agy_conversation_id,
      codexThreadId: session.codex_thread_id,
      workspace: session.workspace,
      title: session.agy_title || session.codex_title,
      viewMode: targetView,
      loading: true,
      loadingMore: false,
      syncingDb: turnViewer.syncingDb,
      status: keepIfSame ? turnViewer.status : "",
      message: "",
      error: "",
      revision: keepIfSame ? turnViewer.revision : "",
      turns: keepIfSame ? turnViewer.turns : [],
      counts: keepIfSame ? turnViewer.counts : emptyCounts(),
      totalCompleted: keepIfSame ? turnViewer.totalCompleted : 0,
      hasMore: keepIfSame ? turnViewer.hasMore : false,
      nextCursor: keepIfSame ? turnViewer.nextCursor : null,
      runtimeState: keepIfSame ? turnViewer.runtimeState : "unknown",
      updatedAt: keepIfSame ? turnViewer.updatedAt : "",
      copiedTurnId: "",
    };
  } else if (opts.mode === "refresh") {
    turnViewer.loading = true;
    turnViewer.error = "";
  } else {
    turnViewer.loadingMore = true;
    turnViewer.error = "";
  }
  render();

  const args: Record<string, any> = {
    agy_conversation_id: session.agy_conversation_id,
    expected_codex_thread_id: session.codex_thread_id,
    workspace: session.workspace,
    view: targetView,
    limit: 20,
    max_bytes: 131072,
  };
  if (opts.mode === "more" && turnViewer.nextCursor) {
    args.cursor = turnViewer.nextCursor;
  } else if (opts.mode === "refresh" && turnViewer.revision) {
    args.known_revision = turnViewer.revision;
  }

  try {
    const res = await app.callServerTool({
      name: "app_read_codex_turns",
      arguments: args,
    });
    if (mySeq !== turnReqSeq) return;
    if (res?.isError) {
      turnViewer.error = "读取问答时间线失败。";
      return;
    }
    const sc = (res?.structuredContent || {}) as CodexTurnsResponse;
    if (sc.kind && sc.kind !== "codex_turns") return;

    turnViewer.status = sc.status || "error";
    turnViewer.message = sc.message || "";
    turnViewer.updatedAt = sc.updated_at || "";
    turnViewer.runtimeState = sc.runtime?.state || "unknown";
    if (sc.codex_title && !turnViewer.title) {
      turnViewer.title = sc.codex_title;
    }
    if (sc.counts) {
      turnViewer.counts = {
        total: Number(sc.counts.total ?? 0),
        codex: Number(sc.counts.codex ?? 0),
        antigravity: Number(sc.counts.antigravity ?? 0),
        embedded: Number(sc.counts.embedded ?? 0),
        appended: Number(sc.counts.appended ?? 0),
      };
    }

    if (sc.status === "not_modified") {
      if (sc.revision) turnViewer.revision = sc.revision;
      if (typeof sc.page?.total_completed === "number") {
        turnViewer.totalCompleted = sc.page.total_completed;
      }
      return;
    }
    if (sc.status !== "ok") {
      turnViewer.turns = [];
      turnViewer.counts = emptyCounts();
      turnViewer.revision = "";
      turnViewer.hasMore = false;
      turnViewer.nextCursor = null;
      turnViewer.totalCompleted = 0;
      return;
    }

    const incoming = Array.isArray(sc.turns) ? sc.turns : [];
    if (sc.change === "prepend" && !sc.cursor_expired && sc.revision === turnViewer.revision) {
      const existingIds = new Set(turnViewer.turns.map((t) => `${t.origin}:${t.turn_id}`));
      const older = incoming.filter((t) => !existingIds.has(`${t.origin}:${t.turn_id}`));
      turnViewer.turns = [...older, ...turnViewer.turns];
    } else {
      turnViewer.turns = incoming;
    }
    turnViewer.revision = sc.revision || "";
    turnViewer.totalCompleted = Number(sc.page?.total_completed ?? turnViewer.turns.length);
    turnViewer.hasMore = Boolean(sc.page?.has_more);
    turnViewer.nextCursor = sc.page?.next_cursor || null;
  } catch (err: any) {
    if (mySeq !== turnReqSeq) return;
    turnViewer.error = err?.message || String(err);
  } finally {
    if (mySeq === turnReqSeq) {
      turnViewer.loading = false;
      turnViewer.loadingMore = false;
      render();
    }
  }
}

async function callAppTool(args: {
  action: "refresh" | "set" | "toggle" | "sync_lifecycle" | "sync_session_turns";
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
      const sc = res.structuredContent as any;
      if (sc?.kind !== "codex_turns") {
        currentSnapshot = sc as RouterSnapshot;
      }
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
  const sc = result?.structuredContent as any;
  if (sc && sc.kind !== "codex_turns") {
    currentSnapshot = sc as RouterSnapshot;
    errorText = "";
    render();
  }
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
