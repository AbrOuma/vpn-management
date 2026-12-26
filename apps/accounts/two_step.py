"""Two-step sign-in with an authenticator app (TOTP, RFC 6238) and recovery codes."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from django.db import transaction

from wireguard.key_manager import decrypt, encrypt

from .branding import app_name

STEP_SECONDS   = 30
DIGITS         = 6
RECOVERY_COUNT = 10


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack('>Q', step), hashlib.sha1).digest()
    start  = digest[-1] & 15
    number = struct.unpack('>I', digest[start:start + 4])[0] & 0x7FFFFFFF
    return str(number % 10 ** DIGITS).zfill(DIGITS)


def matching_step(secret: str, code: str, after: int = 0) -> int | None:
    """The time step a code belongs to. One step either way allows for a clock that is a little off."""
    now = int(time.time()) // STEP_SECONDS
    for step in (now, now - 1, now + 1):
        if step > after and hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def setup_uri(account, secret: str) -> str:
    issuer = quote(app_name())
    return f'otpauth://totp/{issuer}:{quote(account.email)}?secret={secret}&issuer={issuer}'


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _tidy(code: str) -> str:
    return ''.join(code.split()).replace('-', '').upper()


def new_recovery_codes() -> tuple:
    """Return (codes to show once, hashes to store)."""
    plain = [base64.b32encode(secrets.token_bytes(10)).decode()[:12] for _ in range(RECOVERY_COUNT)]
    return [f'{c[:4]}-{c[4:8]}-{c[8:]}' for c in plain], [_hash(c) for c in plain]


def turn_on(account, secret: str, step: int) -> list:
    codes, hashes = new_recovery_codes()
    account.totp_secret    = encrypt(secret)
    account.totp_enabled   = True
    account.totp_last_step = step
    account.recovery_codes = hashes
    account.save(update_fields=['totp_secret', 'totp_enabled', 'totp_last_step', 'recovery_codes'])
    return codes


def turn_off(account) -> None:
    account.totp_secret    = ''
    account.totp_enabled   = False
    account.totp_last_step = 0
    account.recovery_codes = []
    account.save(update_fields=['totp_secret', 'totp_enabled', 'totp_last_step', 'recovery_codes'])


def check_code(account, code: str) -> str:
    """
    Return 'app' or 'recovery' when the code is right, otherwise ''. Every code
    works once, so a code that someone saw cannot be used again.
    """
    from .models import Account

    code = _tidy(code or '')
    with transaction.atomic():
        locked = Account.objects.select_for_update().get(pk=account.pk)
        if not locked.totp_enabled:
            return ''
        if code.isdigit() and len(code) == DIGITS:
            step = matching_step(decrypt(locked.totp_secret), code, after=locked.totp_last_step)
            # The filter makes sure two requests cannot use the same code
            used = step and Account.objects.filter(pk=locked.pk, totp_last_step__lt=step).update(totp_last_step=step)
            return 'app' if used else ''
        hashed = _hash(code)
        if hashed in locked.recovery_codes:
            locked.recovery_codes = [c for c in locked.recovery_codes if c != hashed]
            locked.save(update_fields=['recovery_codes'])
            return 'recovery'
    return ''
