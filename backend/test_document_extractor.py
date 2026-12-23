"""
Automated pytest suite for the AutoLease document extraction pipeline.

Uses real PyMuPDF-generated in-memory PDFs and images plus lightweight fake OCR
readers so tests run locally with zero paid API calls or heavy model downloads.
"""

from __future__ import annotations

import json
import sys
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf  # PyMuPDF
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import main as app_main
from services.document_extractor import (
    DocumentExtractionResult,
    DocumentValidationError,
    extract_document,
    validate_document_upload,
)


# ---------------------------------------------------------------------------
# Helpers / Fixtures
# ---------------------------------------------------------------------------

def _make_text_pdf(pages: list[str], encrypt_password: str | None = None) -> bytes:
    """Create a real in-memory PDF with the provided text on each page."""
    doc = pymupdf.open()
    for content in pages:
        page = doc.new_page()
        if content:
            page.insert_text((72, 72), content, fontsize=12)
    save_kwargs = {}
    if encrypt_password:
        save_kwargs = {
            "encryption": pymupdf.PDF_ENCRYPT_AES_256,
            "user_pw": encrypt_password,
            "owner_pw": encrypt_password,
        }
    pdf_bytes = doc.tobytes(**save_kwargs)
    doc.close()
    return pdf_bytes


def _make_png_bytes(text: str = "Lease Test") -> bytes:
    """Create a real in-memory PNG image."""
    img = Image.new("RGB", (400, 120), color="white")
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), text, fill="black")
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeOCRReader:
    """Deterministic fake RapidOCR callable returning RapidOCROutput-like objects or tuples."""

    def __init__(self, responses: list[object]):
        self._responses = list(responses)
        self.call_count = 0

    def __call__(self, _source):
        self.call_count += 1
        if not self._responses:
            return SimpleNamespace(txts=None, scores=None)
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


# ---------------------------------------------------------------------------
# Unit tests: validation & magic-byte detection
# ---------------------------------------------------------------------------

def test_empty_file_rejected():
    with pytest.raises(DocumentValidationError) as exc_info:
        validate_document_upload(b"", "empty.pdf", "application/pdf")
    assert exc_info.value.status_code == 400


def test_oversized_file_rejected():
    pdf_bytes = _make_text_pdf(["Small text"])
    with pytest.raises(DocumentValidationError) as exc_info:
        validate_document_upload(pdf_bytes, "big.pdf", "application/pdf", max_bytes=10)
    assert exc_info.value.status_code == 413


def test_unsupported_extension_and_mime_rejected():
    with pytest.raises(DocumentValidationError) as exc_info:
        validate_document_upload(b"hello world", "notes.txt", "text/plain")
    assert exc_info.value.status_code == 415


def test_spoofed_pdf_mime_rejected():
    # Plain text pretending to be a PDF
    with pytest.raises(DocumentValidationError) as exc_info:
        validate_document_upload(b"not really a pdf", "fake.pdf", "application/pdf")
    assert exc_info.value.status_code == 415


def test_mismatched_extension_and_content_rejected():
    png_bytes = _make_png_bytes()
    with pytest.raises(DocumentValidationError) as exc_info:
        validate_document_upload(png_bytes, "actually_image.pdf", "image/png")
    assert exc_info.value.status_code == 400


# ---------------------------------------------------------------------------
# Unit tests: PDF extraction (text, multi-page, scanned, mixed, corrupt, encrypted)
# ---------------------------------------------------------------------------

def test_text_based_pdf_extraction():
    lease_text = (
        "Car Lease Agreement\n"
        "Agreement Number: CLA-2026-1001\n"
        "Monthly Payment: $450/month\n"
        "Allowed Mileage: 36,000 miles\n"
    )
    pdf_bytes = _make_text_pdf([lease_text])
    result = extract_document(pdf_bytes, "lease.pdf", "application/pdf")

    assert isinstance(result, DocumentExtractionResult)
    assert result.status == "success"
    assert result.file_type == "pdf"
    assert result.page_count == 1
    assert result.extraction_method == "pymupdf"
    assert "CLA-2026-1001" in result.extracted_text
    assert result.pages[0].page_number == 1
    assert result.pages[0].ocr_applied is False
    assert result.pages[0].ocr_confidence is None


def test_multipage_pdf_preserves_page_numbers():
    pdf_bytes = _make_text_pdf([
        "Page one contains Lessor and Lessee details and vehicle VIN information.",
        "Page two specifies Monthly Payment of $450 and Tenure of 36 months.",
        "Page three covers Early Termination Fee and Excess Mileage Fee clauses.",
    ])
    result = extract_document(pdf_bytes, "multipage.pdf", "application/pdf")

    assert result.status == "success"
    assert result.page_count == 3
    assert [p.page_number for p in result.pages] == [1, 2, 3]
    assert "--- Page 1 ---" in result.extracted_text
    assert "--- Page 2 ---" in result.extracted_text
    assert "--- Page 3 ---" in result.extracted_text
    assert "Monthly Payment" in result.pages[1].text


def test_scanned_pdf_triggers_ocr_and_reports_real_confidence():
    # Empty text layer simulates a scanned page
    pdf_bytes = _make_text_pdf([""])
    fake_reader = FakeOCRReader([
        [([[0, 0], [10, 0], [10, 10], [0, 10]], "Scanned Lease Agreement Monthly Payment $500", 0.92)]
    ])

    result = extract_document(
        pdf_bytes,
        "scanned.pdf",
        "application/pdf",
        ocr_reader_fn=lambda: fake_reader,
    )

    assert result.status == "success"
    assert result.extraction_method == "rapidocr"
    assert result.pages[0].ocr_applied is True
    assert result.pages[0].ocr_confidence == 0.92
    assert "Scanned Lease Agreement" in result.extracted_text
    assert fake_reader.call_count == 1


def test_mixed_pdf_uses_pymupdf_and_rapidocr():
    pdf_bytes = _make_text_pdf([
        "Page one has plenty of embedded selectable text for the car lease contract.",
        "",  # Simulated scanned second page
    ])
    fake_reader = FakeOCRReader([
        [([[0, 0], [10, 0], [10, 10], [0, 10]], "Scanned page two early termination clause details", 0.87)]
    ])

    result = extract_document(
        pdf_bytes,
        "mixed.pdf",
        "application/pdf",
        ocr_reader_fn=lambda: fake_reader,
    )

    assert result.status == "success"
    assert result.page_count == 2
    assert result.extraction_method == "pymupdf+rapidocr"
    assert result.pages[0].method == "pymupdf"
    assert result.pages[0].ocr_applied is False
    assert result.pages[1].method == "rapidocr"
    assert result.pages[1].ocr_applied is True
    assert result.pages[1].ocr_confidence == 0.87


def test_empty_scanned_pdf_returns_empty_status():
    pdf_bytes = _make_text_pdf([""])
    fake_reader = FakeOCRReader([[], []])

    result = extract_document(
        pdf_bytes,
        "blank.pdf",
        "application/pdf",
        ocr_reader_fn=lambda: fake_reader,
    )

    assert result.status == "empty"
    assert result.extracted_text == ""
    assert len(result.warnings) >= 1


def test_corrupt_pdf_raises_422():
    corrupt_bytes = b"%PDF-1.4\nthis is definitely corrupted binary content\x00\xff"
    with pytest.raises(DocumentValidationError) as exc_info:
        extract_document(corrupt_bytes, "corrupt.pdf", "application/pdf")
    assert exc_info.value.status_code == 422


def test_encrypted_pdf_raises_422():
    encrypted_bytes = _make_text_pdf(["Secret lease terms"], encrypt_password="secret")
    with pytest.raises(DocumentValidationError) as exc_info:
        extract_document(encrypted_bytes, "locked.pdf", "application/pdf")
    assert exc_info.value.status_code == 422


# ---------------------------------------------------------------------------
# Unit tests: image OCR & preprocessing retry
# ---------------------------------------------------------------------------

def test_image_ocr_reports_real_confidence_only():
    png_bytes = _make_png_bytes("AutoLease Sample")
    fake_reader = FakeOCRReader([
        [
            ([[0, 0], [10, 0], [10, 10], [0, 10]], "AutoLease Sample Agreement", 0.90),
            ([[0, 12], [10, 12], [10, 22], [0, 22]], "Monthly Payment $420", 0.80),
        ]
    ])
    result = extract_document(
        png_bytes,
        "scan.png",
        "image/png",
        ocr_reader_fn=lambda: fake_reader,
    )

    assert result.status == "success"
    assert result.file_type == "image"
    assert result.page_count == 1
    assert result.extraction_method == "rapidocr"
    assert result.pages[0].ocr_applied is True
    assert result.pages[0].ocr_confidence == 0.85


def test_image_ocr_does_not_invent_confidence():
    png_bytes = _make_png_bytes()
    # Strings without confidence score -> ocr_confidence must remain None
    fake_reader = FakeOCRReader([["Detected text without confidence metadata"]])

    result = extract_document(
        png_bytes,
        "noconf.png",
        "image/png",
        ocr_reader_fn=lambda: fake_reader,
    )

    assert result.status == "success"
    assert result.pages[0].ocr_confidence is None


def test_image_ocr_retries_with_opencv_when_sparse():
    png_bytes = _make_png_bytes("Tiny")
    fake_reader = FakeOCRReader([
        [([[0, 0], [5, 0], [5, 5], [0, 5]], "Hi", 0.30)],  # Sparse first pass
        [([[0, 0], [10, 0], [10, 10], [0, 10]], "Monthly Payment $499.00 per month", 0.88)],
    ])

    result = extract_document(
        png_bytes,
        "low_contrast.png",
        "image/png",
        ocr_reader_fn=lambda: fake_reader,
    )

    assert result.status == "success"
    assert result.extraction_method == "rapidocr+opencv"
    assert "Monthly Payment" in result.extracted_text
    assert result.pages[0].ocr_confidence == 0.88
    assert fake_reader.call_count == 2


# ---------------------------------------------------------------------------
# Fallback behavior tests
# ---------------------------------------------------------------------------

def test_docling_unavailable_falls_back_to_pymupdf():
    pdf_bytes = _make_text_pdf(["Fallback verification text for Docling disabled or missing."])
    with patch("services.document_extractor._extract_pdf_with_docling", return_value=None):
        result = extract_document(
            pdf_bytes,
            "doc.pdf",
            "application/pdf",
            enable_docling=True,
        )
    assert result.status == "success"
    assert result.extraction_method == "pymupdf"


def test_pymupdf_unavailable_falls_back_to_pypdf():
    pdf_bytes = _make_text_pdf(["Fallback verification text for pypdf extractor."])
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "pymupdf":
            raise ImportError("Simulated missing PyMuPDF")
        return real_import(name, *args, **kwargs)

    with patch("builtins.__import__", side_effect=fake_import):
        saved_mod = sys.modules.pop("pymupdf", None)
        try:
            result = extract_document(pdf_bytes, "fallback.pdf", "application/pdf")
        finally:
            if saved_mod is not None:
                sys.modules["pymupdf"] = saved_mod

    assert result.status == "success"
    assert result.extraction_method == "pypdf"
    assert "pypdf extractor" in result.extracted_text


# ---------------------------------------------------------------------------
# FastAPI /extract-lease/ endpoint integration tests
# ---------------------------------------------------------------------------

def test_api_rejects_unsupported_file_with_415():
    from unittest.mock import MagicMock
    from db.database import get_db
    from services.auth_service import require_authenticated_user

    app_main.app.dependency_overrides[get_db] = lambda: MagicMock()
    app_main.app.dependency_overrides[require_authenticated_user] = lambda: SimpleNamespace(id="test-user")
    try:
        client = TestClient(app_main.app)
        response = client.post(
            "/extract-lease/",
            files={"file": ("notes.txt", b"plain text", "text/plain")},
        )
    finally:
        app_main.app.dependency_overrides.clear()
    assert response.status_code == 415
    body = response.json()
    assert body["status"] == "error"


def test_api_rejects_corrupt_pdf_with_422():
    from unittest.mock import MagicMock
    from db.database import get_db
    from services.auth_service import require_authenticated_user

    app_main.app.dependency_overrides[get_db] = lambda: MagicMock()
    app_main.app.dependency_overrides[require_authenticated_user] = lambda: SimpleNamespace(id="test-user")
    try:
        client = TestClient(app_main.app)
        response = client.post(
            "/extract-lease/",
            files={"file": ("bad.pdf", b"%PDF-1.4 corrupted bytes", "application/pdf")},
        )
    finally:
        app_main.app.dependency_overrides.clear()
    assert response.status_code == 422
    assert response.json()["status"] == "error"


def test_api_rejects_oversized_file_with_413(monkeypatch):
    from unittest.mock import MagicMock
    from db.database import get_db
    from services.auth_service import require_authenticated_user

    monkeypatch.setenv("MAX_UPLOAD_SIZE_MB", "0.0001")  # ~100 bytes
    app_main.app.dependency_overrides[get_db] = lambda: MagicMock()
    app_main.app.dependency_overrides[require_authenticated_user] = lambda: SimpleNamespace(id="test-user")
    try:
        client = TestClient(app_main.app)
        pdf_bytes = _make_text_pdf(["Oversized test PDF content " * 20])
        response = client.post(
            "/extract-lease/",
            files={"file": ("huge.pdf", pdf_bytes, "application/pdf")},
        )
    finally:
        app_main.app.dependency_overrides.clear()
    assert response.status_code == 413
    assert response.json()["status"] == "error"


def test_api_extract_lease_preserves_response_contract(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from db.database import Base, get_db
    from db.models import User
    from services.auth_service import hash_password, require_authenticated_user

    db_file = tmp_path / "test_extract_api.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    TestingSessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)

    seed_db = TestingSessionLocal()
    test_user = User(name="Test User", email="tester@example.com", password_hash=hash_password("TestPass1!"))
    seed_db.add(test_user)
    seed_db.commit()
    seed_db.refresh(test_user)
    seed_db.close()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    pdf_bytes = _make_text_pdf([
        "Car Lease Agreement\nAgreement Number: CLA-999\nMonthly Payment: $450/month\n"
    ])
    mocked_llm_json = {
        "Agreement Number": "CLA-999",
        "Monthly Payment": "$450/month",
    }
    fake_completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(mocked_llm_json)))]
    )

    app_main.app.dependency_overrides[get_db] = override_get_db
    app_main.app.dependency_overrides[require_authenticated_user] = lambda: test_user
    try:
        client = TestClient(app_main.app)
        with patch.object(app_main.client.chat.completions, "create", return_value=fake_completion):
            response = client.post(
                "/extract-lease/",
                files={"file": ("lease.pdf", pdf_bytes, "application/pdf")},
            )
    finally:
        app_main.app.dependency_overrides.clear()
        engine.dispose()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert "document_id" in body and len(body["document_id"]) == 36
    assert body["raw_text_stored"] is True
    assert body["data"]["Agreement Number"] == "CLA-999"
    assert body["data"]["Monthly Payment"] == "$450/month"
    assert body["data"]["Early Termination Fee"] is None
    assert len(body["data"]) == 25
    assert body["structured_fields"]["agreement_number"]["source_page"] == 1
    assert body["structured_fields"]["monthly_payment"]["source_page"] == 1
    assert body["extraction"]["file_type"] == "pdf"
    assert body["extraction"]["page_count"] == 1
    assert body["extraction"]["extraction_method"] == "pymupdf"


def test_rapidocr_singleton_reused_across_requests():
    from services import document_extractor as de

    de._ocr_reader = None
    r1 = de._get_ocr_reader()
    r2 = de._get_ocr_reader()
    assert r1 is r2


def test_rapidocr_exception_handled_safely():
    png_bytes = _make_png_bytes("Error test")
    failing_reader = FakeOCRReader([RuntimeError("Simulated OCR crash"), RuntimeError("Retry crash")])
    result = extract_document(
        png_bytes,
        "err.png",
        "image/png",
        ocr_reader_fn=lambda: failing_reader,
    )
    assert result.status == "empty"
    assert result.extracted_text == ""
    assert any("OCR failed" in w for w in result.warnings)


def test_rapidocr_real_synthetic_lease_image_extraction():
    from io import BytesIO
    import os
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (900, 420), "white")
    draw = ImageDraw.Draw(img)
    font_path = "C:\\Windows\\Fonts\\arial.ttf"
    font = ImageFont.truetype(font_path, 26) if os.path.exists(font_path) else ImageFont.load_default()
    lines = [
        "VEHICLE LEASE AGREEMENT",
        "VIN: 1HGBH41JXMN109186",
        "Monthly Payment: $389.00/month",
        "Lease Term: 36 months",
    ]
    y = 40
    for ln in lines:
        draw.text((40, y), ln, fill="black", font=font)
        y += 70
    buf = BytesIO()
    img.save(buf, format="PNG")

    result = extract_document(buf.getvalue(), "synthetic_lease.png", "image/png")
    assert result.status == "success"
    assert result.extraction_method in {"rapidocr", "rapidocr+opencv"}
    assert "1HGBH41JXMN109186" in result.extracted_text
    assert "$389.00" in result.extracted_text
    assert "36 months" in result.extracted_text
    assert result.pages[0].ocr_confidence is not None
