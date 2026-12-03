"""E3: separar el video del resto en un «mdat» sin «moov» (M3 del artículo 7).

Compara el recorrido voraz de la aplicación (`reparar_video._Recorredor.recorrer`) con el
camino óptimo por programación dinámica sobre los MISMOS candidatos (`_Recorredor.nal`):

- voraz: en cada posición, si hay una NAL plausible la toma y salta su largo; si no, busca
  la siguiente posición donde empieza un cuadro con seguridad;
- PD: entre todas las formas de recorrer el mdat tomando NAL o saltando al siguiente
  candidato, la que más NAL «encadenadas» toma (una NAL cuenta si después de ella empieza
  otra NAL candidata o se acaba el mdat).

Los videos se generan aquí con el ffmpeg de imageio-ffmpeg (H.264 + AAC). La verdad sale de
su tabla de muestras; después se le mete basura (bloques aleatorios del tamaño de un
cluster) entre muestras, como restos de otros archivos en una tarjeta.

    python e3_mdat.py --videos 4 --basura 0 5 20 --semillas 1 2 3
"""
from __future__ import annotations

import argparse
import csv
import struct
import subprocess
import sys
import tempfile
import time
from bisect import bisect_right
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from recuperador.core import reparar_video as rv  # noqa: E402

PERFILES = [   # (nombre, opciones de ffmpeg): con y sin cuadros B, CABAC y CAVLC
    ("main_b", ["-c:v", "libx264", "-profile:v", "main", "-bf", "2", "-g", "30"]),
    ("high_b3", ["-c:v", "libx264", "-profile:v", "high", "-bf", "3", "-g", "60"]),
    ("baseline", ["-c:v", "libx264", "-profile:v", "baseline", "-g", "30"]),
    ("main_sin_b", ["-c:v", "libx264", "-profile:v", "main", "-bf", "0", "-g", "15"]),
]


def crear(salida: Path, opciones: list[str], dur: float = 8,
          fuente: str = "testsrc2=size=640x360:rate=30") -> Path:
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    args = [ff, "-hide_banner", "-nostdin", "-v", "error", "-y",
            "-f", "lavfi", "-i", fuente,
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", str(dur), *opciones, "-pix_fmt", "yuv420p", "-c:a", "aac", str(salida)]
    r = subprocess.run(args, capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace"))
    return salida


def muestras_video(ruta: Path) -> list[tuple[int, int]]:
    est = rv._analizar_mp4(ruta)
    b = ruta.read_bytes()[est.moov[0]: est.moov[0] + est.moov[1]]
    cont = rv._hijo(b, 0, len(b), b"moov")
    for tipo, ti, tf, _p in rv._hijos(b, *cont):
        if tipo != b"trak":
            continue
        hdlr = rv._hijo(b, ti, tf, b"mdia", b"hdlr")
        stbl = rv._hijo(b, ti, tf, b"mdia", b"minf", b"stbl")
        if hdlr and stbl and b[hdlr[0] + 8: hdlr[0] + 12] == b"vide":
            return rv._tabla_muestras(b, *stbl, limite=10 ** 9)[0]
    raise ValueError("sin pista de video")


def nals_de(d: bytes, muestras) -> list[int]:
    """Posición de cada NAL dentro de las muestras de video (prefijo de 4 bytes)."""
    out = []
    for p, t in muestras:
        q = p
        while q + 4 <= p + t:
            out.append(q)
            q += 4 + int.from_bytes(d[q: q + 4], "big")
    return out


def con_basura(d: bytes, ini: int, fin: int, muestras, n: int, rng,
               ajeno: bytes = b"") -> tuple[bytes, int, object]:
    """Mete `n` bloques de 4–64 KB entre muestras: aleatorios o, con `ajeno`, cortados en un
    punto cualquiera de los datos de OTRO video (lo que deja una tarjeta con restos de otras
    grabaciones). (datos, fin nuevo, función posición vieja -> nueva)."""
    cortes = sorted(rng.choice([p for p, _t in muestras[1:]], size=min(n, len(muestras) - 1),
                               replace=False)) if n else []
    partes, desplaz, previo, extra = [], [], ini, 0
    for c in cortes:
        partes.append(d[previo:c])
        tam = int(rng.integers(4, 65)) * 1024
        if ajeno:
            o = int(rng.integers(0, max(1, len(ajeno) - tam)))
            bloque = ajeno[o: o + tam]
        else:
            bloque = rng.bytes(tam)
        partes.append(bloque)
        extra += len(bloque)
        desplaz.append((c, extra))
        previo = c
    partes.append(d[previo:fin])
    nuevo = d[:ini] + b"".join(partes) + d[fin:]
    claves = [c for c, _e in desplaz]

    def mover(x: int) -> int:
        k = bisect_right(claves, x)
        return x + (desplaz[k - 1][1] if k else 0)
    return nuevo, fin + extra, mover


def voraz(rec: rv._Recorredor) -> set[int]:
    """Las NAL que toma `recorrer` (misma lógica, guardando las posiciones)."""
    tomadas, p, fin = set(), rec.ini, rec.fin
    while p < fin:
        n = rec.nal(p)
        if n is not None and n[6]:
            break
        if n is not None and (not rec.encadenar or rec.sigue_bien(p + 4 + n[0])):
            tomadas.add(p)
            p += 4 + n[0]
            continue
        p = rec.buscar(p + 1)
    return tomadas


def candidatos(rec: rv._Recorredor) -> list[int]:
    """Todas las posiciones con una NAL plausible entera: las que da el patrón de la
    aplicación y las que se alcanzan encadenando NAL desde ellas."""
    vistos, pila = set(), []
    for mt in rec.patron.finditer(rec.m, rec.ini, rec.fin):
        pila.append(mt.start())
    pila.append(rec.ini)
    while pila:
        p = pila.pop()
        if p in vistos or p >= rec.fin:
            continue
        n = rec.nal(p)
        if n is None or n[6]:
            continue
        vistos.add(p)
        pila.append(p + 4 + n[0])
    return sorted(vistos)


def programacion_dinamica(rec: rv._Recorredor) -> set[int]:
    """Camino de máximo número de NAL encadenadas. f(x) = max(tomar x, saltar al siguiente
    candidato); tomar vale 1 si tras la NAL empieza otra candidata o lo que la aplicación
    acepta como continuación (`sigue_bien`: sonido o el final)."""
    cand = candidatos(rec)
    pos = {p: i for i, p in enumerate(cand)}
    largo = {p: rec.nal(p)[0] for p in cand}
    n = len(cand)
    f = np.zeros(n + 1)
    eleg = np.zeros(n, dtype=bool)

    def valor(x: int) -> float:     # f en una posición cualquiera: la del candidato >= x
        if x >= rec.fin:
            return 0.0
        return f[bisect_right(cand, x - 1)]
    for i in range(n - 1, -1, -1):
        p = cand[i]
        q = p + 4 + largo[p]
        tomar = (1.0 if (q in pos or rec.sigue_bien(q)) else 0.0) + valor(q)
        saltar = f[i + 1]
        if tomar > saltar:
            f[i], eleg[i] = tomar, True
        else:
            f[i] = saltar
    tomadas, i = set(), 0
    while i < n:
        if eleg[i]:
            p = cand[i]
            tomadas.add(p)
            i = bisect_right(cand, p + 4 + largo[p] - 1)
        else:
            i += 1
    return tomadas


def medir(tomadas: set[int], verdad: set[int], muestras_nals: list[list[int]]) -> dict:
    cuadros = sum(all(x in tomadas for x in m) for m in muestras_nals)
    return {"recall": round(100 * len(tomadas & verdad) / len(verdad), 2),
            "falsas": len(tomadas - verdad),
            "cuadros_pct": round(100 * cuadros / len(muestras_nals), 2)}


def correr(ruta: Path, n_basura: int, semilla: int, otro: Path | None = None) -> dict:
    rng = np.random.default_rng(semilla)
    d = ruta.read_bytes()
    est = rv._analizar_mp4(ruta)
    ref = rv._leer_referencia(ruta)
    muestras = muestras_video(ruta)
    ajeno = b""
    if otro is not None:
        e2 = rv._analizar_mp4(otro)
        ajeno = otro.read_bytes()[e2.datos_ini: e2.datos_fin]
    datos, fin, mover = con_basura(d, est.datos_ini, est.datos_fin, muestras, n_basura, rng, ajeno)
    por_muestra = [[mover(x) for x in nals_de(d, [(p, t)])] for p, t in muestras]
    verdad = {x for m in por_muestra for x in m}
    rec = rv._Recorredor(datos, est.datos_ini, fin, ref)
    t0 = time.perf_counter()
    v = voraz(rec)
    t1 = time.perf_counter()
    pd = programacion_dinamica(rec)
    t2 = time.perf_counter()
    fila = {"basura": n_basura, "tipo": "otro video" if otro else "aleatoria", "semilla": semilla, "nals": len(verdad), "cuadros": len(muestras)}
    for nombre, tom, seg in (("voraz", v, t1 - t0), ("pd", pd, t2 - t1)):
        for k, x in medir(tom, verdad, por_muestra).items():
            fila[f"{nombre}_{k}"] = x
        fila[f"{nombre}_seg"] = round(seg, 2)
    return fila


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--videos", type=int, default=len(PERFILES))
    ap.add_argument("--basura", type=int, nargs="+", default=[0, 5, 20])
    ap.add_argument("--semillas", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--tipo", nargs="+", default=["aleatoria", "ajena"])
    ap.add_argument("--salida", default="resultados/e3.csv")
    a = ap.parse_args()
    filas = []
    with tempfile.TemporaryDirectory() as tmp:
        for nombre, opciones in PERFILES[: a.videos]:
            ruta = crear(Path(tmp) / f"{nombre}.mp4", opciones)
            # otro video con los mismos ajustes y otra imagen (restos de otra grabación)
            otro = crear(Path(tmp) / f"{nombre}_otro.mp4", opciones, fuente="mandelbrot=size=640x360:rate=30")
            for tipo in a.tipo:
                for nb in a.basura:
                    for s in a.semillas:
                        f = {"perfil": nombre, **correr(ruta, nb, s, otro if tipo == "ajena" else None)}
                        print(f, flush=True)
                        filas.append(f)
    out = Path(__file__).parent / a.salida
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, list(filas[0]))
        w.writeheader()
        w.writerows(filas)


if __name__ == "__main__":
    main()
