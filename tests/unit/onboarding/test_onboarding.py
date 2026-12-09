"""onboarding 单测（T14 P1-18：扫描/分段解析容错/状态机/confirm 不覆盖红线）。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

from delta_agent_core.llm.provider import ChatRequest, LLMProvider
from delta_agent_core.onboarding import (
    OnboardingState,
    confirm_drafts,
    load_state,
    maybe_onboard,
    parse_sections,
    run_onboarding,
    scan_project,
    skip_onboarding,
)
from delta_agent_shared import ConfigDirs, DeltaError, Message, ModelInfo, StreamEvent

MARKER_TEXT = (
    "===SUMMARY===\n这是一个 demo 项目。\n"
    "===AGENT_MD===\n# Agent 说明\n使用 uv 管理依赖。\n"
    "===MEMORY_MD===\n- 测试入口 pytest\n- 用 uv run 执行脚本"
)


class StubOnboardProvider(LLMProvider):
    """桩 Provider：返回预置文本；error=True 时产出 error 事件。"""

    provider_id = "stub"

    def __init__(self, text: str = MARKER_TEXT, *, error: bool = False) -> None:
        self.text = text
        self.error = error
        self.calls = 0

    async def chat(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.calls += 1
        if self.error:
            yield StreamEvent(type="error", message="stub error", retriable=False)
            yield StreamEvent(type="done")
            return
        yield StreamEvent(type="text_delta", text=self.text)
        yield StreamEvent(type="done")

    async def list_models(self) -> list[ModelInfo]:
        return []

    def estimate_tokens(self, messages: list[Message]) -> int:
        return 0


def _drafts(root: Path) -> tuple[Path, Path, Path]:
    base = ConfigDirs.project_dir(root)
    return (
        base / "agent.md.draft",
        base / "MEMORY.md.draft",
        base / "onboarding.json",
    )


# ── 扫描 ──────────────────────────────────────────────────────────────────

def test_scan_depth_limit(tmp_path: Path) -> None:
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (deep / "deep.txt").write_text("x")
    (tmp_path / "a" / "b" / "mid.txt").write_text("x")
    result = scan_project(tmp_path)
    assert any("a/b/mid.txt" in f for f in result.files)
    assert not any("deep.txt" in f for f in result.files)


def test_scan_skip_noise_dirs(tmp_path: Path) -> None:
    for d in ("node_modules", ".git", ".delta-py"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "x.js").write_text("x")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x")
    result = scan_project(tmp_path)
    joined = "\n".join(result.files)
    assert "src/main.py" in joined
    assert "node_modules" not in joined
    assert ".git/" not in joined
    assert ".delta-py" not in joined


def test_scan_entries_cap(tmp_path: Path) -> None:
    for i in range(350):
        (tmp_path / f"f{i:03d}.txt").write_text("x")
    result = scan_project(tmp_path)
    assert len(result.files) <= 300
    assert result.truncated_files


def test_scan_readme_head_truncated(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("R" * 5000)
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n")
    result = scan_project(tmp_path)
    assert result.readme is not None
    assert len(result.readme) <= 2001 + 1  # 2k + 截断标记
    assert "demo" in result.manifests["pyproject.toml"]


def test_scan_render_input_cap(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("R" * 2000)
    for i in range(300):
        (tmp_path / f"{'n' * 60}{i}.txt").write_text("x" * 60)
    text = scan_project(tmp_path).render()
    assert len(text) <= 16_000 + 20


# ── 分段解析 ──────────────────────────────────────────────────────────────

def test_parse_markers_full() -> None:
    sections = parse_sections(MARKER_TEXT)
    assert sections is not None
    assert sections["summary"] == "这是一个 demo 项目。"
    assert "uv 管理依赖" in sections["agent_md"]
    assert "pytest" in sections["memory_md"]


def test_parse_markers_partial() -> None:
    sections = parse_sections("===SUMMARY===\n只有摘要")
    assert sections == {"summary": "只有摘要", "agent_md": "", "memory_md": ""}


def test_parse_fallback_fenced_json() -> None:
    text = '前言\n```json\n{"summary": "S", "agentMd": "A", "memoryMd": "M"}\n```\n后记'
    assert parse_sections(text) == {"summary": "S", "agent_md": "A", "memory_md": "M"}


def test_parse_fallback_fenced_json_snake_keys() -> None:
    text = '```json\n{"summary": "S", "agent_md": "A", "memory_md": "M"}\n```'
    assert parse_sections(text) == {"summary": "S", "agent_md": "A", "memory_md": "M"}


def test_parse_failure_returns_none() -> None:
    assert parse_sections("没有任何标记或 JSON 的自由文本") is None


# ── 状态机 ────────────────────────────────────────────────────────────────

async def test_run_onboarding_writes_drafts(tmp_path: Path) -> None:
    provider = StubOnboardProvider()
    state = await run_onboarding(provider, tmp_path)
    draft_agent, draft_memory, state_file = _drafts(tmp_path)
    assert state.status == "draft"
    assert "uv 管理依赖" in draft_agent.read_text("utf-8")
    assert "pytest" in draft_memory.read_text("utf-8")
    saved = json.loads(state_file.read_text("utf-8"))
    assert saved["status"] == "draft"
    assert saved["summary"] == "这是一个 demo 项目。"


async def test_run_onboarding_skips_when_drafted(tmp_path: Path) -> None:
    provider = StubOnboardProvider()
    await run_onboarding(provider, tmp_path)
    state = await run_onboarding(provider, tmp_path)
    assert state.status == "draft"
    assert provider.calls == 1  # 未 force 不重复调用


async def test_run_onboarding_force_reruns(tmp_path: Path) -> None:
    provider = StubOnboardProvider()
    await run_onboarding(provider, tmp_path)
    state = await run_onboarding(provider, tmp_path, force=True)
    assert state.status == "draft"
    assert provider.calls == 2


async def test_run_onboarding_llm_error_keeps_pending(tmp_path: Path) -> None:
    provider = StubOnboardProvider(error=True)
    try:
        await run_onboarding(provider, tmp_path)
        raise AssertionError("应抛 DeltaError")
    except DeltaError:
        pass
    assert load_state(tmp_path).status == "pending"


async def test_run_onboarding_unparsable_keeps_pending(tmp_path: Path) -> None:
    provider = StubOnboardProvider(text="自由发挥的输出，没有分段标记也没有 JSON")
    try:
        await run_onboarding(provider, tmp_path)
        raise AssertionError("应抛 DeltaError")
    except DeltaError:
        pass
    assert load_state(tmp_path).status == "pending"


async def test_maybe_onboard_auto_off(tmp_path: Path) -> None:
    from delta_agent_core.onboarding.index import save_state

    save_state(tmp_path, OnboardingState(status="pending", auto=False))
    provider = StubOnboardProvider()
    assert await maybe_onboard(provider, tmp_path) is None
    assert provider.calls == 0


async def test_maybe_onboard_failure_silent(tmp_path: Path) -> None:
    provider = StubOnboardProvider(error=True)
    assert await maybe_onboard(provider, tmp_path) is None
    assert load_state(tmp_path).status == "pending"  # 失败静默留 pending


async def test_maybe_onboard_skips_non_pending(tmp_path: Path) -> None:
    provider = StubOnboardProvider()
    await run_onboarding(provider, tmp_path)
    assert await maybe_onboard(provider, tmp_path) is None


async def test_maybe_onboard_skips_fake_provider(tmp_path: Path) -> None:
    # fake 是脚本化 E2E 适配器：直调 chat 会消耗/打乱剧情，自动触发应跳过
    from delta_agent_core.llm.fake import FakeProvider

    provider = FakeProvider("scripted")
    assert await maybe_onboard(provider, tmp_path) is None
    assert provider.calls == 0


# ── confirm 不覆盖红线 ────────────────────────────────────────────────────

async def test_confirm_writes_targets(tmp_path: Path) -> None:
    await run_onboarding(StubOnboardProvider(), tmp_path)
    outcomes = confirm_drafts(tmp_path)
    assert outcomes == {"agent.md": "written", "MEMORY.md": "written"}
    assert load_state(tmp_path).status == "confirmed"
    assert "uv 管理依赖" in (ConfigDirs.project_file(tmp_path, "agent_md")).read_text("utf-8")
    assert "pytest" in (ConfigDirs.project_file(tmp_path, "memory_md")).read_text("utf-8")


async def test_confirm_never_overwrites_existing(tmp_path: Path) -> None:
    await run_onboarding(StubOnboardProvider(), tmp_path)
    target = ConfigDirs.project_file(tmp_path, "agent_md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("用户手写内容，绝不覆盖", "utf-8")
    outcomes = confirm_drafts(tmp_path)
    assert outcomes["agent.md"] == "conflict"
    assert outcomes["MEMORY.md"] == "written"
    # 红线：目标原样保留，草案同样保留供手工合并
    assert target.read_text("utf-8") == "用户手写内容，绝不覆盖"
    draft_agent, draft_memory, _ = _drafts(tmp_path)
    assert "uv 管理依赖" in draft_agent.read_text("utf-8")


def test_confirm_without_drafts(tmp_path: Path) -> None:
    outcomes = confirm_drafts(tmp_path)
    assert set(outcomes.values()) == {"missing"}
    assert load_state(tmp_path).status == "pending"  # 无可确认不推进状态


def test_skip_sets_status(tmp_path: Path) -> None:
    state = skip_onboarding(tmp_path)
    assert state.status == "skipped"
    assert load_state(tmp_path).status == "skipped"


def test_load_state_corrupt_defaults_pending(tmp_path: Path) -> None:
    state_file = _drafts(tmp_path)[2]
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("{broken json", "utf-8")
    assert load_state(tmp_path).status == "pending"
    assert load_state(tmp_path).auto is True


def test_state_roundtrip_unknown_status(tmp_path: Path) -> None:
    state_file = _drafts(tmp_path)[2]
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"status": "weird", "auto": False}), "utf-8")
    state = load_state(tmp_path)
    assert state.status == "pending"
    assert state.auto is False
