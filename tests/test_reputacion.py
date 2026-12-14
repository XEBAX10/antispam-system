"""Pruebas del modulo de reputacion y reportes comunitarios. Usan fakeredis y mocks: no requieren Docker."""
import json
import time

import fakeredis
import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import reportes
from app.services import reputacion, trafico

NUM = "573001234567"
VICTIMA = "573109876543"


@pytest.fixture(autouse=True)
def redis_falso(monkeypatch):
    falso = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(reputacion, "redis_client", falso)
    monkeypatch.setattr(trafico, "redis_client", falso)
    return falso


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(reportes.router)
    return TestClient(app)


def _mock_neo4j(monkeypatch, estado_inicial=None):
    """Simula consultas Cypher de reputacion y reportes en memoria."""
    db = {
        "score_previo": 0.0,
        "estado_previo": "LEGITIMA",
        "categoria_previa": None,
        "conteos": [],
        "min_confianza_troncal": 90.0,
        "min_confianza_prefijo": 90.0,
        "reportes": [],
        "propagaciones": [],
        "duplicado": False,
        "existe_linea": True,
    }
    if estado_inicial:
        db.update(estado_inicial)

    def fake_ejecutar(query, params=None):
        params = params or {}
        if "RETURN r.reporte_id AS reporte_id\nLIMIT 1" in query:
            return [{"reporte_id": "REP-EXISTENTE"}] if db["duplicado"] else []
        if "CREATE (v)-[r:REPORTO" in query:
            nuevo = {
                "reporte_id": params["reporte_id"],
                "victima": params["victima"],
                "numero_reportado": params["numero_reportado"],
                "reportante_usuario_id": params["usuario_id"],
                "categoria": params["categoria"],
                "comentario": params["comentario"],
                "fecha_reporte": "2026-12-05T15:00:00-05:00",
                "estado": "VALIDO",
            }
            db["reportes"].append(nuevo)
            encontrado = False
            for c in db["conteos"]:
                if c["categoria"] == params["categoria"]:
                    c["total"] += 1
                    encontrado = True
                    break
            if not encontrado:
                db["conteos"].append({"categoria": params["categoria"], "total": 1})
            return [nuevo]
        if "AS score_previo" in query:
            return [{
                "score_previo": db["score_previo"],
                "estado_previo": db["estado_previo"],
                "categoria_previa": db["categoria_previa"],
                "conteos": db["conteos"],
                "min_confianza_troncal": db["min_confianza_troncal"],
                "min_confianza_prefijo": db["min_confianza_prefijo"],
            }]
        if "SET l.spam_score = $score" in query:
            db["score_previo"] = params["score"]
            db["estado_previo"] = params["estado"]
            db["categoria_previa"] = params["categoria"]
            return [{"numero": params["numero"]}]
        if "AS lineas_afectadas" in query:
            db["propagaciones"].append(params["numero"])
            return [{"lineas_afectadas": 4, "prefijos": ["57300"], "campanas": ["CAMP-01"]}]
        if "MATCH (v:Linea)-[r:REPORTO" in query:
            return [r for r in db["reportes"] if r["numero_reportado"] == params["numero"]]
        if "AS total_reportes" in query:
            if not db["existe_linea"]:
                return []
            return [{
                "numero": params["numero"],
                "estado": db["estado_previo"],
                "spam_score": db["score_previo"],
                "categoria_predominante": db["categoria_previa"],
                "ultima_actualizacion": "2026-12-05T15:00:00-05:00",
                "total_reportes": sum(c["total"] for c in db["conteos"]),
            }]
        return []

    monkeypatch.setattr(reputacion, "ejecutar", fake_ejecutar)
    return db


# ---------- RF-04: creacion y validacion de reportes ----------
def test_crear_reporte_valido_201(cliente, monkeypatch):
    _mock_neo4j(monkeypatch)
    r = cliente.post("/api/reportes", json={
        "victima": VICTIMA,
        "numero_reportado": NUM,
        "reportante_usuario_id": "USR-00001",
        "categoria": "FRAUDE_SUPLANTACION",
        "comentario": "Piden claves del banco",
    })
    assert r.status_code == 201
    datos = r.json()
    assert datos["reporte_id"].startswith("REP-")
    assert datos["categoria"] == "FRAUDE_SUPLANTACION"
    assert datos["reputacion"]["spam_score"] == 25.0
    assert datos["reputacion"]["estado"] == "LEGITIMA"


def test_crear_reporte_rechaza_datos_invalidos_422(cliente):
    r_num = cliente.post("/api/reportes", json={
        "victima": "abc", "numero_reportado": NUM,
        "reportante_usuario_id": "USR-1", "categoria": "COBRANZA",
    })
    r_cat = cliente.post("/api/reportes", json={
        "victima": VICTIMA, "numero_reportado": NUM,
        "reportante_usuario_id": "USR-1", "categoria": "INVALIDA",
    })
    r_igual = cliente.post("/api/reportes", json={
        "victima": NUM, "numero_reportado": NUM,
        "reportante_usuario_id": "USR-1", "categoria": "COBRANZA",
    })
    assert r_num.status_code == 422
    assert r_cat.status_code == 422
    assert r_igual.status_code == 422


# ---------- RF-05: evitar reportes duplicados ----------
def test_reporte_duplicado_devuelve_409_y_no_recalcula(cliente, monkeypatch):
    db = _mock_neo4j(monkeypatch, {"duplicado": True})
    llamado = []
    monkeypatch.setattr(reputacion, "recalcular_score", lambda *a, **k: llamado.append(a))

    r = cliente.post("/api/reportes", json={
        "victima": VICTIMA,
        "numero_reportado": NUM,
        "reportante_usuario_id": "USR-00001",
        "categoria": "ROBOCALL_MUDA",
    })
    assert r.status_code == 409
    assert db["reportes"] == []
    assert llamado == []


# ---------- RF-09 / RF-10: calculo de score, categoria predominante y estados ----------
def test_transicion_estados_legitima_sospechosa_fraudulenta(monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch, {
        "conteos": [{"categoria": "ROBOCALL_MUDA", "total": 2}],
    })
    r1 = reputacion.recalcular_score(NUM, motivo="REPORTE")
    assert r1["spam_score"] == 40.0
    assert r1["estado"] == "SOSPECHOSA"
    assert r1["categoria_predominante"] == "ROBOCALL_MUDA"
    assert r1["bloqueado_en_redis"] is False

    db["conteos"].append({"categoria": "FRAUDE_SUPLANTACION", "total": 2})
    r2 = reputacion.recalcular_score(NUM, motivo="REPORTE")
    assert r2["spam_score"] == 90.0
    assert r2["estado"] == "FRAUDULENTA"
    # Empate 2 vs 2: gana FRAUDE_SUPLANTACION por mayor peso
    assert r2["categoria_predominante"] == "FRAUDE_SUPLANTACION"
    assert r2["bloqueado_en_redis"] is True


def test_integracion_p2_notificar_rafaga_recalcula_score(monkeypatch, redis_falso):
    _mock_neo4j(monkeypatch, {
        "min_confianza_troncal": 30.0,
        "min_confianza_prefijo": 40.0,
    })
    redis_falso.set(f"ultracortas:{NUM}", 10, ex=600)
    trafico.notificar_rafaga(NUM)

    # 35 pts rafaga + 10 troncal baja + 5 prefijo bajo = 50.0 -> SOSPECHOSA
    assert redis_falso.exists(f"bloqueo:{NUM}") == 0

    redis_falso.set(f"ultracortas:{NUM}", 10, ex=600)
    _mock_neo4j(monkeypatch, {
        "conteos": [{"categoria": "ROBOCALL_MUDA", "total": 2}],
    })
    trafico.notificar_rafaga(NUM)
    assert redis_falso.exists(f"bloqueo:{NUM}") == 1


# ---------- RF-11: bloqueo en Redis con TTL, idx:bloqueos y cruce con P2 ----------
def test_bloqueo_redis_con_ttl_indice_y_cruce_validar(monkeypatch, redis_falso):
    _mock_neo4j(monkeypatch, {
        "conteos": [{"categoria": "FRAUDE_SUPLANTACION", "total": 3}],
    })
    # Entrada vencida previa en idx:bloqueos debe limpiarse
    redis_falso.zadd("idx:bloqueos", {"573009999999": int(time.time()) - 100})

    res = reputacion.recalcular_score(NUM, motivo="REPORTE")
    assert res["estado"] == "FRAUDULENTA"
    assert res["bloqueado_en_redis"] is True

    datos_hash = redis_falso.hgetall(f"bloqueo:{NUM}")
    assert datos_hash["motivo"] == "REPORTE"
    assert datos_hash["categoria"] == "FRAUDE_SUPLANTACION"
    assert float(datos_hash["score"]) == 75.0
    assert 0 < redis_falso.ttl(f"bloqueo:{NUM}") <= reputacion.TTL_BLOQUEO

    assert redis_falso.zscore("idx:bloqueos", "573009999999") is None
    assert redis_falso.zscore("idx:bloqueos", NUM) > int(time.time())

    # Verificacion cruzada con motor en tiempo real (P2)
    validacion = trafico.validar_llamada(NUM)
    assert validacion["decision"] == "BLOQUEAR"
    assert validacion["motivo"] == "BLOQUEO_TEMPORAL"
    assert 0 < validacion["ttl_restante"] <= reputacion.TTL_BLOQUEO


# ---------- Proteccion whitelist ----------
def test_whitelist_protege_contra_bloqueo_y_propagacion(monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch, {
        "conteos": [{"categoria": "FRAUDE_SUPLANTACION", "total": 4}],
    })
    redis_falso.set(f"whitelist:{NUM}", "1")

    res = reputacion.recalcular_score(NUM, motivo="REPORTE")
    assert res["en_whitelist"] is True
    assert res["estado"] == "LEGITIMA"
    assert res["bloqueado_en_redis"] is False
    assert res["lineas_propagadas"] == 0
    assert redis_falso.exists(f"bloqueo:{NUM}") == 0
    assert db["propagaciones"] == []


# ---------- RF-12: propagacion y Pub/Sub ----------
def test_propagacion_publica_evento_pubsub(monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch, {
        "conteos": [{"categoria": "FRAUDE_SUPLANTACION", "total": 3}],
    })
    pubsub = redis_falso.pubsub()
    pubsub.subscribe("alertas:propagacion")
    pubsub.get_message()  # descarta mensaje de suscripcion

    res = reputacion.recalcular_score(NUM, motivo="REPORTE")
    assert res["lineas_propagadas"] == 4
    assert db["propagaciones"] == [NUM]

    mensaje = pubsub.get_message()
    assert mensaje is not None
    assert mensaje["type"] == "message"
    payload = json.loads(mensaje["data"])
    assert payload["numero_origen"] == NUM
    assert payload["lineas_afectadas"] == 4
    assert payload["prefijos"] == ["57300"]
    assert payload["campanas"] == ["CAMP-01"]


# ---------- Fail-open si Redis cae ----------
def test_fail_open_si_redis_cae_en_recalculo(monkeypatch):
    class RedisRoto:
        def exists(self, *a, **k):
            raise redis.ConnectionError("caido")

        def get(self, *a, **k):
            raise redis.ConnectionError("caido")

        def pipeline(self, *a, **k):
            raise redis.ConnectionError("caido")

        def publish(self, *a, **k):
            raise redis.ConnectionError("caido")

        def scan_iter(self, *a, **k):
            raise redis.ConnectionError("caido")

    monkeypatch.setattr(reputacion, "redis_client", RedisRoto())
    _mock_neo4j(monkeypatch, {
        "conteos": [{"categoria": "FRAUDE_SUPLANTACION", "total": 3}],
    })
    res = reputacion.recalcular_score(NUM, motivo="REPORTE")
    assert res["estado"] == "FRAUDULENTA"
    assert res["bloqueado_en_redis"] is False
    assert res["lineas_propagadas"] == 4


# ---------- Endpoints de consulta y recalculo ----------
def test_endpoints_consulta_reportes_y_reputacion(cliente, monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch, {
        "score_previo": 80.0,
        "estado_previo": "FRAUDULENTA",
        "categoria_previa": "ROBOCALL_MUDA",
        "conteos": [{"categoria": "ROBOCALL_MUDA", "total": 4}],
        "reportes": [{
            "reporte_id": "REP-00001",
            "victima": VICTIMA,
            "numero_reportado": NUM,
            "reportante_usuario_id": "USR-1",
            "categoria": "ROBOCALL_MUDA",
            "comentario": "Muda",
            "fecha_reporte": "2026-12-05T14:00:00-05:00",
            "estado": "VALIDO",
        }],
    })
    redis_falso.hset(f"bloqueo:{NUM}", mapping={"motivo": "REPORTE", "score": "80.0"})
    redis_falso.expire(f"bloqueo:{NUM}", 3600)

    r_rep = cliente.get(f"/api/reportes/{NUM}")
    assert r_rep.status_code == 200
    assert len(r_rep.json()) == 1

    r_status = cliente.get(f"/api/reputacion/{NUM}")
    assert r_status.status_code == 200
    assert r_status.json()["bloqueado_en_redis"] is True
    assert 0 < r_status.json()["ttl_bloqueo"] <= 3600

    r_rec = cliente.post(f"/api/reputacion/{NUM}/recalcular", json={"motivo": "MANUAL"})
    assert r_rec.status_code == 200
    assert r_rec.json()["estado"] == "FRAUDULENTA"

    db["existe_linea"] = False
    r_404 = cliente.get("/api/reputacion/573999999999")
    assert r_404.status_code == 404


def test_propagar_sospecha_excluye_whitelist(monkeypatch, redis_falso):
    capturados = []

    def fake_ejecutar(query, params=None):
        if "AS lineas_afectadas" in query:
            capturados.append((query, params))
            return [{"lineas_afectadas": 2, "prefijos": ["57300"], "campanas": []}]
        return []

    monkeypatch.setattr(reputacion, "ejecutar", fake_ejecutar)
    redis_falso.set("whitelist:573001112222", "APE-001")
    redis_falso.set("whitelist:573003334444", "APE-002")

    res = reputacion.propagar_sospecha(NUM, 85.0, "FRAUDE_SUPLANTACION")
    assert res["lineas_afectadas"] == 2
    assert len(capturados) == 1
    query, params = capturados[0]
    assert "NOT vecino_p.numero IN $whitelist" in query
    assert "NOT vecino_c.numero IN $whitelist" in query
    assert set(params["whitelist"]) == {"573001112222", "573003334444"}

    # Si Redis falla al leer scan_iter, propaga con whitelist=[] (fail-open)
    class RedisScanRoto:
        def scan_iter(self, *a, **k):
            raise redis.ConnectionError("caido")

        def publish(self, *a, **k):
            raise redis.ConnectionError("caido")

    monkeypatch.setattr(reputacion, "redis_client", RedisScanRoto())
    reputacion.propagar_sospecha(NUM, 85.0, "FRAUDE_SUPLANTACION")
    assert capturados[1][1]["whitelist"] == []
