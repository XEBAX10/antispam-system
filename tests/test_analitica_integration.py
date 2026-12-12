"""Pruebas opt-in de RF-21/RF-22 contra Neo4j y Redis reales.

Ejecutar con los servicios disponibles y `RUN_NEO4J_INTEGRATION=1`.
"""
import os
import uuid

import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.database import ejecutar, redis_client
from app.routers import analitica as router_analitica
from app.services import apelaciones as servicio_apelaciones


@pytest.fixture
def datos_grafo_reales():
    if os.getenv("RUN_NEO4J_INTEGRATION") != "1":
        pytest.skip("Configura RUN_NEO4J_INTEGRATION=1 para usar Neo4j/Redis reales")

    ejecutar("RETURN 1")
    redis_client.ping()

    sufijo = uuid.uuid4().hex.upper()
    ids = {
        "operadora": f"IT-OP-{sufijo}",
        "prefijo": f"IT-PREF-{sufijo}",
        "troncal": f"IT-TR-{sufijo}",
        "campana": f"IT-CAMP-{sufijo}",
        "usuario": f"IT-USER-{sufijo}",
        "apelacion": f"IT-APE-{sufijo}",
        "spam": f"599{sufijo[:9]}",
        "nuevo": f"598{sufijo[:9]}",
        "victimas": [f"597{sufijo[:7]}{i:03d}" for i in range(100)],
    }
    ejecutar("""
        CREATE (o:Operadora {
            operadora_id: $operadora, nombre: 'IT operadora', pais: 'CO',
            nivel_confianza: 50.0, estado: 'ACTIVA'
        })
        CREATE (p:Prefijo {
            codigo: $prefijo, pais: 'CO', region: 'IT', nivel_confianza: 50.0, estado: 'ACTIVO'
        })
        CREATE (t:Troncal {
            troncal_id: $troncal, nombre: 'IT troncal', tipo: 'SIP', ciudad: 'IT', pais: 'CO',
            nivel_confianza: 50.0, politica_trafico: 'PERMITIDO'
        })
        CREATE (c:Campana {
            campana_id: $campana, nombre: 'IT campaña', descripcion: 'Integration test',
            tipo_amenaza: 'VISHING', estado: 'ACTIVA', spam_score: 90.0
        })
        CREATE (spam:Linea {
            numero: $spam, estado: 'FRAUDULENTA', spam_score: 90.0,
            categoria_predominante: 'FRAUDE_SUPLANTACION', pais: 'CO',
            fecha_registro: datetime(), ultima_actualizacion: datetime()
        })
        CREATE (nuevo:Linea {
            numero: $nuevo, estado: 'LEGITIMA', spam_score: 0.0, pais: 'CO'
        })
        CREATE (p)-[:ASIGNADO_A]->(o),
               (t)-[:OPERADA_POR]->(o),
               (spam)-[:PERTENECE_A_PREFIJO]->(p),
               (nuevo)-[:PERTENECE_A_PREFIJO]->(p),
               (spam)-[:SALE_POR]->(t),
               (nuevo)-[:SALE_POR]->(t),
               (spam)-[:MIEMBRO_DE]->(c),
               (nuevo)-[:MIEMBRO_DE]->(c)
        CREATE (usuario:Usuario {usuario_id: $usuario, nombre: 'IT usuario', estado: 'ACTIVO'})
        CREATE (apelacion:Apelacion {
            apelacion_id: $apelacion, estado: 'PENDIENTE', motivo: 'Integration test',
            fecha_solicitud: datetime(), estado_linea_al_apelar: 'FRAUDULENTA', score_al_apelar: 90.0
        })
        CREATE (apelacion)-[:APELA]->(spam), (apelacion)-[:SOLICITADA_POR]->(usuario)
        WITH spam, nuevo
        UNWIND $victimas AS numero_victima
        CREATE (victima:Linea {
            numero: numero_victima, estado: 'LEGITIMA', spam_score: 0.0, pais: 'CO'
        })
        CREATE (victima)-[:REPORTO {
            reporte_id: 'IT-REP-' + numero_victima,
            reportante_usuario_id: 'IT-USER', categoria: 'FRAUDE_SUPLANTACION',
            comentario: 'Integration test', fecha_reporte: datetime(), estado: 'VALIDO'
        }]->(spam)
        CREATE (nuevo)-[:LLAMO {
            cdr_id: 'IT-CDR-' + numero_victima, troncal_id: $troncal,
            fecha_hora: datetime(), duracion_segundos: 1,
            estado_contestacion: 'CONTESTADA', resultado_validacion: 'PERMITIDO',
            tipo_llamada: 'NORMAL'
        }]->(victima)
    """, {**ids, "victimas": ids["victimas"]})

    try:
        caminos = ejecutar("""
            MATCH (nuevo:Linea {numero: $nuevo})-[:LLAMO]->(victima:Linea)
                  -[reporte:REPORTO {estado: 'VALIDO'}]->(spam:Linea {estado: 'FRAUDULENTA'})
            RETURN count(DISTINCT victima) AS victimas
        """, ids)
        assert caminos and caminos[0]["victimas"] == 100, caminos
        yield ids
    finally:
        ejecutar("""
            MATCH (n)
            WHERE n.operadora_id = $operadora OR n.codigo = $prefijo
               OR n.troncal_id = $troncal OR n.campana_id = $campana
               OR n.numero IN $numeros
            DETACH DELETE n
        """, {
            **ids,
            "numeros": [ids["spam"], ids["nuevo"], *ids["victimas"]],
        })
        ejecutar("""
            MATCH (n)
            WHERE n.usuario_id = $usuario OR n.apelacion_id = $apelacion
            DETACH DELETE n
        """, ids)


def test_endpoints_analiticos_con_neo4j_real(datos_grafo_reales):
    ids = datos_grafo_reales
    app = FastAPI()
    app.include_router(router_analitica.router)
    client = TestClient(app)

    infraestructura = client.get(
        "/api/reportes-operativos/infraestructura?limit=1000"
    )
    assert infraestructura.status_code == 200
    rankings = infraestructura.json()
    operadora = next(
        fila for fila in rankings["ranking_operadoras"]
        if fila["operadora_id"] == ids["operadora"]
    )
    prefijo = next(
        fila for fila in rankings["ranking_prefijos"]
        if fila["codigo"] == ids["prefijo"]
    )
    assert operadora["lineas_sospechosas"] == 1
    assert operadora["reportes_validos"] == len(ids["victimas"])
    assert prefijo["lineas_sospechosas"] == 1

    rotativos = client.get(
        "/api/reportes-operativos/numeros-rotativos"
        "?min_victimas_comunes=2&limit=1000"
    )
    assert rotativos.status_code == 200
    rotativo = next(fila for fila in rotativos.json() if fila["numero"] == ids["nuevo"])
    assert rotativo["estado"] == "LEGITIMA"
    assert rotativo["victimas_comunes"] == 100
    assert len(rotativo["muestra_victimas"]) == 10
    assert set(rotativo["muestra_victimas"]).issubset(set(ids["victimas"]))
    assert rotativo["llamadas_salientes"] == 100

    spam_relacionado = next(
        fila for fila in rotativo["lineas_spam_relacionadas"]
        if fila["numero"] == ids["spam"]
    )
    assert spam_relacionado["victimas_comunes"] == 100
    assert spam_relacionado["comparte_troncal"] is True
    assert spam_relacionado["comparte_prefijo"] is True
    assert spam_relacionado["comparte_campana"] is True


def test_fallo_redis_revierte_aprobacion_en_neo4j_real(datos_grafo_reales, monkeypatch):
    ids = datos_grafo_reales

    def redis_no_disponible(*args, **kwargs):
        raise redis.ConnectionError("Redis simulado como caído durante la escritura")

    monkeypatch.setattr(
        servicio_apelaciones,
        "limpiar_sanciones_y_agregar_whitelist",
        redis_no_disponible,
    )
    with pytest.raises(redis.RedisError):
        servicio_apelaciones.aprobar_apelacion(
            ids["apelacion"], ids["spam"], "IT-ADMIN", "Aprobación de prueba",
        )

    estado = ejecutar("""
        MATCH (apelacion:Apelacion {apelacion_id: $apelacion})-[:APELA]->(linea:Linea {numero: $spam})
        OPTIONAL MATCH ()-[reporte:REPORTO]->(linea)
        WITH apelacion, linea,
             count(CASE WHEN reporte.estado = 'VALIDO' THEN 1 END) AS reportes_validos
        OPTIONAL MATCH (linea)-[membresia:MIEMBRO_DE]->()
        RETURN apelacion.estado AS estado_apelacion,
               linea.estado AS estado_linea,
               linea.spam_score AS spam_score,
               linea.categoria_predominante AS categoria,
               reportes_validos, count(membresia) AS membresias
    """, ids)

    assert estado == [{
        "estado_apelacion": "PENDIENTE",
        "estado_linea": "FRAUDULENTA",
        "spam_score": 90.0,
        "categoria": "FRAUDE_SUPLANTACION",
        "reportes_validos": 100,
        "membresias": 1,
    }]
