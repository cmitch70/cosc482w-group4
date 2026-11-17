from inventory.db import get_db


def get_business(business_id):
    db = get_db()

    return db.execute(
        "SELECT * FROM businesses WHERE id = ?",
        (business_id,)
    ).fetchone()

def get_locations(business_id):
    db = get_db()

    return db.execute(
        """
        SELECT * FROM locations
        WHERE business_id = ?
        ORDER BY name
        """,
        (business_id,)
    ).fetchall()

def add_location(business_id, name, address, phone):
    db = get_db()

    cursor = db.execute(
        """
        INSERT INTO locations (business_id, name, address, phone)
        VALUES (?, ?, ?, ?)
        """,
        (business_id, name, address, phone)
    )

    db.commit()

    return cursor.lastrowid

def update_location(business_id, location_id, name, address, phone):
    db = get_db()

    cursor = db.execute(
        """
        UPDATE locations
        SET name = ?, address = ?, phone = ?
        WHERE id = ? AND business_id = ?
        """,
        (name, address, phone, location_id, business_id)
    )

    db.commit()

    return cursor.rowcount > 0

def delete_location(business_id, location_id):
    db = get_db()

    cursor = db.execute(
        """
        DELETE FROM locations
        WHERE id = ? AND business_id = ?
        """,
        (location_id, business_id)
    )

    db.commit()

    return cursor.rowcount > 0
def get_location(business_id, location_id):
    db = get_db()

    return db.execute(
        """
        SELECT * FROM locations
        WHERE id = ? AND business_id = ?
        """,
        (location_id, business_id)
    ).fetchone()
def update_business(business_id, name, business_type):
    db = get_db()

    cursor = db.execute(
        """
        UPDATE businesses
        SET name = ?, type = ?
        WHERE id = ?
        """,
        (name, business_type, business_id)
    )

    db.commit()

    return cursor.rowcount > 0
def get_active_location(business_id, location_id):
    if location_id is None:
        return None

    return get_location(business_id, location_id)