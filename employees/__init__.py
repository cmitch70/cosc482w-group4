from pathlib import Path
from flask import Blueprint, g, render_template
from inventory.db import get_db

employees_bp = Blueprint(
    "employees",
    __name__,
    url_prefix="/employees"
)


@employees_bp.before_request
def require_business():
    if g.business is None:
        return render_template("no_business.html", module_name="Employees")


def init_app(app):
    with app.app_context():
        db = get_db()

        schema = Path(__file__).with_name("schema.sql")
        db.executescript(schema.read_text(encoding="utf-8"))

        existing = {
            row["name"]
            for row in db.execute("PRAGMA table_info(employees)")
        }

        new_columns = {
            "first_name": "TEXT NOT NULL DEFAULT ''",
            "middle_name": "TEXT NOT NULL DEFAULT ''",
            "last_name": "TEXT NOT NULL DEFAULT ''",
            "department": "TEXT NOT NULL DEFAULT ''",
            "employment_type": "TEXT NOT NULL DEFAULT 'Full-time'",
            "email": "TEXT",
            "phone": "TEXT",
            "birth_date": "TEXT",
            "hire_date": "TEXT",
            "end_date": "TEXT",
            "departure_reason": "TEXT",
            "departure_notes": "TEXT NOT NULL DEFAULT ''",
            "address_line1": "TEXT NOT NULL DEFAULT ''",
            "address_line2": "TEXT NOT NULL DEFAULT ''",
            "city": "TEXT NOT NULL DEFAULT ''",
            "state": "TEXT NOT NULL DEFAULT ''",
            "zip_code": "TEXT NOT NULL DEFAULT ''",
            "personal_email": "TEXT NOT NULL DEFAULT ''",
            "emergency_contact_name": "TEXT NOT NULL DEFAULT ''",
            "emergency_contact_phone": "TEXT NOT NULL DEFAULT ''",
            "emergency_contact_relationship": "TEXT NOT NULL DEFAULT ''",
            "signed_contract": "TEXT NOT NULL DEFAULT ''",
            "job_description": "TEXT NOT NULL DEFAULT ''",
            "tax_withholding": "TEXT NOT NULL DEFAULT ''",
            "background_check_authorized": "INTEGER NOT NULL DEFAULT 0",
            "onboarding_forms": "TEXT NOT NULL DEFAULT ''",
            "equipment_setup": "TEXT NOT NULL DEFAULT ''",
            "initial_training": "TEXT NOT NULL DEFAULT ''",
            "pay_frequency": "TEXT NOT NULL DEFAULT 'Hourly'",
            "direct_deposit_status": "TEXT NOT NULL DEFAULT ''",
            "benefit_enrollments": "TEXT NOT NULL DEFAULT ''",
            "bonus_cents": "INTEGER NOT NULL DEFAULT 0",
            "pto_hours": "REAL NOT NULL DEFAULT 0",
            "sick_hours": "REAL NOT NULL DEFAULT 0",
            "remote_schedule": "TEXT NOT NULL DEFAULT ''",
        }

        for column, definition in new_columns.items():
            if column not in existing:
                db.execute(
                    f"ALTER TABLE employees ADD COLUMN {column} {definition}"
                )

        for person in db.execute(
            "SELECT id, name, first_name, last_name FROM employees"
        ).fetchall():

            if person["first_name"] or person["last_name"]:
                continue

            parts = (person["name"] or "").split()

            if not parts:
                continue

            first = parts[0]
            middle = " ".join(parts[1:-1]) if len(parts) > 2 else ""
            last = parts[-1] if len(parts) > 1 else ""

            db.execute(
                "UPDATE employees SET "
                "first_name=?, middle_name=?, last_name=? "
                "WHERE id=?",
                (first, middle, last, person["id"])
            )

        db.commit()

    app.register_blueprint(employees_bp)


from . import routes