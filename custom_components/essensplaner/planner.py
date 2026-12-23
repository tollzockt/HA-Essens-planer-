"""The week planner (1.9.0): it rates whole weeks instead of filling day after day.

Three steps, so that Home Assistant never waits for the search:

1. build_problem() – on the event loop: a snapshot of everything the search needs as plain
   numbers (needs per dish, packs and prices, what is in stock and how long it is good,
   the planned meals around, what everybody likes),
2. solve() – anywhere (an executor thread): swaps dishes until the week is as good as it
   gets; it never touches the manager,
3. the caller stores the result (manager.apply_plan()) or shows it first (proposals.py).

What a week is worth, in points of about one euro:

* nothing is thrown away: food that has to go is cooked while it is good (always first),
* what the shopping costs: whole packs after what is in stock, a share of what stays on the
  shelf counts as still there, more than the budget counts extra,
* meat as often as the household wants it (1.10.0): a share of the main meals of a week, worth
  more than the price and less than food that has to go,
* variety over the whole week: side, protein, cuisine and way of cooking,
* taste: favourites, stars, not cooked lately, the season, liked cuisines.

Fixed: the kind of the meal, allergies, diet, devices (the candidates), days without cooking
and planned slots. Everything else is a penalty, so that no slot stays empty: one ready
meal, two soups and one sweet main course a week, the time limit, the meat limit of
flexitarians, no dish twice within six days."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from functools import lru_cache
import math
import random
import time as clock
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ServiceValidationError

from . import leftovers
from .const import (
    ALL_MEALS,
    DOMAIN,
    MEAT_ANY,
    MEAT_CHOICES,
    MEAT_MOSTLY,
    MEAT_OFTEN,
    MEAT_SOMETIMES,
    STRATEGY_BALANCED,
    STRATEGY_CHEAP,
    STRATEGY_SEASONAL,
)
from .ingredients import aggregate, fold, guess_category
from .profile import DIET_FLEXI, FLEXI_MEAT_PER_WEEK, eats_meat, has_meat

if TYPE_CHECKING:
    from .manager import EssensplanerManager

# ----------------------------------------------------------------------
# Options of a plan
# ----------------------------------------------------------------------

DISCOVER_FAMILIAR = "familiar"
DISCOVER_BALANCED = "balanced"
DISCOVER_CURIOUS = "curious"
DISCOVER = (DISCOVER_FAMILIAR, DISCOVER_BALANCED, DISCOVER_CURIOUS)
# "new for you" says something only when there is something familiar
KNOWN_DISHES = 10

MOTTO_LEFTOVERS = "reste"
MOTTO_VEGGIE = "vegetarisch"
MOTTOS: dict[str, tuple[str, str]] = {
    "asia": ("🥢", "Asia"),
    "mittelmeer": ("🫒", "Mittelmeer"),
    "ofen": ("🔥", "Ofen"),
    "schnell": ("⏱️", "Schnell"),
    MOTTO_VEGGIE: ("🥦", "Vegetarisch"),
    MOTTO_LEFTOVERS: ("♻️", "Reste-Woche"),
}
MAX_DOUBLES = 3

# meals that are cooked for the family (soup limits, cooking twice)
MAIN_MEALS = frozenset({"mittagessen", "abendessen"})

READY_PER_WEEK = 1
SOUPS_PER_WEEK = 2
SWEET_PER_WEEK = 1
REPEAT_DAYS = 6
# "🥩 Fleisch auf dem Plan": the share of the main meals with meat
MEAT_SHARE = {MEAT_ANY: 0.0, MEAT_SOMETIMES: 1 / 3, MEAT_OFTEN: 2 / 3, MEAT_MOSTLY: 0.9}
# leftovers are eaten one or two days after cooking
DOUBLE_DAYS = 2
# how far from today a plan can start (days)
START_MAX = 366

# ----------------------------------------------------------------------
# Points
# ----------------------------------------------------------------------

EMPTY = 60.0
NEARBY = 45.0
SLOW = 30.0
TOO_MANY = {"ready": 14.0, "soup": 8.0, "sweet": 12.0, "meat": 30.0}
# a non-cooking day eats what does not really keep
STALE = 5.0
# the share of the money that stays on the shelf (a rest of rice) that counts as still there
KEEP_STABLE = 0.65
KEEP_MEDIUM = 0.35
# the money of a fresh rest nobody uses counts a second time: it is thrown away
WASTE = 0.5
# "Fleisch auf dem Plan": "fast immer" is the stronger wish, and with a weekly budget it needs
# more weight, or a small one would quietly mean a week without meat. Food that has to go still
# comes first (its weight grows along), and fish has its place on the few days without meat
MEAT_WISH = {MEAT_MOSTLY: 1.4}
MEAT_BUDGET = 1.4
MEAT_RESCUE = 1.3
MEAT_RESCUE_MORE = 0.4
MEAT_FISH = {MEAT_OFTEN: 3.5, MEAT_MOSTLY: 3.5}
RESCUED = 0.5  # used by at least this share: "wird gerettet"

# same side / protein / … at a distance of days
_CLASH = {"side": 1.0, "protein": 1.1, "cuisine": 0.6, "method": 0.7, "dish": 2.2}
_DISTANCE = (1.5, 1.5, 0.9, 0.5, 0.35, 0.3, 0.3)
_FAR = 0.12


@dataclass(frozen=True)
class Weights:
    """What counts how much (a strategy moves price, variety and taste, never the food
    that has to go)."""

    price: float = 0.6  # while the budget lasts; over: every euro above it
    over: float = 2.0
    variety: float = 1.6
    taste: float = 2.0
    season: float = 1.6
    offers: float = 1.5
    meat: float = 7.0  # every meal with meat that is missing in a week
    # chance: two weeks with the same food at home look different
    noise: float = 1.7


_WEIGHTS = {
    STRATEGY_BALANCED: Weights(),
    STRATEGY_CHEAP: Weights(
        price=1.8, over=3.0, variety=0.9, taste=1.3, season=0.8, meat=10.0, noise=1.0
    ),
    "offers": Weights(offers=6.0, variety=1.0, season=0.8),
    "variety": Weights(price=0.45, over=1.2, variety=3.0, taste=1.8, noise=2.2),
    STRATEGY_SEASONAL: Weights(season=4.5, offers=1.5),
}


# only the bill: how cheap could these days be?
CHEAPEST = Weights(price=6.0, over=6.0, variety=0.3, taste=0.2, season=0.0, offers=0.0, noise=0.0)


def weights_of(strategy: str | None) -> Weights:
    """The weights of a planning strategy."""
    return _WEIGHTS.get(strategy or STRATEGY_BALANCED, _WEIGHTS[STRATEGY_BALANCED])


def meat_wish(manager: EssensplanerManager, wish: str | None, motto: str | None = None) -> str:
    """How often meat is wanted for a plan (one of MEAT_CHOICES): the choice for it or the
    household's; the motto "vegetarisch" and the diets without meat want none."""
    if motto == MOTTO_VEGGIE or not eats_meat(manager.profile):
        return MEAT_ANY
    return wish if wish in MEAT_CHOICES else manager.meat_wish


def meat_share(
    manager: EssensplanerManager,
    meals: Iterable[str],
    wish: str | None = None,
    motto: str | None = None,
) -> float:
    """The share of these meals that shall have meat (0.0: no wish, no main meal). For
    flexitarians what their limit is of a whole week: seven days from Wednesday on get two
    dishes, not two before the Sunday and two after it."""
    main = MAIN_MEALS & set(meals)
    share = MEAT_SHARE[meat_wish(manager, wish, motto)] if main else 0.0
    if share and manager.profile.diet == DIET_FLEXI:
        return min(share, FLEXI_MEAT_PER_WEEK / (7 * len(main)))
    return share


def meat_text(
    manager: EssensplanerManager,
    meals: Iterable[str],
    wish: str | None = None,
    motto: str | None = None,
) -> str:
    """The wish in German words for the AI ("" without one and without a main meal)."""
    wish = meat_wish(manager, wish, motto) if MAIN_MEALS & set(meals) else MEAT_ANY
    if wish != MEAT_ANY and manager.profile.diet == DIET_FLEXI:
        return f"{FLEXI_MEAT_PER_WEEK} Gerichte mit Fleisch pro Woche, nicht mehr"
    return {
        MEAT_SOMETIMES: "ab und zu: etwa jede dritte Hauptmahlzeit mit Fleisch",
        MEAT_OFTEN: "oft: etwa zwei von drei Hauptmahlzeiten mit Fleisch",
        MEAT_MOSTLY: "fast immer: etwa neun von zehn Hauptmahlzeiten mit Fleisch",
    }.get(wish, "")


def meat_goals(share: float, meals: Iterable[int], limit: int | None = None) -> list[int]:
    """How many main meals with meat the weeks get (meals: the main meals of each week, one
    week after the other). What rounding takes from one week goes to the next: five and two
    days are 3 + 2 of 7, not 3 + 1. limit: at most so many a week (flexitarians)."""
    goals: list[int] = []
    count = before = 0
    for number in meals:
        count += number
        upto = math.floor(share * count + 0.5)
        goals.append(upto - before if limit is None else min(upto - before, limit))
        before = upto
    return goals


def check_start(manager: EssensplanerManager, start: date) -> None:
    """Raises date_too_far for a first day nobody plans for (31.12.9999)."""
    if abs((start - manager.today()).days) > START_MAX:
        raise ServiceValidationError(
            f"date too far: {start}",
            translation_domain=DOMAIN,
            translation_key="date_too_far",
            translation_placeholders={
                "date": f"{start.day:02d}.{start.month:02d}.{start.year:04d}"
            },
        )


# ----------------------------------------------------------------------
# What a dish is
# ----------------------------------------------------------------------


def family_id(recipe: dict[str, Any]) -> str:
    """Which dish it is for "not again so soon": a variant (on trial or kept) counts as the
    dish it was made of."""
    base = (recipe.get("trial") or {}).get("base_id") or recipe.get("variant_of")
    return str(base or recipe["id"])


_SIDES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "kartoffel",
        ("kartoffel", "pommes", "gnocchi", "schupfnudel", "kroketten", "puffer", "kloesse"),
    ),
    (
        "nudel",
        (
            "nudel",
            "spaghetti",
            "pasta",
            "penne",
            "tortellini",
            "tagliatelle",
            "spaetzle",
            "lasagne",
            "maultasche",
            "ravioli",
            "cannelloni",
            "makkaroni",
            "linguine",
            "fusilli",
        ),
    ),
    ("reis", ("reis", "risotto", "basmati", "jasminreis")),
    ("getreide", ("couscous", "bulgur", "quinoa", "polenta", "hirse", "graupen")),
    (
        "brot",
        (
            "brot",
            "baguette",
            "toast",
            "broetchen",
            "wrap",
            "tortilla",
            "taco",
            "pizzateig",
            "flammkuchenteig",
            "blaetterteig",
            "ciabatta",
            "semmel",
        ),
    ),
)
_PROTEINS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("hack", ("hack", "hackfleisch", "mett", "=gehacktes")),
    ("gefluegel", ("haehnchen", "huhn", "huehner", "pute", "gans", "gaense", "ente", "chicken")),
    (
        "fisch",
        (
            "fisch",
            "lachs",
            "lachsfilet",
            "schlemmerfilet",
            "garnele",
            "matjes",
            "hering",
            "kabeljau",
            "forelle",
        ),
    ),
    ("rind", ("rind", "gulasch", "=rouladen", "tafelspitz", "steak")),
    ("lamm", ("lamm",)),
    (
        "wurst",
        (
            "wurst",
            "wuerst",
            "wuerste",
            "wuerstchen",
            "leberkaese",
            "wiener",
            "salami",
            "cabanossi",
            "chorizo",
        ),
    ),
    (
        "schwein",
        (
            "schwein",
            "schnitzel",
            "speck",
            "bacon",
            "pancetta",
            "schinken",
            "kassler",
            "kotelett",
            "nacken",
        ),
    ),
)
_VEGGIE_PROTEINS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tofu", ("tofu", "tempeh", "seitan")),
    ("huelsenfrucht", ("linse", "bohne", "kichererbse", "hummus")),
    ("kaese", ("feta", "halloumi", "mozzarella", "kaese", "ricotta", "gouda", "mascarpone")),
    ("ei", ("=ei", "=eier")),
)
_SOUP = ("suppe", "eintopf")
_KEEPS = (
    "suppe",
    "eintopf",
    "auflauf",
    "curry",
    "gulasch",
    "chili",
    "bolognese",
    "lasagne",
    "ragout",
    "schmor",
    "rouladen",
    "frikassee",
    "ratatouille",
    "moussaka",
    "dal",
    "tikka",
    "sauerkraut",
    "gratin",
    "cannelloni",
    "hackbraten",
    "klopse",
    "geschnetzeltes",
    "paella",
)
_NO_KEEP = ("salat", "fisch", "lachs", "garnele", "matjes", "toast", "burger", "wrap", "schnitzel")
_SWEET = (
    "pfannkuchen",
    "pancake",
    "kaiserschmarrn",
    "milchreis",
    "griessbrei",
    "waffel",
    "crepe",
    "apfelmus",
    "germknoedel",
    "dampfnudel",
    "arme ritter",
    "quarkkeulchen",
    "suess",
)


@dataclass(frozen=True)
class Features:
    """What makes two dishes alike, and what a dish counts as."""

    side: str = ""
    protein: str = ""
    cuisine: str = ""
    method: str = ""
    words: frozenset[str] = frozenset()
    soup: bool = False
    sweet: bool = False
    keeps: bool = False

    def clash(self, other: Features) -> float:
        """How alike two dishes are (0: nothing in common)."""
        found = 0.0
        for dimension in ("side", "protein", "cuisine", "method"):
            mine = getattr(self, dimension)
            if mine and mine == getattr(other, dimension):
                found += _CLASH[dimension]
        if self.words & other.words:
            found += _CLASH["dish"]
        return found


def _first(table: tuple[tuple[str, tuple[str, ...]], ...], names: list[str]) -> str:
    """The first ingredient of a table (whole words with "=", else the start or the end of
    a word: "Reis" is no "Preiselbeeren")."""
    for name in names:
        words = name.replace("-", " ").split()
        for label, stems in table:
            for stem in stems:
                if stem.startswith("="):
                    if stem[1:] in words:
                        return label
                elif any(w.startswith(stem) or w.endswith((stem, stem + "n")) for w in words):
                    return label
    return ""


# words of a dish that say nothing about what it is
_PLAIN_WORDS = frozenset(
    [
        "mit",
        "und",
        "aus",
        "der",
        "die",
        "das",
        "dem",
        "den",
        "vom",
        "von",
        "zum",
        "zur",
        "nach",
        "auf",
        "in",
        "im",
        "art",
        "ofen",
        "pfanne",
        "gebratener",
        "gebratene",
        "gefuellte",
        "klassischer",
        "bunter",
        "frische",
        "tk",
        "dose",
        "packung",
        "sauce",
        "sosse",
        "gemuese",
        "reis",
        "kartoffeln",
        "nudeln",
        "haehnchen",
        "spaghetti",
        "salat",
        "suppe",
        "kaese",
    ]
)


def features_of(recipe: dict[str, Any]) -> Features:
    """The features of a recipe (its name, tags and ingredients)."""
    names = tuple(
        fold(str(i.get("name") or "")) for i in recipe.get("ingredients") or [] if i.get("name")
    )
    tags = tuple(sorted(fold(str(t)) for t in recipe.get("tags") or []))
    from .profile import recipe_info

    cuisines = sorted(recipe_info(recipe).cuisines - {"deutsch"})
    return _features(fold(recipe.get("name") or ""), tags, names, cuisines[0] if cuisines else "")


@lru_cache(maxsize=4096)
def _features(
    name: str, tags: tuple[str, ...], ingredients: tuple[str, ...], cuisine: str
) -> Features:
    listed = list(ingredients)
    tagset = set(tags)
    # the dish itself first ("Kartoffelsuppe"), then what is in it
    side = _first(_SIDES, [name]) or _first(_SIDES, listed)
    if not side and tagset & {"pizza", "backen"}:
        side = "brot"
    # (a broth makes no beef dish)
    solid = [line for line in listed if not line.endswith(("bruehe", "bouillon", "fond"))]
    protein = _first(_PROTEINS, [name]) or _first(_PROTEINS, solid)
    if not protein:
        protein = _first(_VEGGIE_PROTEINS, [name]) or _first(_VEGGIE_PROTEINS, listed)
    soup = any(word in name for word in _SOUP) or bool(tagset & set(_SOUP))
    method = ""
    for label, found in (
        ("suppe", soup),
        ("salat", "salat" in tagset),
        ("curry", "curry" in tagset or "curry" in name.replace("currywurst", "")),
        ("grill", "grillen" in tagset),
        ("ofen", bool(tagset & {"ofen", "auflauf"}) or "auflauf" in name),
        ("pfanne", "pfanne" in tagset or "pfanne" in name),
    ):
        if found:
            method = label
            break
    return Features(
        side=side,
        protein=protein,
        cuisine=cuisine,
        method=method,
        words=frozenset(
            w for w in name.replace("-", " ").split() if len(w) > 3 and w not in _PLAIN_WORDS
        ),
        soup=soup,
        sweet="suess" in tagset or any(word in name for word in _SWEET),
        keeps=(soup or any(word in name for word in _KEEPS) or "eintopf" in tagset)
        and not any(word in name for word in _NO_KEEP),
    )


def keeps(recipe: dict[str, Any]) -> bool:
    """Is a dish still good warmed up a day or two later (stew, bake, curry)?"""
    from .kinds import KIND_MEAL, recipe_kind
    from .profile import is_ready_meal

    return (
        features_of(recipe).keeps and not is_ready_meal(recipe) and recipe_kind(recipe) == KIND_MEAL
    )


def matches_motto(recipe: dict[str, Any], motto: str | None) -> bool:
    """Does a recipe fit the motto of the week?"""
    from .profile import RECIPE_VEGAN, RECIPE_VEGGIE, recipe_info

    if not motto or motto not in MOTTOS or motto == MOTTO_LEFTOVERS:
        return False
    info = recipe_info(recipe)
    tags = {fold(str(t)) for t in recipe.get("tags") or []}
    if motto == "asia":
        return bool(info.cuisines & {"asiatisch", "indisch"})
    if motto == "mittelmeer":
        return bool(info.cuisines & {"italienisch", "griechisch", "spanisch", "orientalisch"})
    if motto == "ofen":
        return bool(tags & {"ofen", "auflauf", "pizza"})
    if motto == "schnell":
        return info.minutes is not None and info.minutes <= 25
    return info.diet in (RECIPE_VEGGIE, RECIPE_VEGAN)


# ----------------------------------------------------------------------
# The snapshot
# ----------------------------------------------------------------------


@dataclass(slots=True)
class Thing:
    """Something that is bought in packs."""

    key: str
    name: str
    fresh: bool
    pack: float
    price: float | None
    keep: float  # the share of the money of a rest that counts as still there
    # 1.11: a thing nobody knows a price of: what it may cost – only for the search, a dish
    # is not cheap because a price is missing
    rough: float = 0.0


@dataclass(slots=True)
class Lot:
    """Something in stock (or the rest of an opened pack)."""

    name: str
    amount: float
    until: int | None  # the last day it counts, from the first day of the plan
    weight: float  # points for using all of it in time (0: it keeps)
    item_id: str | None = None
    end: date | None = None  # the date people are told
    frozen: bool = False


@dataclass(slots=True)
class Need:
    """A need of a dish: how much of a thing, and what it takes from the lots."""

    thing: int
    amount: float
    lots: tuple[tuple[int, float], ...] = ()


@dataclass(slots=True)
class Dish:
    """A candidate."""

    id: str
    name: str
    needs: tuple[Need, ...]
    features: Features
    meals: frozenset[str]
    ready: bool = False
    meat: bool = False  # for the limit of flexitarians
    with_meat: bool = False  # for the wish: not only in the broth; portions, too
    is_meal: bool = True
    points: float = 0.0
    # cooked portions from the stock (the id of their row): no cooking, no cost
    portion: str | None = None
    until: int | None = None  # … and the last day they are good
    gives: frozenset[str] = frozenset()
    wants: frozenset[str] = frozenset()
    family: str = ""  # family_id(): one dish of a family per plan
    guests: bool = False  # chosen by hand although it does not fit the profile
    # 1.11: what it needs without an amount ("Petersilie"): (thing, the lots that have some)
    loose: tuple[tuple[int, tuple[int, ...]], ...] = ()


@dataclass(slots=True)
class Slot:
    """A meal of a day that gets a dish."""

    day: int
    date: date
    meal: str
    week: int
    main: bool = True
    minutes: int = 0


@dataclass(slots=True)
class Planned:
    """A meal that is planned already: it needs its food and counts for the variety."""

    day: int
    rank: int
    family: str | None
    needs: tuple[Need, ...]
    features: Features | None
    week: int = 0
    ready: bool = False
    meat: bool = False
    in_range: bool = False


@dataclass
class Problem:
    """Everything solve() needs, in plain values."""

    start: date
    days: int
    servings: int
    slots: list[Slot]
    dishes: list[Dish]
    things: list[Thing]
    lots: list[Lot]
    planned: list[Planned]
    weights: Weights
    allowance: float | None = None
    # static points per slot and dish (taste, season, time limit …); None: not possible
    fit: list[list[float | None]] = field(default_factory=list)
    locked: dict[int, int] = field(default_factory=dict)
    # leftovers: slot -> the slot that cooks for it (days without cooking, chosen pairs)
    links: dict[int, int] = field(default_factory=dict)
    # slots of days without cooking: warmed up or free, never cooked
    resting: set[int] = field(default_factory=set)
    # slots that ran out of dishes that were not shown there: the ones that still stay away
    forgot: dict[int, list[str]] = field(default_factory=dict)
    # leftovers of a meal that is planned already: they need no dish
    doubles: int = 0
    meat_limit: int | None = None
    # week -> how many of its slots shall get a dish with meat (_want_meat())
    meat_goals: dict[int, int] = field(default_factory=dict)
    meat_points: float = 0.0
    rank: dict[str, int] = field(default_factory=dict)
    rescue: float = 1.0
    kitchen: float = 2.0


@dataclass
class Solution:
    """A week: the dish of each slot (index into dishes, -1 none) and the leftovers."""

    dishes: list[int]
    links: dict[int, int]
    score: float = 0.0


# ----------------------------------------------------------------------
# Rating a week
# ----------------------------------------------------------------------


class _Rater:
    """Rates a week (built once per search)."""

    def __init__(self, problem: Problem) -> None:
        self.p = problem
        rank = problem.rank
        steps: list[tuple[int, int, int, int]] = []
        for index, meal in enumerate(problem.planned):
            if meal.needs:
                steps.append((meal.day, meal.rank, 0, index))
        for index, slot in enumerate(problem.slots):
            steps.append((slot.day, rank.get(slot.meal, 9), 1, index))
        self.steps = [(kind, index, day) for day, _rank, kind, index in sorted(steps)]
        self.amounts = [lot.amount for lot in problem.lots]
        self.until = [10**6 if lot.until is None else lot.until for lot in problem.lots]
        # the last day it is used in time: the days of grace after its date count half
        self.ends = [
            10**6 if lot.end is None else (lot.end - problem.start).days for lot in problem.lots
        ]
        self.late: list[float] = [0.0] * len(problem.lots)
        self.wanted = [
            (index, lot.weight, lot.amount)
            for index, lot in enumerate(problem.lots)
            if lot.weight > 0 and lot.amount > 0
        ]
        self.clashes: dict[tuple[int, int], float] = {}
        weeks = max(1, math.ceil(problem.days / 7))
        self.limits = {
            "ready": READY_PER_WEEK * weeks,
            "soup": SOUPS_PER_WEEK * weeks,
            "sweet": SWEET_PER_WEEK * weeks,
        }
        self.base = {"ready": 0, "soup": 0, "sweet": 0}
        self.base_meat: dict[int, int] = {}
        for meal in problem.planned:
            if meal.meat:
                self.base_meat[meal.week] = self.base_meat.get(meal.week, 0) + 1
            if meal.in_range:
                self.base["ready"] += meal.ready
                if meal.features is not None:
                    self.base["soup"] += meal.features.soup
                    self.base["sweet"] += meal.features.sweet
        self.meat_goals = [(week, goal) for week, goal in problem.meat_goals.items() if goal > 0]
        # of five dishes with meat at most three with mince
        self.same_meat = 1 + math.ceil(sum(goal for _week, goal in self.meat_goals) / 3)
        # the variety against what is planned already: once per slot and dish
        near = [m for m in problem.planned if m.features is not None]
        self.around: list[dict[int, float]] = [{} for _ in problem.slots]
        self.near = near

    def _against_planned(self, slot: int, dish: int) -> float:
        cached = self.around[slot].get(dish)
        if cached is not None:
            return cached
        day = self.p.slots[slot].day
        features = self.p.dishes[dish].features
        total = 0.0
        for meal in self.near:
            distance = abs(meal.day - day)
            if distance > 8 or meal.features is None:
                continue
            clash = features.clash(meal.features)
            if clash:
                total += clash * (_DISTANCE[distance] if distance < len(_DISTANCE) else _FAR)
        self.around[slot][dish] = total
        return total

    def _clash(self, a: int, b: int) -> float:
        key = (a, b) if a < b else (b, a)
        found = self.clashes.get(key)
        if found is None:
            dishes = self.p.dishes
            found = self.clashes[key] = dishes[a].features.clash(dishes[b].features)
        return found

    def shopping(
        self,
        chosen: list[int],
        links: dict[int, int],
        trace: dict[int, dict[str, Any]] | None = None,
    ) -> tuple[dict[int, float], list[float]]:
        """What the week still needs per thing, and what is left of every lot. trace: per
        slot what it took of the lots and what it has to buy (loose: without an amount, no
        part of the bill). The meals planned before and
        after these days only take from the stock: their shopping is another list."""
        p = self.p
        left = self.amounts[:]
        late = self.late = [0.0] * len(left)
        ends = self.ends
        missing: dict[int, float] = {}
        cooks: dict[int, int] = {}
        for source in links.values():
            cooks[source] = cooks.get(source, 1) + 1
        until = self.until
        for kind, index, day in self.steps:
            buys = True
            if kind:
                dish = chosen[index]
                if dish < 0 or index in links:
                    continue
                needs = p.dishes[dish].needs
                factor = cooks.get(index, 1)
                if trace is not None:
                    trace[index]["loose"].extend(
                        thing
                        for thing, lots in p.dishes[dish].loose
                        if not any(left[lot] > 1e-6 and day <= until[lot] for lot in lots)
                    )
            else:
                needs = p.planned[index].needs
                factor = 1
                buys = p.planned[index].in_range
            for need in needs:
                share = 1.0
                for lot, amount in need.lots:
                    have = left[lot]
                    if have <= 1e-6 or day > until[lot]:
                        continue
                    want = amount * factor * share
                    take = have if have < want else want
                    left[lot] = have - take
                    if day > ends[lot]:
                        late[lot] += 0.5 * take
                    if trace is not None and kind:
                        trace[index]["lots"].append((lot, take))
                    share *= 1.0 - take / want
                    if share < 0.03:
                        share = 0.0
                        break
                if share and buys:
                    amount = need.amount * factor * share
                    missing[need.thing] = missing.get(need.thing, 0.0) + amount
                    if trace is not None and kind:
                        trace[index]["buy"].append((need.thing, amount))
        return missing, left

    def bill(self, missing: dict[int, float], rough: bool = False) -> tuple[float, float, float]:
        """(price of the whole packs, how much of it stays on the shelf, the money of
        fresh rests nobody uses). rough (the search): with the estimates of things nobody
        knows a price of – the shopping list has none for them."""
        till = kept = waste = 0.0
        things = self.p.things
        for index, amount in missing.items():
            thing = things[index]
            if thing.price is None:
                if rough:
                    till += math.ceil(amount / thing.pack - 1e-6) * thing.rough
                continue
            packs = math.ceil(amount / thing.pack - 1e-6)
            if packs < 1:
                packs = 1
            till += packs * thing.price
            rest = (packs - amount / thing.pack) * thing.price
            if rest > 0:
                if thing.fresh:
                    waste += rest
                else:
                    kept += rest * thing.keep
        return till, kept, waste

    def rescued(self, left: list[float]) -> float:
        """Points for the food that has to go."""
        total = 0.0
        late = self.late
        for index, weight, amount in self.wanted:
            open_share = (left[index] + late[index]) / amount
            # using half of it counts more than half: rather a bit of everything
            total += weight * (1.0 - open_share * math.sqrt(open_share))
        return total

    def rate(self, chosen: list[int], links: dict[int, int]) -> float:
        """The points of a week."""
        p = self.p
        weights = p.weights
        slots, dishes = p.slots, p.dishes
        missing, left = self.shopping(chosen, links)
        till, kept, waste = self.bill(missing, rough=True)
        score = -weights.price * (till - kept + WASTE * waste)
        if p.allowance is not None and till > p.allowance:
            score -= weights.over * (till - p.allowance)
        score += p.rescue * self.rescued(left)
        counts = dict(self.base)
        meat = dict(self.base_meat) if p.meat_limit is not None else None
        cooked: list[tuple[int, int, int]] = []
        variety = 0.0
        doubled = set(links.values())
        for index, dish in enumerate(chosen):
            if index in links:
                if chosen[links[index]] < 0:
                    score -= EMPTY  # leftovers of nothing
                continue
            if dish < 0:
                score -= EMPTY
                continue
            points = p.fit[index][dish]
            if points is None:
                points = 0.0  # chosen by hand
            score += points
            found = dishes[dish]
            slot = slots[index]
            if found.portion is not None:
                continue
            if index in doubled and not found.features.keeps:
                score -= STALE
            if slot.main:
                counts["ready"] += found.ready
                counts["soup"] += found.features.soup
                counts["sweet"] += found.features.sweet
            if meat is not None and found.meat:
                meat[slot.week] = meat.get(slot.week, 0) + 1
            variety += self._against_planned(index, dish)
            for other, day, main in cooked:
                distance = slot.day - day
                clash = self._clash(dish, other)
                if clash:
                    if distance < 0:
                        distance = -distance
                    near = _DISTANCE[distance] if distance < len(_DISTANCE) else _FAR
                    variety += clash * (near if slot.main and main else near * 0.4)
                if p.kitchen and (found.wants or found.gives):
                    first, second = (other, dish) if day <= slot.day else (dish, other)
                    if 1 <= abs(slot.day - day) <= 2 and (
                        dishes[first].gives & dishes[second].wants
                    ):
                        score += p.kitchen
            cooked.append((dish, slot.day, slot.main))
        score -= weights.variety * variety
        for name, limit in self.limits.items():
            if counts[name] > limit:
                score -= TOO_MANY[name] * (counts[name] - limit)
        if meat is not None and p.meat_limit is not None:
            for count in meat.values():
                if count > p.meat_limit:
                    score -= TOO_MANY["meat"] * (count - p.meat_limit)
        if self.meat_goals:
            score -= p.meat_points * self.meat_missing(chosen, links)
        return score

    def meat_missing(self, chosen: list[int], links: dict[int, int]) -> int:
        """How many meals with meat the weeks lack (leftovers of a dish with meat are one). A
        dish too many with the same kind of meat does not help."""
        found: dict[int, int] = {}
        kinds: dict[str, int] = {}
        for index, slot in enumerate(self.p.slots):
            number = chosen[links.get(index, index)]
            if number < 0 or not slot.main or not (dish := self.p.dishes[number]).with_meat:
                continue
            found[slot.week] = found.get(slot.week, 0) + 1
            if index not in links and (kind := dish.features.protein):
                kinds[kind] = kinds.get(kind, 0) + 1
        return sum(max(0, goal - found.get(week, 0)) for week, goal in self.meat_goals) + sum(
            max(0, count - self.same_meat) for count in kinds.values()
        )


# ----------------------------------------------------------------------
# The search
# ----------------------------------------------------------------------


def _warms_up(dish: Dish, resting: bool = False) -> bool:
    """Can a dish be cooked for two meals: no ready meal, no portions, nothing the household
    does not eat, and it keeps – only a day without cooking (resting) also eats what does
    not really keep."""
    fresh = dish.is_meal and not dish.ready and dish.portion is None and not dish.guests
    return fresh and (resting or dish.features.keeps)


def _cooks_for_two(problem: Problem, index: int, dish: int, links: dict[int, int]) -> bool:
    """Can this dish be cooked in this slot for the meals that eat its leftovers?"""
    resting = all(later in problem.resting for later, cook in links.items() if cook == index)
    return _warms_up(problem.dishes[dish], resting)


def _pairs(problem: Problem) -> list[tuple[int, int]]:
    """(cooking slot, slot of its leftovers) that can become "einmal kochen, zweimal
    essen": main meals, one or two days apart, neither locked nor linked – and the cooking
    slot has a dish for it."""
    linked = set(problem.links) | set(problem.links.values())
    good = [_warms_up(dish) for dish in problem.dishes]
    free = [
        index
        for index, slot in enumerate(problem.slots)
        if slot.main and index not in problem.locked and index not in linked
    ]
    found = []
    for cook in free:
        if not any(ok and fit is not None for ok, fit in zip(good, problem.fit[cook], strict=True)):
            continue
        for later in free:
            days = problem.slots[later].day - problem.slots[cook].day
            if 1 <= days <= DOUBLE_DAYS:
                found.append((cook, later))
    return found


def solve(
    problem: Problem,
    rng: random.Random | None = None,
    steps: int | None = None,
    limit: float = 4.0,
) -> Solution:
    """The best week found (_anneal()). Cooking twice never costs a day its dish: when a
    day stays empty with it, the week without it counts if that fills more days."""
    rng = rng or random.Random()
    found = _plug(problem, _anneal(problem, rng, steps, limit))
    if problem.doubles and (holes := _holes(problem, found)):
        plain = _plug(problem, _anneal(replace(problem, doubles=0), rng, steps, limit))
        if _holes(problem, plain) < holes:
            return plain
    return found


def _plug(problem: Problem, found: Solution) -> Solution:
    """With a small book the search can end with an empty day although a dish is left for it
    or for the day of another one: these days change their dishes until each has one."""
    if not _holes(problem, found):
        return found
    dishes = found.dishes[:]
    cooks = set(found.links.values())
    free = [i for i in range(len(dishes)) if i not in problem.locked and i not in found.links]

    def family(dish: int) -> str:
        return problem.dishes[dish].family or problem.dishes[dish].id

    used = {family(d) for i, d in enumerate(dishes) if d >= 0 and i not in free}
    owner = {family(dishes[i]): i for i in free if dishes[i] >= 0}

    def place(slot: int, tried: set[str]) -> bool:
        points = problem.fit[slot]
        for dish in sorted(
            (d for d, value in enumerate(points) if value is not None),
            key=lambda d: -(points[d] or 0.0),
        ):
            name = family(dish)
            if name in used or name in tried:
                continue
            if slot in cooks and not _cooks_for_two(problem, slot, dish, found.links):
                continue
            tried.add(name)
            if name not in owner or place(owner[name], tried):
                owner[name] = slot
                dishes[slot] = dish
                return True
        return False

    for slot in free:
        if dishes[slot] < 0 and problem.slots[slot].main:
            place(slot, set())
    return Solution(dishes, found.links, _Rater(problem).rate(dishes, found.links))


def _holes(problem: Problem, solution: Solution) -> int:
    """How many main meals stay empty although there are dishes for them."""
    return sum(
        1
        for index, dish in enumerate(solution.dishes)
        if dish < 0
        and problem.slots[index].main
        and index not in solution.links
        and any(points is not None for points in problem.fit[index])
    )


def _anneal(problem: Problem, rng: random.Random, steps: int | None, limit: float) -> Solution:
    """Simulated annealing: swap a dish, swap two days, move the leftovers. limit: seconds,
    for slow machines."""
    count = len(problem.slots)
    if not count:
        return Solution([], {})
    rater = _Rater(problem)
    possible = [[d for d, points in enumerate(row) if points is not None] for row in problem.fit]
    fixed = set(problem.locked)
    links = dict(problem.links)
    chosen = [problem.locked.get(index, -1) for index in range(count)]
    pairs = _pairs(problem)
    # variants of one dish: only one of them a plan
    families: dict[str, set[int]] = {}
    for number, dish in enumerate(problem.dishes):
        families.setdefault(dish.family or dish.id, set()).add(number)
    kin = {d: found - {d} for found in families.values() if len(found) > 1 for d in found}

    def with_kin(found: Iterable[int]) -> set[int]:
        used = {d for d in found if d >= 0}
        return used.union(*(kin[d] for d in used if d in kin))

    taken = with_kin(chosen)
    extra: list[tuple[int, int]] = []

    def can_link(cook: int, later: int) -> bool:
        busy = set(links) | set(links.values())
        return cook not in busy and later not in busy

    if problem.doubles and pairs:
        for cook, later in rng.sample(pairs, len(pairs)):
            if len(extra) >= problem.doubles:
                break
            if can_link(cook, later):
                links[later] = cook
                extra.append((cook, later))
    open_slots = [i for i in range(count) if i not in fixed]

    def good(index: int, dish: int, linked: dict[int, int]) -> bool:
        """Can this dish be cooked for two meals, when it has to be?"""
        return index not in linked.values() or _cooks_for_two(problem, index, dish, linked)

    # a start: the best of a few dishes per slot, first where it has to keep
    cooks = [index for index in open_slots if index in links.values()]
    for index in [*cooks, *open_slots]:
        if index in links or chosen[index] >= 0:
            continue
        options = [d for d in possible[index] if d not in taken and good(index, d, links)]
        if not options and index in links.values():
            # nothing left that can be cooked for two meals: each day for itself
            links = {later: cook for later, cook in links.items() if cook != index}
            extra = [pair for pair in extra if pair[0] != index]
            options = [d for d in possible[index] if d not in taken]
        if not options:
            continue
        sample = options if len(options) <= 14 else rng.sample(options, 14)
        best = max(sample, key=lambda d, i=index: problem.fit[i][d] or 0.0)
        chosen[index] = best
        taken |= with_kin([best])
    score = rater.rate(chosen, links)
    best_state = (score, chosen[:], dict(links))
    if not open_slots:
        return Solution(chosen, links, score)

    # which dishes use up the food that has to go
    users: dict[int, list[int]] = {}
    wanted = {index for index, _w, _a in rater.wanted}
    for number, dish in enumerate(problem.dishes):
        for need in dish.needs:
            for lot, _amount in need.lots:
                if lot in wanted:
                    users.setdefault(lot, []).append(number)
    rescue_lots = [lot for lot in users if users[lot]]
    allowed = [set(row) for row in possible]

    steps = steps if steps is not None else min(5000, 900 + 350 * len(open_slots))
    until = clock.monotonic() + limit
    hot, cold = 3.0, 0.08
    for step in range(steps):
        if step % 64 == 0 and clock.monotonic() > until:
            break
        heat = hot * (cold / hot) ** (step / steps)
        new = chosen[:]
        new_links = links
        new_extra = extra
        kind = rng.random()
        index = open_slots[rng.randrange(len(open_slots))]
        if kind < 0.14 and extra and len(pairs) > len(extra):
            # other leftovers: another pair of days
            old = extra[rng.randrange(len(extra))]
            cook, later = pairs[rng.randrange(len(pairs))]
            new_links = dict(links)
            del new_links[old[1]]
            busy = set(new_links) | set(new_links.values())
            if cook in busy or later in busy:
                continue
            new_links[later] = cook
            new_extra = [(cook, later) if pair == old else pair for pair in extra]
            new[later] = -1
            for needs_dish in {cook, old[0], old[1]} - {later}:
                if needs_dish in new_links:
                    continue
                current = new[needs_dish]
                if current >= 0 and good(needs_dish, current, new_links):
                    continue
                new[needs_dish] = -1
                used = with_kin(d for i, d in enumerate(new) if i not in new_links)
                options = [
                    d
                    for d in possible[needs_dish]
                    if d not in used and good(needs_dish, d, new_links)
                ]
                if options:
                    new[needs_dish] = options[rng.randrange(len(options))]
            if new[cook] < 0:
                continue  # nothing to cook for both days
        elif kind < 0.34 and len(open_slots) > 1:
            # two days swap their dishes
            other = open_slots[rng.randrange(len(open_slots))]
            if other == index or index in links or other in links:
                continue
            a, b = new[index], new[other]
            if (a >= 0 and (a not in allowed[other] or not good(other, a, links))) or (
                b >= 0 and (b not in allowed[index] or not good(index, b, links))
            ):
                continue
            new[index], new[other] = b, a
        else:
            if index in links:
                continue
            if rescue_lots and kind > 0.62:
                options = users[rescue_lots[rng.randrange(len(rescue_lots))]]
                dish = options[rng.randrange(len(options))]
                if dish not in allowed[index]:
                    continue
            elif possible[index]:
                dish = possible[index][rng.randrange(len(possible[index]))]
            else:
                continue
            if dish in new or not good(index, dish, links):
                continue
            if dish in kin and any(d in kin[dish] for i, d in enumerate(new) if i != index):
                continue
            new[index] = dish
        new_score = rater.rate(new, new_links)
        gain = new_score - score
        if gain >= 0 or rng.random() < math.exp(gain / heat):
            chosen, links, extra, score = new, new_links, new_extra, new_score
            if score > best_state[0]:
                best_state = (score, chosen[:], dict(links))
    score, chosen, links = best_state
    return Solution(chosen, links, score)


# ----------------------------------------------------------------------
# What a week means
# ----------------------------------------------------------------------


@dataclass
class Row:
    """What the report says about one slot."""

    slot: int
    dish: int
    source: int | None
    extra: float
    rescues: list[int]
    stock: list[int]
    shares: list[tuple[int, int]]  # (thing, other slot) that use the same pack
    # 1.11: the things that have to be bought for it (none: everything is at home)
    buys: list[int] = field(default_factory=list)


@dataclass
class Report:
    """The numbers of a week for people."""

    rows: list[Row]
    till: float
    kept: float
    saved: list[int]
    left: list[int]
    relaxed: dict[str, int]


def report(problem: Problem, solution: Solution) -> Report:
    """Who uses what, what each dish adds to the bill, and what is rescued."""
    rater = _Rater(problem)
    chosen, links = solution.dishes, solution.links
    trace: dict[int, dict[str, Any]] = {
        i: {"lots": [], "buy": [], "loose": []} for i in range(len(problem.slots))
    }
    missing, left = rater.shopping(chosen, links, trace)
    till, kept, _waste = rater.bill(missing)
    wanted = {index for index, _w, _a in rater.wanted}
    buyers: dict[int, list[int]] = {}
    for index, found in trace.items():
        for thing, _amount in found["buy"]:
            buyers.setdefault(thing, []).append(index)
    rows: list[Row] = []
    for index, dish in enumerate(chosen):
        source = links.get(index)
        if source is not None:
            # (the day it is cooked on buys the food)
            rows.append(Row(index, chosen[source], source, 0.0, [], [], [], _buys(trace[source])))
            continue
        if dish < 0:
            continue
        without = chosen[:]
        without[index] = -1
        fewer, _left = rater.shopping(without, links)
        extra = till - rater.bill(fewer)[0]
        took = trace[index]["lots"]
        shares: list[tuple[int, int]] = []
        for thing, _amount in trace[index]["buy"]:
            others = [o for o in buyers[thing] if o != index]
            if not others or not problem.things[thing].fresh:
                continue
            pack = problem.things[thing].pack
            apart = sum(
                max(1, math.ceil(a / pack - 1e-6))
                for o in buyers[thing]
                for t, a in trace[o]["buy"]
                if t == thing
            )
            if max(1, math.ceil(missing[thing] / pack - 1e-6)) < apart:
                shares.append((thing, others[0]))
        rows.append(
            Row(
                index,
                dish,
                None,
                round(max(0.0, extra), 2),
                _once(lot for lot, take in took if lot in wanted and _much(problem, lot, take)),
                _once(lot for lot, _take in took if lot not in wanted),
                shares,
                _buys(trace[index]),
            )
        )
    # what these dishes use in time; what nobody uses although they could
    helped = {lot for row in rows for lot in row.rescues}
    saved = [
        i for i, _w, amount in rater.wanted if i in helped and left[i] <= (1 - RESCUED) * amount
    ]
    not_saved = [
        i
        for i, _w, amount in rater.wanted
        if left[i] > (1 - RESCUED) * amount and _ends_soon(problem, i)
    ]
    return Report(
        rows,
        round(till, 2),
        round(kept, 2),
        saved,
        not_saved,
        _relaxed(problem, rater, solution),
    )


def _buys(found: dict[str, Any]) -> list[int]:
    """The things a dish has to buy, those without an amount last (trace of shopping())."""
    return _once([*(thing for thing, _amount in found["buy"]), *found["loose"]])


def _once(found: Iterable[int]) -> list[int]:
    return list(dict.fromkeys(found))


def _much(problem: Problem, lot: int, take: float) -> bool:
    return take >= 0.1 * problem.lots[lot].amount


def _ends_soon(problem: Problem, lot: int) -> bool:
    """It ends in these days – and is not over before they begin."""
    end = problem.lots[lot].end
    return end is not None and 0 <= (end - problem.start).days <= problem.days


def _relaxed(problem: Problem, rater: _Rater, solution: Solution) -> dict[str, int]:
    """Which soft rules did not hold (how often) – only what this week adds."""
    counts = dict(rater.base)
    meat: dict[int, int] = {}
    found: dict[str, int] = {}
    near = _near(problem.planned)
    for index, dish in enumerate(solution.dishes):
        if dish < 0 or index in solution.links or index in problem.locked:
            continue
        candidate = problem.dishes[dish]
        slot = problem.slots[index]
        if slot.main:
            counts["ready"] += candidate.ready
            counts["soup"] += candidate.features.soup
            counts["sweet"] += candidate.features.sweet
        if candidate.meat:
            meat[slot.week] = meat.get(slot.week, 0) + 1
        if any(abs(day - slot.day) <= REPEAT_DAYS for day in near.get(candidate.family, ())):
            found["repeat"] = found.get("repeat", 0) + 1
    for name, limit in rater.limits.items():
        if counts[name] > max(limit, rater.base[name]):
            found[name] = counts[name] - max(limit, rater.base[name])
    if problem.meat_limit is not None:
        over = sum(
            min(count, max(0, rater.base_meat.get(week, 0) + count - problem.meat_limit))
            for week, count in meat.items()
        )
        if over:
            found["meat"] = over
    return found


def _near(planned: list[Planned]) -> dict[str, list[int]]:
    """The days a dish (or a variant of it) is planned already."""
    days: dict[str, list[int]] = {}
    for meal in planned:
        if meal.family:
            days.setdefault(meal.family, []).append(meal.day)
    return days


# ----------------------------------------------------------------------
# Building the snapshot
# ----------------------------------------------------------------------


@dataclass
class Request:
    """What is to be planned."""

    start: date
    days: int
    meals: list[str]
    tag: str | None = None
    max_time: int | None = None
    servings: int | None = None
    strategy: str | None = None
    overwrite: bool = False
    motto: str | None = None
    discover: str = DISCOVER_BALANCED
    doubles: int = 0
    meat: str | None = None  # one of MEAT_CHOICES (None: the household's)
    # {(ISO date, meal): recipe id} that stay (chosen by hand, by the AI)
    locked: dict[tuple[str, str], str] = field(default_factory=dict)
    # {(ISO date, meal): (ISO date, meal)} leftovers chosen by hand
    links: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    # {(ISO date, meal): recipe ids that were shown there, the last one last}: another one,
    # as long as there is one (_stay_away())
    avoid: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    # slots left free by hand
    empty: set[tuple[str, str]] = field(default_factory=set)
    # recipes that are not in the book (drafts of the AI, variants)
    drafts: list[dict[str, Any]] = field(default_factory=list)
    # {recipe id: points} on top (dishes that should stay or come in)
    portions: bool = True  # cooked portions of the stock may be a meal
    bonus: dict[str, float] = field(default_factory=dict)


# cooked portions of the stock among the candidates (1.9.0): "stock:<id of the row>"
PORTION_ID = "stock:"
PORTION_FRIDGE = 10.0  # they are good for a few days
PORTION_FROZEN = 0.5  # … these can wait
PORTION_FROZEN_WEEK = 2  # at most this many a week, the oldest first


class _Builder:
    """Collects the numbers of the snapshot (on the event loop)."""

    def __init__(self, manager: EssensplanerManager, request: Request) -> None:
        from . import inventory
        from .economy import shopping_day_for

        self.m = manager
        self.r = request
        self.end = request.start + timedelta(days=max(1, request.days) - 1)
        self.buy = shopping_day_for(manager, request.start)  # 1.9.0, "Einkaufstage"
        self.things: list[Thing] = []
        self.by_key: dict[tuple[str, Any], int] = {}
        self.entries: list[Any] = []
        self.memo: dict[Any, Any] = {}
        self.lots: list[Lot] = []
        self.pools = [
            p
            for p in (inventory.pools(manager, self.memo) if manager.inventory else [])
            if p.amount > 1e-6
        ]
        for pool in self.pools:
            self.lots.append(self._lot(pool))
        self.rests: dict[str, int] = {}
        self._opened_packs()

    # -- the stock ------------------------------------------------------

    def _lot(self, pool: Any) -> Lot:
        from . import inventory

        item = pool.item
        # (also the doubtful end of meat without a date: it is planned for the days before)
        last = inventory.usable_until(item)
        until = None if last is None else (last - self.r.start).days
        end: date | None = None
        weight = 0.0
        frozen = inventory.is_frozen(item)
        if not frozen and not item.get("dish"):  # portions are meals: _portions()
            told = item.get("best_before")
            if told:
                end = date.fromisoformat(told)
                days = (end - self.end).days
                weight = 12.0 if days <= 2 else 3.0 if days <= 7 else 0.0
            elif (guess := inventory.estimated_until(item)) is not None:
                end = guess
                days = (guess - self.end).days
                weight = 7.0 if days <= 1 else 2.5 if days <= 4 else 0.0
            if weight and pool.pack_size and pool.amount < 0.15 * pool.pack_size:
                weight *= 0.4  # a last bit of it
        return Lot(item["name"], pool.amount, until, weight, item["id"], end, frozen)

    def _opened_packs(self) -> None:
        """Rests of packs that a cooked meal opened and the stock does not follow."""
        from . import packs

        if not packs.enabled(self.m):
            return
        today = self.m.today()
        found = packs.plan_packs(self.m, today - timedelta(days=packs.WINDOW_DAYS), 7)
        for rest in found["rests"]:
            if rest.stock or rest.day >= today or rest.until < self.r.start:
                continue
            self.rests[rest.key] = len(self.lots)
            self.lots.append(
                Lot(
                    rest.label,
                    rest.amount,
                    (rest.until - self.r.start).days,
                    6.0,
                    None,
                    rest.until,
                )
            )

    # -- things and needs -----------------------------------------------

    def _thing(self, item: dict[str, Any]) -> tuple[int, Any]:
        """The thing an aggregated ingredient is (its pack and price; 1.11: those of its
        article). Without any price it counts as whole packs of a rough price."""
        from . import packs
        from .pricing import to_pricing_base
        from .ready import rough_entry

        manager = self.m
        key = item["key"]
        article = manager.linked_article(item.get("product_id"))
        ident = (key, article["id"] if article else None)
        found = self.by_key.get(ident)
        if found is not None:
            return found, self.entries[found]
        category = item.get("category") or guess_category(item["name"])
        kind = packs.shelf(item["name"], category).kind
        entry = None
        if article is None and (retailer := manager.main_retailer):
            from .products import best_for

            best = best_for(manager, key, retailer, None, self.buy, None, category, True)
            if best is not None:
                entry = best["entry"]
        if entry is None:
            entry = manager.best_price(item["name"], self.buy, product_id=item.get("product_id"))[0]
        pack, unit = (None, "")
        if entry is not None:
            pack, unit = to_pricing_base(entry.amount, entry.unit)
        if not pack:
            entry, pack = None, 1.0
        index = len(self.things)
        self.things.append(
            Thing(
                key,
                item["name"],
                kind == packs.FRESH,
                float(pack),
                None if entry is None else float(entry.price),
                KEEP_MEDIUM if kind == packs.MEDIUM else KEEP_STABLE,
                0.0 if entry is not None else rough_entry(item["name"], category)["price"],
            )
        )
        self.entries.append((entry, float(pack), unit))
        self.by_key[ident] = index
        return index, self.entries[index]

    def _rough_packs(self, item: dict[str, Any]) -> float:
        """How many packs of a thing without a price are needed (by its rough pack)."""
        from .pricing import SOURCE_ROUGH, PriceEntry, rough_need
        from .ready import rough_entry

        category = item.get("category")
        entry = PriceEntry(**rough_entry(item["name"], category), source=SOURCE_ROUGH)
        packs = rough_need(item["amounts"], item["key"], entry, category)
        return float(max(1, math.ceil(packs - 1e-6)))

    def needs(
        self, ingredients: list[tuple[dict[str, Any], str]], uses: Iterable[Any] = ()
    ) -> tuple[Need, ...]:
        """The needs of scaled ingredients."""
        return self._needs(ingredients, uses)[0]

    def _needs(
        self, ingredients: list[tuple[dict[str, Any], str]], uses: Iterable[Any] = ()
    ) -> tuple[tuple[Need, ...], tuple[tuple[int, tuple[int, ...]], ...]]:
        """(the needs of scaled ingredients, Dish.loose: what they need without an amount).
        A dish of nothing but things without an amount needs one pack of each for the search
        – the list has no price for them."""
        from . import inventory
        from .pricing import package_need

        result: list[Need] = []
        bare: list[tuple[dict[str, Any], tuple[int, ...]]] = []
        opened = {use.raw: use for use in uses if use.key in self.rests}
        for item in aggregate(inventory.with_lines(self.m, ingredients)[0], self.m.pantry):
            amounts = item.get("amounts") or {}
            article = inventory.article_ids(self.m, item.get("product_id"))
            if not amounts:
                some = tuple(
                    number
                    for number, pool in enumerate(self.pools)
                    if pool.serves(item["key"], set(), article)
                )
                if self.m.linked_article(item.get("product_id")) is None:
                    bare.append((item, some))
                    continue
                # a certain article: one of it, a bit in the stock is enough
                index, (_entry, pack, _unit) = self._thing(item)
                result.append(Need(index, pack, tuple((number, 0.01) for number in some)))
                continue
            index, (entry, pack, unit) = self._thing(item)
            category = item.get("category")
            if entry is None:
                amount = self._rough_packs(item)
            else:
                amount = package_need(
                    amounts, item["key"], pack, unit, entry.spice, category, entry
                )
            if amount <= 0:
                continue
            lots: list[tuple[int, float]] = []
            if (use := opened.get(item["key"])) is not None:
                lots.append((self.rests[use.key], use.need))
            units = set(amounts)
            for number, pool in enumerate(self.pools):
                if not pool.serves(item["key"], units, article):
                    continue
                total = 0.0
                for own, value in amounts.items():
                    if not value or value <= 0:
                        continue
                    need = inventory._need_in(value, own, pool, item["key"], category, article)
                    if need is None:
                        # one of a thing of unknown size covers it ("1 Senf")
                        if pool.unit in ("g", "ml"):
                            total = 0.0
                            break
                        need = 1.0
                    total += need
                if total > 0:
                    lots.append((number, total))
            result.append(Need(index, amount, tuple(lots)))
        if result:
            return tuple(result), tuple((self._thing(item)[0], some) for item, some in bare)
        for item, some in bare:
            lots = [(number, 0.01) for number in some]
            result.append(Need(self._bare_thing(item), 1.0, tuple(lots)))
        return tuple(result), ()

    def _bare_thing(self, item: dict[str, Any]) -> int:
        """A thing without an amount as one pack that the list has no price of."""
        ident = (item["key"], "bare")
        if ident not in self.by_key:
            known = self.things[self._thing(item)[0]]
            self.by_key[ident] = len(self.things)
            rough = known.rough if known.price is None else known.price
            self.things.append(Thing(known.key, known.name, False, 1.0, None, 0.0, rough))
            self.entries.append((None, 1.0, ""))
        return self.by_key[ident]

    # -- dishes ---------------------------------------------------------

    def dish(self, recipe: dict[str, Any], servings: int, points: float) -> Dish:
        """A recipe as a candidate."""
        from . import packs
        from .kinds import KIND_MEAL, recipe_kind
        from .profile import is_meat, is_ready_meal

        uses = (
            packs.recipe_uses(self.m, recipe, servings, self.r.start, self.memo)
            if self.rests
            else ()
        )
        needs, loose = self._needs(self.m._scaled_ingredients(recipe, servings), uses)
        return Dish(
            recipe["id"],
            recipe["name"],
            needs,
            features_of(recipe),
            frozenset(m for m in self.r.meals if self.m._fits_meal(recipe, m)),
            is_ready_meal(recipe),
            is_meat(recipe),
            has_meat(recipe),
            recipe_kind(recipe) == KIND_MEAL,
            points,
            gives=leftovers.gives(recipe),
            wants=leftovers.wants(recipe),
            family=family_id(recipe),
            loose=loose,
        )

    def portions(self, servings: int, skip: set[tuple[str, str]]) -> list[Dish]:
        """Cooked portions of the stock that are a meal for everybody – nothing the
        household does not eat (what kitchen it needed does not matter any more)."""
        weeks = math.ceil(max(1, self.r.days) / 7)
        frozen = 0
        result: list[Dish] = []
        for row in leftovers.plannable(self.m, self.r.start, skip):
            if float(row["portions"]) + 1e-6 < servings:
                continue
            known = self.m.recipe(row["recipe_id"])
            if known is not None and self.m.is_excluded(known, devices=False):
                continue
            if row["frozen"]:
                frozen += 1
                if frozen > PORTION_FROZEN_WEEK * weeks:
                    continue
            recipe = known or {"name": row["title"], "ingredients": []}
            until = row["until"]
            result.append(
                Dish(
                    f"{PORTION_ID}{row['item_id']}",
                    row["title"],
                    (),
                    features_of(recipe),
                    frozenset(m for m in self.r.meals if m in MAIN_MEALS),
                    with_meat=has_meat(recipe),
                    points=PORTION_FROZEN if row["frozen"] else PORTION_FRIDGE,
                    portion=row["item_id"],
                    family=f"{PORTION_ID}{row['item_id']}",
                    until=(date.fromisoformat(until) - self.r.start).days if until else None,
                )
            )
        return result


def new_dishes_count(manager: EssensplanerManager) -> bool:
    """Is "neu für euch" worth saying (at least KNOWN_DISHES dishes were cooked)?"""
    known = 0
    for recipe in manager.recipes.values():
        if recipe.get("last_cooked"):
            known += 1
            if known >= KNOWN_DISHES:
                return True
    return False


def allowance(
    manager: EssensplanerManager,
    start: date,
    end: date,
    bought: list[dict[str, Any]] | None = None,
) -> float | None:
    """What the budget leaves for these days: the rest of a calendar week that is planned
    to its end, a share of one that is planned in part. bought: the shopping list of these
    days (purchase()): what is ticked off there is part of its sum, so it is no other
    spending of the week. Without it (the search) only what is still to buy counts – and
    what waits for its review is still to buy, it is not in the stock yet."""
    budget = manager.weekly_budget
    if not budget:
        return None
    from .occasions import occasion_cost, occasions_on

    listed = [manager.booked(item) for item in bought or ()]
    total = 0.0
    day = start
    while day <= end:
        sunday = day + timedelta(days=6 - day.weekday())
        last = min(sunday, end)
        covered = (last - day).days + 1
        if last == sunday:
            monday = (sunday - timedelta(days=6)).isoformat()
            spent = manager.spent_before(day, exact=bought is not None)
            spent -= sum(paid.get(monday, 0.0) for paid in listed)
            if manager.occasions_in_budget:
                for offset in range(day.weekday()):
                    before = day - timedelta(days=day.weekday() - offset)
                    spent += sum(
                        occasion_cost(manager, o)["total"] for o in occasions_on(manager, before)
                    )
            share = max(0.0, budget - spent)
        else:
            share = budget * covered / 7
        if manager.occasions_in_budget and any(
            occasions_on(manager, day + timedelta(days=offset)) for offset in range(covered)
        ):
            # as the week counts them (week_till()): what the shopping gets dearer with them
            both = manager.purchase(day, covered)
            plan = manager.purchase(day, covered, include_occasions=False)
            share -= max(both["total_price"] - plan["total_price"], 0.0)
            for own in both.get("occasions_separate") or []:
                share -= manager.own_list_cost(own["id"])
        total += max(share, 0.0)
        day = sunday + timedelta(days=1)
    return round(max(total, 0.5), 2)


def _points(
    manager: EssensplanerManager,
    recipe: dict[str, Any],
    day: date,
    request: Request,
    weights: Weights,
    season: float,
    know: bool,
    servings: int,
) -> float:
    """What a dish is worth for itself: taste, season, offers, motto, new or familiar."""
    from .profile import profile_score
    from .season import season_factor

    points = weights.taste * math.log(max(manager._taste_weight(recipe, day), 0.05) / 4.0)
    points += weights.taste * math.log(max(profile_score(recipe, manager.profile), 0.1))
    if season:
        points += weights.season * math.log(max(season_factor(manager, recipe, day, season), 0.02))
    cost = manager.recipe_cost(recipe, servings, day)
    if cost["on_offer"] and cost["total"] > 0:
        share = sum(i["cost"] for i in cost["items"] if i.get("offer")) / cost["total"]
        points += weights.offers * min(1.0, share + 0.1 * len(cost["on_offer"]))
    if features_of(recipe).sweet:
        points -= 1.5  # a sweet main course is cheap, but not every week
    if matches_motto(recipe, request.motto):
        points += 7.0
    if know and not recipe.get("last_cooked"):
        points += {DISCOVER_FAMILIAR: -5.0, DISCOVER_CURIOUS: 3.5}.get(request.discover, 0.0)
    if recipe.get("trial"):
        points += 3.0  # it was made for this week
    return points


def _workday(recipe: dict[str, Any], day: date, minutes: int | None) -> float:
    """A long roast is something for the weekend."""
    tags = {fold(str(t)) for t in recipe.get("tags") or []}
    if day.weekday() >= 5:
        return 1.0 if "sonntagsessen" in tags and day.weekday() == 6 else 0.0
    points = 0.0
    if minutes and minutes > 60:
        points -= min(3.0, (minutes - 60) / 20)
    if tags & {"festlich", "fondue", "silvester"}:
        points -= 2.0
    return points


def build_problem(
    manager: EssensplanerManager, request: Request, rng: random.Random | None = None
) -> Problem:
    """The snapshot for solve() (on the event loop; about 0.1 – 0.3 s)."""
    from .occasions import occasion_meals
    from .profile import RECIPE_FISH, is_meat, is_ready_meal, recipe_diet, recipe_minutes
    from .season import season_weight

    rng = rng or random.Random()
    weights = weights_of(request.strategy or manager.strategy)
    wish = meat_wish(manager, request.meat, request.motto)
    share = meat_share(manager, request.meals, wish)
    limit = FLEXI_MEAT_PER_WEEK if manager.profile.diet == DIET_FLEXI else None
    # (flexitarians have days enough without meat)
    fish = MEAT_FISH.get(wish, 0.0) if share and limit is None else 0.0
    servings = request.servings or manager.default_servings
    builder = _Builder(manager, request)
    start, days = request.start, max(1, request.days)
    ranks = {m: i for i, m in enumerate(sorted(ALL_MEALS, key=manager._meal_rank))}
    monday = start - timedelta(days=start.weekday())

    def week_of(day: date) -> int:
        return (day - monday).days // 7

    slots: list[Slot] = []
    replaced: set[tuple[str, str]] = set()
    resting: list[int] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        iso = day.isoformat()
        existing = manager.plan.get(iso, {})
        covered = occasion_meals(manager, day)
        for meal in request.meals:
            if meal in covered or manager.meal_over(day, meal) or (iso, meal) in request.empty:
                continue
            if meal in existing:
                if not request.overwrite or existing[meal].get("cooked"):
                    continue
                replaced.add((iso, meal))
            if not manager.cooks_on(day, meal):
                resting.append(len(slots))
            slots.append(
                Slot(
                    offset,
                    day,
                    meal,
                    week_of(day),
                    meal in MAIN_MEALS,
                    manager.time_limit(day, meal),
                )
            )

    # the meals around: they need their food and count for the variety
    planned: list[Planned] = []
    eaten: dict[int, list[bool]] = {}  # week -> its planned main meals: with meat?
    history: dict[str, int] = {}
    first = min(manager.today(), start) - timedelta(days=28)
    for offset in range((start - first).days + days + 7):
        day = first + timedelta(days=offset)
        iso = day.isoformat()
        for meal, entry in manager.plan.get(iso, {}).items():
            if (iso, meal) in replaced or entry.get("not_cooked"):
                continue
            recipe = manager.recipe(entry.get("recipe_id"))
            number = (day - start).days
            if recipe is not None:
                if number < -REPEAT_DAYS:
                    history[family_id(recipe)] = history.get(family_id(recipe), 0) + 1
                    continue
            elif number < -REPEAT_DAYS:
                continue
            leftover = (
                isinstance(entry.get("leftover_of"), dict)
                or leftovers.from_stock(entry) is not None
            )
            if recipe is not None and meal in MAIN_MEALS:
                eaten.setdefault(week_of(day), []).append(has_meat(recipe))
            needs: tuple[Need, ...] = ()
            if day >= manager.today() and not entry.get("cooked"):
                found, _without, _counted = manager.entry_ingredients(day, meal, entry)
                needs = builder.needs(found)
            planned.append(
                Planned(
                    number,
                    ranks.get(meal, 9),
                    family_id(recipe) if recipe else None,
                    needs,
                    features_of(recipe) if recipe is not None and not leftover else None,
                    week_of(day),
                    recipe is not None and is_ready_meal(recipe) and not leftover,
                    recipe is not None and is_meat(recipe) and not leftover,
                    0 <= number < days,
                )
            )

    # the candidates
    middle = start + timedelta(days=days // 2)
    season = season_weight(manager, request.strategy)
    know = new_dishes_count(manager)
    wanted = {rid for rid in request.locked.values()}
    recipes: dict[str, dict[str, Any]] = {}
    for recipe in manager.search_recipes(tag=request.tag, max_time=request.max_time):
        if not manager.is_excluded(recipe) and any(
            manager._fits_meal(recipe, m) for m in request.meals
        ):
            recipes[recipe["id"]] = recipe
    for recipe in request.drafts:
        if request.max_time and (recipe.get("total_time") or 0) > request.max_time:
            continue
        if not manager.is_excluded(recipe):
            recipes[recipe["id"]] = recipe
    drafts = {r["id"]: r for r in request.drafts}
    chosen_by_hand: set[str] = set()
    for rid in wanted - set(recipes):
        recipe = drafts.get(rid) or manager.recipe(rid)
        if recipe is not None:
            recipes[rid] = recipe
            chosen_by_hand.add(rid)
    dishes: list[Dish] = []
    index_of: dict[str, int] = {}
    for rid, recipe in recipes.items():
        points = _points(manager, recipe, middle, request, weights, season, know, servings)
        points -= 0.8 * history.get(family_id(recipe), 0)
        if fish and recipe_diet(recipe) == RECIPE_FISH:
            points += fish
        points += rng.gauss(0.0, weights.noise) + request.bonus.get(rid, 0.0)
        index_of[rid] = len(dishes)
        dish = builder.dish(recipe, servings, points)
        if rid in chosen_by_hand:
            dish.guests = manager.is_excluded(recipe, devices=False)
        dishes.append(dish)
    for dish in builder.portions(servings, replaced) if request.portions else ():
        index_of[dish.id] = len(dishes)
        dishes.append(replace(dish, points=dish.points + request.bonus.get(dish.id, 0.0)))

    near = _near(planned)
    minutes = {rid: recipe_minutes(recipe) for rid, recipe in recipes.items()}
    fit: list[list[float | None]] = []
    shown: list[list[int]] = []
    for slot in slots:
        avoid = request.avoid.get((slot.date.isoformat(), slot.meal), ())
        shown.append([index_of[rid] for rid in avoid if rid in index_of])
        row: list[float | None] = []
        for dish in dishes:
            if slot.meal not in dish.meals or dish.id in chosen_by_hand:
                row.append(None)
                continue
            if dish.portion is not None:
                good = dish.until is None or slot.day <= dish.until
                row.append(dish.points if good else None)
                continue
            points = dish.points
            if slot.main:
                points += _workday(recipes[dish.id], slot.date, minutes[dish.id])
            if slot.minutes and minutes[dish.id] and not request.max_time:
                over = minutes[dish.id] - slot.minutes
                if over > 0:
                    points -= SLOW + over / 10
            if any(abs(day - slot.day) <= REPEAT_DAYS for day in near.get(dish.family, ())):
                points -= NEARBY
            row.append(points)
        fit.append(row)

    problem = Problem(
        start,
        days,
        servings,
        slots,
        dishes,
        builder.things,
        builder.lots,
        planned,
        weights,
        allowance(manager, start, start + timedelta(days=days - 1)),
        fit,
        rank=ranks,
        doubles=min(MAX_DOUBLES, max(0, request.doubles)) * max(1, math.ceil(days / 7)),
        meat_limit=limit,
        rescue=1.6 if request.motto == MOTTO_LEFTOVERS else 1.0,
        kitchen=4.0 if request.motto == MOTTO_LEFTOVERS else 1.2,
    )
    position = {(s.date.isoformat(), s.meal): i for i, s in enumerate(slots)}
    for key, rid in request.locked.items():
        if key in position and rid in index_of:
            problem.locked[position[key]] = index_of[rid]
    for key, source in request.links.items():
        if key in position and source in position:
            problem.links[position[key]] = position[source]
            problem.locked.pop(position[key], None)
    # (a dish chosen for a day without cooking is cooked)
    resting = [index for index in resting if index not in problem.locked]
    for index in resting:
        for dish_index in shown[index]:
            fit[index][dish_index] = None
    _keep_pairs(problem)
    _rest_days(problem, resting, position)
    _stay_away(problem, shown)
    # cooking twice needs days to do it: at most every third meal is leftovers
    main = sum(1 for i, s in enumerate(slots) if s.main and i not in problem.locked)
    problem.doubles = max(0, min(problem.doubles, main // 3) - len(problem.links))
    if share:
        _want_meat(problem, wish, share, eaten)
    return problem


def _want_meat(problem: Problem, wish: str, share: float, eaten: dict[int, list[bool]]) -> None:
    """How many slots of each week shall get a dish with meat (problem.meat_goals): the share
    of all its main meals, also the planned ones, without what these have already. Days that
    stay free (nobody cooks, nothing to warm up) are no meals."""
    factor = MEAT_WISH.get(wish, 1.0) * (1.0 if problem.allowance is None else MEAT_BUDGET)
    problem.meat_points = problem.weights.meat * factor
    problem.rescue = max(problem.rescue, MEAT_RESCUE + MEAT_RESCUE_MORE * (factor - 1.0))
    free: dict[int, int] = {}
    for index, slot in enumerate(problem.slots):
        if slot.main and (
            index in problem.locked
            or index in problem.links
            or any(points is not None for points in problem.fit[index])
        ):
            free[slot.week] = free.get(slot.week, 0) + 1
    weeks = sorted(free)
    meals = [free[week] + len(eaten.get(week, ())) for week in weeks]
    for week, goal in zip(weeks, meat_goals(share, meals, problem.meat_limit), strict=True):
        problem.meat_goals[week] = max(0, goal - sum(eaten.get(week, ())))


def _keep_pairs(problem: Problem) -> None:
    """A day that cooks for two meals already gets a dish for that – as long as there is
    one (else solve() drops the pair)."""
    taken = {problem.dishes[dish].family for dish in problem.locked.values()}
    for index in set(problem.links.values()) - set(problem.locked):
        row = problem.fit[index]
        good = {
            number
            for number, points in enumerate(row)
            if points is not None
            and problem.dishes[number].family not in taken
            and _cooks_for_two(problem, index, number, problem.links)
        }
        if good:
            problem.fit[index] = [p if n in good else None for n, p in enumerate(row)]


# when dishes that were shown before leave a slot empty: which slots forget them (only the
# empty ones or every slot), and how many of the last ones still stay away
_FORGET = ((False, 1), (True, 1), (False, 0), (True, 0))


def _stay_away(problem: Problem, shown: list[list[int]]) -> None:
    """Dishes that were shown in a slot are not proposed there again – but no slot stays
    empty for that: it forgets them (problem.forgot), first all but the last one."""
    slots = [
        index
        for index in range(len(problem.slots))
        if index not in problem.locked
        and index not in problem.links
        and index not in problem.resting
    ]
    if not any(shown[index] for index in slots):
        return
    taken = {problem.dishes[dish].family for dish in problem.locked.values()}

    def filled(away: dict[int, list[int]]) -> set[int]:
        return _fill(
            {
                index: [
                    problem.dishes[dish].family
                    for dish, points in enumerate(problem.fit[index])
                    if points is not None
                    and dish not in away[index]
                    and problem.dishes[dish].family not in taken
                ]
                for index in slots
            }
        )

    most = len(filled({index: [] for index in slots}))
    away = {index: shown[index] for index in slots}
    for every, stay in _FORGET:
        full = filled(away)
        if len(full) >= most:
            break
        for index in slots:
            if (every or index not in full) and len(away[index]) > stay:
                away[index] = away[index][len(away[index]) - stay :]
                problem.forgot[index] = [problem.dishes[dish].id for dish in away[index]]
    for index in slots:
        for dish in away[index]:
            problem.fit[index][dish] = None


def _fill(options: dict[int, list[str]]) -> set[int]:
    """The slots that get something when each option is given once, as many as possible."""
    owner: dict[str, int] = {}

    def place(slot: int, tried: set[str]) -> bool:
        for option in options[slot]:
            if option in tried:
                continue
            tried.add(option)
            if option not in owner or place(owner[option], tried):
                owner[option] = slot
                return True
        return False

    return {slot for slot in options if place(slot, set())}


def _rest_days(
    problem: Problem,
    resting: list[int],
    position: dict[tuple[str, str], int],
) -> None:
    """Days without cooking eat cooked portions of the stock or the leftovers of a cooking
    day before (the same meal, at most two days earlier, one meal per cooking day) – else
    they stay free."""
    portions = [n for n, dish in enumerate(problem.dishes) if dish.portion is not None]
    problem.resting = set(resting)
    for index in resting:
        if index in problem.links:
            continue
        ready = [
            n
            for n in portions
            if problem.fit[index][n] is not None and n not in problem.locked.values()
        ]
        if ready:
            problem.locked[index] = ready[0]
            continue
        slot = problem.slots[index]
        for back in range(1, DOUBLE_DAYS + 1):
            day = slot.date - timedelta(days=back)
            source = position.get((day.isoformat(), slot.meal))
            if (
                source is None
                or source in resting
                or source in problem.links
                or source in problem.links.values()
                or (
                    source in problem.locked
                    and not _warms_up(problem.dishes[problem.locked[source]], True)
                )
            ):
                continue
            problem.links[index] = source
            break
    for index in resting:
        # nobody cooks: with nothing to warm up the day is free (saved meals before the
        # first day are looked at when the plan is stored)
        if index not in problem.locked:
            problem.fit[index] = [None] * len(problem.dishes)
