"""Pruebas del motor de recuperacion: firmas, sistema de archivos, recuperar() y discos.

Las imagenes de disco se construyen aqui mismo, pequenas y sinteticas. La prueba
de regresion contra la tarjeta Nikon real esta marcada `lento` y se omite si la
imagen no existe.
"""
from __future__ import annotations

import hashlib
import io
import os
import random
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest
from PIL import Image

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from recuperador.core import discos, firmas, recuperacion, sistema_archivos  # noqa: E402
from recuperador.core.firmas import detectar_tipo, medir  # noqa: E402
from recuperador.core.recuperacion import TIPOS_RECUPERABLES, recuperar  # noqa: E402
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelado, Cancelador, Disco  # noqa: E402

IMAGEN_NIKON = RAIZ / "imagen" / "sd_nikon.img"
TAM_AVI_NIKON = [80907548, 44083920, 106646360, 1422305648, 1592262236, 101479688, 1629996]


# --------------------------------------------------------------------------
# Fabricas de archivos de prueba
# --------------------------------------------------------------------------

def _ruido(ancho: int, alto: int, semilla: int) -> Image.Image:
    rnd = random.Random(semilla)
    return Image.frombytes("RGB", (ancho, alto), rnd.randbytes(ancho * alto * 3))


def hacer_jpeg(semilla: int = 1, ancho: int = 160, alto: int = 120, exif: bytes | None = None) -> bytes:
    b = io.BytesIO()
    extra = {"exif": exif} if exif else {}
    _ruido(ancho, alto, semilla).save(b, "JPEG", quality=90, **extra)
    return b.getvalue()


def hacer_exif(fecha: str = "2026:11:08 10:05:34", miniatura: bytes = b"") -> bytes:
    """Bloque EXIF hecho a mano: fecha de captura y una miniatura JPEG embebida (IFD1)."""
    texto = fecha.encode() + b"\x00"                      # 20 bytes
    ifd0 = 8
    exif_ifd = ifd0 + 2 + 12 + 4                          # 26
    pos_fecha = exif_ifd + 2 + 12 + 4                     # 44
    ifd1 = pos_fecha + len(texto)                         # 64
    pos_mini = ifd1 + 2 + 24 + 4
    t = b"II*\x00" + struct.pack("<I", ifd0)
    t += struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, exif_ifd) + struct.pack("<I", ifd1)
    t += struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(texto), pos_fecha) + struct.pack("<I", 0)
    t += texto
    t += struct.pack("<H", 2) + struct.pack("<HHII", 0x0201, 4, 1, pos_mini) \
        + struct.pack("<HHII", 0x0202, 4, 1, len(miniatura)) + struct.pack("<I", 0)
    t += miniatura
    return b"Exif\x00\x00" + t


def hacer_png(semilla: int = 2, ancho: int = 64, alto: int = 48) -> bytes:
    b = io.BytesIO()
    _ruido(ancho, alto, semilla).save(b, "PNG")
    return b.getvalue()


def hacer_avi_falso(jpeg_dentro: bytes, cluster: int = 512, con_avix: bool = True) -> bytes:
    """AVI hecho a mano cuyo primer cuadro (un JPEG real) cae justo al inicio de un cluster."""
    def trozo(ident: bytes, datos: bytes) -> bytes:
        return ident + struct.pack("<I", len(datos)) + datos + (b"\x00" if len(datos) & 1 else b"")

    hdrl = trozo(b"LIST", b"hdrl" + trozo(b"avih", bytes(56)))
    # RIFF(12) + hdrl + cabecera JUNK(8) + relleno + LIST(8) 'movi'(4) '00dc'(4) tam(4) = cluster
    relleno = cluster - (12 + len(hdrl) + 8 + 20)
    assert relleno >= 0 and relleno % 2 == 0
    cuadros = trozo(b"00dc", jpeg_dentro) + trozo(b"00dc", random.Random(7).randbytes(3001))
    cuerpo = b"AVI " + hdrl + trozo(b"JUNK", bytes(relleno)) + trozo(b"LIST", b"movi" + cuadros) \
        + trozo(b"idx1", bytes(32))
    avi = b"RIFF" + struct.pack("<I", len(cuerpo)) + cuerpo
    assert avi[cluster: cluster + 3] == b"\xff\xd8\xff"
    if con_avix:
        extra = b"AVIX" + trozo(b"LIST", b"movi" + trozo(b"00dc", random.Random(8).randbytes(5000)))
        avi += b"RIFF" + struct.pack("<I", len(extra)) + extra
    return avi


def hacer_nef(vista: bytes) -> bytes:
    """TIFF con aspecto de NEF de Nikon: IFD0 + SubIFD con vista previa JPEG + SubIFD con datos crudos."""
    marca = b"NIKON CORPORATION\x00"
    crudo = random.Random(3).randbytes(4000)
    ifd0 = 8
    n0 = 3
    pos_marca = ifd0 + 2 + n0 * 12 + 4
    pos_subs = pos_marca + len(marca)
    sub1 = pos_subs + 8
    sub2 = sub1 + 2 + 2 * 12 + 4
    pos_vista = sub2 + 2 + 3 * 12 + 4
    pos_crudo = pos_vista + len(vista)
    t = b"II*\x00" + struct.pack("<I", ifd0)
    t += struct.pack("<H", n0)
    t += struct.pack("<HHII", 0x010F, 2, len(marca), pos_marca)
    t += struct.pack("<HHII", 0x014A, 4, 2, pos_subs)
    t += struct.pack("<HHII", 0x8769, 4, 1, sub1)      # reutiliza sub1 como si fuera EXIF: no molesta
    t += struct.pack("<I", 0)
    t += marca + struct.pack("<II", sub1, sub2)
    t += struct.pack("<H", 2) + struct.pack("<HHII", 0x0201, 4, 1, pos_vista) \
        + struct.pack("<HHII", 0x0202, 4, 1, len(vista)) + struct.pack("<I", 0)
    t += struct.pack("<H", 3) + struct.pack("<HHII", 0x0103, 3, 1, 1) \
        + struct.pack("<HHII", 0x0111, 4, 1, pos_crudo) \
        + struct.pack("<HHII", 0x0117, 4, 1, len(crudo)) + struct.pack("<I", 0)
    assert len(t) == pos_vista
    return t + vista + crudo


def _ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def hacer_video(carpeta: Path, nombre: str, *opciones: str) -> bytes:
    exe = _ffmpeg()
    if exe is None:
        pytest.skip("no hay ffmpeg")
    ruta = carpeta / nombre
    r = subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=1:s=64x48:r=10",
                        *opciones, str(ruta)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("ffmpeg no pudo crear el video de prueba: " + r.stderr.decode(errors="replace")[:200])
    return ruta.read_bytes()


# --------------------------------------------------------------------------
# Constructor de imagenes FAT sinteticas
# --------------------------------------------------------------------------

def _suma_corta(n11: bytes) -> int:
    s = 0
    for c in n11:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


class ImagenFat:
    """Crea en memoria un volumen FAT12/16/32 pequeno y controlado."""

    def __init__(self, tipo: str, n_clusters: int, spc: int = 1) -> None:
        self.tipo, self.n, self.spc, self.bps = tipo, n_clusters, spc, 512
        self.cs = spc * 512
        self.bits = {"FAT12": 12, "FAT16": 16, "FAT32": 32}[tipo]
        self.res = 32 if tipo == "FAT32" else 1
        self.raiz_ent = 0 if tipo == "FAT32" else 512
        self.fatsz = -(-((n_clusters + 2) * self.bits) // (8 * 512))
        self.fat = [0] * (n_clusters + 2)
        self.eoc = {12: 0xFFF, 16: 0xFFFF, 32: 0x0FFFFFFF}[self.bits]
        self.fat[0] = self.eoc & ~0xFF | 0xF8
        self.fat[1] = self.eoc
        self.datos = bytearray(n_clusters * self.cs)
        self.raiz = bytearray()
        self.libre = 2
        if tipo == "FAT32":
            self.fat[2] = self.eoc      # directorio raiz en el cluster 2
            self.libre = 3

    def off(self, c: int) -> int:
        return (c - 2) * self.cs

    def poner(self, contenido: bytes, clusters: list[int] | None = None, enlazar: bool = True) -> list[int]:
        n = max(1, -(-len(contenido) // self.cs))
        if clusters is None:
            clusters = list(range(self.libre, self.libre + n))
        assert len(clusters) == n and max(clusters) < self.n + 2
        for i, c in enumerate(clusters):
            assert self.fat[c] == 0, f"cluster {c} ya usado"
            trozo = contenido[i * self.cs: (i + 1) * self.cs]
            self.datos[self.off(c): self.off(c) + len(trozo)] = trozo
            self.fat[c] = (clusters[i + 1] if i + 1 < n else self.eoc) if enlazar else self.eoc
        self.libre = max(self.libre, max(clusters) + 1)
        return clusters

    def anotar(self, nombre83: str, cluster: int, tam: int, largo: str | None = None) -> None:
        base, _, ext = nombre83.partition(".")
        n11 = base.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")
        if largo:
            u = largo.encode("utf-16-le") + b"\x00\x00"
            while len(u) % 26:
                u += b"\xff\xff"
            partes = [u[i: i + 26] for i in range(0, len(u), 26)]
            for i in range(len(partes), 0, -1):
                p = partes[i - 1]
                seq = i | (0x40 if i == len(partes) else 0)
                self.raiz += bytes([seq]) + p[0:10] + b"\x0f\x00" + bytes([_suma_corta(n11)]) \
                    + p[10:22] + b"\x00\x00" + p[22:26]
        e = bytearray(32)
        e[0:11] = n11
        e[11] = 0x20
        struct.pack_into("<H", e, 20, cluster >> 16)
        struct.pack_into("<H", e, 26, cluster & 0xFFFF)
        struct.pack_into("<I", e, 28, tam)
        self.raiz += e

    def archivo(self, nombre83: str, contenido: bytes, largo: str | None = None,
                clusters: list[int] | None = None) -> list[int]:
        cl = self.poner(contenido, clusters)
        self.anotar(nombre83, cl[0], len(contenido), largo)
        return cl

    def bytes(self, raiz_basura: bool = False) -> bytes:
        b = bytearray(512)
        b[0:3] = b"\xeb\x58\x90"
        b[3:11] = b"MSDOS5.0"
        struct.pack_into("<HBHBH", b, 11, 512, self.spc, self.res, 2, self.raiz_ent)
        raiz_sect = self.raiz_ent * 32 // 512
        total = self.res + 2 * self.fatsz + raiz_sect + self.n * self.spc
        struct.pack_into("<H", b, 19, total if total < 65536 and self.tipo != "FAT32" else 0)
        b[21] = 0xF8
        struct.pack_into("<H", b, 22, 0 if self.tipo == "FAT32" else self.fatsz)
        struct.pack_into("<I", b, 32, total)
        if self.tipo == "FAT32":
            struct.pack_into("<IHHIHH", b, 36, self.fatsz, 0, 0, 2, 1, 6)
        b[510:512] = b"\x55\xaa"
        if self.bits == 12:
            crudo = bytearray(self.fatsz * 512)
            for i, v in enumerate(self.fat):
                o = i + i // 2
                if i & 1:
                    crudo[o] |= (v << 4) & 0xF0
                    crudo[o + 1] = v >> 4
                else:
                    crudo[o] = v & 0xFF
                    crudo[o + 1] |= (v >> 8) & 0x0F
            fat = bytes(crudo)
        else:
            fat = struct.pack(f"<{len(self.fat)}{'H' if self.bits == 16 else 'I'}", *self.fat)
            fat = fat.ljust(self.fatsz * 512, b"\x00")
        raiz = bytes(self.raiz)
        if raiz_basura:
            raiz = random.Random(99).randbytes(max(len(raiz), 512))
        datos = bytearray(self.datos)
        if self.tipo == "FAT32":
            assert len(raiz) <= self.cs
            datos[0: len(raiz)] = raiz
            fija = b""
        else:
            fija = raiz.ljust(self.raiz_ent * 32, b"\x00")
        return bytes(b) + bytes((self.res - 1) * 512) + fat + fat + fija + bytes(datos)


def guardar(tmp_path: Path, contenido: bytes, nombre: str = "tarjeta.img") -> Path:
    ruta = tmp_path / nombre
    ruta.write_bytes(contenido)
    return ruta


def por_nombre(resultados) -> dict:
    return {r.salida.name: r for r in resultados if r.salida is not None}


# --------------------------------------------------------------------------
# firmas.py
# --------------------------------------------------------------------------

def test_detectar_tipo_basico():
    assert detectar_tipo(hacer_jpeg()[:16]) == "JPG"
    assert detectar_tipo(hacer_png()[:16]) == "PNG"
    assert detectar_tipo(b"GIF89a" + bytes(10)) == "GIF"
    assert detectar_tipo(b"RIFF\x00\x01\x00\x00AVI LIST") == "AVI"
    assert detectar_tipo(b"RIFF\x00\x01\x00\x00WAVEfmt ") == "WAV"
    assert detectar_tipo(b"RIFF\x00\x01\x00\x00WEBPVP8 ") == "WEBP"
    assert detectar_tipo(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom") == "MP4"
    assert detectar_tipo(b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  ") == "MOV"
    assert detectar_tipo(b"\x00\x00\x00\x18ftyp3gp5\x00\x00\x00\x003gp5isom") == "3GP"
    assert detectar_tipo(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic") == "HEIC"
    assert detectar_tipo(b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\x82\x88matroska") == "MKV"
    assert detectar_tipo(b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\x82\x84webm") == "WEBM"
    assert detectar_tipo(b"II*\x00\x10\x00\x00\x00CR\x02\x00") == "CR2"
    assert detectar_tipo(b"") is None
    assert detectar_tipo(bytes(64)) is None
    assert detectar_tipo(b"Esto es texto normal y corriente, nada mas.") is None
    assert detectar_tipo(b"BM y luego texto que no es un bitmap de verdad....") is None
    assert detectar_tipo(b"\xff\xd8\xff\x00basura") is None


def test_jpeg_con_miniatura_embebida_no_basta_rfind():
    mini = hacer_jpeg(5, 16, 12)
    foto = hacer_jpeg(6, exif=hacer_exif(miniatura=mini))
    assert foto.count(b"\xff\xd9") >= 2 or mini in foto
    # basura despues del final, con un falso "fin de JPEG": rfind se equivocaria
    sucio = foto + bytes(100) + b"basura\xff\xd9mas basura" + bytes(50)
    assert sucio.rfind(b"\xff\xd9") + 2 != len(foto)
    m = medir("JPG", sucio)
    assert m is not None and m.fiable and m.tam == len(foto)
    # con desplazamiento y limite
    m = medir("JPG", bytes(512) + sucio, 512)
    assert m.tam == len(foto)


def test_jpeg_progresivo_y_cortado():
    b = io.BytesIO()
    _ruido(120, 90, 4).save(b, "JPEG", quality=85, progressive=True)
    foto = b.getvalue()
    m = medir("JPG", foto + b"\x00" * 300)
    assert m.fiable and m.tam == len(foto)
    cortada = foto[: len(foto) // 2]
    m = medir("JPG", cortada)
    assert m is not None and not m.fiable
    assert medir("JPG", b"\xff\xd8\xff\xe0" + bytes(100)) is None


@pytest.mark.parametrize("formato,tipo", [("PNG", "PNG"), ("GIF", "GIF"), ("BMP", "BMP"), ("TIFF", "TIFF"),
                                          ("WEBP", "WEBP")])
def test_tamano_formatos_de_foto(formato, tipo):
    b = io.BytesIO()
    im = _ruido(70, 50, 11)
    if formato == "GIF":
        cuadros = [_ruido(70, 50, s).quantize(64) for s in (1, 2, 3)]
        cuadros[0].save(b, "GIF", save_all=True, append_images=cuadros[1:], duration=50)
    else:
        im.save(b, formato)
    datos = b.getvalue()
    assert detectar_tipo(datos[:4096]) == tipo
    for cola in (b"", bytes(700), random.Random(1).randbytes(700)):
        m = medir(tipo, datos + cola)
        assert m is not None and m.fiable, (formato, m)
        assert m.tam == len(datos) or (tipo == "WEBP" and m.tam == len(datos) + (len(datos) & 1))
    m = medir(tipo, datos[: len(datos) * 2 // 3])
    assert m is None or not m.fiable


def test_nef_sintetico():
    nef = hacer_nef(hacer_jpeg(8, 64, 48))
    assert detectar_tipo(nef[:4096]) == "NEF"
    m = medir("NEF", nef + bytes(999))
    assert m.fiable and m.tam == len(nef)
    assert len(firmas.jpegs_embebidos_tiff(nef)) == 1
    assert not medir("NEF", nef[:-100]).fiable


def test_riff_avi_con_avix_y_wav(tmp_path):
    avi = hacer_avi_falso(hacer_jpeg(9, 48, 32))
    m = medir("AVI", avi + bytes(2000))
    assert m.fiable and m.tam == len(avi)
    # dos AVI pegados no se funden en uno
    solo = hacer_avi_falso(hacer_jpeg(9, 48, 32), con_avix=False)
    assert medir("AVI", solo + solo).tam == len(solo)
    assert not medir("AVI", avi[: len(avi) - 3000]).fiable
    ruta = tmp_path / "a.wav"
    with wave.open(str(ruta), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(random.Random(2).randbytes(8000))
    wav = ruta.read_bytes()
    assert detectar_tipo(wav[:64]) == "WAV"
    assert medir("WAV", wav + bytes(100)).tam == len(wav)


def test_mp4_atomos_incluido_tamano_de_64_bits():
    ftyp = struct.pack(">I", 24) + b"ftypmp42" + bytes(4) + b"mp42isom"
    mdat = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + 5000) + random.Random(5).randbytes(5000)
    libre = struct.pack(">I", 16) + b"free" + bytes(8)
    moov = struct.pack(">I", 108) + b"moov" + struct.pack(">I", 100) + b"mvhd" + bytes(92)
    mp4 = ftyp + libre + mdat + moov
    m = medir("MP4", mp4 + random.Random(6).randbytes(600))
    assert m.fiable and m.tam == len(mp4)
    assert not medir("MP4", mp4[:-50]).fiable                 # cortado
    assert not medir("MP4", ftyp + mdat + bytes(64)).fiable   # sin indice (moov)
    # MOV antiguo sin 'ftyp': mdat + moov
    mov = mdat + moov
    assert detectar_tipo(mov[:64]) == "MOV"
    assert medir("MOV", mov + bytes(64)).tam == len(mov)
    assert medir("MOV", mdat + bytes(64)) is None


@pytest.mark.parametrize("nombre,tipo,opciones", [
    ("v.mp4", "MP4", ("-c:v", "mpeg4")),
    ("v.mov", "MOV", ("-c:v", "mjpeg")),
    ("v.avi", "AVI", ("-c:v", "mjpeg")),
    ("v.mkv", "MKV", ("-c:v", "mjpeg")),
    ("v.webm", "WEBM", ("-c:v", "libvpx", "-b:v", "200k")),
    ("v.ts", "TS", ("-c:v", "mpeg2video", "-f", "mpegts")),
    ("v.mts", "MTS", ("-c:v", "mpeg2video", "-f", "mpegts", "-mpegts_m2ts_mode", "1")),
])
def test_tamano_videos_reales(tmp_path, nombre, tipo, opciones):
    datos = hacer_video(tmp_path, nombre, *opciones)
    if tipo in ("TS", "MTS") and len(datos) < 256 * 192:
        datos = hacer_video(tmp_path, "largo_" + nombre, *opciones, "-b:v", "3000k", "-minrate", "3000k",
                            "-maxrate", "3000k", "-bufsize", "1000k", "-muxrate", "4000k")
    assert detectar_tipo(datos[:16384]) == tipo
    m = medir(tipo, datos + bytes(1024))
    assert m is not None and m.fiable and m.tam == len(datos), m


# --------------------------------------------------------------------------
# sistema_archivos.py
# --------------------------------------------------------------------------

def _con_mbr(volumen: bytes, sector_inicio: int = 63) -> bytes:
    mbr = bytearray(512)
    mbr[446 + 4] = 0x0B
    struct.pack_into("<II", mbr, 446 + 8, sector_inicio, len(volumen) // 512)
    mbr[510:512] = b"\x55\xaa"
    return bytes(mbr) + bytes((sector_inicio - 1) * 512) + volumen


def _con_gpt(volumen: bytes, sector_inicio: int = 64) -> bytes:
    mbr = bytearray(512)
    mbr[446 + 4] = 0xEE
    struct.pack_into("<II", mbr, 446 + 8, 1, 0xFFFFFFFF)
    mbr[510:512] = b"\x55\xaa"
    cab = bytearray(512)
    cab[0:8] = b"EFI PART"
    struct.pack_into("<Q", cab, 72, 2)
    struct.pack_into("<II", cab, 80, 4, 128)
    ent = bytearray(4 * 128)
    ent[0:16] = bytes(range(1, 17))
    struct.pack_into("<QQ", ent, 32, sector_inicio, sector_inicio + len(volumen) // 512 - 1)
    cabeza = bytes(mbr) + bytes(cab) + bytes(ent)
    return cabeza + bytes(sector_inicio * 512 - len(cabeza)) + volumen


@pytest.mark.parametrize("tipo,n", [("FAT12", 1000), ("FAT16", 5000), ("FAT32", 3000)])
def test_volumen_fat_parametros_cadenas_y_nombres(tipo, n):
    v = ImagenFat(tipo, n, spc=2)
    a = v.archivo("FOTO0001.JPG", b"A" * 3000, largo="Vacaciones en la playa 2026.jpg")
    b = v.archivo("DSCN0002.AVI", b"B" * 5000, clusters=[50, 51, 90, 91, 52])
    img = v.bytes()
    for envoltorio, desplaz in ((lambda x: x, 0), (_con_mbr, 63 * 512), (_con_gpt, 64 * 512)):
        datos = envoltorio(img)
        partes = sistema_archivos.localizar_particiones(datos)
        assert len(partes) == 1 and partes[0].inicio == desplaz
        vol = sistema_archivos.abrir_volumen(datos, desplaz)
        assert vol is not None and vol.tipo == tipo
        assert vol.tam_cluster == 1024 and vol.n_clusters == n
        assert datos[vol.offset(a[0]): vol.offset(a[0]) + 4] == b"AAAA"
        assert vol.cadena(a[0]) == a
        assert vol.cadena(50) == [50, 51, 90, 91, 52]
        vista = sistema_archivos.VistaCadena(datos, vol, vol.cadena(50))
        assert vista[0:5000] == b"B" * 5000 and len(vista) == 5 * 1024 and vista.fragmentos == 3
        assert vista[1000:3000] == b"B" * 2000 and vista[5000:5001] == b"\x00"
        entradas = {e.nombre: e for e in vol.entradas()}
        assert entradas["Vacaciones en la playa 2026.jpg"].cluster == a[0]
        assert entradas["Vacaciones en la playa 2026.jpg"].tam == 3000
        assert entradas["Vacaciones en la playa 2026.jpg"].nombre_corto == "FOTO0001.JPG"
        assert entradas["DSCN0002.AVI"].cluster == 50 and entradas["DSCN0002.AVI"].tam == 5000


def test_cadena_con_ciclo_no_se_cuelga():
    v = ImagenFat("FAT16", 5000)
    v.poner(b"x" * 2000, clusters=[10, 11, 12, 13])
    v.fat[13] = 11          # ciclo
    vol = sistema_archivos.abrir_volumen(v.bytes())
    assert vol.cadena(10) == [10, 11, 12, 13]


def test_sin_sistema_de_archivos_devuelve_none():
    basura = random.Random(4).randbytes(64 * 512)
    assert sistema_archivos.abrir_volumen(basura) is None
    assert sistema_archivos.abrir_volumen(bytes(64 * 512)) is None
    assert sistema_archivos.localizar_particiones(bytes(64 * 512)) == []


def hacer_exfat(archivos: list[tuple[str, bytes]], n_clusters: int = 600) -> bytes:
    """Volumen exFAT minimo: arranque, FAT, y directorio raiz con los archivos seguidos."""
    cs = 512
    fat_off, fat_len = 24, -(-(n_clusters + 2) * 4 // 512)
    heap = fat_off + fat_len
    b = bytearray(512)
    b[0:3] = b"\xeb\x76\x90"
    b[3:11] = b"EXFAT   "
    struct.pack_into("<QQIIIII", b, 64, 0, heap + n_clusters, fat_off, fat_len, heap, n_clusters, 2)
    b[108], b[109], b[110] = 9, 0, 1
    b[510:512] = b"\x55\xaa"
    fat = [0] * (n_clusters + 2)
    fat[0], fat[1], fat[2] = 0xFFFFFFF8, 0xFFFFFFFF, 0xFFFFFFFF
    datos = bytearray(n_clusters * cs)
    raiz = bytearray()
    libre = 3
    for nombre, contenido in archivos:
        n = -(-len(contenido) // cs)
        datos[(libre - 2) * cs: (libre - 2) * cs + len(contenido)] = contenido
        for c in range(libre, libre + n):
            fat[c] = c + 1 if c + 1 < libre + n else 0xFFFFFFFF
        u = nombre.encode("utf-16-le")
        trozos = [u[i: i + 30].ljust(30, b"\x00") for i in range(0, len(u), 30)]
        e = bytearray(32)
        e[0], e[1] = 0x85, 1 + len(trozos)
        struct.pack_into("<H", e, 4, 0x20)
        s = bytearray(32)
        s[0], s[1], s[3] = 0xC0, 0x01, len(nombre)
        struct.pack_into("<Q", s, 8, len(contenido))
        struct.pack_into("<IQ", s, 20, libre, len(contenido))
        raiz += e + s
        for t in trozos:
            raiz += b"\xc1\x00" + t
        libre += n
    assert len(raiz) <= cs
    datos[0: len(raiz)] = raiz
    return bytes(b) + bytes((fat_off - 1) * 512) + struct.pack(f"<{len(fat)}I", *fat).ljust(fat_len * 512, b"\x00") \
        + bytes(datos)


def test_exfat_volumen_y_recuperacion(tmp_path):
    foto, png = hacer_jpeg(21), hacer_png(22)
    img = hacer_exfat([("Cumpleaños de la abuela.jpg", foto), ("captura.png", png)])
    vol = sistema_archivos.abrir_volumen(img)
    assert vol is not None and vol.tipo == "EXFAT" and vol.tam_cluster == 512
    nombres = {e.nombre: e for e in vol.entradas()}
    assert nombres["Cumpleaños de la abuela.jpg"].cluster == 3
    assert nombres["captura.png"].tam == len(png)
    res = por_nombre(recuperar(guardar(tmp_path, _con_mbr(img)), tmp_path / "sal"))
    assert set(res) == {"Cumpleaños de la abuela.jpg", "captura.png"}
    assert res["Cumpleaños de la abuela.jpg"].salida.read_bytes() == foto
    assert res["captura.png"].salida.read_bytes() == png
    assert all(r.estado == OK for r in res.values())


# --------------------------------------------------------------------------
# recuperar()
# --------------------------------------------------------------------------

@pytest.mark.parametrize("tipo,n,spc", [("FAT32", 3000, 1), ("FAT16", 5000, 1), ("FAT12", 1500, 2),
                                        ("FAT32", 2000, 4)])
def test_recupera_fat_byte_a_byte_con_nombres(tmp_path, tipo, n, spc):
    v = ImagenFat(tipo, n, spc)
    foto1, foto2, png = hacer_jpeg(31), hacer_jpeg(32, 200, 150), hacer_png(33)
    v.archivo("DSCN0001.JPG", foto1)
    v.archivo("FOTO~1.JPG", foto2, largo="Foto de la boda (final).jpeg")
    v.archivo("DIBUJO.PNG", png)
    v.archivo("NOTAS.TXT", b"Esto no es una foto. " * 100)
    img = guardar(tmp_path, _con_mbr(v.bytes()))
    antes = hashlib.sha256(img.read_bytes()).hexdigest()
    vistos = []
    res = recuperar(img, tmp_path / "sal", progreso=lambda f, t: vistos.append((f, t)))
    d = por_nombre(res)
    assert set(d) == {"DSCN0001.JPG", "Foto de la boda (final).jpeg", "DIBUJO.PNG"}
    assert d["DSCN0001.JPG"].salida.read_bytes() == foto1
    assert d["Foto de la boda (final).jpeg"].salida.read_bytes() == foto2
    assert d["DIBUJO.PNG"].salida.read_bytes() == png
    assert all(r.estado == OK and r.tam == r.salida.stat().st_size for r in res)
    assert [r.tipo for r in res] == ["JPG", "JPG", "PNG"]
    assert res[0].origen.startswith("cluster ")
    # el origen no se toca y el progreso avanza de 0 a 1 sin retroceder
    assert hashlib.sha256(img.read_bytes()).hexdigest() == antes
    fracs = [f for f, _ in vistos]
    assert fracs == sorted(fracs) and fracs[0] == 0.0 and fracs[-1] == 1.0
    assert not list((tmp_path / "sal").glob("~rec_*"))


def test_directorio_corrupto_y_saltos_falsos_en_la_fat(tmp_path):
    v = ImagenFat("FAT32", 3000)
    mini = hacer_jpeg(40, 16, 12)
    con_fecha = hacer_jpeg(41, exif=hacer_exif("2026:11:08 10:05:34", mini))
    sin_fecha = hacer_jpeg(42)
    c1 = v.archivo("DSCN0001.JPG", con_fecha)
    c2 = v.archivo("DSCN0002.JPG", sin_fecha)
    v.fat[c1[3]] = 2500            # salto falso a una zona vacia
    v.fat[c2[1]] = c2[0]           # ciclo
    img = guardar(tmp_path, _con_mbr(v.bytes(raiz_basura=True)))
    res = recuperar(img, tmp_path / "sal")
    d = por_nombre(res)
    assert set(d) == {"2026-11-08_100534.JPG", f"REC_{c2[0]:06d}.JPG"}
    assert d["2026-11-08_100534.JPG"].salida.read_bytes() == con_fecha
    assert d[f"REC_{c2[0]:06d}.JPG"].salida.read_bytes() == sin_fecha
    assert all(r.estado == OK for r in res)


def test_nombres_con_bits_volteados_no_se_usan(tmp_path):
    v = ImagenFat("FAT32", 3000)
    fotos = [hacer_jpeg(120 + i, 64, 48) for i in range(8)]
    for i in range(6):
        v.archivo(f"DSCN000{i}.JPG", fotos[i])
    c6 = v.archivo("DQCN0006.JPG", fotos[6])       # una letra cambiada
    c7 = v.archivo("DSCN 007.JPG", fotos[7])       # un espacio donde habia un cero
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    nombres = [r.salida.name for r in res]
    assert nombres == [f"DSCN000{i}.JPG" for i in range(6)] + [f"REC_{c6[0]:06d}.JPG", f"REC_{c7[0]:06d}.JPG"]
    assert [r.salida.read_bytes() for r in res] == fotos


def test_archivo_fragmentado_con_fat_buena(tmp_path):
    v = ImagenFat("FAT32", 3000)
    foto = hacer_jpeg(50, 240, 180)
    png = hacer_png(51)
    n = -(-len(foto) // 512)
    n_png = -(-len(png) // 512)
    assert n > 20
    # la foto empieza en 10..19, luego hay un PNG en medio, y la foto sigue despues
    resto = list(range(20 + n_png + 5, 20 + n_png + 5 + n - 10))
    v.archivo("PARTIDA.JPG", foto, clusters=list(range(10, 20)) + resto)
    v.archivo("MEDIO.PNG", png, clusters=list(range(20, 20 + n_png)))
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    d = por_nombre(res)
    assert set(d) == {"PARTIDA.JPG", "MEDIO.PNG"}
    assert d["PARTIDA.JPG"].salida.read_bytes() == foto
    assert d["PARTIDA.JPG"].estado == OK and "trozos" in d["PARTIDA.JPG"].detalle
    assert d["MEDIO.PNG"].salida.read_bytes() == png and d["MEDIO.PNG"].estado == OK


def test_archivo_fragmentado_con_un_bit_volteado_en_la_fat(tmp_path):
    """Foto en dos trozos y, además, un enlace de su cadena con un bit volteado (igual en
    FAT1 y FAT2): ni la lectura seguida ni la cadena tal cual la sacan; la cadena
    corregida con `enlace_sospechoso` sí."""
    v = ImagenFat("FAT32", 3000)
    foto = hacer_jpeg(52, 240, 180)
    png = hacer_png(53)
    n = -(-len(foto) // 512)
    n_png = -(-len(png) // 512)
    resto = list(range(20 + n_png + 5, 20 + n_png + 5 + n - 10))
    v.archivo("PARTIDA.JPG", foto, clusters=list(range(10, 20)) + resto)
    v.archivo("MEDIO.PNG", png, clusters=list(range(20, 20 + n_png)))
    v.fat[resto[3]] = resto[4] ^ 0x400          # el salto apunta a un cluster vacío
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    d = por_nombre(res)
    assert d["PARTIDA.JPG"].salida.read_bytes() == foto
    assert d["PARTIDA.JPG"].estado == OK and "trozos" in d["PARTIDA.JPG"].detalle


def test_jpeg_falso_dentro_de_un_avi(tmp_path):
    dentro = hacer_jpeg(60, 80, 60)
    avi = hacer_avi_falso(dentro, cluster=512)
    foto = hacer_jpeg(61)
    v = ImagenFat("FAT32", 3000)
    c = v.archivo("DSCN0007.AVI", avi)
    v.archivo("DSCN0008.JPG", foto)
    datos = v.bytes()
    vol = sistema_archivos.abrir_volumen(datos)
    # el JPEG de dentro del video cae justo al principio del segundo cluster del AVI
    assert datos[vol.offset(c[1]): vol.offset(c[1]) + 3] == b"\xff\xd8\xff"
    res = recuperar(guardar(tmp_path, datos), tmp_path / "sal")
    assert [r.tipo for r in res] == ["AVI", "JPG"]
    d = por_nombre(res)
    assert d["DSCN0007.AVI"].salida.read_bytes() == avi and d["DSCN0007.AVI"].tam == len(avi)
    assert d["DSCN0007.AVI"].estado in (PARCIAL, OK)       # no es un video reproducible de verdad
    assert d["DSCN0008.JPG"].salida.read_bytes() == foto and d["DSCN0008.JPG"].estado == OK
    # con el filtro de tipos el AVI se sigue saltando entero (no aparece la foto falsa)
    solo = recuperar(tmp_path / "tarjeta.img", tmp_path / "sal2", tipos=["jpg"])
    assert [r.salida.name for r in solo] == ["DSCN0008.JPG"]


def test_video_real_sale_ok(tmp_path):
    avi = hacer_video(tmp_path, "real.avi", "-c:v", "mjpeg")
    mp4 = hacer_video(tmp_path, "real.mp4", "-c:v", "mpeg4")
    v = ImagenFat("FAT32", 4000, spc=2)
    v.archivo("VIDEO001.AVI", avi)
    v.archivo("VIDEO002.MP4", mp4)
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    d = por_nombre(res)
    assert set(d) == {"VIDEO001.AVI", "VIDEO002.MP4"}, [(r.tipo, r.origen, r.detalle) for r in res]
    assert d["VIDEO001.AVI"].salida.read_bytes() == avi
    assert d["VIDEO002.MP4"].salida.read_bytes() == mp4
    assert all(r.estado == OK for r in res), [(r.tipo, r.detalle) for r in res]


def test_imagen_sin_sistema_de_archivos(tmp_path):
    foto, png, nef = hacer_jpeg(70), hacer_png(71), hacer_nef(hacer_jpeg(72, 64, 48))
    cortada = hacer_jpeg(73, 200, 150)
    cortada = cortada[: len(cortada) * 2 // 3]
    crudo = bytearray(random.Random(74).randbytes(2048) + bytes(600 * 512))
    crudo[8 * 512: 8 * 512 + len(foto)] = foto
    crudo[200 * 512: 200 * 512 + len(png)] = png
    crudo[300 * 512: 300 * 512 + len(nef)] = nef
    crudo = bytes(crudo) + bytes(512 * 3) + cortada       # foto cortada al final de la imagen
    pos_cortada = len(crudo) - len(cortada)
    res = recuperar(guardar(tmp_path, crudo), tmp_path / "sal")
    assert [(r.tipo, r.origen) for r in res] == [
        ("JPG", "offset 0x1000"), ("PNG", f"offset 0x{200 * 512:X}"), ("NEF", f"offset 0x{300 * 512:X}"),
        ("JPG", f"offset 0x{pos_cortada:X}")]
    assert res[0].salida.read_bytes() == foto and res[0].estado == OK and res[0].salida.name == "REC_000008.JPG"
    assert res[1].salida.read_bytes() == png and res[1].estado == OK
    assert res[2].salida.read_bytes() == nef and res[2].estado == OK and "vista previa" in res[2].detalle
    assert res[3].estado == PARCIAL and res[3].salida.read_bytes() == cortada


def test_foto_destrozada_es_fallo_y_no_deja_archivo(tmp_path):
    foto = bytearray(hacer_jpeg(80))
    # se machaca la cabecera de la imagen (tablas y SOF) dejando marcas validas
    ini = foto.find(b"\xff\xc0")
    foto[ini + 4: ini + 12] = bytes(8)
    crudo = bytes(4096) + bytes(foto) + bytes(4096)
    res = recuperar(guardar(tmp_path, crudo), tmp_path / "sal")
    assert len(res) == 1 and res[0].estado == FALLO and res[0].salida is None and res[0].tam == 0
    assert res[0].detalle
    assert not (tmp_path / "sal").exists() or not list((tmp_path / "sal").iterdir())


def test_nunca_sobrescribe(tmp_path):
    v = ImagenFat("FAT16", 5000)
    foto = hacer_jpeg(90)
    v.archivo("DSCN0001.JPG", foto)
    img = guardar(tmp_path, v.bytes())
    sal = tmp_path / "sal"
    sal.mkdir()
    (sal / "DSCN0001.JPG").write_bytes(b"esto ya estaba aqui")
    r1 = recuperar(img, sal)
    r2 = recuperar(img, sal)
    assert (sal / "DSCN0001.JPG").read_bytes() == b"esto ya estaba aqui"
    assert r1[0].salida.name == "DSCN0001_1.JPG" and r2[0].salida.name == "DSCN0001_2.JPG"
    assert r1[0].salida.read_bytes() == foto == r2[0].salida.read_bytes()


def test_cancelar_no_deja_archivos_a_medias(tmp_path):
    v = ImagenFat("FAT32", 3000)
    for i in range(6):
        v.archivo(f"DSCN000{i}.JPG", hacer_jpeg(100 + i))
    img = guardar(tmp_path, v.bytes())
    cancel = Cancelador()

    def progreso(_f, texto):
        if texto.startswith("Guardando archivo 3"):
            cancel.cancelar()

    with pytest.raises(Cancelado):
        recuperar(img, tmp_path / "sal", progreso=progreso, cancel=cancel)
    quedan = sorted(p.name for p in (tmp_path / "sal").iterdir())
    assert quedan == ["DSCN0000.JPG", "DSCN0001.JPG"]
    # cancelado desde el principio
    with pytest.raises(Cancelado):
        recuperar(img, tmp_path / "sal3", cancel=cancel)


def test_modo_efimero_no_deja_nada(tmp_path):
    v = ImagenFat("FAT32", 3000)
    v.archivo("DSCN0001.JPG", hacer_jpeg(110))
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal", _efimero=True)
    assert len(res) == 1 and res[0].estado == OK and res[0].tam > 0
    assert list((tmp_path / "sal").iterdir()) == []


def test_entradas_invalidas(tmp_path):
    with pytest.raises(FileNotFoundError):
        recuperar(tmp_path / "no_existe.img", tmp_path / "sal")
    assert recuperar(guardar(tmp_path, b""), tmp_path / "sal") == []
    assert recuperar(guardar(tmp_path, bytes(100), "mini.img"), tmp_path / "sal") == []
    assert "JPG" in TIPOS_RECUPERABLES and "AVI" in TIPOS_RECUPERABLES
    assert set(TIPOS_RECUPERABLES) <= set(firmas.EXTENSIONES)


# --------------------------------------------------------------------------
# discos.py (sin tocar ningun disco real: el origen se sustituye por un archivo)
# --------------------------------------------------------------------------

class _OrigenConFallos:
    """Imita un disco con sectores ilegibles."""

    def __init__(self, datos: bytes, malos: set[int]) -> None:
        self.datos, self.malos, self.pos = datos, malos, 0

    def seek(self, pos):
        self.pos = pos

    def read(self, n):
        primero, ultimo = self.pos // 512, (self.pos + n - 1) // 512
        if any(s in self.malos for s in range(primero, ultimo + 1)):
            raise OSError("sector ilegible")
        return self.datos[self.pos: self.pos + n]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_crear_imagen_copia_y_reintenta_sector_a_sector(tmp_path, monkeypatch):
    datos = random.Random(1).randbytes(3 * 1024 * 1024 + 4096)
    malos = {5, 2100, 2101}
    monkeypatch.setattr(discos, "_abrir_origen", lambda d: _OrigenConFallos(datos, malos))
    disco = Disco(numero=9, nombre="Tarjeta de prueba", tam=len(datos), letras=["Q:"], removible=True)
    avisos = []
    r = discos.crear_imagen(disco, tmp_path / "copia.img", progreso=lambda f, t: avisos.append((f, t)))
    assert r["bytes"] == len(datos) and r["sectores_malos"] == [5, 2100, 2101] and r["segundos"] >= 0
    copia = (tmp_path / "copia.img").read_bytes()
    esperado = bytearray(datos)
    for s in malos:
        esperado[s * 512: (s + 1) * 512] = bytes(512)
    assert copia == bytes(esperado)
    assert avisos[-1][0] == 1.0 and "Copiando" in avisos[-1][1]
    assert "sectores_malos=3" in (tmp_path / "copia.img.log").read_text(encoding="utf-8")
    # no sobrescribe una imagen existente
    with pytest.raises(FileExistsError):
        discos.crear_imagen(disco, tmp_path / "copia.img")
    assert (tmp_path / "copia.img").read_bytes() == copia


def test_crear_imagen_cancelada_borra_la_parcial(tmp_path, monkeypatch):
    datos = bytes(8 * 1024 * 1024)
    monkeypatch.setattr(discos, "_abrir_origen", lambda d: _OrigenConFallos(datos, set()))
    disco = Disco(numero=9, nombre="Tarjeta", tam=len(datos), letras=[], removible=True)
    cancel = Cancelador()
    veces = []

    def progreso(f, _t):
        veces.append(f)
        cancel.cancelar()

    with pytest.raises(Cancelado):
        discos.crear_imagen(disco, tmp_path / "copia.img", progreso=progreso, cancel=cancel)
    assert veces and not (tmp_path / "copia.img").exists()


def test_crear_imagen_rechaza_lo_peligroso(tmp_path, monkeypatch):
    def prohibido(_d):
        raise AssertionError("no debia abrirse el disco")

    monkeypatch.setattr(discos, "_abrir_origen", prohibido)
    sistema = Disco(numero=0, nombre="Windows", tam=10 ** 9, letras=["C:"], removible=False, sistema=True)
    with pytest.raises(ValueError):
        discos.crear_imagen(sistema, tmp_path / "c.img")
    unidad = os.path.splitdrive(str(tmp_path.resolve()))[0].upper()
    mismo = Disco(numero=3, nombre="Tarjeta", tam=10 ** 6, letras=[unidad], removible=True)
    with pytest.raises(ValueError):
        discos.crear_imagen(mismo, tmp_path / "d.img")
    assert not list(tmp_path.glob("*.img"))


def test_ruta_de_dispositivo_y_conversion_de_filas():
    d = Disco(numero=2, nombre="x", tam=1, letras=[], removible=True)
    assert discos._ruta_dispositivo(d) == r"\\.\PhysicalDrive2"
    filas = [
        {"Numero": 1, "Nombre": "Lector SD", "Tam": 3909091328, "Bus": "USB", "Arranque": False, "Letras": "D:"},
        {"Numero": 0, "Nombre": "SSD", "Tam": 5 * 10 ** 11, "Bus": "NVMe", "Arranque": True, "Letras": ["C:"]},
    ]
    r = discos._a_discos(filas)
    assert [x.numero for x in r] == [0, 1]
    assert r[0].sistema and not r[0].removible
    assert not r[1].sistema and r[1].removible and r[1].letras == ["D:"] and r[1].tam == 3909091328


# --------------------------------------------------------------------------
# Regresion con la tarjeta Nikon real (3.9 GB)
# --------------------------------------------------------------------------

@pytest.mark.lento
def test_regresion_sd_nikon(tmp_path):
    if not IMAGEN_NIKON.exists():
        pytest.skip("no esta imagen/sd_nikon.img")
    antes = (IMAGEN_NIKON.stat().st_size, IMAGEN_NIKON.stat().st_mtime_ns)
    sal = tmp_path / "sal"
    try:
        # _efimero: cada archivo se escribe, se valida y se borra, para no ocupar 3 GB
        res = recuperar(IMAGEN_NIKON, sal, _efimero=True)
    finally:
        shutil.rmtree(sal, ignore_errors=True)
    jpg = [r for r in res if r.tipo == "JPG"]
    avi = [r for r in res if r.tipo == "AVI"]
    print("\nREGRESION NIKON:", {(r.tipo, r.estado) for r in res},
          "JPG", len(jpg), "AVI", [(r.tam, r.estado, r.salida.name if r.salida else None) for r in avi])
    assert len(jpg) == 116
    assert all(r.estado == OK for r in jpg), [(r.origen, r.detalle) for r in jpg if r.estado != OK]
    assert [r.tam for r in avi] == TAM_AVI_NIKON
    assert len(res) == 123, [(r.tipo, r.origen, r.estado) for r in res if r.tipo not in ("JPG", "AVI")]
    assert (IMAGEN_NIKON.stat().st_size, IMAGEN_NIKON.stat().st_mtime_ns) == antes
