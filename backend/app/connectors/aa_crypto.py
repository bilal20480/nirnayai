"""Account Aggregator end-to-end encryption (FIU ⇄ FIP), AA stays data-blind.

Per fetch both sides create an ephemeral Curve25519 key pair and a 32-byte nonce.
  shared  = X25519(my_private, their_public)
  xored   = nonce_FIU ⊕ nonce_FIP
  key     = HKDF-SHA256(shared, salt = xored[:20], length = 32)
  iv      = xored[-12:]
  data    = AES-256-GCM(key, iv)
This follows the convention used by the Sahamati "Rahasya" reference service and AA vendors
(docs/04 §2). Private keys exist only in memory for one session.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


@dataclass
class KeyMaterial:
    """What travels on the wire (no private key)."""

    public_key: str  # base64 raw 32-byte X25519 public key
    nonce: str       # base64 32 bytes
    curve: str = "Curve25519"
    crypto_alg: str = "ECDH"
    params: str = "cipher=AES/GCM/NoPadding;KeyPairGenerator=ECDH"

    def as_dict(self) -> dict:
        return {"cryptoAlg": self.crypto_alg, "curve": self.curve, "params": self.params,
                "DHPublicKey": {"KeyValue": self.public_key}, "Nonce": self.nonce}


class EphemeralKeys:
    def __init__(self) -> None:
        self._private = X25519PrivateKey.generate()
        self.nonce = os.urandom(32)

    @property
    def material(self) -> KeyMaterial:
        raw = self._private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return KeyMaterial(base64.b64encode(raw).decode(), base64.b64encode(self.nonce).decode())

    def _session(self, theirs: KeyMaterial) -> tuple[bytes, bytes]:
        their_nonce = base64.b64decode(theirs.nonce)
        if len(their_nonce) != 32:
            raise ValueError("nonce must be 32 bytes")
        if theirs.curve != "Curve25519":
            raise ValueError("unsupported curve")
        shared = self._private.exchange(X25519PublicKey.from_public_bytes(base64.b64decode(theirs.public_key)))
        xored = bytes(a ^ b for a, b in zip(self.nonce, their_nonce))
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=xored[:20], info=None).derive(shared)
        return key, xored[-12:]

    def encrypt(self, plaintext: bytes, theirs: KeyMaterial) -> str:
        key, iv = self._session(theirs)
        return base64.b64encode(AESGCM(key).encrypt(iv, plaintext, None)).decode()

    def decrypt(self, ciphertext_b64: str, theirs: KeyMaterial) -> bytes:
        key, iv = self._session(theirs)
        return AESGCM(key).decrypt(iv, base64.b64decode(ciphertext_b64), None)
