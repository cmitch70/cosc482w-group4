"""Shared Flask extensions, bound in create_app().

Kept out of app.py so modules can import them without a circular import.
"""

from flask_wtf.csrf import CSRFProtect

# Requires a valid csrf_token on every POST/PUT/PATCH/DELETE.
csrf = CSRFProtect()
