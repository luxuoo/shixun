from datetime import datetime, timedelta, timezone
from typing import Optional
import bcrypt
from jose import JWTError, jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.core.config import settings
from app.core.database import get_db

security = HTTPBearer()


def _pw_bytes(password: str) -> bytes:
    # bcrypt 只取前 72 字节；旧 passlib/bcrypt 同样截断，保持一致才能校验旧哈希
    return password.encode("utf-8")[:72]


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(_pw_bytes(plain_password), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def get_password_hash(password: str) -> str:
    return bcrypt.hashpw(_pw_bytes(password), bcrypt.gensalt(rounds=12)).decode("utf-8")


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db)
):
    from app.models.user import User

    token = credentials.credentials
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无法验证凭据",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise credentials_exception
    return user


async def require_class_access(
    class_id: int,
    current_user,
    db: AsyncSession,
):
    from app.models.user import Class

    if current_user.role == "admin":
        return
    class_obj = await db.get(Class, class_id)
    if not class_obj:
        raise HTTPException(status_code=404, detail="班级不存在")
    if current_user.role != "teacher" or class_obj.teacher_id != current_user.id:
        raise HTTPException(status_code=403, detail="无权访问该班级")


async def require_student_access(
    student_id: int,
    current_user,
    db: AsyncSession,
):
    from app.models.user import User

    if current_user.role == "admin":
        return
    if current_user.role == "student":
        if current_user.id != student_id:
            raise HTTPException(status_code=403, detail="只能访问自己的数据")
        return
    if current_user.role == "teacher":
        student = await db.get(User, student_id)
        if not student or student.role != "student":
            raise HTTPException(status_code=404, detail="学生不存在")
        if student.class_id is None:
            raise HTTPException(status_code=403, detail="该学生尚未分配班级")
        await require_class_access(student.class_id, current_user, db)
        return
    raise HTTPException(status_code=403, detail="权限不足")


async def get_current_teacher(current_user=Depends(get_current_user)):
    if current_user.role not in ["teacher", "admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足"
        )
    return current_user


async def get_current_admin(current_user=Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要管理员权限"
        )
    return current_user
