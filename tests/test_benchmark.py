"""Pruebas de consultas SQL equivalentes usadas por el benchmark."""
import sqlite3
import time

from benchmarks import benchmark


def base_sql():
    conexion = sqlite3.connect(":memory:")
    conexion.row_factory = sqlite3.Row
    conexion.executescript(benchmark.SCHEMA_SQL)
    conexion.execute("INSERT INTO operadoras VALUES ('OP-1', 'Operadora', 'CO', 80, 'ACTIVA')")
    conexion.execute("INSERT INTO troncales VALUES ('TR-1', 'Troncal', 'SIP', 'Cali', 'CO', 90, 'PERMITIDO', 'OP-1')")
    conexion.execute("INSERT INTO prefijos VALUES ('57300', 'CO', 'Cali', 80, 'ACTIVO', 'OP-1')")
    lineas = [
        ("573000000001", "LEGITIMA", 0.0),
        ("573000000002", "FRAUDULENTA", 90.0),
        ("573000000003", "LEGITIMA", 0.0),
        ("573000000004", "LEGITIMA", 0.0),
    ]
    conexion.executemany(
        "INSERT INTO lineas (numero, estado, spam_score, pais, prefijo_codigo, troncal_id) "
        "VALUES (?, ?, ?, 'CO', '57300', 'TR-1')", lineas,
    )
    conexion.execute("INSERT INTO campanas VALUES ('C-1', 'Campaña', '', 'VISHING', 'ACTIVA', 90)")
    conexion.executemany("INSERT INTO linea_campana VALUES (?, 'C-1')", [
        ("573000000001",), ("573000000002",),
    ])
    conexion.executemany("INSERT INTO reportes VALUES (?, ?, ?, 'USR-1', 'FRAUDE', '', 'VALIDO')", [
        ("R-1", "573000000003", "573000000002"),
        ("R-2", "573000000004", "573000000002"),
    ])
    conexion.executemany("INSERT INTO cdrs VALUES (?, ?, ?, 'TR-1', '', 1, 'CONTESTADA', ?, 'NORMAL')", [
        ("CDR-1", "573000000001", "573000000003", "PERMITIDO"),
        ("CDR-2", "573000000001", "573000000004", "PERMITIDO"),
        ("CDR-3", "573000000002", "573000000003", "BLOQUEADO"),
    ])
    conexion.execute("INSERT INTO validacion_runtime (numero) VALUES (?)", (benchmark.ORIGEN_VALIDACION,))
    return conexion


def test_sql_infraestructura_y_rotativos_comparten_agregaciones():
    conexion = base_sql()
    infraestructura = benchmark._sql_infraestructura(conexion)
    operadora = infraestructura["ranking_operadoras"][0]
    troncal = infraestructura["ranking_troncales"][0]
    prefijo = infraestructura["ranking_prefijos"][0]

    assert operadora["total_lineas"] == 4
    assert operadora["lineas_sospechosas"] == 1
    assert operadora["reportes_validos"] == 2
    assert troncal["lineas_salientes"] == 4
    assert troncal["llamadas_bloqueadas"] == 1
    assert prefijo["lineas_sospechosas"] == 1

    rotativos = benchmark._sql_rotativos(conexion, minimo=2, limite=20)
    assert len(rotativos) == 1
    assert rotativos[0]["numero"] == "573000000001"
    assert rotativos[0]["victimas_comunes"] == 2
    relacionada = rotativos[0]["lineas_spam_relacionadas"][0]
    assert relacionada["numero"] == "573000000002"
    assert relacionada["comparte_troncal"] == 1
    assert relacionada["comparte_prefijo"] == 1
    assert relacionada["comparte_campana"] == 1
    conexion.close()


def test_sql_rf02_respeta_whitelist_bloqueo_y_rate_limit(monkeypatch):
    conexion = base_sql()
    monkeypatch.setattr(benchmark.trafico, "LIMITE_LLAMADAS_MINUTO", 1)

    assert benchmark._sql_validar(conexion) == "PERMITIR"
    assert benchmark._sql_validar(conexion) == "BLOQUEAR"
    benchmark._preparar_sql_validacion(conexion)
    conexion.execute(
        "UPDATE validacion_runtime SET en_whitelist = 1, bloqueo_hasta = ? WHERE numero = ?",
        (int(time.time()) + 60, benchmark.ORIGEN_VALIDACION),
    )
    conexion.commit()
    assert benchmark._sql_validar(conexion) == "PERMITIR"
    conexion.close()