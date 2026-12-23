# AutoLease — AI Car Lease Analysis Platform

AutoLease is a full-stack web application that analyzes vehicle lease agreements (PDFs and images) and provides structured financial extraction, weighted risk scoring, plain-English contract summaries, VIN verification, document history management, and an AI lease assistant.

---

## Architecture & Extraction Pipeline

```text
User uploads document (PDF / Image)
        ↓
Authentication & Validation Layer (HTTP-only session, size limit, extension, MIME, magic bytes)
        ↓
Document Extraction Service (backend/services/document_extractor.py)
  ├── Image → RapidOCR (ONNX Runtime CPU, real confidence scores) + OpenCV preprocessing retry
  └── PDF
        ├── Optional: Docling (ENABLE_DOCLING=true, if installed) for headings/tables
        ├── Primary:  PyMuPDF (fast text, reading order, tables, sparse-page rendering)
        │              └── Sparse/scanned pages only → RapidOCR (+ OpenCV retry)
        └── Fallback: pypdf (if PyMuPDF is unavailable)
        ↓
Pydantic-validated DocumentExtractionResult
        ↓
AI Provider Orchestrator (backend/services/ai_provider.py)
  ├── Primary:  Google Gemini (google-genai SDK, GEMINI_MODEL)
  └── Fallback: OpenRouter (:free models only when AI_PROVIDER=auto)
        ↓
PostgreSQL Persistence (SQLAlchemy + Alembic)
        ↓
Risk Scoring (LeaseRiskScorer) | VIN Verification (NHTSA API) | Contract Summary | AI Assistant
```

---

## Supported Document Formats

- **PDF**: `.pdf` (`application/pdf`) — text-based, multi-page, scanned, and mixed PDFs. Encrypted/password-protected and corrupted PDFs return HTTP `422`.
- **Images**: `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tiff`, `.tif` (`image/png`, `image/jpeg`, `image/webp`, `image/bmp`, `image/tiff`).
- Actual file content is verified via **magic bytes**; spoofed MIME types or mismatched extensions are rejected (`400`/`415`).
- Configurable max upload size via `MAX_UPLOAD_SIZE_MB` (default: `15` MB; returns HTTP `413` if exceeded).

---

## Project Structure

```text
AutoLease/
├── backend/
│   ├── main.py                           # FastAPI server, API routes & static frontend mount
│   ├── risk_scorer.py                    # Rule-based weighted lease risk scorer (0-100)
│   ├── requirements.txt                  # Python dependencies
│   ├── alembic.ini                       # Alembic configuration
│   ├── .env.example                      # Sample environment variables (no secrets)
│   ├── alembic/
│   │   ├── env.py                        # Migration environment wired to SQLAlchemy metadata
│   │   └── versions/
│   │       ├── 0001_initial_schema.py    # Initial PostgreSQL schema
│   │       ├── 0002_auth_and_ownership.py# Users, sessions & document ownership
│   │       └── 0003_auth_hardening.py    # Account lockout & session activity tracking
│   ├── db/
│   │   ├── __init__.py
│   │   ├── database.py                   # Engine, SessionLocal, Base, get_db dependency
│   │   ├── models.py                     # User, UserSession, Document, Extraction, DocumentPage, RiskReport
│   │   └── repository.py                 # Transaction-safe CRUD, ownership queries & deletion
│   ├── models/
│   │   ├── __init__.py
│   │   └── lease_schema.py               # Pydantic models for 25 validated lease fields
│   ├── services/
│   │   ├── __init__.py
│   │   ├── ai_provider.py                # Centralized AI orchestrator (Gemini -> OpenRouter)
│   │   ├── auth_service.py               # Argon2id hashing, sessions, CSRF, lockout & rate limits
│   │   ├── document_extractor.py         # PyMuPDF/pypdf/RapidOCR/OpenCV pipeline
│   │   ├── gemini_client.py              # Google Gemini SDK client & error classification
│   │   ├── lease_extractor.py            # Structured extraction, JSON parsing, retries & evidence
│   │   └── openrouter_client.py          # OpenRouter client & bounded :free fallback
│   ├── test_auth.py                      # Auth, session, CSRF, lockout & ownership tests
│   ├── test_chat_prompt.py               # AI Assistant prompt & contextual Q&A tests
│   ├── test_database.py                  # DB persistence & history API tests
│   ├── test_document_delete.py           # Secure document deletion & cascade tests
│   ├── test_document_extractor.py        # Extraction pipeline & OCR tests
│   ├── test_gemini_integration.py        # Gemini primary & OpenRouter fallback tests
│   ├── test_lease_extractor.py           # LLM extraction & Pydantic validation tests
│   ├── test_openrouter_fallback.py       # OpenRouter :free fallback tests
│   ├── test_risk_scorer.py               # Risk scoring tests
│   └── .env                              # Local environment variables (gitignored)
├── frontend/
│   ├── auth.html                         # Public landing page (served at /)
│   ├── login.html                        # Login page
│   ├── signup.html                       # Signup page
│   ├── index.html                        # Authenticated workspace & dashboard
│   ├── script.js                         # Frontend state, API calls, Markdown & UI handlers
│   ├── car_logo.png                      # AutoLease brand logo
│   └── css/
│       ├── design-system.css             # Design tokens, typography & ambient glow
│       ├── components.css                # Shared buttons, cards, badges & modals
│       ├── landing.css                   # Public landing page styles
│       ├── auth-pages.css                # Login & signup page styles
│       ├── shell.css                     # Collapsible hover sidebar, drawer & shell layout
│       ├── dashboard.css                 # Dashboard overview & profile menu
│       ├── document-analysis.css         # Analyze Lease workspace styles
│       ├── risk-vin.css                  # Risk Analysis & VIN Verification styles
│       ├── ai-assistant.css              # AI Assistant chat & Contract Summary styles
│       └── document-history.css          # Document History table, cards & delete modal
└── README.md
```

---

## Installation & Setup

### Prerequisites
- Python **3.14.3** (tested environment)
- PostgreSQL database (local or Supabase PostgreSQL)
- Google Gemini API key (`GEMINI_API_KEY`) and/or OpenRouter API key (`OPENROUTER_API_KEY`)

### Environment Variables (`backend/.env`)
Copy `backend/.env.example` to `backend/.env` and configure your credentials:

```env
# Primary AI provider: Google Gemini
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
AI_PROVIDER=auto                      # auto | gemini | openrouter

# Fallback AI provider: OpenRouter
OPENROUTER_API_KEY=your_openrouter_api_key_here
OPENROUTER_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free

# PostgreSQL connection
DATABASE_URL=postgresql+psycopg://autolease:your_password@localhost:5432/autolease
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=10

# Document extraction & LLM tuning
MAX_UPLOAD_SIZE_MB=15
SCANNED_PAGE_MIN_CHARS=40
ENABLE_DOCLING=false
LEASE_EXTRACTION_MAX_RETRIES=2
LEASE_EXTRACTION_TIMEOUT_SECONDS=45
```

### Install Dependencies
```powershell
cd backend
pip install -r requirements.txt
```

### Run Database Migrations
```powershell
cd backend
python -m alembic upgrade head
```

---

## Running the Application

```powershell
cd backend
python main.py
```

The FastAPI server serves both the API and the frontend on:
- App: `http://127.0.0.1:8000/`
- Interactive API Docs: `http://127.0.0.1:8000/docs`

---

## Running Automated Tests

```powershell
cd backend
python -m pytest -v
```

All 161 backend tests use isolated SQLite test databases, generated in-memory PDFs/images, and mocked OCR/LLM provider responses; no paid API calls are required.

---

## API Endpoints

### Authentication
| Method | Endpoint | Purpose |
| --- | --- | --- |
| `POST` | `/auth/register` | Register account (12–128 char strong password, Argon2id hash) & start session |
| `POST` | `/auth/login` | Verify credentials, enforce lockout/rate limits & set HTTP-only session cookie |
| `POST` | `/auth/logout` | Revoke active session and clear cookies (CSRF-protected) |
| `GET` | `/auth/me` | Restore authenticated user profile |

### Lease Analysis & Document Management
| Method | Endpoint | Purpose |
| --- | --- | --- |
| `POST` | `/extract-lease/` | Upload PDF/image → OCR/text extraction → parse 25 lease fields → save to DB |
| `POST` | `/ask/` | Ask natural questions about the selected lease (`?document_id=<uuid>`) |
| `POST` | `/calculate-risk/` | Calculate weighted risk score (`0–100`) and persist risk report |
| `POST` | `/generate-summary/` | Generate plain-English contract summary for the selected lease |
| `GET` | `/verify-vin/{vin}` | Validate 17-character VIN and decode via NHTSA vPIC API |
| `GET` | `/documents/` | List saved documents owned by the current user (newest first) |
| `GET` | `/documents/{document_id}` | Retrieve document metadata & page summaries |
| `GET` | `/documents/{document_id}/extraction` | Retrieve saved structured extraction |
| `GET` | `/documents/{document_id}/risk` | Retrieve latest saved risk report |
| `DELETE` | `/documents/{document_id}` | Permanently delete owned document and cascaded records |

---

## Key Features

- **AI Lease Extraction & Pydantic Validation**: Extracts 25 lease fields with `valid` / `missing` / `invalid` / `ambiguous` statuses, numeric/unit normalization, source-page references, and evidence snippets.
- **Dual AI Provider Reliability**: Uses Google Gemini (`gemini-3.5-flash-lite`) as the primary provider with automatic fallback to bounded `:free` OpenRouter models on eligible transient provider failures.
- **Fast Local OCR**: Uses RapidOCR with ONNX Runtime (`CPUExecutionProvider`) and OpenCV preprocessing retries for scanned PDFs and uploaded images.
- **Hardened Security**: Argon2id password hashing, SHA-256 hashed server-side sessions in HTTP-only cookies, idle and absolute session expiration, CSRF double-submit protection, sliding-window IP rate limiting, per-account lockout, and strict `Document.user_id` ownership isolation.
- **Responsive SaaS Frontend**: Public landing page, login/signup flows with password-strength feedback, collapsible hover sidebar, safe Markdown rendering in AI Assistant, and Document History with search/filter and delete confirmation modal.

---

## Known Limitations

- **Docling**: Integrated as an optional adapter (`ENABLE_DOCLING=true`); not installed by default to keep the local footprint lightweight.
- **Email Verification / Password Reset**: Self-service SMTP email verification and password reset flows are not yet implemented.
- **External API Dependencies**: Live AI completions require valid `GEMINI_API_KEY` and/or `OPENROUTER_API_KEY` quotas, and VIN decoding depends on the public NHTSA vPIC API.
