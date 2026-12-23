"""Record the answers of the panel's websocket commands and services for the harness.

    python dev/harness/make_dump.py        (with the test environment, see README.md)

Sets the integration up in a test instance of Home Assistant (like tests/conftest.py), fills
it with made-up data and writes what the panel would get to dev/harness/data.json.

Everything is fictional: the stores are in Musterstadt (12345) and Beispielhausen (12347),
brands like "Bergland", "Sonnenhof", "Wiesental" and "Musterhof" do not exist, all ids are
invented and nothing is fetched from the network."""

from __future__ import annotations

import copy
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
OUT = HERE / "data.json"
NOW = "2026-11-04T10:00:00+01:00"  # a Wednesday, like the tests (see conftest.py)
CURRENT = ("2026-11-01T23:00:00Z", "2026-11-07T22:59:59Z")  # Mon 02.11. - Sat 07.11.
UPCOMING = ("2026-11-08T23:00:00Z", "2026-11-14T22:59:59Z")
TODO = "todo.essensplaner_shopping_list"

BRANCHES = [
    {"store": "REWE", "street": "Lindenweg 1", "postcode": "12345", "city": "Musterstadt"},
    {"store": "Lidl", "street": "Lindenweg 2", "postcode": "12345", "city": "Musterstadt"},
    {"store": "Aldi Süd", "street": "Musterweg 3", "postcode": "12345", "city": "Musterstadt"},
    {"store": "Rossmann", "street": "Lindenweg 4", "postcode": "12345", "city": "Musterstadt"},
    {"store": "Netto", "street": "Musterweg 5", "postcode": "12347", "city": "Beispielhausen"},
    {"store": "Norma", "street": "Musterweg 7", "postcode": "12347", "city": "Beispielhausen"},
]
NAMES = {
    "rewe": "REWE",
    "lidl": "Lidl",
    "rossmann": "ROSSMANN",
    "netto-marken-discount": "Netto Marken-Discount",
    "norma": "NORMA",
}
PUBLISHERS = {"12345": ["rewe", "lidl", "rossmann"], "12347": ["netto-marken-discount"]}
# (chain, product, brand, price, old price, pack in kg / l / pieces, unit, week)
OFFERS = [
    ("rewe", "Hackfleisch gemischt", "Musterhof", 3.49, 4.99, 0.5, "kg", CURRENT),
    ("rewe", "Schlagsahne", "Wiesental", 0.79, 1.09, 0.2, "kg", CURRENT),
    ("rewe", "Spaghetti", "Sonnenhof", 0.79, 1.19, 0.5, "kg", CURRENT),
    ("rewe", "Deutsche Markenbutter", "Bergland", 1.79, 2.29, 0.25, "kg", CURRENT),
    ("rewe", "Mozzarella", "Wiesental", 0.69, 0.89, 0.125, "kg", CURRENT),
    ("rewe", "Gehackte Tomaten", "Sonnenhof", 0.59, 0.79, 0.4, "kg", CURRENT),
    ("rewe", "Lachsfilet", "Musterhof", 4.99, 6.49, 0.25, "kg", UPCOMING),
    ("lidl", "Hähnchenbrustfilet", "Musterhof", 4.99, 6.49, 0.6, "kg", CURRENT),
    ("lidl", "Paprika rot", "", 1.49, 1.99, 0.5, "kg", CURRENT),
    ("lidl", "Gouda jung", "Wiesental", 2.49, 2.99, 0.4, "kg", CURRENT),
    ("lidl", "Basmati Reis", "Sonnenhof", 1.79, 2.29, 1.0, "kg", CURRENT),
    ("lidl", "Schmand", "Wiesental", 0.59, 0.79, 0.2, "kg", CURRENT),
    ("lidl", "Rinderhackfleisch", "Musterhof", 3.99, 4.79, 0.5, "kg", UPCOMING),
    ("netto-marken-discount", "Speisekartoffeln", "", 1.99, 2.79, 2.0, "kg", CURRENT),
    ("netto-marken-discount", "Zwiebeln", "", 0.99, 1.29, 1.0, "kg", CURRENT),
    ("netto-marken-discount", "Naturjoghurt", "Wiesental", 0.89, 1.19, 0.5, "kg", CURRENT),
    ("netto-marken-discount", "Lauch", "", 0.79, 0.99, 1, "Stk", CURRENT),
    ("rossmann", "Zahnpasta", "Blendo", 0.99, 1.49, 0.075, "l", CURRENT),
    ("rossmann", "Duschgel", "Frischequell", 1.29, 1.79, 0.3, "l", CURRENT),
    ("rossmann", "Toilettenpapier 8 Rollen", "Sanfta", 2.95, 3.45, 8, "Stk", CURRENT),
]
OWN_PRODUCTS = [
    {
        "store": "Aldi Süd",
        "name": "Basmati Reis",
        "brand": "Sonnenhof",
        "pack": "1 kg",
        "price": 1.99,
        "ingredient": "Reis",
    },
    {
        "store": "Aldi Süd",
        "name": "Schlagsahne",
        "brand": "Wiesental",
        "pack": "200 g",
        "price": 0.85,
        "ingredient": "Sahne",
    },
    {
        "store": "Aldi Süd",
        "name": "Crème fraîche",
        "brand": "Wiesental",
        "pack": "200 g",
        "price": 0.89,
    },
    {
        "store": "REWE",
        "name": "Frischkäse natur",
        "brand": "Bergland",
        "pack": "300 g",
        "price": 1.49,
        "ingredient": "Frischkäse",
    },
    {
        "store": "REWE",
        "name": "Champignons braun",
        "brand": "",
        "pack": "250 g",
        "price": 1.59,
        "ingredient": "Champignons",
    },
    {"store": "REWE", "name": "Kochschinken", "brand": "Musterhof", "pack": "200 g", "price": 1.99},
    {
        "store": "REWE",
        "name": "Vollmilch 3,5 %",
        "brand": "Wiesental",
        "pack": "1 l",
        "price": 1.19,
        "ingredient": "Milch",
        "favorite": True,
    },
    {
        "store": "REWE",
        "name": "Eier Bodenhaltung",
        "brand": "Sonnenhof",
        "pack": "10 Stück",
        "price": 2.19,
        "ingredient": "Eier",
    },
    {
        "store": "Lidl",
        "name": "Lasagneplatten",
        "brand": "Sonnenhof",
        "pack": "500 g",
        "price": 0.99,
    },
    {"store": "Lidl", "name": "Penne", "brand": "Sonnenhof", "pack": "500 g", "price": 0.89},
    {
        "store": "Rossmann",
        "name": "Spülmittel Zitrone",
        "brand": "Glanzo",
        "pack": "500 ml",
        "price": 0.95,
    },
    {
        "store": "Norma",
        "name": "Apfelsaft naturtrüb",
        "brand": "Sonnenhof",
        "pack": "1 l",
        "price": 1.09,
    },
]
RECEIPTS = [
    {
        "store": "REWE",
        "date": "2026-11-02",
        "total": 12.83,
        "items": [
            {
                "name": "BERGLAND BUTTER 250G",
                "key": "butter",
                "price": 2.29,
                "amount": 250,
                "unit": "g",
            },
            {
                "name": "WIESENTAL VOLLMILCH",
                "key": "milch",
                "price": 1.19,
                "amount": 1,
                "unit": "l",
            },
            {
                "name": "SPAGHETTI 500G",
                "key": "spaghetti",
                "price": 1.19,
                "amount": 500,
                "unit": "g",
            },
            {
                "name": "HACKFL. GEMISCHT",
                "key": "hackfleisch",
                "price": 4.99,
                "amount": 500,
                "unit": "g",
            },
            {"name": "BANANEN", "key": "banane", "price": 1.38, "amount": 1, "unit": "kg"},
            {"name": "PFAND", "price": 0.25, "ignored": True},
        ],
    },
    {
        "store": "Lidl",
        "date": "2026-10-30",
        "total": 9.06,
        "items": [
            {
                "name": "GOUDA JUNG SCHEIB",
                "key": "gouda",
                "price": 2.99,
                "amount": 400,
                "unit": "g",
            },
            {"name": "BASMATI REIS 1KG", "key": "reis", "price": 2.29, "amount": 1, "unit": "kg"},
            {"name": "PAPRIKA ROT", "key": "paprika", "price": 1.99, "amount": 500, "unit": "g"},
            {
                "name": "PASSIERTE TOMATEN",
                "key": "passierte tomaten",
                "price": 0.79,
                "amount": 500,
                "unit": "g",
            },
        ],
    },
]
# (date, meal, recipe or free text, servings, extras)
PLAN = [
    ("2026-11-02", "abendessen", "Spaghetti Bolognese", 2, None),
    ("2026-11-03", "abendessen", "Hähnchengeschnetzeltes in Rahmsauce", 2, None),
    ("2026-11-04", "fruehstueck", "Rührei mit Schnittlauch", 2, None),
    ("2026-11-04", "abendessen", "Lasagne", 4, ["Gurkensalat mit Dill"]),
    ("2026-11-05", "abendessen", "Käse-Lauch-Suppe mit Hackfleisch", 2, None),
    ("2026-11-06", "mittagessen", "Ofenkartoffeln mit Kräuterquark", 2, None),
    ("2026-11-06", "abendessen", "Pizza Margherita", 2, None),
    ("2026-11-07", "mittagessen", "@Bei Oma essen", 2, None),
    ("2026-11-07", "abendessen", "Tortellini in Schinken-Sahne-Sauce", 2, None),
    ("2026-11-08", "fruehstueck", "Amerikanische Pancakes", 2, None),
    ("2026-11-08", "abendessen", "Rindergulasch", 4, ["Apfelrotkohl"]),
    ("2026-11-09", "abendessen", "Kürbissuppe", 2, None),
    ("2026-11-10", "abendessen", "Gebratener Reis mit Ei", 2, None),
]
MANUAL_ITEMS = [
    {"item": "Zahnpasta"},
    {"item": "Duschgel"},
    {"item": "2 Liter Milch"},
    {"item": "Kaffee"},
    {"item": "Bananen"},
    {"item": "Toilettenpapier"},
]
# the pantry (1.5.1): (text, place | None: guessed, best before | None, note)
STOCK = [
    ("1 kg Langkornreis", None, None, ""),
    ("500 g Spaghetti", None, None, ""),
    ("3 Dosen gehackte Tomaten", None, "2027-08-31", ""),
    ("1 Glas Erdbeermarmelade", None, None, "selbst gekocht"),
    ("250 g Tortellini", "kuehlschrank", "2026-11-12", ""),
    ("200 ml Schlagsahne", "kuehlschrank", "2026-11-06", ""),
    ("150 g Joghurt", "kuehlschrank", "2026-11-02", ""),
    ("6 Eier", "kuehlschrank", "2026-11-20", ""),
    ("150 g Parmesan", "kuehlschrank", None, "am Stück"),
    ("400 g TK-Erbsen", "gefrierschrank", None, ""),
    ("2 Pizzateig", "gefrierschrank", None, "vom letzten Mal"),
    ("4 Zwiebeln", "sonstiges", None, ""),
]
# 1.8.0: packs with several best-before dates, an opened pack and minimum stock: (name, unit,
# content of one pack | None, place, note, lots [(packs, rest of an opened one, best
# before)], minimum in packs | None). Kichererbsen: nothing left, only the minimum.
STOCK_PACKS = [
    ("Eierspätzle", "g", 400, "vorratsraum", "", [(2, 0, "2026-11-12"), (1, 0, "2027-01-03")], 2),
    ("Haferflocken", "g", 500, "vorratsraum", "kernig", [(1, 150, "2027-03-31")], 3),
    (
        "Naturjoghurt",
        "g",
        150,
        "kuehlschrank",
        "",
        [(3, 0, "2026-11-06"), (1, 0, "2026-11-15")],
        None,
    ),
    ("Kichererbsen", "Dose", None, "vorratsraum", "", [], 2),
]
# ticked off at the shop – "Vor dem Einräumen auswählen" is on: they wait for "🏠 Einräumen"
BOUGHT = ["Bananen", "Butter", "Kaffee", "Zahnpasta"]
ARTICLE_QUERIES = [
    "milch",
    "butter",
    "sahne",
    "reis",
    "tomaten",
    "hack",
    "spaghetti",
    "zahnpasta",
    "kaffee",
    "eier",
]


def _mg_offer(number: int, row: tuple[Any, ...]) -> dict[str, Any]:
    unique, product, brand, price, old, volume, unit, valid = row
    return {
        "id": 7100000 + number,
        "description": "",
        "product": {"id": 7100000 + number, "name": product},
        "retailer": {"id": 1, "name": NAMES[unique], "uniqueName": unique},
        "brand": {"id": 1, "name": brand},
        "unit": {"shortName": unit, "id": 1, "name": unit},
        "price": price,
        "oldPrice": old,
        "referencePrice": round(price / volume, 2) if unit != "Stk" else 0,
        "volume": volume,
        "quantity": 1,
        "validFrom": valid[0],
        "validTo": valid[1],
    }


def _leaflet(lid: int, unique: str, valid: tuple[str, str], pages: int) -> dict[str, Any]:
    return {
        "id": 300000 + lid % 1000,
        "advertiser": {"id": f"retailers/{lid}", "name": NAMES[unique], "uniqueName": unique},
        "mainLeafletId": lid,
        "mainLeafletPageIndex": 0,
        "validFrom": valid[0],
        "validTo": valid[1],
        "pageCount": pages,
        "offerCount": 80,
    }


LEAFLETS = {
    "supermaerkte@12345": [
        _leaflet(900101, "rewe", CURRENT, 24),
        _leaflet(900102, "rewe", UPCOMING, 26),
    ],
    "discounter@12345": [
        _leaflet(900201, "lidl", CURRENT, 48),
        _leaflet(900202, "lidl", UPCOMING, 44),
    ],
    "drogerie-gesundheit@12345": [_leaflet(900301, "rossmann", CURRENT, 20)],
    "discounter@12347": [
        _leaflet(900401, "netto-marken-discount", CURRENT, 36),
        _leaflet(900402, "norma", CURRENT, 16),
    ],
}

_IMAGE_KEYS = {"image", "cover", "thumb", "logo", "image_url", "picture"}
_IMAGE_URL = re.compile(r"^https?://\S+\.(?:jpe?g|png|webp|gif)(?:\?\S*)?$", re.I)
_PALETTE = ["#f4b942", "#6bbf59", "#e4572e", "#4f86c6", "#9d6cc9", "#3aafa9", "#d98880", "#b0a160"]


def placeholder(seed: str, label: str = "") -> str:
    """A small SVG data URI instead of a remote picture (nothing is loaded from the net)."""
    digest = hashlib.sha1(seed.encode()).digest()
    colour = _PALETTE[digest[0] % len(_PALETTE)]
    text = re.sub(r"[^\wäöüÄÖÜß ]", "", label)[:2].upper() or "•"
    svg = (
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 96 96'>"
        f"<rect width='96' height='96' rx='12' fill='{colour}'/>"
        f"<circle cx='70' cy='26' r='30' fill='rgba(255,255,255,.18)'/>"
        f"<text x='48' y='60' font-family='sans-serif' font-size='34' font-weight='700' "
        f"text-anchor='middle' fill='white'>{text}</text></svg>"
    )
    return "data:image/svg+xml," + svg.replace("#", "%23").replace("<", "%3C").replace(">", "%3E")


def offline_images(value: Any, label: str = "") -> Any:
    """Every picture of the dump becomes a placeholder (recursively)."""
    if isinstance(value, dict):
        name = str(
            value.get("name")
            or value.get("product")
            or value.get("title")
            or value.get("store")
            or label
        )
        return {
            k: (
                placeholder(v, name)
                if isinstance(v, str)
                and v.startswith("http")
                and (k in _IMAGE_KEYS or _IMAGE_URL.match(v))
                else offline_images(v, name)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [offline_images(v, label) for v in value]
    return value


class Recorder:
    """Collects {type: [{params, result | error}]} of websocket commands and services."""

    def __init__(self, hass: Any, client: Any, reader: Any) -> None:
        self.hass = hass
        self.client = client
        self.reader = reader
        self.ws: dict[str, list[dict[str, Any]]] = {}
        self.services: dict[str, list[dict[str, Any]]] = {}
        self.admin_only: list[str] = []
        self.failed: list[str] = []
        self._id = 0

    async def _send(self, client: Any, command: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        await client.send_json({"id": self._id, "type": f"essensplaner/{command}", **params})
        return await client.receive_json()

    async def ws_call(self, command: str, **params: Any) -> Any:
        """A websocket command as an admin; recorded with its answer (or its error)."""
        msg = await self._send(self.client, command, params)
        entry: dict[str, Any] = {"params": params}
        if msg.get("success"):
            entry["result"] = msg.get("result")
        else:
            entry["error"] = msg.get("error")
            self.failed.append(f"ws {command} {params}: {msg.get('error')}")
        self.ws.setdefault(f"essensplaner/{command}", []).append(entry)
        if command not in self.admin_only and f"-{command}" not in self.admin_only:
            answer = await self._send(self.reader, command, params)
            code = (answer.get("error") or {}).get("code")
            self.admin_only.append(command if code == "unauthorized" else f"-{command}")
        return entry.get("result")

    def ws_static(self, command: str, result: Any, **params: Any) -> None:
        """An answer written by hand (commands that would ask the network)."""
        self.ws.setdefault(f"essensplaner/{command}", []).append(
            {"params": params, "result": result}
        )

    async def service(self, name: str, record: bool = True, **params: Any) -> Any:
        """A service with its response; recorded unless record is False (set-up calls)."""
        from homeassistant.exceptions import HomeAssistantError

        try:
            result = await self.hass.services.async_call(
                "essensplaner", name, params, blocking=True, return_response=True
            )
        except HomeAssistantError as err:
            self.failed.append(f"service {name} {params}: {err}")
            if record:
                self.services.setdefault(name, []).append(
                    {
                        "params": params,
                        "error": {"code": "service_validation_error", "message": str(err)},
                    }
                )
            return None
        if record:
            self.services.setdefault(name, []).append({"params": params, "result": result})
        return result


def _mock_marktguru(aioclient_mock: Any) -> None:
    from custom_components.essensplaner.catalog import (
        LEAFLETS_PATH,
        PUBLISHERS_PATH,
        RETAILER_OFFERS_PATH,
    )
    from custom_components.essensplaner.offers import MARKTGURU_API, MARKTGURU_HOME

    aioclient_mock.get(
        MARKTGURU_HOME,
        text='<html><head><script type="application/json">{"config": {"apiKey": "harness", '
        '"clientKey": "harness"}}</script></head><body></body></html>',
    )
    offers = [_mg_offer(n, row) for n, row in enumerate(OFFERS, 1)]
    for zip_code, uniques in PUBLISHERS.items():
        aioclient_mock.get(
            f"{MARKTGURU_API}{PUBLISHERS_PATH}",
            params={"zipCode": zip_code},
            json={
                "totalResults": len(uniques),
                "skippedResults": 0,
                "results": [
                    {"id": f"retailers/{100 + n}", "uniqueName": u, "name": NAMES[u]}
                    for n, u in enumerate(uniques)
                ],
            },
        )
        for unique in uniques:
            found = [o for o in offers if o["retailer"]["uniqueName"] == unique]
            aioclient_mock.get(
                f"{MARKTGURU_API}{RETAILER_OFFERS_PATH.format(name=unique)}",
                params={"zipCode": zip_code},
                json={"totalResults": len(found), "skippedResults": 0, "results": found},
            )
    for key, results in LEAFLETS.items():
        industry, zip_code = key.split("@")
        aioclient_mock.get(
            f"{MARKTGURU_API}{LEAFLETS_PATH.format(industry=industry)}",
            params={"zipCode": zip_code},
            json={"totalResults": len(results), "skippedResults": 0, "results": results},
        )
    aioclient_mock.get(
        re.compile(re.escape(MARKTGURU_API) + r"/industries/[\w-]+/leaflets"),
        json={"totalResults": 0, "skippedResults": 0, "results": []},
    )


async def _fill(hass: Any, manager: Any, rec: Recorder) -> None:
    """The made-up household: stores, offers, own products, receipts, plan, shopping list."""
    from custom_components.essensplaner.products import save_manual
    from custom_components.essensplaner.receipts import async_save_receipt

    for branch in BRANCHES:
        manager.save_branch(dict(branch))
    await rec.service("refresh_offers", record=False)
    await hass.async_block_till_done(wait_background_tasks=True)
    for number, product in enumerate(OWN_PRODUCTS, 1):
        save_manual(manager, {**product, "image": f"https://img.example.org/own-{number}.jpg"})
    for receipt in RECEIPTS:
        await async_save_receipt(manager, json.loads(json.dumps(receipt)))
    for name, rating, favorite in (
        ("Spaghetti Bolognese", 5, True),
        ("Lasagne", 5, True),
        ("Kürbissuppe", 4, False),
        ("Pizza Margherita", 4, True),
        ("Rindergulasch", 5, False),
    ):
        await rec.service(
            "update_recipe", record=False, recipe=name, rating=rating, favorite=favorite
        )
    for day, meal, what, servings, extras in PLAN:
        data: dict[str, Any] = {"date": day, "meal": meal, "servings": servings}
        if what.startswith("@"):
            data["title"] = what[1:]
        else:
            data["recipe"] = what
        if extras:
            data["extras"] = [{"title": x} for x in extras]
        await rec.service("plan_meal", record=False, **data)
    await rec.service(
        "plan_leftover",
        record=False,
        date="2026-11-05",
        meal="mittagessen",
        from_date="2026-11-04",
        from_meal="abendessen",
        servings=2,
    )
    await rec.service("mark_cooked", record=False, date="2026-11-02", meal="abendessen")
    await rec.service("mark_cooked", record=False, date="2026-11-03", meal="abendessen")
    await rec.service(
        "save_occasion",
        record=False,
        template="geburtstag",
        title="Geburtstag von Alex",
        date="2026-11-14",
        time="15:00",
        guests=8,
        children=2,
        auto_fill=True,
    )
    await rec.service("generate_shopping_list", record=False, start_date="2026-11-04", days=7)
    for item in MANUAL_ITEMS:
        await rec.service("add_shopping_item", record=False, **item)
    await hass.async_block_till_done()
    # two things are in the trolley already
    for item in [i for i in manager.shopping if i.get("status") == "needs_action"][:2]:
        await hass.services.async_call(
            "todo",
            "update_item",
            {"entity_id": TODO, "item": item["uid"], "status": "completed"},
            blocking=True,
        )
    await _fill_extra(hass, manager, rec)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _fill_extra(hass: Any, manager: Any, rec: Recorder) -> None:
    """Data of features that come later (kept apart so that the base fill stays stable)."""
    # 1.5.1: the pantry – what is at home already, some of it has to go soon
    for text, location, best_before, note in STOCK:
        data: dict[str, Any] = {"item": text}
        if location:
            data["location"] = location
        if best_before:
            data["best_before"] = best_before
        if note:
            data["note"] = note
        await rec.service("inventory_add", record=False, **data)
    # the list again: what the pantry covers is taken off it
    await rec.service("generate_shopping_list", record=False, start_date="2026-11-04", days=7)
    await hass.async_block_till_done()
    # counts: two packs of butter, and coffee put on the list twice
    for name, count in (("Butter", 2), ("Zahnpasta", 3)):
        item = next((i for i in manager.shopping if i.get("name") == name), None)
        if item is not None and item.get("status") != "completed":
            await rec.service("set_shopping_count", record=False, item=item["uid"], count=count)
    await rec.service("add_shopping_item", record=False, item="Kaffee")
    await _fill_18(hass, manager)


async def _fill_18(hass: Any, manager: Any) -> None:
    """1.8.0: packs with several dates, an opened pack, minimum stock (one below and on the
    shopping list, one with nothing left whose item was deleted); bought things waiting for
    "🏠 Einräumen" – one of them in the stock already, one left out."""
    from custom_components.essensplaner import inventory
    from custom_components.essensplaner.ingredients import fold

    for name, unit, pack, place, note, lots, minimum in STOCK_PACKS:
        inventory.save_group(
            manager,
            [],
            name,
            unit=unit,
            pack=pack,
            location=place,
            note=note,
            lots=[{"count": n, "extra": rest or None, "best_before": d} for n, rest, d in lots],
            **({"minimum": minimum} if minimum else {}),
        )
    # the rule put "2 Dosen Kichererbsen" on the list, somebody deleted it: no second time
    # before the stock was refilled ("🛒 auf die Liste" in the panel)
    rule = next(r for r in manager.stock_rules if r["name"] == "Kichererbsen")
    item = next(i for i in manager.shopping if i.get("stock_rule") == rule["id"])
    await hass.services.async_call(
        "todo", "remove_item", {"entity_id": TODO, "item": [item["uid"]]}, blocking=True
    )
    for word in BOUGHT:
        item = next(
            (
                i
                for i in manager.shopping
                if i.get("status") == "needs_action"
                and fold(word) in (fold(i.get("key") or ""), fold(manager._item_name(i)))
            ),
            None,
        )
        if item is not None:
            await hass.services.async_call(
                "todo",
                "update_item",
                {"entity_id": TODO, "item": item["uid"], "status": "completed"},
                blocking=True,
            )
    await hass.async_block_till_done()
    rows = {fold(r["name"]): r["uid"] for r in inventory.shopping_review(manager)}
    inventory.shopping_apply(
        manager,
        [
            {"uid": rows["bananen"], "take": True},
            {"uid": rows["kaffee"], "take": False},
        ],
    )


async def _record(hass: Any, manager: Any, rec: Recorder) -> None:
    """Everything the panel asks for, with representative parameters."""
    data = await rec.ws_call("data")
    await rec.ws_call("prices")
    await rec.ws_call("store_prices", limit=400)
    await rec.ws_call("store_prices", query="butter", limit=400)
    await rec.ws_call("find_branches", cached_only=True)
    for query in ARTICLE_QUERIES:
        await rec.ws_call("article_search", query=query, live=False, scope="all")
    open_items = [i for i in data["shopping"] if i.get("status") == "needs_action"]
    for item in open_items[:10]:
        await rec.ws_call("compare_prices", item=item["summary"])
    for item in open_items[:16]:
        await rec.ws_call("product_alternatives", uid=item["uid"], limit=30)
    for when in ("current", "upcoming", "all"):
        await rec.ws_call("store_offers", when=when, kind="all", sort="saving", offset=0, limit=60)
    for kind in ("food", "nonfood"):
        await rec.ws_call(
            "store_offers", when="current", kind=kind, sort="saving", offset=0, limit=60
        )
    await rec.ws_call("store_offers", when="current", kind="all", sort="price", offset=0, limit=60)
    for when in ("all", "current", "upcoming"):
        await rec.ws_call("leaflets", when=when)
    await rec.ws_call("season", limit=12)
    await rec.ws_call("receipts", limit=50)
    await rec.ws_call("get_settings")
    await rec.ws_call("ai_status")
    for sort in ("price", "name"):
        for kind in ("all", "food", "nonfood"):
            await rec.ws_call("products", kind=kind, sort=sort, offset=0, limit=60)
    await rec.ws_call("products", kind="all", sort="price", offset=0, limit=60, only="favorites")
    for query in ("butter", "reis", "sahne"):
        await rec.ws_call("products", kind="all", sort="price", offset=0, limit=60, query=query)
    listing = await rec.ws_call("products", kind="all", sort="price", offset=0, limit=100)
    for product in (listing or {}).get("products", [])[:40]:
        await rec.ws_call("product_detail", product_id=product["id"])
    occasions = data.get("occasions") or []
    for occasion in occasions:
        oid = occasion["id"]
        await rec.ws_call("drinks_suggest", occasion_id=oid)
        for course in ("main", "side", "dessert", "extra"):
            await rec.ws_call("occasion_suggest", occasion_id=oid, course=course, count=5)
        await rec.ws_call("occasion_suggest", occasion_id=oid, count=3, ai=False)
        for item in (occasion.get("items") or [])[:6]:
            await rec.ws_call("occasion_products", occasion_id=oid, uid=item["uid"], limit=30)
    planned = sorted(
        {
            e["recipe_id"]
            for day in data["plan"].values()
            for e in day.values()
            if e.get("recipe_id")
        }
    )
    for recipe_id in planned[:8]:
        await rec.ws_call("drinks_suggest", recipe_ids=[recipe_id])
    await rec.ws_call("drinks_suggest")
    # commands that would ask the network or change things: plain answers by hand
    for command in ("rewe_markets", "edeka_markets"):
        rec.ws_static(command, {"markets": [], "zip": "12345"})
    rec.ws_static("aldi_stores", {"stores": [], "zip": "12345"})
    rec.ws_static("forget_store_preference", {"removed": True})
    rec.ws_static("save_settings", {"saved": True, "errors": {}, "reload": False})
    rec.ws_static("ai_test", {"ok": False, "error": "Im Harness ist keine KI eingerichtet."})
    rec.ws_static("ai_sort", {"started": False, "reason": "harness"})

    servings = data["default_servings"]
    for start in ("2026-10-26", "2026-11-02", "2026-11-09", "2026-11-16"):
        await rec.service("get_costs", start_date=start, days=7)
    recipes = {r["id"]: r for r in data["recipes"]}
    for recipe_id in planned:
        await rec.service("get_recipe", recipe=recipe_id, servings=recipes[recipe_id]["servings"])
        await rec.service("get_recipe", recipe=recipe_id, servings=servings)
    for day, meal in (
        ("2026-11-05", "abendessen"),
        ("2026-11-06", "abendessen"),
        ("2026-11-09", "mittagessen"),
        ("2026-11-11", "abendessen"),
    ):
        await rec.service("suggest_recipes", count=4, meal=meal, date=day)
    await rec.service("find_by_ingredients", ingredients="Reis, Paprika, Hähnchen", count=8)
    await rec.service("find_by_ingredients", ingredients="Sahne, Champignons", count=8)
    await rec.service("get_shopping_list")
    await _record_extra(hass, manager, rec, data)


async def _record_extra(hass: Any, manager: Any, rec: Recorder, data: dict[str, Any]) -> None:
    """Commands of features that come later."""
    await rec.ws_call("inventory")
    await rec.service("inventory_get")
    await rec.service("find_by_ingredients", count=8)
    await _record_18(manager, rec)


def _snapshot(manager: Any) -> Any:
    return copy.deepcopy((manager.inventory, manager.stock_rules, manager.shopping))


def _restore(manager: Any, saved: Any) -> None:
    manager.inventory, manager.stock_rules, manager.shopping = copy.deepcopy(saved)


async def _change(rec: Recorder, manager: Any, command: str, **params: Any) -> Any:
    """A command that changes the stock, recorded against the state of the dump (put back
    afterwards: every answer is "the dump + this one change"). Its entry also keeps the
    shopping items the change put on the list ("shopping_added", e.g. by a minimum stock).
    Whether a user without admin rights may use it is asked after the state is back."""
    saved = _snapshot(manager)
    uids = {i.get("uid") for i in manager.shopping}
    checked = command in rec.admin_only or f"-{command}" in rec.admin_only
    if not checked:
        rec.admin_only.append(f"-{command}")  # no second call inside ws_call
    result = await rec.ws_call(command, **params)
    added = [manager.shopping_view(i) for i in manager.shopping if i.get("uid") not in uids]
    if added:
        rec.ws[f"essensplaner/{command}"][-1]["shopping_added"] = json.loads(
            json.dumps(added, default=str)
        )
    _restore(manager, saved)
    if not checked:
        rec.admin_only.remove(f"-{command}")
        answer = await rec._send(rec.reader, command, params)
        code = (answer.get("error") or {}).get("code")
        rec.admin_only.append(command if code == "unauthorized" else f"-{command}")
        _restore(manager, saved)
    return result


async def _record_18(manager: Any, rec: Recorder) -> None:
    """1.8.0: the stock as groups – − / + of one pack, the dialog, "leer", the minimum stock
    rules, ticked-off shopping into the stock with a choice, the photo rows with packs. The
    harness (index.html) changes its data in memory like these answers show; "@auto": the
    state with "Vor dem Einräumen auswählen" off (everything bought is in the stock)."""
    from custom_components.essensplaner import inventory

    review = await rec.ws_call("shopping_stock_review")
    groups = {g["name"]: g for g in inventory.groups_view(manager)}
    rules = {r["name"]: r["id"] for r in manager.stock_rules}
    spaetzle, oats = groups["Eierspätzle"], groups["Haferflocken"]
    plain = next(g for g in groups.values() if not g["pack"] and g["unit"] == "g")
    for group, delta in ((spaetzle, -1), (spaetzle, 1), (oats, -1), (plain, -1)):
        await _change(rec, manager, "inventory_take", item_id=group["ids"][0], delta=delta)
    # the dialog as the panel sends it: a group with two dates (each lot with its row's id),
    # a new thing (fills a rule)
    lots = [
        {
            "id": x["id"],
            "count": x["count"],
            "extra": None,
            "amount": x["amount"],
            "best_before": x["best_before"],
        }
        for x in spaetzle["lots"]
    ]
    await _change(
        rec,
        manager,
        "inventory_save_group",
        ids=spaetzle["ids"],
        name="Eierspätzle",
        unit="g",
        pack=400,
        location="vorratsraum",
        note="vom Wochenmarkt",
        lots=lots,
        minimum=3,
    )
    await _change(
        rec,
        manager,
        "inventory_save_group",
        ids=[],
        name="Kichererbsen",
        unit="Dose",
        pack=None,
        location=None,
        note="",
        lots=[{"count": None, "extra": None, "amount": 3, "best_before": "2028-05-31"}],
    )
    await _change(rec, manager, "inventory_remove", ids=spaetzle["ids"])
    await _change(rec, manager, "inventory_rule_set", rule_id=rules["Haferflocken"], minimum=2)
    await _change(rec, manager, "inventory_rule_remove", rule_id=rules["Haferflocken"])
    await _change(rec, manager, "inventory_rule_shop", rule_id=rules["Kichererbsen"])
    # "🏠 … in den Vorrat einräumen" as it opens: what waits goes in with its proposal
    waiting = [r for r in (review or {}).get("rows", []) if not r["stocked"] and not r["skipped"]]
    await _change(
        rec,
        manager,
        "shopping_stock_apply",
        rows=[
            {
                "uid": r["uid"],
                "take": True,
                "name": r["name"],
                "unit": r["unit"],
                "location": r["location"],
                "best_before": None,
                **(
                    {"count": r["count"], "pack": r["pack"], "amount": r["amount"]}
                    if r["pack"]
                    else {"amount": r["amount"]}
                ),
            }
            for r in waiting
        ],
    )
    await _change(
        rec,
        manager,
        "inventory_add_many",
        items=[
            {"name": "Gehackte Tomaten", "count": 2, "pack": 400, "amount": 800, "unit": "g"},
            {"name": "Eier", "count": 1, "pack": 10, "amount": 10, "unit": "", "location": None},
        ],
    )
    # without "Vor dem Einräumen auswählen": everything ticked off is in the stock
    saved = _snapshot(manager)
    rows = inventory.shopping_review(manager)
    inventory.shopping_apply(manager, [{"uid": r["uid"]} for r in rows if not r["stocked"]])
    view = {**inventory.view(manager), "shopping_ask": False, "shopping_pending": 0}
    rec.ws_static(
        "shopping_stock_review@auto",
        {"rows": inventory.shopping_review(manager), "ask": False, "auto": True, "pending": 0},
    )
    rec.ws_static(
        "data@auto",
        {"inventory": view, "shopping": [manager.shopping_view(i) for i in manager.shopping]},
    )
    _restore(manager, saved)


async def _record_proposals(manager: Any, rec: Recorder) -> None:
    """1.9.0, the preview of a week: a proposal, what its buttons do and the empty cases
    (always the same ones: the chance has a fixed seed)."""
    from custom_components.essensplaner import proposals

    chance = proposals.random.Random
    proposals.random.Random = lambda *_args: chance(11)
    saved = _snapshot(manager), copy.deepcopy(manager.plan)
    try:
        # the 7 days of the plan are full: a week further there is room
        start = "2026-11-12"
        view = await rec.ws_call("plan_propose", days=7)
        view = await rec.ws_call("plan_propose", start=start, days=7)
        first, second = ([r["date"], r["meal"]] for r in view["rows"][:2])
        drafts: list[dict[str, Any]] = [
            {"action": "lock", "slots": [first]},
            {"action": "reroll", "slots": [second]},
            {"action": "clear", "slots": [second]},
            {"action": "reroll_all"},
            {"action": "options", "options": {"motto": "asia"}},
            {"action": "options", "options": {"strategy": "cheap"}},
            {"action": "options", "options": {"double_meals": 2}},
            {"action": "options", "options": {"meat": "mostly"}},
            {"action": "options", "options": {"meals": ["mittagessen", "abendessen"]}},
        ]
        if view["left"]:
            drafts.append({"action": "use", "food": view["left"][0]["name"]})
        for draft in drafts:
            await rec.ws_call("plan_draft", proposal_id=view["id"], **draft)
        await rec.ws_call("plan_apply", proposal_id=view["id"])
    finally:
        proposals.random.Random = chance
        _restore(manager, saved[0])
        manager.plan = saved[1]


async def _record_rests(manager: Any, rec: Recorder) -> None:
    """1.9.0, ?rests=1: "Gestern gekocht?", a dish on trial, cooked portions, spoiled food and
    the hints of the rest kitchen – the data as "data@rests" and the answers of its buttons."""
    from custom_components.essensplaner import inventory, leftovers, variants

    saved = _snapshot(manager), copy.deepcopy((manager.plan, manager.trial_recipes))
    try:
        entry = manager.plan["2026-11-03"]["abendessen"]
        for key in ("cooked", "cooked_at", "auto_cooked", "stock_taken"):
            entry.pop(key, None)
        chance = variants.random.Random(3)
        drafts = variants.propose(manager, date(2026, 11, 4), 7, ["abendessen"], 2, chance)
        for day, draft in zip(("2026-11-02", "2026-11-07"), drafts, strict=True):
            trial = manager.add_trial(draft)
            manager.plan_meal(date.fromisoformat(day), "mittagessen", trial, servings=2)
        manager.plan["2026-11-02"]["mittagessen"]["cooked"] = True
        inventory.add(manager, "Lauch", 1, "", best_before="2026-10-30", location="kuehlschrank")
        inventory.add(manager, "Hackfleisch", 400, "g", location="kuehlschrank")
        old = next(i for i in manager.inventory if i["name"] == "Hackfleisch")
        old["added"] = old["updated"] = "2026-10-24T17:00:00+02:00"
        day = date(2026, 11, 2)
        leftovers.add_portions(manager, day, "abendessen", 2, "kuehlschrank")
        soup = leftovers.add_portions(
            manager, day, "abendessen", 3, "gefrierschrank", "Linsensuppe"
        )
        manager.plan.get("2026-11-08", {}).pop("mittagessen", None)
        manager.plan_from_stock(date(2026, 11, 8), "mittagessen", soup["id"], 2)
        data = (await rec._send(rec.client, "data", {}))["result"]
        keys = (
            "plan inventory trial_recipes trial_questions cooked_questions portions kitchen_hints"
        )
        rec.ws_static("data@rests", {k: data[k] for k in keys.split()})
        for trial in data["trial_recipes"]:
            for servings in {2, 4, trial["servings"]}:
                await rec.service("get_recipe", recipe=trial["id"], servings=servings)
        ask = {"date": "2026-11-03", "meal": "abendessen"}
        state = _snapshot(manager), copy.deepcopy((manager.plan, manager.trial_recipes))
        fridge = {"portions": 2, "location": "kuehlschrank"}
        trial_id = data["trial_questions"][0]["id"]
        spoiled = [i["id"] for i in data["inventory"]["items"] if not i["usable"]]
        portion = data["portions"][0]["item_id"]
        for command, params in (
            ("cooked_answer", {**ask, "answer": "yes"}),
            ("cooked_answer", {**ask, "answer": "yes", **fridge}),
            ("cooked_answer", {**ask, "answer": "no"}),
            ("cooked_answer", {**ask, "answer": "move"}),
            ("trial_keep", {"recipe_id": trial_id}),
            ("trial_drop", {"recipe_id": trial_id}),
            ("inventory_still_good", {"ids": spoiled}),
            ("plan_from_stock", {"date": "2026-11-05", "meal": "fruehstueck", "item_id": portion}),
        ):
            rec.admin_only.append(f"-{command}")  # everybody may; no second call
            await rec.ws_call(command, **params)
            _restore(manager, state[0])
            manager.plan, manager.trial_recipes = copy.deepcopy(state[1])
            manager.recipes.pop(trial_id, None)
    finally:
        _restore(manager, saved[0])
        manager.plan, manager.trial_recipes = saved[1]


# 1.11.0, ?ready=1: ready food – (chain, name, brand, pack, regular price, aisle, where it is:
# packs in stock, "favorite", "bought" or "recipe" (one of an older version)). All made up.
READY_FOOD = [
    ("REWE", "Bistro Baguette Salami", "Casa Lunga", "250 g", 2.29, "Tiefkühl", 2),
    ("Lidl", "Fruchtjoghurt Erdbeere", "Wiesental", "500 g", 1.79, "Milch & Käse", 1),
    ("REWE", "Grand Dessert Schoko", "Wiesental", "190 g", None, "Milch & Käse", "favorite"),
    ("Lidl", "Ravioli in Tomatensauce", "Musterhof", "800 g", None, "Vorrat", 1),
    ("REWE", "Lasagne Bolognese", "Casa Lunga", "400 g", 2.99, "Tiefkühl", "bought"),
    ("REWE", "Pizza Salami", "Casa Lunga", "330 g", 2.49, "Tiefkühl", "recipe"),
    ("Lidl", "Milchreis Zimt", "Wiesental", "200 g", 0.45, "Milch & Käse", "recipe"),
]
IMPORT_URL = "https://www.example.org/rezepte/flammkuchen-mit-lauch"
IMPORT_RECIPE = {
    "name": "Flammkuchen mit Lauch und Speck",
    "servings": 4,
    "total_time": 45,
    "tags": ["Hauptgericht", "Ofen"],
    "ingredients": [
        "250 g Mehl",
        "125 ml Wasser",
        "3 EL Öl",
        "200 g Schmand",
        "1 Stange Lauch",
        "125 g Speckwürfel",
        "1 Prise Muskat",
    ],
    "steps": [
        "Mehl, Wasser und Öl verkneten, 20 Minuten ruhen lassen.",
        "Dünn ausrollen, mit Schmand bestreichen, Lauch und Speck darauf verteilen.",
        "Bei 230 Grad 15 Minuten backen.",
    ],
    "image": "https://img.example.org/flammkuchen.jpg",
    "source_url": IMPORT_URL,
}


def _fill_ready(manager: Any) -> list[str]:
    """The ready food of READY_FOOD, two recipes as older versions made them from an article
    (corrected by the update), a waiting import. Returns the product ids."""
    from custom_components.essensplaner import inventory
    from custom_components.essensplaner.products import (
        PICK_BOUGHT,
        product_to_recipe,
        record_pick,
        save_manual,
    )

    store, ids = manager.products, []
    for number, (chain, name, brand, pack, price, aisle, where) in enumerate(READY_FOOD, 1):
        product = save_manual(
            manager,
            {
                "store": chain,
                "name": name,
                "brand": brand,
                "pack": pack,
                "category": aisle,
                "image": f"https://img.example.org/ready-{number}.jpg",
                "favorite": where == "favorite",
                **({"price": price} if price else {}),
            },
        )
        ids.append(product["id"])
        if isinstance(where, int):
            place = "gefrierschrank" if aisle == "Tiefkühl" else "kuehlschrank"
            inventory.add(manager, product_id=product["id"], count=where, location=place)
        elif where == "bought":
            day = date(2026, 11, 2)
            record_pick(manager, product["keys"][0], product["id"], PICK_BOUGHT, day)
        elif where == "favorite":  # only an offer that starts next week
            product["offer"] = {
                "price": 0.49,
                "id": f"ready-{number}",
                "source": "marktguru",
                "valid_from": "2026-11-09",
                "valid_to": "2026-11-14",
            }
        elif where == "recipe":
            recipe = manager.recipes[product_to_recipe(manager, product["id"])["id"]]
            recipe.pop("fixed_v", None)
            recipe["servings"] = manager.default_servings
            if chain == "Lidl":
                recipe["ingredients"][0].pop("product_id")  # lost by an edit
    store.revision += 1
    manager.repair_article_recipes()
    manager.refresh_proposals(notify=False)
    return ids


async def _record_ready(manager: Any, rec: Recorder) -> None:
    """1.11.0, ?ready=1: ready food in the stock, as recipes and as proposals, "Neue Rezepte
    prüfen" – the data as "data@ready"; the changes are done by the harness itself."""
    store = manager.products
    saved = _snapshot(manager), copy.deepcopy((manager.plan, manager.recipes))
    before = copy.deepcopy(store.data)
    try:
        ids = _fill_ready(manager)
        recipe, created = manager.upsert_imported_recipe(copy.deepcopy(IMPORT_RECIPE))
        answer = {"recipe": manager.recipe_view(recipe), "created": created, "review": True}
        rec.services.setdefault("import_recipe", []).append(
            {"params": {"url": IMPORT_URL}, "result": json.loads(json.dumps(answer, default=str))}
        )
        data = (await rec._send(rec.client, "data", {}))["result"]
        keys = "recipes recipe_costs recipe_rough review inventory"
        rec.ws_static("data@ready", {k: data[k] for k in keys.split() if k in data})
        for card in (*data["review"]["items"], *data["review"]["fixed"]):
            await rec.service("get_recipe", recipe=card["id"])
        for pid in ids:
            await rec.ws_call("product_detail", product_id=pid)
        for query in ("salami", "dessert"):
            await rec.ws_call("products", kind="all", sort="price", offset=0, limit=60, query=query)
        first = data["review"]["items"][-1]["id"]
        for command, params in (
            ("review", {"ids": [first], "action": "release"}),
            ("review_settings", {"products": True}),
            ("product_to_recipe", {"product_id": ids[0]}),
        ):
            rec.admin_only.append(f"-{command}")  # everybody may; no second call
            await rec.ws_call(command, **params)
    finally:
        manager.review_recipes.clear()
        manager.review_rejected.clear()
        _restore(manager, saved[0])
        manager.plan, manager.recipes = saved[1]
        store.data = before
        store._reindex()
        manager._article_index = None


async def _record_changes(hass: Any, manager: Any, rec: Recorder) -> None:
    """Samples of answers of changing services (the data above stays as recorded)."""
    await _record_proposals(manager, rec)
    await _record_rests(manager, rec)
    await _record_ready(manager, rec)
    await rec.service("replan_meal", date="2026-11-09", meal="abendessen")
    await rec.service("auto_plan", start_date="2026-11-11", days=5, meals=["abendessen"])
    await rec.service("generate_shopping_list", start_date="2026-11-04", days=7)
    await rec.service("assign_shopping_stores")


# 1.5.1: the people at the table. "Alex" is the admin and "Sam" the user without admin
# rights of the test instance (?user=Sam&admin=0), "Oma" has no login. All made up.
TASTES = {
    "Alex": {
        "cuisines": ["italienisch", "asiatisch"],
        "flavors": ["scharf", "cremig"],
        "favorites": ["Lasagne"],
        "dislikes": ["Rosenkohl"],
    },
    "Sam": {
        "cuisines": ["italienisch"],
        "flavors": ["mild"],
        "dislikes": ["Pilze", "Oliven"],
        "allergies": ["nuesse"],
        "favorites": ["Pfannkuchen"],
    },
    "Oma": {"allergies": ["fisch"], "favorites": ["Rindergulasch"], "dislikes": ["Kürbis"]},
}
FAVORITE_DISHES = {"Alex": ["Spaghetti Bolognese"], "Sam": ["Pizza Margherita", "Lasagne"]}
SAM_RECEIPT = {
    "store": "Netto",
    "date": "2026-11-03",
    "total": 4.07,
    "items": [
        {"name": "NATURJOGHURT 500G", "key": "joghurt", "price": 1.19, "amount": 500, "unit": "g"},
        {"name": "ZWIEBELN 1KG", "key": "zwiebel", "price": 1.29, "amount": 1, "unit": "kg"},
        {"name": "LAUCH", "key": "lauch", "price": 0.99, "amount": 1, "unit": "Stück"},
        {"name": "BROETCHEN", "price": 0.60},
    ],
}


async def _fill_people(hass: Any, manager: Any) -> None:
    """Tastes of the two test users and of a person without login, a receipt of Sam."""
    from custom_components.essensplaner.people import (
        add_person,
        async_refresh_users,
        save_person,
        set_favorite_recipe,
    )
    from custom_components.essensplaner.receipts import async_save_receipt

    ids: dict[str, str] = {}
    users = {}
    for user in await hass.auth.async_get_users():
        if user.system_generated:
            continue
        name = "Alex" if user.is_admin else "Sam"
        await hass.auth.async_update_user(user, name=name)
        ids[name] = user.id
        users[name] = user
    await async_refresh_users(manager)
    ids["Oma"] = add_person(manager, "Oma")
    recipes = {r.get("name"): rid for rid, r in manager.recipes.items()}
    for name, taste in TASTES.items():
        if name in ids:
            save_person(manager, ids[name], taste)
    for name, dishes in FAVORITE_DISHES.items():
        for dish in dishes:
            if name in ids and dish in recipes:
                set_favorite_recipe(manager, ids[name], recipes[dish], True)
    if "Sam" in users:
        await async_save_receipt(manager, json.loads(json.dumps(SAM_RECEIPT)), users["Sam"])
    await hass.async_block_till_done()


async def _record_people(rec: Recorder) -> None:
    """The people as the admin sees them and – "<command>@reader" – what differs for a user
    without admin rights (index.html answers these with ?admin=0; "me@reader": the "me" of
    essensplaner/data)."""
    await rec.ws_call("people")
    for command, params in (("people", {}), ("receipts", {"limit": 50})):
        msg = await rec._send(rec.reader, command, params)
        rec.ws_static(f"{command}@reader", msg.get("result") or {}, **params)
    msg = await rec._send(rec.reader, "data", {})
    rec.ws_static("me@reader", (msg.get("result") or {}).get("me"))


async def test_make_dump(
    hass, hass_ws_client, hass_read_only_access_token, aioclient_mock, freezer
) -> None:
    """Fill a test instance and write dev/harness/data.json."""
    from homeassistant.setup import async_setup_component
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.essensplaner.const import (
        CONF_BUDGET,
        CONF_DEFAULT_MEAL,
        CONF_DEFAULT_SERVINGS,
        CONF_ENABLED_MEALS,
        CONF_IMPORT_STARTER,
        CONF_OFFERS_SOURCE,
        CONF_PANTRY,
        CONF_REGISTER_INTENTS,
        CONF_SHOW_PANEL,
        CONF_STOCK_SHOPPING_ASK,
        CONF_WATCHLIST,
        DOMAIN,
    )

    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(datetime.fromisoformat(NOW))
    _mock_marktguru(aioclient_mock)
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Essensplaner",
        data={CONF_IMPORT_STARTER: True},
        options={
            CONF_DEFAULT_SERVINGS: 2,
            CONF_DEFAULT_MEAL: "abendessen",
            CONF_ENABLED_MEALS: ["fruehstueck", "mittagessen", "abendessen"],
            CONF_PANTRY: "Salz, Pfeffer, Wasser, Öl, Zucker, Mehl",
            CONF_REGISTER_INTENTS: True,
            CONF_SHOW_PANEL: True,
            CONF_OFFERS_SOURCE: "marktguru",
            CONF_WATCHLIST: "Butter, Kaffee",
            CONF_BUDGET: 90.0,
            # 1.8.0: bought things wait for "🏠 Einräumen" (index.html ?stockask=0: off)
            CONF_STOCK_SHOPPING_ASK: True,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    manager = entry.runtime_data

    rec = Recorder(
        hass, await hass_ws_client(hass), await hass_ws_client(hass, hass_read_only_access_token)
    )
    await _fill(hass, manager, rec)
    await _fill_people(hass, manager)
    await _record(hass, manager, rec)
    await _record_people(rec)
    await _record_changes(hass, manager, rec)

    states = {
        state.entity_id: {
            "entity_id": state.entity_id,
            "state": state.state,
            "attributes": json.loads(json.dumps(dict(state.attributes), default=str)),
        }
        for state in hass.states.async_all()
        if state.entity_id.startswith(
            ("zone.", "todo.", "sensor.essensplaner", "calendar.essensplaner")
        )
    }
    dump = {
        "generated_for": NOW,
        "now": NOW,
        "admin_only": sorted(f"essensplaner/{c}" for c in rec.admin_only if not c.startswith("-")),
        "ws": rec.ws,
        "services": rec.services,
        "states": states,
    }
    dump = offline_images(json.loads(json.dumps(dump, default=str)))
    OUT.write_text(json.dumps(dump, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size = OUT.stat().st_size / 1024
    print(
        f"\n{OUT.relative_to(REPO)}: {size:.0f} kB, {sum(len(v) for v in rec.ws.values())} websocket and "
        f"{sum(len(v) for v in rec.services.values())} service answers"
    )
    for line in rec.failed:
        print(f"  not answered: {line[:200]}")


if __name__ == "__main__":
    sys.exit(
        pytest.main([__file__, "-q", "-s", "-p", "no:cacheprovider", "--no-header", *sys.argv[1:]])
    )
