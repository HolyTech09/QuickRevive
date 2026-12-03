"""E1: tarjeta sintética con JPEG fragmentados (todas las fotos de «la misma cámara»).

Nada personal: las fotos son fractales, degradados y ruido generados aquí.
"""
from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from PIL import Image

ANCHO, ALTO, CALIDAD = 640, 480, 90


def foto(rng: np.random.Generator) -> bytes:
    """Foto sintética variada: fractal de Mandelbrot con zoom al azar, coloreado, más
    degradado y grano. Misma cámara para todas: 640x480, calidad 90, RST por fila de MCU."""
    cx, cy = rng.uniform(-0.8, -0.3), rng.uniform(-0.6, 0.6)
    esc = 10 ** rng.uniform(-2.2, 0.2)
    x = np.linspace(cx - esc * 1.33, cx + esc * 1.33, ANCHO)
    y = np.linspace(cy - esc, cy + esc, ALTO)
    c = x[None, :] + 1j * y[:, None]
    z = np.zeros_like(c)
    n = np.zeros(c.shape)
    for k in range(80):
        z = np.where(np.abs(z) <= 2, z * z + c, z)
        n += np.abs(z) <= 2
    fase = rng.uniform(0, 2 * np.pi, 3)
    t = n / 80
    rgb = np.stack([np.sin(6 * t + f) for f in fase], -1) * 0.5 + 0.5
    grad = np.linspace(0, 1, ANCHO)[None, :, None] * rng.uniform(-0.3, 0.3, 3)
    grano = rng.normal(0, rng.uniform(0.01, 0.06), rgb.shape)
    img = np.clip((rgb + grad + grano) * 255, 0, 255).astype(np.uint8)
    b = io.BytesIO()
    Image.fromarray(img).save(b, "JPEG", quality=CALIDAD, restart_marker_rows=1)
    return b.getvalue()


@dataclass
class Tarjeta:
    clusters: list[bytes]           # el disco, cluster a cluster
    fotos: list[bytes]              # originales de las fotos con cabecera
    verdad: list[list[int]]         # clusters de cada foto, en orden
    cabeceras: list[int]            # cluster donde empieza cada foto (mismo orden que fotos)
    senuelos: int                   # fotos borradas a las que les falta la cabecera
    tam_cluster: int


def hacer(n_fotos: int, tam_cluster: int, p: float, semilla: int,
          senuelos: int = 0, basura: float = 0.1) -> Tarjeta:
    """`p`: probabilidad de que, entre dos clusters seguidos de una foto, la foto salte a
    otro sitio del disco. `senuelos`: fotos de la misma cámara cuyo primer cluster se perdió
    (sus otros clusters quedan sueltos y confunden). `basura`: fracción de clusters de relleno."""
    rng = np.random.default_rng(semilla)
    todas = [foto(rng) for _ in range(n_fotos + senuelos)]
    trozos: list[tuple[int, list[bytes]]] = []        # (foto o -1, clusters seguidos)
    for i, d in enumerate(todas):
        cl = [d[k: k + tam_cluster] for k in range(0, len(d), tam_cluster)]
        ult = cl[-1]
        cl[-1] = ult + rng.bytes(tam_cluster - len(ult))     # resto del cluster: lo que hubiera antes
        if i >= n_fotos:
            cl[0] = bytes(tam_cluster)                         # señuelo: cabecera sobrescrita
        pieza = [cl[0]]
        for c in cl[1:]:
            if rng.random() < p:
                trozos.append((i, pieza))
                pieza = []
            pieza.append(c)
        trozos.append((i, pieza))
    n_basura = int(basura * sum(len(t[1]) for t in trozos))
    for _ in range(n_basura):
        trozos.append((-1, [rng.bytes(tam_cluster)]))
    orden = rng.permutation(len(trozos))
    clusters: list[bytes] = []
    donde: dict[int, list[int]] = {}
    for k in orden:
        i, pieza = trozos[k]
        for c in pieza:
            if i >= 0:
                donde.setdefault(i, []).append(len(clusters))
            clusters.append(c)
    # el orden de los clusters de cada foto: el de sus piezas en la foto, no en el disco
    verdad = []
    for i in range(n_fotos):
        cl_disco = donde[i]
        contenido = [clusters[x] for x in cl_disco]
        orig = [todas[i][k: k + tam_cluster] for k in range(0, len(todas[i]), tam_cluster)]
        orden_foto = []
        usados = set()
        for k, o in enumerate(orig):
            for x, cnt in zip(cl_disco, contenido):
                if x not in usados and cnt[:len(o)] == o:
                    orden_foto.append(x)
                    usados.add(x)
                    break
        verdad.append(orden_foto)
    return Tarjeta(clusters, todas[:n_fotos], verdad, [v[0] for v in verdad], senuelos, tam_cluster)


def reconstruir(t: Tarjeta, camino: list[int]) -> bytes:
    d = b"".join(t.clusters[c] for c in camino)
    fin = d.find(b"\xff\xd9")
    return d[: fin + 2] if fin >= 0 else d


def carving_contiguo(t: Tarjeta) -> list[list[int]]:
    """Lo que hace hoy un carver (y QuickRevive sin índice): desde la cabecera, clusters
    seguidos hasta el fin de imagen."""
    caminos = []
    for h in t.cabeceras:
        cam = [h]
        while b"\xff\xd9" not in t.clusters[cam[-1]] and cam[-1] + 1 < len(t.clusters) and len(cam) < 64:
            cam.append(cam[-1] + 1)
        caminos.append(cam)
    return caminos


def puntuar(t: Tarjeta, caminos: list[list[int]]) -> dict:
    """caminos[i] = clusters propuestos para la foto i (en el orden de t.cabeceras)."""
    identicas = sum(reconstruir(t, cam) == f for cam, f in zip(caminos, t.fotos))
    return {"identicas": identicas, "total": len(t.fotos), "pct": 100 * identicas / len(t.fotos)}
