"""Generate TLS certs, JWT RS256 keys, and backend.env secrets for local setup."""

import argparse
import base64
import datetime
import ipaddress
import os
import secrets
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

SERVICES: tuple[str, ...] = (
    "gateway",
    "registration",
    "login",
    "cards_team",
    "duels",
    "logger",
)
APPUSER_UID: int = 10001
CA_COMMON_NAME: str = "MESA-Root-CA"
CA_VALIDITY_DAYS: int = 3650
SERVICE_VALIDITY_DAYS: int = 30
RSA_KEY_SIZE: int = 2048
RSA_PUBLIC_EXPONENT: int = 65537
PERM_PUBLIC: int = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
PERM_PRIVATE: int = stat.S_IRUSR | stat.S_IWUSR


def generate_rsa_private_key() -> rsa.RSAPrivateKey:
    """Create a 2048-bit RSA private key."""
    return rsa.generate_private_key(
        public_exponent=RSA_PUBLIC_EXPONENT,
        key_size=RSA_KEY_SIZE,
    )


def serialize_private_key_pem(private_key: rsa.RSAPrivateKey) -> bytes:
    """Export an RSA private key as unencrypted PKCS8 PEM."""
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def serialize_public_key_pem(public_key: rsa.RSAPublicKey) -> bytes:
    """Export an RSA public key as PEM."""
    return public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def load_private_key_pem(path: Path) -> rsa.RSAPrivateKey:
    """Load an RSA private key from a PEM file."""
    raw_bytes = path.read_bytes()
    loaded_key = serialization.load_pem_private_key(raw_bytes, password=None)
    if not isinstance(loaded_key, rsa.RSAPrivateKey):
        raise TypeError(
            f"Expected RSA private key in {path}, got {type(loaded_key).__name__}."
        )
    return loaded_key


def load_certificate_pem(path: Path) -> x509.Certificate:
    """Load an X.509 certificate from a PEM file."""
    raw_bytes = path.read_bytes()
    return x509.load_pem_x509_certificate(raw_bytes)


def build_ca_certificate(ca_key: rsa.RSAPrivateKey) -> x509.Certificate:
    """Build a self-signed root CA certificate."""
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME)])
    now = datetime.datetime.now(datetime.UTC)
    ca_public_key = ca_key.public_key()

    builder = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=CA_VALIDITY_DAYS))
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_public_key),
            critical=False,
        )
    )

    return builder.sign(private_key=ca_key, algorithm=hashes.SHA256())


def build_service_certificate(
    service_name: str,
    service_key: rsa.RSAPrivateKey,
    ca_cert: x509.Certificate,
    ca_key: rsa.RSAPrivateKey,
) -> x509.Certificate:
    """Build a TLS server cert for one service, signed by the root CA."""
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, service_name)])
    now = datetime.datetime.now(datetime.UTC)
    service_public_key = service_key.public_key()
    ca_public_key = ca_key.public_key()

    # Valid for both Docker Compose DNS names and local testing.
    san_extension = x509.SubjectAlternativeName(
        [
            x509.DNSName(service_name),
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ]
    )

    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(service_public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=SERVICE_VALIDITY_DAYS))
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(san_extension, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_public_key),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(service_public_key),
            critical=False,
        )
    )

    return builder.sign(private_key=ca_key, algorithm=hashes.SHA256())


def build_backend_env_content() -> str:
    """Create random tokens, keys, and Mongo credentials for backend.env."""
    internal_service_token = secrets.token_urlsafe(32)
    password_pepper = secrets.token_urlsafe(32)
    db_master_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    mongo_root_username = "mongo_admin"
    mongo_root_password = secrets.token_hex(24)
    mongo_app_username = "logger_user"
    mongo_app_password = secrets.token_hex(24)
    mongo_db = "mesa_logs"
    mongo_uri = (
        f"mongodb://{mongo_app_username}:{mongo_app_password}"
        f"@logger-mongo:27017/{mongo_db}?authSource={mongo_db}"
    )

    lines = [
        f"INTERNAL_SERVICE_TOKEN={internal_service_token}",
        f"PASSWORD_PEPPER={password_pepper}",
        f"DB_MASTER_KEY={db_master_key}",
        f"MONGO_INITDB_ROOT_USERNAME={mongo_root_username}",
        f"MONGO_INITDB_ROOT_PASSWORD={mongo_root_password}",
        f"MONGO_APP_USERNAME={mongo_app_username}",
        f"MONGO_APP_PASSWORD={mongo_app_password}",
        f"MONGO_DB={mongo_db}",
        f"MONGO_URI={mongo_uri}",
    ]
    return "\n".join(lines) + "\n"


def apply_file_permissions(path: Path, role: str) -> None:
    """Set file permissions so non-root containers (UID 10001) can read mounted keys."""
    match role:
        case "public":
            os.chmod(path, PERM_PUBLIC)
        case "host_private":
            os.chmod(path, PERM_PRIVATE)
        case "container_private":
            # Restrict file to owner first, then grant read-only ACL to UID 10001.
            os.chmod(path, PERM_PRIVATE)
            setfacl_path = shutil.which("setfacl")
            match setfacl_path:
                case str() as executable:
                    result = subprocess.run(
                        [executable, "-m", f"u:{APPUSER_UID}:r", str(path)],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode != 0:
                        os.chmod(path, PERM_PUBLIC)
                        print(
                            f"WARNING: setfacl failed for {path} (exit {result.returncode}); "
                            "falling back to 0o644 so UID 10001 can read it."
                        )
                case None:
                    os.chmod(path, PERM_PUBLIC)
                    print(
                        f"WARNING: setfacl not found on PATH; setting {path} to 0o644 "
                        "so UID 10001 containers can read it."
                    )
        case _:
            raise ValueError(f"Unsupported permission role: {role!r}.")


def ensure_ca_artifacts(
    output_dir: Path, *, force: bool
) -> tuple[rsa.RSAPrivateKey, x509.Certificate, bool]:
    """Load existing CA files or generate new ones if missing/forced."""
    ca_key_path = output_dir / "ca.key"
    ca_crt_path = output_dir / "ca.crt"

    match (force, ca_key_path.is_file(), ca_crt_path.is_file()):
        case (False, True, True):
            ca_key = load_private_key_pem(ca_key_path)
            ca_cert = load_certificate_pem(ca_crt_path)
            apply_file_permissions(ca_key_path, "host_private")
            apply_file_permissions(ca_crt_path, "public")
            return ca_key, ca_cert, False
        case _:
            ca_key = generate_rsa_private_key()
            ca_cert = build_ca_certificate(ca_key)
            ca_key_path.write_bytes(serialize_private_key_pem(ca_key))
            ca_crt_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
            apply_file_permissions(ca_key_path, "host_private")
            apply_file_permissions(ca_crt_path, "public")
            return ca_key, ca_cert, True


def ensure_service_artifacts(
    output_dir: Path,
    service_name: str,
    ca_cert: x509.Certificate,
    ca_key: rsa.RSAPrivateKey,
    *,
    force_regen: bool,
) -> tuple[Path, Path]:
    """Ensure a service's TLS key and signed certificate exist."""
    key_path = output_dir / f"{service_name}.key"
    cert_path = output_dir / f"{service_name}.crt"

    match (force_regen, key_path.is_file(), cert_path.is_file()):
        case (False, True, True):
            apply_file_permissions(key_path, "container_private")
            apply_file_permissions(cert_path, "public")
        case (False, True, False):
            # Reuse existing private key and re-sign only the missing cert.
            service_key = load_private_key_pem(key_path)
            service_cert = build_service_certificate(
                service_name, service_key, ca_cert, ca_key
            )
            cert_path.write_bytes(service_cert.public_bytes(serialization.Encoding.PEM))
            apply_file_permissions(key_path, "container_private")
            apply_file_permissions(cert_path, "public")
        case _:
            service_key = generate_rsa_private_key()
            service_cert = build_service_certificate(
                service_name, service_key, ca_cert, ca_key
            )
            key_path.write_bytes(serialize_private_key_pem(service_key))
            cert_path.write_bytes(service_cert.public_bytes(serialization.Encoding.PEM))
            apply_file_permissions(key_path, "container_private")
            apply_file_permissions(cert_path, "public")

    return key_path, cert_path


def ensure_jwt_keypair(output_dir: Path, *, force: bool) -> tuple[Path, Path]:
    """Ensure the RS256 JWT private and public keys exist and match."""
    priv_path = output_dir / "jwt_private.pem"
    pub_path = output_dir / "jwt_public.pem"

    match (force, priv_path.is_file(), pub_path.is_file()):
        case (False, True, True):
            apply_file_permissions(priv_path, "container_private")
            apply_file_permissions(pub_path, "public")
        case (False, True, False):
            # Derive the public key from the existing private key.
            priv_key = load_private_key_pem(priv_path)
            pub_path.write_bytes(serialize_public_key_pem(priv_key.public_key()))
            apply_file_permissions(priv_path, "container_private")
            apply_file_permissions(pub_path, "public")
        case _:
            priv_key = generate_rsa_private_key()
            priv_path.write_bytes(serialize_private_key_pem(priv_key))
            pub_path.write_bytes(serialize_public_key_pem(priv_key.public_key()))
            apply_file_permissions(priv_path, "container_private")
            apply_file_permissions(pub_path, "public")

    return priv_path, pub_path


def ensure_backend_env(output_dir: Path, *, force: bool) -> Path:
    """Create backend.env if missing or forced."""
    env_path = output_dir / "backend.env"

    match (force, env_path.is_file()):
        case (False, True):
            apply_file_permissions(env_path, "host_private")
        case _:
            env_path.write_text(build_backend_env_content(), encoding="utf-8")
            apply_file_permissions(env_path, "host_private")

    return env_path


def generate_all_secrets(output_dir: Path, *, force: bool = False) -> dict[str, Path]:
    """Generate or reuse all certs, JWT keys, and backend.env in output_dir."""
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, Path] = {}

    # If the CA is regenerated, all service certs must be re-signed too.
    ca_key, ca_cert, ca_regenerated = ensure_ca_artifacts(target_dir, force=force)
    artifacts["ca.key"] = target_dir / "ca.key"
    artifacts["ca.crt"] = target_dir / "ca.crt"

    service_regen = force or ca_regenerated
    for service_name in SERVICES:
        key_path, cert_path = ensure_service_artifacts(
            target_dir,
            service_name,
            ca_cert,
            ca_key,
            force_regen=service_regen,
        )
        artifacts[f"{service_name}.key"] = key_path
        artifacts[f"{service_name}.crt"] = cert_path

    jwt_priv_path, jwt_pub_path = ensure_jwt_keypair(target_dir, force=force)
    artifacts["jwt_private.pem"] = jwt_priv_path
    artifacts["jwt_public.pem"] = jwt_pub_path

    env_path = ensure_backend_env(target_dir, force=force)
    artifacts["backend.env"] = env_path

    return artifacts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Generate TLS certificates, JWT RS256 keys, and backend.env secrets."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("secrets"),
        help="Target directory for generated secrets (default: secrets).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Regenerate all certificates, keys, and backend.env even if they already exist.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = parse_args(argv)
    artifacts = generate_all_secrets(args.output_dir, force=args.force)

    mode_label = "regenerated" if args.force else "ensured"
    print(
        f"Successfully {mode_label} {len(artifacts)} secret artifacts in {args.output_dir}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
