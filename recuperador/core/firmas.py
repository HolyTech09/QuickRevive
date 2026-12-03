"""Deteccion de formato por contenido y calculo del tamano real de cada archivo.

`detectar_tipo(cabecera)` dice que es un archivo mirando sus primeros bytes.
`medir(tipo, datos, inicio, limite)` recorre la estructura interna del formato y
devuelve cuantos bytes ocupa de verdad, sin fiarse del indice de la tarjeta.

`datos` puede ser bytes, un mmap de solo lectura o cualquier objeto con `len()`
y cortes `datos[a:b]` (por ejemplo sistema_archivos.VistaCadena).
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class Medida:
    tam: int            # bytes del archivo desde su inicio (0 = no se pudo saber)
    fiable: bool        # True: la estructura esta completa y el tamano es de fiar
    detalle: str = ""   # nota tecnica corta
    recorrido: int = 0  # solo si no es fiable: bytes cuya estructura se recorrio y son del
                        # archivo con seguridad (la busqueda puede saltarlos enteros)


# Extensiones de nombre aceptables para cada tipo detectado (para casar con el directorio)
EXTENSIONES: dict[str, tuple[str, ...]] = {
    "JPG": ("JPG", "JPEG", "JPE", "MPO"),
    "PNG": ("PNG",),
    "GIF": ("GIF",),
    "BMP": ("BMP", "DIB"),
    "TIFF": ("TIF", "TIFF", "PEF", "SRW", "ERF", "KDC", "DCR", "MEF", "MOS", "SR2", "SRF", "3FR", "IIQ"),
    "NEF": ("NEF", "NRW"),
    "CR2": ("CR2",),
    "ARW": ("ARW", "SR2", "SRF"),
    "DNG": ("DNG",),
    "HEIC": ("HEIC", "HEIF"),
    "AVIF": ("AVIF",),
    "WEBP": ("WEBP",),
    "CR3": ("CR3",),
    "AVI": ("AVI",),
    "MP4": ("MP4", "M4V"),
    "MOV": ("MOV", "QT"),
    "3GP": ("3GP", "3G2"),
    "MKV": ("MKV", "MKA"),
    "WEBM": ("WEBM",),
    "MTS": ("MTS", "M2TS", "M2T"),
    "TS": ("TS",),
    "WAV": ("WAV",),
    "M4A": ("M4A",),
}

_FIRMA_PNG = b"\x89PNG\r\n\x1a\n"
_FIRMA_EBML = b"\x1a\x45\xdf\xa3"
_INICIO_JPEG = frozenset(range(0xE0, 0xF0)) | {0xDB, 0xC4, 0xFE, 0xC0, 0xC1, 0xC2, 0xDD}
_MARCAS_HEIC = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1")
_ATOMOS = frozenset((
    b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta", b"moof", b"mfra",
    b"sidx", b"styp", b"pnot", b"pdin", b"udta", b"PICT", b"prfl", b"emsg", b"ssix", b"prft",
))


# --------------------------------------------------------------------------
# Deteccion
# --------------------------------------------------------------------------

def detectar_tipo(cabecera: bytes) -> str | None:
    """Tipo de archivo ("JPG", "AVI", "MP4"...) segun sus primeros bytes, o None.

    Con 16 bytes basta para casi todo; con unos KB distingue ademas los RAW
    basados en TIFF (NEF, ARW, DNG) y los flujos MPEG-TS.
    """
    h = cabecera
    n = len(h)
    if n < 4:
        return None
    b0 = h[0]
    if b0 == 0xFF:
        return "JPG" if h[1] == 0xD8 and h[2] == 0xFF and h[3] in _INICIO_JPEG else None
    if h[:8] == _FIRMA_PNG:
        return "PNG"
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if h[:4] in (b"II*\x00", b"MM\x00*"):
        return _tipo_tiff(h)
    if h[:4] == b"RIFF" and n >= 12:
        return {b"AVI ": "AVI", b"WAVE": "WAV", b"WEBP": "WEBP"}.get(bytes(h[8:12]))
    if n >= 12 and h[4:8] == b"ftyp":
        return _tipo_ftyp(h)
    if n >= 16 and h[4:8] == b"moov":
        tam = struct.unpack_from(">I", h, 0)[0]
        return "MOV" if tam >= 16 and h[12:16] in (b"mvhd", b"cmov", b"udta", b"trak") else None
    if n >= 16 and h[4:8] == b"wide":
        return "MOV" if h[:4] == b"\x00\x00\x00\x08" and h[12:16] == b"mdat" else None
    if n >= 8 and h[4:8] == b"mdat":
        tam = struct.unpack_from(">I", h, 0)[0]
        return "MOV" if tam == 1 or tam >= 16 else None
    if h[:4] == _FIRMA_EBML:
        return "WEBM" if b"webm" in h[:64] else "MKV"
    if h[:2] == b"BM" and _bmp_plausible(h):
        return "BMP"
    if n >= 192 * 3 and h[4] == 0x47 and h[196] == 0x47 and h[388] == 0x47:
        return "MTS"
    if n >= 188 * 3 and b0 == 0x47 and h[188] == 0x47 and h[376] == 0x47:
        return "TS"
    return None


def _bmp_plausible(h: bytes) -> bool:
    if len(h) < 30 or h[:2] != b"BM":
        return False
    reservado, datos = struct.unpack_from("<II", h, 6)
    dib = struct.unpack_from("<I", h, 14)[0]
    if reservado != 0 or dib not in (12, 40, 52, 56, 64, 108, 124):
        return False
    if datos < 14 + dib or datos > 14 + dib + 1024 + 4096:
        return False
    if dib == 12:
        ancho, alto, planos, bits = struct.unpack_from("<HHHH", h, 18)
    else:
        ancho, alto, planos, bits = struct.unpack_from("<iiHH", h, 18)
    return ancho > 0 and alto != 0 and abs(alto) < 100000 and ancho < 100000 \
        and planos == 1 and bits in (1, 4, 8, 16, 24, 32)


def _tipo_tiff(h: bytes) -> Optional[str]:
    e = "<" if h[:2] == b"II" else ">"
    n = len(h)
    if n < 8:
        return "TIFF"
    off = struct.unpack_from(e + "I", h, 4)[0]
    if off < 8:
        return None
    if h[8:11] == b"CR\x02":
        return "CR2"
    if off + 2 > n:
        return "TIFF"       # el indice esta mas adelante: no se puede afinar
    cuenta = struct.unpack_from(e + "H", h, off)[0]
    if cuenta == 0 or cuenta > 4096:
        return None
    marca = ""
    tiene_sub = dng = False
    for i in range(cuenta):
        p = off + 2 + i * 12
        if p + 12 > n:
            break
        tag, tipo, cnt = struct.unpack_from(e + "HHI", h, p)
        if tipo == 0 or tipo > 18:
            return None
        if tag == 0xC612:
            dng = True
        elif tag == 0x014A:
            tiene_sub = True
        elif tag == 0x010F and tipo == 2:
            if cnt <= 4:
                marca = bytes(h[p + 8: p + 8 + cnt]).decode("latin1")
            else:
                v = struct.unpack_from(e + "I", h, p + 8)[0]
                marca = bytes(h[v: v + min(cnt, 64)]).decode("latin1")
    marca = marca.upper()
    if dng:
        return "DNG"
    if marca.startswith("NIKON") and tiene_sub:
        return "NEF"
    if marca.startswith("SONY") and tiene_sub:
        return "ARW"
    return "TIFF"


def _tipo_ftyp(h: bytes) -> Optional[str]:
    tam = struct.unpack_from(">I", h, 0)[0]
    if tam < 12 or tam > 1024:
        return None
    marca = bytes(h[8:12])
    if not all(0x20 <= c < 0x7F for c in marca):
        return None
    compat = bytes(h[16: min(tam, len(h))])
    if marca in (b"avif", b"avis") or (marca in (b"mif1", b"msf1") and b"avif" in compat):
        return "AVIF"
    if marca in _MARCAS_HEIC:
        return "HEIC"
    if marca == b"qt  ":
        return "MOV"
    if marca[:3] in (b"3gp", b"3g2"):
        return "3GP"
    if marca in (b"M4A ", b"M4B "):
        return "M4A"
    if marca == b"crx ":
        return "CR3"
    return "MP4"


# --------------------------------------------------------------------------
# JPEG
# --------------------------------------------------------------------------

# dentro de los datos comprimidos: FF seguido de algo que no sea relleno (00, FF) ni RSTn
_RE_MARCA = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")
_BLOQUE = 1 << 20


def _fin_entropia(d, pos: int, lim: int) -> Optional[int]:
    """Posicion de la siguiente marca real tras los datos comprimidos, o None."""
    while pos < lim:
        blk = d[pos: min(pos + _BLOQUE, lim)]
        if len(blk) < 2:
            return None
        m = _RE_MARCA.search(blk)
        if m:
            return pos + m.start()
        pos += len(blk) - 1      # el ultimo byte puede ser un FF a medias
    return None


def _marca_valida(m: int) -> bool:
    return 0xC0 <= m <= 0xCF or 0xDA <= m <= 0xFE


CABECERA_DANADA = "cabecera dañada"       # Medida.detalle de un JPEG hallado por _jpeg_cabecera_rota
_RE_INICIO_JPEG = re.compile(rb"\xff\xd8\xff")
_RE_SOS_NORMAL = re.compile(rb"\xff\xda\x00[\x08\x0c][\x01\x03]")
_VENTANA_SOS = 1 << 18          # una cabecera (con EXIF y miniatura) no pasa de aqui
_MIN_DATOS_JPEG = 2048          # menos datos comprimidos que esto no es una foto
_TOPE_DATOS_JPEG = 64 << 20


def _segmentos_sanos(blk: bytes) -> int:
    """Hasta donde se pueden seguir los segmentos de cabecera de un JPEG (posicion en `blk`)."""
    pos = 2
    while pos + 4 <= len(blk) and blk[pos] == 0xFF:
        m = blk[pos + 1]
        if m in (0xD8, 0xD9, 0xDA) or not _marca_valida(m):
            break
        largo = (blk[pos + 2] << 8) | blk[pos + 3]
        if largo < 2:
            break
        pos += 2 + largo
    return pos


def _otra_foto_detras(blk: bytes) -> Optional[int]:
    """Posicion (multiplo de 512) donde empieza otro JPEG dentro de `blk`, o None.

    Los archivos empiezan en limite de sector. No se mira dentro de los segmentos que
    aun se pueden leer del principio (ahi va la miniatura EXIF, que tambien es un JPEG).
    """
    desde = _segmentos_sanos(blk)
    for q in range(512, len(blk) - 8, 512):
        if q < desde or blk[q: q + 3] != b"\xff\xd8\xff":
            continue
        m = blk[q + 3]
        largo = (blk[q + 4] << 8) | blk[q + 5]
        if m in (0xD8, 0xD9, 0xDA) or not _marca_valida(m) or largo < 2:
            continue
        sig = q + 4 + largo
        if sig + 1 < len(blk) and blk[sig] != 0xFF:
            continue
        return q
    return None


def _otra_foto_dentro(d, ini: int, desde: int, hasta: int) -> Optional[int]:
    """Posicion donde empieza otro JPEG (en limite de sector respecto a `ini`) entre los
    datos comprimidos `desde`..`hasta`, o None. Dentro de datos comprimidos nunca hay un
    FF D8: si aparece al principio de un sector, con un segmento valido detras, es otro
    archivo."""
    pos = desde
    while pos < hasta:
        blk = bytes(d[pos: min(pos + _BLOQUE, hasta) + 8])
        for m in _RE_INICIO_JPEG.finditer(blk):
            q = pos + m.start()
            if q >= hasta:
                break
            if (q - ini) % 512:
                continue
            c = blk[m.start() + 3]
            largo = (blk[m.start() + 4] << 8) | blk[m.start() + 5] if m.start() + 6 <= len(blk) else 0
            if c in (0xD8, 0xD9, 0xDA) or not _marca_valida(c) or largo < 2:
                continue
            return q
        pos += _BLOQUE
    return None


def _jpeg_cabecera_rota(d, ini: int, lim: int) -> Optional[Medida]:
    """JPEG que empieza bien (FF D8 FF) pero cuya cabecera se rompe antes de los datos
    de imagen: un sector ilegible o unos bits volteados en medio del bloque de la
    camara. Los datos comprimidos suelen seguir intactos, asi que se busca mas
    adelante un inicio de escaneo normal (no progresivo) con datos de verdad detras.

    Devuelve una medida NO fiable con detalle CABECERA_DANADA, o None si no hay nada
    que parezca una foto (falsa alarma). Se elige el escaneo con mas datos detras: el
    de la miniatura EXIF es corto y no gana al de la foto.
    """
    blk = bytes(d[ini: min(lim, ini + _VENTANA_SOS)])
    frontera = _otra_foto_detras(blk)
    if frontera is not None:
        # ahi empieza OTRA foto: ni sus escaneos ni sus datos son de esta
        blk = blk[:frontera]
        lim = min(lim, ini + frontera)
    mejor = None
    for k, m in enumerate(_RE_SOS_NORMAL.finditer(blk)):
        if k >= 16:
            break
        p = m.start()
        ns = blk[p + 4]
        fin_cab = p + 2 + blk[p + 3]
        if blk[p + 3] != 6 + 2 * ns or fin_cab > len(blk) or blk[fin_cab - 3: fin_cab] != b"\x00\x3f\x00":
            continue
        if any((blk[p + 6 + 2 * i] >> 4) > 3 or (blk[p + 6 + 2 * i] & 15) > 3 for i in range(ns)):
            continue
        tope = min(lim, ini + fin_cab + _TOPE_DATOS_JPEG)
        sig = _fin_entropia(d, ini + fin_cab, tope)
        fin = tope if sig is None else sig
        corrida = fin - (ini + fin_cab)
        if mejor is None or corrida > mejor[0]:
            cierra = sig is not None and d[sig + 1] == 0xD9
            mejor = (corrida, fin + 2 if cierra else fin)
    if mejor is None or mejor[0] < _MIN_DATOS_JPEG:
        return None
    tam = mejor[1] - ini
    return Medida(tam, False, CABECERA_DANADA, tam)


def tam_jpeg(d, ini: int, lim: int) -> Optional[Medida]:
    """Recorre los segmentos hasta el EOI verdadero.

    Las miniaturas EXIF van dentro de un segmento APP1 y se saltan enteras, asi
    que su EOI no confunde. Entiende JPEG progresivo (varios SOS) y MPO.
    """
    if d[ini: ini + 2] != b"\xff\xd8":
        return None
    pos = ini + 2
    visto_sos = False
    datos_desde = None              # donde empiezan los datos comprimidos del primer escaneo
    mpf = None
    while True:
        cab = d[pos: min(pos + 4, lim)]
        if len(cab) < 2:
            return Medida(lim - ini, False, "cortado")
        if cab[0] != 0xFF:
            return (Medida(pos - ini, False, "estructura rota") if visto_sos
                    else _jpeg_cabecera_rota(d, ini, lim))
        m = cab[1]
        if m == 0xFF:
            pos += 1
            continue
        if m == 0xD9:
            pos += 2
            break
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            pos += 2
            continue
        if not _marca_valida(m) or m == 0xD8:
            return (Medida(pos - ini, False, "estructura rota") if visto_sos
                    else _jpeg_cabecera_rota(d, ini, lim))
        if len(cab) < 4:
            return Medida(lim - ini, False, "cortado")
        largo = (cab[2] << 8) | cab[3]
        if largo < 2:
            return (Medida(pos - ini, False, "estructura rota") if visto_sos
                    else _jpeg_cabecera_rota(d, ini, lim))
        if m == 0xE2 and mpf is None and d[pos + 4: pos + 8] == b"MPF\x00":
            mpf = (pos + 8, largo - 6)
        pos += 2 + largo
        if pos > lim:
            return Medida(lim - ini, False, "cortado")
        if m == 0xDA:
            visto_sos = True
            if datos_desde is None:
                datos_desde = pos
            sig = _fin_entropia(d, pos, lim)
            if sig is None:
                return Medida(lim - ini, False, "cortado")
            pos = sig
    if not visto_sos:
        return None
    tam = pos - ini
    otra = _otra_foto_dentro(d, ini, datos_desde, pos)
    if otra is not None:
        # el recorrido paso por encima del inicio de OTRA foto (esta seguia en otro sitio y
        # lo de detras se leyo como si fuera suyo): no se puede fiar ni saltar ese tramo
        return Medida(otra - ini, False, "estructura rota")
    if mpf is not None:
        total = _extension_mpf(d, mpf[0], mpf[1], lim)
        if total is not None:
            fin = mpf[0] + total
            if fin - ini > tam and fin <= lim and d[fin - 2: fin] == b"\xff\xd9":
                tam = fin - ini
    return Medida(tam, True)


def _extension_mpf(d, base: int, n: int, lim: int) -> Optional[int]:
    """Fin (relativo a `base`) de la ultima imagen de un archivo multi-imagen MPO."""
    try:
        b = d[base: min(base + min(n, 8192), lim)]
        if b[:4] == b"II*\x00":
            e = "<"
        elif b[:4] == b"MM\x00*":
            e = ">"
        else:
            return None
        off = struct.unpack_from(e + "I", b, 4)[0]
        cuenta = struct.unpack_from(e + "H", b, off)[0]
        fin = 0
        for i in range(min(cuenta, 32)):
            tag, _tipo, cnt, val = struct.unpack_from(e + "HHII", b, off + 2 + i * 12)
            if tag != 0xB002:
                continue
            for j in range(min(cnt // 16, 64)):
                _attr, tam, desplaz = struct.unpack_from(e + "III", b, val + j * 16)
                if desplaz:
                    fin = max(fin, desplaz + tam)
        return fin or None
    except (struct.error, IndexError):
        return None


# --------------------------------------------------------------------------
# PNG, GIF, BMP
# --------------------------------------------------------------------------

def tam_png(d, ini: int, lim: int) -> Optional[Medida]:
    if d[ini: ini + 8] != _FIRMA_PNG:
        return None
    pos = ini + 8
    n = 0
    while True:
        cab = d[pos: min(pos + 8, lim)]
        if len(cab) < 8:
            return Medida(lim - ini, False, "cortado") if n else None
        largo = struct.unpack_from(">I", cab, 0)[0]
        tipo = bytes(cab[4:8])
        if not tipo.isalpha() or largo > 0x7FFFFFFF or (n == 0 and (tipo != b"IHDR" or largo != 13)):
            return Medida(pos - ini, False, "estructura rota") if n else None
        pos += 12 + largo
        n += 1
        if pos > lim:
            return Medida(lim - ini, False, "cortado")
        if tipo == b"IEND":
            return Medida(pos - ini, True)


def _subbloques_gif(d, pos: int, lim: int) -> Optional[int]:
    while True:
        b = d[pos: min(pos + 1, lim)]
        if not b:
            return None
        pos += 1 + b[0]
        if b[0] == 0:
            return pos


def tam_gif(d, ini: int, lim: int) -> Optional[Medida]:
    h = d[ini: min(ini + 13, lim)]
    if len(h) < 13 or bytes(h[:6]) not in (b"GIF87a", b"GIF89a"):
        return None
    pos = ini + 13
    if h[10] & 0x80:
        pos += 3 << ((h[10] & 7) + 1)
    imagenes = 0
    while True:
        b = d[pos: min(pos + 1, lim)]
        if not b:
            return Medida(lim - ini, False, "cortado") if imagenes else None
        t = b[0]
        if t == 0x3B:
            return Medida(pos + 1 - ini, True) if imagenes else None
        if t == 0x21:
            sig = _subbloques_gif(d, pos + 2, lim)
        elif t == 0x2C:
            cab = d[pos: min(pos + 10, lim)]
            if len(cab) < 10:
                return Medida(lim - ini, False, "cortado")
            p = pos + 10
            if cab[9] & 0x80:
                p += 3 << ((cab[9] & 7) + 1)
            sig = _subbloques_gif(d, p + 1, lim)
            imagenes += 1
        else:
            return Medida(pos - ini, False, "estructura rota") if imagenes else None
        if sig is None:
            return Medida(lim - ini, False, "cortado")
        pos = sig


def tam_bmp(d, ini: int, lim: int) -> Optional[Medida]:
    h = d[ini: min(ini + 54, lim)]
    if not _bmp_plausible(h):
        return None
    tam, _res, datos, dib = struct.unpack_from("<IIII", h, 2)
    calc = None
    if dib == 12:
        ancho, alto, _pl, bits = struct.unpack_from("<HHHH", h, 18)
        calc = datos + ((ancho * bits + 31) // 32 * 4) * alto
    elif len(h) >= 38:
        ancho, alto, _pl, bits, compr, tam_img = struct.unpack_from("<iiHHII", h, 18)
        if compr in (0, 3):
            calc = datos + ((ancho * bits + 31) // 32 * 4) * abs(alto)
        elif tam_img:
            calc = datos + tam_img
    if calc is not None and not (calc <= tam <= calc + 4096):
        tam = calc          # el campo de tamano no cuadra con las medidas: mandan las medidas
    if tam <= datos:
        return None
    if tam > lim - ini:
        return Medida(lim - ini, False, "cortado")
    return Medida(tam, True)


# --------------------------------------------------------------------------
# TIFF y RAW basados en TIFF (NEF, CR2, ARW, DNG)
# --------------------------------------------------------------------------

_TAM_TIPO = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_PARES_DATOS = ((0x0111, 0x0117), (0x0144, 0x0145), (0x0201, 0x0202))
_TAGS_SUBIFD = (0x014A, 0x8769, 0x8825)
_TAGS_LISTA = frozenset(t for par in _PARES_DATOS for t in par) | frozenset(_TAGS_SUBIFD) | {0x0103}


def _recorrer_tiff(d, ini: int, lim: int):
    """Sigue todos los IFD. Devuelve (extension, hay_datos, cortado, jpegs) o None."""
    h = d[ini: min(ini + 8, lim)]
    if len(h) < 8:
        return None
    if h[:4] == b"II*\x00":
        e = "<"
    elif h[:4] == b"MM\x00*":
        e = ">"
    else:
        return None
    disponible = lim - ini
    ext = 8
    pendientes = [struct.unpack_from(e + "I", h, 4)[0]]
    vistos: set[int] = set()
    n_ifd = 0
    hay_datos = cortado = False
    jpegs: list[tuple[int, int]] = []

    def valores(tipo: int, cnt: int, campo: bytes) -> list[int]:
        nonlocal cortado
        if tipo not in (3, 4, 13) or cnt == 0 or cnt > 500000:
            return []
        ancho = _TAM_TIPO[tipo]
        if ancho * cnt <= 4:
            crudo = campo
        else:
            v = struct.unpack_from(e + "I", campo, 0)[0]
            if v + ancho * cnt > disponible:
                cortado = True
                return []
            crudo = d[ini + v: ini + v + ancho * cnt]
        return list(struct.unpack_from(f"{e}{cnt}{'H' if ancho == 2 else 'I'}", crudo, 0))

    while pendientes and n_ifd < 200:
        off = pendientes.pop(0)
        if off in vistos:
            continue
        vistos.add(off)
        if off < 8 or off + 6 > disponible:
            if n_ifd == 0:
                return None
            cortado = cortado or off >= 8
            continue
        cuenta = struct.unpack_from(e + "H", d[ini + off: ini + off + 2], 0)[0]
        if cuenta == 0 or cuenta > 4096:
            if n_ifd == 0:
                return None
            continue
        bloque = d[ini + off + 2: min(ini + off + 2 + cuenta * 12 + 4, lim)]
        if len(bloque) < cuenta * 12:
            if n_ifd == 0:
                return None
            cortado = True
            continue
        malas = 0
        tags: dict[int, list[int]] = {}
        ext_ifd = off + 2 + cuenta * 12 + 4
        for i in range(cuenta):
            tag, tipo, cnt = struct.unpack_from(e + "HHI", bloque, i * 12)
            ancho = _TAM_TIPO.get(tipo)
            if ancho is None:
                malas += 1
                continue
            nb = ancho * cnt
            if nb > 4:
                v = struct.unpack_from(e + "I", bloque, i * 12 + 8)[0]
                if v + nb > disponible:
                    cortado = True
                else:
                    ext_ifd = max(ext_ifd, v + nb)
            if tag in _TAGS_LISTA:
                tags[tag] = valores(tipo, cnt, bloque[i * 12 + 8: i * 12 + 12])
        if malas * 2 > cuenta:
            if n_ifd == 0:
                return None
            continue
        n_ifd += 1
        ext = max(ext, ext_ifd)
        for t_off, t_tam in _PARES_DATOS:
            offs, tams = tags.get(t_off, []), tags.get(t_tam, [])
            for o, t in zip(offs, tams):
                if o == 0 or t == 0:
                    continue
                hay_datos = True
                if o + t > disponible:
                    cortado = True
                else:
                    ext = max(ext, o + t)
            if t_off == 0x0201 and offs and tams:
                jpegs.append((offs[0], tams[0]))
            elif t_off == 0x0111 and len(offs) == 1 and tams and tags.get(0x0103, [0])[:1] in ([6], [7]):
                jpegs.append((offs[0], tams[0]))
        for t in _TAGS_SUBIFD:
            pendientes.extend(tags.get(t, []))
        if len(bloque) >= cuenta * 12 + 4:
            sig = struct.unpack_from(e + "I", bloque, cuenta * 12)[0]
            if sig:
                pendientes.append(sig)
    if n_ifd == 0:
        return None
    return ext, hay_datos, cortado, jpegs


def tam_tiff(d, ini: int, lim: int) -> Optional[Medida]:
    """Extension estimada: el byte mas lejano al que apunta cualquier IFD o tira."""
    r = _recorrer_tiff(d, ini, lim)
    if r is None:
        return None
    ext, hay_datos, cortado, _ = r
    if cortado:
        return Medida(lim - ini, False, "cortado")
    return Medida(ext, hay_datos, "" if hay_datos else "sin datos de imagen")


def jpegs_embebidos_tiff(d, ini: int = 0, lim: Optional[int] = None) -> list[tuple[int, int]]:
    """(desplazamiento, tamano) de las vistas previas JPEG dentro de un TIFF/RAW."""
    if lim is None:
        lim = len(d)
    try:
        r = _recorrer_tiff(d, ini, lim)
    except (struct.error, IndexError):
        return []
    if r is None:
        return []
    return [(o, t) for o, t in r[3] if o + t <= lim - ini and d[ini + o: ini + o + 2] == b"\xff\xd8"]


# --------------------------------------------------------------------------
# RIFF: AVI (con trozos AVIX de OpenDML), WAV, WEBP
# --------------------------------------------------------------------------

def _riff_coherente(d, ini: int, tam: int, lim: int) -> bool:
    """Los sub-bloques de primer nivel encajan justo con el tamano declarado."""
    p = 12
    n = 0
    while p + 8 <= tam and n < 100000:
        cab = d[ini + p: min(ini + p + 8, lim)]
        if len(cab) < 8 or not all(0x20 <= c < 0x7F for c in cab[:4]):
            return False
        t = struct.unpack_from("<I", cab, 4)[0]
        p += 8 + t + (t & 1)
        n += 1
    return n > 0 and p in (tam, tam + 1)


_RE_TROZO_AVI = re.compile(rb"[0-9][0-9](?:dc|db|wb|pc|tx)|ix[0-9][0-9]|JUNK|JUNQ|idx1|indx|segm")
_LISTAS_AVI_ABIERTAS = (b"movi", b"rec ")


def _recorrer_avi(d, ini: int, lim: int) -> int:
    """Recorre los trozos de un AVI sin fiarse del tamano RIFF declarado.

    Sirve para grabaciones que no se cerraron (tamano 0) o cortadas. Devuelve
    cuantos bytes, desde `ini`, forman trozos validos y completos (0 si no se
    llego a ver ningun cuadro de video o sonido).
    """
    p = ini + 12
    datos = 0          # trozos de video/sonido vistos
    fin_bueno = 0
    while p + 8 <= lim:
        cab = d[p: p + 12]
        cuatro = bytes(cab[:4])
        t = struct.unpack_from("<I", cab, 4)[0]
        if cuatro == b"RIFF":
            if len(cab) < 12 or cab[8:12] != b"AVIX":
                break                       # ahi empieza otro archivo
            p += 12
            continue
        if cuatro == b"LIST":
            if len(cab) < 12 or t < 4:
                break
            if bytes(cab[8:12]) in _LISTAS_AVI_ABIERTAS:
                p += 12                     # se entra: dentro estan los cuadros
                continue
            sig = p + 8 + t + (t & 1)
            if sig > lim or not all(0x20 <= c < 0x7F for c in cab[8:12]):
                break
            p = sig
            continue
        if not _RE_TROZO_AVI.fullmatch(cuatro):
            break
        sig = p + 8 + t
        if sig > lim:
            break                           # trozo a medias: hasta aqui llega lo bueno
        if cuatro[:1].isdigit():
            datos += 1
        fin_bueno = sig - ini
        p = sig + (t & 1)
    return fin_bueno if datos else 0


def tam_riff(d, ini: int, lim: int) -> Optional[Medida]:
    h = d[ini: min(ini + 12, lim)]
    if len(h) < 12 or h[:4] != b"RIFF" or bytes(h[8:12]) not in (b"AVI ", b"WAVE", b"WEBP"):
        return None
    es_avi = h[8:12] == b"AVI "
    t = struct.unpack_from("<I", h, 4)[0]
    if t < 12:
        # grabacion sin cerrar: el tamano no se llego a escribir
        r = _recorrer_avi(d, ini, lim) if es_avi else 0
        return Medida(r, False, "tamaño sin declarar", r)
    primero = 8 + t
    if ini + primero > lim:
        r = _recorrer_avi(d, ini, lim) if es_avi else 0
        return Medida(r or lim - ini, False, "cortado", r)
    fiable = _riff_coherente(d, ini, primero, lim)
    pos = primero
    if es_avi:
        pos += t & 1
        while True:
            h2 = d[ini + pos: min(ini + pos + 12, lim)]
            if len(h2) < 12 or h2[:4] != b"RIFF" or h2[8:12] != b"AVIX":
                break
            t2 = struct.unpack_from("<I", h2, 4)[0]
            sig = pos + 8 + t2 + (t2 & 1)
            if ini + sig > lim:
                return Medida(lim - ini, False, "cortado")
            pos = sig
        if pos == primero + 1:
            pos = primero        # sin trozos extra no se cuenta el byte de relleno
    if fiable:
        return Medida(pos, True)
    r = min(_recorrer_avi(d, ini, lim), pos) if es_avi else 0
    return Medida(pos, False, "estructura dudosa", r)


# --------------------------------------------------------------------------
# MP4 / MOV / 3GP / HEIC (atomos ISO-BMFF de primer nivel)
# --------------------------------------------------------------------------

def tam_mp4(d, ini: int, lim: int) -> Optional[Medida]:
    pos = ini
    vistos: list[bytes] = []
    while True:
        h = d[pos: min(pos + 16, lim)]
        if len(h) < 8:
            break
        t = struct.unpack_from(">I", h, 0)[0]
        tipo = bytes(h[4:8])
        if tipo not in _ATOMOS:
            break
        cab = 8
        if t == 1:
            if len(h) < 16:
                break
            t = struct.unpack_from(">Q", h, 8)[0]
            cab = 16
        elif t == 0:
            # "hasta el final del archivo": no se puede saber donde acaba
            return Medida(0, False, "tamaño sin declarar") if vistos else None
        if t < cab:
            break
        if vistos and (tipo == b"ftyp" or (tipo == b"moov" and b"moov" in vistos and b"mdat" in vistos)):
            break            # ahi empieza OTRO archivo pegado a este: no se funden
        if pos + t > lim:
            if not vistos and tipo != b"ftyp":
                return None
            return Medida(lim - ini, False, "cortado")
        vistos.append(tipo)
        pos += t
    if not vistos:
        return None
    if vistos[0] not in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
        return None
    completo = (b"moov" in vistos and b"mdat" in vistos) or b"moof" in vistos \
        or (b"meta" in vistos and vistos[0] == b"ftyp")
    if vistos[0] != b"ftyp" and not (b"moov" in vistos and b"mdat" in vistos):
        return None          # sin 'ftyp' solo se acepta si la estructura esta entera
    if not completo:
        return Medida(pos - ini, False, "falta el índice del video")
    return Medida(pos - ini, True)


# --------------------------------------------------------------------------
# MKV / WEBM (EBML)
# --------------------------------------------------------------------------

_ID_SEGMENTO = b"\x18\x53\x80\x67"
_NIVEL1 = frozenset((
    b"\x11\x4d\x9b\x74", b"\x15\x49\xa9\x66", b"\x16\x54\xae\x6b", b"\x1f\x43\xb6\x75",
    b"\x1c\x53\xbb\x6b", b"\x19\x41\xa4\x69", b"\x10\x43\xa7\x70", b"\x12\x54\xc3\x67",
    b"\xec", b"\xbf",
))


def _vint(b: bytes, pos: int):
    """(valor, largo, desconocido) de un tamano EBML, o None."""
    if pos >= len(b) or b[pos] == 0:
        return None
    largo = 9 - b[pos].bit_length()
    if pos + largo > len(b):
        return None
    v = b[pos] & (0xFF >> largo)
    for c in b[pos + 1: pos + largo]:
        v = (v << 8) | c
    return v, largo, v == (1 << (7 * largo)) - 1


def tam_mkv(d, ini: int, lim: int) -> Optional[Medida]:
    h = d[ini: min(ini + 16, lim)]
    if h[:4] != _FIRMA_EBML:
        return None
    r = _vint(h, 4)
    if r is None or r[2]:
        return None
    pos = ini + 4 + r[1] + r[0]
    s = d[pos: min(pos + 12, lim)]
    if len(s) < 5:
        return Medida(lim - ini, False, "cortado")
    if s[:4] != _ID_SEGMENTO:
        return None
    r = _vint(s, 4)
    if r is None:
        return None
    pos += 4 + r[1]
    if not r[2]:
        fin = pos + r[0]
        if fin > lim:
            return Medida(lim - ini, False, "cortado")
        return Medida(fin - ini, True)
    # tamano desconocido (grabacion en directo): avanzar por los elementos de nivel 1
    n = 0
    while True:
        b = d[pos: min(pos + 12, lim)]
        if not b:
            break
        largo_id = 9 - b[0].bit_length() if b[0] else 9
        if largo_id > 4 or bytes(b[:largo_id]) not in _NIVEL1:
            break
        r = _vint(b, largo_id)
        if r is None or r[2] or pos + largo_id + r[1] + r[0] > lim:
            break
        pos += largo_id + r[1] + r[0]
        n += 1
    return Medida(pos - ini, False, "tamaño sin declarar") if n else Medida(0, False, "tamaño sin declarar")


# --------------------------------------------------------------------------
# MPEG-TS (188 bytes) y M2TS/MTS de camaras AVCHD (192 bytes)
# --------------------------------------------------------------------------

def _tam_ts(d, ini: int, lim: int, paquete: int, desfase: int) -> Optional[Medida]:
    pos = ini
    por_vuelta = paquete * 4096
    cab = d[ini: min(ini + paquete * 64, lim)]
    con_pat = False
    for i in range(desfase, len(cab) - 3, paquete):
        if cab[i + 1] & 0x1F == 0 and cab[i + 2] == 0:
            con_pat = True
            break
    if not con_pat:
        return None
    while pos < lim:
        blk = d[pos: min(pos + por_vuelta, lim)]
        n = len(blk) // paquete
        if n == 0:
            break
        marcas = bytes(blk[desfase: n * paquete: paquete])
        buenos = len(marcas) - len(marcas.lstrip(b"G"))
        pos += buenos * paquete
        if buenos < n:
            break
    if (pos - ini) // paquete < 256:
        return None
    return Medida(pos - ini, True)


def tam_mts(d, ini: int, lim: int) -> Optional[Medida]:
    return _tam_ts(d, ini, lim, 192, 4)


def tam_ts(d, ini: int, lim: int) -> Optional[Medida]:
    return _tam_ts(d, ini, lim, 188, 0)


# --------------------------------------------------------------------------
# Despacho
# --------------------------------------------------------------------------

_MEDIDORES: dict[str, Callable] = {
    "JPG": tam_jpeg, "PNG": tam_png, "GIF": tam_gif, "BMP": tam_bmp,
    "TIFF": tam_tiff, "NEF": tam_tiff, "CR2": tam_tiff, "ARW": tam_tiff, "DNG": tam_tiff,
    "AVI": tam_riff, "WAV": tam_riff, "WEBP": tam_riff,
    "MP4": tam_mp4, "MOV": tam_mp4, "3GP": tam_mp4, "HEIC": tam_mp4, "AVIF": tam_mp4,
    "M4A": tam_mp4, "CR3": tam_mp4,
    "MKV": tam_mkv, "WEBM": tam_mkv, "MTS": tam_mts, "TS": tam_ts,
}

TIPOS_CONOCIDOS: list[str] = list(_MEDIDORES)


def medir(tipo: str, datos, inicio: int = 0, limite: int | None = None) -> Medida | None:
    """Tamano real del archivo de tipo `tipo` que empieza en `datos[inicio]`.

    `limite` es el primer byte que ya no puede ser del archivo (fin de la zona).
    Devuelve None si el contenido no tiene la estructura de ese formato (falsa
    alarma). Si la estructura se corta o se rompe, `fiable` es False y `tam` es
    lo aprovechable (0 si no se sabe).
    """
    if limite is None:
        limite = len(datos)
    f = _MEDIDORES.get(tipo)
    if f is None or inicio >= limite:
        return None
    try:
        return f(datos, inicio, limite)
    except (struct.error, IndexError, ValueError, OverflowError):
        return None
