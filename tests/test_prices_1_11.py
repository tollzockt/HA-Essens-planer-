"""1.11: prices of articles – a recipe costs what its article costs, and never nothing.

An ingredient with an article (product_id) costs what this article costs (its offer, its
regular or last known price, or the same branded article at another selected chain), a
ready dish is never priced by an ingredient ("Bistro Baguette Salami" / "Baguette") and the
other way round, a recipe is only free when it needs nothing but the pantry, the preview of
the week says what is not known, and the stock covers exactly the article.

All stores, addresses and postcodes are fictional (Musterstadt, 12345, Lindenweg)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
import pytest

from custom_components.essensplaner import inventory, online_prices, packs, proposals, review
from custom_components.essensplaner.ingredients import ingredient_key
from custom_components.essensplaner.occasions import create_occasion, item_products, occasion_cost
from custom_components.essensplaner.products import (
    choose_for_item,
    ingest_offer,
    ingest_receipt,
    ingest_shop_products,
)
from custom_components.essensplaner.ready import same_food
from custom_components.essensplaner.rewe import SOURCE_REWE

from .test_products_1_5 import _branches, _offer, _shop

TODAY = date(2026, 11, 4)  # Wednesday
DINNER = "abendessen"
USER = "alex"
BISTRO = "rewe:7828265"
BISTRO_NAME = "Dr. Oetker Bistro Baguette Salami 250g"


@pytest.fixture
def manager(setup_integration) -> Any:
    """The manager with the starter recipes and three branches (Lidl is the main one)."""
    found = setup_integration.runtime_data
    _branches(found)
    return found


def _bistro(manager: Any, price: float = 2.29, **values: Any) -> dict[str, Any]:
    """The article of the report: a filled baguette of the REWE online shop."""
    ingest_shop_products(
        manager,
        "rewe",
        [_shop("7828265", BISTRO_NAME, price, brand="Dr. Oetker", **values)],
        "baguette",
        "rewe_online",
    )
    return manager.products.get(BISTRO)


def _shop_article(
    manager: Any, brand: str, name: str, price: float, pack: tuple[float, str] = (250, "g")
) -> dict[str, Any]:
    """An article of the REWE online shop, found under its own name."""
    found = _shop("1", name, price, brand=brand, pack=pack)
    ingest_shop_products(manager, "rewe", [found], ingredient_key(name), "rewe_online")
    return manager.products.get("rewe:1")


def _bread_offer(manager: Any, price: float = 0.49) -> dict[str, Any]:
    """The offer that priced it until 1.10: a plain baguette."""
    offer = _offer(
        "mg_bread",
        "Rustikales Baguette",
        price,
        brand="Meine Backwelt",
        retailer="aldi-sued",
        pack=(250, "g"),
        keys=("baguette",),
    )
    manager.offers.append(offer)
    manager._invalidate_prices()
    return offer


def _recipe(manager: Any, name: str, *ingredients: Any, servings: int = 1) -> dict[str, Any]:
    return manager.add_recipe(
        {
            "name": name,
            "servings": servings,
            "ingredients": [
                {"name": i[0], "amount": i[1], "unit": i[2], **(i[3] if len(i) > 3 else {})}
                for i in ingredients
            ],
        }
    )


def _linked(manager: Any, name: str, product: dict[str, Any], amount: Any = 1) -> dict[str, Any]:
    """A recipe that is this article ("Als Rezept speichern")."""
    title = name if name else product["name"]
    return _recipe(manager, title, (title, amount, "Pck.", {"product_id": product["id"]}))


# ----------------------------------------------------------------------
# The reports
# ----------------------------------------------------------------------


async def test_a_recipe_costs_what_its_article_costs(manager: Any) -> None:
    """Cause 1: 2,29 € of the REWE article, not the 0,49 € of a plain baguette."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    _bread_offer(manager)
    cost = manager.recipe_cost(recipe)
    assert cost["total"] == cost["per_serving"] == cost["regular_total"] == 2.29
    assert (cost["on_offer"], cost["unknown"], cost["rough"]) == ([], [], False)
    (item,) = cost["items"]
    assert (item["cost"], item["source"]) == (2.29, "rewe_online")
    assert item["product"] == {
        "id": BISTRO,
        "title": BISTRO_NAME,
        "store": "REWE",
        "retailer": "rewe",
        "price": 2.29,
        "state": "price",
        "seen": "2026-11-04",
    }


async def test_a_recipe_is_never_free(manager: Any) -> None:
    """Cause 2: an article with only an offer of next week costs that price; an ingredient
    nobody knows a price of is estimated; only the pantry is free."""
    dessert = ingest_offer(
        manager,
        _offer(
            "mg_next",
            "Grand Dessert",
            0.88,
            brand="Ehrmann",
            retailer="rewe",
            pack=(190, "g"),
            keys=("grand dessert",),
            valid_from="2026-11-09",
            valid_to="2026-11-14",
        ),
    )
    cost = manager.recipe_cost(_linked(manager, "Ehrmann Grand Dessert", dessert))
    assert (cost["total"], cost["unknown"], cost["rough"]) == (0.88, [], False)
    product = cost["items"][0]["product"]
    assert (product["state"], product["seen"]) == ("coming", "2026-11-09")
    # nobody knows a price: estimated, and it says so
    odd = _recipe(manager, "Wunderding", ("Xylofantus", 1, "Pck."))
    cost = manager.recipe_cost(odd)
    assert cost["total"] > 0 and cost["per_serving"] > 0
    assert (cost["unknown"], cost["rough"]) == (["Xylofantus"], True)
    assert cost["items"][0]["source"] == "rough" and "product" not in cost["items"][0]
    data = manager.export()
    assert data["recipe_costs"][odd["id"]] == cost["per_serving"]
    assert odd["id"] in data["recipe_rough"] and len(data["recipe_rough"]) < 20
    # without an amount: one pack, but only when nothing else costs anything
    bare = _recipe(manager, "Nur so", ("Mozzarella", None, ""), ("Salz", None, ""))
    alone = manager.recipe_cost(bare)
    assert alone["total"] > 0.5 and [i["name"] for i in alone["items"]] == ["Mozzarella"]
    more = _recipe(manager, "Mit mehr", ("Mozzarella", None, ""), ("Butter", 250, "g"))
    assert [i["name"] for i in manager.recipe_cost(more)["items"]] == ["Butter"]
    # nothing but salt and water is free
    water = _recipe(manager, "Salzwasser", ("Wasser", 1, "l"), ("Salz", 5, "g"))
    cost = manager.recipe_cost(water)
    assert (cost["total"], cost["items"], cost["rough"]) == (0, [], False)
    assert all(manager.recipe_cost(r)["total"] > 0 for r in manager.recipes.values() if r != water)


async def test_the_preview_says_what_is_not_known(hass: HomeAssistant, manager: Any) -> None:
    """Cause 4: "kostet nichts extra" only when everything is at home; what has no price is
    named, and the till is the shopping list's."""
    odd = _recipe(manager, "Wunderding", ("Xylofantus", 2, "Pck."), ("Yppsilon", 1, "Pck."))
    home = _recipe(manager, "Hausmannskost", ("Kartoffeln", 500, "g"), ("Salz", 5, "g"))
    inventory.add(manager, "Kartoffeln", amount=1000, unit="g", location="Keller")
    view = await proposals.async_propose(hass, manager, USER, days=2, options={"double_meals": 0})
    slots = [(row["date"], row["meal"]) for row in view["rows"] if row["state"] == "new"]
    for slot, recipe in zip(slots, (odd, home), strict=True):
        view = await proposals.async_change(
            hass, manager, USER, view["id"], "set", [slot], recipe_id=recipe["id"]
        )
    rows = {row["title"]: row for row in view["rows"]}
    assert (rows["Wunderding"]["extra"], rows["Wunderding"]["home"]) == (0, False)
    assert rows["Wunderding"]["no_price"] == ["Xylofantus", "Yppsilon"]
    assert (rows["Hausmannskost"]["extra"], rows["Hausmannskost"]["home"]) == (0, True)
    assert rows["Hausmannskost"]["no_price"] == []
    assert view["no_price"] == 2 and view["till"] == 0
    proposals.apply(manager, USER, view["id"])
    assert manager.generate_shopping_list(TODAY, 2)["total_price"] == view["till"]


async def test_a_ready_dish_is_no_ingredient(manager: Any) -> None:
    """Cause 5: products and offers with a wrong ingredient key never price an ingredient –
    and an ingredient never a ready dish."""
    baguette = _recipe(manager, "Brot dazu", ("Baguette", 1, ""))
    before = manager.recipe_cost(baguette)["total"]
    snack = _offer(
        "mg_bistro",
        "Bistro Baguette Salami",
        0.39,
        brand="Dr. Oetker",
        keys=("baguette", "salami"),
    )
    rice = _offer("mg_rice", "Milch Reis Zimt", 0.09, brand="Müller", keys=("milch",))
    manager.offers += [snack, rice]
    manager._invalidate_prices()
    ingest_offer(manager, snack)
    ingest_offer(manager, rice)
    assert manager.recipe_cost(baguette)["total"] == before
    for name in ("Baguette", "Salami", "Milch"):
        assert manager.offers_for(name, TODAY) == [], name
        item = {"name": name, "key": name.casefold(), "amounts": {}, "source": "todo"}
        manager.assign_stores([item], TODAY)
        assert item["offer"] is None and (item.get("product") or {}).get("name") != name, item
    # the other way round
    _bread_offer(manager)
    pizza = _offer("mg_salami", "Salami", 0.79, keys=("salami",), pack=(80, "g"))
    manager.offers.append(pizza)
    manager._invalidate_prices()
    assert manager.offers_for("Bistro Baguette Salami", TODAY) == [snack]
    assert manager.offers_for("Pizza Salami", TODAY) == []
    assert manager.offers_for("Salami", TODAY) == [pizza]


# ----------------------------------------------------------------------
# The price of an article
# ----------------------------------------------------------------------


def _state(manager: Any, recipe: dict[str, Any], day: date = TODAY) -> tuple[Any, ...]:
    """(total, state, store) of a recipe that is one article."""
    cost = manager.recipe_cost(recipe, None, day)
    product = cost["items"][0]["product"]
    return cost["total"], product["state"], product["store"]


async def test_offer_regular_and_last_price(manager: Any, freezer) -> None:
    """The offer counts on its days only, then the regular price; an old price is the last
    known one – and says so."""
    product = _bistro(manager)
    recipe = _linked(manager, BISTRO_NAME, product)
    offer = _offer(
        "rw_1",
        "Bistro Baguette Salami",
        1.69,
        brand="Dr. Oetker",
        retailer="rewe",
        keys=("bistro baguette salami",),
        valid_from="2026-11-09",
        valid_to="2026-11-14",
    )
    assert ingest_offer(manager, offer)["id"] == BISTRO  # an offer updates the article
    assert _state(manager, recipe) == (2.29, "price", "REWE")
    monday = date(2026, 11, 9)
    assert _state(manager, recipe, monday) == (1.69, "offer", "REWE")
    cost = manager.recipe_cost(recipe, None, monday)
    assert (cost["regular_total"], cost["savings"]) == (2.29, 0.6)
    assert [o["ingredient"] for o in cost["on_offer"]] == [recipe["ingredients"][0]["name"]]
    assert _state(manager, recipe, date(2026, 11, 20)) == (2.29, "price", "REWE")
    # months later nobody looked again: still that price, as the last known one
    freezer.move_to("2027-06-02T10:00:00+02:00")
    later = date(2027, 6, 2)
    assert _state(manager, recipe, later) == (2.29, "last", "REWE")
    product = manager.recipe_cost(recipe, None, later)["items"][0]["product"]
    assert product["seen"] == "2026-11-04"


async def test_an_ended_offer_is_the_last_price(manager: Any, freezer) -> None:
    offer = _offer("mg_old", "Grand Dessert", 0.88, brand="Ehrmann", pack=(190, "g"), keys=("x",))
    recipe = _linked(manager, "Ehrmann Grand Dessert", ingest_offer(manager, offer))
    assert _state(manager, recipe) == (0.88, "offer", "Lidl")
    freezer.move_to("2026-11-20T10:00:00+01:00")
    manager._invalidate_prices()
    assert _state(manager, recipe, date(2026, 11, 20)) == (0.88, "last", "Lidl")


async def test_the_offer_of_the_shopping_day_counts(hass: HomeAssistant, manager: Any) -> None:
    """Like the offers of an ingredient: with shopping days the one of the day it is bought."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    offer = _offer(
        "rw_1",
        "Bistro Baguette Salami",
        1.69,
        brand="Dr. Oetker",
        retailer="rewe",
        valid_from="2026-11-09",
        valid_to="2026-11-14",
    )
    ingest_offer(manager, offer)
    sunday = date(2026, 11, 15)
    assert _state(manager, recipe, date(2026, 11, 10))[1] == "offer"
    hass.config_entries.async_update_entry(
        manager.entry, options={**manager.entry.options, "shopping_days": ["sat"]}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    manager = manager.entry.runtime_data
    assert manager.shopping_days
    ingest_offer(manager, offer)  # (the catalog of the test is empty after the reload)
    recipe = manager.recipe(recipe["id"])
    assert _state(manager, recipe, date(2026, 11, 10))[1] == "price"  # bought on the 7th
    assert _state(manager, recipe, sunday)[1] == "offer"  # bought on the 14th


async def test_twins_and_brand_offers(manager: Any) -> None:
    """The same branded article at another selected chain when it is cheaper there."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    # another sort of the brand, another pack, a chain's own brand, a chain nobody selected
    for oid, name, price, values in (
        ("a", "Bistro Baguette Thunfisch", 0.99, {}),
        ("b", "Bistro Baguette", 0.99, {"pack": (500, "g")}),
        ("c", "Bistro Baguette Salami", 0.99, {"brand": "Milbona"}),
        ("d", "Bistro Baguette", 0.99, {"retailer": "kaufland"}),
    ):
        ingest_offer(manager, _offer(oid, name, price, **{"brand": "Dr. Oetker", **values}))
    assert _state(manager, recipe) == (2.29, "price", "REWE")
    # "Dr. Oetker Bistro Baguette, versch. Sorten": all of the line are this price
    ingest_offer(manager, _offer("e", "Bistro Baguette", 1.79, brand="Dr. Oetker"))
    assert _state(manager, recipe) == (1.79, "offer", "Lidl")
    cost = manager.recipe_cost(recipe)
    assert (cost["savings"], cost["items"][0]["product"]["id"] != BISTRO) == (0.5, True)
    # its twin at ALDI is cheaper still
    ingest_offer(
        manager,
        _offer("f", "Bistro Baguette Salami", 1.49, brand="Dr. Oetker", retailer="aldi-sued"),
    )
    assert _state(manager, recipe) == (1.49, "offer", "Aldi Süd")
    assert _state(manager, recipe, TODAY + timedelta(days=20)) == (2.29, "price", "REWE")


async def test_upkeep_by_receipt(manager: Any) -> None:
    """A receipt updates the price of the article."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    line = {
        "key": manager.products.get(BISTRO)["keys"][0],
        "name": "Bistro Baguette Salami",
        "text": "DR.OETKER BISTRO BAG",
        "price": 2.49,
        "unit_price": 2.49,
        "quantity": 1,
        "status": "saved",
    }
    linked = ingest_receipt(
        manager, {"id": "r1", "retailer": "rewe", "date": "2026-11-04", "items": [line]}
    )
    assert linked == [BISTRO]
    assert _state(manager, recipe) == (2.49, "price", "REWE")


# ----------------------------------------------------------------------
# Shopping list and occasions
# ----------------------------------------------------------------------


def _bought(manager: Any, recipe: dict[str, Any], day: date = TODAY) -> dict[str, Any]:
    """The only item of the shopping list of a planned recipe."""
    manager.plan_meal(day, DINNER, recipe, servings=1)
    (item,) = manager.purchase(TODAY, 3)["list"]
    return item


async def test_the_list_buys_the_article_where_it_is_sold(manager: Any) -> None:
    """The main store (Lidl) does not sell it: the store that does – never a name match."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    _bread_offer(manager)
    item = _bought(manager, recipe)
    assert (item["price"], item["retailer"]) == (2.29, "rewe")
    assert item["product_id"] == BISTRO and not item.get("offer")


async def test_the_list_shows_the_last_price(manager: Any) -> None:
    """No selected store sells the article: what it cost, no other food."""
    manager.offers.append(_offer("mg_b", "Baguette", 0.45, keys=("baguette",), pack=(250, "g")))
    product = ingest_offer(
        manager,
        _offer("k", "Bistro Baguette Salami", 2.19, brand="Dr. Oetker", retailer="kaufland"),
    )
    item = _bought(manager, _linked(manager, BISTRO_NAME, product))
    assert item["price"] == 2.19


async def test_an_article_of_an_occasion(manager: Any) -> None:
    _bistro(manager)
    _bread_offer(manager)
    occasion = create_occasion(manager, "filmabend", TODAY, guests=2)
    occasion["items"].append(
        {"uid": "x1", "title": BISTRO_NAME, "product_id": BISTRO, "quantity": 2, "course": "main"}
    )
    cost = occasion_cost(manager, occasion)
    assert (cost["total"], cost["items"]["x1"], cost["unknown"]) == (4.58, 4.58, [])


# ----------------------------------------------------------------------
# Stock
# ----------------------------------------------------------------------


async def test_the_stock_covers_exactly_the_article(manager: Any) -> None:
    """One pack of it at home: nothing to buy, and cooking takes it. A ready dish is no
    plain ingredient, and an ingredient no ready dish."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    inventory.add(manager, "Baguette", amount=2, unit="")
    assert _bought(manager, recipe)["price"] == 2.29  # bread at home is no bistro baguette
    row = inventory.add(manager, product_id=BISTRO)
    assert manager.purchase(TODAY, 3)["list"] == []
    assert row["product_id"] == BISTRO
    manager.mark_cooked(None, TODAY, DINNER)
    assert [i["name"] for i in manager.inventory] == ["Baguette"]
    # the other way round
    bread = _recipe(manager, "Brot dazu", ("Baguette", 1, ""))
    manager.inventory.clear()
    inventory.add(manager, "Bistro Baguette Salami", amount=3, unit="")
    item = _bought(manager, bread, TODAY + timedelta(days=1))
    assert item["name"] == "Baguette"


# ----------------------------------------------------------------------
# Preview of the week
# ----------------------------------------------------------------------


async def _preview(
    hass: HomeAssistant, manager: Any, *dishes: dict[str, Any], **options: Any
) -> dict[str, Any]:
    """A preview with these dishes on the first days."""
    view = await proposals.async_propose(
        hass, manager, USER, days=len(dishes), options={"double_meals": 0, **options}
    )
    slots = [(row["date"], row["meal"]) for row in view["rows"] if row["state"] == "new"]
    for slot, recipe in zip(slots, dishes, strict=True):
        view = await proposals.async_change(
            hass, manager, USER, view["id"], "set", [slot], recipe_id=recipe["id"]
        )
    return view


async def test_the_preview_prices_the_article(hass: HomeAssistant, manager: Any) -> None:
    """Two bistro baguettes on two days: two packs, the sum is the shopping list's."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    other = _recipe(manager, "Mit Brot", ("Baguette", 1, ""), ("Schnittlauchdings", None, ""))
    view = await _preview(hass, manager, recipe, other)
    rows = {row["title"]: row for row in view["rows"]}
    assert rows[BISTRO_NAME]["extra"] == 2.29 * manager.default_servings
    assert (rows[BISTRO_NAME]["home"], rows[BISTRO_NAME]["no_price"]) == (False, [])
    assert rows["Mit Brot"]["no_price"] == ["Schnittlauchdings"]
    assert view["no_price"] == 1
    proposals.apply(manager, USER, view["id"])
    assert manager.generate_shopping_list(TODAY, 2)["total_price"] == view["till"]


async def test_an_eaten_dish_with_a_rough_price(manager: Any, freezer) -> None:
    """What had no price on the list has none afterwards: the week does not get dearer."""
    recipe = _recipe(manager, "Mit Dings", ("Reis", 500, "g"), ("Xylofantus", 1, "Pck."))
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    monday = date(2026, 11, 2)
    before = manager.week_till(monday)
    freezer.move_to("2026-11-05T10:00:00+01:00")
    assert before > 0 and manager.week_till(monday) <= before
    cost = manager.entry_cost(TODAY, DINNER, manager.plan[TODAY.isoformat()][DINNER])
    assert cost["total"] > before  # the dish itself says what it probably cost


async def test_a_shared_pack_costs_nothing_extra(hass: HomeAssistant, manager: Any) -> None:
    """ "extra" 0 with nothing at home and no missing price: another dish has the pack."""
    first = _recipe(manager, "Reis A", ("Reis", 100, "g"))
    second = _recipe(manager, "Reis B", ("Reis", 100, "g"))
    view = await _preview(hass, manager, first, second)
    rows = [row for row in view["rows"] if row["state"] == "new"]
    assert [(r["extra"], r["home"], r["no_price"]) for r in rows] == [(0, False, [])] * 2
    assert view["till"] > 0 and view["no_price"] == 0


async def test_a_dish_for_two_days(hass: HomeAssistant, manager: Any) -> None:
    """Cooked for two days it needs twice the food: what is at home for one day only is no
    "alles im Vorrat"; the leftovers cost nothing and miss nothing."""
    soup = _recipe(
        manager, "Linseneintopf", ("Linsen", 500, "g"), ("Xylofantus", 1, "Pck."), servings=2
    )
    dry = _recipe(manager, "Linsensuppe pur", ("Linsen", 500, "g"), servings=2)
    inventory.add(manager, "Linsen", amount=500, unit="g")
    view = await proposals.async_propose(hass, manager, USER, days=5, options={"double_meals": 1})
    rest = next(r for r in view["rows"] if r.get("leftover_of"))
    cook = (rest["leftover_of"]["date"], DINNER)
    others = [(r["date"], DINNER) for r in view["rows"] if r["date"] not in (cook[0], rest["date"])]
    await proposals.async_change(hass, manager, USER, view["id"], "clear", others)
    for recipe, missing in ((dry, []), (soup, ["Xylofantus"])):
        view = await proposals.async_change(
            hass, manager, USER, view["id"], "set", [cook], recipe_id=recipe["id"]
        )
        rows = {row["date"]: row for row in view["rows"]}
        first, second = rows[cook[0]], rows[rest["date"]]
        assert second["leftover_of"] and first["cooks_for"]
        assert first["extra"] == view["till"] > 0  # the second 500 g
        assert (first["home"], first["no_price"]) == (False, missing)
        assert (second["extra"], second["no_price"]) == (0, [])
        assert view["no_price"] == len(missing)
    inventory.add(manager, "Linsen", amount=500, unit="g")
    view = await proposals.async_change(
        hass, manager, USER, view["id"], "set", [cook], recipe_id=dry["id"]
    )
    rows = {row["date"]: row for row in view["rows"]}
    assert rows[cook[0]]["home"] and view["till"] == 0


async def test_a_dish_without_prices_is_not_cheap(hass: HomeAssistant, manager: Any) -> None:
    """The search uses the rough price of what nobody knows: the cheap dish wins."""
    manager.recipes.clear()
    _recipe(manager, "Unbekannt", ("Xylofantus", 9, "Pck."), ("Yppsilon", 9, "Pck."))
    known = _recipe(manager, "Nudeln mit Butter", ("Nudeln", 250, "g"), ("Butter", 50, "g"))
    for recipe in manager.recipes.values():
        recipe["kind"] = "main"
    view = await proposals.async_propose(
        hass, manager, USER, days=1, options={"strategy": "budget", "double_meals": 0}
    )
    assert [r["title"] for r in view["rows"] if r["state"] == "new"] == [known["name"]]


# ----------------------------------------------------------------------
# Upkeep: the online shop is asked for the articles of recipes
# ----------------------------------------------------------------------


class _Shop:
    """The shop's search: answers of a dict, remembers the terms."""

    def __init__(self, answers: dict[str, list[dict[str, Any]]]) -> None:
        self.answers = answers
        self.terms: list[str] = []

    async def search(self, _client: Any, term: str, _store: str) -> list[dict[str, Any]]:
        self.terms.append(term)
        return self.answers.get(term, [])


async def _refresh(hass: HomeAssistant, manager: Any, monkeypatch, shop: _Shop) -> None:
    monkeypatch.setattr("custom_components.essensplaner.rewe.REQUEST_DELAY", 0)
    monkeypatch.setattr("custom_components.essensplaner.rewe.MAX_TERMS", 10)
    monkeypatch.setattr(SOURCE_REWE, "async_search", shop.search)
    now = online_prices.dt_util.utcnow()
    await SOURCE_REWE._async_run(hass, manager, None, "1", now)


async def test_the_shop_is_asked_for_the_articles(
    hass: HomeAssistant, manager: Any, monkeypatch, freezer
) -> None:
    """The articles of recipes are searched by their own name, the oldest price first, in the
    same number of requests – and only this very product gets the price."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    dessert = _shop("55", "Ehrmann Grand Dessert Schoko 190g", 1.19, brand="Ehrmann")
    dessert.update(pack_amount=190, unit_price=round(1.19 / 190, 6))
    ingest_shop_products(manager, "rewe", [dessert], "dessert", "rewe_online")
    manager.products.get("rewe:55")["regular"]["seen"] = "2026-10-20"
    # a recipe that waits for its approval counts, too
    waiting = {
        "id": "w1",
        "name": "D",
        "ingredients": [{"name": "D", "product_id": "rewe:55"}],
        "review": {"origin": "photo", "hints": [], "reason": None, "created": "2026-11-04"},
    }
    monkeypatch.setattr(manager, "review_recipes", {"w1": waiting}, raising=False)

    shop = _Shop({})
    await _refresh(hass, manager, monkeypatch, shop)
    assert shop.terms[0].startswith("Ehrmann Grand Dessert")
    assert not any("Bistro" in term for term in shop.terms)  # its price is from today
    assert len(shop.terms) <= 10

    freezer.move_to("2026-11-12T10:00:00+01:00")
    term = online_prices.article_terms(manager, "rewe", 5, {})
    assert [pid for _term, pid in term] == ["rewe:55", BISTRO]
    # what the shop did not find waits its turn
    term = online_prices.article_terms(manager, "rewe", 1, {"rewe:55": "2026-11-05"})
    assert [pid for _term, pid in term] == [BISTRO]
    similar = _shop("999", "Bistro Baguette Salami", 0.99, brand="Andere")
    exact = _shop("7828265", BISTRO_NAME, 1.99, brand="Dr. Oetker", regular=2.49)
    shop = _Shop({term[0][0]: [similar, exact]})
    await _refresh(hass, manager, monkeypatch, shop)
    today = date(2026, 11, 12)
    product = manager.products.get(BISTRO)
    assert product["regular"]["price"] == 2.49 and product["regular"]["seen"] == "2026-11-12"
    assert _state(manager, recipe, today) == (1.99, "offer", "REWE")
    assert manager.products.get("rewe:999") is None
    assert len(shop.terms) <= 10 and len(shop.terms) == len(set(shop.terms))


async def test_the_shop_finds_an_article_of_a_leaflet(
    hass: HomeAssistant, manager: Any, monkeypatch
) -> None:
    """Known from an offer only: the product of the shop with the same name, brand and pack
    is it – its regular price then, under the old id, too."""
    offer = _offer(
        "k", "Bistro Baguette Salami", 1.49, brand="Dr. Oetker", retailer="rewe", keys=("x",)
    )
    product = ingest_offer(manager, offer)
    recipe = _linked(manager, BISTRO_NAME, product)
    ((term, pid),) = online_prices.article_terms(manager, "rewe", 5, {})
    assert pid == product["id"] != BISTRO
    found = _shop("7828265", BISTRO_NAME, 2.29, brand="Dr. Oetker")
    await _refresh(hass, manager, monkeypatch, _Shop({term: [found]}))
    assert manager.products.resolve(pid) == BISTRO
    assert _state(manager, recipe) == (1.49, "offer", "REWE")
    assert _state(manager, recipe, date(2026, 11, 20)) == (2.29, "price", "REWE")


async def test_a_vanished_article_keeps_its_price(
    hass: HomeAssistant, manager: Any, monkeypatch, freezer
) -> None:
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    freezer.move_to("2026-11-12T10:00:00+01:00")
    similar = _shop("999", "Bistro Baguette Tomate", 0.99, brand="Dr. Oetker")
    term = online_prices.article_terms(manager, "rewe", 5, {})[0][0]
    shop = _Shop({term: [similar]})
    await _refresh(hass, manager, monkeypatch, shop)
    assert _state(manager, recipe, date(2026, 11, 12)) == (2.29, "price", "REWE")
    assert SOURCE_REWE.meta(manager)["articles"] == {BISTRO: "2026-11-12"}


# ----------------------------------------------------------------------
# Ordinary ingredients keep their price
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "estimate"),
    [
        ("Pizza Salami", "Tiefkühlpizza"),
        ("Pizza Tonno", "Tiefkühlpizza"),
        ("Hähnchennuggets", "Chicken Nuggets"),
        ("Kirschtomaten", "Kirschtomaten"),
        ("Vollmilch", "Milch"),
        ("Naturjoghurt", "Joghurt"),
        ("Lasagneplatten", "Lasagneplatten"),
    ],
)
async def test_the_estimates_are_still_found(manager: Any, name: str, estimate: str) -> None:
    entry = manager.best_price(name, TODAY)[1]
    assert entry is not None and entry.name == estimate, entry


@pytest.mark.parametrize("name", ["Bistro Baguette Salami", "Milch Reis", "Stracciatellajoghurt"])
async def test_an_estimate_of_other_food_is_not_used(manager: Any, name: str) -> None:
    assert manager.best_price(name, TODAY) == (None, None)
    cost = manager.recipe_cost(_recipe(manager, name, (name, 1, "Pck.")))
    assert cost["rough"] and cost["total"] >= 0.5


async def test_costs_are_cached(manager: Any, monkeypatch) -> None:
    """recipe_cost() runs for every recipe on every export."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    calls: list[str] = []
    real = type(manager)._ingredient_price
    monkeypatch.setattr(
        type(manager),
        "_ingredient_price",
        lambda self, item, day: calls.append(item["name"]) or real(self, item, day),
    )
    for _ in range(3):
        manager.recipe_cost(recipe)
    assert len(calls) == 1
    _bistro(manager, 2.59)  # a new price of the article
    assert manager.recipe_cost(recipe)["total"] == 2.59 and len(calls) == 2


@pytest.mark.parametrize(
    ("name", "product", "same"),
    [
        ("Vanillepudding", "Dr. Oetker Vanille Pudding Pulver", True),  # "1 Pck." is the powder
        ("Puddingpulver", "Vanillepudding", False),
        ("Sandwichtoast", "Golden Toast Sandwich", True),
        ("Joghurt", "Naturjoghurt mild 3,5% 500g", True),
        ("Joghurt", "Erdbeer Joghurt", False),
        ("Frischkäse", "Frischkäse mit Joghurt", True),
        ("Suppengrün", "Suppengrün Bund", True),
        ("Tomaten", "Tomatensuppe", False),
        ("Hähnchenbrust", "Hähnchen Döner", False),
        ("Tiefkühlpizza", "Dr. Oetker Ristorante Pizza Salami", True),
    ],
)
def test_the_same_food(name: str, product: str, same: bool) -> None:
    assert same_food(name, product) is same


async def test_an_offer_names_the_recipes_it_is_for(manager: Any) -> None:
    """The offers list: a plain baguette is not "for" the bistro baguette."""
    _linked(manager, BISTRO_NAME, _bistro(manager))
    _recipe(manager, "Brot dazu", ("Baguette", 1, ""))
    _bread_offer(manager)
    (offer,) = [o for o in manager.offers_view("all") if o["id"] == "mg_bread"]
    assert "Brot dazu" in manager._recipes_using(offer["keys"])
    assert BISTRO_NAME not in manager._recipes_using(offer["keys"])


def test_an_offer_that_only_tastes_of_an_ingredient_prices_nothing(manager: Any) -> None:
    """Real offers of 1.10: lemon tea priced lemons and toy firecrackers ("Knallerbsen")
    peas. Its brand can tell it, too ("Zitrone" of a lemonade)."""
    lemon = {"keys": ("zitrone",)}
    manager.offers = [
        _offer("tee", "Volvic Tee Zitrone 1,5l", 0.99, pack=(1500, "ml"), **lemon),
        _offer("brause", "Zitrone", 1.49, brand="Musterbrause", pack=(500, "ml"), **lemon),
        _offer("echt", "Bio Zitronen", 0.99, pack=(500, "g"), **lemon),
    ]
    manager._changed("prices")
    assert [offer["id"] for offer in manager.offers_for("Zitrone")] == ["echt"]


# ----------------------------------------------------------------------
# After the review: rough prices of pieces, own prices, offers nobody can buy
# ----------------------------------------------------------------------


def _alone(manager: Any, name: str, amount: float, unit: str = "") -> dict[str, Any]:
    """The cost of a recipe that is only this ingredient."""
    title = f"Nur {amount:g} {unit} {name}"
    return manager.recipe_cost(_recipe(manager, title, (name, amount, unit)))


@pytest.mark.parametrize(
    ("name", "amount", "unit", "least", "most"),
    [
        ("Marshmallows", 30, "", 1.0, 2.5),  # one pack, not 30 (63 €)
        ("Muffinförmchen", 12, "", 0.5, 2.5),
        ("Medjool-Datteln", 20, "", 0.5, 2.5),
        ("Pfefferkörner", 10, "", 0.01, 0.2),
        ("Tropfen Tabasco", 5, "", 0.01, 0.2),
        ("Nori-Blätter", 8, "", 0.5, 2.5),
        ("Nori", 8, "Blatt", 0.01, 1.0),
        ("Dingsda", 3, "Scheibe", 0.01, 1.0),
        ("Xylowurz", 3, "Zehe", 0.01, 0.5),
        ("Pralinen", 24, "", 0.5, 2.5),
        ("Xylofantus", 3, "Pck.", 6.0, 6.6),  # packs stay packs
        ("Pizza Diavolo Speciale", 2, "", 4.0, 7.0),  # so do things that are a portion each
        ("Bistro Baguette Hawaii", 2, "", 3.5, 4.5),
        ("Chicken Nuggets Dingsda", 6, "", 0.5, 2.5),
        ("Frühlingsrollen Dingsda", 8, "", 0.5, 3.0),
    ],
)
async def test_pieces_without_a_weight_are_at_most_one_rough_pack(
    manager: Any, name: str, amount: float, unit: str, least: float, most: float
) -> None:
    manager.default_prices = []  # nobody knows a price of anything
    manager._default_index = None
    manager._invalidate_prices()
    cost = _alone(manager, name, amount, unit)
    assert cost["rough"] and least <= cost["total"] <= most, cost["total"]


async def test_the_search_counts_a_rough_pack_too(hass: HomeAssistant, manager: Any) -> None:
    """30 marshmallows do not make a dish the dearest one of the week."""
    manager.recipes.clear()
    sweet = _recipe(manager, "Mit Marshmallows", ("Marshmallows", 30, ""), ("Nudeln", 250, "g"))
    dear = _recipe(manager, "Mit Lachs", ("Lachsfilet", 600, "g"), ("Nudeln", 250, "g"))
    for recipe in (sweet, dear):
        recipe["kind"] = "main"
    view = await proposals.async_propose(
        hass, manager, USER, days=1, options={"strategy": "budget", "double_meals": 0}
    )
    assert [r["title"] for r in view["rows"] if r["state"] == "new"] == [sweet["name"]]


@pytest.mark.parametrize(
    ("name", "grams"),
    [("Joghurt", 150), ("Naturjoghurt", 150), ("Skyr", 150), ("Lasagne", 400), ("Muffins", 110)],
)
async def test_one_piece_of_ready_food_is_a_portion(manager: Any, name: str, grams: float) -> None:
    """ "1 Joghurt" is a cup, not the 60 g of an unknown piece (0,11 €)."""
    manager.set_price(name, 5.0, 1000, "g")
    assert _alone(manager, name, 1)["total"] == round(5.0 * grams / 1000, 2)
    assert _alone(manager, name, 2)["total"] == round(10.0 * grams / 1000, 2)
    item = {"name": name, "key": name.casefold(), "amounts": {"": 8.0}, "source": "plan"}
    manager.assign_stores([item], TODAY)
    assert item["packs"] == -(-8 * grams // 1000)


async def test_small_pieces_of_ready_food_are_no_portion(manager: Any) -> None:
    manager.set_price("Kroketten", 3.0, 1000, "g")
    assert _alone(manager, "Kroketten", 6)["total"] <= 1.2  # not 6 × 200 g


def _limited(manager: Any, oid: str, price: float, **values: Any) -> None:
    ingest_offer(
        manager,
        _offer(
            oid,
            "Bistro Baguette Salami",
            price,
            **{"brand": "Dr. Oetker", "retailer": "rewe", **values},
        ),
    )


async def _all_say(
    hass: HomeAssistant, manager: Any, recipe: dict[str, Any], price: float, packs: int = 1
) -> dict[str, Any]:
    """Recipe, preview (row and till), plan and list have the same price; the list's item."""
    servings = recipe["servings"] * packs
    assert manager.recipe_cost(recipe, servings)["total"] == round(price * packs, 2)
    manager.plan.clear()
    manager.shopping.clear()
    view = await _preview(hass, manager, recipe)
    row = next(r for r in view["rows"] if r["title"] == recipe["name"])
    people = manager.default_servings
    assert row["extra"] == view["till"] == round(price * people, 2)
    manager.plan.clear()
    manager.plan_meal(TODAY, DINNER, recipe, servings=servings)
    assert manager.plan_costs(TODAY, 1)["total"] == round(price * packs, 2)
    assert manager.week_till(date(2026, 11, 2)) == round(price * packs, 2)
    manager.generate_shopping_list(TODAY, 1)
    (item,) = [i for i in manager.shopping if i["source"] == "plan"]
    assert item["price"] == round(price * packs, 2)
    return item


async def test_an_offer_nobody_can_buy_is_none(hass: HomeAssistant, manager: Any) -> None:
    """A chain nobody goes to, another branch, another postcode: recipe, preview, plan and
    list say the regular price."""
    other = _offer(
        "k", "Bistro Baguette Salami", 1.19, brand="Dr. Oetker", retailer="kaufland", old=2.49
    )
    away = ingest_offer(manager, other)
    assert away["offer"] and away["regular"]["price"] == 2.49
    recipe = _linked(manager, "Von woanders", away)
    assert _state(manager, recipe) == (2.49, "price", "Kaufland")
    await _all_say(hass, manager, recipe, 2.49, 2)
    product = _bistro(manager)
    recipe = _linked(manager, BISTRO_NAME, product)
    _limited(manager, "l1", 0.99, branch_ids=["branch_anders"], zip_codes=None)
    assert manager.products.get(BISTRO)["offer"]["price"] == 0.99
    await _all_say(hass, manager, recipe, 2.29, 2)
    _limited(manager, "l2", 0.89, zip_codes=["99999"])
    assert manager.products.get(BISTRO)["offer"]["price"] == 0.89
    await _all_say(hass, manager, recipe, 2.29, 2)
    occasion = create_occasion(manager, "filmabend", TODAY + timedelta(days=5), guests=2)
    occasion["items"].append(
        {"uid": "x1", "title": BISTRO_NAME, "product_id": BISTRO, "quantity": 2, "course": "main"}
    )
    assert occasion_cost(manager, occasion)["total"] == 4.58


async def test_an_offer_of_another_postcode_moves_to_its_branch(manager: Any) -> None:
    """Only valid at the REWE near work: the list goes there, not to the first REWE."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    work = manager.save_branch({"store": "rewe", "label": "REWE Arbeit", "postcode": "67890"})
    _limited(manager, "l1", 0.99, zip_codes=["67890"])
    item = _bought(manager, recipe)
    assert (item["price"], item["branch_id"]) == (0.99, work["id"])
    assert manager.recipe_cost(recipe)["total"] == 0.99
    manager.remove_branch(work["id"])
    assert manager.recipe_cost(recipe)["total"] == 2.29
    assert _bought(manager, recipe)["price"] == 2.29


@pytest.mark.parametrize(
    ("brand", "line", "article", "covered"),
    [
        ("Rügenwalder", "Schinken Spicker", "Veganer Schinken Spicker", False),
        ("Rügenwalder", "Vegane Salami", "Salami", False),
        ("Rügenwalder", "Veganer Schinken Spicker", "Vegetarischer Schinken Spicker", False),
        ("Dr. Oetker", "Ristorante Pizza Salame", "Ristorante Pizza Salame glutenfrei", False),
        ("Weihenstephan", "Frische Butter", "Frische Butter laktosefrei", False),
        ("Krombacher", "Krombacher Pils", "Krombacher Pils alkoholfrei", False),
        ("Schwartau", "Extra Konfitüre Erdbeere", "Extra Konfitüre Erdbeere zuckerfrei", False),
        ("Coca-Cola", "Cola Classic Dose", "Cola Classic Dose Zero", False),
        ("Andechser", "Natur Jogurt mild", "Bio Natur Jogurt mild", False),
        ("Exquisa", "Creme Frischkäse", "Creme Frischkäse light", False),
        ("Iglo", "Vegane Fischstäbchen Classic", "Vegane Fischstäbchen Classic", True),
        ("Dr. Oetker", "Ristorante Pizza", "Ristorante Pizza Salame", True),
        ("Bio", "Spaghetti Hartweizen", "Spaghetti Hartweizen Nr. 5", False),
    ],
)
async def test_a_brand_line_is_one_sort_of_food(
    manager: Any, brand: str, line: str, article: str, covered: bool
) -> None:
    """A vegan sausage is not on offer with the real one – and "Bio" is no brand."""
    recipe = _linked(manager, "Artikel", _shop_article(manager, brand, article, 2.5))
    ingest_offer(manager, _offer("o", line, 0.5, brand=brand, keys=("x",)))
    assert manager.recipe_cost(recipe)["total"] == (0.5 if covered else 2.5)


async def test_generic_brands_and_own_brands_have_no_line(manager: Any) -> None:
    """ALDI's "Bio" spaghetti are no offer for REWE's own ones without a brand field."""
    own = _shop_article(manager, "", "REWE Bio Spaghetti Hartweizen", 1.29, (500, "g"))
    offer = _offer("o", "Spaghetti Hartweizen", 0.5, brand="Bio", pack=(500, "g"), keys=("x",))
    ingest_offer(manager, offer)
    recipe = _linked(manager, "Nudeln", own)
    assert manager.recipe_cost(recipe)["total"] == 1.29


@pytest.mark.parametrize(
    ("article", "line"),
    [
        (("Dr. Oetker", BISTRO_NAME), ("", "Dr. Oetker Bistro Baguette")),
        (("Dr. Oetker", BISTRO_NAME), ("", "Dr. Oetker Bistro Baguette Salami")),
        (("", BISTRO_NAME), ("Dr. Oetker", "Bistro Baguette")),
        (("", BISTRO_NAME), ("", "Dr. Oetker Bistro Baguette")),
    ],
)
@pytest.mark.parametrize("chain", ["lidl", "rewe"])
async def test_a_brand_in_the_title_is_the_brand(
    manager: Any, article: tuple[str, str], line: tuple[str, str], chain: str
) -> None:
    """EDEKA's leaflets have no brand field: "Dr. Oetker Bistro Baguette, versch. Sorten"."""
    product = _shop_article(manager, *article, 2.29)
    # (somebody has to know that this is a brand)
    other = _shop("2", "Backpulver", 0.55, brand="Dr. Oetker")
    ingest_shop_products(manager, "rewe", [other], "backpulver", "rewe_online")
    offer = _offer(
        "o", line[1], 1.49, brand=line[0], retailer=chain, keys=("x",), description="versch. Sorten"
    )
    ingest_offer(manager, offer)
    recipe = _linked(manager, BISTRO_NAME, product)
    assert _state(manager, recipe)[:2] == (1.49, "offer")


def test_same_line_with_the_brand_in_the_title() -> None:
    """One recipe for one brand line, also when a leaflet has no brand field."""
    full = {"brand": "Dr. Oetker", "name": "Bistro Baguette Salami", "retailer": "rewe"}
    bare = {"brand": "", "name": "Dr. Oetker Bistro Baguette", "retailer": "edeka"}
    other = {"brand": "", "name": "Meine Backwelt Baguette Salami", "retailer": "edeka"}
    vegan = {"brand": "", "name": "Dr. Oetker Veganes Bistro Baguette Salami", "retailer": "edeka"}
    assert review.same_line(full, bare) and review.same_line(bare, full)
    assert not review.same_line(full, other) and not review.same_line(full, vegan)


@pytest.mark.parametrize(
    ("typed", "store", "price", "amount", "unit", "cost"),
    [
        ("Bistro Baguette Salami", None, 1.59, 250, "g", 1.59),
        (BISTRO_NAME, None, 2.79, 250, "g", 2.79),
        ("Dr. Oetker Bistro Baguette Salami", "REWE", 1.79, 1, "Stück", 1.79),
        ("Bistro Baguette Salami", "REWE", 7.16, 1, "kg", 1.79),
        ("Bistro Baguette Salami", None, 3.0, 2, "Pck.", 1.5),
        ("Bistro Baguette Salami", "Aldi Süd", 0.79, 250, "g", 2.29),  # not the article's chain
        ("Baguette", None, 0.79, 250, "g", 2.29),  # another food
    ],
)
async def test_an_own_price_wins(
    hass: HomeAssistant,
    manager: Any,
    typed: str,
    store: str | None,
    price: float,
    amount: float,
    unit: str,
    cost: float,
) -> None:
    """ "Ein eigener Preis hat Vorrang" – in the recipe and on the list."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    manager.recipe_cost(recipe)
    manager.set_price(typed, price, amount, unit, store)
    assert manager.recipe_cost(recipe)["regular_total"] == cost
    await _all_say(hass, manager, recipe, cost, 2)
    manager.remove_price(typed, store)
    assert manager.recipe_cost(recipe)["total"] == 2.29


async def test_an_occasion_with_an_offer_nobody_can_buy(manager: Any) -> None:
    """An article of a party costs what the list says, too (also in the article search)."""
    _bistro(manager)
    _limited(manager, "l1", 0.99, branch_ids=["branch_anders"], zip_codes=None)
    occasion = create_occasion(
        manager, {"title": "Fest", "date": "2026-11-06", "adults": 2, "template": "leer"}
    )
    occasion["items"] = [
        {"id": "a1", "product_id": BISTRO, "title": BISTRO_NAME, "name": BISTRO_NAME, "quantity": 2}
    ]
    assert occasion_cost(manager, occasion)["total"] == 4.58
    manager.generate_shopping_list(TODAY, 3)
    assert sum(i["price"] for i in manager.shopping) == 4.58
    found = item_products(manager, BISTRO_NAME, day=TODAY, query="Bistro Baguette")
    assert {row["price"] for row in found if row["id"] == BISTRO} == {2.29}


async def test_an_own_price_and_an_offer(manager: Any) -> None:
    """The own price is the regular one: a cheaper offer still counts, a dearer one not."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    _limited(manager, "l1", 1.69)
    manager.set_price(BISTRO_NAME, 2.79, 250, "g")
    cost = manager.recipe_cost(recipe)
    assert (cost["total"], cost["regular_total"], cost["savings"]) == (1.69, 2.79, 1.1)
    manager.set_price(BISTRO_NAME, 1.59, 250, "g")
    cost = manager.recipe_cost(recipe)
    assert (cost["total"], cost["on_offer"]) == (1.59, [])
    product = cost["items"][0]["product"]
    assert (product["price"], product["state"], product["seen"]) == (1.59, "price", "2026-11-04")
    # what the recipe calls it counts, too
    butter = ingest_offer(
        manager, _offer("b", "Irische Butter", 2.0, brand="Bergland", old=3.0, retailer="rewe")
    )
    named = _recipe(manager, "Brot", ("Butter", 250, "g", {"product_id": butter["id"]}))
    manager.set_price("Butter", 1.11, 250, "g")
    assert manager.recipe_cost(named)["total"] == 1.11
    full = _recipe(manager, "B", ("Bergland Butter", 250, "g", {"product_id": butter["id"]}))
    assert manager.recipe_cost(full)["total"] == 2.0  # "Butter" is not this one


@pytest.mark.parametrize("store", ["REWE", "Lidl"])
@pytest.mark.parametrize(
    "name", ["Bistro Baguette Salami", "Dr. Oetker Bistro Baguette", BISTRO_NAME]
)
async def test_an_own_offer_counts(
    hass: HomeAssistant, manager: Any, store: str, name: str
) -> None:
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    offer = manager.add_offer(name, store, 1.49, "250 g")
    cost = manager.recipe_cost(recipe)
    assert (cost["total"], cost["savings"]) == (1.49, 0.8)
    assert cost["on_offer"][0]["id"] == offer["id"]
    product = cost["items"][0]["product"]
    assert (product["state"], product["store"], product["retailer"]) == (
        "offer",
        store,
        store.casefold(),
    )
    item = await _all_say(hass, manager, recipe, 1.49, 2)
    assert (item["retailer"], item["offer"]["id"]) == (store.casefold(), offer["id"])
    manager.remove_offer(offer["id"])
    assert manager.recipe_cost(recipe)["total"] == 2.29


async def test_an_own_offer_of_something_else_does_not_count(manager: Any) -> None:
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    for name, store, pack in (
        ("Baguette", "Lidl", "250 g"),
        ("Bistro Baguette Thunfisch", "Lidl", "250 g"),
        ("Bistro Baguette Salami", "Lidl", "500 g"),
        ("Veganes Bistro Baguette Salami", "Lidl", "250 g"),
        ("Bistro Baguette Salami", "Kaufland", "250 g"),  # nobody goes there
    ):
        manager.add_offer(name, store, 0.49, pack)
    assert manager.recipe_cost(recipe)["total"] == 2.29
    manager.add_offer("Bistro Baguette Salami", "Lidl", 0.99)  # "bei Lidl für 99 Cent"
    assert manager.recipe_cost(recipe)["total"] == 0.99


@pytest.mark.parametrize("name", ["Bistro Baguette Salami", "Fish & Chips", "Germknödel"])
async def test_the_comparison_knows_ready_food(manager: Any, name: str) -> None:
    """ "Was kostet Bistro Baguette Salami?": the product database knows it (like 1.10)."""
    for chain, pid, price in (("rewe", "71", 2.29), ("aldi-sued", "72", 1.99)):
        ingest_shop_products(
            manager,
            chain,
            [_shop(pid, name, price, brand="Dr. Oetker", retailer=chain)],
            ingredient_key(name),
            "rewe_online" if chain == "rewe" else "aldi_online",
        )
    result = manager.compare_prices(name)
    found = {r["retailer"]: (r["price"], r["real"]) for r in result["results"]}
    assert found == {"rewe": (2.29, True), "aldi-sued": (1.99, True)}
    assert result["cheapest"]["retailer"] == "aldi-sued"
    assert result["cheapest"]["product"]["name"] == name
    assert [r["packs"] for r in manager.compare_prices(f"2 {name}")["results"]] == [2, 2]


# ----------------------------------------------------------------------
# Two articles with the same name
# ----------------------------------------------------------------------

PIZZA = "Steinofenpizza Salami"


def _pizzas(manager: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The same pizza of two brands, each with its recipe."""
    found = []
    for number, (brand, price) in enumerate((("Wagner", 2.99), ("Gustavo Gusto", 3.99)), 1):
        product = _shop(f"p{number}", PIZZA, price, brand=brand, pack=(350, "g"))
        ingest_shop_products(manager, "rewe", [product], ingredient_key(PIZZA), "rewe_online")
        article = {"product_id": f"rewe:p{number}"}
        found.append(_recipe(manager, f"{brand} {PIZZA}", (PIZZA, 1, "Pck.", article)))
    return found[0], found[1]


def _plan(manager: Any, *dishes: dict[str, Any], servings: int | None = None) -> None:
    """These dishes on the coming days, one a day."""
    for offset, recipe in enumerate(dishes):
        day = TODAY + timedelta(days=offset)
        manager.plan_meal(day, DINNER, recipe, servings=servings or 1)


def _listed(manager: Any) -> dict[str, dict[str, Any]]:
    """The items of the plan by their product."""
    items = [i for i in manager.shopping if i["source"] == "plan"]
    found = {i["product_id"]: i for i in items}
    assert len(found) == len(items)
    return found


async def test_two_articles_of_one_name_are_two_items(hass: HomeAssistant, manager: Any) -> None:
    """Wagner and Gustavo Gusto: each with its price, its packs and its share of the stock."""
    wagner, gustavo = _pizzas(manager)
    _plan(manager, wagner, gustavo, gustavo)
    result = manager.generate_shopping_list(TODAY, 3)
    items = _listed(manager)
    assert {p: (i["price"], i["packs"], i["key"]) for p, i in items.items()} == {
        "rewe:p1": (2.99, 1, ingredient_key(PIZZA)),
        "rewe:p2": (7.98, 2, ingredient_key(PIZZA)),
    }
    assert items["rewe:p1"]["product"]["brand"] == "Wagner"
    assert items["rewe:p2"]["product"]["brand"] == "Gustavo Gusto"
    assert result["total_price"] == 10.97 == manager.plan_costs(TODAY, 3)["total"]
    assert manager.purchase(TODAY, 3)["total_price"] == 10.97
    assert manager.week_till(date(2026, 11, 2)) == 10.97
    # the stock: a pizza of one brand is not the other one
    inventory.add(manager, product_id="rewe:p2")
    result = manager.generate_shopping_list(TODAY, 3)
    items = _listed(manager)
    assert {p: (i["price"], i["packs"]) for p, i in items.items()} == {
        "rewe:p1": (2.99, 1),
        "rewe:p2": (3.99, 1),
    }
    assert result["in_stock"] == [] and items["rewe:p2"]["stock_note"]
    inventory.add(manager, product_id="rewe:p2")
    result = manager.generate_shopping_list(TODAY, 3)
    assert set(_listed(manager)) == {"rewe:p1"}
    assert [row["product_id"] for row in result["in_stock"]] == ["rewe:p2"]
    # the preview counts like that, too
    manager.plan.clear()
    manager.inventory.clear()
    view = await _preview(hass, manager, wagner, gustavo)
    assert view["till"] == round(sum(r["extra"] for r in view["rows"]), 2)
    assert {r["extra"] for r in view["rows"]} == {
        2.99 * manager.default_servings,
        3.99 * manager.default_servings,
    }


async def test_a_pizza_without_a_brand_in_the_stock_serves_one_of_them(manager: Any) -> None:
    wagner, gustavo = _pizzas(manager)
    _plan(manager, wagner, gustavo)
    inventory.add(manager, PIZZA, amount=1, unit="")
    manager.generate_shopping_list(TODAY, 2)
    assert set(_listed(manager)) == {"rewe:p2"}
    # only cooked: the other brand is taken when there is no other
    manager.inventory.clear()
    inventory.add(manager, product_id="rewe:p2")
    entries = manager.entry_ingredients(TODAY, DINNER, manager.plan[TODAY.isoformat()][DINNER])[0]
    assert inventory.cooked(manager, entries) and not manager.inventory


async def test_twins_and_unlinked_lines_stay_one_item(manager: Any) -> None:
    """One article at two chains is one thing to buy; a recipe without an article joins."""
    wagner, gustavo = _pizzas(manager)
    twin = _shop("p1", PIZZA, 2.79, brand="Wagner", pack=(350, "g"), retailer="aldi-sued")
    ingest_shop_products(manager, "aldi-sued", [twin], ingredient_key(PIZZA), "aldi_online")
    other = _recipe(manager, "P2", (PIZZA, 1, "Pck.", {"product_id": "aldi-sued:p1"}))
    plain = _recipe(manager, "P3", (PIZZA, 1, "Pck."))
    _plan(manager, wagner, other, plain)
    manager.generate_shopping_list(TODAY, 3)
    ((pid, item),) = _listed(manager).items()
    assert (pid, item["packs"], item["recipes"]) == ("rewe:p1", 3, [wagner["name"], "P2", "P3"])
    manager.plan_meal(TODAY + timedelta(days=3), DINNER, gustavo, servings=1)
    manager.generate_shopping_list(TODAY, 4)
    assert {p: i["packs"] for p, i in _listed(manager).items()} == {"rewe:p1": 3, "rewe:p2": 1}


async def test_two_articles_keep_what_was_done_with_them(manager: Any) -> None:
    """Ticked off, counted, left out of the review: each item for itself, also when the
    other one joins later or goes again."""
    wagner, gustavo = _pizzas(manager)
    _plan(manager, gustavo)
    manager.generate_shopping_list(TODAY, 3)
    (first,) = _listed(manager).values()
    manager.shopping_update(first["uid"], status="completed")
    _plan(manager, gustavo, wagner)
    manager.generate_shopping_list(TODAY, 3)
    items = _listed(manager)
    assert {p: i["status"] for p, i in items.items()} == {
        "rewe:p1": "needs_action",
        "rewe:p2": "completed",
    }
    assert manager.week_till(date(2026, 11, 2)) == 6.98
    manager.shopping_set_count(items["rewe:p1"]["uid"], 3)
    items["rewe:p2"]["stock_skip"] = True
    for _again in range(2):
        manager.generate_shopping_list(TODAY, 3)
        items = _listed(manager)
        assert (items["rewe:p1"]["count"], items["rewe:p1"]["price"]) == (3, 8.97)
        assert "count" not in items["rewe:p2"] and "stock_skip" not in items["rewe:p1"]
        assert (items["rewe:p2"]["status"], items["rewe:p2"]["stock_skip"]) == ("completed", True)
    # only the other one is left: the bought pizza is not that one
    manager.plan.clear()
    _plan(manager, wagner)
    manager.generate_shopping_list(TODAY, 3)
    ((pid, item),) = _listed(manager).items()
    assert (pid, item["status"], item["count"]) == ("rewe:p1", "needs_action", 3)


async def test_two_articles_after_a_cooked_meal(manager: Any) -> None:
    """The bought items stay when their meal is cooked; the money is counted once."""
    wagner, gustavo = _pizzas(manager)
    _plan(manager, gustavo, gustavo, wagner)
    manager.generate_shopping_list(TODAY, 3)
    for item in list(_listed(manager).values()):
        manager.shopping_update(item["uid"], status="completed")
    assert {i["product_id"] for i in manager.inventory} == {"rewe:p1", "rewe:p2"}
    monday = date(2026, 11, 2)
    assert manager.week_till(monday) == 10.97
    manager.mark_cooked(gustavo, TODAY, DINNER)
    assert manager.week_till(monday) == 10.97
    manager.generate_shopping_list(TODAY, 3)
    items = _listed(manager)
    assert {p: i["status"] for p, i in items.items()} == dict.fromkeys(items, "completed")
    assert set(items) == {"rewe:p1", "rewe:p2"} and manager.week_till(monday) == 10.97


async def test_a_list_of_1_10_with_both_articles_in_one(manager: Any) -> None:
    """An old list: one item for both, with the product of the first one."""
    wagner, gustavo = _pizzas(manager)
    _plan(manager, wagner, gustavo)
    manager.generate_shopping_list(TODAY, 2)
    old = _listed(manager)["rewe:p1"]
    del old["article"]
    old.update(summary=f"2 Pck. {PIZZA}", amounts={"Pck.": 2.0}, status="completed", count=4)
    old["recipes"] = [wagner["name"], gustavo["name"]]
    manager.shopping = [old]
    manager.generate_shopping_list(TODAY, 2)
    items = _listed(manager)
    assert {p: (i["status"], i["packs"]) for p, i in items.items()} == {
        "rewe:p1": ("needs_action", 4),
        "rewe:p2": ("needs_action", 1),
    }


async def test_two_articles_of_an_occasion(manager: Any) -> None:
    """An occasion with the other pizza: joined to the week's list and taken out again."""
    wagner, gustavo = _pizzas(manager)
    _plan(manager, wagner)
    occasion = create_occasion(
        manager, {"title": "Pizzaabend", "date": "2026-11-06", "adults": 2, "template": "leer"}
    )
    occasion["items"] = [
        {"id": "a1", "recipe_id": gustavo["id"], "title": gustavo["name"], "servings": 2}
    ]
    manager.generate_shopping_list(TODAY, 3)
    items = _listed(manager)
    assert {p: (i["packs"], bool(i.get("occasion_amounts"))) for p, i in items.items()} == {
        "rewe:p1": (1, False),
        "rewe:p2": (2, True),
    }
    manager.generate_shopping_list(TODAY, 3, occasion_id=occasion["id"])
    items = _listed(manager)
    assert {p: i.get("occasion_id") for p, i in items.items()} == {
        "rewe:p1": None,
        "rewe:p2": occasion["id"],
    }


async def test_two_articles_wait_for_the_review(
    manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ask mode: what was ticked off waits, also while the other pizza joins the list."""
    monkeypatch.setattr(
        type(manager), "options", property(lambda _self: {"stock_shopping_ask": True})
    )
    wagner, gustavo = _pizzas(manager)
    _plan(manager, gustavo)
    manager.generate_shopping_list(TODAY, 3)
    (item,) = _listed(manager).values()
    manager.shopping_update(item["uid"], status="completed")
    assert not manager.inventory and inventory.shopping_pending(manager) == 1
    _plan(manager, gustavo, wagner)
    manager.generate_shopping_list(TODAY, 3)
    assert not manager.inventory and inventory.shopping_pending(manager) == 1
    # more of it: what was bought goes into the stock, the rest is open
    _plan(manager, gustavo, wagner, gustavo)
    manager.generate_shopping_list(TODAY, 3)
    assert [i["product_id"] for i in manager.inventory] == ["rewe:p2"]
    items = _listed(manager)
    assert {p: (i["status"], i["packs"]) for p, i in items.items()} == {
        "rewe:p1": ("needs_action", 1),
        "rewe:p2": ("needs_action", 1),
    }


# ----------------------------------------------------------------------
# "Produkt wechseln"
# ----------------------------------------------------------------------


async def test_a_changed_product_stays_on_the_next_list(manager: Any) -> None:
    """The picked product wins over the recipe's article, with the store that sells it."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    manager.generate_shopping_list(TODAY, 3)
    (item,) = manager.shopping
    assert (item["product_id"], item["retailer"], item["price"]) == (BISTRO, "rewe", 2.29)
    other = ingest_offer(
        manager,
        _offer("alt", "Baguette Speciale Salami", 1.79, brand="Backstube", keys=("x",)),
    )
    manager.shopping_set_product(item["uid"], other["id"])
    for _again in range(2):
        manager.generate_shopping_list(TODAY, 3)
        (item,) = manager.shopping
        assert (item["product_id"], item["product"]["id"]) == (other["id"], other["id"])
        assert (item["retailer"], item["price"], item["article"]) == ("lidl", 1.79, BISTRO)
        assert item["product_picked"] is True
    assert manager.purchase(TODAY, 3)["total_price"] == 1.79
    # a list of 1.10 tells it by the price that came with the product
    manager.shopping_set_product(item["uid"], other["id"])
    for field in ("product_picked", "article"):
        del item[field]
    manager.generate_shopping_list(TODAY, 3)
    (item,) = manager.shopping
    assert item["product_id"] == other["id"]
    # the product is gone: the recipe's article at its own store
    gone = manager.products.products.pop(other["id"])
    manager.products._reindex()
    manager.generate_shopping_list(TODAY, 3)
    (item,) = manager.shopping
    assert (item["product_id"], item["retailer"], item["price"]) == (BISTRO, "rewe", 2.29)
    manager.products.products[other["id"]] = gone
    manager.products._reindex()
    manager.shopping_set_product(item["uid"], other["id"])
    # automatic again: the recipe's article
    manager.shopping_set_product(item["uid"], None)
    (item,) = manager.shopping
    assert (item["product_id"], item["retailer"], item["price"]) == (BISTRO, "rewe", 2.29)
    manager.generate_shopping_list(TODAY, 3)
    (item,) = manager.shopping
    assert (item["product_id"], item["retailer"], item["price"]) == (BISTRO, "rewe", 2.29)
    assert "product_picked" not in item and "store_override" not in item


async def test_a_changed_product_without_a_store_split(manager: Any) -> None:
    """The same with one store: its price is the one of the picked product."""
    manager.branches = []
    manager.main_branch = None
    manager._branches_changed()
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    manager.generate_shopping_list(TODAY, 3)
    (item,) = manager.shopping
    pizza = _pizzas(manager)[0]["ingredients"][0]["product_id"]
    manager.shopping_set_product(item["uid"], pizza)
    price = item["price"]
    manager.generate_shopping_list(TODAY, 3)
    (item,) = manager.shopping
    assert (item["product_id"], item["price"]) == (pizza, price) == ("rewe:p1", 2.99)


# ----------------------------------------------------------------------
# Leftovers of packs
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("brand", "name", "fits"),
    [
        ("Landliebe", "Sahnejoghurt Kirsch 500g", False),
        ("Ehrmann", "Almighurt Erdbeere 500g", False),
        ("Bergland", "Naturjoghurt 3,5% 500g", True),
    ],
)
async def test_the_rest_of_a_fruit_yoghurt_is_no_ingredient(
    manager: Any, brand: str, name: str, fits: bool
) -> None:
    """ "330 g übrig – z. B. für Gyros mit Tsatsiki": not of a cherry yoghurt."""
    product = _shop("j1", name, 1.79, brand=brand, pack=(500, "g"))
    ingest_shop_products(manager, "rewe", [product], ingredient_key(name), "rewe_online")
    _recipe(manager, "Tsatsiki-Teller", ("Joghurt", 250, "g"), ("Gurke", 1, ""), servings=2)
    title = f"{brand} {name}"
    recipe = _recipe(manager, title, (title, 150, "g", {"product_id": "rewe:j1"}))
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    manager.generate_shopping_list(TODAY, 1)
    (item,) = manager.shopping
    hints = [r["name"] for r in item["leftover"]["recipes"]]
    assert (item["leftover"]["amount"] >= 300, bool(hints)) == (True, fits)
    # the same hint at the plan
    rests = [r for hint in packs.plan_hints(manager, TODAY, 1).values() for r in hint["rests"]]
    assert any(rest["recipes"] for rest in rests) is fits
    # and tsatsiki is not suggested to use it up
    dish = next(r for r in manager.recipes.values() if r["name"] == "Tsatsiki-Teller")
    reasons = packs.reasons(manager, dish, TODAY + timedelta(days=1), 2)
    assert bool(reasons) is fits


# ----------------------------------------------------------------------
# "Rezepte kosten immer, außer alle Zutaten sind da"
# ----------------------------------------------------------------------


def _home(manager: Any, days: int = 7) -> list[tuple[str, float, bool]]:
    """(date, cost, home) of the planned meals from Monday on."""
    costs = manager.plan_costs(date(2026, 11, 2), days)
    return [
        (day["date"][8:], meal["cost"], meal.get("home", False))
        for day in costs["days"]
        for meal in day["meals"]
    ]


async def _dialog(hass: HomeAssistant, recipe: dict[str, Any], **data: Any) -> tuple[bool, list]:
    """What the recipe dialog says: (home, missing)."""
    answer = await hass.services.async_call(
        "essensplaner",
        "get_recipe",
        {"recipe": recipe["id"], **data},
        blocking=True,
        return_response=True,
    )
    return answer["recipe"]["home"], answer["recipe"]["missing"]


async def test_a_meal_the_stock_covers_is_at_home(hass: HomeAssistant, manager: Any) -> None:
    """The plan says so, the till has nothing to pay, the worth of the food stays."""
    recipe = _linked(manager, BISTRO_NAME, _bistro(manager))
    _plan(manager, recipe, recipe, servings=2)
    assert _home(manager) == [("04", 4.58, False), ("05", 4.58, False)]
    assert await _dialog(hass, recipe) == (False, [])  # no stock is kept
    row = inventory.add(manager, product_id=BISTRO, count=2)
    # today's meal is covered, tomorrow's is bought
    assert _home(manager) == [("04", 4.58, True), ("05", 4.58, False)]
    monday = date(2026, 11, 2)
    assert manager.week_till(monday) == 4.58
    assert await _dialog(hass, recipe) == (True, [])
    assert await _dialog(hass, recipe, servings=2) == (True, [])
    assert await _dialog(hass, recipe, servings=3) == (False, [recipe["name"]])
    inventory.add(manager, product_id=BISTRO, count=2)
    week = manager.week_overview(TODAY)
    assert _home(manager) == [("04", 4.58, True), ("05", 4.58, True)]
    assert (week["total"], week["till"]) == (9.16, 0.0)
    assert manager.generate_shopping_list(TODAY, 3)["items"] == []
    # cooked: it is over, not "at home"; what is spoiled does not count
    manager.mark_cooked(recipe, TODAY, DINNER)
    assert _home(manager)[0][2] is False and _home(manager)[1][2] is True
    row = next(i for i in manager.inventory if i["id"] == row["id"])
    # (from the freezer it would still be good)
    row.update(best_before="2026-01-01", location="Kühlschrank")
    manager._changed("inventory")
    assert _home(manager)[1][2] is False


async def test_what_is_missing_for_a_recipe(hass: HomeAssistant, manager: Any) -> None:
    """Staples are always there, some of it is enough without an amount, half is not."""
    recipe = _recipe(
        manager,
        "Kartoffelpfanne",
        ("Kartoffeln", 800, "g"),
        ("Eier", 4, ""),
        ("Petersilie", None, ""),
        ("Salz", 1, "TL"),
        servings=2,
    )
    inventory.add(manager, "Kartoffeln", amount=500, unit="g")
    inventory.add(manager, "Petersilie", amount=1, unit="Bund")
    assert await _dialog(hass, recipe) == (False, ["Kartoffeln", "Eier"])
    assert await _dialog(hass, recipe, servings=1) == (False, ["Eier"])
    inventory.add(manager, "Eier", amount=10, unit="")
    assert await _dialog(hass, recipe, servings=1) == (True, [])
    manager.plan_meal(TODAY, DINNER, recipe, servings=1)
    assert _home(manager)[0][2] is True
    salt = _recipe(manager, "Salzwasser", ("Salz", 1, "TL"), ("Wasser", 1, "l"))
    assert await _dialog(hass, salt) == (True, [])
    assert await _dialog(hass, _recipe(manager, "Ohne Zutaten")) == (False, [])


async def test_a_pick_of_1_10_for_other_food_is_left(manager: Any) -> None:
    """1.10 noted the ready baguette as the pick for "Baguette": a plain one is not bought
    as it any more, the ready one still is."""
    product = _bistro(manager)
    for key in ("baguette", ingredient_key(BISTRO_NAME)):
        manager.products.picks[key] = [[product["id"], 3, "2026-11-03", "bought"]]
    plain = choose_for_item(manager, {"key": "baguette", "amounts": {"": 1}}, "rewe")[0]
    assert plain is None or plain["id"] != product["id"]
    ready = choose_for_item(
        manager, {"key": ingredient_key(BISTRO_NAME), "amounts": {"": 1}}, "rewe"
    )
    assert ready == (product, "bought")
