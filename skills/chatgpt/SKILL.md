---
name: chatgpt
description: >-
  Switch the current Antigravity conversation into persistent ChatGPT (Codex)
  pass-through mode (`/chatgpt on`), switch back to Gemini (`/chatgpt off` or
  `/gemini`), check routing status (`/chatgpt status`), or route a single
  turn directly to the 1:1 bound Codex session + its preset ChatGPT model
  (`/chatgpt <prompt>`).
---

# `/chatgpt` — ChatGPT (Codex) 会话级直通模式 / Session Pass-Through Router

在任意 Antigravity 对话中通过官方 `/` 斜杠菜单快速切换回答模型路由，无需每次手写“调用 Codex”：

## 用法一览 / Commands

- **`/chatgpt on`**（或 `切到ChatGPT模式`）：开启本会话的 **ChatGPT (Codex) 持久直通模式**。
  - 开启后，你在本窗口直接发送的每一条问题都会通过 `PreInvocation` Hook 自动直通路由给本会话 1:1 绑定的 Codex 会话，**自动沿用该会话原预设的 ChatGPT 模型与推理强度**。
  - 搭配技巧：开启后可把左下角 Antigravity 模型切到轻量极速档，节省主模型额度，实际思考和改代码全部由 ChatGPT 预设模型执行。
- **`/chatgpt off`**（或 `/gemini`、`切回Gemini`）：退出直通模式，恢复由 Antigravity (Gemini) 直接回答。
- **`/chatgpt status`**：查看当前路由模式、绑定的 Codex 会话 ID 与原预设模型。
- **`/chatgpt <问题>`**：不改变当前持久模式，仅本轮临时交由绑定会话的 ChatGPT 模型回答。
- **`/gemini <问题>`**：在已开启 ChatGPT 直通模式时，仅本轮临时由 Gemini 回答（适合偶发润色/中文总结）。
- **图形化开关面板**：也可调用 `chatgpt_router_panel` 工具打开 `ChatGPT 开关` MCP App 面板，一键切换会话模式或触发 `⇄ 同步会话`。
