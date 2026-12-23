"""1.11.0: what somebody asks for by its name (voice, services) is found in the stock, also
when no recipe would take it; and estimates for tea bags and common ready food.

No starter recipes, Wednesday 2026-11-04. Fictional data only."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.essensplaner import inventory
from custom_components.essensplaner.const import DOMAIN


@pytest.fixture
async def manager(hass, freezer, tmp_path: Path) -> Any:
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


@pytest.mark.parametrize(
    ("stock", "asked"),
    [
        ("Erdbeerjoghurt", "1 Becher Joghurt"),
        ("Fruchtquark", "1 Becher Quark"),
        ("Skyr Vanille", "1 Becher Skyr"),
    ],
)
async def test_the_fruity_one_is_found_by_its_name(manager: Any, stock: str, asked: str) -> None:
    """Who ate "1 Becher Joghurt" ate the strawberry one."""
    item = inventory.add(manager, stock, amount=3, unit="Becher")
    used = inventory.consume(manager, asked)
    assert [u["name"] for u in used["used"]] == [stock]
    assert item["amount"] == 2
    assert inventory.find_all(manager, asked) == [item]


async def test_the_plain_one_goes_first(manager: Any) -> None:
    fruity = inventory.add(manager, "Erdbeerjoghurt", amount=2, unit="Becher")
    plain = inventory.add(manager, "Joghurt", amount=2, unit="Becher")
    inventory.consume(manager, "1 Becher Joghurt")
    assert (fruity["amount"], plain["amount"]) == (2, 1)


async def test_two_sorts_together_are_enough(manager: Any) -> None:
    """ "2 Becher Joghurt" with one cup of each."""
    inventory.add(manager, "Erdbeerjoghurt", amount=1, unit="Becher")
    inventory.add(manager, "Kirschjoghurt", amount=1, unit="Becher")
    used = inventory.consume(manager, "2 Becher Joghurt")
    assert used["missing"] is None and len(used["used"]) == 2
    assert manager.inventory == []


async def test_a_pizza_is_no_salami(manager: Any) -> None:
    """Not everything that has the word in its name is meant."""
    inventory.add(manager, "Pizza Salami", amount=1, unit="")
    with pytest.raises(ServiceValidationError):
        inventory.consume(manager, "1 Salami")


async def test_tea_bags_are_a_few_of_the_box(manager: Any) -> None:
    """ "4 Beutel Schwarztee" are 4 of 20, not four boxes."""
    recipe = manager.add_recipe({"name": "Eistee Test", "ingredients": "4 Beutel Schwarztee"})
    cost = manager.recipe_cost(manager.recipes[recipe["id"]])
    assert not cost["rough"]
    assert 0.1 < cost["total"] < 0.5


@pytest.mark.parametrize(
    "name", ["Erdbeerjoghurt", "Fruchtquark", "Kräuterbaguette", "Tomatensuppe", "Salamipizza"]
)
async def test_common_ready_food_has_an_estimate(manager: Any, name: str) -> None:
    """Typed on the list it counts in the total."""
    price = manager.best_price(name, manager.today())[1]
    assert price is not None and price.price > 0.5


async def test_tap_water_is_free(manager: Any) -> None:
    recipe = manager.add_recipe({"name": "Tee Test", "ingredients": "1 l Leitungswasser"})
    assert manager.recipe_cost(manager.recipes[recipe["id"]])["total"] == 0


@pytest.mark.parametrize(
    ("name", "category", "place"),
    [
        ("Dr. Oetker Bistro Baguette Salami", "Brot & Backwaren", inventory.LOCATION_FREEZER),
        ("Steinofenpizza Salami", "Sonstiges", inventory.LOCATION_FREEZER),
        ("Schokopudding", "Sonstiges", inventory.LOCATION_FRIDGE),
        ("Puddingpulver Vanille", "Backen & Süßes", inventory.LOCATION_PANTRY),
        ("Baguette", "Brot & Backwaren", inventory.guess_location("Brot", "Brot & Backwaren")),
        ("Ravioli in Tomatensauce", "Konserven & Gläser", inventory.LOCATION_PANTRY),
    ],
)
def test_where_ready_food_is_kept(name: str, category: str, place: str) -> None:
    """A frozen baguette is no bread for the pantry that has to be eaten soon."""
    assert inventory.guess_location(name, category) == place
