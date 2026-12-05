"""Unit tests for Registration fail-fast configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.backend.registration.app.config import (
    DEFAULT_BF_BIT_SIZE,
    DEFAULT_BF_HASH_COUNT,
    DEFAULT_PBKDF2_ITERATIONS,
    get_settings,
    load_settings,
)


def _base_env(tmp_path: Path) -> dict[str, str]:
    cert = tmp_path / "registration.crt"
    key = tmp_path / "registration.key"
    cert.write_text("dummy-cert", encoding="utf-8")
    key.write_text("dummy-key", encoding="utf-8")
    return {
        "SQLITE_PATH": str(tmp_path / "registration.db"),
        "REDIS_URL": "redis://registration-redis:6379/0",
        "PASSWORD_PEPPER": "direct-pepper-123456",
        "INTERNAL_SERVICE_TOKEN": "direct-token-123456",
        "TLS_CERT_PATH": str(cert),
        "TLS_KEY_PATH": str(key),
    }


def test_load_settings_valid_direct_env_and_tls_files(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    settings = load_settings(env)

    assert settings.service_name == "registration"
    assert settings.sqlite_path == tmp_path / "registration.db"
    assert settings.redis_url == "redis://registration-redis:6379/0"
    assert settings.bf_bit_size == DEFAULT_BF_BIT_SIZE
    assert settings.bf_hash_count == DEFAULT_BF_HASH_COUNT
    assert settings.pbkdf2_iterations == DEFAULT_PBKDF2_ITERATIONS


def test_load_settings_from_files_and_redacts_repr(tmp_path: Path) -> None:
    pepper_file = tmp_path / "pepper.txt"
    token_file = tmp_path / "token.txt"
    salt_file = tmp_path / "bf_salt.txt"
    pepper_file.write_text("file-pepper-secret-99\n", encoding="utf-8")
    token_file.write_text("file-internal-token-99\n", encoding="utf-8")
    salt_file.write_text("custom-bf-salt-v2\n", encoding="utf-8")

    settings = load_settings(
        {
            "REDIS_URL": "rediss://redis-tls:6380/1",
            "PASSWORD_PEPPER_FILE": str(pepper_file),
            "INTERNAL_SERVICE_TOKEN_FILE": str(token_file),
            "BF_SALT_FILE": str(salt_file),
            "REQUIRE_TLS_FILES": "off",
        }
    )

    assert settings.redis_url == "rediss://redis-tls:6380/1"
    assert settings.password_pepper == "file-pepper-secret-99"
    assert settings.internal_service_token == "file-internal-token-99"
    assert settings.bf_salt == "custom-bf-salt-v2"

    rendered = repr(settings)
    assert "file-pepper-secret-99" not in rendered
    assert "file-internal-token-99" not in rendered


@pytest.mark.parametrize(
    ("overrides", "expected_fragment"),
    [
        ({"PASSWORD_PEPPER": ""}, "PASSWORD_PEPPER"),
        ({"PASSWORD_PEPPER": "short"}, "at least 8"),
        ({"INTERNAL_SERVICE_TOKEN": ""}, "INTERNAL_SERVICE_TOKEN"),
        ({"INTERNAL_SERVICE_TOKEN": "1234567"}, "at least 8"),
        ({"SQLITE_PATH": "   "}, "SQLITE_PATH cannot be empty"),
        ({"TLS_CERT_PATH": "   "}, "TLS_CERT_PATH cannot be empty"),
        ({"TLS_KEY_PATH": "   "}, "TLS_KEY_PATH cannot be empty"),
        ({"REDIS_URL": "http://localhost:6379/0"}, "Invalid REDIS_URL"),
        ({"REDIS_URL": "redis:///0"}, "Invalid REDIS_URL"),
        ({"REQUIRE_TLS_FILES": "maybe"}, "Invalid boolean"),
        ({"BF_BIT_SIZE": "not-an-int"}, "Invalid integer"),
        ({"BF_BIT_SIZE": "0"}, "positive multiple of 8"),
        ({"BF_BIT_SIZE": "100"}, "positive multiple of 8"),
        ({"BF_HASH_COUNT": "0"}, "positive integer"),
        ({"PBKDF2_ITERATIONS": "99999"}, "at least 100000"),
        ({"LOG_BUFFER_MAXLEN": "9"}, "at least 10"),
    ],
)
def test_load_settings_fail_fast_validation(
    tmp_path: Path, overrides: dict[str, str], expected_fragment: str
) -> None:
    env = _base_env(tmp_path)
    env.update(overrides)

    with pytest.raises(RuntimeError, match=expected_fragment):
        load_settings(env)


def test_load_settings_rejects_missing_tls_or_directory_paths(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    env["TLS_CERT_PATH"] = str(tmp_path / "missing.crt")
    with pytest.raises(RuntimeError, match="TLS certificate file not found"):
        load_settings(env)

    env = _base_env(tmp_path)
    env["TLS_KEY_PATH"] = str(tmp_path / "missing.key")
    with pytest.raises(RuntimeError, match="TLS private key file not found"):
        load_settings(env)

    subdir = tmp_path / "adir"
    subdir.mkdir()
    for key in ("SQLITE_PATH", "TLS_CERT_PATH", "TLS_KEY_PATH"):
        dir_env = _base_env(tmp_path)
        dir_env[key] = str(subdir)
        with pytest.raises(RuntimeError, match="must point to a file, not a directory"):
            load_settings(dir_env)


def test_load_settings_rejects_missing_or_unreadable_secret_files(
    tmp_path: Path,
) -> None:
    env = _base_env(tmp_path)
    del env["PASSWORD_PEPPER"]
    env["PASSWORD_PEPPER_FILE"] = str(tmp_path / "missing_pepper.txt")
    with pytest.raises(RuntimeError, match="does not exist"):
        load_settings(env)

    bad_utf8 = tmp_path / "bad_pepper.bin"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    env["PASSWORD_PEPPER_FILE"] = str(bad_utf8)
    with pytest.raises(RuntimeError, match="Unable to read file"):
        load_settings(env)

    bad_salt = tmp_path / "bad_salt.bin"
    bad_salt.write_bytes(b"\xff\xfe")
    salt_env = _base_env(tmp_path)
    salt_env["BF_SALT_FILE"] = str(bad_salt)
    with pytest.raises(RuntimeError, match="Unable to read file"):
        load_settings(salt_env)


def test_get_settings_caches_until_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _base_env(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    first = get_settings()
    monkeypatch.setenv("BF_SALT", "changed-after-cache")
    second = get_settings()
    assert second is first
    assert second.bf_salt == "mesa-registration-bf-v1"

    get_settings.cache_clear()
    third = get_settings()
    assert third.bf_salt == "changed-after-cache"
