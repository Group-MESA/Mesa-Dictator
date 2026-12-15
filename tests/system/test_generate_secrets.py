"""Unit tests for the secret and TLS certificate generator script."""

from __future__ import annotations

import ipaddress
import re
import shutil
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

# Ensure the repository root is importable when pytest runs from any working directory.
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.generate_secrets import SERVICES, generate_all_secrets  # noqa: E402
from src.backend.logger.app.config import load_settings  # noqa: E402

APPUSER_UID = 10001
EXPECTED_SERVICES = (
    "gateway",
    "registration",
    "login",
    "cards_team",
    "duels",
    "logger",
)
REQUIRED_ENV_KEYS = (
    "INTERNAL_SERVICE_TOKEN",
    "PASSWORD_PEPPER",
    "DB_MASTER_KEY",
    "MONGO_INITDB_ROOT_USERNAME",
    "MONGO_INITDB_ROOT_PASSWORD",
    "MONGO_APP_USERNAME",
    "MONGO_APP_PASSWORD",
    "MONGO_DB",
    "MONGO_URI",
)


def _parse_env_file(env_path: Path) -> dict[str, str]:
    """Parse an unquoted KEY=VALUE environment file into a dictionary."""
    # Read all non-empty lines from the generated backend.env file.
    parsed: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Split strictly on the first '=' so base64 padding '=' inside values stays intact.
        key, value = line.split("=", 1)
        parsed[key] = value
    return parsed


def _snapshot_files(directory: Path, filenames: list[str]) -> dict[str, bytes]:
    """Read raw byte contents of named files inside a directory for comparison."""
    # Capture exact file bytes so idempotency and rotation checks are deterministic.
    return {name: (directory / name).read_bytes() for name in filenames}


def _has_uid_read_acl(path: Path, uid: int) -> bool:
    """Return True if POSIX ACL grants read permission to the given numeric UID."""
    # Resolve the full getfacl executable path without invoking a shell.
    getfacl_path = shutil.which("getfacl")
    if getfacl_path is None:
        return False
    # Query the file ACL entries and look for the user:<uid>:r-- rule.
    result = subprocess.run(
        [getfacl_path, "-p", "--numeric", str(path)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return False
    expected_prefix = f"user:{uid}:r"
    return any(line.startswith(expected_prefix) for line in result.stdout.splitlines())


def test_full_generation_creates_all_expected_artifacts(tmp_path: Path) -> None:
    """Verify generate_all_secrets creates CA, 6 service certs/keys, JWT pair, and backend.env."""
    # Seed a .gitkeep file to confirm the generator preserves existing directory markers.
    gitkeep_path = tmp_path / ".gitkeep"
    gitkeep_path.write_text("", encoding="utf-8")

    # Run full secret generation inside the isolated temporary directory.
    artifacts = generate_all_secrets(tmp_path, force=False)

    # Build the exact list of 17 expected artifact filenames.
    expected_names = [
        "ca.crt",
        "ca.key",
        "jwt_private.pem",
        "jwt_public.pem",
        "backend.env",
    ]
    for svc in EXPECTED_SERVICES:
        expected_names.append(f"{svc}.crt")
        expected_names.append(f"{svc}.key")

    # Check the returned artifact map and verify every file exists and is non-empty.
    assert set(SERVICES) == set(EXPECTED_SERVICES)
    assert set(artifacts.keys()) == set(expected_names)
    for name in expected_names:
        file_path = tmp_path / name
        assert file_path.is_file()
        assert file_path.stat().st_size > 0
        assert artifacts[name] == file_path

    # Confirm the pre-existing .gitkeep marker was left untouched.
    assert gitkeep_path.is_file()


def test_x509_ca_and_service_certificates_are_valid(tmp_path: Path) -> None:
    """Verify CA BasicConstraints/KeyUsage and each service cert signature, EKU, and SANs."""
    # Generate all TLS certificates in tmp_path.
    generate_all_secrets(tmp_path, force=False)

    # Parse the generated root CA certificate and verify its CA extensions.
    ca_cert = x509.load_pem_x509_certificate((tmp_path / "ca.crt").read_bytes())
    ca_bc = ca_cert.extensions.get_extension_for_class(x509.BasicConstraints)
    ca_ku = ca_cert.extensions.get_extension_for_class(x509.KeyUsage)
    ca_cn = ca_cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value

    # Confirm the CA certificate is marked as a CA with certificate signing enabled.
    assert ca_cn == "MESA-Root-CA"
    assert ca_bc.critical is True
    assert ca_bc.value.ca is True
    assert ca_ku.critical is True
    assert ca_ku.value.key_cert_sign is True

    # Validate every backend service certificate against the root CA.
    for svc in EXPECTED_SERVICES:
        svc_cert = x509.load_pem_x509_certificate(
            (tmp_path / f"{svc}.crt").read_bytes()
        )
        svc_key = serialization.load_pem_private_key(
            (tmp_path / f"{svc}.key").read_bytes(),
            password=None,
        )

        # Verify the service certificate signature was issued directly by the root CA.
        svc_cert.verify_directly_issued_by(ca_cert)

        # Verify the certificate public key matches the generated service private key.
        assert isinstance(svc_key, rsa.RSAPrivateKey)
        assert (
            svc_cert.public_key().public_numbers()
            == svc_key.public_key().public_numbers()
        )

        # Verify leaf BasicConstraints forbids acting as a CA.
        svc_bc = svc_cert.extensions.get_extension_for_class(x509.BasicConstraints)
        assert svc_bc.critical is True
        assert svc_bc.value.ca is False

        # Verify ExtendedKeyUsage authorizes TLS server authentication.
        svc_eku = svc_cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
        assert ExtendedKeyUsageOID.SERVER_AUTH in svc_eku.value

        # Verify SubjectAlternativeName covers the service DNS name, localhost, and 127.0.0.1.
        svc_san = svc_cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        )
        dns_names = set(svc_san.value.get_values_for_type(x509.DNSName))
        ip_addrs = set(svc_san.value.get_values_for_type(x509.IPAddress))
        assert {svc, "localhost"}.issubset(dns_names)
        assert ipaddress.IPv4Address("127.0.0.1") in ip_addrs


def test_jwt_rs256_sign_and_verify_round_trip(tmp_path: Path) -> None:
    """Verify jwt_private.pem signs RS256 tokens verifiable by jwt_public.pem."""
    # Generate the JWT RS256 keypair inside tmp_path.
    generate_all_secrets(tmp_path, force=False)
    private_pem = (tmp_path / "jwt_private.pem").read_text(encoding="utf-8")
    public_pem = (tmp_path / "jwt_public.pem").read_text(encoding="utf-8")

    # Build a sample authentication claim set and sign it using RS256.
    now = datetime.now(UTC)
    payload = {
        "sub": "user-1234",
        "jti": "jti-roundtrip-check",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    token = jwt.encode(payload, private_pem, algorithm="RS256")

    # Decode and verify the token using the generated public key.
    decoded = jwt.decode(token, public_pem, algorithms=["RS256"])
    assert decoded["sub"] == "user-1234"
    assert decoded["jti"] == "jti-roundtrip-check"

    # Confirm an unrelated RSA public key is rejected by signature verification.
    other_dir = tmp_path / "other"
    generate_all_secrets(other_dir, force=False)
    wrong_public_pem = (other_dir / "jwt_public.pem").read_text(encoding="utf-8")
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, wrong_public_pem, algorithms=["RS256"])


def test_backend_env_completeness_and_logger_load_settings(tmp_path: Path) -> None:
    """Verify backend.env keys, hex Mongo password matching URI, and logger load_settings."""
    # Generate secrets and parse backend.env into an environment dictionary.
    generate_all_secrets(tmp_path, force=False)
    env_map = _parse_env_file(tmp_path / "backend.env")

    # Check that every required environment key is present and non-empty.
    for key in REQUIRED_ENV_KEYS:
        assert key in env_map
        assert env_map[key] != ""
        assert not env_map[key].startswith(('"', "'"))
        assert not env_map[key].endswith(('"', "'"))

    # Verify MONGO_APP_PASSWORD is lowercase hex-only and matches the password inside MONGO_URI.
    mongo_password = env_map["MONGO_APP_PASSWORD"]
    assert re.fullmatch(r"[0-9a-f]+", mongo_password) is not None
    parsed_uri = urlparse(env_map["MONGO_URI"])
    assert parsed_uri.scheme == "mongodb"
    assert parsed_uri.username == env_map["MONGO_APP_USERNAME"]
    assert parsed_uri.password == mongo_password
    assert parsed_uri.path == f"/{env_map['MONGO_DB']}"

    # Augment parsed backend.env with generated certificate/key paths and test logger config.
    logger_env = {
        **env_map,
        "CA_CERT_PATH": str(tmp_path / "ca.crt"),
        "JWT_PUBLIC_KEY_PATH": str(tmp_path / "jwt_public.pem"),
    }
    settings = load_settings(logger_env)

    # Confirm Settings loaded the exact URI, database name, token, and file paths.
    assert settings.mongo_uri == env_map["MONGO_URI"]
    assert settings.mongo_db == env_map["MONGO_DB"]
    assert settings.internal_service_token == env_map["INTERNAL_SERVICE_TOKEN"]
    assert settings.ca_cert_path == tmp_path / "ca.crt"
    assert settings.jwt_public_key_path == tmp_path / "jwt_public.pem"


def test_idempotency_force_regeneration_and_missing_cert_recovery(
    tmp_path: Path,
) -> None:
    """Verify force=False preserves files, force=True rotates all, and missing cert recovers."""
    # Generate initial artifacts and snapshot all 17 files.
    artifacts = generate_all_secrets(tmp_path, force=False)
    filenames = sorted(artifacts.keys())
    initial_snapshot = _snapshot_files(tmp_path, filenames)

    # Re-run without --force and verify every single file remains byte-for-byte identical.
    generate_all_secrets(tmp_path, force=False)
    second_snapshot = _snapshot_files(tmp_path, filenames)
    assert second_snapshot == initial_snapshot

    # Delete one service certificate and re-run with force=False to test selective recovery.
    missing_cert = tmp_path / "duels.crt"
    missing_cert.unlink()
    assert not missing_cert.exists()
    generate_all_secrets(tmp_path, force=False)

    # Confirm the missing certificate was re-issued by the existing CA without rotating others.
    assert missing_cert.is_file()
    recovered_ca = x509.load_pem_x509_certificate((tmp_path / "ca.crt").read_bytes())
    recovered_cert = x509.load_pem_x509_certificate(missing_cert.read_bytes())
    recovered_cert.verify_directly_issued_by(recovered_ca)
    for name in filenames:
        if name != "duels.crt":
            assert (tmp_path / name).read_bytes() == initial_snapshot[name]

    # Re-run with force=True and verify all keys, certs, and backend.env rotate cleanly.
    generate_all_secrets(tmp_path, force=True)
    rotated_snapshot = _snapshot_files(tmp_path, filenames)
    for name in filenames:
        assert rotated_snapshot[name] != initial_snapshot[name]


def test_secret_file_permissions_and_appuser_readability(tmp_path: Path) -> None:
    """Verify host secrets are 0o600, public files 0o644, and container keys readable by 10001."""
    # Generate all secret artifacts in tmp_path.
    generate_all_secrets(tmp_path, force=False)

    # Host-only secrets must remain strictly owner-readable/writable (0o600).
    for host_secret in ("ca.key", "backend.env"):
        mode = stat.S_IMODE((tmp_path / host_secret).stat().st_mode)
        assert mode == 0o600

    # Public certificates and the JWT public key must be world-readable (0o644).
    public_files = [
        "ca.crt",
        "jwt_public.pem",
        *(f"{svc}.crt" for svc in EXPECTED_SERVICES),
    ]
    for pub_file in public_files:
        mode = stat.S_IMODE((tmp_path / pub_file).stat().st_mode)
        assert mode == 0o644

    # Container-mounted private keys must grant read access to UID 10001 via ACL or 0o644 fallback.
    container_keys = ["jwt_private.pem", *(f"{svc}.key" for svc in EXPECTED_SERVICES)]
    for key_file in container_keys:
        key_path = tmp_path / key_file
        mode = stat.S_IMODE(key_path.stat().st_mode)
        has_acl = _has_uid_read_acl(key_path, APPUSER_UID)
        is_fallback_readable = mode == 0o644
        assert has_acl or is_fallback_readable
        if has_acl:
            assert (mode & stat.S_IROTH) == 0
