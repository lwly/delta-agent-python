"""Router/Worker 委派子系统（T10，P1-16，F-58）。

本包的「委派」指的是 Router 会话把目标拆解为 worker_tasks 表任务、Worker
临时独立会话执行、结果经 task_inbox 送达 Router 的跨会话编排，**不是**
Plan/Multi-Agent 的进程内 tasks 表节点池（glossary §3 vs §4，两表禁止合并），
也不是子代理工具 task（P1-10，同进程内联执行）。

模块分工：

- ``types``：七态状态机、severity、WorkerTask/InboxItem 模型与迁移函数；
- ``store``：WorkerTaskStore（原子认领/并发上限/租约）+ TaskInboxStore；
- ``ledger``：Router 台账（4k token 预算裁剪，needs_decision/interrupt 永不裁）；
- ``dispatcher``：RouterDispatcher——pump 循环 + Worker 会话执行 + 看门狗三级
  + pump_digest 防自激；
- ``tools``：dispatch_task / task_status（Router 会话仅有的两个工具）；
- ``preflight``：pump 启动前置检查。
"""

from typing import Any

from .ledger import build_router_ledger
from .store import TaskInboxStore, WorkerTaskStore
from .types import (
    INBOX_SEVERITIES,
    WORKER_STATUS_TRANSITIONS,
    InboxItem,
    InboxSeverity,
    WorkerTask,
    WorkerTaskStatus,
)

__all__ = [
    "INBOX_SEVERITIES",
    "InboxItem",
    "InboxSeverity",
    "RouterDispatcher",
    "TaskInboxStore",
    "WORKER_STATUS_TRANSITIONS",
    "WorkerTask",
    "WorkerTaskStatus",
    "WorkerTaskStore",
    "build_router_ledger",
]


def __getattr__(name: str) -> Any:  # pragma: no cover — 惰性导出避免 host→dispatcher 重依赖
    if name == "RouterDispatcher":
        from .dispatcher import RouterDispatcher

        return RouterDispatcher
    raise AttributeError(name)
