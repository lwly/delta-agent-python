"""Plan/Multi-Agent 共享底座（T07）：规划指令、计划解析、拓扑校验与节点执行池。

本模块的「计划」指的是 Planner/编排器产出的节点拆解 DAG（落 tasks 表），
不是 todo_write 的临时待办；「节点执行池」指的是按依赖门控竞争领取节点的
进程内 Worker 池，不是跨进程任务队列。

约定：

- Planner 输出用序号引用依赖（``depends_on: [0]``），``build_plan_nodes``
  解析为节点 id；解析失败回退「单节点直执行」（简单任务路由的最小实现）；
- 节点并行不显式分层调度：Worker 池靠 claim 的依赖门控天然实现拓扑分层
  （同层节点同时可领即并行，下层等前序 completed）；``topo_layers`` 仅用于
  环检测（成环则节点永不可领，必须提前报错终止）；
- 节点事件经队列合并透传，节点级 ``done``/``usage_summary`` 被抑制，
  usage 聚合进 ``CallResult`` 由引擎收尾统一发出（事件模型红线：不新增类型）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from delta_agent_shared import AgentError, AgentEvent, Message, RunContext

from ..llm.provider import ChatRequest, LLMProvider
from ..session.tasks import HEARTBEAT_INTERVAL, LEASE_SECONDS, PlanNode, PlanTaskStore
from ..tools.base import ToolContext
from .base import RunInput
from .react import ReactEngine

PLANNER_INSTRUCTION = """
[系统] 当前为规划阶段。请把上面的整体任务拆解为若干可独立执行的小节点，
只输出一个 JSON 数组（不要输出任何其他文字），格式：
[{"title": "节点标题", "detail": "节点要做的具体事情", "depends_on": [前置节点序号]}]
序号从 0 开始；depends_on 引用前置节点的序号，无依赖则为 []。
节点要完整覆盖整体任务，粒度以一次 LLM 会话可完成为宜。
"""

#: 默认节点数上限（防 Planner 失控输出）
DEFAULT_MAX_NODES = 8


@dataclass
class CallResult:
    """规划/检查阶段一次 LLM 调用的归集结果（文本 + 用量 + 错误）。"""

    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass
class PoolTotals:
    """一次引擎 run 的用量聚合（规划/检查 + 全部节点）。"""

    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: CallResult | PoolTotals) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


async def stream_call(
    provider: LLMProvider,
    *,
    messages: list[Message],
    system: str,
    model: str,
    tool_ctx: ToolContext,
    turn: int,
    box: CallResult,
) -> AsyncIterator[AgentEvent]:
    """消费一次 LLM 流式调用：text/thinking 透传为 AgentEvent，用量/错误归集进 box。

    规划/检查阶段不传 tools、不执行工具调用（tool_call 帧忽略）。
    """
    req = ChatRequest(
        messages=messages, model=model, system_static=system, abort=tool_ctx.abort
    )
    async for ev in provider.chat(req):
        if tool_ctx.abort.is_set():
            break
        if ev.type == "text_delta":
            box.text += ev.text or ""
            yield AgentEvent(type="text_delta", turn=turn, text=ev.text)
        elif ev.type == "thinking_delta":
            yield AgentEvent(type="thinking_delta", turn=turn, text=ev.text)
        elif ev.type == "usage":
            box.input_tokens += ev.input_tokens or 0
            box.output_tokens += ev.output_tokens or 0
        elif ev.type == "error":
            box.error = ev.message or "provider error"
            break


def parse_plan_json(text: str) -> list[dict[str, Any]]:
    """宽松提取 Planner/检查者输出的 JSON 节点数组（失败返回空列表）。"""
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        raw = json.loads(text[start : end + 1])
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict) and str(item.get("title", "")).strip()]


def build_plan_nodes(
    session_id: str,
    plan_text: str,
    fallback_text: str,
    *,
    max_nodes: int = DEFAULT_MAX_NODES,
    fallback: bool = True,
) -> list[PlanNode]:
    """把规划输出解析为节点列表；``fallback=True`` 时解析失败回退单节点
    （fallback_text 即整体任务），``False``（检查者新计划路径）解析为空即返回空。
    Planner 的序号依赖解析为节点 id；越界/自引用依赖忽略。
    """
    items = parse_plan_json(plan_text)[:max_nodes]
    if not items:
        if not fallback:
            return []
        title = fallback_text.strip().replace("\n", " ")[:40] or "执行任务"
        items = [{"title": title, "detail": fallback_text, "depends_on": []}]
    nodes = [
        PlanNode(
            id=str(uuid.uuid4()),
            session_id=session_id,
            title=str(item.get("title", "")).strip(),
            detail=str(item.get("detail", "")),
        )
        for item in items
    ]
    for i, item in enumerate(items):
        for dep in item.get("depends_on") or []:
            if isinstance(dep, int) and 0 <= dep < len(nodes) and dep != i:
                nodes[i].depends_on.append(nodes[dep].id)
    return nodes


def topo_layers(nodes: list[PlanNode]) -> list[list[PlanNode]] | None:
    """Kahn 拓扑分层（稳定序：同层保持 seq 序）；成环返回 None。"""
    by_id = {n.id: n for n in nodes}
    indeg = {n.id: 0 for n in nodes}
    dependents: dict[str, list[str]] = defaultdict(list)
    for n in nodes:
        for d in n.depends_on:
            if d in by_id:
                indeg[n.id] += 1
                dependents[d].append(n.id)
    frontier = [n for n in nodes if indeg[n.id] == 0]
    layers: list[list[PlanNode]] = []
    processed = 0
    while frontier:
        layers.append(frontier)
        processed += len(frontier)
        nxt: list[PlanNode] = []
        for n in frontier:
            for m in dependents[n.id]:
                indeg[m] -= 1
                if indeg[m] == 0:
                    nxt.append(by_id[m])
        frontier = nxt
    if processed != len(nodes):
        return None
    return layers


class NodeRunner:
    """节点执行池：Worker 竞争领取（依赖门控）→ ReactEngine 执行 → 状态迁移。

    「并行分层」靠 claim 的依赖门控实现：前序全部 completed 的节点立即可领
    （同层并行），下层节点等前序终态。执行期间按 lease/3 心跳续租。
    """

    def __init__(
        self,
        tasks: PlanTaskStore,
        engine: ReactEngine,
        *,
        lease_seconds: int = LEASE_SECONDS,
        poll_interval: float = 0.02,
    ) -> None:
        self.tasks = tasks
        self.engine = engine
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval

    def node_prompt(self, node: PlanNode, overall: str, prior: list[PlanNode]) -> str:
        lines = [f"整体任务：{overall}", "", f"节点任务：{node.title}"]
        if node.detail:
            lines.append(node.detail)
        dep_results = [p for p in prior if p.id in node.depends_on and p.result]
        if dep_results:
            lines.append("")
            lines.append("前序节点结果：")
            for p in dep_results:
                lines.append(f"- {p.title}：{p.result}")
        return "\n".join(lines)

    async def run_pool(
        self,
        *,
        session_id: str,
        worker_count: int,
        worker_prefix: str,
        ctx: RunContext,
        tool_ctx: ToolContext,
        overall: str,
        queue: asyncio.Queue[AgentEvent | None],
        totals: PoolTotals,
    ) -> None:
        """启动 worker_count 个 Worker 竞争执行，全部节点终态后收口（哨兵入队）。"""
        workers = [
            asyncio.ensure_future(
                self._worker_loop(
                    f"{worker_prefix}:{i}",
                    session_id=session_id,
                    ctx=ctx,
                    tool_ctx=tool_ctx,
                    overall=overall,
                    queue=queue,
                    totals=totals,
                )
            )
            for i in range(worker_count)
        ]
        try:
            await asyncio.gather(*workers)
        finally:
            await queue.put(None)

    async def stream_pool(
        self,
        *,
        session_id: str,
        worker_count: int,
        worker_prefix: str,
        ctx: RunContext,
        tool_ctx: ToolContext,
        overall: str,
        totals: PoolTotals,
    ) -> AsyncIterator[AgentEvent]:
        """运行 Worker 池并透传合并后的事件流（池结束哨兵终止；提前退出收口池）。"""
        queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()
        pool_task = asyncio.ensure_future(
            self.run_pool(
                session_id=session_id,
                worker_count=worker_count,
                worker_prefix=worker_prefix,
                ctx=ctx,
                tool_ctx=tool_ctx,
                overall=overall,
                queue=queue,
                totals=totals,
            )
        )
        try:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                yield ev
        finally:
            # 消费方提前退出（abort/下游异常）时收口池，防任务泄漏
            pool_task.cancel()
            with suppress(asyncio.CancelledError):
                await pool_task

    async def _worker_loop(
        self,
        worker_id: str,
        *,
        session_id: str,
        ctx: RunContext,
        tool_ctx: ToolContext,
        overall: str,
        queue: asyncio.Queue[AgentEvent | None],
        totals: PoolTotals,
    ) -> None:
        while True:
            node = await self.tasks.claim(
                session_id,
                worker_id,
                lease_seconds=self.lease_seconds,
                changes=tool_ctx.changes,
                project_root=tool_ctx.project_root,
            )
            if node is None:
                nodes = await self.tasks.list_nodes(session_id)
                if not any(n.status in ("queued", "running") for n in nodes):
                    return
                await asyncio.sleep(self.poll_interval)
                continue
            await self._execute(
                node, worker_id, ctx=ctx, tool_ctx=tool_ctx, overall=overall, queue=queue,
                totals=totals,
            )

    async def _execute(
        self,
        node: PlanNode,
        worker_id: str,
        *,
        ctx: RunContext,
        tool_ctx: ToolContext,
        overall: str,
        queue: asyncio.Queue[AgentEvent | None],
        totals: PoolTotals,
    ) -> None:
        ok = True
        err = ""
        text_parts: list[str] = []
        prior = await self.tasks.list_nodes(node.session_id)
        # checkpoint 水位：执行前记录 file_changes 最大 id，重试领取时回滚该
        # 水位之后的变更（P1-14 checkpoint 幂等；未接入 changes 存储则跳过）
        if tool_ctx.changes is not None:
            watermark = await tool_ctx.changes.last_change_id(node.session_id)
            await self.tasks.set_checkpoint(node.id, watermark)
        node_input = RunInput(
            text=self.node_prompt(node, overall, prior), tool_ctx=tool_ctx
        )
        stop = asyncio.Event()
        heartbeat = asyncio.ensure_future(
            self._heartbeat_loop(node.id, worker_id, stop)
        )
        try:
            async for ev in self.engine.run(node_input, ctx):
                if ev.type == "done":
                    continue
                if ev.type == "usage_summary" and ev.usage is not None:
                    totals.add(
                        CallResult(input_tokens=ev.usage.input_tokens,
                                   output_tokens=ev.usage.output_tokens)
                    )
                    continue
                if ev.type == "text_delta":
                    text_parts.append(ev.text or "")
                if ev.type == "error" and ev.error is not None:
                    ok = False
                    err = ev.error.message
                await queue.put(ev)
            if ok:
                await self.tasks.transition(node.id, "completed", result="".join(text_parts))
            else:
                await self.tasks.transition(node.id, "failed", error=err or "节点执行失败")
        except Exception as exc:  # noqa: BLE001 — 节点执行异常按 failed 终态收口，不拖垮池
            ok = False
            try:
                await self.tasks.transition(node.id, "failed", error=str(exc))
            except Exception:  # noqa: BLE001 — 迁移失败（如已终态）忽略
                pass
            await queue.put(
                AgentEvent(
                    type="error",
                    error=AgentError(message=str(exc), retriable=False),
                )
            )
        finally:
            stop.set()
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

    async def _heartbeat_loop(
        self, node_id: str, worker_id: str, stop: asyncio.Event
    ) -> None:
        # 心跳常量对齐 TS（T10，P1-14）：15s（租约 60s 的 1/4，留足续租窗口）
        interval = max(min(HEARTBEAT_INTERVAL, self.lease_seconds / 3.0), 1.0)
        # asyncio.Event.wait 不带 timeout：靠 sleep 轮询 + 外层 cancel 收口
        while not stop.is_set():
            await asyncio.sleep(interval)
            if stop.is_set():
                return
            await self.tasks.heartbeat(node_id, worker_id, lease_seconds=self.lease_seconds)


def planner_messages(history: list[Message], text: str) -> list[Message]:
    """规划调用消息：用户历史 + 附带 JSON 拆解指令的任务文本。"""
    return [*history, Message(role="user", content=f"{text}\n{PLANNER_INSTRUCTION}")]
