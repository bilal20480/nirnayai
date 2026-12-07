"""Ed25519 passport signatures (RFC 8032); the key is derived with HKDF from deployment key material."""

from __future__ import annotations

import base64
import hashlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def message(root_hex: str, seq: int, prev_hex: str, created_at: str) -> bytes:
    return f"nirnay-passport-v1|{root_hex}|{seq}|{prev_hex}|{created_at}".encode()


class Signer:
    def __init__(self, key_material: bytes) -> None:
        seed = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"nirnay-passport", info=b"nirnay passport signing v1").derive(key_material)
        self._sk = Ed25519PrivateKey.from_private_bytes(seed)
        self.public_bytes = self._sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.key_id = hashlib.sha256(self.public_bytes).hexdigest()[:16]

    def sign(self, msg: bytes) -> str:
        return base64.b64encode(self._sk.sign(msg)).decode()

    @property
    def public_b64(self) -> str:
        return base64.b64encode(self.public_bytes).decode()


def verify(public_b64: str, msg: bytes, signature_b64: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public_b64)).verify(base64.b64decode(signature_b64), msg)
        return True
    except (InvalidSignature, ValueError):
        return False
