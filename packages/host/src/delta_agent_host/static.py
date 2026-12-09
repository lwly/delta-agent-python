"""Web 控制台静态托管（替换 T08 占位）。

托管 ``packages/web`` 的 vite 构建产物（dist/）：
- SPA fallback：未命中静态文件的路径回 index.html（Vue Router history 模式）
- F-53 预压缩：构建期生成 .gz 副本（gzip -9），按 Accept-Encoding 优先回 .gz，
  无 .gz 回退原文件——压缩只在构建期做一次，运行时零开销
- /api/* 不进本 router（app.py 先挂 API 路由，404 不吞 API 语义）

dist 解析顺序（找到含 index.html 的目录即用）：
1. env ``DELTA_WEB_DIST``（显式覆盖）
2. 打包形态：electron-builder extraResources（macOS: app.app/Contents/Resources/web）
3. 仓库形态：相对本文件的 ../../../web/dist（packages/host/src/... → packages/web/dist）
4. cwd 相对：packages/web/dist（uv run 从仓库根启动）

未找到构建产物时退回占位说明页（保持 API-only 形态可用）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from starlette.responses import Response

router = APIRouter(include_in_schema=False)

_PLACEHOLDER_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>delta-py host</title></head>
<body>
  <h1>delta-py host</h1>
  <p>API 已就绪（仅监听 127.0.0.1）。Web 控制台构建产物未找到（packages/web/dist）。</p>
  <p>构建方式：<code>cd packages/web && npm install && npm run build</code></p>
  <ul>
    <li>POST /api/sessions — 创建会话</li>
    <li>POST /api/sessions/{id}/messages — 发送消息</li>
    <li>GET /api/sessions/{id}/events — SSE 事件流</li>
    <li>POST /api/sessions/{id}/confirm — 确认恢复</li>
    <li>GET /api/search?q= — 全文检索</li>
  </ul>
</body>
</html>"""

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


def resolve_web_dist() -> Path | None:
    """解析 Web 控制台构建产物目录（含 index.html 即视为有效）。"""
    candidates: list[Path] = []
    env = os.environ.get("DELTA_WEB_DIST")
    if env:
        candidates.append(Path(env))
    # 打包形态（PyInstaller onefile：sys._MEIPASS/_internal 同级 resources/web；
    # Electron extraResources：macOS Contents/Resources/web）
    if getattr(sys, "frozen", False):
        exe_dir = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        candidates.append(exe_dir.parent / "Resources" / "web")
        candidates.append(exe_dir / "web")
        candidates.append(Path(sys.executable).parent.parent / "Resources" / "web")
    # 仓库形态：packages/host/src/delta_agent_host/static.py → packages/web/dist
    here = Path(__file__).resolve()
    candidates.append(here.parent.parent.parent.parent / "web" / "dist")
    # cwd 相对（uv run 从仓库根启动）
    candidates.append(Path.cwd() / "packages" / "web" / "dist")
    for c in candidates:
        if (c / "index.html").is_file():
            return c
    return None


def _pick_gz(path: Path, accept_encoding: str) -> Path | None:
    """F-53：Accept-Encoding 含 gzip 且存在构建期 .gz 副本时优先回压缩文件。"""
    if "gzip" not in accept_encoding.lower():
        return None
    gz = path.with_name(path.name + ".gz")
    return gz if gz.is_file() else None


@router.get("/", response_class=HTMLResponse)
async def index() -> Response:
    dist = resolve_web_dist()
    if dist is None:
        return HTMLResponse(_PLACEHOLDER_HTML)
    return _serve_file(dist / "index.html", fallback_html=_PLACEHOLDER_HTML)


@router.get("/{full_path:path}")
async def assets(full_path: str) -> Response:
    dist = resolve_web_dist()
    if dist is None:
        return HTMLResponse(_PLACEHOLDER_HTML)
    # 路径穿越防护：resolve 后必须仍在 dist 内
    target = (dist / full_path).resolve()
    if not target.is_relative_to(dist.resolve()):
        raise HTTPException(status_code=404, detail="not found")
    if target.is_file():
        return _serve_file(target)
    # SPA fallback：非静态文件路径回 index.html（由前端路由接管）
    return _serve_file(dist / "index.html", fallback_html=_PLACEHOLDER_HTML)


def _serve_file(path: Path, *, fallback_html: str | None = None) -> Response:
    if not path.is_file():
        return HTMLResponse(fallback_html or "not found", status_code=404)
    suffix = path.suffix
    headers = {"Cache-Control": "no-cache"}
    if suffix == ".gz" or path.name.endswith(".gz"):
        # .gz 副本：还原原始扩展名定 Content-Type，并声明 Content-Encoding
        real_suffix = Path(path.name[:-3]).suffix
        return Response(
            content=path.read_bytes(),
            media_type=_CONTENT_TYPES.get(real_suffix, "application/octet-stream"),
            headers={**headers, "Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
        )
    media_type = _CONTENT_TYPES.get(suffix, "application/octet-stream")
    if suffix in (".html",):
        return HTMLResponse(path.read_text(encoding="utf-8"), headers=headers)
    if suffix in (".js", ".mjs", ".css", ".json", ".svg", ".txt", ".map"):
        return Response(content=path.read_bytes(), media_type=media_type, headers=headers)
    return FileResponse(path, media_type=media_type, headers=headers)


def negotiate(request: Request, path: Path) -> Response:  # pragma: no cover - 保留扩展点
    """按 Accept-Encoding 协商压缩副本（当前 _serve_file 内联实现，保留作扩展）。"""
    gz = _pick_gz(path, request.headers.get("accept-encoding", ""))
    return _serve_file(gz or path)


__all__ = ["router", "resolve_web_dist"]
