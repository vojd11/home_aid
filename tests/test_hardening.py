"""
Tests for the start-up key check, the instruction URL check, token types,
the password minimum and the removed tag stubs.

None of them needs a database or the network.
"""

from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException
from jose import jwt
from pydantic import ValidationError

from app.core.config import EXAMPLE_SECRET_KEY, Settings, settings
from app.core.deps import get_current_active_user, get_current_user
from app.main import app
from app.schemas.auth import LoginRequest, UserCreate
from app.services.auth import AuthService
from app.services.mht_parser import (
    MAX_REDIRECTS,
    TRUSTED_INSTRUCTION_HOSTS,
    MHTParser,
    UntrustedURLError,
    trusted_instruction_url,
)

REGISTRY_URL = (
    "http://www.drlz.com.ua/ibp/lz_www.nsf/id/"
    "8B1973D53B54886842258BE0004A6892/$file/UA178230101_D929.mht"
)

TRUSTED_URLS = [
    REGISTRY_URL,
    "https://www.drlz.com.ua/file.mht",
    "https://drlz.com.ua/file.mht",
    "https://tabletki.ua/file.mht",
    "https://www.tabletki.ua/file.mht",
    "HTTP://WWW.DRLZ.COM.UA/file.mht",
    "http://tabletki.ua:80/file.mht",
]

UNTRUSTED_URLS = [
    "http://tabletki.ua@10.0.0.1/",  # trusted name as the user part
    "http://tabletki.ua:x@10.0.0.1/",
    "http://tabletki.ua.example.org/",  # trusted name as a prefix
    "http://nottabletki.ua/",  # trusted name as a suffix
    "http://example.org/tabletki.ua",  # trusted name in the path
    "http://example.org/?next=tabletki.ua",
    "http://example.org/#@tabletki.ua",
    "http://tabletki.ua./",  # trailing dot
    "http://user:password@tabletki.ua/",  # credentials
    "http://tabletki.ua:8080/",  # another port
    "http://10.0.0.1\\@tabletki.ua/",
    "http://tabletki.ua\\@10.0.0.1/",
    "http://[::1]/",
    "http://localhost/",
    "ftp://tabletki.ua/file.mht",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "//tabletki.ua/file.mht",
    "tabletki.ua/file.mht",
    "http://",
    "http://[",
    "",
]


# --- SECRET_KEY -------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "   ", EXAMPLE_SECRET_KEY, f" {EXAMPLE_SECRET_KEY} "])
def test_settings_refuse_empty_or_example_secret_key(monkeypatch, value):
    """Settings fail to load when SECRET_KEY is blank or the example value."""
    monkeypatch.setenv("SECRET_KEY", value)
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None)


def test_settings_refuse_missing_secret_key(monkeypatch):
    """Settings fail to load when SECRET_KEY is not set at all."""
    monkeypatch.delenv("SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None)


def test_settings_accept_a_real_secret_key(monkeypatch):
    """Settings load with a random key and keep it unchanged."""
    monkeypatch.setenv("SECRET_KEY", "0f" * 32)
    assert Settings(_env_file=None).SECRET_KEY == "0f" * 32


def test_access_tokens_are_short_lived_by_default(monkeypatch):
    """Without ACCESS_TOKEN_EXPIRE_MINUTES an access token lasts 30 minutes."""
    monkeypatch.delenv("ACCESS_TOKEN_EXPIRE_MINUTES", raising=False)
    assert Settings(_env_file=None).ACCESS_TOKEN_EXPIRE_MINUTES == 30


# --- Instruction URL --------------------------------------------------------

@pytest.mark.parametrize("url", TRUSTED_URLS)
def test_trusted_instruction_urls_pass(url):
    """Every URL on the trusted list passes the check and keeps a trusted host."""
    assert trusted_instruction_url(url).host in TRUSTED_INSTRUCTION_HOSTS


@pytest.mark.parametrize("url", UNTRUSTED_URLS)
def test_untrusted_instruction_urls_are_refused(url):
    """Every URL on the untrusted list is refused by the check."""
    with pytest.raises(UntrustedURLError):
        trusted_instruction_url(url)


@pytest_asyncio.fixture
async def client():
    """HTTP client for the app with a signed-in user and no database."""
    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(
        id=1, email="tester@example.com"
    )
    async with httpx.AsyncClient(app=app, base_url="http://test") as http_client:
        yield http_client
    app.dependency_overrides.pop(get_current_active_user, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["parse-instruction", "instruction-preview"])
@pytest.mark.parametrize("url", UNTRUSTED_URLS)
async def test_instruction_endpoints_answer_400_for_untrusted_urls(client, endpoint, url):
    """Both instruction endpoints answer 400 for an untrusted URL."""
    response = await client.get(f"/api/v1/instructions/{endpoint}", params={"url": url})
    assert response.status_code == 400
    assert response.json()["detail"] == "URL must be from a trusted medicine registry domain"


def _parser(handler) -> MHTParser:
    """Make a parser whose requests are answered by `handler` instead of the network."""
    parser = MHTParser()
    parser.transport = httpx.MockTransport(handler)
    return parser


INSTRUCTION_HTML = "<html><head><title>Leaflet</title></head><body><p>Dose</p></body></html>"


@pytest.mark.asyncio
async def test_download_follows_a_redirect_to_a_trusted_host():
    """A redirect from http to https on the registry host is followed and the page is parsed."""
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Redirect http to https, then answer with the instruction page."""
        requested.append(str(request.url))
        if request.url.scheme == "http":
            return httpx.Response(301, headers={"Location": str(request.url.copy_with(scheme="https"))})
        return httpx.Response(200, text=INSTRUCTION_HTML)

    result = await _parser(handler).download_and_parse_mht("http://www.drlz.com.ua/file.mht")

    assert result["success"] is True
    assert result["title"] == "Leaflet"
    assert requested == ["http://www.drlz.com.ua/file.mht", "https://www.drlz.com.ua/file.mht"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "location",
    ["http://10.0.0.1/secret", "http://tabletki.ua@10.0.0.1/", "https://tabletki.ua.example.org/", "ftp://tabletki.ua/file"],
)
async def test_download_does_not_follow_a_redirect_to_another_host(location):
    """A redirect that leaves the trusted hosts fails the download without a second request."""
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Redirect the registry host to `location` and record every request."""
        requested.append(str(request.url))
        if request.url.host == "www.drlz.com.ua":
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, text=INSTRUCTION_HTML)

    result = await _parser(handler).download_and_parse_mht("https://www.drlz.com.ua/file.mht")

    assert result["success"] is False
    assert requested == ["https://www.drlz.com.ua/file.mht"]


@pytest.mark.asyncio
async def test_download_stops_after_too_many_redirects():
    """An endless redirect chain is cut off after MAX_REDIRECTS hops."""
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Always redirect to a new path on the same host."""
        requested.append(str(request.url))
        return httpx.Response(302, headers={"Location": f"/hop{len(requested)}"})

    result = await _parser(handler).download_and_parse_mht("https://www.drlz.com.ua/file.mht")

    assert result["success"] is False
    assert len(requested) == MAX_REDIRECTS + 1


@pytest.mark.asyncio
async def test_download_refuses_an_untrusted_url_without_a_request():
    """An untrusted start URL fails before any request is sent."""
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer with the instruction page."""
        requested.append(str(request.url))
        return httpx.Response(200, text=INSTRUCTION_HTML)

    result = await _parser(handler).download_and_parse_mht("http://tabletki.ua@10.0.0.1/")

    assert result["success"] is False
    assert requested == []


# --- Token types ------------------------------------------------------------

class _FakeDb:
    """Stands in for the session: every user id exists."""

    async def get(self, model, pk):
        """Return a user with the requested id."""
        return SimpleNamespace(id=pk)


def _tokens():
    """Issue an access token and a refresh token for user 7."""
    service = AuthService(_FakeDb())
    return service.create_access_token({"sub": "7"}), service.create_refresh_token({"sub": "7"})


def _claims(token: str) -> dict:
    """Decode a token issued by the app and return its claims."""
    return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])


def _legacy_token() -> str:
    """A valid token as issued before tokens carried a type."""
    claims = _claims(_tokens()[0])
    del claims["type"]
    return jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def test_tokens_carry_their_type():
    """Access tokens are marked "access" and refresh tokens "refresh"."""
    access, refresh = _tokens()
    assert _claims(access)["type"] == "access"
    assert _claims(refresh)["type"] == "refresh"


@pytest.mark.asyncio
async def test_access_token_authenticates_a_request():
    """An access token identifies the user of a request."""
    access, _ = _tokens()
    user = await get_current_user(token=access, db=_FakeDb())
    assert user.id == 7


@pytest.mark.asyncio
async def test_refresh_token_does_not_authenticate_a_request():
    """A refresh token is refused as request credentials (401)."""
    _, refresh = _tokens()
    with pytest.raises(HTTPException) as error:
        await get_current_user(token=refresh, db=_FakeDb())
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_refresh_token_gets_new_tokens():
    """A refresh token is exchanged for a new, correctly typed token pair."""
    _, refresh = _tokens()
    tokens = await AuthService(_FakeDb()).refresh_token(refresh)
    assert _claims(tokens.access_token)["type"] == "access"
    assert _claims(tokens.refresh_token)["type"] == "refresh"
    assert _claims(tokens.access_token)["sub"] == "7"


@pytest.mark.asyncio
async def test_access_token_does_not_get_new_tokens():
    """An access token is refused by the refresh exchange (401)."""
    access, _ = _tokens()
    with pytest.raises(HTTPException) as error:
        await AuthService(_FakeDb()).refresh_token(access)
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_token_without_a_type_is_refused_everywhere():
    """A token issued before the type claim existed is refused for requests and for refresh."""
    legacy = _legacy_token()
    with pytest.raises(HTTPException) as error:
        await get_current_user(token=legacy, db=_FakeDb())
    assert error.value.status_code == 401
    with pytest.raises(HTTPException) as error:
        await AuthService(_FakeDb()).refresh_token(legacy)
    assert error.value.status_code == 401


# --- Password minimum -------------------------------------------------------

def test_sign_up_refuses_a_short_password():
    """Sign-up refuses a password shorter than six characters."""
    with pytest.raises(ValidationError):
        UserCreate(email="new@example.com", password="12345")


def test_sign_up_accepts_a_six_character_password():
    """Sign-up accepts a password of exactly six characters."""
    assert UserCreate(email="new@example.com", password="123456").password == "123456"


def test_sign_in_has_no_length_rule():
    """Sign-in accepts any password length, so older accounts can still sign in."""
    # Accounts created before the minimum existed must still be able to sign in
    assert LoginRequest(email="old@example.com", password="1").password == "1"


# --- Tag stubs --------------------------------------------------------------

def test_tag_stub_routes_are_gone():
    """No route under /tags is registered any more."""
    assert [route.path for route in app.routes if "/tags" in route.path] == []
