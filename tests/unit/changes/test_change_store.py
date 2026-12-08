"""FileChangeStore 单测（T09 验收 1）：快照/回滚往返、检查点回退、rolled_back 标记。"""

from __future__ import annotations


async def test_record_and_list(change_env) -> None:  # type: ignore[no-untyped-def]
    target = change_env.root / "a.txt"
    target.write_text("v1", encoding="utf-8")
    cid = await change_env.changes.record_change(
        change_env.session_id, "write_file", "a.txt", str(target), before=None, after="v1"
    )
    records = await change_env.changes.list_changes(change_env.session_id)
    assert len(records) == 1
    rec = records[0]
    assert rec.id == cid
    assert rec.tool == "write_file"
    assert rec.path == "a.txt"
    assert rec.path_abs == str(target)
    assert rec.before is None and rec.after == "v1"
    assert rec.rolled_back is False


async def test_rollback_round_trip(change_env) -> None:  # type: ignore[no-untyped-def]
    """写→快照→回滚→文件恢复：新建再编辑，全量回滚后回到「文件不存在」。"""
    target = change_env.root / "a.txt"
    await change_env.changes.record_change(
        change_env.session_id, "write_file", "a.txt", str(target), before=None, after="v1"
    )
    target.write_text("v1", encoding="utf-8")
    await change_env.changes.record_change(
        change_env.session_id, "edit_file", "a.txt", str(target), before="v1", after="v2"
    )
    target.write_text("v2", encoding="utf-8")

    result = await change_env.changes.rollback_to(change_env.session_id, str(change_env.root))
    assert result.ok
    assert len(result.rolled_back_ids) == 2
    assert not target.exists()  # 最早的 before=None → 恢复为不存在
    records = await change_env.changes.list_changes(change_env.session_id)
    assert all(r.rolled_back for r in records)


async def test_rollback_to_checkpoint(change_env) -> None:  # type: ignore[no-untyped-def]
    """rollback_to(id2)：恢复到 id2 写前状态；id1 保持生效；id2/id3 标记回滚。"""
    target = change_env.root / "a.txt"
    id1 = await change_env.changes.record_change(
        change_env.session_id, "write_file", "a.txt", str(target), before=None, after="v1"
    )
    target.write_text("v1", encoding="utf-8")
    id2 = await change_env.changes.record_change(
        change_env.session_id, "edit_file", "a.txt", str(target), before="v1", after="v2"
    )
    target.write_text("v2", encoding="utf-8")
    id3 = await change_env.changes.record_change(
        change_env.session_id, "edit_file", "a.txt", str(target), before="v2", after="v3"
    )
    target.write_text("v3", encoding="utf-8")

    result = await change_env.changes.rollback_to(
        change_env.session_id, str(change_env.root), before_id=id2
    )
    assert result.ok
    assert sorted(result.rolled_back_ids) == sorted([id2, id3])
    assert target.read_text(encoding="utf-8") == "v1"  # id2 的 before
    pending = await change_env.changes.pending_changes(change_env.session_id)
    assert [r.id for r in pending] == [id1]


async def test_rollback_to_missing_checkpoint(change_env) -> None:  # type: ignore[no-untyped-def]
    result = await change_env.changes.rollback_to(change_env.session_id, str(change_env.root), 999)
    assert not result.ok
    assert any("检查点不存在" in e for e in result.errors)


async def test_summary_counts(change_env) -> None:  # type: ignore[no-untyped-def]
    a = change_env.root / "a.txt"
    b = change_env.root / "b.txt"
    await change_env.changes.record_change(
        change_env.session_id, "write_file", "a.txt", str(a), before=None, after="1"
    )
    id2 = await change_env.changes.record_change(
        change_env.session_id, "write_file", "b.txt", str(b), before=None, after="2"
    )
    await change_env.changes.rollback_to(change_env.session_id, str(change_env.root), id2)
    summary = await change_env.changes.summary(change_env.session_id)
    assert (summary.total, summary.pending, summary.rolled_back) == (2, 1, 1)
    assert [f.path for f in summary.files] == ["a.txt", "b.txt"]
    assert summary.files[1].rolled_back is True
