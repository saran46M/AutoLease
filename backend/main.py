import os
import json
import uuid
import urllib.request
import urllib.error
from urllib.parse import quote
from pathlib import Path
from typing import Optional
from fastapi import Depends, FastAPI, Request, Response, UploadFile, File, Body, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
import uvicorn
from db.database import get_db
from db.models import User
from db.repository import (
    create_document_with_extraction,
    delete_document_by_id,
    get_document_by_id,
    get_extraction_by_document_id,
    get_latest_document,
    get_latest_risk_report,
    list_documents,
    save_risk_report,
)
from risk_scorer import LeaseRiskScorer
from services.auth_service import (
    clear_auth_cookies,
    create_user_session,
    enforce_auth_rate_limit,
    enforce_vin_rate_limit,
    get_active_session,
    get_cookie_secure,
    hash_password,
    is_account_locked,
    normalize_and_validate_email,
    record_failed_login,
    require_authenticated_user,
    reset_failed_logins,
    revoke_prior_cookie_session,
    revoke_session,
    serialize_user,
    set_auth_cookies,
    validate_name,
    validate_password_strength,
    verify_csrf_for_session,
    verify_password,
)
from services.document_extractor import (
    DocumentValidationError,
    extract_document,
    get_max_upload_bytes,
)
from services.ai_provider import invoke_ai_completion, map_error_to_http_status
from services.lease_extractor import _get_model_name, extract_lease_data

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"

# Load backend/.env explicitly with override=True so stale OS env vars do not shadow .env
load_dotenv(BASE_DIR / ".env", override=True)

# Initialize FastAPI app
app = FastAPI(title="Lease Extractor API")

# Enable CORS with explicit origins so HTTP-only credentialed cookies work safely.
_default_origins = "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:8080,http://localhost:8080"
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", _default_origins).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def disable_static_code_caching(request: Request, call_next):
    """Prevent browsers from serving stale cached HTML/JS/CSS and apply security headers."""
    response = await call_next(request)
    path = request.url.path.lower()
    if path == "/" or path.endswith((".html", ".js", ".css")):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"

    # Security headers compatible with AutoLease's vanilla HTML/CSS/JS frontend.
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: blob:; "
        "connect-src 'self' http://127.0.0.1:8000 http://localhost:8000; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'",
    )
    if get_cookie_secure():
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    return response

# Setup OpenRouter client
client = OpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=os.getenv("OPENROUTER_API_KEY")
)

class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    email: str
    password: str
    confirm_password: str


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    password: str


# ---------------------------------------------------------------------------
# Authentication APIs (HTTP-only cookie sessions + CSRF double-submit)
# ---------------------------------------------------------------------------

@app.post("/auth/register")
def register_user(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    enforce_auth_rate_limit(request, "register")
    try:
        name = validate_name(payload.name)
        email = normalize_and_validate_email(payload.email)
        if payload.password != payload.confirm_password:
            raise ValueError("Passwords do not match.")
        validate_password_strength(payload.password, email=email)
    except ValueError as exc:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": str(exc)},
        )

    try:
        existing = db.scalars(select(User).where(User.email == email)).first()
        if existing is not None:
            return JSONResponse(
                status_code=409,
                content={"status": "error", "message": "An account with this email already exists."},
            )

        user = User(
            name=name,
            email=email,
            password_hash=hash_password(payload.password),
            is_active=True,
            failed_login_attempts=0,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        # Prevent session fixation if client presented an older cookie.
        revoke_prior_cookie_session(request, db)
        _, raw_token, csrf_token = create_user_session(db, user)
        resp = JSONResponse(
            status_code=201,
            content={"status": "success", "user": serialize_user(user)},
        )
        set_auth_cookies(resp, raw_token, csrf_token)
        return resp
    except IntegrityError:
        db.rollback()
        return JSONResponse(
            status_code=409,
            content={"status": "error", "message": "An account with this email already exists."},
        )
    except SQLAlchemyError:
        db.rollback()
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Unable to complete registration."},
        )


@app.post("/auth/login")
def login_user(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    email_hint: Optional[str] = None
    try:
        email_hint = normalize_and_validate_email(payload.email)
    except ValueError:
        enforce_auth_rate_limit(request, "login")
        return JSONResponse(
            status_code=401,
            content={"status": "error", "message": "Invalid email or password."},
        )

    enforce_auth_rate_limit(request, "login", email=email_hint)

    try:
        user = db.scalars(select(User).where(User.email == email_hint)).first()
        if user is None or not user.is_active:
            return JSONResponse(
                status_code=401,
                content={"status": "error", "message": "Invalid email or password."},
            )

        locked, retry_after = is_account_locked(user)
        if locked:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(retry_after)},
                content={
                    "status": "error",
                    "message": "Too many failed login attempts. Please wait and try again.",
                },
            )

        if not verify_password(user.password_hash, payload.password):
            record_failed_login(db, user)
            return JSONResponse(
                status_code=401,
                content={"status": "error", "message": "Invalid email or password."},
            )

        # Successful login: reset lockout counters & rotate session (fixation protection).
        reset_failed_logins(db, user)
        revoke_prior_cookie_session(request, db)
        _, raw_token, csrf_token = create_user_session(db, user)
        resp = JSONResponse(
            status_code=200,
            content={"status": "success", "user": serialize_user(user)},
        )
        set_auth_cookies(resp, raw_token, csrf_token)
        return resp
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Unable to complete login."},
        )


@app.post("/auth/logout")
def logout_user(request: Request, db: Session = Depends(get_db)):
    session_row = get_active_session(request, db)
    if session_row is not None:
        verify_csrf_for_session(request, session_row)
        try:
            revoke_session(db, session_row)
        except SQLAlchemyError:
            return JSONResponse(
                status_code=500,
                content={"status": "error", "message": "Unable to revoke session."},
            )

    resp = JSONResponse(
        status_code=200,
        content={"status": "success", "message": "Logged out."},
    )
    clear_auth_cookies(resp)
    return resp


@app.get("/auth/me")
def get_current_user_profile(current_user: User = Depends(require_authenticated_user)):
    return {"status": "success", "user": serialize_user(current_user)}


def _parse_uuid(raw_id: str) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(str(raw_id).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def _resolve_document(db: Session, document_id: Optional[str], user_id: uuid.UUID):
    """
    Resolve a Document strictly owned by user_id (either by document_id or latest owned).
    Returns 404 when missing or owned by another user to prevent existence disclosure.
    """
    if document_id is not None:
        doc_uuid = _parse_uuid(document_id)
        if doc_uuid is None:
            return None, JSONResponse(
                status_code=400,
                content={"status": "error", "message": "Invalid document_id UUID format."},
            )
        doc = get_document_by_id(db, doc_uuid, user_id=user_id)
        if doc is None:
            return None, JSONResponse(
                status_code=404,
                content={"status": "error", "message": "Document not found."},
            )
        return doc, None

    doc = get_latest_document(db, user_id=user_id)
    if doc is None:
        return None, None
    return doc, None

def describe_source(source_type: Optional[str]) -> str:
    if source_type == "pdf":
        return "PDF"
    if source_type == "image":
        return "image-based document"
    return "document"


def _extract_nhtsa_value(results: list, variable_name: str) -> Optional[str]:
    for item in results:
        if item.get("Variable") == variable_name:
            value = item.get("Value")
            if value is None:
                return None
            cleaned = str(value).strip()
            return cleaned or None
    return None


@app.get("/verify-vin/{vin}")
async def verify_vin(vin: str, request: Request):
    enforce_vin_rate_limit(request)
    vin_clean = (vin or "").strip().upper()

    if len(vin_clean) != 17 or any(ch in vin_clean for ch in ["I", "O", "Q"]):
        return {"status": "error", "message": "Invalid VIN format."}

    if not all(ch.isdigit() or ("A" <= ch <= "Z") for ch in vin_clean):
        return {"status": "error", "message": "Invalid VIN format."}

    nhtsa_url = f"https://vpic.nhtsa.dot.gov/api/vehicles/decodevin/{quote(vin_clean)}?format=json"

    try:
        with urllib.request.urlopen(nhtsa_url, timeout=12) as response:
            payload = response.read().decode("utf-8")
        data = json.loads(payload)
        results = data.get("Results", [])
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError):
        return {"status": "error", "message": "Error fetching VIN data"}

    make = _extract_nhtsa_value(results, "Make")
    model = _extract_nhtsa_value(results, "Model")
    model_year = _extract_nhtsa_value(results, "Model Year")

    if not make and not model and not model_year:
        return {"status": "error", "message": "VIN not found"}

    return {
        "vin": vin_clean,
        "vin_data": {
            "make": make or "N/A",
            "model": model or "N/A",
            "model_year": model_year or "N/A"
        },
        "status": "Verified"
    }


@app.post("/extract-lease/")
async def extract_lease(
    file: UploadFile = File(...),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    max_bytes = get_max_upload_bytes()
    file_bytes = await file.read(max_bytes + 1)
    if len(file_bytes) > max_bytes:
        limit_mb = max_bytes / (1024 * 1024)
        return JSONResponse(
            status_code=413,
            content={
                "status": "error",
                "message": f"File exceeds the maximum allowed size of {limit_mb:.1f} MB.",
            },
        )

    try:
        extraction = await run_in_threadpool(
            extract_document,
            file_bytes,
            file.filename,
            file.content_type,
            max_bytes,
        )
    except DocumentValidationError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"status": "error", "message": exc.message},
        )
    except Exception:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Unexpected error while extracting document text."},
        )

    text = extraction.extracted_text
    if not text:
        return JSONResponse(
            status_code=422,
            content={
                "status": "error",
                "message": "No text could be extracted from the document.",
                "warnings": extraction.warnings,
            },
        )

    source_type = extraction.file_type
    document_label = describe_source(source_type)

    llm_result = await run_in_threadpool(
        extract_lease_data,
        client,
        text,
        document_label,
        extraction.pages,
    )

    if llm_result.status != "success" or llm_result.data is None or llm_result.lease is None:
        status_code = map_error_to_http_status(llm_result.error_type)
        payload = {
            "status": "error",
            "message": llm_result.error_message or "Error extracting lease data",
            "attempts": llm_result.attempts,
            "warnings": llm_result.warnings,
        }
        if llm_result.raw_output is not None:
            payload["raw_output"] = llm_result.raw_output
        return JSONResponse(status_code=status_code, content=payload)

    combined_warnings = extraction.warnings + llm_result.warnings
    structured_fields_dict = llm_result.lease.model_dump()

    try:
        saved_doc = create_document_with_extraction(
            db,
            user_id=current_user.id,
            filename=extraction.filename,
            file_type=extraction.file_type,
            processing_status=extraction.status,
            page_count=extraction.page_count,
            extraction_method=extraction.extraction_method,
            extracted_text=text,
            structured_data=llm_result.data,
            risk_data=llm_result.risk_data,
            structured_fields=structured_fields_dict,
            warnings=combined_warnings,
            extraction_attempts=llm_result.attempts,
            pages=extraction.pages,
        )
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Failed to persist document extraction."},
        )

    return {
        "document_id": str(saved_doc.id),
        "status": "success",
        "data": llm_result.data,
        "raw_text_stored": True,
        "structured_fields": structured_fields_dict,
        "warnings": combined_warnings,
        "attempts": llm_result.attempts,
        "extraction": {
            "filename": extraction.filename,
            "file_type": extraction.file_type,
            "page_count": extraction.page_count,
            "extraction_method": extraction.extraction_method,
            "table_count": len(extraction.tables),
            "warnings": extraction.warnings,
        },
    }


def build_chat_prompt(
    question: str,
    document_label: str,
    document_name: str,
    structured_data: Any,
    extracted_text: str,
) -> str:
    """Build a conversational, document-grounded prompt for /ask/."""
    return f"""You are an expert AI assistant specialized in car lease agreements.

The user has uploaded a car lease {document_label} ({document_name}).

Extracted structured lease data (JSON):
{json.dumps(structured_data, indent=4)}

Full extracted document text:
{extracted_text}

Instructions:
1. Understand natural, short, informal, or grammatically imperfect questions (for example: "can i consider this car", "is this a good deal", "should i sign this", "what are the risks", "any hidden charge"). Never reject a question as incomplete just because it is short or conversational.
2. Base all factual claims ONLY on the structured JSON and document text provided above. Never invent vehicle prices, condition, ratings, or missing contract terms.
3. For evaluative or decision questions (such as whether to consider the car or lease):
   - Acknowledge the user's question directly.
   - Evaluate the available lease terms (monthly payment, down payment, tenure, mileage allowance, excess mileage fee, early termination fee, interest rate, acquisition/disposition fees, insurance/maintenance).
   - Use clear Markdown headings such as **Positive factors**, **Things to consider**, **Information still needed** (for external factors not in a lease, such as vehicle condition, service/accident history, and market price), and **My assessment**.
4. For specific factual questions, check the structured JSON first and then the full document text.
5. If some information is missing from the document, answer whatever can be answered from the available context, clearly state what is missing, and ask at most one helpful follow-up question only when necessary.
6. Only if the user's message is genuinely unintelligible (such as random characters), politely ask what they would like to know about the lease.
7. Format responses cleanly with Markdown headings, bold labels, and bullet points.

User Question:
{question}
"""


@app.post("/ask/")
async def ask_question(
    question: str = Body(...),
    document_id: Optional[str] = Query(default=None),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """
    Ask any question about a persisted lease document owned by the current user.
    """
    try:
        doc, err_resp = _resolve_document(db, document_id, current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while loading document."},
        )
    if err_resp is not None:
        return err_resp
    if doc is None or doc.extraction is None or not doc.extraction.extracted_text:
        return {"status": "error", "message": "No document uploaded yet."}

    document_label = describe_source(doc.file_type)
    document_name = doc.filename or "uploaded document"
    prompt = build_chat_prompt(
        question=question,
        document_label=document_label,
        document_name=document_name,
        structured_data=doc.extraction.structured_data,
        extracted_text=doc.extraction.extracted_text,
    )

    ai_res = await run_in_threadpool(
        invoke_ai_completion,
        client,
        [
            {"role": "system", "content": "You are a helpful, accurate automotive lease analysis assistant."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
    )
    if ai_res.status != "success":
        return JSONResponse(
            status_code=map_error_to_http_status(ai_res.error_type),
            content={
                "status": "error",
                "message": ai_res.error_message or "Unable to answer question right now.",
            },
        )
    return {"status": "success", "document_id": str(doc.id), "answer": ai_res.content}


@app.post("/generate-summary/")
async def generate_summary(
    document_id: Optional[str] = Query(default=None),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """
    Generate a simple, easy-to-understand summary of a persisted lease owned by the current user.
    """
    try:
        doc, err_resp = _resolve_document(db, document_id, current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while loading document."},
        )
    if err_resp is not None:
        return err_resp
    if doc is None or doc.extraction is None or not doc.extraction.extracted_text:
        return {"status": "error", "message": "No lease document uploaded yet. Please upload a lease document first."}
    
    prompt = f"""You are an expert at explaining complex legal documents in simple, easy-to-understand language.

A user has uploaded a car lease agreement. Your job is to create a SHORT, CLEAR summary that explains:

1. **The Vehicle**: What car is being leased (make, model, year, VIN if available)
2. **Lease Duration**: How long the lease lasts
3. **Monthly Payment**: How much the customer pays each month
4. **Mileage Allowance**: How many miles they can drive per year
5. **Overage Charges**: What they pay for extra miles beyond the limit
6. **Early Termination**: What it costs to end the lease early
7. **Maintenance & Insurance**: Who pays for what
8. **Important Penalties**: Any other major fees or rules

FORMATTING RULES:
- Use a heading for each section
- Write in simple, plain English (avoid legal jargon)
- Use short sentences and bullet points when helpful
- Be SPECIFIC: include numbers, amounts, percentages, and dates
- Keep it to 200-300 words maximum
- Make it easy for a non-lawyer to understand

TONE: Friendly, clear, and helpful - like explaining to a friend

Lease Document:
{doc.extraction.extracted_text}
"""
    
    ai_res = await run_in_threadpool(
        invoke_ai_completion,
        client,
        [
            {
                "role": "system",
                "content": "You are an expert at explaining complex legal documents in simple, plain English.",
            },
            {
                "role": "user",
                "content": prompt,
            },
        ],
        temperature=0.3,
    )
    if ai_res.status != "success":
        return JSONResponse(
            status_code=map_error_to_http_status(ai_res.error_type),
            content={
                "status": "error",
                "message": ai_res.error_message or "Unable to generate summary right now.",
            },
        )
    return {
        "status": "success",
        "document_id": str(doc.id),
        "summary": ai_res.content,
    }


@app.post("/calculate-risk/")
async def calculate_risk(
    document_id: Optional[str] = Query(default=None),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """
    Calculate and persist lease risk score for a document owned by the current user.
    """
    try:
        doc, err_resp = _resolve_document(db, document_id, current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while loading document."},
        )
    if err_resp is not None:
        return err_resp
    if doc is None or doc.extraction is None or not doc.extraction.structured_data:
        return {"status": "error", "message": "No lease data extracted yet. Please upload and extract a lease document first."}
    
    try:
        risk_input = doc.extraction.risk_data or doc.extraction.structured_data
        risk_result = LeaseRiskScorer.calculate_lease_risk(risk_input)
        save_risk_report(db, document_id=doc.id, risk_result=risk_result)
        risk_result["document_id"] = str(doc.id)
        return risk_result
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Failed to save risk report."},
        )
    except Exception as e:
        return {"status": "error", "message": f"Error calculating risk score: {str(e)}"}


# ---------------------------------------------------------------------------
# Document History APIs
# ---------------------------------------------------------------------------

@app.get("/documents/")
def get_documents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """List saved documents owned by the authenticated user, ordered newest first."""
    try:
        docs = list_documents(db, limit=limit, offset=offset, user_id=current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while listing documents."},
        )

    return {
        "status": "success",
        "count": len(docs),
        "documents": [
            {
                "id": str(doc.id),
                "filename": doc.filename,
                "file_type": doc.file_type,
                "upload_date": doc.upload_date.isoformat(),
                "processing_status": doc.processing_status,
                "page_count": doc.page_count,
                "extraction_method": doc.extraction_method,
            }
            for doc in docs
        ],
    }


@app.get("/documents/{document_id}")
def get_document_detail(
    document_id: str,
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """Retrieve metadata and page summaries for a document owned by the current user."""
    doc_uuid = _parse_uuid(document_id)
    if doc_uuid is None:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid document_id UUID format."},
        )

    try:
        doc = get_document_by_id(db, doc_uuid, user_id=current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while retrieving document."},
        )

    if doc is None:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": "Document not found."},
        )

    return {
        "status": "success",
        "document": {
            "id": str(doc.id),
            "filename": doc.filename,
            "file_type": doc.file_type,
            "upload_date": doc.upload_date.isoformat(),
            "processing_status": doc.processing_status,
            "page_count": doc.page_count,
            "extraction_method": doc.extraction_method,
            "has_extraction": doc.extraction is not None,
            "risk_report_count": len(doc.risk_reports),
            "pages": [
                {
                    "page_number": p.page_number,
                    "extraction_method": p.extraction_method,
                    "ocr_applied": p.ocr_applied,
                    "ocr_confidence": p.ocr_confidence,
                    "char_count": len(p.extracted_text or ""),
                    "warnings": p.warnings,
                }
                for p in doc.pages
            ],
        },
    }


@app.get("/documents/{document_id}/extraction")
def get_document_extraction(
    document_id: str,
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """Retrieve persisted structured extraction for a document owned by the current user."""
    doc_uuid = _parse_uuid(document_id)
    if doc_uuid is None:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid document_id UUID format."},
        )

    try:
        extraction = get_extraction_by_document_id(db, doc_uuid, user_id=current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while retrieving extraction."},
        )

    if extraction is None:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": "Extraction not found for this document."},
        )

    return {
        "status": "success",
        "document_id": str(extraction.document_id),
        "extraction": {
            "id": str(extraction.id),
            "structured_data": extraction.structured_data,
            "structured_fields": extraction.structured_fields,
            "warnings": extraction.warnings,
            "extraction_attempts": extraction.extraction_attempts,
            "created_at": extraction.created_at.isoformat(),
        },
    }


@app.get("/documents/{document_id}/risk")
def get_document_risk(
    document_id: str,
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """Retrieve the latest persisted risk report for a document owned by the current user."""
    doc_uuid = _parse_uuid(document_id)
    if doc_uuid is None:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid document_id UUID format."},
        )

    try:
        report = get_latest_risk_report(db, doc_uuid, user_id=current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while retrieving risk report."},
        )

    if report is None:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": "Risk report not found for this document."},
        )

    return {
        "status": "success",
        "document_id": str(report.document_id),
        "risk_report": {
            "id": str(report.id),
            "risk_score": report.risk_score,
            "risk_level": report.risk_level,
            "breakdown": report.breakdown,
            "missing_fields": report.missing_fields,
            "notes": report.notes,
            "created_at": report.created_at.isoformat(),
        },
    }


@app.delete("/documents/{document_id}")
def delete_document(
    document_id: str,
    current_user: User = Depends(require_authenticated_user),
    db: Session = Depends(get_db),
):
    """Permanently delete a document owned by the current user and its cascaded records."""
    doc_uuid = _parse_uuid(document_id)
    if doc_uuid is None:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "Invalid document_id UUID format."},
        )

    try:
        deleted = delete_document_by_id(db, document_id=doc_uuid, user_id=current_user.id)
    except SQLAlchemyError:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": "Database error while deleting document."},
        )

    if not deleted:
        return JSONResponse(
            status_code=404,
            content={"status": "error", "message": "Document not found."},
        )

    return {
        "status": "success",
        "deleted_document_id": str(doc_uuid),
        "message": "Document deleted successfully.",
    }


@app.get("/", include_in_schema=False)
async def serve_homepage():
    """Serve the frontend homepage from the FastAPI server."""
    auth_page = FRONTEND_DIR / "auth.html"
    if auth_page.exists():
        return FileResponse(auth_page)
    return {"status": "error", "message": "Frontend not found. Ensure the frontend folder exists."}


# Mount frontend static files so auth/login/signup/index and assets load on port 8000.
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
