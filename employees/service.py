from datetime import date
from decimal import Decimal, InvalidOperation
import re


EMPLOYMENT_TYPES = (
    "Full-time", "Part-time", "Contract", "Temporary"
)

EXIT_REASONS = (
    "Resigned", "Terminated", "Laid off",
    "Contract ended", "Other"
)

VALID_STATES = {
    "Alabama", "Alaska", "Arizona", "Arkansas",
    "California", "Colorado", "Connecticut",
    "Delaware", "District of Columbia", "Florida",
    "Georgia", "Hawaii", "Idaho", "Illinois",
    "Indiana", "Iowa", "Kansas", "Kentucky",
    "Louisiana", "Maine", "Maryland",
    "Massachusetts", "Michigan", "Minnesota",
    "Mississippi", "Missouri", "Montana",
    "Nebraska", "Nevada", "New Hampshire",
    "New Jersey", "New Mexico", "New York",
    "North Carolina", "North Dakota", "Ohio",
    "Oklahoma", "Oregon", "Pennsylvania",
    "Rhode Island", "South Carolina",
    "South Dakota", "Tennessee", "Texas",
    "Utah", "Vermont", "Virginia", "Washington",
    "West Virginia", "Wisconsin", "Wyoming"
}

EMPLOYEE_COLUMNS = (
    "name", "first_name", "middle_name", "last_name",
    "position", "employment_type", "hourly_rate_cents",
    "email", "phone", "birth_date", "hire_date",
    "address_line1", "address_line2", "city",
    "state", "zip_code"
)


def list_employees(db, business_id):
    return db.execute(
        "SELECT * FROM employees WHERE business_id=? "
        "ORDER BY active DESC, last_name COLLATE NOCASE, "
        "first_name COLLATE NOCASE",
        (business_id,)
    ).fetchall()


def get_employee(db, business_id, employee_id):
    return db.execute(
        "SELECT * FROM employees WHERE business_id=? AND id=?",
        (business_id, employee_id)
    ).fetchone()


def parse_date(value, label, required=False):
    value = (value or "").strip()

    if not value:
        if required:
            raise ValueError(f"{label} is required.")
        return None

    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(
            f"Enter a valid {label.lower()}."
        ) from None

    if parsed.isoformat() != value:
        raise ValueError(
            f"Enter a valid {label.lower()}."
        )

    return parsed


def validate_notes(form):
    notes = (form.get("departure_notes") or "").strip()

    if len(notes) > 2000:
        raise ValueError(
            "Departure notes must be 2,000 characters or less."
        )

    return notes


def validate_employee(form):
    first = (form.get("first_name") or "").strip()
    middle = (form.get("middle_name") or "").strip()
    last = (form.get("last_name") or "").strip()
    position = (form.get("position") or "").strip()
    kind = (form.get("employment_type") or "").strip()
    email = (form.get("email") or "").strip()
    phone = (form.get("phone") or "").strip()

    address_line1 = (form.get("address_line1") or "").strip()
    address_line2 = (form.get("address_line2") or "").strip()
    city = (form.get("city") or "").strip()
    state = (form.get("state") or "").strip()
    zip_code = (form.get("zip_code") or "").strip()

    if not first or not last or not position:
        raise ValueError(
            "First name, last name, and position are required."
        )

    if any(
        len(value) > 100
        for value in (first, middle, last, position)
    ):
        raise ValueError(
            "Names and position must be 100 characters or less."
        )

    if kind not in EMPLOYMENT_TYPES:
        raise ValueError("Select a valid employment type.")

    if (
        not email
        or len(email) > 200
        or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
    ):
        raise ValueError("Enter a valid employee email address.")

    if (
        not phone
        or len(phone) > 30
        or len(re.findall(r"\d", phone)) < 7
    ):
        raise ValueError("Enter a valid employee phone number.")

    if not address_line1 or len(address_line1) > 200:
        raise ValueError("Enter a valid street address.")

    if len(address_line2) > 100:
        raise ValueError(
            "Apartment or suite must be 100 characters or less."
        )

    if not city or len(city) > 100:
        raise ValueError("Enter a valid city.")

    if state not in VALID_STATES:
        raise ValueError("Select a valid state.")

    if not re.fullmatch(r"\d{5}(?:-\d{4})?", zip_code):
        raise ValueError("Enter a valid ZIP code.")

    try:
        pay = Decimal(
            (form.get("hourly_rate") or "").strip()
        )

        if (
            not pay.is_finite()
            or pay < 0
            or pay > 100000
            or pay * 100 != (pay * 100).to_integral_value()
        ):
            raise ValueError()

        rate_cents = int(pay * 100)

    except (InvalidOperation, ValueError):
        raise ValueError(
            "Enter a valid hourly rate such as 18.50."
        ) from None

    hire = parse_date(
        form.get("hire_date"), "Hire date", required=True
    )

    birth = parse_date(
        form.get("birth_date"), "Date of birth", required=True
    )

    if hire > date.today():
        raise ValueError("Hire date cannot be in the future.")

    if birth >= date.today() or birth >= hire:
        raise ValueError(
            "Date of birth must be before hire date."
        )

    return {
        "name": " ".join(
            part for part in (first, middle, last) if part
        ),
        "first_name": first,
        "middle_name": middle,
        "last_name": last,
        "position": position,
        "employment_type": kind,
        "hourly_rate_cents": rate_cents,
        "email": email,
        "phone": phone,
        "birth_date": birth.isoformat(),
        "hire_date": hire.isoformat(),
        "address_line1": address_line1,
        "address_line2": address_line2,
        "city": city,
        "state": state,
        "zip_code": zip_code
    }


def add_employee(db, business_id, form):
    info = validate_employee(form)

    columns = ", ".join(("business_id", *EMPLOYEE_COLUMNS))
    placeholders = ", ".join(
        "?" for _ in range(len(EMPLOYEE_COLUMNS) + 1)
    )

    with db:
        db.execute(
            f"INSERT INTO employees ({columns}) "
            f"VALUES ({placeholders})",
            (
                business_id,
                *(info[column] for column in EMPLOYEE_COLUMNS)
            )
        )


def update_employee(db, business_id, employee_id, form):
    old = get_employee(db, business_id, employee_id)

    if old is None:
        raise ValueError("Employee not found.")

    info = validate_employee(form)

    end_date = old["end_date"]
    reason = old["departure_reason"]
    notes = old["departure_notes"]

    if not old["active"]:
        end = parse_date(
            form.get("end_date"), "End date", required=True
        )

        reason = (
            form.get("departure_reason") or ""
        ).strip()

        if reason not in EXIT_REASONS:
            raise ValueError("Select a departure reason.")

        if not (
            date.fromisoformat(info["hire_date"])
            <= end <= date.today()
        ):
            raise ValueError(
                "End date must be between hire date and today."
            )

        end_date = end.isoformat()
        notes = validate_notes(form)

    assignments = ", ".join(
        f"{column}=?" for column in EMPLOYEE_COLUMNS
    )

    with db:
        db.execute(
            f"UPDATE employees SET {assignments}, "
            "end_date=?, departure_reason=?, departure_notes=? "
            "WHERE business_id=? AND id=?",
            (
                *(info[column] for column in EMPLOYEE_COLUMNS),
                end_date,
                reason,
                notes,
                business_id,
                employee_id
            )
        )


def end_employment(db, business_id, employee_id, form):
    employee = get_employee(db, business_id, employee_id)

    if employee is None or not employee["active"]:
        raise ValueError(
            "Employee not found or already a former employee."
        )

    end = parse_date(
        form.get("end_date"), "End date", required=True
    )

    reason = (
        form.get("departure_reason") or ""
    ).strip()

    notes = validate_notes(form)

    if reason not in EXIT_REASONS:
        raise ValueError("Select a reason for leaving.")

    if end > date.today():
        raise ValueError("End date cannot be in the future.")

    if (
        employee["hire_date"]
        and end < date.fromisoformat(employee["hire_date"])
    ):
        raise ValueError(
            "End date cannot be before the hire date."
        )

    with db:
        db.execute(
            "UPDATE employees SET "
            "active=0, end_date=?, "
            "departure_reason=?, departure_notes=? "
            "WHERE business_id=? AND id=? AND active=1",
            (
                end.isoformat(),
                reason,
                notes,
                business_id,
                employee_id
            )
        )


def delete_employee(db, business_id, employee_id):
    employee = get_employee(db, business_id, employee_id)

    if employee is None:
        raise ValueError("Employee not found.")

    if employee["active"]:
        raise ValueError(
            "End employment before deleting this employee."
        )

    with db:
        db.execute(
            "DELETE FROM employees "
            "WHERE business_id=? AND id=? AND active=0",
            (business_id, employee_id)
        )