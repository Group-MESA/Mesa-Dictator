"""Generate TLS certificates, JWT RS256 keys, and backend environment secrets.

This script provisions all cryptographic material required by the Monster Tamers
backend stack inside a target output directory (default: ``secrets/``):
- Root CA private key and self-signed X.509 v3 certificate (``ca.key``, ``ca.crt``)
- Per-service RSA 2048 keys and CA-signed server certificates for all 6 services
- JWT RS256 keypair (``jwt_private.pem``, ``jwt_public.pem``)
- Shared backend environment secrets (``backend.env``)

Existing files are preserved unless ``--force`` is set or required artifacts
are missing.
"""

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
    """Generate a new 2048-bit RSA private key."""
    # Use the standard public exponent 65537 and 2048-bit modulus size.
    return rsa.generate_private_key(
        public_exponent=RSA_PUBLIC_EXPONENT,
        key_size=RSA_KEY_SIZE,
    )


def serialize_private_key_pem(private_key: rsa.RSAPrivateKey) -> bytes:
    """Serialize an RSA private key into unencrypted PKCS8 PEM bytes."""
    # Encode as unencrypted PKCS8 PEM so services and tests can load it directly.
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def serialize_public_key_pem(public_key: rsa.RSAPublicKey) -> bytes:
    """Serialize an RSA public key into SubjectPublicKeyInfo PEM bytes."""
    # Encode as SubjectPublicKeyInfo PEM for JWT RS256 verification.
    return public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def load_private_key_pem(path: Path) -> rsa.RSAPrivateKey:
    """Load an existing unencrypted RSA private key from a PEM file."""
    # Read the PEM bytes from disk and parse without a passphrase.
    raw_bytes = path.read_bytes()
    loaded_key = serialization.load_pem_private_key(raw_bytes, password=None)
    # Ensure the loaded key is actually an RSA private key.
    if not isinstance(loaded_key, rsa.RSAPrivateKey):
        raise TypeError(
            f"Expected RSA private key in {path}, got {type(loaded_key).__name__}."
        )
    return loaded_key


def load_certificate_pem(path: Path) -> x509.Certificate:
    """Load an existing X.509 certificate from a PEM file."""
    # Read the PEM bytes from disk and decode the X.509 certificate object.
    raw_bytes = path.read_bytes()
    return x509.load_pem_x509_certificate(raw_bytes)


def build_ca_certificate(ca_key: rsa.RSAPrivateKey) -> x509.Certificate:
    """Create a self-signed X.509 v3 root CA certificate valid for 3650 days."""
    # Build identical subject and issuer names for the self-signed root CA.
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CA_COMMON_NAME)])
    now = datetime.datetime.now(datetime.UTC)
    ca_public_key = ca_key.public_key()

    # Configure CA constraints, key usage, and subject key identifier extensions.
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

    # Sign the CA certificate with its own private key using SHA-256.
    return builder.sign(private_key=ca_key, algorithm=hashes.SHA256())


def build_service_certificate(
    service_name: str,
    service_key: rsa.RSAPrivateKey,
    ca_cert: x509.Certificate,
    ca_key: rsa.RSAPrivateKey,
) -> x509.Certificate:
    """Create a CA-signed X.509 v3 TLS server certificate for one service."""
    # Set the CommonName to the Compose service name and capture current UTC time.
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, service_name)])
    now = datetime.datetime.now(datetime.UTC)
    service_public_key = service_key.public_key()
    ca_public_key = ca_key.public_key()

    # Define SAN entries covering the Docker service name, localhost, and 127.0.0.1.
    san_extension = x509.SubjectAlternativeName(
        [
            x509.DNSName(service_name),
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ]
    )

    # Build the leaf server certificate with standard TLS ServerAuth extensions.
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

    # Sign the leaf certificate using the project root CA private key.
    return builder.sign(private_key=ca_key, algorithm=hashes.SHA256())


def build_backend_env_content() -> str:
    """Generate fresh random backend secrets formatted as unquoted KEY=VALUE lines."""
    # Generate cryptographically random tokens, encryption key, and hex passwords.
    internal_service_token = secrets.token_urlsafe(32)
    password_pepper = secrets.token_urlsafe(32)
    db_master_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    mongo_root_username = "mongo_admin"
    mongo_root_password = secrets.token_hex(24)
    mongo_app_username = "logger_user"
    mongo_app_password = secrets.token_hex(24)
    mongo_db = "mesa_logs"
    # Build the MongoDB connection URI using the hex-safe application password.
    mongo_uri = (
        f"mongodb://{mongo_app_username}:{mongo_app_password}"
        f"@logger-mongo:27017/{mongo_db}?authSource={mongo_db}"
    )

    # Assemble plain KEY=VALUE lines without quotes or blank values.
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
    """Apply host and container UID 10001 permissions based on the secret role."""
    # Dispatch permission rules cleanly by secret sensitivity category.
    match role:
        case "public":
            # Public certificates and JWT public keys are world-readable (0o644).
            os.chmod(path, PERM_PUBLIC)
        case "host_private":
            # Host-only secrets (CA private key and backend.env) are owner-only (0o600).
            os.chmod(path, PERM_PRIVATE)
        case "container_private":
            # Restrict owner/group/other first, then grant UID 10001 read ACL if possible.
            os.chmod(path, PERM_PRIVATE)
            setfacl_path = shutil.which("setfacl")
            match setfacl_path:
                case str() as executable:
                    # Invoke the resolved setfacl binary directly without shell interpolation.
                    result = subprocess.run(
                        [executable, "-m", f"u:{APPUSER_UID}:r", str(path)],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode != 0:
                        # Fall back to 0o644 so containers running as UID 10001 can read the key.
                        os.chmod(path, PERM_PUBLIC)
                        print(
                            f"WARNING: setfacl failed for {path} (exit {result.returncode}); "
                            "falling back to 0o644 so UID 10001 can read it."
                        )
                case None:
                    # Fall back to 0o644 when setfacl is missing from PATH.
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
    """Ensure ca.key and ca.crt exist, returning the CA key, cert, and regeneration flag."""
    ca_key_path = output_dir / "ca.key"
    ca_crt_path = output_dir / "ca.crt"

    # Load the existing CA only when force is False and both CA files exist.
    match (force, ca_key_path.is_file(), ca_crt_path.is_file()):
        case (False, True, True):
            # Reuse existing CA materials and verify file permissions remain strict.
            ca_key = load_private_key_pem(ca_key_path)
            ca_cert = load_certificate_pem(ca_crt_path)
            apply_file_permissions(ca_key_path, "host_private")
            apply_file_permissions(ca_crt_path, "public")
            return ca_key, ca_cert, False
        case _:
            # Generate a brand new CA keypair and self-signed certificate.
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
    """Ensure a service's private key and CA-signed certificate exist."""
    key_path = output_dir / f"{service_name}.key"
    cert_path = output_dir / f"{service_name}.crt"

    # Decide whether to preserve existing artifacts, re-sign a missing cert, or regenerate both.
    match (force_regen, key_path.is_file(), cert_path.is_file()):
        case (False, True, True):
            # Keep both existing files intact and enforce expected permissions.
            apply_file_permissions(key_path, "container_private")
            apply_file_permissions(cert_path, "public")
        case (False, True, False):
            # Keep the existing private key and issue a fresh certificate signed by the CA.
            service_key = load_private_key_pem(key_path)
            service_cert = build_service_certificate(
                service_name, service_key, ca_cert, ca_key
            )
            cert_path.write_bytes(service_cert.public_bytes(serialization.Encoding.PEM))
            apply_file_permissions(key_path, "container_private")
            apply_file_permissions(cert_path, "public")
        case _:
            # Generate a new private key and signed server certificate for the service.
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
    """Ensure the RS256 JWT private and public PEM files exist and match."""
    priv_path = output_dir / "jwt_private.pem"
    pub_path = output_dir / "jwt_public.pem"

    # Preserve existing keys when present unless force is True or private key is missing.
    match (force, priv_path.is_file(), pub_path.is_file()):
        case (False, True, True):
            # Keep both existing JWT keys intact and verify permissions.
            apply_file_permissions(priv_path, "container_private")
            apply_file_permissions(pub_path, "public")
        case (False, True, False):
            # Derive the missing public key from the existing private key so they stay paired.
            priv_key = load_private_key_pem(priv_path)
            pub_path.write_bytes(serialize_public_key_pem(priv_key.public_key()))
            apply_file_permissions(priv_path, "container_private")
            apply_file_permissions(pub_path, "public")
        case _:
            # Generate a fresh RS256 private/public keypair and write both PEM files.
            priv_key = generate_rsa_private_key()
            priv_path.write_bytes(serialize_private_key_pem(priv_key))
            pub_path.write_bytes(serialize_public_key_pem(priv_key.public_key()))
            apply_file_permissions(priv_path, "container_private")
            apply_file_permissions(pub_path, "public")

    return priv_path, pub_path


def ensure_backend_env(output_dir: Path, *, force: bool) -> Path:
    """Ensure backend.env exists with generated runtime secrets."""
    env_path = output_dir / "backend.env"

    # Keep existing backend.env untouched unless force is True or the file is missing.
    match (force, env_path.is_file()):
        case (False, True):
            # Preserve existing secrets and ensure host-only permissions.
            apply_file_permissions(env_path, "host_private")
        case _:
            # Write newly generated KEY=VALUE secrets and lock down permissions to 0o600.
            env_path.write_text(build_backend_env_content(), encoding="utf-8")
            apply_file_permissions(env_path, "host_private")

    return env_path


def generate_all_secrets(output_dir: Path, *, force: bool = False) -> dict[str, Path]:
    """Generate or verify all TLS certificates, JWT keys, and backend.env in output_dir."""
    # Normalize the output path and create the directory while leaving .gitkeep untouched.
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    # Track every generated or verified artifact path by its filename.
    artifacts: dict[str, Path] = {}

    # Provision the root CA first; regenerating the CA requires regenerating service certs.
    ca_key, ca_cert, ca_regenerated = ensure_ca_artifacts(target_dir, force=force)
    artifacts["ca.key"] = target_dir / "ca.key"
    artifacts["ca.crt"] = target_dir / "ca.crt"

    # Provision per-service TLS keypairs and CA-signed certificates for all 6 backend services.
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

    # Provision the RS256 JWT signing and verification keys.
    jwt_priv_path, jwt_pub_path = ensure_jwt_keypair(target_dir, force=force)
    artifacts["jwt_private.pem"] = jwt_priv_path
    artifacts["jwt_public.pem"] = jwt_pub_path

    # Provision shared backend environment secrets.
    env_path = ensure_backend_env(target_dir, force=force)
    artifacts["backend.env"] = env_path

    return artifacts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line options for the secret generator."""
    # Configure CLI flags for output directory selection and forced regeneration.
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
    """Run the secret generation CLI entrypoint and return an exit code."""
    # Parse command-line arguments and generate all required secrets.
    args = parse_args(argv)
    artifacts = generate_all_secrets(args.output_dir, force=args.force)

    # Print a concise summary without leaking any secret values.
    mode_label = "regenerated" if args.force else "ensured"
    print(
        f"Successfully {mode_label} {len(artifacts)} secret artifacts in {args.output_dir}."
    )
    return 0


if __name__ == "__main__":
    # Exit with the status code returned by main().
    sys.exit(main())
