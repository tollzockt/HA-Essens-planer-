"""The stock from photos (1.7.1): a photo of the shelf, the fridge or the shopping on the
table → the AI Task entity lists what it sees → the user reviews the list → the stock.

Only the photo and the fixed German instructions are sent – nothing about the user (no
stock, plan, prices or names). The photo is a pending upload of the receipts (POST
/api/essensplaner/receipt_upload) and is deleted as soon as the AI has read it. The AI is the
one that reads receipt photos (only AI Tasks take attachments). Nothing is stored before the
user confirms: the scan answers a proposal, add_many() writes what was picked.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import voluptuous as vol

from . import ai, inventory
from .const import DOMAIN
from .ingredients import fold

if TYPE_CHECKING:
    from .manager import EssensplanerManager

_LOGGER = logging.getLogger(__name__)

AI_TASK_NAME = "Essensplaner Vorrat"
# seconds the AI Task entity may take for one photo (local models are slow)
AI_TIMEOUT = 240
MAX_FOUND = 40  # things per photo (keeps the answer short – see ai.too_long)
MAX_ADD = 60  # things per confirmation
MAX_COUNT = 99

# German instructions for the AI Task entity: only the photo is attached
AI_INSTRUCTIONS = (
    "Auf dem angehängten Foto sind Lebensmittel und Vorräte zu sehen (Vorratsregal, "
    "Kühlschrank, Gefrierfach oder ein Einkauf auf dem Tisch). Liste auf, was du sicher "
    "erkennst. Antworte NUR mit einem JSON-Objekt, kompakt in einer Zeile, ohne Erklärung "
    'und ohne Markdown, genau in dieser Form: {"items": [{"name": "Gehackte Tomaten", '
    '"count": 2, "amount": 400, "unit": "g", "best_before": null}]}. Regeln: name ist die '
    "deutsche Bezeichnung ohne Marke (z. B. „Spaghetti“, „Passierte Tomaten“, „Milch“); "
    "count ist die Anzahl gleicher Packungen oder Stücke; amount und unit sind der Inhalt "
    "EINER Packung, nur wenn er lesbar oder eindeutig ist (unit: g, kg, ml oder l), sonst "
    "beide null; best_before nur, wenn ein Haltbarkeitsdatum lesbar ist (TT.MM.JJJJ), sonst "
    "null; Gleiches zusammenfassen; nur Lebensmittel, Getränke, Drogerie- und "
    f"Haushaltswaren; höchstens {MAX_FOUND} Einträge; nichts erfinden – was du nicht sicher "
    "erkennst, weglassen."
)

_WEIGHT_UNITS = frozenset({"g", "kg", "ml", "l"})


def _error(key: str, **placeholders: Any) -> ServiceValidationError:
    from .manager import _error as error

    return error(key, **placeholders)


def _count(value: Any) -> int:
    number = inventory._number(value)
    if number is None or number < 1:
        return 1
    return int(min(MAX_COUNT, round(number)))


def parse_items(answer: Any) -> list[dict[str, Any]]:
    """The things of an AI answer ({"items": [...]} or the bare list) as
    [{name, count, pack, amount, unit, best_before}] in base units – pack is the content of
    one pack (None when unknown), the amount the whole of it (2 packs of 400 g: count 2,
    pack 400, amount 800; no pack size: the count in pieces). The same name in the same
    unit with the same pack and date adds up its counts; rubbish (no name, not a dict) is
    left out. At most MAX_FOUND."""
    rows = answer.get("items") if isinstance(answer, dict) else answer
    if not isinstance(rows, list):
        raise ValueError("no items")
    found: dict[tuple[str, str, float | None, str | None], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = " ".join(str(row.get("name") or "").split())[: inventory.NAME_MAX]
        if not name:
            continue
        count = _count(row.get("count"))
        unit = str(row.get("unit") or "").strip().lower()
        size = inventory._number(row.get("amount"))
        pack: float | None = None
        base = ""
        if unit in _WEIGHT_UNITS and size is not None and 0 < size <= inventory.MAX_AMOUNT:
            try:
                pack, base = inventory._unit(size, unit)
            except ServiceValidationError:
                pack, base = None, ""
        amount = min(count * pack, inventory.MAX_AMOUNT) if pack else float(count)
        until = inventory._day(row.get("best_before")) if row.get("best_before") else None
        key = (fold(name), base, pack, until)
        if key in found:
            same = found[key]
            same["count"] = min(MAX_COUNT, same["count"] + count)
            same["amount"] = min(inventory.MAX_AMOUNT, same["amount"] + amount)
            continue
        if len(found) >= MAX_FOUND:
            break
        found[key] = {
            "name": name,
            "count": count,
            "pack": pack,
            "amount": amount,
            "unit": base,
            "best_before": until,
        }
    return list(found.values())


def proposal(manager: EssensplanerManager, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The found things for the review: plus text ("800 g Gehackte Tomaten"), pack_text
    ("400 g" | None), location (the guessed place), location_label and have (what the stock
    already holds of it, e.g. "400 g" – such a row is not ticked in the panel: nothing is
    counted twice)."""
    rows: list[dict[str, Any]] = []
    for item in items:
        place = inventory.guess_location(
            item["name"], inventory._category(item["name"], item["unit"])
        )
        there = inventory.find_all(manager, item["name"])
        rows.append(
            {
                **item,
                "text": inventory.item_text({**item, "note": ""}),
                "pack_text": inventory.pack_text(item.get("pack"), item["unit"]),
                "location": place,
                "location_label": inventory.LOCATION_LABELS[place],
                "have": ", ".join(inventory.amount_text(i) for i in there[:3]) or None,
            }
        )
    return rows


async def async_scan(
    hass: HomeAssistant, manager: EssensplanerManager, upload_id: str
) -> dict[str, Any]:
    """Let the AI Task entity read an uploaded photo: {items (proposal()), count}. The
    photo is deleted afterwards. Errors: receipt_upload_not_found, inventory_scan_no_ai,
    ai_unavailable, ai_failed, ai_too_long, ai_invalid, inventory_scan_empty."""
    from . import receipts

    store = manager.receipts
    upload = store.upload(upload_id)
    if upload is None:
        raise _error("receipt_upload_not_found", upload_id=upload_id)
    if not str(upload.get("content_type") or "").startswith("image/"):
        raise _error("inventory_scan_no_image")
    entity = receipts.ai_entity(manager)
    if not entity:
        raise _error("inventory_scan_no_ai")
    if not receipts.ai_available(hass, entity):
        raise _error("ai_unavailable", entity=entity)
    token = ai.AI_ACTIVE.set(True)  # no Essensplaner tools meanwhile
    try:
        async with asyncio.timeout(AI_TIMEOUT):
            response = await hass.services.async_call(
                "ai_task",
                "generate_data",
                {
                    "task_name": AI_TASK_NAME,
                    "entity_id": entity,
                    "instructions": AI_INSTRUCTIONS,
                    "attachments": [
                        {
                            "media_content_id": store.media_content_id(upload),
                            "media_content_type": upload["content_type"],
                        }
                    ],
                },
                blocking=True,
                return_response=True,
            )
    except TimeoutError as err:
        raise _error(
            "ai_failed", entity=entity, error=f"keine Antwort nach {AI_TIMEOUT} s"
        ) from err
    except (HomeAssistantError, vol.Invalid) as err:
        if ai.too_long(err):
            raise _error("ai_too_long", entity=entity) from err
        raise _error(
            "ai_failed", entity=entity, error=ai._short(err) or type(err).__name__
        ) from err
    finally:
        ai.AI_ACTIVE.reset(token)
        await _async_drop(manager, upload_id)
    try:
        items = parse_items(ai.parse_answer(ai.MODE_AI_TASK, response, entity))
    except (ValueError, TypeError) as err:
        _LOGGER.debug("Unreadable stock answer of %s", entity)
        raise _error("ai_invalid", entity=entity) from err
    if not items:
        raise _error("inventory_scan_empty")
    rows = proposal(manager, items)
    return {"items": rows, "count": len(rows)}


async def _async_drop(manager: EssensplanerManager, upload_id: str) -> None:
    """Forget the photo: it was only needed for the AI."""
    from .receipts import MEDIA_SUBDIR

    store = manager.receipts
    upload = store.data["uploads"].pop(upload_id, None)
    if not isinstance(upload, dict) or not upload.get("file"):
        return
    store.save_later()
    try:
        await store.async_delete_files([f"{MEDIA_SUBDIR}/{upload['file']}"])
    except OSError:  # the cleanup of old uploads removes it later
        _LOGGER.debug("Stock photo %s not deleted", upload_id)


def add_many(manager: EssensplanerManager, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Put the reviewed things into the stock (inventory.add() each, the name as it is;
    count × pack when both are given, else the amount): {added (item views), failed
    [{name, error}]}. One change event for all."""
    from .manager import error_message

    added: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for row in items[:MAX_ADD]:
        name = str(row.get("name") or "").strip()
        try:
            item = inventory.add(
                manager,
                name,
                amount=row.get("amount"),
                unit=row.get("unit"),
                location=row.get("location"),
                best_before=row.get("best_before"),
                pack=row.get("pack"),
                count=row.get("count"),
                notify=False,
                parse=False,
            )
        except HomeAssistantError as err:
            failed.append({"name": name, "error": error_message(err)})
            continue
        if item not in added:
            added.append(item)
    if added:
        manager._changed("inventory")
    return {"added": [inventory.item_view(manager, i) for i in added], "failed": failed}


# ----------------------------------------------------------------------
# Websocket (the panel's "📷 Foto" in the stock view; every signed-in user)
# ----------------------------------------------------------------------


@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/inventory_scan", vol.Required("upload_id"): str}
)
@websocket_api.async_response
async def ws_inventory_scan(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """What the AI sees on an uploaded photo: async_scan()."""
    if (manager := inventory._ws_manager(hass, connection, msg)) is None:
        return
    try:
        result = await async_scan(hass, manager, msg["upload_id"])
    except HomeAssistantError as err:
        inventory._ws_error(connection, msg, err)
        return
    connection.send_result(msg["id"], result)


_ROW = vol.Schema(
    {
        vol.Required("name"): str,
        vol.Optional("count"): inventory._WS_AMOUNT,
        vol.Optional("pack"): inventory._WS_PACK,
        vol.Optional("amount"): inventory._WS_AMOUNT,
        vol.Optional("unit"): inventory._WS_TEXT,
        vol.Optional("location"): inventory._WS_TEXT,
        vol.Optional("best_before"): inventory._WS_TEXT,
    },
    extra=vol.REMOVE_EXTRA,
)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/inventory_add_many",
        vol.Required("items"): vol.All([_ROW], vol.Length(min=1, max=MAX_ADD)),
    }
)
@callback
def ws_inventory_add_many(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Put several things into the stock: add_many() plus inventory (the view)."""
    if (manager := inventory._ws_manager(hass, connection, msg)) is None:
        return
    result = add_many(manager, msg["items"])
    connection.send_result(msg["id"], {**result, "inventory": inventory.view(manager)})


@callback
def async_setup_inventory_scan_websocket(hass: HomeAssistant) -> None:
    """Register the websocket commands of the stock photos."""
    websocket_api.async_register_command(hass, ws_inventory_scan)
    websocket_api.async_register_command(hass, ws_inventory_add_many)
