# Finances module

Sales, pricing and expenses. Recording a sale also takes the items out of
stock through `inventory.service`, so the two modules never disagree.

Built to match `inventory/`: a Blueprint package with `models.sql`, `db.py`,
`service.py`, `routes.py`, its own `templates/` and `static/`, and unit tests
under `tests/finances/`.

## Installing it

Branch from `main`, drop `finances/` in at the project root and
`tests/finances/` next to `tests/inventory/`, then make three edits.

**1. `app.py`** — import it and start it after inventory:

```python
import finances                     # next to `import inventory`

    inventory.init_app(app)
    finances.init_app(app)          # AFTER inventory: our FKs point at its tables
```

**2. `app.py`** — delete the placeholder route, which the Blueprint replaces:

```python
    @app.route("/finances/")        # delete these three lines
    def finances():                 # (the name also shadows the module import)
        return render_template("finances.html")
```

**3. `templates/_layout.html`** — the sidebar link has to move to the Blueprint
endpoint, or the whole app 500s on `url_for`:

```diff
-<a href="{{ url_for('finances') }}"
-   class="sidebar-menu-link{% if current_endpoint == 'finances' %} active{% endif %}"
-   {% if current_endpoint == 'finances' %}aria-current="page"{% endif %}>
+<a href="{{ url_for('finances.overview') }}"
+   class="sidebar-menu-link{% if current_endpoint.startswith('finances.') %} active{% endif %}"
+   {% if current_endpoint.startswith('finances.') %}aria-current="page"{% endif %}>
```

Then delete `templates/finances.html` — this module brings its own pages, and
the landing page keeps the same card layout it had.

## Routes

| Route | What it does |
| --- | --- |
| `GET /finances/` | Overview: month totals, action cards, recent sales and expenses |
| `GET /finances/sales` | Every sale |
| `GET,POST /finances/sales/new` | Record a sale; stocked lines leave inventory |
| `GET /finances/sales/<id>` | One receipt |
| `GET,POST /finances/pricing` | Edit product prices in bulk |
| `GET /finances/expenses` | Expense list |
| `GET,POST /finances/expenses/new` | Add an expense |
| `POST /finances/expenses/<id>/delete` | Delete an expense |

## Schema

Follows `inventory/models.sql`: money in integer cents, timestamps as UTC text,
everything scoped by `business_id`.

- `sales` — id, business_id, sold_at, total_cents, payment_method, note
- `sale_items` — id, sale_id, product_id (NULL for a one-off line), name,
  quantity, unit_price_cents, line_total_cents
- `expenses` — id, business_id, category, amount_cents, spent_at, note

`sale_items` copies the product's name and price rather than looking them up,
so an old receipt stays correct after a product is renamed or repriced.

## How the stock link works

`service.record_sale` writes the sale, its lines and the stock movements in one
transaction. Each line with a `product_id` calls
`inventory.service._write_movement(..., reason="sale", source="ui")`, which
updates `products.current_inventory`, appends to `stock_movements` and queues
the channel sync — the same path the inventory UI uses.

If any line would take stock below zero, SQLite's
`CHECK (current_inventory >= 0)` fires and the whole sale rolls back: no
receipt, no lines, no movements. There are tests for exactly that.

**One ask for Gavin:** `_write_movement` is private, but its docstring says
"the caller must hold a transaction; this never commits", which is exactly what
a sale needs — `apply_movement` opens its own transaction and would commit a
half-written receipt. Renaming it to `write_movement` would make this a
supported call instead of reaching past the underscore.

## Tests

```
python -m unittest discover -s tests -t .
```

23 tests covering totals, price copying, one-off lines, oversell rollback,
business scoping, expense validation, bulk pricing and the month summary.
