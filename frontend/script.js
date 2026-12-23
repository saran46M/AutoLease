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
    selectedDocumentData: null,
    documents: [],
    historySearchQuery: "",
    historyStatusFilter: "all",
    pendingDeleteDoc: null,
    deleteInProgress: false,
    uploadInProgress: false,
    vinInProgress: false,
    chatInProgress: false,
    summaryInProgress: false,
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
        renderSelectedDocumentCard();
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

    const quickNotice = document.getElementById("dbQuickActionNotice");
    if (quickNotice) quickNotice.style.display = "none";

    renderSelectedDocumentCard();
    updateRiskDocContext();
    updateVinLeaseHint();
    updateAiAssistantContext();
    updateSummaryContext();
}

function resetDocumentPanels() {
    appState.selectedDocumentData = null;
    // Clear extraction output
    const result = document.getElementById("result");
    const successBanner = document.getElementById("uploadSuccessBanner");
    const resultsContainer = document.getElementById("daResultsContainer");
    const metaStrip = document.getElementById("daMetaStrip");
    const categoryGrid = document.getElementById("daCategoryGrid");
    const warningsBox = document.getElementById("daWarningsBox");
    if (result) result.textContent = "";
    if (successBanner) successBanner.style.display = "none";
    if (resultsContainer) resultsContainer.style.display = "none";
    if (metaStrip) metaStrip.textContent = "";
    if (categoryGrid) categoryGrid.textContent = "";
    if (warningsBox) {
        warningsBox.style.display = "none";
        warningsBox.textContent = "";
    }
    clearUploadError();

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
    const riskGaugeFill = document.getElementById("riskScoreGaugeFill");
    if (riskGaugeFill) {
        riskGaugeFill.style.width = "0%";
        riskGaugeFill.className = "risk-gauge-fill";
    }
    updateRiskDocContext();
    updateVinLeaseHint();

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
    if (sumGenBtn) sumGenBtn.style.display = appState.selectedDocumentId ? "inline-flex" : "none";
    if (sumRegenBtn) sumRegenBtn.style.display = "none";
    const sumCopyBtn = document.getElementById("summary-copy-btn");
    if (sumCopyBtn) {
        sumCopyBtn.style.display = "none";
        sumCopyBtn.textContent = "Copy Summary";
    }
    const sumBanner = document.getElementById("summaryStatusBanner");
    if (sumBanner) {
        sumBanner.style.display = "none";
        sumBanner.textContent = "";
    }
    const chatErr = document.getElementById("chatValidationError");
    if (chatErr) {
        chatErr.style.display = "none";
        chatErr.textContent = "";
    }
    updateAiAssistantContext();
    updateSummaryContext();
}

function updateAiAssistantContext() {
    const docPill = document.getElementById("chatDocContext");
    const statusPill = document.getElementById("chatStatusPill");
    const statusText = document.getElementById("chatStatusText");
    const noDocBanner = document.getElementById("chatNoDocBanner");
    const suggestions = document.getElementById("chatSuggestions");

    const hasDoc = Boolean(isValidUuid(appState.selectedDocumentId));
    const docName = (appState.selectedDocumentMeta && appState.selectedDocumentMeta.filename) || "Selected lease document";

    if (docPill) {
        docPill.textContent = hasDoc ? "Active Lease: " + docName : "No document selected";
        docPill.className = hasDoc ? "ai-doc-pill has-doc" : "ai-doc-pill";
    }
    if (statusPill && statusText) {
        statusPill.className = hasDoc ? "ai-status-pill is-ready" : "ai-status-pill";
        statusText.textContent = hasDoc ? "Document Ready" : "Select a lease";
    }
    if (noDocBanner) {
        noDocBanner.style.display = hasDoc ? "none" : "flex";
    }
    if (suggestions) {
        suggestions.style.display = hasDoc ? "flex" : "none";
    }
}

function updateSummaryContext() {
    const docPill = document.getElementById("summaryDocContext");
    if (!docPill) return;
    const hasDoc = Boolean(isValidUuid(appState.selectedDocumentId));
    const docName = (appState.selectedDocumentMeta && appState.selectedDocumentMeta.filename) || "Selected lease document";
    docPill.textContent = hasDoc ? "Active Lease: " + docName : "No document selected";
    docPill.className = hasDoc ? "ai-doc-pill has-doc" : "ai-doc-pill";
}

function isSafeHttpUrl(rawUrl) {
    try {
        const parsed = new URL(String(rawUrl || "").trim());
        return parsed.protocol === "http:" || parsed.protocol === "https:";
    } catch (_err) {
        return false;
    }
}

function renderInlineMarkdown(parent, text) {
    const tokenRegex = /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|\[[^\]]+\]\([^)]+\)|\*[^*\n]+\*|_[^_\n]+_)/g;
    let lastIndex = 0;
    let match;

    while ((match = tokenRegex.exec(text)) !== null) {
        if (match.index > lastIndex) {
            parent.appendChild(document.createTextNode(text.slice(lastIndex, match.index)));
        }

        const token = match[0];
        if (token.startsWith("`") && token.endsWith("`")) {
            const code = document.createElement("code");
            code.className = "md-code";
            code.textContent = token.slice(1, -1);
            parent.appendChild(code);
        } else if (
            (token.startsWith("**") && token.endsWith("**")) ||
            (token.startsWith("__") && token.endsWith("__"))
        ) {
            const strong = document.createElement("strong");
            renderInlineMarkdown(strong, token.slice(2, -2));
            parent.appendChild(strong);
        } else if (
            (token.startsWith("*") && token.endsWith("*")) ||
            (token.startsWith("_") && token.endsWith("_"))
        ) {
            const em = document.createElement("em");
            renderInlineMarkdown(em, token.slice(1, -1));
            parent.appendChild(em);
        } else if (token.startsWith("[")) {
            const linkMatch = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);
            if (linkMatch && isSafeHttpUrl(linkMatch[2])) {
                const a = document.createElement("a");
                a.className = "md-link";
                a.href = linkMatch[2].trim();
                a.target = "_blank";
                a.rel = "noopener noreferrer";
                renderInlineMarkdown(a, linkMatch[1]);
                parent.appendChild(a);
            } else {
                parent.appendChild(document.createTextNode(token));
            }
        } else {
            parent.appendChild(document.createTextNode(token));
        }

        lastIndex = tokenRegex.lastIndex;
    }

    if (lastIndex < text.length) {
        parent.appendChild(document.createTextNode(text.slice(lastIndex)));
    }
}

function renderMarkdownSafe(container, rawText) {
    container.textContent = "";
    const normalized = String(rawText ?? "").replace(/\r\n?/g, "\n");
    const lines = normalized.split("\n");

    let i = 0;
    while (i < lines.length) {
        const line = lines[i];
        const trimmed = line.trim();

        if (!trimmed) {
            i += 1;
            continue;
        }

        // Fenced code block ```...```
        if (trimmed.startsWith("```")) {
            const codeLines = [];
            i += 1;
            while (i < lines.length && !lines[i].trim().startsWith("```")) {
                codeLines.push(lines[i]);
                i += 1;
            }
            if (i < lines.length) i += 1;
            const pre = document.createElement("pre");
            pre.className = "md-pre";
            const code = document.createElement("code");
            code.textContent = codeLines.join("\n");
            pre.appendChild(code);
            container.appendChild(pre);
            continue;
        }

        // Headings (#, ##, ###, ####)
        const headingMatch = /^(#{1,4})\s+(.+)$/.exec(trimmed);
        if (headingMatch) {
            const level = headingMatch[1].length;
            const tag = level === 1 ? "h3" : level === 2 ? "h4" : "h5";
            const h = document.createElement(tag);
            h.className = level === 1 ? "md-h1" : level === 2 ? "md-h2" : "md-h3";
            renderInlineMarkdown(h, headingMatch[2].trim());
            container.appendChild(h);
            i += 1;
            continue;
        }

        // Unordered list (- item, * item, or malformed "* * item")
        if (/^\s*(?:[-*+]\s+)+.+/.test(line)) {
            const ul = document.createElement("ul");
            ul.className = "md-list";
            while (i < lines.length && /^\s*(?:[-*+]\s+)+.+/.test(lines[i])) {
                const itemText = lines[i].replace(/^\s*(?:[-*+]\s+)+/, "").trim();
                const li = document.createElement("li");
                renderInlineMarkdown(li, itemText);
                ul.appendChild(li);
                i += 1;
            }
            container.appendChild(ul);
            continue;
        }

        // Ordered list (1. item, 2) item)
        if (/^\s*\d+[.)]\s+.+/.test(line)) {
            const ol = document.createElement("ol");
            ol.className = "md-list md-list--ordered";
            while (i < lines.length && /^\s*\d+[.)]\s+.+/.test(lines[i])) {
                const itemText = lines[i].replace(/^\s*\d+[.)]\s+/, "").trim();
                const li = document.createElement("li");
                renderInlineMarkdown(li, itemText);
                ol.appendChild(li);
                i += 1;
            }
            container.appendChild(ol);
            continue;
        }

        // Paragraph (collect consecutive plain lines until blank/block boundary)
        const paraLines = [];
        while (
            i < lines.length &&
            lines[i].trim() !== "" &&
            !lines[i].trim().startsWith("```") &&
            !/^(#{1,4})\s+/.test(lines[i].trim()) &&
            !/^\s*(?:[-*+]\s+)+.+/.test(lines[i]) &&
            !/^\s*\d+[.)]\s+.+/.test(lines[i])
        ) {
            paraLines.push(lines[i].trim());
            i += 1;
        }
        const p = document.createElement("p");
        p.className = "md-p";
        paraLines.forEach((pLine, idx) => {
            if (idx > 0) p.appendChild(document.createElement("br"));
            renderInlineMarkdown(p, pLine);
        });
        container.appendChild(p);
    }
}

function appendChatMessage(role, text, isError = false) {
    const chatBox = document.getElementById("chatBox");
    if (!chatBox) return null;
    const isUser = role === "user";
    const msg = document.createElement("div");
    msg.className = "message " + (isUser ? "user-message" : "bot-message") + (isError ? " is-error" : "");

    const meta = document.createElement("span");
    meta.className = "chat-bubble-meta";
    meta.textContent = isUser ? "You" : "AutoLease AI";

    const body = document.createElement("div");
    body.className = "chat-bubble-body" + (!isUser && !isError ? " chat-bubble-body--markdown" : "");
    if (!isUser && !isError) {
        renderMarkdownSafe(body, text);
    } else {
        body.textContent = String(text ?? "");
    }

    msg.appendChild(meta);
    msg.appendChild(body);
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

const SECTION_META = {
    dashboard: { title: "Dashboard" },
    ai: { title: "Analyze Lease" },
    risk: { title: "Risk Analysis" },
    chat: { title: "AI Assistant" },
    summary: { title: "Contract Summary" },
    vin: { title: "VIN Verification" },
    history: { title: "Document History" },
};

function updateHeaderContext(sectionKey) {
    const meta = SECTION_META[sectionKey] || SECTION_META.dashboard;
    document.title = `${meta.title} – AutoLease`;
}

let sidebarCollapseTimer = null;

function setDesktopSidebarExpanded(expanded) {
    const sidebar = document.getElementById("dashboardSidebar");
    const isDesktop = window.innerWidth >= 1024;
    const shouldExpand = Boolean(expanded && isDesktop);
    document.body.classList.toggle("al-sidebar-expanded", shouldExpand);
    if (sidebar) {
        sidebar.setAttribute("aria-expanded", String(shouldExpand));
    }
}

function collapseSidebarAfterNavigation() {
    if (sidebarCollapseTimer) {
        window.clearTimeout(sidebarCollapseTimer);
        sidebarCollapseTimer = null;
    }
    toggleProfileMenu(false);
    setDesktopSidebarExpanded(false);
    toggleMobileSidebar(false);
}

function isProfileMenuOpen() {
    const menu = document.getElementById("sidebarProfileMenu");
    return Boolean(menu && menu.style.display !== "none");
}

function toggleProfileMenu(forceState) {
    const trigger = document.getElementById("sidebarUserCard");
    const menu = document.getElementById("sidebarProfileMenu");
    if (!trigger || !menu) return;

    const shouldOpen =
        typeof forceState === "boolean"
            ? forceState
            : menu.style.display === "none";

    if (shouldOpen) {
        const rect = trigger.getBoundingClientRect();
        const isDesktop = window.innerWidth >= 1024;
        const isExpanded = document.body.classList.contains("al-sidebar-expanded");
        const leftPos = !isDesktop || isExpanded
            ? Math.max(12, Math.round(rect.left))
            : Math.round(rect.right + 10);
        const bottomPos = Math.max(12, Math.round(window.innerHeight - rect.top + 8));
        menu.style.left = `${leftPos}px`;
        menu.style.bottom = `${bottomPos}px`;
        menu.style.display = "block";
    } else {
        menu.style.display = "none";
    }

    trigger.setAttribute("aria-expanded", String(shouldOpen));
}

function initHoverSidebar() {
    const sidebar = document.getElementById("dashboardSidebar");
    if (!sidebar) return;

    try {
        localStorage.removeItem("autolease_sidebar_collapsed");
    } catch (_err) {
        // Ignore storage errors in restricted environments.
    }

    setDesktopSidebarExpanded(false);

    const clearCollapseTimer = () => {
        if (sidebarCollapseTimer) {
            window.clearTimeout(sidebarCollapseTimer);
            sidebarCollapseTimer = null;
        }
    };

    const scheduleCollapse = () => {
        clearCollapseTimer();
        sidebarCollapseTimer = window.setTimeout(() => {
            sidebarCollapseTimer = null;
            if (window.innerWidth < 1024 || isProfileMenuOpen()) return;
            const pointerInside = sidebar.matches(":hover");
            const focusInside = sidebar.contains(document.activeElement);
            if (!pointerInside && !focusInside) {
                setDesktopSidebarExpanded(false);
            }
        }, 180);
    };

    sidebar.addEventListener("mouseenter", () => {
        if (window.innerWidth < 1024) return;
        clearCollapseTimer();
        setDesktopSidebarExpanded(true);
    });

    sidebar.addEventListener("mouseleave", () => {
        if (window.innerWidth < 1024) return;
        scheduleCollapse();
    });

    sidebar.addEventListener("focusin", () => {
        if (window.innerWidth < 1024) return;
        clearCollapseTimer();
        setDesktopSidebarExpanded(true);
    });

    sidebar.addEventListener("focusout", (event) => {
        if (window.innerWidth < 1024) return;
        if (!sidebar.contains(event.relatedTarget)) {
            scheduleCollapse();
        }
    });
}

function initSidebarEntranceAnimation() {
    const sidebar = document.getElementById("dashboardSidebar");
    if (!sidebar) return;
    const prefersReduced =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced || window.innerWidth < 1024) return;

    sidebar.classList.add("is-entering");
    window.setTimeout(() => {
        sidebar.classList.remove("is-entering");
    }, 1150);
}

window.addEventListener("resize", () => {
    if (window.innerWidth >= 1024) {
        document.body.classList.remove("al-drawer-open");
    } else {
        setDesktopSidebarExpanded(false);
    }
});

function toggleMobileSidebar(forceState) {
    const sidebar = document.getElementById("dashboardSidebar");
    const overlay = document.getElementById("dashboardOverlay");
    const toggleBtn = document.getElementById("mobileSidebarToggle");
    if (!sidebar || !overlay) return;

    const shouldOpen =
        typeof forceState === "boolean"
            ? forceState
            : !sidebar.classList.contains("is-open");

    sidebar.classList.toggle("is-open", shouldOpen);
    overlay.classList.toggle("is-visible", shouldOpen);
    document.body.classList.toggle("al-drawer-open", shouldOpen && window.innerWidth < 1024);
    if (toggleBtn) {
        toggleBtn.setAttribute("aria-expanded", String(shouldOpen));
        toggleBtn.setAttribute("aria-label", shouldOpen ? "Close navigation" : "Open navigation");
    }
}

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
    const dashNav = document.getElementById("nav-dashboard");
    if (dashNav) dashNav.classList.add("active");
    updateHeaderContext("dashboard");
    collapseSidebarAfterNavigation();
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

    updateHeaderContext(name);
    collapseSidebarAfterNavigation();

    if (name === "history") {
        loadDocumentHistory();
    }
}

function renderSelectedDocumentCard() {
    const titleEl = document.getElementById("dbSelectedDocTitle");
    const statusEl = document.getElementById("dbSelectedDocStatus");
    const descEl = document.getElementById("dbSelectedDocDesc");
    const primaryBtn = document.getElementById("dbSelectedDocPrimaryBtn");
    const secondaryBtn = document.getElementById("dbSelectedDocSecondaryBtn");
    if (!titleEl || !descEl || !primaryBtn || !secondaryBtn) return;

    if (!isValidUuid(appState.selectedDocumentId)) {
        titleEl.textContent = "No document selected";
        if (statusEl) {
            statusEl.style.display = "none";
            statusEl.textContent = "";
        }
        descEl.textContent = "Select a saved lease or analyze a new agreement to unlock risk scoring, AI Q&A, and contract summaries.";
        primaryBtn.textContent = "Analyze Lease";
        primaryBtn.onclick = () => showSection("ai");
        secondaryBtn.textContent = "Document History";
        secondaryBtn.onclick = () => showSection("history");
        return;
    }

    const meta = appState.selectedDocumentMeta || {};
    const filename = meta.filename || "Selected lease document";
    const statusRaw = meta.processing_status || "saved";
    const pageLabel = meta.page_count === 1 ? "1 page" : `${meta.page_count || 0} pages`;
    const typeLabel = meta.file_type ? String(meta.file_type).toUpperCase() : "DOCUMENT";

    titleEl.textContent = filename;
    if (statusEl) {
        statusEl.textContent = formatDocumentStatusLabel(statusRaw);
        statusEl.className = "history-status-badge status-" + String(statusRaw).toLowerCase();
        statusEl.style.display = "inline-flex";
    }
    descEl.textContent = `${typeLabel} • ${pageLabel}${meta.upload_date ? " • Uploaded " + formatUploadDate(meta.upload_date) : ""}`;
    primaryBtn.textContent = "Open Analysis";
    primaryBtn.onclick = () => showSection("ai");
    secondaryBtn.textContent = "Switch Document";
    secondaryBtn.onclick = () => showSection("history");
}

function openDocumentFeature(sectionName) {
    const quickNotice = document.getElementById("dbQuickActionNotice");
    const quickNoticeText = document.getElementById("dbQuickActionNoticeText");
    if (isValidUuid(appState.selectedDocumentId)) {
        if (quickNotice) quickNotice.style.display = "none";
        showSection(sectionName);
        return;
    }
    if (quickNotice && quickNoticeText) {
        const label = sectionName === "risk" ? "Risk Analysis" : "AI Assistant";
        quickNoticeText.textContent = `Select a saved document or analyze a new lease first to open ${label}.`;
        quickNotice.style.display = "flex";
    }
}

function renderWorkspaceInsights(docs) {
    const listEl = document.getElementById("dbWorkspaceInsightsList");
    if (!listEl) return;
    listEl.textContent = "";

    const addItem = (label, value) => {
        const li = document.createElement("li");
        li.className = "db-insights-item";
        const lSpan = document.createElement("span");
        lSpan.className = "db-insights-item__label";
        lSpan.textContent = label;
        const vSpan = document.createElement("span");
        vSpan.className = "db-insights-item__value";
        vSpan.textContent = value;
        li.appendChild(lSpan);
        li.appendChild(vSpan);
        listEl.appendChild(li);
    };

    if (!docs.length) {
        addItem("Workspace Status", "No lease documents uploaded yet");
        addItem("Next Step", "Upload a PDF or image in Analyze Lease");
        return;
    }

    const latest = docs[0];
    addItem("Latest Upload", `${latest.filename || "Untitled"} (${formatUploadDate(latest.upload_date)})`);

    const latestSuccess = docs.find((d) => String(d.processing_status || "").toLowerCase() === "success");
    addItem(
        "Most Recent Completed",
        latestSuccess ? (latestSuccess.filename || "Completed document") : "No completed analyses yet"
    );

    const attentionCount = docs.filter((d) => {
        const s = String(d.processing_status || "").toLowerCase();
        return s === "partial" || s === "empty" || s === "error" || s === "failed" || s === "pending";
    }).length;
    addItem(
        "Documents Needing Review",
        attentionCount > 0 ? `${attentionCount} partial or incomplete` : "None"
    );
}

function renderDashboardOverview(isLoading, errorMessage) {
    const totalEl = document.getElementById("statTotalDocs");
    const completedEl = document.getElementById("statCompletedDocs");
    const pendingFailedEl = document.getElementById("statPendingFailedDocs");
    const latestEl = document.getElementById("statLatestUpload");

    const loadingEl = document.getElementById("recentDocsLoading");
    const errorEl = document.getElementById("recentDocsError");
    const emptyEl = document.getElementById("recentDocsEmpty");
    const listEl = document.getElementById("recentDocsList");

    if (!totalEl || !listEl) return;

    if (isLoading) {
        if (loadingEl) loadingEl.style.display = "flex";
        if (errorEl) errorEl.style.display = "none";
        if (emptyEl) emptyEl.style.display = "none";
        listEl.style.display = "none";
        return;
    }

    if (loadingEl) loadingEl.style.display = "none";

    if (errorMessage) {
        if (errorEl) {
            errorEl.textContent = errorMessage;
            errorEl.style.display = "flex";
        }
        if (emptyEl) emptyEl.style.display = "none";
        listEl.style.display = "none";
        totalEl.textContent = "—";
        if (completedEl) completedEl.textContent = "—";
        if (pendingFailedEl) pendingFailedEl.textContent = "—";
        if (latestEl) latestEl.textContent = "—";
        renderSelectedDocumentCard();
        return;
    }

    if (errorEl) errorEl.style.display = "none";

    const docs = appState.documents || [];
    const completedCount = docs.filter((d) => {
        const s = String(d.processing_status || "").toLowerCase();
        return s === "success" || s === "processed";
    }).length;
    const pendingFailedCount = docs.filter((d) => {
        const s = String(d.processing_status || "").toLowerCase();
        return s === "partial" || s === "empty" || s === "error" || s === "failed" || s === "pending";
    }).length;

    totalEl.textContent = String(docs.length);
    if (completedEl) completedEl.textContent = String(completedCount);
    if (pendingFailedEl) pendingFailedEl.textContent = String(pendingFailedCount);
    if (latestEl) {
        latestEl.textContent = docs.length ? formatUploadDate(docs[0].upload_date) : "No uploads yet";
    }

    renderSelectedDocumentCard();
    renderWorkspaceInsights(docs);

    listEl.textContent = "";
    if (!docs.length) {
        if (emptyEl) emptyEl.style.display = "flex";
        listEl.style.display = "none";
        return;
    }

    if (emptyEl) emptyEl.style.display = "none";
    listEl.style.display = "flex";

    docs.slice(0, 5).forEach((doc) => {
        const row = document.createElement("div");
        row.className = "db-recent-row";

        const main = document.createElement("div");
        main.className = "db-recent-row__main";

        const titleRow = document.createElement("div");
        titleRow.className = "db-recent-row__title";

        const nameEl = document.createElement("span");
        nameEl.className = "db-recent-row__name";
        nameEl.textContent = doc.filename || "Untitled document";
        titleRow.appendChild(nameEl);

        const badge = document.createElement("span");
        const statusText = doc.processing_status || "saved";
        badge.className = "history-status-badge status-" + String(statusText).toLowerCase();
        badge.textContent = statusText;
        titleRow.appendChild(badge);

        const meta = document.createElement("div");
        meta.className = "db-recent-row__meta";
        const pages = doc.page_count === 1 ? "1 page" : `${doc.page_count || 0} pages`;
        meta.textContent = `${formatUploadDate(doc.upload_date)} • ${doc.file_type || "doc"} • ${pages}`;

        main.appendChild(titleRow);
        main.appendChild(meta);

        const openBtn = document.createElement("button");
        openBtn.type = "button";
        openBtn.className = "al-btn al-btn--outline";
        openBtn.textContent = doc.id === appState.selectedDocumentId ? "Selected" : "Open";
        openBtn.addEventListener("click", () => selectDocument(doc.id, true));

        row.appendChild(main);
        row.appendChild(openBtn);
        listEl.appendChild(row);
    });
}

// ==========================================================================
// Document History & Selection
// ==========================================================================

function formatDocumentStatusLabel(status) {
    const norm = String(status || "saved").toLowerCase();
    if (norm === "success") return "Completed";
    if (norm === "partial") return "Partial";
    if (norm === "empty") return "Empty";
    if (norm === "error" || norm === "failed") return "Failed";
    return status || "Saved";
}

function matchesHistoryStatusFilter(doc, filter) {
    if (!filter || filter === "all") return true;
    const norm = String(doc.processing_status || "").toLowerCase();
    if (filter === "success") return norm === "success";
    if (filter === "partial") return norm === "partial";
    if (filter === "failed") return norm === "empty" || norm === "error" || norm === "failed";
    return true;
}

function getFilteredHistoryDocuments() {
    const q = String(appState.historySearchQuery || "").trim().toLowerCase();
    const filter = appState.historyStatusFilter || "all";
    return appState.documents.filter((doc) => {
        if (!matchesHistoryStatusFilter(doc, filter)) return false;
        if (!q) return true;
        const name = String(doc.filename || "Untitled document").toLowerCase();
        return name.includes(q);
    });
}

function updateHistoryOverviewStats() {
    const totalEl = document.getElementById("dhStatTotal");
    const completedEl = document.getElementById("dhStatCompleted");
    const pdfEl = document.getElementById("dhStatPdf");
    const imgEl = document.getElementById("dhStatImages");
    const docs = appState.documents || [];

    if (totalEl) totalEl.textContent = String(docs.length);
    if (completedEl) {
        completedEl.textContent = String(
            docs.filter((d) => String(d.processing_status || "").toLowerCase() === "success").length
        );
    }
    if (pdfEl) {
        pdfEl.textContent = String(
            docs.filter((d) => String(d.file_type || "").toLowerCase() === "pdf").length
        );
    }
    if (imgEl) {
        imgEl.textContent = String(
            docs.filter((d) => String(d.file_type || "").toLowerCase() === "image").length
        );
    }
}

function setHistoryFilter(filterValue) {
    appState.historyStatusFilter = filterValue || "all";
    document.querySelectorAll("[data-history-filter]").forEach((btn) => {
        const isActive = btn.getAttribute("data-history-filter") === appState.historyStatusFilter;
        btn.classList.toggle("is-active", isActive);
        btn.setAttribute("aria-pressed", isActive ? "true" : "false");
    });
    renderDocumentHistory();
}

function clearHistoryFilters() {
    appState.historySearchQuery = "";
    const searchInput = document.getElementById("historySearchInput");
    const clearBtn = document.getElementById("historySearchClearBtn");
    if (searchInput) searchInput.value = "";
    if (clearBtn) clearBtn.style.display = "none";
    setHistoryFilter("all");
}

function createHistoryActionButton(label, variantClass, onClick) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "al-btn al-btn--sm " + variantClass;
    btn.textContent = label;
    btn.addEventListener("click", (event) => {
        event.stopPropagation();
        onClick();
    });
    return btn;
}

function createHistoryDeleteButton(doc) {
    const filename = doc.filename || "Untitled document";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "al-btn al-btn--ghost al-btn--sm al-btn--icon dh-delete-btn";
    btn.title = "Delete document";
    btn.setAttribute("aria-label", "Delete " + filename);

    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("class", "al-icon al-icon--sm");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    [
        "M3 6h18",
        "M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6",
        "M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2",
        "M10 11v6",
        "M14 11v6",
    ].forEach((d) => {
        const path = document.createElementNS(svgNS, "path");
        path.setAttribute("d", d);
        svg.appendChild(path);
    });
    btn.appendChild(svg);

    btn.addEventListener("click", (event) => {
        event.stopPropagation();
        openDeleteModal(doc);
    });
    return btn;
}

function showHistoryStatusBanner(message, isError = false) {
    const banner = document.getElementById("historyStatusBanner");
    if (!banner) return;
    if (!message) {
        banner.style.display = "none";
        banner.textContent = "";
        return;
    }
    banner.textContent = message;
    banner.className = "dh-status-banner" + (isError ? " is-error" : "");
    banner.style.display = "flex";
}

function openDeleteModal(doc) {
    if (!doc || !isValidUuid(doc.id) || appState.deleteInProgress) return;
    appState.pendingDeleteDoc = doc;

    const modal = document.getElementById("deleteDocModal");
    const nameEl = document.getElementById("deleteModalFilename");
    const errEl = document.getElementById("deleteModalError");
    const confirmBtn = document.getElementById("deleteModalConfirmBtn");
    const cancelBtn = document.getElementById("deleteModalCancelBtn");

    if (nameEl) nameEl.textContent = doc.filename || "Untitled document";
    if (errEl) {
        errEl.style.display = "none";
        errEl.textContent = "";
    }
    if (confirmBtn) {
        confirmBtn.disabled = false;
        confirmBtn.textContent = "Delete Document";
    }
    if (cancelBtn) cancelBtn.disabled = false;
    document.body.classList.add("dh-modal-open");
    if (modal) modal.style.display = "flex";
    if (cancelBtn) cancelBtn.focus();
}

function closeDeleteModal(force = false) {
    if (appState.deleteInProgress && !force) return;
    appState.pendingDeleteDoc = null;
    document.body.classList.remove("dh-modal-open");
    const modal = document.getElementById("deleteDocModal");
    const errEl = document.getElementById("deleteModalError");
    if (errEl) {
        errEl.style.display = "none";
        errEl.textContent = "";
    }
    if (modal) modal.style.display = "none";
}

async function confirmDeleteDocument() {
    if (appState.deleteInProgress) return;
    const doc = appState.pendingDeleteDoc;
    if (!doc || !isValidUuid(doc.id)) {
        closeDeleteModal(true);
        return;
    }

    const confirmBtn = document.getElementById("deleteModalConfirmBtn");
    const cancelBtn = document.getElementById("deleteModalCancelBtn");
    const errEl = document.getElementById("deleteModalError");

    appState.deleteInProgress = true;
    if (confirmBtn) {
        confirmBtn.disabled = true;
        confirmBtn.textContent = "Deleting...";
    }
    if (cancelBtn) cancelBtn.disabled = true;
    if (errEl) {
        errEl.style.display = "none";
        errEl.textContent = "";
    }

    try {
        const { response, data } = await fetchJson(
            buildApiUrl("/documents/" + encodeURIComponent(doc.id)),
            { method: "DELETE" }
        );

        if (!response.ok || !data || data.status !== "success") {
            const msg = (data && (data.message || data.detail)) || "Unable to delete this document right now.";
            if (errEl) {
                errEl.textContent = msg;
                errEl.style.display = "block";
            }
            return;
        }

        const deletedId = doc.id;
        appState.documents = (appState.documents || []).filter((item) => item.id !== deletedId);

        if (appState.selectedDocumentId === deletedId) {
            appState.activeRequestToken += 1;
            clearSelectedDocumentId();
            appState.selectedDocumentMeta = null;
            resetDocumentPanels();
            renderActiveDocumentBar();
        }

        closeDeleteModal(true);
        renderDocumentHistory();
        renderDashboardOverview(false, null);
        showHistoryStatusBanner("Document deleted successfully.");
    } catch (_error) {
        if (errEl) {
            errEl.textContent = "Network error while deleting document. Please try again.";
            errEl.style.display = "block";
        }
    } finally {
        appState.deleteInProgress = false;
        if (confirmBtn) {
            confirmBtn.disabled = false;
            confirmBtn.textContent = "Delete Document";
        }
        if (cancelBtn) cancelBtn.disabled = false;
    }
}

function renderDocumentHistory() {
    const listEl = document.getElementById("history-list");
    const emptyEl = document.getElementById("history-empty");
    const noResultsEl = document.getElementById("history-no-results");
    if (!listEl || !emptyEl) return;

    updateHistoryOverviewStats();
    listEl.textContent = "";

    if (!appState.documents.length) {
        listEl.style.display = "none";
        if (noResultsEl) noResultsEl.style.display = "none";
        emptyEl.style.display = "flex";
        return;
    }

    emptyEl.style.display = "none";
    const filteredDocs = getFilteredHistoryDocuments();

    if (!filteredDocs.length) {
        listEl.style.display = "none";
        if (noResultsEl) noResultsEl.style.display = "flex";
        return;
    }

    if (noResultsEl) noResultsEl.style.display = "none";
    listEl.style.display = "block";

    // Desktop semantic table
    const tableWrap = document.createElement("div");
    tableWrap.className = "dh-table-wrap";

    const table = document.createElement("table");
    table.className = "dh-table";

    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    ["Document", "Type", "Uploaded", "Status", "Actions"].forEach((colLabel) => {
        const th = document.createElement("th");
        th.scope = "col";
        th.textContent = colLabel;
        headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");

    // Mobile card container
    const mobileList = document.createElement("div");
    mobileList.className = "dh-mobile-list";

    filteredDocs.forEach((doc) => {
        const isSelected = doc.id === appState.selectedDocumentId;
        const filename = doc.filename || "Untitled document";
        const statusRaw = doc.processing_status || "saved";
        const statusSlug = String(statusRaw).toLowerCase();
        const statusLabel = formatDocumentStatusLabel(statusRaw);
        const pageLabel = doc.page_count === 1 ? "1 page" : `${doc.page_count || 0} pages`;
        const typeLabel = `${String(doc.file_type || "document").toUpperCase()} • ${pageLabel}`;
        const dateLabel = formatUploadDate(doc.upload_date);

        // Table row
        const tr = document.createElement("tr");
        if (isSelected) tr.className = "is-selected";

        const tdDoc = document.createElement("td");
        const docCell = document.createElement("div");
        docCell.className = "dh-doc-cell";
        const nameRow = document.createElement("div");
        nameRow.className = "dh-doc-name-row";
        const nameSpan = document.createElement("span");
        nameSpan.className = "dh-doc-name";
        nameSpan.textContent = filename;
        nameRow.appendChild(nameSpan);
        if (isSelected) {
            const activeTag = document.createElement("span");
            activeTag.className = "dh-active-tag";
            activeTag.textContent = "Active";
            nameRow.appendChild(activeTag);
        }
        docCell.appendChild(nameRow);
        tdDoc.appendChild(docCell);

        const tdType = document.createElement("td");
        tdType.className = "dh-type-cell";
        tdType.textContent = typeLabel;

        const tdDate = document.createElement("td");
        tdDate.className = "dh-date-cell";
        tdDate.textContent = dateLabel;

        const tdStatus = document.createElement("td");
        const badge = document.createElement("span");
        badge.className = "history-status-badge status-" + statusSlug;
        badge.textContent = statusLabel;
        tdStatus.appendChild(badge);

        const tdActions = document.createElement("td");
        const actionsGroup = document.createElement("div");
        actionsGroup.className = "dh-actions-group";
        actionsGroup.appendChild(
            createHistoryActionButton(isSelected ? "Open" : "Select", isSelected ? "al-btn--primary" : "al-btn--outline", () =>
                selectDocument(doc.id, "ai")
            )
        );
        actionsGroup.appendChild(
            createHistoryActionButton("Risk", "al-btn--ghost", () => selectDocument(doc.id, "risk"))
        );
        actionsGroup.appendChild(
            createHistoryActionButton("AI Chat", "al-btn--ghost", () => selectDocument(doc.id, "chat"))
        );
        actionsGroup.appendChild(
            createHistoryActionButton("Summary", "al-btn--ghost", () => selectDocument(doc.id, "summary"))
        );
        actionsGroup.appendChild(createHistoryDeleteButton(doc));
        tdActions.appendChild(actionsGroup);

        tr.appendChild(tdDoc);
        tr.appendChild(tdType);
        tr.appendChild(tdDate);
        tr.appendChild(tdStatus);
        tr.appendChild(tdActions);
        tbody.appendChild(tr);

        // Mobile card
        const card = document.createElement("div");
        card.className = "dh-mobile-card" + (isSelected ? " is-selected" : "");

        const cardTop = document.createElement("div");
        cardTop.className = "dh-mobile-card__top";
        const cardNameRow = document.createElement("div");
        cardNameRow.className = "dh-doc-name-row";
        const cardName = document.createElement("span");
        cardName.className = "dh-doc-name";
        cardName.textContent = filename;
        cardNameRow.appendChild(cardName);
        if (isSelected) {
            const cardActive = document.createElement("span");
            cardActive.className = "dh-active-tag";
            cardActive.textContent = "Active";
            cardNameRow.appendChild(cardActive);
        }
        const cardBadge = document.createElement("span");
        cardBadge.className = "history-status-badge status-" + statusSlug;
        cardBadge.textContent = statusLabel;
        cardTop.appendChild(cardNameRow);
        cardTop.appendChild(cardBadge);

        const cardMeta = document.createElement("div");
        cardMeta.className = "dh-mobile-card__meta";
        cardMeta.textContent = `${dateLabel} • ${typeLabel}`;

        const cardActions = document.createElement("div");
        cardActions.className = "dh-actions-group";
        cardActions.appendChild(
            createHistoryActionButton(isSelected ? "Open" : "Select", isSelected ? "al-btn--primary" : "al-btn--outline", () =>
                selectDocument(doc.id, "ai")
            )
        );
        cardActions.appendChild(
            createHistoryActionButton("Risk", "al-btn--ghost", () => selectDocument(doc.id, "risk"))
        );
        cardActions.appendChild(
            createHistoryActionButton("AI Chat", "al-btn--ghost", () => selectDocument(doc.id, "chat"))
        );
        cardActions.appendChild(
            createHistoryActionButton("Summary", "al-btn--ghost", () => selectDocument(doc.id, "summary"))
        );
        cardActions.appendChild(createHistoryDeleteButton(doc));

        card.appendChild(cardTop);
        card.appendChild(cardMeta);
        card.appendChild(cardActions);
        mobileList.appendChild(card);
    });

    table.appendChild(tbody);
    tableWrap.appendChild(table);
    listEl.appendChild(tableWrap);
    listEl.appendChild(mobileList);
}

function showHistoryError(message) {
    const errorEl = document.getElementById("history-error");
    if (!errorEl) return;
    errorEl.textContent = "";
    const msgSpan = document.createElement("span");
    msgSpan.textContent = message;
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.className = "al-btn al-btn--outline al-btn--sm";
    retryBtn.textContent = "Retry";
    retryBtn.addEventListener("click", () => loadDocumentHistory());
    errorEl.appendChild(msgSpan);
    errorEl.appendChild(retryBtn);
    errorEl.style.display = "flex";
}

async function loadDocumentHistory() {
    const loadingEl = document.getElementById("history-loading");
    const errorEl = document.getElementById("history-error");
    const emptyEl = document.getElementById("history-empty");
    const noResultsEl = document.getElementById("history-no-results");
    const listEl = document.getElementById("history-list");

    if (!loadingEl || !errorEl || !emptyEl || !listEl) return;

    loadingEl.style.display = "flex";
    errorEl.style.display = "none";
    errorEl.textContent = "";
    emptyEl.style.display = "none";
    if (noResultsEl) noResultsEl.style.display = "none";
    listEl.style.display = "none";
    renderDashboardOverview(true, null);

    try {
        const { response, data } = await fetchJson(buildApiUrl("/documents/"));
        loadingEl.style.display = "none";

        if (!response.ok || !data || data.status !== "success") {
            const errMsg = (data && data.message) || "Unable to load document history.";
            showHistoryError(errMsg);
            renderDashboardOverview(false, errMsg);
            return;
        }

        appState.documents = Array.isArray(data.documents) ? data.documents : [];
        renderDocumentHistory();
        renderDashboardOverview(false, null);
    } catch (_error) {
        loadingEl.style.display = "none";
        const netMsg = "Unable to connect to the AutoLease server while loading document history.";
        showHistoryError(netMsg);
        renderDashboardOverview(false, netMsg);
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
            appState.selectedDocumentData = extRes.data.extraction.structured_data || null;
            updateVinLeaseHint();
            if (resultEl) {
                resultEl.textContent = formatOutput({
                    status: "success",
                    document_id: documentId,
                    data: extRes.data.extraction.structured_data,
                });
            }
            const docMeta = metaRes.data.document || {};
            renderExtractionResults(
                extRes.data.extraction.structured_data,
                extRes.data.extraction.structured_fields,
                extRes.data.extraction.warnings,
                {
                    filename: docMeta.filename,
                    file_type: docMeta.file_type,
                    page_count: docMeta.page_count,
                    extraction_method: docMeta.extraction_method,
                }
            );
            const successBanner = document.getElementById("uploadSuccessBanner");
            if (successBanner) successBanner.style.display = "flex";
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

        if (typeof navigateToAnalysis === "string" && navigateToAnalysis) {
            showSection(navigateToAnalysis);
        } else if (navigateToAnalysis) {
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

function updateRiskDocContext() {
    const el = document.getElementById("riskDocContext");
    if (!el) return;
    if (!appState.selectedDocumentId) {
        el.textContent = "No lease document selected";
        el.className = "risk-doc-context";
        return;
    }
    const name = (appState.selectedDocumentMeta && appState.selectedDocumentMeta.filename) || "Selected lease document";
    el.textContent = "Active Lease: " + name;
    el.className = "risk-doc-context has-doc";
}

function getExtractedLeaseVin() {
    const raw = appState.selectedDocumentData && appState.selectedDocumentData["Vehicle VIN"];
    if (!raw || typeof raw !== "string") return "";
    const trimmed = raw.trim();
    if (!trimmed || trimmed.toLowerCase() === "not found" || trimmed.toLowerCase() === "n/a") {
        return "";
    }
    return trimmed;
}

function updateVinLeaseHint() {
    const hintEl = document.getElementById("vinLeaseHint");
    const valEl = document.getElementById("vinLeaseExtractedValue");
    if (!hintEl || !valEl) return;
    const leaseVin = getExtractedLeaseVin();
    if (!leaseVin) {
        hintEl.style.display = "none";
        valEl.textContent = "";
        return;
    }
    valEl.textContent = leaseVin;
    hintEl.style.display = "flex";
}

function updateVinCharCount() {
    const vinInput = document.getElementById("vinInput");
    const countEl = document.getElementById("vinCharCount");
    const clearBtn = document.getElementById("vinClearBtn");
    if (!vinInput || !countEl) return;
    const raw = String(vinInput.value || "");
    const trimmedLen = raw.trim().length;
    countEl.textContent = trimmedLen + " / 17 characters";
    if (trimmedLen === 17 && isValidVin(raw.trim().toUpperCase())) {
        countEl.className = "vin-char-count is-valid";
    } else if (trimmedLen > 17) {
        countEl.className = "vin-char-count is-invalid";
    } else {
        countEl.className = "vin-char-count";
    }
    if (clearBtn) {
        clearBtn.style.display = raw.length > 0 ? "inline-flex" : "none";
    }
}

function clearVinInput() {
    const vinInput = document.getElementById("vinInput");
    const vinError = document.getElementById("vin-error");
    const vinResults = document.getElementById("vin-results");
    const vinBanner = document.getElementById("vinResultBanner");
    const vinComparison = document.getElementById("vinLeaseComparison");
    if (vinInput) {
        vinInput.value = "";
        vinInput.focus();
    }
    if (vinError) {
        vinError.style.display = "none";
        vinError.textContent = "";
    }
    if (vinResults) vinResults.style.display = "none";
    if (vinBanner) {
        vinBanner.style.display = "none";
        vinBanner.textContent = "";
    }
    if (vinComparison) {
        vinComparison.style.display = "none";
        vinComparison.textContent = "";
    }
    updateVinCharCount();
}

function useExtractedVin() {
    const vinInput = document.getElementById("vinInput");
    const leaseVin = getExtractedLeaseVin();
    if (!vinInput || !leaseVin) return;
    vinInput.value = leaseVin;
    updateVinCharCount();
    verifyVin();
}

async function verifyVin() {
    const vinInput = document.getElementById("vinInput");
    const vinVerifyBtn = document.getElementById("vinVerifyBtn");
    const vinLoading = document.getElementById("vin-loading");
    const vinError = document.getElementById("vin-error");
    const vinResults = document.getElementById("vin-results");
    const vinBanner = document.getElementById("vinResultBanner");
    const vinComparison = document.getElementById("vinLeaseComparison");
    const vinVerifiedValue = document.getElementById("vinVerifiedValue");
    const vinMake = document.getElementById("vin-make");
    const vinModel = document.getElementById("vin-model");
    const vinYear = document.getElementById("vin-year");
    const vinStatus = document.getElementById("vin-status");

    if (!vinInput || !vinLoading || !vinError || !vinResults || !vinMake || !vinModel || !vinYear || !vinStatus) {
        return;
    }
    if (appState.vinInProgress) return;

    const rawTrimmed = String(vinInput.value || "").trim();

    vinError.style.display = "none";
    vinError.textContent = "";
    vinResults.style.display = "none";
    if (vinBanner) {
        vinBanner.style.display = "none";
        vinBanner.textContent = "";
    }
    if (vinComparison) {
        vinComparison.style.display = "none";
        vinComparison.textContent = "";
    }

    if (!rawTrimmed) {
        vinError.textContent = "Please enter a 17-character VIN before verifying.";
        vinError.style.display = "block";
        return;
    }
    if (rawTrimmed.length !== 17) {
        vinError.textContent = "VIN must be exactly 17 characters (currently " + rawTrimmed.length + ").";
        vinError.style.display = "block";
        return;
    }
    const normalizedVin = rawTrimmed.toUpperCase();
    if (!isValidVin(normalizedVin)) {
        vinError.textContent = "VIN contains invalid characters. Use 17 letters or digits excluding I, O, and Q.";
        vinError.style.display = "block";
        return;
    }

    appState.vinInProgress = true;
    if (vinVerifyBtn) {
        vinVerifyBtn.disabled = true;
        vinVerifyBtn.textContent = "Verifying...";
    }
    vinLoading.style.display = "flex";

    try {
        const { response, data } = await fetchJson(
            buildApiUrl("/verify-vin/" + encodeURIComponent(normalizedVin)),
            { method: "GET" }
        );

        vinLoading.style.display = "none";

        if (!response.ok || (data && data.status === "error")) {
            vinError.textContent = (data && data.message) || "Unable to verify VIN with NHTSA.";
            vinError.style.display = "block";
            return;
        }

        if (!data || data.status !== "Verified" || !data.vin_data) {
            vinError.textContent = "No vehicle record found for this VIN.";
            vinError.style.display = "block";
            return;
        }

        const make = data.vin_data.make || "N/A";
        const model = data.vin_data.model || "N/A";
        const modelYear = data.vin_data.model_year || "N/A";

        if (vinVerifiedValue) vinVerifiedValue.textContent = data.vin || normalizedVin;
        vinMake.textContent = make;
        vinModel.textContent = model;
        vinYear.textContent = modelYear;
        vinStatus.textContent = data.status || "Verified";
        vinResults.style.display = "block";

        if (vinBanner) {
            const hasPartial = make === "N/A" || model === "N/A" || modelYear === "N/A";
            vinBanner.className = "vin-result-banner " + (hasPartial ? "is-partial" : "is-verified");
            vinBanner.textContent = hasPartial
                ? "VIN decoded with partial NHTSA details. Some fields were unavailable in the NHTSA registry."
                : "VIN verified against the NHTSA vehicle registry.";
            vinBanner.style.display = "flex";
        }

        if (vinComparison) {
            const leaseVin = getExtractedLeaseVin();
            if (leaseVin) {
                const matches = leaseVin.toUpperCase() === normalizedVin;
                vinComparison.className = "vin-lease-comparison " + (matches ? "is-match" : "is-mismatch");
                vinComparison.textContent = matches
                    ? "Matches the Vehicle VIN extracted from your active lease document (" + leaseVin + ")."
                    : "Differs from the Vehicle VIN in your active lease document (" + leaseVin + ").";
                vinComparison.style.display = "flex";
            }
        }
    } catch (_error) {
        vinLoading.style.display = "none";
        vinError.textContent = "Network error while contacting the VIN verification service.";
        vinError.style.display = "block";
    } finally {
        appState.vinInProgress = false;
        if (vinVerifyBtn) {
            vinVerifyBtn.disabled = false;
            vinVerifyBtn.textContent = "Verify VIN";
        }
    }
}

// ==========================================================================
// File Upload, Validation, Drag-and-Drop & Categorized Extraction Results
// ==========================================================================

const MAX_UPLOAD_BYTES = 15 * 1024 * 1024; // Matches backend DEFAULT_MAX_UPLOAD_MB = 15
const ALLOWED_UPLOAD_EXTENSIONS = new Set([
    ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif",
]);
const ALLOWED_UPLOAD_MIME_TYPES = new Set([
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/bmp",
    "image/tiff",
]);

let selectedUploadFile = null;

function formatFileSize(bytes) {
    if (typeof bytes !== "number" || Number.isNaN(bytes) || bytes < 0) return "0 B";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}

function getFileExtension(filename) {
    const name = String(filename || "").trim();
    const idx = name.lastIndexOf(".");
    return idx >= 0 ? name.slice(idx).toLowerCase() : "";
}

function validateSelectedFile(file) {
    if (!file) {
        return { isValid: false, message: "Please select a PDF or image file first." };
    }
    if (file.size === 0) {
        return { isValid: false, message: "The selected file is empty (0 bytes). Choose a valid lease document." };
    }
    if (file.size > MAX_UPLOAD_BYTES) {
        return {
            isValid: false,
            message: `File size (${formatFileSize(file.size)}) exceeds the 15 MB maximum limit.`,
        };
    }

    const ext = getFileExtension(file.name);
    const mime = String(file.type || "").toLowerCase();
    const extValid = ext && ALLOWED_UPLOAD_EXTENSIONS.has(ext);
    const mimeValid = mime && ALLOWED_UPLOAD_MIME_TYPES.has(mime);

    if (!extValid && !mimeValid) {
        return {
            isValid: false,
            message: "Unsupported file format. Upload a PDF or image (PNG, JPG, WebP, BMP, TIFF).",
        };
    }
    if (mime && !mimeValid && mime !== "application/octet-stream") {
        return {
            isValid: false,
            message: "Unsupported file MIME type. Upload a PDF or image (PNG, JPG, WebP, BMP, TIFF).",
        };
    }
    return { isValid: true };
}

function setUploadError(message) {
    const errorEl = document.getElementById("daUploadError");
    if (!errorEl) return;
    if (!message) {
        errorEl.style.display = "none";
        errorEl.textContent = "";
        return;
    }
    errorEl.textContent = message;
    errorEl.style.display = "flex";
}

function clearUploadError() {
    setUploadError("");
}

function setSelectedUploadFile(file) {
    clearUploadError();
    const validation = validateSelectedFile(file);
    const fileInput = document.getElementById("fileInput");
    const chip = document.getElementById("daFileChip");
    const nameEl = document.getElementById("daSelectedFileName");
    const metaEl = document.getElementById("daSelectedFileMeta");

    if (!validation.isValid) {
        selectedUploadFile = null;
        if (fileInput) fileInput.value = "";
        if (chip) chip.style.display = "none";
        setUploadError(validation.message);
        return false;
    }

    selectedUploadFile = file;
    const uploadBtn = document.getElementById("daUploadBtn");
    if (uploadBtn) uploadBtn.textContent = "Analyze Lease";
    if (nameEl) nameEl.textContent = file.name;
    if (metaEl) {
        const extLabel = (getFileExtension(file.name).replace(".", "") || "file").toUpperCase();
        metaEl.textContent = `${extLabel} • ${formatFileSize(file.size)}`;
    }
    if (chip) chip.style.display = "flex";
    return true;
}

function clearSelectedUploadFile() {
    selectedUploadFile = null;
    const fileInput = document.getElementById("fileInput");
    const chip = document.getElementById("daFileChip");
    if (fileInput) fileInput.value = "";
    if (chip) chip.style.display = "none";
    clearUploadError();
}

function resetUploadSelection() {
    clearSelectedUploadFile();
    const resultsContainer = document.getElementById("daResultsContainer");
    const successBanner = document.getElementById("uploadSuccessBanner");
    if (resultsContainer) resultsContainer.style.display = "none";
    if (successBanner) successBanner.style.display = "none";
    const dropzone = document.getElementById("daDropzone");
    if (dropzone) dropzone.focus();
}

const EXTRACTION_CATEGORIES = [
    {
        title: "Vehicle Information",
        fields: [
            { label: "Vehicle Make", dataKey: "Vehicle Brand", schemaKey: "vehicle_brand" },
            { label: "Vehicle Model", dataKey: "Vehicle Model", schemaKey: "vehicle_model" },
            { label: "Model Year", dataKey: "Vehicle Year", schemaKey: "vehicle_year" },
            { label: "Vehicle VIN", dataKey: "Vehicle VIN", schemaKey: "vehicle_vin" },
        ],
    },
    {
        title: "Lease & Parties",
        fields: [
            { label: "Agreement Number", dataKey: "Agreement Number", schemaKey: "agreement_number" },
            { label: "Date of Agreement", dataKey: "Date of Agreement", schemaKey: "date_of_agreement" },
            { label: "Lease Duration", dataKey: "Tenure", schemaKey: "tenure" },
            { label: "Allowed Mileage", dataKey: "Allowed Mileage", schemaKey: "allowed_mileage" },
            { label: "Lessor Name", dataKey: "Lessor Name", schemaKey: "lessor_name" },
            { label: "Lessor Contact", dataKey: "Lessor Contact", schemaKey: "lessor_contact" },
            { label: "Lessee Name", dataKey: "Lessee Name", schemaKey: "lessee_name" },
            { label: "Lessee Contact", dataKey: "Lessee Contact", schemaKey: "lessee_contact" },
        ],
    },
    {
        title: "Financial Information",
        fields: [
            { label: "Monthly Payment", dataKey: "Monthly Payment", schemaKey: "monthly_payment" },
            { label: "Down Payment", dataKey: "Down Payment", schemaKey: "down_payment" },
            { label: "Lease Amount", dataKey: "Lease Amount", schemaKey: "lease_amount" },
            { label: "Interest Rate", dataKey: "Interest Rate", schemaKey: "interest_rate" },
            { label: "Residual Value", dataKey: "Residual Value", schemaKey: "residual_value" },
            { label: "Acquisition Fee", dataKey: "Acquisition Fee", schemaKey: "acquisition_fee" },
            { label: "Disposition Fee", dataKey: "Disposition Fee", schemaKey: "disposition_fee" },
            { label: "Excess Mileage Fee", dataKey: "Excess Mileage Fee", schemaKey: "excess_mileage_fee" },
            { label: "Early Termination Fee", dataKey: "Early Termination Fee", schemaKey: "early_termination_fee" },
        ],
    },
    {
        title: "Additional Terms",
        fields: [
            { label: "Insurance Requirement", dataKey: "Insurance Requirement", schemaKey: "insurance_requirement" },
            { label: "Maintenance Responsibility", dataKey: "Maintenance Responsibility", schemaKey: "maintenance_responsibility" },
            { label: "Signatures", dataKey: "Signatures", schemaKey: "signatures" },
            { label: "Notes", dataKey: "Notes", schemaKey: "notes" },
        ],
    },
];

function renderExtractionResults(flatData, structuredFields, warnings, extractionMeta) {
    const container = document.getElementById("daResultsContainer");
    const metaStrip = document.getElementById("daMetaStrip");
    const warningsBox = document.getElementById("daWarningsBox");
    const categoryGrid = document.getElementById("daCategoryGrid");
    if (!container || !metaStrip || !categoryGrid) return;

    const dataObj = flatData && typeof flatData === "object" ? flatData : {};
    const fieldsObj = structuredFields && typeof structuredFields === "object" ? structuredFields : null;

    // 1. Metadata strip (only fields genuinely returned)
    metaStrip.textContent = "";
    if (extractionMeta && typeof extractionMeta === "object") {
        const metaItems = [
            { label: "Document", value: extractionMeta.filename },
            { label: "Format", value: extractionMeta.file_type ? String(extractionMeta.file_type).toUpperCase() : null },
            { label: "Pages", value: extractionMeta.page_count != null ? String(extractionMeta.page_count) : null },
            { label: "Extraction Method", value: extractionMeta.extraction_method },
        ];
        metaItems.forEach((item) => {
            if (!item.value) return;
            const box = document.createElement("div");
            box.className = "da-meta-item";
            const lbl = document.createElement("span");
            lbl.className = "da-meta-item__label";
            lbl.textContent = item.label;
            const val = document.createElement("span");
            val.className = "da-meta-item__value";
            val.textContent = item.value;
            box.appendChild(lbl);
            box.appendChild(val);
            metaStrip.appendChild(box);
        });
    }

    // 2. Warnings banner (only when real warnings exist)
    if (warningsBox) {
        const warnList = Array.isArray(warnings) ? warnings.filter((w) => String(w || "").trim()) : [];
        if (warnList.length > 0) {
            warningsBox.textContent = "Warnings: " + warnList.join(" • ");
            warningsBox.style.display = "flex";
        } else {
            warningsBox.style.display = "none";
            warningsBox.textContent = "";
        }
    }

    // 3. Categorized field cards
    categoryGrid.textContent = "";
    EXTRACTION_CATEGORIES.forEach((cat) => {
        const card = document.createElement("section");
        card.className = "da-category-card";

        const hdr = document.createElement("div");
        hdr.className = "da-category-card__header";
        hdr.textContent = cat.title;
        card.appendChild(hdr);

        const list = document.createElement("div");
        list.className = "da-field-list";

        cat.fields.forEach((f) => {
            const schemaField = fieldsObj && fieldsObj[f.schemaKey] ? fieldsObj[f.schemaKey] : null;
            const rawFlatVal = Object.prototype.hasOwnProperty.call(dataObj, f.dataKey) ? dataObj[f.dataKey] : null;

            const row = document.createElement("div");
            row.className = "da-field-row";

            const left = document.createElement("div");
            left.className = "da-field-row__left";

            const lbl = document.createElement("span");
            lbl.className = "da-field-row__label";
            lbl.textContent = f.label;

            const valEl = document.createElement("span");
            const isExplicitZero = rawFlatVal === 0 || rawFlatVal === "0";
            const hasFlatValue = rawFlatVal !== null && rawFlatVal !== undefined && String(rawFlatVal).trim() !== "";
            const status = schemaField ? schemaField.status : (hasFlatValue || isExplicitZero ? "valid" : "missing");

            if (status === "missing" || (!hasFlatValue && !isExplicitZero)) {
                valEl.className = "da-field-row__value is-missing";
                valEl.textContent = "Not available";
            } else {
                valEl.className = "da-field-row__value";
                valEl.textContent = String(rawFlatVal);
            }

            left.appendChild(lbl);
            left.appendChild(valEl);
            row.appendChild(left);

            const badges = document.createElement("div");
            badges.className = "da-field-row__badges";

            if (schemaField && typeof schemaField.source_page === "number") {
                const pagePill = document.createElement("span");
                pagePill.className = "da-page-badge";
                pagePill.textContent = `Page ${schemaField.source_page}`;
                badges.appendChild(pagePill);
            }

            const statusBadge = document.createElement("span");
            if (status === "valid") {
                statusBadge.className = "da-status-badge da-status-badge--valid";
                statusBadge.textContent = "Extracted";
            } else if (status === "invalid" || status === "ambiguous") {
                statusBadge.className = "da-status-badge da-status-badge--review";
                statusBadge.textContent = "Needs review";
            } else {
                statusBadge.className = "da-status-badge da-status-badge--missing";
                statusBadge.textContent = "Not available";
            }
            badges.appendChild(statusBadge);
            row.appendChild(badges);
            list.appendChild(row);
        });

        card.appendChild(list);
        categoryGrid.appendChild(card);
    });

    container.style.display = "flex";
}

function initDocumentUploadControls() {
    const fileInput = document.getElementById("fileInput");
    const dropzone = document.getElementById("daDropzone");
    const browseBtn = document.getElementById("daBrowseBtn");
    const replaceBtn = document.getElementById("daReplaceFileBtn");
    const removeBtn = document.getElementById("daRemoveFileBtn");
    if (!fileInput || !dropzone) return;

    const openPicker = (event) => {
        if (event) event.stopPropagation();
        if (appState.uploadInProgress) return;
        fileInput.click();
    };

    if (browseBtn) browseBtn.addEventListener("click", openPicker);
    if (replaceBtn) replaceBtn.addEventListener("click", openPicker);
    if (removeBtn) removeBtn.addEventListener("click", () => clearSelectedUploadFile());

    dropzone.addEventListener("click", (event) => {
        if (event.target === browseBtn) return;
        openPicker(event);
    });

    dropzone.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            openPicker(event);
        }
    });

    fileInput.addEventListener("change", () => {
        if (fileInput.files && fileInput.files.length > 0) {
            setSelectedUploadFile(fileInput.files[0]);
        }
    });

    ["dragenter", "dragover"].forEach((evtName) => {
        dropzone.addEventListener(evtName, (event) => {
            event.preventDefault();
            event.stopPropagation();
            if (!appState.uploadInProgress) {
                dropzone.classList.add("is-dragover");
            }
        });
    });

    ["dragleave", "drop"].forEach((evtName) => {
        dropzone.addEventListener(evtName, (event) => {
            event.preventDefault();
            event.stopPropagation();
            dropzone.classList.remove("is-dragover");
        });
    });

    dropzone.addEventListener("drop", (event) => {
        if (appState.uploadInProgress) return;
        const files = event.dataTransfer && event.dataTransfer.files;
        if (files && files.length > 0) {
            setSelectedUploadFile(files[0]);
        }
    });
}

async function uploadFile() {
    if (appState.uploadInProgress) {
        return;
    }

    const fileInput = document.getElementById("fileInput");
    const file = selectedUploadFile || (fileInput && fileInput.files && fileInput.files[0]) || null;
    const validation = validateSelectedFile(file);
    if (!validation.isValid) {
        setUploadError(validation.message);
        return;
    }

    const result = document.getElementById("result");
    const loading = document.getElementById("loading");
    const successBanner = document.getElementById("uploadSuccessBanner");
    const resultsContainer = document.getElementById("daResultsContainer");
    const uploadBtn = document.querySelector(".upload-action");
    const dropzone = document.getElementById("daDropzone");
    const replaceBtn = document.getElementById("daReplaceFileBtn");
    const removeBtn = document.getElementById("daRemoveFileBtn");

    const formData = new FormData();
    formData.append("file", file);

    appState.uploadInProgress = true;
    const uploadToken = ++appState.activeRequestToken;

    clearUploadError();
    if (uploadBtn) {
        uploadBtn.disabled = true;
        uploadBtn.classList.add("is-loading");
        uploadBtn.textContent = "Analyzing...";
    }
    if (replaceBtn) replaceBtn.disabled = true;
    if (removeBtn) removeBtn.disabled = true;
    if (dropzone) dropzone.classList.add("is-disabled");
    if (loading) loading.style.display = "flex";
    if (result) result.textContent = "";
    if (successBanner) successBanner.style.display = "none";
    if (resultsContainer) resultsContainer.style.display = "none";
    let extractionFailed = false;

    try {
        const { response, data } = await fetchJson(buildApiUrl("/extract-lease/"), {
            method: "POST",
            body: formData,
        });

        if (loading) loading.style.display = "none";

        if (!response.ok || !data || data.status !== "success") {
            extractionFailed = true;
            if (successBanner) successBanner.style.display = "none";
            let errMsg =
                (data && (data.message || data.detail || data.error)) ||
                "Unable to extract lease information. Please try again.";
            if (/badrequesterror|traceback|exception/i.test(String(errMsg))) {
                errMsg = "The AI extraction request was rejected or temporarily unavailable. Please retry.";
            }
            setUploadError(errMsg);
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
        appState.selectedDocumentData = data.data || null;
        renderActiveDocumentBar();

        if (result) result.textContent = formatOutput(data);
        renderExtractionResults(
            data.data,
            data.structured_fields,
            data.warnings,
            data.extraction
        );
        if (successBanner) successBanner.style.display = "flex";

        loadDocumentHistory();
    } catch (_error) {
        extractionFailed = true;
        if (loading) loading.style.display = "none";
        const netMsg = "Network error while uploading lease document. Please check your connection and retry.";
        setUploadError(netMsg);
        if (result) result.textContent = "Error: " + netMsg;
    } finally {
        appState.uploadInProgress = false;
        if (uploadBtn) {
            uploadBtn.disabled = false;
            uploadBtn.classList.remove("is-loading");
            uploadBtn.textContent = extractionFailed ? "Retry Extraction" : "Analyze Lease";
        }
        if (replaceBtn) replaceBtn.disabled = false;
        if (removeBtn) removeBtn.disabled = false;
        if (dropzone) dropzone.classList.remove("is-disabled");
    }
}

// ==========================================================================
// Authentication (Backend HTTP-only Cookie Sessions + CSRF)
// ==========================================================================

function displayCurrentUser(user) {
    const sbName = document.getElementById("sidebarUserName");
    const sbEmail = document.getElementById("sidebarUserEmail");
    const sbAvatar = document.getElementById("sidebarAvatarInitials");
    const sbUserCard = document.getElementById("sidebarUserCard");
    const greeting = document.getElementById("welcomeGreeting");

    if (!user || (!user.name && !user.email)) {
        if (sbName) sbName.textContent = "Authenticated User";
        if (sbEmail) sbEmail.textContent = "";
        if (sbAvatar) sbAvatar.textContent = "AL";
        if (sbUserCard) sbUserCard.setAttribute("data-tooltip", "Authenticated User");
        if (greeting) greeting.textContent = "Welcome back";
        return;
    }

    const displayName = user.name || user.email;
    const initials = String(displayName)
        .trim()
        .split(/\s+/)
        .slice(0, 2)
        .map((part) => part[0] ? part[0].toUpperCase() : "")
        .join("") || "AL";

    if (sbName) sbName.textContent = displayName;
    if (sbEmail) sbEmail.textContent = user.email || "";
    if (sbAvatar) sbAvatar.textContent = initials;
    if (sbUserCard) {
        const labelText = user.email && user.email !== displayName
            ? `${displayName} (${user.email})`
            : displayName;
        sbUserCard.setAttribute("aria-label", `Account: ${labelText}`);
    }
    if (greeting) {
        const firstName = user.name ? String(user.name).trim().split(/\s+/)[0] : "";
        greeting.textContent = firstName ? `Welcome back, ${firstName}` : "Welcome back";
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
        submitBtn.classList.add("is-loading");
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
            submitBtn.classList.remove("is-loading");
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
        submitBtn.classList.add("is-loading");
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
            submitBtn.classList.remove("is-loading");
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
        buttonEl.classList.toggle("is-visible", willShow);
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
    if (event && event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        sendChat();
    }
}

function useSuggestedQuestion(questionText) {
    const chatInput = document.getElementById("chatInput");
    const chatValidationError = document.getElementById("chatValidationError");
    if (!chatInput) return;
    chatInput.value = String(questionText || "");
    if (chatValidationError) {
        chatValidationError.style.display = "none";
        chatValidationError.textContent = "";
    }
    chatInput.focus();
}

async function sendChat() {
    const chatInput = document.getElementById("chatInput");
    const chatSendBtn = document.getElementById("chatSendBtn");
    const chatBox = document.getElementById("chatBox");
    const chatValidationError = document.getElementById("chatValidationError");
    if (!chatInput || !chatBox) return;
    if (appState.chatInProgress) return;

    const question = chatInput.value.trim();
    if (chatValidationError) {
        chatValidationError.style.display = "none";
        chatValidationError.textContent = "";
    }

    if (!question) {
        if (chatValidationError) {
            chatValidationError.textContent = "Please enter a question about your lease agreement.";
            chatValidationError.style.display = "block";
        }
        chatInput.focus();
        return;
    }

    if (!isValidUuid(appState.selectedDocumentId)) {
        appendChatMessage("bot", "Please upload or select a lease document first before asking questions.");
        return;
    }

    const requestToken = appState.activeRequestToken;
    const docId = appState.selectedDocumentId;

    appendChatMessage("user", question);
    chatInput.value = "";

    appState.chatInProgress = true;
    chatInput.disabled = true;
    if (chatSendBtn) {
        chatSendBtn.disabled = true;
        chatSendBtn.textContent = "Sending...";
    }

    const loadingMsg = document.createElement("div");
    loadingMsg.className = "message bot-message loading";
    const spinner = document.createElement("div");
    spinner.className = "chat-spinner";
    const loadingText = document.createElement("span");
    loadingText.textContent = "Reviewing your lease document...";
    loadingMsg.appendChild(spinner);
    loadingMsg.appendChild(loadingText);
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
            appendChatMessage(
                "bot",
                (data && (data.message || data.detail)) || "Unable to answer that question right now. Please try again.",
                true
            );
            return;
        }

        appendChatMessage("bot", data.answer || data.message || "No answer returned.");
    } catch (_error) {
        loadingMsg.remove();
        if (requestToken !== appState.activeRequestToken) return;
        appendChatMessage("bot", "Network error while contacting the AI assistant. Please try again.", true);
    } finally {
        appState.chatInProgress = false;
        chatInput.disabled = false;
        if (chatSendBtn) {
            chatSendBtn.disabled = false;
            chatSendBtn.textContent = "Send";
        }
        chatInput.focus();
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
    const gaugeFill = document.getElementById("riskScoreGaugeFill");
    const clampedScore = Math.max(0, Math.min(100, Number(riskScore) || 0));
    const levelSlug = String(riskLevel).toLowerCase();

    if (badge) badge.className = "risk-badge " + levelSlug;
    if (scoreNumber) scoreNumber.textContent = riskScore;
    if (scoreLabel) scoreLabel.textContent = riskLevel + " Risk";
    if (gaugeFill) {
        gaugeFill.style.width = clampedScore + "%";
        gaugeFill.className = "risk-gauge-fill " + levelSlug;
    }
    updateRiskDocContext();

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
    const summaryBanner = document.getElementById("summaryStatusBanner");
    const generateBtn = document.getElementById("summary-generate-btn");
    const regenerateBtn = document.getElementById("summary-regenerate-btn");
    const copyBtn = document.getElementById("summary-copy-btn");

    if (appState.summaryInProgress) return;

    if (!isValidUuid(appState.selectedDocumentId)) {
        setEmptyStateMessage(
            summaryEmpty,
            "Please upload or select a lease document first to generate a plain-language summary.",
            true
        );
        if (summaryEmpty) summaryEmpty.style.display = "flex";
        if (summaryResults) summaryResults.style.display = "none";
        if (copyBtn) copyBtn.style.display = "none";
        if (summaryBanner) summaryBanner.style.display = "none";
        return;
    }

    const requestToken = appState.activeRequestToken;
    const docId = appState.selectedDocumentId;

    appState.summaryInProgress = true;
    if (summaryEmpty) summaryEmpty.style.display = "none";
    if (summaryResults) summaryResults.style.display = "none";
    if (summaryBanner) {
        summaryBanner.style.display = "none";
        summaryBanner.textContent = "";
    }
    if (copyBtn) {
        copyBtn.style.display = "none";
        copyBtn.textContent = "Copy Summary";
    }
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
                (data && (data.message || data.detail)) || "Unable to generate summary for this document.",
                true
            );
            if (summaryEmpty) summaryEmpty.style.display = "flex";
            if (generateBtn) generateBtn.style.display = "none";
            if (regenerateBtn) regenerateBtn.style.display = "none";
            if (copyBtn) copyBtn.style.display = "none";
            return;
        }

        displaySummary(data);
        if (summaryResults) summaryResults.style.display = "block";
        if (summaryBanner) {
            summaryBanner.textContent = "Contract summary generated for the selected lease.";
            summaryBanner.style.display = "flex";
        }
        if (generateBtn) generateBtn.style.display = "none";
        if (regenerateBtn) regenerateBtn.style.display = "inline-flex";
        if (copyBtn) copyBtn.style.display = "inline-flex";
    } catch (_error) {
        if (requestToken !== appState.activeRequestToken) return;
        if (summaryLoading) summaryLoading.style.display = "none";
        setEmptyStateMessage(
            summaryEmpty,
            "Network error while generating contract summary. Please try again.",
            false
        );
        if (summaryEmpty) summaryEmpty.style.display = "flex";
    } finally {
        appState.summaryInProgress = false;
        if (generateBtn) generateBtn.disabled = false;
        if (regenerateBtn) regenerateBtn.disabled = false;
    }
}

function displaySummary(data) {
    const summaryText = document.getElementById("summary-text");
    if (!summaryText || !data || !data.summary) return;

    summaryText.textContent = "";
    const attentionPattern = /(termination|overage|penalt|fee|mileage|restriction|charge)/i;
    const lines = String(data.summary).split("\n");
    lines.forEach((line) => {
        const trimmed = line.trim();
        const div = document.createElement("div");

        if (trimmed === "") {
            div.className = "summary-paragraph-break";
        } else if (trimmed.includes("**")) {
            const headingText = trimmed.replace(/\*\*/g, "").trim();
            div.className = "summary-section-heading" + (attentionPattern.test(headingText) ? " is-attention" : "");
            div.textContent = headingText;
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

async function copySummary() {
    const summaryText = document.getElementById("summary-text");
    const copyBtn = document.getElementById("summary-copy-btn");
    if (!summaryText || !copyBtn) return;

    const textToCopy = String(summaryText.innerText || summaryText.textContent || "").trim();
    if (!textToCopy) return;

    try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(textToCopy);
        } else {
            const temp = document.createElement("textarea");
            temp.value = textToCopy;
            temp.setAttribute("readonly", "");
            temp.style.position = "absolute";
            temp.style.left = "-9999px";
            document.body.appendChild(temp);
            temp.select();
            document.execCommand("copy");
            document.body.removeChild(temp);
        }
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
            if (copyBtn) copyBtn.textContent = "Copy Summary";
        }, 2000);
    } catch (_err) {
        copyBtn.textContent = "Copy failed";
        setTimeout(() => {
            if (copyBtn) copyBtn.textContent = "Copy Summary";
        }, 2000);
    }
}

// ==========================================================================
// Exports for inline HTML event handlers & Initialization
// ==========================================================================

window.goBack = goBack;
window.showSection = showSection;
window.openDocumentFeature = openDocumentFeature;
window.verifyVin = verifyVin;
window.clearVinInput = clearVinInput;
window.useExtractedVin = useExtractedVin;
window.updateVinCharCount = updateVinCharCount;
window.uploadFile = uploadFile;
window.sendChat = sendChat;
window.handleChatKeyPress = handleChatKeyPress;
window.useSuggestedQuestion = useSuggestedQuestion;
window.generateRiskScore = generateRiskScore;
window.toggleRiskBreakdown = toggleRiskBreakdown;
window.generateSummary = generateSummary;
window.copySummary = copySummary;
window.loadDocumentHistory = loadDocumentHistory;
window.setHistoryFilter = setHistoryFilter;
window.clearHistoryFilters = clearHistoryFilters;
window.openDeleteModal = openDeleteModal;
window.closeDeleteModal = closeDeleteModal;
window.confirmDeleteDocument = confirmDeleteDocument;
window.selectDocument = selectDocument;
window.togglePasswordVisibility = togglePasswordVisibility;
window.updatePasswordStrength = updatePasswordStrength;
window.toggleMobileSidebar = toggleMobileSidebar;
window.toggleProfileMenu = toggleProfileMenu;
window.resetUploadSelection = resetUploadSelection;

document.addEventListener("click", (event) => {
    const menu = document.getElementById("sidebarProfileMenu");
    const trigger = document.getElementById("sidebarUserCard");
    if (!menu || menu.style.display === "none") return;
    if (menu.contains(event.target) || (trigger && trigger.contains(event.target))) {
        return;
    }
    toggleProfileMenu(false);
});

document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        closeDeleteModal();
        toggleProfileMenu(false);
        toggleMobileSidebar(false);
    }
});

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

    initHoverSidebar();
    initSidebarEntranceAnimation();
    initDocumentUploadControls();

    const historySearchInput = document.getElementById("historySearchInput");
    const historySearchClearBtn = document.getElementById("historySearchClearBtn");
    if (historySearchInput) {
        historySearchInput.addEventListener("input", () => {
            appState.historySearchQuery = historySearchInput.value || "";
            if (historySearchClearBtn) {
                historySearchClearBtn.style.display = appState.historySearchQuery ? "inline-flex" : "none";
            }
            renderDocumentHistory();
        });
    }

    const vinInput = document.getElementById("vinInput");
    if (vinInput) {
        vinInput.addEventListener("input", updateVinCharCount);
        vinInput.addEventListener("keydown", (event) => {
            if (event.key === "Enter") {
                event.preventDefault();
                verifyVin();
            }
        });
        updateVinCharCount();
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
