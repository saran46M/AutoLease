"""
Automated pytest suite for Stage 3 Auth Hardening & Document Ownership.

Covers:
- Strong 12-128 char password policy, common passwords, email-in-password, confirmation
- Pydantic extra="forbid" mass-assignment protection
- Argon2id password hashing (never plaintext)
- Brute-force temporary exponential lockout & reset after expiry / success
- Session expiration, idle timeout, logout revocation, all-session revocation, fixation protection
- CSRF double-submit enforcement (missing & invalid tokens)
- Protected endpoint authorization & strict cross-user 404 ownership isolation
- Security response headers & production-only HSTS
- Public VIN lookup rate limiting

Uses an isolated temporary SQLite database and mocked LLM calls.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

import main as app_main
from db.database import Base, get_db
from db.models import User, UserSession
from services.auth_service import (
    auth_rate_limiter,
    get_csrf_cookie_name,
    get_session_cookie_name,
    hash_session_token,
    revoke_all_user_sessions,
    verify_password,
)

STRONG_PW = "AutoLease#2026!Secure"


@pytest.fixture()
def auth_env(tmp_path):
    """Isolated SQLite DB + reset rate limiter per test."""
    auth_rate_limiter.reset()
    db_file = tmp_path / "test_auth.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app_main.app.dependency_overrides[get_db] = _override_get_db
    yield TestingSessionLocal
    app_main.app.dependency_overrides.clear()
    engine.dispose()


def _make_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def _register(
    client: TestClient,
    name: str,
    email: str,
    password: str = STRONG_PW,
    confirm_password: str | None = None,
    **extra,
):
    payload = {
        "name": name,
        "email": email,
        "password": password,
        "confirm_password": password if confirm_password is None else confirm_password,
        **extra,
    }
    return client.post("/auth/register", json=payload)


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get(get_csrf_cookie_name(), "")
    return {"X-CSRF-Token": token}


def _upload_sample(client: TestClient, filename: str, agreement_no: str, payment: str = "$450/month"):
    llm_json = {
        "Agreement Number": agreement_no,
        "Monthly Payment": payment,
        "Allowed Mileage": "12,000 miles/year",
        "Excess Mileage Fee": "$0.25/mile",
        "Early Termination Fee": "$5,000",
        "Interest Rate": "4.5%",
        "Tenure": "36 months",
    }
    fake_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(llm_json)))]
    )
    pdf_bytes = _make_pdf(
        f"Car lease agreement {agreement_no} with selectable text for extraction testing purposes."
    )
    with patch.object(app_main.client.chat.completions, "create", return_value=fake_resp):
        return client.post(
            "/extract-lease/",
            files={"file": (filename, pdf_bytes, "application/pdf")},
            headers=_csrf_headers(client),
        )


# ---------------------------------------------------------------------------
# Registration Tests
# ---------------------------------------------------------------------------

def test_successful_registration_and_argon2id_hashing(auth_env):
    SessionMaker = auth_env
    client = TestClient(app_main.app)

    resp = _register(client, "Alice Driver", "Alice@Example.com", STRONG_PW)
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "success"
    assert body["user"]["email"] == "alice@example.com"
    assert "password_hash" not in body["user"]
    assert "failed_login_attempts" not in body["user"]
    assert get_session_cookie_name() in client.cookies
    assert get_csrf_cookie_name() in client.cookies

    db = SessionMaker()
    try:
        user = db.scalars(select(User).where(User.email == "alice@example.com")).first()
        assert user is not None
        assert user.password_hash != STRONG_PW
        assert user.password_hash.startswith("$argon2id$")
        assert verify_password(user.password_hash, STRONG_PW) is True
        assert verify_password(user.password_hash, "WrongPassword#2026!") is False
    finally:
        db.close()


def test_duplicate_email_registration_rejected(auth_env):
    client = TestClient(app_main.app)
    assert _register(client, "Alice", "alice@example.com").status_code == 201
    dup = _register(client, "Alice Two", "ALICE@example.com")
    assert dup.status_code == 409


@pytest.mark.parametrize(
    "name,email,password,confirm",
    [
        ("A", "valid@example.com", STRONG_PW, STRONG_PW),                         # name too short
        ("Alice", "not-an-email", STRONG_PW, STRONG_PW),                          # invalid email
        ("Alice", "alice@example.com", "Short#123Aa", "Short#123Aa"),             # 11 chars (< 12)
        ("Alice", "alice@example.com", "A" * 126 + "a1!", "A" * 126 + "a1!"),     # 129 chars (> 128)
        ("Alice", "alice@example.com", "alllowercase123!", "alllowercase123!"),   # missing uppercase
        ("Alice", "alice@example.com", "ALLUPPERCASE123!", "ALLUPPERCASE123!"),   # missing lowercase
        ("Alice", "alice@example.com", "NoDigitsPassword!", "NoDigitsPassword!"), # missing digit
        ("Alice", "alice@example.com", "NoSpecialChar1234", "NoSpecialChar1234"), # missing special char
        ("Alice", "alice@example.com", "Password1234!", "Password1234!"),         # common password
        ("Alice", "jennifer@example.com", "Jennifer#2026!A", "Jennifer#2026!A"),  # contains email local-part
        ("Alice", "alice@example.com", STRONG_PW, "Different#2026!Pw"),           # confirmation mismatch
    ],
)
def test_invalid_registration_data_rejected(auth_env, name, email, password, confirm):
    client = TestClient(app_main.app)
    resp = _register(client, name, email, password, confirm_password=confirm)
    assert resp.status_code == 400


def test_registration_rejects_unexpected_extra_fields(auth_env):
    client = TestClient(app_main.app)
    resp = _register(client, "Alice", "alice@example.com", is_admin=True)
    assert resp.status_code == 422


def test_password_allows_any_normal_special_character_and_preserves_spaces(auth_env):
    client = TestClient(app_main.app)
    pw_with_space_and_symbol = "My Lease^Pass 2026"
    assert _register(client, "Alice", "alice@example.com", pw_with_space_and_symbol).status_code == 201
    client.post("/auth/logout", headers=_csrf_headers(client))

    # Trimmed version must NOT match (proves passwords are never trimmed)
    assert client.post("/auth/login", json={"email": "alice@example.com", "password": pw_with_space_and_symbol}).status_code == 200
    client.post("/auth/logout", headers=_csrf_headers(client))
    assert client.post("/auth/login", json={"email": "alice@example.com", "password": "MyLease^Pass2026"}).status_code == 401


# ---------------------------------------------------------------------------
# Login & Brute-Force Lockout Tests
# ---------------------------------------------------------------------------

def test_login_success_wrong_password_and_unknown_email(auth_env):
    client = TestClient(app_main.app)
    assert _register(client, "Alice", "alice@example.com").status_code == 201
    assert client.post("/auth/logout", headers=_csrf_headers(client)).status_code == 200

    # Wrong password -> generic 401
    wrong_pw = client.post("/auth/login", json={"email": "alice@example.com", "password": "WrongPassword#2026!"})
    assert wrong_pw.status_code == 401
    assert wrong_pw.json()["message"] == "Invalid email or password."

    # Unknown email -> same generic 401 (no user enumeration & no auto account creation)
    unknown = client.post("/auth/login", json={"email": "nobody@example.com", "password": STRONG_PW})
    assert unknown.status_code == 401
    assert unknown.json()["message"] == "Invalid email or password."

    # Successful login
    ok = client.post("/auth/login", json={"email": "alice@example.com", "password": STRONG_PW})
    assert ok.status_code == 200
    assert ok.json()["user"]["email"] == "alice@example.com"


def test_temporary_lockout_and_recovery_after_expiry(auth_env, monkeypatch):
    monkeypatch.setenv("AUTH_RATE_LIMIT_MAX_ATTEMPTS", "50")
    monkeypatch.setenv("AUTH_ACCOUNT_RATE_LIMIT_MAX_ATTEMPTS", "50")
    SessionMaker = auth_env
    client = TestClient(app_main.app)

    assert _register(client, "Alice", "alice@example.com").status_code == 201
    assert client.post("/auth/logout", headers=_csrf_headers(client)).status_code == 200

    # 5 consecutive failed attempts trigger temporary lockout
    for _ in range(5):
        r = client.post("/auth/login", json={"email": "alice@example.com", "password": "WrongPassword#2026!"})
        assert r.status_code == 401

    locked_resp = client.post("/auth/login", json={"email": "alice@example.com", "password": STRONG_PW})
    assert locked_resp.status_code == 429
    assert "Retry-After" in locked_resp.headers

    # Simulate lockout expiration -> login succeeds and counter resets
    db = SessionMaker()
    user = db.scalars(select(User).where(User.email == "alice@example.com")).first()
    user.locked_until = datetime.now(timezone.utc) - timedelta(seconds=5)
    db.commit()
    db.close()

    recovered = client.post("/auth/login", json={"email": "alice@example.com", "password": STRONG_PW})
    assert recovered.status_code == 200

    db = SessionMaker()
    user_after = db.scalars(select(User).where(User.email == "alice@example.com")).first()
    assert user_after.failed_login_attempts == 0
    assert user_after.locked_until is None
    db.close()


# ---------------------------------------------------------------------------
# Session, Idle Timeout, Fixation, Revocation & CSRF Tests
# ---------------------------------------------------------------------------

def test_auth_me_restores_session_and_logout_revokes_it(auth_env):
    client = TestClient(app_main.app)
    assert _register(client, "Alice", "alice@example.com").status_code == 201

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "alice@example.com"

    old_session = client.cookies.get(get_session_cookie_name())
    assert client.post("/auth/logout", headers=_csrf_headers(client)).status_code == 200

    # Replaying revoked session cookie must fail with 401
    client.cookies.set(get_session_cookie_name(), old_session)
    assert client.get("/auth/me").status_code == 401


def test_expired_and_idle_session_rejected(auth_env, monkeypatch):
    monkeypatch.setenv("AUTH_SESSION_IDLE_MINUTES", "30")
    SessionMaker = auth_env
    client = TestClient(app_main.app)
    assert _register(client, "Alice", "alice@example.com").status_code == 201
    raw_tok = client.cookies.get(get_session_cookie_name())
    tok_hash = hash_session_token(raw_tok)

    # Idle timeout exceeded
    db = SessionMaker()
    sess = db.scalars(select(UserSession).where(UserSession.token_hash == tok_hash)).first()
    sess.last_activity_at = datetime.now(timezone.utc) - timedelta(minutes=35)
    db.commit()
    db.close()

    assert client.get("/auth/me").status_code == 401

    # New login, then absolute expiry exceeded
    assert client.post("/auth/login", json={"email": "alice@example.com", "password": STRONG_PW}).status_code == 200
    raw_tok2 = client.cookies.get(get_session_cookie_name())
    db = SessionMaker()
    sess2 = db.scalars(select(UserSession).where(UserSession.token_hash == hash_session_token(raw_tok2))).first()
    sess2.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    db.commit()
    db.close()

    assert client.get("/auth/me").status_code == 401


def test_session_fixation_protection_and_revoke_all_sessions(auth_env):
    SessionMaker = auth_env
    client = TestClient(app_main.app)
    assert _register(client, "Alice", "alice@example.com").status_code == 201
    old_session = client.cookies.get(get_session_cookie_name())

    # Logging in again while holding old_session must revoke old_session and rotate token
    ok = client.post("/auth/login", json={"email": "alice@example.com", "password": STRONG_PW})
    assert ok.status_code == 200
    new_session = client.cookies.get(get_session_cookie_name())
    assert new_session != old_session

    replay_old = TestClient(app_main.app)
    replay_old.cookies.set(get_session_cookie_name(), old_session)
    assert replay_old.get("/auth/me").status_code == 401

    # Revoke all sessions helper invalidates active sessions too
    db = SessionMaker()
    user = db.scalars(select(User).where(User.email == "alice@example.com")).first()
    revoked_count = revoke_all_user_sessions(db, user.id)
    db.close()
    assert revoked_count >= 1
    assert client.get("/auth/me").status_code == 401


def test_csrf_missing_and_invalid_rejected(auth_env):
    client = TestClient(app_main.app)
    assert _register(client, "Alice", "alice@example.com").status_code == 201

    assert client.post("/calculate-risk/").status_code == 403
    assert client.post("/calculate-risk/", headers={"X-CSRF-Token": "wrong-token"}).status_code == 403
    assert client.post("/auth/logout").status_code == 403


# ---------------------------------------------------------------------------
# Authorization & Security Headers Tests
# ---------------------------------------------------------------------------

def test_protected_endpoints_require_authentication(auth_env):
    client = TestClient(app_main.app)
    assert client.get("/auth/me").status_code == 401
    assert client.get("/documents/").status_code == 401
    assert client.get("/documents/00000000-0000-0000-0000-000000000000").status_code == 401
    assert client.get("/documents/00000000-0000-0000-0000-000000000000/extraction").status_code == 401
    assert client.get("/documents/00000000-0000-0000-0000-000000000000/risk").status_code == 401
    assert client.post("/extract-lease/", files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 401
    assert client.post("/calculate-risk/").status_code == 401
    assert client.post("/ask/", json="Monthly payment?").status_code == 401
    assert client.post("/generate-summary/").status_code == 401


def test_strict_cross_user_document_ownership_isolation(auth_env):
    client_a = TestClient(app_main.app)
    client_b = TestClient(app_main.app)

    assert _register(client_a, "Alice", "alice@example.com").status_code == 201
    assert _register(client_b, "Bob", "bob@example.com").status_code == 201

    up_a = _upload_sample(client_a, "alice_lease.pdf", "ALICE-001", "$390/month")
    up_b = _upload_sample(client_b, "bob_lease.pdf", "BOB-001", "$620/month")
    assert up_a.status_code == 200 and up_b.status_code == 200
    doc_a_id = up_a.json()["document_id"]
    doc_b_id = up_b.json()["document_id"]

    hist_a = client_a.get("/documents/").json()["documents"]
    hist_b = client_b.get("/documents/").json()["documents"]
    assert [d["id"] for d in hist_a] == [doc_a_id]
    assert [d["id"] for d in hist_b] == [doc_b_id]

    assert client_a.get(f"/documents/{doc_b_id}").status_code == 404
    assert client_a.get(f"/documents/{doc_b_id}/extraction").status_code == 404
    assert client_a.get(f"/documents/{doc_b_id}/risk").status_code == 404
    assert client_a.post(f"/calculate-risk/?document_id={doc_b_id}", headers=_csrf_headers(client_a)).status_code == 404
    assert client_a.post(f"/ask/?document_id={doc_b_id}", json="What is the payment?", headers=_csrf_headers(client_a)).status_code == 404
    assert client_a.post(f"/generate-summary/?document_id={doc_b_id}", headers=_csrf_headers(client_a)).status_code == 404

    own_risk = client_a.post(f"/calculate-risk/?document_id={doc_a_id}", headers=_csrf_headers(client_a))
    assert own_risk.status_code == 200
    assert own_risk.json()["document_id"] == doc_a_id
    assert client_b.get(f"/documents/{doc_a_id}/risk").status_code == 404


def test_security_headers_and_production_hsts(auth_env, monkeypatch):
    client = TestClient(app_main.app)

    # Local HTTP mode: core security headers present, HSTS absent
    monkeypatch.setenv("COOKIE_SECURE", "false")
    r_local = client.get("/login.html")
    assert r_local.status_code == 200
    assert r_local.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_local.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert r_local.headers.get("X-Frame-Options") == "DENY"
    assert "Content-Security-Policy" in r_local.headers
    assert "Strict-Transport-Security" not in r_local.headers

    # Production HTTPS mode: HSTS enabled
    monkeypatch.setenv("COOKIE_SECURE", "true")
    r_prod = client.get("/login.html")
    assert "max-age=31536000" in r_prod.headers.get("Strict-Transport-Security", "")


def test_public_vin_endpoint_rate_limited(auth_env, monkeypatch):
    monkeypatch.setenv("VIN_RATE_LIMIT_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("VIN_RATE_LIMIT_WINDOW_SECONDS", "60")
    client = TestClient(app_main.app)
    assert client.get("/verify-vin/INVALID").status_code == 200
    assert client.get("/verify-vin/INVALID").status_code == 200
    assert client.get("/verify-vin/INVALID").status_code == 429
