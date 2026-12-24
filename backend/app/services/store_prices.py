"""
Store price service for integrating pharmacy scrapers.

The scrapers in backend/utils use the blocking `requests` library, so each one
runs in a worker thread. Calling them directly from an async handler would
block the event loop and freeze the whole API until the pharmacy site answers.
The threads are the scrapers' own: asyncio's default pool also resolves host
names, so slow pharmacy sites would hold up new database connections there.
"""
import asyncio
import importlib.util
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, Tuple
from urllib.parse import quote

from app.schemas.store_prices import StorePrice, StorePricesResponse

logger = logging.getLogger(__name__)

UTILS_DIR = Path(__file__).resolve().parents[2] / "utils"

# Upper bound for one store. The scrapers make several requests of up to 10 s
# each, with pauses between them. A running thread cannot be stopped from
# outside, so the scrapers also get this limit as a deadline and start no
# request after it.
STORE_TIMEOUT_SECONDS = 25.0

# Enough for four medications at a time; further lookups wait for a free thread
SCRAPER_THREADS = 16
_scraper_pool = ThreadPoolExecutor(max_workers=SCRAPER_THREADS, thread_name_prefix="store-prices")

# Prices are cached per store and medication name, so that opening the same card
# again does not scrape the sites again. Each entry holds the time it expires,
# the price, and when it was fetched.
CACHE_TTL_SECONDS = 10 * 60
CACHE_MAX_ENTRIES = 2000
_price_cache: Dict[Tuple[str, str], Tuple[float, StorePrice, datetime]] = {}


@lru_cache(maxsize=None)
def _load_scraper(filename: str):
    """Load a scraper module from backend/utils once and reuse it.

    The files are loaded by path because `911.py` is not a valid module name.
    """
    path = UTILS_DIR / filename
    spec = importlib.util.spec_from_file_location(f"scraper_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _error_price(store_name: str) -> StorePrice:
    """Build the entry for a store whose lookup failed or timed out."""
    return StorePrice(store_name=store_name, price=None, currency="грн", link=None, status="error")


def _fetch_apteka911(medication_name: str, deadline: float) -> StorePrice:
    """Blocking lookup on Apteka 911: the first matching price and its product link.

    Sends a single request, so there is nothing to cut short at the deadline.
    """
    parser = _load_scraper("911.py").Apteka911Parser()
    result = parser.get_price_and_link(medication_name)

    return StorePrice(
        store_name="Apteka 911",
        price=result.get('price'),
        currency="грн",
        link=result.get('link'),
        status="success" if result.get('price') else "not_found"
    )


def _fetch_anc(medication_name: str, deadline: float) -> StorePrice:
    """Blocking lookup on ANC: the lowest listed price and the first product's link."""
    parser = _load_scraper("anc.py").AncParser(deadline=deadline)
    result = parser.parse_medicine(medication_name, debug=False)

    price = None
    link = None

    if result['status'] == 'success':
        # Extract lowest price from all categories
        all_prices = []
        for price_category in ['current_prices', 'pharmacy_prices', 'old_prices']:
            for price_str in result['prices'][price_category]:
                try:
                    all_prices.append(float(price_str.split()[0]))
                except (ValueError, IndexError):
                    continue

        if all_prices:
            price = min(all_prices)

        # Default to the search page; use the first product's link if there is one
        link = f"https://anc.ua/search?q={quote(medication_name)}"
        if result.get('products') and result['products'][0].get('link'):
            product_link = result['products'][0]['link']
            if product_link.startswith('http'):
                link = product_link
            elif product_link.startswith('/'):
                link = f"https://anc.ua{product_link}"

    return StorePrice(
        store_name="ANC",
        price=price,
        currency="грн",
        link=link,
        status="success" if price else "not_found"
    )


def _fetch_tabletki(medication_name: str, deadline: float) -> StorePrice:
    """Blocking lookup on Tabletki.ua: the first price and a link to the search page.

    Sends a single request, so there is nothing to cut short at the deadline.
    """
    parser = _load_scraper("tabletki.py").TabletkiParser()
    price = parser.get_first_price(medication_name)

    return StorePrice(
        store_name="Tabletki.ua",
        price=price,
        currency="грн",
        link=f"https://tabletki.ua/uk/search/{quote(medication_name)}/",
        status="success" if price else "not_found"
    )


def _fetch_apteka(medication_name: str, deadline: float) -> StorePrice:
    """Blocking lookup on Apteka.net.ua: the lowest price and the first medicine's page."""
    scraper = _load_scraper("apteka.py").AptekaScraper(deadline=deadline)
    result = scraper.scrape_medicine(medication_name)

    price = result.get('lowest_price')
    link = result.get('search_link')

    # Use the first medicine's own page if the scraper found one
    if result.get('medicines'):
        medicine_url = result['medicines'][0].get('url')
        if medicine_url:
            if medicine_url.startswith('/'):
                link = f"https://apteka.net.ua{medicine_url}"
            elif not medicine_url.startswith('http'):
                link = f"https://apteka.net.ua/{medicine_url}"
            else:
                link = medicine_url

    status = "success" if price is not None else "not_found"
    if 'error' in result:
        status = "error"

    return StorePrice(
        store_name="Apteka.net.ua",
        price=price,
        currency="грн",
        link=link,
        status=status
    )


class StorePriceService:
    """Service for fetching prices from various pharmacy stores"""

    def __init__(self):
        """List the supported stores with their display names and base URLs."""
        # Store configurations
        self.stores = {
            "apteka911": {"name": "Apteka 911", "base_url": "https://apteka911.ua"},
            "anc": {"name": "ANC", "base_url": "https://anc.ua"},
            "tabletki": {"name": "Tabletki.ua", "base_url": "https://tabletki.ua"},
            "apteka": {"name": "Apteka.net.ua", "base_url": "https://apteka.net.ua"},
        }

    async def _run(
        self,
        store_name: str,
        fetch: Callable[[str, float], StorePrice],
        medication_name: str
    ) -> StorePrice:
        """Run one blocking scraper in a thread, with a time limit.

        A lookup still waiting for a thread when the time is up never starts.
        """
        deadline = time.monotonic() + STORE_TIMEOUT_SECONDS
        try:
            price = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    _scraper_pool, fetch, medication_name, deadline
                ),
                timeout=STORE_TIMEOUT_SECONDS
            )
            # A scraper that ran out of time returns no price. That is a
            # timeout, not proof that the store does not have the medicine.
            if price.status == "success" or time.monotonic() < deadline:
                return price
            logger.warning("%s price lookup ran out of time for %r", store_name, medication_name)
        except asyncio.TimeoutError:
            logger.warning("%s price lookup timed out for %r", store_name, medication_name)
        except Exception as e:
            logger.warning("%s price lookup failed for %r: %s", store_name, medication_name, e)
        return _error_price(store_name)

    async def get_apteka911_price(self, medication_name: str) -> StorePrice:
        """Get price from Apteka 911"""
        return await self._run("Apteka 911", _fetch_apteka911, medication_name)

    async def get_anc_price(self, medication_name: str) -> StorePrice:
        """Get price from ANC"""
        return await self._run("ANC", _fetch_anc, medication_name)

    async def get_tabletki_price(self, medication_name: str) -> StorePrice:
        """Get price from Tabletki.ua"""
        return await self._run("Tabletki.ua", _fetch_tabletki, medication_name)

    async def get_apteka_price(self, medication_name: str) -> StorePrice:
        """Get price from Apteka.net.ua"""
        return await self._run("Apteka.net.ua", _fetch_apteka, medication_name)

    async def get_all_store_prices(self, medication_id: int, medication_name: str) -> StorePricesResponse:
        """Get prices from all stores concurrently, using cached prices where they are fresh"""
        lookups = {
            "apteka911": self.get_apteka911_price,
            "anc": self.get_anc_price,
            "tabletki": self.get_tabletki_price,
            "apteka": self.get_apteka_price,
        }
        name_key = medication_name.strip().lower()

        # Price and fetch time of each store, from the cache or from its site
        results: Dict[str, Tuple[StorePrice, datetime]] = {}
        for store in lookups:
            cached = _price_cache.get((store, name_key))
            if cached and cached[0] > time.monotonic():
                results[store] = cached[1:]

        missing = [store for store in lookups if store not in results]
        fetched = await asyncio.gather(*(lookups[store](medication_name) for store in missing))
        fetched_at = datetime.now(timezone.utc)
        results.update({store: (price, fetched_at) for store, price in zip(missing, fetched)})

        # Only prices are cached. A store without one is asked again next time,
        # so a site that was down for a moment is not remembered that way.
        for store, price in zip(missing, fetched):
            if price.status == "success":
                if len(_price_cache) >= CACHE_MAX_ENTRIES:
                    _price_cache.clear()
                _price_cache[(store, name_key)] = (
                    time.monotonic() + CACHE_TTL_SECONDS, price, fetched_at
                )

        stores = [results[store][0] for store in lookups]
        return StorePricesResponse(
            medication_id=medication_id,
            medication_name=medication_name,
            stores=stores,
            total_stores=len(stores),
            # The oldest price shown, so none is presented as newer than it is
            last_updated=min(at for _, at in results.values()).isoformat()
        )
