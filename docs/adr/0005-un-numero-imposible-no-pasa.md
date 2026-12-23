# ADR 0005 · Un número imposible no pasa: ni como orden ni como permiso

- Estado: aceptada (2026-12-23) · Código: `as_amount`, `unmeasured` e `Intent.size` en `treasuryforge/types.py`;
  `policy.py`, `wallet.py`, `runner.py` y las guardas de capital y de riesgo

## Contexto
La política no confía en el agente (ADR 0002), pero sí confiaba en sus números. `NaN` nunca es mayor que un tope, así que
pasa; una cantidad negativa tampoco lo es y, al ejecutarse, mueve el dinero al revés. No hace falta mala fe:
`json.loads` acepta `NaN`, `Infinity` y `1e999` sin avisar, y un feed con un hueco entrega `NaN`.

Medido en la 0.1.0, con $1,000 en cartera y un tope de $100 por orden y de $300 por ventana:

| Lo que llega | Lo que hizo la 0.1.0 | La 0.2.0 |
|---|---|---|
| Vender −5 unidades de $10 | Compró 5, y el presupuesto creció $50 | `DENY:invalid_amount` |
| Comprar `NaN` | Aprobó esa y las 40 que siguieron | `DENY:invalid_amount`; después pasan 3 de 40 |
| 95 unidades de $10 «por $1» | La juzgó como de $1 y salieron $950.48 | `DENY:invalid_amount` |
| 1 BTC con el precio de DOGE a la mano | Compró 1 BTC por $0.10 | `DENY:no_price` |
| Un feed que empieza con `NaN` | El piso del freno quedó en `NaN`: ya no se dispara | `DENY:invalid_price`; el piso se fija con el primer precio bueno |
| «Compra exactamente $50», en el simulador | La aprobó y compró 0 unidades | Compra $50 |

Las seis compuertas que deciden si una estrategia recibe dinero (despliegue, promoción, escalera, brecha, económica y
frenos por pérdida) tenían el mismo hueco. Con `NaN`, +∞ y −∞ en cada cifra medida, 45 de 104 combinaciones daban permiso;
ahora, ninguna. Tres ejemplos, cada uno con **un solo** `NaN` en el historial:

| Guarda | Lo que hizo la 0.1.0 | La 0.2.0 |
|---|---|---|
| Brecha entre simulación y vivo, con una estrategia que pierde en vivo | `APPROVE_STAGE_1: MICRO_CAPITAL` | `REJECT: NOT_A_NUMBER (live)` |
| Reporte de riesgo, con una que pierde 1.5 % por operación y el DSR medido aparte | `ACCEPT: DEPLOY_SMALL` | `REJECT: NO_EDGE` |
| Detector de deriva | No volvió a disparar en 1,000 pérdidas seguidas | `KILL: NOT_A_NUMBER (ret)` |

## Decisión
- **Un monto o un precio es un número finito mayor que cero.** Lo decide `as_amount` y nadie más. `Intent.size(precio)` da
  las unidades y el dinero de una misma operación, y de ahí leen la política, el simulador y Hyperliquid: lo que se aprueba
  es lo que se ejecuta. Bitso recibe el monto como se pidió, en unidades o en dinero, y aplica la misma regla antes de
  firmar. Un `Intent` con dos montos no tiene tamaño.
- **La política contesta siempre.** Escriba lo que escriba el agente, `evaluate` devuelve un veredicto y no una excepción.
  `invalid_price` va dentro de la regla 3; `no_price` e `invalid_amount`, dentro de la 5. Siguen siendo ocho reglas.
- **Una guarda dice qué debe cumplirse para dar permiso** (`not caída <= límite`, en vez de `caída > límite`), y la que
  recibe cifras medidas pregunta antes cuáles no son números (`unmeasured`). No saber no prueba que una estrategia sea
  peligrosa, pero tampoco le gana más capital.
- **Un precio malo no dispara el freno ni fija su piso**; unas cuentas que no dan un número sí lo disparan.
- **Lo que ya se ejecutó no se rechaza.** Si nadie sabe de cuánto fue, ocupa toda la ventana de gasto. Igual al restaurar: un
  estado que la 0.1.0 dejó dañado vuelve cerrado.
- **Un límite que no limita no se acepta**: `NaN`, un negativo, una ventana de cero pasos, una caída de 15 en vez de 0.15 o
  una lista de símbolos escrita como texto. Para decir «sin límite» a propósito está `math.inf`, y el arranque en vivo no
  lo cuenta como tope cargado.
- **La cartera lo revisa otra vez**, por si alguien la usa sin pasar por la política.

## Alternativas
- Lanzar una excepción al construir el `Intent`: una propuesta mal hecha tiraría el ciclo y no quedaría en la bitácora.
- Corregir el signo con `abs()`: adivina qué quiso decir quien no se dio a entender.
- Preguntar sólo por `NaN`: fue el primer intento. +∞ seguía promoviendo estrategias y cegando al detector de deriva.
- Que el Monte Carlo castigue sólo los caminos que tocan el `NaN`: si es la última operación, nueve de cada diez no
  la tocan. Un historial con uno se da por perdido completo.

## Consecuencias
- Cambia lo que se aprueba, y por eso sube la versión a 0.2.0. Quien mandaba una cantidad negativa, dos montos a la vez o un
  activo distinto al del tick ahora recibe una negación.
- La política valúa la cartera sólo con el activo del tick. Para llevar varias posiciones a la vez hace falta un
  precio por activo; mientras tanto, niega lo que no puede valuar.
- `evaluate` no aparta el dinero que aprueba: si se evalúan varias propuestas antes de registrar sus llenados, juntas
  pueden rebasar un límite. El `Runner` y el supervisor en vivo las llevan de una en una.
- Pruebas: sección 16 de [`reglas.md`](../reglas.md). Cuatro componentes más entran a la puerta de mutación: `types`,
  `wallet`, `simulator` y `deployment_gate`.
