"""Product database (Artikel-Datenbank, 1.5).

Every real product with a real price the Essensplaner sees is kept here, per chain: the
offers of the offer catalog (EDEKA, ALDI SÜD weekly offers, marktguru), the products of the
REWE / ALDI SÜD online price refresh and of the live article search (the hits that fit the
searched ingredient), the lines of saved receipts and products the user typed. Nothing is
fetched for it – it only keeps what the other sources fetched anyway. Only real prices:
shop prices, leaflet prices (and the regular price printed in a leaflet), receipt prices
and typed prices; no estimates and never a price of another chain.

Stored in its own file (Store "essensplaner.products.<entry_id>"), removed with the entry:
{version, seeded, updated, products: {pid: product}, favorites: {ingredient key: pid},
picks: {ingredient key: [[pid, count, last date, "picked" | "bought"], … ≤ MAX_PICKS]},
aliases: {old pid: pid}, dropped: {"<retailer>|<sig>": date} (non-food the AI sorted out,
not stored again, ≤ MAX_DROPPED, KEEP_DAYS)}.

A product: {id, retailer, name, brand, pack_amount, pack_unit, image, category, kind,
keys (ingredient keys), sig, stable_id?, deposit?, description?, sources (≤ MAX_SOURCES),
regular: {price, source (rewe_online | aldi_online | leaflet | receipt | user), seen}?,
offer: {price, id, source, valid_from, valid_to, zip_codes?, branch_ids?, loyalty?,
loyalty_note?, app_price?}?, unit_price?, base_unit?, history: [[date, price, "r" | "o"],
… ≤ HISTORY_MAX], first_seen, last_seen, manual?, checked?: {by: rule | ai | user, at},
ai_fix?: {at, confidence, before: {category, kind, keys}}, ai_seen?, keys_off?, eat?: {kind,
servings?} (1.11.0, "Als Essen": the user's choice, see ready.py)}.

Sorting (1.5.1): the rules classify every product (classify_offer(), guess_category());
a product of unknown kind is stored too ("unsorted", checked_by() None) and the AI sorts it
(ai_sort.py: category, kind, ingredient keys). What the user sets in the product detail
(classify_product(), checked by "user") is never changed again – not by the AI, not by a
later offer; what the AI set is not changed by the rules either. keys_off: keys the AI or
the user took away (an offer does not add them again).

Identity: a stable id of the chain (REWE product id, ALDI SÜD sku) gives pid
"<retailer>:<id>"; otherwise the signature sig = folded brand | core name (the folded name
without the brand, the pack size and filler words) | pack gives pid "<retailer>:s<hash>".
The same signature at one chain is the same product (marktguru's and EDEKA's weekly offer
ids change every week); a signature product becomes the stable product when the chain's
own id shows up. The same signature at another chain is a twin ("auch bei Lidl 1,19 €"),
but only for brands that are not a chain's own brand (retailers.STORE_BRANDS).

Caps (small on a Raspberry Pi): MAX_PRODUCTS, history ≤ HISTORY_MAX, images only as
URLs, saved SAVE_DELAY s after a change, offers ingested in chunks of INGEST_CHUNK. Never
pruned: own products, favourites, picks and products used by open shopping items,
recipes or occasions; a product with a valid offer stays; others go KEEP_DAYS after they
were last seen; above MAX_PRODUCTS the oldest unprotected go first. Non-food (clothes,
electronics, furniture …) is never stored.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import hashlib
import logging
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .catalog import (
    KIND_DRINKS,
    KIND_DRUG,
    KIND_FOOD,
    KIND_HOUSEHOLD,
    KIND_NONFOOD,
    KIND_UNKNOWN,
    _branch_ids,
    _branch_index,
    _reference,
    classify_offer,
    kind_matches,
)
from .const import STORAGE_KEY
from .ingredients import (
    CATEGORY_DRUGSTORE,
    CATEGORY_HOUSEHOLD,
    CATEGORY_ORDER,
    NONFOOD_CATEGORIES,
    category_rank,
    fold,
    guess_category,
    ingredient_key,
    is_nonfood_category,
)
from .kinds import (
    KIND_BREAKFAST,
    KIND_COMPONENT,
    KIND_DESSERT,
    KIND_DRINK,
    KIND_MEAL,
    KIND_SIDE,
    KIND_SNACK,
    KINDS,
    SOURCE_USER as KIND_SOURCE_USER,
    classify_kind,
)
from .offers import leaflet_week_end, names_key_product, parse_pack_text, split_pack
from .online_prices import learn_price, search_hit
from .pricing import (
    UNKNOWN_PACK,
    PriceEntry,
    format_eur,
    item_cost,
    offer_pack,
    offer_valid_on,
    pack_fit,
    pack_text,
    plausible_pack,
    to_pricing_base,
    unit_price,
)
from .ready import EAT_NONE, MAX_SERVINGS, MULTI_RE, dish_of, known_pack, ready_of, same_food
from .retailers import ALDI_SUED, RETAILERS, is_store_brand, retailer_for_store_id, retailer_name

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
SAVE_DELAY = 30
MAX_PRODUCTS = 4000
MAX_DROPPED = 3000
KEEP_DAYS = 120
REGULAR_STALE_DAYS = 90
HISTORY_MAX = 8
HISTORY_INTERVAL_DAYS = 7
MAX_KEYS = 6
MAX_SOURCES = 4
MAX_PICKS = 3
MAX_ALIASES = 500
PICK_RECENT_DAYS = 60
INGEST_CHUNK = 200
SHOP_LIMIT = 6
LIVE_LIMIT = 10
SEED_RECEIPT_DAYS = 90
RECEIPT_TOLERANCE = 0.15
DESCRIPTION_MAX = 120
NAME_MAX = 120
MAX_VIEW_LIMIT = 100
ALTERNATIVES_LIMIT = 20
# best_for(): products costing at most this share more for the amount count as "about the
# same" – the smallest sufficient pack of them wins (1.5.1)
PACK_CLOSE_SHARE = 0.12

# kinds of products that are stored (1.5.1: an unknown kind too – "unsorted", the AI sorts it)
STORED_KINDS = frozenset({KIND_FOOD, KIND_DRINKS, KIND_DRUG, KIND_HOUSEHOLD, KIND_UNKNOWN})
# kinds a product can be sorted into (by the AI or the user)
SORT_KINDS = (KIND_FOOD, KIND_DRINKS, KIND_DRUG, KIND_HOUSEHOLD, KIND_NONFOOD)
# who checked a product's category, kind and keys (1.5.1)
CHECK_RULE = "rule"
CHECK_AI = "ai"
CHECK_USER = "user"
CHECKERS = (CHECK_RULE, CHECK_AI, CHECK_USER)

PICK_PICKED = "picked"
PICK_BOUGHT = "bought"
PICK_KINDS = (PICK_PICKED, PICK_BOUGHT)

# why a product was chosen for a shopping item (choose_for_item)
REASON_MANUAL = "manual"
REASON_FAVORITE = "favorite"
REASON_PICKED = PICK_PICKED
REASON_BOUGHT = PICK_BOUGHT
REASON_CHEAPEST = "cheapest"
REASON_OFFER = "offer"
REASONS = (
    REASON_FAVORITE,
    REASON_PICKED,
    REASON_BOUGHT,
    REASON_CHEAPEST,
    REASON_MANUAL,
    REASON_OFFER,
)

# filters / sorting of products_view()
ONLY_FAVORITES = "favorites"
ONLY_OFFERS = "offers"
ONLY_BOUGHT = "bought"
ONLY_MANUAL = "manual"
ONLY_UNSORTED = "unsorted"
ONLY_VALUES = (ONLY_FAVORITES, ONLY_OFFERS, ONLY_BOUGHT, ONLY_MANUAL, ONLY_UNSORTED)
SORTS = ("price", "unit_price", "saving", "name", "recent")
KIND_FILTERS = ("food", "drugstore", "household", "nonfood", "all")

# sources of a regular price (higher rank wins while the price is fresh)
SOURCE_USER = "user"
SOURCE_RECEIPT = "receipt"
SOURCE_LEAFLET = "leaflet"
REWE_ONLINE = "rewe_online"
ALDI_ONLINE = "aldi_online"
REGULAR_SOURCES = (REWE_ONLINE, ALDI_ONLINE, SOURCE_LEAFLET, SOURCE_RECEIPT, SOURCE_USER)
_REGULAR_RANK = {
    SOURCE_LEAFLET: 1,
    REWE_ONLINE: 2,
    ALDI_ONLINE: 2,
    SOURCE_RECEIPT: 3,
    SOURCE_USER: 4,
}
# shop sources: the chain whose own price (and stable product id) they are
SHOP_SOURCES = {REWE_ONLINE: "rewe", ALDI_ONLINE: ALDI_SUED}
# offer ids that carry the chain's stable product id ("rewe_<id>", "aldi_<sku>")
_STABLE_ID_PREFIXES = {"rewe": "rewe_", ALDI_SUED: "aldi_"}
# words of an offer name that do not tell which product it is
_FILLER_WORDS = frozenset(
    {"je", "versch", "verschiedene", "verschiedener", "sorten", "sorte", "ca"}
)
# pack units besides g / ml / Stück (washing loads, rolls)
_OTHER_PACK_UNITS = ("WL", "Rolle")

# what the price of an article is (article_price(), 1.11)
STATE_OFFER = "offer"  # on offer on the day
STATE_PRICE = "price"  # its regular price
STATE_LAST = "last"  # its last known price: older than REGULAR_STALE_DAYS, an ended offer
STATE_COMING = "coming"  # only an announced offer
# source of an offer added by hand (offers.manual_offer())
SOURCE_MANUAL = "manual"
# an offer of a brand line covers its sorts with a pack of about this size (line_offers())
LINE_PACK_SHARE = 0.1
# words of a line's name that say nothing about what it is ("Bistro Baguette oder Snack")
_LINE_WORDS = frozenset({"oder", "und", "z", "b", "zb", "diverse", "div", "tk", "tiefgefroren"})
# "brands" of offers that are none: every chain has them ("Bio" of an ALDI offer)
_NO_BRAND_WORDS = (
    "bio organic oeko vegan vegane veganer vegetarisch veggie glutenfrei laktosefrei light zero "
    "original originale klassisch classic premium marke ohne eigenmarke diverse div versch "
    "verschiedene sorten regional regionale heimat natur frisch frische deutsche deutsches aus "
    "deutschland der die das"
)
_NO_BRANDS = frozenset(_NO_BRAND_WORDS.split())
# what makes a product another one than its brand line: a vegan salami is no "Salami, versch.
# Sorten", an alcohol-free beer no "Pils" (and the other way round)
_DIETS = tuple(
    re.compile(pattern)
    for pattern in (
        r"\bvegan|\bpflanzlich",
        r"\bvegetari|\bveggie\b",
        r"\bgluten ?frei|\bohne gluten\b",
        r"\b(?:laktose|lactose) ?frei|\bohne laktose\b|\bminus ?l\b",
        r"\balkohol ?frei|\bohne alkohol\b",
        r"\bzucker ?frei|\bohne (?:zucker|zuckerzusatz)\b|\bsugar ?free\b|\bzero\b",
        r"\blight\b|\bzuckerreduziert|\bfettreduziert",
        r"\bbio\b",
        r"\b(?:ent)?koffein(?:frei|iert)",
    )
)

# the aisle of a kind (a product's category follows its kind)
_KIND_AISLES = {
    KIND_DRUG: CATEGORY_DRUGSTORE,
    KIND_HOUSEHOLD: CATEGORY_HOUSEHOLD,
    KIND_DRINKS: "Getränke",
}

RECIPE_STEP = "Nach Packungsanleitung zubereiten."
# the tags of a recipe made from a product by its kind (1.11.0): only a meal is a ready meal
# ("Fertiggericht", like the bundled ones), a yoghurt is a snack or a dessert
RECIPE_TAG = "Fertiggericht"
RECIPE_KIND_TAGS = {
    KIND_MEAL: (RECIPE_TAG, "Hauptgericht"),
    KIND_BREAKFAST: ("Frühstück",),
    KIND_SNACK: ("Snack",),
    KIND_DESSERT: ("Dessert",),
    KIND_DRINK: ("Getränk",),
    KIND_SIDE: ("Beilage",),
    KIND_COMPONENT: ("Bestandteil",),
}
# occasions.guess_course() -> kind
_COURSE_KINDS = {"dessert": KIND_DESSERT, "snack": KIND_SNACK, "drink": KIND_DRINK}
# one portion (g / ml) of food ready.py has no rule for, see ready_hint()
_USUAL_PORTIONS = {KIND_MEAL: 400, KIND_SIDE: 200, KIND_DESSERT: 150}
# what such recipes got in 1.5 – 1.10 (folded): the tags nobody chose
_OLD_AUTO_TAGS = (
    frozenset({"fertiggericht", "dessert"}),
    frozenset({"fertiggericht", "snack"}),
)


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------


def _price(value: Any) -> float | None:
    """A price in EUR (None unless 0 < price ≤ 10000)."""
    if isinstance(value, bool):
        return None
    try:
        price = round(float(value), 2)
    except (TypeError, ValueError):
        return None
    return price if 0 < price <= 10000 else None


def _parse_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _valid_pack(pack: tuple[float, str] | None) -> tuple[float, str] | None:
    """A pack size that can be priced (plausible g / ml / Stück, washing loads, rolls)."""
    if not pack:
        return None
    try:
        amount, unit = float(pack[0]), str(pack[1])
    except (TypeError, ValueError, IndexError):
        return None
    if amount <= 0:
        return None
    if unit in _OTHER_PACK_UNITS or plausible_pack(amount, unit):
        return amount, unit
    return None


def pack_key(pack: tuple[float, str] | None) -> str:
    """'250g', '1000ml', '10Stück' ('' without a pack)."""
    if not pack:
        return ""
    return f"{float(pack[0]):g}{pack[1]}"


def core_name(name: str, brand: str = "") -> str:
    """The folded product name without the brand, the pack size and filler words."""
    text, _ = split_pack(name)
    words = fold(text).split()
    brand_words = set(fold(brand).split())
    plain = [w for w in words if w not in _FILLER_WORDS]
    core = [w for w in plain if w not in brand_words]
    return " ".join(core or plain or words)


def signature(name: str, brand: str = "", pack: tuple[float, str] | None = None) -> str:
    """brand | core name | pack – the same product at a chain (and its twins elsewhere)."""
    return f"{fold(brand)}|{core_name(name, brand)}|{pack_key(pack)}"


def stable_id(item: dict[str, Any], retailer: str | None) -> str | None:
    """The chain's own product id (REWE product id, ALDI SÜD sku) of a product or offer."""
    value = item.get("product_id")
    if value not in (None, ""):
        return str(value)[:64]
    prefix = _STABLE_ID_PREFIXES.get(retailer or "")
    offer_id = str(item.get("id") or "")
    if prefix and offer_id.startswith(prefix) and len(offer_id) > len(prefix):
        return offer_id[len(prefix) :][:64]
    return None


def product_title(product: dict[str, Any]) -> str:
    """Brand and name ('Kerrygold Irische Butter'); the name when it names the brand."""
    return _title(str(product.get("brand") or ""), str(product.get("name") or ""))


@lru_cache(maxsize=4096)
def _title(brand: str, name: str) -> str:
    if brand and fold(brand) not in fold(name):
        return f"{brand} {name}"
    return name


def product_pack(product: dict[str, Any]) -> tuple[float, str] | None:
    """(amount, unit) of a product (None if unknown)."""
    return _valid_pack((product.get("pack_amount"), product.get("pack_unit")))  # type: ignore[arg-type]


def _regular_fresh(regular: dict[str, Any] | None, day: date) -> bool:
    if not regular or regular.get("price") is None:
        return False
    seen = _parse_day(regular.get("seen"))
    return seen is not None and (day - seen).days <= REGULAR_STALE_DAYS


def _offer_now(offer: dict[str, Any] | None, iso: str) -> bool:
    return bool(
        offer
        and offer.get("price") is not None
        and (offer.get("valid_from") or "") <= iso <= (offer.get("valid_to") or "9999")
    )


def _per_unit(product: dict[str, Any], price: float | None) -> tuple[float, str] | None:
    """(price per g / ml / Stück …, base unit) of a price of the product."""
    if price is None:
        return None
    pack = product_pack(product)
    if pack is not None:
        amount, unit = to_pricing_base(pack[0], pack[1])
        if amount:
            return price / amount, unit
    if product.get("unit_price") and product.get("base_unit"):
        return float(product["unit_price"]), str(product["base_unit"])
    return None


@lru_cache(maxsize=2048)
def _key_category(key: str) -> str:
    """The aisle of an ingredient key (guess_category is slow for thousands of offers)."""
    return guess_category(key)


@lru_cache(maxsize=1024)
def _store_brand(brand: str, retailer: str) -> bool:
    return is_store_brand(brand, retailer)


@lru_cache(maxsize=4096)
def _real_brand(brand: str) -> str:
    """The folded brand, "" for one that is none ("Bio")."""
    folded = fold(brand)
    return "" if set(folded.split()) <= _NO_BRANDS else folded


def brand_in_title(name: str, brands: Collection[str]) -> str:
    """The brand (folded) a product without a brand has in front of its name: "Dr. Oetker
    Bistro Baguette" (EDEKA's leaflets, 1.11); "" when none of these brands is."""
    words = fold(name).split()
    for start in (0, 1) if words and words[0] in _NO_BRANDS else (0,):
        for end in range(min(len(words) - 1, start + 4), start, -1):
            if (found := " ".join(words[start:end])) in brands:
                return found
    return ""


@lru_cache(maxsize=16384)
def diets(title: str) -> frozenset[int]:
    """What sort of diet a product is made for (_DIETS)."""
    folded = fold(title)
    return frozenset(n for n, diet in enumerate(_DIETS) if diet.search(folded))


def _image(value: Any) -> str | None:
    text = str(value or "").strip()
    return text[:500] if text.startswith("https://") else None


def checked_by(product: dict[str, Any]) -> str | None:
    """Who checked the product's category, kind and keys: "user", "ai", "rule" (the rules
    know its kind) or None (unknown kind, not sorted yet)."""
    checked = product.get("checked")
    if isinstance(checked, dict) and checked.get("by") in CHECKERS:
        return str(checked["by"])
    return None if (product.get("kind") or KIND_UNKNOWN) == KIND_UNKNOWN else CHECK_RULE


def is_unsorted(product: dict[str, Any]) -> bool:
    """True for a product nobody sorted yet (unknown kind)."""
    return checked_by(product) is None


def _locked(product: dict[str, Any]) -> bool:
    """True if the AI or the user sorted the product (the rules keep their hands off)."""
    return checked_by(product) in (CHECK_AI, CHECK_USER)


def dropped_key(retailer: str, sig: str) -> str:
    """Key of a product the AI sorted out as non-food (data["dropped"])."""
    return f"{retailer}|{sig}"


# ----------------------------------------------------------------------
# The store
# ----------------------------------------------------------------------


def _empty() -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "seeded": False,
        "updated": None,
        "products": {},
        "favorites": {},
        "picks": {},
        "aliases": {},
        "dropped": {},
    }


def _clean_picks(value: Any) -> dict[str, list[list[Any]]]:
    picks: dict[str, list[list[Any]]] = {}
    if not isinstance(value, dict):
        return picks
    for key, entries in value.items():
        clean: list[list[Any]] = []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, list) or len(entry) != 4:
                continue
            pid, count, last, kind = entry
            try:
                count = max(1, int(count))
            except (TypeError, ValueError):
                continue
            if pid and isinstance(last, str) and kind in PICK_KINDS:
                clean.append([str(pid), count, last[:10], kind])
        if clean:
            picks[str(key)] = clean[:MAX_PICKS]
    return picks


class ProductStore:
    """The product database of one config entry (kept in memory, saved after changes).

    Indexes (ingredient key, retailer, chain + signature, signature of twins, offer id) are
    kept up to date with every change; revision counts the changes (view caches)."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize (empty until async_load)."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, self.store_key(entry_id))
        self.data: dict[str, Any] = _empty()
        self.revision = 0
        self.unloaded = False
        self._dirty = False  # changed since the last write
        self._by_key: dict[str, set[str]] = {}
        self._by_retailer: dict[str, set[str]] = {}
        self._by_sig: dict[str, str] = {}
        self._by_twin: dict[str, set[str]] = {}
        self._by_offer: dict[str, str] = {}
        self._text_memo: tuple[int, dict[str, str]] | None = None
        # per revision and day: {("entry", pid, branch id): PriceEntry | None, ("key", key,
        # retailer): [fitting products]} – the shopping list asks the same products for many
        # items and stores (best_for())
        self._price_memo: tuple[tuple[int, str], dict[Any, Any]] | None = None
        # per revision: {brand: [products with an offer]}, {pid: line_offers()} (1.11)
        self._line_memo: (
            tuple[int, dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]] | None
        ) = None
        self._lock: asyncio.Lock | None = None

    @staticmethod
    def store_key(entry_id: str) -> str:
        """Storage key of the product file of an entry."""
        return f"{STORAGE_KEY}.products.{entry_id}"

    @property
    def path(self) -> str:
        """Path of the product file."""
        return self._store.path

    # -- data ---------------------------------------------------------------------

    @property
    def products(self) -> dict[str, dict[str, Any]]:
        """{pid: product}."""
        return self.data["products"]

    @property
    def favorites(self) -> dict[str, str]:
        """{ingredient key: pid} – the ⭐ product of an ingredient."""
        return self.data["favorites"]

    @property
    def picks(self) -> dict[str, list[list[Any]]]:
        """{ingredient key: [[pid, count, last date, picked | bought]]}."""
        return self.data["picks"]

    @property
    def aliases(self) -> dict[str, str]:
        """{old pid: pid} of products that got their chain's stable id."""
        return self.data["aliases"]

    @property
    def dropped(self) -> dict[str, str]:
        """{"<retailer>|<sig>": date} of the non-food products the AI sorted out."""
        return self.data.setdefault("dropped", {})

    def is_dropped(self, retailer: str, sig: str) -> bool:
        """True if the AI sorted this product of the chain out (non-food)."""
        return dropped_key(retailer, sig) in self.dropped

    def drop(self, product: dict[str, Any], day: date) -> None:
        """Remove a non-food product and remember it: the next offer does not store it
        again (≤ MAX_DROPPED, forgotten after KEEP_DAYS)."""
        if product.get("sig"):
            self.dropped[dropped_key(product["retailer"], product["sig"])] = day.isoformat()
            while len(self.dropped) > MAX_DROPPED:
                del self.dropped[next(iter(self.dropped))]
        self.remove(product["id"])

    @property
    def lock(self) -> asyncio.Lock:
        """One ingest at a time."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # -- persistence --------------------------------------------------------------

    async def async_load(self) -> None:
        """Read the file (missing or unreadable = an empty database)."""
        try:
            data = await self._store.async_load()
        except (OSError, ValueError) as err:  # pragma: no cover - defensive
            _LOGGER.warning("Could not read the product database: %s", err)
            data = None
        base = _empty()
        if isinstance(data, dict):
            base["seeded"] = bool(data.get("seeded"))
            if isinstance(data.get("updated"), str):
                base["updated"] = data["updated"]
            products = data.get("products")
            if isinstance(products, dict):
                for pid, product in products.items():
                    if (
                        isinstance(product, dict)
                        and product.get("retailer")
                        and product.get("name")
                    ):
                        product["id"] = str(pid)
                        base["products"][str(pid)] = product
            for key in ("favorites", "aliases"):
                value = data.get(key)
                if isinstance(value, dict):
                    base[key] = {str(k): str(v) for k, v in value.items() if k and v}
            base["picks"] = _clean_picks(data.get("picks"))
            dropped = data.get("dropped")
            if isinstance(dropped, dict):
                base["dropped"] = {
                    str(k): str(v)[:10] for k, v in dropped.items() if k and isinstance(v, str)
                }
        self.data = base
        self._reindex()

    def _data_to_save(self) -> dict[str, Any]:
        self._dirty = False
        self.data["updated"] = dt_util.utcnow().isoformat()
        return self.data

    async def async_save(self, force: bool = False) -> None:
        """Write the file now if something changed (a pending delayed write is replaced)."""
        if not self.unloaded and (self._dirty or force):
            await self._store.async_save(self._data_to_save())

    def save_later(self) -> None:
        """Write the file in SAVE_DELAY seconds (changes in between are written together)."""
        if not self.unloaded:
            self._dirty = True
            self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    async def async_remove(self) -> None:
        """Delete the file."""
        await self._store.async_remove()

    # -- indexes ------------------------------------------------------------------

    def _touch(self) -> None:
        self.revision += 1

    def _reindex(self) -> None:
        self._by_key = {}
        self._by_retailer = {}
        self._by_sig = {}
        self._by_twin = {}
        self._by_offer = {}
        # stable products first: a signature points to the chain's own product
        for product in sorted(self.products.values(), key=lambda p: not p.get("stable_id")):
            self._index(product)
        self._touch()

    def _index(self, product: dict[str, Any]) -> None:
        pid = product["id"]
        retailer = product["retailer"]
        self._by_retailer.setdefault(retailer, set()).add(pid)
        for key in product.get("keys") or []:
            self._by_key.setdefault(key, set()).add(pid)
        sig = product.get("sig")
        if sig:
            self._by_sig.setdefault(f"{retailer}|{sig}", pid)
            if product.get("brand") and not _store_brand(product["brand"], retailer):
                self._by_twin.setdefault(sig, set()).add(pid)
        offer_id = (product.get("offer") or {}).get("id")
        if offer_id:
            self._by_offer[str(offer_id)] = pid

    def _unindex(self, product: dict[str, Any]) -> None:
        pid = product.get("id")
        retailer = product.get("retailer")
        if not pid or not retailer:
            return
        self._by_retailer.get(retailer, set()).discard(pid)
        for key in product.get("keys") or []:
            pids = self._by_key.get(key)
            if pids is not None:
                pids.discard(pid)
                if not pids:
                    del self._by_key[key]
        sig = product.get("sig")
        if sig:
            if self._by_sig.get(f"{retailer}|{sig}") == pid:
                del self._by_sig[f"{retailer}|{sig}"]
            twins = self._by_twin.get(sig)
            if twins is not None:
                twins.discard(pid)
                if not twins:
                    del self._by_twin[sig]
        offer_id = str((product.get("offer") or {}).get("id") or "")
        if offer_id and self._by_offer.get(offer_id) == pid:
            del self._by_offer[offer_id]

    # -- lookups ------------------------------------------------------------------

    def resolve(self, pid: Any) -> str | None:
        """The current id of a product id (also an old id before the stable id)."""
        if not pid:
            return None
        pid = str(pid)
        if pid in self.products:
            return pid
        alias = self.aliases.get(pid)
        return alias if alias in self.products else None

    def get(self, pid: Any) -> dict[str, Any] | None:
        """A product by id (None if unknown)."""
        resolved = self.resolve(pid)
        return self.products.get(resolved) if resolved else None

    def by_sig(self, retailer: str, sig: str) -> dict[str, Any] | None:
        """The product of a chain with this signature."""
        return self.get(self._by_sig.get(f"{retailer}|{sig}"))

    def by_offer(self, offer_id: Any) -> dict[str, Any] | None:
        """The product whose current offer has this id."""
        return self.get(self._by_offer.get(str(offer_id or "")))

    def by_key(self, key: str, retailers: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Products of an ingredient key (optionally only of these retailers)."""
        wanted = set(retailers) if retailers is not None else None
        return [
            product
            for pid in sorted(self._by_key.get(key) or ())
            if (product := self.products.get(pid)) is not None
            and (wanted is None or product["retailer"] in wanted)
        ]

    def memo(self, day: date) -> dict[Any, Any]:
        """A cache that lives until the products change or the day changes."""
        ident = (self.revision, day.isoformat())
        if self._price_memo is None or self._price_memo[0] != ident:
            self._price_memo = (ident, {})
        return self._price_memo[1]

    def by_retailer(self, retailer: str) -> list[dict[str, Any]]:
        """All products of a chain."""
        return [self.products[pid] for pid in sorted(self._by_retailer.get(retailer) or ())]

    def retailers(self) -> list[str]:
        """Chains with products."""
        return sorted(r for r, pids in self._by_retailer.items() if pids)

    def twins(self, pid: Any) -> list[dict[str, Any]]:
        """The same branded product at other chains (never for a chain's own brand)."""
        product = self.get(pid)
        if product is None or not product.get("sig") or not product.get("brand"):
            return []
        if is_store_brand(product["brand"], product["retailer"]):
            return []
        return [
            other
            for other_id in sorted(self._by_twin.get(product["sig"]) or ())
            if other_id != product["id"]
            and (other := self.products.get(other_id)) is not None
            and other["retailer"] != product["retailer"]
        ]

    def article_ids(self, pid: Any) -> frozenset[str]:
        """Every id an article has: its own, the old ones (aliases) and those of its twins –
        what of the stock is this article (1.11). Empty for an unknown product."""
        product = self.get(pid)
        if product is None:
            return frozenset()
        ids = {product["id"], *(twin["id"] for twin in self.twins(product["id"]))}
        ids.update(old for old, new in self.aliases.items() if new in ids)
        return frozenset(ids)

    def line_offers(self, pid: Any) -> list[dict[str, Any]]:
        """Products with an offer of an article's whole brand line (1.11): "Dr. Oetker Bistro
        Baguette, versch. Sorten, 250 g" covers "Dr. Oetker Bistro Baguette Salami 250g" –
        the same brand (never a chain's own; without a brand the one in front of the name),
        every word of it names the article, too, and about the same pack. The article itself
        and its twins are left out; cached until the products change."""
        product = self.get(pid)
        if product is None:
            return []
        if self._line_memo is None or self._line_memo[0] != self.revision:
            brands: dict[str, list[dict[str, Any]]] = {}
            unnamed: list[dict[str, Any]] = []
            for other in self.products.values():
                brand = _real_brand(str(other.get("brand") or ""))
                if not brand:
                    if other.get("offer") and not other.get("brand"):
                        unnamed.append(other)
                elif not _store_brand(brand, other["retailer"]):
                    lines = brands.setdefault(brand, [])
                    if other.get("offer"):
                        lines.append(other)
            for other in unnamed:
                name = str(other.get("name") or "")
                brand = brand_in_title(name, brands)
                if brand and not _store_brand(fold(name), other["retailer"]):
                    brands[brand].append(other)
            self._line_memo = (self.revision, brands, {})
        _revision, brands, known = self._line_memo
        found = known.get(product["id"])
        if found is None:
            brand = _real_brand(str(product.get("brand") or ""))
            name = f" {fold(str(product.get('name') or ''))} "
            named = [brand] if brand else [b for b in brands if f" {b} " in name]
            if _store_brand(brand or name.strip(), product["retailer"]):
                named = []
            found = known[product["id"]] = [
                other
                for own in named
                for other in brands.get(own, ())
                if other["id"] != product["id"] and _covers(other, product, own)
            ]
        return found

    def favorite_ids(self) -> set[str]:
        """Products that are someone's ⭐."""
        return {pid for pid in self.favorites.values() if pid in self.products}

    def pick_ids(self, kind: str | None = None) -> set[str]:
        """Products in the picks (of one kind)."""
        return {
            entry[0]
            for entries in self.picks.values()
            for entry in entries
            if kind is None or entry[3] == kind
        }

    def bought_ids(self) -> set[str]:
        """Products bought (a receipt or ticked off on the shopping list)."""
        found = self.pick_ids(PICK_BOUGHT)
        found |= {
            pid for pid, p in self.products.items() if SOURCE_RECEIPT in (p.get("sources") or [])
        }
        return found

    def search_text(self) -> dict[str, str]:
        """{pid: folded brand, name, description and keys} (cached per revision)."""
        if self._text_memo is not None and self._text_memo[0] == self.revision:
            return self._text_memo[1]
        texts = {
            pid: fold(
                " ".join(
                    (
                        str(p.get("brand") or ""),
                        str(p.get("name") or ""),
                        str(p.get("description") or ""),
                        " ".join(p.get("keys") or []),
                    )
                )
            )
            for pid, p in self.products.items()
        }
        self._text_memo = (self.revision, texts)
        return texts

    # -- changes ------------------------------------------------------------------

    def find_or_create(
        self, retailer: str, stable: str | None, sig: str
    ) -> tuple[dict[str, Any], bool]:
        """(product, created) for a chain's stable id or signature. A signature product
        becomes the stable product when the stable id shows up (not an own product)."""
        if stable:
            pid = f"{retailer}:{stable}"
            product = self.get(pid)
            if product is not None:
                return product, False
            other = self.by_sig(retailer, sig)
            if other is not None and not other.get("stable_id") and not other.get("manual"):
                self.rename(other["id"], pid)
                other["stable_id"] = stable
                return other, False
            return {"id": pid, "stable_id": stable}, True
        product = self.by_sig(retailer, sig)
        if product is not None:
            return product, False
        number = 0
        while True:
            text = sig if not number else f"{sig}#{number}"
            digest = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:10]
            pid = f"{retailer}:s{digest}"
            if pid not in self.products and pid not in self.aliases:
                return {"id": pid}, True
            number += 1

    def upsert(self, product: dict[str, Any]) -> None:
        """Store a product as it is (indexes updated); products.ingest_*() and
        save_manual() merge new prices into a product instead."""
        old = self.products.get(product["id"])
        if old is not None:
            self._unindex(old)
        self.products[product["id"]] = product
        self._index(product)
        self._touch()

    def rename(self, old: str, new: str) -> None:
        """Give a product a new id (its favourites, picks and an alias follow)."""
        product = self.products.pop(old, None)
        if product is None or new in self.products:
            if product is not None:
                self.products[old] = product
            return
        self._unindex(product)
        product["id"] = new
        self.products[new] = product
        self._index(product)
        for alias, target in list(self.aliases.items()):
            if target == old:
                self.aliases[alias] = new
        self.aliases[old] = new
        while len(self.aliases) > MAX_ALIASES:
            del self.aliases[next(iter(self.aliases))]
        for key, pid in list(self.favorites.items()):
            if pid == old:
                self.favorites[key] = new
        for entries in self.picks.values():
            for entry in entries:
                if entry[0] == old:
                    entry[0] = new
        self._touch()

    def remove(self, pid: Any) -> dict[str, Any] | None:
        """Delete a product (its favourites, picks and aliases go too)."""
        resolved = self.resolve(pid)
        product = self.products.pop(resolved, None) if resolved else None
        if product is None:
            return None
        self._unindex(product)
        for key, fav in list(self.favorites.items()):
            if fav == resolved:
                del self.favorites[key]
        for key, entries in list(self.picks.items()):
            kept = [e for e in entries if e[0] != resolved]
            if kept:
                self.picks[key] = kept
            else:
                del self.picks[key]
        for alias, target in list(self.aliases.items()):
            if target == resolved:
                del self.aliases[alias]
        self._touch()
        return product

    def prune(self, today: date, protected: Iterable[str] = ()) -> int:
        """Drop ended offers and products nobody needs (see the module doc). Returns the
        number of products removed."""
        iso = today.isoformat()
        cutoff = (today - timedelta(days=KEEP_DAYS)).isoformat()
        keep = {self.resolve(p) for p in protected} | self.favorite_ids() | self.pick_ids()
        changed = False
        for product in self.products.values():
            offer = product.get("offer")
            if offer and (offer.get("valid_to") or "9999") < iso:
                self._unindex(product)
                del product["offer"]
                self._index(product)
                changed = True
        removed: list[str] = []
        for pid, product in self.products.items():
            if pid in keep or product.get("manual"):
                continue
            if product.get("offer"):
                continue  # a valid (or announced) offer
            if (product.get("last_seen") or "") < cutoff:
                removed.append(pid)
        for pid in removed:
            self.remove(pid)
        over = len(self.products) - MAX_PRODUCTS
        if over > 0:
            candidates = [
                p for pid, p in self.products.items() if pid not in keep and not p.get("manual")
            ]
            candidates.sort(
                key=lambda p: (
                    bool(p.get("offer")),
                    p.get("last_seen") or "",
                    p.get("first_seen") or "",
                    p["id"],
                )
            )
            for product in candidates[:over]:
                self.remove(product["id"])
                removed.append(product["id"])
        for key, pid in list(self.favorites.items()):
            if pid not in self.products:
                del self.favorites[key]
        for key, seen in list(self.dropped.items()):
            if seen < cutoff:
                del self.dropped[key]
                changed = True
        if changed or removed:
            self._touch()
        return len(removed)


def _store_of(manager: Any) -> ProductStore | None:
    store = getattr(manager, "products", None)
    return store if isinstance(store, ProductStore) else None


# ----------------------------------------------------------------------
# Changing a product
# ----------------------------------------------------------------------


def _add_history(product: dict[str, Any], iso: str, price: float, kind: str) -> None:
    """A price in the history (≤ HISTORY_MAX): a new price, or the same price again after
    HISTORY_INTERVAL_DAYS; a new price of the same day replaces that day's."""
    history = [h for h in product.get("history") or [] if isinstance(h, list) and len(h) == 3]
    same = [h for h in history if h[2] == kind]
    last = same[-1] if same else None
    if last is not None:
        if last[0] == iso and last[1] == price:
            return
        last_day, this_day = _parse_day(last[0]), _parse_day(iso)
        if (
            last[1] == price
            and last_day is not None
            and this_day is not None
            and abs((this_day - last_day).days) < HISTORY_INTERVAL_DAYS
        ):
            return
        if last[0] == iso:
            history.remove(last)
    history.append([iso, price, kind])
    history.sort(key=lambda h: h[0])
    product["history"] = history[-HISTORY_MAX:]


def _set_regular(product: dict[str, Any], price: float, source: str, iso: str) -> bool:
    """Set the regular price unless a fresh one of a more trusted source or a newer one is
    known (a receipt of a later day is newer than a typed price, as in the price book).
    Returns True if set."""
    current = product.get("regular")
    if current and current.get("price") is not None:
        day = _parse_day(iso) or dt_util.now().date()
        fresh = _regular_fresh(current, day)
        if fresh and iso < str(current.get("seen") or ""):
            return False  # older information
        paid = source == SOURCE_RECEIPT and iso > str(current.get("seen") or "")
        rank = _REGULAR_RANK.get(source, 0)
        if fresh and not paid and rank < _REGULAR_RANK.get(current.get("source"), 0):
            return False
    product["regular"] = {"price": price, "source": source, "seen": iso}
    _add_history(product, iso, price, "r")
    return True


def _offer_better(current: dict[str, Any] | None, new: dict[str, Any], iso: str) -> bool:
    if not current or current.get("price") is None:
        return True
    if (current.get("valid_to") or "9999") < iso:
        return True
    current_now = (current.get("valid_from") or "") <= iso
    new_now = _offer_now(new, iso)
    if new_now != current_now:
        return new_now
    return float(new["price"]) <= float(current["price"])


def _set_offer(product: dict[str, Any], offer: dict[str, Any], iso: str) -> None:
    current = product.get("offer")
    if current and offer.get("id") and current.get("id") == offer.get("id"):
        merged = {**current, **offer}
        for field in ("zip_codes", "branch_ids"):
            values = list(current.get(field) or [])
            values += [v for v in offer.get(field) or [] if v not in values]
            if values:
                merged[field] = values
        product["offer"] = merged
    elif _offer_better(current, offer, iso):
        product["offer"] = offer
    else:
        return
    _add_history(product, str(offer.get("valid_from") or iso)[:10], float(offer["price"]), "o")


def _merge_keys(product: dict[str, Any], keys: Iterable[str]) -> None:
    """New keys first, then the product's own; keys the AI or the user took away
    (keys_off) are not added again."""
    off = set(product.get("keys_off") or ())
    merged: list[str] = []
    for key in [*(k for k in keys if k not in off), *(product.get("keys") or [])]:
        key = str(key or "").strip()
        if key and key not in merged:
            merged.append(key)
    product["keys"] = merged[:MAX_KEYS]


def _add_source(product: dict[str, Any], source: str) -> None:
    sources = [s for s in product.get("sources") or [] if s != source]
    sources.append(source)
    product["sources"] = sources[-MAX_SOURCES:]


def _upsert(
    store: ProductStore,
    day: date,
    *,
    retailer: str,
    name: str,
    source: str,
    brand: str = "",
    pack: tuple[float, str] | None = None,
    stable: str | None = None,
    keys: Iterable[str] = (),
    kind: str | None = None,
    category: str | None = None,
    image: Any = None,
    description: str | None = None,
    deposit: Any = None,
    unit: tuple[float, str] | None = None,
    regular: tuple[float, str] | None = None,
    offer: dict[str, Any] | None = None,
    history: tuple[float, str] | None = None,
    manual: bool = False,
    own_name: bool = False,
    pid: str | None = None,
) -> dict[str, Any] | None:
    """Create or update a product (see the module doc for its identity).

    own_name: the name, brand and pack of this source win (the chain's online shop, an own
    product); otherwise they only fill gaps. manual: an own product (never pruned, its
    image and brand may be cleared). pid: update exactly this product."""
    name = " ".join(str(name or "").split())[:NAME_MAX]
    if not name or not retailer:
        return None
    brand = " ".join(str(brand or "").split())[:60]
    pack = _valid_pack(pack) or _valid_pack(split_pack(name)[1])
    keys = [k for k in keys if k]
    iso = day.isoformat()
    sig = signature(name, brand, pack)
    if not manual and pid is None and store.is_dropped(retailer, sig):
        return None  # the AI sorted it out (non-food)
    product: dict[str, Any] | None = store.get(pid) if pid else None
    created = False
    if product is None:
        product, created = store.find_or_create(retailer, stable, sig)
    store._unindex(product)
    if created:
        product.update(
            {
                "retailer": retailer,
                "name": name,
                "brand": brand,
                "keys": [],
                "sources": [],
                "history": [],
                "first_seen": iso,
                "last_seen": iso,
            }
        )
    elif own_name or manual:
        product["name"] = name
    if brand and (own_name or manual or not product.get("brand")):
        product["brand"] = brand
    elif manual and not brand:
        product["brand"] = ""
    if pack is not None and (own_name or manual or product_pack(product) is None):
        product["pack_amount"], product["pack_unit"] = pack
    if stable and not product.get("stable_id") and product["id"] == f"{retailer}:{stable}":
        product["stable_id"] = stable
    locked = _locked(product)
    if manual or checked_by(product) != CHECK_USER:
        _merge_keys(product, keys)  # what the user sorted stays (an own product he edits)
    if kind and not locked and (manual or product.get("kind") in (None, KIND_UNKNOWN)):
        product["kind"] = kind
    elif not product.get("kind"):
        product["kind"] = (
            classify_offer(product["name"], description or "", retailer) or KIND_UNKNOWN
        )
    if category in CATEGORY_ORDER and (manual or not product.get("category")):
        product["category"] = category
    if not product.get("category") or (product["category"] == "Sonstiges" and not locked):
        # the aisle of its ingredient (cached) when the name ends with it ("Bergland
        # Butter", not "Butterkekse"), else of its name
        guessed = "Sonstiges"
        if product.get("keys"):
            last = str(product["keys"][0]).split()[-1]
            if any(word.endswith(last) for word in fold(product["name"]).split()):
                guessed = _key_category(product["keys"][0])
        if guessed == "Sonstiges":
            guessed = guess_category(product["name"])
        product["category"] = guessed
    if (
        product.get("kind") in _KIND_AISLES
        and not locked
        and not (manual and category in CATEGORY_ORDER)
    ):
        # a drugstore / household product is in its aisle ("Kräuter-Shampoo" is no herb)
        drinks = product["kind"] == KIND_DRINKS
        if (drinks and product["category"] == "Sonstiges") or (
            not drinks and product["category"] not in NONFOOD_CATEGORIES
        ):
            product["category"] = _KIND_AISLES[product["kind"]]
    if (url := _image(image)) is not None:
        product["image"] = url
    elif manual and image is not None and not str(image).strip():
        product.pop("image", None)
    if description:
        product["description"] = " ".join(str(description).split())[:DESCRIPTION_MAX]
    if (deposit_value := _price(deposit)) is not None:
        product["deposit"] = deposit_value
    if unit is not None:
        try:
            product["unit_price"] = round(float(unit[0]), 6)
            product["base_unit"] = str(unit[1])
        except (TypeError, ValueError, IndexError):
            pass
    if regular is not None:
        _set_regular(product, regular[0], regular[1], iso)
    if offer is not None:
        _set_offer(product, offer, iso)
    if history is not None:
        _add_history(product, iso, history[0], history[1])
    if manual:
        product["manual"] = True
    if not product.get("checked") and product.get("kind") not in (None, KIND_UNKNOWN):
        product["checked"] = {"by": CHECK_RULE, "at": iso}
    _add_source(product, source)
    if iso > str(product.get("last_seen") or ""):
        product["last_seen"] = iso
    if iso < str(product.get("first_seen") or "9999"):
        product["first_seen"] = iso
    final_pack = product_pack(product)
    if product["name"] != name or (product.get("brand") or "") != brand or final_pack != pack:
        sig = signature(product["name"], product.get("brand") or "", final_pack)
    product["sig"] = sig
    store.products[product["id"]] = product
    store._index(product)
    store._touch()
    return product


# ----------------------------------------------------------------------
# Ingest (no requests: what the other sources fetched anyway)
# ----------------------------------------------------------------------


def _regular_source(source: str, retailer: str) -> str:
    """Source of the regular price an offer shows (its struck / normal price)."""
    if source in ("aldi_weekly", ALDI_ONLINE) and retailer == ALDI_SUED:
        return ALDI_ONLINE
    if source == REWE_ONLINE and retailer == "rewe":
        return REWE_ONLINE
    return SOURCE_LEAFLET


def ingest_offer(
    manager: EssensplanerManager, offer: dict[str, Any], day: date | None = None
) -> dict[str, Any] | None:
    """Store one offer (catalog, saved, live leaflet or reduced shop offer) as the offer
    of its product. Online-only, ended and non-food offers are left out (also products the
    AI sorted out); one of unknown kind is stored unsorted. Returns the product (None if
    not stored)."""
    store = _store_of(manager)
    if store is None or not isinstance(offer, dict) or offer.get("online_only"):
        return None
    price = _price(offer.get("price"))
    name = str(offer.get("product") or offer.get("title") or "").strip()
    if price is None or not name:
        return None
    day = day or manager.today()
    iso = day.isoformat()
    valid_to = str(offer.get("valid_to") or "")[:10] or None
    if valid_to and valid_to < iso:
        return None
    retailer = (
        offer.get("retailer")
        or retailer_for_store_id(offer.get("store_id"))
        or manager.offer_retailer(offer)
    )
    if not retailer:
        return None
    keys = [str(k) for k in offer.get("keys") or [] if k]
    description = str(offer.get("description") or "")
    categories = offer.get("categories") or ([offer["category"]] if offer.get("category") else None)
    kind = offer.get("kind") or classify_offer(name, description, retailer, categories)
    if kind == KIND_NONFOOD or kind not in STORED_KINDS:
        return None  # 1.5.1: an unknown kind is stored ("unsorted"), non-food never
    source = str(offer.get("source") or "offer")
    reference = _reference(offer)
    branch_ids = (
        offer.get("branch_ids")
        or offer.get("branches")
        or ([offer["branch_id"]] if offer.get("branch_id") else None)
    )
    info: dict[str, Any] = {
        "price": price,
        "id": str(offer.get("id") or f"{retailer}:{fold(name)}"),
        "source": source,
        "valid_from": str(offer.get("valid_from") or "")[:10] or None,
        "valid_to": valid_to,
        "zip_codes": list(offer.get("zip_codes") or []) or None,
        "branch_ids": list(branch_ids or []) or None,
        "loyalty": bool(offer.get("loyalty")) or None,
        "loyalty_note": offer.get("loyalty_note") or None,
        "app_price": _price(offer.get("app_price")),
    }
    unit = None
    if offer.get("unit_price") and offer.get("base_unit"):
        unit = (float(offer["unit_price"]), str(offer["base_unit"]))
    return _upsert(
        store,
        day,
        retailer=retailer,
        name=name,
        source=source,
        brand=str(offer.get("brand") or ""),
        pack=offer_pack(offer),
        stable=stable_id(offer, retailer),
        keys=keys,
        kind=kind,
        image=offer.get("image"),
        description=description,
        deposit=offer.get("deposit"),
        unit=unit,
        regular=(reference, _regular_source(source, retailer)) if reference else None,
        offer={k: v for k, v in info.items() if v is not None},
        own_name=source in SHOP_SOURCES,
    )


async def async_ingest_offers(
    manager: EssensplanerManager, offers: Iterable[dict[str, Any]], day: date | None = None
) -> int:
    """Store offers in chunks of INGEST_CHUNK (yielding to the event loop in between), then
    prune. Returns how many were stored."""
    store = _store_of(manager)
    offers = list(offers)
    if store is None or not offers:
        return 0
    day = day or manager.today()
    count = 0
    async with store.lock:
        for position, offer in enumerate(offers):
            if position and position % INGEST_CHUNK == 0:
                await asyncio.sleep(0)
                if manager.unloaded or store.unloaded:
                    return count
            if ingest_offer(manager, offer, day) is not None:
                count += 1
        if count:
            prune_products(manager, day)
            store.save_later()
    return count


async def async_ingest_safe(manager: EssensplanerManager, offers: list[dict[str, Any]]) -> int:
    """async_ingest_offers() that never fails the caller (a refresh)."""
    try:
        return await async_ingest_offers(manager, offers)
    except Exception:
        _LOGGER.exception("Storing products failed")
        return 0


def schedule_ingest(manager: EssensplanerManager, offers: list[dict[str, Any]]) -> None:
    """Store offers soon in the background (e.g. the EDEKA list stored by its refresh)."""
    store = _store_of(manager)
    if store is None or store.unloaded or manager.unloaded or not offers:
        return
    manager.entry.async_create_background_task(
        manager.hass, async_ingest_safe(manager, list(offers)), "essensplaner_products_ingest"
    )


def ingest_shop_products(
    manager: EssensplanerManager,
    retailer: str,
    products: list[dict[str, Any]],
    key: str,
    source: str,
    limit: int = SHOP_LIMIT,
) -> int:
    """Store the products of an online shop search (REWE online prices, ALDI SÜD) that fit
    the searched ingredient (online_prices.search_hit): their shop price as regular
    price, a reduction as offer until the end of the leaflet week. Returns the count."""
    store = _store_of(manager)
    if store is None or not key or not retailer:
        return 0
    day = manager.today()
    count = 0
    for product in products:
        if count >= limit:
            break
        if not isinstance(product, dict) or product.get("online_only"):
            continue
        name = str(product.get("product") or product.get("title") or "").strip()
        if not name or not search_hit(name, key):
            continue
        # 1.11: a "Bistro Baguette" found for "Baguette" is an ingredient of its own
        own_key = key if same_food(key, name) else manager.variant_key(split_pack(name)[0])
        if _ingest_shop_product(store, day, retailer, product, [own_key], source) is not None:
            count += 1
    if count:
        if len(store.products) > MAX_PRODUCTS:
            prune_products(manager, day)
        store.save_later()
    return count


def _ingest_shop_product(
    store: ProductStore,
    day: date,
    retailer: str,
    product: dict[str, Any],
    keys: list[str],
    source: str,
) -> dict[str, Any] | None:
    """Store one product of an online shop (ingest_shop_products()); None: not stored."""
    name = str(product.get("product") or product.get("title") or "").strip()
    price = _price(product.get("price"))
    if not name or price is None:
        return None
    kind = classify_offer(name, "", retailer, product.get("categories"))
    if kind == KIND_NONFOOD:
        return None
    regular = _price(learn_price(product)) or price
    offer = None
    if regular > price:
        offer = {
            "price": price,
            "id": str(product.get("id") or f"{retailer}:{fold(name)}"),
            "source": source,
            "valid_from": day.isoformat(),
            "valid_to": leaflet_week_end(day).isoformat(),
        }
    unit = None
    if product.get("unit_price") and product.get("base_unit"):
        unit = (float(product["unit_price"]), str(product["base_unit"]))
    return _upsert(
        store,
        day,
        retailer=retailer,
        name=name,
        source=source,
        brand=str(product.get("brand") or ""),
        pack=offer_pack(product),
        stable=stable_id(product, retailer),
        keys=keys,
        kind=kind,
        image=product.get("image"),
        description=None,
        deposit=product.get("deposit"),
        unit=unit,
        regular=(regular, source if source in REGULAR_SOURCES else SOURCE_LEAFLET),
        offer=offer,
        own_name=True,
    )


def linked_articles(manager: EssensplanerManager, retailer: str) -> list[dict[str, Any]]:
    """The products of a chain that recipes are made with (product_id of an ingredient),
    also of recipes on trial and of those that wait for approval (1.11)."""
    store = _store_of(manager)
    if store is None:
        return []
    found: dict[str, dict[str, Any]] = {}
    trials = getattr(manager, "trial_recipes", None) or {}
    waiting = getattr(manager, "review_recipes", None) or {}
    for recipe in (*manager.recipes.values(), *trials.values(), *waiting.values()):
        for ingredient in recipe.get("ingredients") or []:
            pid = ingredient.get("product_id") if isinstance(ingredient, dict) else None
            product = store.get(pid) if pid else None
            if product is not None and product["retailer"] == retailer:
                found[product["id"]] = product
    return list(found.values())


def ingest_article(
    manager: EssensplanerManager,
    retailer: str,
    pid: str,
    products: list[dict[str, Any]],
    source: str,
) -> dict[str, Any] | None:
    """The search for an article by its own name (1.11, OnlinePriceSource): its price from the
    results – only this very product (the chain's id of it, else the same signature), never
    one with a similar name. Returns the found product of the search, None when it is not
    among them (then its price stays as it is)."""
    store = _store_of(manager)
    known = store.get(pid) if store is not None else None
    if store is None or known is None:
        return None

    def same(product: dict[str, Any], by_id: bool) -> bool:
        if by_id:
            stable = stable_id(product, retailer)
            return bool(stable) and store.resolve(f"{retailer}:{stable}") == known["id"]
        name = str(product.get("product") or product.get("title") or "")
        pack = _valid_pack(offer_pack(product)) or _valid_pack(split_pack(name)[1])
        return signature(name, str(product.get("brand") or ""), pack) == known.get("sig")

    found = [p for p in products if isinstance(p, dict) and not p.get("online_only")]
    hit = next((p for by_id in (True, False) for p in found if same(p, by_id)), None)
    if hit is None:
        return None
    day = manager.today()
    if _ingest_shop_product(store, day, retailer, hit, list(known["keys"]), source) is None:
        return None
    store.save_later()
    return hit


def ingest_live_results(
    manager: EssensplanerManager, offers: list[dict[str, Any]], key: str
) -> int:
    """The shop hits (REWE / ALDI SÜD) of a live article search, ≤ LIVE_LIMIT per chain;
    marktguru hits are only stored when one is picked (product_for_offer())."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for offer in offers:
        source = str(offer.get("source") or "")
        retailer = offer.get("retailer") or SHOP_SOURCES.get(source)
        if source in SHOP_SOURCES and retailer:
            groups.setdefault((retailer, source), []).append(offer)
    count = 0
    for (retailer, source), items in groups.items():
        count += ingest_shop_products(manager, retailer, items, key, source, LIVE_LIMIT)
    return count


def _receipt_match(
    store: ProductStore,
    retailer: str,
    key: str,
    price: float,
    pack: tuple[float, str] | None,
    name: str = "",
) -> dict[str, Any] | None:
    """The product of the chain with this key whose price is within RECEIPT_TOLERANCE of
    the receipt price (per g / ml / piece when both packs are known), closest first – 1.11:
    never a ready dish for the line (name) of an ingredient, nor the other way round."""
    best: tuple[float, dict[str, Any]] | None = None
    for product in store.by_key(key, [retailer]):
        if not same_food(name or key, product_title(product)):
            continue
        regular = product.get("regular") or {}
        offer = product.get("offer") or {}
        reference = _price(regular.get("price")) or _price(offer.get("price"))
        if reference is None:
            history = product.get("history") or []
            reference = _price(history[-1][1]) if history else None
        if reference is None:
            continue
        mine, theirs = price, reference
        other = product_pack(product)
        if pack is not None and other is not None:
            a_amount, a_unit = to_pricing_base(pack[0], pack[1])
            b_amount, b_unit = to_pricing_base(other[0], other[1])
            if a_amount and b_amount and (a_unit == b_unit or {a_unit, b_unit} <= {"g", "ml"}):
                mine, theirs = price / a_amount, reference / b_amount
        diff = abs(mine - theirs) / theirs if theirs else 1.0
        if diff <= RECEIPT_TOLERANCE and (best is None or diff < best[0]):
            best = (diff, product)
    return best[1] if best else None


def ingest_receipt(
    manager: EssensplanerManager, receipt: dict[str, Any], record: bool = True
) -> list[str]:
    """Link the saved lines of a receipt to products: the known article of the chain that
    ready food means (1.11, receipts.ArticleFinder), a product with the same ingredient key
    and a price within ±15 % gets the receipt price (regular, or an offer price only into
    the history), else a receipt product is created. Each one gets a "bought" pick (record).
    Returns the product ids."""
    from .receipts import ArticleFinder, own_price  # the receipts call this module

    store = _store_of(manager)
    retailer = str(receipt.get("retailer") or "")
    if store is None or not retailer:
        return []
    day = _parse_day(receipt.get("date")) or manager.today()
    finder = ArticleFinder(manager, retailer)
    linked: list[str] = []
    for item in receipt.get("items") or []:
        if not isinstance(item, dict) or not item.get("key"):
            continue
        if item.get("status") not in ("saved", "kept", "offer"):
            continue
        price = own_price(item)
        if price is None:
            continue
        value, amount, unit = price
        key = str(item["key"])
        pack = _valid_pack((amount, unit))
        offer_line = item.get("status") == "offer"
        name = str(item.get("product") or item.get("name") or "")
        match = finder.find_item(item)
        if match is None and dish_of(name) is None:
            # (a ready dish is only the one it is called: no pizza for another one)
            match = _receipt_match(store, retailer, key, value, pack, name)
        if match is None and classify_offer(name, "", retailer) == KIND_NONFOOD:
            continue
        if match is not None and not same_food(key, product_title(match)):
            key = finder.key_of(match)  # typed as "Baguette": the article is no baguette
        product = _upsert(
            store,
            day,
            retailer=retailer,
            name=str(match["name"]) if match else name,
            source=SOURCE_RECEIPT,
            pack=None if match else pack,
            keys=[key],
            description=None if match else str(item.get("name") or ""),
            regular=None if offer_line else (value, SOURCE_RECEIPT),
            history=(value, "o") if offer_line else None,
            pid=match["id"] if match else None,
        )
        if product is None:
            continue
        linked.append(product["id"])
        if record:
            record_pick(manager, key, product["id"], PICK_BOUGHT, day, save=False)
    if linked:
        store.save_later()
    return linked


def _seed_learned(manager: EssensplanerManager, today: date) -> int:
    """The REWE / ALDI SÜD shop prices learned before 1.5 (with their product id)."""
    store = _store_of(manager)
    if store is None:
        return 0
    count = 0
    for retailer, bucket in manager.store_prices_learned.items():
        if retailer not in ("rewe", ALDI_SUED) or not isinstance(bucket, dict):
            continue
        for key, item in bucket.items():
            if not isinstance(item, dict) or not item.get("ref"):
                continue
            source = item.get("source")
            if source not in SHOP_SOURCES or SHOP_SOURCES[source] != retailer:
                continue
            seen = _parse_day(item.get("seen")) or today
            price = _price(item.get("price"))
            if price is None or (today - seen).days > REGULAR_STALE_DAYS:
                continue
            try:
                pack = (float(item.get("amount") or 0), str(item.get("unit") or ""))
            except (TypeError, ValueError):
                pack = None
            if _upsert(
                store,
                seen,
                retailer=retailer,
                name=str(item.get("name") or key),
                source=source,
                pack=pack,
                stable=str(item["ref"]),
                keys=[key],
                regular=(price, source),
            ):
                count += 1
    return count


async def async_seed(manager: EssensplanerManager) -> int:
    """Fill a new product database once (flag "seeded"): the current offers of the offer
    catalog and the own offers, the REWE / ALDI SÜD shop prices with their product id,
    the receipts of the last SEED_RECEIPT_DAYS days and the offers picked onto the open
    shopping list. Returns the number of products stored."""
    from .catalog import own_offers  # imports the mixins

    store = _store_of(manager)
    if store is None or store.data.get("seeded"):
        return 0
    today = manager.today()
    offers: list[dict[str, Any]] = [*manager.catalog.current_offers(today)]
    offers += own_offers(manager, today)
    count = await async_ingest_offers(manager, offers, today)
    if manager.unloaded or store.unloaded:
        return count
    # the offers picked onto the open shopping list (a live leaflet offer is only kept
    # there): the item remembers its product
    linked = False
    for item in manager.shopping:
        chosen = item.get("chosen") if item.get("status") != "completed" else None
        if not isinstance(chosen, dict) or chosen.get("product_id"):
            continue
        offer = chosen.get("offer") if isinstance(chosen.get("offer"), dict) else None
        if offer is None and chosen.get("offer_id"):
            offer = next((o for o in manager.offers if o.get("id") == chosen["offer_id"]), None)
        if offer is None:
            continue
        pid = product_for_offer(manager, offer, item.get("key"))
        if pid is not None:
            chosen["product_id"] = pid
            linked = True
            count += 1
    if linked:
        manager._save_later()
    count += _seed_learned(manager, today)
    since = (today - timedelta(days=SEED_RECEIPT_DAYS)).isoformat()
    for receipt in manager.receipts.receipts:
        if str(receipt.get("date") or "") >= since:
            count += len(ingest_receipt(manager, receipt))
    store.data["seeded"] = True
    prune_products(manager, today)
    store._touch()
    store.save_later()
    _LOGGER.debug("Product database seeded with %d products", len(store.products))
    return count


async def async_seed_safe(manager: EssensplanerManager) -> None:
    """async_seed() that only logs a failure (background task after the start)."""
    try:
        await async_seed(manager)
    except Exception:
        _LOGGER.exception("Filling the product database failed")


# ----------------------------------------------------------------------
# Pruning
# ----------------------------------------------------------------------


def protected_ids(manager: EssensplanerManager) -> set[str]:
    """Products used by open shopping items, recipes (also waiting ones) and occasions."""
    store = _store_of(manager)
    found: set[str] = set()
    for item in manager.shopping:
        if item.get("status") == "completed":
            continue
        if (pid := product_for_item(manager, item)) is not None:
            found.add(pid)
    trials = getattr(manager, "trial_recipes", {})  # 1.9.0: a variant keeps the products too
    waiting = getattr(manager, "review_recipes", {})  # 1.11.0: and one waiting for approval
    for recipe in (*manager.recipes.values(), *trials.values(), *waiting.values()):
        for ingredient in recipe.get("ingredients") or []:
            if isinstance(ingredient, dict) and ingredient.get("product_id"):
                found.add(str(ingredient["product_id"]))
    occasions = getattr(manager, "occasions", None)
    if isinstance(occasions, dict):
        for occasion in occasions.values():
            for entry in (occasion or {}).get("items") or []:
                if isinstance(entry, dict) and entry.get("product_id"):
                    found.add(str(entry["product_id"]))
    if store is not None:
        found = {resolved for pid in found if (resolved := store.resolve(pid))}
    return found


def drop_disabled_products(manager: EssensplanerManager) -> int:
    """Forget the offers of sources the user switched off (marktguru, ALDI SÜD, EDEKA –
    like catalog.drop_disabled_sources()); a product that then has no price left and is
    no own product, ⭐, pick or in use goes. Returns the number of products removed."""
    from .catalog import disabled_sources  # imports the mixins

    store = _store_of(manager)
    if store is None:
        return 0
    off = disabled_sources(manager)
    keep = protected_ids(manager) | store.favorite_ids() | store.pick_ids()
    changed = False
    removed: list[str] = []
    for pid, product in store.products.items():
        offer = product.get("offer")
        if offer and offer.get("source") in off:
            store._unindex(product)
            del product["offer"]
            store._index(product)
            changed = True
            if (
                pid not in keep
                and not product.get("manual")
                and not product.get("regular")
                and all(s in off for s in product.get("sources") or [])
            ):
                removed.append(pid)
    for pid in removed:
        store.remove(pid)
    if changed:
        store._touch()
        store.save_later()
    return len(removed)


def prune_products(manager: EssensplanerManager, day: date | None = None) -> int:
    """Prune the product database (daily and after an ingest); saved soon if it changed."""
    store = _store_of(manager)
    if store is None:
        return 0
    before = store.revision
    removed = store.prune(day or manager.today(), protected_ids(manager))
    if store.revision != before:
        store.save_later()
    return removed


# ----------------------------------------------------------------------
# Picks and favourites
# ----------------------------------------------------------------------


def record_pick(
    manager: EssensplanerManager,
    key: str | None,
    pid: str | None,
    kind: str = PICK_PICKED,
    day: date | None = None,
    save: bool = True,
) -> bool:
    """Remember that a product was picked (search, offer) or bought (receipt, ticked off)
    for an ingredient (≤ MAX_PICKS per ingredient, most used first)."""
    store = _store_of(manager)
    product = store.get(pid) if store is not None else None
    if store is None or product is None or not key or kind not in PICK_KINDS:
        return False
    pid = product["id"]
    iso = (day or manager.today()).isoformat()
    entries = [list(e) for e in store.picks.get(key) or []]
    entry = next((e for e in entries if e[0] == pid), None)
    if entry is None:
        entries.append([pid, 1, iso, kind])
    else:
        entry[1] = int(entry[1]) + 1
        entry[2] = max(str(entry[2]), iso)
        entry[3] = PICK_BOUGHT if PICK_BOUGHT in (entry[3], kind) else kind
    entries.sort(key=lambda e: (e[1], e[2]), reverse=True)
    store.picks[key] = entries[:MAX_PICKS]
    store._touch()
    if save:
        store.save_later()
    return True


def _error(key: str, **placeholders: Any) -> Exception:
    from .manager import _error as manager_error  # avoid an import cycle

    return manager_error(key, **placeholders)


def require_product(manager: EssensplanerManager, pid: Any) -> dict[str, Any]:
    """A product by id or the error product_not_found."""
    store = _store_of(manager)
    product = store.get(pid) if store is not None else None
    if product is None:
        raise _error("product_not_found", id=str(pid or ""))
    return product


def _favorite_key(product: dict[str, Any], key: str | None) -> str:
    if key:
        text = str(key).strip()
        if text in (product.get("keys") or []):
            return text
        return ingredient_key(text) or text
    if product.get("keys"):
        return str(product["keys"][0])
    return ingredient_key(split_pack(product["name"])[0])


def set_favorite(
    manager: EssensplanerManager, pid: Any, key: str | None = None, favorite: bool = True
) -> dict[str, Any]:
    """⭐ a product for an ingredient (its first key unless given) or take the ⭐ away
    (favorite False; without a key from every ingredient). Returns {key, product_id
    (None after removing), favorites: {key: pid}}."""
    store = _store_of(manager)
    product = require_product(manager, pid)
    assert store is not None
    pid = product["id"]
    target = _favorite_key(product, key)
    if favorite:
        store.favorites[target] = pid
        if target not in (product.get("keys") or []):
            store._unindex(product)
            _merge_keys(product, [*(product.get("keys") or []), target])
            store._index(product)
    elif key:
        if store.favorites.get(target) == pid:
            del store.favorites[target]
    else:
        for fav_key, fav in list(store.favorites.items()):
            if fav == pid:
                del store.favorites[fav_key]
    store._touch()
    store.save_later()
    return {
        "key": target,
        "product_id": pid if favorite else None,
        "favorites": dict(store.favorites),
    }


def product_for_offer(
    manager: EssensplanerManager, offer: dict[str, Any], key: str | None = None
) -> str | None:
    """The product of an offer picked for the shopping list (a live leaflet offer is
    stored now); None if it is no product to keep (online-only, non-food)."""
    store = _store_of(manager)
    if store is None or not isinstance(offer, dict):
        return None
    found = store.by_offer(offer.get("id"))
    if found is not None:
        return found["id"]
    keys = list(offer.get("keys") or []) or ([key] if key else [])
    product = ingest_offer(manager, {**offer, "keys": keys})
    if product is None:
        return None
    store.save_later()
    return product["id"]


def product_for_item(manager: EssensplanerManager, item: dict[str, Any]) -> str | None:
    """The product of a shopping item: its product, the product of its picked price or
    offer, else of the offer it is priced with."""
    store = _store_of(manager)
    if store is None:
        return None
    product = item.get("product") if isinstance(item.get("product"), dict) else {}
    chosen = item.get("chosen") if isinstance(item.get("chosen"), dict) else {}
    for pid in (item.get("product_id"), product.get("id"), chosen.get("product_id")):
        if (resolved := store.resolve(pid)) is not None:
            return resolved
    offer = item.get("offer") if isinstance(item.get("offer"), dict) else {}
    for offer_id in (chosen.get("offer_id"), offer.get("id")):
        if offer_id and (found := store.by_offer(offer_id)) is not None:
            return found["id"]
    return None


def product_for_hit(
    manager: EssensplanerManager, offer: dict[str, Any], retailer: str | None = None
) -> dict[str, Any] | None:
    """The stored product of a search hit / offer: by its offer id, the chain's stable id
    (REWE product id, ALDI SÜD sku) or its signature at the chain (None if not stored)."""
    store = _store_of(manager)
    if store is None or not isinstance(offer, dict):
        return None
    if offer.get("id") and (found := store.by_offer(offer["id"])) is not None:
        return found
    retailer = (
        offer.get("retailer")
        or retailer_for_store_id(offer.get("store_id"))
        or SHOP_SOURCES.get(str(offer.get("source") or ""))
        or retailer
    )
    if not retailer:
        return None
    stable = stable_id(offer, retailer)
    if stable and (found := store.get(f"{retailer}:{stable}")) is not None:
        return found
    name = str(offer.get("product") or offer.get("title") or "").strip()
    if not name:
        return None
    pack = _valid_pack(offer_pack(offer)) or _valid_pack(split_pack(name)[1])
    return store.by_sig(retailer, signature(name, str(offer.get("brand") or ""), pack))


def offer_article(manager: EssensplanerManager, offer: dict[str, Any]) -> str | None:
    """The id of the stored product the card of an offer opens (None: it is no product). Not
    "product_id": in an offer that is the chain's own id, see stable_id()."""
    product = product_for_hit(manager, offer, manager.offer_retailer(offer))
    return product["id"] if product is not None else None


def slim_product(
    product: dict[str, Any], entry: PriceEntry | None = None, day: date | None = None
) -> dict[str, Any]:
    """The product as kept with a shopping item / a price comparison: {id, name, brand,
    title, image, retailer, pack_amount, pack_unit, price (its pack price: the running
    offer or the regular price), on_offer}."""
    pack = product_pack(product)
    if entry is None and day is not None:
        entry = product_entry(product, day)
    price = entry.price if entry is not None else None
    if price is None:
        price = _price((product.get("regular") or {}).get("price"))
    return {
        "id": product["id"],
        "name": product.get("name") or "",
        "brand": product.get("brand") or "",
        "title": product_title(product),
        "image": product.get("image"),
        "retailer": product["retailer"],
        "pack_amount": pack[0] if pack else None,
        "pack_unit": pack[1] if pack else None,
        "price": round(price, 2) if price is not None else None,
        "on_offer": bool(entry is not None and entry.offer),
    }


def search_hits(
    manager: EssensplanerManager, folded: str, retailers: Iterable[str], day: date
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(product, prices) of the products of these chains whose brand, name, description or
    ingredient contains the folded query and that can be bought on the day (a running
    offer or a regular price; an only announced offer is no hit) – the article search
    across all stores."""
    store = _store_of(manager)
    if store is None or not folded:
        return []
    wanted = set(retailers)
    found: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for pid, text in store.search_text().items():
        if folded not in text:
            continue
        product = store.products.get(pid)
        if product is None or product["retailer"] not in wanted:
            continue
        prices = _prices(product, day)
        if prices["price"] is None or (not prices["offer_now"] and prices["regular_price"] is None):
            continue
        found.append((product, prices))
    return found


# ----------------------------------------------------------------------
# Prices
# ----------------------------------------------------------------------


def _covers(line: dict[str, Any], product: dict[str, Any], brand: str) -> bool:
    """Is an offered product the brand line an article belongs to? Two of its words (one for
    a short name) have to be in the name of the article, and none that is not."""
    if line.get("sig") == product.get("sig") and line["retailer"] != product["retailer"]:
        return False  # its twin
    words = _line_words(str(line.get("name") or ""), brand)
    own = _line_words(str(product.get("name") or ""), brand)
    if not words or not words <= own or (len(words) < 2 and len(own) > 2):
        return False
    if diets(f"{brand} {line.get('name')}") != diets(f"{brand} {product.get('name')}"):
        return False
    line_pack, own_pack = product_pack(line), product_pack(product)
    return line_pack is not None and own_pack is not None and _same_pack(line_pack, own_pack)


def _same_pack(one: tuple[float, str], other: tuple[float, str]) -> bool:
    """About the same pack size (LINE_PACK_SHARE)?"""
    amount, unit = to_pricing_base(*one)
    size, base = to_pricing_base(*other)
    if not amount or not size or not (unit == base or {unit, base} <= {"g", "ml"}):
        return False
    return abs(amount - size) <= LINE_PACK_SHARE * size + 1e-6


@lru_cache(maxsize=16384)
def _line_words(name: str, brand: str) -> frozenset[str]:
    """The words of a product name that say what it is (singular, without the brand)."""
    words = ingredient_key(core_name(name, brand)).split()
    return frozenset(w for w in words if w not in _LINE_WORDS)


def _price_entry(
    product: dict[str, Any],
    price: float,
    source: str,
    offer: dict[str, Any] | None = None,
    seen: str | None = None,
    article: bool = False,
) -> PriceEntry | None:
    """A price of a product as a price entry (offer: the running offer it is from); None
    without a known pack size – an article (1.11) then is one pack of unknown size."""
    pack = product_pack(product)
    if pack is None and product.get("unit_price") and product.get("base_unit"):
        pack = offer_pack(
            {"price": price, "unit_price": product["unit_price"], "base_unit": product["base_unit"]}
        )
    if pack is None:
        if not article:
            return None
        pack = (1.0, UNKNOWN_PACK)
    title = product_title(product)
    offer_view = None
    if offer is not None:
        old = _price((product.get("regular") or {}).get("price"))
        offer_view = {
            "id": offer.get("id"),
            "title": title,
            "product": product.get("name"),
            "store": retailer_name(product["retailer"]),
            "retailer": product["retailer"],
            "price": price,
            "old_price": old if old and old > price else None,
            "valid_from": offer.get("valid_from"),
            "valid_to": offer.get("valid_to"),
            "pack_amount": pack[0],
            "pack_unit": pack[1],
            "source": offer.get("source"),
            "product_id": product["id"],
        }
    return PriceEntry(
        name=title,
        amount=pack[0],
        unit=pack[1],
        price=price,
        source=source,
        store=retailer_name(product["retailer"]),
        offer=offer_view,
        store_id=product["retailer"],
        updated=seen,
        article=article,
    )


def product_entry(
    product: dict[str, Any], day: date, branch_id: str | None = None, offers: bool = True
) -> PriceEntry | None:
    """The price of a product on a day: its valid offer (for the branch, if the offer
    names branches), else its fresh regular price (≤ REGULAR_STALE_DAYS old), else None.
    Without a known pack size there is no price per amount (None). offers False (1.9.0):
    only the regular price (EconomyMixin.item_buy_day())."""
    iso = day.isoformat()
    offer = product.get("offer")
    use_offer = (
        offers
        and _offer_now(offer, iso)
        and (
            not branch_id or not (offer or {}).get("branch_ids") or branch_id in offer["branch_ids"]
        )
    )
    regular = product.get("regular")
    if use_offer:
        assert offer is not None
        return _price_entry(product, float(offer["price"]), "offer", offer)
    if _regular_fresh(regular, day):
        assert regular is not None
        source = str(regular.get("source") or SOURCE_LEAFLET)
        return _price_entry(product, float(regular["price"]), source, None, regular.get("seen"))
    return None


@dataclass(frozen=True)
class ArticlePrice:
    """What an article costs on a day (1.11): the product the price is of – the article
    itself, its twin at another chain or an offer of its brand line –, the price, its state
    (STATE_*) and seen: the day the price is from, for an announced offer its first day."""

    product: dict[str, Any]
    entry: PriceEntry
    state: str
    seen: str | None = None
    # the regular price it is compared with (None: nobody knows one)
    regular: PriceEntry | None = None

    @property
    def sure(self) -> bool:
        """A price of the day, no older or coming one."""
        return self.state in (STATE_OFFER, STATE_PRICE)


def offer_here(
    manager: EssensplanerManager, product: dict[str, Any], branch_id: str | None = None
) -> bool:
    """Can somebody buy a product with its offer (1.11): at a selected chain, in a selected
    branch (branch_id: in this one) the offer is for – its branches or their postcode? Like
    EconomyMixin._offer_in_scope() and the shopping list."""
    retailer, offer = product["retailer"], product.get("offer") or {}
    if retailer not in manager.active_retailers():
        return False
    zips, pinned = offer.get("zip_codes"), offer.get("branch_ids")
    if not zips and not pinned:
        return True
    by_retailer = _branch_index(manager)[0]
    if not by_retailer:  # no branches: the chains and the postcode of the options (1.2)
        return not zips or not manager.zip_code or manager.zip_code in zips
    where = {"retailer": retailer, "zip_codes": zips, "branch_ids": pinned}
    ids = _branch_ids(where, by_retailer)
    return branch_id in ids if branch_id else bool(ids)


def _offer_for_meal(offer: dict[str, Any] | None, day: date, lead_days: int, today: date) -> bool:
    """Can the food for a meal on the day be bought with this offer – like the offers of an
    ingredient (EconomyMixin.offers_for()): valid on the day or up to lead_days before, and
    not over yet?"""
    if not offer or offer.get("price") is None:
        return False
    if day >= today and str(offer.get("valid_to") or "9999")[:10] < today.isoformat():
        return False
    return offer_valid_on(offer, day, lead_days)


def article_price(
    product: dict[str, Any],
    day: date,
    today: date,
    *,
    lead_days: int = 0,
    offers: bool = True,
    own: PriceEntry | None = None,
) -> ArticlePrice | None:
    """What a product costs for a meal on the day, never "nothing is known" while there is any
    real price of it: its offer, its regular price, its last known one (an old regular
    price, else an ended offer or the history), else its announced offer. None only for a
    product without any price. offers False: its offer is for nobody here (offer_here());
    own: what the user typed (own_price()) is its regular price."""
    offer = product.get("offer") if isinstance(product.get("offer"), dict) else None
    regular = product.get("regular") if isinstance(product.get("regular"), dict) else None
    usual = _price((regular or {}).get("price"))
    seen = str((regular or {}).get("seen") or "")[:10] or None
    normal = None
    if own is not None:
        normal, seen = own, own.updated
    elif usual is not None and _regular_fresh(regular, min(day, today)):
        source = str((regular or {}).get("source") or SOURCE_LEAFLET)
        normal = _price_entry(product, usual, source, None, seen, True)
    if offers and _offer_for_meal(offer, day, lead_days, today):
        assert offer is not None
        entry = _price_entry(product, float(offer["price"]), STATE_OFFER, offer, None, True)
        if entry is not None and (own is None or not _less(own, entry)):
            return ArticlePrice(product, entry, STATE_OFFER, None, normal)
    if normal is not None:
        return ArticlePrice(product, normal, STATE_PRICE, seen, normal)
    known: tuple[float, str | None] | None = (usual, seen) if usual is not None else None
    announced: tuple[float, str | None] | None = None
    if known is None:
        iso = today.isoformat()
        older = [
            (h[2] == "r", str(h[0])[:10], value)
            for h in product.get("history") or []
            if isinstance(h, list) and len(h) == 3 and (value := _price(h[1])) is not None
        ]
        price = _price((offer or {}).get("price"))
        if offer is not None and price is not None:
            start = str(offer.get("valid_from") or "")[:10]
            if start > iso:
                announced = (price, start)
            else:
                older.append((False, min(str(offer.get("valid_to") or iso)[:10], iso), price))
        # the history holds an announced offer, too; a regular price before an offer's
        older = [h for h in older if h[1] <= iso]
        if older:
            _regular, stamp, value = max(older)
            known = (value, stamp)
    for found, state in ((known, STATE_LAST), (announced, STATE_COMING)):
        if found is not None:
            entry = _price_entry(product, found[0], state, None, found[1], True)
            if entry is not None:
                return ArticlePrice(product, entry, state, found[1], entry)
    return None


def _less(one: PriceEntry, other: PriceEntry) -> bool:
    """Is a price lower than another one (per g / ml / piece, else per pack)?"""
    a, b = unit_price(one), unit_price(other)
    if a is not None and b is not None and (a[1] == b[1] or {a[1], b[1]} <= {"g", "ml"}):
        return a[0] < b[0] - 1e-9
    return one.price < other.price - 0.005


def _cheaper(found: ArticlePrice, than: ArticlePrice) -> bool:
    return _less(found.entry, than.entry)


def _typed_names(
    manager: EssensplanerManager,
    product: dict[str, Any],
    typed: Collection[str],
    name: str | None = None,
) -> list[str]:
    """Which of the ingredient keys the user typed a price or an offer for (typed) mean an
    article (1.11): what the recipe calls it, its title, and its name without the brand –
    unless that is the plain name of a food ("Butter" of a "Kerrygold Butter")."""
    found: list[str] = []
    bare = core_name(str(product.get("name") or ""), str(product.get("brand") or ""))
    for text in (name or "", product_title(product), bare if " " in bare else ""):
        for key in (ingredient_key(text), ingredient_key(split_pack(text)[0])) if text else ():
            if key not in typed or key in found:
                continue
            if text is not bare or not manager.has_estimate(bare):
                found.append(key)
    return found


def own_price(
    manager: EssensplanerManager, product: dict[str, Any], name: str | None = None
) -> PriceEntry | None:
    """The price the user typed for an article ("Ein eigener Preis hat Vorrang", 1.11), as
    the price of one pack of it: that of its chain, else the general one. name: what the
    recipe or the list calls it."""
    chain = product["retailer"]
    at_chain, general = manager.store_prices_user.get(chain) or {}, manager.prices_user
    if not at_chain and not general:
        return None
    names = _typed_names(manager, product, {*at_chain, *general}, name)
    typed = [
        i
        for k in names
        if (i := at_chain.get(k)) and (i.get("source") or SOURCE_USER) == SOURCE_USER
    ]
    typed += [i for k in names if (i := manager._general_for(_only(general, k), chain).get(k))]
    usual = product.get("regular") or {}
    paid = str(usual.get("seen") or "")[:10] if usual.get("source") == SOURCE_RECEIPT else ""
    for k in names:  # the receipt is still the newer one when the shop's price replaced it
        if (item := at_chain.get(k)) and item.get("source") == SOURCE_RECEIPT:
            paid = max(paid, str(item.get("receipt_date") or ""))
    for item in typed:
        if paid and paid > str(item.get("updated") or "9999")[:10]:
            continue  # a receipt of a later day is newer, as in _set_regular()
        price = _price(item.get("price"))
        if price is None:
            continue
        size, unit = float(item.get("amount") or 1), str(item.get("unit") or "Stück")
        pack = product_pack(product)
        amount, base = to_pricing_base(size, unit)
        if pack is None:
            pack = (size, unit) if base in ("g", "ml") else (1.0, UNKNOWN_PACK)
        elif (size, unit) != (1.0, "Stück"):  # "1 Stück" of it is a pack
            own, own_base = to_pricing_base(*pack)
            if amount and own and (base == own_base or {base, own_base} <= {"g", "ml"}):
                price = round(price / amount * own, 4)
            elif base in ("g", "ml"):
                pack = (size, unit)
            else:
                price = round(price / size, 4)  # "2 Pck."
        return PriceEntry(
            name=product_title(product),
            amount=pack[0],
            unit=pack[1],
            price=price,
            source=SOURCE_USER,
            store=retailer_name(chain),
            store_id=chain,
            updated=str(item.get("updated") or "")[:10] or None,
            article=True,
        )
    return None


def _only(items: dict[str, Any], key: str) -> dict[str, Any]:
    return {key: items[key]} if key in items else {}


def _manual_offers(manager: EssensplanerManager) -> list[tuple[dict[str, Any], str, str]]:
    """The offers added by hand: [(offer, its product without a pack, its key)]."""
    cache = manager._offer_day_cache
    found = cache.get(SOURCE_MANUAL)
    if found is None:
        found = []
        for offer in manager.offers:
            if offer.get("source") == SOURCE_MANUAL:
                text = split_pack(str(offer.get("product") or ""))[0]
                found.append((offer, text, ingredient_key(text)))
        cache[SOURCE_MANUAL] = found
    return found


def _own_offers(
    manager: EssensplanerManager,
    product: dict[str, Any],
    chains: Collection[str],
    branch_id: str | None,
) -> list[tuple[dict[str, Any], PriceEntry]]:
    """The offers the user added by hand (add_offer) for an article or its brand line
    (1.11) at these selected chains, whatever day they are for: [(offer, its price)]. An
    offer of "Butter" is none of a "Bergland Butter", also when the recipe says "Butter"."""
    manual = _manual_offers(manager)
    if not manual:
        return []
    title, pack = product_title(product), product_pack(product)
    names = _typed_names(manager, product, {key for _offer, _name, key in manual})
    brand = _real_brand(str(product.get("brand") or ""))
    own = _line_words(str(product.get("name") or ""), brand)
    active = manager.active_retailers()
    found = []
    for offer, text, key in manual:
        chain, price = manager.offer_retailer(offer), _price(offer.get("price"))
        if price is None or chain not in chains or chain not in active:
            continue
        there = offer.get("branches")
        if there is not None and (
            branch_id not in there if branch_id else not there and manager.selected_branches()
        ):
            continue
        if key not in names:
            words = _line_words(text, brand)
            if len(words) < 2 or not words <= own or diets(text) != diets(title):
                continue
        if not same_food(title, text):
            continue
        size = _valid_pack(offer_pack(offer)) or pack or (1.0, UNKNOWN_PACK)
        if pack is not None and not _same_pack(size, pack):
            continue
        entry = PriceEntry(
            name=title,
            amount=size[0],
            unit=size[1],
            price=price,
            source=STATE_OFFER,
            store=offer.get("store"),
            offer=offer,
            store_id=chain,
            article=True,
        )
        found.append((offer, entry))
    return found


def linked_price(
    manager: EssensplanerManager,
    pid: Any,
    day: date,
    *,
    lead_days: int = 0,
    retailer: str | None = None,
    branch_id: str | None = None,
    offers: bool = True,
    name: str | None = None,
) -> ArticlePrice | None:
    """What the article of an ingredient or a shopping item costs (1.11): its own price, or
    the same branded article (a twin or an offer of its brand line) at another active chain
    when that is cheaper – or the only one that can be bought there. Only offers somebody can
    buy count (offer_here()); what the user typed for it (own_price(), name: what the
    recipe calls it) is its regular price, an offer he added one of the article. retailer:
    only at that chain; None when it does not sell the article (never something with a
    similar name)."""
    store = _store_of(manager)
    product = store.get(pid) if store is not None else None
    if store is None or product is None:
        return None
    today = manager.today()

    def price(other: dict[str, Any]) -> ArticlePrice | None:
        return article_price(
            other,
            day,
            today,
            lead_days=lead_days,
            offers=offers and offer_here(manager, other, branch_id),
            own=own_price(manager, other, name),
        )

    if retailer is not None:
        here = _at_retailer(store, product["id"], retailer)
        own = price(here) if here is not None else None
        chains = {retailer}
        twins: list[dict[str, Any]] = []
    else:
        own = price(product)
        chains = set(manager.active_retailers())
        twins = [t for t in store.twins(product["id"]) if t["retailer"] in chains]
    best = own
    # settled: a price somebody can shop for – only a cheaper one replaces it
    settled = own is not None and own.state != STATE_COMING and own.product["retailer"] in chains
    for twin in twins:
        found = price(twin)
        if found is None:
            continue
        if best is None or (found.sure and (not settled or _cheaper(found, best))):
            best, settled = found, found.sure
    if offers:
        for line in store.line_offers(product["id"]):
            if line["retailer"] not in chains:
                continue
            found = price(line) if offer_here(manager, line, branch_id) else None
            if found is None or found.state != STATE_OFFER:
                continue
            if best is None or not settled or _cheaper(found, best):
                best, settled = found, True
        for offer, entry in _own_offers(manager, product, chains, branch_id):
            if _offer_for_meal(offer, day, lead_days, today):
                found = ArticlePrice(product, entry, STATE_OFFER)
                if best is None or not settled or _cheaper(found, best):
                    best, settled = found, True
    if best is None or best is own:
        return best
    # a saving is an offer, and it counts against the article's own regular price
    regular = best.regular
    if best.state == STATE_OFFER and own is not None and own.state != STATE_COMING:
        regular = own.regular or regular
    return ArticlePrice(best.product, best.entry, best.state, best.seen, regular)


def article_view(found: ArticlePrice) -> dict[str, Any]:
    """An article's price as part of a cost: {id, title, store, retailer, price, state, seen}
    of the product the price is of."""
    return {
        "id": found.product["id"],
        "title": product_title(found.product),
        "store": found.entry.store,
        "retailer": found.entry.store_id or found.product["retailer"],
        "price": round(found.entry.price, 2),
        "state": found.state,
        "seen": found.seen,
    }


def _fits_key(product: dict[str, Any], key: str) -> bool:
    return _fits(
        str(product.get("name") or ""),
        str(product.get("description") or ""),
        product_title(product),
        key,
    )


@lru_cache(maxsize=8192)
def _fits(name: str, description: str, title: str, key: str) -> bool:
    """names_key_product() of a product's name (with its description) or title (cached:
    the shopping list asks it for every product of an ingredient at every store) – and the
    same sort of food (1.11): a "Bistro Baguette Salami" is bought as no "Baguette"."""
    if not same_food(key, title, description):
        return False
    return names_key_product(name, key, description) or names_key_product(title, key)


def best_for(
    manager: EssensplanerManager,
    key: str,
    retailer: str,
    amounts: dict[str, float] | None,
    day: date | None = None,
    branch_id: str | None = None,
    category: str | None = None,
    as_packs: bool = True,
    offers: bool = True,
) -> dict[str, Any] | None:
    """The cheapest product of a chain for an ingredient: only products of the key's
    product itself (names_key_product), priced on the day; cheapest for the needed amount
    in whole packs (item_cost), then per g / ml / piece, then an offer first. Among the
    products that cost at most PACK_CLOSE_SHARE more for the amount, the smallest
    sufficient pack wins (1.5.1: one carrot is no 2-kg bag when a 500-g bag costs about the
    same). Returns {product, entry, price, packs, unit_price} or None."""
    store = _store_of(manager)
    if store is None or not key:
        return None
    day = day or manager.today()
    memo = store.memo(day)
    candidates = memo.get(("key", key, retailer))
    if candidates is None:
        candidates = memo[("key", key, retailer)] = [
            product for product in store.by_key(key, [retailer]) if _fits_key(product, key)
        ]
    scored: list[tuple[tuple[Any, ...], float | None, dict[str, Any]]] = []
    for product in candidates:
        usable = offers and (not product.get("offer") or offer_here(manager, product, branch_id))
        entry_key = ("entry", product["id"], usable)
        if entry_key in memo:
            entry = memo[entry_key]
        else:
            entry = memo[entry_key] = product_entry(product, day, None, usable)
        if entry is None:
            continue
        aisle = category or product.get("category")
        cost = item_cost(amounts or {}, key, entry, aisle, as_packs)
        per = _per_unit(product, entry.price)
        rank = (
            cost is None,
            cost[0] if cost else 0.0,
            per[0] if per else 9e9,
            entry.offer is None,
            entry.price,
            product["id"],
        )
        fit = pack_fit(amounts, key, entry, cost[1], aisle) if cost else None
        scored.append(
            (
                rank,
                fit,
                {
                    "product": product,
                    "entry": entry,
                    "price": cost[0] if cost else None,
                    "packs": cost[1] if cost else None,
                    "unit_price": per[0] if per else None,
                },
            )
        )
    if not scored:
        return None
    best = min(scored, key=lambda s: s[0])
    if best[1] is not None and best[2]["price"] is not None:
        limit = best[2]["price"] * (1 + PACK_CLOSE_SHARE) + 0.005
        close = [
            s
            for s in scored
            if s[1] is not None and s[2]["price"] is not None and s[2]["price"] <= limit
        ]
        best = min(close, key=lambda s: (round(s[1], 3), s[0]))
    return best[2]


def _at_retailer(store: ProductStore, pid: Any, retailer: str) -> dict[str, Any] | None:
    """The product at this chain: itself, or its twin there (a branded product)."""
    product = store.get(pid)
    if product is None:
        return None
    if product["retailer"] == retailer:
        return product
    return next((t for t in store.twins(product["id"]) if t["retailer"] == retailer), None)


def choose_for_item(
    manager: EssensplanerManager,
    item: dict[str, Any],
    retailer: str | None,
    branch_id: str | None = None,
    day: date | None = None,
    offers: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """(product, reason) for a shopping item at a chain: the recipe's product (manual) →
    the ⭐ favourite → a pick (picked ≥ 2× or within PICK_RECENT_DAYS days; picked |
    bought) → the cheapest fitting product (offer | cheapest); (None, None) without one. A
    pick counts only as the same sort of food (1.11): up to 1.10 a "Bistro Baguette Salami"
    was picked for "Baguette"."""
    store = _store_of(manager)
    if store is None or not retailer:
        return None, None
    day = day or manager.today()
    key = str(item.get("key") or ingredient_key(str(item.get("name") or item.get("summary") or "")))
    if not key:
        return None, None
    if item.get("product_id") and (found := _at_retailer(store, item["product_id"], retailer)):
        return found, REASON_MANUAL
    if (fav := store.favorites.get(key)) and (found := _at_retailer(store, fav, retailer)):
        return found, REASON_FAVORITE
    recent = (day - timedelta(days=PICK_RECENT_DAYS)).isoformat()
    for pid, count, last, kind in store.picks.get(key) or []:
        product = store.get(pid)
        if product is None or product["retailer"] != retailer:
            continue
        if (int(count) >= 2 or str(last) >= recent) and same_food(key, product_title(product)):
            return product, kind
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    best = best_for(
        manager,
        key,
        retailer,
        amounts,
        day,
        branch_id,
        item.get("category"),
        item.get("source") != "plan",
        offers,
    )
    if best is None:
        return None, None
    return best["product"], REASON_OFFER if best["entry"].offer else REASON_CHEAPEST


# ----------------------------------------------------------------------
# Own products
# ----------------------------------------------------------------------


def _pack_words(existing: dict[str, Any] | None, pack: str) -> str | None:
    """The typed multipack ("4 x 175 g") as the description, so servings_for() counts its
    cups – never over the text of a leaflet."""
    old = str((existing or {}).get("description") or "")
    if not MULTI_RE.search(pack) or (old and not MULTI_RE.fullmatch(old)):
        return None
    return pack


def save_manual(manager: EssensplanerManager, data: dict[str, Any]) -> dict[str, Any]:
    """Create or change an own product ("＋ Eigener Artikel", service save_product).

    data: {id? (change this product), store | retailer (the chain), name, brand?, pack?
    ("350 g") | pack_amount + pack_unit, price? (regular price), image? (https URL, "" clears
    it), ingredient? | key? (its ingredient), category?, favorite?}. Own products are never
    pruned. Returns the product."""
    store = _store_of(manager)
    if store is None:
        raise _error("not_loaded")
    existing = None
    if data.get("id"):
        existing = require_product(manager, data["id"])
    name = " ".join(str(data.get("name") or (existing or {}).get("name") or "").split())
    if not name:
        raise _error("name_required")
    store_text = str(data.get("store") or data.get("retailer") or "").strip()
    if store_text:
        retailer = store_text if store_text in RETAILERS else manager.require_retailer(store_text)
    elif existing is not None:
        retailer = existing["retailer"]
    else:
        raise _error("store_required")
    if existing is not None and existing["retailer"] != retailer:
        existing = None  # another chain: a new product there
    price = None
    if data.get("price") not in (None, ""):
        price = _price(data["price"])
        if price is None:
            raise _error("invalid_price", price=data["price"])
    pack = None
    if data.get("pack"):
        pack = _valid_pack(parse_pack_text(str(data["pack"])))
    elif data.get("pack_amount") and data.get("pack_unit"):
        pack = _valid_pack((data["pack_amount"], data["pack_unit"]))
    if pack is None and existing is None and not _valid_pack(split_pack(name)[1]):
        pack = (1.0, "Stück")
    image = data.get("image")
    if image not in (None, "") and _image(image) is None:
        raise _error("invalid_url", url=str(image))
    ingredient = str(data.get("ingredient") or data.get("key") or "").strip()
    key = ingredient_key(ingredient) if ingredient else ""
    if not key and not (existing or {}).get("keys"):
        key = ingredient_key(split_pack(name)[0])  # a new product: the ingredient of its name
    product = _upsert(
        store,
        manager.today(),
        retailer=retailer,
        name=name,
        source=SOURCE_USER,
        brand=str(
            data.get("brand")
            if data.get("brand") is not None
            else (existing or {}).get("brand") or ""
        ),
        pack=pack,
        keys=[key] if key else [],
        category=str(data.get("category") or "") or None,
        image=image if image is not None else (existing or {}).get("image"),
        regular=(price, SOURCE_USER) if price is not None else None,
        manual=True,
        own_name=True,
        pid=existing["id"] if existing else None,
        description=_pack_words(existing, str(data.get("pack") or "")),
    )
    if product is None:
        raise _error("name_required")
    if data.get("favorite") is True:
        set_favorite(manager, product["id"], key or None, True)
    elif data.get("favorite") is False:
        set_favorite(manager, product["id"], None, False)
    store.save_later()
    return product


def delete_product(manager: EssensplanerManager, pid: Any) -> dict[str, Any]:
    """Delete a product (also its ⭐ and picks). Returns the deleted product."""
    store = _store_of(manager)
    product = require_product(manager, pid)
    assert store is not None
    store.remove(product["id"])
    store.save_later()
    return product


def consistent_aisle(kind: str, category: str) -> str | None:
    """The aisle of a product of this kind (drugstore / household products are in their
    aisle, a drink without an aisle in "Getränke"); None if kind and aisle contradict each
    other (food or a drink in a drugstore / household aisle)."""
    if kind in (KIND_DRUG, KIND_HOUSEHOLD):
        return category if category in NONFOOD_CATEGORIES else _KIND_AISLES[kind]
    if kind in (KIND_FOOD, KIND_DRINKS) and category in NONFOOD_CATEGORIES:
        return None
    if kind == KIND_DRINKS and category == "Sonstiges":
        return "Getränke"
    return category


def set_keys(
    store: ProductStore, product: dict[str, Any], keys: Iterable[str], keep: Iterable[str] = ()
) -> bool:
    """Give an (unindexed) product these ingredient keys (≤ MAX_KEYS); its keys in `keep`
    stay; the others it had go to keys_off (an offer does not add them again). Returns True
    if the keys changed."""
    before = list(product.get("keys") or [])
    wanted = [k for k in dict.fromkeys(str(k).strip() for k in keys) if k]
    kept = set(keep)
    final = [*wanted, *(k for k in before if k in kept and k not in wanted)][:MAX_KEYS]
    off = [k for k in product.get("keys_off") or [] if k not in final]
    off += [k for k in before if k not in final and k not in off]
    product["keys"] = final
    if off:
        product["keys_off"] = off[-MAX_KEYS * 2 :]
    else:
        product.pop("keys_off", None)
    return final != before


_UNSET: Any = object()  # classify_product(): "eat" was not given


def _set_eat(product: dict[str, Any], eat: dict[str, Any] | None) -> None:
    """ "Als Essen" (1.11.0): what the user says a product is as food – {kind: a recipe kind |
    "none" (an ingredient), servings?: portions of one pack}; None: by the rules again."""
    kind = eat.get("kind") if isinstance(eat, dict) else None
    if kind not in (*KINDS, EAT_NONE):
        product.pop("eat", None)
        return
    chosen: dict[str, Any] = {"kind": kind}
    servings = (eat or {}).get("servings")
    if kind != EAT_NONE and isinstance(servings, int | float) and servings >= 1:
        chosen["servings"] = min(int(servings), MAX_SERVINGS)
    product["eat"] = chosen


def classify_product(
    manager: EssensplanerManager,
    pid: Any,
    category: str | None = None,
    kind: str | None = None,
    keys: list[str] | None = None,
    eat: Any = _UNSET,
) -> dict[str, Any]:
    """The user sorts a product (product detail "🗂️ Einordnung"): its aisle (CATEGORY_ORDER),
    kind (SORT_KINDS) and ingredients (names or keys, [] = none). Checked by "user" from
    then on – the AI and the rules never change it again. A ⭐ of an ingredient taken away
    goes too. eat (1.11.0): "Als Essen", see _set_eat() – alone it leaves the rest as it is.
    Returns the product."""
    store = _store_of(manager)
    product = require_product(manager, pid)
    assert store is not None
    if eat is not _UNSET:
        before = product.get("eat")
        _set_eat(product, eat)
        manager.article_eat_changed(product, before)
        if category is None and kind is None and keys is None:
            store._touch()
            store.save_later()
            return product
    store._unindex(product)
    if kind in SORT_KINDS:
        product["kind"] = kind
    if category in CATEGORY_ORDER:
        product["category"] = category
    aisle = consistent_aisle(
        product.get("kind") or KIND_UNKNOWN, product.get("category") or "Sonstiges"
    )
    if aisle is None:
        aisle = guess_category(product["name"])
        if aisle in NONFOOD_CATEGORIES:
            aisle = "Sonstiges"
    product["category"] = aisle
    if keys is not None:
        found: list[str] = []
        for text in keys:
            text = str(text or "").strip()
            key = text if text in store._by_key else ingredient_key(text)
            if key and key not in found:
                found.append(key)
        set_keys(store, product, found)
        for fav_key, fav in list(store.favorites.items()):
            if fav == product["id"] and fav_key not in product["keys"]:
                del store.favorites[fav_key]
    product["checked"] = {"by": CHECK_USER, "at": dt_util.utcnow().isoformat(timespec="seconds")}
    store._index(product)
    store._touch()
    store.save_later()
    return product


def recipe_kind_of(product: dict[str, Any]) -> str:
    """What a recipe made from a product is: ready.ready_of(), for an ingredient ("Butter")
    by the rules of kinds.py."""
    if (ready := ready_of(product)) is not None:
        return ready.kind
    if product.get("kind") == KIND_DRINKS:
        return KIND_DRINK
    return _kind_by_title(product_title(product), product.get("category") == "Backen & Süßes")


# vegetables, dumplings and the like go with something
_SIDE_RE = re.compile(
    r"(?:gemuese|erbsen|bohnen|brokkoli|blumenkohl|rosenkohl|rotkohl|sauerkraut|spargel|kloesse|"
    r"klossteig|knoedel|kartoffeln|kartoffelpueree)$"
)


@lru_cache(maxsize=2048)
def _kind_by_title(title: str, sweet: bool) -> str:
    """The kind of what ready.py has no rule for: by the rules of kinds.py, else by its
    course and its aisle (sweet)."""
    if (kind := classify_kind({"name": title})) != KIND_MEAL:
        return kind
    if _SIDE_RE.search(fold(split_pack(title)[0])):
        return KIND_SIDE
    from .occasions import guess_course

    return _COURSE_KINDS.get(guess_course(title), KIND_SNACK if sweet else KIND_MEAL)


def recipe_tags(product: dict[str, Any]) -> list[str]:
    """The tags of a recipe made from a product, by what it is: "Fertiggericht" and
    "Hauptgericht" for a meal (it fills a meal slot like the bundled ready meals, see
    manager._fits_meal()), "Dessert", "Snack", "Getränk", "Beilage" …"""
    return list(RECIPE_KIND_TAGS[recipe_kind_of(product)])


def are_auto_tags(tags: Iterable[str]) -> bool:
    """Are these the tags a recipe made from a product gets by itself (nobody chose any)?"""
    found = frozenset(fold(str(tag)) for tag in tags)
    return found in _OLD_AUTO_TAGS or any(
        found == {fold(tag) for tag in known} for known in RECIPE_KIND_TAGS.values()
    )


def ready_hint(product: dict[str, Any]) -> dict[str, Any] | None:
    """What an article the rules of ready.py do not know could be as food (1.11): {kind,
    servings of one pack}, preset when somebody saves it as a recipe – "Kartoffelknödel
    750 g" are a side for four. None for ready food (see manager.ready_view()) and for what
    is no food."""
    if ready_of(product) is not None or is_nonfood_category(str(product.get("category") or "")):
        return None
    if product.get("kind") in (KIND_NONFOOD, KIND_DRUG, KIND_HOUSEHOLD):
        return None
    kind = recipe_kind_of(product)
    amount, unit = to_pricing_base(*(known_pack(product) or (0, "")))
    portion = _USUAL_PORTIONS.get(kind)
    count = int(amount / portion + 0.5) if portion and unit in ("g", "ml") else 1
    return {"kind": kind, "servings": max(1, min(MAX_SERVINGS, count))}


def food_of_item(manager: EssensplanerManager, item: dict[str, Any]) -> dict[str, Any]:
    """What a stock item is as an article: its product, else its name, aisle and pack like a
    product without an id ("stock": the item)."""
    store = _store_of(manager)
    product = store.get(item.get("product_id")) if store is not None else None
    if product is not None:
        return product
    unit = item.get("unit") or "Stück"
    category = item.get("category") or guess_category(item["name"])
    pack = item.get("pack") or (item.get("amount") if unit in ("g", "ml") else None)
    return {
        "name": item["name"],
        "category": category,
        "kind": KIND_DRINKS if category == "Getränke" else KIND_FOOD,
        "pack_amount": pack if unit in ("g", "ml", "Stück") else None,
        "pack_unit": unit,
        "stock": item,
    }


def recipe_data(product: dict[str, Any]) -> dict[str, Any]:
    """The recipe a product makes (for manager._build_recipe()): one pack of it as the one
    ingredient, with its id – so it always costs what this product costs –, the step "Nach
    Packungsanleitung zubereiten." and its image; kind, tags and the portions of one pack by
    ready.ready_of(). What the user said it is ("eat") counts as chosen by the user. A stock
    item without a product (food_of_item()): its name and its pack."""
    title = product_title(product)
    ready = ready_of(product)
    hint = ready_hint(product) or {}
    pack = product_pack(product)
    line: dict[str, Any] = {
        "name": product["name"],
        "amount": 1,
        "unit": "Pck.",
        "note": pack_text(*pack) if pack else "",
        "category": product.get("category") or "",
    }
    if pack is not None and pack[1] == "Stück":
        line.update({"amount": pack[0], "unit": "", "note": ""})
    if product.get("id"):
        line["product_id"] = product["id"]
    elif pack is not None and pack[1] != "Stück":
        line.update({"amount": pack[0], "unit": pack[1], "note": ""})
    elif pack is None:
        line["unit"] = (product.get("stock") or {}).get("unit") or ""
    data = {
        "name": title,
        "servings": ready.servings if ready is not None else hint.get("servings", 1),
        "ingredients": [line],
        "steps": [RECIPE_STEP],
        "tags": recipe_tags(product),
        "image": product.get("image") or "",
        "notes": f"{title} von {retailer_name(product['retailer'])}"
        if product.get("retailer")
        else "",
    }
    if ready is not None and (product.get("eat") or {}).get("kind") == ready.kind:
        data.update({"kind": ready.kind, "kind_source": KIND_SOURCE_USER})
    return data


def product_to_recipe(
    manager: EssensplanerManager, pid: Any, tags: list[str] | str | None = None, **changes: Any
) -> dict[str, Any]:
    """save_as_recipe() of a product; returns the recipe."""
    return save_as_recipe(manager, pid, tags=tags, **changes)[0]


def save_as_recipe(
    manager: EssensplanerManager,
    pid: Any = None,
    item_id: str | None = None,
    name: str | None = None,
    servings: int | None = None,
    kind: str | None = None,
    tags: list[str] | str | None = None,
) -> tuple[dict[str, Any], bool]:
    """ "Als Rezept speichern" / "Einplanen" of a product (pid) or a stock item (item_id):
    (the recipe of the book, created). See recipe_data(); name, servings, kind and tags are
    the user's. An article that has a recipe already keeps it (created False) – with these
    changes; never a dish the user made of it ("Nudeln für die Kinder" of these spaghetti):
    then it gets one of its own. One that waits for approval (review.py) is released.
    Without a name of the user (the sheet sends the title of the article) a taken one gets
    the store ("Lasagne (Lidl)"). Errors: product_not_found, inventory_item_not_found,
    recipe_exists, invalid_kind."""
    from .review import is_article_recipe  # the review imports this module

    if item_id:
        item = next((i for i in manager.inventory if i["id"] == item_id), None)
        if item is None or item.get("dish"):  # cooked portions are planned as they are
            raise _error("inventory_item_not_found", name=item["name"] if item else item_id)
        product = food_of_item(manager, item)
    else:
        product = require_product(manager, pid)
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    given = {"name": name, "servings": servings, "kind": kind, "tags": tags}
    changes = {field: value for field, value in given.items() if value}
    if (known := manager.article_recipe(product)) is not None and is_article_recipe(known):
        return manager.change_article_recipe(known["id"], changes), False
    if not changes and (known := manager.shown_recipe(product)) is not None:
        return known, False
    title = product_title(product)
    if fold(str(changes.get("name") or title)) == fold(title):
        changes.pop("name", None)
        if manager.get_recipe_by_name(title) is not None:
            where = retailer_name(product["retailer"]) if product.get("retailer") else "Vorrat"
            changes["name"] = f"{title} ({where})"
    if (waiting := manager.waiting_article(product)) is not None:
        return manager.release_recipe(waiting["id"], changes), True
    return manager.add_recipe(manager.with_changes(recipe_data(product), changes)), True


# ----------------------------------------------------------------------
# Views (websockets / services)
# ----------------------------------------------------------------------


def _prices(product: dict[str, Any], day: date) -> dict[str, Any]:
    """The prices a card shows on a day: the offer's while it runs (or an announced one
    without a regular price), else the regular price; the regular price as struck price
    of a running offer; per g / ml / piece."""
    iso = day.isoformat()
    offer = product.get("offer") or None
    regular = product.get("regular") or None
    offer_now = _offer_now(offer, iso)
    offer_next = bool(offer and (offer.get("valid_from") or "") > iso)
    regular_price = _price((regular or {}).get("price"))
    price = regular_price
    if offer is not None and (offer_now or (offer_next and regular_price is None)):
        price = _price(offer.get("price"))
    reference = (
        regular_price if offer_now and regular_price and price and regular_price > price else None
    )
    return {
        "price": price,
        "regular_price": regular_price,
        "reference": reference,
        "saving": round(reference - price, 2) if reference and price else None,
        "per": _per_unit(product, price),
        "offer_now": offer_now,
        "offer_next": offer_next,
        "fresh": _regular_fresh(regular, day),
    }


def _branches_of(
    product: dict[str, Any],
    prices: dict[str, Any],
    by_retailer: dict[str, list[tuple[str, str | None]]],
) -> list[str]:
    """The selected branches a product is sold at: every branch of its chain; only the
    branches of its offer's postcodes while nothing but that offer prices it."""
    offer = product.get("offer") or {}
    if (
        prices["offer_now"]
        and not prices["fresh"]
        and (offer.get("zip_codes") or offer.get("branch_ids"))
    ):
        return _branch_ids(
            {
                "retailer": product["retailer"],
                "zip_codes": offer.get("zip_codes"),
                "branch_ids": offer.get("branch_ids"),
            },
            by_retailer,
        )
    return [bid for bid, _ in by_retailer.get(product["retailer"], [])]


def _card(
    manager: EssensplanerManager,
    product: dict[str, Any],
    day: date,
    by_retailer: dict[str, list[tuple[str, str | None]]],
    favorites: dict[str, list[str]],
    bought: set[str],
    prices: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A product like an offer card of the offer catalog (catalog._view) plus its own
    fields."""
    prices = prices or _prices(product, day)
    price, reference, per = prices["price"], prices["reference"], prices["per"]
    regular = product.get("regular") or {}
    pack = product_pack(product)
    shown = (product.get("offer") or {}) if prices["offer_now"] or prices["offer_next"] else {}
    return {
        "id": product["id"],
        "title": product_title(product),
        "product": product["name"],
        "brand": product.get("brand") or "",
        "description": product.get("description") or "",
        "image": product.get("image"),
        "price": price,
        "regular_price": prices["regular_price"],
        "regular_source": regular.get("source"),
        "regular_seen": regular.get("seen"),
        "old_price": reference,
        "stale": not prices["offer_now"] and not prices["fresh"],
        "unit_price": round(per[0], 6) if per else None,
        "base_unit": per[1] if per else None,
        "pack_amount": pack[0] if pack else None,
        "pack_unit": pack[1] if pack else None,
        "pack": pack_text(*pack) if pack else "",
        "on_offer": prices["offer_now"],
        "current": not prices["offer_next"] or prices["regular_price"] is not None,
        "offer_price": _price(shown.get("price")),
        "valid_from": shown.get("valid_from"),
        "valid_to": shown.get("valid_to"),
        "offer_source": shown.get("source"),
        "loyalty": bool(shown.get("loyalty")),
        "loyalty_note": shown.get("loyalty_note"),
        "app_price": shown.get("app_price"),
        "deposit": product.get("deposit"),
        "saving": prices["saving"],
        "discount": round((1 - price / reference) * 100) if reference and price else None,
        "kind": product.get("kind") or KIND_UNKNOWN,
        "category": product.get("category") or "Sonstiges",
        "retailer": product["retailer"],
        "store": retailer_name(product["retailer"]),
        "branch_ids": _branches_of(product, prices, by_retailer),
        "keys": list(product.get("keys") or []),
        "source": (product.get("sources") or [None])[-1],
        "sources": list(product.get("sources") or []),
        "favorite": product["id"] in favorites,
        "favorite_keys": list(favorites.get(product["id"], [])),
        "bought": product["id"] in bought,
        "manual": bool(product.get("manual")),
        "first_seen": product.get("first_seen"),
        "last_seen": product.get("last_seen"),
        # 1.5.1: who sorted it (rule | ai | user, None = unsorted) and what the AI changed
        "checked": checked_by(product),
        "checked_at": (product.get("checked") or {}).get("at"),
        "unsorted": is_unsorted(product),
        "ai_fix": product.get("ai_fix"),
        # 1.11.0: eaten as it is {kind, servings, recipe_id} (None: an ingredient) and what
        # the user chose for it ("Als Essen": {kind, servings?} | None)
        "ready": manager.ready_view(product),
        "eat": product.get("eat"),
    }


def _favorites_by_product(store: ProductStore) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for key, pid in store.favorites.items():
        result.setdefault(pid, []).append(key)
    return result


def product_card(manager: EssensplanerManager, product: dict[str, Any]) -> dict[str, Any]:
    """The card of one product (as in products_view)."""
    store = _store_of(manager)
    assert store is not None
    return _card(
        manager,
        product,
        manager.today(),
        _branch_index(manager)[0],
        _favorites_by_product(store),
        store.bought_ids(),
    )


_SORT_KEYS = {
    "price": lambda c: (c["price"] is None, c["price"] or 0, fold(c["title"])),
    "unit_price": lambda c: (
        c["unit_price"] is None,
        c["base_unit"] or "",
        c["unit_price"] or 0,
        c["price"] or 0,
    ),
    "saving": lambda c: (-(c["saving"] or 0), -(c["discount"] or 0), c["price"] or 0),
    "name": lambda c: (fold(c["title"]), c["price"] or 0),
    "recent": lambda c: (_neg_iso(c["last_seen"]), fold(c["title"])),
}


def _sort_fields(product: dict[str, Any], prices: dict[str, Any]) -> dict[str, Any]:
    """The fields of a card the sorting needs (full cards are only built for the page)."""
    price, reference, per = prices["price"], prices["reference"], prices["per"]
    return {
        "price": price,
        "unit_price": per[0] if per else None,
        "base_unit": per[1] if per else None,
        "saving": prices["saving"],
        "discount": round((1 - price / reference) * 100) if reference and price else None,
        "title": product_title(product),
        "last_seen": product.get("last_seen"),
    }


def _neg_iso(value: Any) -> tuple[int, ...]:
    day = _parse_day(value)
    return (-day.toordinal(),) if day else (0,)


def products_view(
    manager: EssensplanerManager,
    query: str | None = None,
    retailers: list[str] | None = None,
    branch_ids: list[str] | None = None,
    category: str | None = None,
    kind: str | None = None,
    only: str | None = None,
    sort: str = "price",
    offset: int = 0,
    limit: int = 60,
) -> dict[str, Any]:
    """The products of the database (websocket essensplaner/products, service
    search_products): filtered by text (brand, name, ingredient), chains or branches,
    aisle, kind (food | drugstore | household | nonfood | all), only (favorites | offers |
    bought | manual | unsorted) and sorted (price | unit_price | saving | name | recent); offset /
    limit (≤ MAX_VIEW_LIMIT) page the products.

    Result {total, offset, limit, products: [card], stores: [{branch_id, label, retailer,
    store, main, count}], categories: [{name, count}], counts: {products, favorites, offers,
    manual}}. The store and category counts follow the other filters (not their own)."""
    store = _store_of(manager)
    day = manager.today()
    iso = day.isoformat()
    empty = {
        "total": 0,
        "offset": 0,
        "limit": limit,
        "products": [],
        "stores": [],
        "categories": [],
        "counts": product_counts(manager),
    }
    if store is None:
        return empty
    by_retailer, _ = _branch_index(manager)
    favorites = _favorites_by_product(store)
    bought = store.bought_ids()
    texts = store.search_text() if query and query.strip() else {}
    words = fold(query or "").split()
    query_key = ingredient_key(query or "") if words else ""
    wanted_retailers = {r for r in retailers or [] if r}
    wanted_branches = set(branch_ids or [])
    branch_retailers: dict[str, str] = {
        bid: retailer for retailer, items in by_retailer.items() for bid, _ in items
    }
    if wanted_branches:
        wanted_retailers |= {branch_retailers[b] for b in wanted_branches if b in branch_retailers}

    candidates: list[dict[str, Any]] = []
    for pid, product in store.products.items():
        if kind and kind != "all" and not kind_matches(product, kind):
            continue
        if only == ONLY_FAVORITES and pid not in favorites:
            continue
        if only == ONLY_OFFERS and not _offer_now(product.get("offer"), iso):
            continue
        if only == ONLY_BOUGHT and pid not in bought:
            continue
        if only == ONLY_MANUAL and not product.get("manual"):
            continue
        if only == ONLY_UNSORTED and not is_unsorted(product):
            continue
        if words:
            text = texts.get(pid, "")
            if not all(w in text for w in words) and query_key not in (product.get("keys") or []):
                continue
        candidates.append(product)

    store_counts: dict[str, int] = {}
    retailer_counts: dict[str, int] = {}
    category_counts: dict[str, int] = {}
    selected: list[dict[str, Any]] = []
    for product in candidates:
        retailer = product["retailer"]
        retailer_counts[retailer] = retailer_counts.get(retailer, 0) + 1
        in_store = not wanted_retailers or retailer in wanted_retailers
        if in_store:
            name = product.get("category") or "Sonstiges"
            category_counts[name] = category_counts.get(name, 0) + 1
        if not in_store or (category and (product.get("category") or "Sonstiges") != category):
            continue
        selected.append(product)
    for retailer, items in by_retailer.items():
        for bid, _ in items:
            store_counts[bid] = retailer_counts.get(retailer, 0)

    rows: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for product in selected:
        prices = _prices(product, day)
        if wanted_branches:
            branches = _branches_of(product, prices, by_retailer)
            if branches and not wanted_branches & set(branches):
                continue
        rows.append((product, prices, _sort_fields(product, prices)))
    order = _SORT_KEYS.get(sort, _SORT_KEYS["price"])
    rows.sort(key=lambda row: order(row[2]))
    limit = max(1, min(int(limit), MAX_VIEW_LIMIT))
    offset = max(0, int(offset))
    cards = [
        _card(manager, product, day, by_retailer, favorites, bought, prices)
        for product, prices, _ in rows[offset : offset + limit]
    ]
    stores: list[dict[str, Any]] = []
    listed: set[str] = set()
    for branch in manager.selected_branches():
        if not branch.get("retailer") or not branch.get("id"):
            continue
        listed.add(branch["retailer"])
        stores.append(
            {
                "branch_id": branch["id"],
                "label": manager.branch_label(branch),
                "retailer": branch["retailer"],
                "store": retailer_name(branch["retailer"]),
                "main": branch["id"] == manager.main_branch,
                "count": store_counts.get(branch["id"], 0),
            }
        )
    for retailer in sorted(retailer_counts):
        if retailer not in listed:
            stores.append(
                {
                    "branch_id": None,
                    "label": retailer_name(retailer),
                    "retailer": retailer,
                    "store": retailer_name(retailer),
                    "main": False,
                    "count": retailer_counts[retailer],
                }
            )
    return {
        "total": len(rows),
        "offset": offset,
        "limit": limit,
        "products": cards,
        "stores": stores,
        "categories": [
            {"name": name, "count": count}
            for name, count in sorted(category_counts.items(), key=lambda c: category_rank(c[0]))
        ],
        "counts": product_counts(manager),
    }


def _key_name(manager: EssensplanerManager, key: str) -> str:
    entry = manager.defaults_index().get(key)
    return entry.name if entry is not None else key[:1].upper() + key[1:]


def product_detail(manager: EssensplanerManager, pid: Any) -> dict[str, Any]:
    """One product (websocket product_detail): {product: card, ready (of the card), ready_hint
    (1.11: what it could be, ready_hint()), history: [{date, price, kind: regular | offer}],
    twins: [card] (the same branded product at other chains), keys: [{key, name}],
    favorite_for: [key], picks: [{key, count, last, kind}]}."""
    store = _store_of(manager)
    product = require_product(manager, pid)
    assert store is not None
    card = product_card(manager, product)
    twins = [product_card(manager, twin) for twin in store.twins(product["id"])]
    twins.sort(key=_SORT_KEYS["price"])
    picks = [
        {"key": key, "count": entry[1], "last": entry[2], "kind": entry[3]}
        for key, entries in store.picks.items()
        for entry in entries
        if entry[0] == product["id"]
    ]
    return {
        "product": card,
        "ready": card["ready"],
        "ready_hint": ready_hint(product) if card["ready"] is None else None,
        "history": [
            {"date": h[0], "price": h[1], "kind": "offer" if h[2] == "o" else "regular"}
            for h in product.get("history") or []
        ],
        "twins": twins,
        "keys": [
            {"key": key, "name": _key_name(manager, key)} for key in product.get("keys") or []
        ],
        "favorite_for": card["favorite_keys"],
        "picks": picks,
    }


def product_alternatives(
    manager: EssensplanerManager,
    key: str | None = None,
    uid: str | None = None,
    product_id: str | None = None,
    limit: int = ALTERNATIVES_LIMIT,
) -> dict[str, Any]:
    """Products to buy for an ingredient at every saved chain ("Produkt wechseln"): of a
    shopping item (uid: its amount), a product (its first ingredient) or an ingredient
    (key or name). Sorted by the cost for the needed amount (one pack without an amount),
    then per g / ml / piece. Result {key, name, item_uid, amounts, current (product id),
    favorite (⭐ product id), alternatives: [card + {cost, packs, needed}]}."""
    store = _store_of(manager)
    day = manager.today()
    item: dict[str, Any] | None = None
    current: str | None = None
    amounts: dict[str, float] = {}
    as_packs = True
    category: str | None = None
    if uid:
        item = next((i for i in manager.shopping if i.get("uid") == uid), None)
        if item is None:
            raise _error("shopping_item_not_found")
        key = str(item.get("key") or "")
        amounts = dict(manager._item_amounts(item))
        as_packs = item.get("source") != "plan"
        category = item.get("category")
        current = product_for_item(manager, item)
        name = manager._item_name(item)
    elif product_id:
        product = require_product(manager, product_id)
        current = product["id"]
        key = str((product.get("keys") or [ingredient_key(split_pack(product["name"])[0])])[0])
        name = _key_name(manager, key)
    else:
        text = str(key or "").strip()
        key = text if store is not None and text in store._by_key else ingredient_key(text)
        name = _key_name(manager, key) if key else text
    result: dict[str, Any] = {
        "key": key,
        "name": name,
        "item_uid": item.get("uid") if item else None,
        "amounts": amounts,
        "current": current,
        "favorite": store.favorites.get(key or "") if store is not None else None,
        "alternatives": [],
    }
    if store is None or not key:
        return result
    retailers = set(manager.active_retailers()) or set(store.retailers())
    if current and (product := store.get(current)) is not None:
        retailers.add(product["retailer"])
    favorites = _favorites_by_product(store)
    bought = store.bought_ids()
    by_retailer, _ = _branch_index(manager)
    found: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    pool = list(store.by_key(key, retailers))
    if (linked := store.get(current)) is not None and linked not in pool:
        pool.append(linked)  # its name is no ingredient: not found by the key
    for product in pool:
        if not _fits_key(product, key) and product["id"] != current:
            continue
        entry = product_entry(product, day)
        cost = (
            item_cost(amounts, key, entry, category or product.get("category"), as_packs)
            if entry is not None
            else None
        )
        card = _card(manager, product, day, by_retailer, favorites, bought)
        card.update(
            {
                "cost": cost[0] if cost else None,
                "packs": cost[1] if cost else None,
                "needed": bool(amounts),
                "cost_text": format_eur(cost[0]) if cost else None,
            }
        )
        found.append(
            (
                (
                    cost is None,
                    cost[0] if cost else 0.0,
                    card["unit_price"] if card["unit_price"] is not None else 9e9,
                    not card["on_offer"],
                    card["title"],
                ),
                card,
            )
        )
    found.sort(key=lambda f: f[0])
    result["alternatives"] = [card for _, card in found[: max(1, int(limit))]]
    return result


def product_counts(manager: EssensplanerManager) -> dict[str, Any]:
    """Counts for the panel's data (no products): {products, favorites, offers, manual,
    bought, unsorted, ai_checked, retailers: {retailer: count}, seeded}."""
    store = _store_of(manager)
    if store is None:
        return {
            "products": 0,
            "favorites": 0,
            "offers": 0,
            "manual": 0,
            "bought": 0,
            "unsorted": 0,
            "ai_checked": 0,
            "seeded": False,
        }
    iso = manager.today().isoformat()
    return {
        "products": len(store.products),
        "favorites": len(store.favorite_ids()),
        "offers": sum(1 for p in store.products.values() if _offer_now(p.get("offer"), iso)),
        "manual": sum(1 for p in store.products.values() if p.get("manual")),
        "bought": len(store.bought_ids() & set(store.products)),
        "unsorted": sum(1 for p in store.products.values() if is_unsorted(p)),
        "ai_checked": sum(1 for p in store.products.values() if checked_by(p) == CHECK_AI),
        "retailers": {r: len(store._by_retailer.get(r) or ()) for r in store.retailers()},
        "seeded": bool(store.data.get("seeded")),
    }
