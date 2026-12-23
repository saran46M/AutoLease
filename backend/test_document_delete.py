"""
Automated pytest suite for secure document deletion (`DELETE /documents/{document_id}`).

Covers authentication, CSRF protection, cross-user ownership isolation,
cascading database deletion, path-traversal protection, and managed file cleanup.
Uses isolated SQLite test databases and temporary directories only.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import main as app_main
from db.database import Base, get_db
from db.models import Document, DocumentPage, Extraction, RiskReport, User
from db.repository import (
    _safe_remove_managed_file,
    create_document_with_extraction,
    delete_document_by_id,
    save_risk_report,
)
from services.auth_service import hash_password
from services.document_extractor import PageExtraction


@pytest.fixture()
def delete_env(tmp_path):
    db_file = tmp_path / "test_delete.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    TestingSession = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    app_main.app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestingSession, tmp_path
    finally:
        app_main.app.dependency_overrides.clear()
        engine.dispose()


def _create_user_and_login(tc: TestClient, SessionLocal, name: str, email: str) -> tuple[User, str]:
    db = SessionLocal()
    user = User(name=name, email=email, password_hash=hash_password("StrongPass123!"))
    db.add(user)
    db.commit()
    db.refresh(user)
    db.close()

    resp = tc.post("/auth/login", json={"email": email, "password": "StrongPass123!"})
    assert resp.status_code == 200
    csrf = resp.cookies.get("autolease_csrf") or tc.cookies.get("autolease_csrf") or ""
    assert csrf
    return user, csrf


def _seed_document(SessionLocal, user_id: uuid.UUID, filename: str = "lease_a.pdf") -> Document:
    db = SessionLocal()
    doc = create_document_with_extraction(
        db,
        user_id=user_id,
        filename=filename,
        file_type="pdf",
        processing_status="success",
        page_count=1,
        extraction_method="pymupdf",
        extracted_text="Sample lease text",
        structured_data={"Monthly Payment": "$400/month"},
        risk_data={"Monthly Payment": 400},
        structured_fields={},
        warnings=[],
        extraction_attempts=1,
        pages=[PageExtraction(page_number=1, text="Sample lease text", method="pymupdf", char_count=17)],
    )
    save_risk_report(
        db,
        document_id=doc.id,
        risk_result={
            "risk_score": 20,
            "risk_level": "Low",
            "breakdown": {},
            "missing_fields": [],
            "notes": ["Low risk"],
        },
    )
    db.close()
    return doc


def test_authenticated_owner_can_delete_own_document_and_cascade(delete_env):
    SessionLocal, _ = delete_env
    tc = TestClient(app_main.app)
    user, csrf = _create_user_and_login(tc, SessionLocal, "Alice", "alice-del@example.com")
    doc = _seed_document(SessionLocal, user.id, "alice_lease.pdf")

    resp = tc.delete(f"/documents/{doc.id}", headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["deleted_document_id"] == str(doc.id)

    # Confirm document and cascaded children are gone
    db = SessionLocal()
    assert db.scalar(select(Document).where(Document.id == doc.id)) is None
    assert db.scalar(select(Extraction).where(Extraction.document_id == doc.id)) is None
    assert db.scalar(select(DocumentPage).where(DocumentPage.document_id == doc.id)) is None
    assert db.scalar(select(RiskReport).where(RiskReport.document_id == doc.id)) is None
    db.close()

    # Confirm GET /documents/ no longer returns it
    hist = tc.get("/documents/")
    assert hist.status_code == 200
    assert hist.json()["count"] == 0


def test_unauthenticated_delete_rejected(delete_env):
    SessionLocal, _ = delete_env
    tc = TestClient(app_main.app)
    fake_id = uuid.uuid4()
    resp = tc.delete(f"/documents/{fake_id}")
    assert resp.status_code == 401


def test_csrf_required_for_delete(delete_env):
    SessionLocal, _ = delete_env
    tc = TestClient(app_main.app)
    user, _ = _create_user_and_login(tc, SessionLocal, "Alice", "alice-csrf@example.com")
    doc = _seed_document(SessionLocal, user.id)

    resp = tc.delete(f"/documents/{doc.id}")
    assert resp.status_code == 403


def test_cross_user_delete_returns_404_and_preserves_document(delete_env):
    SessionLocal, _ = delete_env
    tc_a = TestClient(app_main.app)
    tc_b = TestClient(app_main.app)
    user_a, _ = _create_user_and_login(tc_a, SessionLocal, "Alice", "alice-own@example.com")
    _, csrf_b = _create_user_and_login(tc_b, SessionLocal, "Bob", "bob-own@example.com")
    doc_a = _seed_document(SessionLocal, user_a.id, "private_alice.pdf")

    resp = tc_b.delete(f"/documents/{doc_a.id}", headers={"X-CSRF-Token": csrf_b})
    assert resp.status_code == 404

    db = SessionLocal()
    assert db.scalar(select(Document).where(Document.id == doc_a.id)) is not None
    db.close()


def test_nonexistent_and_invalid_uuid_delete(delete_env):
    SessionLocal, _ = delete_env
    tc = TestClient(app_main.app)
    _, csrf = _create_user_and_login(tc, SessionLocal, "Alice", "alice-404@example.com")

    r_missing = tc.delete(f"/documents/{uuid.uuid4()}", headers={"X-CSRF-Token": csrf})
    assert r_missing.status_code == 404

    r_bad = tc.delete("/documents/not-a-uuid", headers={"X-CSRF-Token": csrf})
    assert r_bad.status_code == 400


def test_managed_storage_file_cleanup_and_path_traversal_protection(delete_env):
    SessionLocal, tmp_path = delete_env
    managed_dir = tmp_path / "managed_uploads"
    managed_dir.mkdir()
    outside_file = tmp_path / "outside_secret.txt"
    outside_file.write_text("do not delete", encoding="utf-8")

    stored_file = managed_dir / "lease_stored.pdf"
    stored_file.write_bytes(b"%PDF-1.4 sample")

    # 1. Valid file inside managed storage is removed
    assert _safe_remove_managed_file("lease_stored.pdf", managed_dir) is True
    assert not stored_file.exists()

    # 2. Missing file is handled safely without raising
    assert _safe_remove_managed_file("already_missing.pdf", managed_dir) is False

    # 3. Path traversal outside managed_dir is blocked
    assert _safe_remove_managed_file("../outside_secret.txt", managed_dir) is False
    assert outside_file.exists()

    # 4. Repository delete works even when storage file is missing
    db = SessionLocal()
    user = User(name="Repo User", email="repo@example.com", password_hash=hash_password("StrongPass123!"))
    db.add(user)
    db.commit()
    db.refresh(user)
    db.close()

    doc = _seed_document(SessionLocal, user.id, "missing_storage.pdf")
    db = SessionLocal()
    assert delete_document_by_id(db, document_id=doc.id, user_id=user.id, storage_dir=managed_dir) is True
    db.close()
