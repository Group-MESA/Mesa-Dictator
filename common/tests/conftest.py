"""Shared pytest fixtures and helpers for common/ unit tests."""

from __future__ import annotations

import datetime as dt
import ipaddress
import time
from pathlib import Path

import jwt
import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from common.secure import JWT_AUDIENCE, JWT_ISSUER


@pytest.fixture
def temp_data_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a temporary Fernet key and point DATA_KEY_PATH to it."""
    key_file = tmp_path / "data_key"
    key_file.write_bytes(Fernet.generate_key())
    monkeypatch.setenv("DATA_KEY_PATH", str(key_file))
    return key_file


@pytest.fixture(scope="session")
def rsa_keypair() -> tuple[bytes, bytes]:
    """Generate an ephemeral 2048-bit RSA keypair (private_pem, public_pem)."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


@pytest.fixture
def temp_rsa_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rsa_keypair: tuple[bytes, bytes],
) -> tuple[bytes, Path]:
    """Write the public RSA key to tmp_path and point JWT_PUBLIC_KEY_PATH to it."""
    priv_pem, pub_pem = rsa_keypair
    pub_file = tmp_path / "jwt_public.pem"
    pub_file.write_bytes(pub_pem)
    monkeypatch.setenv("JWT_PUBLIC_KEY_PATH", str(pub_file))
    return priv_pem, pub_file


@pytest.fixture(scope="session")
def other_rsa_private_key() -> bytes:
    """Generate a second unrelated RSA private key for invalid-signature tests."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def build_self_signed_cert(
    common_name: str = "localhost",
) -> tuple[bytes, bytes]:
    """Generate an ephemeral self-signed X.509 certificate and private key PEM."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = dt.datetime.now(dt.timezone.utc)
    san = x509.SubjectAlternativeName(
        [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(san, critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return cert_pem, key_pem


@pytest.fixture
def temp_ca_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a temporary CA certificate bundle and set CA_BUNDLE_PATH."""
    cert_pem, _ = build_self_signed_cert("test-ca")
    ca_file = tmp_path / "ca-bundle.pem"
    ca_file.write_bytes(cert_pem)
    monkeypatch.setenv("CA_BUNDLE_PATH", str(ca_file))
    return ca_file


def make_jwt(
    private_pem: bytes,
    *,
    omit: tuple[str, ...] = (),
    **overrides: object,
) -> str:
    """Create a signed RS256 JWT with default valid claims and optional omissions/overrides."""
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "sub": "user-123",
        "iat": now,
        "exp": now + 300,
        "jti": "token-jti-1",
        "roles": ["player"],
    }
    claims.update(overrides)
    for claim_name in omit:
        claims.pop(claim_name, None)
    return jwt.encode(claims, private_pem, algorithm="RS256")
