"""Unit tests for API Gateway pure core logic (config, log buffer, security, routing).

Runs directly with stdlib ``unittest`` + ``PyJWT`` + ``cryptography`` without
requiring ``fastapi``, ``httpx``, or ``pytest``:
    PYTHONPATH=src/backend/gateway python3 -m unittest discover -s src/backend/gateway/tests/unit -v

Also auto-discovered and executed by ``uv run pytest src/backend/gateway/tests/unit`` in CI.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any

import jwt

try:
    from .conftest import (
        ensure_gateway_on_syspath,
        generate_rsa_keypair_pem,
        mint_test_jwt,
    )
except ImportError:
    from conftest import (  # type: ignore[no-redef]
        ensure_gateway_on_syspath,
        generate_rsa_keypair_pem,
        mint_test_jwt,
    )

ensure_gateway_on_syspath()

from app.config import (  # noqa: E402
    ConfigError,
    GatewaySettings,
    load_settings,
)
from app.log_buffer import (  # noqa: E402
    SENSITIVE_KEYS,
    AuditLogBuffer,
    sanitize_log_data,
)
from app.service import (  # noqa: E402
    ActiveSessionCache,
    GatewayError,
    SlidingWindowRateLimiter,
    UpstreamRouteTarget,
    VerifiedTokenClaims,
    build_error_payload,
    decode_and_verify_jwt,
    evaluate_session_status,
    extract_bearer_token,
    normalize_upstream_error,
    resolve_gateway_route,
    resolve_request_id,
    sanitize_forward_headers,
    validate_card_id,
    validate_duel_id,
    verify_internal_token,
)


class TestGatewayConfig(unittest.TestCase):
    """Fail-fast configuration loading and validation tests."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.private_pem, cls.public_pem = generate_rsa_keypair_pem()

    def _create_temp_secrets(self, tmpdir: str) -> tuple[Path, Path]:
        ca_path = Path(tmpdir) / "ca.crt"
        jwt_pub_path = Path(tmpdir) / "jwt_public.pem"
        ca_path.write_text(
            "-----BEGIN CERTIFICATE-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A\n-----END CERTIFICATE-----\n",
            encoding="utf-8",
        )
        jwt_pub_path.write_text(self.public_pem, encoding="utf-8")
        return ca_path, jwt_pub_path

    def test_load_settings_fails_when_env_empty_in_prod(self) -> None:
        with self.assertRaises(ConfigError):
            load_settings({})

    def test_load_settings_fails_when_internal_token_missing_in_prod(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, jwt_pub_path = self._create_temp_secrets(tmpdir)
            env = {
                "CA_CERT_PATH": str(ca_path),
                "JWT_PUBLIC_KEY_PATH": str(jwt_pub_path),
            }
            with self.assertRaises(ConfigError):
                load_settings(env)

    def test_load_settings_fails_when_internal_token_is_blank_or_missing_file_in_prod(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, jwt_pub_path = self._create_temp_secrets(tmpdir)
            for extra_env in (
                {"INTERNAL_SERVICE_TOKEN": "   "},
                {
                    "INTERNAL_SERVICE_TOKEN_FILE": str(
                        Path(tmpdir) / "nonexistent_token.txt"
                    )
                },
            ):
                with self.subTest(extra_env=extra_env):
                    env = {
                        "CA_CERT_PATH": str(ca_path),
                        "JWT_PUBLIC_KEY_PATH": str(jwt_pub_path),
                        **extra_env,
                    }
                    with self.assertRaises(ConfigError):
                        load_settings(env)

    def test_load_settings_rejects_wildcard_allowed_origins(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, jwt_pub_path = self._create_temp_secrets(tmpdir)
            env = {
                "INTERNAL_SERVICE_TOKEN": "prod-strong-internal-token-9876543210",
                "CA_CERT_PATH": str(ca_path),
                "JWT_PUBLIC_KEY_PATH": str(jwt_pub_path),
                "ALLOWED_ORIGINS": "*",
            }
            with self.assertRaises(ConfigError):
                load_settings(env)

    def test_load_settings_fails_when_certificates_missing_in_prod(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_ca = Path(tmpdir) / "missing_ca.crt"
            missing_jwt = Path(tmpdir) / "missing_jwt_public.pem"
            env = {
                "INTERNAL_SERVICE_TOKEN": "prod-strong-internal-token-9876543210",
                "CA_CERT_PATH": str(missing_ca),
                "JWT_PUBLIC_KEY_PATH": str(missing_jwt),
            }
            with self.assertRaises(ConfigError):
                load_settings(env)

    def test_load_settings_fails_when_jwt_public_key_missing_in_prod(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path = Path(tmpdir) / "ca.crt"
            ca_path.write_text(
                "-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n",
                encoding="utf-8",
            )
            missing_jwt = Path(tmpdir) / "missing_jwt_public.pem"
            env = {
                "INTERNAL_SERVICE_TOKEN": "prod-strong-internal-token-9876543210",
                "CA_CERT_PATH": str(ca_path),
                "JWT_PUBLIC_KEY_PATH": str(missing_jwt),
            }
            with self.assertRaises(ConfigError):
                load_settings(env)

    def test_load_settings_rejects_http_upstream_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, jwt_pub_path = self._create_temp_secrets(tmpdir)
            base_env = {
                "INTERNAL_SERVICE_TOKEN": "prod-strong-internal-token-9876543210",
                "CA_CERT_PATH": str(ca_path),
                "JWT_PUBLIC_KEY_PATH": str(jwt_pub_path),
                "REGISTRATION_URL": "https://registration:8001",
                "LOGIN_URL": "https://login:8002",
                "CARDS_TEAM_URL": "https://cards_team:8003",
                "DUELS_URL": "https://duels:8004",
            }
            insecure_variants = (
                ("REGISTRATION_URL", "http://registration:8001"),
                ("LOGIN_URL", "http://login:8002"),
                ("CARDS_TEAM_URL", "http://cards_team:8003"),
                ("DUELS_URL", "http://duels:8004"),
            )
            for key, bad_url in insecure_variants:
                with self.subTest(env_var=key, url=bad_url):
                    env = dict(base_env)
                    env[key] = bad_url
                    with self.assertRaises(ConfigError):
                        load_settings(env)

    def test_load_settings_rejects_invalid_port_and_non_finite_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, jwt_pub_path = self._create_temp_secrets(tmpdir)
            base_env = {
                "INTERNAL_SERVICE_TOKEN": "prod-strong-internal-token-9876543210",
                "CA_CERT_PATH": str(ca_path),
                "JWT_PUBLIC_KEY_PATH": str(jwt_pub_path),
            }
            for bad_extra in (
                {"PORT": "0"},
                {"PORT": "70000"},
                {"PORT": "abc"},
                {"UPSTREAM_TIMEOUT_SECONDS": "nan"},
                {"UPSTREAM_TIMEOUT_SECONDS": "inf"},
                {"UPSTREAM_TIMEOUT_SECONDS": "-1"},
            ):
                with self.subTest(bad_extra=bad_extra), self.assertRaises(ConfigError):
                    load_settings({**base_env, **bad_extra})

    def test_load_settings_succeeds_with_compose_style_env_and_temp_secrets(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, jwt_pub_path = self._create_temp_secrets(tmpdir)
            env = {
                "PORT": "8443",
                "REGISTRATION_URL": "https://registration:8001",
                "LOGIN_URL": "https://login:8002",
                "CARDS_TEAM_URL": "https://cards_team:8003",
                "DUELS_URL": "https://duels:8004",
                "CA_CERT_PATH": str(ca_path),
                "JWT_PUBLIC_KEY_PATH": str(jwt_pub_path),
                "INTERNAL_SERVICE_TOKEN": "prod-strong-internal-token-9876543210",
                "ALLOWED_ORIGIN": "https://localhost:4173,http://localhost:4173",
                "AUTH_RATE_LIMIT_REQUESTS": "30",
                "AUTH_RATE_LIMIT_WINDOW_SECONDS": "120",
                "MAX_REQUEST_BODY_BYTES": "524288",
            }
            settings = load_settings(env)
            self.assertIsInstance(settings, GatewaySettings)
            self.assertEqual(settings.service_name, "gateway")
            self.assertEqual(settings.port, 8443)
            self.assertEqual(settings.max_request_body_bytes, 524288)
            self.assertEqual(str(settings.ca_cert_path), str(ca_path))
            self.assertEqual(str(settings.jwt_public_key_path), str(jwt_pub_path))
            self.assertEqual(
                settings.jwt_public_key_pem.strip(), self.public_pem.strip()
            )
            self.assertEqual(
                settings.internal_service_token,
                "prod-strong-internal-token-9876543210",
            )
            self.assertEqual(settings.auth_rate_limit_requests, 30)
            self.assertEqual(settings.auth_rate_limit_window_seconds, 120)
            self.assertIn("http://localhost:4173", settings.allowed_origins)
            self.assertIn("https://localhost:4173", settings.allowed_origins)

    def test_upstream_base_url_rejects_logger_and_unknown_service(self) -> None:
        settings = GatewaySettings()
        for bad_service in ("logger", "unknown", ""):
            with self.subTest(service=bad_service), self.assertRaises(ConfigError):
                settings.upstream_base_url(bad_service)

    def test_load_settings_supports_token_file_and_inline_escaped_jwt_pem(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, _ = self._create_temp_secrets(tmpdir)
            token_file = Path(tmpdir) / "internal_token.txt"
            token_file.write_text(
                "  token-from-secret-file-12345  \n", encoding="utf-8"
            )
            escaped_pem = self.public_pem.strip().replace("\n", "\\n")

            settings = load_settings(
                {
                    "CA_CERT_PATH": str(ca_path),
                    "INTERNAL_SERVICE_TOKEN_FILE": str(token_file),
                    "JWT_PUBLIC_KEY_PEM": escaped_pem,
                }
            )
            self.assertEqual(
                settings.internal_service_token, "token-from-secret-file-12345"
            )
            self.assertEqual(
                settings.jwt_public_key_pem.strip(), self.public_pem.strip()
            )

            # Empty token file, empty CA_CERT_PATH, empty ALLOWED_ORIGIN, non-float timeout
            empty_token_file = Path(tmpdir) / "empty_token.txt"
            empty_token_file.write_text("   \n", encoding="utf-8")
            for bad_env in (
                {
                    "CA_CERT_PATH": str(ca_path),
                    "INTERNAL_SERVICE_TOKEN_FILE": str(empty_token_file),
                    "JWT_PUBLIC_KEY_PEM": self.public_pem,
                },
                {
                    "CA_CERT_PATH": "   ",
                    "INTERNAL_SERVICE_TOKEN": "tok",
                    "JWT_PUBLIC_KEY_PEM": self.public_pem,
                },
                {
                    "CA_CERT_PATH": str(ca_path),
                    "INTERNAL_SERVICE_TOKEN": "tok",
                    "JWT_PUBLIC_KEY_PEM": self.public_pem,
                    "ALLOWED_ORIGIN": " , ",
                },
                {
                    "CA_CERT_PATH": str(ca_path),
                    "INTERNAL_SERVICE_TOKEN": "tok",
                    "JWT_PUBLIC_KEY_PEM": self.public_pem,
                    "UPSTREAM_TIMEOUT_SECONDS": "not-a-float",
                },
            ):
                with self.subTest(bad_env=bad_env), self.assertRaises(ConfigError):
                    load_settings(bad_env)

    def test_load_settings_rejects_corrupted_or_non_rsa_jwt_public_key(self) -> None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        ec_key = ec.generate_private_key(ec.SECP256R1())
        ec_pub_pem = (
            ec_key.public_key()
            .public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode("utf-8")
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            ca_path, _ = self._create_temp_secrets(tmpdir)
            for label, bad_pem in (
                ("plain_text", "NOT A VALID RSA KEY AT ALL"),
                (
                    "truncated_pem",
                    "-----BEGIN PUBLIC KEY-----\nAAAA\n-----END PUBLIC KEY-----",
                ),
                ("private_key_by_mistake", self.private_pem),
                ("ec_non_rsa_key", ec_pub_pem),
            ):
                with self.subTest(case=label):
                    bad_key_path = Path(tmpdir) / f"{label}.pem"
                    bad_key_path.write_text(bad_pem, encoding="utf-8")
                    with self.assertRaises(ConfigError):
                        load_settings(
                            {
                                "CA_CERT_PATH": str(ca_path),
                                "JWT_PUBLIC_KEY_PATH": str(bad_key_path),
                                "INTERNAL_SERVICE_TOKEN": "strong-internal-token-12345",
                            }
                        )


class TestAuditLogBuffer(unittest.IsolatedAsyncioTestCase):
    """Audit log ring buffer sanitization, cursor pagination, and FIFO eviction."""

    def test_sensitive_keys_constant_is_populated(self) -> None:
        lowered = {key.lower() for key in SENSITIVE_KEYS}
        for required_key in ("password", "authorization", "token", "dek", "pepper"):
            with self.subTest(key=required_key):
                self.assertIn(required_key, lowered)

    def test_sanitize_log_data_redacts_secrets_and_preserves_deck(self) -> None:
        raw_payload = {
            "username": "antonio",
            "deck": "starter_dx",
            "status_code": 401,
            "path": "/api/v1/collection",
            "password": "UltraSecretPassword!123",
            "Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.topsecretpayload.signature",
            "token": "raw-secret-token-value",
            "dek": "aabbccddeeff00112233445566778899",
            "wrapped_dek": "wrapped-secret-dek",
            "pepper": "server-side-pepper-value",
            "dotted.key": "ok-value",
            "$mongoOp": "safe-value",
            "nested": {
                "items": [
                    {
                        "password": "NestedPassword!456",
                        "safe_label": "ok",
                        "header_copy": "Bearer eyJNestedBearerTokenValue",
                        "raw_jwt_in_text": "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1MSJ9.sig123",
                    },
                    "Bearer eyJListItemBearerToken",
                ],
                "counts": [1, 2, 3],
            },
        }
        sanitized = sanitize_log_data(raw_payload)
        serialized = json.dumps(sanitized)

        leaked_secrets = (
            "UltraSecretPassword!123",
            "topsecretpayload",
            "raw-secret-token-value",
            "aabbccddeeff00112233445566778899",
            "wrapped-secret-dek",
            "server-side-pepper-value",
            "NestedPassword!456",
            "eyJNestedBearerTokenValue",
            "eyJListItemBearerToken",
            "sig123",
        )
        for secret in leaked_secrets:
            with self.subTest(secret=secret):
                self.assertNotIn(secret, serialized)

        self.assertEqual(sanitized["username"], "antonio")
        self.assertEqual(sanitized["deck"], "starter_dx")
        self.assertEqual(sanitized["dotted_key"], "ok-value")
        self.assertEqual(sanitized["_$mongoOp"], "safe-value")
        self.assertEqual(sanitized["status_code"], 401)
        self.assertEqual(sanitized["path"], "/api/v1/collection")
        self.assertEqual(sanitized["nested"]["items"][0]["safe_label"], "ok")
        self.assertEqual(sanitized["nested"]["counts"], [1, 2, 3])

    async def test_record_sync_and_async_record_assign_monotonic_ids_and_sanitize(
        self,
    ) -> None:
        buf = AuditLogBuffer(maxlen=100, service_name="gateway")

        buf.record_sync(
            "GATEWAY_AUTH_REJECTED",
            level="WARNING",
            user_id=None,
            request_id="req-1",
            message="JWT expired",
            metadata={
                "reason": "expired",
                "Authorization": "Bearer eyJShouldBeRedacted1",
            },
        )
        await buf.record(
            "GATEWAY_RATE_LIMITED",
            level="WARNING",
            user_id="user-42",
            request_id="req-2",
            message="Rate limit exceeded",
            metadata={
                "path": "/api/v1/auth/register",
                "password": "NeverLogThisPassword",
            },
        )

        page = await buf.get_since(since_id=0, limit=200)
        self.assertEqual(page["service"], "gateway")
        self.assertEqual(page["next_cursor"], 2)
        self.assertEqual(len(page["events"]), 2)

        first, second = page["events"]
        self.assertEqual(first["event_id"], 1)
        self.assertEqual(first["event_type"], "GATEWAY_AUTH_REJECTED")
        self.assertEqual(first["service"], "gateway")
        self.assertEqual(first["level"], "WARNING")
        self.assertEqual(first["request_id"], "req-1")
        self.assertEqual(first["message"], "JWT expired")
        self.assertEqual(first["metadata"]["reason"], "expired")
        self.assertIn("timestamp", first)

        self.assertEqual(second["event_id"], 2)
        self.assertEqual(second["event_type"], "GATEWAY_RATE_LIMITED")
        self.assertEqual(second["user_id"], "user-42")
        self.assertEqual(second["request_id"], "req-2")
        self.assertEqual(second["message"], "Rate limit exceeded")
        self.assertEqual(second["metadata"]["path"], "/api/v1/auth/register")

        dumped = json.dumps(page)
        self.assertNotIn("eyJShouldBeRedacted1", dumped)
        self.assertNotIn("NeverLogThisPassword", dumped)

    async def test_get_since_cursor_and_limit_pagination(self) -> None:
        buf = AuditLogBuffer(maxlen=50, service_name="gateway")
        for idx in range(1, 6):
            await buf.record(
                f"GATEWAY_EVENT_{idx}",
                request_id=f"req-{idx}",
                metadata={"index": idx},
            )

        page1 = await buf.get_since(since_id=0, limit=2)
        self.assertEqual([e["event_id"] for e in page1["events"]], [1, 2])
        self.assertEqual(page1["next_cursor"], 2)

        page2 = await buf.get_since(since_id=page1["next_cursor"], limit=2)
        self.assertEqual([e["event_id"] for e in page2["events"]], [3, 4])
        self.assertEqual(page2["next_cursor"], 4)

        page3 = await buf.get_since(since_id=page2["next_cursor"], limit=10)
        self.assertEqual([e["event_id"] for e in page3["events"]], [5])
        self.assertEqual(page3["next_cursor"], 5)

        page4 = await buf.get_since(since_id=page3["next_cursor"], limit=10)
        self.assertEqual(page4["events"], [])
        self.assertEqual(page4["next_cursor"], 5)

    async def test_fifo_eviction_beyond_maxlen(self) -> None:
        buf = AuditLogBuffer(maxlen=3, service_name="gateway")
        for idx in range(1, 6):
            buf.record_sync(f"EVENT_{idx}", request_id=f"req-{idx}")

        page = await buf.get_since(since_id=0, limit=20)
        self.assertEqual(len(page["events"]), 3)
        self.assertEqual([e["event_id"] for e in page["events"]], [3, 4, 5])
        self.assertEqual(
            [e["event_type"] for e in page["events"]], ["EVENT_3", "EVENT_4", "EVENT_5"]
        )
        self.assertEqual(page["next_cursor"], 5)

    async def test_empty_buffer_returns_zero_cursor(self) -> None:
        buf = AuditLogBuffer(maxlen=10, service_name="gateway")
        page = await buf.get_since(since_id=0, limit=200)
        self.assertEqual(page["service"], "gateway")
        self.assertEqual(page["next_cursor"], 0)
        self.assertEqual(page["events"], [])

    def test_sanitize_log_data_truncates_deep_nesting_and_validates_maxlen(
        self,
    ) -> None:
        with self.assertRaises(ValueError):
            AuditLogBuffer(maxlen=0)

        nested: Any = {"leaf": "ok"}
        for _ in range(20):
            nested = {"child": nested}
        sanitized_deep = sanitize_log_data(nested)
        self.assertIn("[TRUNCATED]", json.dumps(sanitized_deep))

        compound = sanitize_log_data(
            {
                "   ": "blank-symbol-key",
                "service_private_key_pem": "SECRET_PEM_DATA",
                "custom_obj": complex(1, 2),
            }
        )
        self.assertEqual(compound["   "], "blank-symbol-key")
        self.assertEqual(compound["service_private_key_pem"], "***")
        self.assertEqual(compound["custom_obj"], "(1+2j)")

    async def test_events_ingest_cleanly_into_logger_normalizer(self) -> None:
        repo_root = str(Path(__file__).resolve().parents[5])
        if repo_root not in sys.path:
            sys.path.append(repo_root)
        try:
            from src.backend.logger.app.sanitizer import (
                normalize_raw_event as logger_normalize_raw_event,
            )
        except ImportError:
            self.skipTest("Requires pydantic to import logger's sanitizer module")

        buf = AuditLogBuffer(maxlen=10, service_name="gateway")
        await buf.record(
            "GATEWAY_RATE_LIMITED",
            level="WARNING",
            user_id=None,
            request_id="req-compat-1",
            message="Rate limit exceeded for auth_token",
            metadata={
                "bucket": "auth_token",
                "client_ip": "127.0.0.1",
                "retry_after": 60,
            },
        )
        page = await buf.get_since(since_id=0, limit=10)
        self.assertEqual(len(page["events"]), 1)

        normalized = logger_normalize_raw_event("gateway", page["events"][0])
        self.assertIsNotNone(normalized)
        assert normalized is not None
        self.assertEqual(normalized.service, "gateway")
        self.assertEqual(normalized.event_id, 1)
        self.assertEqual(normalized.event_type, "GATEWAY_RATE_LIMITED")
        self.assertEqual(normalized.level, "WARNING")
        self.assertEqual(normalized.request_id, "req-compat-1")
        self.assertEqual(normalized.message, "Rate limit exceeded for auth_token")
        self.assertEqual(
            normalized.metadata,
            {"bucket": "auth_token", "client_ip": "127.0.0.1", "retry_after": 60},
        )


class TestInternalTokenVerification(unittest.TestCase):
    """Constant-time verification of ``X-Internal-Service-Token``."""

    def test_verify_internal_token_exact_match(self) -> None:
        self.assertTrue(
            verify_internal_token("internal-token-abc123", "internal-token-abc123")
        )

    def test_verify_internal_token_mismatch(self) -> None:
        self.assertFalse(verify_internal_token("wrong-token", "internal-token-abc123"))

    def test_verify_internal_token_none(self) -> None:
        self.assertFalse(verify_internal_token(None, "internal-token-abc123"))

    def test_verify_internal_token_empty_strings(self) -> None:
        self.assertFalse(verify_internal_token("", "internal-token-abc123"))
        self.assertFalse(verify_internal_token("internal-token-abc123", ""))
        self.assertFalse(verify_internal_token("", ""))


class TestJwtVerification(unittest.TestCase):
    """Real RS256 JWT verification using ephemeral in-memory RSA-2048 keys."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.private_pem, cls.public_pem = generate_rsa_keypair_pem()
        cls.other_private_pem, cls.other_public_pem = generate_rsa_keypair_pem()

    def test_decode_valid_rs256_jwt(self) -> None:
        user_id = str(uuid.uuid4())
        jti = str(uuid.uuid4())
        token = mint_test_jwt(
            self.private_pem,
            sub=user_id,
            jti=jti,
            username="antonio",
            exp_offset_seconds=1800,
            token_type="access",
        )
        claims = decode_and_verify_jwt(token, self.public_pem)
        self.assertIsInstance(claims, VerifiedTokenClaims)
        self.assertEqual(claims.user_id, user_id)
        self.assertEqual(claims.jti, jti)
        self.assertEqual(claims.username, "antonio")
        self.assertIsInstance(claims.exp, int)
        self.assertIsInstance(claims.iat, int)
        self.assertGreater(claims.exp, claims.iat)

    def test_decode_expired_jwt_raises_token_expired(self) -> None:
        token = mint_test_jwt(self.private_pem, exp_offset_seconds=-120)
        with self.assertRaises(GatewayError) as ctx:
            decode_and_verify_jwt(token, self.public_pem)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.code, "TOKEN_EXPIRED")

    def test_decode_jwt_signed_with_other_rsa_key_raises_invalid_token(self) -> None:
        token = mint_test_jwt(self.other_private_pem)
        with self.assertRaises(GatewayError) as ctx:
            decode_and_verify_jwt(token, self.public_pem)
        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(ctx.exception.code, "INVALID_TOKEN")

    def test_decode_refresh_token_type_rejected(self) -> None:
        token = mint_test_jwt(self.private_pem, token_type="refresh")
        with self.assertRaises(GatewayError) as ctx:
            decode_and_verify_jwt(token, self.public_pem)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_decode_empty_sub_rejected(self) -> None:
        for bad_sub in ("", "   "):
            with self.subTest(sub=bad_sub):
                token = mint_test_jwt(self.private_pem, sub=bad_sub)
                with self.assertRaises(GatewayError) as ctx:
                    decode_and_verify_jwt(token, self.public_pem)
                self.assertEqual(ctx.exception.status_code, 401)

    def test_decode_empty_jti_rejected(self) -> None:
        token = mint_test_jwt(self.private_pem, jti="")
        with self.assertRaises(GatewayError) as ctx:
            decode_and_verify_jwt(token, self.public_pem)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_decode_malformed_token_rejected(self) -> None:
        for raw_token in ("", "not-a-jwt", "a.b.c"):
            with self.subTest(raw_token=raw_token):
                with self.assertRaises(GatewayError) as ctx:
                    decode_and_verify_jwt(raw_token, self.public_pem)
                self.assertEqual(ctx.exception.status_code, 401)

    def test_decode_hs256_algorithm_rejected(self) -> None:
        forged = jwt.encode(
            {
                "sub": str(uuid.uuid4()),
                "jti": str(uuid.uuid4()),
                "username": "attacker",
                "token_type": "access",
                "iat": 1_700_000_000,
                "exp": 4_100_000_000,
            },
            "hmac-forged-secret-minimum-32-bytes-long",
            algorithm="HS256",
        )
        with self.assertRaises(GatewayError) as ctx:
            decode_and_verify_jwt(forged, self.public_pem)
        self.assertEqual(ctx.exception.status_code, 401)

    def test_extract_bearer_token_valid_and_malformed_headers(self) -> None:
        self.assertEqual(extract_bearer_token("Bearer abc.def.ghi"), "abc.def.ghi")
        self.assertEqual(extract_bearer_token("  bearer   tok123  "), "tok123")

        for missing in (None, "", "   "):
            with self.subTest(missing=missing):
                with self.assertRaises(GatewayError) as ctx:
                    extract_bearer_token(missing)
                self.assertEqual(ctx.exception.status_code, 401)
                self.assertEqual(ctx.exception.code, "MISSING_TOKEN")

        for malformed in ("Basic dXNlcjpwYXNz", "Bearer", "Bearer tok1 tok2"):
            with self.subTest(malformed=malformed):
                with self.assertRaises(GatewayError) as ctx:
                    extract_bearer_token(malformed)
                self.assertEqual(ctx.exception.status_code, 401)
                self.assertEqual(ctx.exception.code, "INVALID_AUTH_HEADER")

    def test_decode_rejects_empty_public_key_and_boolean_timestamps(self) -> None:
        valid_token = mint_test_jwt(self.private_pem)
        with self.assertRaises(GatewayError) as key_ctx:
            decode_and_verify_jwt(valid_token, "   ")
        self.assertEqual(key_ctx.exception.status_code, 401)
        self.assertEqual(key_ctx.exception.code, "INVALID_TOKEN")

        bool_iat_token = mint_test_jwt(self.private_pem, extra_claims={"iat": True})
        with self.assertRaises(GatewayError) as bool_ctx:
            decode_and_verify_jwt(bool_iat_token, self.public_pem)
        self.assertEqual(bool_ctx.exception.status_code, 401)
        self.assertEqual(bool_ctx.exception.code, "INVALID_TOKEN")


class TestSessionStatusEvaluation(unittest.TestCase):
    """Pattern-matching evaluation of ``login`` ``GET /internal/sessions/{jti}``."""

    def test_active_non_revoked_session_passes(self) -> None:
        result = evaluate_session_status(
            200,
            {"jti": "jti-active-1", "active": True, "revoked": False},
        )
        self.assertIsNone(result)

    def test_revoked_session_raises_401(self) -> None:
        for payload in (
            {"jti": "jti-rev-1", "active": False, "revoked": True},
            {"jti": "jti-rev-2", "active": True, "revoked": True},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(GatewayError) as ctx:
                    evaluate_session_status(200, payload)
                self.assertEqual(ctx.exception.status_code, 401)

    def test_inactive_session_raises_401(self) -> None:
        with self.assertRaises(GatewayError) as ctx:
            evaluate_session_status(
                200,
                {"jti": "jti-inactive", "active": False, "revoked": False},
            )
        self.assertEqual(ctx.exception.status_code, 401)

    def test_non_200_login_status_raises_502_fail_closed(self) -> None:
        for bad_status in (401, 403, 404, 422, 500, 503):
            with self.subTest(status_code=bad_status):
                with self.assertRaises(GatewayError) as ctx:
                    evaluate_session_status(
                        bad_status,
                        {
                            "error": {
                                "code": "UPSTREAM_ERR",
                                "message": "Unexpected status",
                            }
                        },
                    )
                self.assertEqual(ctx.exception.status_code, 502)
                self.assertEqual(ctx.exception.code, "AUTH_UPSTREAM_ERROR")

    def test_mismatched_or_invalid_jti_in_session_payload_raises_502(self) -> None:
        evaluate_session_status(
            200,
            {"jti": "jti-expected", "active": True, "revoked": False},
            expected_jti="jti-expected",
        )
        for bad_payload in (
            {"jti": "jti-someone-else", "active": True, "revoked": False},
            {"jti": "   ", "active": True, "revoked": False},
            {"jti": 12345, "active": True, "revoked": False},
            {"jti": "jti-expected", "active": 1, "revoked": 0},
        ):
            with self.subTest(payload=bad_payload):
                with self.assertRaises(GatewayError) as ctx:
                    evaluate_session_status(
                        200, bad_payload, expected_jti="jti-expected"
                    )
                self.assertEqual(ctx.exception.status_code, 502)
                self.assertEqual(ctx.exception.code, "AUTH_UPSTREAM_ERROR")

    def test_malformed_session_payload_raises_502(self) -> None:
        for bad_payload in (
            {"unexpected": "shape"},
            {"jti": "jti-1"},
            None,
            "not-a-dict",
            ["list-payload"],
        ):
            with self.subTest(payload=bad_payload):
                with self.assertRaises(GatewayError) as ctx:
                    evaluate_session_status(200, bad_payload)
                self.assertEqual(ctx.exception.status_code, 502)


class TestSlidingWindowRateLimiter(unittest.TestCase):
    """Per-IP and per-bucket in-memory sliding window rate limiter."""

    def test_requests_under_limit_allowed(self) -> None:
        now = [1000.0]
        limiter = SlidingWindowRateLimiter(
            max_requests=3, window_seconds=60, clock=lambda: now[0]
        )

        for _ in range(3):
            allowed, retry_after = limiter.check(
                "10.0.0.1", route_bucket="auth_register"
            )
            self.assertTrue(allowed)
            self.assertEqual(retry_after, 0)

    def test_requests_over_limit_blocked_with_retry_after(self) -> None:
        now = [1000.0]
        limiter = SlidingWindowRateLimiter(
            max_requests=2, window_seconds=60, clock=lambda: now[0]
        )

        self.assertEqual(
            limiter.check("10.0.0.1", route_bucket="auth_register"), (True, 0)
        )
        self.assertEqual(
            limiter.check("10.0.0.1", route_bucket="auth_register"), (True, 0)
        )

        allowed, retry_after = limiter.check("10.0.0.1", route_bucket="auth_register")
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry_after, 1)
        self.assertLessEqual(retry_after, 60)

    def test_unblocks_after_virtual_clock_advances(self) -> None:
        now = [2000.0]
        limiter = SlidingWindowRateLimiter(
            max_requests=2, window_seconds=60, clock=lambda: now[0]
        )

        self.assertTrue(limiter.check("10.0.0.1", route_bucket="auth_token")[0])
        now[0] = 2025.0
        self.assertTrue(limiter.check("10.0.0.1", route_bucket="auth_token")[0])

        now[0] = 2040.0
        allowed, retry_after = limiter.check("10.0.0.1", route_bucket="auth_token")
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry_after, 1)

        # First request (at t=2000) expires once clock passes t=2060.
        now[0] = 2060.5
        allowed_after_slide, retry_after_slide = limiter.check(
            "10.0.0.1", route_bucket="auth_token"
        )
        self.assertTrue(allowed_after_slide)
        self.assertEqual(retry_after_slide, 0)

    def test_isolates_different_client_ips(self) -> None:
        now = [3000.0]
        limiter = SlidingWindowRateLimiter(
            max_requests=1, window_seconds=60, clock=lambda: now[0]
        )

        self.assertTrue(limiter.check("192.168.1.10", route_bucket="auth_register")[0])
        self.assertFalse(limiter.check("192.168.1.10", route_bucket="auth_register")[0])
        self.assertTrue(limiter.check("192.168.1.11", route_bucket="auth_register")[0])

    def test_isolates_different_route_buckets(self) -> None:
        now = [4000.0]
        limiter = SlidingWindowRateLimiter(
            max_requests=1, window_seconds=60, clock=lambda: now[0]
        )

        self.assertTrue(limiter.check("10.0.0.5", route_bucket="auth_register")[0])
        self.assertFalse(limiter.check("10.0.0.5", route_bucket="auth_register")[0])
        self.assertTrue(limiter.check("10.0.0.5", route_bucket="auth_token")[0])

    def test_invalid_constructor_arguments_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            SlidingWindowRateLimiter(max_requests=0, window_seconds=60)
        with self.assertRaises(ValueError):
            SlidingWindowRateLimiter(max_requests=10, window_seconds=0)
        with self.assertRaises(ValueError):
            SlidingWindowRateLimiter(max_requests=10, window_seconds=60, max_buckets=0)

    def test_prunes_expired_buckets_and_enforces_max_buckets_bound(self) -> None:
        now = [1000.0]
        limiter = SlidingWindowRateLimiter(
            max_requests=2,
            window_seconds=60,
            clock=lambda: now[0],
            max_buckets=3,
        )
        for ip in ("10.0.0.1", "10.0.0.2", "10.0.0.3"):
            self.assertTrue(limiter.check(ip, route_bucket="auth_token")[0])
        self.assertEqual(len(limiter._buckets), 3)

        # Advance past window: stale buckets must be pruned before inserting a new IP
        now[0] = 1070.0
        self.assertTrue(limiter.check("10.0.0.4", route_bucket="auth_token")[0])
        self.assertEqual(len(limiter._buckets), 1)

        # Fill all 3 buckets within the active window, then add a 4th live IP -> strictly <= 3
        self.assertTrue(limiter.check("10.0.0.5", route_bucket="auth_token")[0])
        self.assertTrue(limiter.check("10.0.0.6", route_bucket="auth_token")[0])
        self.assertTrue(limiter.check("10.0.0.7", route_bucket="auth_token")[0])
        self.assertLessEqual(len(limiter._buckets), 3)


class TestRoutingAndPathValidation(unittest.TestCase):
    """Route resolution across all 23 public ``/api/v1/*`` endpoints and path validation."""

    SAMPLE_DUEL_ID = "9f1c2b3a-4d5e-4f6a-8b7c-1234567890ab"

    def test_resolve_all_23_public_api_v1_routes(self) -> None:
        duel_id = self.SAMPLE_DUEL_ID
        expected_routes = [
            # Auth (4)
            (
                "POST",
                "/api/v1/auth/register",
                "registration",
                "/register",
                False,
                True,
                False,
                None,
            ),
            ("POST", "/api/v1/auth/token", "login", "/token", False, True, False, None),
            (
                "POST",
                "/api/v1/auth/logout",
                "login",
                "/logout",
                True,
                False,
                False,
                None,
            ),
            (
                "GET",
                "/api/v1/auth/session",
                "login",
                "/session",
                True,
                False,
                False,
                None,
            ),
            # Player (4)
            (
                "POST",
                "/api/v1/player/initialize",
                "cards_team",
                "/player/initialize",
                True,
                False,
                False,
                None,
            ),
            (
                "GET",
                "/api/v1/player/profile",
                "cards_team",
                "/player/profile",
                True,
                False,
                False,
                None,
            ),
            (
                "PUT",
                "/api/v1/player/avatar",
                "cards_team",
                "/player/avatar",
                True,
                False,
                False,
                2_621_440,
            ),
            (
                "GET",
                "/api/v1/player/avatar",
                "cards_team",
                "/player/avatar",
                True,
                False,
                True,
                None,
            ),
            # Cards catalogue (3)
            ("GET", "/api/v1/cards", "cards_team", "/cards", False, False, False, None),
            (
                "GET",
                "/api/v1/cards/pinochet",
                "cards_team",
                "/cards/pinochet",
                False,
                False,
                False,
                None,
            ),
            (
                "GET",
                "/api/v1/cards/pinochet/image",
                "cards_team",
                "/cards/pinochet/image",
                False,
                False,
                True,
                None,
            ),
            # Collection & Team (5)
            (
                "GET",
                "/api/v1/collection",
                "cards_team",
                "/collection",
                True,
                False,
                False,
                None,
            ),
            ("GET", "/api/v1/team", "cards_team", "/team", True, False, False, None),
            ("PUT", "/api/v1/team", "cards_team", "/team", True, False, False, None),
            (
                "PATCH",
                "/api/v1/team/swap",
                "cards_team",
                "/team/swap",
                True,
                False,
                False,
                None,
            ),
            (
                "POST",
                "/api/v1/team/validate",
                "cards_team",
                "/team/validate",
                True,
                False,
                False,
                None,
            ),
            # Encounters & Duels (7)
            (
                "GET",
                "/api/v1/encounters",
                "duels",
                "/encounters",
                True,
                False,
                False,
                None,
            ),
            ("POST", "/api/v1/duels", "duels", "/duels", True, False, False, None),
            (
                "GET",
                "/api/v1/duels/active",
                "duels",
                "/duels/active",
                True,
                False,
                False,
                None,
            ),
            (
                "GET",
                "/api/v1/duels/history",
                "duels",
                "/duels/history",
                True,
                False,
                False,
                None,
            ),
            (
                "GET",
                f"/api/v1/duels/history/{duel_id}",
                "duels",
                f"/duels/history/{duel_id}",
                True,
                False,
                False,
                None,
            ),
            (
                "GET",
                f"/api/v1/duels/{duel_id}",
                "duels",
                f"/duels/{duel_id}",
                True,
                False,
                False,
                None,
            ),
            (
                "POST",
                f"/api/v1/duels/{duel_id}/action",
                "duels",
                f"/duels/{duel_id}/action",
                True,
                False,
                False,
                None,
            ),
        ]

        self.assertEqual(len(expected_routes), 23)

        for (
            method,
            path,
            exp_service,
            exp_upstream_path,
            exp_auth,
            exp_rate_limited,
            exp_binary,
            exp_max_body,
        ) in expected_routes:
            with self.subTest(method=method, path=path):
                target = resolve_gateway_route(method, path)
                self.assertIsInstance(target, UpstreamRouteTarget)
                self.assertEqual(target.service, exp_service)
                self.assertNotEqual(target.service, "logger")
                self.assertEqual(target.upstream_path, exp_upstream_path)
                self.assertEqual(target.requires_auth, exp_auth)
                self.assertEqual(target.rate_limited, exp_rate_limited)
                self.assertEqual(target.is_binary_response, exp_binary)
                self.assertEqual(target.max_body_bytes, exp_max_body)

    def test_avatar_upload_route_respects_custom_max_avatar_bytes(self) -> None:
        target = resolve_gateway_route(
            "PUT", "/api/v1/player/avatar", max_avatar_bytes=512_000
        )
        self.assertEqual(target.service, "cards_team")
        self.assertEqual(target.upstream_path, "/player/avatar")
        self.assertEqual(target.max_body_bytes, 512_000)

    def test_validate_card_id_accepts_catalog_ids_and_rejects_traversal(self) -> None:
        for valid_id in ("pinochet", "kim_il_sung", "mao_zedong", "gabibbo"):
            with self.subTest(valid_id=valid_id):
                self.assertEqual(validate_card_id(valid_id), valid_id)

        for invalid_id in (
            "../internal/logs",
            "..%2Finternal%2Flogs",
            "pinochet/../../logs",
            "..",
            "",
            "pinochet;rm",
            "bad card",
        ):
            with self.subTest(invalid_id=invalid_id):
                with self.assertRaises(GatewayError) as ctx:
                    validate_card_id(invalid_id)
                self.assertEqual(ctx.exception.status_code, 422)
                self.assertEqual(ctx.exception.code, "INVALID_CARD_ID")

    def test_validate_duel_id_accepts_uuid_and_rejects_traversal(self) -> None:
        self.assertEqual(validate_duel_id(self.SAMPLE_DUEL_ID), self.SAMPLE_DUEL_ID)

        for invalid_id in (
            "../internal/logs",
            "..%2Finternal%2Flogs",
            "active",
            "history",
            "not-a-uuid",
            "",
        ):
            with self.subTest(invalid_id=invalid_id):
                with self.assertRaises(GatewayError) as ctx:
                    validate_duel_id(invalid_id)
                self.assertEqual(ctx.exception.status_code, 422)
                self.assertEqual(ctx.exception.code, "INVALID_DUEL_ID")

    def test_resolve_gateway_route_blocks_card_id_path_traversal(self) -> None:
        exact_cases = (
            ("GET", "/api/v1/cards/../internal/logs", 404, "ROUTE_NOT_FOUND"),
            ("GET", "/api/v1/cards/..%2Finternal%2Flogs", 422, "INVALID_CARD_ID"),
            ("GET", "/api/v1/cards/../internal/logs/image", 404, "ROUTE_NOT_FOUND"),
            ("GET", "/api/v1/cards/..", 422, "INVALID_CARD_ID"),
            ("GET", "/api/v1/cards/..%2Finternal%2Flogs/image", 422, "INVALID_CARD_ID"),
        )
        for method, path, exp_status, exp_code in exact_cases:
            with self.subTest(method=method, path=path):
                with self.assertRaises(GatewayError) as ctx:
                    resolve_gateway_route(method, path)
                self.assertEqual(ctx.exception.status_code, exp_status)
                self.assertEqual(ctx.exception.code, exp_code)

    def test_resolve_gateway_route_blocks_duel_id_path_traversal(self) -> None:
        exact_cases = (
            ("GET", "/api/v1/duels/../internal/logs", 404, "ROUTE_NOT_FOUND"),
            ("GET", "/api/v1/duels/..%2Finternal%2Flogs", 422, "INVALID_DUEL_ID"),
            ("GET", "/api/v1/duels/history/../internal/logs", 404, "ROUTE_NOT_FOUND"),
            (
                "GET",
                "/api/v1/duels/history/..%2Finternal%2Flogs",
                422,
                "INVALID_DUEL_ID",
            ),
            ("POST", "/api/v1/duels/../internal/logs/action", 404, "ROUTE_NOT_FOUND"),
            (
                "POST",
                "/api/v1/duels/..%2Finternal%2Flogs/action",
                422,
                "INVALID_DUEL_ID",
            ),
            ("GET", "/api/v1/duels/not-a-uuid", 422, "INVALID_DUEL_ID"),
        )
        for method, path, exp_status, exp_code in exact_cases:
            with self.subTest(method=method, path=path):
                with self.assertRaises(GatewayError) as ctx:
                    resolve_gateway_route(method, path)
                self.assertEqual(ctx.exception.status_code, exp_status)
                self.assertEqual(ctx.exception.code, exp_code)

    def test_resolve_gateway_route_blocks_logger_and_unknown_routes(self) -> None:
        blocked_routes = (
            ("GET", "/api/v1/logs"),
            ("POST", "/api/v1/logs/poll-now"),
            ("GET", "/logs"),
            ("GET", "/internal/logs"),
            ("GET", "/api/v1/unknown"),
        )
        for method, path in blocked_routes:
            with self.subTest(method=method, path=path):
                with self.assertRaises(GatewayError) as ctx:
                    resolve_gateway_route(method, path)
                self.assertEqual(ctx.exception.status_code, 404)
                self.assertEqual(ctx.exception.code, "ROUTE_NOT_FOUND")

    def test_resolve_gateway_route_rejects_disallowed_method(self) -> None:
        for method, path in (
            ("DELETE", "/api/v1/cards"),
            ("PUT", "/api/v1/auth/register"),
        ):
            with self.subTest(method=method, path=path):
                with self.assertRaises(GatewayError) as ctx:
                    resolve_gateway_route(method, path)
                self.assertEqual(ctx.exception.status_code, 404)
                self.assertEqual(ctx.exception.code, "ROUTE_NOT_FOUND")


class TestHeadersRequestIdAndErrorNormalization(unittest.TestCase):
    """Header stripping, ``X-Request-ID`` hygiene, and uniform error formatting."""

    def test_sanitize_forward_headers_strips_internal_and_preserves_auth(self) -> None:
        incoming = {
            "X-Internal-Service-Token": "spoofed-client-token",
            "x-internal-foo": "spoofed-extra",
            "X-INTERNAL-DEBUG": "true",
            "X-Custom-Latin1": "caffè",
            "X-CRLF-Inject": "ok\r\nX-Evil: 1",
            "Bad Name": "value",
            "Authorization": "Bearer header.payload.signature",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        forwarded = sanitize_forward_headers(incoming, request_id="req-fixed-123")
        lowered = {k.lower(): v for k, v in forwarded.items()}

        self.assertNotIn("x-internal-service-token", lowered)
        self.assertNotIn("x-internal-foo", lowered)
        self.assertNotIn("x-internal-debug", lowered)
        self.assertNotIn("x-custom-latin1", lowered)
        self.assertNotIn("x-crlf-inject", lowered)
        self.assertNotIn("bad name", lowered)
        self.assertEqual(
            lowered.get("authorization"), "Bearer header.payload.signature"
        )
        self.assertEqual(lowered.get("content-type"), "application/json")
        self.assertEqual(lowered.get("x-request-id"), "req-fixed-123")

    def test_resolve_request_id_preserves_valid_incoming_value(self) -> None:
        self.assertEqual(resolve_request_id("req-abc123_XYZ-42"), "req-abc123_XYZ-42")

    def test_resolve_request_id_replaces_missing_or_unsafe_values(self) -> None:
        for bad_value in (None, "", "   ", "req\r\nX-Injected: true", "x" * 300):
            with self.subTest(bad_value=bad_value):
                resolved = resolve_request_id(bad_value)
                self.assertTrue(bool(resolved))
                self.assertNotIn("\r", resolved)
                self.assertNotIn("\n", resolved)
                self.assertLessEqual(len(resolved), 128)
                if bad_value:
                    self.assertNotEqual(resolved, bad_value)

    def test_build_error_payload_uniform_structure(self) -> None:
        with_details = build_error_payload(
            "ENCOUNTER_LOCKED",
            "Complete stage_1 first.",
            request_id="req-99",
            details={"requested_stage": 2},
        )
        self.assertEqual(
            with_details,
            {
                "error": {
                    "code": "ENCOUNTER_LOCKED",
                    "message": "Complete stage_1 first.",
                    "details": {"requested_stage": 2},
                    "request_id": "req-99",
                }
            },
        )

        without_details = build_error_payload(
            "UNAUTHORIZED", "Missing token.", request_id="req-100"
        )
        self.assertEqual(without_details["error"]["code"], "UNAUTHORIZED")
        self.assertEqual(without_details["error"]["message"], "Missing token.")
        self.assertEqual(without_details["error"]["request_id"], "req-100")
        self.assertIn("details", without_details["error"])
        self.assertIn(without_details["error"]["details"], (None, {}))

    def test_normalize_upstream_error_preserves_uniform_error_format(self) -> None:
        upstream_payload = {
            "error": {
                "code": "ENCOUNTER_LOCKED",
                "message": "Complete stage_2 before challenging stage_3.",
                "details": {"requested_stage": 3, "highest_unlocked_stage": 2},
            }
        }
        normalized = normalize_upstream_error(
            403, upstream_payload, request_id="req-77"
        )
        self.assertEqual(normalized["error"]["code"], "ENCOUNTER_LOCKED")
        self.assertEqual(
            normalized["error"]["message"],
            "Complete stage_2 before challenging stage_3.",
        )
        self.assertEqual(
            normalized["error"]["details"],
            {"requested_stage": 3, "highest_unlocked_stage": 2},
        )
        self.assertEqual(normalized["error"]["request_id"], "req-77")

    def test_normalize_upstream_error_maps_fastapi_detail_payloads(self) -> None:
        normalized_str = normalize_upstream_error(
            404,
            {"detail": "Card not found"},
            request_id="req-404",
        )
        self.assertIn("error", normalized_str)
        self.assertTrue(bool(normalized_str["error"]["code"]))
        self.assertIn("Card not found", str(normalized_str["error"]["message"]))
        self.assertEqual(normalized_str["error"]["request_id"], "req-404")

        validation_detail = [
            {"loc": ["body", "username"], "msg": "Field required", "type": "missing"}
        ]
        normalized_list = normalize_upstream_error(
            422,
            {"detail": validation_detail},
            request_id="req-422",
        )
        self.assertIn("error", normalized_list)
        self.assertTrue(bool(normalized_list["error"]["code"]))
        self.assertEqual(normalized_list["error"]["request_id"], "req-422")
        self.assertTrue(bool(normalized_list["error"].get("details")))

    def test_normalize_upstream_error_handles_plain_string_and_non_json(self) -> None:
        for raw_body in (
            "<html>502 Bad Gateway</html>",
            "",
            None,
            500,
            {"error": {"code": "", "message": "   "}},
            {"detail": "   "},
        ):
            with self.subTest(raw_body=raw_body):
                normalized = normalize_upstream_error(
                    502, raw_body, request_id="req-502"
                )
                self.assertIn("error", normalized)
                self.assertTrue(bool(normalized["error"]["code"].strip()))
                self.assertTrue(bool(normalized["error"]["message"].strip()))
                self.assertEqual(normalized["error"]["request_id"], "req-502")

    def test_normalize_upstream_error_dict_detail_and_all_default_codes(self) -> None:
        detail_dict = normalize_upstream_error(
            409,
            {
                "detail": {
                    "code": "DUPLICATE_USER",
                    "message": "Already exists",
                    "field": "username",
                }
            },
            request_id="req-dict",
        )
        self.assertEqual(detail_dict["error"]["code"], "DUPLICATE_USER")
        self.assertEqual(detail_dict["error"]["message"], "Already exists")
        self.assertEqual(detail_dict["error"]["details"]["field"], "username")

        expected_defaults = (
            (400, "BAD_REQUEST"),
            (401, "UNAUTHORIZED"),
            (403, "FORBIDDEN"),
            (404, "NOT_FOUND"),
            (405, "METHOD_NOT_ALLOWED"),
            (409, "CONFLICT"),
            (413, "PAYLOAD_TOO_LARGE"),
            (415, "UNSUPPORTED_MEDIA_TYPE"),
            (422, "VALIDATION_ERROR"),
            (429, "RATE_LIMIT_EXCEEDED"),
            (502, "UPSTREAM_BAD_GATEWAY"),
            (503, "SERVICE_UNAVAILABLE"),
            (504, "UPSTREAM_TIMEOUT"),
            (599, "UPSTREAM_ERROR"),
        )
        for status_code, expected_code in expected_defaults:
            with self.subTest(status_code=status_code):
                out = normalize_upstream_error(status_code, None, request_id="req-def")
                self.assertEqual(out["error"]["code"], expected_code)

        # Connection header token stripping
        forwarded = sanitize_forward_headers(
            {
                "Connection": "keep-alive, X-Hop-Secret",
                "X-Hop-Secret": "must-not-forward",
                "Accept": "application/json",
            },
            request_id="req-conn",
        )
        lowered = {k.lower(): v for k, v in forwarded.items()}
        self.assertNotIn("connection", lowered)
        self.assertNotIn("x-hop-secret", lowered)
        self.assertEqual(lowered["x-request-id"], "req-conn")


class TestCardsTeamAlignment(unittest.TestCase):
    """Cross-service core contract checks between Gateway and cards_team."""

    def test_avatar_limit_leaves_multipart_headroom_above_cards_team_limit(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[5]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from src.backend.cards_team.app.config import DEFAULT_AVATAR_MAX_BYTES

        defaults = GatewaySettings()
        self.assertEqual(DEFAULT_AVATAR_MAX_BYTES, 2 * 1024 * 1024)
        self.assertGreaterEqual(
            defaults.max_avatar_upload_bytes - DEFAULT_AVATAR_MAX_BYTES,
            512 * 1024,
        )

    def test_all_official_catalog_cards_and_image_urls_route_cleanly(self) -> None:
        repo_root = Path(__file__).resolve().parents[5]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from src.backend.cards_team.app.catalog import CardCatalog

        catalog = CardCatalog.from_file(
            repo_root / "cards" / "catalog.json",
            repo_root / "cards" / "img",
        )
        cards = catalog.list_cards()
        self.assertGreaterEqual(len(cards), 21)
        for card in cards:
            with self.subTest(card_id=card.card_id):
                self.assertEqual(validate_card_id(card.card_id), card.card_id)
                detail_target = resolve_gateway_route(
                    "GET", f"/api/v1/cards/{card.card_id}"
                )
                self.assertEqual(detail_target.service, "cards_team")
                self.assertEqual(detail_target.upstream_path, f"/cards/{card.card_id}")
                self.assertFalse(detail_target.requires_auth)

                image_target = resolve_gateway_route("GET", card.image_url)
                self.assertEqual(image_target.service, "cards_team")
                self.assertEqual(
                    image_target.upstream_path, f"/cards/{card.card_id}/image"
                )
                self.assertTrue(image_target.is_binary_response)
                self.assertFalse(image_target.requires_auth)

    def test_rs256_access_jwt_contract_matches_cards_team_decoder(self) -> None:
        repo_root = Path(__file__).resolve().parents[5]
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))
        from src.backend.cards_team.app.security import decode_access_jwt

        private_pem, public_pem = generate_rsa_keypair_pem()
        user_id = str(uuid.uuid4())
        jti = str(uuid.uuid4())
        token = mint_test_jwt(
            private_pem, sub=user_id, jti=jti, username="antonio_tamer"
        )

        gw_claims = decode_and_verify_jwt(token, public_pem)
        ct_user = decode_access_jwt(token, public_pem)

        self.assertEqual(gw_claims.user_id, ct_user.user_id)
        self.assertEqual(gw_claims.jti, ct_user.jti)
        self.assertEqual(gw_claims.username, ct_user.username)


class TestLoginContractAlignment(unittest.TestCase):
    """Contract checks aligned with login:8002 (JWT claims and /internal/sessions/{jti})."""

    def test_accepts_login_rs256_token_with_kid_header_and_all_claims(self) -> None:
        import time

        import jwt as pyjwt

        private_pem, public_pem = generate_rsa_keypair_pem()
        now = int(time.time())
        user_id = str(uuid.uuid4())
        jti = str(uuid.uuid4())
        token = pyjwt.encode(
            {
                "sub": user_id,
                "username": "simone_tamer",
                "jti": jti,
                "iat": now,
                "exp": now + 1800,
                "token_type": "access",
            },
            private_pem,
            algorithm="RS256",
            headers={"kid": "mesa-jwt-v1"},
        )
        claims = decode_and_verify_jwt(token, public_pem)
        self.assertEqual(claims.user_id, user_id)
        self.assertEqual(claims.username, "simone_tamer")
        self.assertEqual(claims.jti, jti)
        self.assertEqual(claims.iat, now)
        self.assertEqual(claims.exp, now + 1800)

    def test_evaluate_session_status_matches_all_three_login_redis_states(self) -> None:
        jti = str(uuid.uuid4())
        # 1. Active session in login-redis
        evaluate_session_status(200, {"jti": jti, "active": True, "revoked": False})

        # 2. Explicitly revoked session (after POST /logout)
        with self.assertRaises(GatewayError) as revoked_ctx:
            evaluate_session_status(200, {"jti": jti, "active": False, "revoked": True})
        self.assertEqual(revoked_ctx.exception.status_code, 401)
        self.assertEqual(revoked_ctx.exception.code, "SESSION_REVOKED")

        # 3. Expired / evicted / unknown session key in login-redis
        with self.assertRaises(GatewayError) as evicted_ctx:
            evaluate_session_status(
                200, {"jti": jti, "active": False, "revoked": False}
            )
        self.assertEqual(evicted_ctx.exception.status_code, 401)
        self.assertEqual(evicted_ctx.exception.code, "SESSION_REVOKED")

        # 4. Internal auth / validation failure from login maps to 502 fail-closed
        for bad_status in (403, 422):
            with self.subTest(bad_status=bad_status):
                with self.assertRaises(GatewayError) as err_ctx:
                    evaluate_session_status(
                        bad_status,
                        {
                            "error": {
                                "code": "INVALID_INTERNAL_TOKEN",
                                "message": "Denied",
                            }
                        },
                    )
                self.assertEqual(err_ctx.exception.status_code, 502)
                self.assertEqual(err_ctx.exception.code, "AUTH_UPSTREAM_ERROR")

    def test_active_session_cache_ttl_and_eviction(self) -> None:
        now = 100.0
        wall = 1_700_000_000.0
        cache = ActiveSessionCache(
            ttl_seconds=5.0,
            clock=lambda: now,
            wall_clock=lambda: wall,
        )
        self.assertFalse(cache.is_active("jti-1"))
        cache.mark_active("jti-1", token_exp=int(wall + 60))
        self.assertTrue(cache.is_active("jti-1"))

        now = 104.5
        self.assertTrue(cache.is_active("jti-1"))
        cache.evict("jti-1")
        self.assertFalse(cache.is_active("jti-1"))

        cache.mark_active("jti-2", token_exp=int(wall + 60))
        now = 110.0
        self.assertFalse(cache.is_active("jti-2"))


if __name__ == "__main__":
    unittest.main()
