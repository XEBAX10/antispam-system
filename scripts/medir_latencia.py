"""
Mide la latencia de POST /api/llamadas/validar.
Uso:  python -m scripts.medir_latencia [numero_de_peticiones]
Solo usa la libreria estandar.
"""
import json
import statistics
import sys
import time
import urllib.request

URL = "http://localhost:8000/api/llamadas/validar"
N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000


def una_peticion(i):
    # Un origen distinto por peticion para no activar la cuarentena por rate limit
    cuerpo = json.dumps({"origen": f"5731{i:08d}", "destino": "573001234567"}).encode()
    req = urllib.request.Request(URL, cuerpo, {"Content-Type": "application/json"})
    inicio = time.perf_counter()
    urllib.request.urlopen(req).read()
    return (time.perf_counter() - inicio) * 1000


tiempos = sorted(una_peticion(i) for i in range(N))
pct = lambda p: tiempos[min(len(tiempos) - 1, int(len(tiempos) * p))]
print(f"Peticiones: {N}")
print(f"Promedio: {statistics.mean(tiempos):.2f} ms")
print(f"p50: {pct(0.50):.2f} ms | p95: {pct(0.95):.2f} ms | p99: {pct(0.99):.2f} ms | max: {tiempos[-1]:.2f} ms")