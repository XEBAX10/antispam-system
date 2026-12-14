# AntiSpam System — Neo4j + Redis

Proyecto Final de Bases de Datos NoSQL (Prof. Héctor Fabio Ocampo Arbeláez).
API REST en **Python + FastAPI** con **Neo4j** (grafos) y **Redis** (memoria).

## Requisitos
- Docker Desktop
- Git

## Levantar el proyecto

```bash
docker compose up -d --build
```

| Servicio       | URL                                  | Credenciales            |
|----------------|--------------------------------------|-------------------------|
| API (Swagger)  | http://localhost:8000/docs           | —                       |
| Neo4j Browser  | http://localhost:7474                | neo4j / antispam123     |
| Redis          | localhost:6380 (interno 6379)        | —                       |

Verificar conexión: http://localhost:8000/api/health

## Poblar la base (script semilla)

```bash
docker compose exec api python -m scripts.seed --limpiar
```

Carga: 5 operadoras, 20 troncales, 12 prefijos, 4.000 usuarios, ~4.700 líneas,
6 campañas de fraude (150 líneas FRAUDULENTAS), 60 números rotativos,
**50.000 CDRs** (`LLAMO`) y 3.000 reportes (`REPORTO`).
Usa `random.seed(42)`, así que todo el equipo tiene los mismos datos.

Comprobar en Neo4j Browser:
```cypher
MATCH (n) RETURN labels(n) AS etiqueta, count(*) AS total;
MATCH ()-[r]->() RETURN type(r) AS relacion, count(*) AS total;
```

## Estructura

```
app/
  main.py          -> arranque de la API (cada integrante registra su router aquí)
  database.py      -> conexión compartida: from app.database import ejecutar, redis_client
  init_db.py       -> UNIQUE CONSTRAINT e índices de Neo4j
  schemas.py       -> modelos Pydantic
  schemas_llamadas.py -> modelos de tráfico en tiempo real (P2)
  schemas_reputacion.py -> modelos de reportes y reputación (P3)
  schemas_apelaciones.py -> modelos de apelaciones (P4)
  routers/
    operadoras.py  -> RF-06
    troncales.py   -> RF-07
    prefijos.py    -> RF-08
    llamadas.py    -> RF-01, RF-02, RF-03 (P2)
    reportes.py    -> RF-04, RF-05, RF-09..12 (P3)
    apelaciones.py -> RF-13, RF-14 (P4)
    informes.py    -> RF-18, RF-19, RF-20 (P4)
    analitica.py   -> RF-21, RF-22 (P5)
  services/
    trafico.py     -> Redis: validación, rate limiting, cuarentena (P2)
    cdr.py         -> persistencia de CDR en Neo4j (P2)
    reputacion.py  -> reputación reactiva, bloqueos y propagación (P3)
    apelaciones.py -> apelaciones, whitelist y auditoría (P4)
    informes.py    -> reportes operativos (P4)
    analitica.py   -> analítica avanzada de grafos (P5)
benchmarks/
  benchmark.py            -> benchmark SQLite vs Neo4j + Redis (P5)
  RESULTADOS_BENCHMARK.md -> resultados y lectura técnica (P5)
scripts/
  seed.py          -> datos sintéticos (50.000+ CDRs)
  medir_latencia.py -> latencia de /api/llamadas/validar (P2)
tests/
  test_catalogos.py             -> pruebas de catálogos y /api/health (P1)
  test_trafico.py               -> pruebas del módulo de tráfico (P2)
  test_reputacion.py            -> pruebas de reportes y reputación (P3)
  test_apelaciones.py           -> pruebas de apelaciones y reportes operativos (P4)
  test_analitica.py             -> pruebas de analítica de grafos (P5)
  test_analitica_integration.py -> pruebas de integración con Neo4j real (P5)
  test_benchmark.py             -> pruebas del benchmark SQL vs NoSQL (P5)
requirements-dev.txt -> dependencias de pruebas
```

## Endpoints de catálogo 

| Método | Ruta                          | RF    |
|--------|-------------------------------|-------|
| POST   | /api/operadoras               | RF-06 |
| GET    | /api/operadoras               | RF-06 |
| GET    | /api/operadoras/{id}          | RF-06 |
| PUT    | /api/operadoras/{id}          | RF-06 |
| DELETE | /api/operadoras/{id}          | RF-06 |
| POST   | /api/troncales                | RF-07 |
| GET    | /api/troncales                | RF-07 |
| GET    | /api/troncales/{id}           | RF-07 |
| PUT    | /api/troncales/{id}           | RF-07 |
| DELETE | /api/troncales/{id}           | RF-07 |
| POST   | /api/prefijos                 | RF-08 |
| GET    | /api/prefijos                 | RF-08 |
| GET    | /api/prefijos/{codigo}        | RF-08 |
| PUT    | /api/prefijos/{codigo}        | RF-08 |
| DELETE | /api/prefijos/{codigo}        | RF-08 |

Ejemplo crear troncal:
```json
POST /api/troncales
{
  "troncal_id": "TR-100",
  "nombre": "Troncal Cali Norte",
  "tipo": "SIP",
  "ciudad": "Cali",
  "pais": "CO",
  "nivel_confianza": 85,
  "politica_trafico": "PERMITIDO",
  "operadora_id": "OP-01"
}
```

No se puede borrar una operadora con troncales/prefijos, ni una troncal o prefijo con líneas asociadas (responde 409).

## Endpoints de tráfico en tiempo real (RF-01, RF-02, RF-03, RF-15, RF-16, RF-17)

| Método | Ruta                  | RF                      |
|--------|-----------------------|-------------------------|
| POST   | /api/llamadas/validar | RF-02, RF-03, RF-15/16/17 |
| POST   | /api/llamadas/cdr     | RF-01                   |

**Validar una llamada.** Solo consulta Redis y responde `PERMITIR` o `BLOQUEAR`.
Orden estricto: whitelist → bloqueo temporal → cuarentena.
```json
POST /api/llamadas/validar
{ "origen": "573001234567", "destino": "573109876543" }

Respuesta:
{ "decision": "BLOQUEAR", "motivo": "BLOQUEO_TEMPORAL", "ttl_restante": 86312 }
```

| decision | motivo               | Significado                                   |
|----------|----------------------|-----------------------------------------------|
| PERMITIR | WHITELIST            | Línea en lista blanca                         |
| BLOQUEAR | BLOQUEO_TEMPORAL     | Existe `bloqueo:{numero}`                     |
| BLOQUEAR | CUARENTENA           | Existe `cuarentena:{numero}`                  |
| BLOQUEAR | RATE_LIMIT           | Superó el límite por minuto; se crea cuarentena |
| PERMITIR | OK                   | Sin sanciones                                 |
| PERMITIR | REDIS_NO_DISPONIBLE  | Redis cayó (fail-open)                        |

Si se bloquea, el CDR se guarda en segundo plano con `resultado_validacion = "BLOQUEADO"` (RF-03).

**Registrar un CDR** (relación `[:LLAMO]`; crea las líneas si no existen):
```json
POST /api/llamadas/cdr
{
  "origen": "573001234567",
  "destino": "573109876543",
  "troncal_id": "TR-001",
  "duracion_segundos": 2,
  "estado_contestacion": "CONTESTADA"
}
```
Responde `404` si la troncal no existe. Si la llamada fue permitida y dura menos de 5 s,
se cuenta en `ultracortas:{numero}`; al llegar a 10 se avisa al motor de reputación (P3).

**Parámetros** (variables de entorno, opcionales):

| Variable                 | Defecto | Uso                                          |
|--------------------------|---------|----------------------------------------------|
| `LIMITE_LLAMADAS_MINUTO` | 30      | Llamadas por minuto que disparan cuarentena  |
| `TTL_CUARENTENA`         | 1800    | Duración de la cuarentena (segundos)         |
| `UMBRAL_ULTRACORTAS`     | 10      | Llamadas < 5 s que disparan el aviso a P3    |

**Pruebas** (en un entorno virtual local; no requieren Docker):
```bash
pip install -r requirements-dev.txt
python -m pytest tests -v
```

**Latencia** de `/validar` (1.000 peticiones, medidas dentro del contenedor):
promedio 3,29 ms · p50 3,01 ms · p95 4,29 ms · p99 8,06 ms.
```bash
docker compose exec api python -m scripts.medir_latencia 1000
```

## Endpoints de reportes y reputación (RF-04, RF-05, RF-09, RF-10, RF-11, RF-12)

| Método | Ruta                              | RF                  |
|--------|-----------------------------------|---------------------|
| POST   | /api/reportes                     | RF-04, RF-05, RF-09..12 |
| GET    | /api/reportes/{numero}            | RF-04               |
| GET    | /api/reputacion/{numero}          | RF-09, RF-10, RF-11 |
| POST   | /api/reputacion/{numero}/recalcular | RF-09..12         |

Ejemplo crear reporte:
```json
POST /api/reportes
{
  "victima": "573109876543",
  "numero_reportado": "573001234567",
  "reportante_usuario_id": "USR-00001",
  "categoria": "FRAUDE_SUPLANTACION",
  "comentario": "Se hicieron pasar por el banco"
}
```

Al superar el umbral (`UMBRAL_FRAUDULENTA`), la línea pasa a `FRAUDULENTA` en Neo4j, se inyecta `bloqueo:{numero}` con TTL en Redis + `idx:bloqueos`, se propaga sospecha (`SOSPECHOSA`) a líneas vecinas por `Prefijo` o `Campana` y se publica el evento en `alertas:propagacion`.

**Parámetros** (variables de entorno, opcionales):

| Variable                          | Defecto | Uso                                              |
|-----------------------------------|---------|--------------------------------------------------|
| `VENTANA_DUPLICADO_REPORTE_HORAS` | 24      | Ventana para bloquear reportes duplicados (RF-05)|
| `UMBRAL_SOSPECHOSA`               | 40.0    | Score mínimo para estado `SOSPECHOSA`            |
| `UMBRAL_FRAUDULENTA`              | 70.0    | Score mínimo para `FRAUDULENTA` y bloqueo Redis  |
| `TTL_BLOQUEO`                     | 86400   | Duración de `bloqueo:{numero}` en segundos (24 h)|
| `INCREMENTO_PROPAGACION`          | 15.0    | Puntos sumados a líneas vecinas en propagación   |

## Apelaciones, whitelist y reportes operativos (RF-13, RF-14, RF-18, RF-19, RF-20)

| Método | Ruta                                           | RF    |
|--------|------------------------------------------------|-------|
| POST   | /api/apelaciones                               | RF-13 |
| GET    | /api/apelaciones?estado=PENDIENTE              | RF-13 |
| GET    | /api/apelaciones/{apelacion_id}                | RF-13 |
| PUT    | /api/apelaciones/{apelacion_id}/resolver       | RF-14 |
| GET    | /api/reportes-operativos/cuarentena-reputacion | RF-18 |
| GET    | /api/reportes-operativos/impacto               | RF-19 |
| GET    | /api/reportes-operativos/rango-fechas          | RF-20 |

Los reportes van en `/api/reportes-operativos/...` para no chocar con `GET /api/reportes/{numero}` (P3).

## Analítica avanzada de grafos (RF-21, RF-22)

| Método | Ruta | Parámetros | RF |
|---|---|---|---|
| GET | `/api/reportes-operativos/infraestructura` | `limit=10` (1..1000) | RF-21 |
| GET | `/api/reportes-operativos/numeros-rotativos` | `min_victimas_comunes=2`, `limit=20` (1..1000) | RF-22 |

RF-21 responde rankings independientes de operadoras, troncales y prefijos. RF-22 busca líneas legítimas/de score bajo sin reportes válidos directos que llamaron a víctimas con reporte válido contra una línea `FRAUDULENTA`; incluye intersección por troncal, prefijo y campaña.

## Benchmark SQL vs Neo4j + Redis

El benchmark exporta el snapshot cargado en Neo4j a SQLite en memoria con claves foráneas e índices, y mide RF-02, RF-21 y RF-22. Requiere Redis disponible y al menos 50.000 CDRs cargados:

```bash
docker compose exec api python -m benchmarks.benchmark
```

Usa 5 calentamientos y 50 iteraciones por consulta. `--iteraciones`, `--calentamiento` y `--salida` permiten cambiar esos valores. Genera `benchmarks/resultados_benchmark.json`, `benchmarks/resultados_benchmark.csv` y actualiza `benchmarks/RESULTADOS_BENCHMARK.md`. SQLite in-memory no incluye latencia de disco ni red, por lo que las cifras describen esta configuración y no una comparación de despliegues equivalentes.

**Radicar apelación (RF-13).** Crea el nodo `(:Apelacion {estado: 'PENDIENTE'})` con
`(a)-[:APELA]->(linea)` y `(a)-[:SOLICITADA_POR]->(usuario)`.
```json
POST /api/apelaciones
{
  "numero": "573331234567",
  "usuario_id": "USR-00001",
  "motivo": "Es la linea de atencion del banco",
  "evidencia_url": "https://ejemplo.com/certificado.pdf",
  "evidencia_descripcion": "Certificado de la operadora"
}
```
`404` si la línea o el usuario no existen. `409` si la línea no tiene sanción
(no es `FRAUDULENTA`/`SOSPECHOSA` ni tiene `bloqueo:`/`cuarentena:` en Redis) o si ya tiene una apelación pendiente.

**Resolver apelación (RF-14).**
```json
PUT /api/apelaciones/APE-XXXXXXXXXX/resolver
{ "decision": "APROBADA", "responsable_id": "ADMIN-01", "justificacion": "Se verifico con la operadora" }
```
Si es `APROBADA`:
1. **Redis** (una transacción): borra `bloqueo:`, `cuarentena:` y `ultracortas:{numero}`, hace `ZREM idx:bloqueos`
   y crea `whitelist:{numero}` (valor = id de la apelación). Si Redis falla responde `503` y no se cambia nada.
2. **Neo4j**: `spam_score = 0.0`, `estado = 'LEGITIMA'`, `categoria_predominante = NULL`, los `REPORTO` que tenía pasan a `DESCARTADO`
   y se retira de su `Campana` (era un falso positivo).
3. **Auditoría** en el nodo: `responsable_id`, `justificacion_resolucion`, `fecha_resolucion`
   (además se guardan `score_al_apelar` y `estado_linea_al_apelar`).

Si es `RECHAZADA` solo se guarda la auditoría. Una apelación ya resuelta responde `409`.
Como RF-02 revisa la whitelist primero, la línea queda permitida aunque luego la vuelvan a bloquear.

**Reportes:**
- `cuarentena-reputacion?limite=100` (RF-18): cruza `idx:bloqueos` (limpiando vencidos con `ZREMRANGEBYSCORE`)
  y `cuarentena:*` (con `SCAN`, no `KEYS`) con las líneas de score crítico en Neo4j. Devuelve categoría
  predominante, campañas, número de reportes y el TTL restante (`ttl_bloqueo_seg`, `"23h 59m 10s"`).
- `impacto?desde=2026-11-01&hasta=2026-12-07` (RF-19, fechas opcionales): llamadas maliciosas
  (`tipo_llamada` ROBOCALL/SPAM) interceptadas vs contestadas, tiempo perdido
  (segundos y horas) y tasa de efectividad del bloqueo por categoría.
- `rango-fechas?desde=2026-11-01&hasta=2026-12-07` (RF-20, por defecto últimos 30 días, máx. 366):
  historial día a día de Robocall vs SPAM humano, bloqueadas, reportes por tipo y top 10 atacantes.

| Variable        | Defecto | Uso                                           |
|-----------------|---------|-----------------------------------------------|
| `TTL_WHITELIST` | 0       | Segundos de vigencia de la whitelist (0 = no vence) |

**Probar el flujo completo** (con el seed cargado):
1. En Neo4j Browser: `MATCH (l:Linea {estado:'FRAUDULENTA'}) RETURN l.numero LIMIT 1`
2. `POST /api/reputacion/{numero}/recalcular` → crea `bloqueo:{numero}` en Redis (P3).
3. `POST /api/llamadas/validar` con ese origen → `BLOQUEAR`.
4. `POST /api/apelaciones` y luego `PUT /api/apelaciones/{id}/resolver` con `APROBADA`.
5. `POST /api/llamadas/validar` otra vez → `PERMITIR` con motivo `WHITELIST`.

## Contratos acordados (Fase 1)

**Etiquetas Neo4j:** `Linea`, `Usuario`, `Operadora`, `Troncal`, `Prefijo`, `Campana`, `Apelacion`
**Relaciones:** `LLAMO`, `REPORTO`, `POSEE`, `PERTENECE_A_PREFIJO`, `ASIGNADO_A`, `OPERADA_POR`, `SALE_POR`, `MIEMBRO_DE`, `APELA`, `SOLICITADA_POR`

**Claves Redis:**

| Clave                     | Tipo        | TTL    | Responsable |
|---------------------------|-------------|--------|-------------|
| `whitelist:{numero}`      | String      | Opcional | santiago montoya |
| `bloqueo:{numero}`        | Hash        | 24 h   | joan villamil |
| `cuarentena:{numero}`     | String      | 30 min | vanessa duran   |
| `rate:{numero}:{minuto}`  | String INCR | 120 s  | vanessa duran   |
| `ultracortas:{numero}`    | String      | 10 min | vanessa duran  |
| `idx:bloqueos`            | Sorted Set  | No     | joan villamil |
| `alertas:propagacion`     | Pub/Sub     | No     | joan villamil |

Números en formato E.164 sin `+`: `573001234567`.

**Integración P2 → P3:** al detectar una ráfaga de llamadas ultracortas, el módulo de
tráfico llama a `recalcular_score` de `app/services/reputacion.py` (P3):
```python
def recalcular_score(numero: str, motivo: str = "RAFAGA") -> None: ...
```
Mientras ese archivo no exista solo se escribe un log; no rompe nada.
`bloqueo:{numero}` debe crearse siempre **con TTL** (la validación lo lee con `EXISTS` y `TTL`).

## Cómo agregar tu módulo

1. Crea tu rama: `git checkout -b feature/trafico-redis` (o la tuya)
2. Crea tu archivo en `app/routers/` (copia la estructura de `operadoras.py`)
3. Regístralo en `app/main.py`:
   ```python
   from app.routers import llamadas
   app.include_router(llamadas.router)
   ```

Ramas: `feature/catalogos` (P1), `feature/trafico-redis` (P2), `feature/reputacion` (P3),
`feature/apelaciones-reportes` (P4), `feature/grafos-benchmark` (P5).
