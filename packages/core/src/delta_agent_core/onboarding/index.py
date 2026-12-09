"""Onboarding 状态机 + 一次 LLM 调用生成草案（T14，P1-18 F-34）。

状态机：``pending → draft → confirmed | skipped``（``--force`` 可从任意状态
重跑回 draft）。产物：

- ``<root>/.delta-py/agent.md.draft`` / ``MEMORY.md.draft``（草案，确认前不生效）；
- ``<root>/.delta-py/onboarding.json``（状态 + auto 开关 + 项目摘要）。

LLM 输出以分段标记 ``===SUMMARY===/===AGENT_MD===/===MEMORY_MD===`` 解析；
无标记时兜底解析围栏 JSON（summary/agentMd/memoryMd 键，容忍 snake/camel）。
**confirm 目标存在绝不覆盖**是红线：冲突时保留草案并提示手工合并。
自动触发（``maybe_onboard``）失败静默留 pending；``auto: false`` 可关。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path

from delta_agent_shared import ConfigDirs, DeltaError, Message

from ..llm.provider import ChatRequest, LLMProvider
from .scan import scan_project

logger = logging.getLogger("delta_agent_core.onboarding")

MARKERS: tuple[str, ...] = ("===SUMMARY===", "===AGENT_MD===", "===MEMORY_MD===")

_ONBOARD_INSTRUCTION = (
    "你是项目 onboarding 助手。请基于以下项目只读扫描结果，产出三段内容：\n"
    "1. 项目摘要（这个项目是做什么的、关键目录与启动方式，≤200 字）；\n"
    "2. agent.md 草案（给 AI 编码助手的项目说明：技术栈、目录约定、命令，≤800 字）；\n"
    "3. MEMORY.md 草案（值得长期记住的项目事实，每行一条，≤10 条）。\n"
    "严格用以下分段标记输出，标记独占一行：\n"
    "===SUMMARY===\n<摘要>\n===AGENT_MD===\n<agent.md 内容>\n===MEMORY_MD===\n<记忆条目>\n\n"
)


def state_path(root: str | Path) -> Path:
    return ConfigDirs.project_file(Path(root), "onboarding")


def _draft_path(root: str | Path, key: str) -> Path:
    return ConfigDirs.project_file(Path(root), key)


def _target_path(root: str | Path, draft_key: str) -> Path:
    target = "agent_md" if draft_key == "agent_md_draft" else "memory_md"
    return ConfigDirs.project_file(Path(root), target)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class OnboardingState:
    """onboarding.json 的内存形态（status: pending/draft/confirmed/skipped）。"""

    def __init__(
        self,
        status: str = "pending",
        auto: bool = True,
        summary: str = "",
        updated_at: str | None = None,
    ) -> None:
        self.status = status
        self.auto = auto
        self.summary = summary
        self.updated_at = updated_at

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "auto": self.auto,
            "summary": self.summary,
            "updatedAt": self.updated_at,
        }


def load_state(root: str | Path) -> OnboardingState:
    """读取状态；文件缺失/损坏 → 默认 pending（容错）。"""
    p = state_path(root)
    try:
        raw = json.loads(p.read_text("utf-8"))
        status = raw.get("status") or "pending"
        if status not in ("pending", "draft", "confirmed", "skipped"):
            status = "pending"
        return OnboardingState(
            status=status,
            auto=bool(raw.get("auto", True)),
            summary=str(raw.get("summary") or ""),
            updated_at=raw.get("updatedAt"),
        )
    except (OSError, ValueError):
        return OnboardingState()


def save_state(root: str | Path, state: OnboardingState) -> None:
    p = state_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    state.updated_at = _now()
    p.write_text(json.dumps(state.to_dict(), ensure_ascii=False, indent=2) + "\n", "utf-8")


def parse_sections(text: str) -> dict[str, str] | None:
    """解析分段标记输出；无标记时兜底围栏 JSON；都失败返回 None。

    返回键：``summary`` / ``agent_md`` / ``memory_md``（缺失段为空串）。
    """
    positions: list[tuple[str, int]] = []
    for marker in MARKERS:
        idx = text.find(marker)
        if idx >= 0:
            positions.append((marker, idx))
    if positions:
        positions.sort(key=lambda item: item[1])
        sections: dict[str, str] = {"summary": "", "agent_md": "", "memory_md": ""}
        key_by_marker = {
            "===SUMMARY===": "summary",
            "===AGENT_MD===": "agent_md",
            "===MEMORY_MD===": "memory_md",
        }
        for i, (marker, idx) in enumerate(positions):
            start = idx + len(marker)
            end = positions[i + 1][1] if i + 1 < len(positions) else len(text)
            sections[key_by_marker[marker]] = text[start:end].strip()
        return sections
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m is None:
        return None
    try:
        raw = json.loads(m.group(1))
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None

    def _pick(*keys: str) -> str:
        for k in keys:
            v = raw.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""

    summary = _pick("summary", "SUMMARY")
    agent_md = _pick("agentMd", "agent_md", "AGENT_MD")
    memory_md = _pick("memoryMd", "memory_md", "MEMORY_MD")
    if not (summary or agent_md or memory_md):
        return None
    return {"summary": summary, "agent_md": agent_md, "memory_md": memory_md}


def build_prompt(scan_text: str) -> str:
    return _ONBOARD_INSTRUCTION + scan_text


async def _call_llm(provider: LLMProvider, prompt: str, *, model: str) -> str:
    """一次 LLM 调用收集全文；error 事件/空产出抛 DeltaError。"""
    req = ChatRequest(
        messages=[Message(role="user", content=prompt)], model=model, max_tokens=4096
    )
    parts: list[str] = []
    async for ev in provider.chat(req):
        if ev.type == "text_delta" and ev.text:
            parts.append(ev.text)
        elif ev.type == "error":
            raise DeltaError(ev.message or "onboarding LLM 调用失败")
    text = "".join(parts).strip()
    if not text:
        raise DeltaError("onboarding LLM 输出为空")
    return text


async def run_onboarding(
    provider: LLMProvider,
    project_root: str | Path,
    *,
    model: str = "",
    force: bool = False,
) -> OnboardingState:
    """扫描 + 一次 LLM 调用 + 落草案；状态推进 pending → draft。

    ``force=True`` 时无视当前状态重跑（confirmed/skipped 亦可回 draft）。
    解析失败/调用失败抛 DeltaError（状态保持不变，自动触发路径静默）。
    """
    root = Path(project_root)
    state = load_state(root)
    if not force and state.status in ("draft", "confirmed", "skipped"):
        return state
    scan = scan_project(root)
    text = await _call_llm(provider, build_prompt(scan.render()), model=model)
    sections = parse_sections(text)
    if sections is None:
        raise DeltaError("onboarding 输出无法解析（缺分段标记且无围栏 JSON）")
    for draft_key, content in (
        ("agent_md_draft", sections["agent_md"]),
        ("memory_md_draft", sections["memory_md"]),
    ):
        if content:
            path = _draft_path(root, draft_key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n", "utf-8")
    state.status = "draft"
    state.summary = sections["summary"]
    save_state(root, state)
    return state


async def maybe_onboard(
    provider: LLMProvider, project_root: str | Path, *, model: str = ""
) -> OnboardingState | None:
    """自动触发入口：仅 status=pending 且 auto 开启时执行；**失败静默留 pending**。"""
    root = Path(project_root)
    state = load_state(root)
    if not state.auto or state.status != "pending":
        return None
    # fake provider 是脚本化 E2E 适配器（剧情按历史判定，无真实 LLM 能力）：
    # onboarding 直调 provider.chat 会平白消耗/打乱剧情，跳过
    if getattr(provider, "provider_id", "") == "fake":
        return None
    try:
        return await run_onboarding(provider, root, model=model)
    except Exception as exc:  # noqa: BLE001 — onboarding 失败绝不影响主流程
        logger.warning("onboarding 自动生成失败（留 pending）: %s", exc)
        return None


def confirm_drafts(project_root: str | Path) -> dict[str, str]:
    """确认草案落正式文件。**目标存在绝不覆盖**（红线）：冲突保留草案。

    返回逐文件结果：``written`` / ``conflict`` / ``missing``。
    """
    root = Path(project_root)
    outcomes: dict[str, str] = {}
    touched = False
    for draft_key in ("agent_md_draft", "memory_md_draft"):
        draft = _draft_path(root, draft_key)
        target = _target_path(root, draft_key)
        name = target.name
        if not draft.is_file():
            outcomes[name] = "missing"
            continue
        if target.exists():
            outcomes[name] = "conflict"
            touched = True
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(draft.read_text("utf-8"), "utf-8")
        outcomes[name] = "written"
        touched = True
    if touched:
        state = load_state(root)
        state.status = "confirmed"
        save_state(root, state)
    return outcomes


def skip_onboarding(project_root: str | Path) -> OnboardingState:
    state = load_state(Path(project_root))
    state.status = "skipped"
    save_state(Path(project_root), state)
    return state


__all__ = [
    "MARKERS",
    "OnboardingState",
    "build_prompt",
    "confirm_drafts",
    "load_state",
    "maybe_onboard",
    "parse_sections",
    "run_onboarding",
    "save_state",
    "skip_onboarding",
]
