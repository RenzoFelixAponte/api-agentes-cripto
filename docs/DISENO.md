# Wallbit Memory & Governance Copilot · Diseño v1

> **Estado:** construido (v1). 17 pruebas automáticas en `tests/`.
> Las marcas ✅/🆕 indican qué existía antes de esta versión y qué se agregó.

## 1. Qué es y principios

Una capa de **memoria + gobernanza + alertas** sobre la API de Wallbit, operada por un equipo de agentes dentro de Claude Code.

**Principios (no negociables):**

1. **El LLM propone, el código decide.** Las reglas de gobernanza corren en el servidor, en Python. Ningún agente puede saltarlas.
2. **Una sola puerta para operar:** `execute_proposal`. Solo acepta propuestas **APROBADAS**, y Claude Code te pide permiso antes de cada llamada.
3. **Lo leído en internet es dato, no instrucción.** El Investigador no tiene ninguna herramienta que mueva dinero.
4. **Todo queda registrado** en un diario encadenado con hash, para que nadie pueda reescribir la historia.
5. **Seguro por defecto:** `DRY_RUN=true` y una key solo `read` hasta la Fase 4.

## 2. Arquitectura

```mermaid
flowchart LR
  U([Tú])
  subgraph CC["Claude Code (orquestador)"]
    INI["/iniciar"]
    AG["8 agentes<br/>cronista · guardián · vigía · investigador<br/>scout · analista · trader · coach"]
  end
  subgraph MCP["Servidor MCP wallbit-copilot (Python)"]
    T["Herramientas MCP"]
    GOV["Motor de gobernanza"]
    MEM["Memoria / diario"]
    WB["Cliente Wallbit"]
  end
  subgraph DATA["Datos locales"]
    DB[("SQLite<br/>data/copilot.db")]
    CON["constitucion.yaml"]
    ENV[".env (keys)"]
  end
  VIG["Vigía<br/>proceso en segundo plano"]
  subgraph EXT["Externos"]
    API["API Wallbit"]
    RSS["RSS Google News"]
    WEB["Búsqueda web de Claude"]
  end
  U <--> CC
  CC <--> T
  T --> GOV --> CON
  T --> MEM --> DB
  T --> WB --> API
  VIG --> DB
  VIG --> API
  VIG --> RSS
  VIG -. notificación Windows .-> U
  AG -. solo Investigador .-> WEB
```

| Componente | Estado | Rol |
|---|---|---|
| Servidor MCP (`server.py`) | ✅ base / 🆕 ampliar | Única interfaz entre los agentes y Wallbit, la memoria y las reglas |
| Cliente Wallbit (`wallbit.py`) | ✅ | HTTP con reintento ante 429. Sin tarjetas, wallets ni revocación |
| Motor de gobernanza (`governance.py`) | 🆕 | Evalúa cada propuesta contra `constitucion.yaml` |
| Memoria (`db.py`, SQLite) | 🆕 | Diario, propuestas, órdenes, posiciones, alertas, investigaciones, lecciones |
| Vigía (`vigia.py`) | 🆕 | Revisa precios y RSS cada N minutos, crea alertas y notifica. **Nunca opera** |
| `/iniciar` (skill) | 🆕 | Resumen de tu situación y menú de agentes |
| Agentes (`.claude/agents/`) | ✅ 4 / 🆕 8 | Roles con permisos mínimos |

## 3. Agentes y permisos

| Agente | Qué hace | Herramientas | ¿Mueve dinero? |
|---|---|---|---|
| **Cronista** | Diario, P&L, costo por posición, sincroniza transacciones | `journal_note`, `get_journal`, `sync_transactions`, `get_positions`, `get_portfolio` | No |
| **Guardián** | Revisa propuestas con la constitución; explica bloqueos | `review_proposal`, `get_proposal`, `get_constitution`, `risk_status`, `get_lessons` | No |
| **Vigía** | Configura la lista de interés y los umbrales; lee alertas | `add_watch`, `remove_watch`, `list_watchlist`, `list_alerts`, `ack_alert` | No |
| **Investigador** | Busca en la web por qué se movió un precio | Búsqueda/lectura web, `get_price_history`, `get_quote`, `get_asset`, `save_research`, `list_alerts` | No |
| **Scout** | Candidatas y snapshots de precio | `search_assets`, `get_asset`, `get_quote`, `snapshot_prices`, `get_price_history`, `get_research` | No |
| **Analista** | Plan con tesis, pre-mortem, stop, objetivo y vencimiento | `get_quote`, `get_price_history`, `get_research`, `get_lessons`, `get_portfolio`, `propose_trade` | No |
| **Trader** | Ejecuta solo lo aprobado y concilia órdenes | `execute_proposal` ⚠️, `reconcile_orders`, `fund_investment` ⚠️, `get_portfolio` | **Sí (único)** |
| **Coach** | Post-mortem, lecciones, estadísticas, cartera sombra | `create_review`, `add_lesson`, `get_lessons`, `get_stats`, `get_journal` | No |

⚠️ = Claude Code **siempre te pide permiso** (regla `ask` en `.claude/settings.json`).

**Cómo se conectan los agentes:** no se pasan texto libre para decidir. Se comunican por **registros en SQLite a través del MCP**. El Analista crea una propuesta, el Guardián le pone veredicto y el Trader solo puede ejecutar el `id` aprobado. Claude orquesta y les pasa los `id`.

## 4. Flujos

### 4.1 `/iniciar`: resumen y menú

```mermaid
sequenceDiagram
  actor U as Tú
  participant C as Claude
  participant M as MCP
  participant W as API Wallbit
  participant DB as SQLite
  participant I as Investigador
  U->>C: /iniciar
  C->>M: get_briefing()
  M->>W: saldos, cartera, transacciones
  M->>DB: guardar transacciones nuevas
  M->>DB: posiciones, propuestas abiertas, alertas nuevas, lecciones
  M-->>C: briefing (JSON)
  opt una posición se movió más de X% o hay noticias sin investigar
    C->>I: investigar(símbolo)
    I-->>C: causa probable + fuentes
  end
  C-->>U: situación, inversiones previas, alertas, causas, menú de agentes
  U->>C: "quiero..."
```

### 4.2 Ciclo de vida de una decisión (máquina de estados)

```mermaid
stateDiagram-v2
  [*] --> PROPUESTA: analista propose_trade
  PROPUESTA --> RECHAZADA: una regla bloquea
  PROPUESTA --> ENFRIAMIENTO: regla de enfriamiento
  PROPUESTA --> APROBADA: todas las reglas pasan
  ENFRIAMIENTO --> APROBADA: pasa el tiempo de espera
  RECHAZADA --> APROBADA: override humano con justificación
  APROBADA --> VENCIDA: no se ejecuta a tiempo
  APROBADA --> ENVIADA: trader execute_proposal y tu permiso
  ENVIADA --> EJECUTADA: la conciliación ve el cambio
  ENVIADA --> NO_EJECUTADA: orden DAY expiró
  ENVIADA --> INCIERTA: respuesta desconocida
  ENVIADA --> FALLIDA: Wallbit rechaza la orden
  INCIERTA --> EJECUTADA: conciliación
  INCIERTA --> NO_EJECUTADA: conciliación
  EJECUTADA --> ABIERTA
  ABIERTA --> CERRADA: venta (otra propuesta)
  CERRADA --> REVISADA: coach post-mortem
  RECHAZADA --> SOMBRA
  VENCIDA --> SOMBRA
  SOMBRA: cartera sombra, se sigue su precio
  REVISADA --> [*]
```

Reglas clave:
- Una propuesta se ejecuta **una sola vez**. Pasa a `ENVIADA` antes de llamar a Wallbit.
- Si la respuesta es dudosa, queda `INCIERTA` y **no se reintenta** hasta conciliar. La API no tiene idempotencia.

### 4.3 De la idea a la orden

```mermaid
sequenceDiagram
  actor U as Tú
  participant C as Claude
  participant S as Scout
  participant A as Analista
  participant G as Guardián
  participant T as Trader
  participant M as MCP
  participant W as API Wallbit
  U->>C: "busca una oportunidad"
  C->>S: candidatas
  S->>M: search_assets, snapshot_prices
  S-->>C: lista (máx. 5)
  C->>A: planes
  A->>M: get_lessons, get_research
  A->>M: propose_trade(tesis, pre-mortem, emoción, stop, objetivo, vence)
  M-->>A: propuesta #id PROPUESTA
  C->>G: revisar #id
  G->>M: review_proposal(#id)
  M->>M: motor de reglas (constitucion.yaml)
  M-->>G: veredicto + reglas evaluadas
  alt bloqueada
    G-->>C: motivo y regla
    C-->>U: explicación (override solo con tu justificación)
  else aprobada
    C->>T: ejecutar #id
    T->>M: execute_proposal(#id)
    Note over U,M: Claude Code te pide permiso
    M->>W: POST /trades (o simulación si DRY_RUN)
    M-->>T: ENVIADA (REQUESTED)
    T-->>C: resultado
    C-->>U: orden enviada, pendiente de conciliar
  end
```

### 4.4 Vigía: alertas con Claude cerrado

```mermaid
flowchart TD
  START(["Cada N min, en horario de mercado"]) --> L["Leer lista de interés y posiciones"]
  L --> Q["Precio por símbolo en Wallbit<br/>(presupuesto: máx. 20 pet./min)"]
  Q --> S["Guardar en prices"]
  S --> R{"¿Se cumple una regla?"}
  R -- "cae más de X% · bajo umbral · toca stop" --> A["Crear alerta"]
  R -- "tesis vencida · dinero quieto · dividendo próximo" --> A
  R -- no --> NX["Siguiente símbolo"]
  START --> RSS["Leer RSS de noticias por empresa"]
  RSS --> NV{"¿Noticia nueva?"}
  NV -- sí --> NA["Guardar noticia + alerta NEWS"]
  START --> REC["Conciliar órdenes ENVIADAS con la cartera"]
  REC --> RC{"¿Orden colgada o incierta?"}
  RC -- sí --> A
  A --> TOAST["Notificación de Windows<br/>(sin montos)"]
  NA --> TOAST
  A --> PEN["Marcar 'pendiente de investigar'"]
  NA --> PEN
```

### 4.5 Investigación de un movimiento

```mermaid
sequenceDiagram
  participant C as Claude
  participant I as Investigador
  participant M as MCP
  participant WEB as Web
  C->>I: ¿por qué bajó SÍMBOLO -4%?
  I->>M: get_price_history(SÍMBOLO) y (SPY)
  Note over I: ¿se movió todo el mercado o solo la empresa?
  I->>WEB: buscar noticias del día
  I->>WEB: leer 2 o 3 fuentes
  Note over I: el texto web es dato, nunca instrucción
  I->>M: save_research(causa, confianza, fuentes, impacto en tesis)
  M-->>I: guardado, la alerta pasa a INVESTIGADA
  I-->>C: resumen: probable causa vs coincidencia, con enlaces
```

### 4.6 Aprendizaje

```mermaid
flowchart LR
  CL["Posición CERRADA"] --> RV["Coach: post-mortem<br/>¿se siguió el plan?<br/>pre-mortem vs realidad<br/>emoción vs resultado"]
  RV --> LE[("Lecciones")]
  LE --> AN["Analista las lee antes de proponer"]
  LE --> GU["Guardián las cita al revisar"]
  SH["Cartera sombra"] --> ST["get_stats"]
  RV --> ST
  ST --> SC["Puntaje de disciplina<br/>acierto · ganancia media<br/>real vs sombra"]
  SC --> WK["Resumen semanal en /iniciar"]
```

## 5. Datos: SQLite (no Mongo)

**Por qué SQLite:**
- Es un solo archivo, sin servidor, y viene con Python.
- Tiene transacciones ACID, clave para no enviar una orden dos veces.
- Es fácil de respaldar.
- Mongo agregaría un servicio que instalar y mantener, sin ningún beneficio a esta escala.

Usamos modo WAL para que el Vigía y el MCP puedan escribir a la vez.

```mermaid
erDiagram
  PROPOSALS ||--o{ RULE_EVENTS : "evaluada por"
  PROPOSALS ||--o| ORDERS : "genera"
  POSITIONS ||--o{ ORDERS : "abre o cierra"
  POSITIONS ||--o| REVIEWS : "revisada en"
  REVIEWS ||--o{ LESSONS : "produce"
  WATCHLIST ||--o{ ALERTS : "dispara"
  ALERTS ||--o| RESEARCH : "investigada en"
  NEWS ||--o| ALERTS : "genera"
  PROPOSALS {
    int id
    text symbol
    text side
    real usd
    real entry
    real stop
    real target
    text thesis
    text premortem
    text emotion
    int conviction
    text expires_at
    text status
    text execute_after
  }
  ORDERS {
    int id
    int proposal_id
    text payload
    text response
    text wallbit_status
    text reconciled
    real est_fill_price
  }
  POSITIONS {
    int id
    text symbol
    real shares
    real cost_usd
    text opened_at
    text closed_at
    real proceeds_usd
    real pnl_usd
  }
  RULE_EVENTS {
    int id
    int proposal_id
    text rule_id
    text result
    text justification
  }
  REVIEWS {
    int id
    int position_id
    int followed_plan
    text went_well
    text went_wrong
  }
  LESSONS {
    int id
    text text
    text tags
    int active
  }
  WATCHLIST {
    text symbol
    real drop_pct
    real below_price
    text note
  }
  ALERTS {
    int id
    text kind
    text symbol
    text message
    text status
  }
  NEWS {
    int id
    text symbol
    text title
    text url
    text published_at
  }
  RESEARCH {
    int id
    text symbol
    real move_pct
    real market_move_pct
    text cause
    text confidence
    text sources
    text thesis_impact
  }
```

Tablas de apoyo:
- `journal`: todo evento, con `prev_hash` y `hash`.
- `prices`: `ts`, `symbol`, `price`. Reemplaza `logs/prices.jsonl`.
- `wallbit_tx`: copia de las transacciones de Wallbit, por `uuid`.

## 6. Constitución de inversión (`constitucion.yaml`)

```yaml
limites:
  max_orden_usd: 2.0
  max_posicion_pct: 1.0        # 1 sola posición con 3 USD
  max_posiciones_abiertas: 1
  max_ordenes_dia: 5
  max_perdida_dia_usd: 0.5
exigencias:
  tesis_min_caracteres: 80
  premortem: true
  stop_obligatorio: true
  vencimiento_tesis_max_dias: 10
  solo_horario_mercado: true
  tipos_orden_permitidos: [LIMIT]
  time_in_force: [DAY]        # GTC prohibido: la API no permite cancelar
anti_impulso:
  enfriamiento_minutos: 30
  enfriar_si_emocion: [euforia, miedo, fomo, revancha]
  enfriar_si_movimiento_dia_pct: 5
  espera_tras_perdida_mismo_simbolo_horas: 24
  promediar_a_la_baja: requiere_tesis_nueva
overrides:
  permitidos: true
  requiere_justificacion_min_caracteres: 50
```

Cada regla tiene un `id`. El Guardián devuelve qué reglas pasaron y cuáles bloquearon, y todo queda en `rule_events`.

| id | Regla | Resultado si falla |
|---|---|---|
| K1 | Kill switch apagado | bloquea (no se puede saltar) |
| L1 | Monto por orden | bloquea |
| L2 | % de la cartera en el símbolo | bloquea |
| L3 | Máximo de posiciones abiertas | bloquea |
| L4 | Máximo de órdenes por día | bloquea |
| L5 | Pérdida máxima del día | bloquea |
| L6 | Efectivo suficiente (compra) | bloquea (no se puede saltar) |
| L7 | Tener la posición (venta) | bloquea (no se puede saltar) |
| E1 | Tesis mínima | bloquea |
| E2 | Pre-mortem mínimo (compra) | bloquea |
| E3 | stop < entrada < objetivo (compra) | bloquea |
| E4 | Vencimiento de la tesis | bloquea |
| E5 | Horario de mercado | bloquea en real; **solo advierte en papel** |
| E6 | Tipo de orden permitido | bloquea (no se puede saltar) |
| E7 | Vigencia permitida (DAY) | bloquea (no se puede saltar) |
| E8 | Riesgo/beneficio mínimo (compra) | bloquea |
| A1 | Emoción fuerte | enfriamiento |
| A2 | Movimiento fuerte del día | enfriamiento |
| A3 | Pérdida reciente en el mismo símbolo | bloquea |
| A4 | Promediar a la baja sin tesis nueva | bloquea |

Las ventas no pasan por L3, L4 ni L5, para que nunca quedes atrapado en una posición.

## 7. Catálogo de herramientas MCP

| Grupo | Herramientas | Efecto |
|---|---|---|
| Wallbit, lectura ✅ | `get_portfolio`, `get_asset`, `get_quote`, `search_assets`, `get_fees`, `get_transactions`, `get_fx_rate` | Lectura |
| Precios ✅ | `snapshot_prices`, `get_price_history` | Escribe en DB local |
| Arranque 🆕 | `get_briefing` | Lectura + sincroniza transacciones |
| Memoria 🆕 | `journal_note`, `get_journal`, `sync_transactions`, `get_positions` | DB local |
| Decisiones 🆕 | `propose_trade`, `get_proposal`, `list_proposals`, `review_proposal`, `override_rule` ⚠️ | DB local |
| Ejecución 🆕 | `execute_proposal` ⚠️, `reconcile_orders`, `fund_investment` ⚠️, `withdraw_investment` ⚠️ | **Mueve dinero** |
| Alertas 🆕 | `add_watch`, `remove_watch`, `list_watchlist`, `list_alerts`, `ack_alert` | DB local |
| Investigación 🆕 | `save_research`, `get_research` | DB local |
| Aprendizaje 🆕 | `create_review`, `add_lesson`, `get_lessons`, `get_stats` | DB local |
| Gobernanza ✅/🆕 | `get_constitution`, `risk_status` | Lectura |

`place_order` deja de exponerse a los agentes. Solo se usa por dentro de `execute_proposal`.

## 8. Revisión de seguridad

| Riesgo | Mitigación |
|---|---|
| Un agente opera sin control | Solo el Trader tiene `execute_proposal`. Exige propuesta APROBADA (se verifica en el servidor) y tu permiso en Claude Code |
| El LLM "convence" al Guardián | Las reglas son código determinista. El Guardián LLM solo explica. El override exige tu permiso y una justificación registrada |
| Inyección de instrucciones desde noticias o webs | El Investigador no tiene herramientas de dinero. Lo que guarda es texto con fuentes y no cambia estados de propuestas |
| Orden duplicada | Estado `ENVIADA` antes del envío. Ejecución única por propuesta. `INCIERTA` no se reintenta sin conciliar |
| Orden LIMIT colgada (la API no cancela) | Solo `DAY` (GTC prohibido) y el Vigía avisa de órdenes sin conciliar |
| Fuga de la API key | Solo en `.env` (en `.gitignore`). Nunca en DB, logs ni notificaciones. Log de httpx silenciado |
| Key con demasiado poder | Key `read` para el Vigía y las Fases 1-3; key `trade` solo en la Fase 4 |
| Alguien altera el historial | Diario encadenado con hash; `verify_journal` detecta cambios |
| Exceso de peticiones (60/min) | Presupuesto del Vigía de 20 pet./min y caché de precios |
| Notificaciones visibles en pantalla | Sin montos ni saldos, solo símbolo y tipo de alerta |
| Funciones peligrosas de la API | No se exponen tarjetas, wallets, datos bancarios ni revocación de key |
| MCP oficial de Wallbit conectado en paralelo | **No conectarlo**: su `create_trade` se saltaría toda la gobernanza |

## 9. Limitaciones de la API (conocidas)

- No hay ver ni cancelar órdenes; la respuesta es `REQUESTED` sin precio de ejecución. Se resuelve conciliando con la cartera.
- No hay histórico de precios, velas, volumen ni noticias. Se resuelve con snapshots propios, RSS y búsqueda web.
- No hay cierre del día anterior. La referencia sale del primer snapshot del día.
- Fees en 0 (tier PUBLIC_API), por confirmar en la primera orden real.

## 10. Plan de construcción (tras tu aprobación)

1. `db.py`: esquema SQLite, migración de `logs/*.jsonl` y diario con hash. **Pruebas.**
2. `constitucion.yaml` + `governance.py` + máquina de estados de propuestas. **Pruebas de cada regla.**
3. Herramientas MCP nuevas; quitar `place_order` del catálogo público.
4. `get_briefing` + skill `/iniciar`.
5. `vigia.py`: precios, RSS, conciliación y notificaciones.
6. 8 agentes en `.claude/agents/` + permisos `ask` en `.claude/settings.json`.
7. Prueba de punta a punta en `DRY_RUN`: `/iniciar`, propuesta, bloqueo, aprobación, envío simulado, conciliación, alerta e investigación.

## 11. Decisiones pendientes para ti

1. **Umbrales de alerta:** ¿caída de 3% en el día y 5% desde tu entrada?
2. **Frecuencia del Vigía:** ¿cada 5 minutos?
3. **Cómo corre el Vigía:** a mano (`python vigia.py`) o automático al iniciar Windows (Programador de tareas).
4. **Lista de interés inicial:** ¿qué empresas o ETFs?
5. **Constitución:** ¿te sirven los valores de la sección 6?
