"""Registry of feature modules that each put a card on the dashboard.

Teammates register their modules the same way inventory does.
"""

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Module:
    key: str                                 # "inventory"
    label: str                               # "Inventory"
    enabled: Callable[[Any], bool]           # business row -> should it show?
    card: str                                # template included on the dashboard
    summary: Callable[[Any], dict]           # business row -> data for the card


def register_module(app, module):
    # Per-app, not global, so every app (e.g. one per test) starts empty.
    app.extensions.setdefault("modules", []).append(module)


def dashboard_cards(app, business):
    """[(module, summary_data), ...] for every module enabled for `business`."""
    return [
        (m, m.summary(business))
        for m in app.extensions.get("modules", [])
        if m.enabled(business)
    ]
