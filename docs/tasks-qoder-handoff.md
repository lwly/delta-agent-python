# delta-agent Python 版 —— Qoder 逐任务开发执行文档

> 版本：v1.0 ｜ 日期：2026-12-07 ｜ 作者：架构师 高见远（Gao）
> 上游权威输入：`docs/design-python-rewrite.md`（v1.1）+ `docs/prd-python-rewrite.md`（v0.2）
> 本文档定位：**供 Qoder（AI 编码 IDE）逐任务独立开发使用**。内容从设计文档 v1.1 蒸馏并自包含，未引入任何新决策。
> 状态：待主理人确认后生效。

---

## 0. 文档头：目的与使用方法

### 0.1 目的

本仓库（`delta-agent-python/`）将由 Qoder 按任务逐个开发。Qoder 每次对话/会话的上下文有限，本文件将设计文档中的任务分解展开为**每个任务可独立、无歧义执行的工作单元**：

- 单个任务章节内包含该任务所需的全部背景（文件清单、接口签名、验收标准）；
- 跨任务共享的约定（事件模型、配置目录、编码规范等）统一收录在「全局共享知识」章节，**每次开工前必读**；
- 需要深挖细节时，通过「相关设计文档章节引用」回查 `docs/design-python-rewrite.md`（下称"设计文档"，引用格式 §N）。

### 0.2 使用方法（Qoder 每次会话的操作流程）

1. **只领一个任务**：每次会话只处理任务列表中的一个任务（T01–T08），不要跨任务混合开发。
2. **先读「全局共享知识」（本文件 §1）**：无论做哪个任务，§1 是必读前提，其中包含隔离红线与接口契约，违反即返工。
3. **核对依赖**：确认该任务「依赖」列中的前置任务已完成（见 §3 依赖图与 §5 索引表）。
4. **按交付内容实现**：严格按该任务的文件清单与职责要点实现；遇到「不做什么」清单中的项，直接跳过，不扩展。
5. **按验收标准自检**：完成后逐条执行验收清单（pytest / 冒烟命令 / 行为断言），全部通过才算完成。
6. **禁止越界**：不得修改 `docs/` 下的设计文档与 PRD；不得引入任务清单之外的依赖包；不得改密钥方案、事件模型、目录约定等已拍板决策。

---

## 1. 全局共享知识（每次会话必读）

### 1.1 项目定位（一段话）

delta-agent Python 版是对现有 TypeScript 项目 delta-agent 的技术栈重写：一个以 CLI 为核心入口的 AI Coding Agent，支持 ReAct / Plan-and-Execute / Multi-Agent 三种执行模式、4 家 LLM Provider 流式接入（SSE）、内置工具 + MCP 动态扩展工具、SQLite 会话存储、权限三档与路径沙箱。定位为**功能子集先行 + 双轨并行**：以 TS 版为功能蓝本与回归参照，行为对齐 TS 版但**配置与数据完全独立**（见 1.4）。里程碑：M1-Py（ReAct + 单 Provider + 11 工具 + 权限/沙箱端到端闭环，T01–T05）→ M2-Py（多 Provider + MCP + 并行完备，T06）→ M3-Py（Plan/Multi-Agent + 存储完备，T07）→ M4-Py（Web/headless/记忆/Skills 等 P1 批次，T08）。

### 1.2 技术栈与版本约定

| 项 | 约定 | 备注 |
|----|------|------|
| Python | **≥ 3.11**（硬性下限） | TaskGroup 是并行工具执行的结构化并发基础，禁用 3.10 及以下语法兼容写法 |
| 包管理 | **uv + uv workspace monorepo** | 根 `pyproject.toml` 声明 workspace 成员与共享 dev 依赖组；`uv.lock` 提交入库 |
| 数据校验/配置 | **pydantic ≥ 2** + pydantic-settings | 所有事件/配置/ToolCall schema 统一 pydantic v2 建模；序列化用 `model_dump(by_alias=True)` |
| LLM 接入 | **httpx + httpx-sse**，自研 Provider 抽象 | 不引入 LiteLLM；SSE `data:` 帧/`[DONE]`/CRLF 解析交给 httpx-sse |
| 存储 | **aiosqlite 直连 + 自研 migration runner** | 不用 ORM（SQLAlchemy 接口层已隔离，如用户偏好可后续切换）；WAL 模式 |
| CLI | **Typer + Rich** | M1 确认卡用 Rich Prompt 实现；Textual（完整 TUI）属 P1-19 / M4，**M1 不引入** |
| MCP | MCP 官方 Python SDK（`mcp` 包） | M2 引入（T06），M1 不需要 |
| Key 加密 | `cryptography`（AES-256-GCM）+ `keyring` | 详见 1.6 |
| Web host | FastAPI + sse-starlette + uvicorn | 仅 T08/M4 需要 |
| 测试 | pytest + pytest-asyncio + respx + pytest-cov | 详见 1.7 测试约定 |
| 质量门禁 | ruff + mypy | 全仓统一 lint/type gate，CI 双平台执行 |
| 包名/命令名 | PyPI 包名 `delta-agent-py`，CLI 命令 **`delta-py`**，模块名 `delta_agent_*` | 设计文档 K4，避免与 TS 版 `delta` 二进制互踩 |
| Agent 核心框架 | **自研循环**（不套 pydantic-ai / langgraph） | K8 已拍板；仅参考 pydantic-ai 的类型化事件风格，不引入依赖 |

### 1.3 仓库结构与依赖方向

uv workspace 四包（`packages/` 下），依赖方向**严格单向、禁止反向依赖**：

```
cli / host  →  core  →  shared
（shared 不依赖任何包；core 不感知 CLI 与 Web）
```

```
delta-agent-python/
├── pyproject.toml                     # workspace 根：成员声明、共享依赖组、ruff/mypy/pytest 配置
├── uv.lock
├── README.md
├── packages/
│   ├── shared/                        # delta-agent-shared —— 跨包类型/事件/协议
│   │   └── src/delta_agent_shared/    # events.py / types.py / config.py / errors.py
│   ├── core/                          # delta-agent-core —— Agent 核心
│   │   └── src/delta_agent_core/      # engine/ llm/ providers/ tools/ mcp/ prompts/ context/ session/ memory/ skills/ server/
│   ├── cli/                           # delta-agent-cli —— 命令 delta-py
│   │   └── src/delta_agent_cli/       # main.py commands/ repl.py confirm_card.py headless.py ui/
│   ├── host/                          # delta-agent-host —— serve 运行时（M4）
│   │   └── src/delta_agent_host/      # app.py sse.py static.py
│   └── web/                           # 前端（T08/M4 拍板后定形态）
├── tests/
│   ├── fixtures/                      # fake provider 剧情定义 + 厂商 SSE 分片用例
│   ├── unit/                          # 单测（engine/llm/tools/context/session 镜像分包）
│   └── e2e/                           # CLI 冒烟（DELTA_FAKE_PROVIDER + 隔离 HOME）
├── scripts/                           # fake provider 场景对齐脚本、发布脚本
└── .github/workflows/ci.yaml          # matrix：macos-latest + windows-latest
```

### 1.4 配置目录约定与隔离红线（⚠ 最高优先级红线）

配置目录**与 TS 版完全不互通**（2026-12-07 用户拍板，设计文档 K6 v1.1）。单一来源是 `packages/shared/src/delta_agent_shared/config.py` 的 `FILES` 常量：

- **用户级 `~/.delta-py/`**：`models.json`、`mcp.json`、`cron.json`、`agent.db`（独立 DB）、`secret.key`（Key 加密 master key，权限 0600）、`plugin-trust.json`（远期）
- **项目级 `<root>/.delta-py/`**：`agent.md`、`mcp.json`、`skills/`、`models.json`（Provider 覆盖）
- **🔴 隔离红线**：Python 版任何代码路径**不得读/写** TS 版的 `~/.delta/` 与项目级 `.delta/`。所有路径解析必须经过 `config.py`，禁止在业务代码里硬编码 `~/.delta` 或 `.delta` 字样路径。
- 文件**格式**沿用 TS 版相同结构（agent.md / mcp.json / skills / models.json 同名同格式），目的是便于对照文档与人工迁移，但两版目录互不感知。
- 覆盖顺序（提示词/配置）：内置 < 项目级 `.delta-py/` < 会话级；Identity 层 locked。

### 1.5 统一事件模型 / 错误码 / 命名约定（跨任务接口契约）

1. **事件模型**：`AgentEvent` / `StreamEvent` 字段名与语义**与 TS 版逐一对应**（TS `packages/shared/src/index.ts`）。pydantic 序列化统一 `model_dump(by_alias=True)`。CLI、host、引擎三方消费同一模型，**禁止私加事件类型**——新增先回写设计文档。
2. **错误处理**：`DeltaError` 基类 + `ProviderError` / `ToolError` / `SandboxError` / `BudgetExceededError` / `StorageError` 分层（`shared/errors.py`）。**工具失败不抛出中断主循环**，而是作为 Observation 回喂（对齐 TS 版自愈策略）。
3. **CLI 退出码 0–5**：协议定义在 `shared/errors.py`。骨架期（T05）仅占位 0（成功）/ 1（一般错误）；完整语义对齐 TS 版 F-29，属 P1-06（T08），实施前需对照 TS 版 `prd-f29`（设计文档 N5 待确认项）。
4. **命名约定**：模块/变量 snake_case；包名 `delta_agent_*`；内置工具名与 TS 版逐一相同（`read_file` … `ask_user`）；MCP 桥接工具名 `mcp__<server>__<tool>`；事件 type 用 snake_case 字符串字面量。
5. **存储约定**：SQLite 开启 WAL；migration 用 `PRAGMA user_version` 单调递增，每个迁移一个编号函数（DDL 直接翻译 TS 版 `migrations.ts` 的 SQL，编号从 1 重新起）；软删除统一 `deleted_at` 字段；**原始消息永不删除**（压缩只追加 compactions 记录）。
6. **异步约定**：全链路 asyncio；工具 `execute` 为 async；禁止在 core 内启动新事件循环；CLI/host 各自拥有唯一入口 `asyncio.run()`；取消传播用 `asyncio.Event` / `Task.cancel`（对齐 TS AbortSignal 语义）。
7. **MVP 11 内置工具清单（已确认）**：`read_file` `write_file` `edit_file` `list_dir` `glob_search` `grep_search` `run_command` `run_tests` `web_fetch` `todo_write` `ask_user`（19 工具减去后续里程碑的 8 个：load_skill/unload_skill/save_memory/recall_memory/task/task_output/dispatch_task/task_status）。

### 1.6 Key 加密方案（已拍板，不做 TS 版兼容）

- **首次运行生成 32 字节随机 master key**，存 `~/.delta-py/secret.key`（文件权限 0600）。
- `models.json` 中密文格式：`enc:v1:<iv>:<tag>:<data>`（各段 base64，**无 salt 段**）。
- 加密算法 AES-256-GCM（`cryptography` 库）。
- 系统 `keyring`（macOS Keychain / Windows Credential Manager）可用时优先存钥匙串，文件加密兜底。
- **明确不做**：TS 版密文互解密、scrypt 派生、platformMachineId 收集、legacy secret 遍历。副作用：TS 版已配置的 API Key 不自动迁移，Python 版首次使用需重新录入。

### 1.7 编码规范与测试约定

- **类型注解**：全部公共函数/方法带完整类型注解；mypy 严格模式全仓通过（dev 依赖：`ruff` + `mypy`）。
- **asyncio**：见 1.5-6；并发原语约定——工具并行 TaskGroup、write 互斥 per-file `asyncio.Lock` 表、`run_command` 全局并发 `asyncio.Semaphore(≤2)`、断流重试指数退避 ×3。
- **日志**：统一 `logging` + 包级 logger（`delta_agent_core.llm` 等）；不 print 到 stdout（stdout 属于 CLI 渲染/JSON 输出契约）。
- **测试约定**：
  - **Fake Provider 机制**（跨语言对齐核心手段）：环境变量 `DELTA_FAKE_PROVIDER` 注入脚本化假 Provider，取值 `scripted`（脚本剧情）/ `error`（报错路径）/ `burn`（预算烧耗）/ 空（无 Provider）；配合隔离 HOME（HOME/USERPROFILE 指向临时目录）实现零网络零密钥。Python 版实现**同名环境变量与相同取值语义**，scripted 剧情定义自带于 `tests/fixtures/`。
  - 单测层厂商 SSE 分片：respx 自录分片用例（含乱序/截断/坏 JSON），沉淀 `tests/fixtures/`。
  - 引擎测试：Mock LLM 脚本化响应（正常/工具失败/死循环/预算耗尽）+ 事件流快照断言。
  - 沙箱测试：`../`、软链接、绝对路径逃逸用例必须全拒绝。
  - CI：macos + windows matrix 双平台跑同一套单测与 CLI 冒烟。M1 验收以 macOS 为主，Windows 为 CI 门禁不阻塞发布。
- **文档注释**：每个新模块 docstring 需标注「本模块的 X 指的是…不是…」锚点注释格式，术语与 TS 版 `architecture-glossary.md` 对齐。

---

## 2. 任务列表（T01–T15）

> T01–T05 为 M1-Py 的可直接开工任务；T06–T08 为 M2/M3/M4 粗粒度阶段任务，T09–T15 为 M4-Py 后续批次（P1-07~24，2026-12-08 用户拍板 7 批方案）。各批次开工前需再分解（届时产出对应批次的细化章节，追加于本文档）。

---

### T01 项目基础设施 + shared 协议层

- **任务编号**：T01 ｜ **名称**：项目基础设施 + shared 协议层
- **里程碑**：M1-Py ｜ **依赖**：无（首个任务）｜ **建议执行顺序**：1
- **目标**：搭起 uv workspace 四包骨架，并交付 shared 包的统一事件模型、类型、配置路径约定与错误契约。

**交付内容**（新建文件清单）：

| 文件（相对路径） | 职责要点 |
|---|---|
| `pyproject.toml` | workspace 根：`[tool.uv.workspace]` members 声明 `packages/*`；共享 dev 依赖组（pytest/pytest-asyncio/respx/pytest-cov/ruff/mypy）；ruff、mypy、pytest 统一配置 |
| `uv.lock` | `uv lock` 生成产物，提交入库 |
| `packages/shared/pyproject.toml` | 包 `delta-agent-shared`，模块 `delta_agent_shared`，仅依赖 pydantic ≥ 2、pydantic-settings |
| `packages/core/pyproject.toml` | 包 `delta-agent-core`，依赖 shared + httpx/httpx-sse/pydantic/aiosqlite/cryptography/keyring |
| `packages/cli/pyproject.toml` | 包 `delta-agent-cli`，依赖 core + typer/rich；entry point：`delta-py = delta_agent_cli.main:app` |
| `packages/host/pyproject.toml` | 包 `delta-agent-host`，依赖 core（fastapi 等可先声明不装或按 M4 再加，依赖方向 core→shared 遵守） |
| `packages/shared/src/delta_agent_shared/events.py` | `StreamEvent` / `AgentEvent` pydantic 模型，字段与 TS 版逐一对应（见下方签名） |
| `packages/shared/src/delta_agent_shared/types.py` | `Message` / `ToolCall` / `ToolResult` / `Usage` / `UsageSummary` / `RunContext` / `EngineMode` / `SessionKind` / `ToolSpec` / `GenParams` / `ModelInfo` |
| `packages/shared/src/delta_agent_shared/config.py` | `~/.delta-py/` 与 `.delta-py/` 路径与文件名**唯一来源**（`FILES` 常量 + 路径解析函数）；隔离红线实现点 |
| `packages/shared/src/delta_agent_shared/errors.py` | `DeltaError` 基类 + 分层子类 + CLI 退出码 0–5 契约（骨架期 0/1） |
| `.github/workflows/ci.yaml` | matrix macos-latest + windows-latest；`uv sync` → ruff → mypy → pytest |
| `tests/unit/shared/` | 事件模型序列化（by_alias）、错误分层、config 路径断言（含**不指向 `~/.delta`** 的负向断言） |
| `scripts/fake-provider-scenes.py` | `DELTA_FAKE_PROVIDER` 场景定义对齐脚本（scripted/error/burn/空），对齐 TS 版 `e2e/cli/e2e-cli.mjs` 语义 |

**关键数据结构/接口签名**（实现基准，pydantic v2）：

```python
# events.py —— 字段名与 TS packages/shared/src/index.ts 逐一对应
class StreamEvent(BaseModel):
    type: Literal["text_delta", "thinking_delta", "tool_call_delta",
                  "tool_call_done", "usage", "done", "error"]
    text: str | None = None
    index: int | None = None
    id: str | None = None
    name: str | None = None
    args_delta: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

class AgentEvent(BaseModel):
    type: Literal["text_delta", "thinking_delta", "tool_call_start", "tool_result",
                  "confirm_request", "budget_warning", "compact_start", "compact_done",
                  "usage_summary", "error", "done"]
    turn: int | None = None
    call: ToolCall | None = None
    result: ToolResult | None = None
    used_pct: float | None = None
    usage: UsageSummary | None = None
    error: AgentError | None = None

# types.py
EngineMode = Literal["react", "plan_execute", "multi_agent"]   # 外部 CLI 传参可用 react/plan-execute/multi-agent
SessionKind = Literal["interactive", "headless", "cron"]
class Message(BaseModel): role: str; content: str
class ToolCall(BaseModel): id: str; name: str; arguments: str          # arguments 为 JSON 字符串
class ToolResult(BaseModel): call_id: str; ok: bool; output: str; error: str | None = None
class UsageSummary(BaseModel): input_tokens: int; output_tokens: int; cost: float
class RunContext(BaseModel): session_id: str; project_id: str; mode: EngineMode; max_turns: int = 50

# config.py —— 隔离红线实现点
class ConfigDirs:                     # 全部基于 ~/.delta-py 与 <root>/.delta-py
    user_dir() -> Path; project_dir(root: Path) -> Path
    db_path() -> Path                 # ~/.delta-py/agent.db
    secret_key_path() -> Path         # ~/.delta-py/secret.key
FILES: dict[str, str]                 # models.json / mcp.json / cron.json / agent.md / skills / secret.key 等

# errors.py
class DeltaError(Exception): code: str; message: str
class ProviderError(DeltaError): ...
class ToolError(DeltaError): ...
class SandboxError(DeltaError): ...
class BudgetExceededError(DeltaError): ...
class StorageError(DeltaError): ...
EXIT_OK = 0; EXIT_GENERIC_ERROR = 1   # 2–5 语义属 P1-06，骨架期占位
```

**不做什么**：
- 不实现任何 LLM/工具/引擎/存储逻辑（那是 T02–T05）；
- 不引入 fastapi/typer 等各包业务依赖的锁定版本之外的新包；
- 不实现退出码 2–5 的具体语义（仅占位常量）；
- 不写 README（属 T05）；
- 不做 TS 版 `~/.delta/` 的任何读取或迁移逻辑。

**验收标准**：
1. `uv sync` 成功，四包均可在 workspace 内互相 import（依赖方向正确：shared 无反向依赖）。
2. `uv run pytest tests/unit/shared/` 全绿：StreamEvent/AgentEvent `model_dump(by_alias=True)` 快照断言通过；config 路径断言为 `~/.delta-py/` 且**负向断言**路径字符串不含 `/.delta/`。
3. `uv run ruff check . && uv run mypy packages/shared` 通过。
4. `python -c "from delta_agent_shared.errors import EXIT_OK"`（或等价 import 冒烟）通过。
5. CI 配置本地干跑（`act` 可选）：至少确认 yaml 语法与 matrix 声明正确。

**设计文档章节引用**：§2（仓库结构）、§3 类图 shared 段、§7-1/2/3/4、§1.3 K4/K6、§6 T01 行。

---

### T02 LLM 接入层：SSE + Provider + 配置/Key 管理

- **任务编号**：T02 ｜ **里程碑**：M1-Py ｜ **依赖**：T01 ｜ **建议执行顺序**：2（可与 T03 并行）
- **目标**：交付 httpx-sse 流式封装、ToolCall 分片累积解析、Anthropic Provider（MVP 主力）+ OpenAI 兼容实现框架、ProviderRegistry 与 KeyStore。

**交付内容**：

| 文件（相对路径，均在 `packages/core/src/delta_agent_core/` 下） | 职责要点 |
|---|---|
| `llm/provider.py` | `LLMProvider` 抽象基类 + `ChatRequest` / `ModelInfo` 定义 |
| `llm/sse.py` | `SseClient`：httpx-sse 封装，`data:` 帧/`[DONE]`/CRLF 解析；断流重试指数退避 ×3 |
| `llm/toolcall_accum.py` | `ToolCallAccumulator`：按 index 累积 arguments 分片 + done 统一 JSON 校验 + 宽松修复兜底（对齐 TS 版 F-05 已验证算法，语义等价重写） |
| `llm/providers/anthropic.py` | `AnthropicProvider`：`content_block_delta` → StreamEvent 归一化（MVP 全量实现） |
| `llm/providers/openai_compat.py` | `OpenAICompatProvider`：`tool_calls[].function.arguments` 分片归一化；M1 为通用实现框架（DeepSeek/Qwen 参数化属 T06） |
| `llm/providers/__init__.py` | Provider 注册出口 |
| `providers/registry.py` | `ProviderRegistry`：CRUD / 启停排序 / 连通性测试（列模型 + 1-token 探测策略）/ `resolve()` 创建 LLMProvider；持久化 `~/.delta-py/models.json` |
| `providers/keystore.py` | `KeyStore`：keyring 优先 + 随机 master key `~/.delta-py/secret.key`（0600）+ AES-256-GCM 文件加密，密文格式 `enc:v1:<iv>:<tag>:<data>`；**不做 TS 版互操作** |
| `tests/unit/llm/` | respx 自录厂商 SSE 分片用例（正常/乱序/截断/坏 JSON）；registry/keystore 单测（临时 HOME 隔离） |
| `tests/fixtures/`（追加） | SSE 分片 fixture 文件 |

**关键接口签名**：

```python
class LLMProvider(ABC):
    provider_id: str
    def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]: ...
    def list_models(self) -> list[ModelInfo]: ...
    def estimate_tokens(self, messages: list[Message]) -> int: ...

class SseClient:
    async def stream(self, url: str, headers: dict[str, str],
                     body: dict) -> AsyncIterator[StreamEvent]: ...
    # 断流重试：指数退避 ×3

class ToolCallAccumulator:
    _buf: dict[int, _AccumBuf]
    def ingest(self, ev: StreamEvent) -> list[ToolCall]: ...   # 返回本批完成的 ToolCall
    def finalize(self) -> list[ToolCall]: ...                   # 统一 JSON 校验 + 宽松修复兜底

class ProviderRegistry:
    def list(self) -> list[ProviderConfig]: ...
    def upsert(self, cfg: ProviderConfig, key: str | None = None) -> None: ...
    def remove(self, id: str) -> None: ...
    async def test(self, id: str) -> TestResult: ...            # 连通性：列模型 + 1-token 探测
    def resolve(self, id: str) -> LLMProvider: ...

class KeyStore:
    def get(self, id: str) -> str: ...
    def set(self, id: str, key: str) -> None: ...
    # keyring 可用 → 钥匙串；否则 master key + AES-256-GCM 文件
```

**不做什么**：
- 不做 DeepSeek/Qwen 的参数化配置（T06）；不接入 MCP（T06）；
- 不实现引擎调用链（引擎消费 Provider 属 T04）；
- 不做 TS 版密文解密/scrypt/legacy 遍历（已拍板取消）；
- 不引入 LiteLLM。

**验收标准**：
1. `uv run pytest tests/unit/llm/` 全绿：respx 回放 SSE 分片（含**乱序、截断、坏 JSON** 三类用例），`ToolCallAccumulator.finalize()` 产出合法 ToolCall 或触发宽松修复，断言与预期一致。
2. Anthropic 分片归一化用例：`content_block_delta` → `text_delta` / `tool_call_delta` / `usage` 事件字段快照断言通过。
3. KeyStore 单测（临时 HOME）：首次调用生成 `secret.key` 且权限 0600；set→get 往返一致；密文前缀 `enc:v1:`；无 keyring 环境走文件加密路径。
4. ProviderRegistry upsert 后 `~/.delta-py/models.json`（临时目录）落盘格式与 TS 版结构同名同格式；`test()` 在 respx mock 下返回 TestResult。
5. ruff + mypy 通过；隔离红线自检：全文件 grep 无 `~/.delta/`（非 `-py`）读写路径。

**设计文档章节引用**：§1.1 D1/D2、§1.2（httpx-sse 行）、§1.3 K7、§3 类图 llm/providers 段、§7-1/6、§6 T02 行。

---

### T03 工具体系 + 权限三档 + 路径沙箱

- **任务编号**：T03 ｜ **里程碑**：M1-Py ｜ **依赖**：T01（**可与 T02 并行**）｜ **建议执行顺序**：2'（并行组）
- **目标**：交付 AgentTool 抽象、ToolRegistry 并行执行骨架（write 互斥 / run_command 信号量）、PermissionGateway 三档权限、PathSandbox 路径沙箱，以及 MVP 11 个内置工具。

**交付内容**：

| 文件（相对路径，均在 `packages/core/src/delta_agent_core/tools/` 下） | 职责要点 |
|---|---|
| `base.py` | `AgentTool` 抽象（name/description/schema/Danger 档位/execute）+ `ToolContext` + Danger 枚举 `safe|confirm|yolo_only` |
| `registry.py` | `ToolRegistry`：登记（内置 + 后续 MCP 统一入口）/ `execute_all` 并行执行；write 类按文件 per-file `asyncio.Lock` 互斥；`run_command` 全局 `asyncio.Semaphore(2)`（P0-09 机制 M1 落地骨架） |
| `permissions.py` | `TOOL_CAPABILITY` 能力档映射 + `PermissionGateway.check()` + `request_confirm()` 挂起-恢复事件协议（CLI/Web 共用） |
| `sandbox.py` | `PathSandbox`：`resolve + realpath` 后强制 within-root；软链接逃逸防护；`command_allowlist()` 危险命令白名单 |
| `builtin/__init__.py` | 11 工具注册出口（`register_builtins(registry)`） |
| `builtin/read_file.py` `write_file.py` `edit_file.py` `list_dir.py` `glob_search.py` `grep_search.py` `run_command.py` `run_tests.py` `web_fetch.py` `todo_write.py` `ask_user.py` | 每工具一个文件：schema 定义 + async execute + Danger 档位标注；grep_search 运行时探测系统 ripgrep、缺失时 Python 纯实现兜底（设计文档 N2 推荐方案 b） |
| `tests/unit/tools/` | 并行执行/互斥/信号量单测；权限三档决策单测；沙箱逃逸用例（`../`、软链接、绝对路径必须全拒绝） |

**关键接口签名**：

```python
class AgentTool(ABC):
    name: str; description: str; schema: JsonSchema
    danger: Literal["safe", "confirm", "yolo_only"]
    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult: ...

class ToolContext(BaseModel):
    session_id: str; project_id: str
    abort: asyncio.Event            # 取消传播，对齐 TS AbortSignal

class ToolRegistry:
    def register_builtins(self) -> None: ...
    def attach_mcp(self, cfg: McpServerConfig) -> None: ...      # M1 预留签名，不实现
    async def execute_all(self, calls: list[ToolCall]) -> list[ToolResult]:
        ...  # TaskGroup 并行；write 按 per-file Lock；run_command 经 Semaphore(2)
    _file_locks: dict[str, asyncio.Lock]; _cmd_sem: asyncio.Semaphore

class PermissionGateway:
    TOOL_CAPABILITY: dict[str, CapabilityRule]
    def check(self, tool: AgentTool, args: dict, ctx: ToolContext) -> Decision: ...
    async def request_confirm(self, call: ToolCall) -> ConfirmResult:
        ...  # 挂起事件 → 等待 CLI/Web 恢复；三档：plan 只读 / default 写需确认 / yolo 双重开启

class PathSandbox:
    def assert_inside(self, root: Path, path: Path) -> None: ...  # resolve+realpath，逃逸抛 SandboxError
    def command_allowlist(self, cmd: str) -> bool: ...
```

**不做什么**：
- 不实现 MCP 桥接（`attach_mcp` 仅留签名，实现属 T06）；
- 不做容器级沙箱（Seatbelt/Docker 属 P1-07/T08）；
- 不实现确认卡的终端 UI（Rich 渲染属 T05 `confirm_card.py`），本任务只交付挂起-恢复事件协议；
- 不做 19 工具中后置的 8 个工具（load_skill/unload_skill/save_memory/recall_memory/task/task_output/dispatch_task/task_status）。

**验收标准**：
1. `uv run pytest tests/unit/tools/` 全绿，至少覆盖：
   - 并行执行：同轮多 tool_call 并行返回；同文件两次 write 串行（互斥）；并发 run_command 上限 2（信号量断言）。
   - 权限：plan 档拒绝一切写工具；default 档 write 触发 confirm_request；yolo 档需双重开启标志。
   - 沙箱：`../` 逃逸、软链接指向根外、绝对路径越界三类用例**全部抛 SandboxError**。
2. 11 个内置工具全部可注册且 schema 可 JSON 序列化（供后续 Provider tools 参数使用）。
3. 工具 execute 抛异常时不向上传播中断——错误被封装为 `ToolResult(ok=False)`（自愈策略约定，供 T04 引擎回喂）。
4. ruff + mypy 通过；grep_search 无系统 ripgrep 环境下走 Python 兜底路径（单测模拟）。

**设计文档章节引用**：§1.1 D3/D5、§3 类图 tools 段、§4.1 时序①（GW/TR 交互）、§7-4/7、§6 T03 行、§8 N2/N3。

---

### T04 ReAct 引擎 + 预算/压缩 + 提示词组装

- **任务编号**：T04 ｜ **里程碑**：M1-Py ｜ **依赖**：T02、T03 ｜ **建议执行顺序**：3
- **目标**：交付 ReactEngine 主循环（Thought→Action→Observation）、BudgetManager、ContextCompressor、PromptAssembler（L1–L7 + 三级覆盖）与 EngineHub 骨架。

**交付内容**：

| 文件（相对路径，均在 `packages/core/src/delta_agent_core/` 下） | 职责要点 |
|---|---|
| `engine/react.py` | `ReactEngine` 主循环：每轮轮前预算检查 → PromptAssembler 组装 → Provider chat（SSE）→ ToolCallAccumulator → 无 tool_calls 则文本终止 / 有则 PermissionGateway 校验 + ToolRegistry.execute_all → 压缩检查；异常自愈重试（上限可配）；工具失败作为 Observation 回喂不中断 |
| `engine/hub.py` | `EngineHub`：按 EngineMode 分派；M1 仅 react 一路真实实现，预留 plan_execute / multi_agent 分派契约 |
| `engine/mode_prompt.py` | 模式提示词段（EngineMode 对齐 TS engine/mode-prompt.ts；M1 实现 react 段，另两模式占位） |
| `context/budget.py` | `BudgetManager`：会话级默认 200k tokens / ¥5；`check()` 轮前检查返回 GuardResult；`record()` 累加 UsageDelta；耗尽优雅终止输出摘要 |
| `context/compressor.py` | `ContextCompressor`：tokens ≥ 80% 窗口触发、目标压到 55%、保留系统提示词 + 最近 6 轮原文 + 滚动摘要；**原始消息永不删除**（只追加 compactions 记录） |
| `context/token_est.py` | `TokenEstimator`：估算口径——中文 1 token/字、英文 3 chars/token |
| `prompts/assembler.py` | `PromptAssembler`：L1–L7 有序组装 + 静态段 hash 缓存（`static_cache`） |
| `prompts/layers.py` | 七层：Identity / Environment / Project / Tools / Skills / Memory / Session（M1 Skills/Memory 层占位实现） |
| `prompts/overrides.py` | `OverrideResolver`：三级覆盖 内置 < 项目 `.delta-py/` < 会话级；**Identity 层 locked 不可覆盖** |
| `tests/unit/engine/` | Mock LLM 脚本化响应（正常 / 工具失败 / 死循环 / 预算耗尽）+ 事件流快照断言 |
| `tests/unit/context/` | 预算阈值、压缩触发 80%/目标 55%/保留 6 轮断言 |
| `tests/unit/prompts/` | 分层顺序、静态段缓存命中、三级覆盖优先级、Identity locked 负向用例 |

**关键接口签名**：

```python
class AgentEngine(ABC):
    def run(self, input: RunInput, ctx: RunContext) -> AsyncIterator[AgentEvent]: ...

class ReactEngine(AgentEngine):
    # 依赖注入：PromptAssembler / LLMProvider / ToolRegistry / PermissionGateway
    #           / BudgetManager / ContextCompressor / ToolCallAccumulator 工厂
    max_turns: int = 50
    heal_retries: int                     # 异常自愈重试上限，可配

class EngineHub:
    def dispatch(self, mode: EngineMode, input: RunInput,
                 ctx: RunContext) -> AsyncIterator[AgentEvent]: ...

class BudgetManager:
    token_budget: int = 200_000; cost_budget: float = 5.0
    def check(self, ctx: RunContext) -> GuardResult: ...   # 轮前检查
    def record(self, u: UsageDelta) -> None: ...

class ContextCompressor:
    trigger_pct: float = 0.80; target_pct: float = 0.55; keep_recent_turns: int = 6
    async def maybe_compact(self, session) -> CompactResult: ...

class PromptAssembler:
    _layers: list[PromptLayer]; _static_cache: dict[str, str]
    def assemble(self, overrides: OverrideSet) -> SystemPrompt: ...

class OverrideResolver:
    def resolve(self, builtin, project, session) -> OverrideSet: ...
    # Identity 层 locked：任何覆盖尝试被拒绝
```

**不做什么**：
- 不实现 PlanExecute / MultiAgent 引擎（T07；Hub 仅留分派契约与明确报错）；
- 不做会话持久化（SessionStore 属 T05；本任务引擎测试用内存 mock）；
- 不做记忆提炼与 Skills 加载的真实逻辑（layers 占位）；
- 不做 CLI 渲染。

**验收标准**：
1. `uv run pytest tests/unit/engine/` 全绿：Mock LLM 四类剧情（正常文本终止 / 工具调用成功 / 工具失败回喂自愈 / 预算耗尽优雅终止）事件流快照断言全部通过。
2. 事件流顺序断言：一轮内 `budget_warning`（仅超限时）→ text/thinking/tool_call 事件 → tool_result → compact 事件（仅触发时）→ done(usage)。
3. 预算/压缩单测：80% 触发、55% 目标、最近 6 轮原文保留、compactions 追加且 messages 原始行不变。
4. 提示词单测：L1–L7 顺序稳定；同一静态段二次 assemble 命中 hash 缓存；项目级覆盖压过内置；Identity 层覆盖尝试抛错。
5. `EngineHub.dispatch(mode="react")` 端到端跑通 Mock LLM；`mode="plan_execute"` 返回明确「未实现」DeltaError。
6. ruff + mypy 通过。

**设计文档章节引用**：§3 类图 engine/context/prompts 段、§4.1 时序①、§7-1/2/3、§1.3 K9、§6 T04 行。

---

### T05 CLI 入口 + 会话持久化 + M1 集成验收

- **任务编号**：T05 ｜ **里程碑**：M1-Py ｜ **依赖**：T04 ｜ **建议执行顺序**：4（M1 收口）
- **目标**：交付 `delta-py` CLI（chat/resume/models）、REPL 与 Rich 确认卡、aiosqlite 会话存储 + migration、SessionService，并完成 **M1-Py 端到端集成验收**。

**交付内容**：

| 文件（相对路径） | 职责要点 |
|---|---|
| `packages/cli/src/delta_agent_cli/main.py` | Typer 入口（`app = typer.Typer()`），注册 chat/resume/models 命令；唯一 `asyncio.run()` 入口 |
| `packages/cli/src/delta_agent_cli/repl.py` | 交互式 REPL：Rich 流式渲染 + 斜杠命令骨架（`/plan` `/search` 等占位） |
| `packages/cli/src/delta_agent_cli/confirm_card.py` | Rich Prompt 确认卡：允许/拒绝/编辑参数；对接 PermissionGateway 挂起-恢复协议 |
| `packages/cli/src/delta_agent_cli/headless.py` | headless 单发模式 `--json` 骨架（P1-06 完整协议属 T08；退出码用 0/1 占位） |
| `packages/cli/src/delta_agent_cli/commands/{chat,resume,models}.py` | `delta-py chat`（含一次性任务）、`delta-py resume`（恢复历史会话）、`delta-py models`（Provider 列表/添加/测试，对接 ProviderRegistry） |
| `packages/cli/src/delta_agent_cli/ui/renderer.py` | 流式渲染器：text_delta/thinking_delta 增量渲染、diff 彩色 |
| `packages/core/src/delta_agent_core/session/db.py` | aiosqlite 连接管理 + WAL + 事务封装 |
| `packages/core/src/delta_agent_core/session/migrations.py` | `MigrationRunner`：`PRAGMA user_version` 版本化迁移，编号从 1 起，DDL 翻译 TS 版 `migrations.ts` |
| `packages/core/src/delta_agent_core/session/store.py` | `SessionStore`：projects/sessions/messages/compactions/usage 五表 CRUD + 软删除（deleted_at）+ `soft_delete/restore/purge` |
| `packages/core/src/delta_agent_core/session/service.py` | `SessionService`：`open_session / send / resume`（core↔host 共享接口；send 内部调 EngineHub.dispatch） |
| `tests/unit/session/` | migration 版本推进、五表 CRUD、软删除/恢复、WAL 断言 |
| `tests/e2e/cli/` | CLI 冒烟：`DELTA_FAKE_PROVIDER=scripted/error/burn` + 隔离 HOME，零网络零密钥（对齐 TS 版 e2e-cli.mjs 机制） |
| `README.md` | 安装（pipx/uvx）、`~/.delta-py/` 配置说明、快速开始 |

**关键接口签名**：

```python
# session 层
class MigrationRunner:
    async def current_version(self, db) -> int: ...        # PRAGMA user_version
    async def apply_all(self, db) -> None: ...             # 顺序执行编号迁移

class SessionStore:
    async def create_project(self, name: str) -> ProjectRow: ...
    async def list_sessions(self, project_id: str) -> list[SessionRow]: ...
    async def append_message(self, session_id: str, msg: Message) -> None: ...
    async def list_messages(self, session_id: str) -> list[Message]: ...
    async def append_usage(self, session_id: str, u: UsageSummary) -> None: ...
    async def soft_delete(self, kind: str, id: str) -> None: ...   # deleted_at
    async def restore(self, kind: str, id: str) -> None: ...
    async def purge(self, kind: str, id: str) -> None: ...

class SessionService:                                       # core↔host 共享接口
    async def open_session(self, project_id: str, session_id: str | None = None) -> SessionHandle: ...
    def send(self, session_id: str, input: RunInput) -> AsyncIterator[AgentEvent]: ...
    async def resume(self, session_id: str) -> SessionHandle: ...  # 历史恢复进上下文

# CLI 层
# main.py: app = typer.Typer()；命令 chat/resume/models；唯一 asyncio.run()
# confirm_card.py: async def render_and_wait(req: ConfirmRequest) -> ConfirmResult
```

**不做什么**：
- 不做 headless 完整退出码协议（2–5 语义与结构化输出属 T08/P1-06）；
- 不做 Web host / SessionHub（T07/T08）；
- 不做 PlanTaskStore（tasks 表属 T07）；
- 不做 TUI（Textual 属 M4/P1-19），确认卡保持 Rich Prompt 形态；
- 不做自动配置迁移工具（双版本并存仅提供 README 迁移指引）。

**验收标准（= M1-Py 验收）**：
1. `uv run pytest tests/unit/session/` 全绿：空库迁移到最新版本；重复运行幂等；五表 CRUD 与软删除→恢复→purge 行为断言；`PRAGMA journal_mode` 为 wal。
2. **E2E 冒烟**（隔离 HOME + `DELTA_FAKE_PROVIDER`）：
   - `DELTA_FAKE_PROVIDER=scripted delta-py chat "任务"` → 全程零网络完成，输出 scripted 剧情 results，退出码 0；
   - `DELTA_FAKE_PROVIDER=error …` → 报错路径走通，退出码 1；
   - `DELTA_FAKE_PROVIDER=burn …` → 预算耗尽优雅终止并输出摘要；
   - 会话落库于 `<隔离HOME>/.delta-py/agent.db`，**负向断言**该 HOME 下不存在 `.delta/` 目录被创建；
   - `delta-py resume` 能恢复上条会话并继续 scripted 剧情。
3. 确认卡流：default 档 write_file 触发 Rich 确认卡，选「允许」后工具执行、选「拒绝」后 Observation 回喂继续。
4. `delta-py models add/list/test` 对 respx mock Provider 走通（连通性测试）。
5. `uv build` 产出 wheel；`pipx install` 或 `uvx delta-agent-py` 安装验证命令可用（P0-17）。
6. 全仓 `uv run pytest && uv run ruff check . && uv run mypy packages` 通过。

**设计文档章节引用**：§2（cli/session 目录）、§3 类图 session 段、§4.1 时序①（CLI participant 交互）、§7-2/3/5/6、§6 T05 行、§8 N5/N6。

---

### T06（M2-Py 粗粒度）多 Provider 补全 + MCP + 并行工具完备

- **任务编号**：T06 ｜ **里程碑**：M2-Py ｜ **依赖**：T05 ｜ **建议执行顺序**：5
- **目标**：4 家 Provider 全量交付、MCP 官方 SDK 接入（stdio + SSE）、并行工具执行完备化。

**交付内容**（粗粒度；开工前按本节边界再分解）：

| 文件（相对路径，均在 `packages/core/src/delta_agent_core/` 下） | 职责要点 |
|---|---|
| `llm/providers/openai_compat.py` | DeepSeek/Qwen 参数化补全（base_url/model 映射） |
| `providers/registry.py` | 补测：四家连通性测试差异核验（N7：各家 /models 端点差异） |
| `mcp/manager.py` | `McpManager`：连接生命周期（官方 `mcp` SDK）、断线重连 ×3、不可用摘除 |
| `mcp/bridge.py` | `McpToolBridge`：MCP 工具 → AgentTool，命名 `mcp__<server>__<tool>` |
| `tools/registry.py` | 并行执行完备化：多 call 并行 + write 互斥 + run_command 上限全量测试补齐 |
| `tests/unit/llm/`（追加） | openai/deepseek/qwen SSE 分片回放用例 |
| `tests/unit/mcp/`（新建） | stdio 子进程 mock、重连、摘除、桥接命名断言 |

CLI 侧配套：`mcp add/list/remove` 命令（配置落 `~/.delta-py/mcp.json`）。

**关键接口签名**：

```python
class McpManager:
    _clients: dict[str, McpClient]
    async def connect(self, cfg: McpServerConfig) -> None: ...
    def register_into(self, registry: ToolRegistry) -> None: ...
    async def reconnect(self, server_id: str) -> None: ...     # ×3 后摘除

class McpToolBridge(AgentTool):
    name: str   # mcp__<server>__<tool>
    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult: ...  # 委托 client
```

**不做什么**：不做 Plan/Multi-Agent（T07）；不做 Web/SSE host（T08）；不改事件模型（新增事件类型需先回写设计文档）。

**验收标准**：
1. DeepSeek/Qwen respx SSE 分片回放用例通过（含 tool_calls 分片乱序/坏 JSON）。
2. MCP：mock stdio server 场景下 `mcp add` → 连接 → 工具以 `mcp__*` 名注册进 ToolRegistry → 执行返回结果；断线重连 ×3 后摘除并有事件提示。
3. 并行完备测试：单轮 5+ tool_call 并行，含混合 write/read/run_command，互斥与上限断言全绿。
4. `DELTA_FAKE_PROVIDER` E2E 冒烟在 MCP attach 场景下回归通过。

**设计文档章节引用**：§1.1 D2/D3、§3 类图 mcp 段、§7-4、§6 T06 行、§8 N7。

---

### T07（M3-Py 粗粒度）Plan-Execute + Multi-Agent + 存储完备

- **任务编号**：T07 ｜ **里程碑**：M3-Py ｜ **依赖**：T06 ｜ **建议执行顺序**：6
- **目标**：交付 PlanExecuteEngine（Planner DAG + 拓扑分层并行）、MultiAgentEngine（编排器/Worker Pool/检查者）、PlanTaskStore 与 SessionHub 收口。

**交付内容**（粗粒度；开工前再分解）：

| 文件（相对路径，均在 `packages/core/src/delta_agent_core/` 下） | 职责要点 |
|---|---|
| `engine/plan_execute.py` | `PlanExecuteEngine`：Planner DAG + 拓扑分层并行执行 |
| `engine/multi_agent.py` | `MultiAgentEngine`：编排器 / Worker Pool（竞争领取）/ 检查者闭环 |
| `engine/mode_prompt.py` | 补全 plan_execute / multi_agent 两段模式提示词 |
| `session/tasks.py` | `PlanTaskStore`：tasks 表 + 状态机 `queued→running→completed|failed|canceled`、租约/心跳。**红线：与未来 worker_tasks 表禁止合并**（glossary §3/§4） |
| `session/{store,migrations}.py` | 扩展表迁移 |
| `server/hub.py` | `SessionHub`：运行中会话注册表 + 事件扇出（M3 起会话库收口，供 host 消费） |
| `tests/unit/engine/`（追加） | 两引擎脚本化剧情 + 事件流快照；DAG 并行分层断言 |
| `tests/unit/session/`（追加） | tasks 状态机、租约/心跳、孤儿处理 |

CLI 侧配套：`--mode react/plan-execute/multi-agent` 三模式全通。

**关键接口签名**：

```python
class PlanTaskStore:
    async def create(self, node: PlanNode) -> str: ...
    async def claim(self, worker_id: str) -> PlanNode | None: ...   # 竞争领取 + 租约
    async def transition(self, id: str, to: TaskStatus) -> None: ...
    # TaskStatus = Literal["queued","running","completed","failed","canceled"]

class SessionHub:
    def register(self, handle: SessionHandle) -> None: ...
    def fanout(self, session_id: str) -> AsyncIterator[AgentEvent]: ...
```

**不做什么**：不做 worker_tasks 表（P1-16，属 T08 批次）；不做 Web 控制台（T08）；不改 EngineHub 分派契约。

**验收标准**：
1. Mock LLM 下三模式 E2E：`--mode plan-execute` DAG 分层并行执行且事件流快照通过；`--mode multi-agent` Worker Pool 竞争领取 + 检查者闭环通过。
2. tasks 状态机单测全绿；存在 tasks 表迁移且编号延续 T05 的 user_version。
3. `DELTA_FAKE_PROVIDER` 三模式冒烟回归通过；提示词 hash 缓存在三模式下全量生效（缓存命中断言）。

**设计文档章节引用**：§3 类图 engine/session 段（PlanExecuteEngine/MultiAgentEngine/PlanTaskStore/SessionHub）、§7-8（glossary 对齐）、§6 T07 行。

---

### T08（M4-Py 批次，粗粒度）Web 控制台 + headless/SDK + 记忆/Skills/检索/回放 + 其余 P1

- **任务编号**：T08 ｜ **里程碑**：M4-Py ｜ **依赖**：T07 ｜ **建议执行顺序**：7
- **目标**：按 P1 批次交付 Web host、headless/SDK 完整协议、三层记忆、Skills、FTS5 检索、会话回放，及其余 P1 项按用户拍板排期。

**交付内容**（粗粒度；**每个功能开工前需出单功能 mini-design**，对齐 TS 版 prd-f*/design-f*）：

| 文件（相对路径） | 职责要点 |
|---|---|
| `packages/host/src/delta_agent_host/app.py` | FastAPI 装配：路由挂载 + 生命周期；持有 core SessionHub；**纯本地 127.0.0.1 监听** |
| `packages/host/src/delta_agent_host/sse.py` | sse-starlette：AgentEvent → `text/event-stream`（消费同一事件模型） |
| `packages/host/src/delta_agent_host/static.py` | Vue 构建产物静态托管（K5 方案 a；`packages/web` 形态待 N8 拍板后定） |
| `packages/cli/src/delta_agent_cli/headless.py` | 完整退出码 0–5 协议 + 结构化输出（实施前对照 TS 版 `prd-f29`，N5） |
| `packages/core/src/delta_agent_core/server/` | 只读 API（供 host 消费） |
| `packages/core/src/delta_agent_core/memory/{l1,l2,l3}.py` | 三层记忆：L2 动态记忆（去重→配额→淘汰写入 + 召回评分）+ `save_memory`/`recall_memory` 工具 |
| `packages/core/src/delta_agent_core/skills/{loader,layered}.py` | Skills 三层覆盖 + SKILL.md 包结构 + 两阶段按需加载 + `load_skill`/`unload_skill` 工具 |
| `packages/core/src/delta_agent_core/session/search.py` | FTS5 全文 + 语义向量混合检索；embedding 不可用降级全文（P1-04） |
| `packages/cli/src/delta_agent_cli/commands/replay.py` | 时间线回放（按 user 消息切分任务边界，P1-05） |
| 其余 P1 新模块 | `sandbox/container.py`（Seatbelt/Docker，P1-07）、`changes/`（P1-09）、`hooks/`（P1-11）、`usage/report.py`（P1-12）、`cron/`（P1-08）、`tui/`（P1-19）等按用户拍板排期分批实施 |

**不做什么**：不做 Electron/插件市场/自动更新/外部 Agent/远程同步/团队协作/插件系统（P2 全部，M4 后按需规划）；不做自动配置迁移。

**验收标准**（批次级，逐子项另定）：
1. host 冒烟：`delta-py serve` 后 127.0.0.1 可访问，SSE 会话链路（时序②）走通：创建会话 → 发消息 → SSE 收到 AgentEvent → done 关流。
2. headless：`delta run "任务" --json` 结构化输出 + 退出码 0–5 协议对齐 TS 版 F-29 验证。
3. 记忆/Skills：save→recall 往返、三层覆盖优先级、两阶段加载断言通过。
4. 检索：FTS5 命中断言；禁用 embedding 通道后降级全文仍可用。
5. CI 双平台回归全绿；每子项有独立单测与 mini-design 文档。

**设计文档章节引用**：§1.3 K5、§3 类图（memory/skills/server）、§4.2 时序②、§6 T08 行、§8 N5/N8。

---

### T06（M2-Py，细化）多 Provider 补全 + MCP + 并行工具完备

> 本节为 T06 粗粒度条目的开工再分解（2026-12-07，Qoder 追加）。分三个工作块：W1 多 Provider 补全 → W2 MCP 接入 → W3 并行完备测试补齐；W1/W3 可先行，W2 依赖 W1 的 registry `_build` 改动收敛后实施。

#### W1 多 Provider 补全（DeepSeek/Qwen 参数化，N7）

| 文件 | 职责要点 |
|---|---|
| `llm/providers/openai_compat.py` | 追加厂商 preset：`VENDOR_PRESETS`（deepseek → `https://api.deepseek.com/v1` / `deepseek-chat`；qwen → `https://dashscope.aliyuncs.com/compatible-mode/v1` / `qwen-plus`）与 `thinking_field_for(vendor, model)`（deepseek：模型名以 `deepseek-reasoner` 开头 → `reasoning_content`；qwen：`^qwen3|.*-thinking` 命中 → `reasoning_content`，对齐 TS 版 `providers/deepseek.ts` / `providers/qwen.ts`） |
| `llm/providers/__init__.py` | 导出 `DeepSeekProvider` / `QwenProvider` 薄子类（仅 preset 注入，对齐 TS 命名） |
| `providers/registry.py` | `_build` 按 vendor 注入 preset 默认 base_url/model 与 thinking_field（`models.json` 格式不变，仍同 TS 版 camelCase 结构） |
| `tests/unit/llm/`（追加） | deepseek/qwen respx SSE 分片回放（文本/thinking 字段/tool_calls 乱序/坏 JSON）；`test_registry.py` 补 N7 差异用例：四家连通性端点与鉴权头断言（anthropic `x-api-key`+`anthropic-version`；openai/deepseek/qwen 均 Bearer，但 base_url 各异） |

#### W2 MCP 接入（官方 `mcp` Python SDK）

| 文件（均在 `packages/core/src/delta_agent_core/` 下） | 职责要点 |
|---|---|
| `mcp/config.py` | `McpServerConfig`（pydantic，camelCase 落盘：command/args/env/url/headers/timeoutMs）；`load_mcp_config(project_root)`（用户级 `~/.delta-py/mcp.json` 合并项目级 `.delta-py/mcp.json`，项目级同名覆盖；缺 command 与 url 的条目跳过）；`read_mcp_config_file` / `save_mcp_config`（按 scope 精确读写，供 CLI） |
| `mcp/manager.py` | `McpManager`：连接生命周期（官方 SDK `stdio_client` / `streamablehttp_client` + `ClientSession`，AsyncExitStack 保活，connect 幂等）；`list_tools`；`call_tool`（60s 超时熔断、content→text、`isError` → fail）；`reconnect`（断线 ×3 指数退避，全败摘除 + 包级 logger 提示）；`disconnect_all`。transport 工厂可注入（测试用内存假 transport，不 spawn 子进程） |
| `mcp/bridge.py` | `McpToolBridge(AgentTool)`：名 `mcp__<server>__<tool>`，description 加 `[MCP:<server>]` 前缀，`danger=confirm`，schema 取 inputSchema，execute 委托 `manager.call_tool` |
| `tools/registry.py` | `attach_mcp` 从占位签名落地为真实实现（经 McpManager 连接 + 注册桥接工具；单服务器连接失败不中断其余注册） |
| `session/service.py` | SessionService 装配：create 时 `load_mcp_config(project_root)` → 逐服务器 connect（失败告警不中断）→ 首次构建 registry 时 register_into（对齐 TS「新配置新会话生效」） |
| CLI `commands/mcp.py` | `delta-py mcp add <name> --transport stdio --command "..." [--env K=V]` / `--transport http --url ... [--header K=V] [--timeout-ms N] [--project]`；`list`（全局+项目合并视图，header 值一律掩码）；`remove <name> [--project]`。header 值经 KeyStore `enc:v1:` 加密落盘，明文不落盘 |

**W2 决策口径**（按设计文档/TS 对照默认执行，如需变更回写本文档）：
- HTTP 传输采用 **streamable HTTP**（对齐 TS 版 F-48 `StreamableHTTPClientTransport`；设计文档「SSE」字样按 TS 实际实现理解）；
- 重连失败/摘除提示走**包级 logging**，不新增 AgentEvent 事件类型（红线：新增事件类型需先回写设计文档）；
- TS 版桥接的 untrusted 包裹（`wrapUntrusted`）Python 版尚未实现（属 P1 批次），本批次仅做 `[MCP:<server>]` 描述前缀，差异记录在案。

**W2 验收标准**：
1. `tests/unit/mcp/`：内存假 transport 下 connect → `mcp__*` 名注册进 ToolRegistry → execute 返回结果；重连 ×3 失败后摘除且 logger 有记录；配置加载合并（项目级覆盖全局）与 CLI add/list/remove（隔离 HOME）通过。
2. DeepSeek/Qwen respx 分片回放用例通过（含 tool_calls 乱序/坏 JSON）。
3. 并行完备测试：单轮 5+ tool_call（混合 write/read/run_command）并行 + 同文件互斥 + 命令上限全绿。
4. `DELTA_FAKE_PROVIDER` E2E 在 MCP attach 场景回归通过（scripted 剧情 + 假 MCP 工具）。
5. ruff + mypy 通过；隔离红线自检：全仓 grep 无 `~/.delta/`（非 `-py`）读写路径。

**设计文档章节引用**：§1.1 D2/D3、§3 类图 mcp 段、§7-4、§6 T06 行、§8 N7。

---

### T07（M3-Py，细化）Plan-Execute + Multi-Agent + 存储完备

> 本节为 T07 粗粒度条目的开工再分解（2026-12-07，Qoder 追加）。设计文档未给出字段级定义的辅助类型（PlanNode/TaskStatus/租约超时等）按 §5.5 原则最小实现，差异记录在下方「决策口径」。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `session/migrations.py` | 追加 v3 迁移 `plan-tasks-table`：tasks 表（id/session_id/seq/title/detail/depends_on_json/status/result/error/worker_id/lease_expires_at/heartbeat_at/attempts/created_at/updated_at + idx_tasks_session）。**红线：与未来 worker_tasks 表禁止合并** |
| `session/tasks.py` | `TaskStatus` + `PlanNode`（pydantic）+ `PlanTaskStore`：create/list_nodes/get/claim/transition/heartbeat/recover_orphans/cancel_blocked；状态机 `queued→running→completed|failed|canceled`（另允许 queued→canceled、failed→queued 返工重排）；claim 竞争领取带租约与依赖门控（前序 completed 才可领，前序 failed/canceled 的节点自动级联取消） |
| `engine/planning.py` | Plan/Multi-Agent 共享底座：`PLANNER_INSTRUCTION`（JSON 拆解指令）、`parse_plan_json`（宽松提取 JSON 数组）、`build_plan_nodes`（解析失败回退单节点）、`topo_layers`（Kahn 拓扑分层，环返回 None）、`stream_call`（规划/检查阶段 LLM 流式消费 + 用量/错误归集）、`NodeRunner`（节点执行：claim→租约→ReactEngine→transition→事件入队） |
| `engine/plan_execute.py` | `PlanExecuteEngine`：轮前预算检查 → Planner 调用（text/thinking 透传、usage 入账）→ 节点落库 → 拓扑分层，同层节点 TaskGroup 并行（事件经队列合并透传，抑制节点级 done/usage_summary）→ 层间串行；节点失败则取消下游并 error 终止；收尾聚合 usage_summary + done |
| `engine/multi_agent.py` | `MultiAgentEngine`：编排器拆解落库 → Worker Pool（默认 2 workers）竞争领取（claim + 心跳续租）并行执行 → 全部终态后检查者审阅（verdict fail 且轮次未满则按检查者新计划追加节点或重排 failed 节点返工）→ 收尾 |
| `engine/mode_prompt.py` | 补全 plan_execute / multi_agent 两段模式提示词 |
| `server/hub.py` | `SessionHub`：运行中会话注册表 + 事件扇出（subscribe/fanout/publish/finish；多订阅者各自队列；本模块的「扇出」指的是进程内事件广播，不是消息队列中间件） |
| `engine/hub.py` | 未注册模式报错文案去掉「M1 仅支持 react」措辞（分派契约不变） |
| `engine/__init__.py` | 导出 PlanExecuteEngine / MultiAgentEngine |
| `session/service.py` | `_hub_for` 注册三引擎（共享 PlanTaskStore）；新增 `mode` 参数贯通 create_session；内置 SessionHub 并在 send 时 register/publish/finish |
| CLI `commands/chat.py` + `runtime.py` | `--mode react/plan-execute/multi-agent`（RunOptions.mode → SessionService → sessions.mode 落库） |
| `tests/unit/session/test_tasks.py` | 状态机合法/非法迁移、claim 依赖门控与竞争领取、租约/心跳、孤儿回收、级联取消 |
| `tests/unit/engine/test_plan_execute.py` | 规划 JSON→DAG 分层并行、链式依赖传递断言、非 JSON 回退单节点、环检测、节点失败下游取消、事件流快照 |
| `tests/unit/engine/test_multi_agent.py` | 编排器→Worker Pool 竞争领取（每节点恰执行一次）、检查者 pass/fail 闭环、返工重排 |
| `tests/unit/server/test_session_hub.py` | register/publish/fanout/finish、多订阅者、结束后订阅即空流 |
| `tests/e2e/cli/test_chat_smoke.py`（追加） | `--mode plan-execute` / `--mode multi-agent` scripted 冒烟（tasks 表 completed 断言）+ error 路径 |

#### 决策口径（设计文档缺口的最小实现，如需变更回写本文档）

- **PlanNode 字段**：id（create 时分配 uuid，调用方可预置）、session_id、seq（会话内 MAX+1）、title、detail、depends_on（**存节点 id 列表**，JSON 落库）、status、result、error、worker_id、lease_expires_at、heartbeat_at、attempts、created_at、updated_at。Planner 输出用**序号**引用依赖，由 `build_plan_nodes` 解析为 id。
- **租约/心跳**：默认租约 120s（引擎可配）；claim 原子性用单条 `UPDATE … WHERE status='queued'` 的 rowcount 保证；心跳续租校验 worker 归属；`recover_orphans` 将过期 running 回收为 queued（P1-14 的 M3 骨架）。多 Agent Worker 执行期间按 lease/3 心跳；Plan-Execute 同步执行不设心跳循环。
- **事件模型红线**：不新增 AgentEvent 类型（events.py 注释与设计文档 §7-1 红线）。规划/检查阶段复用 text_delta/thinking_delta，节点执行复用 ReactEngine 事件流（抑制节点级 done/usage_summary，由引擎收尾统一聚合发出），turn 沿用各阶段局部计数。
- **简单任务路由**（F-14）：Planner 解析失败或产出单节点时天然退化为单节点直执行，不另设检测分支。
- **检查者判定**：宽松解析——输出含 `"fail"` 判 fail，否则 pass（E2E FakeProvider 无文本输出时默认 pass）。
- **fake provider 兼容**：scripted 剧情按历史是否含 tool 消息决定动作，Planner/编排器首轮会收到 tool_call 而非 JSON 文本，经「解析失败回退单节点」路径天然收敛，三模式冒烟零改动 FakeProvider。

#### T07 验收标准

1. `tests/unit/engine/`：plan-execute DAG 分层并行 + 链式依赖断言 + 事件快照；multi-agent Worker Pool 竞争领取（每节点恰一次）+ 检查者闭环。全绿。
2. `tests/unit/session/test_tasks.py` 状态机/租约/心跳/孤儿全绿；tasks 表迁移编号延续 user_version（v3）。
3. `DELTA_FAKE_PROVIDER` 三模式 E2E 冒烟回归通过；提示词 hash 缓存三模式全量生效。
4. CLI `--mode` 三值贯通（DB sessions.mode 落库断言）；`ruff + mypy` 通过。

---

### T08（M4-Py，细化）核心六项批次：Web host + headless 完整协议 + 记忆/Skills/检索/回放

> 本节为 T08 粗粒度条目的开工再分解（2026-12-08，Qoder 追加）。设计文档未给出字段级定义的部分按 §5.5 原则最小实现，差异记录在下方「决策口径」。

#### 拍板记录（2026-12-08，用户确认）

- **批次范围**：核心六项 P1-01（Web host 后端链路）+ P1-02（记忆）+ P1-03（Skills）+ P1-04（检索）+ P1-05（回放）+ P1-06（headless 完整协议）。P1-07～P1-24（容器沙箱/cron/变更管理/Hook/TUI 等）**不在本批次**——已于 2026-12-08 拍板为后续 7 批 T09–T15（见下方细化章节）。
- **N8**：host 先交付 API+SSE 后端链路；`static.py` 为占位（返回说明页），`packages/web` 前端形态后续拍板，本批次不建。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `session/migrations.py` | 追加 v4 `memories-table`（memories 表：id/project_id/layer/content/keywords_json/score/access_count/last_accessed_at/created_at/updated_at/deleted_at + idx_memories_project）与 v5 `messages-fts`（messages_fts FTS5 虚表 + 触发器同步） |
| `memory/store.py` | `MemoryStore`：三层记忆统一存储（layer=l1/l2/l3）；`save`（L2 走去重→配额→淘汰管线）/ `recall`（评分 = 关键词命中 + recency + access_count，取 top-N 并累加 access_count）|
| `memory/{l1,l2,l3}.py` | 层适配：L1 用户级长期事实、L2 动态记忆管线主体、L3 项目级记忆；各层约 30 行薄封装调 store |
| `tools/builtin/{save_memory,recall_memory}.py` | 两工具注册（19 工具口径再补齐 2 个）；`save_memory(content, keywords?)` / `recall_memory(query, limit?)` |
| `skills/loader.py` | SKILL.md 发现与解析：扫描用户级 `~/.delta-py/skills/*/SKILL.md` 与项目级 `<root>/.delta-py/skills/*/SKILL.md`；frontmatter（name/description）+ 正文 |
| `skills/layered.py` | 三层覆盖合并（用户级 < 项目级 < 会话级）+ 会话内已加载集合（load/unload 状态管理） |
| `tools/builtin/{load_skill,unload_skill}.py` | 两阶段按需加载：L5 只列清单，`load_skill(name)` 全文入会话上下文，`unload_skill(name)` 卸载 |
| `prompts/layers.py` | L5/L6 从占位转真实内容：Skills 层 = 可用清单 + 已加载全文；Memory 层 = 召回 top-N 注入 |
| `engine/react.py` | `_prompt_ctx` 增补 memory/skill 注入（经可选回调，未注入保持占位行为）；`PromptContext` 增字段 |
| `session/search.py` | `SearchService`：FTS5 全文检索（messages）；语义向量通道以接口占位，embedding 不可用降级全文 |
| `cli/headless.py` | 完整退出码 0–5 协议 + HeadlessReport 扩展（exit_code/error_code 字段） |
| `cli/commands/run.py` | `delta-py run "任务" [--json]` headless 专用入口（--json 默认开） |
| `cli/commands/replay.py` | `delta-py replay <session_id>`：按 user 消息切分任务边界的时间线回放（Rich 渲染） |
| `server/api.py` | 只读 API 服务层（供 host 消费）：项目/会话列表、会话消息、usage 聚合、全文检索桥接 |
| `packages/host/src/delta_agent_host/{app,sse,static}.py` | FastAPI 装配 + lifespan（SessionService 生命周期，仅 127.0.0.1）；AgentEvent → `text/event-stream`（sse-starlette，data 为 `model_dump(by_alias=True)` JSON）；静态托管占位 |
| CLI `commands/serve.py` + `main.py` | `delta-py serve [--port 8107]`（uvicorn 启动 host app；cli 依赖 host 包，依赖方向 cli→host→core 单向不破坏） |
| `tests/unit/memory/` `tests/unit/skills/` | 去重/配额/淘汰/召回评分；SKILL.md 解析/覆盖优先级/两阶段加载 |
| `tests/unit/session/test_search.py` | FTS5 中英文命中、embedding 降级路径 |
| `tests/unit/cli/test_headless.py` | 退出码 0–5 六类路径断言 |
| `tests/unit/host/` | ASGI TestClient：创建会话→发消息→SSE 收 AgentEvent→done 关流；只读 API；confirm 挂起-恢复 |
| `tests/unit/cli/test_replay.py` | 按 user 消息切分边界断言 |

#### 决策口径（设计文档缺口的最小实现，如需变更回写本文档）

- **退出码 0–5 判定**（errors.py 占位常量落地；TS prd-f29 不可得，按 errors.py 注释口径）：0 成功；1 配置/一般错误（Provider 解析失败、会话编排异常）；2 引擎致命（error 事件终止且非轮次上限）；3 达最大轮次上限（ReactEngine 终止文案「已达最大轮次上限」为判定契约）；4 预算耗尽（`service.budget_exhausted`）；5 SIGINT（KeyboardInterrupt）。headless 确认通道 fail-safe 自动拒绝维持 T05 口径。
- **记忆三层语义**：L1 用户级长期事实（跨项目）、L2 动态记忆（会话中经 save_memory 写入的短期工作记忆，走去重→配额→淘汰）、L3 项目级记忆。自动提炼队列（PRD P1-02 尾注）不在本批次。配额默认 200 条/项目，淘汰按 score 最低。
- **Skills 两阶段**：L5 层只注入清单（name + description）；`load_skill` 把全文注入后续轮次（会话级集合），`unload_skill` 移除。SKILL.md frontmatter 用简单 `key: value` 解析，不引入 YAML 依赖。
- **FTS5 tokenizer**：中文按 unicode61 整串成 token 无法子串命中，采用 `trigram` tokenizer（SQLite ≥3.34 自带）；FTS5 不可用（老 SQLite）降级 LIKE 全表扫。语义向量通道仅留接口（`semantic()` 返回空 + 降级标记），不引入 embedding 依赖。
- **host 会话链路（时序②）**：`POST /api/sessions` 创建 → `POST /api/sessions/{id}/messages` 发消息（引擎事件经 SessionHub.publish 扇出）→ `GET /api/sessions/{id}/events`（SSE 消费 fanout）→ done 关流。confirm 挂起-恢复：`POST /api/sessions/{id}/confirm` 回传 ConfirmResult（future map 协议）。host 不落任何存储，全部经 SessionService/只读 API。
- **事件模型红线不变**：不新增 AgentEvent 类型；回放按 user 消息切分边界纯 CLI 层渲染逻辑。

#### T08 验收标准

1. `tests/unit/host/`：ASGI 下创建会话 → 发消息 → SSE 收到 AgentEvent（含 text_delta/tool_result/done）→ done 关流；只读 API 断言；confirm 挂起-恢复往返通过。
2. headless：`delta run "任务" --json` 六类退出码路径单测断言；JSON 报告含 status/session_id/result/tool_calls/usage/error_code。
3. 记忆：去重→配额→淘汰单测全绿；save→recall 往返；L6 层召回注入断言。
4. Skills：SKILL.md 解析、三层覆盖优先级、两阶段加载（未加载时 L5 仅清单）断言全绿。
5. 检索：FTS5 中英文命中断言；embedding 通道缺省降级全文仍可用。
6. 回放：按 user 消息切分任务边界断言。
7. 全仓 `uv run pytest && uv run ruff check . && uv run mypy packages` 回归全绿；隔离红线自检（全仓 grep 无 `~/.delta/`（非 `-py`）读写路径）。

---

### T09（M4-Py 后续，细化）变更与隔离：文件变更管理 + git 分支/Worktree 会话隔离（P1-09 + P1-20）

> 本节为 P1-09（F-24 文件变更管理）与 P1-20（F-37 git 分支/worktree 会话隔离）的批次细化（2026-12-08，Qoder 追加，用户拍板 7 批方案）。P1-20 依赖 P1-09（变更基准随工作根），故同批。对齐 TS 版 PRD.md L145/L158 与 prd-f37-git-worktree.md。

#### 交付内容

| 文件（相对 `packages/core/src/delta_agent_core/`，另注明者除外） | 职责要点 |
|---|---|
| `session/migrations.py` | 追加 v6 `file_changes` 表（id/session_id/tool/path/path_abs/before/after/created_at/rolled_back + idx）；v7 sessions 增 `worktree_path`/`worktree_branch` 列。**编号延续 user_version** |
| `changes/store.py` | `FileChangeStore`：写前自动快照 checkpoint（before/after 落库）；会话级 diff 汇总；`rollback_to(session_id, project_root, before_id=None)` 一键回滚任意检查点（含后续变更按序回退，逐条标记 rolled_back） |
| `changes/git_policy.py` | git 集成三档提交策略 off/suggest/auto + 建分支建议（子进程 15s 超时、结构化 {ok, reason} 不抛） |
| `git/worktree.py` | `WorktreeManager`：列分支/checkout/`git worktree add·list·remove·prune`/脏检查（全 subprocess 15s 超时，结构化结果不抛）；目录约定 `../<repo>.worktrees/delta-<sid8>`（仓库外防嵌套） |
| `session/service.py` | 会话工作根=持久字段 + 每 run 前解析 `resolve_work_root(session)`；运行中禁切守卫；worktree 目录缺失回退主工作区；注入系统提示用 **role=user「（系统提示：…）」（禁 system，对齐 TS）** |
| `tools/builtin/{write_file,edit_file}.py` | execute 前经 `ctx.changes: FileChangeStore | None` 快照（None 直通保持现行为，对齐 ToolContext 可选注入模式） |
| host `app.py`（packages/host） | `GET/POST /api/sessions/{id}/git|branches|checkout|worktree`（运行中 409，git 失败 200 {ok:false}） |
| CLI `commands/changes.py` + `main.py` | `delta-py changes <session_id>`（diff 汇总）/ `delta-py rollback <session_id> [--to ID]`；`/changes` `/rollback` REPL 命令 |
| `tests/unit/changes/`、`tests/unit/git/` | 快照/回滚往返（写→快照→回滚→文件恢复）、git 三档策略、worktree add 幂等/移除拒脏/prune（**临时真实 git 仓库**）；host 端点 409/200{ok:false} |

#### 决策口径（如需变更回写本文档）

- 快照保留绝对路径辅助字段（path_abs），相对路径以**当前工作根**解析（F-37 要求，回滚/切分支联动基准）。
- 脏工作区禁 checkout，**不自动 stash**；worktree add 不查脏。
- 沙箱根重建依赖 P1-07（T12）：本批次沙箱未接入，sandbox 执行器构造期固化 projectRoot 的联动项记录在案，T12 落地时补。
- 隔离红线：表/文件均在 Python 自有库（.delta-py），TS 版 file_changes 数据不复用。

#### T09 验收标准

1. 快照/回滚往返单测全绿；git 三档提交策略断言；worktree 全生命周期（真实 git 仓库）通过。
2. host 端点：运行中禁切 409、git 失败 200 {ok:false}；CLI `changes`/`rollback` 冒烟。
3. 回归全绿（pytest/ruff/mypy）+ 隔离红线 grep。

**设计文档章节引用**：TS PRD.md L145/L158、docs/design-f37-git-worktree.md、本文档 §1.4 隔离红线。

---

### T10（M4-Py 后续，细化）后台执行链：会话内后台命令 + 可靠恢复 + 委派任务（P1-15 + P1-14 + P1-16）

> 本节为 P1-15（F-54 后台命令）、P1-14（F-15b 可靠恢复）、P1-16（F-58 Router/Worker）的批次细化（2026-12-08，Qoder 追加）。F-58 依赖 F-54；F-15b 是 T07 tasks 表的语义完备化。对齐 TS 版 prd-f54-background-tasks.md / design-f58-router-worker.md / agent-modes-design §6。**红线：F-54/F-58 均不复用 tasks 表**（污染 recover_orphans 语义）。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `session/background.py` | `BackgroundTaskManager` 进程级单例（hub+host 共用），**纯内存不落 SQLite**：spawn 直连 ShellAdapter（不走 sandbox，后台执行沙箱明确拒绝）；状态机 running→done/failed/killed（killed_by_user 优先）；输出尾 50k 环形收集；每会话完成记录封顶 30；`kill_all`（serve dispose 调用）；进程组清理（POSIX `start_new_session`，Windows DETACHED_PROCESS） |
| `tools/builtin/run_command.py` | 增 `run_in_background`/`description` 参数：返回 `bg_*` 句柄（meta 带 id）；confirm 流**不放宽** |
| `tools/builtin/task_output.py` | 新工具 `task_output`（safe 只读，查后台任务输出；第 16 个内置工具） |
| `session/tasks.py`（T07 完备化） | 租约/心跳常量对齐 TS（60s/15s）；启动孤儿扫描（running 且租约过期→queued，retries+1）；**checkpoint 幂等重试**（重试先回滚/跳过已完成文件变更，消费 T09 FileChangeStore）；会话删除级联 canceled + AbortSignal 传播 |
| `router/`（types/store/dispatcher/preflight/ledger.py） | Router=kind='router' 会话（工具收窄 `{dispatch_task, task_status}` + 固定 plan 档）；Worker=每任务临时独立会话（`worker_session_id` 唯一句柄、终态封存）；并发上限 `maxConcurrentWorkers=3`；`build_router_ledger` 4k token 预算裁剪（needs_decision/interrupt 永不裁）；看门狗三级（L1 提醒用 `hub.peek_running`——**不复用 isRunning 以免顺手 reap**；L2 越界立即 kill 不重试；L3 只标记不 steer）；`pump_digest` 先标记 delivered_at 后 send 防自激 |
| `session/migrations.py` | v8 `worker_tasks` 表（goal/acceptance/executor/permission_mode/status 七态/depends_on_json/artifacts_json/result_summary/failure_kind/decision_json/attempt）+ `task_inbox` 表（severity silent/batch/interrupt）。v9 usage 表增 `model`/`created_at` 列 + 索引（**P1-12 的迁移随本批提前落地**，报告聚合归 T13）。**红线：worker_tasks 与 tasks 禁止合并** |
| `engine/hub.py` / `server/hub.py` | `SessionHub.peek_running()`（不触发孤儿回收的只读探查） |
| host `app.py` + `server/api.py` | `GET/DELETE /api/sessions/{id}/background-tasks`（跨会话 404、未装配 501）；`GET/POST /api/projects/{id}/router|worker-tasks|inbox` |
| CLI `commands/dispatch.py` | `delta-py dispatch "目标" [--executor PROVIDER_ID]`（创建 Router 会话并驱动 pump 循环；Python 版无 TUI，host API 为主、CLI 为最小入口） |
| `tests/unit/session/test_background.py`、`test_tasks.py`（追加）、`tests/unit/router/`、`tests/unit/host/`（追加） | bg 状态机/输出环/kill；孤儿扫描+checkpoint 幂等（写→崩溃模拟→重试回滚断言）；Router 认领/并发上限/台账裁剪/看门狗三级/pump 防抖；v8/v9 迁移三路径 |

#### 决策口径（如需变更回写本文档）

- F-54 与 F-15b 表边界为红线：后台命令进程内存态，引擎任务才入 tasks 表；worker_tasks 独立第三表。
- F-58 费用口径拆分（billing per executor）依赖 usage.model 列——迁移（v9）随本批落地，聚合报告归 T13。
- Worker 执行器与 sessions.model 同值；外部 CLI 只能当 Worker（外部 Agent 注册属 P2 不做）。
- 隔离红线：TS 版 `.delta/` 一切路径改 `.delta-py/`。
- **实施回写（2026-12-08，T10 落地）**：
  - 孤儿回收 attempts 口径：attempts 在 claim 领取时 +1，孤儿回收只清 worker/租约**不再累加**（claim+回收双重 +1 会双计；「retries+1」语义由重领时的 claim +1 承载）。
  - v8 迁移顺带新增 `sessions.kind` 列（默认 'interactive'）：Router 会话持久化标识，供 `GET /projects/{id}/router` 与 preflight 判别；v9 为幂等 ALTER + `idx_usage_model_created` 索引。
  - Router 轮引擎 `max_turns=3`：轮 1 委派（dispatch_task）→ 轮 2 收口文本；`max_turns=1` 会在收口轮误报「已达最大轮次上限」。
  - pump 事件模型：不新增 AgentEvent 类型，Router/Worker 复用 ReactEngine 事件流（tool_call_start/tool_result/text_delta/done）。

#### T10 验收标准

1. 后台命令：状态机/尾 50k 环形/kill（含进程组清理）/封顶 30 全绿；run_command 后台参数冒烟。
2. P1-14：孤儿扫描、租约/心跳、checkpoint 幂等重试（回滚断言）全绿。
3. Router/Worker：认领原子性、并发上限 3、台账 4k 裁剪、看门狗三级、pump 防抖全绿。
4. host 端点 + CLI dispatch 冒烟；回归全绿 + 隔离红线 grep。

**设计文档章节引用**：TS PRD.md L131/L147/L149、docs/agent-modes-design.md §6、docs/design-f58-router-worker.md、TS prd-f54-background-tasks.md。

---

### T11（M4-Py 后续，细化）子代理与专家：task 工具 + 专家库（P1-10 + P1-17）

> 本节为 P1-10（F-26 子代理即工具）与 P1-17（F-39 专家库）的批次细化（2026-12-08，Qoder 追加）。专家三层发现复用 T08 skills/layered；task 工具是第 16 个内置工具（区别于 Multi-Agent 的引擎级编排）。对齐 TS 版 PRD.md L147、prd-f39-experts.md + design-f39-experts.md。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `tools/builtin/task.py` | `task` 工具（danger: read 档）：子代理复用 ReactEngine 主循环（预算/压缩/自愈同源）；**三隔离**——上下文隔离（独立消息循环、历史不落主会话）、工具隔离（`RestrictedRegistry` 只读白名单 read_file/list_dir/glob_search/grep_search/web_fetch/todo_write + plan 权限模式双保险）、成本隔离（独立 BudgetManager，用量回写父预算保口径）；深度上限 `MAX_SUBAGENT_DEPTH=1`（子代理不可再派生）；无确认流（ask 自动应答）；最终汇报截 4000 字回填，meta 带 turns/tool_calls/usage |
| `experts/parser.py` | expert 包协议宽容解析 + errors[] 不抛：包根 `expert.json`（name/version/expert_type agent\|team/agent_name/agents[]/display_name{en,zh}/profession/skills≤3·4k/tools 白名单/members + team_info lead 恰 1）+ `agents/*.md`（frontmatter + 正文即系统提示词） |
| `experts/store.py` | 三层发现（用户级 `~/.delta-py/experts/` < 项目级 `<root>/.delta-py/experts/`，同名后者覆盖，复用 skills/layered 机制）；`policy.restrict_registry` 白名单只减不增 |
| `prompts/layers.py` | 专家段=静态段新 expert 层（tools 之后）；**ASSEMBLER_VERSION bump 保缓存前缀失效**；正文 6000 字截断 |
| `session/migrations.py` | v10 sessions 增 `expert`/`expert_type` 列；切换专家=新建会话；team 强制 react；包已删降级无专家 |
| `tools/builtin/task.py`（扩展） | `agent` 参数做团队成员委派：深度上限 1、成员数≤6、单轮委派≤8、成员确认继承父通道、plan 下成员只读降级、`ctx.expert_team` 不传成员 |
| CLI `commands/expert.py` + `main.py` | `delta-py expert list/show`；chat/run 增 `--expert NAME` |
| `tests/unit/tools/test_task_tool.py`、`tests/unit/experts/` | 回填/只读强制不落盘/未注入降级/深度上限/脚本耗尽（对齐 TS 7 例口径）；包解析/白名单交集/预置技能/成员委派/绑定降级 |

#### 决策口径（如需变更回写本文档）

- 子代理 token 配额预留/释放（TS F-31 §11 的 60k 配额与 reserveTokens）随本批移植，预算口径与父会话费用一致。
- expert 包落 `.delta-py/experts/`（TS 版 `~/.delta/experts` 的隔离红线改写）。
- 专家段新增使提示词静态前缀变化：ASSEMBLER_VERSION 必须 bump（无专家会话不受影响）。

#### T11 验收标准

1. task 工具 7 例口径单测全绿（回填/只读/降级/深度上限）。
2. expert 包解析容错（errors[] 不抛）、三层覆盖、team 委派（成员≤6/深度 1/plan 降级）全绿。
3. ASSEMBLER_VERSION 缓存失效断言；CLI `--expert` 三端贯通冒烟；回归全绿。

**设计文档章节引用**：TS PRD.md L147、docs/prd-f39-experts.md、docs/design-f39-experts.md、本文档 §1.4。

#### T11 实施备注（2026-12-08）

- task 为第 **17** 个内置工具（T10 的 task_output 已占第 16 位，原文「第 16 个」按 T10 实况修正）。
- `ASSEMBLER_VERSION=2` 落 `prompts/assembler.py`，参与静态缓存键散列（`v{n}:layer:text`）；Expert 层未绑定时产出空段，七层组装按空文本跳过——无专家会话提示词与 v1 完全一致。
- `RestrictedRegistry`（tools/registry.py）增加 `read_only` 开关：基础子代理 `read_only=True`（剔除非 read 能力 + plan 网关双保险）；团队成员委派 `read_only=False`（成员白名单可含写工具，网关继承父档位与确认通道；plan 档父会话下成员只读降级）。「只减不增」始终相对父注册表求交。
- expert 包 `skills` 字段语义落地为「预置技能」：按名装载进会话 SkillState 已加载集合（全文注入 L6，正文 4k 截断，未知名跳过）；>3 个在解析期报错截断。
- 会话预算实例收紧为「每会话一个」：三模式引擎与 SubagentRunner 共享同一 BudgetManager（task 委派用量回写与父会话费用同口径）。子代理 60k 配额经 `BudgetManager.try_reserve/release` 预留-释放。
- 深度上限双防线：子 ToolContext 不复制 `expert_team`（成员结构不可达）+ 基础白名单不含 task；`subagent_depth` 计数在工具与运行器两侧校验。
- 团队成员单轮委派 ≤8：计数挂在 ToolContext（一次 send 生命周期）的 `team_delegations`。

---

### T12（M4-Py 后续，细化）执行防线：Hook 系统 + 容器级沙箱（P1-11 + P1-07）

> 本节为 P1-11（F-27 Hook）与 P1-07（F-30 容器沙箱）的批次细化（2026-12-08，Qoder 追加）。两者都在工具执行路径上（Hook 在权限判定前、沙箱包裹 exec/write），故同批。对齐 TS 版 PRD.md L148、prd-f30-container-sandbox.md + design-f30-container-sandbox.md。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `hooks/manager.py` | 配置 `~/.delta-py/hooks.json` < `.delta-py/hooks.json`（两级都执行，用户先项目后）；`{hooks:[{event, tool?, command, timeout_ms?}]}`；事件 PreToolUse/PostToolUse/SessionStart/SessionEnd/Stop；JSON 事件上下文写钩子 stdin（event/session_id/project_id/tool/args/result）；**退出码语义逐字保留**：PreToolUse exit 2=阻断（stderr 回喂模型 `hook_blocked` 引导调整方案），其余非 0 与超时=告警放行；PostToolUse/生命周期仅记录永不影响主流程；永不 throw |
| `tools/registry.py`（接线） | PreToolUse 在**权限判定之前**；PostToolUse 旁路异步；生命周期三端触发（CLI chat 每轮 finally / host / headless run 起止） |
| CLI `commands/hooks.py` | `delta-py hooks` 查看配置；钩子输出走 CLI stderr 告警口 |
| `sandbox/`（config/probe/args/plan/executor/runtime.py） | **Seatbelt（macOS sandbox-exec）为主后端**、Docker 可选：`docker version` 探测四类 reason + 30s TTL 单飞；argv **有序数组**（禁 shell:true）；降级链 `resolve_execution_plan` 纯函数；配置 `~/.delta-py/sandbox.json` < `.delta-py/sandbox.json` 逐字段 merge，mounts 等敏感键**整层硬拒**，enforce 偏序「只能更严」 |
| `tools/base.py` + `run_command.py` | 经 `ctx.sandbox: SandboxExecutor | None` 可选注入包裹 exec；缺省=历史行为（golden 对齐） |
| CLI `commands/sandbox.py` | `delta-py sandbox status/pull/gc/enable/disable`；显式指定 docker 但不可用时退出码 1 |
| `tests/unit/hooks/`、`tests/unit/sandbox/` | 加载合并/匹配/阻断/payload/超时/注册表集成（对齐 TS 17 例口径）；FakeDockerCli 断言 argv 逐段与清理序列（kill→rm -f 顺序）；Seatbelt profile 生成；降级链纯函数表驱动；integration 用 `DELTA_TEST_DOCKER=1` 门控 |

#### 决策口径（如需变更回写本文档）

- 事件模型红线：hook 阻断回喂为文本 Observation，**不新增 AgentEvent**。
- Seatbelt 仅 macOS；Linux 无 Seatbelt 时仅 Docker 后端可用；无可用后端=历史行为直执行（不阻塞）。
- Windows 不提供容器后端（TS 同口径）；跨平台 spawn 惯例沿用 shell 层。
- T09 留尾：沙箱执行器构造期固化 projectRoot，worktree 切换后必须重建实例（本批补联动）。

#### T12 验收标准

1. Hook：exit 2 阻断回喂 `hook_blocked`、告警放行、payload 契约、超时、两级合并全绿（17 例口径）。
2. 沙箱：argv 逐段断言、降级链纯函数、配置 merge 硬拒/enforce 偏序全绿；`DELTA_TEST_DOCKER=1` 可选 integration。
3. E2E 冒烟回归 + 回归全绿 + 隔离红线 grep。

**设计文档章节引用**：TS PRD.md L148、docs/prd-f30-container-sandbox.md、docs/design-f30-container-sandbox.md。

#### T12 实施备注（2026-12-08）

- 交付文件超出六文件清单的部分（同 T11 先例）：`sandbox/seatbelt.py`（SBPL profile 生成 + SeatbeltExecutor + SeatbeltProbe）、`sandbox/docker_cli.py`（DockerCli 端口 + 真实实现 + DockerResult）、`sandbox/__init__.py`（re-export）、测试护栏 `tests/unit/sandbox/fake_docker.py`。sandbox/ 实际共 9 个源文件（config/probe/args/plan/executor/runtime/types/seatbelt/docker_cli）。
- `ctx.sandbox` 注入口径：TS 从不注入（hub.ts 仅 D8 注释），Python 按 T12 契约**仅在 sandbox.json 显式配置时**注入（resolved.explicit，session/service.py `_sandbox_for`），缺省 None=历史行为 golden 对齐。工作根切换时按 `deps.project_root == work_root` 判断重建（T09 留尾联动已落地）。
- `ctx.hooks` 始终注入（HookManager.load 失败降级 None 不阻断）；PreToolUse 位于 required 校验后、权限判定前；PostToolUse 经 `asyncio.ensure_future` 旁路异步（TS 同口径，测试轮询等待）。
- Hook payload 增加 `timestamp`（UTC ISO，TS 契约字段）；`blocked = (not timed_out) and exit_code == 2`；stderr 收集上限 8192。
- 沙箱通道类型用 `SandboxChannel` Protocol（仅 run/badge 两个方法）——pydantic CamelModel 字段要求 runtime_checkable 且**不能含数据成员**（`mode: str` 会导致 schema 构建失败，已踩坑修正）。SandboxRuntime / LocalExecutor / DockerExecutor / SeatbeltExecutor 均满足该形状，测试可任选注入。
- D9 落地：降级确认走 `SandboxConfirmRequest`（variant=sandbox_degrade）独立通道，session 层把 `self._confirm` 包一层转 ConfirmRequest，不复用 allow_session 权限语义。
- CLI `delta-py sandbox status`：探测不可用时退出码 1（验收口径）；`enable` 写用户级 sandbox.json（校验 mode ∈ seatbelt/docker/local）。
- 测试落位：tests/unit/hooks（18 例，对齐 TS 17 例口径 + timestamp 增量）、tests/unit/sandbox（98 例：args/config/probe/plan/seatbelt/executor/runtime + DELTA_TEST_DOCKER=1 门控 integration）。注意 pytest 无 __init__.py 目录下测试文件 basename 必须全局唯一——sandbox 侧配置测试命名 `test_sandbox_config.py`（与 tests/unit/shared/test_config.py 冲突规避）。

---

### T13（M4-Py 后续，细化）后台运维：cron 定时任务 + 桌面通知 + 用量报告（P1-08 + P1-23 + P1-12）

> 本节为 P1-08（F-22 cron）、P1-23（F-33 桌面通知）、P1-12（F-31 用量费用报告）的批次细化（2026-12-08，Qoder 追加）。cron 执行复用 T08 headless 内核与退出码协议；通知/报告均零新增依赖。对齐 TS 版 prd-f22b-cron-workbuddy-ui.md + design-f22-cron.md、prd-f31-cost-report.md + design-f31-cost-report.md、prd-f33-desktop-notify.md。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `cron/parse.py` | 5 字段 cron 表达式 + `@` 别名；dom/dow OR 语义；解析错误明细 |
| `cron/store.py` | `~/.delta-py/cron.json`（jobs[]：id/name/cron/prompt/cwd/enabled/max_cost_usd/next_run_at/running_since 锁/last_run/runs≤20）；**运行锁 CAS**（token=pid:epochMs:rand，重读校验，残留>24h 视崩溃）；tmp+rename 原子写；执行后**逐项合并落盘**非整份覆盖；坏 JSON 拒写 |
| `cron/runner.py` + `scheduler.py` + `spawn_executor.py` | 执行=spawn 子进程隔离：`delta-py run -p <prompt> --json`（完整重装配置，复用 headless 退出码协议）；tick 调度；`serve` 缺省托管调度器（auto/off + `DELTA_CRON_DISABLE_AUTOTICK`） |
| CLI `commands/cron.py` + `main.py` | `delta-py cron list/add/remove/enable/disable/run/daemon [--tick-ms|--once]` |
| host `app.py` | `GET /api/cron` CRUD + `:id/run`（202/409/400） |
| `notify/`（types/config/notifier.py） | 触发点全在入口层（done finally + confirm 回调），引擎零改动；后端零依赖：darwin osascript / win32 PowerShell BalloonTip / linux notify-send / 其它 no-op；fire-and-forget（detached、10s 强杀、错误静默永不 throw）；配置 `~/.delta-py/notify.json`（enabled/on_done/on_confirm/min_duration_ms=30000）；正文换行折叠+截断 200 |
| CLI `commands/notify.py` | `delta-py notify status/enable/disable/test` |
| `session/migrations.py` | v10 usage 表 `model`/`created_at` 列 + 索引（**若 T10 已提前落地则跳过，迁移号让位**）；迁移三路径（空库/历史库回填/重复打开） |
| `usage/report.py` | `UsageStore` 纯 SQL GROUP BY（按项目/会话/模型/range，软删会话费用计入聚合、明细排除）；`BudgetManager.take_alert()` 分级状态机（50/80/100，每级一次，跨级跳变只发最高级），引擎 record 后立即判定 |
| CLI `commands/usage.py` + host | `delta-py usage [--range|--project|--json]`（非法 range 归一化 all 并回显）；`GET /api/usage/summary|sessions`（snake_case） |
| `tests/unit/cron/`、`unit/notify/`、`unit/usage/` | parse 15 例/store 锁 9 例/runner 12 例/server 6 例口径；三平台命令构造与转义（darwin 引号、win32 单引号翻倍，全伪造 runner）；迁移三路径/today 本地时区 0 点边界/聚合手算一致 |

#### 决策口径（如需变更回写本文档）

- **事件模型红线**：预算分级告警经既有 `budget_warning` 事件 payload 增 `level` 字段承载（TS 版替换为 budget_alert 属新增事件类型，Python 版不跟），差异记录在案。
- usage.model 列迁移归属：T10 已含 v9 则本批消费不迁移；两批不同时实施时以实际先到者落迁移，编号以代码现状延续。
- cron.json/notify.json 全部 `.delta-py` 路径（隔离红线）；F-22b 的 permission/validFrom/validUntil 窗口字段随批带上（yolo 双 flag 口径对齐 T03）。

#### T13 验收标准

1. cron：表达式解析 15 例、锁 CAS（含残留回收）、daemon --once 全绿；serve 托管冒烟。
2. 通知：三平台命令构造/转义/静默失败全绿；done/confirm 触发点接线冒烟。
3. 用量：迁移三路径、聚合与手算一致、分级告警每级一次全绿；CLI/host 报告端点冒烟。
4. 回归全绿 + 隔离红线 grep。

**设计文档章节引用**：TS PRD.md L131 表、docs/prd-f22b-cron-workbuddy-ui.md、docs/design-f31-cost-report.md、docs/prd-f33-desktop-notify.md、本文档 §1.5 事件模型红线。

#### T13 实施备注（2026-12-08）

- **spawn argv 口径变更（记录在案）**：细化清单写 `delta-py run -p <prompt> --json`，实际 `run` 命令的任务为**位置参数**且 `-p` 已被 `--provider` 占用——spawn_executor 实际派生 `python -m delta_agent_cli run <prompt> --json`（完整重装配置 + 退出码协议 0–5 对齐 headless.py）；yolo 双 flag（`--permission yolo` + `--yolo`）与 `--max-cost` 仅在有值时附带。
- **usage.model 迁移**：T10 已含 v9（`idx_usage_model_created`），本批**未新增迁移**（迁移号让位，v10 空缺由后续批次延续编号）。
- 分级告警时序：`budget_warning`（take_alert，payload 带 `level`）在引擎 `budget.record` 后**立即**发出，先于本轮工具事件；已发分级告警的轮，轮前守卫不再重复预警（`warned` 置位）——`test_budget_warning_emitted_once` 口径不变，`test_budget_exhausted_graceful_stop` 事件顺序已按新口径更新（首事件为 budget_warning level=100）。
- host confirm 通知点：ConfirmRequest 无 session_id，`notify_confirm_request(tool, reason)` 签名按此设计（CLI 侧同口径）；done 通知时长门控（min_duration_ms=30000）在 notifier 内，REPL 每轮 / headless finally / host `_drain_run` finally 三个入口层触发点均直接调用。
- 交付文件超出六文件清单：`cron/` 共 6 文件（parse/store/spawn_executor/runner/scheduler/__init__）、`notify/` 4 文件（types 并入 config，实际 config/notifier/__init__）、`usage/` 2 文件（report/__init__）；CLI 侧 cron/notify/usage 三命令模块 + main.py 接线 + serve.py `--cron auto|off`（经 `DELTA_CRON_MODE` 环境变量转交 create_app，uvicorn.run 不支持 factory kwargs）。
- `delta-py usage` 为**顶层命令**（非子命令分组）；host usage 端点响应 snake_case（决策口径），cron 端点 job 字段为 camelCase（与既有 host 序列化口径一致）。
- 空表聚合 SUM 返回 NULL 已归零处理；`today` 边界取**本地时区 0 点**换算 UTC 后按 ISO 字符串比较。
- 测试落位：tests/unit/cron（parse 24 例/store 16 例/runner+scheduler 15 例/server 7 例，文件名带 cron_ 前缀规避 basename 冲突）、unit/notify（19 例）、unit/usage（14 例，聚合手算对拍真实临时库）。

---

### T14（M4-Py 后续，细化）模型与输入：模型路由 + 项目 onboarding + 多模态（P1-13 + P1-18 + P1-21）

> 本节为 P1-13（F-32 模型路由）、P1-18（F-34 项目 onboarding）、P1-21（F-25 多模态输入）的批次细化（2026-12-08，Qoder 追加）。路由回退是默认行为而非错误；onboarding 确认草案绝不覆盖是红线；图片不做有损重编码。对齐 TS 版 prd-f32-model-routing.md、prd-f34-project-onboarding.md、PRD.md L146。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `llm/router.py` | `ModelRouter.resolve(kind)`：规则存 `~/.delta-py/models.json` 的 `routing:{enabled, rules{kind:{provider?, model}}}`（与 providers 同文件 0600）；load 时 **all-or-nothing 校验**（任一非法整块忽略）；`route_aux(kind)` + `resolve_provider_by_id` 任何异常（未注入/未启用/构建失败）**回退主模型不抛错** |
| `session/service.py`（接线） | 接入点：压缩摘要（usage 归因）、task 子代理小模型（T11 的 task 工具经 router 取 kind='subagent'） |
| CLI `commands/models.py`（扩展） | `models routing / routing-set <kind> / routing-remove / routing-on / routing-off` |
| `onboarding/scan.py` | 新项目只读扫描：限深 3 限条 300，跳 node_modules/.git；README/清单头截 2k、输入截 16k |
| `onboarding/index.py` | 状态机 + 一次 LLM 调用；输出分段标记 `===SUMMARY===/===AGENT_MD===/===MEMORY_MD===` 解析（无标记兜底围栏 JSON）；产物 `.delta-py/agent.md.draft`/`MEMORY.md.draft` + `.delta-py/onboarding.json`（status pending→draft→confirmed/skipped，auto:false 可关）；触发：会话创建返回 `created` 后（serve fire-and-forget、headless 同步、失败静默留 pending） |
| CLI `commands/onboarding.py` | `delta-py onboarding status/run(--force)/confirm/skip`；**confirm 目标存在绝不覆盖**（草案保留提示手工合并） |
| `media/images.py` | png/jpeg/gif/webp **魔数嗅探**防伪造后缀；压缩策略=限制不做重编码：单张≤4MB、单条≤5 张（超限拒绝并提示）；token 计价「封顶面积/750」（长边 1568px 封顶；无尺寸按原始字节退化估算并封顶 1600） |
| `shared/types.py` + providers | Message 增 `images` 字段（随 user 消息整体 JSON 落 messages.content_json，**无 schema 迁移**）；Provider 透传：Anthropic content block（image+base64）/ OpenAI 兼容 content parts（image_url data URL，覆盖 openai/deepseek/qwen）；预算/压缩自动计入图片 token |
| 三端入口 | CLI chat `/image <路径...>` 暂存随下一条消息发送；headless `delta-py run --image <path>`（可重复）；host POST messages 附件字段（前端预检属后续 web 包，服务端二次校验本批做） |
| `tests/unit/llm/test_router.py`（追加）、`tests/unit/onboarding/`、`tests/unit/media/` | 路由 9 例口径（解析/开关/容错/CRUD 共存）；扫描噪声过滤/解析容错/拒绝覆盖；图片 18 例口径（嗅探/尺寸解析/计价/校验/双 Provider 映射/token 估算） |

#### 决策口径（如需变更回写本文档）

- routing 与 providers 同文件（0600），格式向 TS models.json 对齐但路径 `.delta-py`（隔离红线）。
- 图片不做有损重编码（避免 Pillow 等原生依赖）；attachments 落 content_json 不迁移 schema。
- onboarding 的 agent.md/MEMORY.md 确认后走既有注入链（L 层机制复用），记忆 L2 不动。
- 路由 kind 体系可扩展（distill/summarize/subagent 起步），回退是默认行为是关键原则。
- （T14 实施，2026-12-09）图片 token 退化估算公式（无尺寸时）取 `min(1600, ceil(原始字节/1024))`——TS 口径缺失，按 1KB≈1 token 保守取值；有尺寸走「长边 1568 封顶 → 面积/750」。
- （T14 实施，2026-12-09）扫描跳过集在规格的 node_modules/.git 之外追加 `.delta-py`（产物自身）/`__pycache__`/`.venv`/`venv`，且跳过一切隐藏目录。
- （T14 实施，2026-12-09）压缩摘要 RoutedSummarizer 以 `__call__ = summarize` 暴露——compressor 以普通可调用对象调用 summarizer，实例不可调用会被兜底 digest 静默吞掉（陷阱，勿删）。
- （T14 实施，2026-12-09）消息落库走 `model_dump_json()`（非 by_alias）→ content_json 中 images 为 snake_case 键（media_type/data_b64）；对外 API/事件仍走 camelCase 别名。
- （T14 实施，2026-12-09）host `CreateSessionBody` 原 `BaseModel` 下 `projectRoot` 别名从未映射（恒为默认 "."），onboarding 自动触发消费 project_root 时暴露；已改 CamelModel 修复（顺带修正 ensure_project 一直按 cwd 分组的潜在错误）。
- （T14 实施，2026-12-09）onboarding 自动触发跳过 fake provider（脚本化 E2E 适配器，直调 chat 会消耗/打乱剧情）；host 单测夹具以 `onboarding.json auto:false` 关闭自动触发。

#### T14 验收标准

1. 路由：解析/开关/容错/CRUD 与回退主模型全绿；压缩摘要 usage 归因断言。
2. onboarding：状态机 + 分段解析容错 + confirm 不覆盖红线断言全绿。
3. 多模态：18 例口径全绿；Anthropic/OpenAI 兼容双透传映射断言；CLI `/image` 端到端冒烟。
4. 回归全绿 + 隔离红线 grep。

**设计文档章节引用**：TS PRD.md L146、docs/prd-f32-model-routing.md、docs/prd-f34-project-onboarding.md。

---

### T15（M4-Py 后续，细化）工程化收尾：CLI TUI 细节 + Evals 评测 + 日志系统（P1-19 + P1-22 + P1-24）

> 本节为 P1-19（F-36 CLI TUI 细节）、P1-22（F-28 Evals）、P1-24（F-41 日志）的批次细化（2026-12-08，Qoder 追加）。TUI 渲染依赖 T09 FileChangeStore 快照；Evals 复用 T08 headless 内核；日志埋点收敛在 session 入口层。对齐 TS 版 prd-f36-cli-tui.md、PRD.md L149/L131（F-41）、prd-f41-logging.md + design-f41-logging.md。

#### 交付内容

| 文件 | 职责要点 |
|---|---|
| `diff/lines.py` | `diff_lines`（LCS）+ `compact_diff`（上下文折叠 40 行 ±2）；渲染在 CLI `ui/diff_view.py`（Rich 彩色）+ theme（16 色命名色 + NO_COLOR 全降级）；diff 数据在 tool_result 时取 FileChangeStore 最新快照（按 path+tool 匹配、排除已回滚；不匹配/超大 >2000 行静默降级） |
| CLI `commands/chat.py` + `ui/`（TUI 细节） | 状态行：spinner、显式 max_turns 时进度条、tokens/费用常显；thinking_delta 暗色流式块不入库；流式光标随 pending 进出；todo_write 后 N/M 完成 |
| `evals/checks.py` | 确定性判分 7 种 checks（completed/result_contains/result_not_contains/tool_used/tool_used_any/tool_not_used/no_tools + max_turns/max_cost_usd 上限），**无 LLM 评审**保证回归可复现 |
| `evals/runner.py` + `suites.py` + `report.py` | 复用 headless 内核逐用例隔离运行（独立会话/预算/权限状态）；内置基准 `builtin-core` 5 用例（算术/文件读取/目录检索/纯文本禁工具/组合任务）+ 自定义 JSON 套件（`--suite`，`.delta-py/evals/suite.json` 自动发现）；多 Provider 横评（`--provider a,b,c` 对比表+综合最优标注、`--only/--tag`、`--output` Markdown） |
| CLI `commands/evals.py` | `delta-py evals list/run/baseline`；baseline `--save` 存 `.delta-py/evals/baseline.json`（逐用例通过状态）+ `--check` 逐用例对比（通过→失败即回归，**退出码 1 供 CI 拦截**；改进/新增/移除分别标注） |
| `logging/logger.py` | `RunLog`：内存环形缓冲（1000）+ 订阅扇出 + 按日文件落盘（`~/.delta-py/logs/serve-YYYYMMDD.log`，同步 append + 锁，try/except 静默，启动清理 >14 天）；`RunLogSink` 最小接口，埋点收敛在 session/service send 入口层（run_start/tool_result/error/run_done）；单行格式 `<ISO> [LEVEL] [source] [sid] msg`，结构化 LogEntry 进内存/SSE |
| CLI `headless.py`（留档） | headless 留档在 CLI 入口：`~/.delta-py/logs/runs/<HHmmss>-<sid8>.log`（cron 子进程即 delta-py run 自动获得） |
| host `app.py` | `GET /api/logs?limit=N` + `/api/logs/stream` SSE（未注入 run_log 404）；CLI `delta-py logs [--follow]` |
| `tests/unit/diff/`、`tests/unit/evals/`、`tests/unit/logging/` | diff 8 例口径（LCS/折叠）；判分/运行器/套件校验/报告/基线往返与回归检测（对齐 TS 19 例口径）；ring/tail/订阅/落盘/清理/写失败静默、SSE 首帧 tail |

#### 决策口径（如需变更回写本文档）

**实施回写（2026-12-09，T15 交付）**：

- Evals 落位 `packages/cli/src/delta_agent_cli/evals/`（checks/runner/suites/report）：复用 headless 内核
  （headless 属 CLI 包），core 不反向依赖；headless 拆出 `run_headless_report`（返回退出码+结构化报告），
  `run_headless` 保留原 stdout JSON 契约。
- `compact_diff` 折叠口径细化：未变更连续段 **>40 行** 才折叠为前后各 2 行上下文 + skip 标记；
  ≤40 行整体保留（「40 行 ±2」）；变更行（add/del）永远保留。
- `tool_used_any` 判分仅在显式给出（含空列表 = 「至少调用过任意工具」）时生效，缺省不判分——
  避免误伤 `no_tools` 用例；其余 checks 按字段是否存在判分。
- TUI 形态按上文口径：不引入 Textual；REPL 状态行为 Rich Live 单行（spinner/显式 max_turns 进度条/
  tokens·费用/todo N/M），`--max-turns` 显式给出才展示进度条（缺省 50 只计数）。
- 日志：serve 通道由 `create_app` lifespan 自建（`RunLog` + `DailyFileSink`→`~/.delta-py/logs/
  serve-YYYYMMDD.log`）；headless 留档 `attach_run_archive`（`FileSink`→`runs/<HHmmss>-<sid8>.log`）
  挂在 `chat 一次性任务` 与 `run` 入口；`delta-py logs [--follow]` 读最新 serve 日志。
  session/service 埋点经 `service.run_log`（None = 完全旁路）；host `/api/logs` 与 `/api/logs/stream`
  在 run_log 未注入（测试自建 service）时 404。

- **TUI 形态差异（记录在案）**：设计文档 P1-19 推荐 Textual；本批次默认以**现有 Typer+Rich REPL 承载渲染细节**（diff 彩色/状态行/流式光标/进度条），不引入 Textual 依赖——若评审要求完整 Textual 交互形态（全屏 TUI），另行拍板立项。
- Evals 落 `.delta-py/evals/`（隔离红线）；注意 Typer 子命令与根命令同名选项遮蔽问题（TS 版 enablePositionalOptions 坑，Python 侧实施时验证 `--model/--provider/--db` 传递）。
- 日志单行文本落盘、结构化 LogEntry 进内存/SSE 的分层照搬 TS；append 失败静默（日志永不影响主流程）。

#### T15 验收标准

1. diff：LCS/折叠 8 例口径全绿；REPL 写文件后彩色 diff 人工冒烟。
2. Evals：builtin-core 全绿；`baseline --save/--check` 回归拦截（退出码 1）断言；多 Provider 横评报告生成。
3. 日志：ring/tail/订阅/落盘/清理全绿；SSE 首帧 tail；headless 留档文件生成断言。
4. 回归全绿 + 隔离红线 grep。

**设计文档章节引用**：TS PRD.md L149/L131、docs/prd-f36-cli-tui.md、docs/prd-f41-logging.md、docs/design-f41-logging.md。

---

## 3. 任务依赖图

```mermaid
graph TD
    T01[T01 基础设施+shared<br/>M1] --> T02[T02 LLM接入层<br/>M1]
    T01 --> T03[T03 工具+权限+沙箱<br/>M1]
    T02 --> T04[T04 ReAct引擎+预算/压缩+提示词<br/>M1]
    T03 --> T04
    T04 --> T05[T05 CLI+会话存储+M1验收<br/>M1]
    T05 --> T06[T06 M2: 多Provider+MCP+并行完备]
    T06 --> T07[T07 M3: Plan/Multi-Agent+存储完备]
    T07 --> T08[T08 M4批次: Web+headless+记忆/Skills/检索+P1]
    T08 --> T09[T09 变更与隔离<br/>P1-09+P1-20]
    T08 --> T10[T10 后台执行链<br/>P1-15+P1-14+P1-16]
    T08 --> T11[T11 子代理与专家<br/>P1-10+P1-17]
    T08 --> T12[T12 执行防线<br/>P1-11+P1-07]
    T08 --> T13[T13 后台运维<br/>P1-08+P1-23+P1-12]
    T08 --> T14[T14 模型与输入<br/>P1-13+P1-18+P1-21]
    T09 --> T15[T15 工程化收尾<br/>P1-19+P1-22+P1-24]
    T13 --> T15

    subgraph 并行组
        T02
        T03
    end

    subgraph M4后续并行组
        T09
        T10
        T11
        T12
        T13
        T14
    end
```

**建议并行组**：T02 ‖ T03（同依赖 T01，互不依赖）；其余为线性链。M4 后续批次 T09–T14 均只依赖 T08，彼此模块不相交可并行（T15 收尾依赖 T09 的 FileChangeStore 与 T13 的 usage 报告口径）；跨批软依赖见各批次「决策口径」。

---

## 4. 任务索引表

| 任务号 | 里程碑 | 依赖 | 预估相对规模 | 一句话目标 |
|--------|--------|------|--------------|------------|
| T01 | M1-Py | 无 | M | uv workspace 四包骨架 + shared 事件/类型/路径/错误契约 |
| T02 | M1-Py | T01 | L | SSE 流式 + ToolCall 累积解析 + Anthropic/OpenAI 兼容 Provider + Registry/KeyStore |
| T03 | M1-Py | T01 | M | AgentTool 抽象 + 并行/互斥/信号量 + 权限三档 + 路径沙箱 + MVP 11 工具 |
| T04 | M1-Py | T02、T03 | L | ReactEngine 主循环 + 预算/压缩 + L1–L7 提示词组装 + EngineHub 骨架 |
| T05 | M1-Py | T04 | L | delta-py CLI + REPL/确认卡 + aiosqlite 存储/migration + M1 端到端验收 |
| T06 | M2-Py | T05 | L（粗粒度） | 4 家 Provider 全量 + MCP SDK 接入 + 并行工具完备 |
| T07 | M3-Py | T06 | L（粗粒度） | Plan-Execute + Multi-Agent + PlanTaskStore + SessionHub 收口 |
| T08 | M4-Py | T07 | L（粗粒度批次） | Web host + headless 完整协议 + 记忆/Skills/检索/回放 + 其余 P1 按需 |
| T09 | M4-Py 后续 | T08 | L | 文件变更管理（快照/回滚/git 三档）+ git 分支/Worktree 会话隔离 |
| T10 | M4-Py 后续 | T08 | L | 会话内后台命令 + tasks 表可靠恢复完备化 + Router/Worker 委派（worker_tasks 表） |
| T11 | M4-Py 后续 | T08 | M | task 子代理工具（三隔离）+ 专家库（包协议/三层发现/团队委派） |
| T12 | M4-Py 后续 | T08 | L | Hook 系统（exit 2 阻断）+ 容器级沙箱（Seatbelt 主/Docker 可选） |
| T13 | M4-Py 后续 | T08 | L | cron 定时任务 + 桌面通知 + 用量费用报告与预算分级告警 |
| T14 | M4-Py 后续 | T08（subagent 接入点软依赖 T11） | M | 模型路由（aux kind 回退主模型）+ 项目 onboarding + 多模态图片输入 |
| T15 | M4-Py 后续 | T09、T13 | M | CLI TUI 渲染细节（diff/状态行）+ Evals 评测与基线回归 + 全链路日志 |

> T06–T08 为粗粒度阶段任务；T09–T15 已含批次级细化章节（交付表/决策口径/验收标准），单功能开工时按 §5.5 原则对齐 TS 版 prd-f*/design-f* 出 mini-design，差异回写「决策口径」。

---

## 5. 架构师备注（设计文档矛盾/缺口清单，未拍板不填补）

撰写本文档过程中发现以下事项，**均维持设计文档原文，不自行填补决策**，供主理人确认：

1. **设计文档 §7-2 交叉引用疑似笔误**：退出码 0–5 语义处写「**待确认 N6**」，但 N6 实际是「Windows 支持优先级」，退出码语义对应的是 **N5**（headless 退出码精确语义）。不影响实现（骨架期仅占位 0/1），建议下次修订设计文档时更正。
2. **M1 里程碑口径与 PRD 草案存在交叉**：PRD §7 草案将 P0-05（Provider 配置管理）、P0-06（ToolCall 解析）划入 M2-Py，但设计文档将 T02（含 P0-05/P0-06）明确归入「M1-Py 拆为 T01–T05」。本文档以**设计文档为准**（T02 属 M1），PRD 里程碑草案无需回改，但排期汇报时两份文档口径需统一。
3. **未拍板事项对任务的影响**（Qoder 开工前建议由主理人确认，否则按设计文档推荐默认值执行并在 PR 描述中标注）：
   - **N2 ripgrep 分发**：影响 T03 `grep_search`。本文档按推荐默认 b（运行时探测 + Python 兜底）执行。
   - **N4 migration DDL 直接翻译 TS 版**：影响 T05/T07。本文档按推荐默认（直接翻译、编号从 1 起）执行。
   - **N5 退出码 2–5 语义**：影响 T08 headless。T05/T01 骨架仅占位 0/1，不受阻塞。
   - **N6 Windows 优先级**：影响 CI 门禁策略。本文档按「macOS 为主验收、Windows 为 CI 门禁不阻塞」执行。
   - **N7 Provider 连通性探测方式**：影响 T02/T06 `test()`。本文档按「列模型 + 1-token 探测」执行，各家端点差异实施时核验。
   - **N8 `web/` 包形态**：影响 T08。T08 开工前必须拍板。
4. **T03 `ask_user` 工具在 headless/无终端场景的行为**：设计文档未明确 headless 模式下 confirm 类工具与 `ask_user` 的降级策略（超时拒绝？直接拒绝？）。建议 T05 headless 骨架实现时以「无终端则确认请求自动拒绝并回喂 Observation」为最小安全实现，正式语义在 headless mini-design（T08/P1-06）中拍板。
5. **`_AccumBuf` / `TestResult` / `GuardResult` / `CompactResult` / `OverrideSet` / `SessionHandle` 等辅助类型**：设计文档类图提及但未给字段级定义，本文档按类图名称保留占位，由 Qoder 在对应任务中按上下文最小实现；若实现中发现与 TS 版字段有对齐需求，回写设计文档后同步。
