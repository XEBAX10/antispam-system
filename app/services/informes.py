"""
Reportes operativos (RF-18, RF-19, RF-20).

  RF-18 -> lineas bloqueadas / en cuarentena / con score critico + TTL restante (Redis + Neo4j)
  RF-19 -> impacto: llamadas maliciosas interceptadas vs contestadas y tiempo perdido
  RF-20 -> actividad por rango de fechas: Robocall vs SPAM humano
"""
import logging
import os
import time
from datetime import date, datetime, time as hora, timedelta, timezone

import redis

from app.database import ejecutar, redis_client

log = logging.getLogger("informes")
ZONA = timezone(timedelta(hours=-5))  # hora Colombia (igual que el seed)

UMBRAL_CRITICO = float(os.getenv("UMBRAL_FRAUDULENTA", "70.0"))  # mismo umbral de P3
MAX_DIAS_RANGO = 366

# Una llamada es maliciosa si se clasifico como ROBOCALL o SPAM (mismo criterio que RF-20)
FILTRO_MALICIOSA = "r.tipo_llamada IN ['ROBOCALL', 'SPAM']"


# ------------------------------------------------------------------
# Utilidades
# ------------------------------------------------------------------
def formatear_segundos(segundos) -> str | None:
    """86399 -> '23h 59m 59s'."""
    if segundos is None or segundos < 0:
        return None
    horas, resto = divmod(int(segundos), 3600)
    minutos, seg = divmod(resto, 60)
    return f"{horas}h {minutos}m {seg}s"


def porcentaje(parte, total) -> float:
    return round(parte * 100.0 / total, 2) if total else 0.0


def a_fecha_hora(dia: date) -> datetime:
    """Convierte una fecha (2026-12-01) en datetime a las 00:00 hora Colombia."""
    return datetime.combine(dia, hora.min, tzinfo=ZONA)


# ------------------------------------------------------------------
# RF-18: cuarentena y reputacion
# ------------------------------------------------------------------
CYPHER_LINEAS_POR_NUMERO = """
MATCH (l:Linea) WHERE l.numero IN $numeros
WITH l, COUNT { ()-[:REPORTO {estado: 'VALIDO'}]->(l) } AS total_reportes
OPTIONAL MATCH (l)-[:MIEMBRO_DE]->(c:Campana)
RETURN l.numero AS numero, l.estado AS estado, l.spam_score AS spam_score,
       l.categoria_predominante AS categoria_predominante,
       collect(c.campana_id) AS campanas, total_reportes
"""

CYPHER_LINEAS_CRITICAS = """
MATCH (l:Linea) WHERE l.spam_score >= $umbral
WITH l ORDER BY l.spam_score DESC LIMIT $limite
WITH l, COUNT { ()-[:REPORTO {estado: 'VALIDO'}]->(l) } AS total_reportes
OPTIONAL MATCH (l)-[:MIEMBRO_DE]->(c:Campana)
RETURN l.numero AS numero, l.estado AS estado, l.spam_score AS spam_score,
       l.categoria_predominante AS categoria_predominante,
       collect(c.campana_id) AS campanas, total_reportes
"""


def _numeros_sancionados_en_redis() -> tuple[list, list, bool]:
    """
    Devuelve (bloqueados, en_cuarentena, redis_ok).
    - Bloqueados: del Sorted Set idx:bloqueos (antes se limpian los vencidos con ZREMRANGEBYSCORE).
    - Cuarentena: SCAN (no KEYS, para no bloquear el servidor).
    """
    try:
        ahora = int(time.time())
        redis_client.zremrangebyscore("idx:bloqueos", "-inf", ahora)
        bloqueados = redis_client.zrange("idx:bloqueos", 0, -1)
        cuarentena = [clave.split(":", 1)[1] for clave in redis_client.scan_iter("cuarentena:*", count=500)]
        return bloqueados, cuarentena, True
    except redis.RedisError:
        log.error("Redis no disponible en el reporte de cuarentena")
        return [], [], False


def _ttls(numeros: list) -> dict:
    """TTL de bloqueo:{n} y cuarentena:{n} de todos los numeros en un solo viaje (pipeline)."""
    if not numeros:
        return {}
    try:
        pipe = redis_client.pipeline(transaction=False)
        for n in numeros:
            pipe.ttl(f"bloqueo:{n}")
            pipe.ttl(f"cuarentena:{n}")
        valores = pipe.execute()
    except redis.RedisError:
        return {}
    resultado = {}
    for i, n in enumerate(numeros):
        resultado[n] = {"bloqueo": valores[i * 2], "cuarentena": valores[i * 2 + 1]}
    return resultado


def _cargar_lineas_cuarentena(numeros_redis: list, limite: int) -> dict:
    """Obtiene de Neo4j las lineas sancionadas en Redis y las de score critico."""
    lineas = {}
    if numeros_redis:
        for fila in ejecutar(CYPHER_LINEAS_POR_NUMERO, {"numeros": numeros_redis}):
            lineas[fila["numero"]] = fila
    for fila in ejecutar(CYPHER_LINEAS_CRITICAS, {"umbral": UMBRAL_CRITICO, "limite": limite}):
        lineas[fila["numero"]] = fila
    for n in numeros_redis:
        if n not in lineas:
            lineas[n] = {"numero": n, "estado": None, "spam_score": None,
                         "categoria_predominante": None, "campanas": [], "total_reportes": 0}
    return lineas


def _construir_linea_cuarentena(fila: dict, ttl_info: dict) -> dict:
    ttl_bloqueo = ttl_info.get("bloqueo", -2)
    ttl_cuarentena = ttl_info.get("cuarentena", -2)
    return {
        **fila,
        "bloqueado": ttl_bloqueo != -2,
        "ttl_bloqueo_seg": ttl_bloqueo if ttl_bloqueo >= 0 else None,
        "tiempo_restante_bloqueo": formatear_segundos(ttl_bloqueo),
        "en_cuarentena": ttl_cuarentena != -2,
        "ttl_cuarentena_seg": ttl_cuarentena if ttl_cuarentena >= 0 else None,
        "tiempo_restante_cuarentena": formatear_segundos(ttl_cuarentena),
    }


def reporte_cuarentena_reputacion(limite: int = 100) -> dict:
    bloqueados, cuarentena, redis_ok = _numeros_sancionados_en_redis()
    numeros_redis = list(dict.fromkeys(bloqueados + cuarentena))  # sin repetidos
    lineas = _cargar_lineas_cuarentena(numeros_redis, limite)
    ttls = _ttls(list(lineas.keys())) if redis_ok else {}

    resultado = [_construir_linea_cuarentena(fila, ttls.get(n, {})) for n, fila in lineas.items()]
    resultado.sort(key=lambda x: (not (x["bloqueado"] or x["en_cuarentena"]), -(x["spam_score"] or 0)))
    resultado = resultado[:limite]

    por_categoria = {}
    for linea in resultado:
        categoria = linea["categoria_predominante"] or "SIN_CATEGORIA"
        por_categoria[categoria] = por_categoria.get(categoria, 0) + 1

    return {
        "resumen": {
            "total_lineas": len(resultado),
            "bloqueadas_en_redis": sum(1 for x in resultado if x["bloqueado"]),
            "en_cuarentena": sum(1 for x in resultado if x["en_cuarentena"]),
            "score_critico": sum(1 for x in resultado if (x["spam_score"] or 0) >= UMBRAL_CRITICO),
            "umbral_critico": UMBRAL_CRITICO,
            "por_categoria": por_categoria,
            "redis_disponible": redis_ok,
        },
        "lineas": resultado,
    }


# ------------------------------------------------------------------
# RF-19: impacto y tiempo perdido
# ------------------------------------------------------------------
CYPHER_IMPACTO = f"""
MATCH (o:Linea)-[r:LLAMO]->()
WHERE {FILTRO_MALICIOSA}
  AND ($desde IS NULL OR r.fecha_hora >= $desde)
  AND ($hasta IS NULL OR r.fecha_hora < $hasta)
WITH coalesce(o.categoria_predominante, 'SIN_CATEGORIA') AS categoria, r
RETURN categoria,
       count(r) AS total,
       sum(CASE WHEN r.resultado_validacion = 'BLOQUEADO' THEN 1 ELSE 0 END) AS interceptadas,
       sum(CASE WHEN r.resultado_validacion <> 'BLOQUEADO' AND r.estado_contestacion = 'CONTESTADA' THEN 1 ELSE 0 END) AS contestadas,
       sum(CASE WHEN r.resultado_validacion <> 'BLOQUEADO' AND r.estado_contestacion = 'CONTESTADA' THEN r.duracion_segundos ELSE 0 END) AS segundos_perdidos
ORDER BY total DESC
"""


def _fila_impacto(categoria, total, interceptadas, contestadas, segundos) -> dict:
    return {
        "categoria": categoria,
        "llamadas_maliciosas": total,
        "interceptadas": interceptadas,
        "contestadas": contestadas,
        "no_contestadas": total - interceptadas - contestadas,
        "tiempo_perdido_seg": segundos,
        "tiempo_perdido_horas": round(segundos / 3600, 2),
        "tasa_efectividad_bloqueo": porcentaje(interceptadas, total),
    }


def reporte_impacto(desde: date | None = None, hasta: date | None = None) -> dict:
    filas = ejecutar(CYPHER_IMPACTO, {
        "desde": a_fecha_hora(desde) if desde else None,
        "hasta": a_fecha_hora(hasta + timedelta(days=1)) if hasta else None,  # hasta incluido
    })

    por_categoria = [
        _fila_impacto(f["categoria"], f["total"], f["interceptadas"], f["contestadas"], f["segundos_perdidos"])
        for f in filas
    ]
    total = _fila_impacto(
        "TOTAL",
        sum(f["total"] for f in filas),
        sum(f["interceptadas"] for f in filas),
        sum(f["contestadas"] for f in filas),
        sum(f["segundos_perdidos"] for f in filas),
    )
    total.pop("categoria")
    return {
        "desde": desde.isoformat() if desde else None,
        "hasta": hasta.isoformat() if hasta else None,
        "total": total,
        "por_categoria": por_categoria,
    }


# ------------------------------------------------------------------
# RF-20: actividad por rango de fechas (Robocall vs SPAM humano)
# ------------------------------------------------------------------
CYPHER_LLAMADAS_POR_DIA = """
MATCH ()-[r:LLAMO]->()
WHERE r.fecha_hora >= $desde AND r.fecha_hora < $hasta
  AND r.tipo_llamada IN ['ROBOCALL', 'SPAM']
RETURN toString(date(datetime({datetime: r.fecha_hora, timezone: '-05:00'}))) AS dia,
       sum(CASE WHEN r.tipo_llamada = 'ROBOCALL' THEN 1 ELSE 0 END) AS robocall,
       sum(CASE WHEN r.tipo_llamada = 'SPAM' THEN 1 ELSE 0 END) AS spam_humano,
       sum(CASE WHEN r.resultado_validacion = 'BLOQUEADO' THEN 1 ELSE 0 END) AS bloqueadas
"""

CYPHER_REPORTES_POR_DIA = """
MATCH ()-[r:REPORTO {estado: 'VALIDO'}]->()
WHERE r.fecha_reporte >= $desde AND r.fecha_reporte < $hasta
RETURN toString(date(datetime({datetime: r.fecha_reporte, timezone: '-05:00'}))) AS dia,
       sum(CASE WHEN r.categoria = 'ROBOCALL_MUDA' THEN 1 ELSE 0 END) AS reportes_robocall,
       sum(CASE WHEN r.categoria <> 'ROBOCALL_MUDA' THEN 1 ELSE 0 END) AS reportes_spam_humano
"""

CYPHER_TOP_ATACANTES = """
MATCH (o:Linea)-[r:LLAMO]->()
WHERE r.fecha_hora >= $desde AND r.fecha_hora < $hasta
  AND r.tipo_llamada IN ['ROBOCALL', 'SPAM']
RETURN o.numero AS numero, o.estado AS estado,
       o.categoria_predominante AS categoria_predominante,
       count(r) AS llamadas,
       count(DISTINCT endNode(r)) AS victimas
ORDER BY llamadas DESC
LIMIT 10
"""


def reporte_por_rango(desde: date, hasta: date) -> dict:
    params = {"desde": a_fecha_hora(desde), "hasta": a_fecha_hora(hasta + timedelta(days=1))}
    llamadas = {f["dia"]: f for f in ejecutar(CYPHER_LLAMADAS_POR_DIA, params)}
    reportes = {f["dia"]: f for f in ejecutar(CYPHER_REPORTES_POR_DIA, params)}
    top = ejecutar(CYPHER_TOP_ATACANTES, params)

    # Una fila por cada dia del rango (los dias sin ataques quedan en 0)
    historial = []
    dia = desde
    while dia <= hasta:
        clave = dia.isoformat()
        ll = llamadas.get(clave, {})
        rp = reportes.get(clave, {})
        historial.append({
            "dia": clave,
            "robocall": ll.get("robocall", 0),
            "spam_humano": ll.get("spam_humano", 0),
            "bloqueadas": ll.get("bloqueadas", 0),
            "reportes_robocall": rp.get("reportes_robocall", 0),
            "reportes_spam_humano": rp.get("reportes_spam_humano", 0),
        })
        dia += timedelta(days=1)

    total_robocall = sum(d["robocall"] for d in historial)
    total_humano = sum(d["spam_humano"] for d in historial)
    total = total_robocall + total_humano
    return {
        "desde": desde.isoformat(),
        "hasta": hasta.isoformat(),
        "resumen": {
            "total_ataques": total,
            "robocall": total_robocall,
            "spam_humano": total_humano,
            "porcentaje_robocall": porcentaje(total_robocall, total),
            "porcentaje_spam_humano": porcentaje(total_humano, total),
            "bloqueadas": sum(d["bloqueadas"] for d in historial),
            "reportes_robocall": sum(d["reportes_robocall"] for d in historial),
            "reportes_spam_humano": sum(d["reportes_spam_humano"] for d in historial),
        },
        "historial_diario": historial,
        "top_atacantes": top,
    }
