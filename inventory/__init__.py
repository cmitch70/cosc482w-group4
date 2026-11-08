"""Inventory module (one Blueprint): products, stock movements and channel sync.

Plan: design doc "Inventory Sync Module - Design". Enabled by inventory.init_app(app).
"""

from flask import Blueprint, abort, g

from modules import Module, register_module

from .db import close_db, get_db, init_db

inventory_bp = Blueprint(
    "inventory",
    __name__,
    url_prefix="/inventory",
    template_folder="templates",
    static_folder="static",
)

# ---------------------------------------------------------------------------
# Feature gating: only businesses that sell goods get the module.
# ---------------------------------------------------------------------------
INVENTORY_TYPES = {"retail", "sales", "market", "ecommerce", "wholesale", "hybrid"}


def inventory_enabled(business):
    """True if this business should see the Inventory module at all."""
    if business is None:
        return False
    if business["inventory_override"] is not None:  # owner toggled it in Settings
        return bool(business["inventory_override"])
    return business["type"] in INVENTORY_TYPES


@inventory_bp.before_request
def gate():
    # 404, not 403, so a service business can't tell the module exists.
    if not inventory_enabled(g.get("business")):
        abort(404)


@inventory_bp.app_template_filter("cents")
def format_cents(cents):
    """Jinja filter: {{ 1250 | cents }} -> $12.50"""
    return f"${cents / 100:,.2f}"


def init_app(app):
    """Wire the module into a Flask app."""
    app.teardown_appcontext(close_db)  # registered first so the set-up below is closed too
    with app.app_context():
        db = get_db()
        init_db(db)
        if db.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == 0:
            with db:  # seed one business so the stub login has someone to be
                db.execute("INSERT INTO businesses (name, type) VALUES ('Demo Shop', 'retail')")
    app.register_blueprint(inventory_bp)
    register_module(app, Module(
        key="inventory",
        label="Inventory",
        enabled=inventory_enabled,
        card="inventory/_dashboard_card.html",
        summary=lambda business: service.inventory_summary(get_db(), business["id"]),
    ))


# Imported last: routes.py needs inventory_bp (avoids a circular import).
from . import routes, service  # noqa: E402,F401
