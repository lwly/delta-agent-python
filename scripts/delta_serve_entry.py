"""PyInstaller 入口：delta-serve 后端二进制（uvicorn + delta_agent_host.app）。

打包：scripts/build-backend.sh（onefile，产物 packages/backend-dist/delta-serve）。
静态托管 Web 产物按 delta_agent_host.static.resolve_web_dist() 的 frozen 候选解析
（Contents/Resources/web，由 electron-builder extraResources 落位）。
"""

from __future__ import annotations

import argparse
import os

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(prog="delta-serve", description="delta-py 桌面后端")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("DELTA_SERVE_PORT", "8107")),
    )
    args = parser.parse_args()
    uvicorn.run(
        "delta_agent_host.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
