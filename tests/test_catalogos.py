"""Pruebas unitarias de catalogos (RF-06, RF-07, RF-08) y /api/health. Sin servicios externos."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import main as app_main
from app.routers import operadoras, prefijos, troncales


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(operadoras.router)
    app.include_router(troncales.router)
    app.include_router(prefijos.router)
    app.add_api_route("/api/health", app_main.health, methods=["GET"])
    return TestClient(app)


# ---------- RF-06: Operadoras ----------
def test_operadoras_crud(cliente, monkeypatch):
    estado = {"existe": False, "relaciones": 0, "op": None}

    def fake_ejecutar(query, params=None):
        params = params or {}
        if "CREATE (o:Operadora" in query:
            estado["op"] = dict(params["datos"])
            estado["existe"] = True
            return [{"o": estado["op"]}]
        if "RETURN count(r) AS relaciones" in query:
            return [{"relaciones": estado["relaciones"]}] if estado["existe"] else []
        if "DELETE o" in query:
            estado["existe"] = False
            estado["op"] = None
            return []
        if "SET o += $datos" in query:
            if not estado["existe"]:
                return []
            estado["op"].update(params["datos"])
            return [{"o": estado["op"]}]
        if "ORDER BY o.nombre" in query:
            return [{"o": estado["op"]}] if estado["op"] else []
        if "MATCH (o:Operadora {operadora_id: $id})" in query:
            return [{"o": estado["op"]}] if estado["existe"] else []
        return []

    monkeypatch.setattr(operadoras, "ejecutar", fake_ejecutar)

    payload = {
        "operadora_id": "OP-01",
        "nombre": "Claro",
        "pais": "CO",
        "nivel_confianza": 90.0,
        "estado": "ACTIVA",
    }
    r_create = cliente.post("/api/operadoras", json=payload)
    assert r_create.status_code == 201
    assert r_create.json()["operadora_id"] == "OP-01"

    r_dup = cliente.post("/api/operadoras", json=payload)
    assert r_dup.status_code == 409

    r_list = cliente.get("/api/operadoras")
    assert r_list.status_code == 200
    assert len(r_list.json()) == 1

    assert cliente.get("/api/operadoras/OP-01").status_code == 200
    assert cliente.put("/api/operadoras/OP-01", json={}).status_code == 400

    r_put = cliente.put("/api/operadoras/OP-01", json={"nivel_confianza": 95.0})
    assert r_put.status_code == 200
    assert r_put.json()["nivel_confianza"] == 95.0

    estado["relaciones"] = 2
    assert cliente.delete("/api/operadoras/OP-01").status_code == 409

    estado["relaciones"] = 0
    assert cliente.delete("/api/operadoras/OP-01").status_code == 200

    assert cliente.get("/api/operadoras/OP-01").status_code == 404
    assert cliente.put("/api/operadoras/OP-01", json={"nombre": "X"}).status_code == 404
    assert cliente.delete("/api/operadoras/OP-01").status_code == 404


# ---------- RF-07: Troncales ----------
def test_troncales_crud_y_validacion_put(cliente, monkeypatch):
    queries_ejecutadas = []
    estado = {
        "operadoras": {"OP-01"},
        "troncal": None,
        "lineas": 0,
    }

    def fake_ejecutar(query, params=None):
        params = params or {}
        queries_ejecutadas.append(query)
        if "MATCH (o:Operadora {operadora_id: $id}) RETURN o" in query:
            return [{"o": {"operadora_id": params["id"]}}] if params["id"] in estado["operadoras"] else []
        if "CREATE (t:Troncal $datos)-[:OPERADA_POR]->(o)" in query:
            estado["troncal"] = {**params["datos"], "operadora_id": params["operadora_id"]}
            return [{"troncal": estado["troncal"]}]
        if "MATCH (t:Troncal {troncal_id: $id}) RETURN t" in query:
            return [{"t": estado["troncal"]}] if estado["troncal"] and estado["troncal"]["troncal_id"] == params["id"] else []
        if "SET t += $datos" in query:
            estado["troncal"].update(params["datos"])
            return []
        if "CREATE (t)-[:OPERADA_POR]->(o)" in query:
            estado["troncal"]["operadora_id"] = params["operadora_id"]
            return []
        if "RETURN count(r) AS lineas" in query:
            return [{"lineas": estado["lineas"]}] if estado["troncal"] else []
        if "DETACH DELETE t" in query:
            estado["troncal"] = None
            return []
        if "MATCH (t:Troncal)" in query and "ORDER BY t.troncal_id" in query:
            return [{"troncal": estado["troncal"]}] if estado["troncal"] else []
        if "MATCH (t:Troncal {troncal_id: $id}) OPTIONAL MATCH" in query:
            return [{"troncal": estado["troncal"]}] if estado["troncal"] and estado["troncal"]["troncal_id"] == params["id"] else []
        return []

    monkeypatch.setattr(troncales, "ejecutar", fake_ejecutar)

    payload = {
        "troncal_id": "TR-001",
        "nombre": "Troncal Norte",
        "tipo": "SIP",
        "ciudad": "Cali",
        "pais": "CO",
        "nivel_confianza": 85.0,
        "politica_trafico": "PERMITIDO",
        "operadora_id": "OP-01",
    }
    assert cliente.post("/api/troncales", json=payload).status_code == 201
    assert cliente.post("/api/troncales", json=payload).status_code == 409
    assert cliente.post("/api/troncales", json={**payload, "troncal_id": "TR-002", "operadora_id": "OP-99"}).status_code == 404

    assert len(cliente.get("/api/troncales").json()) == 1
    assert cliente.get("/api/troncales/TR-001").status_code == 200
    assert cliente.get("/api/troncales/TR-999").status_code == 404

    assert cliente.put("/api/troncales/TR-001", json={}).status_code == 400
    assert cliente.put("/api/troncales/TR-999", json={"nombre": "X"}).status_code == 404

    # Si nueva operadora_id no existe, devuelve 404 SIN ejecutar SET t +=
    queries_ejecutadas.clear()
    r_bad_op = cliente.put("/api/troncales/TR-001", json={"nombre": "Mutado", "operadora_id": "OP-99"})
    assert r_bad_op.status_code == 404
    assert not any("SET t += $datos" in q for q in queries_ejecutadas)
    assert estado["troncal"]["nombre"] == "Troncal Norte"

    estado["operadoras"].add("OP-02")
    r_put = cliente.put("/api/troncales/TR-001", json={"nombre": "Troncal Sur", "operadora_id": "OP-02"})
    assert r_put.status_code == 200
    assert r_put.json()["nombre"] == "Troncal Sur"
    assert r_put.json()["operadora_id"] == "OP-02"

    estado["lineas"] = 3
    assert cliente.delete("/api/troncales/TR-001").status_code == 409

    estado["lineas"] = 0
    assert cliente.delete("/api/troncales/TR-001").status_code == 200
    assert cliente.delete("/api/troncales/TR-001").status_code == 404


# ---------- RF-08: Prefijos ----------
def test_prefijos_crud_y_validacion_put(cliente, monkeypatch):
    queries_ejecutadas = []
    estado = {
        "operadoras": {"OP-01"},
        "prefijo": None,
        "lineas": 0,
    }

    def fake_ejecutar(query, params=None):
        params = params or {}
        queries_ejecutadas.append(query)
        if "MATCH (o:Operadora {operadora_id: $id}) RETURN o" in query:
            return [{"o": {"operadora_id": params["id"]}}] if params["id"] in estado["operadoras"] else []
        if "CREATE (p:Prefijo $datos)-[:ASIGNADO_A]->(o)" in query:
            estado["prefijo"] = {**params["datos"], "operadora_id": params["operadora_id"]}
            return [{"prefijo": estado["prefijo"]}]
        if "MATCH (p:Prefijo {codigo: $codigo}) RETURN p" in query:
            return [{"p": estado["prefijo"]}] if estado["prefijo"] and estado["prefijo"]["codigo"] == params["codigo"] else []
        if "SET p += $datos" in query:
            estado["prefijo"].update(params["datos"])
            return []
        if "CREATE (p)-[:ASIGNADO_A]->(o)" in query:
            estado["prefijo"]["operadora_id"] = params["operadora_id"]
            return []
        if "RETURN count(r) AS lineas" in query:
            return [{"lineas": estado["lineas"]}] if estado["prefijo"] else []
        if "DETACH DELETE p" in query:
            estado["prefijo"] = None
            return []
        if "MATCH (p:Prefijo)" in query and "ORDER BY p.codigo" in query:
            return [{"prefijo": estado["prefijo"]}] if estado["prefijo"] else []
        if "MATCH (p:Prefijo {codigo: $codigo}) OPTIONAL MATCH" in query:
            return [{"prefijo": estado["prefijo"]}] if estado["prefijo"] and estado["prefijo"]["codigo"] == params["codigo"] else []
        return []

    monkeypatch.setattr(prefijos, "ejecutar", fake_ejecutar)

    payload = {
        "codigo": "57300",
        "pais": "CO",
        "region": "Cali",
        "nivel_confianza": 88.0,
        "estado": "ACTIVO",
        "operadora_id": "OP-01",
    }
    assert cliente.post("/api/prefijos", json=payload).status_code == 201
    assert cliente.post("/api/prefijos", json=payload).status_code == 409
    assert cliente.post("/api/prefijos", json={**payload, "codigo": "57301", "operadora_id": "OP-99"}).status_code == 404

    assert len(cliente.get("/api/prefijos").json()) == 1
    assert cliente.get("/api/prefijos/57300").status_code == 200
    assert cliente.get("/api/prefijos/57999").status_code == 404

    assert cliente.put("/api/prefijos/57300", json={}).status_code == 400
    assert cliente.put("/api/prefijos/57999", json={"region": "Bogota"}).status_code == 404

    # Si nueva operadora_id no existe, devuelve 404 SIN ejecutar SET p +=
    queries_ejecutadas.clear()
    r_bad_op = cliente.put("/api/prefijos/57300", json={"region": "Bogota", "operadora_id": "OP-99"})
    assert r_bad_op.status_code == 404
    assert not any("SET p += $datos" in q for q in queries_ejecutadas)
    assert estado["prefijo"]["region"] == "Cali"

    estado["operadoras"].add("OP-02")
    r_put = cliente.put("/api/prefijos/57300", json={"region": "Bogota", "operadora_id": "OP-02"})
    assert r_put.status_code == 200
    assert r_put.json()["region"] == "Bogota"
    assert r_put.json()["operadora_id"] == "OP-02"

    estado["lineas"] = 5
    assert cliente.delete("/api/prefijos/57300").status_code == 409

    estado["lineas"] = 0
    assert cliente.delete("/api/prefijos/57300").status_code == 200
    assert cliente.delete("/api/prefijos/57300").status_code == 404


# ---------- /api/health ----------
def test_health_ok_y_degradado(cliente, monkeypatch):
    class RedisOk:
        def ping(self):
            return True

    monkeypatch.setattr(app_main, "ejecutar", lambda q: [{"1": 1}])
    monkeypatch.setattr(app_main, "redis_client", RedisOk())
    r_ok = cliente.get("/api/health")
    assert r_ok.status_code == 200
    assert r_ok.json() == {"api": "OK", "neo4j": "OK", "redis": "OK"}

    class RedisCaido:
        def ping(self):
            raise RuntimeError("redis down")

    def neo4j_caido(q):
        raise RuntimeError("neo4j down")

    monkeypatch.setattr(app_main, "ejecutar", neo4j_caido)
    monkeypatch.setattr(app_main, "redis_client", RedisCaido())
    r_err = cliente.get("/api/health")
    assert r_err.status_code == 200
    body = r_err.json()
    assert body["api"] == "OK"
    assert body["neo4j"].startswith("ERROR:")
    assert body["redis"].startswith("ERROR:")
