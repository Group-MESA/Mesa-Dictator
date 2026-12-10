#!/usr/bin/env python3
"""Automated isolated runner for Duels Bruno component tests.

Starts an embedded RESP2 mini-Redis server, an HTTPS cards_team stub, and an
isolated HTTPS Duels instance with ephemeral TLS certs and RS256 JWTs, then
runs all 27 Bruno requests (01..27) automatically via `bru` or `npx @usebruno/cli`.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import datetime
import ipaddress
import os
import secrets
import shutil
import signal
import socket
import ssl
import subprocess  # nosec B404
import sys
import tempfile
import threading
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


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _MiniRedisServer:
    """Lightweight local RESP2 server supporting PING, CLIENT, GET, SET, DEL."""

    def __init__(self) -> None:
        self.port = _pick_free_port()
        self._store: dict[str, bytes] = {}
        self._loop = asyncio.new_event_loop()
        self._server: asyncio.AbstractServer | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    async def _read_resp_array(
        self, reader: asyncio.StreamReader
    ) -> list[bytes] | None:
        first = await reader.readline()
        if not first:
            return None
        if not first.startswith(b"*"):
            return [first.strip()]
        count = int(first[1:].strip())
        parts: list[bytes] = []
        for _ in range(count):
            length_line = await reader.readline()
            if not length_line or not length_line.startswith(b"$"):
                return None
            length = int(length_line[1:].strip())
            data = await reader.readexactly(length)
            await reader.readexactly(2)  # CRLF
            parts.append(data)
        return parts

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            while True:
                cmd = await self._read_resp_array(reader)
                if cmd is None:
                    break
                op = cmd[0].upper()
                match op:
                    case b"PING":
                        if len(cmd) >= 2:
                            val = cmd[1]
                            writer.write(
                                f"${len(val)}\r\n".encode("ascii") + val + b"\r\n"
                            )
                        else:
                            writer.write(b"+PONG\r\n")
                    case b"HELLO":
                        writer.write(b"-ERR unknown command 'HELLO'\r\n")
                    case b"CLIENT" | b"SELECT":
                        writer.write(b"+OK\r\n")
                    case b"SET" if len(cmd) >= 3:
                        self._store[cmd[1].decode("utf-8")] = cmd[2]
                        writer.write(b"+OK\r\n")
                    case b"GET" if len(cmd) >= 2:
                        val = self._store.get(cmd[1].decode("utf-8"))
                        if val is None:
                            writer.write(b"$-1\r\n")
                        else:
                            writer.write(
                                f"${len(val)}\r\n".encode("ascii") + val + b"\r\n"
                            )
                    case b"DEL":
                        removed = 0
                        for raw_key in cmd[1:]:
                            if (
                                self._store.pop(raw_key.decode("utf-8"), None)
                                is not None
                            ):
                                removed += 1
                        writer.write(f":{removed}\r\n".encode("ascii"))
                    case b"QUIT":
                        writer.write(b"+OK\r\n")
                        await writer.drain()
                        break
                    case _:
                        writer.write(b"+OK\r\n")
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)

        async def _serve() -> None:
            self._server = await asyncio.start_server(
                self._handle_client, "127.0.0.1", self.port
            )
            async with self._server:
                await self._server.serve_forever()

        with contextlib.suppress(Exception):
            self._loop.run_until_complete(_serve())

    def start(self) -> None:
        self._thread.start()
        for _ in range(40):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.05)

    def stop(self) -> None:
        if self._server is not None:
            self._loop.call_soon_threadsafe(self._server.close)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)


def _issue_cert(
    common_name: str,
    ca_cert: x509.Certificate,
    ca_key: rsa.RSAPrivateKey,
    now: datetime.datetime,
) -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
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
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    return key_pem, cert_pem


def _generate_materials(work_dir: Path) -> dict[str, Path | str | list[str]]:
    now = datetime.datetime.now(datetime.UTC)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "MESA-Duels-Bruno-CA")]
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

    duels_key_pem, duels_cert_pem = _issue_cert("duels", ca_cert, ca_key, now)
    stub_key_pem, stub_cert_pem = _issue_cert("cards_team", ca_cert, ca_key, now)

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
    duels_cert_path = work_dir / "duels.crt"
    duels_key_path = work_dir / "duels.key"
    stub_cert_path = work_dir / "cards_team.crt"
    stub_key_path = work_dir / "cards_team.key"
    jwt_pub_path = work_dir / "jwt_public.pem"

    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    duels_cert_path.write_bytes(duels_cert_pem)
    duels_key_path.write_bytes(duels_key_pem)
    stub_cert_path.write_bytes(stub_cert_pem)
    stub_key_path.write_bytes(stub_key_pem)
    jwt_pub_path.write_bytes(jwt_pub_pem)

    user_id = str(uuid.uuid4())
    other_user_id = str(uuid.uuid4())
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
    other_access_token = jwt.encode(
        {
            "sub": other_user_id,
            "username": "other_bruno",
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
        "duels_cert_path": duels_cert_path,
        "duels_key_path": duels_key_path,
        "stub_cert_path": stub_cert_path,
        "stub_key_path": stub_key_path,
        "jwt_pub_path": jwt_pub_path,
        "db_master_key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(
            "ascii"
        ),
        "internal_token": secrets.token_urlsafe(32),
        "access_token": access_token,
        "other_access_token": other_access_token,
        "card_ids": [str(uuid.uuid4()) for _ in range(5)],
    }


def _wait_for_health(url: str, ca_path: Path, proc: subprocess.Popen[str]) -> None:
    ssl_ctx = ssl.create_default_context(cafile=str(ca_path))
    for _ in range(60):
        if proc.poll() is not None:
            stderr_out = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(
                f"Server exited early (code {proc.returncode}):\n{stderr_out}"
            )
        try:
            with urllib.request.urlopen(url, context=ssl_ctx, timeout=2) as resp:  # nosec B310
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {url}.")


def _resolve_bruno_command() -> list[str]:
    bru_bin = shutil.which("bru")
    if bru_bin:
        return [bru_bin]
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "--yes", "@usebruno/cli"]
    raise RuntimeError("Neither 'bru' nor 'npx' was found on PATH.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Start isolated HTTPS duels + cards_team stub + mini-Redis and run Bruno suite."
    )
    parser.add_argument(
        "--port", type=int, default=8004, help="Duels HTTPS port (default: 8004)."
    )
    parser.add_argument(
        "--keep-alive", action="store_true", help="Keep servers alive for Bruno GUI."
    )
    parser.add_argument(
        "--output", type=Path, default=None, help="Optional JSON report path."
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_url = f"https://localhost:{args.port}"
    stub_port = _pick_free_port()
    stub_url = f"https://localhost:{stub_port}"

    mini_redis = _MiniRedisServer()
    mini_redis.start()

    with tempfile.TemporaryDirectory(prefix="mesa_duels_bruno_") as tmp_dir:
        work_dir = Path(tmp_dir)
        m = _generate_materials(work_dir)
        card_ids = list(m["card_ids"])  # type: ignore[arg-type]

        stub_env = dict(os.environ)
        stub_env.update(
            {
                "STUB_PORT": str(stub_port),
                "STUB_INTERNAL_TOKEN": str(m["internal_token"]),
                "STUB_TEAM_INSTANCE_IDS": ",".join(card_ids),
                "CATALOG_PATH": str(REPO_ROOT / "cards" / "catalog.json"),
                "TLS_CERT_PATH": str(m["stub_cert_path"]),
                "TLS_KEY_PATH": str(m["stub_key_path"]),
            }
        )
        stub_proc = subprocess.Popen(  # nosec B603
            [sys.executable, str(COLLECTION_DIR / "stub_cards_team.py")],
            env=stub_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        duels_env = dict(os.environ)
        duels_env.update(
            {
                "PORT": str(args.port),
                "REDIS_URL": f"redis://127.0.0.1:{mini_redis.port}/0",
                "SQLITE_PATH": str(work_dir / "duels.db"),
                "CARDS_TEAM_URL": stub_url,
                "CATALOG_PATH": str(REPO_ROOT / "cards" / "catalog.json"),
                "CA_CERT_PATH": str(m["ca_path"]),
                "JWT_PUBLIC_KEY_PATH": str(m["jwt_pub_path"]),
                "DB_MASTER_KEY": str(m["db_master_key"]),
                "INTERNAL_SERVICE_TOKEN": str(m["internal_token"]),
            }
        )
        duels_proc = subprocess.Popen(  # nosec B603
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--ssl-certfile",
                str(m["duels_cert_path"]),
                "--ssl-keyfile",
                str(m["duels_key_path"]),
            ],
            cwd=str(REPO_ROOT / "src" / "backend" / "duels"),
            env=duels_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            _wait_for_health(f"{stub_url}/health", Path(m["ca_path"]), stub_proc)  # type: ignore[arg-type]
            _wait_for_health(f"{base_url}/health", Path(m["ca_path"]), duels_proc)  # type: ignore[arg-type]
            print(f"[duels] Isolated HTTPS server healthy on {base_url}")

            if args.keep_alive:
                print("\n--- Bruno GUI Environment (`local`) ---")
                print(f"base_url           : {base_url}")
                print(f"access_token       : {m['access_token']}")
                print(f"other_access_token : {m['other_access_token']}")
                print(f"internal_token     : {m['internal_token']}")
                for idx, cid in enumerate(card_ids, start=1):
                    print(f"card_{idx}             : {cid}")
                print(f"ca_cert_path       : {m['ca_path']}")
                print("---------------------------------------")
                print("Press Ctrl+C to stop servers and clean up.")
                try:
                    signal.pause()
                except KeyboardInterrupt:
                    print("\n[duels] Stopping servers...")
                return 0

            bru_cmd = [
                *_resolve_bruno_command(),
                "run",
                "--env",
                "local",
                "--cacert",
                str(m["ca_path"]),
                "--env-var",
                f"base_url={base_url}",
                "--env-var",
                f"access_token={m['access_token']}",
                "--env-var",
                f"other_access_token={m['other_access_token']}",
                "--env-var",
                f"internal_token={m['internal_token']}",
                "--env-var",
                f"card_1={card_ids[0]}",
                "--env-var",
                f"card_2={card_ids[1]}",
                "--env-var",
                f"card_3={card_ids[2]}",
                "--env-var",
                f"card_4={card_ids[3]}",
                "--env-var",
                f"card_5={card_ids[4]}",
            ]
            if args.output is not None:
                bru_cmd.extend(
                    ["--output", str(args.output.resolve()), "--format", "json"]
                )

            bru_env = dict(os.environ)
            bru_env["NODE_EXTRA_CA_CERTS"] = str(m["ca_path"])

            print(f"[duels] Running Bruno component suite in {COLLECTION_DIR}...")
            res = subprocess.run(
                bru_cmd, cwd=str(COLLECTION_DIR), env=bru_env, check=False
            )  # nosec B603
            return res.returncode
        finally:
            for p in (duels_proc, stub_proc):
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
            mini_redis.stop()


if __name__ == "__main__":
    sys.exit(main())
