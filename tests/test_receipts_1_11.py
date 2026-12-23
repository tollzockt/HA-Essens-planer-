"""1.11: receipts and ready food – a line like "BISTRO BAGUETTE SALAMI 2,49" is the known
article of the chain (the one of a recipe first), whatever the receipt cut off or the user
typed for it; unknown ready food keeps a name of its own instead of being an ingredient.

All stores and receipts are invented (Musterstadt, 12345, Lindenweg); the brands are real
product names."""

from __future__ import annotations

from datetime import date
from typing import Any

from homeassistant.core import HomeAssistant
import pytest

from custom_components.essensplaner import inventory
from custom_components.essensplaner.products import (
    PICK_BOUGHT,
    ingest_offer,
    ingest_receipt,
    product_to_recipe,
    save_manual,
)
from custom_components.essensplaner.receipts import ArticleFinder

from .test_prices_1_11 import BISTRO, BISTRO_NAME, _bistro
from .test_products_1_5 import _branches, _call, _offer

DAY = date(2026, 11, 4)


@pytest.fixture
def manager(setup_integration: Any) -> Any:
    """The manager with three branches in Musterstadt."""
    found = setup_integration.runtime_data
    _branches(found)
    return found


def _article(
    manager: Any, name: str, price: float | None, pack: str = "", brand: str = "", **more: Any
) -> dict[str, Any]:
    """An article of the product database (REWE)."""
    data = {"store": "REWE", "name": name, "brand": brand, "pack": pack, "price": price}
    return save_manual(manager, {**data, "category": "Tiefkühl", **more})


def _old_keys(manager: Any, product: dict[str, Any], *keys: str) -> None:
    """The ingredient keys 1.10 gave an article."""
    manager.products._unindex(product)
    product["keys"] = list(keys)
    manager.products._index(product)
    manager.products._touch()


async def _parse(hass: HomeAssistant, *lines: str) -> dict[str, Any]:
    """The proposal of a REWE receipt with these lines ("NAME 2,49")."""
    total = sum(float(line.rsplit(" ", 1)[1].replace(",", ".")) for line in lines)
    text = "\n".join(
        (
            "REWE\nLindenweg 3\n12345 Musterstadt",
            *(f"{line} B" for line in lines),
            f"SUMME EUR {total:.2f}".replace(".", ","),
            "04.11.2026 09:50",
        )
    )
    return await _call(hass, "receipt_parse_text", text=text)


async def _save(hass: HomeAssistant, proposal: dict[str, Any]) -> list[dict[str, Any]]:
    result = await _call(hass, "receipt_save", receipt=proposal)
    return result["receipt"]["items"]


def _regular(manager: Any, pid: str = BISTRO) -> tuple[float, str]:
    regular = manager.products.get(pid)["regular"]
    return regular["price"], regular["source"]


# ----------------------------------------------------------------------
# A line is the known article
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "BISTRO BAGUETTE SALAMI",
        "OETKER BISTRO SAL",
        "DR.OETKER BIST.BAG.SAL",
        "BISTRO BAGUETTE",
        "OE BISTRO BAGUETTE SAL",
        "BAGUETTE SALAMI",
        "BISTRO SALAMI",
        "BISTROBAGUETTE SALAMI 250G",
    ],
)
@pytest.mark.parametrize("keys", [("baguette",), None])
async def test_line_is_the_article_of_the_recipe(
    hass: HomeAssistant, manager: Any, line: str, keys: tuple[str, ...] | None
) -> None:
    """The user's baguette: the receipt updates the price of its article and recipe and
    marks it as bought – no plain baguette, no salami and no second article."""
    article = _bistro(manager)
    if keys:
        _old_keys(manager, article, *keys)
    recipe = product_to_recipe(manager, article["id"])
    known = set(manager.products.products)
    baguette = manager.best_price("Baguette", DAY)[0].price
    salami = manager.best_price("Salami", DAY)[0].price
    proposal = await _parse(hass, f"{line} 2,49")
    item = proposal["items"][0]
    assert (item["status"], item["product_id"], item["product"]) == ("mapped", BISTRO, BISTRO_NAME)
    assert (item["amount"], item["unit"], item["current"]["price"]) == (250, "g", 2.29)
    (saved,) = await _save(hass, proposal)
    assert saved["status"] == "saved" and set(manager.products.products) == known
    assert _regular(manager) == (2.49, "receipt")
    assert manager.recipe_cost(recipe)["total"] == 2.49
    assert BISTRO in manager.products.pick_ids(PICK_BOUGHT)
    assert manager.best_price("Baguette", DAY)[0].price == baguette
    assert manager.best_price("Salami", DAY)[0].price == salami
    assert not any(pid == BISTRO for pid, *_ in manager.products.picks.get("baguette", []))
    assert manager.refresh_proposals() == 0
    # the next receipt knows it, too
    again = (await _parse(hass, f"{line} 2,59"))["items"][0]
    assert (again["status"], again["product_id"]) == ("mapped", BISTRO)


async def test_which_article_first(hass: HomeAssistant, manager: Any) -> None:
    """The one of a recipe, then what was bought or is in stock, then the others; the
    price decides between two of a kind, another pack is another article."""
    tuna = _article(manager, "Bistro Baguette Thunfisch", 2.29, "250 g", "Dr. Oetker")
    salami = _article(manager, "Bistro Baguette Salami", 2.29, "250 g", "Dr. Oetker")
    hawaii = _article(manager, "Bistro Baguette Hawaii", 2.49, "250 g", "Dr. Oetker")

    def found(line: str, price: float, pack: tuple[float, str] | None = None) -> str | None:
        product = ArticleFinder(manager, "rewe").find(line, price, pack)
        return product["id"] if product else None

    assert found("BISTRO BAGUETTE", 2.49) == hawaii["id"]
    inventory.add(manager, "Baguette", 1, "Stück", product_id=tuna["id"])
    assert found("BISTRO BAGUETTE", 2.49) == tuna["id"]
    product_to_recipe(manager, salami["id"])
    assert found("BISTRO BAGUETTE", 2.49) == salami["id"]
    assert found("BISTRO BAGUETTE THUNF", 2.29) == tuna["id"]
    assert found("BISTRO BAGUETTE SPINAT", 2.29) is None
    # named in full it may cost more now, else only about as much as before
    assert found("BISTRO BAGUETTE SALAMI", 2.99) == salami["id"]
    assert found("BISTRO BAGUETTE", 2.99) is None
    assert found("BISTRO BAGUETTE SALAMI", 5.99) is None
    assert found("BISTRO BAGUETTE SALAMI", 2.49, (500, "g")) is None
    small = _article(manager, "Lasagne Bolognese", 1.99, "400 g")
    big = _article(manager, "Lasagne Bolognese", 4.99, "1 kg")
    assert found("LASAGNE BOLOGN.", 4.49) == big["id"]
    assert found("LASAGNE BOLOGNESE", 1.89) == small["id"]
    assert found("LASAGNE BOLOGNESE", 1.99, (1000, "g")) is None


async def test_ingredients_stay_ingredients(hass: HomeAssistant, manager: Any) -> None:
    """A plain salami, baguette or milk is no ready food, also at the price of one."""
    product_to_recipe(manager, _bistro(manager)["id"])
    pizza = _article(manager, "Ristorante Pizza Salami", None, "320 g", "Dr. Oetker")
    pizza["regular"] = {"price": 3.09, "source": "user", "seen": "2026-11-01"}
    product_to_recipe(manager, pizza["id"])
    proposal = await _parse(
        hass, "SALAMI 2,29", "BAGUETTE 2,29", "MILCH 1,09", "RISTORANTE SALAMI 2,99"
    )
    keys = [(i["key"], i.get("product_id")) for i in proposal["items"]]
    assert keys[:3] == [("salami", None), ("baguette", None), ("milch", None)]
    assert keys[3][1] == pizza["id"] and keys[3][0] != "salami"
    await _save(hass, proposal)
    assert _regular(manager)[1] == "rewe_online"
    assert _regular(manager, pizza["id"]) == (2.99, "receipt")


async def test_a_key_of_the_price_book_stays(hass: HomeAssistant, manager: Any) -> None:
    """ "FISCHSTAEBCHEN" is an ingredient with a price of its own, too: the key stays, the
    known article gets the price."""
    fish = _article(manager, "Iglo Fischstäbchen 15 Stück", None, "450 g", "Iglo")
    fish["regular"] = {"price": 3.49, "source": "leaflet", "seen": "2026-11-01"}
    proposal = await _parse(hass, "FISCHSTAEBCHEN 3,69")
    item = proposal["items"][0]
    assert (item["key"], item["product_id"]) == ("fischstaebchen", fish["id"])
    await _save(hass, proposal)
    assert _regular(manager, fish["id"]) == (3.69, "receipt")
    assert manager.store_prices_user["rewe"]["fischstaebchen"]["price"] == 3.69


async def test_an_offer_price_is_no_regular_price(hass: HomeAssistant, manager: Any) -> None:
    """The receipt shows the offer of the article or of its brand line: only the history."""
    product_to_recipe(manager, _bistro(manager)["id"])
    ingest_offer(
        manager,
        _offer("o1", "Bistro Baguette", 1.49, brand="Dr. Oetker", retailer="rewe", old_price=2.29),
        DAY,
    )
    proposal = await _parse(hass, "BISTRO BAGUETTE SALAMI 1,49")
    item = proposal["items"][0]
    assert item["product_id"] == BISTRO and item["offer"]["price"] == 1.49
    (saved,) = await _save(hass, proposal)
    assert saved["status"] == "offer" and _regular(manager) == (2.29, "rewe_online")
    assert BISTRO in manager.products.pick_ids(PICK_BOUGHT)


# ----------------------------------------------------------------------
# Unknown ready food
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "product"),
    [
        ("BISTRO BAGUETTE SALAMI", "Bistro Baguette Salami"),
        ("MILCH REIS ZIMT", "Milch Reis Zimt"),
        ("FRUCHTJOGHURT", "Fruchtjoghurt"),
        ("ALMIGHURT PFIRSICH 150G", "Almighurt Pfirsich"),
        ("LASAGNE BOLOGN.", "Lasagne Bologn."),
        ("TIEFK.PIZZA", "Tiefk. Pizza"),
        ("Käse-Lauchsuppe 400ml", "Käse-Lauchsuppe"),
    ],
)
async def test_unknown_ready_food_keeps_its_name(
    hass: HomeAssistant, manager: Any, line: str, product: str
) -> None:
    """No "unknown" line and no ingredient: an article called like the line, once."""
    prices = {name: manager.best_price(name, DAY)[0].price for name in ("Baguette", "Milch")}
    proposal = await _parse(hass, f"{line} 1,99")
    item = proposal["items"][0]
    assert (item["status"], item["product"], item["product_id"]) == ("mapped", product, None)
    assert item["key"] not in ("baguette", "milch", "joghurt")
    before = set(manager.products.products)
    await _save(hass, proposal)
    (new,) = set(manager.products.products) - before
    assert manager.products.get(new)["name"] == product
    assert {n: manager.best_price(n, DAY)[0].price for n in prices} == prices
    # the same line again is this article
    again = await _parse(hass, f"{line} 2,09")
    assert again["items"][0]["key"] == item["key"]
    await _save(hass, again)
    assert set(manager.products.products) - before == {new}
    assert _regular(manager, new) == (2.09, "receipt")


async def test_what_is_no_ready_food_stays_unknown(hass: HomeAssistant, manager: Any) -> None:
    """Nobody knows it, or it is nothing to eat."""
    proposal = await _parse(hass, "XQ-ZARTBLOCK 1,99", "PIZZASCHNEIDER 4,99", "KATZENSNACK 0,99")
    assert [i["status"] for i in proposal["items"]] == ["unknown"] * 3


# ----------------------------------------------------------------------
# Corrected by hand
# ----------------------------------------------------------------------


@pytest.mark.parametrize("keys", [("baguette",), None])
@pytest.mark.parametrize(
    "typed",
    [
        "Baguette",
        "Bistro Baguette",
        "Bistro Baguette Salami",
        "Dr. Oetker Bistro Baguette Salami",
        BISTRO_NAME,
    ],
)
async def test_typed_name_finds_the_article(
    hass: HomeAssistant, manager: Any, typed: str, keys: tuple[str, ...] | None
) -> None:
    """The article whatever the user calls the line: no second one, no second proposal."""
    article = _bistro(manager)
    if keys:
        _old_keys(manager, article, *keys)
    recipe = product_to_recipe(manager, article["id"])
    known = set(manager.products.products)
    proposal = await _parse(hass, "BISTRO BAGUETTE SALAMI 2,49")
    proposal["items"][0].update({"key": typed, "product": None, "status": "mapped"})
    await _save(hass, proposal)
    assert set(manager.products.products) == known
    assert manager.recipe_cost(recipe)["total"] == 2.49
    assert not any(pid == BISTRO for pid, *_ in manager.products.picks.get("baguette", []))
    assert manager.refresh_proposals() == 0 and not manager.review_recipes
    # the name is remembered for the next receipt, the article is still found
    again = (await _parse(hass, "BISTRO BAGUETTE SALAMI 2,59"))["items"][0]
    assert again["product_id"] == BISTRO


async def test_typed_name_is_another_food(hass: HomeAssistant, manager: Any) -> None:
    """The user knows better: a line he calls something else is not the article."""
    product_to_recipe(manager, _bistro(manager)["id"])
    proposal = await _parse(hass, "BISTRO SALAMI 2,49")
    assert proposal["items"][0]["product_id"] == BISTRO
    proposal["items"][0].update({"key": "Salami", "product": None})
    await _save(hass, proposal)
    assert _regular(manager) == (2.29, "rewe_online")
    assert (await _parse(hass, "BISTRO SALAMI 2,49"))["items"][0]["product_id"] is None


async def test_a_short_receipt_name_is_no_second_proposal(manager: Any) -> None:
    """A receipt article at quite another price, named like the article of a recipe."""
    product_to_recipe(manager, _bistro(manager)["id"])
    line = {"key": "bistro baguette salami", "status": "saved", "price": 4.99}
    names = {"name": "BISTRO BAGUETTE SALAMI", "product": "Bistro Baguette Salami"}
    receipt = {"retailer": "rewe", "date": "2026-11-04", "items": [{**line, **names}]}
    (new,) = ingest_receipt(manager, receipt)
    assert new != BISTRO and manager.refresh_proposals() == 0
    # another sort is one
    names = {"name": "BISTRO BAGUETTE HAWAII", "product": "Bistro Baguette Hawaii"}
    ingest_receipt(manager, {**receipt, "items": [{**line, **names, "key": "bistro hawaii"}]})
    assert manager.refresh_proposals() == 1


async def test_an_article_nobody_bought_yet(hass: HomeAssistant, manager: Any) -> None:
    """An article only known from an offer: found when the line names it – but "PIZZA" is
    any pizza."""
    offer = _offer(
        "o9", "Almighurt Erdbeere", 0.69, brand="Ehrmann", retailer="rewe", pack=(150, "g")
    )
    yoghurt = ingest_offer(manager, offer, DAY)
    ingest_offer(manager, _offer("o8", "Big Pizza Supreme", 2.99, brand="Wagner", retailer="rewe"))
    items = (await _parse(hass, "ALMIGHURT ERDBEER 0,75", "PIZZA 2,99"))["items"]
    assert [i["product_id"] for i in items] == [yoghurt["id"], None]
