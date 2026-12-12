"""Benchmark reproducible SQLite vs Neo4j + Redis sobre una copia del grafo actual.

Requiere que Neo4j tenga cargados al menos 50.000 CDRs (scripts.seed) y que
Redis esté disponible. La base SQLite se crea en memoria y se carga desde la
misma instantánea Neo4j usada por las mediciones de grafo.
"""
import argparse
import csv
import json
import math
import sqlite3
import statistics
import time
from pathlib import Path

from app.database import NEO4J_DATABASE, driver, ejecutar, redis_client
from app.services import analitica, trafico

ITERACIONES = 50
CALENTAMIENTO = 5
MIN_CDRS = 50_000
ORIGEN_VALIDACION = "573000000001"

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
CREATE TABLE operadoras (
    operadora_id TEXT PRIMARY KEY, nombre TEXT, pais TEXT, nivel_confianza REAL, estado TEXT
);
CREATE TABLE troncales (
    troncal_id TEXT PRIMARY KEY, nombre TEXT, tipo TEXT, ciudad TEXT, pais TEXT,
    nivel_confianza REAL, politica_trafico TEXT,
    operadora_id TEXT REFERENCES operadoras(operadora_id)
);
CREATE TABLE prefijos (
    codigo TEXT PRIMARY KEY, pais TEXT, region TEXT, nivel_confianza REAL, estado TEXT,
    operadora_id TEXT REFERENCES operadoras(operadora_id)
);
CREATE TABLE lineas (
    numero TEXT PRIMARY KEY, estado TEXT, spam_score REAL, categoria_predominante TEXT,
    pais TEXT, fecha_registro TEXT, ultima_actualizacion TEXT,
    prefijo_codigo TEXT REFERENCES prefijos(codigo), troncal_id TEXT REFERENCES troncales(troncal_id)
);
CREATE TABLE campanas (
    campana_id TEXT PRIMARY KEY, nombre TEXT, descripcion TEXT, tipo_amenaza TEXT,
    estado TEXT, spam_score REAL
);
CREATE TABLE linea_campana (
    numero TEXT REFERENCES lineas(numero), campana_id TEXT REFERENCES campanas(campana_id),
    PRIMARY KEY (numero, campana_id)
);
CREATE TABLE cdrs (
    cdr_id TEXT PRIMARY KEY, origen TEXT REFERENCES lineas(numero), destino TEXT REFERENCES lineas(numero),
    troncal_id TEXT, fecha_hora TEXT, duracion_segundos INTEGER, estado_contestacion TEXT,
    resultado_validacion TEXT, tipo_llamada TEXT
);
CREATE TABLE reportes (
    reporte_id TEXT PRIMARY KEY, victima TEXT REFERENCES lineas(numero),
    numero_reportado TEXT REFERENCES lineas(numero), reportante_usuario_id TEXT,
    categoria TEXT, fecha_reporte TEXT, estado TEXT
);
CREATE TABLE validacion_runtime (
    numero TEXT PRIMARY KEY, en_whitelist INTEGER NOT NULL DEFAULT 0,
    bloqueo_hasta INTEGER, cuarentena_hasta INTEGER, llamadas_minuto INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_lineas_estado ON lineas(estado);
CREATE INDEX idx_lineas_prefijo ON lineas(prefijo_codigo);
CREATE INDEX idx_lineas_troncal ON lineas(troncal_id);
CREATE INDEX idx_cdrs_origen_fecha ON cdrs(origen, fecha_hora);
CREATE INDEX idx_cdrs_troncal_resultado ON cdrs(troncal_id, resultado_validacion);
CREATE INDEX idx_cdrs_destino ON cdrs(destino);
CREATE INDEX idx_reportes_victima_estado ON reportes(victima, estado);
CREATE INDEX idx_reportes_reportado_estado ON reportes(numero_reportado, estado);
"""

SQL_RANKING_OPERADORAS = """
SELECT o.operadora_id, o.nombre, o.pais, o.nivel_confianza,
       COUNT(DISTINCT l.numero) AS total_lineas,
       COUNT(DISTINCT CASE WHEN l.estado IN ('FRAUDULENTA', 'SOSPECHOSA') THEN l.numero END) AS lineas_sospechosas,
       COALESCE((
           SELECT COUNT(*) FROM reportes r
           JOIN lineas lr ON lr.numero = r.numero_reportado
           JOIN prefijos pr ON pr.codigo = lr.prefijo_codigo
           WHERE pr.operadora_id = o.operadora_id AND r.estado = 'VALIDO'
       ), 0) AS reportes_validos,
       CASE WHEN COUNT(DISTINCT l.numero) = 0 THEN 0.0 ELSE ROUND(
           100.0 * COUNT(DISTINCT CASE WHEN l.estado IN ('FRAUDULENTA', 'SOSPECHOSA') THEN l.numero END)
           / COUNT(DISTINCT l.numero), 2) END AS porcentaje_fraude
FROM operadoras o
LEFT JOIN prefijos p ON p.operadora_id = o.operadora_id
LEFT JOIN lineas l ON l.prefijo_codigo = p.codigo
GROUP BY o.operadora_id
ORDER BY lineas_sospechosas DESC, reportes_validos DESC, o.operadora_id
LIMIT ?
"""

SQL_RANKING_TRONCALES = """
SELECT t.troncal_id, t.nombre, t.tipo, t.ciudad, o.nombre AS operadora,
       (SELECT COUNT(DISTINCT l.numero) FROM lineas l WHERE l.troncal_id = t.troncal_id) AS lineas_salientes,
       (SELECT COUNT(DISTINCT l.numero) FROM lineas l WHERE l.troncal_id = t.troncal_id
          AND l.estado IN ('FRAUDULENTA', 'SOSPECHOSA')) AS lineas_fraudulentas,
       (SELECT COUNT(*) FROM cdrs c WHERE c.troncal_id = t.troncal_id
          AND c.resultado_validacion = 'BLOQUEADO') AS llamadas_bloqueadas,
       (SELECT COUNT(*) FROM reportes r JOIN lineas l ON l.numero = r.numero_reportado
          WHERE l.troncal_id = t.troncal_id AND r.estado = 'VALIDO') AS reportes_validos
FROM troncales t LEFT JOIN operadoras o ON o.operadora_id = t.operadora_id
ORDER BY lineas_fraudulentas DESC, llamadas_bloqueadas DESC, reportes_validos DESC, t.troncal_id
LIMIT ?
"""

SQL_RANKING_PREFIJOS = """
SELECT p.codigo, p.region, o.nombre AS operadora,
       COUNT(DISTINCT l.numero) AS total_lineas,
       COUNT(DISTINCT CASE WHEN l.estado IN ('FRAUDULENTA', 'SOSPECHOSA') THEN l.numero END) AS lineas_sospechosas,
       ROUND(COALESCE(AVG(l.spam_score), 0.0), 2) AS spam_score_promedio
FROM prefijos p LEFT JOIN operadoras o ON o.operadora_id = p.operadora_id
LEFT JOIN lineas l ON l.prefijo_codigo = p.codigo
GROUP BY p.codigo
ORDER BY lineas_sospechosas DESC, spam_score_promedio DESC, p.codigo
LIMIT ?
"""

SQL_ROTATIVOS = """
WITH comunes AS (
    SELECT DISTINCT n.numero AS nuevo, v.numero AS victima, spam.numero AS spam
    FROM lineas n
    JOIN cdrs c ON c.origen = n.numero
    JOIN lineas v ON v.numero = c.destino
    JOIN reportes r ON r.victima = v.numero AND r.estado = 'VALIDO'
    JOIN lineas spam ON spam.numero = r.numero_reportado AND spam.estado = 'FRAUDULENTA'
    WHERE n.estado <> 'FRAUDULENTA'
      AND (n.estado = 'LEGITIMA' OR COALESCE(n.spam_score, 0.0) < 20.0)
      AND NOT EXISTS (SELECT 1 FROM reportes directos
                      WHERE directos.numero_reportado = n.numero AND directos.estado = 'VALIDO')
), candidatos AS (
    SELECT nuevo, COUNT(DISTINCT victima) AS victimas_comunes,
           GROUP_CONCAT(DISTINCT victima) AS muestra_victimas,
           GROUP_CONCAT(DISTINCT spam) AS numeros_spam
    FROM comunes GROUP BY nuevo HAVING COUNT(DISTINCT victima) >= ?
)
SELECT c.nuevo AS numero, COALESCE(l.spam_score, 0.0) AS spam_score, l.estado,
       c.victimas_comunes, c.muestra_victimas, c.numeros_spam,
       (SELECT COUNT(*) FROM cdrs llamadas WHERE llamadas.origen = c.nuevo) AS llamadas_salientes,
       MIN(100.0, c.victimas_comunes * 20.0
           + MIN((SELECT COUNT(*) FROM cdrs llamadas WHERE llamadas.origen = c.nuevo), 50) * 0.5
           + CASE WHEN COALESCE(l.spam_score, 0.0) < 10.0 THEN 15.0 ELSE 0.0 END) AS probabilidad_sospecha
FROM candidatos c JOIN lineas l ON l.numero = c.nuevo
ORDER BY c.victimas_comunes DESC, probabilidad_sospecha DESC, numero
LIMIT ?
"""


def _exportar_grafo(conexion):
    with driver.session(database=NEO4J_DATABASE) as sesion:
        consultas = {
            "operadoras": """
                MATCH (o:Operadora) RETURN o.operadora_id AS id, o.nombre AS nombre,
                o.pais AS pais, o.nivel_confianza AS confianza, o.estado AS estado
            """,
            "troncales": """
                MATCH (t:Troncal) OPTIONAL MATCH (t)-[:OPERADA_POR]->(o:Operadora)
                RETURN t.troncal_id AS id, t.nombre AS nombre, t.tipo AS tipo, t.ciudad AS ciudad,
                t.pais AS pais, t.nivel_confianza AS confianza, t.politica_trafico AS politica,
                o.operadora_id AS operadora_id
            """,
            "prefijos": """
                MATCH (p:Prefijo) OPTIONAL MATCH (p)-[:ASIGNADO_A]->(o:Operadora)
                RETURN p.codigo AS codigo, p.pais AS pais, p.region AS region,
                p.nivel_confianza AS confianza, p.estado AS estado, o.operadora_id AS operadora_id
            """,
            "lineas": """
                MATCH (l:Linea)
                OPTIONAL MATCH (l)-[:PERTENECE_A_PREFIJO]->(p:Prefijo)
                OPTIONAL MATCH (l)-[:SALE_POR]->(t:Troncal)
                RETURN l.numero AS numero, l.estado AS estado, l.spam_score AS score,
                l.categoria_predominante AS categoria, l.pais AS pais,
                toString(l.fecha_registro) AS fecha_registro,
                toString(l.ultima_actualizacion) AS ultima_actualizacion,
                head(collect(DISTINCT p.codigo)) AS prefijo_codigo,
                head(collect(DISTINCT t.troncal_id)) AS troncal_id
            """,
            "campanas": """
                MATCH (c:Campana) RETURN c.campana_id AS id, c.nombre AS nombre,
                c.descripcion AS descripcion, c.tipo_amenaza AS tipo,
                c.estado AS estado, c.spam_score AS score
            """,
            "linea_campana": """
                MATCH (l:Linea)-[:MIEMBRO_DE]->(c:Campana)
                RETURN l.numero AS numero, c.campana_id AS campana_id
            """,
            "cdrs": """
                MATCH (a:Linea)-[r:LLAMO]->(b:Linea)
                RETURN r.cdr_id AS id, a.numero AS origen, b.numero AS destino,
                r.troncal_id AS troncal_id, toString(r.fecha_hora) AS fecha_hora,
                r.duracion_segundos AS duracion, r.estado_contestacion AS contestacion,
                r.resultado_validacion AS resultado, r.tipo_llamada AS tipo
            """,
            "reportes": """
                MATCH (v:Linea)-[r:REPORTO]->(l:Linea)
                RETURN r.reporte_id AS id, v.numero AS victima, l.numero AS reportado,
                r.reportante_usuario_id AS usuario_id, r.categoria AS categoria,
                toString(r.fecha_reporte) AS fecha_reporte, r.estado AS estado
            """,
        }
        filas = {nombre: [registro.data() for registro in sesion.run(query)]
                 for nombre, query in consultas.items()}

    if len(filas["cdrs"]) < MIN_CDRS:
        raise RuntimeError(
            f"Se requieren al menos {MIN_CDRS:,} CDRs en Neo4j; encontrados {len(filas['cdrs']):,}. "
            "Carga la semilla con `python -m scripts.seed --limpiar`."
        )

    conexion.executescript(SCHEMA_SQL)
    with conexion:
        conexion.executemany("INSERT INTO operadoras VALUES (?, ?, ?, ?, ?)", [
            (x["id"], x["nombre"], x["pais"], x["confianza"], x["estado"]) for x in filas["operadoras"]
        ])
        conexion.executemany("INSERT INTO troncales VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
            (x["id"], x["nombre"], x["tipo"], x["ciudad"], x["pais"], x["confianza"], x["politica"], x["operadora_id"])
            for x in filas["troncales"]
        ])
        conexion.executemany("INSERT INTO prefijos VALUES (?, ?, ?, ?, ?, ?)", [
            (x["codigo"], x["pais"], x["region"], x["confianza"], x["estado"], x["operadora_id"])
            for x in filas["prefijos"]
        ])
        conexion.executemany("INSERT INTO lineas VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (x["numero"], x["estado"], x["score"], x["categoria"], x["pais"], x["fecha_registro"],
             x["ultima_actualizacion"], x["prefijo_codigo"], x["troncal_id"])
            for x in filas["lineas"]
        ])
        conexion.executemany("INSERT INTO campanas VALUES (?, ?, ?, ?, ?, ?)", [
            (x["id"], x["nombre"], x["descripcion"], x["tipo"], x["estado"], x["score"])
            for x in filas["campanas"]
        ])
        conexion.executemany("INSERT INTO linea_campana VALUES (?, ?)", [
            (x["numero"], x["campana_id"]) for x in filas["linea_campana"]
        ])
        conexion.executemany("INSERT INTO cdrs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (x["id"], x["origen"], x["destino"], x["troncal_id"], x["fecha_hora"], x["duracion"],
             x["contestacion"], x["resultado"], x["tipo"]) for x in filas["cdrs"]
        ])
        conexion.executemany("INSERT INTO reportes VALUES (?, ?, ?, ?, ?, ?, ?)", [
            (x["id"], x["victima"], x["reportado"], x["usuario_id"], x["categoria"],
             x["fecha_reporte"], x["estado"]) for x in filas["reportes"]
        ])
        conexion.execute("INSERT INTO validacion_runtime (numero) VALUES (?)", (ORIGEN_VALIDACION,))
    return {nombre: len(registros) for nombre, registros in filas.items()}


def _sql_infraestructura(conexion, limite=10):
    cursor = conexion.cursor()
    return {
        "ranking_operadoras": [dict(f) for f in cursor.execute(SQL_RANKING_OPERADORAS, (limite,))],
        "ranking_troncales": [dict(f) for f in cursor.execute(SQL_RANKING_TRONCALES, (limite,))],
        "ranking_prefijos": [dict(f) for f in cursor.execute(SQL_RANKING_PREFIJOS, (limite,))],
    }


def _sql_rotativos(conexion, minimo=2, limite=20):
    filas = conexion.execute(SQL_ROTATIVOS, (minimo, limite)).fetchall()
    resultado = []
    for fila in filas:
        item = dict(fila)
        item["muestra_victimas"] = (item["muestra_victimas"] or "").split(",")[:10]
        item.pop("numeros_spam")
        item["lineas_spam_relacionadas"] = [dict(relacion) for relacion in conexion.execute("""
            SELECT spam.numero, COUNT(DISTINCT victima.numero) AS victimas_comunes,
                   (nuevo.troncal_id IS NOT NULL AND nuevo.troncal_id = spam.troncal_id) AS comparte_troncal,
                   (nuevo.prefijo_codigo IS NOT NULL AND nuevo.prefijo_codigo = spam.prefijo_codigo) AS comparte_prefijo,
                   EXISTS (
                       SELECT 1 FROM linea_campana nc JOIN linea_campana sc USING (campana_id)
                       WHERE nc.numero = nuevo.numero AND sc.numero = spam.numero
                   ) AS comparte_campana
            FROM cdrs llamada
            JOIN lineas victima ON victima.numero = llamada.destino
            JOIN reportes reporte ON reporte.victima = victima.numero AND reporte.estado = 'VALIDO'
            JOIN lineas spam ON spam.numero = reporte.numero_reportado AND spam.estado = 'FRAUDULENTA'
            JOIN lineas nuevo ON nuevo.numero = llamada.origen
            WHERE nuevo.numero = ?
            GROUP BY spam.numero
        """, (item["numero"],)).fetchall()]
        resultado.append(item)
    return resultado


def _sql_validar(conexion):
    ahora = int(time.time())
    with conexion:
        row = conexion.execute(
            "SELECT en_whitelist, bloqueo_hasta, cuarentena_hasta, llamadas_minuto "
            "FROM validacion_runtime WHERE numero = ?", (ORIGEN_VALIDACION,),
        ).fetchone()
        if row["en_whitelist"]:
            return "PERMITIR"
        if row["bloqueo_hasta"] and row["bloqueo_hasta"] > ahora:
            return "BLOQUEAR"
        if row["cuarentena_hasta"] and row["cuarentena_hasta"] > ahora:
            return "BLOQUEAR"
        nuevo_conteo = row["llamadas_minuto"] + 1
        conexion.execute("UPDATE validacion_runtime SET llamadas_minuto = ? WHERE numero = ?",
                         (nuevo_conteo, ORIGEN_VALIDACION))
    return "BLOQUEAR" if nuevo_conteo > trafico.LIMITE_LLAMADAS_MINUTO else "PERMITIR"


def _preparar_sql_validacion(conexion):
    conexion.execute("UPDATE validacion_runtime SET llamadas_minuto = 0 WHERE numero = ?",
                     (ORIGEN_VALIDACION,))
    conexion.commit()


def _preparar_redis_validacion():
    clave_rate = f"rate:{ORIGEN_VALIDACION}:{trafico._minuto_actual()}"
    redis_client.delete(
        f"whitelist:{ORIGEN_VALIDACION}", f"bloqueo:{ORIGEN_VALIDACION}",
        f"cuarentena:{ORIGEN_VALIDACION}", clave_rate,
    )


def _percentil(valores, percentil):
    ordenados = sorted(valores)
    posicion = (len(ordenados) - 1) * percentil / 100.0
    inferior = math.floor(posicion)
    superior = math.ceil(posicion)
    if inferior == superior:
        return ordenados[inferior]
    return ordenados[inferior] * (superior - posicion) + ordenados[superior] * (posicion - inferior)


def _medir(nombre, motor, funcion, antes, iteraciones, calentamiento):
    for _ in range(calentamiento):
        antes()
        funcion()
    muestras = []
    for _ in range(iteraciones):
        antes()
        inicio = time.perf_counter_ns()
        funcion()
        muestras.append((time.perf_counter_ns() - inicio) / 1_000_000.0)
    return {
        "consulta": nombre, "motor": motor, "iteraciones": iteraciones,
        "min_ms": min(muestras), "promedio_ms": statistics.mean(muestras),
        "p50_ms": statistics.median(muestras), "p95_ms": _percentil(muestras, 95),
        "max_ms": max(muestras),
    }


def _escribir_resultados(resultados, ruta):
    ruta.mkdir(parents=True, exist_ok=True)
    json_path = ruta / "resultados_benchmark.json"
    csv_path = ruta / "resultados_benchmark.csv"
    md_path = ruta / "RESULTADOS_BENCHMARK.md"
    json_path.write_text(json.dumps(resultados, indent=2, ensure_ascii=False), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as archivo:
        writer = csv.DictWriter(archivo, fieldnames=list(resultados["mediciones"][0]))
        writer.writeheader()
        writer.writerows(resultados["mediciones"])

    lineas = [
        "# Resultados del benchmark: SQL vs Neo4j + Redis", "",
        f"Fecha de ejecución: {resultados['fecha_ejecucion']}",
        f"Datos copiados desde Neo4j: {resultados['conteos']['cdrs']:,} CDRs, "
        f"{resultados['conteos']['lineas']:,} líneas y {resultados['conteos']['reportes']:,} reportes.",
        f"Iteraciones medidas por consulta: {resultados['iteraciones']} (warmup: {resultados['calentamiento']}).",
        "SQLite en memoria; carga de datos, warmup y limpieza del estado de RF-02 excluidos del tiempo.", "",
        "| Consulta | Motor | Mín (ms) | Promedio (ms) | p50 (ms) | p95 (ms) | Máx (ms) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for m in resultados["mediciones"]:
        lineas.append(
            f"| {m['consulta']} | {m['motor']} | {m['min_ms']:.3f} | {m['promedio_ms']:.3f} "
            f"| {m['p50_ms']:.3f} | {m['p95_ms']:.3f} | {m['max_ms']:.3f} |"
        )
    lineas += [
        "", "## Lectura técnica", "",
        "RF-02 compara el camino completo de validación Redis (incluido el incremento de rate limit) "
        "con una consulta/actualización SQLite equivalente. RF-21 mide el conjunto de tres rankings; "
        "RF-22 mide la detección de víctimas comunes. Los resultados son de esta ejecución y de este "
        "hardware; no deben generalizarse a otras configuraciones.", "",
        "SQLite in-memory elimina la latencia de red y favorece al motor relacional en estos ensayos; "
        "Neo4j + Redis refleja los viajes de red del despliegue. Para conclusiones de producción se "
        "deben repetir mediciones con versiones, hardware, concurrencia y configuración documentadas.", "",
    ]
    md_path.write_text("\n".join(lineas), encoding="utf-8")
    print(f"Resultados escritos en {json_path}, {csv_path} y {md_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iteraciones", type=int, default=ITERACIONES)
    parser.add_argument("--calentamiento", type=int, default=CALENTAMIENTO)
    parser.add_argument("--salida", type=Path, default=Path(__file__).parent)
    args = parser.parse_args()
    if args.iteraciones < 1 or args.calentamiento < 0:
        parser.error("--iteraciones debe ser positivo y --calentamiento no negativo")

    conexion = sqlite3.connect(":memory:")
    conexion.row_factory = sqlite3.Row
    try:
        conteos = _exportar_grafo(conexion)
        print("Snapshot cargado en SQLite:", conteos)
        mediciones = [
            _medir("RF-02 validar llamada", "Neo4j + Redis",
                   lambda: trafico.validar_llamada(ORIGEN_VALIDACION), _preparar_redis_validacion,
                   args.iteraciones, args.calentamiento),
            _medir("RF-02 validar llamada", "SQLite",
                   lambda: _sql_validar(conexion), lambda: _preparar_sql_validacion(conexion),
                   args.iteraciones, args.calentamiento),
            _medir("RF-21 infraestructura", "Neo4j",
                   analitica.reporte_infraestructura, lambda: None,
                   args.iteraciones, args.calentamiento),
            _medir("RF-21 infraestructura", "SQLite",
                   lambda: _sql_infraestructura(conexion), lambda: None,
                   args.iteraciones, args.calentamiento),
            _medir("RF-22 números rotativos", "Neo4j",
                   analitica.detectar_numeros_rotativos, lambda: None,
                   args.iteraciones, args.calentamiento),
            _medir("RF-22 números rotativos", "SQLite",
                   lambda: _sql_rotativos(conexion), lambda: None,
                   args.iteraciones, args.calentamiento),
        ]
        import datetime
        _escribir_resultados({
            "fecha_ejecucion": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "iteraciones": args.iteraciones, "calentamiento": args.calentamiento,
            "conteos": conteos, "mediciones": mediciones,
        }, args.salida)
        for medicion in mediciones:
            print(f"{medicion['consulta']} | {medicion['motor']}: "
                  f"p50={medicion['p50_ms']:.3f} ms, p95={medicion['p95_ms']:.3f} ms")
    finally:
        conexion.close()
        driver.close()


if __name__ == "__main__":
    main()