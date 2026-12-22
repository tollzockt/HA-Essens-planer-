"""Leftovers (1.9.0): cooked portions in the stock, "Gestern gekocht?" and the rest kitchen.

* Cooked portions are rows of the stock (inventory.py) with "dish" {recipe_id | None, title}
  and the unit "Portion": add_portions() puts them into the fridge (FRIDGE_DAYS) or the
  freezer (FREEZER_DAYS), plannable() lists what no planned meal has reserved yet.
* A plan entry with "from_stock" (the id of such a row) is eaten from there: it needs no
  ingredients, costs nothing and counts as leftovers. When it is eaten (manager.
  mark_cooked(), the nightly job) its portions leave the row, "Nicht gekocht" puts them back.
  A row that is gone (or empty) turns its coming meals into normal ones (fix_links()).
* questions() are the meals of the last days nobody confirmed ("Gestern gekocht?").
* KITCHEN is the rest kitchen: what a dish leaves over that another one needs ("🥔 Koch
  gleich mehr Kartoffeln für Donnerstag (Bratkartoffeln)"). gives() / wants() are pure
  functions on recipes, pair_hint() connects two of them and plan_hints() the plan."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
import math
import re
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util
import voluptuous as vol

from . import inventory
from .const import ALL_MEALS, DOMAIN, MEAL_LABELS
from .dates import WEEKDAY_NAMES
from .ingredients import fold, format_amount, ingredient_key, parse_ingredient
from .profile import is_ready_meal

if TYPE_CHECKING:
    from .manager import EssensplanerManager

UNIT = "Portion"
CATEGORY = "Reste & Gekochtes"
EMOJI = "🍲"
# how long cooked portions are good after the cooking day
FRIDGE_DAYS = 3
FREEZER_DAYS = 90
PLACES = (inventory.LOCATION_FRIDGE, inventory.LOCATION_FREEZER)
MAX_PORTIONS = 100
THAW_HINT = "❄️ am Vorabend auftauen"
STOCK_REASON = f"{EMOJI} Aus dem Vorrat – nichts zu kochen"
# "Gestern gekocht?" asks about this many days back
QUESTION_DAYS = 2
# "verschoben" without a day looks for a free slot within these days
MOVE_DAYS = 14
# a dish uses what another one left over at most this many days later
KITCHEN_DAYS = 2
_EPS = 1e-6


def _error(key: str, **placeholders: Any) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={k: str(v) for k, v in placeholders.items()},
    )


def _tidy(value: float) -> float | int:
    """2.0 -> 2, 1.5 -> 1.5."""
    value = round(value, 2)
    return int(value) if float(value).is_integer() else value


def _short_date(day: date) -> str:
    return f"{day.day:02d}.{day.month:02d}."


# ----------------------------------------------------------------------
# Cooked portions in the stock
# ----------------------------------------------------------------------


def is_portions(item: dict[str, Any]) -> bool:
    """Is a stock row cooked portions of a dish?"""
    return bool(item.get("dish")) and item.get("unit") == UNIT


def _row(manager: EssensplanerManager, item_id: Any) -> dict[str, Any] | None:
    """The portions with this row id."""
    return next((i for i in manager.inventory if i["id"] == item_id and is_portions(i)), None)


def best_before(day: date, place: str) -> str:
    """The date of portions cooked (or put there) on a day."""
    days = FREEZER_DAYS if place == inventory.LOCATION_FREEZER else FRIDGE_DAYS
    return (day + timedelta(days=days)).isoformat()


def relocated(manager: EssensplanerManager, item: dict[str, Any]) -> None:
    """Portions were put into the freezer / taken out of it: their date starts again."""
    if is_portions(item) and item["location"] in PLACES:
        item["best_before"] = best_before(manager.today(), item["location"])


def check_servings(
    manager: EssensplanerManager, day: date, meal: str, entry: Mapping[str, Any]
) -> None:
    """A meal from the stock gets other servings: raises portions_not_enough when there are
    not that many (what other meals need does not count)."""
    row = _row(manager, from_stock(entry))
    if row is None or entry.get("cooked"):
        return
    free = _hand_out(manager, {(day.isoformat(), meal)})[0].get(row["id"], 0.0)
    if _servings(manager, entry) > math.ceil(free - _EPS):
        text = format_amount(_tidy(free), UNIT) if free > _EPS else "keine Portion"
        raise _error("portions_not_enough", title=row["dish"]["title"], left=text)


def slot_of(
    manager: EssensplanerManager, recipe: dict[str, Any] | None, day: date, meal: str | None
) -> str | None:
    """The planned slot manager.mark_cooked() means (None: nothing planned)."""
    meals = manager.plan.get(day.isoformat(), {})
    if meal and meal in meals:
        return meal if recipe is None or manager.is_planned_dish(meals[meal], recipe) else None
    if recipe is None:
        return next(iter(meals), None)
    return next((m for m, e in meals.items() if e.get("recipe_id") == recipe["id"]), None)


def add_portions(
    manager: EssensplanerManager,
    day: date,
    meal: str,
    portions: Any,
    place: Any = inventory.LOCATION_FRIDGE,
    title: str | None = None,
    recipe_id: str | None = None,
) -> dict[str, Any]:
    """Put what is left of a cooked meal into the stock: portions of the dish planned on
    this day (or of title / recipe_id) into the fridge or the freezer, good from the cooking
    day on for FRIDGE_DAYS / FREEZER_DAYS. The same portions there add up. Returns the row
    (inventory.item_view()). Errors: portions_invalid, inventory_location_invalid,
    invalid_meal, meal_not_planned (neither a planned meal nor a title), inventory_full."""
    if meal not in ALL_MEALS:
        raise _error("invalid_meal", meal=meal)
    try:
        amount = round(float(portions), 2)
    except (TypeError, ValueError):
        amount = 0.0
    if not math.isfinite(amount) or not 0 < amount <= MAX_PORTIONS:
        raise _error("portions_invalid", count=MAX_PORTIONS)
    location = inventory.location_of(place or inventory.LOCATION_FRIDGE)
    if location not in PLACES:
        raise _error("inventory_location_invalid", location=str(place))
    entry = manager.plan.get(day.isoformat(), {}).get(meal)
    if entry is not None and not title and not recipe_id:
        title, recipe_id = entry.get("title"), entry.get("recipe_id")
    recipe = manager.recipe(recipe_id)
    name = " ".join(str(title or (recipe or {}).get("name") or "").split())
    if not name:
        raise _error("meal_not_planned", date=day.isoformat())
    name = name[: inventory.NAME_MAX]
    dish = {"recipe_id": recipe["id"] if recipe else None, "title": name}
    until = best_before(day, location)
    now = dt_util.utcnow().isoformat()
    row = next(
        (
            i
            for i in manager.inventory
            if is_portions(i)
            and i["dish"] == dish
            and fold(i["name"]) == fold(name)
            and i["location"] == location
            and i.get("best_before") == until
        ),
        None,
    )
    if row is not None:
        row["amount"] = round(row["amount"] + amount, 3)
        row["updated"] = now
    else:
        if len(manager.inventory) >= inventory.MAX_ITEMS:
            raise _error("inventory_full", count=inventory.MAX_ITEMS)
        row = {
            "id": uuid.uuid4().hex,
            "name": name,
            "key": ingredient_key(name),
            "category": CATEGORY,
            "amount": amount,
            "unit": UNIT,
            "product_id": None,
            "location": location,
            "best_before": until,
            "added": now,
            "updated": now,
            "note": "",
            "pack": None,
            "dish": dish,
        }
        manager.inventory.append(row)
    if entry is not None:
        # "Nicht gekocht" takes them out again
        put = entry.setdefault("portions_put", [])
        put.append({"item_id": row["id"], "amount": amount})
    manager._changed("inventory")
    return inventory.item_view(manager, row)


def cooked_with_portions(
    manager: EssensplanerManager,
    recipe: dict[str, Any] | None,
    day: date,
    meal: str | None,
    portions: Any = None,
    place: Any = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """manager.mark_cooked() with what is left over: (the recipe, the portions' row in the
    stock | None). The portions are of the planned meal, else of the recipe."""
    item = None
    if portions:
        slot = slot_of(manager, recipe, day, meal)
        planned = manager.plan.get(day.isoformat(), {}).get(slot or "") or {}
        other = recipe if recipe and planned.get("recipe_id") != recipe["id"] else None
        item = add_portions(
            manager,
            day,
            slot or meal or manager.default_meal,
            portions,
            place,
            title=other["name"] if other else None,
            recipe_id=other["id"] if other else None,
        )
    return manager.mark_cooked(recipe, day, meal), item


def take_back(manager: EssensplanerManager, entry: dict[str, Any]) -> None:
    """A meal was not cooked after all: the portions it put into the stock go (as far as
    they are still there)."""
    for put in entry.pop("portions_put", None) or []:
        row = _row(manager, put.get("item_id")) if isinstance(put, dict) else None
        if row is not None:
            _take_out(manager, row, float(put.get("amount") or 0.0))


def _take_out(manager: EssensplanerManager, row: dict[str, Any], amount: float) -> float:
    """Take portions out of a row (an empty one goes); returns how many there were."""
    taken = min(amount, float(row["amount"]))
    row["amount"] = round(float(row["amount"]) - taken, 3)
    row["updated"] = dt_util.utcnow().isoformat()
    if row["amount"] <= _EPS:
        manager.inventory = [i for i in manager.inventory if i is not row]
    return taken


def consume_portions(
    manager: EssensplanerManager, name: str, amount: float, unit: str
) -> dict[str, Any] | None:
    """ "2 Portionen Lasagne" eaten without a plan: inventory.consume() for cooked portions
    (None: there are none of this name, or it is no number of portions)."""
    rows = [i for i in inventory.find_all(manager, name) if is_portions(i)]
    if not rows or unit not in ("", UNIT):
        return None
    left = amount
    used: list[dict[str, Any]] = []
    for row in rows:
        if left <= _EPS:
            break
        taken = _take_out(manager, row, left)
        left -= taken
        used.append({"name": row["name"], "text": format_amount(_tidy(taken), UNIT)})
    manager._changed("inventory")
    return {
        "ingredient": name,
        "used": used,
        "missing": format_amount(_tidy(left), UNIT) if left > _EPS else None,
        "items": [inventory.item_view(manager, i) for i in inventory.find_all(manager, name)],
    }


# ----------------------------------------------------------------------
# Planned meals from the stock
# ----------------------------------------------------------------------


def from_stock(entry: Mapping[str, Any]) -> str | None:
    """The stock row a plan entry is eaten from (None: a normal entry)."""
    link = entry.get("from_stock")
    return link if isinstance(link, str) and link else None


def _servings(manager: EssensplanerManager, entry: Mapping[str, Any]) -> float:
    return float(entry.get("servings") or manager.default_servings)


def _hand_out(
    manager: EssensplanerManager, skip: Collection[tuple[str, str]] = ()
) -> tuple[dict[str, float], list[tuple[str, dict[str, Any]]]]:
    """({row id: portions no meal from today on needs}, [(date, entry) that got none]) – in
    the order of the meals. skip: (date, meal) slots that do not count."""
    left = {i["id"]: float(i["amount"]) for i in manager.inventory if is_portions(i)}
    empty: list[tuple[str, dict[str, Any]]] = []
    today = manager.today().isoformat()
    for iso in sorted(k for k in manager.plan if k >= today):
        meals = manager.plan[iso]
        for meal in sorted(meals, key=manager._meal_rank) if len(meals) > 1 else list(meals):
            entry = meals[meal]
            link = from_stock(entry)
            if link is None or entry.get("cooked") or (iso, meal) in skip:
                continue
            part = min(_servings(manager, entry), left.get(link, 0.0))
            if part <= _EPS:
                empty.append((iso, entry))
            else:
                left[link] -= part
    return left, empty


def portions_left(
    manager: EssensplanerManager, skip: Collection[tuple[str, str]] = ()
) -> dict[str, float]:
    """{row id: cooked portions no meal from today on needs}; skip: (date, meal) slots that
    are planned anew – their portions are free."""
    return _hand_out(manager, skip)[0]


def plannable(
    manager: EssensplanerManager,
    first_day: date | None = None,
    skip: Collection[tuple[str, str]] = (),
) -> list[dict[str, Any]]:
    """The cooked portions no planned meal has reserved, what has to go first first (the
    fridge by its date, then the freezer): [{item_id, recipe_id, title, portions, until (ISO;
    None: frozen, no end), frozen, best_before, location}]. first_day (default today):
    without what is no longer good by then. skip: (date, meal) slots that are planned anew
    – their portions are free."""
    day = max(first_day or manager.today(), manager.today())
    left, _empty = _hand_out(manager, skip)
    found: list[tuple[tuple[bool, str, str], dict[str, Any]]] = []
    for item in manager.inventory:
        portions = left.get(item["id"], 0.0)
        if portions <= _EPS or not inventory.usable(item, day):
            continue
        frozen = inventory.is_frozen(item)
        until = inventory.usable_until(item)
        dish = item["dish"]
        found.append(
            (
                (frozen, item.get("best_before") or "9999", item.get("added") or ""),
                {
                    "item_id": item["id"],
                    "recipe_id": dish["recipe_id"]
                    if manager.recipe(dish["recipe_id"]) is not None
                    else None,
                    "title": dish["title"],
                    "portions": _tidy(portions),
                    "until": until.isoformat() if until else None,
                    "frozen": frozen,
                    "best_before": item.get("best_before"),
                    "location": item["location"],
                },
            )
        )
    return [view for _order, view in sorted(found, key=lambda f: f[0])]


def stock_entry(
    manager: EssensplanerManager, row: dict[str, Any], servings: int | None
) -> dict[str, Any]:
    """The plan entry that eats portions of a stock row."""
    dish = row["dish"]
    known = manager.recipe(dish["recipe_id"]) is not None
    return {
        "recipe_id": dish["recipe_id"] if known else None,
        "title": dish["title"],
        "servings": servings,
        "note": "",
        "cooked": False,
        "added": dt_util.utcnow().isoformat(),
        "from_stock": row["id"],
    }


def free_portions(
    manager: EssensplanerManager, item_id: str, day: date
) -> tuple[dict[str, Any] | None, float]:
    """(a stock row of cooked portions that are still good on day, what no meal of the plan
    needs of it)."""
    row = _row(manager, item_id)
    if row is None or not inventory.usable(row, day):
        return None, 0.0
    return row, _hand_out(manager)[0].get(row["id"], 0.0)


def plan_from_stock(
    manager: EssensplanerManager, day: date, meal: str, item_id: Any, servings: Any = None
) -> dict[str, Any]:
    """Eat cooked portions of the stock at a meal: the slot gets an entry with "from_stock"
    (what was planned there is replaced, the view has "replaced"). servings None: the usual
    servings, at most what is free. Errors: invalid_meal, inventory_item_not_found (no
    portions with this id), portions_expired, portions_not_enough."""
    from .manager import COOKED_MARKS

    if meal not in ALL_MEALS:
        raise _error("invalid_meal", meal=meal)
    row = _row(manager, str(item_id or ""))
    if row is None:
        raise _error("inventory_item_not_found", name=str(item_id or ""))
    dish = row["dish"]
    until = inventory.usable_until(row)
    if until is not None and day > until:
        raise _error("portions_expired", title=dish["title"], date=_short_date(until))
    iso = day.isoformat()
    previous = manager.plan.get(iso, {}).get(meal) or {}
    same = from_stock(previous) == row["id"]
    if not (same and previous.get("cooked")):
        left, _empty = _hand_out(manager, {(iso, meal)})
        free = left[row["id"]]
        wanted = int(servings) if servings else None
        if free <= _EPS or (wanted is not None and wanted > math.ceil(free - _EPS)):
            text = format_amount(_tidy(free), UNIT) if free > _EPS else "keine Portion"
            raise _error("portions_not_enough", title=dish["title"], left=text)
        servings = wanted or max(1, math.floor(min(manager.default_servings, free) + _EPS))
    entry = stock_entry(manager, row, servings or previous.get("servings"))
    if same:
        # other servings of the same portions: what was added to them stays
        entry["cooked"] = bool(previous.get("cooked"))
        for field in ("note", "drinks", "extras", "added", *COOKED_MARKS):
            if previous.get(field):
                entry[field] = previous[field]
    manager.plan.setdefault(iso, {})[meal] = entry
    manager._cleanup_plan()
    manager._changed("plan")
    view: dict[str, Any] = manager.entry_view(day, meal, entry)
    if previous and not same:
        view["replaced"] = previous.get("title")
    return view


def stock_view(
    manager: EssensplanerManager, day: date, entry: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The view of a meal from the stock: {item_id, title, frozen, until, hint ("❄️ am
    Vorabend auftauen", "⚠️ nur bis 07.11. gut" | None), left (the row's portions; None: it
    is gone)} – None for a normal entry."""
    link = from_stock(entry)
    if link is None:
        return None
    row = _row(manager, link)
    title = row["dish"]["title"] if row is not None else entry.get("title") or ""
    frozen = row is not None and inventory.is_frozen(row)
    until = inventory.usable_until(row) if row is not None else None
    hint = None
    if row is not None and not entry.get("cooked"):
        if frozen:
            hint = THAW_HINT
        elif until is not None and until < day:
            hint = f"⚠️ nur bis {_short_date(until)} gut"
    return {
        "item_id": link,
        "title": title,
        "frozen": frozen,
        "until": until.isoformat() if until else None,
        "hint": hint,
        "left": _tidy(float(row["amount"])) if row is not None else None,
    }


def stock_title(dish: str) -> str:
    """'🍲 Lasagne (aus dem Vorrat)'."""
    return f"{EMOJI} {dish} (aus dem Vorrat)" if dish else f"{EMOJI} Reste aus dem Vorrat"


def fix_links(manager: EssensplanerManager) -> int:
    """Coming meals whose portions are gone (eaten elsewhere, thrown away) become normal
    entries of their dish; today's and past ones stay what they are: taking the last
    portion out on the day is how they are eaten. Returns their number."""
    if not any(from_stock(e) for meals in manager.plan.values() for e in meals.values()):
        return 0
    today = manager.today().isoformat()
    count = 0
    for iso, entry in _hand_out(manager)[1]:
        if iso > today:
            entry.pop("from_stock", None)
            count += 1
    return count


def eat(
    manager: EssensplanerManager, entry: Mapping[str, Any], records: list[dict[str, Any]]
) -> None:
    """A meal from the stock was eaten: its portions leave their row (as far as they are
    there). records: what inventory.uncooked() needs to put them back."""
    row = _row(manager, from_stock(entry))
    if row is None:
        return
    before = {**row, "dish": dict(row["dish"])}
    taken = _take_out(manager, row, _servings(manager, entry))
    records.append(
        {
            "row": before,
            "after": {k: row.get(k) for k in ("amount", "unit", "pack")}
            if row["amount"] > _EPS
            else None,
            "amount": round(taken, 3),
            "unit": UNIT,
        }
    )


# ----------------------------------------------------------------------
# "Gestern gekocht?"
# ----------------------------------------------------------------------


def questions(manager: EssensplanerManager) -> list[dict[str, Any]]:
    """The planned recipes of the last QUESTION_DAYS days nobody confirmed, yesterday first:
    [{date, meal, meal_label, weekday, title, recipe_id, servings, state}] – state "auto":
    the nightly job counted it as cooked, "open": nobody said anything. Leftovers and meals
    from the stock are no question."""
    result: list[dict[str, Any]] = []
    today = manager.today()
    for back in range(1, QUESTION_DAYS + 1):
        day = today - timedelta(days=back)
        meals = manager.plan.get(day.isoformat(), {})
        for meal in sorted(meals, key=manager._meal_rank):
            entry = meals[meal]
            recipe = manager.recipe(entry.get("recipe_id"))
            if (
                recipe is None
                or entry.get("not_cooked")
                or (entry.get("cooked") and not entry.get("auto_cooked"))
                or from_stock(entry)
                or manager.leftover_source(day, meal, entry) is not None
            ):
                continue
            result.append(
                {
                    "date": day.isoformat(),
                    "meal": meal,
                    "meal_label": MEAL_LABELS.get(meal, meal),
                    "weekday": WEEKDAY_NAMES[day.weekday()],
                    "title": entry.get("title") or recipe["name"],
                    "recipe_id": recipe["id"],
                    "servings": entry.get("servings"),
                    "state": "auto" if entry.get("cooked") else "open",
                }
            )
    return result


ANSWER_YES = "yes"
ANSWER_NO = "no"
ANSWER_MOVE = "move"
ANSWERS = (ANSWER_YES, ANSWER_NO, ANSWER_MOVE)


def _free_slot(manager: EssensplanerManager, meal: str) -> date | None:
    """The next day with this meal free: a cooking day first."""
    from .occasions import occasion_meals

    today = manager.today()
    free = [
        day
        for day in (today + timedelta(days=n) for n in range(MOVE_DAYS))
        if meal not in manager.plan.get(day.isoformat(), {})
        and not manager.meal_over(day, meal)
        and meal not in occasion_meals(manager, day)
    ]
    return next((d for d in free if manager.cooks_on(d, meal)), free[0] if free else None)


def cooked_answer(
    manager: EssensplanerManager,
    day: date,
    meal: str,
    answer: str,
    to_day: date | None = None,
    to_meal: str | None = None,
    portions: Any = None,
    place: Any = None,
) -> dict[str, Any]:
    """The answer to "Gestern gekocht?": yes – confirmed (portions: what was left goes into
    the stock, place: the fridge or the freezer); no – not cooked, the stock gets its
    ingredients back; move – not cooked and planned on to_day / to_meal (default: the same
    meal on the next free day). {answer, entry (view of the slot | None when moved), stock
    ("restored" | "unknown" | None), item (the portions' row | None), moved (manager.
    move_meal() | None), questions}. Errors: meal_not_planned, move_to_past,
    meal_slot_taken, no_free_slot and those of add_portions()."""
    entry = manager.plan.get(day.isoformat(), {}).get(meal)
    if entry is None:
        raise _error("meal_not_planned", date=day.isoformat())
    stock = item = moved = None
    if answer == ANSWER_YES:
        _recipe, item = cooked_with_portions(manager, None, day, meal, portions, place)
    elif answer == ANSWER_NO:
        stock = manager.unmark_cooked(day, meal)["stock"]
    else:
        target_meal = to_meal or meal
        if target_meal not in ALL_MEALS:
            raise _error("invalid_meal", meal=target_meal)
        target = to_day or _free_slot(manager, target_meal)
        if target is None:
            raise _error("no_free_slot", days=MOVE_DAYS)
        if target < manager.today():
            raise _error("move_to_past")
        if target_meal in manager.plan.get(target.isoformat(), {}):
            raise _error(
                "meal_slot_taken",
                date=_short_date(target),
                meal=MEAL_LABELS.get(target_meal, target_meal),
            )
        stock = manager.unmark_cooked(day, meal)["stock"]
        moved = manager.move_meal(day, meal, target, target_meal)
    current = manager.plan.get(day.isoformat(), {}).get(meal)
    return {
        "answer": answer,
        "entry": manager.entry_view(day, meal, current) if current is not None else None,
        "stock": stock,
        "item": item,
        "moved": moved,
        "questions": questions(manager),
    }


# ----------------------------------------------------------------------
# The rest kitchen
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """What one dish leaves over for another. Every pattern is searched in folded text
    ("Klöße" -> "kloesse").

    base: its id; hint: the text ("{day}" and "{dish}" are filled in);
    item: the ingredient (searched in its name), item_not: words of its name or note that
    make it another thing; a dish gives the base when it has the ingredient and
    - cooks: a sentence of its steps cooks it by itself (all patterns in one sentence), or
    - side: its name says so ("mit Kartoffeln"), or
    - neither is set: the ingredient is enough;
    dish: names that give the base without looking at the ingredients; not_from: names in
    which the base is the dish itself (or not left over);
    use: names of the dishes that use it, use_item: the ingredient they need for it (None:
    item), use_raw: sentences that cook it raw together with the rest; use_not: other names;
    old: "vom Vortag" / "am Vortag gekocht" in the ingredient is a use, too;
    ready: ready meals count, too."""

    base: str
    hint: str
    item: str = ""
    item_not: str = ""
    cooks: tuple[str, ...] = ()
    side: str = ""
    dish: str = ""
    not_from: str = ""
    use: str = ""
    use_item: str | None = None
    use_raw: str = ""
    use_not: str = ""
    old: bool = False
    ready: bool = False


_COOKED = r"\b(kochen|garen|gekocht|gegart|quellen|ausquellen|packungsa\w+|bissfest|al dente)\b"
_MORE = "Koch gleich mehr {what} für {day} ({dish})"
_MAKE = "Mach gleich mehr {what} für {day} ({dish})"
_KEEP = "Heb {what} für {day} auf ({dish})"


def _hint(emoji: str, text: str, what: str) -> str:
    return f"{emoji} {text.replace('{what}', what)}"


_SHORT_PASTA = (
    r"(^|\b)(\w*penne|fusilli|rigatoni|farfalle|makkaroni|hoernchen(nudeln)?|spiralnudeln|"
    r"muschelnudeln|gabelspaghetti|eiernudeln|roehrennudeln|nudeln|pasta)$"
)
_LONG_PASTA = (
    r"(^|\b)(spaghetti|spaghettini|linguine|tagliatelle|bandnudeln|fettuccine|pappardelle)$"
)
_PASTA_DISH = r"auflauf|gratin|salat|suppe|eintopf|gebraten|pfanne|mac and cheese|one[ -]?pot|lasagne|frittata"
_BREAD = r"\b(baguettes?|ciabattas?|\w*brot|\w*broetchen|semmeln?|toast)$"

KITCHEN: tuple[Rule, ...] = (
    Rule(
        "kartoffeln",
        _hint("🥔", _MORE, "Kartoffeln"),
        item=r"\bkartoffeln?$",
        item_not=r"mehlig",
        cooks=(r"\bkartoffeln?\b", _COOKED, r"wasser|\bschale|dampf"),
        side=r"\b(mit|und) (neuen |jungen |kleinen |gekochten )?"
        r"(salz|pell|petersilien|dampf)?kartoffeln\b",
        not_from=r"suppe|eintopf|gratin|auflauf|puffer|roesti|salat|kloesse|knoedel|stampf|pueree|"
        r"brei|curry|pommes|gnocchi|moussaka|ofenkartoffel|folienkartoffel|\bblech\b",
        use=r"bratkartoffel|kartoffelsalat|bauernfruehstueck|bauernomelett|tortilla|groestl|"
        r"hoppelpoppel|kartoffel[ -]?(pfanne|omelett|frittata)|labskaus",
        old=True,
        ready=True,
    ),
    Rule(
        "reis",
        _hint("🍚", _MORE, "Reis"),
        item=r"\b(basmati|langkorn|jasmin|natur|duft|vollkorn|spitzen|parboiled )?reis$",
        cooks=(r"reis\b", _COOKED),
        side=r"\b(mit|und) \w*reis\b",
        not_from=r"risotto|paella|milchreis|suppe|eintopf|reis[ -]?pfanne|gebraten|bratreis|sushi|"
        r"gefuellt|auflauf|salat|nasi goreng|biryani",
        use=r"gebratener \w*reis|bratreis|nasi goreng|egg fried rice|reis[ -]?pfanne|reis[ -]?salat|"
        r"reis[ -]?auflauf|reisbaellchen|arancini|gefuellte (paprika|zucchini|tomaten)",
        use_raw=r"reis\b.{0,30}\b(mitroesten|mitbraten|anroesten|anschwitzen|anduensten)",
        old=True,
        ready=True,
    ),
    Rule(
        "nudeln",
        _hint("🍝", _MORE, "Nudeln"),
        item=_SHORT_PASTA,
        item_not=r"\b(mie|glas|reis|udon|ramen|soba|suppen)\b",
        cooks=(r"nudeln|pasta|penne|fusilli|rigatoni|farfalle|makkaroni|hoernchen", _COOKED),
        not_from=_PASTA_DISH,
        use=r"nudel[ -]?(auflauf|salat|gratin|pfanne)|pasta[ -]?(auflauf|salat|gratin)|"
        r"schinkennudeln|mac and cheese|makkaroni[ -]?auflauf",
    ),
    Rule(
        "lange_nudeln",
        _hint("🍝", _MORE, "Nudeln"),
        item=_LONG_PASTA,
        cooks=(r"nudeln|spaghetti|linguine|tagliatelle|fettuccine|pappardelle", _COOKED),
        not_from=_PASTA_DISH,
        use=r"schinkennudeln|nudel[ -]?pfanne|krautnudeln|spaghetti[ -]?auflauf|"
        r"(spaghetti|nudel|pasta)[ -]?(frittata|omelett|pizza)",
        use_item=rf"{_SHORT_PASTA}|{_LONG_PASTA}",
    ),
    Rule(
        "brot",
        _hint("🥖", _KEEP, "Brot"),
        item=_BREAD,
        item_not=r"vortag|altbacken|\balt|burger|hot[ -]?dog|pita|knaecke|knoblauch|tiefkuehl",
        not_from=r"toast|bruschetta|strammer|haeppchen|sandwich|burger|knoblauch[ -]?(baguette|brot)|"
        r"brotsalat|brot(suppe|auflauf)|belegte|schnittchen|pizza",
        use=r"arme[rn]? ritter|(semmel|serviett\w*|brot)[ -]?knoedel|brot[ -]?(auflauf|salat|suppe|"
        r"pudding)|panzanella|croutons|scheiterhaufen|ofenschlupfer|french toast|semmelschmarrn",
        ready=True,
    ),
    Rule(
        "haehnchen",
        _hint("🍗", _MAKE, "Hähnchen"),
        item=r"\b(brathaehnchen|grillhaehnchen|suppenhuhn|poularde|haehnchenschenkeln?|"
        r"haehnchenkeulen?|ganzes (haehnchen|huhn))$|^(1 )?(haehnchen|huhn)$",
        use=r"huehnersuppe|frikassee|\bwraps?\b|quesadilla|enchilada|sandwich|caesar|salat|"
        r"\bbowl\b|pfanne|tacos?\b",
        use_item=r"\b(haehnchen|huhn|huehner)(?!\w*(bruehe|fond))",
    ),
    Rule(
        "schweinebraten",
        _hint("🥩", _MAKE, "Braten"),
        dish=r"(schweine|krusten|nacken|schinken|spiess)braten\b",
        use=r"geschnetzeltes|gyros|groestl|braten[ -]?(pfanne|sandwich)|bauernpfanne",
        use_item=r"schwein|nacken|\bbraten",
    ),
    Rule(
        "rinderbraten",
        _hint("🥩", _MAKE, "Braten"),
        dish=r"(rinder|sauer|schmor)braten\b|tafelspitz",
        use=r"geschnetzeltes|stroganoff|braten[ -]?(pfanne|sandwich)|labskaus|rindfleischsalat",
        use_item=r"\brind|\bbraten",
    ),
    Rule(
        "lammbraten",
        _hint("🥩", _MAKE, "Lamm"),
        dish=r"lamm(keule|braten|schulter)",
        use=r"gyros|\bpita|\bwraps?\b|geschnetzeltes|pfanne|curry|pilaw",
        use_item=r"\blamm",
    ),
    Rule(
        "kloesse",
        _hint("🥟", _MAKE, "Klöße"),
        item=r"(kloesse|knoedel)$",
        dish=r"(kartoffel|semmel|\bmit \w*|\bund \w*|^)(kloesse[n]?|knoedeln?)\b",
        not_from=r"suppe|fleischkloess|hackkloess|fischkloess|griess|quark|germ|marille|zwetschge|"
        r"pflaume|mohn|geroestet|gebraten|knoedel[ -]?(salat|pfanne|groestl)",
        use=r"(geroestete|gebratene|angebratene) (\w+)?(kloesse|knoedel)|"
        r"(kloss|knoedel)[ -]?(salat|pfanne|groestl|auflauf)",
        use_item=r"kloesse|knoedel",
        ready=True,
    ),
    Rule(
        "bolognese",
        _hint("🍅", _MORE, "Bolognese"),
        dish=r"bolognese|\bragu\b|hackfleischsauce",
        not_from=r"lasagne|auflauf",
        use=r"\blasagne|moussaka|gefuellte (paprika|zucchini|aubergine)|cannelloni|pastitsio|"
        r"hack\w*[ -]?auflauf|shepherd",
        use_item=r"hack(fleisch)?\b|\bgehacktes",
    ),
    Rule(
        "chili",
        _hint("🌶️", _MORE, "Chili"),
        dish=r"\bchili\b( (con|sin) carne)?$|\bchili (con|sin) carne",
        use=r"\bwraps?\b|burrito|enchilada|quesadilla|tacos?\b|nachos|gefuellte paprika",
        use_item=r"hack(fleisch)?\b|bohnen",
    ),
    Rule(
        "gulasch",
        _hint("🥘", _MORE, "Gulasch"),
        dish=r"gulasch\b",
        not_from=r"suppe",
        use=r"gulaschsuppe|gulasch[ -]?(auflauf|pastete|pfanne)",
        use_item=r"",
    ),
    Rule(
        "gemuese",
        _hint("🥕", _MAKE, "Gemüse"),
        dish=r"(ofen|grill|roest|back)gemuese|ratatouille|gemuese (vom blech|aus dem ofen)|"
        r"(ofen|blech) mit gemuese",
        use=r"gemuese[ -]?(quiche|tarte|kuchen|suppe|omelett|frittata)|frittata|minestrone",
        use_item=r"",
    ),
    Rule(
        "eiweiss",
        _hint("🥚", _KEEP, "das Eiweiß"),
        item=r"\b(eigelbe?|eidotter)$",
        use=r"",
        use_item=r"\b(eiweisse?|eiklar)$",
    ),
    Rule(
        "eigelb",
        _hint("🥚", _KEEP, "das Eigelb"),
        item=r"\b(eiweisse?|eiklar)$",
        use=r"",
        use_item=r"\b(eigelbe?|eidotter)$",
    ),
)
_OLD_RE = re.compile(r"vortag|vom vorabend|\bgekochte?r?\b|altbacken")
_SENTENCE_RE = re.compile(r"[.!?;\n]+")
_BRACKETS_RE = re.compile(r"\([^)]*\)")


@dataclass
class _Dish:
    """A recipe as the rules read it (everything folded)."""

    name: str
    items: list[tuple[str, str]]  # (name, note)
    sentences: list[str]
    ready: bool


def _read(recipe: Mapping[str, Any]) -> _Dish:
    items: list[tuple[str, str]] = []
    for raw in recipe.get("ingredients") or []:
        found = parse_ingredient(raw) if isinstance(raw, str) else raw
        if not isinstance(found, Mapping):
            continue
        text = str(found.get("name") or "")
        note = " ".join([str(found.get("note") or ""), *_BRACKETS_RE.findall(text)])
        items.append((fold(_BRACKETS_RE.sub(" ", text).split(",")[0]), fold(f"{note} {text}")))
    steps = recipe.get("steps") or recipe.get("instructions") or []
    text = steps if isinstance(steps, str) else "\n".join(str(s) for s in steps)
    return _Dish(
        name=fold(str(recipe.get("name") or "")),
        items=items,
        sentences=[s for part in _SENTENCE_RE.split(text) if (s := fold(part).strip())],
        ready=is_ready_meal(recipe),
    )


def _found(pattern: str, text: str) -> bool:
    return bool(pattern) and re.search(pattern, text) is not None


def _has_item(dish: _Dish, pattern: str, without: str = "") -> bool:
    return any(
        _found(pattern, name) and not (_found(without, name) or _found(without, note))
        for name, note in dish.items
    )


def _uses(rule: Rule, dish: _Dish) -> bool:
    """Does a dish use the base of a rule?"""
    if dish.ready or _found(rule.use_not, dish.name):
        return False
    if rule.old and any(
        _found(rule.item, name) and _found(_OLD_RE.pattern, f"{name} {note}")
        for name, note in dish.items
    ):
        return True
    item = rule.item if rule.use_item is None else rule.use_item
    if item and not _has_item(dish, item):
        return False
    if rule.use and not _found(rule.use, dish.name):
        return False
    return not (rule.use_raw and any(_found(rule.use_raw, s) for s in dish.sentences))


def _gives(rule: Rule, dish: _Dish) -> bool:
    """Does a dish leave the base of a rule over?"""
    if (dish.ready and not rule.ready) or _found(rule.not_from, dish.name):
        return False
    if _found(rule.dish, dish.name):
        return True
    if not rule.item or not _has_item(dish, rule.item, rule.item_not):
        return False
    if not rule.cooks and not rule.side:
        return True
    if _found(rule.side, dish.name):
        return True
    return bool(rule.cooks) and any(
        all(_found(pattern, sentence) for pattern in rule.cooks) for sentence in dish.sentences
    )


# (recipe id, updated) -> (gives, wants)
_KITCHEN_CACHE: dict[tuple[str, str], tuple[frozenset[str], frozenset[str]]] = {}
_KITCHEN_CACHE_MAX = 4000


def _kitchen(recipe: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    """(gives, wants) of a recipe; a stored recipe is read once per change."""
    key = None
    if recipe.get("id") and recipe.get("updated"):
        key = (str(recipe["id"]), str(recipe["updated"]))
        if (known := _KITCHEN_CACHE.get(key)) is not None:
            return known
    dish = _read(recipe)
    wanted = frozenset(rule.base for rule in KITCHEN if _uses(rule, dish))
    # a dish that needs boiled potatoes itself leaves none over
    given = frozenset(
        rule.base for rule in KITCHEN if rule.base not in wanted and _gives(rule, dish)
    )
    if key is not None:
        if len(_KITCHEN_CACHE) >= _KITCHEN_CACHE_MAX:
            _KITCHEN_CACHE.clear()
        _KITCHEN_CACHE[key] = (given, wanted)
    return given, wanted


def gives(recipe: Mapping[str, Any]) -> frozenset[str]:
    """What cooking a recipe can leave over for another dish (bases of KITCHEN): boiled
    potatoes of a side dish, rice, a loaf of bread … – never the dish itself ("Gratin")."""
    return _kitchen(recipe)[0]


def wants(recipe: Mapping[str, Any]) -> frozenset[str]:
    """What a recipe is made of that another dish can leave over (bases of KITCHEN)."""
    return _kitchen(recipe)[1]


def pair_hint(a: Mapping[str, Any], b: Mapping[str, Any], weekday_name: str) -> str | None:
    """The hint for cooking a before b (on weekday_name): "🥔 Koch gleich mehr Kartoffeln
    für Donnerstag (Bratkartoffeln)"; None when a leaves nothing over that b needs."""
    given = gives(a)
    if not given or (a.get("id") and a.get("id") == b.get("id")):
        return None
    shared = given & wants(b)
    if not shared:
        return None
    rule = next(r for r in KITCHEN if r.base in shared)
    return rule.hint.format(day=weekday_name, dish=b.get("name") or "")


def plan_hints(manager: EssensplanerManager, start: date, days: int) -> dict[str, list[str]]:
    """The hints of the planned meals that are still to cook: {"<date>|<meal>": [texts]} –
    cook more for a dish planned at most KITCHEN_DAYS days later, thaw frozen portions."""
    result: dict[str, list[str]] = {}
    for offset in range(max(0, days)):
        day = start + timedelta(days=offset)
        for meal, entry in manager.plan.get(day.isoformat(), {}).items():
            texts: list[str] = []
            if (stock := stock_view(manager, day, entry)) is not None:
                if stock["hint"]:
                    texts.append(stock["hint"])
            elif (recipe := _to_cook(manager, entry)) is not None and gives(recipe):
                for later in range(1, KITCHEN_DAYS + 1):
                    other = day + timedelta(days=later)
                    for next_entry in manager.plan.get(other.isoformat(), {}).values():
                        dish = _to_cook(manager, next_entry)
                        if dish is None:
                            continue
                        hint = pair_hint(recipe, dish, WEEKDAY_NAMES[other.weekday()])
                        if hint and hint not in texts:
                            texts.append(hint)
            if texts:
                result[f"{day.isoformat()}|{meal}"] = texts
    return result


def _to_cook(manager: EssensplanerManager, entry: Mapping[str, Any]) -> dict[str, Any] | None:
    """The recipe of an entry that is still to be cooked."""
    if entry.get("cooked") or from_stock(entry) or isinstance(entry.get("leftover_of"), dict):
        return None
    return manager.recipe(entry.get("recipe_id"))


# ----------------------------------------------------------------------
# Websocket (every signed-in user, like the plan and the stock)
# ----------------------------------------------------------------------
# "id" of a message is the websocket's own message number: a stock row is item_id


_WS_PORTIONS = vol.All(vol.Coerce(float), vol.Range(min=0, max=MAX_PORTIONS))
_WS_SERVINGS = vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_PORTIONS))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/portions_add",
        vol.Required("date"): cv.date,
        vol.Required("meal"): vol.In(ALL_MEALS),
        vol.Required("portions"): _WS_PORTIONS,
        vol.Optional("location"): vol.Any(None, str),
        vol.Optional("title"): vol.Any(None, str),
        vol.Optional("recipe_id"): vol.Any(None, str),
    }
)
@callback
def ws_portions_add(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Portions of a cooked meal into the stock: {item (row), portions (plannable())}."""
    if (manager := inventory._ws_manager(hass, connection, msg)) is None:
        return
    try:
        item = add_portions(
            manager,
            msg["date"],
            msg["meal"],
            msg["portions"],
            msg.get("location"),
            msg.get("title"),
            msg.get("recipe_id"),
        )
    except HomeAssistantError as err:
        inventory._ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"item": item, "portions": plannable(manager)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/plan_from_stock",
        vol.Required("date"): cv.date,
        vol.Required("meal"): vol.In(ALL_MEALS),
        vol.Required("item_id"): str,
        vol.Optional("servings"): vol.Any(None, _WS_SERVINGS),
    }
)
@callback
def ws_plan_from_stock(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Plan cooked portions of the stock: {entry (view), portions (plannable())}."""
    if (manager := inventory._ws_manager(hass, connection, msg)) is None:
        return
    try:
        entry = manager.plan_from_stock(
            msg["date"], msg["meal"], msg["item_id"], msg.get("servings")
        )
    except HomeAssistantError as err:
        inventory._ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"entry": entry, "portions": plannable(manager)})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/cooked_answer",
        vol.Required("date"): cv.date,
        vol.Required("meal"): vol.In(ALL_MEALS),
        vol.Required("answer"): vol.In(ANSWERS),
        vol.Optional("to_date"): vol.Any(None, cv.date),
        vol.Optional("to_meal"): vol.Any(None, vol.In(ALL_MEALS)),
        vol.Optional("portions"): vol.Any(None, _WS_PORTIONS),
        vol.Optional("location"): vol.Any(None, str),
    }
)
@callback
def ws_cooked_answer(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The answer to "Gestern gekocht?": cooked_answer()."""
    if (manager := inventory._ws_manager(hass, connection, msg)) is None:
        return
    try:
        result = cooked_answer(
            manager,
            msg["date"],
            msg["meal"],
            msg["answer"],
            msg.get("to_date"),
            msg.get("to_meal"),
            msg.get("portions"),
            msg.get("location"),
        )
    except HomeAssistantError as err:
        inventory._ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], result)


@callback
def async_setup_leftovers_websocket(hass: HomeAssistant) -> None:
    """Register the commands."""
    websocket_api.async_register_command(hass, ws_portions_add)
    websocket_api.async_register_command(hass, ws_plan_from_stock)
    websocket_api.async_register_command(hass, ws_cooked_answer)
