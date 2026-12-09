"""配置目录约定 —— 路径解析的**唯一来源**（隔离红线实现点，K6 v1.1）。

本模块的「配置目录」指的是 Python 版专属的 ``~/.delta-py/``（用户级）与
``<root>/.delta-py/``（项目级），**不是** TS 版的同名去 ``-py`` 目录。

🔴 隔离红线：Python 版任何代码路径不得读/写 TS 版配置目录（用户级与项目级）。
所有路径解析必须经过本模块；业务代码禁止硬编码配置目录字样。
文件格式沿用 TS 版相同结构（便于对照与人工迁移），但两版目录互不感知。
"""

from __future__ import annotations

from pathlib import Path

DIR_NAME = ".delta-py"
"""配置目录名（用户级与项目级共用）。唯一合法取值，禁止在业务代码中另行拼写。"""

FILES: dict[str, str] = {
    # 用户级 ~/.delta-py/
    "models": "models.json",
    "mcp": "mcp.json",
    "cron": "cron.json",
    "notify": "notify.json",
    "hooks": "hooks.json",
    "sandbox": "sandbox.json",
    "db": "agent.db",
    "secret_key": "secret.key",
    "plugin_trust": "plugin-trust.json",  # 远期
    # 项目级 <root>/.delta-py/（mcp.json / models.json / hooks.json / sandbox.json 同名复用）
    "agent_md": "agent.md",
    "skills": "skills",
    # T14 P1-18 项目 onboarding（项目级）
    "onboarding": "onboarding.json",
    "memory_md": "MEMORY.md",
    "agent_md_draft": "agent.md.draft",
    "memory_md_draft": "MEMORY.md.draft",
}
"""语义名 → 文件/目录名 的唯一映射。新增配置文件先在此登记。"""


class ConfigDirs:
    """全部基于 ``~/.delta-py`` 与 ``<root>/.delta-py`` 的路径解析。

    home 解析依赖 ``Path.home()``（POSIX 读 HOME，Windows 读 USERPROFILE），
    测试可通过隔离 HOME/USERPROFILE 实现零污染。
    """

    @staticmethod
    def user_dir() -> Path:
        """用户级配置目录 ``~/.delta-py/``。"""
        return Path.home() / DIR_NAME

    @staticmethod
    def project_dir(root: Path) -> Path:
        """项目级配置目录 ``<root>/.delta-py/``。"""
        return root / DIR_NAME

    @staticmethod
    def db_path() -> Path:
        """独立会话库 ``~/.delta-py/agent.db``。"""
        return ConfigDirs.user_dir() / FILES["db"]

    @staticmethod
    def secret_key_path() -> Path:
        """Key 加密 master key ``~/.delta-py/secret.key``（权限 0600，T02 落地）。"""
        return ConfigDirs.user_dir() / FILES["secret_key"]

    @staticmethod
    def user_file(key: str) -> Path:
        """按 FILES 语义名取用户级文件路径。"""
        return ConfigDirs.user_dir() / FILES[key]

    @staticmethod
    def project_file(root: Path, key: str) -> Path:
        """按 FILES 语义名取项目级文件路径。"""
        return ConfigDirs.project_dir(root) / FILES[key]