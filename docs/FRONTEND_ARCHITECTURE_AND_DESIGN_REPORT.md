# AutoLease – Complete Frontend Architecture & UI Documentation Report

> **Scope:** Read-only technical and visual documentation of the existing AutoLease frontend (`E:\car llm\frontend`), intended for planning a complete UI/UX redesign without breaking any existing functionality or backend contracts.

---

## 1. Project Frontend Directory Tree

```text
E:\car llm\frontend\
├── auth.html        # Public landing / marketing page (served at / by FastAPI)
├── login.html       # User login page (email + password)
├── signup.html      # User registration page (name, email, password, confirm, strength, terms)
├── index.html       # Main authenticated dashboard (5 feature sections + Document History)
├── script.js        # All client-side state, auth, API calls, DOM rendering, and navigation
├── style.css        # Single global stylesheet (light/dark overrides, landing, auth, dashboard)
└── car_logo.png     # Brand logo PNG used in headers, hero, auth forms, and footer
```

### External Assets
- **Google Fonts** (loaded via `<link>` in `auth.html`, `login.html`, `signup.html`, `index.html`):
  - `IBM Plex Mono` (weights `400, 500, 600, 700`)
  - `Inter` (weights `300, 400, 500, 600`)
- **Icons:** Inline `<svg>` icons (Feather/Lucide style, `stroke="currentColor"`, `stroke-width="2"`). No external icon library.
- **Frameworks / Build Tools:** None. Pure vanilla HTML5, CSS3, and ES6+ JavaScript served directly by FastAPI `StaticFiles` on port `8000`.

---

## 2. Complete Page Inventory

| Page | File | Route | Purpose |
| --- | --- | --- | --- |
| **Landing Page** | `frontend/auth.html` | `/` or `/auth.html` | Marketing hero, capabilities, 3-step how-it-works, benefits, CTA, footer, Log In / Sign Up links |
| **Login Page** | `frontend/login.html` | `/login.html` | Authenticates existing registered users via `POST /auth/login` |
| **Signup Page** | `frontend/signup.html` | `/signup.html` | Registers new users via `POST /auth/register` with strong password validation |
| **Main Dashboard** | `frontend/index.html` | `/index.html` | Authenticated workspace housing all 6 sidebar sections (AI Analysis, VIN, Risk, Chat, Summary, History) |

*(Note: Document Upload, Lease Extraction, AI Chatbot, Lease Summary, Risk Analysis, VIN Verification, and Document History are **sections** inside `index.html`, not separate HTML pages. There is no Profile/Settings page.)*

### Page-by-Page Breakdown
- **`auth.html`**:
  - **Header:** Brand mark (`car_logo.png`, `"AutoLease"`, `"Smart lease insights"`).
  - **Sections:** `.hero` (title, description, Log In / Sign Up buttons, `.hero__scanner`), `.features` (4 `.feature-card` items), `.how-it-works` (3 `.step` items), `.benefits` (4 `.benefits__item`), `.cta`, `.footer` (logo + `#` placeholder links + copyright).
  - **Links:** `login.html`, `signup.html`.
- **`login.html`**:
  - **Topbar:** `← Back` link to `auth.html`.
  - **Form (`.auth-form`):** `#loginEmail`, `#loginPassword` (with `.peek-button` calling `togglePasswordVisibility`), `#loginError`, `#loginSubmitBtn` (`"Log In"`).
  - **Footer link:** `signup.html`.
- **`signup.html`**:
  - **Topbar:** `← Back` link to `auth.html`.
  - **Form (`.auth-form`):** `#signupName`, `#signupEmail`, `#signupPassword` (with `.peek-button` + `#passwordStrengthFill` / `#passwordStrengthLabel`), `#signupConfirmPassword` (with `.peek-button`), `#signupTerms` checkbox, `#signupError`, `#signupSubmitBtn` (`"Create Account"`).
  - **Footer link:** `login.html`.
- **`index.html`** (Dashboard — see Section 3 for full detail).

---

## 3. Current Dashboard (`index.html`) – Detailed UI Analysis

1. **Main Application Header (`.app-header`):**
   - Fixed top bar (`z-index: 1000`), brand mark on left (`car_logo.png` + `"AutoLease"` / `"Smart lease insights"`).
   - Right side (`.header-user-actions`): `#currentUserLabel` (displays `Name (email)`) and `Log out` button (`onclick="logout()"`).
2. **Sidebar Navigation (`.sidebar-menu`):**
   - 6 `.sidebar-item` buttons with inline SVG icon + label:
     - `#nav-ai` → **AI Lease Analysis** (`showSection('ai')`)
     - `#nav-vin` → **VIN Verification** (`showSection('vin')`)
     - `#nav-risk` → **Lease Risk Score** (`showSection('risk')`)
     - `#nav-chat` → **AI Chat** (`showSection('chat')`)
     - `#nav-summary` → **Simple Contract Summary** (`showSection('summary')`)
     - `#nav-history` → **Document History** (`showSection('history')`)
3. **Active Document Bar (`#activeDocBar`, `.active-doc-bar`):**
   - Displayed at top of `.page` when a document is selected.
   - Shows `"Selected Document:"`, `#activeDocName`, `#activeDocStatus` (`.history-status-badge`), `#activeDocId` (shortened UUID with full UUID in `title`), and `"Switch Document"` button (`showSection('history')`).
4. **Welcome / Hero Section (`#introScreen`, `.intro-screen.main-hero`):**
   - Default visible panel on load (`display: flex`). Logo, `<h1>Extract Lease Insights in Seconds</h1>`, description, `"Get Started"` button (`showSection('ai')`), `.hero__scanner` animated line.
5. **AI Lease Analysis (`#section-ai`):**
   - Back button (`goBack()`), `.upload-row` (`<label for="fileInput">` `"Choose PDF/Image"`, hidden `#fileInput`, `"Extract"` `.upload-action` button calling `uploadFile()`).
   - `.result-panel` with `#loading` spinner, `<pre id="result" class="result-content">`.
   - `#uploadSuccessBanner` (`"Lease extracted successfully! Ask questions in"` + `"AI Chat →"` button).
6. **AI Chat (`#section-chat`):**
   - `.chat-section`: `#chatBox` (`.chat-messages` with `.message.bot-message` / `.message.user-message`), `.chat-input-row` (`#chatInput` with `onkeypress="handleChatKeyPress(event)"`, `.chat-send` button calling `sendChat()`).
7. **Lease Risk Score (`#section-risk`):**
   - `#risk-empty` empty state, `#risk-loading` spinner, `#risk-results` (`.risk-results-grid` 2-column layout: left `#risk-score-badge` + `#risk-score-notes` advisory box; right collapsible `#risk-breakdown-content` with 5 `.risk-factor` rows: Termination `40%`, Mileage `30%`, Excess Fee `20%`, Monthly Payment `5%`, Interest Rate `5%`), `#risk-missing-fields` alert, `#risk-generate-btn`, `#risk-regenerate-btn`.
8. **Simple Contract Summary (`#section-summary`):**
   - `#summary-empty`, `#summary-loading`, `#summary-results` (`#summary-text` with `.summary-section-heading`, `.summary-bullet`, `.summary-paragraph`), `#summary-generate-btn`, `#summary-regenerate-btn`.
9. **VIN Verification (`#section-vin`):**
   - `#vinInput` (`maxlength="17"`, Enter key support), `"Verify VIN"` button (`verifyVin()`), `#vin-loading`, `#vin-error`, `#vin-results` 4-row grid (`#vin-make`, `#vin-model`, `#vin-year`, `#vin-status`).
10. **Document History (`#section-history`):**
    - `.history-header` (`"Saved Lease Documents"` + `"Refresh"` button calling `loadDocumentHistory()`), `#history-loading`, `#history-error`, `#history-empty`, `#history-list` (`.history-item` rows with filename, status badge, date, type, page count, `"Select"` / `"Selected"` button).
11. **Footer:** Not present on `index.html` (present only on `auth.html`).

---

## 4. Design System Extraction (`frontend/style.css`)

### CSS Custom Properties (`:root`)
- **Primary / Accent:** `--accent: #0ea5e9`, `--accent-dark: #0369a1`, `--ring: rgba(14, 165, 233, 0.35)`
- **Ink / Text:** `--ink: #0f172a`, `--muted: #5b6478` (dark theme overrides use `#f8fafc`, `#e2e8f0`, `#cbd5e1`, `#94a3b8`)
- **Surfaces / Canvas:** `--surface: #ffffff`, `--canvas: #eef2f8`, `--bg-light: #f8fafc`, `--bg-lighter: #f1f5f9` (dark landing/dashboard uses `rgba(15, 23, 42, ...)` + `#0f172a` / `#1e293b` + cyan `#38bdf8` accents)
- **Borders:** `--border: rgba(15, 23, 42, 0.1)` (dark cards use `rgba(148, 163, 184, 0.22)`–`0.25`)
- **Semantic Colors:**
  - Success: `--success: #10b981` (`#059669` / `#6ee7b7` in badges)
  - Warning / Medium: `#f59e0b` / `#d97706` / `#fcd34d`
  - High Risk: `#f97316` / `#ea580c`
  - Error / Critical: `--error: #ef4444` (`#dc2626` / `#fca5a5` / `#fecaca`)
- **Shadows & Radii:**
  - `--shadow-sm` (`0 2px 4px rgba(15,23,42,0.05)`), `--shadow-md` (`0 4px 12px rgba(15,23,42,0.1)`), `--shadow-lg`, `--shadow-xl`
  - `--radius-sm: 8px`, `--radius-md: 12px`, `--radius-lg: 16px`
- **Background Gradient (base `body`):** `linear-gradient(135deg, #f8fafc 0%, #f1f5f9 50%, #e8eef7 100%)` (overridden by `.auth-landing` dark grid background).

### Typography & Components
- **Fonts:** `-apple-system, BlinkMacSystemFont, "Segoe UI", "Poppins", sans-serif` (base), `Inter` (body), `IBM Plex Mono` (code/IDs/metrics).
- **Key Component Classes:** `.btn`, `.btn-primary`, `.btn-outline`, `.card`, `.auth-form`, `.password-field`, `.peek-button`, `.strength-bar`, `.strength-fill`, `.terms-checkbox-label`, `.sidebar-menu`, `.sidebar-item`, `.active-doc-bar`, `.upload-row`, `.file-pill`, `.result-panel`, `.chat-messages`, `.message`, `.user-message`, `.bot-message`, `.risk-badge`, `.risk-factor`, `.risk-factor-bar-fill`, `.risk-severity-*`, `.history-item`, `.history-status-badge`, `.spinner`.

---

## 5. JavaScript Functionality Mapping (`frontend/script.js`)

| Function | Trigger | Endpoint | UI Elements Updated |
| --- | --- | --- | --- |
| `DOMContentLoaded` | Page load | `GET /auth/me`, `GET /documents/` | Redirects unauth to `login.html`; sets `#currentUserLabel`; loads history & saved doc |
| `handleLogin(event)` | `login.html` form submit | `POST /auth/login` | `#loginError`, `#loginSubmitBtn` (`"Signing in..."`), redirects to `index.html` |
| `handleSignup(event)` | `signup.html` form submit | `POST /auth/register` | `#signupError`, `#signupSubmitBtn` (`"Creating account..."`), redirects to `index.html` |
| `logout()` | Header Log out button | `POST /auth/logout` | Clears `localStorage`, resets panels, redirects to `login.html` |
| `uploadFile()` | `#section-ai` Extract button | `POST /extract-lease/` | `#loading`, `#result`, `#uploadSuccessBanner`, `#activeDocBar`, refreshes history |
| `loadDocumentHistory()` | Sidebar History / Refresh | `GET /documents/` | `#history-loading`, `#history-error`, `#history-empty`, `#history-list` |
| `selectDocument(id, nav)` | History item click / load | `GET /documents/{id}`, `/extraction`, `/risk` | Resets panels, `#activeDocBar`, `#result`, `#risk-results` or `#risk-empty` |
| `verifyVin()` | VIN button / Enter key | `GET /verify-vin/{vin}` | `#vin-loading`, `#vin-error`, `#vin-results` (`#vin-make/model/year/status`) |
| `sendChat()` | Chat Send / Enter key | `POST /ask/?document_id=...` | `#chatBox` (appends user & bot bubbles safely via `textContent`) |
| `generateRiskScore()` | Risk Generate / Re-analyze | `POST /calculate-risk/?document_id=...` | `#risk-loading`, `#risk-results`, `#risk-score-badge`, factor bars, `#risk-missing-fields` |
| `generateSummary()` | Summary Generate / Regen | `POST /generate-summary/?document_id=...` | `#summary-loading`, `#summary-results`, `#summary-text` |
| `togglePasswordVisibility()` | Eye icon click | None | Toggles `input.type` (`password`/`text`) & `aria-pressed` |
| `updatePasswordStrength()` | `#signupPassword` `oninput` | None | `#passwordStrengthFill` width/class & `#passwordStrengthLabel` |

---

## 6. Backend API Integration

| Feature | Frontend Function | Backend Endpoint | Method | Auth |
| --- | --- | --- | :---: | :---: |
| Register | `handleSignup` | `/auth/register` | `POST` | Public |
| Login | `handleLogin` | `/auth/login` | `POST` | Public |
| Logout | `logout` | `/auth/logout` | `POST` | Cookie + CSRF |
| Session Check | `DOMContentLoaded` | `/auth/me` | `GET` | Cookie |
| Upload & Extract | `uploadFile` | `/extract-lease/` | `POST` | Cookie + CSRF |
| List Documents | `loadDocumentHistory` | `/documents/` | `GET` | Cookie |
| Document Detail | `selectDocument` | `/documents/{document_id}` | `GET` | Cookie |
| Saved Extraction | `selectDocument` | `/documents/{document_id}/extraction` | `GET` | Cookie |
| Saved Risk Report | `selectDocument` | `/documents/{document_id}/risk` | `GET` | Cookie |
| AI Chat | `sendChat` | `/ask/?document_id=...` | `POST` | Cookie + CSRF |
| Summary | `generateSummary` | `/generate-summary/?document_id=...` | `POST` | Cookie + CSRF |
| Risk Calculation | `generateRiskScore` | `/calculate-risk/?document_id=...` | `POST` | Cookie + CSRF |
| VIN Verification | `verifyVin` | `/verify-vin/{vin}` | `GET` | Public (rate-limited) |

- **API Base URL:** Relative (`""`) when `window.location.port === "8000"`; otherwise `http://127.0.0.1:8000`.
- **Cookies & CSRF:** `fetchJson()` always sets `credentials: "include"` and attaches `X-CSRF-Token` from `autolease_csrf` cookie on non-GET requests. `401` responses trigger `handleSessionExpired()`.

---

## 7. Application State Management

- **`appState` (`script.js`):** `selectedDocumentId`, `selectedDocumentMeta`, `documents`, `uploadInProgress`, `activeRequestToken` (monotonic counter discarding stale async responses after document switches).
- **`authSubmitInProgress`:** Prevents duplicate login/signup submissions.
- **`localStorage`:** Stores **only** `autolease_selected_document_id` (UUID). No passwords, tokens, or lease text are stored in `localStorage` or `sessionStorage`.

---

## 8. Responsive Design Analysis

`frontend/style.css` defines breakpoints at **`max-width: 720px`** and **`max-width: 640px`**:
- Sidebar collapses/stacks at `<= 720px` (`.sidebar-item-label` hidden/adjusted).
- `.history-item` stacks vertically (`flex-direction: column`) at `<= 720px`.
- `.current-user-label` in `.app-header` hides at `<= 720px`.
- Risk results grid collapses to single column on narrow viewports.
- **Gap:** No dedicated tablet breakpoint (`768px–1024px`) or mobile drawer toggle for the sidebar.

---

## 9. User Journey & Navigation Flow

```mermaid
flowchart LR
    A["auth.html (Landing)"] --> B["signup.html"]
    A --> C["login.html"]
    B -->|POST /auth/register| D["index.html (Dashboard)"]
    C -->|POST /auth/login| D
    D -->|GET /auth/me 401| C
    D -->|Log Out -> POST /auth/logout| C
```

```mermaid
flowchart TD
    D["Dashboard (#introScreen)"] --> U["AI Lease Analysis (#section-ai)"]
    U -->|POST /extract-lease/| R["Risk Score (#section-risk)"]
    U -->|POST /extract-lease/| CH["AI Chat (#section-chat)"]
    U -->|POST /extract-lease/| S["Summary (#section-summary)"]
    D --> H["Document History (#section-history)"]
    H -->|Select Document| U
```

---

## 10. UI/UX Issues & Improvement Opportunities

- **Visual Consistency:** `style.css` mixes an older light-mode `:root` palette with later `.auth-landing` dark-theme overrides (`3,109` lines), making styling hard to maintain.
- **Navigation:** `auth.html` footer links (`About`, `Contact`, `Privacy Policy`) point to `#`; dashboard has no mobile hamburger/drawer for the sidebar.
- **Layout & Typography:** `<pre id="result">` renders raw key-value text instead of structured cards/tables; `Simple Contract Summ...` truncates in the sidebar.
- **Accessibility:** Several interactive elements use `<div onclick="...">` (e.g., `.sidebar-item`) instead of `<button>`; `alert()` is still used for empty/invalid file selection.
- **User Feedback:** No file drag-and-drop zone or selected filename preview before clicking Extract.

---

## 11. Functionality Preservation Checklist (Critical Contracts)

Any redesign **must** preserve these IDs, handlers, and contracts (or update `script.js` in lockstep):
- **Auth Pages:** `#loginEmail`, `#loginPassword`, `#loginError`, `#loginSubmitBtn`, `handleLogin(event)`; `#signupName`, `#signupEmail`, `#signupPassword`, `#signupConfirmPassword`, `#signupTerms`, `#signupError`, `#signupSubmitBtn`, `handleSignup(event)`, `togglePasswordVisibility()`, `updatePasswordStrength()`.
- **Header & Nav:** `#currentUserLabel`, `logout()`, `#introScreen`, `#section-ai`, `#section-vin`, `#section-risk`, `#section-chat`, `#section-summary`, `#section-history`, `showSection()`, `goBack()`.
- **Active Doc & History:** `#activeDocBar`, `#activeDocName`, `#activeDocStatus`, `#activeDocId`, `#history-loading`, `#history-error`, `#history-empty`, `#history-list`, `loadDocumentHistory()`, `selectDocument()`.
- **Upload / Chat / Risk / Summary / VIN:** `#fileInput`, `#loading`, `#result`, `#uploadSuccessBanner`, `uploadFile()`, `#chatBox`, `#chatInput`, `sendChat()`, `handleChatKeyPress()`, `#risk-empty`, `#risk-loading`, `#risk-results`, `#risk-score-badge`, `#risk-score-number`, `#risk-score-label`, `#risk-score-notes`, `#risk-factor-*-value/bar/score/severity`, `#risk-missing-fields`, `#risk-missing-list`, `#risk-generate-btn`, `#risk-regenerate-btn`, `generateRiskScore()`, `#summary-empty`, `#summary-loading`, `#summary-results`, `#summary-text`, `#summary-generate-btn`, `#summary-regenerate-btn`, `generateSummary()`, `#vinInput`, `#vin-loading`, `#vin-error`, `#vin-results`, `#vin-make/model/year/status`, `verifyVin()`.
- **Security Contracts:** `credentials: "include"`, `X-CSRF-Token` from `autolease_csrf` cookie, `Cache-Control: no-store` headers, and no tokens/passwords in `localStorage`.

---

## 12. Manual Screenshot Capture Instructions

*(No browser automation was run in this documentation-only pass.)* To capture reference screenshots before redesigning:
1. Start the server: `cd "E:\car llm\backend"; python main.py`.
2. Open `http://127.0.0.1:8000/` in Chrome/Edge (`F12` → Device Toolbar for `1440×900` desktop and `390×844` mobile).
3. Capture full-page screenshots (`Ctrl+Shift+P` → *"Capture full size screenshot"*) of: `auth.html`, `login.html`, `signup.html`, and `index.html` (Hero, AI Lease Analysis, Risk Score, AI Chat, Summary, VIN, Document History) using a synthetic test account and synthetic PDF.
