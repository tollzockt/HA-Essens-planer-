"""1.11: what the second review of the release found – counted pieces and packs, offers sold
by the piece, prices without a size, receipts of plain ingredients and waiting recipes that
the user has worked on. All stores and addresses are fictional (Musterstadt, 12345)."""

from __future__ import annotations

from datetime import date
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
import pytest

from custom_components.essensplaner import inventory, quantity
from custom_components.essensplaner.ingredients import ingredient_key
from custom_components.essensplaner.offers import normalize_marktguru_short
from custom_components.essensplaner.products import (
    ingest_offer,
    ingest_shop_products,
    product_alternatives,
    product_to_recipe,
    save_manual,
)
from custom_components.essensplaner.ready import ready_of, same_food
from custom_components.essensplaner.season import recipe_season

from .test_products_1_5 import _branches, _call, _shop
from .test_receipts_1_11 import _parse, _save

TODAY = date(2026, 11, 4)  # Wednesday
MONDAY = date(2026, 11, 2)
DINNER = "abendessen"


@pytest.fixture
def manager(setup_integration: Any) -> Any:
    """The manager with the starter recipes and three branches (Lidl is the main one)."""
    found = setup_integration.runtime_data
    _branches(found)
    return found


def _article(
    manager: Any, title: str, price: float, pack: tuple[float, str], brand: str = ""
) -> dict[str, Any]:
    """An article of the REWE online shop."""
    ingest_shop_products(
        manager,
        "rewe",
        [_shop("1", title, price, brand=brand, pack=pack)],
        ingredient_key(title),
        "rewe_online",
    )
    manager._invalidate_prices()
    return manager.products.get("rewe:1")


def _own(manager: Any, name: str, pack: str, brand: str = "Wiesental", **more: Any) -> Any:
    data = {"store": "REWE", "name": name, "brand": brand, "pack": pack, "price": 1.99}
    return save_manual(manager, {**data, "category": "Tiefkühl", **more})


def _dish(manager: Any, *ingredients: Any, servings: int = 1, **more: Any) -> dict[str, Any]:
    """A recipe of (name, amount, unit, product_id)."""
    lines = [
        {"name": i[0], "amount": i[1], "unit": i[2], **({"product_id": i[3]} if i[3:] else {})}
        for i in ingredients
    ]
    name = more.pop("name", f"Testgericht {len(manager.recipes)}")
    return manager.add_recipe({"name": name, "servings": servings, "ingredients": lines, **more})


def _list(manager: Any) -> tuple[float | None, int | None, str]:
    """(price, packs, count and pack) of the only item of a new list."""
    manager.generate_shopping_list(TODAY, 1)
    return _row(manager)


def _row(manager: Any) -> tuple[float | None, int | None, str]:
    (item,) = [i for i in manager.shopping if i["status"] != "completed"]
    return item.get("price"), item.get("packs"), quantity.text(item)


# ----------------------------------------------------------------------
# Pieces and packs
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "count", "pack", "price", "packs"),
    [
        ("Chicken Nuggets", 20, (500, "g"), 3.49, 3),
        ("Köttbullar", 12, (500, "g"), 3.99, 2),
        ("Kroketten", 8, (750, "g"), 1.79, 1),
        ("Croissants", 4, (240, "g"), 1.99, 1),
        ("Brezeln", 4, (400, "g"), 1.99, 1),
        ("Pizza Salami", 2, (350, "g"), 2.49, 2),  # one of these is a pack
    ],
)
async def test_a_piece_is_only_a_pack_when_it_fills_one(
    manager: Any, name: str, count: int, pack: tuple[float, str], price: float, packs: int
) -> None:
    """20 nuggets are 3 packs, also after "Produkt wechseln" and on the next list."""
    _article(manager, name, price, pack)
    manager.plan_meal(TODAY, DINNER, _dish(manager, (name, count, "")), servings=1)
    manager.generate_shopping_list(TODAY, 1)
    manager.shopping_set_product(manager.shopping[0]["uid"], "rewe:1")
    total = round(packs * price, 2)
    assert _row(manager)[:2] == (total, packs)
    assert manager.week_till(MONDAY) == total
    assert _list(manager)[:2] == (total, packs)


@pytest.mark.parametrize(
    ("title", "pack", "packs"),
    [
        ("Maultaschen", (360, "g"), 1),
        ("Grand Dessert", (190, "g"), 4),
        ("Fruchtjoghurt Kirsche", (500, "g"), 2),
        ("Ravioli", (800, "g"), 1),
        ("Bistro Baguette Salami", (250, "g"), 4),
    ],
)
async def test_what_is_paid_is_what_goes_into_the_stock(
    manager: Any, title: str, pack: tuple[float, str], packs: int
) -> None:
    """An article written as a plain number: price, count and stock are the same packs, and
    nothing is bought again."""
    _article(manager, title, 2.0, pack)
    recipe = _dish(manager, (title, 1, "", "rewe:1"))
    manager.plan_meal(TODAY, DINNER, recipe, servings=4)
    price, count, text = _list(manager)
    assert (price, count) == (packs * 2.0, packs)
    assert text.startswith(f"{packs} ×") or packs == 1
    manager.shopping_update(manager.shopping[0]["uid"], status="completed")
    manager.shopping_clear("completed")
    assert sum(i["amount"] for i in manager.inventory if i["unit"] == "g") == packs * pack[0]
    assert manager.generate_shopping_list(TODAY, 1)["items"] == []


@pytest.mark.parametrize(
    ("name", "amount", "unit", "pack", "price"),
    [
        ("Milch", 2000, "ml", (1000, "ml"), 0.89),
        ("Naturreis", 900, "g", (400, "g"), 1.79),
        ("Steinofenpizza Salami", 2, "Pck.", (350, "g"), 1.79),
    ],
)
async def test_the_count_of_a_product_is_its_price(
    manager: Any, name: str, amount: float, unit: str, pack: tuple[float, str], price: float
) -> None:
    """− / + on a row that needs several packs: 3 of them cost three times one."""
    _article(manager, name, price, pack)
    manager.main_branch = next(b["id"] for b in manager.branches if b["retailer"] == "rewe")
    manager._branches_changed()
    line = (name, amount, unit) if unit != "Pck." else (name, amount, unit, "rewe:1")
    manager.plan_meal(TODAY, DINNER, _dish(manager, line), servings=1)
    manager.generate_shopping_list(TODAY, 1)
    for count in (4, 3, 1, 2):
        manager.shopping_set_count(manager.shopping[0]["uid"], count)
        assert _row(manager)[0] == pytest.approx(count * price)
        assert _list(manager)[0] == pytest.approx(count * price)
    manager.shopping_update(manager.shopping[0]["uid"], status="completed")
    assert manager.week_till(MONDAY) == pytest.approx(2 * price)


def _leaflet(product: str, price: float, text: str = "", quantity: int = 1) -> dict[str, Any]:
    """An offer of the leaflet service that is sold by the piece ("Stk")."""
    return normalize_marktguru_short(
        {
            "id": 7,
            "description": text,
            "product": {"id": 1, "name": product},
            "retailer": {"id": 1, "name": "REWE", "uniqueName": "rewe"},
            "brand": {"name": "Wiesental", "uniqueName": "wiesental"},
            "unit": {"shortName": "Stk"},
            "price": price,
            "oldPrice": 0.0,
            "referencePrice": price,
            "volume": 1,
            "quantity": quantity,
            "validFrom": "2026-11-01T23:00:00Z",
            "validTo": "2026-11-07T22:59:00Z",
        }
    )


@pytest.mark.parametrize(
    ("name", "amount", "unit", "price", "text", "pieces"),
    [
        ("Olivenöl", 4, "EL", 4.99, "", 1),
        ("Gemüsebrühe", 1, "l", 0.99, "8 Stück", 8),
        ("Gemüsebrühe", 750, "ml", 1.49, "", 1),
        ("Sojasauce", 4, "EL", 1.99, "", 1),
    ],
)
async def test_an_offer_by_the_piece_says_nothing_about_spoons(
    manager: Any, name: str, amount: float, unit: str, price: float, text: str, pieces: int
) -> None:
    """4 spoons of oil cost no 48 bottles: the recipe keeps its price, the list has one."""
    manager.main_branch = next(b["id"] for b in manager.branches if b["retailer"] == "rewe")
    manager._branches_changed()
    recipe = _dish(manager, (name, amount, unit))
    before = manager.recipe_cost(recipe)["total"]
    offer = _leaflet(name, price, text, pieces)
    offer.update(keys=[ingredient_key(name)], kind="food")
    manager.offers.append(offer)
    ingest_offer(manager, offer)
    manager._invalidate_prices()
    assert manager.recipe_cost(recipe)["total"] == before < 1
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    assert _list(manager)[:2] == (price, 1)


# ----------------------------------------------------------------------
# Prices without a size
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "total"),
    [
        (("Lasagne", 1, "Pck."), 3.49),
        (("Flammkuchen", 2, "Pck."), 6.98),
        (("Calzone", 3, "Pck."), 10.47),
        (("Gemüsebrühe", 1, "Pck."), 3.49),
    ],
)
async def test_a_pack_of_a_price_without_a_size(
    manager: Any, line: tuple[str, float, str], total: float
) -> None:
    """A receipt says "LASAGNE 3,49" and no size: "1 Pck. Lasagne" costs 3,49 €, not 13 ct –
    in the recipe, on the list and in the till."""
    manager.set_price(line[0], 3.49, 1, "Stück", "REWE")
    manager.main_branch = next(b["id"] for b in manager.branches if b["retailer"] == "rewe")
    manager._branches_changed()
    recipe = _dish(manager, line)
    assert manager.recipe_cost(recipe)["total"] == total
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    assert _list(manager)[0] == total


@pytest.mark.parametrize(
    ("name", "amount", "same_as"),
    [
        ("Tiefkühlpizzen", 2, ("Tiefkühlpizza", 2)),
        ("Pizzen", 3, ("Pizza", 3)),
        ("Frosta Paella", 1, ("Lasagne", 1)),
        ("Fertiggericht", 1, ("Lasagne", 1)),
    ],
)
async def test_ready_food_in_the_plural_is_not_almost_free(
    manager: Any, name: str, amount: float, same_as: tuple[str, float]
) -> None:
    one = manager.recipe_cost(_dish(manager, (name, amount, "")))["total"]
    other = manager.recipe_cost(_dish(manager, (same_as[0], same_as[1], "")))["total"]
    assert one >= amount * 1.5 and one == pytest.approx(other, rel=0.6)


async def test_the_week_says_what_has_no_price(manager: Any) -> None:
    """The till of the week cannot know it: it says how many things come on top."""
    manager.plan_meal(
        TODAY, DINNER, _dish(manager, ("Bistro Baguette Salami", 2, "Pck.")), servings=1
    )
    week = manager.week_overview(TODAY)
    assert (week["till"], week["no_price"]) == (0.0, 1)
    manager.set_price("Bistro Baguette Salami", 2.29, 250, "g")
    week = manager.week_overview(TODAY)
    assert (week["till"], week["no_price"]) == (4.58, 0)


async def test_small_pieces_stay_small(manager: Any) -> None:
    """8 spring rolls and 4 dumplings of meat are no 8 meals."""
    for name, amount in (("Frühlingsrollen", 8), ("Königsberger Klopse", 4), ("Gyoza", 12)):
        assert manager.recipe_cost(_dish(manager, (name, amount, "")))["total"] < 4


@pytest.mark.parametrize(
    "line",
    [
        ("Paprikagewürz", 1, "EL"),
        ("Gurkengewürz", 1, "TL"),
        ("Selleriesalz", 1, "TL"),
    ],
)
async def test_a_spice_is_no_vegetable(manager: Any, line: tuple[str, float, str]) -> None:
    assert manager.recipe_cost(_dish(manager, line))["total"] < 0.2


@pytest.mark.parametrize("store", [None, "REWE"])
@pytest.mark.parametrize("name", ["Bistro Baguette Salami", "Wiesental Bistro Baguette Salami"])
async def test_a_newer_receipt_beats_an_older_typed_price(
    hass: HomeAssistant, manager: Any, freezer: Any, store: str | None, name: str
) -> None:
    """Typed once in November, paid something else in February: the receipt counts – and it
    stays the newer one when the shop's price follows."""
    product = _article(
        manager, "Wiesental Bistro Baguette Salami", 2.29, (250, "g"), brand="Wiesental"
    )
    recipe = product_to_recipe(manager, product["id"])
    manager.set_price(name, 1.99, 250, "g", store)
    assert manager.recipe_cost(recipe)["total"] == 1.99
    freezer.move_to("2027-02-20 10:00:00+01:00")
    text = "REWE\nLindenweg 3\n12345 Musterstadt\nBISTRO BAGUETTE SALAMI 2,69 B\n"
    proposal = await _call(
        hass, "receipt_parse_text", text=f"{text}SUMME EUR 2,69\n20.02.2027 09:50"
    )
    await _save(hass, proposal)
    assert manager.recipe_cost(recipe)["total"] == 2.69
    freezer.move_to("2027-06-20 10:00:00+01:00")
    _article(manager, "Wiesental Bistro Baguette Salami", 2.89, (250, "g"), brand="Wiesental")
    assert manager.recipe_cost(recipe)["total"] == 2.89
    # typed again: this is the newest one
    manager.set_price(name, 2.49, 250, "g", store)
    assert manager.recipe_cost(recipe)["total"] == 2.49


# ----------------------------------------------------------------------
# Receipts
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "line", "found"),
    [
        ("Eiersandwich", "EIER", False),
        ("Eiersandwich", "REWE EIER", False),
        ("Butterkuchen", "BUTTER", False),
        ("Tomatensuppe", "TOMATEN", False),
        ("Spinatlasagne", "SPINAT", False),
        ("Linseneintopf", "LINSEN", False),
        ("Eiersandwich", "EIERSANDW.", True),
        ("Tomatensuppe", "TOMATENSUP.", True),
        ("Spinatlasagne", "SPINATLAS.", True),
        ("Linseneintopf", "LINSENEINT.", True),
    ],
)
async def test_an_ingredient_on_a_receipt_is_no_ready_dish(
    hass: HomeAssistant, manager: Any, title: str, line: str, found: bool
) -> None:
    """ "TOMATEN 0,89" is no cut off "Tomatensuppe", "TOMATENSUP." is."""
    article = _own(manager, title, "400 g", "Wiesental", category="Fertiggerichte")
    article["regular"] = {"price": 1.99, "source": "leaflet", "seen": "2026-11-01"}
    (item,) = (await _parse(hass, f"{line} 1,99"))["items"]
    assert (item.get("product_id") == article["id"]) is found


async def test_what_a_receipt_makes_no_meal_of(hass: HomeAssistant, manager: Any) -> None:
    """Cat food, powders and bowls are not proposed as recipes; what is one still is."""
    lines = ("WHISKAS TERRINE HUHN", "KITEKAT TERRINE", "FELIX TERRINE", "DREAMIES SNACK")
    lines += ("KNORR FIX LASAGNE", "FIX KARTOFFELGRATIN", "DESSERTSCHALEN", "AMERICAN SANDWICH")
    await _save(hass, await _parse(hass, *(f"{line} 0,79" for line in lines)))
    assert manager.refresh_proposals() == 0
    for name in ("Chicken Wrap Cesar", "Felix Linseneintopf", "Chicken Sandwich"):
        assert ready_of(_own(manager, name, "300 g", "", category="Fertiggerichte")) is not None


@pytest.mark.parametrize(
    ("name", "product", "same"),
    [
        ("Ananasscheiben", "Dole Ananasscheiben in Ananassaft", True),
        ("Mais", "Mais in Dose, ohne Salz", True),
        ("Pfirsiche", "Pfirsiche in leichtem Sirup", True),
        ("Champignons", "Champignons in Salzwasser", True),
        ("Zitrone", "Lachs in Zitronen Saft", False),
        ("Mango", "Mango Saft ohne Salz", False),
    ],
)
def test_a_can_is_the_fruit_it_holds(name: str, product: str, same: bool) -> None:
    assert same_food(name, product) is same


# ----------------------------------------------------------------------
# Articles
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "pack", "servings"),
    [
        ("Grießpudding Zimt", "4 x 175 g", 4),
        ("Bistro Baguette Salami", "2 x 125 g", 2),
        ("Fruchtjoghurt", "4 x 150 g", 4),
        ("Pizza Salami", "3 x 330 g", 3),
    ],
)
async def test_a_typed_multipack_keeps_its_cups(
    manager: Any, name: str, pack: str, servings: int
) -> None:
    product = _own(manager, name, pack)
    assert ready_of(product).servings == servings
    # another pack size: the old count is no longer meant
    changed = save_manual(manager, {"id": product["id"], "name": name, "pack": "150 g"})
    assert ready_of(changed).servings == 1


async def test_the_text_of_a_leaflet_stays(manager: Any) -> None:
    product = _own(manager, "Grießpudding", "4 x 175 g")
    product["description"] = "versch. Sorten"
    save_manual(manager, {"id": product["id"], "name": "Grießpudding", "pack": "2 x 175 g"})
    assert product["description"] == "versch. Sorten"


async def test_the_product_dialog_shows_the_article_of_the_row(manager: Any) -> None:
    """ "Produkt wählen" of a pizza nobody finds by an ingredient: it is preselected."""
    product = _own(manager, "Ristorante Pizza Salame", "320 g", "Dr. Oetker")
    manager.plan_meal(TODAY, DINNER, product_to_recipe(manager, product["id"]), servings=2)
    manager.generate_shopping_list(TODAY, 1)
    found = product_alternatives(manager, uid=manager.shopping[0]["uid"])
    assert found["current"] == product["id"]
    assert [a["id"] for a in found["alternatives"]] == [product["id"]]


async def test_ready_food_has_no_season(manager: Any) -> None:
    """A strawberry yoghurt is as good in November; strawberries are not."""
    product = _own(manager, "Fruchtjoghurt Erdbeere", "500 g")
    season = recipe_season(manager, product_to_recipe(manager, product["id"]), TODAY)
    assert season["out_of_season"] == [] and season["items"] == []
    fresh = recipe_season(manager, _dish(manager, ("Erdbeeren", 500, "g")), TODAY)
    assert fresh["out_of_season"] == ["Erdbeeren"]


# ----------------------------------------------------------------------
# Waiting recipes
# ----------------------------------------------------------------------


async def test_the_name_of_a_waiting_import_means_no_other_recipe(
    hass: HomeAssistant, manager: Any
) -> None:
    """Imported and not released yet: its name never changes, deletes or plans a dish of the
    book that only sounds like it."""
    own = _dish(manager, ("Linsen", 200, "g"), name="Linseneintopf", servings=2)
    name = "Omas Linseneintopf mit Würstchen"
    data = {"name": name, "ingredients": ["1 Dose Linsen"], "source_url": "https://example.com/1"}
    waiting, _ = manager.upsert_imported_recipe(data)
    assert waiting["id"] in manager.review_recipes
    for service, more in (("update_recipe", {"servings": 6}), ("delete_recipe", {})):
        with pytest.raises(ServiceValidationError):
            await _call(hass, service, recipe=name, **more)
    assert manager.recipes[own["id"]]["servings"] == 2
    for query in (name, waiting["id"]):
        await _call(hass, "plan_meal", date="2026-11-12", recipe=query)
        (meal,) = manager.plan["2026-11-12"].values()
        assert (meal["title"], meal.get("recipe_id")) == (name, None)
    # released it is found
    manager.release_recipe(waiting["id"])
    assert manager.find_recipe(name)["id"] == waiting["id"]


async def test_a_proposal_nobody_looked_at_is_in_nobodys_way(manager: Any) -> None:
    """ "Lasagne Bolognese" waits only because it was in the stock: a wish for it still finds
    the one of the book – until the user has worked on the proposal."""
    product = _own(manager, "Lasagne Bolognese", "400 g", "")
    inventory.add(manager, product["name"], 1, "Stück", product_id=product["id"])
    assert manager.refresh_proposals() == 1
    (waiting,) = manager.review_recipes.values()
    found = manager.find_recipe(waiting["name"])
    assert found is not None and found["id"] in manager.recipes
    manager.update_recipe(waiting["id"], {"servings": 3})
    assert manager.find_recipe(waiting["name"]) is None


async def test_what_the_user_changed_stays_waiting(
    hass: HomeAssistant, setup_integration: Any
) -> None:
    """An edited proposal goes only when the user releases or rejects it: not by the switch,
    not when the article is no food any more or is gone, and not by a restart."""
    manager = setup_integration.runtime_data
    pizza = _own(manager, "Pizza Tonno", "350 g")
    ice = _own(manager, "Eis Vanille", "500 ml")
    for product in (pizza, ice):
        inventory.add(manager, product["name"], 1, "Stück", product_id=product["id"])
    assert manager.refresh_proposals() == 2
    rid = next(i for i, r in manager.review_recipes.items() if "Pizza" in r["name"])
    manager.update_recipe(rid, {"name": "Samstagspizza", "servings": 4, "notes": "knusprig"})
    manager.set_review_settings(products=False)
    assert list(manager.review_recipes) == [rid]
    assert await hass.config_entries.async_reload(setup_integration.entry_id)
    await hass.async_block_till_done()
    manager = setup_integration.runtime_data
    manager.set_review_settings(products=True)
    assert {r["name"] for r in manager.review_recipes.values()} == {
        "Samstagspizza",
        "Wiesental Eis Vanille",
    }
    product = manager.products.get(pizza["id"])
    before = product.get("eat")
    product["eat"] = {"kind": "none"}
    manager.article_eat_changed(product, before)
    manager.refresh_proposals()
    kept = manager.review_recipes[rid]
    assert (kept["name"], kept["servings"], kept["notes"]) == ("Samstagspizza", 4, "knusprig")
    del manager.products.products[pizza["id"]]
    manager.refresh_proposals()
    assert rid in manager.review_recipes


async def test_an_action_does_not_replace_an_import(hass: HomeAssistant, manager: Any) -> None:
    """The evening automation has an idea with the name of a page the user imported."""
    link = "https://example.com/kuerbislasagne"
    data = {"name": "Kürbislasagne", "ingredients": ["1 Hokkaido"], "source_url": link}
    waiting, _ = manager.upsert_imported_recipe(data)
    manager.update_recipe(waiting["id"], {"servings": 6, "notes": "mehr Sahne"})
    for amount in (9, 12):  # the second idea takes the place of the first, not of the import
        await _call(
            hass,
            "add_recipe",
            name="Kürbislasagne",
            ingredients=f"{amount} Lasagneplatten",
            review=True,
        )
    assert len(manager.review_recipes) == 2
    kept = manager.review_recipes[waiting["id"]]
    assert (kept["servings"], kept["notes"], kept["source_url"]) == (6, "mehr Sahne", link)


async def test_the_repair_leaves_reworked_recipes(manager: Any) -> None:
    """The portions of a recipe with steps or a note of its own stay; an added tag alone
    says nothing about them."""
    product = _own(manager, "Lasagne Bolognese", "1 kg", "")
    line = (product["name"], 1, "Pck.", product["id"])
    note = f"{product['name']} von REWE"
    made = product_to_recipe(manager, product["id"])
    steps = list(made["steps"])
    manager.delete_recipe(made["id"])
    noted = _dish(manager, line, name="Freitag", servings=2, steps=steps, notes="reicht für uns")
    cooked = _dish(manager, line, name="Typed", servings=2, steps=["Mit Salat."], notes=note)
    tagged = _dish(manager, line, name="Tag", servings=2, steps=steps, notes=note, tags=["Freitag"])
    for recipe in (noted, cooked, tagged):
        recipe.pop("fixed_v", None)
    manager.repair_article_recipes()
    assert (noted["servings"], cooked["servings"], tagged["servings"]) == (2, 2, 3)
