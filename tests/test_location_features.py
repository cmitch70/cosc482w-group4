import io
import csv
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app
from inventory.db import connect
from inventory.service import get_product
from employees.service import EMPLOYEE_TRANSFER_HEADERS
from PIL import Image


class LocationFeatureTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.database = os.path.join(self.temp_dir.name, "locations.db")
        self.app = create_app({
            "TESTING": True,
            "DATABASE": self.database,
            "PRODUCT_IMAGE_FOLDER": os.path.join(self.temp_dir.name, "product_images"),
            "WTF_CSRF_ENABLED": False,
        })
        self.client = self.app.test_client()
        db = connect(self.database)
        with db:
            db.execute(
                "INSERT INTO businesses (id, name, type) VALUES (1, 'Main', 'retail')"
            )
        db.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_inventory_csv_enforces_exact_order_and_custom_fields(self):
        self.client.post("/inventory/columns", data={"name": "Color"})
        bad_csv = b"name,sku,price,cost,current_inventory,reorder_point,Color\nThing,SKU-1,2,1,3,1,red\n"
        response = self.client.post(
            "/inventory/import",
            data={"csv_file": (io.BytesIO(bad_csv), "inventory.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"exact order", response.data)

        good_csv = b"sku,name,price,cost,current_inventory,reorder_point,Color\nSKU-1,Thing,2.00,1.00,3,1,red\n"
        response = self.client.post(
            "/inventory/import",
            data={"csv_file": (io.BytesIO(good_csv), "inventory.csv")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(b"Imported 1 products", response.data)
        self.assertIn(b"Thing", self.client.get("/inventory/?q=red").data)
        self.assertIn(b"Thing", self.client.get("/inventory/?q=3").data)
        db = connect(self.database)
        product = get_product(db, 1, 1)
        self.assertEqual(product["current_inventory"], 3)
        db.close()

    def test_location_switch_scopes_data_and_delete_removes_location(self):
        self.client.post("/inventory/products/new", data={
            "sku": "MAIN-1", "name": "Main item", "price": "4", "cost": "2",
        })
        response = self.client.post(
            "/business/locations",
            data={"name": "Second", "type": "retail"},
            follow_redirects=True,
        )
        self.assertIn(b"Second", response.data)
        self.assertNotIn(b"MAIN-1", self.client.get("/inventory/").data)

        db = connect(self.database)
        second = db.execute(
            "SELECT id FROM businesses WHERE name='Second'"
        ).fetchone()
        second_id = second["id"]
        db.close()
        self.client.post("/inventory/products/new", data={
            "sku": "SECOND-1", "name": "Second item", "price": "4", "cost": "2",
        })
        db = connect(self.database)
        product_id = db.execute(
            "SELECT id FROM products WHERE sku='SECOND-1'"
        ).fetchone()["id"]
        db.close()
        self.client.post(f"/inventory/products/{product_id}/adjust", data={
            "mode": "receive", "amount": "5",
        })
        db = connect(self.database)
        with db:
            db.execute(
                "INSERT INTO sales (business_id, total_cents) VALUES (?, 400)",
                (second_id,),
            )
            sale_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute(
                "INSERT INTO sale_items "
                "(sale_id, product_id, name, quantity, unit_price_cents, line_total_cents) "
                "VALUES (?, ?, 'Second item', 1, 400, 400)",
                (sale_id, product_id),
            )
            db.execute(
                "INSERT INTO expenses (business_id, category, amount_cents) VALUES (?, 'Rent', 100)",
                (second_id,),
            )
            db.execute(
                "INSERT INTO employees (business_id, name, position) VALUES (?, 'Second employee', 'Clerk')",
                (second_id,),
            )
            employee_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute(
                "INSERT INTO employee_time_entries "
                "(business_id, employee_id, work_date, clock_in, clock_out) "
                "VALUES (?, ?, '2026-01-01', '09:00', '17:00')",
                (second_id, employee_id),
            )
        db.close()
        self.client.post("/business/switch", data={"business_id": "1"})
        self.assertIn(b"MAIN-1", self.client.get("/inventory/").data)
        self.assertIsNotNone(second)

        self.client.post(
            f"/business/locations/{second['id']}/delete",
            follow_redirects=True,
        )
        db = connect(self.database)
        self.assertIsNone(db.execute(
            "SELECT 1 FROM businesses WHERE id=?", (second["id"],)
        ).fetchone())
        self.assertIsNone(db.execute(
            "SELECT 1 FROM products WHERE sku='SECOND-1'"
        ).fetchone())
        self.assertIsNone(db.execute(
            "SELECT 1 FROM employees WHERE name='Second employee'"
        ).fetchone())
        db.close()

    def test_analysis_prompt_uses_only_the_selected_location(self):
        self.client.post("/inventory/products/new", data={
            "sku": "MAIN-AI", "name": "Main item", "price": "11.11", "cost": "2",
        })
        self.client.post("/business/locations", data={
            "name": "Second", "type": "retail",
        })
        self.client.post("/inventory/products/new", data={
            "sku": "SECOND-AI", "name": "Second item", "price": "4", "cost": "2",
        })

        db = connect(self.database)
        main_product_id = db.execute(
            "SELECT id FROM products WHERE sku='MAIN-AI'"
        ).fetchone()["id"]
        second = db.execute(
            "SELECT id FROM businesses WHERE name='Second'"
        ).fetchone()
        second_product_id = db.execute(
            "SELECT id FROM products WHERE sku='SECOND-AI'"
        ).fetchone()["id"]
        with db:
            for business_id, product_id, name, amount, expense in (
                (1, main_product_id, "Main item", 1111, "Main-only expense"),
                (second["id"], second_product_id, "Second item", 400, "Second-only expense"),
            ):
                db.execute(
                    "INSERT INTO sales (business_id, total_cents) VALUES (?, ?)",
                    (business_id, amount),
                )
                sale_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                db.execute(
                    "INSERT INTO sale_items "
                    "(sale_id, product_id, name, quantity, unit_price_cents, line_total_cents) "
                    "VALUES (?, ?, ?, 1, ?, ?)",
                    (sale_id, product_id, name, amount, amount),
                )
                db.execute(
                    "INSERT INTO expenses (business_id, category, amount_cents) "
                    "VALUES (?, ?, 100)",
                    (business_id, expense),
                )
            db.execute(
                "INSERT INTO employees (business_id, name, position) "
                "VALUES (1, 'Main employee one', 'Clerk'), "
                "(1, 'Main employee two', 'Clerk'), "
                "(?, 'Second employee', 'Clerk')",
                (second["id"],),
            )
        db.close()

        self.client.post("/business/switch", data={
            "business_id": str(second["id"]),
        })
        captured = {}

        class FakeModels:
            def generate_content(self, *, model, contents):
                captured["prompt"] = contents
                return SimpleNamespace(text="Mocked analysis")

        class FakeClient:
            def __init__(self, *, api_key):
                self.models = FakeModels()

            def close(self):
                pass

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "dashboard.service.genai.Client", FakeClient
        ):
            response = self.client.post(
                "/dashboard/analyze", follow_redirects=True
            )

        self.assertIn(b"Mocked analysis", response.data)
        prompt = captured["prompt"]
        self.assertIn('"name": "Second"', prompt)
        self.assertIn("Second item", prompt)
        self.assertNotIn("Main item", prompt)
        self.assertIn("Second-only expense", prompt)
        self.assertNotIn("Main-only expense", prompt)
        self.assertIn('"sales_dollars": 4.0', prompt)
        self.assertNotIn('"sales_dollars": 11.11', prompt)
        self.assertIn('"total_employees": 1', prompt)

    def test_pay_time_records_are_location_scoped_and_editable(self):
        db = connect(self.database)
        with db:
            db.execute(
                "INSERT INTO employees (business_id, name, position) "
                "VALUES (1, 'Alex Smith', 'Associate')"
            )
        db.close()

        page = self.client.get("/employees/pay-time")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Pay, Time &amp; Leave", page.data)

        self.client.post("/employees/time/add", data={
            "employee_id": "1", "work_date": "2025-03-01",
            "clock_in": "09:00", "clock_out": "17:00",
            "overtime_minutes": "30", "project": "Receiving",
        })
        db = connect(self.database)
        entry = db.execute(
            "SELECT id FROM employee_time_entries WHERE employee_id=1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(entry)
        self.client.post(f"/employees/time/{entry['id']}/edit", data={
            "employee_id": "1", "work_date": "2025-03-01",
            "clock_in": "08:00", "clock_out": "17:00",
            "overtime_minutes": "60", "project": "Stock",
        })
        page = self.client.get("/employees/pay-time")
        self.assertIn(b"60 min", page.data)

        self.client.post("/employees/leave/add", data={
            "employee_id": "1", "leave_type": "PTO",
            "start_date": "2025-04-01", "end_date": "2025-04-02",
            "hours": "8", "status": "Booked",
        })
        self.assertIn(b"Booked", self.client.get("/employees/pay-time").data)

    def test_employee_profile_saves_onboarding_and_compensation_fields(self):
        response = self.client.post("/employees/add", data={
            "first_name": "Jamie", "middle_name": "", "last_name": "Taylor",
            "birth_date": "1990-01-01", "phone": "555-555-5555",
            "email": "jamie@example.com", "position": "Associate",
            "employment_type": "Full-time", "hourly_rate": "18.50",
            "hire_date": "2020-01-01", "address_line1": "1 Main Street",
            "address_line2": "", "city": "Richmond", "state": "Virginia",
            "zip_code": "23220", "personal_email": "private@example.com",
            "emergency_contact_name": "Pat Taylor",
            "emergency_contact_phone": "555-555-1212",
            "emergency_contact_relationship": "Parent",
            "onboarding_forms": "Complete", "pay_frequency": "Biweekly",
            "bonus": "250.00", "pto_hours": "12.5",
        })
        self.assertEqual(response.status_code, 302)
        db = connect(self.database)
        employee = db.execute(
            "SELECT * FROM employees WHERE first_name='Jamie'"
        ).fetchone()
        db.close()
        self.assertEqual(employee["personal_email"], "private@example.com")
        self.assertEqual(employee["onboarding_forms"], "Complete")
        self.assertEqual(employee["pay_frequency"], "Biweekly")
        self.assertEqual(employee["bonus_cents"], 25000)
        self.assertEqual(employee["pto_hours"], 12.5)

    def test_employee_add_form_is_a_separate_page(self):
        employee_page = self.client.get("/employees/")
        employee_html = employee_page.data.decode()
        self.assertIn('href="/employees/add"', employee_html)
        self.assertNotIn('name="first_name"', employee_html)
        self.assertLess(
            employee_html.index(">Total Employees</span>"),
            employee_html.index(">Current Employees</span>"),
        )
        self.assertLess(
            employee_html.index(">Current Employees</span>"),
            employee_html.index(">Former Employees</span>"),
        )
        self.assertLess(
            employee_html.index(">Former Employees</span>"),
            employee_html.index("Current Employees ("),
        )

        add_page = self.client.get("/employees/add")
        self.assertEqual(add_page.status_code, 200)
        self.assertIn(b"name=\"first_name\"", add_page.data)
        self.assertIn(b"Cancel", add_page.data)
        self.assertNotIn(b"Current Employees (", add_page.data)

    def test_dashboard_analysis_card_posts_to_analysis_without_lower_sections(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'action="/dashboard/analyze"', page.data)
        self.assertIn(b'name="csrf_token"', page.data)
        self.assertNotIn(b"Business Reports", page.data)
        self.assertNotIn(b"AI Business Analysis", page.data)

    def test_venturesuite_branding_is_used_in_layout(self):
        page = self.client.get("/")
        self.assertIn(b"<title>Dashboard | VentureSuite</title>", page.data)
        self.assertGreaterEqual(page.data.count(b"VentureSuite"), 3)
        self.assertNotIn(b"Business Manager", page.data)

    def test_analysis_results_are_presented_above_dashboard_stats(self):
        with patch(
            "dashboard.routes.service.analyze",
            return_value="# Sales & Finance\nSelected location summary.",
        ):
            response = self.client.post(
                "/dashboard/analyze", follow_redirects=True
            )

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertLess(
            html.index('class="analysis-results"'),
            html.index('class="dashboard-kpis"'),
        )
        self.assertIn("AI-generated insights", html)
        self.assertIn("Selected location summary.", html)
        self.assertIn("AI recommendations may be inaccurate", html)

    def test_finance_navigation_appears_on_each_finance_page(self):
        finance_pages = (
            "/finances/",
            "/finances/sales",
            "/finances/sales/new",
            "/finances/pricing",
            "/finances/inventory",
            "/finances/expenses",
        )
        finance_links = (
            'href="/finances/"',
            'href="/finances/sales"',
            'href="/finances/pricing"',
            'href="/finances/expenses"',
            'href="/finances/inventory"',
        )

        for path in finance_pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn('aria-label="Finance pages"', html)
                for link in finance_links:
                    self.assertIn(link, html)
                finance_nav = html.split(
                    '<nav class="finance-breadcrumbs"', 1
                )[1].split("</nav>", 1)[0]
                link_positions = [finance_nav.index(link) for link in finance_links]
                self.assertEqual(link_positions, sorted(link_positions))
                self.assertNotIn('href="/finances/sales/new"', finance_nav)
                if path == "/finances/":
                    self.assertNotIn(b'class="module-action-card"', response.data)

    def test_finance_inventory_search_uses_shared_products_and_stock(self):
        self.client.post("/inventory/products/new", data={
            "sku": "SHARED-1", "name": "Shared item", "price": "8.50", "cost": "3.25",
            "reorder_point": "4",
        })
        self.client.post("/inventory/products/1/adjust", data={
            "mode": "receive", "amount": "4",
        })

        page = self.client.get("/finances/inventory?q=SHARED-1")

        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Shared item", page.data)
        self.assertIn(b"$8.50", page.data)
        self.assertIn(b"low", page.data)
        self.assertNotIn(b"SHARED-1", self.client.get("/finances/inventory?q=missing").data)
        self.assertIn(b"Shared item", self.client.get("/finances/pricing?q=Shared").data)

    def test_finance_inventory_edit_stays_inside_finances_when_inventory_is_gated(self):
        self.client.post("/inventory/products/new", data={
            "sku": "EDIT-1", "name": "Editable item", "price": "8.50", "cost": "3.25",
            "reorder_point": "4",
        })
        db = connect(self.database)
        product_id = db.execute(
            "SELECT id FROM products WHERE sku='EDIT-1'"
        ).fetchone()["id"]
        with db:
            db.execute("UPDATE businesses SET type='service' WHERE id=1")
        db.close()

        self.assertEqual(self.client.get(f"/inventory/products/{product_id}/edit").status_code, 404)
        self.assertEqual(self.client.get("/inventory/static/inventory.css").status_code, 200)
        page = self.client.get(f"/finances/inventory/{product_id}/edit")

        self.assertEqual(page.status_code, 200)
        self.assertIn(f'action="/finances/inventory/{product_id}/edit"'.encode(), page.data)
        self.assertIn(b"Edit Editable item", page.data)

        response = self.client.post(
            f"/finances/inventory/{product_id}/edit",
            data={
                "name": "Updated item", "price": "9.50", "cost": "4.00",
                "reorder_point": "5", "is_active": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/finances/inventory")
        db = connect(self.database)
        product = get_product(db, 1, product_id)
        self.assertEqual(product["name"], "Updated item")
        self.assertEqual(product["price_cents"], 950)
        db.close()

    def test_finance_transfer_buttons_open_format_dialogs(self):
        page = self.client.get("/finances/inventory")
        html = page.get_data(as_text=True)

        self.assertIn('data-bs-target="#transfer-export-inventory"', html)
        self.assertIn('data-bs-target="#transfer-import-inventory"', html)
        self.assertIn('id="transfer-import-file-inventory"', html)
        self.assertIn("Confirm export", html)
        self.assertIn("Confirm import", html)
        self.assertIn("Cancel", html)
        self.assertIn('class="fin-search-form"', html)

    def test_finance_csv_import_validates_headers_and_applies_expenses(self):
        invalid = b"category,spent_at,note,amount\nRent,2026-03-01,March,100\n"
        response = self.client.post(
            "/finances/tables/expenses/import",
            data={"format": "csv", "file": (io.BytesIO(invalid), "expenses.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn(b"Correct format, in order: spent_at, category, note, amount", response.data)
        db = connect(self.database)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM expenses").fetchone()[0], 0)
        db.close()

        valid = b"spent_at,category,note,amount\n2026-03-01,Utilities,Power bill,12.50\n"
        response = self.client.post(
            "/finances/tables/expenses/import",
            data={"format": "csv", "file": (io.BytesIO(valid), "expenses.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn(b"Imported 1 expenses", response.data)
        self.assertIn(b"Power bill", self.client.get("/finances/expenses?q=Power").data)

    def test_employee_csv_import_creates_profile_and_related_records(self):
        row = dict.fromkeys(EMPLOYEE_TRANSFER_HEADERS, "")
        row.update({
            "name": "Taylor Sample", "first_name": "Taylor", "last_name": "Sample",
            "position": "Clerk", "employment_type": "Full-time", "hourly_rate_cents": "1850",
            "email": "taylor.sample@example.test", "phone": "555-555-0101",
            "birth_date": "1990-01-01", "hire_date": "2020-01-01",
            "address_line1": "1 Main Street", "city": "Montgomery",
            "state": "Alabama", "zip_code": "36101", "background_check_authorized": "0",
            "pay_frequency": "Hourly", "bonus_cents": "0", "pto_hours": "0",
            "sick_hours": "0", "active": "1",
        })
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(EMPLOYEE_TRANSFER_HEADERS)
        writer.writerow([row[column] for column in EMPLOYEE_TRANSFER_HEADERS])
        response = self.client.post(
            "/employees/tables/employees/import",
            data={"format": "csv", "file": (io.BytesIO(output.getvalue().encode()), "employees.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn(b"Imported 1 employee records", response.data)

        db = connect(self.database)
        employee = db.execute(
            "SELECT id, hourly_rate_cents FROM employees WHERE email=?",
            ("taylor.sample@example.test",),
        ).fetchone()
        self.assertIsNotNone(employee)
        self.assertEqual(employee["hourly_rate_cents"], 1850)
        db.close()

        time_csv = (
            b"employee_email,work_date,clock_in,clock_out,overtime_minutes,project\n"
            b"taylor.sample@example.test,2026-03-02,09:00,17:00,0,Opening shift\n"
        )
        response = self.client.post(
            "/employees/tables/time/import",
            data={"format": "csv", "file": (io.BytesIO(time_csv), "time.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn(b"Imported 1 attendance records", response.data)

    def test_employee_required_fields_are_marked_and_product_images_are_scoped(self):
        employee_form = self.client.get("/employees/add")
        self.assertIn(b'First Name <span class="required-mark"', employee_form.data)
        self.assertIn(b'Work Email Address <span class="required-mark"', employee_form.data)

        self.client.post("/inventory/products/new", data={
            "sku": "IMAGE-1", "name": "Photo item", "price": "8", "cost": "3",
        })
        png = io.BytesIO()
        Image.new("RGB", (1, 1), color="green").save(png, format="PNG")
        png.seek(0)
        saved = self.client.post(
            "/inventory/products/1/edit",
            data={
                "name": "Photo item", "price": "8", "cost": "3",
                "reorder_point": "0", "is_active": "1",
                "image": (png, "photo.png"),
            },
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn(b"Product saved", saved.data)
        image_response = self.client.get("/inventory/products/1/image")
        self.assertEqual(image_response.status_code, 200)
        image_response.close()
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_stock_notifications_distinguish_zero_and_low_stock(self):
        self.client.post("/inventory/products/new", data={
            "sku": "ALERT-1", "name": "Alert item", "price": "8", "cost": "3",
            "reorder_point": "2",
        })
        page = self.client.get("/").data
        self.assertIn(b"Stock running low: Alert item (0 left)", page)
        self.assertIn(b"class=\"stock-empty\"", page)

        self.client.post("/inventory/products/1/adjust", data={
            "mode": "receive", "amount": "2",
        })
        page = self.client.get("/").data
        self.assertIn(b"Stock running low: Alert item (2 left)", page)
        self.assertIn(b"class=\"stock-low\"", page)

    def test_corrupt_image_is_refused_not_a_server_error(self):
        image = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(image, "PNG")
        broken = bytearray(image.getvalue())
        broken[-20] ^= 0xFF  # flip a byte inside the image data: bad checksum
        response = self.client.post(
            "/inventory/products/new",
            data={"sku": "IMG-1", "name": "Pic", "price": "1", "cost": "0", "reorder_point": "0",
                  "image": (io.BytesIO(bytes(broken)), "pic.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"not a valid image", response.data)

    def test_deleting_a_location_confirms_it(self):
        self.client.post("/business/locations", data={"name": "Second", "type": "retail"})
        self.client.post("/business/switch", data={"business_id": 1})
        response = self.client.post("/business/locations/2/delete", follow_redirects=True)
        self.assertIn(b"Location and its records were deleted.", response.data)


if __name__ == "__main__":
    unittest.main()
