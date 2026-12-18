"""Auth panel: satu admin (registrasi tunggal lewat web), token JWT."""
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext

from . import config, db

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
_bearer = HTTPBearer(auto_error=False)


def hash_password(p: str) -> str:
    return pwd_context.hash(p)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return pwd_context.verify(plain, hashed)
    except Exception:
        return False


def create_token() -> str:
    exp = datetime.now(timezone.utc) + timedelta(minutes=config.ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode({"sub": "admin", "exp": exp}, config.SECRET_KEY,
                      algorithm=config.JWT_ALGORITHM)


def check_token(token: str) -> bool:
    try:
        jwt.decode(token, config.SECRET_KEY, algorithms=[config.JWT_ALGORITHM])
        return True
    except Exception:
        return False


def require_admin(creds: HTTPAuthorizationCredentials = Depends(_bearer)) -> bool:
    if creds is None or not check_token(creds.credentials):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Tidak terautentikasi",
                            headers={"WWW-Authenticate": "Bearer"})
    return True
