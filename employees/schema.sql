CREATE TABLE IF NOT EXISTS employees (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id),
    name TEXT NOT NULL,
    first_name TEXT NOT NULL DEFAULT '',
    middle_name TEXT NOT NULL DEFAULT '',
    last_name TEXT NOT NULL DEFAULT '',
    position TEXT NOT NULL,
    department TEXT NOT NULL DEFAULT '',
    employment_type TEXT NOT NULL DEFAULT 'Full-time',
    hourly_rate_cents INTEGER NOT NULL DEFAULT 0,
    email TEXT,
    phone TEXT,
    birth_date TEXT,
    hire_date TEXT,
    end_date TEXT,
    departure_reason TEXT,
    departure_notes TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    address_line1 TEXT NOT NULL DEFAULT '',
    address_line2 TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    zip_code TEXT NOT NULL DEFAULT '',
    personal_email TEXT NOT NULL DEFAULT '',
    emergency_contact_name TEXT NOT NULL DEFAULT '',
    emergency_contact_phone TEXT NOT NULL DEFAULT '',
    emergency_contact_relationship TEXT NOT NULL DEFAULT '',
    signed_contract TEXT NOT NULL DEFAULT '',
    job_description TEXT NOT NULL DEFAULT '',
    tax_withholding TEXT NOT NULL DEFAULT '',
    background_check_authorized INTEGER NOT NULL DEFAULT 0,
    onboarding_forms TEXT NOT NULL DEFAULT '',
    equipment_setup TEXT NOT NULL DEFAULT '',
    initial_training TEXT NOT NULL DEFAULT '',
    pay_frequency TEXT NOT NULL DEFAULT 'Hourly',
    direct_deposit_status TEXT NOT NULL DEFAULT '',
    benefit_enrollments TEXT NOT NULL DEFAULT '',
    bonus_cents INTEGER NOT NULL DEFAULT 0,
    pto_hours REAL NOT NULL DEFAULT 0,
    sick_hours REAL NOT NULL DEFAULT 0,
    remote_schedule TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_employees_business
ON employees(business_id);

CREATE TABLE IF NOT EXISTS employee_time_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id),
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    work_date TEXT NOT NULL,
    clock_in TEXT NOT NULL,
    clock_out TEXT NOT NULL,
    overtime_minutes INTEGER NOT NULL DEFAULT 0,
    project TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_employee_time_business
ON employee_time_entries(business_id, work_date);

CREATE TABLE IF NOT EXISTS employee_leave (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id),
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    leave_type TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    hours REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'Booked'
);
CREATE INDEX IF NOT EXISTS idx_employee_leave_business
ON employee_leave(business_id, start_date);