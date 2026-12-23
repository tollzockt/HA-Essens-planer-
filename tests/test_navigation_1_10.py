"""The navigation of 1.10: five destinations around the same views, the one of 1.9 stays.

The panel has no build step and no JavaScript tests in CI, so these tests read its source;
the behaviour itself was checked in a browser (dev/harness) and in a real Home Assistant.
"""

from __future__ import annotations

from pathlib import Path
import re

FRONTEND = Path(__file__).parent.parent / "custom_components" / "essensplaner" / "frontend"
PANEL = (FRONTEND / "essensplaner-panel.js").read_text("utf-8")


def _method(name: str) -> str:
    """The source of a method of the panel."""
    found = re.search(rf"^  (?:async )?{name}\([^\n]*\) \{{\n.*?^  \}}$", PANEL, re.M | re.S)
    assert found, name
    return found.group(0)


def _block(start: str) -> str:
    """A top level constant up to its closing line."""
    return PANEL[PANEL.index(start) :].split("\n};\n")[0].split("\n];\n")[0]


def test_five_destinations_and_their_segments() -> None:
    nav = re.findall(r'^  \["(\w+)", "(\w+)"\],$', _block("const NAV = ["), re.M)
    assert nav == [
        ("plan", "Plan"),
        ("recipes", "Rezepte"),
        ("shopping", "Einkauf"),
        ("offers", "Angebote"),
        ("profile", "Profil"),
    ]
    segments = _block("const NAV_SEGS = {")
    assert re.findall(r'\["(\w+)", "[^"]+"\]', segments) == [
        "list",
        "stock",
        "receipts",
        "offers",
        "leaflets",
        "products",
        "stores",
    ]
    icons = _block("const ICONS = {")
    assert all(re.search(rf"^  {dest}: '", icons, re.M) for dest, _ in nav)


def test_the_device_chooses_and_the_old_navigation_stays() -> None:
    """ "nav" is remembered per device; the header of 1.9 is drawn unless it is "new"."""
    assert 'this._nav = this._pref("nav", "new") === "old" ? "old" : "new";' in PANEL
    shell = _method("_renderShell")
    assert 'this.toggleAttribute("newnav", isNew)' in shell
    old = re.findall(r'<button class="tab" data-tab="(\w+)"', shell)
    assert old == ["plan", "recipes", "shopping", "products", "offers", "stores"]
    assert 'class="icon gear"' in shell or "gear" in shell
    # the choice is a page of the settings, for everybody
    assert re.search(r'\["System & Hilfe", \[[^\]]*"nav"', PANEL)
    assert '["Hilfe", ["nav", "about"]]' in _method("_settingsGroups")
    assert 'page === "nav"' in _method("_settingsAllowed")
    assert 'data-snav="${mode}"' in PANEL


def test_every_action_of_the_new_navigation_exists() -> None:
    """Header, "⋯" menus and filter sheets only run actions _action knows."""
    known = set(re.findall(r'^      case "([\w-]+)":', _method("_action"), re.M))
    used: set[str] = set()
    for name in ("_navActions", "_navMenuRows"):
        used |= set(re.findall(r'action: "([\w-]+)"', _method(name)))
    used |= set(re.findall(r'chip\([^,]+, "([\w-]+)"', _method("_filterGroups")))
    for name in ("_planPageHtml", "_recipesPageHtml", "_recipeToggles", "_navHelloHtml"):
        used |= set(re.findall(r'data-action="([\w-]+)"', _method(name)))
    used |= {"nav-filter", "filter-off", "budget-open", "nav-day"}
    assert len(used) > 25
    assert used <= known, used - known


def test_receipts_move_to_the_shopping_page() -> None:
    shown = _method("_receiptsShown")
    assert 'this._shopView === "receipts"' in shown
    assert 'this._tab === "stores"' in shown
    assert 'this._navGo("shopping", "receipts")' in _method("_goTab")


def test_unsaved_settings_are_asked_about_before_leaving_the_profile() -> None:
    for name in ("_navGo", "_goTab"):
        assert "this._profileLeave(" in _method(name)
    assert "this._settingsLeave(" in _method("_profileLeave")


def test_bars_respect_the_insets_of_home_assistant() -> None:
    """The Android app reports the gesture bar as a variable of Home Assistant, not
    through env() – every bar of the panel uses the panel's own variables for both."""
    assert "--ep-safe-bottom: var(--safe-area-inset-bottom, env(safe-area-inset-bottom" in PANEL
    assert "--ep-safe-top: var(--safe-area-inset-top, env(safe-area-inset-top" in PANEL
    assert PANEL.count("env(safe-area-inset-") == 2
    bar = re.search(r"\.nbar, \.nhead\.sub \.nbar \{[^}]*position: fixed[^}]*\}", PANEL)
    assert bar and "var(--ep-safe-bottom)" in bar.group(0)


def test_new_styles_do_not_touch_the_old_navigation() -> None:
    """Class names that 1.9 used already appear in the new block only below a new parent."""
    start = PANEL.index("/* 1.10: the new navigation – :host([newnav]) */")
    css = re.sub(r"/\*.*?\*/", "", PANEL[start : PANEL.index("\n`;\n", start)], flags=re.S)
    own = (
        r"n\w+|w(?:bar|nav|strip|info|planned|budget|season|box)|sday|doneclr|fgrp|fchips|inl|sheet"
    )
    for rule in re.findall(r"(?:^|[{}])\s*([^{}@]+?)\s*\{", css):
        if rule.startswith(("from", "to")):
            continue
        for selector in re.split(r",(?![^(]*\))", rule):
            assert (
                "[newnav]" in selector
                or "[typing]" in selector
                or ".inline" in selector
                or re.search(rf"\.(?:{own})\b", selector)
                or selector.strip() == ".overlay"  # reduced motion
            ), selector
