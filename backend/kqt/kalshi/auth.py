"""Kalshi request signing (docs: getting_started/quick_start_authenticated_requests).

Signature = base64( RSA-PSS-SHA256( f"{timestamp_ms}{METHOD}{path_without_query}" ) ), salt = digest length.
"""
from __future__ import annotations

import base64
import time
from pathlib import Path
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa


class KalshiSigner:
    def __init__(self, key_id: str, private_key_pem: bytes):
        self.key_id = key_id
        self._key = serialization.load_pem_private_key(private_key_pem, password=None)
        if not isinstance(self._key, (rsa.RSAPrivateKey, ed25519.Ed25519PrivateKey)):
            raise ValueError("Unsupported Kalshi key type (expected RSA or Ed25519)")

    @classmethod
    def from_file(cls, key_id: str, path: Path) -> "KalshiSigner":
        return cls(key_id, Path(path).read_bytes())

    def sign(self, message: str) -> str:
        data = message.encode()
        if isinstance(self._key, rsa.RSAPrivateKey):
            sig = self._key.sign(
                data,
                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                hashes.SHA256(),
            )
        else:
            sig = self._key.sign(data)
        return base64.b64encode(sig).decode()

    def headers(self, method: str, url_or_path: str, ts_ms: int | None = None) -> dict[str, str]:
        path = urlparse(url_or_path).path if "://" in url_or_path else url_or_path.split("?")[0]
        ts = str(ts_ms if ts_ms is not None else int(time.time() * 1000))
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": self.sign(ts + method.upper() + path),
        }
