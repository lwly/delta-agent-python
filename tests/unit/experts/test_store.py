"""T11 P1-17 ExpertStore 三层发现与 restrict_registry 只减不增单测。"""

from __future__ import annotations

import json
from pathlib import Path

from delta_agent_core.experts import parse_expert_package
from delta_agent_core.experts.store import ExpertStore, restrict_registry
from delta_agent_core.tools.permissions import TOOL_CAPABILITY
from delta_agent_core.tools.registry import ToolRegistry
from delta_agent_shared.errors import DeltaError


def _write_manifest(base: Path, name: str, display: str) -> None:
    pkg = base / name
    (pkg / "agents").mkdir(parents=True)
    (pkg / "expert.json").write_text(
        json.dumps(
            {"name": name, "expert_type": "agent", "agent_name": "main", "display_name": display},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (pkg / "agents" / "main.md").write_text("提示词", encoding="utf-8")


def test_store_user_and_project_layers(isolated_home: Path, tmp_path: Path) -> None:
    _write_manifest(isolated_home / ".delta-py" / "experts", "review", "用户级评审")
    _write_manifest(tmp_path / "proj" / ".delta-py" / "experts", "review", "项目级评审")
    _write_manifest(tmp_path / "proj" / ".delta-py" / "experts", "deploy", "项目专属")

    store = ExpertStore(tmp_path / "proj")
    assert store.names() == ["deploy", "review"]
    review = store.get("review")
    assert review is not None
    assert review.display_name == "项目级评审"  # 项目级覆盖用户级

    user_only = ExpertStore(None)
    assert user_only.names() == ["review"]
    assert user_only.get("review") is not None
    assert user_only.get("deploy") is None


def test_store_missing_package_degrades(tmp_path: Path) -> None:
    store = ExpertStore(tmp_path)
    assert store.get("不存在") is None


def _parent_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register_builtins()
    return registry


def test_restrict_registry_whitelist_only_reduces() -> None:
    parent = _parent_registry()
    restricted = restrict_registry(
        parent, ["read_file", "write_file", "run_command", "task", "no_such_tool"]
    )
    names = set(restricted.names())
    assert "read_file" in names  # 白名单内的 read 能力保留
    assert "write_file" not in names  # write 能力剔除（只减不增）
    assert "run_command" not in names  # exec 能力剔除
    assert "no_such_tool" not in names  # 父表未登记剔除
    # 白名单外的内置工具不可见
    assert "edit_file" not in names
    # plan 只读网关：直接调用 write 工具名也会被网关拒绝
    spec_names = {s.name for s in restricted.definitions()}
    assert spec_names == names


def test_restrict_registry_register_rejected() -> None:
    from delta_agent_core.tools.builtin.read_file import ReadFileTool

    restricted = restrict_registry(_parent_registry(), ["read_file"])
    try:
        restricted.register(ReadFileTool())
        raise AssertionError("register 应被拒绝")
    except DeltaError as exc:
        assert exc.code == "restricted_registry"


def test_parse_full_loop_store_matches_parser(isolated_home: Path, tmp_path: Path) -> None:
    pkg_dir = isolated_home / ".delta-py" / "experts" / "review"
    (pkg_dir / "agents").mkdir(parents=True)
    (pkg_dir / "expert.json").write_text(
        json.dumps({"name": "review", "expert_type": "agent", "agent_name": "main"}),
        encoding="utf-8",
    )
    (pkg_dir / "agents" / "main.md").write_text("评审提示词", encoding="utf-8")
    store = ExpertStore(None)
    pkg = store.get("review")
    assert pkg is not None
    direct = parse_expert_package(pkg_dir)
    assert pkg.entry_name == direct.entry_name
    assert TOOL_CAPABILITY.get("task") == "read"
