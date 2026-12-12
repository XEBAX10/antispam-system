"""Pruebas de rutas RF-21 y RF-22 sin requerir servicios externos."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import analitica as router_analitica


def cliente():
    app = FastAPI()
    app.include_router(router_analitica.router)
    return TestClient(app)


def test_infraestructura_devuelve_rankings_y_limite(monkeypatch):
    llamadas = []

    def ejecutar(query, params):
        llamadas.append((query, params))
        return [{"nombre": "Operadora de prueba"}]

    monkeypatch.setattr(router_analitica.analitica, "ejecutar", ejecutar)
    respuesta = cliente().get("/api/reportes-operativos/infraestructura?limit=5")

    assert respuesta.status_code == 200
    assert set(respuesta.json()) == {
        "ranking_operadoras", "ranking_troncales", "ranking_prefijos"
    }
    assert len(llamadas) == 3
    assert all(params == {"limit": 5} for _, params in llamadas)


def test_rotativos_pasa_filtros_y_devuelve_datos(monkeypatch):
    esperado = [{
        "numero": "573330000001",
        "victimas_comunes": 3,
        "lineas_spam_relacionadas": [],
    }]
    recibidos = []
    monkeypatch.setattr(
        router_analitica.analitica,
        "detectar_numeros_rotativos",
        lambda minimo, limite: recibidos.append((minimo, limite)) or esperado,
    )

    respuesta = cliente().get(
        "/api/reportes-operativos/numeros-rotativos?min_victimas_comunes=3&limit=7"
    )

    assert respuesta.status_code == 200
    assert respuesta.json() == esperado
    assert recibidos == [(3, 7)]


def test_parametros_fuera_de_rango_se_rechazan():
    http = cliente()
    assert http.get("/api/reportes-operativos/infraestructura?limit=0").status_code == 422
    assert http.get("/api/reportes-operativos/numeros-rotativos?min_victimas_comunes=0").status_code == 422