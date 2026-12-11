# Wallbit Memory & Governance Copilot

Memoria financiera + gobernanza contra operaciones impulsivas + alertas, sobre la API de Wallbit,
operada por 8 agentes en Claude Code. Diseño: [docs/DISENO.md](docs/DISENO.md) · visual: `docs/diseno.html`.

## Puesta en marcha
```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r requirements-dev.txt
copy .env.example .env      # pega tu WALLBIT_API_KEY (empieza con permiso read)
.venv\Scripts\python -m pytest -q tests
```
Abre Claude Code en esta carpeta, aprueba el servidor MCP `wallbit-copilot` y escribe `/iniciar`.

Alertas con Claude cerrado:
```powershell
.venv\Scripts\python vigia.py
```

## Piezas
| Archivo | Rol |
|---|---|
| `server.py` | Servidor MCP (37 herramientas). Única puerta para operar: `execute_proposal` |
| `copilot.py` | Lógica: propuestas, ejecución única, conciliación, posiciones, memoria, alertas, estadísticas |
| `governance.py` + `constitucion.yaml` | Reglas deterministas (K/L/E/A) aplicadas a cada propuesta |
| `db.py` | SQLite en `data/copilot.db` (WAL) y diario encadenado con hash |
| `vigia.py`, `news.py`, `notify.py` | Vigilante en segundo plano: precios, RSS, conciliación, toasts de Windows |
| `.claude/agents/` | cronista, guardian, vigia, investigador, scout, analista, trader, coach |
| `.claude/skills/iniciar` | Comando `/iniciar` |
| `.claude/settings.json` | Pide permiso para ejecutar/override/transferir; protege `.env` y la constitución |

## Seguridad
- `DRY_RUN=true` por defecto: cartera de papel sobre tu efectivo real; nada se envía a Wallbit.
- Kill switch: crea un archivo `KILL` en esta carpeta.
- Una propuesta se ejecuta una sola vez; si el resultado es incierto no se reintenta.
- Solo órdenes LIMIT DAY (la API no permite cancelar). Sin tarjetas, wallets ni revocación de key.

## Limitaciones conocidas
- La API no permite consultar ni cancelar órdenes: se concilia comparando con la cartera.
- Sin histórico de precios: se construye con snapshots propios. Sin cierre anterior: el "movimiento del día" se mide desde el primer snapshot del día.
- El horario de mercado no contempla feriados de EE. UU.
- En DRY_RUN, operar fuera de horario solo genera advertencia (para poder practicar).
