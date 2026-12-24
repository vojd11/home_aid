"""
Tests for signing out: it ends every token of the user, and no one else's.

These run against a real PostgreSQL database given by TEST_DATABASE_URL
(e.g. postgresql://postgres@localhost:5432/home_aid_test). The schema in that
database is dropped and recreated, so never point it at a database with data.
"""

import os

import httpx
import pytest
import pytest_asyncio
from jose import jwt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db import init_db as init_db_module
from app.db.database import get_db
from app.main import app
from app.models import Base

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set"),
]

ANNA = {"email": "anna@example.com", "password": "secret-anna"}
BOHDAN = {"email": "bohdan@example.com", "password": "secret-bohdan"}


@pytest_asyncio.fixture
async def engine(monkeypatch):
    """An empty test database; the start-up code works on it too."""
    test_engine = create_async_engine(
        TEST_DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://")
    )
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    monkeypatch.setattr(init_db_module, "engine", test_engine)
    yield test_engine
    await test_engine.dispose()


@pytest_asyncio.fixture
async def client(engine):
    """HTTP client for the app, with Anna and Bohdan signed up."""
    await init_db_module.init_db()
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def test_db():
        """Give each request its own session on the test database."""
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = test_db
    async with httpx.AsyncClient(app=app, base_url="http://test/api/v1/auth") as http_client:
        for user in (ANNA, BOHDAN):
            assert (await http_client.post("/register", json=user)).status_code == 200
        yield http_client
    app.dependency_overrides.pop(get_db, None)


async def _sign_in(client, user) -> dict:
    """Sign in and return the token pair."""
    response = await client.post("/login", json=user)
    assert response.status_code == 200
    return response.json()


async def _sign_out(client, tokens) -> int:
    """Sign out with a token pair and return the status code."""
    return (await client.post("/logout", json={"refresh_token": tokens["refresh_token"]})).status_code


async def _statuses(client, tokens) -> tuple[int, int]:
    """Status codes for using the access token and for exchanging the refresh token."""
    me = await client.get("/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    refresh = await client.post("/refresh", json={"refresh_token": tokens["refresh_token"]})
    return me.status_code, refresh.status_code


async def test_sign_out_ends_the_tokens_of_every_device(client):
    """After signing out on one device, no token issued before works, exchanged ones included."""
    phone, laptop = await _sign_in(client, ANNA), await _sign_in(client, ANNA)
    exchanged = (await client.post("/refresh", json={"refresh_token": phone["refresh_token"]})).json()
    for tokens in (phone, laptop, exchanged):
        assert await _statuses(client, tokens) == (200, 200)

    assert await _sign_out(client, phone) == 204

    for tokens in (phone, laptop, exchanged):
        assert await _statuses(client, tokens) == (401, 401)


async def test_sign_out_leaves_other_users_and_later_sessions_alone(client):
    """Bohdan stays signed in, and Anna can sign in again."""
    anna, bohdan = await _sign_in(client, ANNA), await _sign_in(client, BOHDAN)

    assert await _sign_out(client, anna) == 204

    assert await _statuses(client, bohdan) == (200, 200)
    assert await _statuses(client, await _sign_in(client, ANNA)) == (200, 200)


async def test_an_ended_token_cannot_sign_the_user_out_again(client):
    """Whoever holds an old token cannot use it to end the user's new session."""
    old = await _sign_in(client, ANNA)
    await _sign_out(client, old)
    new = await _sign_in(client, ANNA)

    assert await _sign_out(client, old) == 204

    assert await _statuses(client, new) == (200, 200)


async def test_tokens_from_before_the_version_claim_work_until_sign_out(client):
    """An update signs nobody out, and signing out ends the older tokens as well."""
    older = {}
    for name, token in (await _sign_in(client, ANNA)).items():
        if name != "token_type":
            claims = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
            del claims["ver"]
            older[name] = jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    assert await _statuses(client, older) == (200, 200)

    assert await _sign_out(client, older) == 204

    assert await _statuses(client, older) == (401, 401)


async def test_sign_out_with_an_invalid_token_changes_nothing(client):
    """Garbage and access tokens are answered 204 and end no session."""
    anna = await _sign_in(client, ANNA)

    for token in ("garbage", "", anna["access_token"]):
        assert await _sign_out(client, {"refresh_token": token}) == 204

    assert await _statuses(client, anna) == (200, 200)


async def test_startup_adds_the_version_to_an_existing_database(engine):
    """A database from before the column gets it on start-up, with 0 for existing users."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("ALTER TABLE users DROP COLUMN token_version"))
        await conn.execute(text(
            "INSERT INTO users (id, email, password_hash) VALUES (1, 'old@example.com', 'x')"
        ))

    await init_db_module.init_db()
    # Running again must be a no-op
    await init_db_module.init_db()

    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT id, token_version FROM users"))
        assert rows.all() == [(1, 0)]
