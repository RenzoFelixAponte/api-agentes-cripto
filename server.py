"""Servidor MCP wallbit-copilot: memoria + gobernanza + alertas sobre Wallbit.

La unica forma de operar es execute_proposal (propuesta APROBADA por el motor de
gobernanza). Ver docs/DISENO.md.
"""
import logging

from mcp.server.fastmcp import FastMCP

import copilot
import db
import governance as gov
from copilot import Refused
from wallbit import WallbitError

logging.getLogger("httpx").setLevel(logging.WARNING)  # no loguear URLs

mcp = FastMCP("wallbit-copilot")


def _run(fn, *a, **kw):
    conn = db.connect()
    try:
        return fn(conn, *a, **kw)
    except Refused as e:
        return {"refused": True, "reason": str(e)}
    except WallbitError as e:
        return {"error": True, "status": e.status, "detail": e.body}
    except Exception as e:  # noqa: BLE001 - devolver un error legible al agente
        return {"error": True, "detail": f"{type(e).__name__}: {e}"}
    finally:
        conn.close()


def _wb(fn, *a, **kw):
    return _run(lambda conn: fn(*a, **kw))


# ───────────── Arranque ─────────────
@mcp.tool()
def get_briefing() -> dict:
    """Resumen completo para /iniciar: cartera, historial, posiciones con tesis, propuestas activas,
    alertas nuevas, simbolos por investigar, lecciones, estadisticas y estado de gobernanza."""
    return _run(copilot.briefing)


# ───────────── Wallbit: lectura ─────────────
@mcp.tool()
def get_portfolio() -> dict:
    """Saldos reales (checking e inversion) y acciones en Wallbit, mas la vista del modo actual."""
    return _run(lambda c: {"real": copilot.real_balances(), "modo_actual": copilot.book(c)})


@mcp.tool()
def get_asset(symbol: str) -> dict:
    """Detalle de un activo: precio, sector, descripcion, dividendos."""
    return _wb(lambda: copilot.wb().asset(symbol.upper()))


@mcp.tool()
def get_quote(symbol: str) -> dict:
    """Precio actual (Wallbit) y movimiento del dia segun snapshots propios. Guarda el precio."""
    return _run(lambda c: {"symbol": symbol.upper(), "price": copilot.fetch_price(c, symbol)[0],
                           "mov_dia_pct": copilot.day_change_pct(c, symbol)})


@mcp.tool()
def search_assets(search: str = "", category: str = "", page: int = 1, limit: int = 20) -> dict:
    """Activos operables en Wallbit. category: MOST_POPULAR, ETF, DIVIDENDS, TECHNOLOGY, HEALTH,
    CONSUMER_GOODS, ENERGY_AND_WATER, FINANCE, REAL_ESTATE, TREASURY_BILLS, VIDEOGAMES, ARGENTINA_ADR."""
    return _wb(lambda: copilot.wb().assets(category or None, search or None, page, limit))


@mcp.tool()
def get_fees() -> dict:
    """Comisiones de trading de tu tier."""
    return _wb(lambda: copilot.wb().fees())


@mcp.tool()
def get_transactions(page: int = 1, limit: int = 20, type: str = "", status: str = "",
                     from_date: str = "", to_date: str = "") -> dict:
    """Historial de transacciones en Wallbit (limit 10, 20 o 50)."""
    return _wb(lambda: copilot.wb().transactions(page=page, limit=limit, type=type or None,
                                                 status=status or None, from_date=from_date or None,
                                                 to_date=to_date or None))


@mcp.tool()
def get_fx_rate(source_currency: str, dest_currency: str) -> dict:
    """Tipo de cambio entre dos monedas (p. ej. USD -> PEN)."""
    return _wb(lambda: copilot.wb().rate(source_currency, dest_currency))


# ───────────── Precios propios ─────────────
@mcp.tool()
def snapshot_prices(symbols: list[str]) -> dict:
    """Guarda el precio actual de hasta 20 simbolos (Wallbit no da historico: esto lo construye)."""
    def f(c):
        return {s.upper(): copilot.price_or_last(c, s) for s in symbols[:20]}
    return _run(f)


@mcp.tool()
def get_price_history(symbol: str, limit: int = 200) -> dict:
    """Historial propio de precios [ts_utc, precio], del mas antiguo al mas reciente."""
    return _run(lambda c: {"symbol": symbol.upper(), "points": copilot.price_history(c, symbol, limit),
                           "mov_dia_pct": copilot.day_change_pct(c, symbol)})


# ───────────── Memoria (Cronista) ─────────────
@mcp.tool()
def journal_note(text: str, actor: str, tags: list[str] | None = None) -> dict:
    """Anota en el diario (encadenado con hash) una observacion, decision o razonamiento."""
    return _run(lambda c: {"journal_id": copilot.journal_note(c, text, actor, tags)})


@mcp.tool()
def get_journal(limit: int = 30, event: str = "") -> dict:
    """Ultimos eventos del diario (opcional: filtrar por tipo de evento)."""
    return _run(lambda c: {"entries": copilot.get_journal(c, limit, event or None)})


@mcp.tool()
def verify_journal() -> dict:
    """Verifica que nadie haya alterado el diario (cadena de hashes)."""
    return _run(db.verify_journal)


@mcp.tool()
def sync_transactions() -> dict:
    """Copia las transacciones nuevas de Wallbit a la memoria local."""
    return _run(lambda c: {"nuevas": copilot.sync_transactions(c), "ultimas": copilot.transactions_history(c, 10)})


@mcp.tool()
def get_positions() -> dict:
    """Posiciones abiertas con costo, valor, P&L, tesis, stop, objetivo y vencimiento."""
    return _run(lambda c: {"modo": "papel" if copilot.sim() else "real", "posiciones": copilot.positions_view(c)})


# ───────────── Decisiones ─────────────
@mcp.tool()
def propose_trade(symbol: str, side: str, usd: float, thesis: str, order_type: str = "LIMIT",
                  limit_price: float | None = None, time_in_force: str = "DAY", entry: float | None = None,
                  stop: float | None = None, target: float | None = None, premortem: str = "",
                  emotion: str = "", conviction: int | None = None, expires_at: str = "",
                  averaging_thesis: str = "", agent: str = "analista") -> dict:
    """Crea una propuesta (estado PROPUESTA). No ejecuta nada.

    thesis: por que (min. segun constitucion). premortem: que podria salir mal.
    emotion: conviccion, calma, euforia, miedo, fomo, revancha, ansiedad (las fuertes activan enfriamiento).
    conviction: 1-5. expires_at: fecha ISO en que vence la tesis (p. ej. 2026-12-20T16:00:00-05:00).
    stop < entrada < objetivo para compras. averaging_thesis: solo si promedias a la baja.
    """
    data = dict(symbol=symbol, side=side, usd=usd, order_type=order_type, limit_price=limit_price,
                time_in_force=time_in_force, entry=entry, stop=stop, target=target, thesis=thesis,
                premortem=premortem, emotion=emotion, conviction=conviction, expires_at=expires_at or None,
                averaging_thesis=averaging_thesis or None)
    return _run(lambda c: copilot.propose(c, data, agent))


@mcp.tool()
def get_proposal(proposal_id: int) -> dict:
    """Detalle de una propuesta con todas las reglas evaluadas y su orden."""
    return _run(lambda c: copilot.get_proposal(c, proposal_id))


@mcp.tool()
def list_proposals(status: str = "", limit: int = 20) -> dict:
    """Propuestas del modo actual (opcional: por estado)."""
    return _run(lambda c: {"proposals": copilot.list_proposals(c, status or None, limit)})


@mcp.tool()
def review_proposal(proposal_id: int) -> dict:
    """El motor de gobernanza evalua la propuesta contra la constitucion: APROBADA, ENFRIAMIENTO o
    RECHAZADA. Devuelve cada regla con su resultado."""
    return _run(lambda c: copilot.review(c, proposal_id, "guardian"))


@mcp.tool()
def override_rule(proposal_id: int, rules: list[str], justification: str) -> dict:
    """SOLO A PEDIDO EXPLICITO DEL USUARIO. Salta reglas que bloquean una propuesta RECHAZADA,
    con una justificacion escrita por el usuario. Algunas reglas nunca se pueden saltar."""
    return _run(lambda c: copilot.override(c, proposal_id, rules, justification, "usuario"))


# ───────────── Ejecucion (Trader) ─────────────
@mcp.tool()
def execute_proposal(proposal_id: int) -> dict:
    """Ejecuta UNA VEZ una propuesta APROBADA (o en ENFRIAMIENTO ya cumplido). Revalida las reglas.
    En DRY_RUN la simula. Una orden REQUESTED no esta ejecutada: luego usar reconcile_orders."""
    return _run(lambda c: copilot.execute(c, proposal_id, "trader"))


@mcp.tool()
def reconcile_orders() -> dict:
    """Compara las ordenes pendientes con la cartera real para saber si se ejecutaron."""
    return _run(lambda c: {"results": copilot.reconcile(c)})


@mcp.tool()
def fund_investment(amount_usd: float) -> dict:
    """Mueve USD de checking a la cuenta de inversion (minimo 1 USD)."""
    return _run(lambda c: copilot.transfer(c, "DEFAULT", "INVESTMENT", amount_usd))


@mcp.tool()
def withdraw_investment(amount_usd: float) -> dict:
    """Mueve USD de la cuenta de inversion a checking (minimo 1 USD)."""
    return _run(lambda c: copilot.transfer(c, "INVESTMENT", "DEFAULT", amount_usd))


# ───────────── Alertas (Vigia) ─────────────
@mcp.tool()
def add_watch(symbol: str, drop_pct: float | None = None, below_price: float | None = None,
              note: str = "") -> dict:
    """Agrega o actualiza un simbolo en la lista de interes (umbral de caida % y/o precio minimo)."""
    return _run(lambda c: copilot.add_watch(c, symbol, drop_pct, below_price, note or None))


@mcp.tool()
def remove_watch(symbol: str) -> dict:
    """Quita un simbolo de la lista de interes."""
    return _run(lambda c: {"removed": copilot.remove_watch(c, symbol)})


@mcp.tool()
def list_watchlist() -> dict:
    """Lista de interes con ultimo precio y movimiento del dia."""
    return _run(lambda c: {"watchlist": copilot.list_watchlist(c)})


@mcp.tool()
def list_alerts(status: str = "NUEVA", limit: int = 30) -> dict:
    """Alertas (NUEVA, VISTA, INVESTIGADA; vacio = todas)."""
    return _run(lambda c: {"alerts": copilot.list_alerts(c, status or None, limit)})


@mcp.tool()
def ack_alert(alert_ids: list[int], status: str = "VISTA") -> dict:
    """Marca alertas como VISTA (o INVESTIGADA)."""
    return _run(lambda c: {"updated": copilot.ack_alerts(c, alert_ids, status)})


# ───────────── Investigacion ─────────────
@mcp.tool()
def save_research(symbol: str, cause: str, confidence: str, sources: list[str], thesis_impact: str,
                  move_pct: float | None = None, market_move_pct: float | None = None,
                  alert_id: int | None = None) -> dict:
    """Guarda la explicacion de un movimiento. confidence: alta|media|baja. sources: URLs.
    Distinguir causa probable de simple coincidencia y comparar con el mercado (SPY)."""
    return _run(lambda c: copilot.save_research(c, symbol, cause, confidence, sources, thesis_impact,
                                                move_pct, market_move_pct, alert_id))


@mcp.tool()
def get_research(symbol: str = "", limit: int = 10) -> dict:
    """Investigaciones guardadas (opcional: por simbolo)."""
    return _run(lambda c: {"research": copilot.get_research(c, symbol or None, limit)})


# ───────────── Aprendizaje (Coach) ─────────────
@mcp.tool()
def create_review(position_id: int, followed_plan: bool, went_well: str, went_wrong: str,
                  premortem_check: str = "", emotion_note: str = "") -> dict:
    """Post-mortem de una posicion CERRADA."""
    return _run(lambda c: copilot.create_review(c, position_id, followed_plan, went_well, went_wrong,
                                                premortem_check, emotion_note))


@mcp.tool()
def add_lesson(text: str, tags: list[str] | None = None, symbol: str = "", review_id: int | None = None) -> dict:
    """Guarda una leccion que los agentes leeran antes de proponer o revisar."""
    return _run(lambda c: copilot.add_lesson(c, text, tags, symbol or None, review_id))


@mcp.tool()
def get_lessons(symbol: str = "", limit: int = 10) -> dict:
    """Lecciones activas (generales y, si se indica, de un simbolo)."""
    return _run(lambda c: {"lessons": copilot.get_lessons(c, symbol or None, limit)})


@mcp.tool()
def get_stats() -> dict:
    """Acierto, P&L, puntaje de disciplina, resultados por emocion y cartera sombra."""
    return _run(copilot.stats)


# ───────────── Gobernanza ─────────────
@mcp.tool()
def get_constitution() -> dict:
    """Reglas vigentes (constitucion.yaml). Los agentes no pueden modificarlas."""
    return _run(lambda c: gov.load())


@mcp.tool()
def risk_status() -> dict:
    """Modo (papel/real), kill switch, mercado abierto, ordenes y P&L del dia, integridad del diario."""
    return _run(copilot.governance_status)


if __name__ == "__main__":
    mcp.run()
