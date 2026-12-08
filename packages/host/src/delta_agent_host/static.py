"""静态托管占位（T08，N8 拍板：前端形态后续确定）。

本模块的「静态托管」指的是 Web 控制台前端产物的服务入口；当前返回说明页，
``packages/web`` 前端拍板后替换为构建产物托管（K5 方案 a/b 待定）。
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(include_in_schema=False)

_PLACEHOLDER_HTML = """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>delta-py host</title></head>
<body>
  <h1>delta-py host</h1>
  <p>API 已就绪（仅监听 127.0.0.1）。Web 控制台前端形态待拍板（N8）。</p>
  <ul>
    <li>POST /api/sessions — 创建会话</li>
    <li>POST /api/sessions/{id}/messages — 发送消息</li>
    <li>GET /api/sessions/{id}/events — SSE 事件流</li>
    <li>POST /api/sessions/{id}/confirm — 确认恢复</li>
    <li>GET /api/search?q= — 全文检索</li>
  </ul>
</body>
</html>"""


@router.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse(_PLACEHOLDER_HTML)


__all__ = ["router"]
