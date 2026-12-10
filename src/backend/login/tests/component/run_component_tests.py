#!/usr/bin/env python3
"""Automated isolated runner for Login Bruno component tests.

Spins up:
1. An isolated HTTPS stub of `registration` (`stub_registration.py`) serving
   `/health`, `/internal/bloom-filter`, and `/internal/verify-credentials`.
2. An isolated HTTPS instance of `login` with ephemeral CA/TLS certificates,
   ephemeral RS256 JWT keypair, and either in-memory `FakeAsyncRedis` (default)
   or a real `--redis-url`.

Then runs all 20 Bruno component requests via `bru` or `npx @usebruno/cli`.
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
    from src.backend.login.app.config import load_settings
    from src.backend.login.app.main import create_app
    from src.backend.login.tests.unit.conftest import FakeAsyncRedis

    settings = load_settings()
    return create_app(settings=settings, redis_client=FakeAsyncRedis())  # type: ignore[arg-type]


def _write_server_cert(
    *,
    ca_key: rsa.RSAPrivateKey,
    ca_subject: x509.Name,
    common_name: str,
    cert_path: Path,
    key_path: Path,
    now: datetime.datetime,
) -> None:
    """Issue a CA-signed server certificate with localhost/127.0.0.1 SANs."""
    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
        .issuer_name(ca_subject)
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
                    x509.DNSName(common_name),
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        srv_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )


def _generate_ephemeral_materials(work_dir: Path) -> dict[str, Path | str]:
    """Generate ephemeral CA, TLS certs (registration + login), RS256 keys, and token."""
    now = datetime.datetime.now(datetime.UTC)

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "MESA-Bruno-Login-CA")]
    )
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
    ca_path = work_dir / "ca.crt"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))

    reg_cert_path = work_dir / "registration.crt"
    reg_key_path = work_dir / "registration.key"
    _write_server_cert(
        ca_key=ca_key,
        ca_subject=ca_cert.subject,
        common_name="registration",
        cert_path=reg_cert_path,
        key_path=reg_key_path,
        now=now,
    )

    login_cert_path = work_dir / "login.crt"
    login_key_path = work_dir / "login.key"
    _write_server_cert(
        ca_key=ca_key,
        ca_subject=ca_cert.subject,
        common_name="login",
        cert_path=login_cert_path,
        key_path=login_key_path,
        now=now,
    )

    jwt_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwt_priv_path = work_dir / "jwt_private.pem"
    jwt_pub_path = work_dir / "jwt_public.pem"
    jwt_priv_path.write_bytes(
        jwt_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    jwt_pub_path.write_bytes(
        jwt_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )

    return {
        "ca_path": ca_path,
        "reg_cert_path": reg_cert_path,
        "reg_key_path": reg_key_path,
        "login_cert_path": login_cert_path,
        "login_key_path": login_key_path,
        "jwt_priv_path": jwt_priv_path,
        "jwt_pub_path": jwt_pub_path,
        "internal_token": secrets.token_urlsafe(32),
    }


def _wait_for_health(
    name: str, base_url: str, ca_path: Path, proc: subprocess.Popen[str]
) -> None:
    """Wait until HTTPS /health returns 200 OK or fail with server stderr."""
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
    health_url = f"{base_url}/health"
    for _ in range(60):
        if proc.poll() is not None:
            stderr_out = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(
                f"{name} exited early (code {proc.returncode}):\n{stderr_out}"
            )
        try:
            with urllib.request.urlopen(health_url, context=ssl_ctx, timeout=2) as resp:  # nosec B310
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {health_url} to become healthy.")


def _terminate_process(proc: subprocess.Popen[str] | None) -> None:
    """Gracefully terminate a child server process, force-killing on timeout."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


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
        description="Start an isolated Registration stub + HTTPS Login instance and run Bruno component tests."
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8002,
        help="Local HTTPS port for login (default: 8002).",
    )
    parser.add_argument(
        "--stub-port",
        type=int,
        default=18001,
        help="Local HTTPS port for the isolated registration stub (default: 18001).",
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
        help="Keep servers running and print Bruno GUI env variables.",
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
    stub_url = f"https://localhost:{args.stub_port}"

    with tempfile.TemporaryDirectory(prefix="mesa_login_bruno_") as tmp_dir:
        work_dir = Path(tmp_dir)
        materials = _generate_ephemeral_materials(work_dir)
        ca_path = Path(materials["ca_path"])

        stub_env = dict(os.environ)
        stub_env.update(
            {
                "STUB_INTERNAL_TOKEN": str(materials["internal_token"]),
                "STUB_USERNAME": "bruno_login_user",
                "STUB_PASSWORD": "BrunoPass!123",
                "STUB_USER_ID": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            }
        )
        stub_cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "src.backend.login.tests.component.stub_registration:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.stub_port),
            "--ssl-certfile",
            str(materials["reg_cert_path"]),
            "--ssl-keyfile",
            str(materials["reg_key_path"]),
        ]

        login_env = dict(os.environ)
        login_env.update(
            {
                "PORT": str(args.port),
                "REDIS_URL": args.redis_url or "redis://127.0.0.1:6379/0",
                "REGISTRATION_URL": stub_url,
                "INTERNAL_SERVICE_TOKEN": str(materials["internal_token"]),
                "CA_CERT_PATH": str(ca_path),
                "TLS_CERT_PATH": str(materials["login_cert_path"]),
                "TLS_KEY_PATH": str(materials["login_key_path"]),
                "JWT_PRIVATE_KEY_PATH": str(materials["jwt_priv_path"]),
                "JWT_PUBLIC_KEY_PATH": str(materials["jwt_pub_path"]),
                "REQUIRE_TLS_FILES": "true",
                "REQUIRE_JWT_KEYS": "true",
            }
        )

        if args.redis_url:
            login_cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--ssl-certfile",
                str(materials["login_cert_path"]),
                "--ssl-keyfile",
                str(materials["login_key_path"]),
            ]
            login_cwd = REPO_ROOT / "src" / "backend" / "login"
        else:
            login_cmd = [
                sys.executable,
                "-m",
                "uvicorn",
                "src.backend.login.tests.component.run_component_tests:create_isolated_asgi_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--ssl-certfile",
                str(materials["login_cert_path"]),
                "--ssl-keyfile",
                str(materials["login_key_path"]),
            ]
            login_cwd = REPO_ROOT

        stub_proc: subprocess.Popen[str] | None = None
        login_proc: subprocess.Popen[str] | None = None
        try:
            print(f"[login] Starting isolated registration stub on {stub_url}...")
            stub_proc = subprocess.Popen(  # nosec B603
                stub_cmd,
                cwd=str(REPO_ROOT),
                env=stub_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            _wait_for_health("registration-stub", stub_url, ca_path, stub_proc)
            print(f"[login] Registration stub healthy on {stub_url}")

            mode_desc = (
                f"Redis={args.redis_url}" if args.redis_url else "in-memory Redis stub"
            )
            print(
                f"[login] Starting isolated HTTPS server on {base_url} ({mode_desc})..."
            )
            login_proc = subprocess.Popen(  # nosec B603
                login_cmd,
                cwd=str(login_cwd),
                env=login_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            _wait_for_health("login", base_url, ca_path, login_proc)
            print(f"[login] Server healthy on {base_url}")

            if args.keep_alive:
                print("\n--- Bruno GUI Environment (`local`) ---")
                print(f"base_url       : {base_url}")
                print(f"stub_url       : {stub_url}")
                print(f"internal_token : {materials['internal_token']}")
                print(f"ca_cert_path   : {ca_path}")
                print("---------------------------------------")
                print("Press Ctrl+C to stop both isolated servers.")
                try:
                    signal.pause()
                except KeyboardInterrupt:
                    print("\n[login] Stopping servers...")
                return 0

            base_cmd, bin_dir = _resolve_bruno_command()
            bru_cmd = [
                *base_cmd,
                "run",
                "--env",
                "local",
                "--cacert",
                str(ca_path),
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
            bru_env["NODE_EXTRA_CA_CERTS"] = str(ca_path)
            if bin_dir:
                bru_env["PATH"] = f"{bin_dir}:{bru_env.get('PATH', '')}"

            print(f"[login] Running Bruno component suite in {COLLECTION_DIR}...")
            result = subprocess.run(  # nosec B603
                bru_cmd,
                cwd=str(COLLECTION_DIR),
                env=bru_env,
                check=False,
            )
            return result.returncode
        finally:
            _terminate_process(login_proc)
            _terminate_process(stub_proc)


if __name__ == "__main__":
    sys.exit(main())
