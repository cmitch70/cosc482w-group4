"""HTML pages for the inventory module.

Routes are barebones: read request, call service function, choose page.
All rules (validation, transactions, business scoping) are in service.py.
"""

import csv
import io
import os
import uuid
import warnings

from flask import (
    Response, abort, current_app, flash, g, jsonify, redirect,
    render_template, request, send_from_directory, url_for,
)
from PIL import Image, UnidentifiedImageError

from . import inventory_bp, service
from .db import get_db


def _business_id():
    return g.business["id"]


def _product_or_404(product_id):
    product = service.get_product(get_db(), _business_id(), product_id)
    if product is None:  # missing, or belongs to another business
        abort(404)
    return product


def _read_product_image():
    upload = request.files.get("image")
    if upload is None or not upload.filename:
        return None
    extension = os.path.splitext(upload.filename)[1].lower()
    signatures = {
        ".jpg": (b"\xff\xd8\xff",),
        ".jpeg": (b"\xff\xd8\xff",),
        ".png": (b"\x89PNG\r\n\x1a\n",),
        ".gif": (b"GIF87a", b"GIF89a"),
        ".webp": (b"RIFF",),
    }
    if extension not in signatures:
        raise service.InventoryError("Upload a JPG, PNG, GIF, or WEBP image.")
    content = upload.stream.read(5_000_001)
    if len(content) > 5_000_000:
        raise service.InventoryError("Product images must be 5 MB or smaller.")
    if not any(content.startswith(signature) for signature in signatures[extension]):
        raise service.InventoryError("The uploaded file is not a valid image.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as image:
                if image.width * image.height > 25_000_000:
                    raise service.InventoryError("Product images cannot exceed 25 megapixels.")
                expected_format = {
                    ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG",
                    ".gif": "GIF", ".webp": "WEBP",
                }[extension]
                if image.format != expected_format:
                    raise service.InventoryError("The file extension does not match the image format.")
                image.verify()
    except service.InventoryError:
        raise
    # Pillow's verify() reports a corrupt file (e.g. a bad PNG checksum) as SyntaxError.
    except (UnidentifiedImageError, Image.DecompressionBombError,
            Image.DecompressionBombWarning, OSError, SyntaxError, ValueError):
        raise service.InventoryError("The uploaded file is not a valid image.") from None
    return extension, content


def _save_product_image(image):
    extension, content = image
    filename = f"{uuid.uuid4().hex}{extension}"
    folder = _product_image_folder()
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, filename), "wb") as file:
        file.write(content)
    return filename


def _remove_product_image(filename):
    if filename:
        path = os.path.join(_product_image_folder(), filename)
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def _product_image_folder():
    return current_app.config.get(
        "PRODUCT_IMAGE_FOLDER",
        os.path.join(current_app.instance_path, "product_images"),
    )


@inventory_bp.route("/")
def product_list():
    q = request.args.get("q", "").strip()
    low = request.args.get("low") == "1"
    archived = request.args.get("archived") == "1"
    products = service.list_products(get_db(), _business_id(), q, low, archived)
    columns = service.custom_columns(get_db(), _business_id())
    values = {}
    deletable = {}
    for product in products:
        deletable[product["id"]] = not service.has_history(get_db(), product["id"])
    for row in get_db().execute(
        "SELECT v.product_id, v.column_id, v.value FROM product_custom_values v "
        "JOIN products p ON p.id=v.product_id "
        "JOIN inventory_custom_columns c ON c.id=v.column_id "
        "WHERE p.business_id=? AND c.business_id=?",
        (_business_id(), _business_id()),
    ):
        values.setdefault(row["product_id"], {})[row["column_id"]] = row["value"]
    return render_template("inventory/list.html", products=products, q=q, low=low,
                           archived=archived, custom_columns=columns, custom_values=values,
                           deletable=deletable)


@inventory_bp.route("/products/new", methods=["GET", "POST"])
def product_new():
    if request.method == "POST":
        filename = None
        try:
            image = _read_product_image()
            if image is not None:
                filename = _save_product_image(image)
            product_id = service.create_product(get_db(), _business_id(), request.form)
            if filename:
                with get_db():
                    get_db().execute(
                        "UPDATE products SET image_filename=? WHERE id=? AND business_id=?",
                        (filename, product_id, _business_id()),
                    )
        except service.InventoryError as e:
            _remove_product_image(filename)
            flash(str(e), "error")
            # Re-show the form with their input (400 Bad Request).
            return render_template("inventory/product_form.html", product=None, form=request.form,
                                   custom_columns=service.custom_columns(get_db(), _business_id()),
                                   custom_values={}), 400
        flash("Product created. Now receive its first stock.", "success")
        # Post/Redirect/Get: refreshing won't resubmit the form.
        return redirect(url_for("inventory.adjust", product_id=product_id))
    return render_template("inventory/product_form.html", product=None, form={},
                           custom_columns=service.custom_columns(get_db(), _business_id()),
                           custom_values={})


@inventory_bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
def product_edit(product_id):
    return product_edit_page(product_id)


def product_edit_page(product_id, finance=False):
    product = _product_or_404(product_id)
    # Only offer Delete for products nothing has been recorded against.
    can_delete = not service.has_history(get_db(), product_id)
    if finance:
        list_endpoint = "finances.inventory_list"
        image_endpoint = "finances.inventory_image"
        delete_endpoint = "finances.inventory_delete"
        edit_endpoint = "finances.inventory_edit"
    else:
        list_endpoint = "inventory.product_list"
        image_endpoint = "inventory.product_image"
        delete_endpoint = "inventory.product_delete"
        edit_endpoint = "inventory.product_edit"
    template_context = {
        "product": product,
        "can_delete": can_delete,
        "custom_columns": service.custom_columns(get_db(), _business_id()),
        "custom_values": service.product_custom_values(get_db(), _business_id(), product_id),
        "finance_context": finance,
        "cancel_url": url_for(list_endpoint),
        "delete_url": url_for(delete_endpoint, product_id=product_id),
        "form_action": url_for(edit_endpoint, product_id=product_id),
        "image_url": url_for(image_endpoint, product_id=product_id),
    }

    def render_form(form):
        return render_template(
            "inventory/product_form.html", form=form, **template_context
        )

    if request.method == "POST":
        filename = None
        try:
            image = _read_product_image()
            if image is not None:
                filename = _save_product_image(image)
        except service.InventoryError as e:
            flash(str(e), "error")
            return render_form(dict(request.form, sku=product["sku"])), 400
        try:
            service.update_product(get_db(), _business_id(), product_id, request.form)
        except service.InventoryError as e:
            _remove_product_image(filename)
            flash(str(e), "error")
            return render_form(dict(request.form, sku=product["sku"])), 400
        old_image = product["image_filename"]
        if request.form.get("remove_image") and image is None:
            with get_db():
                get_db().execute(
                    "UPDATE products SET image_filename=NULL WHERE id=? AND business_id=?",
                    (product_id, _business_id()),
                )
            _remove_product_image(old_image)
        elif image is not None:
            with get_db():
                get_db().execute(
                    "UPDATE products SET image_filename=? WHERE id=? AND business_id=?",
                    (filename, product_id, _business_id()),
                )
            if old_image != filename:
                _remove_product_image(old_image)
        flash("Product saved.", "success")
        return redirect(url_for(list_endpoint))
    return render_form(service.product_to_form(product))


@inventory_bp.route("/products/<int:product_id>/delete", methods=["POST"])
def product_delete(product_id):
    # POST only: link prefetchers and crawlers send GETs.
    _product_or_404(product_id)
    product = _product_or_404(product_id)
    try:
        name = service.delete_product(get_db(), _business_id(), product_id)
    except service.InventoryError as e:
        flash(str(e), "error")
        return redirect(url_for("inventory.product_edit", product_id=product_id))
    _remove_product_image(product["image_filename"])
    flash(f"Deleted {name}.", "success")
    return redirect(url_for("inventory.product_list"))


@inventory_bp.get("/products/<int:product_id>/image")
def product_image(product_id):
    return product_image_response(product_id)


def product_image_response(product_id):
    product = _product_or_404(product_id)
    if not product["image_filename"]:
        abort(404)
    return send_from_directory(
        _product_image_folder(),
        product["image_filename"],
    )


@inventory_bp.post("/columns")
def custom_column_add():
    try:
        service.add_custom_column(get_db(), _business_id(), request.form.get("name"))
    except service.InventoryError as error:
        flash(str(error), "error")
    else:
        flash("Custom inventory column added.", "success")
    return redirect(url_for("inventory.product_list"))


@inventory_bp.post("/columns/<int:column_id>/delete")
def custom_column_delete(column_id):
    try:
        name = service.delete_custom_column(get_db(), _business_id(), column_id)
    except service.InventoryError as error:
        flash(str(error), "error")
    else:
        flash(f"Removed the {name} column and its values.", "success")
    return redirect(url_for("inventory.product_list"))


@inventory_bp.post("/import")
def product_import():
    upload = request.files.get("csv_file")
    if not upload or not upload.filename or not upload.filename.lower().endswith(".csv"):
        flash("Choose an inventory CSV file.", "error")
        return redirect(url_for("inventory.product_list"))
    raw = upload.read(250_001)
    if len(raw) > 250_000:
        flash("CSV must be smaller than 250 KB.", "error")
        return redirect(url_for("inventory.product_list"))
    try:
        count = service.import_products_csv(get_db(), _business_id(), raw)
    except service.InventoryError as error:
        flash(str(error), "error")
    else:
        flash(f"Imported {count} products and their opening stock.", "success")
    return redirect(url_for("inventory.product_list"))


@inventory_bp.get("/export")
def product_export():
    db = get_db()
    headers = service.inventory_csv_headers(db, _business_id())
    columns = service.custom_columns(db, _business_id())
    products = service.list_products(db, _business_id(), include_archived=True)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for product in products:
        values = service.product_custom_values(db, _business_id(), product["id"])
        writer.writerow([
            product["sku"], product["name"],
            f"{product['price_cents'] / 100:.2f}",
            f"{product['cost_cents'] / 100:.2f}",
            product["current_inventory"], product["reorder_point"],
            *(values.get(column["id"], "") for column in columns),
        ])
    return Response(
        output.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=inventory.csv"},
    )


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
