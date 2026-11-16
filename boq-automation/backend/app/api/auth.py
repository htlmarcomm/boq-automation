"""Sign in, refresh, sign out, own profile. There is deliberately no self-registration:
accounts are created by an administrator (see app/api/users.py)."""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import auth_error, aware, current_user, user_permissions
from app.core.config import get_settings
from app.core.permissions import role_label
from app.core.rate_limit import login_limiter
from app.core.security import hash_password, needs_rehash, password_problem, verify_password
from app.database.session import get_db
from app.models.tables import User, now
from app.services import auth as sessions

log = logging.getLogger("app.auth")
router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE = "boq_refresh"
COOKIE_PATH = "/api/auth"


class LoginIn(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)  # email or username
    password: str = Field(min_length=1, max_length=256)
    remember: bool = False


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


def user_out(user: User) -> dict:
    return {"id": user.id, "username": user.name, "full_name": user.full_name or user.name, "email": user.email,
            "role": user.role, "role_label": role_label(user.role), "status": user.status,
            "permissions": user_permissions(user), "must_change_password": bool(user.must_change_password),
            "last_login_at": aware(user.last_login_at), "created_at": aware(user.created_at)}


def _token_response(response: Response, user: User, access: str, ttl: int, refresh_token: str | None,
                    persistent: bool) -> dict:
    if refresh_token is not None:
        cfg = get_settings()
        max_age = cfg.refresh_token_expire_days * 86400 if persistent else None  # None = browser session
        response.set_cookie(COOKIE, refresh_token, max_age=max_age, path=COOKIE_PATH, httponly=True,
                            secure=cfg.auth_cookie_secure, samesite=cfg.auth_cookie_samesite)
    response.headers["Cache-Control"] = "no-store"
    return {"access_token": access, "token_type": "bearer", "expires_in": ttl, "user": user_out(user)}


def _clear_cookie(response: Response) -> None:
    cfg = get_settings()
    response.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, secure=cfg.auth_cookie_secure,
                           samesite=cfg.auth_cookie_samesite)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    cfg = get_settings()
    ident = body.identifier.strip().lower()
    ip = _client_ip(request)
    keys = {f"acct:{ident}": cfg.login_max_attempts, f"ip:{ip}": cfg.login_ip_max_attempts}
    wait = login_limiter.retry_after(keys, cfg.login_window_seconds)
    if wait:
        log.warning("Sign-in throttled for %r from %s", ident, ip)
        raise HTTPException(429, f"Too many failed sign-in attempts. Try again in {max(1, wait // 60)} minute(s).",
                            headers={"Retry-After": str(wait)})
    user = db.scalar(select(User).where(or_(func.lower(User.email) == ident, func.lower(User.name) == ident)))
    if not verify_password(body.password, user.password_hash if user else None):
        login_limiter.failed(*keys)
        log.info("Failed sign-in for %r from %s", ident, ip)
        raise auth_error("invalid_credentials", "Incorrect email/username or password")
    if not user.is_active:
        # Only said after the right password, so it does not reveal which accounts exist.
        raise HTTPException(403, "This account is disabled. Contact an administrator.")
    login_limiter.clear(f"acct:{ident}")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
    _, refresh_token, access, ttl = sessions.start_session(
        db, user, body.remember, request.headers.get("user-agent", ""), ip)
    db.commit()
    log.info("User %s signed in from %s", user.id, ip)
    return _token_response(response, user, access, ttl, refresh_token, body.remember)


@router.post("/refresh")
def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        session, user, new_token, access, ttl = sessions.refresh(db, request.cookies.get(COOKIE, ""))
    except sessions.RefreshError as e:
        failed = JSONResponse(status_code=401, content={"detail": e.message},
                              headers={"WWW-Authenticate": "Bearer", "X-Auth-Error": e.code, "Cache-Control": "no-store"})
        _clear_cookie(failed)
        return failed
    return _token_response(response, user, access, ttl, new_token, session.persistent)


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    """Ends this device's session. Works with an expired access token: the refresh cookie
    identifies the session, so signing out never fails."""
    session = sessions.session_by_token(db, request.cookies.get(COOKIE, ""))
    if session is not None:
        sessions.revoke(db, session, "logout")
        db.commit()
    _clear_cookie(response)
    return {"ok": True}


@router.post("/logout-all")
def logout_all(response: Response, user: User = Depends(current_user), db: Session = Depends(get_db)):
    count = sessions.revoke_all(db, user.id, "logout_all")
    db.commit()
    _clear_cookie(response)
    return {"ok": True, "sessions_ended": count}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user_out(user)


@router.post("/change-password")
def change_password(body: PasswordChangeIn, request: Request, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    problem = password_problem(body.new_password, user.name, user.email or "")
    if problem:
        raise HTTPException(422, problem)
    if verify_password(body.new_password, user.password_hash):
        raise HTTPException(422, "Choose a password different from the current one")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    user.password_changed_at = user.updated_at = now()
    # Every other device must sign in again with the new password.
    sessions.revoke_all(db, user.id, "password_changed", except_session=request.state.session_id)
    db.commit()
    return user_out(user)
