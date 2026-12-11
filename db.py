"""Memoria del Copilot: SQLite (modo WAL) + diario encadenado con hash."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS journal(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, event TEXT NOT NULL,
  actor TEXT NOT NULL, ref TEXT, payload TEXT NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS proposals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  symbol TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('BUY','SELL')), usd REAL NOT NULL,
  order_type TEXT NOT NULL, limit_price REAL, time_in_force TEXT,
  entry REAL, stop REAL, target REAL, thesis TEXT NOT NULL, premortem TEXT,
  emotion TEXT, conviction INTEGER, expires_at TEXT, averaging_thesis TEXT,
  source_agent TEXT, simulated INTEGER NOT NULL,
  status TEXT NOT NULL, status_reason TEXT, execute_after TEXT, approved_at TEXT,
  overridden_rules TEXT NOT NULL DEFAULT '[]', position_id INTEGER);

CREATE TABLE IF NOT EXISTS rule_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, proposal_id INTEGER NOT NULL,
  phase TEXT NOT NULL, rule_id TEXT NOT NULL, result TEXT NOT NULL, detail TEXT,
  justification TEXT, FOREIGN KEY(proposal_id) REFERENCES proposals(id));

CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id INTEGER NOT NULL UNIQUE,
  sent_at TEXT NOT NULL, simulated INTEGER NOT NULL, payload TEXT NOT NULL, response TEXT,
  wallbit_status TEXT, shares_before REAL NOT NULL DEFAULT 0, reconciled TEXT,
  reconciled_at TEXT, shares_delta REAL, est_fill_price REAL, realized_pnl REAL,
  FOREIGN KEY(proposal_id) REFERENCES proposals(id));

CREATE TABLE IF NOT EXISTS positions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, simulated INTEGER NOT NULL,
  proposal_id INTEGER, opened_at TEXT NOT NULL, shares REAL NOT NULL, cost_usd REAL NOT NULL,
  proceeds_usd REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
  closed_at TEXT, status TEXT NOT NULL DEFAULT 'ABIERTA');

CREATE TABLE IF NOT EXISTS reviews(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, position_id INTEGER NOT NULL UNIQUE,
  followed_plan INTEGER NOT NULL, went_well TEXT, went_wrong TEXT,
  premortem_check TEXT, emotion_note TEXT, FOREIGN KEY(position_id) REFERENCES positions(id));

CREATE TABLE IF NOT EXISTS lessons(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, text TEXT NOT NULL,
  tags TEXT, symbol TEXT, review_id INTEGER, active INTEGER NOT NULL DEFAULT 1);

CREATE TABLE IF NOT EXISTS watchlist(
  symbol TEXT PRIMARY KEY, added_at TEXT NOT NULL, drop_pct REAL, below_price REAL, note TEXT);

CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL, symbol TEXT,
  message TEXT NOT NULL, data TEXT, status TEXT NOT NULL DEFAULT 'NUEVA',
  notified INTEGER NOT NULL DEFAULT 0, dedupe TEXT UNIQUE);

CREATE TABLE IF NOT EXISTS news(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, symbol TEXT NOT NULL,
  title TEXT NOT NULL, url TEXT NOT NULL UNIQUE, source TEXT, published_at TEXT);

CREATE TABLE IF NOT EXISTS research(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, symbol TEXT NOT NULL,
  alert_id INTEGER, move_pct REAL, market_move_pct REAL, cause TEXT NOT NULL,
  confidence TEXT, sources TEXT, thesis_impact TEXT);

CREATE TABLE IF NOT EXISTS prices(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, symbol TEXT NOT NULL, price REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_prices ON prices(symbol, ts);

CREATE TABLE IF NOT EXISTS wallbit_tx(
  uuid TEXT PRIMARY KEY, created_at TEXT, type TEXT, status TEXT,
  source_currency TEXT, dest_currency TEXT, source_amount REAL, dest_amount REAL,
  counterparty TEXT);
"""

_initialized: set[str] = set()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).astimezone(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    path = config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15, isolation_level=None)  # transacciones explicitas
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    if str(path) not in _initialized:
        conn.executescript(SCHEMA)
        _migrate_legacy(conn)
        _initialized.add(str(path))
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    """Transaccion con bloqueo de escritura inmediato (evita carreras MCP <-> Vigia)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _hash(prev: str, ts: str, event: str, actor: str, ref: str, payload: str) -> str:
    body = "\x1f".join([prev, ts, event, actor, ref, payload])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def journal(conn: sqlite3.Connection, event: str, actor: str, payload: dict | None = None,
            ref: str | None = None) -> int:
    """Agrega un evento al diario. Llamar DENTRO de tx(conn)."""
    row = conn.execute("SELECT hash FROM journal ORDER BY id DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else "GENESIS"
    ts = iso()
    p = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True, default=str)
    h = _hash(prev, ts, event, actor, ref or "", p)
    cur = conn.execute(
        "INSERT INTO journal(ts,event,actor,ref,payload,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
        (ts, event, actor, ref, p, prev, h))
    return cur.lastrowid


def verify_journal(conn: sqlite3.Connection) -> dict:
    prev = "GENESIS"
    n = 0
    for r in conn.execute("SELECT * FROM journal ORDER BY id"):
        n += 1
        if r["prev_hash"] != prev or r["hash"] != _hash(
                prev, r["ts"], r["event"], r["actor"], r["ref"] or "", r["payload"]):
            return {"ok": False, "entries": n, "first_bad_id": r["id"]}
        prev = r["hash"]
    return {"ok": True, "entries": n}


def meta_get(conn, key: str) -> str | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r else None


def meta_set(conn, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))


def _migrate_legacy(conn: sqlite3.Connection) -> None:
    """Importa logs/prices.jsonl y logs/audit.jsonl una sola vez."""
    if meta_get(conn, "legacy_migrated"):
        return
    with tx(conn):
        pf = config.LOG_DIR / "prices.jsonl"
        if pf.exists():
            for line in pf.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                    conn.execute("INSERT INTO prices(ts,symbol,price) VALUES(?,?,?)",
                                 (float(r["ts"]), r["symbol"], float(r["price"])))
                except (ValueError, KeyError):
                    continue
        af = config.LOG_DIR / "audit.jsonl"
        if af.exists():
            for line in af.read_text(encoding="utf-8").splitlines():
                try:
                    journal(conn, "legacy_audit", "legacy", json.loads(line))
                except ValueError:
                    continue
        meta_set(conn, "legacy_migrated", iso())
