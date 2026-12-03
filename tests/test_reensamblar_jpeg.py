"""Reunir fotos JPEG en trozos sin el índice de la tarjeta (reensamblar_jpeg, experimento E1)."""
from __future__ import annotations

import io
import random
import sys
from pathlib import Path

import numpy as np
from PIL import Image

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from recuperador.core import reensamblar_jpeg as rj  # noqa: E402
from recuperador.core.recuperacion import recuperar  # noqa: E402
from recuperador.core.tipos import OK, PARCIAL  # noqa: E402
from tests.test_recuperacion import ImagenFat, guardar, hacer_exif, hacer_jpeg  # noqa: E402


def foto_rst(semilla: int, ancho: int = 320, alto: int = 240, filas: int = 1, exif: bytes | None = None) -> bytes:
    """Foto sintética con degradado, ondas y grano, con un RST cada `filas` filas de MCU
    (sin marcas de reinicio si `filas` es 0)."""
    rng = np.random.default_rng(semilla)
    y, x = np.mgrid[0:alto, 0:ancho] / max(ancho, alto)
    f = rng.uniform(3, 12, 3)
    rgb = np.stack([np.sin(f[k] * x + rng.uniform(0, 6)) * np.cos(f[k] * y) for k in range(3)], -1)
    img = np.clip((rgb * 0.4 + 0.5 + rng.normal(0, 0.05, rgb.shape)) * 255, 0, 255).astype(np.uint8)
    b = io.BytesIO()
    extra = {"exif": exif} if exif else {}
    if filas:
        extra["restart_marker_rows"] = filas
    Image.fromarray(img).save(b, "JPEG", quality=90, **extra)
    return b.getvalue()


def _trozos(n: int, cortes: int, rng: random.Random, desde: int = 1) -> list[list[int]]:
    """Índices 0..n-1 partidos en `cortes`+1 tramos seguidos (ninguno vacío); el primer
    corte, no antes de `desde` (la cabecera hasta el SOS queda entera)."""
    puntos = sorted(rng.sample(range(desde, n), cortes))
    return [list(range(a, b)) for a, b in zip([0, *puntos], [*puntos, n])]


def tarjeta_formateada(fotos: list[bytes], cortes: int = 2, semilla: int = 1, spc: int = 8,
                       relleno: bool = True):
    """FAT32 «formateada»: las fotos están en el disco, en trozos barajados, pero la FAT y el
    directorio están vacíos (no hay cadena que seguir ni nombres)."""
    rng = random.Random(semilla)
    v = ImagenFat("FAT32", 1200, spc=spc)
    cs = v.cs
    piezas = []                     # (foto, [índices de cluster dentro de la foto])
    for i, d in enumerate(fotos):
        n = -(-len(d) // cs)
        try:
            desde = -(-(rj.leer_cabecera(d).inicio_datos + 1) // cs)
        except rj.Invalido:
            desde = 1
        for t in _trozos(n, cortes, rng, max(1, desde)):
            piezas.append((i, t))
    # la cabecera de cada foto queda antes que el resto de sus trozos, como en una tarjeta
    rng.shuffle(piezas)
    piezas.sort(key=lambda p: 0 if p[1][0] == 0 else 1)
    cab = [p for p in piezas if p[1][0] == 0]
    resto = [p for p in piezas if p[1][0] != 0]
    rng.shuffle(resto)
    c = 10
    for i, t in cab + resto:
        d = fotos[i]
        for k in t:
            trozo = d[k * cs: (k + 1) * cs]
            v.datos[v.off(c): v.off(c) + len(trozo)] = trozo
            c += 1
        if relleno:
            # entre trozos, algo de otro archivo que no es una foto
            basura = rng.randbytes(cs)
            v.datos[v.off(c): v.off(c) + cs] = basura
            c += 1
    return v


def test_fotos_en_trozos_en_tarjeta_formateada_se_reunen(tmp_path):
    fotos = [foto_rst(s) for s in (1, 2, 3)]
    v = tarjeta_formateada(fotos, cortes=2)
    informe: dict = {}
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal", informe=informe)
    salidas = [r for r in res if r.salida is not None]
    assert sorted(r.salida.read_bytes() for r in salidas) == sorted(fotos)
    assert all(r.estado == OK and "trozos" in r.detalle for r in salidas)
    assert informe["reunidas_por_contenido"] == 3
    assert informe["vistas_previas"] == 0
    # no quedan archivos de antes (la foto a medias) en la carpeta
    assert sorted(p.name for p in (tmp_path / "sal").iterdir()) == sorted(r.salida.name for r in salidas)


def test_foto_con_exif_y_rst_cada_dos_filas(tmp_path):
    """Cabecera grande (EXIF con miniatura) y un RST cada dos filas: bordes verticales."""
    mini = hacer_jpeg(7, 160, 120)
    fotos = [foto_rst(s, filas=2, exif=hacer_exif(miniatura=mini)) for s in (4, 5)]
    v = tarjeta_formateada(fotos, cortes=2, semilla=3)
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    salidas = [r for r in res if r.salida is not None and r.estado == OK]
    assert sorted(r.salida.read_bytes() for r in salidas) == sorted(fotos)


def test_intervalo_menor_que_una_fila(tmp_path):
    """Intervalos de reinicio más cortos que una fila: se comparan bordes de lado."""
    def con_dri(d: bytes, mcus: int) -> bytes:
        # se vuelve a codificar con un DRI de `mcus` MCU (Pillow solo da filas enteras: se
        # usa `restart_marker_blocks`)
        im = Image.open(io.BytesIO(d))
        b = io.BytesIO()
        im.save(b, "JPEG", quality=90, restart_marker_blocks=mcus)
        return b.getvalue()
    fotos = [con_dri(foto_rst(s), 7) for s in (8, 9)]
    assert rj.leer_cabecera(fotos[0]).reinicio == 7
    v = tarjeta_formateada(fotos, cortes=2, semilla=5)
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    salidas = [r for r in res if r.salida is not None and r.estado == OK]
    assert sorted(r.salida.read_bytes() for r in salidas) == sorted(fotos)


def test_sin_marcas_de_reinicio_se_reunen_con_el_metodo_secuencial(tmp_path):
    """Sin RST no hay uniones sueltas que probar: se decodifica el prefijo real más cada
    candidato (libjpeg a 1/8) y se elige con el que la imagen sigue sin salto."""
    fotos = [foto_rst(s, 640, 480, filas=0) for s in (10, 11, 12)]
    assert all(rj.leer_cabecera(f).reinicio == 0 for f in fotos)
    v = tarjeta_formateada(fotos, cortes=2, semilla=7)
    informe: dict = {}
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal", informe=informe)
    # salen enteras, pero PARCIAL: sin RST nada confirma cada unión (dos disparos de la
    # misma escena empalman sin salto), así que se avisa en vez de darlas por buenas
    reunidas = [r for r in res if r.estado == PARCIAL and r.salida is not None and "trozos" in r.detalle]
    assert sorted(r.salida.read_bytes() for r in reunidas) == sorted(fotos)
    assert informe["reunidas_sin_confirmar"] == 3
    assert informe["reunidas_por_contenido"] == 0


def test_secuencial_no_da_por_buena_una_foto_distinta(tmp_path):
    """Con trozos que faltan (sobrescritos), lo que no se puede reunir no sale como OK."""
    fotos = [foto_rst(s, 640, 480, filas=0) for s in (20, 21)]
    v = tarjeta_formateada(fotos, cortes=2, semilla=9)
    # se borra un trozo del medio de cada foto: no hay camino verdadero completo
    for i, d in enumerate(fotos):
        medio = d[len(d) // 2: len(d) // 2 + 64]
        p = bytes(v.datos).find(medio)
        c0 = p - p % v.cs
        v.datos[c0: c0 + v.cs] = bytes(v.cs)
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    for r in res:
        if r.estado == OK and r.salida is not None:
            assert r.salida.read_bytes() in fotos


def test_escanear_descarta_lo_que_no_es_una_foto():
    assert rj._escanear(bytes(4096)) is None
    assert rj._escanear(b"\xff" * 4096) is None
    assert rj._escanear(random.Random(1).randbytes(4096)) is None
    d = foto_rst(12)
    c = rj.leer_cabecera(d)
    medio = d[c.inicio_datos + 3000: c.inicio_datos + 3000 + 4096]
    b = rj._escanear(medio)
    assert b is not None and b.marcas


def test_cada_intervalo_de_una_foto_decodifica_exacto():
    d = foto_rst(13)
    c = rj.leer_cabecera(d)
    marcas = [m.start() for m in rj._MARCA.finditer(d, c.inicio_datos)]
    assert len(marcas) == c.rst_esperados + 1           # los RST y el FFD9
    bordes = [c.inicio_datos - 2, *marcas]
    for k in range(len(bordes) - 1):
        f = rj._franja(c, d[bordes[k] + 2: bordes[k + 1]],
                       c.mcus_ultimo if k == len(bordes) - 2 else c.reinicio)
        assert f is not None and f.shape == (8 * c.vmax, c.mcus_fila * 8 * c.hmax)
    # un byte de más ya no encaja
    assert rj._franja(c, d[bordes[0] + 2: bordes[1]] + b"\x00", c.reinicio) is None


def test_medir_no_se_salta_la_cabecera_de_otra_foto(tmp_path):
    """Al medir una foto en trozos, el recorrido de sus segmentos seguía por la basura de
    detrás y llegaba al FFD9 de otra foto: se daba por «entera» y la búsqueda se saltaba
    las cabeceras de por medio (aquí se perdían 3 de las 4 fotos)."""
    fotos = [foto_rst(110 + k) for k in range(4)]
    v = tarjeta_formateada(fotos, cortes=3, semilla=11)
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    salidas = [r for r in res if r.salida is not None and r.estado == OK]
    assert sorted(r.salida.read_bytes() for r in salidas) == sorted(fotos)


def _reunir_tarjeta(tmp_path, semilla: int, filas: int, spc: int):
    """(fotos idénticas, OK que no son ninguna foto) de 4 fotos iguales de tamaño y tablas.
    Cuentan como idénticas también las que salen PARCIAL por no poder confirmarse."""
    fotos = [foto_rst(semilla * 10 + k, filas=filas) for k in range(4)]
    v = tarjeta_formateada(fotos, cortes=3, semilla=semilla, spc=spc)
    t = tmp_path / f"t{semilla}_{filas}_{spc}"
    t.mkdir()
    res = recuperar(guardar(t, v.bytes()), t / "sal")
    ok = [r.salida.read_bytes() for r in res if r.estado == OK and r.salida is not None]
    todas = [r.salida.read_bytes() for r in res if r.salida is not None]
    return sum(f in todas for f in fotos), sum(b not in fotos for b in ok)


def test_trozos_que_empiezan_sin_marcador(tmp_path):
    """Clusters de 512 B con un RST por fila (~2 KB): casi todos los trozos empiezan en un
    cluster sin ningún marcador. Antes no se reunía ninguna; ahora la mayoría."""
    buenas = falsas = 0
    for s in (1, 2, 3, 4):
        b, f = _reunir_tarjeta(tmp_path, s, 1, 1)
        buenas += b
        falsas += f
    assert falsas == 0
    assert buenas >= 6


def test_fotos_con_las_mismas_tablas_no_dan_ok_falsas(tmp_path):
    """Con el mismo tamaño y tablas, la cola de una foto seguida del trozo de otra decodifica
    exacto (el Huffman se resincroniza): estos casos daban fotos «OK» mezcladas."""
    for s in (1, 4, 8, 9):
        _b, f = _reunir_tarjeta(tmp_path, s, 2, 4)
        assert f == 0, s
