"""Persistencia de CDRs en Neo4j como relacion (:Linea)-[:LLAMO]->(:Linea) (RF-01, RF-03)."""
import logging
import uuid
from datetime import datetime, timedelta, timezone

from app.database import ejecutar

log = logging.getLogger("cdr")
ZONA = timezone(timedelta(hours=-5))  # hora Colombia (igual que el seed)

CYPHER_GUARDAR_CDR = """
MERGE (a:Linea {numero: $origen})
  ON CREATE SET a.estado = 'LEGITIMA', a.spam_score = 0.0, a.pais = 'CO',
                a.fecha_registro = $fecha, a.ultima_actualizacion = $fecha
MERGE (b:Linea {numero: $destino})
  ON CREATE SET b.estado = 'LEGITIMA', b.spam_score = 0.0, b.pais = 'CO',
                b.fecha_registro = $fecha, b.ultima_actualizacion = $fecha
WITH a, b,
     coalesce($troncal_id, head([(a)-[:SALE_POR]->(te:Troncal) | te.troncal_id])) AS troncal_efectiva
OPTIONAL MATCH (pa:Prefijo {codigo: left(a.numero, 5)})
OPTIONAL MATCH (pb:Prefijo {codigo: left(b.numero, 5)})
OPTIONAL MATCH (t:Troncal {troncal_id: troncal_efectiva})
FOREACH (_ IN CASE WHEN pa IS NULL THEN [] ELSE [1] END |
    MERGE (a)-[:PERTENECE_A_PREFIJO]->(pa))
FOREACH (_ IN CASE WHEN pb IS NULL THEN [] ELSE [1] END |
    MERGE (b)-[:PERTENECE_A_PREFIJO]->(pb))
FOREACH (_ IN CASE WHEN t IS NULL OR COUNT { (a)-[:SALE_POR]->() } > 0 THEN [] ELSE [1] END |
    MERGE (a)-[:SALE_POR]->(t))
CREATE (a)-[r:LLAMO {
    cdr_id: $cdr_id, troncal_id: troncal_efectiva, fecha_hora: $fecha,
    duracion_segundos: $duracion, estado_contestacion: $estado,
    resultado_validacion: $resultado, tipo_llamada: $tipo
}]->(b)
RETURN r.cdr_id AS cdr_id
"""


def troncal_existe(troncal_id: str) -> bool:
    return bool(ejecutar("MATCH (t:Troncal {troncal_id: $id}) RETURN t.troncal_id", {"id": troncal_id}))


def guardar_cdr(origen, destino, troncal_id, duracion, estado, resultado, tipo, fecha=None) -> str:
    cdr_id = f"CDR-{uuid.uuid4().hex[:12].upper()}"  # no choca con CDR-000001 del seed
    fecha = fecha or datetime.now(ZONA)
    if fecha.tzinfo is None:  # el seed guarda DateTime con zona; evitamos mezclar con LocalDateTime
        fecha = fecha.replace(tzinfo=ZONA)
    ejecutar(CYPHER_GUARDAR_CDR, {
        "origen": origen, "destino": destino, "troncal_id": troncal_id,
        "fecha": fecha, "cdr_id": cdr_id,
        "duracion": duracion, "estado": estado, "resultado": resultado, "tipo": tipo,
    })
    return cdr_id


# Tipo de llamada que se asigna a un CDR bloqueado segun el motivo (supuesto ajustable)
TIPO_POR_MOTIVO = {"RATE_LIMIT": "ROBOCALL", "CUARENTENA": "ROBOCALL", "BLOQUEO_TEMPORAL": "SPAM"}


def guardar_cdr_bloqueado(origen, destino, troncal_id, motivo) -> None:
    """RF-03: tarea en segundo plano; no suma latencia a /validar."""
    try:
        guardar_cdr(origen, destino, troncal_id, 0, "NO_CONTESTADA", "BLOQUEADO",
                    TIPO_POR_MOTIVO.get(motivo, "SPAM"))
    except Exception as error:
        log.error("No se pudo guardar el CDR bloqueado de %s: %s", origen, error)