"""Apelaciones y whitelist (RF-13, RF-14)."""
from typing import Literal, Optional

import redis
from fastapi import APIRouter, HTTPException

from app.schemas_apelaciones import ApelacionCrear, ApelacionResolver
from app.services import apelaciones as servicio

router = APIRouter(prefix="/api/apelaciones", tags=["Apelaciones y Whitelist"])


@router.post(
    "",
    status_code=201,
    responses={
        404: {"description": "La linea o el usuario no existen"},
        409: {"description": "La linea no esta sancionada o ya tiene una apelacion pendiente"},
        503: {"description": "Redis no disponible; no se pudo verificar sanciones"},
    },
)
def radicar_apelacion(datos: ApelacionCrear):
    """RF-13: registra la solicitud de rectificacion (queda PENDIENTE)."""
    try:
        ctx = servicio.contexto_apelacion(datos.numero, datos.usuario_id)
    except redis.RedisError:
        raise HTTPException(status_code=503, detail="Redis no disponible; intente de nuevo")
    if not ctx["existe_linea"]:
        raise HTTPException(status_code=404, detail="La linea no existe")
    if not ctx["existe_usuario"]:
        raise HTTPException(status_code=404, detail="El usuario no existe")
    if not ctx["sancionada"]:
        raise HTTPException(status_code=409, detail="La linea no tiene sanciones: no hay nada que apelar")
    if ctx["pendientes"] > 0:
        raise HTTPException(status_code=409, detail="La linea ya tiene una apelacion pendiente")

    return servicio.crear_apelacion(
        datos.numero, datos.usuario_id, datos.motivo,
        datos.evidencia_url, datos.evidencia_descripcion,
    )


@router.get("")
def listar_apelaciones(estado: Optional[Literal["PENDIENTE", "APROBADA", "RECHAZADA"]] = None):
    """Lista las apelaciones; se puede filtrar por estado."""
    return servicio.listar_apelaciones(estado)


@router.get("/{apelacion_id}", responses={404: {"description": "Apelacion no encontrada"}})
def obtener_apelacion(apelacion_id: str):
    apelacion = servicio.obtener_apelacion(apelacion_id)
    if not apelacion:
        raise HTTPException(status_code=404, detail="Apelacion no encontrada")
    return apelacion


@router.put(
    "/{apelacion_id}/resolver",
    responses={
        404: {"description": "Apelacion no encontrada"},
        409: {"description": "La apelacion ya fue resuelta"},
        503: {"description": "Redis no disponible; no se cambio nada"},
    },
)
def resolver_apelacion(apelacion_id: str, datos: ApelacionResolver):
    """
    RF-14: APROBADA -> limpia Redis, agrega whitelist, restaura el score y guarda auditoria.
    RECHAZADA -> solo guarda la auditoria.
    """
    apelacion = servicio.obtener_apelacion(apelacion_id)
    if not apelacion:
        raise HTTPException(status_code=404, detail="Apelacion no encontrada")
    if apelacion["estado"] != "PENDIENTE":
        raise HTTPException(status_code=409, detail=f"La apelacion ya fue resuelta ({apelacion['estado']})")

    if datos.decision == "RECHAZADA":
        resultado = servicio.rechazar_apelacion(apelacion_id, datos.responsable_id, datos.justificacion)
    else:
        try:
            resultado = servicio.aprobar_apelacion(
                apelacion_id, apelacion["numero"], datos.responsable_id, datos.justificacion,
            )
        except redis.RedisError:
            raise HTTPException(status_code=503, detail="Redis no disponible; intente de nuevo")

    if not resultado:  # otro administrador la resolvio al mismo tiempo
        raise HTTPException(status_code=409, detail="La apelacion ya fue resuelta")
    return resultado
