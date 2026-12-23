"""The week planner and its preview (1.9.0): it uses what has to go, buys whole packs once,
shows a week before anything is stored – and what it says the shopping costs is what the
shopping list costs."""

from __future__ import annotations

import copy
from datetime import date, timedelta
from itertools import pairwise
import random
import statistics
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
import pytest

from custom_components.essensplaner import inventory, leftovers, planner, proposals
from custom_components.essensplaner.const import (
    CONF_BUDGET,
    CONF_COOK_DAYS,
    CONF_DOUBLE_MEALS,
    CONF_STRATEGY,
    DOMAIN,
    EVENT_UPDATED,
)
from custom_components.essensplaner.profile import WEEKDAYS

TODAY = date(2026, 11, 4)  # Wednesday
DINNER = "abendessen"
USER = "alex"
FOOD = [
    ("Sahne", 200, "ml"),
    ("Blattspinat", 300, "g"),
    ("Champignons", 400, "g"),
    ("Hackfleisch", 400, "g"),
    ("Paprika", 3, ""),
    ("Zucchini", 2, ""),
    ("Brokkoli", 500, "g"),
    ("Schmand", 200, "g"),
    ("Feta", 200, "g"),
    ("Hähnchenbrust", 400, "g"),
    ("Mozzarella", 125, "g"),
    ("Karotten", 500, "g"),
    ("Tomaten", 500, "g"),
]


@pytest.fixture
def manager(setup_integration) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **values: Any) -> None:
    merged = {**manager.options, **values}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))


def _stock(manager: Any, name: str, amount: float, unit: str, days: int | None) -> str:
    return inventory.add(
        manager,
        name,
        amount=amount,
        unit=unit,
        best_before=None if days is None else (TODAY + timedelta(days=days)).isoformat(),
        location="Kühlschrank",
    )["id"]


def _new(view: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in view["rows"] if row["state"] == "new"]


# ----------------------------------------------------------------------
# Quality: against the planner of 1.8 (a suggestion per day, one after the other)
# ----------------------------------------------------------------------


def _day_by_day(manager: Any, rng: random.Random) -> None:
    """How 1.8 planned: the best weighted draw for each day."""
    for offset in range(7):
        day = TODAY + timedelta(days=offset)
        near = {
            entry["recipe_id"]
            for other in range(-6, 7)
            for entry in manager.plan.get((day + timedelta(days=other)).isoformat(), {}).values()
        }
        recipe = manager.suggest(1, meal=DINNER, around=day, exclude=near, rng=rng)[0]
        manager.plan.setdefault(day.isoformat(), {})[DINNER] = {
            "recipe_id": recipe["id"],
            "title": recipe["name"],
            "servings": 2,
            "note": "",
            "cooked": False,
        }


def _measure(manager: Any, items: list[str]) -> tuple[int, float]:
    """(how much of the food is used in time, what the shopping costs)."""
    pools = inventory.pools(manager)
    start = {pool.item["id"]: pool.amount for pool in pools}
    inventory.reserve(manager, pools, TODAY, 8)
    left = {pool.item["id"]: pool.amount for pool in pools}
    saved = sum(1 for item in items if left[item] <= 0.5 * start[item])
    return saved, manager.purchase(TODAY, 7)["total_price"]


@pytest.mark.parametrize("dated", [True, False])
async def test_better_than_day_by_day(manager: Any, dated: bool) -> None:
    """Over fixed weeks with four things in the fridge the planner uses at least 2.5 of
    them in time – twice as much as day by day – and the shopping is 15 % cheaper."""
    old: list[tuple[int, float]] = []
    new: list[tuple[int, float]] = []
    for seed in range(20 if dated else 16):
        draw = random.Random(seed)
        food = [(entry, draw.randint(1, 5)) for entry in draw.sample(FOOD, 4)]
        for result in (old, new):
            manager.plan, manager.shopping, manager.inventory = {}, [], []
            items = [
                _stock(manager, name, amount, unit, days if dated else None)
                for (name, amount, unit), days in food
            ]
            if result is old:
                _day_by_day(manager, random.Random(seed))
            else:
                manager.auto_plan(TODAY, 7, rng=random.Random(seed))
                assert sum(len(meals) for meals in manager.plan.values()) == 7
            result.append(_measure(manager, items))
    saved_old, saved = (statistics.mean(r[0] for r in rows) for rows in (old, new))
    till_old, till = (statistics.mean(r[1] for r in rows) for rows in (old, new))
    if dated:
        assert saved >= 2.5
        assert saved >= 2 * saved_old
    else:
        assert saved > saved_old
    assert till <= 0.85 * till_old


async def test_never_plans_food_after_its_date(manager: Any) -> None:
    """Meat that is over on Friday is not what Sunday's dish is cooked with."""
    mince = _stock(manager, "Hackfleisch", 500, "g", 2)
    for seed in range(5):
        request = planner.Request(TODAY, 7, [DINNER])
        rng = random.Random(seed)
        problem = planner.build_problem(manager, request, rng)
        lot = next(i for i, found in enumerate(problem.lots) if found.item_id == mince)
        for row in planner.report(problem, planner.solve(problem, rng)).rows:
            if lot in row.rescues:
                assert problem.slots[row.slot].date <= TODAY + timedelta(days=2)


async def test_variety_over_the_week(manager: Any) -> None:
    """Neighbouring days have another side and another protein nearly always, and only one
    ready meal is in a week."""
    same = 0
    for seed in range(10):
        manager.plan = {}
        manager.auto_plan(TODAY, 7, rng=random.Random(seed))
        week = [
            manager.recipes[
                manager.plan[(TODAY + timedelta(days=i)).isoformat()][DINNER]["recipe_id"]
            ]
            for i in range(7)
        ]
        assert len({r["id"] for r in week}) == 7
        found = [planner.features_of(recipe) for recipe in week]
        same += sum(1 for a, b in pairwise(found) if a.side and a.side == b.side)
        same += sum(1 for a, b in pairwise(found) if a.protein and a.protein == b.protein)
        assert sum("Fertiggericht" in r["tags"] for r in week) <= 1
        assert sum(f.soup for f in found) <= 2
    assert same <= 5  # of 120 pairs


async def test_motto(manager: Any) -> None:
    """A motto prefers its dishes."""

    def fitting(motto: str | None) -> int:
        manager.plan = {}
        planned = manager.auto_plan(TODAY, 7, motto=motto, rng=random.Random(3))
        return sum(planner.matches_motto(manager.recipes[p["recipe_id"]], "asia") for p in planned)

    assert fitting("asia") >= 4 > fitting(None)


async def test_doubles(manager: Any) -> None:
    """Cooked once, eaten twice: only what keeps, one or two days later, and the cooking
    day cooks for both."""
    assert not any("leftover_of" in e for e in manager.auto_plan(TODAY, 7) if e["leftover_of"])
    manager.plan = {}
    planned = manager.auto_plan(TODAY, 7, doubles=2, rng=random.Random(1))
    assert len(planned) == 7
    rests = [p for p in planned if p["leftover_of"]]
    assert len(rests) == 2
    for rest in rests:
        cook = next(p for p in planned if p["date"] == rest["leftover_of"]["date"])
        gap = date.fromisoformat(rest["date"]) - date.fromisoformat(cook["date"])
        assert 1 <= gap.days <= 2
        assert planner.keeps(manager.recipes[cook["recipe_id"]])
        assert cook["cook_servings"] == 4


# ----------------------------------------------------------------------
# The preview
# ----------------------------------------------------------------------


async def test_preview_changes_nothing(hass: HomeAssistant, manager: Any) -> None:
    """Propose, reroll, choose, keep, clear: the plan stays empty and nothing is fired."""
    _stock(manager, "Blattspinat", 150, "g", 2)
    await hass.async_block_till_done()
    events: list[Any] = []
    hass.bus.async_listen(EVENT_UPDATED, events.append)
    before = copy.deepcopy((manager.plan, manager.shopping, manager.inventory, manager.recipes))
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    rows = _new(view)
    assert len(rows) == 7 and view["count"] == 7
    assert view["rescued"][0]["name"] == "Blattspinat"
    assert any("Blattspinat aufbrauchen (bis Fr)" in " ".join(r["reasons"]) for r in rows)

    async def change(action: str, *slots: tuple[str, str], **values: Any) -> dict[str, Any]:
        return await proposals.async_change(
            hass, manager, USER, view["id"], action, list(slots), **values
        )

    first = (rows[0]["date"], DINNER)
    others = {r["date"]: r["recipe_id"] for r in rows[1:]}
    # another dish for one day: the other days stay
    again = await change("reroll", first)
    assert _new(again)[0]["recipe_id"] != rows[0]["recipe_id"]
    assert {r["date"]: r["recipe_id"] for r in _new(again)[1:]} == others
    # an own choice is kept when the rest is thrown again
    lasagne = manager.get_recipe_by_name("Lasagne")
    await change("set", first, recipe_id=lasagne["id"], servings=4)
    again = await change("reroll_all")
    row = _new(again)[0]
    assert (row["title"], row["locked"], row["servings"]) == ("Lasagne", True, 4)
    assert {r["recipe_id"] for r in _new(again)[1:]}.isdisjoint({lasagne["id"]})
    # leave a day free; other options
    second = (rows[1]["date"], DINNER)
    again = await change("clear", second)
    assert next(r for r in again["rows"] if r["date"] == second[0])["state"] == "free"
    again = await change("options", options={"double_meals": 2, "motto": "ofen"})
    assert again["options"]["motto"] == "ofen" and _new(again)[0]["title"] == "Lasagne"
    await hass.async_block_till_done()
    assert (manager.plan, manager.shopping, manager.inventory, manager.recipes) == before
    assert events == []


async def test_till_is_the_shopping_list(hass: HomeAssistant, manager: Any) -> None:
    """What the preview says the shopping costs is what the list made from it costs."""
    _stock(manager, "Sahne", 200, "ml", 3)
    _stock(manager, "Reis", 1000, "g", None)
    manager.plan_meal(
        TODAY + timedelta(days=2), DINNER, recipe=manager.get_recipe_by_name("Linsensuppe")
    )
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 1})
    assert view["rows"][2]["state"] == "fixed" and view["count"] == 6
    assert view["till"] > 0 and view["allowance"] is None and view["budget_note"] is None
    events: list[Any] = []
    hass.bus.async_listen(EVENT_UPDATED, events.append)
    result = proposals.apply(manager, USER, view["id"])
    await hass.async_block_till_done()
    assert len(result["saved"]) == 6 and result["skipped"] == []
    assert [e.data["change"] for e in events] == ["plan"]  # one change
    shopping = manager.generate_shopping_list(TODAY, 7)
    assert shopping["total_price"] == view["till"]
    # it is gone
    with pytest.raises(ServiceValidationError) as err:
        proposals.apply(manager, USER, view["id"])
    assert err.value.translation_key == "proposal_gone"


async def test_a_later_week(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next week is planned while this one is full: this week's shopping does not count
    for the budget of the next, and what is over by then is not "left over"."""
    _options(monkeypatch, manager, **{CONF_BUDGET: 80})
    _stock(manager, "Joghurt", 500, "g", -2)
    _stock(manager, "Sahne", 200, "ml", 2)
    manager.auto_plan(TODAY, 5, rng=random.Random(2))
    view = await proposals.async_propose(
        hass, manager, USER, start=date(2026, 11, 9), options={"double_meals": 0}
    )
    assert view["count"] == 7 and view["allowance"] == 80
    assert manager.proposals[USER].report.till == pytest.approx(view["till"], abs=0.02)
    assert view["till"] <= 80 and view["cheapest"] is None
    assert view["left"] == []
    # today in the middle of it: what is over already is not proposed as "left over"
    manager.plan = {}
    view = await proposals.async_propose(hass, manager, USER)
    names = [x["name"] for x in (*view["left"], *view["rescued"])]
    assert "Joghurt" not in names and "Sahne" in names


async def test_apply_checks_again(hass: HomeAssistant, manager: Any) -> None:
    """What happened meanwhile: a day was planned, a recipe was deleted. A cooking day and
    its leftovers come together or not at all."""
    view = await proposals.async_propose(
        hass, manager, USER, options={"double_meals": 1, "strategy": "cheap"}
    )
    rest = next(r for r in _new(view) if r["leftover_of"])
    manager.plan_meal(date.fromisoformat(rest["date"]), DINNER, title="Pizza vom Italiener")
    gone = next(r for r in _new(view) if not r["leftover_of"] and not r["cooks_for"])
    manager.recipes.pop(gone["recipe_id"])
    result = proposals.apply(manager, USER, view["id"])
    reasons = {s["date"]: s["reason"] for s in result["skipped"]}
    assert reasons[rest["date"]] == "planned"
    assert reasons[rest["leftover_of"]["date"]] == "pair"
    assert reasons[gone["date"]] == "gone"
    assert len(result["saved"]) == 4
    assert manager.plan[rest["date"]][DINNER]["title"] == "Pizza vom Italiener"


async def test_apply_some_days(hass: HomeAssistant, manager: Any) -> None:
    """Only the chosen days; leftovers do not come without their cooking day."""
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 1})
    rest = next(r for r in _new(view) if r["leftover_of"])
    other = next(r for r in _new(view) if not r["leftover_of"] and not r["cooks_for"])
    slots = [(rest["date"], DINNER), (other["date"], DINNER)]
    result = proposals.apply(manager, USER, view["id"], slots)
    assert [s["date"] for s in result["saved"]] == [other["date"]]


async def test_leftovers_follow_their_cooking_day(hass: HomeAssistant, manager: Any) -> None:
    """🔄 on the cooking day: the leftovers are of the new dish. An own choice that does
    not keep: the other day gets a dish of its own. ✕: both are free."""
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 1})
    rest = next(r for r in _new(view) if r["leftover_of"])
    cook = (rest["leftover_of"]["date"], DINNER)

    def rows(found: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        by_day = {r["date"]: r for r in found["rows"]}
        return by_day[cook[0]], by_day[rest["date"]]

    assert rows(view)[0]["cooks_for"] == [rest["weekday"]]
    again = await proposals.async_change(hass, manager, USER, view["id"], "reroll", [cook])
    a, b = rows(again)
    assert a["recipe_id"] == b["recipe_id"] != rest["recipe_id"]
    assert b["leftover_of"]["date"] == cook[0]
    salad = manager.get_recipe_by_name("Griechischer Salat")
    again = await proposals.async_change(
        hass, manager, USER, view["id"], "set", [cook], recipe_id=salad["id"]
    )
    a, b = rows(again)
    assert a["title"] == "Griechischer Salat" and a["cooks_for"] == []
    assert b["state"] == "new" and b["leftover_of"] is None and b["recipe_id"] != salad["id"]


async def test_budget_note(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A budget that cannot last: the preview says what the cheapest week costs."""
    _options(monkeypatch, manager, **{CONF_BUDGET: 7})
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    assert view["over_budget"] and view["cheapest"] > view["allowance"]
    assert "reichen für diese Tage nicht" in view["budget_note"]
    assert view["cheapest"] <= view["till"]
    _options(monkeypatch, manager, **{CONF_BUDGET: 500})
    view = await proposals.async_propose(hass, manager, USER)
    assert not view["over_budget"] and view["budget_note"] is None


async def test_cheap_costs_less(hass: HomeAssistant, manager: Any) -> None:
    """ "Günstig" is cheaper than "Abwechslung" – also as a setting (1.10.0: both with meat
    on two days of three)."""

    def mean(strategy: str) -> float:
        costs = []
        for seed in range(6):
            manager.plan = {}
            manager.auto_plan(TODAY, 7, strategy=strategy, rng=random.Random(seed))
            costs.append(manager.purchase(TODAY, 7)["total_price"])
        return statistics.mean(costs)

    assert mean("cheap") < 0.8 * mean("variety")


async def test_empty_cases(hass: HomeAssistant, manager: Any, freezer: Any) -> None:
    """Everything planned, no recipes, nothing fits; after dinner the week starts tomorrow."""
    for offset in range(8):
        manager.plan_meal(TODAY + timedelta(days=offset), DINNER, title="Oma kocht")
    view = await proposals.async_propose(hass, manager, USER)
    assert view["reason"] == "all_planned" and view["count"] == 0
    assert {r["state"] for r in view["rows"]} == {"fixed"}
    manager.plan = {}
    view = await proposals.async_propose(hass, manager, USER, options={"tag": "gibt es nicht"})
    assert view["reason"] == "no_match"
    freezer.move_to("2026-11-04 21:30:00+01:00")
    view = await proposals.async_propose(hass, manager, USER)
    assert view["starts_tomorrow"] and view["start"] == "2026-11-05"
    # asked for today: this evening is over
    view = await proposals.async_propose(hass, manager, USER, start=TODAY)
    assert view["rows"][0]["state"] == "over" and view["count"] == 6
    recipes, manager.recipes = manager.recipes, {}
    view = await proposals.async_propose(hass, manager, USER)
    assert view["reason"] == "no_recipes"
    manager.recipes = recipes


async def test_days_without_cooking(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No cooking on Friday: Thursday cooks for it (also in the preview)."""
    _options(monkeypatch, manager, **{CONF_COOK_DAYS: [d for d in WEEKDAYS if d != WEEKDAYS[4]]})
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    friday = next(r for r in view["rows"] if r["weekday"] == "Freitag")
    assert friday["state"] == "new" and friday["leftover_of"]["weekday"] in (
        "Donnerstag",
        "Mittwoch",
    )
    result = proposals.apply(manager, USER, view["id"])
    assert len(result["saved"]) == 7
    # only Friday: the leftovers of a cooking day that is planned already
    manager.plan.pop(friday["date"])
    view = await proposals.async_propose(
        hass, manager, USER, start=date.fromisoformat(friday["date"]), days=1
    )
    assert view["count"] == 1 and view["rows"][0]["title"].startswith("🍲 Reste von")
    result = proposals.apply(manager, USER, view["id"])
    assert result["saved"][0]["leftover_of"]


async def test_default_options(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview starts with the settings; one double dish unless it is set."""
    assert proposals.default_options(manager)["double_meals"] == 1
    _options(monkeypatch, manager, **{CONF_DOUBLE_MEALS: 0, CONF_STRATEGY: "cheap"})
    options = proposals.default_options(manager)
    assert options["double_meals"] == 0 and options["strategy"] == "cheap"
    # the button, voice and the blueprint cook twice only when it is set
    assert manager.double_meals == 0
    _options(monkeypatch, manager, **{CONF_DOUBLE_MEALS: 2})
    planned = manager.auto_plan(TODAY, 7)
    assert sum(1 for p in planned if p["leftover_of"]) == 2


async def test_websocket(hass: HomeAssistant, manager: Any, hass_ws_client: Any) -> None:
    """The three commands, also with a wrong proposal; two users have their own."""
    client = await hass_ws_client(hass)

    async def ask(**message: Any) -> dict[str, Any]:
        await client.send_json_auto_id(message)
        return await client.receive_json()

    answer = await ask(type=f"{DOMAIN}/plan_propose", days=3, options={"double_meals": 0})
    assert answer["success"], answer
    view = answer["result"]
    assert view["count"] == 3 and len(view["rows"]) == 3
    slot = [view["rows"][0]["date"], DINNER]
    answer = await ask(
        type=f"{DOMAIN}/plan_draft", proposal_id=view["id"], action="lock", slots=[slot]
    )
    assert answer["result"]["rows"][0]["locked"] is True
    answer = await ask(type=f"{DOMAIN}/plan_draft", proposal_id="x", action="reroll", slots=[slot])
    assert answer["error"]["code"] == "proposal_gone"
    answer = await ask(type=f"{DOMAIN}/plan_apply", proposal_id=view["id"])
    assert len(answer["result"]["saved"]) == 3
    assert len(manager.plan) == 3
    answer = await ask(type=f"{DOMAIN}/plan_propose", start="2026-11-04", days=2)
    assert answer["result"]["reason"] == "all_planned"
    answer = await ask(type=f"{DOMAIN}/plan_propose", start="irgendwann")
    assert answer["error"]["code"] == "invalid_date"
    answer = await ask(type=f"{DOMAIN}/plan_apply", proposal_id="", discard=True)
    assert answer["result"] == {"discarded": True} and manager.proposals == {}


# ----------------------------------------------------------------------
# Cooked portions, the rest kitchen, trials
# ----------------------------------------------------------------------


def _portions(manager: Any, title: str, portions: int, days: int | None) -> str:
    """Cooked portions in the fridge (good for some days) or the freezer (None)."""
    item = leftovers.add_portions(
        manager,
        TODAY - timedelta(days=1),
        DINNER,
        portions,
        "kuehlschrank" if days is not None else "gefrierschrank",
        title=title,
    )
    if days is not None:
        until = (TODAY + timedelta(days=days)).isoformat()
        inventory.update(manager, item["id"], {"best_before": until})
    return item["id"]


async def test_portions_of_the_fridge_are_a_meal(hass: HomeAssistant, manager: Any) -> None:
    """Cooked portions come into the week while they are good, cost nothing and are taken
    over as a meal from the stock; too few for everybody are only mentioned."""
    good = _portions(manager, "Lasagne", 2, 2)
    few = _portions(manager, "Gulasch", 1, 2)
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    rows = [row for row in _new(view) if row.get("from_stock")]
    assert [row["from_stock"] for row in rows] == [good]
    assert rows[0]["title"] == "Lasagne" and rows[0]["extra"] == 0
    assert rows[0]["date"] <= (TODAY + timedelta(days=2)).isoformat()
    assert "2 Portionen Lasagne" in [x["name"] for x in view["rescued"]]
    assert few in [x["item_id"] for x in view["left"]]
    slot = (rows[0]["date"], DINNER)
    # 🔄 proposes something to cook, 🎲 keeps a locked one
    other = await proposals.async_change(hass, manager, USER, view["id"], "reroll", [slot])
    assert next(r for r in other["rows"] if r["date"] == slot[0]).get("from_stock") is None
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    slot = next((r["date"], DINNER) for r in _new(view) if r.get("from_stock"))
    await proposals.async_change(hass, manager, USER, view["id"], "lock", [slot])
    view = await proposals.async_change(hass, manager, USER, view["id"], "reroll_all")
    assert next(r for r in view["rows"] if r["date"] == slot[0])["from_stock"] == good
    result = proposals.apply(manager, USER, view["id"])
    assert len(result["saved"]) == 7 and result["skipped"] == []
    assert manager.plan[slot[0]][DINNER]["from_stock"] == good
    assert leftovers.plannable(manager)[0]["item_id"] == few


async def test_portions_that_are_gone_are_not_planned(hass: HomeAssistant, manager: Any) -> None:
    good = _portions(manager, "Lasagne", 2, 2)
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    inventory.remove(manager, good)
    result = proposals.apply(manager, USER, view["id"])
    assert [(s["title"], s["reason"]) for s in result["skipped"]] == [("Lasagne", "gone")]
    assert len(result["saved"]) == 6


async def test_portions_on_days_without_cooking(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody cooks on Thursday: the frozen soup is the meal."""
    _options(monkeypatch, manager, **{CONF_COOK_DAYS: [d for d in WEEKDAYS if d != "thu"]})
    soup = _portions(manager, "Linsensuppe", 4, None)
    planned = manager.auto_plan(TODAY, 3, rng=random.Random(3))
    thursday = next(e for e in planned if e["date"] == "2026-11-05")
    assert thursday["from_stock"]["item_id"] == soup
    assert manager.plan["2026-11-05"][DINNER]["from_stock"] == soup


async def test_more_potatoes_for_the_day_after(hass: HomeAssistant, manager: Any) -> None:
    """Boiled potatoes today, fried potatoes tomorrow: the preview says it."""

    def dish(name: str, step: str) -> str:
        return manager.add_recipe(
            {
                "name": name,
                "servings": 2,
                "ingredients": [{"name": "Kartoffeln", "amount": 600, "unit": "g"}],
                "steps": [step],
            }
        )["id"]

    boiled = dish("Salzkartoffeln mit Quark", "Kartoffeln in Salzwasser kochen.")
    fried = dish("Bratkartoffeln", "Gekochte Kartoffeln in Scheiben braten.")
    view = await proposals.async_propose(hass, manager, USER, days=2)
    for day, rid in (("2026-11-04", boiled), ("2026-11-05", fried)):
        view = await proposals.async_change(
            hass, manager, USER, view["id"], "set", [(day, DINNER)], recipe_id=rid
        )
    assert "mehr Kartoffeln für Donnerstag" in view["rows"][0]["reasons"][0]


async def test_a_variant_is_kept_on_trial(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dish that is not in the book is stored when the week is taken over – and only
    then."""
    from custom_components.essensplaner import variants

    base = next(iter(manager.recipes.values()))
    draft = {
        **copy.deepcopy(base),
        "id": "draft1",
        "name": "Abgewandeltes Gericht",
        "favorite": True,
        "rating": 5,
        "trial": {"origin": "variant", "created": "2026-11-04", "base_id": base["id"]},
    }
    monkeypatch.setattr(variants, "propose", lambda *_a, **_k: [copy.deepcopy(draft)])
    view = await proposals.async_propose(hass, manager, USER, days=3, options={"double_meals": 0})
    slot = (view["rows"][1]["date"], DINNER)
    view = await proposals.async_change(
        hass, manager, USER, view["id"], "set", [slot], recipe_id="draft1"
    )
    row = view["rows"][1]
    assert row["title"] == "Abgewandeltes Gericht" and row["trial"] and not row["invented"]
    assert manager.trial_recipes == {} and view["till"] > 0
    proposals.apply(manager, USER, view["id"])
    assert set(manager.trial_recipes) == {"draft1"}
    assert manager.plan[slot[0]][DINNER]["recipe_id"] == "draft1"
    assert manager.recipe("draft1")["trial"]["base_name"] == base["name"]


async def test_a_week_that_is_over_says_so(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is planned, but the day is over: that is not "alles geplant"."""
    monkeypatch.setattr(type(manager), "meal_over", lambda self, day, meal: True)
    manager.plan.clear()
    view = await proposals.async_propose(hass, manager, "u", manager.today(), 1, {})
    assert view["count"] == 0 and view["reason"] == "over"
