"""People at the table (1.5.1): everybody has an own taste.

Every active Home Assistant user is a person (id = user id, name = user name); admins add
people without login ("Oma") and remove them again. A person has dislikes, favourite
dishes and foods, liked flavours and cuisines, a diet, allergies and "isst mit".

The household settings (⚙️ "Für alle") stay the base; profile.profile_from_options()
merges them with everybody who eats along (table_people()). The tastes are stored in the
manager's data file (key "people", {person id: taste}) – not in the options, so saving
never reloads the integration. Kitchen devices, cooking days, time limits and the budget
stay household settings.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import secrets
from typing import TYPE_CHECKING, Any

from homeassistant.auth import EVENT_USER_ADDED, EVENT_USER_REMOVED, EVENT_USER_UPDATED
from homeassistant.core import Event, callback

from .ingredients import fold
from .profile import (
    ALLERGEN_NAMES,
    ALLERGENS,
    CUISINE_NAMES,
    CUISINES,
    DIET_ALL,
    DIET_NAMES,
    DIETS,
    FLAVOR_NAMES,
    FLAVORS,
    Person,
    eats_meat,
)

if TYPE_CHECKING:
    from homeassistant.auth.models import User

    from .manager import EssensplanerManager

MANUAL_PREFIX = "p_"
NAME_MAX = 40
WORD_MAX = 60
WORDS_MAX = 60
RECIPES_MAX = 300
PEOPLE_MAX = 30
CHANGE_PEOPLE = "people"


def _words(value: Any) -> list[str]:
    """A list of words ("Pilze, Oliven" or ["Pilze", "Oliven"]) without repeats."""
    if isinstance(value, str):
        value = value.replace(";", ",").replace("\n", ",").split(",")
    if not isinstance(value, (list, tuple)):
        return []
    seen: set[str] = set()
    result = []
    for item in value:
        text = " ".join(str(item or "").split())[:WORD_MAX]
        key = fold(text)
        if key and key not in seen:
            seen.add(key)
            result.append(text)
    return result[:WORDS_MAX]


def _choices(value: Any, allowed: list[str]) -> list[str]:
    picked = set(value) if isinstance(value, (list, tuple, set, frozenset)) else set()
    return [choice for choice in allowed if choice in picked]


def clean_person(raw: Mapping[str, Any]) -> dict[str, Any]:
    """A stored taste with every key (broken values: the defaults)."""
    diet = raw.get("diet")
    recipes = raw.get("favorite_recipes")
    person: dict[str, Any] = {
        "eats": raw.get("eats") is not False,
        "diet": diet if diet in DIETS else DIET_ALL,
        "allergies": _choices(raw.get("allergies"), ALLERGENS),
        "cuisines": _choices(raw.get("cuisines"), CUISINES),
        "flavors": _choices(raw.get("flavors"), FLAVORS),
        "dislikes": _words(raw.get("dislikes")),
        "favorites": _words(raw.get("favorites")),
        "favorite_recipes": list(
            dict.fromkeys(str(r) for r in recipes if isinstance(r, str) and r)
        )[:RECIPES_MAX]
        if isinstance(recipes, (list, tuple))
        else [],
    }
    if raw.get("manual"):
        person["manual"] = True
        person["name"] = " ".join(str(raw.get("name") or "").split())[:NAME_MAX]
    return person


def load_people(raw: Any) -> dict[str, dict[str, Any]]:
    """The stored people ({} for an install without people data)."""
    if not isinstance(raw, dict):
        return {}
    return {
        str(pid): clean_person(data) for pid, data in raw.items() if isinstance(data, dict) and pid
    }


def _has_taste(data: Mapping[str, Any]) -> bool:
    return bool(
        data.get("diet") not in (None, DIET_ALL)
        or data.get("allergies")
        or data.get("cuisines")
        or data.get("flavors")
        or data.get("dislikes")
        or data.get("favorites")
        or data.get("favorite_recipes")
    )


# --------------------------------------------------------------------------------------
# The Home Assistant users
# --------------------------------------------------------------------------------------
async def async_refresh_users(manager: EssensplanerManager) -> None:
    """Read the active, real Home Assistant users (no system users)."""
    users = await manager.hass.auth.async_get_users()
    found = {
        user.id: {"name": (user.name or "").strip() or "Benutzer", "admin": bool(user.is_admin)}
        for user in users
        if user.is_active and not user.system_generated
    }
    if found != manager.people_users:
        manager.people_users = found
        manager.people_rev += 1


@callback
def remember_user(manager: EssensplanerManager, user: User | None) -> None:
    """A signed-in user the list does not have yet (it follows the user events; this is
    for the one that was missed)."""
    if (
        user is None
        or user.id in manager.people_users
        or user.system_generated
        or not user.is_active
    ):
        return
    manager.people_users = {
        **manager.people_users,
        user.id: {"name": (user.name or "").strip() or "Benutzer", "admin": bool(user.is_admin)},
    }
    manager.people_rev += 1


async def async_setup_people(manager: EssensplanerManager) -> None:
    """Load the users and follow the user events (added, renamed, removed)."""
    await async_refresh_users(manager)
    hass = manager.hass

    async def refresh(event: Event) -> None:
        if manager.unloaded:
            return
        before = manager.people_rev
        await async_refresh_users(manager)
        user_id = event.data.get("user_id")
        removed = (
            event.event_type == EVENT_USER_REMOVED
            and manager.people.pop(str(user_id), None) is not None
        )
        if removed or manager.people_rev != before:
            people_changed(manager)

    on_unload = getattr(manager.entry, "async_on_unload", None)
    for event_type in (EVENT_USER_ADDED, EVENT_USER_UPDATED, EVENT_USER_REMOVED):
        remove = hass.bus.async_listen(event_type, refresh)
        if on_unload is not None:
            on_unload(remove)


@callback
def people_changed(manager: EssensplanerManager) -> None:
    """The people changed: new merged profile, save, update entities and the panel."""
    manager.people_rev += 1
    manager._changed(CHANGE_PEOPLE)


# --------------------------------------------------------------------------------------
# Who is there
# --------------------------------------------------------------------------------------
def persons(manager: EssensplanerManager) -> list[dict[str, Any]]:
    """Everybody: the Home Assistant users by name, then the people without login.
    [{id, name, login, admin, data}]"""
    result = [
        {
            "id": uid,
            "name": user["name"],
            "login": True,
            "admin": user["admin"],
            "data": manager.people.get(uid) or clean_person({}),
        }
        for uid, user in sorted(
            manager.people_users.items(), key=lambda kv: (fold(kv[1]["name"]), kv[0])
        )
    ]
    manual = [
        {
            "id": pid,
            "name": data.get("name") or "Gast",
            "login": False,
            "admin": False,
            "data": data,
        }
        for pid, data in manager.people.items()
        if data.get("manual") and pid not in manager.people_users
    ]
    result.extend(sorted(manual, key=lambda p: (fold(p["name"]), p["id"])))
    _short_names(result)
    return result


def _short_names(people: list[dict[str, Any]]) -> None:
    """ "short": the first name – the whole name when two people share it."""
    firsts = [p["name"].split()[0] if p["name"].split() else p["name"] for p in people]
    counts: dict[str, int] = {}
    for first in firsts:
        counts[fold(first)] = counts.get(fold(first), 0) + 1
    for person, first in zip(people, firsts, strict=True):
        person["short"] = first if counts[fold(first)] == 1 else person["name"]


def as_person(entry: Mapping[str, Any]) -> Person:
    """A persons() entry as the Person of the profile rules."""
    data = entry["data"]
    return Person(
        id=entry["id"],
        name=entry.get("short") or entry["name"],
        diet=data["diet"],
        allergies=frozenset(data["allergies"]),
        cuisines=frozenset(data["cuisines"]),
        flavors=frozenset(data["flavors"]),
        dislikes=tuple(data["dislikes"]),
        favorites=tuple(data["favorites"]),
        favorite_recipes=frozenset(data["favorite_recipes"]),
    )


def table_people(manager: EssensplanerManager) -> tuple[Person, ...]:
    """Who eats along and has a taste of their own (nobody: the household values alone,
    as before 1.5.1)."""
    if not manager.people:
        return ()
    return tuple(
        as_person(entry)
        for entry in persons(manager)
        if entry["data"]["eats"] and _has_taste(entry["data"])
    )


def person_summary(data: Mapping[str, Any]) -> str:
    """ "Vegetarisch · ⚠️ Gluten · mag nicht: Pilze, Oliven · ⭐ Lasagne" (empty: no taste
    yet)."""
    parts = []
    if data["diet"] != DIET_ALL:
        parts.append(DIET_NAMES[data["diet"]].split(" (")[0])
    if data["allergies"]:
        parts.append("⚠️ " + ", ".join(ALLERGEN_NAMES[a] for a in data["allergies"]))
    if data["dislikes"]:
        parts.append("mag nicht: " + _some(data["dislikes"]))
    if data["favorites"]:
        parts.append("⭐ " + _some(data["favorites"]))
    elif data["favorite_recipes"]:
        count = len(data["favorite_recipes"])
        parts.append(f"⭐ {count} Lieblingsrezept{'e' if count != 1 else ''}")
    if data["cuisines"]:
        parts.append("😋 " + _some([CUISINE_NAMES[c].split(" /")[0] for c in data["cuisines"]]))
    elif data["flavors"]:
        parts.append("😋 " + _some([FLAVOR_NAMES[f] for f in data["flavors"]]))
    return " · ".join(parts)


def _some(items: Iterable[str], limit: int = 3) -> str:
    items = list(items)
    more = len(items) - limit
    return ", ".join(items[:limit]) + (f" +{more}" if more > 0 else "")


def household_view(manager: EssensplanerManager) -> dict[str, Any]:
    """The household values ("Für alle") – the base everybody shares."""
    from .const import CONF_ALLERGIES, CONF_DIET, CONF_LIKED_CUISINES, CONF_LIKED_FLAVORS

    options = manager.options
    data = clean_person(
        {
            "diet": options.get(CONF_DIET),
            "allergies": options.get(CONF_ALLERGIES),
            "cuisines": options.get(CONF_LIKED_CUISINES),
            "flavors": options.get(CONF_LIKED_FLAVORS),
            "dislikes": manager.excluded,
        }
    )
    return {"summary": person_summary(data), "profile": _profile_view(manager, data)}


def _profile_view(manager: EssensplanerManager, data: Mapping[str, Any]) -> dict[str, Any]:
    """The taste for the panel (favourite recipes with their names)."""
    return {
        "eats": data["eats"],
        "diet": data["diet"],
        "allergies": list(data["allergies"]),
        "cuisines": list(data["cuisines"]),
        "flavors": list(data["flavors"]),
        "dislikes": list(data["dislikes"]),
        "favorites": list(data["favorites"]),
        "favorite_recipes": [
            {"id": rid, "name": manager.recipes[rid].get("name") or ""}
            for rid in data["favorite_recipes"]
            if rid in manager.recipes
        ],
    }


def people_view(manager: EssensplanerManager, user: User | None = None) -> dict[str, Any]:
    """The people for the panel: everybody with name, summary and "isst mit"; the whole
    taste only of the own person (admins: of everybody)."""
    from .options_schema import choice_list

    is_admin = bool(user is None or user.is_admin)
    user_id = user.id if user is not None else None
    people = []
    for entry in persons(manager):
        editable = is_admin or entry["id"] == user_id
        view = {
            "id": entry["id"],
            "name": entry["name"],
            "short": entry["short"],
            "login": entry["login"],
            "me": entry["id"] == user_id,
            "eats": entry["data"]["eats"],
            "summary": person_summary(entry["data"]),
            "editable": editable,
            "removable": is_admin and not entry["login"],
        }
        if editable:
            view["profile"] = _profile_view(manager, entry["data"])
        people.append(view)
    return {
        "me": user_id if user_id in manager.people_users else None,
        "is_admin": is_admin,
        "people": people,
        "household": household_view(manager),
        "meat": eats_meat(manager.profile),  # does "Fleisch auf dem Plan" count (1.10.0)
        # the labels of the ⚙️ settings
        "choices": {
            "diet": choice_list("diet", DIETS),
            "allergies": choice_list("allergen", ALLERGENS),
            "cuisines": choice_list("cuisine", CUISINES),
            "flavors": choice_list("flavor", FLAVORS),
        },
    }


def me_view(manager: EssensplanerManager, user: User | None) -> dict[str, Any]:
    """Who looks at the panel (get_data): id, name, admin and the own favourite recipes."""
    if user is None:
        return {"id": None, "name": "", "is_admin": True, "favorite_recipes": []}
    remember_user(manager, user)
    known = manager.people_users.get(user.id)
    data = manager.people.get(user.id) or {}
    return {
        "id": user.id if known else None,
        "name": (known or {}).get("name") or (user.name or ""),
        "is_admin": bool(user.is_admin),
        "favorite_recipes": [r for r in data.get("favorite_recipes", []) if r in manager.recipes],
    }


# --------------------------------------------------------------------------------------
# Changes
# --------------------------------------------------------------------------------------
PROFILE_FIELDS = (
    "eats",
    "diet",
    "allergies",
    "cuisines",
    "flavors",
    "dislikes",
    "favorites",
    "favorite_recipes",
)


def _known(manager: EssensplanerManager, person_id: str) -> bool:
    return person_id in manager.people_users or bool(
        manager.people.get(person_id, {}).get("manual")
    )


def _may_edit(user: User | None, person_id: str) -> bool:
    """Everybody the own taste, admins (and calls without a user) everybody's."""
    return user is None or bool(user.is_admin) or user.id == person_id


def save_person(
    manager: EssensplanerManager,
    person_id: str,
    changes: Mapping[str, Any],
    user: User | None = None,
) -> dict[str, Any]:
    """Save (a part of) the taste of a person. Raises person_forbidden for somebody
    else's taste, person_not_found for an unknown person."""
    from .manager import _error

    person_id = str(person_id or "")
    if not _may_edit(user, person_id):
        raise _error("person_forbidden")
    remember_user(manager, user)
    if not _known(manager, person_id):
        raise _error("person_not_found")
    stored = manager.people.get(person_id) or {}
    merged = {**stored, **{k: v for k, v in changes.items() if k in PROFILE_FIELDS}}
    if stored.get("manual"):
        name = " ".join(str(changes.get("name") or "").split())[:NAME_MAX]
        merged["name"] = name or stored.get("name")
    if isinstance(merged.get("favorite_recipes"), (list, tuple)):
        merged["favorite_recipes"] = [r for r in merged["favorite_recipes"] if r in manager.recipes]
    cleaned = clean_person(merged)
    if cleaned != manager.people.get(person_id):
        manager.people[person_id] = cleaned
        people_changed(manager)
    return cleaned


def add_person(manager: EssensplanerManager, name: str) -> str:
    """A person without login (admins). Returns the id."""
    from .manager import _error

    name = " ".join(str(name or "").split())[:NAME_MAX]
    if not name:
        raise _error("person_name_required")
    if sum(1 for p in manager.people.values() if p.get("manual")) >= PEOPLE_MAX:
        raise _error("person_limit", count=PEOPLE_MAX)
    taken = {fold(p["name"]) for p in persons(manager)}
    base, number = name, 2
    while fold(name) in taken:
        name = f"{base} {number}"[:NAME_MAX]
        number += 1
    person_id = MANUAL_PREFIX + secrets.token_hex(4)
    while person_id in manager.people:
        person_id = MANUAL_PREFIX + secrets.token_hex(4)
    manager.people[person_id] = clean_person({"manual": True, "name": name})
    people_changed(manager)
    return person_id


def remove_person(manager: EssensplanerManager, person_id: str) -> None:
    """Remove a person without login (users go with their Home Assistant account)."""
    from .manager import _error

    data = manager.people.get(str(person_id or ""))
    if not data or not data.get("manual"):
        raise _error("person_not_found")
    del manager.people[person_id]
    people_changed(manager)


def set_favorite_recipe(
    manager: EssensplanerManager,
    person_id: str,
    recipe_id: str,
    favorite: bool,
    user: User | None = None,
) -> list[str]:
    """ "⭐ Mein Lieblingsessen" of the recipe detail: mark or unmark a recipe."""
    from .manager import _error

    if recipe_id not in manager.recipes:
        raise _error("recipe_not_found", name=recipe_id)
    remember_user(manager, user)
    if not _known(manager, person_id):
        raise _error("person_not_found")
    current = list((manager.people.get(person_id) or {}).get("favorite_recipes", []))
    if favorite and recipe_id not in current:
        current.append(recipe_id)
    elif not favorite and recipe_id in current:
        current.remove(recipe_id)
    return save_person(manager, person_id, {"favorite_recipes": current})["favorite_recipes"]
