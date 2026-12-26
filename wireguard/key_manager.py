import base64
import os
from functools import lru_cache

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from django.conf import settings

from .errors import ConfigProblem

# Values written by this version start with the prefix. Older values have none
# and were encrypted with SECRET_KEY, so they are still readable.
PREFIX = 'v2:'


@lru_cache(maxsize=8)
def _derive(secret: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b'wireguard-manager secrets'
    ).derive(secret.encode())


def _current_key() -> bytes:
    return _derive(getattr(settings, 'ENCRYPTION_KEY', None) or settings.SECRET_KEY)


def _legacy_key() -> bytes:
    return (settings.SECRET_KEY.encode() * 2)[:32]


def encrypt(plaintext: str) -> str:
    nonce  = os.urandom(12)
    sealed = AESGCM(_current_key()).encrypt(nonce, plaintext.encode(), None)
    return PREFIX + base64.b64encode(nonce + sealed).decode()


def decrypt(value: str) -> str:
    is_current = value.startswith(PREFIX)
    keys       = [_current_key(), _derive(settings.SECRET_KEY)] if is_current else [_legacy_key()]
    try:
        data = base64.b64decode(value.removeprefix(PREFIX))
    except ValueError:
        data = b''
    for key in keys:
        try:
            return AESGCM(key).decrypt(data[:12], data[12:], None).decode()
        except (InvalidTag, ValueError):
            continue
    raise ConfigProblem(
        'A stored key could not be decrypted. ENCRYPTION_KEY or SECRET_KEY has changed '
        'since it was saved. Restore the previous value.'
    )


def needs_reencryption(value: str) -> bool:
    if not value:
        return False
    if not value.startswith(PREFIX):
        return True
    data = base64.b64decode(value.removeprefix(PREFIX))
    try:
        AESGCM(_current_key()).decrypt(data[:12], data[12:], None)
        return False
    except InvalidTag:
        return True


def generate_private_key() -> str:
    raw = X25519PrivateKey.generate().private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return base64.b64encode(raw).decode()


def derive_public_key(private_key_b64: str) -> str:
    """Raises ValueError when the text is not a WireGuard private key."""
    raw = base64.b64decode(private_key_b64, validate=True)
    if len(raw) != 32:
        raise ValueError('A WireGuard key is 32 bytes.')
    public = X25519PrivateKey.from_private_bytes(raw).public_key()
    return base64.b64encode(public.public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def generate_preshared_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def generate_keypair() -> dict:
    """Plain text keys. Always encrypt the private key before saving it."""
    private_key = generate_private_key()
    return {'private_key': private_key, 'public_key': derive_public_key(private_key)}
