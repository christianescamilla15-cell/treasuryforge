# Wax · `treasuryforge`

[![ci](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/ci.yml/badge.svg)](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/ci.yml)
[![seguridad](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/seguridad.yml/badge.svg)](https://github.com/christianescamilla15-cell/treasuryforge/actions/workflows/seguridad.yml)

[English](README.md) · **Español**

**La estrategia sólo propone. Ocho reglas deciden, y reiniciar el sistema no hace olvidar que el freno ya se disparó.**

Wax simula una tesorería en criptomonedas para contestar una pregunta: ¿qué pasa cuando quien decide se equivoca? La estrategia
nunca toca la cartera. Propone una orden, un motor aparte la aprueba o la niega con reglas fijas, y sólo se ejecuta lo aprobado.
Hoy la estrategia es un algoritmo común; un LLM iría en el mismo lugar, con los mismos límites.

**[Quítale el freno](https://ch-demo-treasuryforge.vercel.app/?lang=es)**: el mercado se desploma, dos copias del programa compran
en cada baja y su freno las detiene. Reinícialas y mira cuál vuelve a gastar.

<a href="https://ch-demo-treasuryforge.vercel.app/?lang=es"><img src="docs/capturas/demo-es.png" alt="La demo tras cuatro reinicios. La copia que guarda su freno sólo en memoria pasó de $5,030 en efectivo a $977. Wax, que lo guarda en disco, sigue con $5,030."></a>

## Qué hace cuando algo sale mal

| Lo que pasa | Lo que hace |
|---|---|
| La estrategia pide más del límite por orden | La niega y dice qué regla fue |
| Pide muchas órdenes chicas | La detiene el límite de gasto por periodo |
| El precio es viejo | Niega la orden |
| La cantidad o el precio son negativos, o ni siquiera son un número | Niega la orden. Una estrategia con una cifra así en su historial tampoco recibe dinero |
| La cartera cae por debajo de su piso | Dispara el freno y ya no aprueba nada más. Reiniciar no lo suelta |
| Matan el proceso a la mitad (`kill -9`) | Al volver, el freno sigue disparado y ninguna orden aprobada se pierde ni se repite |
| La casa de cambio no contesta si la orden llegó | Primero pregunta y sólo después reintenta, con el mismo identificador |
| Alguien edita, reordena o quita un renglón en medio de la bitácora | La revisión falla |

## Cómo está probado

| | |
|---|---|
| Reglas | [Cada regla de negocio](docs/reglas.md) está ligada a las pruebas que fallan si se rompe |
| Los ocho límites | 45 decisiones escritas a mano, con un sí y un no en la frontera de cada regla. Un motor al que le falta una regla falla justo en ésa |
| Caídas de verdad | Se mata el proceso en cada escritura a disco. En un lote de tres órdenes, muere en 42 puntos distintos |
| Historias al azar | 200 historias de hasta 40 pasos, con órdenes absurdas de por medio: nada de lo aprobado rompe un límite, el freno ni el saldo |
| Las cuentas | Cada orden y cada corrida se vuelven a sumar en decimales. Si falta un centavo, la corrida lo dice |
| La demo | Corre una copia del motor en JavaScript. En 100 historias de reinicios, los dos tienen que decidir lo mismo y terminar con los mismos centavos y el mismo sello |
| Las propias pruebas | Tienen que descubrir al menos el 85 % de los defectos sembrados a propósito en cada componente |

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt -r requirements-live.txt && pip install -e .
python run_demo.py --crash --steps 80    # el mercado se cae y el freno se dispara
```

## Lo que no es

- **Todavía no tiene un LLM.** La estrategia es determinista, y eso es lo que ejercitan las pruebas.
- **No es un producto de inversión.** Estudié dos estrategias para ganar dinero y descarté las dos: la evidencia no alcanzó.
- **De fábrica, simula.** Operar con dinero real existe detrás de banderas explícitas, todas apagadas.
- **Los límites viven en el código.** Con fondos reales tendría que imponerlos la propia cartera.
- **La bitácora no lo nota todo.** Si alguien corta los últimos renglones o borra el archivo completo, la cadena sola no lo sabe.

El motor de reglas se volvió una biblioteca aparte, [Tollgate](https://github.com/christianescamilla15-cell/agentguard/blob/main/README.es.md).
Lo que sigue es el detalle para quien quiera leer el código.

## Cómo está armado

```mermaid
flowchart TD
    S["Estrategia<br/>puede equivocarse"] -->|propone una orden| P["Motor de reglas<br/>ocho reglas, no confía en nadie"]
    P -->|aprobada| X["Ejecutor<br/>simulado de fábrica"]
    P -->|negada| A[("Bitácora de decisiones<br/>cadena HMAC")]
    X --> W["Cartera<br/>nunca negativa"]
    X -.-> A
    P -.-> J[("Registro previo + punto de control<br/>sobrevive a kill -9")]
```

Las ocho reglas, en orden: interruptor de paro, freno por pérdida, datos malos o viejos, símbolos permitidos, límite por orden, órdenes
por periodo, gasto por periodo y solvencia. El freno detiene órdenes nuevas; no deshace la pérdida de lo que ya se tenía.

Diagramas C4 en [`docs/arquitectura/`](docs/arquitectura/README.md) y decisiones en [`docs/adr/`](docs/adr/).

| Archivo | Qué hace |
|---|---|
| [`policy.py`](treasuryforge/policy.py) | Las ocho reglas y el estado del freno |
| [`agent.py`](treasuryforge/agent.py) | La estrategia: una base determinista de reversión a la media |
| [`orders.py`](treasuryforge/orders.py) | La máquina de estados de cada orden, para que un reintento no la repita |
| [`executor.py`](treasuryforge/executor.py) | Ejecuta lo aprobado. Es la única pieza que se cambia para salir del simulador |
| [`wallet.py`](treasuryforge/wallet.py) | Los saldos: nunca negativos, nunca creados de la nada |
| [`journal.py`](treasuryforge/journal.py) · [`audit.py`](treasuryforge/audit.py) | El registro previo con su punto de control, y la bitácora encadenada |
| [`control_totals.py`](treasuryforge/control_totals.py) | Vuelve a sumar cada orden y cada corrida |
| [`backtest/`](treasuryforge/backtest) | Los costos y la compuerta estadística que una estrategia tiene que pasar |
| [`demo/`](demo) | La página para probarlo, con su copia del motor. Sin dependencias y sin paso de construcción |

## Correrlo

```bash
python run_demo.py --steps 120                   # mercado normal
python run_demo.py --crash --ledger              # imprime cada decisión
make ci                                          # estilo, tipos, seguridad y pruebas con cobertura
bash scripts/mutation.sh policy orders           # siembra defectos en dos componentes (Linux)
pip install -r api/requirements-dev.txt && python api/main.py   # el motor por HTTP, en http://127.0.0.1:8000/docs
```

El despliegue, la reversa y la solución de problemas están en [`RUNBOOK.md`](RUNBOOK.md).

## Estrategias que descarté

Una estrategia tiene que sobrevivir a los costos de operar y a una corrección por cuántas variantes se probaron (Deflated Sharpe
Ratio y validación cruzada con purga). El impulso de series de tiempo salió negativo después de la corrección, y el arbitraje de
pares se rompió cuando el mercado cambió. El rastro está en [`ROADMAP.md`](ROADMAP.md) y
[`RESEARCH_strategies.md`](RESEARCH_strategies.md).

## Seguridad y licencia

[`SECURITY.md`](SECURITY.md): CodeQL, Semgrep, bandit, Trivy, pip-audit y gitleaks en cada cambio, más un SBOM. Ninguna prueba
puede salir a la red. Licencia [MIT](LICENSE).
