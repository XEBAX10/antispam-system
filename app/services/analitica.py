"""Analitica de infraestructura comprometida y lineas rotativas (RF-21, RF-22)."""
from app.database import ejecutar


CYPHER_RANKING_OPERADORAS = """
MATCH (o:Operadora)
CALL {
    WITH o
    OPTIONAL MATCH (l:Linea)-[:PERTENECE_A_PREFIJO]->(:Prefijo)-[:ASIGNADO_A]->(o)
    RETURN count(DISTINCT l) AS total_lineas,
           count(DISTINCT CASE WHEN l.estado IN ['FRAUDULENTA', 'SOSPECHOSA'] THEN l.numero END) AS lineas_sospechosas
}
CALL {
    WITH o
    OPTIONAL MATCH (l:Linea)-[:PERTENECE_A_PREFIJO]->(:Prefijo)-[:ASIGNADO_A]->(o)
    WITH DISTINCT l
    OPTIONAL MATCH ()-[r:REPORTO {estado: 'VALIDO'}]->(l)
    RETURN count(r) AS reportes_validos
}
RETURN o.operadora_id AS operadora_id, o.nombre AS nombre, o.pais AS pais,
       o.nivel_confianza AS nivel_confianza, total_lineas, lineas_sospechosas,
       reportes_validos,
       CASE WHEN total_lineas = 0 THEN 0.0
            ELSE round(100.0 * lineas_sospechosas / total_lineas, 2) END AS porcentaje_fraude
ORDER BY lineas_sospechosas DESC, reportes_validos DESC, o.operadora_id
LIMIT $limit
"""

CYPHER_RANKING_TRONCALES = """
MATCH (t:Troncal)
OPTIONAL MATCH (t)-[:OPERADA_POR]->(o:Operadora)
CALL {
    WITH t
    OPTIONAL MATCH (l:Linea)-[:SALE_POR]->(t)
    RETURN count(DISTINCT l) AS lineas_salientes,
           count(DISTINCT CASE WHEN l.estado IN ['FRAUDULENTA', 'SOSPECHOSA'] THEN l.numero END) AS lineas_fraudulentas
}
CALL {
    WITH t
    OPTIONAL MATCH ()-[r:LLAMO {troncal_id: t.troncal_id, resultado_validacion: 'BLOQUEADO'}]->()
    RETURN count(r) AS llamadas_bloqueadas
}
CALL {
    WITH t
    OPTIONAL MATCH (linea:Linea)-[:SALE_POR]->(t)
    WITH collect(DISTINCT linea) AS lineas
    UNWIND CASE WHEN size(lineas) = 0 THEN [null] ELSE lineas END AS linea
    OPTIONAL MATCH ()-[reporte:REPORTO {estado: 'VALIDO'}]->(linea)
    RETURN count(reporte) AS reportes_validos
}
RETURN t.troncal_id AS troncal_id, t.nombre AS nombre, t.tipo AS tipo,
       t.ciudad AS ciudad, o.nombre AS operadora, lineas_salientes,
       lineas_fraudulentas, llamadas_bloqueadas, reportes_validos
ORDER BY lineas_fraudulentas DESC, llamadas_bloqueadas DESC, reportes_validos DESC, t.troncal_id
LIMIT $limit
"""

CYPHER_RANKING_PREFIJOS = """
MATCH (p:Prefijo)
OPTIONAL MATCH (p)-[:ASIGNADO_A]->(o:Operadora)
CALL {
    WITH p
    OPTIONAL MATCH (l:Linea)-[:PERTENECE_A_PREFIJO]->(p)
    RETURN count(DISTINCT l) AS total_lineas,
           count(DISTINCT CASE WHEN l.estado IN ['FRAUDULENTA', 'SOSPECHOSA'] THEN l.numero END) AS lineas_sospechosas,
           round(coalesce(avg(l.spam_score), 0.0) * 100) / 100.0 AS spam_score_promedio
}
RETURN p.codigo AS codigo, p.region AS region, o.nombre AS operadora,
       total_lineas, lineas_sospechosas, spam_score_promedio
ORDER BY lineas_sospechosas DESC, spam_score_promedio DESC, p.codigo
LIMIT $limit
"""

CYPHER_NUMEROS_ROTATIVOS = """
MATCH (spam:Linea {estado: 'FRAUDULENTA'})<-[:REPORTO {estado: 'VALIDO'}]-(victima:Linea)<-[:LLAMO]-(nuevo:Linea)
WHERE nuevo.estado <> 'FRAUDULENTA'
  AND (nuevo.estado = 'LEGITIMA' OR coalesce(nuevo.spam_score, 0.0) < 20.0)
  AND NOT EXISTS { ()-[:REPORTO {estado: 'VALIDO'}]->(nuevo) }
WITH nuevo, collect(DISTINCT victima) AS victimas
WHERE size(victimas) >= $min_victimas_comunes
CALL {
    WITH nuevo, victimas
    UNWIND victimas AS victima
    MATCH (spam:Linea {estado: 'FRAUDULENTA'})<-[:REPORTO {estado: 'VALIDO'}]-(victima)
    WITH spam, count(DISTINCT victima) AS comunes, nuevo
    RETURN collect({
        numero: spam.numero,
        victimas_comunes: comunes,
        comparte_troncal: EXISTS { (nuevo)-[:SALE_POR]->(:Troncal)<-[:SALE_POR]-(spam) },
        comparte_prefijo: EXISTS { (nuevo)-[:PERTENECE_A_PREFIJO]->(:Prefijo)<-[:PERTENECE_A_PREFIJO]-(spam) },
        comparte_campana: EXISTS { (nuevo)-[:MIEMBRO_DE]->(:Campana)<-[:MIEMBRO_DE]-(spam) }
    }) AS relacionadas
}
WITH nuevo, victimas, relacionadas,
     COUNT { (nuevo)-[:LLAMO]->() } AS llamadas_salientes
WITH nuevo, victimas, relacionadas, llamadas_salientes,
     size(victimas) * 20.0
    + CASE WHEN llamadas_salientes < 50 THEN llamadas_salientes ELSE 50 END * 0.5
    + CASE WHEN coalesce(nuevo.spam_score, 0.0) < 10.0 THEN 15.0 ELSE 0.0 END AS sospecha_sin_tope
WITH nuevo, victimas, relacionadas, llamadas_salientes,
     round(CASE WHEN sospecha_sin_tope > 100.0 THEN 100.0 ELSE sospecha_sin_tope END * 100) / 100.0 AS probabilidad_sospecha
RETURN nuevo.numero AS numero, coalesce(nuevo.spam_score, 0.0) AS spam_score,
       nuevo.estado AS estado, size(victimas) AS victimas_comunes,
       [v IN victimas | v.numero][0..10] AS muestra_victimas,
       relacionadas AS lineas_spam_relacionadas,
       llamadas_salientes, probabilidad_sospecha
ORDER BY victimas_comunes DESC, probabilidad_sospecha DESC, numero
LIMIT $limit
"""


def reporte_infraestructura(limit: int = 10) -> dict:
    """Devuelve rankings separados por operadora, troncal y prefijo."""
    params = {"limit": limit}
    return {
        "ranking_operadoras": ejecutar(CYPHER_RANKING_OPERADORAS, params),
        "ranking_troncales": ejecutar(CYPHER_RANKING_TRONCALES, params),
        "ranking_prefijos": ejecutar(CYPHER_RANKING_PREFIJOS, params),
    }


def detectar_numeros_rotativos(min_victimas_comunes: int = 2, limit: int = 20) -> list[dict]:
    """Detecta lineas limpias que comparten victimas reportantes con lineas fraudulentas."""
    return ejecutar(CYPHER_NUMEROS_ROTATIVOS, {
        "min_victimas_comunes": min_victimas_comunes,
        "limit": limit,
    })