from datetime import date, time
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
    "state", "zip_code", "personal_email", "emergency_contact_name",
    "emergency_contact_phone", "emergency_contact_relationship",
    "signed_contract", "job_description", "tax_withholding",
    "background_check_authorized", "onboarding_forms", "equipment_setup",
    "initial_training", "pay_frequency", "direct_deposit_status",
    "benefit_enrollments", "bonus_cents", "pto_hours", "sick_hours",
    "remote_schedule"
)

EMPLOYEE_TRANSFER_HEADERS = (
    "name", "first_name", "middle_name", "last_name", "position",
    "employment_type", "department", "hourly_rate_cents", "email", "phone",
    "birth_date", "hire_date", "address_line1", "address_line2", "city",
    "state", "zip_code", "personal_email", "emergency_contact_name",
    "emergency_contact_phone", "emergency_contact_relationship",
    "signed_contract", "job_description", "tax_withholding",
    "background_check_authorized", "onboarding_forms", "equipment_setup",
    "initial_training", "pay_frequency", "direct_deposit_status",
    "benefit_enrollments", "bonus_cents", "pto_hours", "sick_hours",
    "remote_schedule", "active", "end_date", "departure_reason",
    "departure_notes",
)
TIME_TRANSFER_HEADERS = (
    "employee_email", "work_date", "clock_in", "clock_out",
    "overtime_minutes", "project",
)
LEAVE_TRANSFER_HEADERS = (
    "employee_email", "leave_type", "start_date", "end_date", "hours", "status",
)


def employee_export_rows(db, business_id):
    rows = db.execute(
        "SELECT * FROM employees WHERE business_id=? "
        "ORDER BY active DESC, last_name COLLATE NOCASE, first_name COLLATE NOCASE",
        (business_id,),
    ).fetchall()
    return [
        {header: row[header] if row[header] is not None else "" for header in EMPLOYEE_TRANSFER_HEADERS}
        for row in rows
    ]


def time_export_rows(db, business_id):
    return [
        dict(row)
        for row in db.execute(
            "SELECT e.email AS employee_email, t.work_date, t.clock_in, t.clock_out, "
            "t.overtime_minutes, t.project FROM employee_time_entries t "
            "JOIN employees e ON e.id=t.employee_id "
            "WHERE t.business_id=? ORDER BY t.work_date, t.id",
            (business_id,),
        )
    ]


def leave_export_rows(db, business_id):
    return [
        dict(row)
        for row in db.execute(
            "SELECT e.email AS employee_email, l.leave_type, l.start_date, l.end_date, "
            "l.hours, l.status FROM employee_leave l "
            "JOIN employees e ON e.id=l.employee_id "
            "WHERE l.business_id=? ORDER BY l.start_date, l.id",
            (business_id,),
        )
    ]


def import_employee_rows(db, business_id, rows):
    if not rows:
        raise ValueError("The import file has no employee rows.")
    if len(rows) > 500:
        raise ValueError("An employee import can contain at most 500 rows.")
    prepared = []
    seen_emails = set()
    for row_number, row in enumerate(rows, start=2):
        form = dict(row)
        try:
            rate_value = Decimal(form["hourly_rate_cents"])
            bonus_value = Decimal(form["bonus_cents"])
            if (
                not rate_value.is_finite() or not bonus_value.is_finite()
                or rate_value != rate_value.to_integral_value()
                or bonus_value != bonus_value.to_integral_value()
                or rate_value < 0 or rate_value > 10_000_000
                or bonus_value < 0 or bonus_value > 1_000_000_000
            ):
                raise ValueError()
            rate_cents = int(rate_value)
            bonus_cents = int(bonus_value)
        except (TypeError, ValueError, InvalidOperation):
            raise ValueError(f"Row {row_number}: pay rate and bonus must be integer cents.") from None
        if rate_cents < 0 or bonus_cents < 0:
            raise ValueError(f"Row {row_number}: pay rate and bonus cannot be negative.")
        form["hourly_rate"] = f"{rate_cents / 100:.2f}"
        form["bonus"] = f"{bonus_cents / 100:.2f}"
        authorized = str(form["background_check_authorized"]).strip().casefold()
        if authorized not in {"", "0", "false", "no", "1", "true", "yes"}:
            raise ValueError(f"Row {row_number}: background_check_authorized must be 0 or 1.")
        form["background_check_authorized"] = (
            "on" if authorized in {"1", "true", "yes"} else ""
        )
        try:
            info = validate_employee(form)
            department = (form["department"] or "").strip()
            if len(department) > 100:
                raise ValueError("Department must be 100 characters or less.")
            active = int(form["active"])
            if active not in (0, 1):
                raise ValueError("Active must be 0 or 1.")
            end_date = parse_date(form["end_date"], "End date", required=not active)
            reason = (form["departure_reason"] or "").strip() or None
            notes = validate_notes(form)
            if not active and reason not in EXIT_REASONS:
                raise ValueError("Select a valid departure reason.")
        except (ValueError, KeyError) as error:
            raise ValueError(f"Row {row_number}: {error}") from None
        email_key = info["email"].casefold()
        if email_key in seen_emails or db.execute(
            "SELECT 1 FROM employees WHERE business_id=? AND email=? COLLATE NOCASE",
            (business_id, info["email"]),
        ).fetchone():
            raise ValueError(f"Row {row_number}: duplicate employee email in the import file.")
        seen_emails.add(email_key)
        prepared.append((info, department, active, end_date, reason, notes))

    insert_columns = ", ".join(("business_id", *EMPLOYEE_COLUMNS, "department", "active",
                                "end_date", "departure_reason", "departure_notes"))
    placeholders = ", ".join("?" for _ in range(len(EMPLOYEE_COLUMNS) + 6))
    with db:
        for info, department, active, end_date, reason, notes in prepared:
            db.execute(
                f"INSERT INTO employees ({insert_columns}) VALUES ({placeholders})",
                (
                    business_id, *(info[column] for column in EMPLOYEE_COLUMNS),
                    department, active, end_date.isoformat() if end_date else None,
                    reason, notes,
                ),
            )
    return len(prepared)


def _employee_id_for_email(db, business_id, value, row_number):
    email = (value or "").strip()
    if not email:
        raise ValueError(f"Row {row_number}: employee_email is required.")
    matches = db.execute(
        "SELECT id FROM employees WHERE business_id=? AND email=? COLLATE NOCASE",
        (business_id, email),
    ).fetchall()
    if len(matches) != 1:
        raise ValueError(f"Row {row_number}: employee email must match one employee at this location.")
    return matches[0]["id"]


def import_time_rows(db, business_id, rows):
    if not rows:
        raise ValueError("The import file has no attendance rows.")
    if len(rows) > 2000:
        raise ValueError("An attendance import can contain at most 2,000 rows.")
    prepared = []
    for row_number, row in enumerate(rows, start=2):
        employee_id = _employee_id_for_email(db, business_id, row["employee_email"], row_number)
        form = dict(row, employee_id=str(employee_id))
        try:
            prepared.append(_time_entry_fields(db, business_id, form))
        except ValueError as error:
            raise ValueError(f"Row {row_number}: {error}") from None
    with db:
        db.executemany(
            "INSERT INTO employee_time_entries "
            "(business_id, employee_id, work_date, clock_in, clock_out, overtime_minutes, project) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(business_id, *values) for values in prepared],
        )
    return len(prepared)


def import_leave_rows(db, business_id, rows):
    if not rows:
        raise ValueError("The import file has no leave rows.")
    if len(rows) > 2000:
        raise ValueError("A leave import can contain at most 2,000 rows.")
    prepared = []
    for row_number, row in enumerate(rows, start=2):
        employee_id = _employee_id_for_email(db, business_id, row["employee_email"], row_number)
        form = dict(row, employee_id=str(employee_id))
        try:
            prepared.append(_leave_fields(db, business_id, form))
        except ValueError as error:
            raise ValueError(f"Row {row_number}: {error}") from None
    with db:
        db.executemany(
            "INSERT INTO employee_leave "
            "(business_id, employee_id, leave_type, start_date, end_date, hours, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(business_id, *values) for values in prepared],
        )
    return len(prepared)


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
    extra = {
        key: (form.get(key) or "").strip()
        for key in (
            "personal_email", "emergency_contact_name",
            "emergency_contact_phone", "emergency_contact_relationship",
            "signed_contract", "job_description", "tax_withholding",
            "onboarding_forms", "equipment_setup", "initial_training",
            "direct_deposit_status", "benefit_enrollments", "remote_schedule",
        )
    }
    if extra["personal_email"] and not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+", extra["personal_email"]
    ):
        raise ValueError("Enter a valid personal email address.")
    if any(len(value) > 2000 for value in extra.values()):
        raise ValueError("Additional employee details must be 2,000 characters or less.")
    pay_frequency = (form.get("pay_frequency") or "Hourly").strip()
    if pay_frequency not in {"Hourly", "Weekly", "Biweekly", "Semimonthly", "Monthly"}:
        raise ValueError("Select a valid pay frequency.")

    def parse_hours(key, label):
        try:
            value = Decimal((form.get(key) or "0").strip() or "0")
            if not value.is_finite() or value < 0 or value > 100000:
                raise ValueError()
            return float(value)
        except (InvalidOperation, ValueError):
            raise ValueError(f"Enter valid {label} hours.") from None

    try:
        bonus = Decimal((form.get("bonus") or "0").strip() or "0")
        if (
            not bonus.is_finite() or bonus < 0 or bonus > 10000000
            or bonus != bonus.quantize(Decimal("0.01"))
        ):
            raise ValueError()
        bonus_cents = int((bonus * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a valid bonus amount.") from None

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
        "zip_code": zip_code,
        **extra,
        "background_check_authorized": int(
            bool(form.get("background_check_authorized"))
        ),
        "pay_frequency": pay_frequency,
        "bonus_cents": bonus_cents,
        "pto_hours": parse_hours("pto_hours", "PTO"),
        "sick_hours": parse_hours("sick_hours", "sick leave"),
    }


def _check_unique_email(db, business_id, email, employee_id=None):
    """Attendance and leave imports find employees by email, so it must be unique per location."""
    if db.execute(
        "SELECT 1 FROM employees WHERE business_id=? AND email=? COLLATE NOCASE "
        "AND id IS NOT ?",
        (business_id, email, employee_id),
    ).fetchone():
        raise ValueError("Another employee at this location already uses that email address.")


def add_employee(db, business_id, form):
    info = validate_employee(form)
    _check_unique_email(db, business_id, info["email"])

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
    _check_unique_email(db, business_id, info["email"], employee_id)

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
            "DELETE FROM employee_time_entries WHERE business_id=? AND employee_id=?",
            (business_id, employee_id),
        )
        db.execute(
            "DELETE FROM employee_leave WHERE business_id=? AND employee_id=?",
            (business_id, employee_id),
        )
        db.execute(
            "DELETE FROM employees "
            "WHERE business_id=? AND id=? AND active=0",
            (business_id, employee_id)
        )


def employee_time_entries(db, business_id):
    return db.execute(
        "SELECT t.*, e.name AS employee_name FROM employee_time_entries t "
        "JOIN employees e ON e.id=t.employee_id "
        "WHERE t.business_id=? ORDER BY t.work_date DESC, t.id DESC",
        (business_id,),
    ).fetchall()


def employee_leave_records(db, business_id):
    return db.execute(
        "SELECT l.*, e.name AS employee_name FROM employee_leave l "
        "JOIN employees e ON e.id=l.employee_id "
        "WHERE l.business_id=? ORDER BY l.start_date DESC, l.id DESC",
        (business_id,),
    ).fetchall()


def _employee_for_record(db, business_id, employee_id):
    if get_employee(db, business_id, employee_id) is None:
        raise ValueError("Select an employee at this location.")


def _time_entry_fields(db, business_id, form):
    try:
        employee_id = int(form.get("employee_id") or "")
        overtime = int(form.get("overtime_minutes") or "0")
    except ValueError:
        raise ValueError("Enter a valid employee and overtime minutes.") from None
    _employee_for_record(db, business_id, employee_id)
    employee = get_employee(db, business_id, employee_id)
    work_date = parse_date(form.get("work_date"), "Work date", required=True)
    if work_date > date.today():
        raise ValueError("Work date cannot be in the future.")
    if employee["hire_date"] and work_date < date.fromisoformat(employee["hire_date"]):
        raise ValueError("Work date cannot be before the employee's hire date.")
    if employee["end_date"] and work_date > date.fromisoformat(employee["end_date"]):
        raise ValueError("Work date cannot be after the employee's end date.")
    start = (form.get("clock_in") or "").strip()
    end = (form.get("clock_out") or "").strip()
    try:
        start_time = time.fromisoformat(start)
        end_time = time.fromisoformat(end)
    except ValueError:
        raise ValueError("Enter valid clock-in and clock-out times.") from None
    if start_time.tzinfo or end_time.tzinfo:
        raise ValueError("Enter valid clock-in and clock-out times.")
    # Clock-out earlier than clock-in is an overnight shift ending the next day.
    if end_time == start_time or overtime < 0 or overtime > 1440:
        raise ValueError(
            "Clock-in and clock-out must differ, and overtime must be 0–1,440 minutes."
        )
    project = (form.get("project") or "").strip()
    if len(project) > 200:
        raise ValueError("Project or task must be 200 characters or less.")
    return (
        employee_id, work_date.isoformat(), start, end, overtime, project
    )


def create_time_entry(db, business_id, form):
    values = _time_entry_fields(db, business_id, form)
    with db:
        db.execute(
            "INSERT INTO employee_time_entries "
            "(business_id, employee_id, work_date, clock_in, clock_out, overtime_minutes, project) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (business_id, *values),
        )


def update_time_entry(db, business_id, record_id, form):
    values = _time_entry_fields(db, business_id, form)
    with db:
        result = db.execute(
            "UPDATE employee_time_entries SET employee_id=?, work_date=?, clock_in=?, "
            "clock_out=?, overtime_minutes=?, project=? WHERE id=? AND business_id=?",
            (*values, record_id, business_id),
        )
    if not result.rowcount:
        raise ValueError("Attendance record not found.")


def _leave_fields(db, business_id, form):
    try:
        employee_id = int(form.get("employee_id") or "")
        hours = Decimal((form.get("hours") or "0").strip())
    except (ValueError, InvalidOperation):
        raise ValueError("Enter a valid employee and leave hours.") from None
    _employee_for_record(db, business_id, employee_id)
    start = parse_date(form.get("start_date"), "Start date", required=True)
    end = parse_date(form.get("end_date"), "End date", required=True)
    leave_type = (form.get("leave_type") or "").strip()
    status = (form.get("status") or "Booked").strip()
    if end < start or not hours.is_finite() or hours < 0 or hours > 100000:
        raise ValueError("Enter a valid leave date range and hours.")
    if leave_type not in {"PTO", "Sick", "Unpaid", "Remote"}:
        raise ValueError("Choose a valid leave or availability type.")
    if status not in {"Booked", "Requested", "Approved"}:
        raise ValueError("Choose a valid leave status.")
    return (
        employee_id, leave_type, start.isoformat(), end.isoformat(),
        float(hours), status,
    )


def create_leave_record(db, business_id, form):
    values = _leave_fields(db, business_id, form)
    with db:
        db.execute(
            "INSERT INTO employee_leave "
            "(business_id, employee_id, leave_type, start_date, end_date, hours, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (business_id, *values),
        )


def update_leave_record(db, business_id, record_id, form):
    values = _leave_fields(db, business_id, form)
    with db:
        result = db.execute(
            "UPDATE employee_leave SET employee_id=?, leave_type=?, start_date=?, "
            "end_date=?, hours=?, status=? WHERE id=? AND business_id=?",
            (*values, record_id, business_id),
        )
    if not result.rowcount:
        raise ValueError("Leave record not found.")


def delete_employee_record(db, business_id, table, record_id):
    if table not in {"employee_time_entries", "employee_leave"}:
        raise ValueError("Unknown employee record.")
    with db:
        result = db.execute(
            f"DELETE FROM {table} WHERE id=? AND business_id=?",
            (record_id, business_id),
        )
    if not result.rowcount:
        raise ValueError("Employee record not found.")