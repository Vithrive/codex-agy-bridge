import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const uiSrcDir = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.dirname(uiSrcDir);
const outDir = path.join(rootDir, "ui");
const localeDir = path.join(uiSrcDir, "locales");
const languageTag = /^[a-z]{2,3}(-[A-Za-z0-9]+)*$/;

function placeholders(value) {
  return (value.match(/\{\w+\}/g) ?? []).sort().join(",");
}

function readLocales() {
  const catalogs = Object.create(null);
  const tags = new Set();

  for (const file of fs.readdirSync(localeDir).sort()) {
    if (!file.endsWith(".json")) continue;

    const code = path.basename(file, ".json");
    const messages = JSON.parse(fs.readFileSync(path.join(localeDir, file), "utf8"));

    if (!languageTag.test(code)) {
      throw new Error(`Invalid locale filename: ${file}`);
    }

    if (typeof messages?.tag !== "string" || tags.has(messages.tag) || !languageTag.test(messages.tag)) {
      throw new Error(`Invalid or duplicate language tag in ${file}`);
    }

    tags.add(messages.tag);
    catalogs[code] = messages;
  }

  const reference = catalogs.zh;

  if (!reference) throw new Error("Missing locales/zh.json");

  for (const [code, messages] of Object.entries(catalogs)) {
    const keys = new Set([...Object.keys(reference), ...Object.keys(messages)]);

    for (const key of keys) {
      const value = messages[key];

      if (typeof value !== "string" || !value.trim() || !Object.hasOwn(reference, key)) {
        throw new Error(`Missing, empty or unknown translation: ${code}.${key}`);
      }

      if (placeholders(value) !== placeholders(reference[key])) {
        throw new Error(`Placeholder mismatch: ${code}.${key}`);
      }
    }
  }

  return catalogs;
}

const locales = readLocales();

fs.mkdirSync(outDir, { recursive: true });

const res = await build({
  entryPoints: [path.join(uiSrcDir, "router.ts")],
  define: { PANEL_LOCALES: JSON.stringify(locales) },
  bundle: true,
  minify: true,
  format: "iife",
  write: false,
  target: ["es2022"],
});

const bundledJs = res.outputFiles[0].text;
const html = `<!DOCTYPE html>
<html lang="${locales.zh.tag}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>${locales.zh.documentTitle.replaceAll("&", "&amp;").replaceAll("<", "&lt;")}</title>
<style>
  :root { color-scheme: light dark; }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 12px;
    background: var(--color-background-primary, #ffffff);
    color: var(--color-text-primary, #1f2328);
    font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
    font-size: 13px;
    line-height: 1.45;
  }
  code {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11.5px;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--color-background-tertiary, rgba(127,127,127,0.12));
  }
  .header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 10px;
  }
  .header-actions {
    display: flex;
    gap: 6px;
    flex-shrink: 0;
  }
  .title-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .title { font-weight: 600; font-size: 14px; }
  .ver-badge {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 999px;
    background: rgba(16, 163, 127, 0.14);
    color: #0e8c6d;
    border: 1px solid rgba(16, 163, 127, 0.28);
  }
  .upd-tag {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px;
    color: var(--color-text-secondary, #656d76);
  }
  .sub { font-size: 11.5px; color: var(--color-text-secondary, #656d76); margin-top: 3px; }
  .btn-ghost {
    border: 1px solid var(--color-border-primary, rgba(127,127,127,0.28));
    background: var(--color-background-secondary, transparent);
    color: var(--color-text-primary, inherit);
    border-radius: 6px;
    padding: 4px 9px;
    font-size: 12px;
    cursor: pointer;
    flex-shrink: 0;
  }
  .btn-ghost:hover:not(:disabled) { opacity: 0.85; }
  .alert {
    padding: 8px 10px;
    border-radius: 8px;
    margin-bottom: 10px;
    background: var(--color-background-danger, rgba(220,38,38,0.12));
    color: var(--color-text-danger, #b91c1c);
    font-size: 12px;
  }
  .banner {
    padding: 7px 10px;
    border-radius: 8px;
    margin-bottom: 10px;
    background: var(--color-background-info, rgba(59,130,246,0.1));
    color: var(--color-text-info, #1d4ed8);
    font-size: 12px;
  }
  .card {
    border: 1px solid var(--color-border-primary, rgba(127,127,127,0.25));
    border-radius: 10px;
    padding: 12px;
    background: var(--color-background-secondary, rgba(127,127,127,0.05));
    margin-bottom: 12px;
  }
  .card.is-gpt {
    border-color: var(--color-border-success, #10a37f);
    background: rgba(16, 163, 127, 0.08);
  }
  .hero-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    flex-wrap: wrap;
    margin-bottom: 8px;
  }
  .pill {
    font-size: 11.5px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
  }
  .pill-gpt { background: #10a37f; color: #fff; }
  .pill-gem { background: var(--color-background-tertiary, rgba(127,127,127,0.18)); color: var(--color-text-primary, inherit); }
  .badge {
    font-size: 11px;
    color: var(--color-text-secondary, #656d76);
  }
  .hero-title { font-weight: 600; font-size: 14px; margin-bottom: 5px; }
  .meta-line {
    font-size: 11.5px;
    color: var(--color-text-secondary, #656d76);
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    margin-bottom: 3px;
  }
  .hero-actions { margin-top: 10px; }
  .btn-toggle {
    width: 100%;
    border: none;
    border-radius: 8px;
    padding: 9px 12px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: opacity 0.12s ease;
  }
  .btn-toggle:disabled { opacity: 0.6; cursor: wait; }
  .btn-active-gem {
    background: #10a37f;
    color: #ffffff;
  }
  .btn-active-gpt {
    background: var(--color-background-tertiary, rgba(127,127,127,0.2));
    color: var(--color-text-primary, inherit);
    border: 1px solid var(--color-border-primary, rgba(127,127,127,0.35));
  }
  .section-label {
    font-size: 11.5px;
    font-weight: 600;
    color: var(--color-text-secondary, #656d76);
    margin: 6px 0;
  }
  .list { display: flex; flex-direction: column; gap: 6px; }
  .row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--color-border-secondary, rgba(127,127,127,0.2));
    background: var(--color-background-secondary, rgba(127,127,127,0.03));
  }
  .row-current {
    border-color: var(--color-ring-primary, #3b82f6);
  }
  .row-info { min-width: 0; flex: 1; }
  .row-name {
    font-weight: 500;
    font-size: 12.5px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .cur-tag {
    font-size: 10.5px;
    padding: 1px 5px;
    border-radius: 4px;
    background: rgba(59,130,246,0.14);
    color: var(--color-text-info, #2563eb);
    margin-left: 4px;
  }
  .row-sub {
    font-size: 11px;
    color: var(--color-text-secondary, #656d76);
    margin-top: 2px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .row-btn {
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
    flex-shrink: 0;
    border: none;
  }
  .row-btn-gem {
    background: rgba(16, 163, 127, 0.14);
    color: #0e8c6d;
  }
  .row-btn-gpt {
    background: #10a37f;
    color: #ffffff;
  }
  .muted { color: var(--color-text-secondary, #656d76); }
  .small { font-size: 11.5px; margin-top: 4px; }

  .hero-actions-split { display: flex; flex-wrap: wrap; gap: 6px; }
  .hero-actions-split .btn-toggle { flex: 1 1 180px; }
  .btn-sync-turns {
    flex: 0 0 auto;
    border: 1px solid rgba(59, 130, 246, 0.35);
    background: rgba(59, 130, 246, 0.12);
    color: var(--color-text-info, #2563eb);
    border-radius: 8px;
    padding: 8px 11px;
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
    transition: opacity 0.12s ease;
  }
  .btn-sync-turns:hover:not(:disabled) { opacity: 0.86; }
  .btn-sync-turns:disabled { opacity: 0.45; cursor: not-allowed; }
  .row-actions { display: flex; align-items: center; gap: 5px; flex-shrink: 0; }
  .row-viewing { border-color: rgba(59, 130, 246, 0.65); background: rgba(59, 130, 246, 0.06); }
  .row-btn-turns {
    background: rgba(59, 130, 246, 0.12);
    color: var(--color-text-info, #2563eb);
    border: 1px solid rgba(59, 130, 246, 0.28);
  }
  .row-btn-turns-active { background: #2563eb; color: #ffffff; border-color: #2563eb; }
  .row-btn-turns:disabled { opacity: 0.45; cursor: not-allowed; }
  .turns-drawer {
    border: 1px solid rgba(59, 130, 246, 0.35);
    border-radius: 10px;
    background: var(--color-background-secondary, rgba(127,127,127,0.04));
    margin-bottom: 12px;
    overflow: hidden;
  }
  .turns-header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 8px;
    padding: 9px 11px;
    background: rgba(59, 130, 246, 0.08);
    border-bottom: 1px solid rgba(59, 130, 246, 0.2);
  }
  .turns-title-wrap { min-width: 0; flex: 1; }
  .turns-title { font-weight: 600; font-size: 12.5px; color: var(--color-text-info, #2563eb); }
  .turns-meta { font-size: 11px; color: var(--color-text-secondary, #656d76); margin-top: 2px; word-break: break-word; }
  .turns-header-actions { display: flex; gap: 5px; flex-shrink: 0; }
  .btn-mini {
    border: 1px solid var(--color-border-primary, rgba(127,127,127,0.28));
    background: var(--color-background-primary, transparent);
    color: var(--color-text-primary, inherit);
    border-radius: 5px;
    padding: 2px 7px;
    font-size: 11px;
    cursor: pointer;
  }
  .btn-mini:hover:not(:disabled) { opacity: 0.85; }
  .btn-mini:disabled { opacity: 0.5; cursor: wait; }
  .turns-alert { margin: 8px 10px 0 10px; }
  .btn-load-more {
    display: block;
    width: calc(100% - 20px);
    margin: 8px 10px 0 10px;
    padding: 6px 10px;
    font-size: 11.5px;
    border-radius: 6px;
    border: 1px dashed rgba(59, 130, 246, 0.45);
    background: transparent;
    color: var(--color-text-info, #2563eb);
    cursor: pointer;
  }
  .btn-load-more:disabled { opacity: 0.5; cursor: wait; }
  .turns-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 10px;
    max-height: 460px;
    overflow-y: auto;
  }
  .turns-empty { padding: 12px; font-size: 12px; color: var(--color-text-secondary, #656d76); text-align: center; }
  .turns-empty details { margin-top: 6px; overflow-wrap: anywhere; }
  .turns-empty summary { cursor: pointer; }
  .turn-card {
    border: 1px solid var(--color-border-secondary, rgba(127,127,127,0.22));
    border-radius: 8px;
    padding: 8px 10px;
    background: var(--color-background-primary, rgba(255,255,255,0.03));
  }
  .turn-card-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 6px; }
  .turn-index { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11px; color: var(--color-text-secondary, #656d76); font-weight: 600; }
  .turn-role { font-size: 11px; font-weight: 600; margin-top: 4px; margin-bottom: 2px; }
  .turn-role-q { color: var(--color-text-secondary, #656d76); }
  .turn-role-a { color: #0e8c6d; }
  .turn-q, .turn-a {
    margin: 0;
    font-size: 12px;
    line-height: 1.5;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    user-select: text;
  }
  .turn-q {
    padding: 5px 8px;
    border-radius: 6px;
    background: var(--color-background-tertiary, rgba(127,127,127,0.1));
    margin-bottom: 4px;
  }
  .turn-running-bar {
    padding: 7px 11px;
    font-size: 11.5px;
    font-weight: 500;
    color: #0e8c6d;
    background: rgba(16, 163, 127, 0.08);
    border-top: 1px solid rgba(16, 163, 127, 0.2);
  }

  .turns-view-bar {
    display: flex;
    gap: 6px;
    padding: 6px 11px;
    border-bottom: 1px solid rgba(59, 130, 246, 0.16);
    background: rgba(59, 130, 246, 0.03);
  }
  .view-pill {
    border: 1px solid var(--color-border-primary, rgba(127,127,127,0.28));
    background: var(--color-background-primary, transparent);
    color: var(--color-text-secondary, #656d76);
    border-radius: 999px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 500;
    cursor: pointer;
  }
  .view-pill-active {
    background: rgba(59, 130, 246, 0.14);
    border-color: rgba(59, 130, 246, 0.45);
    color: var(--color-text-info, #2563eb);
    font-weight: 600;
  }
  .btn-mini-sync {
    border-color: rgba(16, 163, 127, 0.4);
    background: rgba(16, 163, 127, 0.1);
    color: #0e8c6d;
    font-weight: 600;
  }
  .turn-card-top-left { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
  .turn-card-agy { border-left: 3px solid rgba(59, 130, 246, 0.65); }
  .turn-card-embedded { border-left: 3px solid rgba(245, 158, 11, 0.85); }
  .turn-card-appended { border-left: 3px solid rgba(16, 163, 127, 0.8); }
  .origin-badge {
    font-size: 10px;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 999px;
    white-space: nowrap;
  }
  .origin-agy { background: rgba(59, 130, 246, 0.12); color: #2563eb; border: 1px solid rgba(59, 130, 246, 0.25); }
  .origin-codex-embed { background: rgba(245, 158, 11, 0.14); color: #b45309; border: 1px solid rgba(245, 158, 11, 0.35); }
  .origin-codex-append { background: rgba(16, 163, 127, 0.14); color: #0e8c6d; border: 1px solid rgba(16, 163, 127, 0.32); }
  .turn-role-agy { color: #2563eb; }

  .header, .header-actions, .turns-header, .turns-header-actions, .turn-card-top, .hero-actions-split {
    flex-wrap: wrap;
  }
  .turns-title-wrap { flex: 1 1 210px; }
  .header-actions, .turns-header-actions, .row-actions { flex-shrink: 1; }
  .hero-title, .turns-meta, .turns-drawer, .banner, .alert { overflow-wrap: anywhere; }
  .hero-actions-split .btn-toggle { flex: 1 1 145px; }
  @media (max-width: 430px) {
    .row, .row-actions { flex-wrap: wrap; }
    .row-info { flex: 1 1 100%; }
  }
</style>
</head>
<body>
  <div id="app"></div>
  <script>${bundledJs}<\/script>
</body>
</html>
`;

fs.writeFileSync(path.join(outDir, "router_app.html"), html, "utf8");
console.log("Built ui/router_app.html:", Buffer.byteLength(html, "utf8"), "bytes");
