"""Decodificador mínimo de JPEG baseline para intervalos de reinicio (RST) sueltos.

Solo lo necesario para el experimento E1: leer las tablas de una cabecera, decodificar UN
intervalo de reinicio (DC se reinicia en cada RST, así que se decodifica sin el resto del
archivo) y devolver la luminancia de esa franja. Si los bytes no forman exactamente
`mcus` MCU terminando en el último byte (con relleno de unos), el intervalo es inválido.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

ZIGZAG = np.array([
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27,
    20, 13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58,
    59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63])

_C = np.array([[(np.sqrt(1 / 8) if u == 0 else np.sqrt(2 / 8)) * np.cos((2 * x + 1) * u * np.pi / 16)
                for x in range(8)] for u in range(8)])


class Invalido(Exception):
    pass


def _tabla(bits: list[int], vals: bytes) -> list[int]:
    """Tabla de 16 bits: entrada = (largo << 8) | símbolo; 0 = código inexistente."""
    lut = [0] * 65536
    code = k = 0
    for largo in range(1, 17):
        for _ in range(bits[largo - 1]):
            v = (largo << 8) | vals[k]
            ini = code << (16 - largo)
            lut[ini: ini + (1 << (16 - largo))] = [v] * (1 << (16 - largo))
            code += 1
            k += 1
        code <<= 1
    return lut


@dataclass
class Cabecera:
    ancho: int = 0
    alto: int = 0
    reinicio: int = 0
    cuant: dict = field(default_factory=dict)
    dc: dict = field(default_factory=dict)
    ac: dict = field(default_factory=dict)
    comps: list = field(default_factory=list)       # (id, h, v, tq, td, ta) en orden de escaneo
    hmax: int = 1
    vmax: int = 1
    inicio_datos: int = 0

    @property
    def mcus_fila(self) -> int:
        return -(-self.ancho // (8 * self.hmax))

    @property
    def mcus_intervalo(self) -> int:
        return self.reinicio


def leer_cabecera(d: bytes) -> Cabecera:
    if d[:2] != b"\xff\xd8":
        raise Invalido("no empieza con SOI")
    c = Cabecera()
    sof: dict[int, tuple] = {}
    p = 2
    while p + 4 <= len(d):
        if d[p] != 0xFF:
            raise Invalido("marcador esperado")
        m = d[p + 1]
        n = int.from_bytes(d[p + 2: p + 4], "big")
        s = d[p + 4: p + 2 + n]
        if m == 0xDB:
            i = 0
            while i < len(s):
                pq, tq = s[i] >> 4, s[i] & 15
                if pq:
                    raise Invalido("tablas de 16 bits")
                c.cuant[tq] = np.frombuffer(s[i + 1: i + 65], np.uint8).astype(np.float64)
                i += 65
        elif m == 0xC4:
            i = 0
            while i < len(s):
                tc, th = s[i] >> 4, s[i] & 15
                bits = list(s[i + 1: i + 17])
                vals = s[i + 17: i + 17 + sum(bits)]
                (c.ac if tc else c.dc)[th] = _tabla(bits, vals)
                i += 17 + sum(bits)
        elif m == 0xC0:
            c.alto = int.from_bytes(s[1:3], "big")
            c.ancho = int.from_bytes(s[3:5], "big")
            for k in range(s[5]):
                cid, hv, tq = s[6 + 3 * k], s[7 + 3 * k], s[8 + 3 * k]
                sof[cid] = (hv >> 4, hv & 15, tq)
        elif m in (0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            raise Invalido("solo baseline")
        elif m == 0xDD:
            c.reinicio = int.from_bytes(s[:2], "big")
        elif m == 0xDA:
            for k in range(s[0]):
                cid, t = s[1 + 2 * k], s[2 + 2 * k]
                h, v, tq = sof[cid]
                c.comps.append((cid, h, v, tq, t >> 4, t & 15))
            c.hmax = max(x[1] for x in c.comps)
            c.vmax = max(x[2] for x in c.comps)
            c.inicio_datos = p + 2 + n
            return c
        p += 2 + n
    raise Invalido("sin SOS")


def quitar_relleno(b: bytes) -> bytes:
    """FF00 -> FF. Cualquier otro marcador dentro del intervalo lo invalida."""
    if b.count(b"\xff") != b.count(b"\xff\x00"):
        raise Invalido("marcador dentro del intervalo")
    return b.replace(b"\xff\x00", b"\xff")


def decodificar_intervalo(c: Cabecera, datos: bytes, mcus: int | None = None) -> np.ndarray:
    """Luminancia (alto de MCU x ancho) de un intervalo de reinicio. `datos` va sin el RST
    final y con el relleno de bytes ya quitado. Lanza Invalido si no encaja exacto."""
    mcus = mcus or c.mcus_intervalo
    d = datos + b"\xff\xff\xff\xff"
    nbits = len(datos) * 8
    pos = 0

    def leer(n: int) -> int:
        nonlocal pos
        q = pos >> 3
        v = ((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (24 - (pos & 7) - n) & ((1 << n) - 1)
        pos += n
        return v

    def simbolo(lut) -> int:
        nonlocal pos
        q = pos >> 3
        if q > len(datos) + 1:
            raise Invalido("se acabaron los bytes")
        v = lut[((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (8 - (pos & 7)) & 0xFFFF]
        if not v:
            raise Invalido("código Huffman inexistente")
        pos += v >> 8
        return v & 0xFF

    comp_y = c.comps[0]
    _, hy, vy, tqy, _, _ = comp_y
    qzz = c.cuant[tqy]                       # en el archivo viene en zigzag
    bloques_y = np.zeros((mcus * hy * vy, 64))
    by = 0
    for _ in range(mcus):
        for (cid, h, v, tq, td, ta) in c.comps:
            dct, act = c.dc[td], c.ac[ta]
            es_y = cid == comp_y[0]
            for _b in range(h * v):
                s = simbolo(dct)
                if s:
                    x = leer(s)
                    dif = x if x >= (1 << (s - 1)) else x - (1 << s) + 1
                else:
                    dif = 0
                k = 1
                coef = bloques_y[by] if es_y else None
                if es_y:
                    coef[0] = dif     # se acumula después (predicción DC)
                while k < 64:
                    rs = simbolo(act)
                    r, s = rs >> 4, rs & 15
                    if s == 0:
                        if r == 15:
                            k += 16
                            if k > 63:
                                raise Invalido("ZRL fuera del bloque")
                            continue
                        break
                    k += r
                    if k > 63:
                        raise Invalido("coeficiente fuera del bloque")
                    x = leer(s)
                    if es_y:
                        coef[k] = x if x >= (1 << (s - 1)) else x - (1 << s) + 1
                    k += 1
                if es_y:
                    by += 1
        if pos > nbits:
            raise Invalido("se acabaron los bytes")
    resto = nbits - pos
    if resto < 0 or resto >= 8:
        raise Invalido("no termina en el último byte")
    if resto and leer(resto) != (1 << resto) - 1:
        raise Invalido("relleno final distinto de unos")
    # DC: diferencias -> valores (la predicción va por componente, en orden de bloques)
    bloques_y[:, 0] = np.cumsum(bloques_y[:, 0])
    coef = bloques_y * qzz                                 # aún en zigzag
    nat = np.zeros_like(coef)
    nat[:, ZIGZAG] = coef
    px = _C.T @ nat.reshape(-1, 8, 8) @ _C + 128
    # montar la franja: cada MCU tiene hy x vy bloques de Y, en orden de filas
    franja = px.reshape(mcus, vy, hy, 8, 8).transpose(1, 3, 0, 2, 4).reshape(vy * 8, mcus * hy * 8)
    return np.clip(franja, 0, 255)
