"""What the last check of 1.9.0 found, each as it was reproduced: food that was just bought
and stood open again, numbers of the week that jumped, small recipe books, variants of a
dish, allergies in words that were read wrong, and what leaves the house for the AI."""

from __future__ import annotations

from collections import Counter
import copy
from datetime import date, datetime, timedelta
import random
from typing import Any

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import (
    ai_recipes,
    ai_sort,
    inventory,
    leftovers,
    occasions,
    planner,
    profile as prof,
    proposals,
    season,
)
from custom_components.essensplaner.const import (
    CONF_BUDGET,
    CONF_COOK_DAYS,
    CONF_STOCK_FROM_SHOPPING,
    CONF_STOCK_SHOPPING_ASK,
)
from custom_components.essensplaner.ingredients import normalize_ingredient
from custom_components.essensplaner.products import ingest_offer, save_manual

from .test_creative_1_9 import GOOD, _use, _with_ai
from .test_products_1_5 import _offer

TODAY = date(2026, 11, 4)
MONDAY = date(2026, 11, 9)
DINNER = "abendessen"
LUNCH = "mittagessen"
USER = "alex"


@pytest.fixture
def manager(setup_integration: MockConfigEntry) -> Any:
    """The manager with the starter recipes (Wednesday 2026-11-04, 10:00)."""
    return setup_integration.runtime_data


@pytest.fixture
def monday(manager: Any, freezer: Any) -> Any:
    """The same on Monday 2026-11-09."""
    _at(freezer, MONDAY)
    return manager


def _at(freezer: Any, day: date, hour: int = 10) -> None:
    freezer.move_to(datetime.fromisoformat(f"{day.isoformat()}T{hour:02d}:00:00+01:00"))


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **values: Any) -> None:
    merged = {**manager.options, **values}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))
    manager._cost_cache = {}


def _ask(monkeypatch: pytest.MonkeyPatch, manager: Any, ask: bool = True) -> None:
    _options(
        monkeypatch,
        manager,
        **{CONF_STOCK_FROM_SHOPPING: True, CONF_STOCK_SHOPPING_ASK: ask},
    )


def _day(offset: int) -> date:
    return MONDAY + timedelta(days=offset)


def _recipe(manager: Any, name: str, *ingredients: str) -> dict[str, Any]:
    return manager.add_recipe({"name": name, "servings": 2, "ingredients": list(ingredients)})


def _named(manager: Any, name: str) -> dict[str, Any]:
    return next(r for r in manager.recipes.values() if r["name"] == name)


def _plan(manager: Any, day: date, recipe: dict[str, Any], servings: int = 2) -> None:
    manager.plan_meal(day, DINNER, recipe, servings=servings)


def _list(manager: Any, start: date = MONDAY, days: int = 7) -> dict[str, str]:
    """{summary: status} of a new shopping list."""
    manager.generate_shopping_list(start, days)
    return {i["summary"]: i["status"] for i in manager.shopping}


def _open(manager: Any) -> list[str]:
    return [i["summary"] for i in manager.shopping if i["status"] != "completed"]


def _tick(manager: Any) -> None:
    for item in list(manager.shopping):
        manager.shopping_update(item["uid"], status="completed")


def _week(manager: Any, start: date = MONDAY) -> float:
    manager._till_cache = {}
    return manager.week_till(start)


# ----------------------------------------------------------------------
# 1. The shopping list and the stock
# ----------------------------------------------------------------------


@pytest.mark.parametrize("off", [3, 4, 5, 6])
@pytest.mark.parametrize("clear", [False, True])
def test_bought_meat_stays_bought(monday: Any, off: int, clear: bool) -> None:
    """The mince for Saturday was bought on Monday, as the list said: the next list does not
    ask for it again – how long it keeps is only a guess."""
    _plan(monday, _day(off), _named(monday, "Spaghetti Bolognese"))
    _list(monday)
    _tick(monday)
    paid = _week(monday)
    if clear:
        monday.shopping_clear("completed")
    for _ in range(3):
        _list(monday)
        assert _open(monday) == []
        assert _week(monday) == paid


def test_meat_with_a_date_that_is_too_early(monday: Any) -> None:
    """A date the user entered is no guess: the mince of Thursday is none for Saturday."""
    _plan(monday, _day(5), _recipe(monday, "Pfanne", "250 g Hackfleisch"))
    inventory.add(monday, "Hackfleisch", amount=250, unit="g", best_before="2026-11-12")
    assert _list(monday) == {"250 g Hackfleisch": "needs_action"}


def test_the_next_week_does_not_get_what_this_week_eats(monday: Any, freezer: Any) -> None:
    """One courgette for Saturday; the list for the next week needs one of its own."""
    _plan(monday, _day(5), _recipe(monday, "Pfanne", "1 Zucchini"))
    _plan(monday, _day(8), _recipe(monday, "Suppe", "1 Zucchini"))
    _list(monday)
    _tick(monday)
    _at(freezer, _day(4))
    assert _list(monday, _day(7)) == {"1 Zucchini": "needs_action"}
    # both are bought now: nothing is open, for none of the weeks
    _tick(monday)
    assert set(_list(monday, _day(7)).values()) <= {"completed"}


def test_the_next_week_while_this_one_waits(monday: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same when the household is asked first what goes into the stock."""
    _ask(monkeypatch, monday)
    recipe = _recipe(monday, "Pfanne", "1 Zucchini")
    _plan(monday, _day(1), recipe)
    _plan(monday, _day(8), recipe)
    _list(monday)
    _tick(monday)
    assert _list(monday, _day(7)) == {"1 Zucchini": "needs_action"}


@pytest.mark.parametrize("whole", [True, False])
def test_less_bought_than_the_list_said(
    monday: Any, monkeypatch: pytest.MonkeyPatch, whole: bool
) -> None:
    """ "Nur 300 g bekommen" in the review: the other 300 g are open again."""
    _ask(monkeypatch, monday)
    _plan(monday, _day(1), _recipe(monday, "Gulasch", "600 g Rindergulasch"))
    _list(monday)
    _tick(monday)
    uid = monday.shopping[0]["uid"]
    amount = 600 if whole else 300
    inventory.shopping_apply(monday, [{"uid": uid, "amount": amount, "unit": "g", "pack": None}])
    _list(monday)
    assert _open(monday) == ([] if whole else ["300 g Rindergulasch"])


def test_cooked_and_then_a_new_list(monday: Any, freezer: Any) -> None:
    """400 g mince and 3 onions are there, the second meal needs 250 g and 2: nothing is
    open – the meal that was cooked today needs nothing any more."""
    recipe = _recipe(monday, "Pfanne", "250 g Hackfleisch", "2 Zwiebeln")
    _plan(monday, MONDAY, recipe)
    _plan(monday, _day(2), recipe)
    _list(monday)
    _tick(monday)
    _at(freezer, MONDAY, 20)
    monday.mark_cooked(None, MONDAY, DINNER)
    inventory.add(monday, "Hackfleisch", amount=150, unit="g", best_before="2026-11-12")
    inventory.add(monday, "rote Zwiebel", amount=1)
    _list(monday)
    assert _open(monday) == []


def test_the_packs_of_the_first_purchase(monday: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two packs were taken and more is needed: the open item starts with what is missing."""
    _ask(monkeypatch, monday, ask=False)
    recipe = _recipe(monday, "Pfanne", "250 g Hackfleisch")
    _plan(monday, _day(1), recipe)
    _list(monday)
    monday.shopping_set_count(monday.shopping[0]["uid"], 2)
    _tick(monday)
    _plan(monday, _day(1), recipe, servings=6)
    _list(monday)
    item = next(i for i in monday.shopping if i["status"] != "completed")
    assert (item["summary"], item.get("count")) == ("250 g Hackfleisch", None)


def test_everything_bought_and_cooked_as_planned(monday: Any, freezer: Any) -> None:
    """An item with two units, a pinch and a spoon: nothing is open after cooking."""
    first = _recipe(monday, "Erstes", "2 Zwiebeln", "1 EL Butter", "1 Prise Muskat")
    second = _recipe(monday, "Zweites", "250 g Zwiebeln", "50 g Butter", "2 TL Paprikapulver")
    _plan(monday, MONDAY, first)
    _plan(monday, _day(2), second)
    _plan(monday, _day(3), first)
    _list(monday)
    _tick(monday)
    paid = _week(monday)
    for day in (MONDAY, _day(2), _day(3)):
        _at(freezer, day, 20)
        monday.mark_cooked(None, day, DINNER)
        _list(monday)
        assert _open(monday) == [], day
        assert _week(monday) == pytest.approx(paid, abs=0.02), day


# ----------------------------------------------------------------------
# 2. What the week costs
# ----------------------------------------------------------------------


def test_paid_is_paid(monday: Any, freezer: Any) -> None:
    """An offer after the purchase does not change what was paid."""
    _plan(monday, _day(2), _recipe(monday, "Topf", "500 g Rindergulasch", "200 g Gouda"))
    _list(monday)
    _tick(monday)
    paid = _week(monday)
    assert paid > 0
    _at(freezer, _day(1))
    monday.add_offer("Rindergulasch", "Lidl", 0.99, "500 g", _day(1), _day(5))
    assert _week(monday) == paid
    _list(monday, _day(1), 6)
    assert _open(monday) == []
    assert _week(monday) == paid


def test_the_same_dish_in_two_weeks(monday: Any) -> None:
    """The shopping of this week is paid by this week."""
    dish = _named(monday, "Spaghetti Bolognese")
    _plan(monday, _day(1), dish)
    _plan(monday, _day(8), dish)
    _list(monday)
    listed = _week(monday)
    _tick(monday)
    assert _week(monday) == listed
    monday.shopping_clear("completed")
    assert _week(monday) == listed


def test_an_occasion_with_its_own_list(monday: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ticking off one item does not make the week cheaper."""
    _options(monkeypatch, monday, **{CONF_BUDGET: 30})
    dishes = [r for r in monday.recipes.values() if monday._fits_meal(r, DINNER)][:2]
    occasion = occasions.create_occasion(monday, "Geburtstag", _day(4).isoformat(), guests=4)
    for recipe in dishes:
        occasions.add_item(monday, occasion["id"], {"recipe_id": recipe["id"]})
    monday.generate_shopping_list(MONDAY, 1, occasion_id=occasion["id"])
    listed = _week(monday)
    monday.shopping_update(monday.shopping[0]["uid"], status="completed")
    assert _week(monday) == listed
    _tick(monday)
    assert _week(monday) == listed


async def test_the_preview_counts_an_occasion_like_the_week(
    hass: HomeAssistant, monday: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Within the budget in the preview is within the budget afterwards."""
    dishes = [r for r in monday.recipes.values() if monday._fits_meal(r, DINNER)][:2]
    occasion = occasions.create_occasion(monday, "Geburtstag", _day(4).isoformat(), guests=4)
    for recipe in dishes:
        occasions.add_item(monday, occasion["id"], {"recipe_id": recipe["id"]})
    for budget in (60, 70, 80):
        _options(monkeypatch, monday, **{CONF_BUDGET: budget})
        monday.plan = {}
        view = await proposals.async_propose(
            hass, monday, USER, start=MONDAY, days=7, options={"double_meals": 0}
        )
        proposals.apply(monday, USER, view["id"])
        monday._till_cache = {}
        week = monday.week_overview(MONDAY)
        assert week["till"] - budget == pytest.approx(view["till"] - view["allowance"], abs=2.5)


def test_the_note_about_the_budget() -> None:
    """It says how much too much it is, and does not send to "Günstig planen" twice."""
    note = proposals._budget_note
    assert note(None, 29.0, 30.0, 7) is None and note(20.0, 40.0, None, 7) is None
    assert note(None, 30.4, 30.0, 7) == "0,40 € über dem Budget für diese Tage."
    assert "reichen für diese Tage nicht" in note(31.0, 34.0, 30.0, 7)
    assert note(28.0, 34.0, 30.0, 7) == (
        "4,00 € über dem Budget für diese Tage. Günstiger geht es ab etwa 28,00 €."
    )
    assert "weniger Abwechslung" in note(28.0, 34.0, 30.0, 7, True)


# ----------------------------------------------------------------------
# 3. The planner
# ----------------------------------------------------------------------


@pytest.mark.parametrize(("fresh", "ready"), [(2, 3), (3, 2)])
def test_no_cooking_day_stays_empty(
    manager: Any, monkeypatch: pytest.MonkeyPatch, fresh: int, ready: int
) -> None:
    """Five dinners, days without cooking: a day stays empty only when no dish is left."""
    dinners = [r for r in manager.recipes.values() if manager._fits_meal(r, DINNER)]
    own = [r for r in dinners if "Fertiggericht" not in r["tags"]]
    bought = [r for r in dinners if "Fertiggericht" in r["tags"]]
    cook = ["mon", "wed", "fri", "sun"]
    _options(monkeypatch, manager, **{CONF_COOK_DAYS: cook})
    for seed in range(8):
        rng = random.Random(seed)
        book = rng.sample(own, fresh) + rng.sample(bought, ready)
        manager.recipes = {r["id"]: r for r in book}
        manager.plan = {}
        manager.auto_plan(MONDAY, 7, rng=random.Random(seed))
        empty = [
            day
            for day in map(_day, range(7))
            if manager.cooks_on(day, DINNER) and DINNER not in manager.plan.get(day.isoformat(), {})
        ]
        used = {e["recipe_id"] for meals in manager.plan.values() for e in meals.values()}
        assert not empty or set(manager.recipes) == used, seed


def test_overwriting_again_and_again(manager: Any) -> None:
    """A small choice: nothing of the last plan stays next to the same dish."""
    for seed in range(4):
        manager.plan = {}
        random.seed(seed)
        sizes = []
        for _ in range(3):
            manager.auto_plan(TODAY, 14, meals=["fruehstueck"], overwrite=True)
            sizes.append(sum(len(meals) for meals in manager.plan.values()))
        last: dict[str, date] = {}
        for iso in sorted(manager.plan):
            day = date.fromisoformat(iso)
            for entry in manager.plan[iso].values():
                before = last.get(entry["recipe_id"])
                assert before is None or (day - before).days > 6, (seed, entry["title"])
                last[entry["recipe_id"]] = day
        assert sizes[2] <= sizes[0] + 1


def test_portions_are_given_out_once(manager: Any) -> None:
    """A row that cannot be stored keeps its old meal – and its portions."""
    tomorrow = TODAY + timedelta(days=1)
    rows: dict[str, str] = {}
    for name, amount in (("Chili con Carne", 2), ("Linsensuppe", 3)):
        rows[name] = leftovers.add_portions(
            manager,
            TODAY - timedelta(days=1),
            DINNER,
            amount,
            "kuehlschrank",
            title=name,
            recipe_id=_named(manager, name)["id"],
        )["id"]
    leftovers.plan_from_stock(manager, TODAY, LUNCH, rows["Chili con Carne"], 2)
    leftovers.plan_from_stock(manager, tomorrow, DINNER, rows["Linsensuppe"], 2)
    manager.apply_plan(
        [
            {"date": TODAY.isoformat(), "meal": LUNCH},
            {
                "date": TODAY.isoformat(),
                "meal": DINNER,
                "from_stock": rows["Linsensuppe"],
                "servings": 2,
            },
            {
                "date": tomorrow.isoformat(),
                "meal": DINNER,
                "from_stock": rows["Chili con Carne"],
                "servings": 2,
            },
        ],
        overwrite=True,
    )
    planned: Counter[str] = Counter()
    for meals in manager.plan.values():
        for entry in meals.values():
            if entry.get("from_stock"):
                planned[entry["title"]] += entry["servings"]
    assert planned["Linsensuppe"] <= 3 and planned["Chili con Carne"] <= 2, planned


def _variant(manager: Any, base: dict[str, Any], rid: str, name: str) -> dict[str, Any]:
    found = {**copy.deepcopy(base), "id": rid, "name": name, "variant_of": base["id"]}
    found |= {"favorite": True, "rating": 5}
    manager.recipes[rid] = found
    return found


def test_a_new_suggestion_is_another_dish(manager: Any) -> None:
    """🔄 does not answer with a variant of the dish, nor with one of the day before."""
    soup = _named(manager, "Linsensuppe")
    _variant(manager, soup, "variant", "Linsensuppe mit Lauch")
    other = _named(manager, "Lasagne")
    dinners = [r for r in manager.recipes.values() if manager._fits_meal(r, DINNER)]
    keep = {r["id"]: r for r in dinners[:8]} | {
        r["id"]: r for r in (soup, manager.recipes["variant"], other)
    }
    manager.recipes = keep
    for seed in range(30):
        manager.plan = {}
        _plan(manager, TODAY, soup)
        found = manager.replan_meal(TODAY, DINNER, rng=random.Random(seed))
        assert found["entry"]["recipe_id"] != "variant"
        manager.plan = {}
        _plan(manager, TODAY, soup)
        _plan(manager, TODAY + timedelta(days=1), other)
        found = manager.replan_meal(TODAY + timedelta(days=1), DINNER, rng=random.Random(seed))
        assert found["entry"]["recipe_id"] not in ("variant", soup["id"])


def test_a_new_dish_for_two_days_keeps(manager: Any) -> None:
    """🔄 on a day that cooks for the next one, too: something that can be warmed up."""
    tomorrow = TODAY + timedelta(days=1)
    for seed in range(30):
        manager.plan = {}
        _plan(manager, TODAY, _named(manager, "Chili con Carne"))
        manager.plan_leftover(tomorrow, DINNER, TODAY, DINNER)
        found = manager.replan_meal(TODAY, DINNER, rng=random.Random(seed))
        recipe = manager.recipe(found["entry"]["recipe_id"])
        assert planner.keeps(recipe), recipe["name"]


def test_a_variant_of_a_variant(manager: Any) -> None:
    """It is one of the first dish: only one of the three a week."""
    soup = _named(manager, "Linsensuppe")
    leek = _variant(manager, soup, "leek", "Linsensuppe mit Lauch")
    trial = manager.add_trial(leek, origin="ai", base_id="leek")
    assert planner.family_id(trial) == soup["id"]
    kept = manager.keep_trial(trial["id"])
    assert kept["variant_of"] == soup["id"]
    manager.recipes = {r["id"]: r for r in (soup, leek, kept)}
    assert len(manager.auto_plan(TODAY, 4, rng=random.Random(1))) == 1


async def test_the_ai_week_has_one_of_a_family(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The AI orders a dish and its variant in front: only one of them is planned."""
    from custom_components.essensplaner import ai

    soup = _named(manager, "Linsensuppe")
    _variant(manager, soup, "variant", "Linsensuppe mit Lauch")

    async def answer(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"plan": [], "order": [soup["id"], "variant"]}

    monkeypatch.setattr(ai, "async_ai_json", answer)
    result = await season.async_auto_plan(hass, manager, TODAY, 7, ai=True)
    titles = [row["title"] for row in result["planned"]]
    assert len({"Linsensuppe", "Linsensuppe mit Lauch"} & set(titles)) == 1


async def test_no_reason_with_a_date_that_is_over(hass: HomeAssistant, monday: Any) -> None:
    """Eggs are fine a few days after their date – "bis 12.11." on Saturday helps nobody."""
    inventory.add(monday, "Eier", amount=10, best_before=_day(3).isoformat())
    for _ in range(5):
        view = await proposals.async_propose(hass, monday, USER, start=MONDAY, days=7)
        for row in view["rows"]:
            if date.fromisoformat(row["date"]) > _day(3):
                assert not any("bis" in r for r in row["reasons"] if "Eier" in r), row


def test_warming_up_takes_no_cooking_time(manager: Any) -> None:
    """The reminder does not say "dauert 30 Minuten" for portions from the stock."""
    chili = _named(manager, "Chili con Carne")
    row = leftovers.add_portions(manager, TODAY, DINNER, 2, recipe_id=chili["id"])
    leftovers.plan_from_stock(manager, TODAY, DINNER, row["id"], 2)
    entry = manager.plan[TODAY.isoformat()][DINNER]
    assert manager.entry_view(TODAY, DINNER, entry)["total_time"] is None


# ----------------------------------------------------------------------
# 4. Allergies and diets
# ----------------------------------------------------------------------


def _read(line: str) -> tuple[set[str], str]:
    recipe = {
        "id": None,
        "name": "Gericht",
        "ingredients": [normalize_ingredient(line)],
        "steps": [],
        "tags": [],
    }
    return set(prof.recipe_allergens(recipe)), prof.recipe_diet(recipe)


@pytest.mark.parametrize(
    ("line", "allergens", "diet"),
    [
        ("Wildlachs", {"fisch"}, "pescetarisch"),
        ("2 Wildlachsfilets", {"fisch"}, "pescetarisch"),
        ("4 Hähnchenschenkel gewürzt", set(), "fleisch"),
        ("500 g Hackfleisch gewürzt", set(), "fleisch"),
        ("Gyros Gewürzmischung", set(), "vegan"),
        ("2 M-Eier", {"ei"}, "vegetarisch"),
        ("L-Eier", {"ei"}, "vegetarisch"),
        ("frische Hof-Eier", {"ei"}, "vegetarisch"),
        ("Enteneintopf", set(), "fleisch"),
        ("1 Dose Hühnereintopf", set(), "fleisch"),
        ("200 g TK-Leber", set(), "fleisch"),
        ("200 ml Sojasahne", {"soja"}, "vegan"),
        ("Asiasalat", set(), "vegan"),
        ("Asiasauce", {"gluten", "soja"}, "vegan"),
        ("Nürnberger Rostbratwurst", set(), "fleisch"),
        ("1 kg Braten", set(), "fleisch"),
        ("kalter Braten", set(), "fleisch"),
        ("Öl zum Braten", set(), "vegan"),
        ("200 g Beiried", set(), "fleisch"),
        ("500 ml Brühe (Rind)", set(), "fleisch"),
        ("500 ml Brühe (Gemüse)", set(), "vegan"),
        ("125 g Mozarella", {"laktose"}, "vegetarisch"),
        ("3 EL Soyasauce", {"gluten", "soja"}, "vegan"),
        ("Tartarsauce", {"ei"}, "vegetarisch"),
        ("500 g Spagetti", {"gluten"}, "vegan"),
        ("200 g Krustentiere", {"krebstiere"}, "pescetarisch"),
    ],
)
def test_words(line: str, allergens: set[str], diet: str) -> None:
    """Read as fish, meat, eggs … – not as something else because of a part of the word."""
    assert _read(line) == (allergens, diet)


def test_words_on_the_safe_side() -> None:
    """Better one warning too many: "Lachsfleisch", and what a town has in its name."""
    assert "fisch" in _read("150 g Lachsfleisch")[0]
    allergens, diet = _read("Nürnberger Lebkuchen")
    assert {"gluten", "nuesse"} <= allergens and diet != "fleisch"
    allergens, diet = _read("1 Wiener Apfelstrudel")
    assert "gluten" in allergens and diet != "fleisch"


async def test_a_vegan_household_gets_vegan_dishes(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Soy cream stands next to the milk in the shop – the dish is vegan all the same."""
    manager = await _use(hass, setup_integration, diet="vegan")
    for thing in ("200 ml Sojasahne", "2 EL vegane Margarine", "150 g Sojajoghurt", "200 g Tofu"):
        draft, problem = ai_recipes.check_draft(
            manager,
            {
                "name": "Gemüsetopf Nummer eins",
                "servings": 2,
                "prep_time": 15,
                "cook_time": 20,
                "ingredients": ["400 g Kartoffeln", "2 Möhren", "1 Zwiebel", thing],
                "steps": ["Alles waschen und schneiden.", "Garen und servieren."],
                "tags": [],
            },
            set(),
            [DINNER],
            2,
        )
        assert draft, (thing, problem)


async def test_the_ai_menu_respects_the_household(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """What the AI writes freely is checked like a recipe, the articles before they go out."""
    names = ("Schweinebraten", "Nusskuchen", "Walnusseis", "Wildlachs auf Toast", "Obstsalat")
    manager, _calls = await _with_ai(
        hass,
        setup_integration,
        {"items": [{"gang": "dessert", "titel": name} for name in names]},
        allergies=["nuesse"],
        diet="vegetarisch",
    )
    for name, word in (("Nussmix geröstet", "Nüsse"), ("Chips Paprika", "Chips")):
        save_manual(
            manager,
            {"store": "Lidl", "name": name, "price": 1.0, "pack": "200 g", "ingredient": word},
        )
    occasion = occasions.create_occasion(manager, "geburtstag", TODAY + timedelta(days=3), guests=8)
    products = occasions.product_candidates(manager, occasion, ["snack"])
    assert not any("Nuss" in p["title"] for p in products.get("snack", []))
    await occasions.async_suggest_menu(hass, manager, occasion, ai=True, apply=True)
    titles = {i["title"] for i in occasion["items"]}
    assert "Obstsalat" in titles
    assert not titles & set(names[:4])


# ----------------------------------------------------------------------
# 5. What leaves the house
# ----------------------------------------------------------------------


async def test_sorting_does_not_send_the_shopping_list(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """🤖 Artikel sortieren gets the ingredients of the recipe book, nothing typed."""
    manager, calls = await _with_ai(hass, setup_integration, {"products": []})
    for text in ("Kuchen für Bert Testmann", "Wein für Sam", "Pizza Musterweg 7"):
        manager.shopping_add(text)
    for number, name in enumerate(("Bergland Kuchen Classic", "Rotwein Classic", "Pizza Classic")):
        ingest_offer(manager, _offer(f"mg_{number}", name, 1.99, keys=(), kind="unknown"), None)
    await ai_sort.async_sort(hass, manager, "products")
    assert calls
    for call in calls:
        for private in ("testmann", "musterweg", "fuer sam", "für Sam"):
            assert private not in call["instructions"]


async def test_names_of_own_articles_stay_here(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "＋ Eigener Artikel" and own offers: anything can be typed there."""
    manager, calls = await _with_ai(hass, setup_integration, {"recipes": [GOOD]})
    jam = save_manual(
        manager,
        {"store": "Lidl", "name": "Marmelade von Oma Erna", "pack": "250 g", "price": 1.0},
    )
    cola = save_manual(
        manager,
        {
            "store": "Lidl",
            "name": "Cola für Bert Testmann",
            "brand": "Bert",
            "pack": "1 l",
            "price": 1.0,
            "ingredient": "Cola",
        },
    )
    inventory.add(manager, product_id=jam["id"], best_before="2026-11-06")
    manager.add_offer(
        "Hackfleisch vom Metzger Testmann", "Lidl", 3.99, "500 g", TODAY, TODAY + timedelta(days=3)
    )
    await ai_recipes.async_invent(hass, manager, TODAY, 7, [DINNER])
    occasion = occasions.create_occasion(manager, "geburtstag", TODAY + timedelta(days=3), guests=8)
    products = occasions.product_candidates(manager, occasion, ["drink"], [])
    payload = occasions.ai_payload(manager, occasion, {}, products)
    article = next(a for a in payload["artikel"] if a["id"] == cola["id"])
    assert (article["name"], article["marke"]) == ("Cola", None)
    sent = "".join(call["instructions"] for call in calls) + str(payload)
    assert "Marmelade" in sent and "Hackfleisch" in sent
    for private in ("Erna", "Testmann", "Bert"):
        assert private not in sent
