"""BudgetManager：会话级预算守卫（T04，P0-02）。

本模块的「预算」指的是**会话级**（一次 open_session 生命周期内跨多次引擎 run）
累计消耗的 tokens/成本上限（对齐设计文档 §6 T04 行「200k tok/¥5 会话级」），
不是厂商账户配额，也不是单次 run 配额。``record()`` 累加每轮 LLM 调用的
UsageDelta；引擎实例跨 run 复用时用量持续累加属预期语义，会话结束时由调用方
（T05 SessionService）随会话一并丢弃。轮前 ``check()`` 判定耗尽/预警；
耗尽时引擎优雅终止并输出摘要，不抛异常中断。
"""

from __future__ import annotations

from dataclasses import dataclass

from delta_agent_shared import RunContext


@dataclass
class UsageDelta:
    """一轮 LLM 调用的用量增量（来自 StreamEvent(type=usage) 汇总）。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0


@dataclass
class GuardResult:
    """轮前检查结果。``ok=False`` 表示预算耗尽；``warn`` 表示越过预警线。"""

    ok: bool
    warn: bool
    used_pct: float
    message: str


@dataclass
class BudgetAlert:
    """分级告警（T13 P1-12）：经既有 budget_warning 事件 payload 增 level 承载。"""

    level: str  # "50" / "80" / "100"
    used_pct: float


#: 分级阈值（升序）；``100`` 即耗尽线
ALERT_THRESHOLDS: tuple[tuple[float, str], ...] = ((0.5, "50"), (0.8, "80"), (1.0, "100"))


class BudgetManager:
    """会话级预算：默认 200k tokens / 5.0（成本币种与 Usage.cost 口径一致）。

    生命周期 = 会话生命周期：由调用方按会话新建并注入引擎，引擎复用实例、
    跨 run 累加。
    """

    def __init__(
        self,
        token_budget: int = 200_000,
        cost_budget: float = 5.0,
        warn_pct: float = 0.8,
    ) -> None:
        self.token_budget = token_budget
        self.cost_budget = cost_budget
        self.warn_pct = warn_pct
        self.used_input_tokens = 0
        self.used_output_tokens = 0
        self.used_cost = 0.0
        #: 已告警的最高级别（None=未告警过）；每级一次、跨级跳变只发最高级
        self._alerted_level: str | None = None

    @property
    def used_tokens(self) -> int:
        return self.used_input_tokens + self.used_output_tokens

    def record(self, delta: UsageDelta) -> None:
        """累加一轮用量。"""
        self.used_input_tokens += delta.input_tokens
        self.used_output_tokens += delta.output_tokens
        self.used_cost += delta.cost

    def try_reserve(self, tokens: int) -> bool:
        """预留 token 配额（T11 P1-10 子代理 60k 口径，对齐 TS F-31 reserveTokens）。

        剩余预算不足以覆盖预留量时返回 False（不改动计数）；成功则临时计入
        used_input_tokens 占住额度，调用方运行结束必须 ``release()`` 归还并按
        实际用量 ``record()``。
        """
        if tokens <= 0:
            return True
        if self.used_tokens + tokens > self.token_budget:
            return False
        self.used_input_tokens += tokens
        return True

    def release(self, tokens: int) -> None:
        """释放预留（与 try_reserve 成对使用；防御性下限归零）。"""
        self.used_input_tokens = max(0, self.used_input_tokens - tokens)

    def check(self, ctx: RunContext) -> GuardResult:
        """轮前检查（``ctx`` 预留：按会话维度区分预算，M1 单会话内直接判定）。"""
        token_pct = self.used_tokens / self.token_budget if self.token_budget else 0.0
        cost_pct = self.used_cost / self.cost_budget if self.cost_budget else 0.0
        used_pct = max(token_pct, cost_pct)
        if token_pct >= 1.0 or cost_pct >= 1.0:
            if cost_pct >= 1.0 and token_pct < 1.0:
                msg = f"成本预算耗尽：已用 {self.used_cost:.4f}/{self.cost_budget}"
            else:
                msg = f"Token 预算耗尽：已用 {self.used_tokens}/{self.token_budget}"
            return GuardResult(ok=False, warn=True, used_pct=used_pct, message=msg)
        warn = used_pct >= self.warn_pct
        msg = ""
        if warn:
            msg = (
                f"预算预警：已用 {used_pct:.0%}"
                f"（tokens {self.used_tokens}/{self.token_budget}，"
                f"cost {self.used_cost:.4f}/{self.cost_budget}）"
            )
        return GuardResult(ok=True, warn=warn, used_pct=used_pct, message=msg)

    def take_alert(self) -> BudgetAlert | None:
        """引擎 record 后立即判定的分级告警状态机（T13，P1-12）。

        - 阈值 50/80/100（used_pct 同 ``check()`` 口径：token 与 cost 取大）；
        - **每级一次**：已达级别以下的跳变不重复发；
        - **跨级跳变只发最高级**：如 40%→95% 只发 80 级。
        """
        token_pct = self.used_tokens / self.token_budget if self.token_budget else 0.0
        cost_pct = self.used_cost / self.cost_budget if self.cost_budget else 0.0
        used_pct = max(token_pct, cost_pct)
        current: str | None = None
        for threshold, level in ALERT_THRESHOLDS:
            if used_pct >= threshold:
                current = level
            else:
                break
        if current is None or current == self._alerted_level:
            return None
        self._alerted_level = current
        return BudgetAlert(level=current, used_pct=used_pct)
