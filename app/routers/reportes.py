"""
Reportes comunitarios y motor de reputacion (RF-04, RF-05, RF-09, RF-10, RF-11, RF-12).
"""
from fastapi import APIRouter, HTTPException

from app.schemas_reputacion import RecalcularRequest, ReporteCrear
from app.services import reputacion as servicio_reputacion

router = APIRouter(prefix="/api", tags=["Reportes y Reputacion"])


@router.post(
    "/reportes",
    status_code=201,
    responses={409: {"description": "Ya existe un reporte reciente de este usuario para ese numero"}},
)
def crear_reporte(reporte: ReporteCrear):
    """RF-04 + RF-05: registra un reporte comunitario y recalcula el Spam Score."""
    if servicio_reputacion.es_reporte_duplicado(
        reporte.reportante_usuario_id, reporte.numero_reportado
    ):
        raise HTTPException(
            status_code=409,
            detail="Ya existe un reporte reciente de este usuario para ese numero",
        )

    guardado = servicio_reputacion.guardar_reporte(
        reporte.victima,
        reporte.numero_reportado,
        reporte.reportante_usuario_id,
        reporte.categoria,
        reporte.comentario,
    )
    reputacion = servicio_reputacion.recalcular_score(
        reporte.numero_reportado, motivo="REPORTE"
    )
    return {**guardado, "reputacion": reputacion}


@router.get("/reportes/{numero}")
def listar_reportes(numero: str):
    """Lista los reportes validos recibidos por una linea."""
    return servicio_reputacion.obtener_reportes(numero)


@router.get(
    "/reputacion/{numero}",
    responses={404: {"description": "Linea no encontrada"}},
)
def consultar_reputacion(numero: str):
    """Consulta el estado de reputacion en Neo4j y el bloqueo activo en Redis."""
    datos = servicio_reputacion.obtener_reputacion(numero)
    if not datos:
        raise HTTPException(status_code=404, detail="Linea no encontrada")
    return datos


@router.post("/reputacion/{numero}/recalcular")
def recalcular_reputacion(numero: str, body: RecalcularRequest | None = None):
    """RF-09..12: recalcula manualmente el Spam Score de una linea."""
    motivo = body.motivo if body else "MANUAL"
    return servicio_reputacion.recalcular_score(numero, motivo=motivo)
