"""Channels and Sync pages, plus the incoming-webhook endpoint.

Like routes.py: read the request, call sync.manage / sync.orders, choose a page.
None of these routes calls a channel's API; they queue work and wake the worker.
"""

from flask import (
    Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for,
)

from . import inventory_bp, service
from .db import get_db
from .sync import manage
from .sync.dispatcher import build_adapter, load_channel, retry_dead
from .sync.orders import ingest_order

# Webhooks come from Shopify's servers: no session, no CSRF token, and the
# business comes from the channel, so they live outside the gated blueprint.
webhooks_bp = Blueprint("inventory_webhooks", __name__, url_prefix="/inventory/webhooks")


def _vault():
    return current_app.extensions["inventory_vault"]


def _wake(reconcile=False):
    worker = current_app.extensions.get("inventory_worker")
    if worker is None:
        return False
    worker.wake(reconcile=reconcile)
    return True


def _business_id():
    return g.business["id"]


# --- Channels page -----------------------------------------------------------

@inventory_bp.get("/channels")
def channels():
    return render_template(
        "inventory/channels.html",
        channels=manage.list_channels(get_db(), _business_id()),
        sandbox_on=current_app.config.get("INVENTORY_SANDBOX", True),
    )


@inventory_bp.post("/channels/demo")
def channel_connect_demo():
    if not current_app.config.get("INVENTORY_SANDBOX", True):
        abort(404)
    try:
        manage.connect_demo(get_db(), _vault(), _business_id(), request.form.get("kind", ""))
    except service.InventoryError as e:
        flash(str(e), "error")
    else:
        flash("Demo store connected. The worker is pushing your quantities to it now.", "success")
        _wake()
    return redirect(url_for("inventory.channels"))


@inventory_bp.post("/channels/connect/<kind>")
def channel_connect_real(kind):
    try:
        _, note = manage.connect_real(get_db(), _vault(), _business_id(), kind, request.form)
    except service.InventoryError as e:
        flash(str(e), "error")
    else:
        flash(note or "Channel connected. Products are linked by SKU on the first push.", "success")
        _wake()
    return redirect(url_for("inventory.channels"))


@inventory_bp.post("/channels/<int:channel_id>/link")
def channel_link(channel_id):
    try:
        count = manage.link_unlinked(get_db(), _business_id(), channel_id)
    except service.InventoryError as e:
        flash(str(e), "error")
    else:
        flash(f"Linked {count} product(s); their quantities are queued.", "success")
        _wake()
    return redirect(url_for("inventory.channels"))


@inventory_bp.post("/channels/<int:channel_id>/toggle")
def channel_toggle(channel_id):
    try:
        manage.set_enabled(get_db(), _business_id(), channel_id, request.form.get("enabled") == "1")
    except service.InventoryError as e:
        flash(str(e), "error")
    return redirect(url_for("inventory.channels"))


@inventory_bp.post("/channels/<int:channel_id>/reconnect")
def channel_reconnect(channel_id):
    try:
        manage.reconnect_demo(get_db(), _vault(), _business_id(), channel_id)
    except service.InventoryError as e:
        flash(str(e), "error")
    else:
        flash("Reconnected. Waiting pushes will go out now.", "success")
        _wake()
    return redirect(url_for("inventory.channels"))


@inventory_bp.post("/channels/<int:channel_id>/remove")
def channel_remove(channel_id):
    try:
        name = manage.remove_channel(get_db(), _business_id(), channel_id)
    except service.InventoryError as e:
        flash(str(e), "error")
    else:
        flash(f"Removed {name}. Local stock is unchanged.", "success")
    return redirect(url_for("inventory.channels"))


# --- Sync page ---------------------------------------------------------------

@inventory_bp.get("/sync")
def sync_page():
    worker = current_app.extensions.get("inventory_worker")
    return render_template(
        "inventory/sync.html",
        data=manage.sync_overview(get_db(), _business_id()),
        channels=manage.list_channels(get_db(), _business_id()),
        worker_running=bool(worker and worker.running),
        live=request.args.get("live") == "1",
    )


@inventory_bp.post("/sync/run")
def sync_run():
    reconcile = request.form.get("reconcile") == "1"
    if _wake(reconcile=reconcile):
        flash("Reconcile started: checking every channel for drift." if reconcile
              else "Sync pass started.", "info")
    else:
        flash("The sync worker isn't running in this process. Start it with: flask --app app inventory-worker", "error")
    return redirect(url_for("inventory.sync_page", live=request.form.get("live")))


@inventory_bp.post("/sync/<int:outbox_id>/retry")
def sync_retry(outbox_id):
    if retry_dead(get_db(), _business_id(), outbox_id):
        flash("Queued again.", "success")
        _wake()
    else:
        flash("That item isn't waiting for a retry.", "error")
    return redirect(url_for("inventory.sync_page", live=request.form.get("live")))


# --- Incoming webhooks -------------------------------------------------------

@webhooks_bp.post("/<int:channel_id>")
def receive_webhook(channel_id):
    db = get_db()
    channel = load_channel(db, channel_id)
    if channel is None or not channel["is_enabled"]:
        abort(404)
    adapter = build_adapter(db, channel, _vault(), transport=None)
    body = request.get_data()
    # Anyone can POST here; only the channel knows the secret behind the signature.
    if not adapter.verify_webhook(request.headers, body):
        abort(401)
    order = adapter.parse_webhook(request.headers, body)
    if order is not None:
        status, _ = ingest_order(db, channel, order)
        if status == "applied":
            _wake()
    # 200 even for duplicates, or the channel keeps resending.
    return "", 200
