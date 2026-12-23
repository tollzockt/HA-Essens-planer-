"""Prices, offers, budget and cost aware planning (mixin for the manager)."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import date, timedelta
import json
import logging
import math
from pathlib import Path
import statistics
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.util import dt as dt_util

from .const import (
    CONF_BUDGET,
    CONF_MEAT,
    CONF_OFFERS_SOURCE,
    CONF_SHOPPING_DAYS,
    CONF_STORES,
    CONF_STRATEGY,
    CONF_WATCHLIST,
    CONF_ZIP,
    DEFAULT_MEAT,
    MEAT_ANY,
    MEAT_CHOICES,
    OFFERS_OFF,
    STRATEGIES,
    STRATEGY_BALANCED,
    STRATEGY_CHEAP,
    STRATEGY_OFFERS,
    STRATEGY_SEASONAL,
    STRATEGY_VARIETY,
)
from .ingredients import (
    aggregate,
    category_rank,
    fold,
    format_ingredient,
    guess_category,
    ingredient_key,
    is_nonfood_category,
    is_pantry_item,
    scale_ingredient,
    to_base,
)
from .inventory import bought_days, home_meals, waiting
from .offers import leaflet_week_end, manual_offer, offer_matches, store_allowed
from .pricing import (
    SOURCE_ROUGH,
    LayeredPriceBook,
    PriceBook,
    PriceEntry,
    format_eur,
    ingredient_cost,
    offer_as_entry,
    offer_valid_on,
    package_cost,
    rough_need,
    to_pricing_base,
    unit_price,
)
from .profile import WEEKDAYS, eats_meat
from .retailers import DEFAULT_STORES, RETAILERS, STORES, resolve_retailer, retailer_name

if TYPE_CHECKING:
    from .manager import EssensplanerManager
    from .products import ArticlePrice

_LOGGER = logging.getLogger(__name__)

# tags/ingredient groups used to avoid the same kind of dish on consecutive days
VARIETY_TAGS = {
    "pasta",
    "reis",
    "suppe",
    "eintopf",
    "auflauf",
    "curry",
    "salat",
    "haehnchen",
    "rind",
    "schwein",
    "hackfleisch",
    "fisch",
    "pute",
    "pfanne",
    "ofen",
    "asiatisch",
    "italienisch",
    "mexikanisch",
    # 1.5: no ready meal two days in a row
    "fertiggericht",
}

# open items added by hand that are searched for offers (before the recipe ingredients)
MAX_SHOPPING_TERMS = 10
# relevant aisles when searching offers (spices etc. are cheap anyway)
_OFFER_CATEGORIES = {
    "Fleisch & Fisch",
    "Milchprodukte & Eier",
    "Käse & Aufschnitt",
    "Obst & Gemüse",
    "Nudeln, Reis & Getreide",
    "Konserven & Gläser",
    "Tiefkühl",
    "Brot & Backwaren",
    "Backen & Süßes",
    "Nüsse & Trockenobst",
}

# the drinks aisle: searched only for drinks that are planned (1.5)
DRINKS_CATEGORY = "Getränke"

# strategy -> (offer factor, over-budget penalty, cheapness exponent, variety penalty,
# season weight); the season weight counts while the option season_aware is on (always for
# "seasonal", see season.season_weight())
_STRATEGY_WEIGHTS = {
    STRATEGY_BALANCED: (1.2, 2.0, 0.4, 0.35, 0.8),
    STRATEGY_CHEAP: (1.5, 4.0, 1.2, 0.6, 0.4),
    STRATEGY_OFFERS: (3.5, 2.0, 0.4, 0.6, 0.4),
    STRATEGY_VARIETY: (0.6, 1.0, 0.2, 0.12, 0.6),
    STRATEGY_SEASONAL: (1.5, 2.0, 0.4, 0.35, 2.5),
}


def strategy_weights(strategy: str | None) -> tuple[float, float, float, float, float]:
    """The weights of a strategy (balanced for an unknown one)."""
    return _STRATEGY_WEIGHTS.get(
        strategy or STRATEGY_BALANCED, _STRATEGY_WEIGHTS[STRATEGY_BALANCED]
    )


def load_default_prices() -> list[dict[str, Any]]:
    """Read the bundled price estimates (executor)."""
    path = Path(__file__).parent / "default_prices.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        _LOGGER.warning("Could not load default prices: %s", err)
        return []


# what was bought for a week is remembered this long (weeks)
SPENT_WEEKS = 6
# the coming days a purchase can be for
NEED_DAYS = 28


def load_spent(data: Any) -> dict[str, dict[str, dict[str, Any]]]:
    """The stored week_spent {Monday: {id: {key, price, waiting?}}}; anything else is left
    out."""
    weeks: dict[str, dict[str, dict[str, Any]]] = {}
    for week, records in data.items() if isinstance(data, dict) else ():
        for rid, record in records.items() if isinstance(records, dict) else ():
            try:
                monday = date.fromisoformat(week).isoformat()
                key, price = str(record["key"]), float(record["price"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(price):
                weeks.setdefault(monday, {})[str(rid)] = {
                    "key": key,
                    "price": price,
                    **({"waiting": True} if record.get("waiting") is True else {}),
                }
    return weeks


def _plan_share(item: dict[str, Any]) -> float:
    """The share of a shopping item that is for the plan, not for occasions (0 … 1)."""
    amounts = item.get("amounts") or {}
    unit = next(iter(amounts), None)
    if not amounts.get(unit):
        return 1.0
    shares = (item.get("occasion_amounts") or {}).values()
    others = sum(float(share.get(unit) or 0.0) for share in shares)
    return max(0.0, 1.0 - others / amounts[unit])


def _beyond(
    records: Iterable[dict[str, Any]], used: dict[str, float], skip: Collection[str] = ()
) -> float:
    """The money of purchases beyond what the meals that are over used of them."""
    bought: dict[str, float] = {}
    for record in records:
        if record["key"] not in skip:
            bought[record["key"]] = bought.get(record["key"], 0.0) + record["price"]
    return sum(max(0.0, price - used.get(key, 0.0)) for key, price in bought.items())


class EconomyMixin:
    """Mixed into EssensplanerManager."""

    # set by the manager
    prices_user: dict[str, dict[str, Any]]
    prices_learned: dict[str, dict[str, Any]]
    offers: list[dict[str, Any]]
    offers_meta: dict[str, Any]
    default_prices: list[dict[str, Any]]
    _price_book: PriceBook | None
    _offer_index: dict[str, list[dict[str, Any]]] | None
    # recipe_cost(): (what a linked article's price depends on, the cost)
    _cost_cache: dict[tuple, tuple[Any, dict[str, Any]]]
    _till_cache: dict[tuple[date, date, int], float]
    _till_unpriced: dict[tuple[date, date, int], int]
    _home_cache: tuple[Any, Any, frozenset[tuple[str, str]]] | None
    week_spent: dict[str, dict[str, dict[str, Any]]]
    _offer_name_cache: dict[tuple[str, str | None], list[dict[str, Any]]]
    _offer_day_cache: dict[Any, Any]
    _recipes_using_cache: dict[tuple[str, ...], list[str]]

    # ------------------------------------------------------------------
    # Options
    # ------------------------------------------------------------------

    @property
    def weekly_budget(self: EssensplanerManager) -> float | None:
        """Weekly food budget in EUR (None = no budget)."""
        try:
            value = float(self.options.get(CONF_BUDGET) or 0)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    @property
    def offers_source(self: EssensplanerManager) -> str:
        """Where offers come from (off / marktguru)."""
        return self.options.get(CONF_OFFERS_SOURCE) or OFFERS_OFF

    @property
    def zip_code(self: EssensplanerManager) -> str:
        """Zip code for offers."""
        return str(self.options.get(CONF_ZIP) or "").strip()

    @property
    def offer_stores(self: EssensplanerManager) -> list[str]:
        """Selected supermarkets."""
        return list(self.options.get(CONF_STORES) or DEFAULT_STORES)

    @property
    def watchlist(self: EssensplanerManager) -> list[str]:
        """Extra search terms for offers."""
        text = self.options.get(CONF_WATCHLIST) or ""
        return [w.strip() for w in str(text).replace(";", ",").split(",") if w.strip()]

    @property
    def strategy(self: EssensplanerManager) -> str:
        """Default planning strategy."""
        value = self.options.get(CONF_STRATEGY) or STRATEGY_BALANCED
        return value if value in STRATEGIES else STRATEGY_BALANCED

    @property
    def meat_wish(self: EssensplanerManager) -> str:
        """How often the household wants meat ("🥩 Fleisch auf dem Plan"); "any" for the
        diets without meat."""
        if not eats_meat(self.profile):
            return MEAT_ANY
        value = self.options.get(CONF_MEAT)
        return value if value in MEAT_CHOICES else DEFAULT_MEAT

    # ------------------------------------------------------------------
    # Shopping days (1.9.0)
    # ------------------------------------------------------------------

    @property
    def shopping_days(self: EssensplanerManager) -> frozenset[int]:
        """The weekdays (0 = Monday) of the option "Einkaufstage" (empty: any day)."""
        chosen = self.options.get(CONF_SHOPPING_DAYS)
        if not isinstance(chosen, (list, tuple)) or not chosen:
            return frozenset()
        return frozenset(n for n, day in enumerate(WEEKDAYS) if day in chosen)

    def buy_day(
        self: EssensplanerManager, name: str, day: date, category: str | None = None
    ) -> date | None:
        """The day an ingredient for a meal on day is bought (shopping_day_for()); None: it
        does not keep that long (mince of Saturday for Thursday) – no offer counts then."""
        shop = shopping_day_for(self, day)
        gap = (day - shop).days
        if gap <= 0:
            return shop
        keeps = bought_days(name, category)
        return shop if keeps is None or gap <= keeps else None

    def item_buy_day(
        self: EssensplanerManager, item: dict[str, Any], day: date
    ) -> tuple[date, bool]:
        """(the day a shopping item is priced for, whether offers count) – with shopping
        days the one before its first cooking day ("cook_day", else day)."""
        if not self.shopping_days:
            return day, True
        cooking = max(self.item_cook_day(item, day), self.today())
        buy = self.buy_day(self._item_name(item), cooking, item.get("category"))
        if buy is None:
            return shopping_day_for(self, cooking), False
        return buy, True

    def item_cook_day(self: EssensplanerManager, item: dict[str, Any], day: date) -> date:
        """The first cooking day of a shopping item of the plan ("cook_day", at the earliest
        today), else day."""
        try:
            return max(date.fromisoformat(str(item["cook_day"])), self.today())
        except (KeyError, ValueError):
            return day

    # ------------------------------------------------------------------
    # Price book & offers index
    # ------------------------------------------------------------------

    def _invalidate_prices(self: EssensplanerManager) -> None:
        self._price_book = None
        self._offer_index = None
        self._cost_cache = {}
        self._till_cache = {}
        self._till_unpriced = {}
        self._home_cache = None
        self._offer_name_cache = {}
        self._offer_day_cache = {}
        self._store_books = {}

    @property
    def price_book(self: EssensplanerManager) -> PriceBook:
        """Lazily built price lookup."""
        if self._price_book is None:
            self._price_book = PriceBook(self.default_prices, self.prices_user, self.prices_learned)
        return self._price_book

    def _offers_index(self: EssensplanerManager) -> dict[str, list[dict[str, Any]]]:
        """All offers by ingredient key (store filters are applied in offers_for)."""
        if self._offer_index is None:
            index: dict[str, list[dict[str, Any]]] = {}
            for offer in self.offers:
                for key in offer.get("keys") or []:
                    index.setdefault(key, []).append(offer)
            self._offer_index = index
        return self._offer_index

    def _offer_in_scope(
        self: EssensplanerManager,
        offer: dict[str, Any],
        retailer: str | None,
        active: list[str],
    ) -> bool:
        """retailer given: only offers of that retailer; else manual + active retailers."""
        if retailer is not None:
            return self.offer_retailer(offer) == retailer
        return offer.get("source") != "marktguru" or store_allowed(
            offer.get("store_id", ""), active
        )

    def offers_for(
        self: EssensplanerManager,
        name: str,
        day: date | None = None,
        lead_days: int = 3,
        retailer: str | None = None,
    ) -> list[dict[str, Any]]:
        """Offers usable for an ingredient (on a given day, optionally of one retailer).
        1.9.0, with shopping days: for a meal on this day – valid on the day it is bought
        (buy_day()); lead_days 0 asks for the day itself. 1.11: a ready dish is no offer for
        an ingredient ("Bistro Baguette Salami" for "Baguette") and the other way round."""
        self._ensure_price_context()
        index = self._offers_index()
        if not index:
            return []
        cache = self._offer_name_cache
        cache_key = (name, retailer)
        if cache_key not in cache:
            # matching offers of every store (shared by all retailers, "*" = unfiltered)
            found = cache.get((name, "*"))
            if found is None:
                key = ingredient_key(name)
                found = list(index.get(key, []))
                if not found:
                    for other_key, offers in index.items():
                        if (
                            other_key
                            and (other_key in key.split() or offer_matches(name, other_key))
                            # fresh tomato offers are no offers for "gehackte Tomaten" –
                            # but the pizza found for "Salami" is one for "Pizza Salami"
                            and (
                                not self.names_other_product(name, other_key)
                                or not _same_food(other_key, name)
                            )
                        ):
                            found.extend(offers)
                if not is_nonfood_category(guess_category(name)):
                    # a drugstore / household product never prices food ("Babyöl" for Öl)
                    found = [o for o in found if not _nonfood_offer(o)]
                # (once each: an offer can have several keys a name is made of)
                found = list({id(o): o for o in found if _offers_food(o, name)}.values())
                cache[(name, "*")] = found
            active = self.active_retailers()
            cache[cache_key] = [o for o in found if self._offer_in_scope(o, retailer, active)]
        found = list(cache[cache_key])
        if day is not None:
            if lead_days and self.shopping_days:
                if (buy := self.buy_day(name, day)) is None:
                    return []
                day, lead_days = buy, 0
            found = [o for o in found if offer_valid_on(o, day, lead_days)]
        return found

    def regular_book(
        self: EssensplanerManager, retailer: str | None = None
    ) -> PriceBook | LayeredPriceBook:
        """Price book used for regular prices.

        retailer given: that retailer's book; else the main branch's retailer book, or the
        general 1.2 book without a main branch.
        """
        if retailer is None:
            retailer = self.main_retailer
            if retailer is None:
                return self.price_book
        return self.store_book(retailer)

    def offer_entry(
        self: EssensplanerManager, offer: dict[str, Any], name: str
    ) -> PriceEntry | None:
        """Price entry of an offer; without a size (e.g. said by voice: "Hackfleisch bei Lidl
        für 2,49") the pack of that store's regular price of the product is assumed."""
        entry = offer_as_entry(offer)
        if entry is not None or offer.get("price") is None:
            return entry
        retailer = self.offer_retailer(offer)
        regular = self.regular_book(retailer).lookup(name)
        if regular is None:
            return None
        try:
            price = float(offer["price"])
        except (TypeError, ValueError):
            return None
        amount = regular.amount
        if (
            not regular.real
            and regular.unit in ("g", "ml")
            and amount < 1000
            and regular.price <= price < regular.price / amount * 1000
        ):
            amount = 1000.0  # an offer above the usual pack's price is one for a kilo (1.9.0)
        return PriceEntry(
            name=str(offer.get("product") or offer.get("title") or name),
            amount=amount,
            unit=regular.unit,
            price=price,
            source="offer",
            store=offer.get("store"),
            spice=regular.spice,
            offer=offer,
            store_id=retailer,
        )

    def best_price(
        self: EssensplanerManager,
        name: str,
        day: date | None = None,
        retailer: str | None = None,
        product_id: Any = None,
    ) -> tuple[PriceEntry | None, PriceEntry | None]:
        """(cheapest usable entry, regular entry) for an ingredient.

        retailer: compare with that retailer's prices and offers only. Without it the main
        branch's prices (or the general prices) and the offers of all selected stores.
        product_id (1.11): the article it is bought as – then its price counts
        (linked_price()), never one of something with a similar name; (None, None) when
        nobody knows one.
        """
        if self.linked_article(product_id) is not None:
            found = self.linked_price(product_id, name, day, retailer)
            if found is None:
                own = self._typed_price(name, retailer)
                return own, own
            return found.entry, found.regular
        regular = self.regular_book(retailer).lookup(name)
        best = regular
        best_unit = unit_price(regular) if regular else None
        for offer in self.offers_for(name, day or self.today(), retailer=retailer):
            entry = self.offer_entry(offer, name)
            if entry is None:
                continue
            per = unit_price(entry)
            if per is None:
                continue
            if (
                best_unit is None
                or (per[1] == best_unit[1] and per[0] < best_unit[0])
                or (best is regular and regular is None)
            ):
                best, best_unit = entry, per
            elif (
                per[1] != best_unit[1]
                and best is regular
                and regular is not None
                and regular.source == "default"
            ):
                # different units (e.g. Stück vs g): trust the offer over a rough estimate
                best, best_unit = entry, per
        return best, regular

    # ------------------------------------------------------------------
    # Articles (1.11): an ingredient or shopping item with a product_id
    # ------------------------------------------------------------------

    def linked_article(self: EssensplanerManager, product_id: Any) -> dict[str, Any] | None:
        """The product an ingredient or a shopping item is bought as (its product_id); None
        without one, or when the product database does not know it (any more)."""
        store = getattr(self, "products", None)
        return store.get(product_id) if store is not None and product_id else None

    def linked_price(
        self: EssensplanerManager,
        product_id: Any,
        name: str,
        day: date | None = None,
        retailer: str | None = None,
        category: str | None = None,
    ) -> ArticlePrice | None:
        """What the article of an ingredient costs for a meal on a day (products.
        linked_price()); its offers count like those of offers_for(): valid on the day it is
        bought with shopping days, else up to three days before."""
        from .products import linked_price

        day, lead_days, offers = day or self.today(), 3, True
        if self.shopping_days:
            buy, lead_days = self.buy_day(name, day, category), 0
            offers = buy is not None
            day = buy or shopping_day_for(self, day)
        return linked_price(
            self, product_id, day, lead_days=lead_days, retailer=retailer, offers=offers, name=name
        )

    def _typed_price(
        self: EssensplanerManager, name: str, retailer: str | None = None
    ) -> PriceEntry | None:
        """A real price stored under the full name of an article nobody knows a price of."""
        entry = self.regular_book(retailer).lookup(name)
        if entry is None or not entry.real or ingredient_key(entry.name) != ingredient_key(name):
            return None
        return entry

    # ------------------------------------------------------------------
    # Costs
    # ------------------------------------------------------------------

    def _offer_day_key(self: EssensplanerManager, day: date) -> Any:
        """Days with the same usable offers share cached costs."""
        if not self.offers:
            return "-"
        cache = self._offer_day_cache
        if self.shopping_days:
            # 1.9.0: the offers of the shopping day – and how long before the meal it is
            # (what does not keep that long is not bought then)
            shop = shopping_day_for(self, day)
            if ("shop", shop) not in cache:
                cache[("shop", shop)] = frozenset(
                    o.get("id") for o in self.offers if offer_valid_on(o, shop, 0)
                )
            valid = cache[("shop", shop)]
            return (valid, max(0, (day - shop).days)) if valid else valid
        if day not in cache:
            cache[day] = frozenset(o.get("id") for o in self.offers if offer_valid_on(o, day))
        return cache[day]

    def recipe_cost(
        self: EssensplanerManager,
        recipe: dict[str, Any],
        servings: int | None = None,
        day: date | None = None,
    ) -> dict[str, Any]:
        """Estimated cost of a recipe (proportional to the used amounts).

        1.11: an ingredient with an article (product_id) costs what this article costs; its
        item gets product {id, title, store, retailer, price, state (offer | price | last |
        coming), seen}. An ingredient without any price is estimated by its sort of food
        (source "rough", rough True; its name stays in unknown), and one without an amount
        counts as one pack when nothing else costs anything: a recipe is only free when it
        needs nothing but the pantry (salt, water).
        """
        self._ensure_price_context()
        base = recipe.get("servings") or self.default_servings
        target = servings or base
        day = day or self.today()
        cache_key = (recipe["id"], recipe.get("updated"), target, self._offer_day_key(day))
        stamp = None
        if any(i.get("product_id") for i in recipe.get("ingredients", [])):
            # the prices of its articles change with the product database and by the day
            cache_key = (*cache_key, day)
            stamp = (getattr(self.products, "revision", 0), self.today())
        known = self._cost_cache.get(cache_key)
        if known is not None and known[0] == stamp:
            return known[1]
        factor = target / base if base else 1
        total = 0.0
        regular_total = 0.0
        unknown: list[str] = []
        on_offer: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []

        def add(ingredient: dict[str, Any]) -> None:
            nonlocal total, regular_total
            name = ingredient["name"]
            cost, regular_cost, entry, article = self._ingredient_price(ingredient, day)
            total += cost
            regular_total += regular_cost
            if entry.source == SOURCE_ROUGH:
                unknown.append(name)
            item = {"name": name, "cost": round(cost, 2), "source": entry.source}
            if article is not None:
                item["product"] = article
            if entry.offer:
                item["offer"] = _offer_short(entry.offer)
                on_offer.append({"ingredient": name, **_offer_short(entry.offer)})
            items.append(item)

        without: list[dict[str, Any]] = []  # an ingredient without an amount
        for raw in recipe.get("ingredients", []):
            ingredient = scale_ingredient(raw, factor)
            name = ingredient.get("name", "")
            if not name or is_pantry_item(name, self.pantry):
                continue
            if ingredient.get("amount") is None:
                without.append(ingredient)
            else:
                add(ingredient)
        if total < 0.005:
            for ingredient in without:
                add(ingredient)
        if items:
            total = max(total, 0.01)
            regular_total = max(regular_total, total if total <= 0.01 else 0.0)
        result = {
            "total": round(total, 2),
            "per_serving": round(max(total / target, 0.01 if items else 0.0), 2)
            if target
            else None,
            "servings": target,
            "regular_total": round(regular_total, 2),
            "savings": round(max(0.0, regular_total - total), 2),
            "on_offer": on_offer,
            "unknown": unknown,
            "items": sorted(items, key=lambda i: -i["cost"]),
            "estimate": True,
            "rough": any(i["source"] == SOURCE_ROUGH for i in items),
        }
        self._cost_cache[cache_key] = (stamp, result)
        return result

    def _ingredient_price(
        self: EssensplanerManager, ingredient: dict[str, Any], day: date
    ) -> tuple[float, float, PriceEntry, dict[str, Any] | None]:
        """(cost, regular cost, the price it is from, its article (article_view()) if it has
        one) of an ingredient of a recipe (1.11). Without an amount one pack; without a price
        an estimate by its sort of food (SOURCE_ROUGH) – never nothing."""
        from .ready import rough_entry  # imports the catalog, which needs this module

        name, article = ingredient["name"], None
        if self.linked_article(ingredient.get("product_id")) is not None:
            found = self.linked_price(
                ingredient["product_id"], name, day, None, ingredient.get("category")
            )
            if found is not None:
                from .products import article_view

                best, regular = found.entry, found.regular
                article = article_view(found)
            else:
                best = regular = self._typed_price(name)
        else:
            best, regular = self.best_price(name, day)
        for entry in (best, regular):
            if entry is None:
                continue
            cost = _cost_of(ingredient, entry)
            if cost is None:
                continue
            usual = _cost_of(ingredient, regular) if regular is not None else None
            return cost, usual if usual is not None else cost, entry, article
        category = ingredient.get("category")
        rough = PriceEntry(**rough_entry(name, category), source=SOURCE_ROUGH)
        packs = 1.0
        if ingredient.get("amount") is not None:
            key = ingredient_key(name)
            amount, unit = to_pricing_base(
                ingredient["amount"], ingredient.get("unit") or "", ingredient.get("note", ""), key
            )
            packs = rough_need({unit: amount or 0.0}, key, rough, category or guess_category(name))
        cost = packs * rough.price
        return cost, cost, rough, article

    def plan_costs(self: EssensplanerManager, start: date, days: int) -> dict[str, Any]:
        """Cost of the planned meals in a date range.

        1.5: the occasions of a day are part of its total ({id, title, emoji, cost});
        occasions_total is their share (see week_overview() for the budget). 1.11: a coming
        meal the stock covers completely has "home" True – its cost is what the food is
        worth, nothing of it is bought any more (it is not part of the till).
        """
        from .occasions import occasion_cost, occasions_on, template_info

        out_days = []
        total = 0.0
        savings = 0.0
        occasions_total = 0.0
        home = self.home_meals()
        for offset in range(max(1, days)):
            day = start + timedelta(days=offset)
            day_total = 0.0
            meals = []
            occasions = []
            for occasion in occasions_on(self, day):
                cost = occasion_cost(self, occasion)["total"]
                day_total += cost
                occasions_total += cost
                occasions.append(
                    {
                        "id": occasion["id"],
                        "title": occasion["title"],
                        "emoji": template_info(occasion.get("template"))["emoji"],
                        "cost": cost,
                    }
                )
            planned = self.plan.get(day.isoformat(), {})
            for view in self.day_meals(day):
                # 1.5.1: with the extras and the leftovers (the cooking day pays for them)
                cost = self.entry_cost(day, view["meal"], planned[view["meal"]])
                if cost is None:
                    meals.append({**_meal_short(view), "cost": None})
                    continue
                day_total += cost["total"]
                savings += cost["savings"]
                meal = {**_meal_short(view), "cost": cost["total"], "on_offer": cost["on_offer"]}
                if cost["leftover"]:
                    meal["leftover"] = True
                if (day.isoformat(), view["meal"]) in home:
                    meal["home"] = True
                meals.append(meal)
            total += day_total
            out_days.append(
                {
                    "date": day.isoformat(),
                    "total": round(day_total, 2),
                    "meals": meals,
                    "occasions": occasions,
                }
            )
        return {
            "start": start.isoformat(),
            "days": out_days,
            "total": round(total, 2),
            "savings": round(savings, 2),
            "occasions_total": round(occasions_total, 2),
        }

    def home_meals(self: EssensplanerManager) -> frozenset[tuple[str, str]]:
        """inventory.home_meals() – once for every change."""
        cache_key = (self.today(), getattr(self.products, "revision", 0))
        cached = self._home_cache
        # (plan_with() and purchase() put another plan and stock there for a while)
        if cached is None or cached[0] != cache_key or cached[1] is not self.plan:
            cached = self._home_cache = (cache_key, self.plan, home_meals(self))
        return cached[2]

    def _note_spent(self: EssensplanerManager, updated: bool = False) -> None:
        """Remember what the ticked-off shopping of the plan cost once it is in the stock or
        waits for its review (1.9.0): the next list does not buy it again, and its item may
        be cleared – the money of the week is spent all the same. The item keeps the id of
        its record ("spent"): put away later, ticked off again, or on a new list, it counts
        once; unticked it is forgotten, and so is what was cleared before its review. What
        does not go into the stock is still on the next list. updated: the first start with
        1.9.0, see _weeks_for()."""
        waits = {id(item) for item in waiting(self, self.shopping)}
        for item in self.shopping:
            rid = item.get("spent")
            known = [records[rid] for records in self.week_spent.values() if rid in records]
            stocked = isinstance(item.get("stocked"), dict)
            price = 0.0
            if (
                item.get("status") == "completed"
                and item.get("source") == "plan"
                and not item.get("occasion_id")
                and (stocked or id(item) in waits)
            ):
                price = float(item.get("price") or 0.0) * _plan_share(item)
            if price < 0.005:
                if rid:
                    del item["spent"]
                    for records in self.week_spent.values():
                        records.pop(rid, None)
                continue
            if not rid:
                item["spent"] = rid = uuid.uuid4().hex[:12]
                for week, share in self._weeks_for(item, updated).items():
                    record = {"key": item["key"], "price": round(price * share, 4)}
                    self.week_spent.setdefault(week, {})[rid] = record
                    known.append(record)
            elif before := sum(record["price"] for record in known):
                for record in known:  # another count of a ticked-off item
                    record["price"] = round(record["price"] * price / before, 4)
            for record in known:
                record.pop("waiting", None)
                if not stocked:
                    record["waiting"] = True
        listed = {item.get("spent") for item in self.shopping}
        today = self.today()
        first = today - timedelta(days=today.weekday() + 7 * SPENT_WEEKS)
        weeks: dict[str, dict[str, dict[str, Any]]] = {}
        for week, records in self.week_spent.items():
            kept = {r: v for r, v in records.items() if r in listed or not v.get("waiting")}
            if kept and week >= first.isoformat():
                weeks[week] = kept
        self.week_spent = weeks

    def _weeks_for(
        self: EssensplanerManager, item: dict[str, Any], updated: bool = False
    ) -> dict[str, float]:
        """The calendar weeks (their Monday) a shopping item is for, with the share of each:
        by the coming meals it was bought for, else the week in which they were cooked (it
        was ticked off late), else – the plan is another one by now – by what the coming
        meals need of it, else this week. updated: ticked off some time before 1.9.0, only
        the meals it was bought for tell the week ({} when there are none)."""
        today = self.today()
        units = item.get("amounts") or {}
        names = set(item.get("recipes") or [])
        span = item.get("span")
        own: dict[str, float] = {}
        others: dict[str, float] = {}
        cooked = ""
        for offset in range(-7 - today.weekday(), NEED_DAYS):
            day = today + timedelta(days=offset)
            week = (day - timedelta(days=day.weekday())).isoformat()
            if day >= today and span and not span[0] <= day.isoformat() <= span[1]:
                continue  # the same dish in another week: not bought for it
            for meal, entry in self.plan.get(day.isoformat(), {}).items():
                for ingredient, recipe in self.entry_ingredients(day, meal, entry)[0]:
                    if ingredient_key(str(ingredient.get("name") or "")) != item["key"]:
                        continue
                    if day < today or entry.get("cooked"):
                        if recipe in names:
                            cooked = week
                        continue
                    amount, unit = to_base(ingredient.get("amount"), ingredient.get("unit") or "")
                    needs = own if recipe in names else others
                    needs[week] = needs.get(week, 0.0) + (
                        amount if amount and unit in units else 1.0
                    )
        needs = own or ({cooked: 1.0} if cooked else {}) or ({} if updated else others)
        if not needs and not updated:
            return {(today - timedelta(days=today.weekday())).isoformat(): 1.0}
        total = sum(needs.values())
        return {week: need / total for week, need in needs.items()}

    def booked(self: EssensplanerManager, item: dict[str, Any]) -> dict[str, float]:
        """What of the price of a ticked-off item is remembered as spent already
        (_note_spent()), per calendar week: {} when nothing is."""
        rid = item.get("spent")
        if item.get("status") != "completed" or not rid:
            return {}
        found = {
            week: records[rid]["price"]
            for week, records in self.week_spent.items()
            if rid in records and records[rid]["price"] > 0
        }
        price = float(item.get("price") or 0.0) * _plan_share(item)
        total = sum(found.values())
        return {week: price * part / total for week, part in found.items()}

    def week_till(self: EssensplanerManager, start: date) -> float:
        """What a calendar week (from Monday) costs at the till (1.9.0): the coming meals as
        the shopping list buys them – whole packs, after the stock (purchase()) –, what was
        bought for the week already (_note_spent()), and the meals that are over by what they
        used of anything else. The number the preview of a week shows, so that both stay the
        same. What is ticked off counts once, in the week it was bought for. Kept until
        something changes."""
        from .occasions import occasion_cost, occasions_on

        today = self.today()
        # (a price of the product database changes the total, too)
        cache_key = (start, today, getattr(self.products, "revision", 0))
        cached = self._till_cache.get(cache_key)
        if cached is not None:
            return cached
        total = 0.0
        unpriced = 0
        with_occasions = self.occasions_in_budget
        used: dict[str, float] = {}
        for offset in range(7):
            day = start + timedelta(days=offset)
            if day > today:
                break
            for meal, entry in self.plan.get(day.isoformat(), {}).items():
                if day < today or entry.get("cooked"):
                    total += self._used_cost(day, meal, entry, used)
            if day < today and with_occasions:
                total += sum(occasion_cost(self, o)["total"] for o in occasions_on(self, day))
        records = self.week_spent.get(start.isoformat(), {})
        again: set[str] = set()
        bought: set[str] = set()
        end = start + timedelta(days=6)
        if end >= today:
            first = max(start, today)
            list_ = self.purchase(first, (end - first).days + 1, include_occasions=with_occasions)
            for item in list_["list"]:
                paid = sum(self.booked(item).values())
                if paid:
                    bought.add(item["key"])  # (another article of the same name, 1.11)
                elif item.get("occasion_amounts"):
                    again.add(item["key"])  # an occasion's shopping is bought anyway
                total += (item.get("price") or 0.0) - paid
                if item.get("price") is None and not paid and item["status"] != "completed":
                    unpriced += 1
            for occasion in list_.get("occasions_separate") or []:
                total += self.own_list_cost(occasion["id"])
        total += _beyond(records.values(), used, again - bought)
        self._till_cache[cache_key] = total = round(total, 2)
        self._till_unpriced[cache_key] = unpriced
        return total

    def week_unpriced(self: EssensplanerManager, start: date) -> int:
        """How many things the week still needs that nobody knows a price of (1.11): they come
        on top of week_till(), as the preview of a week says it, too."""
        self.week_till(start)
        key = (start, self.today(), getattr(self.products, "revision", 0))
        return self._till_unpriced.get(key, 0)

    def own_list_cost(self: EssensplanerManager, occasion_id: str) -> float:
        """An occasion with its own shopping list in use: what stands on it, ticked off or not."""
        from .occasions import occasion_cost

        own = [i for i in self.shopping if i.get("occasion_id") == occasion_id]
        listed = sum(i.get("price") or 0.0 for i in own)
        return listed or occasion_cost(self, self.occasions[occasion_id])["total"]

    def _used_cost(
        self: EssensplanerManager,
        day: date,
        meal: str,
        entry: dict[str, Any],
        used: dict[str, float],
    ) -> float:
        """What a meal that is over used; used gets it per ingredient key."""
        cost = self.entry_cost(day, meal, entry)
        if cost is None:
            return 0.0
        rough = 0.0
        for item in cost["items"]:
            if item["source"] == SOURCE_ROUGH:
                rough += item["cost"]  # had no price on the list either (1.11)
                continue
            key = ingredient_key(item["name"])
            used[key] = used.get(key, 0.0) + item["cost"]
        return max(0.0, float(cost["total"]) - rough)

    def spent_before(self: EssensplanerManager, day: date, exact: bool = False) -> float:
        """What the calendar week of a day costs apart from the shopping for its meals from
        that day on: the meals that are over by what they used, what else was bought for the
        week, and the coming meals before the day. exact: these by what the shopping gets
        dearer with them (week_till() without the list from the day on), else – faster, for
        the search – by what they use, and without what waits for its review: it is not in
        the stock yet."""
        monday, today = day - timedelta(days=day.weekday()), self.today()
        used: dict[str, float] = {}
        total = 0.0
        for offset in range(day.weekday() + 1):
            before = monday + timedelta(days=offset)
            for meal, entry in self.plan.get(before.isoformat(), {}).items():
                if entry.get("cooked") or (before < day and (before < today or not exact)):
                    total += self._used_cost(before, meal, entry, used)
        first = max(monday, today)
        if exact and first < day:
            total += self._to_buy(first) - self._to_buy(day)
        records = self.week_spent.get(monday.isoformat(), {}).values()
        return total + _beyond((r for r in records if exact or not r.get("waiting")), used)

    def _to_buy(self: EssensplanerManager, day: date) -> float:
        """What the meals from a day to the end of its week still cost at the till."""
        items = self.purchase(day, 7 - day.weekday(), include_occasions=False)["list"]
        return sum((i.get("price") or 0.0) - sum(self.booked(i).values()) for i in items)

    def week_overview(
        self: EssensplanerManager, day: date | None = None, till: bool = True
    ) -> dict[str, Any]:
        """Costs of the calendar week (Mon–Sun) containing `day`, incl. budget. total: what
        the meals use; till (1.9.0): what the week costs at the till (week_till()) – the
        budget is compared with it. till False: only what the meals use (faster)."""
        day = day or self.today()
        start = day - timedelta(days=day.weekday())
        costs = self.plan_costs(start, 7)
        budget = self.weekly_budget
        # 1.5: occasions count toward the budget unless switched off (occasions_in_budget)
        counted = costs["total"]
        if not self.occasions_in_budget:
            counted = round(counted - costs["occasions_total"], 2)
        costs["end"] = (start + timedelta(days=6)).isoformat()
        costs["budget"] = budget
        if till:
            costs["till"] = counted = self.week_till(start)
            costs["no_price"] = self.week_unpriced(start)  # they come on top (1.11)
        costs["budget_total"] = round(counted, 2)
        costs["occasions_in_budget"] = self.occasions_in_budget
        costs["remaining"] = round(budget - counted, 2) if budget else None
        costs["over_budget"] = bool(budget and counted > budget)
        return costs

    # ------------------------------------------------------------------
    # Planning helpers
    # ------------------------------------------------------------------

    def _variety_signature(self: EssensplanerManager, recipe: dict[str, Any]) -> set[str]:
        signature = self.recipe_tags_folded(recipe) & VARIETY_TAGS
        for ingredient in recipe.get("ingredients", []):
            if (ingredient.get("category") or guess_category(ingredient.get("name", ""))) == (
                "Fleisch & Fisch"
            ):
                key = ingredient_key(ingredient.get("name", ""))
                if key:
                    signature.add(f"protein:{key.split()[-1]}")
                break
        return signature

    def _neighbour_signatures(
        self: EssensplanerManager, day: date, extra: dict[str, set[str]] | None = None
    ) -> list[tuple[int, set[str]]]:
        found: list[tuple[int, set[str]]] = []
        for offset in (-2, -1, 1, 2):
            other = (day + timedelta(days=offset)).isoformat()
            for entry in self.plan.get(other, {}).values():
                recipe = self.recipe(entry.get("recipe_id"))
                if recipe:
                    found.append((abs(offset), self._variety_signature(recipe)))
            if extra and other in extra:
                found.append((abs(offset), extra[other]))
        return found

    def economy_weight(
        self: EssensplanerManager,
        recipe: dict[str, Any],
        day: date,
        strategy: str | None = None,
        target_cost: float | None = None,
        median_cost: float | None = None,
        servings: int | None = None,
        neighbours: list[tuple[int, set[str]]] | None = None,
    ) -> float:
        """Multiplier for suggestion weights: offers, budget and variety."""
        strategy = strategy if strategy in _STRATEGY_WEIGHTS else self.strategy
        offer_factor, budget_penalty, cheap_exp, variety_penalty, _ = _STRATEGY_WEIGHTS[strategy]
        weight = 1.0
        cost = self.recipe_cost(recipe, servings or self.default_servings, day)
        if cost["total"] > 0:
            share = sum(i["cost"] for i in cost["items"] if i.get("offer")) / cost["total"]
            if cost["on_offer"]:
                weight *= 1 + offer_factor * min(1.0, share + 0.15 * len(cost["on_offer"]))
            if target_cost:
                ratio = cost["total"] / target_cost
                if ratio > 1:
                    weight /= 1 + (ratio - 1) * budget_penalty
                else:
                    weight *= 1 + (1 - ratio) * (0.6 if strategy == STRATEGY_CHEAP else 0.25)
            if median_cost and cheap_exp:
                weight *= (median_cost / max(cost["total"], 0.5)) ** cheap_exp
        if neighbours:
            signature = self._variety_signature(recipe)
            for distance, other in neighbours:
                overlap = signature & other
                if overlap:
                    weight *= variety_penalty if distance == 1 else (1 + variety_penalty) / 2
        return max(weight, 0.001)

    def median_cost(
        self: EssensplanerManager, day: date, servings: int | None = None
    ) -> float | None:
        """Median recipe cost (for 'cheap' weighting)."""
        values = [
            self.recipe_cost(r, servings or self.default_servings, day)["total"]
            for r in self.recipes.values()
        ]
        values = [v for v in values if v > 0]
        return statistics.median(values) if values else None

    def budget_target(
        self: EssensplanerManager, day: date, meals: int | list[str] = 1
    ) -> float | None:
        """Target cost for one more meal in the week of `day`, given the budget: what is
        left of it for the meals that are still free. meals: the meals that are planned
        (1.9.0: a planned breakfast does not fill the dinner, days without cooking and
        meals that are over cost nothing) or how many a day."""
        budget = self.weekly_budget
        if not budget:
            return None
        week = self.week_overview(day, till=False)
        free = 0
        start = date.fromisoformat(week["start"])
        for offset in range(7):
            current = start + timedelta(days=offset)
            if current < self.today():
                continue
            planned = self.plan.get(current.isoformat(), {})
            if isinstance(meals, int):
                free += max(0, meals - len(planned))
                continue
            free += sum(
                1
                for meal in meals
                if meal not in planned
                and self.cooks_on(current, meal)
                and not self.meal_over(current, meal)
            )
        remaining = budget - week["budget_total"]
        return max(remaining, 0.5) / max(free, 1)

    # ------------------------------------------------------------------
    # Shopping list prices
    # ------------------------------------------------------------------

    def price_shopping_items(
        self: EssensplanerManager, items: list[dict[str, Any]], day: date
    ) -> float:
        """Add price/offer info to aggregated shopping items (day: the first day of the
        list; an item with its own "cook_day" for that one). Returns the total."""
        total = 0.0
        for item in items:
            best, regular = self.best_price(
                item["name"], self.item_cook_day(item, day), product_id=item.get("product_id")
            )
            item["price"] = None
            item["offer"] = None
            for entry in (best, regular):
                if entry is None:
                    continue
                result = package_cost(item["amounts"], item["key"], entry, item.get("category"))
                if result is None:
                    continue
                item["price"], item["packs"] = result
                if entry.offer:
                    item["offer"] = _offer_short(entry.offer)
                break
            if item["price"] is not None:
                total += item["price"]
        return round(total, 2)

    # ------------------------------------------------------------------
    # Prices & offers management
    # ------------------------------------------------------------------

    def set_price(
        self: EssensplanerManager,
        name: str,
        price: float,
        amount: float = 1,
        unit: str = "Stück",
        store: str | None = None,
    ) -> dict[str, Any]:
        """Store an own price for an ingredient.

        Without a store: the general own price (applies at every store without an own price).
        With a known store: that retailer's store price. While no main branch is set (1.2
        behaviour) it is also stored as general price with the store as label – but never
        over a general price without store label (that one stays the price everywhere).
        """
        key = ingredient_key(name)
        store = self.store_text(store) if store else None  # "Hauptladen" -> "Aldi Süd"
        retailer = self.resolve_store(store) if store else None
        entry: dict[str, Any] = {
            "name": name.strip(),
            "price": round(float(price), 2),
            "amount": float(amount or 1),
            "unit": unit or "Stück",
            "store": store or None,
            "updated": dt_util.utcnow().isoformat(),
        }
        if retailer:
            stored = self._put_store_price(retailer, name, price, amount, unit)
            # a plain "Aldi" that only the postcode decided is a guess (follows the branch)
            certain = resolve_retailer(store, self._branch_retailers())
            if not certain:
                stored["guessed"] = True
            current = self.prices_user.get(key)
            if self.main_retailer is None and not (current and not current.get("store")):
                if certain:
                    entry["retailer"] = certain
                self.prices_user[key] = entry
            entry = {**stored, "store": store, "retailer": retailer}
        else:
            self.prices_user[key] = entry
        self._invalidate_prices()
        self._after_price_change("prices")
        return entry

    def remove_price(self: EssensplanerManager, name: str, store: str | None = None) -> bool:
        """Remove an own price (falls back to the estimate).

        With a known store: remove that store's price (and the own price labelled with it).
        Without a store: the general own price and the copy of it in the price list of its
        store label (made by the 1.3 upgrade or by set_price with a store).
        """
        key = ingredient_key(name)
        store = self.store_text(store) if store else None
        retailer = self.resolve_store(store) if store else None
        if retailer:
            removed = self._pop_store_price(retailer, key, name)
        else:
            if key not in self.prices_user:
                key = _key_by_name(self.prices_user, name) or key
            general = self.prices_user.pop(key, None)
            removed = general is not None
            if isinstance(general, dict) and general.get("store"):
                label = general.get("retailer") or self.resolve_store(general["store"])
                bucket = self.store_prices_user.get(label or "") or {}
                copy = bucket.get(key)
                if copy and (
                    copy.get("migrated")
                    or (copy.get("price"), copy.get("amount"), copy.get("unit"))
                    == (general.get("price"), general.get("amount"), general.get("unit"))
                ):
                    del bucket[key]
                    if not bucket:
                        del self.store_prices_user[label]
        if removed:
            self._invalidate_prices()
            self._after_price_change("prices")
        return removed

    def add_offer(
        self: EssensplanerManager,
        product: str,
        store: str,
        price: float,
        pack_text: str | None = None,
        valid_from: date | None = None,
        valid_to: date | None = None,
        old_price: float | None = None,
    ) -> dict[str, Any]:
        """Add an offer by hand (or by voice).

        Without valid_to it ends with the leaflet week (the coming Saturday): an offer
        without an end would move items to that store for good. A store text naming one
        branch ("Hauptladen", an own label like "Lidl Arbeit") stores the offer for that
        branch (its chain as store); a chain name ("Lidl") for all branches of the chain.
        """
        if valid_to is None:
            valid_to = leaflet_week_end(max(valid_from or self.today(), self.today()))
        branch = self.named_branch(store)
        if branch is not None and not branch.get("retailer"):
            branch = None
        if branch is not None:
            store = retailer_name(branch["retailer"])
        offer = manual_offer(product, store, price, pack_text, valid_from, valid_to, old_price)
        # ids come from the clock: keep them unique (offers added in the same millisecond)
        known = {o.get("id") for o in self.offers}
        while offer["id"] in known:
            offer["id"] = f"man_{int(offer['id'][4:]) + 1}"
        # a plain "Aldi" is not stored: it follows the Aldi branch (see offer_retailer())
        offer["retailer"] = self._certain_offer_retailer(offer)
        if branch is not None:
            offer["retailer"] = branch["retailer"]
            offer["store_id"] = branch["retailer"]
            offer["branch_id"] = branch["id"]
        # also match recipe ingredients (e.g. offer "Hähnchenbrustfilet" -> "Hähnchenbrust")
        keys = set(offer["keys"])
        for recipe in self.recipes.values():
            for ingredient in recipe.get("ingredients", []):
                ikey = ingredient_key(ingredient.get("name", ""))
                if ikey and offer_matches(product, ikey):
                    keys.add(ikey)
        offer["keys"] = sorted(self.offer_keys({**offer, "keys": sorted(keys)}))
        self.tag_offer_branches([offer])
        self.offers.append(offer)
        self._invalidate_prices()
        self._after_price_change("offers")
        return offer

    def remove_offer(self: EssensplanerManager, offer_id: str) -> bool:
        """Delete an offer."""
        before = len(self.offers)
        self.offers = [o for o in self.offers if o.get("id") != offer_id]
        if len(self.offers) != before:
            self._invalidate_prices()
            self._after_price_change("offers")
            return True
        return False

    def replace_source_offers(
        self: EssensplanerManager,
        source: str,
        offers: list[dict[str, Any]],
        meta: dict[str, Any] | None,
    ) -> None:
        """Replace all offers of one source (e.g. after a marktguru refresh).

        Tags the offers with the branches they apply to and learns regular prices from
        old prices: like 1.2 as general learned prices, and per retailer (with history).
        meta becomes offers_meta (marktguru); the chain sources (EDEKA, ALDI SÜD) pass None
        and keep their status in price_sources_meta.
        """
        today = self.today().isoformat()
        kept = [
            o
            for o in self.offers
            if o.get("source") != source and (o.get("valid_to") or "9999") >= today
        ]
        for offer in offers:
            if not offer.get("retailer"):
                offer["retailer"] = self._certain_offer_retailer(offer)
            # canned tomatoes found for "Tomaten" get their own key (not fresh tomatoes)
            offer["keys"] = self.offer_keys(offer)
        self.offers = kept + offers
        self.tag_offer_branches()
        # learn regular prices from offers with an old price (1.2: general learned prices)
        for offer in offers:
            if offer.get("old_price") and offer.get("pack_amount") and offer.get("keys"):
                for key in offer["keys"]:
                    self.prices_learned[key] = {
                        "name": offer.get("product") or key,
                        "price": offer["old_price"],
                        "amount": offer["pack_amount"],
                        "unit": offer["pack_unit"],
                        "store": offer.get("store"),
                        "updated": dt_util.utcnow().isoformat(),
                    }
        learned = self.learn_from_offers(offers)
        if meta is not None:
            meta["learned"] = learned
            self.offers_meta = meta
        self._invalidate_prices()
        self._after_price_change("offers")

    def cleanup_offers(self: EssensplanerManager) -> bool:
        """Drop expired offers. Returns True if one was removed."""
        today = self.today().isoformat()
        before = len(self.offers)
        self.offers = [o for o in self.offers if (o.get("valid_to") or "9999") >= today]
        if len(self.offers) != before:
            self._invalidate_prices()
            return True
        return False

    def offer_search_terms(self: EssensplanerManager, limit: int = 40) -> list[tuple[str, str]]:
        """Ingredients worth looking up: watchlist, open items added by hand (up to
        MAX_SHOPPING_TERMS, any aisle), planned (also the occasions of the next 14 days),
        favourites, frequent. Drinks only when planned (a meal's drinks, an occasion's
        drinks or ingredients) or on the watchlist (1.5)."""
        from .occasions import occasion_entries, occasions_between

        scores: dict[str, float] = {}
        names: dict[str, str] = {}

        def add(name: str, score: float, drinks: bool = False) -> None:
            key = ingredient_key(name)
            if not key or is_pantry_item(name, self.pantry):
                return
            category = guess_category(name)
            if category not in _OFFER_CATEGORIES and not (drinks and category == DRINKS_CATEGORY):
                return
            scores[key] = scores.get(key, 0) + score
            names.setdefault(key, name)

        today = self.today()
        for offset in range(14):
            for entry in self.plan.get((today + timedelta(days=offset)).isoformat(), {}).values():
                recipe = self.recipe(entry.get("recipe_id"))
                for ingredient in (recipe or {}).get("ingredients", []):
                    add(ingredient.get("name", ""), 5, drinks=True)
                for drink in entry.get("drinks") or []:
                    if isinstance(drink, dict) and drink.get("title"):
                        add(str(drink["title"]), 5, drinks=True)
                for extra in entry.get("extras") or []:  # 1.5.1
                    part = self.recipe(extra.get("recipe_id")) or {}
                    for ingredient in part.get("ingredients", []):
                        add(ingredient.get("name", ""), 5, drinks=True)
        for occasion in occasions_between(self, today, today + timedelta(days=13)):
            for ingredient, _label in occasion_entries(self, occasion)[0]:
                add(str(ingredient.get("name") or ""), 6, drinks=True)
        for recipe in self.recipes.values():
            bonus = 2 if recipe.get("favorite") else 0
            for ingredient in recipe.get("ingredients", []):
                add(ingredient.get("name", ""), 1 + bonus)
        terms = [(w, ingredient_key(w)) for w in self.watchlist if ingredient_key(w)]
        seen = {k for _, k in terms}
        manual = 0
        for item in self.shopping:
            if manual >= MAX_SHOPPING_TERMS:
                break
            if item.get("source") == "plan" or item.get("status") == "completed":
                continue
            name = self._item_name(item)
            key = item.get("key") or ingredient_key(name)
            if not key or key in seen or is_pantry_item(name, self.pantry):
                continue
            terms.append((name, key))
            seen.add(key)
            manual += 1
        for key in sorted(scores, key=lambda k: -scores[k]):
            if key in seen:
                continue
            terms.append((names[key], key))
            seen.add(key)
            if len(terms) >= limit:
                break
        return terms[:limit]

    def offers_view(
        self: EssensplanerManager,
        when: str = "all",
        query: str | None = None,
        store: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Offers for display: when = current | upcoming | all.

        store: a chain ("Lidl"), an own branch label ("Lidl Arbeit") or "Hauptladen" (offers
        of that branch); without a matching branch a part of the store name (1.2).
        """
        from .catalog import leaflet_week_day
        from .products import offer_article

        today = self.today()
        # 1.5.1: like the leaflets – on Sunday the offers from Monday are this week's
        week = leaflet_week_day(today).isoformat()
        active = self.active_retailers()
        in_store = self._offer_store_filter(store) if store else None
        result = []
        for offer in self.offers:
            if not self._offer_in_scope(offer, None, active):
                continue
            start = (offer.get("valid_from") or "")[:10]
            end = (offer.get("valid_to") or "9999-12-31")[:10]
            if end < today.isoformat():
                continue
            is_current = not start or start <= week
            if when == "current" and not is_current:
                continue
            if when == "upcoming" and is_current:
                continue
            if (
                query
                and not offer_matches(
                    f"{offer.get('title')} {offer.get('description')}", ingredient_key(query)
                )
                and fold(query) not in fold(offer.get("title", ""))
            ):
                continue
            if in_store is not None and not in_store(offer):
                continue
            discount = None
            if offer.get("old_price") and offer["old_price"] > offer["price"]:
                discount = round((1 - offer["price"] / offer["old_price"]) * 100)
            recipes = self._recipes_using(offer.get("keys") or [])
            result.append(
                {
                    **offer,
                    "current": is_current,
                    "discount": discount,
                    "recipes": recipes[:5],
                    "recipe_count": len(recipes),
                }
            )
        result.sort(
            key=lambda o: (
                not o["current"],
                -(o["recipe_count"] > 0),
                -(o["discount"] or 0),
                o.get("valid_to") or "",
            )
        )
        # 1.11.0: its article in the product database (a tap opens it)
        return [{**offer, "article_id": offer_article(self, offer)} for offer in result[:limit]]

    def _offer_store_filter(
        self: EssensplanerManager, store: str
    ) -> Callable[[dict[str, Any]], bool]:
        """Test for offers of a store text (see offers_view())."""
        branches = [b for b in self._match_branches(store) if b.get("retailer")]
        if not branches:
            needle = fold(store)
            return lambda offer: needle in fold(offer.get("store", ""))
        retailers = {b["retailer"] for b in branches}
        ids = {b["id"] for b in branches}
        # the whole chain was asked for: all its offers (also those of other postcodes)
        whole_chain = all(
            b.get("id") in ids for b in self.selected_branches() if b.get("retailer") in retailers
        )

        def keep(offer: dict[str, Any]) -> bool:
            if self.offer_retailer(offer) not in retailers:
                return False
            return whole_chain or "branches" not in offer or bool(set(offer["branches"]) & ids)

        return keep

    def _recipes_using(self: EssensplanerManager, keys: list[str]) -> list[str]:
        """Names of the recipes using one of these ingredient keys (cached until recipes change)."""
        if not keys:
            return []
        cache_key = tuple(keys)
        cached = self._recipes_using_cache.get(cache_key)
        if cached is not None:
            return list(cached)
        names = []
        for recipe in self.recipes.values():
            for ingredient in recipe.get("ingredients", []):
                name = ingredient.get("name", "")
                ikey = ingredient_key(name)
                if ikey and any(
                    ikey == k or (offer_matches(name, k) and _same_food(k, name)) for k in keys
                ):
                    names.append(recipe["name"])
                    break
        result = sorted(names, key=fold)
        self._recipes_using_cache[cache_key] = result
        return list(result)

    def prices_view(self: EssensplanerManager) -> list[dict[str, Any]]:
        """All known prices (own, learned, estimates)."""
        result = []
        for entry in self.price_book.entries():
            per = unit_price(entry)
            result.append(
                {
                    **entry.as_dict(),
                    "key": ingredient_key(entry.name),
                    "unit_price": round(per[0], 5) if per else None,
                    "base_unit": per[1] if per else None,
                }
            )
        return result

    def economy_export(self: EssensplanerManager) -> dict[str, Any]:
        """Data for the panel."""
        from .receipts import receipts_summary  # the receipts module imports the mixins

        return {
            "budget": self.weekly_budget,
            "week": self.week_overview(),
            "next_week": self.week_overview(self.today() + timedelta(days=7)),
            "offers_source": self.offers_source,
            "offers_meta": self.offers_meta,
            "zip_code": self.zip_code,
            "stores": [{"id": s, "name": STORES.get(s, s)} for s in self.offer_stores],
            "strategy": self.strategy,
            "user_prices": self.prices_user,
            "retailers": [
                {"id": r, "name": retailer_name(r), "kind": info["kind"]}
                for r, info in RETAILERS.items()
            ],
            "active_retailers": self.active_retailers(),
            "main_branch": self.main_branch,
            "main_retailer": self.main_retailer,
            "price_sources": self.price_sources_view(),
            # all offers of the saved stores (1.4; the offers come via essensplaner/store_offers)
            "catalog": self.catalog.summary(self),
            # stored receipts and whether photos can be read (1.4; list: essensplaner/receipts)
            "receipts": receipts_summary(self),
        }

    def price_sources_view(self: EssensplanerManager) -> dict[str, Any]:
        """Status of the online sources besides marktguru: REWE online shop, ALDI SÜD
        (prices) and the EDEKA market offers."""
        # the adapters import the mixins
        from .aldi import aldi_status
        from .edeka import edeka_status
        from .rewe import rewe_status

        return {"rewe": rewe_status(self), "aldi": aldi_status(self), "edeka": edeka_status(self)}

    def shopping_from_items(
        self: EssensplanerManager, entries: list[tuple[dict[str, Any], str]]
    ) -> list[dict[str, Any]]:
        """Aggregate + price (helper used by generate_shopping_list)."""
        return aggregate(entries, self.pantry)


def _nonfood_offer(offer: dict[str, Any]) -> bool:
    """True for an offer of a drugstore / household product (1.4 aisles)."""
    product = str(offer.get("product") or offer.get("title") or "")
    return bool(product) and is_nonfood_category(guess_category(product))


def _key_by_name(items: dict[str, Any], name: str) -> str | None:
    """Key of the stored price whose product name is `name` (case and umlauts ignored)."""
    folded = fold(name)
    return next(
        (
            key
            for key, item in items.items()
            if isinstance(item, dict) and fold(str(item.get("name") or "")) == folded
        ),
        None,
    )


def shopping_day_for(manager: EssensplanerManager, day: date) -> date:
    """When the food for a meal on day is bought (1.9.0, option "Einkaufstage"): the last
    shopping day on or before it, not before today – today when none is left until then
    (somebody has to go). Without shopping days the day itself. A meal of a past day keeps
    the shopping day before it (its costs do not follow today's offers)."""
    today = manager.today()
    days = manager.shopping_days
    if not days:
        return max(day, today)
    for back in range(7):
        shop = day - timedelta(days=back)
        if day >= today > shop:
            break
        if shop.weekday() in days:
            return shop
    return today


def _cost_of(ingredient: dict[str, Any], entry: PriceEntry) -> float | None:
    """ingredient_cost(), without an amount one pack (a teaspoon of a spice)."""
    if ingredient.get("amount") is not None:
        return ingredient_cost(ingredient, entry)
    if entry.spice:
        return ingredient_cost({**ingredient, "amount": 1, "unit": "TL"}, entry)
    return entry.price


def _same_food(name: str, other: str, description: str = "") -> bool:
    """ready.same_food() (1.11)."""
    from .ready import same_food  # imports the catalog, which needs this module

    return same_food(name, other, description)


def _offers_food(offer: dict[str, Any], name: str) -> bool:
    """Is the product of an offer the sort of food an ingredient names? Its brand can tell,
    too: "Zitrone" of "Gaffels Fassbrause" is no lemon."""
    from .ready import only_tastes_of  # like _same_food()

    product = str(offer.get("product") or offer.get("title") or "")
    brand = str(offer.get("brand") or "")
    return _same_food(name, product, str(offer.get("description") or "")) and not (
        brand and only_tastes_of(name, f"{brand} {product}")
    )


def _offer_short(offer: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": offer.get("id"),
        "title": offer.get("title"),
        "store": offer.get("store"),
        "price": offer.get("price"),
        "old_price": offer.get("old_price"),
        "valid_to": offer.get("valid_to"),
        "valid_from": offer.get("valid_from"),
        "text": f"{offer.get('store')} {format_eur(offer.get('price'))}",
    }


def _meal_short(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "meal": view["meal"],
        "meal_label": view["meal_label"],
        "title": view["title"],
        "recipe_id": view.get("recipe_id"),
    }


__all__ = ["EconomyMixin", "category_rank", "format_ingredient", "load_default_prices"]
