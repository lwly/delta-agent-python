"""SessionService 路由接线单测：压缩摘要 aux 用量归因落库 + 预算累计（T14 P1-13）。

aux Provider 实例级集成（RoutedSummarizer ↔ compressor ↔ 用量回调）已在
``tests/unit/llm/test_router.py`` 覆盖；本文件验证 service 侧 ``_aux_usage_recorder``
的落库口径（usage 表按 model 归因、预算同步累计）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from delta_agent_core.context.budget import BudgetManager, UsageDelta
from delta_agent_core.llm.fake import FakeProvider
from delta_agent_core.session.service import SessionService


async def test_aux_usage_recorder_writes_model_attributed_row(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    svc = await SessionService.create(
        db_path=tmp_path / "agent.db",
        provider=FakeProvider("scripted"),
        project_root=str(proj),
    )
    try:
        project_id = await svc.ensure_project(str(proj))
        handle = await svc.open_session(project_id)
        budget = BudgetManager()
        used_before = budget.used_tokens

        record = svc._aux_usage_recorder(handle.session_id, budget)
        delta = UsageDelta(input_tokens=111, output_tokens=22, cost=0.003)
        await record(delta, "aux-model-x")

        async with svc.store.conn.execute(
            "SELECT input_tokens, output_tokens, cost_usd, model FROM usage "
            "WHERE session_id = ? ORDER BY rowid DESC LIMIT 1",
            (handle.session_id,),
        ) as cur:
            row = await cur.fetchone()
        assert row is not None
        assert row["input_tokens"] == 111
        assert row["output_tokens"] == 22
        assert row["cost_usd"] == pytest.approx(0.003)
        assert row["model"] == "aux-model-x"

        assert budget.used_input_tokens == used_before + 111
        assert budget.used_output_tokens == 22
        assert budget.used_cost == pytest.approx(0.003)
    finally:
        await svc.close()
