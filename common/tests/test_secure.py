"""Unit tests for common.secure."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import jwt
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import field_validator

import common.secure as secure_mod
from common.secure import (
    JWT_AUDIENCE,
    JWT_ISSUER,
    SecurityHardeningMiddleware,
    StrictBaseModel,
    StrictInt,
    harden,
    is_clean_text,
    load_jwt_public_key,
    require_auth,
    sanitize_log_text,
    validate_clean_text,
    verify_jwt_token,
)
from common.tests.conftest import make_jwt


class _ItemInput(StrictBaseModel):
    name: str
    count: StrictInt

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        return validate_clean_text(value, field_name="name")


def _build_hardened_app(max_content_length: int = 256) -> FastAPI:
    app = harden(FastAPI(), max_content_length=max_content_length)

    @app.post("/items")
    def create_item(body: _ItemInput) -> dict[str, object]:
        return {"name": body.name, "count": body.count}

    @app.post("/raw-bytes")
    async def read_raw(request: Request) -> dict[str, int]:
        raw = await request.body()
        return {"size": len(raw)}

    @app.get("/custom-dict-err")
    def dict_err() -> None:
        raise HTTPException(status_code=409, detail={"error": "already_exists", "message": "Dup"})

    @app.get("/custom-str-err")
    def str_err() -> None:
        raise HTTPException(status_code=400, detail="Simple failure")

    @app.get("/player")
    def player_route(claims: dict = Depends(require_auth("player"))) -> dict[str, object]:
        return {"sub": claims["sub"], "raw": claims["raw_token"]}

    @app.get("/admin")
    def admin_route(claims: dict = Depends(require_auth("admin"))) -> dict[str, object]:
        return {"sub": claims["sub"], "roles": claims["roles"]}

    return app


# ---------------------------------------------------------------------------
# Validazione testo e sanitizzazione anti log-injection (CWE-117)
# ---------------------------------------------------------------------------


# Verifica che is_clean_text accetti testo valido e rifiuti soli spazi, newline e testi oltre 1000 char.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Benito Mussolini", True),
        ("   ", False),
        ("line1\nline2", False),
        ("a" * 1001, False),
    ],
    ids=["valid-name", "whitespace-only", "newline", "too-long"],
)
def test_is_clean_text(text: str, expected: bool) -> None:
    assert is_clean_text(text) is expected


# Verifica ValueError su caratteri di controllo/soli spazi e sostituzione sicura in sanitize_log_text.
def test_validate_clean_text_and_sanitize_log_text() -> None:
    assert validate_clean_text("Valid Name", field_name="name") == "Valid Name"
    with pytest.raises(ValueError, match="name"):
        validate_clean_text("   ", field_name="name")
    with pytest.raises(ValueError, match="name"):
        validate_clean_text("bad\r\ninjection", field_name="name")

    assert sanitize_log_text("a\nb\rc\x00d\te") == "a b c d e"
    assert len(sanitize_log_text("x" * 50, max_length=10)) == 10


# ---------------------------------------------------------------------------
# Middleware di hardening ed exception handler uniformi
# ---------------------------------------------------------------------------


# Verifica che stringhe JSON lecite contenenti "Nancy" o "Infinity" non vengano bloccate per errore.
def test_harden_accepts_valid_json_with_nan_or_infinity_substrings() -> None:
    client = TestClient(_build_hardened_app())
    res = client.post("/items", json={"name": "Nancy Infinity", "count": 3})
    assert res.status_code == 200
    assert res.json() == {"name": "Nancy Infinity", "count": 3}


# Verifica che campi extra, bool al posto di StrictInt, control char e soli spazi restituiscano 400 validation_error.
@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Ok", "count": 1, "extra": True},
        {"name": "Ok", "count": True},
        {"name": "bad\nname", "count": 1},
        {"name": "   ", "count": 1},
    ],
    ids=["extra-field", "bool-for-strict-int", "control-char", "whitespace-only"],
)
def test_harden_rejects_invalid_schema_with_400(payload: dict[str, object]) -> None:
    client = TestClient(_build_hardened_app())
    res = client.post("/items", json=payload)
    assert res.status_code == 400
    assert res.json()["error"] == "validation_error"


# Verifica il rifiuto (400 invalid_json) per NaN, -Infinity e JSON rotto con header JSON, charset e +json.
@pytest.mark.parametrize(
    ("raw_body", "content_type"),
    [
        (b'{"name": "X", "count": NaN}', "application/json"),
        (b'{"name": "X", "count": -Infinity}', "application/json; charset=utf-8"),
        (b"{bad-json", "application/problem+json"),
    ],
    ids=["nan-json", "neg-inf-charset", "malformed-plus-json"],
)
def test_harden_rejects_invalid_json_across_json_content_types(
    raw_body: bytes, content_type: str
) -> None:
    client = TestClient(_build_hardened_app())
    res = client.post("/items", content=raw_body, headers={"Content-Type": content_type})
    assert res.status_code == 400
    assert res.json()["error"] == "invalid_json"


# Verifica che un body senza Content-Type salti il controllo JSON ma rispetti comunque il limite 413.
def test_harden_accepts_body_without_content_type_and_enforces_size_cap() -> None:
    client = TestClient(_build_hardened_app(max_content_length=32))

    res_ok = client.post("/raw-bytes", content=b"NaN Infinity raw-binary-data")
    assert res_ok.status_code == 200
    assert res_ok.json() == {"size": 28}

    res_big = client.post("/raw-bytes", content=b"A" * 33)
    assert res_big.status_code == 413
    assert res_big.json()["error"] == "payload_too_large"


# Verifica che 404, 409 e 400 abbiano sempre la struttura JSON uniforme {"error", "message"}.
def test_harden_uniform_http_error_responses() -> None:
    client = TestClient(_build_hardened_app())

    r404 = client.get("/not-found")
    assert r404.status_code == 404
    assert r404.json()["error"] == "not_found"

    r409 = client.get("/custom-dict-err")
    assert r409.status_code == 409
    assert r409.json() == {"error": "already_exists", "message": "Dup"}

    r400 = client.get("/custom-str-err")
    assert r400.status_code == 400
    assert r400.json() == {"error": "bad_request", "message": "Simple failure"}


# Verifica a livello ASGI il rifiuto di Content-Length non numerico (400) e stream chunked > limite (413).
def test_asgi_middleware_rejects_invalid_content_length_and_chunked_oversize() -> None:
    async def dummy_app(scope: object, receive: object, send: object) -> None:
        raise AssertionError("Downstream app must not be called")

    async def empty_receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    mw = SecurityHardeningMiddleware(dummy_app, max_content_length=10)

    # Content-Length non numerico deve rispondere 400 prima di leggere il body.
    sent_bad_cl: list[dict[str, object]] = []

    async def capture_bad_cl(msg: dict[str, object]) -> None:
        sent_bad_cl.append(msg)

    asyncio.run(
        mw({"type": "http", "headers": [(b"content-length", b"abc")]}, empty_receive, capture_bad_cl)
    )
    assert sent_bad_cl[0]["status"] == 400

    # Richiesta chunked senza Content-Length che supera 10 byte deve rispondere 413.
    chunks = [b"123456", b"78901"]
    state = {"idx": 0}
    sent_chunked: list[dict[str, object]] = []

    async def fake_receive() -> dict[str, object]:
        chunk = chunks[state["idx"]]
        state["idx"] += 1
        return {"type": "http.request", "body": chunk, "more_body": state["idx"] < len(chunks)}

    async def capture_chunked(msg: dict[str, object]) -> None:
        sent_chunked.append(msg)

    asyncio.run(mw({"type": "http", "headers": []}, fake_receive, capture_chunked))
    assert sent_chunked[0]["status"] == 413


# ---------------------------------------------------------------------------
# Verifica JWT RS256 e autorizzazione decentralizzata (require_auth)
# ---------------------------------------------------------------------------


# Verifica che una richiesta senza header Authorization restituisca 401 unauthorized e WWW-Authenticate.
def test_require_auth_missing_header_returns_401(
    temp_rsa_keys: tuple[bytes, Path],
) -> None:
    client = TestClient(_build_hardened_app())
    res = client.get("/player")
    assert res.status_code == 401
    assert res.headers.get("www-authenticate") == "Bearer"
    assert res.json()["error"] == "unauthorized"


# Verifica che un token scaduto restituisca 401 token_expired con header WWW-Authenticate.
def test_require_auth_rejects_expired_token(temp_rsa_keys: tuple[bytes, Path]) -> None:
    priv_pem, _ = temp_rsa_keys
    client = TestClient(_build_hardened_app())
    expired = make_jwt(priv_pem, exp=int(time.time()) - 10)

    res = client.get("/player", headers={"Authorization": f"Bearer {expired}"})
    assert res.status_code == 401
    assert res.headers.get("www-authenticate") == "Bearer"
    assert res.json()["error"] == "token_expired"


# Verifica il rifiuto (401 invalid_token) per token con alg: none o firmato con altra chiave RSA.
def test_require_auth_rejects_alg_none_and_wrong_rsa_key(
    temp_rsa_keys: tuple[bytes, Path], other_rsa_private_key: bytes
) -> None:
    client = TestClient(_build_hardened_app())

    none_tok = jwt.encode(
        {
            "iss": JWT_ISSUER,
            "aud": JWT_AUDIENCE,
            "sub": "u1",
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
            "jti": "j1",
            "roles": ["admin"],
        },
        key=None,
        algorithm="none",
    )
    r_none = client.get("/admin", headers={"Authorization": f"Bearer {none_tok}"})
    assert r_none.status_code == 401
    assert r_none.headers.get("www-authenticate") == "Bearer"
    assert r_none.json()["error"] == "invalid_token"

    wrong_key_tok = make_jwt(other_rsa_private_key, roles=["admin"])
    r_wrong = client.get("/admin", headers={"Authorization": f"Bearer {wrong_key_tok}"})
    assert r_wrong.status_code == 401
    assert r_wrong.headers.get("www-authenticate") == "Bearer"
    assert r_wrong.json()["error"] == "invalid_token"


# Verifica che aud errato, claim jti mancante, roles stringa o sub di soli spazi restituiscano 401 invalid_token.
@pytest.mark.parametrize(
    ("omit", "overrides"),
    [
        ((), {"aud": "wrong-audience"}),
        (("jti",), {}),
        ((), {"roles": "admin"}),
        ((), {"sub": "   "}),
    ],
    ids=["bad-aud", "missing-jti", "roles-as-string", "sub-whitespace"],
)
def test_require_auth_rejects_invalid_claims_with_401(
    temp_rsa_keys: tuple[bytes, Path],
    omit: tuple[str, ...],
    overrides: dict[str, object],
) -> None:
    priv_pem, _ = temp_rsa_keys
    client = TestClient(_build_hardened_app())
    token = make_jwt(priv_pem, omit=omit, **overrides)

    res = client.get("/player", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401
    assert res.headers.get("www-authenticate") == "Bearer"
    assert res.json()["error"] == "invalid_token"


# Verifica il controllo dei ruoli (200 sul ruolo ammesso, 403 forbidden su ruolo insufficiente).
def test_require_auth_enforces_roles_and_returns_claims(
    temp_rsa_keys: tuple[bytes, Path],
) -> None:
    priv_pem, _ = temp_rsa_keys
    client = TestClient(_build_hardened_app())

    player_tok = make_jwt(priv_pem, roles=["player"])
    r_ok = client.get("/player", headers={"Authorization": f"Bearer {player_tok}"})
    assert r_ok.status_code == 200
    assert r_ok.json() == {"sub": "user-123", "raw": player_tok}

    r_forbidden = client.get("/admin", headers={"Authorization": f"Bearer {player_tok}"})
    assert r_forbidden.status_code == 403
    assert r_forbidden.json()["error"] == "forbidden"

    admin_tok = make_jwt(priv_pem, roles=["admin"])
    assert client.get("/admin", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 200
    assert verify_jwt_token(admin_tok)["sub"] == "user-123"


# Verifica che la chiave pubblica mancante produca 500 auth_configuration_error invece di 401.
def test_missing_public_key_returns_500_auth_config_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rsa_keypair: tuple[bytes, bytes],
) -> None:
    priv_pem, _ = rsa_keypair
    target = tmp_path / "missing.pem"
    monkeypatch.setenv("JWT_PUBLIC_KEY_PATH", str(target))

    client = TestClient(_build_hardened_app())
    token = make_jwt(priv_pem)

    res = client.get("/player", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 500
    assert res.json()["error"] == "auth_configuration_error"

    with pytest.raises(RuntimeError):
        load_jwt_public_key(target)


# Verifica l'ordine di priorità nella ricerca della chiave pubblica JWT (esplicito > env > Docker secrets > locale).
def test_resolve_public_key_path_fallback_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit = tmp_path / "explicit_pub.pem"
    env_pub = tmp_path / "env_pub.pem"
    docker_pub_1 = tmp_path / "docker_jwt_public"
    docker_pub_2 = tmp_path / "docker_jwt_public.pem"
    local_pub = tmp_path / "local_jwt_public.pem"

    monkeypatch.setattr(secure_mod, "_DOCKER_SECRET_PATHS", (docker_pub_1, docker_pub_2))
    monkeypatch.setattr(secure_mod, "_LOCAL_PUBLIC_KEY_PATH", local_pub)
    monkeypatch.delenv("JWT_PUBLIC_KEY_PATH", raising=False)

    assert secure_mod._resolve_public_key_path() == local_pub

    docker_pub_2.write_text("pub2", encoding="utf-8")
    assert secure_mod._resolve_public_key_path() == docker_pub_2

    docker_pub_1.write_text("pub1", encoding="utf-8")
    assert secure_mod._resolve_public_key_path() == docker_pub_1

    monkeypatch.setenv("JWT_PUBLIC_KEY_PATH", str(env_pub))
    assert secure_mod._resolve_public_key_path() == env_pub

    assert secure_mod._resolve_public_key_path(explicit) == explicit
