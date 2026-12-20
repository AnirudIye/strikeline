"""Signed client for the account endpoints of Kalshi's trade API: the balance and order
placement. It places real orders when pointed at production, so it is only built by
`paper live --execute`, and on Kalshi's demo exchange (mock funds) unless `--real` is given.

The key never enters the repository: its id and the path to its private-key file are read
from the environment (`KALSHI_KEY_ID`, `KALSHI_KEY_FILE`) by `from_env`. Requests are signed
as Kalshi's docs describe: the millisecond timestamp, the method and the path, signed with
RSA-PSS (SHA-256, salt the digest's length) or Ed25519, base64-encoded.
"""

from __future__ import annotations

import base64
import os
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

DEMO_URL = "https://demo-api.kalshi.co/trade-api/v2"
REAL_URL = "https://api.elections.kalshi.com/trade-api/v2"
KEY_ID = "KALSHI_KEY_ID"
KEY_FILE = "KALSHI_KEY_FILE"

Json = dict[str, Any]
PrivateKey = rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey


def sign(key: PrivateKey, message: bytes) -> str:
    if isinstance(key, ed25519.Ed25519PrivateKey):
        return base64.b64encode(key.sign(message)).decode()
    pss = padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH)
    return base64.b64encode(key.sign(message, pss, hashes.SHA256())).decode()


class KalshiTrade:
    def __init__(
        self,
        key_id: str,
        key: PrivateKey,
        *,
        real: bool = False,
        client: httpx.Client | None = None,
        now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
    ) -> None:
        self.real = real
        self.base_url = REAL_URL if real else DEMO_URL
        self._prefix = urlsplit(self.base_url).path
        self._client = client or httpx.Client(base_url=self.base_url, timeout=10.0)
        self._key_id, self._key, self._now_ms = key_id, key, now_ms

    @classmethod
    def from_env(cls, *, real: bool = False) -> KalshiTrade:
        key_id, key_file = os.environ.get(KEY_ID), os.environ.get(KEY_FILE)
        if not key_id or not key_file:
            raise SystemExit(f"set {KEY_ID} and {KEY_FILE} (the key's id and its .pem file)")
        key = serialization.load_pem_private_key(Path(key_file).read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey):
            raise SystemExit(f"{key_file}: Kalshi keys are RSA or Ed25519")
        return cls(key_id, key, real=real)

    def close(self) -> None:
        self._client.close()

    def _headers(self, method: str, path: str) -> dict[str, str]:
        stamp = str(self._now_ms())
        message = (stamp + method + self._prefix + path).encode()
        return {
            "KALSHI-ACCESS-KEY": self._key_id,
            "KALSHI-ACCESS-TIMESTAMP": stamp,
            "KALSHI-ACCESS-SIGNATURE": sign(self._key, message),
        }

    def _request(self, method: str, path: str, body: Json | None = None) -> Json:
        # No retries: a timed-out order may have filled, and sending it again could buy twice.
        response = self._client.request(
            method, path, json=body, headers=self._headers(method, path)
        )
        if response.is_error:
            raise RuntimeError(f"Kalshi {method} {path}: {response.status_code} {response.text}")
        payload: Json = response.json()
        return payload

    def balance(self) -> float:
        """The account's cash, in dollars."""
        return float(self._request("GET", "/portfolio/balance")["balance"]) / 100

    def place(
        self, ticker: str, side: str, count: int, price: float, *, reduce_only: bool = False
    ) -> Json:
        """One immediate-or-cancel limit order: `side` "bid" buys yes at no more than `price`,
        "ask" sells yes (buys no) at no less; whatever does not fill at once is cancelled.
        Kalshi answers with `fill_count`, `average_fill_price` (the yes price) and
        `average_fee_paid` per contract."""
        body = {
            "ticker": ticker,
            "client_order_id": uuid.uuid4().hex,
            "side": side,
            "count": f"{count}.00",
            "price": f"{price:.4f}",
            "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross",
            "reduce_only": reduce_only,
        }
        return {**self._request("POST", "/portfolio/events/orders", body), "sent": body}
