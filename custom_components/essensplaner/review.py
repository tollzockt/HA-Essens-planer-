"""Recipes that wait for approval ("Neue Rezepte prüfen", 1.11.0): nothing gets into the
recipe book by itself without somebody looking at it.

They live in manager.review_recipes, apart from the book (like the trials of trials.py): no
list, search, suggestion, plan, export, sensor, voice answer or AI prompt sees them. Only
what shows, changes, prices or deletes a recipe by its id finds them
(resolve_recipe(waiting=True), update_recipe(), delete_recipe()).

A waiting recipe is a normal one (manager._build_recipe()) with "review": {origin, created:
ISO date, product_id, reason, hints}. Where they come from (origin):

* "product": ready food (ready.py) the household has in stock, bought or marked with ⭐ –
  refresh_proposals(), by rules, without an AI, once per article,
* "import": a new recipe imported by its link (setting review_imports),
* "service": the service add_recipe with review: true.

release_recipe() moves one into the book with the same id, reject_recipe() removes it and
remembers its article or link ("review_rejected"). Recipes of older versions made from an
article are repaired once (repair_article_recipes()): the lost link to the article, the
portions of one pack; "fixed" {at, texts} tells the user until he taps "Passt".
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, datetime
import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .ingredients import fold, format_ingredient, parse_ingredient
from .kinds import KIND_AUTO, KIND_LABELS, SOURCE_RULE, recipe_kind, resolve_kind
from .pricing import format_eur, pack_text
from .products import (
    PICK_BOUGHT,
    RECIPE_KIND_TAGS,
    RECIPE_STEP,
    SOURCE_RECEIPT,
    are_auto_tags,
    brand_in_title,
    core_name,
    diets,
    product_title,
    recipe_data,
)
from .ready import EAT_NONE, Ready, known_pack, ready_of, same_food
from .retailers import RETAILERS, is_store_brand, retailer_name
from .trials import stored_recipes

if TYPE_CHECKING:
    from .manager import EssensplanerManager
    from .products import ProductStore

_LOGGER = logging.getLogger(__name__)

ORIGIN_PRODUCT = "product"
ORIGIN_IMPORT = "import"
ORIGIN_SERVICE = "service"
ORIGINS = (ORIGIN_PRODUCT, ORIGIN_IMPORT, ORIGIN_SERVICE)

ACTION_RELEASE = "release"
ACTION_REJECT = "reject"
ACTION_OK = "ok"
ACTIONS = (ACTION_RELEASE, ACTION_REJECT, ACTION_OK)

MAX_PROPOSALS = 12
MAX_REJECTED = 500
MAX_HINTS = 6
TEXT_MAX = 200
FIXED_VERSION = 1
MAX_SERVINGS = 100

# the proposals are looked through again this many seconds after one of these changes
REVIEW_DELAY = 5
REVIEW_CHANGES = frozenset({"inventory", "shopping", "products", "prices"})

REASON_STOCK = "aus deinem Vorrat"
REASON_BOUGHT = "schon gekauft"
REASON_FAVORITE = "⭐ Lieblingsprodukt"
REASON_SERVICE = "über eine Aktion angelegt"

_NOTES_RE = re.compile(r"^\s*(\S.*) von (\S.*?)\s*$", re.MULTILINE)
_RETAILER_BY_NAME = {fold(info["name"]): retailer for retailer, info in RETAILERS.items()}
_PACK_UNITS = frozenset({"", "Pck.", "Packung", "Stück"})
# an edit of these alone says nothing about the recipe itself
_MARKS = frozenset({"favorite", "rating"})


def _text(value: Any, limit: int = TEXT_MAX) -> str:
    return " ".join(str(value or "").split())[:limit]


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _portions(count: int) -> str:
    return "1 Portion" if count == 1 else f"{count} Portionen"


# ----------------------------------------------------------------------
# Recipes made from an article
# ----------------------------------------------------------------------


def _noted_article(recipe: dict[str, Any]) -> tuple[str, str] | None:
    """(title, retailer) of the note a recipe made from a product has ("Dr. Oetker Bistro
    Baguette Salami von REWE")."""
    line = (recipe.get("ingredients") or [{}])[0]
    names = [fold(str(recipe.get("name") or "")), fold(str(line.get("name") or ""))]
    for title, store in _NOTES_RE.findall(str(recipe.get("notes") or "")):
        retailer = _RETAILER_BY_NAME.get(fold(store))
        if retailer and any(name and name in fold(title) for name in names):
            return title, retailer
    return None


def is_article_recipe(recipe: dict[str, Any]) -> bool:
    """Was this recipe made from an article (products.recipe_data())? One ingredient and
    the step or the note such a recipe gets."""
    if len(recipe.get("ingredients") or []) != 1:
        return False
    return recipe.get("steps") == [RECIPE_STEP] or _noted_article(recipe) is not None


def _words(product: dict[str, Any]) -> set[str]:
    return set(core_name(str(product.get("name") or ""), str(product.get("brand") or "")).split())


def same_line(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """The same brand line at two chains ("Ristorante Pizza, versch. Sorten" and "Ristorante
    Pizza Salami" of Dr. Oetker): one recipe is enough. Never a chain's own brand."""
    if a.get("retailer") == b.get("retailer"):
        return False
    names = [fold(str(p.get("brand") or "")) for p in (a, b)]
    for one, other in ((0, 1), (1, 0)):
        if not names[one] and names[other]:
            # a leaflet without a brand field: "Dr. Oetker Bistro Baguette"
            names[one] = brand_in_title(str((a, b)[one].get("name") or ""), {names[other]})
    brands = [set(name.split()) for name in names]
    if not all(brands) or not (brands[0] <= brands[1] or brands[1] <= brands[0]):
        return False
    if any(is_store_brand(n, p["retailer"]) for n, p in zip(names, (a, b), strict=True)):
        return False
    if diets(product_title(a)) != diets(product_title(b)):
        return False
    mine, other = (_words(p) - brands[0] - brands[1] for p in (a, b))
    return bool(mine and other) and (mine <= other or other <= mine)


def _is_receipt_name(product: dict[str, Any], other: dict[str, Any]) -> bool:
    """Is an article a receipt line made only a shorter name of another one ("Bistro Baguette
    Salami" of "Dr. Oetker Bistro Baguette Salami 250g", at quite another price)?"""
    if product.get("sources") != [SOURCE_RECEIPT] or product.get("brand"):
        return False
    if product["retailer"] != other["retailer"] and (
        not other.get("brand") or is_store_brand(other["brand"], other["retailer"])
    ):
        return False
    mine, its = _words(product), _words(other)
    brand = set(fold(str(other.get("brand") or "")).split())
    return (
        len(mine) >= 2
        and its - brand <= mine <= its | brand
        and same_food(product["name"], product_title(other))
    )


def _line_texts(line: dict[str, Any]) -> list[dict[str, Any]]:
    """An ingredient as the editors show it (the panel, the services), read again."""
    note = f" ({line['note']})" if line.get("note") else ""
    plain = " ".join(
        str(p) for p in (line.get("amount") or "", line.get("unit"), line["name"]) if p
    )
    return [parse_ingredient(plain + note), parse_ingredient(format_ingredient(line))]


def _plain_name(name: str, brand: str = "") -> str:
    """A name without its pack size, spaces, hyphens and the brand: "Dr. Oetker
    Bistro-Baguette Salami 250g" and "Bistro Baguette Salami" are one."""
    return core_name(name, brand).replace(" ", "")


def names_article(name: str, product: dict[str, Any]) -> bool:
    """Is an ingredient called like an article – but for the pack size, spaces, hyphens and
    the brand?"""
    brand = str(product.get("brand") or "")
    return _plain_name(name, brand) == _plain_name(str(product.get("name") or ""), brand)


def keep_links(
    lines: list[Any], old: Iterable[dict[str, Any]], products: ProductStore | None = None
) -> list[Any]:
    """The ingredients of an edited recipe as text keep their article (1.11.0): a line that
    is still called the same (folded) gets the product_id and the aisle of the old one,
    also when only the pack size, a hyphen or the brand (products: of the article) changed
    – another food drops it. Lines that are no text come back as they are."""
    linked = [line for line in old if isinstance(line, dict) and line.get("product_id")]
    if not linked:
        return lines
    known = [(line, _line_texts(line)) for line in linked]

    def renamed(name: str, before: dict[str, Any]) -> bool:
        product = products.get(before["product_id"]) if products is not None else None
        if products is None or product is None:
            return _plain_name(name) == _plain_name(before["name"])
        brand = str(product.get("brand") or "")
        if not brand:  # it may stand in front of the name: "Dr. Oetker Bistro Baguette"
            brands = {fold(str(p.get("brand") or "")) for p in products.products.values()}
            brand = brand_in_title(product["name"], brands)
        return _plain_name(name, brand) in (
            _plain_name(before["name"], brand),
            _plain_name(product["name"], brand),
        )

    result: list[Any] = []
    for raw in lines:
        if not isinstance(raw, str):
            result.append(raw)
            continue
        line = parse_ingredient(raw)
        for before, texts in known:
            if line in texts:
                line = dict(before)  # not touched
                break
            if any((line["name"], line["note"]) == (t["name"], t["note"]) for t in texts):
                # the name may have a comma or brackets the text was cut at
                line = {**before, "amount": line["amount"], "unit": line["unit"]}
                break
            if fold(line["name"]) in {fold(n["name"]) for n in (before, *texts)}:
                line["product_id"] = before["product_id"]
                line["category"] = before.get("category") or line["category"]
                break
        else:
            for before in linked:
                if renamed(line["name"], before):
                    line["product_id"] = before["product_id"]
                    line["category"] = before.get("category") or line["category"]
                    break
        result.append(line)
    return result


# ----------------------------------------------------------------------
# The manager's part
# ----------------------------------------------------------------------


class ReviewMixin:
    """The recipes of the manager that wait for approval, and the recipes of articles."""

    recipes: dict[str, dict[str, Any]]
    review_recipes: dict[str, dict[str, Any]]
    review_rejected: dict[str, str]
    review_products: bool
    review_imports: bool

    def _init_review_data(self: EssensplanerManager) -> None:
        self.review_recipes = {}
        # {product id or link: ISO date} of what the user did not want, oldest first
        self.review_rejected = {}
        # settings (stored with the data: every user may switch them, no reload)
        self.review_products = True
        self.review_imports = True
        self._review_timer: Callable[[], None] | None = None
        self._article_index: tuple[int, dict[str, str], dict[str, str]] | None = None

    def _load_review_data(self: EssensplanerManager, data: dict[str, Any]) -> None:
        """Read the stored keys (missing before 1.11.0)."""
        today = self.today()
        self.review_recipes = {}
        for rid, recipe in stored_recipes(data.get("review_recipes"), self.recipes):
            raw = recipe.get("review") if isinstance(recipe.get("review"), dict) else {}
            hints = raw.get("hints") if isinstance(raw.get("hints"), list) else []
            origin = raw.get("origin")
            recipe["review"] = {
                "origin": origin if origin in ORIGINS else ORIGIN_SERVICE,
                "created": (_day(raw.get("created")) or today).isoformat(),
                "product_id": str(raw["product_id"]) if raw.get("product_id") else None,
                "reason": _text(raw.get("reason")),
                "hints": [_text(hint) for hint in hints if hint][:MAX_HINTS],
                # the user changed it while it waits: nothing takes it away by itself
                **({"edited": True} if raw.get("edited") is True else {}),
            }
            self.review_recipes[rid] = recipe
        rejected = data.get("review_rejected")
        self.review_rejected = {
            str(key): str(value)[:10]
            for key, value in (rejected if isinstance(rejected, dict) else {}).items()
            if key and isinstance(value, str)
        }
        self.review_products = data.get("review_products") is not False
        self.review_imports = data.get("review_imports") is not False
        self._article_index = None

    def _review_data(self: EssensplanerManager) -> dict[str, Any]:
        """The keys for saving."""
        return {
            "review_recipes": self.review_recipes,
            "review_rejected": self.review_rejected,
            "review_products": self.review_products,
            "review_imports": self.review_imports,
        }

    # ------------------------------------------------------------------
    # Recipes of articles
    # ------------------------------------------------------------------

    def _article_recipes(self: EssensplanerManager) -> tuple[dict[str, str], dict[str, str]]:
        """The recipes of the book made from one article: ({product id: recipe id}, {folded
        name: recipe id}); kept until recipes or products change. One made by "Als Rezept
        speichern" comes before a homemade dish of the article ("Nudeln für die Kinder")."""
        store = self.products
        if self._article_index is None or self._article_index[0] != store.revision:
            by_id: dict[str, str] = {}
            by_name: dict[str, str] = {}
            dishes: dict[str, str] = {}
            for rid, recipe in self.recipes.items():
                lines = recipe.get("ingredients") or []
                if len(lines) != 1:
                    continue
                made = is_article_recipe(recipe)
                if pid := store.resolve(lines[0].get("product_id")):
                    (by_id if made else dishes).setdefault(pid, rid)
                if pid or made:
                    by_name.setdefault(fold(recipe["name"]), rid)
            by_id = {**dishes, **by_id}
            self._article_index = (store.revision, by_id, by_name)
        return self._article_index[1], self._article_index[2]

    def _is_made_of(
        self: EssensplanerManager, recipe: dict[str, Any], product: dict[str, Any]
    ) -> bool:
        """May a recipe that is called like an article be the one of this article? Not when
        it is made with another one that only has the same title (another pack or store
        brand) – with its twin or the same brand line at another chain it is."""
        ids = [(recipe.get("review") or {}).get("product_id")]
        ids += [line.get("product_id") for line in recipe.get("ingredients") or []]
        own = next((found for pid in ids if (found := self.products.get(pid))), None)
        if own is None or not product.get("id"):
            return True
        return own["id"] in self.products.article_ids(product["id"]) or same_line(own, product)

    def article_recipe(self: EssensplanerManager, product: dict[str, Any]) -> dict[str, Any] | None:
        """The recipe of the book made from an article (a product or a stock item like one,
        products.food_of_item()): by its id, else by its title."""
        by_id, by_name = self._article_recipes()
        if rid := by_id.get(str(product.get("id") or "")):
            return self.recipes.get(rid)
        recipe = self.recipes.get(by_name.get(fold(product_title(product)), ""))
        return recipe if recipe is not None and self._is_made_of(recipe, product) else None

    def shown_recipe(self: EssensplanerManager, product: dict[str, Any]) -> dict[str, Any] | None:
        """The recipe of the book that is this article eaten as it is: the one its card shows
        and "Als Rezept speichern" changes. None for a homemade dish whose one ingredient is
        bought as "Spaghetti Nr. 5", and when the user says it is an ingredient."""
        if (product.get("eat") or {}).get("kind") == EAT_NONE:
            return None
        recipe = self.article_recipe(product)
        if recipe is None or (ready_of(product) is None and not is_article_recipe(recipe)):
            return None
        return recipe

    def waiting_article(
        self: EssensplanerManager, product: dict[str, Any]
    ) -> dict[str, Any] | None:
        """The waiting recipe made from an article: by its id, else by its title."""
        title = fold(product_title(product))
        called: dict[str, Any] | None = None
        for recipe in self.review_recipes.values():
            pid = self.products.resolve(recipe["review"].get("product_id"))
            if pid and pid == product.get("id"):
                return recipe
            if (
                called is None
                and is_article_recipe(recipe)
                and fold(recipe["name"]) == title
                and self._is_made_of(recipe, product)
            ):
                called = recipe
        return called

    def ready_view(self: EssensplanerManager, product: dict[str, Any]) -> dict[str, Any] | None:
        """What an article is as food for the panel: {kind, servings, recipe_id | None}, None
        for an ingredient. With a recipe its kind and portions (the user may have changed
        them) – also for an ingredient somebody saved as a recipe."""
        if (recipe := self.shown_recipe(product)) is not None:
            return {
                "kind": recipe_kind(recipe),
                "servings": recipe.get("servings") or 1,
                "recipe_id": recipe["id"],
            }
        if (ready := ready_of(product)) is None:
            return None
        return {"kind": ready.kind, "servings": ready.servings, "recipe_id": None}

    def _change_data(
        self: EssensplanerManager, current: dict[str, Any], changes: dict[str, Any]
    ) -> dict[str, Any]:
        """The changes of the check sheet ({name?, servings?, kind?, tags?}) as recipe data;
        the tags nobody chose follow the kind. The kind an article has anyway is no choice
        (the sheet always sends one): it stays by the rules. Error invalid_kind."""
        from .manager import _error  # the manager imports this module

        data: dict[str, Any] = {}
        if name := _text(changes.get("name"), 120):
            data["name"] = name
        if servings := changes.get("servings"):
            data["servings"] = max(1, min(MAX_SERVINGS, int(servings)))
        if changes.get("tags"):
            data["tags"] = changes["tags"]
        if raw := changes.get("kind"):
            kind = resolve_kind(raw)
            if kind is None:
                raise _error("invalid_kind", kind=raw)
            automatic = is_article_recipe(current) and are_auto_tags(current["tags"])
            if automatic and "tags" not in data:
                if kind == recipe_kind(current):
                    return data
                if kind != KIND_AUTO:
                    data["tags"] = list(RECIPE_KIND_TAGS[kind])
            data["kind"] = kind
        return data

    def with_changes(
        self: EssensplanerManager, data: dict[str, Any], changes: dict[str, Any]
    ) -> dict[str, Any]:
        """The data of a new recipe with the changes of the user (his kind is his choice)."""
        changed = self._change_data(data, changes)
        kept = {k: v for k, v in data.items() if k != "kind_source" or "kind" not in changed}
        return {**kept, **changed}

    def _require_free_name(self: EssensplanerManager, name: str, rid: str | None = None) -> None:
        from .manager import _error

        other = self.get_recipe_by_name(name)
        if other is not None and other["id"] != rid:
            raise _error("recipe_exists", name=other["name"])

    def change_article_recipe(
        self: EssensplanerManager, recipe_id: str, changes: dict[str, Any]
    ) -> dict[str, Any]:
        """The recipe of the book an article has, with the changes of the check sheet that
        are any. Errors recipe_exists, invalid_kind."""
        recipe = self.recipes[recipe_id]
        data = self._change_data(recipe, changes)
        if data.get("kind") == recipe_kind(recipe):
            del data["kind"]
            if not changes.get("tags"):
                data.pop("tags", None)
        data = {field: value for field, value in data.items() if recipe.get(field) != value}
        if not data:
            return recipe
        if "name" in data:
            self._require_free_name(data["name"], recipe_id)
        return self.update_recipe(recipe_id, data)

    def article_eat_changed(
        self: EssensplanerManager, product: dict[str, Any], before: dict[str, Any] | None = None
    ) -> None:
        """ "Als Essen" of an article was changed (before: the choice until now): its recipe in
        the book follows – the portions as long as it is one pack –, its waiting proposal too."""
        chosen = product.get("eat") or before or {}  # None after a kind: by the rules again
        recipe, eaten = self.article_recipe(product), ready_of(product)
        if recipe and eaten and chosen.get("kind", EAT_NONE) != EAT_NONE:
            changes: dict[str, Any] = {"kind": eaten.kind}
            one_pack = self._is_one_pack(recipe["ingredients"][0], known_pack(product))
            if one_pack:
                changes["servings"] = eaten.servings
            if one_pack or is_article_recipe(recipe):
                self.change_article_recipe(recipe["id"], changes)
        recipe = self.waiting_article(product)
        if recipe is None or recipe["review"]["origin"] != ORIGIN_PRODUCT:
            return
        if recipe["review"].get("edited"):
            return  # the user's own portions and kind by now
        ready = ready_of(product)
        if ready is None:
            del self.review_recipes[recipe["id"]]
        else:
            changes = {"servings": ready.servings, "kind": ready.kind}
            data = self._change_data(recipe, changes)
            self.review_recipes[recipe["id"]] = self._build_recipe(data, recipe)
        self._changed("review")

    # ------------------------------------------------------------------
    # Waiting, release, reject
    # ------------------------------------------------------------------

    def add_waiting(
        self: EssensplanerManager,
        data: dict[str, Any],
        origin: str,
        product_id: str | None = None,
        reason: str = "",
        hints: Iterable[str] = (),
        notify: bool = True,
    ) -> dict[str, Any]:
        """Store the data of a recipe for the review."""
        recipe = self._build_recipe(data)
        if is_article_recipe(recipe):
            recipe["fixed_v"] = FIXED_VERSION
        recipe["review"] = {
            "origin": origin,
            "created": self.today().isoformat(),
            "product_id": product_id,
            "reason": _text(reason),
            "hints": [_text(hint) for hint in hints][:MAX_HINTS],
        }
        self.review_recipes[recipe["id"]] = recipe
        if notify:
            self._changed("review")
        return recipe

    def import_waiting(
        self: EssensplanerManager, data: dict[str, Any]
    ) -> tuple[dict[str, Any], bool]:
        """A recipe imported by its link waits for approval: (recipe, created). The same
        link again updates the waiting one."""
        url = str(data.get("source_url") or "")
        if (recipe := self.waiting_like(data)) is not None:
            return self.update_waiting(recipe["id"], data), False
        name = str(data.get("name") or "").strip()
        if fold(name) in {fold(r["name"]) for r in self.review_recipes.values()}:
            data = {**data, "name": f"{name} (Import)"}  # another page's recipe of this name
        hints: list[str] = []
        if not data.get("ingredients"):
            hints.append("Keine Zutaten gefunden – bitte nachtragen.")
        if not data.get("steps"):
            hints.append("Keine Zubereitung gefunden.")
        if not data.get("servings"):
            count = _portions(self.default_servings)
            hints.append(
                f"Auf der Seite steht nicht, für wie viele es reicht – {count} angenommen."
            )
        if day := _day(self.review_rejected.get(url)):
            hints.append(f"Am {day:%d.%m.%Y} hast du es schon einmal abgelehnt.")
        host = (urlsplit(url).hostname or "").removeprefix("www.")
        reason = f"importiert von {host}" if host else "importiert"
        return self.add_waiting(data, ORIGIN_IMPORT, reason=reason, hints=hints), True

    def waiting_like(self: EssensplanerManager, data: dict[str, Any]) -> dict[str, Any] | None:
        """The waiting recipe of a link or a service that is this one again (it is updated,
        not doubled): the same link, else the same name when only one of them has a link – an
        action never takes the place of an import."""
        url = str(data.get("source_url") or "").strip()
        name = fold(str(data.get("name") or ""))
        called: dict[str, Any] | None = None
        for recipe in self.review_recipes.values():
            link = recipe.get("source_url") or ""
            if url and link == url:
                return recipe
            if (
                called is None
                and fold(recipe["name"]) == name
                and not (url and link)
                and recipe["review"]["origin"] != ORIGIN_PRODUCT
                and (url or recipe["review"]["origin"] == ORIGIN_SERVICE)
            ):
                called = recipe
        return called

    def waiting_named(self: EssensplanerManager, query: str | None) -> dict[str, Any] | None:
        """The waiting recipe with exactly this id or name, unless the book has one."""
        if not query or not self.review_recipes or query in self.recipes:
            return None
        if (found := self.review_recipes.get(query)) is not None:
            return found
        if not (key := fold(query)) or self.get_recipe_by_name(query) is not None:
            return None
        return next(
            (
                r
                for r in self.review_recipes.values()
                if fold(r["name"]) == key
                and (r["review"]["origin"] != ORIGIN_PRODUCT or r["review"].get("edited"))
            ),
            None,
        )

    def update_waiting(
        self: EssensplanerManager,
        recipe_id: str,
        data: dict[str, Any],
        notify: bool = True,
        anew: bool = False,
    ) -> dict[str, Any]:
        """New data for a waiting recipe: it keeps waiting. anew: nothing of the old one
        stays but its place (the steps of yesterday's idea are not those of today's)."""
        waiting = self.review_recipes[recipe_id]
        updated = self._build_recipe(data, None if anew else waiting)
        if anew:
            updated.update({field: waiting[field] for field in ("id", "created", "review")})
        self.review_recipes[recipe_id] = updated
        if notify:
            self._changed("review")
        return updated

    def _require_waiting(self: EssensplanerManager, recipe_id: str) -> dict[str, Any]:
        from .manager import _error

        recipe = self.review_recipes.get(recipe_id)
        if recipe is None:
            raise _error("recipe_not_found", name=recipe_id)
        return recipe

    def release_recipe(
        self: EssensplanerManager,
        recipe_id: str,
        changes: dict[str, Any] | None = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        """ "Freigeben": a waiting recipe goes into the book with the same id, with the
        changes {name?, servings?, kind?, tags?} of the user. Errors recipe_not_found,
        recipe_exists (the name is taken: it stays waiting), invalid_kind."""
        if recipe_id not in self.review_recipes and (known := self.recipes.get(recipe_id)):
            return known  # tapped twice
        waiting = self._require_waiting(recipe_id)
        data = self._change_data(waiting, changes or {})
        self._require_free_name(data.get("name") or waiting["name"])
        recipe = self._build_recipe(data, waiting) if data else dict(waiting)
        article = recipe.pop("review").get("product_id")
        recipe["updated"] = dt_util.utcnow().isoformat()
        del self.review_recipes[recipe_id]
        self.recipes[recipe_id] = recipe
        self.forget_rejected(recipe)
        if article and self.products.resolve(article) not in self.linked_ids(recipe):
            self.remember_decided([article])  # released as another dish: done with it
        self._article_index = None
        if notify:
            self._changed("recipe_added")
        return recipe

    def reject_recipe(
        self: EssensplanerManager, recipe_id: str, notify: bool = True
    ) -> dict[str, Any]:
        """ "Ablehnen": a waiting recipe goes; its article is not proposed again. Error
        recipe_not_found."""
        recipe = self._require_waiting(recipe_id)
        del self.review_recipes[recipe_id]
        self.remember_rejected(recipe)
        if notify:
            self._changed("review")
        return recipe

    def confirm_fixed(
        self: EssensplanerManager,
        recipe_id: str,
        changes: dict[str, Any] | None = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        """ "Passt": the user saw what was corrected in a recipe of the book (and may have
        changed it). Errors recipe_not_found, recipe_exists, invalid_kind."""
        from .manager import _error

        recipe = self.recipes.get(recipe_id)
        if recipe is None:
            raise _error("recipe_not_found", name=recipe_id)
        if changes:
            recipe = self.change_article_recipe(recipe_id, changes)
        if recipe.pop("fixed", None) is not None and notify:
            self._changed("review")
        return recipe

    def review_action(
        self: EssensplanerManager,
        ids: list[str],
        action: str,
        changes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The buttons of the review for one or many recipes: {done: [ids], left: how many the
        review still shows, recipes: [summary of what is in the book now], skipped: [{id,
        name, reason}]}. A name of the changes counts for one recipe only. What does not
        work is skipped as long as something else did – else its error."""
        from .manager import error_message

        ids = list(dict.fromkeys(ids))
        changes = dict(changes or {})
        if len(ids) != 1:
            changes.pop("name", None)
        done: list[str] = []
        recipes: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        failed: ServiceValidationError | None = None
        for rid in ids:
            try:
                if action == ACTION_RELEASE:
                    recipes.append(self.release_recipe(rid, changes, notify=False))
                elif action == ACTION_REJECT:
                    self.reject_recipe(rid, notify=False)
                else:
                    recipes.append(self.confirm_fixed(rid, changes, notify=False))
            except ServiceValidationError as err:
                failed = failed or err
                name = (self.review_recipes.get(rid) or {}).get("name") or ""
                skipped.append({"id": rid, "name": name, "reason": error_message(err)})
            else:
                done.append(rid)
        if done:
            self._changed("recipe_added" if action == ACTION_RELEASE else "review")
        elif failed is not None:
            raise failed
        return {
            "done": done,
            "left": len(self.review_recipes)
            + sum(1 for recipe in self.recipes.values() if recipe.get("fixed")),
            "recipes": [self.recipe_summary(recipe) for recipe in recipes],
            "skipped": skipped,
        }

    def set_review_settings(
        self: EssensplanerManager, products: bool | None = None, imports: bool | None = None
    ) -> dict[str, bool]:
        """What waits for approval: proposals from articles (switched off the waiting ones
        go, without being rejected), imported recipes."""
        if imports is not None:
            self.review_imports = imports
        if products is not None:
            self.review_products = products
            self.refresh_proposals(notify=False)
        self._changed("review")
        return {"products": self.review_products, "imports": self.review_imports}

    @staticmethod
    def _rejected_key(recipe: dict[str, Any]) -> str:
        """What is remembered of a rejected recipe: its article, else its link."""
        lines = recipe.get("ingredients") or []
        linked = lines[0].get("product_id") if len(lines) == 1 else None
        return str(
            (recipe.get("review") or {}).get("product_id")
            or linked
            or recipe.get("source_url")
            or ""
        )

    def linked_ids(self: EssensplanerManager, recipe: dict[str, Any]) -> set[str]:
        """The known articles a recipe is made with."""
        ids = (line.get("product_id") for line in recipe.get("ingredients") or [])
        return {found for pid in ids if (found := self.products.resolve(pid))}

    def remember_decided(self: EssensplanerManager, keys: Iterable[str]) -> None:
        """The user decided about these articles or links: they are not proposed again."""
        for key in keys:
            if not key:
                continue
            self.review_rejected.pop(key, None)
            self.review_rejected[key] = self.today().isoformat()
        while len(self.review_rejected) > MAX_REJECTED:
            del self.review_rejected[next(iter(self.review_rejected))]

    def remember_rejected(self: EssensplanerManager, recipe: dict[str, Any]) -> None:
        """Not again (a rejected recipe)."""
        self.remember_decided([self._rejected_key(recipe)])

    def articles_dropped(
        self: EssensplanerManager, before: dict[str, Any], after: dict[str, Any] | None = None
    ) -> None:
        """A recipe of the book was deleted, or changed (after) so that it is no longer made
        with an article: ready food the user had as a recipe once is not proposed again."""
        gone = self.linked_ids(before)
        if not gone and is_article_recipe(before) and (lost := self._lost_article(before)):
            gone = {lost["id"]}  # its link was lost
        if after is not None:
            gone -= self.linked_ids(after)
        self.remember_decided(
            pid
            for pid in sorted(gone)
            if ready_of(self.products.products[pid]) is not None
            or (after is None and is_article_recipe(before))
        )

    def forget_rejected(self: EssensplanerManager, recipe: dict[str, Any]) -> None:
        """The user wants it after all."""
        self.review_rejected.pop(self._rejected_key(recipe), None)

    # ------------------------------------------------------------------
    # Proposals from articles
    # ------------------------------------------------------------------

    def _household_articles(self: EssensplanerManager) -> list[tuple[dict[str, Any], str]]:
        """The products in stock, bought or marked ⭐ with the reason, the newest first."""
        store = self.products
        found: dict[str, tuple[str, str]] = {}
        for item in self.inventory:
            if (pid := store.resolve(item.get("product_id"))) and not item.get("dish"):
                added = str(item.get("added") or "")[:10]
                found[pid] = (max(added, found.get(pid, ("",))[0]), REASON_STOCK)
        last: dict[str, str] = {}
        for entries in store.picks.values():
            for pid, _count, iso, kind in entries:
                if kind == PICK_BOUGHT:
                    last[pid] = max(str(iso), last.get(pid, ""))
        for pid in store.bought_ids():
            if pid in found or (product := store.get(pid)) is None:
                continue
            regular = product.get("regular") or {}
            seen = regular.get("seen") if regular.get("source") == SOURCE_RECEIPT else None
            day = _day(last.get(pid) or seen)
            reason = f"gekauft am {day:%d.%m.}" if day else REASON_BOUGHT
            found[pid] = (day.isoformat() if day else "", reason)
        for pid in store.favorite_ids():
            found.setdefault(pid, ("", REASON_FAVORITE))
        rows = [(store.products[pid], when, reason) for pid, (when, reason) in found.items()]
        rows.sort(key=lambda row: (fold(product_title(row[0])), row[0]["id"]))
        rows.sort(key=lambda row: row[1], reverse=True)
        return [(product, reason) for product, _when, reason in rows]

    @staticmethod
    def _article_hints(product: dict[str, Any], ready: Ready) -> list[str]:
        """What to look at before an article becomes a recipe."""
        hints: list[str] = []
        pack = known_pack(product)
        if pack is None:
            hints.append("Die Packungsgröße ist nicht bekannt – bitte die Portionen prüfen.")
        elif ready.servings > 1:
            count = _portions(ready.servings)
            hints.append(f"Eine Packung ({pack_text(*pack)}) reicht für etwa {count}.")
        if product.get("sources") == [SOURCE_RECEIPT]:
            hints.append("Der Name kommt vom Kassenzettel – passt er?")
        return hints

    def refresh_proposals(self: EssensplanerManager, notify: bool = True) -> int:
        """Look for ready food the household has, buys or likes that is no recipe yet and
        put it into the review: at most MAX_PROPOSALS wait at a time, one per article and
        brand line, never one that has a recipe (or its name) or was rejected. Proposals
        whose article is gone, is no food any more or got a recipe go. After the start,
        every day and soon after the stock, the shopping, a receipt or a ⭐ changed (no
        requests, no AI). Returns the number of new ones."""
        store = self.products
        if not store.products:
            return 0  # empty or not filled yet
        waiting: list[dict[str, Any]] = []
        gone: list[str] = []
        for rid, recipe in self.review_recipes.items():
            if recipe["review"]["origin"] != ORIGIN_PRODUCT:
                continue
            product = store.get(recipe["review"].get("product_id"))
            if recipe["review"].get("edited"):
                # the user worked on it: only the user takes it away
                if product is not None:
                    waiting.append(product)
                continue
            if (
                not self.review_products
                or product is None
                or ready_of(product) is None
                or self.article_recipe(product) is not None
            ):
                gone.append(rid)
            else:
                waiting.append(product)
        for rid in gone:
            del self.review_recipes[rid]
        added = self._new_proposals(waiting) if self.review_products else []
        # the newest one last: the review shows what came last first
        for product, ready, reason in reversed(added):
            self.add_waiting(
                recipe_data(product),
                ORIGIN_PRODUCT,
                product_id=product["id"],
                reason=reason,
                hints=self._article_hints(product, ready),
                notify=False,
            )
        if (gone or added) and notify:
            self._changed("review")
        elif gone or added:
            self._save_later()
        return len(added)

    def _new_proposals(
        self: EssensplanerManager, waiting: list[dict[str, Any]]
    ) -> list[tuple[dict[str, Any], Ready, str]]:
        """The articles to propose next to the waiting ones: [(product, ready, reason)]."""
        room = MAX_PROPOSALS - len(waiting)
        if room <= 0:
            return []
        store = self.products
        candidates = [
            (product, ready, reason)
            for product, reason in self._household_articles()
            if (ready := ready_of(product)) is not None and ready.propose
        ]
        if not candidates:
            return []
        everything = (*self.recipes.values(), *self.review_recipes.values())
        titles = {fold(recipe["name"]) for recipe in everything}
        known = {
            store.resolve(line.get("product_id"))
            for recipe in everything
            for line in recipe.get("ingredients") or []
        }
        known |= {store.resolve(key) for key in self.review_rejected}
        known |= {product["id"] for product in waiting}  # also when its link was edited away
        lines = [store.products[pid] for pid in known if pid] + waiting
        added: list[tuple[dict[str, Any], Ready, str]] = []
        for product, ready, reason in candidates:
            title = fold(product_title(product))
            if (
                product["id"] in known
                or title in titles
                or any(same_line(product, other) for other in lines)
                or any(_is_receipt_name(product, other) for other in lines)
            ):
                continue
            titles.add(title)
            lines.append(product)
            added.append((product, ready, reason))
            if len(added) >= room:
                break
        return added

    def cancel_review(self: EssensplanerManager) -> None:
        """Forget a scheduled look (unload)."""
        if self._review_timer is not None:
            self._review_timer()
            self._review_timer = None

    def schedule_review(self: EssensplanerManager) -> None:
        """refresh_proposals() in REVIEW_DELAY s (several changes in a row: one look)."""
        self.cancel_review()

        @callback
        def _fire(now: datetime) -> None:
            self._review_timer = None
            if not self.unloaded:
                self.refresh_proposals()

        self._review_timer = async_call_later(self.hass, REVIEW_DELAY, _fire)

    # ------------------------------------------------------------------
    # Repair of older recipes
    # ------------------------------------------------------------------

    def repair_article_recipes(self: EssensplanerManager) -> int:
        """Correct the recipes made from an article before 1.11.0 – each one once
        ("fixed_v"): editing lost the link to the article, and the portions were always the
        household's. What the user changed stays. One that was looked at but has no article
        (again: edited with 1.10, imported from there) gets only its link back. Returns how
        many were corrected."""
        store = self.products
        if not store.products:
            return 0  # looked at when the product database is there
        looked = fixed = 0
        for recipe in self.recipes.values():
            if not is_article_recipe(recipe):
                continue
            if recipe.get("fixed_v"):
                if self.linked_ids(recipe):
                    continue
                texts = self._link_again(recipe, renamed=False)
            else:
                texts = self._repair(recipe)
                recipe["fixed_v"] = FIXED_VERSION
                looked += 1
            if texts:
                fixed += 1
                old = (recipe.get("fixed") or {}).get("texts") or []
                texts += [text for text in old if text not in texts]  # not seen yet
                recipe["fixed"] = {"at": self.today().isoformat(), "texts": texts}
                recipe["updated"] = dt_util.utcnow().isoformat()
        if looked or fixed:
            self._article_index = None
            self._save_later()
        if fixed:
            _LOGGER.info("Corrected %d recipes made from an article", fixed)
        return fixed

    def _link_again(
        self: EssensplanerManager, recipe: dict[str, Any], renamed: bool = True
    ) -> list[str]:
        """Give a recipe the article back it was made from: what was done, in German.
        renamed False: only while the ingredient still has its name (an edit that dropped the
        link in 1.11.0 was meant, see keep_links())."""
        line = recipe["ingredients"][0]
        product = self._lost_article(recipe)
        if product is None or not (renamed or names_article(line["name"], product)):
            return []
        line["product_id"] = product["id"]
        return [
            f"Wieder mit dem Artikel „{product_title(product)}“ von "
            f"{retailer_name(product['retailer'])} verbunden – das Rezept kostet jetzt immer, "
            "was der Artikel kostet."
        ]

    def _repair(self: EssensplanerManager, recipe: dict[str, Any]) -> list[str]:
        """Give one recipe its article, portions and kind back: what was done, in German.
        Without an article nothing changes: the user typed it, or nobody knows its pack."""
        line = recipe["ingredients"][0]
        texts: list[str] = []
        if self.products.get(line.get("product_id")) is None:
            texts = self._link_again(recipe)
        product = self.products.get(line.get("product_id"))
        ready = ready_of(product) if product is not None else None
        if product is None or ready is None:
            return texts
        if not self._as_made(recipe):
            return texts  # written or reworked by the user: the own portions and kind stay
        pack = known_pack(product)
        before = recipe.get("servings")
        if (
            pack is not None
            and before == self.default_servings
            and before != ready.servings
            and self._is_one_pack(line, pack)
        ):
            recipe["servings"] = ready.servings
            one = "Ein Stück" if pack == (1.0, "Stück") else f"Eine Packung ({pack_text(*pack)})"
            texts.append(
                f"{one} reicht für {_portions(ready.servings)} – vorher standen {before} im Rezept."
            )
        kind = recipe_kind(recipe)
        if (
            kind != ready.kind
            and recipe.get("kind_source") == SOURCE_RULE
            and are_auto_tags(recipe.get("tags") or [])
        ):
            recipe["kind"] = ready.kind
            recipe["tags"] = list(RECIPE_KIND_TAGS[ready.kind])
            texts.append(f"Jetzt „{KIND_LABELS[ready.kind]}“ statt „{KIND_LABELS[kind]}“.")
        return texts

    @staticmethod
    def _as_made(recipe: dict[str, Any]) -> bool:
        """Still as "Als Rezept speichern" made it: its one step and no note but its own? (An
        added tag says nothing about the portions.)"""
        if recipe.get("steps") != [RECIPE_STEP]:
            return False
        note = str(recipe.get("notes") or "").strip()
        return not note or ("\n" not in note and _noted_article(recipe) is not None)

    @staticmethod
    def _is_one_pack(line: dict[str, Any], pack: tuple[float, str] | None) -> bool:
        """Is the ingredient one pack of the article (the user did not put in two)?"""
        amount, unit = line.get("amount"), line.get("unit") or ""
        if amount is None:
            return False
        if pack is not None and pack[1] in (unit, unit or "Stück"):
            return abs(float(amount) - pack[0]) < 0.01
        return float(amount) == 1 and unit in _PACK_UNITS

    def _lost_article(self: EssensplanerManager, recipe: dict[str, Any]) -> dict[str, Any] | None:
        """The product a recipe was made from: the one with its picture, else the one called
        like it at the chain of its note – and only when the ingredient still means it."""
        line = recipe["ingredients"][0]
        noted = _noted_article(recipe)
        names = {fold(name) for name in (recipe["name"], line["name"], *(noted or ())[:1])}
        wanted = set(core_name(line["name"]).split())

        def fits(product: dict[str, Any]) -> bool:
            words = _words(product) | set(fold(str(product.get("brand") or "")).split())
            return bool(wanted) and (wanted <= words or _words(product) <= wanted)

        def called(product: dict[str, Any]) -> bool:
            return bool({fold(product_title(product)), fold(product["name"])} & names)

        store = self.products
        image = recipe.get("image")
        found = [p for p in store.products.values() if image and p.get("image") == image]
        if noted and any(p["retailer"] == noted[1] for p in found):
            found = [p for p in found if p["retailer"] == noted[1]]
        if len(found) > 1:
            found = [p for p in found if called(p)]  # a picture several products share
        if not found and noted:
            found = [p for p in store.by_retailer(noted[1]) if called(p)]
        found = [p for p in found if fits(p)]
        return min(found, key=lambda p: (not p.get("stable_id"), p["id"])) if found else None

    # ------------------------------------------------------------------
    # The panel
    # ------------------------------------------------------------------

    def review_export(self: EssensplanerManager) -> dict[str, Any]:
        """The review for the panel: {items: the waiting recipes, the last ones first, fixed:
        what was corrected in the book, products, imports: the settings}."""
        items = list(self.review_recipes.values())[::-1]
        names = {fold(recipe["name"]) for recipe in self.recipes.values()} if items else set()
        fixed = sorted(
            (recipe for recipe in self.recipes.values() if recipe.get("fixed")),
            key=lambda recipe: fold(recipe["name"]),
        )
        return {
            "items": [self._review_card(recipe, names) for recipe in items],
            "fixed": [self._review_card(recipe) for recipe in fixed],
            "products": self.review_products,
            "imports": self.review_imports,
        }

    def _review_card(
        self: EssensplanerManager, recipe: dict[str, Any], names: set[str] | None = None
    ) -> dict[str, Any]:
        """A recipe of the review (names: the folded names of the book, None: a corrected
        recipe of the book)."""
        cost = self.recipe_cost(recipe)
        lines = recipe.get("ingredients") or []
        product = self.products.get(lines[0].get("product_id")) if len(lines) == 1 else None
        card = {
            "id": recipe["id"],
            "name": recipe["name"],
            "image": recipe.get("image") or None,
            "kind": recipe_kind(recipe),
            "servings": recipe.get("servings"),
            "tags": recipe.get("tags") or [],
            "total_time": recipe.get("total_time"),
            "cost": {
                "total": cost["total"],
                "per_serving": cost["per_serving"],
                "rough": bool(cost.get("rough", cost["unknown"])),
                "unknown": cost["unknown"],
                "on_offer": bool(cost["on_offer"]),
            },
            "price": _article_price(cost),
            "product_id": product["id"] if product else None,
            "store": retailer_name(product["retailer"]) if product else None,
            "ingredient_lines": [format_ingredient(line) for line in lines],
            "source_url": recipe.get("source_url") or None,
        }
        if names is None:
            fixed = recipe["fixed"]
            return {**card, "texts": list(fixed["texts"]), "created": fixed["at"]}
        review = recipe["review"]
        hints = list(review["hints"])
        if fold(recipe["name"]) in names:
            hints.insert(0, "Ein Rezept mit diesem Namen gibt es schon – gib ihm einen anderen.")
        return {
            **card,
            "origin": review["origin"],
            "reason": review["reason"],
            "hints": [*hints, *self.profile_conflicts(recipe)],
            "created": review["created"],
        }


def _article_price(cost: dict[str, Any]) -> dict[str, Any] | None:
    """ "2,29 € bei REWE" – what the article a recipe is made of costs (of recipe_cost(); None
    when no article is linked, nobody knows its price or it is not the price of the recipe:
    another ingredient, half a pack)."""
    items = cost.get("items") or []
    product = (items[0].get("product") or {}) if len(items) == 1 else {}
    price = product.get("price")
    if price is None or abs(price - cost["total"]) >= 0.01:
        return None
    return {
        "text": f"{format_eur(price)} bei {product.get('store') or ''}".strip(),
        "state": product.get("state"),
        "seen": product.get("seen"),
    }


def is_edit(data: dict[str, Any]) -> bool:
    """Does a change of a recipe touch the recipe itself (not only ⭐ and the rating)?"""
    return bool(data.keys() - _MARKS)
