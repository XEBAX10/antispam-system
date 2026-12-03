import logging
import os
import time

import redis

from app.database import redis_client

log = logging.getLogger("trafico")

# Parametros ajustables por variable de entorno
LIMITE_LLAMADAS_MINUTO = int(os.getenv("LIMITE_LLAMADAS_MINUTO", "30"))
TTL_CUARENTENA = int(os.getenv("TTL_CUARENTENA", "1800"))        # 30 min
TTL_RATE = 120                                                    # 120 s
UMBRAL_ULTRACORTAS = int(os.getenv("UMBRAL_ULTRACORTAS", "10"))
TTL_ULTRACORTAS = 600                                             # 10 min
DURACION_ULTRACORTA = 5                                           # segundos (< 5)


def _minuto_actual() -> int:
    return int(time.time() // 60)


# ------------------------------------------------------------------
# RF-15 / RF-16 / RF-17: rate limiting y cuarentena
# ------------------------------------------------------------------
def contar_llamada(numero: str) -> int:
    """RF-15: incrementa el contador de llamadas del minuto actual y lo devuelve."""
    clave = f"rate:{numero}:{_minuto_actual()}"
    pipe = redis_client.pipeline()  # transaccion: INCR y EXPIRE juntos
    pipe.incr(clave)
    pipe.expire(clave, TTL_RATE)
    return pipe.execute()[0]


def poner_en_cuarentena(numero: str, motivo: str = "RATE_LIMIT") -> None:
    """RF-16 + RF-17: la cuarentena siempre lleva TTL, asi expira sola."""
    redis_client.set(f"cuarentena:{numero}", motivo, ex=TTL_CUARENTENA, nx=True)


# ------------------------------------------------------------------
# RF-02: validacion en tiempo real
# ------------------------------------------------------------------
def validar_llamada(origen: str) -> dict:
    """
    Orden estricto: whitelist -> bloqueo temporal -> cuarentena.
    Solo toca Redis (nada de Neo4j) para responder en milisegundos.
    """
    try:
        pipe = redis_client.pipeline(transaction=False)  # 1 solo viaje de red
        pipe.exists(f"whitelist:{origen}")
        pipe.ttl(f"bloqueo:{origen}")
        pipe.ttl(f"cuarentena:{origen}")
        en_whitelist, ttl_bloqueo, ttl_cuarentena = pipe.execute()

        if en_whitelist:
            return {"decision": "PERMITIR", "motivo": "WHITELIST", "ttl_restante": None}
        if ttl_bloqueo != -2:
            return {
                "decision": "BLOQUEAR",
                "motivo": "BLOQUEO_TEMPORAL",
                "ttl_restante": ttl_bloqueo if ttl_bloqueo >= 0 else None,
            }
        if ttl_cuarentena != -2:
            return {
                "decision": "BLOQUEAR",
                "motivo": "CUARENTENA",
                "ttl_restante": ttl_cuarentena if ttl_cuarentena >= 0 else None,
            }

        # Paso limpio: cuenta la llamada y revisa el limite (marcador predictivo)
        if contar_llamada(origen) > LIMITE_LLAMADAS_MINUTO:
            poner_en_cuarentena(origen)
            return {"decision": "BLOQUEAR", "motivo": "RATE_LIMIT", "ttl_restante": TTL_CUARENTENA}

        return {"decision": "PERMITIR", "motivo": "OK", "ttl_restante": None}

    except redis.RedisError as error:
        # Fail-open: si Redis cae no se deja sin servicio a todos los usuarios
        log.error("Redis no disponible, se permite la llamada: %s", error)
        return {"decision": "PERMITIR", "motivo": "REDIS_NO_DISPONIBLE", "ttl_restante": None}


# ------------------------------------------------------------------
# Rafagas de llamadas ultracortas (insumo de RF-09)
# ------------------------------------------------------------------
def registrar_ultracorta(numero: str) -> int | None:
    """Cuenta llamadas < 5 s en una ventana de 10 min (desde la primera)."""
    clave = f"ultracortas:{numero}"
    try:
        pipe = redis_client.pipeline()
        pipe.incr(clave)
        pipe.expire(clave, TTL_ULTRACORTAS, nx=True)  # solo fija el TTL la primera vez
        return pipe.execute()[0]
    except redis.RedisError as error:
        log.error("Redis no disponible al registrar ultracorta de %s: %s", numero, error)
        return None


def notificar_rafaga(numero: str) -> None:
    """
    Avisa al motor de reputacion para que recalcule el Spam Score.
    Mientras no entregue app/services/reputacion.py, solo deja un log.
    Contrato acordado: recalcular_score(numero: str, motivo: str)
    """
    try:
        from app.services.reputacion import recalcular_score
    except ImportError:
        log.warning("[stub] Rafaga detectada en %s; falta app.services.reputacion", numero)
        return
    try:
        recalcular_score(numero, motivo="RAFAGA")
    except Exception as error:  # no debe tumbar la ingesta de CDRs
        log.error("Error recalculando score de %s: %s", numero, error)