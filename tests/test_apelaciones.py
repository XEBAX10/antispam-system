"""Pruebas de apelaciones, whitelist y reportes operativos (P4). Usan fakeredis y mocks: no requieren Docker."""
import time
from datetime import date

import fakeredis
import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import apelaciones as router_apelaciones
from app.routers import informes as router_informes
from app.services import apelaciones, informes, trafico

NUM = "573331234567"
USR = "USR-00001"


@pytest.fixture(autouse=True)
def redis_falso(monkeypatch):
    falso = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(apelaciones, "redis_client", falso)
    monkeypatch.setattr(informes, "redis_client", falso)
    monkeypatch.setattr(trafico, "redis_client", falso)
    return falso


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(router_apelaciones.router)
    app.include_router(router_informes.router)
    return TestClient(app)


def _mock_neo4j(monkeypatch, **cambios):
    """Simula Neo4j en memoria para las consultas de apelaciones."""
    db = {
        "existe_linea": True, "estado_linea": "FRAUDULENTA", "spam_score": 92.0,
        "categoria_predominante": "ROBOCALL_MUDA",
        "existe_usuario": True, "apelaciones": {}, "reportes_validos": 5, "campanas": 1,
    }
    db.update(cambios)

    def fake_ejecutar(query, params=None):
        params = params or {}
        if "AS pendientes" in query:
            pendientes = sum(1 for a in db["apelaciones"].values() if a["estado"] == "PENDIENTE")
            return [{
                "existe_linea": db["existe_linea"], "estado_linea": db["estado_linea"],
                "spam_score": db["spam_score"], "existe_usuario": db["existe_usuario"],
                "pendientes": pendientes,
            }]
        if "CREATE (a:Apelacion" in query:
            nodo = {
                "apelacion_id": params["apelacion_id"], "motivo": params["motivo"],
                "evidencia_url": params["evidencia_url"],
                "evidencia_descripcion": params["evidencia_descripcion"],
                "estado": "PENDIENTE", "fecha_solicitud": "2026-12-07T10:00:00-05:00",
                "estado_linea_al_apelar": db["estado_linea"], "score_al_apelar": db["spam_score"],
                "categoria_al_apelar": db["categoria_predominante"],
                "reportes_al_apelar": db["reportes_validos"],
                "campanas_al_apelar": db["campanas"],
            }
            db["apelaciones"][params["apelacion_id"]] = nodo
            return [{"apelacion": nodo, "numero": NUM, "usuario_id": params["usuario_id"]}]
        if "SET a.estado = 'APROBADA'" in query:
            nodo = db["apelaciones"].get(params["apelacion_id"])
            if not nodo or nodo["estado"] != "PENDIENTE":
                return []
            nodo.update(estado="APROBADA", responsable_id=params["responsable_id"],
                        justificacion_resolucion=params["justificacion"],
                        fecha_resolucion="2026-12-07T11:00:00-05:00")
            db["estado_linea"], db["spam_score"], db["categoria_predominante"] = "LEGITIMA", 0.0, None
            descartados, db["reportes_validos"] = db["reportes_validos"], 0
            campanas, db["campanas"] = db["campanas"], 0
            return [{"apelacion": nodo, "numero": NUM, "usuario_id": USR,
                     "reportes_descartados": descartados, "campanas_retiradas": campanas,
                     "linea_anterior": {"estado": "FRAUDULENTA", "spam_score": 92.0,
                                        "categoria_predominante": "ROBOCALL_MUDA"},
                     "reportes_previos": [{"reporte_id": f"REP-{i}", "estado": "VALIDO"}
                                           for i in range(descartados)],
                     "campanas_previas": [f"CAMP-{i}" for i in range(campanas)]}]
        if "SET a.estado = 'PENDIENTE'" in query:
            nodo = db["apelaciones"].get(params["apelacion_id"])
            if not nodo or nodo["estado"] != "APROBADA":
                return []
            nodo.update(estado="PENDIENTE", responsable_id=None,
                        justificacion_resolucion=None, fecha_resolucion=None)
            db["estado_linea"] = params["linea_anterior"]["estado"]
            db["spam_score"] = params["linea_anterior"]["spam_score"]
            db["categoria_predominante"] = params["linea_anterior"]["categoria_predominante"]
            db["reportes_validos"] = len(params["reportes_previos"])
            db["campanas"] = len(params["campanas_previas"])
            return [{"apelacion_id": nodo["apelacion_id"]}]
        if "SET a.estado = 'RECHAZADA'" in query:
            nodo = db["apelaciones"].get(params["apelacion_id"])
            if not nodo or nodo["estado"] != "PENDIENTE":
                return []
            nodo.update(estado="RECHAZADA", responsable_id=params["responsable_id"],
                        justificacion_resolucion=params["justificacion"])
            return [{"apelacion": nodo, "numero": NUM, "usuario_id": USR}]
        if "MATCH (a:Apelacion {apelacion_id: $apelacion_id})" in query:
            nodo = db["apelaciones"].get(params["apelacion_id"])
            return [{"apelacion": nodo, "numero": NUM, "usuario_id": USR}] if nodo else []
        if "MATCH (a:Apelacion)" in query:
            return [{"apelacion": a, "numero": NUM, "usuario_id": USR} for a in db["apelaciones"].values()
                    if params["estado"] is None or a["estado"] == params["estado"]]
        return []

    monkeypatch.setattr(apelaciones, "ejecutar", fake_ejecutar)
    return db


def _bloquear(r, numero=NUM, ttl=86400):
    r.hset(f"bloqueo:{numero}", mapping={"motivo": "REPORTE", "score": "92.0", "categoria": "ROBOCALL_MUDA"})
    r.expire(f"bloqueo:{numero}", ttl)
    r.zadd("idx:bloqueos", {numero: int(time.time()) + ttl})


def _radicar(cliente):
    return cliente.post("/api/apelaciones", json={
        "numero": NUM, "usuario_id": USR,
        "motivo": "Es la linea de atencion del banco",
        "evidencia_url": "https://ejemplo.com/certificado.pdf",
        "evidencia_descripcion": "Certificado de la operadora",
    })


# ---------- RF-13: radicar apelacion ----------
def test_radicar_apelacion_queda_pendiente(cliente, monkeypatch):
    _mock_neo4j(monkeypatch)
    r = _radicar(cliente)
    assert r.status_code == 201
    datos = r.json()
    assert datos["apelacion_id"].startswith("APE-")
    assert datos["estado"] == "PENDIENTE"
    assert datos["numero"] == NUM


def test_no_se_puede_apelar_linea_sin_sancion(cliente, monkeypatch):
    _mock_neo4j(monkeypatch, estado_linea="LEGITIMA", spam_score=0.0)
    assert _radicar(cliente).status_code == 409


def test_linea_legitima_pero_bloqueada_en_redis_si_puede_apelar(cliente, monkeypatch, redis_falso):
    _mock_neo4j(monkeypatch, estado_linea="LEGITIMA")
    redis_falso.set(f"cuarentena:{NUM}", "RATE_LIMIT", ex=1800)
    assert _radicar(cliente).status_code == 201


def test_apelacion_pendiente_duplicada_409(cliente, monkeypatch):
    _mock_neo4j(monkeypatch)
    assert _radicar(cliente).status_code == 201
    assert _radicar(cliente).status_code == 409


def test_linea_o_usuario_inexistente_404(cliente, monkeypatch):
    _mock_neo4j(monkeypatch, existe_linea=False)
    assert _radicar(cliente).status_code == 404
    _mock_neo4j(monkeypatch, existe_usuario=False)
    assert _radicar(cliente).status_code == 404


def test_datos_invalidos_422(cliente):
    r = cliente.post("/api/apelaciones", json={"numero": "abc", "usuario_id": USR, "motivo": "x"})
    assert r.status_code == 422


# ---------- RF-14: resolver apelacion ----------
def test_aprobar_limpia_redis_agrega_whitelist_y_restaura_score(cliente, monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch)
    _bloquear(redis_falso)
    redis_falso.set(f"cuarentena:{NUM}", "RATE_LIMIT", ex=1800)
    redis_falso.set(f"ultracortas:{NUM}", 7, ex=600)

    apelacion_id = _radicar(cliente).json()["apelacion_id"]
    r = cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json={
        "decision": "APROBADA", "responsable_id": "ADMIN-01",
        "justificacion": "Se verifico con la operadora",
    })
    assert r.status_code == 200
    datos = r.json()

    # Auditoria
    assert datos["estado"] == "APROBADA"
    assert datos["responsable_id"] == "ADMIN-01"
    assert datos["justificacion_resolucion"] == "Se verifico con la operadora"
    assert datos["fecha_resolucion"] is not None
    # Redis
    assert redis_falso.exists(f"bloqueo:{NUM}", f"cuarentena:{NUM}", f"ultracortas:{NUM}") == 0
    assert redis_falso.zscore("idx:bloqueos", NUM) is None
    assert redis_falso.get(f"whitelist:{NUM}") == apelacion_id
    # Neo4j
    assert db["spam_score"] == 0.0
    assert db["estado_linea"] == "LEGITIMA"
    assert datos["acciones"]["reportes_descartados"] == 5


def test_despues_de_aprobar_la_llamada_se_permite_por_whitelist(cliente, monkeypatch, redis_falso):
    """Integracion con P2: RF-02 revisa whitelist primero."""
    _mock_neo4j(monkeypatch)
    _bloquear(redis_falso)
    assert trafico.validar_llamada(NUM)["decision"] == "BLOQUEAR"

    apelacion_id = _radicar(cliente).json()["apelacion_id"]
    cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json={
        "decision": "APROBADA", "responsable_id": "ADMIN-01", "justificacion": "Linea del banco",
    })
    _bloquear(redis_falso)  # aunque P3 la volviera a bloquear, la whitelist gana
    r = trafico.validar_llamada(NUM)
    assert r["decision"] == "PERMITIR"
    assert r["motivo"] == "WHITELIST"


def test_rechazar_no_toca_redis(cliente, monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch)
    _bloquear(redis_falso)
    apelacion_id = _radicar(cliente).json()["apelacion_id"]
    r = cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json={
        "decision": "RECHAZADA", "responsable_id": "ADMIN-02", "justificacion": "No presento pruebas",
    })
    assert r.status_code == 200
    assert r.json()["estado"] == "RECHAZADA"
    assert redis_falso.exists(f"bloqueo:{NUM}") == 1
    assert redis_falso.exists(f"whitelist:{NUM}") == 0
    assert db["estado_linea"] == "FRAUDULENTA"


def test_no_se_resuelve_dos_veces_y_404(cliente, monkeypatch):
    _mock_neo4j(monkeypatch)
    apelacion_id = _radicar(cliente).json()["apelacion_id"]
    cuerpo = {"decision": "RECHAZADA", "responsable_id": "ADMIN-02", "justificacion": "Sin pruebas"}
    assert cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json=cuerpo).status_code == 200
    assert cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json=cuerpo).status_code == 409
    assert cliente.put("/api/apelaciones/APE-NOEXISTE/resolver", json=cuerpo).status_code == 404


def test_redis_caido_al_aprobar_503_y_sigue_pendiente(cliente, monkeypatch):
    db = _mock_neo4j(monkeypatch)
    apelacion_id = _radicar(cliente).json()["apelacion_id"]

    def falla(*args, **kwargs):
        raise redis.ConnectionError("Redis caido")

    monkeypatch.setattr(apelaciones, "limpiar_sanciones_y_agregar_whitelist", falla)
    r = cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json={
        "decision": "APROBADA", "responsable_id": "ADMIN-01", "justificacion": "Linea del banco",
    })
    assert r.status_code == 503
    assert db["apelaciones"][apelacion_id]["estado"] == "PENDIENTE"
    assert db["estado_linea"] == "FRAUDULENTA"
    assert db["spam_score"] == 92.0
    assert db["categoria_predominante"] == "ROBOCALL_MUDA"
    assert db["reportes_validos"] == 5
    assert db["campanas"] == 1


def test_listar_filtrando_por_estado(cliente, monkeypatch):
    _mock_neo4j(monkeypatch)
    _radicar(cliente)
    assert len(cliente.get("/api/apelaciones?estado=PENDIENTE").json()) == 1
    assert len(cliente.get("/api/apelaciones?estado=APROBADA").json()) == 0


# ---------- RF-18: cuarentena y reputacion ----------
def test_reporte_cuarentena_cruza_redis_con_neo4j(cliente, monkeypatch, redis_falso):
    _bloquear(redis_falso, NUM, ttl=3600)
    redis_falso.zadd("idx:bloqueos", {"573330000000": int(time.time()) - 10})  # ya vencido
    redis_falso.set("cuarentena:573009999999", "RATE_LIMIT", ex=1800)

    def fake_ejecutar(query, params=None):
        if "l.numero IN $numeros" in query:
            assert "573330000000" not in params["numeros"]  # se limpio con ZREMRANGEBYSCORE
            return [
                {"numero": NUM, "estado": "FRAUDULENTA", "spam_score": 92.0,
                 "categoria_predominante": "ROBOCALL_MUDA", "campanas": ["CAMP-01"], "total_reportes": 8},
                {"numero": "573009999999", "estado": "LEGITIMA", "spam_score": 0.0,
                 "categoria_predominante": None, "campanas": [], "total_reportes": 0},
            ]
        return [{"numero": "573240000001", "estado": "FRAUDULENTA", "spam_score": 80.0,
                 "categoria_predominante": "COBRANZA", "campanas": ["CAMP-05"], "total_reportes": 3}]

    monkeypatch.setattr(informes, "ejecutar", fake_ejecutar)
    datos = cliente.get("/api/reportes-operativos/cuarentena-reputacion").json()

    assert datos["resumen"]["total_lineas"] == 3
    assert datos["resumen"]["bloqueadas_en_redis"] == 1
    assert datos["resumen"]["en_cuarentena"] == 1
    primera = datos["lineas"][0]
    assert primera["numero"] == NUM
    assert primera["bloqueado"] is True
    assert 0 < primera["ttl_bloqueo_seg"] <= 3600
    assert primera["tiempo_restante_bloqueo"].startswith(("0h", "1h"))
    assert datos["lineas"][-1]["bloqueado"] is False  # solo score critico


# ---------- RF-19: impacto ----------
def test_reporte_impacto_calcula_efectividad_y_tiempo(cliente, monkeypatch):
    monkeypatch.setattr(informes, "ejecutar", lambda q, p=None: [
        {"categoria": "ROBOCALL_MUDA", "total": 100, "interceptadas": 20,
         "contestadas": 50, "segundos_perdidos": 7200},
        {"categoria": "COBRANZA", "total": 50, "interceptadas": 25,
         "contestadas": 10, "segundos_perdidos": 1800},
    ])
    datos = cliente.get("/api/reportes-operativos/impacto").json()
    assert datos["total"]["llamadas_maliciosas"] == 150
    assert datos["total"]["tasa_efectividad_bloqueo"] == 30.0
    assert datos["total"]["tiempo_perdido_horas"] == 2.5
    assert datos["por_categoria"][0]["no_contestadas"] == 30
    assert datos["por_categoria"][1]["tasa_efectividad_bloqueo"] == 50.0


def test_impacto_rango_invertido_400(cliente):
    r = cliente.get("/api/reportes-operativos/impacto?desde=2026-12-10&hasta=2026-12-01")
    assert r.status_code == 400


# ---------- RF-20: rango de fechas ----------
def test_reporte_rango_rellena_dias_y_separa_robocall(cliente, monkeypatch):
    def fake_ejecutar(query, params=None):
        assert params["desde"].isoformat().startswith("2026-12-01T00:00:00-05:00")
        assert params["hasta"].isoformat().startswith("2026-12-04T00:00:00-05:00")  # hasta incluido
        if "AS robocall" in query:
            return [{"dia": "2026-12-01", "robocall": 30, "spam_humano": 10, "bloqueadas": 5}]
        if "AS reportes_robocall" in query:
            return [{"dia": "2026-12-03", "reportes_robocall": 2, "reportes_spam_humano": 4}]
        return [{"numero": NUM, "estado": "FRAUDULENTA", "categoria_predominante": "ROBOCALL_MUDA",
                 "llamadas": 30, "victimas": 12}]

    monkeypatch.setattr(informes, "ejecutar", fake_ejecutar)
    datos = cliente.get("/api/reportes-operativos/rango-fechas?desde=2026-12-01&hasta=2026-12-03").json()
    assert len(datos["historial_diario"]) == 3
    assert datos["historial_diario"][1]["robocall"] == 0
    assert datos["resumen"]["porcentaje_robocall"] == 75.0
    assert datos["resumen"]["reportes_spam_humano"] == 4
    assert datos["top_atacantes"][0]["numero"] == NUM


def test_rango_mayor_a_un_anio_400(cliente):
    r = cliente.get("/api/reportes-operativos/rango-fechas?desde=2024-01-01&hasta=2026-01-01")
    assert r.status_code == 400


def test_formatear_segundos():
    assert informes.formatear_segundos(86399) == "23h 59m 59s"
    assert informes.formatear_segundos(-2) is None
    assert date(2026, 12, 1) == informes.a_fecha_hora(date(2026, 12, 1)).date()


# ---------- Regresiones de validacion, concurrencia, limites y zona horaria ----------
def test_radicar_sin_evidencia_422(cliente):
    r = cliente.post("/api/apelaciones", json={
        "numero": NUM, "usuario_id": USR,
        "motivo": "Es la linea de atencion del banco",
    })
    assert r.status_code == 422

    r_espacios = cliente.post("/api/apelaciones", json={
        "numero": NUM, "usuario_id": USR,
        "motivo": "     ", "evidencia_url": "https://ejemplo.com/certificado.pdf",
    })
    assert r_espacios.status_code == 422


def test_radicar_redis_caido_en_linea_legitima_503(cliente, monkeypatch):
    _mock_neo4j(monkeypatch, estado_linea="LEGITIMA", spam_score=0.0)

    def falla(*args, **kwargs):
        raise redis.ConnectionError("Redis caido")

    monkeypatch.setattr(apelaciones.redis_client, "exists", falla)
    assert _radicar(cliente).status_code == 503


def test_aprobar_limpia_categoria_y_devuelve_usuario_id(cliente, monkeypatch):
    db = _mock_neo4j(monkeypatch)
    apelacion_id = _radicar(cliente).json()["apelacion_id"]
    r = cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json={
        "decision": "APROBADA", "responsable_id": "ADMIN-01", "justificacion": "Linea del banco",
    })
    assert r.status_code == 200
    assert r.json()["usuario_id"] == USR
    assert db["categoria_predominante"] is None


def test_aprobar_con_resolucion_concurrente_no_toca_redis(cliente, monkeypatch, redis_falso):
    db = _mock_neo4j(monkeypatch)
    _bloquear(redis_falso)
    apelacion_id = _radicar(cliente).json()["apelacion_id"]

    # Simula que otro admin la rechazo justo entre obtener_apelacion y aprobar_apelacion
    orig_obtener = apelaciones.obtener_apelacion

    def obtener_y_simular_carrera(aid):
        res = orig_obtener(aid)
        db["apelaciones"][aid]["estado"] = "RECHAZADA"
        return res

    monkeypatch.setattr(apelaciones, "obtener_apelacion", obtener_y_simular_carrera)
    r = cliente.put(f"/api/apelaciones/{apelacion_id}/resolver", json={
        "decision": "APROBADA", "responsable_id": "ADMIN-01", "justificacion": "Linea del banco",
    })
    assert r.status_code == 409
    assert redis_falso.exists(f"bloqueo:{NUM}") == 1
    assert redis_falso.exists(f"whitelist:{NUM}") == 0


def test_reporte_cuarentena_respeta_limite(cliente, monkeypatch, redis_falso):
    _bloquear(redis_falso, NUM, ttl=3600)
    redis_falso.set("cuarentena:573009999999", "RATE_LIMIT", ex=1800)

    def fake_ejecutar(query, params=None):
        if "l.numero IN $numeros" in query:
            return [
                {"numero": NUM, "estado": "FRAUDULENTA", "spam_score": 92.0,
                 "categoria_predominante": "ROBOCALL_MUDA", "campanas": [], "total_reportes": 8},
                {"numero": "573009999999", "estado": "LEGITIMA", "spam_score": 0.0,
                 "categoria_predominante": None, "campanas": [], "total_reportes": 0},
            ]
        return [{"numero": "573240000001", "estado": "FRAUDULENTA", "spam_score": 80.0,
                 "categoria_predominante": "COBRANZA", "campanas": [], "total_reportes": 3}]

    monkeypatch.setattr(informes, "ejecutar", fake_ejecutar)
    datos = cliente.get("/api/reportes-operativos/cuarentena-reputacion?limite=2").json()
    assert len(datos["lineas"]) == 2
    assert datos["resumen"]["total_lineas"] == 2
    assert all(linea["bloqueado"] or linea["en_cuarentena"] for linea in datos["lineas"])


def test_reporte_rango_normaliza_zona_horaria():
    assert "timezone: '-05:00'" in informes.CYPHER_LLAMADAS_POR_DIA
    assert "timezone: '-05:00'" in informes.CYPHER_REPORTES_POR_DIA
