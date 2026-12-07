# delta-agent Python 版重写 PRD（简版）

> 版本：v0.2 ｜ 日期：2026-12-07（v0.1：2026-11-10）｜ 状态：待评审
> **修订记录**：v0.2（2026-12-07）：用户拍板「**配置文件与 TS 版不互通**」——修订 G3（配置独立不互通）、P0-05/P0-13/P1-08 配置路径（`~/.delta-py/` / `.delta-py/`）、Q2（已拍板完全隔离）、§9 风险表（Key 加密兼容风险消除，新增双版本并存风险）。设计侧详见 `docs/design-python-rewrite.md` v1.1。
> 上游参照：TS 版 `docs/PRD.md`（v1.0 + 漂移回写）、`docs/technical-design.md`、`docs/architecture-glossary.md`（唯一权威口径）
> 仓库：`/Users/lwl/work/project/delta-agent-python/`（当前为空，本文档为首个产出）

---

## 1. 项目信息

| 项 | 内容 |
|----|------|
| 项目名称 | `delta_agent_py`（Python 版 delta-agent，CLI 命令名建议沿用 `delta`，**待确认**） |
| 语言 | 简体中文 |
| 技术栈方向 | Python ≥ 3.11（具体版本**待确认**）；详细选型由架构师定，本文仅给方向性建议 |
| 关系定位 | **功能子集先行 + 双轨并行**（默认方案，**待确认**）：以 TS 版为功能蓝本与回归参照，Python 版从核心子集起步，长期演进路线由用户拍板 |
| 原始需求复述 | 对现有 TypeScript 项目 delta-agent 做 Python 技术栈重写的**规划**（仅产出规划文档，不写代码）。TS 版是 CLI 为核心入口（commander + Ink TUI）、Vue Web 控制台为可视化前端、Electron 桌面壳的 AI Coding Agent，支持 ReAct / Plan-and-Execute / Multi-Agent 三种执行模式，经 MCP（stdio + SSE）动态扩展工具，SQLite 存储（`~/.delta/agent.db`），4 家 Provider 接入，记忆分层（L1/L2/L3），权限三档 plan/default/yolo，沙箱 macOS Seatbelt 为主、Docker 可选 |

### 1.1 用户动机（推断，待确认）

| # | 推断动机 | 说明 |
|---|----------|------|
| M1 | Python 生态的 LLM/Agent 库更丰富 | LiteLLM、pydantic-ai、MCP 官方 Python SDK、FastAPI 等可减少自研基建量 |
| M2 | 便于二次开发与集成 | Python 是数据/AI 团队主流语言，作为 SDK/库被集成时门槛更低 |
| M3 | 团队技能栈 | 用户/团队 Python 熟悉度高于 TypeScript，长期维护成本更低 |

---

## 2. 产品目标

| # | 目标 | 衡量指标 |
|---|------|----------|
| G1 | **核心能力对齐 TS 版**：CLI + 三种执行模式 + 多 Provider + 工具体系 + MCP + SQLite 存储 + 权限三档达到可用 | P0 需求池 100% 交付；同一任务集上 Python 版与 TS 版执行结果可比对 |
| G2 | **Python 生态红利兑现**：借助成熟 Python 库降低自研与维护成本 | 核心链路（SSE/ToolCall/SQLite/MCP）不自研底层协议解析，复用成熟库 ≥ 80% |
| G3 | **行为兼容、配置独立**（v0.2 修订）：配置文件与 TS 版**不互通**（2026-12-07 用户拍板）——Python 版使用独立配置目录（用户级 `~/.delta-py/`、项目级 `.delta-py/`），文件格式沿用 TS 版相同结构但不互读写 | Python 版所有配置与数据均落在 `~/.delta-py/` 与 `.delta-py/`，任何路径不读写 TS 版的 `~/.delta/` 与 `.delta/`；配置文件结构与 TS 版同名同格式（agent.md、mcp.json、skills、models.json，便于对照文档与人工迁移）；DB 独立（`~/.delta-py/agent.db`） |

---

## 3. 用户故事

| 编号 | 角色 | 故事 | 验收标准 |
|------|------|------|----------|
| US-P01 | CLI 用户 | 我在终端输入自然语言需求，Agent 自动读写代码完成任务 | 行为对齐 TS 版 F-01/F-06：输出变更文件清单与 diff 摘要，高危操作走确认流 |
| US-P02 | CLI 用户 | 复杂任务我让 Agent 先规划再执行，大任务交给 Multi-Agent | `--mode react/plan-execute/multi-agent` 三种模式可用（对齐 TS 版 EngineMode，glossary §2） |
| US-P03 | CLI 用户 | 我接入自己的 MCP Server 扩展工具 | 对齐 TS 版 F-07/F-48：stdio + SSE transport，`mcp add/list/remove`，MCP 工具与内置工具统一注册 |
| US-P04 | 进阶用户 | 我可以按 plan/default/yolo 三档控制 Agent 权限 | 对齐 TS 版 F-23：plan 只读、default 写需确认、yolo 双重开启；工具级 allowlist |
| US-P05 | 二次开发者 | 我把 Python 版当 SDK 集成进自己的流程 | headless 入口 `run(prompt)` 可编程调用，AgentEvent 事件流与 TS 版事件模型同名同义（对齐 F-29） |
| US-P06 | Web 控制台用户 | 我在浏览器管理项目与会话（P1） | 对齐 TS 版 F-12：本地 server + HTTP/SSE；前端是否复用 Vue **待确认** |
| US-P07 | 多模型用户 | 我配置多家 Provider 并随时切换 | 对齐 TS 版 F-04/F-04a：anthropic / openai-compatible / deepseek / qwen，Key 本地加密、连通性测试 |

---

## 4. 需求池（P0 / P1 / P2）

> 「对齐」列指向 TS 版功能编号（见 TS 版 `docs/PRD.md` §3.2 与 `docs/architecture-glossary.md`）。标 ⚠ 者为 TS 版存在但本次未逐一核验细节，实施前需查阅对应 prd-f*/design-f* 文档。

### P0 —— 核心可用（MVP）

| 编号 | 需求 | 对齐 TS 版 | 说明 |
|------|------|-----------|------|
| P0-01 | ReAct 主循环引擎 | F-01 | Thought → Action → Observation；轮前预算检查；异常自愈重试（上限可配） |
| P0-02 | Token 预算管理 | F-02 | 会话级为主（默认 200k tokens / ¥5），耗尽优雅终止并输出摘要 |
| P0-03 | 自动上下文压缩 | F-03 | 80% 触发 / 55% 目标；保留系统提示词 + 最近 6 轮原文 + 滚动摘要；原始消息永不删除 |
| P0-04 | SSE 多 Provider 接入 | F-04 | Provider 抽象 + 4 家实现（Anthropic / OpenAI 兼容 / DeepSeek / Qwen）；统一流式事件模型 |
| P0-05 | 大模型配置管理 | F-04a | Provider CRUD、API Key 本地加密存储、连通性测试、启停排序；配置 `~/.delta-py/models.json` |
| P0-06 | ToolCall 分片累积解析 | F-05 | 流式 delta 按 index 累积，结束时统一 JSON 校验；宽松修复兜底 |
| P0-07 | 内置核心工具 | F-06 | 对齐 TS 版现行 **19 个**工具清单（权威口径见 glossary §15）；MVP 可先做其中 11 个基础工具，其余随 P0 其他项补齐 |
| P0-08 | MCP 动态扩展 | F-07 / F-48 | stdio + SSE transport；`mcp add/list/remove`；MCP 工具桥接进 ToolRegistry |
| P0-09 | 多工具并行执行 | F-08 | 单轮多 tool_call 并行执行；write 类按文件互斥、`run_command` 全局并发上限 |
| P0-10 | Plan-and-Execute 模式 | F-14 | 简单任务检测路由 + Planner DAG + 拓扑分层并行 |
| P0-11 | Multi-Agent 模式 | F-15 / F-15a | 编排器/规划者/Worker Pool/检查者闭环；Worker Pool 竞争领取 |
| P0-12 | 7 层系统提示词组装 | F-09 | L1–L7 分层组装；静态段 hash 缓存、动态段每轮注入、模式提示词最后追加 |
| P0-13 | 三级覆盖机制 | F-10 | 内置 < 项目级 `.delta-py/` < 会话级；Identity 层不可覆盖 |
| P0-14 | 多项目 × 多对话 + SQLite 存储 | F-11 / F-35 | projects/sessions/messages/usage 等核心表；WAL 模式；版本化 migration（对齐 `PRAGMA user_version` 方案）；软删除约定 |
| P0-15 | 权限三档 | F-23 | plan（只读）/ default（写需确认）/ yolo（双重开启）；工具级 allowlist；TUI 确认卡 |
| P0-16 | 路径沙箱（基础） | F-24（部分）/ 技术设计 §4.2 | 路径 resolve 后强制校验在项目根内；`run_command` 白名单 + 确认（容器级沙箱 Seatbelt/Docker 见 P1） |
| P0-17 | 跨平台 CLI | F-13 | Windows / macOS 路径、shell、信号差异抹平；pipx/uv 一条命令安装 |

### P1 —— 重要但可后置

| 编号 | 需求 | 对齐 TS 版 | 说明 |
|------|------|-----------|------|
| P1-01 | Vue Web 控制台 | F-12 / F-12a | 本地 serve + HTTP/SSE；前端复用 TS 版 Vue 构建产物还是重写 **待确认** |
| P1-02 | 三层记忆系统完整版 | F-06a | L2 动态记忆（去重→配额→淘汰写入管线 + 召回评分）、save/recall_memory 工具、自动提炼待确认队列 |
| P1-03 | Skills 系统 | F-16 | 三层覆盖、SKILL.md 包结构、两阶段按需加载、匹配评分 |
| P1-04 | 对话检索 | F-17 | 全文（SQLite FTS5 等价方案）+ 语义向量混合检索，embedding 不可用降级全文 |
| P1-05 | 会话回放 | F-18 | 按 user 消息切分任务边界的时间线回放 |
| P1-06 | Headless / SDK 形态 | F-29 | `delta run "任务" --json`、退出码协议（0–5）、结构化输出；核心内核不触碰 stdio 可作 SDK |
| P1-07 | 容器级沙箱 | F-30 | macOS Seatbelt（sandbox-exec）为主、Docker 可选后端；`sandbox status/enable/disable` |
| P1-08 | cron 定时任务 | F-22 | 5 字段 cron + `~/.delta-py/cron.json` + 常驻 tick 调度 + spawn 子进程隔离执行 |
| P1-09 | 文件变更管理 | F-24 | 写前快照 checkpoint、diff 汇总、一键回滚、git 集成策略 |
| P1-10 | 子代理即工具（task） | F-26 | 隔离子代理、只读白名单、独立预算、深度上限 |
| P1-11 | Hook 系统 | F-27 | PreToolUse/PostToolUse/生命周期钩子；exit 2 阻断语义 |
| P1-12 | 用量与费用报告 | F-31 | 按项目/会话/模型聚合、预算分级告警（50/80/100） |
| P1-13 | 模型路由 | F-32 | 按任务 kind（提炼/分类/摘要）路由小模型，异常回退主模型 |
| P1-14 | 后台任务可靠恢复 | F-15b | tasks 表状态机 + 租约/心跳 + 孤儿扫描 |
| P1-15 | 会话内后台命令 | F-54 ⚠ | `run_in_background` / `task_output`（纯内存，不落库；glossary §6） |
| P1-16 | 委派任务（Router/Worker） | F-58 ⚠ | worker_tasks 表 + Dispatcher 认领 + Watchdog（glossary §4；与 `tasks` 表禁止合并） |
| P1-17 | 专家库 | F-39 ⚠ | 三层专家 Prompt 包（agent/team），纯提示词层不改引擎分派（glossary §8） |
| P1-18 | 项目 onboarding | F-34 | 新项目只读扫描 + LLM 生成初始记忆草案 + confirm 不覆盖 |
| P1-19 | CLI TUI 细节 | F-36 | diff 彩色渲染、进度条、流式光标、thinking 可见、主题 |
| P1-20 | git 分支 / Worktree 会话隔离 | F-37 | 会话内 checkout + `git worktree add` 隔离工作根 |
| P1-21 | 多模态输入 | F-25 | 图片附件（魔数嗅探、≤4MB/≤5 张、token 计价、Provider 透传） |
| P1-22 | Evals 评测体系 | F-28 | 本地基准集、确定性判分、基线回归保护 |
| P1-23 | 桌面通知 | F-33 | osascript/PowerShell/notify-send 旁路通知 |
| P1-24 | 日志系统 | F-41 ⚠ | 全链路 trace 日志（详见 TS 版 prd-f41-logging.md） |

### P2 —— 远期

| 编号 | 需求 | 对齐 TS 版 | 说明 |
|------|------|-----------|------|
| P2-01 | Electron 桌面壳 | F-40 ⚠ | TS 版为 Electron；Python 版是否等价形态（pywebview 等）**待确认** |
| P2-02 | 插件市场 | F-52 ⚠ | MCP Server / Skill / 插件一键安装 |
| P2-03 | 自动更新 | F-50 ⚠ | 详见 TS 版 design-f50-auto-update.md |
| P2-04 | 外部 Agent 接入 | F-55 / F-56 ⚠ | claude-code / codex 等外部 CLI 作为第 4 引擎（glossary §7） |
| P2-05 | 项目文件面板 / 上下文面板 / 命令中心 | F-38 / F-60 / F-61 ⚠ | Web 控制台增强视图，依赖 P1-01 |
| P2-06 | 远程会话同步 | F-19 | 云端同步多设备续接 |
| P2-07 | 团队协作 | F-20 | 项目/会话共享与权限管理 |
| P2-08 | 插件系统 | glossary §12–§14 ⚠ | 六槽贡献体系（引擎/工具/服务/路由/命令/视图）+ 信任机制；Python 版插件形态**待确认** |

---

## 5. 技术栈候选方向（方向性建议，详细选型由架构师定）

| 层 | 候选方向 | 对应 TS 版 | 备注 |
|----|----------|-----------|------|
| CLI 框架 | Typer / click | commander | Typer 基于 pydantic 类型提示，与配置层一致性好 |
| 终端 UI / TUI | Rich + Textual（或 prompt_toolkit） | Ink | Textual 可承载确认卡、diff 渲染、进度条（F-36 类需求） |
| Agent 核心 | 自研循环为主（ReAct/Plan/Multi-Agent 为差异化能力，不建议直接套框架）；可参考 pydantic-ai 的类型化事件模型 | 自研 | 核心引擎保持可控，避免重框架锁定 |
| LLM 接入 | httpx（SSE 流式）+ 自研 Provider 抽象；或 LiteLLM 做兼容网关 | 自研 SSE 层 | ToolCall 分片解析仍需自研（对齐 F-05），LiteLLM 仅可做传输层 |
| 数据校验/配置 | pydantic v2（BaseSettings） | zod / 手写 | 配置文件、Provider 配置、ToolCall schema 统一用 pydantic |
| 存储 | SQLAlchemy 2.0 Core + aiosqlite（异步）；或 sqlite3 + WAL 同步方案 | better-sqlite3 | 全文检索用 SQLite FTS5（Python 原生可用，对齐 F-17） |
| Web 服务（P1） | FastAPI + SSE（sse-starlette），Uvicorn | 自研 HTTP/SSE server | 纯本地监听 127.0.0.1 |
| MCP | MCP 官方 Python SDK（`mcp` 包） | @modelcontextprotocol/sdk | 官方同源维护，stdio + SSE transport 齐备 |
| 文件搜索 | 直接调用 ripgrep 二进制（分发方式待定） | @vscode/ripgrep | 或用 Python 原生实现兜底 |
| 包管理/分发 | uv（开发 + 单文件脚本）+ pyproject.toml monorepo（uv workspace）；发布用 pipx/uvx 安装 | pnpm monorepo | **是否采用 uv 待确认** |
| 测试 | pytest + pytest-asyncio + respx（SSE 分片自录回放）；E2E 用 Playwright | Vitest + Playwright | TS 版无录制 fixture；E2E 采用 `DELTA_FAKE_PROVIDER` 环境变量注入的脚本化假 Provider（`scripted`/`error`/`burn`/空，见 `e2e/cli/e2e-cli.mjs`），该机制与场景语义可跨语言复用：Python 侧自带 scripted 剧情定义，单测层 SSE 分片用 respx 自录 |

---

## 6. UI 设计稿

**N/A** —— 本任务仅规划文档，无 UI 交付。

CLI 交互形态简述（对齐 TS 版口径）：交互式 TUI REPL（斜杠命令 `/plan` `/search` 等）+ 高危操作 TUI 确认卡（允许/拒绝/编辑参数）+ headless 非交互模式；Web 控制台形态见 P1-01，前端复用策略待确认后补充。

---

## 7. 里程碑建议（草案）

| 里程碑 | 范围 |
|--------|------|
| M1-Py | P0-01~P0-07 + P0-15/16/17：ReAct 引擎 + 预算/压缩 + 基础 11 工具 + 单 Provider + 权限三档 + TUI 确认卡 |
| M2-Py | P0-04/05/06/08/09：4 家 Provider + ToolCall 解析 + MCP + 并行工具 |
| M3-Py | P0-10/11/12/13 + P0-14：三种执行模式 + 提示词体系 + SQLite 会话管理 |
| M4-Py | P1 按需排期：Web 控制台、记忆、Skills、检索、headless/SDK 等 |

---

## 8. 待确认问题（需用户拍板）

| # | 问题 | 选项 / 建议 |
|---|------|-------------|
| Q1 | Python 版与 TS 版的长期关系？ | a) 双轨长期并行，各自演进（建议）；b) Python 版逐步替代 TS 版；c) Python 版定位为 SDK/嵌入式形态，TS 版保持主产品 |
| Q2 | SQLite 数据库与配置目录是否与 TS 版共用？ | **已拍板（2026-12-07）：配置文件与 TS 版不互通** → 采纳「完全隔离」：独立 DB `~/.delta-py/agent.db` + 独立配置目录 `~/.delta-py/` 与项目级 `.delta-py/`，Python 版不读写 TS 版 `~/.delta/` 与 `.delta/`（原建议 b「仅配置文件互通」作废；文件格式沿用 TS 版相同结构，便于人工迁移） |
| Q3 | Web 控制台策略？ | a) 复用 TS 版 Vue 构建产物，Python 版只重写后端 serve（省工但耦合）；b) 前后端都重写；c) Python 版先不做 Web（建议 P1 再定） |
| Q4 | 最低 Python 版本？ | 建议 ≥ 3.11（asyncio TaskGroup、性能提升）；若需 3.10 请明确 |
| Q5 | 包管理器是否采用 uv？是否沿用 monorepo 结构（uv workspace）？ | 建议 uv + workspace（对齐 pnpm monorepo 心智）；备选 poetry/pdm |
| Q6 | CLI 命令名与 PyPI 包名？ | `delta` 命令名沿用会与 TS 版安装冲突（二进制互踩）；候选：`delta-py` 或由配置切换 |
| Q7 | P0 范围确认：三种执行模式（Plan/Multi-Agent）是否必须在 MVP 交付？还是 MVP 仅 ReAct + 基建，Plan/Multi-Agent 后置到第二批？ | 影响里程碑排期约 30–40% 工作量 |
| Q8 | 异步模型取舍？ | 全异步 asyncio（Web/host 友好，建议）vs 同步内核 + 异步壳（CLI 简单）。影响存储层选型（aiosqlite vs sqlite3） |

---

## 9. 开放风险（供架构师评估）

| 风险 | 说明 |
|------|------|
| 行为对齐成本 | TS 版已大量交付（19 工具、多种模式、F-22~F-61 系列功能），逐功能对齐工作量大；建议以 P0 清单为验收边界，不承诺全量对齐 |
| Ink TUI → Textual | 确认卡、diff 渲染、流式光标等交互需重做，无法直接移植；交互细节需对照 F-36 设计文档 |
| Fake Provider 对齐风险 | TS 版 E2E 用 `DELTA_FAKE_PROVIDER` 脚本化假 Provider（scripted/error/burn）替代真实网络；Python 版可复用该机制约定与场景语义，但**剧情定义需在 Python 侧自行实现**，若场景覆盖不足或与 TS 版语义不一致，跨语言行为对齐测试将失效 |
| Key 加密兼容（v0.2 已消除） | 原风险「Python 版需兼容 TS 版密文才能读取其已有配置」随配置不互通拍板而消除；Python 版采用独立加密方案（随机 master key + AES-256-GCM，见设计文档 v1.1 K7），无需与 TS 版互解密 |
| 双版本并存混淆（v0.2 新增） | TS 版（`~/.delta/`）与 Python 版（`~/.delta-py/`）并存，用户可能混淆两套配置；配置不自动迁移，首次使用 Python 版需重新配置 Provider/MCP。建议提供一次性人工迁移指引文档（不做自动迁移，避免误写 TS 版目录） |
