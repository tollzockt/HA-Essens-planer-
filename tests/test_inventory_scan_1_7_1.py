"""1.7.1: the stock from photos (inventory_scan.py) and answers the AI cut off (ai_too_long).

The setup: config and media folders of its own (tmp), Wednesday 2026-11-04, 10:00."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import ai, inventory, inventory_scan
from custom_components.essensplaner.const import DOMAIN

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\x00" * 200
TASK = "ai_task.bild_leser"
CUT_OFF = "Claude reached the output token limit before completing the response"
SHELF = {
    "items": [
        {"name": "Gehackte Tomaten", "count": 2, "amount": 400, "unit": "g"},
        {"name": "Spaghetti", "count": 1, "amount": 1, "unit": "kg", "best_before": "12.03.2027"},
        {"name": "Zwiebeln", "count": 3, "amount": None, "unit": None},
        {"name": "Gehackte  Tomaten", "count": 1, "amount": 400, "unit": "g"},
        {"name": "", "count": 4},
        "Unsinn",
    ]
}


@pytest.fixture
async def manager(hass: HomeAssistant, freezer, tmp_path: Path) -> Any:
    hass.config.config_dir = str(tmp_path / "config")
    hass.config.media_dirs = {"local": str(tmp_path / "media")}
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(datetime.fromisoformat("2026-11-04T10:00:00+01:00"))
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"import_starter_recipes": False},
        options={"show_panel": False, "register_intents": False, "ai_entity": TASK},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


def _fake_ai(hass: HomeAssistant, answer: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def handler(call: ServiceCall) -> dict[str, Any]:
        calls.append(dict(call.data))
        if isinstance(answer, Exception):
            raise answer
        return answer

    hass.services.async_register(
        "ai_task", "generate_data", handler, supports_response=SupportsResponse.ONLY
    )
    hass.states.async_set(TASK, "unknown")
    return calls


def test_parse_items_counts_packs_and_merges() -> None:
    """count × pack size in base units, pieces without a size, the same thing adds up,
    rubbish is left out. 1.8.0: the rows keep count and pack (the same pack adds counts)."""
    assert inventory_scan.parse_items(SHELF) == [
        {
            "name": "Gehackte Tomaten",
            "count": 3,
            "pack": 400.0,
            "amount": 1200.0,
            "unit": "g",
            "best_before": None,
        },
        {
            "name": "Spaghetti",
            "count": 1,
            "pack": 1000.0,
            "amount": 1000.0,
            "unit": "g",
            "best_before": "2027-03-12",
        },
        {
            "name": "Zwiebeln",
            "count": 3,
            "pack": None,
            "amount": 3.0,
            "unit": "",
            "best_before": None,
        },
    ]
    assert inventory_scan.parse_items(
        [{"name": "Milch", "count": "x", "amount": 1, "unit": "l"}]
    ) == [
        {
            "name": "Milch",
            "count": 1,
            "pack": 1000.0,
            "amount": 1000.0,
            "unit": "ml",
            "best_before": None,
        }
    ]
    with pytest.raises(ValueError):
        inventory_scan.parse_items({"text": "nichts"})


async def test_scan_sends_only_the_photo_and_deletes_it(
    hass: HomeAssistant, manager: Any, tmp_path: Path
) -> None:
    """Only the photo and the fixed instructions go to the AI Task; the proposal knows the
    place and what the stock already holds; the photo is gone afterwards; nothing is stored."""
    inventory.add(manager, "Spaghetti", amount=500, unit="g")
    calls = _fake_ai(hass, {"data": SHELF})
    upload = await manager.receipts.async_add_upload(JPEG, "image/jpeg", "regal.jpg")
    image = tmp_path / "config" / ".storage" / "essensplaner_receipts" / upload["file"]
    assert image.is_file()
    result = await inventory_scan.async_scan(hass, manager, upload["id"])
    assert calls == [
        {
            "task_name": "Essensplaner Vorrat",
            "entity_id": TASK,
            "instructions": inventory_scan.AI_INSTRUCTIONS,
            "attachments": [
                {
                    "media_content_id": manager.receipts.media_content_id(upload),
                    "media_content_type": "image/jpeg",
                }
            ],
        }
    ]
    rows = {r["name"]: r for r in result["items"]}
    assert result["count"] == 3
    assert rows["Gehackte Tomaten"]["text"] == "1,2 kg Gehackte Tomaten"
    assert rows["Gehackte Tomaten"]["have"] is None
    assert rows["Spaghetti"]["have"] == "500 g"
    assert rows["Zwiebeln"]["location"] in inventory.LOCATIONS
    await hass.async_block_till_done()
    assert not image.exists() and manager.receipts.upload(upload["id"]) is None
    assert [i["name"] for i in manager.inventory] == ["Spaghetti"]  # only the review stores


async def test_scan_errors(hass: HomeAssistant, manager: Any) -> None:
    """A cut-off answer says how to raise the limit; nothing recognised, no upload, no AI."""

    async def code(upload_id: str) -> str:
        with pytest.raises(ServiceValidationError) as err:
            await inventory_scan.async_scan(hass, manager, upload_id)
        return str(err.value.translation_key)

    assert await code("0123456789abcdef") == "receipt_upload_not_found"
    upload = await manager.receipts.async_add_upload(JPEG, "image/jpeg")
    assert await code(upload["id"]) == "ai_unavailable"  # no such entity yet
    upload = await manager.receipts.async_add_upload(JPEG, "image/jpeg")
    _fake_ai(hass, HomeAssistantError(CUT_OFF))
    with pytest.raises(ServiceValidationError) as err:
        await inventory_scan.async_scan(hass, manager, upload["id"])
    assert err.value.translation_key == "ai_too_long"
    from custom_components.essensplaner.manager import error_message

    assert "8000" in error_message(err.value) and TASK in error_message(err.value)
    hass.services.async_remove("ai_task", "generate_data")
    _fake_ai(hass, {"data": {"items": []}})
    upload = await manager.receipts.async_add_upload(JPEG, "image/jpeg")
    assert await code(upload["id"]) == "inventory_scan_empty"
    hass.services.async_remove("ai_task", "generate_data")
    _fake_ai(hass, {"data": "Ich sehe ein Regal."})
    upload = await manager.receipts.async_add_upload(JPEG, "image/jpeg")
    assert await code(upload["id"]) == "ai_invalid"


async def test_websockets_scan_and_add_many(
    hass: HomeAssistant, manager: Any, hass_ws_client
) -> None:
    """The panel: scan → review → inventory_add_many (one row that fails does not stop the
    rest)."""
    _fake_ai(hass, {"data": SHELF})
    upload = await manager.receipts.async_add_upload(JPEG, "image/jpeg")
    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "essensplaner/inventory_scan", "upload_id": upload["id"]}
    )
    msg = await client.receive_json()
    assert msg["success"] and [i["name"] for i in msg["result"]["items"]] == [
        "Gehackte Tomaten",
        "Spaghetti",
        "Zwiebeln",
    ]
    items = [
        {k: row[k] for k in ("name", "amount", "unit", "location", "best_before")}
        for row in msg["result"]["items"]
    ]
    items.append({"name": "Kaputt", "amount": 1, "unit": "", "location": "mond"})
    await client.send_json({"id": 2, "type": "essensplaner/inventory_add_many", "items": items})
    msg = await client.receive_json()
    assert msg["success"]
    assert [i["text"] for i in msg["result"]["added"]] == [
        "1,2 kg Gehackte Tomaten",
        "1 kg Spaghetti",
        "3 Zwiebeln",
    ]
    assert [f["name"] for f in msg["result"]["failed"]] == ["Kaputt"]
    assert msg["result"]["inventory"]["count"] == 3
    stored = {i["name"]: i for i in manager.inventory}
    assert stored["Spaghetti"]["best_before"] == "2027-03-12"
    assert stored["Gehackte Tomaten"]["amount"] == 1200.0


def test_too_long_is_recognised() -> None:
    assert ai.too_long(CUT_OFF)
    assert ai.too_long(HomeAssistantError("stop_reason: max_tokens"))
    assert not ai.too_long("Sorry, there was a problem talking to Anthropic")
    assert not ai.too_long(None)
