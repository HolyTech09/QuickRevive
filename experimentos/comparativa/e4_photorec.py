"""E4: QuickRevive frente a PhotoRec sobre las mismas imágenes de disco.

Arma imágenes «crudas» (sin sistema de archivos, como una tarjeta formateada) con fotos JPEG
sintéticas cortadas en clusters, barajadas y con un 10 % de basura, y pasa por ellas las dos
herramientas. Cuenta, para cada una:

- idénticas: fotos de salida cuyo contenido empieza con una foto original completa;
- distintas: fotos de salida que no son ninguna original (para QuickRevive, además, cuántas
  de esas salieron OK: un OK falso);
- precisión = idénticas / salidas, exhaustividad = idénticas / fotos;
- tiempo.

Con `--imagen` mide además una imagen real (solo números: cuántos JPEG da cada una, cuántos
coinciden byte a byte entre las dos y el tiempo). Las fotos de salida se borran al terminar.

    python e4_photorec.py --photorec C:\\ruta\\photorec_win.exe --salida resultados/e4.csv
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parents[1]))
sys.path.insert(0, str(AQUI.parent / "gurobi"))
sys.path.insert(0, str(AQUI.parent / "reensamblado"))

import tarjeta as T  # noqa: E402
import e2_sin_rst as E2  # noqa: E402
from recuperador.core.recuperacion import recuperar  # noqa: E402


def imagen_cruda(clusters: list[bytes], ruta: Path) -> None:
    """Tarjeta FAT32 recién formateada: arranque y FAT vacíos, y en el área de datos, desde el
    cluster 10, los clusters del disco sintético (lo que deja un formateo rápido)."""
    from tests.test_recuperacion import ImagenFat
    cs = len(clusters[0])
    v = ImagenFat("FAT32", len(clusters) + 16, spc=cs // 512)
    for k, c in enumerate(clusters):
        o = v.off(10 + k)
        v.datos[o: o + cs] = c
    ruta.write_bytes(v.bytes())


def con_quickrevive(img: Path, carpeta: Path) -> tuple[list[tuple[Path, str]], float]:
    t0 = time.perf_counter()
    res = recuperar(img, carpeta, tipos=["jpg"])
    seg = time.perf_counter() - t0
    return [(r.salida, r.estado) for r in res if r.salida is not None and r.salida.exists()], seg


def con_photorec(exe: Path, img: Path, carpeta: Path) -> tuple[list[tuple[Path, str]], float]:
    """PhotoRec por línea de órdenes, solo JPEG, sobre la imagen entera sin tabla de
    particiones. Escribe en carpeta/recup_dir.N/."""
    carpeta.mkdir(parents=True, exist_ok=True)
    orden = [str(exe), "/log", "/d", str(carpeta / "recup_dir"), "/cmd", str(img),
             "partition_none,fileopt,everything,disable,jpg,enable,search"]
    t0 = time.perf_counter()
    subprocess.run(orden, cwd=carpeta, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, timeout=3600, check=False)
    seg = time.perf_counter() - t0
    salidas = sorted(p for p in carpeta.glob("recup_dir*/*") if p.suffix.lower() in (".jpg", ".jpeg"))
    return [(p, "?") for p in salidas], seg


def puntuar(salidas: list[tuple[Path, str]], fotos: list[bytes]) -> dict:
    por_inicio: dict[bytes, list[int]] = {}
    for i, f in enumerate(fotos):
        por_inicio.setdefault(f[:4096], []).append(i)
    halladas: set[int] = set()
    identicas = distintas = ok_falsas = 0
    for ruta, estado in salidas:
        d = ruta.read_bytes()
        cual = next((i for i in por_inicio.get(d[:4096], []) if d[:len(fotos[i])] == fotos[i]), None)
        if cual is None:
            distintas += 1
            ok_falsas += estado == "OK"
        elif cual not in halladas:
            halladas.add(cual)
            identicas += 1
    n = len(salidas)
    return {"salidas": n, "identicas": identicas, "distintas": distintas, "ok_falsas": ok_falsas,
            "precision_pct": round(100 * identicas / n, 1) if n else 0.0,
            "exhaustividad_pct": round(100 * identicas / len(fotos), 1)}


def caso(nombre, clusters, fotos, exe, trabajo, p, cs, semilla) -> list[dict]:
    img = trabajo / f"{nombre}.img"
    imagen_cruda(clusters, img)
    filas = []
    for herramienta, fn in (("QuickRevive", lambda c: con_quickrevive(img, c)),
                            ("PhotoRec", lambda c: con_photorec(exe, img, c))):
        carpeta = trabajo / f"{nombre}_{herramienta}"
        salidas, seg = fn(carpeta)
        fila = {"caso": nombre.rsplit("_", 1)[0], "p": p, "cluster_kb": cs // 1024,
                "semilla": semilla, "fotos": len(fotos), "herramienta": herramienta,
                **puntuar(salidas, fotos), "seg": round(seg, 1)}
        if herramienta == "PhotoRec":
            fila["ok_falsas"] = ""
        print(fila, flush=True)
        filas.append(fila)
        shutil.rmtree(carpeta, ignore_errors=True)
    img.unlink()
    return filas


def real(exe: Path, ruta: Path, trabajo: Path) -> list[dict]:
    """Imagen real: solo cuenta. Las fotos no salen de la carpeta temporal y se borran."""
    filas, hashes = [], {}
    for herramienta, fn in (("QuickRevive", lambda c: con_quickrevive(ruta, c)),
                            ("PhotoRec", lambda c: con_photorec(exe, ruta, c))):
        carpeta = trabajo / f"real_{herramienta}"
        salidas, seg = fn(carpeta)
        hashes[herramienta] = {hashlib.sha256(p.read_bytes()).hexdigest() for p, _ in salidas}
        filas.append({"caso": "tarjeta real", "herramienta": herramienta, "salidas": len(salidas),
                      "ok": sum(e == "OK" for _, e in salidas) if herramienta == "QuickRevive" else "",
                      "seg": round(seg, 1)})
        shutil.rmtree(carpeta, ignore_errors=True)
    comunes = len(hashes["QuickRevive"] & hashes["PhotoRec"])
    for f in filas:
        f["iguales_en_ambas"] = comunes
        print(f, flush=True)
    return filas


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--photorec", required=True, type=Path)
    ap.add_argument("--fotos", type=int, default=40)
    ap.add_argument("--cluster", type=int, nargs="+", default=[32768])
    ap.add_argument("--p", type=float, nargs="+", default=[0.0, 0.1, 0.3])
    ap.add_argument("--semillas", type=int, nargs="+", default=[1, 2])
    ap.add_argument("--sin-rst", action="store_true", help="añade el caso de fotos sin RST")
    ap.add_argument("--imagen", type=Path, help="imagen real (solo se cuentan salidas)")
    ap.add_argument("--salida", default="resultados/e4.csv")
    a = ap.parse_args()
    a.photorec = a.photorec.resolve()
    if a.imagen:
        a.imagen = a.imagen.resolve()        # PhotoRec corre con otra carpeta de trabajo
    filas, filas_real = [], []
    with tempfile.TemporaryDirectory(prefix="e4_") as tmp:
        trabajo = Path(tmp)
        for cs in a.cluster:
            for p in a.p:
                for s in a.semillas:
                    t = T.hacer(a.fotos, cs, p, s)
                    filas += caso(f"con_rst_{s}", t.clusters, t.fotos, a.photorec, trabajo, p, cs, s)
                    if a.sin_rst:
                        fotos = E2.sinteticas(a.fotos // 2, s)
                        cl, _ = E2.disco(fotos, cs, p, s)
                        filas += caso(f"sin_rst_{s}", cl, fotos, a.photorec, trabajo, p, cs, s)
        if a.imagen:
            filas_real = real(a.photorec, a.imagen, trabajo)
    salida = AQUI / a.salida
    salida.parent.mkdir(parents=True, exist_ok=True)
    if filas:
        with open(salida, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(filas[0]))
            w.writeheader()
            w.writerows(filas)
    if filas_real:
        with open(salida.with_name(salida.stem + "_real.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(filas_real[0]))
            w.writeheader()
            w.writerows(filas_real)


if __name__ == "__main__":
    main()
