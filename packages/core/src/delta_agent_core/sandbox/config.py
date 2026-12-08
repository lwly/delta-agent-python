"""F-30 沙箱配置体系（T12，P1-07）：

- 两级 JSON（``~/.delta-py/sandbox.json`` < ``<root>/.delta-py/sandbox.json``）
  + 会话覆盖，**逐字段 merge**
- 非法值 ⇒ 降级默认 + warning，**永不 throw**（配置写错不该让 agent 起不来）
- 敏感键（mounts / privileged / …）⇒ 该层**硬拒**
- ``enforce: true`` ⇒ 会话覆盖只能更严（偏序表），且 fallback 强制 deny
- 工作区根守卫（``assert_safe_workspace_root``）⇒ 唯一「宁可失败」的地方
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from delta_agent_shared import ConfigDirs, DeltaError
from delta_agent_shared.config import DIR_NAME, FILES

from .types import (
    DEFAULT_SANDBOX_CONFIG,
    DEFAULT_SANDBOX_IMAGE,
    SANDBOX_MERGE_FIELDS,
    ResolvedSandboxConfig,
    SandboxConfig,
    SandboxConfigError,
    SandboxConfigWarning,
    SandboxMode,
    SandboxPathError,
)

#: 敏感未知键：出现即硬拒（挂载不可配 + 不做任意挂载点配置）。
#: 语义等价于「mounts 校验」：写了就是试图削弱隔离。
SENSITIVE_KEYS = frozenset(
    {
        "mounts",
        "mount",
        "volumes",
        "volume",
        "privileged",
        "cap_add",
        "cap-add",
        "devices",
        "security_opt",
        "security-opt",
        "pid",
        "ipc",
        "network_mode",
        "network-mode",
    }
)

USER_PATTERN = r"^\d+:\d+$"
TMPFS_PATTERN = r"^/[A-Za-z0-9._/@-]+$"
ENV_NAME_PATTERN = r"^[A-Za-z_][A-Za-z0-9_]*$"

# JSON 键（camelCase，与 TS 配置文件逐字对齐）→ SandboxConfig 字段（snake_case）
_JSON_TO_FIELD: dict[str, str] = {
    "mode": "mode",
    "enforce": "enforce",
    "fallback": "fallback",
    "image": "image",
    "network": "network",
    "memoryMb": "memory_mb",
    "cpus": "cpus",
    "pidsLimit": "pids_limit",
    "readOnlyRoot": "read_only_root",
    "user": "user",
    "tmpfs": "tmpfs",
    "pullTimeoutMs": "pull_timeout_ms",
    "env": "env",
    "keepContainer": "keep_container",
    "cacheVolume": "cache_volume",
}

# 会话覆盖（snake_case 内部形态）→ JSON 键（camelCase，进 normalize 前先转换）
_OVERRIDE_TO_JSON: dict[str, str] = {v: k for k, v in _JSON_TO_FIELD.items()}


def _re_fullmatch(pattern: str, value: str) -> bool:
    import re

    return re.fullmatch(pattern, value) is not None


def normalize_sandbox_layer(
    raw: Any,
    source: str,
    warnings: list[SandboxConfigWarning],
    errors: list[SandboxConfigError],
) -> dict[str, Any]:
    """单层归一化：非法值降级为「未声明」+ warning；敏感键 / 危险镜像名 → 该层硬拒。

    该函数**从不抛异常**，所有异常情况都转成 warnings / errors。返回 dict 的
    键为 SandboxConfig 的 snake_case 字段名。
    """
    layer: dict[str, Any] = {}
    if raw is None:
        return layer
    if not isinstance(raw, dict):
        warnings.append(
            SandboxConfigWarning(
                source=source, message=f"sandbox 配置（{source}）不是 JSON 对象，已忽略该层"
            )
        )
        return layer

    # 1) 敏感未知键 → 整层硬拒（这次真的「宁可失败」）
    sensitive = [k for k in raw if isinstance(k, str) and k.lower() in SENSITIVE_KEYS]
    if sensitive:
        errors.append(
            SandboxConfigError(
                source=source,
                message=(
                    f"sandbox 配置不允许设置 {', '.join(sensitive)}：本特性只允许挂载项目工作区、"
                    f"不提供自定义挂载/特权/命名空间配置（已整体忽略 {source} 层配置）"
                ),
            )
        )
        return layer

    def warn(field: str, message: str) -> None:
        warnings.append(SandboxConfigWarning(source=source, field=field, message=message))

    # 2) 逐字段校验
    if "mode" in raw:
        v = raw["mode"]
        if v in ("local", "seatbelt", "docker"):
            layer["mode"] = v
        else:
            warn("mode", f"mode 非法值 {v!r}，已忽略（可选 local | seatbelt | docker）")

    if "enforce" in raw:
        v = raw["enforce"]
        if source != "project":
            warn(
                "enforce",
                f"enforce 仅在项目级（.delta-py/sandbox.json）生效，已忽略 {source} 层的 enforce",
            )
        elif isinstance(v, bool):
            layer["enforce"] = v
        else:
            warn("enforce", f"enforce 必须为 boolean，收到 {v!r}，已忽略")

    if "fallback" in raw:
        v = raw["fallback"]
        if v in ("deny", "ask", "local"):
            layer["fallback"] = v
        else:
            warn("fallback", f"fallback 非法值 {v!r}，已用默认 {DEFAULT_SANDBOX_CONFIG.fallback}")

    if "image" in raw:
        v = raw["image"]
        if not isinstance(v, str) or v.strip() == "":
            warn("image", f"image 必须为非空字符串，收到 {v!r}，已忽略")
        elif v.strip().startswith("-"):
            # 会被 docker 当成命令行参数（如 --privileged），属于削弱隔离的硬错误
            errors.append(
                SandboxConfigError(
                    source=source,
                    message=(
                        f'sandbox 配置不允许镜像名以 - 开头（"{v}"）：会被 docker 当成命令行参数'
                        f"（已整体忽略 {source} 层配置）"
                    ),
                )
            )
            return {}
        elif any(ch.isspace() for ch in v.strip()):
            warn("image", f'image 不能包含空白字符（"{v}"），已忽略')
        else:
            layer["image"] = v.strip()

    if "network" in raw:
        v = raw["network"]
        if v in ("none", "bridge"):
            layer["network"] = v
        else:
            warn("network", f"network 非法值 {v!r}，已忽略（可选 none | bridge）")

    _int_field(raw.get("memoryMb"), "memoryMb", 128, 65_536, warn, layer)
    _number_field(raw.get("cpus"), "cpus", 0.1, 64, warn, layer)
    _int_field(raw.get("pidsLimit"), "pidsLimit", 16, 65_536, warn, layer)
    _int_field(raw.get("pullTimeoutMs"), "pullTimeoutMs", 5_000, 3_600_000, warn, layer)

    _bool_field(raw.get("readOnlyRoot"), "readOnlyRoot", warn, layer)
    _bool_field(raw.get("keepContainer"), "keepContainer", warn, layer)

    if "user" in raw:
        v = raw["user"]
        if v is None:
            layer["user"] = None
        elif isinstance(v, str) and _re_fullmatch(USER_PATTERN, v.strip()):
            layer["user"] = v.strip()
        else:
            warn("user", f'user 必须为 "uid:gid" 形式或 null，收到 {v!r}，已忽略')

    if "tmpfs" in raw:
        v = raw["tmpfs"]
        if not isinstance(v, list):
            warn("tmpfs", f"tmpfs 必须为字符串数组，收到 {v!r}，已忽略")
        else:
            kept = []
            for item in v:
                if isinstance(item, str) and _re_fullmatch(TMPFS_PATTERN, item):
                    kept.append(item)
                else:
                    warn("tmpfs", f"tmpfs 项 {item!r} 不是绝对路径（或含非法字符），已丢弃")
            layer["tmpfs"] = kept

    if "env" in raw:
        v = raw["env"]
        if not isinstance(v, list):
            warn("env", f"env 必须为变量名数组，收到 {v!r}，已忽略")
        else:
            kept = []
            for item in v:
                # 只允许「名字」：NAME=value 形式会让值落进 argv（泄漏 + 违背白名单语义）
                if isinstance(item, str) and _re_fullmatch(ENV_NAME_PATTERN, item):
                    kept.append(item)
                else:
                    warn("env", f"env 项 {item!r} 不是合法变量名（禁止 NAME=value 形式），已丢弃")
            layer["env"] = kept

    if "cacheVolume" in raw:
        v = raw["cacheVolume"]
        if v is None or isinstance(v, str):
            layer["cache_volume"] = v
            warn("cacheVolume", "cacheVolume 为 P2 预留字段，本期未实现，已忽略")
        else:
            warn("cacheVolume", f"cacheVolume 必须为字符串或 null，收到 {v!r}，已忽略")

    # 3) 普通未知键：warning 忽略（不阻断，避免版本升级时旧配置炸掉）
    for key in raw:
        if key not in SANDBOX_MERGE_FIELDS:
            warn(str(key), f"未知配置项 {key}，已忽略")

    return layer


def _int_field(
    raw: Any,
    field: str,
    min_v: int,
    max_v: int,
    warn: Any,
    layer: dict[str, Any],
) -> None:
    if raw is None:
        return
    if isinstance(raw, bool):
        raw = int(raw)
    if isinstance(raw, int) and min_v <= raw <= max_v:
        layer[_JSON_TO_FIELD[field]] = raw
    else:
        warn(field, f"{field} 必须是 [{min_v}, {max_v}] 内的整数，收到 {raw!r}，已用默认值")


def _number_field(
    raw: Any,
    field: str,
    min_v: float,
    max_v: float,
    warn: Any,
    layer: dict[str, Any],
) -> None:
    if raw is None:
        return
    if isinstance(raw, bool):
        raw = float(raw)
    if isinstance(raw, (int, float)) and min_v <= raw <= max_v:
        layer[_JSON_TO_FIELD[field]] = float(raw)
    else:
        warn(field, f"{field} 必须是 [{min_v}, {max_v}] 内的数字，收到 {raw!r}，已用默认值")


def _bool_field(
    raw: Any,
    field: str,
    warn: Any,
    layer: dict[str, Any],
) -> None:
    if raw is None:
        return
    if isinstance(raw, bool):
        layer[_JSON_TO_FIELD[field]] = raw
    else:
        warn(field, f"{field} 必须为 boolean，收到 {raw!r}，已用默认值")


def merge_sandbox_layers(
    layers: list[tuple[str, dict[str, Any]]],
) -> tuple[SandboxConfig, dict[str, str]]:
    """逐字段 merge（后者覆盖前者：user → project → session）。

    未声明（缺键）的字段不参与 merge，``provenance`` 保持原值。
    返回 (config, provenance)；provenance 键为 JSON 字段名。
    """
    config = SandboxConfig()
    provenance = {f: "default" for f in SANDBOX_MERGE_FIELDS}

    for json_field in SANDBOX_MERGE_FIELDS:
        field = _JSON_TO_FIELD[json_field]
        for source, layer in layers:
            if field in layer:
                setattr(config, field, layer[field])
                provenance[json_field] = source

    # 派生字段：user 与 image 的联动 —— 自定义镜像默认用「镜像自带用户」
    config.user_explicit = any("user" in layer for _, layer in layers)
    if not config.user_explicit:
        config.user = DEFAULT_SANDBOX_CONFIG.user if config.image == DEFAULT_SANDBOX_IMAGE else None

    return config, provenance


def user_sandbox_config_path(home_dir: str | Path | None = None) -> Path:
    """全局配置文件路径（sandbox enable/disable 与 status 展示复用，保证单点）。"""
    if home_dir is not None:
        return Path(home_dir) / DIR_NAME / FILES["sandbox"]
    return ConfigDirs.user_dir() / FILES["sandbox"]


def project_sandbox_config_path(project_root: str | Path) -> Path:
    """项目配置文件路径。"""
    return Path(project_root) / DIR_NAME / FILES["sandbox"]


def _read_sandbox_file(
    file: Path,
    source: str,
    warnings: list[SandboxConfigWarning],
    errors: list[SandboxConfigError],
) -> Any:
    if not file.exists():
        return None
    try:
        text = file.read_text(encoding="utf-8")
        if text.strip() == "":
            warnings.append(
                SandboxConfigWarning(
                    source=source, message=f"sandbox 配置（{source}）为空文件，已忽略：{file}"
                )
            )
            return None
        return json.loads(text)
    except Exception as exc:  # noqa: BLE001 — 坏 JSON 不致命：该层不生效 + 结构化 error
        errors.append(
            SandboxConfigError(
                source=source,
                message=f"sandbox 配置（{source}）无法解析 {file}：{exc}（已忽略该层）",
            )
        )
        return None


def load_sandbox_config(
    project_root: str | Path,
    home_dir: str | Path | None = None,
    session: dict[str, Any] | None = None,
) -> ResolvedSandboxConfig:
    """加载生效配置。**永不 throw**：坏 JSON / 非法值都降级为 warning 或「该层不生效」。

    ``session`` 为会话/单次覆盖（内部 snake_case 形态，受 enforce 约束；调用方
    应先用 ``check_enforce`` 校验）。
    """
    warnings: list[SandboxConfigWarning] = []
    errors: list[SandboxConfigError] = []

    user_raw = _read_sandbox_file(user_sandbox_config_path(home_dir), "user", warnings, errors)
    project_raw = _read_sandbox_file(
        project_sandbox_config_path(project_root), "project", warnings, errors
    )

    user_layer = normalize_sandbox_layer(user_raw, "user", warnings, errors)
    project_layer = normalize_sandbox_layer(project_raw, "project", warnings, errors)
    session_layer = normalize_sandbox_layer(
        _overrides_to_json(session) if session else None, "session", warnings, errors
    )

    config, provenance = merge_sandbox_layers(
        [
            ("user", user_layer),
            ("project", project_layer),
            ("session", session_layer),
        ]
    )

    # enforce：项目策略已强制容器执行 → fallback 恒定 deny（不 throw）
    if config.enforce and config.fallback != "deny":
        warnings.append(
            SandboxConfigWarning(
                source="project",
                field="fallback",
                message=(
                    f'enforce:true 下 fallback 固定为 deny'
                    f'（配置值 "{config.fallback}" 已被忽略）'
                ),
            )
        )
        config.fallback = "deny"
        provenance["fallback"] = "project"

    explicit = any(v != "default" for v in provenance.values())
    return ResolvedSandboxConfig(
        config=config, provenance=provenance, warnings=warnings, errors=errors, explicit=explicit
    )


def _overrides_to_json(session: dict[str, Any]) -> dict[str, Any]:
    """会话覆盖（snake_case）→ JSON 键（camelCase），供 normalize 统一校验。"""
    out: dict[str, Any] = {}
    for key, value in session.items():
        json_key = _OVERRIDE_TO_JSON.get(key)
        if json_key is not None:
            out[json_key] = value
    return out


# ── enforce 偏序（只能更严）─────────────────────────────────────────────────


@dataclass
class EnforceViolation:
    """enforce 下会话覆盖试图放宽的违规记录。"""

    field: str
    project_value: Any
    override_value: Any
    message: str


#: 隔离强度偏序：local（无隔离）< seatbelt（macOS 进程级白名单）
#: < docker（容器级：文件系统/用户/资源上限全换）。enforce 下会话覆盖只能沿序收紧。
MODE_ORDER: dict[str, int] = {"local": 0, "seatbelt": 1, "docker": 2}
NETWORK_ORDER: dict[str, int] = {"bridge": 0, "none": 1}


def check_enforce(
    project_layer: dict[str, Any],
    override: dict[str, Any],
) -> list[EnforceViolation]:
    """``enforce: true`` 时的「只能更严」判定（偏序表唯一事实来源）。

    不可比字段（image 等）允许覆盖：enforce 的承诺是「容器 + 断网 + 只读根 +
    资源上限」这四条不可被会话削弱；换镜像不削弱任何一条。只有**可比的安全序
    字段**才做「只能更严」。层字典兼容 camelCase（JSON 键）与 snake_case。
    """
    out: list[EnforceViolation] = []

    def _pick(layer: dict[str, Any], *keys: str) -> Any:
        for k in keys:
            if k in layer:
                return layer[k]
        return None

    if _pick(project_layer, "enforce") is not True:
        return out

    project_mode = _pick(project_layer, "mode") or DEFAULT_SANDBOX_CONFIG.mode
    override_mode = override.get("mode")
    if override_mode is not None and MODE_ORDER[override_mode] < MODE_ORDER[project_mode]:
        out.append(
            EnforceViolation(
                field="mode",
                project_value=project_mode,
                override_value=override_mode,
                message=(
                    "项目策略已强制沙箱隔离执行：不能用会话覆盖降低隔离强度"
                    if project_mode == "local"
                    else "项目策略已强制沙箱隔离执行：不能用 --sandbox local 降低隔离强度"
                ),
            )
        )

    project_network = _pick(project_layer, "network") or DEFAULT_SANDBOX_CONFIG.network
    override_network = override.get("network")
    if (
        override_network is not None
        and NETWORK_ORDER[override_network] < NETWORK_ORDER[project_network]
    ):
        out.append(
            EnforceViolation(
                field="network",
                project_value=project_network,
                override_value=override_network,
                message=(
                    "项目策略已关闭容器网络：不能用 --sandbox-network bridge 放开网络"
                    "（只能维持 none）"
                    if project_network == "none"
                    else "项目策略要求断网外的最小暴露：不允许放开网络"
                ),
            )
        )

    # enforce 下 fallback 恒为 deny：任何非 deny 的会话覆盖都是「变宽松」
    override_fallback = override.get("fallback")
    if override_fallback is not None and override_fallback != "deny":
        out.append(
            EnforceViolation(
                field="fallback",
                project_value="deny",
                override_value=override_fallback,
                message="项目策略已强制容器执行：不能用 --sandbox-fallback 允许降级到本地执行",
            )
        )

    # 可比的安全序字段：只允许收紧
    override_read_only = override.get("read_only_root", override.get("readOnlyRoot"))
    project_read_only = _pick(project_layer, "read_only_root", "readOnlyRoot")
    if project_read_only is True and override_read_only is False:
        out.append(
            EnforceViolation(
                field="read_only_root",
                project_value=project_read_only,
                override_value=override_read_only,
                message="项目策略已强制只读根文件系统：不能用 --sandbox-readwrite 关闭",
            )
        )
    for field, camel in (
        ("memory_mb", "memoryMb"),
        ("cpus", "cpus"),
        ("pids_limit", "pidsLimit"),
    ):
        project_v = _pick(project_layer, field, camel)
        override_v = override.get(field, override.get(camel))
        if (
            isinstance(project_v, (int, float))
            and isinstance(override_v, (int, float))
            and override_v > project_v
        ):
            out.append(
                EnforceViolation(
                    field=field,
                    project_value=project_v,
                    override_value=override_v,
                    message=(
                        f"项目策略已限定 {field} 上限为 {project_v}："
                        f"会话覆盖只能更小，不能放大到 {override_v}"
                    ),
                )
            )

    # 不可比字段只做合法性校验：镜像名不得以 - 开头（否则会被当成 docker flag）
    override_image = override.get("image")
    if isinstance(override_image, str) and override_image.strip().startswith("-"):
        out.append(
            EnforceViolation(
                field="image",
                project_value=project_layer.get("image", DEFAULT_SANDBOX_IMAGE),
                override_value=override_image,
                message="sandbox 配置不允许镜像名以 - 开头：会被 docker 当成命令行参数",
            )
        )

    return out


# ── 工作区根守卫（任何 docker 调用之前）─────────────────────────────────────


def realpath_or(p: str | Path) -> str:
    """realpath（不存在/无权限时退回 resolve），供挂载源归一与守卫复用。"""
    try:
        return str(Path(p).resolve(strict=True))
    except OSError:
        return str(Path(p).resolve())


def _same_path(a: str, b: str) -> bool:
    a = a.rstrip("/\\") or a
    b = b.rstrip("/\\") or b
    return os.path.normcase(a) == os.path.normcase(b)


def assert_safe_workspace_root(real_root: str | Path) -> None:
    """工作区根目录守卫：拒绝把「文件系统根 / home / 系统临时目录 / 含
    docker.sock」的目录挂进容器。

    这些拒绝都发生在**任何 docker 调用之前**；文案必须包含「sandbox 配置不允许」。
    """
    root = realpath_or(real_root)
    if Path(root).parent == Path(root):
        raise SandboxPathError(
            f"[sandbox] sandbox 配置不允许在文件系统根（{root}）运行容器："
            "容器会把整个文件系统挂进 /workspace。请在具体项目目录运行，或改用 --sandbox local。"
        )
    if _same_path(root, realpath_or(Path.home())):
        raise SandboxPathError(
            f"[sandbox] sandbox 配置不允许把 home 目录（{root}）作为工作区挂进容器："
            "其中包含 ~/.ssh 与 ~/.delta-py（Provider Key），隔离会失效。"
            "请在具体项目目录运行，或改用 --sandbox local。"
        )
    if _same_path(root, realpath_or(tempfile.gettempdir())):
        raise SandboxPathError(
            f"[sandbox] sandbox 配置不允许把系统临时目录（{root}）作为工作区挂进容器："
            "共享临时目录会把他人临时文件一并挂进去。请在具体项目目录运行，或改用 --sandbox local。"
        )
    sock = Path(root) / "docker.sock"
    if sock.exists() or "docker.sock" in root.lower():
        raise SandboxPathError(
            f"[sandbox] sandbox 配置不允许工作区包含 docker.sock（{sock}）："
            "挂 docker.sock = 容器内 root ≈ 宿主 root。请将工作区移动到不含 docker.sock 的目录。"
        )


# ── enable/disable 写路径（只改 mode、写前读、tmp+rename 原子写）────────────


@dataclass
class UpdateUserSandboxModeResult:
    path: str
    #: 写入前的 mode（文件不存在视为 local）
    previous: SandboxMode


def update_user_sandbox_mode(
    mode: SandboxMode,
    home_dir: str | Path | None = None,
) -> UpdateUserSandboxModeResult:
    """修改**全局**沙箱模式（sandbox enable/disable 唯一写入口）。

    约束：只改 ``mode`` 一个字段，文件内其它字段**原样保留**（写前读）；
    tmp + rename 原子写；既有文件坏 JSON 时**拒绝写入**并抛错
    （覆盖用户文件属于破坏性动作，宁可失败）。
    """
    file = user_sandbox_config_path(home_dir)
    file.parent.mkdir(parents=True, exist_ok=True)

    raw: dict[str, Any] = {}
    if file.exists():
        try:
            parsed = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise DeltaError("不是 JSON 对象")
            raw = parsed
        except Exception as exc:
            raise DeltaError(f"全局沙箱配置 {file} 无法解析（{exc}），请手工修复后再试") from exc
    previous: SandboxMode = raw["mode"] if raw.get("mode") in ("seatbelt", "docker") else "local"
    raw["mode"] = mode

    tmp = file.with_name(f"{file.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, file)
    return UpdateUserSandboxModeResult(path=str(file), previous=previous)


__all__ = [
    "EnforceViolation",
    "NETWORK_ORDER",
    "MODE_ORDER",
    "SENSITIVE_KEYS",
    "UpdateUserSandboxModeResult",
    "assert_safe_workspace_root",
    "check_enforce",
    "load_sandbox_config",
    "merge_sandbox_layers",
    "normalize_sandbox_layer",
    "project_sandbox_config_path",
    "realpath_or",
    "update_user_sandbox_mode",
    "user_sandbox_config_path",
]
