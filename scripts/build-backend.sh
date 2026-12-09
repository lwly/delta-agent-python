#!/usr/bin/env bash
# 构建 Python 后端 PyInstaller 二进制（DMG 打包用）。
# 产物：packages/backend-dist/delta-serve（onefile）
# 用法：scripts/build-backend.sh
set -euo pipefail
cd "$(dirname "$0")/.."

uv add --dev pyinstaller >/dev/null 2>&1 || true

uv run pyinstaller \
  --onefile --noconfirm --clean \
  --name delta-serve \
  --distpath packages/backend-dist \
  --workpath build/pyinstaller \
  --specpath build/pyinstaller \
  --hidden-import uvicorn.loops.auto \
  --hidden-import uvicorn.protocols.http.auto \
  --hidden-import uvicorn.protocols.http.h11_impl \
  --hidden-import uvicorn.protocols.websockets.auto \
  --hidden-import uvicorn.protocols.websockets.wsproto_impl \
  --hidden-import uvicorn.lifespan.on \
  --hidden-import uvicorn.lifespan.off \
  scripts/delta_serve_entry.py

echo "OK: packages/backend-dist/delta-serve"
