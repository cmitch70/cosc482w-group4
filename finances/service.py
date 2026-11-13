"""Business logic for money. Every sale and expense in the app goes through here.

Recording a sale also moves stock, so a sale and its stock movements are written
in one transaction: either the receipt and the stock change both happen, or
neither does.
"""

import sqlite3

from inventory import service as inventory_service
from inventory.service import InventoryError

PAYMENT_METHODS = ("cash", "card", "transfer", "other")

EXPENSE_CATEGORIES = (
    "Stock purchase", "Rent", "Utilities", "Wages", "Equipment",
    "Supplies", "Marketing", "Transport", "Fees", "Other",
)

MAX_LINES = 50


class FinanceError(Exception):
    """Base class for errors a route can show to the user."""


class SaleNotFound(FinanceError):
    pass


class InsufficientStock(FinanceError):
    pass


# ---------------------------------------------------------------------------
# Form parsing: text -> safe values, reusing inventory's rules so money is
# validated the same way everywhere (2 decimal places, never negative).
# ---------------------------------------------------------------------------

def parse_money(text, field):
    try:
        return inventory_service.parse_money(text, field)
    except InventoryError as e:
        raise FinanceError(str(e)) from None


def parse_int(text, field, minimum=None):
    try:
        return inventory_service.parse_int(text, field, minimum)
    except InventoryError as e:
        raise FinanceError(str(e)) from None


def _required(text, field):
    value = (text or "").strip()
    if not value:
        raise FinanceError(f"{field} is required")
    return value


def _write_movement(db, business_id, product_id, delta, reason, source, user_id):
    """Stock change inside a transaction we already hold.

    inventory.service.apply_movement opens its own transaction, which would
    commit the half-written sale, so we call the inner helper instead. It is
    documented as "the caller must hold a transaction; this never commits".
    """
    return inventory_service._write_movement(
        db, business_id, product_id, delta, reason, source, user_id
    )


# ---------------------------------------------------------------------------
# Sales
# ---------------------------------------------------------------------------

def parse_sale_lines(db, business_id, form):
    """Turn the repeated line fields of the sale form into checked rows.

    A line is either a stocked product (product id set) or a one-off line
    (name and price typed in). Blank rows are ignored so the form can show
    more inputs than the user needs.
    """
    products = form.getlist("line_product")
    names = form.getlist("line_name")
    quantities = form.getlist("line_qty")
    prices = form.getlist("line_price")

    if len(products) > MAX_LINES:
        raise FinanceError(f"A sale can have at most {MAX_LINES} lines.")

    lines = []
    for index, raw_product in enumerate(products):
        raw_product = (raw_product or "").strip()
        name = (names[index] if index < len(names) else "").strip()
        raw_qty = (quantities[index] if index < len(quantities) else "").strip()
        raw_price = (prices[index] if index < len(prices) else "").strip()

        if not raw_product and not name and not raw_qty:
            continue  # untouched row

        quantity = parse_int(raw_qty or "0", f"Quantity on line {index + 1}", minimum=1)

        if raw_product:
            product_id = parse_int(raw_product, "Product")
            product = db.execute(
                "SELECT id, name, price_cents FROM products "
                "WHERE id = ? AND business_id = ?",
                (product_id, business_id),
            ).fetchone()
            if product is None:  # missing, or belongs to another business
                raise FinanceError(f"Line {index + 1}: that product no longer exists.")
            unit_price = (parse_money(raw_price, f"Price on line {index + 1}")
                          if raw_price else product["price_cents"])
            lines.append({
                "product_id": product["id"],
                "name": product["name"],
                "quantity": quantity,
                "unit_price_cents": unit_price,
            })
        else:
            # A one-off line has no product to take a price from, so the price
            # must be typed. Blank would otherwise parse as 0 and sell it free.
            _required(raw_price, f"Price on line {index + 1}")
            lines.append({
                "product_id": None,
                "name": _required(name, f"Description on line {index + 1}"),
                "quantity": quantity,
                "unit_price_cents": parse_money(raw_price, f"Price on line {index + 1}"),
            })

    if not lines:
        raise FinanceError("Add at least one line to the sale.")
    return lines


def record_sale(db, business_id, form, source="ui", user_id=None):
    """Write the receipt, its lines, and the stock movements, atomically.

    Returns the new sale's id.
    """
    lines = parse_sale_lines(db, business_id, form)

    payment_method = (form.get("payment_method") or "cash").strip().lower()
    if payment_method not in PAYMENT_METHODS:
        raise FinanceError("Choose how the customer paid.")
    note = (form.get("note") or "").strip() or None

    total = sum(line["quantity"] * line["unit_price_cents"] for line in lines)

    try:
        with db:  # commit on success, roll back if anything inside raises
            cur = db.execute(
                "INSERT INTO sales (business_id, total_cents, payment_method, note) "
                "VALUES (?, ?, ?, ?)",
                (business_id, total, payment_method, note),
            )
            sale_id = cur.lastrowid

            for line in lines:
                db.execute(
                    "INSERT INTO sale_items "
                    "(sale_id, product_id, name, quantity, unit_price_cents, line_total_cents) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (sale_id, line["product_id"], line["name"], line["quantity"],
                     line["unit_price_cents"],
                     line["quantity"] * line["unit_price_cents"]),
                )
                if line["product_id"] is not None:
                    # Negative delta: stock leaves the shelf.
                    _write_movement(db, business_id, line["product_id"],
                                    -line["quantity"], "sale", source, user_id)
            return sale_id
    except sqlite3.IntegrityError as e:
        # CHECK (current_inventory >= 0) failed: the sale would oversell.
        if "current_inventory" in str(e):
            raise InsufficientStock(
                "There isn't enough stock for that sale. Nothing was recorded."
            ) from e
        raise


def list_sales(db, business_id, limit=None):
    sql = ("SELECT s.*, COUNT(i.id) AS line_count "
           "FROM sales s LEFT JOIN sale_items i ON i.sale_id = s.id "
           "WHERE s.business_id = ? "
           "GROUP BY s.id ORDER BY s.sold_at DESC, s.id DESC")
    params = [business_id]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return db.execute(sql, params).fetchall()


def get_sale(db, business_id, sale_id):
    # business_id in the WHERE so one business cannot read another's receipts.
    return db.execute(
        "SELECT * FROM sales WHERE id = ? AND business_id = ?",
        (sale_id, business_id),
    ).fetchone()


def sale_lines(db, sale_id):
    return db.execute(
        "SELECT * FROM sale_items WHERE sale_id = ? ORDER BY id", (sale_id,)
    ).fetchall()


def sellable_products(db, business_id):
    """Active products, for the dropdown on the sale form."""
    return db.execute(
        "SELECT id, sku, name, price_cents, current_inventory FROM products "
        "WHERE business_id = ? AND is_active = 1 ORDER BY name",
        (business_id,),
    ).fetchall()


# ---------------------------------------------------------------------------
# Expenses
# ---------------------------------------------------------------------------

def list_expenses(db, business_id, limit=None):
    sql = ("SELECT * FROM expenses WHERE business_id = ? "
           "ORDER BY spent_at DESC, id DESC")
    params = [business_id]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return db.execute(sql, params).fetchall()


def create_expense(db, business_id, form):
    category = _required(form.get("category"), "Category")
    amount = parse_money(form.get("amount"), "Amount")
    if amount == 0:
        raise FinanceError("Amount can't be 0.")
    note = (form.get("note") or "").strip() or None
    with db:
        cur = db.execute(
            "INSERT INTO expenses (business_id, category, amount_cents, note) "
            "VALUES (?, ?, ?, ?)",
            (business_id, category, amount, note),
        )
    return cur.lastrowid


def delete_expense(db, business_id, expense_id):
    row = db.execute(
        "SELECT * FROM expenses WHERE id = ? AND business_id = ?",
        (expense_id, business_id),
    ).fetchone()
    if row is None:
        raise FinanceError("That expense no longer exists.")
    with db:
        db.execute(
            "DELETE FROM expenses WHERE id = ? AND business_id = ?",
            (expense_id, business_id),
        )
    return row["category"]


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------

def pricing_rows(db, business_id):
    return db.execute(
        "SELECT id, sku, name, price_cents, cost_cents, current_inventory "
        "FROM products WHERE business_id = ? AND is_active = 1 ORDER BY name",
        (business_id,),
    ).fetchall()


def update_prices(db, business_id, form):
    """Save every price the user changed on the pricing page.

    Returns how many products were actually changed.
    """
    ids = form.getlist("product_id")
    prices = form.getlist("price")
    if len(ids) != len(prices):
        raise FinanceError("That form didn't submit correctly. Try again.")

    changes = []
    for index, raw_id in enumerate(ids):
        product_id = parse_int(raw_id, "Product")
        new_price = parse_money(prices[index], "Price")
        row = db.execute(
            "SELECT price_cents FROM products WHERE id = ? AND business_id = ?",
            (product_id, business_id),
        ).fetchone()
        if row is None:
            raise FinanceError("One of those products no longer exists.")
        if row["price_cents"] != new_price:
            changes.append((new_price, product_id, business_id))

    if changes:
        with db:
            db.executemany(
                "UPDATE products SET price_cents = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND business_id = ?",
                changes,
            )
    return len(changes)


# ---------------------------------------------------------------------------
# Summaries (feed the Finances page and the dashboard card).
# ---------------------------------------------------------------------------

def _month_total(db, table, column, date_column, business_id, offset):
    """Total for the current month (offset 0) or a previous one (offset -1)."""
    return db.execute(
        f"SELECT COALESCE(SUM({column}), 0) FROM {table} "
        f"WHERE business_id = ? "
        f"AND strftime('%Y-%m', {date_column}) = strftime('%Y-%m', 'now', ?)",
        (business_id, f"{offset} months"),
    ).fetchone()[0]


def percent_change(current, previous):
    """Change from previous to current, or None when there's nothing to compare."""
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def finances_summary(db, business_id):
    sales_this = _month_total(db, "sales", "total_cents", "sold_at", business_id, 0)
    sales_last = _month_total(db, "sales", "total_cents", "sold_at", business_id, -1)
    expenses_this = _month_total(db, "expenses", "amount_cents", "spent_at", business_id, 0)

    sale_count = db.execute(
        "SELECT COUNT(*) FROM sales WHERE business_id = ? "
        "AND strftime('%Y-%m', sold_at) = strftime('%Y-%m', 'now')",
        (business_id,),
    ).fetchone()[0]

    top = db.execute(
        "SELECT i.name, SUM(i.quantity) AS units, SUM(i.line_total_cents) AS revenue_cents "
        "FROM sale_items i JOIN sales s ON s.id = i.sale_id "
        "WHERE s.business_id = ? "
        "GROUP BY i.name ORDER BY units DESC, i.name LIMIT 5",
        (business_id,),
    ).fetchall()

    return {
        "sales_this_month_cents": sales_this,
        "sales_last_month_cents": sales_last,
        "sales_change_percent": percent_change(sales_this, sales_last),
        "expenses_this_month_cents": expenses_this,
        "profit_this_month_cents": sales_this - expenses_this,
        "sale_count_this_month": sale_count,
        "top_items": [dict(row) for row in top],
    }
