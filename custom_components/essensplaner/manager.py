"""Data management for the Essensplaner integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import copy
from datetime import date, datetime, time, timedelta
import difflib
import json
import logging
from pathlib import Path
import random
from typing import Any
import uuid

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import inventory, leftovers, packs, planner, proposals
from .articles import ArticlesMixin, parse_pack_text
from .const import (
    ALL_MEALS,
    CONF_AUTO_COOKED,
    CONF_DEFAULT_MEAL,
    CONF_DEFAULT_SERVINGS,
    CONF_DOUBLE_MEALS,
    CONF_ENABLED_MEALS,
    CONF_EXCLUDED,
    CONF_MEAL_TIME_PREFIX,
    CONF_OCCASIONS_IN_BUDGET,
    CONF_PANTRY,
    CONF_SYNC_TODO,
    DEFAULT_ENABLED_MEALS,
    DEFAULT_MEAL,
    DEFAULT_MEAL_TIMES,
    DEFAULT_OCCASIONS_IN_BUDGET,
    DEFAULT_PANTRY,
    DEFAULT_SERVINGS,
    DOMAIN,
    EVENT_UPDATED,
    MEAL_BREAKFAST,
    MEAL_DINNER,
    MEAL_LABELS,
    MEAL_LUNCH,
    MEAL_SNACK,
    PROFILE_KEYS,
    STORAGE_KEY,
    STORAGE_VERSION,
    STRATEGY_CHEAP,
)
from .dates import WEEKDAY_NAMES
from .economy import EconomyMixin, load_default_prices, load_spent
from .ingredients import (
    aggregate,
    category_rank,
    fold,
    format_amount,
    format_ingredient,
    guess_category,
    ingredient_key,
    is_pantry_item,
    item_line,
    normalize_ingredient,
    normalize_spoken_quantity,
    parse_ingredient,
    related_keys,
    scale_ingredient,
    strip_article,
    to_base,
)
from .kinds import (
    KIND_AUTO,
    KIND_BREAKFAST,
    KIND_MEAL,
    KIND_SNACK,
    KIND_SOURCES,
    KINDS,
    PART_KINDS,
    SLOT_KINDS,
    SOURCE_RULE,
    SOURCE_USER,
    kinds_view,
    recipe_kind,
    resolve_kind,
    set_kind,
)
from .packs import shelf as pack_shelf
from .pricing import (
    COUNT_UNITS,
    LOOSE_CATEGORY,
    loose_produce,
    offer_pack,
    pack_text,
    package_cost,
    package_need,
    to_pricing_base,
    unit_price,
)
from .products import product_counts
from .profile import (
    DIET_FLEXI,
    FLEXI_MEAT_PER_WEEK,
    Profile,
    has_meat,
    is_meat,
    is_ready_meal,
    profile_conflicts,
    profile_from_options,
    profile_score,
    recipe_minutes,
)
from .quantity import (
    MAX_COUNT,
    item_count,
    item_pack,
    natural_count,
    parse_count_text,
    quantity,
    text as quantity_text,
    user_count,
)
from .review import (
    FIXED_VERSION,
    ORIGIN_SERVICE,
    REASON_SERVICE,
    ReviewMixin,
    is_article_recipe,
    is_edit,
    keep_links,
)
from .stores import REMATCH_CHANGES, StoresMixin
from .trials import TrialsMixin, load as load_trials

_LOGGER = logging.getLogger(__name__)

SAVE_DELAY = 1

BREAKFAST_TAGS = {"fruehstueck", "breakfast", "brunch", "morgens"}
SNACK_TAGS = {
    "snack",
    "snacks",
    "dessert",
    "nachtisch",
    "kuchen",
    "gebaeck",
    "zwischenmahlzeit",
    "suessspeise",
}

# leftovers ("Reste", 1.5.1): eaten at most this many days after the cooking day
LEFTOVER_MAX_DAYS = 7
LEFTOVER_EMOJI = "🍲"
# extra components of a plan entry (a sauce, a side, a drink with its recipe)
MAX_EXTRAS = 8
# a bought pack leaves a remainder worth a hint ("↪ 200 g übrig – z. B. für …"): at least
# this share of the pack and this much (g / ml, pieces) of a perishable aisle
PACK_LEFTOVER_SHARE = 0.25
PACK_LEFTOVER_MIN = {"g": 100.0, "ml": 100.0, "Stück": 2.0}
PACK_LEFTOVER_CATEGORIES = frozenset(
    {
        "Fleisch & Fisch",
        "Milchprodukte & Eier",
        "Käse & Aufschnitt",
        "Obst & Gemüse",
        "Brot & Backwaren",
    }
)
PACK_LEFTOVER_RECIPES = 2
# keeps for weeks: no hint
PACK_LEFTOVER_SKIP = frozenset({"butter", "margarine", "schmalz", "ei", "eier"})
# what a plan entry remembers of being cooked (1.9.0): the job marked it, its ingredients
# left the stock, what they were (inventory.uncooked()), how it was counted, "not cooked",
# the portions it left over (leftovers.add_portions())
COOKED_MARKS = (
    "auto_cooked",
    "stock_used",
    "stock_taken",
    "counted",
    "not_cooked",
    "portions_put",
)
# what a meal took out of the stock can be put back this many days
TAKEN_DAYS = 14

# ready meals (the bundled "Fertiggericht" recipes, recipes made from a product) are
# suggested half as often as cooked dishes – unless they are favourites (1.5)
READY_MEAL_TAG = "fertiggericht"
READY_MEAL_FACTOR = 0.5
# 1.9.0: a recipe that was never cooked counts like one from 45 days ago (a dish of two
# months ago gets +4), and one star makes a dish rare instead of more frequent
NEVER_COOKED_WEIGHT = 3.0
STAR_FACTORS = {1: 0.25, 2: 0.6, 3: 1.0, 4: 1.35, 5: 1.7}
# 1.10.0: a dish with meat while the days around have too few (meat_factor())
MEAT_FACTOR = 8.0

# bundled recipes of version 1.0/1.1 (used to find the new ones on upgrade)
ORIGINAL_STARTER_NAMES = [
    "Spaghetti Bolognese",
    "Chili con Carne",
    "Gemüsecurry mit Kichererbsen",
    "Pfannkuchen",
    "Linsensuppe",
    "Ofengemüse mit Feta",
    "Hähnchen-Reis-Pfanne",
    "Kartoffelsuppe",
    "Lasagne",
    "Overnight Oats",
    "Shakshuka",
    "Hähnchen-Wraps",
    "Spaghetti Aglio e Olio",
    "Lachs mit Ofenkartoffeln und Brokkoli",
    "Bananenbrot",
]

# fields of a live offer kept with a shopping item that was added from it
_OFFER_COPY_FIELDS = (
    "id",
    "title",
    "product",
    "store",
    "store_id",
    "retailer",
    "price",
    "old_price",
    "unit_price",
    "base_unit",
    "pack_amount",
    "pack_unit",
    "valid_from",
    "valid_to",
    "source",
    # 1.5: shown with the item's product
    "image",
    "brand",
)
# how a product picked with "Produkt wechseln" is remembered (shopping_set_product)
REMEMBER_NONE = "none"
REMEMBER_PICK = "pick"
REMEMBER_FAVORITE = "favorite"
REMEMBER_MODES = (REMEMBER_NONE, REMEMBER_PICK, REMEMBER_FAVORITE)

# German messages for errors (used by intents / voice answers)
ERROR_MESSAGES_DE = {
    "recipe_not_found": "Ich habe kein Rezept „{name}“ gefunden.",
    "proposal_gone": "Der Vorschlag ist nicht mehr da. Lass dir einen neuen machen.",
    "proposal_invalid": "Das passt nicht zu diesem Vorschlag.",
    "date_too_far": "Der {date} ist zu weit weg. Planen geht höchstens ein Jahr im Voraus.",
    "recipe_exists": "Es gibt bereits ein Rezept „{name}“.",
    "name_required": "Bitte gib einen Namen an.",
    "invalid_date": "Ich habe das Datum „{date}“ nicht verstanden.",
    "invalid_meal": "Die Mahlzeit „{meal}“ kenne ich nicht.",
    "not_loaded": "Der Essensplaner ist nicht eingerichtet.",
    "no_recipe_found": "Auf der Seite {url} habe ich kein Rezept gefunden.",
    "download_failed": "Die Seite {url} konnte nicht geladen werden ({error}).",
    "invalid_url": "„{url}“ ist keine gültige Internetadresse.",
    "shopping_item_not_found": "Den Eintrag habe ich auf der Einkaufsliste nicht gefunden.",
    "meal_not_planned": "Am {date} ist zu dieser Mahlzeit nichts geplant.",
    "leftover_not_after": (
        "Reste kann ich nur für eine spätere Mahlzeit einplanen, höchstens {days} Tage nach "
        "dem Kochen."
    ),
    "invalid_kind": (
        "Die Art „{kind}“ kenne ich nicht – möglich sind Mahlzeit, Frühstück, Snack, "
        "Dessert, Getränk, Beilage und Bestandteil."
    ),
    "dish_not_planned": "„{name}“ ist in den nächsten Tagen nicht geplant.",
    "invalid_json": "Die Rezeptdaten konnten nicht gelesen werden.",
    "offers_disabled": (
        "Online-Angebote sind nicht aktiviert (Essensplaner-Panel → Profil (⚙️) → Angebotsquellen)."
    ),
    "invalid_zip": (
        "Bitte in den Einstellungen des Essensplaner-Panels eine gültige Postleitzahl für "
        "Angebote eintragen oder eine Filiale mit Postleitzahl hinzufügen."
    ),
    "invalid_strategy": "Die Planungsart „{strategy}“ kenne ich nicht.",
    "invalid_price": "Den Preis „{price}“ habe ich nicht verstanden.",
    "unknown_store": "Den Laden „{store}“ kenne ich nicht.",
    "store_required": "Bitte gib den Laden an, z. B. Aldi Süd, Lidl oder REWE.",
    "invalid_postcode": "Die Postleitzahl „{postcode}“ ist ungültig (5 Ziffern).",
    "branch_not_found": "Die Filiale „{branch}“ habe ich nicht gefunden.",
    "branch_ambiguous": (
        "Es gibt mehrere Filialen zu „{branch}“ – bitte genauer angeben, z. B. mit der Straße."
    ),
    "overpass_busy": (
        "OpenStreetMap ist gerade ausgelastet – bitte in ein paar Minuten erneut versuchen."
    ),
    "overpass_timeout": (
        "OpenStreetMap hat nicht rechtzeitig geantwortet – bitte später erneut versuchen "
        "oder den Radius verkleinern."
    ),
    "overpass_failed": "Die Filialsuche bei OpenStreetMap ist fehlgeschlagen ({error}).",
    "branch_search_wait": (
        "Bitte warte noch {seconds} Sekunden bis zur nächsten Filialsuche – so wird "
        "OpenStreetMap nicht überlastet."
    ),
    "zone_not_found": "Die Zone „{zone}“ habe ich nicht gefunden.",
    "no_search_area": (
        "Keine Zone mit Koordinaten gefunden – lege in Home Assistant die Zone „Zuhause“ "
        "fest oder wähle Zonen aus."
    ),
    "store_split_off": (
        "Die Einkaufsliste wird gerade nicht nach Läden aufgeteilt. Dafür brauchst du einen "
        "Hauptladen (im Essensplaner-Panel unter „Läden“), und die Aufteilung "
        "auf Läden muss in den Einstellungen eingeschaltet sein."
    ),
    "rewe_disabled": (
        "REWE-Onlinepreise sind nicht aktiviert (experimentell, Essensplaner-Panel → "
        "Profil (⚙️) → Angebotsquellen)."
    ),
    "rewe_no_market": (
        "Keine REWE-Filiale mit Markt-ID – füge eine REWE-Filiale hinzu und trage ihre "
        "Markt-ID ein (zu finden mit „REWE-Märkte suchen“)."
    ),
    "rewe_blocked": "Der REWE-Onlineshop lässt gerade keine automatischen Abfragen zu ({error}).",
    "rewe_failed": "Die Abfrage beim REWE-Onlineshop ist fehlgeschlagen ({error}).",
    "rewe_postcode_required": "Bitte gib eine Postleitzahl an (5 Ziffern).",
    "aldi_disabled": (
        "ALDI-SÜD-Onlinepreise sind nicht aktiviert (experimentell, Essensplaner-Panel → "
        "Profil (⚙️) → Angebotsquellen)."
    ),
    "aldi_no_store": (
        "Keine ALDI-SÜD-Filiale – füge im Panel eine ALDI-SÜD-Filiale hinzu (am besten aus "
        "der Kartensuche) oder wähle sie mit „ALDI-SÜD-Filiale suchen“."
    ),
    "aldi_blocked": "Die ALDI-SÜD-Website lässt gerade keine automatischen Abfragen zu ({error}).",
    "aldi_failed": "Die Abfrage bei ALDI SÜD ist fehlgeschlagen ({error}).",
    "aldi_location_required": (
        "Für die Suche nach ALDI-SÜD-Filialen brauche ich einen Ort: gib Breiten- und "
        "Längengrad an, eine Postleitzahl einer deiner Filialen oder lege die Zone "
        "„Zuhause“ fest."
    ),
    "aldi_postcode_unknown": (
        "Die Postleitzahl {postcode} kenne ich von keiner deiner Filialen – ALDI SÜD sucht "
        "nur nach Koordinaten. Füge die Filiale aus der Kartensuche hinzu oder gib Breiten- "
        "und Längengrad an."
    ),
    "invalid_aldi_store": "„{value}“ ist keine gültige ALDI-SÜD-Filialnummer (z. B. B402).",
    "edeka_disabled": (
        "EDEKA-Angebote sind nicht aktiviert (Essensplaner-Panel → Profil (⚙️) → Angebotsquellen)."
    ),
    "edeka_no_market": (
        "Keine EDEKA-Filiale mit Markt-ID – füge eine EDEKA-Filiale hinzu und wähle ihren "
        "Markt (zu finden mit „EDEKA-Märkte suchen“)."
    ),
    "edeka_blocked": "Die EDEKA-Website lässt gerade keine automatischen Abfragen zu ({error}).",
    "edeka_failed": "Die Abfrage bei EDEKA ist fehlgeschlagen ({error}).",
    "edeka_postcode_required": "Bitte gib eine Postleitzahl an (5 Ziffern).",
    "invalid_edeka_market": "„{value}“ ist keine gültige EDEKA-Markt-ID (nur Ziffern).",
    "marktguru_blocked": "marktguru.de lässt gerade keine automatischen Abfragen zu ({error}).",
    "marktguru_failed": "Die Abfrage bei marktguru ist fehlgeschlagen ({error}).",
    "receipt_not_found": "Den Kassenzettel „{id}“ habe ich nicht gefunden.",
    "receipt_upload_not_found": (
        "Das hochgeladene Foto „{upload_id}“ gibt es nicht mehr – bitte den Kassenzettel "
        "nochmal hochladen."
    ),
    "receipt_no_items": "Auf dem Kassenzettel habe ich keine Artikel mit Preis gefunden.",
    "receipt_ai_not_configured": (
        "Für Fotos von Kassenzetteln brauche ich eine KI-Aufgabe (AI Task): wähle sie unter "
        "Essensplaner-Panel → Profil (⚙️) → 🤖 KI oder → Kassenzettel-KI – oder füge den "
        "Text des Kassenzettels ein."
    ),
    "receipt_ai_unavailable": (
        "Die KI-Aufgabe {entity} ist gerade nicht verfügbar – bitte später erneut versuchen "
        "oder den Text des Kassenzettels einfügen."
    ),
    "receipt_ai_failed": "Die KI-Aufgabe konnte den Kassenzettel nicht lesen ({error}).",
    "receipt_ai_invalid": (
        "Die KI hat keinen lesbaren Kassenzettel zurückgegeben – bitte ein schärferes Foto "
        "versuchen oder den Text des Kassenzettels einfügen."
    ),
    "receipt_media_invalid": (
        "„{media}“ ist kein Kassenzettel-Bild aus dem Medienordner (JPG, PNG, WebP oder PDF)."
    ),
    "receipt_delete_forbidden": (
        "Diesen Kassenzettel hat {name} erfasst – löschen kann ihn nur, wer ihn erfasst hat, "
        "oder ein Administrator."
    ),
    # people and their taste (1.5.1, people.py)
    "person_forbidden": (
        "Den Geschmack einer anderen Person können nur Administratoren ändern – deinen "
        "eigenen findest du unter „Dein Geschmack“ (Profil oder ⚙️)."
    ),
    "person_not_found": "Diese Person habe ich nicht gefunden.",
    "person_name_required": "Bitte gib einen Namen für die Person ein.",
    "person_limit": "Mehr als {count} Personen ohne Anmeldung sind nicht möglich.",
    "admin_required": "{action} können nur Administratoren.",
    # product database (1.5, products.py)
    "product_not_found": "Den Artikel „{id}“ gibt es nicht in der Artikel-Datenbank.",
    "invalid_remember": (
        "„{remember}“ kenne ich nicht – möglich sind none (nicht merken), pick (als gewählt "
        "merken) und favorite (⭐ Lieblingsprodukt)."
    ),
    # occasions (1.5, occasions.py)
    "occasion_not_found": "Den Anlass „{occasion}“ habe ich nicht gefunden.",
    "occasion_item_not_found": "„{item}“ steht nicht auf dem Plan für „{occasion}“.",
    "invalid_course": (
        "Den Gang „{course}“ kenne ich nicht – möglich sind Vorspeise, Hauptgang, Beilagen, "
        "Dessert, Snacks, Getränke und Zubehör."
    ),
    "invalid_time": "Die Uhrzeit „{time}“ habe ich nicht verstanden (z. B. 19:30).",
    "invalid_template": (
        "Die Vorlage „{template}“ kenne ich nicht – z. B. Filmabend, Grillabend, "
        "Familienessen, Weihnachtsessen, Silvester, Geburtstag, Brunch, Raclette, Fondue, "
        "Party oder Osteressen."
    ),
    # AI via Home Assistant (1.5, ai.py)
    "ai_not_configured": (
        "Dafür brauche ich eine KI: wähle unter Essensplaner-Panel → Profil (⚙️) → 🤖 KI "
        "eine KI-Aufgabe oder einen Gesprächsagenten aus Home Assistant (z. B. Claude, "
        "OpenAI oder Ollama). Ohne KI funktionieren die Vorschläge nach Regeln."
    ),
    "ai_unavailable": (
        "Die KI {entity} ist gerade nicht erreichbar – bitte später erneut versuchen. Die "
        "Vorschläge nach Regeln funktionieren weiter."
    ),
    "ai_failed": "Die Anfrage an die KI {entity} ist fehlgeschlagen ({error}).",
    "ai_too_long": (
        "Die Antwort der KI {entity} wurde abgeschnitten – ihre Antwortlänge ist zu knapp "
        "eingestellt. In Home Assistant unter Einstellungen → Geräte & Dienste → bei der "
        "KI-Integration (z. B. Anthropic) die KI-Aufgabe konfigurieren, „Empfohlene "
        "Modelleinstellungen“ abwählen und die maximale Anzahl Tokens der Antwort auf etwa "
        "8000 erhöhen."
    ),
    "ai_invalid": (
        "Die KI {entity} hat keine verwertbare Antwort (JSON) geliefert – bitte erneut versuchen."
    ),
    "ai_recipe_unfit": "Das Rezept der KI passt nicht ({reason}) – bitte noch einmal versuchen.",
    # the stock (1.5.1, inventory.py)
    "inventory_item_not_found": "„{name}“ ist nicht im Vorrat.",
    "inventory_scan_no_ai": (
        "Für Fotos vom Vorrat brauche ich eine KI-Aufgabe (AI Task), die Bilder lesen kann – wähle sie unter Essensplaner-Panel → Profil (⚙️) → 🤖 KI (z. B. Claude). Bis dahin kannst du den Vorrat von Hand eintragen."
    ),
    "inventory_scan_no_image": ("Bitte ein Foto (JPG, PNG oder WebP) wählen."),
    "inventory_scan_empty": (
        "Auf dem Foto habe ich keine Vorräte erkannt – bitte näher heran, mit mehr Licht oder ein Regal nach dem anderen fotografieren."
    ),
    "inventory_name_required": "Was soll in den Vorrat? Bitte einen Namen angeben.",
    "inventory_amount_invalid": "Die Menge muss größer als 0 sein.",
    "inventory_location_invalid": "Unbekannter Lagerort „{location}“ – möglich sind Vorratsraum, Kühlschrank, Gefrierschrank und Sonstiges.",
    "inventory_date_invalid": "„{date}“ ist kein gültiges Datum (z. B. 2026-12-24 oder 24.12.).",
    "inventory_full": "Der Vorrat ist voll ({count} Einträge) – bitte erst etwas entfernen.",
    # cooked portions and "Gestern gekocht?" (1.9.0, leftovers.py)
    "portions_invalid": "Wie viele Portionen? Möglich sind bis zu {count}.",
    "portions_not_enough": "Von „{title}“ ist nicht mehr genug da – frei: {left}.",
    "portions_expired": "„{title}“ ist nur bis zum {date} gut.",
    "meal_slot_taken": "Am {date} ist als {meal} schon etwas geplant.",
    "move_to_past": "Verschieben geht nur auf heute oder einen späteren Tag.",
    "no_free_slot": "In den nächsten {days} Tagen ist kein Platz im Plan frei.",
    "inventory_rule_not_found": "Diesen Mindestbestand gibt es nicht (mehr).",
    "inventory_rules_full": "Es gibt schon {count} Mindestbestände – bitte erst einen löschen.",
    "ai_feature_off": (
        "Die KI ist für „{feature}“ ausgeschaltet (Essensplaner-Panel → Profil (⚙️) → 🤖 KI)."
    ),
    "ai_busy": (
        "Die KI arbeitet gerade an einer anderen Essensplaner-Anfrage – bitte gleich noch "
        "einmal versuchen."
    ),
}


def error_message(err: HomeAssistantError) -> str:
    """Return a German message for an error raised by the manager."""
    key = getattr(err, "translation_key", None)
    if key in ERROR_MESSAGES_DE:
        try:
            return ERROR_MESSAGES_DE[key].format(**(err.translation_placeholders or {}))
        except (KeyError, IndexError):
            pass
    return str(err)


def _error(key: str, **placeholders: Any) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={k: str(v) for k, v in placeholders.items()},
    )


def _not_bought(item: dict[str, Any]) -> dict[str, Any]:
    """A ticked-off item of the last list as if it was open (its food is missing again)."""
    gone = ("stocked", "stock_skip", "count", "count_base")
    return {**{k: v for k, v in item.items() if k not in gone}, "status": "needs_action"}


def _picked(item: dict[str, Any]) -> bool:
    """Did somebody pick the product of a shopping item ("Produkt wechseln")? Lists before
    1.11 tell it by the price that came with the product."""
    chosen = item.get("chosen") if isinstance(item.get("chosen"), dict) else {}
    pid = item.get("product_id")
    return bool(pid) and (bool(item.get("product_picked")) or chosen.get("product_id") == pid)


def _listed_before(item: dict[str, Any], start: date) -> bool:
    """Is a shopping item of a list that began before this day (1.9.0, "span")?"""
    return str((item.get("span") or [""])[0]) < start.isoformat()


def _split_lines(value: Any, separators: tuple[str, ...] = ("\n",)) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            if isinstance(item, dict):
                continue
            result.extend(_split_lines(item, separators))
        return result
    text = str(value)
    for sep in separators[1:]:
        text = text.replace(sep, separators[0])
    return [line.strip(" \t-•*") for line in text.split(separators[0]) if line.strip(" \t-•*")]


def _to_int(value: Any, minimum: int | None = None) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    if minimum is not None and number < minimum:
        return None
    return number


class EssensplanerManager(ReviewMixin, TrialsMixin, ArticlesMixin, StoresMixin, EconomyMixin):
    """Holds recipes, the meal plan, the shopping list, prices and offers."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry.entry_id}"
        )
        self.recipes: dict[str, dict[str, Any]] = {}
        # recipes on trial (1.9.0, trials.py), apart from the book; lookups by id: recipe()
        self.trial_recipes: dict[str, dict[str, Any]] = {}
        self.plan: dict[str, dict[str, dict[str, Any]]] = {}
        self.shopping: list[dict[str, Any]] = []
        self._listeners: list[Callable[[], None]] = []
        self.starter_names: list[str] = []
        self.prices_user: dict[str, dict[str, Any]] = {}
        self.prices_learned: dict[str, dict[str, Any]] = {}
        self.offers: list[dict[str, Any]] = []
        self.offers_meta: dict[str, Any] = {}
        self.default_prices: list[dict[str, Any]] = []
        self._price_book = None
        self._offer_index = None
        self._cost_cache: dict[tuple, dict[str, Any]] = {}
        self._offer_name_cache: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
        self._offer_day_cache: dict[Any, Any] = {}
        self._till_cache: dict[tuple[date, date, int], float] = {}
        self._till_unpriced: dict[tuple[date, date, int], int] = {}
        self._home_cache: tuple[Any, Any, frozenset[tuple[str, str]]] | None = None
        # 1.9.0: what was bought per calendar week (economy._note_spent()), stored in the
        # main file
        self.week_spent: dict[str, dict[str, dict[str, Any]]] = {}
        # 1.9.0: the previews of a week per user (only in memory, see proposals.py)
        self.proposals: dict[str, proposals.Proposal] = {}
        self._recipes_using_cache: dict[tuple[str, ...], list[str]] = {}
        # set when the config entry is unloaded: late results of long refreshes are dropped
        # instead of overwriting the data of the new manager (options change = reload)
        self.unloaded = False
        # people and their taste (1.5.1, people.py): {person id: taste}, stored in the
        # main file; the Home Assistant users and a counter for the profile cache
        self.people: dict[str, dict[str, Any]] = {}
        self.people_users: dict[str, dict[str, Any]] = {}
        self.people_rev = 0
        self._offers_task: asyncio.Task[dict[str, Any]] | None = None  # running offer refresh
        from .catalog import OfferCatalog  # the catalog imports the mixins

        # all current offers of the saved stores (own file, 1.4)
        self.catalog = OfferCatalog(hass, entry.entry_id)
        from .receipts import ReceiptStore

        # stored receipts (Kassenzettel) and their images (own file, 1.4)
        self.receipts = ReceiptStore(hass, entry.entry_id)
        from .products import ProductStore

        # every real product with a real price that was seen (own file, 1.5)
        self.products = ProductStore(hass, entry.entry_id)
        # occasions ("Anlässe", 1.5, occasions.py): {id: occasion}, stored in the main file
        self.occasions: dict[str, dict[str, Any]] = {}
        # AI sorting of articles and recipes (1.5.1, ai_sort.py): last runs per target,
        # stored in the main file
        self.ai_sort_state: dict[str, Any] = {}
        # the stock at home (1.5.1, inventory.py) and what the last shopping list left out
        # because it is in stock; both stored in the main file
        self.inventory: list[dict[str, Any]] = []
        self.shopping_stock: list[dict[str, Any]] = []
        # minimum stock rules (1.8.0, inventory.check_rules()), stored in the main file
        self.stock_rules: list[dict[str, Any]] = []
        self._stock_rules_busy = False
        # shopping_add(): the article was on the list already and got one more (1.5.1)
        self.last_add_merged = False
        self._init_store_data()
        self._init_article_data()
        self._init_review_data()  # recipes that wait for approval (1.11.0, review.py)

    # ------------------------------------------------------------------
    # Options
    # ------------------------------------------------------------------

    @property
    def options(self) -> dict[str, Any]:
        """Return the merged config entry data/options."""
        return {**self.entry.data, **self.entry.options}

    @property
    def default_servings(self) -> int:
        """Default number of servings."""
        return _to_int(self.options.get(CONF_DEFAULT_SERVINGS), 1) or DEFAULT_SERVINGS

    @property
    def default_meal(self) -> str:
        """Default meal slot."""
        meal = self.options.get(CONF_DEFAULT_MEAL, DEFAULT_MEAL)
        return meal if meal in ALL_MEALS else DEFAULT_MEAL

    @property
    def enabled_meals(self) -> list[str]:
        """Meal slots in use, sorted by time."""
        meals = self.options.get(CONF_ENABLED_MEALS) or DEFAULT_ENABLED_MEALS
        meals = [m for m in meals if m in ALL_MEALS] or list(DEFAULT_ENABLED_MEALS)
        return sorted(meals, key=self.meal_time)

    @property
    def pantry(self) -> list[str]:
        """Pantry staples that never land on the shopping list."""
        text = self.options.get(CONF_PANTRY, DEFAULT_PANTRY) or ""
        return [p.strip() for p in str(text).replace(";", ",").split(",") if p.strip()]

    @property
    def excluded(self) -> list[str]:
        """Tags or ingredients that should never be suggested."""
        text = self.options.get(CONF_EXCLUDED) or ""
        return [p.strip() for p in str(text).replace(";", ",").split(",") if p.strip()]

    @property
    def profile(self) -> Profile:
        """The profile options (1.5.1, profile.py): diet, allergies, cuisines, flavours,
        kitchen, cooking days, time limits and the excluded ingredients – merged with the
        taste of everybody who eats along (people.py)."""
        options = self.options
        key = (
            self.people_rev,
            *(
                tuple(v) if isinstance(v, list) else v
                for v in (options.get(k) for k in (*PROFILE_KEYS, CONF_EXCLUDED))
            ),
        )
        cached = getattr(self, "_profile_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        from .people import table_people

        profile = profile_from_options(options, self.excluded, table_people(self))
        self._profile_cache = (key, profile)
        return profile

    def time_limit(self, day: date, meal: str | None = None) -> int:
        """The time limit of a main meal (lunch, dinner or any) on a day in minutes (1.5.1,
        "Zeit unter der Woche" / "am Wochenende"; 0 = none). Breakfast and snacks: 0."""
        if meal not in (None, MEAL_LUNCH, MEAL_DINNER):
            return 0
        return self.profile.time_limit(day)

    def fits_time(self, recipe: dict[str, Any], day: date, meal: str | None = None) -> bool:
        """True if the recipe is ready within the day's time limit (no limit or an unknown
        time: True)."""
        limit = self.time_limit(day, meal)
        minutes = recipe_minutes(recipe) if limit else None
        return not limit or minutes is None or minutes <= limit

    def time_reason(self, recipe: dict[str, Any], day: date, meal: str | None = None) -> str | None:
        """ "⏱️ 45 min – länger als deine 30 min" for a recipe over the day's time limit."""
        if self.fits_time(recipe, day, meal):
            return None
        return f"⏱️ {recipe_minutes(recipe)} min – länger als deine {self.time_limit(day, meal)} min"

    def cooks_on(self, day: date, meal: str) -> bool:
        """False for a main meal on a day the household does not cook (1.5.1, "Tage, an
        denen du kochst"); breakfast and snacks: always True."""
        return meal not in (MEAL_LUNCH, MEAL_DINNER) or self.profile.cooks_on(day)

    def profile_conflicts(self, recipe: dict[str, Any], devices: bool = True) -> list[str]:
        """Why a recipe does not fit the profile (German badges, empty when it fits)."""
        return profile_conflicts(recipe, self.profile, devices=devices)

    def recipe_likes(self) -> dict[str, list[str]]:
        """What somebody at the table likes: {recipe id: German badges}."""
        from .profile import profile_likes

        profile = self.profile
        if not profile.people:
            return {}
        return {
            rid: likes
            for rid, recipe in self.recipes.items()
            if (likes := profile_likes(recipe, profile, personal_only=True))
        }

    @property
    def auto_mark_cooked(self) -> bool:
        """Count planned meals as cooked once the day is over."""
        return bool(self.options.get(CONF_AUTO_COOKED, True))

    @property
    def occasions_in_budget(self) -> bool:
        """Occasions count toward the weekly budget (their costs always show)."""
        return bool(self.options.get(CONF_OCCASIONS_IN_BUDGET, DEFAULT_OCCASIONS_IN_BUDGET))

    @property
    def sync_entity(self) -> str | None:
        """External todo list the shopping list is copied to."""
        return self.options.get(CONF_SYNC_TODO) or None

    def meal_time(self, meal: str) -> time:
        """Return the configured time of a meal slot."""
        value = self.options.get(f"{CONF_MEAL_TIME_PREFIX}{meal}") or DEFAULT_MEAL_TIMES.get(
            meal, "12:00"
        )
        parsed = dt_util.parse_time(str(value))
        return parsed or time(12, 0)

    def today(self) -> date:
        """Return today's local date."""
        return dt_util.now().date()

    # ------------------------------------------------------------------
    # Persistence & listeners
    # ------------------------------------------------------------------

    async def async_load(self, import_starter: bool = False) -> None:
        """Load data from storage."""
        data = await self._store.async_load()
        new_install = data is None
        if data is None:
            data = {"recipes": {}, "plan": {}, "shopping": [], "starter_names": []}
        self.recipes = data.get("recipes", {})
        self.trial_recipes = load_trials(data.get("trial_recipes"), self.recipes, self.today())
        self._load_review_data(data)
        from .people import async_setup_people, load_people

        self.people = load_people(data.get("people"))
        await async_setup_people(self)
        # names of bundled recipes that were offered before (1.0/1.1 shipped 15 recipes)
        self.starter_names = list(
            data.get("starter_names", [] if new_install else ORIGINAL_STARTER_NAMES)
        )
        if import_starter:
            added = await self._async_add_new_starter_recipes()
            if added:
                _LOGGER.info("Added %d new bundled recipes", added)
        if new_install or import_starter:
            data["recipes"] = self.recipes
            data["starter_names"] = self.starter_names
            await self._store.async_save({**data})
        self.plan = data.get("plan", {})
        self.shopping = data.get("shopping", [])
        self.prices_user = data.get("prices", {})
        self.prices_learned = data.get("prices_learned", {})
        self.offers = data.get("offers", [])
        self.offers_meta = data.get("offers_meta", {})
        from .occasions import load_occasions, prune_occasions

        self.occasions = load_occasions(data.get("occasions"))
        self.ai_sort_state = dict(data["ai_sort"]) if isinstance(data.get("ai_sort"), dict) else {}
        self.inventory = inventory.load(data.get("inventory"))
        self.stock_rules = inventory.load_rules(data.get("stock_rules"))
        stocked = data.get("shopping_stock")
        self.shopping_stock = [
            dict(i) for i in (stocked if isinstance(stocked, list) else []) if isinstance(i, dict)
        ]
        self.week_spent = load_spent(data.get("week_spent"))
        pruned_occasions = prune_occasions(self)
        self._load_store_data(data)
        await self.catalog.async_load()
        self.catalog.prune(self.today())
        # offers of sources switched off (e.g. marktguru after reading its terms) go
        from .catalog import drop_disabled_sources  # the catalog imports the mixins

        dropped = drop_disabled_sources(self)
        await self.receipts.async_load()
        # after the catalog and the receipts (seeding reads them, see products.async_seed)
        await self.products.async_load()
        # recipes made from an article before 1.11.0: their link and portions (before the
        # products nobody needs go)
        self.repair_article_recipes()
        self.default_prices = await self.hass.async_add_executor_job(load_default_prices)
        migrated = self._migrate_v2()
        expired = self.cleanup_offers()
        self.tag_offer_branches()
        # the store options (mode, thresholds) may have changed with this reload and offers
        # may have ended overnight: assign the open items again (no-op for 1.2 lists)
        before = [dict(i) for i in self.shopping]
        self._reassign_open_items()
        if migrated:
            await self.async_save_now()
        elif expired or dropped or pruned_occasions or self.shopping != before:
            self._save_later()
        if dropped:
            self.catalog.save_later()
        from .products import drop_disabled_products, prune_products

        # offers of sources switched off, ended offers and products nobody needs any more
        drop_disabled_products(self)
        prune_products(self)
        # what was ticked off before 1.9.0
        self._note_spent(updated=not isinstance(data.get("week_spent"), dict))
        # ready food in stock, bought or ⭐ that is no recipe yet (1.11.0)
        self.refresh_proposals(notify=False)

    async def async_save_now(self) -> None:
        """Write data to disk immediately."""
        await self._store.async_save(self._data_to_store())

    async def _async_add_new_starter_recipes(self) -> int:
        """Add bundled recipes that are new in this version (deleted ones stay deleted)."""
        pack = await self.hass.async_add_executor_job(_load_starter_recipes)
        seen = {fold(n) for n in self.starter_names}
        added = 0
        for recipe in pack:
            name = recipe.get("name", "")
            if fold(name) in seen:
                continue
            seen.add(fold(name))
            self.starter_names.append(name)
            if self.get_recipe_by_name(name):
                continue
            built = self._build_recipe(recipe)
            self.recipes[built["id"]] = built
            added += 1
        return added

    def _data_to_store(self) -> dict[str, Any]:
        return {
            "starter_names": self.starter_names,
            "people": self.people,
            "recipes": self.recipes,
            "trial_recipes": self.trial_recipes,
            "plan": self.plan,
            "shopping": self.shopping,
            "prices": self.prices_user,
            "prices_learned": self.prices_learned,
            "offers": self.offers,
            "offers_meta": self.offers_meta,
            "occasions": self.occasions,
            "ai_sort": self.ai_sort_state,
            "inventory": self.inventory,
            "stock_rules": self.stock_rules,
            "shopping_stock": self.shopping_stock,
            "week_spent": self.week_spent,
            **self._review_data(),
            **self._store_data(),
        }

    async def async_import_starter_recipes(self) -> dict[str, list[str]]:
        """Add all bundled recipes that are not in the collection yet."""
        recipes = await self.hass.async_add_executor_job(_load_starter_recipes)
        return self.import_recipes(recipes, overwrite=False)

    @callback
    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        """Listen for data updates."""
        self._listeners.append(update_callback)

        @callback
        def remove_listener() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return remove_listener

    @callback
    def _changed(self, change: str) -> None:
        if self.unloaded:
            return  # a refresh finished after a reload: never overwrite the new data
        self._till_cache = {}  # what a week costs at the till (1.9.0)
        self._till_unpriced = {}
        self._home_cache = None  # the meals the stock covers (1.11)
        if change in ("shopping", "inventory"):
            self._note_spent()
        if change.startswith("recipe"):
            self._recipes_using_cache = {}  # which recipes use an offer
            self._article_index = None  # which recipe an article has (review.py)
        if change in ("plan", "cooked", "recipe_updated", "recipe_deleted"):
            self._fix_leftovers()  # leftovers whose cooking meal changed (1.5.1)
        if change in ("plan", "inventory", "cooked"):
            leftovers.fix_links(self)  # meals from the stock whose portions are gone (1.9.0)
        if self.stock_rules and change in inventory.RULE_CHANGES:
            inventory.check_rules(self)  # below a minimum: onto the shopping list (1.8.0)
        self._store.async_delay_save(self._data_to_store, SAVE_DELAY)
        if change in REMATCH_CHANGES:
            self.schedule_catalog_rematch()  # new keys: their offers from the catalog
        for update_callback in list(self._listeners):
            update_callback()
        self.hass.bus.async_fire(EVENT_UPDATED, {"change": change})

    @callback
    def occasions_changed(self) -> None:
        """Occasions changed: save, update entities and the panel (offers are matched again
        for their dishes and drinks)."""
        self._changed("occasions")

    @callback
    def _save_later(self) -> None:
        """Save soon without notifying entities or the panel (e.g. caches)."""
        if self.unloaded:
            return
        self._store.async_delay_save(self._data_to_store, SAVE_DELAY)

    @callback
    def async_refresh_listeners(self) -> None:
        """Ask entities to refresh (e.g. at midnight)."""
        if self.unloaded:
            return
        for update_callback in list(self._listeners):
            update_callback()

    # ------------------------------------------------------------------
    # Recipes
    # ------------------------------------------------------------------

    def _build_recipe(
        self, data: dict[str, Any], existing: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        recipe = dict(existing or {})
        now = dt_util.utcnow().isoformat()
        if not existing:
            recipe.update(
                {
                    "id": uuid.uuid4().hex[:12],
                    "created": now,
                    "last_cooked": None,
                    "cooked_count": 0,
                    "favorite": False,
                    "rating": 0,
                    "tags": [],
                    "ingredients": [],
                    "steps": [],
                    "notes": "",
                    "source_url": "",
                    "image": "",
                    "prep_time": None,
                    "cook_time": None,
                    "total_time": None,
                    "servings": self.default_servings,
                }
            )
        if "name" in data:
            name = str(data["name"] or "").strip()
            if not name:
                raise _error("name_required")
            recipe["name"] = name
        if not recipe.get("name"):
            raise _error("name_required")
        if "servings" in data and data["servings"] not in (None, ""):
            recipe["servings"] = _to_int(data["servings"], 1) or recipe.get(
                "servings", self.default_servings
            )
        if "ingredients" in data and data["ingredients"] is not None:
            raw = data["ingredients"]
            items: list[Any]
            if isinstance(raw, str):
                items = _split_lines(raw, ("\n", ";"))
            elif isinstance(raw, list):
                items = [i for i in raw if i not in (None, "")]
            else:
                items = [raw]
            # lines typed again keep the article they are bought as (1.11.0)
            items = keep_links(items, recipe.get("ingredients") or [], self.products)
            recipe["ingredients"] = [normalize_ingredient(i) for i in items]
        if "steps" in data and data["steps"] is not None:
            recipe["steps"] = _split_lines(data["steps"])
        if "tags" in data and data["tags"] is not None:
            tags = data["tags"]
            if isinstance(tags, str):
                tags = tags.split(",")
            seen: set[str] = set()
            clean: list[str] = []
            for tag in tags:
                tag = str(tag).strip()
                if tag and fold(tag) not in seen:
                    seen.add(fold(tag))
                    clean.append(tag)
            recipe["tags"] = clean
        for key in ("prep_time", "cook_time", "total_time"):
            if key in data:
                recipe[key] = _to_int(data[key], 0)
        if recipe.get("total_time") is None and (
            recipe.get("prep_time") or recipe.get("cook_time")
        ):
            recipe["total_time"] = (recipe.get("prep_time") or 0) + (recipe.get("cook_time") or 0)
        for key in ("notes", "source_url", "image"):
            if key in data and data[key] is not None:
                recipe[key] = str(data[key]).strip()
        if "favorite" in data and data["favorite"] is not None:
            recipe["favorite"] = bool(data["favorite"])
        if "rating" in data and data["rating"] is not None:
            recipe["rating"] = max(0, min(5, _to_int(data["rating"]) or 0))
        self._apply_kind(recipe, data)
        recipe["updated"] = now
        return recipe

    @staticmethod
    def _apply_kind(recipe: dict[str, Any], data: dict[str, Any]) -> None:
        """The recipe's kind (1.5.1): the one given (the user's choice, "auto" / "" hands
        it back to the rules; an export's kind_source is kept), else the rules – which
        never overwrite what the user or the AI chose (kinds.set_kind())."""
        raw = data.get("kind")
        if raw is None:
            set_kind(recipe, None, SOURCE_RULE)
            return
        kind = resolve_kind(raw) if str(raw).strip() else KIND_AUTO
        if kind is None:
            raise _error("invalid_kind", kind=raw)
        source = data.get("kind_source")
        if source not in KIND_SOURCES:
            source = SOURCE_USER
        set_kind(recipe, None if source == SOURCE_RULE else kind, source)

    def _migrate_kinds(self) -> int:
        """v6 (1.5.1): every recipe without a (valid) kind gets one by the rules. Returns
        the count of changed recipes (0 on a second run)."""
        count = 0
        for recipe in self.recipes.values():
            if recipe.get("kind") in KINDS and recipe.get("kind_source") in KIND_SOURCES:
                continue
            set_kind(recipe, None, SOURCE_RULE)
            count += 1
        return count

    def add_recipe(
        self, data: dict[str, Any], allow_duplicate: bool = False, review: bool = False
    ) -> dict[str, Any]:
        """Add a recipe (review True, 1.11.0: it waits for approval, see review.py; one of
        this name that an action added before is replaced, an import is not)."""
        name = str(data.get("name") or "").strip()
        if not name:
            raise _error("name_required")
        if not allow_duplicate and (existing := self.get_recipe_by_name(name)):
            raise _error("recipe_exists", name=existing["name"])
        if review:
            if (waiting := self.waiting_like(data)) is not None:
                return self.update_waiting(waiting["id"], data, anew=True)
            return self.add_waiting(data, ORIGIN_SERVICE, reason=REASON_SERVICE)
        recipe = self._build_recipe(data)
        if is_article_recipe(recipe):
            recipe["fixed_v"] = FIXED_VERSION  # as the user made it: nothing to repair
            self.forget_rejected(recipe)
        self.recipes[recipe["id"]] = recipe
        self._changed("recipe_added")
        return recipe

    def upsert_imported_recipe(
        self, data: dict[str, Any], review: bool | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Add or update an imported recipe (matched by source URL). A new one waits for
        approval (1.11.0; it has "review" then) – review False: not, None: the setting. One
        of this link that waited is released then."""
        url = data.get("source_url")
        for recipe in self.recipes.values():
            if url and recipe.get("source_url") == url:
                updated = self._build_recipe(data, recipe)
                self.recipes[updated["id"]] = updated
                self._changed("recipe_updated")
                return updated, False
        name = data.get("name") or ""
        if self.get_recipe_by_name(name):
            data = {**data, "name": f"{name} (Import)"}
        if self.review_imports if review is None else review:
            return self.import_waiting(data)
        for rid, waiting in self.review_recipes.items():
            if url and waiting.get("source_url") == url:
                self.update_waiting(rid, data, notify=False)
                return self.release_recipe(rid), True
        recipe = self._build_recipe(data)
        self.recipes[recipe["id"]] = recipe
        self._changed("recipe_added")
        return recipe, True

    def update_recipe(self, recipe_id: str, data: dict[str, Any]) -> dict[str, Any]:
        """Update an existing recipe; one that waits for approval (1.11.0) keeps waiting."""
        if recipe_id in self.review_recipes:
            updated = self._build_recipe(data, self.review_recipes[recipe_id])
            if is_edit(data):  # the user looked at it: what to look at is done
                updated["review"] = {**updated["review"], "hints": [], "edited": True}
            self.review_recipes[recipe_id] = updated
            self._changed("review")
            return updated
        recipe = self.recipes.get(recipe_id)
        if recipe is None:
            raise _error("recipe_not_found", name=recipe_id)
        updated = self._build_recipe(data, recipe)
        if is_edit(data):
            updated.pop("fixed", None)  # the user looked at it (review.py)
        if is_article_recipe(updated):
            updated["fixed_v"] = FIXED_VERSION
        self.articles_dropped(recipe, updated)  # an article it lost is not proposed again
        self.recipes[recipe_id] = updated
        # keep plan titles in sync
        for meals in self.plan.values():
            for entry in meals.values():
                if entry.get("recipe_id") == recipe_id:
                    entry["title"] = updated["name"]
        self._changed("recipe_updated")
        return updated

    def delete_recipe(self, recipe_id: str) -> dict[str, Any]:
        """Delete a recipe. Planned meals keep their title. One that waits for approval
        (1.11.0) is rejected."""
        if recipe_id in self.review_recipes:
            return self.reject_recipe(recipe_id)
        recipe = self.recipes.pop(recipe_id, None)
        if recipe is None:
            raise _error("recipe_not_found", name=recipe_id)
        self.articles_dropped(recipe)  # its article is not proposed again
        for meals in self.plan.values():
            for entry in meals.values():
                if entry.get("recipe_id") == recipe_id:
                    entry["recipe_id"] = None
        self._changed("recipe_deleted")
        return recipe

    def get_recipe_by_name(self, name: str) -> dict[str, Any] | None:
        """Exact (case/umlaut-insensitive) name match."""
        key = fold(name)
        for recipe in self.recipes.values():
            if fold(recipe["name"]) == key:
                return recipe
        return None

    def _match_recipe_name(
        self, query: str | None, recipes: dict[str, dict[str, Any]]
    ) -> dict[str, Any] | None:
        """The best matching of these recipes for a (spoken) name – see find_recipe()."""
        if not query:
            return None
        if query in recipes:
            return recipes[query]
        key = fold(query)
        if not key:
            return None
        by_key = {fold(r["name"]): r for r in recipes.values()}
        if key in by_key:
            return by_key[key]
        contains = [r for k, r in by_key.items() if key in k]
        if contains:
            # ambiguous ("Bolognese"): favourites, often cooked, classics, then the shortest name
            return min(
                contains,
                key=lambda r: (
                    not r.get("favorite"),
                    -(r.get("cooked_count") or 0),
                    -(r.get("rating") or 0),
                    "klassiker" not in self.recipe_tags_folded(r),
                    len(r["name"]),
                ),
            )
        contained = [r for k, r in by_key.items() if k and k in key]
        if contained:
            return max(contained, key=lambda r: len(r["name"]))
        close = difflib.get_close_matches(key, list(by_key), n=1, cutoff=0.72)
        if close:
            return by_key[close[0]]
        # token overlap ("Bolognese" -> "Spaghetti Bolognese")
        words = {w for w in key.split() if len(w) > 3}
        best: tuple[float, dict[str, Any] | None] = (0.0, None)
        for name_key, recipe in by_key.items():
            name_words = set(name_key.split())
            if not words or not name_words:
                continue
            score = 0.0
            for word in words:
                for name_word in name_words:
                    ratio = difflib.SequenceMatcher(None, word, name_word).ratio()
                    if ratio > 0.8:
                        score += ratio
            if score > best[0]:
                best = (score, recipe)
        return best[1]

    def resolve_recipe(
        self,
        recipe_id: str | None = None,
        name: str | None = None,
        trials: bool = True,
        waiting: bool = False,
    ) -> dict[str, Any]:
        """Return a recipe by id or name or raise (trials False: only of the book; waiting
        True, 1.11.0: also one that waits for approval, only by its id)."""
        if waiting and (found := self.review_recipes.get(recipe_id or name or "")):
            return found
        known = self.recipe(recipe_id) if trials else self.recipes.get(recipe_id or "")
        if known is not None:
            return known
        if recipe := self.find_recipe(name or recipe_id, trials):
            return recipe
        raise _error("recipe_not_found", name=name or recipe_id or "")

    @staticmethod
    def recipe_tags_folded(recipe: dict[str, Any]) -> set[str]:
        """Folded tags of a recipe."""
        return {fold(t) for t in recipe.get("tags", [])}

    def search_recipes(
        self,
        query: str | None = None,
        tag: str | None = None,
        max_time: int | None = None,
        favorites_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Search recipes by text (name, tags, ingredients), tag and time."""
        result = []
        qkey = fold(query) if query else ""
        tkey = fold(tag) if tag else ""
        for recipe in self.recipes.values():
            if favorites_only and not recipe.get("favorite"):
                continue
            if tkey and not any(tkey == t or tkey in t for t in self.recipe_tags_folded(recipe)):
                continue
            if max_time and (recipe.get("total_time") or 0) > max_time:
                continue
            if qkey:
                haystack = " ".join(
                    [
                        fold(recipe["name"]),
                        " ".join(self.recipe_tags_folded(recipe)),
                        " ".join(fold(i.get("name", "")) for i in recipe.get("ingredients", [])),
                    ]
                )
                if not all(word in haystack for word in qkey.split()):
                    continue
            result.append(recipe)
        result.sort(key=lambda r: (not r.get("favorite"), fold(r["name"])))
        return result

    def recipe_summary(self, recipe: dict[str, Any]) -> dict[str, Any]:
        """Short representation of a recipe."""
        return {
            "id": recipe["id"],
            "name": recipe["name"],
            "servings": recipe.get("servings"),
            "total_time": recipe.get("total_time"),
            "tags": recipe.get("tags", []),
            "favorite": recipe.get("favorite", False),
            "rating": recipe.get("rating", 0),
            "last_cooked": recipe.get("last_cooked"),
            "cooked_count": recipe.get("cooked_count", 0),
            "image": recipe.get("image") or None,
            # 1.5.1: meal, breakfast, snack, dessert, drink, side or component
            "kind": recipe_kind(recipe),
            "kind_source": recipe.get("kind_source") or SOURCE_RULE,
        }

    def recipe_view(self, recipe: dict[str, Any], servings: int | None = None) -> dict[str, Any]:
        """Full recipe, scaled to the given servings."""
        base = recipe.get("servings") or self.default_servings
        target = servings or base
        factor = target / base if base else 1
        ingredients = [scale_ingredient(i, factor) for i in recipe.get("ingredients", [])]
        return {
            **recipe,
            "servings": target,
            "original_servings": base,
            "ingredients": ingredients,
            "ingredient_lines": [format_ingredient(i) for i in ingredients],
            "cost": self.recipe_cost(recipe, target),
        }

    def mark_cooked(
        self, recipe: dict[str, Any] | None, day: date | None = None, meal: str | None = None
    ) -> dict[str, Any] | None:
        """Mark a recipe (and the planned meal) as cooked. Another dish than the planned one
        of a meal (1.9.0) counts as cooked without a plan."""
        day = day or self.today()
        meals = self.plan.get(day.isoformat(), {})
        slot: str | None = None
        if meal and meal in meals:
            if recipe is None or self.is_planned_dish(meals[meal], recipe):
                slot = meal
        elif recipe is None and meals:
            slot = next(iter(meals))
        elif recipe is not None:
            slot = next((m for m, e in meals.items() if e.get("recipe_id") == recipe["id"]), None)
        entry = meals.get(slot) if slot else None
        already = False
        count_day = day
        if entry is not None:
            already = bool(entry.get("cooked"))
            entry["cooked"] = True
            entry.pop("auto_cooked", None)
            entry.pop("not_cooked", None)
            if recipe is None and entry.get("recipe_id"):
                recipe = self.recipe(entry["recipe_id"])
            assert slot is not None
            if leftovers.from_stock(entry) is not None:
                already = True  # eaten from the stock (1.9.0): cooked and counted before
                self._stock_cooked(day, slot, entry)
            elif (source := self.leftover_source(day, slot, entry)) is not None:
                # leftovers (1.5.1): the cooking day counts (once), the leftovers never
                src_day, src_meal, src_entry = source
                already = bool(src_entry.get("cooked"))
                src_entry["cooked"] = True
                src_entry.pop("auto_cooked", None)
                src_entry.pop("not_cooked", None)
                count_day = src_day
                entry = src_entry
                self._stock_cooked(src_day, src_meal, src_entry)
            else:
                self._stock_cooked(day, slot, entry)
        elif recipe is not None:
            # cooked without being planned: its own servings leave the stock (1.5.1)
            inventory.cooked(self, self._scaled_ingredients(recipe, None))
        if recipe is not None and not already:
            self._count_cooked(recipe, count_day, entry)
        self._changed("cooked")
        return recipe

    @staticmethod
    def is_planned_dish(entry: dict[str, Any], recipe: dict[str, Any]) -> bool:
        """Is a recipe the dish of a plan entry (or one of its extras)?"""
        if entry.get("recipe_id"):
            ids = [entry["recipe_id"], *(x.get("recipe_id") for x in entry.get("extras") or [])]
            return recipe["id"] in ids
        return fold(str(entry.get("title") or "")) == fold(recipe["name"])

    def unmark_cooked(self, day: date, meal: str) -> dict[str, Any]:
        """ "Nicht gekocht" (1.9.0): a planned meal counts as not cooked again – what it took
        out of the stock goes back, its cooking is not counted. A past meal stays that way
        (the nightly job leaves it alone). Returns {entry (view), stock: "restored" |
        "unknown" (cooked before 1.9.0: nothing was noted) | None}."""
        entry = self.plan.get(day.isoformat(), {}).get(meal)
        if entry is None:
            raise _error("meal_not_planned", date=day.isoformat())
        stock = self._reset_cooked(entry)
        if day <= self.today():
            entry["not_cooked"] = True
        self._changed("cooked")
        return {"entry": self.entry_view(day, meal, entry), "stock": stock}

    def _reset_cooked(self, entry: dict[str, Any]) -> str | None:
        """Take "cooked" back: the stock, the count and the marks of an entry."""
        stock: str | None = None
        leftovers.take_back(self, entry)  # the portions it left over (1.9.0)
        if entry.get("stock_used"):
            if isinstance(entry.get("stock_taken"), list):
                stock = "restored" if inventory.uncooked(self, entry["stock_taken"]) else None
            else:
                stock = "unknown"
        counted = entry.get("counted")
        recipe = None
        if isinstance(counted, dict):
            recipe = self.recipe(counted.get("recipe_id") or entry.get("recipe_id"))
        if recipe is not None and isinstance(counted, dict):
            recipe["cooked_count"] = max(0, int(recipe.get("cooked_count") or 0) - 1)
            if recipe.get("last_cooked") == counted.get("day"):
                recipe["last_cooked"] = counted.get("before")
        entry["cooked"] = False
        for field in COOKED_MARKS:
            entry.pop(field, None)
        return stock

    def _stock_cooked(self, day: date, meal: str, entry: dict[str, Any]) -> None:
        """A cooked plan entry takes its ingredients out of the stock – once (1.5.1,
        option "Gekochte Gerichte vom Vorrat abziehen"). 1.9.0: a meal from the stock
        always takes its portions."""
        portions = leftovers.from_stock(entry) is not None
        if entry.get("stock_used") or not (portions or inventory.stock_from_cooking(self)):
            return
        entry["stock_used"] = True
        # 1.9.0: what it took, so that "Nicht gekocht" can put it back
        records: list[dict[str, Any]] = []
        if portions:
            leftovers.eat(self, entry, records)
        if self.inventory:
            found, _without, _counted = self.entry_ingredients(day, meal, entry)
            whole = packs.whole_keys(self, day, meal)
            inventory.cooked(self, found, day, whole, records)
        entry["stock_taken"] = records

    @staticmethod
    def _count_cooked(
        recipe: dict[str, Any], day: date, entry: dict[str, Any] | None = None
    ) -> None:
        last = recipe.get("last_cooked")
        if not last or last < day.isoformat():
            recipe["last_cooked"] = day.isoformat()
        recipe["cooked_count"] = int(recipe.get("cooked_count") or 0) + 1
        if entry is not None:
            entry["counted"] = {
                "day": day.isoformat(),
                "before": last or None,
                "recipe_id": recipe["id"],
            }

    @callback
    def async_auto_mark_cooked(self) -> int:
        """Count past planned meals (last 7 days) as cooked. 1.9.0: not the ones somebody
        said were not cooked; what a cooked meal took is only remembered for a while."""
        self._forget_taken()
        if not self.auto_mark_cooked:
            return 0
        today = self.today()
        start = (today - timedelta(days=7)).isoformat()
        count = 0
        marked = False
        for key in sorted(self.plan):
            if not start <= key < today.isoformat():
                continue
            for slot, entry in self.plan[key].items():
                recipe = self.recipe(entry.get("recipe_id"))
                portions = leftovers.from_stock(entry) is not None
                if (
                    (recipe is None and not portions)
                    or entry.get("cooked")
                    or entry.get("not_cooked")
                ):
                    continue
                entry["cooked"] = True
                entry["auto_cooked"] = True
                marked = True
                if portions or recipe is None:
                    # eaten from the stock (1.9.0): its portions go, nothing was cooked
                    self._stock_cooked(date.fromisoformat(key), slot, entry)
                    continue
                if self.leftover_source(date.fromisoformat(key), slot, entry) is not None:
                    continue  # leftovers: their cooking day counted (1.5.1)
                self._stock_cooked(date.fromisoformat(key), slot, entry)
                self._count_cooked(recipe, date.fromisoformat(key), entry)
                count += 1
        if marked:
            self._changed("cooked")
        return count

    def _forget_taken(self) -> None:
        """Drop what old meals took out of the stock (TAKEN_DAYS)."""
        limit = (self.today() - timedelta(days=TAKEN_DAYS)).isoformat()
        for key, meals in self.plan.items():
            if key < limit:
                for entry in meals.values():
                    entry.pop("stock_taken", None)
                    entry.pop("portions_put", None)

    # ------------------------------------------------------------------
    # Meal plan
    # ------------------------------------------------------------------

    def plan_meal(
        self,
        day: date,
        meal: str,
        recipe: dict[str, Any] | None = None,
        title: str | None = None,
        servings: int | None = None,
        note: str | None = None,
        drinks: Any = None,
        extras: Any = None,
        as_extra: bool | None = None,
    ) -> dict[str, Any]:
        """Put a recipe (or free text) into the meal plan.

        drinks (1.5, optional): what is drunk with it ("🍷 Passt dazu") – texts or dicts
        {title, alcohol?, recipe_id?, product_id?}; None keeps the drinks of the meal that
        was planned in this slot with the same dish, [] removes them.
        extras (1.5.1, optional): what comes with the meal ("Dazu": a sauce, a side, a
        drink made from a recipe) – recipe names / ids or dicts {recipe_id | recipe |
        title, servings?}; they join the shopping list and the costs. None keeps the extras
        of the same dish, [] removes them.
        A recipe that is only ever part of a meal (a drink, side, component or dessert)
        planned into a slot that holds another dish is added to that dish as an extra
        (as_extra None; True: also any other recipe, False: never) – the view then has
        "added_as_extra". The same dish keeps "cooked" and its leftovers link.
        """
        if meal not in ALL_MEALS:
            raise _error("invalid_meal", meal=meal)
        if recipe is None and not (title or "").strip():
            raise _error("name_required")
        previous = self.plan.get(day.isoformat(), {}).get(meal) or {}
        if (
            recipe is not None
            and previous
            and as_extra is not False
            and previous.get("recipe_id") != recipe["id"]
            and (as_extra or recipe_kind(recipe) in PART_KINDS)
        ):
            return self.add_plan_extra(day, meal, recipe=recipe, servings=servings)
        entry = {
            "recipe_id": recipe["id"] if recipe else None,
            "title": recipe["name"] if recipe else str(title).strip(),
            "servings": servings or self.default_servings,
            "note": (note or "").strip(),
            "cooked": False,
            "added": dt_util.utcnow().isoformat(),
        }
        same_dish = bool(previous) and (
            previous.get("recipe_id") == entry["recipe_id"]
            and previous.get("title") == entry["title"]
        )
        if same_dish:
            # the same dish changed (servings, note, drinks – e.g. "Getränk hinzufügen" in
            # the panel, 1.5): it stays cooked and keeps when it was planned
            entry["cooked"] = bool(previous.get("cooked"))
            for field in COOKED_MARKS:
                if field in previous:
                    entry[field] = previous[field]  # its ingredients left the stock already
            entry["added"] = previous.get("added") or entry["added"]
            if isinstance(previous.get("leftover_of"), dict):
                entry["leftover_of"] = dict(previous["leftover_of"])  # still the leftovers
            if link := leftovers.from_stock(previous):
                entry["from_stock"] = link  # still the portions of the stock (1.9.0)
                if entry["servings"] != previous.get("servings"):
                    leftovers.check_servings(self, day, meal, entry)
        if drinks is not None:
            if cleaned := self._plan_drinks(drinks):
                entry["drinks"] = cleaned
        elif previous.get("drinks") and previous.get("title") == entry["title"]:
            entry["drinks"] = previous["drinks"]
        if extras is not None:
            if parts := self._plan_extras(extras, exclude=entry["recipe_id"]):
                entry["extras"] = parts
        elif previous.get("extras") and previous.get("title") == entry["title"]:
            entry["extras"] = previous["extras"]
        self.plan.setdefault(day.isoformat(), {})[meal] = entry
        self._cleanup_plan()
        self._changed("plan")
        return self.entry_view(day, meal, entry)

    def add_plan_extra(
        self,
        day: date,
        meal: str,
        recipe: dict[str, Any] | None = None,
        title: str | None = None,
        servings: int | None = None,
    ) -> dict[str, Any]:
        """Add a component to the planned meal of a slot ("Kräuterbutter" to the steak,
        1.5.1). Returns the entry's view with "added_as_extra" (the extra's title)."""
        entry = self.plan.get(day.isoformat(), {}).get(meal)
        if entry is None:
            raise _error("meal_not_planned", date=day.isoformat())
        new: dict[str, Any] = {"recipe_id": recipe["id"]} if recipe else {"title": title}
        if servings:
            new["servings"] = servings
        added = self._plan_extras([new])
        if not added:
            raise _error("name_required")
        entry["extras"] = self._plan_extras(
            [*(entry.get("extras") or []), *added], exclude=entry.get("recipe_id")
        )
        self._changed("plan")
        view = self.entry_view(day, meal, entry)
        view["added_as_extra"] = added[0]["title"]
        return view

    def _plan_extras(self, value: Any, exclude: str | None = None) -> list[dict[str, Any]]:
        """Extras of a plan entry: [{title, recipe_id?, servings?}] (≤ MAX_EXTRAS, no
        duplicates, not the dish itself). A text is a recipe name (else a free extra)."""
        items = value if isinstance(value, list) else [value]
        extras: list[dict[str, Any]] = []
        for raw in items:
            if isinstance(raw, str):
                raw = {"recipe": raw}
            if not isinstance(raw, dict):
                continue
            recipe = None
            if isinstance(raw.get("recipe_id"), str):
                recipe = self.recipe(raw["recipe_id"].strip())
            name = raw.get("recipe")
            if recipe is None and isinstance(name, str) and name.strip():
                recipe = self.recipe(name.strip()) or self.find_recipe(strip_article(name))
            title = (
                recipe["name"] if recipe else " ".join(str(raw.get("title") or name or "").split())
            )
            title = title[:80]
            if not title or (recipe is not None and recipe["id"] == exclude):
                continue
            if any(
                (recipe is not None and x.get("recipe_id") == recipe["id"])
                or fold(x["title"]) == fold(title)
                for x in extras
            ):
                continue
            extra: dict[str, Any] = {"title": title}
            if recipe is not None:
                extra["recipe_id"] = recipe["id"]
            if number := _to_int(raw.get("servings"), 1):
                extra["servings"] = min(number, 500)
            extras.append(extra)
            if len(extras) >= MAX_EXTRAS:
                break
        return extras

    def plan_leftover(
        self,
        day: date,
        meal: str,
        from_day: date,
        from_meal: str,
        servings: int | None = None,
    ) -> dict[str, Any]:
        """Eat the leftovers of a planned meal later ("Dienstag für Mittwoch mitkochen",
        1.5.1): the entry gets "leftover_of" {date, meal}; the cooking day is bought and
        priced for both (its servings plus the leftovers'), the leftovers cost nothing and
        add nothing to the shopping list. Leftovers of leftovers come from the cooking day.
        An entry in the target slot is replaced (the view has "replaced")."""
        for slot in (meal, from_meal):
            if slot not in ALL_MEALS:
                raise _error("invalid_meal", meal=slot)
        source = self.plan.get(from_day.isoformat(), {}).get(from_meal)
        if source is None:
            raise _error("meal_not_planned", date=from_day.isoformat())
        if (item_id := leftovers.from_stock(source)) is not None:
            # 1.9.0: more of the same portions, straight from the stock
            return self.plan_from_stock(day, meal, item_id, servings)
        if found := self.leftover_source(from_day, from_meal, source):
            from_day, from_meal, source = found
        if (from_day, from_meal) == (day, meal) or not self._leftover_order_ok(
            from_day, from_meal, day, meal
        ):
            raise _error("leftover_not_after", days=LEFTOVER_MAX_DAYS)
        link = {"date": from_day.isoformat(), "meal": from_meal}
        previous = self.plan.get(day.isoformat(), {}).get(meal) or {}
        entry: dict[str, Any] = {
            "recipe_id": source.get("recipe_id"),
            "title": source.get("title") or "",
            "servings": servings or source.get("servings") or self.default_servings,
            "note": "",
            "cooked": False,
            "added": dt_util.utcnow().isoformat(),
            "leftover_of": link,
        }
        same = previous.get("leftover_of") == link
        if same:
            # the same leftovers, other servings: what was added to them stays
            entry["cooked"] = bool(previous.get("cooked"))
            entry["note"] = previous.get("note") or ""
            for key in ("drinks", "extras", "added"):
                if previous.get(key):
                    entry[key] = previous[key]
        self.plan.setdefault(day.isoformat(), {})[meal] = entry
        self._changed("plan")
        view = self.entry_view(day, meal, entry)
        if previous and not same:
            view["replaced"] = previous.get("title")
        return view

    def plan_from_stock(
        self, day: date, meal: str, item_id: str, servings: int | None = None
    ) -> dict[str, Any]:
        """Eat cooked portions of the stock at a meal (1.9.0, leftovers.plan_from_stock()):
        nothing to buy or cook, no cost."""
        return leftovers.plan_from_stock(self, day, meal, item_id, servings)

    def _meal_rank(self, meal: str) -> tuple[time, int]:
        return self.meal_time(meal), ALL_MEALS.index(meal) if meal in ALL_MEALS else 9

    def _leftover_order_ok(self, from_day: date, from_meal: str, day: date, meal: str) -> bool:
        """Leftovers are eaten after the cooking meal, at most LEFTOVER_MAX_DAYS later."""
        if (day, self._meal_rank(meal)) <= (from_day, self._meal_rank(from_meal)):
            return False
        return (day - from_day).days <= LEFTOVER_MAX_DAYS

    def leftover_source(
        self, day: date, meal: str, entry: dict[str, Any]
    ) -> tuple[date, str, dict[str, Any]] | None:
        """(day, meal, entry) of the meal an entry is the leftovers of – None for a normal
        entry or a link that no longer holds (the dish there changed or was not cooked, it
        was moved after the leftovers, it is leftovers itself)."""
        link = entry.get("leftover_of")
        if not isinstance(link, dict):
            return None
        try:
            src_day = date.fromisoformat(str(link.get("date")))
        except ValueError:
            return None
        src_meal = link.get("meal")
        if src_meal not in ALL_MEALS:
            return None
        source = self.plan.get(src_day.isoformat(), {}).get(src_meal)
        if source is None or source is entry or isinstance(source.get("leftover_of"), dict):
            return None
        if leftovers.from_stock(source) is not None or source.get("not_cooked"):
            return None  # nothing is cooked there (1.9.0)
        if source.get("recipe_id") != entry.get("recipe_id") or (source.get("title") or "") != (
            entry.get("title") or ""
        ):
            return None
        if not self._leftover_order_ok(src_day, src_meal, day, meal):
            return None
        return src_day, src_meal, source

    def leftovers_of(self, day: date, meal: str) -> list[tuple[date, str, dict[str, Any]]]:
        """The entries that are the leftovers of a planned meal: [(day, meal, entry)]."""
        found: list[tuple[date, str, dict[str, Any]]] = []
        for offset in range(LEFTOVER_MAX_DAYS + 1):
            other = day + timedelta(days=offset)
            for slot, entry in self.plan.get(other.isoformat(), {}).items():
                link = entry.get("leftover_of")
                if (
                    isinstance(link, dict)
                    and link.get("date") == day.isoformat()
                    and link.get("meal") == meal
                    and self.leftover_source(other, slot, entry) is not None
                ):
                    found.append((other, slot, entry))
        return found

    def cook_servings(
        self, day: date, meal: str, entry: dict[str, Any], base: int | None = None
    ) -> int:
        """Servings cooked for a plan entry: its own plus those of its leftovers (base: the
        servings of an entry without any, default the default servings)."""
        own = entry.get("servings") or base or self.default_servings
        extra = sum(int(e.get("servings") or own) for _d, _m, e in self.leftovers_of(day, meal))
        return int(own) + extra

    def _links_to(self, day: date, meal: str) -> list[dict[str, Any]]:
        """Entries whose leftovers link names this slot (valid or not)."""
        return [
            entry
            for meals in self.plan.values()
            for entry in meals.values()
            if isinstance(link := entry.get("leftover_of"), dict)
            and link.get("date") == day.isoformat()
            and link.get("meal") == meal
        ]

    def _fix_leftovers(self) -> list[tuple[date, str, dict[str, Any], dict[str, Any]]]:
        """Leftovers whose cooking meal is gone, changed or after them become normal
        entries (cooked on their own day). Returns [(day, meal, entry, old link)]."""
        unlinked: list[tuple[date, str, dict[str, Any], dict[str, Any]]] = []
        for key, meals in self.plan.items():
            for slot, entry in meals.items():
                if "leftover_of" not in entry:
                    continue
                try:
                    day = date.fromisoformat(key)
                except ValueError:
                    continue
                if self.leftover_source(day, slot, entry) is None:
                    link = entry.pop("leftover_of")
                    unlinked.append((day, slot, entry, link if isinstance(link, dict) else {}))
        return unlinked

    @staticmethod
    def _plan_drinks(value: Any) -> list[dict[str, Any]]:
        """Drinks of a plan entry: [{title, alcohol, recipe_id?, product_id?}] (≤ 6)."""
        from .drinks import is_alcoholic

        items = value if isinstance(value, list) else [value]
        drinks: list[dict[str, Any]] = []
        for raw in items:
            if isinstance(raw, str):
                raw = {"title": raw}
            if not isinstance(raw, dict):
                continue
            title = " ".join(str(raw.get("title") or "").split())[:80]
            if not title or any(fold(d["title"]) == fold(title) for d in drinks):
                continue
            said = raw.get("alcohol")
            drink: dict[str, Any] = {
                "title": title,
                "alcohol": said if isinstance(said, bool) else is_alcoholic(title),
            }
            for key in ("recipe_id", "product_id"):
                if isinstance(raw.get(key), str) and raw[key].strip():
                    drink[key] = raw[key].strip()[:80]
            drinks.append(drink)
            if len(drinks) >= 6:
                break
        return drinks

    def remove_meal(self, day: date, meal: str | None = None) -> list[dict[str, Any]]:
        """Remove one meal or a whole day from the plan."""
        key = day.isoformat()
        meals = self.plan.get(key, {})
        removed: list[dict[str, Any]] = []
        for slot in list(meals):
            if meal is None or slot == meal:
                removed.append(self.entry_view(day, slot, meals.pop(slot)))
        if not meals:
            self.plan.pop(key, None)
        if removed:
            # leftovers of a removed meal are cooked on their own day now (1.5.1)
            unlinked = self._fix_leftovers()
            for view in removed:
                view["leftovers_unlinked"] = [
                    self.entry_view(d, m, e)
                    for d, m, e, link in unlinked
                    if link.get("date") == view["date"] and link.get("meal") == view["meal"]
                ]
            self._changed("plan")
        return removed

    def move_meal(
        self, from_day: date, from_meal: str, to_day: date, to_meal: str
    ) -> dict[str, Any]:
        """Move a planned meal. An occupied target is swapped."""
        for meal in (from_meal, to_meal):
            if meal not in ALL_MEALS:
                raise _error("invalid_meal", meal=meal)
        source = self.plan.get(from_day.isoformat(), {})
        if from_meal not in source:
            raise _error("meal_not_planned", date=from_day.isoformat())
        # leftovers follow their cooking meal (1.5.1)
        links_from = self._links_to(from_day, from_meal)
        links_to = self._links_to(to_day, to_meal)
        entry = source.pop(from_meal)
        target = self.plan.setdefault(to_day.isoformat(), {})
        swapped = target.pop(to_meal, None)
        # 1.9.0: a meal moved to a later day was not cooked (the nightly job only thought so)
        self._reopen_moved(entry, to_day)
        if swapped is not None:
            self._reopen_moved(swapped, from_day)
        target[to_meal] = entry
        if swapped is not None:
            self.plan.setdefault(from_day.isoformat(), {})[from_meal] = swapped
        for key in (from_day.isoformat(), to_day.isoformat()):
            if not self.plan.get(key):
                self.plan.pop(key, None)
        for linked in links_from:
            linked["leftover_of"] = {"date": to_day.isoformat(), "meal": to_meal}
        for linked in links_to:
            linked["leftover_of"] = {"date": from_day.isoformat(), "meal": from_meal}
        unlinked = self._fix_leftovers()
        self._changed("plan")
        result = {
            "moved": self.entry_view(to_day, to_meal, entry),
            "swapped": self.entry_view(from_day, from_meal, swapped) if swapped else None,
        }
        if unlinked:
            # moved after its leftovers: they are cooked on their own day now
            result["leftovers_unlinked"] = [self.entry_view(d, m, e) for d, m, e, _l in unlinked]
        return result

    def _reopen_moved(self, entry: dict[str, Any], day: date) -> None:
        """A cooked entry that moves: to a coming day it is cooked then, not before."""
        entry.pop("not_cooked", None)
        if entry.get("cooked") and (
            day > self.today() or (entry.get("auto_cooked") and day == self.today())
        ):
            self._reset_cooked(entry)

    def copy_plan(
        self, source: date, target: date, days: int = 7, overwrite: bool = False
    ) -> list[dict[str, Any]]:
        """Copy the plan of a range of days (e.g. last week) to another start date."""
        copied: list[dict[str, Any]] = []
        for offset in range(max(1, days)):
            src_day = source + timedelta(days=offset)
            dst_day = target + timedelta(days=offset)
            for meal, entry in self.plan.get(src_day.isoformat(), {}).items():
                existing = self.plan.get(dst_day.isoformat(), {})
                if meal in existing and not overwrite:
                    continue
                new_entry = {
                    **entry,
                    "cooked": False,
                    "added": dt_util.utcnow().isoformat(),
                }
                for field in (*COOKED_MARKS, "from_stock"):  # the portions are eaten once
                    new_entry.pop(field, None)
                self._copy_leftover_link(new_entry, source, target, days)
                self.plan.setdefault(dst_day.isoformat(), {})[meal] = new_entry
                copied.append(self.entry_view(dst_day, meal, new_entry))
        if copied:
            self._changed("plan")
        return copied

    @staticmethod
    def _copy_leftover_link(entry: dict[str, Any], source: date, target: date, days: int) -> None:
        """A copied leftovers entry points to the copy of its cooking meal (when that is
        copied too), else it is a normal entry."""
        link = entry.get("leftover_of")
        if not isinstance(link, dict):
            entry.pop("leftover_of", None)
            return
        try:
            src = date.fromisoformat(str(link.get("date")))
        except ValueError:
            src = None
        if src is None or not source <= src < source + timedelta(days=max(1, days)):
            entry.pop("leftover_of", None)
            return
        entry["leftover_of"] = {
            "date": (src + (target - source)).isoformat(),
            "meal": link.get("meal"),
        }

    def find_planned(
        self, dish: str, around: date | None = None, days: int = 14
    ) -> tuple[date, str] | None:
        """Find the closest planned meal (today or later first) matching a dish name."""
        around = around or self.today()
        dish = strip_article(dish)
        key = fold(dish)
        recipe = self.find_recipe(dish)
        for offset in sorted(range(-3, days), key=lambda o: (o < 0, abs(o))):
            day = around + timedelta(days=offset)
            for view in self.day_meals(day):
                if (recipe and view.get("recipe_id") == recipe["id"]) or (
                    key and key in fold(view["title"])
                ):
                    return day, view["meal"]
        return None

    def _cleanup_plan(self) -> None:
        """Drop plan entries older than one year."""
        limit = (self.today() - timedelta(days=365)).isoformat()
        for key in [k for k in self.plan if k < limit]:
            self.plan.pop(key, None)

    def entry_view(self, day: date, meal: str, entry: dict[str, Any]) -> dict[str, Any]:
        """Return a plan entry enriched with labels and recipe info.

        1.5.1: "dish" is the dish's name; leftovers are titled "🍲 Reste von Dienstag
        (Lasagne)" ("leftover_of": {date, meal, weekday, meal_label}); a cooking meal lists
        its "leftovers" [{date, meal, weekday, servings}] and its "cook_servings"; "extras"
        are the components with the meal [{title, recipe_id, servings, kind}]."""
        recipe = self.recipe(entry.get("recipe_id"))
        meal_time = self.meal_time(meal)
        dish = entry.get("title") or (recipe["name"] if recipe else "")
        view: dict[str, Any] = {
            "date": day.isoformat(),
            "weekday": WEEKDAY_NAMES[day.weekday()],
            "meal": meal,
            "meal_label": MEAL_LABELS.get(meal, meal),
            "time": meal_time.strftime("%H:%M"),
            "title": dish,
            "dish": dish,
            "recipe_id": recipe["id"] if recipe else None,
            "servings": entry.get("servings"),
            "note": entry.get("note", ""),
            "cooked": entry.get("cooked", False),
            # 1.9.0: the nightly job marked it / somebody said it was not cooked
            "auto_cooked": bool(entry.get("auto_cooked")),
            "not_cooked": bool(entry.get("not_cooked")),
            "total_time": recipe.get("total_time") if recipe else None,
            "image": (recipe.get("image") or None) if recipe else None,
            # 1.5: drinks with the meal (empty for older entries)
            "drinks": list(entry.get("drinks") or []),
            "extras": [self._extra_view(x, entry) for x in entry.get("extras") or []],
            "leftover_of": None,
            "leftovers": [],
            "cook_servings": entry.get("servings"),
            # 1.9.0: eaten from the stock {item_id, title, frozen, until, hint, left}
            "from_stock": leftovers.stock_view(self, day, entry),
        }
        if view["from_stock"] is not None:
            view["title"] = leftovers.stock_title(dish)
            view["total_time"] = None  # only warmed up
        elif (source := self.leftover_source(day, meal, entry)) is not None:
            src_day, src_meal, _src = source
            view["leftover_of"] = {
                "date": src_day.isoformat(),
                "meal": src_meal,
                "weekday": WEEKDAY_NAMES[src_day.weekday()],
                "meal_label": MEAL_LABELS.get(src_meal, src_meal),
            }
            view["title"] = leftover_title(day, src_day, src_meal, dish)
        elif later := self.leftovers_of(day, meal):
            view["leftovers"] = [
                {
                    "date": d.isoformat(),
                    "meal": m,
                    "weekday": WEEKDAY_NAMES[d.weekday()],
                    "servings": e.get("servings"),
                }
                for d, m, e in later
            ]
            view["cook_servings"] = self.cook_servings(
                day, meal, entry, recipe.get("servings") if recipe else None
            )
        return view

    def _extra_view(self, extra: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
        recipe = self.recipe(extra.get("recipe_id"))
        return {
            "title": recipe["name"] if recipe else extra.get("title") or "",
            "recipe_id": recipe["id"] if recipe else None,
            "servings": extra.get("servings") or entry.get("servings"),
            "kind": recipe_kind(recipe) if recipe else None,
        }

    def entry_ingredients(
        self, day: date, meal: str, entry: dict[str, Any]
    ) -> tuple[list[tuple[dict[str, Any], str]], list[str], int]:
        """What a plan entry needs: ([(scaled ingredient, recipe name)], titles without a
        recipe, 1 if its dish is a recipe cooked that day). The cooking meal of leftovers
        is scaled to their servings too; leftovers need nothing (1.5.1); the extras need
        their recipes."""
        found: list[tuple[dict[str, Any], str]] = []
        without: list[str] = []
        counted = 0
        recipe = self.recipe(entry.get("recipe_id"))
        if (
            leftovers.from_stock(entry) is not None
            or self.leftover_source(day, meal, entry) is not None
        ):
            pass  # bought and cooked on the cooking day
        elif recipe is None:
            if entry.get("title"):
                without.append(entry["title"])
        else:
            counted = 1
            servings = self.cook_servings(day, meal, entry, recipe.get("servings"))
            found.extend(self._scaled_ingredients(recipe, servings))
        for extra in entry.get("extras") or []:
            extra_recipe = self.recipe(extra.get("recipe_id"))
            if extra_recipe is None:
                if extra.get("title"):
                    without.append(extra["title"])
                continue
            servings = (
                extra.get("servings") or entry.get("servings") or extra_recipe.get("servings")
            )
            found.extend(self._scaled_ingredients(extra_recipe, servings))
        return found, without, counted

    def _scaled_ingredients(
        self, recipe: dict[str, Any], servings: int | None
    ) -> list[tuple[dict[str, Any], str]]:
        base = recipe.get("servings") or self.default_servings
        factor = (servings or base) / base
        return [
            (scale_ingredient(i, factor), recipe["name"]) for i in recipe.get("ingredients", [])
        ]

    def entry_cost(self, day: date, meal: str, entry: dict[str, Any]) -> dict[str, Any] | None:
        """Estimated cost of a plan entry {total, savings, on_offer (ingredients),
        leftover}: its recipe for the cooked servings (with its leftovers'), plus its
        extras; leftovers cost nothing (1.5.1); items: the parts of recipe_cost(). None
        without any recipe."""
        recipe = self.recipe(entry.get("recipe_id"))
        leftover = (
            leftovers.from_stock(entry) is not None
            or self.leftover_source(day, meal, entry) is not None
        )
        parts: list[dict[str, Any]] = []
        if recipe is not None and not leftover:
            servings = self.cook_servings(day, meal, entry, recipe.get("servings"))
            parts.append(self.recipe_cost(recipe, servings, day))
        for extra in entry.get("extras") or []:
            extra_recipe = self.recipe(extra.get("recipe_id"))
            if extra_recipe is not None:
                servings = extra.get("servings") or entry.get("servings")
                parts.append(self.recipe_cost(extra_recipe, servings, day))
        if not parts and not leftover:
            return None
        return {
            "total": round(sum(p["total"] for p in parts), 2),
            "savings": round(sum(p["savings"] for p in parts), 2),
            "on_offer": [o["ingredient"] for p in parts for o in p["on_offer"]],
            "leftover": leftover,
            "items": [item for p in parts for item in p["items"]],
        }

    def day_meals(self, day: date) -> list[dict[str, Any]]:
        """All planned meals of a day, sorted by time."""
        meals = self.plan.get(day.isoformat(), {})
        views = [self.entry_view(day, meal, entry) for meal, entry in meals.items()]
        views.sort(key=lambda v: (v["time"], ALL_MEALS.index(v["meal"])))
        return views

    def plan_range(self, start: date, days: int) -> list[dict[str, Any]]:
        """Plan for a range of days."""
        return [
            {
                "date": (start + timedelta(days=offset)).isoformat(),
                "weekday": WEEKDAY_NAMES[(start + timedelta(days=offset)).weekday()],
                "meals": self.day_meals(start + timedelta(days=offset)),
            }
            for offset in range(max(1, days))
        ]

    def meal_datetime(self, day: date, meal: str) -> datetime:
        """Local datetime of a meal."""
        return datetime.combine(day, self.meal_time(meal), tzinfo=dt_util.get_default_time_zone())

    def meal_over(self, day: date, meal: str, now: datetime | None = None) -> bool:
        """Is this meal over (1.9.0; the rule of next_meal(): 45 minutes after its time)?"""
        now = now or dt_util.now()
        if day != now.date():
            return day < now.date()
        return self.meal_datetime(day, meal) + timedelta(minutes=45) < now

    def next_meal(self, now: datetime | None = None) -> dict[str, Any] | None:
        """Return the next upcoming (or currently running) meal."""
        now = now or dt_util.now()
        today = now.date()
        for offset in range(0, 15):
            day = today + timedelta(days=offset)
            for view in self.day_meals(day):
                start = self.meal_datetime(day, view["meal"])
                if start + timedelta(minutes=45) >= now:
                    return view
        return None

    # ------------------------------------------------------------------
    # Suggestions & auto planning
    # ------------------------------------------------------------------

    def _fits_meal(self, recipe: dict[str, Any], meal: str | None) -> bool:
        """True if the recipe can fill the meal slot on its own (1.5.1: by its kind – a
        drink, side, component or dessert never does; meal None: any slot). A meal tagged
        "Frühstück" / "Snack" also fits that slot (Pfannkuchen, Frühlingsrollen)."""
        kind = recipe_kind(recipe)
        if kind not in SLOT_KINDS:
            return False
        if meal is None:
            return True
        tags = self.recipe_tags_folded(recipe)
        if meal == MEAL_BREAKFAST:
            return kind == KIND_BREAKFAST or bool(tags & BREAKFAST_TAGS)
        if meal == MEAL_SNACK:
            return kind == KIND_SNACK or bool(tags & SNACK_TAGS)
        return kind == KIND_MEAL

    def is_excluded(self, recipe: dict[str, Any], devices: bool = True) -> bool:
        """True if the recipe is never suggested or auto planned: an excluded tag or
        ingredient, and (1.5.1, profile.profile_filter()) not the diet, an allergen or
        (devices True – occasions: False) a kitchen device that is missing."""
        return bool(profile_conflicts(recipe, self.profile, devices=devices))

    def find_by_ingredients(
        self, available: list[str], count: int = 5, meal: str | None = None
    ) -> list[dict[str, Any]]:
        """Rank recipes by how well they use the given ingredients."""
        wanted = [(a.strip(), ingredient_key(a)) for a in available if a and a.strip()]
        wanted = [(a, k) for a, k in wanted if k]
        if not wanted:
            return []
        results = []
        for recipe in self.recipes.values():
            if meal and not self._fits_meal(recipe, meal):
                continue
            if self.is_excluded(recipe):
                continue  # 1.5.1: diet, allergies, excluded, kitchen (also for Jarvis)
            relevant = [
                i
                for i in recipe.get("ingredients", [])
                if i.get("name") and not is_pantry_item(i["name"], self.pantry)
            ]
            if not relevant:
                continue
            used: set[str] = set()
            matched_ingredients: set[int] = set()
            for label, key in wanted:
                for index, ingredient in enumerate(relevant):
                    if related_keys(key, ingredient_key(ingredient["name"])):
                        used.add(label)
                        matched_ingredients.add(index)
            if not used:
                continue
            missing = [
                format_ingredient(i) for n, i in enumerate(relevant) if n not in matched_ingredients
            ]
            results.append(
                {
                    **self.recipe_summary(recipe),
                    "uses": sorted(used),
                    "missing": missing,
                    "coverage": round(len(matched_ingredients) / len(relevant), 2),
                }
            )
        results.sort(
            key=lambda r: (-len(r["uses"]), -r["coverage"], len(r["missing"]), fold(r["name"]))
        )
        return results[: max(1, count)]

    def _suggest_context(
        self,
        around: date,
        strategy: str | None = None,
        target_cost: float | None = None,
        servings: int | None = None,
        budget: bool = True,
        variety: bool = True,
        meal: str | None = None,
    ) -> dict[str, Any]:
        """What the suggestion weights of one day depend on (computed once per day):
        recipes planned nearby, the budget target, the median cost (strategy cheap), the
        dishes of the neighbouring days and how much the season counts (1.5,
        season.season_weight()). budget / variety False: no budget target / no variety
        penalty (occasions: a party menu is no everyday meal). 1.5.1, everyday meals only:
        the opened packs of fresh food around the day (packs.context()) and the stock
        that is not spoken for (inventory.context()); meal: the slot that is planned – what
        is planned there does not count."""
        from .season import season_weight

        recently_planned: set[str] = set()
        for offset in range(-6, 7):
            for entry in self.plan.get((around + timedelta(days=offset)).isoformat(), {}).values():
                if entry.get("recipe_id"):
                    recently_planned.add(entry["recipe_id"])
        if target_cost is None and budget and self.weekly_budget:
            target_cost = self.budget_target(around, [meal] if meal else 1)
        slot = (around.isoformat(), meal) if meal else None
        return {
            "packs": packs.context(self, around, slot) if variety else None,
            "stock": inventory.context(self, around, slot) if variety else None,
            "around": around,
            "recent": recently_planned,
            "strategy": strategy,
            "target_cost": target_cost,
            # 1.9.0: also when "günstig" is the setting, not only when it is asked for
            "median": self.median_cost(around, servings)
            if (strategy or self.strategy) == STRATEGY_CHEAP
            else None,
            "servings": servings,
            "neighbours": self._neighbour_signatures(around) if variety else None,
            "season": season_weight(self, strategy),
        }

    def _taste_weight(self, recipe: dict[str, Any], day: date) -> float:
        """How much a recipe is wanted for itself (1.9.0, without prices, stock and
        neighbours): not cooked lately – something never cooked nearly as much as a dish
        nobody had for two months –, favourite, stars (one star: rarely) and ready meals
        half as often."""
        weight = 1.0
        last = recipe.get("last_cooked")
        if not last:
            weight += NEVER_COOKED_WEIGHT
        else:
            try:
                days_ago = (day - date.fromisoformat(last)).days
                weight += min(max(days_ago, 0), 60) / 15
                if days_ago < 5:
                    weight *= 0.2
            except ValueError:
                pass
        if recipe.get("favorite"):
            weight += 2
        elif READY_MEAL_TAG in self.recipe_tags_folded(recipe):
            weight *= READY_MEAL_FACTOR  # 1.5: a ready meal now and then, not every week
        return weight * STAR_FACTORS.get(int(recipe.get("rating") or 0), 1.0)

    def _suggest_weight(self, recipe: dict[str, Any], ctx: dict[str, Any]) -> float:
        """Weight of a recipe for suggestions (shared by suggest() and the occasions):
        favourites, rating, not cooked lately, ready meals less often (_taste_weight()),
        not planned nearby, offers, budget and variety (economy_weight()) and the season
        (1.5, season.season_factor())."""
        from .season import season_factor

        around: date = ctx["around"]
        weight = self._taste_weight(recipe, around)
        if recipe["id"] in ctx["recent"]:
            weight *= 0.1
        weight *= self.economy_weight(
            recipe,
            around,
            strategy=ctx["strategy"],
            target_cost=ctx["target_cost"],
            median_cost=ctx["median"],
            servings=ctx["servings"],
            neighbours=ctx["neighbours"],
        )
        if ctx.get("season"):
            weight *= season_factor(self, recipe, around, ctx["season"])
        # 1.5.1: liked cuisines and flavours, flexitarian (profile.profile_score())
        weight *= profile_score(recipe, self.profile)
        # 1.5.1: it uses up an opened pack of fresh food / what is in stock
        if ctx.get("packs") is not None:
            weight *= packs.factor(self, recipe, ctx["servings"], ctx["packs"])
        if ctx.get("stock") is not None:
            weight *= inventory.factor(self, recipe, ctx["servings"], ctx["stock"])
        # 1.10.0: the days around lack meat ("Fleisch auf dem Plan") – what has to go is not
        # pushed back by it
        if ctx.get("meat", 1.0) != 1.0 and (
            has_meat(recipe)
            or inventory.uses_urgent(self, recipe, ctx["servings"], ctx.get("stock"))
        ):
            weight *= ctx["meat"]
        return weight

    def meat_factor(self, day: date, meal: str | None = None) -> float:
        """How much a dish with meat gains for a meal (1.10.0, 1.0: nothing): the main meals
        of the six days before and after – without this one and what is left of it – have
        fewer with meat than the household wants. For flexitarians only below their limit."""
        share = planner.meat_share(self, [meal or self.default_meal])
        if not share:
            return 1.0
        monday = day - timedelta(days=day.weekday())
        slot = {"date": day.isoformat(), "meal": meal}
        count, found, week = 1, 0, 0
        for offset in range(-6, 7):
            other = day + timedelta(days=offset)
            for name, entry in self.plan.get(other.isoformat(), {}).items():
                recipe = self.recipe(entry.get("recipe_id"))
                if (
                    recipe is None
                    or name not in planner.MAIN_MEALS
                    or entry.get("not_cooked")
                    or (not offset and name == meal)
                    or entry.get("leftover_of") == slot
                ):
                    continue
                count += 1
                if has_meat(recipe):
                    found += 1
                    week += 0 <= (other - monday).days < 7
        if found >= planner.meat_goals(share, [count])[0]:
            return 1.0
        if self.profile.diet == DIET_FLEXI and week >= FLEXI_MEAT_PER_WEEK:
            return 1.0
        # nothing planned around: one meal is no week yet
        return MEAT_FACTOR if count > 1 else MEAT_FACTOR / 2

    def suggest(
        self,
        count: int = 3,
        tag: str | None = None,
        max_time: int | None = None,
        meal: str | None = None,
        around: date | None = None,
        exclude: set[str] | None = None,
        rng: random.Random | None = None,
        strategy: str | None = None,
        target_cost: float | None = None,
        servings: int | None = None,
    ) -> list[dict[str, Any]]:
        """Suggest recipes.

        Prefers favourites, things not cooked lately, recipes with ingredients on offer,
        recipes that fit the remaining budget, dishes that differ from the neighbouring
        days and (1.5) dishes of the season. Why: season.suggest_reasons().
        """
        rng = rng or random.Random()
        exclude = exclude or set()
        around = around or self.today()
        candidates = [
            r
            for r in self.search_recipes(tag=tag, max_time=max_time)
            if r["id"] not in exclude and self._fits_meal(r, meal) and not self.is_excluded(r)
        ]
        # 1.5.1: the time limit of the day – only recipes within it while there are enough,
        # else the longer ones count less (their reasons say "⏱️ … länger als …")
        slow: set[str] = set()
        if max_time is None and self.time_limit(around, meal):
            fitting = [r for r in candidates if self.fits_time(r, around, meal)]
            if len(fitting) >= max(1, count):
                candidates = fitting
            else:
                slow = {r["id"] for r in candidates} - {r["id"] for r in fitting}
        ctx = self._suggest_context(
            around, strategy=strategy, target_cost=target_cost, servings=servings, meal=meal
        )
        ctx["meat"] = self.meat_factor(around, meal)
        weights = [
            self._suggest_weight(recipe, ctx) * (0.3 if recipe["id"] in slow else 1.0)
            for recipe in candidates
        ]

        chosen: list[dict[str, Any]] = []
        pool = list(zip(candidates, weights, strict=True))
        while pool and len(chosen) < max(1, count):
            total = sum(w for _, w in pool)
            pick = rng.uniform(0, total)
            upto = 0.0
            for index, (recipe, weight) in enumerate(pool):
                upto += weight
                if upto >= pick:
                    chosen.append(recipe)
                    pool.pop(index)
                    break
            else:  # pragma: no cover - floating point safety
                chosen.append(pool.pop()[0])
        return chosen

    def auto_plan(
        self,
        start: date,
        days: int,
        meals: list[str] | None = None,
        tag: str | None = None,
        max_time: int | None = None,
        overwrite: bool = False,
        servings: int | None = None,
        strategy: str | None = None,
        order: list[str] | None = None,
        picks: dict[tuple[str, str], str] | None = None,
        doubles: int | None = None,
        motto: str | None = None,
        rng: random.Random | None = None,
        meat: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fill empty slots of the plan with the best week the planner finds (1.9.0,
        planner.py): food that has to go first, then the shopping in whole packs, variety and
        taste. In one go – Home Assistant uses season.async_auto_plan(), which searches in a
        thread. order / picks: see plan_request(); doubles: how many dishes a week are cooked
        for two meals, meat: how often with meat (None: the options)."""
        rng = rng or random.Random()
        request = self.plan_request(
            start,
            days,
            meals=meals,
            tag=tag,
            max_time=max_time,
            overwrite=overwrite,
            servings=servings,
            strategy=strategy,
            order=order,
            picks=picks,
            doubles=doubles,
            motto=motto,
            meat=meat,
        )
        problem = planner.build_problem(self, request, rng)
        return self.apply_solution(request, problem, planner.solve(problem, rng))

    @property
    def double_meals(self) -> int:
        """How many dishes a week are cooked for two meals without a preview (option)."""
        try:
            value = int(self.options.get(CONF_DOUBLE_MEALS) or 0)
        except (TypeError, ValueError):
            return 0
        return min(max(value, 0), planner.MAX_DOUBLES)

    def plan_request(
        self,
        start: date,
        days: int,
        meals: list[str] | None = None,
        tag: str | None = None,
        max_time: int | None = None,
        overwrite: bool = False,
        servings: int | None = None,
        strategy: str | None = None,
        order: list[str] | None = None,
        picks: dict[tuple[str, str], str] | None = None,
        doubles: int | None = None,
        motto: str | None = None,
        discover: str | None = None,
        meat: str | None = None,
    ) -> planner.Request:
        """What the planner is asked for. picks (1.5.1, the AI's plan, see
        season.async_auto_plan()): {(date, meal): recipe id} – kept when the recipe fits the
        meal, the day's time limit and the profile and is not planned yet. order (1.5, the
        AI's order of the rules' best candidates): each other slot gets the first recipe of
        the order that fits the meal and is not planned yet – one of another kind than the
        day before when there is one; what is left is up to the planner."""
        meals = meals or [self.default_meal]
        days = max(1, days)
        request = planner.Request(
            start,
            days,
            meals,
            tag,
            max_time,
            servings,
            strategy,
            overwrite,
            motto if motto in planner.MOTTOS else None,
            discover if discover in planner.DISCOVER else planner.DISCOVER_BALANCED,
            self.double_meals if doubles is None else doubles,
            meat,
        )
        if not picks and not order:
            return request
        from .occasions import occasion_meals

        flexi = self.profile.diet == DIET_FLEXI
        meat: dict[date, int] = {}
        taken: set[str] = set()
        for offset in range(-6, days + 6):
            day = start + timedelta(days=offset)
            for meal, entry in self.plan.get(day.isoformat(), {}).items():
                if (overwrite and 0 <= offset < days and meal in meals) or not entry.get(
                    "recipe_id"
                ):
                    continue
                taken |= self._kin(entry["recipe_id"])
                recipe = self.recipe(entry["recipe_id"])
                if recipe is not None and is_meat(recipe) and "leftover_of" not in entry:
                    monday = day - timedelta(days=day.weekday())
                    meat[monday] = meat.get(monday, 0) + 1
        before: list[dict[str, Any]] = [
            recipe
            for entry in self.plan.get((start - timedelta(days=1)).isoformat(), {}).values()
            if (recipe := self.recipe(entry.get("recipe_id"))) is not None
        ]
        for offset in range(days):
            day = start + timedelta(days=offset)
            iso = day.isoformat()
            monday = day - timedelta(days=day.weekday())
            covered = occasion_meals(self, day)
            existing = self.plan.get(iso, {})
            today: list[dict[str, Any]] = []
            for meal in meals:
                if meal in existing and not overwrite:
                    if recipe := self.recipe(existing[meal].get("recipe_id")):
                        today.append(recipe)
                    continue
                if meal in covered or self.meal_over(day, meal) or not self.cooks_on(day, meal):
                    continue
                full = flexi and meat.get(monday, 0) >= FLEXI_MEAT_PER_WEEK
                recipe = self.recipe((picks or {}).get((iso, meal)))
                if (
                    recipe is None
                    or recipe["id"] in taken
                    or (full and is_meat(recipe))
                    or not self._fits_meal(recipe, meal)
                    or self.is_excluded(recipe)
                    or not self.fits_time(recipe, day, meal)
                ):
                    skip = taken | (
                        {rid for rid in order or () if is_meat(self.recipe(rid) or {})}
                        if full
                        else set()
                    )
                    found = self._ordered_pick(order or [], day, meal, skip, before)
                    recipe = found[0] if found else None
                if recipe is None:
                    continue
                taken |= self._kin(recipe["id"])
                request.locked[(iso, meal)] = recipe["id"]
                today.append(recipe)
                if is_meat(recipe):
                    meat[monday] = meat.get(monday, 0) + 1
            before = today
        return request

    def _kin(self, recipe_id: str) -> set[str]:
        """The ids of a dish and its variants (planner.family_id())."""
        recipe = self.recipe(recipe_id)
        if recipe is None:
            return {recipe_id}
        family = planner.family_id(recipe)
        known = (*self.recipes.values(), *self.trial_recipes.values())
        return {recipe_id} | {r["id"] for r in known if planner.family_id(r) == family}

    def apply_solution(
        self, request: planner.Request, problem: planner.Problem, solution: planner.Solution
    ) -> list[dict[str, Any]]:
        """Store the week the planner found (one change event). Returns the stored entries
        as views, in the order of the days."""
        rows: list[dict[str, Any]] = []
        for index, slot in enumerate(problem.slots):
            source = solution.links.get(index)
            dish = solution.dishes[index if source is None else source]
            row: dict[str, Any] = {"date": slot.date.isoformat(), "meal": slot.meal}
            if dish >= 0:
                if (portion := problem.dishes[dish].portion) is not None:
                    row["from_stock"] = portion
                else:
                    row["recipe_id"] = problem.dishes[dish].id
                row["servings"] = problem.servings
                if source is not None:
                    cook = problem.slots[source]
                    row["leftover_of"] = {"date": cook.date.isoformat(), "meal": cook.meal}
            rows.append(row)
        if request.overwrite:
            # nothing new for a slot: its old meal goes, too, when the new week uses the dish
            used = {row.get("recipe_id") or row.get("from_stock") for row in rows} - {None}
            for row in rows:
                meals = self.plan.get(row["date"], {})
                old = meals.get(row["meal"])
                if (
                    old is not None
                    and not old.get("cooked")
                    and not (row.get("recipe_id") or row.get("from_stock"))
                    and (old.get("recipe_id") in used or old.get("from_stock") in used)
                ):
                    del meals[row["meal"]]
        return self.apply_plan(rows, overwrite=request.overwrite, servings=request.servings)[
            "saved"
        ]

    def apply_plan(
        self,
        rows: list[dict[str, Any]],
        overwrite: bool = False,
        servings: int | None = None,
        drafts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Store planned slots in one step (1.9.0): [{date, meal, recipe_id, servings,
        leftover_of?, own?, auto?}] or {date, meal, servings, from_stock: a row of cooked
        portions}; drafts: recipes of these rows that are not stored yet – they are kept "auf
        Probe" when their meal is planned. Everything is checked again – the plan may have
        changed since it was proposed: the slot is free (overwrite: its uncooked meal is
        replaced), not over and no occasion, the recipe exists and still fits the profile
        (own: chosen by hand, it stays; auto: leftovers of a meal that was planned before).
        A cooking day and its leftovers are stored together or not at all. A row without a
        recipe on a day without cooking gets the leftovers of a planned cooking day before
        when there are any. {saved: [entry views], skipped: [{date, meal, title, reason:
        planned | over | occasion | gone | excluded | pair}]}."""
        from .occasions import occasion_meals

        def problem_of(row: dict[str, Any]) -> str | None:
            day = date.fromisoformat(row["date"])
            present = self.plan.get(row["date"], {}).get(row["meal"])
            if present is not None and (not overwrite or present.get("cooked")):
                return "planned"
            if self.meal_over(day, row["meal"]):
                return "over"
            if row["meal"] in occasion_meals(self, day):
                return "occasion"
            if portion := row.get("from_stock"):
                stock = leftovers.free_portions(self, portion, day)[0]
                want = float(row.get("servings") or 1)
                if stock is None or portions.get(portion, 0.0) + 1e-6 < want:
                    return "gone"
                portions[portion] -= want
                dish = self.recipe(stock["dish"]["recipe_id"])
                # (cooked already: what it takes to cook it does not matter)
                excluded = dish is not None and self.is_excluded(dish, devices=False)
                return "excluded" if excluded else None
            recipe = new.get(row["recipe_id"]) or self.recipe(row["recipe_id"])
            if recipe is None:
                return "gone"
            if row.get("auto"):  # (cooked anyway: what it takes to cook it does not matter)
                return "excluded" if self.is_excluded(recipe, devices=False) else None
            return "excluded" if not row.get("own") and self.is_excluded(recipe) else None

        new = {draft["id"]: draft for draft in drafts or []}
        wanted = [row for row in rows if row.get("recipe_id") or row.get("from_stock")]
        cooks = [row for row in wanted if not row.get("from_stock")]
        rests = [row for row in wanted if row.get("from_stock")]
        reasons = {(row["date"], row["meal"]): problem_of(row) for row in cooks}
        for row in cooks:
            if not (link := row.get("leftover_of")):
                continue
            slot, source = (row["date"], row["meal"]), (link["date"], link["meal"])
            if source not in reasons:
                # leftovers of a meal that was planned before
                day, meal = date.fromisoformat(link["date"]), link["meal"]
                present = self.plan.get(link["date"], {}).get(meal)
                if (
                    present is None
                    or present.get("recipe_id") != row["recipe_id"]
                    or not self._leaves_rest(day, meal, present)
                ):
                    reasons[slot] = reasons[slot] or "pair"
                continue
            if reasons[source] and not reasons[slot]:
                reasons[slot] = "pair"
            elif reasons[slot] and not reasons[source]:
                reasons[source] = "pair"
        # the portions of meals that are replaced are free again (overwrite) – only of those
        # that really are: a row that is skipped keeps its old meal and its portions
        replaced = {slot for slot, reason in reasons.items() if reason is None}
        if overwrite:
            replaced |= {(row["date"], row["meal"]) for row in rests}
        while True:
            portions = leftovers.portions_left(self, replaced)
            checked = {(row["date"], row["meal"]): problem_of(row) for row in rests}
            lost = {slot for slot, reason in checked.items() if reason} & replaced
            if not lost:
                break
            replaced -= lost
        reasons.update(checked)
        saved: list[tuple[date, str, dict[str, Any]]] = []
        skipped: list[dict[str, Any]] = []
        stamp = dt_util.utcnow().isoformat()
        for row in rows:
            day, meal = date.fromisoformat(row["date"]), row["meal"]
            entry: dict[str, Any] | None
            if not row.get("recipe_id") and not row.get("from_stock"):
                if (
                    self.cooks_on(day, meal)
                    or self.meal_over(day, meal)
                    or meal in self.plan.get(row["date"], {})
                    or meal in occasion_meals(self, day)
                    or (entry := self._auto_leftover(day, meal, servings)) is None
                ):
                    continue
            else:
                recipe = new.get(row.get("recipe_id")) or self.recipe(row.get("recipe_id"))
                if reason := reasons[(row["date"], meal)]:
                    skipped.append(
                        {
                            "date": row["date"],
                            "meal": meal,
                            "title": recipe["name"] if recipe else row.get("title") or "",
                            "reason": reason,
                        }
                    )
                    continue
                if portion := row.get("from_stock"):
                    stock = leftovers.free_portions(self, portion, day)[0]
                    assert stock is not None
                    entry = leftovers.stock_entry(self, stock, row.get("servings"))
                    self.plan.setdefault(row["date"], {})[meal] = entry
                    saved.append((day, meal, entry))
                    continue
                assert recipe is not None
                if recipe["id"] in new and self.recipe(recipe["id"]) is None:
                    recipe = self.add_trial(recipe, notify=False)
                entry = {
                    "recipe_id": recipe["id"],
                    "title": recipe["name"],
                    "servings": row.get("servings") or servings or self.default_servings,
                    "note": "",
                    "cooked": False,
                    "added": stamp,
                }
                if link := row.get("leftover_of"):
                    entry["leftover_of"] = dict(link)
                    cook = self.plan.get(link["date"], {}).get(link["meal"]) or {}
                    entry["title"] = cook.get("title") or entry["title"]
            self.plan.setdefault(row["date"], {})[meal] = entry
            saved.append((day, meal, entry))
        if saved:
            self._changed("plan")
        return {
            "saved": [self.entry_view(day, meal, entry) for day, meal, entry in saved],
            "skipped": skipped,
        }

    def _auto_leftover(
        self, day: date, meal: str, servings: int | None = None
    ) -> dict[str, Any] | None:
        """A plan entry with the leftovers of the same meal on one of the two days before
        that is a cooking day (1.5.1, auto plan on a day without cooking), see
        _leaves_rest(). None when there is none."""
        for back in (1, 2):
            src_day = day - timedelta(days=back)
            if not self.cooks_on(src_day, meal):
                continue
            source = self.plan.get(src_day.isoformat(), {}).get(meal)
            if not source or not self._leaves_rest(src_day, meal, source):
                continue
            return {
                "recipe_id": source["recipe_id"],
                "title": source.get("title") or self.recipe(source["recipe_id"])["name"],
                "servings": servings or source.get("servings") or self.default_servings,
                "note": "",
                "cooked": False,
                "added": dt_util.utcnow().isoformat(),
                "leftover_of": {"date": src_day.isoformat(), "meal": meal},
            }
        return None

    def _leaves_rest(self, day: date, meal: str, entry: dict[str, Any]) -> bool:
        """Can a planned meal be cooked for another day, too: a meal (no ready meal, no
        leftovers itself) that has no leftovers yet, that the household eats (not planned for
        guests) and that is still to be cooked – what is left of a cooked one is in the stock
        as portions (1.9.0)."""
        recipe = self.recipe(entry.get("recipe_id"))
        return (
            recipe is not None
            and not entry.get("cooked")
            and not entry.get("not_cooked")
            and not isinstance(entry.get("leftover_of"), dict)
            and leftovers.from_stock(entry) is None
            and recipe_kind(recipe) == KIND_MEAL
            and not is_ready_meal(recipe)
            and not self.leftovers_of(day, meal)
            and not self.is_excluded(recipe, devices=False)
        )

    def replan_meal(
        self,
        day: date,
        meal: str,
        strategy: str | None = None,
        exclude: set[str] | None = None,
        servings: int | None = None,
        rng: random.Random | None = None,
    ) -> dict[str, Any]:
        """A new suggestion for one slot (1.5.1, "🔄 Neu vorschlagen" after the auto plan;
        1.9.0: the leftovers of a cooking day get the new dish too – one that is no ready
        meal –, a slot with leftovers gets a dish of its own):
        by the same weights as the auto plan (strategy, season, offers, the budget left
        without the replaced dish, variety), never the dish planned there, the excluded
        ones or – while there are others – a dish planned within six days. Keeps the
        servings of the slot. {entry (plan entry view) | None (no other recipe fits: the
        slot is kept), previous {recipe_id, title} | None}."""
        if meal not in ALL_MEALS:
            raise _error("invalid_meal", meal=meal)
        iso = day.isoformat()
        current = self.plan.get(iso, {}).get(meal)
        skip = set(exclude or ())
        if current and current.get("recipe_id"):
            skip.add(current["recipe_id"])
        nearby: set[str] = self._kin((current or {}).get("recipe_id") or "")
        for offset in range(-6, 7):
            for other, entry in self.plan.get(
                (day + timedelta(days=offset)).isoformat(), {}
            ).items():
                if (offset or other != meal) and entry.get("recipe_id"):
                    nearby |= self._kin(entry["recipe_id"])
        servings = servings or (current or {}).get("servings") or self.default_servings
        linked = [entry for _d, _m, entry in self.leftovers_of(day, meal)] if current else []
        if linked:
            skip |= {rid for rid, r in self.recipes.items() if is_ready_meal(r)}
            nearby |= {rid for rid, r in self.recipes.items() if not planner.keeps(r)}
        # the budget target and the variety without the dish that is replaced
        held = self.plan.get(iso, {}).pop(meal, None)
        try:
            planned = max(1, len(self.plan.get(iso, {})) + 1)
            target = self.budget_target(day, planned) if self.weekly_budget else None
            options = {
                "meal": meal,
                "around": day,
                "strategy": strategy,
                "target_cost": target,
                "servings": servings,
                "rng": rng,
            }
            found = self.suggest(1, exclude=skip | nearby, **options)
            if not found:
                found = self.suggest(1, exclude=skip, **options)  # few recipes
        finally:
            if held is not None:
                self.plan.setdefault(iso, {})[meal] = held
        previous = (
            {"recipe_id": current.get("recipe_id"), "title": current.get("title")}
            if current
            else None
        )
        if not found:
            return {"entry": None, "previous": previous}
        for leftover in linked:
            leftover["recipe_id"], leftover["title"] = found[0]["id"], found[0]["name"]
        entry = self.plan_meal(day, meal, recipe=found[0], servings=servings, as_extra=False)
        return {"entry": entry, "previous": previous}

    def _ordered_pick(
        self,
        order: list[str],
        day: date,
        meal: str,
        taken: set[str],
        yesterday: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """The first recipe of an order that fits the meal and is not taken (one of
        another kind than the dishes of the day before, when the order has one)."""
        fitting = [
            recipe
            for rid in order
            if rid not in taken
            and (recipe := self.recipe(rid)) is not None
            and self._fits_meal(recipe, meal)
            and not self.is_excluded(recipe)
            and self.fits_time(recipe, day, meal)
        ]
        if not fitting:
            return []
        before: set[str] = set()
        for recipe in yesterday:
            before |= self._variety_signature(recipe)
        for recipe in fitting:
            if not self._variety_signature(recipe) & before:
                return [recipe]
        return fitting[:1]

    # ------------------------------------------------------------------
    # Shopping list
    # ------------------------------------------------------------------

    def generate_shopping_list(
        self,
        start: date,
        days: int,
        replace: bool = True,
        include_occasions: bool = True,
        occasion_id: str | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        """Create shopping list items from the planned recipes.

        include_occasions (1.5): the occasions of these days join the list (their dishes,
        drinks and extras are merged with the plan's items; a list of their own for such an
        occasion is taken over, unless shopping for it has begun – an item is ticked off –
        or replace is False). occasion_id: a list only for this occasion (its own items,
        source "plan" with occasion_id; replaces only them, and takes its share out of the
        week's items that included it). save False: only for purchase(), which puts
        everything back.
        """
        if occasion_id:
            return self._occasion_shopping_list(occasion_id, replace)
        from .occasions import occasion_date, occasion_entries, occasions_between

        entries: list[tuple[dict[str, Any], str]] = []
        # 1.9.0: the needs per cooking day (what is in stock is good until a date), and
        # what was cooked already: it is not bought again
        by_day: dict[date, list[tuple[dict[str, Any], str]]] = {}
        done: dict[date, list[tuple[dict[str, Any], str]]] = {}
        meal_count = 0
        free_text: list[str] = []
        for offset in range(max(1, days)):
            day = start + timedelta(days=offset)
            for slot, entry in self.plan.get(day.isoformat(), {}).items():
                found, without, counted = self.entry_ingredients(day, slot, entry)
                if entry.get("cooked"):
                    done.setdefault(day, []).extend(found)
                    continue
                entries.extend(found)
                by_day.setdefault(day, []).extend(found)
                free_text.extend(without)
                meal_count += counted
        absorbed: list[dict[str, Any]] = []
        separate: list[dict[str, Any]] = []
        shares: dict[str, dict[str, dict[str, float]]] = {}
        first_day: dict[str, set[date]] = {}  # 1.9.0: when an item is cooked
        festive: list[list[tuple[dict[str, Any], str]]] = []
        if include_occasions:
            end = start + timedelta(days=max(1, days) - 1)
            for occasion in occasions_between(self, start, end):
                own = [i for i in self.shopping if i.get("occasion_id") == occasion["id"]]
                if own and (not replace or any(i.get("status") == "completed" for i in own)):
                    separate.append(occasion)  # its own list is in use: keep it apart
                    continue
                found, without, dishes = occasion_entries(self, occasion)
                absorbed.append(occasion)
                festive.append(found)
                free_text.extend(without)
                meal_count += dishes
                entries.extend(found)

        # 1.11: two articles of one name are two items – in every part of the calculation
        groups = [entries, *by_day.values(), *done.values(), *festive]
        entries, *groups = inventory.with_lines(self, *groups)
        by_day = dict(zip(by_day, groups, strict=False))
        done = dict(zip(done, groups[len(by_day) :], strict=False))
        festive = groups[len(by_day) + len(done) :]
        for occasion, found in zip(absorbed, festive, strict=True):
            for share in aggregate(found, self.pantry):
                line = item_line(share)
                shares.setdefault(line, {})[occasion["id"]] = dict(share["amounts"])
                first_day.setdefault(line, set()).add(occasion_date(occasion))

        aggregated = aggregate(entries, self.pantry)
        weekly = [
            i for i in self.shopping if i.get("source") == "plan" and not i.get("occasion_id")
        ]
        cooked = [pair for found in done.values() for pair in found]
        previous = self._last_items(
            weekly, aggregate([*entries, *cooked], self.pantry) if cooked else aggregated
        )
        line_of = {id(old): line for line, old in previous.items()}
        self._reopen_missing(previous, by_day, start)
        coming = aggregated

        def with_cooked() -> tuple[list[dict[str, Any]], list[tuple[date, list[dict[str, Any]]]]]:
            """(the needs, the needs per day) – with what was ticked off for cooked meals."""
            days_ = {day: list(found) for day, found in by_day.items()}
            wanted = coming
            if done:
                wanted = self._with_ticked_off(coming, entries, done, days_, previous)
            return wanted, [(d, aggregate(f, self.pantry)) for d, f in sorted(days_.items())]

        def without_stock() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            """What is still bought, what the stock covers. An item of a cooked meal that is
            open again: only the coming meals count for it."""
            nonlocal aggregated, needs
            while True:
                ticked = [old for old in previous.values() if old.get("status") == "completed"]
                result = self._subtract_stock(aggregated, start, previous, shares, needs)
                if not done or all(any(old is now for now in previous.values()) for old in ticked):
                    return result
                aggregated, needs = with_cooked()

        aggregated, needs = with_cooked()
        # 1.5.1: what is in stock is not bought again. Not handed out: what the ticked-off
        # items of this list put there (it was bought for them: they stay ticked off);
        # the items of occasions are bought anyway
        in_stock: list[dict[str, Any]] = []
        # 1.8.0 ask mode: ticked-off items that wait for the review are bought, too
        waiting = inventory.waiting(self, weekly) if replace else []
        if self.inventory or waiting:
            kept, in_stock = without_stock()
            while waiting:
                still = {item_line(i): i["summary"] for i in kept}
                stay = [
                    old
                    for old in waiting
                    if still.get(line_of[id(old)]) == old.get("summary")
                    and not (start > self.today() and _listed_before(old, start))
                ]
                if len(stay) == len(waiting):
                    break
                # their item goes (the plan needs something else now): into the stock first,
                # so that the new list buys only what is still missing – again and again: what
                # is in the stock now may cover the need of another one of them
                for old in waiting:
                    if not any(old is other for other in stay):
                        inventory.stock_now(self, old)
                waiting = stay
                self._reopen_missing(previous, by_day, start)  # (eaten before a later list?)
                if save:
                    self._note_spent()
                kept, in_stock = without_stock()
            aggregated = kept
        self.shopping_stock = in_stock if replace else [*self.shopping_stock, *in_stock]
        if self.shopping_days:
            # 1.9.0: each item is bought on the shopping day before its first cooking day
            for day, found in needs:
                for need in found:
                    first_day.setdefault(item_line(need), set()).add(day)
            for item in aggregated:
                # what the stock covers is not bought for the first meal of it
                first = min(first_day.get(item_line(item)) or {start})
                item["cook_day"] = item.get("short_from") or first.isoformat()
        self._keep_picks(aggregated, previous)
        self.price_shopping_items(aggregated, start)
        if replace:
            absorbed_ids = {o["id"] for o in absorbed}
            drop = {id(i) for i in weekly}
            self.shopping = [
                i
                for i in self.shopping
                if id(i) not in drop and i.get("occasion_id") not in absorbed_ids
            ]
        new_items, total_price = self._new_plan_items(aggregated, previous, start, shares=shares)
        last = start + timedelta(days=max(1, days) - 1)
        for item in new_items:
            # the days it is for, see _weeks_for() and _listed_before()
            item["span"] = [start.isoformat(), last.isoformat()]
        # the ideas for the leftovers take most of the time: only for a list that is shown
        leftovers = self._pack_leftovers(new_items, start) if save else []
        self.shopping.extend(new_items)
        if save:
            self._changed("shopping")
        result = {
            "start_date": start.isoformat(),
            "days": days,
            "meals": meal_count,
            "meals_without_recipe": free_text,
            "total_price": total_price,
            "items": self._shopping_result_items(new_items),
            "stores": self.stores_summary(),
            # 1.5.1: what whole packs leave over ("↪ 200 g übrig – z. B. für …")
            "leftovers": leftovers,
            # 1.5.1: what the stock covers ("🏠 Im Vorrat vorhanden")
            "in_stock": in_stock,
        }
        if not save:
            result["list"] = new_items  # for week_till()
        if absorbed or separate:
            result["occasions"] = [
                {"id": o["id"], "title": o["title"], "date": o["date"]} for o in absorbed
            ]
            result["occasions_separate"] = [
                {"id": o["id"], "title": o["title"], "date": o["date"]} for o in separate
            ]
        return result

    def purchase(
        self,
        start: date,
        days: int,
        overlay: dict[tuple[str, str], dict[str, Any] | None] | None = None,
        include_occasions: bool = True,
        drafts: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """What the shopping for these days costs at the till (1.9.0): the calculation of
        generate_shopping_list() – whole packs, after the stock, at the stores –, but nothing
        is stored. overlay: {(ISO date, meal): plan entry | None (empty)} on top of the plan
        (the preview of a week); drafts: recipes of it that are not stored yet. The result
        of generate_shopping_list()."""
        held = (self.shopping, self.shopping_stock, self.inventory)
        with self.plan_with(overlay, drafts):
            try:
                self.shopping = copy.deepcopy(self.shopping)
                self.inventory = copy.deepcopy(self.inventory)
                return self.generate_shopping_list(
                    start, days, include_occasions=include_occasions, save=False
                )
            finally:
                self.shopping, self.shopping_stock, self.inventory = held

    @contextmanager
    def plan_with(
        self,
        overlay: dict[tuple[str, str], dict[str, Any] | None] | None,
        drafts: list[dict[str, Any]] | None = None,
    ) -> Iterator[None]:
        """The plan with the meals of a preview on top (see purchase()) while the block
        runs – to look at, nothing of it is stored (1.9.0)."""
        held, trials = self.plan, self.trial_recipes
        self.plan = {iso: dict(meals) for iso, meals in held.items()}
        for (iso, meal), entry in (overlay or {}).items():
            if entry is None:
                self.plan.get(iso, {}).pop(meal, None)
            else:
                self.plan.setdefault(iso, {})[meal] = entry
        if drafts:
            self.trial_recipes = {**trials, **{draft["id"]: draft for draft in drafts}}
        try:
            yield
        finally:
            self.plan, self.trial_recipes = held, trials

    def _with_ticked_off(
        self,
        aggregated: list[dict[str, Any]],
        entries: list[tuple[dict[str, Any], str]],
        done: dict[date, list[tuple[dict[str, Any], str]]],
        by_day: dict[date, list[tuple[dict[str, Any], str]]],
        previous: dict[Any, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """The needs without the cooked meals (1.9.0) – but an item that was ticked off for
        them and the coming meals ("500 g Hackfleisch" for Monday and Saturday) stays as it
        is: it was bought. by_day gets the share of the cooked meals of such an item."""
        cooked = [pair for found in done.values() for pair in found]
        full = {item_line(i): i for i in aggregate([*entries, *cooked], self.pantry)}
        own = {item_line(i): i for i in aggregated}
        stay: set[str] = set()
        for key, old in previous.items():
            if (
                old.get("status") == "completed"
                and key in full
                and full[key]["summary"] == old.get("summary")
                and (key not in own or own[key]["summary"] != old.get("summary"))
            ):
                stay.add(key)
        if not stay:
            return aggregated
        for day, found in done.items():
            share = [
                pair
                for pair in found
                if (pair[0].get("line") or ingredient_key(str(pair[0].get("name") or ""))) in stay
            ]
            if share:
                by_day.setdefault(day, []).extend(share)
        own.update((key, full[key]) for key in stay)
        order = {key: position for position, key in enumerate(full)}
        return sorted(own.values(), key=lambda i: order.get(item_line(i), len(order)))

    def _last_items(
        self, old_items: list[dict[str, Any]], needed: list[dict[str, Any]]
    ) -> dict[Any, dict[str, Any]]:
        """The items of the last list by what they are on the new one (item_line(), 1.11):
        an item is the one of the same name – of two articles with the same name that of its
        article, and never the ready dish of another brand (that one is still to be bought).
        Every item of the last list is in it; needed: the aggregated items with what was
        cooked already."""
        previous: dict[Any, dict[str, Any]] = {}
        # (the last one of a name, like when there were two lists for these days)
        rest = {i.get("key"): i for i in old_items}
        by_key: dict[Any, list[dict[str, Any]]] = {}
        for old in old_items:
            by_key.setdefault(old.get("key"), []).append(old)
        wanted: dict[str, list[tuple[dict[str, Any], frozenset[str]]]] = {}
        for item in needed:
            if item["key"] in rest:
                article = inventory.article_ids(self, item.get("product_id"))
                wanted.setdefault(item["key"], []).append((item, article))
        for key, items in wanted.items():
            olds = list(reversed(by_key[key]))
            for exact in (True, False):
                for item, article in items:
                    if item_line(item) in previous:
                        continue
                    for old in olds:
                        # (a list before 1.11 does not tell the recipe's article)
                        own = old.get("article") or (not _picked(old) and old.get("product_id"))
                        if exact and (own or None) not in (article or {None}):
                            continue
                        if exact or not inventory.other_dish(self, own, article):
                            previous[item_line(item)] = old
                            olds.remove(old)
                            break
        placed = {id(old) for old in previous.values()}
        for old in old_items:
            if id(old) not in placed:
                line = old.get("key")
                previous[old.get("uid") if line in previous or line in wanted else line] = old
        return previous

    def _keep_picks(
        self, aggregated: list[dict[str, Any]], previous: dict[Any, dict[str, Any]]
    ) -> None:
        """ "Produkt wechseln" on the last list stays (1.11): the item is bought as the picked
        product, not as the recipe's article (kept as "article") – unless the product is
        gone: then its store goes, too."""
        for item in aggregated:
            if item.get("product_id"):
                item["article"] = item["product_id"]
            line = item_line(item)
            old = previous.get(line)
            if old is None or not _picked(old):
                continue
            if self.linked_article(old["product_id"]) is not None:
                item["product_id"], item["picked"] = old["product_id"], True
            else:
                gone = ("product_id", "product_picked", "chosen", "store_override")
                previous[line] = {k: v for k, v in old.items() if k not in gone}

    def _reopen_missing(
        self,
        previous: dict[Any, dict[str, Any]],
        by_day: dict[date, list[tuple[dict[str, Any], str]]],
        start: date,
    ) -> None:
        """Ticked-off items whose food is gone or goes off before the meal it was bought for
        (1.9.0): they are bought again. Changes previous only."""
        needs: dict[str, list[tuple[date, dict[str, Any]]]] = {}
        held = {
            key: old["stocked"]
            for key, old in previous.items()
            if old.get("status") == "completed" and isinstance(old.get("stocked"), dict)
        }
        if not held:
            return
        for day, found in sorted(by_day.items()):
            for need in aggregate(found, self.pantry):
                needs.setdefault(item_line(need), []).append((day, need))
        for key, stocked in held.items():
            # bought with a list for these days, or for the meals before them, too?
            first = start if _listed_before(previous[key], start) else None
            if key in needs and not inventory.lasts(self, stocked, needs[key], first):
                previous[key] = _not_bought(previous[key])

    def _subtract_stock(
        self,
        aggregated: list[dict[str, Any]],
        start: date,
        previous: dict[Any, dict[str, Any]],
        shares: dict[str, dict[str, dict[str, float]]],
        by_day: list[tuple[date, list[dict[str, Any]]]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """inventory.subtract() of a new week list: what the ticked-off items of the old
        list put into the stock is not handed out while the plan still needs the same.
        Returns (what is still bought, what the stock covers)."""
        held = {
            key: old["stocked"]
            for key, old in previous.items()
            if old.get("status") == "completed" and isinstance(old.get("stocked"), dict)
        }
        while True:
            kept, in_stock = inventory.subtract(
                self, aggregated, start, list(held.values()), set(shares), by_day
            )
            still = {item_line(i): i["summary"] for i in kept}
            changed = [key for key in held if still.get(key) != previous[key]["summary"]]
            if not changed:
                return kept, in_stock
            # the plan needs something else now: what was bought for it is handed out (and
            # may cover a part of the next one), and what is missing on top of it has not
            # been bought
            for key in changed:
                del held[key]
                previous[key] = _not_bought(previous[key])

    def _new_plan_items(
        self,
        aggregated: list[dict[str, Any]],
        previous: dict[Any, dict[str, Any]],
        day: date,
        extra: dict[str, Any] | None = None,
        shares: dict[str, dict[str, dict[str, float]]] | None = None,
    ) -> tuple[list[dict[str, Any]], float]:
        """Shopping items of aggregated (and priced) ingredients: ticked off again when the
        same item was ticked off before, own store choices and picked products kept; store,
        product and description. extra: fields of every item (occasion_id); shares: the
        occasions' amounts per item key (occasion_amounts, to take an occasion out later).
        Returns (items, total price)."""
        new_items: list[dict[str, Any]] = []
        for item in aggregated:
            old = previous.get(item_line(item))
            status = (
                "completed"
                if old
                and old.get("status") == "completed"
                and old.get("summary") == item["summary"]
                else "needs_action"
            )
            shopping_item = {
                "uid": uuid.uuid4().hex,
                "summary": item["summary"],
                "status": status,
                "description": "",
                "source": "plan",
                "key": item["key"],
                "category": item["category"],
                "price": item.get("price"),
                "offer": item.get("offer"),
                # 1.3: amounts/packs for store prices, recipes for the description
                "name": item["name"],
                "amounts": dict(item["amounts"]),
                "packs": item.get("packs") if item.get("price") is not None else None,
                "recipes": list(item["recipes"]),
            }
            if old and old.get("store_override"):
                shopping_item["store_override"] = old["store_override"]
            if item.get("stock_note"):
                shopping_item["stock_note"] = item["stock_note"]  # "300 g im Vorrat" (1.5.1)
            if status == "completed" and old and isinstance(old.get("stocked"), dict):
                shopping_item["stocked"] = dict(old["stocked"])  # what it put into the stock
            if status == "completed" and old and old.get("spent"):
                shopping_item["spent"] = old["spent"]  # counted for its week (1.9.0)
            if status == "completed" and old and old.get("stock_skip"):
                shopping_item["stock_skip"] = True  # left out of the review (1.8.0)
            # 1.5: the recipe's product, else the product picked for the item before
            # ("Produkt wechseln" on the previous list)
            product_id = item.get("product_id") or (old or {}).get("product_id")
            if product_id:
                shopping_item["product_id"] = product_id
            if item.get("article"):
                shopping_item["article"] = item["article"]  # what the recipe says (1.11)
            if item.get("picked"):
                shopping_item["product_picked"] = True
            if item.get("cook_day"):
                shopping_item["cook_day"] = item["cook_day"]  # its shopping day (1.9.0)
            if extra:
                shopping_item.update(extra)
            if shares and (share := shares.get(item_line(item))):
                shopping_item["occasion_amounts"] = share
            new_items.append(shopping_item)
        if not self.assign_stores(new_items, day):
            # no store split: the products of the main store (or of the priced offer)
            self.attach_products(new_items, day)
        for item, shopping_item in zip(aggregated, new_items, strict=True):
            old = previous.get(item_line(item))
            self._keep_count(shopping_item, old)
            if old and shopping_item.get("spent"):  # paid already: today's price changes nothing
                for field in ("price", "packs", "offer"):
                    shopping_item[field] = old.get(field)
        total_price = round(sum(i["price"] for i in new_items if i.get("price") is not None), 2)
        for shopping_item in new_items:
            self.update_shopping_description(shopping_item)
        return new_items, total_price

    @staticmethod
    def _keep_count(item: dict[str, Any], old: dict[str, Any] | None) -> None:
        """The count the user set on the item of the previous list (1.5.1) stays on the new
        one: more packs than the plan needs, or fewer while the plan needs no more than
        when it was set – a plan that needs more now gets what it needs. The price follows
        (count × pack price)."""
        kept = user_count(old) if old else None
        if not kept or old is None:
            return
        natural = natural_count(item, item_pack(item))
        base = old.get("count_base") if isinstance(old.get("count_base"), int) else natural
        if kept == natural or (kept < natural and natural > base):
            return
        item["count"], item["count_base"] = kept, base if kept < natural else natural
        packs, price = item.get("packs"), item.get("price")
        if not packs or price is None or packs == kept:
            return
        factor = kept / packs
        item["price"], item["packs"] = round(price * factor, 2), kept
        if item.get("saving"):
            item["saving"] = round(item["saving"] * factor, 2)
        for alternative in item.get("alternatives") or []:
            if alternative.get("price") is not None:
                alternative["price"] = round(alternative["price"] * factor, 2)

    @staticmethod
    def _shopping_result_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The items of a generated list for service / intent answers."""
        return [
            {
                "summary": i["summary"],
                "text": quantity_text(i),
                "category": i["category"],
                "description": i["description"],
                "status": i["status"],
                "price": i.get("price"),
                "offer": i.get("offer"),
                **{
                    field: i.get(field)
                    for field in (
                        "branch_id",
                        "retailer",
                        "store_label",
                        "store_reason",
                        "product",
                        "product_reason",
                        "occasion_id",
                        "leftover",
                    )
                    if field in i
                },
            }
            for i in items
        ]

    def _pack_leftovers(self, items: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
        """Hints for what whole packs leave over (1.5.1): items of a perishable aisle whose
        packs hold clearly more than the recipes need get "leftover" {amount, unit, text,
        recipes (≤ 2 meals that use it)} and "↪ 200 g übrig – z. B. für …" in their
        description; nothing is planned. Returns [{item, name, amount, unit, text,
        recipes}]."""
        found: list[dict[str, Any]] = []
        for item in items:
            info = self._pack_leftover(item, day)
            if info is None:
                item.pop("leftover", None)
                continue
            item["leftover"] = info
            self.update_shopping_description(item)
            found.append({"item": item["summary"], "name": item["name"], **info})
        return found

    def _pack_leftover(self, item: dict[str, Any], day: date) -> dict[str, Any] | None:
        packs = item.get("packs")
        amounts = item.get("amounts") or {}
        if not packs or item.get("price") is None or not amounts:
            return None
        if item.get("status") == "completed" or user_count(item):
            return None  # bought, or the user's own count (1.5.1)
        name = str(item.get("name") or "")
        category = item.get("category") or guess_category(name)
        if category not in PACK_LEFTOVER_CATEGORIES:
            return None
        key = item.get("key") or ingredient_key(name)
        if not key or key.split()[-1] in PACK_LEFTOVER_SKIP:
            return None
        pack: tuple[float | None, str] | None = None
        spice = False
        product = item.get("product") if isinstance(item.get("product"), dict) else None
        if product and product.get("pack_amount") and product.get("pack_unit"):
            pack = to_pricing_base(float(product["pack_amount"]), str(product["pack_unit"]))
        own_pack = bool(pack and pack[0])
        if not pack or not pack[0]:
            pack = None
            cooking, article = self.item_cook_day(item, day), item.get("product_id")
            for entry in self.best_price(name, cooking, product_id=article):
                if entry is None or (cost := package_cost(amounts, key, entry, category)) is None:
                    continue
                pack, spice = to_pricing_base(entry.amount, entry.unit), entry.spice
                if cost[1] == packs:
                    break
        if not pack or not pack[0] or pack[1] not in PACK_LEFTOVER_MIN:
            return None
        pack_amount, pack_unit = float(pack[0]), pack[1]
        need = package_need(amounts, key, pack_amount, pack_unit, spice, category)
        left = packs * pack_amount - need
        if left < PACK_LEFTOVER_MIN[pack_unit] or left < PACK_LEFTOVER_SHARE * pack_amount:
            return None
        if category == LOOSE_CATEGORY and (
            not own_pack or loose_produce(category, packs * pack_amount / need if need else None)
        ):
            # fresh produce is also sold loose: no hint for an estimate's pack or for a bag
            # far bigger than the need
            return None
        left = float(round(left / 10) * 10) if pack_unit in ("g", "ml") else float(int(left))
        return {
            "amount": left,
            "unit": pack_unit,
            "text": pack_text(left, pack_unit),
            "recipes": self._leftover_recipes(item),
            "freeze": pack_shelf(name, category).freeze,
        }

    def _leftover_recipes(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        """Up to PACK_LEFTOVER_RECIPES meals (kind meal) that use the item and are not
        the ones it was bought for."""
        planned = {fold(str(r)) for r in item.get("recipes") or []}
        result: list[dict[str, Any]] = []
        name = str(item.get("name") or "")
        product = str((item.get("product") or {}).get("title") or "")
        hits = self.find_by_ingredients([str(item.get("name") or "")], count=40)
        # favourites first, then as found (most of the recipe is the item); no ready meals
        hits.sort(key=lambda h: not h.get("favorite"))
        for hit in hits:
            recipe = self.recipes.get(hit["id"])
            if (
                recipe is None
                or recipe_kind(recipe) != KIND_MEAL
                or fold(recipe["name"]) in planned
                or READY_MEAL_TAG in self.recipe_tags_folded(recipe)
                or self.is_excluded(recipe)
                or not inventory.can_use(recipe, name, product)
            ):
                continue
            result.append({"id": recipe["id"], "name": recipe["name"]})
            if len(result) >= PACK_LEFTOVER_RECIPES:
                break
        return result

    def _occasion_shopping_list(self, occasion_id: str, replace: bool = True) -> dict[str, Any]:
        """generate_shopping_list() for one occasion ("🛒 Einkaufsliste für den Anlass")."""
        from .occasions import occasion_date, occasion_entries, require_occasion

        occasion = require_occasion(self, occasion_id)
        day = occasion_date(occasion)
        entries, without, dishes = occasion_entries(self, occasion)
        aggregated = aggregate(inventory.with_lines(self, entries)[0], self.pantry)
        if self.shopping_days:
            for item in aggregated:
                item["cook_day"] = day.isoformat()
        own = [i for i in self.shopping if i.get("occasion_id") == occasion["id"]]
        previous = self._last_items(own, aggregated)
        line_of = {id(old): line for line, old in previous.items()}
        self._keep_picks(aggregated, previous)
        self.price_shopping_items(aggregated, day)
        if replace:
            # 1.8.0 ask mode: what was bought and waits for the review goes into the stock
            # before its item goes
            still = {item_line(i): i["summary"] for i in aggregated}
            for old in inventory.waiting(self, own):
                if still.get(line_of[id(old)]) != old.get("summary"):
                    inventory.stock_now(self, old)
            self.shopping = [i for i in self.shopping if i.get("occasion_id") != occasion["id"]]
            changed = self._take_out_occasion(occasion)  # it was part of the week's list
        else:
            changed = []
        new_items, total_price = self._new_plan_items(
            aggregated, previous, day, extra={"occasion_id": occasion["id"]}
        )
        leftovers = self._pack_leftovers(new_items, day)
        self.shopping.extend(new_items)
        for item in changed:
            self._price_shopping_item(item)
        self._changed("shopping")
        return {
            "start_date": day.isoformat(),
            "days": 1,
            "meals": dishes,
            "meals_without_recipe": without,
            "total_price": total_price,
            "items": self._shopping_result_items(new_items),
            "stores": self.stores_summary(),
            "occasion": {"id": occasion["id"], "title": occasion["title"], "date": day.isoformat()},
            "leftovers": leftovers,
        }

    def _take_out_occasion(self, occasion: dict[str, Any]) -> list[dict[str, Any]]:
        """An occasion that joined the week's list gets a list of its own: its amounts go
        out of the open week items (items only it needed are removed). Returns the changed
        items (to be priced again)."""
        from .occasions import occasion_label

        label = occasion_label(occasion)
        changed: list[dict[str, Any]] = []
        for item in list(self.shopping):
            shares = item.get("occasion_amounts")
            if (
                not isinstance(shares, dict)
                or occasion["id"] not in shares
                or item.get("status") == "completed"
            ):
                continue
            share = shares.pop(occasion["id"]) or {}
            if not shares:
                item.pop("occasion_amounts", None)
            recipes = [r for r in item.get("recipes") or [] if r != label]
            if not recipes:
                self.shopping.remove(item)  # only the occasion needed it
                continue
            amounts = {
                unit: round(float(amount) - float(share.get(unit) or 0), 4)
                for unit, amount in (item.get("amounts") or {}).items()
            }
            amounts = {unit: amount for unit, amount in amounts.items() if amount > 1e-6}
            item["recipes"] = recipes
            item["amounts"] = amounts
            rebuilt = aggregate(
                [({"name": item["name"], "amount": a, "unit": u}, "") for u, a in amounts.items()]
                or [({"name": item["name"]}, "")]
            )
            if rebuilt:
                item["summary"] = rebuilt[0]["summary"]
            changed.append(item)
        return changed

    def shopping_clear(self, mode: str = "all") -> int:
        """Empty the shopping list. mode: all | completed | plan (generated items)."""
        before = len(self.shopping)
        if mode == "completed":
            self.shopping = [i for i in self.shopping if i.get("status") != "completed"]
        elif mode == "plan":
            self.shopping = [i for i in self.shopping if i.get("source") != "plan"]
        else:
            self.shopping = []
        removed = before - len(self.shopping)
        cleared = mode not in ("completed",) and bool(self.shopping_stock)
        if cleared:
            self.shopping_stock = []  # the "🏠 Im Vorrat vorhanden" line of that list
        if removed or cleared:
            self._changed("shopping")
        return removed

    def shopping_add(
        self,
        summary: str,
        description: str | None = None,
        status: str = "needs_action",
        store: str | None = None,
        price: float | None = None,
        pack: str | None = None,
        offer_id: str | None = None,
        product_id: str | None = None,
    ) -> dict[str, Any]:
        """Add a manual shopping item.

        store: branch (id, label, store name) to buy it at (a manual store choice).
        price/pack: price of one pack and its size as chosen by the user (e.g. from the
        article search); offer_id: a saved offer (its store, price and pack).
        product_id (1.5): a product of the product database (search across all stores):
        the item is that product (product_id), priced with its offer or regular price at its
        chain (chosen; at the given store's chain its twin), bought at that chain like a
        picked offer, and remembered as picked for the ingredient.
        Without them the price is estimated at the main store (or the given store).
        Spoken amounts become digits ("zwei Liter Milch" -> "2 Liter Milch").
        """
        product = None
        if product_id:
            from .products import require_product

            product = require_product(self, product_id)
        summary = normalize_spoken_quantity(str(summary or "").strip())
        if counted := parse_count_text(summary):
            summary = f"{counted[0]} {counted[1]}"  # "3 × Butter" is "3 Butter" (1.5.1)
        if not summary and product is not None:
            from .products import product_title

            summary = product_title(product)
        parsed = parse_ingredient(summary)
        name = parsed["name"] or summary
        amounts: dict[str, float] = {}
        if parsed["amount"] is not None:
            amount, unit = to_base(parsed["amount"], parsed["unit"])
            if amount:
                amounts[unit] = amount
        item: dict[str, Any] = {
            "uid": uuid.uuid4().hex,
            "summary": summary,
            "status": status,
            "description": description or "",
            "source": "manual",
            "key": ingredient_key(name),
            "category": guess_category(name),
            "name": name,
            "amounts": amounts,
        }
        offer = self._picked_offer(offer_id) if offer_id else None
        branch = self.resolve_branch(store) if store else None
        retailer = branch.get("retailer") if branch else None
        if store and branch is None:
            if self.store_split_active:
                raise _error("branch_not_found", branch=store)
            retailer = self.require_retailer(store)  # no branches: that retailer's prices
        if product is not None:
            self._product_key(item, product)
        self.last_add_merged = False
        if self.shopping_stock:
            # "trotzdem kaufen": it is on the list now, not in the in-stock line (1.5.1); of
            # two articles with the same name (1.11) the one that is meant
            rows = [i for i in self.shopping_stock if i.get("key") == item["key"]]
            if len(rows) > 1:
                own = [i for i in rows if product and i.get("product_id") == product["id"]]
                rows = (own or [i for i in rows if i.get("summary") == item["summary"]] or rows)[:1]
            self.shopping_stock = [i for i in self.shopping_stock if all(i is not r for r in rows)]
        if status != "completed" and not description and price is None and not pack:
            # 1.5.1: the same article again is one more of it, not a second row
            target = self._same_article(item, product, offer_id, branch if store else None)
            if target is not None:
                self.last_add_merged = True
                self.remember_article(item["summary"], item["key"], target.get("retailer"))
                return self._add_to_item(target, amounts)
        if product is not None:
            if offer is None and price is None and not pack:
                return self._add_product_item(item, product, store, branch, retailer)
            item["product_id"] = product["id"]
            if offer is None and not store:
                # an own price of the product: at its chain
                branch = self._product_branch(product, None)
                retailer = product["retailer"]
        if offer is not None and not store:
            # the branch the offer was found for (main branch first), also a further branch
            # of a chain ("Lidl Arbeit" for an offer found only at the work postcode)
            retailer = self.offer_retailer(offer)
            branch = next(
                (
                    b
                    for b in self.selected_branches()
                    if b.get("retailer") == retailer
                    and b.get("id")
                    and ("branches" not in offer or b["id"] in offer["branches"])
                ),
                None,
            )
        chosen = self._chosen_pick(name, price, pack, offer, retailer, amounts)
        if chosen is not None:
            chosen["retailer"] = retailer or self.main_retailer
            item["chosen"] = chosen
        if offer is not None:
            # the product of the picked offer (a live leaflet offer is stored now) is
            # remembered for this ingredient (product database, 1.5)
            from .products import PICK_PICKED, product_for_offer, record_pick

            product_id = product_for_offer(self, offer, item["key"])
            if product_id is not None:
                if chosen is not None:
                    chosen["product_id"] = product_id
                record_pick(self, item["key"], product_id, PICK_PICKED)
        if branch is not None and (store or branch["id"] != self.main_branch):
            # an offer of the main store is no store choice: the item stays automatic
            item["store_override"] = branch["id"]
            if not store and chosen is not None:
                chosen["pins_store"] = True  # until the offer ends (see assign_stores)
        if product is not None and offer is None:
            from .products import PICK_PICKED, record_pick

            if chosen is not None and chosen.get("retailer") == product["retailer"]:
                chosen["product_id"] = product["id"]
            record_pick(self, item["key"], product["id"], PICK_PICKED)
        return self._append_item(item, retailer, branch)

    def _same_article(
        self,
        item: dict[str, Any],
        product: dict[str, Any] | None,
        offer_id: str | None,
        branch: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """The open article added by hand that a new one is the same as (1.5.1): the same
        product (product_id), the same offer, else the same ingredient under the same name;
        with a store only an item bought there. Items of the plan are never merged (the
        next list would drop what was added)."""
        name = fold(str(item.get("name") or ""))
        for other in self.shopping:
            if (
                other.get("status") == "completed"
                or other.get("source") != "manual"
                or other.get("occasion_id")
                or "amounts" not in other
            ):
                continue
            chosen = other.get("chosen") if isinstance(other.get("chosen"), dict) else {}
            if product is not None:
                if product["id"] not in (other.get("product_id"), chosen.get("product_id")):
                    continue
            elif offer_id:
                if chosen.get("offer_id") != offer_id:
                    continue
            elif (
                other.get("key") != item.get("key")
                or fold(self._item_name(other)) != name
                or not self._same_form(other, item.get("amounts") or {})
            ):
                continue
            if branch is not None and branch.get("id") not in (
                other.get("store_override"),
                other.get("branch_id"),
            ):
                continue
            return other
        return None

    @staticmethod
    def _same_form(item: dict[str, Any], amounts: dict[str, float]) -> bool:
        """Whether a further amount adds to an article added by hand: counts to counts
        ("Butter", "2 Butter"), a weight to the same kind of weight ("500 g" and "1 kg").
        "Kaffee" and "500 g Kaffee" stay two rows."""
        old = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
        plain = not amounts or set(amounts) <= COUNT_UNITS
        if not old or set(old) <= COUNT_UNITS:
            return plain
        if user_count(item) is not None:
            return amounts == old  # "2 × 500 g Hackfleisch" and one more of it
        return not plain and len(amounts) == 1 and set(amounts) == set(old)

    def _add_to_item(self, item: dict[str, Any], amounts: dict[str, float]) -> dict[str, Any]:
        """One more of an article that is on the list already: weights add up ("500 g
        Hackfleisch" twice is 1 kg), everything else counts ("Butter" twice is 2)."""
        old = item.get("amounts") if isinstance(item.get("amounts"), dict) else {}
        plain = not amounts or set(amounts) <= COUNT_UNITS
        if (
            not plain
            and len(amounts) == 1
            and set(amounts) == set(old)
            and user_count(item) is None
        ):
            unit = next(iter(amounts))
            total = old[unit] + amounts[unit]
            item["amounts"] = {unit: total}
            item["summary"] = f"{format_amount(total, unit)} {self._item_name(item)}"
            self._reprice_after_change(item)
            return item
        more = max(1, int(sum(amounts.values()) + 0.999)) if amounts and plain else 1
        return self.shopping_set_count(item["uid"], item_count(item) + more)

    def shopping_set_count(self, uid: str, count: int | None) -> dict[str, Any]:
        """Set how many of a shopping item are bought (1.5.1, the − / + of the row); the
        price follows (count × pack price). An article added by hand without a weight
        becomes "3 Butter"; other items keep what the recipes need and get the count
        ("count", with "count_base": the packs needed now). None / 0: the packs the
        amounts need again. Errors shopping_item_not_found."""
        item = next((i for i in self.shopping if i.get("uid") == uid), None)
        if item is None:
            raise _error("shopping_item_not_found")
        amounts = item.get("amounts") if isinstance(item.get("amounts"), dict) else None
        wanted = min(MAX_COUNT, max(0, int(count or 0)))
        plain = (
            amounts is not None
            and item.get("source") != "plan"
            and len(amounts) <= 1
            and set(amounts) <= COUNT_UNITS
        )
        if plain and amounts is not None:
            unit = next(iter(amounts), "")
            wanted = wanted or 1
            name = self._item_name(item)
            item.pop("count", None)
            item.pop("count_base", None)
            if unit or wanted > 1:
                item["amounts"] = {unit: float(wanted)}
                item["summary"] = f"{format_amount(wanted, unit)} {name}"
            else:
                item["amounts"], item["summary"] = {}, name
        else:
            had = user_count(item)
            base = item.get("count_base") if had and isinstance(item.get("count_base"), int) else 0
            if not base:
                bare = {k: v for k, v in item.items() if k != "count"}
                base = natural_count(bare, item_pack(item))
            if not wanted or wanted == base:
                item.pop("count", None)
                item.pop("count_base", None)
            else:
                item["count"], item["count_base"] = wanted, base
        self._reprice_after_change(item)
        return item

    def shopping_view(self, item: dict[str, Any]) -> dict[str, Any]:
        """A shopping item for the panel: with its quantity ("qty", quantity.quantity())."""
        return {**item, "qty": quantity(item)}

    def _append_item(
        self,
        item: dict[str, Any],
        retailer: str | None,
        branch: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Price, remember and append a new manual item (shopping_add())."""
        self._price_shopping_item(item, retailer, branch["id"] if branch else None)
        self.remember_article(item["summary"], item["key"], item.get("retailer") or retailer)
        self.shopping.append(item)
        if self.trip_depends_on_items():
            # an own store choice or one more offer there: other offers of that store may
            # now be worth the trip
            self._reassign_open_items()
        self._changed("shopping")
        return item

    def _product_key(self, item: dict[str, Any], product: dict[str, Any]) -> None:
        """The ingredient of an item that is a product of the product database: its own key
        when the product has it, else the product's ingredient its name names ("Bergland
        Butter" is "butter"), else the product's first ingredient when the item is named
        like the product."""
        from .offers import offer_matches
        from .products import product_title

        keys = [str(k) for k in product.get("keys") or [] if k]
        if not keys or item["key"] in keys:
            return
        name = str(item.get("name") or "")
        key = next((k for k in keys if offer_matches(name, k)), None)
        if key is None and fold(name) in (fold(product_title(product)), fold(product["name"])):
            key = keys[0]
        if key is not None:
            item["key"] = key
            if product.get("category"):
                item["category"] = product["category"]

    def _product_chosen(
        self,
        product: dict[str, Any],
        branch_id: str | None,
    ) -> dict[str, Any] | None:
        """The price picked with a product (chosen): its running offer (a copy, so the store
        choice ends with the offer like a picked offer) or its regular price; None without a
        price per pack."""
        from .products import offer_here, product_entry, product_title

        here = offer_here(self, product, branch_id)
        entry = product_entry(product, self.today(), None, here)
        if entry is None:
            return None
        chosen: dict[str, Any] = {
            "name": product_title(product),
            "price": round(entry.price, 2),
            "amount": entry.amount,
            "unit": entry.unit,
            "retailer": product["retailer"],
            "product_id": product["id"],
        }
        if entry.offer:
            offer = {
                **entry.offer,
                "store_id": product["retailer"],
                "image": product.get("image"),
                "brand": product.get("brand") or "",
            }
            chosen["offer_id"] = offer.get("id")
            chosen["offer"] = {k: offer.get(k) for k in _OFFER_COPY_FIELDS}
        return chosen

    def _product_branch(
        self, product: dict[str, Any], branch: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """The branch a product is bought at: the given branch of its chain, else the first
        selected branch of its chain its offer applies to (main branch first)."""
        if branch is not None and branch.get("retailer") == product["retailer"]:
            return branch
        offer = product.get("offer") or {}
        from .catalog import _branch_ids, _branch_index

        allowed = None
        if offer.get("zip_codes") or offer.get("branch_ids"):
            allowed = set(
                _branch_ids(
                    {
                        "retailer": product["retailer"],
                        "zip_codes": offer.get("zip_codes"),
                        "branch_ids": offer.get("branch_ids"),
                    },
                    _branch_index(self)[0],
                )
            )
        candidates = [
            b
            for b in self.selected_branches()
            if b.get("retailer") == product["retailer"] and b.get("id")
        ]
        return next(
            (b for b in candidates if allowed is None or not allowed or b["id"] in allowed),
            None,
        )

    def _add_product_item(
        self,
        item: dict[str, Any],
        product: dict[str, Any],
        store: str | None,
        branch: dict[str, Any] | None,
        retailer: str | None,
    ) -> dict[str, Any]:
        """shopping_add() of a product (product_id) without an own price or offer."""
        from .products import PICK_PICKED, _at_retailer, _store_of, record_pick

        item["product_id"] = product["id"]
        self._product_key(item, product)
        record_pick(self, item["key"], product["id"], PICK_PICKED)
        if store:
            # the user's store: the product there (a branded product's twin at another
            # chain; else the item keeps the price of its product, 1.11)
            if retailer and retailer != product["retailer"]:
                db = _store_of(self)
                twin = _at_retailer(db, product["id"], retailer) if db is not None else None
                if twin is None:
                    if branch is not None:
                        item["store_override"] = branch["id"]
                    return self._append_item(item, retailer, branch)
                product = twin
            chosen = self._product_chosen(product, branch.get("id") if branch else None)
            if chosen is not None:
                item["chosen"] = chosen
            if branch is not None:
                item["store_override"] = branch["id"]
            return self._append_item(item, product["retailer"], branch)
        # like a picked offer: bought at the product's chain (the main branch stays
        # automatic), until its offer ends
        target = self._product_branch(product, None)
        chosen = self._product_chosen(product, target.get("id") if target else None)
        if chosen is not None:
            item["chosen"] = chosen
        if target is not None and target["id"] != self.main_branch:
            item["store_override"] = target["id"]
            if chosen is not None:
                chosen["pins_store"] = True
        return self._append_item(item, product["retailer"], target)

    def shopping_set_product(
        self, uid: str, product_id: str | None, remember: str = REMEMBER_NONE
    ) -> dict[str, Any]:
        """ "Produkt wechseln": buy a shopping item as this product of the product database.

        The item becomes the product (product_id; also when the list is created again),
        priced with its offer or regular price (chosen). With a store split the item moves to
        the product's chain when it is bought elsewhere (store_override; the same chain keeps
        the item's branch). remember: none | pick (counts as picked for the ingredient) |
        favorite (⭐ for the ingredient – binds the store from now on). product_id None / ""
        lets the list choose the product again. Errors shopping_item_not_found,
        product_not_found, invalid_remember.
        """
        from .products import PICK_PICKED, record_pick, require_product, set_favorite

        if remember not in REMEMBER_MODES:
            raise _error("invalid_remember", remember=remember)
        item = next((i for i in self.shopping if i.get("uid") == uid), None)
        if item is None:
            raise _error("shopping_item_not_found")
        chosen = item.get("chosen") if isinstance(item.get("chosen"), dict) else None
        if not product_id:
            # the store came with the product (its chain): automatic again, like the product
            from .products import _store_of

            db = _store_of(self)
            old = db.get(item.get("product_id")) if db is not None else None
            chains = {(old or {}).get("retailer"), (chosen or {}).get("retailer")} - {None}
            override = self.get_branch(item.get("store_override"))
            if override is not None and override.get("retailer") in chains:
                item.pop("store_override", None)
            item.pop("product_id", None)
            item.pop("product_picked", None)
            if item.get("article"):
                item["product_id"] = item["article"]  # the recipe's article again (1.11)
            if chosen is not None and chosen.get("product_id"):
                item.pop("chosen", None)
            self._reprice_after_change(item)
            return item
        product = require_product(self, product_id)
        if not item.get("key"):
            item["key"] = ingredient_key(self._item_name(item))
        key = str(item["key"])
        item["product_id"] = product["id"]
        item["product_picked"] = True  # also on the next list (1.11)
        current = self.get_branch(item.get("branch_id")) if item.get("branch_id") else None
        branch = self._product_branch(product, current)
        new_chosen = self._product_chosen(product, branch.get("id") if branch else None)
        if new_chosen is not None:
            item["chosen"] = new_chosen
        else:
            item.pop("chosen", None)
        if (
            self.store_split_active
            and branch is not None
            and (current is None or current.get("id") != branch["id"])
        ):
            item["store_override"] = branch["id"]  # the user's choice of this product
        if remember == REMEMBER_FAVORITE:
            set_favorite(self, product["id"], key)
        elif remember == REMEMBER_PICK:
            record_pick(self, key, product["id"], PICK_PICKED)
        self._reprice_after_change(item)
        return item

    def _reprice_after_change(self, item: dict[str, Any]) -> None:
        """Store, price, product and description of an item after its product changed."""
        item.pop("leftover", None)  # another pack (1.5.1)
        if item.get("status") != "completed" and self.trip_depends_on_items():
            self._reassign_open_items()
        else:
            chosen = item.get("chosen") if isinstance(item.get("chosen"), dict) else {}
            self._price_shopping_item(item, chosen.get("retailer"))
        self._changed("shopping")

    def _price_shopping_item(
        self, item: dict[str, Any], retailer: str | None = None, branch_id: str | None = None
    ) -> None:
        """Store, price and description of one item (store split, else that retailer).

        Without a store split a picked price counts at its retailer (e.g. the main store's
        500 g pack from the article search while "Aus" is set), as in _reassign_open_items().
        """
        if not self.assign_stores([item]):
            if retailer is None and isinstance(item.get("chosen"), dict):
                retailer = item["chosen"].get("retailer")
            cost = self.price_at(item, retailer, branch_id)
            item["price"] = cost["price"] if cost else None
            item["packs"] = cost["packs"] if cost else None
            item["offer"] = cost["offer"] if cost else None
            self.attach_products([item], None, {id(item): cost})
        self.update_shopping_description(item)

    def _picked_offer(self, offer_id: str) -> dict[str, Any] | None:
        """A saved offer, an offer of the offer catalog (all offers of the saved stores) or
        a leaflet offer of the live article search (still in its cache)."""
        offer = next((o for o in self.offers if o.get("id") == offer_id), None)
        if offer is not None:
            return offer
        if (found := self.catalog_offer(offer_id)) is not None:
            return found
        for _, results in self._live_cache.values():
            for found in results:
                if found.get("id") == offer_id and found.get("source") == "marktguru":
                    return found
        _LOGGER.debug("Offer %s not found (not saved?)", offer_id)
        return None

    def catalog_offer(self, offer_id: str) -> dict[str, Any] | None:
        """A current offer of the catalog as a copy with "branches" (the selected branches
        it applies to), e.g. picked in "Alle Angebote meiner Läden"."""
        from .catalog import offer_branches  # avoid an import cycle

        offer = self.catalog.get_offer(offer_id, self.today())
        if offer is None:
            return None
        return {**offer, "branches": offer_branches(self, offer)}

    def _chosen_pick(
        self,
        name: str,
        price: float | None,
        pack: str | None,
        offer: dict[str, Any] | None,
        retailer: str | None = None,
        amounts: dict[str, float] | None = None,
    ) -> dict[str, Any] | None:
        """The price/pack the user picked ({name, price, amount, unit, offer_id[, offer]}).

        A pack without price is priced by the unit price of the store (or the estimate). A
        price without pack is the price of the store's usual pack of the product (else of
        the amount on the list). A picked offer only counts while it is valid.
        """
        if price is None and not pack and offer is None:
            return None
        size = parse_pack_text(pack) if pack else None
        if size is None and offer is not None:
            size = offer_pack(offer)
        if price is None and offer is not None:
            price = offer.get("price")
        if price is None:
            entry = self.regular_book(retailer).lookup(name)
            if entry is None:
                return None
            per = unit_price(entry)
            if (
                size is not None
                and per is not None
                and (per[1] == size[1] or {per[1], size[1]} <= {"g", "ml"})
            ):
                price = per[0] * size[0]  # e.g. a 500-g pack at the price of 250 g
            if price is None:
                price, size = entry.price, (entry.amount, entry.unit)
        if size is None:
            # e.g. an offer said by voice: the usual pack, never "1 Stück" of 500 g mince
            if (regular := self.regular_book(retailer).lookup(name)) is not None:
                size = (regular.amount, regular.unit)
            elif amounts and len(amounts) == 1:
                unit, amount = next(iter(amounts.items()))
                if unit in ("g", "ml") or unit in COUNT_UNITS:
                    size = (amount, "Stück" if unit in COUNT_UNITS else unit)
        try:
            value = round(float(price), 2)
        except (TypeError, ValueError) as err:
            raise _error("invalid_price", price=price) from err
        if value < 0:
            raise _error("invalid_price", price=price)
        chosen: dict[str, Any] = {
            "name": name,
            "price": value,
            "amount": size[0] if size else 1,
            "unit": size[1] if size else "Stück",
        }
        if offer is not None:
            chosen["offer_id"] = offer.get("id")
            if not any(o is offer for o in self.offers):
                # a live leaflet offer (not saved): keep what is needed while it is valid
                chosen["offer"] = {k: offer.get(k) for k in _OFFER_COPY_FIELDS}
        return chosen

    def shopping_update(
        self,
        uid: str,
        summary: str | None = None,
        status: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Update a shopping item.

        A changed text is parsed again ("Butter" -> "2 Butter": amount, price, store).
        """
        for item in self.shopping:
            if item["uid"] == uid:
                renamed = summary is not None and summary.strip() != item.get("summary")
                bought = status == "completed" and item.get("status") != "completed"
                reopened = status == "needs_action" and item.get("status") == "completed"
                if summary is not None:
                    item["summary"] = summary
                if status is not None:
                    item["status"] = status
                if bought:
                    self._product_bought(item)
                    inventory.bought(self, item)  # 1.5.1: into the stock
                elif reopened:
                    inventory.unbought(self, item)
                if description is not None:
                    item["description"] = description
                if renamed and "amounts" in item:
                    self._reparse_shopping_item(item)
                self._changed("shopping")
                return item
        raise _error("shopping_item_not_found")

    def _product_bought(self, item: dict[str, Any]) -> None:
        """A ticked-off item: its product counts as bought for the ingredient (1.5)."""
        from .products import PICK_BOUGHT, product_for_item, record_pick

        product_id = product_for_item(self, item)
        if product_id is not None and item.get("key"):
            record_pick(self, str(item["key"]), product_id, PICK_BOUGHT)

    def _reparse_shopping_item(self, item: dict[str, Any]) -> None:
        """Amount, product and price after the text of an item (1.3 item) was changed."""
        item.pop("leftover", None)  # other amounts (1.5.1)
        parsed = parse_ingredient(normalize_spoken_quantity(item["summary"]))
        amounts: dict[str, float] = {}
        if parsed["amount"] is not None:
            amount, unit = to_base(parsed["amount"], parsed["unit"])
            if amount:
                amounts[unit] = amount
        if item.get("source") == "plan" and not amounts:
            return  # e.g. "Spaghetti (500 g + 1 Pck.)": keep the planned amounts
        item["amounts"] = amounts
        name = parsed["name"] or item["summary"]
        key = ingredient_key(name)
        if item.get("source") != "plan" and key and key != item.get("key"):
            item.update({"name": name, "key": key, "category": guess_category(name)})
            item.pop("chosen", None)  # the picked price was for another product
            item.pop("product_id", None)  # and so was the picked product (1.5)
        chosen = item.get("chosen") or {}
        self._price_shopping_item(item, chosen.get("retailer"))

    def shopping_delete(self, uids: list[str]) -> None:
        """Delete shopping items."""
        remove = set(uids)
        removed = [i for i in self.shopping if i["uid"] in remove]
        self.shopping = [i for i in self.shopping if i["uid"] not in remove]
        if self.trip_depends_on_items() and any(
            i.get("branch_id") not in (None, self.main_branch) and i.get("status") != "completed"
            for i in removed
        ):
            self._reassign_open_items()  # one store less on the list: is the trip still worth it?
        self._changed("shopping")

    def shopping_move(self, uid: str, previous_uid: str | None) -> None:
        """Re-order shopping items."""
        item = next((i for i in self.shopping if i["uid"] == uid), None)
        if item is None:
            raise _error("shopping_item_not_found")
        self.shopping.remove(item)
        if previous_uid is None:
            self.shopping.insert(0, item)
        else:
            index = next((n for n, i in enumerate(self.shopping) if i["uid"] == previous_uid), None)
            if index is None:
                self.shopping.append(item)
            else:
                self.shopping.insert(index + 1, item)
        self._changed("shopping")

    # ------------------------------------------------------------------
    # Backup / sharing
    # ------------------------------------------------------------------

    _EXPORT_FIELDS = (
        "name",
        "servings",
        "prep_time",
        "cook_time",
        "total_time",
        "tags",
        "ingredients",
        "steps",
        "notes",
        "source_url",
        "image",
        "favorite",
        "rating",
        # 1.5.1: the kind and who chose it (an import keeps the user's choice)
        "kind",
        "kind_source",
    )

    def export_recipes(self, recipe_ids: list[str] | None = None) -> list[dict[str, Any]]:
        """Recipes in a portable format."""
        recipes = [r for r in self.recipes.values() if recipe_ids is None or r["id"] in recipe_ids]
        recipes.sort(key=lambda r: fold(r["name"]))
        exported = []
        for recipe in recipes:
            data = {k: recipe.get(k) for k in self._EXPORT_FIELDS}
            if base := recipe.get("variant_of"):
                # 1.9.0: the dish a variant comes from, by its name (ids are new on an import)
                data["variant_of"] = (self.recipes.get(base) or {}).get("name") or base
            if recipe.get("fixed_v"):
                data["fixed_v"] = recipe["fixed_v"]  # 1.11.0: nothing to repair after an import
            exported.append(data)
        return exported

    def import_recipes(
        self, recipes: list[dict[str, Any]], overwrite: bool = False
    ) -> dict[str, list[str]]:
        """Import recipes (e.g. from export_recipes). Existing names are skipped or updated."""
        result: dict[str, list[str]] = {"added": [], "updated": [], "skipped": []}
        variants: list[tuple[dict[str, Any], str]] = []
        for data in recipes:
            if not isinstance(data, dict) or not str(data.get("name") or "").strip():
                continue
            base = data.get("variant_of")
            base = base.strip() if isinstance(base, str) else ""
            looked = data.get("fixed_v") == FIXED_VERSION
            data = {k: v for k, v in data.items() if k in self._EXPORT_FIELDS}
            existing = self.get_recipe_by_name(str(data["name"]))
            if existing and not overwrite:
                result["skipped"].append(existing["name"])
                continue
            if existing:
                recipe = self._build_recipe(data, existing)
                result["updated"].append(recipe["name"])
            else:
                recipe = self._build_recipe(data)
                result["added"].append(recipe["name"])
            if looked:
                recipe["fixed_v"] = FIXED_VERSION
            else:  # a file of an older version: looked at again
                for field in ("fixed_v", "fixed"):
                    recipe.pop(field, None)
            self.recipes[recipe["id"]] = recipe
            if base:
                variants.append((recipe, base))
        for recipe, base in variants:
            # the dish it comes from may stand further down in the file, or not be there at all
            found = self.get_recipe_by_name(base)
            if found is None or found["id"] != recipe["id"]:
                recipe["variant_of"] = found["id"] if found else base
        if result["added"] or result["updated"]:
            self.repair_article_recipes()
            self._changed("recipes_imported")
        return result

    def shopping_overview(self, store: str | None = None) -> dict[str, Any]:
        """Open shopping items grouped by aisle (and by store with an active split).

        store: also return "selection" – the open items of that store (None while the
        split is inactive).
        """
        groups: dict[str, list[str]] = {}
        done = 0
        total = 0.0
        priced = 0
        offers = []
        for item in self.shopping:
            if item.get("status") == "completed":
                done += 1
                continue
            # 1.5.1: with the count ("2 × Spaghetti 500 g")
            groups.setdefault(item.get("category") or "Sonstiges", []).append(quantity_text(item))
            if item.get("price") is not None:
                total += item["price"]
                priced += 1
            if item.get("offer"):
                offers.append({"item": item["summary"], **item["offer"]})
        ordered = dict(sorted(groups.items(), key=lambda g: category_rank(g[0])))
        result: dict[str, Any] = {
            "open": sum(len(v) for v in ordered.values()),
            "completed": done,
            "groups": ordered,
            "estimated_total": round(total, 2),
            "priced_items": priced,
            "offers": offers,
            "split_active": self.store_split_active,
            "stores": self.stores_summary(),
        }
        if store:
            result["selection"] = self.store_selection(store) if self.store_split_active else None
        return result

    # ------------------------------------------------------------------
    # Export for the panel / websocket
    # ------------------------------------------------------------------

    def export(self) -> dict[str, Any]:
        """All data for the frontend panel."""
        from .ai import ai_panel
        from .drinks import alcohol_allowed
        from .occasions import occasion_meta, occasions_export
        from .season import recipe_season_export, season_aware, season_info

        return {
            "recipes": sorted(self.recipes.values(), key=lambda r: fold(r["name"])),
            # 1.9.0: recipes on trial (planned ones need them, no list shows them) and the
            # eaten ones to ask about ("Ins Rezeptbuch? 👍 / 👎")
            "trial_recipes": sorted(self.trial_recipes.values(), key=lambda r: fold(r["name"])),
            "trial_questions": self.trial_questions(),
            # 1.11.0 "Neue Rezepte prüfen": what waits for approval and what was corrected
            "review": self.review_export(),
            "plan": self.plan,
            # 1.5.1: every item with its quantity ("qty": 2 × Spaghetti 500 g)
            "shopping": [self.shopping_view(i) for i in self.shopping],
            # 1.5.1: the stock at home and what the shopping list left out because of it
            "inventory": inventory.view(self),
            "shopping_stock": self.shopping_stock,
            # 1.5.1 "Ganze Packungen nutzen": per planned meal what it uses up, what it
            # should use whole and what is left ({"<date>|<meal>": {uses, whole, rests}})
            "whole_packs": packs.enabled(self),
            "pack_hints": packs.plan_hints(self, self.today() - timedelta(days=7), 35),
            # 1.9.0: "Gestern gekocht?", the cooked portions in the stock no meal has
            # reserved and the rest kitchen's hints ({"<date>|<meal>": [texts]})
            "cooked_questions": leftovers.questions(self),
            "portions": leftovers.plannable(self),
            "kitchen_hints": leftovers.plan_hints(self, self.today(), 28),
            "meals": [
                {
                    "id": meal,
                    "label": MEAL_LABELS[meal],
                    "time": self.meal_time(meal).strftime("%H:%M"),
                }
                for meal in self.enabled_meals
            ],
            "all_meals": [
                {
                    "id": meal,
                    "label": MEAL_LABELS[meal],
                    "time": self.meal_time(meal).strftime("%H:%M"),
                }
                for meal in ALL_MEALS
            ],
            "default_meal": self.default_meal,
            "default_servings": self.default_servings,
            "pantry": self.pantry,
            "excluded": self.excluded,
            "today": self.today().isoformat(),
            "economy": self.economy_export(),
            **self.branches_export(),
            "store_split": self.split_settings(),
            "shopping_stores": self.stores_summary(),
            # "immer hier kaufen": product key -> retailer (store picker of the panel)
            "store_preferences": dict(self.store_preferences),
            # ... at a further branch of the chain ("Lidl Arbeit"): product key -> branch id
            "store_preference_branches": dict(self.store_preference_branches),
            "offers": self.offers_view("all", limit=300),
            "recipe_costs": {
                rid: self.recipe_cost(recipe)["per_serving"]
                for rid, recipe in {**self.trial_recipes, **self.recipes}.items()
            },
            # 1.11.0: the recipes whose costs hold a rough estimate ("grob ≈ 3,20 €")
            "recipe_rough": [
                rid
                for rid, recipe in {**self.trial_recipes, **self.recipes}.items()
                if self.recipe_cost(recipe)["rough"]
            ],
            # the product database (1.5): counts only, the products come page by page
            # (websocket essensplaner/products)
            "products": product_counts(self),
            # occasions (1.5) from 30 days back with items, costs and labels; templates,
            # courses and whether drink suggestions may have alcohol
            "occasions": occasions_export(self),
            "occasion_meta": {**occasion_meta(), "alcohol": alcohol_allowed(self)},
            # the season (1.5): what is in season today, the times of the year and the
            # recipes that fit (🍂 badges; recipes without a season are left out)
            "season": {**season_info(self.today()), "season_aware": season_aware(self)},
            "recipe_season": recipe_season_export(self),
            # the AI buttons of the panel (1.5): which features are switched on and whether
            # the AI is reachable – no entity settings, prompts or answers
            "ai": ai_panel(self.hass, self),
            # recipe kinds (1.5.1): [{id, label, emoji}] for the filters and the editor
            "kinds": kinds_view(),
            "leftover_max_days": LEFTOVER_MAX_DAYS,
            # the profile (1.5.1): the options and the recipes that do not fit it (badges
            # in the recipes tab, the filter "Passt zu mir"): {recipe id: [German badges]}
            "profile": self.profile.export(),
            "recipe_profile": {
                rid: conflicts
                for rid, recipe in self.recipes.items()
                if (conflicts := profile_conflicts(recipe, self.profile))
            },
            # what somebody at the table likes (people.py): {recipe id: ["⭐ Lieblingsessen
            # von Sam", "😋 Alex liebt Italienisch"]} – empty without personal tastes
            "recipe_likes": self.recipe_likes(),
        }


def leftover_title(day: date, src_day: date, src_meal: str, dish: str) -> str:
    """'🍲 Reste von Dienstag (Lasagne)' ('🍲 Reste vom Mittagessen (Lasagne)' the same
    day; without a dish only '🍲 Reste von Dienstag')."""
    if src_day == day:
        when = f"vom {MEAL_LABELS.get(src_meal, src_meal)}"
    else:
        when = f"von {WEEKDAY_NAMES[src_day.weekday()]}"
    text = f"{LEFTOVER_EMOJI} Reste {when}"
    return f"{text} ({dish})" if dish else text


def _load_starter_recipes() -> list[dict[str, Any]]:
    path = Path(__file__).parent / "starter_recipes.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        _LOGGER.warning("Could not load starter recipes: %s", err)
        return []
