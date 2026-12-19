// ==========================================================================
// AutoLease Frontend — Multi-Document State & API Configuration
// ==========================================================================

// Centralized API base URL: use relative paths when served by FastAPI (:8000),
// otherwise fall back to local backend dev server.
const API_BASE_URL =
    typeof window !== "undefined" &&
    window.location &&
    window.location.port === "8000"
        ? ""
        : "http://127.0.0.1:8000";

// Only the non-sensitive selected document UUID is stored in localStorage.
const STORAGE_KEY_SELECTED_DOC = "autolease_selected_document_id";
const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const appState = {
    selectedDocumentId: null,
    selectedDocumentMeta: null,
    documents: [],
    uploadInProgress: false,
    // Incremented whenever the active document changes so stale async responses are ignored.
    activeRequestToken: 0,
};

function isValidUuid(value) {
    return typeof value === "string" && UUID_REGEX.test(value.trim());
}

function buildApiUrl(path, params) {
    const base = API_BASE_URL || window.location.origin;
    const url = new URL(path, base);
    if (params && typeof params === "object") {
        for (const [key, value] of Object.entries(params)) {
            if (value !== undefined && value !== null && value !== "") {
                url.searchParams.set(key, String(value));
            }
        }
    }
    return API_BASE_URL ? url.toString() : url.pathname + url.search;
}

function saveSelectedDocumentId(documentId) {
    if (isValidUuid(documentId)) {
        appState.selectedDocumentId = documentId;
        try {
            localStorage.setItem(STORAGE_KEY_SELECTED_DOC, documentId);
        } catch (_err) {
            // Ignore storage quota / privacy mode errors.
        }
    }
}

function clearSelectedDocumentId() {
    appState.selectedDocumentId = null;
    appState.selectedDocumentMeta = null;
    try {
        localStorage.removeItem(STORAGE_KEY_SELECTED_DOC);
    } catch (_err) {
        // Ignore storage errors.
    }
    renderActiveDocumentBar();
}

function readSavedDocumentId() {
    try {
        const raw = localStorage.getItem(STORAGE_KEY_SELECTED_DOC);
        return isValidUuid(raw) ? raw.trim() : null;
    } catch (_err) {
        return null;
    }
}

const CSRF_COOKIE_NAME = "autolease_csrf";

function getCookie(name) {
    if (typeof document === "undefined" || !document.cookie) return "";
    const prefix = name + "=";
    const parts = document.cookie.split(";");
    for (let i = 0; i < parts.length; i += 1) {
        const part = parts[i].trim();
        if (part.startsWith(prefix)) {
            return decodeURIComponent(part.slice(prefix.length));
        }
    }
    return "";
}

function handleSessionExpired() {
    clearSelectedDocumentId();
    resetDocumentPanels();
    if (document.getElementById("section-history")) {
        window.location.href = "login.html";
    }
}

async function fetchJson(url, options) {
    const opts = Object.assign({}, options || {});
    opts.credentials = "include";
    const method = String(opts.method || "GET").toUpperCase();
    if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
        const csrfToken = getCookie(CSRF_COOKIE_NAME);
        if (csrfToken) {
            opts.headers = Object.assign({}, opts.headers || {}, {
                "X-CSRF-Token": csrfToken,
            });
        }
    }

    const response = await fetch(url, opts);
    let data = null;
    try {
        data = await response.json();
    } catch (_err) {
        data = null;
    }

    if (response.status === 401 && !String(url).includes("/auth/login") && !String(url).includes("/auth/register")) {
        handleSessionExpired();
    }

    return { response, data };
}

function setEmptyStateMessage(containerEl, messageText, showUploadButton) {
    if (!containerEl) return;
    const msgBox = containerEl.querySelector(".risk-empty-message, .summary-empty-message");
    if (!msgBox) return;

    msgBox.textContent = "";
    const p = document.createElement("p");
    p.textContent = messageText;
    msgBox.appendChild(p);

    if (showUploadButton) {
        const btn = document.createElement("button");
        btn.className = "btn btn-primary";
        btn.type = "button";
        btn.textContent = "Upload Document";
        btn.addEventListener("click", () => showSection("ai"));
        msgBox.appendChild(btn);
    }
}

function renderActiveDocumentBar() {
    const bar = document.getElementById("activeDocBar");
    const nameEl = document.getElementById("activeDocName");
    const statusEl = document.getElementById("activeDocStatus");
    const idEl = document.getElementById("activeDocId");
    if (!bar || !nameEl || !statusEl || !idEl) return;

    if (!appState.selectedDocumentId) {
        bar.style.display = "none";
        return;
    }

    const meta = appState.selectedDocumentMeta;
    nameEl.textContent = (meta && meta.filename) || "Selected document";
    const statusText = (meta && meta.processing_status) || "saved";
    statusEl.textContent = statusText;
    statusEl.className = "history-status-badge status-" + String(statusText).toLowerCase();
    idEl.textContent = "ID: " + appState.selectedDocumentId.slice(0, 8) + "...";
    idEl.title = appState.selectedDocumentId;
    bar.style.display = "flex";
}

function resetDocumentPanels() {
    // Clear extraction output
    const result = document.getElementById("result");
    const successBanner = document.getElementById("uploadSuccessBanner");
    if (result) result.textContent = "";
    if (successBanner) successBanner.style.display = "none";

    // Reset chat panel
    const chatBox = document.getElementById("chatBox");
    const chatInput = document.getElementById("chatInput");
    if (chatBox) {
        chatBox.textContent = "";
        appendChatMessage(
            "bot",
            appState.selectedDocumentId
                ? "Hi! I can answer any questions about the selected lease. What would you like to know?"
                : "Hi! Upload or select a lease document first, then I can answer your questions about it."
        );
    }
    if (chatInput) chatInput.value = "";

    // Reset risk panel
    const riskResults = document.getElementById("risk-results");
    const riskLoading = document.getElementById("risk-loading");
    const riskEmpty = document.getElementById("risk-empty");
    const riskGenBtn = document.getElementById("risk-generate-btn");
    const riskRegenBtn = document.getElementById("risk-regenerate-btn");
    if (riskResults) riskResults.style.display = "none";
    if (riskLoading) riskLoading.style.display = "none";
    if (riskEmpty) {
        setEmptyStateMessage(
            riskEmpty,
            appState.selectedDocumentId
                ? "No risk report generated for this document yet."
                : "Upload or select a lease document first to analyze its risk level.",
            !appState.selectedDocumentId
        );
        riskEmpty.style.display = "flex";
    }
    if (riskGenBtn) riskGenBtn.style.display = appState.selectedDocumentId ? "block" : "none";
    if (riskRegenBtn) riskRegenBtn.style.display = "none";

    // Reset summary panel
    const summaryResults = document.getElementById("summary-results");
    const summaryLoading = document.getElementById("summary-loading");
    const summaryEmpty = document.getElementById("summary-empty");
    const summaryText = document.getElementById("summary-text");
    const sumGenBtn = document.getElementById("summary-generate-btn");
    const sumRegenBtn = document.getElementById("summary-regenerate-btn");
    if (summaryResults) summaryResults.style.display = "none";
    if (summaryLoading) summaryLoading.style.display = "none";
    if (summaryText) summaryText.textContent = "";
    if (summaryEmpty) {
        setEmptyStateMessage(
            summaryEmpty,
            appState.selectedDocumentId
                ? "Generate a plain-language summary for the selected lease document."
                : "Upload or select a lease document first to generate a plain-language summary.",
            !appState.selectedDocumentId
        );
        summaryEmpty.style.display = "flex";
    }
    if (sumGenBtn) sumGenBtn.style.display = appState.selectedDocumentId ? "block" : "none";
    if (sumRegenBtn) sumRegenBtn.style.display = "none";
}

function appendChatMessage(role, text) {
    const chatBox = document.getElementById("chatBox");
    if (!chatBox) return null;
    const msg = document.createElement("div");
    msg.className = "message " + (role === "user" ? "user-message" : "bot-message");
    const span = document.createElement("span");
    span.textContent = String(text ?? "");
    msg.appendChild(span);
    chatBox.appendChild(msg);
    chatBox.scrollTop = chatBox.scrollHeight;
    return msg;
}

function formatUploadDate(isoString) {
    if (!isoString) return "Unknown date";
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) return String(isoString);
    return parsed.toLocaleString(undefined, {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
    });
}

// ==========================================================================
// Navigation
// ==========================================================================

function resetSectionView() {
    const sections = document.querySelectorAll(".page-content");
    for (let i = 0; i < sections.length; i += 1) {
        sections[i].style.display = "none";
    }
    const navItems = document.querySelectorAll(".sidebar-menu .sidebar-item");
    for (let j = 0; j < navItems.length; j += 1) {
        navItems[j].classList.remove("active");
    }
}

function goBack() {
    resetSectionView();
    const hero = document.getElementById("introScreen");
    if (hero) hero.style.display = "flex";
}

function showSection(name) {
    const hero = document.getElementById("introScreen");
    if (hero) hero.style.display = "none";

    resetSectionView();

    const target = document.getElementById("section-" + name);
    if (target) {
        target.style.display = "";
    } else {
        return;
    }

    const navItem = document.getElementById("nav-" + name);
    if (navItem) {
        navItem.classList.add("active");
    }

    if (name === "history") {
        loadDocumentHistory();
    }
}

// ==========================================================================
// Document History & Selection
// ==========================================================================

function renderDocumentHistory() {
    const listEl = document.getElementById("history-list");
    const emptyEl = document.getElementById("history-empty");
    if (!listEl || !emptyEl) return;

    listEl.textContent = "";

    if (!appState.documents.length) {
        listEl.style.display = "none";
        emptyEl.style.display = "flex";
        return;
    }

    emptyEl.style.display = "none";
    listEl.style.display = "flex";

    appState.documents.forEach((doc) => {
        const isSelected = doc.id === appState.selectedDocumentId;

        const row = document.createElement("div");
        row.className = "history-item" + (isSelected ? " selected" : "");
        row.setAttribute("role", "button");
        row.setAttribute("tabindex", "0");

        const details = document.createElement("div");
        details.className = "history-item-details";

        const titleRow = document.createElement("div");
        titleRow.className = "history-item-title-row";

        const nameEl = document.createElement("span");
        nameEl.className = "history-item-name";
        nameEl.textContent = doc.filename || "Untitled document";
        titleRow.appendChild(nameEl);

        const badge = document.createElement("span");
        const statusText = doc.processing_status || "saved";
        badge.className = "history-status-badge status-" + String(statusText).toLowerCase();
        badge.textContent = statusText;
        titleRow.appendChild(badge);

        const metaRow = document.createElement("div");
        metaRow.className = "history-item-meta";
        const pageLabel = doc.page_count === 1 ? "1 page" : `${doc.page_count || 0} pages`;
        metaRow.textContent = `${formatUploadDate(doc.upload_date)} • ${doc.file_type || "doc"} • ${pageLabel}`;

        details.appendChild(titleRow);
        details.appendChild(metaRow);

        const actionBtn = document.createElement("button");
        actionBtn.type = "button";
        actionBtn.className = isSelected ? "btn btn-outline history-select-btn" : "btn btn-primary history-select-btn";
        actionBtn.textContent = isSelected ? "Selected" : "Select";
        actionBtn.addEventListener("click", (event) => {
            event.stopPropagation();
            selectDocument(doc.id, true);
        });

        row.addEventListener("click", () => selectDocument(doc.id, true));
        row.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                selectDocument(doc.id, true);
            }
        });

        row.appendChild(details);
        row.appendChild(actionBtn);
        listEl.appendChild(row);
    });
}

async function loadDocumentHistory() {
    const loadingEl = document.getElementById("history-loading");
    const errorEl = document.getElementById("history-error");
    const emptyEl = document.getElementById("history-empty");
    const listEl = document.getElementById("history-list");

    if (!loadingEl || !errorEl || !emptyEl || !listEl) return;

    loadingEl.style.display = "flex";
    errorEl.style.display = "none";
    errorEl.textContent = "";
    emptyEl.style.display = "none";
    listEl.style.display = "none";

    try {
        const { response, data } = await fetchJson(buildApiUrl("/documents/"));
        loadingEl.style.display = "none";

        if (!response.ok || !data || data.status !== "success") {
            errorEl.textContent = (data && data.message) || "Unable to load document history.";
            errorEl.style.display = "block";
            return;
        }

        appState.documents = Array.isArray(data.documents) ? data.documents : [];
        renderDocumentHistory();
    } catch (_error) {
        loadingEl.style.display = "none";
        errorEl.textContent = "Backend is unavailable. Make sure the AutoLease server is running.";
        errorEl.style.display = "block";
    }
}

async function selectDocument(documentId, navigateToAnalysis = false) {
    if (!isValidUuid(documentId)) {
        clearSelectedDocumentId();
        resetDocumentPanels();
        return;
    }

    const requestToken = ++appState.activeRequestToken;
    saveSelectedDocumentId(documentId);
    appState.selectedDocumentMeta = null;
    renderActiveDocumentBar();
    resetDocumentPanels();
    renderDocumentHistory();

    const resultEl = document.getElementById("result");

    try {
        // 1. Load document metadata
        const metaRes = await fetchJson(
            buildApiUrl("/documents/" + encodeURIComponent(documentId))
        );
        if (requestToken !== appState.activeRequestToken) return;

        if (metaRes.response.status === 404 || metaRes.response.status === 400) {
            clearSelectedDocumentId();
            resetDocumentPanels();
            renderDocumentHistory();
            if (resultEl) {
                resultEl.textContent = "Selected document was not found. Please upload or select another document.";
            }
            return;
        }

        if (!metaRes.response.ok || !metaRes.data || metaRes.data.status !== "success") {
            if (resultEl) {
                resultEl.textContent = (metaRes.data && metaRes.data.message) || "Could not load document details.";
            }
            return;
        }

        appState.selectedDocumentMeta = metaRes.data.document || null;
        renderActiveDocumentBar();

        // 2. Load saved extraction
        const extRes = await fetchJson(
            buildApiUrl("/documents/" + encodeURIComponent(documentId) + "/extraction")
        );
        if (requestToken !== appState.activeRequestToken) return;

        if (extRes.response.ok && extRes.data && extRes.data.status === "success" && extRes.data.extraction) {
            if (resultEl) {
                resultEl.textContent = formatOutput({
                    status: "success",
                    document_id: documentId,
                    data: extRes.data.extraction.structured_data,
                });
            }
        }

        // 3. Load saved risk report if available (404 = not generated yet, NOT an error)
        const riskRes = await fetchJson(
            buildApiUrl("/documents/" + encodeURIComponent(documentId) + "/risk")
        );
        if (requestToken !== appState.activeRequestToken) return;

        const riskResults = document.getElementById("risk-results");
        const riskEmpty = document.getElementById("risk-empty");
        const riskGenBtn = document.getElementById("risk-generate-btn");
        const riskRegenBtn = document.getElementById("risk-regenerate-btn");

        if (riskRes.response.status === 404) {
            if (riskResults) riskResults.style.display = "none";
            if (riskEmpty) {
                setEmptyStateMessage(
                    riskEmpty,
                    "No risk report generated for this document yet. Click below to analyze risk.",
                    false
                );
                riskEmpty.style.display = "flex";
            }
            if (riskGenBtn) riskGenBtn.style.display = "block";
            if (riskRegenBtn) riskRegenBtn.style.display = "none";
        } else if (
            riskRes.response.ok &&
            riskRes.data &&
            riskRes.data.status === "success" &&
            riskRes.data.risk_report
        ) {
            displayRiskScore(riskRes.data.risk_report);
            if (riskEmpty) riskEmpty.style.display = "none";
            if (riskResults) riskResults.style.display = "grid";
            if (riskGenBtn) riskGenBtn.style.display = "none";
            if (riskRegenBtn) riskRegenBtn.style.display = "block";
        }

        if (navigateToAnalysis) {
            showSection("ai");
        }
    } catch (_error) {
        if (requestToken !== appState.activeRequestToken) return;
        if (resultEl) {
            resultEl.textContent = "Error: Backend is unavailable while loading selected document.";
        }
    }
}

// ==========================================================================
// VIN Verification
// ==========================================================================

function isValidVin(vin) {
    return /^[A-HJ-NPR-Z0-9]{17}$/.test(vin);
}

async function verifyVin() {
    const vinInput = document.getElementById("vinInput");
    const vinLoading = document.getElementById("vin-loading");
    const vinError = document.getElementById("vin-error");
    const vinResults = document.getElementById("vin-results");
    const vinMake = document.getElementById("vin-make");
    const vinModel = document.getElementById("vin-model");
    const vinYear = document.getElementById("vin-year");
    const vinStatus = document.getElementById("vin-status");

    if (!vinInput || !vinLoading || !vinError || !vinResults || !vinMake || !vinModel || !vinYear || !vinStatus) {
        return;
    }

    const vin = String(vinInput.value || "").trim().toUpperCase();
    vinInput.value = vin;

    vinError.style.display = "none";
    vinError.textContent = "";
    vinResults.style.display = "none";

    if (!isValidVin(vin)) {
        vinError.textContent = "Invalid VIN. VIN must be 17 characters and must not contain I, O, or Q.";
        vinError.style.display = "block";
        return;
    }

    vinLoading.style.display = "flex";

    try {
        const { response, data } = await fetchJson(
            buildApiUrl("/verify-vin/" + encodeURIComponent(vin)),
            { method: "GET" }
        );

        vinLoading.style.display = "none";

        if (!response.ok || (data && data.status === "error")) {
            vinError.textContent = (data && data.message) || "Error fetching VIN data";
            vinError.style.display = "block";
            return;
        }

        if (!data || data.status !== "Verified" || !data.vin_data) {
            vinError.textContent = "VIN not found";
            vinError.style.display = "block";
            return;
        }

        vinMake.textContent = data.vin_data.make || "N/A";
        vinModel.textContent = data.vin_data.model || "N/A";
        vinYear.textContent = data.vin_data.model_year || "N/A";
        vinStatus.textContent = data.status || "N/A";
        vinResults.style.display = "grid";
    } catch (_error) {
        vinLoading.style.display = "none";
        vinError.textContent = "Error fetching VIN data";
        vinError.style.display = "block";
    }
}

// ==========================================================================
// File Upload & Extraction
// ==========================================================================

async function uploadFile() {
    if (appState.uploadInProgress) {
        return;
    }

    const fileInput = document.getElementById("fileInput");
    const result = document.getElementById("result");
    const loading = document.getElementById("loading");
    const successBanner = document.getElementById("uploadSuccessBanner");
    const uploadBtn = document.querySelector(".upload-action");

    if (!fileInput || !fileInput.files.length) {
        alert("Please select a PDF or image file.");
        return;
    }

    const file = fileInput.files[0];
    const allowedTypes = new Set([
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/jpg",
        "image/webp",
        "image/bmp",
        "image/tiff",
    ]);

    if (file.type && !allowedTypes.has(file.type)) {
        alert("Unsupported file type. Upload a PDF or an image (PNG/JPG/WebP/BMP/TIFF).");
        fileInput.value = "";
        return;
    }

    const formData = new FormData();
    formData.append("file", file);

    appState.uploadInProgress = true;
    const uploadToken = ++appState.activeRequestToken;

    if (uploadBtn) uploadBtn.disabled = true;
    if (loading) loading.style.display = "flex";
    if (result) result.textContent = "";
    if (successBanner) successBanner.style.display = "none";

    try {
        const { response, data } = await fetchJson(buildApiUrl("/extract-lease/"), {
            method: "POST",
            body: formData,
        });

        if (loading) loading.style.display = "none";

        if (!response.ok || !data || data.status !== "success") {
            if (successBanner) successBanner.style.display = "none";
            const errMsg =
                (data && (data.message || data.detail || data.error)) ||
                "Failed to extract lease document.";
            if (result) result.textContent = "Error: " + errMsg;
            return;
        }

        if (uploadToken !== appState.activeRequestToken) {
            return;
        }

        if (isValidUuid(data.document_id)) {
            saveSelectedDocumentId(data.document_id);
        }

        appState.selectedDocumentMeta = {
            id: data.document_id,
            filename: (data.extraction && data.extraction.filename) || file.name,
            file_type: (data.extraction && data.extraction.file_type) || "",
            processing_status: "success",
            page_count: (data.extraction && data.extraction.page_count) || 0,
            extraction_method: (data.extraction && data.extraction.extraction_method) || "",
        };

        resetDocumentPanels();
        renderActiveDocumentBar();

        if (result) result.textContent = formatOutput(data);
        if (successBanner) successBanner.style.display = "flex";

        loadDocumentHistory();
    } catch (error) {
        if (loading) loading.style.display = "none";
        if (result) result.textContent = "Error: " + (error.message || "Network error during upload.");
    } finally {
        appState.uploadInProgress = false;
        if (uploadBtn) uploadBtn.disabled = false;
    }
}

// ==========================================================================
// Authentication (Backend HTTP-only Cookie Sessions + CSRF)
// ==========================================================================

function displayCurrentUser(user) {
    const label = document.getElementById("currentUserLabel");
    if (!label) return;
    if (user && (user.name || user.email)) {
        label.textContent = user.name ? `${user.name} (${user.email})` : user.email;
    } else {
        label.textContent = "";
    }
}

function showIntroPanel(panel) {
    const loginPanel = document.getElementById("loginPanel");
    const signupPanel = document.getElementById("signupPanel");
    const loginTab = document.getElementById("loginTab");
    const signupTab = document.getElementById("signupTab");

    if (!loginPanel || !signupPanel || !loginTab || !signupTab) return;

    const isLogin = panel === "login";
    loginPanel.style.display = isLogin ? "grid" : "none";
    signupPanel.style.display = isLogin ? "none" : "grid";
    loginTab.classList.toggle("active", isLogin);
    signupTab.classList.toggle("active", !isLogin);
}

function showApp() {
    const introScreen = document.getElementById("introScreen");
    const appPage = document.getElementById("appPage");
    if (introScreen && appPage) {
        introScreen.style.display = "none";
        appPage.style.display = "grid";
        return;
    }
    window.location.href = "index.html";
}

let authSubmitInProgress = false;

async function handleLogin(event) {
    if (event) event.preventDefault();
    if (authSubmitInProgress) return;

    const emailInput = document.getElementById("loginEmail");
    const passwordInput = document.getElementById("loginPassword");
    const errorBox = document.getElementById("loginError");
    const submitBtn = document.getElementById("loginSubmitBtn") || document.querySelector(".auth-submit");
    if (!emailInput || !passwordInput || !errorBox) return;

    errorBox.textContent = "";

    const emailResult = validateEmail(emailInput.value);
    if (!emailResult.isValid) {
        errorBox.textContent = emailResult.message;
        return;
    }

    if (!passwordInput.value) {
        errorBox.textContent = "Password is required.";
        return;
    }

    authSubmitInProgress = true;
    const originalLabel = submitBtn ? submitBtn.textContent : "";
    if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = "Signing in...";
    }
    try {
        const { response, data } = await fetchJson(buildApiUrl("/auth/login"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                email: emailResult.normalized,
                password: passwordInput.value,
            }),
        });

        if (!response.ok || !data || data.status !== "success") {
            errorBox.textContent = (data && (data.message || data.detail)) || "Invalid email or password.";
            return;
        }

        window.location.href = "index.html";
    } catch (_error) {
        errorBox.textContent = "Unable to reach the server. Please try again.";
    } finally {
        authSubmitInProgress = false;
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.textContent = originalLabel || "Log In";
        }
    }
}

async function handleSignup(event) {
    if (event) event.preventDefault();
    if (authSubmitInProgress) return;

    const nameInput = document.getElementById("signupName");
    const emailInput = document.getElementById("signupEmail");
    const passwordInput = document.getElementById("signupPassword");
    const confirmInput = document.getElementById("signupConfirmPassword");
    const termsCheckbox = document.getElementById("signupTerms");
    const errorBox = document.getElementById("signupError");
    const submitBtn = document.getElementById("signupSubmitBtn") || document.querySelector(".auth-submit");
    if (!nameInput || !emailInput || !passwordInput || !errorBox) return;

    errorBox.textContent = "";

    const nameClean = String(nameInput.value || "").trim();
    if (nameClean.length < 2 || nameClean.length > 120) {
        errorBox.textContent = "Name must be between 2 and 120 characters.";
        return;
    }

    const emailResult = validateEmail(emailInput.value);
    if (!emailResult.isValid) {
        errorBox.textContent = emailResult.message;
        return;
    }

    const passwordResult = validatePassword(passwordInput.value, emailResult.normalized);
    if (!passwordResult.isValid) {
        errorBox.textContent = passwordResult.message;
        return;
    }

    if (!confirmInput || passwordInput.value !== confirmInput.value) {
        errorBox.textContent = "Passwords do not match.";
        return;
    }

    if (termsCheckbox && !termsCheckbox.checked) {
        errorBox.textContent = "Please accept the Terms of Service and Privacy Policy.";
        return;
    }

    authSubmitInProgress = true;
    const originalLabel = submitBtn ? submitBtn.textContent : "";
    if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = "Creating account...";
    }
    try {
        const { response, data } = await fetchJson(buildApiUrl("/auth/register"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                name: nameClean,
                email: emailResult.normalized,
                password: passwordInput.value,
                confirm_password: confirmInput.value,
            }),
        });

        if (!response.ok || !data || data.status !== "success") {
            errorBox.textContent = (data && (data.message || data.detail)) || "Unable to create account.";
            return;
        }

        window.location.href = "index.html";
    } catch (_error) {
        errorBox.textContent = "Unable to reach the server. Please try again.";
    } finally {
        authSubmitInProgress = false;
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.textContent = originalLabel || "Create Account";
        }
    }
}

function validateEmail(rawEmail) {
    const trimmed = String(rawEmail || "").trim();
    if (!trimmed) {
        return { isValid: false, message: "Email is required." };
    }
    if (trimmed.length > 254) {
        return { isValid: false, message: "Email must be 254 characters or fewer." };
    }
    if (/\s/.test(trimmed)) {
        return { isValid: false, message: "Email cannot contain spaces." };
    }
    const atCount = (trimmed.match(/@/g) || []).length;
    if (atCount !== 1) {
        return { isValid: false, message: "Email must contain exactly one @ symbol." };
    }
    const emailRegex = /^(?=.{1,254}$)(?=.{1,64}@)[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63})$/;
    if (!emailRegex.test(trimmed)) {
        return { isValid: false, message: "Enter a valid email address (example: name@domain.com)." };
    }
    return { isValid: true, normalized: trimmed.toLowerCase() };
}

function validatePassword(rawPassword, email) {
    // Do NOT trim or silently modify passwords.
    const password = typeof rawPassword === "string" ? rawPassword : "";
    if (!password) {
        return { isValid: false, message: "Password is required." };
    }
    if (password.length < 12) {
        return { isValid: false, message: "Password must be at least 12 characters long." };
    }
    if (password.length > 128) {
        return { isValid: false, message: "Password must be 128 characters or fewer." };
    }
    if (!/[A-Z]/.test(password)) {
        return { isValid: false, message: "Password must include at least one uppercase letter." };
    }
    if (!/[a-z]/.test(password)) {
        return { isValid: false, message: "Password must include at least one lowercase letter." };
    }
    if (!/[0-9]/.test(password)) {
        return { isValid: false, message: "Password must include at least one number." };
    }
    if (!/[^A-Za-z0-9\s]/.test(password)) {
        return { isValid: false, message: "Password must include at least one special character." };
    }
    if (email) {
        const emailLower = String(email).trim().toLowerCase();
        const pwLower = password.toLowerCase();
        const localPart = emailLower.split("@")[0] || "";
        if (emailLower && pwLower.includes(emailLower)) {
            return { isValid: false, message: "Password must not contain your email address." };
        }
        if (localPart.length >= 4 && pwLower.includes(localPart)) {
            return { isValid: false, message: "Password must not contain your email username." };
        }
    }
    return { isValid: true };
}

function togglePasswordVisibility(inputId, buttonEl) {
    const input = document.getElementById(inputId);
    if (!input) return;
    const willShow = input.type === "password";
    input.type = willShow ? "text" : "password";
    if (buttonEl) {
        buttonEl.setAttribute("aria-pressed", String(willShow));
        buttonEl.setAttribute("aria-label", willShow ? "Hide password" : "Show password");
    }
}

function updatePasswordStrength() {
    const pwInput = document.getElementById("signupPassword");
    const fillEl = document.getElementById("passwordStrengthFill");
    const labelEl = document.getElementById("passwordStrengthLabel");
    if (!pwInput || !fillEl || !labelEl) return;

    const pw = pwInput.value || "";
    if (!pw) {
        fillEl.style.width = "0%";
        fillEl.className = "strength-fill";
        labelEl.textContent = "Use 12+ chars with uppercase, lowercase, number, and symbol";
        return;
    }

    let score = 0;
    if (pw.length >= 12) score += 1;
    if (pw.length >= 16) score += 1;
    if (/[A-Z]/.test(pw)) score += 1;
    if (/[a-z]/.test(pw)) score += 1;
    if (/[0-9]/.test(pw)) score += 1;
    if (/[^A-Za-z0-9\s]/.test(pw)) score += 1;

    if (score <= 2) {
        fillEl.style.width = "25%";
        fillEl.className = "strength-fill strength-weak";
        labelEl.textContent = "Weak password";
    } else if (score <= 4) {
        fillEl.style.width = "55%";
        fillEl.className = "strength-fill strength-fair";
        labelEl.textContent = "Fair — add length or missing character types";
    } else if (score === 5) {
        fillEl.style.width = "80%";
        fillEl.className = "strength-fill strength-good";
        labelEl.textContent = "Good password";
    } else {
        fillEl.style.width = "100%";
        fillEl.className = "strength-fill strength-strong";
        labelEl.textContent = "Strong password";
    }
}

function peekPassword(inputId, shouldShow) {
    const input = document.getElementById(inputId);
    if (!input) return;
    input.type = shouldShow ? "text" : "password";
}

async function logout() {
    try {
        await fetchJson(buildApiUrl("/auth/logout"), {
            method: "POST",
        });
    } catch (_error) {
        // Still clear local UI state even if network fails.
    }
    clearSelectedDocumentId();
    resetDocumentPanels();
    displayCurrentUser(null);
    const fileInput = document.getElementById("fileInput");
    if (fileInput) fileInput.value = "";
    window.location.href = "login.html";
}

// ==========================================================================
// Output Formatter
// ==========================================================================

function formatOutput(data) {
    if (!data || typeof data !== "object") {
        return String(data || "No data returned.");
    }
    if (data.error) {
        return "Error: " + data.error;
    }

    const lines = [];
    for (const [key, value] of Object.entries(data)) {
        if (key === "structured_fields") {
            continue; // Keep output concise; structured_fields available via API
        }
        if (Array.isArray(value)) {
            const items = value.length ? value.join(", ") : "None";
            lines.push(`${key}: ${items}`);
        } else if (value && typeof value === "object") {
            lines.push(`${key}:`);
            for (const [innerKey, innerValue] of Object.entries(value)) {
                lines.push(`  - ${innerKey}: ${innerValue ?? "N/A"}`);
            }
        } else {
            lines.push(`${key}: ${value ?? "N/A"}`);
        }
    }
    return lines.join("\n");
}

// ==========================================================================
// AI Chat (document_id-scoped)
// ==========================================================================

function handleChatKeyPress(event) {
    if (event && event.key === "Enter") {
        event.preventDefault();
        sendChat();
    }
}

async function sendChat() {
    const chatInput = document.getElementById("chatInput");
    const chatBox = document.getElementById("chatBox");
    if (!chatInput || !chatBox) return;

    const question = chatInput.value.trim();
    if (!question) return;

    if (!isValidUuid(appState.selectedDocumentId)) {
        appendChatMessage("bot", "Please upload or select a lease document first before asking questions.");
        return;
    }

    const requestToken = appState.activeRequestToken;
    const docId = appState.selectedDocumentId;

    appendChatMessage("user", question);
    chatInput.value = "";

    const loadingMsg = document.createElement("div");
    loadingMsg.className = "message bot-message loading";
    const spinnerSpan = document.createElement("span");
    const spinner = document.createElement("div");
    spinner.className = "chat-spinner";
    spinnerSpan.appendChild(spinner);
    loadingMsg.appendChild(spinnerSpan);
    chatBox.appendChild(loadingMsg);
    chatBox.scrollTop = chatBox.scrollHeight;

    try {
        const { response, data } = await fetchJson(
            buildApiUrl("/ask/", { document_id: docId }),
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(question),
            }
        );

        loadingMsg.remove();
        if (requestToken !== appState.activeRequestToken) return;

        if (!response.ok || !data || data.status === "error") {
            appendChatMessage("bot", (data && data.message) || "Error answering question.");
            return;
        }

        appendChatMessage("bot", data.answer || data.message || "No answer returned.");
    } catch (error) {
        loadingMsg.remove();
        if (requestToken !== appState.activeRequestToken) return;
        appendChatMessage("bot", "Error: " + (error.message || "Backend unavailable."));
    }
}

// ==========================================================================
// Lease Risk Score (document_id-scoped)
// ==========================================================================

async function generateRiskScore() {
    const riskResults = document.getElementById("risk-results");
    const riskEmpty = document.getElementById("risk-empty");
    const riskLoading = document.getElementById("risk-loading");
    const generateBtn = document.getElementById("risk-generate-btn");
    const regenerateBtn = document.getElementById("risk-regenerate-btn");

    if (!isValidUuid(appState.selectedDocumentId)) {
        if (riskEmpty) {
            setEmptyStateMessage(
                riskEmpty,
                "Please upload or select a lease document first to calculate its risk score.",
                true
            );
            riskEmpty.style.display = "flex";
        }
        if (riskResults) riskResults.style.display = "none";
        return;
    }

    const requestToken = appState.activeRequestToken;
    const docId = appState.selectedDocumentId;

    if (riskEmpty) riskEmpty.style.display = "none";
    if (riskResults) riskResults.style.display = "none";
    if (riskLoading) riskLoading.style.display = "flex";
    if (generateBtn) generateBtn.disabled = true;
    if (regenerateBtn) regenerateBtn.disabled = true;

    try {
        const { response, data } = await fetchJson(
            buildApiUrl("/calculate-risk/", { document_id: docId }),
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
            }
        );

        if (requestToken !== appState.activeRequestToken) return;
        if (riskLoading) riskLoading.style.display = "none";

        if (!response.ok || !data || data.status === "error") {
            setEmptyStateMessage(
                riskEmpty,
                (data && data.message) || "Unable to calculate risk score for this document.",
                true
            );
            if (riskEmpty) riskEmpty.style.display = "flex";
            if (generateBtn) generateBtn.style.display = "none";
            if (regenerateBtn) regenerateBtn.style.display = "none";
            return;
        }

        displayRiskScore(data);
        if (riskResults) riskResults.style.display = "grid";
        if (generateBtn) generateBtn.style.display = "none";
        if (regenerateBtn) regenerateBtn.style.display = "block";
    } catch (error) {
        if (requestToken !== appState.activeRequestToken) return;
        if (riskLoading) riskLoading.style.display = "none";
        setEmptyStateMessage(
            riskEmpty,
            "Error: " + (error.message || "Backend unavailable."),
            false
        );
        if (riskEmpty) riskEmpty.style.display = "flex";
    } finally {
        if (generateBtn) generateBtn.disabled = false;
        if (regenerateBtn) regenerateBtn.disabled = false;
    }
}

function displayRiskScore(data) {
    const riskScore = data.risk_score ?? 0;
    const riskLevel = data.risk_level || "Unknown";
    const breakdown = data.breakdown || {};
    const missingFields = data.missing_fields || [];
    const notes = data.notes || "";

    const badge = document.getElementById("risk-score-badge");
    const scoreNumber = document.getElementById("risk-score-number");
    const scoreLabel = document.getElementById("risk-score-label");
    const scoreNotes = document.getElementById("risk-score-notes");

    if (badge) badge.className = "risk-badge " + String(riskLevel).toLowerCase();
    if (scoreNumber) scoreNumber.textContent = riskScore;
    if (scoreLabel) scoreLabel.textContent = riskLevel + " Risk";

    if (scoreNotes) {
        scoreNotes.textContent = "";
        const noteLines = Array.isArray(notes) ? notes : String(notes).split("\n");
        noteLines.forEach((line) => {
            const trimmed = String(line || "").trim();
            if (!trimmed) return;
            const div = document.createElement("div");
            div.className = "risk-note-line";
            div.textContent = trimmed;
            scoreNotes.appendChild(div);
        });
    }

    updateRiskFactor("termination", breakdown["Early Termination Fee"]);
    updateRiskFactor("mileage", breakdown["Allowed Mileage"]);
    updateRiskFactor("excess-fee", breakdown["Excess Mileage Fee"]);
    updateRiskFactor("payment", breakdown["Monthly Payment"]);
    updateRiskFactor("interest", breakdown["Interest Rate"]);

    const missingFieldsDiv = document.getElementById("risk-missing-fields");
    const missingList = document.getElementById("risk-missing-list");
    if (missingFieldsDiv && missingList) {
        if (missingFields.length > 0) {
            missingList.textContent = "Please clarify: " + missingFields.join(", ");
            missingFieldsDiv.style.display = "flex";
        } else {
            missingFieldsDiv.style.display = "none";
        }
    }
}

function updateRiskFactor(factorId, factorData) {
    if (!factorData) return;

    const score = factorData.score ?? 0;
    const severity = factorData.severity || "Unknown";
    const value = factorData.value || "N/A";

    const valueEl = document.getElementById(`risk-factor-${factorId}-value`);
    const barEl = document.getElementById(`risk-factor-${factorId}-bar`);
    const scoreEl = document.getElementById(`risk-factor-${factorId}-score`);
    const severityEl = document.getElementById(`risk-factor-${factorId}-severity`);

    if (valueEl) valueEl.textContent = value;
    if (barEl) {
        barEl.style.width = score + "%";
        barEl.className = "risk-factor-bar-fill " + String(severity).toLowerCase();
    }
    if (scoreEl) scoreEl.textContent = score + "/100";
    if (severityEl) {
        severityEl.textContent = severity;
        severityEl.className = "risk-severity risk-severity-" + String(severity).toLowerCase();
    }
}

function toggleRiskBreakdown() {
    const content = document.getElementById("risk-breakdown-content");
    const btn = document.querySelector(".risk-toggle-btn");
    if (!content) return;

    if (content.style.display === "grid") {
        content.style.display = "none";
        if (btn) btn.classList.add("collapsed");
    } else {
        content.style.display = "grid";
        if (btn) btn.classList.remove("collapsed");
    }
}

// ==========================================================================
// Simple Contract Summary (document_id-scoped)
// ==========================================================================

async function generateSummary() {
    const summaryResults = document.getElementById("summary-results");
    const summaryEmpty = document.getElementById("summary-empty");
    const summaryLoading = document.getElementById("summary-loading");
    const generateBtn = document.getElementById("summary-generate-btn");
    const regenerateBtn = document.getElementById("summary-regenerate-btn");

    if (!isValidUuid(appState.selectedDocumentId)) {
        setEmptyStateMessage(
            summaryEmpty,
            "Please upload or select a lease document first to generate a plain-language summary.",
            true
        );
        if (summaryEmpty) summaryEmpty.style.display = "flex";
        if (summaryResults) summaryResults.style.display = "none";
        return;
    }

    const requestToken = appState.activeRequestToken;
    const docId = appState.selectedDocumentId;

    if (summaryEmpty) summaryEmpty.style.display = "none";
    if (summaryResults) summaryResults.style.display = "none";
    if (summaryLoading) summaryLoading.style.display = "flex";
    if (generateBtn) generateBtn.disabled = true;
    if (regenerateBtn) regenerateBtn.disabled = true;

    try {
        const { response, data } = await fetchJson(
            buildApiUrl("/generate-summary/", { document_id: docId }),
            {
                method: "POST",
                headers: { "Content-Type": "application/json" },
            }
        );

        if (requestToken !== appState.activeRequestToken) return;
        if (summaryLoading) summaryLoading.style.display = "none";

        if (!response.ok || !data || data.status === "error") {
            setEmptyStateMessage(
                summaryEmpty,
                (data && data.message) || "Unable to generate summary for this document.",
                true
            );
            if (summaryEmpty) summaryEmpty.style.display = "flex";
            if (generateBtn) generateBtn.style.display = "none";
            if (regenerateBtn) regenerateBtn.style.display = "none";
            return;
        }

        displaySummary(data);
        if (summaryResults) summaryResults.style.display = "block";
        if (generateBtn) generateBtn.style.display = "none";
        if (regenerateBtn) regenerateBtn.style.display = "block";
    } catch (error) {
        if (requestToken !== appState.activeRequestToken) return;
        if (summaryLoading) summaryLoading.style.display = "none";
        setEmptyStateMessage(
            summaryEmpty,
            "Error: " + (error.message || "Backend unavailable."),
            false
        );
        if (summaryEmpty) summaryEmpty.style.display = "flex";
    } finally {
        if (generateBtn) generateBtn.disabled = false;
        if (regenerateBtn) regenerateBtn.disabled = false;
    }
}

function displaySummary(data) {
    const summaryText = document.getElementById("summary-text");
    if (!summaryText || !data || !data.summary) return;

    summaryText.textContent = "";
    const lines = String(data.summary).split("\n");
    lines.forEach((line) => {
        const trimmed = line.trim();
        const div = document.createElement("div");

        if (trimmed === "") {
            div.className = "summary-paragraph-break";
        } else if (trimmed.includes("**")) {
            div.className = "summary-section-heading";
            div.textContent = trimmed.replace(/\*\*/g, "").trim();
        } else if (trimmed.startsWith("-")) {
            div.className = "summary-bullet";
            div.textContent = trimmed.replace(/^\-\s*/, "").trim();
        } else {
            div.className = "summary-paragraph";
            div.textContent = trimmed;
        }

        summaryText.appendChild(div);
    });
}

// ==========================================================================
// Exports for inline HTML event handlers & Initialization
// ==========================================================================

window.goBack = goBack;
window.showSection = showSection;
window.verifyVin = verifyVin;
window.uploadFile = uploadFile;
window.sendChat = sendChat;
window.handleChatKeyPress = handleChatKeyPress;
window.generateRiskScore = generateRiskScore;
window.toggleRiskBreakdown = toggleRiskBreakdown;
window.generateSummary = generateSummary;
window.loadDocumentHistory = loadDocumentHistory;
window.selectDocument = selectDocument;
window.togglePasswordVisibility = togglePasswordVisibility;
window.updatePasswordStrength = updatePasswordStrength;

document.addEventListener("DOMContentLoaded", async () => {
    const isDashboard = Boolean(document.getElementById("section-history"));
    const isAuthFormPage = Boolean(document.getElementById("loginEmail") || document.getElementById("signupEmail"));

    if (isAuthFormPage) {
        // Clear any browser-autofilled values so login/signup fields always start blank.
        const clearAuthInputs = () => {
            ["loginEmail", "loginPassword", "signupName", "signupEmail", "signupPassword", "signupConfirmPassword"].forEach((id) => {
                const el = document.getElementById(id);
                if (el) el.value = "";
            });
        };
        clearAuthInputs();
        setTimeout(clearAuthInputs, 150);

        // If already authenticated, send straight to the dashboard.
        try {
            const { response, data } = await fetchJson(buildApiUrl("/auth/me"));
            if (response.ok && data && data.status === "success" && data.user) {
                window.location.href = "index.html";
            }
        } catch (_err) {
            // Leave user on login/signup page if backend unreachable.
        }
        return;
    }

    if (!isDashboard) {
        return;
    }

    // Dashboard requires an active authenticated session.
    try {
        const { response, data } = await fetchJson(buildApiUrl("/auth/me"));
        if (!response.ok || !data || data.status !== "success" || !data.user) {
            clearSelectedDocumentId();
            window.location.href = "login.html";
            return;
        }
        displayCurrentUser(data.user);
    } catch (_err) {
        return;
    }

    const savedId = readSavedDocumentId();
    await loadDocumentHistory();
    if (savedId) {
        selectDocument(savedId, false);
    }
});
