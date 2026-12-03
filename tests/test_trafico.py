"""Pruebas del modulo de trafico. Usan fakeredis y mocks: no requieren Docker."""
import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import llamadas
from app.services import cdr as servicio_cdr
from app.services import trafico

NUM = "573001234567"


@pytest.fixture(autouse=True)
def redis_falso(monkeypatch):
    falso = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(trafico, "redis_client", falso)
    return falso


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(llamadas.router)
    return TestClient(app)


# ---------- RF-02: orden estricto ----------
def test_numero_limpio_se_permite():
    r = trafico.validar_llamada(NUM)
    assert r["decision"] == "PERMITIR" and r["motivo"] == "OK"


def test_bloqueo_temporal(redis_falso):
    redis_falso.hset(f"bloqueo:{NUM}", mapping={"motivo": "SPAM", "score": 90})
    redis_falso.expire(f"bloqueo:{NUM}", 86400)
    r = trafico.validar_llamada(NUM)
    assert r["decision"] == "BLOQUEAR" and r["motivo"] == "BLOQUEO_TEMPORAL"
    assert 0 < r["ttl_restante"] <= 86400


def test_cuarentena(redis_falso):
    redis_falso.set(f"cuarentena:{NUM}", "RATE_LIMIT", ex=1800)
    assert trafico.validar_llamada(NUM)["motivo"] == "CUARENTENA"


def test_whitelist_gana_sobre_bloqueo_y_cuarentena(redis_falso):
    redis_falso.set(f"whitelist:{NUM}", "1")
    redis_falso.hset(f"bloqueo:{NUM}", mapping={"motivo": "SPAM"})
    redis_falso.set(f"cuarentena:{NUM}", "RATE_LIMIT")
    r = trafico.validar_llamada(NUM)
    assert r["decision"] == "PERMITIR" and r["motivo"] == "WHITELIST"


def test_bloqueo_gana_sobre_cuarentena(redis_falso):
    redis_falso.hset(f"bloqueo:{NUM}", mapping={"motivo": "SPAM"})
    redis_falso.set(f"cuarentena:{NUM}", "RATE_LIMIT")
    assert trafico.validar_llamada(NUM)["motivo"] == "BLOQUEO_TEMPORAL"


# ---------- RF-15 / RF-16 / RF-17 ----------
def test_rate_limit_dispara_cuarentena_con_ttl(redis_falso, monkeypatch):
    monkeypatch.setattr(trafico, "LIMITE_LLAMADAS_MINUTO", 3)
    for _ in range(3):
        assert trafico.validar_llamada(NUM)["decision"] == "PERMITIR"
    r = trafico.validar_llamada(NUM)  # la 4ta supera el limite
    assert r["decision"] == "BLOQUEAR" and r["motivo"] == "RATE_LIMIT"
    ttl = redis_falso.ttl(f"cuarentena:{NUM}")
    assert 0 < ttl <= trafico.TTL_CUARENTENA          # RF-17: expira sola
    assert trafico.validar_llamada(NUM)["motivo"] == "CUARENTENA"


def test_contador_tiene_ttl_120(redis_falso):
    trafico.contar_llamada(NUM)
    clave = next(redis_falso.scan_iter(f"rate:{NUM}:*"))
    assert 0 < redis_falso.ttl(clave) <= 120


def test_whitelist_no_cuenta_rate(redis_falso):
    redis_falso.set(f"whitelist:{NUM}", "1")
    trafico.validar_llamada(NUM)
    assert list(redis_falso.scan_iter("rate:*")) == []


def test_fail_open_si_redis_cae(monkeypatch):
    import redis

    class Roto:
        def pipeline(self, *a, **k):
            raise redis.ConnectionError("caido")

    monkeypatch.setattr(trafico, "redis_client", Roto())
    assert trafico.validar_llamada(NUM)["motivo"] == "REDIS_NO_DISPONIBLE"


# ---------- ultracortas ----------
def test_ultracortas_ttl_fijo_desde_la_primera(redis_falso):
    assert trafico.registrar_ultracorta(NUM) == 1
    assert trafico.registrar_ultracorta(NUM) == 2
    assert 0 < redis_falso.ttl(f"ultracortas:{NUM}") <= 600


# ---------- API ----------
def test_endpoint_validar_bloqueado_guarda_cdr(cliente, redis_falso, monkeypatch):
    guardados = []
    monkeypatch.setattr(servicio_cdr, "guardar_cdr_bloqueado", lambda *a: guardados.append(a))
    redis_falso.hset(f"bloqueo:{NUM}", mapping={"motivo": "SPAM"})
    r = cliente.post("/api/llamadas/validar", json={"origen": NUM, "destino": "573109876543"})
    assert r.status_code == 200 and r.json()["decision"] == "BLOQUEAR"
    assert guardados and guardados[0][0] == NUM


def test_endpoint_validar_permitido_no_guarda_cdr(cliente, monkeypatch):
    guardados = []
    monkeypatch.setattr(servicio_cdr, "guardar_cdr_bloqueado", lambda *a: guardados.append(a))
    r = cliente.post("/api/llamadas/validar", json={"origen": NUM, "destino": "573109876543"})
    assert r.json()["decision"] == "PERMITIR" and guardados == []


def test_endpoint_validar_rechaza_numero_invalido(cliente):
    r = cliente.post("/api/llamadas/validar", json={"origen": "abc", "destino": NUM})
    assert r.status_code == 422


def test_cdr_ultracorta_alerta_al_llegar_al_umbral(cliente, monkeypatch):
    monkeypatch.setattr(servicio_cdr, "troncal_existe", lambda t: True)
    monkeypatch.setattr(servicio_cdr, "guardar_cdr", lambda *a, **k: "CDR-TEST")
    avisos = []
    monkeypatch.setattr(trafico, "notificar_rafaga", lambda n: avisos.append(n))
    monkeypatch.setattr(trafico, "UMBRAL_ULTRACORTAS", 3)
    cuerpo = {"origen": NUM, "destino": "573109876543", "troncal_id": "TR-001",
              "duracion_segundos": 2, "estado_contestacion": "CONTESTADA"}
    respuestas = [cliente.post("/api/llamadas/cdr", json=cuerpo).json() for _ in range(4)]
    assert [x["alerta_rafaga"] for x in respuestas] == [False, False, True, False]
    assert avisos == [NUM]  # una sola notificacion por ventana


def test_cdr_larga_o_bloqueada_no_cuenta_ultracorta(cliente, monkeypatch, redis_falso):
    monkeypatch.setattr(servicio_cdr, "troncal_existe", lambda t: True)
    monkeypatch.setattr(servicio_cdr, "guardar_cdr", lambda *a, **k: "CDR-TEST")
    base = {"origen": NUM, "destino": "573109876543", "troncal_id": "TR-001"}
    r1 = cliente.post("/api/llamadas/cdr", json={
        **base, "duracion_segundos": 120, "estado_contestacion": "CONTESTADA",
    })
    r2 = cliente.post("/api/llamadas/cdr", json={
        **base, "duracion_segundos": 0, "estado_contestacion": "NO_CONTESTADA",
        "resultado_validacion": "BLOQUEADO",
    })
    assert r1.status_code == 201 and r2.status_code == 201
    assert redis_falso.get(f"ultracortas:{NUM}") is None


def test_cdr_troncal_inexistente_404(cliente, monkeypatch):
    monkeypatch.setattr(servicio_cdr, "troncal_existe", lambda t: False)
    r = cliente.post("/api/llamadas/cdr", json={
        "origen": NUM, "destino": "573109876543", "troncal_id": "TR-XXX",
        "duracion_segundos": 10, "estado_contestacion": "CONTESTADA"})
    assert r.status_code == 404


def test_bloqueo_y_cuarentena_sin_ttl_devuelven_none(redis_falso):
    redis_falso.hset(f"bloqueo:{NUM}", mapping={"motivo": "SPAM"})
    r_bloqueo = trafico.validar_llamada(NUM)
    assert r_bloqueo == {"decision": "BLOQUEAR", "motivo": "BLOQUEO_TEMPORAL", "ttl_restante": None}

    redis_falso.delete(f"bloqueo:{NUM}")
    redis_falso.set(f"cuarentena:{NUM}", "RATE_LIMIT")
    r_cuarentena = trafico.validar_llamada(NUM)
    assert r_cuarentena == {"decision": "BLOQUEAR", "motivo": "CUARENTENA", "ttl_restante": None}


def test_cdr_ultracorta_fail_open_si_redis_cae(cliente, monkeypatch):
    import redis

    class Roto:
        def pipeline(self, *a, **k):
            raise redis.ConnectionError("caido")

    monkeypatch.setattr(trafico, "redis_client", Roto())
    monkeypatch.setattr(servicio_cdr, "troncal_existe", lambda t: True)
    monkeypatch.setattr(servicio_cdr, "guardar_cdr", lambda *a, **k: "CDR-TEST")

    r = cliente.post("/api/llamadas/cdr", json={
        "origen": NUM, "destino": "573109876543", "troncal_id": "TR-001",
        "duracion_segundos": 2, "estado_contestacion": "CONTESTADA",
    })
    assert r.status_code == 201
    assert r.json() == {"cdr_id": "CDR-TEST", "ultracortas_en_ventana": None, "alerta_rafaga": False}


def test_validar_y_cdr_rechazan_origen_igual_destino(cliente):
    r_val = cliente.post("/api/llamadas/validar", json={"origen": NUM, "destino": NUM})
    r_cdr = cliente.post("/api/llamadas/cdr", json={
        "origen": NUM, "destino": NUM, "troncal_id": "TR-001",
        "duracion_segundos": 5, "estado_contestacion": "CONTESTADA",
    })
    assert r_val.status_code == 422
    assert r_cdr.status_code == 422


def test_cdr_rechaza_combinaciones_invalidas_estado_duracion(cliente):
    base = {"origen": NUM, "destino": "573109876543", "troncal_id": "TR-001"}
    r1 = cliente.post("/api/llamadas/cdr", json={
        **base, "duracion_segundos": 10, "estado_contestacion": "NO_CONTESTADA",
    })
    r2 = cliente.post("/api/llamadas/cdr", json={
        **base, "duracion_segundos": 5, "estado_contestacion": "NO_CONTESTADA",
        "resultado_validacion": "BLOQUEADO",
    })
    r3 = cliente.post("/api/llamadas/cdr", json={
        **base, "duracion_segundos": 0, "estado_contestacion": "CONTESTADA",
        "resultado_validacion": "BLOQUEADO",
    })
    assert r1.status_code == 422
    assert r2.status_code == 422
    assert r3.status_code == 422


def test_guardar_cdr_normaliza_zona_horaria(monkeypatch):
    from datetime import datetime, timezone

    capturados = []

    def fake_ejecutar(query, params):
        capturados.append(params)
        return [{"cdr_id": params["cdr_id"]}]

    monkeypatch.setattr(servicio_cdr, "ejecutar", fake_ejecutar)

    naive = datetime(2026, 11, 20, 10, 0, 0)
    servicio_cdr.guardar_cdr(NUM, "573109876543", "TR-001", 10, "CONTESTADA", "PERMITIDO", "NORMAL", naive)
    assert capturados[-1]["fecha"].tzinfo == servicio_cdr.ZONA

    aware = datetime(2026, 11, 20, 15, 0, 0, tzinfo=timezone.utc)
    servicio_cdr.guardar_cdr(NUM, "573109876543", "TR-001", 10, "CONTESTADA", "PERMITIDO", "NORMAL", aware)
    assert capturados[-1]["fecha"].tzinfo == timezone.utc


def test_guardar_cdr_bloqueado_mapea_tipo_y_no_lanza_excepcion(monkeypatch):
    llamadas_guardar = []
    monkeypatch.setattr(servicio_cdr, "guardar_cdr", lambda *a: llamadas_guardar.append(a) or "CDR-1")

    servicio_cdr.guardar_cdr_bloqueado(NUM, "573109876543", None, "RATE_LIMIT")
    servicio_cdr.guardar_cdr_bloqueado(NUM, "573109876543", "TR-001", "BLOQUEO_TEMPORAL")
    assert llamadas_guardar[0][6] == "ROBOCALL"
    assert llamadas_guardar[1][6] == "SPAM"

    def falla(*a):
        raise RuntimeError("Neo4j caido")

    monkeypatch.setattr(servicio_cdr, "guardar_cdr", falla)
    servicio_cdr.guardar_cdr_bloqueado(NUM, "573109876543", None, "CUARENTENA")