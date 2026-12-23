"""
Modular document extraction service for AutoLease.

Extraction strategy (local, free, open-source, hardware-aware):
1. Validate file size, extension, declared MIME type, and actual magic bytes.
2. For images: run RapidOCR (ONNX Runtime CPU, with real confidence scores) and
   retry with OpenCV preprocessing if extracted text is sparse.
3. For PDFs:
   - Optionally use Docling when explicitly enabled and installed
     (ENABLE_DOCLING=true) for rich headings/paragraphs/table structure.
   - Use PyMuPDF (fitz) for fast text extraction, reading order, lightweight
     table detection, and rendering only scanned/sparse pages to images for OCR.
   - Fall back to pypdf if PyMuPDF is unavailable or fails unexpectedly.
4. Return a Pydantic-validated DocumentExtractionResult preserving page numbers,
   tables, extraction methods, warnings, and errors.

Designed for 16 GB RAM / 4 GB VRAM laptops:
- Loads at most one RapidOCR reader lazily (ONNX Runtime CPUExecutionProvider).
- Renders scanned PDF pages one at a time and frees image buffers immediately.
- Never logs full document contents or secrets.
"""

from __future__ import annotations

import logging
import os
import time
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration (overridable via environment variables)
# ---------------------------------------------------------------------------

DEFAULT_MAX_UPLOAD_MB = 15
DEFAULT_SCANNED_PAGE_MIN_CHARS = 40
DEFAULT_OCR_RENDER_DPI = 200
DEFAULT_IMAGE_MIN_TEXT_CHARS = 25

SUPPORTED_PDF_EXTENSIONS = {".pdf"}
SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"}
SUPPORTED_EXTENSIONS = SUPPORTED_PDF_EXTENSIONS | SUPPORTED_IMAGE_EXTENSIONS

SUPPORTED_PDF_MIME_TYPES = {"application/pdf"}
SUPPORTED_IMAGE_MIME_TYPES = {
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/bmp",
    "image/tiff",
}
SUPPORTED_MIME_TYPES = SUPPORTED_PDF_MIME_TYPES | SUPPORTED_IMAGE_MIME_TYPES

# Singleton lazy RapidOCR reader (avoid loading multiple models at once)
_ocr_reader: Any = None


def get_max_upload_bytes() -> int:
    """Return configurable max upload size in bytes."""
    raw = os.getenv("MAX_UPLOAD_SIZE_MB", str(DEFAULT_MAX_UPLOAD_MB)).strip()
    try:
        mb = float(raw)
        if mb <= 0:
            mb = DEFAULT_MAX_UPLOAD_MB
    except ValueError:
        mb = DEFAULT_MAX_UPLOAD_MB
    return int(mb * 1024 * 1024)


def _get_scanned_min_chars() -> int:
    raw = os.getenv("SCANNED_PAGE_MIN_CHARS", str(DEFAULT_SCANNED_PAGE_MIN_CHARS)).strip()
    try:
        val = int(raw)
        return val if val >= 0 else DEFAULT_SCANNED_PAGE_MIN_CHARS
    except ValueError:
        return DEFAULT_SCANNED_PAGE_MIN_CHARS


def _is_docling_enabled() -> bool:
    return os.getenv("ENABLE_DOCLING", "false").strip().lower() in {"1", "true", "yes"}


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class DocumentValidationError(Exception):
    """Raised when an uploaded document fails validation or cannot be processed."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Pydantic Result Schema
# ---------------------------------------------------------------------------

class ExtractedTable(BaseModel):
    page_number: int
    headers: List[str] = Field(default_factory=list)
    rows: List[List[str]] = Field(default_factory=list)
    source: Literal["docling", "pymupdf"] = "pymupdf"


class StructuredSection(BaseModel):
    page_number: Optional[int] = None
    kind: Literal["heading", "paragraph", "table", "other"] = "paragraph"
    text: str


class PageExtraction(BaseModel):
    page_number: int
    text: str = ""
    method: Literal["pymupdf", "pypdf", "docling", "rapidocr", "none"] = "none"
    char_count: int = 0
    ocr_applied: bool = False
    # Only populated when the OCR engine actually provides confidence values.
    ocr_confidence: Optional[float] = None
    tables: List[ExtractedTable] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class DocumentExtractionResult(BaseModel):
    filename: str
    file_type: Literal["pdf", "image", "unsupported"]
    mime_type: Optional[str] = None
    page_count: int = 0
    extracted_text: str = ""
    pages: List[PageExtraction] = Field(default_factory=list)
    tables: List[ExtractedTable] = Field(default_factory=list)
    sections: List[StructuredSection] = Field(default_factory=list)
    extraction_method: str = "none"
    status: Literal["success", "partial", "empty", "error"] = "error"
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# File Type & Magic-Byte Validation
# ---------------------------------------------------------------------------

def detect_file_kind_from_bytes(file_bytes: bytes) -> Optional[str]:
    """
    Detect actual file format from magic bytes rather than trusting MIME headers.
    Returns 'pdf', 'png', 'jpeg', 'webp', 'bmp', 'tiff', or None if unknown.
    """
    if not file_bytes:
        return None

    # PDF spec permits %PDF- within the first 1024 bytes.
    if b"%PDF-" in file_bytes[:1024]:
        return "pdf"
    if file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if file_bytes.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(file_bytes) >= 12 and file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WEBP":
        return "webp"
    if file_bytes.startswith(b"BM"):
        return "bmp"
    if file_bytes.startswith(b"II*\x00") or file_bytes.startswith(b"MM\x00*"):
        return "tiff"

    return None


def validate_document_upload(
    file_bytes: bytes,
    filename: Optional[str],
    declared_content_type: Optional[str] = None,
    max_bytes: Optional[int] = None,
) -> Tuple[Literal["pdf", "image"], str]:
    """
    Validate size, extension, declared MIME type, and actual magic bytes.

    Returns:
        (canonical_file_type, detected_format) where canonical_file_type is 'pdf' or 'image'.
    Raises:
        DocumentValidationError with an appropriate HTTP status code.
    """
    limit = max_bytes if max_bytes is not None else get_max_upload_bytes()

    if not file_bytes:
        raise DocumentValidationError("Uploaded file is empty.", status_code=400)

    if len(file_bytes) > limit:
        limit_mb = limit / (1024 * 1024)
        raise DocumentValidationError(
            f"File exceeds the maximum allowed size of {limit_mb:.1f} MB.",
            status_code=413,
        )

    ext = Path(filename or "").suffix.lower()
    mime = (declared_content_type or "").strip().lower()

    if ext and ext not in SUPPORTED_EXTENSIONS:
        raise DocumentValidationError(
            "Unsupported file type. Upload a PDF or image (JPEG/PNG/WebP/BMP/TIFF).",
            status_code=415,
        )

    if mime and mime not in SUPPORTED_MIME_TYPES and mime != "application/octet-stream":
        raise DocumentValidationError(
            "Unsupported MIME type. Upload a PDF or image (JPEG/PNG/WebP/BMP/TIFF).",
            status_code=415,
        )

    detected = detect_file_kind_from_bytes(file_bytes)
    if detected is None:
        raise DocumentValidationError(
            "File content does not match a supported PDF or image format.",
            status_code=415,
        )

    canonical_type: Literal["pdf", "image"] = "pdf" if detected == "pdf" else "image"

    # Reject mismatched PDF/image declarations
    if ext:
        ext_is_pdf = ext in SUPPORTED_PDF_EXTENSIONS
        if (canonical_type == "pdf") != ext_is_pdf:
            raise DocumentValidationError(
                "File extension does not match actual file content.",
                status_code=400,
            )

    if mime in SUPPORTED_PDF_MIME_TYPES and canonical_type != "pdf":
        raise DocumentValidationError(
            "Declared MIME type (application/pdf) does not match actual file content.",
            status_code=400,
        )
    if mime in SUPPORTED_IMAGE_MIME_TYPES and canonical_type != "image":
        raise DocumentValidationError(
            "Declared image MIME type does not match actual file content.",
            status_code=400,
        )

    return canonical_type, detected


# ---------------------------------------------------------------------------
# OCR & OpenCV Preprocessing
# ---------------------------------------------------------------------------

def _get_ocr_reader() -> Any:
    """Lazily initialize a single RapidOCR reader using ONNX Runtime CPUExecutionProvider."""
    global _ocr_reader
    if _ocr_reader is None:
        from rapidocr import RapidOCR

        t0 = time.perf_counter()
        _ocr_reader = RapidOCR()
        init_sec = time.perf_counter() - t0
        logger.info(
            "OCR engine initialized (engine=rapidocr, backend=onnxruntime, provider=CPUExecutionProvider, init_sec=%.3f)",
            init_sec,
        )
    return _ocr_reader


def preprocess_image_for_ocr(image_bytes: bytes) -> Optional[Any]:
    """
    Apply lightweight OpenCV preprocessing to improve OCR quality on low-contrast
    or low-resolution scans. Returns a numpy array or None if OpenCV is unavailable.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        logger.warning("OpenCV/NumPy unavailable; skipping OCR preprocessing.")
        return None

    try:
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return None

        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        # Gently upscale small images while capping max dimension to control RAM usage
        height, width = gray.shape[:2]
        if height < 1000 and max(height, width) < 2200:
            scale = min(2.0, 1200.0 / max(height, 1))
            gray = cv2.resize(
                gray,
                (int(width * scale), int(height * scale)),
                interpolation=cv2.INTER_CUBIC,
            )

        denoised = cv2.fastNlMeansDenoising(gray, h=10)
        processed = cv2.adaptiveThreshold(
            denoised,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            11,
        )
        return processed
    except Exception as exc:
        logger.warning("OpenCV preprocessing failed: %s", type(exc).__name__)
        return None


def _parse_rapidocr_output(raw_results: Any) -> Tuple[str, Optional[float]]:
    """
    Convert RapidOCR RapidOCROutput (.txts, .scores, .boxes) or sequence results
    into combined text and mean confidence. Never invents confidence values.
    """
    if raw_results is None:
        return "", None

    fragments: List[str] = []
    confidences: List[float] = []

    txts = getattr(raw_results, "txts", None)
    if txts is not None:
        scores = getattr(raw_results, "scores", None) or []
        for idx, item in enumerate(txts):
            text_part = str(item).strip()
            if text_part:
                fragments.append(text_part)
            if idx < len(scores) and isinstance(scores[idx], (int, float)):
                confidences.append(float(scores[idx]))
    elif isinstance(raw_results, (list, tuple)):
        for item in raw_results:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                text_part = str(item[1]).strip()
                if text_part:
                    fragments.append(text_part)
                if len(item) >= 3 and isinstance(item[2], (int, float)):
                    confidences.append(float(item[2]))
            elif isinstance(item, str) and item.strip():
                fragments.append(item.strip())

    combined = "\n".join(fragments).strip()
    mean_conf = round(sum(confidences) / len(confidences), 4) if confidences else None
    return combined, mean_conf


def run_ocr_on_image_bytes(
    image_bytes: bytes,
    filename: Optional[str] = None,
    ocr_reader_fn: Optional[Callable[[], Any]] = None,
    enable_preprocessing_retry: bool = True,
) -> Tuple[str, Optional[float], List[str]]:
    """
    Run RapidOCR on image bytes, with optional OpenCV preprocessing retry when
    the first pass produces sparse text.
    """
    warnings: List[str] = []
    reader_factory = ocr_reader_fn or _get_ocr_reader
    reader = reader_factory()

    total_start = time.perf_counter()
    preproc_sec = 0.0
    infer_sec = 0.0
    text = ""
    confidence: Optional[float] = None

    try:
        t_infer = time.perf_counter()
        raw = reader(image_bytes)
        infer_sec += time.perf_counter() - t_infer
        text, confidence = _parse_rapidocr_output(raw)
    except Exception as exc:
        logger.warning("RapidOCR inference failed on raw image: %s", type(exc).__name__)
        warnings.append("OCR failed on raw image.")

    # Retry with OpenCV preprocessing if text is sparse or first pass failed
    if enable_preprocessing_retry and len(text.strip()) < DEFAULT_IMAGE_MIN_TEXT_CHARS:
        t_pre = time.perf_counter()
        processed = preprocess_image_for_ocr(image_bytes)
        preproc_sec += time.perf_counter() - t_pre
        if processed is not None:
            try:
                t_infer2 = time.perf_counter()
                raw_retry = reader(processed)
                infer_sec += time.perf_counter() - t_infer2
                retry_text, retry_conf = _parse_rapidocr_output(raw_retry)
                if len(retry_text.strip()) > len(text.strip()):
                    text, confidence = retry_text, retry_conf
                    warnings.append("OpenCV preprocessing was applied to improve OCR output.")
            except Exception as exc:
                logger.warning("RapidOCR retry after preprocessing failed: %s", type(exc).__name__)

    total_sec = time.perf_counter() - total_start
    logger.info(
        "OCR timing (engine=rapidocr, preproc_sec=%.4f, infer_sec=%.4f, total_sec=%.4f, chars=%d)",
        preproc_sec,
        infer_sec,
        total_sec,
        len(text),
    )

    return text, confidence, warnings


# ---------------------------------------------------------------------------
# Optional Docling Structured Extractor
# ---------------------------------------------------------------------------

def _extract_pdf_with_docling(
    file_bytes: bytes,
    filename: str,
    mime_type: Optional[str],
) -> Optional[DocumentExtractionResult]:
    """
    Attempt structured extraction using Docling when enabled and installed.
    Returns None if Docling is unavailable or fails so caller can fall back.
    """
    try:
        from docling.document_converter import DocumentConverter
    except ImportError:
        return None

    temp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as temp_file:
            temp_file.write(file_bytes)
            temp_path = temp_file.name

        converter = DocumentConverter()
        conv_result = converter.convert(temp_path)
        doc = conv_result.document

        markdown_text = (doc.export_to_markdown() or "").strip()
        if not markdown_text:
            return None

        tables: List[ExtractedTable] = []
        sections: List[StructuredSection] = []
        page_texts: dict[int, List[str]] = {}

        # Extract tables safely
        for tbl in getattr(doc, "tables", []) or []:
            page_no = 1
            prov = getattr(tbl, "prov", None)
            if prov and len(prov) > 0:
                page_no = getattr(prov[0], "page_no", 1) or 1
            try:
                df = tbl.export_to_dataframe()
                headers = [str(c) for c in df.columns.tolist()]
                rows = [[str(v) for v in row] for row in df.values.tolist()]
                tables.append(
                    ExtractedTable(page_number=int(page_no), headers=headers, rows=rows, source="docling")
                )
            except Exception:
                continue

        # Extract structured text items with page numbers when available
        for item, _level in getattr(doc, "iterate_items", lambda: [])():
            item_text = (getattr(item, "text", None) or "").strip()
            if not item_text:
                continue
            page_no = 1
            prov = getattr(item, "prov", None)
            if prov and len(prov) > 0:
                page_no = int(getattr(prov[0], "page_no", 1) or 1)
            label = str(getattr(item, "label", "")).lower()
            kind: Literal["heading", "paragraph", "table", "other"] = "paragraph"
            if "heading" in label or "title" in label:
                kind = "heading"
            elif "table" in label:
                kind = "table"
            sections.append(StructuredSection(page_number=page_no, kind=kind, text=item_text))
            page_texts.setdefault(page_no, []).append(item_text)

        if not page_texts:
            page_texts[1] = [markdown_text]

        pages: List[PageExtraction] = []
        for pno in sorted(page_texts.keys()):
            p_text = "\n".join(page_texts[pno]).strip()
            p_tables = [t for t in tables if t.page_number == pno]
            pages.append(
                PageExtraction(
                    page_number=pno,
                    text=p_text,
                    method="docling",
                    char_count=len(p_text),
                    ocr_applied=False,
                    tables=p_tables,
                )
            )

        return DocumentExtractionResult(
            filename=filename,
            file_type="pdf",
            mime_type=mime_type,
            page_count=len(pages),
            extracted_text=markdown_text,
            pages=pages,
            tables=tables,
            sections=sections,
            extraction_method="docling",
            status="success",
        )
    except Exception as exc:
        logger.warning("Docling extraction failed (%s); falling back.", type(exc).__name__)
        return None
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# PyMuPDF Extraction + Scanned-Page OCR Fallback
# ---------------------------------------------------------------------------

def _extract_tables_from_fitz_page(page: Any, page_number: int) -> List[ExtractedTable]:
    """Extract tables from a PyMuPDF page if supported, failing softly."""
    tables: List[ExtractedTable] = []
    finder = getattr(page, "find_tables", None)
    if not callable(finder):
        return tables

    try:
        found = finder()
        for tbl in getattr(found, "tables", []) or []:
            raw = tbl.extract() or []
            if not raw:
                continue
            headers = ["" if cell is None else str(cell).strip() for cell in raw[0]]
            rows = [
                ["" if cell is None else str(cell).strip() for cell in row]
                for row in raw[1:]
            ]
            tables.append(
                ExtractedTable(
                    page_number=page_number,
                    headers=headers,
                    rows=rows,
                    source="pymupdf",
                )
            )
    except Exception:
        # Table detection is best-effort and must never abort text extraction.
        return []

    return tables


def _extract_pdf_with_pymupdf(
    file_bytes: bytes,
    filename: str,
    mime_type: Optional[str],
    ocr_reader_fn: Optional[Callable[[], Any]] = None,
) -> DocumentExtractionResult:
    """
    Extract text, tables, and OCR fallback for scanned pages using PyMuPDF.
    Processes one page at a time to keep RAM usage low.
    """
    import pymupdf

    try:
        doc = pymupdf.open(stream=file_bytes, filetype="pdf")
    except Exception as exc:
        raise DocumentValidationError(
            "Unable to open PDF. The file may be corrupted.",
            status_code=422,
        ) from exc

    try:
        if getattr(doc, "needs_pass", False):
            raise DocumentValidationError(
                "PDF is encrypted or password-protected and cannot be processed.",
                status_code=422,
            )

        page_count = doc.page_count
        if page_count == 0:
            return DocumentExtractionResult(
                filename=filename,
                file_type="pdf",
                mime_type=mime_type,
                page_count=0,
                extraction_method="pymupdf",
                status="empty",
                warnings=["PDF contains zero pages."],
            )

        min_chars = _get_scanned_min_chars()
        pages: List[PageExtraction] = []
        all_tables: List[ExtractedTable] = []
        all_warnings: List[str] = []
        used_ocr = False
        used_text = False
        failed_ocr_pages = 0

        for idx in range(page_count):
            page_number = idx + 1
            page = doc.load_page(idx)
            page_text = (page.get_text("text", sort=True) or "").strip()
            page_warnings: List[str] = []
            page_tables: List[ExtractedTable] = []
            ocr_applied = False
            ocr_confidence: Optional[float] = None
            method: Literal["pymupdf", "rapidocr", "none"] = "pymupdf"

            if len(page_text) >= min_chars:
                used_text = True
                page_tables = _extract_tables_from_fitz_page(page, page_number)
                all_tables.extend(page_tables)
            else:
                # Sparse/scanned page -> render single page to PNG bytes and run OCR
                try:
                    pix = page.get_pixmap(dpi=DEFAULT_OCR_RENDER_DPI)
                    img_bytes = pix.tobytes("png")
                    del pix  # Release image buffer promptly

                    ocr_text, ocr_confidence, ocr_warnings = run_ocr_on_image_bytes(
                        img_bytes,
                        filename=f"page_{page_number}.png",
                        ocr_reader_fn=ocr_reader_fn,
                    )
                    del img_bytes
                    page_warnings.extend(ocr_warnings)

                    if ocr_text.strip():
                        # Keep whichever result is richer if there was a small snippet
                        if len(ocr_text.strip()) >= len(page_text):
                            page_text = ocr_text.strip()
                            method = "rapidocr"
                        else:
                            used_text = True
                        ocr_applied = True
                        used_ocr = True
                        page_warnings.append(f"Page {page_number} had sparse text; OCR was applied.")
                    elif page_text:
                        used_text = True
                    else:
                        method = "none"
                        page_warnings.append(f"Page {page_number} yielded no extractable text.")
                except Exception as exc:
                    failed_ocr_pages += 1
                    logger.warning("OCR failed on PDF page %d: %s", page_number, type(exc).__name__)
                    page_warnings.append(f"Page {page_number} OCR failed.")
                    if not page_text:
                        method = "none"

            pages.append(
                PageExtraction(
                    page_number=page_number,
                    text=page_text,
                    method=method,
                    char_count=len(page_text),
                    ocr_applied=ocr_applied,
                    ocr_confidence=ocr_confidence,
                    tables=page_tables,
                    warnings=page_warnings,
                )
            )
            all_warnings.extend(page_warnings)

        combined_text = "\n\n".join(
            f"--- Page {p.page_number} ---\n{p.text}" if page_count > 1 else p.text
            for p in pages
            if p.text
        ).strip()

        if used_text and used_ocr:
            extraction_method = "pymupdf+rapidocr"
        elif used_ocr:
            extraction_method = "rapidocr"
        else:
            extraction_method = "pymupdf"

        if not combined_text:
            status: Literal["success", "partial", "empty", "error"] = "empty"
            all_warnings.append("No text could be extracted from any page.")
        elif failed_ocr_pages > 0:
            status = "partial"
        else:
            status = "success"

        return DocumentExtractionResult(
            filename=filename,
            file_type="pdf",
            mime_type=mime_type,
            page_count=page_count,
            extracted_text=combined_text,
            pages=pages,
            tables=all_tables,
            extraction_method=extraction_method,
            status=status,
            warnings=all_warnings,
        )
    finally:
        doc.close()


# ---------------------------------------------------------------------------
# pypdf Fallback Extractor
# ---------------------------------------------------------------------------

def _extract_pdf_with_pypdf(
    file_bytes: bytes,
    filename: str,
    mime_type: Optional[str],
) -> DocumentExtractionResult:
    """Fallback text extraction using pypdf when PyMuPDF is unavailable."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(BytesIO(file_bytes))
    except PdfReadError as exc:
        raise DocumentValidationError(
            "Unable to open PDF. The file may be corrupted.",
            status_code=422,
        ) from exc
    except Exception as exc:
        raise DocumentValidationError(
            "Unable to read PDF document.",
            status_code=422,
        ) from exc

    if reader.is_encrypted:
        raise DocumentValidationError(
            "PDF is encrypted or password-protected and cannot be processed.",
            status_code=422,
        )

    pages: List[PageExtraction] = []
    warnings: List[str] = ["Extracted using pypdf fallback (PyMuPDF unavailable)."]

    for idx, page in enumerate(reader.pages):
        page_number = idx + 1
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
            warnings.append(f"Failed to extract text from page {page_number}.")

        pages.append(
            PageExtraction(
                page_number=page_number,
                text=text,
                method="pypdf" if text else "none",
                char_count=len(text),
                ocr_applied=False,
            )
        )

    combined_text = "\n\n".join(
        f"--- Page {p.page_number} ---\n{p.text}" if len(pages) > 1 else p.text
        for p in pages
        if p.text
    ).strip()

    status: Literal["success", "partial", "empty", "error"] = "success" if combined_text else "empty"
    if not combined_text:
        warnings.append("No text could be extracted from the PDF.")

    return DocumentExtractionResult(
        filename=filename,
        file_type="pdf",
        mime_type=mime_type,
        page_count=len(pages),
        extracted_text=combined_text,
        pages=pages,
        extraction_method="pypdf",
        status=status,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# Public Orchestration Entrypoint
# ---------------------------------------------------------------------------

def extract_document(
    file_bytes: bytes,
    filename: Optional[str],
    declared_content_type: Optional[str] = None,
    max_bytes: Optional[int] = None,
    ocr_reader_fn: Optional[Callable[[], Any]] = None,
    enable_docling: Optional[bool] = None,
) -> DocumentExtractionResult:
    """
    Validate and extract text, page structure, and tables from a PDF or image.

    Raises:
        DocumentValidationError for invalid, unsupported, oversized, encrypted,
        or corrupted files.
    """
    safe_name = Path(filename or "upload").name
    canonical_type, detected_format = validate_document_upload(
        file_bytes=file_bytes,
        filename=safe_name,
        declared_content_type=declared_content_type,
        max_bytes=max_bytes,
    )

    # Image upload path
    if canonical_type == "image":
        text, confidence, warnings = run_ocr_on_image_bytes(
            file_bytes,
            filename=safe_name,
            ocr_reader_fn=ocr_reader_fn,
        )
        method_label = "rapidocr+opencv" if any("OpenCV" in w for w in warnings) else "rapidocr"
        status: Literal["success", "partial", "empty", "error"] = "success" if text.strip() else "empty"
        if status == "empty":
            warnings.append("No readable text was detected in the image.")

        page = PageExtraction(
            page_number=1,
            text=text,
            method="rapidocr" if text.strip() else "none",
            char_count=len(text),
            ocr_applied=True,
            ocr_confidence=confidence,
            warnings=warnings,
        )
        result = DocumentExtractionResult(
            filename=safe_name,
            file_type="image",
            mime_type=declared_content_type or f"image/{detected_format}",
            page_count=1,
            extracted_text=text,
            pages=[page],
            extraction_method=method_label,
            status=status,
            warnings=warnings,
        )
        logger.info(
            "Document extracted: type=image format=%s method=%s status=%s chars=%d",
            detected_format,
            result.extraction_method,
            result.status,
            len(result.extracted_text),
        )
        return result

    # PDF upload path
    use_docling = _is_docling_enabled() if enable_docling is None else enable_docling
    if use_docling:
        docling_result = _extract_pdf_with_docling(
            file_bytes=file_bytes,
            filename=safe_name,
            mime_type=declared_content_type or "application/pdf",
        )
        if docling_result is not None:
            logger.info(
                "Document extracted: type=pdf method=docling pages=%d tables=%d status=%s",
                docling_result.page_count,
                len(docling_result.tables),
                docling_result.status,
            )
            return docling_result

    # Primary PDF path: PyMuPDF (with per-page RapidOCR fallback for scanned pages)
    try:
        import pymupdf  # noqa: F401
        has_pymupdf = True
    except ImportError:
        has_pymupdf = False

    if has_pymupdf:
        result = _extract_pdf_with_pymupdf(
            file_bytes=file_bytes,
            filename=safe_name,
            mime_type=declared_content_type or "application/pdf",
            ocr_reader_fn=ocr_reader_fn,
        )
    else:
        result = _extract_pdf_with_pypdf(
            file_bytes=file_bytes,
            filename=safe_name,
            mime_type=declared_content_type or "application/pdf",
        )

    logger.info(
        "Document extracted: type=pdf method=%s pages=%d tables=%d status=%s chars=%d",
        result.extraction_method,
        result.page_count,
        len(result.tables),
        result.status,
        len(result.extracted_text),
    )
    return result
