"""1.9.0 (part 2): cooked portions in the stock, "Gestern gekocht?", the rest kitchen,
whole packs into the stock and shopping days.

The setup has the starter recipes (conftest: Wednesday 2026-11-04, 10:00). Fictional data
only."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import itertools
import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import intent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import inventory, leftovers, options_schema as schema, packs
from custom_components.essensplaner.const import DOMAIN
from custom_components.essensplaner.economy import shopping_day_for
from custom_components.essensplaner.ingredients import CATEGORY_ORDER, ingredient_key
from custom_components.essensplaner.products import save_manual

FRIDGE = inventory.LOCATION_FRIDGE
FREEZER = inventory.LOCATION_FREEZER
MONDAY = date(2026, 11, 2)
TUESDAY = date(2026, 11, 3)
TODAY = date(2026, 11, 4)  # Wednesday
THURSDAY = date(2026, 11, 5)
FRIDAY = date(2026, 11, 6)
SATURDAY = date(2026, 11, 7)
SUNDAY = date(2026, 11, 8)
LUNCH = "mittagessen"
DINNER = "abendessen"
COMPONENT = Path(__file__).parent.parent / "custom_components" / DOMAIN


@pytest.fixture
def manager(setup_integration: MockConfigEntry) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **options: Any) -> None:
    """Options without a reload (the stock is kept in memory)."""
    merged = {**manager.entry.data, **manager.entry.options, **options}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))
    manager._invalidate_prices()


def _recipe(manager: Any, name: str, ingredients: str, **data: Any) -> dict[str, Any]:
    return manager.add_recipe(
        {"name": name, "servings": 2, "ingredients": ingredients, "tags": "Hauptgericht", **data}
    )


def _lasagne(manager: Any) -> dict[str, Any]:
    return _recipe(manager, "Lasagne Test", "500 g Hackfleisch\n250 g Lasagneplatten")


def _row(manager: Any, item_id: str) -> dict[str, Any] | None:
    return next((i for i in manager.inventory if i["id"] == item_id), None)


def _amount(manager: Any, item_id: str) -> float | None:
    row = _row(manager, item_id)
    return row["amount"] if row is not None else None


def _stock(manager: Any) -> dict[str, str]:
    """{name: "400 g" …} of the stock."""
    return {i["name"]: i["amount_text"] for i in inventory.view(manager)["items"]}


def _code(call: Any) -> str:
    with pytest.raises(ServiceValidationError) as err:
        call()
    return str(err.value.translation_key)


def _entry(manager: Any, day: date, meal: str = DINNER) -> dict[str, Any]:
    return manager.plan[day.isoformat()][meal]


def _view(manager: Any, day: date, meal: str = DINNER) -> dict[str, Any]:
    return manager.entry_view(day, meal, _entry(manager, day, meal))


def _go(freezer: Any, day: date, hour: int = 10) -> None:
    freezer.move_to(datetime.fromisoformat(f"{day.isoformat()}T{hour:02d}:00:00+01:00"))


async def _call(hass: HomeAssistant, service: str, **data: Any) -> Any:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True
    )


_IDS = itertools.count(1)


async def _ws(client: Any, msg_type: str, **data: Any) -> dict[str, Any]:
    await client.send_json({"id": next(_IDS), "type": f"{DOMAIN}/{msg_type}", **data})
    return await client.receive_json()


# ----------------------------------------------------------------------
# A) Cooked portions in the stock
# ----------------------------------------------------------------------


async def test_add_portions(hass: HomeAssistant, manager: Any) -> None:
    """Portions of the planned dish: their date, their texts (row, item text, group), an
    aisle of their own that no shopping list has; the same portions add up."""
    lasagne = _lasagne(manager)
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    row = leftovers.add_portions(manager, TODAY, DINNER, 2)
    assert (row["name"], row["amount"], row["unit"]) == ("Lasagne Test", 2.0, "Portion")
    assert (row["location"], row["best_before"]) == (FRIDGE, "2026-11-07")
    assert (row["amount_text"], row["category"]) == ("2 Portionen", "Reste & Gekochtes")
    assert row["dish"] == {"recipe_id": lasagne["id"], "title": "Lasagne Test"}
    assert inventory.item_text(_row(manager, row["id"])) == "2 Portionen Lasagne Test"
    assert leftovers.CATEGORY not in CATEGORY_ORDER  # no aisle of a store

    same = leftovers.add_portions(manager, TODAY, DINNER, "1.5", FRIDGE)
    assert same["id"] == row["id"] and same["amount_text"] == "3,5 Portionen"
    frozen = leftovers.add_portions(manager, TODAY, DINNER, 1, FREEZER)
    assert frozen["id"] != row["id"]
    assert (frozen["best_before"], frozen["amount_text"]) == ("2027-02-02", "1 Portion")
    groups = [g for g in inventory.view(manager)["groups"] if g["name"] == "Lasagne Test"]
    assert {g["qty_text"] for g in groups} == {"3,5 Portionen", "1 Portion"}
    assert {g["category"] for g in groups} == {leftovers.CATEGORY}

    # a dish nobody planned, by its title or its recipe
    soup = leftovers.add_portions(manager, TODAY, LUNCH, 1, title="Omas Suppe")
    assert soup["dish"] == {"recipe_id": None, "title": "Omas Suppe"}
    other = leftovers.add_portions(manager, TODAY, LUNCH, 1, recipe_id=lasagne["id"])
    assert other["id"] == row["id"]

    # stored and loaded again
    stored = json.loads(json.dumps(manager._data_to_store()["inventory"]))
    loaded = {i["id"]: i for i in inventory.load(stored)}
    assert loaded[row["id"]]["dish"] == row["dish"]
    assert (loaded[row["id"]]["amount"], loaded[row["id"]]["unit"]) == (4.5, "Portion")
    assert loaded[row["id"]]["category"] == leftovers.CATEGORY


async def test_add_portions_errors(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    add = leftovers.add_portions
    manager.plan_meal(TODAY, DINNER, _lasagne(manager))
    for wrong in (0, -1, "viele", None, float("nan"), float("inf"), 101):
        assert _code(lambda n=wrong: add(manager, TODAY, DINNER, n)) == "portions_invalid"
    assert _code(lambda: add(manager, TODAY, "brunch", 1)) == "invalid_meal"
    assert _code(lambda: add(manager, TODAY, LUNCH, 1)) == "meal_not_planned"
    assert (
        _code(lambda: add(manager, TODAY, DINNER, 1, inventory.LOCATION_PANTRY))
        == "inventory_location_invalid"
    )
    monkeypatch.setattr(inventory, "MAX_ITEMS", 0)
    assert _code(lambda: add(manager, TODAY, DINNER, 1)) == "inventory_full"
    assert manager.inventory == []
    assert "portions_put" not in _entry(manager, TODAY)


async def test_portions_are_no_ingredient(hass: HomeAssistant, manager: Any) -> None:
    """Cooked "Reis" is no rice for a recipe, no name for the ingredient search, and eaten
    without a plan by its number."""
    leftovers.add_portions(manager, TODAY, DINNER, 2, title="Reis")
    pan = _recipe(manager, "Reispfanne Test", "300 g Reis")
    manager.plan_meal(THURSDAY, DINNER, pan, servings=2)
    manager.generate_shopping_list(TODAY, 3)
    assert next(i for i in manager.shopping if i["name"] == "Reis")["summary"] == "300 g Reis"
    manager.mark_cooked(pan, THURSDAY, DINNER)
    assert _stock(manager) == {"Reis": "2 Portionen"}
    result = inventory.consume(manager, "Reis", 1, "Portion")
    assert result["used"] == [{"name": "Reis", "text": "1 Portion"}]
    assert _stock(manager) == {"Reis": "1 Portion"}
    result = inventory.consume(manager, "Reis", 3, "Portion")
    assert result["missing"] == "2 Portionen" and manager.inventory == []


async def test_portions_change_their_place(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """Into the freezer (or out of it) starts the date again, unless one is given; a new
    name keeps the aisle and the dish."""
    row = leftovers.add_portions(manager, TODAY, DINNER, 2, title="Gulasch")
    _go(freezer, FRIDAY)
    inventory.update(manager, row["id"], {"location": FREEZER})
    assert _row(manager, row["id"])["best_before"] == "2027-02-04"
    inventory.update(manager, row["id"], {"location": FRIDGE})
    assert _row(manager, row["id"])["best_before"] == "2026-11-09"
    inventory.update(manager, row["id"], {"location": FREEZER, "best_before": "2026-12-24"})
    assert _row(manager, row["id"])["best_before"] == "2026-12-24"
    inventory.update(manager, row["id"], {"name": "Omas Gulasch"})
    assert _row(manager, row["id"])["category"] == leftovers.CATEGORY
    assert _row(manager, row["id"])["dish"]["title"] in ("Gulasch", "Omas Gulasch")


async def test_plannable(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """What has to go first first, without planned portions and without spoiled ones."""
    frozen = leftovers.add_portions(manager, TODAY, DINNER, 4, FREEZER, title="Chili")
    late = leftovers.add_portions(manager, TODAY, DINNER, 1, title="Suppe")
    early = leftovers.add_portions(manager, TUESDAY, DINNER, 3, title="Auflauf")
    assert leftovers.plannable(manager)[0] == {
        "item_id": early["id"],
        "recipe_id": None,
        "title": "Auflauf",
        "portions": 3,
        "until": "2026-11-06",
        "frozen": False,
        "best_before": "2026-11-06",
        "location": FRIDGE,
    }
    order = [p["item_id"] for p in leftovers.plannable(manager)]
    assert order == [early["id"], late["id"], frozen["id"]]
    assert leftovers.plannable(manager)[2]["until"] is None
    # planned portions are taken, a slot that is planned anew gives them back
    manager.plan_from_stock(THURSDAY, DINNER, early["id"], 2)
    free = {p["title"]: p["portions"] for p in leftovers.plannable(manager)}
    assert free == {"Auflauf": 1, "Suppe": 1, "Chili": 4}
    skip = {(THURSDAY.isoformat(), DINNER)}
    assert leftovers.plannable(manager, skip=skip)[0]["portions"] == 3
    # not what is spoiled on the first day that is planned
    assert [p["title"] for p in leftovers.plannable(manager, SATURDAY)] == ["Suppe", "Chili"]
    assert [p["title"] for p in leftovers.plannable(manager, SUNDAY)] == ["Chili"]
    _go(freezer, SUNDAY)
    assert [p["title"] for p in leftovers.plannable(manager)] == ["Chili"]
    # an ordinary thing of the stock is none
    inventory.add(manager, "500 g Nudeln")
    assert len(leftovers.plannable(manager)) == 1


async def test_plan_from_stock(hass: HomeAssistant, manager: Any) -> None:
    """The entry: title, reason, no ingredients, no costs, counts as leftovers."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, DINNER, 3, recipe_id=lasagne["id"])
    manager.plan_meal(THURSDAY, DINNER, title="Pizza bestellen")
    view = manager.plan_from_stock(THURSDAY, DINNER, row["id"])
    assert view["replaced"] == "Pizza bestellen"
    assert view["recipe_id"] == lasagne["id"] and view["servings"] == 2
    assert view["title"].startswith("🍲") and "Lasagne Test" in view["title"]
    assert view["from_stock"] == {
        "item_id": row["id"],
        "title": "Lasagne Test",
        "frozen": False,
        "until": "2026-11-07",
        "hint": None,
        "left": 3,
    }
    entry = _entry(manager, THURSDAY)
    assert entry["from_stock"] == row["id"]
    assert manager.entry_ingredients(THURSDAY, DINNER, entry)[0] == []
    cost = manager.entry_cost(THURSDAY, DINNER, entry)
    assert cost is None or cost["total"] == 0
    assert manager.generate_shopping_list(THURSDAY, 1)["items"] == []
    # leftovers of these leftovers are the same row
    manager.plan_leftover(FRIDAY, LUNCH, THURSDAY, DINNER, servings=1)
    assert _entry(manager, FRIDAY, LUNCH)["from_stock"] == row["id"]
    assert leftovers.plannable(manager) == []


async def test_plan_from_stock_errors(hass: HomeAssistant, manager: Any) -> None:
    plan = manager.plan_from_stock
    row = leftovers.add_portions(manager, TODAY, DINNER, 1.5, title="Suppe")
    noodles = inventory.add(manager, "500 g Nudeln")
    assert _code(lambda: plan(THURSDAY, DINNER, "gibtsnicht")) == "inventory_item_not_found"
    assert _code(lambda: plan(THURSDAY, DINNER, noodles["id"])) == "inventory_item_not_found"
    assert _code(lambda: plan(THURSDAY, "brunch", row["id"])) == "invalid_meal"
    assert _code(lambda: plan(SUNDAY, DINNER, row["id"])) == "portions_expired"
    assert _code(lambda: plan(THURSDAY, DINNER, row["id"], 3)) == "portions_not_enough"
    assert manager.plan == {}
    assert plan(THURSDAY, DINNER, row["id"], 2)["servings"] == 2  # 1,5 for two plates
    assert _code(lambda: plan(FRIDAY, DINNER, row["id"])) == "portions_not_enough"


async def test_eaten_and_undone(hass: HomeAssistant, manager: Any) -> None:
    """Eaten: the portions leave their row, the recipe is not cooked again; "Nicht gekocht"
    puts them back – also into a row that is gone or was partly eaten since."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, LUNCH, 3, recipe_id=lasagne["id"])
    manager.plan_from_stock(TODAY, DINNER, row["id"], 2)
    manager.mark_cooked(None, TODAY, DINNER)
    assert _amount(manager, row["id"]) == 1.0
    assert (lasagne.get("cooked_count") or 0, lasagne.get("last_cooked")) == (0, None)
    manager.mark_cooked(None, TODAY, DINNER)  # twice: nothing more
    assert _amount(manager, row["id"]) == 1.0
    assert leftovers.plannable(manager)[0]["portions"] == 1

    # somebody ate the last one without a plan: the undo brings back what this meal took
    inventory.consume(manager, "Lasagne Test", 1, "Portion")
    assert _row(manager, row["id"]) is None
    assert _view(manager, TODAY)["from_stock"]["left"] is None
    result = manager.unmark_cooked(TODAY, DINNER)
    assert result["stock"] == "restored"
    assert _amount(manager, row["id"]) == 2.0
    assert _row(manager, row["id"])["dish"]["recipe_id"] == lasagne["id"]

    manager.mark_cooked(None, TODAY, DINNER)
    assert manager.inventory == []
    manager.unmark_cooked(TODAY, DINNER)
    assert _amount(manager, row["id"]) == 2.0


async def test_eaten_with_the_stock_option_off(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The option is about ingredients: portions always leave the stock."""
    row = leftovers.add_portions(manager, TODAY, LUNCH, 3, title="Suppe")
    _options(monkeypatch, manager, stock_from_cooking=False)
    manager.plan_from_stock(TODAY, DINNER, row["id"], 2)
    manager.mark_cooked(None, TODAY, DINNER)
    assert _amount(manager, row["id"]) == 1.0


async def test_nightly_job_eats_portions(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """The rollover: planned portions of yesterday are eaten, not cooked, and no question."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, LUNCH, 4, FREEZER, recipe_id=lasagne["id"])
    soup = leftovers.add_portions(manager, TODAY, LUNCH, 1, title="Suppe")
    manager.plan_from_stock(TODAY, DINNER, row["id"], 2)
    manager.plan_from_stock(TODAY, LUNCH, soup["id"], 1)
    _go(freezer, THURSDAY, 1)
    assert manager.async_auto_mark_cooked() == 0  # nothing was cooked
    assert _amount(manager, row["id"]) == 2.0
    assert _row(manager, soup["id"]) is None
    assert _entry(manager, TODAY)["auto_cooked"] is True
    assert (lasagne.get("cooked_count") or 0, lasagne.get("last_cooked")) == (0, None)
    assert leftovers.questions(manager) == []
    manager.unmark_cooked(TODAY, DINNER)
    assert _amount(manager, row["id"]) == 4.0
    manager.async_auto_mark_cooked()  # the "no" stays
    assert _amount(manager, row["id"]) == 4.0


async def test_undo_takes_the_portions_out(hass: HomeAssistant, manager: Any) -> None:
    """A meal that was not cooked after all left nothing over: its portions go, as far as
    they are there; what other meals put there stays."""
    lasagne = _lasagne(manager)
    inventory.add(manager, "1 kg Hackfleisch")
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    before = leftovers.add_portions(manager, TODAY, LUNCH, 1, recipe_id=lasagne["id"])
    recipe, row = leftovers.cooked_with_portions(manager, None, TODAY, DINNER, 2)
    assert recipe is lasagne and row["id"] == before["id"]
    assert _stock(manager) == {"Hackfleisch": "500 g", "Lasagne Test": "3 Portionen"}
    assert manager.unmark_cooked(TODAY, DINNER)["stock"] == "restored"
    assert _stock(manager) == {"Hackfleisch": "1 kg", "Lasagne Test": "1 Portion"}
    # partly eaten in between: never less than nothing
    leftovers.cooked_with_portions(manager, None, TODAY, DINNER, 2, FREEZER)
    inventory.consume(manager, "Lasagne Test", 2, "Portion")
    manager.unmark_cooked(TODAY, DINNER)
    assert "Lasagne Test" not in _stock(manager)
    assert "portions_put" not in _entry(manager, TODAY)


async def test_portions_gone_while_planned(hass: HomeAssistant, manager: Any) -> None:
    """The row is removed or used up elsewhere: coming meals become normal ones of their
    dish; today's stays a meal from the stock (that is how it was eaten)."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, LUNCH, 6, recipe_id=lasagne["id"])
    soup = leftovers.add_portions(manager, TODAY, LUNCH, 1, title="Omas Suppe")
    manager.plan_from_stock(TODAY, DINNER, row["id"], 2)
    manager.plan_from_stock(THURSDAY, DINNER, row["id"], 2)
    manager.plan_from_stock(FRIDAY, DINNER, row["id"], 2)
    manager.plan_from_stock(FRIDAY, LUNCH, soup["id"], 1)
    # two left: they are for the first two meals of the plan
    inventory.update(manager, row["id"], {"amount": 3})
    assert "from_stock" in _entry(manager, TODAY) and "from_stock" in _entry(manager, THURSDAY)
    assert "from_stock" not in _entry(manager, FRIDAY)
    inventory.remove(manager, row["id"])
    inventory.remove(manager, soup["id"])
    assert "from_stock" in _entry(manager, TODAY)
    assert "from_stock" not in _entry(manager, THURSDAY)
    view = _view(manager, THURSDAY)
    assert (view["title"], view["recipe_id"], view["from_stock"]) == (
        "Lasagne Test",
        lasagne["id"],
        None,
    )
    assert manager.entry_ingredients(THURSDAY, DINNER, _entry(manager, THURSDAY))[0]
    view = _view(manager, FRIDAY, LUNCH)
    assert (view["title"], view["recipe_id"], view["from_stock"]) == ("Omas Suppe", None, None)
    manager.mark_cooked(None, TODAY, DINNER)  # no crash, nothing cooked
    assert not lasagne.get("cooked_count")
    json.dumps(manager.export())


async def test_plan_changes_keep_or_drop_the_link(hass: HomeAssistant, manager: Any) -> None:
    """Moved it stays from the stock, the same dish edited keeps it, another dish and a
    copied week do not."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, LUNCH, 4, recipe_id=lasagne["id"])
    manager.plan_from_stock(THURSDAY, DINNER, row["id"], 2)
    manager.move_meal(THURSDAY, DINNER, FRIDAY, DINNER)
    assert _entry(manager, FRIDAY)["from_stock"] == row["id"]
    manager.plan_meal(FRIDAY, DINNER, lasagne, servings=1)
    assert _entry(manager, FRIDAY)["from_stock"] == row["id"]
    manager.copy_plan(FRIDAY, FRIDAY + timedelta(days=7), 1)
    assert "from_stock" not in _entry(manager, FRIDAY + timedelta(days=7))
    manager.plan_meal(FRIDAY, DINNER, title="Brotzeit")
    assert "from_stock" not in _entry(manager, FRIDAY)
    assert leftovers.plannable(manager)[0]["portions"] == 4
    manager.plan_from_stock(FRIDAY, DINNER, row["id"], 2)
    manager.remove_meal(FRIDAY, DINNER)
    assert leftovers.plannable(manager)[0]["portions"] == 4


async def test_frozen_portions(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """Thaw them the evening before; the freezer counts long after the fridge."""
    row = leftovers.add_portions(manager, TODAY, DINNER, 2, FREEZER, title="Chili")
    in_three_weeks = TODAY + timedelta(days=21)
    view = manager.plan_from_stock(in_three_weeks, DINNER, row["id"])
    assert view["from_stock"]["frozen"] is True
    assert view["from_stock"]["hint"] == "❄️ am Vorabend auftauen"
    hints = manager.export()["kitchen_hints"]
    assert hints == {f"{in_three_weeks.isoformat()}|{DINNER}": ["❄️ am Vorabend auftauen"]}
    _go(freezer, in_three_weeks)
    assert _view(manager, in_three_weeks)["from_stock"]["left"] == 2
    manager.mark_cooked(None, in_three_weeks, DINNER)
    assert _view(manager, in_three_weeks)["from_stock"]["hint"] is None
    assert manager.inventory == []


# ----------------------------------------------------------------------
# B) "Gestern gekocht?"
# ----------------------------------------------------------------------


async def test_questions(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch, freezer: Any
) -> None:
    """Planned recipes of the last two days nobody confirmed – auto or open; no leftovers,
    no free text, nothing older."""
    lasagne = _lasagne(manager)
    soup = _recipe(manager, "Linsensuppe Test", "250 g Linsen")
    manager.plan_meal(MONDAY, DINNER, soup)
    manager.plan_meal(TODAY, LUNCH, soup)
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    manager.plan_leftover(THURSDAY, LUNCH, TODAY, DINNER)
    manager.plan_meal(THURSDAY, DINNER, title="Essen bei Oma")
    assert [q["date"] for q in leftovers.questions(manager)] == ["2026-11-02"]
    _go(freezer, FRIDAY, 9)
    found = leftovers.questions(manager)
    assert found[1] == {
        "date": "2026-11-04",
        "meal": DINNER,
        "meal_label": "Abendessen",
        "weekday": "Mittwoch",
        "title": "Lasagne Test",
        "recipe_id": lasagne["id"],
        "servings": 2,
        "state": "open",
    }
    assert [(q["title"], q["state"]) for q in found] == [
        ("Linsensuppe Test", "open"),
        ("Lasagne Test", "open"),
    ]
    manager.async_auto_mark_cooked()
    assert {q["state"] for q in leftovers.questions(manager)} == {"auto"}
    assert manager.export()["cooked_questions"] == leftovers.questions(manager)
    # confirmed / not cooked: no question any more
    manager.mark_cooked(None, TODAY, DINNER)
    manager.unmark_cooked(TODAY, LUNCH)
    assert leftovers.questions(manager) == []


async def test_answer_yes_and_no(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    lasagne = _lasagne(manager)
    inventory.add(manager, "1 kg Hackfleisch")
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    _go(freezer, THURSDAY, 9)
    manager.async_auto_mark_cooked()
    assert (_stock(manager), lasagne["cooked_count"]) == ({"Hackfleisch": "500 g"}, 1)

    result = leftovers.cooked_answer(manager, TODAY, DINNER, "yes", portions=2)
    assert result["item"]["amount_text"] == "2 Portionen"
    assert result["item"]["best_before"] == "2026-11-07"  # from the cooking day on
    assert (result["stock"], result["moved"], result["questions"]) == (None, None, [])
    assert result["entry"]["cooked"] is True and lasagne["cooked_count"] == 1
    assert "auto_cooked" not in _entry(manager, TODAY)
    assert _stock(manager) == {"Hackfleisch": "500 g", "Lasagne Test": "2 Portionen"}

    result = leftovers.cooked_answer(manager, TODAY, DINNER, "no")
    assert (result["stock"], result["entry"]["cooked"]) == ("restored", False)
    assert _stock(manager) == {"Hackfleisch": "1 kg"}
    assert (lasagne["cooked_count"], lasagne["last_cooked"]) == (0, None)
    assert (
        _code(lambda: leftovers.cooked_answer(manager, TODAY, LUNCH, "yes")) == "meal_not_planned"
    )


async def test_answer_move(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """Moved to a free slot – by default the same meal on the next free day; the meal there
    is open again."""
    answer = leftovers.cooked_answer
    lasagne = _lasagne(manager)
    inventory.add(manager, "1 kg Hackfleisch")
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    manager.plan_meal(THURSDAY, DINNER, title="Brotzeit")
    _go(freezer, THURSDAY, 9)
    manager.async_auto_mark_cooked()
    # nothing changes when the slot is no good
    assert _code(lambda: answer(manager, TODAY, DINNER, "move", THURSDAY)) == "meal_slot_taken"
    assert _code(lambda: answer(manager, TODAY, DINNER, "move", TUESDAY)) == "move_to_past"
    assert _code(lambda: answer(manager, TODAY, DINNER, "move", FRIDAY, "brunch")) == (
        "invalid_meal"
    )
    assert _entry(manager, TODAY)["auto_cooked"] is True

    result = answer(manager, TODAY, DINNER, "move")
    assert result["entry"] is None and result["stock"] == "restored"
    assert DINNER not in manager.plan.get(TODAY.isoformat(), {})
    moved = _entry(manager, FRIDAY)
    assert moved["recipe_id"] == lasagne["id"]
    assert not moved.get("cooked") and not moved.get("not_cooked")
    assert _stock(manager) == {"Hackfleisch": "1 kg"} and lasagne["cooked_count"] == 0

    for offset in range(leftovers.MOVE_DAYS):
        manager.plan_meal(THURSDAY + timedelta(days=offset), LUNCH, title="Brotzeit")
    manager.plan_meal(TODAY, LUNCH, lasagne)
    assert _code(lambda: answer(manager, TODAY, LUNCH, "move")) == "no_free_slot"
    result = answer(manager, TODAY, LUNCH, "move", SATURDAY, DINNER)
    assert _entry(manager, SATURDAY)["recipe_id"] == lasagne["id"]


async def test_websockets(
    hass: HomeAssistant, manager: Any, hass_ws_client: Any, freezer: Any
) -> None:
    """The three commands: results, errors in German, never "id" as a field of ours."""
    lasagne = _lasagne(manager)
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    client = await hass_ws_client(hass)
    slot = {"date": "2026-11-04", "meal": DINNER}
    result = await _ws(client, "portions_add", **slot, portions=3, location=FREEZER)
    assert result["success"], result
    item = result["result"]["item"]
    assert item["amount_text"] == "3 Portionen"
    assert result["result"]["portions"][0]["portions"] == 3
    bad = await _ws(client, "portions_add", **slot, portions=0)
    assert not bad["success"] and "Portion" in bad["error"]["message"]

    planned = {"date": "2026-11-05", "meal": DINNER, "item_id": item["id"]}
    result = await _ws(client, "plan_from_stock", **planned, servings=2)
    assert result["result"]["entry"]["from_stock"]["item_id"] == item["id"]
    assert result["result"]["portions"][0]["portions"] == 1
    bad = await _ws(client, "plan_from_stock", **planned, servings=4)
    assert not bad["success"] and "Lasagne Test" in bad["error"]["message"]

    _go(freezer, THURSDAY, 9)
    result = await _ws(client, "cooked_answer", **slot, answer="yes", portions=1, location=FRIDGE)
    assert result["success"], result
    assert result["result"]["item"]["location"] == FRIDGE
    assert result["result"]["questions"] == []
    bad = await _ws(client, "cooked_answer", **slot, answer="vielleicht")
    assert not bad["success"]
    result = await _ws(client, "cooked_answer", **slot, answer="move", to_date="2026-11-06")
    assert result["result"]["moved"] and _entry(manager, FRIDAY)["recipe_id"] == lasagne["id"]

    exported = manager.export()
    assert exported["portions"] == leftovers.plannable(manager)
    assert {"cooked_questions", "portions", "kitchen_hints"} <= set(exported)
    json.dumps(exported)


async def test_service_and_voice(hass: HomeAssistant, manager: Any) -> None:
    """mark_cooked with what is left over, and "nicht gekocht"."""
    lasagne = _lasagne(manager)
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    slot = {"date": "2026-11-04", "meal": DINNER}
    result = await _call(
        hass, "mark_cooked", **slot, leftover_portions=2, leftover_location=FREEZER
    )
    assert result["portions"]["amount_text"] == "2 Portionen"
    assert result["portions"]["location"] == FREEZER
    assert _entry(manager, TODAY)["cooked"] is True and lasagne["cooked_count"] == 1
    result = await _call(hass, "mark_cooked", **slot, cooked=False)
    assert result["entry"]["cooked"] is False
    assert (manager.inventory, lasagne["cooked_count"]) == ([], 0)
    with pytest.raises(ServiceValidationError):
        await _call(hass, "mark_cooked", date="2026-11-09", meal=DINNER, cooked=False)

    response = await intent.async_handle(
        hass,
        "test",
        "essensplaner_mark_cooked",
        {"recipe": {"value": "Lasagne Test"}, "leftover_portions": {"value": 1}},
        language="de",
    )
    assert "1 Portion" in response.speech["plain"]["speech"]
    assert _stock(manager) == {"Lasagne Test": "1 Portion"}


async def test_auto_plan_leaves_portions_alone(hass: HomeAssistant, manager: Any) -> None:
    """Planning a week around a meal from the stock: it stays, costs nothing, no crash."""
    row = leftovers.add_portions(manager, TODAY, LUNCH, 2, title="Gulasch")
    manager.plan_from_stock(THURSDAY, DINNER, row["id"], 2)
    manager.auto_plan(TODAY, 5, [LUNCH, DINNER])
    assert _entry(manager, THURSDAY)["from_stock"] == row["id"]
    assert len(manager.plan) >= 4
    json.dumps(manager.export())


# ----------------------------------------------------------------------
# C) The rest kitchen
# ----------------------------------------------------------------------


def _starter() -> dict[str, dict[str, Any]]:
    data = json.loads((COMPONENT / "starter_recipes.json").read_text(encoding="utf-8"))
    recipes = data["recipes"] if isinstance(data, dict) else data
    return {r["name"]: r for r in recipes}


async def test_kitchen_rules_on_the_starter_recipes(hass: HomeAssistant, manager: Any) -> None:
    """The rules know the bundled recipes: what a dish leaves over and what it is made of –
    without sweet rice, raw potatoes of a gratin or the dish itself."""
    by_name = {r["name"]: r for r in manager.recipes.values()}
    assert set(_starter()) <= set(by_name)

    def bases(kind: Any, name: str) -> frozenset[str]:
        found = [r for n, r in by_name.items() if name in n]
        assert found, name
        return frozenset().union(*(kind(r) for r in found))

    for name in ("Rinderrouladen", "Hackbraten", "Königsberger Klopse"):
        assert "kartoffeln" in bases(leftovers.gives, name), name
    for name in ("Bratkartoffeln", "Bauernfrühstück"):
        assert "kartoffeln" in bases(leftovers.wants, name), name
    assert "reis" in bases(leftovers.wants, "Gebratener Reis")
    assert "brot" in bases(leftovers.wants, "Arme Ritter")
    assert "haehnchen" in bases(leftovers.gives, "Hähnchenschenkel")
    # no false friends
    for name in ("Milchreis", "Risotto", "Paella"):
        assert "reis" not in bases(leftovers.gives, name), name
        assert "reis" not in bases(leftovers.wants, name), name
    for name in ("Kartoffelgratin", "Kartoffelsuppe"):
        assert "kartoffeln" not in bases(leftovers.gives, name), name
        assert "kartoffeln" not in bases(leftovers.wants, name), name
    # nothing gives what it wants, and hints are rare (a week is not full of them)
    pairs = 0
    recipes = [by_name[n] for n in _starter()]
    for recipe in recipes:
        assert not leftovers.gives(recipe) & leftovers.wants(recipe), recipe["name"]
    for a, b in itertools.permutations(recipes, 2):
        pairs += leftovers.pair_hint(a, b, "Donnerstag") is not None
    assert 50 < pairs < 0.01 * len(recipes) ** 2


async def test_pair_hint(hass: HomeAssistant, manager: Any) -> None:
    cooked = _recipe(
        manager,
        "Bratwurst mit Salzkartoffeln",
        "600 g Kartoffeln\n4 Bratwürste",
        instructions="Kartoffeln schälen und in Salzwasser kochen.\nBratwürste braten.",
    )
    fried = _recipe(
        manager,
        "Bratkartoffeln mit Speck",
        "600 g Kartoffeln\n100 g Speck",
        instructions="Gekochte Kartoffeln in Scheiben braten.",
    )
    hint = leftovers.pair_hint(cooked, fried, "Donnerstag")
    assert hint == "🥔 Koch gleich mehr Kartoffeln für Donnerstag (Bratkartoffeln mit Speck)"
    assert leftovers.pair_hint(fried, cooked, "Donnerstag") is None
    assert leftovers.pair_hint(cooked, cooked, "Donnerstag") is None
    # an edited recipe is read again (the cache goes by its change)
    assert "kartoffeln" in leftovers.gives(cooked)
    changed = {**cooked, "ingredients": [], "name": "Bratwurst", "updated": "2026-11-05T00:00:00"}
    assert "kartoffeln" not in leftovers.gives(changed)

    # one or two days apart, still to cook, and only on the earlier meal
    manager.plan_meal(THURSDAY, DINNER, cooked)
    manager.plan_meal(SATURDAY, DINNER, fried)
    expected = "🥔 Koch gleich mehr Kartoffeln für Samstag (Bratkartoffeln mit Speck)"
    assert leftovers.plan_hints(manager, TODAY, 7) == {f"2026-11-05|{DINNER}": [expected]}
    assert manager.export()["kitchen_hints"] == {f"2026-11-05|{DINNER}": [expected]}
    manager.move_meal(SATURDAY, DINNER, SUNDAY, DINNER)
    assert leftovers.plan_hints(manager, TODAY, 7) == {}
    manager.move_meal(SUNDAY, DINNER, FRIDAY, DINNER)
    assert leftovers.plan_hints(manager, TODAY, 7)
    manager.mark_cooked(cooked, THURSDAY, DINNER)
    assert leftovers.plan_hints(manager, TODAY, 7) == {}
    assert leftovers.plan_hints(manager, TODAY, 0) == {}


# ----------------------------------------------------------------------
# D) Whole packs into the stock
# ----------------------------------------------------------------------


def _item(manager: Any, name: str) -> dict[str, Any]:
    return next(i for i in manager.shopping if i["name"] == name)


def _tick(manager: Any, name: str, done: bool = True) -> dict[str, Any]:
    item = _item(manager, name)
    manager.shopping_update(item["uid"], status="completed" if done else "needs_action")
    return item


async def test_whole_packs_of_an_offer(hass: HomeAssistant, manager: Any) -> None:
    """400 g of a 500 g offer: 500 g are at home – and out again when it is unticked."""
    pan = _recipe(manager, "Hackpfanne Test", "400 g Hackfleisch\n600 g Reis\n30 g Quinoa")
    manager.add_offer("Hackfleisch", "Lidl", 2.49, "500 g", TODAY, SATURDAY)
    manager.set_price("Reis", 1.99, 500, "g")
    manager.plan_meal(THURSDAY, DINNER, pan, servings=2)
    manager.generate_shopping_list(TODAY, 3)
    assert _item(manager, "Hackfleisch")["offer"]
    item = _tick(manager, "Hackfleisch")
    assert (item["stocked"]["amount"], item["stocked"]["unit"]) == (500.0, "g")
    assert _stock(manager) == {"Hackfleisch": "500 g"}
    row = next(i for i in manager.inventory if i["name"] == "Hackfleisch")
    assert row["pack"] == 500.0
    _tick(manager, "Hackfleisch", False)
    assert manager.inventory == []
    # an own price: two packs of 500 g for 600 g
    _tick(manager, "Reis")
    assert _stock(manager) == {"Reis": "1 kg"}
    # an estimate says nothing about a pack: the amount itself
    assert packs.real_pack_of(manager, _item(manager, "Quinoa")) is None
    _tick(manager, "Quinoa")
    assert _stock(manager) == {"Reis": "1 kg", "Quinoa": "30 g"}
    # the list again: what was bought stays bought, the rest is no new purchase
    manager.generate_shopping_list(TODAY, 3)
    assert _item(manager, "Reis")["status"] == "completed"
    assert _stock(manager)["Reis"] == "1 kg"
    _tick(manager, "Reis", False)
    assert "Reis" not in _stock(manager)


async def test_unticked_after_a_part_was_used(hass: HomeAssistant, manager: Any) -> None:
    pan = _recipe(manager, "Reispfanne Test", "300 g Reis")
    manager.set_price("Reis", 1.99, 500, "g")
    inventory.add(manager, "50 g Reis")
    manager.plan_meal(TODAY, DINNER, pan, servings=2)
    manager.generate_shopping_list(TODAY, 1)
    item = _tick(manager, "Reis")
    assert item["stocked"]["amount"] == 500.0
    assert _stock(manager) == {"Reis": "550 g"}
    manager.mark_cooked(pan, TODAY, DINNER)
    assert _stock(manager) == {"Reis": "250 g"}
    _tick(manager, "Reis", False)  # as far as it is there
    assert manager.inventory == []


async def test_no_whole_packs(hass: HomeAssistant, manager: Any) -> None:
    """A price per kilo, a count by hand, loose produce and an item added by hand keep the
    amount they say; a linked product keeps its own pack."""
    stew = _recipe(
        manager, "Eintopf Test", "400 g Hackfleisch\n100 g Karotten\n250 g Linsen\n300 g Reis"
    )
    manager.set_price("Hackfleisch", 8.99, 1000, "g")
    manager.set_price("Karotten", 1.29, 1000, "g")
    manager.set_price("Linsen", 1.49, 500, "g")
    manager.set_price("Reis", 1.99, 500, "g")
    manager.plan_meal(TODAY, DINNER, stew, servings=2)
    manager.generate_shopping_list(TODAY, 1)
    for name in ("Hackfleisch", "Karotten"):
        assert packs.real_pack_of(manager, _item(manager, name)) is None, name
    assert packs.real_pack_of(manager, _item(manager, "Linsen")) == ((500.0, "g"), 1)
    manager.shopping_set_count(_item(manager, "Linsen")["uid"], 2)
    assert packs.real_pack_of(manager, _item(manager, "Linsen")) is None
    for name in ("Hackfleisch", "Karotten", "Linsen"):
        _tick(manager, name)
    assert _stock(manager) == {"Hackfleisch": "400 g", "Karotten": "100 g", "Linsen": "500 g"}

    product = save_manual(
        manager, {"store": "Aldi Süd", "name": "Reis", "pack": "1 kg", "price": 1.79}
    )
    manager.shopping_set_product(_item(manager, "Reis")["uid"], product["id"])
    assert _tick(manager, "Reis")["stocked"]["amount"] == 1000.0

    manager.set_price("Mehl", 0.89, 1000, "g")
    flour = manager.shopping_add("300 g Mehl")
    assert packs.real_pack_of(manager, flour) is None
    manager.shopping_update(flour["uid"], status="completed")
    assert _stock(manager)["Mehl"] == "300 g"


# ----------------------------------------------------------------------
# E) Shopping days
# ----------------------------------------------------------------------


def test_shopping_days_option() -> None:
    """The setting next to the cooking days: empty by default (as before), any choice."""
    keys = [f.key for f in schema.FIELDS]
    field = schema.FIELD_MAP["shopping_days"]
    assert keys.index("shopping_days") == keys.index("cook_days") + 1
    assert field.section == schema.FIELD_MAP["cook_days"].section
    assert schema.default_values()["shopping_days"] == []
    assert schema.validate({"shopping_days": []}) == ({"shopping_days": []}, {})
    assert schema.validate({"shopping_days": ["wed", "sat"]}) == (
        {"shopping_days": ["wed", "sat"]},
        {},
    )
    assert schema.validate({"shopping_days": ["heute"]})[1] == {"shopping_days": "invalid_choice"}
    assert schema.current_values({"shopping_days": ["sat", "x"]})["shopping_days"] == ["sat"]


async def test_shopping_day_for(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch, freezer: Any
) -> None:
    """The last shopping day on or before a cooking day, never before today."""
    assert manager.shopping_days == frozenset()
    for day in (TODAY, THURSDAY, SUNDAY):
        assert shopping_day_for(manager, day) == day
    _options(monkeypatch, manager, shopping_days=["tue", "sat"])
    assert manager.shopping_days == {1, 5}
    expected = {
        TODAY: TODAY,
        THURSDAY: TODAY,  # Tuesday is over: somebody has to go today
        FRIDAY: TODAY,
        SATURDAY: SATURDAY,
        SUNDAY: SATURDAY,
        date(2026, 11, 9): SATURDAY,
        date(2026, 11, 10): date(2026, 11, 10),
        date(2026, 11, 13): date(2026, 11, 10),
        date(2026, 11, 14): date(2026, 11, 14),
        MONDAY: date(2026, 10, 31),  # past: the shopping day it had
    }
    assert {day: shopping_day_for(manager, day) for day in expected} == expected
    _go(freezer, date(2026, 11, 10))
    assert shopping_day_for(manager, date(2026, 11, 13)) == date(2026, 11, 10)
    # what does not keep is not bought that early
    assert manager.buy_day("Hackfleisch", date(2026, 11, 11)) == date(2026, 11, 10)
    assert manager.buy_day("Hackfleisch", date(2026, 11, 13)) is None
    assert manager.buy_day("Reis", date(2026, 11, 13)) == date(2026, 11, 10)
    _options(monkeypatch, manager, shopping_days="sat")  # no list: as if empty
    assert manager.shopping_days == frozenset()


async def test_offers_of_the_shopping_day(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch, freezer: Any
) -> None:
    """An offer counts for a meal when it is valid on the shopping day before it and the
    food keeps until then – also in the cached costs."""
    monday = date(2026, 11, 9)
    rice = _recipe(manager, "Reis Test", "500 g Reis")
    mince = _recipe(manager, "Hack Test", "500 g Hackfleisch")
    for name in ("Reis", "Hackfleisch"):
        manager.set_price(name, 4.00, 500, "g")
        manager.add_offer(name, "Lidl", 2.00, "500 g", SATURDAY, SATURDAY)

    def costs(recipe: dict[str, Any]) -> list[float]:
        days = (FRIDAY, SATURDAY, SUNDAY, monday, date(2026, 11, 10))
        return [manager.recipe_cost(recipe, 2, day)["total"] for day in days]

    # any day: bought up to three days before the meal
    assert costs(rice) == costs(mince) == [4.0, 2.0, 2.0, 2.0, 2.0]
    _options(monkeypatch, manager, shopping_days=["wed", "sat"])
    assert costs(rice) == [4.0, 2.0, 2.0, 2.0, 2.0]
    assert costs(mince) == [4.0, 2.0, 2.0, 4.0, 4.0]  # one day in the fridge
    assert costs(mince) == [4.0, 2.0, 2.0, 4.0, 4.0]  # from the cache
    _options(monkeypatch, manager, shopping_days=["mon", "fri"])
    assert costs(rice) == [4.0, 4.0, 4.0, 4.0, 4.0]
    # the days go on: the key of the cache is the shopping day, not the cooking day alone
    _options(monkeypatch, manager, shopping_days=["wed"])
    assert manager.recipe_cost(rice, 2, monday)["total"] == 4.0
    _go(freezer, SATURDAY)  # no Wednesday until Monday any more: today
    assert manager.recipe_cost(rice, 2, monday)["total"] == 2.0
    # a new offer clears what was remembered
    manager.add_offer("Reis", "Lidl", 1.00, "500 g", SATURDAY, SATURDAY)
    assert manager.recipe_cost(rice, 2, monday)["total"] == 1.0
    assert sorted(o["price"] for o in manager.offers_for("Reis", monday)) == [1.0, 2.0]


async def test_shopping_list_of_the_shopping_day(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list prices each item for the shopping day of its first cooking day."""
    dish = _recipe(manager, "Hackreis Test", "500 g Reis\n500 g Hackfleisch")
    noodles = _recipe(manager, "Nudeln Test", "500 g Nudeln")
    for name in ("Reis", "Hackfleisch", "Nudeln"):
        manager.set_price(name, 4.00, 500, "g")
        manager.add_offer(name, "Lidl", 2.00, "500 g", SATURDAY, SATURDAY)
    manager.plan_meal(THURSDAY, DINNER, noodles, servings=2)
    manager.plan_meal(date(2026, 11, 9), DINNER, dish, servings=2)
    manager.plan_meal(date(2026, 11, 10), DINNER, noodles, servings=2)

    manager.generate_shopping_list(TODAY, 7)
    assert all("cook_day" not in i for i in manager.shopping)

    _options(monkeypatch, manager, shopping_days=["wed", "sat"])
    manager.generate_shopping_list(TODAY, 7)
    items = {i["name"]: i for i in manager.shopping}
    assert {n: i["cook_day"] for n, i in items.items()} == {
        "Reis": "2026-11-09",
        "Hackfleisch": "2026-11-09",
        "Nudeln": "2026-11-05",  # its first meal
    }
    assert (items["Reis"]["price"], bool(items["Reis"]["offer"])) == (2.0, True)
    # mince of Saturday is not good on Monday, the noodles are needed before Saturday
    assert (items["Hackfleisch"]["price"], items["Hackfleisch"].get("offer")) == (4.0, None)
    assert (items["Nudeln"]["price"], items["Nudeln"].get("offer")) == (8.0, None)
    assert manager.item_buy_day(items["Reis"], TODAY) == (SATURDAY, True)
    assert manager.item_buy_day(items["Hackfleisch"], TODAY) == (SATURDAY, False)
    assert manager.item_buy_day({"name": "Reis"}, TODAY) == (TODAY, True)
    json.dumps(manager.export())


async def test_store_prices_of_the_shopping_day(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """price_at() (the store split, the comparison) and the product database: the same."""
    item = {
        "name": "Hackfleisch",
        "key": "hackfleisch",
        "category": "Fleisch & Fisch",
        "amounts": {"g": 500.0},
        "source": "plan",
    }
    manager.set_price("Hackfleisch", 4.00, 500, "g", store="Lidl")
    manager.add_offer("Hackfleisch", "Lidl", 2.00, "500 g", SATURDAY, SATURDAY)

    def price(**extra: Any) -> float:
        return manager.price_at({**item, **extra}, "lidl", None, TODAY)["price"]

    assert price() == 4.0  # the offer starts on Saturday
    assert price(cook_day="2026-11-08") == 4.0  # without shopping days nothing changes
    _options(monkeypatch, manager, shopping_days=["sat"])
    assert price() == 4.0
    assert price(cook_day="2026-11-08") == 2.0
    assert price(cook_day="2026-11-10") == 4.0
    assert price(cook_day="2026-11-02") == 4.0  # an old list: today
    # the day itself (a price comparison "heute")
    assert (
        manager.price_at({**item, "cook_day": "2026-11-08"}, "lidl", None, TODAY, 0)["price"] == 4.0
    )


# ----------------------------------------------------------------------
# "Noch gut?" and the panel
# ----------------------------------------------------------------------


async def test_still_good_counts_again(
    hass: HomeAssistant, manager: Any, hass_ws_client: Any
) -> None:
    """Meat nobody noted a date for stops counting; "👍 Ja" brings it back for some days."""
    row = inventory.add(manager, "Hackfleisch", 400, "g", location=FRIDGE)
    row["added"] = row["updated"] = "2026-10-24T17:00:00+02:00"
    group = next(g for g in inventory.view(manager)["groups"] if g["name"] == "Hackfleisch")
    assert group["check"] and group["unusable"] == 1
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/inventory_still_good", "ids": [row["id"]]})
    answer = await client.receive_json()
    assert answer["success"], answer
    group = next(g for g in answer["result"]["inventory"]["groups"] if g["name"] == "Hackfleisch")
    assert not group["check"] and group["unusable"] == 0
    assert inventory.usable(row, THURSDAY)
    await client.send_json_auto_id({"type": f"{DOMAIN}/inventory_still_good", "ids": ["gone"]})
    assert (await client.receive_json())["error"]["code"] == "inventory_item_not_found"


@pytest.mark.parametrize(
    ("stock", "needed", "same"),
    [
        ("veganes Hack", "Hackfleisch", False),
        ("Veggie-Hack", "Rinderhackfleisch", False),
        ("vegane Sahne", "Schlagsahne", False),
        ("veganes Hack", "Veggie-Hack", True),
        ("Rinderhackfleisch", "Hackfleisch", True),
        ("laktosefreie Milch", "Milch", True),
    ],
)
def test_plant_based_food_is_another_thing(stock: str, needed: str, same: bool) -> None:
    """Vegan mince in the freezer does not replace the real one, nor the other way round."""
    keys = ingredient_key(stock), ingredient_key(needed)
    assert inventory.same_thing(*keys) is same
    assert inventory.same_thing(*reversed(keys)) is same


def test_panel_asks_and_answers() -> None:
    """The panel uses the commands of cooked portions, trials and spoiled food."""
    panel = (COMPONENT / "frontend" / "essensplaner-panel.js").read_text(encoding="utf-8")
    for needle in (
        '"cooked_answer"',
        '"trial_keep" : "trial_drop"',
        '"plan_from_stock"',
        '"recipe_variant"',
        '"inventory_still_good"',
        "cooked_questions",
        "trial_questions",
        "kitchen_hints",
        "Es ist was übrig",
        "Ins Rezeptbuch",
        "Fertig im Vorrat",
    ):
        assert needle in panel, needle
