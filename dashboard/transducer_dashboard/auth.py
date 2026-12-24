"""Dashboard local auth: password hashing, sessions, CSRF, and DB user store."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

COOKIE_NAME = "transducer_dashboard"
COOKIE_SALT = "transducer-dashboard-session"
CSRF_COOKIE_NAME = "transducer_dashboard_csrf"
CSRF_FORM_FIELD = "csrf_token"
LOGIN_ROUTE = "/login"
LOGOUT_ROUTE = "/logout"
ALLOWED_ROLES = {"owner", "editor"}
DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS = 30
MAX_LIVE_SESSION_REVALIDATE_SECONDS = 300


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def hash_password(password: str) -> str:
    """Hash password with Argon2id. Never store plaintext."""
    try:
        from argon2 import PasswordHasher

        return PasswordHasher().hash(password)
    except Exception:
        # Fallback for constrained test/dev envs without argon2-cffi installed.
        # Format is explicit so verification can reject unknown schemes.
        salt = os.urandom(16)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
        return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash:
        return False
    if password_hash.startswith("$argon2"):
        try:
            from argon2 import PasswordHasher
            from argon2.exceptions import VerificationError, VerifyMismatchError

            try:
                return PasswordHasher().verify(password_hash, password)
            except (VerificationError, VerifyMismatchError):
                return False
        except Exception:
            return False
    if password_hash.startswith("scrypt$"):
        try:
            _, salt_b64, dk_b64 = password_hash.split("$", 2)
            salt = base64.b64decode(salt_b64.encode())
            expected = base64.b64decode(dk_b64.encode())
            actual = hashlib.scrypt(
                password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32
            )
            return hmac.compare_digest(actual, expected)
        except Exception:
            return False
    return False


@dataclass(frozen=True)
class Session:
    user_id: int
    email: str
    role: str
    session_version: int

    @property
    def label(self) -> str:
        # Back-compat for UI/state code keyed by label.
        return f"user:{self.user_id}"

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"


def validate_user_record(user: Mapping[str, Any] | None) -> Session | None:
    """Return a validated Session from a DB user record, or None when invalid.

    Shared rule used by cookie revalidation and Panel-side mutation guards.
    """
    if user is None:
        return None
    if not user.get("is_active"):
        return None
    try:
        user_id = int(user.get("user_id") or 0)
        session_version = int(user.get("session_version") or 0)
    except (TypeError, ValueError):
        return None
    email = str(user.get("email") or "")
    role = str(user.get("role") or "")
    if user_id <= 0 or not email:
        return None
    if role not in ALLOWED_ROLES:
        return None
    if session_version < 1:
        return None
    return Session(
        user_id=user_id,
        email=email,
        role=role,
        session_version=session_version,
    )


def _session_from_user_record(user: Mapping[str, Any] | None) -> Session | None:
    # Back-compat name; prefer validate_user_record.
    return validate_user_record(user)


def validate_live_session(
    session: Session | None,
    auth_store: Any | None,
) -> Session | None:
    """Revalidate an established Session against current DB user state.

    Shared invalidation rule for cookie resolution, Panel action guards, and
    long-lived live sessions: deactivated users, invalid roles, and
    ``session_version`` bumps revoke the session. Role/email changes are
    allowed and return the DB-authoritative session. Fails closed when the
    auth store cannot be read.
    """

    if session is None:
        return None
    if auth_store is None:
        return session
    getter = getattr(auth_store, "get_by_id", None)
    if getter is None:
        return session
    try:
        user = getter(session.user_id)
    except Exception:
        return None
    current = validate_user_record(user)
    if current is None:
        return None
    if current.user_id != int(session.user_id):
        return None
    if current.session_version != int(session.session_version):
        return None
    return current


class LiveSessionValidator:
    """Bounded-interval revalidation cache for one live Panel websocket session.

    Broker deliveries and periodic websocket checks call ``check()``; at most
    one DB lookup happens per ``interval_seconds``. Sensitive user actions call
    ``_require_active_session()`` for immediate revalidation and refresh this
    cache via ``record()``.
    """

    def __init__(
        self,
        auth_store: Any | None,
        *,
        interval_seconds: float = DEFAULT_LIVE_SESSION_REVALIDATE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._auth_store = auth_store
        self._interval = max(0.0, float(interval_seconds))
        self._clock = clock
        self._checked_at: float | None = None
        self._cached: Session | None = None

    def check(self, session: Session | None) -> Session | None:
        """Return the validated Session, or None if revoked (cached for TTL)."""

        if session is None:
            return None
        now = self._clock()
        cached = self._cached
        if (
            self._checked_at is not None
            and now - self._checked_at < self._interval
            and (
                cached is None
                or (
                    cached.user_id == int(session.user_id)
                    and cached.session_version == int(session.session_version)
                )
            )
        ):
            return cached
        current = validate_live_session(session, self._auth_store)
        # Cache failures too (fail-closed) so an auth-store outage cannot
        # trigger a DB attempt on every live event within the interval.
        self._record(current, now)
        return current

    def record(self, session: Session) -> None:
        """Seed/refresh the cache after an authoritative fresh validation."""

        self._record(session, self._clock())

    def invalidate(self) -> None:
        self._checked_at = None
        self._cached = None

    def _record(self, session: Session | None, now: float) -> None:
        self._checked_at = now
        self._cached = session


class SessionCodec:
    """Sign, verify, and decode the dashboard session cookie."""

    def __init__(self, secret_key: str, max_age: int) -> None:
        self._serializer = URLSafeTimedSerializer(secret_key, salt=COOKIE_SALT)
        self._max_age = max_age

    def dump(self, *, user_id: int, email: str, role: str, session_version: int) -> str:
        return self._serializer.dumps(
            {
                "uid": int(user_id),
                "email": email,
                "role": role,
                "sv": int(session_version),
            }
        )

    def load(self, raw: str | None) -> Session | None:
        if not raw:
            return None
        try:
            payload = self._serializer.loads(raw, max_age=self._max_age)
        except (BadSignature, SignatureExpired):
            return None
        if not isinstance(payload, dict):
            return None
        # Back-compat: old token sessions are ignored (force re-login).
        uid = payload.get("uid")
        email = payload.get("email")
        role = payload.get("role")
        sv = payload.get("sv", 1)
        if not isinstance(uid, int) or uid <= 0:
            return None
        if not isinstance(email, str) or not email:
            return None
        if role not in ALLOWED_ROLES:
            return None
        if not isinstance(sv, int) or sv < 1:
            return None
        return Session(user_id=uid, email=email, role=role, session_version=sv)

    def from_cookies(self, cookies: Mapping[str, str]) -> Session | None:
        return self.load(cookies.get(COOKIE_NAME))

    def validated_session_from_cookies(
        self,
        cookies: Mapping[str, str],
        auth_store: "DashboardAuthStore | None" = None,
    ) -> Session | None:
        """Decode cookie and, when a store is available, enforce current DB state.

        Revalidation is the shared invalidation point for FastAPI and Panel:
        deactivated users, role changes away from allowed roles, and
        session_version bumps all invalidate an existing cookie.
        """
        session = self.from_cookies(cookies)
        if session is None or auth_store is None:
            return session
        return validate_live_session(session, auth_store)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_tokens_match(cookie_token: str | None, form_token: str | None) -> bool:
    if not cookie_token or not form_token:
        return False
    return hmac.compare_digest(cookie_token, form_token)


class LoginRateLimiter:
    """Simple in-memory login limiter (best-effort; per-process)."""

    def __init__(self, *, max_attempts: int, window_seconds: int) -> None:
        self.max_attempts = max(1, max_attempts)
        self.window_seconds = max(1, window_seconds)
        self._events: dict[str, list[float]] = {}

    def _prune(self, key: str, now: float) -> list[float]:
        events = [t for t in self._events.get(key, []) if now - t < self.window_seconds]
        self._events[key] = events
        return events

    def check(self, key: str) -> bool:
        now = time.monotonic()
        return len(self._prune(key, now)) < self.max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        events = self._prune(key, now)
        events.append(now)
        self._events[key] = events

    def clear(self, key: str) -> None:
        self._events.pop(key, None)


class DashboardAuthStore:
    """DB-backed dashboard users. Uses psycopg lazily."""

    def __init__(self, dsn: str):
        self.dsn = dsn

    def _connect(self):
        import psycopg
        from psycopg.rows import dict_row

        return psycopg.connect(self.dsn, row_factory=dict_row)

    def count_users(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM dashboard_auth.user_account").fetchone()
        return int(row["n"] if row else 0)

    def count_owners(self) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n
                  FROM dashboard_auth.user_account
                 WHERE role='owner' AND is_active=true
                """
            ).fetchone()
        return int(row["n"] if row else 0)

    def get_by_email(self, email: str) -> dict[str, Any] | None:
        norm = normalize_email(email)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT user_id, email, email_normalized, password_hash, role, is_active,
                       must_change_password, session_version, created_at, updated_at, last_login_at
                  FROM dashboard_auth.user_account
                 WHERE email_normalized = %s
                """,
                (norm,),
            ).fetchone()
        return dict(row) if row else None

    def get_by_id(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT user_id, email, email_normalized, password_hash, role, is_active,
                       must_change_password, session_version, created_at, updated_at, last_login_at
                  FROM dashboard_auth.user_account
                 WHERE user_id = %s
                """,
                (int(user_id),),
            ).fetchone()
        return dict(row) if row else None

    def create_user(
        self,
        *,
        email: str,
        password: str,
        role: str,
        created_by: str | None = None,
        must_change_password: bool = False,
    ) -> dict[str, Any]:
        norm = normalize_email(email)
        if not norm or "@" not in norm:
            raise ValueError("A valid email address is required")
        if role not in {"owner", "editor"}:
            raise ValueError("Role must be owner or editor")
        if not password or len(password) < 12:
            raise ValueError("Password must be at least 12 characters")
        pw_hash = hash_password(password)
        with self._connect() as conn, conn.transaction():
            row = conn.execute(
                """
                INSERT INTO dashboard_auth.user_account
                    (email, email_normalized, password_hash, role, is_active,
                     must_change_password, created_by)
                VALUES (%s, %s, %s, %s, true, %s, %s)
                RETURNING user_id, email, email_normalized, role, is_active, must_change_password,
                          session_version, created_at, updated_at, last_login_at
                """,
                (email.strip(), norm, pw_hash, role, must_change_password, created_by),
            ).fetchone()
        return dict(row)  # type: ignore[arg-type]

    def authenticate(self, email: str, password: str) -> dict[str, Any] | None:
        user = self.get_by_email(email)
        if user is None or not user.get("is_active"):
            # dummy verify to reduce timing leak on unknown user
            verify_password("scrypt$AA==$AA==", password or "")
            return None
        if not verify_password(str(user.get("password_hash") or ""), password or ""):
            return None
        with self._connect() as conn, conn.transaction():
            conn.execute(
                """
                UPDATE dashboard_auth.user_account
                   SET last_login_at = now(), updated_at = now()
                 WHERE user_id=%s
                """,
                (user["user_id"],),
            )
            row = conn.execute(
                """
                SELECT user_id, email, email_normalized, role, is_active,
                       must_change_password, session_version
                  FROM dashboard_auth.user_account WHERE user_id=%s
                """,
                (user["user_id"],),
            ).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id, email, role, is_active, must_change_password,
                       created_at, updated_at, last_login_at
                  FROM dashboard_auth.user_account
                 ORDER BY role DESC, email_normalized
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def set_active(self, user_id: int, active: bool) -> None:
        with self._connect() as conn, conn.transaction():
            if not active and self._would_remove_last_owner(conn, user_id):
                raise ValueError("Cannot disable the last active owner")
            conn.execute(
                """
                UPDATE dashboard_auth.user_account
                   SET is_active=%s, updated_at=now(), session_version=session_version+1
                 WHERE user_id=%s
                """,
                (bool(active), int(user_id)),
            )

    def set_role(self, user_id: int, role: str) -> None:
        if role not in {"owner", "editor"}:
            raise ValueError("Role must be owner or editor")
        with self._connect() as conn, conn.transaction():
            if role != "owner" and self._would_remove_last_owner(conn, user_id):
                raise ValueError("Cannot demote the last active owner")
            conn.execute(
                """
                UPDATE dashboard_auth.user_account
                   SET role=%s, updated_at=now(), session_version=session_version+1
                 WHERE user_id=%s
                """,
                (role, int(user_id)),
            )

    def reset_password(self, user_id: int, password: str) -> None:
        if not password or len(password) < 12:
            raise ValueError("Password must be at least 12 characters")
        pw_hash = hash_password(password)
        with self._connect() as conn, conn.transaction():
            conn.execute(
                """
                UPDATE dashboard_auth.user_account
                   SET password_hash=%s, updated_at=now(), session_version=session_version+1
                 WHERE user_id=%s
                """,
                (pw_hash, int(user_id)),
            )

    def _would_remove_last_owner(self, conn, user_id: int) -> bool:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n
              FROM dashboard_auth.user_account
             WHERE role='owner' AND is_active=true AND user_id <> %s
            """,
            (int(user_id),),
        ).fetchone()
        # If target is active owner and no other active owners remain, block.
        target = conn.execute(
            "SELECT role, is_active FROM dashboard_auth.user_account WHERE user_id=%s",
            (int(user_id),),
        ).fetchone()
        if not target:
            return False
        return bool(target["is_active"] and target["role"] == "owner" and int(row["n"]) == 0)


def bootstrap_owner_if_needed(store: DashboardAuthStore, *, email: str, password: str) -> bool:
    """Create owner only when there are no users. Do not overwrite existing accounts."""
    if store.count_users() > 0:
        return False
    if not email or not password:
        raise RuntimeError(
            "No dashboard users exist. Set DASHBOARD_OWNER_EMAIL and DASHBOARD_OWNER_PASSWORD "
            "(or DASHBOARD_OWNER_PASSWORD_FILE) to bootstrap the initial owner account."
        )
    store.create_user(email=email, password=password, role="owner", created_by="bootstrap")
    return True
