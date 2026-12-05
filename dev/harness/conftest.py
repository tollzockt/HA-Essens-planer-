"""Fixtures of the panel harness dump (run through make_dump.py, not part of the test suite)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
NOW = "2026-11-04T10:00:00+01:00"  # a Wednesday, like the tests
sys.path.insert(0, str(REPO))

# imported here (like the test modules do): the repository's custom_components has to be
# found before the empty one of the test environment
from custom_components.essensplaner import aldi, articles, branches, catalog, edeka  # noqa: E402


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading of custom integrations."""
    return


@pytest.fixture(autouse=True)
def no_delays(monkeypatch) -> None:
    """No politeness delays and no retries (the clock is frozen, nothing is fetched live)."""
    monkeypatch.setattr(branches, "RETRY_DELAYS", ())
    monkeypatch.setattr(branches, "OVERPASS_MIRRORS", ())
    monkeypatch.setattr(catalog, "REQUEST_DELAY", 0)
    monkeypatch.setattr(aldi, "REQUEST_DELAY", 0)
    monkeypatch.setattr(edeka, "REQUEST_DELAY", 0)
    monkeypatch.setattr(articles, "LIVE_MIN_INTERVAL", 0)


@pytest.fixture(autouse=True)
def clock(freezer) -> None:
    """The frozen day of the dump (set before the websocket tokens are made: a token from
    the future would be refused)."""
    freezer.move_to(datetime.fromisoformat(NOW))
