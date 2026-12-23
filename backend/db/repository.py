"""
Transaction-safe repository functions for AutoLease database operations.
"""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from db.models import Document, DocumentPage, Extraction, RiskReport


def create_document_with_extraction(
    db: Session,
    *,
    user_id: Optional[uuid.UUID],
    filename: str,
    file_type: str,
    processing_status: str,
    page_count: int,
    extraction_method: str,
    extracted_text: str,
    structured_data: Dict[str, Any],
    risk_data: Optional[Dict[str, Any]],
    structured_fields: Dict[str, Any],
    warnings: List[str],
    extraction_attempts: int,
    pages: Sequence[Any],
) -> Document:
    """Persist Document (owned by user_id), Extraction, and DocumentPage rows atomically."""
    document = Document(
        user_id=user_id,
        filename=filename,
        file_type=file_type,
        processing_status=processing_status,
        page_count=page_count,
        extraction_method=extraction_method,
    )
    db.add(document)
    db.flush()  # Populate document.id before inserting child records

    extraction = Extraction(
        document_id=document.id,
        extracted_text=extracted_text,
        structured_data=structured_data,
        risk_data=risk_data,
        structured_fields=structured_fields,
        warnings=list(warnings),
        extraction_attempts=max(1, int(extraction_attempts)),
    )
    db.add(extraction)

    for page in pages:
        db.add(
            DocumentPage(
                document_id=document.id,
                page_number=int(page.page_number),
                extracted_text=page.text or "",
                extraction_method=page.method or "none",
                ocr_applied=bool(page.ocr_applied),
                ocr_confidence=page.ocr_confidence,
                warnings=list(page.warnings or []),
            )
        )

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(document)
    return document


def list_documents(
    db: Session,
    limit: int = 50,
    offset: int = 0,
    user_id: Optional[uuid.UUID] = None,
) -> List[Document]:
    """Return saved documents owned by user_id, ordered newest first."""
    stmt = select(Document)
    if user_id is not None:
        stmt = stmt.where(Document.user_id == user_id)
    stmt = (
        stmt.order_by(desc(Document.upload_date))
        .limit(max(1, min(limit, 200)))
        .offset(max(0, offset))
    )
    return list(db.scalars(stmt).all())


def get_document_by_id(
    db: Session,
    document_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[Document]:
    """Return a Document owned by user_id with extraction, pages, and risk_reports loaded."""
    stmt = (
        select(Document)
        .options(
            selectinload(Document.extraction),
            selectinload(Document.pages),
            selectinload(Document.risk_reports),
        )
        .where(Document.id == document_id)
    )
    if user_id is not None:
        stmt = stmt.where(Document.user_id == user_id)
    return db.scalars(stmt).first()


def get_latest_document(
    db: Session,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[Document]:
    """Return the most recently uploaded Document owned by user_id."""
    stmt = select(Document).options(
        selectinload(Document.extraction),
        selectinload(Document.pages),
        selectinload(Document.risk_reports),
    )
    if user_id is not None:
        stmt = stmt.where(Document.user_id == user_id)
    stmt = stmt.order_by(desc(Document.upload_date)).limit(1)
    return db.scalars(stmt).first()


def get_extraction_by_document_id(
    db: Session,
    document_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[Extraction]:
    stmt = select(Extraction).where(Extraction.document_id == document_id)
    if user_id is not None:
        stmt = stmt.join(Document, Extraction.document_id == Document.id).where(
            Document.user_id == user_id
        )
    return db.scalars(stmt).first()


def save_risk_report(
    db: Session,
    *,
    document_id: uuid.UUID,
    risk_result: Dict[str, Any],
) -> RiskReport:
    """Persist a RiskReport linked to the specified document."""
    raw_notes = risk_result.get("notes", "")
    if isinstance(raw_notes, list):
        notes_list = [str(line) for line in raw_notes if str(line).strip()]
    else:
        notes_list = [line.strip() for line in str(raw_notes).splitlines() if line.strip()]

    report = RiskReport(
        document_id=document_id,
        risk_score=int(risk_result["risk_score"]),
        risk_level=str(risk_result["risk_level"]),
        breakdown=dict(risk_result.get("breakdown") or {}),
        missing_fields=list(risk_result.get("missing_fields") or []),
        notes=notes_list,
    )
    db.add(report)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(report)
    return report


def get_latest_risk_report(
    db: Session,
    document_id: uuid.UUID,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[RiskReport]:
    stmt = select(RiskReport).where(RiskReport.document_id == document_id)
    if user_id is not None:
        stmt = stmt.join(Document, RiskReport.document_id == Document.id).where(
            Document.user_id == user_id
        )
    stmt = stmt.order_by(desc(RiskReport.created_at)).limit(1)
    return db.scalars(stmt).first()


def _safe_remove_managed_file(file_ref: Optional[str], storage_dir: Optional[Path]) -> bool:
    """
    Safely delete a stored file only if it resolves inside `storage_dir`.
    Prevents path traversal and ignores missing files safely.
    """
    if not file_ref or storage_dir is None:
        return False
    try:
        base_dir = Path(storage_dir).resolve(strict=False)
        candidate = (base_dir / file_ref).resolve(strict=False)
        candidate.relative_to(base_dir)
    except (OSError, ValueError, RuntimeError):
        return False

    if not candidate.exists() or not candidate.is_file():
        return False
    try:
        candidate.unlink()
        return True
    except OSError as exc:
        logging.getLogger(__name__).warning("Failed to remove managed document file: %s", type(exc).__name__)
        return False


def delete_document_by_id(
    db: Session,
    *,
    document_id: uuid.UUID,
    user_id: uuid.UUID,
    storage_dir: Optional[Path] = None,
) -> Optional[bool]:
    """
    Delete a Document owned by user_id (cascading Extraction, DocumentPage, and RiskReport)
    and safely remove any managed storage file if present.

    Returns:
        True if deleted, None if document not found / not owned by user_id.
    """
    doc = get_document_by_id(db, document_id, user_id=user_id)
    if doc is None:
        return None

    stored_path = getattr(doc, "file_path", None)
    managed_root = storage_dir
    if managed_root is None:
        env_dir = os.getenv("UPLOAD_STORAGE_DIR", "").strip()
        if env_dir:
            managed_root = Path(env_dir)

    try:
        db.delete(doc)
        db.commit()
    except Exception:
        db.rollback()
        raise

    if stored_path and managed_root is not None:
        _safe_remove_managed_file(str(stored_path), managed_root)

    return True
