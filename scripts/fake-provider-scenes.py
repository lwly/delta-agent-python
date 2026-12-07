#!/usr/bin/env python3
"""DELTA_FAKE_PROVIDER 场景定义对齐脚本（T01 交付，跨语言对齐核心手段）。

本脚本的「场景」指的是 E2E 冒烟中脚本化假 Provider 的确定性剧情定义
（scripted / error / burn / 空），**不是**录制的厂商 SSE fixture
（TS 版无此类 fixture，设计文档 N9 已核实）。语义逐一对齐 TS 版：
``packages/core/src/llm/fake-provider.ts`` + ``e2e/cli/e2e-cli.mjs``。

机制约定（§1.7）：
- 环境变量 ``DELTA_FAKE_PROVIDER`` 取值 scripted / error / burn / 空（无 Provider）；
- 配合隔离 HOME（HOME/USERPROFILE 指向临时目录）实现零网络零密钥；
- ``DELTA_FAKE_CHUNK_DELAY_MS`` 放慢流式分片（SIGINT 竞态窗口用）；
- ``DELTA_FAKE_LONG_REPLY=1`` 时 scripted 终答案换长文本（40 行）。

退出码口径：TS 版 F-29 完整协议为 0 成功 / 1 配置 / 2 引擎致命 / 3 轮次 /
4 预算 / 5 SIGINT；Python 骨架期（T01/T05）仅占位 0/1，完整语义 T08/N5 拍板。

用法：
    python scripts/fake-provider-scenes.py           # 打印场景对齐表
    python scripts/fake-provider-scenes.py --emit    # 写出 fixtures JSON
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

FINAL_TEXT = "E2E_FAKE_DONE：任务已完成。"
LONG_TEXT = "\n".join(f"E2E_FAKE_LINE_{i}：流式分片用于 SIGINT 竞态窗口。" for i in range(40))
NOTE_CONTENT = "e2e note content"

ENV_VAR = "DELTA_FAKE_PROVIDER"
ENV_CHUNK_DELAY = "DELTA_FAKE_CHUNK_DELAY_MS"
ENV_LONG_REPLY = "DELTA_FAKE_LONG_REPLY"


def _read_file_script(call_id: str) -> list[dict[str, Any]]:
    """scripted 第一轮：read_file(note.txt) 工具调用，arguments 对半分片（TS 同构）。"""
    args_json = json.dumps({"path": "note.txt"}, ensure_ascii=False, separators=(",", ":"))
    half = (len(args_json) + 1) // 2
    return [
        {
            "type": "tool_call_delta",
            "index": 0,
            "id": call_id,
            "name": "read_file",
            "argsDelta": "",
        },
        {"type": "tool_call_delta", "index": 0, "argsDelta": args_json[:half]},
        {"type": "tool_call_delta", "index": 0, "argsDelta": args_json[half:]},
    ]


def _text_chunks(text: str) -> list[dict[str, Any]]:
    """终答案按 8 字符分片（对齐 TS ``text.match(/.{1,8}/gs)``）。"""
    return [{"type": "text_delta", "text": text[i : i + 8]} for i in range(0, len(text), 8)]


def _usage_done(input_tokens: int, output_tokens: int) -> list[dict[str, Any]]:
    """一轮结尾的 usage + done 事件对。"""
    return [
        {"type": "usage", "inputTokens": input_tokens, "outputTokens": output_tokens},
        {"type": "done"},
    ]


def build_scenes() -> dict[str, Any]:
    """场景定义（可 JSON 序列化；tests/fixtures 沉淀与 E2E 断言共用）。"""
    return {
        "env_var": ENV_VAR,
        "aux_env": {ENV_CHUNK_DELAY: "0", ENV_LONG_REPLY: "0"},
        "project_fixture": {"note.txt": NOTE_CONTENT},
        "scenes": {
            "scripted": {
                "description": "确定性两轮脚本：历史无 tool 消息 → read_file(note.txt)；"
                "已有 tool 结果 → 终答案 E2E_FAKE_DONE（多轮运行可重复触发）",
                "turns": [
                    {
                        "when": "no_tool_result_in_history",
                        "events": _read_file_script("fake_call_1") + _usage_done(100, 20),
                    },
                    {
                        "when": "has_tool_result_in_history",
                        "events": _text_chunks(FINAL_TEXT) + _usage_done(100, 20),
                    },
                ],
                "long_reply_text": LONG_TEXT,
                "assertions": {
                    "result_contains": "E2E_FAKE_DONE",
                    "tool_calls_include": ["read_file"],
                    "usage_input_tokens_gt": 0,
                },
                "exit_code_ts_f29": 0,
                "exit_code_py_skeleton": 0,
            },
            "error": {
                "description": "每次调用立即产出不可重试错误（引擎致命错误路径）",
                "turns": [
                    {
                        "when": "always",
                        "events": [
                            {
                                "type": "error",
                                "message": "e2e fake: fatal provider error",
                                "retriable": False,
                            },
                            {"type": "done"},
                        ],
                    }
                ],
                "exit_code_ts_f29": 2,
                "exit_code_py_skeleton": 1,
            },
            "burn": {
                "description": "与 scripted 同构两轮脚本，但每轮 usage 200k/200k；"
                "配 --max-cost 触发下一轮轮首预算 guard 硬停（优雅终止并输出摘要）",
                "turns": [
                    {
                        "when": "no_tool_result_in_history",
                        "events": _read_file_script("fake_call_1")
                        + [
                            {"type": "usage", "inputTokens": 200_000, "outputTokens": 200_000},
                            {"type": "done"},
                        ],
                    },
                    {
                        "when": "has_tool_result_in_history",
                        "events": _text_chunks(FINAL_TEXT)
                        + [
                            {"type": "usage", "inputTokens": 200_000, "outputTokens": 200_000},
                            {"type": "done"},
                        ],
                    },
                ],
                "cli_args_ts": ["--model", "gpt-4o-mini", "--max-cost", "0.001"],
                "exit_code_ts_f29": 4,
                "exit_code_py_skeleton": 1,
                "py_skeleton_note": "骨架期预算耗尽优雅终止输出摘要；退出码 4 语义 T08/N5 拍板",
            },
            "empty": {
                "description": "DELTA_FAKE_PROVIDER 显式置空且隔离 HOME 无任何 Provider 配置/Key"
                " → 配置错误路径（证明外部路径零 Key 可跑）",
                "env_value": "",
                "exit_code_ts_f29": 1,
                "exit_code_py_skeleton": 1,
            },
        },
        "isolation": {
            "home_env": ["HOME", "USERPROFILE"],
            "negative_assertion": "隔离 HOME 下不得创建 TS 版配置目录（.delta，非 -py）",
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--emit",
        action="store_true",
        help="写出 tests/fixtures/fake-provider-scenes.json（相对仓库根）",
    )
    args = parser.parse_args()
    scenes = build_scenes()

    if args.emit:
        repo_root = Path(__file__).resolve().parent.parent
        out = repo_root / "tests" / "fixtures" / "fake-provider-scenes.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(scenes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"written: {out}")
        return

    print(f"{'scene':<10} {'TS F-29 exit':<13} {'Py skeleton exit':<17} description")
    for name, sc in scenes["scenes"].items():
        print(
            f"{name:<10} {sc['exit_code_ts_f29']:<13} {sc['exit_code_py_skeleton']:<17} "
            f"{sc['description'][:60]}"
        )


if __name__ == "__main__":
    main()