"""How much of a shopping item goes into the trolley (1.5.1).

Every shopping item has a count: the whole packs its price is for (item["packs"]), one for
an article added by hand, or the number the user set on the row (item["count"], with
"count_base": the packs needed when it was set). With the pack of the item's product the
row reads "2 × Spaghetti 500 g" (and "brauchst 400 g" when the recipes need less); without
a product it stays "750 g Rinderhackfleisch" – a count on such a row buys its amount that
often ("2 × 500 g Hackfleisch"). The to-do entity, the copied list and the assistant use
text() – the count only where it says something (two or more, or set by the user)."""

from __future__ import annotations

import math
import re
from typing import Any

from .ingredients import format_amount, guess_category, ingredient_key, parse_ingredient
from .pricing import (
    COUNT_UNITS,
    PriceEntry,
    pack_text,
    package_need,
    piece_weight_known,
    to_pricing_base,
)

MAX_COUNT = 99
# "2 × Butter", "2x Butter" – the count written in front of a to-do text
_COUNT_PREFIX_RE = re.compile(r"^\s*(\d{1,2})\s*[×xX]\s+(\S.*)$")


def user_count(item: dict[str, Any]) -> int | None:
    """The count the user set on the item (None: the packs the amounts need)."""
    try:
        value = int(item.get("count") or 0)
    except (TypeError, ValueError):
        return None
    return min(value, MAX_COUNT) if value > 0 else None


def item_name(item: dict[str, Any]) -> str:
    """'Butter' of '250 g Butter'."""
    if item.get("name"):
        return str(item["name"])
    summary = str(item.get("summary") or "")
    return parse_ingredient(summary)["name"] or summary


def item_pack(item: dict[str, Any]) -> tuple[float, str] | None:
    """The pack the item is bought in: (amount, unit) in g / ml / Stück of its product, else
    of the price the user picked for it (an offer or a pack of the article search); None
    for a row without a product."""
    product = item.get("product") if isinstance(item.get("product"), dict) else None
    chosen = item.get("chosen") if isinstance(item.get("chosen"), dict) else None
    for source, amount_key, unit_key in (
        (product, "pack_amount", "pack_unit"),
        (chosen, "amount", "unit"),
    ):
        if not source or not source.get(amount_key) or not source.get(unit_key):
            continue
        try:
            amount, unit = to_pricing_base(float(source[amount_key]), str(source[unit_key]))
        except (TypeError, ValueError):
            continue
        if amount and unit in ("g", "ml", "Stück"):
            return float(amount), unit
    return None


def multiplies(item: dict[str, Any], pack: tuple[float, str] | None) -> bool:
    """Does a count on the row buy its whole amount that often ("2 × 500 g Hackfleisch")?
    A weight without a pack – no product says how it is sold."""
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    return pack is None and bool(amounts) and not set(amounts) <= COUNT_UNITS


def _article(item: dict[str, Any], pack: tuple[float, str] | None) -> PriceEntry | None:
    """The article of a planned item as an entry, so the count is the packs of its price."""
    if pack is None or item.get("source") != "plan" or not item.get("product_id"):
        return None
    return PriceEntry(name="", amount=pack[0], unit=pack[1], price=0.0, article=True)


def natural_count(item: dict[str, Any], pack: tuple[float, str] | None = None) -> int:
    """The packs the item needs without the user's count: by its amounts and pack, else
    the packs of its price, else one (an article added by hand, a weight without a pack)."""
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    if multiplies(item, pack):
        return 1
    manual = item.get("source") != "plan"
    key = str(item.get("key") or ingredient_key(item_name(item)))
    # "2 Butter": packs, unless it is sold by the piece ("2 Zitronen" of a 4-piece net)
    by_piece = pack is not None and (pack[1] == "Stück" or piece_weight_known(key))
    if manual and amounts and set(amounts) <= COUNT_UNITS and not by_piece:
        return max(1, math.ceil(sum(amounts.values()) - 1e-6))
    if amounts and pack is not None:
        category = item.get("category") or guess_category(item_name(item))
        need = package_need(amounts, key, pack[0], pack[1], False, category, _article(item, pack))
        if need > 0:
            return max(1, math.ceil(need / pack[0] - 1e-6))
    packs = item.get("packs")
    if user_count(item) is None and isinstance(packs, int) and packs > 0:
        return packs
    base = item.get("count_base")
    return base if isinstance(base, int) and base > 0 else 1


def item_count(item: dict[str, Any]) -> int:
    """How many go into the trolley."""
    return user_count(item) or natural_count(item, item_pack(item))


def need_text(item: dict[str, Any]) -> str:
    """'400 g' / '3 + 500 g' – what the recipes (or the user's text) ask for."""
    amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
    return " + ".join(format_amount(amount, unit) for unit, amount in amounts.items() if amount)


def counted(item: dict[str, Any], cost: tuple[float, int] | None) -> tuple[float, int] | None:
    """The cost (price, packs) of an item with the user's count: count × the pack price
    (a weight without a pack: count × the price of its amount)."""
    count = user_count(item)
    if cost is None or count is None or not cost[1]:
        return cost
    if multiplies(item, item_pack(item)):
        return round(cost[0] * count, 2), cost[1] * count
    if cost[1] == count:
        return cost
    return round(cost[0] / cost[1] * count, 2), count


def quantity(item: dict[str, Any]) -> dict[str, Any]:
    """The quantity of a row for the panel: {count, user (set by hand), product (the row has
    a pack: "2 × Name 500 g"), pack ("500 g" | None), name, need ("400 g", only when it
    differs from what is bought), full ("2 × Spaghetti 500 g"), text (see text()), label
    (what the count stands in front of: the name, or "500 g Hackfleisch" of a weight
    without a pack), counted (the row shows its count and − / +: a pack, a count set by
    hand, or an article added by hand – "750 g Rinderhackfleisch" of the plan stays as it
    is)}."""
    pack = item_pack(item)
    count = user_count(item) or natural_count(item, pack)
    name = item_name(item)
    size = pack_text(*pack) if pack and pack != (1.0, "Stück") else None
    need = need_text(item)
    user = user_count(item) is not None
    if pack is not None and need:
        amounts = item["amounts"]
        key = str(item.get("key") or ingredient_key(name))
        category = item.get("category") or guess_category(name)
        wanted = package_need(amounts, key, pack[0], pack[1], False, category, _article(item, pack))
        manual = item.get("source") != "plan"
        if abs(wanted - count * pack[0]) <= 0.01 * pack[0] or (
            manual and set(amounts) <= COUNT_UNITS
        ):
            need = ""  # exactly the packs (or "2 Butter": the count itself)
    elif not user:
        need = ""  # the summary already says it
    label = name
    if multiplies(item, pack):
        label, need = str(item.get("summary") or name), ""
    full = f"{count} × {label}{f' {size}' if size else ''}"
    product = pack is not None
    if product or user:
        text = full if count > 1 or user else str(item.get("summary") or name)
    else:
        text = str(item.get("summary") or name)
    return {
        "count": count,
        "user": user,
        "product": product,
        "pack": size,
        "name": name,
        "label": label,
        "need": need or None,
        "full": full,
        "text": text,
        "counted": product or user or item.get("source") != "plan",
    }


def text(item: dict[str, Any]) -> str:
    """The item for the to-do entity, a copied list and the assistant: '2 × Spaghetti
    500 g' when two or more packs are bought (or the user set the count), else its summary
    ('400 g Spaghetti', 'Butter')."""
    return quantity(item)["text"]


def parse_count_text(value: str) -> tuple[int, str] | None:
    """(count, rest) of '3 × Spaghetti 500 g' (a count typed in the to-do app)."""
    match = _COUNT_PREFIX_RE.match(str(value or ""))
    if not match:
        return None
    return int(match[1]), match[2].strip()
