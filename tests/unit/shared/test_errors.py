"""错误分层与退出码契约（骨架期 0/1，2–5 占位）。"""

from __future__ import annotations

import pytest

from delta_agent_shared import errors
from delta_agent_shared.errors import (
    EXIT_GENERIC_ERROR,
    EXIT_OK,
    BudgetExceededError,
    DeltaError,
    ProviderError,
    SandboxError,
    StorageError,
    ToolError,
)


@pytest.mark.parametrize(
    ("cls", "code"),
    [
        (ProviderError, "provider_error"),
        (ToolError, "tool_error"),
        (SandboxError, "sandbox_error"),
        (BudgetExceededError, "budget_exceeded"),
        (StorageError, "storage_error"),
    ],
)
def test_hierarchy_and_codes(cls: type[DeltaError], code: str) -> None:
    assert issubclass(cls, DeltaError)
    err = cls("boom")
    assert err.code == code
    assert err.message == "boom"
    assert str(err) == "boom"


def test_base_error_default_code_and_override() -> None:
    assert DeltaError("x").code == "delta_error"
    assert DeltaError("x", code="custom").code == "custom"


def test_exit_codes_skeleton() -> None:
    assert EXIT_OK == 0
    assert EXIT_GENERIC_ERROR == 1
    # 2–5 为占位常量（语义 T08/N5 拍板），此处仅断言取值与 TS F-29 参考口径一致
    assert errors.EXIT_ENGINE_FATAL == 2
    assert errors.EXIT_MAX_TURNS == 3
    assert errors.EXIT_BUDGET_EXHAUSTED == 4
    assert errors.EXIT_INTERRUPTED == 5


def test_import_smoke() -> None:
    from delta_agent_shared.errors import EXIT_OK as ok

    assert ok == 0