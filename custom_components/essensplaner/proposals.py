"""The preview of a week (1.9.0): propose, change, then take it over.

A proposal lives on the server, only in memory: one per user, for an hour. Nothing of it is in
the plan before apply(). Every action (another dish for a day, own choice, keep, other options)
goes through the planner again, so that the numbers always belong to what is shown – and what
the shopping costs is the sum of the shopping list that is made from it afterwards
(manager.purchase())."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import random
from typing import TYPE_CHECKING, Any
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util

from . import leftovers, planner
from .const import (
    CONF_DOUBLE_MEALS,
    DOMAIN,
    MEAL_LABELS,
    MEAT_ANY,
    MEAT_CHOICES,
    STRATEGIES,
    STRATEGY_CHEAP,
)
from .dates import WEEKDAY_NAMES
from .ingredients import format_amount
from .profile import eats_meat, has_meat

if TYPE_CHECKING:
    from .manager import EssensplanerManager

type SlotKey = tuple[str, str]  # (ISO date, meal)

KEEP = timedelta(hours=1)
DAYS_MAX = 14
REASONS_MAX = 4
# searches for the cheapest week before the preview says that the budget is not enough
CHEAPEST_TRIES = 6
SEEN_MAX = 12
# "🎲" keeps the week as it is around an invented dish: points for staying and for coming in
STAY_POINTS = 6.0
WISH_POINTS = 25.0

# row states
NEW = "new"
FIXED = "fixed"
OCCASION = "occasion"
OVER = "over"
NO_COOKING = "nocook"
FREE = "free"
NONE = "none"

_RELAXED = {
    "ready": ("ein Fertiggericht mehr als üblich", "{n} Fertiggerichte mehr als üblich"),
    "soup": ("eine Suppe mehr als üblich", "{n} Suppen mehr als üblich"),
    "sweet": ("ein süßes Gericht mehr als üblich", "{n} süße Gerichte mehr als üblich"),
    "meat": ("öfter Fleisch, als dein Profil vorsieht", "öfter Fleisch, als dein Profil vorsieht"),
    "repeat": ("ein Gericht gab es gerade erst", "{n} Gerichte gab es gerade erst"),
}


@dataclass(slots=True)
class Pick:
    """The dish of a slot of the proposal."""

    recipe_id: str
    locked: bool = False
    source: SlotKey | None = None  # leftovers: the slot that cooks
    servings: int | None = None
    ai: str | None = None  # the AI's reason ("" without one)
    own: bool = False  # chosen by hand


@dataclass
class Proposal:
    """A week that is not in the plan yet."""

    id: str
    start: date
    days: int
    options: dict[str, Any]
    touched: datetime
    moved: bool = False  # starts tomorrow, because today's meals are over
    picks: dict[SlotKey, Pick] = field(default_factory=dict)
    empty: set[SlotKey] = field(default_factory=set)
    seen: dict[SlotKey, list[str]] = field(default_factory=dict)
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    ai: dict[str, Any] | None = None
    cheapest: float | None = None
    less_meat: bool = False  # the cheapest week has fewer meals with meat than this one
    problem: planner.Problem | None = None
    solution: planner.Solution | None = None
    report: planner.Report | None = None
    # what the preview shows and apply() stores: rows for manager.apply_plan()
    rows: list[dict[str, Any]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _gone() -> ServiceValidationError:
    return ServiceValidationError(
        "proposal expired", translation_domain=DOMAIN, translation_key="proposal_gone"
    )


def _wrong(reason: str) -> ServiceValidationError:
    return ServiceValidationError(
        reason, translation_domain=DOMAIN, translation_key="proposal_invalid"
    )


def default_options(manager: EssensplanerManager) -> dict[str, Any]:
    """How a week is proposed when nothing else is chosen: the settings; one dish for two
    meals unless the settings say something else. meat: None when nobody eats any."""
    return {
        "meals": [manager.default_meal],
        "strategy": manager.strategy,
        "discover": planner.DISCOVER_BALANCED,
        "motto": None,
        "meat": manager.meat_wish if eats_meat(manager.profile) else None,
        "double_meals": manager.double_meals if CONF_DOUBLE_MEALS in manager.options else 1,
        "servings": None,
        "tag": None,
        "max_time": None,
        "ai": False,
    }


def _merge(options: dict[str, Any], new: dict[str, Any] | None) -> dict[str, Any]:
    """Options with checked changes (unknown values are ignored)."""
    result = dict(options)
    for name, value in (new or {}).items():
        if name == "meals":
            meals = [m for m in value or [] if m in MEAL_LABELS]
            if meals:
                result["meals"] = list(dict.fromkeys(meals))
        elif name == "strategy" and value in STRATEGIES:
            result["strategy"] = value
        elif name == "discover" and value in planner.DISCOVER:
            result["discover"] = value
        elif name == "motto":
            result["motto"] = value if value in planner.MOTTOS else None
        elif name == "meat" and value in MEAT_CHOICES and result["meat"] is not None:
            result["meat"] = value
        elif name == "double_meals":
            result["double_meals"] = min(max(int(value or 0), 0), planner.MAX_DOUBLES)
        elif name in ("servings", "max_time"):
            result[name] = max(1, int(value)) if value else None
        elif name == "tag":
            result["tag"] = str(value).strip() or None if value else None
        elif name == "ai":
            result["ai"] = bool(value)
    return result


# ----------------------------------------------------------------------
# The proposals of the users
# ----------------------------------------------------------------------


def _find(manager: EssensplanerManager, user: str, proposal_id: str) -> Proposal:
    found = manager.proposals.get(user)
    now = dt_util.utcnow()
    if found is None or found.id != proposal_id or now - found.touched > KEEP:
        raise _gone()
    found.touched = now
    return found


def _first_day(manager: EssensplanerManager, meals: list[str]) -> tuple[date, bool]:
    """Today – or tomorrow when all of today's meals are over."""
    today = manager.today()
    if all(manager.meal_over(today, meal) for meal in meals):
        return today + timedelta(days=1), True
    return today, False


async def async_propose(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    user: str,
    start: date | None = None,
    days: int = 7,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A new proposal (it replaces the user's old one). Without a first day it starts today,
    or tomorrow when today's meals are over."""
    chosen = _merge(default_options(manager), options)
    moved = False
    if start is None:
        start, moved = _first_day(manager, chosen["meals"])
    planner.check_start(manager, start)
    now = dt_util.utcnow()
    for key, old in list(manager.proposals.items()):
        if now - old.touched > KEEP:
            del manager.proposals[key]
    proposal = Proposal(uuid.uuid4().hex, start, min(max(1, days), DAYS_MAX), chosen, now, moved)
    manager.proposals[user] = proposal
    async with proposal.lock:
        await _async_fill(hass, manager, proposal)
        return view(manager, proposal)


async def async_change(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    user: str,
    proposal_id: str,
    action: str,
    slots: list[SlotKey] | None = None,
    recipe_id: str | None = None,
    servings: int | None = None,
    options: dict[str, Any] | None = None,
    food: str | None = None,
) -> dict[str, Any]:
    """Change a proposal: reroll (other dishes for the slots), reroll_all (everything that
    is not kept), set (an own choice), clear (leave free), lock / unlock, options, use (a
    dish with something that would be left over: food), refresh (the stock changed)."""
    proposal = _find(manager, user, proposal_id)
    async with proposal.lock:
        keys = [key for key in slots or [] if _in_range(proposal, key)]
        if action in ("reroll", "set", "clear", "lock", "unlock") and not keys:
            raise _wrong("no slot")
        if action == "options":
            proposal.options = _merge(proposal.options, options)
            proposal.empty = {k for k in proposal.empty if k[1] in proposal.options["meals"]}
            await _async_fill(hass, manager, proposal)
        elif action == "reroll_all":
            for key, pick in proposal.picks.items():
                if not pick.locked:
                    _remember(proposal, key, pick)
            await _async_fill(hass, manager, proposal)
        elif action == "reroll":
            await _async_reroll(hass, manager, proposal, keys)
        elif action == "set":
            await _async_set(hass, manager, proposal, keys, recipe_id, servings)
        elif action == "clear":
            for key in keys:
                _drop(proposal, key)
                proposal.empty.add(key)
            await _async_solve(hass, manager, proposal, _kept(proposal))
        elif action == "use":
            if not await _async_use(hass, manager, proposal, food or ""):
                return {
                    **view(manager, proposal),
                    "message": f"Ich habe kein Gericht mit {food} gefunden, das noch passt.",
                }
        elif action == "refresh":
            await _async_solve(hass, manager, proposal, _kept(proposal))
        elif action in ("lock", "unlock"):
            for key in keys:
                for one in _pair(proposal, key):
                    proposal.picks[one].locked = action == "lock"
        else:
            raise _wrong(f"unknown action {action}")
        return view(manager, proposal)


async def async_invent(
    hass: HomeAssistant, manager: EssensplanerManager, user: str, proposal_id: str, count: int = 1
) -> dict[str, Any]:
    """The AI invents dishes for this week (feature "invent"); they come into the proposal
    "auf Probe", the rest stays as far as possible. Raises the ai_* errors."""
    from .ai_recipes import async_invent as invent

    proposal = _find(manager, user, proposal_id)
    async with proposal.lock:
        options = proposal.options
        known = {pick.recipe_id for pick in proposal.picks.values()}
        drafts = await invent(
            hass,
            manager,
            proposal.start,
            proposal.days,
            options["meals"],
            max(1, min(count, 2)),
            motto=options["motto"],
            servings=options["servings"],
            meat=options["meat"],
            avoid=[
                name
                for rid in known
                if (name := (_recipe(manager, proposal, rid) or {}).get("name"))
            ],
        )
        for draft in drafts:
            proposal.drafts[draft["id"]] = draft
        proposal.touched = dt_util.utcnow()
        bonus = {rid: STAY_POINTS for rid in known} | {d["id"]: WISH_POINTS for d in drafts}
        await _async_solve(hass, manager, proposal, _locked(proposal), bonus=bonus)
        return view(manager, proposal)


def apply(
    manager: EssensplanerManager, user: str, proposal_id: str, slots: list[SlotKey] | None = None
) -> dict[str, Any]:
    """Take the proposal over (or only some slots): {saved: [entry views], skipped: [{date,
    meal, title, reason}], start, days}. The proposal is gone afterwards."""
    proposal = _find(manager, user, proposal_id)
    rows = [row for row in proposal.rows if slots is None or (row["date"], row["meal"]) in slots]
    if slots is not None:
        # a cooking day without its leftovers cooks for one meal; leftovers without their
        # cooking day are nothing
        chosen = {(row["date"], row["meal"]) for row in rows}
        rows = [
            row
            for row in rows
            if (link := row.get("leftover_of")) is None
            or (link["date"], link["meal"]) in chosen
            or (link["date"], link["meal"]) not in proposal.picks
        ]
    drafts = [
        draft
        for rid in dict.fromkeys(row.get("recipe_id") for row in rows)
        if (draft := proposal.drafts.get(rid or "")) is not None
    ]
    result = manager.apply_plan(rows, servings=proposal.options["servings"], drafts=drafts)
    manager.proposals.pop(user, None)
    return {**result, "start": proposal.start.isoformat(), "days": proposal.days}


def discard(manager: EssensplanerManager, user: str) -> None:
    """The user closed the preview."""
    manager.proposals.pop(user, None)


# ----------------------------------------------------------------------
# Changing
# ----------------------------------------------------------------------


def _in_range(proposal: Proposal, key: SlotKey) -> bool:
    try:
        day = date.fromisoformat(key[0])
    except ValueError:
        return False
    return 0 <= (day - proposal.start).days < proposal.days and key[1] in MEAL_LABELS


def _pair(proposal: Proposal, key: SlotKey) -> list[SlotKey]:
    """A slot with the slots that belong to it (cooking day and leftovers)."""
    pick = proposal.picks.get(key)
    if pick is None:
        return []
    cook = pick.source or key
    return [cook, *(k for k, p in proposal.picks.items() if p.source == cook)]


def _remember(proposal: Proposal, key: SlotKey, pick: Pick) -> None:
    """This dish was shown there: "🔄" shows another one."""
    if pick.source is not None:
        return
    seen = proposal.seen.setdefault(key, [])
    if pick.recipe_id in seen:
        seen.remove(pick.recipe_id)
    seen.append(pick.recipe_id)
    del seen[:-SEEN_MAX]


def _drop(proposal: Proposal, key: SlotKey) -> None:
    """Take a slot out; the leftovers of a cooking day go with it."""
    proposal.picks.pop(key, None)
    for other in [k for k, p in proposal.picks.items() if p.source == key]:
        del proposal.picks[other]


def _kept(proposal: Proposal) -> dict[SlotKey, Pick]:
    return dict(proposal.picks)


def _locked(proposal: Proposal) -> dict[SlotKey, Pick]:
    """What the user keeps (with the cooking day of kept leftovers)."""
    found = {key: pick for key, pick in proposal.picks.items() if pick.locked}
    for pick in list(found.values()):
        if pick.source is not None and pick.source in proposal.picks:
            found.setdefault(pick.source, proposal.picks[pick.source])
    return found


async def _async_fill(
    hass: HomeAssistant, manager: EssensplanerManager, proposal: Proposal
) -> None:
    """Everything that is not kept again (the first proposal, 🎲, other options)."""
    options = proposal.options
    kept = {k: p for k, p in _locked(proposal).items() if k[1] in options["meals"]}
    proposal.ai = None
    if options["ai"]:
        await _async_ask_ai(hass, manager, proposal, kept)
    _variants(manager, proposal, kept)
    await _async_solve(hass, manager, proposal, kept)


async def _async_cheapest(
    hass: HomeAssistant, manager: EssensplanerManager, proposal: Proposal
) -> float | None:
    """Is the budget enough at all? What the cheapest week with the same meals costs, only
    as a number (None: the proposal is within the budget); proposal.less_meat goes with it."""
    problem, report, solution = proposal.problem, proposal.report, proposal.solution
    assert problem is not None and report is not None and solution is not None
    proposal.less_meat = False
    if problem.allowance is None or report.till <= problem.allowance * 1.02:
        return None
    request = _request(proposal, _locked(proposal))
    request.strategy, request.motto, request.meat = STRATEGY_CHEAP, None, MEAT_ANY
    request.discover, request.avoid = planner.DISCOVER_BALANCED, {}
    # (the same number as long as the meals are the same)
    cheap = planner.build_problem(manager, request, random.Random(0))
    cheap.weights = planner.CHEAPEST
    allowance, own = problem.allowance, (report.till, _meat_meals(problem, solution))

    def best() -> tuple[float, int]:
        # one search can miss the cheapest week: "reicht nicht" needs several of them
        found = own
        for seed in range(CHEAPEST_TRIES):
            other, told = _search(cheap, random.Random(seed))
            if told.till < found[0]:
                found = (told.till, _meat_meals(cheap, other))
            if found[0] <= allowance:
                break
        return found

    lowest, meat = await hass.async_add_executor_job(best)
    proposal.less_meat = meat < own[1]
    return lowest


def _meat_meals(problem: planner.Problem, solution: planner.Solution) -> int:
    """How many main meals of a week have meat, leftovers and cooked portions, too."""
    return sum(
        1
        for index, slot in enumerate(problem.slots)
        if slot.main
        and (dish := solution.dishes[solution.links.get(index, index)]) >= 0
        and problem.dishes[dish].with_meat
    )


async def _async_ask_ai(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    proposal: Proposal,
    kept: dict[SlotKey, Pick],
    only: SlotKey | None = None,
) -> None:
    """The AI's picks (feature "season") for the slots that are not kept; when it fails the
    planner does it alone (proposal.ai says why)."""
    from .season import _nearby, async_ai_plan

    options = proposal.options
    start, days, meals = proposal.start, proposal.days, options["meals"]
    exclude = _nearby(manager, start, days, meals, False)
    for pick in kept.values():
        if pick.recipe_id:
            exclude |= manager._kin(pick.recipe_id)
    if only is not None:
        start, days, meals = date.fromisoformat(only[0]), 1, [only[1]]
        exclude |= set(proposal.seen.get(only, ()))
    try:
        order, picks, note = await async_ai_plan(
            hass,
            manager,
            start,
            days,
            meals,
            options["tag"],
            options["max_time"],
            options["strategy"],
            options["servings"],
            exclude,
            planner.meat_wish(manager, options["meat"], options["motto"]),
        )
    except HomeAssistantError as err:
        from .occasions import _ai_failure

        proposal.ai = _ai_failure(err)
        return
    proposal.touched = dt_util.utcnow()
    proposal.ai = {"ok": True, **({"notes": note} if note else {})}
    wanted = {slot: pick["id"] for slot, pick in picks.items() if slot not in kept}
    if only is not None and only not in wanted and order:
        wanted[only] = order[0]
    checked = manager.plan_request(
        start,
        days,
        meals=meals,
        tag=options["tag"],
        max_time=options["max_time"],
        servings=options["servings"],
        strategy=options["strategy"],
        picks=wanted,
    ).locked
    for slot, rid in checked.items():
        if slot in kept or slot in proposal.empty or rid in exclude:
            continue
        kept[slot] = Pick(rid, ai=(picks.get(slot) or {}).get("reason") or "")


def _invented(recipe: dict[str, Any]) -> bool:
    """Is it a dish the AI made up?"""
    return (recipe.get("trial") or {}).get("origin") == "ai"


def _variants(manager: EssensplanerManager, proposal: Proposal, kept: dict[SlotKey, Pick]) -> None:
    """Known dishes with something that has to go instead of their own ("Bami Goreng mit
    Paprika statt Lauch"): more candidates for the planner."""
    from .variants import propose

    used = {pick.recipe_id for pick in kept.values()}
    proposal.drafts = {
        rid: draft for rid, draft in proposal.drafts.items() if rid in used or _invented(draft)
    }
    if proposal.options["discover"] == planner.DISCOVER_FAMILIAR or proposal.options["tag"]:
        return
    count = 6 if proposal.options["discover"] == planner.DISCOVER_CURIOUS else 4
    for draft in propose(
        manager, proposal.start, proposal.days, proposal.options["meals"], count, random.Random()
    ):
        proposal.drafts.setdefault(draft["id"], draft)


async def _async_reroll(
    hass: HomeAssistant, manager: EssensplanerManager, proposal: Proposal, keys: list[SlotKey]
) -> None:
    """Other dishes for these slots; everything else stays. The leftovers of a cooking day
    follow its new dish; leftovers themselves become a dish of their own."""
    kept = _kept(proposal)
    for key in keys:
        proposal.empty.discard(key)
        pick = kept.pop(key, None)
        if pick is not None:
            pick.locked = False
            _remember(proposal, key, pick)
    if proposal.options["ai"] and len(keys) == 1:
        links = any(p.source == keys[0] for p in kept.values())
        if not links:  # what is cooked for two meals has to keep: up to the planner
            await _async_ask_ai(hass, manager, proposal, kept, only=keys[0])
    await _async_solve(hass, manager, proposal, kept)


async def _async_use(
    hass: HomeAssistant, manager: EssensplanerManager, proposal: Proposal, food: str
) -> bool:
    """Bring in a dish that uses this food; the rest stays as far as possible."""
    problem = proposal.problem
    assert problem is not None
    lots = {i for i, lot in enumerate(problem.lots) if lot.name == food}
    known = {pick.recipe_id for pick in proposal.picks.values()}
    users = {
        dish.id: WISH_POINTS
        for dish in problem.dishes
        if dish.id not in known
        and any(
            lot in lots and amount >= 0.25 * problem.lots[lot].amount
            for need in dish.needs
            for lot, amount in need.lots
        )
    }
    if not users:
        return False
    before = proposal.picks
    bonus = {rid: STAY_POINTS for rid in known} | users
    await _async_solve(hass, manager, proposal, _locked(proposal), bonus=bonus)
    if any(pick.recipe_id in users for pick in proposal.picks.values()):
        return True
    await _async_solve(hass, manager, proposal, before)
    return False


async def _async_set(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    proposal: Proposal,
    keys: list[SlotKey],
    recipe_id: str | None,
    servings: int | None,
) -> None:
    """An own choice for a slot: it is kept."""
    key = keys[0]
    kept = _kept(proposal)
    recipe = _recipe(manager, proposal, recipe_id or "")
    if recipe_id and recipe is None:
        raise ServiceValidationError(
            "recipe not found",
            translation_domain=DOMAIN,
            translation_key="recipe_not_found",
            translation_placeholders={"name": ""},
        )
    old = kept.get(key)
    if recipe is None:
        if old is None:
            raise _wrong("no recipe")
        old.servings = servings
        old.locked = True
    else:
        if old is None or old.recipe_id != recipe["id"] or old.source is not None:
            kept[key] = Pick(recipe["id"], True, servings=servings, own=True)
            if not planner.keeps(recipe) or manager.is_excluded(recipe, devices=False):
                for other in [k for k, p in kept.items() if p.source == key]:
                    del kept[other]
        else:
            old.locked, old.servings, old.own = True, servings, True
    proposal.empty.discard(key)
    for one in kept.values():
        if one.source is not None and one.source in kept:
            one.recipe_id = kept[one.source].recipe_id
    await _async_solve(hass, manager, proposal, kept)


# ----------------------------------------------------------------------
# Solving
# ----------------------------------------------------------------------


def _recipe(
    manager: EssensplanerManager, proposal: Proposal, recipe_id: str
) -> dict[str, Any] | None:
    return proposal.drafts.get(recipe_id) or manager.recipe(recipe_id)


def _request(
    proposal: Proposal, kept: dict[SlotKey, Pick], bonus: dict[str, float] | None = None
) -> planner.Request:
    options = proposal.options
    return planner.Request(
        proposal.start,
        proposal.days,
        options["meals"],
        options["tag"],
        options["max_time"],
        options["servings"],
        options["strategy"],
        False,
        options["motto"],
        options["discover"],
        options["double_meals"],
        options["meat"],
        locked={k: p.recipe_id for k, p in kept.items() if p.source is None},
        links={k: p.source for k, p in kept.items() if p.source is not None},
        avoid={k: seen for k, seen in proposal.seen.items() if k not in kept},
        empty=set(proposal.empty),
        drafts=list(proposal.drafts.values()),
        bonus=bonus or {},
    )


def _search(
    problem: planner.Problem, rng: random.Random
) -> tuple[planner.Solution, planner.Report]:
    """In a thread."""
    solution = planner.solve(problem, rng)
    return solution, planner.report(problem, solution)


async def _async_solve(
    hass: HomeAssistant,
    manager: EssensplanerManager,
    proposal: Proposal,
    kept: dict[SlotKey, Pick],
    bonus: dict[str, float] | None = None,
) -> None:
    """Fill what is not kept and note the result."""
    rng = random.Random()
    problem = planner.build_problem(manager, _request(proposal, kept, bonus), rng)
    solution, report = await hass.async_add_executor_job(_search, problem, rng)
    for index, stay in problem.forgot.items():
        # everything was shown there: from the beginning
        slot = problem.slots[index]
        proposal.seen[(slot.date.isoformat(), slot.meal)] = stay
    picks: dict[SlotKey, Pick] = {}
    for index, slot in enumerate(problem.slots):
        source = solution.links.get(index)
        dish = solution.dishes[index if source is None else source]
        if dish < 0:
            continue
        key = (slot.date.isoformat(), slot.meal)
        link = None
        if source is not None:
            cook = problem.slots[source]
            link = (cook.date.isoformat(), cook.meal)
        pick = Pick(problem.dishes[dish].id, source=link)
        old = kept.get(key)
        if old is not None and old.recipe_id == pick.recipe_id and old.source == link:
            pick.locked, pick.servings, pick.ai = old.locked, old.servings, old.ai
            pick.own = old.own
        picks[key] = pick
    proposal.picks = picks
    proposal.problem, proposal.solution, proposal.report = problem, solution, report
    proposal.cheapest = await _async_cheapest(hass, manager, proposal)


# ----------------------------------------------------------------------
# What is shown
# ----------------------------------------------------------------------


def _entries(manager: EssensplanerManager, proposal: Proposal) -> list[dict[str, Any]]:
    """The proposal as rows for manager.apply_plan(), in the order of the days. A day
    without cooking that got nothing eats the leftovers of a cooking day before that is
    planned already ("auto")."""
    from .occasions import occasion_meals

    rows: list[dict[str, Any]] = []
    free: list[dict[str, Any]] = []
    servings = proposal.options["servings"] or manager.default_servings
    for offset in range(proposal.days):
        iso = (proposal.start + timedelta(days=offset)).isoformat()
        for meal in sorted(proposal.options["meals"], key=manager._meal_rank):
            pick = proposal.picks.get((iso, meal))
            row: dict[str, Any] = {"date": iso, "meal": meal}
            if pick is None:
                if (iso, meal) not in proposal.empty:
                    rows.append(row)
                    free.append(row)
                continue
            row["servings"] = pick.servings or servings
            if (portion := _portion(proposal, pick)) is not None:
                row |= {"from_stock": portion.portion, "title": portion.name}
                rows.append(row)
                continue
            recipe = _recipe(manager, proposal, pick.recipe_id)
            row["recipe_id"] = pick.recipe_id
            row["title"] = recipe["name"] if recipe else ""
            if pick.own or (pick.source in proposal.picks and proposal.picks[pick.source].own):
                row["own"] = True
            if pick.source is not None:
                row["leftover_of"] = {"date": pick.source[0], "meal": pick.source[1]}
            rows.append(row)
    planned = {(row["date"], row["meal"]): _meal(row) for row in rows if "servings" in row}
    with manager.plan_with(planned, list(proposal.drafts.values())):
        for row in free:
            # one after the other: a meal is warmed up once
            day, meal = date.fromisoformat(row["date"]), row["meal"]
            if (
                manager.cooks_on(day, meal)
                or manager.meal_over(day, meal)
                or meal in manager.plan.get(row["date"], {})
                or meal in occasion_meals(manager, day)
                or (rest := manager._auto_leftover(day, meal, proposal.options["servings"])) is None
            ):
                continue
            manager.plan.setdefault(row["date"], {})[meal] = rest
            row |= {k: rest[k] for k in ("recipe_id", "title", "servings", "leftover_of")}
            row["auto"] = True
    return [row for row in rows if "servings" in row]


def _meal(row: dict[str, Any]) -> dict[str, Any]:
    """A row of _entries() as a plan entry (for manager.purchase())."""
    return {k: v for k, v in row.items() if k not in ("date", "meal", "own", "auto")}


def _portion(proposal: Proposal, pick: Pick) -> planner.Dish | None:
    """The cooked portions of the stock a pick eats (None: a dish that is cooked)."""
    if not pick.recipe_id.startswith(planner.PORTION_ID) or proposal.problem is None:
        return None
    return next((d for d in proposal.problem.dishes if d.id == pick.recipe_id), None)


def _weekday(day: date) -> str:
    return WEEKDAY_NAMES[day.weekday()]


def _until(day: date | None, today: date) -> str:
    """ "bis Do", "bis 14.11.", "seit gestern über" for the food that has to go."""
    if day is None:
        return ""
    days = (day - today).days
    if days < 0:
        return "schon drüber"
    if days == 0:
        return "bis heute"
    if days == 1:
        return "bis morgen"
    if days < 7:
        return f"bis {_weekday(day)[:2]}"
    return f"bis {day.day:02d}.{day.month:02d}."


def _names(names: list[str], limit: int = 2) -> str:
    names = list(dict.fromkeys(names))
    text = ", ".join(names[:limit])
    return f"{text} …" if len(names) > limit else text


def _estimated(manager: EssensplanerManager, lot: planner.Lot) -> bool:
    """The date is a guess (nobody entered one)."""
    if lot.item_id is None:
        return True
    return not any(i["id"] == lot.item_id and i.get("best_before") for i in manager.inventory)


def _reasons(
    manager: EssensplanerManager,
    proposal: Proposal,
    row: planner.Row,
    recipe: dict[str, Any],
    know: bool,
) -> list[str]:
    """Why this dish on this day, the most important first."""
    from .season import season_weight, taste_reasons

    problem = proposal.problem
    assert problem is not None
    slot = problem.slots[row.slot]
    today = manager.today()
    reasons: list[str] = []
    for index in row.rescues[:2]:
        lot = problem.lots[index]
        if _estimated(manager, lot) or (lot.end is not None and lot.end < slot.date):
            # (eggs a few days after their date: the date would only confuse)
            reasons.append(f"⏳ {lot.name} bald aufbrauchen")
        else:
            reasons.append(f"⏳ {lot.name} aufbrauchen ({_until(lot.end, today)})")
    if row.stock:
        names = [problem.lots[i].name for i in row.stock]
        reasons.append(f"🏠 Aus dem Vorrat: {_names(names)}")
    for thing, other in row.shares[:1]:
        day = _weekday(problem.slots[other].date)
        reasons.append(f"♻️ Teilt sich die Packung {problem.things[thing].name} mit {day}")
    if know and not recipe.get("last_cooked") and not recipe.get("trial"):
        reasons.append("✨ Neu für euch")
    motto = proposal.options["motto"]
    if motto and planner.matches_motto(recipe, motto):
        emoji, label = planner.MOTTOS[motto]
        reasons.append(f"{emoji} {label}")
    reasons.extend(
        taste_reasons(
            manager,
            recipe,
            slot.date,
            problem.servings,
            season_weight(manager, proposal.options["strategy"]) > 0,
        )
    )
    if slow := manager.time_reason(recipe, slot.date, slot.meal):
        reasons = [*reasons[: REASONS_MAX - 1], slow]
    return reasons[:REASONS_MAX]


def _row(
    manager: EssensplanerManager, proposal: Proposal, day: date, meal: str, covered: set[str]
) -> dict[str, Any]:
    """What is known without the proposal: the meal and why nothing is proposed for it."""
    iso = day.isoformat()
    row: dict[str, Any] = {
        "date": iso,
        "weekday": _weekday(day),
        "meal": meal,
        "meal_label": MEAL_LABELS[meal],
        "state": NONE,
        "title": "",
        "reasons": [],
    }
    if (entry := manager.plan.get(iso, {}).get(meal)) is not None:
        found = manager.entry_view(day, meal, entry)
        row.update(state=FIXED, title=found["title"], recipe_id=found["recipe_id"])
    elif meal in covered:
        row["state"] = OCCASION
    elif manager.meal_over(day, meal):
        row["state"] = OVER
    elif (iso, meal) in proposal.empty:
        row["state"] = FREE
    elif not manager.cooks_on(day, meal):
        row["state"] = NO_COOKING
    return row


def _pair_hints(
    manager: EssensplanerManager, proposal: Proposal, rows: list[dict[str, Any]]
) -> None:
    """ "🥔 Koch gleich mehr Kartoffeln für Donnerstag (Bratkartoffeln)": what a dish leaves
    over that one of the next two days needs."""
    cooked = []
    for row in rows:
        if row["state"] not in (NEW, FIXED) or row.get("leftover_of") or row.get("from_stock"):
            continue
        if (recipe := _recipe(manager, proposal, row.get("recipe_id") or "")) is not None:
            cooked.append((date.fromisoformat(row["date"]), recipe, row))
    for day, recipe, row in cooked:
        if row["state"] != NEW:
            continue
        for later, other, _other_row in cooked:
            if not 1 <= (later - day).days <= leftovers.KITCHEN_DAYS:
                continue
            if hint := leftovers.pair_hint(recipe, other, _weekday(later)):
                row["reasons"] = [hint, *row["reasons"][: REASONS_MAX - 1]]
                break


def view(manager: EssensplanerManager, proposal: Proposal) -> dict[str, Any]:
    """The proposal for the panel."""
    from .manager import leftover_title
    from .occasions import occasion_cost, occasion_meals, occasions_on

    problem, report = proposal.problem, proposal.report
    assert problem is not None and report is not None
    today = manager.today()
    know = planner.new_dishes_count(manager)
    numbers = {
        (problem.slots[r.slot].date.isoformat(), problem.slots[r.slot].meal): r for r in report.rows
    }
    meals = sorted(proposal.options["meals"], key=manager._meal_rank)
    cooks_for: dict[SlotKey, list[str]] = {}
    for key, pick in proposal.picks.items():
        if pick.source is not None:
            cooks_for.setdefault(pick.source, []).append(_weekday(date.fromisoformat(key[0])))
    rows: list[dict[str, Any]] = []
    overlay: dict[SlotKey, dict[str, Any] | None] = {}
    proposal.rows = _entries(manager, proposal)
    entries = {(r["date"], r["meal"]): r for r in proposal.rows}
    occasions_total = 0.0
    for offset in range(proposal.days):
        day = proposal.start + timedelta(days=offset)
        iso = day.isoformat()
        covered = occasion_meals(manager, day)
        occasions = occasions_on(manager, day)
        occasions_total += sum(occasion_cost(manager, o)["total"] for o in occasions)
        for meal in meals:
            key = (iso, meal)
            row = _row(manager, proposal, day, meal, covered)
            if row["state"] == OCCASION and occasions:
                row["title"] = occasions[0]["title"]
            pick = proposal.picks.get(key)
            entry = entries.get(key)
            if entry is not None and entry.get("auto") and row["state"] == NO_COOKING:
                overlay[key] = _meal(entry)
                link = entry["leftover_of"]
                source = date.fromisoformat(link["date"])
                row.update(
                    state=NEW,
                    title=leftover_title(day, source, link["meal"], entry["title"]),
                    leftover_of={**link, "weekday": _weekday(source)},
                    auto=True,
                )
            elif pick is not None and entry is not None and row["state"] in (NONE, NO_COOKING):
                recipe = _recipe(manager, proposal, pick.recipe_id) or {}
                number = numbers.get(key)
                overlay[key] = _meal(entry)
                row.update(
                    state=NEW,
                    title=recipe.get("name") or "",
                    recipe_id=pick.recipe_id,
                    image=recipe.get("image") or None,
                    minutes=recipe.get("total_time") or None,
                    servings=entry["servings"],
                    locked=pick.locked,
                    trial=bool(recipe.get("trial")),
                    check=(recipe.get("trial") or {}).get("check"),
                    invented=_invented(recipe),
                    leftover_of=None,
                    cooks_for=cooks_for.get(key, []),
                    extra=number.extra if number else None,
                    # 1.11: home: nothing has to be bought for it; no_price: what has to
                    # be and has no price on the list (filled below)
                    home=number is not None and not number.buys,
                    no_price=[],
                    new=know and not recipe.get("last_cooked"),
                )
                if (portion := _portion(proposal, pick)) is not None:
                    shown = leftovers.stock_view(manager, day, entry) or {}
                    row.update(
                        title=portion.name,
                        recipe_id=None,
                        from_stock=portion.portion,
                        reasons=[
                            leftovers.STOCK_REASON,
                            *([shown["hint"]] if shown.get("hint") else []),
                        ],
                        extra=0.0,
                        home=True,
                        new=False,
                    )
                elif pick.source is not None:
                    source = date.fromisoformat(pick.source[0])
                    row["leftover_of"] = {
                        "date": pick.source[0],
                        "meal": pick.source[1],
                        "weekday": _weekday(source),
                    }
                elif number is not None:
                    row["reasons"] = _reasons(manager, proposal, number, recipe, know)
                    if pick.ai is not None:
                        row["reasons"].insert(0, f"🤖 {pick.ai}" if pick.ai else "🤖 KI")
            rows.append(row)
    _pair_hints(manager, proposal, rows)
    wish = planner.meat_wish(manager, proposal.options["meat"], proposal.options["motto"])
    bill = manager.purchase(
        proposal.start,
        proposal.days,
        overlay,
        include_occasions=False,
        drafts=list(proposal.drafts.values()),
    )
    till = bill["total_price"]
    unpriced = {
        i["key"] for i in bill["list"] if i.get("price") is None and i.get("status") != "completed"
    }
    # two articles of one name (1.11): only the one without a price
    twice = {i["key"] for i in bill["list"] if i.get("price") is not None} & unpriced
    for row in rows:
        number = numbers.get((row["date"], row["meal"]))
        if row["state"] == NEW and number is not None and number.source is None:
            things = [problem.things[i] for i in number.buys]
            row["no_price"] = list(
                dict.fromkeys(
                    t.name
                    for t in things
                    if t.key in unpriced and (t.price is None or t.key not in twice)
                )
            )
    end = proposal.start + timedelta(days=proposal.days - 1)
    with manager.plan_with(overlay, list(proposal.drafts.values())):
        allowance = planner.allowance(manager, proposal.start, end, bill["list"])
    # what is ticked off already: part of the list, but the money of another week (it is
    # still there from the last shopping) is not part of this budget
    ticked = [i for i in bill["list"] if i["status"] == "completed" and i.get("price")]
    first = proposal.start - timedelta(days=proposal.start.weekday())
    elsewhere = sum(
        money
        for item in ticked
        for week, money in manager.booked(item).items()
        if not first.isoformat() <= week <= end.isoformat()
    )
    cost = till - elsewhere
    cheapest = proposal.cheapest
    if cheapest is not None:
        # (the search takes what is in the stock from there, the list still shows it)
        cheapest += sum(i["price"] for i in ticked if i.get("stocked")) - elsewhere
        cheapest = round(min(cheapest, cost), 2)
    new = [r for r in rows if r["state"] == NEW]
    result: dict[str, Any] = {
        "id": proposal.id,
        "start": proposal.start.isoformat(),
        "end": end.isoformat(),
        "days": proposal.days,
        "starts_tomorrow": proposal.moved,
        "options": dict(proposal.options),
        "mottos": [
            {"id": motto, "emoji": emoji, "label": label}
            for motto, (emoji, label) in planner.MOTTOS.items()
        ],
        "rows": rows,
        "count": len(new),
        # what the shopping for these days costs (the sum of the list made from it), what
        # of it is ticked off already, and what of it stays on the shelf
        "till": till,
        "ticked": round(sum(i["price"] for i in ticked), 2),
        "kept": round(min(report.kept, till), 2),
        "no_price": len(unpriced),  # things on the list nobody knows a price of (1.11)
        "occasions_total": round(occasions_total, 2),
        "allowance": allowance,
        "over_budget": bool(allowance is not None and cost > allowance + 0.005),
        "budget_note": _budget_note(
            cheapest,
            cost,
            allowance,
            len(new),
            proposal.options["strategy"] == STRATEGY_CHEAP,
            wish != MEAT_ANY and proposal.less_meat,
        ),
        "cheapest": cheapest,
        **_food(manager, proposal, today),
        "meat": None if wish == MEAT_ANY else _with_meat(manager, proposal, rows),
        "relaxed": [
            _RELAXED[name][min(count, 2) - 1].format(n=count)
            for name, count in report.relaxed.items()
            if name in _RELAXED and count > 0
        ],
        "ai": proposal.ai,
        "reason": None,
    }
    if not new:
        if any(r["state"] in (NONE, NO_COOKING) for r in rows):
            result["reason"] = "no_recipes" if not manager.recipes else "no_match"
            if all(r["state"] != NONE for r in rows):
                result["reason"] = "no_cooking"
        elif rows and all(r["state"] == OVER for r in rows):
            result["reason"] = "over"
        elif not any(r["state"] == FREE for r in rows):
            result["reason"] = "all_planned"
    return result


def _with_meat(
    manager: EssensplanerManager, proposal: Proposal, rows: list[dict[str, Any]]
) -> dict[str, int]:
    """How many of the main meals (with a known dish) have meat – leftovers and cooked
    portions, too: {count, of}."""
    found: list[bool] = []
    for row in rows:
        if row["meal"] not in planner.MAIN_MEALS or row["state"] not in (NEW, FIXED):
            continue
        key = (row["date"], row["meal"])
        pick = proposal.picks.get(key)
        if pick is not None and (portion := _portion(proposal, pick)) is not None:
            found.append(portion.with_meat)
            continue
        entry = next((r for r in proposal.rows if (r["date"], r["meal"]) == key), row)
        if (recipe := _recipe(manager, proposal, entry.get("recipe_id") or "")) is not None:
            found.append(has_meat(recipe))
    return {"count": sum(found), "of": len(found)}


def _budget_note(
    cheapest: float | None,
    till: float,
    allowance: float | None,
    count: int,
    cheap: bool = False,
    meat: bool = False,
) -> str | None:
    """Does the budget last – and if not, could it? cheap: the days are planned cheaply
    already (food that has to go still comes first); meat: the cheapest ones have less."""
    from .pricing import format_eur

    if allowance is None or till <= allowance + 0.005 or not count:
        return None
    meals = "Mahlzeit" if count == 1 else "Mahlzeiten"
    over = f"{format_eur(till - allowance)} über dem Budget für diese Tage."
    if cheapest is None:
        return over
    if cheapest > allowance:
        return (
            f"{format_eur(allowance)} reichen für diese Tage nicht: Die günstigste Planung "
            f"mit {count} {meals} liegt bei etwa {format_eur(cheapest)}."
        )
    if cheap:
        return (
            f"{over} Ab etwa {format_eur(cheapest)} ginge es auch – dann bleibt mehr übrig oder "
            f"es gibt weniger Abwechslung{' und Fleisch' if meat else ''}."
        )
    less = ", dann mit weniger Fleisch" if meat else ""
    return f"{over} Günstiger geht es ab etwa {format_eur(cheapest)}{less}."


def _food(manager: EssensplanerManager, proposal: Proposal, today: date) -> dict[str, Any]:
    """The food that has to go: what the week uses in time and what it does not."""
    problem, report = proposal.problem, proposal.report
    assert problem is not None and report is not None

    def item(index: int) -> dict[str, Any]:
        lot = problem.lots[index]
        return {
            "item_id": lot.item_id,
            "name": lot.name,
            "until": lot.end.isoformat() if lot.end else None,
            "label": "" if _estimated(manager, lot) else _until(lot.end, today),
        }

    # cooked portions in the fridge are food that has to go, too
    eaten = {p.portion for pick in proposal.picks.values() if (p := _portion(proposal, pick))}
    rescued, left = [item(i) for i in report.saved], [item(i) for i in report.left]
    last = (proposal.start + timedelta(days=proposal.days)).isoformat()
    for row in leftovers.plannable(manager, proposal.start):
        if row["until"] is None or row["until"] > last:
            continue
        end = date.fromisoformat(row["until"])
        portions = format_amount(row["portions"], leftovers.UNIT)
        (rescued if row["item_id"] in eaten else left).append(
            {
                "item_id": row["item_id"],
                "name": f"{portions} {row['title']}",
                "until": row["until"],
                "label": _until(end, today),
                "portions": row["portions"],
            }
        )
    return {"rescued": rescued, "left": left}
