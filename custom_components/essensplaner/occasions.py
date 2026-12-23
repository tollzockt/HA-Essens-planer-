"""Occasions (1.5): a film night, a barbecue, Christmas dinner … as their own "Anlass".

An occasion has a date, an optional time, guests and children and items per course
(starter, main, side, dessert, snack, drink, extra): recipes of the collection, products of
the product database or free text (with an optional quantity, e.g. "2,5 kg Grillkohle").
TEMPLATES give the courses, the time and extras per number of persons ("Popcorn 100 g per 2
persons"). Suggestions per course follow the planning rules (favourites, not cooked lately,
offers – manager._suggest_weight()) plus the template's tags; the AI (feature "occasions",
optional) only reorders and extends them and is checked against the recipes.

Occasions are stored in the main file (key "occasions", pruned 365 days after their date),
count in the week's costs (and in the budget with the option occasions_in_budget), show in
the calendar (uid "<date>_occasion-<id>"), the sensor "Nächster Anlass" and the shopping
list (with the week or as a list of their own).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
import logging
import math
import re
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .const import AI_FEATURE_OCCASIONS, DOMAIN
from .dates import WEEKDAY_NAMES, parse_date
from .drinks import DRINKS, alcohol_allowed, drink_quantities, is_alcoholic, suggest_drinks
from .ingredients import (
    fold,
    guess_category,
    ingredient_key,
    is_nonfood_category,
    normalize_unit,
    scale_ingredient,
    to_base,
)
from .pricing import item_cost, pack_text
from .profile import food_texts, missing_devices, summary_texts
from .season import recipe_season

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

COURSE_STARTER = "starter"
COURSE_MAIN = "main"
COURSE_SIDE = "side"
COURSE_DESSERT = "dessert"
COURSE_SNACK = "snack"
COURSE_DRINK = "drink"
COURSE_EXTRA = "extra"
COURSES = (
    COURSE_STARTER,
    COURSE_MAIN,
    COURSE_SIDE,
    COURSE_DESSERT,
    COURSE_SNACK,
    COURSE_DRINK,
    COURSE_EXTRA,
)
DISH_COURSES = (COURSE_STARTER, COURSE_MAIN, COURSE_SIDE, COURSE_DESSERT, COURSE_SNACK)
COURSE_LABELS = {
    COURSE_STARTER: "Vorspeise",
    COURSE_MAIN: "Hauptgang",
    COURSE_SIDE: "Beilagen",
    COURSE_DESSERT: "Dessert",
    COURSE_SNACK: "Snacks",
    COURSE_DRINK: "Getränke",
    COURSE_EXTRA: "Zubehör",
}
COURSE_EMOJI = {
    COURSE_STARTER: "🥗",
    COURSE_MAIN: "🍽️",
    COURSE_SIDE: "🥔",
    COURSE_DESSERT: "🍰",
    COURSE_SNACK: "🍿",
    COURSE_DRINK: "🥤",
    COURSE_EXTRA: "🧺",
}
# spoken / typed course words (folded) -> course
COURSE_WORDS = {
    "vorspeise": COURSE_STARTER,
    "vorspeisen": COURSE_STARTER,
    "starter": COURSE_STARTER,
    "hauptgang": COURSE_MAIN,
    "hauptgericht": COURSE_MAIN,
    "hauptspeise": COURSE_MAIN,
    "main": COURSE_MAIN,
    "beilage": COURSE_SIDE,
    "beilagen": COURSE_SIDE,
    "side": COURSE_SIDE,
    "nachtisch": COURSE_DESSERT,
    "nachspeise": COURSE_DESSERT,
    "dessert": COURSE_DESSERT,
    "snack": COURSE_SNACK,
    "snacks": COURSE_SNACK,
    "knabberei": COURSE_SNACK,
    "getraenk": COURSE_DRINK,
    "getraenke": COURSE_DRINK,
    "drink": COURSE_DRINK,
    "drinks": COURSE_DRINK,
    "zubehoer": COURSE_EXTRA,
    "extra": COURSE_EXTRA,
    "extras": COURSE_EXTRA,
}

# recipe tags (folded) per course; drinks and side components never fill a meal slot of
# the week plan (manager._fits_meal) unless they are also a main dish
DRINK_TAGS = frozenset(
    {
        "getraenk",
        "getraenke",
        "drink",
        "drinks",
        "cocktail",
        "cocktails",
        "mocktail",
        "mocktails",
        "bowle",
        "punsch",
        "heissgetraenk",
    }
)
COMPONENT_TAGS = frozenset(
    DRINK_TAGS
    | {"beilage", "beilagen", "vorspeise", "vorspeisen", "dip", "dips", "sauce", "saucen"}
)
MAIN_TAGS = frozenset(
    {"hauptgericht", "hauptspeise", "hauptgang", "mittagessen", "abendessen", "dinner", "lunch"}
)
STARTER_TAGS = frozenset({"vorspeise", "vorspeisen", "starter", "antipasti", "antipasto"})
SIDE_TAGS = frozenset({"beilage", "beilagen", "side", "dip", "dips", "sauce", "saucen"})
DESSERT_TAGS = frozenset(
    {"dessert", "desserts", "nachtisch", "nachspeise", "suessspeise", "kuchen", "torte"}
)
SNACK_COURSE_TAGS = frozenset({"snack", "snacks", "fingerfood", "party", "knabbern", "gebaeck"})
# second choices: a soup can be a starter, a salad a side
SECONDARY = {COURSE_STARTER: frozenset({"suppe", "salat"}), COURSE_SIDE: frozenset({"salat"})}

# words of dish names (folded) when a recipe or a free item has no course tag
_NAME_COURSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        COURSE_DESSERT,
        (
            "mousse",
            "tiramisu",
            "pudding",
            "panna cotta",
            "creme brulee",
            "parfait",
            "kompott",
            "crumble",
            "eis ",
            "sorbet",
            "bratapfel",
            "dessert",
            "nachtisch",
            "torte",
            "kuchen",
            "muffin",
            "brownie",
            "waffel",
            "rote gruetze",
        ),
    ),
    (
        COURSE_SIDE,
        (
            "salat",
            "rotkohl",
            "kloesse",
            "knoedel",
            "spaetzle",
            "pommes",
            "kroketten",
            "baguette",
            "kraeuterbutter",
            "tzatziki",
            "dip",
            "sauce",
            "sosse",
            "folienkartoffel",
            "maiskolben",
            "grillgemuese",
            "reis",
            "kartoffelpueree",
            "bratkartoffeln",
        ),
    ),
    (
        COURSE_SNACK,
        (
            "chips",
            "popcorn",
            "nachos",
            "salzstangen",
            "erdnuesse",
            "cracker",
            "brezel",
            "fingerfood",
            "spiesse",
            "pizzaschnecken",
            "knabber",
        ),
    ),
)

GENERIC_TEMPLATE = "anlass"
# extras rule: (title, amount, unit, per persons[, course]); amount × ceil(persons / per);
# food (a course other than extra) counts children as half a person
TEMPLATES: dict[str, dict[str, Any]] = {
    "filmabend": {
        "title": "Filmabend",
        "to": "zum Filmabend",
        "emoji": "🎬",
        "time": "20:00",
        "duration_h": 3.0,
        "courses": {COURSE_MAIN: 1, COURSE_SNACK: 1},
        "tags": {
            COURSE_MAIN: ("pizza", "burger", "fingerfood", "party", "amerikanisch", "mexikanisch"),
            COURSE_SNACK: ("snack", "party", "fingerfood", "dip"),
        },
        "names": {
            COURSE_MAIN: ("pizza", "burger", "nachos", "wrap", "quesadilla", "hot dog"),
            COURSE_SNACK: ("nachos", "dip", "popcorn", "chips", "muffin", "brownie"),
        },
        "extras": (
            ("Popcorn", 100, "g", 2, COURSE_SNACK),
            ("Chips", 1, "Tüte", 3, COURSE_SNACK),
            ("Servietten", 1, "Pck.", 20),
        ),
    },
    "grillen": {
        "title": "Grillabend",
        "to": "zum Grillabend",
        "emoji": "🔥",
        "time": "18:00",
        "duration_h": 4.0,
        "courses": {COURSE_MAIN: 2, COURSE_SIDE: 2, COURSE_DESSERT: 1},
        "tags": {
            COURSE_MAIN: ("grillen", "grill", "bbq"),
            COURSE_SIDE: ("salat", "beilage", "dip", "grillen"),
            COURSE_DESSERT: ("dessert", "sommer"),
        },
        "names": {
            COURSE_MAIN: (
                "grill",
                "bratwurst",
                "steak",
                "spiess",
                "burger",
                "wuerstchen",
                "halloumi",
            ),
            COURSE_SIDE: (
                "salat",
                "baguette",
                "kraeuterbutter",
                "tzatziki",
                "dip",
                "maiskolben",
                "grillgemuese",
                "folienkartoffel",
            ),
        },
        "extras": (
            ("Grillkohle", 2.5, "kg", 6),
            ("Grillanzünder", 1, "Pck.", 12),
            ("Grillsoße", 1, "Flasche", 6, COURSE_SIDE),
            ("Servietten", 1, "Pck.", 20),
        ),
    },
    "familienessen": {
        "title": "Familienessen",
        "to": "zum Familienessen",
        "emoji": "👨‍👩‍👧‍👦",
        "time": "12:30",
        "duration_h": 3.0,
        "courses": {COURSE_MAIN: 1, COURSE_SIDE: 1, COURSE_DESSERT: 1},
        "tags": {
            COURSE_MAIN: ("sonntagsessen", "klassiker", "braten", "festlich", "kinder"),
            COURSE_SIDE: ("beilage", "salat", "gemuese"),
            COURSE_DESSERT: ("dessert", "nachtisch", "kuchen", "suess"),
        },
        "names": {COURSE_MAIN: ("braten", "roulade", "schnitzel", "gulasch", "auflauf")},
        "extras": (("Servietten", 1, "Pck.", 20),),
    },
    "weihnachten": {
        "title": "Weihnachtsessen",
        "to": "zum Weihnachtsessen",
        "emoji": "🎄",
        "time": "18:00",
        "duration_h": 4.0,
        "courses": {COURSE_STARTER: 1, COURSE_MAIN: 1, COURSE_SIDE: 2, COURSE_DESSERT: 1},
        "tags": {
            COURSE_STARTER: ("vorspeise", "suppe", "festlich", "weihnachten"),
            COURSE_MAIN: (
                "festlich",
                "weihnachten",
                "braten",
                "gans",
                "ente",
                "wild",
                "sonntagsessen",
            ),
            COURSE_SIDE: ("beilage", "kloesse", "rotkohl"),
            COURSE_DESSERT: ("dessert", "festlich", "weihnachten"),
        },
        "names": {
            COURSE_STARTER: ("suppe", "carpaccio", "lachs", "feldsalat"),
            COURSE_MAIN: (
                "gans",
                "ente",
                "braten",
                "roulade",
                "wild",
                "reh",
                "hirsch",
                "filet",
                "fondue",
                "raclette",
            ),
            COURSE_SIDE: (
                "rotkohl",
                "kloesse",
                "knoedel",
                "kartoffelsalat",
                "rosenkohl",
                "spaetzle",
            ),
            COURSE_DESSERT: (
                "mousse",
                "tiramisu",
                "bratapfel",
                "parfait",
                "creme",
                "panna cotta",
                "lebkuchen",
            ),
        },
        "extras": (("Servietten", 1, "Pck.", 12), ("Kerzen", 1, "Pck.", 12)),
    },
    "silvester": {
        "title": "Silvester",
        "to": "zu Silvester",
        "emoji": "🎆",
        "time": "19:00",
        "duration_h": 6.0,
        "courses": {COURSE_MAIN: 1, COURSE_SNACK: 2},
        "tags": {
            COURSE_MAIN: ("raclette", "fondue", "party", "festlich"),
            COURSE_SNACK: ("party", "fingerfood", "snack", "dip"),
        },
        "names": {
            COURSE_MAIN: ("raclette", "fondue", "buffet"),
            COURSE_SNACK: ("dip", "spiess", "blaetterteig", "muffin"),
        },
        "extras": (
            ("Berliner", 1, "Stück", 1, COURSE_DESSERT),
            ("Wunderkerzen", 1, "Pck.", 6),
            ("Servietten", 1, "Pck.", 20),
        ),
    },
    "geburtstag": {
        "title": "Geburtstag",
        "to": "zum Geburtstag",
        "emoji": "🎂",
        "time": "15:00",
        "duration_h": 4.0,
        "courses": {COURSE_MAIN: 1, COURSE_DESSERT: 1, COURSE_SNACK: 1},
        "tags": {
            COURSE_MAIN: ("party", "kinder", "fingerfood"),
            COURSE_DESSERT: ("kuchen", "backen", "torte", "suess"),
            COURSE_SNACK: ("party", "snack", "fingerfood"),
        },
        "names": {COURSE_DESSERT: ("kuchen", "torte", "muffin", "brownie")},
        "extras": (
            ("Geburtstagskerzen", 1, "Pck.", 30),
            ("Servietten", 1, "Pck.", 20),
            ("Pappteller", 1, "Pck.", 10),
        ),
    },
    "brunch": {
        "title": "Brunch",
        "to": "zum Brunch",
        "emoji": "🥐",
        "time": "10:30",
        "duration_h": 3.0,
        "courses": {COURSE_MAIN: 2, COURSE_SNACK: 1},
        "tags": {
            COURSE_MAIN: ("fruehstueck", "brunch", "eier"),
            COURSE_SNACK: ("fruehstueck", "backen", "suess", "snack"),
        },
        "names": {
            COURSE_MAIN: (
                "ruehrei",
                "omelett",
                "shakshuka",
                "pfannkuchen",
                "pancake",
                "french toast",
                "porridge",
                "overnight oats",
                "quiche",
            ),
            COURSE_SNACK: ("muffin", "brot", "croissant"),
        },
        "extras": (
            ("Brötchen", 2, "Stück", 1, COURSE_SIDE),
            ("Servietten", 1, "Pck.", 20),
        ),
    },
    "raclette": {
        "title": "Raclette-Abend",
        "to": "zum Raclette-Abend",
        "emoji": "🧀",
        "time": "19:00",
        "duration_h": 4.0,
        "courses": {COURSE_SIDE: 1, COURSE_DESSERT: 1},
        "tags": {
            COURSE_SIDE: ("salat", "beilage", "dip"),
            COURSE_DESSERT: ("dessert", "nachtisch"),
        },
        "names": {COURSE_SIDE: ("salat", "dip", "baguette")},
        "extras": (
            ("Raclettekäse", 200, "g", 1, COURSE_MAIN),
            ("Kartoffeln", 250, "g", 1, COURSE_MAIN),
            ("Kochschinken", 80, "g", 1, COURSE_MAIN),
            ("Champignons", 100, "g", 1, COURSE_MAIN),
            ("Gewürzgurken", 1, "Glas", 6, COURSE_SIDE),
            ("Silberzwiebeln", 1, "Glas", 8, COURSE_SIDE),
        ),
    },
    "fondue": {
        "title": "Fondue",
        "to": "zum Fondue",
        "emoji": "🫕",
        "time": "19:00",
        "duration_h": 4.0,
        "courses": {COURSE_SIDE: 2, COURSE_DESSERT: 1},
        "tags": {COURSE_SIDE: ("dip", "sauce", "salat", "beilage")},
        "names": {COURSE_SIDE: ("dip", "sauce", "aioli", "baguette", "salat")},
        "extras": (
            ("Fondue-Fleisch", 200, "g", 1, COURSE_MAIN),
            ("Baguette", 1, "Stück", 3, COURSE_SIDE),
            ("Brennpaste", 1, "Pck.", 8),
        ),
    },
    "party": {
        "title": "Party",
        "to": "zur Party",
        "emoji": "🎉",
        "time": "19:00",
        "duration_h": 5.0,
        "courses": {COURSE_MAIN: 1, COURSE_SNACK: 3},
        "tags": {
            COURSE_MAIN: ("party", "fingerfood", "auflauf"),
            COURSE_SNACK: ("party", "fingerfood", "snack", "dip"),
        },
        "names": {
            COURSE_MAIN: ("chili", "pizza", "wrap", "nudelsalat"),
            COURSE_SNACK: ("dip", "nachos", "spiess", "muffin", "pizzaschnecken"),
        },
        "extras": (
            ("Chips", 1, "Tüte", 4, COURSE_SNACK),
            ("Salzstangen", 1, "Tüte", 6, COURSE_SNACK),
            ("Servietten", 1, "Pck.", 20),
            ("Eiswürfel", 1, "Tüte", 8),
        ),
    },
    "ostern": {
        "title": "Osteressen",
        "to": "zum Osteressen",
        "emoji": "🐣",
        "time": "12:30",
        "duration_h": 4.0,
        "courses": {COURSE_STARTER: 1, COURSE_MAIN: 1, COURSE_SIDE: 1, COURSE_DESSERT: 1},
        "tags": {
            COURSE_STARTER: ("vorspeise", "suppe", "fruehling"),
            COURSE_MAIN: ("lamm", "ostern", "festlich", "fruehling", "braten", "sonntagsessen"),
            COURSE_DESSERT: ("dessert", "kuchen", "ostern"),
        },
        "names": {
            COURSE_STARTER: ("baerlauch", "suppe", "salat"),
            COURSE_MAIN: ("lamm", "braten", "spargel"),
            COURSE_SIDE: ("spargel", "kartoffel", "salat"),
            COURSE_DESSERT: ("osterlamm", "moehrenkuchen", "karottenkuchen", "rhabarber"),
        },
        "extras": (("Eier zum Färben", 2, "Stück", 1), ("Servietten", 1, "Pck.", 20)),
    },
    GENERIC_TEMPLATE: {
        "title": "Anlass",
        "to": "zum Anlass",
        "emoji": "🎉",
        "time": "18:00",
        "duration_h": 3.0,
        "courses": {COURSE_MAIN: 1},
        "tags": {},
        "names": {},
        "extras": (),
    },
}
# spoken / typed words (folded) -> template, longest first when matching
TEMPLATE_WORDS = {
    "filmabend": "filmabend",
    "kinoabend": "filmabend",
    "film abend": "filmabend",
    "serienabend": "filmabend",
    "film": "filmabend",
    "grillabend": "grillen",
    "grillen": "grillen",
    "grillparty": "grillen",
    "grillfest": "grillen",
    "barbecue": "grillen",
    "bbq": "grillen",
    "familienessen": "familienessen",
    "sonntagsessen": "familienessen",
    "familienfeier": "familienessen",
    "weihnachtsessen": "weihnachten",
    "weihnachtsmenue": "weihnachten",
    "weihnachten": "weihnachten",
    "heiligabend": "weihnachten",
    "weihnachtsfeier": "weihnachten",
    "festessen": "weihnachten",
    "silvesterparty": "silvester",
    "silvesteressen": "silvester",
    "silvester": "silvester",
    "geburtstagsfeier": "geburtstag",
    "geburtstagsparty": "geburtstag",
    "kindergeburtstag": "geburtstag",
    "geburtstag": "geburtstag",
    "brunch": "brunch",
    "sonntagsbrunch": "brunch",
    "raclette abend": "raclette",
    "racletteabend": "raclette",
    "raclette": "raclette",
    "fondue abend": "fondue",
    "fondueabend": "fondue",
    "fondue": "fondue",
    "party": "party",
    "feier": "party",
    "fete": "party",
    "osteressen": "ostern",
    "osterbrunch": "ostern",
    "ostern": "ostern",
    "anlass": GENERIC_TEMPLATE,
}
_TEMPLATE_ORDER = sorted(TEMPLATE_WORDS, key=lambda w: (-len(w.split()), -len(w)))

KEEP_DAYS = 365  # occasions are kept this long after their date
EXPORT_PAST_DAYS = 30  # the panel gets occasions from this many days back
MAX_OCCASIONS = 200
MAX_ITEMS = 60
TITLE_MAX = 80
NOTE_MAX = 500
REASON_MAX = 140
MAX_GUESTS = 200
MAX_CHILDREN = 100
DEFAULT_SUGGESTIONS = 5
MAX_SUGGESTIONS = 20
AI_CANDIDATES = 12  # recipes per course the AI may choose from
AI_PRODUCTS = 10  # products per course (snacks, drinks, extras) the AI may choose from
AI_PER_COURSE = 4  # dishes per course the AI may put in (drinks and extras: AI_PER_LIST)
AI_PER_LIST = 6
AI_TIMEOUT = 180  # 1.5.1: the AI thinks about a whole menu (a local model is slow)
AI_PAYLOAD_MAX = 16000
MAX_QUANTITY = 10000.0
PICKER_LIMIT = 30
AUTO_EXTRA = "extra"
AUTO_DRINK = "drink"
_TIME_RE = re.compile(r"^\s*(\d{1,2})(?:\s*[:.]\s*(\d{2}))?\s*(?:uhr)?\s*$", re.IGNORECASE)
_ITEM_FIELDS = (
    "uid",
    "course",
    "recipe_id",
    "product_id",
    "title",
    "name",
    "servings",
    "quantity",
    "unit",
    "alcohol",
    "note",
    "ai",
    "auto",
    "drink",
    "hint",
    "reason",
)


def _error(key: str, **placeholders: Any) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={k: str(v) for k, v in placeholders.items()},
    )


def _text(value: Any, limit: int = TITLE_MAX) -> str:
    return " ".join(str(value or "").split())[:limit]


# ----------------------------------------------------------------------
# Templates and courses
# ----------------------------------------------------------------------


def resolve_template(text: str | None) -> str | None:
    """'Grillabend' / 'grillen' / 'Weihnachtsessen bei Oma' -> template id (None if no
    template is named)."""
    folded = fold(str(text or ""))
    if not folded:
        return None
    if folded in TEMPLATES:
        return folded
    padded = f" {folded} "
    for word in _TEMPLATE_ORDER:
        if f" {word} " in padded or (len(word) > 5 and word in folded.replace(" ", "")):
            return TEMPLATE_WORDS[word]
    return None


def _template_word(text: str) -> bool:
    """True for a plain template word ('grillen', 'Grillabend', 'Weihnachtsessen') – no
    own title like 'Omas Geburtstag'."""
    folded = fold(text)
    return (
        folded in TEMPLATES
        or folded in TEMPLATE_WORDS
        or any(folded == fold(info["title"]) for info in TEMPLATES.values())
    )


def resolve_course(text: str | None) -> str | None:
    """'Nachtisch' / 'dessert' -> course id (None if unknown)."""
    folded = fold(str(text or ""))
    if folded in COURSES:
        return folded
    return COURSE_WORDS.get(folded)


def template_info(template: str | None) -> dict[str, Any]:
    """The template (the generic one for unknown ids)."""
    return TEMPLATES.get(template or "", TEMPLATES[GENERIC_TEMPLATE])


def templates_view() -> list[dict[str, Any]]:
    """Templates for the panel: [{id, title, emoji, time, duration_h, courses, counts}]
    (counts: how many dishes per course the template wants – the panel's "✓ Fehlendes
    übernehmen" fills up to them like apply_menu())."""
    return [
        {
            "id": key,
            "title": info["title"],
            "emoji": info["emoji"],
            "time": info["time"],
            "duration_h": info["duration_h"],
            "courses": list(info["courses"]),
            "counts": dict(info["courses"]),
        }
        for key, info in TEMPLATES.items()
    ]


def courses_view() -> list[dict[str, Any]]:
    """Courses for the panel: [{id, label, emoji}]."""
    return [{"id": c, "label": COURSE_LABELS[c], "emoji": COURSE_EMOJI[c]} for c in COURSES]


def _folded_tags(recipe: dict[str, Any]) -> set[str]:
    return {fold(str(t)) for t in recipe.get("tags") or []}


def _name_course(folded_name: str) -> str | None:
    padded = f" {folded_name} "
    for course, words in _NAME_COURSES:
        if any(word in padded for word in words):
            return course
    return None


def recipe_courses(recipe: dict[str, Any]) -> set[str]:
    """Every course a recipe can be served as (tags first, then its name): a drink is only
    a drink; a main dish tagged "Salat" is also a side, a soup also a starter. 1.5.1: by
    the recipe's kind (kinds.py) – only a meal or a breakfast is a main course, a side or
    component is a side, a dessert a dessert, a snack a snack."""
    from .kinds import (  # the kinds import this module
        KIND_BREAKFAST,
        KIND_COMPONENT,
        KIND_DESSERT,
        KIND_DRINK,
        KIND_MEAL,
        KIND_SIDE,
        KIND_SNACK,
        recipe_kind,
    )

    kind = recipe_kind(recipe)
    if kind == KIND_DRINK:
        return {COURSE_DRINK}
    courses = _tag_courses(recipe)
    courses.discard(COURSE_DRINK)
    if kind == KIND_MEAL:
        courses.add(COURSE_MAIN)
    elif kind != KIND_BREAKFAST:
        courses.discard(COURSE_MAIN)
        if not courses:
            courses.add(
                {
                    KIND_SIDE: COURSE_SIDE,
                    KIND_COMPONENT: COURSE_SIDE,
                    KIND_DESSERT: COURSE_DESSERT,
                    KIND_SNACK: COURSE_SNACK,
                }.get(kind, COURSE_SIDE)
            )
    return courses


def _tag_courses(recipe: dict[str, Any]) -> set[str]:
    """The courses of a recipe by its tags and name (1.5)."""
    tags = _folded_tags(recipe)
    if tags & DRINK_TAGS or (not tags & MAIN_TAGS and is_drink_name(str(recipe.get("name") or ""))):
        return {COURSE_DRINK}
    courses: set[str] = set()
    if tags & MAIN_TAGS:
        courses.add(COURSE_MAIN)
    if tags & STARTER_TAGS:
        courses.add(COURSE_STARTER)
    if tags & SIDE_TAGS:
        courses.add(COURSE_SIDE)
    if tags & DESSERT_TAGS:
        courses.add(COURSE_DESSERT)
    if tags & SNACK_COURSE_TAGS:
        courses.add(COURSE_SNACK)
    if not courses and (by_name := _name_course(fold(str(recipe.get("name") or "")))):
        courses.add(by_name)
    if not courses:
        courses.add(COURSE_MAIN)
    for course, secondary in SECONDARY.items():
        if tags & secondary:
            courses.add(course)
    return courses


def recipe_course(recipe: dict[str, Any]) -> str:
    """The main course of a recipe: drink, main, dessert, starter, side or snack."""
    courses = recipe_courses(recipe)
    tags = _folded_tags(recipe)
    for course in (COURSE_DRINK, COURSE_MAIN):
        if course in courses:
            return course
    for course, tagset in (
        (COURSE_DESSERT, DESSERT_TAGS),
        (COURSE_STARTER, STARTER_TAGS),
        (COURSE_SIDE, SIDE_TAGS),
        (COURSE_SNACK, SNACK_COURSE_TAGS),
    ):
        if course in courses and tags & tagset:
            return course
    return next(c for c in COURSES if c in courses)


def is_drink_name(name: str) -> bool:
    """True for names of drinks ('Apfelschorle', 'Glühwein', 'Kinderpunsch', 'Cola')."""
    folded = fold(name)
    if not folded:
        return False
    if any(fold(d["title"]) == folded or fold(d["name"]) == folded for d in DRINKS.values()):
        return True
    words = (
        "schorle",
        "limonade",
        "limo",
        "saft",
        "punsch",
        "bowle",
        "cocktail",
        "mocktail",
        "lassi",
        "smoothie",
        "eistee",
        "kakao",
        "heisse schokolade",
        "mineralwasser",
        "cola",
        "spritz",
    )
    if any(food in folded for food in _FOOD_WORDS):
        return False
    padded = f" {folded} "
    if any(f" {word} " in padded or folded.endswith(word) for word in words):
        return True
    return is_alcoholic(name)


# a dish named after a drink is still a dish ("Kakao-Bananenbrot", "Rotweinkuchen")
_FOOD_WORDS = (
    "kuchen",
    "brot",
    "muffin",
    "torte",
    "pudding",
    "creme",
    "sauce",
    "sosse",
    "gelee",
    "porridge",
    "oats",
    "pancake",
    "waffel",
    "braten",
    "gulasch",
    "risotto",
    "suppe",
    "eis",
    "huhn",
    "haehnchen",
    "fleisch",
    "fisch",
    "kekse",
    "plaetzchen",
)


def guess_course(title: str) -> str:
    """The course of a free item: drink, a non-food extra, else by its name, else main."""
    if is_drink_name(title):
        return COURSE_DRINK
    if is_nonfood_category(guess_category(title)) or fold(title) in _EXTRA_WORDS:
        return COURSE_EXTRA
    return _name_course(fold(title)) or COURSE_MAIN


_EXTRA_WORDS = {
    fold(rule[0])
    for info in TEMPLATES.values()
    for rule in info["extras"]
    if len(rule) < 5 or rule[4] == COURSE_EXTRA
}


# the extras of the templates are fixed texts of the Essensplaner, not typed by anybody
_TEMPLATE_TITLES = {fold(rule[0]) for info in TEMPLATES.values() for rule in info["extras"]}


# ----------------------------------------------------------------------
# Occasions
# ----------------------------------------------------------------------


def servings_of(occasion: dict[str, Any]) -> int:
    """Default servings of the dishes: guests + half a serving per child."""
    guests = int(occasion.get("guests") or 0)
    children = int(occasion.get("children") or 0)
    return max(1, math.ceil(guests + children / 2 - 1e-9))


def persons_of(occasion: dict[str, Any]) -> int:
    """Guests and children (extras like napkins count everybody)."""
    return max(1, int(occasion.get("guests") or 0) + int(occasion.get("children") or 0))


def occasion_date(occasion: dict[str, Any]) -> date:
    """The occasion's date."""
    return date.fromisoformat(str(occasion["date"])[:10])


def occasion_start(occasion: dict[str, Any]) -> datetime:
    """Local start (an occasion without time: the template's time)."""
    parsed = dt_util.parse_time(
        str(occasion.get("time") or template_info(occasion.get("template"))["time"])
    )
    return datetime.combine(
        occasion_date(occasion), parsed or time(18, 0), tzinfo=dt_util.get_default_time_zone()
    )


def occasion_end(occasion: dict[str, Any]) -> datetime:
    """Local end (start + duration; an occasion without time lasts the whole day)."""
    if not occasion.get("time"):
        return datetime.combine(
            occasion_date(occasion) + timedelta(days=1),
            time(0, 0),
            tzinfo=dt_util.get_default_time_zone(),
        )
    hours = float(
        occasion.get("duration_h") or template_info(occasion.get("template"))["duration_h"]
    )
    return occasion_start(occasion) + timedelta(hours=hours)


def occasion_label(occasion: dict[str, Any]) -> str:
    """'🎬 Filmabend' (shopping items name it as their "recipe")."""
    emoji = template_info(occasion.get("template"))["emoji"]
    return f"{emoji} {occasion.get('title') or ''}".strip()


def parse_time_text(value: Any) -> str | None:
    """'20:00', '20 Uhr', '19.30' -> 'HH:MM'; '' / None -> None; else invalid_time."""
    if value in (None, ""):
        return None
    if isinstance(value, time):
        return value.strftime("%H:%M")
    match = _TIME_RE.match(str(value))
    if match:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
        if hour < 24 and minute < 60:
            return f"{hour:02d}:{minute:02d}"
    raise _error("invalid_time", time=value)


def _int(value: Any, low: int, high: int, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _date(manager: EssensplanerManager, value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return parse_date(str(value or ""), manager.today())[0]
    except ValueError as err:
        raise _error("invalid_date", date=value) from err


def require_occasion(manager: EssensplanerManager, occasion_id: str) -> dict[str, Any]:
    """An occasion by id or occasion_not_found."""
    found = manager.occasions.get(str(occasion_id or ""))
    if found is None:
        raise _error("occasion_not_found", occasion=occasion_id)
    return found


def resolve_occasion(
    manager: EssensplanerManager, text: str | None = None, day: date | None = None
) -> dict[str, Any]:
    """An occasion by id, title, template word ('Grillabend') and/or date – the next one
    from today first, else the latest. occasion_not_found."""
    raw = str(text or "").strip()
    if raw and raw in manager.occasions:
        return manager.occasions[raw]
    today = manager.today().isoformat()
    candidates = list(manager.occasions.values())
    if day is not None:
        same_day = [o for o in candidates if o.get("date") == day.isoformat()]
        near = [
            o for o in candidates if abs((occasion_date(o) - day).days) <= 1 and o not in same_day
        ]
        candidates = same_day or near
    if raw:
        folded = fold(raw)
        template = resolve_template(raw)
        exact = [o for o in candidates if fold(o.get("title") or "") == folded]
        by_template = [o for o in candidates if template and o.get("template") == template]
        contains = [
            o
            for o in candidates
            if folded
            and (folded in fold(o.get("title") or "") or fold(o.get("title") or "") in folded)
        ]
        candidates = exact or by_template or contains
    if not candidates:
        raise _error("occasion_not_found", occasion=raw or (day.isoformat() if day else ""))
    upcoming = sorted((o for o in candidates if o["date"] >= today), key=lambda o: o["date"])
    if upcoming:
        return upcoming[0]
    return max(candidates, key=lambda o: o["date"])


def occasions_between(manager: EssensplanerManager, start: date, end: date) -> list[dict[str, Any]]:
    """Occasions from start to end (inclusive), sorted by date and time."""
    first, last = start.isoformat(), end.isoformat()
    found = [o for o in manager.occasions.values() if first <= str(o.get("date")) <= last]
    found.sort(key=lambda o: (o["date"], o.get("time") or ""))
    return found


def occasions_on(manager: EssensplanerManager, day: date) -> list[dict[str, Any]]:
    """Occasions of one day."""
    return occasions_between(manager, day, day)


def next_occasion(
    manager: EssensplanerManager, now: datetime | None = None
) -> dict[str, Any] | None:
    """The running or next occasion (within a year)."""
    now = now or dt_util.now()
    upcoming = occasions_between(
        manager, now.date() - timedelta(days=2), now.date() + timedelta(days=366)
    )
    running = [o for o in upcoming if occasion_end(o) >= now]
    return min(running, key=occasion_start) if running else None


def _new_id(manager: EssensplanerManager) -> str:
    while True:
        new = uuid.uuid4().hex[:8]
        if new not in manager.occasions:
            return new


def _match_recipe(manager: EssensplanerManager, text: str) -> dict[str, Any] | None:
    """A recipe named like a dish ('Kartoffelsalat'): the exact name, else the shortest
    recipe whose name contains all its words (no fuzzy guess – a free item is better than
    the wrong recipe)."""
    if not text:
        return None
    if (recipe := manager.recipe(text)) is not None:
        return recipe
    if (recipe := manager.get_recipe_by_name(text)) is not None:
        return recipe
    words = fold(text).split()
    if not words:
        return None
    found = [
        r for r in manager.recipes.values() if all(f" {w}" in f" {fold(r['name'])}" for w in words)
    ]
    return min(found, key=lambda r: len(r["name"])) if found else None


def normalize_item(
    manager: EssensplanerManager,
    raw: Any,
    course: str | None = None,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """An occasion item from a text or dict {uid?, course?, recipe_id? | recipe? |
    product_id?, title?, servings?, quantity?, unit?, alcohol?, note?}: a recipe (title =
    recipe name), a product (title = product title, quantity = packs) or free text.
    Errors recipe_not_found, product_not_found, invalid_course, name_required."""
    if isinstance(raw, str):
        raw = {"title": raw}
    if not isinstance(raw, dict):
        raise _error("name_required")
    title = _text(raw.get("title") or raw.get("name"))
    recipe = None
    product = None
    if raw.get("recipe_id"):
        recipe = manager.recipe(str(raw["recipe_id"]))
        if recipe is None:
            raise _error("recipe_not_found", name=raw["recipe_id"])
    elif raw.get("recipe"):
        recipe = manager.resolve_recipe(name=str(raw["recipe"]))
    if raw.get("product_id"):
        from .products import product_title, require_product  # imports the manager

        product = require_product(manager, str(raw["product_id"]))
        title = title or product_title(product)
    if recipe is not None:
        title = recipe["name"]
    if not title:
        raise _error("name_required")
    wanted = raw.get("course") or course
    if wanted:
        resolved = resolve_course(str(wanted))
        if resolved is None:
            raise _error("invalid_course", course=wanted)
        wanted = resolved
    else:
        wanted = recipe_course(recipe) if recipe is not None else guess_course(title)
    old = existing or {}
    item: dict[str, Any] = {
        "uid": str(raw.get("uid") or old.get("uid") or uuid.uuid4().hex[:12]),
        "course": wanted,
        "title": title,
    }
    if recipe is not None:
        item["recipe_id"] = recipe["id"]
        servings = _int(raw.get("servings"), 1, 500, 0)
        if servings:
            item["servings"] = servings
    if product is not None:
        item["product_id"] = product["id"]
    quantity = _float(raw.get("quantity"))
    if recipe is None and quantity is not None and quantity > 0:
        if product is not None:
            quantity = float(max(1, math.ceil(quantity - 1e-9)))  # whole packs
        item["quantity"] = round(min(quantity, MAX_QUANTITY), 3)
        unit = normalize_unit(str(raw.get("unit") or "").strip())
        if product is None and unit:
            item["unit"] = unit[:12]
    if recipe is None and product is None and raw.get("name") and raw.get("title"):
        name = _text(raw.get("name"))
        if name and name != title:
            item["name"] = name  # what is bought ("Rotwein" for "Rotwein, leicht")
    if wanted == COURSE_DRINK:
        said = raw.get("alcohol")
        item["alcohol"] = bool(said) if isinstance(said, bool) else is_alcoholic(title)
    if note := _text(raw.get("note"), NOTE_MAX):
        item["note"] = note
    if raw.get("ai") is True:
        item["ai"] = True
    if hint := _text(raw.get("hint"), REASON_MAX):
        item["hint"] = hint
    if reason := _text(raw.get("reason"), REASON_MAX):
        item["reason"] = reason  # 1.5.1: why the AI chose it (shown under the item)
    drink = raw.get("drink") or old.get("drink")
    if isinstance(drink, str) and drink in DRINKS:
        item["drink"] = drink
    auto = raw.get("auto") if "auto" in raw else old.get("auto")
    if auto in (AUTO_EXTRA, AUTO_DRINK):
        changed = old and "quantity" in raw and _float(raw.get("quantity")) != old.get("quantity")
        if not changed:
            item["auto"] = auto  # recomputed when the number of guests changes
    return item


def _items(
    manager: EssensplanerManager,
    raws: Any,
    existing: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    if raws is None:
        return []
    if isinstance(raws, (str, dict)):
        raws = [raws]
    by_uid = {i.get("uid"): i for i in existing or []}
    items: list[dict[str, Any]] = []
    for raw in list(raws)[:MAX_ITEMS]:
        uid = raw.get("uid") if isinstance(raw, dict) else None
        items.append(normalize_item(manager, raw, existing=by_uid.get(uid)))
    return items


def _touch(manager: EssensplanerManager, occasion: dict[str, Any]) -> None:
    occasion["updated"] = dt_util.utcnow().isoformat()
    prune_occasions(manager)
    manager.occasions_changed()


def create_occasion(
    manager: EssensplanerManager,
    template: str | None = None,
    day: date | str | None = None,
    time_text: str | None = None,
    guests: int | None = None,
    children: int | None = None,
    title: str | None = None,
    auto_fill: bool = False,
    duration_h: float | None = None,
    notes: str | None = None,
    items: Any = None,
    save: bool = True,
) -> dict[str, Any]:
    """A new occasion. template: id or word ('Grillabend'; else the title names it, else
    the generic "Anlass"); title default: the template's title; time default: the
    template's; guests default: the default servings. auto_fill: dishes per course (rule
    suggestions), drinks and the template's extras. Errors name_required,
    invalid_template, invalid_date, invalid_time."""
    if template:
        found = resolve_template(template)
        if found is None:
            if title:
                raise _error("invalid_template", template=template)
            title = str(template)
        elif not title and not _template_word(str(template)):
            title = str(template)  # "Omas Geburtstag": the template and the title
        template = found
    title = _text(title)
    template = template or resolve_template(title) or GENERIC_TEMPLATE
    info = TEMPLATES[template]
    title = title or info["title"]
    if not title:
        raise _error("name_required")
    now = dt_util.utcnow().isoformat()
    duration = _float(duration_h) or info["duration_h"]
    occasion: dict[str, Any] = {
        "id": _new_id(manager),
        "title": title,
        "template": template,
        "date": _date(manager, day if day is not None else manager.today()).isoformat(),
        "time": parse_time_text(time_text) if time_text not in (None, "") else info["time"],
        "duration_h": round(min(max(duration, 0.5), 48.0), 2),
        "guests": _int(guests, 1, MAX_GUESTS, manager.default_servings),
        "children": _int(children, 0, MAX_CHILDREN, 0),
        "items": _items(manager, items),
        "notes": _text(notes, NOTE_MAX),
        "created": now,
        "updated": now,
    }
    manager.occasions[occasion["id"]] = occasion
    if auto_fill:
        fill_occasion(manager, occasion)
    if save:
        _touch(manager, occasion)
    return occasion


def update_occasion(
    manager: EssensplanerManager, occasion_id: str, data: dict[str, Any]
) -> dict[str, Any]:
    """Change an occasion: title, template, date, time ("" = all day), duration_h, guests,
    children, notes, items (replaces all), add_items, remove_items (uids or titles),
    update_items (1.5.1: amounts and products of single items, _change_item()).
    Quantities of automatic drinks and extras follow the number of guests."""
    occasion = require_occasion(manager, occasion_id)
    before = (occasion.get("guests"), occasion.get("children"), occasion.get("duration_h"))
    if "title" in data and data["title"] is not None:
        title = _text(data["title"])
        if not title:
            raise _error("name_required")
        occasion["title"] = title
    if data.get("template"):
        template = resolve_template(str(data["template"]))
        if template is None:
            raise _error("invalid_template", template=data["template"])
        occasion["template"] = template
    if data.get("date") not in (None, ""):
        occasion["date"] = _date(manager, data["date"]).isoformat()
    if "time" in data:
        occasion["time"] = parse_time_text(data["time"])
    if data.get("duration_h") not in (None, ""):
        duration = _float(data["duration_h"])
        if duration:
            occasion["duration_h"] = round(min(max(duration, 0.5), 48.0), 2)
    if data.get("guests") not in (None, ""):
        occasion["guests"] = _int(data["guests"], 1, MAX_GUESTS, occasion["guests"])
    if data.get("children") not in (None, ""):
        occasion["children"] = _int(data["children"], 0, MAX_CHILDREN, occasion["children"])
    if "notes" in data and data["notes"] is not None:
        occasion["notes"] = _text(data["notes"], NOTE_MAX)
    if data.get("items") is not None:
        occasion["items"] = _items(manager, data["items"], occasion.get("items"))
    if data.get("remove_items"):
        remove = data["remove_items"]
        for value in [remove] if isinstance(remove, str) else list(remove):
            _remove(occasion, str(value))
    if data.get("add_items"):
        added = _items(manager, data["add_items"])
        occasion["items"] = (occasion.get("items") or []) + added
        del occasion["items"][MAX_ITEMS:]
    if data.get("update_items"):
        changes = data["update_items"]
        for change in [changes] if isinstance(changes, dict) else list(changes):
            _change_item(manager, occasion, change)
    after = (occasion.get("guests"), occasion.get("children"), occasion.get("duration_h"))
    if after != before:
        rescale_auto_items(manager, occasion)
    _touch(manager, occasion)
    return occasion


def _pack_base(product: dict[str, Any]) -> tuple[float, str] | None:
    from .products import product_pack  # imports the manager

    pack = product_pack(product)
    if not pack:
        return None
    amount, base = to_base(float(pack[0]), normalize_unit(pack[1]))
    return (amount, base) if amount else None


def packs_for(item: dict[str, Any], product: dict[str, Any]) -> int | None:
    """Whole packs of a product for an item's amount ("Cola 5 l", 1,5 l bottles: 4)."""
    if not item.get("quantity"):
        return None
    amount, base = to_base(float(item["quantity"]), normalize_unit(str(item.get("unit") or "")))
    pack = _pack_base(product)
    if not amount or pack is None or pack[1] != base:
        return None
    return max(1, math.ceil(amount / pack[0] - 1e-9))


def _amount_of_packs(item: dict[str, Any], product: dict[str, Any]) -> tuple[float, str] | None:
    """The amount of an item's packs in the product's unit (3 × 1,5 l: 4,5 l)."""
    pack = _pack_base(product)
    if pack is None:
        return None
    amount = pack[0] * max(1.0, float(item.get("quantity") or 1))
    if pack[1] in ("ml", "g") and amount >= 1000:
        return round(amount / 1000, 3), "l" if pack[1] == "ml" else "kg"
    return round(amount, 3), pack[1]


def _change_item(manager: EssensplanerManager, occasion: dict[str, Any], change: Any) -> None:
    """One item changed in place (update_items, 1.5.1 – the amounts in the editor):
    {uid, servings? (None = the occasion's), quantity?, unit?, product_id? (None/"" = no
    product), title?, note?}. Linking a product turns the amount into its packs, unlinking
    back into an amount; a changed amount no longer follows the guests. Errors
    occasion_item_not_found, product_not_found, name_required."""
    if not isinstance(change, dict):
        return
    uid = str(change.get("uid") or "")
    items = occasion.setdefault("items", [])
    index = next((n for n, i in enumerate(items) if i.get("uid") == uid), None)
    if index is None:
        raise _error("occasion_item_not_found", item=uid, occasion=occasion["title"])
    old = items[index]
    raw: dict[str, Any] = {k: v for k, v in old.items() if k in _ITEM_FIELDS}
    for key in ("servings", "quantity", "unit", "title", "note"):
        if key in change:
            raw[key] = change[key]
    if "product_id" in change:
        from .products import _store_of, require_product  # imports the manager

        wanted = change.get("product_id")
        if wanted:
            product = require_product(manager, str(wanted))
            if product["id"] != old.get("product_id"):
                raw["product_id"] = product["id"]
                if "quantity" not in change:
                    raw["quantity"] = packs_for(old, product) or 1
                raw.pop("unit", None)
                raw["auto"] = None  # packs do not follow the guests
                if old.get("name") and "title" not in change:
                    raw["title"] = old["name"]  # "Rotwein" (bought) for "Rotwein, leicht"
        elif old.get("product_id"):
            store = _store_of(manager)
            product = store.get(old["product_id"]) if store is not None else None
            raw.pop("product_id", None)
            raw["auto"] = None
            if "quantity" not in change:
                amount = _amount_of_packs(old, product) if product else None
                raw["quantity"], raw["unit"] = amount if amount else (None, "")
    if "quantity" in change and change.get("quantity") in (None, ""):
        raw.pop("quantity", None)
    items[index] = normalize_item(manager, raw, existing=old)


def save_occasion(manager: EssensplanerManager, data: dict[str, Any]) -> dict[str, Any]:
    """Create (no id) or change (id) an occasion from a dict (websocket / service)."""
    if data.get("id"):
        return update_occasion(manager, str(data["id"]), data)
    return create_occasion(
        manager,
        template=data.get("template"),
        day=data.get("date"),
        time_text=data.get("time"),
        guests=data.get("guests"),
        children=data.get("children"),
        title=data.get("title"),
        auto_fill=bool(data.get("auto_fill", False)),
        duration_h=data.get("duration_h"),
        notes=data.get("notes"),
        items=[*(data.get("items") or []), *(data.get("add_items") or [])] or None,
    )


def delete_occasion(manager: EssensplanerManager, occasion_id: str) -> dict[str, Any]:
    """Remove an occasion (its shopping items stay)."""
    occasion = require_occasion(manager, occasion_id)
    del manager.occasions[occasion["id"]]
    manager.occasions_changed()
    return occasion


def _remove(occasion: dict[str, Any], value: str) -> dict[str, Any] | None:
    items = occasion.get("items") or []
    found = next((i for i in items if i.get("uid") == value), None)
    if found is None:
        folded = fold(value)
        found = next((i for i in items if fold(i.get("title") or "") == folded), None)
    if found is None and value:
        folded = fold(value)
        found = next((i for i in items if folded and folded in fold(i.get("title") or "")), None)
    if found is not None:
        items.remove(found)
    return found


def add_item(
    manager: EssensplanerManager, occasion_id: str, raw: Any, course: str | None = None
) -> dict[str, Any]:
    """Add a dish, drink or extra ('Kartoffelsalat': the recipe of that name, else free
    text; the course from the recipe or the name)."""
    occasion = require_occasion(manager, occasion_id)
    if isinstance(raw, str):
        recipe = _match_recipe(manager, raw)
        raw = {"recipe_id": recipe["id"]} if recipe is not None else {"title": raw}
    item = normalize_item(manager, raw, course)
    occasion.setdefault("items", []).append(item)
    del occasion["items"][MAX_ITEMS:]
    _touch(manager, occasion)
    return item


def remove_item(manager: EssensplanerManager, occasion_id: str, value: str) -> dict[str, Any]:
    """Remove an item by uid or title; occasion_item_not_found."""
    occasion = require_occasion(manager, occasion_id)
    found = _remove(occasion, value)
    if found is None:
        raise _error("occasion_item_not_found", item=value, occasion=occasion["title"])
    _touch(manager, occasion)
    return found


def prune_occasions(manager: EssensplanerManager) -> int:
    """Drop occasions more than KEEP_DAYS in the past (and the oldest above
    MAX_OCCASIONS). Returns the number removed."""
    limit = (manager.today() - timedelta(days=KEEP_DAYS)).isoformat()
    old = [k for k, o in manager.occasions.items() if str(o.get("date") or "") < limit]
    for key in old:
        del manager.occasions[key]
    extra = len(manager.occasions) - MAX_OCCASIONS
    if extra > 0:
        for key in sorted(manager.occasions, key=lambda k: manager.occasions[k]["date"])[:extra]:
            del manager.occasions[key]
        return len(old) + extra
    return len(old)


def load_occasions(value: Any) -> dict[str, dict[str, Any]]:
    """Stored occasions (missing in data before 1.5: none)."""
    if not isinstance(value, dict):
        return {}
    found: dict[str, dict[str, Any]] = {}
    for key, occasion in value.items():
        if not isinstance(occasion, dict) or not occasion.get("date"):
            continue
        try:
            date.fromisoformat(str(occasion["date"])[:10])
        except ValueError:
            continue
        occasion.setdefault("id", str(key))
        occasion["items"] = [i for i in occasion.get("items") or [] if isinstance(i, dict)]
        found[str(occasion["id"])] = occasion
    return found


# ----------------------------------------------------------------------
# Extras, drinks and suggestions
# ----------------------------------------------------------------------


def _round_quantity(amount: float, unit: str) -> float:
    if unit == "g":
        return float(math.ceil(amount / 50 - 1e-9) * 50)
    if unit in ("kg", "l"):
        return math.ceil(amount * 2 - 1e-9) / 2
    return float(math.ceil(amount - 1e-9))


def extra_quantity(rule: tuple[Any, ...], occasion: dict[str, Any]) -> float:
    """Quantity of a template extra for the occasion's guests."""
    _title, amount, unit, per, *rest = rule
    course = rest[0] if rest else COURSE_EXTRA
    people = persons_of(occasion) if course == COURSE_EXTRA else servings_of(occasion)
    return _round_quantity(float(amount) * math.ceil(people / per - 1e-9), unit)


def template_extras(occasion: dict[str, Any]) -> list[dict[str, Any]]:
    """The template's extras for the occasion (items with auto "extra")."""
    found = []
    for rule in template_info(occasion.get("template"))["extras"]:
        title, _amount, unit, _per, *rest = rule
        found.append(
            {
                "course": rest[0] if rest else COURSE_EXTRA,
                "title": title,
                "quantity": extra_quantity(rule, occasion),
                "unit": unit,
                "auto": AUTO_EXTRA,
            }
        )
    return found


def _occasion_dishes(
    manager: EssensplanerManager, occasion: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str], set[str]]:
    recipes: list[dict[str, Any]] = []
    titles: list[str] = []
    courses: set[str] = set()
    for item in occasion.get("items") or []:
        if item.get("course") in (COURSE_DRINK, COURSE_EXTRA):
            continue
        courses.add(item.get("course") or COURSE_MAIN)
        recipe = manager.recipe(item.get("recipe_id"))
        if recipe is not None:
            recipes.append(recipe)
        elif item.get("title"):
            titles.append(str(item["title"]))
    return recipes, titles, courses


def occasion_drinks(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    alcohol: bool | None = None,
    count: int | None = None,
) -> dict[str, Any]:
    """Drink suggestions for the occasion's dishes, template, season and guests."""
    recipes, titles, courses = _occasion_dishes(manager, occasion)
    return suggest_drinks(
        manager,
        recipes=recipes,
        titles=titles,
        template=occasion.get("template"),
        day=occasion_date(occasion),
        alcohol=alcohol,
        guests=int(occasion.get("guests") or 0),
        children=int(occasion.get("children") or 0),
        hours=float(occasion.get("duration_h") or 0) or None,
        count=count or 5,
        courses=courses,
    )


def drink_item(drink: dict[str, Any]) -> dict[str, Any]:
    """An occasion item of a suggested drink."""
    item: dict[str, Any] = {
        "course": COURSE_DRINK,
        "title": drink["title"],
        "alcohol": bool(drink.get("alcohol")),
    }
    if drink.get("name") and drink["name"] != drink["title"]:
        item["name"] = drink["name"]
    if drink.get("recipe_id"):
        item["recipe_id"] = drink["recipe_id"]
    elif drink.get("quantity"):
        item["quantity"] = drink["quantity"]
        item["unit"] = drink.get("unit") or "l"
    if drink.get("id"):
        item["drink"] = drink["id"]
        item["auto"] = AUTO_DRINK
    if drink.get("hint"):
        item["hint"] = drink["hint"]
    if drink.get("ai"):
        item["ai"] = True
    return item


def rescale_auto_items(manager: EssensplanerManager, occasion: dict[str, Any]) -> None:
    """Quantities of automatic extras and drinks after guests, children or duration
    changed (items the user changed keep theirs)."""
    rules = {fold(r[0]): r for r in template_info(occasion.get("template"))["extras"]}
    drinks = []
    for item in occasion.get("items") or []:
        if item.get("auto") == AUTO_EXTRA and (rule := rules.get(fold(item.get("title") or ""))):
            item["quantity"] = extra_quantity(rule, occasion)
        elif item.get("auto") == AUTO_DRINK and item.get("drink") in DRINKS and "quantity" in item:
            info = DRINKS[item["drink"]]
            drinks.append(
                {
                    "id": item["drink"],
                    "alcohol": info["alcohol"],
                    "kids": info.get("kids"),
                    "_item": item,
                }
            )
    if drinks:
        drink_quantities(
            drinks,
            int(occasion.get("guests") or 0),
            int(occasion.get("children") or 0),
            float(occasion.get("duration_h") or 0) or None,
        )
        for drink in drinks:
            if drink.get("quantity"):
                drink["_item"]["quantity"] = drink["quantity"]


def _template_hits(template: str | None, course: str, recipe: dict[str, Any]) -> int:
    info = template_info(template)
    tags = set(info["tags"].get(course, ()))
    names = info["names"].get(course, ())
    hits = len(_folded_tags(recipe) & tags)
    name = f" {fold(recipe.get('name') or '')} "
    hits += sum(1 for word in names if word in name)
    return hits


def _wants_template(template: str | None, course: str) -> bool:
    info = template_info(template)
    return bool(info["tags"].get(course) or info["names"].get(course))


def suggest_course(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    course: str,
    count: int = DEFAULT_SUGGESTIONS,
    exclude: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Recipes for one course of an occasion, best first: the planning weights (favourite,
    rating, not cooked lately, offers – manager._suggest_weight()) × how well the course
    fits × the template (a barbecue prefers grill dishes). Recipes already in the occasion,
    excluded ones and drinks (see occasion_drinks()) are left out.
    [{recipe summary, recipe_id, title, course, cost, servings, reasons, score}]."""
    if course not in DISH_COURSES:
        return []
    day = occasion_date(occasion)
    servings = servings_of(occasion)
    used = {i.get("recipe_id") for i in occasion.get("items") or []} | set(exclude or ())
    template = occasion.get("template")
    ctx = manager._suggest_context(day, servings=servings, budget=False, variety=False)
    info = template_info(template)
    scored: list[tuple[float, dict[str, Any], int]] = []
    for recipe in manager.recipes.values():
        # 1.5.1: diet and allergies are hard for occasions, missing devices only count less
        if recipe["id"] in used or manager.is_excluded(recipe, devices=False):
            continue
        courses = recipe_courses(recipe)
        if course not in courses:
            continue
        weight = manager._suggest_weight(recipe, ctx)
        if missing_devices(recipe, manager.profile.kitchen):
            weight *= 0.4
        weight *= 1.0 if recipe_course(recipe) == course else 0.6
        hits = _template_hits(template, course, recipe)
        if hits:
            weight *= 1 + min(hits, 4)
        elif _wants_template(template, course):
            weight *= 0.5
        scored.append((weight, recipe, hits))
    scored.sort(key=lambda s: (-s[0], fold(s[1]["name"])))
    result = []
    for weight, recipe, hits in scored[: max(1, min(int(count), MAX_SUGGESTIONS))]:
        cost = manager.recipe_cost(recipe, servings, day)
        reasons = []
        if recipe.get("favorite"):
            reasons.append("⭐ Favorit")
        if hits:
            reasons.append(f"{info['emoji']} passt zu {info['title']}")
        if ctx.get("season"):  # 1.5: "🍂 Saison: Kürbis", "🕯️ Adventszeit"
            reasons.extend(recipe_season(manager, recipe, day)["hints"])
        if cost["on_offer"]:
            offers = ", ".join(o["ingredient"] for o in cost["on_offer"][:2])
            reasons.append(f"🏷️ Angebot: {offers}")
        result.append(
            {
                **manager.recipe_summary(recipe),
                "recipe_id": recipe["id"],
                "title": recipe["name"],
                "course": course,
                "cost": cost["total"],
                "servings": servings,
                "reasons": reasons,
                "score": round(weight, 3),
            }
        )
    return result


def suggest_menu(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    courses: list[str] | None = None,
    count: int = DEFAULT_SUGGESTIONS,
    exclude: set[str] | None = None,
    alcohol: bool | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Rule suggestions per course: dishes (suggest_course()), drinks (occasion_drinks())
    and the template's extras that are missing. courses default: the template's dish
    courses, drinks and extras."""
    wanted = courses or [
        *template_info(occasion.get("template"))["courses"],
        COURSE_DRINK,
        COURSE_EXTRA,
    ]
    menu: dict[str, list[dict[str, Any]]] = {}
    for course in wanted:
        if course == COURSE_DRINK:
            drinks = occasion_drinks(manager, occasion, alcohol=alcohol)["drinks"]
            menu[course] = [
                {
                    **drink_item(d),
                    **{k: d[k] for k in ("reason", "kids", "offer", "bottles") if k in d},
                }
                for d in drinks
            ]
        elif course == COURSE_EXTRA:
            have = {fold(i.get("title") or "") for i in occasion.get("items") or []}
            menu[course] = [e for e in template_extras(occasion) if fold(e["title"]) not in have]
        elif course in DISH_COURSES:
            menu[course] = suggest_course(manager, occasion, course, count, exclude)
    return menu


def apply_menu(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    menu: dict[str, list[dict[str, Any]]],
    course: str | None = None,
) -> list[dict[str, Any]]:
    """Put suggestions into the occasion: per dish course as many as the template wants
    that are still missing (one with an explicit course), the drinks when it has none yet,
    the missing extras. Returns the added items (the caller saves)."""
    counts = template_info(occasion.get("template"))["courses"]
    items = occasion.setdefault("items", [])
    added: list[dict[str, Any]] = []
    for name, suggestions in menu.items():
        if course and name != course:
            continue
        present = [i for i in items if i.get("course") == name]
        if name == COURSE_DRINK:
            if present and not course:
                continue
            have = {fold(i.get("title") or "") for i in present}
            chosen = [s for s in suggestions if fold(s["title"]) not in have]
        elif name == COURSE_EXTRA:
            chosen = list(suggestions)
        else:
            need = 1 if course else max(0, int(counts.get(name, 1)) - len(present))
            chosen = suggestions[:need]
        for suggestion in chosen:
            if suggestion.get("recipe_id") and suggestion["recipe_id"] in {
                i.get("recipe_id") for i in items
            }:
                continue  # 1.5.1: a pizza is not the main and a snack at once
            # the occasion's servings (a recipe summary carries the recipe's own) – the
            # AI's own amount stays (servings_ai)
            raw = {
                k: v
                for k, v in suggestion.items()
                if k in _ITEM_FIELDS and k not in ("uid", "servings")
            }
            if suggestion.get("ai") and suggestion.get("servings_ai"):
                raw["servings"] = suggestion["servings_ai"]
            raw["course"] = suggestion.get("course") or name
            item = normalize_item(manager, raw)
            items.append(item)
            added.append(item)
    del items[MAX_ITEMS:]
    return added


def fill_occasion(manager: EssensplanerManager, occasion: dict[str, Any]) -> list[dict[str, Any]]:
    """Auto fill (a new occasion, "Plane einen Filmabend"): the dishes the template wants,
    then drinks for them and the extras."""
    dishes = [c for c in template_info(occasion.get("template"))["courses"]]
    added = apply_menu(manager, occasion, suggest_menu(manager, occasion, dishes))
    added += apply_menu(
        manager, occasion, suggest_menu(manager, occasion, [COURSE_DRINK, COURSE_EXTRA])
    )
    return added


# ----------------------------------------------------------------------
# Costs and shopping
# ----------------------------------------------------------------------


def _item_name(item: dict[str, Any]) -> str:
    return str(item.get("name") or item.get("title") or "")


def _free_cost(
    manager: EssensplanerManager,
    name: str,
    quantity: float | None,
    unit: str,
    day: date,
) -> float | None:
    key = ingredient_key(name)
    if not key:
        return None
    best, regular = manager.best_price(name, day)
    amounts: dict[str, float] = {}
    if quantity:
        amount, base = to_base(quantity, normalize_unit(unit))
        if amount:
            amounts[base] = amount
    category = guess_category(name)
    estimate: float | None = None
    for entry in (best, regular):
        if entry is None:
            continue
        result = item_cost(amounts, key, entry, category, count_as_packs=True)
        if result is None:
            continue
        if entry.source != "default":
            return result[0]
        estimate = result[0] if estimate is None else estimate
        break
    # 1.5.1: without a real price the cheapest product of the user's chains (a drink or a
    # snack without recipe: "Cola 5 l"), else the estimate of the default prices
    found = item_products(manager, name, quantity, unit, day, limit=1, key=key)
    if found and found[0]["cost"] is not None:
        return float(found[0]["cost"])
    return estimate


def item_products(
    manager: EssensplanerManager,
    name: str,
    quantity: float | None = None,
    unit: str = "",
    day: date | None = None,
    query: str | None = None,
    limit: int = PICKER_LIMIT,
    key: str | None = None,
    retailers: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Products of the user's chains for an occasion item (the picker "📦 Artikel" in the
    editor, the AI's candidates and the price of a free item): those of the item's
    ingredient (names_key_product) and, with a query, those whose brand / name /
    description contain all its words; only products with a price on the day. Priced for
    the item's amount in whole packs, cheapest first (an offer first at the same price).
    [{id, title, name, brand, image, retailer, store, pack, pack_amount, pack_unit, price,
    on_offer, cost, packs, unit_price, base_unit, valid_to}]."""
    from .products import _fits_key, _per_unit, _store_of, offer_here, product_entry, product_pack

    store = _store_of(manager)
    if store is None:
        return []
    day = day or manager.today()
    chains = list(retailers if retailers is not None else manager.active_retailers())
    if not chains:
        return []
    key = key if key is not None else ingredient_key(name or "")
    amounts: dict[str, float] = {}
    if quantity:
        amount, base = to_base(float(quantity), normalize_unit(str(unit or "")))
        if amount:
            amounts[base] = amount
    found: dict[str, dict[str, Any]] = {}
    if key:
        memo = store.memo(day)
        for retailer in chains:
            cached = memo.get(("key", key, retailer))
            if cached is None:
                cached = memo[("key", key, retailer)] = [
                    p for p in store.by_key(key, [retailer]) if _fits_key(p, key)
                ]
            for product in cached:
                found[product["id"]] = product
    words = fold(query or "").split()
    if words:
        wanted = set(chains)
        for pid, text in store.search_text().items():
            if pid in found or not all(w in text for w in words):
                continue
            product = store.products.get(pid)
            if product is not None and product["retailer"] in wanted:
                found[pid] = product
    category = guess_category(name) if name else None
    rows: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for product in found.values():
        entry = product_entry(product, day, None, offer_here(manager, product))
        if entry is None:
            continue
        own_key = key or ingredient_key(str(product.get("name") or ""))
        cost = item_cost(amounts, own_key, entry, category or product.get("category"), True)
        per = _per_unit(product, entry.price)
        pack = product_pack(product)
        row = {
            "id": product["id"],
            "title": product_title_of(product),
            "name": product.get("name") or "",
            "brand": product.get("brand") or "",
            "image": product.get("image"),
            "retailer": product["retailer"],
            "store": entry.store,
            "pack": pack_text(*pack) if pack else "",
            "pack_amount": pack[0] if pack else None,
            "pack_unit": pack[1] if pack else None,
            "price": round(entry.price, 2),
            "on_offer": entry.offer is not None,
            "valid_to": (entry.offer or {}).get("valid_to"),
            "cost": cost[0] if cost else None,
            "packs": cost[1] if cost else None,
            "unit_price": round(per[0], 6) if per else None,
            "base_unit": per[1] if per else None,
        }
        rank = (
            row["cost"] is None,
            row["cost"] if row["cost"] is not None else row["price"],
            not row["on_offer"],
            per[0] if per else 9e9,
            row["id"],
        )
        rows.append((rank, row))
    rows.sort(key=lambda r: r[0])
    return [row for _, row in rows[: max(1, int(limit))]]


def product_title_of(product: dict[str, Any]) -> str:
    from .products import product_title  # imports the manager

    return product_title(product)


def item_costs(
    manager: EssensplanerManager, occasion: dict[str, Any], day: date | None = None
) -> dict[str, Any]:
    """Cost per item {uid: cost | None}, offers used and unknown items."""
    day = day or occasion_date(occasion)
    servings = servings_of(occasion)
    costs: dict[str, float | None] = {}
    on_offer: list[str] = []
    unknown: list[str] = []
    for item in occasion.get("items") or []:
        cost: float | None = None
        recipe = manager.recipe(item.get("recipe_id"))
        if recipe is not None:
            result = manager.recipe_cost(recipe, item.get("servings") or servings, day)
            cost = result["total"] if result["items"] else None
            on_offer += [o["ingredient"] for o in result["on_offer"]]
        elif item.get("product_id"):
            # 1.11: like the article of a recipe – also its last known price or the one of
            # an announced offer, and its twin at another store when that is cheaper
            found = manager.linked_price(item["product_id"], _item_name(item), day)
            if found is not None:
                cost = round(found.entry.price * max(1.0, float(item.get("quantity") or 1)), 2)
                if found.entry.offer:
                    on_offer.append(str(item.get("title")))
        else:
            cost = _free_cost(
                manager, _item_name(item), item.get("quantity"), str(item.get("unit") or ""), day
            )
        costs[str(item.get("uid"))] = round(cost, 2) if cost is not None else None
        if cost is None:
            unknown.append(str(item.get("title")))
    return {"items": costs, "on_offer": list(dict.fromkeys(on_offer)), "unknown": unknown}


def occasion_cost(
    manager: EssensplanerManager, occasion: dict[str, Any], day: date | None = None
) -> dict[str, Any]:
    """Estimated cost: recipes for their servings (default guests + children/2), products
    with their price, free items and extras with the store's or estimated price.
    {total, per_person, items: {uid: cost}, courses: {course: total}, on_offer, unknown,
    estimate}."""
    found = item_costs(manager, occasion, day)
    courses: dict[str, float] = {}
    for item in occasion.get("items") or []:
        cost = found["items"].get(str(item.get("uid")))
        if cost is not None:
            course = item.get("course") or COURSE_MAIN
            courses[course] = round(courses.get(course, 0.0) + cost, 2)
    total = round(sum(courses.values()), 2)
    return {
        "total": total,
        "per_person": round(total / persons_of(occasion), 2),
        "items": found["items"],
        "courses": courses,
        "on_offer": found["on_offer"],
        "unknown": found["unknown"],
        "estimate": True,
    }


def occasion_entries(
    manager: EssensplanerManager, occasion: dict[str, Any]
) -> tuple[list[tuple[dict[str, Any], str]], list[str], int]:
    """Shopping entries ((ingredient, label) like the plan's) of an occasion: the scaled
    ingredients of its recipes, its products (packs), free items with a quantity, drinks,
    snacks and extras; dishes without a recipe and quantity are returned as text (like a
    plan entry without recipe). Returns (entries, without_recipe, dishes)."""
    label = occasion_label(occasion)
    servings = servings_of(occasion)
    entries: list[tuple[dict[str, Any], str]] = []
    without: list[str] = []
    dishes = 0
    from .products import _store_of  # imports the manager

    store = None
    for item in occasion.get("items") or []:
        recipe = manager.recipe(item.get("recipe_id"))
        if recipe is not None:
            dishes += 1
            base = recipe.get("servings") or manager.default_servings
            factor = (item.get("servings") or servings) / base
            entries.extend(
                (scale_ingredient(i, factor), label) for i in recipe.get("ingredients", [])
            )
            continue
        if item.get("product_id"):
            store = store or _store_of(manager)
            product = store.get(item["product_id"]) if store is not None else None
            if product is not None:
                entries.append(
                    (
                        {
                            "name": str(item.get("title") or product.get("name")),
                            "amount": max(1.0, float(item.get("quantity") or 1)),
                            "unit": "Pck.",
                            "product_id": product["id"],
                        },
                        label,
                    )
                )
                continue
        name = _item_name(item)
        if not name:
            continue
        if item.get("quantity"):
            entries.append(
                (
                    {
                        "name": name,
                        "amount": float(item["quantity"]),
                        "unit": normalize_unit(str(item.get("unit") or "")),
                    },
                    label,
                )
            )
        elif item.get("course") in (COURSE_DRINK, COURSE_SNACK, COURSE_EXTRA):
            entries.append(({"name": name, "amount": None, "unit": ""}, label))
        else:
            without.append(name)
    return entries, without, dishes


def occasion_meals(manager: EssensplanerManager, day: date) -> set[str]:
    """Meal slots of the plan an occasion with dishes covers on a day (the enabled meal
    nearest to its time) – the auto plan leaves them free."""
    covered: set[str] = set()
    meals = manager.enabled_meals
    if not meals:
        return covered
    for occasion in occasions_on(manager, day):
        if not any(
            i.get("course") in (COURSE_MAIN, COURSE_STARTER) for i in occasion.get("items") or []
        ):
            continue
        start = occasion_start(occasion)
        minutes = start.hour * 60 + start.minute
        covered.add(
            min(
                meals,
                key=lambda m: abs(
                    manager.meal_time(m).hour * 60 + manager.meal_time(m).minute - minutes
                ),
            )
        )
    return covered


# ----------------------------------------------------------------------
# Views
# ----------------------------------------------------------------------


def quantity_text(item: dict[str, Any]) -> str:
    """'200 g', '2,5 kg', '3 l', '2 Pck.' (empty without quantity)."""
    quantity = item.get("quantity")
    if not quantity:
        return ""
    number = f"{float(quantity):g}".replace(".", ",")
    unit = str(item.get("unit") or ("Pck." if item.get("product_id") else ""))
    return f"{number} {unit}".strip()


def item_view(
    manager: EssensplanerManager,
    item: dict[str, Any],
    servings: int,
    cost: float | None,
    product_store: Any = None,
) -> dict[str, Any]:
    """An item with labels, the recipe's image and time, the product, its cost."""
    view: dict[str, Any] = {
        **item,
        "course_label": COURSE_LABELS.get(item.get("course") or "", ""),
        "quantity_text": quantity_text(item),
        "cost": cost,
        "image": None,
    }
    if item.get("recipe_id"):
        recipe = manager.recipe(item["recipe_id"])
        if recipe is None:
            view["missing"] = True
        else:
            view["image"] = recipe.get("image") or None
            view["total_time"] = recipe.get("total_time")
            view["servings"] = item.get("servings") or servings
    if item.get("product_id") and product_store is not None:
        from .products import slim_product  # imports the manager

        product = product_store.get(item["product_id"])
        if product is None:
            view["missing"] = True
        else:
            view["product"] = slim_product(product, day=manager.today())
            view["image"] = product.get("image")
    return view


def occasion_summary(occasion: dict[str, Any]) -> str:
    """'Pizza Margherita, Nachos · Cola, Bier' (dishes, then drinks)."""
    dishes = [
        str(i.get("title"))
        for i in occasion.get("items") or []
        if i.get("course") in DISH_COURSES and i.get("title")
    ]
    drinks = [
        str(i.get("title"))
        for i in occasion.get("items") or []
        if i.get("course") == COURSE_DRINK and i.get("title")
    ]
    return " · ".join(part for part in (", ".join(dishes), ", ".join(drinks)) if part)


def occasion_view(
    manager: EssensplanerManager, occasion: dict[str, Any], with_cost: bool = True
) -> dict[str, Any]:
    """The occasion for the panel and services: labels, weekday, servings, persons, the
    items (with their cost), the courses (uids of their items, cost) and the cost (without
    the per-item costs – they are at the items)."""
    from .products import _store_of  # imports the manager

    info = template_info(occasion.get("template"))
    day = occasion_date(occasion)
    servings = servings_of(occasion)
    cost = occasion_cost(manager, occasion) if with_cost else None
    store = _store_of(manager)
    items = [
        item_view(manager, i, servings, (cost or {}).get("items", {}).get(str(i.get("uid"))), store)
        for i in occasion.get("items") or []
    ]
    courses = []
    for course in COURSES:
        uids = [i["uid"] for i in items if i.get("course") == course]
        if uids or course in info["courses"]:
            courses.append(
                {
                    "id": course,
                    "label": COURSE_LABELS[course],
                    "emoji": COURSE_EMOJI[course],
                    "uids": uids,
                    "cost": (cost or {}).get("courses", {}).get(course),
                }
            )
    today = manager.today()
    return {
        **{k: v for k, v in occasion.items() if k != "items"},
        "template_title": info["title"],
        "emoji": info["emoji"],
        "label": occasion_label(occasion),
        "weekday": WEEKDAY_NAMES[day.weekday()],
        "servings": servings,
        "persons": persons_of(occasion),
        "items": items,
        "courses": courses,
        "summary": occasion_summary(occasion),
        "cost": {k: v for k, v in cost.items() if k != "items"} if cost else None,
        "past": day < today,
        "days_until": (day - today).days,
        "uid": calendar_uid(occasion),
    }


def calendar_uid(occasion: dict[str, Any]) -> str:
    """The calendar event uid: '<date>_occasion-<id>' (the meal uids are '<date>_<meal>')."""
    return f"{occasion['date']}_occasion-{occasion['id']}"


def occasions_export(manager: EssensplanerManager) -> list[dict[str, Any]]:
    """Occasions for the panel (from EXPORT_PAST_DAYS back), by date."""
    start = manager.today() - timedelta(days=EXPORT_PAST_DAYS)
    end = manager.today() + timedelta(days=KEEP_DAYS + 366)
    return [occasion_view(manager, o) for o in occasions_between(manager, start, end)]


def occasion_meta() -> dict[str, Any]:
    """Templates and courses for the panel."""
    return {"templates": templates_view(), "courses": courses_view()}


# ----------------------------------------------------------------------
# AI menu (optional, feature "occasions")
# ----------------------------------------------------------------------

AI_TASK_NAME = "Essensplaner Anlass-Menü"
AI_INSTRUCTIONS = (
    "Du planst als erfahrene Gastgeberin das komplette Essen und Trinken für einen Anlass in "
    "Deutschland. Denke gründlich und Schritt für Schritt nach, bevor du antwortest – gib "
    "aber nur das JSON aus.\n"
    "1. Lies 'anlass': Art, Datum, Jahreszeit, Uhrzeit, Dauer, Gäste, Kinder, ob Alkohol "
    "erlaubt ist, und 'budget' (falls vorhanden).\n"
    "2. Stelle für jeden Gang aus 'gaenge' so viele Gerichte zusammen, wie 'anzahl' sagt – "
    "ein ausgewogenes, zueinander passendes Menü mit Abwechslung (nicht zweimal dasselbe "
    "Hauptprodukt, etwas Leichtes zu Schwerem, etwas für Kinder, wenn Kinder kommen).\n"
    "3. Nimm Gerichte bevorzugt aus 'rezepte' (mit 'rezept_id') und Snacks, Getränke und "
    "Zubehör bevorzugt aus 'artikel' (mit 'artikel_id'): das sind die Rezepte des Nutzers "
    "und die Artikel aus seinen Läden. Nutze Angebote ('angebot'), die Saison ('saison', "
    "'zeiten') und achte auf die Kosten ('kosten_portion', 'preis').\n"
    "4. Nur wenn nichts Passendes dabei ist: ein bekanntes Gericht oder Produkt mit "
    "deutschem 'titel' (ohne id).\n"
    "5. Getränke: immer mindestens zwei alkoholfreie, bei Kindern eines für Kinder; "
    "Alkohol nur, wenn 'alkohol_erlaubt' true ist.\n"
    "6. Realistische Mengen für Gäste, Kinder und Dauer (siehe 'richtwerte'): Gerichte als "
    "'portionen' (bei mehreren Gerichten eines Gangs weniger je Gericht), Artikel als "
    "'menge' in Packungen, Freitext als 'menge' mit 'einheit' (l, kg, g, Stück, Tüte, "
    "Pck.).\n"
    "7. Nichts aus 'schon_geplant' noch einmal, keine Zutaten aus 'ausgeschlossen', keine "
    "Doppelungen.\n"
    "8. 'profil': Ernährung und Allergien gelten für alle Gerichte und Snacks; "
    "Lieblingsküchen und -aromen bevorzugen.\n"
    'Antworte nur mit JSON: {"items": [{"gang": "main", "rezept_id": "…", "portionen": 8, '
    '"grund": "…"}, {"gang": "drink", "artikel_id": "…", "menge": 4, "grund": "…"}, '
    '{"gang": "extra", "titel": "Grillanzünder", "menge": 1, "einheit": "Pck.", "grund": '
    '"…"}], "notiz": "ein bis zwei Sätze zum Menü"}. \'gang\' ist eine id aus \'gaenge\', '
    "'grund' höchstens 12 Wörter."
)
NOTES_MAX = 300
# what the product candidates of a course are looked up by (besides the template's extras
# and the drinks the rules suggest)
SNACK_WORDS = ("Chips", "Salzstangen", "Erdnüsse", "Tortilla-Chips", "Popcorn", "Gummibärchen")
DRINK_WORDS = ("Mineralwasser", "Apfelschorle", "Cola", "Limonade")
_PRODUCT_COURSES = (COURSE_SNACK, COURSE_DRINK, COURSE_EXTRA)


def _kind_label(recipe: dict[str, Any]) -> str:
    from .kinds import KIND_LABELS, recipe_kind

    return str(KIND_LABELS.get(recipe_kind(recipe), ""))


def recipe_candidates(
    manager: EssensplanerManager, occasion: dict[str, Any], courses: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """The recipes the AI may choose from: per dish course the rules' best AI_CANDIDATES
    (suggest_course()), for drinks the drink recipes (by the planning weights)."""
    found: dict[str, list[dict[str, Any]]] = {}
    for course in courses:
        if course in DISH_COURSES:
            found[course] = suggest_course(manager, occasion, course, AI_CANDIDATES)
        elif course == COURSE_DRINK:
            day = occasion_date(occasion)
            servings = servings_of(occasion)
            ctx = manager._suggest_context(day, servings=servings, budget=False, variety=False)
            used = {i.get("recipe_id") for i in occasion.get("items") or []}
            drinks = [
                r
                for r in manager.recipes.values()
                if recipe_course(r) == COURSE_DRINK
                and r["id"] not in used
                and not manager.is_excluded(r, devices=False)
                and (alcohol_allowed(manager) or not _recipe_alcohol(r))
            ]
            drinks.sort(key=lambda r: (-manager._suggest_weight(r, ctx), fold(r["name"])))
            found[course] = [
                {
                    **manager.recipe_summary(r),
                    "recipe_id": r["id"],
                    "title": r["name"],
                    "course": COURSE_DRINK,
                    "cost": manager.recipe_cost(r, servings, day)["total"],
                    "alcohol": _recipe_alcohol(r),
                }
                for r in drinks[:AI_CANDIDATES]
            ]
    return found


def _recipe_alcohol(recipe: dict[str, Any]) -> bool:
    return is_alcoholic(str(recipe.get("name") or "")) or any(
        is_alcoholic(str(i.get("name") or "")) for i in recipe.get("ingredients") or []
    )


def _not_for_us(manager: EssensplanerManager, name: str) -> bool:
    """Does the name of a dish or product say something the household does not eat?"""
    from .profile import profile_conflicts

    dish = {"id": None, "name": name, "ingredients": [{"name": name}], "steps": [], "tags": []}
    return bool(profile_conflicts(dish, manager.profile))


def product_candidates(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    courses: list[str],
    drinks: list[dict[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """The products of the user's chains the AI may choose from (snacks, drinks, extras):
    per word – the drinks the rules suggest, the template's extras, typical snacks – the
    two cheapest priced products for the occasion's amount; at most AI_PRODUCTS per course,
    offers first. Each with "for" (the word). Empty without a product database."""
    from .products import _store_of  # imports the manager

    if _store_of(manager) is None:
        return {}
    day = occasion_date(occasion)
    allowed = alcohol_allowed(manager)
    words: dict[str, list[tuple[str, float | None, str]]] = {c: [] for c in _PRODUCT_COURSES}
    for drink in drinks or []:
        if drink.get("alcohol") and not allowed:
            continue
        words[COURSE_DRINK].append(
            (str(drink.get("name") or drink["title"]), drink.get("quantity"), "l")
        )
    if drinks is not None:
        have = {fold(w) for w, _q, _u in words[COURSE_DRINK]}
        words[COURSE_DRINK] += [(w, None, "") for w in DRINK_WORDS if fold(w) not in have]
    for extra in template_extras(occasion):
        course = extra.get("course") or COURSE_EXTRA
        if course in words:
            words[course].append((extra["title"], extra.get("quantity"), extra.get("unit") or ""))
    template = template_info(occasion.get("template"))
    if COURSE_SNACK in template["courses"] or COURSE_SNACK in courses:
        have = {fold(w) for w, _q, _u in words[COURSE_SNACK]}
        words[COURSE_SNACK] += [(w, None, "") for w in SNACK_WORDS if fold(w) not in have]
    found: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for course in _PRODUCT_COURSES:
        if course not in courses:
            continue
        rows: list[dict[str, Any]] = []
        for word, quantity, unit in words[course]:
            for row in item_products(manager, word, quantity, unit, day, limit=2):
                if row["id"] in seen:
                    continue
                if course == COURSE_DRINK and not allowed and is_alcoholic(row["title"]):
                    continue
                if course != COURSE_EXTRA and _not_for_us(manager, f"{word} {row['title']}"):
                    continue
                seen.add(row["id"])
                rows.append({**row, "for": word, "course": course})
        rows.sort(key=lambda r: (not r["on_offer"],))  # offers first, else per word
        found[course] = rows[:AI_PRODUCTS]
    return found


def _product_name(manager: EssensplanerManager, item: dict[str, Any]) -> str:
    """The name of the shop's product an item is linked to ("" without one, and for an own
    product: somebody typed its name)."""
    from .products import product_title  # imports the manager

    store = getattr(manager, "products", None)
    product = store.get(item["product_id"]) if store and item.get("product_id") else None
    return product_title(product) if product is not None and not product.get("manual") else ""


def _ai_title(manager: EssensplanerManager, item: dict[str, Any]) -> str:
    """What the AI is told about a planned item: the name of a recipe, of a product or of a
    template's extra; of anything else only the food words ("Nudelsalat (bringt Sam mit)"
    -> "Nudelsalat"), else "eigenes Essen"."""
    from .ai import food_text

    title = str(item.get("title") or "")
    if item.get("recipe_id") or fold(title) in _TEMPLATE_TITLES:
        return title
    return _product_name(manager, item) or food_text(manager, title)


def _amount_hint(item: dict[str, Any], servings: int) -> str:
    if item.get("recipe_id"):
        return f"{item.get('servings') or servings} Portionen"
    return quantity_text(item)


def ai_payload(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    candidates: dict[str, list[dict[str, Any]]],
    products: dict[str, list[dict[str, Any]]] | None = None,
    quantities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """What the AI gets (1.5.1, richer): the kind of occasion (not its title – it may name
    people; no notes, no places; of typed dishes only the food words), date, season, time,
    duration, guests and children, the alcohol option and the budget; per course the rules'
    candidate recipes (id, name, kind, tags, season, cost per serving, offers, favourite) and
    the products of the user's chains (id, name, brand, pack, price, chain, offer); what is
    planned already; the excluded ingredients and rough amounts (drinks in litres)."""
    from .ai import food_text
    from .season import WINDOW_MAP, season_info

    info = template_info(occasion.get("template"))
    day = occasion_date(occasion)
    season = season_info(day)
    servings = servings_of(occasion)
    anlass: dict[str, Any] = {
        "art": info["title"],
        "datum": day.isoformat(),
        "wochentag": WEEKDAY_NAMES[day.weekday()],
        "monat": season["month_name"],
        "jahreszeit": season["season"]["label"],
        "uhrzeit": occasion.get("time") or "ganztägig",
        "dauer_h": occasion.get("duration_h"),
        "gaeste": occasion.get("guests"),
        "kinder": occasion.get("children") or 0,
        "personen": persons_of(occasion),
        "portionen": servings,
        "alkohol_erlaubt": alcohol_allowed(manager),
    }
    recipes: list[dict[str, Any]] = []
    for course, found in candidates.items():
        for s in found:
            if not s.get("recipe_id"):
                continue
            recipe = manager.recipes.get(s["recipe_id"])
            if recipe is None:
                continue
            row: dict[str, Any] = {
                "id": s["recipe_id"],
                "name": s["title"],
                "gang": course,
                "art": _kind_label(recipe),
                "tags": [str(t) for t in s.get("tags") or recipe.get("tags") or []][:5],
            }
            cost = manager.recipe_cost(recipe, servings, day)
            if cost.get("per_serving"):
                row["kosten_portion"] = cost["per_serving"]
            if cost["on_offer"]:
                row["angebot"] = [o["ingredient"] for o in cost["on_offer"][:2]]
            fits = recipe_season(manager, recipe, day)
            if fits["items"] or fits["windows"]:
                row["saison"] = [
                    *fits["items"][:2],
                    *(WINDOW_MAP[w].label for w in fits["windows"]),
                ]
            if recipe.get("favorite"):
                row["favorit"] = True
            if course == COURSE_DRINK:
                row["alkohol"] = bool(s.get("alcohol"))
            recipes.append(row)
    store = getattr(manager, "products", None)

    def typed(product_id: str) -> bool:
        """An own product: its name can hold anything ("Cola für Sam")."""
        return bool(store and (store.get(product_id) or {}).get("manual"))

    articles = [
        {
            "id": p["id"],
            "name": food_text(manager, p["title"], str(p.get("for") or ""))
            if typed(p["id"])
            else p["title"],
            "marke": None if typed(p["id"]) else p.get("brand") or None,
            "packung": p.get("pack") or None,
            "preis": p.get("price"),
            "laden": p.get("store"),
            "gang": course,
            "fuer": p.get("for"),
            **({"angebot": True} if p.get("on_offer") else {}),
        }
        for course, found in (products or {}).items()
        for p in found
    ]
    counts = info["courses"]
    payload: dict[str, Any] = {
        "anlass": anlass,
        "saison": [p["label"] for p in season["produce"]][:12],
        "zeiten": [w["label"] for w in season["windows"]],
        "gaenge": [
            {
                "id": c,
                "name": COURSE_LABELS[c],
                "anzahl": counts.get(c, 1) if c in DISH_COURSES else None,
            }
            for c in candidates
        ],
        "rezepte": recipes,
        "artikel": articles,
        "schon_geplant": [
            {
                "gang": i.get("course"),
                "titel": _ai_title(manager, i),
                "menge": _amount_hint(i, servings) or None,
            }
            for i in occasion.get("items") or []
        ],
        "ausgeschlossen": food_texts(manager.profile, manager.profile.excluded),
        # 1.5.1: diet and allergies (preferences only, no personal data; with personal
        # tastes: "Person 1" and what they like or do not eat – no names, 1.9.0)
        "profil": {
            k: v
            for k, v in summary_texts(manager.profile).items()
            if k in ("ernaehrung", "allergien", "kuechen", "aromen", "personen")
        },
        "richtwerte": {
            "getraenke_l": (quantities or {}).get("liters"),
            "snacks_g_pro_person": 100 if COURSE_SNACK in candidates else None,
            "hauptgang_g_fleisch_pro_person": 200,
        },
    }
    if manager.weekly_budget:
        week = manager.week_overview(day)
        payload["budget"] = {"woche": manager.weekly_budget, "rest": week.get("remaining")}
    return payload


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def ai_quantity(
    quantity: Any, unit: str, persons: int, packs: bool = False
) -> tuple[float, str] | None:
    """A sane amount from the AI: packs 1 … 3 per person, litres 0.5 … 3 per person, kg /
    g up to 1 kg per person, pieces up to 5 per person; rounded like the template's extras.
    None for no number."""
    number = _float(quantity)
    if number is None:
        return None
    people = max(1, int(persons))
    if packs:
        return float(int(_clamp(math.ceil(number - 1e-9), 1, max(3, 3 * people)))), ""
    unit = normalize_unit(str(unit or "").strip())[:12]
    if unit == "l":
        value = _clamp(number, 0.5, 3.0 * people + 2)
    elif unit == "ml":
        value = _clamp(number, 250, 3000.0 * people + 2000)
    elif unit == "kg":
        value = _clamp(number, 0.5, 1.0 * people + 1)
    elif unit == "g":
        value = _clamp(number, 50, 1000.0 * people + 1000)
    else:
        value = _clamp(number, 1, max(5, 5 * people))
    return _round_quantity(value, unit), unit


def parse_ai_menu(
    manager: EssensplanerManager,
    answer: Any,
    courses: list[str],
    occasion: dict[str, Any],
    candidates: dict[str, list[dict[str, Any]]] | None = None,
    products: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Checked AI menu (1.5.1: strict): courses of the request only; a recipe id or a
    product id must be one of the candidates (a recipe of another requested course moves
    there), a name is matched to a candidate or a recipe of that name, else it becomes a
    free item (ai: true); nothing twice and nothing the occasion has (same recipe, same
    product or the same title – case and umlauts folded); drinks with alcohol only when
    allowed; servings 1 … 3 × the occasion's, amounts clamped (ai_quantity()); at most
    AI_PER_COURSE dishes per course (AI_PER_LIST drinks / extras)."""
    items: Any = answer
    if isinstance(answer, dict):
        items = next(
            (answer[k] for k in ("items", "menu", "gerichte", "plan") if k in answer), None
        )
    if not isinstance(items, list):
        return {}
    candidates = candidates or {}
    products = products or {}
    allowed = alcohol_allowed(manager)
    persons = persons_of(occasion)
    servings = servings_of(occasion)
    recipe_course_of: dict[str, list[str]] = {}
    for course, found in candidates.items():
        for s in found:
            if s.get("recipe_id"):
                recipe_course_of.setdefault(s["recipe_id"], []).append(course)
    product_rows: dict[str, dict[str, Any]] = {
        p["id"]: {**p, "course": course} for course, found in products.items() for p in found
    }
    by_name = {
        fold(s["title"]): rid
        for course, found in candidates.items()
        for s in found
        if (rid := s.get("recipe_id"))
    }
    product_by_name = {fold(p["title"]): pid for pid, p in product_rows.items()}
    existing = occasion.get("items") or []
    used_recipes = {i.get("recipe_id") for i in existing if i.get("recipe_id")}
    used_products = {i.get("product_id") for i in existing if i.get("product_id")}
    used_titles = {fold(str(i.get(k) or "")) for i in existing for k in ("title", "name")}
    used_titles.discard("")
    seen: set[str] = set()
    menu: dict[str, list[dict[str, Any]]] = {}
    for raw in items:
        if not isinstance(raw, dict):
            continue
        course = resolve_course(str(raw.get("gang") or raw.get("course") or ""))
        if course is None or course not in courses:
            continue
        title = _text(raw.get("titel") or raw.get("title") or raw.get("name"))
        reason = _text(raw.get("grund") or raw.get("reason"), REASON_MAX)
        rid = str(raw.get("rezept_id") or raw.get("recipe_id") or "")
        pid = str(raw.get("artikel_id") or raw.get("product_id") or "")
        if rid not in recipe_course_of:
            rid = by_name.get(fold(title), "") if title and not pid else ""
        if pid not in product_rows:
            pid = product_by_name.get(fold(title), "") if title and not rid else ""
        recipe = manager.recipes.get(rid) if rid else None
        if recipe is None and not pid and title:
            named = manager.get_recipe_by_name(title)
            if named is not None and (course in recipe_courses(named) or course == COURSE_DRINK):
                recipe = named
        if recipe is not None and rid and course not in recipe_course_of.get(rid, [course]):
            course = recipe_course_of[rid][0]  # a candidate of another course goes there
        limit = AI_PER_LIST if course in (COURSE_DRINK, COURSE_EXTRA) else AI_PER_COURSE
        if len(menu.get(course, [])) >= limit:
            continue
        why = [f"🤖 {reason}" if reason else "🤖 KI"]
        if recipe is not None:
            if (
                recipe["id"] in used_recipes
                or recipe["id"] in seen
                or fold(recipe["name"]) in used_titles
                or manager.is_excluded(recipe, devices=False)
            ):
                continue
            if course == COURSE_DRINK and not allowed and _recipe_alcohol(recipe):
                continue
            seen.add(recipe["id"])
            suggestion: dict[str, Any] = {
                **manager.recipe_summary(recipe),
                "recipe_id": recipe["id"],
                "title": recipe["name"],
                "course": course,
                "reasons": why,
                "ai": True,
            }
            amount = _int(raw.get("portionen") or raw.get("servings"), 1, 3 * servings, 0)
            if amount:
                suggestion["servings_ai"] = amount
            if reason:
                suggestion["reason"] = reason
            if course == COURSE_DRINK:
                suggestion["alcohol"] = _recipe_alcohol(recipe)
        elif pid:
            row = product_rows[pid]
            word = fold(str(row.get("for") or ""))
            if (
                pid in used_products
                or pid in seen
                or (word and (word in used_titles or word in seen))
                or fold(row["title"]) in used_titles
            ):
                continue
            alcohol = is_alcoholic(row["title"]) or is_alcoholic(str(row.get("for") or ""))
            if course == COURSE_DRINK and alcohol and not allowed:
                continue
            seen.update({pid, word} - {""})
            packs = ai_quantity(raw.get("menge") or raw.get("quantity"), "", persons, True)
            suggestion = {
                "recipe_id": None,
                "product_id": pid,
                "title": row["title"],
                "course": course,
                "quantity": packs[0] if packs else float(row.get("packs") or 1),
                "reasons": why,
                "ai": True,
                "image": row.get("image"),
                "store": row.get("store"),
                "cost": row.get("cost") if not packs else round(row["price"] * packs[0], 2),
            }
            if reason:
                suggestion["reason"] = reason
            if course == COURSE_DRINK:
                suggestion["alcohol"] = alcohol
        else:
            if not title or fold(title) in seen or fold(title) in used_titles:
                continue
            if course != COURSE_EXTRA and _not_for_us(manager, title):
                continue
            alcohol = is_alcoholic(title)
            if course == COURSE_DRINK and alcohol and not allowed:
                continue
            seen.add(fold(title))
            suggestion = {
                "recipe_id": None,
                "title": title,
                "course": course,
                "reasons": why,
                "ai": True,
            }
            if reason:
                suggestion["reason"] = reason
            if course in (COURSE_DRINK, COURSE_SNACK, COURSE_EXTRA):
                unit = str(raw.get("einheit") or raw.get("unit") or "")
                amount = ai_quantity(raw.get("menge") or raw.get("quantity"), unit, persons)
                if amount is not None:
                    suggestion["quantity"], suggestion["unit"] = amount
            if course == COURSE_DRINK:
                suggestion["alcohol"] = alcohol
        menu.setdefault(course, []).append(suggestion)
    return menu


def merge_menus(
    ai_menu: dict[str, list[dict[str, Any]]], rules: dict[str, list[dict[str, Any]]]
) -> dict[str, list[dict[str, Any]]]:
    """AI suggestions first, then the rule suggestions (each dish once)."""
    merged: dict[str, list[dict[str, Any]]] = {}
    for course in list(rules) + [c for c in ai_menu if c not in rules]:
        seen: set[str] = set()
        merged[course] = []
        for suggestion in [*ai_menu.get(course, []), *rules.get(course, [])]:
            key = suggestion.get("recipe_id") or fold(suggestion.get("title") or "")
            if key in seen:
                continue
            seen.add(key)
            merged[course].append(suggestion)
    return merged


async def async_ai_menu(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    courses: list[str] | None = None,
    rules: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]], str]:
    """The AI's menu for the occasion (feature "occasions"; 1.5.1: a whole plan with the
    user's recipes and products, AI_TIMEOUT seconds), checked. Returns (the AI menu merged
    with the rule suggestions – AI first –, the AI's own items, its note). Raises the ai_*
    errors."""
    from .ai import async_ai_json  # imports the manager

    wanted = courses or [
        *template_info(occasion.get("template"))["courses"],
        COURSE_DRINK,
        COURSE_EXTRA,
    ]
    rules = rules if rules is not None else suggest_menu(manager, occasion, wanted)
    candidates = recipe_candidates(manager, occasion, wanted)
    for course in wanted:
        candidates.setdefault(course, [])
    drinks = occasion_drinks(manager, occasion, count=8) if COURSE_DRINK in wanted else {}
    products = product_candidates(manager, occasion, wanted, (drinks or {}).get("drinks"))
    answer = await async_ai_json(
        hass,
        manager,
        AI_FEATURE_OCCASIONS,
        AI_TASK_NAME,
        AI_INSTRUCTIONS,
        ai_payload(manager, occasion, candidates, products, (drinks or {}).get("quantities")),
        timeout=AI_TIMEOUT,
        limit=AI_PAYLOAD_MAX,
    )
    ai_menu = parse_ai_menu(manager, answer, wanted, occasion, candidates, products)
    note = ""
    if isinstance(answer, dict):
        note = _text(answer.get("notiz") or answer.get("notes") or answer.get("note"), NOTES_MAX)
    return merge_menus(ai_menu, rules), ai_menu, note


def apply_ai_menu(
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    ai_menu: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Put all of the AI's (checked) items into the occasion, with their amounts and
    reasons. Returns the added items (the caller saves)."""
    items = occasion.setdefault("items", [])
    added: list[dict[str, Any]] = []
    for course, suggestions in ai_menu.items():
        for suggestion in suggestions:
            if suggestion.get("recipe_id") and suggestion["recipe_id"] in {
                i.get("recipe_id") for i in items
            }:
                continue
            raw = {
                k: v
                for k, v in suggestion.items()
                if k in _ITEM_FIELDS and k not in ("uid", "servings")
            }
            if suggestion.get("servings_ai"):
                raw["servings"] = suggestion["servings_ai"]
            raw["course"] = course
            item = normalize_item(manager, raw)
            items.append(item)
            added.append(item)
    del items[MAX_ITEMS:]
    return added


# ----------------------------------------------------------------------
# Suggestions with optional AI (services, websockets)
# ----------------------------------------------------------------------


def _ai_failure(err: Exception) -> dict[str, Any]:
    from .manager import error_message  # imports this module

    return {
        "ok": False,
        "code": getattr(err, "translation_key", None) or "ai_failed",
        "error": error_message(err) if hasattr(err, "translation_key") else str(err),
    }


async def async_suggest_menu(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    occasion: dict[str, Any],
    course: str | None = None,
    count: int = DEFAULT_SUGGESTIONS,
    ai: bool = False,
    apply: bool = False,
    exclude: set[str] | None = None,
) -> dict[str, Any]:
    """Suggestions for an occasion (one course or all), with ai the AI's menu first (a
    failing AI leaves the rule suggestions: ai {ok: false, code, error}); apply puts them
    into the occasion (apply_menu()). {occasion, suggestions: {course: [...]}, applied:
    [titles], ai: None | {ok, code?, error?}}."""
    from homeassistant.exceptions import HomeAssistantError

    courses = [course] if course else None
    menu = suggest_menu(manager, occasion, courses, count, exclude)
    ai_result: dict[str, Any] | None = None
    ai_menu: dict[str, list[dict[str, Any]]] = {}
    if ai:
        try:
            menu, ai_menu, note = await async_ai_menu(hass, manager, occasion, courses, menu)
            ai_result = {"ok": True}
            if note:
                ai_result["notes"] = note
        except HomeAssistantError as err:
            ai_result = _ai_failure(err)
    applied: list[str] = []
    if apply:
        if course:
            added = apply_menu(manager, occasion, menu, course)
        elif ai_menu:
            # 1.5.1: the AI's whole plan (with its amounts), the rules for what it left out
            added = apply_ai_menu(manager, occasion, ai_menu)
            rest = {k: v for k, v in menu.items() if k not in ai_menu and k != COURSE_DRINK}
            added += apply_menu(manager, occasion, rest)
            if COURSE_DRINK not in ai_menu:
                added += apply_menu(
                    manager, occasion, suggest_menu(manager, occasion, [COURSE_DRINK])
                )
        else:
            # dishes and extras first, then the drinks for them (the AI's when it answered)
            dishes = {k: v for k, v in menu.items() if k != COURSE_DRINK}
            added = apply_menu(manager, occasion, dishes)
            drinks = (
                {COURSE_DRINK: menu.get(COURSE_DRINK, [])}
                if ai_result and ai_result.get("ok")
                else suggest_menu(manager, occasion, [COURSE_DRINK])
            )
            added += apply_menu(manager, occasion, drinks)
        applied = [str(i["title"]) for i in added]
        if added:
            _touch(manager, occasion)
    return {
        "occasion": occasion_view(manager, occasion),
        "suggestions": menu,
        "applied": applied,
        "ai": ai_result,
    }


async def async_suggest_drinks(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    recipes: list[dict[str, Any]] | None = None,
    titles: list[str] | None = None,
    occasion: dict[str, Any] | None = None,
    day: date | None = None,
    alcohol: bool | None = None,
    guests: int | None = None,
    children: int | None = None,
    hours: float | None = None,
    ai: bool = False,
    kind: str | None = None,
) -> dict[str, Any]:
    """Drinks for recipes / dish titles and/or an occasion (its dishes, template, date and
    guests), with ai the AI's drinks first (a failing AI leaves the rule result).
    suggest_drinks() result + ai: None | {ok, code?, error?}."""
    from homeassistant.exceptions import HomeAssistantError

    from .drinks import async_ai_drinks

    recipes = list(recipes or [])
    titles = list(titles or [])
    template = None
    courses: set[str] = set()
    linked: dict[str, str] = {}
    if occasion is not None:
        found, free, courses = _occasion_dishes(manager, occasion)
        linked = {
            str(item.get("title")): name
            for item in occasion.get("items") or []
            if (name := _product_name(manager, item))
        }
        recipes += [r for r in found if r not in recipes]
        titles += free
        template = occasion.get("template")
        day = day or occasion_date(occasion)
        guests = guests if guests is not None else int(occasion.get("guests") or 0)
        children = children if children is not None else int(occasion.get("children") or 0)
        hours = hours or float(occasion.get("duration_h") or 0) or None
    rules = suggest_drinks(
        manager,
        recipes=recipes,
        titles=titles,
        template=template,
        day=day,
        alcohol=alcohol,
        guests=guests,
        children=children or 0,
        hours=hours,
        courses=courses,
        kind=kind,
    )
    result = {**rules, "ai": None}
    if ai:
        try:
            result = {
                **await async_ai_drinks(
                    hass,
                    manager,
                    rules,
                    recipes=recipes,
                    titles=titles,
                    template=template,
                    day=day,
                    guests=guests,
                    children=children or 0,
                    hours=hours,
                    linked=linked,
                ),
                "ai": {"ok": True},
            }
        except HomeAssistantError as err:
            result["ai"] = _ai_failure(err)
    return result


def items_from_text(
    manager: EssensplanerManager, values: Any, course: str | None = None
) -> list[dict[str, Any]]:
    """Items said or typed ('Kartoffelsalat, Würstchen'): a recipe of that name, else
    free text; course for all of them (else from the recipe or the name)."""
    if isinstance(values, str):
        values = [values]
    found: list[dict[str, Any]] = []
    for value in values or []:
        if isinstance(value, dict):
            found.append({**value, **({"course": course} if course else {})})
            continue
        text = _text(value)
        if not text:
            continue
        recipe = _match_recipe(manager, text)
        raw: dict[str, Any] = {"recipe_id": recipe["id"]} if recipe else {"title": text}
        if course:
            raw["course"] = course
        found.append(raw)
    return found
