"""The AI invents dishes (1.9.0, AI feature "invent" – off until somebody switches it on).

async_invent() asks for a few new dishes that use up what has to go, whole packs of fresh
food, this week's offers and what is in season, and fit the household. Every answer is
checked by rules (check_draft()) before anybody sees it: a dish that names nothing new, has
no amounts, impossible amounts or something the household does not eat – in its ingredients,
its name or its steps – is dropped. What is left are drafts of recipes on trial (trials.py)
– stored by whoever takes them (add_trial()).

Privacy – what the AI gets: food in the stock (name, amount, date), opened packs, offers
(product, price), the month, the household's diet / allergies / dislikes / kitchen devices
/ time ("Person 1", never a name), how often there is meat, names of recipes and what the user
typed for this request (motto, wish). Never notes, own texts of the plan ("Essen bei Oma"),
stores or addresses.
"""

from __future__ import annotations

from datetime import date, timedelta
import logging
import math
import re
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import AI_FEATURE_INVENT, MEAL_LABELS
from .ingredients import fold, guess_category, ingredient_key, normalize_ingredient
from .pricing import convert, to_pricing_base
from .profile import INVISIBLE
from .trials import ORIGIN_AI, trial_info

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

AI_TASK_NAME = "Essensplaner Rezeptidee"
AI_TIMEOUT = 180  # like the week plan
AI_PAYLOAD_MAX = 12000
# recipes per request: more do not fit into the output limit of cloud models (Home
# Assistant's Anthropic integration: 3000 tokens by default); an answer that is cut off all
# the same is asked for again with half as many
MAX_PER_REQUEST = 3
MAX_RECIPES = 6
MAX_REQUESTS = 4
TOO_LONG = "ai_too_long"

STOCK_MAX = 20
OFFERS_MAX = 15
BOOK_NAMES = 30
TRIAL_NAMES = 20
AVOID_MAX = 30
PLANNED_AROUND = 7  # days before and after whose dishes are named

NAME_MAX = 80
INGREDIENT_MAX = 60  # name of an ingredient
LINE_MAX = 120  # an ingredient as a line of text
UNIT_MAX = 20
NOTE_MAX = 80
AMOUNT_MAX = 100_000.0
DESCRIPTION_MAX = 300
STEP_MAX = 500
MIN_INGREDIENTS = 3
MAX_INGREDIENTS = 25
MIN_STEPS = 2
MAX_STEPS = 12
MAX_TAGS = 6
MAX_MINUTES = 600

CHECK_HINT = "⚠️ Bitte Zutaten auf Allergene prüfen"

# the tags of the project an invented recipe may have (ai_sort.ALLOWED_TAGS plus those the
# starter recipes, the kinds and the variety of the week plan use); vegetarisch / vegan are
# never taken from the AI, see set_diet_tag()
_EXTRA_TAGS = (
    "Hauptgericht",
    "Frühstück",
    "Snack",
    "Klassiker",
    "Italienisch",
    "Asiatisch",
    "Mexikanisch",
    "Griechisch",
    "Indisch",
    "Orientalisch",
    "Französisch",
    "Spanisch",
    "Amerikanisch",
    "Deutsch",
    "Hähnchen",
    "Pute",
    "Rind",
    "Schwein",
    "Hackfleisch",
    "Fisch",
    "Reis",
    "Kartoffeln",
    "Curry",
    "Pfanne",
    "Ofen",
)
_DIET_TAGS = frozenset({"vegetarisch", "vegan"})

# ready sauces, pastes and mixes: what is in them says only the label
_READY_MIX = re.compile(
    r"\b\w*(?:curry ?paste|satay\w*|erdnusspaste|misopaste|wuerzpaste|harissa|sambal\w*|"
    r"fertigsosse|fertigsauce|bratensosse|bratensauce|sossenpulver|sossenbinder|"
    r"bruehe|bruehwuerfel|bouillon|fond|pesto|teriyaki\w*|hoisin\w*|austernsosse|austernsauce|"
    r"barbecuesauce|barbecuesosse|bbq|chilisosse|chilisauce|grillsosse|grillsauce|"
    r"wuerzmischung|gewuerzmischung|fix|marinade|dressing|remoulade|ketchup|kimchi|"
    r"tuetensuppe|dosensuppe)\b|\bpaste\b"
)
# allergens that are usually in an ingredient although its name does not say so – with one of
# these allergies the dish is dropped (patterns on the folded name without spaces)
_LIKELY_ALLERGENS: tuple[tuple[re.Pattern[str], frozenset[str]], ...] = tuple(
    (re.compile(pattern), frozenset(allergens.split()))
    for pattern, allergens in (
        ("satay|erdnuss", "erdnuesse"),
        ("satay", "soja"),
        ("pesto", "nuesse laktose"),
        ("teriyaki|hoisin|ponzu|austernso|austernsa|asiaso|asiasa|wokso|woksa", "soja gluten"),
        ("hoisin|falafel|burgerbroetchen|burgerbun|hamburgerbroetchen|bagel", "sesam"),
        ("fladenbrot|pide$|tuerkischesbrot", "sesam"),
        (
            "currypaste|kimchi|austernso|austernsa|nasigoreng|bamigoreng|paella|wantan|gyoza",
            "krebstiere",
        ),
        ("currypaste|kimchi", "fisch"),
        ("misopaste|gyoza|wantan|fruehlingsrolle|dumpling|nasigoreng|bamigoreng", "soja"),
        ("bruehe|bruehwuerfel|bouillon|fond$|fonds$|suppenpulver", "sellerie"),
        ("wurst|wuerst|leberkaese|fleischkaese|salami", "sellerie senf"),
        ("bratenso|bratensa|sossenpulver|sossenbinder|saucenbinder|tuetensuppe", "gluten sellerie"),
        ("^fix|fix$|gewuerzmischung|wuerzmischung|wuerzpaste|wuerzpulver", "sellerie senf"),
        ("^fix|fix$|falafel|worcester|misopaste|surimi|muesli", "gluten"),
        ("mayo|remoulade|cocktailso|cocktailsa|burgerso|burgersa", "ei senf"),
        ("dressing", "ei senf laktose"),
        ("vinaigrette|barbecue|bbq|grillso|grillsa|currypulver", "senf"),
        ("gewuerzgurke|essiggurke|sauregurke|cornichon|mixedpickles", "senf"),
        ("lasagneplatte|lasagneblaett|gnocchi|frischenudel|frischepasta|frischetagl", "ei"),
        ("kartoffelknoedel|kartoffelkloss|kartoffelkloess|krokette", "ei"),
        ("nudelsalat|kartoffelsalat|thunfischsalat", "ei senf"),
        (
            "paniert|kartoffelpuffer|reibekuchen|surimi|nasigoreng|bamigoreng|eiscreme|vanilleeis",
            "ei",
        ),
        ("muesli|granola|knuspermuesli", "nuesse"),
        ("naan|margarine|kartoffelpueree|kartoffelbrei|pueree?pulver|^fix|fix$", "laktose"),
    )
)
# … and of these also when only a step names them ("mit Brühe ablöschen")
_MIXES_OF_STEPS = {
    re.compile(r"(bruehe|bruehwuerfel|bouillon)\b"): frozenset({"sellerie"}),
    re.compile(r"(curry ?paste|kimchi)\b"): frozenset({"fisch", "krebstiere"}),
}
# how the AI may call an allergen besides the words of profile.py (folded parts of words ->
# ALLERGENS id)
_ALLERGEN_TEXTS: tuple[tuple[str, str], ...] = (
    ("gluten", "gluten"),
    ("getreide", "gluten"),
    ("wheat", "gluten"),
    ("barley", "gluten"),
    ("laktose", "laktose"),
    ("lactose", "laktose"),
    ("dairy", "laktose"),
    ("schalenfruecht", "nuesse"),
    ("schalenfrucht", "nuesse"),
    ("krusten", "krebstiere"),
    ("schalentier", "krebstiere"),
    ("weichtier", "krebstiere"),
    ("shellfish", "krebstiere"),
    ("crustac", "krebstiere"),
    ("mollus", "krebstiere"),
)
NAMED_MAX = 30  # an allergen of the AI that nothing knows, in the hint
NAMED_COUNT = 3

# the most one serving can have (g / ml)
_MAX_MEAT = 400.0
_MAX_DRY = 250.0  # pasta, rice, grains as sold
_MAX_FRESH_PASTA = 450.0
_MAX_OIL = 60.0
_MAX_SALT = 15.0
_MAX_SPOONS = 8.0  # EL of one thing
_MAX_EGGS = 5.0
_MIN_TOTAL = 80.0
_MIN_TOTAL_SMALL = 15.0  # a variant of biscuits, a sauce …
_MAX_TOTAL = 1500.0
_SALT_SPOONS = {"EL": 15.0, "TL": 5.0, "Prise": 0.5, "Msp.": 0.3}
_FRESH_PASTA = re.compile(r"gnocchi|spaetzle|schupfnudel|frisch|tortellini|ravioli|maultasche|teig")
_FRYING = re.compile(r"fritt|ausback")  # the oil of a deep fryer is not eaten
_COOKED = re.compile(r"\b(dosen?|glas|(vor)?gekocht\w*|(vor)?gegart\w*|abgetropft\w*)\b")
# meat and fish in packs without a weight: what a pack usually has (g)
_MEAT_PACK = 450.0
_SMALL_MEAT_PACK = 200.0
_SMALL_MEAT = re.compile(
    r"speck|bacon|schinken|raeucherlachs|lachsschinken|garnele|shrimp|salami|aufschnitt|chorizo"
    r"|thunfisch|sardelle|sardine|wuerfel"
)
_PACKS = frozenset({"Pck.", "Tüte", "Schale", "Dose", "Glas", "Becher"})
# things of which a little is enough: (pattern on a folded word of the name, the most one
# serving can have in g / ml, a pack or bottle without a size)
_SEASONINGS: tuple[tuple[str, re.Pattern[str], float, float], ...] = tuple(
    (text, re.compile(pattern), most, pack)
    for text, pattern, most, pack in (
        ("Backpulver oder Natron", r"^(backpulver|natron|hirschhornsalz|pottasche)", 10.0, 15.0),
        ("Hefe", r"^(trocken|frisch)?(back)?hefe(wuerfel)?$", 25.0, 7.0),
        ("Zucker", r"zucker$|honig$|sirup$|dicksaft$|^ruebenkraut$", 100.0, 500.0),
        ("Fett", r"(?<!nuss)butter$|margarine$|schmalz$|fett$|^ghee$", 80.0, 250.0),
        ("Essig", r"essig$|^balsamico$", 80.0, 500.0),
        (
            "scharfe Soße",
            r"^(tabasco|sriracha|sambal|harissa|wasabi|chilipaste|chilioel)",
            25.0,
            100.0,
        ),
        (
            "Würzsoße",
            r"^(soja|fisch|austern|hoisin|teriyaki)(so|sa)[su]|^worcester|^tamari"
            r"|^ketjap|^ponzu|^shoyu|senf$|currypaste|misopaste|^miso$",
            60.0,
            150.0,
        ),
    )
)
_SAUCE_WORDS = re.compile(r"\b(soja|fisch|austern|hoisin|teriyaki|soy|curry|miso) (so|sau|pa)")
# dry spices per serving (g); fresh herbs are not meant
_MAX_SPICE = 15.0
_MAX_STRONG_SPICE = 6.0
_SPICE = re.compile(
    r"pfeffer$|paprikapulver|currypulver|^curry$|kuemmel$|kurkuma|kreuzkuemmel|^zimt|gewuerz"
    r"|chiliflocken|chilipulver|cayenne|muskat|nelke|kardamom|piment|^anis|sternanis|safran"
    r"|sumach|zatar|garam|hanout|baharat|bockshorn|wacholder|lorbeer|knoblauchpulver"
    r"|zwiebelpulver|ingwerpulver|senfkoerner|senfpulver|fenchelsamen|^vanillepulver"
)
_STRONG_SPICE = re.compile(
    r"cayenne|chiliflocken|chilipulver|muskat|nelke|kardamom|piment|safran|sternanis|wacholder"
)
_DRY_HERB = re.compile(
    r"^(oregano|thymian|majoran|basilikum|rosmarin|salbei|koriander|ingwer|petersilie|estragon"
    r"|dill|minze|kraeuter)"
)
_DRY = re.compile(r"\b(getrocknet\w*|gerebelt\w*|gemahlen\w*|trocken\w*)\b")
_WEIGHTS = frozenset({"g", "kg", "ml", "l", "cl", "dl", "EL", "TL", "Prise", "Msp."})
_SMALL_FACTOR = 3.0  # for a variant of a sauce, a jam or herb butter

_JSON_FORMAT = (
    '{"recipes": [{"name": "…", "description": "…", "servings": 2, "prep_time": 15, '
    '"cook_time": 20, "tags": ["…"], "ingredients": ["300 g Nudeln", "2 Paprika"], '
    '"steps": ["…"], "allergens": ["…"], "reason": "…"}]}'
)
_RULES = (
    "Regeln für jedes Rezept: Der Name ist ein kurzer, appetitlicher deutscher Gerichtname. "
    'Die Mengen sind realistisch und passen zu "servings" Portionen; jede Zutat ist eine '
    'Zeile wie "300 g Nudeln", "2 EL Öl", "1 Dose gehackte Tomaten (400 g)" – nur Zutaten, '
    "die ein deutscher Supermarkt hat. 4 bis 8 kurze Schritte auf Deutsch in der richtigen "
    "Reihenfolge, die nur Zutaten der Liste benutzen; Geflügel, Hackfleisch und Hülsenfrüchte "
    "werden durchgegart. prep_time und cook_time in Minuten. "
    '"haushalt" gilt ausnahmslos: Ernährung, Allergien, "mag_nicht" und was jede Person nicht '
    "isst, dazu die vorhandenen Küchengeräte und die Zeit. allergens: jedes Allergen, das eine "
    "Zutat enthält oder enthalten kann (auch in Fertigsoßen, Pasten und Brühe). description: "
    "ein Satz. Ist etwas frei von dem, was jemand nicht isst, steht das in Zutat, Name und "
    'Schritten dabei: "glutenfreie Nudeln", "Hafersahne", "veganes Hack", "vegane '
    'Currypaste", "Gemüsebrühe". '
    "reason: höchstens 10 Wörter, warum das Gericht gerade passt. tags nur aus: "
)
INSTRUCTIONS = (
    'Du bist ein erfahrener Koch und erfindest neue Gerichte für einen Haushalt. Gib "count" '
    "Rezepte zurück, die sich deutlich voneinander unterscheiden und nicht in "
    '"gibt_es_schon", "geplant" oder "vermeiden" stehen (auch nicht unter einem ähnlichen '
    'Namen). Brauche zuerst auf, was in "muss_weg" und "offene_packungen" steht, dann nutze '
    '"vorrat", "angebote" und "saison"; verbrauche frische Packungen (Sahne, Hackfleisch, '
    'Gemüse) möglichst ganz. Die Gerichte passen zu "mahlzeiten" und, wenn angegeben, zum '
    '"motto". "fleisch" sagt, wie oft es im Haushalt Fleisch gibt: Richte dich danach, wenn '
    'weder "motto" noch "muss_weg" etwas anderes nahelegt.'
)
_ANSWER = "Antworte nur mit JSON in genau dieser Form, ohne Erklärung: "


def _tag_words() -> dict[str, str]:
    from .ai_sort import ALLOWED_TAGS

    return {fold(t): t for t in (*ALLOWED_TAGS, *_EXTRA_TAGS)}


def instructions(task: str = INSTRUCTIONS) -> str:
    """The German instructions of a request (task: what to do)."""
    tags = ", ".join(t for t in _tag_words().values() if t not in _DIET_TAGS)
    return f"{task} {_RULES}{tags}, vegetarisch, vegan. {_ANSWER}{_JSON_FORMAT}"


# ----------------------------------------------------------------------
# What the AI gets
# ----------------------------------------------------------------------


# half of an emoji cannot be sent or saved
_HALF_EMOJI = re.compile("[\ud800-\udfff]")


def _clean(value: Any, limit: int) -> str:
    """One line of text without markdown marks ("" for anything but a text or a number)."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    try:
        text = str(value)[: 20 * limit]
    except ValueError:  # an endless number
        return ""
    text = INVISIBLE.sub("", _HALF_EMOJI.sub("", text))
    text = " ".join(text.replace("**", "").split())
    return text.strip(' #*`"„“')[:limit].strip()


def household(manager: EssensplanerManager) -> dict[str, Any]:
    """The household in German words, without names (only what is set)."""
    from .profile import food_texts, summary_texts

    profile = manager.profile
    texts = {**summary_texts(profile), "mag_nicht": food_texts(profile, profile.excluded)}
    return {key: value for key, value in texts.items() if value}


def stock_rows(
    manager: EssensplanerManager, day: date
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(what has to go, other food in the stock) – name, amount and date."""
    from .inventory import soon_for_ai

    must_go, other = [], []
    for row in soon_for_ai(manager, day):
        view = {k: v for k, v in row.items() if k != "use_soon"}
        (must_go if row.get("use_soon") else other).append(view)
    return must_go, other[:STOCK_MAX]


def _offer_rows(manager: EssensplanerManager) -> list[dict[str, Any]]:
    """This week's food offers of the active stores: [{product, price}], no stores."""
    from .ai import food_text
    from .ingredients import is_nonfood_category

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for offer in manager.offers_view("current", limit=200):
        name = _clean(offer.get("product") or offer.get("title"), 60)
        if offer.get("source") == "manual":  # typed: "Hackfleisch vom Metzger Testmann"
            name = food_text(manager, name, "")
        category = guess_category(name)
        if not name or is_nonfood_category(category) or category in ("Getränke", "Sonstiges"):
            continue
        key = ingredient_key(name)
        if key in seen:
            continue
        seen.add(key)
        row: dict[str, Any] = {"product": name}
        if isinstance(offer.get("price"), (int, float)):
            row["price"] = round(float(offer["price"]), 2)
        rows.append(row)
        if len(rows) >= OFFERS_MAX:
            break
    return rows


def _planned_names(manager: EssensplanerManager, start: date, days: int) -> list[str]:
    """Names of the recipes planned around these days (never an own text)."""
    names: list[str] = []
    for offset in range(-PLANNED_AROUND, days + PLANNED_AROUND):
        day = (start + timedelta(days=offset)).isoformat()
        for entry in manager.plan.get(day, {}).values():
            recipe = manager.recipe(entry.get("recipe_id"))
            if recipe is not None and recipe["name"] not in names:
                names.append(recipe["name"])
    return names


def _known_names(manager: EssensplanerManager, meals: list[str] | None) -> list[str]:
    """Recipe names for "gibt es schon": the trials and the dishes of the book that fit the
    meals – what was cooked last and the favourites first."""
    book = [
        r
        for r in manager.recipes.values()
        if not meals or any(manager._fits_meal(r, meal) for meal in meals)
    ]
    book.sort(key=lambda r: fold(r["name"]))
    book.sort(
        key=lambda r: (str(r.get("last_cooked") or ""), bool(r.get("favorite"))), reverse=True
    )
    trials = [r["name"] for r in manager.trial_recipes.values()][-TRIAL_NAMES:]
    return [*trials, *(r["name"] for r in book[:BOOK_NAMES])]


def situation(
    manager: EssensplanerManager, start: date, days: int, meals: list[str] | None
) -> dict[str, Any]:
    """The part of a request every feature of this module shares: stock, opened packs,
    offers, season, household."""
    from .packs import open_rests
    from .season import season_info

    info = season_info(start + timedelta(days=days // 2))
    must_go, other = stock_rows(manager, start)
    data = {
        "muss_weg": must_go,
        "vorrat": other,
        "offene_packungen": open_rests(manager, start, days),
        "angebote": _offer_rows(manager),
        "monat": info["month_name"],
        "saison": [p["label"] for p in info["produce"]][:15],
        "haushalt": household(manager),
        "mahlzeiten": [MEAL_LABELS.get(m, m) for m in meals or []],
    }
    return {key: value for key, value in data.items() if value}


def invent_payload(
    manager: EssensplanerManager,
    start: date,
    days: int,
    meals: list[str],
    count: int,
    motto: str | None = None,
    servings: int | None = None,
    avoid: list[str] | None = None,
    meat: str | None = None,
) -> dict[str, Any]:
    """The data of a request for new dishes."""
    from .planner import meat_text

    payload: dict[str, Any] = {
        "count": count,
        "servings": servings or manager.default_servings,
        **situation(manager, start, days, meals),
        "geplant": _planned_names(manager, start, days),
        "gibt_es_schon": _known_names(manager, meals),
    }
    if limit := _time_limit(manager, start, days, meals):
        payload["max_minuten"] = limit
    if wish := meat_text(manager, meals, meat, motto):
        payload["fleisch"] = wish
    if motto := _clean(motto, 200):
        payload["motto"] = motto
    if avoid := [name for n in avoid or [] if (name := _clean(n, NAME_MAX))]:
        payload["vermeiden"] = avoid[-AVOID_MAX:]
    return payload


def _time_limit(
    manager: EssensplanerManager, start: date, days: int, meals: list[str] | None
) -> int:
    """The minutes a dish may take to fit at least one of these meals (0 = no limit)."""
    limits = [
        manager.time_limit(start + timedelta(days=offset), meal)
        for offset in range(max(1, days))
        for meal in meals or [manager.default_meal]
    ]
    return 0 if not all(limits) else max(limits)


# ----------------------------------------------------------------------
# Checking an answer
# ----------------------------------------------------------------------


def _grams(ingredient: dict[str, Any]) -> float | None:
    """The amount of an ingredient in g / ml (None: without an amount)."""
    if ingredient.get("amount") is None:
        return None
    name, unit = ingredient.get("name") or "", ingredient.get("unit") or ""
    key = ingredient_key(name)
    if _is_salt(fold(name)) and unit in _SALT_SPOONS:
        return float(ingredient["amount"]) * _SALT_SPOONS[unit]
    amount, base = to_pricing_base(ingredient["amount"], unit, ingredient.get("note") or "", key)
    if amount is None:
        return None
    category = ingredient.get("category") or guess_category(name)
    return convert(amount, base, "g", key, False, category)


def _weighed(ingredient: dict[str, Any]) -> bool:
    """Is the weight of a pack known ("2 Pck. (je 400 g)")?"""
    unit = ingredient.get("unit") or ""
    return to_pricing_base(ingredient["amount"], unit, ingredient.get("note") or "")[1] != unit


def _is_oil(folded: str) -> bool:
    return any(word == "oel" or word.endswith("oel") for word in folded.split())


def _is_salt(folded: str) -> bool:
    """Salt of every kind ("Meersalz", "Salzflocken", "Fleur de Sel")."""
    return "fleur de sel" in folded or any(
        (word.endswith("salz") and word != "hirschhornsalz") or word.startswith("salzflocke")
        for word in folded.split()
    )


def _seasoning(ingredient: dict[str, Any], folded: str) -> tuple[str, float, float] | None:
    """(what it is, the most g / ml per serving, a pack without a size) of butter, sugar,
    vinegar, strong sauces, baking powder and dry spices, None for anything else."""
    for text, pattern, most, pack in _SEASONINGS:
        if any(pattern.search(word) for word in folded.split()):
            return text, most, pack
    if _SAUCE_WORDS.search(folded):
        return "Würzsoße", 60.0, 150.0
    line = f"{folded} {fold(ingredient.get('note') or '')}"
    dry = any(_SPICE.search(word) for word in folded.split()) or (
        _DRY.search(line) and any(_DRY_HERB.search(word) for word in folded.split())
    )
    if not dry or "gurke" in folded or (ingredient.get("unit") or "") not in _WEIGHTS:
        return None
    strong = _STRONG_SPICE.search(folded)
    return "Gewürz", _MAX_STRONG_SPICE if strong else _MAX_SPICE, 0.0


def amounts_problem(recipe: dict[str, Any], small: bool = False) -> str:
    """Why the amounts of a recipe cannot be right ("" = plausible): per serving at most 400
    g meat or fish, 250 g dry pasta / rice, 60 ml oil, 15 g salt of any kind, 8 EL or 5 eggs
    of something, a sensible amount of butter, sugar, vinegar, strong sauces, baking powder
    and spices (_SEASONINGS), and 80–1500 g in all. small: also a small thing (biscuits, a
    sauce, jam)."""
    servings = max(1, int(recipe.get("servings") or 1))
    frying = _FRYING.search(fold(" ".join(recipe.get("steps") or [])))
    total = meat = dry = fresh = oil = salt = 0.0
    seasonings: dict[str, float] = {}
    for ingredient in recipe.get("ingredients") or []:
        amount = ingredient.get("amount")
        if amount is None:
            continue
        line = fold(f"{ingredient.get('name') or ''} {ingredient.get('note') or ''}")
        name = fold(ingredient.get("name") or "")
        if not math.isfinite(amount) or amount <= 0:
            return "Menge fehlt"
        unit = ingredient.get("unit") or ""
        spoons = amount / (1 if unit == "EL" else 3)
        if unit in ("EL", "TL") and spoons / servings > _MAX_SPOONS:
            return "zu viele Löffel"
        if ingredient_key(name) == "ei" and unit in ("", "Stück") and amount / servings > _MAX_EGGS:
            return "zu viele Eier"
        grams = _grams(ingredient)
        category = ingredient.get("category") or guess_category(name)
        seasoning = _seasoning(ingredient, name)
        if category == "Fleisch & Fisch" and unit in _PACKS and not _weighed(ingredient):
            grams = amount * (_SMALL_MEAT_PACK if _SMALL_MEAT.search(line) else _MEAT_PACK)
        if grams is None and seasoning and (unit in _PACKS or unit == "Flasche"):
            grams = amount * seasoning[2]
        if grams is None:
            continue
        grams /= servings
        if _is_oil(name):
            if not (frying or _FRYING.search(line)):
                oil += grams
                total += grams
            continue
        total += grams
        if _is_salt(name):
            salt += grams
        elif seasoning:
            text, most, _pack = seasoning
            # spices one by one, the rest together ("Butter" and "Kräuterbutter")
            seen = grams if text == "Gewürz" else seasonings.get(text, 0.0) + grams
            seasonings[text] = seen
            frying_fat = text == "Fett" and (frying or _FRYING.search(line))
            if seen > most * (_SMALL_FACTOR if small else 1.0) and not frying_fat:
                return f"zu viel {text}"
        elif category == "Fleisch & Fisch":
            meat += grams
        elif category == "Nudeln, Reis & Getreide" and not (
            unit in ("Dose", "Glas") or _COOKED.search(line)
        ):
            if _FRESH_PASTA.search(line):
                fresh += grams
            else:
                dry += grams
    if meat > _MAX_MEAT:
        return "zu viel Fleisch oder Fisch"
    if dry > _MAX_DRY or fresh > _MAX_FRESH_PASTA:
        return "zu viele Nudeln oder zu viel Reis"
    if oil > _MAX_OIL:
        return "zu viel Öl"
    if salt > _MAX_SALT:
        return "zu viel Salz"
    if total < (_MIN_TOTAL_SMALL if small else _MIN_TOTAL):
        return "zu kleine Portionen"
    if total > _MAX_TOTAL:
        return "zu große Portionen"
    return ""


def _allergen_parts(texts: Any) -> list[str]:
    """What the AI names as allergens, one by one, without what is not in it ("keine
    Nüsse", "glutenfrei")."""
    if isinstance(texts, str):
        texts = [texts]
    parts: list[str] = []
    for text in (texts if isinstance(texts, list) else [])[:40]:
        for part in re.split(r"[,;/\n]|\baber\b", _clean(text, 200)):
            folded = fold(part)
            if folded and not re.match(r"(ohne|kein\w*|frei von|nicht|none|no)\b", folded):
                parts.append(part)
    return parts


def _allergens_of_text(text: str) -> set[str]:
    from .profile import text_allergens

    found = text_allergens(text)
    for word in fold(text).split():
        if word.endswith(("frei", "free")):
            continue
        if word.startswith("eierz"):
            found.add("ei")
        found |= {allergen for part, allergen in _ALLERGEN_TEXTS if part in word}
    return found


def named_allergens(texts: Any) -> set[str]:
    """The allergens (ids of profile.ALLERGENS) the AI names ("Milch (Laktose)",
    "Schalenfrüchte", "Cashew", "kann Spuren von Erdnüssen enthalten") – not
    "glutenfrei"."""
    found: set[str] = set()
    for part in _allergen_parts(texts):
        found |= _allergens_of_text(part)
    return found


def unknown_allergens(texts: Any) -> list[str]:
    """What else the AI names as an allergen, short and only letters, for the hint
    ("Lupine")."""
    found: list[str] = []
    for part in _allergen_parts(texts):
        text = " ".join(re.sub(r"[^\w\s-]|[\d_]", " ", part).split())[:NAMED_MAX].strip(" -")
        free = re.search(r"\w ?(frei|free)\b", fold(part))
        if text and not free and not _allergens_of_text(part) and text not in found:
            found.append(text)
    return found[:NAMED_COUNT]


def ready_mixes(recipe: dict[str, Any]) -> list[str]:
    """The ingredients of a recipe whose content only the label says ("Currypaste")."""
    return [
        i["name"]
        for i in recipe.get("ingredients") or []
        if _READY_MIX.search(fold(i.get("name") or ""))
    ]


def _likely_allergens(recipe: dict[str, Any]) -> set[str]:
    """What the ready sauces, pastes, mixes and other bought things of a recipe usually
    contain – unless the name says it is free of it ("vegane Currypaste")."""
    from .profile import free_of

    found: set[str] = set()
    for ingredient in recipe.get("ingredients") or []:
        name = ingredient.get("name") or ""
        joined = fold(name).replace(" ", "")
        for pattern, allergens in _LIKELY_ALLERGENS:
            if pattern.search(joined):
                found |= allergens - free_of(name, ingredient.get("note") or "")
    names = [fold(i.get("name") or "") for i in recipe.get("ingredients") or []]
    for pattern, allergens in _MIXES_OF_STEPS.items():
        if not any(pattern.search(name) for name in names) and any(
            pattern.search(fold(step)) for step in recipe.get("steps") or []
        ):
            found |= allergens
    return found


def allergen_check(
    manager: EssensplanerManager, recipe: dict[str, Any], unknown: list[str] | None = None
) -> str:
    """The hint of a recipe the AI wrote: somebody has an allergy, or an ingredient is a
    ready sauce, paste or mix ("" = none needed). unknown: what the AI names as allergens
    and the rules do not know."""
    allergies = manager.profile.allergies
    if allergies and unknown:
        return f"{CHECK_HINT} – die KI nennt: {', '.join(unknown)}"
    mixes = ready_mixes(recipe)
    if mixes:
        return f"{CHECK_HINT} ({', '.join(mixes[:3])})"
    return CHECK_HINT if allergies else ""


def _tags(raw: Any) -> list[str]:
    """The AI's tags in the project's words, without vegetarisch / vegan."""
    if isinstance(raw, str):
        raw = raw.split(",")
    words = _tag_words()
    tags: list[str] = []
    for value in raw if isinstance(raw, list) else []:
        tag = words.get(fold(str(value)))
        if tag and tag not in _DIET_TAGS and tag not in tags:
            tags.append(tag)
    return tags[:MAX_TAGS]


# ready things: only the label says if they are vegetarian …
_UNKNOWN_DIET = re.compile(
    r"(?<!gemuese)(?<!pilz)(?<!hefe)(bruehe|bouillon|fond|bruehwuerfel)\b|bratenso|bratensa"
    r"|sossenpulver|curry ?paste|kimchi|\bfix\b|tortellin|tortellon|ravioli|agnolotti|mezzelune"
    r"|gyoza|wan ?tan(?!s? ?(blatt|blaett))|dumpling|pierog|pirogg|pelmeni|samosa|empanada|boerek"
    r"|burek|fruehlingsrolle|\bpizza$|tiefkuehlpizza|steinofenpizza|\blasagne$|\bquiche|\bburger$"
    r"|\bpatty\b|\bpatties\b|sushi$|tuetensuppe|dosensuppe|eintopf|fertigso|fertigsa|fertiggericht"
    r"|paella(?!reis)|\b(nasi|bami)\b|\bfuellung"
)
_NAMED_FILLING = re.compile(r"gemuese|spinat|ricotta|kaese|pilz|steinpilz|mozzarella|kuerbis")
# … or vegan
_UNKNOWN_VEGAN = re.compile(
    r"keks|gebaeck|muesli|granola|gnocchi|ravioli|agnolotti|mezzelune|blaetterteig|dressing"
    r"|kartoffelpuffer|reibekuchen|krokette|pueree?pulver|margarine|knoedel|kloess|sossenbinder"
    r"|barbecue|grillso|grillsa"
    r"|schokostreusel|frische (nudel|pasta|tagliatelle)"
)


def unknown_diet(manager: EssensplanerManager, ingredients: list[dict[str, Any]]) -> bool:
    """Is there an ingredient of which nobody knows if it is vegetarian: a word no table
    knows, or a ready thing ("Brühe", "Currypaste", "Ravioli")?"""
    from .profile import known_food, says_diet, sure_note

    for ingredient in ingredients:
        name, note = str(ingredient.get("name") or ""), str(ingredient.get("note") or "")
        if not known_food(name, manager.pantry):
            return True
        filling = sure_note(note)
        for part in re.split(r"\s(?:oder|bzw\.?|und|&)\s|/", name):
            if (
                _UNKNOWN_DIET.search(fold(part))
                and not _NAMED_FILLING.search(f"{fold(part)} {filling}")
                and not says_diet(part, note)
            ):
                return True
    return False


def fitting_diet_tags(manager: EssensplanerManager, recipe: dict[str, Any]) -> list[str]:
    """The diet tags that what a recipe contains allows, the stricter first ([] when an
    ingredient is not known)."""
    from .ai_sort import _tag_allowed
    from .profile import recipe_diet, says_diet

    ingredients = recipe.get("ingredients") or []
    plain = {**recipe, "tags": [t for t in recipe.get("tags") or [] if fold(t) not in _DIET_TAGS]}
    diet = recipe_diet(plain)
    if diet not in _DIET_TAGS or unknown_diet(manager, ingredients):
        return []
    vegan = diet == "vegan" and not any(
        _UNKNOWN_VEGAN.search(fold(f"{name} {note}")) and says_diet(name, note) != "vegan"
        for i in ingredients
        for name, note in ((str(i.get("name") or ""), str(i.get("note") or "")),)
    )
    tags = ["vegan", "vegetarisch"] if vegan else ["vegetarisch"]
    return [tag for tag in tags if tag == "vegan" or _tag_allowed(tag, plain)]


def set_diet_tag(manager: EssensplanerManager, recipe: dict[str, Any]) -> None:
    """vegetarisch / vegan only by what the ingredients say, and only when every one of them
    is known: the profile believes the tag, so a wrong one would serve bacon to a
    vegetarian."""
    fits = fitting_diet_tags(manager, recipe)
    recipe["tags"] = [t for t in recipe.get("tags") or [] if fold(t) not in _DIET_TAGS] + fits[:1]


def _minutes(value: Any) -> int | None:
    match = re.search(r"\d+", _clean(value, 20))
    if match is None:
        return None
    return min(MAX_MINUTES, int(match.group()[:6]))


def _steps(raw: Any) -> list[str]:
    """The steps without their numbers ("1. Nudeln kochen")."""
    if isinstance(raw, str):
        raw = raw.split("\n")
    steps = []
    for value in raw[: MAX_STEPS + 1] if isinstance(raw, list) else []:
        if isinstance(value, dict):
            value = value.get("text") or value.get("step") or ""
        if text := re.sub(
            r"^(?:schritt\s*)?\d+\s*[.):]\s*", "", _clean(value, STEP_MAX), flags=re.I
        ):
            steps.append(text)
    return steps


def _amount(value: Any) -> float | str | None:
    """The amount of an ingredient object; raises ValueError for an impossible one."""
    if isinstance(value, str):
        return _clean(value, UNIT_MAX)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not abs(value) <= AMOUNT_MAX:  # also NaN
        raise ValueError("amount")
    return float(value)


def _ingredients(raw: Any) -> list[dict[str, Any]]:
    """The ingredients of an answer (lines of text or objects) – other types are left out,
    long texts are cut. Raises ValueError for an impossible amount."""
    if isinstance(raw, str):
        raw = raw.split("\n")
    result = []
    for value in raw[: 2 * MAX_INGREDIENTS] if isinstance(raw, list) else []:
        if isinstance(value, dict):
            name = _clean(value.get("name"), INGREDIENT_MAX)
            if not name:
                continue
            data: Any = {
                "name": name,
                "amount": _amount(value.get("amount")),
                "unit": _clean(value.get("unit"), UNIT_MAX),
                "note": _clean(value.get("note"), NOTE_MAX),
            }
        else:
            data = _clean(value, LINE_MAX) if isinstance(value, str) else ""
            if not data:
                continue
        parsed = normalize_ingredient(data)
        if (amount := parsed.get("amount")) is not None and not abs(amount) <= AMOUNT_MAX:
            raise ValueError("amount")
        if parsed.get("name"):
            result.append(parsed)
    return result


def _portions(value: Any) -> int | None:
    """The servings of an answer (None: not given, 0: nonsense)."""
    if value in (None, "") or isinstance(value, (list, dict, bool)):
        return None
    try:
        return int(float(value))
    except (OverflowError, ValueError):
        return 0 if isinstance(value, (int, float)) else None


def taken_names(manager: EssensplanerManager) -> set[str]:
    """The folded names of the book and of the trials."""
    known = (*manager.recipes.values(), *manager.trial_recipes.values())
    return {fold(r["name"]) for r in known}


def check_draft(
    manager: EssensplanerManager,
    raw: Any,
    taken: set[str],
    meals: list[str] | None = None,
    servings: int | None = None,
    max_minutes: int = 0,
    base: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """A recipe of the AI as a draft on trial, or (None, why not – in German). taken: folded
    names it must not have; meals: it fits one of them; base: the recipe it is a variant of
    (takes over its kind). An answer that cannot be read never costs more than itself."""
    try:
        return _check_draft(manager, raw, taken, meals, servings, max_minutes, base)
    except Exception as err:
        # only the type: the text of the error may repeat the answer
        _LOGGER.warning("A recipe of the AI could not be read (%s)", type(err).__name__)
        return None, "unlesbar"


def _check_draft(
    manager: EssensplanerManager,
    raw: Any,
    taken: set[str],
    meals: list[str] | None,
    servings: int | None,
    max_minutes: int,
    base: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, str]:
    from .profile import DIET_ALL, DIET_FLEXI, profile_conflicts, text_conflicts

    if not isinstance(raw, dict):
        return None, "kein Rezept"
    name = _clean(raw.get("name"), NAME_MAX)
    if not fold(name):
        return None, "ohne Namen"
    if fold(name) in taken:
        return None, "gibt es schon"
    try:
        ingredients = _ingredients(raw.get("ingredients"))
    except ValueError:
        return None, "unmögliche Menge"
    if sum(1 for i in ingredients if i.get("amount")) < MIN_INGREDIENTS:
        return None, "zu wenige Zutaten mit Menge"
    if len(ingredients) > MAX_INGREDIENTS:
        return None, "zu viele Zutaten"
    steps = _steps(raw.get("steps"))
    if not MIN_STEPS <= len(steps) <= MAX_STEPS:
        return None, "keine brauchbaren Schritte"
    portions = _portions(raw.get("servings"))
    if portions is None:
        portions = servings or manager.default_servings
    if not 1 <= portions <= 50:
        return None, "unklare Portionen"
    data: dict[str, Any] = {
        "name": name,
        "servings": portions,
        "ingredients": ingredients,
        "steps": steps,
        "tags": _tags(raw.get("tags")),
        "prep_time": _minutes(raw.get("prep_time")),
        "cook_time": _minutes(raw.get("cook_time")),
        "notes": _clean(raw.get("description"), DESCRIPTION_MAX),
    }
    if base is not None:
        data |= {"kind": base.get("kind"), "kind_source": base.get("kind_source")}
    recipe: dict[str, Any] = manager._build_recipe(data)
    set_diet_tag(manager, recipe)
    fits_slot = any(manager._fits_meal(recipe, meal) for meal in meals or [None])
    if not fits_slot and base is None:
        return None, "passt nicht zur Mahlzeit"
    if max_minutes and (recipe.get("total_time") or 0) > max_minutes:
        return None, "dauert zu lange"
    if problem := amounts_problem(recipe, small=base is not None):
        return None, problem
    allergies = manager.profile.allergies
    if allergies & (named_allergens(raw.get("allergens")) | _likely_allergens(recipe)):
        return None, "enthält ein Allergen von euch"
    if conflicts := profile_conflicts(recipe, manager.profile):
        return None, f"passt nicht zu eurem Profil: {conflicts[0]}"
    if text_conflicts(recipe, manager.profile):
        return None, "nennt etwas, das jemand von euch nicht isst"
    if manager.profile.diet not in (DIET_ALL, DIET_FLEXI) and unknown_diet(manager, ingredients):
        return None, "unklar, ob es zu eurer Ernährung passt"
    recipe["trial"] = trial_info(
        ORIGIN_AI,
        manager.today(),
        base,
        _clean(raw.get("reason"), 140),
        allergen_check(manager, recipe, unknown_allergens(raw.get("allergens"))),
    )
    return recipe, ""


def answer_recipes(answer: Any) -> list[Any]:
    """The recipes of an answer: {"recipes": […]}, a bare list or one recipe."""
    if isinstance(answer, dict):
        for key in ("recipes", "rezepte"):
            if isinstance(answer.get(key), list):
                return list(answer[key])
        for key in ("recipe", "rezept"):
            if isinstance(answer.get(key), dict):
                return [answer[key]]
        return [answer] if answer.get("ingredients") else []
    return answer if isinstance(answer, list) else []


# ----------------------------------------------------------------------
# Asking
# ----------------------------------------------------------------------


async def async_invent(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    start: date,
    days: int,
    meals: list[str],
    count: int = 2,
    motto: str | None = None,
    servings: int | None = None,
    avoid: list[str] | None = None,
    meat: str | None = None,
) -> list[dict[str, Any]]:
    """Up to count (at most MAX_RECIPES) new dishes as drafts of recipes on trial – with an
    id and their "trial" field, not stored (manager.add_trial(draft) does). Empty when none
    of the answers passes the checks. Raises the ai_* errors when the first request fails;
    later ones only end the search."""
    from .ai import async_ai_json

    meals = list(meals) or [manager.default_meal]
    days = max(1, days)
    count = max(1, min(MAX_RECIPES, count))
    limit = _time_limit(manager, start, days, meals)
    taken = taken_names(manager) | {fold(n) for n in avoid or []}
    drafts: list[dict[str, Any]] = []
    size = MAX_PER_REQUEST
    open_count = count
    answered = False
    for _ in range(MAX_REQUESTS):
        size = min(size, open_count)
        if size < 1:
            break
        found = [d["name"] for d in drafts]
        try:
            answer = await async_ai_json(
                hass,
                manager,
                AI_FEATURE_INVENT,
                AI_TASK_NAME,
                instructions(),
                invent_payload(
                    manager,
                    start,
                    days,
                    meals,
                    size,
                    motto,
                    servings,
                    [*(avoid or []), *found],
                    meat,
                ),
                timeout=AI_TIMEOUT,
                limit=AI_PAYLOAD_MAX,
                fresh=True,
            )
        except ServiceValidationError as err:
            if err.translation_key == TOO_LONG and size > 1:
                size //= 2
                continue
            if answered:
                break
            raise
        except HomeAssistantError:
            if answered:
                break
            raise
        answered = True
        open_count -= size
        if manager.unloaded:
            break
        for raw in answer_recipes(answer)[:size]:
            draft, problem = check_draft(manager, raw, taken, meals, servings, limit)
            if draft is None:
                # never the content: it may repeat what the user typed
                _LOGGER.debug("An invented recipe was dropped: %s", problem.partition(":")[0])
                continue
            taken.add(fold(draft["name"]))
            drafts.append(draft)
    return drafts[:count]
