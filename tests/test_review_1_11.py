"""1.11.0 "Neue Rezepte prüfen" (review.py) and recipes made from articles: proposals from
ready food, release, reject, imports that wait, the repair of older recipes, links that
survive an edit, "Als Essen", websockets.

Stores and people are fictional; the brands are real product names."""

from __future__ import annotations

from datetime import date, timedelta
import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import intent
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.essensplaner import inventory
from custom_components.essensplaner.const import DOMAIN
from custom_components.essensplaner.diagnostics import async_get_config_entry_diagnostics
from custom_components.essensplaner.ingredients import fold, format_ingredient
from custom_components.essensplaner.kinds import classify_kind
from custom_components.essensplaner.manager import EssensplanerManager
from custom_components.essensplaner.products import (
    PICK_BOUGHT,
    RECIPE_STEP,
    classify_product,
    product_detail,
    product_to_recipe,
    protected_ids,
    prune_products,
    record_pick,
    save_as_recipe,
    save_manual,
    set_favorite,
)
from custom_components.essensplaner.review import (
    MAX_PROPOSALS,
    MAX_REJECTED,
    REVIEW_DELAY,
    keep_links,
    same_line,
)

BAGUETTE = "Bistro Baguette Salami 250g"
PAGE = """<html><head><script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Recipe", "name": "Omas Kartoffelgratin",
 "recipeIngredient": ["1 kg Kartoffeln", "200 ml Sahne"],
 "recipeInstructions": "Schichten und backen.", "recipeYield": "4 Portionen"}
</script></head><body></body></html>"""
URL = "https://www.example.com/gratin"


def _product(
    manager: EssensplanerManager,
    name: str = BAGUETTE,
    brand: str = "Dr. Oetker",
    pack: str = "250 g",
    store: str = "REWE",
    price: float | None = 2.29,
    **more: Any,
) -> dict[str, Any]:
    """An article of the product database."""
    slug = fold(f"{store} {brand} {name}").replace(" ", "-")
    data = {"store": store, "name": name, "brand": brand, "pack": pack, "price": price}
    return save_manual(
        manager,
        {**data, "image": f"https://img.example.org/{slug}.webp", "category": "Tiefkühl", **more},
    )


def _stock(manager: EssensplanerManager, product: dict[str, Any], name: str = "") -> Any:
    return inventory.add(manager, name or product["name"], 1, "Stück", product_id=product["id"])


def _waiting(manager: EssensplanerManager) -> list[dict[str, Any]]:
    return list(manager.review_recipes.values())


async def _reload(hass: HomeAssistant, entry: MockConfigEntry) -> EssensplanerManager:
    """Everything saved and loaded again (a restart)."""
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


async def _call(hass: HomeAssistant, service: str, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, service, data, blocking=True, return_response=True
    )


async def _ws(client: Any, command: str, **data: Any) -> dict[str, Any]:
    await client.send_json_auto_id({"type": f"{DOMAIN}/{command}", **data})
    return await client.receive_json()


# ----------------------------------------------------------------------
# Recipes made from an article
# ----------------------------------------------------------------------


async def test_recipe_from_a_ready_meal(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The user's example: a baguette pack is a meal for one, not for the household (2)."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe = product_to_recipe(manager, product["id"])
    assert recipe["name"] == f"Dr. Oetker {BAGUETTE}"
    assert (recipe["servings"], recipe["kind"], recipe["kind_source"]) == (1, "meal", "rule")
    assert recipe["tags"] == ["Fertiggericht", "Hauptgericht"]
    assert recipe["steps"] == [RECIPE_STEP] and recipe["image"] == product["image"]
    line = recipe["ingredients"][0]
    assert (line["amount"], line["unit"], line["note"]) == (1, "Pck.", "250 g")
    assert line["product_id"] == product["id"]
    assert manager.recipe_cost(recipe)["total"] == 2.29
    # it is no proposal any more, the article knows its recipe
    set_favorite(manager, product["id"], "baguette")
    assert manager.refresh_proposals() == 0
    assert manager.ready_view(product) == {
        "kind": "meal",
        "servings": 1,
        "recipe_id": recipe["id"],
    }


@pytest.mark.parametrize(
    ("name", "brand", "pack", "kind", "tags", "servings"),
    [
        ("Almighurt Erdbeere", "Ehrmann", "150 g", "snack", ["Snack"], 1),
        ("Grand Dessert Schoko", "Ehrmann", "190 g", "dessert", ["Dessert"], 1),
        ("Kräuterbutter Baguette", "Meggle", "160 g", "side", ["Beilage"], 1),
        ("Lasagne Bolognese", "Bergland", "1 kg", "meal", ["Fertiggericht", "Hauptgericht"], 3),
        ("Butter", "Bergland", "250 g", "component", ["Bestandteil"], 1),
    ],
)
async def test_kind_tags_and_servings(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    name: str,
    brand: str,
    pack: str,
    kind: str,
    tags: list[str],
    servings: int,
) -> None:
    """Yoghurt is a snack or a dessert; only a meal is a "Fertiggericht". An ingredient can
    be saved, too: one portion."""
    manager = setup_integration.runtime_data
    recipe = product_to_recipe(manager, _product(manager, name, brand, pack, category=None)["id"])
    assert (recipe["kind"], recipe["tags"], recipe["servings"]) == (kind, tags, servings)


async def test_save_again_changes_the_recipe(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An article has one recipe: saving again returns it, with the changes of the check
    sheet; a taken name is an error only when the user typed it."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe, created = save_as_recipe(
        manager, product["id"], name="Baguette für mich", servings=2, kind="snack"
    )
    assert created and recipe["name"] == "Baguette für mich"
    assert (recipe["servings"], recipe["kind"], recipe["kind_source"]) == (2, "snack", "user")
    assert recipe["tags"] == ["Snack"]  # nobody chose tags: they follow the kind
    updated = recipe["updated"]
    same, created = save_as_recipe(manager, product["id"], servings=2, kind="snack")
    assert not created and same["id"] == recipe["id"] and same["updated"] == updated
    same, created = save_as_recipe(manager, product["id"], servings=1, kind="meal")
    assert not created and (same["servings"], same["kind"]) == (1, "meal")
    assert same["tags"] == ["Fertiggericht", "Hauptgericht"]
    assert len([r for r in manager.recipes.values() if manager.products.get(product["id"])]) > 1
    with pytest.raises(ServiceValidationError) as err:
        save_as_recipe(manager, product["id"], name="Linsensuppe")
    assert err.value.translation_key == "recipe_exists"
    # the sheet always sends a kind: the one it has anyway is no choice of the user
    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g")
    rule, _ = save_as_recipe(manager, pizza["id"], name="Freitagspizza", servings=1, kind="meal")
    assert (rule["kind"], rule["kind_source"]) == ("meal", "rule")
    # another article with the title of a homemade recipe gets its store
    soup = _product(manager, "Linsensuppe", "", "800 g")
    recipe, created = save_as_recipe(manager, soup["id"])
    assert created and recipe["name"] == "Linsensuppe (REWE)" and recipe["servings"] == 2
    with pytest.raises(ServiceValidationError) as err:
        save_as_recipe(manager, _product(manager, "Tomatensuppe", "")["id"], name="linsensuppe")
    assert err.value.translation_key == "recipe_exists"


async def test_a_homemade_dish_is_no_article(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Saving an article never changes a dish the user made of it – his spaghetti, his pizza
    evening of two packs: the article gets a recipe of its own."""
    manager = setup_integration.runtime_data
    noodles = _product(manager, "Spaghetti Nr. 5", "Barilla", "500 g", category="Nudeln & Reis")
    mine = product_to_recipe(manager, noodles["id"])
    changes = {"name": "Nudeln für die Kinder", "servings": 4, "steps": ["Kochen."], "notes": ""}
    mine = manager.update_recipe(mine["id"], changes)
    assert product_detail(manager, noodles["id"])["ready"] is None  # the panel: a new one
    title = "Barilla Spaghetti Nr. 5"
    recipe, created = save_as_recipe(manager, noodles["id"], name=title, servings=1, kind="meal")
    assert created and recipe["name"] == title and recipe["servings"] == 1
    assert manager.recipes[mine["id"]] is mine and mine["servings"] == 4
    # from now on the article is the new one, also in the sheet
    assert manager.article_recipe(noodles)["id"] == recipe["id"]
    assert save_as_recipe(manager, noodles["id"]) == (recipe, False)

    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g")
    line = {"name": pizza["name"], "amount": 2, "unit": "Pck.", "product_id": pizza["id"]}
    evening = manager.add_recipe(
        {"name": "Pizzaabend", "ingredients": [line], "steps": ["Backen."], "servings": 4}
    )
    assert save_as_recipe(manager, pizza["id"]) == (evening, False)  # it has one: shown
    recipe, created = save_as_recipe(manager, pizza["id"], servings=2, kind="snack")
    assert created and recipe["name"] == "Dr. Oetker Ristorante Pizza Salami"
    assert (evening["name"], evening["servings"], evening["kind"]) == ("Pizzaabend", 4, "meal")
    # an ingredient for the user – the recipe he made of it is still its recipe
    classify_product(manager, pizza["id"], eat={"kind": "none"})
    again, created = save_as_recipe(manager, pizza["id"], servings=3)
    assert not created and again["id"] == recipe["id"] and again["servings"] == 3


async def test_two_articles_with_one_title(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "Lasagne Bolognese" of Lidl (400 g) and of REWE (1 kg) are two recipes, each with its
    own pack and price – a brand's one at two chains is one."""
    manager = setup_integration.runtime_data
    name = "Lasagne Bolognese"
    small = _product(manager, name, "", "400 g", "Lidl", 1.99)
    big = _product(manager, name, "", "1 kg", "REWE", 4.99)
    first = product_to_recipe(manager, small["id"])
    assert first["name"] == name and first["servings"] == 1
    assert manager.ready_view(big)["recipe_id"] is None
    # the sheet always sends the title as the name: nobody typed it
    recipe, created = save_as_recipe(manager, big["id"], name=name, servings=3)
    assert created and recipe["name"] == "Lasagne Bolognese (REWE)" and recipe["servings"] == 3
    assert manager.recipe_cost(recipe)["total"] == 4.99
    assert manager.recipes[first["id"]]["servings"] == 1
    assert manager.recipe_cost(first)["total"] == 1.99
    assert manager.ready_view(big)["recipe_id"] == recipe["id"]
    assert manager.ready_view(small)["recipe_id"] == first["id"]
    # the same while the other one waits for approval
    manager.delete_recipe(first["id"])
    manager.delete_recipe(recipe["id"])
    manager.review_rejected.clear()
    _stock(manager, small)
    assert manager.refresh_proposals() == 1
    waiting = _waiting(manager)[0]
    assert manager.waiting_article(big) is None
    recipe, created = save_as_recipe(manager, big["id"])
    assert created and recipe["ingredients"][0]["product_id"] == big["id"]
    assert waiting["id"] in manager.review_recipes
    # one of a brand is the same at every chain, and a recipe without an article is found
    here = _product(manager, pack="250 g")
    there = _product(manager, pack="250 g", store="Lidl")
    recipe = product_to_recipe(manager, here["id"])
    assert manager.ready_view(there)["recipe_id"] == recipe["id"]
    recipe["ingredients"][0].pop("product_id")
    manager.products.revision += 1
    assert manager.ready_view(here)["recipe_id"] == recipe["id"]


@pytest.mark.parametrize(
    ("name", "brand", "pack", "category", "hint"),
    [
        ("Kartoffelknödel", "", "750 g", "Kühlregal", ("side", 4)),
        ("Kaisergemüse", "Bergland", "750 g", "Tiefkühl", ("side", 4)),
        ("Kroketten", "", "750 g", "Tiefkühl", None),
        ("Butter", "Bergland", "250 g", "Milchprodukte & Eier", ("component", 1)),
        ("Gnocchi", "Bergland", None, "Nudeln & Reis", ("meal", 1)),
        ("Spülmittel", "Bergland", "500 ml", "Haushalt", None),
    ],
)
async def test_hint_for_what_the_rules_do_not_know(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    name: str,
    brand: str,
    pack: str,
    category: str,
    hint: tuple[str, int] | None,
) -> None:
    """The check sheet starts with what an article without a rule could be: 750 g of
    dumplings are a side for four, not a meal for one – so does a recipe without choices."""
    manager = setup_integration.runtime_data
    product = _product(manager, name, brand, pack, category=category)
    detail = product_detail(manager, product["id"])
    wanted = {"kind": hint[0], "servings": hint[1]} if hint else None
    assert detail["ready_hint"] == wanted
    assert detail["ready"] is None or wanted is None  # ready food says so itself
    _stock(manager, product)
    view = inventory.view(manager)
    assert view["items"][0]["ready_hint"] == view["groups"][0]["ready_hint"] == wanted
    if wanted:
        recipe = product_to_recipe(manager, product["id"])
        assert (recipe["kind"], recipe["servings"]) == hint


async def test_recipe_from_a_stock_item(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A stock item makes a recipe of its article, or of its name and pack."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    linked = _stock(manager, product)
    recipe, created = save_as_recipe(manager, item_id=linked["id"])
    assert created and recipe["ingredients"][0]["product_id"] == product["id"]
    loose = inventory.add(manager, "Pizza Salami", 320, "g")
    recipe, created = save_as_recipe(manager, item_id=loose["id"])
    line = recipe["ingredients"][0]
    assert created and "product_id" not in line and line["name"] == "Pizza Salami"
    assert (recipe["servings"], recipe["kind"], recipe["notes"]) == (1, "meal", "")
    assert recipe["tags"] == ["Fertiggericht", "Hauptgericht"]
    again, created = save_as_recipe(manager, item_id=loose["id"], servings=2)
    assert not created and again["id"] == recipe["id"] and again["servings"] == 2
    view = {i["name"]: i["ready"] for i in inventory.view(manager)["items"]}
    assert view["Pizza Salami"] == {"kind": "meal", "servings": 2, "recipe_id": recipe["id"]}
    with pytest.raises(ServiceValidationError) as err:
        save_as_recipe(manager, item_id="nope")
    assert err.value.translation_key == "inventory_item_not_found"


async def test_ready_on_cards_and_stock(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Product cards, product_detail and stock items of ready food say so."""
    manager = setup_integration.runtime_data
    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g")
    butter = _product(manager, "Butter", "Bergland", category="Milchprodukte & Eier")
    detail = product_detail(manager, pizza["id"])
    assert detail["ready"] == {"kind": "meal", "servings": 1, "recipe_id": None}
    assert detail["product"]["ready"] == detail["ready"] and detail["product"]["eat"] is None
    assert product_detail(manager, butter["id"])["ready"] is None
    _stock(manager, pizza)
    _stock(manager, butter)
    shown = inventory.view(manager)
    ready = {row["name"]: row["ready"] for row in shown["items"]}
    assert ready == {"Ristorante Pizza Salami": detail["ready"], "Butter": None}
    assert sorted(str(g["ready"]) for g in shown["groups"]) == sorted(map(str, ready.values()))
    # a homemade dish of one ingredient makes no food of it, a saved recipe does
    line = {"name": "Butter", "amount": 50, "unit": "g", "product_id": butter["id"]}
    manager.add_recipe({"name": "Buttertraum", "ingredients": [line], "steps": ["Schmelzen."]})
    assert manager.ready_view(butter) is None


async def test_eat_wins_over_the_rules(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "Als Essen": the choice of the user, kept over a restart; a waiting proposal follows."""
    manager = setup_integration.runtime_data
    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g")
    _stock(manager, pizza)
    assert manager.refresh_proposals() == 1
    product = classify_product(manager, pizza["id"], eat={"kind": "snack", "servings": 3})
    assert product["eat"] == {"kind": "snack", "servings": 3}
    assert product.get("checked") != "user"  # its aisle is still sorted by the rules
    waiting = _waiting(manager)[0]
    assert (waiting["kind"], waiting["servings"], waiting["tags"]) == ("snack", 3, ["Snack"])
    classify_product(manager, pizza["id"], eat={"kind": "none"})
    assert manager.ready_view(pizza) is None and not manager.review_recipes
    assert manager.refresh_proposals() == 0
    manager = await _reload(hass, setup_integration)
    pizza = manager.products.get(pizza["id"])
    assert pizza["eat"] == {"kind": "none"} and not manager.review_recipes
    classify_product(manager, pizza["id"], eat=None)
    assert "eat" not in pizza and manager.ready_view(pizza)["kind"] == "meal"
    # chosen before saving: the kind is the user's
    butter = _product(manager, "Butter", "Bergland", category="Milchprodukte & Eier")
    classify_product(manager, butter["id"], eat={"kind": "side", "servings": 4})
    recipe = product_to_recipe(manager, butter["id"])
    assert (recipe["kind"], recipe["kind_source"], recipe["servings"]) == ("side", "user", 4)


async def test_eat_changes_the_recipe_of_the_article(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "Als Essen" of an article that is in the recipe book already: its recipe follows, so
    the sheet, the price per portion and "Einplanen" say the same."""
    manager = setup_integration.runtime_data
    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g")
    recipe = product_to_recipe(manager, pizza["id"])
    assert (recipe["kind"], recipe["servings"]) == ("meal", 1)
    classify_product(manager, pizza["id"], eat={"kind": "snack", "servings": 2})
    view = {"kind": "snack", "servings": 2, "recipe_id": recipe["id"]}
    assert manager.ready_view(pizza) == view
    recipe = manager.recipes[recipe["id"]]
    assert (recipe["kind"], recipe["kind_source"], recipe["tags"]) == ("snack", "user", ["Snack"])
    assert manager.recipe_cost(recipe)["per_serving"] == round(2.29 / 2, 2)
    # only an ingredient: the recipe the user made stays as it is, also afterwards
    classify_product(manager, pizza["id"], eat={"kind": "none"})
    assert manager.recipes[recipe["id"]] is recipe and manager.ready_view(pizza) is None
    classify_product(manager, pizza["id"], eat=None)
    assert manager.ready_view(pizza) == view
    # "Automatisch" after a kind of the user: by the rules again
    classify_product(manager, pizza["id"], eat={"kind": "dessert", "servings": 4})
    assert manager.ready_view(pizza)["servings"] == 4
    classify_product(manager, pizza["id"], eat=None)
    assert manager.ready_view(pizza) == {**view, "kind": "meal", "servings": 1}
    # sorting it (its aisle) says nothing about the recipe
    manager.update_recipe(recipe["id"], {"servings": 3})
    classify_product(manager, pizza["id"], category="Tiefkühl", eat=None)
    assert manager.recipes[recipe["id"]]["servings"] == 3

    # two packs for four, cooked at home: the portions of one pack are not those of the dish
    line = {"name": "Ristorante Pizza Tonno", "amount": 2, "unit": "Pck."}
    tonno = _product(manager, "Ristorante Pizza Tonno", pack="355 g")
    line["product_id"] = tonno["id"]
    dish = manager.add_recipe(
        {"name": "Pizzaabend", "ingredients": [line], "steps": ["Backen."], "servings": 4}
    )
    classify_product(manager, tonno["id"], eat={"kind": "snack", "servings": 3})
    assert manager.recipes[dish["id"]] is dish


async def test_the_price_of_a_card_is_that_of_the_whole_recipe(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "1,79 € bei Lidl" only while the recipe is this one pack – with a banana, or with half
    a pack, the card says what its ingredients cost together."""
    manager = setup_integration.runtime_data
    joghurt = _product(manager, "Fruchtjoghurt Erdbeere", "Wiesental", "500 g", "Lidl", 1.79)
    set_favorite(manager, joghurt["id"], "joghurt")
    line = {"name": joghurt["name"], "amount": 500, "unit": "g", "product_id": joghurt["id"]}

    def _card(*ingredients: Any) -> dict[str, Any]:
        recipe = manager.add_waiting(
            {"name": "Joghurt", "ingredients": list(ingredients), "servings": 4}, "product"
        )
        return next(c for c in manager.review_export()["items"] if c["id"] == recipe["id"])

    assert _card(line)["price"]["text"] == "1,79 € bei Lidl"
    for more in ([line, "1 Banane"], [{**line, "amount": 250}]):
        card = _card(*more)
        assert card["price"] is None and card["cost"]["total"] not in (0, 1.79)


def test_kind_of_an_article_recipe_without_tags() -> None:
    """ "Bistro Baguette Salami" is a meal, though a "Baguette" is a side."""
    line = {"name": "Bistro Baguette Salami", "amount": 1, "unit": "Pck."}
    recipe = {"name": "Bistro Baguette Salami", "ingredients": [line], "tags": []}
    assert classify_kind({**recipe, "steps": [RECIPE_STEP]}) == "meal"
    plain = {"name": "Baguette", "ingredients": [line, line], "steps": ["Backen."], "tags": []}
    assert classify_kind(plain) == "side"


# ----------------------------------------------------------------------
# Proposals
# ----------------------------------------------------------------------


async def test_proposals_stock_bought_favorite(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Ready food in stock, bought or ⭐ waits for approval – no ingredients, no sweets, nothing
    that is only in an offer."""
    manager = setup_integration.runtime_data
    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g")
    terrine = _product(manager, "5 Minuten Terrine Nudeln", "Maggi", "", "Lidl", None)
    terrine["pack_amount"] = None  # a receipt or an offer without a size
    yoghurt = _product(manager, "Almighurt Erdbeere", "Ehrmann", "4 x 150 g", "Lidl", 1.99)
    other = _product(manager, "Lasagne Bolognese", "Bergland", "400 g")
    butter = _product(manager, "Butter", "Bergland", category="Milchprodukte & Eier")
    chips = _product(manager, "Chips Paprika", "Funny-frisch", "150 g", category=None)
    for product in (pizza, butter, chips):
        _stock(manager, product)
    record_pick(manager, "terrine", terrine["id"], PICK_BOUGHT, date(2026, 10, 30))
    set_favorite(manager, yoghurt["id"], "joghurt")
    assert manager.refresh_proposals() == 3
    found = {r["review"]["product_id"]: r for r in _waiting(manager)}
    assert set(found) == {pizza["id"], terrine["id"], yoghurt["id"]} and other["id"] not in found
    review = found[pizza["id"]]["review"]
    assert (review["origin"], review["reason"]) == ("product", "aus deinem Vorrat")
    assert review["created"] == "2026-11-04" and review["hints"] == []
    assert found[terrine["id"]]["review"]["reason"] == "gekauft am 30.10."
    assert "Packungsgröße" in found[terrine["id"]]["review"]["hints"][0]
    assert found[yoghurt["id"]]["review"]["reason"] == "⭐ Lieblingsprodukt"
    assert (found[yoghurt["id"]]["kind"], found[yoghurt["id"]]["servings"]) == ("snack", 4)
    # the newest one first in the panel; looking again changes nothing
    items = manager.review_export()["items"]
    assert [i["product_id"] for i in items] == [pizza["id"], terrine["id"], yoghurt["id"]]
    before = json.dumps(manager.review_recipes)
    assert manager.refresh_proposals() == 0 and json.dumps(manager.review_recipes) == before


async def test_proposals_only_once(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Not when a recipe of this article or title exists, not after a rejection, the same
    brand line of two chains once; own brands of two chains are two articles."""
    manager = setup_integration.runtime_data
    manager.add_recipe({"name": "Dr. Oetker Ristorante Pizza Tonno", "ingredients": ["1 Pizza"]})
    _stock(manager, _product(manager, "Ristorante Pizza Tonno", pack="355 g"))
    assert manager.refresh_proposals() == 0  # its title is taken
    first = _product(manager, "Bistro Baguette Salami")
    second = _product(manager, "Bistro Baguette", store="Lidl")
    assert same_line(first, second) and same_line(second, first)
    _stock(manager, first)
    _stock(manager, second)
    assert manager.refresh_proposals() == 1
    waiting = _waiting(manager)[0]
    manager.reject_recipe(waiting["id"])
    assert manager.review_rejected == {waiting["review"]["product_id"]: "2026-11-04"}
    assert manager.refresh_proposals() == 0 and not manager.review_recipes
    manager = await _reload(hass, setup_integration)
    assert manager.refresh_proposals() == 0 and not manager.review_recipes
    # the same dish of another brand, and own brands
    assert not same_line(
        first, _product(manager, "Bistro Baguette Salami", "Bergland", store="Lidl")
    )
    milbona = _product(manager, "Fruchtjoghurt Kirsche", "Milbona", "150 g", "Lidl")
    assert not same_line(milbona, {**milbona, "retailer": "rewe"})


async def test_rejected_but_saved_on_purpose(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A rejected article can still be saved by hand; its recipe deleted later is not
    proposed again."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    _stock(manager, product)
    manager.refresh_proposals()
    manager.reject_recipe(_waiting(manager)[0]["id"])
    recipe, created = save_as_recipe(manager, product["id"])
    assert created and not manager.review_rejected
    manager.delete_recipe(recipe["id"])
    assert product["id"] in manager.review_rejected
    assert manager.refresh_proposals() == 0


async def test_decided_articles_do_not_come_back(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An article the user decided on stays away: renamed in the review and released, its
    ingredient changed in the book, a second one added and the recipe deleted later."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    _stock(manager, product)

    def again() -> int:
        return manager.refresh_proposals()

    # another dish made of the proposal
    assert again() == 1
    rid = _waiting(manager)[0]["id"]
    changes = {"name": "Salami-Baguette", "ingredients": ["1 Baguette", "80 g Salami"]}
    manager.update_recipe(rid, changes)
    assert again() == 0 and rid in manager.review_recipes
    manager.release_recipe(rid)
    assert product["id"] in manager.review_rejected and again() == 0
    manager.delete_recipe(rid)
    assert again() == 0
    # the same in the book
    recipe = product_to_recipe(manager, product["id"])
    assert not manager.review_rejected and again() == 0
    manager.update_recipe(recipe["id"], {**changes, "name": "Noch ein Baguette"})
    assert product["id"] in manager.review_rejected and again() == 0
    # with a tomato it is no article recipe any more
    manager.delete_recipe(recipe["id"])
    recipe = product_to_recipe(manager, product["id"])
    both = [recipe["ingredients"][0], "1 Tomate"]
    manager.update_recipe(recipe["id"], {"ingredients": both})
    assert not manager.review_rejected and again() == 0
    manager.delete_recipe(recipe["id"])
    assert product["id"] in manager.review_rejected and again() == 0
    # an ingredient of a dish is no decision about anything
    butter = _product(manager, "Butter", "Bergland", category="Milchprodukte & Eier")
    line = {"name": "Butter", "amount": 50, "unit": "g", "product_id": butter["id"]}
    dish = manager.add_recipe({"name": "Buttertraum", "ingredients": [line, "1 Ei"]})
    manager.delete_recipe(dish["id"])
    assert butter["id"] not in manager.review_rejected


async def test_proposal_limit(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """At most 12 wait, the ones that came last first; a decision makes room."""
    manager = setup_integration.runtime_data
    for number in range(MAX_PROPOSALS + 3):
        product = _product(manager, f"Pizza Sorte{chr(97 + number)}", "Bergland", "320 g")
        day = date(2026, 10, 1) + timedelta(days=number)
        record_pick(manager, f"pizza {number}", product["id"], PICK_BOUGHT, day)
    assert manager.refresh_proposals() == MAX_PROPOSALS
    names = [recipe["name"] for recipe in _waiting(manager)]
    assert "Bergland Pizza Sorteo" in names and "Bergland Pizza Sortea" not in names
    assert manager.review_export()["items"][0]["name"] == "Bergland Pizza Sorteo"
    assert manager.refresh_proposals() == 0
    manager.reject_recipe(_waiting(manager)[0]["id"])
    assert manager.refresh_proposals() == 1
    # imports and services do not take their room
    manager.add_recipe({"name": "Neues", "ingredients": ["1 Ei"]}, review=True)
    assert len(manager.review_recipes) == MAX_PROPOSALS + 1


async def test_rejected_list_is_capped(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The oldest rejections go first."""
    manager = setup_integration.runtime_data
    manager.review_rejected = {f"rewe:{n}": "2026-01-01" for n in range(MAX_REJECTED)}
    waiting = manager.add_recipe({"name": "Neues", "source_url": URL}, review=True)
    manager.reject_recipe(waiting["id"])
    assert len(manager.review_rejected) == MAX_REJECTED and "rewe:0" not in manager.review_rejected
    assert manager.review_rejected[URL] == "2026-11-04"


async def test_proposals_run_by_themselves(
    hass: HomeAssistant, setup_integration: MockConfigEntry, freezer
) -> None:
    """Soon after the stock changed (once for several changes), after a restart and daily."""
    manager = setup_integration.runtime_data
    _stock(manager, _product(manager))
    _stock(manager, _product(manager, "Lasagne Bolognese", "Bergland", "400 g"))
    await hass.async_block_till_done()
    assert not manager.review_recipes  # not at once
    freezer.tick(REVIEW_DELAY + 1)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(manager.review_recipes) == 2
    manager.review_recipes.clear()
    manager = await _reload(hass, setup_integration)
    assert len(manager.review_recipes) == 2
    manager.review_recipes.clear()
    freezer.move_to("2026-11-05T00:01:05+01:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(manager.review_recipes) == 2


async def test_products_setting(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Switched off the proposals go, without being rejected."""
    manager = setup_integration.runtime_data
    _stock(manager, _product(manager))
    assert manager.refresh_proposals() == 1
    own = manager.add_recipe({"name": "Neues", "ingredients": ["1 Ei"]}, review=True)
    assert manager.set_review_settings(products=False) == {"products": False, "imports": True}
    assert list(manager.review_recipes) == [own["id"]] and not manager.review_rejected
    assert manager.refresh_proposals() == 0
    manager = await _reload(hass, setup_integration)
    assert not manager.review_products and list(manager.review_recipes) == [own["id"]]
    manager.set_review_settings(products=True)
    assert len(manager.review_recipes) == 2


async def test_products_of_waiting_recipes_are_kept(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """prune_products() leaves the article of a waiting recipe; a deleted one takes its
    proposal along."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    item = _stock(manager, product)
    manager.refresh_proposals()
    inventory.remove(manager, item["id"])
    product["manual"], product["last_seen"] = False, "2025-01-01"
    assert product["id"] in protected_ids(manager)
    prune_products(manager)
    assert product["id"] in manager.products.products
    del manager.products.products[product["id"]]
    _product(manager, "Butter")
    manager.refresh_proposals()
    assert not manager.review_recipes


# ----------------------------------------------------------------------
# Release, reject, change
# ----------------------------------------------------------------------


async def test_release_with_changes(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Into the book with the same id, the changes applied; tapping twice does no harm."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    _stock(manager, product)
    manager.refresh_proposals()
    waiting = _waiting(manager)[0]
    released = manager.release_recipe(
        waiting["id"], {"name": "Salami-Baguette", "servings": 2, "kind": "snack"}
    )
    assert released["id"] == waiting["id"] and manager.recipes[waiting["id"]] is released
    assert "review" not in released and not manager.review_recipes
    assert (released["name"], released["servings"], released["kind"]) == (
        "Salami-Baguette",
        2,
        "snack",
    )
    assert (released["tags"], released["kind_source"]) == (["Snack"], "user")
    assert released["ingredients"][0]["product_id"] == product["id"]
    assert manager.release_recipe(waiting["id"]) is released
    assert manager.refresh_proposals() == 0
    with pytest.raises(ServiceValidationError) as err:
        manager.release_recipe("nope")
    assert err.value.translation_key == "recipe_not_found"


async def test_release_taken_name(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """A name of the book is refused: it stays waiting and its card says why."""
    manager = setup_integration.runtime_data
    waiting = manager.add_recipe({"name": "Neues", "ingredients": ["1 Ei"]}, review=True)
    manager.add_recipe({"name": "neues", "ingredients": ["2 Eier"]})
    assert "gibt es schon" in manager.review_export()["items"][0]["hints"][0]
    with pytest.raises(ServiceValidationError) as err:
        manager.release_recipe(waiting["id"])
    assert err.value.translation_key == "recipe_exists"
    assert waiting["id"] in manager.review_recipes
    assert manager.release_recipe(waiting["id"], {"name": "Neues (2)"})["name"] == "Neues (2)"


async def test_waiting_recipes_are_invisible(
    hass: HomeAssistant, setup_integration: MockConfigEntry, hass_ws_client
) -> None:
    """In no list, search, suggestion, plan, export or voice answer until released."""
    manager = setup_integration.runtime_data
    waiting = manager.add_recipe(
        {"name": "Mondscheinpfanne", "ingredients": ["500 g Mondkäse"], "tags": ["Mond"]},
        review=True,
    )
    rid = waiting["id"]
    assert rid not in manager.recipes and manager.recipe(rid) is None
    assert manager.get_recipe_by_name("Mondscheinpfanne") is None
    assert manager.find_recipe("Mondscheinpfanne") is None
    assert rid not in {r["id"] for r in manager.search_recipes("Mond")}
    assert "Mondscheinpfanne" not in json.dumps(manager.suggest(count=200), default=str)
    assert "Mondscheinpfanne" not in {r["name"] for r in manager.export_recipes()}
    with pytest.raises(ServiceValidationError):  # only by its id
        await _call(hass, "get_recipe", recipe="Mondscheinpfanne")
    await _call(hass, "plan_meal", date="heute", recipe=rid)
    assert not any(e.get("recipe_id") for day in manager.plan.values() for e in day.values())
    manager.plan.clear()
    data = manager.export()
    assert rid not in {r["id"] for r in data["recipes"]}
    assert "Mondscheinpfanne" not in json.dumps({**data, "review": None}, default=str)
    assert [i["id"] for i in data["review"]["items"]] == [rid]
    response = await intent.async_handle(
        hass, "test", "essensplaner_get_recipe", {"recipe": {"value": "Mondscheinpfanne"}}
    )
    assert "Mondkäse" not in json.dumps(response.as_dict(), default=str)


async def test_services_with_waiting_recipes(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """add_recipe with review; get, update and delete take the id of a waiting recipe."""
    manager = setup_integration.runtime_data
    direct = await _call(hass, "add_recipe", name="Sofort", ingredients="1 Ei")
    assert "review" not in direct and direct["recipe"]["id"] in manager.recipes
    result = await _call(hass, "add_recipe", name="Erst prüfen", ingredients="1 Ei", review=True)
    rid = result["recipe"]["id"]
    assert result["review"] is True and rid in manager.review_recipes
    assert manager.review_recipes[rid]["review"]["origin"] == "service"
    result = await _call(hass, "get_recipe", recipe=rid)
    assert result["review"] is True and result["recipe"]["ingredient_lines"] == ["1 Ei"]
    result = await _call(hass, "update_recipe", recipe=rid, servings=5, ingredients="3 Eier")
    assert result["review"] is True and result["recipe"]["servings"] == 5
    assert manager.review_recipes[rid]["ingredients"][0]["amount"] == 3
    await _call(hass, "delete_recipe", recipe=rid)
    assert not manager.review_recipes and rid not in manager.recipes
    with pytest.raises(ServiceValidationError):
        await _call(hass, "get_recipe", recipe=rid)


# ----------------------------------------------------------------------
# Imports
# ----------------------------------------------------------------------


async def test_import_waits(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A new link waits, the same link again updates it; one in the book is updated there."""
    manager = setup_integration.runtime_data
    aioclient_mock.get(URL, text=PAGE)
    result = await _call(hass, "import_recipe", url=URL)
    rid = result["recipe"]["id"]
    assert result["created"] and result["review"] is True and rid not in manager.recipes
    card = manager.review_export()["items"][0]
    assert (card["origin"], card["reason"]) == ("import", "importiert von example.com")
    assert card["source_url"] == URL and card["servings"] == 4 and card["hints"] == []
    result = await _call(hass, "import_recipe", url=URL, favorite=True)
    assert not result["created"] and result["recipe"]["id"] == rid and result["review"] is True
    manager.release_recipe(rid)
    result = await _call(hass, "import_recipe", url=URL)
    assert not result["created"] and "review" not in result and result["recipe"]["id"] == rid
    assert rid in manager.recipes and not manager.review_recipes


async def test_import_does_not_wait(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The field review and the setting decide; a rejected link says so the next time."""
    manager = setup_integration.runtime_data
    aioclient_mock.get(URL, text=PAGE)
    result = await _call(hass, "import_recipe", url=URL, review=False)
    assert "review" not in result and result["recipe"]["id"] in manager.recipes
    manager.delete_recipe(result["recipe"]["id"])
    manager.set_review_settings(imports=False)
    result = await _call(hass, "import_recipe", url=URL)
    assert "review" not in result
    manager.delete_recipe(result["recipe"]["id"])
    result = await _call(hass, "import_recipe", url=URL, review=True)
    assert result["review"] is True
    manager.reject_recipe(result["recipe"]["id"])
    manager.set_review_settings(imports=True)
    response = await intent.async_handle(
        hass, "test", "essensplaner_import_recipe", {"url": {"value": URL}}
    )
    assert "Neue Rezepte prüfen" in response.speech["plain"]["speech"]
    assert "schon einmal abgelehnt" in manager.review_export()["items"][0]["hints"][0]


async def test_waiting_recipes_do_not_pile_up(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An automation with a daily idea: the newest one waits. A link that waits already and
    is imported past the review goes into the book – no copy stays behind."""
    manager = setup_integration.runtime_data
    first = await _call(
        hass, "add_recipe", name="Tagesidee", ingredients="1 Ei", steps="Braten.", review=True
    )
    second = await _call(
        hass, "add_recipe", name="tagesidee", ingredients="500 g Nudeln", review=True
    )
    assert second["review"] is True and len(manager.review_recipes) == 1
    waiting = _waiting(manager)[0]
    assert waiting["id"] == first["recipe"]["id"] == second["recipe"]["id"]
    # nothing of yesterday's idea is left in it
    assert [i["name"] for i in waiting["ingredients"]] == ["Nudeln"] and not waiting["steps"]
    assert waiting["review"]["origin"] == "service"

    data = {"name": "Gratin", "ingredients": ["1 kg Kartoffeln"], "source_url": URL}
    link, created = manager.upsert_imported_recipe(data)
    assert created and len(manager.review_recipes) == 2
    # another page with a recipe of this name is another recipe
    other = {**data, "source_url": f"{URL}-2", "ingredients": ["1 Zucchini"]}
    another, created = manager.upsert_imported_recipe(other)
    assert created and another["name"] == "Gratin (Import)" and len(manager.review_recipes) == 3
    recipe, created = manager.upsert_imported_recipe({**data, "servings": 6}, review=False)
    assert created and recipe["id"] == link["id"] and recipe["servings"] == 6
    assert "review" not in recipe and recipe["id"] in manager.recipes
    assert recipe["id"] not in manager.review_recipes
    # the same when the setting was switched off
    manager.set_review_settings(imports=False)
    recipe, _ = manager.upsert_imported_recipe(other)
    assert recipe["id"] == another["id"] and recipe["name"] == "Gratin (Import)"
    assert recipe["id"] in manager.recipes and len(manager.review_recipes) == 1


async def test_import_hints(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """What the page did not say is a hint, until the user edited the recipe."""
    manager = setup_integration.runtime_data
    recipe, _ = manager.upsert_imported_recipe({"name": "Leer", "source_url": URL})
    assert len(recipe["review"]["hints"]) == 3
    changes = {"ingredients": ["1 Ei"], "servings": 1, "tags": "Dessert"}
    edited = manager.update_recipe(recipe["id"], changes)
    assert edited["review"]["hints"] == [] and recipe["id"] in manager.review_recipes
    # the tags of a recipe that is no article stay, whatever it is
    released = manager.release_recipe(recipe["id"], {"kind": "breakfast"})
    assert (released["kind"], released["tags"]) == ("breakfast", ["Dessert"])


# ----------------------------------------------------------------------
# The link of an ingredient survives an edit
# ----------------------------------------------------------------------


async def test_edit_keeps_the_link(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """The editor sends text: the same (folded) name keeps the article, another drops it."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe = product_to_recipe(manager, product["id"])
    line = recipe["ingredients"][0]
    shown = f"{line['amount']} {line['unit']} {line['name']} ({line['note']})"
    for text in (shown, format_ingredient(line), f"2 Pck. {BAGUETTE.upper()}", [shown]):
        edited = manager.update_recipe(recipe["id"], {"ingredients": text})
        assert edited["ingredients"][0]["product_id"] == product["id"], text
    edited = manager.update_recipe(recipe["id"], {"ingredients": [f"3 Pck. {BAGUETTE}", "1 Ei"]})
    assert [i.get("product_id") for i in edited["ingredients"]] == [product["id"], None]
    assert edited["ingredients"][0]["amount"] == 3
    edited = manager.update_recipe(recipe["id"], {"ingredients": ["1 Pck. Baguette", "1 Ei"]})
    assert not any(i.get("product_id") for i in edited["ingredients"])


async def test_a_small_correction_keeps_the_link(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The pack size, a space, a hyphen or the brand in the name: it is the same article –
    another food is not."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe = product_to_recipe(manager, product["id"])
    for name in (
        "Bistro Baguette Salami",
        "Bistro Baguette Salami 250 g",
        "Dr. Oetker Bistro Baguette Salami",
        "Bistro-Baguette Salami",
        "Bistrobaguette Salami",
        BAGUETTE,
    ):
        lines = [f"1 Pck. {name} (250 g)", "1 Ei"]
        edited = manager.update_recipe(recipe["id"], {"ingredients": lines})
        line = edited["ingredients"][0]
        assert (line["name"], line.get("product_id")) == (name, product["id"])
        assert "product_id" not in edited["ingredients"][1]
    for name in ("Bistro Baguette Thunfisch", "Bistro Baguette", "Salami"):
        edited = manager.update_recipe(recipe["id"], {"ingredients": [f"1 Pck. {name} (250 g)"]})
        assert not edited["ingredients"][0].get("product_id"), name
        manager.update_recipe(recipe["id"], {"ingredients": [{**line}]})
    # an article whose brand is only in its name (a leaflet without a field for it)
    leaflet = _product(manager, "Dr. Oetker Bistro Flammkuchen 265g", "", "265 g")
    recipe = product_to_recipe(manager, leaflet["id"])
    changes = {"ingredients": ["1 Pck. Bistro Flammkuchen"]}
    edited = manager.update_recipe(recipe["id"], changes)
    assert edited["ingredients"][0]["product_id"] == leaflet["id"]


def test_keep_links_with_commas() -> None:
    """A name with a comma or brackets is cut by the parser: the old line comes back."""
    old = {
        "name": "Pizza Salami, 2 Stück (tiefgekühlt)",
        "amount": 1,
        "unit": "Pck.",
        "note": "640 g",
        "category": "Tiefkühl",
        "product_id": "rewe:1",
    }
    assert keep_links([format_ingredient(old)], [old]) == [old]
    assert keep_links(["1 Ei"], [{**old, "product_id": None}]) == ["1 Ei"]
    line = {"name": "Pizza", "amount": 1}
    assert keep_links([line], [old]) == [line]  # no text: as it is


# ----------------------------------------------------------------------
# Repair of older recipes
# ----------------------------------------------------------------------


def _old_recipe(
    manager: EssensplanerManager, product: dict[str, Any], **changes: Any
) -> dict[str, Any]:
    """A recipe as 1.10 made it, after an edit in the panel (its link is lost)."""
    title = f"{product['brand']} {product['name']}".strip()
    data = {
        "name": title,
        "servings": 2,
        "ingredients": [{"name": product["name"], "amount": 1, "unit": "Pck.", "note": "250 g"}],
        "steps": [RECIPE_STEP],
        "tags": ["Fertiggericht", "Hauptgericht"],
        "image": product["image"],
        "notes": f"{title} von REWE",
        **changes,
    }
    recipe = manager.add_recipe(data)
    recipe.pop("fixed_v", None)
    return recipe


async def test_repair_link_and_servings(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The user's recipe: link by its picture, one portion instead of two – once, and shown
    until "Passt"."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe = _old_recipe(manager, product)
    untouched = json.dumps(manager.recipes[next(iter(manager.recipes))])
    manager = await _reload(hass, setup_integration)
    fixed = manager.recipes[recipe["id"]]
    assert fixed["ingredients"][0]["product_id"] == product["id"]
    assert fixed["servings"] == 1 and fixed["kind"] == "meal" and fixed["fixed_v"] == 1
    assert fixed["fixed"]["at"] == "2026-11-04" and len(fixed["fixed"]["texts"]) == 2
    assert "REWE" in fixed["fixed"]["texts"][0] and "250 g" in fixed["fixed"]["texts"][1]
    assert manager.recipe_cost(fixed)["per_serving"] == 2.29
    assert json.dumps(manager.recipes[next(iter(manager.recipes))]) == untouched
    export = manager.review_export()
    assert [c["id"] for c in export["fixed"]] == [recipe["id"]] and not export["items"]
    card = export["fixed"][0]
    assert card["texts"] == fixed["fixed"]["texts"] and "origin" not in card
    assert card["price"]["text"] == "2,29 € bei REWE" and card["store"] == "REWE"
    # once: what the user sets now stays
    assert manager.confirm_fixed(recipe["id"]) is fixed and "fixed" not in fixed
    manager.update_recipe(recipe["id"], {"servings": 2})
    manager = await _reload(hass, setup_integration)
    assert manager.recipes[recipe["id"]]["servings"] == 2
    assert "fixed" not in manager.recipes[recipe["id"]]


async def test_repair_link_by_name_and_chain(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Without a picture: the title at the chain of the notes, never another chain."""
    manager = setup_integration.runtime_data
    _product(manager, store="Lidl")
    product = _product(manager)
    recipe = _old_recipe(manager, product, image="")
    lost = _old_recipe(manager, product, name="Weg", image="", notes="Etwas anderes von Netto")
    assert manager.repair_article_recipes() == 1
    assert recipe["ingredients"][0]["product_id"] == product["id"]
    # no article found: nobody knows its pack, so nothing changes
    assert "product_id" not in lost["ingredients"][0]
    assert lost["servings"] == 2 and "fixed" not in lost
    assert manager.repair_article_recipes() == 0


async def test_repair_needs_a_known_pack(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The portions change only when the size of the pack is known – never in what the user
    typed himself; and no text speaks of a pack of "1 Stück"."""
    manager = setup_integration.runtime_data
    typed = [
        manager.add_recipe({"steps": ["Backen."], "servings": 2, **data})
        for data in (
            {"name": "Pizzaabend", "ingredients": ["1 Pizza"], "notes": "Pizza von Lidl"},
            {"name": "Omas Lasagne", "ingredients": ["1 Pck. Lasagne"]},
            {"name": "Lasagne für 2", "ingredients": ["1 Pck. Lasagne"], "steps": [RECIPE_STEP]},
        )
    ]
    sizeless = _product(manager, "Familienpizza Salami", "Wagner", pack=None)
    assert sizeless["pack_unit"] == "Stück"
    linked = _old_recipe(
        manager,
        sizeless,
        ingredients=[{"name": "Familienpizza Salami", "amount": 1, "product_id": sizeless["id"]}],
    )
    for recipe in typed:
        recipe.pop("fixed_v", None)
    before = json.dumps(typed)
    assert manager.repair_article_recipes() == 0
    for recipe in typed:
        recipe.pop("fixed_v", None)
    assert json.dumps(typed) == before
    assert linked["servings"] == 2 and "fixed" not in linked
    _stock(manager, _product(manager, "Steinofenpizza Hawaii", "Wagner", pack=None))
    assert manager.refresh_proposals() == 1
    card = manager.review_export()["items"][0]
    assert "nicht bekannt" in card["hints"][0]
    assert "Stück" not in json.dumps([card["hints"], manager.review_export()["fixed"]])


async def test_repair_after_an_older_version(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A backup of 1.10 imported over the repaired recipe, or an edit with 1.10: repaired
    again – at once, and only the link when the recipe was looked at before."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe = product_to_recipe(manager, product["id"])
    backup = manager.export_recipes([recipe["id"]])[0]
    backup.pop("fixed_v")
    backup["servings"] = 2
    del backup["ingredients"][0]["product_id"]
    result = manager.import_recipes([backup], overwrite=True)
    assert result["updated"] == [recipe["name"]]
    recipe = manager.recipes[recipe["id"]]
    assert recipe["servings"] == 1 and len(recipe["fixed"]["texts"]) == 2
    assert recipe["ingredients"][0]["product_id"] == product["id"]
    assert manager.recipe_cost(recipe)["total"] == 2.29
    # new in the book: the same
    manager.delete_recipe(recipe["id"])
    manager.import_recipes([backup])
    recipe = manager.get_recipe_by_name(recipe["name"])
    assert recipe["servings"] == 1 and recipe["ingredients"][0]["product_id"] == product["id"]
    # edited with 1.10: "fixed_v" is there, the link is gone, the portions are the user's
    manager.confirm_fixed(recipe["id"])
    recipe["servings"] = 2
    del recipe["ingredients"][0]["product_id"]
    manager = await _reload(hass, setup_integration)
    recipe = manager.recipes[recipe["id"]]
    assert recipe["servings"] == 2 and len(recipe["fixed"]["texts"]) == 1
    assert recipe["ingredients"][0]["product_id"] == product["id"]
    # an ingredient changed on purpose stays without an article
    manager.update_recipe(recipe["id"], {"ingredients": ["1 Baguette Salami"]})
    manager = await _reload(hass, setup_integration)
    assert "product_id" not in manager.recipes[recipe["id"]]["ingredients"][0]


async def test_repair_leaves_the_users_choices(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Portions, kind and tags the user chose, a second pack and own recipes stay."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    portions = _old_recipe(manager, product, name="A", servings=3)
    packs = _old_recipe(
        manager,
        product,
        name="B",
        ingredients=[{"name": product["name"], "amount": 2, "unit": "Pck."}],
    )
    yoghurt = _product(manager, "Almighurt Erdbeere", "Ehrmann", "150 g")
    kind = _old_recipe(manager, yoghurt, name="C", kind="breakfast", servings=1)
    rule = _old_recipe(manager, yoghurt, name="D", servings=1)
    own = manager.add_recipe({"name": "Spiegelei", "ingredients": ["1 Ei"], "steps": ["Braten."]})
    manager.repair_article_recipes()
    assert portions["servings"] == 3 and packs["servings"] == 2
    assert portions["ingredients"][0]["product_id"] == product["id"]
    assert (kind["kind"], kind["kind_source"]) == ("breakfast", "user")
    assert kind["tags"] == ["Fertiggericht", "Hauptgericht"]
    assert (rule["kind"], rule["tags"]) == ("snack", ["Snack"])
    assert any("Snack" in text for text in rule["fixed"]["texts"])
    assert "fixed" not in own and "fixed_v" not in own


async def test_repair_waits_for_the_products(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An empty product database repairs nothing yet; an edit answers "Passt" as well."""
    manager = setup_integration.runtime_data
    product = _product(manager)
    recipe = _old_recipe(manager, product)
    manager.products.products.clear()
    assert manager.repair_article_recipes() == 0 and "fixed_v" not in recipe
    product = _product(manager)
    assert manager.repair_article_recipes() == 1
    marked = manager.update_recipe(recipe["id"], {"favorite": True})
    assert marked["fixed"]["texts"]  # a ⭐ is no look at the recipe
    assert "fixed" not in manager.update_recipe(recipe["id"], {"notes": "lecker"})


async def test_export_and_import_keep_the_repair_away(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An article recipe with the household's portions, exported and imported, stays so."""
    manager = setup_integration.runtime_data
    recipe = product_to_recipe(manager, _product(manager)["id"], servings=2)
    exported = manager.export_recipes([recipe["id"]])
    manager.delete_recipe(recipe["id"])
    manager.import_recipes(exported)
    assert manager.repair_article_recipes() == 0
    assert manager.get_recipe_by_name(recipe["name"])["servings"] == 2


# ----------------------------------------------------------------------
# Storage
# ----------------------------------------------------------------------


async def test_storage_round_trip(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Waiting recipes, rejections and settings survive a restart."""
    manager = setup_integration.runtime_data
    _stock(manager, _product(manager))
    manager.refresh_proposals()
    gone = manager.add_recipe({"name": "Weg", "source_url": URL}, review=True)
    manager.reject_recipe(gone["id"])
    manager.set_review_settings(imports=False)
    before = json.loads(json.dumps(manager.review_recipes))
    manager = await _reload(hass, setup_integration)
    assert manager.review_recipes == before and len(before) == 1
    assert manager.review_rejected == {URL: "2026-11-04"}
    assert manager.review_products and not manager.review_imports
    diagnostics = await async_get_config_entry_diagnostics(hass, setup_integration)
    counts = json.dumps(diagnostics, default=str)
    assert (
        '"review_recipes": 1' in counts and "Bistro" not in counts and "example.com" not in counts
    )


async def test_old_and_broken_data(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """Data of 1.10 has none of the keys; broken entries are left out."""
    manager = setup_integration.runtime_data
    manager._load_review_data({})
    assert (manager.review_recipes, manager.review_rejected) == ({}, {})
    assert manager.review_products and manager.review_imports
    manager._load_review_data(
        {
            "review_recipes": {
                "a": {"name": "Nur das", "ingredients": ["1 Ei", None]},
                "b": {"ingredients": []},
                "c": "kaputt",
                next(iter(manager.recipes)): {"name": "Doppelt", "ingredients": []},
            },
            "review_rejected": {"rewe:1": "2026-11-01", "rewe:2": 5},
            "review_imports": False,
        }
    )
    assert list(manager.review_recipes) == ["a"] and not manager.review_imports
    assert manager.review_recipes["a"]["review"] == {
        "origin": "service",
        "created": "2026-11-04",
        "product_id": None,
        "reason": "",
        "hints": [],
    }
    assert manager.review_rejected == {"rewe:1": "2026-11-01"}
    assert manager.export()["review"]["items"][0]["servings"] is None
    manager._load_review_data({"review_recipes": [], "review_rejected": None})
    assert manager.review_recipes == {}


# ----------------------------------------------------------------------
# Websockets
# ----------------------------------------------------------------------

CARD_KEYS = {
    "id",
    "name",
    "image",
    "kind",
    "servings",
    "tags",
    "total_time",
    "cost",
    "price",
    "product_id",
    "store",
    "ingredient_lines",
    "source_url",
    "created",
}


async def test_websockets_for_every_user(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    hass_ws_client,
    hass_read_only_access_token,
) -> None:
    """review, review_settings, product_to_recipe and product_classify – no admin needed."""
    manager = setup_integration.runtime_data
    client = await hass_ws_client(hass, hass_read_only_access_token)
    pizza = _product(manager, "Ristorante Pizza Salami", pack="320 g", price=2.99)
    lasagne = _product(manager, "Lasagne Bolognese", "Bergland", "400 g")
    for product in (pizza, lasagne):
        _stock(manager, product)
    manager.refresh_proposals()
    msg = await _ws(client, "data")
    review = msg["result"]["review"]
    assert (review["products"], review["imports"], review["fixed"]) == (True, True, [])
    cards = {card["product_id"]: card for card in review["items"]}
    card = cards[pizza["id"]]
    assert set(card) == CARD_KEYS | {"origin", "reason", "hints"}
    assert card["price"]["text"] == "2,99 € bei REWE" and card["price"]["state"] == "price"
    assert set(card["cost"]) == {"total", "per_serving", "rough", "unknown", "on_offer"}
    assert card["cost"]["total"] == 2.99 and card["cost"]["on_offer"] is False

    msg = await _ws(
        client,
        "review",
        ids=[card["id"]],
        action="release",
        changes={"name": "Pizza", "servings": 2, "kind": "meal"},
    )
    assert msg["success"], msg
    assert (msg["result"]["done"], msg["result"]["left"]) == ([card["id"]], 1)
    summary = msg["result"]["recipes"][0]
    assert (summary["name"], summary["servings"]) == ("Pizza", 2)
    rid = cards[lasagne["id"]]["id"]
    msg = await _ws(client, "review", ids=[rid], action="release", changes={"name": "Pizza"})
    assert msg["error"]["code"] == "recipe_exists" and "Pizza" in msg["error"]["message"]
    msg = await _ws(client, "review", ids=[rid, "nope"], action="reject")
    assert msg["result"]["done"] == [rid] and msg["result"]["left"] == 0
    assert msg["result"]["skipped"][0]["id"] == "nope"
    msg = await _ws(client, "review", ids=["nope"], action="release")
    assert msg["error"]["code"] == "recipe_not_found"
    msg = await _ws(client, "review", ids=["nope"], action="tanzen")
    assert not msg["success"]

    msg = await _ws(client, "review_settings", products=False)
    assert msg["result"] == {"products": False, "imports": True}
    msg = await _ws(client, "review_settings", products=True, imports=False)
    assert msg["result"] == {"products": True, "imports": False}

    msg = await _ws(client, "product_to_recipe", product_id=lasagne["id"], servings=2, kind="meal")
    assert msg["success"] and msg["result"]["created"] is True
    recipe_id = msg["result"]["recipe"]["id"]
    msg = await _ws(client, "product_to_recipe", product_id=lasagne["id"])
    assert msg["result"]["created"] is False and msg["result"]["recipe"]["id"] == recipe_id
    item = inventory.add(manager, "Flammkuchen", 280, "g")
    msg = await _ws(client, "product_to_recipe", item_id=item["id"], name="Flammkuchen für uns")
    assert msg["result"]["recipe"]["name"] == "Flammkuchen für uns"
    msg = await _ws(client, "product_to_recipe")
    assert msg["error"]["code"] == "invalid_format"
    msg = await _ws(client, "product_to_recipe", item_id="nope")
    assert msg["error"]["code"] == "inventory_item_not_found"

    msg = await _ws(client, "product_classify", product_id=pizza["id"], eat={"kind": "none"})
    assert msg["result"]["product"]["eat"] == {"kind": "none"}
    assert msg["result"]["product"]["ready"] is None
    msg = await _ws(client, "product_classify", product_id=pizza["id"], eat=None)
    ready = msg["result"]["product"]["ready"]
    assert msg["result"]["product"]["eat"] is None and ready["servings"] == 2  # its recipe's
    msg = await _ws(client, "product_classify", product_id=pizza["id"], eat={"kind": "lunch"})
    assert not msg["success"]


async def test_release_all_at_once(hass: HomeAssistant, setup_integration: MockConfigEntry) -> None:
    """ "Alle freigeben": one with a taken name stays, the others go; "ok" for all."""
    manager = setup_integration.runtime_data
    ids = [
        manager.add_recipe({"name": name, "ingredients": ["1 Ei"]}, review=True)["id"]
        for name in ("Eins", "Zwei", "Drei")
    ]
    manager.add_recipe({"name": "Zwei", "ingredients": ["1 Ei"]})
    result = manager.review_action(ids, "release", {"name": "Alle gleich", "servings": 3})
    assert result["done"] == [ids[0], ids[2]] and result["left"] == 1
    assert [r["name"] for r in result["recipes"]] == ["Eins", "Drei"]
    assert result["skipped"][0]["id"] == ids[1] and "Zwei" in result["skipped"][0]["reason"]
    assert manager.recipes[ids[0]]["servings"] == 3
    product = _product(manager)
    recipe = _old_recipe(manager, product)
    manager.repair_article_recipes()
    assert manager.review_action([ids[1]], "reject")["left"] == 1
    result = manager.review_action([recipe["id"]], "ok", {"servings": 2})
    assert result["left"] == 0 and manager.recipes[recipe["id"]]["servings"] == 2
