"""E2: reunir fotos JPEG en trozos SIN marcas de reinicio (método secuencial de la app).

Construye un «disco» con las fotos partidas en clusters, fragmentadas con probabilidad `p`
y barajadas, más basura; y mide cuántas reúne idénticas `reensamblar_jpeg.Secuencial` y
cuántas salen reunidas pero DISTINTAS del original (el error que no se puede permitir).

Fotos:
  --sinteticas N          N fotos generadas aquí (640x480 y 1600x1200, sin RST)
  --imagen RUTA.img       fotos JPEG enteras sacadas de una imagen de tarjeta (FAT): se
                          usan solo en memoria; en el CSV solo quedan números

    python e2_sin_rst.py --sinteticas 30 --cluster 32768 --p 0.1 0.3 --semillas 1 2
    python e2_sin_rst.py --imagen ../../imagen/sd_nikon.img --fotos 40 --cluster 32768 --p 0.1 0.3
"""
from __future__ import annotations

import argparse
import csv
import io
import mmap
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from recuperador.core import reensamblar_jpeg as RJ  # noqa: E402
from recuperador.core.firmas import medir  # noqa: E402


def ver(b: bytes):
    """Luminancia a 1/8 con libjpeg (modo borrador), tolerando que falte el final."""
    previo = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        with Image.open(io.BytesIO(b)) as im:
            im.draft("L", (max(1, im.width // 8), max(1, im.height // 8)))
            im.load()
            return np.asarray(im.convert("L"))
    except Exception:  # noqa: BLE001
        return None
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = previo


def sinteticas(n: int, semilla: int) -> list[bytes]:
    rng = np.random.default_rng(semilla)
    fotos = []
    for i in range(n):
        w, h = (640, 480) if i % 2 else (1600, 1200)
        y, x = np.mgrid[0:h, 0:w] / max(w, h)
        f = rng.uniform(3, 14, 3)
        rgb = np.stack([np.sin(f[k] * x + rng.uniform(0, 6)) * np.cos(f[k] * y * rng.uniform(0.5, 2))
                        for k in range(3)], -1)
        img = np.clip((rgb * 0.4 + 0.5 + rng.normal(0, 0.04, rgb.shape)) * 255, 0, 255).astype(np.uint8)
        b = io.BytesIO()
        Image.fromarray(img).save(b, "JPEG", quality=int(rng.integers(80, 96)))
        fotos.append(b.getvalue())
    return fotos


def de_imagen(ruta: str, n: int) -> list[bytes]:
    from recuperador.core import sistema_archivos as sa
    with open(ruta, "rb") as f:
        m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        v = sa.abrir_volumenes(m)[0][0]
        fotos = []
        for c in range(2, v.fin):
            o = v.offset(c)
            if m[o: o + 3] == b"\xff\xd8\xff":
                md = medir("JPG", m, o, len(m))
                if md is not None and md.fiable and md.tam > 200_000:
                    fotos.append(bytes(m[o: o + md.tam]))
                    if len(fotos) >= n:
                        break
        return fotos


def disco(fotos: list[bytes], cs: int, p: float, semilla: int, basura: float = 0.1):
    """(clusters, cabeceras, verdad). La cabecera de cada foto hasta el SOS queda entera."""
    rng = np.random.default_rng(semilla)
    trozos = []
    for i, d in enumerate(fotos):
        cl = [d[k: k + cs] for k in range(0, len(d), cs)]
        cl[-1] = cl[-1] + rng.bytes(cs - len(cl[-1]))
        n_cab = -(-(RJ.leer_cabecera(d).inicio_datos + 1) // cs)
        pieza = cl[:n_cab]
        for c in cl[n_cab:]:
            if rng.random() < p:
                trozos.append((i, pieza))
                pieza = []
            pieza.append(c)
        trozos.append((i, pieza))
    for _ in range(int(basura * sum(len(t[1]) for t in trozos))):
        trozos.append((-1, [rng.bytes(cs)]))
    orden = rng.permutation(len(trozos))
    clusters, donde = [], {}
    for k in orden:
        i, pieza = trozos[k]
        ini = len(clusters)
        clusters += pieza
        donde.setdefault(i, []).append((ini, pieza))
    cabeceras = []
    for i, d in enumerate(fotos):
        cab = next(ini for ini, pz in donde[i] if pz[0][:3] == b"\xff\xd8\xff" and d.startswith(pz[0][:64]))
        cabeceras.append(cab)
    return clusters, cabeceras


def correr(fotos, cs, p, semilla, n_max_s, candidatos=RJ.MAX_SECUENCIALES) -> dict:
    clusters, cabeceras = disco(fotos, cs, p, semilla)
    t0 = time.perf_counter()
    leer = (lambda k: clusters[k] if 0 <= k < len(clusters) else b"")
    ix = RJ.Reensamblador(leer, cs)
    cab = set(cabeceras)
    ix.indexar(k for k in range(len(clusters)) if k not in cab)
    sec = RJ.Secuencial(ix, ver, limite_s=n_max_s)
    sec.max_candidatos = candidatos
    usados = set(cabeceras)
    bien = mal = nada = contiguas = 0
    for i, h in enumerate(cabeceras):
        c = RJ.leer_cabecera(fotos[i])
        n = -(-(c.inicio_datos + 1) // cs)
        inicio = list(range(h, h + n))
        cam = sec.reunir(inicio, c.inicio_datos, c.reinicio > 0, usados, c.vmax, c)
        if cam is None:
            nada += 1
            continue
        d = b"".join(clusters[k] for k in cam)
        d = d[: d.find(b"\xff\xd9", c.inicio_datos) + 2]
        if d == fotos[i]:
            bien += 1
            contiguas += all(b == a + 1 for a, b in zip(cam, cam[1:]))
        else:
            mal += 1
    return {"cluster_kb": cs // 1024, "p": p, "semilla": semilla, "fotos": len(fotos),
            "identicas_pct": round(100 * bien / len(fotos), 1), "distintas": mal, "sin_reunir": nada,
            "seg": round(time.perf_counter() - t0, 1), "decodificaciones": sec.decodificaciones,
            "candidatos": candidatos}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sinteticas", type=int, default=0)
    ap.add_argument("--imagen")
    ap.add_argument("--fotos", type=int, default=40)
    ap.add_argument("--cluster", type=int, nargs="+", default=[32768])
    ap.add_argument("--p", type=float, nargs="+", default=[0.1, 0.3])
    ap.add_argument("--semillas", type=int, nargs="+", default=[1])
    ap.add_argument("--limite", type=float, default=300)
    ap.add_argument("--candidatos", type=int, nargs="+", default=[RJ.MAX_SECUENCIALES])
    ap.add_argument("--salida", default="resultados/e2.csv")
    a = ap.parse_args()
    filas = []
    for s in a.semillas:
        fotos = de_imagen(a.imagen, a.fotos) if a.imagen else sinteticas(a.sinteticas, s)
        for cs in a.cluster:
            for p in a.p:
                for nc in a.candidatos:
                    f = correr(fotos, cs, p, s, a.limite, nc)
                    f["origen"] = "tarjeta real" if a.imagen else "sintéticas"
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
