"""``docker run`` 参数组装器（T12，对齐 TS args.ts）。

铁律：

- 返回**有序字符串数组**（argv 即契约，测试逐元素断言）
- 绝不拼接字符串整段命令、宿主的 spawn 永不启用 shell
- 命令只作为 ``['-c', command]`` 的第二个元素 —— 其中的引号/``$()``/``&&``
  由容器内 ``sh`` 解释（与本地 run_shell 的语义一致），宿主侧无任何二次解释
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass

from .config import realpath_or
from .types import DEFAULT_SANDBOX_IMAGE, SandboxConfig, SandboxPathError

LABELS_SESSION = "delta.session"
LABELS_PROJECT = "delta.project"
LABELS_CREATED = "delta.created"


@dataclass
class DockerRunSpec:
    config: SandboxConfig
    #: 已 realpath 的宿主项目根
    project_root: str
    #: 相对项目根的 cwd，POSIX 分隔符，'' 表示根
    relative_cwd: str
    command: str
    container_name: str
    labels: dict[str, str]
    #: 宿主 env：仅用于判断白名单变量是否存在 + 取 TZ 值
    host_env: dict[str, str] | None = None
    platform: str | None = None


def build_docker_run_args(spec: DockerRunSpec) -> list[str]:
    """产出 docker run 的**有序 argv 数组**（不含 'docker' 本身）。

    元素顺序即公开契约（24 段），新增参数只能追加在 ``--entrypoint`` 之前。
    """
    cfg = spec.config
    argv: list[str] = ["run"]

    # --rm（keep_container=true 时不带，供事后 inspect）
    if not cfg.keep_container:
        argv.append("--rm")

    # 容器名与 label（label 是 gc/残留清理的锚点）
    argv.extend(["--name", spec.container_name])
    argv.extend(["--label", f"{LABELS_SESSION}={spec.labels['session']}"])
    argv.extend(["--label", f"{LABELS_PROJECT}={spec.labels['project']}"])
    argv.extend(["--label", f"{LABELS_CREATED}={spec.labels['created']}"])

    # 加固基线（cap-drop / no-new-privileges 不可配）
    if cfg.read_only_root:
        argv.append("--read-only")
    argv.extend(["--cap-drop", "ALL"])
    argv.extend(["--security-opt", "no-new-privileges"])

    # 网络
    argv.extend(["--network", cfg.network])

    # 资源上限
    argv.extend(["--memory", f"{cfg.memory_mb}m", "--memory-swap", f"{cfg.memory_mb}m"])
    argv.extend(["--cpus", f"{cfg.cpus:g}"])
    argv.extend(["--pids-limit", str(cfg.pids_limit)])

    # 唯一挂载：项目工作区 → /workspace
    argv.extend(
        [
            "--mount",
            "type=bind,"
            f"source={normalize_mount_source(spec.project_root, spec.platform)},"
            "target=/workspace",
        ]
    )

    # tmpfs（/tmp 与 HOME，随容器销毁）
    for item in cfg.tmpfs:
        argv.extend(["--tmpfs", item])

    # user（None 则整段省略 = 用镜像默认用户）
    if cfg.user is not None:
        argv.extend(["--user", cfg.user])

    # 语言/时区固定注入 + env 白名单（只给名字，值由 docker 子进程 env 继承）
    host_env = spec.host_env if spec.host_env is not None else dict(os.environ)
    argv.extend(["-e", "LANG=C.UTF-8"])
    argv.extend(["-e", f"TZ={resolve_timezone(host_env)}"])
    for name in passthrough_env_names(cfg, host_env):
        argv.extend(["-e", name])

    # 工作目录
    argv.extend(["--workdir", container_workdir(spec.relative_cwd)])

    # 覆盖 ENTRYPOINT + 命令作为单个 argv 元素
    argv.extend(["--entrypoint", "/bin/sh"])
    argv.append(cfg.image)
    argv.extend(["-c", spec.command])

    return argv


def passthrough_env_names(cfg: SandboxConfig, host_env: dict[str, str] | None = None) -> list[str]:
    """env 白名单中**宿主确实存在**的变量名（只给名字，绝不把值放进 argv）。"""
    env = host_env if host_env is not None else dict(os.environ)
    return [name for name in cfg.env if name in env]


def resolve_timezone(host_env: dict[str, str] | None = None) -> str:
    """容器内 TZ：宿主 env.TZ → 本地时区名 → UTC。"""
    env = host_env if host_env is not None else dict(os.environ)
    from_env = (env.get("TZ") or "").strip()
    if from_env:
        return from_env
    try:
        import time as _time

        local = _time.tzname[0] if _time.tzname and _time.tzname[0] else ""
        if local.strip():
            return local.strip()
    except Exception:  # pragma: no cover — 极简运行时兜底
        pass
    return "UTC"


def container_workdir(relative_cwd: str) -> str:
    """相对 cwd → 容器内工作目录。``''``/``.`` → ``/workspace``；含 ``..`` → 抛错。"""
    normalized = relative_cwd.replace("\\", "/").strip()
    if normalized in ("", ".", "./"):
        return "/workspace"
    if normalized.startswith("/"):
        raise SandboxPathError(
            f"[sandbox] sandbox 配置不允许使用绝对路径作为容器工作目录：{relative_cwd}"
        )
    segments = [s for s in normalized.split("/") if s not in ("", ".")]
    if ".." in segments:
        raise SandboxPathError(
            f"[sandbox] sandbox 配置不允许工作目录逃逸项目根（含 '..'）：{relative_cwd}"
        )
    return f"/workspace/{'/'.join(segments)}"


def relative_cwd_of(project_root: str, cwd_absolute: str) -> str:
    """宿主绝对路径 cwd → 相对项目根（POSIX 分隔符）。含 ``..`` → 抛错。

    与 ``PathSandbox.assert_inside`` 互补：前者管参数合法性，这里管
    「容器内工作目录可表达」。macOS 上 /var/folders → /private/var 的软链
    差异必须先用 realpath 抹平，否则 relative 会算出假的 '..' 逃逸。
    """
    root = realpath_or(project_root)
    cwd = realpath_or(cwd_absolute)
    rel = os.path.relpath(cwd, root)
    if rel == ".":
        return ""
    if rel == ".." or rel.startswith(f"..{os.sep}") or posixpath.isabs(rel) or os.path.isabs(rel):
        raise SandboxPathError(f"[sandbox] sandbox 配置不允许工作目录在项目根之外：{cwd_absolute}")
    return rel.replace(os.sep, "/")


def normalize_mount_source(p: str, platform: str | None = None) -> str:
    """跨平台挂载源归一：win32 反斜杠转正斜杠 + 盘符大写。

    通用拒绝：路径含 ``,`` / ``"`` / 换行 → 抛错（docker --mount 不支持这些字符）。
    """
    if re.search(r'[,"\n\r]', p):
        raise SandboxPathError(
            "[sandbox] sandbox 配置不允许：工作区路径包含 docker --mount 不支持的字符"
            "（逗号/引号/换行），请将项目移动到不含这些字符的路径"
        )
    out = p
    if (platform or "unset") == "win32":
        out = out.replace("\\", "/")
        out = re.sub(r"^([a-z]):", lambda m: f"{m.group(1).upper()}:", out)
    return out


def container_name(session_id: str, rand: str | None = None) -> str:
    """容器名：``delta-<sid 前 8 位>-<随机 6 位>``。"""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(session_id or ""))
    sid8 = cleaned[:8] or "session0"
    suffix = rand if rand is not None else os.urandom(3).hex()
    return f"delta-{sid8}-{suffix}"


def redact_argv(argv: list[str]) -> list[str]:
    """``-e NAME=VALUE`` → ``-e NAME=***``（debug 打印前的兜底打码）。

    设计上 env 透传用 ``-e NAME``（值不在 argv），此函数防止未来有人改成 ``=value`` 形式。
    """
    out: list[str] = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        nxt = argv[i + 1] if i + 1 < len(argv) else None
        if arg == "-e" and nxt is not None:
            out.append(arg)
            out.append(nxt[: nxt.index("=")] + "=***" if "=" in nxt else nxt)
            i += 2
            continue
        out.append(arg)
        i += 1
    return out


__all__ = [
    "DEFAULT_SANDBOX_IMAGE",
    "DockerRunSpec",
    "build_docker_run_args",
    "container_name",
    "container_workdir",
    "normalize_mount_source",
    "passthrough_env_names",
    "redact_argv",
    "relative_cwd_of",
    "resolve_timezone",
]
