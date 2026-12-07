"""models 命令 E2E（T05 验收 4）：respx mock Provider 的 add → list → test 闭环。

进程内 CliRunner 驱动（respx 无法拦截子进程网络），HOME 隔离 + keyring 禁用，
零密钥零真实网络。
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from delta_agent_cli.commands import models
from delta_agent_core.providers.keystore import KeyStore
from delta_agent_core.providers.registry import ProviderRegistry

runner = CliRunner()

BASE = "http://provider-mock.test/v1"
MODELS_URL = f"{BASE}/models"
CHAT_URL = f"{BASE}/chat/completions"

_MODELS_BODY = json.dumps(
    {"data": [{"id": "mock-chat-1", "object": "model"}]}
)
_CHAT_SSE = (
    'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
    'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2}}\n\n'
    "data: [DONE]\n\n"
)


def _isolated_registry(tmp_path: Path) -> ProviderRegistry:
    return ProviderRegistry(
        keystore=KeyStore(keyring_enabled=False, secret_path=tmp_path / "secret.key"),
        file=tmp_path / "models.json",
    )


@respx.mock
def test_models_add_list_test_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "_registry", lambda: _isolated_registry(tmp_path))
    respx.get(MODELS_URL).mock(return_value=httpx.Response(200, json=json.loads(_MODELS_BODY)))
    respx.post(CHAT_URL).mock(
        return_value=httpx.Response(
            200,
            content=_CHAT_SSE,
            headers={"content-type": "text/event-stream"},
        )
    )

    # add（全量 flag 非交互）
    add = runner.invoke(
        models.app,
        ["add", "e2e-openai", "--vendor", "openai", "--base-url", BASE,
         "--model", "mock-chat-1", "--key", "sk-e2e", "--set-default"],
    )
    assert add.exit_code == 0, add.output

    # list：条目可见 + 默认标记 + Key 掩码
    listed = runner.invoke(models.app, ["list"])
    assert listed.exit_code == 0
    assert "e2e-openai" in listed.output and "*" in listed.output and "sk-e2e" not in listed.output

    # test：1-token 探测走 respx mock → 连通正常
    tested = runner.invoke(models.app, ["test", "e2e-openai"])
    assert tested.exit_code == 0, tested.output
    assert "连通正常" in tested.output


@respx.mock
def test_models_test_unreachable_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "_registry", lambda: _isolated_registry(tmp_path))
    respx.route(host="provider-mock.test").mock(
        return_value=httpx.Response(500, text="boom")
    )
    add = runner.invoke(
        models.app,
        ["add", "bad-provider", "--vendor", "openai", "--base-url", BASE,
         "--model", "mock-chat-1", "--key", "sk-e2e"],
    )
    assert add.exit_code == 0
    tested = runner.invoke(models.app, ["test", "bad-provider"])
    assert tested.exit_code == 1
