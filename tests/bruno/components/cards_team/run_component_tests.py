#!/usr/bin/env python3
"""Automated isolated runner for Cards & Team Bruno component tests.

Spins up an isolated HTTPS instance of `cards_team` with ephemeral TLS
certificates, RSA-2048 JWT keys, and a fresh SQLite database, then executes
the full Bruno collection (01..36) automatically via `bru` or `npx @usebruno/cli`.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import ipaddress
import os
import secrets
import shutil
import signal
import ssl
import subprocess  # nosec B404
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

COLLECTION_DIR = Path(__file__).resolve().parent
REPO_ROOT = COLLECTION_DIR.parents[3]


def _generate_ephemeral_materials(work_dir: Path) -> dict[str, Path | str]:
    """Generate a temporary CA, TLS cert/key for localhost, RS256 JWT keys, and secrets."""
    now = datetime.datetime.now(datetime.UTC)

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MESA-Bruno-Test-CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )

    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "cards_team")])
        )
        .issuer_name(ca_cert.subject)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("cards_team"),
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    jwt_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwt_priv_pem = jwt_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    jwt_pub_pem = jwt_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    ca_path = work_dir / "ca.crt"
    cert_path = work_dir / "cards_team.crt"
    key_path = work_dir / "cards_team.key"
    jwt_pub_path = work_dir / "jwt_public.pem"

    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        srv_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    jwt_pub_path.write_bytes(jwt_pub_pem)

    user_id = str(uuid.uuid4())
    access_token = jwt.encode(
        {
            "sub": user_id,
            "username": "enrico_bruno",
            "token_type": "access",
            "jti": str(uuid.uuid4()),
            "iat": int(now.timestamp()),
            "exp": int((now + datetime.timedelta(hours=2)).timestamp()),
        },
        jwt_priv_pem,
        algorithm="RS256",
    )

    return {
        "ca_path": ca_path,
        "cert_path": cert_path,
        "key_path": key_path,
        "jwt_pub_path": jwt_pub_path,
        "db_master_key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(
            "ascii"
        ),
        "internal_token": secrets.token_urlsafe(32),
        "user_id": user_id,
        "access_token": access_token,
        "duel_id": str(uuid.uuid4()),
    }


def _wait_for_health(base_url: str, ca_path: Path, proc: subprocess.Popen[str]) -> None:
    """Wait until HTTPS /health returns 200 OK or fail with server stderr."""
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
    health_url = f"{base_url}/health"
    for _ in range(60):
        if proc.poll() is not None:
            stderr_out = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(
                f"cards_team exited early (code {proc.returncode}):\n{stderr_out}"
            )
        try:
            with urllib.request.urlopen(health_url, context=ssl_ctx, timeout=2) as resp:  # nosec B310
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {health_url} to become healthy.")


def _resolve_bruno_command() -> list[str]:
    """Locate `bru` CLI or fall back to `npx --yes @usebruno/cli`."""
    bru_bin = shutil.which("bru")
    if bru_bin:
        return [bru_bin]
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "--yes", "@usebruno/cli"]
    raise RuntimeError(
        "Neither 'bru' nor 'npx' was found on PATH. Install Bruno CLI (`npm i -g @usebruno/cli`) "
        "or use `--keep-alive` to run the collection from the Bruno desktop GUI."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Start an isolated HTTPS cards_team instance and run its Bruno component suite."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8003,
        help="Local HTTPS port to bind (default: 8003).",
    )
    parser.add_argument(
        "--keep-alive",
        action="store_true",
        help="Keep the HTTPS server running and print Bruno env variables for GUI execution.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write Bruno JSON test results.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_url = f"https://localhost:{args.port}"

    with tempfile.TemporaryDirectory(prefix="mesa_cards_team_bruno_") as tmp_dir:
        work_dir = Path(tmp_dir)
        materials = _generate_ephemeral_materials(work_dir)

        server_env = dict(os.environ)
        server_env.update(
            {
                "PORT": str(args.port),
                "SQLITE_PATH": str(work_dir / "cards_team.db"),
                "CATALOG_PATH": str(REPO_ROOT / "cards" / "catalog.json"),
                "CARDS_IMG_DIR": str(REPO_ROOT / "cards" / "img"),
                "AVATARS_DIR": str(work_dir / "avatars"),
                "CA_CERT_PATH": str(materials["ca_path"]),
                "JWT_PUBLIC_KEY_PATH": str(materials["jwt_pub_path"]),
                "DB_MASTER_KEY": str(materials["db_master_key"]),
                "INTERNAL_SERVICE_TOKEN": str(materials["internal_token"]),
            }
        )

        uvicorn_cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
            "--ssl-certfile",
            str(materials["cert_path"]),
            "--ssl-keyfile",
            str(materials["key_path"]),
        ]

        print(f"[cards_team] Starting isolated HTTPS server on {base_url}...")
        proc = subprocess.Popen(  # nosec B603
            uvicorn_cmd,
            cwd=str(REPO_ROOT / "src" / "backend" / "cards_team"),
            env=server_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            _wait_for_health(base_url, Path(materials["ca_path"]), proc)
            print(f"[cards_team] Server healthy on {base_url}")

            if args.keep_alive:
                print("\n--- Bruno GUI Environment (`local`) ---")
                print(f"base_url       : {base_url}")
                print(f"user_id        : {materials['user_id']}")
                print(f"access_token   : {materials['access_token']}")
                print(f"internal_token : {materials['internal_token']}")
                print(f"duel_id        : {materials['duel_id']}")
                print(f"ca_cert_path   : {materials['ca_path']}")
                print("---------------------------------------")
                print(
                    "Press Ctrl+C to stop the isolated server and clean up temporary data."
                )
                try:
                    signal.pause()
                except KeyboardInterrupt:
                    print("\n[cards_team] Stopping server...")
                return 0

            bru_cmd = [
                *_resolve_bruno_command(),
                "run",
                "--env",
                "local",
                "--cacert",
                str(materials["ca_path"]),
                "--env-var",
                f"base_url={base_url}",
                "--env-var",
                f"user_id={materials['user_id']}",
                "--env-var",
                f"access_token={materials['access_token']}",
                "--env-var",
                f"internal_token={materials['internal_token']}",
                "--env-var",
                f"duel_id={materials['duel_id']}",
            ]
            if args.output is not None:
                bru_cmd.extend(
                    ["--output", str(args.output.resolve()), "--format", "json"]
                )

            bru_env = dict(os.environ)
            bru_env["NODE_EXTRA_CA_CERTS"] = str(materials["ca_path"])

            print(f"[cards_team] Running Bruno component suite in {COLLECTION_DIR}...")
            result = subprocess.run(  # nosec B603
                bru_cmd,
                cwd=str(COLLECTION_DIR),
                env=bru_env,
                check=False,
            )
            return result.returncode
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


if __name__ == "__main__":
    sys.exit(main())
