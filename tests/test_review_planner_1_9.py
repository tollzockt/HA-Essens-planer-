"""Findings of the review of the week planner, its preview and the money of a week (1.9.0)."""

from __future__ import annotations

from datetime import date, timedelta
import json
import random
from typing import Any

from homeassistant.core import HomeAssistant
import pytest

from custom_components.essensplaner import economy, leftovers, planner, proposals
from custom_components.essensplaner.const import (
    CONF_ALLERGIES,
    CONF_BUDGET,
    CONF_COOK_DAYS,
    CONF_DIET,
    CONF_STOCK_FROM_SHOPPING,
    CONF_STOCK_SHOPPING_ASK,
)
from custom_components.essensplaner.profile import WEEKDAYS, is_meat

TODAY = date(2026, 11, 4)  # Wednesday
DINNER = "abendessen"
USER = "alex"


@pytest.fixture
def manager(setup_integration) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **values: Any) -> None:
    merged = {**manager.options, **values}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))


def _cook_days(monkeypatch: pytest.MonkeyPatch, manager: Any, *off: int) -> None:
    """No cooking on these weekdays (0 = Monday)."""
    days = [day for index, day in enumerate(WEEKDAYS) if index not in off]
    _options(monkeypatch, manager, **{CONF_COOK_DAYS: days})


def _named(manager: Any, name: str) -> dict[str, Any]:
    return next(r for r in manager.recipes.values() if r["name"] == name)


def _dinners(manager: Any, count: int, keeps: bool | None = None) -> list[dict[str, Any]]:
    """Some dinners of the starter recipes."""
    fitting = [
        r
        for r in manager.recipes.values()
        if manager._fits_meal(r, DINNER) and keeps in (None, planner.keeps(r))
    ]
    return fitting[:count]


def _book(manager: Any, recipes: list[dict[str, Any]]) -> None:
    manager.recipes = {r["id"]: r for r in recipes}


def _plan(manager: Any, day: date, name: str, **values: Any) -> None:
    recipe = _named(manager, name)
    manager.plan.setdefault(day.isoformat(), {})[DINNER] = {
        "recipe_id": recipe["id"],
        "title": recipe["name"],
        "servings": 2,
        "note": "",
        "cooked": False,
        **values,
    }


def _portions(manager: Any, name: str) -> str:
    recipe = _named(manager, name)
    return leftovers.add_portions(
        manager, TODAY, DINNER, 2, "kuehlschrank", title=name, recipe_id=recipe["id"]
    )["id"]


def _new(view: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in view["rows"] if row["state"] == "new"]


def _till(manager: Any) -> float:
    """What the week costs, and never an old number."""
    shown = manager.week_overview(TODAY)["till"]
    manager._till_cache = {}
    assert manager.week_overview(TODAY)["till"] == shown
    return shown


# ----------------------------------------------------------------------
# 1. Cooking twice never leaves a cooking day empty
# ----------------------------------------------------------------------


@pytest.mark.parametrize("off", [(2,), (5, 6)])
def test_doubles_only_where_somebody_cooks(
    manager: Any, monkeypatch: pytest.MonkeyPatch, off: tuple[int, ...]
) -> None:
    """A day without cooking never "cooks" for a cooking day."""
    _cook_days(monkeypatch, manager, *off)
    for seed in range(6):
        manager.plan = {}
        manager.auto_plan(TODAY, 7, rng=random.Random(seed), doubles=2)
        for offset in range(7):
            day = TODAY + timedelta(days=offset)
            if day.weekday() not in off:
                assert manager.plan.get(day.isoformat(), {}).get(DINNER), (seed, day)


def test_doubles_need_a_dish_that_keeps(manager: Any) -> None:
    """A book without anything to warm up: seven days, seven dishes."""
    _book(manager, _dinners(manager, 12, keeps=False))
    planned = manager.auto_plan(TODAY, 7, rng=random.Random(1), doubles=2)
    assert len(planned) == 7 and not any(p["leftover_of"] for p in planned)


# ----------------------------------------------------------------------
# 2. Allergies and the diet
# ----------------------------------------------------------------------


async def test_portions_that_do_not_fit_the_profile(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cooked prawns are not proposed with a shellfish allergy – by hand they can be."""
    _cook_days(monkeypatch, manager, 2)  # (nobody cooks today: the portions are the meal)
    name = "Garnelen-Knoblauch-Pfanne mit Baguette"
    item = _portions(manager, name)
    view = await proposals.async_propose(hass, manager, USER, days=3)
    assert item in [row.get("from_stock") for row in _new(view)]
    _options(monkeypatch, manager, **{CONF_ALLERGIES: ["krebstiere"]})
    assert manager.is_excluded(_named(manager, name))
    # allergic by now: the old proposal does not bring them either
    result = proposals.apply(manager, USER, view["id"])
    assert [(s["title"], s["reason"]) for s in result["skipped"]] == [(name, "excluded")]
    manager.plan = {}
    view = await proposals.async_propose(hass, manager, USER, days=3)
    assert view["count"] == 2 and not any(row.get("from_stock") for row in view["rows"])
    assert not any(p.get("from_stock") for p in manager.auto_plan(TODAY, 3))
    assert item in [row["item_id"] for row in leftovers.plannable(manager)]


async def test_excluded_since_the_proposal(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dish that does not fit any more is left out, one that was chosen by hand stays."""
    view = await proposals.async_propose(hass, manager, USER, days=2, options={"double_meals": 0})
    mine, other = view["rows"]
    chosen = next(r for r in _dinners(manager, 20) if r["id"] != other["recipe_id"])
    view = await proposals.async_change(
        hass, manager, USER, view["id"], "set", [(mine["date"], DINNER)], recipe_id=chosen["id"]
    )
    other = view["rows"][1]
    monkeypatch.setattr(type(manager), "is_excluded", lambda self, recipe, **_kwargs: True)
    result = proposals.apply(manager, USER, view["id"])
    assert [entry["title"] for entry in result["saved"]] == [chosen["name"]]
    assert result["skipped"] == [
        {"date": other["date"], "meal": DINNER, "title": other["title"], "reason": "excluded"}
    ]


# ----------------------------------------------------------------------
# 3. Another dish, again and again
# ----------------------------------------------------------------------


async def test_another_dish_never_runs_dry(hass: HomeAssistant, manager: Any) -> None:
    """🔄 with three recipes shows them in turns, with one it keeps the dish."""
    book = _dinners(manager, 3)
    slot = (TODAY.isoformat(), DINNER)
    for count in (3, 1):
        _book(manager, book[:count])
        view = await proposals.async_propose(hass, manager, USER, days=1)
        before = view["rows"][0]["title"]
        for _ in range(8):
            view = await proposals.async_change(hass, manager, USER, view["id"], "reroll", [slot])
            row = view["rows"][0]
            assert row["state"] == "new"
            assert (row["title"] == before) is (count == 1)
            before = row["title"]


async def test_another_week_never_runs_dry(hass: HomeAssistant, manager: Any) -> None:
    """🎲 with nine dinners fills the seven days every time."""
    _book(manager, _dinners(manager, 9))
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 0})
    for _ in range(14):
        view = await proposals.async_change(hass, manager, USER, view["id"], "reroll_all")
        assert view["count"] == 7


# ----------------------------------------------------------------------
# 4. What a week costs
# ----------------------------------------------------------------------


@pytest.mark.parametrize("stocked", [True, False])
def test_cleared_shopping_is_still_spent(
    manager: Any, monkeypatch: pytest.MonkeyPatch, stocked: bool
) -> None:
    """Ticked off, into the stock, cleared from the list: the week costs the same."""
    _options(
        monkeypatch,
        manager,
        **{
            CONF_BUDGET: 80,
            CONF_STOCK_FROM_SHOPPING: stocked,
            CONF_STOCK_SHOPPING_ASK: False,
        },
    )
    manager.auto_plan(TODAY, 5, rng=random.Random(3), doubles=0)
    bill = manager.generate_shopping_list(TODAY, 5)["total_price"]
    assert _till(manager) == pytest.approx(bill)
    uids = [item["uid"] for item in manager.shopping]
    # ticked off, back, and ticked off again
    for status in ("completed", "needs_action", "completed"):
        for uid in uids:
            manager.shopping_update(uid, status=status)
        assert _till(manager) >= bill - 0.05
    ticked = _till(manager)
    if stocked:
        assert ticked == pytest.approx(bill, abs=0.05)
        assert manager.week_spent
        manager.generate_shopping_list(TODAY, 5)
        assert _till(manager) == pytest.approx(bill, abs=0.05)
    manager.shopping_clear("completed")
    # (pantry goods that a full stock no longer covers may come on top)
    assert bill - 0.05 <= _till(manager) <= ticked + 1.5
    # it is stored, too
    saved = json.loads(json.dumps(manager._data_to_store()))["week_spent"]
    assert economy.load_spent(saved) == manager.week_spent


def test_spent_of_an_old_installation(manager: Any) -> None:
    """Without the stored key, and with a broken one, nothing is known – no error; weeks
    that are long over are forgotten."""
    assert economy.load_spent(None) == economy.load_spent([1]) == {}
    record = {"key": "reis", "price": 1.99}
    broken = {"x": {"a": record}, "2026-11-02": {"a": record, "b": {"key": "x"}, "c": None}}
    assert economy.load_spent(broken) == {"2026-11-02": {"a": record}}
    manager.week_spent = {"2026-08-03": {"a": dict(record)}, "2026-11-02": {"b": dict(record)}}
    manager._note_spent()
    assert set(manager.week_spent) == {"2026-11-02"}


def test_another_count_changes_the_week(manager: Any) -> None:
    """The number of the week follows the shopping list at once."""
    manager.auto_plan(TODAY, 5, rng=random.Random(3), doubles=0)
    manager.generate_shopping_list(TODAY, 5)
    before = manager.week_overview(TODAY)["till"]
    item = next(i for i in manager.shopping if i.get("price"))
    manager.shopping_set_count(item["uid"], 6)
    total = sum(i.get("price") or 0.0 for i in manager.shopping)
    assert manager.week_overview(TODAY)["till"] == pytest.approx(total, abs=0.02)
    assert total > before


# ----------------------------------------------------------------------
# 5. and 6. Leftovers of meals that were planned before
# ----------------------------------------------------------------------


async def test_automatic_leftovers_are_what_is_saved(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Thursday and Friday without cooking after one planned dinner: only one of them has
    leftovers, they are in the bill, and exactly that is saved."""
    _cook_days(monkeypatch, manager, 3, 4)
    _plan(manager, TODAY, "Spaghetti Bolognese")
    view = await proposals.async_propose(hass, manager, USER, days=4)
    rows = _new(view)
    assert [row["date"] for row in rows if row.get("auto")] == ["2026-11-05"]
    assert view["rows"][2]["state"] == proposals.NO_COOKING
    assert rows[0]["title"] == "🍲 Reste von Mittwoch (Spaghetti Bolognese)"
    result = proposals.apply(manager, USER, view["id"])
    assert [entry["date"] for entry in result["saved"]] == [row["date"] for row in rows]
    assert view["count"] == len(rows) and result["skipped"] == []
    assert manager.generate_shopping_list(TODAY, 4)["total_price"] == view["till"]


@pytest.mark.parametrize("mark", ["not_cooked", "cooked"])
async def test_no_leftovers_of_a_meal_that_is_over(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch, mark: str
) -> None:
    """Tuesday was not cooked, or is eaten: nothing is left for Wednesday."""
    _cook_days(monkeypatch, manager, 2)
    yesterday = TODAY - timedelta(days=1)
    _plan(manager, yesterday, "Spaghetti Bolognese")
    assert manager._auto_leftover(TODAY, DINNER)
    _plan(manager, yesterday, "Spaghetti Bolognese", **{mark: True})
    assert manager._auto_leftover(TODAY, DINNER) is None
    view = await proposals.async_propose(hass, manager, USER, days=1)
    assert view["count"] == 0 and view["rows"][0]["state"] == proposals.NO_COOKING
    assert manager.auto_plan(TODAY, 1) == []


# ----------------------------------------------------------------------
# 7. The cheapest week
# ----------------------------------------------------------------------


async def test_cheapest_belongs_to_the_meals_shown(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fewer meals, another cheapest week – and never more than the week shown."""
    _options(monkeypatch, manager, **{CONF_BUDGET: 5})
    view = await proposals.async_propose(
        hass, manager, USER, start=date(2026, 11, 9), options={"double_meals": 0}
    )
    week = view["cheapest"]
    assert 5 < week <= view["till"] and "7 Mahlzeiten" in view["budget_note"]
    slots = [(row["date"], DINNER) for row in view["rows"][2:]]
    view = await proposals.async_change(hass, manager, USER, view["id"], "clear", slots)
    assert view["count"] == 2
    if view["cheapest"] is not None:
        assert view["cheapest"] <= view["till"] and view["cheapest"] < week


# ----------------------------------------------------------------------
# 8. A cooking day with leftovers
# ----------------------------------------------------------------------


async def test_a_kept_pair_gets_a_dish_that_keeps(hass: HomeAssistant, manager: Any) -> None:
    """🔄 on the day that cooks for two: always something that can be warmed up, also when
    only three dishes of the book can."""
    _book(manager, _dinners(manager, 3, keeps=True) + _dinners(manager, 12, keeps=False))
    view = await proposals.async_propose(hass, manager, USER, options={"double_meals": 1})
    cook = next(row for row in _new(view) if row.get("cooks_for"))
    slot = (cook["date"], DINNER)
    for _ in range(10):
        view = await proposals.async_change(hass, manager, USER, view["id"], "reroll", [slot])
        row = next(r for r in view["rows"] if r["date"] == cook["date"])
        assert row["cooks_for"] == cook["cooks_for"] and view["count"] == 7
        proposal = manager.proposals[USER]
        recipe = manager.recipe(row["recipe_id"]) or proposal.drafts[row["recipe_id"]]
        assert planner.keeps(recipe), recipe["name"]


# ----------------------------------------------------------------------
# 9. The note about meat
# ----------------------------------------------------------------------


def test_meat_of_the_days_before_is_not_the_proposals(
    manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three dinners with meat last weekend say nothing about the new week."""
    _options(monkeypatch, manager, **{CONF_DIET: "flexitarisch"})
    for offset, name in enumerate(
        ("Spaghetti Bolognese", "Chili con Carne", "Hähnchen-Reis-Pfanne"), 3
    ):
        assert is_meat(_named(manager, name))
        _plan(manager, TODAY - timedelta(days=offset), name, cooked=True)
    _book(manager, [r for r in manager.recipes.values() if not is_meat(r)] + _meat(manager))
    rng = random.Random(1)
    problem = planner.build_problem(manager, planner.Request(TODAY, 5, [DINNER]), rng)
    solution = planner.solve(problem, rng)
    assert "meat" not in planner.report(problem, solution).relaxed


def _meat(manager: Any) -> list[dict[str, Any]]:
    """The dishes that are planned (they stay in the book)."""
    ids = {entry["recipe_id"] for meals in manager.plan.values() for entry in meals.values()}
    return [r for r in manager.recipes.values() if r["id"] in ids]


# ----------------------------------------------------------------------
# 10. Time to cook, the start, and dishes of one family
# ----------------------------------------------------------------------


def test_max_time_for_drafts(manager: Any) -> None:
    """A variant takes as long as any other dish."""
    base = _named(manager, "Linsensuppe")
    drafts = [
        {**base, "id": rid, "name": rid, "total_time": minutes, "variant_of": rid}
        for rid, minutes in (("quick", 15), ("slow", 90))
    ]
    request = planner.Request(TODAY, 2, [DINNER], max_time=20, drafts=drafts)
    problem = planner.build_problem(manager, request, random.Random(1))
    ids = {dish.id for dish in problem.dishes}
    assert "quick" in ids and "slow" not in ids


async def test_a_start_that_is_too_far(manager: Any, hass_ws_client: Any) -> None:
    """The first and the last day of the calendar give a clear answer."""
    client = await hass_ws_client(manager.hass)
    for start in ("9999-12-31", "0001-01-01"):
        await client.send_json_auto_id({"type": "essensplaner/plan_propose", "start": start})
        answer = await client.receive_json()
        assert not answer["success"] and answer["error"]["code"] == "date_too_far"
        assert "zu weit weg" in answer["error"]["message"]


def test_a_variant_is_the_same_dish(manager: Any) -> None:
    """Lentil soup and its variant are not planned in one week."""
    base = _named(manager, "Linsensuppe")
    kept = {**base, "id": "kept", "name": "Linsensuppe mit Lauch", "variant_of": base["id"]}
    draft = {**base, "id": "draft", "trial": {"origin": "variant", "base_id": base["id"]}}
    assert {planner.family_id(r) for r in (base, kept, draft)} == {base["id"]}
    _book(manager, [base, kept])
    assert len(manager.auto_plan(TODAY, 4, rng=random.Random(1), doubles=0)) == 1
