# Codex ↔ Antigravity Bridge (`codex-agy-bridge` v4.2.3)

<p align="center">
  <img src="assets/logo.svg" width="112" height="112" alt="Codex Antigravity Bridge Logo" />
</p>

**双向会话、静默上下文与共享记忆桥接插件 | Bidirectional Session, Context & Memory Bridge between Google Antigravity (Gemini) and OpenAI Codex / ChatGPT Desktop**

- **零第三方 Python 依赖 / Zero Third-Party Dependencies** (`Python >= 3.10` stdlib + `Node.js`)
- **全平台原生支持 / Cross-Platform Native** (`Windows`, `macOS`, `Linux` — zero hardcoded paths)
- **只读插件根目录隔离 / Read-Only Plugin Root Safe** (all SQLite/lock/transcript runtime state externalized to `~/.gemini/antigravity/codex-agy-bridge/`)
- **首次启动无损自动配对 / Automatic Non-Destructive `~/.codex` Pairing** (`config.toml` & `hooks.json`)

### 面板语言 / Panel language

在 **ChatGPT 开关** 面板顶部选择 **中文** 或 **English**。切换语言不会改变当前模型或聊天记录。重启 Antigravity 后，侧边栏标题会更新。

Choose **English** or **中文** beside the sync button. The panel updates immediately and remembers your choice in `.router-language` in the bridge data directory. Antigravity may cache the sidebar title until restart.

<details>
<summary>添加语言 / Add a language</summary>

复制 `ui_src/locales/en.json`，以语言代码命名新文件。翻译所有文本，保留键名和花括号内的参数。重新构建面板并重启插件。

1. Copy `ui_src/locales/en.json` to a new file in the same directory, such as `fr.json`. Set `nativeName` to the language name in that language and `tag` to its language tag.
2. Translate the values. Keep the keys and named placeholders such as `{count}`. The menu and MCP server discover languages by filename.
3. Rebuild the self-contained panel and restart the plugin. Run the following from the repository root to keep build dependencies outside the plugin.

```sh
build_dir=$(mktemp -d)
cp -R ui_src "$build_dir/"
npm --prefix "$build_dir/ui_src" install --no-package-lock
npm --prefix "$build_dir/ui_src" run build
cp "$build_dir/ui/router_app.html" ui/router_app.html
```

</details>

---

## ✨ 核心特性 | Key Capabilities

1. **共享工作区 1:1 自动双向会话同步、分支继承与跨工作区迁移 (Automatic 1:1 Lifecycle, Branching & Cross-Workspace Move Sync)**
   - 当同一项目目录同时在 Antigravity 与 ChatGPT / Codex Desktop 中建立后，无需手动绑定即可自动完成 1:1 会话配对（顺序无关）。
   - 双向实时同步：**新建会话 (Create)**、**会话重命名 (Rename)**、**归档/取消归档 (Archive/Unarchive)** 与 **删除 (Delete)**。
   - **双端分支会话完整继承 (`v4.1.0`)**：Antigravity 内联 `Side question` 弹窗严格隔离不污染主会话，点击 `"Continue in a new conversation"` 晋升为正式会话时自动通过 `thread/fork` 创建带完整前序+侧问历史的 1:1 ChatGPT 会话；在 ChatGPT Desktop 点击 `"分支到新聊天"` (`Branch in new chat`) 时自动沿跨线程 `history_base` 祖先链切片并磁盘优先物化至 Antigravity。
   - **跨工作区原子迁移与移出项目保护 (`v4.1.1`)**：在 ChatGPT Desktop 将会话在两个共享工作区之间拖拽/移动（含空闲态 `pending -> applied` 两阶段路由）时，先刷入未同步轮次并在目标共享工作区完整物化 1:1 镜像，确认落盘后**原子移除原工作区旧副本**（真正移动而非复制）；移往未共享目录或 `"Remove from project"` 时则无损解绑保留原会话。
   - **同 UUID 无损 SummaryStore 与全文检索保真自愈 (`v4.1.4`)**：在原地重载或回滚重建 Antigravity 镜像轨迹（`DeleteCascadeTrajectory` + `LoadTrajectory`）前自动快照 `conversation_summaries`、`conversations_fts`、`conversation_parents` 与 `CascadeTrajectorySummary` 原生字段，重载后执行 schema 感知的完整 UPSERT、FTS5 头/正文分块重建及 `JetboxWriteSummary` / `UpdateConversationAnnotations` 实时回写；即使在 `written_turns == 0` 的常规扫描轮次，若检测到活跃镜像缺失摘要或全文索引也会自动无损自愈。
   - **Antigravity 2.38+ 分块转录感知与分支 `.db` 步数铁壁保护 (`v4.1.5`)**：全量转录读取器无缝聚合 `logs/chunks/transcript/*.jsonl`（及 `transcript_full/*.jsonl`）与尾部 `logs/transcript.jsonl`，杜绝 `100 KB` 分块轮转被误判为轮次撤回；对带 `parent_references`、`fork_base_c_idx`、原生步骤或分块日志的分支会话实施非破坏性仅镜像增量重建（100% 保留原生步骤与父分支继承历史）。
   - **同 UUID 零墓碑定律与分块历史撤回隔离 (`v4.1.6`)**：彻底移除同 UUID 增量/回滚同步路径中的 `DeleteCascadeTrajectory` 调用（杜绝触发 Antigravity `language_server` 内存只增不删的 `s.deletedIDs` 墓碑导致侧边栏消失），通过原地更新 `.db` 与 `JetboxWriteSummary` 无损刷新摘要与步数；同时严格隔离 `logs/chunks/` 及前序父分支中的历史 `REWIND` 标记并补齐 `.db` 尾部镜像轮次感知，防止陈旧分块撤回误触发 ChatGPT 端回滚。
   - **双端全模型 / 全推理档位与长时非破坏性心跳 (`v4.2.0`)**：原生支持 `gpt-6.3-astra` 与 `persistent` / `ultra` / `max` 推理档位（自动规范化显示名与大小写、三路临时分叉统一继承/传递 `reasoning_effort`、准确回显实际执行档位）；服务端拦截器严格遵循 `<=95s` 单调时钟心跳预算并在超时后返回 `in_progress: true` 续等指令（彻底消除 180s MCP 超时与 `__ABORT__` 误杀长任务）。
   - **纯只读零写入问答时间线查看器与无损时间戳保护 (`v4.2.1` – `v4.2.2`)**：在 `ChatGPT 开关` 面板当前卡片及每条已绑定会话行新增「🔄 同步展示 Codex 问答」按钮与纯文本安全渲染抽屉（`app_read_codex_turns`，`visibility: ["app"]`、`content: []`、`textContent` 渲染），默认以 `view="timeline"` 按真实问答时间戳将 Codex 问答嵌入或追加至 Antigravity 原生时间线（并支持切换「仅 Codex 问答」）；底层通过纯内存 WAL 快照（`open_ro_wal_snapshot_sqlite`）、无 DB 句柄纯只读快车道分发与取消隔离实现三端数据库文件物理级零写入。所有写入与生命周期路径严禁覆盖或删除原有 ChatGPT / Antigravity 数据库文件与原生记录，仅允许按问答时间戳无损插入/追加（并提供「📥 无损写入会话库」单会话同步按钮）。
   - **双向会话回退同步与无损分支/新会话兜底 (`v4.2.3`)**：支持 Antigravity ↔ Codex 双向回退同步（保留 `allow_cross_client_rollback=False` 严格保护模式）：从 Antigravity 回退时优先通过 Codex `history_base` 分支尖端段无损回退（原 `.jsonl.zst` 零修改）并同步清理 `transcript*.jsonl` 中已回退的镜像行；从 Codex 回退时在 `.db` 与 `transcript*.jsonl` 精准移除已回退镜像轮次（原生轮次与元数据完好保留）。若目标端处于写锁/运行中/只读受保护状态，或 Codex 回退越过 Antigravity 原生轮次，则保持双方已有记录零改动，自动新建分支 Codex 线程或回退分支 Antigravity 会话并切换 1:1 绑定。同时修复完整时间线遗漏跨会话继承的 `agy_mirror_<parent8>` 祖先轮次与 `ram_verified` 幂等水位推进问题。
   - **真双向边沿归档同步、百 MB 极速增量与并发安全 (`v4.2.0`)**：`sync_session_lifecycle` 实现真正的双向边沿触发 Archive/Unarchive 同步（`Antigravity ⇄ Codex` 均 100% 非破坏性），并在 `ChatGPT 开关` 面板隐藏已归档会话；新增 `1ms` 级 live `daemon/hub_*.json` LS 发现优先、百 MB 多分块尾部 `ordinal` 校验快路径、增量 FTS 分块缓存、`# Response annotations:` 包装清洗、完整分页防御误删与 `Schema v420` 跨进程迁移锁。
   - **单端隔离与最长路径归属保护**：仅在一端打开的目录绝不在另一端制造噪音；父子嵌套工作区精准路由至最深匹配目录。

2. **纯撤回即时回滚同步 (Pure `"Undo to this point"` / `thread/revert` Rollback Sync)**
   - 在 Antigravity 点击 `"Undo to this point"` 或在 ChatGPT 撤回历史轮次时（即使尚未输入新问题），另一端的 1:1 绑定会话、账本与本地历史库自动原地截断对齐，零会话 UUID 漂移。

3. **`/chatgpt` 会话级直通与图形化开关面板 (`/chatgpt` Pass-Through & MCP App Router UI)**
   - `/chatgpt on`：开启本会话持久 ChatGPT (Codex) 直通模式，后续直接提问即自动沿用该 Codex 会话原预设模型与推理强度 (`reasoning_effort`) 作答。
   - `/chatgpt off`（或 `/gemini`）：一键切回 Antigravity (Gemini) 原生模式。
   - `/chatgpt status`：查看当前路由状态、绑定会话 ID 与预设模型。
   - `/chatgpt <prompt>` / `/gemini <prompt>`：不改变持久模式的单轮临时路由。
   - 内置 `ChatGPT 开关` MCP App 交互面板 (`chatgpt_router_panel`)：支持浅色/深色主题自适应、一键切换与 `⇄ 同步会话`；采用**双通道并发非阻塞调度 (`v4.1.3`)**，长耗时 `codex_run` / `codex_fork_run` 在慢通道执行期间，开关面板刷新、模式切换与只读检索走独立快通道即时响应（`<150ms`），空闲进程零 SQLite 连接驻留并自动回收 WAL 日志。
   - **秒级双向停止同步 (`Antigravity Stop -> ChatGPT Stop`, `v4.1.5`)**：在 ChatGPT 直通或临时分叉执行期间点击 Antigravity 停止按钮，自动通过 MCP `notifications/cancelled`、`--agy-hook stop`、Language Server `runState` 轮询与跨窗口守护四重触发器在 `<1s` 内同步终止子进程树、向打开的 ChatGPT Desktop 会话发送 IPC `thread-follower-interrupt-turn` (`user-stop`) 并中断活跃 `codex_fork_run` 子会话。

4. **同轮双边分叉协作与零持久化隔离 (Zero-Persistence Ephemeral Subagent Collaboration)**
   - 在同一轮对话中说出“你自己介绍同时调用 ChatGPT 也出一版对比”或“让 ChatGPT 负责实现模块 X，你负责评审 Y”时，`PreInvocation` 自动引导启动 `ChatGPT Fork Collaborator` 子代理并调用 `codex_fork_run`。
   - 已绑定会话优先采用 `ephemeral_fork` 完整继承 rollout 上下文（若上游 fork 暂不可用则自动降级为 `ephemeral_seeded` 零持久化摘要注入，并在超出上限时如实标记 `history_truncated: true`）；新建会话首轮采用 `ephemeral_fresh` 零持久化独立启动；同时具备服务端硬拦截保护 (`routed_via_ephemeral_fork`) 与 `<=95s` 单调时钟无损心跳续等（`in_progress: true` + `fork_id` 供 `__AWAIT__` 续接，绝不误杀长任务），**零侧边栏残留、零写锁冲突、合并为单一完整问答同步回主会话**。
   - **双向模型一句话提醒 (`v4.1.2`)**：调用 ChatGPT 临时子会话时，自动用一句话告知 ChatGPT 当前 Antigravity 主会话所用的模型与推理强度（`agy_peer_notice`，来自 Hook 记录的 `modelName`）；返回结果附带 `model_effort_notice`，子代理报告与主会话最终回答各用一句话提醒双方（Antigravity 主会话 / ChatGPT 临时子会话）各自的模型与推理强度。

5. **跨客户端持久记忆与下一步建议同步 (Shared Persistent Memory & Ambient Suggestions)**
   - 通过 `shared_memory_save` (`dedup_key` 幂等去重) 在双端共享架构决策、术语约定与实验结论，并自动读取 `~/.codex/ambient-suggestions` 辅助生成上下文契合的下一步建议。

---

## 🏗️ 架构总览 | Architecture

```mermaid
flowchart LR
    subgraph AGY["Google Antigravity (Gemini)"]
        AUI["Chat UI + Router MCP App"]
        AHooks["Hooks: SessionStart / PreInvocation / Stop"]
        AMCP["Plugin MCP: codex-agy-bridge_bridge"]
    end

    subgraph DATA["External Runtime Data (~/.gemini/antigravity/codex-agy-bridge/)"]
        DB["bridge_state.sqlite (v420)"]
        TR["transcripts/*.md"]
    end

    subgraph CODEX["OpenAI Codex CLI / ChatGPT Desktop (~/.codex)"]
        CHooks["Hooks: UserPromptSubmit / Stop"]
        CMCP["MCP: codex-agy-bridge"]
        CState["state_5.sqlite + rollouts + IPC"]
    end

    AUI <--> AMCP
    AHooks <--> DB
    AMCP <--> DB
    AMCP <--> TR
    AMCP <-->|"codex exec / queue / app-server fork"| CState
    CHooks <--> DB
    CMCP <--> DB
```

---

## 🚀 三种安装方式 | Three Installation Ways

### 前置依赖 | Prerequisites
- **Python `>= 3.10`**（仅使用标准库，无需 `pip install`）
- **Node.js `>= 18`** 与 **OpenAI Codex CLI / ChatGPT Desktop**（`codex` 已登录可用）

### 方式一：Antigravity 插件市场一键安装 | Option 1: Antigravity Marketplace (Recommended)
1. 在 Antigravity 的 **Customizations → Plugins** 市场中搜索 **`Codex ↔ Antigravity Bridge`** (`codex-agy-bridge`) 并点击安装。
2. 插件启用后首次触发 MCP `initialize` 或 `SessionStart` 时，会**自动无损配对** `~/.codex/config.toml` 与 `~/.codex/hooks.json`（完整保留已有模型源、注释与自定义 Hooks）。

### 方式二：直接 `git clone` 到插件目录 | Option 2: Direct `git clone`
```bash
git clone https://github.com/Vithrive/codex-agy-bridge.git ~/.gemini/config/plugins/codex-agy-bridge
```
克隆完成后打开 Antigravity 即可自动发现加载（并在首次会话启动时自动完成 `~/.codex` 配对），也可在对话中点击 `[codex-agy-bridge](customization://codex-agy-bridge)` 管理开关状态。

### 方式三：使用 `install.py` 安装与体检脚本 | Option 3: `install.py` CLI Helper
```bash
# 1. 环境体检（检查 Python >= 3.10、Node.js、Codex CLI 与插件包完整性）
python install.py --doctor

# 2. 复制安装至 ~/.gemini/config/plugins/codex-agy-bridge 并立即配对 ~/.codex
python install.py
```

> **从旧版独立配置升级提示 (Migrating from Standalone Setup)**：
> 如果此前在 `~/.gemini/config/mcp_config.json` 或 `~/.gemini/config/hooks.json` 中手动配置过旧版独立脚本，请在启用本插件前移除那两处的重复项，统一通过 `[codex-agy-bridge](customization://codex-agy-bridge)` 插件总开关管理生命周期。

---

## 🛠️ 常用斜杠命令与 MCP 工具 | Slash Commands & MCP Tools

### 斜杠指令 | Slash Commands
| 指令 / Command | 作用 / Behavior |
| :--- | :--- |
| `/chatgpt on` | 开启当前会话的 **ChatGPT (Codex) 持久直通模式**（自动沿用原预设模型与推理强度） |
| `/chatgpt off` / `/gemini` | 退出直通模式，恢复由 Antigravity (Gemini) 原生作答 |
| `/chatgpt status` | 查询当前会话的路由模式、1:1 绑定 Codex 会话 ID 与预设模型 |
| `/chatgpt <prompt>` | 仅本轮临时直通转发给绑定的 ChatGPT (Codex) 会话作答 |
| `/gemini <prompt>` | 在持久直通模式下，仅本轮临时交由 Gemini 作答 |

### 核心 MCP 工具 | Key MCP Tools (`codex-agy-bridge_bridge`)
- `chatgpt_router_panel` / `app_set_route_mode`：打开图形化 `ChatGPT 开关` 面板、切换会话直通状态或触发双向会话同步。
- `workspace_brief`：只读获取当前工作区绑定的 Codex 会话、近期轮次、共享记忆与下一步建议摘要。
- `codex_run` / `codex_queue` / `codex_review`：在 1:1 绑定的 Codex 会话上执行任务、队列投递或 Git 代码审查。
- `codex_fork_run`：启动零持久化分叉/新建临时 ChatGPT 子会话，用于同轮双边协作与并行方案对比。
- `codex_list_threads` / `codex_read_thread` / `codex_sync_workspace` / `sync_session_lifecycle`：跨分段读取完整历史与双向会话同步。
- `shared_memory_save` / `shared_memory_list` / `codex_read_memories`：跨端持久共享记忆读写。

---

## ⚙️ 环境变量 | Environment Variables

| 变量名 / Variable | 默认值 / Default | 说明 / Description |
| :--- | :--- | :--- |
| `CODEX_AGY_DATA_DIR` | `~/.gemini/antigravity/codex-agy-bridge` | 外部可写运行态目录（存放 `bridge_state.sqlite`、`transcripts/` 与锁文件） |
| `CODEX_HOME` | `~/.codex` | Codex 配置与本地会话目录 |
| `CODEX_AGY_PYTHON` | *(自动探测 Python >= 3.10)* | 显式指定运行桥接服务的 Python 解释器路径 |
| `CODEX_CLI_PATH` | *(自动探测 `codex`)* | 显式指定 `codex` 可执行文件或入口脚本路径 |
| `CODEX_AGY_DEFAULT_SANDBOX` | `workspace-write` | 默认沙箱级别 (`read-only` / `workspace-write` / `danger-full-access`) |
| `CODEX_AGY_NO_AUTO_BOOTSTRAP` | `0` | 设为 `1` 时禁用首次启动自动配对 `~/.codex` |

---

## 🧹 干净卸载 | Clean Uninstall

1. **清理 `~/.codex` 配对项与插件目录**（仅移除 `[mcp_servers.codex-agy-bridge]` 与 `--codex-hook` 条目，100% 保留你的其他 MCP 服务、注释与自定义 Hooks）：
   ```bash
   python install.py --uninstall
   # 如需一并清理外部缓存数据库与归档转录文件，可附加 --purge-data：
   python install.py --uninstall --purge-data
   ```
2. 若通过 Antigravity 插件市场安装，也可先运行 `python bin/server.py --uninstall-codex`，随后在 Antigravity 中打开 `[codex-agy-bridge](customization://codex-agy-bridge)` 点击 **Uninstall**。

---

## 📄 开源协议 | License

Released under the [MIT License](./LICENSE).
