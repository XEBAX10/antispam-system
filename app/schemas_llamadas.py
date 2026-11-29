"""Modelos de entrada del modulo de trafico en tiempo real"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

# E.164 sin "+", ej: 573001234567
Numero = Field(pattern=r"^\d{8,15}$", examples=["573001234567"])


class ValidarLlamada(BaseModel):
    origen: str = Numero
    destino: str = Numero
    troncal_id: Optional[str] = None


class CDRCrear(BaseModel):
    origen: str = Numero
    destino: str = Numero
    troncal_id: str
    fecha_hora: Optional[datetime] = None  # si no viene, se usa la hora actual
    duracion_segundos: int = Field(ge=0)
    estado_contestacion: Literal["CONTESTADA", "NO_CONTESTADA"]
    resultado_validacion: Literal["PERMITIDO", "BLOQUEADO"] = "PERMITIDO"
    tipo_llamada: Literal["NORMAL", "ROBOCALL", "SPAM"] = "NORMAL"