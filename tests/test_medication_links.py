"""
Tests for the medication link fields: what a create request may put into
them, and what a stored value that is not a link does to the answers.

None of them needs a database or the network.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError

from app.core.deps import get_current_active_user
from app.db.database import get_db
from app.main import app
from app.schemas.medication import MedicationCreate, MedicationResponse, MedicationUpdate
from app.services.household import HouseholdService
from app.services.medication import MedicationService, tabletki_search_link

LINK_FIELDS = ["drlz_link", "drlz_instruction_link", "tabletki_link"]

REGISTRY_URL = (
    "http://www.drlz.com.ua/ibp/lz_www.nsf/id/"
    "8B1973D53B54886842258BE0004A6892/$file/UA178230101_D929.mht"
)
REGISTRY_PAGE_URL = "https://www.drlz.com.ua/ibp/ddsite.nsf/all/shlist"
TABLETKI_URL = (
    "https://tabletki.ua/uk/search/"
    "%D0%9F%D0%B0%D1%80%D0%B0%D1%86%D0%B5%D1%82%D0%B0%D0%BC%D0%BE%D0%BB%20500"
)

NOT_LINKS = [
    "javascript:alert(1)",
    "JaVaScRiPt:alert(1)",
    " javascript:alert(1)",
    "java\nscript:alert(1)",
    "\x01javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)",
    "file:///etc/passwd",
    "ftp://tabletki.ua/file.mht",
    "//tabletki.ua/file.mht",
    "tabletki.ua/file.mht",
    "/uk/search/x",
    "http://",
    "",
    "   ",
    "https://tabletki.ua/" + "a" * 2100,  # longer than a URL may be
]

NOT_REGISTRY_URLS = [
    "https://example.org/file.mht",
    "http://tabletki.ua.example.org/file.mht",
    "http://tabletki.ua@10.0.0.1/file.mht",
    "http://user:password@tabletki.ua/file.mht",
    "http://tabletki.ua:8080/file.mht",
    "http://localhost/file.mht",
    "http://10.0.0.1/file.mht",
]

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


# --- Create -----------------------------------------------------------------

@pytest.mark.parametrize("field", LINK_FIELDS)
@pytest.mark.parametrize("value", NOT_LINKS + [123, ["https://tabletki.ua/"]])
def test_create_refuses_a_value_that_is_not_an_http_link(field, value):
    """Create refuses a non-http(s) value in any link field and names that field."""
    with pytest.raises(ValidationError) as error:
        MedicationCreate(name="Paracetamol", **{field: value})
    assert [issue["loc"] for issue in error.value.errors()] == [(field,)]


def test_create_accepts_registry_and_tabletki_links():
    """Create accepts registry and tabletki.ua links and keeps them unchanged."""
    medication = MedicationCreate(
        name="Paracetamol",
        drlz_link=REGISTRY_PAGE_URL,
        drlz_instruction_link=REGISTRY_URL,
        tabletki_link=TABLETKI_URL,
    )
    assert medication.drlz_link == REGISTRY_PAGE_URL
    assert medication.drlz_instruction_link == REGISTRY_URL
    assert medication.tabletki_link == TABLETKI_URL


def test_create_needs_no_links():
    """Create works without links; all three fields stay None."""
    medication = MedicationCreate(name="Paracetamol", drlz_link=None)
    assert [getattr(medication, field) for field in LINK_FIELDS] == [None, None, None]


@pytest.mark.parametrize("field", LINK_FIELDS)
@pytest.mark.parametrize(
    "sent, kept",
    [
        (" https://tabletki.ua/a\n", "https://tabletki.ua/a"),
        ("HTTPS://Tabletki.UA/a b", "https://tabletki.ua/a%20b"),
        ("https:tabletki.ua", "https://tabletki.ua/"),
        ("https:\\\\tabletki.ua\\a", "https://tabletki.ua/a"),
    ],
)
def test_create_keeps_the_link_in_its_normalised_form(field, sent, kept):
    """Create stores the normalised URL, whatever form the request used."""
    # What is stored must start with the scheme, whatever the request looked like
    assert getattr(MedicationCreate(name="Paracetamol", **{field: sent}), field) == kept


@pytest.mark.parametrize("url", NOT_REGISTRY_URLS)
def test_create_refuses_an_instruction_link_outside_the_registry(url):
    """Create refuses an instruction link whose host is not a registry host."""
    with pytest.raises(ValidationError) as error:
        MedicationCreate(name="Paracetamol", drlz_instruction_link=url)
    assert [issue["loc"] for issue in error.value.errors()] == [("drlz_instruction_link",)]


def test_the_other_links_may_point_to_any_http_host():
    """The page link and the search link may point to any http(s) host."""
    medication = MedicationCreate(
        name="Paracetamol",
        drlz_link="https://example.org/page",
        tabletki_link="http://example.org/search",
    )
    assert medication.drlz_link == "https://example.org/page"
    assert medication.tabletki_link == "http://example.org/search"


# --- Update -----------------------------------------------------------------

def test_update_does_not_take_links():
    """An update ignores the link fields; only the other fields are applied."""
    update = MedicationUpdate(
        notes="after meals", **{field: "javascript:alert(1)" for field in LINK_FIELDS}
    )
    assert update.model_dump(exclude_unset=True) == {"notes": "after meals"}


# --- Generated tabletki.ua link ---------------------------------------------

def test_generated_search_link():
    """The generated search link is the tabletki.ua search URL for the name."""
    assert tabletki_search_link("Парацетамол 500") == TABLETKI_URL


@pytest.mark.parametrize("name", ["javascript:alert(1)", "//example.org", "../../x", "a b/c?d#e"])
def test_generated_search_link_stays_on_tabletki(name):
    """A name that looks like a URL or a path cannot move the link off tabletki.ua."""
    assert tabletki_search_link(name).startswith("https://tabletki.ua/")


def test_no_search_link_for_a_name_too_long_for_a_url():
    """A name too long for a URL gets no search link."""
    assert tabletki_search_link("Я" * 400) is None


# --- Answers ----------------------------------------------------------------

def _response(**links) -> MedicationResponse:
    """Build a medication answer with the given link values."""
    return MedicationResponse(
        id=7,
        household_id=1,
        name="Paracetamol",
        name_norm="PARACETAMOL",
        quantity=3,
        created_by=1,
        created_at=NOW,
        updated_at=NOW,
        **links,
    )


@pytest.mark.parametrize("field", LINK_FIELDS)
@pytest.mark.parametrize("value", NOT_LINKS)
def test_answer_has_null_for_a_stored_value_that_is_not_a_link(field, value):
    """A stored non-link is answered as null; the rest of the answer is intact."""
    response = _response(**{field: value})
    assert getattr(response, field) is None
    assert (response.id, response.name, response.quantity) == (7, "Paracetamol", 3)


@pytest.mark.parametrize("url", NOT_REGISTRY_URLS)
def test_answer_has_null_for_a_stored_instruction_link_outside_the_registry(url):
    """A stored instruction link outside the registry is answered as null."""
    assert _response(drlz_instruction_link=url).drlz_instruction_link is None


def test_answer_keeps_valid_links():
    """Valid stored links are answered unchanged."""
    response = _response(
        drlz_link=REGISTRY_PAGE_URL,
        drlz_instruction_link=REGISTRY_URL,
        tabletki_link=TABLETKI_URL,
    )
    assert response.model_dump(mode="json", include=set(LINK_FIELDS)) == {
        "drlz_link": REGISTRY_PAGE_URL,
        "drlz_instruction_link": REGISTRY_URL,
        "tabletki_link": TABLETKI_URL,
    }


class _Result:
    def __init__(self, value):
        """Hold the value the query should return."""
        self._value = value

    def scalars(self):
        """Return self, as a SQLAlchemy result does before `.all()`."""
        return self

    def all(self):
        """Return the held rows."""
        return self._value

    def scalar(self):
        """Return the held single value."""
        return self._value


class _ListDb:
    """
    Stands in for the session. Answers the queries of
    get_household_medications in the order it sends them: the page of
    medications, the tags of each of them, the total.
    """

    def __init__(self, medications):
        """Queue the answers in the order the service asks for them."""
        self._answers = [medications, *([] for _ in medications), len(medications)]

    async def execute(self, query):
        """Answer the next query with the next queued value."""
        return _Result(self._answers.pop(0))


def _row(medication_id: int, **links) -> SimpleNamespace:
    """Build a stored medication row with the given link values."""
    row = SimpleNamespace(
        id=medication_id,
        household_id=1,
        name_raw=f"Medication {medication_id}",
        name_norm=f"MEDICATION {medication_id}",
        barcode=None,
        quantity=1,
        description=None,
        notes=None,
        drlz_link=None,
        drlz_instruction_link=None,
        tabletki_link=None,
        created_by=1,
        created_at=NOW,
        updated_at=NOW,
    )
    vars(row).update(links)
    return row


@pytest.mark.asyncio
async def test_list_survives_a_stored_value_that_is_not_a_link():
    """Listing answers null for a bad stored link and leaves the stored value unchanged."""
    rows = [
        _row(1, drlz_link="javascript:alert(1)", tabletki_link=TABLETKI_URL),
        _row(2, drlz_instruction_link=REGISTRY_URL),
    ]

    result = await MedicationService(_ListDb(rows)).get_household_medications(household_id=1)

    assert result.total == 2
    first, second = result.medications
    assert (first.id, first.drlz_link, first.tabletki_link) == (1, None, TABLETKI_URL)
    assert (second.id, second.drlz_instruction_link) == (2, REGISTRY_URL)
    # The stored value is left as it is
    assert rows[0].drlz_link == "javascript:alert(1)"


# --- Create endpoint --------------------------------------------------------

@pytest_asyncio.fixture
async def client(monkeypatch):
    """A signed-in editor; `client.created` lists what reached the service."""
    created = []

    async def allow(self, *args, **kwargs):
        """Grant household access to every request."""
        return True

    async def create(self, household_id, medication_data, created_by):
        """Record what reached the service and return a canned answer."""
        created.append(medication_data)
        return _response()

    monkeypatch.setattr(HouseholdService, "check_user_access", allow)
    monkeypatch.setattr(MedicationService, "create_medication", create)
    app.dependency_overrides[get_current_active_user] = lambda: SimpleNamespace(
        id=1, email="tester@example.com"
    )
    app.dependency_overrides[get_db] = lambda: None
    async with httpx.AsyncClient(app=app, base_url="http://test") as http_client:
        http_client.created = created
        yield http_client
    app.dependency_overrides.pop(get_current_active_user, None)
    app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", LINK_FIELDS)
async def test_create_endpoint_answers_422_before_anything_is_stored(client, field):
    """The endpoint answers 422 for a bad link, names the field and stores nothing."""
    response = await client.post(
        "/api/v1/households/1/medications",
        json={"name": "Paracetamol", field: "javascript:alert(1)"},
    )
    assert response.status_code == 422
    assert [issue["loc"] for issue in response.json()["detail"]] == [["body", field]]
    assert client.created == []


@pytest.mark.asyncio
async def test_create_endpoint_passes_valid_links_on(client):
    """The endpoint passes valid links through to the service."""
    response = await client.post(
        "/api/v1/households/1/medications",
        json={
            "name": "Paracetamol",
            "drlz_instruction_link": REGISTRY_URL,
            "tabletki_link": TABLETKI_URL,
        },
    )
    assert response.status_code == 200
    (medication,) = client.created
    assert medication.drlz_instruction_link == REGISTRY_URL
    assert medication.tabletki_link == TABLETKI_URL
