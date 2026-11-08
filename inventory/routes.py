"""HTML pages for the inventory module.

Routes are barebones: read request, call service function, choose page.
All rules (validation, transactions, business scoping) are in service.py.
"""

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import inventory_bp, service
from .db import get_db


def _business_id():
    return g.business["id"]


def _product_or_404(product_id):
    product = service.get_product(get_db(), _business_id(), product_id)
    if product is None:  # missing, or belongs to another business
        abort(404)
    return product


@inventory_bp.route("/")
def product_list():
    q = request.args.get("q", "").strip()
    low = request.args.get("low") == "1"
    archived = request.args.get("archived") == "1"
    products = service.list_products(get_db(), _business_id(), q, low, archived)
    return render_template("inventory/list.html", products=products, q=q, low=low, archived=archived)


@inventory_bp.route("/products/new", methods=["GET", "POST"])
def product_new():
    if request.method == "POST":
        try:
            product_id = service.create_product(get_db(), _business_id(), request.form)
        except service.InventoryError as e:
            flash(str(e), "error")
            # Re-show the form with their input (400 Bad Request).
            return render_template("inventory/product_form.html", product=None, form=request.form), 400
        flash("Product created. Now receive its first stock.", "success")
        # Post/Redirect/Get: refreshing won't resubmit the form.
        return redirect(url_for("inventory.adjust", product_id=product_id))
    return render_template("inventory/product_form.html", product=None, form={})


@inventory_bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
def product_edit(product_id):
    product = _product_or_404(product_id)
    # Only offer Delete for products nothing has been recorded against.
    can_delete = not service.has_history(get_db(), product_id)
    if request.method == "POST":
        try:
            service.update_product(get_db(), _business_id(), product_id, request.form)
        except service.InventoryError as e:
            flash(str(e), "error")
            form = dict(request.form, sku=product["sku"])
            return render_template("inventory/product_form.html", product=product, form=form,
                                   can_delete=can_delete), 400
        flash("Product saved.", "success")
        return redirect(url_for("inventory.product_list"))
    return render_template("inventory/product_form.html", product=product,
                           form=service.product_to_form(product), can_delete=can_delete)


@inventory_bp.route("/products/<int:product_id>/delete", methods=["POST"])
def product_delete(product_id):
    # POST only: link prefetchers and crawlers send GETs.
    _product_or_404(product_id)
    try:
        name = service.delete_product(get_db(), _business_id(), product_id)
    except service.InventoryError as e:
        flash(str(e), "error")
        return redirect(url_for("inventory.product_edit", product_id=product_id))
    flash(f"Deleted {name}.", "success")
    return redirect(url_for("inventory.product_list"))


@inventory_bp.route("/products/<int:product_id>/adjust", methods=["GET", "POST"])
def adjust(product_id):
    product = _product_or_404(product_id)
    if request.method == "POST":
        mode = request.form.get("mode", "")
        try:
            qty = service.adjust_stock(get_db(), _business_id(), product, mode,
                                       request.form.get("amount"))
        except service.InventoryError as e:
            flash(str(e), "error")
            return render_template("inventory/adjust.html", product=product, mode=mode), 400
        if qty is None:
            flash("The count matches what we had, so nothing changed.", "info")
        else:
            flash(f"{product['name']}: stock is now {qty}.", "success")
        return redirect(url_for("inventory.history", product_id=product_id))
    return render_template("inventory/adjust.html", product=product, mode="receive")


@inventory_bp.route("/products/<int:product_id>/history")
def history(product_id):
    product = _product_or_404(product_id)
    movements = service.movement_history(get_db(), _business_id(), product_id)
    return render_template("inventory/history.html", product=product, movements=movements)


@inventory_bp.route("/api/summary")
def api_summary():
    """Dashboard summary as JSON."""
    return jsonify(service.inventory_summary(get_db(), _business_id()))
