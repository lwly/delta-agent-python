"""F-30 容器级沙箱（T12，P1-07）—— 全量类型与默认常量。

（配置 / 探测 / 执行计划 / meta / notice）。本文件**只放类型与常量**，
没有副作用、不触碰 fs / 子进程，可被任意层安全导入。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from delta_agent_shared.errors import DeltaError

SandboxMode = Literal["local", "seatbelt", "docker"]
SandboxNetwork = Literal["none", "bridge"]
#: deny = fail-closed（默认）｜ask = 交互式询问｜local = 显式接受降级
SandboxFallback = Literal["deny", "ask", "local"]
SandboxConfigSource = Literal["user", "project", "session"]

#: 默认镜像：固定到 minor 线（跟随安全补丁，不锁 patch），自带 node/pnpm/npm
DEFAULT_SANDBOX_IMAGE = "node:22-bookworm-slim"

#: 残留清理 label 锚点（gc / status 双保险之一）
LABELS_SESSION = "delta.session"
LABELS_PROJECT = "delta.project"
LABELS_CREATED = "delta.created"

#: 探测超时与 TTL 缓存（30s，单飞）
PROBE_TIMEOUT_MS = 3_000
PROBE_TTL_MS = 30_000


@dataclass
class SandboxConfig:
    """生效沙箱配置（逐字段 merge 后的最终形态）。"""

    mode: SandboxMode = "local"
    #: 仅项目级生效：true 时会话/单次覆盖只能更严，且 fallback 强制 deny
    enforce: bool = False
    fallback: SandboxFallback = "deny"
    image: str = DEFAULT_SANDBOX_IMAGE
    network: SandboxNetwork = "none"
    #: --memory / --memory-swap（MB）
    memory_mb: int = 2048
    cpus: float = 2
    #: --pids-limit，防 fork bomb
    pids_limit: int = 512
    #: 根文件系统只读
    read_only_root: bool = True
    #: "1000:1000"；None = 使用镜像默认用户（自定义镜像默认如此）
    user: str | None = "1000:1000"
    #: 派生字段：是否有任一显式层写了 user（决定 image 换掉后要不要清空 user）
    user_explicit: bool = False
    #: 可写临时区（随容器销毁，不污染宿主 HOME）
    tmpfs: list[str] = field(default_factory=lambda: ["/tmp", "/home/node"])
    #: 镜像拉取独立超时（不计入命令超时）
    pull_timeout_ms: int = 300_000
    #: 宿主 env 名称白名单（默认 [] = 零继承；只透传名字，值由 docker 子进程 env 继承）
    env: list[str] = field(default_factory=list)
    #: true = 不传 --rm，也不做清理（供 inspect 调试）
    keep_container: bool = False
    #: P2 预留：本期解析但忽略（恒为 None，会产出 warning）
    cache_volume: str | None = None


#: 需要逐字段 merge 的字段（JSON 键名，camelCase 与 TS 配置文件逐字对齐）。
#: ``user_explicit`` 是派生字段，不参与 merge。
SANDBOX_MERGE_FIELDS: tuple[str, ...] = (
    "mode",
    "enforce",
    "fallback",
    "image",
    "network",
    "memoryMb",
    "cpus",
    "pidsLimit",
    "readOnlyRoot",
    "user",
    "tmpfs",
    "pullTimeoutMs",
    "env",
    "keepContainer",
    "cacheVolume",
)

#: 默认配置快照（warning 文案/偏序比较引用「默认值」时的唯一来源）
DEFAULT_SANDBOX_CONFIG = SandboxConfig()


@dataclass
class SandboxConfigWarning:
    """非法值降级告警（配置写错不让 agent 起不来）。"""

    source: str
    message: str
    field: str | None = None


@dataclass
class SandboxConfigError:
    """硬拒（该层整体不生效）。"""

    source: str
    message: str


@dataclass
class ResolvedSandboxConfig:
    """加载结果：配置 + 来源溯源 + 告警/错误 + 是否显式配置过。"""

    config: SandboxConfig
    #: JSON 字段名 → 来源（user/project/session/default）
    provenance: dict[str, str]
    warnings: list[SandboxConfigWarning] = field(default_factory=list)
    errors: list[SandboxConfigError] = field(default_factory=list)
    #: false = 纯默认：不显示徽标、headless 不输出 sandbox 段、不产出 meta
    explicit: bool = False


@dataclass
class SandboxProbeResult:
    """后端可用性探测结论。"""

    available: bool
    reason: str | None = None
    #: 判定依据（进错误文案第一行）
    detail: str = ""
    server_version: str | None = None
    probed_at: float = 0.0
    from_cache: bool = False


@dataclass
class ExecutionPlan:
    """降级链决策（纯函数输出）：action = 这一次该跑在哪。"""

    action: Literal["local", "seatbelt", "docker", "deny", "ask"]
    reason: str


@dataclass
class SandboxMeta:
    """写入 ``ToolResult.meta.sandbox``（只有显式启用或隔离模式才出现）。"""

    mode: SandboxMode
    exit_code: int | None
    ms: float
    pulled: bool
    image: str | None = None
    container_name: str | None = None
    #: seatbelt 模式：本次使用的 SBPL profile 文件路径（诊断用）
    profile: str | None = None
    network: SandboxNetwork | None = None
    degraded: bool | None = None
    #: P1：透传的 env 变量个数（只给数量，不列名字）
    passthrough_env: int | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "mode": self.mode,
            "exitCode": self.exit_code,
            "ms": self.ms,
            "pulled": self.pulled,
        }
        for key, json_key in (
            ("image", "image"),
            ("container_name", "containerName"),
            ("profile", "profile"),
            ("network", "network"),
            ("degraded", "degraded"),
            ("passthrough_env", "passthroughEnv"),
        ):
            value = getattr(self, key)
            if value is not None:
                out[json_key] = value
        return out


@dataclass
class SandboxBadge:
    """确认卡 / 工具卡片徽标。**只读缓存，绝不触发探测**。"""

    mode: SandboxMode
    image: str | None = None
    network: SandboxNetwork | None = None
    #: 缓存中的探测结论（None = 未知）
    available: bool | None = None


@dataclass
class SandboxNotice:
    """降级/拉取/清理提示（仅用户可见，不写进消息历史）。"""

    kind: Literal["degraded", "pulled", "unavailable", "gc_suggest"]
    detail: str


@dataclass
class SandboxRunRecord:
    """一次执行的留痕（headless --json / status 消费）。"""

    command: str
    mode: SandboxMode
    exit_code: int | None
    ms: float
    container: str | None = None
    denied: bool = False
    degraded: bool = False


@dataclass
class PullResult:
    ok: bool
    image: str
    #: true = 本次真的执行了 pull（false = 本地已有）
    pulled: bool
    detail: str


@dataclass
class GcResult:
    removed: int
    names: list[str]


@dataclass
class SandboxStateSnapshot:
    """会话内沙箱状态快照（``sandbox state`` / 调试消费）。"""

    explicit: bool
    mode: SandboxMode
    image: str
    network: SandboxNetwork
    enforced: bool
    degraded: bool
    probe: SandboxProbeResult | None
    runs: list[SandboxRunRecord]


@dataclass
class SandboxStatus:
    """``sandbox status`` / Web 状态接口的同一数据源。"""

    mode: SandboxMode
    explicit: bool
    enforce: bool
    fallback: SandboxFallback
    image: str
    network: SandboxNetwork
    #: 镜像是否已在本地（mode=local 或 docker 不可用时为 False）
    image_present: bool
    probe: SandboxProbeResult
    #: 残留容器名（label 锚点 + delta- 前缀双保险）
    residues: list[str]
    provenance: dict[str, str]
    warnings: list[SandboxConfigWarning]
    errors: list[SandboxConfigError]


# ── 错误类型 ────────────────────────────────────────────────────────────────


class SandboxPathError(DeltaError):
    """路径/工作区不安全：在**任何 docker 调用之前**抛出（文案含「sandbox 配置不允许」）。"""

    code = "sandbox_path"


class SandboxUnavailableError(DeltaError):
    """容器启动前置条件不满足（典型是镜像拉取失败）。

    runtime 会把它合成为 ``probe={available: False, reason: 'image_unavailable'}``
    再走降级链。
    """

    code = "sandbox_unavailable"

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


# ── 执行端口类型（executor 产出 / run_command 消费）─────────────────────────


@dataclass
class SandboxRunOptions:
    """一次沙箱执行选项（run_command 构造）。"""

    cwd: str
    timeout_ms: int
    abort: Any = None  # asyncio.Event（类型放宽避免与 tools 层互相依赖）


@dataclass
class SandboxExecResult:
    """执行结果（denied/hints/sandbox 全部可选，缺省即历史行为）。"""

    code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    #: true = 策略层拒绝执行（未产生任何 docker run）。调用方直接渲染 diagnostic
    denied: bool = False
    #: denied 时的完整可诊断文案（判定依据 + 后果 + ≥2 个可执行动作）
    diagnostic: str | None = None
    #: 附加诊断（127/137/126、网络不可达），追加在结果末尾
    hints: list[str] = field(default_factory=list)
    #: 有值才写进 ToolResult.meta.sandbox（local 未显式配置时不出现）
    sandbox: SandboxMeta | None = None
