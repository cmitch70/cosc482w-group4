"""Finances module (one Blueprint): sales, pricing and expenses.

Recording a sale here also moves stock through inventory.service, so the two
modules stay consistent. Enabled by finances.init_app(app).
"""

from flask import Blueprint, g, render_template

from modules import Module, register_module

# Connections are shared app-wide; only the schema is ours.
from inventory.db import get_db

from .db import init_db

finances_bp = Blueprint(
    "finances",
    __name__,
    url_prefix="/finances",
    template_folder="templates",
    static_folder="static",
)


@finances_bp.before_request
def require_business():
    if g.business is None:
        return render_template("no_business.html", module_name="Finances")


def init_app(app):
    """Wire the module into a Flask app.

    Call this AFTER inventory.init_app(app): our tables have foreign keys into
    businesses and products, which inventory creates.
    """
    with app.app_context():
        init_db(get_db())
    app.register_blueprint(finances_bp)
    register_module(app, Module(
        key="finances",
        label="Finances",
        # Every business has money, so this module is always on.
        enabled=lambda business: business is not None,
        card="finances/_dashboard_card.html",
        summary=lambda business: service.finances_summary(get_db(), business["id"]),
    ))


# Imported last: routes.py needs finances_bp (avoids a circular import).
from . import routes, service  # noqa: E402,F401
