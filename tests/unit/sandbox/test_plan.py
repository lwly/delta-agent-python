"""降级链纯函数：表驱动全格 + 文案三段契约。"""

from __future__ import annotations

import pytest

from delta_agent_core.sandbox.plan import (
    ResolvePlanInput,
    build_unavailable_message,
    resolve_execution_plan,
    unavailable_image_label,
)
from delta_agent_core.sandbox.types import SandboxConfig, SandboxProbeResult

AVAILABLE = SandboxProbeResult(available=True, detail="ok", probed_at=1.0)
UNAVAILABLE = SandboxProbeResult(
    available=False, reason="daemon_down", detail="daemon down", probed_at=1.0
)


def _plan(
    mode: str,
    fallback: str,
    probe,
    interactive: bool,
    approved: bool = False,
    enforce: bool = False,
):
    return resolve_execution_plan(
        ResolvePlanInput(
            config=SandboxConfig(mode=mode, fallback=fallback, enforce=enforce),  # type: ignore[arg-type]
            probe=probe,
            interactive=interactive,
            degrade_approved=approved,
        )
    )


class TestResolveExecutionPlan:
    def test表驱动_全格(self) -> None:
        cases = [
            # (mode, fallback, probe, interactive, approved, enforce, 期望action, 期望reason)
            ("local", "deny", AVAILABLE, False, False, False, "local", "mode_local"),
            ("local", "deny", None, False, False, False, "local", "mode_local"),
            ("docker", "deny", AVAILABLE, False, False, False, "docker", "docker_ready"),
            ("seatbelt", "deny", AVAILABLE, False, False, False, "seatbelt", "seatbelt_ready"),
            ("docker", "deny", UNAVAILABLE, False, False, True, "deny", "enforced_deny"),
            ("docker", "deny", UNAVAILABLE, False, False, False, "deny", "fallback_deny"),
            ("docker", "ask", UNAVAILABLE, False, False, False, "deny", "fallback_ask_headless"),
            ("docker", "ask", UNAVAILABLE, True, True, False, "local", "degrade_approved"),
            ("docker", "ask", UNAVAILABLE, True, False, False, "ask", "fallback_ask"),
            ("docker", "local", UNAVAILABLE, False, False, False, "local", "fallback_local"),
            # probe=None 视同不可用（宁可拒绝也不静默降级）
            ("docker", "deny", None, True, False, False, "deny", "fallback_deny"),
            ("seatbelt", "ask", None, True, False, False, "ask", "fallback_ask"),
        ]
        for mode, fallback, probe, interactive, approved, enforce, action, reason in cases:
            plan = _plan(mode, fallback, probe, interactive, approved, enforce)
            assert (plan.action, plan.reason) == (action, reason), (
                f"mode={mode} fallback={fallback} probe={probe} interactive={interactive} "
                f"approved={approved} enforce={enforce}"
            )


class TestBuildUnavailableMessage:
    def test三段契约_判定依据后果与两个动作(self) -> None:
        msg = build_unavailable_message(
            reason="daemon_down",
            detail="daemon down",
            fallback="deny",
            image="node:22-bookworm-slim",
            enforced=False,
            interactive=False,
        )
        assert "[sandbox] Docker 不可用：daemon down" in msg
        assert "命令未执行" in msg
        assert "下一步任选其一" in msg
        assert "1)" in msg and "2)" in msg

    def test_enforce不给假动作(self) -> None:
        msg = build_unavailable_message(
            reason="daemon_down",
            detail="x",
            fallback="deny",
            image="node:22",
            enforced=True,
            interactive=True,
        )
        assert 'fallback":"ask"' not in msg
        assert "联系项目维护者" in msg

    def test_headless_ask文案(self) -> None:
        msg = build_unavailable_message(
            reason="cli_missing",
            detail="no docker",
            fallback="ask",
            image="node:22",
            enforced=False,
            interactive=False,
        )
        assert "headless" in msg

    def test_seatbelt后端文案指向(self) -> None:
        msg = build_unavailable_message(
            reason="cli_missing",
            detail="no sandbox-exec",
            fallback="deny",
            image="node:22",
            enforced=False,
            interactive=False,
            backend="seatbelt",
        )
        assert "Seatbelt 沙箱 不可用" in msg
        assert "仅 macOS" in msg

    def test_reason_first_action对照(self) -> None:
        for reason, expect in (
            ("cli_missing", "安装 Docker"),
            ("permission_denied", "docker 组"),
            ("timeout", "重启 Docker"),
            ("image_unavailable", "delta-py sandbox pull"),
        ):
            msg = build_unavailable_message(
                reason=reason,
                detail="x",
                fallback="deny",
                image="node:22",
                enforced=False,
                interactive=False,
            )
            assert expect in msg, f"{reason} → 缺 {expect}"

    def test_unavailable_image_label(self) -> None:
        assert unavailable_image_label("mine:1") == "mine:1"
        assert unavailable_image_label("") == "node:22-bookworm-slim"
        assert unavailable_image_label(None) == "node:22-bookworm-slim"


@pytest.mark.parametrize(
    "reason", ["timeout", "cli_missing", "permission_denied", "image_unavailable", "daemon_down"]
)
def test_first_action_covers_reasons(reason: str) -> None:
    msg = build_unavailable_message(
        reason=reason,
        detail="d",
        fallback="deny",
        image="i",
        enforced=False,
        interactive=False,
    )
    assert msg.splitlines()[0].startswith("[sandbox]")
