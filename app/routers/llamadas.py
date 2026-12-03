"""Trafico en tiempo real: POST /api/llamadas/validar (RF-02, RF-03) y /cdr (RF-01)."""
from fastapi import APIRouter, BackgroundTasks, HTTPException

from app.schemas_llamadas import CDRCrear, ValidarLlamada
from app.services import cdr as servicio_cdr
from app.services import trafico

router = APIRouter(prefix="/api/llamadas", tags=["Llamadas"])


@router.post("/validar")
def validar(llamada: ValidarLlamada, tareas: BackgroundTasks):
    """Responde PERMITIR o BLOQUEAR consultando solo Redis."""
    resultado = trafico.validar_llamada(llamada.origen)
    if resultado["decision"] == "BLOQUEAR":
        # RF-03: el CDR bloqueado se guarda despues de responder
        tareas.add_task(servicio_cdr.guardar_cdr_bloqueado,
                        llamada.origen, llamada.destino, llamada.troncal_id, resultado["motivo"])
    return resultado


@router.post("/cdr", status_code=201)
def registrar_cdr(cdr: CDRCrear, tareas: BackgroundTasks):
    """RF-01: guarda el CDR y cuenta las llamadas ultracortas (< 5 s)."""
    if not servicio_cdr.troncal_existe(cdr.troncal_id):
        raise HTTPException(status_code=404, detail="La troncal no existe")

    cdr_id = servicio_cdr.guardar_cdr(
        cdr.origen, cdr.destino, cdr.troncal_id, cdr.duracion_segundos,
        cdr.estado_contestacion, cdr.resultado_validacion, cdr.tipo_llamada, cdr.fecha_hora,
    )

    ultracortas, alerta = None, False
    # Las bloqueadas (duracion 0) no cuentan: no son una rafaga real
    if cdr.resultado_validacion == "PERMITIDO" and cdr.duracion_segundos < trafico.DURACION_ULTRACORTA:
        ultracortas = trafico.registrar_ultracorta(cdr.origen)
        if ultracortas == trafico.UMBRAL_ULTRACORTAS:  # dispara una sola vez por ventana
            alerta = True
            tareas.add_task(trafico.notificar_rafaga, cdr.origen)

    return {"cdr_id": cdr_id, "ultracortas_en_ventana": ultracortas, "alerta_rafaga": alerta}