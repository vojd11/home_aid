"""
Tests for reading instruction files: no character of the text is lost, and
parsing does not hold up other requests.

None of them needs a database or the network.
"""

import asyncio
import base64
import quopri
import threading

import httpx
import pytest

from app.services.mht_parser import MHTParser

pytestmark = pytest.mark.asyncio

URL = "https://www.drlz.com.ua/file.mht"

# Enough Cyrillic text for the encoding to be detected
TEXT = "Доза 5 µg ± 1, зберігати при 25 °C. Показання для застосування лікарського засобу"
HTML = f"<html><head><title>Інструкція</title></head><body><p>{TEXT}</p></body></html>"


def _mht(charset: str, transfer_encoding: str, payload: bytes) -> bytes:
    """Build an MHT file with one HTML part."""
    return (
        'MIME-Version: 1.0\nContent-Type: multipart/related; boundary="part"\n\n'
        f'--part\nContent-Type: text/html; charset="{charset}"\n'
        f"Content-Transfer-Encoding: {transfer_encoding}\n\n"
    ).encode() + payload + b"\n--part--\n"


def _parser(content: bytes) -> MHTParser:
    """Make a parser that gets `content` instead of downloading a file."""
    parser = MHTParser()
    parser.transport = httpx.MockTransport(lambda request: httpx.Response(200, content=content))
    return parser


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_mht("utf-8", "8bit", HTML.encode()), id="8bit-utf-8"),
        pytest.param(_mht("windows-1251", "8bit", HTML.encode("cp1251")), id="8bit-windows-1251"),
        pytest.param(_mht("utf-8", "quoted-printable", quopri.encodestring(HTML.encode())), id="quoted-printable"),
        pytest.param(_mht("utf-8", "base64", base64.encodebytes(HTML.encode())), id="base64"),
        pytest.param(HTML.encode(), id="bare-html"),
    ],
)
async def test_no_character_of_the_instruction_is_lost(content):
    """The dose and the units come out as written, whatever the file's encoding."""
    result = await _parser(content).download_and_parse_mht(URL)

    assert result["success"] is True
    assert result["title"] == "Інструкція"
    assert TEXT in result["html_content"]
    assert "5 µg ± 1" in result["text_content"]


async def test_parsing_does_not_block_other_requests():
    """The event loop keeps running while a file is parsed."""
    loop_is_running = threading.Event()
    parser = _parser(b"")

    def parse(content):
        """Stand in for a slow parse: wait until the event loop gets to run."""
        assert loop_is_running.wait(timeout=5), "the event loop is blocked"
        return {"title": "Parsed"}

    parser._parse_file = parse
    download = asyncio.create_task(parser.download_and_parse_mht(URL))
    asyncio.get_running_loop().call_later(0.1, loop_is_running.set)

    assert (await download).get("title") == "Parsed"
