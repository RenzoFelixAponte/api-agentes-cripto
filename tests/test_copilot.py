"""Pruebas del Copilot con un Wallbit falso y un reloj controlado (sin red)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import copilot  # noqa: E402
import db  # noqa: E402
import governance as gov  # noqa: E402
from copilot import Refused  # noqa: E402
from wallbit import WallbitError  # noqa: E402


class FakeWB:
    def __init__(self):
        self.prices = {"AAPL": 100.0, "SPY": 500.0}
        self.checking, self.invest = 3.0, 0.0
        self.holdings: dict[str, float] = {}
        self.trades: list[dict] = []
        self.fail_trade = None
        self.tx = [{"uuid": "u1", "type": "ADJUSTMENT_IN", "status": "COMPLETED",
                    "created_at": "2026-12-10T19:55:46Z", "source_currency": {"code": "USD"},
                    "dest_currency": {"code": "USD"}, "source_amount": 3, "dest_amount": 3,
                    "external_address": "Wallbit LLC"}]

    def asset(self, s):
        return {"data": {"symbol": s, "price": self.prices[s]}}

    def checking_balance(self):
        return {"data": [{"currency": "USD", "balance": self.checking}]}

    def stocks_balance(self):
        d = [{"symbol": k, "shares": v} for k, v in self.holdings.items()]
        if self.invest:
            d.append({"symbol": "USD", "shares": self.invest})
        return {"data": d}

    def transactions(self, page=1, limit=50, **_):
        return {"data": {"data": self.tx if page == 1 else [], "pages": 1}}

    def trade(self, payload):
        if self.fail_trade:
            raise self.fail_trade
        self.trades.append(payload)
        return {"data": {"status": "REQUESTED"}}

    def transfer(self, *a):
        return {"ok": True}


class Clock:
    def __init__(self):
        t = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)  # 10:00 NY
        while t.astimezone(gov.NY).weekday() != 0:
            t += timedelta(days=1)
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "KILL_FILE", tmp_path / "KILL")
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "DRY_RUN", True)
    clock = Clock()
    monkeypatch.setattr(db, "utcnow", clock)
    fake = FakeWB()
    monkeypatch.setattr(copilot, "WB", fake)
    monkeypatch.setattr(copilot, "CACHE_TTL", 0)
    conn = db.connect()
    yield conn, fake, clock
    conn.close()


THESIS = "AAPL rompe resistencia con volumen creciente; los ultimos snapshots muestran tendencia alcista sostenida."
PREMORTEM = "Puede fallar si el mercado general cae o si hay noticias negativas."


def buy(clock, **kw):
    p = dict(symbol="AAPL", side="BUY", usd=1.5, order_type="LIMIT", limit_price=100, time_in_force="DAY",
             entry=100, stop=95, target=112, thesis=THESIS, premortem=PREMORTEM, emotion="conviccion",
             expires_at=(clock() + timedelta(days=5)).isoformat())
    p.update(kw)
    return p


def test_journal_hash_chain_detects_tampering(env):
    conn, _, clock = env
    copilot.propose(conn, buy(clock), "analista")
    assert db.verify_journal(conn)["ok"]
    conn.execute("UPDATE journal SET payload='{\"falso\":1}' WHERE id=1")
    assert db.verify_journal(conn) == {"ok": False, "entries": 1, "first_bad_id": 1}


def test_paper_buy_is_executed_only_once(env):
    conn, fake, clock = env
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    assert copilot.review(conn, pid)["status"] == "APROBADA"
    r = copilot.execute(conn, pid)
    assert r["simulated"] and r["result"]["result"] == "EJECUTADA"
    pos = copilot.positions_view(conn)
    assert len(pos) == 1 and abs(pos[0]["acciones"] - 0.015) < 1e-9
    assert abs(copilot.book(conn)["cash_usd"] - 1.5) < 1e-9
    assert fake.trades == []  # papel: nunca llama a Wallbit
    with pytest.raises(Refused):
        copilot.execute(conn, pid)


def test_sell_closes_position_with_pnl_review_and_stats(env):
    conn, fake, clock = env
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    copilot.review(conn, pid)
    copilot.execute(conn, pid)
    fake.prices["AAPL"] = 110.0
    sid = copilot.propose(conn, dict(symbol="AAPL", side="SELL", usd=1.65, order_type="LIMIT", limit_price=110,
                                     time_in_force="DAY", thesis=THESIS), "trader")["id"]
    assert copilot.review(conn, sid)["status"] == "APROBADA"
    res = copilot.execute(conn, sid)["result"]
    assert res["result"] == "EJECUTADA" and abs(res["realized_pnl"] - 0.15) < 1e-9
    assert copilot.positions_view(conn) == []
    st = copilot.stats(conn)
    assert st["cerradas"] == 1 and st["ganadoras"] == 1
    posid = copilot.get_proposal(conn, pid)["position_id"]
    copilot.create_review(conn, posid, True, "segui el plan", "nada")
    assert copilot.get_proposal(conn, pid)["status"] == "REVISADA"
    assert copilot.stats(conn)["puntaje_disciplina"] == 100


def test_rules_block_missing_stop_and_big_order(env):
    conn, _, clock = env
    pid = copilot.propose(conn, buy(clock, stop=None, usd=5), "analista")["id"]
    v = copilot.review(conn, pid)
    assert v["status"] == "RECHAZADA"
    assert {"E3", "L1", "L6"} <= set(v["blocking"])
    with pytest.raises(Refused):
        copilot.execute(conn, pid)


def test_emotion_triggers_cooling_period(env):
    conn, _, clock = env
    pid = copilot.propose(conn, buy(clock, emotion="euforia"), "analista")["id"]
    assert copilot.review(conn, pid)["status"] == "ENFRIAMIENTO"
    with pytest.raises(Refused, match="enfriamiento"):
        copilot.execute(conn, pid)
    clock.advance(minutes=31)
    assert copilot.execute(conn, pid)["result"]["result"] == "EJECUTADA"


def test_override_needs_justification_and_respects_forbidden_rules(env):
    conn, _, clock = env
    pid = copilot.propose(conn, buy(clock, thesis="tesis corta pero no vacia"), "analista")["id"]
    v = copilot.review(conn, pid)
    assert v["blocking"] == ["E1"]
    with pytest.raises(Refused, match="justificacion"):
        copilot.override(conn, pid, ["E1"], "porque si")
    with pytest.raises(Refused, match="nunca"):
        copilot.override(conn, pid, ["L6"], "x" * 60)
    v2 = copilot.override(conn, pid, ["E1"], "Acepto el riesgo: la tesis esta documentada en mi diario del dia.")
    assert v2["status"] == "APROBADA"
    assert copilot.stats(conn)["overrides"] == 1


def test_market_closed_warns_in_paper_blocks_in_real(env, monkeypatch):
    conn, fake, clock = env
    clock.advance(days=5)  # sabado
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    v = copilot.review(conn, pid)
    assert v["status"] == "APROBADA"
    assert any(r["rule"] == "E5" and r["result"] == "warn" for r in v["results"])
    monkeypatch.setattr(config, "DRY_RUN", False)
    pid2 = copilot.propose(conn, buy(clock), "analista")["id"]
    assert "E5" in copilot.review(conn, pid2)["blocking"]


def test_kill_switch_blocks_everything(env):
    conn, _, clock = env
    config.KILL_FILE.write_text("stop")
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    assert "K1" in copilot.review(conn, pid)["blocking"]


def test_real_mode_sends_once_and_reconciles_with_portfolio(env, monkeypatch):
    conn, fake, clock = env
    monkeypatch.setattr(config, "DRY_RUN", False)
    fake.invest = 3.0
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    assert copilot.review(conn, pid)["status"] == "APROBADA"
    r = copilot.execute(conn, pid)
    assert r["status"] == "ENVIADA" and len(fake.trades) == 1
    assert fake.trades[0] == {"symbol": "AAPL", "direction": "BUY", "currency": "USD", "order_type": "LIMIT",
                              "amount": 1.5, "limit_price": 100, "time_in_force": "DAY"}
    assert copilot.reconcile(conn)[0]["result"] == "PENDIENTE"
    fake.holdings["AAPL"] = 0.015
    rec = copilot.reconcile(conn)[0]
    assert rec["result"] == "EJECUTADA" and abs(rec["est_price"] - 100) < 1e-6
    assert copilot.get_proposal(conn, pid)["status"] == "ABIERTA"


def test_real_day_order_expires_when_not_filled(env, monkeypatch):
    conn, fake, clock = env
    monkeypatch.setattr(config, "DRY_RUN", False)
    fake.invest = 3.0
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    copilot.review(conn, pid)
    copilot.execute(conn, pid)
    clock.advance(hours=7)  # 17:00 NY
    assert copilot.reconcile(conn)[0]["result"] == "NO_EJECUTADA"
    assert copilot.get_proposal(conn, pid)["status"] == "NO_EJECUTADA"


def test_wallbit_error_marks_failed_without_retry(env, monkeypatch):
    conn, fake, clock = env
    monkeypatch.setattr(config, "DRY_RUN", False)
    fake.invest = 3.0
    fake.fail_trade = WallbitError(422, {"message": "invalid"})
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    copilot.review(conn, pid)
    assert copilot.execute(conn, pid)["status"] == "FALLIDA"
    with pytest.raises(Refused):
        copilot.execute(conn, pid)


def test_real_buy_requires_investment_cash(env, monkeypatch):
    conn, fake, clock = env
    monkeypatch.setattr(config, "DRY_RUN", False)
    pid = copilot.propose(conn, buy(clock), "analista")["id"]
    copilot.review(conn, pid)
    with pytest.raises(Refused, match="fund_investment"):
        copilot.execute(conn, pid)
    assert fake.trades == []


def test_averaging_down_requires_new_thesis(env):
    conn, fake, clock = env
    pid = copilot.propose(conn, buy(clock, usd=1.0), "analista")["id"]
    copilot.review(conn, pid)
    copilot.execute(conn, pid)
    fake.prices["AAPL"] = 98.0
    p2 = copilot.propose(conn, buy(clock, usd=1.0, limit_price=98, entry=98, stop=93, target=110), "analista")["id"]
    assert "A4" in copilot.review(conn, p2)["blocking"]


def test_briefing_reports_history_and_status(env):
    conn, _, _ = env
    b = copilot.briefing(conn)
    assert b["errores"] == []
    assert b["transacciones_nuevas"] == 1
    assert b["historial_wallbit"][0]["type"] == "ADJUSTMENT_IN"
    assert b["gobernanza"]["diario_integro"]
    assert {w["symbol"] for w in b["lista_interes"]} == {"SPY", "AAPL"}
    assert copilot.briefing(conn)["transacciones_nuevas"] == 0
