"""Inventory module (one Blueprint): products, stock movements and channel sync.

Plan: design doc "Inventory Sync Module - Design". Enabled by inventory.init_app(app).
"""

import os

from flask import Blueprint, abort, g, request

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
    # Finance shares inventory styles even when the standalone module is hidden.
    if (
        request.endpoint != "inventory.static"
        and not inventory_enabled(g.get("business"))
    ):
        abort(404)


@inventory_bp.app_template_filter("cents")
def format_cents(cents):
    """Jinja filter: {{ 1250 | cents }} -> $12.50"""
    return f"${cents / 100:,.2f}"


def init_app(app):
    """Wire the module into a Flask app."""
    app.teardown_appcontext(close_db)  # registered first so the set-up below is closed too
    app.config.setdefault("INVENTORY_SANDBOX", os.environ.get("INVENTORY_SANDBOX", "1") != "0")
    with app.app_context():
        db = get_db()
        init_db(db)
        if app.config["INVENTORY_SANDBOX"]:
            sandbox.init_app(app, db)
    app.register_blueprint(inventory_bp)
    _init_sync(app)
    register_module(app, Module(
        key="inventory",
        label="Inventory",
        enabled=inventory_enabled,
        card="inventory/_dashboard_card.html",
        summary=lambda business: service.inventory_summary(get_db(), business["id"]),
    ))


def _init_sync(app):
    from extensions import csrf
    from .sync.vault import Vault
    from .sync.worker import SyncWorker

    app.extensions["inventory_vault"] = Vault.for_app(app)
    csrf.exempt(sync_routes.webhooks_bp)
    app.register_blueprint(sync_routes.webhooks_bp)

    @app.cli.command("inventory-worker")
    def inventory_worker():
        """Run the channel sync worker in the foreground."""
        worker = app.extensions.get("inventory_worker")
        if worker is None:
            SyncWorker(app).run_forever()
        else:
            worker._thread.join()

    # Off in tests (they drive the dispatcher directly) and when INVENTORY_WORKER=0.
    wanted = app.config.get(
        "INVENTORY_WORKER", os.environ.get("INVENTORY_WORKER", "1") != "0" and not app.testing)
    # The debug reloader loads the app twice; only the child process serves requests.
    reloader_parent = app.debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true"
    if wanted and not reloader_parent:
        worker = SyncWorker(app)
        worker.start()
        app.extensions["inventory_worker"] = worker


# Imported last: routes.py needs inventory_bp (avoids a circular import).
from . import routes, sandbox, service, sync_routes  # noqa: E402,F401
