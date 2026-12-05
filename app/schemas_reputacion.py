"""Modelos de entrada (Pydantic) del modulo de reputacion y reportes comunitarios."""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

# E.164 sin "+", ej: 573001234567
Numero = Annotated[str, Field(pattern=r"^\d{8,15}$", examples=["573001234567"])]

CategoriaReporte = Literal[
    "ROBOCALL_MUDA",
    "TELEMARKETING_NO_AUTORIZADO",
    "COBRANZA",
    "FRAUDE_SUPLANTACION",
]


class ReporteCrear(BaseModel):
    victima: Numero
    numero_reportado: Numero
    reportante_usuario_id: str = Field(min_length=1, max_length=64)
    categoria: CategoriaReporte
    comentario: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validar_distintos(self):
        if self.victima == self.numero_reportado:
            raise ValueError("victima y numero_reportado no pueden ser iguales")
        return self


class RecalcularRequest(BaseModel):
    motivo: Literal["REPORTE", "RAFAGA", "MANUAL"] = "MANUAL"
