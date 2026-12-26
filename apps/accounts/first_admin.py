"""
Creating the first admin in the browser.

The page needs a code that only someone with access to the machine can read,
so a stranger who finds a fresh install cannot take it over. The code comes
from SECRET_KEY, so every process agrees on it and nothing is stored.
"""
import base64

from django.utils.crypto import salted_hmac


def setup_code() -> str:
    raw  = salted_hmac('wireguard-manager.first-admin', 'setup', algorithm='sha256').digest()
    code = base64.b32encode(raw).decode()[:12]
    return f'{code[:4]}-{code[4:8]}-{code[8:]}'


def is_needed() -> bool:
    from .models import Account
    return not Account.objects.exists()
