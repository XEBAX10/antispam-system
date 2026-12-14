"""
Motor de reputacion reactiva, reportes comunitarios y propagacion de sospecha
(RF-04, RF-05, RF-09, RF-10, RF-11, RF-12).
"""
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

import redis

from app.database import ejecutar, redis_client

log = logging.getLogger("reputacion")
ZONA = timezone(timedelta(hours=-5))  # hora Colombia (igual que el seed y cdr.py)

# Parametros ajustables por variable de entorno
VENTANA_DUPLICADO_REPORTE_HORAS = int(os.getenv("VENTANA_DUPLICADO_REPORTE_HORAS", "24"))
UMBRAL_SOSPECHOSA = float(os.getenv("UMBRAL_SOSPECHOSA", "40.0"))
UMBRAL_FRAUDULENTA = float(os.getenv("UMBRAL_FRAUDULENTA", "70.0"))
TTL_BLOQUEO = int(os.getenv("TTL_BLOQUEO", "86400"))  # 24 h
INCREMENTO_PROPAGACION = float(os.getenv("INCREMENTO_PROPAGACION", "15.0"))
UMBRAL_ULTRACORTAS = int(os.getenv("UMBRAL_ULTRACORTAS", "10"))

PESOS_CATEGORIA = {
    "FRAUDE_SUPLANTACION": 25.0,
    "ROBOCALL_MUDA": 20.0,
    "TELEMARKETING_NO_AUTORIZADO": 15.0,
    "COBRANZA": 12.0,
}

CYPHER_ES_DUPLICADO = """
MATCH ()-[r:REPORTO {estado: 'VALIDO'}]->(rep:Linea {numero: $numero_reportado})
WHERE r.reportante_usuario_id = $usuario_id
  AND r.fecha_reporte >= $desde
RETURN r.reporte_id AS reporte_id
LIMIT 1
"""

CYPHER_GUARDAR_REPORTE = """
MERGE (v:Linea {numero: $victima})
  ON CREATE SET v.estado = 'LEGITIMA', v.spam_score = 0.0, v.pais = 'CO',
                v.fecha_registro = $fecha, v.ultima_actualizacion = $fecha
MERGE (rep:Linea {numero: $numero_reportado})
  ON CREATE SET rep.estado = 'LEGITIMA', rep.spam_score = 0.0, rep.pais = 'CO',
                rep.fecha_registro = $fecha, rep.ultima_actualizacion = $fecha
WITH v, rep
OPTIONAL MATCH (pv:Prefijo {codigo: left(v.numero, 5)})
OPTIONAL MATCH (pr:Prefijo {codigo: left(rep.numero, 5)})
FOREACH (_ IN CASE WHEN pv IS NULL THEN [] ELSE [1] END |
    MERGE (v)-[:PERTENECE_A_PREFIJO]->(pv))
FOREACH (_ IN CASE WHEN pr IS NULL THEN [] ELSE [1] END |
    MERGE (rep)-[:PERTENECE_A_PREFIJO]->(pr))
CREATE (v)-[r:REPORTO {
    reporte_id: $reporte_id,
    reportante_usuario_id: $usuario_id,
    categoria: $categoria,
    comentario: $comentario,
    fecha_reporte: $fecha,
    estado: 'VALIDO'
}]->(rep)
RETURN r.reporte_id AS reporte_id,
       r.reportante_usuario_id AS reportante_usuario_id,
       r.categoria AS categoria,
       r.comentario AS comentario,
       r.fecha_reporte AS fecha_reporte,
       r.estado AS estado
"""

CYPHER_OBTENER_CONTEXTO_LINEA = """
OPTIONAL MATCH (l:Linea {numero: $numero})
OPTIONAL MATCH ()-[r:REPORTO {estado: 'VALIDO'}]->(l)
WITH l, r.categoria AS categoria, count(r) AS total
WITH l,
     collect(CASE WHEN categoria IS NULL THEN NULL ELSE {categoria: categoria, total: total} END) AS conteos_raw
OPTIONAL MATCH (l)-[:SALE_POR]->(t:Troncal)
OPTIONAL MATCH (l)-[:PERTENECE_A_PREFIJO]->(p:Prefijo)
RETURN l.spam_score AS score_previo,
       l.estado AS estado_previo,
       l.categoria_predominante AS categoria_previa,
       [c IN conteos_raw WHERE c IS NOT NULL] AS conteos,
       min(t.nivel_confianza) AS min_confianza_troncal,
       min(p.nivel_confianza) AS min_confianza_prefijo
"""

CYPHER_ACTUALIZAR_LINEA = """
MERGE (l:Linea {numero: $numero})
  ON CREATE SET l.pais = 'CO', l.fecha_registro = $ahora
SET l.spam_score = $score,
    l.estado = $estado,
    l.categoria_predominante = $categoria,
    l.ultima_actualizacion = $ahora
WITH l
OPTIONAL MATCH (p:Prefijo {codigo: left(l.numero, 5)})
FOREACH (_ IN CASE WHEN p IS NULL THEN [] ELSE [1] END |
    MERGE (l)-[:PERTENECE_A_PREFIJO]->(p))
RETURN l.numero AS numero
"""

CYPHER_PROPAGAR_SOSPECHA = """
MATCH (origen:Linea {numero: $numero})
OPTIONAL MATCH (origen)-[:PERTENECE_A_PREFIJO]->(p:Prefijo)
FOREACH (_ IN CASE WHEN p IS NOT NULL AND p.estado = 'ACTIVO' THEN [1] ELSE [] END |
    SET p.estado = 'MONITOREADO')
WITH origen
OPTIONAL MATCH (origen)-[:PERTENECE_A_PREFIJO]->(p2:Prefijo)<-[:PERTENECE_A_PREFIJO]-(vecino_p:Linea)
WHERE vecino_p.numero <> $numero AND vecino_p.estado <> 'FRAUDULENTA' AND NOT vecino_p.numero IN $whitelist
OPTIONAL MATCH (origen)-[:MIEMBRO_DE]->(c:Campana)<-[:MIEMBRO_DE]-(vecino_c:Linea)
WHERE vecino_c.numero <> $numero AND vecino_c.estado <> 'FRAUDULENTA' AND NOT vecino_c.numero IN $whitelist
WITH collect(DISTINCT vecino_p) + collect(DISTINCT vecino_c) AS vecinos_raw,
     collect(DISTINCT p2.codigo) AS prefijos,
     collect(DISTINCT c.campana_id) AS campanas
UNWIND (CASE WHEN size(vecinos_raw) = 0 THEN [NULL] ELSE vecinos_raw END) AS v
WITH DISTINCT v, prefijos, campanas
FOREACH (_ IN CASE WHEN v IS NULL THEN [] ELSE [1] END |
    SET v.spam_score = round(
            CASE
                WHEN coalesce(v.spam_score, 0.0) + $incremento > $tope_sospecha THEN $tope_sospecha
                ELSE coalesce(v.spam_score, 0.0) + $incremento
            END * 10.0
        ) / 10.0,
        v.estado = 'SOSPECHOSA',
        v.ultima_actualizacion = $ahora)
RETURN count(v) AS lineas_afectadas,
       [x IN prefijos WHERE x IS NOT NULL] AS prefijos,
       [x IN campanas WHERE x IS NOT NULL] AS campanas
"""

CYPHER_LISTAR_REPORTES = """
MATCH (v:Linea)-[r:REPORTO {estado: 'VALIDO'}]->(rep:Linea {numero: $numero})
RETURN r.reporte_id AS reporte_id,
       v.numero AS victima,
       rep.numero AS numero_reportado,
       r.reportante_usuario_id AS reportante_usuario_id,
       r.categoria AS categoria,
       r.comentario AS comentario,
       r.fecha_reporte AS fecha_reporte,
       r.estado AS estado
ORDER BY r.fecha_reporte DESC
"""

CYPHER_OBTENER_REPUTACION = """
MATCH (l:Linea {numero: $numero})
OPTIONAL MATCH ()-[r:REPORTO {estado: 'VALIDO'}]->(l)
RETURN l.numero AS numero,
       l.estado AS estado,
       l.spam_score AS spam_score,
       l.categoria_predominante AS categoria_predominante,
       l.ultima_actualizacion AS ultima_actualizacion,
       count(r) AS total_reportes
"""


def _sanitizar_log(valor: str) -> str:
    return str(valor).replace("\r", "").replace("\n", "")


def _en_whitelist(numero: str) -> bool:
    try:
        return bool(redis_client.exists(f"whitelist:{numero}"))
    except redis.RedisError:
        log.exception("Redis no disponible consultando whitelist de %s", _sanitizar_log(numero))
        return False


def _leer_whitelist() -> list[str]:
    try:
        return [clave.split(":", 1)[1] for clave in redis_client.scan_iter("whitelist:*", count=500)]
    except redis.RedisError:
        log.exception("Redis no disponible consultando lista whitelist para propagacion")
        return []


def _leer_ultracortas(numero: str) -> int:
    try:
        valor = redis_client.get(f"ultracortas:{numero}")
        return int(valor) if valor is not None else 0
    except (redis.RedisError, ValueError):
        log.exception("No se pudo leer ultracortas de %s", _sanitizar_log(numero))
        return 0


def _elegir_categoria_predominante(
    conteos: list[dict],
    categoria_previa: str | None,
    motivo: str,
) -> str | None:
    if conteos:
        mejor = max(
            conteos,
            key=lambda item: (item["total"], PESOS_CATEGORIA.get(item["categoria"], 0.0)),
        )
        return mejor["categoria"]
    if categoria_previa:
        return categoria_previa
    if motivo == "RAFAGA":
        return "ROBOCALL_MUDA"
    return None


def es_reporte_duplicado(usuario_id: str, numero_reportado: str) -> bool:
    """RF-05: verifica si el mismo usuario ya reporto ese numero dentro de la ventana."""
    desde = datetime.now(ZONA) - timedelta(hours=VENTANA_DUPLICADO_REPORTE_HORAS)
    filas = ejecutar(
        CYPHER_ES_DUPLICADO,
        {
            "usuario_id": usuario_id,
            "numero_reportado": numero_reportado,
            "desde": desde,
        },
    )
    return bool(filas)


def guardar_reporte(
    victima: str,
    numero_reportado: str,
    usuario_id: str,
    categoria: str,
    comentario: str,
) -> dict:
    """RF-04: crea la relacion (:Linea)-[:REPORTO]->(:Linea) en Neo4j."""
    reporte_id = f"REP-{uuid.uuid4().hex[:12].upper()}"
    fecha = datetime.now(ZONA)
    filas = ejecutar(
        CYPHER_GUARDAR_REPORTE,
        {
            "victima": victima,
            "numero_reportado": numero_reportado,
            "usuario_id": usuario_id,
            "categoria": categoria,
            "comentario": comentario,
            "reporte_id": reporte_id,
            "fecha": fecha,
        },
    )
    registro = filas[0]
    return {
        "reporte_id": registro["reporte_id"],
        "victima": victima,
        "numero_reportado": numero_reportado,
        "reportante_usuario_id": registro["reportante_usuario_id"],
        "categoria": registro["categoria"],
        "comentario": registro["comentario"],
        "fecha_reporte": registro["fecha_reporte"],
        "estado": registro["estado"],
    }


def inyectar_bloqueo_redis(numero: str, score: float, categoria: str, motivo: str) -> bool:
    """RF-11: guarda bloqueo:{numero} con TTL y actualiza el Sorted Set idx:bloqueos."""
    ahora_epoch = int(time.time())
    expira_epoch = ahora_epoch + TTL_BLOQUEO
    try:
        pipe = redis_client.pipeline()
        pipe.hset(
            f"bloqueo:{numero}",
            mapping={
                "motivo": motivo,
                "score": str(score),
                "categoria": categoria or "SPAM",
            },
        )
        pipe.expire(f"bloqueo:{numero}", TTL_BLOQUEO)
        pipe.zremrangebyscore("idx:bloqueos", "-inf", ahora_epoch)
        pipe.zadd("idx:bloqueos", {numero: expira_epoch})
        pipe.execute()
        return True
    except redis.RedisError:
        log.exception("Redis no disponible al inyectar bloqueo de %s", _sanitizar_log(numero))
        return False


def propagar_sospecha(numero: str, score: float, categoria: str) -> dict:
    """RF-12: propaga sospecha a lineas vecinas por Prefijo o Campana y publica alerta."""
    ahora = datetime.now(ZONA)
    tope_sospecha = max(UMBRAL_SOSPECHOSA, UMBRAL_FRAUDULENTA - 1.0)
    filas = ejecutar(
        CYPHER_PROPAGAR_SOSPECHA,
        {
            "numero": numero,
            "incremento": INCREMENTO_PROPAGACION,
            "tope_sospecha": tope_sospecha,
            "ahora": ahora,
            "whitelist": _leer_whitelist(),
        },
    )
    resultado = filas[0] if filas else {"lineas_afectadas": 0, "prefijos": [], "campanas": []}
    resumen = {
        "lineas_afectadas": resultado.get("lineas_afectadas", 0),
        "prefijos": resultado.get("prefijos", []),
        "campanas": resultado.get("campanas", []),
    }

    evento = {
        "numero_origen": numero,
        "spam_score": score,
        "categoria": categoria,
        "lineas_afectadas": resumen["lineas_afectadas"],
        "prefijos": resumen["prefijos"],
        "campanas": resumen["campanas"],
        "fecha": ahora.isoformat(),
    }
    try:
        redis_client.publish("alertas:propagacion", json.dumps(evento))
    except redis.RedisError:
        log.exception("No se pudo publicar alerta de propagacion para %s", _sanitizar_log(numero))

    return resumen


def _calcular_score(
    score_previo: float,
    conteos: list[dict],
    ultracortas: int,
    motivo: str,
    min_troncal: float | None,
    min_prefijo: float | None,
) -> float:
    puntos_reportes = sum(
        item["total"] * PESOS_CATEGORIA.get(item["categoria"], 15.0) for item in conteos
    )
    puntos_rafaga = max(
        35.0 if motivo == "RAFAGA" else 0.0,
        min(ultracortas * 3.5, 45.0),
    )

    puntos_infra = 0.0
    if puntos_reportes > 0 or puntos_rafaga > 0:
        if min_troncal is not None and min_troncal < 50.0:
            puntos_infra += 10.0
        if min_prefijo is not None and min_prefijo < 50.0:
            puntos_infra += 5.0

    return min(
        100.0,
        round(max(score_previo, puntos_reportes + puntos_rafaga + puntos_infra), 1),
    )


def _determinar_estado(nuevo_score: float, estado_previo: str, en_whitelist: bool) -> str:
    if en_whitelist:
        return "LEGITIMA" if estado_previo == "FRAUDULENTA" else estado_previo
    if nuevo_score >= UMBRAL_FRAUDULENTA:
        return "FRAUDULENTA"
    if nuevo_score >= UMBRAL_SOSPECHOSA:
        return "SOSPECHOSA"
    return "LEGITIMA"


def _aplicar_acciones_fraudulenta(
    numero: str,
    score: float,
    categoria: str | None,
    motivo: str,
) -> tuple[bool, int | None, int]:
    categoria_efectiva = categoria or "SPAM"
    bloqueado = inyectar_bloqueo_redis(numero, score, categoria_efectiva, motivo)
    ttl_bloqueo = TTL_BLOQUEO if bloqueado else None
    propagacion = propagar_sospecha(numero, score, categoria_efectiva)
    return bloqueado, ttl_bloqueo, propagacion["lineas_afectadas"]


def recalcular_score(numero: str, motivo: str = "RAFAGA") -> dict:
    """
    RF-09 / RF-10 / RF-11 / RF-12: recalcula el Spam Score tras reportes o rafagas.
    Contrato compartido con P2 (app/services/trafico.py).
    """
    en_whitelist = _en_whitelist(numero)
    ultracortas = _leer_ultracortas(numero)

    filas = ejecutar(CYPHER_OBTENER_CONTEXTO_LINEA, {"numero": numero})
    ctx = filas[0] if filas else {}

    score_previo = float(ctx.get("score_previo") or 0.0)
    estado_previo = ctx.get("estado_previo") or "LEGITIMA"
    categoria_previa = ctx.get("categoria_previa")
    conteos = ctx.get("conteos") or []

    nuevo_score = _calcular_score(
        score_previo,
        conteos,
        ultracortas,
        motivo,
        ctx.get("min_confianza_troncal"),
        ctx.get("min_confianza_prefijo"),
    )
    categoria_predominante = _elegir_categoria_predominante(conteos, categoria_previa, motivo)
    nuevo_estado = _determinar_estado(nuevo_score, estado_previo, en_whitelist)

    ejecutar(
        CYPHER_ACTUALIZAR_LINEA,
        {
            "numero": numero,
            "score": nuevo_score,
            "estado": nuevo_estado,
            "categoria": categoria_predominante,
            "ahora": datetime.now(ZONA),
        },
    )

    bloqueado = False
    ttl_bloqueo = None
    lineas_propagadas = 0
    if not en_whitelist and nuevo_estado == "FRAUDULENTA":
        bloqueado, ttl_bloqueo, lineas_propagadas = _aplicar_acciones_fraudulenta(
            numero,
            nuevo_score,
            categoria_predominante,
            motivo,
        )

    return {
        "numero": numero,
        "spam_score": nuevo_score,
        "estado": nuevo_estado,
        "categoria_predominante": categoria_predominante,
        "en_whitelist": en_whitelist,
        "bloqueado_en_redis": bloqueado,
        "ttl_bloqueo": ttl_bloqueo,
        "lineas_propagadas": lineas_propagadas,
    }


def obtener_reportes(numero: str) -> list[dict]:
    """Lista los reportes validos recibidos por una linea."""
    return ejecutar(CYPHER_LISTAR_REPORTES, {"numero": numero})


def obtener_reputacion(numero: str) -> dict | None:
    """Consulta la reputacion de una linea en Neo4j y el TTL de bloqueo activo en Redis."""
    filas = ejecutar(CYPHER_OBTENER_REPUTACION, {"numero": numero})
    if not filas:
        return None

    linea = filas[0]
    ttl_bloqueo = None
    bloqueado_en_redis = False
    try:
        ttl = redis_client.ttl(f"bloqueo:{numero}")
        if ttl != -2:
            bloqueado_en_redis = True
            ttl_bloqueo = ttl if ttl >= 0 else None
    except redis.RedisError:
        log.exception("Redis no disponible consultando bloqueo de %s", _sanitizar_log(numero))

    return {
        **linea,
        "bloqueado_en_redis": bloqueado_en_redis,
        "ttl_bloqueo": ttl_bloqueo,
    }
