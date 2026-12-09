"""Unit tests for Login fail-fast configuration loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.backend.login.app.config import (
    DEFAULT_BF_TTL_SECONDS,
    DEFAULT_JWT_KEY_ID,
    DEFAULT_JWT_TTL_SECONDS,
    DEFAULT_LOG_BUFFER_MAXLEN,
    DEFAULT_REGISTRATION_TIMEOUT_SECONDS,
    get_settings,
    load_settings,
)


def _base_env(tmp_path: Path) -> dict[str, str]:
    ca = tmp_path / "ca.crt"
    cert = tmp_path / "login.crt"
    key = tmp_path / "login.key"
    jwt_priv = tmp_path / "jwt_private.pem"
    jwt_pub = tmp_path / "jwt_public.pem"
    for fpath in (ca, cert, key, jwt_priv, jwt_pub):
        fpath.write_text(f"dummy-{fpath.name}", encoding="utf-8")
    return {
        "REDIS_URL": "redis://login-redis:6379/0",
        "REGISTRATION_URL": "https://registration:8001/",
        "CA_CERT_PATH": str(ca),
        "TLS_CERT_PATH": str(cert),
        "TLS_KEY_PATH": str(key),
        "JWT_PRIVATE_KEY_PATH": str(jwt_priv),
        "JWT_PUBLIC_KEY_PATH": str(jwt_pub),
        "INTERNAL_SERVICE_TOKEN": "direct-token-123456",
    }


def test_load_settings_valid_direct_env_and_defaults(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    settings = load_settings(env)

    assert settings.service_name == "login"
    assert settings.redis_url == "redis://login-redis:6379/0"
    assert settings.registration_url == "https://registration:8001"
    assert settings.jwt_ttl_seconds == DEFAULT_JWT_TTL_SECONDS
    assert settings.jwt_key_id == DEFAULT_JWT_KEY_ID
    assert settings.bf_ttl_seconds == DEFAULT_BF_TTL_SECONDS
    assert settings.registration_timeout_seconds == DEFAULT_REGISTRATION_TIMEOUT_SECONDS
    assert settings.log_buffer_maxlen == DEFAULT_LOG_BUFFER_MAXLEN


def test_load_settings_from_files_and_redacts_repr(tmp_path: Path) -> None:
    token_file = tmp_path / "token.txt"
    kid_file = tmp_path / "kid.txt"
    token_file.write_text("file-internal-token-99\n", encoding="utf-8")
    kid_file.write_text("mesa-rs256-2\n", encoding="utf-8")

    settings = load_settings(
        {
            "REDIS_URL": "rediss://login-redis-tls:6380/1",
            "REGISTRATION_URL": "https://registration.internal:8443/prefix/",
            "INTERNAL_SERVICE_TOKEN_FILE": str(token_file),
            "JWT_KEY_ID_FILE": str(kid_file),
            "JWT_TTL_SECONDS": "900",
            "BF_TTL_SECONDS": "2.5",
            "REGISTRATION_TIMEOUT_SECONDS": "3.5",
            "REQUIRE_TLS_FILES": "off",
            "REQUIRE_JWT_KEYS": "false",
        }
    )

    assert settings.redis_url == "rediss://login-redis-tls:6380/1"
    assert settings.registration_url == "https://registration.internal:8443/prefix"
    assert settings.internal_service_token == "file-internal-token-99"
    assert settings.jwt_key_id == "mesa-rs256-2"
    assert settings.jwt_ttl_seconds == 900
    assert settings.bf_ttl_seconds == 2.5
    assert settings.registration_timeout_seconds == 3.5

    rendered = repr(settings)
    assert "file-internal-token-99" not in rendered


@pytest.mark.parametrize(
    ("overrides", "expected_fragment"),
    [
        ({"INTERNAL_SERVICE_TOKEN": ""}, "INTERNAL_SERVICE_TOKEN"),
        ({"INTERNAL_SERVICE_TOKEN": "1234567"}, "at least 8"),
        ({"REDIS_URL": "http://localhost:6379/0"}, "Invalid REDIS_URL"),
        ({"REDIS_URL": "redis:///0"}, "Invalid REDIS_URL"),
        ({"REGISTRATION_URL": "http://registration:8001"}, "Invalid REGISTRATION_URL"),
        ({"REGISTRATION_URL": "https:///path"}, "Invalid REGISTRATION_URL"),
        (
            {"REGISTRATION_URL": "https://registration:8001?foo=1"},
            "Invalid REGISTRATION_URL",
        ),
        (
            {"REGISTRATION_URL": "https://registration:8001#frag"},
            "Invalid REGISTRATION_URL",
        ),
        ({"CA_CERT_PATH": "   "}, "CA_CERT_PATH cannot be empty"),
        ({"TLS_CERT_PATH": "   "}, "TLS_CERT_PATH cannot be empty"),
        ({"TLS_KEY_PATH": "   "}, "TLS_KEY_PATH cannot be empty"),
        ({"JWT_PRIVATE_KEY_PATH": "   "}, "JWT_PRIVATE_KEY_PATH cannot be empty"),
        ({"JWT_PUBLIC_KEY_PATH": "   "}, "JWT_PUBLIC_KEY_PATH cannot be empty"),
        ({"REQUIRE_TLS_FILES": "maybe"}, "Invalid boolean"),
        ({"REQUIRE_JWT_KEYS": "nope"}, "Invalid boolean"),
        ({"JWT_TTL_SECONDS": "not-an-int"}, "Invalid integer"),
        ({"JWT_TTL_SECONDS": "59"}, "between 60 and 86400"),
        ({"JWT_TTL_SECONDS": "86401"}, "between 60 and 86400"),
        ({"BF_TTL_SECONDS": "not-a-float"}, "Invalid float"),
        ({"BF_TTL_SECONDS": "0"}, "finite positive"),
        ({"BF_TTL_SECONDS": "-1.5"}, "finite positive"),
        ({"BF_TTL_SECONDS": "nan"}, "finite positive"),
        ({"BF_TTL_SECONDS": "inf"}, "finite positive"),
        ({"REGISTRATION_TIMEOUT_SECONDS": "0"}, "finite positive"),
        ({"REGISTRATION_TIMEOUT_SECONDS": "nan"}, "finite positive"),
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


def test_load_settings_rejects_missing_tls_jwt_or_directory_paths(
    tmp_path: Path,
) -> None:
    missing_checks = [
        ("CA_CERT_PATH", "missing-ca.crt", "CA certificate file not found"),
        ("TLS_CERT_PATH", "missing.crt", "TLS certificate file not found"),
        ("TLS_KEY_PATH", "missing.key", "TLS private key file not found"),
        ("JWT_PRIVATE_KEY_PATH", "missing-priv.pem", "JWT private key file not found"),
        ("JWT_PUBLIC_KEY_PATH", "missing-pub.pem", "JWT public key file not found"),
    ]
    for key, filename, expected_msg in missing_checks:
        env = _base_env(tmp_path)
        env[key] = str(tmp_path / filename)
        with pytest.raises(RuntimeError, match=expected_msg):
            load_settings(env)

    subdir = tmp_path / "adir"
    subdir.mkdir()
    for key in (
        "CA_CERT_PATH",
        "TLS_CERT_PATH",
        "TLS_KEY_PATH",
        "JWT_PRIVATE_KEY_PATH",
        "JWT_PUBLIC_KEY_PATH",
    ):
        dir_env = _base_env(tmp_path)
        dir_env[key] = str(subdir)
        with pytest.raises(RuntimeError, match="must point to a file, not a directory"):
            load_settings(dir_env)


def test_load_settings_rejects_missing_or_unreadable_secret_files(
    tmp_path: Path,
) -> None:
    env = _base_env(tmp_path)
    del env["INTERNAL_SERVICE_TOKEN"]
    env["INTERNAL_SERVICE_TOKEN_FILE"] = str(tmp_path / "missing_token.txt")
    with pytest.raises(RuntimeError, match="does not exist"):
        load_settings(env)

    bad_utf8 = tmp_path / "bad_token.bin"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    env["INTERNAL_SERVICE_TOKEN_FILE"] = str(bad_utf8)
    with pytest.raises(RuntimeError, match="Unable to read file"):
        load_settings(env)

    bad_kid = tmp_path / "bad_kid.bin"
    bad_kid.write_bytes(b"\xff\xfe")
    kid_env = _base_env(tmp_path)
    kid_env["JWT_KEY_ID_FILE"] = str(bad_kid)
    with pytest.raises(RuntimeError, match="Unable to read file"):
        load_settings(kid_env)

    empty_kid = tmp_path / "empty_kid.txt"
    empty_kid.write_text("   \n", encoding="utf-8")
    kid_env["JWT_KEY_ID_FILE"] = str(empty_kid)
    with pytest.raises(RuntimeError, match="JWT_KEY_ID cannot be empty"):
        load_settings(kid_env)


def test_get_settings_caches_until_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _base_env(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    first = get_settings()
    monkeypatch.setenv("JWT_TTL_SECONDS", "600")
    second = get_settings()
    assert second is first
    assert second.jwt_ttl_seconds == DEFAULT_JWT_TTL_SECONDS

    get_settings.cache_clear()
    third = get_settings()
    assert third.jwt_ttl_seconds == 600
