"""
Apelaciones y whitelist (RF-13, RF-14).

Flujo:
  1. Un usuario radica una apelacion sobre una linea sancionada (estado PENDIENTE).
  2. Un administrador la resuelve:
     - APROBADA  -> se borran las sanciones en Redis, se agrega whitelist:{numero},
                    se restaura el score en Neo4j y queda la auditoria.
     - RECHAZADA -> solo se guarda la auditoria; la sancion sigue igual.
"""
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import redis

from app.database import ejecutar, redis_client

log = logging.getLogger("apelaciones")
ZONA = timezone(timedelta(hours=-5))  # hora Colombia (igual que el seed)

# 0 = la whitelist no vence (la especificacion dice TTL "Opcional")
TTL_WHITELIST = int(os.getenv("TTL_WHITELIST", "0"))

ESTADOS_SANCIONADOS = ["FRAUDULENTA", "SOSPECHOSA"]

CYPHER_CONTEXTO = """
OPTIONAL MATCH (l:Linea {numero: $numero})
OPTIONAL MATCH (u:Usuario {usuario_id: $usuario_id})
OPTIONAL MATCH (a:Apelacion {estado: 'PENDIENTE'})-[:APELA]->(l)
RETURN l IS NOT NULL AS existe_linea,
       l.estado AS estado_linea,
       l.spam_score AS spam_score,
       u IS NOT NULL AS existe_usuario,
       count(a) AS pendientes
"""

CYPHER_CREAR = """
MATCH (l:Linea {numero: $numero})
MATCH (u:Usuario {usuario_id: $usuario_id})
CREATE (a:Apelacion {
    apelacion_id: $apelacion_id,
    motivo: $motivo,
    evidencia_url: $evidencia_url,
    evidencia_descripcion: $evidencia_descripcion,
    estado: 'PENDIENTE',
    fecha_solicitud: $fecha,
    estado_linea_al_apelar: l.estado,
    score_al_apelar: l.spam_score
})
CREATE (a)-[:APELA]->(l)
CREATE (a)-[:SOLICITADA_POR]->(u)
RETURN a {.*} AS apelacion, l.numero AS numero, u.usuario_id AS usuario_id
"""

CYPHER_OBTENER = """
MATCH (a:Apelacion {apelacion_id: $apelacion_id})
OPTIONAL MATCH (a)-[:APELA]->(l:Linea)
OPTIONAL MATCH (a)-[:SOLICITADA_POR]->(u:Usuario)
RETURN a {.*} AS apelacion, l.numero AS numero, u.usuario_id AS usuario_id
"""

CYPHER_LISTAR = """
MATCH (a:Apelacion)
WHERE $estado IS NULL OR a.estado = $estado
OPTIONAL MATCH (a)-[:APELA]->(l:Linea)
OPTIONAL MATCH (a)-[:SOLICITADA_POR]->(u:Usuario)
RETURN a {.*} AS apelacion, l.numero AS numero, u.usuario_id AS usuario_id
ORDER BY a.fecha_solicitud DESC
"""

# Aprobar: auditoria + restaurar la linea + descartar los reportes que la sancionaron
CYPHER_APROBAR = """
MATCH (a:Apelacion {apelacion_id: $apelacion_id, estado: 'PENDIENTE'})-[:APELA]->(l:Linea)
WITH a, l, properties(l) AS linea_anterior
OPTIONAL MATCH ()-[reporte_anterior:REPORTO]->(l)
WITH a, l, linea_anterior,
     collect(CASE WHEN reporte_anterior IS NULL THEN null ELSE {
         reporte_id: reporte_anterior.reporte_id,
         estado: reporte_anterior.estado
     } END) AS reportes_previos
OPTIONAL MATCH (l)-[:MIEMBRO_DE]->(campana_anterior:Campana)
WITH a, l, linea_anterior, reportes_previos,
     collect(campana_anterior.campana_id) AS campanas_previas
SET a.estado = 'APROBADA',
    a.responsable_id = $responsable_id,
    a.justificacion_resolucion = $justificacion,
    a.fecha_resolucion = $fecha,
    l.spam_score = 0.0,
    l.estado = 'LEGITIMA',
    l.categoria_predominante = NULL,
    l.ultima_actualizacion = $fecha
WITH a, l, linea_anterior, reportes_previos, campanas_previas
OPTIONAL MATCH (a)-[:SOLICITADA_POR]->(u:Usuario)
WITH a, l, linea_anterior, reportes_previos, campanas_previas,
     u.usuario_id AS usuario_id
OPTIONAL MATCH ()-[r:REPORTO {estado: 'VALIDO'}]->(l)
WITH a, l, linea_anterior, reportes_previos, campanas_previas,
     usuario_id, collect(r) AS reportes
FOREACH (r IN reportes | SET r.estado = 'DESCARTADO')
WITH a, l, linea_anterior, reportes_previos, campanas_previas,
     usuario_id, size(reportes) AS reportes_descartados
OPTIONAL MATCH (l)-[m:MIEMBRO_DE]->(:Campana)
WITH a, l, linea_anterior, reportes_previos, campanas_previas,
     usuario_id, reportes_descartados, collect(m) AS membresias, count(m) AS campanas_retiradas
FOREACH (m IN membresias | DELETE m)
RETURN a {.*} AS apelacion, l.numero AS numero, usuario_id,
       reportes_descartados, campanas_retiradas,
       linea_anterior, reportes_previos, campanas_previas
"""

CYPHER_REVERTIR_APROBACION = """
MATCH (a:Apelacion {apelacion_id: $apelacion_id, estado: 'APROBADA'})-[:APELA]->(l:Linea)
SET a.estado = 'PENDIENTE',
    a.responsable_id = NULL,
    a.justificacion_resolucion = NULL,
    a.fecha_resolucion = NULL
SET l = $linea_anterior
WITH a, l
UNWIND CASE WHEN size($reportes_previos) = 0 THEN [null] ELSE $reportes_previos END AS previo
OPTIONAL MATCH ()-[r:REPORTO {reporte_id: previo.reporte_id}]->(l)
FOREACH (_ IN CASE WHEN r IS NULL THEN [] ELSE [1] END |
    SET r.estado = previo.estado)
WITH DISTINCT a, l
UNWIND CASE WHEN size($campanas_previas) = 0 THEN [null] ELSE $campanas_previas END AS campana_id
OPTIONAL MATCH (c:Campana {campana_id: campana_id})
FOREACH (_ IN CASE WHEN c IS NULL THEN [] ELSE [1] END |
    MERGE (l)-[:MIEMBRO_DE]->(c))
RETURN a.apelacion_id AS apelacion_id
"""

CYPHER_RECHAZAR = """
MATCH (a:Apelacion {apelacion_id: $apelacion_id, estado: 'PENDIENTE'})-[:APELA]->(l:Linea)
SET a.estado = 'RECHAZADA',
    a.responsable_id = $responsable_id,
    a.justificacion_resolucion = $justificacion,
    a.fecha_resolucion = $fecha
WITH a, l
OPTIONAL MATCH (a)-[:SOLICITADA_POR]->(u:Usuario)
RETURN a {.*} AS apelacion, l.numero AS numero, u.usuario_id AS usuario_id
"""


def _sanitizar_log(valor: str) -> str:
    return str(valor).replace("\r", "").replace("\n", "")


def _armar_respuesta(fila: dict) -> dict:
    """Une las propiedades del nodo Apelacion con el numero y el usuario."""
    respuesta = dict(fila["apelacion"])
    respuesta["numero"] = fila.get("numero")
    if "usuario_id" in fila:
        respuesta["usuario_id"] = fila.get("usuario_id")
    return respuesta


# ------------------------------------------------------------------
# Redis
# ------------------------------------------------------------------
def tiene_sancion_en_redis(numero: str) -> bool:
    """True si existe bloqueo:{numero} o cuarentena:{numero}."""
    return redis_client.exists(f"bloqueo:{numero}", f"cuarentena:{numero}") > 0


def limpiar_sanciones_y_agregar_whitelist(numero: str, apelacion_id: str) -> None:
    """
    RF-14 (parte Redis). Se hace en una sola transaccion (MULTI/EXEC):
      - borra bloqueo:{numero}, cuarentena:{numero} y ultracortas:{numero}
      - lo saca del indice idx:bloqueos
      - crea whitelist:{numero} (con TTL solo si TTL_WHITELIST > 0)
    Si Redis falla, lanza redis.RedisError y el router responde 503.
    """
    pipe = redis_client.pipeline()
    pipe.delete(f"bloqueo:{numero}", f"cuarentena:{numero}", f"ultracortas:{numero}")
    pipe.zrem("idx:bloqueos", numero)
    if TTL_WHITELIST > 0:
        pipe.set(f"whitelist:{numero}", apelacion_id, ex=TTL_WHITELIST)
    else:
        pipe.set(f"whitelist:{numero}", apelacion_id)
    pipe.execute()


# ------------------------------------------------------------------
# RF-13: radicar apelacion
# ------------------------------------------------------------------
def contexto_apelacion(numero: str, usuario_id: str) -> dict:
    """Datos para validar la apelacion antes de crearla."""
    fila = ejecutar(CYPHER_CONTEXTO, {"numero": numero, "usuario_id": usuario_id})[0]
    sancionada = fila["estado_linea"] in ESTADOS_SANCIONADOS or tiene_sancion_en_redis(numero)
    return {**fila, "sancionada": sancionada}


def crear_apelacion(numero, usuario_id, motivo, evidencia_url, evidencia_descripcion) -> dict:
    apelacion_id = f"APE-{uuid.uuid4().hex[:10].upper()}"
    filas = ejecutar(CYPHER_CREAR, {
        "apelacion_id": apelacion_id,
        "numero": numero,
        "usuario_id": usuario_id,
        "motivo": motivo,
        "evidencia_url": evidencia_url,
        "evidencia_descripcion": evidencia_descripcion,
        "fecha": datetime.now(ZONA),
    })
    return _armar_respuesta(filas[0])


def obtener_apelacion(apelacion_id: str) -> dict | None:
    filas = ejecutar(CYPHER_OBTENER, {"apelacion_id": apelacion_id})
    if not filas:
        return None
    return _armar_respuesta(filas[0])


def listar_apelaciones(estado: str | None = None) -> list[dict]:
    filas = ejecutar(CYPHER_LISTAR, {"estado": estado})
    return [_armar_respuesta(f) for f in filas]


# ------------------------------------------------------------------
# RF-14: resolver apelacion
# ------------------------------------------------------------------
def aprobar_apelacion(apelacion_id: str, numero: str, responsable_id: str, justificacion: str) -> dict | None:
    # 1. Fail-fast si Redis no esta disponible antes de tocar Neo4j
    redis_client.ping()

    # 2. Neo4j primero: si otro admin ya la resolvio, no se toca Redis
    filas = ejecutar(CYPHER_APROBAR, {
        "apelacion_id": apelacion_id,
        "responsable_id": responsable_id,
        "justificacion": justificacion,
        "fecha": datetime.now(ZONA),
    })
    if not filas:
        return None

    # 3. Redis: limpiar sanciones y agregar whitelist; si falla, revertir Neo4j
    try:
        limpiar_sanciones_y_agregar_whitelist(numero, apelacion_id)
    except redis.RedisError:
        log.error("Redis fallo al aprobar %s; revirtiendo Neo4j", _sanitizar_log(apelacion_id))
        try:
            ejecutar(CYPHER_REVERTIR_APROBACION, {
                "apelacion_id": apelacion_id,
                "linea_anterior": filas[0]["linea_anterior"],
                "reportes_previos": filas[0]["reportes_previos"],
                "campanas_previas": filas[0]["campanas_previas"],
            })
        except Exception:
            log.exception("No se pudo revertir %s en Neo4j", _sanitizar_log(apelacion_id))
        raise

    fila = filas[0]
    respuesta = _armar_respuesta(fila)
    respuesta["acciones"] = {
        "sanciones_redis_eliminadas": True,
        "whitelist_agregada": True,
        "ttl_whitelist": TTL_WHITELIST if TTL_WHITELIST > 0 else None,
        "score_restaurado": 0.0,
        "reportes_descartados": fila["reportes_descartados"],
        "campanas_retiradas": fila["campanas_retiradas"],
    }
    return respuesta


def rechazar_apelacion(apelacion_id: str, responsable_id: str, justificacion: str) -> dict | None:
    filas = ejecutar(CYPHER_RECHAZAR, {
        "apelacion_id": apelacion_id,
        "responsable_id": responsable_id,
        "justificacion": justificacion,
        "fecha": datetime.now(ZONA),
    })
    if not filas:
        return None
    return _armar_respuesta(filas[0])
