"""Authentication: scrypt password hashing + HMAC-signed session cookies.

Stdlib-only (hashlib.scrypt, hmac). Auth is optional: endpoints work for
anonymous visitors (records tagged with user_id NULL); signing in scopes
media, renders, and projects to the account.

Set SECRET_KEY in production — without it a random key is generated at boot
and sessions do not survive restarts.
"""
import hashlib
import hmac
import os
import secrets
import time
from typing import Optional

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import UserRecord, get_db

SESSION_COOKIE = "bs_session"
SESSION_DAYS = 30

_SECRET = os.getenv("SECRET_KEY")
if not _SECRET:
    _SECRET = secrets.token_hex(32)
    print("WARNING: SECRET_KEY not set; sessions will not survive restarts.")

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt,
                            n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                                n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _sign(payload: str) -> str:
    return hmac.new(_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def create_session_token(user_id: str) -> str:
    expires = int(time.time()) + SESSION_DAYS * 86400
    payload = f"{user_id}.{expires}"
    return f"{payload}.{_sign(payload)}"


def verify_session_token(token: str) -> Optional[str]:
    try:
        user_id, expires, signature = token.rsplit(".", 2)
        payload = f"{user_id}.{expires}"
        if not hmac.compare_digest(signature, _sign(payload)):
            return None
        if int(expires) < time.time():
            return None
        return user_id
    except (ValueError, AttributeError):
        return None


def get_current_user(request: Request,
                     db: Session = Depends(get_db)) -> Optional[UserRecord]:
    """Optional-auth dependency: the signed-in user, or None for anonymous."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    user_id = verify_session_token(token)
    if not user_id:
        return None
    return db.query(UserRecord).filter(UserRecord.id == user_id).first()


def require_user(user: Optional[UserRecord] = Depends(get_current_user)) -> UserRecord:
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in required.")
    return user
