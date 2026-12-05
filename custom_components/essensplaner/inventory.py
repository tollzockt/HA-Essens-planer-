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
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import math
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
    DEFAULT_STOCK_FROM_COOKING,
    DEFAULT_STOCK_FROM_SHOPPING,
    DOMAIN,
)
from .ingredients import (
    _WHOLE_UNITS,
    aggregate,
    fold,
    format_amount,
    guess_category,
    ingredient_key,
    is_nonfood_category,
    is_pantry_item,
    normalize_spoken_quantity,
    normalize_unit,
    parse_ingredient,
    pluralize,
    singularize,
    to_base,
)
from .packs import FRESH, pack_of, shelf
from .pricing import _PACKAGE_UNITS, COUNT_UNITS, convert, piece_weight_known, to_pricing_base
from .quantity import item_count, item_pack, multiplies

if TYPE_CHECKING:
    from .manager import EssensplanerManager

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
NAME_MAX = 120
NOTE_MAX = 200
MAX_AMOUNT = 100000.0
# best before within these days: "bald" (the chip turns orange) / "muss weg" (red)
SOON_DAYS = 7
URGENT_DAYS = 3
# a fresh thing (packs.shelf) lying this long without a date counts as "soon" / "urgent"
FRESH_SOON = 3
FRESH_URGENT = 6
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


def guess_location(name: str, category: str | None = None) -> str:
    """Where a thing is usually kept: fresh things in the fridge, frozen ones in the freezer."""
    category = category or guess_category(name)
    if category == "Tiefkühl":
        return LOCATION_FREEZER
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
        }
        result.append(item)
    return result[:MAX_ITEMS]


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
    """The stock items a name means ("Reis": every rice), the one to use first first."""
    name = parse_text(name)[0] or name
    key = ingredient_key(name)
    folded = fold(name)
    exact = [i for i in manager.inventory if i["key"] == key or fold(i["name"]) == folded]
    found = exact or [i for i in manager.inventory if same_thing(i["key"], key)]
    if not found and len(folded) >= 3:
        found = [i for i in manager.inventory if folded in fold(i["name"])]
    return sorted(found, key=_use_first)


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
) -> dict[str, Any]:
    """Put something into the stock. name may carry the amount ("2 Dosen Tomaten", "1 kg
    Reis"; parse False: it is the name as it is); product_id: a product of the product database (its name and – without an
    amount – one pack of it). The same thing at the same place in the same unit and with
    the same date adds up. Errors: inventory_name_required, inventory_amount_invalid,
    inventory_location_invalid, inventory_date_invalid, product_not_found."""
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
    if amount is not None and str(amount).strip() != "":
        value, base = _unit(amount, unit if unit is not None else parsed_unit)
    elif parsed_amount:
        value, base = _amount(parsed_amount), parsed_unit
    elif product is not None and (pack := product_pack(product)):
        pack_amount, pack_unit = to_pricing_base(float(pack[0]), str(pack[1]))
        value, base = _amount(pack_amount), "" if pack_unit == "Stück" else pack_unit
    else:
        value, base = 1.0, ""
    if value <= 0:
        raise _error("inventory_amount_invalid")
    if product is not None and not key:
        keys = [str(k) for k in product.get("keys") or [] if k]
        own = ingredient_key(text)
        key = own if own in keys or not keys else keys[0]
    key = key or ingredient_key(text)
    category = category or _category(text, base)
    place = guess_location(text, category)
    if location not in (None, ""):
        found = location_of(location)
        if found is None:
            raise _error("inventory_location_invalid", location=str(location))
        place = found
    until = None
    if best_before not in (None, ""):
        until = _day(best_before)
        if until is None:
            raise _error("inventory_date_invalid", date=str(best_before))
    now = dt_util.utcnow().isoformat()
    for item in manager.inventory:
        if (
            item["key"] == key
            and fold(item["name"]) == fold(text)
            and item["unit"] == base
            and item["location"] == place
            and item.get("best_before") == until
            and (item.get("product_id") or None) == ((product or {}).get("id") or None)
        ):
            item["amount"] = _amount(item["amount"] + value)
            item["updated"] = now
            if note:
                item["note"] = str(note)[:NOTE_MAX]
            break
    else:
        if len(manager.inventory) >= MAX_ITEMS:
            raise _error("inventory_full", count=MAX_ITEMS)
        item = {
            "id": uuid.uuid4().hex,
            "name": text,
            "key": key,
            "category": category,
            "amount": value,
            "unit": base,
            "product_id": product["id"] if product is not None else None,
            "location": place,
            "best_before": until,
            "added": now,
            "updated": now,
            "note": str(note or "")[:NOTE_MAX],
        }
        manager.inventory.append(item)
    if notify:
        manager._changed("inventory")
    return item


def update(manager: EssensplanerManager, item_id: Any, changes: dict[str, Any]) -> dict[str, Any]:
    """Change a stock item: name, amount (+ unit), location, best_before ("" clears it),
    note. An amount of 0 removes it. Returns the item (with "removed": True when gone)."""
    item = require(manager, item_id)
    if "name" in changes and changes["name"] is not None:
        name = str(changes["name"]).strip()[:NAME_MAX]
        if not name:
            raise _error("inventory_name_required")
        if fold(name) != fold(item["name"]):
            item["key"] = ingredient_key(name)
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
    if "location" in changes and changes["location"] is not None:
        found = location_of(changes["location"])
        if found is None:
            raise _error("inventory_location_invalid", location=str(changes["location"]))
        item["location"] = found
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
    found = [p for p in pools(manager) if _fits(p.item, key, {base})]
    if not found:
        raise _error("inventory_item_not_found", name=name)
    left, used = _take(found, key, guess_category(name), {base: value})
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


def urgency(item: dict[str, Any], day: date) -> tuple[int, int | None]:
    """How soon a stock item has to go on a day: (0 fine | 1 soon | 2 has to go, days until
    its best-before date | None without one). A fresh thing without a date counts by how
    long it has been lying."""
    until = item.get("best_before")
    if until:
        try:
            left = (date.fromisoformat(until) - day).days
        except ValueError:
            left = None
        if left is not None:
            return (2 if left <= URGENT_DAYS else 1 if left <= SOON_DAYS else 0), left
    if item.get("location") == LOCATION_FREEZER:
        return 0, None
    if shelf(item["name"], item.get("category")).kind != FRESH:
        return 0, None
    try:
        age = (day - dt_util.as_local(dt_util.parse_datetime(item["added"])).date()).days  # type: ignore[arg-type]
    except (TypeError, ValueError, AttributeError):
        return 0, None
    return (2 if age >= FRESH_URGENT else 1 if age >= FRESH_SOON else 0), None


def item_view(
    manager: EssensplanerManager, item: dict[str, Any], day: date | None = None
) -> dict[str, Any]:
    """A stock item for the panel and the assistant: its fields plus text ("2 Dosen
    Tomaten"), amount_text, location_label, days_left, state ("ok" | "soon" | "urgent" |
    "expired"), step (what − / + change) and its product's title and picture."""
    day = day or manager.today()
    level, left = urgency(item, day)
    state = "expired" if left is not None and left < 0 else ("ok", "soon", "urgent")[level]
    view = {
        **item,
        "text": item_text(item),
        "amount_text": amount_text(item),
        "location_label": LOCATION_LABELS[item["location"]],
        "days_left": left,
        "state": state,
        "step": step_of(item),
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
    name), locations [{id, label, emoji, count}], count, soon (items that have to go)}."""
    day = manager.today()
    items = [item_view(manager, i, day) for i in manager.inventory]
    items.sort(
        key=lambda i: (
            LOCATIONS.index(i["location"]),
            i["state"] == "ok",
            i.get("best_before") or "9999",
            fold(i["name"]),
        )
    )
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
    }


def names(manager: EssensplanerManager) -> list[str]:
    """The names in stock for "Was kann ich kochen?": what has to go first, no non-food."""
    day = manager.today()
    found = [i for i in manager.inventory if not is_nonfood_category(i.get("category"))]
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


@lru_cache(maxsize=8192)
def same_thing(a: str, b: str) -> bool:
    """Do two ingredient keys mean the same thing in the stock? The same key, a plain name
    and its variety ("reis" – "basmati reis", never "tomate" – "gehackte tomate"), or the
    same fresh thing ("sahne" – "schlagsahne", packs.shelf)."""
    if a == b:
        return bool(a)
    if not a or not b:
        return False
    words_a, words_b = a.split(), b.split()
    if words_a[-1] == words_b[-1] and (len(words_a) == 1 or len(words_b) == 1):
        return not ((set(words_a[:-1]) | set(words_b[:-1])) & _PROCESSED)
    shelf_a, shelf_b = shelf(a), shelf(b)
    return bool(shelf_a.label) and shelf_a.kind == FRESH and shelf_a.label == shelf_b.label


def _fits(item: dict[str, Any], key: str, units: set[str]) -> bool:
    """Does a stock item serve an ingredient (key, the units it is needed in)? Plain cans
    serve the canned thing ("2 Dosen Tomaten" are "gehackte Tomaten"), not the pieces ("3
    Tomaten"); a can of one kind is not another ("gehackte" – "passierte Tomaten")."""
    own = item["key"]
    if item["unit"] in _CANNED and own and key and own.split()[-1] == key.split()[-1]:
        if own == key:
            return True
        return len(own.split()) == 1 and (not units or not units <= COUNT_UNITS)
    return same_thing(own, key)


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


def _stock_pack(
    manager: EssensplanerManager, item: dict[str, Any], memo: dict[Any, Any]
) -> tuple[float, str] | None:
    """The pack of a stock item counted in packs: its product's, else the usual one."""
    if item.get("product_id"):
        store = getattr(manager, "products", None)
        product = store.get(item["product_id"]) if store is not None else None
        if product is not None:
            from .products import product_pack

            if pack := product_pack(product):
                amount, unit = to_pricing_base(float(pack[0]), str(pack[1]))
                if amount and unit in ("g", "ml", "Stück"):
                    return float(amount), unit
    return pack_of(manager, item["name"], item["key"], item.get("category"), manager.today(), memo)


def _pool(manager: EssensplanerManager, item: dict[str, Any], memo: dict[Any, Any]) -> Pool:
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


def pools(manager: EssensplanerManager, memo: dict[Any, Any] | None = None) -> list[Pool]:
    """The stock to hand out, what has to go first first."""
    memo = memo if memo is not None else {}
    return [_pool(manager, item, memo) for item in sorted(manager.inventory, key=_use_first)]


def _need_in(amount: float, unit: str, pool: Pool, key: str, category: str | None) -> float | None:
    """A needed amount in the unit of a pool (None: not comparable)."""
    unit = "Stück" if unit in COUNT_UNITS else unit
    if unit == pool.unit:
        return amount
    if unit == (pool.item.get("unit") or "") and pool.pack:
        return amount * pool.pack  # "1 Dose" of cans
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
    found: list[Pool], key: str, category: str | None, amounts: dict[str, float]
) -> tuple[dict[str, float], list[tuple[Pool, float]]]:
    """Hand out the stock for what is needed of one ingredient ({base unit: amount}).
    Returns (what is still missing, [(pool, taken of it)]). A stock item whose size is
    unknown ("1 Senf") covers the need with one of it."""
    left = {unit: amount for unit, amount in amounts.items() if amount and amount > 0}
    used: dict[int, tuple[Pool, float]] = {}
    for pool in found:
        if pool.amount <= _EPS or not _fits(pool.item, key, set(amounts)):
            continue
        for unit in list(left):
            amount = left[unit]
            if amount <= _EPS or pool.amount <= _EPS:
                continue
            need = _need_in(amount, unit, pool, key, category)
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
        tiny = max(0.02 * pool.total, 3.0 if pool.unit in ("g", "ml") else 0.05)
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
    return aggregate(entries, manager.pantry)


def reserve(
    manager: EssensplanerManager,
    found: list[Pool],
    start: date,
    days: int,
    skip: tuple[str, str] | None = None,
) -> None:
    """Take what the planned meals of these days still have to cook out of the pools."""
    for offset in range(max(0, days)):
        day = start + timedelta(days=offset)
        iso = day.isoformat()
        for meal, entry in manager.plan.get(iso, {}).items():
            if entry.get("cooked") or skip == (iso, meal):
                continue
            needed, _without, _counted = manager.entry_ingredients(day, meal, entry)
            for need in _needs(manager, needed):
                if need["amounts"]:
                    _take(found, need["key"], need.get("category"), need["amounts"])


# ----------------------------------------------------------------------
# The shopping list
# ----------------------------------------------------------------------


def subtract(
    manager: EssensplanerManager,
    aggregated: list[dict[str, Any]],
    start: date,
    bought: list[dict[str, Any]] | None = None,
    skip: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What a shopping list for the days from start does not have to buy: (the aggregated
    items that are still needed – a partly covered one with the difference and "stock_note"
    ("300 g im Vorrat") –, the items the stock covers [{key, name, summary, category,
    stock ("1 kg Reis"), recipes}]). Every stock item is handed out once; the meals planned
    before the list starts come first. bought: what ticked-off items of this list put
    into the stock ([{id, amount, unit}]) – it was bought for them and is not handed out;
    skip: keys that are bought anyway (the items of occasions)."""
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
    kept: list[dict[str, Any]] = []
    covered: list[dict[str, Any]] = []
    for item in aggregated:
        key = item["key"]
        if skip and key in skip:
            kept.append(item)
            continue
        amounts = item.get("amounts") or {}
        if not amounts:
            # "Petersilie" without an amount: there is some
            pool = next((p for p in found if p.amount > _EPS and _fits(p.item, key, set())), None)
            if pool is None:
                kept.append(item)
            else:
                covered.append(_covered(item, item_text(pool.item)))
            continue
        left, used = _take(found, key, item.get("category"), amounts)
        if not used:
            kept.append(item)
            continue
        if not left:
            texts = [f"{_taken_text(p, taken)} {p.item['name']}" for p, taken in used]
            covered.append(_covered(item, ", ".join(texts)))
            continue
        note = " + ".join(_taken_text(p, taken) for p, taken in used)
        kept.append(_resummarize({**item, "amounts": left, "stock_note": f"{note} im Vorrat"}))
    return kept, covered


def _covered(item: dict[str, Any], stock: str) -> dict[str, Any]:
    return {
        "key": item["key"],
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


def bought(manager: EssensplanerManager, item: dict[str, Any]) -> dict[str, Any] | None:
    """A shopping item was ticked off: what was bought goes into the stock (count × the
    pack of its product, else its amount, else one). The item remembers it ("stocked") so
    that unbought() takes it out again. Non-food is not kept."""
    if not stock_from_shopping(manager) or item.get("stocked"):
        return None
    name = manager._item_name(item)
    category = item.get("category") or guess_category(name)
    if not name or is_nonfood_category(category):
        return None
    pack = item_pack(item)
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    if pack is not None and pack != (1.0, "Stück"):
        amount, unit = item_count(item) * pack[0], "" if pack[1] == "Stück" else pack[1]
    elif amounts:
        unit = next((u for u in amounts if u in ("g", "ml")), next(iter(amounts)))
        amount = float(amounts[unit])
        if unit in _WHOLE_UNITS:
            amount = float(math.ceil(amount - 1e-9))
        if multiplies(item, pack):
            amount *= item_count(item)  # "2 × 500 g Hackfleisch"
    else:
        amount, unit = float(item_count(item)), ""
    if amount <= 0:
        return None
    product = item.get("product") if isinstance(item.get("product"), dict) else {}
    store = getattr(manager, "products", None)
    product_id = product.get("id")
    if not product_id or store is None or store.get(product_id) is None:
        product_id = None  # the product is gone: the name is enough
    try:
        stock = add(
            manager,
            name=name,
            amount=amount,
            unit=unit,
            product_id=product_id,
            key=item.get("key") or None,
            category=category,
            notify=False,
            parse=False,
        )
    except ServiceValidationError:
        return None
    item["stocked"] = {"id": stock["id"], "amount": _amount(amount), "unit": unit}
    return stock


def unbought(manager: EssensplanerManager, item: dict[str, Any]) -> None:
    """A ticked-off item is open again: what it put into the stock goes out (as far as it
    is still there)."""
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
# Cooking
# ----------------------------------------------------------------------


def cooked(
    manager: EssensplanerManager, entries: list[tuple[dict[str, Any], str]]
) -> list[dict[str, Any]]:
    """A meal was cooked: its (scaled) ingredients leave the stock – as far as they are
    there, never below zero; what is used up disappears. Staples and things whose amount
    cannot be compared stay. Returns [{name, text}] of what was taken."""
    if not stock_from_cooking(manager) or not manager.inventory or not entries:
        return []
    found = pools(manager)
    taken: list[dict[str, Any]] = []
    for need in _needs(manager, entries):
        if not need["amounts"]:
            continue
        fitting = [
            p
            for p in found
            if p.unit in ("g", "ml", "Stück") and (p.pack or p.unit != "Stück" or _counted(p, need))
        ]
        _left, used = _take(fitting, need["key"], need.get("category"), need["amounts"])
        taken.extend({"name": p.item["name"], "text": _taken_text(p, part)} for p, part in used)
    _write_back(manager, found)
    return taken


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
    food = [i for i in manager.inventory if not is_nonfood_category(i.get("category"))]
    if not food:
        return None
    memo: dict[Any, Any] = {}
    found = [_pool(manager, item, memo) for item in sorted(food, key=_use_first)]
    today = manager.today()
    first = min(today, day)
    reserve(manager, found, first, (day - first).days + RESERVE_DAYS, skip)
    free = [p for p in found if p.amount > max(0.05 * p.total, _EPS)]
    return {
        "day": day,
        "pools": free,
        "keys": {p.item["key"] for p in free},
        "urgency": {id(p): urgency(p.item, day) for p in free},
        "cache": {},
    }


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
        for pool in ctx["pools"]:
            if id(pool) in seen or not _fits(pool.item, key, units):
                continue
            if base_amount:
                need = _need_in(
                    float(base_amount) * scale, unit, pool, key, ingredient.get("category")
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


def _plural(name: str) -> bool:
    """'Tomaten' (müssen weg), not 'Sahne' or 'Schinken' (muss weg)."""
    low = name.lower()
    if shelf(name).art == "p" or low.endswith(("pilze", "äpfel")):
        return True
    return (
        singularize(name) != name and pluralize(name) == name and not low.endswith(("ken", "chen"))
    )


def soon_for_ai(manager: EssensplanerManager, day: date) -> list[dict[str, Any]]:
    """The stock for the AI's week plan (no personal data): [{ingredient, amount,
    best_before?, use_soon?}], what has to go first first, at most 40."""
    rows: list[tuple[int, dict[str, Any]]] = []
    for item in manager.inventory:
        if is_nonfood_category(item.get("category")) or is_pantry_item(
            item["name"], manager.pantry
        ):
            continue
        level, _left = urgency(item, day)
        row: dict[str, Any] = {"ingredient": item["name"], "amount": amount_text(item)}
        if item.get("best_before"):
            row["best_before"] = item["best_before"]
        if level:
            row["use_soon"] = True
        rows.append((level, row))
    rows.sort(key=lambda r: (-r[0], r[1].get("best_before") or "9999"))
    return [row for _, row in rows[:40]]


# ----------------------------------------------------------------------
# Websocket (the panel's "🏠 Vorrat" view; every signed-in user, like the shopping list)
# ----------------------------------------------------------------------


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
        vol.Required("id"): str,
        vol.Optional("name"): _WS_TEXT,
        vol.Optional("amount"): _WS_AMOUNT,
        vol.Optional("unit"): _WS_TEXT,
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
    inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    changes = {key: value for key, value in msg.items() if key not in ("id", "type")}
    try:
        item = update(manager, msg["id"], changes)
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
    {vol.Required("type"): f"{DOMAIN}/inventory_remove", vol.Required("id"): str}
)
@callback
def ws_inventory_remove(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Take an item out of the stock: {removed: id, inventory}."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        item = remove(manager, msg["id"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"removed": item["id"], "inventory": view(manager)})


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


@callback
def async_setup_inventory_websocket(hass: HomeAssistant) -> None:
    """Register the websocket commands of the stock."""
    for command in (
        ws_inventory,
        ws_inventory_add,
        ws_inventory_update,
        ws_inventory_remove,
        ws_inventory_consume,
    ):
        websocket_api.async_register_command(hass, command)
