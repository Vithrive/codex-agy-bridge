import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { applyLanguage, bindLanguagePicker, text } from "./i18n";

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
  language?: string;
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
const app = new App({ name: text("panelTitle"), version: "4.2.3" }, {});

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

function htmlText(...args: Parameters<typeof text>): string {
  return escapeHtml(text(...args));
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
  switch (status) {
    case "unbound":
      return text("unbound");
    case "binding_conflict":
      return text("bindingConflict");
    case "binding_changed":
      return text("bindingChanged");
    case "archived":
      return text("archived");
    case "snapshot_unstable":
      return text("snapshotUnstable");
    case "incomplete_rollout":
      return text("incompleteRollout");
    case "unsupported_compression":
      return text("unsupportedCompression");
    case "bridge_uninitialized":
      return text("bridgeUninitialized");
    case "codex_db_missing":
      return text("databaseMissing");
    default:
      return message || status || text("noMessages");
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
      ? text("timelineTitle")
      : text("historyTitle");
  titleWrap.appendChild(titleEl);

  const metaEl = document.createElement("div");
  metaEl.className = "turns-meta";

  const parts: string[] = [];

  if (turnViewer.title) parts.push(turnViewer.title);
  if (turnViewer.codexThreadId) parts.push(turnViewer.codexThreadId.slice(0, 8) + "…");

  if (turnViewer.totalCompleted > 0) {
    const { antigravity, embedded, appended } = turnViewer.counts;

    parts.push(
      text("turnCounts", {
        total: turnViewer.totalCompleted,
        native: antigravity,
        inserted: embedded,
        appended,
      })
    );
  }

  if (turnViewer.updatedAt) {
    parts.push(text("syncTime", { time: turnViewer.updatedAt }));
  }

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
  btnSyncDb.title = text("addHistoryHint");
  btnSyncDb.textContent = turnViewer.syncingDb ? text("adding") : text("addHistory");

  btnSyncDb.addEventListener("click", () => {
    void syncSessionTurnsToDb(curSessionStub);
  });

  const btnRefresh = document.createElement("button");
  btnRefresh.className = "btn-mini";
  btnRefresh.type = "button";
  btnRefresh.disabled = turnViewer.loading || turnViewer.loadingMore || turnViewer.syncingDb;
  btnRefresh.textContent = turnViewer.loading ? text("loading") : text("refresh");

  btnRefresh.addEventListener("click", () => {
    void loadCodexTurns(curSessionStub, { mode: "refresh" });
  });

  const btnClose = document.createElement("button");
  btnClose.className = "btn-mini";
  btnClose.type = "button";
  btnClose.textContent = text("close");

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
    { key: "timeline" as const, label: text("fullTimeline") },
    { key: "native" as const, label: text("codexOnly") },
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
    const message = turnViewer.message.trim();
    const warnEl = document.createElement("div");
    warnEl.className = "turns-empty";
    warnEl.textContent = statusLabel(turnViewer.status, message);

    if (turnViewer.status === "incomplete_rollout" && message && message !== warnEl.textContent) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");

      summary.textContent = text("errorDetails");
      details.append(summary, message);
      warnEl.appendChild(details);
    }

    drawer.appendChild(warnEl);
    mount.appendChild(drawer);
    return;
  }

  if (turnViewer.hasMore && turnViewer.nextCursor) {
    const moreBtn = document.createElement("button");
    moreBtn.className = "btn-load-more";
    moreBtn.type = "button";
    moreBtn.disabled = turnViewer.loading || turnViewer.loadingMore;
    moreBtn.textContent = turnViewer.loadingMore ? text("loadingEarlier") : text("loadEarlier");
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
    loadingEl.textContent = text("reading");
    listEl.appendChild(loadingEl);
  } else if (turnViewer.turns.length === 0) {
    const emptyEl = document.createElement("div");
    emptyEl.className = "turns-empty";
    emptyEl.textContent = text("emptyHistory");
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
      label.textContent = `${text("turnNumber", { number: t.index })}${tsStr ? ` · ${tsStr}` : ""}`;
      leftTop.appendChild(label);

      const badge = document.createElement("span");

      if (isAgy) {
        badge.className = "origin-badge origin-agy";
        badge.textContent = text("nativeSource");
      } else if (placement === "embedded") {
        badge.className = "origin-badge origin-codex-embed";
        badge.textContent = text("inserted");
      } else {
        badge.className = "origin-badge origin-codex-append";
        badge.textContent = text("appended");
      }
      leftTop.appendChild(badge);
      top.appendChild(leftTop);

      const copyBtn = document.createElement("button");
      copyBtn.className = "btn-mini";
      copyBtn.type = "button";

      const copyKey = `${t.origin}:${t.turn_id}`;
      copyBtn.textContent = turnViewer.copiedTurnId === copyKey ? text("copied") : text("copyAnswer");

      copyBtn.addEventListener("click", () => {
        const answerText = String(t.answer || "");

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
            .catch(() => undefined);
        }
      });

      top.appendChild(copyBtn);
      card.appendChild(top);

      const qLabel = document.createElement("div");
      qLabel.className = "turn-role turn-role-q";
      qLabel.textContent = text("you");
      card.appendChild(qLabel);

      const qBody = document.createElement("div");
      qBody.className = "turn-q";
      qBody.textContent = String(t.question || "");
      card.appendChild(qBody);

      const aLabel = document.createElement("div");
      aLabel.className = `turn-role ${isAgy ? "turn-role-agy" : "turn-role-a"}`;

      const baseRole = isAgy ? "Antigravity (Gemini)" : "Codex (ChatGPT)";
      aLabel.textContent = t.truncated ? text("truncatedRole", { role: baseRole }) : baseRole;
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
    runBar.textContent = text("generating");
    drawer.appendChild(runBar);
  }

  mount.appendChild(drawer);
}

function render(): void {
  applyLanguage(currentSnapshot.language);

  const sessions = currentSnapshot.sessions || [];
  const activeId = currentSnapshot.active_conversation_id || "";

  const activeSession = currentSnapshot.active_matched !== false && activeId
    ? sessions.find((session) => session.agy_conversation_id === activeId)
    : undefined;

  let html = "";

  const verHtml = currentSnapshot.server_version
    ? `<span class="ver-badge" title="${htmlText("versionHint")}">v${escapeHtml(currentSnapshot.server_version)}</span>`
    : `<span class="upd-tag">${htmlText("loadingVersion")}</span>`;

  const updHtml = currentSnapshot.updated_at
    ? `<span class="upd-tag">${htmlText("updatedTime", { time: currentSnapshot.updated_at })}</span>`
    : "";

  html += `
    <div class="header">
      <div>
        <div class="title-row">
          <span class="title">${htmlText("heading")}</span>
          ${verHtml}
          ${updHtml}
        </div>

        <div class="sub">${htmlText("intro")}</div>
      </div>

      <div class="header-actions">
        <select class="btn-ghost" id="panel-language"
          aria-label="${htmlText("language")}" ${busyId ? "disabled" : ""}></select>

        <button class="btn-ghost" id="btn-sync" title="${htmlText("syncHint")}" ${busyId ? "disabled" : ""}>
          ${htmlText("sync")}
        </button>

        <button class="btn-ghost" id="btn-refresh" ${busyId ? "disabled" : ""}>
          ${htmlText("refresh")}
        </button>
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
        <div class="muted">${htmlText("noChats")}</div>
        <div class="muted small">${htmlText("emptyHelp")}</div>
      </div>
    `;
  } else if (!activeSession) {
    html += `
      <div class="card empty">
        <div class="muted">${htmlText("noMatch")}</div>
        <div class="muted small">${htmlText("selectChat")}</div>
      </div>
    `;
  } else {
    const isGpt = activeSession.route_mode === "chatgpt";

    const presetDesc = [
      activeSession.preset_model || text("defaultModel"),
      activeSession.preset_effort ? text("effort", { value: activeSession.preset_effort }) : "",
    ]
      .filter(Boolean)
      .join(" · ");

    const codexId = activeSession.codex_thread_id;
    const shortId = codexId ? escapeHtml(codexId.slice(0, 8)) + "…" : htmlText("unlinked");
    const route = isGpt ? htmlText("switchGemini") : htmlText("switchChatGPT");
    const isSwitching = busyId === activeSession.agy_conversation_id;

    html += `
      <div class="card hero ${isGpt ? "is-gpt" : "is-gem"}">
        <div class="hero-top">
          <div class="pill ${isGpt ? "pill-gpt" : "pill-gem"}">
            ${isGpt ? htmlText("codexMode") : htmlText("geminiMode")}
          </div>
          <span class="badge">
            ${activeSession.writer_locked ? htmlText("desktopOpen") : htmlText("resumeCLI")}
          </span>
        </div>

        <div class="hero-title">${escapeHtml(activeSession.agy_title || activeSession.codex_title)}</div>

        <div class="meta-line">
          <span>${htmlText("workspace")}: <b>${escapeHtml(activeSession.workspace_name)}</b></span>
          <span>·</span>
          <span>${htmlText("model")}: <code>${escapeHtml(presetDesc)}</code></span>
        </div>

        <div class="meta-line">
          <span>${htmlText("codexChat")}: <code>${shortId}</code></span>
          <span>·</span>
          <span>${htmlText("agyChat")}: <code>${escapeHtml(activeSession.agy_conversation_id.slice(0, 8))}…</code></span>
        </div>

        <div class="hero-actions hero-actions-split">
          <button
            class="btn-toggle ${isGpt ? "btn-active-gpt" : "btn-active-gem"}"
            data-toggle-id="${escapeHtml(activeSession.agy_conversation_id)}"
            data-target-mode="${isGpt ? "gemini" : "chatgpt"}"
            data-cwd="${escapeHtml(activeSession.workspace)}"
            ${busyId ? "disabled" : ""}
          >
            ${isSwitching ? htmlText("switching") : route}
          </button>

          <button
            class="btn-sync-turns"
            id="btn-hero-sync-turns"
            ${codexId ? "" : "disabled"}
            title="${codexId ? htmlText("historyHint") : htmlText("chooseLinked")}"
          >
            ${htmlText("viewHistory")}
          </button>
        </div>
      </div>
    `;
  }

  html += `<div id="codex-turns-mount"></div>`;

  if (sessions.length > 0) {
    html += `<div class="section-label">${htmlText("syncedCount", { count: sessions.length })}</div><div class="list">`;

    for (const s of sessions) {
      const isGpt = s.route_mode === "chatgpt";
      const isCur = s.agy_conversation_id === activeSession?.agy_conversation_id;
      const isViewing = turnViewer.openForAgyId === s.agy_conversation_id;
      const busy = busyId === s.agy_conversation_id;
      const canReadRow = Boolean(s.codex_thread_id);

      html += `
        <div class="row ${isCur ? "row-current" : ""} ${isViewing ? "row-viewing" : ""}">
          <div class="row-info">
            <div class="row-name">
              ${escapeHtml(s.agy_title || s.codex_title)}
              ${isCur ? `<span class="cur-tag">${htmlText("current")}</span>` : ""}
            </div>

            <div class="row-sub">
              ${escapeHtml(s.workspace_name)} · <code>${escapeHtml(s.preset_model || text("defaultModel"))}</code>
              ${s.preset_effort ? `(${escapeHtml(s.preset_effort)})` : ""}
            </div>
          </div>

          <div class="row-actions">
            <button
              class="row-btn row-btn-turns ${isViewing ? "row-btn-turns-active" : ""}"
              data-turns-id="${escapeHtml(s.agy_conversation_id)}"
              ${canReadRow ? "" : "disabled"}
              title="${canReadRow ? htmlText("rowHistoryHint") : htmlText("notLinked")}"
            >
              ${isViewing ? htmlText("viewing") : htmlText("history")}
            </button>

            <button
              class="row-btn ${isGpt ? "row-btn-gpt" : "row-btn-gem"}"
              data-toggle-id="${escapeHtml(s.agy_conversation_id)}"
              data-target-mode="${isGpt ? "gemini" : "chatgpt"}"
              data-cwd="${escapeHtml(s.workspace)}"
              ${busyId ? "disabled" : ""}
              title="${isGpt ? htmlText("switchBack") : htmlText("switchForward")}"
            >
              ${busy ? "…" : isGpt ? "ChatGPT ✓" : htmlText("useChatGPT")}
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

  const picker = rootEl.querySelector<HTMLSelectElement>("#panel-language");

  if (picker) {
    bindLanguagePicker(picker, (language) => {
      void callAppTool({ action: "set_language", language });
    });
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
    if (activeSession?.codex_thread_id) {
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
      turnViewer.error = text("timelineError");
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
  language?: string;
  action: "set_language" | "refresh" | "set" | "toggle" | "sync_lifecycle" | "sync_session_turns";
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
      errorText = res.content?.map((c: any) => c?.text || "").join("\n") || text("actionFailed");
    } else if (res?.structuredContent) {
      const sc = res.structuredContent;

      if (args.action === "set_language") {
        if (sc.kind !== "panel_language" || sc.language !== args.language) {
          throw new Error(text("actionFailed"));
        }

        currentSnapshot = { ...currentSnapshot, language: args.language, status_banner: "" };
      } else if (sc.kind !== "codex_turns") {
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

  if (sc && sc.kind !== "codex_turns" && sc.kind !== "panel_language") {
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
