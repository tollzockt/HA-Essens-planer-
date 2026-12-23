"""Recipes on trial ("Rezepte auf Probe", 1.9.0): dishes the AI invented (ai_recipes.py) or
the rules varied (variants.py) that nobody has cooked yet.

They live in manager.trial_recipes, apart from the recipe book: a list, a search, a
suggestion, the export or the AI never sees them. A planned trial works like any other
dish, because everything that looks up a recipe BY ID asks manager.recipe() – the plan, the
shopping list, costs, the stock, the calendar, "Wie koche ich …".

A trial is a normal recipe (manager._build_recipe()) with "trial": {origin: "ai" |
"variant", created: ISO date, base_id, base_name, reason, check?}. After it was eaten the
panel asks "Ins Rezeptbuch?" (trial_questions()): 👍 keep_trial() moves it into the book with
the same id, 👎 drop_trial() removes it. The daily prune_trials() clears what nobody planned.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import ALL_MEALS, DOMAIN
from .ingredients import fold, normalize_ingredient

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

ORIGIN_AI = "ai"
ORIGIN_VARIANT = "variant"
ORIGINS = (ORIGIN_AI, ORIGIN_VARIANT)

# a trial goes this many days after it was made or last planned …
KEEP_DAYS = 30
# … unless a meal of the last days still shows it
PLAN_DAYS = 14
MAX_TRIALS = 60
REASON_MAX = 140
CHECK_MAX = 180
KEPT_SUFFIX = "Variante"


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def trial_info(
    origin: str,
    created: date,
    base: dict[str, Any] | None = None,
    reason: str = "",
    check: str = "",
) -> dict[str, Any]:
    """The "trial" field of a recipe on trial. base: the recipe it is a variant of; check: a
    hint to read before cooking ("⚠️ Bitte Zutaten auf Allergene prüfen")."""
    from .planner import family_id  # (a variant of a variant is one of the first dish)

    info: dict[str, Any] = {
        "origin": origin if origin in ORIGINS else ORIGIN_AI,
        "created": created.isoformat(),
        "base_id": family_id(base) if base else None,
        "base_name": base["name"] if base else None,
        "reason": _text(reason, REASON_MAX),
    }
    if check:
        info["check"] = _text(check, CHECK_MAX)
    return info


def stored_recipes(data: Any, book: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """(id, recipe) of recipes stored apart from the book (on trial, waiting for approval):
    without broken ones and without ids the book has."""
    for rid, raw in data.items() if isinstance(data, dict) else ():
        if not isinstance(raw, dict) or not isinstance(rid, str) or not rid or rid in book:
            continue
        name = raw.get("name")
        lines = raw.get("ingredients")
        if not isinstance(name, str) or not name.strip() or not isinstance(lines, list):
            continue
        texts = {
            field: [str(text) for text in raw.get(field) or []]
            if isinstance(raw.get(field) or [], list)
            else []
            for field in ("steps", "tags")
        }
        found = [normalize_ingredient(line) for line in lines if line]
        yield rid, {**raw, "id": rid, "ingredients": found, **texts}


def load(data: Any, book: dict[str, Any], today: date) -> dict[str, dict[str, Any]]:
    """The stored trials (missing or broken ones are left out; an id of the book stays
    there)."""
    result: dict[str, dict[str, Any]] = {}
    for rid, recipe in stored_recipes(data, book):
        trial = recipe.get("trial") if isinstance(recipe.get("trial"), dict) else {}
        info = trial_info(
            str(trial.get("origin") or ""),
            _day(trial.get("created")) or today,
            reason=str(trial.get("reason") or ""),
            check=str(trial.get("check") or ""),
        )
        for key in ("base_id", "base_name"):
            if isinstance(trial.get(key), str) and trial[key]:
                info[key] = trial[key]
        result[rid] = {**recipe, "trial": info}
    return result


class TrialsMixin:
    """The recipes on trial of the manager."""

    recipes: dict[str, dict[str, Any]]
    trial_recipes: dict[str, dict[str, Any]]

    # ------------------------------------------------------------------
    # Lookups
    # ------------------------------------------------------------------

    def recipe(self, recipe_id: str | None) -> dict[str, Any] | None:
        """The recipe with an id: of the recipe book, else one on trial. For everything that
        is planned, bought, cooked or shown; what edits or lists the book uses recipes."""
        if not recipe_id:
            return None
        found = self.recipes.get(recipe_id)
        return found if found is not None else self.trial_recipes.get(recipe_id)

    def find_recipe(
        self: EssensplanerManager, query: str | None, trials: bool = True
    ) -> dict[str, Any] | None:
        """Find the best matching recipe for a (spoken) name: in the book, then among the
        recipes on trial – a trial called exactly like that comes before a dish of the book
        that only sounds like it. trials False: only the book (edit, delete, export)."""
        if trials and query and self.trial_recipes:
            if query not in self.recipes and query in self.trial_recipes:
                return self.trial_recipes[query]
            if self.get_recipe_by_name(query) is None:
                key = fold(query)
                for trial in self.trial_recipes.values():
                    if key and fold(trial["name"]) == key:
                        return trial
        if self.waiting_named(query) is not None:
            return None  # it waits for approval (1.11.0): no dish that only sounds like it
        found = self._match_recipe_name(query, self.recipes)
        if found is None and trials and self.trial_recipes:
            found = self._match_recipe_name(query, self.trial_recipes)
        return found

    def trial_uses(self: EssensplanerManager) -> dict[str, list[tuple[date, str, dict[str, Any]]]]:
        """The plan entries with a trial (as the dish or an extra) in the order of their
        days: {recipe id: [(day, meal, entry)]}."""
        found: dict[str, list[tuple[date, str, dict[str, Any]]]] = {}
        if not self.trial_recipes:
            return found
        rank = {meal: n for n, meal in enumerate(ALL_MEALS)}
        for key in sorted(self.plan):
            if (day := _day(key)) is None:
                continue
            for meal, entry in sorted(self.plan[key].items(), key=lambda m: rank.get(m[0], 9)):
                ids = {entry.get("recipe_id")}
                ids |= {x.get("recipe_id") for x in entry.get("extras") or []}
                for rid in ids & self.trial_recipes.keys():
                    found.setdefault(rid, []).append((day, meal, entry))
        return found

    # ------------------------------------------------------------------
    # Add, keep, drop
    # ------------------------------------------------------------------

    def add_trial(
        self: EssensplanerManager,
        recipe_or_data: dict[str, Any],
        origin: str | None = None,
        base_id: str | None = None,
        reason: str = "",
        notify: bool = True,
    ) -> dict[str, Any]:
        """Store a recipe on trial: a draft of ai_recipes.async_invent() / variants.propose()
        (keeps its id and its "trial" field; stored twice it is the same one) or the data of
        a recipe. origin "ai" | "variant" (default: the draft's); base_id: the recipe it is a
        variant of. A name of the book or of another trial is fine. notify False: the caller
        tells about the change (a whole week at once)."""
        given = recipe_or_data.get("trial")
        given = given if isinstance(given, dict) else {}
        rid = recipe_or_data.get("id")
        if given and rid:
            if (known := self.recipe(rid)) is not None:
                return known
            recipe = {k: v for k, v in recipe_or_data.items() if k != "trial"}
        else:
            recipe = self._build_recipe(
                {k: v for k, v in recipe_or_data.items() if k not in ("id", "trial")}
            )
        base = self.recipe(base_id or given.get("base_id"))
        info = trial_info(
            origin or str(given.get("origin") or ORIGIN_AI),
            _day(given.get("created")) or self.today(),
            base,
            reason or str(given.get("reason") or ""),
            str(given.get("check") or ""),
        )
        if base is None and given.get("base_name"):
            info["base_id"], info["base_name"] = given.get("base_id"), given["base_name"]
        recipe["trial"] = info
        self.trial_recipes[recipe["id"]] = recipe
        self._limit_trials(keep={recipe["id"]})
        if notify:
            self._changed("trial_added")
        return recipe

    def _require_trial(self: EssensplanerManager, recipe_id: str) -> dict[str, Any]:
        from .manager import _error  # the manager imports this module

        recipe = self.trial_recipes.get(recipe_id)
        if recipe is None:
            raise _error("recipe_not_found", name=recipe_id)
        return recipe

    def keep_trial(self: EssensplanerManager, recipe_id: str) -> dict[str, Any]:
        """ "👍 Ins Rezeptbuch": the trial becomes a recipe of the book with the same id (the
        plan keeps it). A name the book has already gets "(Variante)", "(Variante 2)" …
        A variant remembers the dish it comes from ("variant_of": its id)."""
        if recipe_id not in self.trial_recipes and (known := self.recipes.get(recipe_id)):
            return known  # pressed twice
        trial = self._require_trial(recipe_id)
        recipe = {k: v for k, v in trial.items() if k != "trial"}
        if base_id := trial["trial"].get("base_id"):
            recipe["variant_of"] = base_id
        name, number = recipe["name"], 1
        while self.get_recipe_by_name(recipe["name"]) is not None:
            suffix = KEPT_SUFFIX if number == 1 else f"{KEPT_SUFFIX} {number}"
            recipe["name"] = f"{name} ({suffix})"
            number += 1
        recipe["updated"] = dt_util.utcnow().isoformat()
        for _day_of, _meal, entry in self.trial_uses().get(recipe_id, ()):
            if entry.get("recipe_id") == recipe_id:
                entry["title"] = recipe["name"]
        del self.trial_recipes[recipe_id]
        self.recipes[recipe_id] = recipe
        self._changed("recipe_added")
        return recipe

    def drop_trial(self: EssensplanerManager, recipe_id: str) -> dict[str, Any]:
        """ "👎": the trial goes. Meals keep its name as text (like delete_recipe()), the
        coming ones need another dish: {recipe_id, name, upcoming: how many meals from today
        on that are not cooked had it}."""
        recipe = self._require_trial(recipe_id)
        now = dt_util.now()
        upcoming = sum(
            1
            for day, meal, entry in self.trial_uses().get(recipe_id, ())
            if not entry.get("cooked") and not self.meal_over(day, meal, now)
        )
        self._forget_trials([recipe_id])
        self._changed("recipe_deleted")  # leftovers and offers of its meals, too
        return {"recipe_id": recipe_id, "name": recipe["name"], "upcoming": upcoming}

    def _forget_trials(self: EssensplanerManager, ids: list[str]) -> None:
        """Remove trials; plan entries keep their title as free text."""
        gone = set(ids)
        for rid in gone:
            self.trial_recipes.pop(rid, None)
        for meals in self.plan.values():
            for entry in meals.values():
                if entry.get("recipe_id") in gone:
                    entry["recipe_id"] = None

    # ------------------------------------------------------------------
    # The question after the meal, cleaning up
    # ------------------------------------------------------------------

    def trial_questions(self: EssensplanerManager) -> list[dict[str, Any]]:
        """The trials that were eaten and not answered yet ("Ins Rezeptbuch? 👍 / 👎"), the
        last meal first: [{id, name, origin, date, meal, base_name}]. Eaten: planned on a
        past day or cooked – not when somebody said it was not cooked. meal is None for a
        trial that was cooked without being planned."""
        today = self.today()
        uses = self.trial_uses()
        found: list[dict[str, Any]] = []
        for rid, recipe in self.trial_recipes.items():
            when: tuple[date, str | None] | None = None
            for day, meal, entry in uses.get(rid, ()):
                if not entry.get("not_cooked") and (day < today or entry.get("cooked")):
                    when = (day, meal)
            if when is None and (cooked := _day(recipe.get("last_cooked"))) is not None:
                when = (cooked, None)
            if when is None:
                continue
            found.append(
                {
                    "id": rid,
                    "name": recipe["name"],
                    "origin": recipe["trial"]["origin"],
                    "date": when[0].isoformat(),
                    "meal": when[1],
                    "base_name": recipe["trial"].get("base_name"),
                }
            )
        found.sort(key=lambda q: fold(q["name"]))
        found.sort(key=lambda q: q["date"], reverse=True)
        return found

    def _trials_in_use(
        self: EssensplanerManager, uses: dict[str, list[tuple[date, str, dict[str, Any]]]]
    ) -> set[str]:
        """The trials that must stay: planned from two weeks ago on, a dish of a coming
        occasion, cooked portions in the stock."""
        from .occasions import occasion_date

        today = self.today()
        used = {
            str(item["dish"].get("recipe_id"))
            for item in self.inventory
            if isinstance(item.get("dish"), dict)
        }
        for occasion in self.occasions.values():
            if occasion_date(occasion) >= today:
                used |= {str(i.get("recipe_id")) for i in occasion.get("items") or []}
        first = today - timedelta(days=PLAN_DAYS)
        used |= {rid for rid, found in uses.items() if found[-1][0] >= first}
        return used & set(self.trial_recipes)

    @staticmethod
    def _last_use(
        recipe: dict[str, Any], uses: dict[str, list[tuple[date, str, dict[str, Any]]]]
    ) -> date:
        """The day a trial was made, last planned or cooked."""
        days = [
            _day(recipe["trial"].get("created")),
            _day(recipe.get("last_cooked")),
            *(day for day, _meal, _entry in uses.get(recipe["id"], ())[-1:]),
        ]
        return max((day for day in days if day is not None), default=date.min)

    def _limit_trials(self: EssensplanerManager, keep: set[str]) -> list[str]:
        """At most MAX_TRIALS: the oldest that are not in use go (returns their ids)."""
        over = len(self.trial_recipes) - MAX_TRIALS
        if over <= 0:
            return []
        uses = self.trial_uses()
        keep = keep | self._trials_in_use(uses)
        free = [r for rid, r in self.trial_recipes.items() if rid not in keep]
        free.sort(key=lambda r: (self._last_use(r, uses), str(r.get("created") or "")))
        gone = [r["id"] for r in free[:over]]
        self._forget_trials(gone)
        return gone

    def prune_trials(self: EssensplanerManager) -> int:
        """Every day (new_day()): trials nobody planned or cooked for KEEP_DAYS go – never
        one that is still in use –, and what is over MAX_TRIALS. Returns how many went."""
        if not self.trial_recipes:
            return 0
        limit = self.today() - timedelta(days=KEEP_DAYS)
        uses = self.trial_uses()
        used = self._trials_in_use(uses)
        old = [
            rid
            for rid, recipe in self.trial_recipes.items()
            if rid not in used and self._last_use(recipe, uses) < limit
        ]
        self._forget_trials(old)
        count = len(old) + len(self._limit_trials(keep=set()))
        if count:
            _LOGGER.debug("Removed %d recipes on trial", count)
            self._changed("recipe_deleted")
        return count


# ----------------------------------------------------------------------
# Websocket (every signed-in user, like planning a meal)
# ----------------------------------------------------------------------
# "id" of a message is the websocket's own message number: recipes are recipe_id


def _ws_error(
    connection: websocket_api.ActiveConnection, msg: dict[str, Any], err: HomeAssistantError
) -> None:
    from .manager import error_message

    code = getattr(err, "translation_key", None) or "trial_failed"
    connection.send_error(msg["id"], code, error_message(err))


def _ws_manager(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> Any:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        connection.send_error(msg["id"], "not_loaded", "Essensplaner ist nicht eingerichtet")
        return None
    return entries[0].runtime_data


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/trial_keep", vol.Required("recipe_id"): str}
)
@callback
def ws_trial_keep(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """ "👍 Ins Rezeptbuch": {recipe} (its name may have got "(Variante)"). Error
    recipe_not_found."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        recipe = manager.keep_trial(msg["recipe_id"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"recipe": recipe})


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/trial_drop", vol.Required("recipe_id"): str}
)
@callback
def ws_trial_drop(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """ "👎": {recipe_id, name, upcoming (planned meals that need another dish now)}. Error
    recipe_not_found."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    try:
        result = manager.drop_trial(msg["recipe_id"])
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/recipe_invent",
        vol.Optional("count", default=2): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
        vol.Optional("motto"): vol.Any(None, vol.All(str, vol.Length(max=200))),
        vol.Optional("start"): vol.Any(None, str),
        vol.Optional("days", default=7): vol.All(vol.Coerce(int), vol.Range(min=1, max=31)),
        vol.Optional("meals"): vol.Any(None, [vol.In(ALL_MEALS)]),
    }
)
@websocket_api.async_response
async def ws_recipe_invent(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """ "🤖 Rezepte erfinden": the AI invents dishes for these days; they are stored on trial.
    {recipes} – empty when none of them fits the household. Errors ai_*, invalid_date."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    from .ai_recipes import async_invent
    from .dates import DateParseError, parse_date
    from .manager import _error

    try:
        start = manager.today()
        if msg.get("start"):
            try:
                start = parse_date(msg["start"], start)[0]
            except DateParseError as err:
                raise _error("invalid_date", date=msg["start"]) from err
        drafts = await async_invent(
            hass,
            manager,
            start,
            msg["days"],
            msg.get("meals") or [manager.default_meal],
            count=msg["count"],
            motto=msg.get("motto"),
        )
        recipes = [] if manager.unloaded else [manager.add_trial(draft) for draft in drafts]
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"recipes": recipes})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/recipe_variant",
        vol.Required("recipe_id"): str,
        vol.Optional("wish"): vol.Any(None, vol.All(str, vol.Length(max=200))),
    }
)
@websocket_api.async_response
async def ws_recipe_variant(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """ "🤖 Variante" of a recipe (wish: "ohne Fleisch", "schneller"), stored on trial:
    {recipe}. Errors ai_*, ai_recipe_unfit, recipe_not_found."""
    if (manager := _ws_manager(hass, connection, msg)) is None:
        return
    from .variants import async_variant

    try:
        recipe = await async_variant(hass, manager, msg["recipe_id"], msg.get("wish"))
    except HomeAssistantError as err:
        _ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], {"recipe": recipe})


@callback
def async_setup_trials_websocket(hass: HomeAssistant) -> None:
    """Register the websocket commands of the recipes on trial."""
    for command in (ws_trial_keep, ws_trial_drop, ws_recipe_invent, ws_recipe_variant):
        websocket_api.async_register_command(hass, command)
