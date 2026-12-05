"""1.5.1: quantities on the shopping list, whole packs (the rests of fresh food) and the
stock at home ("🏠 Vorrat").

The setup has the starter recipes (conftest: Wednesday 2026-11-04, 10:00)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from hassil import Intents, recognize_best
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import intent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import yaml

from custom_components.essensplaner import inventory, packs, season
from custom_components.essensplaner.const import DOMAIN
from custom_components.essensplaner.options_schema import FIELDS
from custom_components.essensplaner.products import save_manual
from custom_components.essensplaner.quantity import parse_count_text, quantity, text

SENTENCES = Path(__file__).parent.parent / "custom_sentences" / "de" / "essensplaner.yaml"
TODO = "todo.essensplaner_shopping_list"
TODAY = date(2026, 11, 4)  # Wednesday
THURSDAY = date(2026, 11, 5)
FRIDAY = date(2026, 11, 6)
SATURDAY = date(2026, 11, 7)
DINNER = "abendessen"


async def _call(hass: HomeAssistant, service: str, **data: Any) -> Any:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True
    )


async def _speech(hass: HomeAssistant, intent_type: str, **slots: Any) -> str:
    response = await intent.async_handle(
        hass,
        "test",
        intent_type,
        {key: {"value": value} for key, value in slots.items()},
        language="de",
    )
    return response.speech["plain"]["speech"]


@pytest.fixture
def manager(setup_integration: MockConfigEntry) -> Any:
    """The manager with the starter recipes."""
    return setup_integration.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **options: Any) -> None:
    """Options without a reload (the stock is kept in memory)."""
    merged = {**manager.entry.data, **manager.entry.options, **options}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))


def _recipe(manager: Any, name: str, ingredients: str) -> dict[str, Any]:
    return manager.add_recipe(
        {"name": name, "servings": 2, "ingredients": ingredients, "tags": "Hauptgericht"}
    )


def _stock(manager: Any) -> dict[str, str]:
    """{name: "400 g" …} of the stock."""
    return {i["name"]: i["amount_text"] for i in inventory.view(manager)["items"]}


# ----------------------------------------------------------------------
# The stock: amounts, units, places
# ----------------------------------------------------------------------


async def test_stock_amounts_and_units(hass: HomeAssistant, manager: Any) -> None:
    """Amounts are kept in their base unit, the same thing adds up, the place is guessed,
    and what is taken out says what was missing."""
    assert inventory.parse_text("2 Dosen Tomaten") == ("Tomaten", 2.0, "Dose")
    assert inventory.parse_text("1 kg Reis") == ("Reis", 1000.0, "g")
    assert inventory.parse_text("Reis") == ("Reis", None, "")

    rice = inventory.add(manager, "1 kg Reis")
    assert (rice["name"], rice["amount"], rice["unit"]) == ("Reis", 1000.0, "g")
    assert rice["location"] == inventory.LOCATION_PANTRY
    assert inventory.add(manager, "1 kg Reis")["amount"] == 2000.0
    assert len(manager.inventory) == 1
    cans = inventory.add(manager, "2 Dosen Tomaten", best_before="2026-11-06")
    assert (cans["amount"], cans["unit"]) == (2.0, "Dose")
    assert cans["category"] == "Konserven & Gläser"
    assert inventory.add(manager, "Milch")["location"] == inventory.LOCATION_FRIDGE
    assert inventory.add(manager, "400 g TK-Erbsen")["location"] == inventory.LOCATION_FREEZER

    used = inventory.consume(manager, "Reis", 300, "g")
    assert used["missing"] is None and used["used"] == [{"name": "Reis", "text": "300 g"}]
    assert rice["amount"] == 1700.0
    used = inventory.consume(manager, "Reis", 5, "kg")
    assert used["missing"] == "3,3 kg"
    assert "Reis" not in _stock(manager)

    view = inventory.view(manager)
    states = {i["name"]: (i["state"], i["days_left"]) for i in view["items"]}
    assert states["Tomaten"] == ("urgent", 2)
    assert states["Milch"] == ("ok", None)
    assert (view["count"], view["soon"]) == (3, 1)
    assert [place["count"] for place in view["locations"]] == [1, 1, 1, 0]

    changed = inventory.update(
        manager, cans["id"], {"amount": 3, "location": "Kühlschrank", "best_before": "2026-12-24"}
    )
    assert (changed["amount"], changed["location"]) == (3.0, inventory.LOCATION_FRIDGE)
    assert inventory.item_view(manager, changed)["state"] == "ok"
    assert inventory.update(manager, cans["id"], {"amount": 0})["removed"] is True
    assert "Tomaten" not in _stock(manager)

    for call, key in (
        (lambda: inventory.add(manager, "  "), "inventory_name_required"),
        (lambda: inventory.add(manager, "Reis", location="Mond"), "inventory_location_invalid"),
        (lambda: inventory.add(manager, "Reis", best_before="bald"), "inventory_date_invalid"),
        (lambda: inventory.add(manager, "Reis", amount=-1), "inventory_amount_invalid"),
        (lambda: inventory.update(manager, "gibt-es-nicht", {}), "inventory_item_not_found"),
    ):
        with pytest.raises(ServiceValidationError) as err:
            call()
        assert err.value.translation_key == key


async def test_stock_services_and_export(hass: HomeAssistant, manager: Any) -> None:
    """The services answer with the item's view; the panel gets the stock by place; the
    stock is stored."""
    added = await _call(hass, "inventory_add", item="500 g Spaghetti", note="Vollkorn")
    assert added["item"]["text"] == "500 g Spaghetti"
    assert added["item"]["location_label"] == "Vorratsraum"
    item_id = added["item"]["id"]
    changed = await _call(hass, "inventory_update", item=item_id, amount=250)
    assert (changed["item"]["amount_text"], changed["removed"]) == ("250 g", False)
    found = await _call(hass, "inventory_get", item="Spaghetti")
    assert [i["text"] for i in found["items"]] == ["250 g Spaghetti"]
    used = await _call(hass, "inventory_consume", ingredient="Spaghetti", amount=100, unit="g")
    assert used["missing"] is None
    exported = manager.export()["inventory"]
    assert [(i["name"], i["amount_text"], i["note"]) for i in exported["items"]] == [
        ("Spaghetti", "150 g", "Vollkorn")
    ]
    assert manager._data_to_store()["inventory"] == manager.inventory
    removed = await _call(hass, "inventory_remove", item="Spaghetti")
    assert removed["removed"]["id"] == item_id
    assert manager.inventory == []
    # the three new options are part of the settings (planning / stores), on by default
    fields = {f.key: f for f in FIELDS}
    for key in ("whole_packs", "stock_from_shopping", "stock_from_cooking"):
        assert key in fields
        assert manager.options.get(key, True) is True


# ----------------------------------------------------------------------
# The shopping list and the stock
# ----------------------------------------------------------------------


async def test_shopping_list_takes_stock_once(hass: HomeAssistant, manager: Any) -> None:
    """What is in stock is not bought: covered items are listed apart, partly covered ones
    get the difference and a note – and the stock is handed out only once (a meal planned
    before the list has it first)."""
    pan = _recipe(
        manager,
        "Reispfanne Test",
        "600 g Reis\n400 g Hackfleisch\n2 Dosen gehackte Tomaten\n100 ml Sahne",
    )
    bake = _recipe(manager, "Reisauflauf Test", "600 g Reis\n150 g Schmand")
    inventory.add(manager, "1 kg Reis")
    inventory.add(manager, "150 g Hackfleisch")
    inventory.add(manager, "1 Dose gehackte Tomaten")
    inventory.add(manager, "1 Dose passierte Tomaten")  # another kind: not handed out
    manager.plan_meal(FRIDAY, DINNER, pan, servings=2)

    result = manager.generate_shopping_list(FRIDAY, 1)
    assert [(c["name"], c["stock"]) for c in result["in_stock"]] == [("Reis", "600 g Reis")]
    assert manager.export()["shopping_stock"] == result["in_stock"]
    items = {i["name"]: i for i in manager.shopping}
    assert "Reis" not in items
    assert items["Hackfleisch"]["summary"] == "250 g Hackfleisch"
    assert items["Hackfleisch"]["stock_note"] == "150 g im Vorrat"
    assert items["gehackte Tomaten"]["summary"] == "1 Dose gehackte Tomaten"
    assert items["gehackte Tomaten"]["stock_note"] == "1 Dose im Vorrat"
    assert "stock_note" not in items["Sahne"]
    assert _stock(manager)["Reis"] == "1 kg"  # a list takes nothing out of the stock

    # the meal on Thursday needs 600 g of the rice first: Friday's list buys the rest
    manager.plan_meal(THURSDAY, DINNER, bake, servings=2)
    result = manager.generate_shopping_list(FRIDAY, 1)
    assert result["in_stock"] == []
    rice = next(i for i in manager.shopping if i["name"] == "Reis")
    assert (rice["summary"], rice["stock_note"]) == ("200 g Reis", "400 g im Vorrat")
    # both meals in one list: 1,2 kg needed, 1 kg there
    manager.generate_shopping_list(THURSDAY, 2)
    rice = next(i for i in manager.shopping if i["name"] == "Reis")
    assert (rice["summary"], rice["stock_note"]) == ("200 g Reis", "1 kg im Vorrat")

    # "trotzdem kaufen": the covered item goes on the list and leaves the pantry line
    manager.remove_meal(THURSDAY, DINNER)
    result = manager.generate_shopping_list(FRIDAY, 1)
    assert [c["key"] for c in manager.shopping_stock] == ["reis"]
    manager.shopping_add("600 g Reis")
    assert manager.shopping_stock == []


async def test_check_off_and_cooking_keep_the_stock(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ticked-off item goes into the stock (and out again when the tick is taken back), a
    cooked meal takes its ingredients out – once; both can be switched off."""
    pan = _recipe(manager, "Reispfanne Test", "600 g Reis\n400 g Hackfleisch")
    inventory.add(manager, "1 kg Reis")
    inventory.add(manager, "150 g Hackfleisch")
    manager.plan_meal(TODAY, DINNER, pan, servings=2)
    manager.generate_shopping_list(TODAY, 1)
    meat = next(i for i in manager.shopping if i["name"] == "Hackfleisch")
    assert meat["summary"] == "250 g Hackfleisch"

    manager.shopping_update(meat["uid"], status="completed")
    assert _stock(manager)["Hackfleisch"] == "400 g"
    assert meat["stocked"]["amount"] == 250.0
    # the list again: the bought meat is for this item – it stays ticked off
    manager.generate_shopping_list(TODAY, 1)
    meat = next(i for i in manager.shopping if i["name"] == "Hackfleisch")
    assert (meat["summary"], meat["status"]) == ("250 g Hackfleisch", "completed")
    assert _stock(manager)["Hackfleisch"] == "400 g"
    manager.shopping_update(meat["uid"], status="needs_action")
    assert _stock(manager)["Hackfleisch"] == "150 g"
    assert "stocked" not in meat
    manager.shopping_update(meat["uid"], status="completed")

    manager.mark_cooked(pan, TODAY, DINNER)
    assert manager.plan[TODAY.isoformat()][DINNER]["stock_used"] is True
    assert _stock(manager) == {"Reis": "400 g"}
    manager.mark_cooked(pan, TODAY, DINNER)  # twice: nothing more
    assert _stock(manager) == {"Reis": "400 g"}
    # the pantry staples (option "Vorratszutaten") are never taken out
    inventory.add(manager, "500 g Salz")
    salty = _recipe(manager, "Salzreis Test", "100 g Reis\n10 g Salz")
    manager.mark_cooked(salty, TODAY)
    assert _stock(manager) == {"Reis": "300 g", "Salz": "500 g"}

    # both switched off: the stock is only changed by hand
    _options(monkeypatch, manager, stock_from_shopping=False, stock_from_cooking=False)
    butter = manager.shopping_add("250 g Butter")
    manager.shopping_update(butter["uid"], status="completed")
    assert "Butter" not in _stock(manager)
    manager.plan_meal(THURSDAY, DINNER, salty, servings=2)
    manager.mark_cooked(salty, THURSDAY, DINNER)
    assert _stock(manager)["Reis"] == "300 g"
    assert "stock_used" not in manager.plan[THURSDAY.isoformat()][DINNER]


# ----------------------------------------------------------------------
# Planning: the stock and the rests of opened packs
# ----------------------------------------------------------------------


async def test_planning_prefers_the_stock(hass: HomeAssistant, manager: Any) -> None:
    """Recipes that use what is at home count more – clearly more when it has to go soon –
    and say why; what earlier meals need is not counted again."""
    pot = _recipe(manager, "Hack-Reis-Topf Test", "500 g Hackfleisch\n300 g Reis")
    other = _recipe(manager, "Linsentopf Test", "250 g Linsen\n2 Karotten")
    assert inventory.reasons(manager, pot, THURSDAY, 2, DINNER) == []
    inventory.add(manager, "1 kg Reis")
    ctx = inventory.context(manager, THURSDAY)
    plain = inventory.factor(manager, pot, 2, ctx)
    assert plain > 1.0
    assert inventory.factor(manager, other, 2, ctx) == 1.0
    assert inventory.reasons(manager, pot, THURSDAY, 2, DINNER) == ["🏠 aus dem Vorrat: Reis"]

    inventory.add(manager, "500 g Hackfleisch", best_before="2026-11-06")
    ctx = inventory.context(manager, THURSDAY)
    assert inventory.factor(manager, pot, 2, ctx) > 1.5 * plain
    reasons = season.suggest_reasons(manager, pot, THURSDAY, 2, meal=DINNER)
    assert "⏳ Hackfleisch muss weg (bis 6.11.)" in reasons
    assert "🏠 aus dem Vorrat: Reis" in reasons
    assert inventory.soon_for_ai(manager, THURSDAY) == [
        {
            "ingredient": "Hackfleisch",
            "amount": "500 g",
            "best_before": "2026-11-06",
            "use_soon": True,
        },
        {"ingredient": "Reis", "amount": "1 kg"},
    ]

    # planned on Thursday: on Friday the meat is gone, the rest of the rice still counts
    manager.plan_meal(THURSDAY, DINNER, pot, servings=2)
    assert inventory.reasons(manager, pot, FRIDAY, 2, DINNER) == ["🏠 aus dem Vorrat: Reis"]
    # "Was kann ich kochen?" without ingredients asks the stock
    found = await _call(hass, "find_by_ingredients", count=3)
    assert found["from_stock"] is True
    assert found["recipes"][0]["name"] == "Hack-Reis-Topf Test"


async def test_planning_uses_up_opened_packs(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A recipe that uses the rest of an opened fresh pack while it is good gets a clear
    bonus and says so; a small rest is cooked with its meal ("ganze Packung verwenden"), a
    big one becomes a hint with recipes for it. Off: nothing of it."""
    bake = _recipe(manager, "Reisauflauf Test", "300 g Reis\n100 ml Sahne\n150 g Schmand")
    pasta = _recipe(manager, "Sahnenudeln Test", "250 g Nudeln\n100 ml Sahne")
    plain = _recipe(manager, "Linsentopf Test", "250 g Linsen\n2 Karotten")
    assert packs.shelf("Sahne").kind == packs.FRESH
    assert packs.shelf("Reis").kind == packs.STABLE
    manager.plan_meal(THURSDAY, DINNER, bake, servings=2)

    assert packs.reasons(manager, pasta, FRIDAY, 2, DINNER) == [
        "♻️ verbraucht die restliche Sahne von Donnerstag"
    ]
    ctx = packs.context(manager, FRIDAY)
    assert packs.factor(manager, pasta, 2, ctx) >= 2.0
    assert packs.factor(manager, plain, 2, ctx) == 1.0
    assert "♻️ verbraucht die restliche Sahne von Donnerstag" in season.suggest_reasons(
        manager, pasta, FRIDAY, 2, meal=DINNER
    )
    # the cream is good for four days: not any more ten days later
    assert packs.reasons(manager, pasta, date(2026, 11, 15), 2, DINNER) == []

    hints = packs.plan_hints(manager, TODAY, 7)
    slot = hints[f"{THURSDAY.isoformat()}|{DINNER}"]
    assert slot["whole"] == ["ganze Packung verwenden: 200 g statt 150 g Schmand"]
    (rest,) = slot["rests"]
    assert (rest["text"], rest["until"], rest["freeze"]) == (
        "Rest: 100 g Sahne",
        "2026-11-09",
        True,
    )
    assert {"id": pasta["id"], "name": "Sahnenudeln Test"} in rest["recipes"]
    assert bake["id"] not in {r["id"] for r in rest["recipes"]}
    assert [r["ingredient"] for r in packs.open_rests(manager, TODAY, 7)] == ["Sahne"]
    assert manager.export()["pack_hints"] == hints

    # the pasta planned on Friday uses the rest up: the hint is gone, the meal says why
    manager.plan_meal(FRIDAY, DINNER, pasta, servings=2)
    hints = packs.plan_hints(manager, TODAY, 7)
    assert hints[f"{THURSDAY.isoformat()}|{DINNER}"]["rests"] == []
    assert hints[f"{FRIDAY.isoformat()}|{DINNER}"]["uses"] == [
        "♻️ verbraucht die restliche Sahne von Donnerstag"
    ]

    _options(monkeypatch, manager, whole_packs=False)
    assert packs.context(manager, SATURDAY) is None
    assert packs.factor(manager, pasta, 2, None) == 1.0
    assert packs.reasons(manager, pasta, SATURDAY, 2, DINNER) == []
    assert packs.plan_hints(manager, TODAY, 7) == {}
    assert manager.export()["whole_packs"] is False


# ----------------------------------------------------------------------
# Quantities on the shopping list
# ----------------------------------------------------------------------


async def test_counts_of_articles_added_by_hand(hass: HomeAssistant, manager: Any) -> None:
    """The same article again is one more of it; the count is set on the row and the price
    follows; a weight without a pack is bought that often."""
    first = await _call(hass, "add_shopping_item", item="Butter")
    assert (first["merged"], first["item"]["qty"]["count"]) == (False, 1)
    assert first["item"]["qty"]["counted"] is True
    price = first["item"]["price"]
    second = await _call(hass, "add_shopping_item", item="Butter")
    assert second["merged"] is True
    assert len(manager.shopping) == 1
    assert (second["item"]["summary"], second["item"]["qty"]["full"]) == ("2 Butter", "2 × Butter")
    assert second["item"]["price"] == pytest.approx(2 * price)
    third = await _call(hass, "add_shopping_item", item="3 × Butter")
    assert third["item"]["summary"] == "5 Butter"

    uid = third["item"]["uid"]
    changed = await _call(hass, "set_shopping_count", item=uid, count=3)
    assert changed["item"]["summary"] == "3 Butter"
    assert changed["item"]["price"] == pytest.approx(3 * price)
    assert text(manager.shopping[0]) == "3 Butter"
    with pytest.raises(ServiceValidationError):
        await _call(hass, "set_shopping_count", item="gibt-es-nicht", count=2)

    meat = manager.shopping_add("500 g Hackfleisch")
    once = meat["price"]
    assert quantity(meat)["count"] == 1
    manager.shopping_set_count(meat["uid"], 2)
    qty = quantity(meat)
    assert (qty["full"], qty["text"], qty["need"]) == (
        "2 × 500 g Hackfleisch",
        "2 × 500 g Hackfleisch",
        None,
    )
    assert meat["price"] == pytest.approx(2 * once)
    manager.shopping_set_count(meat["uid"], None)  # back to what the text says
    assert "count" not in meat and meat["price"] == pytest.approx(once)

    assert parse_count_text("3 × Spaghetti 500 g") == (3, "Spaghetti 500 g")
    assert parse_count_text("2x Butter") == (2, "Butter")
    assert parse_count_text("Butter") is None


async def test_counts_of_products_and_the_plan(hass: HomeAssistant, manager: Any) -> None:
    """A row with a product reads "2 × Spaghetti 500 g" – on the to-do list, in the copied
    list and for the assistant; a count set by hand survives the next list from the plan."""
    manager.save_branch(
        {"store": "Aldi Süd", "street": "Lindenweg 5", "postcode": "12345", "city": "Musterstadt"}
    )
    product = save_manual(
        manager,
        {
            "store": "Aldi Süd",
            "name": "Spaghetti",
            "brand": "Mühlenhof",
            "pack": "500 g",
            "price": 0.99,
            "ingredient": "Spaghetti",
        },
    )
    added = await _call(hass, "add_shopping_item", item="Spaghetti", product_id=product["id"])
    qty = added["item"]["qty"]
    assert (qty["product"], qty["pack"], qty["full"]) == (True, "500 g", "1 × Spaghetti 500 g")
    again = await _call(hass, "add_shopping_item", item="Spaghetti", product_id=product["id"])
    assert again["merged"] is True
    assert again["item"]["qty"]["full"] == "2 × Spaghetti 500 g"
    assert again["item"]["price"] == pytest.approx(1.98)
    uid = again["item"]["uid"]

    await hass.async_block_till_done()
    listed = await hass.services.async_call(
        "todo", "get_items", {"entity_id": TODO}, blocking=True, return_response=True
    )
    assert [i["summary"] for i in listed[TODO]["items"]] == ["2 × Spaghetti 500 g"]
    # "3 × …" typed in the to-do app is the new count, not a new name
    await hass.services.async_call(
        "todo",
        "update_item",
        {"entity_id": TODO, "item": uid, "rename": "3 × Spaghetti 500 g"},
        blocking=True,
    )
    item = manager.shopping[0]
    assert (quantity(item)["count"], item["price"]) == (3, pytest.approx(2.97))
    assert "3 × Spaghetti 500 g" in str(manager.shopping_overview()["groups"])
    assert "3 × Spaghetti 500 g" in await _speech(hass, "essensplaner_get_shopping_list")
    manager.shopping_delete([uid])

    # from the plan: 400 g needed, one pack of 500 g – and two when the user says so
    pasta = _recipe(manager, "Nudeln Test", "400 g Spaghetti\n1 Zwiebel")
    manager.plan_meal(FRIDAY, DINNER, pasta, servings=2)
    manager.generate_shopping_list(FRIDAY, 1)
    item = next(i for i in manager.shopping if i["name"] == "Spaghetti")
    assert item["product"]["id"] == product["id"]
    onion = next(i for i in manager.shopping if i["name"] == "Zwiebel")
    assert quantity(onion)["counted"] is False  # no pack: "1 Zwiebel" as before
    qty = quantity(item)
    assert (qty["full"], qty["need"], qty["text"]) == (
        "1 × Spaghetti 500 g",
        "400 g",
        "400 g Spaghetti",
    )
    manager.shopping_set_count(item["uid"], 2)
    assert quantity(item)["text"] == "2 × Spaghetti 500 g"
    manager.generate_shopping_list(FRIDAY, 1)
    item = next(i for i in manager.shopping if i["name"] == "Spaghetti")
    assert (quantity(item)["count"], quantity(item)["user"]) == (2, True)
    assert item["price"] == pytest.approx(1.98)
    # the plan needs more than the count now: it gets what it needs
    manager.plan_meal(FRIDAY, DINNER, pasta, servings=8)
    manager.generate_shopping_list(FRIDAY, 1)
    item = next(i for i in manager.shopping if i["name"] == "Spaghetti")
    assert (quantity(item)["count"], quantity(item)["user"]) == (4, False)


# ----------------------------------------------------------------------
# Voice
# ----------------------------------------------------------------------


async def test_stock_intents(hass: HomeAssistant, manager: Any) -> None:
    """Jarvis fills, reads and empties the stock, and cooks with it."""
    said = await _speech(hass, "essensplaner_inventory_add", item="2 Dosen Tomaten")
    assert said == "Alles klar, ich habe 2 Dosen Tomaten in den Vorratsraum gelegt."
    said = await _speech(hass, "essensplaner_inventory_add", item="1 kg Reis in den Keller")
    assert "1 kg Reis" in said
    said = await _speech(
        hass, "essensplaner_inventory_add", item="500 g Hackfleisch", location="Gefrierschrank"
    )
    assert said.endswith("in den Gefrierschrank gelegt.")
    assert _stock(manager) == {"Tomaten": "2 Dosen", "Reis": "1 kg", "Hackfleisch": "500 g"}

    said = await _speech(hass, "essensplaner_inventory_get")
    assert said.startswith("Im Vorrat sind 3 Einträge.")
    assert "2 Dosen Tomaten" in said and "Gefrierschrank: 500 g Hackfleisch" in said
    assert await _speech(hass, "essensplaner_inventory_get", item="Reis") == (
        "Ja, im Vorrat: 1 kg Reis (Vorratsraum)."
    )
    assert await _speech(hass, "essensplaner_inventory_get", item="Zimt") == (
        "Nein, Zimt ist nicht im Vorrat."
    )

    pot = _recipe(manager, "Hack-Reis-Topf Test", "500 g Hackfleisch\n300 g Reis")
    said = await _speech(hass, "essensplaner_cook_with")
    assert pot["name"] in said

    said = await _speech(hass, "essensplaner_inventory_remove", item="der Reis")
    assert "Reis" in said and "Reis" not in _stock(manager)
    assert "nicht im Vorrat" in await _speech(hass, "essensplaner_inventory_remove", item="Zimt")
    manager.inventory.clear()
    assert "Vorrat ist leer" in await _speech(hass, "essensplaner_inventory_get")

    # the shopping list says the count
    await _speech(hass, "essensplaner_add_shopping_item", item="Butter")
    said = await _speech(hass, "essensplaner_add_shopping_item", item="Butter")
    assert said.startswith("2 Butter steht jetzt auf der Einkaufsliste")


@pytest.mark.parametrize(
    ("sentence", "intent_name", "slots"),
    [
        ("was haben wir noch im vorrat", "essensplaner_inventory_get", {}),
        ("haben wir noch reis", "essensplaner_inventory_get", {"item": "reis"}),
        (
            "wir haben noch 2 dosen tomaten",
            "essensplaner_inventory_add",
            {"item": "2 dosen tomaten"},
        ),
        (
            "lege 1 kg reis in den vorrat",
            "essensplaner_inventory_add",
            {"item": "1 kg reis"},
        ),
        ("die milch ist leer", "essensplaner_inventory_remove", {"item": "die milch"}),
        ("was kann ich kochen", "essensplaner_cook_with", {}),
    ],
)
def test_stock_sentences(sentence: str, intent_name: str, slots: dict[str, str]) -> None:
    """The German sentences of the stock reach their intents."""
    intents = Intents.from_dict(yaml.safe_load(SENTENCES.read_text(encoding="utf-8")))
    result = recognize_best(sentence, intents, best_slot_name="name")
    assert result is not None, sentence
    assert result.intent.name == intent_name
    found = {name: str(entity.value).strip() for name, entity in result.entities.items()}
    assert found == slots
