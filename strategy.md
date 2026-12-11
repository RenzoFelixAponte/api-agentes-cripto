# Estrategia v1 (editable)

Capital: ~3 USD en checking (verificado). Se compra por monto en USD (fracciones).
Fees verificados por API: 0% y 0 USD fijos (tier PUBLIC_API). Hay que reconfirmarlo en la primera orden real.

## Filosofia
- Sin fees, operar seguido no cuesta comision, pero SI hay riesgo de mercado y diferencia compra/venta.
- Con 3 USD, una ganancia relevante exige concentracion; una perdida del 15% son solo ~0.45 USD.
- No operar es una decision valida cuando no hay ventaja clara.

## Datos disponibles
Solo precio actual, sector, dividendos (Wallbit). El historial se construye con `snapshot_prices` en cada ciclo; hasta tener varios dias de puntos, la conviccion es baja.

## Entrada (todas)
- Mercado de EE.UU. abierto (lun-vie 9:30-16:00 Nueva York).
- Simbolo listado en Wallbit (`search_assets`).
- Tesis concreta (tendencia propia medida con snapshots, dividendo proximo, sector fuerte) y rr >= 2.
- Orden LIMIT cerca del precio actual (STOP/STOP_LIMIT para proteger, si el servidor las habilita).

## Salida
- Stop: perdida maxima 15% del monto; objetivo del plan; cerrar si la tesis ya no vale.

## Tamano
- 1 posicion principal (MAX_POSITION_PCT sube a 1.0 si es una sola); MAX_ORDER_USD=2 en pruebas.

## Fases
1. **Paper** (`DRY_RUN=true`): correr ciclos y acumular snapshots varios dias.
2. **Real minimo**: key con `trade`, `DRY_RUN=false`, ordenes de 1 USD; confirmar fee 0 y estado de la orden (REQUESTED no es "ejecutada").
3. **Escalar** solo si `logs/audit.jsonl` y `logs/prices.jsonl` muestran ventaja medible.

## Por afinar
- Universo (ETFs vs acciones volatiles) y horizonte (intradia vs dias).
- Aun no se calcula P&L realizado (pendiente en `risk.py`).
