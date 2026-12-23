"""Whole packs and perishable food (1.5.1, option "whole_packs").

Fresh things are bought in packs: a recipe that needs 100 g of a 200 g cup of cream leaves
an opened cup that is bad in a few days. This module knows

* how long food keeps (shelf(): fresh – a few days after opening –, medium, stable) and the
  usual pack of fresh things when no product or price says it (pack_of()),
* what the planned meals leave over (plan_packs(): the opened packs are followed through
  the days; a later meal uses the rest of an earlier one while it is good),
* the hints of a meal ("ganze Packung verwenden: 500 g statt 400 g Hackfleisch", "Rest:
  100 g Schmand – passt zu …", "♻️ verbraucht die restliche Sahne von Dienstag"),
* and how much a recipe counts in suggestions, the auto plan and "🔄 Neu vorschlagen"
  (factor(): clearly more when it uses up an opened pack, a little more when its fresh
  ingredients are whole packs).

Shelf-stable food (pasta, rice, cans, flour, oil, spices, frozen food) never counts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
import math
import re
from typing import TYPE_CHECKING, Any

from .const import CONF_WHOLE_PACKS, DEFAULT_WHOLE_PACKS
from .dates import WEEKDAY_NAMES
from .ingredients import fold, guess_category, ingredient_key, is_pantry_item
from .pricing import (
    LOOSE_CATEGORY,
    convert,
    loose_produce,
    offer_pack,
    pack_fit,
    pack_text,
    to_pricing_base,
)
from .quantity import natural_count, user_count

if TYPE_CHECKING:
    from .manager import EssensplanerManager

FRESH = "fresh"
MEDIUM = "medium"
STABLE = "stable"

# a rest of at most this share of the pack is cooked with the meal ("ganze Packung
# verwenden"); a bigger one is a rest worth a hint
WHOLE_SHARE = 0.3
# rests below this share of the pack (or this much) are no rest (rounding)
TINY_SHARE = 0.04
TINY = {"g": 10.0, "ml": 10.0, "Stück": 0.5}
# a rest smaller than this is no hint (half a leek)
REST_MIN = {"g": 50.0, "ml": 50.0, "Stück": 1.0}
# a recipe has to use at least this share of an opened pack's rest to count
USE_SHARE = 0.3
# suggestions: weight of a recipe that uses up a rest (1 + up to REST_BONUS per rest, at
# most REST_BONUS_MAX), and of one whose fresh ingredients are whole packs
REST_BONUS = 1.2
REST_BONUS_MAX = 2.0
WHOLE_BONUS = 0.06
WHOLE_BONUS_MAX = 0.12
# days around a day whose opened packs count for it
WINDOW_DAYS = 7
HINT_RECIPES = 2


@dataclass(frozen=True)
class Shelf:
    """How long something keeps: kind fresh | medium | stable, days (after opening / buying),
    the usual pack (amount, unit in g / ml / Stück), whether the rest can be frozen and a
    short name for the hints."""

    kind: str
    days: int = 0
    pack: tuple[float, str] | None = None
    freeze: bool = False
    label: str = ""
    # grammatical gender of the label for "die restliche Sahne" (f | m | n | p, "" unknown)
    art: str = ""


_S = Shelf(STABLE, 365)


def _fresh(
    label: str,
    days: int,
    pack: tuple[float, str] | None = None,
    freeze: bool = False,
    art: str = "",
) -> Shelf:
    return Shelf(FRESH, days, pack, freeze, label, art)


# The first rule whose word is in the folded name wins ("=word": the whole word only).
# Things that only sound fresh come first.
_RULES: tuple[tuple[tuple[str, ...], Shelf], ...] = (
    (
        (
            "=tk",
            "tiefkuehl",
            "tiefgekuehlt",
            "gefroren",
            "=dose",
            "=dosen",
            "konserve",
            "getrocknet",
            "trocken",
            "pulver",
            "instant",
            "haltbar",
            "kokosmilch",
            "kondensmilch",
            "sahnesteif",
            "milchreis",
            "tomatenmark",
            "passierte",
            "gehackte tomaten",
            "pizzatomaten",
            "fischstaebchen",
            "thunfisch",
            "sardelle",
            "rahmspinat",
            "fischsauce",
            "austernsauce",
            "speisestaerke",
            "pilzfond",
            "fleischbruehe",
            "huehnerbruehe",
            "rinderbruehe",
            "gemuesebruehe",
            "=bruehe",
            "=fond",
            "paniermehl",
            "semmelbroesel",
        ),
        _S,
    ),
    (("schmelzkaese", "raeucherkaese"), Shelf(MEDIUM, 14, None, False, "Schmelzkäse")),
    (("saure sahne", "sauerrahm"), _fresh("saure Sahne", 5, (200.0, "g"), False, "f")),
    (("schmand",), _fresh("Schmand", 5, (200.0, "g"), False, "m")),
    (
        ("creme fraiche", "cremefraiche", "creme legere", "creme double"),
        _fresh("Crème fraîche", 5, (200.0, "g"), False, "f"),
    ),
    (
        ("schlagsahne", "kochsahne", "schlagrahm", "cremefine", "=sahne", "=rahm"),
        _fresh("Sahne", 4, (200.0, "g"), True, "f"),
    ),
    (("frischkaese", "huettenkaese"), _fresh("Frischkäse", 6, (200.0, "g"), False, "m")),
    (("mascarpone",), _fresh("Mascarpone", 4, (250.0, "g"), False, "m")),
    (("ricotta",), _fresh("Ricotta", 3, (250.0, "g"), False, "m")),
    (("quark",), _fresh("Quark", 4, (250.0, "g"), False, "m")),
    (("joghurt", "jogurt", "skyr"), _fresh("Joghurt", 5, (500.0, "g"), False, "m")),
    (("buttermilch", "kefir"), _fresh("Buttermilch", 4, (500.0, "g"), False, "f")),
    (
        (
            "hackfleisch",
            "rinderhack",
            "schweinehack",
            "=hack",
            "=mett",
            "=gehacktes",
            "tatar",
        ),
        _fresh("Hackfleisch", 1, (500.0, "g"), True, "n"),
    ),
    (
        ("raeucherlachs", "graved lachs"),
        _fresh("Räucherlachs", 3, (200.0, "g"), False, "m"),
    ),
    (
        (
            "lachs",
            "kabeljau",
            "forelle",
            "zander",
            "dorade",
            "garnele",
            "fischfilet",
            "=fisch",
        ),
        _fresh("", 1, (250.0, "g"), True),
    ),
    (
        ("speckwuerfel", "schinkenwuerfel", "=bacon", "=speck", "katenschinken"),
        _fresh("Speckwürfel", 5, (125.0, "g"), True, "p"),
    ),
    (("kochschinken", "=schinken"), _fresh("Kochschinken", 4, (200.0, "g"), False, "m")),
    (("aufschnitt", "lyoner", "fleischwurst", "mortadella"), _fresh("", 4, (200.0, "g"))),
    (
        (
            "haehnchen",
            "huehnchen",
            "=huhn",
            "pute",
            "gefluegel",
            "=ente",
        ),
        _fresh("", 2, (400.0, "g"), True),
    ),
    (
        (
            "schnitzel",
            "gulasch",
            "geschnetzeltes",
            "=steak",
            "rindfleisch",
            "schweinefleisch",
            "kotelett",
            "medaillon",
            "roulade",
            "bratwurst",
            "=fleisch",
            "schweinefilet",
            "rinderfilet",
            "=lamm",
        ),
        _fresh("", 2, (500.0, "g"), True),
    ),
    (("mozzarella", "burrata"), _fresh("Mozzarella", 2, (125.0, "g"), False, "m")),
    (("=feta", "hirtenkaese", "schafskaese"), _fresh("Feta", 5, (200.0, "g"), False, "m")),
    (
        ("blattspinat", "babyspinat", "=spinat"),
        _fresh("Blattspinat", 2, (250.0, "g"), True, "m"),
    ),
    (
        ("champignon", "pfifferling", "kraeuterseitling", "=pilze", "austernpilz"),
        _fresh("Champignons", 3, (250.0, "g"), False, "p"),
    ),
    (
        (
            "kopfsalat",
            "eisbergsalat",
            "feldsalat",
            "rucola",
            "blattsalat",
            "romana",
            "salatherz",
            "=salat",
        ),
        _fresh("", 3),
    ),
    (
        (
            "petersilie",
            "schnittlauch",
            "basilikum",
            "=dill",
            "koriander",
            "=minze",
            "kresse",
            "baerlauch",
        ),
        _fresh("", 4),
    ),
    (("fruehlingszwiebel", "lauchzwiebel"), _fresh("Frühlingszwiebeln", 5, None, False, "p")),
    (("=lauch", "=porree"), _fresh("Lauch", 5, None, False, "m")),
    (("=tofu", "raeuchertofu"), _fresh("Tofu", 3, (200.0, "g"), True, "m")),
    (("sprossen",), _fresh("Sprossen", 2, None, False, "p")),
    # medium: keeps a week or more once opened
    (("=milch", "vollmilch", "hafermilch"), Shelf(MEDIUM, 5, (1000.0, "ml"), False, "Milch")),
    (("butter", "margarine"), Shelf(MEDIUM, 21, (250.0, "g"), True, "Butter")),
    (("=ei", "=eier"), Shelf(MEDIUM, 21, (10.0, "Stück"), False, "Eier")),
    (
        (
            "kartoffel",
            "zwiebel",
            "karotte",
            "moehre",
            "knoblauch",
            "ingwer",
            "kuerbis",
            "=kohl",
            "rotkohl",
            "weisskohl",
            "apfel",
            "zitrone",
            "orange",
        ),
        Shelf(MEDIUM, 14),
    ),
)
_STABLE_CATEGORIES = frozenset(
    {
        "Nudeln, Reis & Getreide",
        "Konserven & Gläser",
        "Gewürze, Öle & Saucen",
        "Backen & Süßes",
        "Nüsse & Trockenobst",
        "Tiefkühl",
        "Getränke",
        "Drogerie & Körperpflege",
        "Haushalt & Reinigung",
    }
)
_CATEGORY_SHELF = {
    "Fleisch & Fisch": Shelf(FRESH, 2, None, True, ""),
    "Milchprodukte & Eier": Shelf(MEDIUM, 7),
    "Käse & Aufschnitt": Shelf(MEDIUM, 10),
    "Obst & Gemüse": Shelf(MEDIUM, 6),
    "Brot & Backwaren": Shelf(MEDIUM, 3, None, True, ""),
}
_WORD_RE = re.compile(r"[^a-z0-9]+")
_REST_ARTICLE = {
    "f": "die restliche",
    "m": "den restlichen",
    "n": "das restliche",
    "p": "die restlichen",
}


@lru_cache(maxsize=4096)
def shelf(name: str, category: str | None = None) -> Shelf:
    """How long an ingredient keeps (by its name, else by its aisle)."""
    text = fold(name)
    words = set(_WORD_RE.split(text))
    if category == "Tiefkühl":
        return _S
    for keywords, found in _RULES:
        for keyword in keywords:
            if keyword.startswith("="):
                if keyword[1:] in words:
                    return found
            elif keyword in text:
                return found
    category = category or guess_category(name)
    if category in _STABLE_CATEGORIES:
        return _S
    return _CATEGORY_SHELF.get(category, _S)


def enabled(manager: EssensplanerManager) -> bool:
    """Option "Ganze Packungen nutzen"."""
    return bool(manager.options.get(CONF_WHOLE_PACKS, DEFAULT_WHOLE_PACKS))


def _base_pack(amount: Any, unit: Any) -> tuple[float, str] | None:
    try:
        value, base = to_pricing_base(float(amount), str(unit))
    except (TypeError, ValueError):
        return None
    if not value or base not in TINY:
        return None
    return float(value), base


def pack_of(
    manager: EssensplanerManager,
    name: str,
    key: str,
    category: str | None,
    day: date,
    memo: dict[Any, Any],
    product_id: Any = None,
) -> tuple[float, str] | None:
    """The pack an ingredient is bought in, (amount, unit) in g / ml / Stück: its article's
    (product_id, 1.11), the product of its shopping item, the main store's product (product
    database), a real price of it, else the estimate's pack (1.9.0: the one the shopping
    list is priced with), else the usual pack of a fresh thing."""
    article = manager.linked_article(product_id)
    if article is not None:
        from .products import product_pack

        if (own := product_pack(article)) and (pack := _base_pack(*own)) is not None:
            return pack
    if ("pack", key) in memo:
        return memo[("pack", key)]
    found: tuple[float, str] | None = None
    items = memo.get("items")
    if items is None:
        items = memo["items"] = {
            i.get("key"): i for i in manager.shopping if isinstance(i.get("product"), dict)
        }
    product = (items.get(key) or {}).get("product")
    if product:
        found = _base_pack(product.get("pack_amount"), product.get("pack_unit"))
    if found is None and (retailer := manager.main_retailer):
        from .products import best_for, product_pack

        best = best_for(manager, key, retailer, None, day, None, category, True)
        if best is not None and (pack := product_pack(best["product"])):
            found = _base_pack(*pack)
    entry = None
    if found is None:
        entry = manager.regular_book(None).lookup(name)
        if entry is not None and entry.real:
            found = _base_pack(entry.amount, entry.unit)
    if found is None:
        usual = shelf(name, category).pack
        if entry is not None:
            found = _base_pack(entry.amount, entry.unit)
            if found and usual and (found[1] == "Stück") != (usual[1] == "Stück"):
                found = None  # a price per piece says nothing about the pack
            elif found and usual and found[1] != usual[1]:
                found = (found[0], usual[1])  # 200 ml cream are told as 200 g
        found = found or usual
    memo[("pack", key)] = found
    return found


# sold by weight at the counter or loose: a price "je 1 kg" there is no pack
_WEIGHED = frozenset({LOOSE_CATEGORY, "Fleisch & Fisch", "Käse & Aufschnitt"})


def real_pack_of(
    manager: EssensplanerManager, item: dict[str, Any]
) -> tuple[tuple[float, str], int] | None:
    """((amount, unit) in g / ml / Stück, how many) – the packs a shopping item of the plan
    without a product is bought in (1.9.0), only when their size is real: the pack of the
    offer it is priced with, else of a real price (typed in, a receipt, an online price) at
    its store. None for an estimate, a price per kilo ("je 1 kg" of mince or apples), loose
    produce and a count set by hand ("2 × 500 g Hackfleisch" is two times that amount)."""
    if item.get("source") != "plan" or user_count(item) is not None:
        return None
    name = manager._item_name(item)
    key = str(item.get("key") or ingredient_key(name))
    category = item.get("category") or guess_category(name)
    offer_id = (item.get("offer") or {}).get("id")
    if offer_id:
        offer = next((o for o in manager.offers if o.get("id") == offer_id), None)
        entry = manager.offer_entry(offer, name) if offer and offer_pack(offer) else None
    else:
        entry = manager.regular_book(item.get("retailer")).lookup(name)
        if entry is not None and not entry.real:
            entry = None
    pack = _base_pack(entry.amount, entry.unit) if entry is not None else None
    if entry is None or pack is None or pack == (1.0, "Stück"):
        return None
    if pack == (1000.0, "g") and category in _WEIGHED:
        return None
    count = natural_count(item, pack)
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    if loose_produce(category, pack_fit(amounts, key, entry, count, category)):
        return None
    return pack, count


@dataclass
class Use:
    """A fresh ingredient of a meal: how much of which pack."""

    key: str
    label: str
    need: float
    pack: float
    unit: str
    days: int
    freeze: bool
    art: str = ""
    # the first ingredient's own key and aisle (to find it in the stock, 1.9.0) and the
    # article it is bought as (inventory.article_ids(), 1.11)
    raw: str = ""
    category: str | None = None
    article: frozenset[str] = frozenset()


@dataclass
class Rest:
    """What is left of an opened pack."""

    key: str
    label: str
    amount: float
    pack: float
    unit: str
    day: date
    until: date
    meal: str
    title: str
    need: float
    freeze: bool
    art: str = ""
    used_by: list[tuple[date, str]] = field(default_factory=list)
    # 1.9.0: it is a row of the stock (which counts it itself, inventory.context())
    stock: bool = False
    raw: str = ""

    @property
    def text(self) -> str:
        """'100 g'."""
        return pack_text(_round(self.amount, self.unit), self.unit)


def _round(amount: float, unit: str) -> float:
    """A rest as it is told: to 10 g from 200 g, to 5 g below, halves of a piece."""
    if unit in ("g", "ml"):
        step = 10 if amount >= 200 else 5 if amount >= 20 else 1
        return float(math.floor(amount / step + 0.5) * step)
    return float(math.floor(amount * 2 + 0.5) / 2)


def _exact(amount: float, unit: str) -> str:
    """'125 g' / '1,5 Stück' – an amount of a whole-pack tip (the pack as it is sold)."""
    value = float(round(amount)) if unit in ("g", "ml") else float(round(amount * 4) / 4)
    return pack_text(value, unit)


def _tiny(amount: float, pack: float, unit: str) -> bool:
    return amount < max(TINY.get(unit, 0.5), TINY_SHARE * pack)


def ingredient_uses(
    manager: EssensplanerManager,
    ingredients: list[dict[str, Any]],
    day: date,
    memo: dict[Any, Any],
) -> list[Use]:
    """The fresh ingredients (already scaled) with a known pack, one Use per ingredient."""
    from . import inventory

    merged: dict[str, Use] = {}
    pantry = manager.pantry
    for ingredient in ingredients:
        name = str(ingredient.get("name") or "").strip()
        amount = ingredient.get("amount")
        if not name or amount is None or is_pantry_item(name, pantry):
            continue
        category = ingredient.get("category") or guess_category(name)
        found = shelf(name, category)
        if found.kind != FRESH:
            continue
        key = ingredient_key(name)
        product_id = ingredient.get("product_id")
        pack = pack_of(manager, name, key, category, day, memo, product_id)
        if pack is None:
            continue
        value, base = to_pricing_base(
            float(amount), str(ingredient.get("unit") or ""), str(ingredient.get("note") or ""), key
        )
        need = convert(value, base, pack[1], key, False, category) if value else None
        if not need or need <= 0:
            continue
        # one pool per kind of thing: "Schlagsahne" and "Sahne" share a cup – a cherry
        # yoghurt is no "Joghurt" (1.11)
        shared = bool(found.label) and inventory.food_fits(ingredient_key(found.label), name)
        pool = fold(found.label) if shared else key
        if pool in merged:
            merged[pool].need += need
        else:
            merged[pool] = Use(
                pool,
                found.label if shared else name,
                need,
                pack[0],
                pack[1],
                found.days,
                found.freeze,
                found.art if shared else "",
                key,
                category,
                inventory.article_ids(manager, product_id),
            )
    return list(merged.values())


def recipe_uses(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    day: date,
    memo: dict[Any, Any],
) -> list[Use]:
    """ingredient_uses() of a recipe for these servings (memoized)."""
    cache_key = ("uses", recipe["id"], servings)
    if cache_key not in memo:
        scaled = [i for i, _ in manager._scaled_ingredients(recipe, servings)]
        memo[cache_key] = ingredient_uses(manager, scaled, day, memo)
    return memo[cache_key]


def plan_packs(
    manager: EssensplanerManager,
    start: date,
    days: int,
    skip: tuple[str, str] | None = None,
    memo: dict[Any, Any] | None = None,
    cooking: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """Follow the opened packs of fresh food through the planned meals of these days (in
    the order they are cooked; skip: one slot (ISO date, meal) left out).

    Returns {"slots": {(ISO date, meal): {"uses": [texts "♻️ …"], "whole": [texts "ganze
    Packung verwenden: …"], "whole_keys": {keys of these packs that are in stock}, "rests":
    [Rest]}}, "rests": [Rest still open at the end – the big ones]}. A rest of at most
    WHOLE_SHARE of the pack that no later meal uses is cooked with its meal (whole); a
    bigger one stays a rest.

    1.9.0, one count with the stock: a coming meal opens a new pack only for what the stock
    does not have; the rest of a stock row is a Rest with stock True (the hints show it, the
    suggestions leave it to inventory.context()). A cooked meal leaves no rest of its own
    when the stock follows the thing. cooking: a slot that is being cooked right now (it
    counts as not cooked yet)."""
    from . import inventory

    memo = memo if memo is not None else {}
    slots: dict[tuple[str, str], dict[str, Any]] = {}
    state: dict[str, Rest] = {}
    in_stock: dict[str, Rest] = {}
    pools = inventory.pools(manager, memo) if manager.inventory else []
    today = manager.today()

    def slot_of(iso: str, meal: str) -> dict[str, Any]:
        return slots.setdefault(
            (iso, meal), {"uses": [], "whole": [], "whole_keys": set(), "rests": []}
        )

    for offset in range(max(1, days)):
        day = start + timedelta(days=offset)
        iso = day.isoformat()
        meals = manager.plan.get(iso, {})
        for meal in sorted(meals, key=manager._meal_rank):
            entry = meals[meal]
            if skip == (iso, meal) or entry.get("not_cooked"):
                continue
            found, _without, _counted = manager.entry_ingredients(day, meal, entry)
            if not found:
                continue
            slot = slot_of(iso, meal)
            title = str(entry.get("title") or "")
            done = cooking != (iso, meal) and (bool(entry.get("cooked")) or day < today)
            for use in ingredient_uses(manager, [i for i, _ in found], day, memo):
                rest = state.get(use.key)
                available = rest.amount if rest is not None and day <= rest.until else 0.0
                taken = min(available, use.need)
                if rest is not None and taken > 0 and not _tiny(taken, use.pack, use.unit):
                    rest.amount -= taken
                    rest.used_by.append((day, meal))
                    if rest.day != day:
                        slot["uses"].append(use_text(rest, day))
                else:
                    taken = 0.0
                remaining = use.need - taken
                if _tiny(remaining, use.pack, use.unit):
                    continue
                if pools and done:
                    row = next(
                        (
                            p
                            for p in pools
                            if p.amount > 0
                            and inventory.same_thing(p.item["key"], use.raw)
                            and inventory.food_fits(use.raw, p.item["name"])
                        ),
                        None,
                    )
                    if row is not None:
                        # cooked: the stock says what is left of it
                        in_stock[use.key] = _stock_rest(row, use, day, meal, title, remaining)
                        continue
                if done and _was_in_stock(entry, use):
                    continue  # it came out of the stock and is used up
                if pools and not done:
                    missing, used = inventory._take(
                        pools,
                        use.raw,
                        use.category,
                        {use.unit: remaining},
                        day,
                        article=use.article,
                    )
                    if used:
                        opened = in_stock.get(use.key)
                        if (
                            opened is not None
                            and opened.day != day
                            and day <= opened.until
                            and not _tiny(opened.amount, opened.pack, opened.unit)
                        ):
                            slot["uses"].append(use_text(opened, day))
                        need = remaining - missing.get(use.unit, 0.0)
                        in_stock[use.key] = _stock_rest(used[-1][0], use, day, meal, title, need)
                        remaining = missing.get(use.unit, 0.0)
                        if _tiny(remaining, use.pack, use.unit):
                            continue
                packs = max(1, math.ceil(remaining / use.pack - 1e-6))
                left = packs * use.pack - remaining
                kept = rest.amount if rest is not None and day <= rest.until and taken else 0.0
                state[use.key] = Rest(
                    use.key,
                    use.label,
                    left + kept,
                    use.pack,
                    use.unit,
                    day,
                    day + timedelta(days=use.days),
                    meal,
                    title,
                    remaining,
                    use.freeze,
                    use.art,
                )
    open_rests: list[Rest] = []
    for rest in [*state.values(), *in_stock.values()]:
        if _tiny(rest.amount, rest.pack, rest.unit):
            continue
        slot = slot_of(rest.day.isoformat(), rest.meal)
        if rest.amount <= WHOLE_SHARE * rest.pack + 1e-6:
            bought = rest.need + rest.amount
            slot["whole"].append(
                f"ganze Packung verwenden: {_exact(bought, rest.unit)} "
                f"statt {_exact(rest.need, rest.unit)} {rest.label}"
            )
            if rest.stock:
                slot["whole_keys"].add(rest.raw)
            continue
        if rest.amount < REST_MIN.get(rest.unit, 0.0):
            continue  # half a leek: no hint
        slot["rests"].append(rest)
        open_rests.append(rest)
    return {"slots": slots, "rests": open_rests}


def _stock_rest(pool: Any, use: Use, day: date, meal: str, title: str, need: float) -> Rest:
    """The rest of the opened pack of a stock row after a meal took from it (amount 0: the
    row holds whole packs, is frozen or counted in another unit)."""
    from . import inventory

    size = pool.pack_size or pool.pack or use.pack
    same = pool.unit == use.unit or {pool.unit, use.unit} <= {"g", "ml"}
    rest = 0.0
    if same and size and not inventory.is_frozen(pool.item):
        _full, rest = inventory.split_packs(pool.amount, size)
    until = day + timedelta(days=use.days)
    if pool.until is not None:
        until = min(until, pool.until)
    return Rest(
        use.key,
        use.label,
        rest,
        size or use.pack,
        use.unit,
        day,
        until,
        meal,
        title,
        need,
        use.freeze,
        use.art,
        stock=True,
        raw=use.raw,
    )


def _was_in_stock(entry: dict[str, Any], use: Use) -> bool:
    """Did a cooked meal take this thing out of the stock (1.9.0)?"""
    from . import inventory

    return any(
        inventory.same_thing(str((record.get("row") or {}).get("key") or ""), use.raw)
        for record in entry.get("stock_taken") or []
        if isinstance(record, dict)
    )


def whole_keys(manager: EssensplanerManager, day: date, meal: str) -> set[str]:
    """The things in stock of which a meal that is being cooked uses up the whole pack (its
    hint said so: the small rest is cooked with it, no later meal needs it; 1.9.0)."""
    if not enabled(manager) or not manager.inventory:
        return set()
    slot = (day.isoformat(), meal)
    found = plan_packs(manager, day, WINDOW_DAYS + 1, cooking=slot)
    return set((found["slots"].get(slot) or {}).get("whole_keys") or ())


def use_text(rest: Rest, day: date) -> str:
    """'♻️ verbraucht die restliche Sahne von Dienstag' (a pack opened later that week:
    '♻️ teilt sich die Packung Sahne mit Donnerstag')."""
    weekday = WEEKDAY_NAMES[rest.day.weekday()]
    if rest.day > day:
        return f"♻️ teilt sich die Packung {rest.label} mit {weekday}"
    what = f"{_REST_ARTICLE.get(rest.art, 'den Rest')} {rest.label}"
    return f"♻️ verbraucht {what} von {'heute' if rest.day == day else weekday}"


def context(
    manager: EssensplanerManager, day: date, skip: tuple[str, str] | None = None
) -> dict[str, Any] | None:
    """What factor() and reasons() need for one day: the rests of the packs opened around it
    that are good on that day ({key: Rest}) and a memo. None while the option is off."""
    if not enabled(manager):
        return None
    memo: dict[Any, Any] = {}
    start = day - timedelta(days=WINDOW_DAYS)
    found = plan_packs(manager, start, 2 * WINDOW_DAYS + 1, skip, memo)
    rests: dict[str, Rest] = {}
    for rest in found["rests"]:
        if rest.stock:
            continue  # counted by inventory.context()
        days = (rest.until - rest.day).days
        if rest.day <= day <= rest.until or (rest.day > day and (rest.day - day).days <= days):
            rests[rest.key] = rest
    return {"day": day, "rests": rests, "memo": memo}


def _score(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    ctx: dict[str, Any],
) -> tuple[float, int, list[str]]:
    """(bonus for used rests, number of fresh ingredients that are whole packs, reasons)."""
    day: date = ctx["day"]
    bonus = 0.0
    whole = 0
    reasons: list[str] = []
    for use in recipe_uses(manager, recipe, servings, day, ctx["memo"]):
        rest: Rest | None = ctx["rests"].get(use.key)
        if rest is None:
            left = math.ceil(use.need / use.pack - 1e-6) * use.pack - use.need
            if _tiny(left, use.pack, use.unit):
                whole += 1
            continue
        taken = min(rest.amount, use.need)
        if taken < USE_SHARE * rest.amount or _tiny(taken, use.pack, use.unit):
            continue
        share = taken / rest.amount
        gain = REST_BONUS * (0.5 + 0.5 * share)
        more = use.need - taken
        if not _tiny(more, use.pack, use.unit):
            # it opens another pack: only worth it when that one is (nearly) used up
            left = math.ceil(more / use.pack - 1e-6) * use.pack - more
            if left > WHOLE_SHARE * use.pack:
                gain *= 0.5
        bonus += gain
        reasons.append(use_text(rest, day))
    return bonus, whole, reasons


def factor(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    ctx: dict[str, Any] | None,
) -> float:
    """Weight of a recipe in suggestions: clearly more when it uses up the rest of an opened
    pack that is still good that day, a little more when its fresh ingredients are whole
    packs. 1.0 while the option is off."""
    if ctx is None:
        return 1.0
    bonus, whole, _reasons = _score(manager, recipe, servings, ctx)
    return (1.0 + min(bonus, REST_BONUS_MAX)) * (1.0 + min(WHOLE_BONUS * whole, WHOLE_BONUS_MAX))


def reasons(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    day: date,
    servings: int | None = None,
    meal: str | None = None,
    ctx: dict[str, Any] | None = None,
) -> list[str]:
    """Why a recipe fits the opened packs: ["♻️ verbraucht die restliche Sahne von
    Dienstag"]. meal: the slot it is (to be) planned at – what is planned there is left
    out."""
    if ctx is None:
        ctx = context(manager, day, (day.isoformat(), meal) if meal else None)
    if ctx is None:
        return []
    return _score(manager, recipe, servings or manager.default_servings, ctx)[2]


def _rest_recipes(
    manager: EssensplanerManager, rest: Rest, planned: set[str]
) -> list[dict[str, Any]]:
    """Up to HINT_RECIPES meals that use the rest and are not planned around."""
    from .inventory import can_use
    from .kinds import KIND_MEAL, recipe_kind
    from .profile import is_ready_meal

    result: list[dict[str, Any]] = []
    hits = manager.find_by_ingredients([rest.label], count=40)
    hits.sort(key=lambda h: not h.get("favorite"))
    for hit in hits:
        recipe = manager.recipes.get(hit["id"])
        if (
            recipe is None
            or recipe["id"] in planned
            or recipe_kind(recipe) != KIND_MEAL
            or is_ready_meal(recipe)
            or not can_use(recipe, rest.label)
        ):
            continue
        result.append({"id": recipe["id"], "name": recipe["name"]})
        if len(result) >= HINT_RECIPES:
            break
    return result


def rest_view(manager: EssensplanerManager, rest: Rest, planned: set[str]) -> dict[str, Any]:
    """A rest for the panel / the AI: {key, name, amount, unit, text ("Rest: 100 g Schmand"),
    until (ISO), freeze, recipes [{id, name}]}."""
    return {
        "key": rest.key,
        "name": rest.label,
        "amount": _round(rest.amount, rest.unit),
        "unit": rest.unit,
        "text": f"Rest: {rest.text} {rest.label}",
        "date": rest.day.isoformat(),
        "until": rest.until.isoformat(),
        "freeze": rest.freeze,
        "recipes": _rest_recipes(manager, rest, planned),
    }


def plan_hints(manager: EssensplanerManager, start: date, days: int) -> dict[str, Any]:
    """The pack hints of the planned meals for the panel: {"<ISO date>|<meal>": {uses:
    ["♻️ …"], whole: ["ganze Packung verwenden: …"], rests: [rest_view()]}} – only slots
    with a hint. {} while the option is off."""
    if not enabled(manager):
        return {}
    found = plan_packs(manager, start, days)
    planned = {
        entry["recipe_id"]
        for offset in range(max(1, days))
        for entry in manager.plan.get((start + timedelta(days=offset)).isoformat(), {}).values()
        if entry.get("recipe_id")
    }
    result: dict[str, Any] = {}
    for (iso, meal), slot in found["slots"].items():
        if not (slot["uses"] or slot["whole"] or slot["rests"]):
            continue
        result[f"{iso}|{meal}"] = {
            "uses": slot["uses"],
            "whole": slot["whole"],
            "rests": [rest_view(manager, rest, planned) for rest in slot["rests"]],
        }
    return result


def open_rests(manager: EssensplanerManager, start: date, days: int) -> list[dict[str, Any]]:
    """The opened fresh packs around these days for the AI's week plan (no personal data):
    [{ingredient, amount, opened, use_until}]."""
    if not enabled(manager):
        return []
    found = plan_packs(manager, start - timedelta(days=WINDOW_DAYS), days + 2 * WINDOW_DAYS)
    return [
        {
            "ingredient": rest.label,
            "amount": rest.text,
            "opened": rest.day.isoformat(),
            "use_until": rest.until.isoformat(),
        }
        for rest in found["rests"]
        if rest.until >= start and not rest.stock
    ]
