"""Modelos de entrada del modulo de trafico en tiempo real"""

from datetime import datetime
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, model_validator

# E.164 sin "+", ej: 573001234567
Numero = Annotated[str, Field(pattern=r"^\d{8,15}$", examples=["573001234567"])]


class ValidarLlamada(BaseModel):
    origen: Numero
    destino: Numero
    troncal_id: Optional[str] = None

    @model_validator(mode="after")
    def validar_distintos(self):
        if self.origen == self.destino:
            raise ValueError("origen y destino no pueden ser iguales")
        return self


class CDRCrear(BaseModel):
    origen: Numero
    destino: Numero
    troncal_id: str
    fecha_hora: Optional[datetime] = None  # si no viene, se usa la hora actual
    duracion_segundos: int = Field(ge=0)
    estado_contestacion: Literal["CONTESTADA", "NO_CONTESTADA"]
    resultado_validacion: Literal["PERMITIDO", "BLOQUEADO"] = "PERMITIDO"
    tipo_llamada: Literal["NORMAL", "ROBOCALL", "SPAM"] = "NORMAL"

    @model_validator(mode="after")
    def validar_coherencia(self):
        if self.origen == self.destino:
            raise ValueError("origen y destino no pueden ser iguales")
        if self.resultado_validacion == "BLOQUEADO" and self.estado_contestacion == "CONTESTADA":
            raise ValueError("Una llamada BLOQUEADO no puede tener estado CONTESTADA")
        if (self.resultado_validacion == "BLOQUEADO" or self.estado_contestacion == "NO_CONTESTADA") and self.duracion_segundos != 0:
            raise ValueError("duracion_segundos debe ser 0 si la llamada fue BLOQUEADO o NO_CONTESTADA")
        return self