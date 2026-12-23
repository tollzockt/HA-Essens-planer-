"""1.11.0 "Artikel als Essen": the rules of ready.py with real product names – which
articles are eaten as they are, as what, and how many people one pack feeds."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.essensplaner.ready import (
    EAT_NONE,
    MAX_SERVINGS,
    Ready,
    dish_for,
    dish_of,
    only_tastes_of,
    ready_of,
    rough_entry,
    same_food,
    servings_for,
)

FROZEN = "Tiefkühl"
DAIRY = "Milchprodukte & Eier"
BREAD = "Brot & Backwaren"
SWEETS = "Backen & Süßes"
CANS = "Konserven & Gläser"


def _product(
    name: str, amount: float | None = None, unit: str = "g", category: str = "", **more: Any
) -> dict[str, Any]:
    return {
        "name": name,
        "pack_amount": amount,
        "pack_unit": unit if amount else None,
        "category": category,
        "kind": "food",
        **more,
    }


def _ready(name: str, amount: float | None = None, unit: str = "g", category: str = "") -> Any:
    ready = ready_of(_product(name, amount, unit, category))
    return (ready.kind, ready.servings) if ready else None


@pytest.mark.parametrize(
    ("name", "amount", "category", "expected"),
    [
        # the user's own example: one baguette pack is a meal for one
        ("Dr. Oetker Bistro Baguette Salami 250g", 250, FROZEN, ("meal", 1)),
        ("Dr. Oetker Bistro Baguette, versch. Sorten", 250, "", ("meal", 1)),
        ("Dr. Oetker Ristorante Pizza Salami", 320, FROZEN, ("meal", 1)),
        ("Wagner Steinofen Pizza Speciale", 350, FROZEN, ("meal", 1)),
        ("Gustavo Gusto Pizza Margherita", 440, FROZEN, ("meal", 1)),
        ("Flammkuchen Elsässer Art", 270, FROZEN, ("meal", 1)),
        ("Lasagne Bolognese", 400, FROZEN, ("meal", 1)),
        ("Lasagne Bolognese", 1000, FROZEN, ("meal", 3)),
        ("Maggi 5 Minuten Terrine Kartoffelbrei", 50, "", ("meal", 1)),
        ("Erasco Linseneintopf", 800, CANS, ("meal", 2)),
        ("Maggi Ravioli in Tomatensauce", 800, CANS, ("meal", 2)),
        ("Iglo Fischstäbchen", 450, FROZEN, ("meal", 3)),
        ("Frosta Hähnchen Curry", 500, FROZEN, ("meal", 2)),
    ],
)
def test_meals(name: str, amount: float, category: str, expected: tuple[str, int]) -> None:
    """Pizza, filled baguettes, lasagne, terrines, tins: a meal, by the usual portion."""
    assert _ready(name, amount, category=category) == expected
    assert ready_of(_product(name, amount, category=category)).propose


@pytest.mark.parametrize(
    ("name", "amount", "category", "kind"),
    [
        ("Ehrmann Grand Dessert Schoko", 190, DAIRY, "dessert"),
        ("Dr. Oetker Paula Vanillepudding", 125, DAIRY, "dessert"),
        ("Müller Milch Reis Zimt", 200, DAIRY, "dessert"),
        ("Tiramisu", 500, "", "dessert"),
        ("Rote Grütze", 500, DAIRY, "dessert"),
        ("Landliebe Sahnejoghurt Erdbeere", 150, DAIRY, "dessert"),
        ("Magnum Mandel", 440, FROZEN, "dessert"),
        ("Cremissimo Vanille Eis", 900, FROZEN, "dessert"),
        ("Ehrmann Almighurt Erdbeere", 150, DAIRY, "snack"),
        ("Skyr Vanille", 450, DAIRY, "snack"),
        ("Fruchtzwerge", 300, DAIRY, "snack"),
        ("Wagner Piccolinis Salami", 270, FROZEN, "snack"),
        ("Kräuterbutter Baguette", 175, BREAD, "side"),
    ],
)
def test_desserts_and_snacks(name: str, amount: float, category: str, kind: str) -> None:
    """ "Artikel wie Joghurt sind Snacks oder Dessert, je nachdem welche"."""
    ready = ready_of(_product(name, amount, category=category))
    assert ready is not None and ready.kind == kind and ready.servings >= 1 and ready.propose


@pytest.mark.parametrize(
    ("name", "amount", "category"),
    [
        ("Pizzateig", 400, ""),
        ("Pizza Teig", 400, ""),
        ("Pizzasauce", 400, CANS),
        ("Mehl Type 405 für Pizza", 1000, SWEETS),
        ("Lasagne Platten", 500, ""),
        ("Käse für Lasagne", 200, ""),
        ("Pesto alla Genovese", 190, ""),
        ("Tomatensauce Bolognese", 400, CANS),
        ("Puddingpulver Vanille", 40, SWEETS),
        ("Milchreis", 500, "Nudeln, Reis & Getreide"),
        ("Rustikales Baguette", 250, BREAD),
        ("Salami", 100, "Käse & Aufschnitt"),
        ("Butter", 250, DAIRY),
        ("Spaghetti", 500, "Nudeln, Reis & Getreide"),
        ("Hundefutter Pizza-Snacks", 200, ""),
        ("Whiskas Terrine Alleinfuttermittel für Katzen", 85, ""),
        ("Eiswürfel", 2000, FROZEN),
    ],
)
def test_ingredients_are_no_food(name: str, amount: float, category: str) -> None:
    """Dough, sauces, rice, bread, pet food … are nothing to eat as they are."""
    assert ready_of(_product(name, amount, category=category)) is None


def test_plain_and_sweets_are_not_proposed() -> None:
    """A plain yoghurt is a snack and an ingredient, chocolate a snack: no recipe of their
    own."""
    for name, amount in (("Naturjoghurt 3,5 % Fett", 500), ("Milka Schokolade Alpenmilch", 100)):
        ready = ready_of(_product(name, amount))
        assert ready is not None and ready.kind == "snack" and not ready.propose
    assert dish_of("Naturjoghurt") is None and dish_of("Fruchtjoghurt Kirsche") == "joghurt"


def test_nonfood_and_drinks() -> None:
    """A pizza cutter is no food; a drink is a drink and never proposed."""
    assert ready_of(_product("Pizza Salami", 320, kind="nonfood")) is None
    assert ready_of(_product("Pizza Salami", 320, category="Haushalt & Reinigung")) is None
    cola = ready_of(_product("Cola", 1500, "ml", "Getränke", kind="drinks"))
    assert cola == Ready("drink", 6, "getraenk", False)


@pytest.mark.parametrize(
    ("name", "pack", "servings"),
    [
        ("Fruchtjoghurt 4 x 150 g", (600, "g"), 4),
        ("Fruchtjoghurt 4 x 150 g", None, 4),
        ("Fruchtjoghurt", (150, "g"), 1),
        ("Fruchtjoghurt", (500, "g"), 3),
        ("Fruchtjoghurt", (6, "Stück"), 6),
        ("Pizza Salami", (2, "kg"), 6),
        ("Pizza Salami", None, 1),
        ("Pizza Salami", (99, "Stück"), MAX_SERVINGS),
    ],
)
def test_servings_of_a_pack(name: str, pack: tuple[float, str] | None, servings: int) -> None:
    """Single cups and pieces count, else the usual portion; never none, never hundreds."""
    dish = dish_for(name)
    assert dish is not None and servings_for(dish, pack, name) == servings


def test_the_users_choice_wins() -> None:
    """ "Als Essen": the kind and the portions of the user, or "none"."""
    pizza = _product("Pizza Salami", 320, category=FROZEN)
    assert ready_of({**pizza, "eat": {"kind": EAT_NONE}}) is None
    assert ready_of({**pizza, "eat": {"kind": "snack", "servings": 4}}) == Ready(
        "snack", 4, "pizza", True
    )
    assert ready_of({**pizza, "eat": {"kind": "snack"}}).servings == 1
    butter = ready_of(_product("Butter", 250, eat={"kind": "side", "servings": 3}))
    assert butter == Ready("side", 3, "eigenes", True)
    for broken in (None, "meal", {}, {"kind": "lunch"}):
        assert ready_of({**pizza, "eat": broken}).kind == "meal"


def test_same_food() -> None:
    """The cause of the 0,49 € baguette: an ingredient is no answer to a ready dish."""
    assert not same_food("Baguette", "Dr. Oetker Bistro Baguette Salami")
    assert not same_food("Dr. Oetker Bistro Baguette Salami", "Rustikales Baguette")
    assert not same_food("Salami", "Ristorante Pizza Salami")
    assert not same_food("Milch", "Müller Milch Reis Zimt")
    assert same_food("Pizza Salami", "Ristorante Pizza Speciale")
    assert same_food("Joghurt", "Naturjoghurt 3,5 %")
    assert same_food("Butter", "Deutsche Markenbutter")


def test_rough_price() -> None:
    """Nothing is free only because nobody knows its price."""
    for name in ("Grand Dessert", "Bistro Baguette Salami", "Drachenfrucht", "Irgendwas", ""):
        entry = rough_entry(name)
        assert entry["price"] > 0 and entry["amount"] > 0 and entry["unit"] in ("g", "ml")


@pytest.mark.parametrize(
    ("ingredient", "product"),
    [
        ("Erbsen", "Knallerbsen"),
        ("Schälerbsen", "Knallerbsen"),
        ("Lauch", "Schlauch-/ 2-in-1-Wärmflasche"),
        ("Honig", "Honigpomelo"),
        ("Zitrone", "Volvic Tee Zitrone 1,5l"),
        ("Orange", "Fanta Orange 1,25 l"),
        ("Ingwer", "Schokolade 125 g, Ingwer-Limette"),
        ("Knoblauch", "Baguette 175 g, Knoblauch"),
        ("Knoblauch", "Geflügel-Fleischwurst mit Knoblauch 400g"),
        ("Tomaten", "Tomaten Ketchup"),
        ("Zucchini", "Knorr Fix Zucchini-Orzo Pfanne 46g"),
        ("Paprika", "Fusion Peanuts Paprika Flamed Style"),
        ("Parmesan", "Parmesan Dressing 200ml"),
        ("Salatgurke", "Gemüsevariationen 185 g, Wurstsalatgurke"),
        ("Apfel", "Apfelmus"),
        ("Kartoffeln", "Kartoffelpüree"),
    ],
)
def test_a_product_named_after_an_ingredient_is_not_the_ingredient(
    ingredient: str, product: str
) -> None:
    """What only tastes of something (or merely sounds like it) never prices it."""
    assert only_tastes_of(ingredient, product)
    assert not same_food(ingredient, product)


@pytest.mark.parametrize(
    ("ingredient", "product"),
    [
        ("Erbsen", "Erbsen extra fein"),
        ("Erbsen", "Iglo Junge Erbsen"),
        ("Lauch", "Lauchstangen"),
        ("Honig", "Langnese Bienenhonig"),
        ("Zitronensaft", "Zitronen Direktsaft"),
        ("Zitronen", "Bio Zitronen 500 g"),
        ("Orangensaft", "Hohes C Orange"),
        ("Pfefferminztee", "Teekanne Pfefferminze"),
        ("Knoblauch", "Knoblauchknolle"),
        ("Paprika", "Paprikaschoten rot"),
        ("Paprikapulver", "Paprika edelsüß"),
        ("Kräuter der Provence", "Kräuter der Provence getrocknet"),
        ("Tomatenketchup", "Gewürz-Ketchup"),
        ("Salatdressing", "Joghurt Dressing"),
        ("Tomatensauce", "Barilla Sauce Basilico"),
        ("Salat", "Eisbergsalat"),
        ("Kürbis", "Butternutkürbis"),
        ("Toast", "Toastbrot"),
        ("Gouda", "Goudakäse"),
        ("Muskat", "Muskatnuss"),
        ("Tortellini", "Tortellini Käse"),
    ],
)
def test_the_ingredient_itself_stays_the_ingredient(ingredient: str, product: str) -> None:
    """The rule must not cost an ingredient its real offers."""
    assert not only_tastes_of(ingredient, product)
    assert same_food(ingredient, product)


@pytest.mark.parametrize(
    ("product", "expected"),
    [
        # a receipt line or an own article without a size is stored as "1 Stück"
        (_product("Gustavo Pizza Salami", 1, "Stück"), ("meal", 1)),
        (_product("Pizza Salami", 1, "Stück", description="je Stück"), ("snack", 1)),
        # raw meat is an ingredient however it is spelled, a dish in its sauce is none
        (_product("Puten-Geschnetzeltes", 400), None),
        (_product("Hähnchen Geschnetzeltes", 400), None),
        (_product("Zürcher Geschnetzeltes mit Rösti", 450), ("meal", 2)),
        # filled pasta, rice, cheese and bread for a dish are ingredients
        (_product("Tortellini mit Ricotta & Spinat", 500), None),
        (_product("Maultaschen mit Fleischfüllung", 360), None),
        (_product("Paella-Reis", 500), None),
        (_product("Pizza-Käse gerieben", 200), None),
        (_product("Döner Brot", 400), None),
        (_product("Fix Lasagne", 38), None),
        (_product("5 Minuten Terrine Kartoffelbrei", 53), ("meal", 1)),
        # single pieces are no portions, single cups are
        (_product("Fischstäbchen 15x30g", 450), ("meal", 3)),
        (_product("Chicken Nuggets 20x25g", 500), ("meal", 3)),
        (_product("Fruchtjoghurt Kirsch 4x115g", 460), ("snack", 4)),
        # frozen sides
        (_product("Wellenschnitt Pommes", 750, category=FROZEN), ("side", 4)),
        (_product("Rahm-Spinat", 450, category=FROZEN), ("side", 2)),
        (_product("Pilz-Pfanne", 480, category=FROZEN), ("meal", 2)),
        (_product("Vanille Hörnchen", 720, "ml", FROZEN), ("dessert", 6)),
    ],
)
def test_the_traps_of_real_names(product: dict[str, Any], expected: tuple[str, int] | None) -> None:
    """Names the first rules took for the wrong thing."""
    ready = ready_of(product)
    assert (ready and (ready.kind, ready.servings)) == expected


def test_a_side_is_an_ingredient_too_and_no_proposal() -> None:
    """Fries are ready to eat, but a recipe can ask for them."""
    fries = ready_of(_product("Pommes frites", 750, category=FROZEN))
    assert fries is not None and not fries.propose
    assert dish_of("Pommes frites") is None
    assert same_food("Pommes", "Wellenschnitt Pommes")


@pytest.mark.parametrize(
    ("name", "product", "fits"),
    [
        ("Putengeschnetzeltes", "Puten-Geschnetzeltes", True),
        ("Geschnetzeltes", "Schweine-Geschnetzeltes", True),
        ("Tortellini", "Tortellini mit Ricotta & Spinat", True),
        ("Maultaschen", "Maultaschen mit Fleischfüllung", True),
        ("Griechischer Joghurt", "Sahnejoghurt nach griechischer Art", True),
        ("Joghurt", "Rahmjoghurt", False),
        ("Kräuterbutterbaguette", "Kräuterbutter-Baguette", True),
        ("Ravioli", "Ravioli in Tomatensauce", True),
        ("Geriebener Käse", "Pizza-Käse gerieben", True),
        # keys of ingredients (singular) as the shopping list asks
        ("fish chip", "Fish & Chips", True),
        ("instantnudel", "Instantnudeln Huhn", True),
        ("profiterole", "Profiteroles", True),
        ("schokoladenei", "Schokoladeneis", True),
        ("mini pizze", "Mini-Pizzen", True),
    ],
)
def test_same_food_with_other_spellings(name: str, product: str, fits: bool) -> None:
    """A hyphen or the singular of a key changes nothing."""
    assert same_food(name, product) is fits


@pytest.mark.parametrize(
    "name",
    [
        "Bitburger Premium Pils 20x0,5",
        "Del Monte Ananas Scheiben",
        "Coburger Kernschinken",
        "Oldenburger Gouda",
        "Limburger",
        "Berliner Landbrot",
        "Berliner Pilsner",
        "Monte Santo Olivenöl",
        "Rinderhackfleisch Burger Style",
        "Burger Buns",
        "Wraps mit Leinsamen",
        "Snack Karotten",
        "Minigurken Snack",
    ],
)
def test_places_and_brands_are_no_dish(name: str) -> None:
    """ "Bitburger" is no burger, "Berliner Landbrot" no doughnut."""
    assert ready_of(_product(name, 400)) is None


@pytest.mark.parametrize(
    "name", ["Hamburger", "Cheeseburger", "Berliner", "Zott Monte", "Monte Drink"]
)
def test_the_real_ones_still_are(name: str) -> None:
    assert ready_of(_product(name, 200)) is not None


@pytest.mark.parametrize("name", ["Gnocchi", "Penne"])
def test_or_frozen_in_the_description_is_no_frozen_dish(name: str) -> None:
    """Leaflets write "gekühlt oder tiefgefroren" about the plain ingredient."""
    assert ready_of(_product(name, 500, description="gekühlt oder tiefgefroren")) is None
    assert same_food(name, name + " frisch", "oder tiefgefroren")


def test_skyr_of_several_sorts_is_skyr() -> None:
    """Like "Joghurt, versch. Sorten"."""
    assert same_food("Skyr", "Arla Skyr", "versch. Sorten")
