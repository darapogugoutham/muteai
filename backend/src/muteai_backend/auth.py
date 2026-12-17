"""Argon2id password accounts and short-lived JWT access tokens."""

import os
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from muteai_backend.database import get_session
from muteai_backend.models import User

router = APIRouter(prefix="/auth", tags=["auth"])
_bearer = HTTPBearer(auto_error=False)
_hasher = PasswordHasher()
_TOKEN_TTL = timedelta(minutes=15)
_ISSUER = "muteai"
_AUDIENCE = "muteai-api"


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = int(_TOKEN_TTL.total_seconds())
    user_id: uuid.UUID


def _secret() -> str:
    secret = os.getenv("MUTEAI_JWT_SECRET", "")
    if len(secret.encode()) < 32:
        raise HTTPException(503, "MUTEAI_JWT_SECRET must be at least 32 bytes")
    return secret


def _token(user: User, secret: str) -> TokenResponse:
    now = datetime.now(timezone.utc)
    encoded = jwt.encode(
        {
            "sub": str(user.id),
            "iat": now,
            "exp": now + _TOKEN_TTL,
            "iss": _ISSUER,
            "aud": _AUDIENCE,
            "jti": str(uuid.uuid4()),
        },
        secret,
        algorithm="HS256",
    )
    return TokenResponse(access_token=encoded, user_id=user.id)


@router.post("/register", response_model=TokenResponse, status_code=201)
def register(
    request: RegisterRequest, db: Session = Depends(get_session)
) -> TokenResponse:
    secret = _secret()
    email = str(request.email).lower()
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise HTTPException(409, "Email is already registered")
    user = User(email=email, password_hash=_hasher.hash(request.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Email is already registered") from exc
    return _token(user, secret)


@router.post("/login", response_model=TokenResponse)
def login(request: LoginRequest, db: Session = Depends(get_session)) -> TokenResponse:
    secret = _secret()
    user = db.scalar(select(User).where(User.email == str(request.email).lower()))
    if user is None or user.password_hash is None:
        raise HTTPException(401, "Invalid email or password")
    try:
        _hasher.verify(user.password_hash, request.password)
    except (VerifyMismatchError, VerificationError, InvalidHashError) as exc:
        raise HTTPException(401, "Invalid email or password") from exc
    return _token(user, secret)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_session),
) -> User:
    if credentials is None:
        raise HTTPException(
            401, "Authentication required", headers={"WWW-Authenticate": "Bearer"}
        )
    try:
        payload = jwt.decode(
            credentials.credentials,
            _secret(),
            algorithms=["HS256"],
            audience=_AUDIENCE,
            issuer=_ISSUER,
            options={"require": ["sub", "exp", "iat", "iss", "aud", "jti"]},
        )
        user_id = uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, ValueError, TypeError) as exc:
        raise HTTPException(
            401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"}
        ) from exc
    user = db.get(User, user_id)
    if user is None or user.password_hash is None:
        raise HTTPException(401, "Invalid or expired token")
    return user
