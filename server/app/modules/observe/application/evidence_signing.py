"""The key that signs run evidence bundles.

A bundle's ``SHA256SUMS`` lets a reviewer check that its files agree with each
other; it cannot tell them who produced them. Each bundle's ``manifest.json``,
which names every file with its digest, is therefore signed with an Ed25519
key of the deployment. The signature is deterministic, so an unchanged run
still gives the same bytes, and anyone holding the deployment's public key
(``GET /api/v1/runs/evidence/signing-key``, or ``signing.json`` in a bundle
checked against it) can verify a bundle without SOIT.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from functools import lru_cache

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.settings.settings import settings

SIGNING_ALGORITHM = "ed25519"
_DERIVATION_INFO = b"soit run evidence signing key v1"


@dataclass(frozen=True)
class EvidenceSigner:
    """One deployment's evidence key, private half included."""

    private_key: Ed25519PrivateKey
    source: str
    """``configured`` (EVIDENCE_SIGNING_KEY) or ``derived`` (from SECRET_KEY)."""

    @property
    def public_key_raw(self) -> bytes:
        return self.private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    @property
    def key_id(self) -> str:
        return f"{SIGNING_ALGORITHM}:{hashlib.sha256(self.public_key_raw).hexdigest()[:16]}"

    @property
    def public_key_pem(self) -> str:
        return (
            self.private_key.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode("ascii")
        )

    def sign(self, message: bytes) -> bytes:
        return self.private_key.sign(message)

    def public_description(self) -> dict[str, str]:
        """What a verifier needs, and nothing it must not have."""
        return {
            "algorithm": SIGNING_ALGORITHM,
            "key_id": self.key_id,
            "public_key": base64.b64encode(self.public_key_raw).decode("ascii"),
            "public_key_pem": self.public_key_pem,
            "source": self.source,
        }


def _configured_key(value: str) -> Ed25519PrivateKey:
    text = value.strip()
    if text.startswith("-----BEGIN"):
        key = serialization.load_pem_private_key(text.encode("ascii"), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("EVIDENCE_SIGNING_KEY must be an Ed25519 private key")
        return key
    seed = base64.b64decode(text, validate=True)
    if len(seed) != 32:
        raise ValueError("EVIDENCE_SIGNING_KEY must be a PEM key or the base64 of a 32-byte seed")
    return Ed25519PrivateKey.from_private_bytes(seed)


@lru_cache(maxsize=4)
def _signer_for(configured: str | None, secret_key: str) -> EvidenceSigner:
    if configured and configured.strip():
        return EvidenceSigner(_configured_key(configured), "configured")
    seed = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_DERIVATION_INFO).derive(
        secret_key.encode("utf-8")
    )
    return EvidenceSigner(Ed25519PrivateKey.from_private_bytes(seed), "derived")


def evidence_signer() -> EvidenceSigner:
    """The deployment's evidence key, as the settings name it now."""
    return _signer_for(settings.evidence_signing_key, settings.secret_key)
