"""Cliente HTTP de la API publica de Wallbit (solo los endpoints que usa el agente).

Deliberadamente NO expone: bloqueo de tarjetas, wallets, datos bancarios ni
revocacion de la key.
"""
import json
import time
from collections import deque
from typing import Any

import httpx

import config

# Wallbit/Cloudflare bloquea ~1 hora si se pasan rafagas. Nos limitamos por debajo
# de las 60 pet./min oficiales y, ante un bloqueo largo, dejamos de llamar hasta que pase.
MAX_PER_MINUTE = 30
_window: deque = deque()


def _state_file():
    return config.DB_PATH.parent / "ratelimit.json"


def blocked_until() -> float:
    """Epoch hasta el que Wallbit nos bloqueo (compartido entre el MCP y el Vigia)."""
    try:
        return float(json.loads(_state_file().read_text(encoding="utf-8"))["blocked_until"])
    except (OSError, ValueError, KeyError):
        return 0.0


def _set_blocked(until: float) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"blocked_until": until}), encoding="utf-8")


class WallbitError(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(f"Wallbit HTTP {status}: {body}")
        self.status = status
        self.body = body


def _throttle() -> None:
    now = time.monotonic()
    while _window and now - _window[0] > 60:
        _window.popleft()
    if len(_window) >= MAX_PER_MINUTE:
        time.sleep(60 - (now - _window[0]) + 0.1)
    _window.append(time.monotonic())


class Wallbit:
    def __init__(self) -> None:
        if not config.WALLBIT_API_KEY:
            raise RuntimeError("Falta WALLBIT_API_KEY (ver .env.example)")
        self._c = httpx.Client(
            base_url=config.WALLBIT_BASE,
            headers={"X-API-Key": config.WALLBIT_API_KEY},
            timeout=15,
        )

    def _req(self, method: str, path: str, **kw) -> Any:
        # lecturas: hasta 1 reintento corto; escrituras: nunca se reintentan
        attempts = 2 if method == "GET" else 1
        for attempt in range(attempts):
            bu = blocked_until()
            if bu > time.time():
                raise WallbitError(429, {"message": "Wallbit limito las peticiones; no se llama hasta que pase",
                                         "retry_after_s": int(bu - time.time())})
            _throttle()
            r = self._c.request(method, path, **kw)
            if r.status_code == 429:
                try:
                    wait = int(r.headers.get("Retry-After", "5"))
                except ValueError:
                    wait = 5
                if wait <= 10 and attempt + 1 < attempts:
                    time.sleep(max(wait, 1))
                    continue
                _set_blocked(time.time() + max(wait, 5))
                raise WallbitError(429, {"message": "limite de peticiones de Wallbit", "retry_after_s": wait})
            try:
                body = r.json()
            except ValueError:
                body = r.text[:300]
            if r.status_code >= 400:
                raise WallbitError(r.status_code, body)
            return body
        raise WallbitError(429, {"message": "limite de peticiones de Wallbit"})

    # --- lectura ---
    def checking_balance(self):
        return self._req("GET", "/balance/checking")

    def stocks_balance(self):
        return self._req("GET", "/balance/stocks")

    def asset(self, symbol: str):
        return self._req("GET", f"/assets/{symbol.upper()}")

    def assets(self, category: str | None = None, search: str | None = None,
               page: int = 1, limit: int = 20):
        p = {"page": page, "limit": limit}
        if category:
            p["category"] = category
        if search:
            p["search"] = search
        return self._req("GET", "/assets", params=p)

    def fees(self):
        return self._req("POST", "/fees", json={"type": "TRADE"})

    def transactions(self, **filters):
        return self._req("GET", "/transactions",
                         params={k: v for k, v in filters.items() if v is not None})

    def rate(self, source: str, dest: str):
        return self._req("GET", "/rates",
                         params={"source_currency": source, "dest_currency": dest})

    # --- escritura ---
    def transfer(self, from_acct: str, to_acct: str, amount: float, currency: str = "USD"):
        return self._req("POST", "/operations/internal", json={
            "currency": currency, "from": from_acct, "to": to_acct, "amount": amount})

    def trade(self, payload: dict):
        return self._req("POST", "/trades", json=payload)
