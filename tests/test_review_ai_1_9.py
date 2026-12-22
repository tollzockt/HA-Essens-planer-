"""Findings of the review of 1.9.0 about the AI and the variants: allergens and diets in names
and steps, unknown food, malformed answers, impossible amounts, rule variants, and what
leaves the house."""

from __future__ import annotations

from datetime import timedelta
import json
import logging
import random
from typing import Any

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import (
    ai,
    ai_recipes as air,
    inventory,
    occasions,
    people,
    profile as prof,
    variants as var,
)
from custom_components.essensplaner.const import DOMAIN
from custom_components.essensplaner.ingredients import (
    format_ingredient,
    normalize_ingredient,
    parse_ingredient,
)
from custom_components.essensplaner.manager import EssensplanerManager
from custom_components.essensplaner.products import save_manual

from .test_creative_1_9 import DINNER, GOOD, SECOND, TODAY, _by_name, _use, _with_ai

# the 13 starter recipes whose allergens the longer word tables of 1.9.0 changed: every other
# one keeps what it had. Lard is no malt, granola are oats, a cheese pizza has milk …
STARTER_ALLERGENS = {
    "Rinderrouladen mit Rotkohl": ("gluten", False),
    "Leberkäse mit Spiegelei und Kartoffelsalat": ("gluten", False),
    "Szegediner Gulasch": ("gluten", False),
    "Bratwurst mit Sauerkraut und Kartoffelpüree": ("gluten", False),
    "Bauernfrühstück": ("gluten", False),
    "Joghurt-Bowl mit Früchten und Granola": ("gluten", True),
    "Bami Goreng (Tiefkühl)": ("gluten", True),
    "Schlemmerfilet Bordelaise mit Reis": ("gluten", True),
    "Tiefkühlpizza Salami": ("laktose", True),
    "Tiefkühlpizza Margherita": ("laktose", True),
    "TK-Flammkuchen Elsässer Art": ("laktose", True),
    "Gnocchi mit Pesto und Kirschtomaten": ("nuesse", True),
    "Schupfnudeln mit Sauerkraut": ("ei", True),
}


def _profile(diet: str = "alles", *allergies: str) -> prof.Profile:
    return prof.Profile(diet=diet, allergies=frozenset(allergies))


def _allergens(name: str) -> set[str]:
    return set(prof.recipe_allergens({"ingredients": [{"name": name}]}))


def _diet(name: str) -> str:
    return prof.recipe_diet({"ingredients": [{"name": name}]})


def _food(name: str) -> var.Food:
    return next(food for food in var.FOODS if food.name == name)


def _only(manager: EssensplanerManager, *names: str) -> None:
    """A recipe book of nothing but these dishes."""
    manager.recipes = {r["id"]: r for r in manager.recipes.values() if r["name"] in names}
    assert len(manager.recipes) == len(names)


def _dish(manager: EssensplanerManager, name: str, *lines: str, **data: Any) -> dict[str, Any]:
    return manager.add_recipe(
        {
            "name": name,
            "servings": 2,
            "ingredients": list(lines),
            "steps": ["Alles braten."],
            "tags": ["Hauptgericht"],
            **data,
        }
    )


def _stock(manager: EssensplanerManager, text: str, days: int = 1) -> dict[str, Any]:
    return inventory.add(manager, text, best_before=(TODAY + timedelta(days=days)).isoformat())


def _propose(manager: EssensplanerManager, count: int = 9) -> list[dict[str, Any]]:
    return var.propose(manager, TODAY, 7, [DINNER], count=count, rng=random.Random(1))


def _check(manager: EssensplanerManager, **changes: Any) -> tuple[dict[str, Any] | None, str]:
    return air.check_draft(manager, {**GOOD, **changes}, set(), [DINNER])


# ----------------------------------------------------------------------------------
# A. The word tables
# ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("allergen", "names"),
    [
        (
            "gluten",
            "Weizenmehl|Pappardelle|Orecchiette|Bucatini|Farfalle|Orzo|Udon|Ramen|Soba|Naan|Yufka"
            "|Filoteig|Pita|Pitas|Pide|Focaccia|Bagel|Ciabatta|Burger Buns|Wraps|Panko|Croûtons"
            "|Couscous|Bulgur|Graupen|Grünkern|Haferflocken|Seitan|Malzbier|Sojasoße|Hoisinsoße"
            "|Löffelbiskuits|Semmelknödel|Gyoza|Börek|Maultaschen|Lasagneplatten|Veggie-Hack"
            "|veganes Schnitzel|Lahmacun|Mehlschwitze|Fischstäbchen",
        ),
        (
            "laktose",
            "Milch|Saure Sahne|Crème fraîche|Skyr|Ayran|Lassi|Labneh|Paneer|Manchego|Gruyère"
            "|Greyerzer|Appenzeller|Tilsiter|Provolone|Scamorza|Comté|Brie|Feta|Halloumi|Burrata"
            "|Butterschmalz|Ghee|Tzatziki|Béchamelsoße|Milchschokolade|Nutella|Panna Cotta"
            "|Scheibletten|Topfen|Cremefine|Kinderschokolade",
        ),
        (
            "ei",
            "Eier|Eiweiß|Eiweiße|Eigelbe|Eischnee|Eiklar|Rührei|Mayonnaise|Aioli|Remoulade"
            "|Spätzle|Meringue|Baiser|Makronen|Amaretti|Biskuit|Tiramisu|Omelett",
        ),
        (
            "nuesse",
            "Mandelmus|Cashewkerne|Pistazien|Dukkah|Nutella|Nuss-Nougat-Creme|Amaretti|Marzipan"
            "|Pesto|Krokant|Macadamia|Studentenfutter|Baklava",
        ),
        ("erdnuesse", "Erdnüsse|Erdnussbutter|Satay-Soße|Satésauce|Erdnussflips"),
        (
            "fisch",
            "Lachs|Aal|Räucheraal|Saibling|Matjes|Sardellen|Anchovis|Dashi|Bonitoflocken"
            "|Worcestersauce|Worcestershiresauce|Fischsauce|Kaviar|Surimi|Skrei",
        ),
        (
            "krebstiere",
            "Garnelen|Krabben|Meeresfrüchte|Muscheln|Miesmuscheln|Austern|Austernsauce"
            "|Tintenfisch|Tintenfischringe|Oktopus|Pulpo|Calamari|Sepia|Frutti di Mare|Surimi",
        ),
        (
            "soja",
            "Tofu|Sojasoße|Edamame|Miso|Tempeh|Tamari|Sojahack|Veggie-Hack|veganes Hack"
            "|veganes Schnitzel|vegane Bratwurst|vegetarische Würstchen",
        ),
        ("sellerie", "Knollensellerie|Staudensellerie|Selleriesalz|Suppengrün"),
        ("senf", "Senf|Dijonsenf|Senfkörner"),
        ("sesam", "Tahin|Hummus|Dukkah|Za'atar|Halva|Gomasio"),
    ],
)
def test_allergens_of_common_food(allergen: str, names: str) -> None:
    """Food of a German supermarket, per allergen."""
    assert [n for n in names.split("|") if allergen not in _allergens(n)] == []


@pytest.mark.parametrize(
    ("allergen", "names"),
    [
        (
            "gluten",
            "Butterschmalz|Schweineschmalz|Reisnudeln|Glasnudeln|Buchweizenmehl|Maismehl|Polenta"
            "|glutenfreie Nudeln|Linsennudeln|Mais-Tortillas|Pizzagewürz|Reispapier|Pitahaya",
        ),
        (
            "laktose",
            "Kokosmilch|Hafersahne|laktosefreie Sahne|Erdnussbutter|Kakaobutter|Butternusskürbis"
            "|vegane Butter|Leberkäse|Butterbohnen|Zartbitterschokolade|Milchreis",
        ),
        ("ei", "Eis|Eisbergsalat|Reis|Eistee|Weißbrot|Weizeneiweiß|Ei-Ersatz|Feigen"),
        ("nuesse", "Muskatnuss|Kokosnuss|Erdnüsse|Butternusskürbis|Nussschinken|Pinienkerne"),
        ("erdnuesse", "Haselnüsse|Erdbeeren|Salat"),
        ("fisch", "Lachsschinken|Tintenfisch|Petersilie, frisch|Saal|Tonkabohne"),
        ("krebstiere", "Austernpilze|Austernseitlinge|Muschelnudeln|Kresse"),
        ("soja", "Kokosmilch|Seitan|Bohnen"),
        ("sesam", "Leinsamen|Mohn"),
    ],
)
def test_what_only_sounds_like_an_allergen(allergen: str, names: str) -> None:
    """Parts of words: "Butterschmalz" is no malt, an "Austernpilz" no oyster."""
    assert [n for n in names.split("|") if allergen in _allergens(n)] == []


@pytest.mark.parametrize(
    ("diet", "names"),
    [
        (
            "fleisch",
            "Cabanossi|Krakauer|Merguez|Nduja|Guanciale|Sucuk|Entrecôte|Schmalz|Schweineschmalz"
            "|Bresaola|Coppa|Tatar|Kebab|Döner|Leberkäse|Mett|Ente|Entenbrust|Rehrücken|Pancetta"
            "|Chorizo|Landjäger|Gelatine|Rinderbrühe|Hühnerfrikassee|Cevapcici|Salsiccia",
        ),
        (
            "pescetarisch",
            "Aal|Saibling|Austern|Austernsauce|Dashi|Bonitoflocken|Worcestersauce|Meeresfrüchte"
            "|Muscheln|Calamari|Oktopus|Garnelen|Fischsauce|Kaviar",
        ),
        (
            "vegetarisch",
            "Butterschmalz|Manchego|Gruyère|Eiweiße|Eischnee|Honig|Mayonnaise|Paneer|Ayran",
        ),
        (
            "vegan",
            "Polenta|Saal|Fruchtfleisch|Fleischtomaten|Räuchertofu|veganes Hack|Austernpilze"
            "|Hafersahne|Gemüsebrühe|gehackte Tomaten|Kürbiskerne|Nierenbohnen",
        ),
    ],
)
def test_diet_of_common_food(diet: str, names: str) -> None:
    """Meat, fish, animal products – and what only sounds like them."""
    assert {n: _diet(n) for n in names.split("|") if _diet(n) != diet} == {}


async def test_the_starter_recipes_keep_their_diet(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The longer tables do not make the household's own recipes unusable."""
    manager = setup_integration.runtime_data
    for name, (allergen, there) in STARTER_ALLERGENS.items():
        found = prof.recipe_allergens(_by_name(manager, name))
        assert (allergen in found) is there, name
    for recipe in manager.recipes.values():
        tags = {t.lower() for t in recipe["tags"]}
        if tags & {"vegan", "vegetarisch"}:
            assert prof.recipe_diet(recipe) in ("vegan", "vegetarisch"), recipe["name"]


# ----------------------------------------------------------------------------------
# B. Name and steps of an AI recipe
# ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hit", "profile", "name", "ingredients", "steps"),
    [
        # something nobody listed
        (
            True,
            ("vegetarisch", "nuesse", "erdnuesse"),
            "Nudeln",
            ["200 g Nudeln"],
            ["Mit gehackten Erdnüssen und Cashewkernen bestreuen, mit Speck servieren."],
        ),
        (True, ("vegetarisch",), "Erdnuss-Nudeln mit Speck", ["200 g Nudeln"], ["Kochen."]),
        (True, ("vegetarisch",), "Eintopf", ["3 Karotten"], ["Das Gehackte anbraten."]),
        (True, ("vegetarisch",), "Eintopf", ["3 Karotten"], ["Gewürze zum Gehackten geben."]),
        (False, ("vegetarisch",), "Eintopf", ["3 Karotten"], ["Das gehackte Basilikum zugeben."]),
        (True, ("vegetarisch",), "Eintopf", ["3 Karotten"], ["Ohne Fett den Speck auslassen."]),
        (True, ("alles", "gluten"), "Pfanne", ["300 g Reisnudeln"], ["Mit Baguette servieren."]),
        (True, ("alles", "ei"), "Pfanne", ["2 EL Mehl"], ["Zwei Eier unterrühren."]),
        (True, ("alles", "krebstiere"), "Reis", ["200 g Reis"], ["Muscheln putzen."]),
        (True, ("alles", "nuesse"), "Püree", ["1 Prise Muskatnuss"], ["Nüsse rösten."]),
        (True, ("vegan",), "Curry", ["400 ml Kokosmilch"], ["Mit Honig süßen."]),
        (True, ("pescetarisch",), "Pfanne", ["200 g Lachs"], ["Mit Hähnchen anrichten."]),
        # one ingredient is free of it, another thing is not
        (
            True,
            ("alles", "laktose"),
            "Nudeln",
            ["200 ml laktosefreie Sahne"],
            ["Die Sahne angießen.", "Mit Butter verfeinern."],
        ),
        # the word is a part of an ingredient that is free of it
        (False, ("alles", "laktose"), "Nudeln in Sahnesoße", ["200 ml Hafersahne"], ["Sahne zu."]),
        (False, ("alles", "laktose"), "Nudeln", ["200 ml laktosefreie Sahne"], ["Die Sahne zu."]),
        (False, ("vegetarisch",), "Chili", ["300 g veganes Hack"], ["Das Hack braten."]),
        (
            False,
            ("alles", "gluten"),
            "Nudelauflauf",
            ["300 g glutenfreie Nudeln"],
            ["Die Nudeln kochen, etwas Nudelwasser aufheben."],
        ),
        (False, ("vegan",), "Kokos-Curry", ["400 ml Kokosmilch"], ["Die Milch angießen."]),
        # words that only look like it
        (
            False,
            ("vegetarisch", "nuesse"),
            "Eintopf",
            ["3 Karotten", "1 Prise Muskatnuss"],
            ["Zwiebeln hacken.", "Gehackte Petersilie und Muskatnuss zugeben, ein Genuss."],
        ),
        (False, ("vegetarisch",), "Eintopf", ["3 Karotten"], ["Ohne Speck schmeckt es auch."]),
    ],
)
def test_text_conflicts(
    hit: bool, profile: tuple[str, ...], name: str, ingredients: list[str], steps: list[str]
) -> None:
    """A word in the name or a step counts unless an ingredient explains it."""
    recipe = {
        "name": name,
        "ingredients": [parse_ingredient(line) for line in ingredients],
        "steps": steps,
    }
    assert bool(prof.text_conflicts(recipe, _profile(*profile))) is hit


async def test_name_and_steps_are_checked(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The dish of the review: a clean list, nuts and bacon in the steps."""
    manager = await _use(
        hass, setup_integration, allergies=["nuesse", "erdnuesse"], diet="vegetarisch"
    )
    assert _check(manager)[0] is not None
    nuts = "Mit gehackten Erdnüssen und Cashewkernen bestreuen, mit knusprigem Speck servieren."
    for changes in ({"steps": [*GOOD["steps"], nuts]}, {"name": "Erdnuss-Nudeln mit Speck"}):
        draft, why = _check(manager, **changes)
        assert draft is None and why == "nennt etwas, das jemand von euch nicht isst"


async def test_steps_are_checked_for_every_person(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The allergy of one person who eats along counts for the text, too."""
    manager = setup_integration.runtime_data
    steps = [*GOOD["steps"], "Mit Walnüssen bestreuen."]
    assert _check(manager, steps=steps)[0] is not None
    pid = people.add_person(manager, "Sam Testmann")
    people.save_person(manager, pid, {"allergies": ["nuesse"], "eats_along": True}, None)
    assert _check(manager, steps=steps)[0] is None and _check(manager)[0] is not None


# ----------------------------------------------------------------------------------
# C. Diet tags only for what is known
# ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "tag"),
    [
        ("1 Zucchini", "vegan"),
        ("50 g Butter", "vegetarisch"),
        ("200 g Speck", None),
        ("200 g Cabanossi", None),
        ("2 EL Austernsauce", None),
        ("150 g Zauberkugeln", None),  # nobody knows what that is
        ("2 EL Currypaste", None),  # often with shrimps
        ("1 Pck. Fix für Nudeln", None),
    ],
)
async def test_diet_tag_needs_known_food(
    hass: HomeAssistant, setup_integration: MockConfigEntry, extra: str, tag: str | None
) -> None:
    """vegan / vegetarisch only when every ingredient is known to be it."""
    manager = setup_integration.runtime_data
    lines = [*GOOD["ingredients"], extra]
    draft, why = _check(manager, ingredients=lines)
    assert draft is not None, why
    assert [t for t in draft["tags"] if t in ("vegan", "vegetarisch")] == ([tag] if tag else [])
    # a household without meat gets nothing it cannot be sure of
    manager = await _use(hass, setup_integration, diet="vegetarisch")
    assert (_check(manager, ingredients=lines)[0] is not None) is (tag is not None)


async def test_a_rule_variant_gets_no_new_diet_tag(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Lentils instead of mince leave the Cabanossi in the pot."""
    manager = setup_integration.runtime_data
    manager.recipes.clear()
    _dish(manager, "Kartoffel-Topf", "200 g Hackfleisch", "2 Cabanossi", "200 g Kartoffeln")
    _dish(manager, "Zwiebel-Topf", "200 g Hackfleisch", "2 Zwiebeln", "200 g Kartoffeln")
    _stock(manager, "500 g Linsen")
    drafts = _propose(manager)
    assert len(drafts) == 2
    assert all(not {"vegan", "vegetarisch"} & set(d["tags"]) for d in drafts)
    manager = await _use(hass, setup_integration, diet="vegetarisch")
    assert [d["name"] for d in _propose(manager)] == ["Zwiebel-Topf mit Linsen statt Hackfleisch"]


@pytest.mark.parametrize(
    ("name", "tags", "old", "new", "expected"),
    [
        ("Bunter Topf", ["vegetarisch"], "Linsen", "Hackfleisch", []),
        ("Bunter Topf", ["vegan", "Eintopf"], "Linsen", "Veggie-Hack", ["Eintopf"]),
        ("Bunter Topf", ["vegetarisch"], "Lauch", "Zucchini", ["vegetarisch"]),
        ("Veganer Topf", ["vegan"], "Linsen", "Hackfleisch", None),
        ("Glutenfreier Topf", [], "Reis", "Couscous", None),
        ("Bunter Topf", ["glutenfrei", "Laktosefrei", "nussfrei"], "Reis", "Couscous", []),
        ("Bunter Topf", ["alkoholfrei"], "Reis", "Couscous", ["alkoholfrei"]),
    ],
)
async def test_tags_of_a_rule_variant(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    name: str,
    tags: list[str],
    old: str,
    new: str,
    expected: list[str] | None,
) -> None:
    """What the base says about itself holds only as long as the new food fits."""
    manager = setup_integration.runtime_data
    base = _dish(manager, name, f"200 g {old}", "2 Zwiebeln", "300 g Karotten", tags=tags)
    swap = var.Swap(base, 0, _food(old), _food(new), "Test", 1.0, "mince")
    draft = var._variant(manager, swap, set())
    if expected is None:
        assert draft is None
        return
    assert draft is not None
    kept = [t for t in draft["tags"] if t in {*tags, "vegan", "vegetarisch"}]
    assert kept == expected


# ----------------------------------------------------------------------------------
# D. Allergens the AI names
# ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("allergy", "ingredient", "named"),
    [
        ("krebstiere", "300 g Meeresfrüchte (TK)", ["Meeresfrüchte"]),
        ("krebstiere", "200 g Muscheln", ["Muscheln"]),
        ("nuesse", "50 g Dukkah", ["Cashew", "Pistazien"]),
        ("laktose", "150 g Manchego", ["Käse"]),
        ("ei", "3 Eiweiße", ["Eiweiß"]),
        ("fisch", "1 TL Dashi", ["Bonito"]),
        # what only the AI says
        ("nuesse", "50 g Streusel", ["Pekannuss"]),
        ("laktose", "50 g Streusel", ["enthält Käse"]),
        ("sesam", "50 g Streusel", ["Tahin"]),
        ("krebstiere", "50 g Streusel", ["Weichtiere"]),
        # what nobody names
        ("krebstiere", "2 EL rote Curry-Paste", []),
        ("soja", "200 g Veggie-Hack", []),
        ("gluten", "4 Pitas", []),
    ],
)
async def test_named_allergens(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    allergy: str,
    ingredient: str,
    named: list[str],
) -> None:
    """An allergen the AI names – or an ingredient has – drops the dish."""
    manager = await _use(hass, setup_integration, allergies=[allergy])
    lines = ["250 g Reis", "2 Paprika", "200 ml Kokosmilch", "1 Zwiebel"]
    steps = ["Alles schneiden.", "Alles kochen."]
    plain = {"name": "Bunte Reispfanne", "ingredients": lines, "steps": steps, "allergens": []}
    draft, why = _check(manager, **plain)
    assert draft is not None, why
    draft, why = _check(
        manager, **{**plain, "ingredients": [*lines, ingredient], "allergens": named}
    )
    assert draft is None
    assert why.startswith(("enthält ein Allergen von euch", "passt nicht zu eurem Profil: ⚠️"))


async def test_unknown_allergens_are_shown(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """What nothing maps is shown before cooking – short and without markup."""
    named = ["Lupine", "<b>Kiwi</b>", "x" * 500, "keine", {"a": 1}]
    manager = setup_integration.runtime_data
    draft, _why = _check(manager, allergens=named)
    assert draft is not None and "KI nennt" not in str(draft["trial"].get("check"))
    manager = await _use(hass, setup_integration, allergies=["nuesse"])
    draft, why = _check(manager, allergens=named)
    assert draft is not None, why
    hint = draft["trial"]["check"]
    assert hint.startswith("⚠️ Bitte Zutaten auf Allergene prüfen – die KI nennt: Lupine")
    assert "<" not in hint and "keine" not in hint and len(hint) <= 180


# ----------------------------------------------------------------------------------
# E. Malformed answers
# ----------------------------------------------------------------------------------

HUGE = 10**400
BAD_VALUES: list[Any] = [
    None,
    True,
    0,
    -1,
    1e999,
    -1e999,
    float("nan"),
    HUGE,
    "1e999",
    "²",
    "x" * 200000,
    [],
    {},
    [None],
    [[]],
    [1e999],
    ["x"] * 1000,
    [{"name": "Mehl", "amount": 1e999, "unit": "g"}] * 4,
    [{"name": "Mehl", "amount": HUGE, "unit": "g"}] * 4,
    [{"name": "Mehl", "amount": [1], "unit": "g"}] * 4,
    [{"name": "Mehl", "amount": 100, "unit": ["g"]}] * 4,
    [{"name": ["a"], "amount": 100, "unit": "g"}] * 4,
    [{"name": "Mehl", "amount": 100, "unit": "g", "note": {"a": 1}}] * 4,
    [
        {"name": "Mehl" * 50000, "amount": 100, "unit": "g"},
        {"name": "Reis", "amount": 100, "unit": "g"},
        {"name": "Zucker", "amount": 5, "unit": "g", "note": "n" * 100000},
    ],
]


@pytest.mark.parametrize(
    "key",
    [
        "name",
        "description",
        "servings",
        "prep_time",
        "cook_time",
        "tags",
        "ingredients",
        "steps",
        "allergens",
        "reason",
    ],
)
async def test_any_value_is_survived(
    hass: HomeAssistant, setup_integration: MockConfigEntry, key: str
) -> None:
    """Every field with every wrong value: dropped or cut – never an error, never huge."""
    manager = setup_integration.runtime_data
    for value in BAD_VALUES:
        draft, _why = _check(manager, **{key: value})
        if draft is not None:
            assert len(json.dumps(draft, allow_nan=False)) < 8000, repr(value)[:60]
            assert all(len(i["name"]) <= air.INGREDIENT_MAX for i in draft["ingredients"])


@pytest.mark.parametrize(
    "changes",
    [
        {"servings": 1e999},
        {"ingredients": [{"name": "Reis", "amount": 200, "unit": ["g"]}, *GOOD["ingredients"]]},
        {"ingredients": [{"name": "Reis", "amount": HUGE, "unit": "g"}, *GOOD["ingredients"]]},
        {"steps": 5, "name": None},
    ],
)
async def test_one_bad_recipe_does_not_spoil_the_answer(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    hass_ws_client: Any,
    changes: dict[str, Any],
) -> None:
    """The good one of the answer is stored, whatever the other one looks like."""
    bad = {**SECOND, "name": "Kaputter Topf", **changes}
    manager, _calls = await _with_ai(hass, setup_integration, {"recipes": [bad, GOOD]})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/recipe_invent"})
    answer = await client.receive_json()
    assert answer["success"], answer
    names = [r["name"] for r in manager.trial_recipes.values()]
    assert "Paprika-Kokos-Nudeln" in names


async def test_an_error_in_a_check_is_logged_without_content(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A recipe that breaks a check is dropped; the log does not tell what was in it."""
    manager = setup_integration.runtime_data

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("Paprika-Kokos-Nudeln")

    monkeypatch.setattr(air, "amounts_problem", broken)
    with caplog.at_level(logging.DEBUG):
        assert _check(manager) == (None, "unlesbar")
    assert "RuntimeError" in caplog.text and "Paprika" not in caplog.text


# ----------------------------------------------------------------------------------
# F. Impossible amounts
# ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "fine"),
    [
        ("1 kg Butter", False),
        ("300 g Schweineschmalz", False),
        ("1 kg Zucker", False),
        ("500 g Honig", False),
        ("300 ml Ahornsirup", False),
        ("500 ml Sojasoße", False),
        ("200 ml Fischsauce", False),
        ("1 l Essig", False),
        ("300 ml Balsamico", False),
        ("200 g Natron", False),
        ("50 g Backpulver", False),
        ("100 g Cayennepfeffer", False),
        ("200 g Muskatnuss", False),
        ("50 g getrockneter Oregano", False),
        ("10 EL Zimt", False),
        ("1 kg Meersalz", False),
        ("200 g Jodsalz", False),
        ("100 g Salzflocken", False),
        ("4 Packungen Hackfleisch", False),
        ("100 g Butter", True),
        ("50 g Zucker", True),
        ("2 EL Honig", True),
        ("3 EL Sojasoße", True),
        ("2 EL Essig", True),
        ("1 TL Backpulver", True),
        ("2 TL Paprikapulver", True),
        ("1 TL Meersalz", True),
        ("1 Bund Petersilie", True),
        ("1 Packung Hackfleisch", True),
    ],
)
def test_amounts_for_two(line: str, fine: bool) -> None:
    """What nobody cooks for two."""
    ingredients = [normalize_ingredient(i) for i in (line, "300 g Karotten", "200 g Reis")]
    recipe = {"name": "Topf", "servings": 2, "ingredients": ingredients}
    assert (not air.amounts_problem(recipe)) is fine


async def test_the_starter_recipes_have_possible_amounts(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """No starter recipe is refused for too much of something."""
    manager = setup_integration.runtime_data
    assert len(manager.recipes) > 150
    problems = {
        r["name"]: why for r in manager.recipes.values() if (why := air.amounts_problem(r, True))
    }
    assert problems == {}


# ----------------------------------------------------------------------------------
# G. Variants by rules
# ----------------------------------------------------------------------------------


async def test_the_name_in_the_stock_counts(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """ "Sojahack" becomes "Veggie-Hack" in the dish and stays soy."""
    manager = setup_integration.runtime_data
    _only(manager, "Spaghetti Bolognese")
    _stock(manager, "500 g Sojahack")
    assert [d["name"] for d in _propose(manager)] == [
        "Spaghetti Bolognese mit Veggie-Hack statt Hackfleisch"
    ]
    manager = await _use(hass, setup_integration, allergies=["soja"])
    assert _propose(manager) == []


async def test_what_only_the_stock_knows(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """An allergen that is only in the name of the stock item stops the variant, too."""
    manager = await _use(hass, setup_integration, allergies=["sesam"])
    base = _dish(manager, "Bunter Topf", "200 g Lauch", "300 g Karotten", "200 g Reis")
    args = (base, 0, _food("Lauch"), _food("Zucchini"), "Test", 1.0, "pan")
    assert var._variant(manager, var.Swap(*args), set()) is not None
    assert var._variant(manager, var.Swap(*args, ("Zucchini mit Sesam",)), set()) is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("400 g Linsen (Dose)", "250 g Hackfleisch"),
        ("1 Dose Linsen (400 g)", "250 g Hackfleisch"),
        ("2 Dosen Linsen (je 400 g)", "475 g Hackfleisch"),
        ("400 g Linsen (gekocht)", "400 g Hackfleisch"),
        ("240 g Linsen (Dose, abgetropft)", "250 g Hackfleisch"),
        ("160 g Linsen", "400 g Hackfleisch"),
        ("160 g rote Linsen", "400 g Hackfleisch"),
    ],
)
def test_cooked_lentils_are_not_dry(line: str, expected: str) -> None:
    """A can of lentils replaces less mince than the same weight of dry ones."""
    made = var._new_line(normalize_ingredient(line), _food("Linsen"), _food("Hackfleisch"))
    assert made is not None and format_ingredient(made) == expected


async def test_a_can_of_lentils_becomes_a_pack_of_mince(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The two dishes of the review: not 1 kg and not 875 g."""
    manager = setup_integration.runtime_data
    manager.recipes.clear()
    for name, line in (("Eintopf", "1 Glas Linsen"), ("Topf", "400 g Linsen (Dose)")):
        _dish(manager, f"Orientalischer {name}", line, "400 g Tomaten", "1 Zwiebel", servings=4)
    _stock(manager, "500 g Hackfleisch")
    drafts = _propose(manager)
    assert len(drafts) == 2
    for draft in drafts:
        assert 150 <= draft["ingredients"][0]["amount"] <= 300


async def test_a_kept_variant_is_not_varied_again(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """No "Bami Goreng mit Karotten statt Karotten"."""
    manager = setup_integration.runtime_data
    _only(manager, "Bami Goreng", "Erbseneintopf")
    _stock(manager, "3 Paprika")
    drafts = _propose(manager)
    assert drafts
    kept = [manager.keep_trial(manager.add_trial(d)["id"]) for d in drafts]
    bases = {r["id"] for r in manager.recipes.values()} - {k["id"] for k in kept}
    assert all(k["variant_of"] in bases and "trial" not in k for k in kept)
    manager.inventory.clear()
    for text in ("2 Stangen Lauch", "500 g Karotten"):
        _stock(manager, text)
    again = _propose(manager)
    assert all(d["trial"]["base_id"] in bases for d in again)
    assert not [d["name"] for d in [*again, *kept] if d["name"].count(" statt ") > 1]
    # renamed by the user: the mark still says what it is
    manager.update_recipe(kept[0]["id"], {"name": "Lieblingspfanne"})
    assert var.is_variant(manager.recipes[kept[0]["id"]])


async def test_the_mark_of_a_variant_survives(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Editing, saving and loading keep "variant_of"; recipes without it stay as they are;
    export and import work with and without it."""
    manager = setup_integration.runtime_data
    base = _by_name(manager, "Bami Goreng")
    trial = manager.add_trial(
        {"name": "Mondpfanne", "servings": 2, "ingredients": ["2 Paprika", "1 Zwiebel"]},
        "variant",
        base_id=base["id"],
    )
    kept = manager.keep_trial(trial["id"])
    assert kept["variant_of"] == base["id"] and "variant_of" not in base
    manager.update_recipe(kept["id"], {"servings": 4, "favorite": True})
    assert manager.recipes[kept["id"]]["variant_of"] == base["id"]
    await manager._store.async_save(json.loads(json.dumps(manager._data_to_store())))
    assert await hass.config_entries.async_reload(setup_integration.entry_id)
    await hass.async_block_till_done()
    manager = setup_integration.runtime_data
    loaded = manager.recipes[kept["id"]]
    assert loaded["variant_of"] == base["id"] and loaded["servings"] == 4
    exported = manager.export_recipes([kept["id"], base["id"]])
    result = manager.import_recipes([{**exported[0], "name": "Neuer Name"}, exported[1]])
    assert result["added"] == ["Neuer Name"] and len(result["skipped"]) == 1


@pytest.mark.parametrize(
    ("name", "old", "new", "expected"),
    [
        ("Zucchinipuffer mit Kräuterquark", "Zucchini", "Champignons", None),
        ("Karottenlaibchen", "Karotten", "Pastinaken", None),
        ("Ofenzucchini", "Zucchini", "Aubergine", None),
        ("Knoblauchsuppe", "Lauch", "Paprika", "Knoblauchsuppe mit Paprika statt Lauch"),
        ("Schnittlauchquark", "Lauch", "Paprika", "Schnittlauchquark mit Paprika statt Lauch"),
        ("Bami Goreng", "Lauch", "Paprika", "Bami Goreng mit Paprika statt Lauch"),
        ("Cremige Lauchsuppe", "Lauch", "Karotten", "Cremige Karottensuppe"),
        ("Tacos mit Hackfleisch", "Hackfleisch", "Veggie-Hack", "Tacos mit Veggie-Hack"),
    ],
)
def test_rename_leaves_no_old_food(name: str, old: str, new: str, expected: str | None) -> None:
    """A compound that keeps the old food has no name for the variant."""
    assert var.rename(name, _food(old), _food(new)) == expected


@pytest.mark.parametrize(
    "name",
    [
        "Zucchinipuffer",
        "Gemüsebällchen",
        "Auberginenröllchen",
        "Kürbisknödel",
        "Karottenrösti",
        "Zucchinitaler",
        "Blumenkohl-Steak",
        "Zucchininudeln",
    ],
)
async def test_shaped_dishes_are_not_varied(
    hass: HomeAssistant, setup_integration: MockConfigEntry, name: str
) -> None:
    """What is formed of the vegetable is nothing without it."""
    manager = setup_integration.runtime_data
    manager.recipes.clear()
    _dish(manager, name, "600 g Zucchini", "300 g Karotten", "1 Zwiebel")
    _stock(manager, "600 g Champignons")
    assert _propose(manager) == []


async def test_dumplings_beside_the_vegetable(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Semmelknödel are made of bread: the mushrooms of their sauce may change."""
    manager = setup_integration.runtime_data
    _only(manager, "Semmelknödel mit Pilzrahm")
    _stock(manager, "500 g Karotten")
    assert [d["name"] for d in _propose(manager)] == ["Semmelknödel mit Karottenrahm"]


# ----------------------------------------------------------------------------------
# H. What leaves the house
# ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Nudelsalat (bringt Lisa Testfrau mit)", "Nudelsalat"),
        ("Marmelade von Tante Erna", "Marmelade"),
        ("Rotwein (Geschenk von Onkel Bert Muster)", "Rotwein"),
        ("1 Glas Gurken, von Nachbarin Sam", "Gurken"),
        ("Gemüse vom Hof Mustermann", "Gemüse"),
        ("Alex Lieblingspizza", "Pizza"),
        ("Geburtstagskuchen", "Kuchen"),
        ("Omas Apfelkuchen", "Apfelkuchen"),
        ("Kohlrouladen von Frau Kohl", "Kohlrouladen"),
        ("Lachs mit Dillsoße", "Lachs mit Dillsoße"),
        ("Rote Linsen", "Rote Linsen"),
        ("Räuchertofu", "Räuchertofu"),
        ("Salat, bringt Sam mit Brot", "Salat Brot"),
        # names that sound like food
        ("Oliver bringt Bier", "Bier"),
        ("Nicola", "eigenes Essen"),
        ("Salzmann", "eigenes Essen"),
        ("Fischer", "eigenes Essen"),
        ("Fleischmann", "eigenes Essen"),
        ("Reisinger", "eigenes Essen"),
        ("Essen bei Oma Erna", "eigenes Essen"),
        ("", "eigenes Essen"),
        (None, "eigenes Essen"),
    ],
)
async def test_food_text(
    hass: HomeAssistant, setup_integration: MockConfigEntry, text: str | None, expected: str
) -> None:
    """Of what somebody typed only the food goes to the AI."""
    assert ai.food_text(setup_integration.runtime_data, text) == expected


async def test_food_text_knows_the_household_and_the_book(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Words of the user's recipe names are fine; the name of a person never is."""
    manager = setup_integration.runtime_data
    assert ai.food_text(manager, "Zauberpfanne") == "Pfanne"
    _dish(manager, "Zauberpfanne", "2 Paprika", "1 Zwiebel")
    assert ai.food_text(manager, "Zauberpfanne für Sam") == "Zauberpfanne"
    assert ai.food_text(manager, "Clementine") == "Clementine"
    people.add_person(manager, "Clementine Testfrau")
    assert ai.food_text(manager, "Clementine bringt Kuchen") == "Kuchen"
    assert ai.food_text(manager, "Clementines Kuchen") == "Kuchen"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("500 g Reis", "Reis"),
        ("400 g Tofu", "Tofu"),
        ("1 Glas Marmelade von Tante Erna Testfrau", "Marmelade"),
        ("2 Packungen Aspirin", None),
        ("2 Dosen Katzenfutter mit Rind", None),
        ("1 Flasche Hustensaft", None),
        ("1 Flasche Spülmittel", None),
        ("1 Überraschung von Lisa", None),
    ],
)
async def test_stock_for_the_ai(
    hass: HomeAssistant, setup_integration: MockConfigEntry, text: str, expected: str | None
) -> None:
    """The stock: food words only, nothing that is no food."""
    manager = setup_integration.runtime_data
    inventory.add(manager, text)
    assert [r["ingredient"] for r in inventory.soon_for_ai(manager, TODAY)] == (
        [expected] if expected else []
    )


async def test_no_names_in_any_request(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The prompts of inventing, the week plan's stock, an occasion and its drinks."""
    manager, calls = await _with_ai(hass, setup_integration, {"recipes": [GOOD]})
    for text in ("1 Glas Marmelade von Tante Erna Testfrau", "2 Packungen Aspirin", "500 g Reis"):
        inventory.add(manager, text)
    occasion = occasions.create_occasion(
        manager, "geburtstag", TODAY + timedelta(days=3), title="Lisas 40. Geburtstag"
    )
    occasions.update_occasion(
        manager,
        occasion["id"],
        {
            "add_items": [
                {"title": "Nudelsalat (bringt Lisa Testfrau mit)", "course": "side"},
                {"title": "Überraschung von Bert", "course": "dessert"},
            ]
        },
    )
    occasion = occasions.require_occasion(manager, occasion["id"])
    planned = occasions.ai_payload(manager, occasion, {})["schon_geplant"]
    titles = [row["titel"] for row in planned]
    assert "Nudelsalat" in titles and "eigenes Essen" in titles
    await air.async_invent(hass, manager, TODAY, 7, [DINNER])
    await occasions.async_suggest_drinks(hass, manager, occasion=occasion, ai=True)
    assert len(calls) == 2
    sent = json.dumps([*planned, *(c["instructions"] for c in calls)], ensure_ascii=False)
    for private in ("Lisa", "Erna", "Testfrau", "Bert", "Aspirin", "40."):
        assert private not in sent, private
    assert "Marmelade" in sent and "Reis" in sent and "Nudelsalat" in sent


async def test_linked_products_keep_their_name(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """The name of a product comes from the shop; what somebody wrote instead stays here."""
    manager, calls = await _with_ai(hass, setup_integration, {"getraenke": []})
    product = save_manual(
        manager,
        {"store": "Aldi Süd", "name": "Knusperchips Zauberberg", "pack": "150 g", "price": 1.49},
    )
    inventory.add(manager, product_id=product["id"])
    rows = inventory.soon_for_ai(manager, TODAY)
    assert [row["ingredient"] for row in rows] == ["Knusperchips Zauberberg"]
    occasion = occasions.create_occasion(
        manager,
        "geburtstag",
        TODAY + timedelta(days=3),
        items=[{"product_id": product["id"], "title": "Lisas Lieblingschips", "course": "snack"}],
    )
    payload = occasions.ai_payload(manager, occasion, {})
    titles = [row["titel"] for row in payload["schon_geplant"]]
    assert "Knusperchips Zauberberg" in titles and "Lisas Lieblingschips" not in titles
    await occasions.async_suggest_drinks(hass, manager, occasion=occasion, ai=True)
    assert "Knusperchips Zauberberg" in calls[-1]["instructions"]
    assert "Lisas" not in calls[-1]["instructions"]
