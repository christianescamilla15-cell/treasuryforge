# Seguridad

## Reportar una vulnerabilidad

Escribe a **christianescamilla15@gmail.com** con el asunto «Seguridad: treasuryforge». Respondo en 72 horas
hábiles y publico el arreglo con su aviso. Por favor no abras un issue público para vulnerabilidades.

## Avisos · Advisories

### 2026-12-23 · Un número imposible pasaba los límites y abría las compuertas de capital

**Afecta a la 0.1.0. Corregido en la 0.2.0.** Una orden con cantidad `NaN` se aprobaba y, desde ahí, el presupuesto de gasto ya
no detenía ninguna; con una cantidad negativa el dinero se movía al revés y el presupuesto crecía; con dos montos a la
vez se juzgaba uno y se ejecutaba el otro; y un activo se valuaba con el precio de otro. Un solo `NaN` en el historial de
una estrategia podía darle capital o dejar ciego a su detector de deriva.

- **Qué hacer:** actualiza a la 0.2.0 y reinicia lo que esté corriendo. Un estado que la 0.1.0 haya guardado con
  cantidades imposibles vuelve con el freno cerrado o con la ventana de gasto llena, para que alguien lo revise.
- **Si todavía no puedes:** antes de evaluar una propuesta, niega la que traiga dos montos, un símbolo distinto al del tick,
  o un monto o un precio que no cumpla `isinstance(x, (int, float)) and 0 < x < math.inf`.
- Lo encontré al revisar aquí el mismo defecto de Tollgate, la biblioteca que salió de este motor. El detalle está
  en el [ADR 0005](docs/adr/0005-un-numero-imposible-no-pasa.md).

**In English.** *Affects 0.1.0, fixed in 0.2.0.* An order for `NaN` units was approved, and from then on the spend budget
stopped nothing; a negative amount moved the money backwards and made the budget grow; with two amounts at once, one was
judged and the other traded; and one asset was valued at another's price. A single `NaN` in a strategy's record could
earn it capital or blind its drift detector. Upgrade and restart whatever is running. If you can't yet, deny any proposal with
two amounts, a symbol other than the tick's, or an amount or price that fails
`isinstance(x, (int, float)) and 0 < x < math.inf`.

## Qué revisa cada cambio

| Revisión | Herramienta | Dónde | Bloquea |
|---|---|---|---|
| Análisis estático | CodeQL (Python + JS de la demo) + Semgrep `p/default` (imagen 1.186.0 fijada por digest) | `seguridad.yml` | sí (Semgrep) |
| Análisis estático de Python | bandit `-ll` sobre `treasuryforge/` y `api/` | `ci.yml` | sí |
| Dependencias con versión exacta (lo que se despliega: `api/requirements.txt`) | Trivy fs | `seguridad.yml` | sí, en CRITICAL/HIGH con arreglo publicado |
| Dependencias por rango (`requirements-dev.txt`, `requirements-live.txt`) y las de la API | pip-audit, en 3.11 y 3.12 | `ci.yml` | sí |
| Configuración e IaC (`Dockerfile`, `api/Dockerfile`, `docker-compose.yml`) | Trivy config | `seguridad.yml` | sí, en CRITICAL/HIGH |
| Secretos en toda la historia | gitleaks v8.21.2 (imagen fija; el job exige ver «N commits scanned» en la bitácora) | `seguridad.yml` y pre-commit | sí |
| Datos de terceros | `herramientas/confidencialidad.py` | `seguridad.yml` y pre-commit | sí |
| Inventario de componentes | SBOM (syft, SPDX) | `seguridad.yml` | no: se publica con cada versión |

Cada revisión debe probar que analizó algo (archivos o paquetes > 0, `herramientas/verificar_reportes.py`); un
reporte vacío cuenta como fallo. Las acciones de GitHub van fijadas por SHA y Dependabot (con 7 días de espera)
propone las actualizaciones.

## Secretos del sistema en vivo

- Ninguna llave vive en el repositorio. En el VPS, las llaves de los exchanges están en
  `/etc/treasuryforge/*.env` (dueño root, `chmod 600`) y en el llavero del sistema (`keyring`) en la PC; ver
  `deploy/README.md` y `deploy/bitso.env.example`.
- La llave de Bitso es sólo de operación (sin retiro) y con lista de IP permitidas; la escalera de validación
  (`scripts/validate_live.py`) prueba que **no** puede retirar antes de cualquier orden.
- Dos llaves HMAC son públicas a propósito, porque sólo firman bitácoras de ejemplo: `wax-demo`, la de la demo
  (`demo/seal.mjs`), y `demo-api-key-not-for-prod`, la de la API (`api/main.py`). Nunca protegen nada real.

## Excepciones vigentes (con motivo)

| Excepción | Motivo | Revisar |
|---|---|---|
| `# nosemgrep: dynamic-urllib-use-detected` en 48 llamadas de `scripts/` y `treasuryforge/marketlab/store.py` | todas usan una URL base `https://` fija en el código (verificado el 2026-11-19); ya estaban triadas para bandit con `# nosec B310` | si una URL pasa a venir de un argumento o archivo |
| `# nosemgrep: non-literal-import` en `exchanges/hyperliquid/signer.py` | `importlib` sólo recibe literales del propio módulo (dependencias en cuarentena del VPS) | si `_require` recibe datos externos |

Las excepciones de Trivy viven en `.trivyignore`, cada una con fecha de vencimiento y motivo (hoy: ninguna).
