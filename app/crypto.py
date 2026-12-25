"""Encryption at rest for OAuth tokens."""
import json

from cryptography.fernet import Fernet

from .config import settings

_fernet = Fernet(settings.fernet_key.encode())


def encrypt_json(data: dict) -> str:
    return _fernet.encrypt(json.dumps(data).encode()).decode()


def decrypt_json(blob: str | None) -> dict:
    if not blob:
        return {}
    return json.loads(_fernet.decrypt(blob.encode()).decode())
