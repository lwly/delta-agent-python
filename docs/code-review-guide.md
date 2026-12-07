# delta-agent-python 代码审查标准与流程

> 版本：v1.0 ｜ 日期：2026-12-07 ｜ 维护人：代码审查专家（火眼眼）
> 适用范围：本仓库全部任务（T01–T08）产出的代码。上游依据：`docs/tasks-qoder-handoff.md` §1（全局共享知识）与各任务验收标准。

---

## 1. 审查目标与优先级

审查聚焦四类实质问题，**不做纯风格挑剔**（风格交由 ruff/mypy 门禁）：

| 优先级 | 类别 | 说明 |
|---|---|---|
| 🔴 Blocker | 正确性 / 安全 / 数据丢失 / 并发竞态 / 红线违反 | 必须修复后才能合并 |
| 🟡 Suggestion | 缺陷隐患、防御缺失、语义陷阱、测试缺口 | 应修复，阻塞合并但可小改后快速过 |
| 💭 Nit | 命名、注释、轻微不一致 | 不阻塞，作者自行斟酌 |

本仓库特有的 **🔴 红线项**（违反即 Blocker，来自交接文档 §1.4/§1.5）：

1. 任何代码路径读写 TS 版 `~/.delta/` 与 `.delta/` 目录，或在业务代码硬编码该字样路径；
2. 私加事件类型（StreamEvent/AgentEvent 的 Literal 之外新 type，未回写设计文档）；
3. 反向依赖（shared 依赖 core/cli/host，core 感知 CLI/Web）；
4. 在 core 内启动新事件循环、print 到 stdout；
5. 原始消息删除（压缩只能追加 compactions 记录）；
6. 引入任务清单之外的依赖包（LiteLLM、ORM、Textual 等明确禁止项）。

## 2. 提交前门禁（作者自检，CI 同步执行）

每个任务分支合并前必须全绿，命令即验收标准原文：

```bash
uv run pytest                    # 全量单测（含目标任务的验收清单）
uv run ruff check .              # lint
uv run mypy packages             # mypy strict 全仓
# 隔离红线自检（T02 验收 #5 同款）
grep -rn "\.delta/" packages/ --include="*.py" | grep -v "delta-py"
```

E2E 相关任务（T05 起）追加：`DELTA_FAKE_PROVIDER=scripted/error/burn` + 隔离 HOME 冒烟。

## 3. 审查流程（对应 Qoder 逐任务开发模式）

```
T0x 开发完成（作者）
  ├─ ① 作者跑 §2 门禁 + 逐条执行任务文档「验收标准」
  ├─ ② 提交审查请求：附任务号、验收逐条结果、偏离设计文档的点（如有）
  ├─ ③ 审查人按 §4 清单审读，产出审查意见（🔴/🟡/💭 标注 + 行号 + 原因 + 建议）
  ├─ ④ 作者修复 🔴/🟡，💬 逐条回应（修了 / 不修的原因），不要静默改代码
  ├─ ⑤ 审查人复核（只看修改点与回应），通过 → 合并 main
  └─ ⑥ 若实现中发现与 TS 版字段有对齐需求 → 回写设计文档后再改代码（§0.2 规则 6）
```

规则：

- **一次审完**：审查意见一次性给全，不挤牙膏式分轮投喂；
- **只审改动面**：跨任务公共层（shared）被后续任务触碰时，只审 diff 与契约兼容性；
- **先问后判**：意图不明时先问（例如 upsert 更新路径为何忽略 `enabled`），不臆断为 bug；
- **表扬好代码**：对齐策略、防御设计值得点名的要写进审查结论，沉淀为团队范式。

## 4. 分层审查清单

### shared 协议层（events/types/config/errors）
- [ ] 事件 type 在 Literal 白名单内；字段与 TS 版逐一对应（camelCase 别名序列化快照）
- [ ] 所有路径解析只经 `ConfigDirs`/`FILES`；负向断言存在（不指向 `/.delta/`）
- [ ] 错误分层使用正确（工具失败不抛中断主循环；异常分层 ≠ AgentError 数据模型）

### LLM 层（sse/providers/accumulator）
- [ ] SSE：非 200 分类正确（429/5xx 可重试、401 立即失败）；已产出帧后不重试；空闲/总时长超时存在
- [ ] 分片归一化：乱序/截断/坏 JSON 三类 fixture 用例齐备；宽松修复后 arguments 必为合法 JSON
- [ ] abort 语义：Event 置位后安静结束，不吞 CancelledError；错误转 error 事件不抛
- [ ] usage 归集：Anthropic message_start/message_delta、OpenAI include_usage 末帧

### providers 配置层（registry/keystore）
- [ ] models.json 落盘与 TS 版同名同格式（camelCase）；**密文不落明文**（enc:v1: / keyring:v1）
- [ ] master key 文件权限 0600；长度校验失败不得静默重建
- [ ] 配置文件写盘原子性；损坏文件不得静默清空
- [ ] Key 展示一律掩码；list()/resolve() 不泄漏明文

### 测试
- [ ] 验收标准的每条断言有对应测试；快照断言覆盖事件流与序列化
- [ ] 临时 HOME 隔离生效（HOME/USERPROFILE monkeypatch）；测试不触真实钥匙串/网络
- [ ] 不直接断言私有实现的行为契约（访问私有成员需注释理由）

### CI/基建
- [ ] matrix 双平台声明正确；lint/type/test 三步齐全
- [ ] 新增配置文件先登记 `FILES`；新增依赖先核对任务「不做什么」清单

## 5. 审查意见格式

```
🔴/🟡/💭 **标题（类别）**
`文件:行号`：现状描述。

**为什么**：会导致什么后果（给出具体场景，不写"有风险"）。

**建议**：可直接落地的修法（贴代码片段或一行改法）。
```

## 6. 例外与升级

- 与 TS 版行为对齐产生冲突（TS 有缺陷但 Python 要求等价重写）：在意见中标注「对齐优先」，修设计文档而非悄悄偏离；
- 审查发现设计文档矛盾/缺口：记入交接文档 §5 同款清单，不自行拍板；
- Blocker 争议无法收敛：主理人裁决，审查人保留书面记录。
