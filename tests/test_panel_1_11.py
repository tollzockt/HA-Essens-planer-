"""The panel of 1.11: "Neue Rezepte prüfen", ready food, honest prices.

Like tests/test_navigation_1_10.py these tests read the source of the panel (no build step,
no JavaScript tests in CI): what it shares with the backend has to stay the same on both
sides. The behaviour itself was checked in a browser (dev/harness, ?ready=1).
"""

from __future__ import annotations

from pathlib import Path
import re

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import ingredients, kinds, ready, review, stores
from custom_components.essensplaner.catalog import store_offers_view
from custom_components.essensplaner.products import ingest_offer, product_detail

COMPONENT = Path(__file__).parent.parent / "custom_components" / "essensplaner"
PANEL = (COMPONENT / "frontend" / "essensplaner-panel.js").read_text("utf-8")
BACKEND = (COMPONENT / "panel.py").read_text("utf-8")


def _method(name: str) -> str:
    """The source of a method of the panel."""
    found = re.search(rf"^  (?:async )?{name}\([^\n]*\) \{{\n.*?^  \}}$", PANEL, re.M | re.S)
    assert found, name
    return found.group(0)


def _constant(name: str) -> str:
    found = re.search(rf"^const {name} = (.*?);", PANEL, re.M | re.S)
    assert found, name
    return found.group(1)


def test_the_panel_knows_the_same_kinds_and_portions() -> None:
    chosen = re.findall(r'"(\w+)"', _constant("READY_KINDS"))
    assert set(chosen) < set(kinds.KINDS)
    assert set(kinds.KINDS) - set(chosen) == {kinds.KIND_COMPONENT}
    # what joins a planned dish instead of taking its place
    assert set(re.findall(r'"(\w+)"', _constant("PART_KINDS"))) == kinds.PART_KINDS
    assert int(_constant("READY_MAX")) == ready.MAX_SERVINGS <= review.MAX_SERVINGS
    # "🧺 Nur eine Zutat" of "Als Essen"
    assert f'option("{ready.EAT_NONE}", ' in _method("_eatHtml")
    assert f'kind === "{ready.EAT_NONE}"' in _method("_eatChoice")


def test_the_commands_of_the_review_exist() -> None:
    for command in ("review", "review_settings", "product_to_recipe", "product_classify"):
        assert f'{{DOMAIN}}/{command}"' in BACKEND, command
    sent = _method("_reviewClick") + _method("_reviewAll") + _method("_fixedCardHtml")
    sent += _method("_reviewCardHtml")
    assert {review.ACTION_RELEASE, review.ACTION_REJECT, review.ACTION_OK} <= set(
        re.findall(r'data-rvdo="(\w+)"', sent)
    )
    assert f'action: "{review.ACTION_RELEASE}"' in _method("_reviewAll")
    # both switches have the name of their setting
    assert re.findall(r'data-rvset="(\w+)"', _method("_reviewSync")) == ["products", "imports"]


def test_the_field_is_in_both_navigations_and_only_when_something_waits() -> None:
    field = _method("_reviewFieldHtml")
    assert "if (!text) return" in field and 'data-action="review-open"' in field
    assert "_reviewFieldHtml()" in _method("_recipesPageHtml")  # the new one
    assert "_reviewFieldHtml()" in _method("_renderRecipes")  # the old one
    assert 'case "review-open":' in _method("_action")
    # the switches stay in reach when nothing waits
    assert 'action: "review-open"' in _method("_navMenuRows")
    assert "_reviewSync()" in _method("_renderContent")


def test_nothing_is_free_without_a_reason() -> None:
    """No card, row or total shows 0,00 € for a price nobody knows."""
    assert "perServing >= 0.005" in _method("_renderRecipes")
    extra = _method("_planExtra")
    assert extra.index("r.home") < extra.index("kostet nichts extra")
    assert extra.index("no_price") < extra.index("kostet nichts extra")
    assert "if (missing || r.extra == null) return missing;" in extra
    cost = _method("_costHtml")
    assert "Preis fehlt" in cost and "Grob geschätzt" in cost
    # every state of an article's price is said
    states = PANEL[PANEL.index("const priceNote = ") :].split("\n};\n")[0]
    for state in ("offer", "coming", "last"):
        assert f'state === "{state}"' in states


def test_an_edited_waiting_recipe_comes_back_to_the_review() -> None:
    editor = _method("_openEditor")
    assert "guard: () => back(false)" in editor and "return back(true)" in editor
    assert "this._ingredientLinks(root, r, links)" in editor
    assert "this._openReview(res.recipe.id)" in _method("_openImport")


async def test_the_cards_of_offers_know_their_article(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A tap on an offer opens its article – and from there the pizza can be planned."""
    manager = setup_integration.runtime_data
    manager.save_branch({"store": "Lidl", "street": "Lindenweg 2", "postcode": "12345"})
    pizza = manager.add_offer("Casa Lunga Pizza Salami", "Lidl", 1.99, "320 g")
    drill = manager.add_offer("Akkuschrauber 18 V", "Lidl", 29.99)
    for offer in (pizza, drill):
        ingest_offer(manager, offer)  # what a refresh of the offers does
    for offers in (manager.offers_view("all"), store_offers_view(manager)["offers"]):
        cards = {offer["id"]: offer for offer in offers}
        detail = product_detail(manager, cards[pizza["id"]]["article_id"])
        assert detail["product"]["price"] == 1.99 and detail["ready"]["kind"] == "meal"
        assert cards[drill["id"]]["article_id"] is None  # nothing to open
    # in an offer "product_id" is the chain's own id (products.stable_id()): not touched
    assert "product_id" not in manager.offers_view("all")[0]
    # both views of the tab open it with the action of the article cards
    opens = _method("_offerOpens")
    assert "if (!o.article_id) return" in opens and 'data-action="pr-open"' in opens
    for view in ("_renderRecipeOffers", "_soCardHtml"):
        assert "this._offerOpens(" in _method(view)


def test_the_unit_words_of_a_line_are_those_of_the_backend() -> None:
    """The editor says "bleibt verknüpft" exactly when review.keep_links() keeps the link."""
    words = " ".join(re.findall(r'"([^"]*)"', _constant("LINE_UNITS").rsplit(".split(", 1)[0]))
    assert set(words.split()) == {ingredients.fold(unit) for unit in ingredients.UNIT_LOOKUP}
    assert "lineName" in _method("_ingredientLinks")


def test_the_name_of_a_waiting_recipe_is_noted_without_drawing() -> None:
    """Drawing the card on every letter took the focus, on "change" the tapped button."""
    sheet = _method("_openReview")
    typed = sheet[sheet.index('addEventListener("input"') :]
    assert "st.edits[id]" in typed and "_reviewSync" not in typed.split("});")[0]
    sync = _method("_reviewSync")
    assert sync.index("el.remove()") < sync.index("insertBefore")


def test_what_is_gone_for_good_is_asked_first() -> None:
    """An import or a recipe of a service cannot be brought back, an article can."""
    click = _method("_reviewClick")
    assert f'card.origin !== "{review.ORIGIN_PRODUCT}" && !confirm(' in click


def test_a_dish_from_the_stock_costs_nothing_now() -> None:
    cost = _method("_costHtml")
    assert "r.home ?? cost.home" in cost and "kostet dich gerade nichts" in cost
    assert "r.missing || cost.missing" in cost and "lack.length <= 3" in cost
    assert "mc?.home && !mc.leftover && !entry.cooked" in PANEL and "🏠 im Vorrat" in PANEL


def test_every_reason_for_a_store_has_a_chip() -> None:
    reasons = {value for name, value in vars(stores).items() if name.startswith("REASON_")}
    chips = set(re.findall(r"^  (\w+): \[", _constant("REASON_CHIP"), re.M))
    # the main store and the drugstore need none: the card of the store says it
    assert reasons - chips == {stores.REASON_MAIN, stores.REASON_DRUGSTORE}


def test_an_older_backend_says_restart_for_a_new_field_too() -> None:
    text = PANEL[PANEL.index("const errText = ") :].split(";\n")[0]
    assert "unknown_command" in text and "extra keys not allowed" in text
