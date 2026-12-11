"""Cliente Wallbit: respeta bloqueos largos, no reintenta escrituras (sin red real)."""
import httpx
import pytest

import config
import wallbit


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "x.db")
    monkeypatch.setattr(config, "WALLBIT_API_KEY", "test-key")
    monkeypatch.setattr(wallbit.time, "sleep", lambda s: None)
    calls = []

    def make(handler):
        def h(req):
            calls.append((req.method, req.url.path))
            return handler(req)
        c = wallbit.Wallbit()
        c._c = httpx.Client(base_url=config.WALLBIT_BASE, transport=httpx.MockTransport(h))
        return c
    return make, calls


def test_long_block_is_remembered_and_not_retried(client):
    make, calls = client
    c = make(lambda r: httpx.Response(429, headers={"Retry-After": "3261"}, text="<html>"))
    with pytest.raises(wallbit.WallbitError) as e:
        c.asset("SPY")
    assert e.value.status == 429 and len(calls) == 1
    with pytest.raises(wallbit.WallbitError):
        c.checking_balance()
    assert len(calls) == 1  # no volvio a llamar
    assert wallbit.blocked_until() > 0


def test_short_429_on_read_retries_once(client):
    make, calls = client
    seq = iter([httpx.Response(429, headers={"Retry-After": "1"}), httpx.Response(200, json={"data": {"price": 1}})])
    c = make(lambda r: next(seq))
    assert c.asset("SPY") == {"data": {"price": 1}}
    assert len(calls) == 2


def test_trade_is_never_retried(client):
    make, calls = client
    c = make(lambda r: httpx.Response(429, headers={"Retry-After": "1"}))
    with pytest.raises(wallbit.WallbitError):
        c.trade({"symbol": "SPY"})
    assert calls == [("POST", "/api/public/v1/trades")]
