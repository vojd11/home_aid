from typing import Optional, Tuple
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta
from fastapi import HTTPException, status

from app.models.user import User
from app.schemas.auth import UserCreate, UserResponse, Token
from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Value of the "type" claim. An access token is accepted only where the API
# authenticates a request, a refresh token only by the refresh endpoint.
ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_TYPE = "refresh"

# Claim with the user's token_version at the time the token was issued. Tokens
# from before the claim existed count as version 0, the column's default.
TOKEN_VERSION_CLAIM = "ver"


def token_version_matches(payload: dict, user: User) -> bool:
    """Tell whether a decoded token is from after the user's last sign-out."""
    return payload.get(TOKEN_VERSION_CLAIM, 0) == user.token_version


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db

    def create_access_token(self, data: dict, expires_delta: Optional[timedelta] = None):
        """Sign an access token for the given claims, marked with type "access"."""
        to_encode = data.copy()
        if expires_delta:
            expire = datetime.utcnow() + expires_delta
        else:
            expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        to_encode.update({"exp": expire, "type": ACCESS_TOKEN_TYPE})
        encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
        return encoded_jwt

    def create_refresh_token(self, data: dict):
        """Sign a refresh token for the given claims, marked with type "refresh"."""
        to_encode = data.copy()
        expire = datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
        to_encode.update({"exp": expire, "type": REFRESH_TOKEN_TYPE})
        encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
        return encoded_jwt

    def verify_password(self, plain_password: str, hashed_password: str) -> bool:
        return pwd_context.verify(plain_password, hashed_password)

    def get_password_hash(self, password: str) -> str:
        return pwd_context.hash(password)

    async def get_user_by_email(self, email: str) -> Optional[User]:
        result = await self.db.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    async def authenticate_user(self, email: str, password: str) -> Optional[User]:
        user = await self.get_user_by_email(email)
        if not user:
            return None
        if not self.verify_password(password, user.password_hash):
            return None
        return user

    async def register(self, user_data: UserCreate) -> UserResponse:
        # Check if user already exists
        existing_user = await self.get_user_by_email(user_data.email)
        if existing_user:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered"
            )

        # Create new user
        hashed_password = self.get_password_hash(user_data.password)
        db_user = User(
            email=user_data.email,
            password_hash=hashed_password,
            locale=user_data.locale
        )
        self.db.add(db_user)
        await self.db.commit()
        await self.db.refresh(db_user)

        return UserResponse.from_orm(db_user)

    async def login(self, email: str, password: str) -> Token:
        user = await self.authenticate_user(email, password)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        tokens = self._issue_tokens(user)

        # Update last login
        user.last_login = datetime.utcnow()
        await self.db.commit()

        return tokens

    def _issue_tokens(self, user: User) -> Token:
        """Sign an access and refresh token pair that ends when the user signs out."""
        claims = {"sub": str(user.id), TOKEN_VERSION_CLAIM: user.token_version}
        return Token(
            access_token=self.create_access_token(claims),
            refresh_token=self.create_refresh_token(claims),
            token_type="bearer"
        )

    def _read_refresh_token(self, refresh_token: str) -> Tuple[int, dict]:
        """
        Check the signature, expiry and type of a refresh token.

        Returns the user id and all claims. Raises ValueError for a token that
        is expired, malformed or not a refresh token.
        """
        try:
            payload = jwt.decode(refresh_token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
            # An access token must not be usable to get new tokens
            if payload.get("type") != REFRESH_TOKEN_TYPE:
                raise ValueError("Not a refresh token")
            return int(payload.get("sub")), payload
        except (JWTError, TypeError) as exc:
            raise ValueError("Invalid refresh token") from exc

    async def refresh_token(self, refresh_token: str) -> Token:
        """
        Exchange a refresh token for a new access and refresh token pair.

        Raises 401 when the token is expired, malformed or not a refresh token,
        when its user has signed out since it was issued, or when the user no
        longer exists.
        """
        invalid_token = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
            headers={"WWW-Authenticate": "Bearer"},
        )
        try:
            user_id, payload = self._read_refresh_token(refresh_token)
        except ValueError:
            raise invalid_token

        user = await self.db.get(User, user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if not token_version_matches(payload, user):
            raise invalid_token

        return self._issue_tokens(user)

    async def logout(self, refresh_token: str) -> None:
        """
        End every token of the refresh token's user, on all devices.

        Does nothing for a token that is no longer valid. In particular, a
        token from before an earlier sign-out cannot end the sessions started
        after it.
        """
        try:
            user_id, payload = self._read_refresh_token(refresh_token)
        except ValueError:
            return

        # One statement, so two sign-outs at the same moment cannot undo each other
        await self.db.execute(
            update(User)
            .where(
                User.id == user_id,
                User.token_version == payload.get(TOKEN_VERSION_CLAIM, 0),
            )
            .values(token_version=User.token_version + 1)
        )
        await self.db.commit()
