"""
Authentication, password hashing (Argon2id), strong password policy, temporary
exponential login backoff, revocable HTTP-only cookie sessions with idle timeout,
CSRF double-submit protection, and sliding-window rate limiting.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Deque, Dict, Optional, Tuple

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from db.database import get_db
from db.models import User, UserSession

# Maintained Argon2id password hasher with strong explicit parameters.
_password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,  # 64 MiB
    parallelism=2,
)

_EMAIL_RE = re.compile(
    r"^(?=.{1,254}$)(?=.{1,64}@)[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@(?:(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63})$"
)

# Local blocklist of common / easily guessed passwords (checked case-insensitively).
_COMMON_PASSWORDS = {
    "password",
    "password1",
    "password123",
    "password123!",
    "password1234",
    "password1234!",
    "p@ssw0rd",
    "p@ssw0rd123",
    "p@ssword1234",
    "qwerty12345!",
    "qwerty123456",
    "qwertyuiop1!",
    "welcome1234!",
    "welcome12345",
    "admin123456!",
    "administrator",
    "letmein1234!",
    "changeme123!",
    "iloveyou123!",
    "123456789012",
    "1234567890a!",
    "abc12345678!",
    "autolease123!",
    "autolease2026!",
    "supersecret1!",
    "monkey12345!",
    "dragon12345!",
    "football123!",
    "baseball123!",
    "sunshine123!",
    "princess123!",
    "passw0rd123!",
    "trustno1234!",
}

# Exponential temporary lockout schedule (never permanent).
_LOCKOUT_THRESHOLD = 5
_LOCKOUT_SECONDS_SCHEDULE = (60, 120, 300, 900)  # 1m -> 2m -> 5m -> 15m cap


# ---------------------------------------------------------------------------
# Cookie & Session Settings (env-configurable)
# ---------------------------------------------------------------------------

def get_session_cookie_name() -> str:
    return os.getenv("AUTH_COOKIE_NAME", "autolease_session").strip() or "autolease_session"


def get_csrf_cookie_name() -> str:
    return os.getenv("CSRF_COOKIE_NAME", "autolease_csrf").strip() or "autolease_csrf"


def get_session_expire_hours() -> int:
    raw = os.getenv("AUTH_SESSION_EXPIRE_HOURS", "24").strip()
    try:
        hours = int(raw)
        return max(1, min(hours, 24 * 30))
    except ValueError:
        return 24


def get_session_idle_minutes() -> int:
    raw = os.getenv("AUTH_SESSION_IDLE_MINUTES", "60").strip()
    try:
        minutes = int(raw)
        return max(5, min(minutes, 24 * 60))
    except ValueError:
        return 60


def get_cookie_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"}


def get_cookie_samesite() -> str:
    val = os.getenv("COOKIE_SAMESITE", "lax").strip().lower()
    return val if val in {"lax", "strict", "none"} else "lax"


# ---------------------------------------------------------------------------
# Input Validation & Strong Password Policy
# ---------------------------------------------------------------------------

def normalize_and_validate_email(raw_email: str) -> str:
    trimmed = (raw_email or "").strip()
    if not trimmed or len(trimmed) > 254 or " " in trimmed or not _EMAIL_RE.match(trimmed):
        raise ValueError("Enter a valid email address.")
    return trimmed.lower()


def validate_password_strength(password: str, email: Optional[str] = None) -> None:
    """
    Enforce strong password policy WITHOUT trimming or silently modifying input:
    - 12 to 128 characters
    - At least one uppercase letter, lowercase letter, number, and special character
    - Rejects common passwords and passwords containing the user's email / local-part
    """
    if not isinstance(password, str) or not password:
        raise ValueError("Password is required.")
    if len(password) < 12:
        raise ValueError("Password must be at least 12 characters long.")
    if len(password) > 128:
        raise ValueError("Password must be 128 characters or fewer.")

    if not any(ch.isupper() for ch in password):
        raise ValueError("Password must include at least one uppercase letter.")
    if not any(ch.islower() for ch in password):
        raise ValueError("Password must include at least one lowercase letter.")
    if not any(ch.isdigit() for ch in password):
        raise ValueError("Password must include at least one number.")
    if not any((not ch.isalnum()) and (not ch.isspace()) for ch in password):
        raise ValueError("Password must include at least one special character.")

    pw_lower = password.lower()
    if pw_lower in _COMMON_PASSWORDS:
        raise ValueError("This password is too common. Please choose a stronger password.")

    if email:
        email_lower = email.strip().lower()
        if email_lower and email_lower in pw_lower:
            raise ValueError("Password must not contain your email address.")
        local_part = email_lower.split("@", 1)[0]
        local_alpha = re.sub(r"[^a-z0-9]", "", local_part)
        if len(local_part) >= 4 and local_part in pw_lower:
            raise ValueError("Password must not contain your email username.")
        if len(local_alpha) >= 4 and local_alpha in re.sub(r"[^a-z0-9]", "", pw_lower):
            raise ValueError("Password must not contain variations of your email username.")


def validate_name(raw_name: str) -> str:
    cleaned = (raw_name or "").strip()
    if len(cleaned) < 2 or len(cleaned) > 120:
        raise ValueError("Name must be between 2 and 120 characters.")
    return cleaned


# ---------------------------------------------------------------------------
# Password Hashing & Account Brute-Force Protection
# ---------------------------------------------------------------------------

def hash_password(plain_password: str) -> str:
    return _password_hasher.hash(plain_password)


def verify_password(password_hash: str, plain_password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError, ValueError):
        return False


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime) -> datetime:
    """Ensure SQLite naive datetimes are compared cleanly as UTC-aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_account_locked(user: User) -> Tuple[bool, int]:
    """Return (is_locked, retry_after_seconds) for temporary account lockout."""
    if user.locked_until is None:
        return False, 0
    now = _utcnow()
    locked_until = _as_utc(user.locked_until)
    if locked_until > now:
        return True, max(1, int((locked_until - now).total_seconds()))
    return False, 0


def record_failed_login(db: Session, user: User) -> Optional[datetime]:
    """
    Increment failed login counter and apply temporary exponential backoff
    after _LOCKOUT_THRESHOLD consecutive failures (never permanent).
    """
    attempts = int(user.failed_login_attempts or 0) + 1
    user.failed_login_attempts = attempts
    if attempts >= _LOCKOUT_THRESHOLD:
        idx = min(attempts - _LOCKOUT_THRESHOLD, len(_LOCKOUT_SECONDS_SCHEDULE) - 1)
        lock_seconds = _LOCKOUT_SECONDS_SCHEDULE[idx]
        user.locked_until = _utcnow() + timedelta(seconds=lock_seconds)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user.locked_until


def reset_failed_logins(db: Session, user: User) -> None:
    if user.failed_login_attempts or user.locked_until is not None:
        user.failed_login_attempts = 0
        user.locked_until = None
        db.add(user)
        db.commit()


# ---------------------------------------------------------------------------
# Session Tokens, Idle Timeout, Fixation Protection & Revocation
# ---------------------------------------------------------------------------

def generate_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(24)


def create_user_session(db: Session, user: User) -> Tuple[UserSession, str, str]:
    """Create a persisted, revocable session row and return (session, raw_token, csrf_token)."""
    now = _utcnow()
    raw_token = generate_session_token()
    csrf_token = generate_csrf_token()
    expires_at = now + timedelta(hours=get_session_expire_hours())

    session_row = UserSession(
        user_id=user.id,
        token_hash=hash_session_token(raw_token),
        csrf_token=csrf_token,
        expires_at=expires_at,
        last_activity_at=now,
        revoked=False,
    )
    db.add(session_row)
    db.commit()
    db.refresh(session_row)
    return session_row, raw_token, csrf_token


def revoke_prior_cookie_session(request: Request, db: Session) -> None:
    """
    Prevent session fixation: if a client presents an existing session cookie
    while logging in or registering, revoke that old session before issuing a new one.
    """
    raw_token = request.cookies.get(get_session_cookie_name())
    if not raw_token:
        return
    token_hash = hash_session_token(raw_token)
    existing = db.scalars(select(UserSession).where(UserSession.token_hash == token_hash)).first()
    if existing is not None and not existing.revoked:
        existing.revoked = True
        db.add(existing)
        db.commit()


def set_auth_cookies(response: Response, raw_token: str, csrf_token: str) -> None:
    max_age = get_session_expire_hours() * 3600
    secure = get_cookie_secure()
    samesite = get_cookie_samesite()

    # Session cookie MUST be HTTP-only so JavaScript cannot access it.
    response.set_cookie(
        key=get_session_cookie_name(),
        value=raw_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite=samesite,
        path="/",
    )
    # CSRF double-submit cookie is intentionally readable by same-origin JS.
    response.set_cookie(
        key=get_csrf_cookie_name(),
        value=csrf_token,
        max_age=max_age,
        httponly=False,
        secure=secure,
        samesite=samesite,
        path="/",
    )


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(key=get_session_cookie_name(), path="/")
    response.delete_cookie(key=get_csrf_cookie_name(), path="/")


def get_active_session(
    request: Request,
    db: Session,
    *,
    touch_activity: bool = False,
) -> Optional[UserSession]:
    """
    Look up the active, unrevoked, unexpired, non-idle UserSession for the request cookie.
    When touch_activity=True, updates last_activity_at safely.
    """
    raw_token = request.cookies.get(get_session_cookie_name())
    if not raw_token:
        return None

    token_hash = hash_session_token(raw_token)
    stmt = (
        select(UserSession)
        .options(selectinload(UserSession.user))
        .where(UserSession.token_hash == token_hash)
    )
    session_row = db.scalars(stmt).first()
    if session_row is None or session_row.revoked:
        return None

    now = _utcnow()
    if _as_utc(session_row.expires_at) <= now:
        return None

    idle_limit = timedelta(minutes=get_session_idle_minutes())
    last_active = _as_utc(session_row.last_activity_at or session_row.created_at)
    if (now - last_active) >= idle_limit:
        # Mark idle-expired session revoked so it cannot be reused later.
        session_row.revoked = True
        db.add(session_row)
        db.commit()
        return None

    if session_row.user is None or not session_row.user.is_active:
        return None

    if touch_activity:
        session_row.last_activity_at = now
        db.add(session_row)
        db.commit()

    return session_row


def verify_csrf_for_session(request: Request, session_row: UserSession) -> None:
    """Enforce CSRF double-submit header matching the persisted session token."""
    if request.method.upper() in {"GET", "HEAD", "OPTIONS"}:
        return

    header_token = request.headers.get("X-CSRF-Token", "").strip()
    if not header_token or not hmac.compare_digest(header_token, session_row.csrf_token):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token.")


def require_authenticated_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """FastAPI dependency requiring a valid authenticated session (and CSRF on writes)."""
    session_row = get_active_session(request, db, touch_activity=True)
    if session_row is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    verify_csrf_for_session(request, session_row)
    return session_row.user


def revoke_session(db: Session, session_row: UserSession) -> None:
    session_row.revoked = True
    db.add(session_row)
    db.commit()


def revoke_all_user_sessions(db: Session, user_id) -> int:
    """Revoke every active session belonging to user_id and return count updated."""
    result = db.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id, UserSession.revoked.is_(False))
        .values(revoked=True)
    )
    db.commit()
    return int(result.rowcount or 0)


def serialize_user(user: User) -> Dict[str, object]:
    """Safe public representation of a User (never includes password_hash or lockout internals)."""
    return {
        "id": str(user.id),
        "name": user.name,
        "email": user.email,
        "is_active": bool(user.is_active),
        "created_at": user.created_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Sliding-Window Rate Limiter (Auth & Public VIN Lookup)
# ---------------------------------------------------------------------------

class AuthRateLimiter:
    """Simple thread-safe in-memory rate limiter for auth and public endpoints."""

    def __init__(self) -> None:
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, max_attempts: int = 20, window_seconds: int = 60) -> bool:
        """Return True if request is allowed, False if rate limit is exceeded."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_attempts:
                return False
            bucket.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


auth_rate_limiter = AuthRateLimiter()


def enforce_auth_rate_limit(request: Request, action: str, email: Optional[str] = None) -> None:
    max_attempts = int(os.getenv("AUTH_RATE_LIMIT_MAX_ATTEMPTS", "20"))
    window_seconds = int(os.getenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "60"))
    client_ip = request.client.host if request.client else "unknown"
    ip_key = f"{action}:ip:{client_ip}"
    if not auth_rate_limiter.check(ip_key, max_attempts=max_attempts, window_seconds=window_seconds):
        raise HTTPException(
            status_code=429,
            detail="Too many authentication attempts. Please try again later.",
        )
    if email:
        acct_max = int(os.getenv("AUTH_ACCOUNT_RATE_LIMIT_MAX_ATTEMPTS", "10"))
        acct_key = f"{action}:acct:{email.strip().lower()}"
        if not auth_rate_limiter.check(acct_key, max_attempts=acct_max, window_seconds=window_seconds):
            raise HTTPException(
                status_code=429,
                detail="Too many authentication attempts. Please try again later.",
            )


def enforce_vin_rate_limit(request: Request) -> None:
    max_attempts = int(os.getenv("VIN_RATE_LIMIT_MAX_ATTEMPTS", "30"))
    window_seconds = int(os.getenv("VIN_RATE_LIMIT_WINDOW_SECONDS", "60"))
    client_ip = request.client.host if request.client else "unknown"
    key = f"vin:ip:{client_ip}"
    if not auth_rate_limiter.check(key, max_attempts=max_attempts, window_seconds=window_seconds):
        raise HTTPException(
            status_code=429,
            detail="Too many VIN lookup requests. Please try again later.",
        )
