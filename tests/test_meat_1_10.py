""" "🥩 Fleisch auf dem Plan" (1.10.0): how often the household wants meat – in the week
planner, its preview, a single new suggestion, the variants and what the AI is told."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import date, timedelta
import json
import random
import re
import statistics
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.essensplaner import (
    ai_recipes,
    inventory,
    leftovers,
    options_schema as schema,
    people,
    planner,
    proposals,
    season,
    variants,
)
from custom_components.essensplaner.const import (
    AI_FEATURE_SEASON,
    CONF_BUDGET,
    CONF_COOK_DAYS,
    CONF_EXCLUDED,
    CONF_MEAT,
    CONF_STRATEGY,
    DEFAULT_AI_FEATURES,
    DEFAULT_MEAT,
    DOMAIN,
    MEAT_ANY,
    MEAT_CHOICES,
    MEAT_MOSTLY,
    MEAT_OFTEN,
    MEAT_SOMETIMES,
)
from custom_components.essensplaner.profile import (
    RECIPE_FISH,
    RECIPE_MEAT,
    WEEKDAYS,
    has_meat,
    is_meat,
    recipe_diet,
)

TODAY = date(2026, 11, 4)  # Wednesday
MONDAY = date(2026, 11, 9)
LUNCH, DINNER = "mittagessen", "abendessen"
USER = "alex"
TASK = "ai_task.koch"
FOOD = [
    ("Sahne", 200, "ml"),
    ("Blattspinat", 300, "g"),
    ("Champignons", 400, "g"),
    ("Hackfleisch", 400, "g"),
    ("Paprika", 3, ""),
    ("Zucchini", 2, ""),
    ("Brokkoli", 500, "g"),
    ("Feta", 200, "g"),
    ("Hähnchenbrust", 400, "g"),
    ("Mozzarella", 125, "g"),
    ("Karotten", 500, "g"),
    ("Tomaten", 500, "g"),
]


@pytest.fixture
def manager(setup_integration: MockConfigEntry) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **values: Any) -> None:
    merged = {**manager.options, **values}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))


def _fill_fridge(manager: Any, seed: int) -> list[str]:
    """Four things that have to go in the next days."""
    draw = random.Random(seed)
    return [
        inventory.add(
            manager,
            name,
            amount=amount,
            unit=unit,
            best_before=(TODAY + timedelta(days=draw.randint(1, 5))).isoformat(),
            location="Kühlschrank",
        )["id"]
        for name, amount, unit in draw.sample(FOOD, 4)
    ]


def _planned(manager: Any) -> list[dict[str, Any]]:
    """The recipes of the plan, one per meal."""
    return [manager.recipe(e["recipe_id"]) for day in manager.plan.values() for e in day.values()]


def _meat(recipes: Iterable[dict[str, Any]]) -> int:
    return sum(has_meat(r) for r in recipes)


def _weeks(
    manager: Any,
    seeds: int = 8,
    fridge: bool = True,
    start: date = TODAY,
    **options: Any,
) -> list[list[dict[str, Any]]]:
    """The dishes of seven dinners, planned once per seed."""
    found = []
    for seed in range(seeds):
        manager.plan, manager.shopping, manager.inventory = {}, [], []
        if fridge:
            _fill_fridge(manager, seed)
        manager.auto_plan(start, 7, rng=random.Random(seed), **options)
        found.append(_planned(manager))
    return found


def _fake_task(hass: HomeAssistant, answer: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def handler(call: ServiceCall) -> Any:
        calls.append(dict(call.data))
        return {"data": answer}

    hass.services.async_register(
        "ai_task", "generate_data", handler, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_set(TASK, "unknown", {"friendly_name": "Koch-KI"})
    return calls


async def _use(hass: HomeAssistant, entry: MockConfigEntry, **options: Any) -> Any:
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await hass.async_block_till_done()
    return entry.runtime_data


# ----------------------------------------------------------------------
# What counts
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("choice", "weeks", "limit", "goals"),
    [
        (MEAT_ANY, [7], None, [0]),
        (MEAT_SOMETIMES, [7], None, [2]),
        (MEAT_OFTEN, [7], None, [5]),
        (MEAT_MOSTLY, [7], None, [6]),
        (MEAT_OFTEN, [5, 2], None, [3, 2]),  # Wednesday to Tuesday: five of seven, not four
        (MEAT_SOMETIMES, [1], None, [0]),
        (MEAT_OFTEN, [1], None, [1]),
        (MEAT_MOSTLY, [14], None, [13]),
        (MEAT_MOSTLY, [7, 7], 2, [2, 2]),
        (MEAT_SOMETIMES, [5, 2], 2, [2, 0]),
    ],
)
def test_goals(choice: str, weeks: list[int], limit: int | None, goals: list[int]) -> None:
    """The share of the main meals of each week; rounding is made up for a week later."""
    assert planner.meat_goals(planner.MEAT_SHARE[choice], weeks, limit) == goals


def _dish(name: str, *ingredients: str) -> dict[str, Any]:
    return {"name": name, "ingredients": [{"name": i} for i in ingredients], "tags": []}


def test_what_is_meat() -> None:
    """Meat on the plate: no fish, nothing made of plants, not only the broth."""
    assert has_meat(_dish("Bolognese", "Hackfleisch", "Nudeln"))
    assert has_meat(_dish("Eintopf", "Rinderbrühe", "Mettwurst"))
    broth = _dish("Kartoffelsuppe", "Kartoffeln", "Rinderbrühe")
    assert is_meat(broth) and not has_meat(broth)
    for name in ("Lachs", "Veggie-Hack", "Tofu", "Linsen"):
        assert not has_meat(_dish("Pfanne", name, "Reis")), name


def test_kinds_of_meat() -> None:
    """The variety tells chicken, mince, beef, pork and sausage apart."""

    def protein(name: str, *ingredients: str) -> str:
        return planner.features_of(_dish(name, *ingredients)).protein

    assert protein("Pasta", "Rinderhackfleisch") == "hack"
    assert protein("Pfanne", "Hähnchenbrust") == "gefluegel"
    assert protein("Rouladen", "Rinderrouladen") == "rind"
    assert protein("Carbonara", "Bacon") == "schwein"
    assert protein("Kartoffelsalat", "Würstchen") == "wurst"
    assert protein("Risotto", "Reis", "Rinderbrühe") != "rind"


# ----------------------------------------------------------------------
# The week planner
# ----------------------------------------------------------------------


async def test_often_is_the_default(manager: Any) -> None:
    """Nothing chosen: about two of three dinners have meat – with starter recipes, over
    fixed weeks with four things in the fridge."""
    assert CONF_MEAT not in manager.options and manager.meat_wish == DEFAULT_MEAT == MEAT_OFTEN
    weeks = _weeks(manager)
    counts = [_meat(week) for week in weeks]
    assert statistics.mean(counts) >= 4.5 and min(counts) >= 4, counts


@pytest.mark.parametrize(
    ("choice", "least", "most"), [(MEAT_SOMETIMES, 2.0, 3.5), (MEAT_MOSTLY, 5.0, 7.0)]
)
async def test_other_choices(
    manager: Any, monkeypatch: pytest.MonkeyPatch, choice: str, least: float, most: float
) -> None:
    """The setting and the choice for one plan do the same."""
    counts = [_meat(week) for week in _weeks(manager, meat=choice)]
    assert least <= statistics.mean(counts) <= most, counts
    _options(monkeypatch, manager, **{CONF_MEAT: choice})
    assert [_meat(week) for week in _weeks(manager)] == counts


async def test_almost_always_without_a_fridge(manager: Any) -> None:
    """Nothing has to go: six of seven."""
    counts = [_meat(week) for week in _weeks(manager, 5, fridge=False, meat=MEAT_MOSTLY)]
    assert min(counts) >= 6, counts


async def test_any_is_the_old_week(manager: Any) -> None:
    """ "Egal": no goal, no points – mostly vegetarian, because that is cheap."""
    problem = planner.build_problem(
        manager, planner.Request(TODAY, 7, (DINNER,), meat=MEAT_ANY), random.Random(1)
    )
    assert problem.meat_goals == {} and problem.meat_points == 0 and problem.rescue == 1.0
    counts = [_meat(week) for week in _weeks(manager, meat=MEAT_ANY)]
    assert statistics.mean(counts) < 3.5, counts


async def test_variety_with_meat(manager: Any) -> None:
    """Not mince four times: the kinds of meat change, and fish keeps its place."""
    weeks = _weeks(manager, 12)
    kinds = [Counter(planner.features_of(r).protein for r in week if has_meat(r)) for week in weeks]
    assert max(max(count.values()) for count in kinds) <= 3, kinds
    assert statistics.mean(max(count.values()) for count in kinds) <= 2.5
    assert statistics.mean(len(count) for count in kinds) >= 2.5
    assert all(len({r["id"] for r in week}) == 7 for week in weeks)
    assert any(recipe_diet(r) == RECIPE_FISH for week in weeks for r in week)


async def test_food_that_has_to_go_stays_first(manager: Any) -> None:
    """Meat costs (almost) nothing that is in the fridge: compared with "Egal"."""

    def saved(choice: str) -> float:
        found = []
        for seed in range(10):
            manager.plan, manager.shopping, manager.inventory = {}, [], []
            items = _fill_fridge(manager, seed)
            manager.auto_plan(TODAY, 7, rng=random.Random(seed), meat=choice)
            pools = inventory.pools(manager)
            start = {pool.item["id"]: pool.amount for pool in pools}
            inventory.reserve(manager, pools, TODAY, 8)
            left = {pool.item["id"]: pool.amount for pool in pools}
            found.append(sum(left[item] <= 0.5 * start[item] for item in items))
        return statistics.mean(found)

    assert saved(MEAT_OFTEN) >= saved(MEAT_ANY) - 0.25


async def test_small_budget_has_meat(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tight budget makes the meat cheap, it does not take it away – and the week does not
    get much dearer than without the wish."""
    _options(monkeypatch, manager, **{CONF_BUDGET: 40})

    def plan(choice: str) -> tuple[float, float]:
        counts, tills = [], []
        for seed in range(6):
            manager.plan, manager.shopping, manager.inventory = {}, [], []
            _fill_fridge(manager, seed)
            manager.auto_plan(TODAY, 7, rng=random.Random(seed), meat=choice)
            counts.append(_meat(_planned(manager)))
            tills.append(manager.purchase(TODAY, 7)["total_price"])
        return statistics.mean(counts), statistics.mean(tills)

    meat, till = plan(MEAT_OFTEN)
    _, cheapest = plan(MEAT_ANY)
    assert meat >= 3.5 and till <= 1.2 * cheapest
    _options(monkeypatch, manager, **{CONF_BUDGET: 40, CONF_STRATEGY: "cheap"})
    assert plan(MEAT_OFTEN)[0] >= 3.0


@pytest.mark.parametrize("diet", ["pescetarisch", "vegetarisch", "vegan"])
async def test_diets_without_meat(manager: Any, monkeypatch: pytest.MonkeyPatch, diet: str) -> None:
    """The setting does nothing, and the preview does not show it."""
    _options(monkeypatch, manager, diet=diet, **{CONF_MEAT: MEAT_MOSTLY})
    assert manager.meat_wish == MEAT_ANY and manager.meat_factor(TODAY, DINNER) == 1.0
    assert proposals.default_options(manager)["meat"] is None
    problem = planner.build_problem(
        manager, planner.Request(TODAY, 7, (DINNER,), meat=MEAT_MOSTLY), random.Random(1)
    )
    assert not problem.meat_goals and not problem.meat_points
    for week in _weeks(manager, 2, meat=MEAT_MOSTLY):
        assert len(week) == 7
        assert not any(recipe_diet(r) == RECIPE_MEAT for r in week)


async def test_somebody_without_meat_at_the_table(manager: Any) -> None:
    """The strictest diet at the table decides."""
    sam = people.add_person(manager, "Sam")
    people.save_person(manager, sam, {"diet": "vegetarisch"})
    assert manager.meat_wish == MEAT_ANY
    assert proposals.default_options(manager)["meat"] is None


@pytest.mark.parametrize("choice", [MEAT_OFTEN, MEAT_MOSTLY])
async def test_the_limit_of_flexitarians_wins(
    manager: Any, monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    """At most two dishes with meat a week, whatever is wanted – and now also two."""
    _options(monkeypatch, manager, diet="flexitarisch", **{CONF_MEAT: choice})
    for week in _weeks(manager, 4, start=MONDAY):
        assert sum(is_meat(r) for r in week) <= 2
        assert _meat(week) >= 1
    # a new suggestion for one day, too
    manager.plan, manager.inventory = {}, []
    meat = [r for r in manager.recipes.values() if has_meat(r) and manager._fits_meal(r, DINNER)]
    veggie = [r for r in manager.recipes.values() if recipe_diet(r) == "vegetarisch"]
    for offset, recipe in enumerate((meat[0], *veggie[:4])):
        manager.plan_meal(MONDAY + timedelta(days=offset), DINNER, recipe=recipe)
    assert manager.meat_factor(MONDAY + timedelta(days=5), DINNER) > 1.0
    manager.plan_meal(MONDAY + timedelta(days=1), DINNER, recipe=meat[1])
    assert manager.meat_factor(MONDAY + timedelta(days=5), DINNER) == 1.0


async def test_flexitarians_from_wednesday_on(
    manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seven days in two calendar weeks: two dishes with meat, not two in each of them – and
    no more fish than without the wish."""
    _options(monkeypatch, manager, diet="flexitarisch")
    assert planner.meat_share(manager, [DINNER]) == pytest.approx(2 / 7)
    assert planner.meat_share(manager, [LUNCH, DINNER]) == pytest.approx(2 / 14)
    assert planner.meat_share(manager, ["fruehstueck"]) == 0.0
    counts = [_meat(week) for week in _weeks(manager, 6)]
    assert statistics.mean(counts) <= 2.5 and max(counts) <= 3, counts

    def fish(choice: str) -> float:
        request = planner.Request(TODAY, 7, (DINNER,), meat=choice)
        problem = planner.build_problem(manager, request, random.Random(1))
        return sum(d.points for d in problem.dishes if d.features.protein == "fisch")

    assert fish(MEAT_OFTEN) == fish(MEAT_ANY)


async def test_meat_that_is_never_cooked(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """ "Fleisch" under "Nie vorschlagen" (or somebody does not like it): the default does not
    fill the week with chicken and sausages instead. One kind of meat is no such wish."""
    _options(monkeypatch, manager, **{CONF_EXCLUDED: "Pilze, Hackfleisch"})
    assert manager.meat_wish == MEAT_OFTEN and people.people_view(manager)["meat"] is True
    _options(monkeypatch, manager, **{CONF_EXCLUDED: "Pilze, Fleisch"})
    assert manager.meat_wish == MEAT_ANY and planner.meat_text(manager, [DINNER]) == ""
    assert proposals.default_options(manager)["meat"] is None
    assert people.people_view(manager)["meat"] is False  # the row in the profile says so
    counts = [_meat(week) for week in _weeks(manager, 4)]
    assert statistics.mean(counts) <= 3, counts
    _options(monkeypatch, manager, **{CONF_EXCLUDED: ""})
    sam = people.add_person(manager, "Sam")
    people.save_person(manager, sam, {"dislikes": ["Fleisch"]})
    assert manager.meat_wish == MEAT_ANY


async def test_own_dishes_with_an_unknown_kind_of_meat(manager: Any) -> None:
    """Kebab, liver and rabbit are not the same kind only because nobody knows it."""
    names = {"Leber mit Apfel": "Kalbsleber", "Kaninchen in Senf": "Kaninchen"}
    names |= {"Döner": "Dönerfleisch", "Wildragout": "Wildfleisch", "Gyros": "Gyrosfleisch"}
    for name, meat in names.items():
        recipe = manager.add_recipe({"name": name, "ingredients": [f"400 g {meat}"]})
        assert has_meat(recipe) and planner.features_of(recipe).protein == "", name
    request = planner.Request(MONDAY, 7, (DINNER,), meat=MEAT_OFTEN)
    problem = planner.build_problem(manager, request, random.Random(1))
    chosen = [i for i, d in enumerate(problem.dishes) if d.name in names]
    assert planner._Rater(problem).meat_missing([*chosen, -1, -1], {}) == 0


async def test_no_dish_with_meat_in_the_book(manager: Any) -> None:
    """Nothing to choose from: the week is full anyway."""
    for rid in [r["id"] for r in manager.recipes.values() if is_meat(r)]:
        manager.recipes.pop(rid)
    for week in _weeks(manager, 2, meat=MEAT_MOSTLY):
        assert len(week) == 7 and not _meat(week)


async def test_planned_meals_count(manager: Any) -> None:
    """The meals that are planned already are part of the week – with and without meat."""
    dishes = [r for r in manager.recipes.values() if manager._fits_meal(r, DINNER)]
    meat = [r for r in dishes if has_meat(r)]
    veggie = [r for r in dishes if not is_meat(r) and recipe_diet(r) != RECIPE_FISH]

    def goals() -> dict[int, int]:
        request = planner.Request(MONDAY, 7, (DINNER,), meat=MEAT_OFTEN)
        return planner.build_problem(manager, request, random.Random(1)).meat_goals

    assert list(goals().values()) == [5]
    for offset in range(3):
        manager.plan_meal(MONDAY + timedelta(days=offset), DINNER, recipe=meat[offset])
    assert list(goals().values()) == [2]
    for offset in range(3):
        manager.plan_meal(MONDAY + timedelta(days=offset), DINNER, recipe=veggie[offset])
    assert list(goals().values()) == [5]  # only four days are left: as many as possible
    # breakfast is no main meal
    manager.plan.clear()
    request = planner.Request(MONDAY, 7, ("fruehstueck",), meat=MEAT_MOSTLY)
    problem = planner.build_problem(manager, request, random.Random(1))
    assert not any(problem.meat_goals.values())


async def test_leftovers_and_portions_count(manager: Any) -> None:
    """The second day of a dish with meat and cooked portions of one are meals with meat."""
    goal = 5
    for seed in range(4):
        manager.plan, manager.shopping, manager.inventory = {}, [], []
        manager.auto_plan(MONDAY, 7, rng=random.Random(seed), doubles=2)
        week = [e for day in manager.plan.values() for e in day.values()]
        assert sum(1 for e in week if e.get("leftover_of")) == 2
        assert goal - 1 <= _meat(_planned(manager)) <= goal + 1
    manager.plan, manager.inventory = {}, []
    goulash = manager.get_recipe_by_name("Rindergulasch")
    manager.plan_meal(TODAY - timedelta(days=1), DINNER, recipe=goulash)
    item = leftovers.add_portions(manager, TODAY - timedelta(days=1), DINNER, 2, "kuehlschrank")
    request = planner.Request(TODAY, 7, (DINNER,), meat=MEAT_OFTEN)
    problem = planner.build_problem(manager, request, random.Random(1))
    portion = next(d for d in problem.dishes if d.portion == item["id"])
    assert portion.with_meat
    rater = planner._Rater(problem)
    chosen = [-1] * len(problem.slots)
    missing = rater.meat_missing(chosen, {})
    chosen[0] = problem.dishes.index(portion)
    assert rater.meat_missing(chosen, {}) == missing - 1
    assert rater.meat_missing(chosen, {1: 0}) == missing - 2


async def test_mottos(manager: Any) -> None:
    """ "Vegetarisch" switches the wish off, the others keep it."""
    for week in _weeks(manager, 2, motto="vegetarisch", meat=MEAT_MOSTLY):
        assert not _meat(week)
    counts = [_meat(week) for week in _weeks(manager, 4, motto="ofen")]
    assert statistics.mean(counts) >= 4, counts


async def test_days_without_cooking_are_no_meals(
    manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five days to cook: the goal is a share of the meals there are."""
    cook = [day for day in WEEKDAYS if day not in ("sat", "sun")]
    _options(monkeypatch, manager, **{CONF_COOK_DAYS: cook})
    request = planner.Request(MONDAY, 7, (DINNER,), meat=MEAT_OFTEN)
    problem = planner.build_problem(manager, request, random.Random(1))
    assert sum(problem.meat_goals.values()) <= 5


# ----------------------------------------------------------------------
# One new suggestion
# ----------------------------------------------------------------------


async def test_one_new_suggestion(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """🔄 for one day looks at the days around: more meat while it is missing, none extra
    when there is enough."""
    dishes = [r for r in manager.recipes.values() if manager._fits_meal(r, DINNER)]
    meat = [r for r in dishes if has_meat(r)]
    veggie = [r for r in dishes if recipe_diet(r) not in (RECIPE_MEAT, RECIPE_FISH)]
    day = MONDAY + timedelta(days=3)

    def share(rng: random.Random) -> float:
        found = [manager.suggest(1, meal=DINNER, around=day, rng=rng)[0] for _ in range(60)]
        return _meat(found) / len(found)

    for offset, recipe in zip((0, 1, 2, 4, 5, 6), veggie, strict=False):
        manager.plan_meal(MONDAY + timedelta(days=offset), DINNER, recipe=recipe)
    # what is on this day now does not count
    manager.plan_meal(day, DINNER, recipe=meat[0])
    assert manager.meat_factor(day, DINNER) > 1.0
    assert manager.meat_factor(day, "fruehstueck") == 1.0
    wanted = share(random.Random(1))
    assert wanted >= 0.75
    _options(monkeypatch, manager, **{CONF_MEAT: MEAT_ANY})
    assert manager.meat_factor(day, DINNER) == 1.0
    assert share(random.Random(1)) < wanted
    _options(monkeypatch, manager, **{CONF_MEAT: MEAT_OFTEN})
    for offset, recipe in zip((0, 1, 2, 4, 5, 6), meat[1:], strict=False):
        manager.plan_meal(MONDAY + timedelta(days=offset), DINNER, recipe=recipe)
    assert manager.meat_factor(day, DINNER) == 1.0
    result = manager.replan_meal(day, DINNER)
    assert result["entry"]["recipe_id"] != meat[0]["id"]


async def test_one_new_suggestion_rescues_food(
    manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The missing meat does not push back the dishes with what has to go tomorrow."""
    inventory.add(
        manager, "Feta", amount=200, unit="g", best_before="2026-11-05", location="Kühlschrank"
    )

    def weights(choice: str) -> dict[str, float]:
        _options(monkeypatch, manager, **{CONF_MEAT: choice})
        ctx = manager._suggest_context(TODAY, meal=DINNER)
        ctx["meat"] = manager.meat_factor(TODAY, DINNER)
        return {
            name: manager._suggest_weight(manager.get_recipe_by_name(name), ctx)
            for name in ("Lasagne", feta, "Kürbissuppe")
        }

    feta = next(
        r["name"]
        for r in manager.recipes.values()
        if manager._fits_meal(r, DINNER)
        and recipe_diet(r) == "vegetarisch"
        and any(i["name"] == "Feta" and (i["amount"] or 0) >= 100 for i in r["ingredients"])
    )
    before, now = weights(MEAT_ANY), weights(MEAT_OFTEN)
    assert now["Lasagne"] / now[feta] == pytest.approx(before["Lasagne"] / before[feta])
    assert now["Kürbissuppe"] == pytest.approx(before["Kürbissuppe"])
    assert now["Lasagne"] > 2 * before["Lasagne"]


# ----------------------------------------------------------------------
# The setting, the preview and the service
# ----------------------------------------------------------------------


async def test_the_setting(
    hass: HomeAssistant, setup_integration: MockConfigEntry, hass_ws_client: Any
) -> None:
    """Default "Oft", four choices in German, saved by the panel."""
    field = schema.FIELD_MAP[CONF_MEAT]
    assert field.default == MEAT_OFTEN and list(field.choices) == MEAT_CHOICES
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/get_settings"})
    result = (await client.receive_json())["result"]
    assert result["values"][CONF_MEAT] == MEAT_OFTEN
    assert [(c["value"], c["label"]) for c in result["choices"]["meat"]] == [
        ("any", "Egal"),
        ("sometimes", "Ab und zu"),
        ("often", "Oft"),
        ("mostly", "Fast immer"),
    ]
    save = {"type": f"{DOMAIN}/save_settings", "values": {CONF_MEAT: "immer"}}
    await client.send_json({"id": 2, **save})
    answer = (await client.receive_json())["result"]
    assert not answer["saved"] and CONF_MEAT in answer["errors"]
    save["values"] = {CONF_MEAT: MEAT_MOSTLY}
    await client.send_json({"id": 3, **save})
    assert (await client.receive_json())["result"]["saved"]
    await hass.async_block_till_done()
    assert setup_integration.runtime_data.meat_wish == MEAT_MOSTLY


async def test_an_unknown_value_is_the_default(
    manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _options(monkeypatch, manager, **{CONF_MEAT: "täglich"})
    assert manager.meat_wish == DEFAULT_MEAT


async def test_the_preview(hass: HomeAssistant, manager: Any, hass_ws_client: Any) -> None:
    """ "Anders planen" → Fleisch: the week is planned anew, says how much meat it has and is
    taken over as it is shown."""
    client = await hass_ws_client(hass)
    number = 0

    async def ask(command: str, **data: Any) -> dict[str, Any]:
        nonlocal number
        number += 1
        await client.send_json({"id": number, "type": f"{DOMAIN}/{command}", **data})
        answer = await client.receive_json()
        assert answer["success"], answer
        return answer["result"]

    view = await ask("plan_propose", start=MONDAY.isoformat(), days=7)
    assert view["options"]["meat"] == MEAT_OFTEN
    assert view["meat"]["of"] == 7 and view["meat"]["count"] >= 4
    draft = {"proposal_id": view["id"], "action": "options"}
    view = await ask("plan_draft", **draft, options={"meat": MEAT_MOSTLY})
    assert view["options"]["meat"] == MEAT_MOSTLY and view["meat"]["count"] >= 5
    view = await ask("plan_draft", **draft, options={"meat": "immer"})  # unknown: unchanged
    assert view["options"]["meat"] == MEAT_MOSTLY
    view = await ask("plan_draft", **draft, options={"motto": "vegetarisch"})
    assert view["meat"] is None
    view = await ask("plan_draft", **draft, options={"motto": None})
    count = view["meat"]["count"]
    assert count >= 5
    await ask("plan_apply", proposal_id=view["id"])
    assert _meat(_planned(manager)) == count and len(_planned(manager)) == 7
    view = await ask("plan_propose", start="2026-11-16", days=7, options={"meat": MEAT_ANY})
    assert view["options"]["meat"] == MEAT_ANY and view["meat"] is None


async def test_the_preview_without_meat(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vegetarians have no such choice, also not by hand."""
    _options(monkeypatch, manager, diet="vegetarisch")
    view = await proposals.async_propose(hass, manager, USER, options={"meat": MEAT_MOSTLY})
    assert view["options"]["meat"] is None and view["meat"] is None


async def test_the_note_about_the_budget(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cheapest week has less meat: the note says so."""
    note = proposals._budget_note(28.0, 34.0, 30.0, 7, meat=True)
    assert note == (
        "4,00 € über dem Budget für diese Tage. Günstiger geht es ab etwa 28,00 €, dann mit "
        "weniger Fleisch."
    )
    assert "Fleisch" not in proposals._budget_note(28.0, 34.0, 30.0, 7)
    # and it is looked for without the wish – what the note says has to be true
    _options(monkeypatch, manager, **{CONF_BUDGET: 30})
    seen: list[str | None] = []
    build = planner.build_problem

    def spy(manager: Any, request: Any, rng: Any = None) -> Any:
        seen.append(request.meat)
        return build(manager, request, rng)

    monkeypatch.setattr(planner, "build_problem", spy)
    view = await proposals.async_propose(hass, manager, USER, start=MONDAY)
    assert seen == [MEAT_OFTEN, MEAT_ANY]
    assert view["meat"]["count"] >= 3 and manager.proposals[USER].less_meat
    for rid in [r["id"] for r in manager.recipes.values() if is_meat(r)]:
        manager.recipes.pop(rid)
    _options(monkeypatch, manager, **{CONF_BUDGET: 10})
    view = await proposals.async_propose(hass, manager, USER, start=MONDAY)
    assert view["meat"]["count"] == 0 and view["cheapest"] is not None
    assert not manager.proposals[USER].less_meat


async def test_the_service(hass: HomeAssistant, manager: Any) -> None:
    """auto_plan: meat for this plan only."""
    data = {"start_date": MONDAY.isoformat(), "days": 7, "meat": MEAT_MOSTLY}
    await hass.services.async_call(DOMAIN, "auto_plan", data, blocking=True, return_response=True)
    assert len(_planned(manager)) == 7 and _meat(_planned(manager)) >= 5
    assert manager.meat_wish == MEAT_OFTEN
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, "auto_plan", {**data, "meat": "immer"}, blocking=True, return_response=True
        )


# ----------------------------------------------------------------------
# The AI and the variants
# ----------------------------------------------------------------------


async def test_the_wish_in_words(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    text = planner.meat_text
    assert text(manager, [DINNER]) == "oft: etwa zwei von drei Hauptmahlzeiten mit Fleisch"
    assert text(manager, [DINNER], MEAT_MOSTLY).startswith("fast immer")
    assert text(manager, [DINNER], MEAT_ANY) == ""
    assert text(manager, ["fruehstueck"]) == ""
    assert text(manager, [DINNER], motto="vegetarisch") == ""
    _options(monkeypatch, manager, diet="flexitarisch")
    assert text(manager, [DINNER]) == "2 Gerichte mit Fleisch pro Woche, nicht mehr"
    _options(monkeypatch, manager, diet="vegan")
    assert text(manager, [DINNER], MEAT_MOSTLY) == ""


async def test_the_week_plan_of_the_ai(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The AI is told the wish, sees which dishes have meat and gets enough of them – and
    nothing personal."""
    calls = _fake_task(hass, {"plan": [], "order": [], "notes": ""})
    features = [*DEFAULT_AI_FEATURES, AI_FEATURE_SEASON]
    manager = await _use(hass, setup_integration, ai_entity=TASK, ai_features=features)
    sam = people.add_person(manager, "Sam")
    people.save_person(manager, sam, {"dislikes": ["Oliven"]})
    manager.plan_meal(MONDAY, DINNER, title="Essen bei Oma in Musterstadt")
    await season.async_auto_plan(hass, manager, MONDAY, 7, meals=[DINNER], ai=True)
    prompt = calls[0]["instructions"]
    data = json.loads(prompt.split("Daten (JSON):\n", 1)[1].rsplit("\n\n", 1)[0])
    assert data["meat"] == "oft: etwa zwei von drei Hauptmahlzeiten mit Fleisch"
    rows = {row["id"]: row for row in data["candidates"]}
    marked = {rid for rid, row in rows.items() if row.get("meat")}
    assert marked == {rid for rid in rows if has_meat(manager.recipes[rid])}
    assert len(marked) >= 0.6 * len(rows)
    for day in data["days"]:
        assert not day.get("candidates") or marked & set(day["candidates"])
    for secret in ("Sam", "Oma", "Musterstadt", sam):  # ("Samstag" is none)
        assert not re.search(rf"\b{secret}\b", prompt), secret


async def test_breakfast_for_the_ai(manager: Any) -> None:
    """The dishes with meat do not take the place of what there is for breakfast."""
    meals = ["fruehstueck", DINNER]

    def breakfast(choice: str) -> int:
        found = season.ai_candidates(manager, MONDAY, 7, meals, None, None, meat=choice)
        return sum(manager._fits_meal(recipe, "fruehstueck") for recipe in found)

    assert breakfast(MEAT_ANY) > 0
    assert all(breakfast(choice) >= breakfast(MEAT_ANY) for choice in MEAT_CHOICES)


async def test_the_ai_without_a_wish(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """ "Egal" and vegetarians: not a word about meat in the data."""
    for options in ({CONF_MEAT: MEAT_ANY}, {CONF_MEAT: MEAT_MOSTLY, "diet": "vegetarisch"}):
        _options(monkeypatch, manager, **options)
        candidates = season.ai_candidates(manager, MONDAY, 7, [DINNER], None, None)
        data = season.ai_payload(manager, MONDAY, 7, [DINNER], candidates, None, None)
        assert "meat" not in data and not any("meat" in row for row in data["candidates"])
        assert "fleisch" not in ai_recipes.invent_payload(manager, MONDAY, 7, [DINNER], 1)


async def test_new_dishes_of_the_ai(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    data = ai_recipes.invent_payload(manager, MONDAY, 7, [DINNER], 1)
    assert data["fleisch"].startswith("oft")
    data = ai_recipes.invent_payload(manager, MONDAY, 7, [DINNER], 1, meat=MEAT_SOMETIMES)
    assert data["fleisch"].startswith("ab und zu")
    data = ai_recipes.invent_payload(manager, MONDAY, 7, [DINNER], 1, motto="vegetarisch")
    assert "fleisch" not in data
    # a variant of a dish with meat stays one – unless something else is wished for
    dish = manager.get_recipe_by_name("Lasagne")
    assert "fleisch" in variants.variant_payload(manager, dish)
    assert "fleisch" not in variants.variant_payload(manager, dish, wish="ohne Fleisch")
    veggie = next(r for r in manager.recipes.values() if recipe_diet(r) == "vegetarisch")
    assert "fleisch" not in variants.variant_payload(manager, veggie)
    _options(monkeypatch, manager, **{CONF_MEAT: MEAT_SOMETIMES})
    assert "fleisch" not in variants.variant_payload(manager, dish)


async def test_variants_keep_the_meat(manager: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lentils on offer replace no mince where meat is wanted – lentils that have to go do."""
    manager.recipes.clear()
    recipe = manager.add_recipe(
        {
            "name": "Chili",
            "servings": 4,
            "ingredients": ["500 g Rinderhackfleisch", "2 Dosen Kidneybohnen", "1 Zwiebel"],
            "steps": ["Hackfleisch krümelig braten.", "Bohnen zugeben."],
        }
    )
    manager.add_offer("Linsen", "Lidl", 0.99)

    def names() -> list[str]:
        found = variants.swaps(manager, TODAY, 3, [DINNER], random.Random(1))
        assert all(swap.recipe["id"] == recipe["id"] for swap in found)
        return [swap.new.name for swap in found if swap.old.name == "Hackfleisch"]

    for choice, expected in (
        (MEAT_OFTEN, False),
        (MEAT_MOSTLY, False),
        (MEAT_SOMETIMES, True),
        (MEAT_ANY, True),
    ):
        _options(monkeypatch, manager, **{CONF_MEAT: choice})
        assert ("Linsen" in names()) is expected, choice
    _options(monkeypatch, manager, diet="flexitarisch", **{CONF_MEAT: MEAT_OFTEN})
    assert "Linsen" in names()  # they are glad about a day without meat
    _options(monkeypatch, manager, diet="alles", **{CONF_MEAT: MEAT_MOSTLY})
    inventory.add(manager, "500 g Linsen", best_before="2026-11-06")
    assert "Linsen" in names()
