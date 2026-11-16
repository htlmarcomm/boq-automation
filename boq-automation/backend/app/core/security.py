"""Password hashing (Argon2id), access tokens (JWT) and refresh tokens (opaque, hashed at rest)."""
import hashlib
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings

log = logging.getLogger(__name__)

# argon2-cffi defaults follow RFC 9106's recommended Argon2id parameters.
_hasher = PasswordHasher()
# Verified against when the account does not exist, so a wrong username takes as long as a wrong password.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


class TokenError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def password_problem(password: str, *personal: str) -> str | None:
    """Why a new password is not acceptable, or None."""
    n = get_settings().password_min_length
    if len(password) < n:
        return f"Password must be at least {n} characters"
    if len(password) > 256:
        return "Password must be at most 256 characters"
    if not re.search(r"[A-Za-z]", password) or not re.search(r"[^A-Za-z]", password):
        return "Password must contain letters and at least one number or symbol"
    low = password.lower()
    for p in personal:
        p = (p or "").lower().split("@")[0]
        if len(p) >= 3 and p in low:
            return "Password must not contain your username or email"
    return None


@lru_cache
def _secret() -> str:
    key = get_settings().jwt_secret_key
    if key:
        if len(key) < 32:
            log.warning("JWT_SECRET_KEY is shorter than 32 characters; use a long random value")
        return key
    log.warning("JWT_SECRET_KEY is not set: using a random key for this run. Set it in backend/.env "
                "for production (and whenever more than one server process runs).")
    return secrets.token_urlsafe(64)


def create_access_token(user_id: int, session_id: int, role: str) -> tuple[str, int]:
    cfg = get_settings()
    issued = datetime.now(timezone.utc)
    ttl = cfg.access_token_expire_minutes * 60
    claims = {"sub": str(user_id), "sid": session_id, "role": role, "type": "access", "iss": cfg.jwt_issuer,
              "iat": issued, "nbf": issued, "exp": issued + timedelta(seconds=ttl), "jti": uuid.uuid4().hex}
    return jwt.encode(claims, _secret(), algorithm=cfg.jwt_algorithm), ttl


def decode_access_token(token: str) -> dict:
    cfg = get_settings()
    try:
        claims = jwt.decode(token, _secret(), algorithms=[cfg.jwt_algorithm], issuer=cfg.jwt_issuer,
                            options={"require": ["exp", "iat", "sub", "sid", "type"]})
    except jwt.ExpiredSignatureError:
        raise TokenError("token_expired", "Your session has expired. Please sign in again.")
    except jwt.InvalidTokenError:
        raise TokenError("invalid_token", "Invalid authentication token")
    if claims.get("type") != "access":
        raise TokenError("invalid_token", "Invalid authentication token")
    return claims


def new_refresh_token() -> tuple[str, str]:
    """A random refresh token and the hash that is stored in its place."""
    token = secrets.token_urlsafe(48)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
