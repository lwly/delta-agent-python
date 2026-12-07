# delta-agent-py

delta-agent 的 Python 版重写：以 CLI 为核心入口的 AI Coding Agent，支持 ReAct 执行模式、Anthropic / OpenAI 兼容流式接入（SSE）、11 个内置工具、权限三档与路径沙箱、SQLite 会话存储。配置与数据与 TypeScript 版**完全隔离**（独立 `~/.delta-py/` 目录，互不读写）。

## 安装

需要 Python ≥ 3.11。

```bash
# 从源码构建并安装（pipx）
uv build && pipx install ./dist/delta_agent_python-*.whl

# 或免安装直接运行（uvx）
uvx delta-py --help
```

仓库内开发：

```bash
uv sync              # 安装 workspace 依赖
uv run delta-py --help
```

## 快速开始

```bash
# 1. 配置 Provider（keyring 可用时入钥匙串，否则 AES-256-GCM 加密落盘）
delta-py models add anthropic --vendor anthropic --key sk-ant-... --set-default

# 2. 连通性测试
delta-py models test anthropic

# 3. 交互式 REPL
delta-py

# 4. 一次性任务 / headless JSON 报告
delta-py chat "总结这个仓库的目录结构" --json

# 5. 恢复历史会话
delta-py resume            # 恢复最近会话
delta-py resume --list     # 列出历史会话
```

## 配置

- 用户级 `~/.delta-py/`：`models.json`（Provider 配置）、`agent.db`（会话库）、`secret.key`（Key 加密 master key，0600）
- 项目级 `<root>/.delta-py/`：`agent.md`（项目提示词）、`mcp.json`（M2）、`models.json`（Provider 覆盖）
- 环境变量优先级：`DELTA_FAKE_PROVIDER`（E2E 假 Provider：`scripted`/`error`/`burn`）> `DELTA_PROVIDER` / `--provider` > 家厂商 Key 环境变量（`ANTHROPIC_API_KEY` 等）> 存储配置

## 命令

| 命令 | 说明 |
|------|------|
| `delta-py chat [任务]` | 一次性任务；无参数进入交互 REPL |
| `delta-py chat --json` | headless 模式：stdout 输出 JSON 报告 |
| `delta-py chat --permission yolo --yolo` | yolo 双重开启（放行高危工具，白名单外命令仍需确认） |
| `delta-py chat --max-cost 1.0` | 会话成本预算（USD，默认 5.0） |
| `delta-py resume [会话ID]` | 恢复历史会话（`--list` 列出全部） |
| `delta-py models list/add/remove/test/default` | Provider 配置管理 |

权限三档：`plan`（只读）/ `default`（高危工具确认）/ `yolo`（需 `--permission yolo` + `--yolo` 双重开启）。

## 开发

```bash
uv run pytest            # 全量测试（unit + e2e）
uv run ruff check .
uv run mypy packages
uv build                 # 产出 wheel（pipx/uvx 安装验证）
```

E2E 冒烟零网络零密钥：`DELTA_FAKE_PROVIDER=scripted|error|burn` 注入脚本化假 Provider，配合隔离 HOME（`HOME`/`USERPROFILE` 指向临时目录）。

## 文档

- 设计：`docs/design-python-rewrite.md`
- 任务分解：`docs/tasks-qoder-handoff.md`
- 评审指南：`docs/code-review-guide.md`
