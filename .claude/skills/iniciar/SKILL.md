---
name: iniciar
description: Arranque del Wallbit Copilot. Muestra la situacion del usuario (saldo, inversiones anteriores, posiciones con su tesis, alertas, causas de movimientos), el estado de gobernanza y el menu de agentes. Usar cuando el usuario escribe /iniciar, "inicializa los agentes", "como estoy" o empieza una sesion de inversion.
---
# /iniciar

1. Llama `mcp__wallbit-copilot__get_briefing`. Si devuelve `errores`, mencionalos en una linea y sigue con lo que haya.
2. Si `por_investigar` no esta vacio, lanza el agente **investigador** para cada simbolo (maximo 3, en paralelo) y espera sus resumenes.
3. Responde en espanol, breve y con numeros reales del briefing (no inventes nada), en este orden:

**Modo:** papel (DRY_RUN) o REAL. Si es papel, aclara que las operaciones son simuladas.

**Tu situacion:** efectivo (`cartera.cash_usd`; en real, checking e inversion por separado) y valor de las posiciones.

**Lo que hiciste antes:** a partir de `historial_wallbit`, `posiciones_cerradas_recientes` y las posiciones abiertas, en frases como:
"Compraste 1.50 USD de SPY el 12-dic a 702.10 porque <tesis>. Hoy vale 1.58 (+5.3%). La tesis vence el 19-dic."
Si no hay operaciones, dilo y menciona los ingresos (por ejemplo, el premio de Wallbit).

**Alertas y movimientos:** `alertas_nuevas` agrupadas, y para cada simbolo investigado: causa probable, confianza y si afecta la tesis.

**Pendientes:** `propuestas_activas`, `tesis_vencidas`, `revisiones_pendientes`.

**Disciplina:** `estadisticas.puntaje_disciplina`, acierto y P&L si hay cierres; `gobernanza` (kill switch, ordenes hoy, mercado abierto, diario integro). Si hay `lecciones`, recuerda las 2 mas relevantes.

4. Termina preguntando "¿En que te ayudo?" y muestra el menu:

| Agente | Que puede hacer por ti |
|---|---|
| cronista | Tu historial, P&L y anotar por que decides algo |
| vigia | Avisarte si un precio baja de X o cae Y%, revisar alertas |
| investigador | Explicar por que subio o bajo una accion, con fuentes |
| scout | Buscar candidatas y construir historial de precios |
| analista | Armar una propuesta con tesis, pre-mortem, stop y objetivo |
| guardian | Revisar la propuesta contra tu constitucion |
| trader | Ejecutar lo aprobado (te pide permiso) y confirmar la orden |
| coach | Post-mortem, lecciones y tu puntaje de disciplina |

No ejecutes ninguna operacion durante /iniciar.
