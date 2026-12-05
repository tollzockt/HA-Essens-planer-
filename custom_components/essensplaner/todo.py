"""Shopping list as a todo entity."""

from __future__ import annotations

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import EssensplanerEntity
from .ingredients import fold
from .manager import EssensplanerManager
from .quantity import parse_count_text, quantity


def _status(status: TodoItemStatus | str | None) -> str | None:
    if status is None:
        return None
    return status.value if isinstance(status, TodoItemStatus) else str(status)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the shopping list."""
    async_add_entities([ShoppingListEntity(entry.runtime_data)])


class ShoppingListEntity(EssensplanerEntity, TodoListEntity):
    """The Essensplaner shopping list."""

    _attr_icon = "mdi:cart"
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
        | TodoListEntityFeature.MOVE_TODO_ITEM
        | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
    )

    def __init__(self, manager: EssensplanerManager) -> None:
        """Initialize the list."""
        super().__init__(manager, "shopping_list")

    @property
    def todo_items(self) -> list[TodoItem]:
        """Items of the list."""
        return [
            TodoItem(
                uid=item["uid"],
                # 1.5.1: with the count ("2 × Spaghetti 500 g")
                summary=quantity(item)["text"],
                status=TodoItemStatus(item.get("status", "needs_action")),
                description=item.get("description") or None,
            )
            for item in self.manager.shopping
        ]

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add an item."""
        self.manager.shopping_add(
            item.summary or "",
            description=item.description,
            status=_status(item.status) or TodoItemStatus.NEEDS_ACTION.value,
        )

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Update an item."""
        assert item.uid
        summary = item.summary
        current = next((i for i in self.manager.shopping if i.get("uid") == item.uid), None)
        if current is not None and summary is not None:
            # 1.5.1: the shown text carries the count – unchanged it is no new name, and
            # another number in front of it ("3 × Spaghetti 500 g") is the new count
            qty = quantity(current)
            known = {fold(qty["full"].split(" × ", 1)[-1]), fold(qty["name"])}
            if summary.strip() == qty["text"]:
                summary = None
            elif (counted := parse_count_text(summary)) and fold(counted[1]) in known:
                self.manager.shopping_set_count(item.uid, counted[0])
                summary = None
        self.manager.shopping_update(
            item.uid,
            summary=summary,
            status=_status(item.status),
            description=item.description,
        )

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Delete items."""
        self.manager.shopping_delete(uids)

    async def async_move_todo_item(self, uid: str, previous_uid: str | None = None) -> None:
        """Re-order an item."""
        self.manager.shopping_move(uid, previous_uid)
