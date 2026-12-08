"""Reportes operativos (RF-18, RF-19, RF-20)."""
from datetime import date, datetime, timedelta
from typing import Annotated, Optional

from fastapi import APIRouter, HTTPException, Query

from app.services import informes as servicio

# Prefijo distinto de /api/reportes para no chocar con GET /api/reportes/{numero} (P3)
router = APIRouter(prefix="/api/reportes-operativos", tags=["Reportes Operativos"])


@router.get("/cuarentena-reputacion")
def cuarentena_y_reputacion(limite: Annotated[int, Query(ge=1, le=1000)] = 100):
    """
    RF-18: lineas bloqueadas (idx:bloqueos), en cuarentena o con score critico,
    con su categoria predominante y el tiempo restante (TTL de Redis).
    """
    return servicio.reporte_cuarentena_reputacion(limite)


@router.get("/impacto", responses={400: {"description": "Rango de fechas invalido"}})
def impacto(desde: Optional[date] = None, hasta: Optional[date] = None):
    """
    RF-19: llamadas maliciosas interceptadas vs contestadas, tiempo perdido
    y tasa de efectividad del bloqueo por categoria. Fechas opcionales (AAAA-MM-DD).
    """
    if desde and hasta and desde > hasta:
        raise HTTPException(status_code=400, detail="'desde' no puede ser mayor que 'hasta'")
    return servicio.reporte_impacto(desde, hasta)


@router.get("/rango-fechas", responses={400: {"description": "Rango de fechas invalido"}})
def por_rango_de_fechas(desde: Optional[date] = None, hasta: Optional[date] = None):
    """
    RF-20: volumen e historial de ataques por dia, separando Robocall y SPAM humano.
    Si no se envian fechas, se usan los ultimos 30 dias.
    """
    hoy = datetime.now(servicio.ZONA).date()
    hasta = hasta or hoy
    desde = desde or (hasta - timedelta(days=29))
    if desde > hasta:
        raise HTTPException(status_code=400, detail="'desde' no puede ser mayor que 'hasta'")
    if (hasta - desde).days + 1 > servicio.MAX_DIAS_RANGO:
        raise HTTPException(status_code=400, detail=f"El rango maximo es de {servicio.MAX_DIAS_RANGO} dias")
    return servicio.reporte_por_rango(desde, hasta)
