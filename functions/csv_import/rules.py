"""What a valid row looks like. This is the file to change for your own data."""
import re
from decimal import Decimal

COLUMNS = ['customer_id', 'full_name', 'email', 'credit_limit']

# customer_id also goes into ZCQL queries, so keep this pattern free of quotes.
_ID = re.compile(r'[A-Za-z0-9_-]{1,50}')
_EMAIL = re.compile(r'[^@\s]+@[^@\s]+\.[^@\s]+')
_AMOUNT = re.compile(r'\d{1,9}(\.\d{1,2})?')
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')


def validate(values):
    """Return (row, None) for a good row, or (None, reason) for a bad one."""
    customer_id = values['customer_id'].strip()
    full_name = values['full_name'].strip()
    email = values['email'].strip()
    credit_limit = values['credit_limit'].strip()

    if not _ID.fullmatch(customer_id):
        return None, 'customer_id must be 1 to 50 letters, digits, hyphens or underscores'
    if not full_name or len(full_name) > 255 or _CONTROL.search(full_name):
        return None, 'full_name must be 1 to 255 characters on one line'
    if len(email) > 255 or not _EMAIL.fullmatch(email):
        return None, 'email is not a valid address'
    if not re.fullmatch(_AMOUNT, credit_limit) or not credit_limit.isascii():
        return None, 'credit_limit must be a number like 2500 or 2500.00'
    return {
        'customer_id': customer_id,
        'full_name': full_name,
        'email': email,
        # Whole cents, so no rounding happens in a double column.
        'credit_limit_cents': int(Decimal(credit_limit) * 100),
    }, None
