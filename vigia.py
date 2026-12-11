"""Vigia: proceso en segundo plano que revisa precios y noticias, concilia ordenes,
crea alertas y te avisa con una notificacion de Windows. NUNCA opera.

Uso:
  python vigia.py            # bucle cada N minutos (constitucion.yaml -> vigia.intervalo_minutos)
  python vigia.py --once     # una sola pasada
  python vigia.py --once --forzar   # una pasada aunque el mercado este cerrado
"""
import argparse
import time
from datetime import datetime

import copilot
import db
import governance as gov
import news
import notify
import wallbit


def _symbols(conn) -> list[str]:
    s = {r["symbol"] for r in conn.execute("SELECT symbol FROM watchlist")}
    s |= {p["symbol"] for p in copilot.open_positions(conn)}
    return sorted(s)


def check_prices(conn, c: dict, symbols: list[str]) -> None:
    day = copilot.now().astimezone(gov.NY).date().isoformat()
    pause = 60.0 / max(1, c["vigia"]["max_peticiones_minuto"])
    watch = {r["symbol"]: dict(r) for r in conn.execute("SELECT * FROM watchlist")}
    positions = {p["symbol"]: p for p in copilot.positions_view(conn, refresh=False)}
    for sym in symbols:
        try:
            price, asset = copilot.fetch_price(conn, sym)
        except Exception as e:  # noqa: BLE001
            print(f"[vigia] {sym}: error de precio: {e}")
            continue
        time.sleep(pause)
        if price is None:
            continue
        mv = copilot.day_change_pct(conn, sym)
        w = watch.get(sym) or {}
        thr = w.get("drop_pct") or c["alertas"]["caida_dia_pct"]
        if mv is not None and mv <= -thr:
            copilot.add_alert(conn, "PRICE_DROP", sym, f"{sym} cae {mv:.1f}% hoy",
                              {"mov_dia_pct": mv}, f"{day}:PRICE_DROP:{sym}")
        if w.get("below_price") and price <= w["below_price"]:
            copilot.add_alert(conn, "BELOW_PRICE", sym, f"{sym} bajo tu umbral de precio",
                              {"price": price, "umbral": w["below_price"]}, f"{day}:BELOW:{sym}")
        pos = positions.get(sym)
        if pos:
            avg = pos["costo_promedio"]
            if avg and (price - avg) / avg * 100 <= -c["alertas"]["caida_desde_entrada_pct"]:
                copilot.add_alert(conn, "POSITION_DROP", sym, f"Tu posicion en {sym} cae desde tu entrada",
                                  {"price": price, "costo_promedio": avg}, f"{day}:POSDROP:{sym}")
            if pos["stop"] and price <= pos["stop"]:
                copilot.add_alert(conn, "STOP_HIT", sym, f"{sym} toco tu stop: revisar venta",
                                  {"price": price, "stop": pos["stop"]}, f"{day}:STOP:{sym}")
            if pos["objetivo"] and price >= pos["objetivo"]:
                copilot.add_alert(conn, "TARGET_HIT", sym, f"{sym} llego a tu objetivo",
                                  {"price": price, "objetivo": pos["objetivo"]}, f"{day}:TARGET:{sym}")
            exp = copilot._dt_safe(pos["tesis_vence"]) if pos["tesis_vence"] else None
            if exp and exp < copilot.now():
                copilot.add_alert(conn, "THESIS_EXPIRED", sym, f"Vencio la tesis de {sym}: decidir",
                                  {}, f"{day}:THESIS:{sym}")
            div = copilot._find(asset, "ex_date")
            if div:
                try:
                    days = (datetime.fromisoformat(str(div)[:10]).date()
                            - copilot.now().astimezone(gov.NY).date()).days
                    if 0 <= days <= c["alertas"]["dividendo_dias_antes"]:
                        copilot.add_alert(conn, "DIVIDEND", sym, f"{sym}: fecha ex-dividendo en {days} dias",
                                          {"ex_date": div}, f"DIV:{sym}:{div}")
                except ValueError:
                    pass


def check_idle_cash(conn) -> None:
    day = copilot.now().astimezone(gov.NY).date().isoformat()
    try:
        b = copilot.book(conn)
    except Exception:  # noqa: BLE001
        return
    if b["cash_usd"] >= 1 and not copilot.open_positions(conn):
        copilot.add_alert(conn, "IDLE_CASH", None, "Tienes dinero sin invertir y sin plan",
                          {}, f"{day}:IDLE")


def check_orders(conn) -> None:
    for r in copilot.reconcile(conn):
        if r["result"] in ("NO_EJECUTADA", "EJECUTADA"):
            copilot.add_alert(conn, "ORDER_" + r["result"], None,
                              f"Orden de la propuesta #{r['proposal_id']}: {r['result']}",
                              r, f"ORDER:{r['proposal_id']}:{r['result']}")


def check_news(conn, c: dict, symbols: list[str]) -> None:
    for sym in symbols:
        try:
            items = news.fetch(sym, c["vigia"]["noticias_por_simbolo"])
        except Exception as e:  # noqa: BLE001
            print(f"[vigia] noticias {sym}: {e}")
            continue
        for it in items:
            with db.tx(conn):
                cur = conn.execute(
                    "INSERT OR IGNORE INTO news(ts,symbol,title,url,source,published_at) VALUES(?,?,?,?,?,?)",
                    (db.iso(), sym, it["title"], it["url"], it["source"], it["published_at"]))
                new = cur.rowcount
            if new:
                copilot.add_alert(conn, "NEWS", sym, f"Noticia sobre {sym}: {it['title'][:120]}",
                                  {"url": it["url"], "source": it["source"]}, f"NEWS:{it['url']}")


def notify_new(conn) -> int:
    rows = conn.execute("SELECT id,kind,symbol,message FROM alerts WHERE notified=0 ORDER BY id").fetchall()
    if not rows:
        return 0
    news_rows = [r for r in rows if r["kind"] == "NEWS"]
    other = [r for r in rows if r["kind"] != "NEWS"]
    for r in other[:5]:
        notify.toast("Wallbit Copilot", r["message"])  # sin montos ni saldos
    if news_rows:
        syms = sorted({r["symbol"] for r in news_rows})
        notify.toast("Wallbit Copilot - noticias", f"{len(news_rows)} noticias nuevas: {', '.join(syms)}")
    with db.tx(conn):
        conn.executemany("UPDATE alerts SET notified=1 WHERE id=?", [(r["id"],) for r in rows])
    return len(rows)


def run_once(force: bool = False) -> dict:
    conn = db.connect()
    try:
        c = gov.load()
        copilot.seed_watchlist(conn)
        copilot.expire_stale(conn)
        symbols = _symbols(conn)
        is_open = gov.market_open(copilot.now())
        blocked = wallbit.blocked_until() > time.time()
        if not blocked:  # si Wallbit nos limito, no insistir (alargaria el bloqueo)
            if is_open or force:
                check_prices(conn, c, symbols)
                check_idle_cash(conn)
            try:
                check_orders(conn)
            except Exception as e:  # noqa: BLE001
                print(f"[vigia] conciliacion: {e}")
        check_news(conn, c, symbols)
        n = notify_new(conn)
        return {"mercado_abierto": is_open, "wallbit_bloqueado": blocked, "simbolos": symbols, "notificadas": n}
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Vigia del Wallbit Copilot (solo lectura)")
    ap.add_argument("--once", action="store_true", help="una sola pasada")
    ap.add_argument("--forzar", action="store_true", help="revisar precios aunque el mercado este cerrado")
    a = ap.parse_args()
    while True:
        try:
            print(f"[vigia] {db.iso()} {run_once(a.forzar)}")
        except Exception as e:  # noqa: BLE001 - el vigia no debe morir por un error puntual
            print(f"[vigia] error: {e}")
        if a.once:
            break
        time.sleep(gov.load()["vigia"]["intervalo_minutos"] * 60)


if __name__ == "__main__":
    main()
