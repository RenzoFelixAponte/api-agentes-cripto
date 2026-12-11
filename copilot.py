"""Logica del Copilot: propuestas, ejecucion unica, conciliacion, posiciones,
memoria, alertas, investigacion, aprendizaje y briefing.

La usan server.py (herramientas MCP) y vigia.py (proceso en segundo plano).
Toda escritura va en db.tx() y deja rastro en el diario encadenado.
"""
import json
import time
from datetime import datetime, timedelta, timezone

import config
import db
import governance as gov
import wallbit
from wallbit import Wallbit, WallbitError

WB = None  # cliente Wallbit (los tests lo reemplazan por uno falso)
CACHE_TTL = 15.0  # segundos: evita rafagas contra el limite de 60 pet./min (los tests lo ponen en 0)
_cache: dict = {}


def wb():
    global WB
    if WB is None:
        WB = Wallbit()
    return WB


def now() -> datetime:
    return db.utcnow()


def sim() -> int:
    """1 = cartera de papel (DRY_RUN), 0 = real."""
    return 1 if config.DRY_RUN else 0


class Refused(Exception):
    pass


def _find(obj, *names):
    if isinstance(obj, dict):
        for n in names:
            if n in obj:
                return obj[n]
        for v in obj.values():
            r = _find(v, *names)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, *names)
            if r is not None:
                return r
    return None


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur]


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def ny_midnight_utc() -> datetime:
    n = now().astimezone(gov.NY)
    return n.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


# ───────────────────────── precios ─────────────────────────

def fetch_price(conn, symbol: str) -> tuple[float | None, dict | None]:
    """Precio actual desde Wallbit; lo guarda en prices (historial propio)."""
    symbol = symbol.upper()
    a = wb().asset(symbol)
    p = _find(a, "price")
    p = float(p) if p is not None else None
    if p is not None:
        with db.tx(conn):
            conn.execute("INSERT INTO prices(ts,symbol,price) VALUES(?,?,?)",
                         (now().timestamp(), symbol, p))
    return p, a


def last_price(conn, symbol: str) -> float | None:
    r = conn.execute("SELECT price FROM prices WHERE symbol=? ORDER BY ts DESC LIMIT 1",
                     (symbol.upper(),)).fetchone()
    return r["price"] if r else None


def price_or_last(conn, symbol: str) -> float | None:
    if CACHE_TTL > 0:
        r = conn.execute("SELECT ts, price FROM prices WHERE symbol=? ORDER BY ts DESC LIMIT 1",
                         (symbol.upper(),)).fetchone()
        if r and now().timestamp() - r["ts"] < CACHE_TTL:
            return r["price"]
    try:
        p, _ = fetch_price(conn, symbol)
        return p if p is not None else last_price(conn, symbol)
    except Exception:  # noqa: BLE001 - sin red: usar el ultimo conocido
        return last_price(conn, symbol)


def day_change_pct(conn, symbol: str) -> float | None:
    """Variacion desde el primer snapshot del dia (NY). Wallbit no da cierre anterior."""
    t0 = ny_midnight_utc().timestamp()
    rows = conn.execute("SELECT price FROM prices WHERE symbol=? AND ts>=? ORDER BY ts",
                        (symbol.upper(), t0)).fetchall()
    if len(rows) < 2 or not rows[0]["price"]:
        return None
    return (rows[-1]["price"] - rows[0]["price"]) / rows[0]["price"] * 100


def price_history(conn, symbol: str, limit: int = 200) -> list[list]:
    rows = conn.execute("SELECT ts, price FROM prices WHERE symbol=? ORDER BY ts DESC LIMIT ?",
                        (symbol.upper(), limit)).fetchall()
    return [[datetime.fromtimestamp(r["ts"], timezone.utc).isoformat(timespec="seconds"), r["price"]]
            for r in reversed(rows)]


# ───────────────────────── cartera ─────────────────────────

def real_balances(fresh: bool = False) -> dict:
    """Saldos reales. fresh=True para decisiones de dinero (ejecutar, conciliar)."""
    hit = _cache.get("balances")
    if not fresh and CACHE_TTL > 0 and hit and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    v = _real_balances()
    _cache["balances"] = (time.monotonic(), v)
    return v


def _real_balances() -> dict:
    chk = wb().checking_balance()
    stk = wb().stocks_balance()
    checking = sum(float(x.get("balance") or 0) for x in (chk.get("data") or [])
                   if str(x.get("currency")).upper() == "USD")
    invest_cash, holdings = 0.0, {}
    for x in (stk.get("data") or []):
        s, sh = str(x.get("symbol", "")).upper(), float(x.get("shares") or 0)
        if s == "USD":
            invest_cash += sh  # la API reporta el efectivo de inversion como symbol USD
        elif sh > 0:
            holdings[s] = sh
    return {"checking_usd": checking, "invest_cash_usd": invest_cash, "holdings": holdings}


def open_positions(conn, symbol: str | None = None) -> list[dict]:
    q = "SELECT * FROM positions WHERE simulated=? AND status='ABIERTA'"
    args: list = [sim()]
    if symbol:
        q += " AND symbol=?"
        args.append(symbol.upper())
    return _rows(conn.execute(q, args))


def book(conn, real: dict | None = None) -> dict:
    """Cartera en el modo actual. En papel: efectivo real inicial +/- operaciones simuladas."""
    real = real if real is not None else real_balances()
    if not sim():
        return {"modo": "real", "cash_usd": real["checking_usd"] + real["invest_cash_usd"],
                "checking_usd": real["checking_usd"], "invest_cash_usd": real["invest_cash_usd"],
                "holdings": dict(real["holdings"])}
    flows = conn.execute(
        """SELECT COALESCE(SUM(CASE WHEN p.side='BUY' THEN -o.est_fill_price*o.shares_delta
                                    ELSE -o.est_fill_price*o.shares_delta END),0) AS net
           FROM orders o JOIN proposals p ON p.id=o.proposal_id
           WHERE o.simulated=1 AND o.reconciled='EJECUTADA'""").fetchone()["net"]
    start = real["checking_usd"] + real["invest_cash_usd"]
    holdings = {r["symbol"]: r["shares"] for r in open_positions(conn)}
    return {"modo": "papel (DRY_RUN)", "cash_usd": start + flows, "checking_usd": None,
            "invest_cash_usd": None, "holdings": holdings, "efectivo_real_inicial": start}


def orders_today(conn) -> int:
    return conn.execute("SELECT COUNT(*) n FROM orders WHERE simulated=? AND sent_at>=?",
                        (sim(), db.iso(ny_midnight_utc()))).fetchone()["n"]


def realized_today(conn) -> float:
    return conn.execute(
        "SELECT COALESCE(SUM(realized_pnl),0) s FROM orders WHERE simulated=? AND reconciled_at>=?",
        (sim(), db.iso(ny_midnight_utc()))).fetchone()["s"]


def last_loss_close(conn, symbol: str) -> datetime | None:
    r = conn.execute(
        """SELECT o.reconciled_at FROM orders o JOIN proposals p ON p.id=o.proposal_id
           WHERE o.simulated=? AND p.symbol=? AND p.side='SELL' AND o.realized_pnl<0
           ORDER BY o.reconciled_at DESC LIMIT 1""", (sim(), symbol.upper())).fetchone()
    return _dt(r["reconciled_at"]) if r else None


def build_ctx(conn, p: dict, real: dict | None = None) -> gov.Ctx:
    b = book(conn, real)
    sym = p["symbol"]
    price = price_or_last(conn, sym)
    pos = open_positions(conn, sym)
    pos_value = sum(sh * (last_price(conn, s) or 0) for s, sh in b["holdings"].items())
    return gov.Ctx(
        now=now(), dry_run=config.DRY_RUN, kill=config.KILL_FILE.exists(),
        cash_usd=b["cash_usd"], portfolio_value=b["cash_usd"] + pos_value, price=price,
        holding_shares=b["holdings"].get(sym, 0.0),
        holding_cost=pos[0]["cost_usd"] if pos else 0.0,
        open_symbols={s for s, sh in b["holdings"].items() if sh > 0},
        orders_today=orders_today(conn), realized_pnl_today=realized_today(conn),
        last_loss_close=last_loss_close(conn, sym), day_move_pct=day_change_pct(conn, sym))


# ───────────────────────── propuestas ─────────────────────────

FIELDS = ("symbol", "side", "usd", "order_type", "limit_price", "time_in_force", "entry", "stop",
          "target", "thesis", "premortem", "emotion", "conviction", "expires_at", "averaging_thesis")


def get_proposal(conn, pid: int) -> dict:
    r = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
    if not r:
        raise Refused(f"no existe la propuesta #{pid}")
    d = dict(r)
    d["overridden_rules"] = json.loads(d["overridden_rules"] or "[]")
    d["rules"] = _rows(conn.execute(
        "SELECT ts,phase,rule_id,result,detail,justification FROM rule_events WHERE proposal_id=? ORDER BY id",
        (pid,)))
    o = conn.execute("SELECT * FROM orders WHERE proposal_id=?", (pid,)).fetchone()
    d["order"] = dict(o) if o else None
    return d


def list_proposals(conn, status: str | None = None, limit: int = 20) -> list[dict]:
    q, args = "SELECT * FROM proposals WHERE simulated=?", [sim()]
    if status:
        q += " AND status=?"
        args.append(status.upper())
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return _rows(conn.execute(q, args))


def propose(conn, data: dict, agent: str) -> dict:
    p = {k: data.get(k) for k in FIELDS}
    p["symbol"] = str(p["symbol"] or "").upper().strip()
    p["side"] = str(p["side"] or "").upper()
    p["order_type"] = str(p["order_type"] or "LIMIT").upper()
    p["time_in_force"] = str(p["time_in_force"]).upper() if p["time_in_force"] else None
    if not p["symbol"] or p["side"] not in ("BUY", "SELL"):
        raise Refused("symbol y side (BUY/SELL) son obligatorios")
    try:
        p["usd"] = float(p["usd"])
    except (TypeError, ValueError):
        raise Refused("usd debe ser un numero") from None
    if p["usd"] <= 0:
        raise Refused("usd debe ser > 0")
    if not isinstance(p["thesis"], str) or not p["thesis"].strip():
        raise Refused("la tesis es obligatoria")
    if p["entry"] is None and p["limit_price"]:
        p["entry"] = p["limit_price"]
    ts = db.iso()
    with db.tx(conn):
        cur = conn.execute(
            f"""INSERT INTO proposals(created_at,updated_at,{','.join(FIELDS)},source_agent,simulated,status)
                VALUES(?,?,{','.join('?' * len(FIELDS))},?,?,'PROPUESTA')""",
            (ts, ts, *[p[k] for k in FIELDS], agent, sim()))
        pid = cur.lastrowid
        db.journal(conn, "proposal_created", agent, {**p, "id": pid}, ref=f"proposal:{pid}")
    return get_proposal(conn, pid)


def _record_rules(conn, pid: int, phase: str, results: list[dict], justification: str | None = None):
    ts = db.iso()
    for r in results:
        conn.execute(
            "INSERT INTO rule_events(ts,proposal_id,phase,rule_id,result,detail,justification) VALUES(?,?,?,?,?,?,?)",
            (ts, pid, phase, r["rule"], r["result"], r["detail"],
             justification if r["result"] == "override" else None))


def _apply_verdict(conn, pid: int, results: list[dict], c: dict, phase: str, actor: str,
                   justification: str | None = None, overridden: list | None = None) -> dict:
    status = gov.decide(results)
    blocking = [r["rule"] for r in results if r["result"] == "block"]
    ts = now()
    execute_after = db.iso(gov.cooling_until(ts, c)) if status == "ENFRIAMIENTO" else None
    approved_at = execute_after or (db.iso(ts) if status == "APROBADA" else None)
    with db.tx(conn):
        _record_rules(conn, pid, phase, results, justification)
        conn.execute(
            """UPDATE proposals SET status=?, status_reason=?, execute_after=?, approved_at=?,
               overridden_rules=COALESCE(?, overridden_rules), updated_at=? WHERE id=?""",
            (status, json.dumps(blocking), execute_after, approved_at,
             json.dumps(overridden) if overridden is not None else None, db.iso(ts), pid))
        db.journal(conn, "proposal_" + phase, actor,
                   {"id": pid, "status": status, "blocking": blocking, "justification": justification},
                   ref=f"proposal:{pid}")
    return {"id": pid, "status": status, "blocking": blocking, "execute_after": execute_after,
            "results": results}


def review(conn, pid: int, agent: str = "guardian") -> dict:
    p = get_proposal(conn, pid)
    if p["status"] != "PROPUESTA":
        raise Refused(f"la propuesta #{pid} esta en {p['status']}; solo se revisan PROPUESTAS")
    c = gov.load()
    res = gov.evaluate(p, build_ctx(conn, p), c, "review", set(p["overridden_rules"]))
    return _apply_verdict(conn, pid, res, c, "reviewed", agent)


def override(conn, pid: int, rules: list[str], justification: str, actor: str = "usuario") -> dict:
    p = get_proposal(conn, pid)
    c = gov.load()
    ov = c["overrides"]
    rules = [r.upper().strip() for r in rules]
    if p["status"] != "RECHAZADA":
        raise Refused("solo se puede hacer override de propuestas RECHAZADAS")
    if not ov["permitidos"]:
        raise Refused("la constitucion no permite overrides")
    forbidden = [r for r in rules if r in ov["no_permitidos"]]
    if forbidden:
        raise Refused(f"estas reglas nunca se pueden saltar: {forbidden}")
    blocking = set(json.loads(p["status_reason"] or "[]"))
    unknown = [r for r in rules if r not in blocking]
    if unknown:
        raise Refused(f"{unknown} no estan bloqueando esta propuesta (bloquean: {sorted(blocking)})")
    if len((justification or "").strip()) < ov["justificacion_min_caracteres"]:
        raise Refused(f"la justificacion debe tener al menos {ov['justificacion_min_caracteres']} caracteres")
    skip = sorted(set(p["overridden_rules"]) | set(rules))
    res = gov.evaluate(p, build_ctx(conn, p), c, "review", set(skip))
    return _apply_verdict(conn, pid, res, c, "overridden", actor, justification.strip(), skip)


def expire_stale(conn) -> list[int]:
    c = gov.load()
    hrs = c["exigencias"]["validez_aprobacion_horas"]
    n = now()
    expired = []
    for r in conn.execute("SELECT id,status,approved_at,created_at FROM proposals "
                          "WHERE status IN ('PROPUESTA','APROBADA','ENFRIAMIENTO')").fetchall():
        base = _dt(r["approved_at"]) if r["status"] != "PROPUESTA" else _dt(r["created_at"])
        limit_h = hrs if r["status"] != "PROPUESTA" else 24
        if base and n > base + timedelta(hours=limit_h):
            expired.append(r["id"])
    if expired:
        with db.tx(conn):
            for pid in expired:
                conn.execute("UPDATE proposals SET status='VENCIDA', updated_at=? WHERE id=?",
                             (db.iso(n), pid))
                db.journal(conn, "proposal_expired", "sistema", {"id": pid}, ref=f"proposal:{pid}")
    return expired


def _payload(p: dict, ctx: gov.Ctx) -> dict:
    pl = {"symbol": p["symbol"], "direction": p["side"], "currency": "USD", "order_type": p["order_type"]}
    pos_val = ctx.holding_shares * (ctx.price or 0)
    if p["side"] == "SELL" and pos_val and p["usd"] >= 0.98 * pos_val:
        pl["shares"] = ctx.holding_shares  # vender todo: por acciones, no por monto
    else:
        pl["amount"] = round(float(p["usd"]), 2)
    if p["order_type"] in ("LIMIT", "STOP_LIMIT"):
        pl["limit_price"] = p["limit_price"]
        pl["time_in_force"] = p["time_in_force"]
    return pl


def execute(conn, pid: int, actor: str = "trader") -> dict:
    """Unica puerta para operar. Ejecuta una vez una propuesta APROBADA."""
    expire_stale(conn)
    p = get_proposal(conn, pid)
    if p["simulated"] != sim():
        raise Refused("la propuesta se creo en otro modo (papel/real)")
    if p["status"] == "ENFRIAMIENTO":
        if now() < _dt(p["execute_after"]):
            raise Refused(f"en enfriamiento hasta {p['execute_after']} (UTC)")
    elif p["status"] != "APROBADA":
        raise Refused(f"la propuesta esta en {p['status']}; solo se ejecutan APROBADAS")
    c = gov.load()
    real = real_balances(fresh=True)
    ctx = build_ctx(conn, p, real)
    res = gov.evaluate(p, ctx, c, "execute", set(p["overridden_rules"]))
    blocks = [r for r in res if r["result"] == "block"]
    if blocks:
        with db.tx(conn):
            _record_rules(conn, pid, "execute", res)
            db.journal(conn, "execution_refused", actor, {"id": pid, "blocks": blocks}, ref=f"proposal:{pid}")
        return {"refused": True, "id": pid, "blocks": blocks}
    if config.DRY_RUN and not ctx.price:
        raise Refused("sin precio para simular la orden")
    if not config.DRY_RUN and p["side"] == "BUY" and real["invest_cash_usd"] + 1e-9 < p["usd"]:
        raise Refused("falta efectivo en la cuenta de inversion: usa fund_investment (minimo 1 USD)")

    pl = _payload(p, ctx)
    with db.tx(conn):
        cur = conn.execute("UPDATE proposals SET status='ENVIADA', updated_at=? "
                           "WHERE id=? AND status IN ('APROBADA','ENFRIAMIENTO')", (db.iso(), pid))
        if cur.rowcount != 1:
            raise Refused("la propuesta ya fue procesada")
        _record_rules(conn, pid, "execute", res)
        conn.execute("INSERT INTO orders(proposal_id,sent_at,simulated,payload,shares_before) VALUES(?,?,?,?,?)",
                     (pid, db.iso(), sim(), json.dumps(pl), ctx.holding_shares))
        db.journal(conn, "order_sent", actor, {"id": pid, "payload": pl, "simulated": bool(sim())},
                   ref=f"proposal:{pid}")

    if config.DRY_RUN:
        with db.tx(conn):
            conn.execute("UPDATE orders SET response=?, wallbit_status='REQUESTED' WHERE proposal_id=?",
                         (json.dumps({"simulated": True}), pid))
        rec = reconcile(conn)
        return {"id": pid, "simulated": True, "payload": pl,
                "result": next((r for r in rec if r["proposal_id"] == pid), None)}

    try:
        resp = wb().trade(pl)
    except WallbitError as e:
        with db.tx(conn):
            conn.execute("UPDATE orders SET response=?, wallbit_status=?, reconciled='FALLIDA', reconciled_at=? "
                         "WHERE proposal_id=?", (json.dumps(e.body, default=str), f"HTTP {e.status}", db.iso(), pid))
            conn.execute("UPDATE proposals SET status='FALLIDA', status_reason=?, updated_at=? WHERE id=?",
                         (json.dumps(e.body, default=str), db.iso(), pid))
            db.journal(conn, "order_failed", actor, {"id": pid, "status": e.status, "body": e.body},
                       ref=f"proposal:{pid}")
        return {"id": pid, "status": "FALLIDA", "http": e.status, "detail": e.body}
    except Exception as e:  # noqa: BLE001 - timeout/red: resultado desconocido
        with db.tx(conn):
            conn.execute("UPDATE orders SET response=?, reconciled='INCIERTA' WHERE proposal_id=?",
                         (str(e), pid))
            conn.execute("UPDATE proposals SET status='INCIERTA', updated_at=? WHERE id=?", (db.iso(), pid))
            db.journal(conn, "order_uncertain", actor, {"id": pid, "error": str(e)}, ref=f"proposal:{pid}")
        return {"id": pid, "status": "INCIERTA",
                "warning": "resultado desconocido: NO reintentar; usar reconcile_orders"}
    with db.tx(conn):
        conn.execute("UPDATE orders SET response=?, wallbit_status=? WHERE proposal_id=?",
                     (json.dumps(resp, default=str), str(_find(resp, "status")), pid))
        db.journal(conn, "order_ack", actor, {"id": pid, "response": resp}, ref=f"proposal:{pid}")
    return {"id": pid, "status": "ENVIADA", "wallbit_status": _find(resp, "status"),
            "note": "REQUESTED no significa ejecutada: usa reconcile_orders"}


def _day_order_expired(sent_at: str) -> bool:
    """Una orden DAY vence en el primer cierre (16:00 NY) posterior al envio."""
    s = _dt(sent_at).astimezone(gov.NY)
    close = s.replace(hour=16, minute=0, second=0, microsecond=0)
    if s >= close:
        close += timedelta(days=1)
    while close.weekday() >= 5:
        close += timedelta(days=1)
    return now() >= close + timedelta(minutes=5)


def reconcile(conn) -> list[dict]:
    """Compara ordenes pendientes con la cartera (la API no permite consultar ordenes)."""
    pending = _rows(conn.execute(
        """SELECT o.*, p.symbol, p.side, p.usd, p.order_type, p.limit_price FROM orders o
           JOIN proposals p ON p.id=o.proposal_id
           WHERE o.reconciled IS NULL OR o.reconciled='INCIERTA'"""))
    if not pending:
        return []
    real = real_balances(fresh=True) if any(not o["simulated"] for o in pending) else None
    out = []
    for o in pending:
        pl = json.loads(o["payload"])
        price = price_or_last(conn, o["symbol"])
        filled, delta = False, 0.0
        if o["simulated"]:
            if price:
                lim = o["limit_price"]
                filled = (o["order_type"] == "MARKET"
                          or (o["side"] == "BUY" and lim and price <= lim)
                          or (o["side"] == "SELL" and lim and price >= lim))
                if filled:
                    delta = (o["usd"] / price) if o["side"] == "BUY" else -(pl.get("shares") or o["usd"] / price)
        else:
            delta = real["holdings"].get(o["symbol"], 0.0) - (o["shares_before"] or 0)
            filled = (o["side"] == "BUY" and delta > 1e-9) or (o["side"] == "SELL" and delta < -1e-9)
        if filled:
            if o["side"] == "BUY":
                fill_usd = o["usd"]
            else:
                fill_usd = o["usd"] if "amount" in pl else abs(delta) * (price or 0)
            out.append(_apply_fill(conn, o, delta, fill_usd))
        elif _day_order_expired(o["sent_at"]):
            with db.tx(conn):
                conn.execute("UPDATE orders SET reconciled='NO_EJECUTADA', reconciled_at=? WHERE id=?",
                             (db.iso(), o["id"]))
                conn.execute("UPDATE proposals SET status='NO_EJECUTADA', updated_at=? WHERE id=?",
                             (db.iso(), o["proposal_id"]))
                db.journal(conn, "order_not_filled", "sistema", {"id": o["proposal_id"]},
                           ref=f"proposal:{o['proposal_id']}")
            out.append({"proposal_id": o["proposal_id"], "result": "NO_EJECUTADA"})
        else:
            out.append({"proposal_id": o["proposal_id"], "result": "PENDIENTE"})
    return out


def _apply_fill(conn, o: dict, delta: float, fill_usd: float) -> dict:
    s, sym, pid = o["simulated"], o["symbol"], o["proposal_id"]
    est = fill_usd / abs(delta) if delta else None
    realized = None
    ts = db.iso()
    with db.tx(conn):
        pos = conn.execute("SELECT * FROM positions WHERE simulated=? AND symbol=? AND status='ABIERTA'",
                           (s, sym)).fetchone()
        if o["side"] == "BUY":
            if pos:
                conn.execute("UPDATE positions SET shares=shares+?, cost_usd=cost_usd+? WHERE id=?",
                             (delta, fill_usd, pos["id"]))
                pos_id = pos["id"]
            else:
                pos_id = conn.execute(
                    "INSERT INTO positions(symbol,simulated,proposal_id,opened_at,shares,cost_usd) VALUES(?,?,?,?,?,?)",
                    (sym, s, pid, ts, delta, fill_usd)).lastrowid
            conn.execute("UPDATE proposals SET status='ABIERTA', position_id=?, updated_at=? WHERE id=?",
                         (pos_id, ts, pid))
        else:
            pos_id = pos["id"] if pos else None
            if pos:
                sold = -delta
                frac = min(1.0, sold / pos["shares"]) if pos["shares"] > 0 else 1.0
                cost_part = pos["cost_usd"] * frac
                realized = fill_usd - cost_part
                closed = frac >= 0.999 or pos["shares"] - sold <= 1e-6
                conn.execute(
                    """UPDATE positions SET shares=?, cost_usd=?, proceeds_usd=proceeds_usd+?,
                       realized_pnl=realized_pnl+?, status=?, closed_at=? WHERE id=?""",
                    (0 if closed else pos["shares"] - sold, 0 if closed else pos["cost_usd"] - cost_part,
                     fill_usd, realized, "CERRADA" if closed else "ABIERTA", ts if closed else None, pos["id"]))
                if closed:
                    conn.execute("UPDATE proposals SET status='CERRADA', updated_at=? "
                                 "WHERE position_id=? AND side='BUY' AND status='ABIERTA'", (ts, pos["id"]))
            conn.execute("UPDATE proposals SET status='EJECUTADA', position_id=?, updated_at=? WHERE id=?",
                         (pos_id, ts, pid))
        conn.execute("""UPDATE orders SET reconciled='EJECUTADA', reconciled_at=?, shares_delta=?,
                        est_fill_price=?, realized_pnl=? WHERE id=?""", (ts, delta, est, realized, o["id"]))
        db.journal(conn, "order_filled", "sistema",
                   {"id": pid, "shares_delta": delta, "est_fill_price": est, "realized_pnl": realized},
                   ref=f"proposal:{pid}")
    return {"proposal_id": pid, "result": "EJECUTADA", "shares": delta, "est_price": est,
            "realized_pnl": realized}


def positions_view(conn, refresh: bool = True) -> list[dict]:
    out = []
    for pos in open_positions(conn):
        price = price_or_last(conn, pos["symbol"]) if refresh else last_price(conn, pos["symbol"])
        prop = conn.execute("SELECT * FROM proposals WHERE position_id=? AND side='BUY' ORDER BY id LIMIT 1",
                            (pos["id"],)).fetchone()
        value = pos["shares"] * price if price else None
        avg = pos["cost_usd"] / pos["shares"] if pos["shares"] else None
        out.append({
            "position_id": pos["id"], "symbol": pos["symbol"], "simulada": bool(pos["simulated"]),
            "abierta": pos["opened_at"], "acciones": pos["shares"], "costo_usd": round(pos["cost_usd"], 4),
            "costo_promedio": avg, "precio": price, "valor_usd": value,
            "pnl_no_realizado_usd": (value - pos["cost_usd"]) if value is not None else None,
            "pnl_pct": ((value - pos["cost_usd"]) / pos["cost_usd"] * 100) if value and pos["cost_usd"] else None,
            "mov_dia_pct": day_change_pct(conn, pos["symbol"]),
            "tesis": prop["thesis"] if prop else None, "stop": prop["stop"] if prop else None,
            "objetivo": prop["target"] if prop else None, "tesis_vence": prop["expires_at"] if prop else None,
            "emocion": prop["emotion"] if prop else None})
    return out


def transfer(conn, from_acct: str, to_acct: str, amount: float, actor: str = "trader") -> dict:
    if config.KILL_FILE.exists():
        raise Refused("kill switch activo")
    if amount < 1:
        raise Refused("Wallbit exige un minimo de 1 USD")
    if config.DRY_RUN:
        with db.tx(conn):
            db.journal(conn, "transfer_simulated", actor, {"from": from_acct, "to": to_acct, "amount": amount})
        return {"simulated": True, "from": from_acct, "to": to_acct, "amount": amount}
    resp = wb().transfer(from_acct, to_acct, amount)
    with db.tx(conn):
        db.journal(conn, "transfer", actor, {"from": from_acct, "to": to_acct, "amount": amount,
                                             "response": resp})
    return resp


# ───────────────────────── memoria ─────────────────────────

def sync_transactions(conn) -> int:
    new = 0
    for page in range(1, 6):
        r = wb().transactions(page=page, limit=50)
        d = r.get("data") or {}
        rows = d.get("data") if isinstance(d, dict) else d
        if not rows:
            break
        page_new = 0
        with db.tx(conn):
            for t in rows:
                cur = conn.execute(
                    """INSERT OR IGNORE INTO wallbit_tx(uuid,created_at,type,status,source_currency,
                       dest_currency,source_amount,dest_amount,counterparty) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (t.get("uuid"), t.get("created_at"), t.get("type"), t.get("status"),
                     (t.get("source_currency") or {}).get("code"), (t.get("dest_currency") or {}).get("code"),
                     t.get("source_amount"), t.get("dest_amount"), t.get("external_address")))
                page_new += cur.rowcount
            if page_new:
                db.journal(conn, "transactions_synced", "cronista", {"new": page_new, "page": page})
        new += page_new
        if page_new < len(rows) or page >= int((d.get("pages") if isinstance(d, dict) else 1) or 1):
            break
    return new


def transactions_history(conn, limit: int = 20) -> list[dict]:
    return _rows(conn.execute(
        "SELECT created_at,type,status,dest_currency AS moneda,dest_amount AS monto,counterparty "
        "FROM wallbit_tx ORDER BY created_at DESC LIMIT ?", (limit,)))


def journal_note(conn, text: str, actor: str, tags: list[str] | None = None) -> int:
    with db.tx(conn):
        return db.journal(conn, "note", actor, {"text": text, "tags": tags or []})


def get_journal(conn, limit: int = 30, event: str | None = None) -> list[dict]:
    q, args = "SELECT id,ts,event,actor,ref,payload FROM journal", []
    if event:
        q += " WHERE event=?"
        args.append(event)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = _rows(conn.execute(q, args))
    for r in rows:
        r["payload"] = json.loads(r["payload"])
    return rows


# ───────────────────────── alertas ─────────────────────────

def seed_watchlist(conn) -> None:
    if db.meta_get(conn, "watchlist_seeded"):
        return
    with db.tx(conn):
        for s in gov.load()["vigia"].get("lista_inicial", []):
            conn.execute("INSERT OR IGNORE INTO watchlist(symbol,added_at) VALUES(?,?)", (s.upper(), db.iso()))
        db.meta_set(conn, "watchlist_seeded", db.iso())


def add_watch(conn, symbol: str, drop_pct: float | None = None, below_price: float | None = None,
              note: str | None = None) -> dict:
    s = symbol.upper().strip()
    with db.tx(conn):
        conn.execute("""INSERT INTO watchlist(symbol,added_at,drop_pct,below_price,note) VALUES(?,?,?,?,?)
                        ON CONFLICT(symbol) DO UPDATE SET drop_pct=excluded.drop_pct,
                        below_price=excluded.below_price, note=excluded.note""",
                     (s, db.iso(), drop_pct, below_price, note))
        db.journal(conn, "watch_added", "vigia", {"symbol": s, "drop_pct": drop_pct, "below_price": below_price})
    return {"symbol": s, "drop_pct": drop_pct, "below_price": below_price, "note": note}


def remove_watch(conn, symbol: str) -> bool:
    with db.tx(conn):
        n = conn.execute("DELETE FROM watchlist WHERE symbol=?", (symbol.upper(),)).rowcount
        if n:
            db.journal(conn, "watch_removed", "vigia", {"symbol": symbol.upper()})
    return bool(n)


def list_watchlist(conn) -> list[dict]:
    rows = _rows(conn.execute("SELECT * FROM watchlist ORDER BY symbol"))
    for r in rows:
        r["ultimo_precio"] = last_price(conn, r["symbol"])
        r["mov_dia_pct"] = day_change_pct(conn, r["symbol"])
    return rows


def add_alert(conn, kind: str, symbol: str | None, message: str, data: dict | None = None,
              dedupe: str | None = None) -> int | None:
    with db.tx(conn):
        cur = conn.execute(
            "INSERT OR IGNORE INTO alerts(ts,kind,symbol,message,data,dedupe) VALUES(?,?,?,?,?,?)",
            (db.iso(), kind, symbol, message, json.dumps(data or {}, default=str), dedupe))
        if cur.rowcount:
            db.journal(conn, "alert", "vigia", {"kind": kind, "symbol": symbol, "message": message})
            return cur.lastrowid
    return None


def list_alerts(conn, status: str | None = "NUEVA", limit: int = 30) -> list[dict]:
    q, args = "SELECT id,ts,kind,symbol,message,status FROM alerts", []
    if status:
        q += " WHERE status=?"
        args.append(status.upper())
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return _rows(conn.execute(q, args))


def ack_alerts(conn, ids: list[int], status: str = "VISTA") -> int:
    with db.tx(conn):
        n = 0
        for i in ids:
            n += conn.execute("UPDATE alerts SET status=? WHERE id=?", (status.upper(), i)).rowcount
    return n


# ───────────────────────── investigacion ─────────────────────────

def save_research(conn, symbol: str, cause: str, confidence: str, sources: list[str],
                  thesis_impact: str, move_pct: float | None = None, market_move_pct: float | None = None,
                  alert_id: int | None = None) -> dict:
    confidence = (confidence or "").lower()
    if confidence not in ("alta", "media", "baja"):
        raise Refused("confidence debe ser alta, media o baja")
    if not sources:
        raise Refused("incluye al menos una fuente (URL)")
    with db.tx(conn):
        rid = conn.execute(
            """INSERT INTO research(ts,symbol,alert_id,move_pct,market_move_pct,cause,confidence,sources,thesis_impact)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (db.iso(), symbol.upper(), alert_id, move_pct, market_move_pct, cause, confidence,
             json.dumps(sources), thesis_impact)).lastrowid
        if alert_id:
            conn.execute("UPDATE alerts SET status='INVESTIGADA' WHERE id=?", (alert_id,))
        db.journal(conn, "research_saved", "investigador",
                   {"id": rid, "symbol": symbol.upper(), "cause": cause, "confidence": confidence})
    return {"id": rid}


def get_research(conn, symbol: str | None = None, limit: int = 10) -> list[dict]:
    q, args = "SELECT * FROM research", []
    if symbol:
        q += " WHERE symbol=?"
        args.append(symbol.upper())
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    rows = _rows(conn.execute(q, args))
    for r in rows:
        r["sources"] = json.loads(r["sources"] or "[]")
    return rows


# ───────────────────────── aprendizaje ─────────────────────────

def create_review(conn, position_id: int, followed_plan: bool, went_well: str, went_wrong: str,
                  premortem_check: str = "", emotion_note: str = "") -> dict:
    pos = conn.execute("SELECT * FROM positions WHERE id=?", (position_id,)).fetchone()
    if not pos or pos["status"] != "CERRADA":
        raise Refused("solo se revisan posiciones CERRADAS")
    with db.tx(conn):
        rid = conn.execute(
            """INSERT INTO reviews(ts,position_id,followed_plan,went_well,went_wrong,premortem_check,emotion_note)
               VALUES(?,?,?,?,?,?,?)""",
            (db.iso(), position_id, int(bool(followed_plan)), went_well, went_wrong, premortem_check,
             emotion_note)).lastrowid
        conn.execute("UPDATE proposals SET status='REVISADA', updated_at=? WHERE position_id=? AND side='BUY'",
                     (db.iso(), position_id))
        db.journal(conn, "review_created", "coach",
                   {"review_id": rid, "position_id": position_id, "followed_plan": bool(followed_plan),
                    "pnl": pos["realized_pnl"]})
    return {"review_id": rid}


def add_lesson(conn, text: str, tags: list[str] | None = None, symbol: str | None = None,
               review_id: int | None = None) -> dict:
    with db.tx(conn):
        lid = conn.execute("INSERT INTO lessons(ts,text,tags,symbol,review_id) VALUES(?,?,?,?,?)",
                           (db.iso(), text, json.dumps(tags or []), symbol.upper() if symbol else None,
                            review_id)).lastrowid
        db.journal(conn, "lesson_added", "coach", {"id": lid, "text": text, "tags": tags})
    return {"lesson_id": lid}


def get_lessons(conn, symbol: str | None = None, limit: int = 10) -> list[dict]:
    if symbol:
        rows = conn.execute("SELECT * FROM lessons WHERE active=1 AND (symbol IS NULL OR symbol=?) "
                            "ORDER BY id DESC LIMIT ?", (symbol.upper(), limit))
    else:
        rows = conn.execute("SELECT * FROM lessons WHERE active=1 ORDER BY id DESC LIMIT ?", (limit,))
    out = _rows(rows)
    for r in out:
        r["tags"] = json.loads(r["tags"] or "[]")
    return out


def stats(conn) -> dict:
    s = sim()
    closed = _rows(conn.execute("SELECT * FROM positions WHERE simulated=? AND status='CERRADA'", (s,)))
    wins = [p for p in closed if p["realized_pnl"] > 0]
    total = sum(p["realized_pnl"] for p in closed)
    by_status = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) n FROM proposals WHERE simulated=? GROUP BY status", (s,))}
    reviewed_props = conn.execute(
        "SELECT COUNT(*) n FROM proposals WHERE simulated=? AND status!='PROPUESTA'", (s,)).fetchone()["n"]
    overrides = conn.execute(
        """SELECT COUNT(DISTINCT r.proposal_id) n FROM rule_events r JOIN proposals p ON p.id=r.proposal_id
           WHERE p.simulated=? AND r.result='override'""", (s,)).fetchone()["n"]
    reviews = _rows(conn.execute(
        "SELECT r.* FROM reviews r JOIN positions p ON p.id=r.position_id WHERE p.simulated=?", (s,)))
    followed = sum(r["followed_plan"] for r in reviews)
    # Puntaje de disciplina (0-100): plan seguido 50%, sin overrides 30%, cierres revisados 20%
    f_plan = followed / len(reviews) if reviews else 1.0
    f_over = 1 - overrides / reviewed_props if reviewed_props else 1.0
    f_rev = len(reviews) / len(closed) if closed else 1.0
    discipline = round(100 * (0.5 * f_plan + 0.3 * f_over + 0.2 * f_rev))
    emotions: dict = {}
    for p in closed:
        prop = conn.execute("SELECT emotion FROM proposals WHERE position_id=? AND side='BUY' LIMIT 1",
                            (p["id"],)).fetchone()
        e = (prop["emotion"] if prop else None) or "sin_etiqueta"
        d = emotions.setdefault(e, {"operaciones": 0, "pnl_usd": 0.0})
        d["operaciones"] += 1
        d["pnl_usd"] += p["realized_pnl"]
    shadow = []
    for p in _rows(conn.execute(
            "SELECT id,symbol,entry,status,created_at FROM proposals WHERE simulated=? AND side='BUY' "
            "AND status IN ('RECHAZADA','VENCIDA','NO_EJECUTADA') AND entry>0 ORDER BY id DESC LIMIT 20", (s,))):
        lp = last_price(conn, p["symbol"])
        if lp:
            shadow.append({**p, "precio_actual": lp, "rend_hipotetico_pct": (lp - p["entry"]) / p["entry"] * 100})
    return {
        "modo": "papel" if s else "real",
        "cerradas": len(closed), "ganadoras": len(wins),
        "tasa_acierto": (len(wins) / len(closed)) if closed else None,
        "pnl_realizado_usd": round(total, 4),
        "pnl_medio_usd": round(total / len(closed), 4) if closed else None,
        "propuestas_por_estado": by_status, "overrides": overrides,
        "revisiones": len(reviews), "plan_seguido": followed,
        "puntaje_disciplina": discipline,
        "puntaje_detalle": {"plan_seguido": f_plan, "sin_overrides": f_over, "cierres_revisados": f_rev},
        "por_emocion": emotions,
        "cartera_sombra": shadow,
        "cartera_sombra_rend_medio_pct": (sum(x["rend_hipotetico_pct"] for x in shadow) / len(shadow))
        if shadow else None,
    }


def governance_status(conn) -> dict:
    c = gov.load()
    return {"modo": "papel (DRY_RUN)" if config.DRY_RUN else "REAL", "kill_switch": config.KILL_FILE.exists(),
            "mercado_abierto": gov.market_open(now()), "ordenes_hoy": orders_today(conn),
            "max_ordenes_dia": c["limites"]["max_ordenes_dia"],
            "pnl_realizado_hoy": realized_today(conn),
            "max_perdida_dia_usd": c["limites"]["max_perdida_dia_usd"],
            "diario_integro": db.verify_journal(conn)["ok"],
            "wallbit_bloqueado_seg": max(0, int(wallbit.blocked_until() - time.time()))}


# ───────────────────────── briefing ─────────────────────────

def briefing(conn) -> dict:
    out: dict = {"generado": db.iso(), "errores": []}

    def attempt(key, fn):
        try:
            out[key] = fn()
        except Exception as e:  # noqa: BLE001 - el briefing nunca falla entero
            out["errores"].append(f"{key}: {e}")

    seed_watchlist(conn)
    attempt("transacciones_nuevas", lambda: sync_transactions(conn))
    attempt("propuestas_vencidas", lambda: expire_stale(conn))
    attempt("conciliacion", lambda: reconcile(conn))
    attempt("cartera", lambda: book(conn))
    attempt("posiciones_abiertas", lambda: positions_view(conn))
    out["historial_wallbit"] = transactions_history(conn, 10)
    out["posiciones_cerradas_recientes"] = _rows(conn.execute(
        "SELECT id,symbol,opened_at,closed_at,cost_usd,proceeds_usd,realized_pnl FROM positions "
        "WHERE simulated=? AND status='CERRADA' ORDER BY closed_at DESC LIMIT 5", (sim(),)))
    out["propuestas_activas"] = _rows(conn.execute(
        "SELECT id,symbol,side,usd,status,execute_after,created_at FROM proposals WHERE simulated=? AND status IN "
        "('PROPUESTA','APROBADA','ENFRIAMIENTO','ENVIADA','INCIERTA') ORDER BY id DESC", (sim(),)))
    out["alertas_nuevas"] = list_alerts(conn, "NUEVA", 20)

    def watch():
        for w in list_watchlist(conn):
            price_or_last(conn, w["symbol"])
        return list_watchlist(conn)
    attempt("lista_interes", watch)

    thr = gov.load()["alertas"]["caida_dia_pct"]
    today = db.iso(ny_midnight_utc())
    researched = {r["symbol"] for r in conn.execute("SELECT symbol FROM research WHERE ts>=?", (today,))}
    movers = []
    for item in (out.get("posiciones_abiertas") or []) + (out.get("lista_interes") or []):
        mv = item.get("mov_dia_pct")
        if mv is not None and abs(mv) >= thr and item["symbol"] not in researched:
            movers.append({"symbol": item["symbol"], "mov_dia_pct": mv})
    for a in out["alertas_nuevas"]:
        if a["kind"] == "NEWS" and a["symbol"] not in researched:
            movers.append({"symbol": a["symbol"], "motivo": "noticias sin investigar"})
    seen, uniq = set(), []
    for m in movers:
        if m["symbol"] not in seen:
            seen.add(m["symbol"])
            uniq.append(m)
    out["por_investigar"] = uniq[:3]
    out["revisiones_pendientes"] = _rows(conn.execute(
        "SELECT p.id AS position_id, p.symbol, p.realized_pnl FROM positions p LEFT JOIN reviews r "
        "ON r.position_id=p.id WHERE p.simulated=? AND p.status='CERRADA' AND r.id IS NULL", (sim(),)))
    out["tesis_vencidas"] = [p for p in (out.get("posiciones_abiertas") or [])
                             if p.get("tesis_vence") and _dt_safe(p["tesis_vence"]) and _dt_safe(p["tesis_vence"]) < now()]
    out["lecciones"] = get_lessons(conn, limit=5)
    out["estadisticas"] = stats(conn)
    out["gobernanza"] = governance_status(conn)
    return out


def _dt_safe(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=gov.NY)
    except ValueError:
        return None
