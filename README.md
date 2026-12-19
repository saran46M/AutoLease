# AutoLease — AI Car Lease Analysis Agent

AutoLease is a full-stack web application that analyzes car lease agreements (PDFs and images) and provides structured financial extraction, risk scoring, plain-English summaries, VIN verification, and an AI Q&A chatbot.

---

## Architecture & Extraction Pipeline (Stage 1, Task 2)

```text
User uploads document (PDF / Image)
        ↓
Validation Layer (size limit, extension, MIME, magic bytes)
        ↓
Document Extraction Service (backend/services/document_extractor.py)
  ├── Image → EasyOCR (detail=1 real confidence) + OpenCV preprocessing retry
  └── PDF
        ├── Optional: Docling (ENABLE_DOCLING=true, if installed) for headings/tables
        ├── Primary:  PyMuPDF (fast text, reading order, tables, sparse-page rendering)
        │              └── Sparse/scanned pages only → EasyOCR (+ OpenCV retry)
        └── Fallback: pypdf (if PyMuPDF is unavailable)
        ↓
Pydantic-validated DocumentExtractionResult
        ↓
AI Structured Field Extraction (OpenRouter API)
        ↓
Risk Scoring (LeaseRiskScorer) | VIN Verification (NHTSA API) | Summary | Chatbot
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
│   ├── main.py                        # FastAPI server & API routes + static frontend mount
│   ├── risk_scorer.py                 # Rule-based weighted lease risk scorer (0-100)
│   ├── requirements.txt               # Tested Python dependencies
│   ├── alembic.ini                    # Alembic configuration
│   ├── .env.example                   # Sample environment variables (no secrets)
│   ├── alembic/
│   │   ├── env.py                     # Migration environment wired to SQLAlchemy metadata
│   │   └── versions/
│   │       └── 0001_initial_schema.py # Initial PostgreSQL-compatible migration
│   ├── db/
│   │   ├── __init__.py
│   │   ├── database.py                # Engine, SessionLocal, Base, get_db dependency
│   │   ├── models.py                  # Document, Extraction, DocumentPage, RiskReport
│   │   └── repository.py              # Transaction-safe CRUD & query helpers
│   ├── models/
│   │   ├── __init__.py
│   │   └── lease_schema.py            # Pydantic models for 25 validated lease fields
│   ├── services/
│   │   ├── __init__.py
│   │   ├── document_extractor.py      # Modular PyMuPDF/Docling/EasyOCR/OpenCV pipeline
│   │   └── lease_extractor.py         # OpenRouter extraction, JSON parsing, retries, evidence
│   ├── test_risk_scorer.py            # pytest suite for risk scoring (54 tests)
│   ├── test_document_extractor.py     # pytest suite for extraction pipeline & API (21 tests)
│   ├── test_lease_extractor.py        # pytest suite for LLM extraction & validation (14 tests)
│   ├── test_database.py               # pytest suite for DB persistence & history APIs
│   └── .env                           # Local environment variables (gitignored)
├── frontend/
│   ├── auth.html                      # Landing page (served at /)
│   ├── login.html                     # Login UI
│   ├── signup.html                    # Signup UI
│   ├── index.html                     # Main dashboard
│   ├── script.js                      # Frontend logic
│   └── style.css                      # Stylesheet
└── README.md
```

---

## Installation & Setup

### Prerequisites
- Python **3.14.3** (current tested environment) or **Python 3.12** (recommended if you plan to install optional heavy ML packages like Docling).
- OpenRouter API key set in `backend/.env`:
  ```env
  OPENROUTER_API_KEY=your_openrouter_api_key
  ```

### Optional Environment Variables
```env
MAX_UPLOAD_SIZE_MB=15               # Max upload size in MB (default: 15)
SCANNED_PAGE_MIN_CHARS=40           # Threshold to treat a PDF page as scanned (default: 40)
ENABLE_DOCLING=false                # Set true only if docling is installed
EASYOCR_LANGUAGES=en                # Comma-separated OCR languages (default: en)
EASYOCR_USE_GPU=false               # Set true only if CUDA-enabled PyTorch is installed
OPENROUTER_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free
LEASE_EXTRACTION_MAX_RETRIES=2      # Max retries on malformed JSON (default: 2)
LEASE_EXTRACTION_TIMEOUT_SECONDS=45 # OpenRouter request timeout in seconds (default: 45)
```

### Install Dependencies (Current Python Environment)
```powershell
cd backend
pip install -r requirements.txt
```

### Optional: Separate Python 3.12 Virtual Environment (for Docling / Heavy ML)
If you want to isolate Docling or PaddleOCR in Python 3.12 without affecting Python 3.14:
```powershell
# After installing Python 3.12 alongside 3.14
py -3.12 -m venv .venv312
.\.venv312\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r backend\requirements.txt
# Optional Docling:
pip install docling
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

Unit and API tests use generated in-memory PDFs/images and mocked OCR/LLM calls; no paid API calls are required.

---

## API Endpoints

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `POST` | `/extract-lease/` | Upload PDF/image → extract text/metadata → parse 20 JSON lease fields via OpenRouter |
| `POST` | `/ask/` | Ask questions about the last uploaded lease |
| `POST` | `/calculate-risk/` | Calculate weighted risk score (`0–100`) for extracted lease data |
| `POST` | `/generate-summary/` | Generate plain-English 200–300 word summary |
| `GET` | `/verify-vin/{vin}` | Validate 17-char VIN and decode via NHTSA vPIC API |

---

## AI Lease Extraction & Pydantic Validation (Stage 1, Task 3)

`backend/services/lease_extractor.py` and `backend/models/lease_schema.py` handle structured extraction:

- **Supported Lease Fields (25 total)**: All 20 original fields (`Agreement Number`, `Date of Agreement`, `Lessor Name`, `Lessor Contact`, `Lessee Name`, `Lessee Contact`, `Vehicle Brand`, `Vehicle Model`, `Vehicle VIN`, `Lease Amount`, `Monthly Payment`, `Interest Rate`, `Tenure`, `Allowed Mileage`, `Excess Mileage Fee`, `Insurance Requirement`, `Maintenance Responsibility`, `Early Termination Fee`, `Signatures`, `Notes`) plus 5 extended fields (`Vehicle Year`, `Down Payment`, `Acquisition Fee`, `Disposition Fee`, `Residual Value`).
- **Validation Status per Field**: `valid`, `missing`, `invalid`, or `ambiguous` (never invents missing values; preserves explicit zero values like `$0` / `0%`).
- **Numeric & Unit Normalization**: Normalizes `"$450/month"` (`450 USD/month`), `"$0.25 per mile"` (`0.25 USD/mile`), `"12,000 miles/year"` (`12000 miles/year`), `"3 years"` (`36 months`), `"4.5%"` (`4.5 percent`).
- **Mileage Safety**: `to_risk_scorer_dict()` ensures annual mileage values (`miles/year`) are **not** double-annualized when passed to `LeaseRiskScorer`.
- **Source Page & Evidence**: Matches extracted values back to page-wise text from `document_extractor.py` and attaches `source_page` + short `evidence` excerpt only when reliably found.
- **Error Handling & Bounded Retries**: Strips Markdown JSON fences, retries malformed JSON up to `LEASE_EXTRACTION_MAX_RETRIES`, and maps timeouts (`504`), rate limits (`429`), and API/JSON errors (`502`).

## PostgreSQL Database Setup (Stage 2, Task 4)

### 1. Install PostgreSQL & Python Driver
- Install PostgreSQL locally on Windows (e.g., from https://www.postgresql.org/download/windows/).
- Install the Python PostgreSQL driver (native `cp314` wheel available):
  ```powershell
  pip install "psycopg[binary]==3.3.10"
  ```

### 2. Create the Database
```sql
CREATE USER autolease WITH PASSWORD 'your_password';
CREATE DATABASE autolease OWNER autolease;
```

### 3. Configure Environment
Copy `backend/.env.example` to `backend/.env` and set `DATABASE_URL` and `OPENROUTER_API_KEY`:
```env
DATABASE_URL=postgresql+psycopg://autolease:your_password@localhost:5432/autolease
```

### 4. Run Alembic Migrations
```powershell
cd backend
python -m alembic upgrade head
```

### Database Schema
- `documents` (`id` UUID PK, `filename`, `file_type`, `upload_date`, `processing_status`, `page_count`, `extraction_method`)
- `extractions` (`id` UUID PK, `document_id` FK UNIQUE → `documents.id`, `extracted_text`, `structured_data` JSON, `risk_data` JSON, `structured_fields` JSON, `warnings` JSON, `extraction_attempts`, `created_at`)
- `document_pages` (`id` UUID PK, `document_id` FK → `documents.id`, `page_number`, `extracted_text`, `extraction_method`, `ocr_applied`, `ocr_confidence`, `warnings` JSON; UNIQUE `(document_id, page_number)`)
- `risk_reports` (`id` UUID PK, `document_id` FK → `documents.id`, `risk_score` 0–100, `risk_level`, `breakdown` JSON, `missing_fields` JSON, `notes` JSON, `created_at`)

### Document History Endpoints
| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/documents/` | List saved documents (newest first) |
| `GET` | `/documents/{document_id}` | Retrieve document metadata & page summaries |
| `GET` | `/documents/{document_id}/extraction` | Retrieve saved structured extraction |
| `GET` | `/documents/{document_id}/risk` | Retrieve latest saved risk report |

Downstream endpoints (`/ask/`, `/generate-summary/`, `/calculate-risk/`) accept an optional `?document_id=<uuid>` query parameter for strict document isolation; if omitted, they use the most recently saved document.

## Frontend Multi-Document Workflow (Stage 2, Task 5)

- **Document History Sidebar**: Opens `GET /documents/` to display saved lease documents with filename, upload date, processing status badge, file type, page count, and **Select** button (includes loading, empty, and error states).
- **Active Document Bar**: Shows the currently selected filename, processing status, and shortened `document_id` (hover for full UUID), with a quick **Switch Document** button.
- **Persistent Selection (`localStorage`)**: Only the non-sensitive `document_id` UUID is saved in `localStorage` (`autolease_selected_document_id`) to restore the active document after page reload. No lease text or API keys are stored in `localStorage`.
- **Strict Isolation**:
  - Switching documents immediately resets extraction, chat, risk, and summary panels so previous document data never lingers.
  - All document-specific requests build safe URLs via `URLSearchParams`:
    - `POST /ask/?document_id=<uuid>`
    - `POST /generate-summary/?document_id=<uuid>`
    - `POST /calculate-risk/?document_id=<uuid>`
  - Stale async requests are ignored using a monotonic request token counter (`activeRequestToken`).
  - Missing risk reports (`404` from `GET /documents/{id}/risk`) render an empty state prompting generation rather than an error.
- **Safe DOM Rendering**: Uses `createElement` + `textContent` instead of injecting untrusted document text via `innerHTML`.

## User Authentication & Document Ownership (Stage 3, Task 6)

- **Password Hashing**: Uses `argon2-cffi` (Argon2id). Plaintext passwords are never stored or logged.
- **Sessions**: Server-side revocable `user_sessions` table storing only the **SHA-256 hash** of each random session token, delivered via an **HTTP-only** cookie (`autolease_session`). Logout immediately revokes the session in the database and clears cookies.
- **CSRF Protection**: Double-submit cookie pattern (`autolease_csrf` readable by same-origin JS, sent as `X-CSRF-Token` header on state-changing requests, verified with `hmac.compare_digest` against the session's stored token).
- **Rate Limiting**: Sliding-window per-IP rate limiter on `/auth/register` and `/auth/login` (`AUTH_RATE_LIMIT_MAX_ATTEMPTS` / `AUTH_RATE_LIMIT_WINDOW_SECONDS`).
- **Document Ownership**: All `/extract-lease/`, `/ask/`, `/generate-summary/`, `/calculate-risk/`, and `/documents/` routes require authentication and strictly filter by `Document.user_id == current_user.id`. Unowned or missing documents return HTTP `404` to avoid disclosing existence.
- **Legacy Documents**: Migration `0002_auth_and_ownership` adds a **nullable** `documents.user_id` column so pre-existing records are preserved intact without assigning them to arbitrary users.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `POST` | `/auth/register` | Create account (Argon2id hash), start HTTP-only session |
| `POST` | `/auth/login` | Verify credentials, start HTTP-only session |
| `POST` | `/auth/logout` | Revoke active session and clear cookies (CSRF-protected) |
| `GET` | `/auth/me` | Restore authenticated user profile |

## Known Limitations

- **Storage**: Lease text and extracted JSON are stored in an in-memory dictionary (`document_memory`). Data resets on server restart (database integration planned for a later stage).
- **Authentication**: Login and signup forms are currently client-side only.
- **CPU-only PyTorch**: In the current environment, `torch.cuda.is_available()` is `False`, so EasyOCR runs on CPU by default.
- **Docling**: Integrated as an optional adapter (`ENABLE_DOCLING=true`); not installed by default to avoid multi-GB model downloads on 16 GB RAM / 4 GB VRAM hardware.
- **PaddleOCR**: Evaluated as an alternative OCR engine but not installed/integrated (requires PaddlePaddle runtime; EasyOCR is retained for simpler single-model memory footprint).
- **LLM JSON Parsing**: `/extract-lease/` expects valid JSON from the configured OpenRouter model.
