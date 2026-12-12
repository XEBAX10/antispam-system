# Resultados del benchmark: SQL vs Neo4j + Redis

Fecha de ejecución: 2026-12-12T21:21:30.867475+00:00
Datos copiados desde Neo4j: 50,000 CDRs, 4,722 líneas y 3,000 reportes.
Iteraciones medidas por consulta: 50 (warmup: 5).
SQLite en memoria; carga de datos, warmup y limpieza del estado de RF-02 excluidos del tiempo.

| Consulta | Motor | Mín (ms) | Promedio (ms) | p50 (ms) | p95 (ms) | Máx (ms) |
|---|---|---:|---:|---:|---:|---:|
| RF-02 validar llamada | Neo4j + Redis | 0.165 | 0.178 | 0.175 | 0.204 | 0.235 |
| RF-02 validar llamada | SQLite | 0.004 | 0.005 | 0.004 | 0.005 | 0.013 |
| RF-21 infraestructura | Neo4j | 539.045 | 557.974 | 548.310 | 613.190 | 635.703 |
| RF-21 infraestructura | SQLite | 9.872 | 10.026 | 9.942 | 10.699 | 11.157 |
| RF-22 números rotativos | Neo4j | 275.915 | 290.493 | 289.345 | 315.775 | 333.826 |
| RF-22 números rotativos | SQLite | 86.982 | 88.564 | 88.469 | 89.695 | 90.659 |

## Lectura técnica

RF-02 compara el camino completo de validación Redis (incluido el incremento de rate limit) con una consulta/actualización SQLite equivalente. RF-21 mide el conjunto de tres rankings; RF-22 mide la detección de víctimas comunes. Los resultados son de esta ejecución y de este hardware; no deben generalizarse a otras configuraciones.

SQLite in-memory elimina la latencia de red y favorece al motor relacional en estos ensayos; Neo4j + Redis refleja los viajes de red del despliegue. Para conclusiones de producción se deben repetir mediciones con versiones, hardware, concurrencia y configuración documentadas.
