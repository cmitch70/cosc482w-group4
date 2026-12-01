"""Business logic for money. Every sale and expense in the app goes through here.

Recording a sale also moves stock, so a sale and its stock movements are written
in one transaction: either the receipt and the stock change both happen, or
neither does.
"""

import sqlite3
from datetime import date, datetime

from inventory import service as inventory_service
from inventory.service import InventoryError

PAYMENT_METHODS = ("cash", "card", "transfer", "other")

EXPENSE_CATEGORIES = (
    "Stock purchase", "Rent", "Utilities", "Wages", "Equipment",
    "Supplies", "Marketing", "Transport", "Fees", "Other",
)

MAX_LINES = 50

# Stock bought is already counted as cost of goods when it sells, so this
# expense category is listed but left out of profit and the expense trend.
STOCK_PURCHASE = "Stock purchase"

# Overtime is paid at time-and-a-half.
OVERTIME_MULTIPLIER = 1.5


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


def _local_now():
    """Current local time as stored in sold_at / spent_at.

    SQLite's CURRENT_TIMESTAMP is UTC, which put evening records in the wrong
    day (and, on the last evening of a month, the wrong month).
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _record_date(value, label):
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise FinanceError(f"Enter a valid {label}.") from None
    if parsed.isoformat() != value:
        raise FinanceError(f"Enter a valid {label}.")
    return parsed.isoformat() + " 12:00:00"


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
                "SELECT id, name, price_cents, cost_cents FROM products "
                "WHERE id = ? AND business_id = ? AND is_active = 1",
                (product_id, business_id),
            ).fetchone()
            if product is None:  # missing, or belongs to another business
                raise FinanceError(
                    f"Line {index + 1}: that product no longer exists or is archived."
                )
            unit_price = (parse_money(raw_price, f"Price on line {index + 1}")
                          if raw_price else product["price_cents"])
            lines.append({
                "product_id": product["id"],
                "name": product["name"],
                "quantity": quantity,
                "unit_price_cents": unit_price,
                "unit_cost_cents": product["cost_cents"],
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
                "unit_cost_cents": 0,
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
    sold_at = _record_date(form.get("sold_on"), "sale date")

    total = sum(line["quantity"] * line["unit_price_cents"] for line in lines)

    try:
        with db:  # commit on success, roll back if anything inside raises
            cur = db.execute(
                "INSERT INTO sales (business_id, sold_at, total_cents, payment_method, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (business_id, sold_at or _local_now(), total, payment_method, note),
            )
            sale_id = cur.lastrowid

            for line in lines:
                db.execute(
                    "INSERT INTO sale_items "
                    "(sale_id, product_id, name, quantity, unit_price_cents, "
                    "unit_cost_cents, line_total_cents) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (sale_id, line["product_id"], line["name"], line["quantity"],
                     line["unit_price_cents"], line["unit_cost_cents"],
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


def list_sales(db, business_id, limit=None, search=""):
    sql = ("SELECT s.*, COUNT(i.id) AS line_count "
           "FROM sales s LEFT JOIN sale_items i ON i.sale_id = s.id "
           "WHERE s.business_id = ? "
           )
    params = [business_id]
    if search:
        pattern = f"%{search}%"
        sql += (
            "AND (s.sold_at LIKE ? OR s.payment_method LIKE ? OR s.note LIKE ? "
            "OR printf('%.2f', s.total_cents / 100.0) LIKE ? "
            "OR EXISTS (SELECT 1 FROM sale_items si WHERE si.sale_id=s.id AND "
            "(si.name LIKE ? OR CAST(si.quantity AS TEXT) LIKE ? "
            "OR printf('%.2f', si.unit_price_cents / 100.0) LIKE ?))) "
        )
        params.extend([pattern] * 7)
    sql += "GROUP BY s.id ORDER BY s.sold_at DESC, s.id DESC"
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

def list_expenses(db, business_id, limit=None, search=""):
    sql = ("SELECT * FROM expenses WHERE business_id = ? "
           )
    params = [business_id]
    if search:
        pattern = f"%{search}%"
        sql += (
            "AND (spent_at LIKE ? OR category LIKE ? OR note LIKE ? "
            "OR printf('%.2f', amount_cents / 100.0) LIKE ?) "
        )
        params.extend([pattern] * 4)
    sql += "ORDER BY spent_at DESC, id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return db.execute(sql, params).fetchall()


def wage_costs_by_month(db, business_id):
    tables = db.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name IN ('employees', 'employee_time_entries')"
    ).fetchone()[0]
    if tables != 2:
        return {}
    rows = db.execute(
        "SELECT strftime('%Y-%m', t.work_date) AS month, "
        # Overtime minutes are worked on top of the clocked span and paid
        # at OVERTIME_MULTIPLIER x the hourly rate.
        # A clock-out at or before clock-in is an overnight shift ending the
        # next day, hence the extra 86400 seconds.
        "CAST(ROUND(SUM(e.hourly_rate_cents * ("
        "(strftime('%s', t.work_date || ' ' || t.clock_out) - "
        "strftime('%s', t.work_date || ' ' || t.clock_in) "
        "+ CASE WHEN t.clock_out <= t.clock_in THEN 86400 ELSE 0 END) / 3600.0 "
        "+ t.overtime_minutes / 60.0 * ?))) "
        "AS INTEGER) AS amount_cents, "
        "ROUND(SUM((strftime('%s', t.work_date || ' ' || t.clock_out) - "
        "strftime('%s', t.work_date || ' ' || t.clock_in) "
        "+ CASE WHEN t.clock_out <= t.clock_in THEN 86400 ELSE 0 END) / 3600.0 "
        "+ t.overtime_minutes / 60.0), 2) "
        "AS hours_worked "
        "FROM employee_time_entries t "
        "JOIN employees e ON e.id=t.employee_id AND e.business_id=t.business_id "
        "WHERE t.business_id=? "
        "GROUP BY strftime('%Y-%m', t.work_date)",
        (OVERTIME_MULTIPLIER, business_id),
    ).fetchall()
    return {
        row["month"]: {
            "amount_cents": row["amount_cents"],
            "hours_worked": row["hours_worked"],
        }
        for row in rows if row["month"] is not None
    }


def list_finance_expenses(db, business_id, limit=None, search=""):
    expenses = list(list_expenses(db, business_id, search=search))
    search_text = search.casefold()
    for month, costs in wage_costs_by_month(db, business_id).items():
        amount_cents = costs["amount_cents"]
        if amount_cents <= 0:
            continue
        month_label = date.fromisoformat(f"{month}-01").strftime("%B %Y")
        note = f"Recorded hours at current hourly rates for {month_label}"
        row = {
            "id": 0,
            "spent_at": f"{month}-01",
            "category": "Wages",
            "note": note,
            "amount_cents": amount_cents,
            "is_wage_expense": True,
        }
        searchable = (
            row["spent_at"], row["category"], row["note"],
            f"{amount_cents / 100:.2f}",
        )
        if not search_text or any(
            search_text in value.casefold() for value in searchable
        ):
            expenses.append(row)
    expenses.sort(
        key=lambda expense: (expense["spent_at"], expense["id"]),
        reverse=True,
    )
    return expenses[:limit] if limit is not None else expenses


def create_expense(db, business_id, form):
    category = _required(form.get("category"), "Category")
    amount = parse_money(form.get("amount"), "Amount")
    if amount == 0:
        raise FinanceError("Amount can't be 0.")
    note = (form.get("note") or "").strip() or None
    spent_at = _record_date(form.get("spent_on"), "expense date")
    with db:
        cur = db.execute(
            "INSERT INTO expenses (business_id, spent_at, category, amount_cents, note) "
            "VALUES (?, ?, ?, ?, ?)",
            (business_id, spent_at or _local_now(), category, amount, note),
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


def get_expense(db, business_id, expense_id):
    return db.execute(
        "SELECT * FROM expenses WHERE id=? AND business_id=?",
        (expense_id, business_id),
    ).fetchone()


def update_expense(db, business_id, expense_id, form):
    row = get_expense(db, business_id, expense_id)
    if row is None:
        raise FinanceError("That expense no longer exists.")
    category = _required(form.get("category"), "Category")
    amount = parse_money(form.get("amount"), "Amount")
    if amount == 0:
        raise FinanceError("Amount can't be 0.")
    note = (form.get("note") or "").strip() or None
    spent_at = _record_date(form.get("spent_on"), "expense date")
    if spent_at is None:
        raise FinanceError("Expense date is required.")
    with db:
        db.execute(
            "UPDATE expenses SET category=?, amount_cents=?, spent_at=?, note=? "
            "WHERE id=? AND business_id=?",
            (category, amount, spent_at, note, expense_id, business_id),
        )


def update_sale(db, business_id, sale_id, form):
    if get_sale(db, business_id, sale_id) is None:
        raise SaleNotFound("That sale no longer exists.")
    method = (form.get("payment_method") or "").strip().lower()
    if method not in PAYMENT_METHODS:
        raise FinanceError("Choose how the customer paid.")
    sold_at = _record_date(form.get("sold_on"), "sale date")
    if sold_at is None:
        raise FinanceError("Sale date is required.")
    note = (form.get("note") or "").strip() or None
    with db:
        db.execute(
            "UPDATE sales SET sold_at=?, payment_method=?, note=? "
            "WHERE id=? AND business_id=?",
            (sold_at, method, note, sale_id, business_id),
        )


def delete_sale(db, business_id, sale_id):
    sale = get_sale(db, business_id, sale_id)
    if sale is None:
        raise SaleNotFound("That sale no longer exists.")
    lines = sale_lines(db, sale_id)
    with db:
        for line in lines:
            if line["product_id"] is not None:
                _write_movement(
                    db, business_id, line["product_id"], line["quantity"],
                    "return", "sale-delete", None,
                )
        db.execute("DELETE FROM sale_items WHERE sale_id=?", (sale_id,))
        db.execute("DELETE FROM sales WHERE id=? AND business_id=?", (sale_id, business_id))
    return sale["total_cents"]


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------

def pricing_rows(db, business_id, search=""):
    sql = (
        "SELECT id, sku, name, price_cents, cost_cents, current_inventory "
        "FROM products WHERE business_id = ? AND is_active = 1"
    )
    params = [business_id]
    if search:
        pattern = f"%{search}%"
        sql += (
            " AND (sku LIKE ? OR name LIKE ? OR "
            "printf('%.2f', price_cents / 100.0) LIKE ? OR "
            "printf('%.2f', cost_cents / 100.0) LIKE ? OR "
            "CAST(current_inventory AS TEXT) LIKE ? OR "
            "CAST(round(CASE WHEN price_cents=0 THEN 0 ELSE "
            "(price_cents-cost_cents)*100.0/price_cents END) AS TEXT) LIKE ?)"
        )
        params.extend([pattern] * 6)
    sql += " ORDER BY name"
    return db.execute(sql, params).fetchall()


SALES_TRANSFER_HEADERS = (
    "sale_ref", "sold_at", "payment_method", "note", "sku", "item_name",
    "quantity", "unit_price", "unit_cost",
)
PRICING_TRANSFER_HEADERS = (
    "sku", "name", "cost", "current_stock", "price", "margin_percent",
)
EXPENSE_TRANSFER_HEADERS = ("spent_at", "category", "note", "amount")
INVENTORY_TRANSFER_HEADERS = (
    "sku", "name", "price", "cost", "current_stock", "reorder_point",
)


def finance_export_rows(db, business_id, dataset):
    if dataset == "sales":
        rows = db.execute(
            "SELECT COALESCE(s.import_ref, CAST(s.id AS TEXT)) AS sale_ref, s.sold_at, s.payment_method, s.note, "
            "COALESCE(p.sku, '') AS sku, i.name AS item_name, i.quantity, "
            "i.unit_price_cents, i.unit_cost_cents FROM sales s "
            "JOIN sale_items i ON i.sale_id=s.id "
            "LEFT JOIN products p ON p.id=i.product_id "
            "WHERE s.business_id=? ORDER BY s.sold_at, s.id, i.id",
            (business_id,),
        ).fetchall()
        return [
            {
                "sale_ref": row["sale_ref"],
                "sold_at": row["sold_at"],
                "payment_method": row["payment_method"],
                "note": row["note"] or "",
                "sku": row["sku"],
                "item_name": row["item_name"],
                "quantity": row["quantity"],
                "unit_price": f"{row['unit_price_cents'] / 100:.2f}",
                "unit_cost": f"{row['unit_cost_cents'] / 100:.2f}",
            }
            for row in rows
        ]
    if dataset == "pricing":
        rows = pricing_rows(db, business_id)
        return [
            {
                "sku": row["sku"],
                "name": row["name"],
                "cost": f"{row['cost_cents'] / 100:.2f}",
                "current_stock": row["current_inventory"],
                "price": f"{row['price_cents'] / 100:.2f}",
                "margin_percent": (
                    round((row["price_cents"] - row["cost_cents"])
                          / row["price_cents"] * 100, 1)
                    if row["price_cents"] else ""
                ),
            }
            for row in rows
        ]
    if dataset == "expenses":
        return [
            {
                "spent_at": row["spent_at"],
                "category": row["category"],
                "note": row["note"] or "",
                "amount": f"{row['amount_cents'] / 100:.2f}",
            }
            for row in list_expenses(db, business_id)
        ]
    if dataset == "inventory":
        rows = db.execute(
            "SELECT sku, name, price_cents, cost_cents, current_inventory, reorder_point "
            "FROM products WHERE business_id=? AND is_active=1 ORDER BY name",
            (business_id,),
        ).fetchall()
        return [
            {
                "sku": row["sku"],
                "name": row["name"],
                "price": f"{row['price_cents'] / 100:.2f}",
                "cost": f"{row['cost_cents'] / 100:.2f}",
                "current_stock": row["current_inventory"],
                "reorder_point": row["reorder_point"],
            }
            for row in rows
        ]
    raise FinanceError("Unknown finances table.")


def import_sales_rows(db, business_id, rows):
    if not rows:
        raise FinanceError("The import file has no sale rows.")
    if len(rows) > 2000:
        raise FinanceError("A sales import can contain at most 2,000 lines.")
    groups = {}
    product_totals = {}
    for row_number, row in enumerate(rows, start=2):
        reference = _required(row["sale_ref"], f"Sale reference on row {row_number}")
        if len(reference) > 100:
            raise FinanceError(f"Sale reference on row {row_number} is too long.")
        sold_at = _record_date(row["sold_at"][:10], "sale date")
        if sold_at is None:
            raise FinanceError(f"Sale date on row {row_number} is required.")
        method = (row["payment_method"] or "").strip().lower()
        if method not in PAYMENT_METHODS:
            raise FinanceError(f"Choose a valid payment method on row {row_number}.")
        note = (row["note"] or "").strip() or None
        if note and len(note) > 200:
            raise FinanceError(f"Sale note on row {row_number} is too long.")
        name = _required(row["item_name"], f"Item name on row {row_number}")
        quantity = parse_int(row["quantity"], f"Quantity on row {row_number}", minimum=1)
        unit_price = parse_money(row["unit_price"], f"Unit price on row {row_number}")
        unit_cost = parse_money(row["unit_cost"] or "0", f"Unit cost on row {row_number}")
        sku = (row["sku"] or "").strip().upper()
        product_id = None
        if sku:
            product = db.execute(
                "SELECT id FROM products WHERE business_id=? AND sku=? AND is_active=1",
                (business_id, sku),
            ).fetchone()
            if product is None:
                raise FinanceError(
                    f"SKU {sku!r} on row {row_number} is not an active item at this location."
                )
            product_id = product["id"]
            product_totals[product_id] = product_totals.get(product_id, 0) + quantity
        sale_info = (sold_at, method, note)
        if reference in groups and groups[reference]["info"] != sale_info:
            raise FinanceError(f"Sale {reference!r} has inconsistent receipt details.")
        group = groups.setdefault(reference, {"info": sale_info, "lines": []})
        if len(group["lines"]) >= MAX_LINES:
            raise FinanceError(f"Sale {reference!r} has more than {MAX_LINES} item lines.")
        group["lines"].append({
            "product_id": product_id, "name": name, "quantity": quantity,
            "price": unit_price, "cost": unit_cost,
        })

    for product_id, quantity in product_totals.items():
        stock = db.execute(
            "SELECT current_inventory FROM products WHERE id=? AND business_id=?",
            (product_id, business_id),
        ).fetchone()
        if stock is None or stock["current_inventory"] < quantity:
            raise InsufficientStock("The imported sales exceed current stock; no rows were imported.")

    for reference, group in groups.items():
        already = db.execute(
            "SELECT 1 FROM sales WHERE business_id=? AND (import_ref=? "
            "OR (import_ref IS NULL AND CAST(id AS TEXT)=? AND date(sold_at)=date(?)))",
            (business_id, reference, reference, group["info"][0]),
        ).fetchone()
        if already:
            raise FinanceError(
                f"Sale {reference!r} is already recorded at this location; "
                "no rows were imported."
            )

    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            for product_id, quantity in product_totals.items():
                stock = db.execute(
                    "SELECT current_inventory FROM products WHERE id=? AND business_id=?",
                    (product_id, business_id),
                ).fetchone()
                if stock is None or stock["current_inventory"] < quantity:
                    raise InsufficientStock(
                        "The imported sales exceed current stock; no rows were imported."
                    )
            for reference, group in groups.items():
                sold_at, method, note = group["info"]
                lines = group["lines"]
                total = sum(line["quantity"] * line["price"] for line in lines)
                cursor = db.execute(
                    "INSERT INTO sales "
                    "(business_id, sold_at, total_cents, payment_method, note, import_ref) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (business_id, sold_at, total, method, note, reference),
                )
                sale_id = cursor.lastrowid
                for line in lines:
                    db.execute(
                        "INSERT INTO sale_items "
                        "(sale_id, product_id, name, quantity, unit_price_cents, "
                        "unit_cost_cents, line_total_cents) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            sale_id, line["product_id"], line["name"], line["quantity"],
                            line["price"], line["cost"], line["quantity"] * line["price"],
                        ),
                    )
                    if line["product_id"] is not None:
                        _write_movement(
                            db, business_id, line["product_id"], -line["quantity"],
                            "sale", "import", None,
                        )
    except sqlite3.IntegrityError as error:
        if "current_inventory" in str(error):
            raise InsufficientStock(
                "The imported sales exceed current stock; no rows were imported."
            ) from None
        raise
    return len(groups)


def import_expense_rows(db, business_id, rows):
    if not rows:
        raise FinanceError("The import file has no expense rows.")
    if len(rows) > 2000:
        raise FinanceError("An expense import can contain at most 2,000 rows.")
    prepared = []
    for row_number, row in enumerate(rows, start=2):
        spent_at = _record_date(row["spent_at"][:10], "expense date")
        category = _required(row["category"], f"Category on row {row_number}")
        note = (row["note"] or "").strip() or None
        amount = parse_money(row["amount"], f"Amount on row {row_number}")
        if spent_at is None or amount == 0:
            raise FinanceError(f"Expense date and a non-zero amount are required on row {row_number}.")
        if note and len(note) > 200:
            raise FinanceError(f"Expense note on row {row_number} is too long.")
        prepared.append((business_id, category, amount, spent_at, note))
    with db:
        db.executemany(
            "INSERT INTO expenses (business_id, category, amount_cents, spent_at, note) "
            "VALUES (?, ?, ?, ?, ?)",
            prepared,
        )
    return len(prepared)


def import_pricing_rows(db, business_id, rows):
    if not rows:
        raise FinanceError("The import file has no pricing rows.")
    prepared = []
    seen = set()
    for row_number, row in enumerate(rows, start=2):
        sku = _required(row["sku"], f"SKU on row {row_number}").upper()
        if sku in seen:
            raise FinanceError(f"Duplicate SKU {sku!r} in the import file.")
        seen.add(sku)
        price = parse_money(row["price"], f"Price on row {row_number}")
        product = db.execute(
            "SELECT id FROM products WHERE business_id=? AND sku=? AND is_active=1",
            (business_id, sku),
        ).fetchone()
        if product is None:
            raise FinanceError(f"SKU {sku!r} on row {row_number} is not an active item here.")
        prepared.append((price, product["id"], business_id))
    with db:
        db.executemany(
            "UPDATE products SET price_cents=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND business_id=?",
            prepared,
        )
    return len(prepared)


def import_inventory_rows(db, business_id, rows):
    if not rows:
        raise FinanceError("The import file has no inventory rows.")
    if len(rows) > 500:
        raise FinanceError("An inventory import can contain at most 500 rows.")
    prepared = []
    seen = set()
    for row_number, row in enumerate(rows, start=2):
        try:
            sku = inventory_service.normalise_sku(row["sku"])
            name = _required(row["name"], f"Name on row {row_number}")
            price = parse_money(row["price"], f"Price on row {row_number}")
            cost = parse_money(row["cost"], f"Cost on row {row_number}")
            quantity = parse_int(row["current_stock"], f"Current stock on row {row_number}", minimum=0)
            reorder = parse_int(row["reorder_point"], f"Reorder point on row {row_number}", minimum=0)
        except FinanceError as error:
            raise FinanceError(f"Row {row_number}: {error}") from None
        if sku in seen:
            raise FinanceError(f"Duplicate SKU {sku!r} in the import file.")
        seen.add(sku)
        if db.execute(
            "SELECT 1 FROM products WHERE business_id=? AND sku=?",
            (business_id, sku),
        ).fetchone():
            raise FinanceError(f"SKU {sku!r} already exists at this location; no rows were imported.")
        prepared.append((sku, name, price, cost, quantity, reorder))
    with db:
        for sku, name, price, cost, quantity, reorder in prepared:
            product_id = db.execute(
                "INSERT INTO products "
                "(business_id, sku, name, price_cents, cost_cents, reorder_point) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (business_id, sku, name, price, cost, reorder),
            ).lastrowid
            if quantity:
                _write_movement(
                    db, business_id, product_id, quantity, "import", "table-import", None
                )
    return len(prepared)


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
        f"AND strftime('%Y-%m', {date_column}) = strftime('%Y-%m', 'now', 'localtime', ?)",
        (business_id, f"{offset} months"),
    ).fetchone()[0]


def _stock_purchases(db, business_id, offset):
    """Stock purchase expenses for this month (offset 0) or an earlier one."""
    return db.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM expenses "
        "WHERE business_id = ? AND category = ? "
        "AND strftime('%Y-%m', spent_at) = strftime('%Y-%m', 'now', 'localtime', ?)",
        (business_id, STOCK_PURCHASE, f"{offset} months"),
    ).fetchone()[0]


def percent_change(current, previous):
    """Change from previous to current, or None when there's nothing to compare."""
    if not previous:
        return None
    return round((current - previous) / previous * 100, 1)


def finances_summary(db, business_id):
    wage_by_month = wage_costs_by_month(db, business_id)
    current_month = db.execute(
        "SELECT strftime('%Y-%m', 'now', 'localtime')"
    ).fetchone()[0]
    previous_month = db.execute(
        "SELECT strftime('%Y-%m', 'now', 'localtime', '-1 month')"
    ).fetchone()[0]
    wages_this = wage_by_month.get(current_month, {}).get("amount_cents", 0)
    wages_last = wage_by_month.get(previous_month, {}).get("amount_cents", 0)
    hours_this = wage_by_month.get(current_month, {}).get("hours_worked", 0)
    sales_this = _month_total(db, "sales", "total_cents", "sold_at", business_id, 0)
    sales_last = _month_total(db, "sales", "total_cents", "sold_at", business_id, -1)
    recorded_expenses_this = _month_total(
        db, "expenses", "amount_cents", "spent_at", business_id, 0
    )
    expenses_this = recorded_expenses_this + wages_this
    stock_this = _stock_purchases(db, business_id, 0)
    stock_last = _stock_purchases(db, business_id, -1)
    cost_this = db.execute(
        "SELECT COALESCE(SUM(i.quantity * i.unit_cost_cents), 0) "
        "FROM sale_items i JOIN sales s ON s.id=i.sale_id "
        "WHERE s.business_id=? "
        "AND strftime('%Y-%m', s.sold_at)=strftime('%Y-%m', 'now', 'localtime')",
        (business_id,),
    ).fetchone()[0]
    cost_last = db.execute(
        "SELECT COALESCE(SUM(i.quantity * i.unit_cost_cents), 0) "
        "FROM sale_items i JOIN sales s ON s.id=i.sale_id "
        "WHERE s.business_id=? "
        "AND strftime('%Y-%m', s.sold_at)=strftime('%Y-%m', 'now', 'localtime', '-1 months')",
        (business_id,),
    ).fetchone()[0]

    sale_count = db.execute(
        "SELECT COUNT(*) FROM sales WHERE business_id = ? "
        "AND strftime('%Y-%m', sold_at) = strftime('%Y-%m', 'now', 'localtime')",
        (business_id,),
    ).fetchone()[0]

    top = db.execute(
        "SELECT i.name, SUM(i.quantity) AS units, SUM(i.line_total_cents) AS revenue_cents "
        "FROM sale_items i JOIN sales s ON s.id = i.sale_id "
        "WHERE s.business_id = ? "
        "GROUP BY i.name ORDER BY units DESC, i.name LIMIT 5",
        (business_id,),
    ).fetchall()
    trend = db.execute(
        "WITH months(month) AS ("
        "SELECT date('now', 'localtime', 'start of month', '-5 months') "
        "UNION ALL SELECT date(month, '+1 month') FROM months "
        "WHERE month < date('now', 'localtime', 'start of month')) "
        "SELECT months.month, "
        "COALESCE((SELECT SUM(total_cents) FROM sales WHERE business_id=? "
        "AND strftime('%Y-%m', sold_at)=strftime('%Y-%m', months.month)), 0) sales_cents, "
        "COALESCE((SELECT SUM(amount_cents) FROM expenses WHERE business_id=? "
        "AND strftime('%Y-%m', spent_at)=strftime('%Y-%m', months.month)), 0) expenses_cents, "
        "COALESCE((SELECT SUM(i.quantity * i.unit_cost_cents) "
        "FROM sale_items i JOIN sales s ON s.id=i.sale_id "
        "WHERE s.business_id=? AND strftime('%Y-%m', s.sold_at)="
        "strftime('%Y-%m', months.month)), 0) cost_cents, "
        "COALESCE((SELECT SUM(amount_cents) FROM expenses WHERE business_id=? "
        "AND category=? "
        "AND strftime('%Y-%m', spent_at)=strftime('%Y-%m', months.month)), 0) stock_cents "
        "FROM months ORDER BY months.month",
        (business_id, business_id, business_id, business_id, STOCK_PURCHASE),
    ).fetchall()
    expense_breakdown_rows = db.execute(
        "SELECT category, SUM(amount_cents) AS amount_cents FROM expenses "
        "WHERE business_id=? AND strftime('%Y-%m', spent_at)=strftime('%Y-%m', 'now', 'localtime') "
        "GROUP BY category ORDER BY amount_cents DESC, category",
        (business_id,),
    ).fetchall()
    expense_breakdown_totals = {
        row["category"]: row["amount_cents"] for row in expense_breakdown_rows
    }
    if wages_this:
        expense_breakdown_totals["Wages"] = (
            expense_breakdown_totals.get("Wages", 0) + wages_this
        )
    expense_breakdown = [
        {"category": category, "amount_cents": amount_cents}
        for category, amount_cents in sorted(
            expense_breakdown_totals.items(),
            key=lambda item: (-item[1], item[0]),
        )
    ]
    payment_breakdown = db.execute(
        "SELECT payment_method, SUM(total_cents) AS total_cents FROM sales "
        "WHERE business_id=? AND strftime('%Y-%m', sold_at)=strftime('%Y-%m', 'now', 'localtime') "
        "GROUP BY payment_method ORDER BY total_cents DESC, payment_method",
        (business_id,),
    ).fetchall()
    top_items = [dict(row) for row in top]
    max_units = max((item["units"] for item in top_items), default=0)
    for item in top_items:
        item["share_percent"] = (
            max(1, round(item["units"] * 100 / max_units)) if max_units else 0
        )
    profit_this = sales_this - (expenses_this - stock_this) - cost_this
    recorded_expenses_last = _month_total(
        db, "expenses", "amount_cents", "spent_at", business_id, -1
    )
    profit_last = (sales_last - (recorded_expenses_last - stock_last)
                   - wages_last - cost_last)

    return {
        "sales_this_month_cents": sales_this,
        "sales_last_month_cents": sales_last,
        "sales_change_percent": percent_change(sales_this, sales_last),
        "expenses_this_month_cents": expenses_this,
        "recorded_expenses_this_month_cents": recorded_expenses_this,
        "wage_expenses_this_month_cents": wages_this,
        "hours_worked_this_month": hours_this,
        "cost_of_goods_this_month_cents": cost_this,
        "profit_this_month_cents": profit_this,
        "profit_last_month_cents": profit_last,
        "profit_change_percent": (
            percent_change(profit_this, profit_last)
            if profit_this > 0 and profit_last > 0 else None
        ),
        "sale_count_this_month": sale_count,
        "top_items": top_items,
        "expense_breakdown": [dict(row) for row in expense_breakdown],
        "payment_breakdown": [dict(row) for row in payment_breakdown],
        "monthly_trend": [
            {
                "month": row["month"],
                "sales_cents": row["sales_cents"],
                "expenses_cents": row["expenses_cents"],
                "wages_cents": wage_by_month.get(
                    row["month"][:7], {}
                ).get("amount_cents", 0),
                "hours_worked": wage_by_month.get(
                    row["month"][:7], {}
                ).get("hours_worked", 0),
                "cost_cents": row["cost_cents"],
                "total_expenses_cents": (
                    row["expenses_cents"] - row["stock_cents"]
                    + wage_by_month.get(
                        row["month"][:7], {}
                    ).get("amount_cents", 0)
                    + row["cost_cents"]
                ),
                "net_cents": (
                    row["sales_cents"] - (row["expenses_cents"] - row["stock_cents"])
                    - wage_by_month.get(
                        row["month"][:7], {}
                    ).get("amount_cents", 0)
                    - row["cost_cents"]
                ),
            }
            for row in trend
        ],
    }
