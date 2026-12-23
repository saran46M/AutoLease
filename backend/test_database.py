"""
Automated pytest suite for Stage 2 Task 4: Database persistence & Document History APIs.

Uses an isolated temporary SQLite database per test so the user's real PostgreSQL
database is never touched and zero paid API calls are made.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import main as app_main
from db.database import Base, get_db
from db.models import Document, DocumentPage, Extraction, RiskReport, User
from db.repository import (
    create_document_with_extraction,
    get_document_by_id,
    get_latest_risk_report,
    list_documents,
    save_risk_report,
)
from risk_scorer import LeaseRiskScorer
from services.auth_service import hash_password, require_authenticated_user
from services.document_extractor import PageExtraction


@pytest.fixture()
def isolated_db(tmp_path):
    """Provide an isolated SQLite database session factory with FK enforcement."""
    db_file = tmp_path / "test_autolease.db"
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

    yield engine, TestingSessionLocal, _override_get_db
    engine.dispose()


def _make_pdf(text_pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for content in text_pages:
        page = doc.new_page()
        page.insert_text((72, 72), content, fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def _sample_pages() -> list[PageExtraction]:
    return [
        PageExtraction(page_number=1, text="Page 1 lessor details", method="pymupdf", char_count=21),
        PageExtraction(page_number=2, text="Page 2 scanned terms", method="rapidocr", char_count=20, ocr_applied=True, ocr_confidence=0.91),
    ]


def test_database_connection_and_schema(isolated_db):
    engine, _, _ = isolated_db
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar() == 1
        tables = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'")).fetchall()
        }
    assert {"documents", "extractions", "document_pages", "risk_reports"}.issubset(tables)


def test_create_document_extraction_pages_and_risk_report(isolated_db):
    _, SessionMaker, _ = isolated_db
    db = SessionMaker()
    try:
        doc = create_document_with_extraction(
            db,
            user_id=None,
            filename="camry_lease.pdf",
            file_type="pdf",
            processing_status="success",
            page_count=2,
            extraction_method="pymupdf+rapidocr",
            extracted_text="Full lease text",
            structured_data={"Monthly Payment": "$450/month", "Allowed Mileage": "12000 miles/year"},
            risk_data={
                "Monthly Payment": "450",
                "Allowed Mileage": "36000",
                "Excess Mileage Fee": "0.25",
                "Early Termination Fee": "5000",
                "Interest Rate": "4.5",
                "Tenure": "36 months",
            },
            structured_fields={"monthly_payment": {"value": 450, "unit": "USD/month", "status": "valid"}},
            warnings=["Page 2 used OCR."],
            extraction_attempts=1,
            pages=_sample_pages(),
        )
        risk_result = LeaseRiskScorer.calculate_lease_risk(doc.extraction.risk_data)
        report = save_risk_report(db, document_id=doc.id, risk_result=risk_result)

        fetched = get_document_by_id(db, doc.id)
        assert fetched is not None
        assert fetched.filename == "camry_lease.pdf"
        assert fetched.extraction is not None
        assert fetched.extraction.structured_data["Monthly Payment"] == "$450/month"
        assert len(fetched.pages) == 2
        assert fetched.pages[0].page_number == 1
        assert fetched.pages[1].ocr_applied is True
        assert fetched.pages[1].ocr_confidence == 0.91

        latest_risk = get_latest_risk_report(db, doc.id)
        assert latest_risk is not None
        assert latest_risk.id == report.id
        assert latest_risk.risk_score == risk_result["risk_score"]
        assert latest_risk.risk_level == "Medium"
    finally:
        db.close()


def test_foreign_key_and_unique_constraints(isolated_db):
    _, SessionMaker, _ = isolated_db
    db = SessionMaker()
    try:
        # Inserting extraction referencing non-existent document must fail
        db.add(
            Extraction(
                document_id=uuid.uuid4(),
                extracted_text="orphan",
                structured_data={},
                structured_fields={},
                warnings=[],
                extraction_attempts=1,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Duplicate page number for same document must fail
        doc = Document(filename="dup.pdf", file_type="pdf", page_count=1, extraction_method="pymupdf")
        db.add(doc)
        db.flush()
        db.add(DocumentPage(document_id=doc.id, page_number=1, extracted_text="a", extraction_method="pymupdf"))
        db.add(DocumentPage(document_id=doc.id, page_number=1, extracted_text="b", extraction_method="pymupdf"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.close()


def test_multiple_document_isolation_and_history_apis(isolated_db):
    _, SessionMaker, override_get_db = isolated_db
    seed_db = SessionMaker()
    owner = User(name="Owner User", email="owner@example.com", password_hash=hash_password("OwnerPass1!"))
    seed_db.add(owner)
    seed_db.commit()
    seed_db.refresh(owner)
    seed_db.close()

    app_main.app.dependency_overrides[get_db] = override_get_db
    app_main.app.dependency_overrides[require_authenticated_user] = lambda: owner
    try:
        client = TestClient(app_main.app)

        doc1_llm = {
            "Agreement Number": "DOC-1",
            "Monthly Payment": "$290/month",
            "Allowed Mileage": "18,000 miles/year",
            "Excess Mileage Fee": "$0.10/mile",
            "Early Termination Fee": "$1,500",
            "Interest Rate": "2.5%",
            "Tenure": "36 months",
        }
        doc2_llm = {
            "Agreement Number": "DOC-2",
            "Monthly Payment": "$900/month",
            "Allowed Mileage": "8,000 miles/year",
            "Excess Mileage Fee": "$0.50/mile",
            "Early Termination Fee": "$12,000",
            "Interest Rate": "12%",
            "Tenure": "36 months",
        }

        resp1_mock = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(doc1_llm)))])
        resp2_mock = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(doc2_llm)))])

        with patch.object(app_main.client.chat.completions, "create", return_value=resp1_mock):
            r1 = client.post("/extract-lease/", files={"file": ("low.pdf", _make_pdf(["Low risk car lease agreement document DOC-1 with complete selectable text."]), "application/pdf")})
        with patch.object(app_main.client.chat.completions, "create", return_value=resp2_mock):
            r2 = client.post("/extract-lease/", files={"file": ("critical.pdf", _make_pdf(["Critical risk car lease agreement document DOC-2 with complete selectable text."]), "application/pdf")})

        assert r1.status_code == 200 and r2.status_code == 200
        id1 = r1.json()["document_id"]
        id2 = r2.json()["document_id"]
        assert id1 != id2

        # Calculate risk separately for each document_id
        risk1 = client.post(f"/calculate-risk/?document_id={id1}").json()
        risk2 = client.post(f"/calculate-risk/?document_id={id2}").json()
        assert risk1["document_id"] == id1 and risk1["risk_level"] == "Low"
        assert risk2["document_id"] == id2 and risk2["risk_level"] == "Critical"

        # History endpoints
        list_resp = client.get("/documents/")
        assert list_resp.status_code == 200
        assert list_resp.json()["count"] == 2

        detail1 = client.get(f"/documents/{id1}")
        assert detail1.status_code == 200
        assert detail1.json()["document"]["filename"] == "low.pdf"

        ext1 = client.get(f"/documents/{id1}/extraction")
        assert ext1.status_code == 200
        assert ext1.json()["extraction"]["structured_data"]["Agreement Number"] == "DOC-1"

        ext2 = client.get(f"/documents/{id2}/extraction")
        assert ext2.status_code == 200
        assert ext2.json()["extraction"]["structured_data"]["Agreement Number"] == "DOC-2"

        saved_risk1 = client.get(f"/documents/{id1}/risk")
        assert saved_risk1.status_code == 200
        assert saved_risk1.json()["risk_report"]["risk_level"] == "Low"

        saved_risk2 = client.get(f"/documents/{id2}/risk")
        assert saved_risk2.status_code == 200
        assert saved_risk2.json()["risk_report"]["risk_level"] == "Critical"

        # Missing & invalid UUID handling
        missing_id = str(uuid.uuid4())
        assert client.get(f"/documents/{missing_id}").status_code == 404
        assert client.get(f"/documents/{missing_id}/extraction").status_code == 404
        assert client.get(f"/documents/{missing_id}/risk").status_code == 404
        assert client.post(f"/calculate-risk/?document_id={missing_id}").status_code == 404
        assert client.get("/documents/not-a-uuid").status_code == 400
    finally:
        app_main.app.dependency_overrides.clear()
