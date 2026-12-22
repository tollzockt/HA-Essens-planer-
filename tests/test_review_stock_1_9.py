"""Findings of the stock and leftovers review of 1.9.0, each as it was reproduced.
(Wednesday 2026-11-04, 10:00; fictional data only.)"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import inventory, leftovers, planner, variants
from tests.test_leftovers_1_9 import (
    DINNER,
    FREEZER,
    FRIDAY,
    FRIDGE,
    LUNCH,
    SATURDAY,
    SUNDAY,
    THURSDAY,
    TODAY,
    _code,
    _entry,
    _go,
    _lasagne,
    _options,
    _recipe,
    _stock,
    _view,
)


@pytest.fixture
def manager(setup_integration: MockConfigEntry) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _list(manager: Any, days: int = 6) -> dict[str, str]:
    """{summary: status} of a new shopping list."""
    manager.generate_shopping_list(TODAY, days)
    return {i["summary"]: i["status"] for i in manager.shopping}


def _tick_all(manager: Any) -> None:
    for item in list(manager.shopping):
        manager.shopping_update(item["uid"], status="completed")


async def test_leftovers_of_a_meal_that_was_not_cooked(
    hass: HomeAssistant,
    manager: Any,
    freezer: Any,
) -> None:
    """There is nothing left of it: the next day's meal has to be cooked and bought."""
    lasagne = _lasagne(manager)
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    manager.plan_leftover(THURSDAY, DINNER, TODAY, DINNER)
    assert _entry(manager, THURSDAY).get("leftover_of")
    _go(freezer, THURSDAY)
    manager.unmark_cooked(TODAY, DINNER)
    assert "leftover_of" not in _entry(manager, THURSDAY)
    assert _view(manager, THURSDAY)["title"] == "Lasagne Test"
    manager.generate_shopping_list(THURSDAY, 3)
    assert "500 g Hackfleisch" in {i["summary"] for i in manager.shopping}


async def test_portions_are_no_ingredient(hass: HomeAssistant, manager: Any) -> None:
    """ "Das Hackfleisch ist leer" takes the mince, not the Tacos with it."""
    tacos = manager.get_recipe_by_name("Tacos mit Hackfleisch")
    row = leftovers.add_portions(manager, TODAY, DINNER, 2, FREEZER, recipe_id=tacos["id"])
    inventory.add(manager, "500 g Rinderhackfleisch")
    assert [i["name"] for i in inventory.find_all(manager, "Hackfleisch")] == ["Rinderhackfleisch"]
    assert [i["name"] for i in inventory.clear(manager, "Hackfleisch")] == ["Rinderhackfleisch"]
    assert _code(lambda: inventory.clear(manager, "Hackfleisch")) == "inventory_item_not_found"
    assert inventory.overview(manager, "Hackfleisch")["count"] == 0
    assert list(_stock(manager)) == ["Tacos mit Hackfleisch"]
    # by the name of the dish they are found – unless that is something recipes need
    assert inventory.find(manager, "Tacos")["id"] == row["id"]
    pasta = _recipe(manager, "Spaghetti mit Pesto", "250 g Spaghetti\n1 Glas Pesto")
    leftovers.add_portions(manager, TODAY, DINNER, 1, recipe_id=pasta["id"])
    assert inventory.find(manager, "Spaghetti") is None
    assert inventory.find(manager, "Spaghetti mit Pesto") is not None
    assert inventory.consume(manager, "1 Portion Tacos")["missing"] is None
    assert _stock(manager)["Tacos mit Hackfleisch"] == "1 Portion"


@pytest.mark.parametrize("change", ["second_meal", "more_servings"])
async def test_missing_on_top_is_not_ticked_off(
    hass: HomeAssistant,
    manager: Any,
    change: str,
) -> None:
    """500 g are bought, 1 kg is needed: the other 500 g are open."""
    lasagne = _lasagne(manager)
    manager.plan_meal(THURSDAY, DINNER, lasagne, servings=2)
    assert _list(manager)["500 g Hackfleisch"] == "needs_action"
    _tick_all(manager)
    assert _list(manager)["500 g Hackfleisch"] == "completed"
    if change == "second_meal":
        manager.plan_meal(FRIDAY, DINNER, lasagne, servings=2)
    else:
        manager.plan_meal(THURSDAY, DINNER, lasagne, servings=4)
    assert _list(manager)["500 g Hackfleisch"] == "needs_action"
    # bought, too: nothing is open any more
    _tick_all(manager)
    assert set(_list(manager).values()) <= {"completed"}


async def test_bought_food_that_is_gone_is_bought_again(
    hass: HomeAssistant,
    manager: Any,
) -> None:
    """Thrown away, partly eaten or off before the meal – not when nothing changed."""
    onions = _recipe(manager, "Zwiebelkuchen Test", "3 Zwiebeln\n500 g Hackfleisch")
    manager.plan_meal(SATURDAY, DINNER, onions, servings=2)
    _list(manager)
    _tick_all(manager)
    assert set(_list(manager).values()) == {"completed"}
    mince = next(i for i in manager.inventory if i["name"] == "Hackfleisch")
    amount = mince["amount"]
    mince["best_before"] = FRIDAY.isoformat()  # not good on Saturday
    assert _list(manager)["500 g Hackfleisch"] == "needs_action"
    _tick_all(manager)
    assert set(_list(manager).values()) == {"completed"}
    fresh = next(
        i
        for i in manager.inventory
        if i["name"] == "Hackfleisch" and i.get("best_before") != FRIDAY.isoformat()
    )
    assert fresh["amount"] == amount
    inventory.update(manager, fresh["id"], {"amount": 200})
    assert _list(manager).get("300 g Hackfleisch") == "needs_action"
    inventory.remove(manager, fresh["id"])
    assert _list(manager)["500 g Hackfleisch"] == "needs_action"
    assert _list(manager)["3 Zwiebeln"] == "completed"


async def test_not_more_servings_than_portions(hass: HomeAssistant, manager: Any) -> None:
    """A meal from the stock cannot grow past the portions that are free."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, LUNCH, 4, FRIDGE, recipe_id=lasagne["id"])
    leftovers.plan_from_stock(manager, THURSDAY, DINNER, row["id"], 2)
    leftovers.plan_from_stock(manager, FRIDAY, DINNER, row["id"], 2)

    def servings(count: int) -> Any:
        return manager.plan_meal(THURSDAY, DINNER, lasagne, servings=count)

    assert _code(lambda: servings(4)) == "portions_not_enough"
    assert _entry(manager, THURSDAY)["servings"] == 2
    assert _entry(manager, FRIDAY)["from_stock"] == _entry(manager, THURSDAY)["from_stock"]
    servings(1)
    assert _entry(manager, THURSDAY)["servings"] == 1
    manager.remove_meal(FRIDAY, DINNER)
    servings(4)
    assert _entry(manager, THURSDAY)["from_stock"]


async def test_no_minimum_for_portions(hass: HomeAssistant, manager: Any) -> None:
    """Nobody buys cooked portions."""
    row = leftovers.add_portions(manager, TODAY, DINNER, 3, title="Gulaschtopf")
    inventory.save_group(
        manager, [row["id"]], "Gulaschtopf", unit="Portion", lots=[{"id": row["id"], "count": 3}],
        minimum=1,
    )  # fmt: skip
    assert manager.stock_rules == []
    assert not manager.shopping
    group = inventory.view(manager)["groups"][0]
    assert (group["rule"], group["amount_text"]) == (None, "3 Portionen")


async def test_portions_without_a_meal(hass: HomeAssistant, manager: Any) -> None:
    """ "Wir haben noch 2 Portionen Gulasch" can be planned; portions of plain food are no
    meal and serve no recipe."""
    stew = _recipe(manager, "Gulasch mit Nudeln", "600 g Rindfleisch\n250 g Nudeln")
    row = inventory.add(manager, "2 Portionen Gulasch")
    assert row["dish"] == {"recipe_id": stew["id"], "title": "Gulasch"}
    assert (row["location"], row["best_before"]) == (FRIDGE, "2026-11-07")
    assert row["category"] == leftovers.CATEGORY
    assert inventory.add(manager, "1 Portion Gulasch")["amount"] == 3
    assert inventory.add(manager, "1 Portion Omas Rübeneintopf", location=FREEZER)["dish"] == {
        "recipe_id": None,
        "title": "Omas Rübeneintopf",
    }
    assert [p["title"] for p in leftovers.plannable(manager)] == ["Gulasch", "Omas Rübeneintopf"]

    rice = inventory.add(manager, "2 Portionen Reis")
    assert "dish" not in rice
    curry = _recipe(manager, "Curry Test", "300 g Reis\n400 g Tofu")
    manager.plan_meal(THURSDAY, DINNER, curry, servings=2)
    assert "300 g Reis" in _list(manager)
    assert inventory.consume(manager, "1 Portion Reis")["missing"] is None
    assert _stock(manager)["Reis"] == "1 Portion"


async def test_shopping_day_of_what_is_missing(
    hass: HomeAssistant,
    manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mince for Thursday is there: Sunday's is bought on Saturday, with the offer."""
    _options(monkeypatch, manager, shopping_days=["wed", "sat"])
    lasagne = _lasagne(manager)
    inventory.add(manager, "500 g Hackfleisch", best_before=THURSDAY.isoformat())
    manager.set_price("Hackfleisch", 4.00, 500, "g")
    manager.add_offer("Hackfleisch", "Lidl", 2.00, "500 g", SATURDAY, SATURDAY)
    manager.plan_meal(THURSDAY, DINNER, lasagne, servings=2)
    manager.plan_meal(SUNDAY, DINNER, lasagne, servings=2)
    manager.generate_shopping_list(TODAY, 6)
    item = next(i for i in manager.shopping if i["key"] == "hackfleisch")
    assert (item["summary"], item["cook_day"]) == ("500 g Hackfleisch", SUNDAY.isoformat())
    assert item["price"] == 2.00 and item["offer"]


async def test_another_dish_than_the_planned_one(hass: HomeAssistant, manager: Any) -> None:
    """Curry instead of the planned lasagne: only the curry is counted and leaves the stock."""
    lasagne = _lasagne(manager)
    curry = _recipe(manager, "Curry Test", "300 g Reis\n400 g Tofu")
    lasagne["cooked_count"] = 5
    inventory.add(manager, "500 g Hackfleisch")
    inventory.add(manager, "400 g Tofu")
    manager.plan_meal(TODAY, DINNER, lasagne, servings=2)
    manager.mark_cooked(curry, TODAY, DINNER)
    assert (curry["cooked_count"], lasagne["cooked_count"]) == (1, 5)
    assert _stock(manager) == {"Hackfleisch": "500 g"}
    assert not _entry(manager, TODAY)["cooked"]
    manager.mark_cooked(lasagne, TODAY, DINNER)
    assert (lasagne["cooked_count"], _stock(manager)) == (6, {})
    manager.unmark_cooked(TODAY, DINNER)
    assert (curry["cooked_count"], lasagne["cooked_count"]) == (1, 5)
    assert _stock(manager) == {"Hackfleisch": "500 g"}


async def test_minimum_after_midnight(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """Mince that went off overnight is below its minimum the next morning."""
    row = inventory.add(manager, "500 g Hackfleisch", best_before=TODAY.isoformat())
    inventory.save_group(
        manager, [row["id"]], "Hackfleisch", unit="g",
        lots=[{"id": row["id"], "amount": 500, "best_before": TODAY.isoformat()}], minimum=400,
    )  # fmt: skip
    assert manager.stock_rules and not manager.shopping
    _go(freezer, THURSDAY, 1)
    manager.new_day()
    assert [i["name"] for i in manager.shopping] == ["Hackfleisch"]
    manager.new_day()
    assert len(manager.shopping) == 1


async def test_planning_anew_keeps_the_portions(hass: HomeAssistant, manager: Any) -> None:
    """auto_plan with overwrite: the portions of the replaced meals are free again."""
    _recipe(manager, "Gulasch mit Nudeln", "600 g Rindfleisch\n250 g Nudeln")
    row = inventory.add(manager, "2 Portionen Gulasch")

    def planned() -> list[str]:
        return [
            iso
            for iso, meals in sorted(manager.plan.items())
            for entry in meals.values()
            if entry.get("from_stock") == row["id"]
        ]

    for _again in range(4):
        views = manager.auto_plan(THURSDAY, 3, [DINNER], overwrite=True, servings=2)
        assert len(views) == 3
        assert len(planned()) == 1
    assert leftovers.portions_left(manager)[row["id"]] == 0


async def test_portions_are_handed_out_once(hass: HomeAssistant, manager: Any) -> None:
    """Two rows of a plan cannot both get the same two portions."""
    lasagne = _lasagne(manager)
    row = leftovers.add_portions(manager, TODAY, LUNCH, 2, FRIDGE, recipe_id=lasagne["id"])
    rows = [
        {"date": day.isoformat(), "meal": DINNER, "from_stock": row["id"], "servings": 2}
        for day in (THURSDAY, FRIDAY)
    ]
    result = manager.apply_plan(rows)
    assert [v["date"] for v in result["saved"]] == [THURSDAY.isoformat()]
    assert [(s["date"], s["reason"]) for s in result["skipped"]] == [(FRIDAY.isoformat(), "gone")]


async def test_variants_survive_export_and_import(hass: HomeAssistant, manager: Any) -> None:
    """The dish a variant comes from is exported by its name: ids are new on an import."""
    base = _recipe(manager, "Nudelauflauf Test", "250 g Nudeln\n300 g Lauch")
    kept = _recipe(manager, "Paprikaglück", "250 g Nudeln\n2 Paprika")
    kept["variant_of"] = base["id"]
    alone = _recipe(manager, "Karottenglück", "250 g Nudeln\n300 g Karotten")
    alone["variant_of"] = "gone"
    exported = manager.export_recipes([kept["id"], alone["id"], base["id"]])
    assert {data["name"]: data.get("variant_of") for data in exported} == {
        "Paprikaglück": "Nudelauflauf Test",
        "Karottenglück": "gone",
        "Nudelauflauf Test": None,
    }

    for recipe in (base, kept, alone):
        manager.delete_recipe(recipe["id"])
    assert len(manager.import_recipes(exported)["added"]) == 3
    new = {name: manager.get_recipe_by_name(name) for name in (kept["name"], base["name"])}
    assert new[kept["name"]]["variant_of"] == new[base["name"]]["id"] != base["id"]
    assert variants.is_variant(manager.get_recipe_by_name("Karottenglück"))
    assert planner.family_id(new[kept["name"]]) == planner.family_id(new[base["name"]])
    # nonsense in a file does no harm, and a recipe is no variant of itself
    odd = [
        {"name": "Odd eins", "ingredients": "1 Ei", "variant_of": {"a": 1}},
        {"name": "Odd zwei", "ingredients": "1 Ei", "variant_of": "Odd zwei"},
    ]
    assert len(manager.import_recipes(odd)["added"]) == 2
    assert "variant_of" not in manager.get_recipe_by_name("Odd eins")
    assert "variant_of" not in manager.get_recipe_by_name("Odd zwei")
