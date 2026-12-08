"""T11 SessionService 专家绑定单测：绑定落库 / team 强制 react / 包删降级 /
子代理运行器注入 / 预置技能装载。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from delta_agent_core.engine.base import RunInput
from delta_agent_core.llm.provider import LLMProvider
from delta_agent_core.session.service import SessionService
from delta_agent_shared import ModelInfo, StreamEvent


class RecordingProvider(LLMProvider):
    """脚本化桩 Provider：记录 ChatRequest 供断言 system prompt。"""

    provider_id = "recording-task11"

    def __init__(self, text: str = "好的。") -> None:
        self.text = text
        self.requests: list[Any] = []

    async def chat(self, req: Any) -> AsyncIterator[StreamEvent]:
        self.requests.append(req)
        yield StreamEvent(type="text_delta", text=self.text)
        yield StreamEvent(type="usage", input_tokens=10, output_tokens=5)
        yield StreamEvent(type="done")

    async def list_models(self) -> list[ModelInfo]:
        return []

    def estimate_tokens(self, messages: list[Any]) -> int:
        return 0


def _write_agent_pkg(root: Path, name: str, prompt: str) -> None:
    pkg = root / ".delta-py" / "experts" / name
    (pkg / "agents").mkdir(parents=True)
    (pkg / "expert.json").write_text(
        json.dumps(
            {"name": name, "expert_type": "agent", "agent_name": "main"}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    (pkg / "agents" / "main.md").write_text(prompt, encoding="utf-8")


def _write_team_pkg(root: Path, name: str, lead_prompt: str) -> None:
    pkg = root / ".delta-py" / "experts" / name
    (pkg / "agents").mkdir(parents=True)
    (pkg / "expert.json").write_text(
        json.dumps(
            {
                "name": name,
                "expert_type": "team",
                "members": ["lead", "coder"],
                "team_info": {"lead": "lead"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (pkg / "agents" / "lead.md").write_text(lead_prompt, encoding="utf-8")
    (pkg / "agents" / "coder.md").write_text(
        "---\nname: coder\ntools: read_file\n---\n我是 coder", encoding="utf-8"
    )


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[tuple[SessionService, RecordingProvider]]:
    provider = RecordingProvider()
    svc = await SessionService.create(
        db_path=tmp_path / "agent.db", provider=provider, project_root=str(tmp_path)
    )
    yield svc, provider
    await svc.close()


async def test_expert_binding_persisted_and_injected(
    tmp_path: Path, service: tuple[SessionService, RecordingProvider]
) -> None:
    svc, provider = service
    _write_agent_pkg(tmp_path, "review", "你是评审专家。")
    svc2 = await SessionService.create(
        db_path=tmp_path / "agent.db",
        provider=provider,
        project_root=str(tmp_path),
        expert="review",
    )
    try:
        project_id = await svc2.ensure_project(str(tmp_path))
        handle = await svc2.open_session(project_id)
        assert handle.mode == "react"
        row = await svc2.store.get_session(handle.session_id)
        assert row is not None
        assert row.expert == "review"
        assert row.expert_type == "agent"
        events = [ev async for ev in svc2.send(handle.session_id, RunInput(text="检查一下"))]
        assert any(ev.type == "done" for ev in events)
        system_text = provider.requests[0].system_static or ""
        assert "你是评审专家。" in system_text
        # 子代理运行器已按会话注入
        assert handle.session_id in svc2._subagents
    finally:
        await svc2.close()


async def test_team_expert_forces_react_mode(tmp_path: Path) -> None:
    _write_team_pkg(tmp_path, "teamx", "我是团队 lead。")
    svc = await SessionService.create(
        db_path=tmp_path / "t.db",
        provider=RecordingProvider(),
        project_root=str(tmp_path),
        expert="teamx",
        mode="multi_agent",
    )
    try:
        project_id = await svc.ensure_project(str(tmp_path))
        handle = await svc.open_session(project_id)
        assert handle.mode == "react"  # team 强制 react
        row = await svc.store.get_session(handle.session_id)
        assert row is not None and row.expert_type == "team"
    finally:
        await svc.close()


async def test_deleted_package_degrades_to_no_expert(
    tmp_path: Path, service: tuple[SessionService, RecordingProvider]
) -> None:
    svc, provider = service
    _write_agent_pkg(tmp_path, "review", "你是评审专家。")
    svc2 = await SessionService.create(
        db_path=tmp_path / "agent.db",
        provider=provider,
        project_root=str(tmp_path),
        expert="review",
    )
    try:
        project_id = await svc2.ensure_project(str(tmp_path))
        handle = await svc2.open_session(project_id)
        # 包删除 → send 期降级无专家
        import shutil

        shutil.rmtree(tmp_path / ".delta-py" / "experts" / "review")
        events = [ev async for ev in svc2.send(handle.session_id, RunInput(text="hi"))]
        assert any(ev.type == "done" for ev in events)
        system_text = provider.requests[0].system_static or ""
        assert "你是评审专家。" not in system_text
    finally:
        await svc2.close()


async def test_expert_skills_preloaded(tmp_path: Path) -> None:
    # 预置技能：expert.skills 指向的 Skill 装载进已加载集合（L6 第二阶段注入）
    skill_dir = tmp_path / ".delta-py" / "skills" / "deploy"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: 部署\n---\n部署步骤正文", encoding="utf-8"
    )
    pkg = tmp_path / ".delta-py" / "experts" / "review"
    (pkg / "agents").mkdir(parents=True)
    (pkg / "expert.json").write_text(
        json.dumps(
            {
                "name": "review",
                "expert_type": "agent",
                "agent_name": "main",
                "skills": ["deploy", "不存在的技能"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (pkg / "agents" / "main.md").write_text("专家提示词", encoding="utf-8")
    provider = RecordingProvider()
    svc = await SessionService.create(
        db_path=tmp_path / "s.db", provider=provider, project_root=str(tmp_path), expert="review"
    )
    try:
        project_id = await svc.ensure_project(str(tmp_path))
        handle = await svc.open_session(project_id)
        events = [ev async for ev in svc.send(handle.session_id, RunInput(text="hi"))]
        assert any(ev.type == "done" for ev in events)
        system_text = provider.requests[0].system_static or ""
        assert "部署步骤正文" in system_text  # 预置技能全文已注入
    finally:
        await svc.close()
