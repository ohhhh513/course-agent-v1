"""
JWT 鉴权中间件与依赖
"""
from datetime import datetime, timedelta, timezone
from typing import Optional
import uuid
from fastapi import Depends, HTTPException, status, Request, Response
from jose import JWTError, jwt
from passlib.context import CryptContext
from ..config import settings
from ..database import get_db
from sqlalchemy.orm import Session
from ..models.user import User
from ..services.auth_sessions import password_version, token_user

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
RESOURCE_SESSION_COOKIE = "ca_resource_session"


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_jwt(user_id: str, role: str, password_hash: str | None = None) -> str:
    # Explicit hashes avoid a second query on login. Offline tools may read their own
    # configured database; synthetic tests pass their fixture hash explicitly.
    if password_hash is None:
        from ..database import SessionLocal
        with SessionLocal() as db:
            row = db.query(User).filter(User.user_id == user_id).first()
            if row is None:
                raise ValueError("不能为不存在的账号签发令牌")
            password_hash = row.password
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.JWT_EXPIRE_MINUTES)
    payload = {"sub": user_id, "role": role, "exp": expire,
               "jti": uuid.uuid4().hex, "pv": password_version(user_id, password_hash)}
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_jwt(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except JWTError:
        return None


def _extract_token(request: Request) -> Optional[str]:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:]
    return None


def set_resource_session(response: Response, request: Request, token: str) -> None:
    """Native media elements use a same-origin HttpOnly cookie; APIs still require Bearer."""
    payload = decode_jwt(token)
    if not payload or payload.get("exp") is None:
        return
    remaining = max(0, int(payload["exp"]) - int(datetime.now(timezone.utc).timestamp()))
    response.set_cookie(RESOURCE_SESSION_COOKIE, token, max_age=remaining, path="/",
                        httponly=True, secure=request.url.scheme == "https", samesite="lax")


async def get_resource_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Cookie authentication is intentionally restricted to read-only file routes."""
    token = _extract_token(request) or request.cookies.get(RESOURCE_SESSION_COOKIE)
    payload = decode_jwt(token) if token else None
    user = token_user(db, payload)
    if user is None:
        raise HTTPException(401, "请先登录后读取课程文件")
    return user


async def get_current_user_with_resource_session(
    request: Request, response: Response, db: Session = Depends(get_db),
) -> User:
    user = await get_current_user(request, db)
    set_resource_session(response, request, _extract_token(request))
    return user


async def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """FastAPI 依赖：从 JWT 解析当前登录用户"""
    token = _extract_token(request)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录或 token 缺失")
    payload = decode_jwt(token)
    user = token_user(db, payload)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已失效，请重新登录")
    return user


async def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> Optional[User]:
    """可选鉴权（请求有 token 就解析，没有不报错）"""
    token = _extract_token(request)
    if not token:
        return None
    payload = decode_jwt(token)
    return token_user(db, payload)
