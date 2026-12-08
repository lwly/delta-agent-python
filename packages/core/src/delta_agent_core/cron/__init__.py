"""F-22 cron 定时任务（T13，P1-08）：表达式解析、任务存储、调度与执行。

本模块的「cron 任务」指的是 delta-py 自管的定时 prompt 任务
（``~/.delta-py/cron.json``），不是系统 crontab 条目。

- ``parse``：5 字段 cron 表达式 + ``@`` 别名（vixie 口径：dom/dow 双限定时 OR）；
- ``store``：任务存储 + 运行锁 CAS + tmp+rename 原子写；
- ``spawn_executor``：执行 = spawn 子进程 ``delta-py run ... --json``（隔离）；
- ``runner``：单任务执行编排（锁 → spawn → 逐项合并落盘）；
- ``scheduler``：tick 调度循环（serve 托管 / daemon 命令）。
"""

from .parse import CronExpr, CronParseError, next_run, parse_cron
from .store import CronJob, CronStore, LastRun, lock_token

__all__ = [
    "CronExpr",
    "CronParseError",
    "CronJob",
    "CronStore",
    "LastRun",
    "lock_token",
    "next_run",
    "parse_cron",
]
