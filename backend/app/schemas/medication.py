import logging
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    HttpUrl,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    conint,
    constr,
)
from typing import Annotated, Any, Callable, Optional, List
from datetime import datetime

from app.services.mht_parser import UntrustedURLError, trusted_instruction_url

logger = logging.getLogger(__name__)

_http_url = TypeAdapter(HttpUrl)


def http_link(value: Any) -> str:
    """
    Return an http(s) URL in its normalised form.

    The normalised form always starts with "http://" or "https://". The text
    of a URL that parses as one need not ("https:example.org", leading
    spaces), so the normalised form is what gets stored and sent to browsers.

    Raises:
        ValueError: for anything that is not an http(s) URL
    """
    try:
        return str(_http_url.validate_python(value))
    except ValidationError as exc:
        raise ValueError("must be an http or https URL") from exc


def instruction_link(value: Any) -> str:
    """
    Return the normalised form of an http(s) URL that instruction files may
    be downloaded from (see trusted_instruction_url).

    Raises:
        ValueError: for any other value
    """
    link = http_link(value)
    try:
        trusted_instruction_url(link)
    except UntrustedURLError as exc:
        raise ValueError("must be a link to the medicine registry") from exc
    return link


def _or_null(check: Callable[[Any], str]) -> Callable[[Any, ValidationInfo], Optional[str]]:
    """Make a validator that answers null where the check refuses a stored value."""

    def validate(value: Any, info: ValidationInfo) -> Optional[str]:
        """Return the checked link, or None with a logged warning when the stored value fails the check."""
        if value is None:
            return None
        try:
            return check(value)
        except ValueError:
            logger.warning(
                "Medication %s: the stored %s is not a valid link, answering null",
                info.data.get("id"),
                info.field_name,
            )
            return None

    return validate


# In requests: refused unless valid, kept in the normalised form
HttpLink = Annotated[str, AfterValidator(http_link)]
InstructionLink = Annotated[str, AfterValidator(instruction_link)]

# In answers: the same checks, but a stored value that fails becomes null
# instead of failing the whole answer. The stored value is not changed.
StoredHttpLink = Annotated[Optional[str], BeforeValidator(_or_null(http_link))]
StoredInstructionLink = Annotated[Optional[str], BeforeValidator(_or_null(instruction_link))]


class MedicationBase(BaseModel):
    name: constr(min_length=1)
    quantity: conint(ge=0) = 0
    description: Optional[str] = None
    notes: Optional[str] = None
    barcode: Optional[str] = None


class MedicationCreate(MedicationBase):
    tags: Optional[List[str]] = []
    drlz_link: Optional[HttpLink] = None
    drlz_instruction_link: Optional[InstructionLink] = None
    tabletki_link: Optional[HttpLink] = None


class MedicationUpdate(BaseModel):
    name: Optional[constr(min_length=1)] = None
    quantity: Optional[conint(ge=0)] = None
    description: Optional[str] = None
    notes: Optional[str] = None
    barcode: Optional[str] = None
    tags: Optional[List[str]] = None


class MedicationResponse(MedicationBase):
    id: int
    household_id: int
    name_norm: str
    description: Optional[str] = None
    drlz_link: StoredHttpLink = None
    drlz_instruction_link: StoredInstructionLink = None
    tabletki_link: StoredHttpLink = None
    tags: List[str] = []
    created_by: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class MedicationList(BaseModel):
    medications: List[MedicationResponse]
    total: int
    next_cursor: Optional[int] = None
    has_more: bool = False


class MedicationDecrement(BaseModel):
    amount: conint(ge=1) = 1


class MedicationLookupResponse(BaseModel):
    """Result of looking up a medication by scanned barcode within a household."""
    found: bool
    barcode: str
    medication: Optional[MedicationResponse] = None


class TagBase(BaseModel):
    name: constr(min_length=1)


class TagCreate(TagBase):
    pass


class TagResponse(TagBase):
    id: int
    household_id: int
    name_norm: str

    class Config:
        from_attributes = True
