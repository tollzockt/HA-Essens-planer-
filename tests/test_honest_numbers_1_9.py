"""Honest numbers (1.9.0): a best-before date is a deadline, a rest counts once, "Nicht
gekocht" puts back what was taken, estimated prices know usual packs – and the AI learns
what has to go, but no names of people."""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta
import json
import random
from typing import Any

from homeassistant.core import HomeAssistant
import pytest

from custom_components.essensplaner import inventory, season
from custom_components.essensplaner.const import CONF_BUDGET, CONF_COOK_DAYS, CONF_STRATEGY
from custom_components.essensplaner.ingredients import ingredient_key, related_keys

TODAY = date(2026, 11, 4)  # Wednesday
DINNER = "abendessen"
LUNCH = "mittagessen"


@pytest.fixture
def manager(setup_integration) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **values: Any) -> None:
    merged = {**manager.options, **values}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))


def _stock(manager: Any, name: str, amount: float, unit: str, days: int | None, **more: Any) -> Any:
    return inventory.add(
        manager,
        name,
        amount=amount,
        unit=unit,
        best_before=None if days is None else (TODAY + timedelta(days=days)).isoformat(),
        **{"location": "Kühlschrank", **more},
    )


def _recipe(manager: Any, name: str, *ingredients: tuple[str, float, str]) -> dict[str, Any]:
    return manager.add_recipe(
        {
            "name": name,
            "servings": 2,
            "ingredients": [{"name": n, "amount": a, "unit": u} for n, a, u in ingredients],
        }
    )


def _list(manager: Any, start: date = TODAY, days: int = 7) -> dict[str, str]:
    """What the shopping list buys: {key: summary}."""
    manager.shopping.clear()
    manager.generate_shopping_list(start, days)
    return {i["key"]: i["summary"] for i in manager.shopping}


# ----------------------------------------------------------------------
# The stock
# ----------------------------------------------------------------------


async def test_mince_is_not_there_after_its_date(hass: HomeAssistant, manager: Any) -> None:
    """Mince good until Wednesday serves Wednesday's meal, not Sunday's."""
    mince = _recipe(manager, "Hackpfanne", ("Hackfleisch", 400, "g"))
    _stock(manager, "Hackfleisch", 400, "g", 0)
    manager.plan_meal(TODAY + timedelta(days=4), DINNER, mince)
    assert "hackfleisch" in _list(manager)
    manager.plan = {}
    manager.plan_meal(TODAY, DINNER, mince)
    assert "hackfleisch" not in _list(manager)
    # in the freezer the date does not matter
    manager.plan = {}
    inventory.update(manager, manager.inventory[0]["id"], {"location": "Gefrierschrank"})
    manager.plan_meal(TODAY + timedelta(days=4), DINNER, mince)
    assert "hackfleisch" not in _list(manager)


async def test_each_cooking_day_gets_what_is_still_good(hass: HomeAssistant, manager: Any) -> None:
    """Two packs with two dates: the first meal takes the earlier one, the second meal the
    later one – together both are covered."""
    mince = _recipe(manager, "Hackpfanne", ("Hackfleisch", 400, "g"))
    _stock(manager, "Hackfleisch", 400, "g", 1)
    _stock(manager, "Hackfleisch", 400, "g", 5)
    manager.plan_meal(TODAY + timedelta(days=1), DINNER, mince)
    manager.plan_meal(TODAY + timedelta(days=4), DINNER, mince)
    assert "hackfleisch" not in _list(manager)
    manager.plan_meal(TODAY + timedelta(days=5), DINNER, mince)
    assert _list(manager)["hackfleisch"].startswith("400 g ")


async def test_dry_food_keeps_longer_than_its_date(hass: HomeAssistant, manager: Any) -> None:
    noodles = _stock(manager, "Spaghetti", 500, "g", -20, location="Vorratsraum")
    cream = _stock(manager, "Schlagsahne", 200, "ml", -1)
    assert inventory.usable(noodles, TODAY)
    assert not inventory.usable(cream, TODAY)


async def test_fresh_food_without_a_date_is_estimated(
    hass: HomeAssistant, manager: Any, freezer: Any
) -> None:
    """No date noted: an estimate makes it urgent, but it is never stored as a date – and
    nothing is thrown away because of a guess."""
    spinach = _stock(manager, "Blattspinat", 300, "g", None)
    until = inventory.estimated_until(spinach)
    assert until is not None and TODAY < until <= TODAY + timedelta(days=10)
    assert spinach.get("best_before") is None
    assert inventory.urgency(spinach, TODAY)[0] < 2
    freezer.move_to("2026-11-14T10:00:00+01:00")
    assert inventory.urgency(spinach, date(2026, 11, 14))[0] >= 1
    # fresh food of two shopping days are two rows
    _stock(manager, "Blattspinat", 300, "g", None)
    assert len([i for i in manager.inventory if i["name"] == "Blattspinat"]) == 2


async def test_a_rest_counts_once(hass: HomeAssistant, manager: Any) -> None:
    """The opened pack in the stock is not counted again as the rest of a planned meal."""
    from custom_components.essensplaner import packs

    cream = _recipe(manager, "Rahmtopf", ("Schlagsahne", 100, "ml"))
    _stock(manager, "Schlagsahne", 100, "ml", 5)
    manager.plan_meal(TODAY, DINNER, cream)
    manager.plan_meal(TODAY + timedelta(days=2), DINNER, cream)
    # 100 ml are there, 200 ml are needed: one pack is bought, 100 ml of it are left – not 200
    bought = _list(manager)
    assert bought["schlagsahne"].startswith("100 ml "), bought
    assert "200" not in json.dumps(packs.open_rests(manager, TODAY, 7), ensure_ascii=False)


# ----------------------------------------------------------------------
# Cooked – and not cooked
# ----------------------------------------------------------------------


async def test_not_cooked_puts_everything_back(hass: HomeAssistant, manager: Any) -> None:
    """What cooking took goes back into exactly the same rows; the count and the date of the
    recipe as well."""
    dish = _recipe(manager, "Reispfanne", ("Reis", 250, "g"), ("Paprika", 2, ""))
    _stock(manager, "Reis", 1000, "g", 300, location="Vorratsraum")
    _stock(manager, "Paprika", 2, "", 4)
    before = {i["name"]: (i["amount"], i["best_before"]) for i in manager.inventory}
    manager.plan_meal(TODAY, DINNER, dish)
    manager.mark_cooked(dish, TODAY, DINNER)
    after = {i["name"]: i["amount"] for i in manager.inventory}
    assert after["Reis"] == 750 and "Paprika" not in after
    assert manager.recipes[dish["id"]]["last_cooked"] == TODAY.isoformat()
    result = manager.unmark_cooked(TODAY, DINNER)
    assert result["stock"] == "restored"
    assert {i["name"]: (i["amount"], i["best_before"]) for i in manager.inventory} == before
    assert manager.recipes[dish["id"]].get("last_cooked") is None
    entry = manager.plan[TODAY.isoformat()][DINNER]
    assert not entry.get("cooked") and entry["not_cooked"]


async def test_moving_a_cooked_meal_forgets_the_marks(hass: HomeAssistant, manager: Any) -> None:
    dish = _recipe(manager, "Reispfanne", ("Reis", 250, "g"))
    _stock(manager, "Reis", 1000, "g", 300, location="Vorratsraum")
    manager.plan_meal(TODAY, DINNER, dish)
    manager.mark_cooked(dish, TODAY, DINNER)
    manager.move_meal(TODAY, DINNER, TODAY + timedelta(days=2), DINNER)
    entry = manager.plan[(TODAY + timedelta(days=2)).isoformat()][DINNER]
    assert not entry.get("cooked") and not entry.get("not_cooked")
    assert manager.inventory[0]["amount"] == 1000


async def test_cooked_meals_are_not_bought_again(hass: HomeAssistant, manager: Any) -> None:
    dish = _recipe(manager, "Lauchtopf", ("Lauch", 2, ""))
    manager.plan_meal(TODAY, DINNER, dish)
    assert "lauch" in _list(manager)
    manager.mark_cooked(dish, TODAY, DINNER)
    assert "lauch" not in _list(manager)


# ----------------------------------------------------------------------
# Prices and the budget
# ----------------------------------------------------------------------


async def test_estimates_know_usual_packs(hass: HomeAssistant, manager: Any) -> None:
    """300 g of chicken do not cost a kilo, half a white cabbage is no 18 euros."""
    chicken = _recipe(manager, "Hähnchen", ("Hähnchenbrust", 300, "g"))
    cabbage = _recipe(manager, "Kohl", ("Weißkohl", 0.5, ""))
    manager.plan_meal(TODAY, DINNER, chicken)
    assert manager.purchase(TODAY, 1)["total_price"] < 7.5
    assert manager.recipe_cost(cabbage, 2, TODAY)["total"] < 3


async def test_the_budget_is_for_the_meals_that_are_planned(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A planned breakfast fills no dinner; meals that are over cost nothing any more."""
    _options(monkeypatch, manager, **{CONF_BUDGET: 50})
    target = manager.budget_target(TODAY, [DINNER])
    assert target == pytest.approx(10.0)  # Wednesday to Sunday: five dinners
    manager.plan_meal(TODAY + timedelta(days=1), "fruehstueck", title="Bei der Arbeit")
    assert manager.budget_target(TODAY, [DINNER]) == pytest.approx(10.0)
    assert manager.budget_target(TODAY, [LUNCH, DINNER]) == pytest.approx(5.0)
    _options(monkeypatch, manager, **{CONF_BUDGET: 50, CONF_COOK_DAYS: ["wed", "fri"]})
    assert manager.budget_target(TODAY, [DINNER]) == pytest.approx(25.0)


async def test_the_stored_strategy_counts(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Günstig" as a setting plans like "günstig" chosen in the dialog."""
    _options(monkeypatch, manager, **{CONF_STRATEGY: "cheap"})
    stored = manager.auto_plan(TODAY, 5, rng=random.Random(4))
    manager.plan = {}
    chosen = manager.auto_plan(TODAY, 5, strategy="cheap", rng=random.Random(4))
    assert [e["recipe_id"] for e in stored] == [e["recipe_id"] for e in chosen]


async def test_meals_that_are_over_are_not_planned(
    hass: HomeAssistant, manager: Any, freezer: Any
) -> None:
    freezer.move_to("2026-11-04T21:30:00+01:00")
    planned = manager.auto_plan(TODAY, 2, meals=[LUNCH, DINNER])
    assert {e["date"] for e in planned} == {"2026-11-05"}


# ----------------------------------------------------------------------
# Words and stars
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "found", "related"),
    [
        ("Eier", "Reis", False),
        ("Eier", "Weizenmehl", False),
        ("Hack", "Rinderhackfleisch", True),
        ("Tomaten", "gehackte Tomaten", True),
        ("Sahne", "Schlagsahne", True),
        ("Reis", "Basmatireis", True),
        ("Reis", "Rührei", False),
    ],
)
def test_words_that_belong_together(wanted: str, found: str, related: bool) -> None:
    assert related_keys(ingredient_key(wanted), ingredient_key(found)) is related


async def test_basmati_at_home_serves_for_rice(hass: HomeAssistant, manager: Any) -> None:
    manager.plan_meal(TODAY, DINNER, _recipe(manager, "Reistopf", ("Reis", 250, "g")))
    _stock(manager, "Basmatireis", 1000, "g", 300, location="Vorratsraum")
    assert "reis" not in _list(manager)


async def test_stars_work_both_ways(hass: HomeAssistant, manager: Any) -> None:
    dish = _recipe(manager, "Auflauf", ("Nudeln", 250, "g"))
    weights = {}
    for stars in (None, 1, 3, 5):
        dish["rating"] = stars
        weights[stars] = manager._taste_weight(dish, TODAY)
    assert weights[1] < weights[None] < weights[5]
    assert weights[1] < weights[3] < weights[5]
    # something never cooked is no worse than half of what nobody had for two months
    dish["rating"] = None
    new = manager._taste_weight(dish, TODAY)
    dish["last_cooked"] = (TODAY - timedelta(days=80)).isoformat()
    assert new >= 0.6 * manager._taste_weight(dish, TODAY)


# ----------------------------------------------------------------------
# The AI
# ----------------------------------------------------------------------


async def test_no_names_for_the_ai(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither the people of the household nor a text like "Essen bei Oma" leave the house
    – in no request."""
    from custom_components.essensplaner import ai, occasions
    from custom_components.essensplaner.profile import Person

    table = (
        Person(
            id="p1", name="Alexandra", dislikes=("Rosenkohl",), cuisines=frozenset({"asiatisch"})
        ),
        Person(id="p2", name="Samuel", favorites=("Pizza",)),
    )
    profile = dataclasses.replace(manager.profile, people=table)
    monkeypatch.setattr(type(manager), "profile", property(lambda self: profile))
    manager.plan_meal(TODAY, DINNER, title="Essen bei Oma Gerda")
    asked: list[str] = []

    async def _answer(
        _hass: Any, _manager: Any, feature: str, _task: str, _text: str, data: Any, **_kw: Any
    ) -> Any:
        asked.append(f"{feature}: {json.dumps(data, ensure_ascii=False)}")
        found = data.get("candidates")
        return {"order": [found[0]["id"]]} if isinstance(found, list) else {"courses": {}}

    monkeypatch.setattr(ai, "async_ai_json", _answer)
    await season.async_ai_plan(hass, manager, TODAY + timedelta(days=1), 3, [DINNER])
    party = occasions.create_occasion(
        manager,
        template="geburtstag",
        day=date(2026, 11, 14),
        guests=6,
        title="Alexandras Geburtstag",
        notes="Samuel bringt den Wein mit",
    )
    await occasions.async_ai_menu(hass, manager, party)
    assert len(asked) == 2 and all("Person 1" in text for text in asked)
    assert "eigenes Essen" in asked[0]
    for text in asked:
        for private in ("Alexandra", "Samuel", "Gerda", "Oma"):
            assert private not in text, text[:300]


async def test_the_ai_knows_what_has_to_go(hass: HomeAssistant, manager: Any) -> None:
    """Every candidate says which food of the stock it uses up; dishes for that food and
    dishes nobody cooked for a while are always among the 40."""
    _stock(manager, "Blattspinat", 300, "g", 1)
    for number in range(60):
        _recipe(manager, f"Beliebt {number}", ("Nudeln", 250, "g"))["favorite"] = True
    candidates = season.ai_candidates(manager, TODAY, 7, [DINNER])
    assert len(candidates) == season.CANDIDATES
    payload = season.ai_payload(manager, TODAY, 7, [DINNER], candidates, None, None)
    uses = [r for r in payload["candidates"] if "uses_up" in r]
    assert any("Blattspinat (bis 2026-11-05)" in r["uses_up"] for r in uses)
    # the spinach is gone in the middle of the week, but the AI hears of it
    assert payload["stock"][0]["ingredient"] == "Blattspinat"
    assert sum(1 for r in payload["candidates"] if r.get("never_cooked")) >= season.AI_DISCOVER
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    assert len(text) < season.AI_PAYLOAD_MAX, len(text)
