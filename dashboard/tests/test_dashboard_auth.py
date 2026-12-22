from transducer_dashboard.auth import (
    COOKIE_NAME,
    LoginRateLimiter,
    SessionCodec,
    bootstrap_owner_if_needed,
    csrf_tokens_match,
    hash_password,
    new_csrf_token,
    normalize_email,
    validate_user_record,
    verify_password,
)


def test_session_roundtrip() -> None:
    codec = SessionCodec("x" * 32, 60)
    raw = codec.dump(user_id=7, email="owner@example.com", role="owner", session_version=1)
    session = codec.load(raw)
    assert session is not None
    assert session.user_id == 7
    assert session.email == "owner@example.com"
    assert session.role == "owner"
    assert session.label == "user:7"


def test_session_reads_cookie() -> None:
    codec = SessionCodec("x" * 32, 60)
    raw = codec.dump(user_id=1, email="e@example.com", role="editor", session_version=2)
    session = codec.from_cookies({COOKIE_NAME: raw})
    assert session is not None
    assert session.role == "editor"


def test_missing_or_tampered_cookie_rejected() -> None:
    codec = SessionCodec("x" * 32, 60)
    raw = codec.dump(user_id=1, email="e@example.com", role="editor", session_version=1)
    assert codec.from_cookies({}) is None
    assert codec.load(None) is None
    assert codec.load(raw + "x") is None
    assert codec.load("garbage") is None


def test_legacy_token_session_rejected() -> None:
    # old shape {label, token} should not authenticate
    from itsdangerous import URLSafeTimedSerializer

    from transducer_dashboard.auth import COOKIE_SALT

    raw = URLSafeTimedSerializer("x" * 32, salt=COOKIE_SALT).dumps({"label": "alice", "token": "t"})
    codec = SessionCodec("x" * 32, 60)
    assert codec.load(raw) is None


def test_password_hash_and_verify() -> None:
    pw = "correct horse battery staple"
    h = hash_password(pw)
    assert h != pw
    assert verify_password(h, pw) is True
    assert verify_password(h, "wrong-password") is False
    assert "correct horse" not in h


def test_normalize_email() -> None:
    assert normalize_email("  Owner@Example.COM ") == "owner@example.com"


def test_csrf_match() -> None:
    tok = new_csrf_token()
    assert csrf_tokens_match(tok, tok) is True
    assert csrf_tokens_match(tok, "other") is False
    assert csrf_tokens_match(None, tok) is False


def test_login_rate_limiter() -> None:
    lim = LoginRateLimiter(max_attempts=2, window_seconds=60)
    assert lim.check("k") is True
    lim.record_failure("k")
    assert lim.check("k") is True
    lim.record_failure("k")
    assert lim.check("k") is False
    lim.clear("k")
    assert lim.check("k") is True


class FakeAuthStore:
    def __init__(self, users=None):
        self.users = list(users or [])

    def count_users(self):
        return len(self.users)

    def create_user(self, **kw):
        user = {"user_id": len(self.users) + 1, **kw}
        self.users.append(user)
        return user


def test_bootstrap_owner_only_when_empty() -> None:
    store = FakeAuthStore()
    created = bootstrap_owner_if_needed(
        store, email="owner@example.com", password="long-password-123"
    )
    assert created is True
    assert store.users[0]["role"] == "owner"

    created2 = bootstrap_owner_if_needed(store, email="x@example.com", password="long-password-123")
    assert created2 is False
    assert len(store.users) == 1


def test_bootstrap_requires_config_when_empty() -> None:
    store = FakeAuthStore()
    try:
        bootstrap_owner_if_needed(store, email="", password="")
    except RuntimeError as e:
        assert "DASHBOARD_OWNER_EMAIL" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_auth_store_role_active_password_methods_contract() -> None:
    # lightweight contract against fake-like expectations
    from transducer_dashboard.auth import DashboardAuthStore

    # ensure methods exist (DB integration covered by Docker/manual stack)
    assert hasattr(DashboardAuthStore, "list_users")
    assert hasattr(DashboardAuthStore, "set_role")
    assert hasattr(DashboardAuthStore, "set_active")
    assert hasattr(DashboardAuthStore, "reset_password")

class _SessionStore:
    def __init__(self, user):
        self.user = dict(user) if user else None

    def get_by_id(self, user_id: int):
        if not self.user or int(self.user.get("user_id")) != int(user_id):
            return None
        return dict(self.user)


def _valid_user(**overrides):
    user = {
        "user_id": 7,
        "email": "owner@example.com",
        "role": "owner",
        "is_active": True,
        "session_version": 2,
    }
    user.update(overrides)
    return user


def test_validate_user_record_rejects_invalid_states() -> None:
    assert validate_user_record(None) is None
    assert validate_user_record(_valid_user(is_active=False)) is None
    assert validate_user_record(_valid_user(role="viewer")) is None
    assert validate_user_record(_valid_user(session_version=0)) is None
    assert validate_user_record(_valid_user(user_id=0)) is None
    assert validate_user_record(_valid_user(email="")) is None


def test_validated_session_from_cookies_revalidates_db_user() -> None:
    codec = SessionCodec("x" * 32, 60)
    raw = codec.dump(user_id=7, email="old@example.com", role="editor", session_version=2)
    store = _SessionStore(_valid_user(email="new@example.com", role="owner", session_version=2))

    session = codec.validated_session_from_cookies({COOKIE_NAME: raw}, store)

    assert session is not None
    assert session.user_id == 7
    assert session.email == "new@example.com"
    assert session.role == "owner"
    assert session.session_version == 2


def test_validated_session_from_cookies_rejects_inactive_role_and_version_bump() -> None:
    codec = SessionCodec("x" * 32, 60)
    raw = codec.dump(user_id=7, email="owner@example.com", role="owner", session_version=2)

    assert codec.validated_session_from_cookies({COOKIE_NAME: raw}, _SessionStore(_valid_user(is_active=False))) is None
    assert codec.validated_session_from_cookies({COOKIE_NAME: raw}, _SessionStore(_valid_user(role="viewer"))) is None
    assert codec.validated_session_from_cookies({COOKIE_NAME: raw}, _SessionStore(_valid_user(session_version=3))) is None
