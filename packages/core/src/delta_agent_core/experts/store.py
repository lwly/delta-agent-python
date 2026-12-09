"""expert 三层发现与工具白名单收窄（T11，P1-17 F-39）。

发现层次（复用 skills/layered 机制口径）：用户级 ``~/.delta-py/experts/`` <
项目级 ``<root>/.delta-py/experts/``，同名**项目级覆盖用户级**。单包损坏只记
入该包 ``errors[]``，不中断发现。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from delta_agent_shared import ConfigDirs
from delta_agent_shared.config import DIR_NAME

from ..tools.registry import RestrictedRegistry, ToolRegistry
from .parser import ExpertPackage, parse_expert_package


class ExpertStore:
    """expert 包发现合并（轻量对象：每次构造重扫目录，包删除自然降级）。"""

    def __init__(self, project_root: Path | str | None = None) -> None:
        self._packages: dict[str, ExpertPackage] = {}
        roots: list[Path] = [ConfigDirs.user_dir() / "experts"]
        if project_root is not None:
            roots.append(Path(project_root) / DIR_NAME / "experts")
        for base in roots:
            if not base.is_dir():
                continue
            for pkg_dir in sorted(base.iterdir()):
                if not pkg_dir.is_dir():
                    continue
                pkg = parse_expert_package(pkg_dir)
                self._packages[pkg_dir.name] = pkg

    def names(self) -> list[str]:
        return sorted(self._packages)

    def get(self, name: str) -> ExpertPackage | None:
        """按目录名取包；不存在（含包已删除）返回 None → 调用方降级无专家。"""
        return self._packages.get(name)

    def items(self) -> list[tuple[str, ExpertPackage]]:
        return sorted(self._packages.items())


def restrict_registry(
    registry: ToolRegistry, allowed: Iterable[str]
) -> RestrictedRegistry:
    """按白名单收窄注册表（**只减不增**：非 read 能力/父表未登记一律剔除，
    缺省网关为 plan 只读档——与白名单构成双保险）。"""
    return RestrictedRegistry(registry, allowed)


__all__ = ["ExpertStore", "restrict_registry"]
