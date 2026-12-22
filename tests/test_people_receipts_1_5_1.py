"""1.5.1: receipts for every user of the household, everybody's own taste (people.py and
the merged profile) and the AI through Home Assistant with a cloud model (Anthropic).

All names, stores and ids are made up.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import CLIENT_ID, MockConfigEntry, MockUser

from custom_components.essensplaner import ai
from custom_components.essensplaner.const import DOMAIN
from custom_components.essensplaner.people import (
    add_person,
    async_refresh_users,
    load_people,
    people_view,
    save_person,
    table_people,
)
from custom_components.essensplaner.profile import (
    Person,
    Profile,
    profile_conflicts,
    profile_from_options,
    profile_likes,
    profile_score,
    summary_texts,
)

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\x00" * 200
BON = """REWE
Bahnhofstraße 3
57601 Musterstadt

SPAGHETTI 500G           0,99 B
PASSIERTE TOMATEN        0,89 B
SUMME                    1,88
04.11.2026 09:12
"""

LASAGNE = {
    "id": "r_lasagne",
    "name": "Gemüse-Lasagne",
    "tags": ["Italienisch", "Vegetarisch"],
    "ingredients": [
        {"name": "Lasagneplatten"},
        {"name": "Zucchini"},
        {"name": "Tomaten"},
        {"name": "Käse"},
    ],
    "steps": ["Im Backofen backen."],
}
GULASCH = {
    "id": "r_gulasch",
    "name": "Rindergulasch",
    "tags": [],
    "ingredients": [{"name": "Rindfleisch"}, {"name": "Zwiebeln"}, {"name": "Paprika"}],
    "steps": ["Auf dem Herd schmoren."],
}
PILZPFANNE = {
    "id": "r_pilz",
    "name": "Pilzpfanne mit Walnüssen",
    "tags": ["Vegan"],
    "ingredients": [{"name": "Champignons"}, {"name": "Pilze"}, {"name": "Walnüsse"}],
    "steps": ["In der Pfanne braten."],
}
SALAT = {
    "id": "r_salat",
    "name": "Bunter Salat",
    "tags": ["Vegan"],
    "ingredients": [{"name": "Gurke"}, {"name": "Oliven"}, {"name": "Rucola"}],
    "steps": ["Alles mischen."],
}
SAM = Person(
    id="u_sam",
    name="Sam",
    diet="vegetarisch",
    allergies=frozenset({"nuesse"}),
    cuisines=frozenset({"asiatisch"}),
    dislikes=("Oliven",),
    favorites=("Lasagne",),
)
ALEX = Person(
    id="u_alex", name="Alex", cuisines=frozenset({"italienisch"}), flavors=frozenset({"scharf"})
)
HOUSEHOLD = {
    "diet": "flexitarisch",
    "allergies": ["gluten"],
    "liked_cuisines": ["italienisch"],
    "liked_flavors": [],
}


# ----------------------------------------------------------------------
# The merged profile (pure rules)
# ----------------------------------------------------------------------


def test_merged_profile_unions_and_strictest_diet() -> None:
    """Dislikes and allergies are unions, the diet is the strictest one; the reasons name
    the person, a rule of the household reads as before."""
    profile = profile_from_options(HOUSEHOLD, ["Pilze"], (SAM, ALEX))
    assert profile.diet == "vegetarisch"
    assert profile.allergies == {"gluten", "nuesse"}
    assert profile.excluded == ("Pilze", "Oliven")
    assert profile.cuisines == {"italienisch", "asiatisch"} and profile.flavors == {"scharf"}
    assert [p.name for p in profile.people] == ["Sam", "Alex"]
    assert profile.base is not None and profile.base.diet == "flexitarisch"
    assert profile_conflicts(GULASCH, profile) == ["🥩 Sam: nicht vegetarisch"]
    assert profile_conflicts(PILZPFANNE, profile) == ["⚠️ Sam: Nüsse", "🚫 Pilze"]
    assert profile_conflicts(SALAT, profile) == ["🙅 Sam mag keine Oliven"]
    assert profile_conflicts(LASAGNE, profile) == ["⚠️ Gluten"]
    # two people with the same dislike, and the right article
    both = profile_from_options(
        {},
        [],
        (
            Person(name="Sam", dislikes=("Fisch", "Oliven")),
            Person(name="Kim", dislikes=("oliven", "Fleisch")),
        ),
    )
    assert profile_conflicts(SALAT, both) == ["🙅 Sam und Kim mögen keine Oliven"]
    fish = {"id": "f", "name": "Fischpfanne", "ingredients": [{"name": "Fisch"}]}
    assert "🙅 Sam mag keinen Fisch" in profile_conflicts(fish, both)
    meat = {"id": "m", "name": "Pfanne", "ingredients": [{"name": "Fleisch"}]}
    assert "🙅 Kim mag kein Fleisch" in profile_conflicts(meat, both)


def test_boosts_add_up_and_favourites_win() -> None:
    """Liked cuisines and flavours add up per person; a favourite dish gets a clear boost
    and its badges name the person."""
    profile = profile_from_options(HOUSEHOLD, [], (SAM, ALEX))
    # household +0.6 (italienisch), Alex +0.6 (italienisch), Sam +1.5 (Lieblingsessen)
    assert profile_score(LASAGNE, profile) == pytest.approx(1.0 + 0.6 + 0.6 + 1.5)
    assert profile_score(SALAT, profile) == pytest.approx(1.0)
    assert profile_likes(LASAGNE, profile) == [
        "⭐ Lieblingsessen von Sam",
        "😋 Alex liebt Italienisch",
    ]
    assert profile_likes(SALAT, profile) == []
    # a favourite recipe (⭐ Mein Lieblingsessen) and a favourite food among the ingredients
    kim = Person(name="Kim", favorite_recipes=frozenset({"r_salat"}), favorites=("Käse",))
    profile = profile_from_options({}, [], (kim,))
    assert profile_score(SALAT, profile) == pytest.approx(2.5)
    assert profile_likes(SALAT, profile) == ["⭐ Lieblingsessen von Kim"]
    assert profile_score(LASAGNE, profile) == pytest.approx(1.5)
    assert profile_likes(LASAGNE, profile) == ["😋 Kim liebt Käse"]
    assert profile_likes(GULASCH, profile) == []
    # "Nudeln" also finds a "Nudelauflauf"
    fan = profile_from_options({}, [], (Person(name="Kim", favorites=("Nudeln",)),))
    assert profile_likes({"id": "n", "name": "Brokkoli-Nudelauflauf"}, fan) == [
        "⭐ Lieblingsessen von Kim"
    ]
    # the AI gets "Person 1" and the preferences, never a name (1.9.0)
    texts = summary_texts(profile_from_options(HOUSEHOLD, ["Pilze"], (SAM, ALEX)))
    assert texts["ernaehrung"] == "Vegetarisch" and texts["allergien"] == ["Gluten", "Nüsse"]
    assert texts["personen"] == [
        {
            "name": "Person 1",
            "ernaehrung": "Vegetarisch",
            "allergien": ["Nüsse"],
            "mag_nicht": ["Oliven"],
            "lieblingsessen": ["Lasagne"],
            "kuechen": ["Asiatisch"],
        },
        {"name": "Person 2", "kuechen": ["Italienisch"], "aromen": ["scharf"]},
    ]


def test_profile_without_people_is_the_old_one() -> None:
    """No people data: the household values alone, with the reasons and scores of before."""
    profile = profile_from_options(HOUSEHOLD, ["Pilze"])
    assert profile.people == () and profile.base is None
    assert profile.diet == "flexitarisch" and profile.excluded == ("Pilze",)
    assert profile_conflicts(PILZPFANNE, profile) == ["🚫 Pilze"]
    assert profile_conflicts(LASAGNE, profile) == ["⚠️ Gluten"]
    assert profile_score(LASAGNE, profile) == pytest.approx(1.6)
    assert profile_score(GULASCH, profile) == pytest.approx(0.6)  # flexitarian: less meat
    assert profile_likes(LASAGNE, profile) == ["😋 Italienisch"]
    assert profile_likes(LASAGNE, profile, personal_only=True) == []
    assert "personen" not in summary_texts(profile)
    # a profile built by hand (as the tests of 1.5.1 do) still works
    veggie = Profile(diet="vegetarisch", allergies=frozenset({"nuesse"}), excluded=("Oliven",))
    assert profile_conflicts(GULASCH, veggie) == ["🥩 nicht vegetarisch"]
    assert profile_conflicts(PILZPFANNE, veggie) == ["⚠️ Nüsse"]
    assert profile_conflicts(SALAT, veggie) == ["🚫 Oliven"]
    assert load_people(None) == {} and load_people({"x": "kaputt"}) == {}


# ----------------------------------------------------------------------
# People: users, websockets, permissions
# ----------------------------------------------------------------------


async def _user(hass: HomeAssistant, name: str, admin: bool = False) -> tuple[MockUser, str]:
    """A Home Assistant user and an access token."""
    group = await hass.auth.async_get_group(GROUP_ID_ADMIN if admin else GROUP_ID_USER)
    user = MockUser(name=name, groups=[group]).add_to_hass(hass)
    refresh = await hass.auth.async_create_refresh_token(user, CLIENT_ID)
    return user, hass.auth.async_create_access_token(refresh)


class _Ws:
    """A websocket client that counts its ids."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.count = 0

    async def __call__(self, kind: str, **data: Any) -> dict[str, Any]:
        self.count += 1
        await self.client.send_json({"id": self.count, "type": f"{DOMAIN}/{kind}", **data})
        return await self.client.receive_json()

    async def service(self, service: str, **data: Any) -> dict[str, Any]:
        self.count += 1
        await self.client.send_json(
            {
                "id": self.count,
                "type": "call_service",
                "domain": DOMAIN,
                "service": service,
                "service_data": data,
                "return_response": True,
            }
        )
        return await self.client.receive_json()


async def test_existing_install_is_unchanged(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """Without people data nothing changes: the same profile, no person badges, an empty
    store key."""
    manager = setup_integration.runtime_data
    assert manager.people == {}
    assert manager.profile.people == () and manager.profile.base is None
    assert manager.profile == profile_from_options(manager.options, manager.excluded)
    data = manager.export()
    assert data["recipe_likes"] == {}
    assert data["recipe_profile"] == {
        rid: reasons
        for rid, recipe in manager.recipes.items()
        if (reasons := profile_conflicts(recipe, profile_from_options(manager.options)))
    }
    assert manager._data_to_store()["people"] == {}
    # a user who never set a taste does not change the profile either
    await _user(hass, "Sam")
    await async_refresh_users(manager)
    assert [p["name"] for p in people_view(manager)["people"]] == ["Sam"]
    assert table_people(manager) == () and manager.profile.people == ()


async def test_people_websockets_and_permissions(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    hass_ws_client,
    hass_admin_user: MockUser,
) -> None:
    """Everybody edits the own taste, admins everybody's; people without login are for
    admins; saving does not reload the integration."""
    entry = setup_integration
    manager = entry.runtime_data
    await hass.auth.async_update_user(hass_admin_user, name="Alex Beispiel")
    sam, sam_token = await _user(hass, "Sam")
    admin = _Ws(await hass_ws_client(hass))
    reader = _Ws(await hass_ws_client(hass, sam_token))

    msg = await reader("people")
    assert msg["success"], msg
    view = msg["result"]
    assert view["me"] == sam.id and view["is_admin"] is False and view["version"]
    assert [(p["name"], p["short"], p["me"], p["editable"]) for p in view["people"]] == [
        ("Alex Beispiel", "Alex", False, False),
        ("Sam", "Sam", True, True),
    ]
    assert "profile" not in view["people"][0] and view["people"][1]["profile"]["eats"] is True
    assert [c["value"] for c in view["choices"]["diet"]][-1] == "vegan"
    assert view["household"]["profile"]["diet"] == "alles"

    # Sam saves the own taste (no person_id: the own person)
    msg = await reader(
        "person_save",
        profile={
            "diet": "vegetarisch",
            "allergies": ["nuesse", "quatsch"],
            "dislikes": "Pilze, Oliven; pilze",
            "favorites": ["Lasagne"],
            "cuisines": ["italienisch"],
        },
    )
    assert msg["success"], msg
    mine = next(p for p in msg["result"]["people"] if p["me"])
    assert mine["profile"]["dislikes"] == ["Pilze", "Oliven"]
    assert mine["profile"]["allergies"] == ["nuesse"]
    assert (
        mine["summary"]
        == "Vegetarisch · ⚠️ Nüsse · mag nicht: Pilze, Oliven · ⭐ Lasagne · 😋 Italienisch"
    )
    assert entry.runtime_data is manager  # no reload
    assert manager.people[sam.id]["diet"] == "vegetarisch"
    assert manager._data_to_store()["people"][sam.id]["favorites"] == ["Lasagne"]
    profile = manager.profile
    assert profile.diet == "vegetarisch" and profile.allergies == {"nuesse"}
    assert profile.excluded == ("Pilze", "Oliven")
    # … and everything follows: suggestions, badges, the panel data
    data = manager.export()
    gulasch = manager.get_recipe_by_name("Rindergulasch")
    risotto = manager.get_recipe_by_name("Pilzrisotto")
    lasagne = manager.get_recipe_by_name("Gemüselasagne")
    assert data["recipe_profile"][gulasch["id"]][0] == "🥩 Sam: nicht vegetarisch"
    assert "🙅 Sam mag keine Pilze" in data["recipe_profile"][risotto["id"]]
    assert data["recipe_likes"][lasagne["id"]] == [
        "⭐ Lieblingsessen von Sam",
        "😋 Sam liebt Italienisch",
    ]
    assert manager.is_excluded(gulasch) and manager.is_excluded(risotto)
    assert all(not manager.is_excluded(r) for r in manager.suggest(count=5))

    # Sam must not change Alex, add or remove people; the admin may
    msg = await reader("person_save", person_id=hass_admin_user.id, profile={"diet": "vegan"})
    assert not msg["success"] and msg["error"]["code"] == "person_forbidden"
    assert "Administratoren" in msg["error"]["message"]
    msg = await reader("person_add", name="Oma")
    assert not msg["success"] and msg["error"]["code"] == "admin_required"
    assert msg["error"]["message"] == "Personen hinzufügen können nur Administratoren."
    assert hass_admin_user.id not in manager.people
    msg = await admin("person_add", name="  Oma   Erna ")
    assert msg["success"], msg
    oma = msg["result"]["id"]
    assert oma.startswith("p_")
    assert [p["name"] for p in msg["result"]["people"]] == ["Alex Beispiel", "Sam", "Oma Erna"]
    assert msg["result"]["people"][2]["removable"] is True
    assert msg["result"]["people"][1]["profile"]["diet"] == "vegetarisch"  # admins see all
    msg = await admin(
        "person_save", person_id=oma, profile={"allergies": ["gluten"], "name": "Oma"}
    )
    assert msg["success"] and manager.people[oma] == {
        "eats": True,
        "diet": "alles",
        "allergies": ["gluten"],
        "cuisines": [],
        "flavors": [],
        "dislikes": [],
        "favorites": [],
        "favorite_recipes": [],
        "manual": True,
        "name": "Oma",
    }
    assert manager.profile.allergies == {"nuesse", "gluten"}
    assert "⚠️ Oma: Gluten" in manager.profile_conflicts(lasagne)
    msg = await reader("person_remove", person_id=oma)
    assert msg["error"]["code"] == "admin_required"
    msg = await admin("person_save", person_id="p_gibtsnicht", profile={})
    assert msg["error"]["code"] == "person_not_found"
    msg = await admin("person_add", name="  ")
    assert msg["error"]["code"] == "person_name_required"

    # "isst mit" off: Sam's taste does not count any more (Sam switches it off)
    msg = await reader("person_save", profile={"eats": False})
    assert msg["success"] and manager.people[sam.id]["diet"] == "vegetarisch"
    assert [p.name for p in manager.profile.people] == ["Oma"]
    assert manager.profile.diet == "alles" and manager.profile.excluded == ()
    assert not manager.is_excluded(gulasch)
    msg = await admin("person_remove", person_id=oma)
    assert msg["success"] and oma not in manager.people
    assert manager.profile.people == ()
    with pytest.raises(ServiceValidationError):
        save_person(manager, sam.id, {"diet": "vegan"}, hass_admin_user.__class__(name="X"))
    # a removed Home Assistant user goes with the taste
    await hass.auth.async_remove_user(sam)
    await hass.async_block_till_done()
    assert sam.id not in manager.people and sam.id not in manager.people_users


async def test_favourite_recipes_and_me(
    hass: HomeAssistant, setup_integration: MockConfigEntry, hass_ws_client
) -> None:
    """ "⭐ Mein Lieblingsessen" marks a recipe for the own person: a boost, a badge and
    the own list in the panel data."""
    manager = setup_integration.runtime_data
    sam, token = await _user(hass, "Sam Muster")
    ws = _Ws(await hass_ws_client(hass, token))
    curry = manager.get_recipe_by_name("Gemüsecurry mit Kichererbsen")
    before = manager.profile
    msg = await ws("data")
    assert msg["result"]["me"] == {
        "id": sam.id,
        "name": "Sam Muster",
        "is_admin": False,
        "favorite_recipes": [],
    }
    msg = await ws("person_favorite", recipe_id=curry["id"])
    assert msg["success"] and msg["result"] == {
        "recipe_id": curry["id"],
        "favorite": True,
        "favorite_recipes": [curry["id"]],
    }
    assert profile_score(curry, manager.profile) == pytest.approx(
        profile_score(curry, before) + 1.5
    )
    msg = await ws("data")
    assert msg["result"]["me"]["favorite_recipes"] == [curry["id"]]
    assert msg["result"]["recipe_likes"] == {curry["id"]: ["⭐ Lieblingsessen von Sam"]}
    msg = await ws("people")
    mine = next(p for p in msg["result"]["people"] if p["me"])
    assert mine["profile"]["favorite_recipes"] == [{"id": curry["id"], "name": curry["name"]}]
    assert mine["summary"] == "⭐ 1 Lieblingsrezept"
    # the reasons of a suggestion name the person
    from custom_components.essensplaner.season import suggest_reasons

    assert "⭐ Lieblingsessen von Sam" in suggest_reasons(manager, curry, manager.today())
    msg = await ws("person_favorite", recipe_id=curry["id"], favorite=False)
    assert msg["result"]["favorite_recipes"] == []
    assert manager.export()["recipe_likes"] == {}
    msg = await ws("person_favorite", recipe_id="gibtsnicht")
    assert msg["error"]["code"] == "recipe_not_found"
    # two people with the same first name: the whole names
    await _user(hass, "Sam Beispiel")
    await async_refresh_users(manager)
    shorts = [p["short"] for p in people_view(manager)["people"]]
    assert shorts[-2:] == ["Sam Beispiel", "Sam Muster"]  # after the fixture's admin
    assert add_person(manager, "Sam Muster") and manager.people_rev


# ----------------------------------------------------------------------
# Receipts without admin rights
# ----------------------------------------------------------------------


def _form(content: bytes, content_type: str) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("file", content, filename="bon.jpg", content_type=content_type)
    return form


@pytest.fixture
async def receipts_setup(
    hass: HomeAssistant, config_entry: MockConfigEntry, freezer, tmp_path: Path
) -> MockConfigEntry:
    """The integration with a config folder of its own and one store."""
    from datetime import datetime

    from homeassistant.setup import async_setup_component

    hass.config.config_dir = str(tmp_path / "config")
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(datetime.fromisoformat("2026-11-04T10:00:00+01:00"))
    assert await async_setup_component(hass, "homeassistant", {})
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    config_entry.runtime_data.save_branch(
        {"store": "REWE", "street": "Bahnhofstraße 3", "postcode": "57601"}
    )
    return config_entry


async def test_receipts_for_every_user(
    hass: HomeAssistant, receipts_setup: MockConfigEntry, hass_ws_client, hass_client
) -> None:
    """A user without admin rights walks through the whole flow (websockets, upload, image);
    the receipt remembers who added it; deleting: that user or an admin."""
    manager = receipts_setup.runtime_data
    sam, sam_token = await _user(hass, "Sam")
    _kim, kim_token = await _user(hass, "Kim")
    sam_ws = _Ws(await hass_ws_client(hass, sam_token))
    kim_ws = _Ws(await hass_ws_client(hass, kim_token))
    admin_ws = _Ws(await hass_ws_client(hass))

    msg = await sam_ws("receipts")
    assert msg["success"] and msg["result"]["count"] == 0
    msg = await sam_ws("receipt_parse", text=BON)
    assert msg["success"], msg
    proposal = msg["result"]
    assert proposal["retailer"] == "rewe" and len(proposal["items"]) == 2
    msg = await sam_ws("receipt_save", receipt=proposal)
    assert msg["success"], msg
    receipt = msg["result"]["receipt"]
    assert receipt["added_by"] == "Sam" and receipt["can_delete"] is True
    assert "added_by_id" not in receipt
    stored = manager.receipts.get(receipt["id"])
    assert (stored["added_by"], stored["added_by_id"]) == ("Sam", sam.id)
    assert manager.store_prices_user["rewe"]

    # everybody sees it; only Sam and the admin may delete it
    msg = await kim_ws("receipts")
    assert [(r["added_by"], r["can_delete"]) for r in msg["result"]["receipts"]] == [("Sam", False)]
    msg = await admin_ws("receipts")
    assert msg["result"]["receipts"][0]["can_delete"] is True
    msg = await kim_ws("receipt_delete", receipt_id=receipt["id"])
    assert not msg["success"] and msg["error"]["code"] == "receipt_delete_forbidden"
    assert "Sam" in msg["error"]["message"] and "Administrator" in msg["error"]["message"]
    assert manager.receipts.get(receipt["id"]) is not None
    # a correction by somebody else keeps who added it
    msg = await kim_ws("receipt_save", receipt={**receipt, "total": 1.88})
    assert msg["success"] and msg["result"]["receipt"]["added_by"] == "Sam"
    assert manager.receipts.get(receipt["id"])["added_by_id"] == sam.id
    msg = await sam_ws("receipt_delete", receipt_id=receipt["id"], remove_prices=True)
    assert msg["success"] and msg["result"]["removed"] is True

    # upload and image view with a normal user's token
    client = await hass_client(sam_token)
    resp = await client.post("/api/essensplaner/receipt_upload", data=_form(JPEG, "image/jpeg"))
    assert resp.status == 200, await resp.text()
    upload_id = (await resp.json())["upload_id"]
    resp = await client.get(f"/api/essensplaner/receipt_image/{upload_id}")
    assert resp.status == 200 and await resp.read() == JPEG
    # without an AI Task the photo cannot be read: a German hint, no "unauthorized"
    msg = await sam_ws("receipt_parse", upload_id=upload_id)
    assert msg["error"]["code"] == "receipt_ai_not_configured"

    # the services (e.g. from a script or the developer tools of a user)
    msg = await kim_ws.service("receipt_parse_text", text=BON)
    assert msg["success"], msg
    msg = await kim_ws.service("receipt_save", receipt=msg["result"]["response"])
    assert msg["success"], msg
    second = msg["result"]["response"]["receipt"]
    assert second["added_by"] == "Kim" and second["can_delete"] is True
    msg = await sam_ws.service("get_receipts")
    assert [(r["added_by"], r["can_delete"]) for r in msg["result"]["response"]["receipts"]] == [
        ("Kim", False)
    ]
    msg = await sam_ws.service("delete_receipt", id=second["id"])
    assert not msg["success"] and msg["error"]["translation_key"] == "receipt_delete_forbidden"
    # a call without a user (automation) and old receipts without added_by
    result = await hass.services.async_call(
        DOMAIN, "get_receipts", {}, blocking=True, return_response=True
    )
    assert result["receipts"][0]["can_delete"] is True
    manager.receipts.get(second["id"]).pop("added_by_id")
    manager.receipts.get(second["id"]).pop("added_by")
    msg = await kim_ws("receipts")
    assert [(r["added_by"], r["can_delete"]) for r in msg["result"]["receipts"]] == [(None, False)]
    msg = await admin_ws.service("delete_receipt", id=second["id"])
    assert msg["success"] and manager.receipts.receipts == []


async def test_admin_things_stay_admin_only(
    hass: HomeAssistant, receipts_setup: MockConfigEntry, hass_ws_client
) -> None:
    """Settings and the AI test stay for admins; removing a store too (a friendly German
    text); the household actions work for everybody."""
    manager = receipts_setup.runtime_data
    _sam, token = await _user(hass, "Sam")
    ws = _Ws(await hass_ws_client(hass, token))
    for kind in ("get_settings", "ai_status", "ai_test"):
        msg = await ws(kind)
        assert not msg["success"] and msg["error"]["code"] == "unauthorized", kind
    msg = await ws("save_settings", values={"diet": "vegan"})
    assert msg["error"]["code"] == "unauthorized"
    branch = manager.branches[0]
    msg = await ws.service("remove_branch", branch=branch["id"])
    assert not msg["success"] and msg["error"]["translation_key"] == "admin_required"
    assert len(manager.branches) == 1
    # household actions
    lasagne = manager.get_recipe_by_name("Lasagne")
    for service, data in (
        ("plan_meal", {"recipe": "Lasagne", "date": "2026-11-05", "meal": "abendessen"}),
        ("add_to_shopping_list", {"item": "Milch"}),
        ("get_branches", {}),
        ("suggest_meals", {"count": 2}),
        ("set_favorite", {"recipe": lasagne["name"], "favorite": True}),
    ):
        if not hass.services.has_service(DOMAIN, service):
            continue
        msg = await ws.service(service, **data)
        assert msg["success"], (service, msg)
    for kind in ("data", "branches", "prices", "season", "products", "people"):
        msg = await ws(kind)
        assert msg["success"], (kind, msg)
    admin = _Ws(await hass_ws_client(hass))
    msg = await admin.service("remove_branch", branch=branch["id"])
    assert msg["success"] and manager.branches == []


# ----------------------------------------------------------------------
# The AI through Home Assistant: Anthropic (Claude Haiku) and other cloud models
# ----------------------------------------------------------------------


def test_extract_json_from_cloud_answers() -> None:
    """A sentence, a fence, a sentence – and brackets in the prose before the JSON."""
    answer = (
        "Gerne, hier ist mein Vorschlag als JSON:\n\n```json\n"
        '{"drinks": [{"title": "Apfelschorle", "alcohol": false}]}\n```\n\nGuten Appetit!'
    )
    assert ai.extract_json(answer) == {"drinks": [{"title": "Apfelschorle", "alcohol": False}]}
    assert ai.extract_json('Hier [wie gewünscht] das Ergebnis: {"ok": true}') == {"ok": True}
    assert ai.extract_json('Antwort {siehe unten}:\n[{"id": 1,},]') == [{"id": 1}]
    with pytest.raises(ValueError):
        ai.extract_json("Dazu kann ich [leider] nichts {sagen}.")


async def test_ai_task_answering_like_a_cloud_model(
    hass: HomeAssistant, setup_integration: MockConfigEntry, hass_ws_client
) -> None:
    """ai_task.generate_data of a cloud integration (Anthropic: no structure given, so
    "data" is text – a sentence and the JSON in a ```json fence): the request has the
    parameters Home Assistant documents, the answer is understood, and the picker names
    the integration."""
    entry = setup_integration
    calls: list[dict[str, Any]] = []
    text = (
        "Hier ist die Getränkeauswahl für euren Abend:\n\n```json\n"
        '{\n  "drinks": [\n    {"title": "Apfelschorle", "alcohol": false},\n'
        '    {"title": "Riesling", "alcohol": true}\n  ]\n}\n```'
    )

    async def generate_data(call: ServiceCall) -> dict[str, Any]:
        calls.append(dict(call.data))
        return {"conversation_id": "01JCLOUD", "data": text}

    hass.services.async_register(
        "ai_task", "generate_data", generate_data, supports_response=SupportsResponse.ONLY
    )
    registry = er.async_get(hass)
    claude = registry.async_get_or_create(
        "ai_task", "anthropic", "01JFAKEANTHROPIC", suggested_object_id="claude_ai_task"
    )
    local = registry.async_get_or_create(
        "ai_task", "ollama", "01JFAKEOLLAMA", suggested_object_id="llama"
    )
    hass.states.async_set(claude.entity_id, "unknown", {"friendly_name": "Claude AI Task"})
    hass.states.async_set(local.entity_id, "unavailable", {"friendly_name": "Llama"})
    hass.states.async_set("ai_task.ohne_registry", "unknown", {"friendly_name": "Sonstige"})
    MockConfigEntry(domain="anthropic", title="Claude").add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "ai_entity": claude.entity_id}
    )
    await hass.async_block_till_done()
    manager = entry.runtime_data

    result = await ai.async_ai_json(
        hass,
        manager,
        "drinks",
        "Essensplaner Getränke",
        'Schlage Getränke vor: {"drinks": [{"title", "alcohol"}]}.',
        {"guests": 4},
    )
    assert [d["title"] for d in result["drinks"]] == ["Apfelschorle", "Riesling"]
    assert len(calls) == 1
    assert set(calls[0]) == {"task_name", "entity_id", "instructions"}
    assert calls[0]["entity_id"] == claude.entity_id
    assert calls[0]["task_name"] == "Essensplaner Getränke"
    assert '"guests":4' in calls[0]["instructions"].replace(" ", "")
    test = await ai.async_ai_test(hass, manager)
    assert test["ok"] is True and test["mode"] == "ai_task"

    ws = _Ws(await hass_ws_client(hass))
    msg = await ws("get_settings")
    assert msg["success"], msg
    choices = {c["value"]: c for c in msg["result"]["choices"]["ai_entities"]}
    assert choices[claude.entity_id] == {
        "value": claude.entity_id,
        "label": "Claude AI Task",
        "available": True,
        "kind": "ai_task",
        "integration": "anthropic",
        "integration_name": "Anthropic",
    }
    assert choices[local.entity_id]["integration_name"] == "Ollama"
    assert choices[local.entity_id]["available"] is False
    assert "integration" not in choices["ai_task.ohne_registry"]
    receipts = {c["value"]: c for c in msg["result"]["choices"]["ai_task_entities"]}
    assert receipts[claude.entity_id]["integration_name"] == "Anthropic"
    assert msg["result"]["ai_providers"] == [
        {"domain": "anthropic", "name": "Anthropic (Claude)", "configured": True},
        {"domain": "openai_conversation", "name": "OpenAI", "configured": False},
        {"domain": "ollama", "name": "Ollama", "configured": False},
        {
            "domain": "google_generative_ai_conversation",
            "name": "Google Gemini",
            "configured": False,
        },
    ]


def test_olives_are_not_olive_oil() -> None:
    """Somebody who does not like olives still gets what is fried in olive oil."""
    from custom_components.essensplaner.profile import excluded_hits

    fried = {"name": "Nudelpfanne", "ingredients": [{"name": "Olivenöl"}, {"name": "Nudeln"}]}
    salad = {"name": "Salat", "ingredients": [{"name": "schwarze Oliven"}, {"name": "Olivenöl"}]}
    assert excluded_hits(fried, ["Oliven"]) == []
    assert excluded_hits(fried, ["Olive"]) == []
    assert excluded_hits(fried, ["Olivenöl"]) == ["Olivenöl"]
    assert excluded_hits(salad, ["Oliven"]) == ["Oliven"]
