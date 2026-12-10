"""Export-target secrets: Fernet, key derived from secret.key (apart from the session MAC)."""

import base64

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def _fernet(secret_key: bytes) -> Fernet:
    key = HKDF(hashes.SHA256(), 32, salt=None, info=b"immascan:export-secrets").derive(secret_key)
    return Fernet(base64.urlsafe_b64encode(key))


def seal(secret_key: bytes, plain: str) -> bytes:
    return _fernet(secret_key).encrypt(plain.encode())


def unseal(secret_key: bytes, token: bytes) -> str:
    return _fernet(secret_key).decrypt(token).decode()
