"""KeyStore 单测（临时 HOME 隔离；keyring 走桩后端，不触真实钥匙串）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from delta_agent_core.providers import KEYRING_SERVICE, KeyStore


@pytest.fixture
def file_keystore(isolated_home: Path) -> KeyStore:
    """强制文件加密路径（绕开钥匙串，测试零污染）。"""
    return KeyStore(keyring_enabled=False)


def test_master_key_created_with_0600(file_keystore: KeyStore, isolated_home: Path) -> None:
    secret = isolated_home / ".delta-py" / "secret.key"
    assert not secret.exists()
    _ = file_keystore._load_master_key()  # noqa: SLF001 触发首次生成
    assert secret.exists()
    assert len(secret.read_bytes()) == 32
    if sys.platform != "win32":
        assert (secret.stat().st_mode & 0o777) == 0o600


def test_master_key_reused(file_keystore: KeyStore, isolated_home: Path) -> None:
    first = file_keystore._load_master_key()  # noqa: SLF001
    second = file_keystore._load_master_key()  # noqa: SLF001
    assert first == second
    # 切换 KeyStore 实例（同 HOME）仍复用同一把 master key
    assert KeyStore(keyring_enabled=False)._load_master_key() == first  # noqa: SLF001


def test_encrypt_prefix_and_roundtrip(file_keystore: KeyStore) -> None:
    cipher = file_keystore.encrypt("sk-ant-secret")
    assert cipher.startswith("enc:v1:")
    iv, tag, data = cipher[len("enc:v1:") :].split(":")
    assert iv and tag and data
    assert file_keystore.decrypt(cipher) == "sk-ant-secret"


def test_decrypt_malformed_returns_empty(file_keystore: KeyStore) -> None:
    assert file_keystore.decrypt("enc:v1:not:enough") == ""
    assert file_keystore.decrypt("enc:v1:a:a:a") == ""  # 非法 base64/长度
    assert file_keystore.decrypt("plain-value") == "plain-value"  # 无前缀按明文


def test_set_get_roundtrip_file_mode(file_keystore: KeyStore) -> None:
    stored = file_keystore.set("anthropic", "sk-ant-abc")
    assert stored.startswith("enc:v1:")
    assert file_keystore.get("anthropic", stored) == "sk-ant-abc"


def test_set_uses_keyring_when_enabled(isolated_home: Path) -> None:
    class FakeKeyring:
        store: dict[str, str] = {}

        def set_password(self, service: str, account: str, key: str) -> None:
            FakeKeyring.store[f"{service}/{account}"] = key

        def get_password(self, service: str, account: str) -> str | None:
            return FakeKeyring.store.get(f"{service}/{account}")

        def get_keyring(self) -> object:
            return self

    import delta_agent_core.providers.keystore as ks_mod

    fake = FakeKeyring()
    original = ks_mod._keyring_mod
    ks_mod._keyring_mod = fake  # type: ignore[assignment]
    try:
        store = KeyStore(keyring_enabled=True)
        stored = store.set("openai", "sk-oai-123")
        assert stored == "keyring:v1"
        assert fake.store[f"{KEYRING_SERVICE}/openai"] == "sk-oai-123"
        assert store.get("openai", stored) == "sk-oai-123"
    finally:
        ks_mod._keyring_mod = original
        FakeKeyring.store.clear()


def test_set_falls_back_to_file_when_keyring_raises(isolated_home: Path) -> None:
    class BrokenKeyring:
        def set_password(self, *a: object) -> None:
            raise RuntimeError("no keychain")

        def get_keyring(self) -> object:
            return self

    import delta_agent_core.providers.keystore as ks_mod

    original = ks_mod._keyring_mod
    ks_mod._keyring_mod = BrokenKeyring()  # type: ignore[assignment]
    try:
        store = KeyStore(keyring_enabled=True)
        stored = store.set("openai", "sk-oai-456")
        assert stored.startswith("enc:v1:")
        assert store.get("openai", stored) == "sk-oai-456"
    finally:
        ks_mod._keyring_mod = original


def test_secret_path_never_points_to_ts_dir(file_keystore: KeyStore) -> None:
    assert ".delta-py" in str(file_keystore._secret_path)  # noqa: SLF001
    assert "/.delta/" not in str(file_keystore._secret_path)


def test_ciphertext_is_not_plain_key(file_keystore: KeyStore, isolated_home: Path) -> None:
    cipher = file_keystore.encrypt("sk-ant-plain-visible")
    assert "sk-ant-plain-visible" not in cipher
    # 密文可 JSON 序列化落盘（models.json 兼容性）
    assert json.loads(json.dumps({"apiKey": cipher}))["apiKey"] == cipher


def test_os_urandom_master_key_uniqueness(isolated_home: Path) -> None:
    a_home = isolated_home / "a"
    b_home = isolated_home / "b"
    a_home.mkdir()
    b_home.mkdir()
    ka = KeyStore(keyring_enabled=False, secret_path=a_home / ".delta-py" / "secret.key")
    kb = KeyStore(keyring_enabled=False, secret_path=b_home / ".delta-py" / "secret.key")
    assert ka._load_master_key() != kb._load_master_key()  # noqa: SLF001
