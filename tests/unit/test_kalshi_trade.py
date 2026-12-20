import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from fightprob.markets import kalshi_trade
from fightprob.markets.kalshi_trade import KalshiTrade


def _client(key: kalshi_trade.PrivateKey, answer: httpx.Response, seen: list[httpx.Request],
            real: bool = False) -> KalshiTrade:  # fmt: skip
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer

    url = kalshi_trade.REAL_URL if real else kalshi_trade.DEMO_URL
    http = httpx.Client(base_url=url, transport=httpx.MockTransport(handler))
    return KalshiTrade("key-1", key, real=real, client=http, now_ms=lambda: 1700000000123)


def test_an_order_is_signed_over_time_method_and_full_path_with_rsa_pss() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    seen: list[httpx.Request] = []
    client = _client(key, httpx.Response(201, json={"order_id": "o1", "fill_count": "3.00"}), seen)
    answer = client.place("KXUFC-A", "ask", 3, 0.7, reduce_only=True)
    (request,) = seen
    assert request.url == "https://demo-api.kalshi.co/trade-api/v2/portfolio/events/orders"
    message = b"1700000000123POST/trade-api/v2/portfolio/events/orders"
    signature = base64.b64decode(request.headers["KALSHI-ACCESS-SIGNATURE"])
    pss = padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH)
    key.public_key().verify(signature, message, pss, hashes.SHA256())  # raises if wrong
    assert request.headers["KALSHI-ACCESS-KEY"] == "key-1"
    body = json.loads(request.content)
    assert {k: body[k] for k in ("ticker", "side", "count", "price", "time_in_force",
                                 "reduce_only")} == {
        "ticker": "KXUFC-A", "side": "ask", "count": "3.00", "price": "0.7000",
        "time_in_force": "immediate_or_cancel", "reduce_only": True}  # fmt: skip
    assert answer["fill_count"] == "3.00" and answer["sent"] == body


def test_the_balance_is_read_in_dollars_from_production_with_ed25519() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    seen: list[httpx.Request] = []
    client = _client(key, httpx.Response(200, json={"balance": 12345}), seen, real=True)
    assert client.balance() == 123.45
    (request,) = seen
    assert str(request.url).startswith("https://api.elections.kalshi.com/trade-api/v2/")
    signature = base64.b64decode(request.headers["KALSHI-ACCESS-SIGNATURE"])
    key.public_key().verify(signature, b"1700000000123GET/trade-api/v2/portfolio/balance")


def test_a_refused_order_raises_and_is_sent_once() -> None:
    seen: list[httpx.Request] = []
    key = ed25519.Ed25519PrivateKey.generate()
    client = _client(key, httpx.Response(503, text="busy"), seen)
    with pytest.raises(RuntimeError, match="503"):
        client.place("T", "bid", 1, 0.5)
    assert len(seen) == 1  # never retried: it may have filled


def test_without_the_key_in_the_environment_it_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(kalshi_trade.KEY_ID, raising=False)
    with pytest.raises(SystemExit, match="KALSHI_KEY_ID"):
        KalshiTrade.from_env()
