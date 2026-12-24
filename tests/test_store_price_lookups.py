"""
Tests for the store price service: what is cached, which threads the scrapers
use, and that a scraper stops at its deadline.

None of them needs a database or the network.
"""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests

from app.schemas.store_prices import StorePrice
from app.services import store_prices
from app.services.store_prices import StorePriceService, _load_scraper

STORES = ["apteka911", "anc", "tabletki", "apteka"]


@pytest.fixture(autouse=True)
def empty_cache():
    """Start and end every test with an empty price cache."""
    store_prices._price_cache.clear()
    yield
    store_prices._price_cache.clear()


# --- Cache ------------------------------------------------------------------

class _FakeStores(StorePriceService):
    """The service with canned store answers; `asked` lists the stores asked."""

    def __init__(self, **statuses):
        """Set the status each store answers with."""
        super().__init__()
        self.statuses = statuses
        self.asked = []
        for store in STORES:
            setattr(self, f"get_{store}_price", self._answer(store))

    def _answer(self, store):
        """Make the lookup of one store."""
        async def lookup(medication_name):
            """Record the call and answer with the status set for the store."""
            self.asked.append(store)
            status = self.statuses[store]
            return StorePrice(store_name=store, price=10.0 if status == "success" else None, status=status)
        return lookup

    async def prices(self, name="Aspirin"):
        """Ask for all prices; return the stores asked and the answer."""
        self.asked = []
        answer = await self.get_all_store_prices(1, name)
        return self.asked, answer


@pytest.mark.asyncio
async def test_only_stores_without_a_price_are_asked_again():
    """Prices are cached; an error or a missing price is not."""
    service = _FakeStores(apteka911="success", anc="error", tabletki="not_found", apteka="success")
    assert (await service.prices())[0] == STORES

    service.statuses.update(anc="success", tabletki="success")
    asked, answer = await service.prices(" ASPIRIN ")

    assert asked == ["anc", "tabletki"]
    assert [store.store_name for store in answer.stores] == STORES
    assert [store.status for store in answer.stores] == ["success"] * 4
    assert (await service.prices())[0] == []


@pytest.mark.asyncio
async def test_the_answer_carries_the_time_of_its_oldest_price():
    """A store fetched later does not make the cached prices look newer."""
    service = _FakeStores(apteka911="success", anc="error", tabletki="success", apteka="success")
    _, first = await service.prices()
    await asyncio.sleep(0.01)
    _, second = await service.prices()
    assert second.last_updated == first.last_updated


@pytest.mark.asyncio
async def test_expired_prices_are_fetched_again(monkeypatch):
    """A price is not used after its time is up."""
    monkeypatch.setattr(store_prices, "CACHE_TTL_SECONDS", -1)
    service = _FakeStores(**{store: "success" for store in STORES})
    await service.prices()
    assert (await service.prices())[0] == STORES


# --- Threads ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_slow_stores_hold_up_neither_other_threads_nor_the_queue(monkeypatch):
    """
    With every scraper thread busy, asyncio's own pool still works, and a
    lookup that got no thread in time is answered as an error and never runs.
    """
    pool = ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(store_prices, "_scraper_pool", pool)
    monkeypatch.setattr(store_prices, "STORE_TIMEOUT_SECONDS", 0.2)
    release = threading.Event()
    started = []

    def fetch(name, deadline):
        """Block until released, as a slow site would."""
        started.append(name)
        release.wait(10)
        return StorePrice(store_name="x", status="success")

    try:
        service = StorePriceService()
        lookups = asyncio.gather(service._run("A", fetch, "running"), service._run("B", fetch, "queued"))
        await asyncio.sleep(0.05)
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), timeout=5) == "free"
        assert [price.status for price in await lookups] == ["error", "error"]
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert started == ["running"]


# --- Deadline ---------------------------------------------------------------

class _Clock:
    """A clock that moves only when a request or a pause takes time."""

    def __init__(self):
        """Start at zero."""
        self.now = 0.0

    def monotonic(self):
        """Return the current time."""
        return self.now

    def sleep(self, seconds):
        """Let the time pass."""
        self.now += seconds


def _use_clock(monkeypatch, module):
    """Give a scraper module the fake clock and sessions whose requests all time out."""
    clock = _Clock()
    timeouts = []

    def time_out(self, url, timeout=None, **kwargs):
        """Wait for the whole timeout, then fail."""
        timeouts.append(timeout)
        clock.sleep(timeout)
        raise requests.Timeout("no answer")

    monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(requests.Session, "get", time_out)
    monkeypatch.setattr(requests.Session, "post", time_out)
    return clock, timeouts


def test_anc_stops_at_the_deadline(monkeypatch):
    """ANC shortens its last request and starts no attempt after the deadline."""
    module = _load_scraper("anc.py")
    clock, timeouts = _use_clock(monkeypatch, module)

    result = module.AncParser(deadline=25.0).parse_medicine("aspirin")

    assert result["status"] == "error"
    assert timeouts == [10, 10, 3.0]
    assert clock.now == 25.0


@pytest.mark.asyncio
async def test_a_scraper_that_ran_out_of_time_is_an_error(monkeypatch):
    """ANC giving up at the deadline is answered as an error, not as "not found"."""
    clock, _ = _use_clock(monkeypatch, _load_scraper("anc.py"))
    monkeypatch.setattr(store_prices, "time", clock)
    price = await StorePriceService().get_anc_price("aspirin")
    assert clock.now == store_prices.STORE_TIMEOUT_SECONDS
    assert price.status == "error"


def test_anc_without_a_deadline_makes_three_attempts(monkeypatch):
    """Without a deadline ANC still retries as before."""
    module = _load_scraper("anc.py")
    clock, timeouts = _use_clock(monkeypatch, module)
    assert module.AncParser().parse_medicine("aspirin")["status"] == "error"
    assert timeouts == [10] * 6


def test_apteka_starts_no_request_after_the_deadline(monkeypatch):
    """Apteka.net.ua shortens a request near the deadline and skips one after it."""
    module = _load_scraper("apteka.py")
    clock, timeouts = _use_clock(monkeypatch, module)
    scraper = module.AptekaScraper(deadline=12.0)

    scraper.search_medicine_ids("aspirin")
    scraper.get_prices(["1"])
    assert scraper.get_prices(["1"]) == {}

    assert timeouts == [10, 2.0]


@pytest.mark.asyncio
async def test_scrapers_get_the_store_limit_as_their_deadline(monkeypatch):
    """The deadline passed to a scraper is the moment the service stops waiting."""
    seen = []

    def fetch(name, deadline):
        """Record how much time the scraper was given."""
        seen.append(deadline - time.monotonic())
        return StorePrice(store_name="x", status="success")

    assert (await StorePriceService()._run("A", fetch, "aspirin")).status == "success"
    assert 0 < seen[0] <= store_prices.STORE_TIMEOUT_SECONDS
