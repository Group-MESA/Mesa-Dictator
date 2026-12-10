"""Unit tests for Login RS256 JWT issuance, JWKS export, and token validation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from src.backend.cards_team.app.security import (
    decode_access_jwt as decode_cards_team_jwt,
)
from src.backend.logger.app.security import decode_access_jwt as decode_logger_jwt
from src.backend.login.app.config import Settings
from src.backend.login.app.security import (
    InvalidTokenError,
    JWTManager,
    verify_internal_token,
)


def test_issue_and_verify_rs256_jwt_roundtrip(login_settings: Settings) -> None:
    manager = JWTManager.from_settings(login_settings)
    now = int(time.time())
    issued = manager.issue_access_token(
        user_id="11111111-1111-1111-1111-111111111111",
        username="red_tamer",
        now=now,
    )

    assert issued.token_type == "bearer"
    assert issued.expires_in == login_settings.jwt_ttl_seconds

    header = jwt.get_unverified_header(issued.access_token)
    assert header["alg"] == "RS256"
    assert header["kid"] == login_settings.jwt_key_id

    claims = manager.verify_access_token(issued.access_token)
    assert claims.user_id == "11111111-1111-1111-1111-111111111111"
    assert claims.username == "red_tamer"
    assert claims.token_type == "access"
    assert claims.iat == now
    assert claims.exp == now + login_settings.jwt_ttl_seconds
    assert claims.expires_at.endswith("Z")
    assert claims.remaining_ttl(now=now + 100) == login_settings.jwt_ttl_seconds - 100
    assert claims.remaining_ttl(now=claims.exp + 50) == 0
    uuid.UUID(claims.jti)


def test_jwks_verifies_issued_tokens_and_has_unpadded_base64url(
    login_settings: Settings,
) -> None:
    manager = JWTManager.from_settings(login_settings)
    issued = manager.issue_access_token(
        user_id="22222222-2222-2222-2222-222222222222",
        username="blue_tamer",
    )

    jwks = manager.build_jwks()
    assert len(jwks["keys"]) == 1
    jwk = jwks["keys"][0]
    assert jwk["kty"] == "RSA"
    assert jwk["use"] == "sig"
    assert jwk["alg"] == "RS256"
    assert jwk["kid"] == login_settings.jwt_key_id
    assert "=" not in jwk["n"]
    assert "=" not in jwk["e"]

    public_key_from_jwk = jwt.algorithms.RSAAlgorithm.from_jwk(jwk)
    decoded = jwt.decode(
        issued.access_token,
        public_key_from_jwk,  # type: ignore[arg-type]
        algorithms=["RS256"],
    )
    assert decoded["sub"] == "22222222-2222-2222-2222-222222222222"
    assert decoded["username"] == "blue_tamer"


def test_issued_jwt_is_accepted_by_cards_team_and_logger(
    login_settings: Settings,
) -> None:
    manager = JWTManager.from_settings(login_settings)
    issued = manager.issue_access_token(
        user_id="33333333-3333-3333-3333-333333333333",
        username="yellow_tamer",
    )
    public_pem = login_settings.jwt_public_key_path.read_text(encoding="utf-8")

    cards_user = decode_cards_team_jwt(issued.access_token, public_pem)
    assert cards_user.user_id == "33333333-3333-3333-3333-333333333333"
    assert cards_user.username == "yellow_tamer"
    assert cards_user.jti == issued.claims.jti

    logger_sub = decode_logger_jwt(issued.access_token, public_pem)
    assert logger_sub == "33333333-3333-3333-3333-333333333333"


def test_verify_access_token_rejects_expired_wrong_key_and_tampered_claims(
    login_settings: Settings,
) -> None:
    manager = JWTManager.from_settings(login_settings)

    # Empty & malformed tokens
    for bad in ("", "   ", "not.a.jwt"):
        with pytest.raises(InvalidTokenError):
            manager.verify_access_token(bad)

    # Expired token
    expired = manager.issue_access_token(
        user_id="44444444-4444-4444-4444-444444444444",
        username="old_tamer",
        now=int(time.time()) - login_settings.jwt_ttl_seconds - 120,
    )
    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(expired.access_token)

    # Signed with a different RSA private key
    other_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(
        {
            "sub": "attacker",
            "username": "attacker",
            "jti": str(uuid.uuid4()),
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
            "token_type": "access",
        },
        other_priv,
        algorithm="RS256",
    )
    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(forged)

    # alg=none / raw HS256 confusion forged with public PEM bytes
    pub_bytes = login_settings.jwt_public_key_path.read_bytes()
    header_b64 = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=")
    payload_b64 = base64.urlsafe_b64encode(b'{"sub":"x"}').rstrip(b"=")
    alg_none = f"{header_b64.decode()}.{payload_b64.decode()}."
    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(alg_none)

    hs_header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=")
    hs_payload = base64.urlsafe_b64encode(
        (
            f'{{"sub":"x","username":"x","jti":"j","iat":{int(time.time())},'
            f'"exp":{int(time.time()) + 600},"token_type":"access"}}'
        ).encode()
    ).rstrip(b"=")
    signing_input = hs_header + b"." + hs_payload
    hs_sig = base64.urlsafe_b64encode(
        hmac.new(pub_bytes, signing_input, hashlib.sha256).digest()
    ).rstrip(b"=")
    hs256_confused = f"{signing_input.decode()}.{hs_sig.decode()}"
    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(hs256_confused)

    # Wrong token_type or missing required claim
    priv_key = serialization.load_pem_private_key(
        login_settings.jwt_private_key_path.read_bytes(), password=None
    )
    refresh_token = jwt.encode(
        {
            "sub": "u1",
            "username": "u1",
            "jti": str(uuid.uuid4()),
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
            "token_type": "refresh",
        },
        priv_key,  # type: ignore[arg-type]
        algorithm="RS256",
    )
    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(refresh_token)

    missing_jti = jwt.encode(
        {
            "sub": "u1",
            "username": "u1",
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
            "token_type": "access",
        },
        priv_key,  # type: ignore[arg-type]
        algorithm="RS256",
    )
    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(missing_jti)


def test_jwt_manager_rejects_mismatched_or_corrupt_key_files(
    tmp_path: Path, login_settings: Settings
) -> None:
    other_pub = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    ).public_key()
    mismatched_pub_path = tmp_path / "other_pub.pem"
    mismatched_pub_path.write_bytes(
        other_pub.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )

    with pytest.raises(RuntimeError, match="matching RSA keypair"):
        JWTManager(
            private_key_path=login_settings.jwt_private_key_path,
            public_key_path=mismatched_pub_path,
            ttl_seconds=1800,
            key_id="mesa-rs256-1",
        )

    bad_pem = tmp_path / "corrupt.pem"
    bad_pem.write_text("not-a-pem-key", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Unable to load RSA private key"):
        JWTManager(
            private_key_path=bad_pem,
            public_key_path=login_settings.jwt_public_key_path,
            ttl_seconds=1800,
            key_id="mesa-rs256-1",
        )


def test_verify_internal_token_guard() -> None:
    expected = "super-internal-token-xyz"
    assert verify_internal_token(expected, expected) is True
    assert verify_internal_token("wrong-token", expected) is False
    assert verify_internal_token("", expected) is False
    assert verify_internal_token(None, expected) is False


@pytest.mark.parametrize("blank_field", ["sub", "username", "jti"])
def test_verify_access_token_rejects_empty_string_claims(
    login_settings: Settings, blank_field: str
) -> None:
    manager = JWTManager.from_settings(login_settings)
    priv_key = serialization.load_pem_private_key(
        login_settings.jwt_private_key_path.read_bytes(), password=None
    )
    payload: dict[str, object] = {
        "sub": "u1",
        "username": "ash_ketchum",
        "jti": str(uuid.uuid4()),
        "iat": int(time.time()),
        "exp": int(time.time()) + 600,
        "token_type": "access",
    }
    payload[blank_field] = "   "
    bad_jwt = jwt.encode(payload, priv_key, algorithm="RS256")  # type: ignore[arg-type]

    with pytest.raises(InvalidTokenError):
        manager.verify_access_token(bad_jwt)
