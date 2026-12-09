"""
Store price service for integrating pharmacy scrapers.

The scrapers in backend/utils use the blocking `requests` library, so each one
runs in a worker thread. Calling them directly from an async handler would
block the event loop and freeze the whole API until the pharmacy site answers.
"""
import asyncio
import importlib.util
import logging
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Tuple
from urllib.parse import quote

from app.schemas.store_prices import StorePrice, StorePricesResponse

logger = logging.getLogger(__name__)

UTILS_DIR = Path(__file__).resolve().parents[2] / "utils"

# Upper bound for one store. The scrapers make several requests of up to 10 s
# each, with pauses between them.
STORE_TIMEOUT_SECONDS = 25.0

# Prices are cached per medication name so that opening the same card again
# does not scrape four sites again.
CACHE_TTL_SECONDS = 10 * 60
CACHE_MAX_ENTRIES = 500
_price_cache: Dict[str, Tuple[float, List[StorePrice], str]] = {}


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


def _fetch_apteka911(medication_name: str) -> StorePrice:
    """Blocking lookup on Apteka 911: the first matching price and its product link."""
    parser = _load_scraper("911.py").Apteka911Parser()
    result = parser.get_price_and_link(medication_name)

    return StorePrice(
        store_name="Apteka 911",
        price=result.get('price'),
        currency="грн",
        link=result.get('link'),
        status="success" if result.get('price') else "not_found"
    )


def _fetch_anc(medication_name: str) -> StorePrice:
    """Blocking lookup on ANC: the lowest listed price and the first product's link."""
    parser = _load_scraper("anc.py").AncParser()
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


def _fetch_tabletki(medication_name: str) -> StorePrice:
    """Blocking lookup on Tabletki.ua: the first price and a link to the search page."""
    parser = _load_scraper("tabletki.py").TabletkiParser()
    price = parser.get_first_price(medication_name)

    return StorePrice(
        store_name="Tabletki.ua",
        price=price,
        currency="грн",
        link=f"https://tabletki.ua/uk/search/{quote(medication_name)}/",
        status="success" if price else "not_found"
    )


def _fetch_apteka(medication_name: str) -> StorePrice:
    """Blocking lookup on Apteka.net.ua: the lowest price and the first medicine's page."""
    scraper = _load_scraper("apteka.py").AptekaScraper()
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
        fetch: Callable[[str], StorePrice],
        medication_name: str
    ) -> StorePrice:
        """Run one blocking scraper in a thread, with a time limit."""
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(fetch, medication_name),
                timeout=STORE_TIMEOUT_SECONDS
            )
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
        """Get prices from all stores concurrently, using the cache when it is fresh"""
        cache_key = medication_name.strip().lower()
        cached = _price_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            _, stores, last_updated = cached
        else:
            stores = list(await asyncio.gather(
                self.get_apteka911_price(medication_name),
                self.get_anc_price(medication_name),
                self.get_tabletki_price(medication_name),
                self.get_apteka_price(medication_name)
            ))
            last_updated = datetime.now(timezone.utc).isoformat()

            # Cache only useful results, so a network outage is not remembered
            if any(store.status == "success" for store in stores):
                if len(_price_cache) >= CACHE_MAX_ENTRIES:
                    _price_cache.clear()
                _price_cache[cache_key] = (
                    time.monotonic() + CACHE_TTL_SECONDS, stores, last_updated
                )

        return StorePricesResponse(
            medication_id=medication_id,
            medication_name=medication_name,
            stores=stores,
            total_stores=len(stores),
            last_updated=last_updated
        )
