"""Endpoints de analitica avanzada de grafos (RF-21, RF-22)."""
from typing import Annotated

from fastapi import APIRouter, Query

from app.services import analitica

router = APIRouter(prefix="/api/reportes-operativos", tags=["Analitica de Grafos"])


@router.get("/infraestructura")
def reporte_infraestructura(
    limit: Annotated[int, Query(ge=1, le=1000)] = 10,
):
    """RF-21: ranking de operadoras, troncales y prefijos comprometidos."""
    return analitica.reporte_infraestructura(limit)


@router.get("/numeros-rotativos")
def reporte_numeros_rotativos(
    min_victimas_comunes: Annotated[int, Query(ge=1, le=1000)] = 2,
    limit: Annotated[int, Query(ge=1, le=1000)] = 20,
):
    """RF-22: lineas limpias que comparten victimas de fraude confirmado."""
    return analitica.detectar_numeros_rotativos(min_victimas_comunes, limit)