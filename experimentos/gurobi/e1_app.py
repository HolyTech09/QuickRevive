"""E1 con la implementación de la aplicación (recuperador/core/reensamblar_jpeg.py).

Mismas tarjetas sintéticas que e1.py; mide qué porcentaje de fotos saca idénticas la voraz
de la app (costos bajo demanda, atajo del contiguo, conteo de RST) y cuánto tarda.

    python e1_app.py --cluster 32768 16384 8192 --p 0 0.1 0.2 0.4 --semillas 1 2 3
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import tarjeta as T  # noqa: E402
from recuperador.core import reensamblar_jpeg as RJ  # noqa: E402


def correr(fotos: int, cluster: int, p: float, senuelos: int, semilla: int) -> dict:
    t = T.hacer(fotos, cluster, p, semilla, senuelos=senuelos)
    cab = set(t.cabeceras)
    t0 = time.perf_counter()
    r = RJ.Reensamblador(lambda k: t.clusters[k] if 0 <= k < len(t.clusters) else b"", cluster)
    r.indexar(k for k in range(len(t.clusters)) if k not in cab)
    fotos_app = [RJ.Foto(i, RJ.leer_cabecera(t.clusters[h]), t.clusters[h], [h])
                 for i, h in enumerate(t.cabeceras)]
    res = {x.clave: x.clusters for x in r.reensamblar(fotos_app)}
    seg = time.perf_counter() - t0
    caminos = [res.get(i, [h]) for i, h in enumerate(t.cabeceras)]
    return {"cluster_kb": cluster // 1024, "p": p, "semilla": semilla,
            "app_pct": T.puntuar(t, caminos)["pct"], "seg_app": round(seg, 1),
            "uniones_probadas": r.uniones_probadas}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fotos", type=int, default=50)
    ap.add_argument("--cluster", type=int, nargs="+", default=[32768])
    ap.add_argument("--p", type=float, nargs="+", default=[0.0, 0.1, 0.2, 0.4])
    ap.add_argument("--senuelos", type=int, default=10)
    ap.add_argument("--semillas", type=int, nargs="+", default=[1])
    ap.add_argument("--salida", default="resultados/e1_app.csv")
    a = ap.parse_args()
    filas = []
    for cl in a.cluster:
        for p in a.p:
            for s in a.semillas:
                f = correr(a.fotos, cl, p, a.senuelos, s)
                print(f, flush=True)
                filas.append(f)
    out = Path(a.salida)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, list(filas[0]))
        w.writeheader()
        w.writerows(filas)


if __name__ == "__main__":
    main()
