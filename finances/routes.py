"""HTML pages for the finances module.

Routes are barebones: read request, call service function, choose page.
All rules (validation, transactions, business scoping) are in service.py.
"""

from flask import abort, flash, g, redirect, render_template, request, url_for

from inventory.db import get_db

from . import finances_bp, service


def _business_id():
    return g.business["id"]


def _sale_or_404(sale_id):
    sale = service.get_sale(get_db(), _business_id(), sale_id)
    if sale is None:  # missing, or belongs to another business
        abort(404)
    return sale


@finances_bp.route("/")
def overview():
    db = get_db()
    return render_template(
        "finances/overview.html",
        summary=service.finances_summary(db, _business_id()),
        recent_sales=service.list_sales(db, _business_id(), limit=5),
        recent_expenses=service.list_expenses(db, _business_id(), limit=5),
    )


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------

@finances_bp.route("/sales")
def sale_list():
    return render_template(
        "finances/sales.html",
        sales=service.list_sales(get_db(), _business_id()),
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


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------

@finances_bp.route("/pricing", methods=["GET", "POST"])
def pricing():
    db = get_db()
    if request.method == "POST":
        try:
            changed = service.update_prices(db, _business_id(), request.form)
        except service.FinanceError as e:
            flash(str(e), "error")
            return render_template("finances/pricing.html",
                                   products=service.pricing_rows(db, _business_id())), 400
        if changed:
            flash(f"Updated {changed} price{'s' if changed != 1 else ''}.", "success")
        else:
            flash("No prices changed.", "info")
        return redirect(url_for("finances.pricing"))

    return render_template("finances/pricing.html",
                           products=service.pricing_rows(db, _business_id()))


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------

@finances_bp.route("/expenses")
def expense_list():
    return render_template(
        "finances/expenses.html",
        expenses=service.list_expenses(get_db(), _business_id()),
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
