"""Motor de gobernanza: evalua una propuesta contra constitucion.yaml.

Es codigo determinista: ningun agente puede convencerlo. Cada regla tiene un id
(K = kill, L = limites, E = exigencias, A = anti-impulso) y devuelve:
  pass  -> cumple
  warn  -> no bloquea, pero queda registrado
  cool  -> enfriamiento: se puede ejecutar recien despues de N minutos
  block -> bloquea
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import yaml

import config

NY = ZoneInfo("America/New_York")


def load() -> dict:
    with open(config.CONSTITUTION_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def market_open(now: datetime) -> bool:
    """Lun-vie 9:30-16:00 Nueva York. No contempla feriados (limitacion conocida)."""
    ny = now.astimezone(NY)
    if ny.weekday() >= 5:
        return False
    minutes = ny.hour * 60 + ny.minute
    return 9 * 60 + 30 <= minutes < 16 * 60


@dataclass
class Ctx:
    now: datetime
    dry_run: bool
    kill: bool
    cash_usd: float                 # efectivo disponible (checking + inversion, o el de papel)
    portfolio_value: float          # efectivo + valor de posiciones
    price: float | None             # precio actual del simbolo
    holding_shares: float = 0.0     # acciones del simbolo
    holding_cost: float = 0.0       # costo restante de la posicion del simbolo
    open_symbols: set = field(default_factory=set)
    orders_today: int = 0
    realized_pnl_today: float = 0.0
    last_loss_close: datetime | None = None
    day_move_pct: float | None = None


def _num(x) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def evaluate(p: dict, ctx: Ctx, c: dict, phase: str = "review", skip: set | None = None) -> list[dict]:
    """Devuelve la lista de reglas evaluadas. phase: review | execute."""
    skip = skip or set()
    lim, ex, ai = c["limites"], c["exigencias"], c["anti_impulso"]
    out: list[dict] = []
    side = p["side"]
    usd = float(p["usd"])
    sym = p["symbol"]

    def add(rule: str, ok: bool, detail: str, fail: str = "block"):
        if rule in skip:
            out.append({"rule": rule, "result": "override", "detail": detail})
        else:
            out.append({"rule": rule, "result": "pass" if ok else fail, "detail": detail})

    # K1 kill switch
    add("K1", not ctx.kill, "kill switch " + ("ACTIVO" if ctx.kill else "apagado"))

    # Limites
    add("L1", usd <= lim["max_orden_usd"], f"monto {usd:.2f} vs max {lim['max_orden_usd']}")
    if side == "BUY":
        pos_val = ctx.holding_shares * (ctx.price or 0)
        total = max(ctx.portfolio_value, 1e-9)
        pct = (pos_val + usd) / total
        add("L2", pct <= lim["max_posicion_pct"] + 1e-9,
            f"posicion quedaria en {pct:.0%} de la cartera (max {lim['max_posicion_pct']:.0%})")
        new_symbol = sym not in ctx.open_symbols
        n_after = len(ctx.open_symbols) + (1 if new_symbol else 0)
        add("L3", n_after <= lim["max_posiciones_abiertas"],
            f"posiciones abiertas quedarian en {n_after} (max {lim['max_posiciones_abiertas']})")
        add("L4", ctx.orders_today < lim["max_ordenes_dia"],
            f"ordenes hoy {ctx.orders_today} (max {lim['max_ordenes_dia']})")
        add("L5", ctx.realized_pnl_today > -lim["max_perdida_dia_usd"],
            f"P&L realizado hoy {ctx.realized_pnl_today:.2f} (limite -{lim['max_perdida_dia_usd']})")
        add("L6", usd <= ctx.cash_usd + 1e-9, f"efectivo disponible {ctx.cash_usd:.2f}")
    else:
        pos_val = ctx.holding_shares * (ctx.price or 0)
        add("L7", ctx.holding_shares > 0 and usd <= pos_val * 1.02 + 1e-9,
            f"posicion en {sym} vale ~{pos_val:.2f}")

    # Exigencias
    thesis = (p.get("thesis") or "").strip()
    add("E1", len(thesis) >= ex["tesis_min_caracteres"],
        f"tesis de {len(thesis)} caracteres (min {ex['tesis_min_caracteres']})")
    if side == "BUY":
        pm = (p.get("premortem") or "").strip()
        add("E2", len(pm) >= ex["premortem_min_caracteres"],
            f"pre-mortem de {len(pm)} caracteres (min {ex['premortem_min_caracteres']})")
        entry = _num(p.get("entry")) or _num(p.get("limit_price"))
        stop, target = _num(p.get("stop")), _num(p.get("target"))
        if ex["stop_obligatorio"]:
            add("E3", bool(entry and stop and stop < entry and target and target > entry),
                f"entrada {entry}, stop {stop}, objetivo {target} (stop < entrada < objetivo)")
        if entry and stop and target and entry > stop:
            rr = (target - entry) / (entry - stop)
            add("E8", rr >= ex["rr_minimo"], f"riesgo/beneficio {rr:.2f} (min {ex['rr_minimo']})")
        else:
            add("E8", False, "no se puede calcular riesgo/beneficio")
        exp = p.get("expires_at")
        ok_exp, det = False, "sin fecha de vencimiento de la tesis"
        if exp:
            try:
                e = datetime.fromisoformat(exp)
                if e.tzinfo is None:
                    e = e.replace(tzinfo=NY)
                days = (e - ctx.now).total_seconds() / 86400
                ok_exp = 0 < days <= ex["vencimiento_tesis_max_dias"]
                det = f"tesis vence en {days:.1f} dias (max {ex['vencimiento_tesis_max_dias']})"
            except ValueError:
                det = f"fecha invalida: {exp}"
        add("E4", ok_exp, det)

    if ex["solo_horario_mercado"]:
        is_open = market_open(ctx.now)
        add("E5", is_open, "mercado " + ("abierto" if is_open else "cerrado"),
            fail="warn" if ctx.dry_run else "block")

    ot = p.get("order_type")
    ok6 = ot in ex["tipos_orden_permitidos"] and (ot != "LIMIT" or (_num(p.get("limit_price")) or 0) > 0)
    add("E6", ok6, f"tipo {ot} (permitidos {ex['tipos_orden_permitidos']}; LIMIT exige limit_price)")
    if ot == "LIMIT":
        add("E7", p.get("time_in_force") in ex["time_in_force_permitidos"],
            f"vigencia {p.get('time_in_force')} (permitidas {ex['time_in_force_permitidos']})")

    # Anti-impulso (enfriamiento solo al revisar)
    if side == "BUY":
        if phase == "review":
            emo = (p.get("emotion") or "").strip().lower()
            add("A1", emo not in ai["enfriar_si_emocion"], f"emocion declarada: {emo or 'ninguna'}",
                fail="cool")
            mv = ctx.day_move_pct
            add("A2", mv is None or abs(mv) < ai["enfriar_si_movimiento_dia_pct"],
                f"movimiento del dia {('%.2f%%' % mv) if mv is not None else 'sin datos'}", fail="cool")
        if ctx.last_loss_close:
            hrs = (ctx.now - ctx.last_loss_close).total_seconds() / 3600
            add("A3", hrs >= ai["espera_tras_perdida_mismo_simbolo_horas"],
                f"cerraste {sym} con perdida hace {hrs:.1f} h")
        if ai["promediar_a_la_baja_requiere_tesis_nueva"] and ctx.holding_shares > 0 and ctx.price:
            avg = ctx.holding_cost / ctx.holding_shares if ctx.holding_shares else 0
            if ctx.price < avg:
                nt = (p.get("averaging_thesis") or "").strip()
                add("A4", len(nt) >= ex["tesis_min_caracteres"],
                    f"promedias a la baja ({ctx.price:.2f} < costo {avg:.2f}): requiere tesis nueva")
    return out


def decide(results: list[dict]) -> str:
    if any(r["result"] == "block" for r in results):
        return "RECHAZADA"
    if any(r["result"] == "cool" for r in results):
        return "ENFRIAMIENTO"
    return "APROBADA"


def cooling_until(now: datetime, c: dict) -> datetime:
    return now + timedelta(minutes=c["anti_impulso"]["enfriamiento_minutos"])
