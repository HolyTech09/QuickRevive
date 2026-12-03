"""E1 del artículo 7: reensamblar JPEG fragmentados. Carving contiguo vs voraz vs exacto.

    python e1.py --fotos 50 --cluster 32768 --p 0 0.1 0.2 0.4 --senuelos 10 --semillas 1 2 3

Escribe resultados/e1.csv (una fila por corrida) y lo imprime en tabla.
"""
from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path

import jpeg_rst as J
import reensamblar as R
import tarjeta as T


def correr(fotos: int, cluster: int, p: float, senuelos: int, semilla: int, limite: float) -> dict:
    t = T.hacer(fotos, cluster, p, semilla, senuelos=senuelos)
    c = J.leer_cabecera(t.fotos[0])
    nodos, arcos, t_cost = R.costos(c, t.clusters, set(t.cabeceras), hilos=os.cpu_count() or 4)
    verdaderos = {(a, b) for v in t.verdad for a, b in zip(v, v[1:])}
    fila = {"fotos": fotos, "cluster_kb": cluster // 1024, "p": p, "senuelos": senuelos, "semilla": semilla,
            "clusters": len(t.clusters), "arcos": len(arcos),
            "arcos_verdaderos_perdidos": len(verdaderos - set(arcos)),
            "arcos_falsos": len(set(arcos) - verdaderos), "seg_costos": round(t_cost, 1)}
    fila["contiguo_pct"] = T.puntuar(t, T.carving_contiguo(t))["pct"]
    vor = R.voraz(nodos, arcos, t.cabeceras)
    fila["voraz_pct"] = T.puntuar(t, vor)["pct"]
    try:
        # el modelo «ingenuo» del primer intento: multa por cluster suelto y sin contar filas
        R.SUELTO = 100.0
        cam, _ = R.exacto(nodos, arcos, t.cabeceras, limite_s=limite)
        fila["ingenuo_pct"] = T.puntuar(t, cam)["pct"]
        fila["ingenuo_obj_bajo_verdad"] = R.objetivo(nodos, arcos, cam) < R.objetivo(nodos, arcos, t.verdad) - 1e-6
    except Exception as e:  # noqa: BLE001 - p. ej. licencia limitada por tamaño
        fila["ingenuo_pct"] = None
        fila["error_ingenuo"] = str(e)[:60]
    finally:
        R.SUELTO = 0.0
    try:
        filas = -(-c.alto // (8 * c.vmax))
        cam, info = R.exacto(nodos, arcos, t.cabeceras, limite_s=limite, filas=filas)
        fila["exacto_pct"] = T.puntuar(t, cam)["pct"]
        fila["exacto_es_la_verdad"] = cam == t.verdad
        fila["exacto_obj_menos_verdad"] = round(R.objetivo(nodos, arcos, cam) - R.objetivo(nodos, arcos, t.verdad), 1)
        fila.update({"seg_gurobi": round(info["segundos"], 2), "gap": info["gap"], "vars": info["variables"],
                     "restricciones": info["restricciones"], "cortes": info["cortes"]})
    except Exception as e:  # noqa: BLE001 - p. ej. licencia limitada por tamaño
        fila["exacto_pct"] = None
        fila["error_gurobi"] = str(e)[:80]
    return fila


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fotos", type=int, default=50)
    ap.add_argument("--cluster", type=int, nargs="+", default=[32768])
    ap.add_argument("--p", type=float, nargs="+", default=[0.0, 0.1, 0.2, 0.4])
    ap.add_argument("--senuelos", type=int, default=10)
    ap.add_argument("--semillas", type=int, nargs="+", default=[1])
    ap.add_argument("--limite", type=float, default=120)
    ap.add_argument("--salida", default="resultados/e1.csv")
    a = ap.parse_args()
    filas = []
    for cl in a.cluster:
        for p in a.p:
            for s in a.semillas:
                f = correr(a.fotos, cl, p, a.senuelos, s, a.limite)
                print(f, flush=True)
                filas.append(f)
    out = Path(a.salida)
    out.parent.mkdir(parents=True, exist_ok=True)
    claves = sorted({k for f in filas for k in f}, key=lambda k: list(filas[0]).index(k) if k in filas[0] else 99)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, claves)
        w.writeheader()
        w.writerows(filas)


if __name__ == "__main__":
    main()
