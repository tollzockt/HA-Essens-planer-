"""1.9.0 "Kreativ": recipes on trial (trials.py), the AI inventing and varying dishes
(ai_recipes.py) and variants by rules (variants.py)."""

from __future__ import annotations

from datetime import date, timedelta
import json
import random
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import intent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import (
    ai_recipes as air,
    ai_sort,
    inventory,
    occasions,
    people,
    trials,
    variants as var,
)
from custom_components.essensplaner.const import (
    AI_FEATURE_INVENT,
    AI_FEATURES,
    DEFAULT_AI_FEATURES,
    DOMAIN,
    EVENT_UPDATED,
)
from custom_components.essensplaner.ingredients import format_ingredient, normalize_ingredient
from custom_components.essensplaner.manager import EssensplanerManager, error_message
from custom_components.essensplaner.options_schema import CHOICE_LABELS_DE

TASK = "ai_task.koch"
TODAY = date(2026, 11, 4)  # a Wednesday, 10:00
DINNER = "abendessen"

GOOD: dict[str, Any] = {
    "name": "Paprika-Kokos-Nudeln",
    "description": "Cremige Nudeln mit gerösteter Paprika.",
    "servings": 2,
    "prep_time": 10,
    "cook_time": "20 Min.",
    "tags": ["Pasta", "schnell", "vegetarisch", "Instagram"],
    "ingredients": [
        "250 g Nudeln",
        "2 Paprika",
        "200 ml Kokosmilch",
        "1 Zwiebel",
        "2 EL Öl",
        "Salz",
    ],
    "steps": [
        "1. Nudeln in Salzwasser kochen.",
        "2. Paprika und Zwiebel würfeln und im Öl anbraten.",
        "3. Kokosmilch zugeben, kurz einkochen und mit den Nudeln mischen.",
    ],
    "allergens": ["Gluten"],
    "reason": "braucht die Paprika auf",
}
SECOND: dict[str, Any] = {
    **GOOD,
    "name": "Ofen-Kürbis mit Linsen",
    "tags": ["Ofen", "Herbst"],
    "ingredients": ["600 g Hokkaido-Kürbis", "150 g Linsen", "1 Zwiebel", "2 EL Olivenöl"],
    "steps": ["Kürbis im Ofen rösten.", "Linsen kochen.", "Alles mischen."],
    "allergens": [],
}


def _recipe(**changes: Any) -> dict[str, Any]:
    return {**GOOD, **changes}


def _fake_task(hass: HomeAssistant, *answers: Any) -> list[dict[str, Any]]:
    """An AI Task; its answers in this order (the last one again and again)."""
    calls: list[dict[str, Any]] = []

    async def handler(call: ServiceCall) -> Any:
        calls.append(dict(call.data))
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return {"data": answer}

    hass.services.async_register(
        "ai_task", "generate_data", handler, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_set(TASK, "unknown", {"friendly_name": "Koch-KI"})
    return calls


async def _use(hass: HomeAssistant, entry: MockConfigEntry, **options: Any) -> EssensplanerManager:
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})
    await hass.async_block_till_done()
    return entry.runtime_data


async def _with_ai(
    hass: HomeAssistant, entry: MockConfigEntry, *answers: Any, **options: Any
) -> tuple[EssensplanerManager, list[dict[str, Any]]]:
    calls = _fake_task(hass, *answers)
    manager = await _use(
        hass, entry, ai_entity=TASK, ai_features=[*DEFAULT_AI_FEATURES, "invent"], **options
    )
    return manager, calls


def _by_name(manager: EssensplanerManager, name: str) -> dict[str, Any]:
    recipe = manager.get_recipe_by_name(name)
    assert recipe is not None, name
    return recipe


def _trial(manager: EssensplanerManager, name: str = "Mondscheinpfanne", **data: Any) -> Any:
    return manager.add_trial(
        {
            "name": name,
            "servings": 2,
            "ingredients": ["300 g Topinambur", "2 Paprika", "1 Zwiebel"],
            "steps": ["Alles würfeln.", "Anbraten."],
            "tags": ["Pfanne"],
            **data,
        },
        "ai",
        reason="passt zum Wetter",
    )


# ----------------------------------------------------------------------------------
# Recipes on trial: stored apart, known by id
# ----------------------------------------------------------------------------------


async def test_trial_is_in_no_list(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """A trial is a normal recipe with its "trial" field – and in no list of recipes."""
    manager = setup_integration.runtime_data
    base = _by_name(manager, "Bami Goreng")
    before = len(manager.recipes)
    trial = manager.add_trial(
        {
            "name": "Mondscheinpfanne",
            "ingredients": ["300 g Topinambur", "1 Zwiebel"],
            "steps": "Braten.",
        },
        "variant",
        base_id=base["id"],
        reason="Topinambur muss weg",
    )
    assert trial["trial"] == {
        "origin": "variant",
        "created": "2026-11-04",
        "base_id": base["id"],
        "base_name": "Bami Goreng",
        "reason": "Topinambur muss weg",
    }
    assert trial["servings"] == 2 and trial["ingredients"][0]["name"] == "Topinambur"
    rid = trial["id"]
    assert manager.trial_recipes[rid] is trial and manager.recipe(rid) is trial
    assert manager.recipe(base["id"]) is base
    assert manager.recipe(None) is None and manager.recipe("weg") is None
    # the recipe book does not know it
    assert rid not in manager.recipes and len(manager.recipes) == before
    assert manager.get_recipe_by_name("Mondscheinpfanne") is None
    assert not [r for r in manager.search_recipes("Mondschein") if r["id"] == rid]
    assert not [h for h in manager.find_by_ingredients(["Topinambur"], count=50) if h["id"] == rid]
    everything = manager.suggest(count=500, rng=random.Random(1))
    assert everything and rid not in {r["id"] for r in everything}
    assert rid not in {r["id"] for r in ai_sort.recipe_candidates(manager)}
    data = manager.export()
    assert rid not in {r["id"] for r in data["recipes"]}
    assert [r["id"] for r in data["trial_recipes"]] == [rid]
    assert data["trial_recipes"][0]["trial"]["origin"] == "variant"
    assert data["recipe_costs"][rid] is not None  # the panel shows its costs
    exported = json.dumps(manager.export_recipes(), ensure_ascii=False)
    assert "Bami Goreng" in exported and "Mondschein" not in exported
    sensors = [s for s in hass.states.async_all("sensor") if "recipe" in s.entity_id]
    assert sensors and str(before) in {s.state for s in sensors}
    assert all("Mondschein" not in repr(s.as_dict()) for s in hass.states.async_all())
    # "Wie koche ich …": the book first, then the trials – the exact name wins
    assert manager.find_recipe("Mondscheinpfanne") is trial
    assert manager.find_recipe("Bami Goreng") is base
    assert manager.find_recipe("Mondscheinpfanne", trials=False) is not trial
    with pytest.raises(ServiceValidationError):
        manager.resolve_recipe("Quarkzauber", trials=False)
    # its name does not block the book
    book = manager.add_recipe({"name": "Mondscheinpfanne", "ingredients": ["1 Ei"]})
    assert manager.find_recipe("Mondscheinpfanne") is book


async def test_editing_services_use_the_book(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Edit, delete and export by name never touch a trial."""
    manager = setup_integration.runtime_data
    trial = _trial(manager, "Zauberzwiebeltopf")
    for service, data in (
        ("delete_recipe", {"recipe": "Zauberzwiebeltopf"}),
        ("update_recipe", {"recipe": "Zauberzwiebeltopf", "servings": 9}),
    ):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, service, data, blocking=True)
        assert err.value.translation_key == "recipe_not_found"
    assert manager.recipe(trial["id"])["servings"] == 2


async def test_planned_trial_works_like_a_recipe(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Planned: on the shopping list, with costs, in the calendar and the plan sensor; cooked
    it leaves the stock."""
    manager = setup_integration.runtime_data
    inventory.add(manager, "500 g Topinambur")
    trial = _trial(manager)
    entry = manager.plan_meal(TODAY, DINNER, recipe=trial, servings=2)
    assert entry["recipe_id"] == trial["id"] and entry["title"] == "Mondscheinpfanne"
    view = manager.entry_view(TODAY, DINNER, manager.plan["2026-11-04"][DINNER])
    assert view["recipe_id"] == trial["id"] and view["title"] == "Mondscheinpfanne"
    cost = manager.entry_cost(TODAY, DINNER, manager.plan["2026-11-04"][DINNER])
    assert cost is not None and cost["total"] > 0
    manager.generate_shopping_list(TODAY, 1)
    names = {i["name"] for i in manager.shopping}
    assert "Paprika" in names and "Topinambur" not in names  # that is in the stock
    await hass.async_block_till_done()
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": hass.states.async_all("calendar")[0].entity_id,
            "start_date_time": "2026-11-04 00:00:00",
            "end_date_time": "2026-11-05 00:00:00",
        },
        blocking=True,
        return_response=True,
    )
    text = json.dumps(events, ensure_ascii=False)
    assert "Mondscheinpfanne" in text and "Topinambur" in text
    manager.mark_cooked(None, TODAY, DINNER)
    assert manager.recipe(trial["id"])["cooked_count"] == 1
    assert trial["last_cooked"] == "2026-11-04"
    left = next(i for i in manager.inventory if i["name"] == "Topinambur")
    assert left["amount"] == 200.0


async def test_auto_plan_and_voice_take_a_trial(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The auto plan takes a trial it is given (picks or order), never by itself; the
    assistant reads out a planned one."""
    manager = setup_integration.runtime_data
    trial = _trial(manager)
    planned = manager.auto_plan(TODAY, 3, meals=[DINNER], overwrite=True)
    assert planned and trial["id"] not in {e["recipe_id"] for e in planned}
    slot = ("2026-11-05", DINNER)
    planned = manager.auto_plan(TODAY, 3, meals=[DINNER], overwrite=True, picks={slot: trial["id"]})
    assert [e["recipe_id"] for e in planned].count(trial["id"]) == 1
    assert manager.plan["2026-11-05"][DINNER]["recipe_id"] == trial["id"]
    manager.plan.clear()
    planned = manager.auto_plan(TODAY, 1, meals=[DINNER], order=[trial["id"]])
    assert [e["recipe_id"] for e in planned] == [trial["id"]]
    response = await intent.async_handle(hass, "test", "essensplaner_get_recipe", {}, language="de")
    assert "Mondscheinpfanne" in response.speech["plain"]["speech"]


async def test_store_keeps_trials_and_loads_old_data(
    hass: HomeAssistant, setup_integration: MockConfigEntry, hass_storage: dict[str, Any]
) -> None:
    """The trials survive a restart; a store without the key or with garbage loads."""
    manager = setup_integration.runtime_data
    trial = _trial(manager)
    data = manager._data_to_store()
    assert list(data["trial_recipes"]) == [trial["id"]]
    await manager._store.async_save(json.loads(json.dumps(data)))
    assert await hass.config_entries.async_reload(setup_integration.entry_id)
    await hass.async_block_till_done()
    manager = setup_integration.runtime_data
    assert manager.recipe(trial["id"])["name"] == "Mondscheinpfanne"
    assert manager.trial_recipes[trial["id"]]["trial"] == trial["trial"]
    # 1.8 has no such key; an unknown shape is ignored
    book = {"b": {"id": "b", "name": "Buch"}}
    assert trials.load(None, book, TODAY) == {} == trials.load(["x"], book, TODAY)
    good = {"name": "Gut", "ingredients": ["1 Ei"], "trial": {"created": "?", "origin": "x"}}
    raw = {"a": good, "b": good, "c": None, "d": {"name": ""}, "e": {"name": "Ohne"}, "": good}
    loaded = trials.load(raw, book, TODAY)
    assert list(loaded) == ["a"] and loaded["a"]["id"] == "a"
    assert loaded["a"]["trial"]["origin"] == "ai"
    assert loaded["a"]["trial"]["created"] == "2026-11-04"
    old = json.loads(json.dumps(manager._data_to_store()))
    del old["trial_recipes"]
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    await manager._store.async_save(old)
    assert await hass.config_entries.async_setup(setup_integration.entry_id)
    await hass.async_block_till_done()
    manager = setup_integration.runtime_data
    assert manager.trial_recipes == {} and manager.recipes


async def test_keep_and_drop(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """👍 moves a trial into the book with its id (and a free name), 👎 removes it: the plan
    keeps the text and the answer says how many coming meals had it."""
    manager = setup_integration.runtime_data
    changes: list[str] = []
    hass.bus.async_listen(EVENT_UPDATED, lambda e: changes.append(e.data["change"]))
    names = []
    for _ in range(3):
        trial = _trial(manager, "Bami Goreng")
        manager.plan_meal(TODAY + timedelta(days=1), DINNER, recipe=trial)
        kept = manager.keep_trial(trial["id"])
        assert kept["id"] == trial["id"] and "trial" not in kept
        assert manager.recipes[trial["id"]] is kept and not manager.trial_recipes
        assert manager.plan["2026-11-05"][DINNER]["recipe_id"] == kept["id"]
        assert manager.plan["2026-11-05"][DINNER]["title"] == kept["name"]
        names.append(kept["name"])
    assert names == [
        "Bami Goreng (Variante)",
        "Bami Goreng (Variante 2)",
        "Bami Goreng (Variante 3)",
    ]
    assert manager.keep_trial(kept["id"]) is kept  # pressed twice
    trial = _trial(manager)
    manager.plan_meal(TODAY - timedelta(days=1), DINNER, recipe=trial)
    manager.plan_meal(TODAY, DINNER, recipe=trial)
    manager.plan_meal(TODAY + timedelta(days=2), DINNER, recipe=trial)
    assert manager.drop_trial(trial["id"]) == {
        "recipe_id": trial["id"],
        "name": "Mondscheinpfanne",
        "upcoming": 2,
    }
    for day in ("2026-11-03", "2026-11-04", "2026-11-06"):
        entry = manager.plan[day][DINNER]
        assert entry["recipe_id"] is None and entry["title"] == "Mondscheinpfanne"
    for call in (manager.keep_trial, manager.drop_trial):
        with pytest.raises(ServiceValidationError) as err:
            call(trial["id"])
        assert err.value.translation_key == "recipe_not_found"
    await hass.async_block_till_done()
    assert {"trial_added", "recipe_added", "recipe_deleted"} <= set(changes)


async def test_trial_questions(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Asked about: eaten on a past day or cooked, until it is answered."""
    manager = setup_integration.runtime_data
    first, second, third, fourth = (_trial(manager, f"Idee {n}") for n in "ABCD")
    manager.plan_meal(TODAY - timedelta(days=2), DINNER, recipe=first)
    manager.plan_meal(TODAY, DINNER, recipe=second)
    manager.plan_meal(TODAY - timedelta(days=1), DINNER, recipe=third)
    manager.plan["2026-11-03"][DINNER]["not_cooked"] = True
    assert [q["name"] for q in manager.trial_questions()] == ["Idee A"]
    manager.mark_cooked(second)
    assert manager.trial_questions() == [
        {
            "id": second["id"],
            "name": "Idee B",
            "origin": "ai",
            "date": "2026-11-04",
            "meal": DINNER,
            "base_name": None,
        },
        {
            "id": first["id"],
            "name": "Idee A",
            "origin": "ai",
            "date": "2026-11-02",
            "meal": DINNER,
            "base_name": None,
        },
    ]
    assert manager.export()["trial_questions"] == manager.trial_questions()
    # cooked without a plan
    manager.mark_cooked(fourth, TODAY)
    assert manager.trial_questions()[1]["name"] == "Idee D"
    assert manager.trial_questions()[1]["meal"] is None
    manager.keep_trial(second["id"])
    manager.drop_trial(first["id"])
    assert [q["name"] for q in manager.trial_questions()] == ["Idee D"]


async def test_cleanup(
    hass: HomeAssistant, setup_integration: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """new_day(): trials nobody planned for 30 days go – not one of the last two weeks'
    plan, of a coming occasion or a new one; and at most MAX_TRIALS stay."""
    manager = setup_integration.runtime_data
    old = (TODAY - timedelta(days=31)).isoformat()
    unused, planned, party, eaten, fresh = (
        _trial(manager, f"Idee {n}") for n in ("alt", "geplant", "Feier", "gegessen", "neu")
    )
    for trial in (unused, planned, party, eaten):
        trial["trial"]["created"] = old
    manager.plan_meal(TODAY - timedelta(days=14), DINNER, recipe=planned)
    manager.plan_meal(TODAY - timedelta(days=20), DINNER, recipe=eaten)
    occasion = occasions.create_occasion(manager, "geburtstag", TODAY + timedelta(days=9))
    occasions.add_item(manager, occasion["id"], {"recipe_id": party["id"]})
    manager.new_day()
    assert set(manager.trial_recipes) == {r["id"] for r in (planned, party, eaten, fresh)}
    # 30 days after it was last planned; the meal keeps its name
    manager.plan["2026-10-01"] = manager.plan.pop("2026-10-15")
    manager.new_day()
    assert eaten["id"] not in manager.trial_recipes
    assert manager.plan["2026-10-01"][DINNER]["recipe_id"] is None
    assert manager.plan["2026-10-01"][DINNER]["title"] == "Idee gegessen"
    # too many: the oldest that nobody planned go first
    monkeypatch.setattr(trials, "MAX_TRIALS", 4)
    fresh["trial"]["created"] = (TODAY - timedelta(days=5)).isoformat()
    added = [_trial(manager, f"Mehr {n}") for n in range(2)]
    assert set(manager.trial_recipes) == {planned["id"], party["id"], *(r["id"] for r in added)}


# ----------------------------------------------------------------------------------
# The AI feature
# ----------------------------------------------------------------------------------


async def test_feature_is_off_by_default(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "Rezepte erfinden" is in the checklist and has to be switched on."""
    assert AI_FEATURE_INVENT in AI_FEATURES and AI_FEATURE_INVENT not in DEFAULT_AI_FEATURES
    assert CHOICE_LABELS_DE["ai_feature"]["invent"].startswith("Rezepte erfinden")
    calls = _fake_task(hass, {"recipes": [GOOD]})
    manager = setup_integration.runtime_data
    recipe = _by_name(manager, "Kartoffelsuppe")

    async def code(manager: EssensplanerManager) -> set[str | None]:
        found = set()
        for ask in (
            air.async_invent(hass, manager, TODAY, 3, [DINNER]),
            var.async_variant(hass, manager, recipe["id"]),
        ):
            with pytest.raises(ServiceValidationError) as err:
                await ask
            found.add(err.value.translation_key)
        return found

    assert await code(manager) == {"ai_feature_off"}
    # an installation that chose its features before 1.9.0
    manager = await _use(hass, setup_integration, ai_entity=TASK, ai_features=["season"])
    recipe = _by_name(manager, "Kartoffelsuppe")
    assert await code(manager) == {"ai_feature_off"}
    manager = await _use(hass, setup_integration, ai_entity=None, ai_features=["invent"])
    recipe = _by_name(manager, "Kartoffelsuppe")
    assert await code(manager) == {"ai_not_configured"}
    assert not calls and not manager.trial_recipes


async def test_invent(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Two new dishes as drafts: normal recipes with an id and the trial field, not stored."""
    manager, calls = await _with_ai(hass, setup_integration, {"recipes": [GOOD, SECOND]})
    drafts = await air.async_invent(hass, manager, TODAY, 7, [DINNER], count=2, motto="Asien")
    assert [d["name"] for d in drafts] == ["Paprika-Kokos-Nudeln", "Ofen-Kürbis mit Linsen"]
    first = drafts[0]
    assert first["id"] and first["id"] != drafts[1]["id"]
    assert first["servings"] == 2 and first["total_time"] == 30
    assert first["steps"][0] == "Nudeln in Salzwasser kochen."
    assert first["notes"] == "Cremige Nudeln mit gerösteter Paprika."
    # only the project's tags; vegan by what is in it, not by what the AI says
    assert first["tags"] == ["Pasta", "schnell", "vegan"]
    assert first["trial"] == {
        "origin": "ai",
        "created": "2026-11-04",
        "base_id": None,
        "base_name": None,
        "reason": "braucht die Paprika auf",
    }
    assert not manager.trial_recipes and len(calls) == 1
    assert calls[0]["task_name"] == "Essensplaner Rezeptidee" and calls[0]["entity_id"] == TASK
    prompt = calls[0]["instructions"]
    assert '"count":2' in prompt and '"motto":"Asien"' in prompt and '"servings":2' in prompt
    stored = manager.add_trial(first)
    assert stored["id"] == first["id"] and stored["trial"] == first["trial"]
    assert manager.add_trial(first) is stored  # the same draft again
    # both names exist now: neither is taken again, and the same question is asked anew
    manager.add_trial(drafts[1])
    assert await air.async_invent(hass, manager, TODAY, 7, [DINNER], count=2) == []
    assert await air.async_invent(hass, manager, TODAY, 7, [DINNER], count=2) == []
    assert len(calls) == 3 and "Ofen-Kürbis mit Linsen" in calls[1]["instructions"]


async def test_invent_payload_and_privacy(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The AI gets food, offers, the season and the taste – no names, notes, own texts,
    stores."""
    manager, calls = await _with_ai(
        hass, setup_integration, {"recipes": [GOOD]}, excluded="Rosenkohl", zip_code="12345"
    )
    sam = people.add_person(manager, "Sam")
    people.save_person(manager, sam, {"diet": "vegetarisch", "dislikes": ["Oliven"]})
    inventory.add(manager, "2 Paprika", best_before="2026-11-05", note="von Oma aus Musterstadt")
    inventory.add(manager, "1 kg Reis")
    manager.add_offer("Zucchini", "Lidl Geheimgasse", 0.99)
    manager.plan_meal(TODAY, DINNER, title="Essen bei Oma")
    soup = _by_name(manager, "Kartoffelsuppe")
    manager.update_recipe(soup["id"], {"notes": "Geheimtipp von Alex"})
    manager.plan_meal(TODAY + timedelta(days=1), DINNER, recipe=soup)
    await air.async_invent(
        hass, manager, TODAY, 3, [DINNER], count=1, servings=4, avoid=["Pilzrisotto"]
    )
    prompt = calls[0]["instructions"]
    payload = json.loads(prompt[prompt.index('{"count"') : prompt.rindex("}") + 1])
    assert payload["muss_weg"] == [
        {"ingredient": "Paprika", "amount": "2", "best_before": "2026-11-05"}
    ]
    assert payload["vorrat"] == [{"ingredient": "Reis", "amount": "1 kg"}]
    assert {"product": "Zucchini", "price": 0.99} in payload["angebote"]
    assert payload["monat"] == "November" and payload["saison"]
    assert payload["servings"] == 4 and payload["mahlzeiten"] == ["Abendessen"]
    assert payload["geplant"] == ["Kartoffelsuppe"] and payload["vermeiden"] == ["Pilzrisotto"]
    assert len(payload["gibt_es_schon"]) == air.BOOK_NAMES
    household = payload["haushalt"]
    assert household["personen"][0]["name"] == "Person 1"
    assert "Oliven" in household["mag_nicht"]
    for secret in ("Sam", "Oma", "Musterstadt", "Alex", "Geheim", "Lidl", "12345", sam):
        assert secret not in prompt, secret


async def test_invent_time_limit(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """A dish that takes too long on every day asked for is dropped."""
    manager, calls = await _with_ai(
        hass, setup_integration, {"recipes": [_recipe(cook_time=80)]}, weekday_time="30"
    )
    assert await air.async_invent(hass, manager, TODAY, 2, [DINNER], count=1) == []
    assert '"max_minuten":30' in calls[0]["instructions"]
    # on Saturday there is no limit
    assert len(await air.async_invent(hass, manager, TODAY, 5, [DINNER], count=1)) == 1
    assert "max_minuten" not in calls[1]["instructions"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"name": "  "}, "ohne Namen"),
        ({"name": "bami goreng"}, "gibt es schon"),
        ({"ingredients": ["250 g Nudeln", "2 Paprika", "Salz", "Pfeffer"]}, "zu wenige Zutaten"),
        ({"ingredients": "nix"}, "zu wenige Zutaten"),
        ({"steps": ["Alles kochen."]}, "Schritte"),
        ({"steps": ["Rühren."] * 13}, "Schritte"),
        ({"ingredients": ["1 kg Hackfleisch", "2 Paprika", "1 Zwiebel"]}, "Fleisch"),
        ({"ingredients": ["600 g Nudeln", "2 Paprika", "1 Zwiebel"]}, "Nudeln"),
        ({"ingredients": ["250 g Nudeln", "2 Paprika", "200 ml Öl"]}, "Öl"),
        ({"ingredients": ["250 g Nudeln", "2 Paprika", "50 g Salz"]}, "Salz"),
        ({"ingredients": ["250 g Nudeln", "2 Paprika", "20 EL Petersilie"]}, "Löffel"),
        ({"ingredients": ["250 g Nudeln", "2 Paprika", "14 Eier"]}, "Eier"),
        ({"ingredients": ["2 kg Kartoffeln", "2 Paprika", "2 kg Kürbis"]}, "zu große"),
        ({"ingredients": ["1 EL Öl", "1 TL Senf", "1 EL Essig"]}, "zu kleine"),
        ({"servings": 200}, "Portionen"),
        (
            {
                "name": "Erdbeer-Smoothie",
                "tags": [],
                "ingredients": ["300 g Erdbeeren", "300 ml Milch", "1 Banane"],
            },
            "Mahlzeit",
        ),
    ],
)
async def test_implausible_recipes_are_dropped(
    hass: HomeAssistant, setup_integration: MockConfigEntry, changes: dict[str, Any], reason: str
) -> None:
    """Every check of an answer – and the good recipe next to it stays."""
    manager = setup_integration.runtime_data
    taken = air.taken_names(manager)
    draft, problem = air.check_draft(manager, _recipe(**changes), taken, [DINNER], 2)
    assert draft is None and reason in problem
    draft, problem = air.check_draft(manager, GOOD, taken, [DINNER], 2)
    assert draft is not None and problem == ""


async def test_the_starter_recipes_are_plausible(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The limits do not hit normal dishes: every main meal of the starter recipes passes."""
    manager = setup_integration.runtime_data
    meals = [r for r in manager.recipes.values() if manager._fits_meal(r, DINNER)]
    assert len(meals) > 100
    assert {r["name"]: p for r in meals if (p := air.amounts_problem(r))} == {}


async def test_allergies_and_diet(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """An allergen in the ingredients, one the AI names itself or one that is usually in a
    ready paste drops the dish; the rest gets a hint to check the labels."""
    manager = await _use(
        hass, setup_integration, allergies=["erdnuesse", "sellerie"], diet="vegetarisch"
    )

    def check(**changes: Any) -> tuple[dict[str, Any] | None, str]:
        return air.check_draft(manager, _recipe(**changes), set(), [DINNER], 2)

    base = GOOD["ingredients"]
    for changes in (
        {"ingredients": [*base, "50 g Erdnüsse"]},
        {"allergens": ["Kann Spuren von Erdnüssen enthalten"]},
        {"ingredients": [*base, "2 EL Satay-Paste"]},
        {"ingredients": [*base, "200 ml Gemüsebrühe"]},
        # the AI's "vegetarisch" does not make bacon vegetarian
        {"ingredients": [*base, "100 g Speck"], "tags": ["vegetarisch", "vegan"]},
    ):
        draft, problem = check(**changes)
        assert draft is None, changes
        assert "Allergen" in problem or "Profil" in problem
    draft, _ = check(allergens=["Gluten", "ohne Erdnüsse", "erdnussfrei"])
    assert draft is not None and draft["trial"]["check"] == air.CHECK_HINT
    # nobody has an allergy: only ready mixes get the hint
    manager = await _use(hass, setup_integration, allergies=[], diet="alles")
    draft, _ = check()
    assert draft is not None and "check" not in draft["trial"]
    draft, _ = check(ingredients=[*base, "2 EL rote Currypaste", "200 ml Gemüsebrühe"])
    assert draft is not None
    assert draft["trial"]["check"] == f"{air.CHECK_HINT} (rote Currypaste, Gemüsebrühe)"
    assert air.named_allergens(["Milch (Laktose)", "Schalenfrüchte", "Hühnerei", "Eierstich"]) == {
        "laktose",
        "nuesse",
        "ei",
    }
    assert air.named_allergens("Weizen, Soja; Fisch") == {"gluten", "soja", "fisch"}
    assert air.named_allergens(None) == set()


async def test_broken_and_cut_off_answers(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """No JSON: ai_invalid; useless JSON: nothing; cut off: asked again for half as many."""
    manager, calls = await _with_ai(hass, setup_integration, "Gern! Hier ein Rezept …")
    with pytest.raises(ServiceValidationError) as err:
        await air.async_invent(hass, manager, TODAY, 3, [DINNER])
    assert err.value.translation_key == "ai_invalid"
    for answer in ({"recipes": "x"}, {"recipes": [None, 3, {}]}, {"foo": 1}, []):
        _fake_task(hass, answer)
        assert await air.async_invent(hass, manager, TODAY, 3, [DINNER]) == []
    # one recipe without the wrapper
    _fake_task(hass, GOOD)
    assert len(await air.async_invent(hass, manager, TODAY, 3, [DINNER], count=1)) == 1

    too_long = HomeAssistantError("Response was cut off: max_tokens reached")
    calls = _fake_task(hass, too_long, {"recipes": [GOOD]}, {"recipes": [SECOND]})
    drafts = await air.async_invent(hass, manager, TODAY, 3, [DINNER], count=2)
    assert [d["name"] for d in drafts] == [GOOD["name"], SECOND["name"]]
    assert ['"count":2' in calls[0]["instructions"], len(calls)] == [True, 3]
    assert '"count":1' in calls[1]["instructions"]
    assert GOOD["name"] in calls[2]["instructions"]  # not the same dish again
    # what is there stays when a later request fails
    _fake_task(hass, too_long, {"recipes": [GOOD]}, HomeAssistantError("kaputt"))
    assert len(await air.async_invent(hass, manager, TODAY, 3, [DINNER], count=2)) == 1
    # not even one recipe fits into the answer
    _fake_task(hass, too_long)
    with pytest.raises(ServiceValidationError) as err:
        await air.async_invent(hass, manager, TODAY, 3, [DINNER], count=3)
    assert err.value.translation_key == "ai_too_long"
    assert not manager.trial_recipes


# ----------------------------------------------------------------------------------
# Variants by rules
# ----------------------------------------------------------------------------------


def _food(name: str) -> var.Food:
    return next(f for f in var.FOODS if f.name == name)


def _plain(
    manager: EssensplanerManager, name: str, ingredients: list[str], steps: list[str]
) -> Any:
    """A recipe book with one dish."""
    manager.recipes.clear()
    return manager.add_recipe(
        {"name": name, "servings": 4, "ingredients": ingredients, "steps": steps}
    )


LEEK = ["400 g Hähnchenbrust", "250 g Mie-Nudeln", "1 Stange Lauch", "2 EL Sojasauce"]


async def test_propose_uses_what_has_to_go(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "Bami Goreng mit Paprika statt Lauch": amount, name, steps, reason – a draft."""
    manager = setup_integration.runtime_data
    base = _plain(
        manager,
        "Bami Goreng",
        LEEK,
        ["Nudeln kochen.", "Lauch in Ringe schneiden, Lauchringe und Hähnchen braten."],
    )
    manager.update_recipe(base["id"], {"rating": 5, "favorite": True, "tags": ["Asiatisch"]})
    assert var.propose(manager, TODAY, 3, [DINNER], rng=random.Random(1)) == []  # nothing to use
    inventory.add(manager, "3 Paprika")  # no date: a fresh pepper lasts
    paprika = inventory.add(manager, "1 rote Paprika", best_before="2026-11-05")
    drafts = var.propose(manager, TODAY, 3, [DINNER], count=3, rng=random.Random(1))
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft["name"] == "Bami Goreng mit Paprika statt Lauch"
    assert [format_ingredient(i) for i in draft["ingredients"]] == [*LEEK[:2], "2 Paprika", LEEK[3]]
    assert draft["steps"] == [
        "Nudeln kochen.",
        "Paprika in Ringe schneiden, Paprikaringe und Hähnchen braten.",
    ]
    assert draft["trial"] == {
        "origin": "variant",
        "created": "2026-11-04",
        "base_id": base["id"],
        "base_name": "Bami Goreng",
        "reason": "Paprika muss weg – statt Lauch",
    }
    assert draft["rating"] == 0 and not draft["favorite"] and draft["tags"] == ["Asiatisch"]
    assert draft["servings"] == 4 and not manager.trial_recipes
    # the base is unchanged
    assert format_ingredient(base["ingredients"][2]) == "1 Stange Lauch"
    manager.add_trial(draft)
    assert var.propose(manager, TODAY, 3, [DINNER]) == []  # the same idea only once
    manager.drop_trial(draft["id"])
    # not when the leek is at home too, not when the dish is planned anyway
    leek = inventory.add(manager, "1 Stange Lauch")
    assert var.propose(manager, TODAY, 3, [DINNER]) == []
    inventory.remove(manager, leek["id"])
    manager.plan_meal(TODAY + timedelta(days=4), DINNER, recipe=base)
    assert var.propose(manager, TODAY, 3, [DINNER]) == []
    manager.plan.clear()
    # no longer good when it would be cooked
    assert var.propose(manager, TODAY, 3, [DINNER])
    inventory.update(manager, paprika["id"], {"best_before": "2026-10-20"})
    assert var.propose(manager, TODAY, 3, [DINNER]) == []


async def test_propose_uses_offers(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """An offer of the week is a reason, too – not one for crisps."""
    manager = setup_integration.runtime_data
    _plain(manager, "Bami Goreng", LEEK, ["Lauch schneiden.", "Braten."])
    manager.add_offer("Paprika-Chips", "Lidl", 0.99)
    assert var.propose(manager, TODAY, 3, [DINNER]) == []
    manager.add_offer("Zucchini", "Lidl", 0.99)
    (draft,) = var.propose(manager, TODAY, 3, [DINNER])
    assert draft["name"] == "Bami Goreng mit Zucchini statt Lauch"
    assert draft["trial"]["reason"] == "Zucchini ist im Angebot – statt Lauch"
    # a week later the offer is over
    assert var.propose(manager, TODAY + timedelta(days=14), 3, [DINNER]) == []


async def test_propose_respects_the_household(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Dislikes, allergies and the diet hold for the result; amounts of lentils are dry."""
    manager = await _use(hass, setup_integration, excluded="Paprika")
    _plain(manager, "Bami Goreng", LEEK, ["Lauch schneiden.", "Braten."])
    inventory.add(manager, "2 Paprika", best_before="2026-11-05")
    assert var.propose(manager, TODAY, 3, [DINNER]) == []
    manager = await _use(hass, setup_integration, excluded="", allergies=["soja"], diet="alles")
    _plain(
        manager,
        "Schnelle Reispfanne",
        ["400 g Hähnchenbrust", "250 g Reis", "1 Zwiebel"],
        ["Hähnchen anbraten.", "Reis zugeben."],
    )
    manager.inventory.clear()
    inventory.add(manager, "200 g Tofu", best_before="2026-11-05")
    assert var.propose(manager, TODAY, 3, [DINNER]) == []
    manager = await _use(hass, setup_integration, allergies=[], diet="vegetarisch")
    base = _plain(
        manager,
        "Chili",
        ["500 g Rinderhackfleisch", "2 Dosen Kidneybohnen", "1 Zwiebel"],
        ["Hackfleisch krümelig braten.", "Bohnen zugeben, das Fleisch würzen."],
    )
    manager.update_recipe(base["id"], {"tags": ["Hackfleisch", "Eintopf"]})
    inventory.add(manager, "500 g rote Linsen", best_before="2026-11-06")
    drafts = var.propose(manager, TODAY, 3, [DINNER])
    assert [d["name"] for d in drafts] == ["Chili mit Linsen statt Hackfleisch"]
    draft = drafts[0]
    assert format_ingredient(draft["ingredients"][0]) == "200 g Linsen"
    # no diet tag the dish did not have: only what is in it says that it fits
    assert draft["tags"] == ["Eintopf"]
    assert draft["steps"][0] == (
        "Statt Hackfleisch nimmst du Linsen. Die Linsen vorher nach Packungsangabe weich kochen."
    )
    assert draft["steps"][1] == "Linsen krümelig braten."
    assert draft["trial"]["reason"] == "Linsen müssen weg – statt Hackfleisch"


async def test_a_veggie_tag_does_not_survive_meat(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Tofu → chicken: no longer vegetarian, whatever the base's tag says."""
    manager = await _use(hass, setup_integration, diet="vegetarisch")
    base = _plain(
        manager,
        "Bunte Pfanne",
        ["320 g Tofu", "250 g Reis", "1 Zwiebel"],
        ["Tofu anbraten.", "Reis zugeben."],
    )
    manager.update_recipe(base["id"], {"tags": ["vegetarisch", "Pfanne"]})
    inventory.add(manager, "400 g Hähnchenbrust", best_before="2026-11-05")
    assert var.propose(manager, TODAY, 3, [DINNER]) == []
    manager = await _use(hass, setup_integration, diet="alles")
    (draft,) = var.propose(manager, TODAY, 3, [DINNER])
    assert draft["name"] == "Bunte Pfanne mit Hähnchenbrust statt Tofu"
    assert draft["tags"] == ["Pfanne", "Hähnchen"]
    assert draft["steps"][0] == "Die Hähnchenbrust ganz durchbraten."


@pytest.mark.parametrize(
    ("name", "ingredient", "changes"),
    [
        ("Lauchkuchen", "1 Stange Lauch", {"tags": ["Backen"]}),
        ("Gefüllte Paprika", "4 Paprika", {}),
        ("Frikadellen", "500 g Hackfleisch", {}),
        ("Lauchcreme aus der Packung", "1 Stange Lauch", {"tags": ["Fertiggericht"]}),
        ("Kräuterquark", "20 g Lauch", {}),
    ],
)
async def test_what_is_never_varied(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    name: str,
    ingredient: str,
    changes: dict[str, Any],
) -> None:
    """Cakes, ready meals, dishes whose shape needs the food and a pinch of something."""
    manager = setup_integration.runtime_data
    base = _plain(
        manager,
        name,
        [ingredient, "500 g Kartoffeln", "200 g Quark"],
        ["Schneiden.", "Kochen."],
    )
    manager.update_recipe(base["id"], {"kind": "meal", **changes})
    for food in ("2 Zucchini", "500 g Linsen"):
        inventory.add(manager, food, best_before="2026-11-05")
    assert var.propose(manager, TODAY, 3, [DINNER]) == []


def test_food_of() -> None:
    """Which ingredient names are a food of the swap list."""
    for name, food in {
        "rote Paprika": "Paprika",
        "Porree": "Lauch",
        "Möhren": "Karotten",
        "gemischtes Hackfleisch": "Hackfleisch",
        "veganes Hack": "Veggie-Hack",
        "Hähnchenbrustfilets": "Hähnchenbrust",
        "Basmatireis": "Reis",
        "saure Sahne": "saure Sahne",
        "Hokkaido-Kürbis": "Hokkaido-Kürbis",
    }.items():
        found = var.food_of(name)
        assert found is not None and found.name == food, name
    for name in (
        "Paprikapulver",
        "getrocknete Tomaten",
        "gehackte Tomaten",
        "Milchreis",
        "Knoblauch",
        "Rahmspinat",
        "Hähnchenschenkel",
        "vegane Sahne",
        "",
    ):
        assert var.food_of(name) is None, name


@pytest.mark.parametrize(
    ("name", "old", "new", "expected"),
    [
        ("Lauch-Hack-Suppe", "Lauch", "Paprika", "Paprika-Hack-Suppe"),
        (
            "Käse-Lauch-Suppe mit Hackfleisch",
            "Hackfleisch",
            "Linsen",
            "Käse-Lauch-Suppe mit Linsen",
        ),
        ("Cremige Lauchsuppe", "Lauch", "Karotten", "Cremige Karottensuppe"),
        ("Hähnchencurry", "Hähnchenbrust", "Tofu", "Tofucurry"),
        ("Nudeln mit Lauch", "Lauch", "Zucchini", "Nudeln mit Zucchini"),
        ("Gebratener Reis", "Reis", "Couscous", "Gebratener Couscous"),
        ("Gebratener Lauch", "Lauch", "Zucchini", None),  # "Gebratener Zucchini"
        ("Lauchzauber", "Lauch", "Paprika", None),  # the name keeps the leek
        ("Bami Goreng", "Lauch", "Paprika", "Bami Goreng mit Paprika statt Lauch"),
        ("Pasta mit Pesto", "Lauch", "Paprika", "Pasta mit Pesto – Paprika statt Lauch"),
        ("Gulasch", "Schmand", "saure Sahne", "Gulasch mit saurer Sahne statt Schmand"),
        ("Knoblauchsuppe", "Lauch", "Paprika", "Knoblauchsuppe mit Paprika statt Lauch"),
    ],
)
def test_rename(name: str, old: str, new: str, expected: str | None) -> None:
    """The name of a variant."""
    assert var.rename(name, _food(old), _food(new)) == expected


@pytest.mark.parametrize(
    ("step", "old", "new", "expected", "clean"),
    [
        ("Lauch in Ringe schneiden.", "Lauch", "Paprika", "Paprika in Ringe schneiden.", True),
        (
            "Zwiebel und Lauchringe braten.",
            "Lauch",
            "Zucchini",
            "Zwiebel und Zucchiniringe braten.",
            True,
        ),
        ("Den Lauch putzen.", "Lauch", "Brokkoli", "Den Brokkoli putzen.", True),
        ("Den Lauch putzen.", "Lauch", "Paprika", "Den Lauch putzen.", False),
        (
            "Knoblauch und Lauch braten.",
            "Lauch",
            "Zucchini",
            "Knoblauch und Zucchini braten.",
            True,
        ),
        (
            "Brokkoli in Röschen teilen.",
            "Brokkoli",
            "Zucchini",
            "Brokkoli in Röschen teilen.",
            False,
        ),
        ("Lauchgemüsefond aufgießen.", "Lauch", "Paprika", "Lauchgemüsefond aufgießen.", False),
        (
            "Braten, bis Lauch ist weich.",
            "Lauch",
            "Karotten",
            "Braten, bis Lauch ist weich.",
            False,
        ),
        ("Alles mischen.", "Lauch", "Paprika", "Alles mischen.", False),
    ],
)
def test_rewrite_steps(step: str, old: str, new: str, expected: str, clean: bool) -> None:
    """Steps are only changed where the sentence still fits."""
    assert var.rewrite_steps([step], _food(old), _food(new)) == ([expected], clean)


async def test_unclear_steps_get_a_first_line(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Paprika next to Paprikapulver: the text stays, the first step says what to use."""
    manager = setup_integration.runtime_data
    steps = ["Paprika würfeln.", "Mit Paprika und Salz würzen."]
    _plain(manager, "Gulaschtopf", ["2 Paprika", "500 g Kartoffeln", "1 TL Paprikapulver"], steps)
    inventory.add(manager, "2 Zucchini", best_before="2026-11-05")
    (draft,) = var.propose(manager, TODAY, 3, [DINNER])
    assert draft["steps"] == ["Statt Paprika nimmst du Zucchini.", *steps]


async def test_every_swap_of_the_starter_recipes_is_sound(
    hass: HomeAssistant, setup_integration: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every possible swap in the starter recipes: plausible, one ingredient changed, the
    old food gone from the list and explained in the steps."""
    manager = setup_integration.runtime_data
    monkeypatch.setattr(var, "_wanted", lambda *_: {f.name: (3.0, "x") for f in var.FOODS})
    found = var.swaps(manager, TODAY, 7, [DINNER], random.Random(1))
    drafts = [(s, d) for s in found if (d := var._variant(manager, s, set())) is not None]
    assert len(drafts) > 300
    for swap, draft in drafts:
        changed = [
            (a, b)
            for a, b in zip(swap.recipe["ingredients"], draft["ingredients"], strict=True)
            if a != b
        ]
        assert len(changed) == 1 and changed[0][1]["name"] == swap.new.name, draft["name"]
        assert air.amounts_problem(draft) == ""
        assert draft["steps"] != swap.recipe["steps"], draft["name"]
        assert swap.new.name in " ".join(draft["steps"]), draft["name"]
        assert draft["name"] != swap.recipe["name"]
    # count, one variant per dish and different foods
    picked = var.propose(manager, TODAY, 7, [DINNER], count=5, rng=random.Random(2))
    assert len(picked) == 5 == len({d["trial"]["base_id"] for d in picked})
    assert len({d["trial"]["reason"].split("statt")[1] for d in picked}) >= 1


def test_amounts_keep_their_weight() -> None:
    """The new line weighs what the old one did."""
    for old, new, expected in (
        ("1 Stange Lauch", "Paprika", "2 Paprika"),
        ("400 g Champignons", "Zucchini", "400 g Zucchini"),
        ("1 Kopf Brokkoli (500 g)", "Blumenkohl", "500 g Blumenkohl"),
        ("1 Hokkaido-Kürbis (1 kg)", "Karotten", "1 kg Karotten"),
        ("50 g Parmesan (gerieben)", "Pecorino", "50 g Pecorino (gerieben)"),
        ("1 Becher Schmand (200 g)", "Crème fraîche", "200 g Crème fraîche"),
        ("500 g Hähnchenbrust", "Tofu", "400 g Tofu"),
    ):
        line = normalize_ingredient(old)
        food = var.food_of(line["name"])
        assert food is not None
        made = var._new_line(line, food, _food(new))
        assert made is not None and format_ingredient(made) == expected
    lauch = normalize_ingredient("Lauch")
    assert var._new_line(lauch, _food("Lauch"), _food("Paprika")) is None


# ----------------------------------------------------------------------------------
# "🤖 Variante" and the websocket commands
# ----------------------------------------------------------------------------------


async def test_ai_variant(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """A variant of one recipe: stored on trial with its base; a wish goes along, the notes
    do not; an answer that does not fit stores nothing."""
    manager, calls = await _with_ai(hass, setup_integration, {"recipes": [GOOD]})
    soup = _by_name(manager, "Kartoffelsuppe")
    manager.update_recipe(soup["id"], {"notes": "Geheimtipp von Alex"})
    recipe = await var.async_variant(hass, manager, soup["id"], "ohne Fleisch, schneller")
    assert manager.trial_recipes == {recipe["id"]: recipe}
    assert recipe["trial"]["origin"] == "ai"
    assert recipe["trial"]["base_id"] == soup["id"]
    assert recipe["trial"]["base_name"] == "Kartoffelsuppe"
    assert recipe["kind"] == soup["kind"]
    prompt = calls[0]["instructions"]
    assert calls[0]["task_name"] == "Essensplaner Variante"
    assert '"wunsch":"ohne Fleisch, schneller"' in prompt and '"name":"Kartoffelsuppe"' in prompt
    assert format_ingredient(soup["ingredients"][0]) in prompt
    assert "Geheimtipp" not in prompt and "Alex" not in prompt
    # asked again: the first variant is named, the same answer is refused
    with pytest.raises(ServiceValidationError) as err:
        await var.async_variant(hass, manager, soup["id"])
    assert err.value.translation_key == "ai_recipe_unfit"
    assert "gibt es schon" in error_message(err.value)
    assert f'"gibt_es_schon":["Kartoffelsuppe","{GOOD["name"]}"]' in calls[1]["instructions"]
    assert len(manager.trial_recipes) == 1
    with pytest.raises(ServiceValidationError) as err:
        await var.async_variant(hass, manager, "weg")
    assert err.value.translation_key == "recipe_not_found" and len(calls) == 2


async def test_variant_of_a_cake(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """The AI may vary what is no meal: it keeps the kind of its base."""
    manager, _ = await _with_ai(
        hass,
        setup_integration,
        {
            "recipes": [
                _recipe(
                    name="Nuss-Muffins",
                    servings=12,
                    ingredients=["200 g Mehl", "100 g Zucker", "2 Eier", "80 g Haselnüsse"],
                    allergens=["Gluten", "Ei", "Nüsse"],
                )
            ]
        },
    )
    muffins = _by_name(manager, "Schoko-Muffins")
    recipe = await var.async_variant(hass, manager, muffins["id"])
    assert recipe["name"] == "Nuss-Muffins" and recipe["kind"] == muffins["kind"]


async def test_websockets(
    hass: HomeAssistant, setup_integration: MockConfigEntry, hass_ws_client: Any
) -> None:
    """recipe_invent, recipe_variant, trial_keep, trial_drop – also for normal users."""
    manager, calls = await _with_ai(
        hass, setup_integration, {"recipes": [GOOD, SECOND]}, {"recipes": [_recipe(name="Neu")]}
    )
    client = await hass_ws_client(hass)
    number = 0

    async def ask(command: str, **data: Any) -> dict[str, Any]:
        nonlocal number
        number += 1
        await client.send_json({"id": number, "type": f"{DOMAIN}/{command}", **data})
        return await client.receive_json()

    answer = await ask("recipe_invent", motto="Grillen", start="2026-11-06", days=3, meals=[DINNER])
    recipes = answer["result"]["recipes"]
    assert [r["name"] for r in recipes] == [GOOD["name"], SECOND["name"]]
    assert {r["id"] for r in recipes} == set(manager.trial_recipes)
    assert '"count":2' in calls[0]["instructions"] and "Grillen" in calls[0]["instructions"]
    soup = _by_name(manager, "Kartoffelsuppe")
    answer = await ask("recipe_variant", recipe_id=soup["id"], wish="mit mehr Gemüse")
    variant = answer["result"]["recipe"]
    assert variant["name"] == "Neu" and variant["trial"]["base_name"] == "Kartoffelsuppe"
    manager.plan_meal(TODAY + timedelta(days=1), DINNER, recipe=manager.recipe(variant["id"]))
    answer = await ask("trial_drop", recipe_id=variant["id"])
    assert answer["result"] == {"recipe_id": variant["id"], "name": "Neu", "upcoming": 1}
    answer = await ask("trial_keep", recipe_id=recipes[0]["id"])
    assert answer["result"]["recipe"]["id"] == recipes[0]["id"]
    assert recipes[0]["id"] in manager.recipes
    for command, data, code in (
        ("trial_keep", {"recipe_id": "weg"}, "recipe_not_found"),
        ("trial_drop", {"recipe_id": "weg"}, "recipe_not_found"),
        ("recipe_variant", {"recipe_id": "weg"}, "recipe_not_found"),
        ("recipe_invent", {"start": "Quatsch"}, "invalid_date"),
        ("recipe_invent", {"count": 9}, "invalid_format"),
        ("recipe_invent", {"meals": ["brunch"]}, "invalid_format"),
    ):
        answer = await ask(command, **data)
        assert answer["success"] is False and answer["error"]["code"] == code, command
    await _use(hass, setup_integration, ai_features=["season"])
    answer = await ask("recipe_invent")
    assert answer["error"]["code"] == "ai_feature_off"
    assert "Rezepte erfinden" in answer["error"]["message"]
