"""1.8.0: the stock in packs (count × pack), several best-before dates as one group, one
pack a tap, minimum stock rules that fill the shopping list, and ticked-off shopping into
the stock with a choice ("🏠 Einräumen").

The setup: no starter recipes, Wednesday 2026-11-04, 10:00 (Europe/Berlin). Fictional data
only."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import inventory, inventory_scan
from custom_components.essensplaner.const import DOMAIN
from custom_components.essensplaner.options_schema import FIELDS, SECTION_STORES
from custom_components.essensplaner.products import save_manual
from custom_components.essensplaner.quantity import text as quantity_text

PANTRY = inventory.LOCATION_PANTRY
FRIDGE = inventory.LOCATION_FRIDGE
FREEZER = inventory.LOCATION_FREEZER


@pytest.fixture
async def manager(hass: HomeAssistant, freezer, tmp_path: Path) -> Any:
    hass.config.config_dir = str(tmp_path / "config")
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(datetime.fromisoformat("2026-11-04T10:00:00+01:00"))
    assert await async_setup_component(hass, "homeassistant", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"import_starter_recipes": False},
        options={"show_panel": False, "register_intents": False},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry.runtime_data


def _options(monkeypatch: pytest.MonkeyPatch, manager: Any, **options: Any) -> None:
    """Options without a reload (the stock is kept in memory)."""
    merged = {**manager.entry.data, **manager.entry.options, **options}
    monkeypatch.setattr(type(manager), "options", property(lambda self: merged))


def _group(manager: Any, name: str) -> dict[str, Any] | None:
    return next(
        (g for g in inventory.view(manager)["groups"] if g["name"] == name),
        None,
    )


def _rows(manager: Any, name: str) -> list[dict[str, Any]]:
    return sorted((i for i in manager.inventory if i["name"] == name), key=inventory._use_first)


def _code(call: Any) -> str:
    with pytest.raises(ServiceValidationError) as err:
        call()
    return str(err.value.translation_key)


def _rule_items(manager: Any) -> list[dict[str, Any]]:
    return [i for i in manager.shopping if i.get("stock_rule")]


# ----------------------------------------------------------------------
# Rows: count × pack
# ----------------------------------------------------------------------


async def test_count_times_pack_add_merge_and_legacy(hass: HomeAssistant, manager: Any) -> None:
    """count × pack is the amount (the pack converted like the amount); rows add up when
    the packs agree, a row without a pack takes the new one, another pack is another row."""
    noodles = inventory.add(manager, "Spätzle", unit="g", pack=400, count=3)
    assert (noodles["amount"], noodles["unit"], noodles["pack"]) == (1200.0, "g", 400.0)
    assert inventory.add(manager, "Spätzle", unit="g", pack=400, count=1) is noodles
    assert noodles["amount"] == 1600.0
    # no pack given: the same row (the pack stays)
    assert inventory.add(manager, "Spätzle", amount=150, unit="g") is noodles
    assert (noodles["amount"], noodles["pack"]) == (1750.0, 400.0)
    # another pack: another row
    other = inventory.add(manager, "Spätzle", unit="g", pack=500, count=1)
    assert other is not noodles and other["amount"] == 500.0
    # the pack is given in the entered unit
    flour = inventory.add(manager, "Mehl", unit="kg", pack=1, count=2)
    assert (flour["amount"], flour["unit"], flour["pack"]) == (2000.0, "g", 1000.0)
    eggs = inventory.add(manager, "Eier", unit="Stück", pack=10, count=2)
    assert (eggs["amount"], eggs["unit"], eggs["pack"]) == (20.0, "", 10.0)
    # a pack alone is one pack; a pack of one can is no pack
    milk = inventory.add(manager, "Milch", unit="l", pack=1)
    assert (milk["amount"], milk["unit"], milk["pack"]) == (1000.0, "ml", 1000.0)
    cans = inventory.add(manager, "Mais", unit="Dose", pack=1, count=3)
    assert (cans["amount"], cans["unit"], cans["pack"]) == (3.0, "Dose", None)
    # without a pack the count is the amount
    onions = inventory.add(manager, "Zwiebeln", count=3)
    assert (onions["amount"], onions["unit"], onions["pack"]) == (3.0, "", None)

    # a row stored before 1.8.0 (no pack) takes the pack of what is added to it
    manager.inventory.extend(
        inventory.load(
            [
                {"id": "alt1", "name": "Reis", "amount": 1000, "unit": "g"},
                {"id": "alt2", "name": "Linsen", "amount": 500, "unit": "g", "pack": "abc"},
                {"id": "alt3", "name": "Nudeln", "amount": 500, "unit": "g", "pack": -2},
                {"id": "alt4", "name": "Grieß", "amount": 500, "unit": "g", "pack": "250"},
                {"id": "alt5", "name": "Zucker", "amount": 5, "unit": "g", "pack": 1e9},
            ]
        )
    )
    stored = {i["id"]: i["pack"] for i in manager.inventory if i["id"].startswith("alt")}
    assert stored == {
        "alt1": None,
        "alt2": None,
        "alt3": None,
        "alt4": 250.0,
        "alt5": inventory.MAX_AMOUNT,
    }
    rice = inventory.add(manager, "Reis", unit="g", pack=500, count=1)
    assert rice["id"] == "alt1"
    assert (rice["amount"], rice["pack"]) == (1500.0, 500.0)
    assert inventory.item_view(manager, rice)["pack_text"] == "500 g"

    # update(): the pack in the unit of the amount, "" clears it
    changed = inventory.update(manager, rice["id"], {"amount": 2, "unit": "kg", "pack": 0.5})
    assert (changed["amount"], changed["unit"], changed["pack"]) == (2000.0, "g", 500.0)
    assert inventory.update(manager, rice["id"], {"pack": 250})["pack"] == 250.0
    assert inventory.update(manager, rice["id"], {"pack": ""})["pack"] is None
    assert inventory.update(manager, rice["id"], {"pack": 400})["pack"] == 400.0
    assert inventory.update(manager, rice["id"], {"pack": None})["pack"] is None
    assert _code(lambda: inventory.add(manager, "Reis", pack=400, count=-1)) == (
        "inventory_amount_invalid"
    )
    assert _code(lambda: inventory.add(manager, "Reis", unit="g", pack=400, count=0)) == (
        "inventory_amount_invalid"
    )


async def test_pack_of_a_product_and_unit_change(hass: HomeAssistant, manager: Any) -> None:
    """A product without an amount is one pack of it; a row in cans that becomes its weight
    keeps its pack in the new unit."""
    product = save_manual(
        manager,
        {"store": "Aldi Süd", "name": "Eierspätzle", "pack": "500 g", "price": 1.49},
    )
    row = inventory.add(manager, product_id=product["id"])
    assert (row["amount"], row["unit"], row["pack"]) == (500.0, "g", 500.0)
    row = inventory.add(manager, product_id=product["id"], count=2)
    assert (row["amount"], row["pack"]) == (1500.0, 500.0)

    cans = inventory.add(manager, "Tomaten", amount=2, unit="Dose", pack=2)
    assert (cans["unit"], cans["pack"]) == ("Dose", 2.0)
    inventory.consume(manager, "Tomaten", 250, "g")
    assert (cans["amount"], cans["unit"], cans["pack"]) == (550.0, "g", 800.0)


# ----------------------------------------------------------------------
# Groups
# ----------------------------------------------------------------------


def _spaetzle(manager: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Two dated rows of Spätzle: 2 × 400 g until 20.11., 1 × 400 g + 150 g until 6.11."""
    late = inventory.add(manager, "Spätzle", unit="g", pack=400, count=2, best_before="2026-11-20")
    early = inventory.add(
        manager, "Spätzle", amount=550, unit="g", pack=400, best_before="2026-11-06"
    )
    return early, late


async def test_group_view(hass: HomeAssistant, manager: Any) -> None:
    """The rows of a thing at a place in a unit are one group: the total as packs and the
    opened rest, its lots (one per date, the one to use first first), the earliest date
    and the worst state."""
    early, late = _spaetzle(manager)
    inventory.update(manager, late["id"], {"note": "Vom Wochenmarkt"})
    inventory.add(manager, "Butter", amount=150, unit="g", pack=250)
    inventory.add(manager, "Reis", amount=1, unit="kg")
    inventory.add(manager, "Spätzle", amount=400, unit="g", location="Gefrierschrank")
    view = inventory.view(manager)
    assert view["count"] == 5 and len(view["items"]) == 5
    groups = view["groups"]
    assert [(g["name"], g["location"]) for g in groups] == [
        ("Spätzle", PANTRY),  # not ok first
        ("Reis", PANTRY),
        ("Butter", FRIDGE),
        ("Spätzle", FREEZER),
    ]
    group = groups[0]
    assert group["key"] == inventory.group_key(early) == f"{inventory.fold('Spätzle')}|g|{PANTRY}"
    other = ("lots", "rule", "product", "key", "ready", "ready_hint")
    assert {k: group[k] for k in group if k not in other} == {
        "ids": [early["id"], late["id"]],
        "name": "Spätzle",
        "unit": "g",
        "pack": 400.0,
        "pack_text": "400 g",
        "location": PANTRY,
        "location_label": "Vorratsraum",
        "emoji": "🥫",
        "amount": 1350.0,
        "amount_text": "1,35 kg",
        "count": 3,
        "rest": 150.0,
        "rest_text": "150 g",
        "qty_text": "3 × 400 g",
        "step": 400.0,
        "best_before": "2026-11-06",
        "days_left": 2,
        "state": "urgent",
        "note": "Vom Wochenmarkt",
        "category": early["category"],
        "product_id": None,
        # 1.9.0
        "check": False,
        "unusable": 0,
        "dish": None,
    }
    assert group["lots"] == [
        {
            "id": early["id"],
            "amount": 550.0,
            "amount_text": "550 g",
            "count": 1,
            "rest": 150.0,
            "best_before": "2026-11-06",
            "days_left": 2,
            "state": "urgent",
            "added": early["added"],
            "estimated_until": None,
            "usable": True,
            "check": False,
        },
        {
            "id": late["id"],
            "amount": 800.0,
            "amount_text": "800 g",
            "count": 2,
            "rest": 0.0,
            "best_before": "2026-11-20",
            "days_left": 16,
            "state": "ok",
            "added": late["added"],
            "estimated_until": None,
            "usable": True,
            "check": False,
        },
    ]
    assert group["rule"] is None and group["product"] is None
    butter = groups[2]
    assert (butter["count"], butter["rest"], butter["qty_text"], butter["rest_text"]) == (
        0,
        150.0,
        "150 g",
        "150 g",
    )
    rice = groups[1]
    assert (rice["pack"], rice["count"], rice["rest"], rice["rest_text"]) == (None, None, 0, None)
    assert (rice["qty_text"], rice["step"], rice["state"]) == ("1 kg", 100.0, "ok")
    assert view["rules"] == [] and view["shopping_ask"] is False
    assert view["shopping_pending"] == 0
    assert inventory.split_packs(1199.9999, 400) == (3, 0.0)
    assert inventory.split_packs(100, None) == (None, 0.0)


async def test_take_one_pack(hass: HomeAssistant, manager: Any) -> None:
    """− takes one pack, the row to use first first (an emptied row goes; only an opened
    pack left: it goes), + puts one into the last row; without a pack the step."""
    early, late = _spaetzle(manager)
    result = inventory.take(manager, early["id"], -1)
    assert result["taken_text"] == "1 × 400 g" and result["removed"] is False
    assert (early["amount"], late["amount"]) == (150.0, 800.0)
    assert result["group"]["qty_text"] == "2 × 400 g" and result["group"]["rest"] == 150.0
    # the opened rest of the first row and the rest of the pack from the next one
    result = inventory.take(manager, late["id"], -1)
    assert result["taken_text"] == "1 × 400 g"
    assert [r["id"] for r in _rows(manager, "Spätzle")] == [late["id"]]
    assert late["amount"] == 550.0
    assert result["group"]["ids"] == [late["id"]]
    # + goes into the last row (no date / the latest one)
    undated = inventory.add(manager, "Spätzle", unit="g", pack=400, count=1)
    result = inventory.take(manager, late["id"], 2)
    assert result["taken_text"] == "2 × 400 g"
    assert (late["amount"], undated["amount"]) == (550.0, 1200.0)
    assert result["group"]["ids"] == [late["id"], undated["id"]]
    # more than there is: everything goes
    result = inventory.take(manager, undated["id"], -10)
    assert result == {
        "group": None,
        "removed": True,
        "taken_text": "1,75 kg",
    }
    assert _rows(manager, "Spätzle") == []

    butter = inventory.add(manager, "Butter", amount=150, unit="g", pack=250)
    result = inventory.take(manager, butter["id"], -1)
    assert (result["removed"], result["taken_text"]) == (True, "150 g")
    rice = inventory.add(manager, "Reis", amount=1, unit="kg")
    result = inventory.take(manager, rice["id"], -1)
    assert (rice["amount"], result["taken_text"]) == (900.0, "100 g")
    eggs = inventory.add(manager, "Eier", count=4)
    assert inventory.take(manager, eggs["id"], 2)["taken_text"] == "2"
    assert eggs["amount"] == 6.0
    assert _code(lambda: inventory.take(manager, "gibt-es-nicht", -1)) == (
        "inventory_item_not_found"
    )
    assert _code(lambda: inventory.take(manager, rice["id"], 0)) == "inventory_amount_invalid"


# ----------------------------------------------------------------------
# The dialog: save_group()
# ----------------------------------------------------------------------


async def test_save_group(hass: HomeAssistant, manager: Any) -> None:
    """A new group with two dates, an edit that keeps the ids (same date lots add up), a pack
    in kg, the minimum stock with the group, and no lots: the rows go, the rule stays."""
    result = inventory.save_group(
        manager,
        [],
        "Eierspätzle",
        unit="g",
        pack=400,
        lots=[
            {"count": 2, "best_before": "12.12.2026"},
            {"count": 1, "best_before": "2027-01-03"},
            {"count": 0, "best_before": None},
        ],
        minimum=2,
    )
    group = result["group"]
    assert result["removed"] is False
    assert (group["amount"], group["count"], group["qty_text"]) == (1200.0, 3, "3 × 400 g")
    assert [(lot["best_before"], lot["count"]) for lot in group["lots"]] == [
        ("2026-12-12", 2),
        ("2027-01-03", 1),
    ]
    assert group["location"] == PANTRY  # guessed
    rule = group["rule"]
    assert {k: rule[k] for k in ("name", "unit", "pack", "minimum", "minimum_text")} == {
        "name": "Eierspätzle",
        "unit": "g",
        "pack": 400.0,
        "minimum": 2.0,
        "minimum_text": "2 Packungen",
    }
    assert (rule["have"], rule["have_text"], rule["missing"], rule["armed"]) == (
        1200.0,
        "3 Packungen",
        False,
        True,
    )
    assert manager.stock_rules[0]["id"] == rule["id"]
    ids = group["ids"]
    first = next(i for i in manager.inventory if i["id"] == ids[0])
    added = first["added"]

    # edit: two lots of the same date are one row; the first old id is used again
    result = inventory.save_group(
        manager,
        ids,
        "Eierspätzle",
        unit="g",
        pack=400,
        location="Kühlschrank",
        note="Bio",
        lots=[
            {"count": 1, "extra": 150, "best_before": "2026-12-12"},
            {"count": 1, "best_before": "2026-12-12"},
        ],
    )
    group = result["group"]
    assert group["ids"] == [ids[0]]
    assert (group["amount"], group["count"], group["rest"]) == (950.0, 2, 150.0)
    assert (group["location"], group["note"]) == (FRIDGE, "Bio")
    rows = _rows(manager, "Eierspätzle")
    assert len(rows) == 1 and rows[0]["added"] == added
    assert group["rule"]["minimum"] == 2.0  # minimum absent: unchanged

    # renamed and in kg: the pack is converted; the rule follows its thing
    result = inventory.save_group(
        manager,
        [ids[0]],
        "Spätzle",
        unit="kg",
        pack=0.5,
        lots=[{"count": 2}, {"count": 1, "best_before": "2026-12-01"}],
    )
    group = result["group"]
    assert (group["unit"], group["pack"], group["amount"], group["qty_text"]) == (
        "g",
        500.0,
        1500.0,
        "3 × 500 g",
    )
    assert group["ids"][1] == ids[0]  # the dated lot first; the undated one has the old id
    assert group["location"] == FRIDGE  # kept
    assert len(manager.stock_rules) == 1
    assert (manager.stock_rules[0]["name"], manager.stock_rules[0]["pack"]) == ("Spätzle", 500.0)
    assert group["rule"]["minimum_text"] == "2 Packungen"

    # a minimum in the unit without a pack; then none: the rule goes
    result = inventory.save_group(
        manager, group["ids"], "Spätzle", unit="kg", lots=[{"amount": 1.5}], minimum=2
    )
    group = result["group"]
    assert (group["pack"], group["amount"], group["qty_text"]) == (None, 1500.0, "1,5 kg")
    assert (group["rule"]["minimum"], group["rule"]["minimum_text"]) == (2000.0, "2 kg")
    assert group["rule"]["missing"] is True
    listed = _rule_items(manager)
    assert [quantity_text(i) for i in listed] == ["500 g Spätzle"]  # what is missing
    manager.shopping_delete([i["uid"] for i in listed])
    result = inventory.save_group(
        manager, group["ids"], "Spätzle", unit="g", lots=[{"amount": 1500}], minimum=None
    )
    assert result["group"]["rule"] is None and manager.stock_rules == []

    # minimum again, then no lots: the rows go, the rule stays (and the thing is listed)
    result = inventory.save_group(
        manager,
        result["group"]["ids"],
        "Spätzle",
        unit="g",
        pack=500,
        lots=[{"count": 3}],
        minimum=2,
    )
    result = inventory.save_group(
        manager, result["group"]["ids"], "Spätzle", unit="g", pack=500, lots=[{"count": 0}]
    )
    assert result == {"group": None, "removed": True}
    assert _rows(manager, "Spätzle") == []
    assert [r["name"] for r in inventory.view(manager)["rules"]] == ["Spätzle"]
    assert [quantity_text(i) for i in _rule_items(manager)] == ["2 × 500 g Spätzle"]

    # a rule for something that is not at home yet
    result = inventory.save_group(manager, [], "Hefe", unit="Stück", minimum=2)
    assert result == {"group": None, "removed": False}
    assert {r["name"]: r["have_text"] for r in inventory.view(manager)["rules"]} == {
        "Spätzle": "0 Packungen",
        "Hefe": "0",
    }

    # a new group like an existing one adds up with it
    inventory.save_group(manager, [], "Reis", unit="g", lots=[{"amount": 500}])
    result = inventory.save_group(manager, [], "Reis", unit="g", lots=[{"amount": 250}])
    assert result["group"]["amount"] == 750.0 and len(_rows(manager, "Reis")) == 1

    for call, key in (
        (
            lambda: inventory.save_group(manager, [], " ", lots=[{"amount": 1}]),
            "inventory_name_required",
        ),
        (lambda: inventory.save_group(manager, [], "Reis"), "inventory_amount_invalid"),
        (
            lambda: inventory.save_group(
                manager, [], "Reis", lots=[{"amount": 1, "best_before": "bald"}]
            ),
            "inventory_date_invalid",
        ),
        (
            lambda: inventory.save_group(
                manager, [], "Reis", location="Mond", lots=[{"amount": 1}]
            ),
            "inventory_location_invalid",
        ),
        (
            lambda: inventory.save_group(manager, ["weg"], "Reis", lots=[{"amount": 1}]),
            "inventory_item_not_found",
        ),
        (
            lambda: inventory.save_group(
                manager, [], "Reis", product_id="weg", lots=[{"amount": 1}]
            ),
            "product_not_found",
        ),
    ):
        assert _code(call) == key


# ----------------------------------------------------------------------
# Measuring in packs
# ----------------------------------------------------------------------


async def test_consume_and_cook_one_pack(hass: HomeAssistant, manager: Any) -> None:
    """ "1 Packung Spätzle" and a recipe's "1 Pck." are the row's own pack, not a small
    "Päckchen"; a pack of eggs is the box."""
    noodles = inventory.add(manager, "Spätzle", unit="g", pack=400, count=3)
    used = inventory.consume(manager, "1 Packung Spätzle")
    assert used["missing"] is None and used["used"] == [{"name": "Spätzle", "text": "400 g"}]
    assert noodles["amount"] == 800.0 and noodles["pack"] == 400.0
    recipe = manager.add_recipe(
        {"name": "Käsespätzle Test", "servings": 2, "ingredients": "1 Pck. Spätzle\n100 g Käse"}
    )
    manager.mark_cooked(recipe)
    assert noodles["amount"] == 400.0
    eggs = inventory.add(manager, "Eier", unit="Stück", pack=10, count=2)
    inventory.consume(manager, "1 Packung Eier")
    assert eggs["amount"] == 10.0


# ----------------------------------------------------------------------
# Ticked-off shopping
# ----------------------------------------------------------------------


async def test_bought_keeps_the_pack(hass: HomeAssistant, manager: Any) -> None:
    """ "2 × 250 g Butter" ticked off is 500 g in packs of 250 g – with a product and as a
    weight bought twice; untick takes it out again."""
    butter = manager.shopping_add("250 g Butter")
    manager.shopping_set_count(butter["uid"], 2)
    assert quantity_text(butter) == "2 × 250 g Butter"
    manager.shopping_update(butter["uid"], status="completed")
    row = _rows(manager, "Butter")[0]
    assert (row["amount"], row["unit"], row["pack"]) == (500.0, "g", 250.0)
    assert butter["stocked"] == {"id": row["id"], "amount": 500.0, "unit": "g"}
    manager.shopping_update(butter["uid"], status="needs_action")
    assert _rows(manager, "Butter") == []

    product = save_manual(
        manager,
        {"store": "Aldi Süd", "name": "Spaghetti", "pack": "500 g", "price": 0.99},
    )
    pasta = manager.shopping_add("Spaghetti", product_id=product["id"])
    manager.shopping_set_count(pasta["uid"], 2)
    manager.shopping_update(pasta["uid"], status="completed")
    row = _rows(manager, "Spaghetti")[0]
    assert (row["amount"], row["pack"], row["product_id"]) == (1000.0, 500.0, product["id"])
    assert _group(manager, "Spaghetti")["qty_text"] == "2 × 500 g"


async def test_minimum_stock(hass: HomeAssistant, manager: Any) -> None:
    """Below the minimum the thing goes on the shopping list once, with the packs that are
    missing; not again while it is open, a deleted item not before the stock was refilled;
    ticked off it fills the stock in its packs."""
    result = inventory.save_group(
        manager, [], "Spätzle", unit="g", pack=400, lots=[{"count": 3}], minimum=3
    )
    row_id = result["group"]["ids"][0]
    assert _rule_items(manager) == []
    inventory.take(manager, row_id, -2)
    items = _rule_items(manager)
    assert len(items) == 1
    item = items[0]
    rule = manager.stock_rules[0]
    assert item["stock_rule"] == rule["id"] and rule["armed"] is False
    assert quantity_text(item) == "2 × 400 g Spätzle"
    assert item["description"] == "🏠 Mindestbestand"
    view = inventory.view(manager)["rules"][0]
    assert (view["missing"], view["on_list"], view["armed"], view["have_text"]) == (
        True,
        True,
        False,
        "1 Packung",
    )
    # still below, the item is open: no second one
    inventory.take(manager, row_id, -1)
    assert len(_rule_items(manager)) == 1
    # the item is deleted: it does not come back while the stock was not refilled
    manager.shopping_delete([item["uid"]])
    inventory.add(manager, "Spätzle", unit="g", pack=400, count=1)
    assert _rule_items(manager) == []
    assert inventory.view(manager)["rules"][0]["on_list"] is False
    # refilled: armed again – below again: on the list again (one pack missing)
    inventory.add(manager, "Spätzle", unit="g", pack=400, count=2)
    assert rule["armed"] is True and _rule_items(manager) == []
    inventory.take(manager, _rows(manager, "Spätzle")[0]["id"], -1)
    items = _rule_items(manager)
    assert [quantity_text(i) for i in items] == ["400 g Spätzle"]
    # ticked off: into the stock in packs of the rule, the rule is armed again
    manager.shopping_update(items[0]["uid"], status="completed")
    assert _group(manager, "Spätzle")["qty_text"] == "3 × 400 g"
    assert rule["armed"] is True
    # never inside itself
    assert manager._stock_rules_busy is False
    manager._stock_rules_busy = True
    assert inventory.check_rules(manager) is False
    manager._stock_rules_busy = False


async def test_minimum_stock_without_pack(hass: HomeAssistant, manager: Any) -> None:
    """A weight without a pack buys what is missing, pieces get a count; an open item of
    the same thing (from the plan or by hand) is enough; cooking checks the rules too."""
    inventory.save_group(manager, [], "Mehl", unit="g", lots=[{"amount": 1200}], minimum=1000)
    inventory.save_group(manager, [], "Eier", unit="Stück", lots=[{"amount": 10}], minimum=10)
    flour, eggs = (_rows(manager, name)[0] for name in ("Mehl", "Eier"))
    inventory.update(manager, flour["id"], {"amount": 200})
    inventory.update(manager, eggs["id"], {"amount": 4})
    assert sorted(quantity_text(i) for i in _rule_items(manager)) == ["6 Eier", "800 g Mehl"]
    rules = {r["name"]: r for r in inventory.view(manager)["rules"]}
    assert (rules["Mehl"]["minimum_text"], rules["Mehl"]["have_text"]) == ("1 kg", "200 g")
    assert (rules["Eier"]["minimum_text"], rules["Eier"]["have_text"]) == ("10", "4")

    # a minimum for milk; milk is on the list already (by hand)
    manager.shopping_add("Milch")
    inventory.save_group(manager, [], "Milch", unit="l", pack=1, lots=[{"count": 2}], minimum=2)
    milk = _rows(manager, "Milch")[0]
    inventory.take(manager, milk["id"], -1)
    assert [i["summary"] for i in manager.shopping if i["key"] == "milch"] == ["Milch"]

    # cooking takes the stock below the minimum
    recipe = manager.add_recipe(
        {"name": "Reispfanne Test", "servings": 2, "ingredients": "600 g Reis"}
    )
    inventory.save_group(manager, [], "Reis", unit="g", pack=500, lots=[{"count": 2}], minimum=1)
    manager.mark_cooked(recipe)
    assert "500 g Reis" in [quantity_text(i) for i in _rule_items(manager)]

    # rule_set / rule_shop / rule_remove
    rule = next(r for r in manager.stock_rules if r["name"] == "Mehl")
    assert inventory.rule_set(manager, rule["id"], 500)["minimum_text"] == "500 g"
    assert inventory.rule_shop(manager, rule["id"])["stock_rule"] == rule["id"]  # the open one
    reis = next(r for r in manager.stock_rules if r["name"] == "Reis")
    assert inventory.rule_set(manager, reis["id"], 0) is None
    assert all(r["name"] != "Reis" for r in manager.stock_rules)
    # by the row of a group: its rule is made
    rice = _rows(manager, "Reis")[0]
    made = inventory.rule_set(manager, rice["id"], 1)
    assert (made["name"], made["pack"], made["missing"]) == ("Reis", 500.0, True)
    assert inventory.rule_remove(manager, made["id"])["name"] == "Reis"
    assert _code(lambda: inventory.rule_remove(manager, "weg")) == "inventory_rule_not_found"
    assert _code(lambda: inventory.rule_shop(manager, "weg")) == "inventory_rule_not_found"
    assert _code(lambda: inventory.rule_set(manager, "weg", 1)) == "inventory_rule_not_found"
    # a rule that is not below goes on the list when asked
    inventory.save_group(manager, [], "Zucker", unit="g", pack=1000, lots=[{"count": 2}], minimum=1)
    sugar = next(r for r in manager.stock_rules if r["name"] == "Zucker")
    item = inventory.rule_shop(manager, sugar["id"])
    assert (quantity_text(item), item["description"]) == ("1 kg Zucker", "🏠 Mindestbestand")
    assert sugar["armed"] is False


async def test_rules_are_stored(hass: HomeAssistant, manager: Any) -> None:
    """The rules are stored in the main file next to the stock (only well-formed ones)."""
    inventory.save_group(manager, [], "Spätzle", unit="g", pack=400, lots=[{"count": 1}], minimum=2)
    stored = manager._data_to_store()
    assert stored["stock_rules"] is manager.stock_rules
    assert stored["inventory"][0]["pack"] == 400.0
    loaded = inventory.load_rules(
        [
            *stored["stock_rules"],
            {"id": "x", "name": "Kaputt", "minimum": 0},
            {"id": "", "name": "Ohne Id", "minimum": 1},
            {"name": "Ohne Id", "minimum": 1},
            "Unsinn",
            {"id": "y", "name": "Zucker", "minimum": "2", "pack": "abc", "armed": False},
        ]
    )
    assert [r["name"] for r in loaded] == ["Spätzle", "Zucker"]
    assert loaded[0] == manager.stock_rules[0]
    assert loaded[1]["pack"] is None and loaded[1]["armed"] is False
    assert loaded[1]["key"] == "zucker" and loaded[1]["minimum"] == 2.0


# ----------------------------------------------------------------------
# The review "🏠 In den Vorrat einräumen"
# ----------------------------------------------------------------------


async def test_review_ask_mode(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With "Vor dem Einräumen auswählen" ticking off stocks nothing; the review lists the
    food, apply stocks it with date and place (once, also when applied again), not taking
    it takes it out and leaves it out; unticking clears that."""
    _options(monkeypatch, manager, stock_shopping_ask=True)
    butter = manager.shopping_add("250 g Butter")
    manager.shopping_set_count(butter["uid"], 2)
    soap = manager.shopping_add("Spülmittel")
    rice = manager.shopping_add("1 kg Reis")
    for item in (butter, soap, rice):
        manager.shopping_update(item["uid"], status="completed")
    assert manager.inventory == []
    view = inventory.view(manager)
    assert (view["shopping_ask"], view["shopping_pending"]) == (True, 2)
    rows = {r["name"]: r for r in inventory.shopping_review(manager)}
    assert sorted(rows) == ["Butter", "Reis"]  # no non-food
    assert rows["Butter"] == {
        "uid": butter["uid"],
        "name": "Butter",
        "summary": "2 × 250 g Butter",
        "count": 2,
        "pack": 250.0,
        "pack_text": "250 g",
        "unit": "g",
        "amount": 500.0,
        "amount_text": "500 g",
        "location": FRIDGE,
        "location_label": "Kühlschrank",
        "stocked": False,
        "used_up": False,
        "skipped": False,
        "best_before": None,
        "product_id": None,
        "category": butter["category"],
    }
    assert (rows["Reis"]["count"], rows["Reis"]["pack"], rows["Reis"]["amount"]) == (
        1,
        None,
        1000.0,
    )

    result = inventory.shopping_apply(
        manager,
        [
            {
                "uid": butter["uid"],
                "take": True,
                "location": "Gefrierschrank",
                "best_before": "2026-12-24",
            },
            {"uid": rice["uid"], "take": False},
            {"uid": "weg", "take": True, "name": "Gibt es nicht"},
            {"uid": soap["uid"], "take": True, "location": "Mond"},
        ],
    )
    assert (result["stocked"], result["skipped"]) == (1, 1)
    assert [(f["uid"], f["name"]) for f in result["failed"]] == [
        ("weg", "Gibt es nicht"),
        (soap["uid"], "Spülmittel"),
    ]
    assert "Lagerort" in result["failed"][1]["error"]
    row = _rows(manager, "Butter")[0]
    assert (row["amount"], row["pack"], row["location"], row["best_before"]) == (
        500.0,
        250.0,
        FREEZER,
        "2026-12-24",
    )
    assert butter["stocked"]["id"] == row["id"] and rice["stock_skip"] is True
    assert inventory.view(manager)["shopping_pending"] == 0
    rows = {r["name"]: r for r in inventory.shopping_review(manager)}
    assert (rows["Butter"]["stocked"], rows["Butter"]["location"]) == (True, FREEZER)
    assert rows["Butter"]["best_before"] == "2026-12-24"
    assert (rows["Reis"]["stocked"], rows["Reis"]["skipped"]) == (False, True)

    # applied again with another count: replaced, not added
    inventory.shopping_apply(
        manager,
        [{"uid": butter["uid"], "take": True, "count": 3, "pack": 250, "unit": "g"}],
    )
    assert [(r["amount"], r["location"]) for r in _rows(manager, "Butter")] == [(750.0, FRIDGE)]
    # not taken: out of the stock again and left out
    result = inventory.shopping_apply(manager, [{"uid": butter["uid"], "take": False}])
    assert result == {"stocked": 0, "skipped": 1, "failed": []}
    assert _rows(manager, "Butter") == [] and butter["stock_skip"] is True
    assert "stocked" not in butter
    # unticking clears the choice
    manager.shopping_update(butter["uid"], status="needs_action")
    assert "stock_skip" not in butter
    manager.shopping_update(butter["uid"], status="completed")
    assert _rows(manager, "Butter") == []  # still waiting for the review
    assert inventory.shopping_pending(manager) == 1
    # a changed name and amount in kg
    inventory.shopping_apply(
        manager,
        [{"uid": rice["uid"], "take": True, "name": "Basmatireis", "amount": 0.5, "unit": "kg"}],
    )
    row = _rows(manager, "Basmatireis")[0]
    assert (row["amount"], row["unit"]) == (500.0, "g")
    assert "stock_skip" not in rice and rice["stocked"]["amount"] == 500.0


async def test_review_auto_mode(hass: HomeAssistant, manager: Any) -> None:
    """Without asking, ticking off stocks at once; the review shows it ticked and can take it
    out again; a smaller count replaces what went in."""
    onions = manager.shopping_add("3 Zwiebeln")
    manager.shopping_update(onions["uid"], status="completed")
    assert _rows(manager, "Zwiebeln")[0]["amount"] == 3.0
    rows = inventory.shopping_review(manager)
    assert [(r["name"], r["stocked"], r["count"], r["pack"]) for r in rows] == [
        ("Zwiebeln", True, 3, None)
    ]
    assert inventory.view(manager)["shopping_pending"] == 0
    inventory.shopping_apply(manager, [{"uid": onions["uid"], "take": True, "count": 5}])
    assert _rows(manager, "Zwiebeln")[0]["amount"] == 5.0
    inventory.shopping_apply(manager, [{"uid": onions["uid"], "take": False}])
    assert _rows(manager, "Zwiebeln") == []
    assert inventory.shopping_review(manager)[0]["skipped"] is True


# ----------------------------------------------------------------------
# Photos: count and pack
# ----------------------------------------------------------------------


async def test_scan_rows_keep_the_pack(hass: HomeAssistant, manager: Any) -> None:
    """The proposal shows the pack; add_many takes count × pack (else the amount)."""
    items = inventory_scan.parse_items(
        [
            {"name": "Spätzle", "count": 2, "amount": 400, "unit": "g"},
            {"name": "Spätzle", "count": 1, "amount": 500, "unit": "g"},
            {"name": "Spätzle", "count": 1, "amount": 400, "unit": "g"},
        ]
    )
    assert [(i["count"], i["pack"], i["amount"]) for i in items] == [
        (3, 400.0, 1200.0),
        (1, 500.0, 500.0),
    ]
    rows = inventory_scan.proposal(manager, items)
    assert [r["pack_text"] for r in rows] == ["400 g", "500 g"]
    result = inventory_scan.add_many(
        manager,
        [
            {"name": "Spätzle", "count": 2, "pack": 400, "amount": 999, "unit": "g"},
            {"name": "Zwiebeln", "count": 4, "pack": None, "unit": ""},
            {"name": "Milch", "amount": 1000, "unit": "ml"},
        ],
    )
    assert [i["text"] for i in result["added"]] == ["800 g Spätzle", "4 Zwiebeln", "1 l Milch"]
    assert _rows(manager, "Spätzle")[0]["pack"] == 400.0


# ----------------------------------------------------------------------
# The option and the websockets
# ----------------------------------------------------------------------


def test_option_next_to_stock_from_shopping() -> None:
    keys = [f.key for f in FIELDS]
    field = FIELDS[keys.index("stock_shopping_ask")]
    assert (field.section, field.kind, field.default) == (SECTION_STORES, "bool", False)
    assert keys.index("stock_shopping_ask") == keys.index("stock_from_shopping") + 1


async def test_websockets(hass: HomeAssistant, manager: Any, hass_ws_client) -> None:
    """Every new command answers the stock too; rows are item_id, rules rule_id (the
    message's own "id" is the websocket's number)."""
    client = await hass_ws_client(hass)
    number = 0

    async def send(kind: str, **data: Any) -> dict[str, Any]:
        nonlocal number
        number += 1
        await client.send_json({"id": number, "type": f"{DOMAIN}/{kind}", **data})
        return await client.receive_json()

    msg = await send(
        "inventory_save_group",
        name="Spätzle",
        unit="g",
        pack=400,
        location=None,
        note=None,
        product_id=None,
        lots=[
            {"count": 2, "extra": None, "amount": None, "best_before": "2026-11-20"},
            {"count": 1, "extra": 150, "best_before": None, "rest": "ignored"},
        ],
        minimum=2,
    )
    assert msg["success"], msg
    group = msg["result"]["group"]
    assert (group["qty_text"], group["rule"]["minimum"]) == ("3 × 400 g", 2.0)
    assert msg["result"]["inventory"]["groups"][0]["key"] == group["key"]
    assert msg["result"]["removed"] is False

    msg = await send("inventory_take", item_id=group["ids"][0], delta=-1)
    assert msg["success"] and msg["result"]["taken_text"] == "1 × 400 g"
    assert msg["result"]["group"]["amount"] == 950.0
    msg = await send("inventory_take", item_id=group["ids"][0])  # −1 by default
    assert msg["result"]["group"]["amount"] == 550.0
    msg = await send("inventory_take", item_id=group["ids"][0], delta=0)
    assert not msg["success"] and msg["error"]["code"] == "invalid_format"
    msg = await send("inventory_take", item_id="weg", delta=1)
    assert msg["error"]["code"] == "inventory_item_not_found"

    rule_id = group["rule"]["id"]
    assert inventory.view(manager)["rules"][0]["on_list"] is True  # 550 g < 2 packs
    manager.shopping_delete([i["uid"] for i in _rule_items(manager)])
    msg = await send("inventory_rule_set", rule_id=rule_id, minimum=3)
    assert msg["success"] and msg["result"]["rule"]["minimum_text"] == "3 Packungen"
    assert msg["result"]["inventory"]["rules"][0]["on_list"] is False  # deleted: not again
    msg = await send("inventory_rule_shop", rule_id=rule_id)
    assert msg["success"] and msg["result"]["item"]["stock_rule"] == rule_id
    assert msg["result"]["item"]["qty"]["text"] == "2 × 400 g Spätzle"
    assert msg["result"]["inventory"]["rules"][0]["on_list"] is True
    msg = await send("inventory_rule_remove", rule_id=rule_id)
    assert msg["success"] and msg["result"]["inventory"]["rules"] == []
    msg = await send("inventory_rule_remove", rule_id=rule_id)
    assert msg["error"]["code"] == "inventory_rule_not_found"
    row_id = inventory.view(manager)["groups"][0]["ids"][0]  # the emptied row is gone
    assert row_id != group["ids"][0]
    msg = await send("inventory_rule_set", item_id=row_id, minimum=1)
    assert msg["success"] and msg["result"]["rule"]["name"] == "Spätzle"

    msg = await send("inventory_add", name="Butter", unit="g", pack=250, count=2)
    assert msg["success"] and msg["result"]["item"]["amount"] == 500.0
    butter_id = msg["result"]["item"]["id"]
    msg = await send("inventory_update", item_id=butter_id, pack="")
    assert msg["success"] and msg["result"]["item"]["pack"] is None
    msg = await send("inventory_remove", item_id=butter_id)
    assert msg["success"] and msg["result"]["removed"] == butter_id
    ids = msg["result"]["inventory"]["groups"][0]["ids"]
    msg = await send("inventory_remove", ids=ids)
    assert msg["success"] and sorted(msg["result"]["ids"]) == sorted(ids)
    assert msg["result"]["inventory"]["groups"] == []
    msg = await send("inventory_remove", ids=["weg"])
    assert msg["error"]["code"] == "inventory_item_not_found"

    item = manager.shopping_add("2 Dosen Mais")
    manager.shopping_update(item["uid"], status="completed")
    msg = await send("shopping_stock_review")
    assert msg["success"] and msg["result"]["ask"] is False
    assert msg["result"]["pending"] == 0
    assert [(r["name"], r["stocked"]) for r in msg["result"]["rows"]] == [("Mais", True)]
    msg = await send(
        "shopping_stock_apply",
        rows=[{"uid": item["uid"], "take": True, "count": 3, "unit": "Dose", "extra": 1}],
    )
    assert msg["success"] and msg["result"]["stocked"] == 1
    assert [i["amount_text"] for i in msg["result"]["inventory"]["items"]] == ["3 Dosen"]
    msg = await send("shopping_stock_apply", rows=[{"uid": "weg", "take": False}])
    assert msg["success"] and msg["result"]["failed"][0]["uid"] == "weg"

    msg = await send(
        "inventory_add_many",
        items=[{"name": "Eierspätzle", "count": 2, "pack": 500, "unit": "g", "text": "x"}],
    )
    assert msg["success"] and msg["result"]["added"][0]["pack"] == 500.0


# ----------------------------------------------------------------------
# Review fixes (1.8.0): lots keep their rows, needs of packs, rules, the review
# ----------------------------------------------------------------------


def _total(manager: Any, name: str) -> float:
    return round(sum(r["amount"] for r in _rows(manager, name)), 3)


async def test_dialog_lots_keep_their_rows(hass: HomeAssistant, manager: Any, freezer) -> None:
    """Each lot goes on in its own row (id, when it was added, its note): a purchase that is
    put away is still taken out again when unticked after the dialog – also when its lot
    joined another one; a removed lot is gone (unticking takes nothing else)."""
    old = inventory.add(manager, "Milch", amount=1, unit="l", best_before="2026-11-10")
    inventory.update(manager, old["id"], {"note": "vom Hof"})
    freezer.tick(2 * 24 * 3600)
    milk = manager.shopping_add("2 l Milch")
    manager.shopping_update(milk["uid"], status="completed")
    bought = next(r for r in _rows(manager, "Milch") if r["id"] != old["id"])
    assert milk["stocked"]["id"] == bought["id"] and bought["added"] != old["added"]
    added = {old["id"]: old["added"], bought["id"]: bought["added"]}
    group = _group(manager, "Milch")
    assert {lot["id"] for lot in group["lots"]} == {old["id"], bought["id"]}

    # the dates swapped: every row keeps its own "added" and note
    inventory.save_group(
        manager,
        group["ids"],
        "Milch",
        unit="ml",
        lots=[
            {"id": bought["id"], "amount": 2000, "best_before": "2026-11-08"},
            {"id": old["id"], "amount": 1000, "best_before": "2026-11-20"},
        ],
    )
    rows = {r["id"]: r for r in _rows(manager, "Milch")}
    assert set(rows) == {old["id"], bought["id"]}
    assert {i: r["added"] for i, r in rows.items()} == added
    assert (rows[old["id"]]["note"], rows[bought["id"]]["note"]) == ("vom Hof", "")
    assert rows[bought["id"]]["best_before"] == "2026-11-08"

    # the old lot removed: the purchase keeps its row, unticking takes it out
    group = _group(manager, "Milch")
    inventory.save_group(
        manager, group["ids"], "Milch", unit="ml", lots=[{"id": bought["id"], "amount": 2000}]
    )
    assert [r["id"] for r in _rows(manager, "Milch")] == [bought["id"]]
    manager.shopping_update(milk["uid"], status="needs_action")
    assert _rows(manager, "Milch") == []

    # both lots on one date: one row (the first lot's), the purchase goes with it
    old = inventory.add(manager, "Milch", amount=1, unit="l", best_before="2026-11-10")
    manager.shopping_update(milk["uid"], status="completed")
    group = _group(manager, "Milch")
    bought_id = milk["stocked"]["id"]
    inventory.save_group(
        manager,
        group["ids"],
        "Milch",
        unit="ml",
        lots=[
            {"id": old["id"], "amount": 1000, "best_before": "2026-11-10"},
            {"id": bought_id, "amount": 2000, "best_before": "2026-11-10"},
        ],
    )
    assert [r["id"] for r in _rows(manager, "Milch")] == [old["id"]]
    assert milk["stocked"]["id"] == old["id"]
    inventory.shopping_apply(manager, [{"uid": milk["uid"], "take": False}])
    assert _total(manager, "Milch") == 1000.0

    # the purchase's lot removed: unticking takes nothing out of the old milk
    manager.shopping_update(milk["uid"], status="needs_action")
    manager.shopping_update(milk["uid"], status="completed")
    group = _group(manager, "Milch")
    inventory.save_group(
        manager,
        group["ids"],
        "Milch",
        unit="ml",
        lots=[{"id": old["id"], "amount": 1000, "best_before": "2026-11-10"}],
    )
    manager.shopping_update(milk["uid"], status="needs_action")
    assert _total(manager, "Milch") == 1000.0

    # an older client without lot ids: the old rows go to the lots of their date
    manager.shopping_update(milk["uid"], status="completed")
    group = _group(manager, "Milch")
    inventory.save_group(
        manager,
        list(reversed(group["ids"])),
        "Milch",
        unit="ml",
        lots=[{"amount": 1000, "best_before": "2026-11-10"}],
    )
    assert [r["id"] for r in _rows(manager, "Milch")] == [old["id"]]


async def test_dialog_rename_adds_up(hass: HomeAssistant, manager: Any) -> None:
    """A group renamed (or moved) onto another one adds up with its row; the purchase in it
    is taken out of that row when unticked."""
    rice = inventory.add(manager, "Reis", amount=500, unit="g", location="Vorratsraum")
    basmati = manager.shopping_add("1 kg Basmatireis")
    manager.shopping_update(basmati["uid"], status="completed")
    row = _rows(manager, "Basmatireis")[0]
    inventory.save_group(
        manager,
        [row["id"]],
        "Reis",
        unit="g",
        location="Vorratsraum",
        lots=[{"id": row["id"], "amount": 1000}],
    )
    assert [(r["id"], r["amount"]) for r in _rows(manager, "Reis")] == [(rice["id"], 1500.0)]
    assert _rows(manager, "Basmatireis") == [] and basmati["stocked"]["id"] == rice["id"]
    manager.shopping_update(basmati["uid"], status="needs_action")
    assert _total(manager, "Reis") == 500.0


async def test_mixed_packs(hass: HomeAssistant, manager: Any) -> None:
    """Rows of different packs in one group: the total, no made-up opened pack; an unchanged
    lot keeps its own pack when the dialog is saved."""
    first = inventory.add(manager, "Spätzle", unit="g", pack=400, count=2)
    other = inventory.add(manager, "Spätzle", unit="g", pack=500, count=1)
    group = _group(manager, "Spätzle")
    assert (group["pack"], group["count"], group["rest"], group["qty_text"]) == (
        400.0,
        3,
        0.0,
        "1,3 kg",
    )
    assert {lot["id"]: (lot["count"], lot["rest"]) for lot in group["lots"]} == {
        first["id"]: (2, 0.0),
        other["id"]: (1, 0.0),
    }
    # what the dialog sends: count and opened rest in the group's pack
    inventory.save_group(
        manager,
        group["ids"],
        "Spätzle",
        unit="g",
        pack=400,
        lots=[
            {"id": first["id"], "count": 2, "extra": 0},
            {"id": other["id"], "count": 1, "extra": 100},
        ],
    )
    assert {r["id"]: (r["amount"], r["pack"]) for r in _rows(manager, "Spätzle")} == {
        first["id"]: (800.0, 400.0),
        other["id"]: (500.0, 500.0),
    }
    # a changed lot takes the group's pack (and adds up with the lot of its date)
    inventory.save_group(
        manager,
        group["ids"],
        "Spätzle",
        unit="g",
        pack=400,
        lots=[{"id": first["id"], "count": 2}, {"id": other["id"], "count": 1}],
    )
    assert {r["id"]: (r["amount"], r["pack"]) for r in _rows(manager, "Spätzle")} == {
        first["id"]: (1200.0, 400.0)
    }


async def test_update_unit_drops_the_pack(hass: HomeAssistant, manager: Any) -> None:
    """Another unit without a pack: the old pack (in the old unit) goes; − takes one."""
    noodles = inventory.add(manager, "Spätzle", unit="g", pack=400, count=2)
    inventory.update(manager, noodles["id"], {"amount": 2, "unit": "Packung"})
    assert (noodles["amount"], noodles["unit"], noodles["pack"]) == (2.0, "Pck.", None)
    result = inventory.take(manager, noodles["id"], -1)
    assert result["group"]["amount"] == 1.0
    # with a pack given it stays
    inventory.update(manager, noodles["id"], {"amount": 800, "unit": "g", "pack": 400})
    assert (noodles["amount"], noodles["pack"]) == (800.0, 400.0)


async def test_needs_of_packs(hass: HomeAssistant, manager: Any) -> None:
    """Cans, cups and sachets keep their usual size, also when the row has a pack; "1 Pck."
    of a multipack is one sachet; another thing (Vanillin-Zucker of Zucker) never takes the
    row's pack; pieces of a weight with a pack are not comparable."""
    cream = inventory.add(manager, "Sahne", amount=600, unit="g", pack=600, count=1)
    inventory.consume(manager, "1 Becher Sahne")
    assert cream["amount"] == 400.0
    tomatoes = inventory.add(manager, "Tomaten", amount=800, unit="g", pack=800, count=1)
    inventory.consume(manager, "1 Dose Tomaten")
    assert tomatoes["amount"] == 400.0

    def bought(name: str, pack: str) -> dict[str, Any]:
        product = save_manual(
            manager, {"store": "Aldi Süd", "name": name, "pack": pack, "price": 0.99}
        )
        item = manager.shopping_add(name, product_id=product["id"])
        manager.shopping_update(item["uid"], status="completed")
        return _rows(manager, name)[0]

    powder = bought("Backpulver", "3 x 16 g")
    sugar = bought("Zucker", "1 kg")
    wraps = bought("Kartoffelpuffer", "370 g")
    assert (powder["amount"], sugar["pack"], wraps["pack"]) == (48.0, 1000.0, 370.0)
    cake = manager.add_recipe(
        {
            "name": "Rührkuchen Test",
            "servings": 2,
            "ingredients": "1 Pck. Backpulver\n1 Pck. Vanillin-Zucker\n4 Kartoffelpuffer",
        }
    )
    manager.mark_cooked(cake)
    assert _total(manager, "Backpulver") == 33.0  # one sachet
    assert _total(manager, "Zucker") > 900.0  # not the whole kilo
    assert _total(manager, "Kartoffelpuffer") == 370.0


async def test_rule_follows_another_unit(hass: HomeAssistant, manager: Any) -> None:
    """Another kind of unit in the dialog (ml -> Stück): the rule keeps the number that was
    shown, not the amount as a count."""
    result = inventory.save_group(
        manager, [], "Milch", unit="l", pack=1, lots=[{"count": 2}], minimum=2
    )
    rule = manager.stock_rules[0]
    assert (rule["unit"], rule["pack"], rule["minimum"]) == ("ml", 1000.0, 2.0)
    group = result["group"]
    inventory.save_group(
        manager,
        group["ids"],
        "Milch",
        unit="Stück",
        lots=[{"id": group["ids"][0], "amount": 2}],
    )
    assert (rule["unit"], rule["pack"], rule["minimum"]) == ("", None, 2.0)
    assert _rule_items(manager) == []
    assert _group(manager, "Milch")["rule"]["missing"] is False


async def test_shared_rule_stays(hass: HomeAssistant, manager: Any) -> None:
    """A rule that counts groups at several places does not follow one of them (renamed, a
    date); a new minimum there changes only the minimum."""
    fridge = inventory.save_group(
        manager,
        [],
        "Eier",
        unit="Stück",
        pack=10,
        location="Kühlschrank",
        lots=[{"count": 2}],
        minimum=2,
    )["group"]
    pantry = inventory.save_group(
        manager, [], "Eier", unit="Stück", pack=10, location="Vorratsraum", lots=[{"count": 1}]
    )["group"]
    rule = manager.stock_rules[0]
    assert inventory.rule_view(manager, rule)["have"] == 30.0
    inventory.save_group(
        manager, pantry["ids"], "Wachteleier", unit="Stück", pack=10, lots=[{"count": 1}]
    )
    assert (rule["name"], rule["key"], rule["pack"]) == ("Eier", "ei", 10.0)
    assert _group(manager, "Eier")["rule"]["id"] == rule["id"]
    assert len(manager.stock_rules) == 1

    noodles = inventory.save_group(
        manager,
        [],
        "Spätzle",
        unit="g",
        pack=400,
        location="Vorratsraum",
        lots=[{"count": 2}],
        minimum=2,
    )["group"]
    frozen = inventory.save_group(
        manager,
        [],
        "Spätzle",
        unit="g",
        pack=500,
        location="Gefrierschrank",
        lots=[{"count": 1}],
    )["group"]
    rule = next(r for r in manager.stock_rules if r["name"] == "Spätzle")
    inventory.save_group(
        manager,
        frozen["ids"],
        "Spätzle",
        unit="g",
        pack=500,
        lots=[{"id": frozen["ids"][0], "count": 1, "best_before": "2027-03-01"}],
    )
    assert (rule["pack"], rule["minimum"]) == (400.0, 2.0)
    # a new minimum at the freezer: 3 × 500 g are 3,75 packs of the rule's 400 g
    inventory.save_group(
        manager,
        frozen["ids"],
        "Spätzle",
        unit="g",
        pack=500,
        lots=[{"id": frozen["ids"][0], "count": 1, "best_before": "2027-03-01"}],
        minimum=3,
    )
    assert (rule["pack"], rule["minimum"]) == (400.0, 3.75)
    assert noodles["rule"]["id"] == rule["id"] and len(manager.stock_rules) == 2
    assert fridge["rule"]["id"] != rule["id"]


async def test_rule_small_shortfall(hass: HomeAssistant, manager: Any) -> None:
    """Less than a gram missing is enough (no "0 g Mehl"); a real shortfall is rounded up."""
    inventory.save_group(manager, [], "Mehl", unit="g", lots=[{"amount": 1200}], minimum=1000)
    flour = _rows(manager, "Mehl")[0]
    inventory.update(manager, flour["id"], {"amount": 999.6})
    assert _rule_items(manager) == []
    assert inventory.view(manager)["rules"][0]["missing"] is False
    inventory.update(manager, flour["id"], {"amount": 989.6})
    assert [quantity_text(i) for i in _rule_items(manager)] == ["11 g Mehl"]


async def test_rule_sees_the_article_by_name(hass: HomeAssistant, manager: Any) -> None:
    """A rule whose key comes from a product sees the same thing on the list by its name:
    no second item."""
    product = save_manual(
        manager,
        {"store": "Aldi Süd", "name": "Musterhof Eierspätzle", "pack": "500 g", "price": 1.49},
    )
    group = inventory.save_group(
        manager,
        [],
        "Spätzle",
        unit="g",
        pack=500,
        product_id=product["id"],
        lots=[{"count": 2}],
        minimum=2,
    )["group"]
    rule = manager.stock_rules[0]
    assert rule["key"] != "spaetzle"
    manager.shopping_add("Spätzle")
    inventory.take(manager, group["ids"][0], -1)
    assert [i["summary"] for i in manager.shopping] == ["Spätzle"]
    assert inventory.rule_view(manager, rule)["on_list"] is True


async def test_rule_limit_changes_nothing(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full rule list is its own error, before any row is written."""
    monkeypatch.setattr(inventory, "MAX_RULES", 1)
    inventory.save_group(manager, [], "Mehl", unit="g", lots=[{"amount": 500}], minimum=1000)
    call = lambda: inventory.save_group(  # noqa: E731
        manager, [], "Reis", unit="g", lots=[{"amount": 500}], minimum=1000
    )
    assert _code(call) == "inventory_rules_full"
    assert _rows(manager, "Reis") == []
    with pytest.raises(ServiceValidationError) as err:
        call()
    from custom_components.essensplaner.manager import error_message

    assert "Mindestbestände" in error_message(err.value)


async def test_rules_counted_once(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rules see the stock through one index (not every rule against every row)."""
    manager.inventory.extend(
        inventory.load(
            [{"id": f"z{n}", "name": f"Zutat {n}", "amount": 100, "unit": "g"} for n in range(150)]
        )
    )
    manager.stock_rules = inventory.load_rules(
        [
            {"id": f"r{n}", "name": f"Zutat {n}", "unit": "g", "minimum": 50, "armed": False}
            for n in range(60)
        ]
    )
    calls = 0
    real = inventory.fold

    def counted(text: str) -> str:
        nonlocal calls
        calls += 1
        return real(text)

    monkeypatch.setattr(inventory, "fold", counted)
    inventory.check_rules(manager)
    rules = inventory.rules_view(manager)
    assert len(rules) == 60 and all(r["have"] == 100.0 for r in rules)
    assert calls < 1000  # 60 × 150 pairs before


async def test_rule_for_non_food(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-food with a minimum goes into the stock when it is bought (and in the review):
    the rule fills the list again when it runs low."""
    group = inventory.save_group(
        manager, [], "Toilettenpapier", unit="Stück", pack=8, lots=[{"count": 1}], minimum=2
    )["group"]
    item = _rule_items(manager)[0]
    manager.shopping_update(item["uid"], status="completed")
    assert item.get("stocked") and _total(manager, "Toilettenpapier") == 16.0
    rule = manager.stock_rules[0]
    assert rule["armed"] is True
    manager.shopping_clear("completed")
    inventory.take(manager, group["ids"][0], -1)
    assert [quantity_text(i) for i in _rule_items(manager)] == ["8 Toilettenpapier"]
    # asked before stocking: it is in the review
    _options(monkeypatch, manager, stock_shopping_ask=True)
    item = _rule_items(manager)[0]
    manager.shopping_update(item["uid"], status="completed")
    assert [r["name"] for r in inventory.shopping_review(manager)] == ["Toilettenpapier"]
    other = manager.shopping_add("Spülmittel")
    manager.shopping_update(other["uid"], status="completed")
    assert inventory.shopping_pending(manager) == 1


async def test_review_of_stocked_shows_what_is_left(hass: HomeAssistant, manager: Any) -> None:
    """A stocked purchase shows what of it is still there; a new date does not bring back
    what was cooked; used up, it adds nothing without a new quantity; a corrected count is
    what the review shows next time."""
    mince = manager.shopping_add("500 g Hackfleisch")
    manager.shopping_update(mince["uid"], status="completed")
    inventory.consume(manager, "300 g Hackfleisch")
    row = inventory.shopping_review(manager)[0]
    assert (row["amount"], row["stocked"], row["used_up"]) == (200.0, True, False)
    inventory.shopping_apply(
        manager,
        [
            {
                "uid": mince["uid"],
                "take": True,
                "unit": row["unit"],
                "amount": row["amount"],
                "best_before": "2026-11-10",
            }
        ],
    )
    assert [(r["amount"], r["best_before"]) for r in _rows(manager, "Hackfleisch")] == [
        (200.0, "2026-11-10")
    ]
    inventory.consume(manager, "200 g Hackfleisch")
    row = inventory.shopping_review(manager)[0]
    assert (row["stocked"], row["used_up"]) == (False, True)
    result = inventory.shopping_apply(
        manager, [{"uid": mince["uid"], "take": True, "best_before": "2026-11-12"}]
    )
    assert result["stocked"] == 0 and _rows(manager, "Hackfleisch") == []

    onions = manager.shopping_add("3 Zwiebeln")
    manager.shopping_update(onions["uid"], status="completed")
    inventory.shopping_apply(manager, [{"uid": onions["uid"], "take": True, "count": 5}])
    row = next(r for r in inventory.shopping_review(manager) if r["name"] == "Zwiebeln")
    assert (row["amount"], row["count"]) == (5.0, 5)


async def test_review_apply_on_a_full_stock(hass: HomeAssistant, manager: Any) -> None:
    """A stocked purchase that does not fit with its new date stays where it was."""
    inventory.add(manager, "Milch", amount=1, unit="l")
    milk = manager.shopping_add("1 l Milch")
    manager.shopping_update(milk["uid"], status="completed")
    stocked = dict(milk["stocked"])
    manager.inventory.extend(
        inventory.load(
            [
                {"id": f"f{n}", "name": f"Ding {n}", "amount": 1, "unit": "g"}
                for n in range(inventory.MAX_ITEMS - len(manager.inventory))
            ]
        )
    )
    result = inventory.shopping_apply(
        manager, [{"uid": milk["uid"], "take": True, "best_before": "2026-12-01"}]
    )
    assert result["stocked"] == 0 and len(result["failed"]) == 1
    assert _total(manager, "Milch") == 2000.0 and milk["stocked"] == stocked


async def test_ask_mode_needs_stocking_from_shopping(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asking is only on while ticked-off shopping goes into the stock at all."""
    _options(monkeypatch, manager, stock_from_shopping=False, stock_shopping_ask=True)
    mince = manager.shopping_add("500 g Hackfleisch")
    manager.shopping_update(mince["uid"], status="completed")
    view = inventory.view(manager)
    assert (view["shopping_ask"], view["shopping_pending"], view["shopping_stock"]) == (
        False,
        0,
        False,
    )
    assert inventory.waiting(manager, manager.shopping) == []


async def test_new_list_keeps_what_was_bought(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked before stocking: a new list keeps what was bought for the old one (into the
    stock when its item goes, so only the rest is bought) and the items left out of the
    review."""
    _options(monkeypatch, manager, stock_shopping_ask=True)
    day = datetime.fromisoformat("2026-11-06").date()
    pan = manager.add_recipe(
        {"name": "Hackpfanne Test", "servings": 2, "ingredients": "500 g Hackfleisch\n200 g Reis"}
    )
    manager.plan_meal(day, "abendessen", pan, servings=2)
    manager.generate_shopping_list(day, 1)
    items = {i["name"]: i for i in manager.shopping}
    for item in items.values():
        manager.shopping_update(item["uid"], status="completed")
    inventory.shopping_apply(manager, [{"uid": items["Reis"]["uid"], "take": False}])
    assert inventory.shopping_pending(manager) == 1  # the mince waits

    # the plan unchanged: both stay ticked off, the rice stays left out
    manager.generate_shopping_list(day, 1)
    items = {i["name"]: i for i in manager.shopping}
    assert items["Reis"]["status"] == "completed" and items["Reis"]["stock_skip"] is True
    assert inventory.shopping_pending(manager) == 1 and manager.inventory == []

    # more servings: the bought 500 g go into the stock, only the rest is bought
    manager.plan_meal(day, "abendessen", pan, servings=3)
    manager.generate_shopping_list(day, 1)
    mince = next(i for i in manager.shopping if i["name"] == "Hackfleisch")
    assert (mince["status"], quantity_text(mince)) == ("needs_action", "250 g Hackfleisch")
    assert _total(manager, "Hackfleisch") == 500.0
    assert inventory.shopping_pending(manager) == 0


async def test_new_occasion_list_keeps_what_was_bought(
    hass: HomeAssistant, manager: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list of an occasion made again: what was bought and waits goes into the stock."""
    from custom_components.essensplaner import occasions as occ

    _options(monkeypatch, manager, stock_shopping_ask=True)
    occasion = occ.create_occasion(manager, None, "2026-11-07", guests=4)
    occ.add_item(manager, occasion["id"], {"title": "Hackfleisch", "quantity": 500, "unit": "g"})
    manager.generate_shopping_list(
        datetime.fromisoformat("2026-11-07").date(), 1, occasion_id=occasion["id"]
    )
    mince = next(i for i in manager.shopping if i["name"] == "Hackfleisch")
    manager.shopping_update(mince["uid"], status="completed")
    assert manager.inventory == [] and inventory.shopping_pending(manager) == 1
    occ.add_item(manager, occasion["id"], {"title": "Hackfleisch", "quantity": 250, "unit": "g"})
    manager.generate_shopping_list(
        datetime.fromisoformat("2026-11-07").date(), 1, occasion_id=occasion["id"]
    )
    assert _total(manager, "Hackfleisch") == 500.0
    assert inventory.shopping_pending(manager) == 0
