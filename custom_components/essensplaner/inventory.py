"""The stock at home ("Vorrat", 1.5.1).

manager.inventory is a list of items {id, name, key, category, amount, unit, product_id,
location, best_before, added, updated, note} stored in the main file. Amounts are kept the
way they were said ("2 Dosen", "1 kg", "3"); to compare them with what recipes need they
are measured in g / ml / Stück (Pool): a weight as it is, pieces of things sold by the
piece as pieces, everything else by its pack (its product, else packs.pack_of()).

- add() / update() / remove() / consume(): the services, websockets and intents.
- subtract(): what a new shopping list does not need to buy (every stock item is handed
  out once, however many recipes want it).
- bought() / unbought(): a ticked-off shopping item goes into the stock (and out again).
- cooked(): a cooked meal takes its ingredients out of the stock.
- context() / factor() / reasons(): recipes that use the stock are suggested more often
  ("🏠 aus dem Vorrat: Reis", "⏳ Sahne muss weg (bis 12.12.)").

1.8.0: a row may know its pack ("pack": the content of one pack in the row's unit, the
amount stays the total: 3 × 400 g Spätzle are amount 1200, pack 400). Rows of the same thing
at the same place in the same unit form a group in the panel (one row per best-before
date: groups_view(), save_group(), take()). Minimum stock rules (manager.stock_rules,
check_rules()) put a thing on the shopping list when the stock falls below them; ticked-off
shopping can wait for a review before it goes into the stock (shopping_review() /
shopping_apply(), option "Vor dem Einräumen auswählen").
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import logging
import math
import re
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    CONF_STOCK_FROM_COOKING,
    CONF_STOCK_FROM_SHOPPING,
    CONF_STOCK_SHOPPING_ASK,
    DEFAULT_STOCK_FROM_COOKING,
    DEFAULT_STOCK_FROM_SHOPPING,
    DEFAULT_STOCK_SHOPPING_ASK,
    DOMAIN,
)
from .ingredients import (
    _WHOLE_UNITS,
    aggregate,
    fold,
    format_amount,
    format_number,
    guess_category,
    ingredient_key,
    is_nonfood_category,
    is_pantry_item,
    item_line,
    normalize_spoken_quantity,
    normalize_unit,
    parse_ingredient,
    pluralize,
    related_keys,
    singularize,
    to_base,
)
from .packs import FRESH, MEDIUM, STABLE, WHOLE_SHARE, pack_of, real_pack_of, shelf
from .pricing import (
    _PACKAGE_UNITS,
    _PCK_WEIGHTS,
    COUNT_UNITS,
    convert,
    piece_is_pack,
    piece_weight_known,
    to_pricing_base,
)
from .quantity import item_count, item_pack, multiplies, user_count

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

LOCATION_PANTRY = "vorratsraum"
LOCATION_FRIDGE = "kuehlschrank"
LOCATION_FREEZER = "gefrierschrank"
LOCATION_OTHER = "sonstiges"
LOCATIONS = (LOCATION_PANTRY, LOCATION_FRIDGE, LOCATION_FREEZER, LOCATION_OTHER)
LOCATION_LABELS = {
    LOCATION_PANTRY: "Vorratsraum",
    LOCATION_FRIDGE: "Kühlschrank",
    LOCATION_FREEZER: "Gefrierschrank",
    LOCATION_OTHER: "Sonstiges",
}
LOCATION_EMOJI = {
    LOCATION_PANTRY: "🥫",
    LOCATION_FRIDGE: "🧊",
    LOCATION_FREEZER: "❄️",
    LOCATION_OTHER: "📦",
}
_LOCATION_WORDS = {
    "vorratsraum": LOCATION_PANTRY,
    "vorrat": LOCATION_PANTRY,
    "vorratskammer": LOCATION_PANTRY,
    "speisekammer": LOCATION_PANTRY,
    "keller": LOCATION_PANTRY,
    "schrank": LOCATION_PANTRY,
    "pantry": LOCATION_PANTRY,
    "kuehlschrank": LOCATION_FRIDGE,
    "fridge": LOCATION_FRIDGE,
    "gefrierschrank": LOCATION_FREEZER,
    "gefriertruhe": LOCATION_FREEZER,
    "gefrierfach": LOCATION_FREEZER,
    "tiefkuehler": LOCATION_FREEZER,
    "tiefkuehlfach": LOCATION_FREEZER,
    "truhe": LOCATION_FREEZER,
    "freezer": LOCATION_FREEZER,
    "sonstiges": LOCATION_OTHER,
    "other": LOCATION_OTHER,
}
_FRIDGE_CATEGORIES = frozenset({"Milchprodukte & Eier", "Fleisch & Fisch", "Käse & Aufschnitt"})

MAX_ITEMS = 500
MAX_RULES = 200
NAME_MAX = 120
NOTE_MAX = 200
MAX_AMOUNT = 100000.0
# best before within these days: "bald" (the chip turns orange) / "muss weg" (red)
SOON_DAYS = 7
URGENT_DAYS = 3
# 1.9.0, a perishable thing without a date: the days left until its estimated end
# (estimated_until()) that count as "bald" / "muss weg"
ESTIMATE_SOON = 3
ESTIMATE_URGENT = 1
# sealed chilled food (cream, yoghurt, cheese …) keeps about this long after buying it
SEALED_DAYS = 14
_SEALED_CATEGORIES = frozenset({"Milchprodukte & Eier", "Käse & Aufschnitt"})
_SEALED_LABELS = frozenset({"Tofu", "Speckwürfel", "Räucherlachs", "Kochschinken"})
# rows of a thing that keeps at most this long are not added up over several days
FRESH_ROW_DAYS = 14
# days after its best-before date a thing still counts for planned meals and the shopping
# list: fresh food none, milk, bread and vegetables a few, dry food and cans long
_GRACE = {FRESH: 0, MEDIUM: 3, STABLE: 90}
# meat and fish without a date are not counted this many days over their estimate: the panel
# asks "Noch gut?" (sealed mince of the weekly shopping is still there for the last dinner)
DOUBT_DAYS = 5
_DOUBT_CATEGORY = "Fleisch & Fisch"
# sausage, ham and the like of that aisle are sold sealed, too
_SEALED_MEAT = re.compile(
    r"wiener(?!\s*(?:art|schnitzel))|wuerstchen|bockwurst|krakauer|debre[cz]|cabanoss|kabanoss"
    r"|salami|chorizo|pancetta|guanciale|speck|schinken(?!\s*(?:braten|schnitzel|steak))"
    r"|leberwurst|fleischwurst|lyoner|mortadella|mettwurst|schmalz|matjes|raeucher|geraeuchert"
)
# "Noch gut" keeps a thing in the plans for this many days
CHECKED_DAYS = 2
# suggestions: per ingredient from the stock, more when it has to go; at most this much
STOCK_BONUS = 0.12
STOCK_SOON = 4.0
STOCK_URGENT = 8.0
STOCK_MAX = 10.0
# an ingredient counts as "from the stock" when the stock covers this share of it
COVER_SHARE = 0.5
REASON_NAMES = 3
RESERVE_DAYS = 7
_EPS = 1e-6
_PORTION = "Portion"  # leftovers.UNIT: cooked portions (1.9.0)
# a need covered up to this share is covered ("298 g" of 300 g)
_COVERED = 0.03
# words of a key that make it another thing ("gehackte Tomaten" are no tomatoes)
_PROCESSED = frozenset(
    {
        "gehackte",
        "gehackt",
        "passierte",
        "passiert",
        "getrocknete",
        "getrocknet",
        "geraeucherte",
        "geraeuchert",
        "gemahlene",
        "gemahlen",
        "geschaelte",
        "geschaelt",
        "stueckige",
        "eingelegte",
        "saure",
        "suesse",
        "tk",
    }
)
_CANNED = frozenset({"Dose", "Glas"})
# package units with a usual size of their own (pricing._SMALL_UNITS)
_SIZED_UNITS = frozenset({"Dose", "Glas", "Becher"})
# the panel's minimum stock items on the shopping list (1.8.0)
RULE_DESCRIPTION = "🏠 Mindestbestand"
# the changes after which the stock may be below a minimum (manager._changed)
RULE_CHANGES = frozenset({"inventory", "shopping", "cooked", "plan"})
_WEIGHTS = ("g", "ml")


def _error(key: str, **placeholders: Any) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={k: str(v) for k, v in placeholders.items()},
    )


def stock_from_shopping(manager: EssensplanerManager) -> bool:
    """Option "Abgehakte Einkäufe in den Vorrat legen"."""
    return bool(manager.options.get(CONF_STOCK_FROM_SHOPPING, DEFAULT_STOCK_FROM_SHOPPING))


def stock_from_cooking(manager: EssensplanerManager) -> bool:
    """Option "Gekochte Gerichte vom Vorrat abziehen"."""
    return bool(manager.options.get(CONF_STOCK_FROM_COOKING, DEFAULT_STOCK_FROM_COOKING))


def stock_shopping_ask(manager: EssensplanerManager) -> bool:
    """Option "Vor dem Einräumen auswählen" (1.8.0): ticked-off shopping waits for the
    review (shopping_apply()) instead of going into the stock at once."""
    return bool(manager.options.get(CONF_STOCK_SHOPPING_ASK, DEFAULT_STOCK_SHOPPING_ASK))


def shopping_ask_active(manager: EssensplanerManager) -> bool:
    """Ticked-off shopping waits for the review: "Vor dem Einräumen auswählen" while
    "Abgehakte Einkäufe in den Vorrat legen" is on (off, nothing goes in by itself)."""
    return stock_from_shopping(manager) and stock_shopping_ask(manager)


# ----------------------------------------------------------------------
# Items
# ----------------------------------------------------------------------


def _number(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", ".")) if value is not None else None
    except (TypeError, ValueError):
        return None
    if number is None or math.isnan(number) or math.isinf(number):
        return None
    return number


def _amount(value: Any) -> float:
    number = _number(value)
    return round(min(max(number or 0.0, 0.0), MAX_AMOUNT), 3)


def _pack_value(value: Any) -> float | None:
    """A stored pack: a positive finite number (capped like amounts), else None."""
    number = _number(value)
    if number is None or number <= _EPS:
        return None
    return round(min(number, MAX_AMOUNT), 3)


def _base_pack(pack: Any, unit: Any) -> tuple[float | None, str]:
    """A pack given in a unit in its base unit: (400, 'g') of (0.4, 'kg'); (None, base) of
    nothing, 0 or "" – and of a pack of one in a unit that is no weight (a pack of "1 Dose"
    is just the can)."""
    base_unit = to_base(1.0, normalize_unit(str(unit or "")))[1]
    number = _number(pack) if pack not in (None, "") else None
    if number is None or number <= _EPS:
        return None, base_unit
    value, base_unit = to_base(number, normalize_unit(str(unit or "")))
    size = _pack_value(value)
    if size is not None and base_unit not in _WEIGHTS and abs(size - 1.0) < _EPS:
        return None, base_unit
    return size, base_unit


def split_packs(amount: float, pack: float | None) -> tuple[int | None, float]:
    """(full packs, rest of the opened one) of an amount: (2, 150.0) of 950 g in packs of
    400 g; (None, 0.0) without a pack."""
    if not pack or pack <= _EPS:
        return None, 0.0
    count = max(0, math.floor(amount / pack + 1e-6))
    rest = round(max(0.0, amount - count * pack), 3)
    return count, (0.0 if rest <= _EPS else rest)


def pack_text(pack: float | None, unit: str) -> str | None:
    """'400 g', '1 kg', '10 Stück', '3 Dosen' – one pack (None without)."""
    if not pack:
        return None
    if unit == "":
        return f"{format_number(pack)} Stück"
    return format_amount(_nice(pack, unit), unit)


def _day(value: Any) -> str | None:
    """An ISO date ('2026-12-12'; also '12.12.2026' and '12.12.') or None."""
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        pass
    parts = [p for p in text.rstrip(".").split(".") if p.strip()]
    try:
        if len(parts) == 3:
            year = int(parts[2])
            return date(
                year + 2000 if year < 100 else year, int(parts[1]), int(parts[0])
            ).isoformat()
        if len(parts) == 2:
            today = dt_util.now().date()
            found = date(today.year, int(parts[1]), int(parts[0]))
            if found < today - timedelta(days=60):
                found = found.replace(year=today.year + 1)
            return found.isoformat()
    except ValueError:
        return None
    return None


def location_of(value: Any) -> str | None:
    """'Kühlschrank' / 'kuehlschrank' / 'im Keller' -> a location id (None: unknown)."""
    text = fold(str(value or ""))
    if not text:
        return None
    if text in LOCATIONS:
        return text
    for word in text.split():
        if word in _LOCATION_WORDS:
            return _LOCATION_WORDS[word]
    return None


# where ready food is kept when its aisle does not say so ("Bistro Baguette": bread)
_DISH_PLACES = {
    **dict.fromkeys(
        ("pizza", "baguette", "eis", "flammkuchen", "schlemmerfilet", "panade", "pommes"),
        LOCATION_FREEZER,
    ),
    **dict.fromkeys(
        ("joghurt", "naturjoghurt", "sahnejoghurt", "dessert", "becher"), LOCATION_FRIDGE
    ),
}
_VAGUE_AISLES = frozenset({"Sonstiges", "Brot & Backwaren", "Backen & Süßes"})


def guess_location(name: str, category: str | None = None) -> str:
    """Where a thing is usually kept: fresh things in the fridge, frozen ones in the freezer."""
    from .ready import dish_for  # imports the kinds, which need this module

    category = category or guess_category(name)
    if category == "Tiefkühl":
        return LOCATION_FREEZER
    if category in _VAGUE_AISLES and (dish := dish_for(name)) and dish.id in _DISH_PLACES:
        return _DISH_PLACES[dish.id]
    if category in _FRIDGE_CATEGORIES or shelf(name, category).kind == FRESH:
        return LOCATION_FRIDGE
    if is_nonfood_category(category):
        return LOCATION_OTHER
    return LOCATION_PANTRY


def load(data: Any) -> list[dict[str, Any]]:
    """The stored stock (only well-formed items)."""
    result: list[dict[str, Any]] = []
    for raw in data if isinstance(data, list) else []:
        if not isinstance(raw, dict) or not raw.get("id") or not str(raw.get("name") or "").strip():
            continue
        name = str(raw["name"]).strip()[:NAME_MAX]
        item = {
            "id": str(raw["id"]),
            "name": name,
            "key": str(raw.get("key") or ingredient_key(name)),
            "category": str(raw.get("category") or guess_category(name)),
            "amount": _amount(raw.get("amount")),
            "unit": str(raw.get("unit") or ""),
            "product_id": raw.get("product_id") or None,
            "location": raw.get("location")
            if raw.get("location") in LOCATIONS
            else LOCATION_PANTRY,
            "best_before": _day(raw.get("best_before")),
            "added": str(raw.get("added") or ""),
            "updated": str(raw.get("updated") or raw.get("added") or ""),
            "note": str(raw.get("note") or "")[:NOTE_MAX],
            "pack": _pack_value(raw.get("pack")),
        }
        if checked := _day(raw.get("checked")):
            item["checked"] = checked  # "Noch gut" was said on this day (1.9.0)
        if dish := _dish_value(raw.get("dish")):
            item["dish"] = dish  # cooked portions (1.9.0, leftovers.py)
        result.append(item)
    return result[:MAX_ITEMS]


def _dish_value(raw: Any) -> dict[str, Any] | None:
    """The cooked dish a row of portions is: {recipe_id | None, title} (1.9.0)."""
    if not isinstance(raw, dict) or not str(raw.get("title") or "").strip():
        return None
    return {
        "recipe_id": str(raw["recipe_id"]) if raw.get("recipe_id") else None,
        "title": str(raw["title"]).strip()[:NAME_MAX],
    }


def parse_text(text: str) -> tuple[str, float | None, str]:
    """'2 Dosen Tomaten' -> ('Tomaten', 2, 'Dose'); '1 kg Reis' -> ('Reis', 1000, 'g');
    'Reis' -> ('Reis', None, '')."""
    parsed = parse_ingredient(normalize_spoken_quantity(str(text or "").strip()))
    name = str(parsed["name"] or text or "").strip()
    if parsed["amount"] is None:
        return name, None, ""
    amount, unit = to_base(float(parsed["amount"]), parsed["unit"] or "")
    return name, amount, unit


def _category(name: str, unit: str) -> str:
    """The aisle of a stock item: cans and jars are preserves ("2 Dosen Tomaten")."""
    return "Konserven & Gläser" if unit in _CANNED else guess_category(name)


def _unit(amount: Any, unit: Any) -> tuple[float, str]:
    """An amount in its base unit: (1000, 'g') of (1, 'kg'), (2, 'Dose') of (2, 'Dosen'),
    (3, '') of (3, 'Stück')."""
    value = _number(amount)
    if value is None or value <= 0:
        raise _error("inventory_amount_invalid")
    base_amount, base_unit = to_base(value, normalize_unit(str(unit or "")))
    return _amount(base_amount), base_unit


def find(manager: EssensplanerManager, query: Any) -> dict[str, Any] | None:
    """A stock item by its id, else by its name (the same thing, the one that has to go
    first)."""
    text = str(query or "").strip()
    if not text:
        return None
    for item in manager.inventory:
        if item["id"] == text:
            return item
    found = find_all(manager, text)
    return found[0] if found else None


def find_all(manager: EssensplanerManager, name: str) -> list[dict[str, Any]]:
    """The stock items a name means ("Reis": every rice), the one to use first first. Cooked
    portions only by the name of their dish ("Tacos" – never "Hackfleisch" – for "Tacos mit
    Hackfleisch")."""
    name = parse_text(name)[0] or name
    key = ingredient_key(name)
    folded = fold(name)
    exact = [i for i in manager.inventory if i["key"] == key or fold(i["name"]) == folded]
    food = [i for i in manager.inventory if not i.get("dish")]
    found = exact or [i for i in food if same_thing(i["key"], key) and _named_fits(key, i["name"])]
    if not found and len(folded) >= 3:
        found = [i for i in food if folded in fold(i["name"])]
    if not found and not _is_ingredient(manager, key):
        found = [i for i in manager.inventory if i.get("dish") and dish_head(i["name"]) == folded]
    return sorted(found, key=_use_first)


_DISH_JOIN = re.compile(r" (?:mit|und|in|im|auf|an|aus|nach|von|vom|zu) ")


def dish_head(title: str) -> str:
    """What a dish is without its company ("Tacos mit Hackfleisch" -> "tacos", folded)."""
    return _DISH_JOIN.split(fold(title), maxsplit=1)[0]


def _is_ingredient(manager: EssensplanerManager, key: str) -> bool:
    """Does a recipe of the book need this ("Spaghetti")?"""
    return any(
        ingredient_key(str(i.get("name") or "")) == key
        for recipe in manager.recipes.values()
        for i in recipe.get("ingredients") or []
    )


# dishes by their name, for portions nobody has a recipe of
_DISH_WORDS = re.compile(
    r"suppe|eintopf|auflauf|gulasch|curry|lasagne|pfanne|ragout|gratin|bolognese|chili|"
    r"geschnetzelt|roulade|frikassee|risotto|paella|stew|topf\b|braten\b|nudelsalat|"
    r"kartoffelsalat|essen\b|moussaka|quiche|pizza"
)


def _portions_of(manager: EssensplanerManager, name: str) -> dict[str, Any] | None:
    """The cooked dish "2 Portionen Gulasch" is: {recipe_id | None, title} – None for plain
    food ("2 Portionen Reis"): that is no meal."""
    folded = fold(name)
    book = list(manager.recipes.values())
    found = [r for r in book if fold(r["name"]) == folded]
    found = found or [r for r in book if dish_head(r["name"]) == folded]
    if not found and not _DISH_WORDS.search(folded):
        return None
    return {"recipe_id": found[0]["id"] if len(found) == 1 else None, "title": name}


def _use_first(item: dict[str, Any]) -> tuple[str, str]:
    return (item.get("best_before") or "9999", item.get("added") or "")


def require(manager: EssensplanerManager, query: Any) -> dict[str, Any]:
    """find() or the error inventory_item_not_found."""
    item = find(manager, query)
    if item is None:
        raise _error("inventory_item_not_found", name=str(query or ""))
    return item


def add(
    manager: EssensplanerManager,
    name: str | None = None,
    amount: Any = None,
    unit: Any = None,
    product_id: str | None = None,
    location: Any = None,
    best_before: Any = None,
    note: str | None = None,
    key: str | None = None,
    category: str | None = None,
    notify: bool = True,
    parse: bool = True,
    pack: Any = None,
    count: Any = None,
) -> dict[str, Any]:
    """Put something into the stock. name may carry the amount ("2 Dosen Tomaten", "1 kg
    Reis"; parse False: it is the name as it is); product_id: a product of the product
    database (its name and – without an amount – one pack of it). pack (1.8.0): the content
    of one pack in unit (converted like the amount: 0.4 kg is 400 g); count: the packs –
    with a pack the amount is count × pack, without one the count is the amount when none
    is given. The same thing at the same place in the same unit and with the same date adds
    up (when the packs agree; a row without a pack takes the new one). Errors:
    inventory_name_required, inventory_amount_invalid, inventory_location_invalid,
    inventory_date_invalid, inventory_full, product_not_found."""
    return _add(
        manager,
        name,
        amount=amount,
        unit=unit,
        product_id=product_id,
        location=location,
        best_before=best_before,
        note=note,
        key=key,
        category=category,
        notify=notify,
        parse=parse,
        pack=pack,
        count=count,
    )[0]


def _packs_fit(old: Any, new: float | None) -> bool:
    """Do two packs allow one row (equal, or one of them unknown)?"""
    return not old or not new or abs(float(old) - new) < 0.001


def _add(
    manager: EssensplanerManager,
    name: str | None = None,
    amount: Any = None,
    unit: Any = None,
    product_id: str | None = None,
    location: Any = None,
    best_before: Any = None,
    note: str | None = None,
    key: str | None = None,
    category: str | None = None,
    notify: bool = True,
    parse: bool = True,
    pack: Any = None,
    count: Any = None,
) -> tuple[dict[str, Any], float, str]:
    """add(): (the row, the amount added, its base unit)."""
    spec = _prepare(
        manager,
        name,
        amount=amount,
        unit=unit,
        product_id=product_id,
        location=location,
        best_before=best_before,
        note=note,
        key=key,
        category=category,
        parse=parse,
        pack=pack,
        count=count,
    )
    item = _place(manager, spec)
    if notify:
        manager._changed("inventory")
    return item, spec["amount"], spec["unit"]


def _prepare(
    manager: EssensplanerManager,
    name: str | None = None,
    amount: Any = None,
    unit: Any = None,
    product_id: str | None = None,
    location: Any = None,
    best_before: Any = None,
    note: str | None = None,
    key: str | None = None,
    category: str | None = None,
    parse: bool = True,
    pack: Any = None,
    count: Any = None,
) -> dict[str, Any]:
    """What add() puts into the stock (checked, nothing changed yet): {name, key,
    category, amount, unit, pack, product_id, location, best_before, note}."""
    product = None
    if product_id:
        from .products import product_pack, product_title, require_product

        product = require_product(manager, product_id)
    text = str(name or "").strip()
    parsed_amount: float | None = None
    parsed_unit = ""
    if text and parse:
        text, parsed_amount, parsed_unit = parse_text(text)
    if not text and product is not None:
        text = product_title(product)
    text = text.strip()[:NAME_MAX]
    if not text:
        raise _error("inventory_name_required")
    given = unit if unit is not None else parsed_unit
    size, size_unit = _base_pack(pack, given)
    number = _number(count) if count not in (None, "") else None
    if number is not None and number < 0:
        raise _error("inventory_amount_invalid")
    has_amount = amount is not None and str(amount).strip() != ""
    found = (
        product_pack(product)
        if size is None and product is not None and not has_amount and not parsed_amount
        else None
    )
    if found:
        pack_amount, pack_unit = to_pricing_base(float(found[0]), str(found[1]))
        if pack_amount:
            size = _pack_value(pack_amount)
            size_unit = "" if pack_unit == "Stück" else pack_unit
            if size is not None and size_unit not in _WEIGHTS and abs(size - 1.0) < _EPS:
                size = None  # one piece: no pack
    if size is not None and number is not None:
        value, base = _amount(number * size), size_unit
    elif has_amount:
        value, base = _unit(amount, given)
    elif number is not None and number > _EPS:
        value, base = _unit(number, given)
    elif parsed_amount:
        value, base = _amount(parsed_amount), parsed_unit
    elif size is not None:
        value, base = size, size_unit  # one pack
    else:
        value, base = 1.0, ""
    if value <= 0:
        raise _error("inventory_amount_invalid")
    if size is not None and size_unit != base:
        size = None  # the pack is in another unit than the amount
    if product is not None and not key:
        keys = [str(k) for k in product.get("keys") or [] if k]
        own = ingredient_key(text)
        key = own if own in keys or not keys else keys[0]
    key = key or ingredient_key(text)
    category = category or _category(text, base)
    place = guess_location(text, category)
    if location not in (None, ""):
        found_place = location_of(location)
        if found_place is None:
            raise _error("inventory_location_invalid", location=str(location))
        place = found_place
    until = None
    if best_before not in (None, ""):
        until = _day(best_before)
        if until is None:
            raise _error("inventory_date_invalid", date=str(best_before))
    dish = _portions_of(manager, text) if base == _PORTION and product is None else None
    if dish is not None:
        # "Wir haben noch 2 Portionen Gulasch": cooked portions that can be planned
        from .leftovers import CATEGORY as COOKED, best_before as portions_until

        category = COOKED
        place = place if location not in (None, "") else LOCATION_FRIDGE
        until = until or portions_until(manager.today(), place)
    return {
        "name": text,
        "key": key,
        "category": category,
        "amount": value,
        "unit": base,
        "pack": size,
        "product_id": product["id"] if product is not None else None,
        "location": place,
        "best_before": until,
        "note": str(note or "")[:NOTE_MAX],
        **({"dish": dish} if dish is not None else {}),
    }


def _same_row(item: dict[str, Any], spec: dict[str, Any]) -> bool:
    """Does a prepared row add up with a stock row (the same thing at the same place in the
    same unit with the same date, product and pack)? 1.9.0: fresh food without a date only
    with what was bought the same day – else the new mince would be as old as the last."""
    if item.get("dish") or spec.get("dish"):
        return False
    if not item.get("best_before") and not spec["best_before"]:
        keeps = _keep_days(item)
        if keeps is not None and keeps <= FRESH_ROW_DAYS:
            bought = _local_day(spec.get("added")) or dt_util.now().date()
            if _local_day(item.get("added")) != bought:
                return False
    return (
        item["key"] == spec["key"]
        and fold(item["name"]) == fold(spec["name"])
        and item["unit"] == spec["unit"]
        and item["location"] == spec["location"]
        and item.get("best_before") == spec["best_before"]
        and (item.get("product_id") or None) == (spec["product_id"] or None)
        and _packs_fit(item.get("pack"), spec["pack"])
    )


def _same_portions(item: dict[str, Any], spec: dict[str, Any]) -> bool:
    """Do prepared portions add up with the same dish at the same place and date?"""
    return bool(spec.get("dish")) and all(
        item.get(field) == spec[field] for field in ("dish", "unit", "location", "best_before")
    )


def _place(manager: EssensplanerManager, spec: dict[str, Any]) -> dict[str, Any]:
    """Store a prepared row: added to the same row, else a new one (error inventory_full)."""
    now = dt_util.utcnow().isoformat()
    for item in manager.inventory:
        if _same_row(item, spec) or _same_portions(item, spec):
            item["amount"] = _amount(item["amount"] + spec["amount"])
            item["updated"] = now
            if spec["pack"] is not None and not item.get("pack"):
                item["pack"] = spec["pack"]
            if spec["note"]:
                item["note"] = spec["note"]
            return item
    if len(manager.inventory) >= MAX_ITEMS:
        raise _error("inventory_full", count=MAX_ITEMS)
    item = {
        "id": uuid.uuid4().hex,
        **{k: spec[k] for k in ("name", "key", "category", "amount", "unit", "product_id")},
        "location": spec["location"],
        "best_before": spec["best_before"],
        "added": now,
        "updated": now,
        "note": spec["note"],
        "pack": spec["pack"],
        **({"dish": dict(spec["dish"])} if spec.get("dish") else {}),
    }
    manager.inventory.append(item)
    return item


def update(manager: EssensplanerManager, item_id: Any, changes: dict[str, Any]) -> dict[str, Any]:
    """Change a stock item: name, amount (+ unit), pack (1.8.0, in the unit of the amount;
    "" / 0 / None clears it; another unit without a pack clears it too), location,
    best_before ("" clears it), note. An amount of 0 removes it. Returns the item (with
    "removed": True when gone)."""
    item = require(manager, item_id)
    before = item["unit"]
    if "pack" in changes:
        unit = changes.get("unit")
        size, size_unit = _base_pack(changes["pack"], item["unit"] if unit is None else unit)
    if "name" in changes and changes["name"] is not None:
        name = str(changes["name"]).strip()[:NAME_MAX]
        if not name:
            raise _error("inventory_name_required")
        if fold(name) != fold(item["name"]):
            item["key"] = ingredient_key(name)
            if not item.get("dish"):  # cooked portions keep their aisle
                item["category"] = _category(name, item["unit"])
        item["name"] = name
    if "amount" in changes and changes["amount"] is not None:
        value = _number(changes["amount"])
        if value is None or value < 0:
            raise _error("inventory_amount_invalid")
        if value <= _EPS:
            return {**remove(manager, item["id"]), "removed": True}
        unit = changes.get("unit")
        item["amount"], item["unit"] = _unit(value, item["unit"] if unit is None else unit)
    elif changes.get("unit") is not None:
        item["amount"], item["unit"] = _unit(item["amount"], changes["unit"])
    if "pack" in changes:
        item["pack"] = size if size_unit == item["unit"] else None
    elif item["unit"] != before and item.get("pack"):
        item["pack"] = None  # its pack was counted in the old unit (cans, pieces -> grams)
    if "location" in changes and changes["location"] is not None:
        found = location_of(changes["location"])
        if found is None:
            raise _error("inventory_location_invalid", location=str(changes["location"]))
        if found != item["location"]:
            item["location"] = found
            if item.get("dish") and "best_before" not in changes:
                _redate(manager, item)
    if "best_before" in changes:
        value = changes["best_before"]
        if value in (None, ""):
            item["best_before"] = None
        else:
            until = _day(value)
            if until is None:
                raise _error("inventory_date_invalid", date=str(value))
            item["best_before"] = until
    if "note" in changes and changes["note"] is not None:
        item["note"] = str(changes["note"])[:NOTE_MAX]
    item["updated"] = dt_util.utcnow().isoformat()
    manager._changed("inventory")
    return item


def _redate(manager: EssensplanerManager, item: dict[str, Any]) -> None:
    """Cooked portions put into the freezer / the fridge get a new date (1.9.0)."""
    from .leftovers import relocated

    relocated(manager, item)


def remove(manager: EssensplanerManager, item_id: Any) -> dict[str, Any]:
    """Take an item out of the stock ("leer")."""
    item = require(manager, item_id)
    manager.inventory = [i for i in manager.inventory if i is not item]
    manager._changed("inventory")
    return item


def clear(manager: EssensplanerManager, name: str) -> list[dict[str, Any]]:
    """ "Die Milch ist leer": every stock item the name means goes. Error
    inventory_item_not_found."""
    found = find_all(manager, name)
    if not found:
        raise _error("inventory_item_not_found", name=name)
    gone = {id(i) for i in found}
    manager.inventory = [i for i in manager.inventory if id(i) not in gone]
    manager._changed("inventory")
    return found


def consume(
    manager: EssensplanerManager, ingredient: str, amount: Any = None, unit: Any = None
) -> dict[str, Any]:
    """Take an ingredient out of the stock: an amount ("200 g Reis"; ingredient may carry
    it), else everything of it. Never below zero. {ingredient, used [{name, text}],
    missing (text of what the stock did not have | None), items (what is left of it)}.
    Error inventory_item_not_found when nothing of it is in stock."""
    name, parsed_amount, parsed_unit = parse_text(ingredient)
    if not name:
        raise _error("inventory_name_required")
    if amount is not None and str(amount).strip() != "":
        value, base = _unit(amount, unit if unit is not None else parsed_unit)
    elif parsed_amount:
        value, base = _amount(parsed_amount), parsed_unit
    else:
        gone = clear(manager, name)
        return {
            "ingredient": name,
            "used": [{"name": i["name"], "text": amount_text(i)} for i in gone],
            "missing": None,
            "items": [],
        }
    key = ingredient_key(name)
    stock = pools(manager)
    found = [p for p in stock if _fits(p.item, key, {base})]
    keys = [key]
    if not found:  # nothing a recipe would take: "1 Becher Joghurt" is the strawberry one
        found = [p for p in stock if _fits(p.item, key, {base}, named=True)]
        keys = list(dict.fromkeys(p.item["key"] for p in found))
    if not found:
        from .leftovers import consume_portions  # "2 Portionen Lasagne" (1.9.0)

        if (result := consume_portions(manager, name, value, base)) is not None:
            return result
        raise _error("inventory_item_not_found", name=name)
    left: dict[str, float] = {base: value}
    used: list[tuple[Pool, float]] = []
    for own in keys:
        left, taken_now = _take(found, own, guess_category(name), left)
        used += taken_now
    _write_back(manager, found)
    manager._changed("inventory")
    return {
        "ingredient": name,
        "used": [{"name": p.item["name"], "text": _taken_text(p, taken)} for p, taken in used],
        "missing": " + ".join(format_amount(_nice(a, u), u) for u, a in left.items()) or None,
        "items": [item_view(manager, i) for i in find_all(manager, name)],
    }


# ----------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------


def amount_text(item: dict[str, Any]) -> str:
    """'2 Dosen', '1 kg', '3'."""
    return format_amount(_nice(item["amount"], item["unit"]), item["unit"])


def item_text(item: dict[str, Any]) -> str:
    """'2 Dosen Tomaten', '1 kg Reis', '3 Zwiebeln', 'Senf'."""
    unit, amount, name = item["unit"], item["amount"], item["name"]
    if unit == "" and abs(amount - 1) < _EPS:
        return name
    if unit == "" and amount > 1:
        name = pluralize(name)
    return f"{amount_text(item)} {name}"


def _nice(amount: float, unit: str) -> float:
    if unit in ("g", "ml"):
        return float(round(amount))
    return round(amount, 2)


def _local_day(stamp: Any) -> date | None:
    """The local day of a stored time ("added", "updated") or date."""
    text = str(stamp or "")
    if not text:
        return None
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        return dt_util.as_local(dt_util.parse_datetime(text)).date()  # type: ignore[arg-type]
    except (TypeError, ValueError, AttributeError):
        return None


def is_frozen(item: dict[str, Any]) -> bool:
    """In the freezer (or frozen food by its aisle)."""
    return item.get("location") == LOCATION_FREEZER or item.get("category") == "Tiefkühl"


def _kind_of(item: dict[str, Any]) -> str:
    """fresh | medium | stable of a stock item: cans and jars are stable whatever is in
    them ("1 Dose Champignons"), dry food kept in the fridge (fresh pasta) is not."""
    if item.get("dish"):
        return FRESH  # cooked portions
    if item.get("unit") in _CANNED:
        return STABLE
    kind = shelf(item["name"], item.get("category")).kind
    if kind == STABLE and item.get("location") == LOCATION_FRIDGE:
        return MEDIUM
    return kind


def _opened(item: dict[str, Any]) -> bool:
    """Something was taken out of its only pack: less than one pack is left."""
    pack = item.get("pack")
    if not pack:
        usual = shelf(item["name"], item.get("category")).pack
        unit = item.get("unit") or "Stück"
        if usual is None or not (unit == usual[1] or {unit, usual[1]} <= set(_WEIGHTS)):
            return False
        if (item.get("updated") or "") <= (item.get("added") or ""):
            return False  # a smaller pack than usual
        pack = usual[0]
    return 0 < float(item.get("amount") or 0.0) < 0.95 * float(pack)


def _keep_days(item: dict[str, Any], opened: bool = False) -> int | None:
    """How many days a perishable thing keeps after buying (opened: after opening) it –
    None: it keeps (dry, canned, frozen) or it is a cooked dish (it has its date)."""
    if is_frozen(item) or item.get("dish") or item.get("unit") in _CANNED:
        return None
    found = shelf(item["name"], item.get("category"))
    if found.kind == STABLE:
        return None
    if not opened and (
        item.get("category") in _SEALED_CATEGORIES
        or found.label in _SEALED_LABELS
        or (item.get("category") == _DOUBT_CATEGORY and _SEALED_MEAT.search(fold(item["name"])))
    ):
        return max(found.days, SEALED_DAYS)
    return found.days


@lru_cache(maxsize=4096)
def bought_days(name: str, category: str | None = None) -> int | None:
    """How many days a thing keeps (sealed) after it was bought (None: long enough)."""
    return _keep_days({"name": name, "category": category or guess_category(name)})


def estimated_until(item: dict[str, Any]) -> date | None:
    """How long a perishable thing without a best-before date is probably good (1.9.0) –
    never stored, never treated as a date: it only says what has to go first. None for
    dated, dry, canned and frozen things."""
    if item.get("best_before"):
        return None
    opened = _opened(item)
    days = _keep_days(item, opened)
    if days is None:
        return None
    start = _local_day(item.get("updated") if opened else item.get("added"))
    checked = _local_day(item.get("checked"))
    if checked is not None:
        start = max(start, checked) if start is not None else checked
    return start + timedelta(days=days) if start is not None else None


def usable_until(item: dict[str, Any]) -> date | None:
    """The last day a thing counts for a meal and the shopping list (1.9.0; None: no end).
    Frozen food always counts, dry food long after its date, fresh food only until its
    date. Meat and fish without a date end a few days after their estimate."""
    if is_frozen(item):
        return None
    until: date | None = _local_day(item.get("best_before"))
    if until is not None:
        until += timedelta(days=_GRACE[_kind_of(item)])
    elif item.get("category") == _DOUBT_CATEGORY and (guess := estimated_until(item)):
        until = guess + timedelta(days=DOUBT_DAYS)
    if until is not None and (checked := _local_day(item.get("checked"))) is not None:
        until = max(until, checked + timedelta(days=CHECKED_DAYS))
    return until


def usable(item: dict[str, Any], day: date) -> bool:
    """Can a thing still be planned for a meal on this day (usable_until())?"""
    until = usable_until(item)
    return until is None or day <= until


def _estimate_level(until: date | None, day: date) -> int:
    if until is None:
        return 0
    left = (until - day).days
    return 2 if left <= ESTIMATE_URGENT else 1 if left <= ESTIMATE_SOON else 0


def urgency(item: dict[str, Any], day: date) -> tuple[int, int | None]:
    """How soon a stock item has to go on a day: (0 fine | 1 soon | 2 has to go, days until
    its best-before date | None without one). A perishable thing without a date counts by
    its estimate (estimated_until())."""
    until = item.get("best_before")
    if until:
        try:
            left = (date.fromisoformat(until) - day).days
        except ValueError:
            left = None
        if left is not None:
            return (2 if left <= URGENT_DAYS else 1 if left <= SOON_DAYS else 0), left
    return _estimate_level(estimated_until(item), day), None


def item_view(
    manager: EssensplanerManager, item: dict[str, Any], day: date | None = None
) -> dict[str, Any]:
    """A stock item for the panel and the assistant: its fields plus text ("2 Dosen
    Tomaten"), amount_text, location_label, days_left, state ("ok" | "soon" | "urgent" |
    "expired"), step (what − / + change) and its product's title and picture. 1.9.0:
    estimated_until (a perishable thing without a date), usable (False: no longer counted
    for meals and the shopping list) and check (meat without a date: "Noch gut?")."""
    day = day or manager.today()
    level, left = urgency(item, day)
    state = "expired" if left is not None and left < 0 else ("ok", "soon", "urgent")[level]
    guess = estimated_until(item)
    good = usable(item, day)
    view = {
        **item,
        "text": item_text(item),
        "amount_text": amount_text(item),
        "location_label": LOCATION_LABELS[item["location"]],
        "days_left": left,
        "state": state,
        "estimated_until": guess.isoformat() if guess else None,
        "usable": good,
        "check": not good and left is None,
        "step": item.get("pack") or step_of(item),
        "pack_text": pack_text(item.get("pack"), item["unit"]),
    }
    if item.get("product_id"):
        store = getattr(manager, "products", None)
        product = store.get(item["product_id"]) if store is not None else None
        if product is not None:
            from .products import product_title

            view["product"] = {
                "id": product["id"],
                "title": product_title(product),
                "image": product.get("image") or None,
            }
    return view


def step_of(item: dict[str, Any]) -> float:
    """What one tap on − / + changes: 1 of a count, 50 g / 100 g / 250 g of a weight."""
    if item["unit"] not in ("g", "ml"):
        return 1.0
    amount = item["amount"]
    return 50.0 if amount <= 250 else 100.0 if amount <= 1000 else 250.0


def view(manager: EssensplanerManager) -> dict[str, Any]:
    """The stock for the panel: {items (by location, then what has to go first, then by
    name), locations [{id, label, emoji, count}], count, soon (items that have to go),
    groups (1.8.0, groups_view()), rules (rules_view()), shopping_ask (ticked-off shopping
    waits for the review, shopping_ask_active()), shopping_pending (shopping_pending()),
    shopping_stock (option "Abgehakte Einkäufe in den Vorrat legen")}. 1.11.0: items and
    groups of ready food (a pizza, a yoghurt) have ready {kind, servings of one pack,
    recipe_id | None}, everything else None – other food ready_hint {kind, servings}, what
    it could be (products.ready_hint())."""
    from .products import food_of_item, ready_hint

    day = manager.today()

    def as_food(item: dict[str, Any]) -> dict[str, Any]:
        if item.get("dish"):
            return {"ready": None, "ready_hint": None}
        food = food_of_item(manager, item)
        ready = manager.ready_view(food)
        return {"ready": ready, "ready_hint": None if ready else ready_hint(food)}

    items = [{**item_view(manager, i, day), **as_food(i)} for i in manager.inventory]
    items.sort(key=_view_order)
    rules = rules_view(manager)
    return {
        "items": items,
        "locations": [
            {
                "id": location,
                "label": LOCATION_LABELS[location],
                "emoji": LOCATION_EMOJI[location],
                "count": sum(1 for i in items if i["location"] == location),
            }
            for location in LOCATIONS
        ],
        "count": len(items),
        "soon": sum(1 for i in items if i["state"] != "ok"),
        "groups": groups_view(manager, items, rules),
        "rules": rules,
        "shopping_ask": shopping_ask_active(manager),
        "shopping_pending": shopping_pending(manager),
        "shopping_stock": stock_from_shopping(manager),
    }


def _view_order(view: dict[str, Any]) -> tuple[int, bool, str, str]:
    """Location, then what has to go first (not ok, earliest date), then the name."""
    return (
        LOCATIONS.index(view["location"]),
        view["state"] == "ok",
        view.get("best_before") or "9999",
        fold(view["name"]),
    )


# ----------------------------------------------------------------------
# Groups (1.8.0): one thing at one place in one unit, one row per best-before date
# ----------------------------------------------------------------------

_STATES = ("ok", "soon", "urgent", "expired")


def group_key(item: dict[str, Any]) -> str:
    """'<folded name>|<unit>|<location>' – the rows the panel shows as one."""
    return f"{fold(item['name'])}|{item.get('unit') or ''}|{item['location']}"


def group_rows(manager: EssensplanerManager, item: dict[str, Any]) -> list[dict[str, Any]]:
    """The rows of an item's group, the one to use first first (undated last)."""
    key = group_key(item)
    return sorted((i for i in manager.inventory if group_key(i) == key), key=_use_first)


def _group_pack(rows: list[dict[str, Any]]) -> float | None:
    """The pack of a group: the first row's that has one."""
    return next((float(r["pack"]) for r in rows if r.get("pack")), None)


def _same_pack(a: Any, b: Any) -> bool:
    """Two packs (or none) alike."""
    if not a or not b:
        return not a and not b
    return abs(float(a) - float(b)) < 0.001


def _row_pack(row: dict[str, Any], pack: float | None) -> float | None:
    """A row's own pack (another brand, another size in the group), else the group's."""
    return float(row.get("pack") or 0.0) or pack


def groups_view(
    manager: EssensplanerManager,
    views: list[dict[str, Any]] | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The stock as the panel shows it: one entry per thing at a place in a unit (its rows
    are the lots with their own best-before dates), ordered like view()["items"]. See
    _group_view()."""
    if views is None:
        day = manager.today()
        views = [item_view(manager, i, day) for i in manager.inventory]
    if rules is None:
        rules = rules_view(manager)
    by_key: dict[str, list[dict[str, Any]]] = {}
    for row in sorted(views, key=_use_first):
        by_key.setdefault(group_key(row), []).append(row)
    rule_of = _rule_lookup(rules)
    result = [_group_view(key, rows, rule_of(rows[0])) for key, rows in by_key.items()]
    result.sort(key=_view_order)
    return result


def _group_view(
    key: str, rows: list[dict[str, Any]], rule: dict[str, Any] | None
) -> dict[str, Any]:
    """{key, ids, name, unit, pack, pack_text, location, location_label, emoji, amount,
    amount_text, count (full packs | None), ready (view()), rest, rest_text, qty_text, step, best_before
    (earliest), days_left, state (the worst), lots [{id, amount, amount_text, count, rest,
    best_before, days_left, state}], product, note, rule, category, product_id}. A row with
    a pack of its own size (another brand) is counted in its packs; such a group shows its
    total."""
    first = rows[0]
    unit = first.get("unit") or ""
    pack = _group_pack(rows)
    mixed = any(r.get("pack") and not _same_pack(r["pack"], pack) for r in rows)
    total = round(sum(float(r["amount"]) for r in rows), 3)
    lots: list[dict[str, Any]] = []
    full = 0
    rest = 0.0
    for row in rows:
        count, opened = split_packs(float(row["amount"]), _row_pack(row, pack))
        full += count or 0
        rest += opened
        lots.append(
            {
                "id": row["id"],
                "amount": row["amount"],
                "amount_text": row["amount_text"],
                "count": count,
                "rest": opened,
                "best_before": row.get("best_before"),
                "days_left": row.get("days_left"),
                "state": row["state"],
                "added": row.get("added") or None,
                "estimated_until": row.get("estimated_until"),
                "usable": row.get("usable", True),
                "check": row.get("check", False),
            }
        )
    rest = round(rest, 3)
    dated = [r["best_before"] for r in rows if r.get("best_before")]
    left = [r["days_left"] for r in rows if r.get("days_left") is not None]
    amount_text = format_amount(_nice(total, unit), unit)
    rest_text = format_amount(_nice(rest, unit), unit) if pack and rest else None
    if pack and mixed:
        qty_text = amount_text  # 4 × 400 g and 1 × 500 g
    elif pack and full:
        qty_text = f"{full} × {pack_text(pack, unit)}"
    elif pack:
        qty_text = rest_text or amount_text
    else:
        qty_text = amount_text
    return {
        "key": key,
        "ids": [r["id"] for r in rows],
        "name": first["name"],
        "unit": unit,
        "pack": pack,
        "pack_text": pack_text(pack, unit),
        "location": first["location"],
        "location_label": LOCATION_LABELS[first["location"]],
        "emoji": LOCATION_EMOJI[first["location"]],
        "amount": total,
        "amount_text": amount_text,
        "count": full if pack else None,
        "rest": rest if pack else 0.0,
        "rest_text": rest_text,
        "qty_text": qty_text,
        "step": _row_pack(first, pack) or step_of(first),
        "best_before": min(dated) if dated else None,
        "days_left": min(left) if left else None,
        "state": max((r["state"] for r in rows), key=_STATES.index),
        "check": any(r.get("check") for r in rows),
        "unusable": sum(1 for r in rows if not r.get("usable", True)),
        "dish": first.get("dish"),
        "ready": next((r["ready"] for r in rows if r.get("ready")), None),
        "ready_hint": next((r["ready_hint"] for r in rows if r.get("ready_hint")), None),
        "lots": lots,
        "product": next((r["product"] for r in rows if r.get("product")), None),
        "product_id": next((r["product_id"] for r in rows if r.get("product_id")), None),
        "note": next((r["note"] for r in rows if r.get("note")), ""),
        "category": first.get("category"),
        "rule": rule,
    }


def names(manager: EssensplanerManager) -> list[str]:
    """The names in stock for "Was kann ich kochen?": what has to go first, no non-food."""
    day = manager.today()
    found = [
        i
        for i in manager.inventory
        if not is_nonfood_category(i.get("category")) and not i.get("dish")
    ]
    found.sort(key=lambda i: (-urgency(i, day)[0], _use_first(i)))
    result: list[str] = []
    for item in found:
        if item["name"] not in result:
            result.append(item["name"])
    return result


def overview(manager: EssensplanerManager, name: str | None = None) -> dict[str, Any]:
    """The stock for the assistant: {count, items [{name, text, location, best_before,
    state}], groups {location label: [texts]}, soon [texts]}; name: only that thing."""
    day = manager.today()
    found = find_all(manager, name) if name else list(manager.inventory)
    views = [item_view(manager, i, day) for i in found]
    groups: dict[str, list[str]] = {}
    for location in LOCATIONS:
        texts = [v["text"] for v in views if v["location"] == location]
        if texts:
            groups[LOCATION_LABELS[location]] = sorted(texts, key=fold)
    return {
        "count": len(views),
        "items": [
            {
                "id": v["id"],
                "name": v["name"],
                "text": v["text"],
                "amount": v["amount"],
                "unit": v["unit"],
                "location": v["location_label"],
                "best_before": v.get("best_before"),
                "state": v["state"],
            }
            for v in views
        ],
        "groups": groups,
        "soon": [v["text"] for v in views if v["state"] != "ok"],
    }


# ----------------------------------------------------------------------
# Measuring the stock against what recipes need
# ----------------------------------------------------------------------


# varieties written as one word (their keys lose the s) that serve for plain rice
_RICE = {f"{sort}rei" for sort in ("basmati", "jasmin", "langkorn", "duft", "parboiled")}


# "veganes Hack" is no mince, "Mozzarella" no vegan one (1.9.0)
_PLANT_BASED = re.compile(r"\b(vegan|vegetarisch|veggie|pflanzlich|soja)")


@lru_cache(maxsize=32768)
def same_thing(a: str, b: str) -> bool:
    """Do two ingredient keys mean the same thing in the stock? The same key, a plain name
    and its variety ("reis" – "basmati reis", never "tomate" – "gehackte tomate"), or the
    same fresh thing ("sahne" – "schlagsahne", packs.shelf)."""
    if a == b:
        return bool(a)
    if not a or not b or bool(_PLANT_BASED.search(a)) != bool(_PLANT_BASED.search(b)):
        return False
    if (a == "reis" and b in _RICE) or (b == "reis" and a in _RICE):
        return True
    words_a, words_b = a.split(), b.split()
    if words_a[-1] == words_b[-1] and (len(words_a) == 1 or len(words_b) == 1):
        return not ((set(words_a[:-1]) | set(words_b[:-1])) & _PROCESSED)
    shelf_a, shelf_b = shelf(a), shelf(b)
    return bool(shelf_a.label) and shelf_a.kind == FRESH and shelf_a.label == shelf_b.label


@lru_cache(maxsize=8192)
def food_fits(key: str, name: str) -> bool:
    """Is a stock item (its name) the sort of food an ingredient (its key) asks for (1.11)?
    A ready dish is no ingredient: a "Bistro Baguette Salami" no "Baguette", a pizza no
    "Salami" – and the other way round (ready.same_food())."""
    from .ready import same_food  # imports the kinds, which need this module

    return key == ingredient_key(name) or same_food(key, name)


_BY_NAME = frozenset({"joghurt", "becher", "dessert"})


def _named_fits(key: str, name: str) -> bool:
    """food_fits() for what somebody asks for by its name (voice, services): "Joghurt" is
    the strawberry one, too – no recipe would take it."""
    from .ready import dish_of

    return food_fits(key, name) or (dish_of(name) in _BY_NAME and fold(key) in fold(name))


def can_use(recipe: dict[str, Any], name: str, product: str = "") -> bool:
    """Can a recipe use what is left of a thing (1.11): is one of its ingredients that is
    called like it also the sort of food it is? No tsatsiki with cherry yoghurt. product:
    the title of the article."""
    own = ingredient_key(name)
    return any(
        related_keys(own, key) and food_fits(key, name) and food_fits(key, product or name)
        for ingredient in recipe.get("ingredients") or []
        if (key := ingredient_key(str(ingredient.get("name") or "")))
    )


class Article(frozenset[str]):
    """The product ids of an article (article_ids()). brand: that of a ready dish – the same
    one of another brand is another article ("Steinofenpizza Salami"), while butter is
    butter: "" for everything else."""

    brand: str = ""


def _dish_brand(product: dict[str, Any] | None) -> str:
    """The brand of a product that is a ready dish (Article.brand)."""
    from .products import product_title  # imports the manager
    from .ready import dish_for  # imports the kinds, which need this module

    if product is None or not (brand := fold(str(product.get("brand") or ""))):
        return ""
    dish = dish_for(product_title(product))
    return brand if dish is not None and not dish.plain else ""


def _same_brand(one: str, other: str) -> bool:
    """ "Wagner" is "Original Wagner"."""
    a, b = set(one.split()), set(other.split())
    return a <= b or b <= a


def article_ids(manager: EssensplanerManager, product_id: Any) -> Article:
    """The product ids that are the article of an ingredient (its product_id): itself, its
    old ids and its twins at other chains (1.11); empty for one without an article."""
    if not product_id:
        return Article()
    store = getattr(manager, "products", None)
    known = store.article_ids(product_id) if store is not None else frozenset()
    article = Article(known or {str(product_id)})
    if known:
        article.brand = _dish_brand(store.get(product_id))
    return article


def other_dish(manager: EssensplanerManager, product_id: Any, article: frozenset[str]) -> bool:
    """Is a product another ready dish than the article: that of another brand?"""
    wanted = getattr(article, "brand", "")
    if not wanted or not product_id or product_id in article:
        return False
    store = getattr(manager, "products", None)
    brand = _dish_brand(store.get(product_id)) if store is not None else ""
    return bool(brand) and not _same_brand(brand, wanted)


def with_lines(
    manager: EssensplanerManager, *groups: list[tuple[dict[str, Any], str]]
) -> list[list[tuple[dict[str, Any], str]]]:
    """Scaled ingredients of several groups (days, occasions …) for aggregate() (1.11): two
    different articles of the same name ("Steinofenpizza Salami" of two brands) get a "line"
    each – two items of the list. Twins are one article; an ingredient without an article
    is bought as the first one of its name."""
    linked: dict[str, list[str]] = {}
    for ingredient, _title in (pair for group in groups for pair in group):
        pid = ingredient.get("product_id")
        if not isinstance(pid, str) or not pid.strip():
            continue
        found = linked.setdefault(ingredient_key(str(ingredient.get("name") or "")), [])
        if pid.strip() not in found:
            found.append(pid.strip())
    lines: dict[str, dict[str, str]] = {}
    for key, pids in linked.items():
        if len(pids) < 2:
            continue
        known = [(pid, article_ids(manager, pid)) for pid in pids if manager.linked_article(pid)]
        of_pid = {pid: next(p for p, ids in known if pid in ids) for pid, _ids in known}
        if len(set(of_pid.values())) > 1:
            lines[key] = {pid: f"{key}|{first}" for pid, first in of_pid.items()}
    if not lines:
        return list(groups)

    def lined(ingredient: dict[str, Any]) -> dict[str, Any]:
        own = lines.get(ingredient_key(str(ingredient.get("name") or "")))
        if own is None:
            return ingredient
        pid = str(ingredient.get("product_id") or "").strip()
        if pid in own:
            return {**ingredient, "line": own[pid]}
        first = next(iter(own))
        return {**ingredient, "line": own[first], "product_id": first}

    return [[(lined(ingredient), title) for ingredient, title in group] for group in groups]


def _fits(
    item: dict[str, Any],
    key: str,
    units: set[str],
    article: frozenset[str] = frozenset(),
    named: bool = False,
) -> bool:
    """Does a stock item serve an ingredient (key, the units it is needed in)? Plain cans
    serve the canned thing ("2 Dosen Tomaten" are "gehackte Tomaten"), not the pieces ("3
    Tomaten"); a can of one kind is not another ("gehackte" – "passierte Tomaten").
    article (1.11, article_ids()): the article the ingredient is bought as – it always
    serves it, whatever it is called in the stock. named: somebody asks for it by its name
    (_named_fits()), no recipe."""
    own = item["key"]
    if item["unit"] == _PORTION and _PORTION not in units:
        return False  # 2 cooked portions of rice are not the 300 g of a recipe
    if article and item.get("product_id") in article:
        return True
    if item["unit"] in _CANNED and own and key and own.split()[-1] == key.split()[-1]:
        fits = own == key or (len(own.split()) == 1 and (not units or not units <= COUNT_UNITS))
    else:
        fits = same_thing(own, key)
    return fits and (_named_fits if named else food_fits)(key, item["name"])


@dataclass
class Pool:
    """What is left of a stock item to hand out, in g / ml / Stück (or its own unit)."""

    item: dict[str, Any]
    amount: float
    unit: str
    # one of the item's own unit (a can, a pack, a bunch) in the pool's unit; None when
    # the item is kept in the pool's unit
    pack: float | None
    total: float = 0.0
    taken: float = 0.0
    # 1.8.0: the row's own pack ("pack") in the pool's unit – what "1 Packung" of it is
    pack_size: float | None = None
    # 1.11: the pack of the row's product in the pool's unit – what "1 Pck." of this article is
    article_pack: float | None = None
    # 1.9.0: the last day it counts (usable_until(); None: no end)
    until: date | None = None
    # 1.11: the brand of a ready dish (Article.brand)
    brand: str = ""

    def good_on(self, day: date) -> bool:
        """Can it be used for a meal on this day?"""
        return self.until is None or day <= self.until

    def serves(self, key: str, units: set[str], article: frozenset[str] = frozenset()) -> bool:
        """_fits() – and not the ready dish of another brand than the article (1.11)."""
        wanted = getattr(article, "brand", "")
        if wanted and self.brand and not _same_brand(self.brand, wanted):
            return False
        return _fits(self.item, key, units, article)


def _stock_pack(
    manager: EssensplanerManager, item: dict[str, Any], memo: dict[Any, Any]
) -> tuple[float, str] | None:
    """The pack of a stock item counted in packs: its product's, else the usual one."""
    if (own := _product_pack(manager, item)) is not None:
        return own
    return pack_of(manager, item["name"], item["key"], item.get("category"), manager.today(), memo)


def _product_pack(manager: EssensplanerManager, item: dict[str, Any]) -> tuple[float, str] | None:
    """The pack of a stock item's product in g / ml / Stück."""
    if not item.get("product_id"):
        return None
    store = getattr(manager, "products", None)
    product = store.get(item["product_id"]) if store is not None else None
    if product is not None:
        from .products import product_pack

        if pack := product_pack(product):
            amount, unit = to_pricing_base(float(pack[0]), str(pack[1]))
            if amount and unit in ("g", "ml", "Stück"):
                return float(amount), unit
    return None


def _pool(manager: EssensplanerManager, item: dict[str, Any], memo: dict[Any, Any]) -> Pool:
    pool = _measure(manager, item, memo)
    pool.until = usable_until(item)
    if item.get("product_id"):
        pool.brand = _dish_brand(manager.linked_article(item["product_id"]))
    own_pack = _product_pack(manager, item)
    if own_pack is not None and (
        own_pack[1] == pool.unit or {own_pack[1], pool.unit} <= {"g", "ml"}
    ):
        pool.article_pack = own_pack[0]
    size = item.get("pack")
    if size:
        own = item.get("unit") or ""
        if pool.unit == own or (own in COUNT_UNITS and pool.unit == "Stück"):
            pool.pack_size = float(size)
        elif pool.pack:
            pool.pack_size = float(size) * pool.pack  # packs of 2 cans
    return pool


def _measure(manager: EssensplanerManager, item: dict[str, Any], memo: dict[Any, Any]) -> Pool:
    amount = float(item.get("amount") or 0.0)
    unit = item.get("unit") or ""
    key = item["key"]
    category = item.get("category")
    if unit in ("g", "ml"):
        return Pool(item, amount, unit, None, amount)
    if unit in COUNT_UNITS:
        if piece_weight_known(key):
            return Pool(item, amount, "Stück", None, amount)  # 3 Zwiebeln
        pack = _stock_pack(manager, item, memo)
        if pack is None or pack[1] == "Stück":
            return Pool(item, amount, "Stück", None, amount)  # 10 Eier, 1 Senf
        return Pool(item, amount * pack[0], pack[1], pack[0], amount * pack[0])  # 1 Reis (1 kg)
    size: float | None = None
    target = "g"
    if unit in _PACKAGE_UNITS:
        pack = None
        if item.get("product_id") or unit not in _SIZED_UNITS:
            pack = _stock_pack(manager, item, memo)  # its product's pack, a usual bottle
        if pack is None:
            size = convert(1.0, unit, "g", key, False, category)  # a can: 400 g
        elif pack[1] == "Stück":
            return Pool(item, amount * pack[0], "Stück", pack[0], amount * pack[0])
        else:
            size, target = pack
    else:
        size = convert(1.0, unit, "g", key, False, category)  # a bunch, a spoon
    if not size:
        return Pool(item, amount, unit, None, amount)
    return Pool(item, amount * size, target, size, amount * size)


def _hand_out_order(item: dict[str, Any]) -> tuple[bool, str, str]:
    """What is used first: the fresh before the frozen, then the earliest date (a thing
    without one: its estimate), then what was bought first."""
    until = item.get("best_before") or None
    if until is None and (guess := estimated_until(item)) is not None:
        until = guess.isoformat()
    return (is_frozen(item), until or "9999", item.get("added") or "")


def pools(manager: EssensplanerManager, memo: dict[Any, Any] | None = None) -> list[Pool]:
    """The stock to hand out, what has to go first first (cooked portions are no
    ingredient). An estimate is no date: meat without one counts for every coming meal as
    long as it is good today – what was bought for Friday is not bought again on Saturday."""
    memo = memo if memo is not None else {}
    found = [
        _pool(manager, item, memo)
        for item in sorted(manager.inventory, key=_hand_out_order)
        if not item.get("dish")
    ]
    today = manager.today()
    for pool in found:
        if not pool.item.get("best_before") and pool.good_on(today):
            pool.until = None
    return found


def _own_pack(unit: str, pool: Pool, key: str) -> float | None:
    """The row's own pack for a need of packs ("1 Pck.", "2 Packungen"; 1.8.0) – only of the
    row's own thing (or a plainer name of it: "Eierspätzle" of a row "Bürger Eierspätzle",
    not "Vanillin-Zucker" of a row "Zucker") and not of the sachets a recipe means ("1 Pck.
    Backpulver" of a multipack is one of them). Cans, cups and jars keep their usual size."""
    if unit != "Pck." or not pool.pack_size:
        return None
    words = key.split()
    if not words or not set(words) <= set(str(pool.item.get("key") or "").split()):
        return None
    if words[-1] in _PCK_WEIGHTS:
        return None
    return pool.pack_size


def _need_in(
    amount: float,
    unit: str,
    pool: Pool,
    key: str,
    category: str | None,
    article: frozenset[str] = frozenset(),
) -> float | None:
    """A needed amount in the unit of a pool (None: not comparable). article: see _fits()."""
    unit = "Stück" if unit in COUNT_UNITS else unit
    if (
        article
        and pool.item.get("product_id") in article
        and (unit in _PACKAGE_UNITS or (unit == "Stück" and not piece_weight_known(key)))
        and not (unit == pool.unit and pool.article_pack)
    ):
        # 1.11: "1 Pck." of an article is one pack of it (a row of pieces: one of them)
        size = pool.pack_size or pool.article_pack or pool.pack
        if unit == "Stück" and pool.unit in ("g", "ml") and not piece_is_pack(key, size):
            return convert(amount, unit, pool.unit, key, False, category)
        if size or pool.unit == "Stück" or unit == pool.unit:
            return amount * (size or 1.0)
    if unit == pool.unit:
        return amount
    if unit == (pool.item.get("unit") or "") and pool.pack:
        return amount * pool.pack  # "1 Dose" of cans
    if (own := _own_pack(unit, pool, key)) is not None:
        return amount * own  # "1 Packung Spätzle": the row's own pack (1.8.0)
    by_piece = piece_weight_known(key)
    if unit in _PACKAGE_UNITS:
        if pool.pack and pool.unit in ("g", "ml"):
            return amount * pool.pack  # a can / a cup is a pack of it
        return convert(amount, unit, pool.unit, key, False, category)
    if pool.unit not in ("g", "ml", "Stück"):
        return None
    if unit == "Stück" and not by_piece:
        return amount * pool.pack if pool.pack else None  # "1 Reis": a pack
    if pool.unit == "Stück" and not by_piece:
        return None  # grams of something counted in packs of unknown size
    return convert(amount, unit, pool.unit, key, False, category)


def _take(
    found: list[Pool],
    key: str,
    category: str | None,
    amounts: dict[str, float],
    on: date | None = None,
    spoiled: bool = False,
    article: frozenset[str] = frozenset(),
) -> tuple[dict[str, float], list[tuple[Pool, float]]]:
    """Hand out the stock for what is needed of one ingredient ({base unit: amount}).
    Returns (what is still missing, [(pool, taken of it)]). A stock item whose size is
    unknown ("1 Senf") covers the need with one of it. on (1.9.0): the day it is cooked –
    only what is still good that day; spoiled True: the rest after that (a meal that was
    cooked took something). article (1.11): what the ingredient is bought as (_fits())."""
    left = {unit: amount for unit, amount in amounts.items() if amount and amount > 0}
    used: dict[int, tuple[Pool, float]] = {}
    if on is not None:
        good = [p for p in found if p.good_on(on)]
        if spoiled and len(good) < len(found):
            good += [p for p in found if not p.good_on(on)]
        found = good
    for pool in found:
        if pool.amount <= _EPS or not pool.serves(key, set(amounts), article):
            continue
        for unit in list(left):
            amount = left[unit]
            if amount <= _EPS or pool.amount <= _EPS:
                continue
            need = _need_in(amount, unit, pool, key, category, article)
            if need is None:
                if pool.unit in ("g", "ml") or pool.amount < 1 - _EPS:
                    continue
                take, share = min(pool.amount, 1.0), 1.0
            else:
                take = min(pool.amount, need)
                share = take / need if need > 0 else 1.0
            if take <= 0:
                continue
            pool.amount -= take
            pool.taken += take
            left[unit] = amount * (1.0 - share)
            used[id(pool)] = (pool, used.get(id(pool), (pool, 0.0))[1] + take)
    missing = {
        unit: amount
        for unit, amount in left.items()
        if amount > max(_COVERED * amounts[unit], _EPS)
    }
    return missing, list(used.values())


def _taken_text(pool: Pool, taken: float) -> str:
    """'300 g' / '1 Dose' – what was taken of a pool, the way its item is kept."""
    unit = pool.item.get("unit") or ""
    if pool.pack:
        own = taken / pool.pack
        if abs(own * 4 - round(own * 4)) < 0.05 and own >= 0.25:
            return format_amount(round(own * 4) / 4, unit) or format_amount(own, "Stück")
        return format_amount(_nice(taken, pool.unit), pool.unit)
    if pool.unit == "Stück":
        return format_amount(_nice(taken, ""), "") if unit == "" else format_amount(taken, unit)
    return format_amount(_nice(taken, pool.unit), pool.unit)


def _write_back(manager: EssensplanerManager, found: list[Pool]) -> list[dict[str, Any]]:
    """Store what is left of the pools that were taken from; an empty item goes. A stock
    counted in packs stays that way while it is a quarter of them ("1,5 Dosen"), else it
    becomes its weight ("700 g Reis"). Returns the items that are gone."""
    gone: list[dict[str, Any]] = []
    now = dt_util.utcnow().isoformat()
    for pool in found:
        if pool.taken <= _EPS:
            continue
        item = pool.item
        spoon = item.get("unit") in ("Prise", "TL", "EL")
        tiny = max(0.02 * pool.total, 0.0 if spoon else 3.0 if pool.unit in ("g", "ml") else 0.05)
        if pool.amount <= tiny:
            gone.append(item)
            continue
        if pool.pack:
            own = pool.amount / pool.pack
            if abs(own * 4 - round(own * 4)) < 0.02:
                item["amount"] = round(own * 4) / 4
            else:
                item["amount"] = _nice(pool.amount, pool.unit)
                item["unit"] = "" if pool.unit == "Stück" else pool.unit
                if item.get("pack"):
                    # its pack in the new unit (1.8.0): 2 cans of 400 g are 800 g
                    item["pack"] = _pack_value(float(item["pack"]) * pool.pack)
        else:
            item["amount"] = _nice(pool.amount, item.get("unit") or "")
        item["updated"] = now
    if gone:
        drop = {id(i) for i in gone}
        manager.inventory = [i for i in manager.inventory if id(i) not in drop]
    return gone


def _needs(
    manager: EssensplanerManager, entries: list[tuple[dict[str, Any], str]]
) -> list[dict[str, Any]]:
    """Scaled ingredients as needs per ingredient (staples of the option "Vorrat" are
    left out: they are never bought or counted)."""
    return aggregate(with_lines(manager, entries)[0], manager.pantry)


def reserve(
    manager: EssensplanerManager,
    found: list[Pool],
    start: date,
    days: int,
    skip: tuple[str, str] | None = None,
) -> None:
    """Take what the planned meals of these days still have to cook out of the pools (each
    only what is still good on its day, 1.9.0)."""
    for offset in range(max(0, days)):
        day = start + timedelta(days=offset)
        iso = day.isoformat()
        for meal, entry in manager.plan.get(iso, {}).items():
            if entry.get("cooked") or skip == (iso, meal):
                continue
            needed, _without, _counted = manager.entry_ingredients(day, meal, entry)
            for need in _needs(manager, needed):
                if need["amounts"]:
                    _take(
                        found,
                        need["key"],
                        need.get("category"),
                        need["amounts"],
                        day,
                        article=article_ids(manager, need.get("product_id")),
                    )


def _covers(
    manager: EssensplanerManager, found: list[Pool], need: dict[str, Any], day: date
) -> bool:
    """Is there enough for an aggregated need on a day? Takes it out of the pools – like
    subtract(): some of it is enough for a need without an amount."""
    article = article_ids(manager, need.get("product_id"))
    if need["amounts"]:
        amounts, category = need["amounts"], need.get("category")
        return not _take(found, need["key"], category, amounts, day, article=article)[0]
    return any(
        p.amount > _EPS and p.good_on(day) and p.serves(need["key"], set(), article) for p in found
    )


def at_home(
    manager: EssensplanerManager, recipe: dict[str, Any], servings: int | None = None
) -> dict[str, Any]:
    """Is everything for a recipe there today (1.11, the recipe dialog)? {home, missing}:
    the names of what is not (enough) in the stock; staples are always there. Without any
    stock kept nothing is told as missing."""
    entries = manager._scaled_ingredients(recipe, servings)
    found, today = pools(manager), manager.today()
    missing = [
        need["name"]
        for need in _needs(manager, entries)
        if not _covers(manager, found, need, today)
    ]
    return {
        "home": bool(entries) and not missing,
        "missing": missing if manager.inventory else [],
    }


def home_meals(manager: EssensplanerManager, days: int = 28) -> frozenset[tuple[str, str]]:
    """The coming planned meals {(ISO date, meal)} the stock covers completely (1.11): they
    cost nothing any more. Handed out day by day like for the shopping list: the pizza at
    home is for the first of two evenings."""
    if not manager.inventory:
        return frozenset()
    found, today = pools(manager), manager.today()
    home: set[tuple[str, str]] = set()
    for offset in range(days):
        day = today + timedelta(days=offset)
        meals = manager.plan.get(day.isoformat(), {})
        for meal in sorted(meals, key=manager._meal_rank):
            if meals[meal].get("cooked"):
                continue
            entries = manager.entry_ingredients(day, meal, meals[meal])[0]
            there = [_covers(manager, found, need, day) for need in _needs(manager, entries)]
            if entries and all(there):
                home.add((day.isoformat(), meal))
    return frozenset(home)


# ----------------------------------------------------------------------
# The shopping list
# ----------------------------------------------------------------------


def subtract(
    manager: EssensplanerManager,
    aggregated: list[dict[str, Any]],
    start: date,
    bought: list[dict[str, Any]] | None = None,
    skip: set[str] | None = None,
    by_day: list[tuple[date, list[dict[str, Any]]]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What a shopping list for the days from start does not have to buy: (the aggregated
    items that are still needed – a partly covered one with the difference and "stock_note"
    ("300 g im Vorrat") –, the items the stock covers [{key, name, summary, category,
    stock ("1 kg Reis"), recipes}]). Every stock item is handed out once; the meals planned
    before the list starts come first. bought: what ticked-off items of this list put
    into the stock ([{id, amount, unit}]) – it was bought for them and is not handed out;
    skip: items (item_line()) that are bought anyway (those of occasions); by_day (1.9.0): the same
    needs per cooking day – the mince that is good until Wednesday serves Tuesday's meal,
    not Sunday's (without it everything counts for the first day); a kept item then has
    "short_from", the first cooking day it is missing on (ISO)."""
    if not manager.inventory:
        return aggregated, []
    memo: dict[Any, Any] = {}
    found = pools(manager, memo)
    by_id = {p.item["id"]: p for p in found}
    for stocked in bought or []:
        pool = by_id.get(str(stocked.get("id") or ""))
        if pool is None:
            continue
        held = _need_in(
            float(stocked.get("amount") or 0.0),
            str(stocked.get("unit") or ""),
            pool,
            pool.item["key"],
            pool.item.get("category"),
        )
        pool.amount = max(0.0, pool.amount - (held if held is not None else pool.amount))
    today = manager.today()
    if start > today:
        reserve(manager, found, today, min((start - today).days, 28))
    missing: dict[str, dict[str, float]] = {}
    given: dict[str, dict[int, tuple[Pool, float]]] = {}
    some: dict[str, Pool] = {}
    short_from: dict[str, date] = {}
    for day, needs in by_day if by_day is not None else [(start, aggregated)]:
        for need in needs:
            key, line = need["key"], item_line(need)
            if skip and line in skip:
                continue
            amounts = need.get("amounts") or {}
            article = article_ids(manager, need.get("product_id"))
            if not amounts:
                # "Petersilie" without an amount: there is some
                pool = next(
                    (
                        p
                        for p in found
                        if p.amount > _EPS and p.good_on(day) and p.serves(key, set(), article)
                    ),
                    None,
                )
                if pool is not None:
                    some.setdefault(line, pool)
                continue
            left, used = _take(found, key, need.get("category"), amounts, day, article=article)
            if left:
                short_from[line] = min(day, short_from.get(line, day))
            lacking = missing.setdefault(line, {})
            for unit, amount in left.items():
                lacking[unit] = lacking.get(unit, 0.0) + amount
            parts = given.setdefault(line, {})
            for pool, taken in used:
                parts[id(pool)] = (pool, parts.get(id(pool), (pool, 0.0))[1] + taken)
    kept: list[dict[str, Any]] = []
    covered: list[dict[str, Any]] = []
    for item in aggregated:
        line = item_line(item)
        if skip and line in skip:
            kept.append(item)
            continue
        if not item.get("amounts"):
            if (pool := some.get(line)) is None:
                kept.append(item)
            else:
                covered.append(_covered(item, item_text(pool.item)))
            continue
        left = missing.get(line, {})
        used = list(given.get(line, {}).values())
        if not used:
            kept.append(item)
            continue
        if not left:
            texts = [f"{_taken_text(p, taken)} {p.item['name']}" for p, taken in used]
            covered.append(_covered(item, ", ".join(texts)))
            continue
        note = " + ".join(_taken_text(p, taken) for p, taken in used)
        kept.append(_resummarize({**item, "amounts": left, "stock_note": f"{note} im Vorrat"}))
    if by_day is not None:
        for item in kept:
            if first := short_from.get(item_line(item)):
                item["short_from"] = first.isoformat()
    return kept, covered


def lasts(
    manager: EssensplanerManager,
    stocked: dict[str, Any],
    needs: list[tuple[date, dict[str, Any]]],
    start: date | None = None,
) -> bool:
    """Is what a ticked-off item put into the stock ({id, amount, unit}) still there for the
    meals it was bought for ([(day, aggregated need)])? False only when it was thrown away,
    used up, goes off before or less was put away than the list wanted ("short") – and
    nothing else in the stock serves them. start: the meals are those of a later list, what
    is planned before it comes first."""
    day = manager.today()
    row = next((i for i in manager.inventory if i["id"] == stocked.get("id")), None)
    bought = float(stocked.get("amount") or 0.0)

    def enough(found: list[Pool]) -> bool:
        return not any(
            _take(
                found,
                need["key"],
                need.get("category"),
                need["amounts"],
                max(on, day),
                article=article_ids(manager, need.get("product_id")),
            )[0]
            for on, need in needs
            if need.get("amounts")
        )

    found = pools(manager)
    if start is not None and start > day:
        reserve(manager, found, day, min((start - day).days, 28))
    if enough(found):
        return True
    if row is None or stocked.get("short"):
        return False
    # did it ever serve them (3 onions of a 500 g net)? Only then something is missing now
    found = pools(manager)
    for pool in found:
        if pool.item is row:
            pool.until = None
            if row["unit"] == (stocked.get("unit") or "") and row["amount"] < bought:
                pool.amount *= bought / row["amount"]
    return not enough(found)


def _covered(item: dict[str, Any], stock: str) -> dict[str, Any]:
    return {
        "key": item["key"],
        # 1.11: its article ("trotzdem kaufen")
        **({"product_id": item["product_id"]} if item.get("product_id") else {}),
        "name": item["name"],
        "summary": item["summary"],
        "category": item.get("category"),
        "stock": stock,
        "recipes": list(item.get("recipes") or []),
    }


def _resummarize(item: dict[str, Any]) -> dict[str, Any]:
    """Summary and amount text of an aggregated item after its amounts changed."""
    parts = []
    amounts: dict[str, float] = {}
    for unit, amount in item["amounts"].items():
        if unit in _WHOLE_UNITS:
            amount = float(math.ceil(amount - 1e-9))
        elif unit in ("g", "ml"):
            amount = float(max(1, round(amount / 5) * 5 if amount >= 50 else round(amount)))
        else:
            amount = round(amount, 2)
        amounts[unit] = amount
        parts.append(format_amount(amount, unit))
    item["amounts"] = amounts
    name = item["name"]
    if set(amounts) == {""} and amounts[""] <= 1:
        name = singularize(name)  # "1 Ei" of "7 Eier"
    if len(parts) == 1:
        item["summary"] = f"{parts[0]} {name}"
    else:
        item["summary"] = f"{item['name']} ({' + '.join(parts)})"
    item["amount_text"] = " + ".join(parts)
    return item


def _food_name(manager: EssensplanerManager, item: dict[str, Any]) -> str | None:
    """The name of a shopping item that can go into the stock (None: non-food – unless a
    minimum stock rule buys it: "Toilettenpapier" fills its stock again, 1.8.0)."""
    name = manager._item_name(item)
    if not name:
        return None
    category = item.get("category") or guess_category(name)
    if is_nonfood_category(category) and _rule_of_item(manager, item) is None:
        return None
    return name


def proposal_of(manager: EssensplanerManager, item: dict[str, Any]) -> dict[str, Any] | None:
    """What a ticked-off shopping item puts into the stock: {name, amount (total), unit,
    pack (one pack in unit | None), count (packs; without a pack the pieces, else 1),
    product_id, key, category} – count × the pack of its product ("2 × 250 g Butter": 500 g
    in packs of 250 g), else its amount (a count on a weight without a product buys it that
    often: "2 × 500 g Hackfleisch"), else one. None for non-food and nothing. 1.9.0: an item
    of the plan without a product is bought in whole packs, too, when their size is real
    (packs.real_pack_of()): "400 g Hackfleisch" of a 500 g offer are 500 g."""
    name = _food_name(manager, item)
    if name is None:
        return None
    category = item.get("category") or guess_category(name)
    pack = item_pack(item)
    packs = item_count(item)
    if pack is None and (real := real_pack_of(manager, item)) is not None:
        pack, packs = real
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    size: float | None = None
    bare: dict[str, Any] | None = None
    if pack is not None and pack != (1.0, "Stück"):
        size = float(pack[0])
        amount, unit = packs * size, "" if pack[1] == "Stück" else pack[1]
    elif amounts:
        unit = next((u for u in amounts if u in _WEIGHTS), next(iter(amounts)))
        amount = float(amounts[unit])
        if unit in _WHOLE_UNITS:
            amount = float(math.ceil(amount - 1e-9))
        for other, more in amounts.items():
            # "Butter (1 EL + 50 g)": all of it was bought, not only the 50 g
            if other != unit and more:
                source = "Stück" if other in COUNT_UNITS else other
                same = convert(float(more), source, unit, item.get("key") or "", False, category)
                amount += same or 0.0
        if multiplies(item, pack):
            if user_count(item) is not None and unit in _WEIGHTS:
                size = amount  # "2 × 500 g Hackfleisch": packs of 500 g
            amount *= item_count(item)
    else:
        amount, unit = float(item_count(item)), ""
        bare = _rule_of_item(manager, item)
        if bare is not None and bare.get("pack"):
            # "Spätzle" of a minimum stock rule: packs of the rule (so they count for it)
            amount, unit = amount * float(bare["pack"]), bare.get("unit") or ""
    rule = _rule_by_id(manager, item.get("stock_rule")) or bare
    if size is None and rule is not None and rule.get("pack") and rule["unit"] == unit:
        size = float(rule["pack"])  # a minimum stock item: the pack of its rule
    amount = _amount(amount)
    if amount <= 0:
        return None
    size = _pack_value(size)
    if size is not None and unit not in _WEIGHTS and abs(size - 1.0) < _EPS:
        size = None
    if size is not None:
        count: float = round(amount / size, 3)
    elif unit in _WHOLE_UNITS:
        count = amount
    else:
        count = 1.0
    product = item.get("product") if isinstance(item.get("product"), dict) else {}
    store = getattr(manager, "products", None)
    product_id = product.get("id") or item.get("product_id")
    if not product_id or store is None or store.get(product_id) is None:
        product_id = None  # the product is gone: the name is enough
    return {
        "name": name,
        "amount": amount,
        "unit": unit,
        "pack": size,
        "count": int(count) if float(count).is_integer() else count,
        "product_id": product_id,
        "key": item.get("key") or None,
        "category": category,
    }


def _remember(item: dict[str, Any], stock: dict[str, Any], amount: float, unit: str) -> None:
    """A shopping item remembers what it put into the stock (unbought() takes it out)."""
    item["stocked"] = {"id": stock["id"], "amount": _amount(amount), "unit": unit}
    item.pop("stock_skip", None)


def bought(manager: EssensplanerManager, item: dict[str, Any]) -> dict[str, Any] | None:
    """A shopping item was ticked off: what was bought goes into the stock (proposal_of():
    count × the pack of its product, else its amount, else one – with its pack). The item
    remembers it ("stocked") so that unbought() takes it out again. Non-food is not kept;
    with the option "Vor dem Einräumen auswählen" nothing goes in before shopping_apply()."""
    if not stock_from_shopping(manager) or item.get("stocked"):
        return None
    if stock_shopping_ask(manager):
        return None  # it waits for the review ("🏠 Einräumen", 1.8.0)
    return stock_now(manager, item)


def stock_now(manager: EssensplanerManager, item: dict[str, Any]) -> dict[str, Any] | None:
    """Put a ticked-off item into the stock now (proposal_of(), remembered for unbought();
    no change event). bought() without its options; a new shopping list stocks what
    waits for the review before the item goes (1.8.0)."""
    found = proposal_of(manager, item)
    if found is None:
        return None
    try:
        stock, amount, unit = _add(
            manager,
            name=found["name"],
            amount=found["amount"],
            unit=found["unit"],
            pack=found["pack"],
            product_id=found["product_id"],
            key=found["key"],
            category=found["category"],
            notify=False,
            parse=False,
        )
    except ServiceValidationError:
        return None
    _remember(item, stock, amount, unit)
    return stock


def unbought(manager: EssensplanerManager, item: dict[str, Any]) -> None:
    """A ticked-off item is open again: what it put into the stock goes out (as far as it
    is still there); it is no longer left out of the review ("stock_skip")."""
    item.pop("stock_skip", None)
    stocked = item.pop("stocked", None)
    if not isinstance(stocked, dict):
        return
    stock = next((i for i in manager.inventory if i["id"] == stocked.get("id")), None)
    if stock is None:
        return
    pool = _pool(manager, stock, {})
    held = _need_in(
        float(stocked.get("amount") or 0.0),
        str(stocked.get("unit") or ""),
        pool,
        stock["key"],
        stock.get("category"),
    )
    take = min(pool.amount, held if held is not None else pool.amount)
    pool.amount -= take
    pool.taken += take
    _write_back(manager, [pool])


# ----------------------------------------------------------------------
# Ticked-off shopping into the stock with a choice (1.8.0, "🏠 Einräumen")
# ----------------------------------------------------------------------


def waiting(manager: EssensplanerManager, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items that wait for the review (ticked-off food, not in the stock, not left
    out; only while ticked-off shopping waits for it, shopping_ask_active())."""
    if not shopping_ask_active(manager):
        return []
    return [
        item
        for item in items
        if item.get("status") == "completed"
        and not item.get("stocked")
        and not item.get("stock_skip")
        and _food_name(manager, item) is not None
    ]


def shopping_pending(manager: EssensplanerManager) -> int:
    """Ticked-off food on the shopping list that is neither in the stock nor left out (0
    while ticked-off shopping does not go into the stock)."""
    if not stock_from_shopping(manager):
        return 0
    return sum(
        1
        for item in getattr(manager, "shopping", None) or []
        if item.get("status") == "completed"
        and not item.get("stocked")
        and not item.get("stock_skip")
        and _food_name(manager, item) is not None
    )


def _held(
    manager: EssensplanerManager, item: dict[str, Any]
) -> tuple[dict[str, Any] | None, float]:
    """The stock row a ticked-off item went into and what of it is still there (in the
    row's own unit; cooked or eaten is gone): (None, 0) when the row is gone."""
    stocked = item.get("stocked")
    if not isinstance(stocked, dict):
        return None, 0.0
    row = next((i for i in manager.inventory if i["id"] == stocked.get("id")), None)
    if row is None:
        return None, 0.0
    pool = _pool(manager, row, {})
    held = _need_in(
        float(stocked.get("amount") or 0.0),
        str(stocked.get("unit") or ""),
        pool,
        row["key"],
        row.get("category"),
    )
    held = pool.amount if held is None else min(held, pool.amount)
    if pool.pack:
        held /= pool.pack
    return row, round(max(held, 0.0), 3)


def _stocked_proposal(
    manager: EssensplanerManager, item: dict[str, Any], found: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The review's values of an item in the stock: what of it is still there (its row's
    name, unit and pack) – (proposal, its row); used up ("used_up"): what was bought."""
    row, held = _held(manager, item)
    if row is None or held <= _EPS:
        return {**found, "used_up": True}, None
    unit = row["unit"]
    pack = _pack_value(row.get("pack"))
    if pack is not None:
        count: float = round(held / pack, 3)
    elif unit in _WHOLE_UNITS:
        count = held
    else:
        count = 1.0
    return {
        **found,
        "name": row["name"],
        "key": row["key"],
        "category": row.get("category") or found.get("category"),
        "product_id": row.get("product_id"),
        "amount": held,
        "unit": unit,
        "pack": pack,
        "count": int(count) if float(count).is_integer() else count,
        "used_up": False,
    }, row


def shopping_review(manager: EssensplanerManager) -> list[dict[str, Any]]:
    """The ticked-off food of the shopping list for the review: [{uid, name, summary, count,
    pack, pack_text, unit, amount, amount_text, location, location_label, stocked, used_up,
    skipped, best_before, product_id, category}] – what proposal_of() would put in; an item
    in the stock already shows what of it is still there (its row's place and date), one
    that is used up ("used_up", not "stocked") what was bought."""
    from .quantity import text as quantity_text

    rows: list[dict[str, Any]] = []
    for item in manager.shopping:
        if item.get("status") != "completed":
            continue
        found = proposal_of(manager, item)
        if found is None:
            continue
        stocked = isinstance(item.get("stocked"), dict)
        row = None
        if stocked:
            found, row = _stocked_proposal(manager, item, found)
        place = (
            row["location"] if row is not None else guess_location(found["name"], found["category"])
        )
        unit = found["unit"]
        rows.append(
            {
                "uid": item.get("uid"),
                "name": found["name"],
                "summary": quantity_text(item),
                "count": found["count"],
                "pack": found["pack"],
                "pack_text": pack_text(found["pack"], unit),
                "unit": unit,
                "amount": found["amount"],
                "amount_text": format_amount(_nice(found["amount"], unit), unit),
                "location": place,
                "location_label": LOCATION_LABELS[place],
                "stocked": stocked and row is not None,
                "used_up": stocked and row is None,
                "skipped": bool(item.get("stock_skip")),
                "best_before": row.get("best_before") if row is not None else None,
                "product_id": found["product_id"],
                "category": found["category"],
            }
        )
    return rows


def _apply_spec(
    manager: EssensplanerManager, row: dict[str, Any], found: dict[str, Any]
) -> dict[str, Any]:
    """The stock row a reviewed shopping item becomes (_prepare(); errors as add()): the
    given values, else those of the proposal (converted when the unit was changed)."""
    name = str(row.get("name") or "").strip() or str(found.get("name") or "")
    same = fold(name) == fold(str(found.get("name") or ""))
    unit = row.get("unit")
    factor: float | None = 1.0
    if unit is None:
        unit = found.get("unit") or ""
    else:
        size, base = to_base(1.0, normalize_unit(str(unit)))
        factor = size if size and base == (found.get("unit") or "") else None

    def proposed(key: str) -> float | None:
        value = found.get(key)
        return None if value is None or not factor else float(value) / factor

    pack = row["pack"] if "pack" in row else proposed("pack")
    count = row.get("count")
    amount = row.get("amount")
    if amount is None:
        amount = proposed("amount")
        if pack in (None, "", 0) and count is not None and amount and found.get("count"):
            amount = float(count) * amount / float(found["count"])  # 5 instead of 3 onions
    return _prepare(
        manager,
        name,
        amount=amount,
        unit=unit,
        pack=pack,
        count=count,
        product_id=found.get("product_id") if same else None,
        key=found.get("key") if same else None,
        category=found.get("category") if same else None,
        location=row.get("location"),
        best_before=row.get("best_before"),
        parse=False,
    )


def shopping_apply(manager: EssensplanerManager, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The review of ticked-off shopping: rows [{uid, take, name?, count?, pack?, unit?,
    amount?, location?, best_before?}]. take: into the stock with these values (count ×
    pack, else the amount; else what shopping_review() shows – for an item in the stock
    already what of it is still there: it is taken out first and put in again, so a new
    place or date does not bring back what was eaten; a used-up item only with a quantity),
    remembered like bought() does; not take: out of the stock again and left out
    ("stock_skip"). An item that does not fit stays as it was. One change event.
    {stocked, skipped, failed [{uid, name, error}]}."""
    from .manager import error_message

    by_uid = {str(i.get("uid")): i for i in manager.shopping}
    stocked = skipped = 0
    failed: list[dict[str, str]] = []
    for row in rows:
        uid = str(row.get("uid") or "")
        item = by_uid.get(uid)
        if item is None:
            failed.append(
                {
                    "uid": uid,
                    "name": str(row.get("name") or ""),
                    "error": error_message(_error("shopping_item_not_found")),
                }
            )
            continue
        if not row.get("take", True):
            if item.get("stocked"):
                unbought(manager, item)
            item["stock_skip"] = True
            skipped += 1
            continue
        proposal = proposal_of(manager, item)
        found = proposal or {"name": manager._item_name(item)}
        if proposal is not None and isinstance(item.get("stocked"), dict):
            found = _stocked_proposal(manager, item, proposal)[0]
            if found["used_up"] and row.get("count") is None and row.get("amount") is None:
                continue  # eaten up: nothing goes back without a new quantity
        before = list(manager.inventory)  # undone when it does not fit
        held = next(
            (i for i in manager.inventory if i["id"] == (item.get("stocked") or {}).get("id")),
            None,
        )
        was = dict(held) if held is not None else None
        flags = {k: item[k] for k in ("stocked", "stock_skip") if k in item}
        try:
            spec = _apply_spec(manager, row, found)
            if item.get("stocked"):
                unbought(manager, item)
            stock = _place(manager, spec)
        except HomeAssistantError as err:
            manager.inventory = before
            if held is not None and was is not None:
                held.clear()
                held.update(was)
            item.update(flags)
            failed.append(
                {
                    "uid": uid,
                    "name": str(row.get("name") or found.get("name") or ""),
                    "error": error_message(err),
                }
            )
            continue
        _remember(item, stock, spec["amount"], spec["unit"])
        if proposal and spec["unit"] == proposal["unit"] and spec["amount"] < proposal["amount"]:
            item["stocked"]["short"] = True  # less than the list wanted: lasts()
        stocked += 1
    if rows:
        manager._changed("inventory")
    return {"stocked": stocked, "skipped": skipped, "failed": failed}


# ----------------------------------------------------------------------
# Cooking
# ----------------------------------------------------------------------


def cooked(
    manager: EssensplanerManager,
    entries: list[tuple[dict[str, Any], str]],
    day: date | None = None,
    whole: set[str] | None = None,
    records: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """A meal was cooked: its (scaled) ingredients leave the stock – as far as they are
    there, never below zero; what is used up disappears. Staples and things whose amount
    cannot be compared stay. Returns [{name, text}] of what was taken.

    1.9.0: what was still good on the day (default today) is taken first, spoiled food only
    when there is nothing else. whole: the things of which the whole pack was cooked
    (packs.whole_keys()) – the small rest of their opened pack goes, too. records: filled
    with what uncooked() needs to put everything back."""
    if not stock_from_cooking(manager) or not manager.inventory or not entries:
        return []
    day = day or manager.today()
    found = pools(manager)
    before = {id(p): dict(p.item) for p in found} if records is not None else {}
    taken: list[dict[str, Any]] = []
    for need in _needs(manager, entries):
        if not need["amounts"]:
            continue
        article = article_ids(manager, need.get("product_id"))
        fitting = [
            p
            for p in found
            if (article and p.item.get("product_id") in article)
            or (
                p.unit in ("g", "ml", "Stück")
                and (p.pack or p.unit != "Stück" or _counted(p, need))
            )
        ]
        left, used = _take(
            fitting,
            need["key"],
            need.get("category"),
            need["amounts"],
            day,
            spoiled=True,
            article=article,
        )
        if left and article.brand:
            # 1.11: another brand's instead – bought because the article was not to be had
            used += _take(
                fitting, need["key"], need.get("category"), left, day, True, frozenset(article)
            )[1]
        taken.extend({"name": p.item["name"], "text": _taken_text(p, part)} for p, part in used)
        if whole and used and any(same_thing(need["key"], key) for key in whole):
            _finish_pack(used[-1][0])
    _write_back(manager, found)
    if records is not None:
        left = {id(i) for i in manager.inventory}
        for pool in found:
            if pool.taken <= _EPS:
                continue
            after = (
                {k: pool.item.get(k) for k in ("amount", "unit", "pack")}
                if id(pool.item) in left
                else None
            )
            records.append(
                {
                    "row": before[id(pool)],
                    "after": after,
                    "amount": round(pool.taken, 3),
                    "unit": "" if pool.unit == "Stück" else pool.unit,
                }
            )
    return taken


def _finish_pack(pool: Pool) -> None:
    """The small rest of the opened pack was cooked with the meal ("ganze Packung
    verwenden")."""
    size = pool.pack_size or pool.pack
    if not size:
        usual = shelf(pool.item["name"], pool.item.get("category")).pack
        size = usual[0] if usual else None
    if not size:
        return
    _full, rest = split_packs(pool.amount, size)
    if 0 < rest <= WHOLE_SHARE * size + _EPS:
        pool.amount -= rest
        pool.taken += rest


def uncooked(manager: EssensplanerManager, records: Any) -> int:
    """A meal was not cooked after all (1.9.0): what cooked() took goes back – a row that
    was used up comes back as it was, a changed one gets its amount again (as long as it is
    still counted in the same unit). Returns the number of rows put back."""
    if not isinstance(records, list):
        return 0
    now = dt_util.utcnow().isoformat()
    restored = 0
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("row"), dict):
            continue
        loaded = load([record["row"]])
        if not loaded:
            continue
        row = loaded[0]
        after = record.get("after") if isinstance(record.get("after"), dict) else None
        same_unit = after is None or after.get("unit") == row["unit"]
        taken = row["amount"] - (float(after.get("amount") or 0.0) if after else 0.0)
        current = next((i for i in manager.inventory if i["id"] == row["id"]), None)
        if current is None:
            if len(manager.inventory) >= MAX_ITEMS:
                continue
            if after is not None:
                # some was left after cooking and is gone since: only what the meal took
                if same_unit:
                    row["amount"] = _amount(taken)
                else:
                    row["amount"] = _amount(float(record.get("amount") or 0.0))
                    row["unit"], row["pack"] = str(record.get("unit") or ""), None
            if row["amount"] <= _EPS:
                continue
            manager.inventory.append(row)
        elif after is not None and all(
            current.get(k) == after.get(k) for k in ("amount", "unit", "pack")
        ):
            current.update({k: row[k] for k in ("amount", "unit", "pack")})
            current["updated"] = row["updated"]
        elif same_unit and current["unit"] == row["unit"]:
            current["amount"] = _amount(current["amount"] + max(taken, 0.0))
            current["updated"] = now
        elif current["unit"] == record.get("unit"):
            current["amount"] = _amount(current["amount"] + float(record.get("amount") or 0.0))
            current["updated"] = now
        else:
            continue
        restored += 1
    return restored


def still_good(manager: EssensplanerManager, ids: list[str]) -> None:
    """ "Noch gut" (1.9.0): somebody looked at these rows – they count again for
    CHECKED_DAYS."""
    items = [require(manager, item_id) for item_id in ids]
    for item in items:
        item["checked"] = manager.today().isoformat()
    manager._changed("inventory")


def _counted(pool: Pool, need: dict[str, Any]) -> bool:
    """A stock counted in pieces of unknown size is only used by a need in pieces."""
    return piece_weight_known(need["key"]) or set(need["amounts"]) <= COUNT_UNITS


# ----------------------------------------------------------------------
# Planning
# ----------------------------------------------------------------------


def context(
    manager: EssensplanerManager, day: date, skip: tuple[str, str] | None = None
) -> dict[str, Any] | None:
    """What factor() and reasons() need for one day: the stock that is not spoken for by
    the meals planned around (from today to a week after the day; skip: one slot left
    out). None without a stock."""
    if not manager.inventory:
        return None
    food = [
        i
        for i in manager.inventory
        if not is_nonfood_category(i.get("category")) and not i.get("dish")
    ]
    if not food:
        return None
    memo: dict[Any, Any] = {}
    found = [_pool(manager, item, memo) for item in sorted(food, key=_hand_out_order)]
    today = manager.today()
    first = min(today, day)
    reserve(manager, found, first, (day - first).days + RESERVE_DAYS, skip)
    # 1.9.0: what is spoiled by then is no reason for a dish
    free = [p for p in found if p.amount > max(0.05 * p.total, _EPS) and p.good_on(day)]
    return {
        "day": day,
        "pools": free,
        "keys": {p.item["key"] for p in free},
        "urgency": {id(p): _pool_urgency(p, day) for p in free},
        "cache": {},
    }


def _pool_urgency(pool: Pool, day: date) -> tuple[int, int | None]:
    """urgency() of what the planned meals leave: the rest of a pack of fresh food that one
    of them opens has to go (1.9.0; plan_packs() leaves these rests to the stock)."""
    level, left = urgency(pool.item, day)
    if level < 2 and pool.taken > _EPS and not is_frozen(pool.item):
        found = shelf(pool.item["name"], pool.item.get("category"))
        size = pool.pack_size or pool.pack or (found.pack[0] if found.pack else None)
        if found.kind == FRESH and size and pool.unit in ("g", "ml", "Stück"):
            _full, rest = split_packs(pool.amount, size)
            if rest > 0.04 * size:
                return 2, left
    return level, left


def _matches(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    ctx: dict[str, Any],
) -> list[tuple[Pool, int, int | None]]:
    """The stock a recipe uses: [(pool, urgency level, days left)] – one per stock item,
    only where the stock covers a good part of what the recipe needs."""
    cache_key = (recipe["id"], servings)
    cached = ctx["cache"].get(cache_key)
    if cached is not None:
        return cached
    found: list[tuple[Pool, int, int | None]] = []
    seen: set[int] = set()
    pantry = manager.pantry
    base = recipe.get("servings") or manager.default_servings
    scale = (servings or base) / base
    for ingredient in recipe.get("ingredients", []):
        name = str(ingredient.get("name") or "").strip()
        if not name or is_pantry_item(name, pantry):
            continue
        key = ingredient_key(name)
        amount = ingredient.get("amount")
        base_amount, unit = to_base(amount, ingredient.get("unit") or "")
        units = {unit} if amount is not None else set()
        article = article_ids(manager, ingredient.get("product_id"))
        for pool in ctx["pools"]:
            if id(pool) in seen or not pool.serves(key, units, article):
                continue
            if base_amount:
                need = _need_in(
                    float(base_amount) * scale, unit, pool, key, ingredient.get("category"), article
                )
                if need is not None and pool.amount < COVER_SHARE * need:
                    continue
            seen.add(id(pool))
            level, left = ctx["urgency"][id(pool)]
            found.append((pool, level, left))
            break
    ctx["cache"][cache_key] = found
    return found


def factor(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    ctx: dict[str, Any] | None,
) -> float:
    """Weight of a recipe in suggestions: more for every ingredient that is in stock,
    clearly more for one that has to go soon. 1.0 without a stock."""
    if ctx is None:
        return 1.0
    score = 0.0
    for _used, level, _left in _matches(manager, recipe, servings, ctx):
        score += (1.0, STOCK_SOON, STOCK_URGENT)[level]
    return 1.0 + STOCK_BONUS * min(score, STOCK_MAX)


def uses_urgent(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    ctx: dict[str, Any] | None,
) -> bool:
    """Does a recipe use food that has to go in the next days?"""
    return ctx is not None and any(
        level > 1 for _used, level, _left in _matches(manager, recipe, servings, ctx)
    )


def reasons(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    day: date,
    servings: int | None = None,
    meal: str | None = None,
    ctx: dict[str, Any] | None = None,
) -> list[str]:
    """Why a recipe fits the stock: ["⏳ Sahne muss weg (bis 12.12.)", "🏠 aus dem Vorrat:
    Reis, Tomaten"]."""
    if ctx is None:
        ctx = context(manager, day, (day.isoformat(), meal) if meal else None)
    if ctx is None:
        return []
    result: list[str] = []
    plain: list[str] = []
    for pool, level, left in _matches(manager, recipe, servings or manager.default_servings, ctx):
        name = pool.item["name"]
        if level == 0:
            if name not in plain:
                plain.append(name)
            continue
        until = pool.item.get("best_before")
        when = ""
        if until and left is not None:
            when = f" ({'seit' if left < 0 else 'bis'} {int(until[8:10])}.{int(until[5:7])}.)"
        verb = "müssen" if _plural(name) else "muss"
        result.append(f"⏳ {name} {verb} weg{when}")
    if plain:
        result.append(f"🏠 aus dem Vorrat: {', '.join(plain[:REASON_NAMES])}")
    return result[:3]


def rescues(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    servings: int | None,
    ctx: dict[str, Any] | None,
    last: date,
) -> list[tuple[str, str]]:
    """What a recipe uses of the stock that ends until last or has to go soon anyway (1.9.0,
    for the AI's week plan): [(name, last good day or "")], the most urgent first. The name
    is what the AI may know (_ai_name()): never "Hackfleisch von Onkel Bert"."""
    if ctx is None:
        return []
    names: dict[int, str] = ctx.setdefault("ai_names", {})
    found = []
    for pool, level, _left in _matches(manager, recipe, servings, ctx):
        until = str(pool.item.get("best_before") or "")[:10]
        if level or (until and until <= last.isoformat()):
            if (name := names.get(id(pool))) is None:
                name = names[id(pool)] = _ai_name(manager, pool.item)
            if name:
                found.append((-level, until or "9999", name, until))
    return [(name, until) for _level, _sort, name, until in sorted(found)][:3]


def _plural(name: str) -> bool:
    """'Tomaten' (müssen weg), not 'Sahne' or 'Schinken' (muss weg)."""
    low = name.lower()
    if shelf(name).art == "p" or low.endswith(("pilze", "äpfel")):
        return True
    return (
        singularize(name) != name and pluralize(name) == name and not low.endswith(("ken", "chen"))
    )


# things that are not eaten or that are nobody's business, whatever aisle their name sounds
# like ("Hundefutter mit Rind", "Hustensaft"; "Studentenfutter" is food)
_NOT_FOR_AI = re.compile(
    r"(?<!studenten)futter|leckerli|husten|magentee|tablette|kapsel|dragee|spray|teebaum|salbe|"
    r"pflaster|(augen|nasen|ohren|magen)tropfen|medikament|medizin|arznei|aspirin|ibuprofen|"
    r"paracetamol|magnesium|\bvitamin|grillkohle|brikett"
)


def _ai_name(manager: EssensplanerManager, item: dict[str, Any]) -> str:
    """What the AI is told about a stock item: the name of its product, else the food words
    of what was typed ("Marmelade von Oma" -> "Marmelade") or the aisle – "" for
    things that are no food ("Aspirin")."""
    from .ai import food_text
    from .products import product_title
    from .profile import known_food

    if _NOT_FOR_AI.search(fold(item["name"])):
        return ""
    category = str(item.get("category") or "") or guess_category(item["name"])
    unknown = category in ("", "Sonstiges")
    product = _product_of(manager, item.get("product_id"))
    if product is not None and not product.get("manual"):
        name = product_title(product)
        if is_nonfood_category(product.get("category")) or (unknown and not known_food(name)):
            return ""
        return name
    return food_text(manager, item["name"], "" if unknown else category)


def soon_for_ai(manager: EssensplanerManager, day: date) -> list[dict[str, Any]]:
    """The stock for the AI (no personal data): [{ingredient, amount, best_before?,
    use_soon?}], what has to go first first, at most 40. Only food, and of a typed name only
    its food words (_ai_name())."""
    rows: list[tuple[int, dict[str, Any]]] = []
    for item in manager.inventory:
        if is_nonfood_category(item.get("category")) or is_pantry_item(
            item["name"], manager.pantry
        ):
            continue
        if item.get("dish") or not usable(item, day):
            continue
        if not (name := _ai_name(manager, item)):
            continue
        level, _left = urgency(item, day)
        row: dict[str, Any] = {"ingredient": name, "amount": amount_text(item)}
        if item.get("best_before"):
            row["best_before"] = item["best_before"]
        if level:
            row["use_soon"] = True
        rows.append((level, row))
    rows.sort(key=lambda r: (-r[0], r[1].get("best_before") or "9999"))
    return [row for _, row in rows[:40]]


# ----------------------------------------------------------------------
# Minimum stock (1.8.0, "📌 Immer da haben"): manager.stock_rules
# ----------------------------------------------------------------------


def load_rules(data: Any) -> list[dict[str, Any]]:
    """The stored minimum stock rules {id, name, key, unit, pack, minimum, product_id,
    armed, added} (only well-formed ones). minimum counts packs when the rule has a pack,
    else the amount in its (base) unit; armed: the stock was at the minimum since the rule
    last put the thing on the shopping list."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in data if isinstance(data, list) else []:
        if not isinstance(raw, dict) or not raw.get("id") or not str(raw.get("name") or "").strip():
            continue
        minimum = _number(raw.get("minimum"))
        if minimum is None or minimum <= _EPS or str(raw["id"]) in seen:
            continue
        seen.add(str(raw["id"]))
        name = str(raw["name"]).strip()[:NAME_MAX]
        result.append(
            {
                "id": str(raw["id"]),
                "name": name,
                "key": str(raw.get("key") or ingredient_key(name)),
                "unit": str(raw.get("unit") or ""),
                "pack": _pack_value(raw.get("pack")),
                "minimum": round(min(minimum, MAX_AMOUNT), 3),
                "product_id": raw.get("product_id") or None,
                "armed": bool(raw.get("armed", True)),
                "added": str(raw.get("added") or ""),
            }
        )
    return result[:MAX_RULES]


def _rules(manager: EssensplanerManager) -> list[dict[str, Any]]:
    rules = getattr(manager, "stock_rules", None)
    return rules if isinstance(rules, list) else []


def _rule_by_id(manager: EssensplanerManager, rule_id: Any) -> dict[str, Any] | None:
    if not rule_id:
        return None
    return next((r for r in _rules(manager) if r["id"] == str(rule_id)), None)


def _rule_matches(rule: dict[str, Any], item: dict[str, Any]) -> bool:
    """Does a stock row count for a rule (the same name or key, the same unit; the place
    does not matter)? Cooked portions never do."""
    if item.get("dish") or (item.get("unit") or "") != (rule.get("unit") or ""):
        return False
    if fold(str(item.get("name") or "")) == fold(rule["name"]):
        return True
    return bool(rule.get("key")) and item.get("key") == rule["key"]


def _rule_lookup(rules: list[dict[str, Any]]) -> Any:
    """row -> the first rule (in the order of rules) that counts it (_rule_matches()), found
    without comparing every rule with every row."""
    by_name: dict[tuple[str, str], int] = {}
    by_key: dict[tuple[str, str], int] = {}
    for index, rule in enumerate(rules):
        unit = rule.get("unit") or ""
        by_name.setdefault((unit, fold(rule["name"])), index)
        if rule.get("key"):
            by_key.setdefault((unit, rule["key"]), index)

    def rule_of(item: dict[str, Any]) -> dict[str, Any] | None:
        if item.get("dish"):
            return None
        unit = item.get("unit") or ""
        found = [
            n
            for n in (
                by_name.get((unit, fold(str(item.get("name") or "")))),
                by_key.get((unit, item.get("key") or "")) if item.get("key") else None,
            )
            if n is not None
        ]
        return rules[min(found)] if found else None

    return rule_of


def _needed(rule: dict[str, Any]) -> float:
    return float(rule["minimum"]) * float(rule.get("pack") or 1.0)


def _short(rule: dict[str, Any], have: float) -> float:
    """What is missing up to a rule's minimum (0: enough) – less than 1 g / ml is enough
    ("999,6 g" of 1 kg Mehl)."""
    missing = _needed(rule) - have
    least = 1.0 - _EPS if (rule.get("unit") or "") in _WEIGHTS else _EPS
    return missing if missing >= least else 0.0


StockIndex = dict[str, tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]]


def _stock_index(manager: EssensplanerManager) -> StockIndex:
    """The stock rows by unit, then by folded name and by key (rule_have() of many rules)."""
    index: StockIndex = {}
    for item in manager.inventory:
        names, keys = index.setdefault(item.get("unit") or "", ({}, {}))
        names.setdefault(fold(str(item.get("name") or "")), []).append(item)
        if item.get("key"):
            keys.setdefault(item["key"], []).append(item)
    return index


def rule_have(
    manager: EssensplanerManager, rule: dict[str, Any], index: StockIndex | None = None
) -> float:
    """What the stock holds of a rule's thing (in its unit; the rows _rule_matches(), each
    once). index: _stock_index() for several rules."""
    if index is None:
        index = _stock_index(manager)
    names, keys = index.get(rule.get("unit") or "", ({}, {}))
    rows = {id(i): i for i in names.get(fold(rule["name"]), [])}
    if rule.get("key"):
        rows.update((id(i), i) for i in keys.get(rule["key"], []))
    # 1.9.0: spoiled food and cooked portions are no stock to rely on
    day = manager.today()
    return round(
        sum(float(i["amount"]) for i in rows.values() if not i.get("dish") and usable(i, day)), 3
    )


OpenIndex = dict[str, dict[str, dict[str, Any]]]


def _item_products(item: dict[str, Any]) -> list[str]:
    """The product ids a shopping item buys (its own, the chosen one)."""
    found = [item.get("product_id")]
    for field in ("product", "chosen"):
        if isinstance(item.get(field), dict):
            found.append(item[field].get("product_id") or item[field].get("id"))
    return [str(p) for p in found if p]


def _open_index(manager: EssensplanerManager) -> OpenIndex:
    """The open shopping items by what a rule knows its thing by: its id ("stock_rule"),
    the key, the folded name, the product."""
    index: OpenIndex = {"rule": {}, "key": {}, "name": {}, "product": {}}
    for item in getattr(manager, "shopping", None) or []:
        if item.get("status") == "completed":
            continue
        if item.get("stock_rule"):
            index["rule"].setdefault(str(item["stock_rule"]), item)
        if item.get("key"):
            index["key"].setdefault(str(item["key"]), item)
        index["name"].setdefault(fold(manager._item_name(item)), item)
        for product_id in _item_products(item):
            index["product"].setdefault(product_id, item)
    return index


def _rule_item(
    manager: EssensplanerManager, rule: dict[str, Any], index: OpenIndex | None = None
) -> dict[str, Any] | None:
    """The open shopping item that buys a rule's thing: put there by the rule, or the same
    thing by key (the rule's, its name's own), name or product (a rule whose key comes from
    its product is still "Spätzle" on the list). index: _open_index() for several rules."""
    if index is None:
        index = _open_index(manager)
    found = index["rule"].get(rule["id"])
    for key in (rule.get("key"), ingredient_key(rule["name"])):
        if found is None and key:
            found = index["key"].get(key)
    if found is None:
        found = index["name"].get(fold(rule["name"]))
    if found is None and rule.get("product_id"):
        found = index["product"].get(str(rule["product_id"]))
    return found


def _rule_of_item(manager: EssensplanerManager, item: dict[str, Any]) -> dict[str, Any] | None:
    """The rule a shopping item buys for: its "stock_rule", else the rule of the same thing
    (key, name)."""
    rule = _rule_by_id(manager, item.get("stock_rule"))
    rules = _rules(manager)
    if rule is not None or not rules:
        return rule
    key = item.get("key")
    folded = fold(manager._item_name(item))
    return next(
        (
            r
            for r in rules
            if fold(r["name"]) == folded
            or (key and key in (r.get("key"), ingredient_key(r["name"])))
        ),
        None,
    )


def _packs_word(count: float) -> str:
    return "Packung" if abs(count - 1.0) < _EPS else "Packungen"


def rule_view(
    manager: EssensplanerManager,
    rule: dict[str, Any],
    index: StockIndex | None = None,
    open_index: OpenIndex | None = None,
) -> dict[str, Any]:
    """{id, name, key, unit, pack, pack_text, minimum, minimum_text ("2 Packungen" /
    "500 g" / "3"), have, have_text, missing (below the minimum), on_list (an open shopping
    item buys it), armed, product_id}."""
    pack = rule.get("pack")
    unit = rule.get("unit") or ""
    minimum = float(rule["minimum"])
    have = rule_have(manager, rule, index)
    if pack:
        minimum_text = f"{format_number(minimum)} {_packs_word(minimum)}"
        full, rest = split_packs(have, pack)
        have_text = f"{full} {_packs_word(float(full or 0))}"
        if rest:
            rest_text = format_amount(_nice(rest, unit), unit)
            have_text = f"{have_text} + {rest_text}" if full else rest_text
    else:
        minimum_text = format_amount(_nice(minimum, unit), unit)
        have_text = format_amount(_nice(have, unit), unit)
    return {
        "id": rule["id"],
        "name": rule["name"],
        "key": rule.get("key"),
        "unit": unit,
        "pack": pack,
        "pack_text": pack_text(pack, unit),
        "minimum": minimum,
        "minimum_text": minimum_text,
        "have": have,
        "have_text": have_text,
        "missing": _short(rule, have) > 0,
        "on_list": _rule_item(manager, rule, open_index) is not None,
        "armed": bool(rule.get("armed")),
        "product_id": rule.get("product_id"),
    }


def rules_view(manager: EssensplanerManager) -> list[dict[str, Any]]:
    """The rules for the panel: what is missing first, then by name."""
    rules = _rules(manager)
    if not rules:
        return []
    index = _stock_index(manager)
    open_index = _open_index(manager)
    views = [rule_view(manager, r, index, open_index) for r in rules]
    views.sort(key=lambda r: (not r["missing"], fold(r["name"])))
    return views


def _product_of(manager: EssensplanerManager, product_id: Any) -> dict[str, Any] | None:
    store = getattr(manager, "products", None)
    if not product_id or store is None:
        return None
    return store.get(str(product_id))


def _shop(
    manager: EssensplanerManager,
    rule: dict[str, Any],
    quiet: bool = True,
    index: StockIndex | None = None,
) -> dict[str, Any] | None:
    """Put a rule's thing on the shopping list: what is missing up to the minimum (at least
    one pack) – "2 × 400 g Spätzle" (count × the pack, shopping_set_count()), "800 g Mehl",
    "6 Eier", or its product. The item says "🏠 Mindestbestand" and knows its rule
    ("stock_rule"). quiet: errors are logged (None), else raised."""
    pack = rule.get("pack")
    unit = rule.get("unit") or ""
    name = rule["name"]
    missing = _short(rule, rule_have(manager, rule, index))
    product = _product_of(manager, rule.get("product_id"))
    count = 1
    if pack:
        count = max(1, math.ceil(missing / pack - 1e-6)) if missing > _EPS else 1
        if product is not None:
            summary = name
        elif unit in _WEIGHTS:
            summary = f"{pack_text(pack, unit)} {name}"  # "2 × 400 g Spätzle"
        else:
            summary = f"{format_amount(_nice(count * pack, unit), unit)} {name}"
            count = 1
    elif unit == "":
        count = max(1, math.ceil(missing - 1e-6)) if missing > _EPS else 1
        summary = name
    else:
        amount = missing if missing > _EPS else float(rule["minimum"])
        if unit in _WHOLE_UNITS or unit in _WEIGHTS:
            amount = float(math.ceil(amount - 1e-6))  # never "0 g Mehl"
        summary = f"{format_amount(_nice(amount, unit), unit)} {name}"
        if product is not None:
            from .products import product_pack

            summary = name
            size = product_pack(product)
            if size:
                size_amount, size_unit = to_pricing_base(float(size[0]), str(size[1]))
                if size_amount and size_unit == unit:
                    count = max(1, math.ceil(amount / size_amount - 1e-6))
    merged = getattr(manager, "last_add_merged", False)
    try:
        item = manager.shopping_add(
            summary,
            description=RULE_DESCRIPTION,
            product_id=product["id"] if product is not None else None,
        )
        item["stock_rule"] = rule["id"]
        if count > 1:
            item = manager.shopping_set_count(item["uid"], min(count, 99))
    except HomeAssistantError:
        if not quiet:
            raise
        _LOGGER.debug("Minimum stock of %s not put on the shopping list", name)
        return None
    finally:
        manager.last_add_merged = merged
    return item


def check_rules(manager: EssensplanerManager) -> bool:
    """After a change of the stock or the list: a rule whose stock reached the minimum is
    armed; an armed rule below it puts its thing on the shopping list – once (it is armed
    again only when the stock was refilled, so a deleted item does not come back) and not
    while an open item buys it. Never runs inside itself (shopping_add() reports its own
    change). Returns whether a rule changed."""
    rules = _rules(manager)
    if not rules or getattr(manager, "_stock_rules_busy", False):
        return False
    manager._stock_rules_busy = True
    changed = False
    try:
        index = _stock_index(manager)  # shopping_add() does not change the stock
        open_index: OpenIndex | None = None
        for rule in list(rules):
            if not _short(rule, rule_have(manager, rule, index)):
                if not rule.get("armed"):
                    rule["armed"] = changed = True
                continue
            if not rule.get("armed"):
                continue
            if open_index is None:
                open_index = _open_index(manager)
            if _rule_item(manager, rule, open_index) is not None:
                continue
            if _shop(manager, rule, index=index) is not None:
                rule["armed"] = False
                changed = True
                open_index = None  # a new item is open now
    finally:
        manager._stock_rules_busy = False
    return changed


def _require_rule(manager: EssensplanerManager, rule_id: Any) -> dict[str, Any]:
    rule = _rule_by_id(manager, rule_id)
    if rule is None:
        raise _error("inventory_rule_not_found")
    return rule


def _rule_for(
    manager: EssensplanerManager, name: str, key: str | None, unit: str
) -> dict[str, Any] | None:
    """The rule of a thing (its name or key, its unit)."""
    probe = {"name": name, "key": key, "unit": unit}
    return next((r for r in _rules(manager) if _rule_matches(r, probe)), None)


def _set_rule(
    manager: EssensplanerManager,
    rule: dict[str, Any] | None,
    name: str,
    key: str,
    unit: str,
    pack: float | None,
    product_id: str | None,
    minimum: float,
) -> dict[str, Any]:
    """Create or change a rule (a new one is armed: below the minimum it goes on the list)."""
    if rule is None:
        if len(_rules(manager)) >= MAX_RULES:
            raise _error("inventory_rules_full", count=MAX_RULES)
        rule = {
            "id": uuid.uuid4().hex,
            "armed": True,
            "added": dt_util.utcnow().isoformat(),
        }
        if not isinstance(getattr(manager, "stock_rules", None), list):
            manager.stock_rules = []
        manager.stock_rules.append(rule)
    rule.update(
        {
            "name": name[:NAME_MAX],
            "key": key or ingredient_key(name),
            "unit": unit,
            "pack": _pack_value(pack),
            "minimum": round(min(minimum, MAX_AMOUNT), 3),
            "product_id": product_id or None,
        }
    )
    return rule


def _drop_rule(manager: EssensplanerManager, rule: dict[str, Any]) -> None:
    manager.stock_rules = [r for r in _rules(manager) if r is not rule]


def rule_set(manager: EssensplanerManager, ident: Any, minimum: Any) -> dict[str, Any] | None:
    """Set the minimum of a rule (its id) – or of the group of a stock row (its id: the
    group's rule is created or changed). 0 removes the rule. Returns the rule's view (None
    when removed). Errors inventory_rule_not_found, inventory_amount_invalid."""
    value = _number(minimum)
    if value is None or value < 0:
        raise _error("inventory_amount_invalid")
    rule = _rule_by_id(manager, ident)
    row = None
    if rule is None:
        row = next((i for i in manager.inventory if i["id"] == str(ident or "")), None)
        if row is None:
            raise _error("inventory_rule_not_found")
        rule = _rule_for(manager, row["name"], row["key"], row["unit"])
    if value <= _EPS:
        if rule is not None:
            _drop_rule(manager, rule)
            manager._changed("inventory")
        return None
    if row is not None:
        rows = group_rows(manager, row)
        rule = _set_rule(
            manager,
            rule,
            row["name"],
            row["key"],
            row["unit"],
            _group_pack(rows),
            next((r["product_id"] for r in rows if r.get("product_id")), None),
            value,
        )
    else:
        assert rule is not None
        rule["minimum"] = round(min(value, MAX_AMOUNT), 3)
    manager._changed("inventory")
    return rule_view(manager, rule)


def rule_remove(manager: EssensplanerManager, rule_id: Any) -> dict[str, Any]:
    """Remove a rule (error inventory_rule_not_found)."""
    rule = _require_rule(manager, rule_id)
    _drop_rule(manager, rule)
    manager._changed("inventory")
    return rule


def rule_shop(manager: EssensplanerManager, rule_id: Any) -> dict[str, Any]:
    """Put a rule's thing on the shopping list now (also when the stock is not below the
    minimum); an open item that buys it already is the answer. Errors
    inventory_rule_not_found and those of shopping_add()."""
    rule = _require_rule(manager, rule_id)
    item = _rule_item(manager, rule)
    if item is not None:
        return item
    busy = getattr(manager, "_stock_rules_busy", False)
    manager._stock_rules_busy = True  # no second item from check_rules() meanwhile
    try:
        item = _shop(manager, rule, quiet=False)
    finally:
        manager._stock_rules_busy = busy
    assert item is not None
    rule["armed"] = False
    return item


# ----------------------------------------------------------------------
# Editing a group (1.8.0): the panel's dialog, − / + of one pack, "leer"
# ----------------------------------------------------------------------

_UNSET: Any = object()


def _lot_amount(lot: dict[str, Any], pack: float | None, factor: float) -> float:
    """The amount of a lot in the base unit: count × pack + extra (the opened pack) with a
    pack, else its amount (or its count) in the unit."""
    count = _number(lot.get("count"))
    extra = _number(lot.get("extra"))
    amount = _number(lot.get("amount"))
    if pack and count is not None:
        return max(count, 0.0) * pack + max(extra or 0.0, 0.0) * factor
    if amount is not None:
        return amount * factor
    if count is not None:
        return count * factor
    if pack and extra:
        return extra * factor
    return 0.0


def save_group(
    manager: EssensplanerManager,
    ids: list[str] | None,
    name: Any,
    unit: Any = None,
    pack: Any = None,
    location: Any = None,
    note: Any = None,
    product_id: Any = None,
    lots: list[dict[str, Any]] | None = None,
    minimum: Any = _UNSET,
) -> dict[str, Any]:
    """Save the panel's dialog of a group: the rows ids (none: a new thing) become one row
    per lot (lots of the same date and pack add up). A lot with "id" (one of ids) goes on
    in that row: it keeps its id, when it was added and its note (a purchase that is put
    away stays where unbought() finds it); lots without one are new rows. An older client
    without lot ids: the old rows go to the lots of their date, the rest in order. An
    unchanged lot of a row with another pack keeps that pack. pack and the lots are in unit
    (converted to the base unit); location None: guessed for a new thing, kept for an old
    one; note / product_id None: kept ("" clears). A row that is now like another row of
    the stock adds up with it. Lots of nothing are dropped – none left: the rows go (a
    rule stays). minimum (absent: unchanged, the rule follows the thing when only this
    group counts for it; None / 0: no rule; > 0: packs with a pack, else in unit; a rule
    that counts other groups too only gets the new minimum). {group (groups_view() entry
    | None), removed}. Errors as add() / update(), inventory_rules_full."""
    old: list[dict[str, Any]] = []
    for row_id in ids or []:
        row = next((i for i in manager.inventory if i["id"] == str(row_id)), None)
        if row is None:
            raise _error("inventory_item_not_found", name=str(row_id))
        if not any(r is row for r in old):
            old.append(row)
    text = str(name or "").strip()[:NAME_MAX]
    if not text:
        raise _error("inventory_name_required")
    first = old[0] if old else None
    unit_text = str(unit) if unit is not None else (first["unit"] if first else "")
    factor, base = to_base(1.0, normalize_unit(unit_text))
    factor = float(factor or 1.0)
    size, _size_unit = _base_pack(pack, unit_text)
    product = None
    if product_id:
        from .products import require_product

        product = require_product(manager, str(product_id))
    product_ref: str | None
    if product is not None:
        product_ref = product["id"]
    elif product_id is None and first is not None:
        product_ref = next((r["product_id"] for r in old if r.get("product_id")), None)
    else:
        product_ref = None
    renamed = first is None or fold(first["name"]) != fold(text)
    if not renamed and first is not None:
        key = first["key"]
    elif product is not None:
        keys = [str(k) for k in product.get("keys") or [] if k]
        own = ingredient_key(text)
        key = own if own in keys or not keys else keys[0]
    else:
        key = ingredient_key(text)
    dish = first.get("dish") if first is not None else None  # cooked portions (1.9.0)
    if dish:
        minimum = _UNSET  # nobody buys them
    if first is not None and (dish or (not renamed and first["unit"] == base)):
        category = first.get("category") or _category(text, base)
    else:
        category = _category(text, base)
    if location not in (None, ""):
        place = location_of(location)
        if place is None:
            raise _error("inventory_location_invalid", location=str(location))
    elif first is not None:
        place = first["location"]
    else:
        place = guess_location(text, category)
    old_pack = _group_pack(sorted(old, key=_use_first)) if old else None
    by_id = {r["id"]: r for r in old}
    with_ids = any(str(lot.get("id") or "") in by_id for lot in lots or [])
    claimed: set[str] = set()
    # (date, pack) -> the amount of its lots and the old rows they go on in
    buckets: dict[tuple[str | None, float | None], dict[str, Any]] = {}
    for lot in lots or []:
        until = None
        if lot.get("best_before") not in (None, ""):
            until = _day(lot["best_before"])
            if until is None:
                raise _error("inventory_date_invalid", date=str(lot["best_before"]))
        value = _lot_amount(lot, size, factor)
        if value <= _EPS:
            continue
        own = by_id.get(str(lot.get("id") or ""))
        if own is not None and own["id"] in claimed:
            own = None  # the same id twice: the second lot is new
        lot_pack = size
        if (
            own is not None
            and own.get("pack")
            and not _same_pack(own["pack"], old_pack)
            and own["unit"] == base
            and abs(float(own["amount"]) - value) < 0.001
        ):
            lot_pack = float(own["pack"])  # an unchanged row of another pack keeps it
        bucket = buckets.setdefault((until, lot_pack), {"value": 0.0, "rows": []})
        bucket["value"] += value
        if own is not None:
            claimed.add(own["id"])
            bucket["rows"].append(own)
    if not with_ids:
        # an older client without lot ids: the old rows of a lot's date, the rest in order
        for (until, _lot_pack), bucket in buckets.items():
            own = next(
                (r for r in old if r["id"] not in claimed and r.get("best_before") == until),
                None,
            )
            if own is not None:
                claimed.add(own["id"])
                bucket["rows"].append(own)
        free = [r for r in old if r["id"] not in claimed]
        for bucket in buckets.values():
            if not bucket["rows"] and free:
                bucket["rows"].append(free.pop(0))
    wanted = minimum is not _UNSET and _number(minimum) is not None and _number(minimum) > _EPS
    if not buckets and not old and not wanted:
        raise _error("inventory_amount_invalid")
    if len(manager.inventory) - len(old) + len(buckets) > MAX_ITEMS:
        raise _error("inventory_full", count=MAX_ITEMS)
    # the minimum stock: decided before anything changes (a full rule list changes nothing)
    gone = {id(r) for r in old}

    def others(rule: dict[str, Any]) -> bool:
        """Does a rule count rows of other groups too?"""
        return any(id(i) not in gone and _rule_matches(rule, i) for i in manager.inventory)

    old_rule = _rule_for(manager, first["name"], first["key"], first["unit"]) if first else None
    shared = old_rule is not None and others(old_rule)
    rule = None
    rule_shared = False
    if minimum is not _UNSET:
        if shared and first is not None and (renamed or base != first["unit"]):
            rule = _rule_for(manager, text, key, base)  # the old rule stays with the others
        else:
            rule = old_rule or _rule_for(manager, text, key, base)
        if wanted and rule is None and len(_rules(manager)) >= MAX_RULES:
            raise _error("inventory_rules_full", count=MAX_RULES)
        rule_shared = rule is not None and others(rule)
    now = dt_util.utcnow().isoformat()
    rows: list[dict[str, Any]] = []
    moved: dict[str, str] = {}  # old row id -> the row its lot is in now
    for (until, lot_pack), bucket in buckets.items():
        reuse = bucket["rows"][0] if bucket["rows"] else None
        moved.update((other["id"], bucket["rows"][0]["id"]) for other in bucket["rows"][1:])
        if note is not None:
            row_note = str(note)[:NOTE_MAX]
        elif reuse is not None:
            row_note = reuse.get("note") or ""
        elif first is not None:
            row_note = first.get("note") or ""
        else:
            row_note = ""
        rows.append(
            {
                "id": reuse["id"] if reuse is not None else uuid.uuid4().hex,
                "name": text,
                "key": key,
                "category": category,
                "amount": _amount(bucket["value"]),
                "unit": base,
                "product_id": product_ref,
                "location": place,
                "best_before": until,
                "added": (reuse.get("added") or now) if reuse is not None else now,
                "updated": now,
                "note": row_note,
                "pack": lot_pack,
                **({"checked": reuse["checked"]} if reuse and reuse.get("checked") else {}),
                **({"dish": (reuse or {}).get("dish") or dish} if dish else {}),
            }
        )
        if dish and reuse and place != reuse["location"] and until == reuse.get("best_before"):
            _redate(manager, rows[-1])
    position = next(
        (n for n, i in enumerate(manager.inventory) if id(i) in gone), len(manager.inventory)
    )
    kept = [i for i in manager.inventory if id(i) not in gone]
    placed: list[dict[str, Any]] = []
    for row in rows:
        target = next((i for i in kept if _same_row(i, row)), None)
        if target is None:
            placed.append(row)
            continue
        target["amount"] = _amount(target["amount"] + row["amount"])  # the same thing there
        target["updated"] = now
        if row["pack"] is not None and not target.get("pack"):
            target["pack"] = row["pack"]
        moved[row["id"]] = target["id"]
    manager.inventory = kept[:position] + placed + kept[position:]
    # a purchase that is put away stays where unbought() finds it
    for source in list(moved):
        target_id = moved[source]
        while target_id in moved:
            target_id = moved[target_id]
        moved[source] = target_id
    for item in manager.shopping:
        stocked = item.get("stocked")
        if isinstance(stocked, dict) and stocked.get("id") in moved:
            stocked["id"] = moved[stocked["id"]]
    # the minimum stock of the thing
    if minimum is not _UNSET:
        value = _number(minimum)
        if value is None or value <= _EPS:
            if rule is not None:
                _drop_rule(manager, rule)
        elif rule is not None and rule_shared:
            # the rule counts other groups too: only the minimum, in its own pack
            needed = value * size if size else value * factor
            rule["minimum"] = round(min(needed / float(rule.get("pack") or 1.0), MAX_AMOUNT), 3)
        else:
            _set_rule(
                manager,
                rule,
                text,
                key,
                base,
                size,
                product_ref,
                value if size else value * factor,
            )
    elif old_rule is not None and not shared:
        # the rule follows its thing (renamed, another pack): as many packs as before, or
        # the same amount when it gets or loses its pack; another kind of unit (ml ->
        # Stück): the number that was shown
        if old_rule["unit"] != base:
            count: float | None = float(old_rule["minimum"])
        elif renamed or not _same_pack(old_rule.get("pack"), size):
            if old_rule.get("pack") and size:
                count = float(old_rule["minimum"])
            else:
                count = _needed(old_rule) / size if size else _needed(old_rule)
        else:
            count = None
        if count is not None:
            _set_rule(
                manager,
                old_rule,
                text,
                key,
                base,
                size,
                product_ref or old_rule.get("product_id"),
                count,
            )
    manager._changed("inventory")
    wanted_key = f"{fold(text)}|{base}|{place}"
    group = next((g for g in groups_view(manager) if g["key"] == wanted_key), None)
    return {"group": group, "removed": bool(old) and not buckets}


def take(manager: EssensplanerManager, item_id: Any, delta: int = -1) -> dict[str, Any]:
    """− / + of a group (the group of row item_id): − takes |delta| steps (a pack, else
    step_of() of its first row) out, the row to use first first (an emptied row goes;
    only an opened pack left: it goes); + puts them into its last row (no date / the
    latest). {group | None, removed, taken_text ("1 × 400 g")}. Error
    inventory_item_not_found."""
    item = next((i for i in manager.inventory if i["id"] == str(item_id or "")), None)
    if item is None:
        raise _error("inventory_item_not_found", name=str(item_id or ""))
    rows = group_rows(manager, item)
    unit = item.get("unit") or ""
    steps = int(delta or 0)
    if steps == 0:
        raise _error("inventory_amount_invalid")
    # one pack of the row it takes from / puts into (a pack of its own size counts as one)
    pack = _row_pack(rows[0] if steps < 0 else rows[-1], _group_pack(rows))
    step = pack or step_of(rows[0])
    now = dt_util.utcnow().isoformat()
    full = abs(steps) * step
    if steps < 0:
        left = full
        for row in rows:
            if left <= _EPS:
                break
            part = min(float(row["amount"]), left)
            row["amount"] = _amount(float(row["amount"]) - part)
            row["updated"] = now
            left -= part
        changed = full - max(left, 0.0)
        empty = {id(r) for r in rows if r["amount"] <= _EPS}
        if empty:
            manager.inventory = [i for i in manager.inventory if id(i) not in empty]
    else:
        last = rows[-1]
        before = float(last["amount"])
        last["amount"] = _amount(before + full)
        last["updated"] = now
        changed = last["amount"] - before
    manager._changed("inventory")
    key = group_key(item)
    group = next((g for g in groups_view(manager) if g["key"] == key), None)
    if pack and abs(changed - full) < 0.001:
        text = f"{abs(steps)} × {pack_text(pack, unit)}"
    else:
        text = format_amount(_nice(changed, unit), unit)
    return {"group": group, "removed": group is None, "taken_text": text}


def remove_many(manager: EssensplanerManager, ids: list[str]) -> list[dict[str, Any]]:
    """Take several rows out of the stock (a whole group, "leer"); error
    inventory_item_not_found when none of them is there."""
    wanted = {str(i) for i in ids}
    gone = [i for i in manager.inventory if i["id"] in wanted]
    if not gone:
        raise _error("inventory_item_not_found", name=next(iter(ids), ""))
    manager.inventory = [i for i in manager.inventory if i["id"] not in wanted]
    manager._changed("inventory")
    return gone


# ----------------------------------------------------------------------
# Websocket (the panel's "🏠 Vorrat" view; every signed-in user, like the shopping list)
# ----------------------------------------------------------------------
# "id" of a message is the websocket's own message number: rows are item_id, rules rule_id


def _ws_manager(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> Any:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "not_loaded", "Essensplaner ist nicht eingerichtet")
        return None
    return entries[0].runtime_data


def _ws_error(
    connection: websocket_api.ActiveConnection, msg: dict[str, Any], err: HomeAssistantError
) -> None:
    from .manager import error_message

    code = getattr(err, "translation_key", None) or "inventory_failed"
    connection.send_error(msg["id"], code, error_message(err))


_WS_AMOUNT = vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_AMOUNT)))
_WS_TEXT = vol.Any(None, str)
# a pack: "" / 0 / None is none (1.8.0)
_WS_PACK = vol.Any(None, "", vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_AMOUNT)))
_WS_LOT = vol.Schema(
    {
        vol.Optional("id"): _WS_TEXT,  # the row of the lot (its identity, 1.8.0)
        vol.Optional("count"): _WS_AMOUNT,
        vol.Optional("extra"): _WS_AMOUNT,
        vol.Optional("amount"): _WS_AMOUNT,
        vol.Optional("best_before"): _WS_TEXT,
    },
    extra=vol.REMOVE_EXTRA,
)
_WS_REVIEW_ROW = vol.Schema(
    {
        vol.Required("uid"): str,
        vol.Optional("take", default=True): bool,
        vol.Optional("name"): _WS_TEXT,
        vol.Optional("count"): _WS_AMOUNT,
        vol.Optional("pack"): _WS_PACK,
        vol.Optional("unit"): _WS_TEXT,
        vol.Optional("amount"): _WS_AMOUNT,
        vol.Optional("location"): _WS_TEXT,
        vol.Optional("best_before"): _WS_TEXT,
    },
    extra=vol.REMOVE_EXTRA,
)
MAX_LOTS = 60
MAX_REVIEW = 200


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/inventory"})
@callback
def ws_inventory(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The stock: view()."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    connection.send_result(msg["id"], view(manager))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_add",
        vol.Optional("name"): _WS_TEXT,
        vol.Optional("amount"): _WS_AMOUNT,
        vol.Optional("unit"): _WS_TEXT,
        vol.Optional("pack"): _WS_PACK,
        vol.Optional("count"): _WS_AMOUNT,
        vol.Optional("product_id"): _WS_TEXT,
        vol.Optional("location"): _WS_TEXT,
        vol.Optional("best_before"): _WS_TEXT,
        vol.Optional("note"): _WS_TEXT,
    }
)
@callback
def ws_inventory_add(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Put something into the stock (add()): {item (item_view), inventory (view)}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        item = add(
            manager,
            msg.get("name"),
            amount=msg.get("amount"),
            unit=msg.get("unit"),
            product_id=msg.get("product_id"),
            location=msg.get("location"),
            best_before=msg.get("best_before"),
            note=msg.get("note"),
            pack=msg.get("pack"),
            count=msg.get("count"),
        )
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(
        msg["id"], {"item": item_view(manager, item), "inventory": view(manager)}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_update",
        vol.Required("item_id"): str,
        vol.Optional("name"): _WS_TEXT,
        vol.Optional("amount"): _WS_AMOUNT,
        vol.Optional("unit"): _WS_TEXT,
        vol.Optional("pack"): _WS_PACK,
        vol.Optional("location"): _WS_TEXT,
        vol.Optional("best_before"): _WS_TEXT,
        vol.Optional("note"): _WS_TEXT,
    }
)
@callback
def ws_inventory_update(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Change a stock item (update(); an amount of 0 removes it): {item, removed,
    inventory}. The item is item_id (1.8.0: "id" is the number of the websocket message)."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    changes = {key: value for key, value in msg.items() if key not in ("id", "type", "item_id")}
    try:
        item = update(manager, msg["item_id"], changes)
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(
        msg["id"],
        {
            "item": item_view(manager, item),
            "removed": bool(item.get("removed")),
            "inventory": view(manager),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_remove",
        vol.Optional("item_id"): str,
        vol.Optional("ids"): vol.All([str], vol.Length(max=MAX_ITEMS)),
    }
)
@callback
def ws_inventory_remove(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Take an item (item_id) or a whole group (ids, 1.8.0) out of the stock: {removed
    (the item's id, of ids the first one removed), ids (all removed), inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        if msg.get("ids"):
            gone = remove_many(manager, msg["ids"])
        elif msg.get("item_id"):
            gone = [remove(manager, msg["item_id"])]
        else:
            raise _error("inventory_item_not_found", name="")
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(
        msg["id"],
        {
            "removed": gone[0]["id"],
            "ids": [i["id"] for i in gone],
            "inventory": view(manager),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_save_group",
        vol.Optional("ids", default=list): vol.All([str], vol.Length(max=MAX_ITEMS)),
        vol.Required("name"): str,
        vol.Optional("unit"): _WS_TEXT,
        vol.Optional("pack"): _WS_PACK,
        vol.Optional("location"): _WS_TEXT,
        vol.Optional("note"): _WS_TEXT,
        vol.Optional("product_id"): _WS_TEXT,
        vol.Optional("lots", default=list): vol.All([_WS_LOT], vol.Length(max=MAX_LOTS)),
        vol.Optional("minimum"): _WS_AMOUNT,
    }
)
@callback
def ws_inventory_save_group(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The panel's stock dialog (save_group()): {group, removed, inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        result = save_group(
            manager,
            msg.get("ids") or [],
            msg["name"],
            unit=msg.get("unit"),
            pack=msg.get("pack"),
            location=msg.get("location"),
            note=msg.get("note"),
            product_id=msg.get("product_id"),
            lots=msg.get("lots") or [],
            minimum=msg.get("minimum", _UNSET),
        )
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {**result, "inventory": view(manager)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_take",
        vol.Required("item_id"): str,
        vol.Optional("delta", default=-1): vol.All(
            vol.Coerce(int), vol.Range(min=-10, max=10), vol.NotIn([0])
        ),
    }
)
@callback
def ws_inventory_take(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """− / + of a group (the group of the row item_id), one pack a tap (take()): {group,
    removed, taken_text, inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        result = take(manager, msg["item_id"], msg["delta"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {**result, "inventory": view(manager)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_rule_set",
        vol.Optional("rule_id"): str,
        vol.Optional("item_id"): str,
        vol.Required("minimum"): vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_AMOUNT)),
    }
)
@callback
def ws_inventory_rule_set(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The minimum of a rule (rule_id, or item_id: a stock row, its group's rule); 0
    removes it (rule_set()): {rule (rule_view() | None), inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        rule = rule_set(manager, msg.get("rule_id") or msg.get("item_id"), msg["minimum"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"rule": rule, "inventory": view(manager)})


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/inventory_rule_remove", vol.Required("rule_id"): str}
)
@callback
def ws_inventory_rule_remove(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Remove a minimum stock rule (rule_id): {removed: its id, inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        rule = rule_remove(manager, msg["rule_id"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"removed": rule["id"], "inventory": view(manager)})


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/inventory_rule_shop", vol.Required("rule_id"): str}
)
@callback
def ws_inventory_rule_shop(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Put a rule's thing (rule_id) on the shopping list now (rule_shop()): {item (the
    shopping item with its quantity), inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        item = rule_shop(manager, msg["rule_id"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(
        msg["id"], {"item": manager.shopping_view(item), "inventory": view(manager)}
    )


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/shopping_stock_review"})
@callback
def ws_shopping_stock_review(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The ticked-off shopping for "🏠 In den Vorrat einräumen": {rows (shopping_review()),
    ask (it waits for this review, shopping_ask_active()), auto (option "Abgehakte
    Einkäufe in den Vorrat legen"), pending}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    connection.send_result(
        msg["id"],
        {
            "rows": shopping_review(manager),
            "ask": shopping_ask_active(manager),
            "auto": stock_from_shopping(manager),
            "pending": shopping_pending(manager),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/shopping_stock_apply",
        vol.Required("rows"): vol.All([_WS_REVIEW_ROW], vol.Length(max=MAX_REVIEW)),
    }
)
@callback
def ws_shopping_stock_apply(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Put the chosen ticked-off shopping into the stock (shopping_apply()): {stocked,
    skipped, failed, inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    result = shopping_apply(manager, msg["rows"])
    connection.send_result(msg["id"], {**result, "inventory": view(manager)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_consume",
        vol.Required("ingredient"): str,
        vol.Optional("amount"): _WS_AMOUNT,
        vol.Optional("unit"): _WS_TEXT,
    }
)
@callback
def ws_inventory_consume(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Take an ingredient out of the stock (consume()): its result plus inventory."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        result = consume(manager, msg["ingredient"], msg.get("amount"), msg.get("unit"))
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {**result, "inventory": view(manager)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_still_good",
        vol.Required("ids"): vol.All([str], vol.Length(min=1, max=100)),
    }
)
@callback
def ws_inventory_still_good(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """ "👍 Noch gut" (1.9.0): somebody looked at these rows, they count again: {inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        still_good(manager, msg["ids"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"inventory": view(manager)})


@callback
def async_setup_inventory_websocket(hass: HomeAssistant) -> None:
    """Register the websocket commands of the stock."""
    for command in (
        ws_inventory,
        ws_inventory_add,
        ws_inventory_update,
        ws_inventory_remove,
        ws_inventory_consume,
        ws_inventory_save_group,
        ws_inventory_take,
        ws_inventory_still_good,
        ws_inventory_rule_set,
        ws_inventory_rule_remove,
        ws_inventory_rule_shop,
        ws_shopping_stock_review,
        ws_shopping_stock_apply,
    ):
        websocket_api.async_register_command(hass, command)
