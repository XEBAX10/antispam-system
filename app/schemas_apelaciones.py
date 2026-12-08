"""Modelos de entrada (Pydantic) del modulo de apelaciones y whitelist (RF-13, RF-14)."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# E.164 sin "+", ej: 573001234567
Numero = Annotated[str, Field(pattern=r"^\d{8,15}$", examples=["573001234567"])]


class ApelacionCrear(BaseModel):
    """RF-13: un usuario o empresa pide que se revise la sancion de una linea."""
    model_config = ConfigDict(str_strip_whitespace=True)

    numero: Numero
    usuario_id: str = Field(min_length=1, max_length=64, examples=["USR-00001"])
    motivo: str = Field(min_length=5, max_length=500, examples=["Somos la linea de atencion del banco"])
    evidencia_url: str = Field(default="", max_length=300, examples=["https://drive.google.com/certificado.pdf"])
    evidencia_descripcion: str = Field(default="", max_length=500, examples=["Certificado de la operadora"])

    @model_validator(mode="after")
    def validar_evidencia(self):
        if not self.evidencia_url and not self.evidencia_descripcion:
            raise ValueError("Debe incluir evidencia_url o evidencia_descripcion")
        return self


class ApelacionResolver(BaseModel):
    """RF-14: un administrador aprueba o rechaza la apelacion."""
    model_config = ConfigDict(str_strip_whitespace=True)

    decision: Literal["APROBADA", "RECHAZADA"]
    responsable_id: str = Field(min_length=1, max_length=64, examples=["ADMIN-01"])
    justificacion: str = Field(min_length=5, max_length=500, examples=["Se verifico que la linea es del banco"])
