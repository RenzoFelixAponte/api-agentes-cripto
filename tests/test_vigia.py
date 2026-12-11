"""Pruebas del Vigia: alertas sin duplicados, noticias y notificaciones (sin red)."""
from datetime import timedelta

import copilot
import db
import news
import notify
import vigia
from test_copilot import buy, env  # noqa: F401  (fixture)


def test_vigia_alerts_drop_stop_news_once(env, monkeypatch):  # noqa: F811
    conn, fake, clock = env
    sent = []
    monkeypatch.setattr(notify, "toast", lambda t, b: sent.append((t, b)) or True)
    monkeypatch.setattr(vigia.time, "sleep", lambda s: None)
    monkeypatch.setattr(news, "fetch", lambda sym, limit=3: [
        {"title": f"{sym} headline <b>'x'</b>", "url": f"https://news.example/{sym}", "source": "Ej",
         "published_at": "hoy"}])
    # posicion abierta en papel con stop 95
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    copilot.review(conn, pid)
    copilot.execute(conn, pid)
    clock.advance(minutes=10)
    fake.prices["AAPL"] = 94.0  # -6% en el dia, bajo el stop
    r = vigia.run_once()
    assert r["mercado_abierto"]
    kinds = {a["kind"] for a in copilot.list_alerts(conn, None)}
    assert {"PRICE_DROP", "POSITION_DROP", "STOP_HIT", "NEWS"} <= kinds
    assert sent and all("94" not in b for _, b in sent)  # sin precios ni montos
    n_alerts = len(copilot.list_alerts(conn, None, 100))
    sent.clear()
    vigia.run_once()  # misma situacion: no duplica ni re-notifica
    assert len(copilot.list_alerts(conn, None, 100)) == n_alerts
    assert sent == []
    assert db.verify_journal(conn)["ok"]


def test_vigia_skips_prices_when_market_closed(env, monkeypatch):  # noqa: F811
    conn, fake, clock = env
    monkeypatch.setattr(notify, "toast", lambda t, b: True)
    monkeypatch.setattr(news, "fetch", lambda sym, limit=3: [])
    clock.advance(days=5)  # sabado
    before = conn.execute("SELECT COUNT(*) n FROM prices").fetchone()["n"]
    r = vigia.run_once()
    assert not r["mercado_abierto"]
    assert conn.execute("SELECT COUNT(*) n FROM prices").fetchone()["n"] == before


def test_briefing_flags_movers_for_investigation(env, monkeypatch):  # noqa: F811
    conn, fake, clock = env
    copilot.seed_watchlist(conn)
    copilot.fetch_price(conn, "SPY")
    clock.advance(minutes=30)
    fake.prices["SPY"] = 480.0  # -4%
    b = copilot.briefing(conn)
    assert any(m["symbol"] == "SPY" for m in b["por_investigar"])
    copilot.save_research(conn, "SPY", "caida general del mercado", "media", ["https://x.example"],
                          "no aplica", -4.0, -4.0)
    clock.advance(minutes=1)
    assert not any(m["symbol"] == "SPY" for m in copilot.briefing(conn)["por_investigar"])
    _ = timedelta
