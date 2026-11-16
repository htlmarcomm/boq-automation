"""Sign-in sessions: creation, refresh-token rotation, revocation."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import create_access_token, hash_token, new_refresh_token
from app.models.tables import AuthSession, User, now

# Another tab may present the refresh token this session just replaced; within this many
# seconds that is a race between tabs, not a stolen token.
ROTATION_GRACE_SECONDS = 30


class RefreshError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _aware(dt):
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def _lifetime(persistent: bool) -> timedelta:
    cfg = get_settings()
    return timedelta(days=cfg.refresh_token_expire_days) if persistent else timedelta(hours=cfg.session_refresh_expire_hours)


def start_session(db: Session, user: User, persistent: bool, user_agent: str, ip: str) -> tuple[AuthSession, str, str, int]:
    """Returns the session, its refresh token, an access token and that token's lifetime."""
    token, digest = new_refresh_token()
    session = AuthSession(user_id=user.id, token_hash=digest, persistent=persistent, user_agent=user_agent[:300],
                          ip_address=ip[:64], expires_at=now() + _lifetime(persistent))
    db.add(session)
    user.last_login_at = now()
    db.flush()
    access, ttl = create_access_token(user.id, session.id, user.role)
    return session, token, access, ttl


def refresh(db: Session, token: str) -> tuple[AuthSession, User, str | None, str, int]:
    """Exchange a refresh token. Returns the session, user, the new refresh token (None when
    the cookie already holds it, see ROTATION_GRACE_SECONDS), an access token and its lifetime."""
    if not token:
        raise RefreshError("not_authenticated", "Sign in to continue")
    digest = hash_token(token)
    session = db.scalar(select(AuthSession).where(AuthSession.token_hash == digest))
    rotated = None
    if session is None:
        session = db.scalar(select(AuthSession).where(AuthSession.previous_token_hash == digest))
        if session is None:
            raise RefreshError("invalid_token", "Your session is no longer valid. Please sign in again.")
        recent = (now() - _aware(session.last_used_at)).total_seconds() <= ROTATION_GRACE_SECONDS
        if not recent or session.revoked_at is not None:
            # An old token came back: someone holds a copy. End the session for everyone.
            revoke(db, session, "token_reuse")
            db.commit()
            raise RefreshError("session_revoked", "Your session was ended for security. Please sign in again.")
    else:
        rotated = new_refresh_token()
    if session.revoked_at is not None:
        raise RefreshError("session_revoked", "You have been signed out. Please sign in again.")
    if _aware(session.expires_at) <= now():
        revoke(db, session, "expired")
        db.commit()
        raise RefreshError("token_expired", "Your session has expired. Please sign in again.")
    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        revoke(db, session, "account_disabled")
        db.commit()
        raise RefreshError("account_disabled", "This account is disabled. Contact an administrator.")
    new_token = None
    if rotated is not None:
        new_token, new_digest = rotated
        session.previous_token_hash, session.token_hash = session.token_hash, new_digest
        session.last_used_at = now()
        if session.persistent:  # sliding expiry for "keep me signed in"
            session.expires_at = now() + _lifetime(True)
    access, ttl = create_access_token(user.id, session.id, user.role)
    db.commit()
    return session, user, new_token, access, ttl


def revoke(db: Session, session: AuthSession, reason: str) -> None:
    if session.revoked_at is None:
        session.revoked_at, session.revoked_reason = now(), reason


def revoke_all(db: Session, user_id: int, reason: str, except_session: int | None = None) -> int:
    stmt = update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
    if except_session is not None:
        stmt = stmt.where(AuthSession.id != except_session)
    return db.execute(stmt.values(revoked_at=now(), revoked_reason=reason)).rowcount or 0


def session_by_token(db: Session, token: str) -> AuthSession | None:
    if not token:
        return None
    digest = hash_token(token)
    return db.scalar(select(AuthSession).where(AuthSession.token_hash == digest)) or \
        db.scalar(select(AuthSession).where(AuthSession.previous_token_hash == digest))
