"""Vary dishes (1.9.0): without AI by swapping one ingredient for something similar, with
AI on request ("🤖 Variante").

propose() looks for swaps that are worth it: something in the stock that has to go soon, or
an offer of the week, takes the place of a similar ingredient in a dish of the recipe book
("Bami Goreng mit Paprika statt Lauch"). The result is a draft of a recipe on trial
(trials.py): amounts, name, steps and tags are adapted. A text that cannot be rewritten
safely stays, and the first step says what to use instead.

What is similar is a fixed list (FOODS, by GROUPS): things that are cooked the same way in
the same dish. Never in cakes, desserts and ready meals, never in a dish whose shape needs
the ingredient (Frikadellen without mince), never in a dish that is a variant already, and
the result has to fit the household – also by what the food is called in the stock
("Sojahack"). Who wants meat often gets no lentils for the mince, unless they have to go.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import functools
import logging
import random
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from .const import AI_FEATURE_INVENT, MEAL_LABELS, MEAT_MOSTLY, MEAT_OFTEN
from .ingredients import (
    fold,
    format_ingredient,
    guess_category,
    ingredient_key,
    is_pantry_item,
    normalize_ingredient,
)
from .profile import DIET_FLEXI, has_meat
from .trials import ORIGIN_AI, ORIGIN_VARIANT, trial_info

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

PLANNED_AROUND = 7  # a dish planned within these days is not varied
_MAX_PIECES = 6.5  # more are weighed ("1000 g Karotten")
HAS_TO_GO = 2.0  # points of a food that has to go (an offer: less)
MIN_VEGETABLE = 100.0  # g: less is no swap worth a name
AI_TASK_NAME = "Essensplaner Variante"

_VEGETABLES = "Obst & Gemüse"
_GRAIN = "Nudeln, Reis & Getreide"
_DAIRY = "Milchprodukte & Eier"
_CHEESE = "Käse & Aufschnitt"
_MEAT = "Fleisch & Fisch"


@dataclass(frozen=True)
class Food:
    """Something that can take the place of another food of the same group."""

    name: str  # in an ingredient line, in a text ("nimmst du Paprika")
    gender: str  # m | f | n | p (plural) of the name: does an article still fit?
    pattern: str  # the folded names that are this food (without adjectives)
    groups: tuple[str, ...]
    category: str = _VEGETABLES
    grams: float = 100.0  # what replaces 100 g of the others
    unit: str = "g"  # of a line that was not weighed; "" and "Stange" are counted
    piece: float = 0.0  # g of one, when counted
    stem: str = ""  # in a compound ("Karottensuppe"); default: the name
    words: tuple[tuple[str, str], ...] = ()  # other words of it in a text, with their gender
    mentions: tuple[str, ...] = ()  # words that may mean it ("Fleisch")
    tags: tuple[str, ...] = ()  # the first one goes to a dish with it, all go without it
    slow: bool = False  # takes longer than the others of its group
    cuts: tuple[str, ...] = ("wuerfel", "scheiben", "streifen")
    hint: str = ""  # how to cook it, when the other one is cooked differently
    method: str = ""
    after: str = ""  # "mit …", "statt …" when that is another form ("saurer Sahne")

    @property
    def oblique(self) -> str:
        """The name after "mit" and "statt"."""
        return self.after or self.name


GROUPS = {
    # weight of a swap: how much a dish gains by it
    "pan": 1.0,  # vegetables for the pan, stews, sauces and gratins
    "raw": 1.0,  # vegetables for salads and cold dishes
    "roots": 0.9,
    "cabbage": 0.9,
    "florets": 0.8,
    "leaves": 0.8,
    "mince": 1.2,
    "poultry": 1.2,
    "fish": 0.8,
    "pasta": 0.3,
    "grain": 0.8,
    "sour": 0.5,
    "hard_cheese": 0.2,
    "cheese": 0.3,
}
# groups whose food is cooked in other ways: the diet of the dish is looked at again
_PROTEIN = ("mince", "poultry", "fish")
_ROOT_CUTS = ("wuerfel", "scheiben", "streifen", "stifte", "schael")

FOODS: tuple[Food, ...] = (
    Food(
        "Paprika",
        "f",
        r"paprika(schoten?)?",
        ("pan", "raw"),
        unit="",
        piece=160.0,
        words=(("Paprikaschote", "f"), ("Paprikaschoten", "p")),
        cuts=("wuerfel", "streifen", "ringe", "stuecke", "entkern", "halbier"),
    ),
    Food(
        "Zucchini",
        "f",
        r"zucchinis?",
        ("pan",),
        unit="",
        piece=250.0,
        cuts=("wuerfel", "scheiben", "streifen", "stifte", "stuecke", "ringe", "halbier"),
    ),
    Food(
        "Lauch",
        "m",
        r"lauch|porree|lauchstangen?",
        ("pan",),
        unit="Stange",
        piece=250.0,
        words=(("Porree", "m"), ("Lauchstange", "f"), ("Lauchstangen", "p")),
        cuts=("ringe", "streifen", "halbier", "stuecke"),
    ),
    Food(
        "Champignons",
        "p",
        r"champignons?|pilze",
        ("pan",),
        stem="Champignon",
        words=(("Champignon", "m"), ("Pilz", "m"), ("Pilze", "p"), ("Pilzen", "p")),
        cuts=("scheiben", "wuerfel", "halbier", "viertel", "stuecke"),
    ),
    Food(
        "Aubergine",
        "f",
        r"auberginen?",
        ("pan",),
        unit="",
        piece=300.0,
        stem="Auberginen",
        words=(("Auberginen", "p"),),
        cuts=("wuerfel", "scheiben", "stuecke", "halbier"),
    ),
    Food(
        "Zuckerschoten",
        "p",
        r"zuckerschoten?",
        ("pan",),
        cuts=("halbier", "stuecke", "streifen"),
    ),
    Food(
        "Karotten",
        "p",
        r"karotten?|moehren?|mohrrueben?",
        ("pan", "raw", "roots"),
        unit="",
        piece=80.0,
        words=(("Karotte", "f"), ("Möhre", "f"), ("Möhren", "p")),
        slow=True,
        cuts=(*_ROOT_CUTS, "raspel", "reib", "hobel", "stuecke", "halbier"),
    ),
    Food(
        "Pastinaken",
        "p",
        r"pastinaken?",
        ("roots",),
        unit="",
        piece=120.0,
        words=(("Pastinake", "f"),),
        slow=True,
        cuts=(*_ROOT_CUTS, "stuecke"),
    ),
    Food(
        "Kohlrabi",
        "m",
        r"kohlrabis?",
        ("roots", "raw"),
        unit="",
        piece=300.0,
        slow=True,
        cuts=(*_ROOT_CUTS, "raspel", "hobel", "stuecke"),
    ),
    Food(
        "Hokkaido-Kürbis",
        "m",
        r"((hokkaido|butternut|muskat) ?)?kuerbis",
        ("roots",),
        stem="Kürbis",
        words=(("Kürbis", "m"),),
        slow=True,
        cuts=("wuerfel", "scheiben", "stuecke", "spalten", "entkern", "halbier"),
    ),
    Food(
        "Gurke",
        "f",
        r"(salat|mini)?gurken?",
        ("raw",),
        unit="",
        piece=400.0,
        stem="Gurken",
        words=(("Gurken", "p"), ("Salatgurke", "f")),
        cuts=("wuerfel", "scheiben", "streifen", "stifte", "hobel", "schael", "halbier"),
    ),
    Food(
        "Radieschen", "p", r"radieschen", ("raw",), cuts=("scheiben", "stifte", "hobel", "viertel")
    ),
    Food(
        "Tomaten",
        "p",
        r"(kirsch|cherry|dattel|cocktail|rispen|strauch|fleisch)?tomaten?",
        ("raw",),
        words=(("Tomate", "f"), ("Kirschtomaten", "p"), ("Cocktailtomaten", "p")),
        mentions=("tomate",),
        cuts=("wuerfel", "scheiben", "halbier", "viertel", "spalten"),
    ),
    Food(
        "Brokkoli",
        "m",
        r"brokkoli|broccoli",
        ("pan", "florets"),
        cuts=("roeschen", "stuecke", "strunk"),
    ),
    Food(
        "Blumenkohl",
        "m",
        r"blumenkohl",
        ("florets",),
        cuts=("roeschen", "stuecke", "strunk"),
    ),
    Food("Romanesco", "m", r"romanesco", ("florets",), cuts=("roeschen", "stuecke", "strunk")),
    Food(
        "Weißkohl",
        "m",
        r"weisskohl|weisskraut",
        ("cabbage",),
        words=(("Weißkraut", "n"),),
        cuts=("streifen", "hobel", "strunk", "viertel", "stuecke"),
    ),
    Food(
        "Spitzkohl",
        "m",
        r"spitzkohl",
        ("cabbage", "pan"),
        cuts=("streifen", "hobel", "strunk", "viertel", "stuecke"),
    ),
    Food(
        "Wirsing",
        "m",
        r"wirsing(kohl)?",
        ("cabbage",),
        cuts=("streifen", "strunk", "viertel", "stuecke"),
    ),
    Food(
        "Chinakohl",
        "m",
        r"chinakohl",
        ("cabbage",),
        cuts=("streifen", "strunk", "viertel", "stuecke"),
    ),
    Food(
        "Spinat",
        "m",
        r"(blatt|baby)?spinat",
        ("leaves",),
        words=(("Blattspinat", "m"), ("Babyspinat", "m")),
        cuts=("streifen",),
    ),
    Food("Mangold", "m", r"mangold", ("leaves",), cuts=("streifen", "stiele"), slow=True),
    # 100 g of mince are about 40 g of dried lentils
    Food(
        "Hackfleisch",
        "n",
        r"(rinder|schweine|puten|gefluegel|lamm)?hack(fleisch)?( gemischt)?",
        ("mince",),
        _MEAT,
        words=(("Hack", "n"), ("Rinderhackfleisch", "n"), ("Rinderhack", "n")),
        mentions=("fleisch",),
        tags=("Hackfleisch", "Rind", "Schwein"),
        method="mince",
        hint="Das Hackfleisch zuerst krümelig und ganz durch braten.",
    ),
    Food(
        "Linsen",
        "p",
        r"(rote |berg|teller|beluga)?linsen?",
        ("mince",),
        _GRAIN,
        grams=40.0,
        words=(("Berglinsen", "p"), ("Tellerlinsen", "p")),
        method="lentils",
        hint="Die Linsen vorher nach Packungsangabe weich kochen.",
    ),
    Food(
        "Veggie-Hack",
        "n",
        r"(veganes?|vegetarisches?|veggie|pflanzliches?|soja) ?hack(fleisch)?",
        ("mince",),
        _MEAT,
        method="mince",
    ),
    Food(
        "Hähnchenbrust",
        "f",
        r"(haehnchen|huehner|huehnchen)(brust|filet|geschnetzelte|innenfilet)+s?",
        ("poultry",),
        _MEAT,
        stem="Hähnchen",
        words=(("Hähnchen", "n"), ("Hähnchenbrustfilet", "n"), ("Hähnchenbrustfilets", "p")),
        mentions=("fleisch", "filet", "huhn", "chicken", "gefluegel"),
        tags=("Hähnchen",),
        method="poultry",
        hint="Die Hähnchenbrust ganz durchbraten.",
    ),
    Food(
        "Putenbrust",
        "f",
        r"puten?(brust|filet|geschnetzelte)+s?",
        ("poultry",),
        _MEAT,
        stem="Puten",
        words=(("Pute", "f"), ("Putenbrustfilet", "n")),
        mentions=("fleisch", "filet", "gefluegel"),
        tags=("Pute",),
        method="poultry",
        hint="Die Putenbrust ganz durchbraten.",
    ),
    Food(
        "Tofu",
        "m",
        r"(raeucher|natur)?tofu",
        ("poultry",),
        "",
        grams=80.0,
        words=(("Räuchertofu", "m"),),
        method="tofu",
        hint="Den Tofu vorher gut ausdrücken.",
    ),
    Food(
        "Seelachsfilet",
        "n",
        r"seelachs(filet)?s?",
        ("fish",),
        _MEAT,
        stem="Seelachs",
        words=(("Seelachs", "m"), ("Seelachsfilets", "p")),
        mentions=("fisch",),
    ),
    Food(
        "Kabeljaufilet",
        "n",
        r"kabeljau(filet)?s?",
        ("fish",),
        _MEAT,
        stem="Kabeljau",
        words=(("Kabeljau", "m"), ("Kabeljaufilets", "p")),
        mentions=("fisch",),
    ),
    *(
        Food(name, "p", pattern, ("pasta",), _GRAIN, cuts=())
        for name, pattern in (
            ("Spaghetti", r"spaghetti"),
            ("Linguine", r"linguine"),
            ("Tagliatelle", r"tagliatelle"),
            ("Penne", r"penne( rigate)?"),
            ("Fusilli", r"fusilli"),
            ("Rigatoni", r"rigatoni"),
            ("Farfalle", r"farfalle"),
        )
    ),
    Food(
        "Reis",
        "m",
        r"(basmati|langkorn|jasmin|parboiled|spitzenlangkorn|natur)?rei(s)?",
        ("grain",),
        _GRAIN,
        tags=("Reis",),
        method="rice",
        words=(("Basmatireis", "m"), ("Langkornreis", "m"), ("Jasminreis", "m")),
        hint="Den Reis nach Packungsangabe zubereiten – Zeit und Wassermenge unten passen nicht.",
    ),
    Food(
        "Couscous",
        "m",
        r"couscous?",
        ("grain",),
        _GRAIN,
        method="couscous",
        hint="Den Couscous nach Packungsangabe zubereiten – Zeit und Wassermenge unten passen nicht.",
    ),
    Food(
        "Bulgur",
        "m",
        r"bulgur",
        ("grain",),
        _GRAIN,
        method="bulgur",
        hint="Den Bulgur nach Packungsangabe zubereiten – Zeit und Wassermenge unten passen nicht.",
    ),
    Food(
        "Quinoa",
        "f",
        r"quinoa",
        ("grain",),
        _GRAIN,
        method="quinoa",
        hint="Die Quinoa nach Packungsangabe zubereiten – Zeit und Wassermenge unten passen nicht.",
    ),
    # cream and Cremefine / Kochsahne are one thing for the stock already (packs.shelf)
    Food("Schmand", "m", r"schmand", ("sour",), _DAIRY),
    Food(
        "saure Sahne",
        "f",
        r"saure sahne|sauerrahm",
        ("sour",),
        _DAIRY,
        stem="Sauerrahm",
        mentions=(r"saure[rnm]? sahne",),
        after="saurer Sahne",
    ),
    Food("Crème fraîche", "f", r"creme fraiche", ("sour",), _DAIRY),
    Food("Parmesan", "m", r"parmesan|parmigiano( reggiano)?", ("hard_cheese",), _CHEESE),
    Food("Grana Padano", "m", r"grana padano", ("hard_cheese",), _CHEESE),
    Food("Pecorino", "m", r"pecorino", ("hard_cheese",), _CHEESE),
    Food("Gouda", "m", r"gouda", ("cheese",), _CHEESE),
    Food("Emmentaler", "m", r"emmentaler", ("cheese",), _CHEESE),
    Food("Cheddar", "m", r"cheddar", ("cheese",), _CHEESE),
    Food("Edamer", "m", r"edamer", ("cheese",), _CHEESE),
)

# words of an ingredient line that do not make it another thing (folded)
_ADJECTIVES = frozenset(
    [
        "rot",
        "rote",
        "roter",
        "gruen",
        "gruene",
        "gruener",
        "gelb",
        "gelbe",
        "gelber",
        "bunte",
        "braun",
        "braune",
        "brauner",
        "weisse",
        "gross",
        "grosse",
        "grosser",
        "klein",
        "kleine",
        "kleiner",
        "mittelgrosse",
        "dicke",
        "frisch",
        "frische",
        "frischer",
        "frisches",
        "bio",
        "reife",
        "junge",
        "zarte",
        "magere",
        "mageres",
        "gemischte",
        "gemischtes",
        "gemischt",
        "tk",
    ]
)
# dishes nobody varies by a rule
_NO_TAGS = frozenset(
    {"backen", "suess", "dessert", "nachtisch", "kuchen", "fertiggericht", "getraenk", "drink"}
)
_SHAPED = re.compile(
    r"gefuellt|frikadelle|klops|baellchen|braten|burger|rouladen?|cevapcici|koefte|patties|"
    r"schnitzel|cordon|paniert|spiess|nugget|risotto|sushi|paella|milchreis|lasagne|strudel|"
    r"puffer|roellchen|(?<!semmel)(?<!servietten)(?<!kartoffel)(knoedel|kloess)|roesti|taler|laibchen|bratling|krokette|waffel|pommes|"
    r"wedges|chips|schiffchen|(blumenkohl|sellerie|kohlrabi|kuerbis|kohl) ?steak|zoodle|"
    r"(zucchini|gemuese|karotten|moehren|kohlrabi|kuerbis|gurken) ?(nudel|spaghetti)"
)
# dishes that are what they are because of their vegetables
_FIXED = re.compile(r"moussaka|ratatouille|parmigiana|shakshuka|caprese|griechischer salat")
_ASIAN = frozenset({"asiatisch", "indisch", "thailaendisch", "japanisch", "chinesisch"})
_SHAPING = re.compile(r"verknet|zu einem teig|formen|panier|fuellen|steif schlag")
_COLD = re.compile(r"salat|bowl|rohkost|sandwich|wrap|brotzeit")
# second parts of compounds that go with every vegetable, meat and grain
_TAILS = (
    r"(?:suppe|suppen|cremesuppe|eintopf|pfanne|auflauf|gratin|curry|salat|quiche|sosse|soße|"
    r"sauce|rahm|creme|püree|ragout|topf|gemüse|geschnetzeltes|bolognese|omelett|frittata|tarte|toast)"
)
_CUT_TAILS = (
    r"(?:ringe|ringen|streifen|würfel|würfeln|scheiben|stücke|stücken|stifte|stiften|gemüse|"
    r"mischung)"
)
# words that end like a food but are another one ("Knoblauch" is no "Lauch")
_NO_PART = frozenset({"knoblauch", "schnittlauch", "baerlauch"})
# pulses from the can or cooked: what is in 100 g of a full can, and what replaces 100 g mince
_PULSES = re.compile(r"linse|bohne|kichererbse|erbse")
_CAN_NOTE = re.compile(r"\b(dosen?|glas|konserve)\b")
_DRAINED_NOTE = re.compile(r"abtropf|abgetropft|gekocht|gegart|kochfertig")
_DRAINED = 0.6
_COOKED_GRAMS = 100.0
# "glutenfrei" and the like are true for the ingredients the dish had
_FREE_TAG = re.compile(r"(?<!alkohol)frei$")
_DIET_NAME = re.compile(r"vegan|vegetar|veggie")
_NOTES_KEPT = re.compile(r"^(frisch |fein |grob )?(gerieben|gehobelt|in scheiben)$")
_DETERMINER = re.compile(r"[a-zäöüß]*(?:e|en|er|es|em|das|des)|zu[mr]|vom|beim|[ia][mn]s?")
# words before a food that end like an adjective but are none
_FREE_WORDS = frozenset(
    [
        "aber",
        "dann",
        "danach",
        "darüber",
        "daneben",
        "hinter",
        "ohne",
        "oder",
        "nebenbei",
        "neben",
        "über",
        "unter",
        "wieder",
        "zwischen",
        "gegen",
        "sowie",
        "inzwischen",
        "anschließend",
        "abwechselnd",
        "zusammen",
        "etwas",
        "beide",
        "zerkleinern",
        "zugeben",
        "dazugeben",
        "unterheben",
        "unterrühren",
        "hinzufügen",
        "schneiden",
        "würfeln",
        "braten",
        "kochen",
    ]
)
_VERB = re.compile(
    r"^\s+(ist|war|wird|hat|soll|sollte|kann|muss|darf|bleibt|sind|werden|haben|sollen|"
    r"sollten|können|müssen|dürfen|bleiben)\b"
)
_CUTS = (
    "scheiben", "wuerfel", "auftau", "roeschen", "entkern", "schael", "strunk", "stiele",
    "ringe", "stifte", "raspel", "reib", "hobel", "viertel", "spalten",
)  # fmt: skip


@functools.lru_cache(maxsize=2048)
def food_of(name: str) -> Food | None:
    """The food an ingredient name means ("rote Paprika" -> Paprika; "Paprikapulver",
    "getrocknete Tomaten", "vegane Sahne" -> None)."""
    folded = fold(name)
    for food in FOODS:
        if re.fullmatch(food.pattern, folded):
            return food
    words = [w for w in folded.split() if w not in _ADJECTIVES]
    rest = " ".join(words)
    if not rest or rest == folded:
        return None
    return next((f for f in FOODS if re.fullmatch(f.pattern, rest)), None)


def _own_words(food: Food) -> dict[str, str]:
    """Every word that is the food in a text -> its gender, the longest first."""
    words = {food.name: food.gender, **dict(food.words)}
    return dict(sorted(words.items(), key=lambda w: -len(w[0])))


def _stem(food: Food) -> str:
    return food.stem or food.name


def _stems(food: Food) -> list[str]:
    """What a compound with the food may start with ("Lauch", "Porree", "Hack")."""
    singular = [w for w in _own_words(food) if " " not in w]
    return sorted({_stem(food), *singular}, key=lambda w: -len(w))


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


# ----------------------------------------------------------------------
# Rewriting name and steps
# ----------------------------------------------------------------------


def _bound(before: str) -> bool:
    """True if the word before a food may belong to it (an article or an adjective whose
    ending has to match): "den Lauch", "feine Lauch", "zum Lauch" – not "und Lauch"."""
    match = re.search(r"([A-Za-zÄÖÜäöüß]+)\s+$", before)
    if match is None:
        return False
    word = match.group(1).lower()
    return word not in _FREE_WORDS and bool(_DETERMINER.fullmatch(word))


def _swap_words(text: str, old: Food, new: Food, step: bool) -> tuple[str, bool]:
    """(the text with the old food's words changed to the new one, True if one had to stay
    because the words around it would not fit). step: also the verb and the way it is cut
    have to fit."""
    genders = _own_words(old)
    pattern = rf"(?<![\w-])(?:{'|'.join(re.escape(w) for w in genders)})(?![\w-])"
    kept = False
    parts, last = [], 0
    for match in re.finditer(pattern, text):
        before, after = text[: match.start()], text[match.end() :]
        gender = genders[match.group(0)]
        plural_differs = (gender == "p") != (new.gender == "p")
        if (_bound(before) and gender != new.gender) or (
            step
            and (
                (_VERB.match(after) and plural_differs)
                or not _cut_fits(_clause(text, *match.span()), new)
            )
        ):
            kept = True
            continue
        starts = not before.strip() or re.search(r"[.!?]\s+$", before)
        parts += [text[last : match.start()], _capital(new.name) if starts else new.name]
        last = match.end()
    return "".join(parts) + text[last:], kept


def _still_named(name: str, old: Food, new: Food) -> bool:
    """Is the old food still a part of a word of the name ("Zucchinipuffer")?"""
    stems = tuple({fold(stem) for stem in _stems(old)})
    own = {fold(word) for word in (*_own_words(new), _stem(new))}
    parts = {part for word in own for part in word.split()}  # "Veggie-Hack": "hack" is new
    words = [w for w in fold(name).split() if w not in _NO_PART | parts]
    return any(
        (word.startswith(stems) or word.endswith(stems)) and not any(o in word for o in own)
        for word in words
    )


def rename(name: str, old: Food, new: Food) -> str | None:
    """The dish's name with the new food. None: it names the old one in a way that cannot be
    changed ("Zucchinipuffer"). Names without the old food get it: "Bami Goreng mit Paprika
    statt Lauch"."""
    # "Käse-Lauch-Suppe", "Lauch-Hack-Suppe": parts between hyphens
    stems = "|".join(re.escape(s) for s in _stems(old))
    text = re.sub(rf"(?<![\wäöüß])(?:{stems})(?=-[A-ZÄÖÜ])", lambda _: _capital(_stem(new)), name)
    text = re.sub(rf"(?<=-)(?:{stems})(?![\w-])", lambda _: _capital(new.name), text)
    # "Lauchsuppe", "Hähnchencurry"
    text = re.sub(rf"\b(?:{stems})({_TAILS})\b", lambda m: _joined(new, m.group(1)), text)
    text, kept = _swap_words(text, old, new, step=False)
    if kept or (text != name and new.oblique != new.name) or _still_named(text, old, new):
        return None
    if text != name:
        return _capital(text)
    if " mit " in name or "(" in name:
        return f"{name} – {new.name} statt {old.oblique}"
    return f"{name} mit {new.oblique} statt {old.oblique}"


def _joined(food: Food, tail: str) -> str:
    stem = _capital(_stem(food))
    return f"{stem}-{_capital(tail)}" if re.search(r"[ -]", stem) else stem + tail


def _clause(step: str, start: int, end: int) -> str:
    """The part of a sentence around a word (between commas, semicolons, full stops)."""
    left = max(step.rfind(c, 0, start) for c in ",;.:")
    rights = [i for c in ",;.:" if (i := step.find(c, end)) >= 0]
    return step[left + 1 : min(rights, default=len(step))]


def _cut_fits(clause: str, new: Food) -> bool:
    """Can the new food be cut like that ("in Röschen teilen", "schälen")?"""
    folded = fold(clause)
    return not any(cut in folded and cut not in new.cuts for cut in _CUTS)


def rewrite_steps(
    steps: list[str], old: Food, new: Food, ambiguous: bool = False
) -> tuple[list[str], bool]:
    """(the steps with the new food, True if every mention of the old one could be changed).
    ambiguous: another ingredient has the same word (Paprika next to Paprikapulver) –
    nothing is changed. False as well when no step names it: then it has to be said."""
    if ambiguous or new.oblique != new.name:
        return list(steps), False
    stems = "|".join(re.escape(s) for s in _stems(old))
    left = re.compile(rf"(?<![\wäöüß])(?:{stems})", re.IGNORECASE)
    mention = re.compile("|".join(old.mentions)) if old.mentions else None
    result, clean = [], True
    for step in steps:
        text, _kept = _swap_words(step, old, new, step=True)
        text = re.sub(
            rf"(?<![\w-])(?:{stems})({_CUT_TAILS})\b",
            lambda m: _joined(new, m.group(1)) if _cut_fits(m.group(1), new) else m.group(0),
            text,
        )
        # what is left of the old food – words of the new one do not count
        rest = text
        for word in sorted({*_own_words(new), _stem(new)}, key=len, reverse=True):
            rest = rest.replace(word, "")
        if left.search(rest) or (mention and mention.search(fold(rest))):
            clean = False
        result.append(text)
    return result, clean and result != list(steps)


# ----------------------------------------------------------------------
# One swap
# ----------------------------------------------------------------------


@dataclass
class Swap:
    """A swap that could be proposed."""

    recipe: dict[str, Any]
    index: int  # of the ingredient
    old: Food
    new: Food
    reason: str
    score: float = 0.0
    group: str = field(default="")
    sources: tuple[str, ...] = ()  # what the new food is called in the stock or the offer


def _cooked_pulses(ingredient: dict[str, Any], grams: float) -> float | None:
    """The drained weight of lentils, beans or chickpeas from a can or cooked before (None:
    they are dry). "400 g (Dose)" is what the can weighs with its liquid."""
    if not _PULSES.search(fold(ingredient.get("name") or "")):
        return None
    note = fold(ingredient.get("note") or "")
    if _DRAINED_NOTE.search(note):
        return grams
    if (ingredient.get("unit") or "") in ("Dose", "Glas") or _CAN_NOTE.search(note):
        return grams * _DRAINED
    return None


def _new_line(ingredient: dict[str, Any], old: Food, new: Food) -> dict[str, Any] | None:
    """The new ingredient in a fitting amount (None: too little to be worth it)."""
    from .ai_recipes import _grams

    amount, unit = ingredient.get("amount"), ingredient.get("unit") or ""
    if amount is None:
        return None
    grams = _grams(ingredient)
    if grams is None or grams <= 0:
        return None
    if old.category == _VEGETABLES and grams < MIN_VEGETABLE:
        return None
    factor = new.grams / old.grams
    cooked = _cooked_pulses(ingredient, grams)
    if cooked is not None:
        grams, factor = cooked, new.grams / _COOKED_GRAMS
    note = ingredient.get("note") or ""
    line: dict[str, Any] = {
        "name": new.name,
        "note": note if _NOTES_KEPT.match(fold(note)) else "",
        "category": new.category or guess_category(new.name),
    }
    if unit in ("g", "kg", "ml", "l", "EL", "Scheibe") and factor == 1 and cooked is None:
        return normalize_ingredient({**line, "amount": amount, "unit": unit})
    grams *= factor
    if new.piece and unit not in ("g", "kg"):
        pieces = grams / new.piece
        if pieces < 0.6:
            return None
        if pieces <= _MAX_PIECES:
            count = max(1, round(pieces))
            return normalize_ingredient({**line, "amount": count, "unit": new.unit})
    step = 10 if grams < 200 else 25
    return normalize_ingredient(
        {**line, "amount": max(step, round(grams / step) * step), "unit": "g"}
    )


def _kept_tags(
    manager: EssensplanerManager, base: dict[str, Any], swap: Swap, lines: list[dict[str, Any]]
) -> list[str] | None:
    """The tags of the base that are still true with the new food (lines: as it is called in
    the variant and in the stock) – never a diet tag the base did not have. None: the name
    says something that is not true any more ("Veganes Curry")."""
    from .ai_recipes import fitting_diet_tags
    from .profile import free_of, recipe_allergens

    gone = {fold(t) for t in swap.old.tags}
    fits = [set(fitting_diet_tags(manager, {"ingredients": [line]})) for line in lines]
    diet = set.intersection(*fits)
    name = fold(base["name"])
    if _DIET_NAME.search(name) and ("vegan" if "vegan" in name else "vegetarisch") not in diet:
        return None
    if free_of(base["name"]) & {
        a for line in lines for a in recipe_allergens({"ingredients": [line]})
    }:
        return None
    tags = []
    for tag in base.get("tags") or []:
        folded = fold(tag)
        if folded in gone or _FREE_TAG.search(folded):
            continue
        if folded in ("vegan", "vegetarisch") and folded not in diet:
            continue
        tags.append(tag)
    return tags


def _variant(manager: EssensplanerManager, swap: Swap, taken: set[str]) -> dict[str, Any] | None:
    """The draft of a swap, or None when it does not work out."""
    from .ai_recipes import CHECK_HINT, amounts_problem, unknown_diet
    from .profile import DIET_ALL, DIET_FLEXI, profile_conflicts

    base, old, new = swap.recipe, swap.old, swap.new
    line = _new_line(base["ingredients"][swap.index], old, new)
    if line is None:
        return None
    name = rename(base["name"], old, new)
    if name is None or fold(name) in taken or fold(name) == fold(base["name"]):
        return None
    ingredients = [dict(i) for i in base["ingredients"]]
    ingredients[swap.index] = line
    named = [line, *({**line, "name": source} for source in swap.sources)]
    tags = _kept_tags(manager, base, swap, named)
    if tags is None:
        return None
    others = [fold(i["name"]).split() for n, i in enumerate(base["ingredients"]) if n != swap.index]
    stems = tuple(fold(s) for s in _stems(old))
    ambiguous = any(word.startswith(stems) for words in others for word in words)
    steps, clean = rewrite_steps(list(base.get("steps") or []), old, new, ambiguous)
    hints = []
    if not clean:
        hints.append(f"Statt {old.oblique} nimmst du {new.name}.")
    if new.hint and new.method != old.method:
        hints.append(new.hint)
    elif new.slow != old.slow and swap.group in ("pan", "leaves"):
        brauchen = "brauchen" if new.gender == "p" else "braucht"
        zeit = "ein paar Minuten länger" if new.slow else "ein paar Minuten weniger"
        hints.append(f"{_capital(new.name)} {brauchen} {zeit}.")
    if hints:
        steps.insert(0, " ".join(hints))
    tags += [t for t in new.tags[:1] if fold(t) not in {fold(x) for x in tags}]
    recipe = manager._build_recipe(
        {
            **{
                key: base.get(key)
                for key in ("servings", "prep_time", "cook_time", "total_time", "notes")
            },
            **{key: base.get(key) for key in ("source_url", "image", "kind", "kind_source")},
            "name": name,
            "ingredients": ingredients,
            "steps": steps,
            "tags": tags,
        }
    )
    if amounts_problem(recipe):
        return None
    for new_line in named:
        ingredients[swap.index] = new_line
        if profile_conflicts({**recipe, "ingredients": ingredients}, manager.profile):
            return None
    if (
        manager.profile.diet not in (DIET_ALL, DIET_FLEXI)
        and unknown_diet(manager, ingredients)
        and profile_conflicts(base, manager.profile)
    ):
        return None  # the meat is gone, but is the rest vegetarian?
    recipe["trial"] = trial_info(
        ORIGIN_VARIANT,
        manager.today(),
        base,
        swap.reason,
        CHECK_HINT if manager.profile.allergies else "",
    )
    return recipe


# ----------------------------------------------------------------------
# Which swaps are worth it
# ----------------------------------------------------------------------


def _wanted(manager: EssensplanerManager, start: date) -> dict[str, tuple[float, str]]:
    """The foods worth cooking now: name -> (points, reason). In the stock and has to go,
    or on offer this week."""
    from .ingredients import is_nonfood_category
    from .inventory import urgency, usable

    found: dict[str, tuple[float, str]] = {}
    for item in manager.inventory:
        if item.get("dish") or item.get("unit") in ("Dose", "Glas"):
            continue
        if is_nonfood_category(item.get("category")) or not usable(item, start):
            continue
        food = food_of(str(item.get("name") or ""))
        level, _left = urgency(item, start)
        if food is None or level < 1 or is_pantry_item(item["name"], manager.pantry):
            continue
        verb = "müssen" if food.gender == "p" else "muss"
        points = HAS_TO_GO + level
        if points > found.get(food.name, (0.0, ""))[0]:
            found[food.name] = (points, f"{_capital(food.name)} {verb} weg")
    for food in FOODS:
        if food.name in found:
            continue
        category = food.category or guess_category(food.name)
        for offer in manager.offers_for(food.name, start):
            product = str(offer.get("product") or offer.get("title") or "")
            if guess_category(product) not in (category, guess_category(food.name)):
                continue  # "Paprika-Chips"
            verb = "sind" if food.gender == "p" else "ist"
            found[food.name] = (1.0, f"{_capital(food.name)} {verb} im Angebot")
            break
    return found


def _sources(manager: EssensplanerManager, food: Food, start: date) -> tuple[str, ...]:
    """What a food is called where it comes from – its rows in the stock with the linked
    products, else the offer: "Veggie-Hack" may be "Sojahack"."""
    from .inventory import _product_of
    from .products import product_title

    names: list[str] = []
    for item in manager.inventory:
        name = str(item.get("name") or "")
        if item.get("dish") or food_of(name) is not food:
            continue
        names.append(name)
        if (product := _product_of(manager, item.get("product_id"))) is not None:
            names.append(product_title(product))
    if not names:
        offers = manager.offers_for(food.name, start)
        names = [str(o.get("product") or o.get("title") or "") for o in offers[:1]]
    return tuple(dict.fromkeys(n for n in names if n))


def is_variant(recipe: dict[str, Any]) -> bool:
    """Is a dish of the book a variant already (kept from a trial)?"""
    return bool(recipe.get("variant_of")) or " statt " in recipe["name"]


def _varied(manager: EssensplanerManager, recipe: dict[str, Any], meals: list[str]) -> bool:
    """Can a dish be varied by a rule at all? Not a variant: "… mit Karotten statt Karotten"."""
    if is_variant(recipe):
        return False
    if not any(manager._fits_meal(recipe, meal) for meal in meals):
        return False
    if _NO_TAGS & manager.recipe_tags_folded(recipe):
        return False
    return bool(recipe.get("ingredients"))


def _group(manager: EssensplanerManager, recipe: dict[str, Any], old: Food, new: Food) -> str:
    """The group two foods can be swapped by in a dish ("" = not at all)."""
    from .inventory import same_thing

    shared = [g for g in old.groups if g in new.groups]
    if old is new or not shared:
        return ""
    keys = ingredient_key(old.name), ingredient_key(new.name)
    # for the stock mince is mince; whether it is meat matters here
    if "mince" not in shared and same_thing(*keys):
        return ""
    name = fold(recipe["name"])
    text = fold(" ".join(recipe.get("steps") or []))
    cold = bool(_COLD.search(name)) or "salat" in manager.recipe_tags_folded(recipe)
    if old.category == _VEGETABLES and _FIXED.search(name):
        return ""
    if "grain" in shared and _ASIAN & manager.recipe_tags_folded(recipe):
        return ""  # no couscous with a curry
    if "raw" in shared and cold:
        return "raw"
    shared = [g for g in shared if g != "raw"]
    if not shared or (cold and old.category == _VEGETABLES):
        return ""
    if _SHAPED.search(name):
        # the shape needs it: Frikadellen of lentils, stuffed leek, Risotto of couscous
        return ""
    if old.name == "Linsen" and re.search(r"lins|dal\b|dhal", name):
        return ""  # a lentil soup is one because of the lentils
    same_method = old.method == new.method
    if not same_method and _SHAPING.search(text):
        return ""
    return max(shared, key=lambda g: GROUPS[g])


def _keeps_meat(manager: EssensplanerManager) -> bool:
    """Does the household want meat often? (Flexitarians have a limit, whatever is set.)"""
    return manager.profile.diet != DIET_FLEXI and manager.meat_wish in (MEAT_OFTEN, MEAT_MOSTLY)


def _is_meat(food: Food) -> bool:
    """Is a food meat (no fish, nothing made of plants)?"""
    return bool({"mince", "poultry"} & set(food.groups)) and has_meat(
        {"ingredients": [{"name": food.name}]}
    )


def _planned_ids(manager: EssensplanerManager, start: date, days: int) -> set[str]:
    ids: set[str] = set()
    for offset in range(-PLANNED_AROUND, days + PLANNED_AROUND):
        day = (start + timedelta(days=offset)).isoformat()
        for entry in manager.plan.get(day, {}).values():
            if entry.get("recipe_id"):
                ids.add(entry["recipe_id"])
    return ids


def swaps(
    manager: EssensplanerManager,
    start: date,
    days: int,
    meals: list[str],
    rng: random.Random | None = None,
) -> list[Swap]:
    """Every swap that uses something wanted, the best first."""
    from .ai_recipes import _time_limit

    wanted = _wanted(manager, start)
    if not wanted:
        return []
    jitter = (rng or random).random
    foods = [f for f in FOODS if f.name in wanted]
    sources = {f.name: _sources(manager, f, start) for f in foods}
    limit = _time_limit(manager, start, days, meals)
    planned = _planned_ids(manager, start, days)
    keep_meat = _keeps_meat(manager)
    # what is at home is no reason to use something else
    at_home = {
        food.name
        for item in manager.inventory
        if (food := food_of(str(item.get("name") or ""))) is not None
    }
    found: list[Swap] = []
    for recipe in manager.recipes.values():
        if recipe["id"] in planned or not _varied(manager, recipe, meals):
            continue
        if limit and (recipe.get("total_time") or 0) > limit:
            continue
        inside = [food_of(i.get("name") or "") for i in recipe["ingredients"]]
        liked = (0.6 if recipe.get("favorite") else 0.0) + (recipe.get("rating") or 0) * 0.1
        for index, old in enumerate(inside):
            if old is None or old.name in at_home or inside.count(old) > 1:
                continue
            unit = recipe["ingredients"][index].get("unit") or ""
            if unit in ("TL", "Prise", "Msp."):
                continue
            for new in foods:
                if new in inside or not (group := _group(manager, recipe, old, new)):
                    continue
                points, why = wanted[new.name]
                if keep_meat and points < HAS_TO_GO and _is_meat(old) and not _is_meat(new):
                    continue  # lentils on offer are no reason to do without the mince
                found.append(
                    Swap(
                        recipe,
                        index,
                        old,
                        new,
                        f"{why} – statt {old.oblique}",
                        points * GROUPS[group] + liked + jitter(),
                        group,
                        sources[new.name],
                    )
                )
    found.sort(key=lambda s: -s.score)
    return found


def propose(
    manager: EssensplanerManager,
    start: date,
    days: int,
    meals: list[str],
    count: int = 3,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """Up to count variants of the book's dishes that use what has to go or is on offer –
    drafts of recipes on trial with an id and their "trial" field, not stored
    (manager.add_trial(draft) does). Every dish is varied once, and each food comes once
    before one comes twice. Empty when nothing has to go and nothing is on offer."""
    from .ai_recipes import taken_names

    meals = list(meals) or [manager.default_meal]
    taken = taken_names(manager)
    ranked = swaps(manager, start, max(1, days), meals, rng)
    drafts: list[dict[str, Any]] = []
    bases: set[str] = set()
    uses: set[str] = set()
    for again in (False, True):
        for swap in ranked:
            if len(drafts) >= count:
                return drafts
            if swap.recipe["id"] in bases or (not again and swap.new.name in uses):
                continue
            draft = _variant(manager, swap, taken)
            if draft is None:
                continue
            drafts.append(draft)
            bases.add(swap.recipe["id"])
            uses.add(swap.new.name)
            taken.add(fold(draft["name"]))
    return drafts


# ----------------------------------------------------------------------
# "🤖 Variante": one recipe by the AI
# ----------------------------------------------------------------------

VARIANT_INSTRUCTIONS = (
    'Du bist ein erfahrener Koch und wandelst das Gericht "rezept" für einen Haushalt ab. Gib '
    "genau ein Rezept zurück: erkennbar dasselbe Gericht, aber mit einer deutlichen Änderung, "
    'die schmeckt (andere Hauptzutat, andere Würzung oder andere Zubereitung). Ist ein "wunsch" '
    'angegeben, erfüllt die Variante ihn. Nutze dabei gern, was in "muss_weg", '
    '"offene_packungen", "angebote" oder "saison" steht, wenn es passt. Der Name unterscheidet '
    'sich von allen in "gibt_es_schon" und sagt, was anders ist. Steht "fleisch" da, bleibt es '
    "ein Gericht mit Fleisch."
)


def variant_payload(
    manager: EssensplanerManager, recipe: dict[str, Any], wish: str | None = None
) -> dict[str, Any]:
    """The data of a request for a variant: the recipe (name, servings, times, tags,
    ingredients, steps – never its notes) and the situation of the household."""
    from .ai_recipes import NAME_MAX, STEP_MAX, _clean, situation
    from .planner import meat_text

    meals = [meal for meal in MEAL_LABELS if manager._fits_meal(recipe, meal)]
    names = [recipe["name"]]
    names += [
        r["name"]
        for r in manager.trial_recipes.values()
        if r["trial"].get("base_id") == recipe["id"]
    ]
    payload: dict[str, Any] = {
        "count": 1,
        "servings": recipe.get("servings") or manager.default_servings,
        "rezept": {
            "name": _clean(recipe["name"], NAME_MAX),
            "minuten": recipe.get("total_time"),
            "tags": list(recipe.get("tags") or [])[:8],
            "ingredients": [format_ingredient(i) for i in recipe.get("ingredients") or []][:30],
            "steps": [_clean(s, STEP_MAX) for s in recipe.get("steps") or []][:12],
        },
        **situation(manager, manager.today(), 7, meals),
        "gibt_es_schon": names[-20:],
    }
    if wish := _clean(wish, 200):
        payload["wunsch"] = wish
    elif _keeps_meat(manager) and has_meat(recipe):
        payload["fleisch"] = meat_text(manager, meals)
    return payload


async def async_variant(
    hass: HomeAssistant, manager: EssensplanerManager, recipe_id: str, wish: str | None = None
) -> dict[str, Any]:
    """A variant of a recipe by the AI (feature "invent"), stored on trial (origin "ai" with
    base_id / base_name) and returned. Raises recipe_not_found, the ai_* errors and
    ai_recipe_unfit when the answer does not pass the checks (nothing is stored)."""
    from .ai import async_ai_json
    from .ai_recipes import (
        AI_PAYLOAD_MAX,
        AI_TIMEOUT,
        answer_recipes,
        check_draft,
        instructions,
        taken_names,
    )
    from .manager import _error

    recipe = manager.recipe(recipe_id)
    if recipe is None:
        raise _error("recipe_not_found", name=recipe_id)
    answer = await async_ai_json(
        hass,
        manager,
        AI_FEATURE_INVENT,
        AI_TASK_NAME,
        instructions(VARIANT_INSTRUCTIONS),
        variant_payload(manager, recipe, wish),
        timeout=AI_TIMEOUT,
        limit=AI_PAYLOAD_MAX,
        fresh=True,
    )
    draft, problem = None, "kein Rezept"
    for raw in answer_recipes(answer)[:1]:
        draft, problem = check_draft(
            manager,
            raw,
            taken_names(manager),
            servings=recipe.get("servings"),
            base=recipe,
        )
    if draft is None or manager.unloaded:
        _LOGGER.debug("The AI's variant was dropped: %s", problem.partition(":")[0])
        raise _error("ai_recipe_unfit", reason=problem or "abgebrochen")
    stored: dict[str, Any] = manager.add_trial(draft, ORIGIN_AI)
    return stored
