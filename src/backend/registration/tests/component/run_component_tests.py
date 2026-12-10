#!/usr/bin/env python3
"""Automated isolated runner for Registration Bruno component tests.

Spins up an isolated HTTPS instance of `registration` with ephemeral TLS
certificates, random pepper/internal token, and a fresh SQLite database (backed
either by in-memory FakeAsyncRedis by default or a real `--redis-url`), then
runs all 16 Bruno requests via `bru` or `npx @usebruno/cli`.
"""

from __future__ import annotations

import argparse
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
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

COLLECTION_DIR = Path(__file__).resolve().parent
REPO_ROOT = COLLECTION_DIR.parents[4]


def create_isolated_asgi_app():
    """Uvicorn --factory entrypoint using in-memory FakeAsyncRedis for pure isolation."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from src.backend.registration.app.config import load_settings
    from src.backend.registration.app.main import create_app
    from src.backend.registration.tests.unit.conftest import FakeAsyncRedis

    settings = load_settings(require_tls_files=False)
    return create_app(settings=settings, redis_client=FakeAsyncRedis())  # type: ignore[arg-type]


def _generate_ephemeral_materials(work_dir: Path) -> dict[str, Path | str]:
    """Generate a temporary CA, TLS cert/key for registration+localhost, and secrets."""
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
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "registration")])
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
                    x509.DNSName("registration"),
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = work_dir / "ca.crt"
    cert_path = work_dir / "registration.crt"
    key_path = work_dir / "registration.key"

    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        srv_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )

    return {
        "ca_path": ca_path,
        "cert_path": cert_path,
        "key_path": key_path,
        "password_pepper": secrets.token_urlsafe(32),
        "internal_token": secrets.token_urlsafe(32),
    }


def _wait_for_health(base_url: str, ca_path: Path, proc: subprocess.Popen[str]) -> None:
    """Wait until HTTPS /health returns 200 OK or fail with server stderr."""
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
    health_url = f"{base_url}/health"
    for _ in range(60):
        if proc.poll() is not None:
            stderr_out = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(
                f"registration exited early (code {proc.returncode}):\n{stderr_out}"
            )
        try:
            with urllib.request.urlopen(health_url, context=ssl_ctx, timeout=2) as resp:  # nosec B310
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {health_url} to become healthy.")


def _resolve_bruno_command() -> tuple[list[str], str | None]:
    """Locate `bru` (including nvm Node 22 installations) or fall back to `npx`."""
    bru_bin = shutil.which("bru")
    if bru_bin:
        return [bru_bin], str(Path(bru_bin).parent)

    nvm_root = Path.home() / ".nvm" / "versions" / "node"
    if nvm_root.is_dir():
        for node_dir in sorted(nvm_root.iterdir(), reverse=True):
            candidate = node_dir / "bin" / "bru"
            if candidate.is_file():
                return [str(candidate)], str(candidate.parent)

    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "--yes", "@usebruno/cli"], str(Path(npx_bin).parent)

    raise RuntimeError(
        "Neither 'bru' nor 'npx' was found on PATH. Install Bruno CLI (`npm i -g @usebruno/cli`) "
        "or use `--keep-alive` to run the collection from the Bruno desktop GUI."
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Start an isolated HTTPS registration instance and run its Bruno component suite."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8001,
        help="Local HTTPS port to bind (default: 8001).",
    )
    parser.add_argument(
        "--redis-url",
        type=str,
        default=None,
        help="Optional real Redis URL (default: isolated in-memory FakeAsyncRedis).",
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

    with tempfile.TemporaryDirectory(prefix="mesa_registration_bruno_") as tmp_dir:
        work_dir = Path(tmp_dir)
        materials = _generate_ephemeral_materials(work_dir)

        server_env = dict(os.environ)
        server_env.update(
            {
                "PORT": str(args.port),
                "SQLITE_PATH": str(work_dir / "registration.db"),
                "REDIS_URL": args.redis_url or "redis://127.0.0.1:6379/0",
                "PASSWORD_PEPPER": str(materials["password_pepper"]),
                "INTERNAL_SERVICE_TOKEN": str(materials["internal_token"]),
                "CA_CERT_PATH": str(materials["ca_path"]),
                "TLS_CERT_PATH": str(materials["cert_path"]),
                "TLS_KEY_PATH": str(materials["key_path"]),
                "REQUIRE_TLS_FILES": "true" if args.redis_url else "false",
            }
        )

        if args.redis_url:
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
            server_cwd = REPO_ROOT / "src" / "backend" / "registration"
        else:
            uvicorn_cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                "src.backend.registration.tests.component.run_component_tests:create_isolated_asgi_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--ssl-certfile",
                str(materials["cert_path"]),
                "--ssl-keyfile",
                str(materials["key_path"]),
            ]
            server_cwd = REPO_ROOT

        mode_desc = (
            f"Redis={args.redis_url}" if args.redis_url else "in-memory Redis stub"
        )
        print(
            f"[registration] Starting isolated HTTPS server on {base_url} ({mode_desc})..."
        )
        proc = subprocess.Popen(  # nosec B603
            uvicorn_cmd,
            cwd=str(server_cwd),
            env=server_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            _wait_for_health(base_url, Path(materials["ca_path"]), proc)
            print(f"[registration] Server healthy on {base_url}")

            if args.keep_alive:
                print("\n--- Bruno GUI Environment (`local`) ---")
                print(f"base_url       : {base_url}")
                print(f"internal_token : {materials['internal_token']}")
                print(f"ca_cert_path   : {materials['ca_path']}")
                print("---------------------------------------")
                print(
                    "Press Ctrl+C to stop the isolated server and clean up temporary data."
                )
                try:
                    signal.pause()
                except KeyboardInterrupt:
                    print("\n[registration] Stopping server...")
                return 0

            base_cmd, bin_dir = _resolve_bruno_command()
            bru_cmd = [
                *base_cmd,
                "run",
                "--env",
                "local",
                "--cacert",
                str(materials["ca_path"]),
                "--env-var",
                f"base_url={base_url}",
                "--env-var",
                f"internal_token={materials['internal_token']}",
            ]
            if args.output is not None:
                bru_cmd.extend(
                    ["--output", str(args.output.resolve()), "--format", "json"]
                )

            bru_env = dict(os.environ)
            bru_env["NODE_EXTRA_CA_CERTS"] = str(materials["ca_path"])
            if bin_dir:
                bru_env["PATH"] = f"{bin_dir}:{bru_env.get('PATH', '')}"

            print(
                f"[registration] Running Bruno component suite in {COLLECTION_DIR}..."
            )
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
