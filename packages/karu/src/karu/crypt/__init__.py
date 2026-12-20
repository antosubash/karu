"""Authenticated encryption, key rotation, and fail-closed wrapper types."""

from karu._internal.json import SecretStr
from karu.crypt.encrypter import (
    Encrypter,
    current,
    decrypt,
    decrypt_string,
    encrypt,
    encrypt_string,
    generate_key,
)
from karu.crypt.types import (
    CryptError,
    DecryptError,
    Encrypted,
    Hidden,
    InvalidPayloadError,
    MissingKeyError,
)

__all__ = [
    "CryptError",
    "DecryptError",
    "Encrypted",
    "Encrypter",
    "Hidden",
    "InvalidPayloadError",
    "MissingKeyError",
    "SecretStr",
    "current",
    "decrypt",
    "decrypt_string",
    "encrypt",
    "encrypt_string",
    "generate_key",
]
