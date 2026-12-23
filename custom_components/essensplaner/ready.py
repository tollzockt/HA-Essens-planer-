"""Ready food (1.11): which articles are eaten as they are – and for how many people.

A frozen pizza, a filled baguette, a tin of ravioli, a cup of yoghurt or a tub of ice cream
is no ingredient: it is a meal, a snack or a dessert. These rules – words of the name, the
aisle and the pack size, no AI – tell

* what it is: ready_of() gives the recipe kind (kinds.py) and the portions of one pack
  ("Dr. Oetker Bistro Baguette Salami 250g": a meal for one, "Naturjoghurt 500 g": plain),
* what it is not: dish_of() names the dish ("pizza", "baguette" …) of a product or an
  ingredient, so a "Rustikales Baguette" never prices a "Bistro Baguette Salami" and a
  frozen pizza is no answer to "Salami" (same_food()),
* what something costs roughly when nobody knows its price (rough_price()), so no recipe
  is free only because a price is missing.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Any

from .catalog import KIND_DRINKS, KIND_FOOD, KIND_UNKNOWN
from .ingredients import fold, guess_category, ingredient_key, is_nonfood_category
from .kinds import KIND_DESSERT, KIND_DRINK, KIND_MEAL, KIND_SIDE, KIND_SNACK, KINDS

MAX_SERVINGS = 20
# "4 x 150 g": each one is a portion when it is at least this share of the usual one
PIECE_SHARE = 0.4
# a pack of less is no meal ("Fix für Lasagne 35 g"), except instant food in a cup
SMALL_PACK = 45
_INSTANT = frozenset({"becher-gericht", "suppe"})
_BY_PIECE_RE = re.compile(
    r"\b(?:je |pro )?(?:st|stk|stueck)\b|\bback ?(?:shop|station|stube|theke)\b"
)
# product["eat"]["kind"]: the user says it is an ingredient, nothing to eat as it is
EAT_NONE = "none"


@dataclass(frozen=True)
class Dish:
    """A sort of ready food. portion: g / ml for one person; plain: an ingredient too
    ("Naturjoghurt"); price: rough EUR per kg / l."""

    id: str
    kind: str
    portion: float
    price: float
    plain: bool = False
    sweets: bool = False  # chips, chocolate: a snack, but nothing to keep as a recipe


@dataclass(frozen=True)
class Ready:
    """What an article is as food: the kind and the portions of one pack; propose: worth
    a recipe of its own (review.py)."""

    kind: str
    servings: int
    dish: str
    propose: bool


# words that make a baguette, a sandwich … a filled one
_TOPPINGS = "|".join(
    (
        "bistro",
        "belegte?s?",
        "ueberbacken",
        "salami",
        "hawaii",
        "provence",
        "provencale",
        "speciale",
        "schinken",
        "kaese",
        "thunfisch",
        "mozzarella",
        "champignons?",
        "tomate mozzarella",
        "chicken",
        "haehnchen",
        "bolognese",
    )
)
# parts of a dish, dough, mixes and sauces: never the dish itself
_PART_RE = re.compile(
    r"\b(?:\w*teig\w*|\w*mehl|\w*sauce|\w*sauces|\w*sosse|\w*sossen|\w*gewuerz\w*|\w*mischung|"
    r"\w*pulver|\w*paste|\w*dressing|\w*ketchup|\w*butter|\w*kaese|\w*platten?|\w*blaetter|"
    r"\w*broetchen|\w*buns?|\w*patt(?:y|ies?)|\w*boden|\w*boeden|\w*glasur|\w*guss|\w*creme fuer|"
    r"\w*gemuese|\w*gruen|\w*huhn|\w*fond|\w*bruehe|\w*fix|\w*form|\w*schneider|\w*toast|"
    r"\w*stein|\w*belag|\w*oel|\w*salz|\w*tomaten|\w*scheiben|\w*waffeln|\w*topping)\b"
)

# "Mehl Type 550 für Pizza" (but "Für 2 Personen: Lasagne")
_FOR_RE = re.compile(r"\w \bfuer (?:die |den |das |deine )?$")
_FROZEN_RE = re.compile(r"\b(?:tk|tiefgefroren\w*|tiefgekuehlt\w*|tiefkuehl\w*|gefroren\w*)\b")
_OR_FROZEN_RE = re.compile(r"\boder (?:tk|tiefgefroren|tiefgekuehlt|gefroren)")
_PETFOOD_RE = re.compile(
    r"alleinfutter|futtermittel|\b(?:hunde?|katzen?)\w*(?:futter|snacks?|nahrung)\b"
)
# pet food called by its brand only, as on a receipt: "WHISKAS TERRINE HUHN" (the last two
# only in front, and not "Felix Linseneintopf": "Chicken Wrap Cesar" is a meal)
_PET_BRAND_RE = re.compile(
    r"\b(?:whiskas?|kitekat|sheba|dreamies?|pedigree|frolic|animonda|coshida|orlando)\b|"
    r"^(?:cesar|felix) (?!\w*(?:eintopf|suppe|ketchup))"
)
# powders and what is served with a dish: "KNORR FIX LASAGNE", "Dessertschalen"
_NO_DISH_RE = re.compile(
    r"\bfix\b|\bdessert(?:sauce|sosse|schale\w*|teller\w*|loeffel|wein)\b|"
    r"\b(?:american|toast|weizen|vollkorn) sandwich(?:es)?\b|"
    r"\bsandwich (?:toast|weizen|vollkorn|gurken)\b"
)
MULTI_RE = re.compile(r"(\d{1,2})\s*[x×]\s*(\d+(?:[.,]\d+)?)\s*-?\s*(kg|g|ml|l)\b", re.IGNORECASE)

PIZZA = Dish("pizza", KIND_MEAL, 330, 8)
PIZZA_SNACK = Dish("pizzasnack", KIND_SNACK, 150, 9)
BAGUETTE = Dish("baguette", KIND_MEAL, 250, 8)
GARLIC_BREAD = Dish("kraeuterbaguette", KIND_SIDE, 90, 7)
PLAIN_YOGHURT = Dish("naturjoghurt", KIND_SNACK, 150, 3, plain=True)
FRUIT_YOGHURT = Dish("joghurt", KIND_SNACK, 150, 4)
CREAM_YOGHURT = Dish("sahnejoghurt", KIND_DESSERT, 150, 5)
ICE = Dish("eis", KIND_DESSERT, 125, 7)
MILK_RICE = Dish("milchreis", KIND_DESSERT, 200, 4)
# frozen sides: ready to eat, and an ingredient of a recipe as well
FRIES = Dish("pommes", KIND_SIDE, 200, 3, plain=True)
CREAM_SPINACH = Dish("rahmspinat", KIND_SIDE, 200, 3, plain=True)

# (words that have to be in the folded name, words that must not be, the dish) – the first
# match wins. A "part" (dough, sauce, spice …) never is the dish, unless "parts" allows it.
_RULES: tuple[tuple[re.Pattern[str], re.Pattern[str] | None, Dish], ...] = tuple(
    (re.compile(yes), re.compile(no) if no else None, dish)
    for yes, no, dish in (
        (
            r"\b(?:eis|eiscreme|eisbecher|ice cream|wassereis|weihnachtseis|speiseeis|softeis|"
            r"vanilleeis?|schokoladeneis|schokoeis|stieleis|fruchteis|eis (?:croissant|hoernchen)|"
            r"magnum|cremissimo|viennetta|cornetto|nogger|solero|nuii|haeagen dazs|haagen dazs|"
            r"ben jerry s?|sorbet)\b",
            r"eiswuerfel|crushed|champagner|\bwaffel\w*|\bsekt\b|\bwein\b|\beis ?tee\b",
            ICE,
        ),
        # sweets before the dishes they taste of: "Lachgummi Joghurt", "Schokolade Joghurt", "Chips Pizza Style"
        (
            r"\b(?:\w*gummis?|gummibaer\w*|lakritz\w*|bonbons?|\w*schokolade|schokoladentafel|"
            r"grosstafeln?|pralines?|pralinen|\w*riegel|kekse?|\w*cookies?|chips|\w*flips|"
            r"salzstangen|cracker|popcorn|nic nacs|tafel)\b",
            r"joghurt mit der ecke|\beis\b|\bice cream\b|\beiscreme\b|\bpudding\b|\bdessert\b|"
            r"\bfish\b|\bfisch\b|backmischung|kuvertuere|kochschokolade|blockschokolade|"
            r"\btrink\w*|\bheisse\b|\bmousse\b",
            Dish("suesses", KIND_SNACK, 40, 9, sweets=True),
        ),
        (
            # one word alone is the rice for it ("250 g Milchreis"), see also _by_rules()
            r"\bmilch reis\b|\bmilchreis?\b.*\b(?:zimt|\w*kirsch\w*|schoko\w*|vanille|klassik|"
            r"\w*beeren?|karamell|becher|apfel)\b",
            r"rundkorn|\bkochbeutel\b",
            MILK_RICE,
        ),
        (
            r"\b\w*jogh?urts?\b|\bskyr\b|\balmighurt\b|\bactivia\b|\bfroop\b|\bjogobella\b",
            r"\b(?:butter|dip|knoblauch|gurke|tzatziki|kultur\w*)\b",
            FRUIT_YOGHURT,
        ),
        (
            r"\b(?:\w*dessert\w*|\w*pudding|\w*mousse|mousse au chocolat|tiramisu|panna cotta|"
            r"creme brulee|\w*gruetze|goetterspeise|goetter speise|wackelpudding|profiteroles|"
            r"(?<!del )monte(?= ?(?:$|\d|schoko|snack|drink|vanille|cherry|crunchy|versch))|dany sahne|grand dessert|griess ?(?:pudding|brei|dessert)|creme caramel|"
            r"quarkspeise|zabaione)\b",
            r"\bzum kochen\b|\bpulver\b|\bsosse\b|\bsauce\b|hafergruetze|gerstengruetze|\bkaffee\w*",
            Dish("dessert", KIND_DESSERT, 125, 6),
        ),
        (
            r"\b(?:\w*kaiserschmarrn|germknoedel|dampfnudeln?)\b",
            None,
            Dish("mehlspeise", KIND_DESSERT, 200, 7),
        ),
        (
            r"\b(?:fruchtzwerge|milchschnitte|kinder pingui|quetschie\w*|quetschbeutel|"
            r"fruchtquark|\w*obstbecher|obstsalat)\b",
            None,
            Dish("becher", KIND_SNACK, 100, 7),
        ),
        (
            r"\b(?:\w*torte|\w*kuchen|\w*strudel|\w*muffins?|donuts?|"
            r"berliner(?= ?(?:$|\d|mit\b|gefuellte?\b|pfannkuchen|marmelade))|eclairs?|"
            r"\w*schnecken?)\b",
            r"flammkuchen|reibekuchen|zwiebelkuchen|pfannkuchen|lebkuchen|\bnudel\w*|weinberg|"
            r"\bback(?:en|misch\w*|hilfe\w*|form\w*|papier|zutat\w*)\b|\bform\w*",
            Dish("kuchen", KIND_SNACK, 110, 9),
        ),
        (
            r"\b(?:pizza ?snacks?|pizza ?taschen?|piccolinis?|pizza ?ecken?|pizza ?schnecken?|"
            r"pizza ?baguettes?|mini ?pizzen|mini ?pizzas?)\b",
            None,
            PIZZA_SNACK,
        ),
        (
            r"\b(?:\w*pizza|\w*pizzas|\w*pizzen|\w*pinsa|calzone|lahmacun|tradizionale)\b",
            r"\bpizza kaese (?:gerieben|geraspelt)|\bgerieben\w* pizza",
            PIZZA,
        ),
        (r"\b\w*flammkuchen\b", None, Dish("flammkuchen", KIND_MEAL, 280, 8)),
        (
            r"\b(?:kraeuter|knoblauch) ?(?:butter ?)?(?:baguettes?|brot|ciabatta)\b|"
            r"\b(?:baguettes?|ciabatta) (?:mit )?(?:kraeuter|knoblauch)\w*\b",
            None,
            GARLIC_BREAD,
        ),
        (
            rf"\b(?:{_TOPPINGS})\b.*\b\w*baguettes?\b|\b\w*baguettes?\b.*\b(?:{_TOPPINGS})\b",
            r"\bfuer\b",
            BAGUETTE,
        ),
        (r"\b\w*lasagne\b", None, Dish("lasagne", KIND_MEAL, 400, 6)),
        (
            r"\b(?:\w*auflauf|\w*gratin|moussaka|quiche\w*|zwiebelkuchen)\b",
            r"\bfuer\b",
            Dish("auflauf", KIND_MEAL, 350, 7),
        ),
        (
            r"\b(?:\w*sandwich(?:es?)?|panini|\w*croissants?|\w*wraps? mit|chicken? wraps?|"
            r"snack|\w*snack chicken|(?!\w*(?:maul|teig)tasche)\w*taschen? mit|\w*broetchen mit|"
            r"laugen\w+ mit)\b",
            r"\btoast (?:\w+ )?sandwich(?:es)?$|"
            r"\b\w*(?:gurken?|paprika|moehren|karotten|tomaten?|kaese|salami|wuerstchen|sticks|nuss|"
            r"nuesse|mais\w*|aepfel|apfel|trauben)\b.*\bsnack\b|\bsnack \w*(?:gurken?|paprika|"
            r"tomaten?|moehren|karotten|salami|wuerstchen|kaese|mais|aepfel|apfel|trauben)\b|"
            r"\bwraps? mit (?:lein|chia|voll|saat|koerner|kuerbis|quinoa|hafer|weizen)\w*",
            Dish("snack", KIND_SNACK, 180, 10),
        ),
        (
            # (no places: "Bitburger", "Oldenburger", "Limburger")
            r"\b(?:(?:ham|cheese|chicken|beef|fisch|fish|veggie|vegan\w*|gemuese|mini|doppel|double|"
            r"rinder?|haehnchen|crispy)?burger|\w*doener|\w*hot ?dogs?|gyros pita)\b",
            r"\b(?:burger|doener) ?(?:sauce|gurken|brot|fleisch|style|buns?|broetchen|patt\w*)\b|hackfleisch|\bhack\b|gewuerz\w*|\bfleisch\b|wuerstchen|wiener|zwiebeln|gurken",
            Dish("burger", KIND_MEAL, 220, 10),
        ),
        (
            r"\b(?:\w* ?terrine|heisse tasse|cup nudeln|nudel cup|cup noodles?|yum yum|"
            r"instant ?nudeln?|nudelsnack|pasta snack|\w*becher ?gericht)\b",
            r"sueltz\w*|pate|leber|suelze|schuessel",
            Dish("becher-gericht", KIND_MEAL, 400, 5),
        ),
        (
            r"\b(?:\w*eintopf|\w*suppe|chili (?:con|sin) carne|soljanka|minestrone)\b",
            r"suppen\w+|\bfuer\b|\bbasis\b",
            Dish("suppe", KIND_MEAL, 400, 5),
        ),
        (
            r"\bravioli\b(?! sauce).*\b(?:dose|sauce|tomatensauce|bolognese)\b|\bdosenravioli\b",
            None,
            Dish("ravioli", KIND_MEAL, 400, 4),
        ),
        (
            r"\b(?:schlemmer ?filet|schlemmerfilet|filegro)\b",
            None,
            Dish("schlemmerfilet", KIND_MEAL, 190, 9),
        ),
        (
            r"\b(?:\w*fischstaebchen|fisch ?staebchen|backfisch ?staebchen|\w*nuggets?|"
            r"chicken? ?(?:stripes?|wings?|crossies?))\b",
            None,
            Dish("panade", KIND_MEAL, 150, 9),
        ),
        (r"\bfish (?:and |n )?chips?\b", None, Dish("fish-chips", KIND_MEAL, 400, 8)),
        (
            r"\b(?:fertiggerichte?|\w*pfannengerichte?|\w*nudelpfanne|\w*reispfanne|"
            r"\w*gemuesepfanne|\w*gyrospfanne|\w*bratreis?|bami goreng|nasi goreng|paella|"
            r"\w*frikassee|\w*geschnetzeltes?|butter chicken|chicken tikka\w*|\w*stroganoff|"
            r"spaghetti (?:bolognese|carbonara)|tortellini in|kaesespaetzle|curry king|currywurst mit|\w*maennersache|"
            r"haehnchen curry|chicken curry|rahm ?schwammerl|gyoza|fruehlingsrollen?|"
            r"mini ?fruehlingsrollen?|\w*menue|koenigsberger klopse|\w*roulade mit|gulasch mit)\b",
            # (raw strips of meat are an ingredient: "Puten-Geschnetzeltes"; a dish in its sauce
            # says so: "Zürcher Geschnetzeltes", "Geschnetzeltes mit Champignons")
            r"\b(?:gewuerzt|frisch|vom schwein|vom rind|kochbox)\b|\bpaella ?reis\b|"
            r"^(?!.*(?:zuercher|rahm|geschnetzeltes? (?:mit|in)\b)).*geschnetzeltes?\b",
            Dish("fertiggericht", KIND_MEAL, 300, 8),
        ),
        (
            r"\b(?:\w*pommes|(?:\w+ )?frites|wedges|\w*kroketten?|roesti|roestis|reiberdatschi|"
            r"kartoffelpuffer|reibekuchen)\b",
            r"\b(?:sauce|sosse|gewuerz\w*|salz|chips|schneider)\b",
            FRIES,
        ),
        (r"\brahm ?(?:blatt)?spinat\b|\bblubb\b", None, CREAM_SPINACH),
    )
)
# frozen "Pilz-Pfanne" is one, too; ice cones ("Schoko-Vanille Hörnchen") are ice
_FROZEN_PAN_RE = re.compile(r"\b\w*pfanne\b")
_FROZEN_CONE_RE = re.compile(r"\b(?:\w*hoernchen|\w*becher|am stiel)\b")
# frozen pasta is a dish ("Pappardelle Creme Spinaci"), dry pasta an ingredient
_FROZEN_PASTA_RE = re.compile(
    r"\b(?:tagliatelle|pappardelle|penne|spaghetti|rigatoni|fusilli|nudeln|gnocchi|tortellini|cannelloni)\b"
)
_FROZEN_PASTA = Dish("fertiggericht", KIND_MEAL, 300, 8)
_TOPPING_RE = re.compile(rf"(?:{_TOPPINGS})")
# sorts whose own words look like a part ("Knoblauchbutter Baguette", "Sahne Pudding", "Ravioli
# in Tomatensauce")
_PART_OK = frozenset(
    {
        "baguette",
        "kraeuterbaguette",
        "joghurt",
        "dessert",
        "becher",
        "eis",
        "ravioli",
        "becher-gericht",
    }
)
_MILK_RICE_CUP = re.compile(r"\bmilchreis\b")
_CREAM_RE = re.compile(
    r"sahne|rahm|\becke\b|schoko|\bcookies?\b|crunch|knusper|smarties|\bfein|\bmousse\b|"
    r"karamell?|\bnougat\b|stracciatella|\bgenuss\b|\bdessert\b"
)
_FRUIT_RE = re.compile(
    r"frucht|fruecht|erdbeer|himbeer|kirsch|pfirsich|maracuja|heidelbeer|waldbeer|beeren|vanille|"
    r"zitrone|limette|mango|banane|apfel|aprikose|kokos|honig|\bmuesli\b|versch|sorten|\becke\b|"
    r"activia|almighurt|froop|trink|\bauf\b"
)
# a yoghurt with one of these words in its name is no plain one, whatever its description says
_TASTE_RE = re.compile(
    r"frucht|fruecht|erdbeer|himbeer|kirsch|pfirsich|maracuja|heidelbeer|waldbeer|beeren|vanille|"
    r"zitrone|limette|mango|banane|apfel|aprikose|kokos|honig|\becke\b|schoko|stracciatella|"
    r"nougat|crunch|knusper|\btrink"
)
_POWDER_RE = re.compile(r"\bpudding ?pulver\b|\bpudding\b.*\bzum kochen\b")
_PLAIN_RE = re.compile(
    r"natur|griechisch|\bmild(?:er)?\b|\bfett\b|\d ?%|cremiger?|stichfest|\btotal\b|tuerkisch|"
    r"\bpur\b"
)


@lru_cache(maxsize=8192)
def dish_for(name: str, description: str = "", frozen: bool = False) -> Dish | None:
    """The sort of ready food a name stands for; None for an ingredient ("Baguette",
    "Pizzateig", "Salami"). The description only says that it is frozen or which sorts."""
    text = fold(name)
    if not text:
        return None
    note = fold(description)
    if _PETFOOD_RE.search(f"{text} {note}") or _PET_BRAND_RE.search(text):
        return None
    if _NO_DISH_RE.search(text):
        return None
    # (a note like "gekühlt oder tiefgefroren" is no frozen dish)
    frozen = frozen or bool(_FROZEN_RE.search(text))
    frozen = frozen or (bool(_FROZEN_RE.search(note)) and not _OR_FROZEN_RE.search(note))
    for yes, no, dish in _RULES:
        if (hit := yes.search(text)) is None or (no is not None and no.search(text)):
            continue
        if _part_of(text, hit, dish):
            continue
        if dish is FRUIT_YOGHURT:
            return _yoghurt(text, note)
        return dish
    if frozen and (_FROZEN_PASTA_RE.search(text) or _FROZEN_PAN_RE.search(text)):
        return _FROZEN_PASTA
    if frozen and _FROZEN_CONE_RE.search(text) and "kipferl" not in text:
        return ICE
    return None


def _part_of(text: str, hit: re.Match[str], dish: Dish) -> bool:
    """Dough, a sauce, spices … of the dish ("Pizza Teig", "Lasagne Platten"): the part
    is the word of the dish itself or the one right behind it. What is "für Pizza" is none."""
    if _FOR_RE.search(text[: hit.start()]):
        return True
    if dish.sweets or dish.id in _PART_OK:
        return False
    after = text[hit.end() :].split()
    words = hit.group(0).split()
    if after and not (after[1:] and _TOPPING_RE.fullmatch(after[0])):
        words.append(after[0])  # "Pizza Käse" is for a pizza, "Pizza Käse Schinken" is one
    return any(_PART_RE.fullmatch(word) for word in words)


def _yoghurt(text: str, note: str) -> Dish:
    """Which yoghurt: a creamy one is a dessert, one with fruit a snack, a plain one an
    ingredient that can be a snack."""
    if "griech" in text and not _TASTE_RE.search(text):
        return PLAIN_YOGHURT  # "Sahnejoghurt nach griechischer Art" is for the kitchen
    if _CREAM_RE.search(text):
        return CREAM_YOGHURT
    if _FRUIT_RE.search(text):
        return FRUIT_YOGHURT
    if _PLAIN_RE.search(text) or _PLAIN_RE.search(note):
        return PLAIN_YOGHURT
    return FRUIT_YOGHURT if _FRUIT_RE.search(note) else PLAIN_YOGHURT


def dish_of(name: str, description: str = "") -> str | None:
    """The id of the ready dish a name stands for ("pizza"), None for an ingredient. A
    plain yoghurt, chips and chocolate are ingredients too: None."""
    dish = dish_for(name, description)
    return None if dish is None or dish.plain or dish.sweets else dish.id


# snacks and full meals of the same thing go together ("Pizza Snack" is a small pizza)
_FAMILY = {"pizzasnack": "pizza", "sahnejoghurt": "joghurt"}


# a product with one of these words only tastes of the fruit or vegetable it names: "Volvic
# Tee Zitrone", "Schokolade Ingwer-Limette", "Baguette 175 g, Knoblauch", "Paprika
# edelsüß" – (words of their own or the end of a compound: "Apfelsaft")
_TASTES_OF_RE = re.compile(
    r"\b\w*(?:tee|limonade|limo|brause|schorle|nektar|saft|direktsaft|sirup|likoer|smoothie|radler|"
    r"punsch|wasser|cola|drink|schokolade|bonbons?|gummis?|kekse?|riegel|pralinen?|kuchen|torte|"
    r"waffeln?|marmelade|konfituere|gelee|aufstrich|dressing|ketchup|sauce|sosse|pesto|dip|suppe|"
    r"bruehe|chips|cracker|peanuts|erdnuesse|nuesse|popcorn|baguettes?|ciabatta|brot|broetchen|"
    r"wurst|wuerste|wuerstchen|salami|garnelen|hering\w*|frikadellen?|kaese|gouda|camembert|"
    r"hummus|joghurts?|quark|gewuerz|gewuerzmischung|gewuerzsalz|salz|pulver|oel|essig|brei)\b|"
    r"\b(?:fanta|sprite|volvic|teekanne|messmer|fix|gerebelt|gemahlen|granuliert|getrocknet|"
    r"edelsuess|rosenscharf|gruenlaender|bresso|boursin|almette|exquisa|hipp|alete|bebivita|"
    r"shampoo|duschgel|seife)\b"
)
# … and with one of these of whatever it names ("Parmesan Dressing", "Joghurt Bonbons")
_NEVER_THE_THING_RE = re.compile(
    r"\b\w*(?:eistee|limonade|brause|dressing|ketchup|bonbons?|shampoo|duschgel|knallerbsen?|"
    r"waermflasche)\b"
)
# what may follow an ingredient inside a compound of the same thing ("Paprika|schoten");
# anything else is another product ("Honig|pomelo", "Senf|gurken")
_SAME_REST = (
    "filet",
    "fleisch",
    "stueck",
    "scheibe",
    "wuerfel",
    "streifen",
    "mix",
    "mischung",
    "sorte",
    "schnitzel",
    "steak",
    "brust",
    "keule",
    "schenkel",
    "packung",
    "spiess",
    "ragout",
    "bohne",
    "pad",
    "kapsel",
    "pulver",
    "schote",
    "rispe",
    "kopf",
    "koepfe",
    "bund",
    "netz",
    "knolle",
    "staude",
    "herz",
    "roeschen",
    "zehe",
    "stange",
    "aufschnitt",
    "block",
    "flocken",
    "koerner",
    "blatt",
    "spitzen",
    "kolben",
    "sprossen",
    "speck",
    "brot",
    "wurst",
    "wuerst",
    "huelse",
    "broetchen",
    "kaese",
    "essig",
    "nuss",
    "saat",
    "faeden",
    "rohmasse",
    "blaett",
    "tablette",
    "rolle",
    "nnaise",
)
# what a canned vegetable or fruit lies in: "Mais ohne Salz", "Ananasscheiben in Ananassaft"
_LIES_IN_RE = re.compile(r" (?:in|im|ohne) (?:\w+em |eigenem )?\w*(?:saft|sirup|wasser|salz)\b.*$")
_PLURALS = frozenset({"", "n", "e", "en", "s", "er", "nen"})
# first parts that only look like the thing: "Knall|erbsen", "Sch|lauch", "Wurstsalat|gurken"
_TRAPS = frozenset({"knall", "sch", "wurst"})


@lru_cache(maxsize=16384)
def only_tastes_of(name: str, other: str) -> bool:
    """True when the product `other` is no `name` but only named after it: "Volvic Tee
    Zitrone" is no lemon, "Knallerbsen" are no peas, a "Honigpomelo" is no honey. What the
    ingredient says itself counts ("Zitronensaft" is a juice)."""
    mine, its = fold(name), fold(other)
    if not mine or not its or mine == its:
        return False
    own = _TASTES_OF_RE.search(mine) or _NEVER_THE_THING_RE.search(mine)
    if own is None:
        if _NEVER_THE_THING_RE.search(its):
            return True
        fresh = guess_category(name) == "Obst & Gemüse" and "kraeuter" not in mine
        kept = _LIES_IN_RE.sub("", its)
        if ingredient_key(name) not in kept:
            kept = its  # "Fisch in Zitronen-Saft" is no lemon
        if fresh and _TASTES_OF_RE.search(kept):
            return True
    word = ingredient_key(name)
    if " " in word or len(word) < 4:
        return False
    named = other_thing = False
    for token in its.split():
        if token.endswith(word) or token[:-1].endswith(word) or token[:-2].endswith(word):
            head = token[: token.rfind(word)]
            if head in _TRAPS:
                other_thing = True
            else:
                named = True
        elif token.startswith(word):
            rest = token[len(word) :]
            if rest in _PLURALS or any(part.startswith(_SAME_REST) for part in (rest, rest[1:])):
                named = True
            else:
                other_thing = True
    return other_thing and not named


def same_food(name: str, other: str, description: str = "") -> bool:
    """Can `other` (a product, an offer, a price; with its description) be the thing `name`
    asks for? A ready dish only by the same dish, an ingredient never by a ready dish:
    "Baguette" ↮ "Bistro Baguette Salami", "Salami" ↮ "Pizza Salami". Nor is a product the
    thing it only tastes of (only_tastes_of()). The names can be ingredient keys, too
    ("chicke nugget")."""
    if ingredient_key(name) == ingredient_key(other):
        return True  # one name, maybe as its key ("fish chip" of "Fish & Chips")
    mine, its = dish_of(name), dish_of(other, description)
    if mine is None and its is None:
        return not only_tastes_of(name, other)
    if mine == "dessert" and its is None and _POWDER_RE.search(fold(other)):
        return "pudding" in fold(name)  # "1 Pck. Vanillepudding" of a recipe is the powder
    if mine is None or its is None:
        # a yoghurt for the kitchen can be any plain one, and the other way round ("Joghurt,
        # versch. Sorten"), but none that is named after its fruit
        both = f"{fold(name)} {fold(other)}"
        if (mine or its) == "ravioli":
            return ingredient_key(name) == "ravioli" or ingredient_key(other) == "ravioli"
        return (
            any(word in fold(name) and word in fold(other) for word in ("joghurt", "skyr"))
            and ("griech" in both or _CREAM_RE.search(both) is None)
            and _TASTE_RE.search(both) is None
        )
    return _FAMILY.get(mine, mine) == _FAMILY.get(its, its)


# ----------------------------------------------------------------------
# Portions
# ----------------------------------------------------------------------


def _multi(text: str) -> tuple[int, float, str] | None:
    """ "4 x 150 g" -> (4, 150, "g")."""
    found = MULTI_RE.search(text or "")
    if found is None:
        return None
    count, size = int(found.group(1)), float(found.group(2).replace(",", "."))
    unit = found.group(3).lower()
    if unit in ("kg", "l"):
        size, unit = size * 1000, "g" if unit == "kg" else "ml"
    return (count, size, unit) if 1 < count <= 24 and size > 0 else None


def servings_for(
    dish: Dish, pack: tuple[float, str] | None, name: str = "", description: str = ""
) -> int:
    """How many people one pack feeds: its single cups or pieces, else by the usual
    portion; a small pack is one portion."""
    for text in (name, description):
        found = _multi(text)
        if found is None:
            continue
        count, size, unit = found
        if pack and pack[1] == unit and abs(count * size - pack[0]) > 0.1 * pack[0]:
            continue  # the size of another sort
        if size >= PIECE_SHARE * dish.portion or dish.kind in (KIND_DESSERT, KIND_SNACK):
            return _cap(count * max(1, round(size / dish.portion)))
        return _cap(count * size / dish.portion + 0.5)  # "Fischstäbchen 15 x 30 g": for 3
    if not pack or not pack[0]:
        return 1
    amount, unit = pack
    if unit == "Stück":
        return _cap(round(amount))
    if unit not in ("g", "ml", "kg", "l"):
        return 1
    if unit in ("kg", "l"):
        amount *= 1000
    if dish.kind != KIND_MEAL and amount <= 250:
        return 1
    return _cap(int(amount / dish.portion + 0.5))


def _cap(value: float) -> int:
    return max(1, min(MAX_SERVINGS, int(value)))


def ready_of(product: dict[str, Any]) -> Ready | None:
    """What a product of the product database (or a stock item with name, category and
    pack) is as food; None for an ingredient or something not to eat. What the user chose
    ("eat": {kind | "none", servings}) counts before the rules."""
    ready = _by_rules(product)
    chosen = product.get("eat") if isinstance(product.get("eat"), dict) else {}
    kind = chosen.get("kind")
    if kind == EAT_NONE:
        return None
    if kind in KINDS:
        servings = chosen.get("servings") or (ready.servings if ready else 1)
        return Ready(kind, _cap(servings), ready.dish if ready else "eigenes", True)
    return ready


def known_pack(product: dict[str, Any]) -> tuple[float, str] | None:
    """The pack of an article (amount, unit), None when nobody knows it: a receipt line or
    an own article without a size is stored as "1 Stück", what is sold by the piece says so
    ("je Stück", "Backshop")."""
    if not product.get("pack_amount") or not product.get("pack_unit"):
        return None
    pack = (float(product["pack_amount"]), str(product["pack_unit"]))
    if pack == (1.0, "Stück"):
        text = " ".join(str(product.get(field) or "") for field in ("brand", "name", "description"))
        return pack if _BY_PIECE_RE.search(fold(text)) else None
    return pack


def _by_rules(product: dict[str, Any]) -> Ready | None:
    kind = product.get("kind") or KIND_FOOD
    category = str(product.get("category") or "")
    if kind not in (KIND_FOOD, KIND_DRINKS, KIND_UNKNOWN) or is_nonfood_category(category):
        return None
    name = " ".join(
        str(product.get(field) or "").strip() for field in ("brand", "name") if product.get(field)
    )
    description = str(product.get("description") or "")
    pack = known_pack(product)
    dish = dish_for(name, description, category == "Tiefkühl")
    if dish is None and _MILK_RICE_CUP.search(fold(name)) and pack and pack[0] <= 250:
        dish = MILK_RICE
    if dish is None or kind == KIND_DRINKS or category == "Getränke":
        if kind == KIND_DRINKS and category == "Getränke":
            count = 1 if not pack or pack[1] != "ml" else _cap(round(pack[0] / 250))
            return Ready(KIND_DRINK, count, "getraenk", False)
        return None
    tiny = pack is not None and pack[1] in ("g", "ml") and pack[0] < SMALL_PACK
    if tiny and dish.kind == KIND_MEAL and dish.id not in _INSTANT:
        return None  # a powder for it: "Lasagne 35 g"
    servings = servings_for(dish, pack, str(product.get("name") or ""), description)
    result = dish.kind
    if dish is PIZZA and pack == (1.0, "Stück"):
        result = KIND_SNACK  # a slice from the bakery counter
    return Ready(result, servings, dish.id, not (dish.plain or dish.sweets))


# ----------------------------------------------------------------------
# A rough price when nothing is known
# ----------------------------------------------------------------------

# EUR per kg / l of an aisle, on the low side of what a shop asks
_AISLE_PRICES = {
    "Obst & Gemüse": 3.0,
    "Fleisch & Fisch": 12.0,
    "Milchprodukte & Eier": 5.0,
    "Käse & Aufschnitt": 12.0,
    "Brot & Backwaren": 4.0,
    "Nudeln, Reis & Getreide": 3.0,
    "Konserven & Gläser": 3.5,
    "Gewürze, Öle & Saucen": 10.0,
    "Backen & Süßes": 7.0,
    "Tiefkühl": 6.0,
    "Getränke": 1.5,
}
_OTHER_PRICE = 7.0
_ROUGH_PACK = {"Gewürze, Öle & Saucen": 100.0}
_PACK_GRAMS = 300.0


def rough_entry(name: str, category: str | None = None) -> dict[str, Any]:
    """A price of an ingredient nobody knows a price of, by its dish or aisle: {name,
    amount, unit, price} like the bundled estimates (pricing.make_entry())."""
    dish = dish_for(name)
    aisle = category or guess_category(name)
    if dish is not None:
        amount, per = max(dish.portion, 100.0), dish.price
    else:
        amount, per = _ROUGH_PACK.get(aisle, _PACK_GRAMS), _AISLE_PRICES.get(aisle, _OTHER_PRICE)
    unit = "ml" if aisle == "Getränke" or dish is ICE else "g"
    return {
        "name": name or ingredient_key(name),
        "amount": amount,
        "unit": unit,
        "price": round(amount / 1000 * per, 2),
    }
