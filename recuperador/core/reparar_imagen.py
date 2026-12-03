"""Reparacion y conversion de fotos.

Reglas que se respetan aqui:
- El archivo origen solo se abre para lectura.
- Nunca se sobrescribe nada (tipos.ruta_unica).
- Un resultado solo es OK si se decodifico completo; si hubo perdida es PARCIAL.

Tecnicas (en cascada, se queda el mejor resultado validado):
1. Recortar basura antes del inicio real / corregir extension.
2. JPEG cortado: decodificar lo que haya y medir cuantas filas son reales.
3. JPEG con cabecera rota: reconstruirla con piezas propias, de una foto de
   referencia, o con tablas estandar y dimensiones deducidas.
4. JPEG con datos rotos a mitad: resincronizar en los marcadores RST.
5. Vista previa embebida (EXIF o JPEG dentro de un RAW) como ultimo recurso.
6. PNG: firma, CRC, IEND ausente, IDAT parcial.
7. GIF/BMP/TIFF/WEBP: lo que Pillow permita con carga truncada.
"""
from __future__ import annotations

import io
import re
import struct
import subprocess
import sys
import threading
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageFile, ImageOps, ImageStat

from . import seguridad
from .tipos import FALLO, OK, PARCIAL, Diagnostico, ResultadoArchivo, ruta_unica

FORMATOS_SALIDA_IMAGEN: list[str] = ["JPG", "PNG", "TIFF", "WEBP", "BMP"]

_EXT = {"JPG": ".jpg", "PNG": ".png", "TIFF": ".tif", "WEBP": ".webp", "BMP": ".bmp",
        "GIF": ".gif", "NEF": ".nef", "CR2": ".cr2", "ARW": ".arw", "DNG": ".dng"}
_PIL = {"JPG": "JPEG", "PNG": "PNG", "TIFF": "TIFF", "WEBP": "WEBP", "BMP": "BMP", "GIF": "GIF"}
_RAW = ("NEF", "CR2", "ARW", "DNG")
_EXT_DE_TIPO = {
    "JPG": {"jpg", "jpeg", "jpe", "jfif", "mpo"}, "PNG": {"png"}, "TIFF": {"tif", "tiff"},
    "WEBP": {"webp"}, "BMP": {"bmp", "dib"}, "GIF": {"gif"}, "NEF": {"nef"}, "CR2": {"cr2"},
    "ARW": {"arw"}, "DNG": {"dng"},
}
_ALIAS = {"JPEG": "JPG", "TIF": "TIFF"}

_FIRMA_PNG = b"\x89PNG\r\n\x1a\n"
_CABEZA = 1 << 20                 # bytes que se miran para detectar el formato
_TAM_MAX = 1536 * 1024 * 1024     # mas grande que esto no es una foto razonable
_PIXELES_MAX = Image.MAX_IMAGE_PIXELS or 89_478_485    # por encima, Pillow lo trata como bomba
_CRUDO_MAX = 1 << 30              # tope de memoria para los datos descomprimidos de un PNG

_candado = threading.Lock()       # LOAD_TRUNCATED_IMAGES es global en Pillow

_RE_MARCA = re.compile(rb"\xff+([^\x00\xff])")
_RE_FIN = re.compile(rb"\xff+[^\x00\xff\xd0-\xd7]")
_RE_RST = re.compile(rb"\xff[\xd0-\xd7]")
_RE_SOS = re.compile(rb"\xff\xda\x00([\x08\x0a\x0c\x0e])([\x01-\x04])", re.S)
_RE_FIRMAS = re.compile(
    rb"\xff\xd8\xff[\xc0-\xfe]|\x89PNG\r\n\x1a\n|GIF8[79]a|RIFF....WEBP", re.S)
_RE_CHUNK = re.compile(rb"IDAT|IEND|PLTE|tRNS|IHDR")


# ---------------------------------------------------------------------------
# Estructuras internas
# ---------------------------------------------------------------------------
@dataclass
class _Det:
    tipo: Optional[str]            # None = no es una foto
    inicio: Optional[int] = 0      # desplazamiento del inicio real; None = sin firma
    firma_rota: bool = False       # solo PNG


@dataclass
class _Cand:
    estado: str
    detalle: str
    tipo: str                          # formato de `datos` / de `imagen`
    tam: tuple[int, int]
    datos: Optional[bytes] = None      # bytes listos para escribir tal cual
    imagen: Optional[Image.Image] = None   # imagen ya decodificada (para recodificar)
    fraccion: float = 1.0
    exif: Optional[bytes] = None
    icc: Optional[bytes] = None
    intacto: bool = False              # el archivo original, sin tocar
    vista_previa: bool = False
    medido: bool = True                # False: hay daño, pero `fraccion` es solo una suposicion
    forma: str = ""                    # "cortada" | "danada" | "tramos" | "" (como es la perdida)

    def clave(self) -> tuple:
        if self.estado == OK:
            return (2, 1.0)
        if self.vista_previa:
            return (0, 0.25)       # gana a un parcial de menos del 25 %
        return (1 if self.fraccion >= 0.25 else -1, self.fraccion)


@dataclass
class _Analisis:
    tipo: Optional[str]
    cand: Optional[_Cand]
    problemas: list[str] = field(default_factory=list)
    motivo: str = ""               # por que no se pudo (si cand es None)


@dataclass
class _Jpeg:
    segs: list[tuple[int, int, int]]     # (marcador, ini, fin) antes del primer SOS
    sof: Optional[tuple]                 # (marcador, alto, ancho, [(id, h, v, tq)])
    dri: int
    sos: int                             # offset del FFDA; -1 si no hay
    ini_datos: int
    ns: int
    rota: bool                           # la cadena de segmentos se rompio

    @property
    def progresivo(self) -> bool:
        return bool(self.sof) and self.sof[0] not in (0xC0, 0xC1)

    @property
    def un_escaneo(self) -> bool:
        return bool(self.sof) and not self.progresivo and self.ns == len(self.sof[3])

    @property
    def mcu(self) -> tuple[int, int]:
        comps = self.sof[3]
        if len(comps) == 1:
            return 8, 8
        return 8 * max(c[1] for c in comps), 8 * max(c[2] for c in comps)

    @property
    def total_mcus(self) -> int:
        mw, mh = self.mcu
        return -(-self.sof[2] // mw) * -(-self.sof[1] // mh)


@dataclass
class _Escaneo:
    trozos: list[tuple[int, int, Optional[int], bool]]   # (ini, fin, rst que sigue, danado)
    fin: int
    eoi: bool
    esperados: int
    primera_mala: Optional[int]


# ---------------------------------------------------------------------------
# Utilidades de Pillow
# ---------------------------------------------------------------------------
def _abrir(d: bytes, estricto: bool, todos: bool = False) -> Optional[Image.Image]:
    """Decodifica por completo. estricto=False acepta archivos cortados."""
    with _candado:
        previo = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = not estricto
        try:
            im = Image.open(io.BytesIO(d))
            im.load()
            if todos:
                n = getattr(im, "n_frames", 1)
                for i in range(1, min(n, 2000)):
                    im.seek(i)
                    im.load()
                if n > 1:
                    im.seek(0)
                    im.load()
            return im
        except Exception:
            return None
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = previo


def _uniforme(im: Image.Image) -> bool:
    ex = im.getextrema()
    if ex and isinstance(ex[0], tuple):
        return all(a == b for a, b in ex)
    return ex[0] == ex[1]


def _filas_reales(im: Image.Image, desde_arriba: bool = False) -> int:
    """Filas con imagen de verdad: descuenta la franja lisa que deja un archivo cortado."""
    w, h = im.size

    def lisa(n: int) -> bool:      # n filas del borde, todas del mismo color?
        caja = (0, 0, w, n) if desde_arriba else (0, h - n, w, h)
        return _uniforme(im.crop(caja))

    try:
        if not lisa(1):
            return h
        lo, hi = 1, h              # lisa(lo) cierto; buscar el mayor n con lisa(n)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if lisa(mid):
                lo = mid
            else:
                hi = mid - 1
        return h - lo
    except Exception:
        return h


def _exif_de(im: Image.Image) -> Optional[bytes]:
    ex = im.info.get("exif")
    if ex:
        return ex
    try:
        e = im.getexif()
        return e.tobytes() if len(e) else None
    except Exception:
        return None


def _pct(f: float) -> int:
    return max(1, min(99, round(f * 100)))


# ---------------------------------------------------------------------------
# Deteccion por contenido
# ---------------------------------------------------------------------------
def _no_es_imagen(c: bytes) -> bool:
    """Contenedores conocidos que pueden llevar JPEG dentro pero no son fotos."""
    if c[:4] == b"RIFF" and c[8:12] != b"WEBP":
        return True
    if c[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return True
    for firma in (b"\x1a\x45\xdf\xa3", b"%PDF", b"PK\x03\x04", b"OggS", b"ID3", b"fLaC",
                  b"MZ", b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3", b"FLV", b"Rar!",
                  b"7z\xbc\xaf", b"\x1f\x8b"):
        if c.startswith(firma):
            return True
    return False


def _es_bmp(c: bytes) -> bool:
    if c[:2] != b"BM" or len(c) < 30:
        return False
    dib = struct.unpack_from("<I", c, 14)[0]
    return c[6:10] == b"\x00\x00\x00\x00" and dib in (12, 40, 52, 56, 64, 108, 124)


def _jpeg_plausible(c: bytes, p: int) -> bool:
    if c[p:p + 3] != b"\xff\xd8\xff" or p + 6 > len(c):
        return False
    m = c[p + 3]
    if m in (0xD8, 0xD9) or 0xD0 <= m <= 0xD7 or m < 0xC0:
        return False
    largo = struct.unpack_from(">H", c, p + 4)[0]
    sig = p + 4 + largo
    return largo >= 2 and (sig + 1 >= len(c) or c[sig] == 0xFF)


def _parece_jpeg_danado(c: bytes) -> bool:
    """JPEG sin firma: hay un inicio de escaneo valido o datos comprimidos tipicos."""
    if any(t in c[:65536] for t in (b"movi", b"moov", b"mdat", b"hdrl")):
        return False
    if _buscar_sos(c) is not None:
        return True
    zona = c[len(c) // 4:]
    total = zona.count(b"\xff")
    if total < 30:
        return False
    buenos = zona.count(b"\xff\x00") + len(_RE_RST.findall(zona))
    return buenos >= 0.97 * total and len(zona) / total < 2000


def _detectar(c: bytes, ext: str) -> _Det:
    if len(c) < 8 or not c.strip(b"\x00"):
        return _Det(None)
    if c[:3] == b"\xff\xd8\xff":
        return _Det("JPG", 0)
    if c[:8] == _FIRMA_PNG:
        return _Det("PNG", 0)
    if c[:6] in (b"GIF87a", b"GIF89a"):
        return _Det("GIF", 0)
    if c[:4] == b"RIFF" and c[8:12] == b"WEBP":
        return _Det("WEBP", 0)
    if c[:4] in (b"II*\x00", b"MM\x00*"):
        return _Det(_tipo_tiff(c, ext), 0)
    if _es_bmp(c):
        return _Det("BMP", 0)
    if _no_es_imagen(c):
        return _Det(None)
    e = ext.lower().lstrip(".")
    for raw in _RAW:                 # RAW con el inicio destruido: solo queda fiarse del nombre
        if e in _EXT_DE_TIPO[raw]:
            return _Det(raw, 0)
    # PNG con la firma danada: el primer bloque sigue en su sitio
    if c[12:16] == b"IHDR" and c[8:12] == b"\x00\x00\x00\x0d":
        return _Det("PNG", 8, firma_rota=True)
    # basura delante: buscar la primera firma fuerte
    for m in _RE_FIRMAS.finditer(c):
        p = m.start()
        s = m.group()
        if s[:2] == b"\xff\xd8":
            if _jpeg_plausible(c, p):
                return _Det("JPG", p)
        elif s[:4] == b"\x89PNG":
            return _Det("PNG", p)
        elif s[:3] == b"GIF":
            return _Det("GIF", p)
        elif s[:4] == b"RIFF":
            return _Det("WEBP", p)
        # (aqui no se busca TIFF: todo bloque EXIF de un JPEG lleva una cabecera TIFF dentro)
    p = c.find(b"\x00\x00\x00\x0dIHDR")
    if 0 <= p < 4096:
        return _Det("PNG", p, firma_rota=True)
    if _parece_jpeg_danado(c):
        return _Det("JPG", None)
    return _Det(None)


# ---------------------------------------------------------------------------
# TIFF / RAW
# ---------------------------------------------------------------------------
_TAM_TIPO = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


def _leer_ifds(d: bytes) -> tuple[list[dict], bool]:
    """Lee los directorios TIFF (y sub-directorios). Devuelve (lista, hay_dano)."""
    o = "<" if d[:2] == b"II" else ">"
    n = len(d)
    if n < 8:
        return [], True
    pend = [struct.unpack_from(o + "I", d, 4)[0]]
    vistos: set[int] = set()
    res: list[dict] = []
    roto = False
    while pend and len(res) < 64:
        off = pend.pop(0)
        if off in vistos:
            continue
        vistos.add(off)
        if off < 8 or off + 2 > n:
            roto = True
            continue
        cuantos = struct.unpack_from(o + "H", d, off)[0]
        if off + 2 + 12 * cuantos + 4 > n:
            roto = True
            continue
        tags: dict = {}
        for i in range(cuantos):
            tag, tipo, cnt = struct.unpack_from(o + "HHI", d, off + 2 + 12 * i)
            pos = off + 2 + 12 * i + 8
            tam = _TAM_TIPO.get(tipo)
            if tam is None or cnt > 100000:
                continue
            if tam * cnt > 4:
                pos = struct.unpack_from(o + "I", d, pos)[0]
                if pos + tam * cnt > n:
                    roto = True
                    continue
            if tipo == 3:
                tags[tag] = list(struct.unpack_from(o + f"{cnt}H", d, pos))
            elif tipo in (4, 13):
                tags[tag] = list(struct.unpack_from(o + f"{cnt}I", d, pos))
            elif tipo in (1, 2, 7):
                tags[tag] = d[pos:pos + cnt]
        res.append(tags)
        sig = struct.unpack_from(o + "I", d, off + 2 + 12 * cuantos)[0]
        if sig:
            pend.append(sig)
        sub = tags.get(330)
        if isinstance(sub, list):
            pend.extend(sub)
    for tags in res:
        for a, b in ((273, 279), (324, 325), (513, 514)):
            offs, tams = tags.get(a), tags.get(b)
            if isinstance(offs, list) and isinstance(tams, list):
                if any(x + y > n for x, y in zip(offs, tams)):
                    roto = True
    return res, roto or not res


def _tipo_tiff(c: bytes, ext: str) -> str:
    ext = ext.lower().lstrip(".")
    for raw in _RAW:
        if ext in _EXT_DE_TIPO[raw]:
            return raw
    if c[8:10] == b"CR":
        return "CR2"
    try:
        ifds, _ = _leer_ifds(c)
    except Exception:
        return "TIFF"
    if not ifds:
        return "TIFF"
    t = ifds[0]
    if 50706 in t:
        return "DNG"
    marca = t.get(271)
    marca = bytes(marca).upper() if isinstance(marca, (bytes, bytearray)) else b""
    if 330 in t and b"NIKON" in marca:
        return "NEF"
    if 330 in t and b"SONY" in marca:
        return "ARW"
    return "TIFF"


# ---------------------------------------------------------------------------
# JPEG: lectura de estructura
# ---------------------------------------------------------------------------
def _parsear_jpeg(d: bytes) -> _Jpeg:
    j = _Jpeg([], None, 0, -1, 0, 0, False)
    n = len(d)
    p = 2
    while p + 4 <= n:
        if d[p] != 0xFF:
            j.rota = True
            break
        m = d[p + 1]
        if m == 0xFF:
            p += 1
            continue
        if m in (0x01, 0xD8) or 0xD0 <= m <= 0xD7:
            p += 2
            continue
        if m == 0xD9 or m == 0x00:
            j.rota = m == 0x00
            break
        largo = struct.unpack_from(">H", d, p + 2)[0]
        fin = p + 2 + largo
        if largo < 2 or fin > n:
            j.rota = True
            break
        if m == 0xDA:
            ns = d[p + 4]
            if largo != 6 + 2 * ns:
                j.rota = True
                break
            j.sos, j.ini_datos, j.ns = p, fin, ns
            break
        j.segs.append((m, p, fin))
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            sof = _leer_sof(d[p:fin])
            if sof is None:
                j.rota = True
                break
            j.sof = sof
        elif m == 0xDD and largo == 4:
            j.dri = struct.unpack_from(">H", d, p + 4)[0]
        p = fin
    else:
        j.rota = True
    return j


def _leer_sof(seg: bytes) -> Optional[tuple]:
    """seg = segmento completo (FF Cn largo ...). None si no es coherente."""
    if len(seg) < 10:
        return None
    largo, prec, alto, ancho, nc = struct.unpack_from(">HBHHB", seg, 2)
    if largo != 8 + 3 * nc or len(seg) != largo + 2 or nc not in (1, 3, 4):
        return None
    if prec not in (8, 12) or alto == 0 or ancho == 0:
        return None
    comps = []
    for i in range(nc):
        cid, hv, tq = seg[10 + 3 * i: 13 + 3 * i]
        h, v = hv >> 4, hv & 15
        if not (1 <= h <= 4 and 1 <= v <= 4 and tq <= 3):
            return None
        comps.append((cid, h, v, tq))
    return (seg[1], alto, ancho, comps)


def _fin_jpeg(d: bytes, off: int) -> Optional[int]:
    """Offset justo despues del EOI del JPEG que empieza en `off` (None si no cierra)."""
    n = len(d)
    p = off + 2
    for _ in range(100000):
        if p + 4 > n or d[p] != 0xFF:
            return None
        m = d[p + 1]
        if m == 0xFF:
            p += 1
            continue
        if m == 0xD9:
            return p + 2
        if m in (0x01, 0xD8) or 0xD0 <= m <= 0xD7:
            p += 2
            continue
        largo = struct.unpack_from(">H", d, p + 2)[0]
        if largo < 2 or p + 2 + largo > n:
            return None
        p += 2 + largo
        if m == 0xDA:
            f = _RE_FIN.search(d, p)
            if not f:
                return None
            p = f.end() - 2
    return None


def _intervalos(d: bytes, j: _Jpeg, ini: Optional[int] = None) -> _Escaneo:
    """Parte el escaneo (JPEG de un solo escaneo) en tramos separados por RST."""
    ini = j.ini_datos if ini is None else ini
    dri = j.dri
    esperados = -(-j.total_mcus // dri) if dri else 0
    trozos: list = []
    ini_t, danado, corte = ini, False, None
    primera = None
    n_rst = 0
    fin, eoi = len(d), False
    for m in _RE_MARCA.finditer(d, ini):
        b = d[m.end() - 1]
        a = m.start()
        if 0xD0 <= b <= 0xD7 and dri:
            trozos.append((ini_t, a if corte is None else corte, b - 0xD0,
                           danado or a == ini_t))       # un tramo vacio nunca es normal
            n_rst += 1
            ini_t, danado, corte = m.end(), False, None
            continue
        if dri and n_rst >= esperados - 1:
            fin, eoi = a, b == 0xD9
            break
        if b == 0xD9:
            resto = d[m.end(): m.end() + 4096]
            if (not dri or not resto.strip(b"\x00") or resto[:2] == b"\xff\xd8"
                    or not _RE_RST.search(d, m.end())):
                fin, eoi = a, True
                break
        elif b == 0xD8:
            fin = a
            break
        danado = True
        if corte is None:
            corte = a
        if primera is None:
            primera = a
    trozos.append((ini_t, min(fin, len(d)) if corte is None else corte, None, danado))
    return _Escaneo(trozos, fin, eoi, esperados, primera)


def _resincronizar(d: bytes, j: _Jpeg, esc: _Escaneo) -> Optional[tuple[bytes, int, int]]:
    """Reescribe el escaneo saltando los tramos rotos. Devuelve (bytes, malos, total)."""
    if not j.dri:
        return None
    piezas: list[bytes] = []
    malos = 0
    marca = None                       # donde insertar tramos vacios que falten
    for a, b, rst, danado in esc.trozos:
        piezas.append(d[a:b])
        if danado:
            malos += 1
            marca = len(piezas)
        if rst is not None:
            falta = (rst - (len(piezas) - 1)) % 8
            if falta:
                if not danado:
                    malos += 1
                piezas.extend([b""] * falta)
                malos += falta
                marca = len(piezas)
    deficit = esc.esperados - len(piezas)
    if deficit > 0 and esc.eoi and marca is not None:
        piezas[marca:marca] = [b""] * deficit
        malos += deficit
    if malos == 0:
        return None
    out = bytearray(d[:j.ini_datos])
    for i, p in enumerate(piezas):
        if i:
            out += bytes((0xFF, 0xD0 + (i - 1) % 8))
        out += p
    out += b"\xff\xd9"
    return bytes(out), malos, max(esc.esperados, len(piezas))


# ---------------------------------------------------------------------------
# JPEG: segunda opinion con ffmpeg (Pillow no avisa de datos corruptos)
# ---------------------------------------------------------------------------
_ffmpeg_exe: Optional[str] = None
_RE_FF_ERR = re.compile(r"error count|overread|error y=|EOI missing|bad vlc|error dc|"
                        r"invalid data|mismatch|corrupt", re.I)


def _ffmpeg_revisar(d: bytes) -> Optional[tuple[bool, Optional[int]]]:
    """(hay_errores, fila_mcu_del_primer_error) o None si ffmpeg no esta disponible."""
    global _ffmpeg_exe
    try:
        if _ffmpeg_exe is None:
            import imageio_ffmpeg
            _ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        p = subprocess.run(
            [_ffmpeg_exe, "-hide_banner", "-v", "warning", "-f", "jpeg_pipe", "-i", "-",
             "-f", "null", "-"],
            input=d, capture_output=True, timeout=120, creationflags=banderas)
    except Exception:
        return None
    texto = p.stderr.decode("utf-8", "replace")
    if not _RE_FF_ERR.search(texto):
        return (False, None)
    m = re.search(r"error y=(\d+)", texto)
    return (True, int(m.group(1)) if m else None)


_CEROS_SEGUIDOS = bytes(512)          # un sector entero a cero dentro de los datos comprimidos
_EFES_SEGUIDOS = b"\xff" * 64         # memoria borrada: tampoco puede aparecer ahi


def _ceros_plausibles(d: bytes, j: _Jpeg) -> bool:
    """¿Puede una ristra larga de ceros ser parte legitima de los datos comprimidos?

    Solo si, con las tablas de ESTE archivo, "todo ceros" significa "bloque liso"
    (el codigo mas corto de cada tabla es 'sin cambio' / 'fin de bloque'), cosa que
    pasa en imagenes con zonas planas guardadas con tablas optimizadas. Con las
    tablas normales de las camaras, medio millar de bytes a cero seguidos no puede
    salir de una foto: es un hueco (sector ilegible, espacio sin escribir).
    """
    tablas = 0
    for m, a, b in j.segs:
        if m != 0xC4:
            continue
        q = a + 4
        while q + 17 <= b:
            n = sum(d[q + 1: q + 17])
            if n == 0 or q + 17 + n > b:
                return False
            if d[q + 17] != 0:           # primer simbolo = codigo "todo ceros"
                return False
            tablas += 1
            q += 17 + n
    return tablas > 0


def _relleno_en_escaneo(d: bytes, j: _Jpeg) -> Optional[int]:
    """Posicion del primer tramo de relleno (ceros o 0xFF) metido en los datos
    comprimidos, o None. libjpeg y ffmpeg lo decodifican sin protestar."""
    if j.sos < 0:
        return None
    fin = _fin_jpeg(d, 0) or len(d)
    hallados = []
    p = d.find(_EFES_SEGUIDOS, j.ini_datos, fin)
    if p >= 0:
        hallados.append(p)
    if not _ceros_plausibles(d, j):
        p = d.find(_CEROS_SEGUIDOS, j.ini_datos, fin)
        if p >= 0:
            hallados.append(p)
    return min(hallados) if hallados else None


def _dano_oculto(d: bytes, j: _Jpeg) -> tuple[bool, Optional[float]]:
    """Dano que Pillow no detecta. Devuelve (hay_dano, fraccion_intacta_estimada)."""
    malo, frac = False, None
    hueco = _relleno_en_escaneo(d, j)
    if hueco is not None:
        malo = True
        if j.un_escaneo:
            frac = (hueco - j.ini_datos) / max(1, (_fin_jpeg(d, 0) or len(d)) - j.ini_datos)
    if j.un_escaneo:
        esc = _intervalos(d, j)
        orden_mal = any(r is not None and r != i % 8 for i, (_, _, r, _) in enumerate(esc.trozos))
        faltan = bool(j.dri) and len(esc.trozos) != esc.esperados
        if esc.primera_mala is not None or orden_mal or faltan:
            malo = True
            pos = esc.primera_mala
            if pos is None:
                pos = next((a for i, (a, _, r, _) in enumerate(esc.trozos)
                            if r is not None and r != i % 8), esc.fin)
            f1 = (pos - j.ini_datos) / max(1, esc.fin - j.ini_datos)
            frac = f1 if frac is None else min(frac, f1)
    ff = _ffmpeg_revisar(d)
    if ff and ff[0]:
        malo = True
        f2 = None
        if j.progresivo or ff[1] is None:
            f2 = None
        elif j.dri:
            f2 = 1 - 1 / max(2, -(-j.total_mcus // j.dri))
        else:
            f2 = min(1.0, ff[1] * j.mcu[1] / j.sof[1])
        if f2 is not None:
            frac = f2 if frac is None else min(frac, f2)
    return malo, frac


def _evaluar_jpeg(d: bytes) -> Optional[_Cand]:
    """Decodifica el JPEG y lo clasifica: OK, PARCIAL (con porcentaje) o None."""
    j = _parsear_jpeg(d)
    if j.sos < 0 or j.sof is None:
        return None
    im = _abrir(d, True)
    if im is not None:
        malo, frac = _dano_oculto(d, j)
        if not malo:
            return _Cand(OK, "", "JPG", im.size, datos=d)
        medido = frac is not None
        if frac is None:
            det = "La foto abre completa, pero tiene zonas dañadas que no se pueden rehacer."
            frac = 0.5
        else:
            det = (f"La foto tenía datos dañados a la mitad: se recuperó el {_pct(frac)}% "
                   "de la foto; el resto puede verse con manchas o colores raros.")
        return _Cand(PARCIAL, det, "JPG", im.size, imagen=im, fraccion=frac,
                     exif=_exif_de(im), icc=im.info.get("icc_profile"),
                     medido=medido, forma="danada")
    im = _abrir(d, False)
    if im is None:
        return None
    frac = _filas_reales(im) / im.size[1]
    if frac < 0.01:
        return None
    medido = True
    if j.progresivo and frac > 0.99:
        frac, medido = 0.5, False
        det = ("La foto estaba cortada: se ve entera, pero con menos detalle o color "
               "en algunas zonas.")
    else:
        det = (f"La foto estaba cortada o dañada: se recuperó el {_pct(frac)}% de la foto; "
               "la parte de abajo quedó en gris.")
    return _Cand(PARCIAL, det, "JPG", im.size, imagen=im, fraccion=min(frac, 0.99),
                 exif=_exif_de(im), icc=im.info.get("icc_profile"),
                 medido=medido, forma="cortada")


def _probar_jpeg(d: bytes) -> list[_Cand]:
    """Evalua el JPEG tal cual y, si hace falta, resincronizado en los RST."""
    res: list[_Cand] = []
    c = _evaluar_jpeg(d)
    if c is not None:
        res.append(c)
        if c.estado == OK:
            return res
    j = _parsear_jpeg(d)
    if j.sos >= 0 and j.un_escaneo and j.dri:
        try:
            r = _resincronizar(d, j, _intervalos(d, j))
        except Exception:
            r = None
        if r:
            nuevo, malos, total = r
            im = _abrir(nuevo, False)
            if im is not None:
                frac = min(1 - malos / total, _filas_reales(im) / im.size[1])
                if frac >= 0.01:
                    res.append(_Cand(
                        PARCIAL,
                        f"La foto tenía tramos dañados a la mitad: se saltaron y se recuperó "
                        f"el {_pct(frac)}% de la foto; las franjas perdidas quedan en gris.",
                        "JPG", im.size, imagen=im, fraccion=min(frac, 0.99) + 1e-6,
                        exif=_exif_de(im), icc=im.info.get("icc_profile"), forma="tramos"))
    return res


# ---------------------------------------------------------------------------
# JPEG: reconstruccion de cabecera
# ---------------------------------------------------------------------------
def _buscar_sos(d: bytes) -> Optional[tuple[int, int, list[int]]]:
    """Inicio de escaneo principal (el que tiene mas datos detras): (offset, fin_cabecera, ids)."""
    mejor, largo_mejor = None, -1
    for k, m in enumerate(_RE_SOS.finditer(d)):
        if k >= 64:
            break
        p = m.start()
        ns = d[p + 4]
        largo = struct.unpack_from(">H", d, p + 2)[0]
        fin = p + 2 + largo
        if largo != 6 + 2 * ns or fin > len(d):
            continue
        ids = [d[p + 5 + 2 * i] for i in range(ns)]
        tabs = [d[p + 6 + 2 * i] for i in range(ns)]
        if any((t >> 4) > 3 or (t & 15) > 3 for t in tabs) or len(set(ids)) != ns:
            continue
        if d[fin - 3: fin] != b"\x00\x3f\x00":      # solo JPEG normal (no progresivo)
            continue
        f = _RE_FIN.search(d, fin)
        corrida = (f.start() if f else len(d)) - fin
        if corrida > largo_mejor:
            mejor, largo_mejor = (p, fin, ids), corrida
    return mejor if largo_mejor >= 16 else None


def _dqt_valido(seg: bytes) -> bool:
    p, n = 4, len(seg)
    if n <= 4:
        return False
    while p < n:
        pq, tq = seg[p] >> 4, seg[p] & 15
        tam = 64 * (pq + 1)
        if pq > 1 or tq > 3 or p + 1 + tam > n or 0 in seg[p + 1: p + 1 + tam: pq + 1] and pq == 0:
            return False
        p += 1 + tam
    return p == n


def _dht_valido(seg: bytes) -> bool:
    p, n = 4, len(seg)
    if n <= 4:
        return False
    while p < n:
        if seg[p] >> 4 > 1 or seg[p] & 15 > 3 or p + 17 > n:
            return False
        cuentas = seg[p + 1: p + 17]
        total = sum(cuentas)
        kraft = sum(c / (1 << (i + 1)) for i, c in enumerate(cuentas))
        if total == 0 or total > 256 or kraft > 1.0 or p + 17 + total > n:
            return False
        p += 17 + total
    return p == n


def _rescatar_segmentos(d: bytes, a: int, b: int) -> dict:
    """Busca en d[a:b] tablas y descripcion de imagen que sigan enteras."""
    r: dict = {"dqt": [], "dht": [], "sof": None, "dri": None}
    p = a
    while True:
        p = d.find(b"\xff", p, b)
        if p < 0 or p + 4 > b:
            break
        m = d[p + 1]
        largo = struct.unpack_from(">H", d, p + 2)[0]
        fin = p + 2 + largo
        seg = d[p:fin] if largo >= 2 and fin <= b else b""
        ok = False
        if seg:
            if m == 0xDB and _dqt_valido(seg):
                r["dqt"].append(seg)
                ok = True
            elif m == 0xC4 and _dht_valido(seg):
                r["dht"].append(seg)
                ok = True
            elif m in (0xC0, 0xC1) and _leer_sof(seg):
                r["sof"] = seg
                ok = True
            elif m == 0xDD and largo == 4:
                r["dri"] = seg
                ok = True
        p = fin if ok else p + 1
    return r


def _rescatar_apps(d: bytes, b: int) -> list[bytes]:
    """Bloques EXIF / perfil de color propios que sigan enteros antes del escaneo."""
    res = []
    for firma, cab in ((b"\xff\xe1", b"Exif\x00\x00"), (b"\xff\xe2", b"ICC_PROFILE\x00")):
        p = 0
        while True:
            p = d.find(firma, p, b)
            if p < 0 or p + 4 > b:
                break
            largo = struct.unpack_from(">H", d, p + 2)[0]
            fin = p + 2 + largo
            if largo > len(cab) + 2 and fin <= b and d[p + 4: p + 4 + len(cab)] == cab and (
                    cab[0:1] != b"E" or d[p + 10: p + 14] in (b"II*\x00", b"MM\x00*")):
                res.append(d[p:fin])
                if cab[0:1] == b"E":
                    break
                p = fin
            else:
                p += 2
    return res


_estandar: Optional[tuple[list[bytes], list[bytes]]] = None


def _tablas_estandar() -> tuple[list[bytes], list[bytes]]:
    """Tablas genericas (las del estandar JPEG, calidad alta), sacadas de un JPEG de Pillow."""
    global _estandar
    if _estandar is None:
        b = io.BytesIO()
        Image.new("RGB", (16, 16)).save(b, "JPEG", quality=90)
        d = b.getvalue()
        j = _parsear_jpeg(d)
        _estandar = ([d[a:f] for m, a, f in j.segs if m == 0xDB],
                     [d[a:f] for m, a, f in j.segs if m == 0xC4])
    return _estandar


def _crear_sof(alto: int, ancho: int, ids: list[int], h: int, v: int) -> bytes:
    cuerpo = struct.pack(">BHHB", 8, alto, ancho, len(ids))
    for i, cid in enumerate(ids):
        cuerpo += bytes((cid, (h << 4 | v) if i == 0 else 0x11, 0 if i == 0 else 1))
    return b"\xff\xc0" + struct.pack(">H", len(cuerpo) + 2) + cuerpo


def _secuencia_mcu(tablas: bytes, dri: Optional[bytes], cuerpo: bytes, ids: list[int],
                   h: int, v: int) -> Optional[bytes]:
    """Brillo medio de cada bloque en el orden del archivo (decodificando a 1/8)."""
    k = 64
    ancho = k * 8 * h
    alto = (65500 // (8 * v)) * 8 * v
    d = b"\xff\xd8" + tablas + _crear_sof(alto, ancho, ids, h, v) + (dri or b"") + cuerpo
    with _candado:
        previo = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            im = Image.open(io.BytesIO(d))
            im.draft("L", (ancho // 8, alto // 8))
            im.load()
        except Exception:
            return None
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = previo
    if im.size != (ancho // 8, alto // 8):
        return None
    if im.mode != "L":
        im = im.convert("L")
    if h > 1 or v > 1:
        im = im.reduce((h, v))
    s = im.tobytes()
    for _ in range(2):                  # quitar el relleno final (gris y/o negro)
        if s:
            s = s.rstrip(s[-1:])
    return s


def _mejor_ancho(s: bytes) -> Optional[tuple[int, float]]:
    """Cuantos bloques hay por fila: el salto con el que la foto mejor casa consigo misma."""
    s = s[:80000]
    n = len(s)
    tope = min(n // 3, 1100)
    if tope < 20:
        return None
    tira = Image.frombytes("L", (n, 1), s)
    notas = []
    for salto in range(16, tope + 1):
        dif = ImageChops.difference(tira.crop((0, 0, n - salto, 1)), tira.crop((salto, 0, n, 1)))
        notas.append((ImageStat.Stat(dif).mean[0], salto))
    mejor = min(notas)
    mediana = sorted(x for x, _ in notas)[len(notas) // 2]
    if mediana <= 0:
        return None
    return mejor[1], mejor[0] / mediana


def _deducir(tablas: bytes, dri: Optional[bytes], cuerpo: bytes, ids: list[int],
             con_rst: bool, fin_sos: int) -> Optional[tuple[bytes, Optional[bytes]]]:
    """Deduce tamano (y salto de RST) probando submuestreos. Devuelve (sof, dri)."""
    mejor = None
    for h, v in ([(1, 1)] if len(ids) == 1 else [(2, 2), (2, 1), (1, 1), (1, 2)]):
        dri_seg = dri
        if con_rst and dri_seg is None:
            # salto de RST = bloques que caben en un tramo (medido en los dos primeros)
            cab = cuerpo[:fin_sos]
            marcas = [m.start() for _, m in zip(range(3), _RE_RST.finditer(cuerpo, fin_sos))]
            if len(marcas) < 3:
                continue
            s1 = _secuencia_mcu(tablas, None, cuerpo[:marcas[0]] + b"\xff\xd9", ids, h, v)
            s2 = _secuencia_mcu(tablas, None, cab + cuerpo[marcas[0] + 2: marcas[1]] + b"\xff\xd9",
                                ids, h, v)
            if not s1 or not s2 or len(s1) != len(s2):
                continue
            dri_seg = b"\xff\xdd\x00\x04" + struct.pack(">H", len(s1))
        s = _secuencia_mcu(tablas, dri_seg, cuerpo, ids, h, v)
        if not s:
            continue
        r = _mejor_ancho(s)
        if r is None:
            continue
        ancho_mcu, nota = r
        if nota < 0.6 and (mejor is None or nota < mejor[0]):
            filas = -(-len(s) // ancho_mcu)
            if filas * 8 * v > 65500 or ancho_mcu * 8 * h > 65500:
                continue
            mejor = (nota, _crear_sof(filas * 8 * v, ancho_mcu * 8 * h, ids, h, v), dri_seg)
    return (mejor[1], mejor[2]) if mejor else None


def _candidatos_cabecera(datos: bytes, ref: Optional[bytes],
                         generica: bool = True) -> tuple[list[tuple[bytes, str]], str]:
    """Arma JPEG completos poniendo cabecera nueva delante de los datos de la foto.

    Devuelve ([(bytes, origen)], motivo). origen: "propia", "referencia" o "generica".
    """
    jr = None
    if ref:
        dr = _detectar(ref[:_CABEZA], "")
        if dr.tipo == "JPG" and dr.inicio is not None:
            ref = ref[dr.inicio:]
            jr = _parsear_jpeg(ref)
            if jr.sos < 0 or jr.sof is None or jr.progresivo:
                jr = None
    sos = _buscar_sos(datos)
    if sos is None:
        # sin inicio de escaneo: solo se puede entrar por un marcador RST, con referencia
        rst = _RE_RST.search(datos)
        if not rst:
            return [], ("Falta el comienzo de los datos de la foto y no hay puntos de "
                        "reenganche: no se puede reconstruir.")
        if jr is None or not jr.dri:
            return [], ("Falta el comienzo de la foto. Aporta otra foto sana de la misma "
                        "cámara (mismo tamaño y calidad) como referencia para intentarlo.")
        cab = b"".join(ref[a:f] for m, a, f in jr.segs if m in (0xDB, 0xC4, 0xC0, 0xC1, 0xDD))
        return [(b"\xff\xd8" + cab + ref[jr.sos:jr.ini_datos] + datos[rst.start():],
                 "referencia")], ""
    p_sos, fin_sos, ids = sos
    cuerpo = datos[p_sos:]
    fin_sos -= p_sos
    con_rst = bool(_RE_RST.search(cuerpo, fin_sos))
    a = datos.rfind(b"\xff\xd9", 0, p_sos)
    propio = _rescatar_segmentos(datos, a + 2 if a >= 0 else 0, p_sos)
    apps = b"".join(_rescatar_apps(datos, p_sos))
    if not con_rst:
        propio["dri"] = None

    def armar(dqt, sof, dht, dri):
        return b"\xff\xd8" + apps + b"".join(dqt) + sof + b"".join(dht) + (dri or b"") + cuerpo

    cands: list[tuple[bytes, str]] = []
    completo = propio["dqt"] and propio["dht"] and propio["sof"] and (propio["dri"] or not con_rst)
    if completo:
        cands.append((armar(propio["dqt"], propio["sof"], propio["dht"], propio["dri"]), "propia"))
    if jr is not None and len(jr.sof[3]) == len(ids):
        seg = lambda *ms: [ref[x:f] for m, x, f in jr.segs if m in ms]
        dri = propio["dri"] or ((seg(0xDD) or [None])[0] if con_rst else None)
        if dri or not con_rst:
            cands.append((armar(propio["dqt"] or seg(0xDB), propio["sof"] or seg(0xC0, 0xC1)[0],
                                propio["dht"] or seg(0xC4), dri), "referencia"))
    if not completo and generica:
        e_dqt, e_dht = _tablas_estandar()
        dqt, dht = propio["dqt"] or e_dqt, propio["dht"] or e_dht
        sof, dri = propio["sof"], propio["dri"]
        if sof is None or (con_rst and dri is None):
            try:
                r = _deducir(b"".join(dqt) + b"".join(dht), dri, cuerpo, ids, con_rst, fin_sos)
            except Exception:
                r = None
            if r:
                sof = sof or r[0]
                dri = dri or r[1]
        if sof is not None and (dri or not con_rst):
            cands.append((armar(dqt, sof, dht, dri), "generica"))
    motivo = ""
    if not cands:
        motivo = ("La cabecera de la foto está destruida. Aporta otra foto sana de la misma "
                  "cámara (mismo tamaño y calidad) como referencia para reconstruirla.")
    return cands, motivo


# ---------------------------------------------------------------------------
# Vista previa embebida
# ---------------------------------------------------------------------------
def _orientacion(datos: bytes) -> int:
    try:
        if datos[:4] in (b"II*\x00", b"MM\x00*"):
            bloque = b"Exif\x00\x00" + datos[:262144]
        else:
            p = datos.find(b"Exif\x00\x00", 0, 1 << 20)
            if p < 0:
                return 1
            bloque = datos[p: p + 65536]
        ex = Image.Exif()
        ex.load(bloque)
        o = int(ex.get(0x0112, 1))
        return o if 1 <= o <= 8 else 1
    except Exception:
        return 1


def _vista_sana(trozo: bytes) -> bool:
    """La vista previa ya decodifico entera; ¿tiene ademas daño que Pillow no ve
    (un sector a ceros en medio, marcadores de reinicio desordenados)?"""
    try:
        j = _parsear_jpeg(trozo)
        if j.sos < 0 or j.sof is None:
            return True
        return not _dano_oculto(trozo, j)[0]
    except Exception:
        return True


def _mejor_vista(datos, excluir: Optional[int]) -> Optional[tuple[bytes, tuple[int, int]]]:
    """El JPEG embebido mas grande que decodifique completo y sin daño oculto.

    `datos` puede ser `bytes` o un `mmap` de solo lectura (archivos grandes)."""
    vistas: list[tuple[bytes, tuple[int, int]]] = []
    p = 0
    for _ in range(200):
        p = datos.find(b"\xff\xd8\xff", p)
        if p < 0:
            break
        ini = p
        p += 3
        if ini == excluir or not _jpeg_plausible(datos, ini):
            continue
        fin = _fin_jpeg(datos, ini)
        if fin is None:
            continue
        trozo = bytes(datos[ini:fin])
        im = _abrir(trozo, True)
        if im is None or im.size[0] < 32 or im.size[1] < 32:
            continue
        vistas.append((trozo, im.size))
        p = fin
    vistas.sort(key=lambda v: -(v[1][0] * v[1][1]))
    for v in vistas[:6]:
        if _vista_sana(v[0]):
            return v
    return None


def _cand_vista(datos: bytes, excluir: Optional[int], texto: str) -> Optional[_Cand]:
    v = _mejor_vista(datos, excluir)
    if v is None:
        return None
    trozo, tam = v
    o = _orientacion(datos)
    if o != 1 and b"Exif\x00\x00" not in trozo[:64]:
        try:                    # pasar la orientacion de la foto a la vista previa
            ex = Image.Exif()
            ex[0x0112] = o
            cuerpo = ex.tobytes()
            if not cuerpo.startswith(b"Exif\x00\x00"):
                cuerpo = b"Exif\x00\x00" + cuerpo
            nuevo = trozo[:2] + b"\xff\xe1" + struct.pack(">H", len(cuerpo) + 2) + cuerpo + trozo[2:]
            if _abrir(nuevo, True) is not None:
                trozo = nuevo
        except Exception:
            pass
    return _Cand(PARCIAL, texto.format(w=tam[0], h=tam[1]), "JPG", tam, datos=trozo,
                 fraccion=0.0, vista_previa=True)


# ---------------------------------------------------------------------------
# Analisis por formato
# ---------------------------------------------------------------------------
def _analizar_jpeg(datos: bytes, det: _Det, ref: Optional[bytes], a: _Analisis) -> None:
    cands: list[_Cand] = []
    inicio = det.inicio
    if inicio is not None and inicio > 0:
        # una foto pequena metida dentro de otra mayor es una vista previa, no la foto
        fin = _fin_jpeg(datos, inicio)
        if fin is not None and len(datos) - fin > max(fin - inicio, 4096):
            inicio = None
    cabecera_mala = inicio is None
    if inicio is not None:
        d = datos if inicio == 0 else datos[inicio:]
        j = _parsear_jpeg(d)
        if j.sos < 0 or j.sof is None:
            cabecera_mala = True
        else:
            cands = _probar_jpeg(d)
            if cands and cands[0].estado == OK:
                c = cands[0]
                if inicio > 0:
                    a.problemas.append("Hay datos extraños antes del inicio real de la foto.")
                    c.detalle = "Se quitaron los datos sobrantes del inicio; la foto está completa."
                else:
                    c.intacto = True
                a.cand = c
                return
            if not cands:
                cabecera_mala = True
    if cabecera_mala:
        a.problemas.append("El inicio del archivo (la cabecera) está dañado o falta.")
        try:
            armados, a.motivo = _candidatos_cabecera(datos, ref)
        except Exception:
            armados, a.motivo = [], "No se pudo reconstruir la cabecera de la foto."
        for d, origen in armados:
            for c in _probar_jpeg(d):
                if origen == "generica" and c.estado != OK and c.fraccion < 0.3:
                    continue           # con tablas genericas eso es ruido, no una foto
                if origen == "propia":
                    nota = "Se reparó el inicio del archivo. "
                elif origen == "referencia":
                    nota = "Se reconstruyó la cabecera con la foto de referencia. "
                else:
                    nota = ("Se reconstruyó la cabecera con valores genéricos: el tamaño y los "
                            "colores pueden no ser exactos. ")
                if b"Exif\x00\x00" not in d[:65536]:
                    nota += "No se pudo conservar la información de la cámara (fecha, giro). "
                if c.estado == OK:
                    c.detalle = nota + "La foto está completa."
                    if origen == "generica":
                        c.estado, c.fraccion = PARCIAL, 0.9
                        c.detalle = nota + "Aporta una foto de referencia para un mejor resultado."
                else:
                    c.detalle = nota + c.detalle
                    if origen == "generica":
                        c.fraccion *= 0.9
                cands.append(c)
            if any(c.estado == OK for c in cands):
                break
        if not cands and not a.motivo:
            a.motivo = ("La cabecera de la foto está destruida. Aporta otra foto sana de la misma "
                        "cámara (mismo tamaño y calidad) como referencia para reconstruirla.")
    elif cands:
        a.problemas.append("El archivo está cortado o tiene datos dañados a la mitad.")
    mejor = max(cands, key=_Cand.clave) if cands else None
    if mejor is None or mejor.estado != OK:
        v = _cand_vista(datos, None if cabecera_mala else inicio,
                        "Solo se pudo rescatar la vista previa de {w}x{h}.")
        if v is not None and (mejor is None or v.clave() > mejor.clave()):
            mejor = v
    if mejor is None and not a.motivo:
        a.motivo = "Los datos de la foto están demasiado dañados para rescatar algo."
    a.cand = mejor


def _trozo_png(tipo: bytes, cuerpo: bytes) -> bytes:
    return (struct.pack(">I", len(cuerpo)) + tipo + cuerpo
            + struct.pack(">I", zlib.crc32(tipo + cuerpo) & 0xFFFFFFFF))


def _analizar_png(datos: bytes, det: _Det, a: _Analisis) -> None:
    n = len(datos)
    p = det.inicio if det.firma_rota else det.inicio + 8
    ihdr = None
    antes: list[tuple[bytes, bytes]] = []
    despues: list[tuple[bytes, bytes]] = []
    idat = bytearray()
    hay_idat = iend = cortado = roto = False
    crc_malos = 0
    ihdr_dudoso = False
    fin_iend = n
    while p + 8 <= n:
        largo = struct.unpack_from(">I", datos, p)[0]
        t = datos[p + 4: p + 8]
        if not (t.isalpha() and t.isascii()) or largo > 0x7FFFFFFF:
            roto = True
            q = _RE_CHUNK.search(datos, p + 1)
            if not q or q.start() < 4:
                break
            p = q.start() - 4
            continue
        fin = p + 8 + largo
        if fin > n:
            cortado = True
            if t == b"IDAT":
                idat += datos[p + 8: n]
                hay_idat = True
            break
        cuerpo = datos[p + 8: fin]
        crc_ok = True
        if fin + 4 > n:
            cortado = True
        elif zlib.crc32(t + cuerpo) & 0xFFFFFFFF != struct.unpack_from(">I", datos, fin)[0]:
            crc_ok = False
            crc_malos += 1
        if t == b"IHDR":
            ihdr = cuerpo
            ihdr_dudoso = not crc_ok
        elif t == b"IDAT":
            idat += cuerpo
            hay_idat = True
        elif t == b"IEND":
            iend, fin_iend = True, fin + 4
            break
        elif crc_ok or t in (b"PLTE", b"tRNS"):
            (despues if hay_idat else antes).append((t, cuerpo))
        p = fin + 4
    if det.firma_rota:
        a.problemas.append("La firma del inicio del archivo está dañada.")
    if det.inicio and not det.firma_rota:
        a.problemas.append("Hay datos extraños antes del inicio real de la foto.")
    if crc_malos:
        a.problemas.append("Las sumas de control internas no coinciden (datos alterados).")
    if cortado or (not iend and not roto):
        a.problemas.append("El archivo está cortado: falta el final.")
    if roto:
        a.problemas.append("La estructura interna del archivo está dañada.")
    if ihdr is None or len(ihdr) != 13 or not idat:
        a.motivo = "Falta la parte del archivo que dice el tamaño de la foto o sus datos."
        return
    w, h, bd, ct, _, _, entrelazado = struct.unpack(">IIBBBBB", ihdr)
    canales = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ct)
    if not canales or bd not in (1, 2, 4, 8, 16) or not (0 < w < 1 << 24 and 0 < h < 1 << 24):
        a.motivo = "La descripción del tamaño de la foto está dañada."
        return
    bpp = canales * bd
    fila = (w * bpp + 7) // 8 + 1

    def calcular_esperado(alto: int) -> int:
        if not entrelazado:
            return alto * fila
        total = 0
        for x0, y0, dx, dy in ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
                               (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)):
            pw, ph = (w - x0 + dx - 1) // dx, (alto - y0 + dy - 1) // dy
            if pw > 0 and ph > 0:
                total += ph * ((pw * bpp + 7) // 8 + 1)
        return total

    esperado = calcular_esperado(h)
    # Descomprimir a trozos para conservar todo lo anterior a un error, y con tope:
    # el tamano que dice la foto puede estar dañado (un bit volteado en el alto son
    # gigas), asi que nunca se reserva memoria fiandose de el.
    tope = min(esperado, _CRUDO_MAX) + fila
    desc = zlib.decompressobj()
    crudo = bytearray()
    idat_b = bytes(idat)
    try:
        for i in range(0, len(idat_b), 4096):
            trozo = idat_b[i: i + 4096]
            while trozo and len(crudo) < tope and not desc.eof:
                crudo += desc.decompress(trozo, min(1 << 20, tope - len(crudo)))
                trozo = desc.unconsumed_tail
            if desc.eof or len(crudo) >= tope:
                break
    except zlib.error:
        pass
    alto_corregido = False
    if not entrelazado and desc.eof and len(crudo) != esperado and len(crudo) % fila == 0 \
            and 0 < len(crudo) // fila < 1 << 24 \
            and all(crudo[y * fila] <= 4 for y in range(len(crudo) // fila)) \
            and (ihdr_dudoso or len(crudo) < esperado):
        # Los datos estan enteros y bien formados, pero no dan para el alto declarado:
        # lo dañado es el alto. Manda lo que de verdad hay (filas completas).
        h = len(crudo) // fila
        ihdr = ihdr[:4] + struct.pack(">I", h) + ihdr[8:]
        esperado = calcular_esperado(h)
        alto_corregido = True
        a.problemas.append("El alto que el archivo dice tener estaba dañado; se corrigió "
                           "contando las filas que hay de verdad.")
    if w * h > 2 * _PIXELES_MAX or esperado > _CRUDO_MAX:
        a.motivo = ("La descripción del tamaño de la foto está dañada (dice ser gigantesca) "
                    "y no se pudo deducir el tamaño real.")
        return
    completa = desc.eof and len(crudo) >= esperado
    if not det.firma_rota and not crc_malos and iend and not roto and not cortado and completa \
            and not alto_corregido:
        # estructura perfecta: copiar tal cual (quitando, si acaso, la basura de delante)
        d = datos if det.inicio == 0 else datos[det.inicio:fin_iend]
        im = _abrir(d, True)
        if im is not None:
            a.cand = _Cand(OK, "", "PNG", im.size, datos=d, intacto=det.inicio == 0)
            if det.inicio:
                a.cand.detalle = "Se quitaron los datos sobrantes del inicio; la foto está completa."
            return
    if not completa and not a.problemas:
        a.problemas.append("Los datos de la imagen están incompletos o dañados.")
    frac = 1.0
    if entrelazado:
        frac = min(1.0, len(crudo) / esperado)
        validas = len(crudo)
    else:
        filas = min(h, len(crudo) // fila)
        for y in range(filas):
            if crudo[y * fila] > 4:          # tipo de filtro imposible: desde aqui es basura
                filas = y
                break
        if not completa and filas < h:
            frac = filas / h
        validas = filas * fila if filas < h else esperado
    if frac <= 0 or validas <= 0:
        a.motivo = "No se pudo rescatar ninguna fila de la imagen."
        return
    if completa:
        cuerpo_idat = idat_b
    else:
        cuerpo_idat = zlib.compress(bytes(crudo[:validas]) + bytes(max(0, esperado - validas)), 6)
    png = (_FIRMA_PNG + _trozo_png(b"IHDR", ihdr) + b"".join(_trozo_png(t, c) for t, c in antes)
           + _trozo_png(b"IDAT", cuerpo_idat) + b"".join(_trozo_png(t, c) for t, c in despues)
           + _trozo_png(b"IEND", b""))
    im = _abrir(png, True)
    if im is None:
        a.motivo = "Los datos de la imagen están demasiado dañados."
        return
    if completa:
        a.cand = _Cand(OK, "Se arregló la estructura del archivo (firma, sumas de control o "
                       "cierre); la imagen está completa.", "PNG", im.size, datos=png)
    elif frac >= 1.0:
        a.cand = _Cand(PARCIAL, "La foto abre completa, pero puede tener zonas dañadas.",
                       "PNG", im.size, datos=png, fraccion=0.9, medido=False, forma="danada")
    else:
        a.cand = _Cand(PARCIAL, f"La foto estaba cortada o dañada: se recuperó el {_pct(frac)}% "
                       "de la foto; el resto quedó vacío.", "PNG", im.size, datos=png,
                       fraccion=min(frac, 0.99), forma="cortada")


def _analizar_generico(datos: bytes, det: _Det, a: _Analisis) -> None:
    d = datos if det.inicio == 0 else datos[det.inicio:]
    im = _abrir(d, True, todos=True)
    if im is not None:
        a.cand = _Cand(OK, "", det.tipo, im.size, datos=d, intacto=det.inicio == 0)
        if det.inicio:
            a.problemas.append("Hay datos extraños antes del inicio real de la foto.")
            a.cand.detalle = "Se quitaron los datos sobrantes del inicio; la foto está completa."
        return
    a.problemas.append("El archivo está cortado o dañado.")
    im = _abrir(d, False)
    if im is not None:
        frac = _filas_reales(im, desde_arriba=det.tipo == "BMP") / im.size[1]
        if frac >= 0.01:
            medido = frac < 1.0
            if not medido:
                det_txt, frac = "La foto abre, pero puede tener zonas dañadas.", 0.9
            else:
                det_txt = (f"La foto estaba cortada: se recuperó el {_pct(frac)}% de la foto; "
                           "el resto quedó vacío.")
            if getattr(im, "n_frames", 1) > 1:
                det_txt += " Solo se guardó la primera imagen de la animación."
            a.cand = _Cand(PARCIAL, det_txt, det.tipo, im.size, imagen=im,
                           fraccion=min(frac, 0.99), exif=_exif_de(im),
                           icc=im.info.get("icc_profile"), medido=medido,
                           forma="cortada" if medido else "danada")
            return
    a.cand = _cand_vista(d, None, "Solo se pudo rescatar la vista previa de {w}x{h}.")
    if a.cand is None:
        a.motivo = "Los datos de la foto están demasiado dañados para rescatar algo."


def _analizar_raw(datos: bytes, det: _Det, convertir: bool, a: _Analisis) -> None:
    d = datos if det.inicio == 0 else datos[det.inicio:]
    try:
        ifds, roto = _leer_ifds(d)
    except Exception:
        ifds, roto = [], True
    v = _mejor_vista(d, None)
    if roto:
        a.problemas.append("La estructura del archivo RAW está dañada o el archivo está cortado.")
    if not convertir and not roto and v is not None and det.inicio == 0:
        a.cand = _Cand(OK, "Copia sin cambios. Se comprobó la estructura y la vista previa "
                       "incluida; los datos RAW en sí no se pueden revisar aquí.",
                       det.tipo, v[1], datos=d, intacto=True)
        return
    texto = ("Se usó la vista previa incluida en el RAW ({w}x{h}); el RAW completo no se "
             "puede revelar aquí." if convertir and not roto else
             "Solo se pudo rescatar la vista previa de {w}x{h}.")
    a.cand = _cand_vista(d, None, texto)
    if a.cand is None:
        a.motivo = "El archivo RAW está dañado y no contiene una vista previa aprovechable."


def _analizar(datos: bytes, ext: str, ref: Optional[bytes], convertir: bool) -> _Analisis:
    det = _detectar(datos, ext)
    a = _Analisis(det.tipo, None)
    if det.tipo is None:
        a.motivo = ("El archivo está vacío (solo contiene ceros)." if not datos.strip(b"\x00")
                    else "No se reconoce como una foto.")
        return a
    if ext.lower().lstrip(".") not in _EXT_DE_TIPO.get(det.tipo, set()):
        a.problemas.append(f"La extensión no corresponde: en realidad es un archivo {det.tipo}.")
    try:
        if det.tipo == "JPG":
            _analizar_jpeg(datos, det, ref, a)
        elif det.tipo == "PNG":
            _analizar_png(datos, det, a)
        elif det.tipo in _RAW:
            _analizar_raw(datos, det, convertir, a)
        else:
            _analizar_generico(datos, det, a)
    except MemoryError:
        a.cand, a.motivo = None, "La foto es demasiado grande para la memoria disponible."
    return a


# ---------------------------------------------------------------------------
# Escritura
# ---------------------------------------------------------------------------
def _a_modo(im: Image.Image, fmt: str) -> Image.Image:
    m = im.mode
    if m == "F":
        im, m = im.convert("L"), "L"
    elif m == "I" or m.startswith("I;16"):
        im, m = im.convert("I").point(lambda x: x * (1 / 256)).convert("L"), "L"
    alfa = m in ("RGBA", "LA", "PA") or (m == "P" and "transparency" in im.info)
    if fmt in ("JPG", "BMP"):
        if alfa:
            rgba = im.convert("RGBA")
            fondo = Image.new("RGB", rgba.size, (255, 255, 255))
            fondo.paste(rgba, mask=rgba.split()[3])
            return fondo
        ok = ("RGB", "L", "CMYK") if fmt == "JPG" else ("RGB", "L", "P", "1")
        return im if m in ok else im.convert("RGB")
    if fmt == "WEBP":
        return im if m in ("RGB", "RGBA") else im.convert("RGBA" if alfa else "RGB")
    if fmt == "PNG":
        return im if m in ("RGB", "RGBA", "L", "LA", "P", "1") else im.convert("RGB")
    return im if m in ("RGB", "RGBA", "L", "LA", "P", "1", "CMYK") else im.convert("RGB")


def _guardar(im: Image.Image, destino: Path, fmt: str, exif: Optional[bytes],
             icc: Optional[bytes]) -> None:
    extra: dict = {}
    if icc:
        extra["icc_profile"] = icc
    if fmt in ("BMP", "GIF"):
        # estos formatos no guardan la orientacion: se gira la imagen de verdad
        if exif:
            try:
                ex = Image.Exif()
                ex.load(exif)
                o = ex.get(0x0112, 1)
                giro = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
                        4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
                        6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
                        8: Image.Transpose.ROTATE_90}.get(o)
                if giro is not None:
                    im = im.transpose(giro)
            except Exception:
                pass
        _a_modo(im, fmt).save(destino, _PIL[fmt])
        return
    if exif:
        extra["exif"] = exif
    listo = _a_modo(im, fmt)
    if fmt == "JPG":
        if listo is im and im.format == "JPEG":
            try:                       # mismas tablas que el original: casi sin perdida
                im.save(destino, "JPEG", quality="keep", **extra)
                return
            except Exception:
                pass
        extra.update(quality=95, subsampling=0)
    elif fmt == "WEBP":
        extra.update(quality=95, method=4)
    elif fmt == "TIFF":
        extra.update(compression="tiff_lzw")
    try:
        listo.save(destino, _PIL[fmt], **extra)
    except Exception:
        if not exif:
            raise
        extra.pop("exif", None)        # este formato no acepto el EXIF: girar y guardar sin el
        _a_modo(ImageOps.exif_transpose(im) if im.info.get("exif") else im, fmt).save(
            destino, _PIL[fmt], **extra)


def _fallo(ruta: Path, tipo: str, detalle: str) -> ResultadoArchivo:
    return ResultadoArchivo(str(ruta), None, tipo, FALLO, detalle, 0)


def _escribir(ruta: Path, carpeta: Path, cand: _Cand, formato: Optional[str]) -> ResultadoArchivo:
    fmt = formato or cand.tipo
    if fmt not in _EXT or (fmt != cand.tipo and fmt not in _PIL):
        return _fallo(ruta, cand.tipo, f"No se puede guardar en formato {fmt}.")
    destino = ruta_unica(carpeta, ruta.stem + _EXT[fmt])
    detalle = cand.detalle
    girada = False
    try:
        if cand.datos is not None and fmt == cand.tipo:
            destino.write_bytes(cand.datos)
            if cand.intacto and not detalle:
                detalle = "La foto está sana: se copió tal cual, sin recomprimir."
        else:
            im = cand.imagen
            exif, icc = cand.exif, cand.icc
            if im is None:
                im = _abrir(cand.datos, False)
                if im is None:
                    return _fallo(ruta, cand.tipo, "No se pudo decodificar la foto para guardarla.")
                exif, icc = _exif_de(im), im.info.get("icc_profile")
            girada = True              # al recodificar puede aplicarse la orientacion
            _guardar(im, destino, fmt, exif, icc)
            if fmt != cand.tipo and cand.estado == OK and not detalle:
                detalle = f"Foto completa, convertida a {fmt}."
            elif fmt != cand.tipo:
                detalle = (detalle + f" Guardada en formato {fmt}.").strip()
    except Exception as e:
        _borrar_propio(destino)
        return _fallo(ruta, cand.tipo, f"No se pudo escribir el resultado: {e}")
    # validar lo escrito: tiene que abrir y decodificar completo
    tam_ok = None
    try:
        with Image.open(destino) as chk:
            chk.load()
            tam_ok = chk.size
    except Exception:
        if cand.tipo in _RAW and fmt == cand.tipo:
            tam_ok = cand.tam          # Pillow no siempre abre un RAW; ya se valido su vista previa
    raw_tal_cual = cand.tipo in _RAW and fmt == cand.tipo
    bien = tam_ok is not None and (raw_tal_cual or tam_ok == cand.tam
                                   or (girada and tam_ok == cand.tam[::-1]))
    if not bien:
        _borrar_propio(destino)
        return _fallo(ruta, cand.tipo, "El resultado no pasó la comprobación final y se descartó.")
    return ResultadoArchivo(str(ruta), destino, fmt, cand.estado, detalle, destino.stat().st_size)


def _borrar_propio(destino: Path) -> None:
    """Borra solo el archivo que esta misma funcion acaba de crear y resulto invalido."""
    try:
        destino.unlink(missing_ok=True)
    except OSError:
        pass


def _leer(ruta: Path) -> tuple[Optional[bytes], str]:
    try:
        if not ruta.is_file():
            return None, "El archivo no existe."
        tam = ruta.stat().st_size
        if tam == 0:
            return None, "El archivo está vacío."
        if tam > _TAM_MAX:
            return None, "El archivo es demasiado grande para ser una foto."
        with open(ruta, "rb") as f:        # solo lectura, siempre
            return f.read(), ""
    except OSError as e:
        return None, f"No se pudo leer el archivo: {e}"


def _formato(formato: Optional[str]) -> Optional[str]:
    if formato is None:
        return None
    f = str(formato).upper().lstrip(".")
    return _ALIAS.get(f, f)


# ---------------------------------------------------------------------------
# Piezas que comparte la recuperacion de tarjeta (misma medida, mismas palabras)
# ---------------------------------------------------------------------------
@dataclass
class CalidadFoto:
    """Cuanto de una foto se ve bien, medido igual que en la reparacion."""
    estado: str                        # OK | PARCIAL
    porcentaje: Optional[int]          # 1..99 si se pudo medir; None si no (o si esta completa)
    tam: tuple[int, int]
    forma: str                         # "cortada" | "danada" | ""


def medir_foto(datos: bytes, tipo: str = "JPG") -> Optional[CalidadFoto]:
    """Porcentaje de la imagen que se ve bien en el archivo TAL CUAL (filas reales).

    Es la misma cuenta que usa `reparar_imagen` para su mensaje, para que la
    recuperacion de tarjeta y la reparacion digan el mismo numero de la misma foto.
    None si la foto no se puede abrir ni siquiera a medias.
    """
    try:
        if tipo == "JPG":
            c = _evaluar_jpeg(datos)
        else:
            c = _analizar(datos, "." + tipo.lower(), None, False).cand
            if c is not None and c.vista_previa:
                c = None
    except Exception:
        return None
    if c is None:
        return None
    pct = _pct(c.fraccion) if c.estado != OK and c.medido else None
    return CalidadFoto(c.estado, pct, c.tam, c.forma if c.estado != OK else "")


def vista_previa_incrustada(datos, excluir: Optional[int] = None
                            ) -> Optional[tuple[bytes, tuple[int, int]]]:
    """(bytes de un JPEG listo para guardar, (ancho, alto)) de la vista previa mas
    grande que lleva dentro una foto o un RAW y que SI decodifica entera, o None.

    `datos` puede ser `bytes` o un `mmap` de solo lectura. `excluir` es la posicion
    del JPEG principal (0 en una foto JPEG) para no devolver la propia foto.
    """
    try:
        c = _cand_vista(datos, excluir, "")
    except Exception:
        return None
    if c is None or c.datos is None:
        return None
    return c.datos, c.tam


def cabecera_donante(datos: bytes) -> Optional[tuple[bytes, int]]:
    """De una foto JPEG sana, lo minimo que hace falta para prestarle la cabecera a
    otra: (tablas + descripcion de la imagen + inicio de escaneo, posicion de los datos).
    None si la foto no sirve de donante (progresiva, varios escaneos, cabecera rara)."""
    try:
        if datos[:3] != b"\xff\xd8\xff":
            return None
        j = _parsear_jpeg(datos)
        if j.sos < 0 or j.sof is None or j.rota or not j.un_escaneo:
            return None
        cab = b"".join(bytes(datos[a:f]) for m, a, f in j.segs if m in (0xDB, 0xC4, 0xC0, 0xC1, 0xDD))
        return b"\xff\xd8" + cab + bytes(datos[j.sos:j.ini_datos]), j.ini_datos
    except Exception:
        return None


@dataclass
class CabeceraReparada:
    datos: bytes                       # JPEG completo, listo para guardar
    estado: str                        # OK (decodifica entera y sin daño oculto) | PARCIAL
    porcentaje: Optional[int]
    tam: tuple[int, int]
    origen: str                        # "propia" (piezas del mismo archivo) | "donante"
    con_exif: bool                     # conserva fecha y giro de la camara
    tablas_propias: bool               # tamaño y tablas de calidad son los del propio archivo


def reparar_cabecera(datos: bytes, donantes=()) -> Optional[CabeceraReparada]:
    """Reconstruye la cabecera de un JPEG con sus propias piezas o, si no bastan, con
    la de otra foto (`donantes`: lista de (cabecera de `cabecera_donante`, bytes de
    datos comprimidos de esa foto), la mas probable primero). Nunca usa tablas
    genericas: eso queda para la reparacion manual. Devuelve lo mejor que decodifique
    o None.
    """
    sos = _buscar_sos(datos)
    propio_sof = False
    largo_datos = 0
    if sos is not None:
        a = datos.rfind(b"\xff\xd9", 0, sos[0])
        piezas = _rescatar_segmentos(datos, a + 2 if a >= 0 else 0, sos[0])
        propio_sof = piezas["sof"] is not None and bool(piezas["dqt"])
        largo_datos = len(datos) - sos[1]
    mejor: Optional[tuple[tuple, bytes, _Cand, str]] = None
    for ref in (None, *donantes):
        ref_cab = None
        if ref is not None:
            ref_cab, datos_ref = ref
            if not propio_sof and largo_datos and datos_ref and not (
                    0.25 <= largo_datos / datos_ref <= 4.0):
                continue       # sin tamaño propio, un donante de otro tamaño daria una foto falsa
        try:
            armados, _ = _candidatos_cabecera(datos, ref_cab, generica=False)
        except Exception:
            continue
        for d, origen in armados:
            if (ref is None) != (origen == "propia"):
                continue
            try:
                c = _evaluar_jpeg(d)
            except Exception:
                c = None
            if c is None:
                continue
            if mejor is None or c.clave() > mejor[0]:
                mejor = (c.clave(), d, c, "propia" if ref is None else "donante")
        if mejor is not None and mejor[2].estado == OK:
            break
    if mejor is None:
        return None
    _, d, c, origen = mejor
    if c.estado != OK and c.fraccion < 0.05:
        return None                    # eso no es una foto rescatada: es ruido
    return CabeceraReparada(d, c.estado, _pct(c.fraccion) if c.estado != OK and c.medido else None,
                            c.tam, origen, b"Exif\x00\x00" in d[:65536],
                            origen == "propia" or propio_sof)


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------
def es_imagen(ruta: Path) -> bool:
    """True si el contenido es una foto (aunque este danada); no mira la extension."""
    try:
        ruta = Path(ruta)
        if not ruta.is_file() or ruta.stat().st_size > _TAM_MAX:
            return False
        with open(ruta, "rb") as f:
            cabeza = f.read(_CABEZA)
        return _detectar(cabeza, ruta.suffix).tipo is not None
    except OSError:
        return False


def diagnosticar_imagen(ruta: Path) -> Diagnostico:
    """Dice que formato es de verdad, si esta sana y que haria la reparacion. No escribe nada."""
    ruta = Path(ruta)
    datos, error = _leer(ruta)
    if datos is None:
        return Diagnostico(ruta, "DESCONOCIDO", False, [error], False, "")
    a = _analizar(datos, ruta.suffix, None, False)
    if a.tipo is None:
        return Diagnostico(ruta, "DESCONOCIDO", False, [a.motivo], False, "")
    c = a.cand
    if c is None:
        sug = a.motivo
        if a.tipo == "JPG" and "referencia" not in sug:
            sug += " Si tienes otra foto sana de la misma cámara, apórtala como referencia."
        return Diagnostico(ruta, a.tipo, False, a.problemas or [a.motivo], False, sug.strip())
    if c.estado == OK and c.intacto:
        sug = ("Se copiará con la extensión correcta." if a.problemas else "")
        return Diagnostico(ruta, a.tipo, True, a.problemas, bool(a.problemas), sug)
    if c.estado == OK:
        return Diagnostico(ruta, a.tipo, False, a.problemas, True,
                           "Se puede reparar por completo.")
    sug = "Se puede rescatar una parte. " + c.detalle
    if a.tipo == "JPG" and c.vista_previa:
        sug += " Con otra foto sana de la misma cámara como referencia puede salir mejor."
    return Diagnostico(ruta, a.tipo, False, a.problemas, True, sug)


def reparar_imagen(ruta: Path, carpeta_salida: Path, formato_salida: str | None = None,
                   referencia: Path | None = None) -> ResultadoArchivo:
    """Repara una foto y la escribe en `carpeta_salida` (nunca toca el origen).

    formato_salida None = mismo formato. referencia = foto sana de la misma camara,
    para cuando la cabecera del JPEG esta rota.
    """
    ruta, carpeta_salida = Path(ruta), Path(carpeta_salida)
    fmt = _formato(formato_salida)
    if fmt is not None and fmt not in FORMATOS_SALIDA_IMAGEN:
        return _fallo(ruta, "DESCONOCIDO", f"Formato de salida no admitido: {formato_salida}. "
                      f"Usa uno de: {', '.join(FORMATOS_SALIDA_IMAGEN)}.")
    inseguro = seguridad.motivo_salida_insegura([ruta], carpeta_salida, misma_carpeta=False)
    if inseguro:
        return _fallo(ruta, "DESCONOCIDO", inseguro)      # antes de crear nada en esa carpeta
    datos, error = _leer(ruta)
    if datos is None:
        return _fallo(ruta, "DESCONOCIDO", error)
    ref = None
    if referencia is not None:
        ref, _ = _leer(Path(referencia))
    try:
        a = _analizar(datos, ruta.suffix, ref, fmt is not None)
    except Exception as e:                    # nunca dejar caer la aplicacion por una foto rara
        return _fallo(ruta, "DESCONOCIDO", f"No se pudo analizar el archivo: {e}")
    if a.tipo is None:
        return _fallo(ruta, "DESCONOCIDO", a.motivo)
    if a.cand is None:
        return _fallo(ruta, a.tipo, a.motivo or "No se pudo rescatar nada de esta foto.")
    return _escribir(ruta, carpeta_salida, a.cand, fmt)


def convertir_imagen(ruta: Path, carpeta_salida: Path, formato: str) -> ResultadoArchivo:
    """Convierte una foto a otro formato. Si esta danada, convierte lo que se pueda rescatar."""
    if _formato(formato) is None:
        return _fallo(Path(ruta), "DESCONOCIDO", "Falta indicar el formato de salida.")
    return reparar_imagen(ruta, carpeta_salida, formato_salida=formato)
