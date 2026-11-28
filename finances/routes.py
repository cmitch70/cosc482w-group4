"""HTML pages for the finances module.

Routes are barebones: read request, call service function, choose page.
All rules (validation, transactions, business scoping) are in service.py.
"""

import os

from flask import abort, flash, g, redirect, render_template, request, url_for, Response
from data_transfer import DataTransferError, export_table, parse_upload
from werkzeug.utils import secure_filename

from inventory.db import get_db
from inventory import service as inventory_service
from inventory import routes as inventory_routes

from . import finances_bp, service


def _business_id():
    return g.business["id"]


def _sale_or_404(sale_id):
    sale = service.get_sale(get_db(), _business_id(), sale_id)
    if sale is None:  # missing, or belongs to another business
        abort(404)
    return sale


FINANCE_TRANSFER = {
    "sales": service.SALES_TRANSFER_HEADERS,
    "pricing": service.PRICING_TRANSFER_HEADERS,
    "expenses": service.EXPENSE_TRANSFER_HEADERS,
    "inventory": service.INVENTORY_TRANSFER_HEADERS,
}
FINANCE_TRANSFER_PAGES = {
    "sales": "finances.sale_list",
    "pricing": "finances.pricing",
    "expenses": "finances.expense_list",
    "inventory": "finances.inventory_list",
}


def _finance_dataset_url(dataset):
    return url_for(FINANCE_TRANSFER_PAGES.get(dataset, "finances.overview"))


@finances_bp.get("/tables/<dataset>/export")
def export_finance_table(dataset):
    headers = FINANCE_TRANSFER.get(dataset)
    if headers is None:
        abort(404)
    format_name = request.args.get("format", "csv")
    try:
        filename, mime_type, content = export_table(
            secure_filename(f"{dataset}-{g.business['name'].lower()}") or dataset,
            format_name, headers,
            service.finance_export_rows(get_db(), _business_id(), dataset),
        )
    except DataTransferError as error:
        flash(str(error), "error")
        return redirect(_finance_dataset_url(dataset))
    return Response(
        content, mimetype=mime_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@finances_bp.post("/tables/<dataset>/import")
def import_finance_table(dataset):
    headers = FINANCE_TRANSFER.get(dataset)
    if headers is None:
        abort(404)
    upload = request.files.get("file")
    selected_format = (request.form.get("format") or "").strip().lower()
    extension_to_format = {".csv": "csv", ".json": "json", ".xlsx": "xlsx"}
    filename = (upload.filename if upload else "") or ""
    file_format = extension_to_format.get(os.path.splitext(filename)[1].lower())
    if file_format is None or file_format != selected_format:
        flash("The selected format must match the uploaded CSV, JSON, or Excel (.xlsx) file.", "error")
        return redirect(_finance_dataset_url(dataset))
    try:
        rows = parse_upload(upload, headers)
        if dataset == "sales":
            count = service.import_sales_rows(get_db(), _business_id(), rows)
            message = f"Imported {count} sale receipts."
        elif dataset == "expenses":
            count = service.import_expense_rows(get_db(), _business_id(), rows)
            message = f"Imported {count} expenses."
        elif dataset == "pricing":
            count = service.import_pricing_rows(get_db(), _business_id(), rows)
            message = f"Updated prices for {count} items."
        else:
            count = service.import_inventory_rows(get_db(), _business_id(), rows)
            message = f"Imported {count} inventory items."
    except (
        DataTransferError, service.FinanceError, inventory_service.InventoryError,
    ) as error:
        flash(str(error), "error")
    else:
        flash(message, "success")
    return redirect(_finance_dataset_url(dataset))


@finances_bp.route("/")
def overview():
    db = get_db()
    return render_template(
        "finances/overview.html",
        summary=service.finances_summary(db, _business_id()),
        recent_sales=service.list_sales(db, _business_id(), limit=5),
        recent_expenses=service.list_finance_expenses(db, _business_id(), limit=5),
    )


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------

@finances_bp.route("/sales")
def sale_list():
    search = request.args.get("q", "").strip()
    return render_template(
        "finances/sales.html",
        sales=service.list_sales(get_db(), _business_id(), search=search),
        search=search,
    )


@finances_bp.route("/sales/new", methods=["GET", "POST"])
def sale_new():
    db = get_db()
    products = service.sellable_products(db, _business_id())

    if request.method == "POST":
        try:
            sale_id = service.record_sale(db, _business_id(), request.form)
        except service.FinanceError as e:
            flash(str(e), "error")
            # Re-show the form with their input (400 Bad Request).
            return render_template("finances/sale_form.html", products=products,
                                   form=request.form,
                                   payment_methods=service.PAYMENT_METHODS), 400
        flash("Sale recorded. Stock has been updated.", "success")
        # Post/Redirect/Get: refreshing won't record the sale twice.
        return redirect(url_for("finances.sale_detail", sale_id=sale_id))

    return render_template("finances/sale_form.html", products=products, form={},
                           payment_methods=service.PAYMENT_METHODS)


@finances_bp.route("/sales/<int:sale_id>")
def sale_detail(sale_id):
    sale = _sale_or_404(sale_id)
    return render_template("finances/sale_detail.html", sale=sale,
                           lines=service.sale_lines(get_db(), sale_id))


@finances_bp.route("/sales/<int:sale_id>/edit", methods=["GET", "POST"])
def sale_edit(sale_id):
    sale = _sale_or_404(sale_id)
    form = {
        "sold_on": sale["sold_at"][:10],
        "payment_method": sale["payment_method"],
        "note": sale["note"] or "",
    }
    if request.method == "POST":
        form = request.form
        try:
            service.update_sale(get_db(), _business_id(), sale_id, request.form)
        except service.FinanceError as error:
            flash(str(error), "error")
        else:
            flash("Sale details updated.", "success")
            return redirect(url_for("finances.sale_detail", sale_id=sale_id))
    return render_template(
        "finances/sale_edit.html", sale=sale, form=form,
        payment_methods=service.PAYMENT_METHODS,
    )


@finances_bp.post("/sales/<int:sale_id>/delete")
def sale_delete(sale_id):
    try:
        service.delete_sale(get_db(), _business_id(), sale_id)
    except service.SaleNotFound:
        abort(404)
    flash("Sale deleted and stocked items returned to inventory.", "success")
    return redirect(url_for("finances.sale_list"))


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------

@finances_bp.route("/pricing", methods=["GET", "POST"])
def pricing():
    db = get_db()
    search = request.args.get("q", "").strip()
    if request.method == "POST":
        try:
            changed = service.update_prices(db, _business_id(), request.form)
        except service.FinanceError as e:
            flash(str(e), "error")
            return render_template("finances/pricing.html",
                                   products=service.pricing_rows(db, _business_id(), search),
                                   search=search), 400
        if changed:
            flash(f"Updated {changed} price{'s' if changed != 1 else ''}.", "success")
        else:
            flash("No prices changed.", "info")
        return redirect(url_for("finances.pricing", q=search) if search else url_for("finances.pricing"))

    return render_template("finances/pricing.html",
                           products=service.pricing_rows(db, _business_id(), search),
                           search=search)


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------

@finances_bp.get("/inventory")
def inventory_list():
    search = request.args.get("q", "").strip()
    products = inventory_service.list_products(get_db(), _business_id(), search)
    deletable = {
        product["id"]: not inventory_service.has_history(get_db(), product["id"])
        for product in products
    }
    return render_template(
        "finances/inventory.html", products=products, search=search,
        deletable=deletable,
    )


@finances_bp.route("/inventory/<int:product_id>/edit", methods=["GET", "POST"])
def inventory_edit(product_id):
    return inventory_routes.product_edit_page(product_id, finance=True)


@finances_bp.get("/inventory/<int:product_id>/image")
def inventory_image(product_id):
    return inventory_routes.product_image_response(product_id)


@finances_bp.post("/inventory/<int:product_id>/delete")
def inventory_delete(product_id):
    product = inventory_service.get_product(get_db(), _business_id(), product_id)
    if product is None:
        abort(404)
    try:
        name = inventory_service.delete_product(get_db(), _business_id(), product_id)
    except inventory_service.InventoryError as error:
        flash(str(error), "error")
    else:
        from inventory.routes import _remove_product_image
        _remove_product_image(product["image_filename"])
        flash(f"Deleted {name}.", "success")
    return redirect(url_for("finances.inventory_list"))


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------

@finances_bp.route("/expenses")
def expense_list():
    search = request.args.get("q", "").strip()
    return render_template(
        "finances/expenses.html",
        expenses=service.list_finance_expenses(
            get_db(), _business_id(), search=search
        ),
        search=search,
    )


@finances_bp.route("/expenses/new", methods=["GET", "POST"])
def expense_new():
    if request.method == "POST":
        try:
            service.create_expense(get_db(), _business_id(), request.form)
        except service.FinanceError as e:
            flash(str(e), "error")
            return render_template("finances/expense_form.html", form=request.form,
                                   categories=service.EXPENSE_CATEGORIES), 400
        flash("Expense added.", "success")
        return redirect(url_for("finances.expense_list"))

    return render_template("finances/expense_form.html", form={},
                           categories=service.EXPENSE_CATEGORIES)


@finances_bp.route("/expenses/<int:expense_id>/edit", methods=["GET", "POST"])
def expense_edit(expense_id):
    expense = service.get_expense(get_db(), _business_id(), expense_id)
    if expense is None:
        abort(404)
    form = {
        "category": expense["category"],
        "amount": f"{expense['amount_cents'] / 100:.2f}",
        "note": expense["note"] or "",
        "spent_on": expense["spent_at"][:10],
    }
    if request.method == "POST":
        form = request.form
        try:
            service.update_expense(
                get_db(), _business_id(), expense_id, request.form
            )
        except service.FinanceError as error:
            flash(str(error), "error")
        else:
            flash("Expense updated.", "success")
            return redirect(url_for("finances.expense_list"))
    return render_template(
        "finances/expense_form.html",
        form=form,
        categories=service.EXPENSE_CATEGORIES,
        expense=expense,
    )


@finances_bp.route("/expenses/<int:expense_id>/delete", methods=["POST"])
def expense_delete(expense_id):
    # POST only: link prefetchers and crawlers send GETs.
    try:
        category = service.delete_expense(get_db(), _business_id(), expense_id)
    except service.FinanceError as e:
        flash(str(e), "error")
        return redirect(url_for("finances.expense_list"))
    flash(f"Deleted {category} expense.", "success")
    return redirect(url_for("finances.expense_list"))
