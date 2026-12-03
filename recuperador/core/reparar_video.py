"""Reparacion y conversion de videos.

Reglas: el archivo origen solo se abre en lectura; nunca se sobrescribe nada
(tipos.ruta_unica); un resultado solo es OK si se decodifico entero sin errores
y dura lo que tenia que durar. Todo lo intermedio vive en una carpeta temporal
dentro de la carpeta de salida y se borra al terminar o al cancelar.

Tecnicas (en cascada):
  1. Contenedor integro -> remux sin recomprimir; si el codec no cabe en el
     formato destino se recomprime (H.264 crf 18 + AAC) y se avisa.
  2. AVI cortado o sin indice -> se recorren los trozos del 'movi' y se
     reescribe cabecera + idx1; alternativa ffmpeg tolerante; ultimo recurso
     para MJPEG: sacar los JPEG por firma.
  3. MP4/MOV/3GP sin 'moov' -> reconstruccion estilo untrunc con un video de
     referencia de la misma camara (o con SPS/PPS hallados en el propio archivo,
     o, en H.264, deducidos de los cuadros: adivinar_h264).
  4. 'moov' presente pero datos cortados -> ffmpeg tolerante, resultado PARCIAL.
  5. MKV/WEBM/TS/MTS -> ffmpeg tolerante.
"""
from __future__ import annotations

import io
import mmap
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from concurrent import futures as _futuros
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Optional

from . import seguridad
from .tipos import (FALLO, OK, PARCIAL, Cancelado, Cancelador, Diagnostico,
                    ProgresoCb, ResultadoArchivo, ruta_unica, sin_progreso)

try:
    from PIL import Image
except ImportError:      # sin Pillow los cuadros se cuentan con ffmpeg (menos exacto)
    Image = None         # type: ignore[assignment]

FORMATOS_SALIDA_VIDEO: list[str] = ["MP4", "MKV", "AVI", "MOV"]

_EXT = {"MP4": ".mp4", "MKV": ".mkv", "AVI": ".avi", "MOV": ".mov"}
_FAMILIA_MP4 = ("MP4", "MOV", "3GP")
_FORMATO_NATURAL = {"AVI": "AVI", "MP4": "MP4", "MOV": "MOV", "3GP": "MP4",
                    "MKV": "MKV", "WEBM": "MKV"}

# Codecs que cada contenedor acepta sin recomprimir (None = cualquiera).
_VIDEO_ADMITIDO = {
    "MP4": {"h264", "hevc", "mpeg4", "av1", "vp9", "mpeg2video"},
    "MOV": {"h264", "hevc", "mpeg4", "mjpeg", "prores", "dvvideo"},
    "AVI": {"mjpeg", "mpeg4", "msmpeg4v3", "msmpeg4v2", "dvvideo"},
    "MKV": None,
}
_AUDIO_ADMITIDO = {
    "MP4": {"aac", "mp3", "ac3", "eac3"},
    "MOV": {"aac", "mp3", "ac3", "alac", "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be"},
    "AVI": {"mp3", "ac3", "pcm_s16le", "pcm_u8"},
    "MKV": None,
}
_PCM_CRUDO = {"pcm_s16le": ("s16le", 2), "pcm_s16be": ("s16be", 2), "pcm_s24le": ("s24le", 3),
              "pcm_s24be": ("s24be", 3), "pcm_u8": ("u8", 1), "pcm_s8": ("s8", 1),
              "pcm_mulaw": ("mulaw", 1), "pcm_alaw": ("alaw", 1)}
_NOMBRE_CODEC = {"mjpeg": "MJPEG", "h264": "H.264", "hevc": "H.265", "mpeg4": "MPEG-4"}

_TOLERANTE = ["-fflags", "+genpts+discardcorrupt", "-err_detect", "ignore_err"]
_TOLERANTE_AVI = ["-fflags", "+genpts+igndts", "-err_detect", "ignore_err"]


# --------------------------------------------------------------------------
# utilidades generales
# --------------------------------------------------------------------------

def _ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _fmt(seg: float) -> str:
    """Segundos -> 'm:ss'."""
    seg = max(0, int(round(seg)))
    return f"{seg // 60}:{seg % 60:02d}"


def _dur(seg: float) -> str:
    """Duracion dicha como la dice la gente: '3 segundos', '2 min 05 s', '1 h 02 min'."""
    seg = max(0, int(round(seg)))
    if seg < 60:
        return f"{seg} segundo{'s' if seg != 1 else ''}"
    if seg < 3600:
        return f"{seg // 60} min {seg % 60:02d} s"
    return f"{seg // 3600} h {seg % 3600 // 60:02d} min"


def _tolerancia(esperada: float) -> float:
    return max(0.5, esperada * 0.03)


def _comprobar(cancel: Optional[Cancelador]) -> None:
    if cancel is not None:
        cancel.comprobar()


def _sub(progreso: ProgresoCb, a: float, b: float) -> ProgresoCb:
    """Progreso que ocupa el tramo [a, b] del progreso total."""
    def cb(f: float, m: str) -> None:
        progreso(a + (b - a) * min(1.0, max(0.0, f)), m)
    return cb


@dataclass
class _Corrida:
    codigo: int
    errores: list[str]
    cuadros: int = 0
    tiempo: float = 0.0


def _cerrar_tuberias(proc) -> None:
    """Cierra las tuberias de un proceso ya terminado (si no, Python avisa de que
    quedaron abiertas y Windows se queda con los manejadores hasta que pase el recolector)."""
    for tubo in (proc.stdin, proc.stdout, proc.stderr):
        if tubo is not None:
            try:
                tubo.close()
            except OSError:
                pass


def _ejecutar(args: list[str], *, duracion: Optional[float] = None,
              progreso: ProgresoCb = sin_progreso, mensaje: str = "",
              cancel: Optional[Cancelador] = None,
              parciales: tuple[Path, ...] = (), al_error=None) -> _Corrida:
    """Lanza ffmpeg sin ventana, informa progreso real y permite cancelar.

    Al cancelar mata el proceso, borra las salidas parciales y lanza Cancelado.
    `al_error(linea, segundos)` recibe TODAS las quejas de ffmpeg (la lista
    `errores` se queda en las 400 primeras) junto con el punto del video por el
    que iba en ese momento.
    """
    _comprobar(cancel)
    orden = [_ffmpeg(), "-hide_banner", "-nostdin", "-n", "-progress", "pipe:1", "-nostats", *args]
    banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(orden, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=banderas)
    cola: queue.Queue = queue.Queue()
    errores: list[str] = []
    corrida = _Corrida(0, errores)

    def leer_salida() -> None:
        for linea in proc.stdout:  # type: ignore[union-attr]
            cola.put(linea)
        cola.put(None)

    def leer_errores() -> None:
        for linea in proc.stderr:  # type: ignore[union-attr]
            texto = linea.decode("utf-8", "replace").strip()
            if texto:
                if len(errores) < 400:
                    errores.append(texto)
                if al_error is not None:
                    al_error(texto, corrida.tiempo)

    hilos = [threading.Thread(target=leer_salida, daemon=True),
             threading.Thread(target=leer_errores, daemon=True)]
    for h in hilos:
        h.start()
    try:
        while True:
            if cancel is not None and cancel.cancelado:
                raise Cancelado()
            try:
                linea = cola.get(timeout=0.1)
            except queue.Empty:
                continue
            if linea is None:
                break
            clave, _, valor = linea.decode("ascii", "replace").strip().partition("=")
            if clave == "frame":
                try:
                    corrida.cuadros = int(valor)
                except ValueError:
                    pass
            elif clave in ("out_time_us", "out_time_ms"):
                try:
                    corrida.tiempo = max(corrida.tiempo, int(valor) / 1e6)
                except ValueError:
                    pass
                if duracion and duracion > 0:
                    progreso(min(1.0, corrida.tiempo / duracion), mensaje)
        proc.wait()
    except BaseException:
        proc.kill()
        proc.wait()
        for h in hilos:
            h.join(timeout=2)
        _cerrar_tuberias(proc)
        for p in parciales:
            try:
                Path(p).unlink()
            except OSError:
                pass
        raise
    for h in hilos:
        h.join(timeout=5)
    _cerrar_tuberias(proc)
    corrida.codigo = proc.returncode
    return corrida


@dataclass
class _Info:
    legible: bool = False
    duracion: Optional[float] = None
    vcodec: Optional[str] = None
    acodec: Optional[str] = None
    fps: Optional[float] = None
    ancho: int = 0
    alto: int = 0
    frecuencia: int = 0
    canales: int = 0


def _info(ruta: Path, extra: Optional[list[str]] = None) -> _Info:
    """Datos basicos del archivo segun 'ffmpeg -i' (no hay ffprobe)."""
    orden = [_ffmpeg(), "-hide_banner", "-nostdin", *(extra or []), "-i", str(ruta)]
    banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        res = subprocess.run(orden, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, creationflags=banderas, timeout=120)
    except (subprocess.TimeoutExpired, OSError):
        return _Info()
    texto = res.stderr.decode("utf-8", "replace")
    info = _Info()
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", texto)
    if m:
        info.duracion = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for linea in texto.splitlines():
        if "Stream #" not in linea:
            continue
        if info.vcodec is None and " Video: " in linea and "attached pic" not in linea:
            m = re.search(r"Video: ([A-Za-z0-9_]+)", linea)
            if m:
                info.vcodec = m.group(1)
            m = re.search(r", (\d{2,5})x(\d{2,5})[ ,\[]|, (\d{2,5})x(\d{2,5})$", linea)
            if m:
                info.ancho = int(m.group(1) or m.group(3))
                info.alto = int(m.group(2) or m.group(4))
            m = re.search(r"([\d.]+) fps", linea)
            if m:
                info.fps = float(m.group(1))
        elif info.acodec is None and " Audio: " in linea:
            m = re.search(r"Audio: ([A-Za-z0-9_]+)", linea)
            if m:
                info.acodec = m.group(1)
            m = re.search(r"(\d+) Hz, ([^,]+)", linea)
            if m:
                info.frecuencia = int(m.group(1))
                disp = m.group(2).strip()
                if disp.startswith("mono"):
                    info.canales = 1
                elif disp.startswith("stereo"):
                    info.canales = 2
                else:
                    n = re.match(r"(\d+) channels", disp)
                    p = re.match(r"(\d+)\.(\d+)", disp)
                    info.canales = int(n.group(1)) if n else (int(p.group(1)) + int(p.group(2)) if p else 2)
    info.legible = info.vcodec is not None
    return info


@dataclass
class _Validacion:
    cuadros: int
    duracion: float
    errores: list[str]
    info: _Info


def _validar(ruta: Path, progreso: ProgresoCb = sin_progreso,
             cancel: Optional[Cancelador] = None, mensaje: str = "Comprobando el video") -> _Validacion:
    """Decodifica el archivo entero a la nada y cuenta cuadros y errores."""
    info = _info(ruta)
    if not info.legible:
        return _Validacion(0, 0.0, ["no se puede abrir"], info)
    c = _ejecutar(["-v", "error", "-i", str(ruta), "-map", "0:v:0", "-map", "0:a:0?", "-f", "null", "-"],
                  duracion=info.duracion, progreso=progreso, mensaje=mensaje, cancel=cancel)
    errores = list(c.errores)
    if c.codigo != 0 and not errores:
        errores.append("ffmpeg terminó con error")
    if info.fps and c.cuadros:
        dur = c.cuadros / info.fps
    else:
        dur = c.tiempo
    return _Validacion(c.cuadros, dur, errores, info)


# --------------------------------------------------------------------------
# deteccion por contenido
# --------------------------------------------------------------------------

def _detectar(ruta: Path) -> str:
    try:
        with open(ruta, "rb") as f:
            c = f.read(4096)
    except OSError:
        return "DESCONOCIDO"
    if len(c) < 12:
        return "DESCONOCIDO"
    if c[:4] == b"RIFF" and c[8:12] == b"AVI ":
        return "AVI"
    if c[4:8] == b"ftyp":
        marca = c[8:12]
        if marca == b"qt  ":
            return "MOV"
        if marca[:2] == b"3g":
            return "3GP"
        return "MP4"
    if c[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        tam = struct.unpack(">I", c[:4])[0]
        if tam in (0, 1) or tam >= 8:
            return "MOV"
    if c[:4] == b"\x1a\x45\xdf\xa3":
        return "WEBM" if b"webm" in c[:64] else "MKV"
    if len(c) >= 377 and c[0] == 0x47 and c[188] == 0x47 and c[376] == 0x47:
        return "TS"
    if len(c) >= 389 and c[4] == 0x47 and c[196] == 0x47 and c[388] == 0x47:
        return "MTS"
    if c[:4] == b"\x00\x00\x01\xba":
        return "MPG"
    if c[:3] == b"FLV":
        return "FLV"
    if c[:4] == b"\x30\x26\xb2\x75":
        return "WMV"
    return "DESCONOCIDO"


def es_video(ruta: Path) -> bool:
    """True si el contenido (no la extension) es de un video conocido."""
    return _detectar(Path(ruta)) != "DESCONOCIDO"


# --------------------------------------------------------------------------
# conversion + validacion (pieza comun de todas las tecnicas)
# --------------------------------------------------------------------------

@dataclass
class _Cand:
    ruta: Path
    cuadros: int
    duracion: float
    errores: list[str]
    con_audio: bool
    origen_malo: bool = False     # ffmpeg se quejo al leer el original (aunque la salida quede limpia)
    avisos: list[str] = field(default_factory=list)
    perdidas: list[str] = field(default_factory=list)
    sustituidos: int = 0          # cuadros dañados que se cambiaron por una copia del anterior
    medido_sano: bool = False     # tras sustituir: el resultado se midio y no le queda ni un cuadro dañado
    tramo_perdido: bool = False   # lo sustituido no eran cuadros sueltos: se perdio un tramo de verdad
    instantes: list[float] = field(default_factory=list)   # donde estaban (segundos)
    tramo_largo: float = 0.0      # segundos de la racha mas larga de cuadros sustituidos seguidos


def _args_codecs(formato: str, vcodec: Optional[str], acodec: Optional[str],
                 recod_v: bool, recod_a: bool) -> list[str]:
    args: list[str] = []
    if recod_v:
        if formato == "AVI":
            args += ["-c:v", "mpeg4", "-q:v", "2"]
        else:
            args += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                     "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2"]
    else:
        args += ["-c:v", "copy"]
        if vcodec == "hevc" and formato in ("MP4", "MOV"):
            args += ["-tag:v", "hvc1"]
    if recod_a:
        if formato == "AVI":
            args += ["-c:a", "libmp3lame", "-q:a", "2"]
        else:
            args += ["-c:a", "aac", "-b:a", "192k"]
    else:
        args += ["-c:a", "copy"]
    if formato in ("MP4", "MOV"):
        args += ["-movflags", "+faststart"]
    return args


def _generar(tmp: Path, entradas: list[list[str]], formato: str, vcodec: Optional[str],
             acodec: Optional[str], *, duracion: Optional[float], progreso: ProgresoCb,
             cancel: Optional[Cancelador], forzar_v: bool = False, forzar_a: bool = False,
             mapa_audio: Optional[str] = "0:a:0?", avisar: bool = True) -> Optional[_Cand]:
    """Convierte al formato pedido y valida decodificando. None si no sale nada util."""
    adm_v, adm_a = _VIDEO_ADMITIDO[formato], _AUDIO_ADMITIDO[formato]
    cabe_v = vcodec is not None and (adm_v is None or vcodec in adm_v)
    cabe_a = acodec is None or adm_a is None or acodec in adm_a
    planes = [(forzar_v or not cabe_v, forzar_a or not cabe_a)]
    if planes[0] != (True, True):
        planes.append((True, True))
    mejor: Optional[_Cand] = None
    origen_malo = False
    for n, (rv, ra) in enumerate(planes):
        salida = ruta_unica(tmp, f"cand{_EXT[formato]}")
        args: list[str] = ["-v", "error"]
        for e in entradas:
            args += e
        args += ["-map", "0:v:0"]
        if mapa_audio:
            args += ["-map", mapa_audio]
        args += ["-sn", "-dn", "-map_metadata", "0"]
        args += _args_codecs(formato, vcodec, acodec, rv, ra)
        args.append(str(salida))
        corrida = _ejecutar(args, duracion=duracion, progreso=_sub(progreso, 0.0, 0.65),
                            mensaje="Volviendo a comprimir el video" if rv else "Guardando el video",
                            cancel=cancel, parciales=(salida,))
        if not salida.exists() or salida.stat().st_size == 0:
            continue
        val = _validar(salida, _sub(progreso, 0.65, 1.0), cancel)
        if val.cuadros <= 0:
            salida.unlink(missing_ok=True)
            continue
        # Recomprimir "lava" los daños (la salida decodifica limpia aunque el original no):
        # por eso las quejas de ffmpeg al leer el original tambien cuentan.
        origen_malo = origen_malo or bool(corrida.errores) or bool(val.errores)
        cand = _Cand(salida, val.cuadros, val.duracion, val.errores, val.info.acodec is not None,
                     origen_malo)
        if avisar:
            if rv and not forzar_v and not cabe_v and vcodec:
                destino = "MPEG-4" if formato == "AVI" else "H.264"
                cand.avisos.append(
                    f"Para guardarlo como {formato} hubo que volver a comprimir la imagen, con alta calidad: "
                    f"ese formato no admite la manera en que la cámara grabó el video "
                    f"(dato técnico: se recomprimió de {_NOMBRE_CODEC.get(vcodec, vcodec)} a {destino}).")
            elif rv and n > 0:
                cand.avisos.append("No se pudo copiar el video tal cual: se volvió a comprimir con alta "
                                   "calidad.")
            if ra and acodec and not cabe_a:
                cand.avisos.append("El sonido se volvió a comprimir para que quepa en el formato elegido.")
        if mejor is None or (not cand.errores and mejor.errores) or cand.cuadros > mejor.cuadros:
            mejor = cand
        if not cand.errores:
            break
    if mejor is not None:
        mejor.origen_malo = origen_malo
    return mejor


def _mejor(a: Optional[_Cand], b: Optional[_Cand]) -> Optional[_Cand]:
    if a is None:
        return b
    if b is None:
        return a
    if abs(a.cuadros - b.cuadros) <= max(2, a.cuadros // 100):
        if bool(a.errores) != bool(b.errores):
            return b if a.errores else a
        if a.origen_malo != b.origen_malo:
            return b if a.origen_malo else a
        if a.con_audio != b.con_audio:
            return a if a.con_audio else b
    return a if a.cuadros >= b.cuadros else b


# --------------------------------------------------------------------------
# AVI
# --------------------------------------------------------------------------

_INTRA = {b"MJPG", b"mjpg", b"dvsd", b"DVSD", b"\0\0\0\0", b"DIB ", b"AVRn", b"jpeg", b"JPEG"}
_RE_TROZO = re.compile(rb"[0-9][0-9](?:dc|db|wb)")
_RE_TROZO_TODO = re.compile(rb"[0-9][0-9](?:dc|db|wb|pc|tx)")


@dataclass
class _Avi:
    hdrl: bytes
    flujos: list[dict]
    cuadros_cab: int
    fps: float
    movi_ini: int
    truncado: bool
    con_indice: bool

    @property
    def video(self) -> Optional[int]:
        for i, fl in enumerate(self.flujos):
            if fl["tipo"] == b"vids":
                return i
        return None

    @property
    def intra(self) -> bool:
        v = self.video
        return v is not None and (self.flujos[v]["compresion"] in _INTRA
                                  or self.flujos[v]["manejador"] in _INTRA - {b"\0\0\0\0"})

    @property
    def mjpeg(self) -> bool:
        v = self.video
        return v is not None and b"mjpg" in (self.flujos[v]["compresion"].lower(),
                                             self.flujos[v]["manejador"].lower())


def _leer_avi(ruta: Path) -> Optional[_Avi]:
    """Lee la cabecera del AVI y comprueba si esta cortado o sin indice."""
    tam = ruta.stat().st_size
    with open(ruta, "rb") as f:
        cab = f.read(min(tam, 1 << 20))
        if len(cab) < 12 or cab[:4] != b"RIFF" or cab[8:12] != b"AVI ":
            return None
        riff_tam = struct.unpack_from("<I", cab, 4)[0]
        hdrl = None
        movi_pos = movi_tam = None
        p = 12
        while p + 12 <= len(cab):
            cc = cab[p:p + 4]
            sz = struct.unpack_from("<I", cab, p + 4)[0]
            if cc == b"LIST":
                lt = cab[p + 8:p + 12]
                if lt == b"hdrl" and p + 8 + sz <= len(cab):
                    hdrl = cab[p:p + 8 + sz]
                elif lt == b"movi":
                    movi_pos, movi_tam = p, sz
                    break
            elif not re.fullmatch(rb"[\x20-\x7e]{4}", cc):
                break
            p += 8 + sz + (sz & 1)
        if hdrl is None or movi_pos is None:
            return None
        flujos: list[dict] = []
        usec = total = total_odml = 0
        indx = False
        fin = len(hdrl)
        p = 12
        while p + 8 <= fin:
            cc = hdrl[p:p + 4]
            sz = struct.unpack_from("<I", hdrl, p + 4)[0]
            if cc == b"avih" and sz >= 24:
                usec, total = struct.unpack_from("<I", hdrl, p + 8)[0], struct.unpack_from("<I", hdrl, p + 24)[0]
            elif cc == b"LIST" and hdrl[p + 8:p + 12] == b"strl":
                q, qf = p + 12, min(fin, p + 8 + sz)
                fl = None
                while q + 8 <= qf:
                    c2 = hdrl[q:q + 4]
                    s2 = struct.unpack_from("<I", hdrl, q + 4)[0]
                    if c2 == b"strh" and s2 >= 48:
                        d = q + 8
                        fl = {"tipo": hdrl[d:d + 4], "manejador": hdrl[d + 4:d + 8],
                              "escala": struct.unpack_from("<I", hdrl, d + 20)[0],
                              "ritmo": struct.unpack_from("<I", hdrl, d + 24)[0],
                              "longitud": struct.unpack_from("<I", hdrl, d + 32)[0],
                              "tam_muestra": struct.unpack_from("<I", hdrl, d + 44)[0],
                              "compresion": b"", "alineacion": 1}
                        flujos.append(fl)
                    elif c2 == b"strf" and fl is not None:
                        d = q + 8
                        if fl["tipo"] == b"vids" and s2 >= 20:
                            fl["compresion"] = hdrl[d + 16:d + 20]
                            fl["ancho"] = abs(struct.unpack_from("<i", hdrl, d + 4)[0])
                            fl["alto"] = abs(struct.unpack_from("<i", hdrl, d + 8)[0])
                        elif fl["tipo"] == b"auds" and s2 >= 14:
                            fl["formato"] = struct.unpack_from("<H", hdrl, d)[0]
                            fl["alineacion"] = max(1, struct.unpack_from("<H", hdrl, d + 12)[0])
                    elif c2 == b"indx":
                        indx = True
                    q += 8 + s2 + (s2 & 1)
            elif cc == b"LIST" and hdrl[p + 8:p + 12] == b"odml":
                d = hdrl.find(b"dmlh", p + 12, min(fin, p + 8 + sz))
                if d >= 0 and d + 12 <= fin:
                    total_odml = struct.unpack_from("<I", hdrl, d + 8)[0]
            p += 8 + sz + (sz & 1)
        if not flujos:
            return None
        fps = 0.0
        cuadros_cab = max(total, total_odml)
        for fl in flujos:
            if fl["tipo"] == b"vids":
                if fl["escala"] and fl["ritmo"]:
                    fps = fl["ritmo"] / fl["escala"]
                cuadros_cab = max(cuadros_cab, fl["longitud"])
                break
        if not (0.5 <= fps <= 1000):
            fps = 1e6 / usec if usec and 0.5 <= 1e6 / usec <= 1000 else 30.0
        if cuadros_cab > 100_000_000:
            cuadros_cab = 0
        # cortado / indice
        movi_fin = movi_pos + 8 + movi_tam
        truncado = movi_tam < 4 or movi_fin > tam
        con_indice = indx
        if not truncado:
            f.seek(movi_fin + (movi_fin & 1))
            c8 = f.read(8)
            if c8[:4] == b"idx1" and len(c8) == 8:
                # un indice a medias no cuenta como indice
                con_indice = f.tell() + struct.unpack_from("<I", c8, 4)[0] <= tam + 1
            elif not indx and 8 + riff_tam > tam + 1:
                con_indice = False
            pos = 8 + riff_tam + (riff_tam & 1)
            while pos + 12 <= tam:
                f.seek(pos)
                c12 = f.read(12)
                if c12[:4] != b"RIFF" or c12[8:12] != b"AVIX":
                    break
                sz = struct.unpack_from("<I", c12, 4)[0]
                if pos + 8 + sz > tam + 1:
                    truncado = True
                    break
                pos += 8 + sz + (sz & 1)
    return _Avi(hdrl, flujos, cuadros_cab, fps, movi_pos + 12, truncado, con_indice)


def _cabecera_plausible(m, x: int, fin: int) -> bool:
    if x >= fin - 8:
        return True
    cc = m[x:x + 4]
    return bool(_RE_TROZO_TODO.fullmatch(cc)) or cc in (b"LIST", b"RIFF", b"idx1", b"JUNK") or cc[:2] == b"ix"


def _recorrer_avi(m, avi: _Avi, fin: int, cancel: Optional[Cancelador],
                  huecos: Optional[list] = None):
    """Recorre los trozos del 'movi' hasta donde sean validos.

    Devuelve (lista de (fourcc, pos_datos, tam), bytes perdidos, cortado).
    Si se pasa `huecos`, se le añade por cada tramo ilegible
    (cuantos trozos iban antes, inicio, fin, es_el_final).
    """
    trozos: list[tuple[bytes, int, int]] = []
    perdidos = 0
    cortado = False
    nfl = len(avi.flujos)
    p = avi.movi_ini
    vueltas = 0
    while p + 8 <= fin:
        vueltas += 1
        if vueltas % 2000 == 0:
            _comprobar(cancel)
        cc = m[p:p + 4]
        sz = struct.unpack_from("<I", m, p + 4)[0]
        if cc == b"LIST" and m[p + 8:p + 12] in (b"rec ", b"movi"):
            p += 12
            continue
        if cc == b"RIFF" and m[p + 8:p + 12] == b"AVIX":
            p += 12
            continue
        if cc in (b"idx1", b"JUNK") or (cc[:2] == b"ix" and cc[2:].isdigit()):
            if p + 8 + sz > fin:
                break
            p += 8 + sz + (sz & 1)
            continue
        if _RE_TROZO_TODO.fullmatch(cc) and int(cc[:2]) < nfl:
            fin_datos = p + 8 + sz
            if fin_datos > fin:
                # ultimo trozo cortado: el sonido sin comprimir se aprovecha, el cuadro no
                fl = avi.flujos[int(cc[:2])]
                if cc[2:] == b"wb" and fl["tam_muestra"] and sz < (1 << 28):
                    util = (fin - p - 8) // fl["alineacion"] * fl["alineacion"]
                    if util > 0:
                        trozos.append((cc, p + 8, util))
                cortado = True
                break
            sig = fin_datos + (sz & 1)
            if _cabecera_plausible(m, sig, fin):
                trozos.append((cc, p + 8, sz))
                p = sig
                continue
            if _cabecera_plausible(m, fin_datos, fin):
                trozos.append((cc, p + 8, sz))
                p = fin_datos
                continue
        # trozo invalido: buscar donde vuelve a haber datos buenos
        q = p + 1
        hallado = -1
        while True:
            mt = _RE_TROZO.search(m, q, fin)
            if mt is None:
                break
            x = mt.start()
            if x + 8 <= fin and int(m[x:x + 2]) < nfl:
                s2 = struct.unpack_from("<I", m, x + 4)[0]
                f2 = x + 8 + s2
                if f2 <= fin and (_cabecera_plausible(m, f2 + (s2 & 1), fin) or _cabecera_plausible(m, f2, fin)):
                    hallado = x
                    break
            q = x + 1
            _comprobar(cancel)
        if hallado < 0:
            perdidos += fin - p
            cortado = True
            if huecos is not None:
                huecos.append((len(trozos), p, fin, True))
            break
        perdidos += hallado - p
        if huecos is not None:
            huecos.append((len(trozos), p, hallado, False))
        p = hallado
    return trozos, perdidos, cortado


def _parchear_hdrl(hdrl: bytes, cuadros: int, longitudes: list[int]) -> bytes:
    b = bytearray(hdrl)
    fin = len(b)
    p = 12
    n = -1
    while p + 8 <= fin:
        cc = bytes(b[p:p + 4])
        sz = struct.unpack_from("<I", b, p + 4)[0]
        if cc == b"avih" and sz >= 24:
            banderas = struct.unpack_from("<I", b, p + 20)[0]
            struct.pack_into("<I", b, p + 20, (banderas | 0x10) & ~0x20 & 0xFFFFFFFF)
            struct.pack_into("<I", b, p + 24, cuadros)
        elif cc == b"LIST" and bytes(b[p + 8:p + 12]) == b"strl":
            q, qf = p + 12, min(fin, p + 8 + sz)
            while q + 8 <= qf:
                c2 = bytes(b[q:q + 4])
                s2 = struct.unpack_from("<I", b, q + 4)[0]
                if c2 == b"strh" and s2 >= 48:
                    n += 1
                    if n < len(longitudes):
                        struct.pack_into("<I", b, q + 8 + 32, longitudes[n])
                elif c2 == b"indx":
                    b[q:q + 4] = b"JUNK"
                q += 8 + s2 + (s2 & 1)
        elif cc == b"LIST" and bytes(b[p + 8:p + 12]) == b"odml":
            b[p:p + 4] = b"JUNK"
        p += 8 + sz + (sz & 1)
    return bytes(b)


def _volcar_avi(m, avi: _Avi, trozos: list, destino: Path, cancel: Optional[Cancelador] = None,
                progreso: ProgresoCb = sin_progreso) -> Optional[int]:
    """Escribe en `destino` un AVI nuevo con esos trozos (fourcc, pos_datos, tam) leidos de
    `m`, cabeceras corregidas e indice idx1 coherente. Los datos se copian tal cual, sin
    recomprimir. Devuelve los cuadros de video escritos o None si no se puede."""
    cuentas = [0] * len(avi.flujos)
    octetos = [0] * len(avi.flujos)
    for cc, _pos, sz in trozos:
        i = int(cc[:2])
        if cc[2:] in (b"dc", b"db", b"wb"):
            cuentas[i] += 1
            octetos[i] += sz
    cuadros = cuentas[avi.video]
    if cuadros == 0:
        return None
    longitudes = []
    for i, fl in enumerate(avi.flujos):
        if fl["tipo"] == b"auds" and fl["tam_muestra"]:
            longitudes.append(octetos[i] // fl["tam_muestra"])
        else:
            longitudes.append(cuentas[i])
    hdrl = _parchear_hdrl(avi.hdrl, cuadros, longitudes)
    movi_tam = 4 + sum(8 + sz + (sz & 1) for _c, _p, sz in trozos)
    idx_tam = 16 * len(trozos)
    riff_tam = 4 + len(hdrl) + 8 + movi_tam + 8 + idx_tam
    if riff_tam > 0xFFFFFF00:
        return None   # no cabe en un solo RIFF; se usara la via de ffmpeg
    total = max(1, len(trozos))
    try:
        with open(destino, "xb") as out:
            out.write(b"RIFF" + struct.pack("<I", riff_tam) + b"AVI ")
            out.write(hdrl)
            out.write(b"LIST" + struct.pack("<I", movi_tam) + b"movi")
            indice = bytearray()
            desp = 4
            for n, (cc, pos, sz) in enumerate(trozos):
                if n % 500 == 0:
                    _comprobar(cancel)
                    progreso(n / total, "Guardando el video")
                out.write(cc + struct.pack("<I", sz))
                out.write(m[pos:pos + sz])
                if sz & 1:
                    out.write(b"\0")
                indice += cc + struct.pack("<III", 0x10, desp, sz)
                desp += 8 + sz + (sz & 1)
            out.write(b"idx1" + struct.pack("<I", idx_tam))
            out.write(indice)
    except BaseException:
        Path(destino).unlink(missing_ok=True)
        raise
    return cuadros


def _reconstruir_avi(ruta: Path, destino: Path, cancel: Optional[Cancelador] = None,
                     avi: Optional[_Avi] = None) -> Optional[dict]:
    """Escribe en `destino` un AVI nuevo con cabeceras corregidas e indice idx1.

    Devuelve {"cuadros", "perdidos", "cortado"} o None si no se puede.
    """
    avi = avi or _leer_avi(ruta)
    if avi is None or avi.video is None:
        return None
    tam = ruta.stat().st_size
    with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        trozos, perdidos, cortado = _recorrer_avi(m, avi, tam, cancel)
        cuadros = _volcar_avi(m, avi, trozos, destino, cancel)
    if not cuadros:
        return None
    return {"cuadros": cuadros, "perdidos": perdidos, "cortado": cortado}


# --------------------------------------------------------------------------
# JPEG por firma (ultimo recurso para MJPEG)
# --------------------------------------------------------------------------

def _inicio_escaneo_jpeg(m, a: int, fin: int) -> Optional[int]:
    """Posicion del marcador SOS de un JPEG que empieza en `a`, o None si no lo parece."""
    p = a + 2
    for _ in range(64):
        if p + 4 > fin or m[p] != 0xFF:
            return None
        marca = m[p + 1]
        if marca == 0xDA:
            return p
        if marca in (0xD8, 0xD9, 0x00, 0xFF) or 0xD0 <= marca <= 0xD7:
            return None
        largo = (m[p + 2] << 8) | m[p + 3]
        if largo < 2:
            return None
        p += 2 + largo
    return None


def _extraer_jpegs(ruta: Path, destino: Path, cancel: Optional[Cancelador] = None,
                   ini: int = 0, fin: Optional[int] = None) -> int:
    """Copia a `destino`, uno tras otro, los cuadros JPEG completos hallados por firma."""
    n = 0
    with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m, \
            open(destino, "xb") as out:
        fin = len(m) if fin is None else fin
        p = ini
        while True:
            if n % 200 == 0:
                _comprobar(cancel)
            a = m.find(b"\xff\xd8\xff", p, fin)
            if a < 0:
                break
            s = _inicio_escaneo_jpeg(m, a, fin)
            if s is None:
                p = a + 2
                continue
            b = m.find(b"\xff\xd9", s, min(fin, s + (64 << 20)))
            if b < 0:
                break
            otro = m.find(b"\xff\xd8\xff", s, b)
            if otro >= 0:          # cuadro roto: empieza otro antes de que acabe
                p = otro
                continue
            out.write(m[a:b + 2])
            n += 1
            p = b + 2
    return n


def _cand_jpegs(ruta: Path, tmp: Path, formato: str, fps: float, progreso: ProgresoCb,
                cancel: Optional[Cancelador]) -> Optional[_Cand]:
    crudo = tmp / "cuadros.mjpeg"
    crudo.unlink(missing_ok=True)
    progreso(0.02, "Buscando cuadros sueltos")
    n = _extraer_jpegs(ruta, crudo, cancel)
    if n < 2:
        return None
    cand = _generar(tmp, [["-f", "mjpeg", "-framerate", f"{fps:.6g}", "-i", str(crudo)]], formato,
                    "mjpeg", None, duracion=n / fps, progreso=_sub(progreso, 0.05, 1.0), cancel=cancel,
                    mapa_audio=None)
    if cand is not None:
        cand.perdidas.append("video sin sonido (solo se pudieron rescatar las imágenes)")
    return cand


# --------------------------------------------------------------------------
# MP4 / MOV / 3GP: estructura
# --------------------------------------------------------------------------

_RE_ATOMO = re.compile(rb"[A-Za-z0-9 _\xa9\-]{4}")


@dataclass
class _Mp4:
    tam: int
    atomos: list[tuple[bytes, int, int, int, bool]]   # tipo, pos, cabecera, tamano, completo
    moov: Optional[tuple[int, int]]                    # (pos, tam) si esta completo
    datos_ini: int
    datos_fin: int
    mdat_cortado: bool
    ftyp: bytes


def _analizar_mp4(ruta: Path) -> _Mp4:
    tam = ruta.stat().st_size
    atomos = []
    ftyp = b""
    with open(ruta, "rb") as f:
        p = 0
        while p + 8 <= tam:
            f.seek(p)
            c = f.read(16)
            t = struct.unpack_from(">I", c, 0)[0]
            tipo = c[4:8]
            cab = 8
            if t == 1 and len(c) >= 16:
                t = struct.unpack_from(">Q", c, 8)[0]
                cab = 16
            elif t == 0:
                t = tam - p
            if not _RE_ATOMO.fullmatch(tipo) or t < cab:
                break
            completo = p + t <= tam
            atomos.append((tipo, p, cab, t, completo))
            if tipo == b"ftyp" and completo and t <= 4096:
                f.seek(p)
                ftyp = f.read(t)
            if not completo:
                break
            p += t
        fin_recorrido = p
    moov = None
    for tipo, pos, cab, t, completo in atomos:
        if tipo == b"moov" and completo:
            moov = (pos, t)
    mdats = [a for a in atomos if a[0] == b"mdat"]
    if mdats:
        datos_ini = mdats[0][1] + mdats[0][2]
        ultimo = mdats[-1]
        datos_fin = min(tam, ultimo[1] + ultimo[3])
        if moov is None:
            # sin moov no hay de quien fiarse: se aprovecha hasta el final del archivo
            datos_fin = tam
            for tipo, pos, cab, t, completo in atomos:
                if tipo == b"moov" and not completo and pos > datos_ini:
                    datos_fin = pos
        mdat_cortado = any(not a[4] for a in mdats)
    else:
        datos_ini = 0
        for tipo, pos, cab, t, completo in atomos:
            if tipo in (b"ftyp", b"wide", b"free", b"skip") and completo:
                datos_ini = pos + t
            else:
                break
        datos_fin = tam
        mdat_cortado = fin_recorrido < tam
    return _Mp4(tam, atomos, moov, datos_ini, datos_fin, mdat_cortado, ftyp)


def _hijos(b: bytes, ini: int, fin: int):
    """Atomos hijos dentro de b[ini:fin]: (tipo, ini_contenido, fin, pos_atomo)."""
    p = ini
    while p + 8 <= fin:
        t = struct.unpack_from(">I", b, p)[0]
        tipo = b[p + 4:p + 8]
        cab = 8
        if t == 1 and p + 16 <= fin:
            t = struct.unpack_from(">Q", b, p + 8)[0]
            cab = 16
        elif t == 0:
            t = fin - p
        if t < cab or p + t > fin:
            return
        yield tipo, p + cab, p + t, p
        p += t


def _hijo(b: bytes, ini: int, fin: int, *camino: bytes):
    for nombre in camino:
        for tipo, i, f, pos in _hijos(b, ini, fin):
            if tipo == nombre:
                ini, fin = i, f
                break
        else:
            return None
    return ini, fin


def _tabla_muestras(b: bytes, ini: int, fin: int, limite: int = 400):
    """(lista de (posicion, tamano) de las primeras muestras, tamano maximo de muestra)."""
    stsz = _hijo(b, ini, fin, b"stsz")
    stsc = _hijo(b, ini, fin, b"stsc")
    stco = _hijo(b, ini, fin, b"stco")
    co64 = _hijo(b, ini, fin, b"co64")
    if not stsz or not stsc or not (stco or co64):
        return [], 0
    fijo, n = struct.unpack_from(">II", b, stsz[0] + 4)
    if fijo:
        tams = None
        maximo = fijo
    else:
        n = min(n, (stsz[1] - stsz[0] - 12) // 4)
        tams = struct.unpack_from(f">{n}I", b, stsz[0] + 12)
        maximo = max(tams) if tams else 0
    if stco:
        nc = min(struct.unpack_from(">I", b, stco[0] + 4)[0], (stco[1] - stco[0] - 8) // 4)
        pos_trozos = struct.unpack_from(f">{nc}I", b, stco[0] + 8)
    else:
        nc = min(struct.unpack_from(">I", b, co64[0] + 4)[0], (co64[1] - co64[0] - 8) // 8)
        pos_trozos = struct.unpack_from(f">{nc}Q", b, co64[0] + 8)
    ne = min(struct.unpack_from(">I", b, stsc[0] + 4)[0], (stsc[1] - stsc[0] - 8) // 12)
    reglas = [struct.unpack_from(">III", b, stsc[0] + 8 + 12 * i) for i in range(ne)]
    muestras: list[tuple[int, int]] = []
    k = 0
    for i, (primero, por_trozo, _d) in enumerate(reglas):
        ultimo = reglas[i + 1][0] - 1 if i + 1 < ne else nc
        for trozo in range(primero, ultimo + 1):
            if trozo > nc:
                break
            pos = pos_trozos[trozo - 1]
            for _ in range(por_trozo):
                if k >= n or len(muestras) >= limite:
                    return muestras, maximo
                t = fijo if tams is None else tams[k]
                muestras.append((pos, t))
                pos += t
                k += 1
    return muestras, maximo


class _NoSirve(Exception):
    """La referencia (o el propio archivo) no sirve para reconstruir; el texto es para el usuario."""


@dataclass
class _Ref:
    codec: str                       # "h264" | "hevc"
    cabeceras: list[bytes]           # VPS/SPS/PPS
    fps: Optional[str] = None
    max_nal: int = 0xFFFFFF
    inicios_video: set = field(default_factory=set)
    audio: Optional[str] = None      # nombre de codec segun ffmpeg
    frecuencia: int = 0
    canales: int = 0
    stsd_audio: bytes = b""
    escala_audio: int = 0
    inicios_audio: set = field(default_factory=set)
    ftyp: bytes = b""
    validar: Optional[object] = None  # f(nal) -> bool: cabecera de corte coherente con los ajustes


def _leer_referencia(ruta: Path) -> _Ref:
    """Saca de un video sano la configuracion necesaria para reconstruir otro.

    Si la referencia esta cortada o dañada lanza _NoSirve (con texto para el
    usuario): nunca una excepcion tecnica que tumbe la reparacion.
    """
    try:
        return _leer_referencia_sin_red(ruta)
    except (IndexError, struct.error, TypeError, ValueError, OverflowError, ZeroDivisionError, OSError):
        raise _NoSirve("El video de referencia está dañado o incompleto; hace falta uno que "
                       "se reproduzca bien, grabado con la misma cámara.")


def _leer_referencia_sin_red(ruta: Path) -> _Ref:
    try:
        est = _analizar_mp4(ruta)
    except OSError:
        raise _NoSirve("No se pudo leer el video de referencia.")
    if est.moov is None or est.moov[1] > (256 << 20):
        raise _NoSirve("El video de referencia también está dañado; hace falta uno que se reproduzca bien.")
    with open(ruta, "rb") as f:
        f.seek(est.moov[0])
        b = f.read(est.moov[1])
        cont = _hijo(b, 0, len(b), b"moov")
        if cont is None:
            raise _NoSirve("El video de referencia está dañado o incompleto; hace falta uno que "
                           "se reproduzca bien, grabado con la misma cámara.")
        ref: Optional[_Ref] = None
        audio_hecho = False
        info = _info(ruta)
        for tipo, ti, tf, _p in _hijos(b, *cont):
            if tipo != b"trak":
                continue
            hdlr = _hijo(b, ti, tf, b"mdia", b"hdlr")
            mdhd = _hijo(b, ti, tf, b"mdia", b"mdhd")
            stbl = _hijo(b, ti, tf, b"mdia", b"minf", b"stbl")
            if not hdlr or not mdhd or not stbl:
                continue
            manejador = b[hdlr[0] + 8:hdlr[0] + 12]
            escala = struct.unpack_from(">I", b, mdhd[0] + (20 if b[mdhd[0]] == 1 else 12))[0]
            stsd = None
            for t2, i2, f2, p2 in _hijos(b, *stbl):
                if t2 == b"stsd":
                    stsd = (p2, i2, f2)
            if stsd is None:
                continue
            fourcc = b[stsd[1] + 12:stsd[1] + 16]
            muestras, maximo = _tabla_muestras(b, *stbl)
            if manejador == b"vide" and ref is None:
                if fourcc in (b"avc1", b"avc3"):
                    c = b.find(b"avcC", stsd[1], stsd[2])
                    if c < 0:
                        continue
                    d = c + 4
                    if (b[d + 4] & 3) != 3:
                        raise _NoSirve("El video de referencia usa una variante que este programa no sabe reconstruir.")
                    cabs = []
                    q = d + 6
                    for _ in range(b[d + 5] & 0x1F):
                        L = struct.unpack_from(">H", b, q)[0]
                        cabs.append(b[q + 2:q + 2 + L])
                        q += 2 + L
                    npps = b[q]
                    q += 1
                    for _ in range(npps):
                        L = struct.unpack_from(">H", b, q)[0]
                        cabs.append(b[q + 2:q + 2 + L])
                        q += 2 + L
                    ref = _Ref("h264", cabs)
                elif fourcc in (b"hvc1", b"hev1"):
                    c = b.find(b"hvcC", stsd[1], stsd[2])
                    if c < 0:
                        continue
                    d = c + 4
                    if (b[d + 21] & 3) != 3:
                        raise _NoSirve("El video de referencia usa una variante que este programa no sabe reconstruir.")
                    cabs = []
                    q = d + 23
                    for _ in range(b[d + 22]):
                        nn = struct.unpack_from(">H", b, q + 1)[0]
                        q += 3
                        for _ in range(nn):
                            L = struct.unpack_from(">H", b, q)[0]
                            cabs.append(b[q + 2:q + 2 + L])
                            q += 2 + L
                    ref = _Ref("hevc", cabs)
                else:
                    continue
                ref.max_nal = min(0xFFFFFF, max(8 * maximo, 4 << 20))
                for pos, t in muestras:
                    if t >= 5:
                        f.seek(pos + 4)
                        byte = f.read(1)
                        if len(byte) == 1:      # muestra fuera del archivo: referencia cortada
                            ref.inicios_video.add(byte[0])
                # cuadros por segundo exactos segun la tabla de tiempos
                stts = _hijo(b, *stbl, b"stts")
                if stts:
                    ne = min(struct.unpack_from(">I", b, stts[0] + 4)[0], (stts[1] - stts[0] - 8) // 8)
                    nm = dt = 0
                    for i in range(ne):
                        cnt, delta = struct.unpack_from(">II", b, stts[0] + 8 + 8 * i)
                        nm += cnt
                        dt += cnt * delta
                    if nm and dt and escala:
                        fr = Fraction(nm * escala, dt).limit_denominator(100000)
                        if 0.5 <= fr <= 1000:
                            ref.fps = f"{fr.numerator}/{fr.denominator}"
                if ref.fps is None and info.fps:
                    ref.fps = f"{info.fps:.6g}"
            elif manejador == b"soun" and not audio_hecho:
                audio_hecho = True
                audio = {"stsd": b[stsd[0]:stsd[2]], "escala": escala, "inicios": set()}
                for pos, t in muestras:
                    if t >= 1:
                        f.seek(pos)
                        byte = f.read(1)
                        if len(byte) == 1:
                            audio["inicios"].add(byte[0])
        if ref is None:
            raise _NoSirve("El video de referencia no es H.264 ni H.265; con ese tipo de video no se puede reconstruir.")
        if audio_hecho and info.acodec and info.frecuencia:
            ref.audio = info.acodec
            ref.frecuencia = info.frecuencia
            ref.canales = info.canales or 2
            ref.stsd_audio = audio["stsd"]
            ref.escala_audio = audio["escala"] or info.frecuencia
            if info.acodec not in _PCM_CRUDO:
                ref.inicios_audio = audio["inicios"]
        ref.ftyp = est.ftyp
    return ref


# --------------------------------------------------------------------------
# MP4 sin moov: recorrido del mdat (estilo untrunc)
# --------------------------------------------------------------------------

def _ue2(b: bytes) -> Optional[tuple[int, int]]:
    """Los dos primeros valores Exp-Golomb (first_mb_in_slice, slice_type)."""
    v = int.from_bytes(b, "big")
    n = len(b) * 8
    pos = 0
    res = []
    for _ in range(2):
        z = 0
        while pos < n and not (v >> (n - 1 - pos)) & 1:
            z += 1
            pos += 1
        if pos + z + 1 > n:
            return None
        res.append(((v >> (n - pos - z - 1)) & ((1 << (z + 1)) - 1)) - 1)
        pos += z + 1
    return res[0], res[1]


class _Recorredor:
    """Separa, dentro de la zona de datos, los cuadros de video del resto (sonido)."""

    def __init__(self, m, ini: int, fin: int, ref: _Ref):
        self.m, self.ini, self.fin, self.ref = m, ini, fin, ref
        self.hevc = ref.codec == "hevc"
        if self.hevc:
            base = {0x40, 0x42, 0x44, 0x46, 0x4E} | {t << 1 for t in list(range(0, 10)) + list(range(16, 22))}
        else:
            base = {0x09, 0x06, 0x67, 0x27, 0x47, 0x68, 0x28, 0x48, 0x65, 0x25, 0x45, 0x61, 0x41, 0x21, 0x01}
        inicios = (ref.inicios_video & base) or base
        alto = min(0xFF, ref.max_nal >> 16)
        clase = b"".join(re.escape(bytes([x])) for x in sorted(inicios))
        self.patron = re.compile(b"\\x00[\\x00-" + re.escape(bytes([alto])) + b"]..[" + clase + b"]", re.S)
        self.audio_libre = ref.audio is None or not ref.inicios_audio
        self.encadenar = self.audio_libre is False and 0 in ref.inicios_audio

    def nal(self, p: int):
        """(largo, es_vcl, primer_trozo, clave, es_b, inicio_de_cuadro, cortado) o None."""
        m, fin = self.m, self.fin
        if p + 6 > fin:
            return None
        L = int.from_bytes(m[p:p + 4], "big")
        if L < 2 or L > self.ref.max_nal:
            return None
        h = m[p + 4]
        if h & 0x80:
            return None
        cortado = p + 4 + L > fin
        if self.hevc:
            h1 = m[p + 5]
            t = (h >> 1) & 0x3F
            if (h & 1) or (h1 >> 3) or not (h1 & 7):
                return None
            if t <= 9 or 16 <= t <= 21:
                if p + 7 > fin:
                    return None
                primero = bool(m[p + 6] & 0x80)
                return L, True, primero, t >= 16, False, primero, cortado
            if 32 <= t <= 40:
                return L, False, False, False, False, t in (32, 33, 34, 35, 39), cortado
            return None
        t = h & 0x1F
        idc = h >> 5
        if t in (1, 5):
            if t == 5 and idc == 0:
                return None
            par = _ue2(bytes(m[p + 5:min(fin, p + 13)]))
            if par is None or par[1] > 9:
                return None
            if t == 5 and par[1] % 5 != 2:
                return None
            if self.ref.validar is not None and not self.ref.validar(bytes(m[p + 4:min(fin, p + 4 + min(L, 400))])):
                return None
            return L, True, par[0] == 0, t == 5, par[1] % 5 == 1, par[0] == 0, cortado
        if t in (7, 8):
            if idc == 0:
                return None
            if self.ref.validar is not None and L > 1024:
                return None
            return L, False, False, False, False, True, cortado
        if t in (6, 9, 10, 11, 12):
            if idc != 0:
                return None
            if self.ref.validar is not None and L > (65536 if t == 6 else 8):
                return None
            return L, False, False, False, False, t in (6, 9), cortado
        return None

    def sigue_bien(self, x: int) -> bool:
        """Lo que viene tras un trozo de video parece video, sonido o el final?"""
        if x >= self.fin:
            return x == self.fin
        if self.audio_libre:
            return True
        if self.m[x] in self.ref.inicios_audio:
            return True
        return self.nal(x) is not None

    def buscar(self, desde: int) -> int:
        """Siguiente posicion donde empieza con seguridad un cuadro de video (o el final)."""
        q = desde
        while True:
            mt = self.patron.search(self.m, q, self.fin)
            if mt is None:
                return self.fin
            x = mt.start()
            n = self.nal(x)
            # un candidato que no cabe entero no se acepta aqui: casi siempre es una coincidencia
            if n is not None and n[5] and not n[6] and self.sigue_bien(x + 4 + n[0]):
                return x
            q = x + 1

    def recorrer(self, salida_video, cancel: Optional[Cancelador], progreso: ProgresoCb) -> dict:
        m, fin = self.m, self.fin
        cab = b"".join(b"\0\0\0\1" + c for c in self.ref.cabeceras)
        salida_video.write(cab)
        audio: list[tuple[int, int]] = []
        cuadros = 0
        con_b = False
        cortado = False
        octetos_video = 0
        p = self.ini
        vueltas = 0
        total = max(1, fin - self.ini)
        while p < fin:
            vueltas += 1
            if vueltas % 500 == 0:
                _comprobar(cancel)
                progreso((p - self.ini) / total, "Reconstruyendo el video")
            n = self.nal(p)
            if n is not None and n[6]:
                cortado = True          # ultimo cuadro incompleto: se descarta
                break
            if n is not None and (not self.encadenar or self.sigue_bien(p + 4 + n[0])):
                L, vcl, primero, clave, es_b, _ini, _c = n
                if vcl and primero:
                    cuadros += 1
                    if clave:
                        salida_video.write(cab)
                con_b = con_b or es_b
                salida_video.write(b"\0\0\0\1")
                salida_video.write(m[p + 4:p + 4 + L])
                octetos_video += 4 + L
                p += 4 + L
                continue
            q = self.buscar(p + 1)
            audio.append((p, q - p))
            p = q
        return {"cuadros": cuadros, "con_b": con_b, "cortado": cortado, "audio": audio,
                "octetos_video": octetos_video}


def _atomo(tipo: bytes, *partes: bytes) -> bytes:
    cuerpo = b"".join(partes)
    return struct.pack(">I", 8 + len(cuerpo)) + tipo + cuerpo


def _escribir_mp4_audio(destino: Path, m, trozos: list[tuple[int, int]], ref: _Ref,
                        cancel: Optional[Cancelador]) -> None:
    """MP4 minimo solo con sonido: cada trozo hallado es un paquete (el decodificador
    de ffmpeg sabe sacar varios cuadros de sonido seguidos de un mismo paquete)."""
    n = len(trozos)
    escala = ref.escala_audio or 44100
    # Cada paquete se separa mucho del siguiente en el tiempo: asi los cuadros de sonido que
    # salen de un mismo paquete nunca pisan la marca de tiempo del paquete siguiente.
    paso = 1024 * 256
    dur = min(n * paso, 0xFFFFFFFF)
    matriz = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    ftyp = ref.ftyp or _atomo(b"ftyp", b"isom", struct.pack(">I", 0x200), b"isomiso2mp41")
    with open(destino, "xb") as out:
        out.write(ftyp)
        total = sum(t for _p, t in trozos)
        out.write(struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", 16 + total))
        base = len(ftyp) + 16
        posiciones = []
        for i, (pos, t) in enumerate(trozos):
            if i % 500 == 0:
                _comprobar(cancel)
            posiciones.append(base)
            out.write(m[pos:pos + t])
            base += t
        stbl = _atomo(
            b"stbl", ref.stsd_audio,
            _atomo(b"stts", struct.pack(">III", 0, 1, n), struct.pack(">I", paso)),
            _atomo(b"stsc", struct.pack(">II", 0, 1), struct.pack(">III", 1, 1, 1)),
            _atomo(b"stsz", struct.pack(">III", 0, 0, n), struct.pack(f">{n}I", *[t for _p, t in trozos])),
            _atomo(b"co64", struct.pack(">II", 0, n), struct.pack(f">{n}Q", *posiciones)))
        minf = _atomo(b"minf", _atomo(b"smhd", bytes(8)),
                      _atomo(b"dinf", _atomo(b"dref", struct.pack(">II", 0, 1),
                                             _atomo(b"url ", struct.pack(">I", 1)))), stbl)
        mdia = _atomo(b"mdia",
                      _atomo(b"mdhd", struct.pack(">IIIIIHH", 0, 0, 0, escala, dur, 0x55C4, 0)),
                      _atomo(b"hdlr", struct.pack(">II", 0, 0), b"soun", bytes(12), b"Sonido\0"), minf)
        tkhd = _atomo(b"tkhd", struct.pack(">IIIIII", 3, 0, 0, 1, 0, dur), bytes(8),
                      struct.pack(">HHHH", 0, 0, 0x100, 0), matriz, struct.pack(">II", 0, 0))
        mvhd = _atomo(b"mvhd", struct.pack(">IIIII", 0, 0, 0, escala, dur),
                      struct.pack(">IH", 0x10000, 0x100), bytes(10), matriz, bytes(24), struct.pack(">I", 2))
        out.write(_atomo(b"moov", mvhd, _atomo(b"trak", tkhd, mdia)))


def _texto_sonido_supuesto(ref: _Ref) -> str:
    return (f"El sonido se rescató deduciendo cómo estaba grabado (AAC, {ref.frecuencia / 1000:g} kHz, "
            f"{'estéreo' if ref.canales == 2 else 'mono'}); si se oye más agudo o más grave de lo normal, "
            "con un video sano de la misma cámara saldría exacto.")


_FRECUENCIAS_AAC = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)


def _stsd_aac(frecuencia: int, canales: int) -> bytes:
    """'stsd' con un 'mp4a' AAC-LC (y su 'esds') para la frecuencia y canales dados."""
    asc = ((2 << 11) | (_FRECUENCIAS_AAC.index(frecuencia) << 7) | (canales << 3)).to_bytes(2, "big")

    def desc(etiqueta: int, cuerpo: bytes) -> bytes:
        return bytes([etiqueta, len(cuerpo)]) + cuerpo
    dcd = desc(4, bytes([0x40, 0x15]) + bytes(3) + struct.pack(">II", 0, 0) + desc(5, asc))
    esds = _atomo(b"esds", bytes(4), desc(3, struct.pack(">HB", 1, 0) + dcd + desc(6, b"\x02")))
    mp4a = _atomo(b"mp4a", bytes(6), struct.pack(">H", 1), bytes(8), struct.pack(">HHHH", canales, 16, 0, 0),
                  struct.pack(">I", frecuencia << 16), esds)
    return _atomo(b"stsd", struct.pack(">II", 0, 1), mp4a)


def _empieza_aac(m, trozo: tuple[int, int], canales: int) -> bool:
    return trozo[1] >= 8 and m[trozo[0]] in ((0x20, 0x21) if canales == 2 else (0x00, 0x01))


def _suponer_audio(m, trozos: list[tuple[int, int]], tmp: Path, seg_video: Optional[float],
                   cancel: Optional[Cancelador]) -> Optional[tuple[str, int, int, bytes]]:
    """Sin referencia: deduce el formato del sonido que quedó entre los cuadros de video.

    Casi todas las cámaras y celulares graban AAC-LC. Sus cuadros no llevan marca de inicio, pero
    el decodificador de ffmpeg recorre solo varios cuadros seguidos de un mismo paquete: basta
    con saber dónde está cada trozo de sonido (los huecos entre cuadros de video). El primer byte
    de cada cuadro dice si es mono (SCE) o estéreo (CPE). La frecuencia no está en los datos: se
    prueban las habituales; las que decodifican sin errores se desempatan por la duración del
    video (a igualdad, 48 kHz, la de casi todos los celulares).
    Devuelve (codec, frecuencia, canales, stsd) o None si no parece AAC. Quien llama debe quedarse
    solo con los trozos que empiezan como cuadro AAC (_empieza_aac).
    """
    utiles = [(p, t) for p, t in trozos if t >= 64]
    if not utiles or sum(t for _p, t in utiles) < 4096:
        return None
    primeros = [m[p] for p, _t in utiles[:400]]
    estereo = sum(1 for b in primeros if b in (0x20, 0x21))
    mono = sum(1 for b in primeros if b in (0x00, 0x01))
    if max(estereo, mono) < 0.6 * len(primeros):
        return None
    canales = 2 if estereo >= mono else 1
    # los trozos que no empiezan como un cuadro AAC no son sonido (restos de video): fuera
    validos = (0x20, 0x21) if canales == 2 else (0x00, 0x01)
    utiles = [(p, t) for p, t in utiles if m[p] in validos]
    muestra = utiles[:60]
    bytes_muestra = sum(t for _p, t in muestra)
    total = sum(t for _p, t in utiles)
    buenas = []
    for frecuencia in (48000, 44100, 32000, 24000, 22050, 16000, 8000):
        _comprobar(cancel)
        prueba = tmp / "sonido_prueba.mp4"
        prueba.unlink(missing_ok=True)
        ref = _Ref("h264", [], audio="aac", frecuencia=frecuencia, canales=canales,
                   stsd_audio=_stsd_aac(frecuencia, canales), escala_audio=frecuencia)
        _escribir_mp4_audio(prueba, m, muestra, ref, cancel)
        r = subprocess.run([_ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(prueba), "-map", "0:a:0",
                            "-f", "s16le", "-ac", str(canales), "-"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        prueba.unlink(missing_ok=True)
        errores = r.stderr.decode(errors="replace").count("\n")
        muestras = len(r.stdout) // (2 * canales)
        # cada trozo trae al menos un cuadro de 1024 muestras: con la frecuencia mala casi nada
        # decodifica; con la buena casi todo (algún trozo cortado o con restos da errores igual)
        if muestras >= 1024 * len(muestra) * 0.6:
            # los segundos que daría todo el sonido con esta frecuencia
            buenas.append((frecuencia, muestras * total / bytes_muestra / frecuencia, errores))
    if not buenas:
        return None
    menos_errores = min(e for _f, _s, e in buenas)
    buenas = [b for b in buenas if b[2] == menos_errores]
    if seg_video:
        frecuencia = min(buenas, key=lambda b: (abs(b[1] - seg_video) / seg_video > 0.05, b[0] != 48000,
                                                abs(b[1] - seg_video)))[0]
    else:
        frecuencia = 48000 if any(b[0] == 48000 for b in buenas) else buenas[0][0]
    return "aac", frecuencia, canales, _stsd_aac(frecuencia, canales)


def _rescatar_audio(m, trozos: list[tuple[int, int]], ref: _Ref, tmp: Path,
                    cancel: Optional[Cancelador]) -> tuple[Optional[list[str]], float, bool]:
    """Deja el sonido en un archivo crudo. Devuelve (argumentos de entrada, segundos, hubo errores)."""
    if ref.audio is None or not trozos or not ref.frecuencia:
        return None, 0.0, False
    crudo = tmp / "sonido.pcm"
    crudo.unlink(missing_ok=True)
    canales = ref.canales or 2
    if ref.audio in _PCM_CRUDO:
        fmt, ancho = _PCM_CRUDO[ref.audio]
        bloque = ancho * canales
        total = 0
        with open(crudo, "xb") as out:
            for i, (pos, t) in enumerate(trozos):
                if i % 500 == 0:
                    _comprobar(cancel)
                t -= t % bloque
                out.write(m[pos:pos + t])
                total += t
        if total == 0:
            return None, 0.0, False
        return (["-f", fmt, "-ar", str(ref.frecuencia), "-ac", str(canales), "-i", str(crudo)],
                total / (bloque * ref.frecuencia), False)
    paquetes = tmp / "sonido_paquetes.mp4"
    paquetes.unlink(missing_ok=True)
    _escribir_mp4_audio(paquetes, m, trozos, ref, cancel)
    c = _ejecutar(["-v", "error", "-i", str(paquetes), "-vn", "-map", "0:a:0", "-f", "s16le",
                   "-ac", str(canales), "-ar", str(ref.frecuencia), str(crudo)],
                  cancel=cancel, parciales=(crudo,))
    paquetes.unlink(missing_ok=True)
    if not crudo.exists() or crudo.stat().st_size == 0:
        return None, 0.0, True
    seg = crudo.stat().st_size / (2 * canales * ref.frecuencia)
    return (["-f", "s16le", "-ar", str(ref.frecuencia), "-ac", str(canales), "-i", str(crudo)],
            seg, bool(c.errores))


def _buscar_cabeceras_propias(m, ini: int, fin: int) -> Optional[_Ref]:
    """Sin referencia: busca SPS/PPS (o VPS/SPS/PPS) guardados dentro de los propios datos."""
    tope = min(fin, ini + (256 << 20))
    # H.264: SPS (tipo 7) seguido, no muy lejos, de un PPS (tipo 8)
    patron = re.compile(rb"\x00\x00[\x00-\x03].[\x67\x27\x47]", re.S)
    q0 = ini
    while True:
        mt = patron.search(m, q0, tope)
        if mt is None:
            break
        x = mt.start()
        q0 = x + 1
        L =int.from_bytes(m[x:x + 4], "big")
        if not (4 <= L <= 1024) or x + 4 + L + 5 > fin:
            continue
        sps = bytes(m[x + 4:x + 4 + L])
        y = x + 4 + L
        for _ in range(4):
            L2 = int.from_bytes(m[y:y + 4], "big")
            if not (1 <= L2 <= 1024) or y + 4 + L2 > fin:
                break
            if m[y + 4] & 0x9F == 0x08 and m[y + 4] >> 5:
                return _Ref("h264", [sps, bytes(m[y + 4:y + 4 + L2])])
            y += 4 + L2
    # H.265: VPS (0x40 0x01) + SPS (0x42 0x01) + PPS (0x44 0x01)
    x = m.find(b"\x40\x01", ini, tope)
    while x >= 4:
        cabs = []
        y = x - 4
        for esperado in (0x40, 0x42, 0x44):
            L = int.from_bytes(m[y:y + 4], "big")
            if not (2 <= L <= 2048) or y + 4 + L > fin or m[y + 4] != esperado or m[y + 5] != 0x01:
                break
            cabs.append(bytes(m[y + 4:y + 4 + L]))
            y += 4 + L
        if len(cabs) == 3:
            return _Ref("hevc", cabs)
        x = m.find(b"\x40\x01", x + 1, tope)
    return None


_SIN_AJUSTES = ("A este video le falta la parte que dice cómo está grabado (la cámara no terminó de "
                "guardarlo) y no se pudo deducir a partir de los cuadros. Para repararlo hace falta un "
                "video sano grabado con la misma cámara y los mismos ajustes: elígelo como archivo sano "
                "de referencia y vuelve a intentarlo.")


def _muestra_nals(m, ini: int, fin: int, codec: str, max_nals: int = 600,
                  max_bytes: int = 96 << 20) -> list[bytes]:
    """Las primeras unidades de video que se reconocen en la zona de datos (sin prefijo)."""
    rec = _Recorredor(m, ini, min(fin, ini + max_bytes), _Ref(codec, []))
    nals: list[bytes] = []
    p = rec.ini
    while p < rec.fin and len(nals) < max_nals:
        n = rec.nal(p)
        if n is not None and not n[6]:
            nals.append(bytes(m[p + 4:p + 4 + n[0]]))
            p += 4 + n[0]
            continue
        p = rec.buscar(p + 1)
    return nals


def _adivinar_ajustes(m, est: _Mp4, progreso: ProgresoCb, cancel: Optional[Cancelador]):
    """Sin referencia ni ajustes guardados en los datos: los deduce de los propios cuadros (H.264).
    Devuelve (_Ref, adivinar_h264.Adivinado). Lanza _NoSirve si no se puede."""
    from . import adivinar_h264
    progreso(0.02, "Deduciendo cómo está grabado el video")
    nals = _muestra_nals(m, est.datos_ini, est.datos_fin, "h264")
    cortes = adivinar_h264._cortes(nals)
    if sum(1 for c in cortes if c.idr) == 0 or len(cortes) < 3:
        hevc = _muestra_nals(m, est.datos_ini, est.datos_fin, "hevc", max_nals=200)
        vcl = sum(1 for n in hevc if len(n) > 2 and ((n[0] >> 1) & 0x3F) in (19, 20, 21, 1, 0))
        if vcl >= 3:
            raise _NoSirve(
                "Este video está grabado en H.265 (HEVC) y le falta la parte que dice cómo está grabado; "
                "con ese tipo de video no se puede deducir sin ayuda. Elige como archivo sano de "
                "referencia otro video grabado con la misma cámara y los mismos ajustes.")
        raise _NoSirve(_SIN_AJUSTES)
    try:
        adiv = adivinar_h264.adivinar(nals, _ffmpeg(), _sub(progreso, 0.02, 0.2), cancel)
    except adivinar_h264.NoSeAdivina:
        raise _NoSirve(_SIN_AJUSTES)
    mayor = max((len(n) for n in nals), default=0)
    # el tamaño de los cuadros sirve de tope: asi un trozo de sonido no se confunde con video
    ref = _Ref("h264", adiv.cabeceras, fps=_FPS_SUPUESTO, max_nal=min(0xFFFFFF, max(8 * mayor, 2 << 20)),
               validar=lambda nal: adivinar_h264.cabecera_valida(adiv.ajustes, nal))
    return ref, adiv


_FPS_SUPUESTO = "30"


def _reconstruir_sin_moov(ruta: Path, est: _Mp4, tmp: Path, formato: str, ref: Optional[_Ref],
                          progreso: ProgresoCb, cancel: Optional[Cancelador]) -> Optional[_Cand]:
    """Reconstruye un MP4/MOV sin 'moov'. Lanza _NoSirve si no hay con que."""
    if est.datos_fin - est.datos_ini < 16:
        raise _NoSirve("El archivo no contiene datos de video.")
    crudo = tmp / ("video.h265" if ref and ref.codec == "hevc" else "video.h264")
    adiv = None
    with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        propia = False
        if ref is None:
            progreso(0.01, "Buscando dentro del archivo cómo está grabado el video")
            ref = _buscar_cabeceras_propias(m, est.datos_ini, est.datos_fin)
            if ref is None:
                ref, adiv = _adivinar_ajustes(m, est, progreso, cancel)
                progreso = _sub(progreso, 0.2, 1.0)
            propia = True
            crudo = tmp / ("video.h265" if ref.codec == "hevc" else "video.h264")
        crudo.unlink(missing_ok=True)
        rec = _Recorredor(m, est.datos_ini, est.datos_fin, ref)
        with open(crudo, "xb") as out:
            datos = rec.recorrer(out, cancel, _sub(progreso, 0.02, 0.25))
        if datos["cuadros"] == 0:
            raise _NoSirve(
                "No se encontraron cuadros de video compatibles con el video de referencia. Comprueba que "
                "la referencia es de la misma cámara y con los mismos ajustes (tamaño y calidad)."
                if not propia else "No se encontraron cuadros de video aprovechables.")
        progreso(0.27, "Rescatando el sonido")
        supuesto = None
        if ref.audio is None and propia:
            # sin referencia: se deduce el formato del sonido que quedó entre los cuadros
            fps_v = float(Fraction(ref.fps)) if ref.fps else float(_FPS_SUPUESTO)
            supuesto = _suponer_audio(m, datos["audio"], tmp, datos["cuadros"] / fps_v, cancel)
            if supuesto:
                ref.audio, ref.frecuencia, ref.canales, ref.stsd_audio = supuesto
                ref.escala_audio = ref.frecuencia
                # con el sonido sin conocer, trozos de sonido pueden pasar por cuadros de video y
                # tapar cuadros buenos; ahora que se sabe cómo empieza, se recorre otra vez
                # exigiendo que tras cada cuadro venga video, sonido o el final
                ref.inicios_audio = {0x20, 0x21} if ref.canales == 2 else {0x00, 0x01}
                rec = _Recorredor(m, est.datos_ini, est.datos_fin, ref)
                rec.encadenar = True
                crudo.unlink()
                with open(crudo, "xb") as out:
                    otra = rec.recorrer(out, cancel, _sub(progreso, 0.25, 0.27))
                if otra["cuadros"] >= datos["cuadros"]:
                    datos = otra
                else:       # no debería pasar; por si acaso, la primera pasada
                    crudo.unlink()
                    rec = _Recorredor(m, est.datos_ini, est.datos_fin, ref)
                    rec.audio_libre, rec.encadenar = True, False
                    with open(crudo, "xb") as out:
                        datos = rec.recorrer(out, cancel, lambda *_a: None)
                datos["audio"] = [t for t in datos["audio"] if _empieza_aac(m, t, ref.canales)]
                # con la duración buena del video se vuelve a elegir la frecuencia
                otra_vez = _suponer_audio(m, datos["audio"], tmp, datos["cuadros"] / fps_v, cancel)
                if otra_vez and otra_vez[2] == ref.canales:
                    supuesto = otra_vez
                    ref.audio, ref.frecuencia, ref.canales, ref.stsd_audio = supuesto
                    ref.escala_audio = ref.frecuencia
        args_audio, seg_audio, err_audio = _rescatar_audio(m, datos["audio"], ref, tmp, cancel)
    fps = Fraction(ref.fps) if ref.fps else None
    entrada = ["-f", "hevc" if ref.codec == "hevc" else "h264"]
    if ref.fps:
        entrada += ["-framerate", ref.fps]
    entrada += ["-i", str(crudo)]
    entradas = [entrada]
    if args_audio:
        entradas.append(args_audio)
    dur_video = datos["cuadros"] / float(fps) if fps else None
    # Con cuadros B (o H.265) el orden de presentacion no se puede fiar copiando: se recomprime.
    recomprimir = datos["con_b"] or ref.codec == "hevc"
    cand = _generar(tmp, entradas, formato, ref.codec, "pcm_s16le" if args_audio else None,
                    duracion=dur_video, progreso=_sub(progreso, 0.3, 1.0), cancel=cancel,
                    forzar_v=recomprimir, forzar_a=bool(args_audio),
                    mapa_audio="1:a:0" if args_audio else None, avisar=False)
    crudo.unlink(missing_ok=True)
    if cand is None:
        return None
    if recomprimir:
        cand.avisos.append("El video se tuvo que recomprimir (con alta calidad) para dejar los cuadros en orden.")
    if adiv is not None:
        a = adiv.ajustes
        cand.avisos.append(
            f"Se reconstruyó sin video de referencia, deduciendo de los propios cuadros cómo estaba grabado "
            f"({a.ancho}×{a.alto}, H.264).")
        # la velocidad no queda en los cuadros: se supone; por eso nunca sale Completo
        cand.perdidas.append(f"no se sabe la velocidad original: se supusieron {_FPS_SUPUESTO} cuadros por "
                             "segundo (con un video sano de la misma cámara saldría exacta)")
        if not adiv.calidad_segura:
            cand.avisos.append("No se pudo comprobar del todo el contraste: la imagen podría verse algo más "
                               "suave o más dura que la original.")
        if not adiv.color_seguro:
            cand.avisos.append("El color podría verse un poco distinto del original (más o menos intenso en "
                               "los detalles).")
        sonido = sum(t for _p, t in datos["audio"])
        if supuesto and cand.con_audio:
            cand.avisos.append(_texto_sonido_supuesto(ref))
        # lo que queda entre los cuadros es el sonido (o relleno, que es poco)
        if not cand.con_audio and sonido > max(4096, 0.001 * datos["octetos_video"]):
            cand.perdidas.append("video sin sonido (para rescatar el sonido, añade un video sano de la "
                                 "misma cámara)")
    elif propia:
        cand.avisos.append("Se reconstruyó sin video de referencia; la velocidad de reproducción podría no ser exacta.")
        if supuesto and cand.con_audio:
            cand.avisos.append(_texto_sonido_supuesto(ref))
        if not cand.con_audio:
            cand.perdidas.append("video sin sonido (para rescatar el sonido, añade un video sano de la misma cámara)")
    elif ref.audio is not None and not cand.con_audio:
        cand.perdidas.append("video sin sonido")
    elif ref.audio is not None and cand.duracion > 0 and seg_audio < 0.9 * cand.duracion - 0.5:
        cand.perdidas.append(f"el sonido solo cubre {_dur(seg_audio)} de los {_dur(cand.duracion)} del video")
    elif err_audio:
        cand.perdidas.append("hay tramos de sonido dañados")
    if datos["cortado"]:
        cand.perdidas.append("la grabación estaba cortada y el último cuadro se perdió")
    return cand


# --------------------------------------------------------------------------
# medicion del daño, cuadro a cuadro
# --------------------------------------------------------------------------

@dataclass
class DanoVideo:
    """Cuanto daño tiene un video: medido decodificandolo, no supuesto."""
    legible: bool = False
    exacto: bool = False                 # True: cada cuadro se decodifico por separado (MJPEG en AVI)
    cuadros_totales: int = 0             # cuadros que hay en el archivo (buenos + dañados)
    cuadros_danados: int = 0
    instantes: list[float] = field(default_factory=list)   # segundo en que empieza cada tramo dañado
    fps: float = 0.0
    ancho: int = 0
    alto: int = 0
    duracion: float = 0.0                # segundos de video que hay en el archivo
    esperada: Optional[float] = None     # segundos que deberia durar segun su cabecera
    reproducible: Optional[float] = None  # segundos que un reproductor alcanza a leer tal como esta
    sonido_danado: int = 0               # tramos de sonido que no se pudieron decodificar
    otros_errores: bool = False          # quejas del decodificador que no se pueden contar por cuadros
    cortado: bool = False                # el archivo acaba antes de tiempo (grabacion sin cerrar)
    tramo_largo: float = 0.0             # segundos que dura la racha mas larga de cuadros dañados seguidos
    pierde_tramo: bool = False           # lo dañado es mas que cuadros sueltos: al repararlo queda PARCIAL


@dataclass
class _PlanAvi:
    """Los trozos de un AVI en orden, con los cuadros de video ya juzgados uno a uno."""
    trozos: list[tuple[bytes, int, int]]     # (fourcc, pos_datos, tam); pos < 0: cuadro ilegible
    video: list[int]                         # posiciones en `trozos` de los cuadros de video
    malos: list[int]                         # numeros de cuadro (posicion en `video`) dañados
    cortado: bool = False
    sin_contar: int = 0                      # bytes ilegibles que no eran cuadros de video
    estricto: bool = True                    # False: ffmpeg no pudo dar su opinion cuadro a cuadro


_HILOS_CUADROS = max(1, min(8, os.cpu_count() or 1))
_LOTE_CUADROS = 256


def _jpeg_malo(datos: bytes) -> bool:
    """True si ese cuadro JPEG no se puede decodificar entero (o esta vacio)."""
    if len(datos) < 16:
        return True
    try:
        with Image.open(io.BytesIO(datos)) as im:
            if im.format not in ("JPEG", "MPO"):
                return True
            # a 1/8 de tamaño libjpeg recorre igualmente TODOS los datos comprimidos (ahi es
            # donde aparece el daño) pero se ahorra casi todo el calculo de la imagen
            im.draft("L", (8, 8))
            im.load()
        return False
    except Exception:     # noqa: BLE001 - cualquier fallo al decodificar es un cuadro dañado
        return True


_RE_CUADRO_VISTO = re.compile(rb"\] n: *\d+ pts: *(\d+) ")
_TOPE_TANDA = 3 << 30          # bytes de cuadros por cada pasada de ffmpeg (cabe en un RIFF)
_TANDAS_A_LA_VEZ = max(1, min(6, (os.cpu_count() or 2) // 2))
_MIN_TANDA = 1500              # cuadros: por debajo no compensa arrancar otro ffmpeg


class _Estricto(threading.Thread):
    """Segunda opinion, cuadro a cuadro, del decodificador de ffmpeg en modo estricto.

    Pillow (libjpeg) solo protesta cuando el cuadro no se puede abrir; si los datos
    comprimidos estan revueltos los decodifica igual y entrega media imagen en verde.
    ffmpeg con '-err_detect explode' rechaza esos cuadros. Para saber CUALES rechaza,
    aqui se le pasan por una tuberia, uno tras otro, dentro de un AVI minimo hecho al
    vuelo (asi el indice dañado del original no influye) y se anota que cuadros
    devuelve: los que faltan son los dañados. No se escribe nada en disco. El video
    se reparte en varias tandas que se decodifican a la vez.
    """

    def __init__(self, m, avi: _Avi, cuadros: list[tuple[int, int, int]]):
        super().__init__(daemon=True)
        self.m, self.avi, self.cuadros = m, avi, cuadros     # (numero de cuadro, pos, tam)
        self.malos: Optional[set[int]] = set()               # None si ffmpeg no sirvio
        self.hechos = 0
        self.parar = threading.Event()
        self._procs: set = set()
        self._candado = threading.Lock()

    def detener(self) -> None:
        self.parar.set()
        with self._candado:
            procs = list(self._procs)
        for proc in procs:
            try:
                proc.kill()
            except OSError:
                pass

    def _tandas(self) -> list[list[tuple[int, int, int]]]:
        total = len(self.cuadros)
        partes = max(1, min(_TANDAS_A_LA_VEZ, total // _MIN_TANDA))
        por_parte = -(-total // partes) if total else 1
        tandas: list[list[tuple[int, int, int]]] = []
        ini = 0
        while ini < total:
            fin, peso = ini, 0
            while fin < total and fin - ini < por_parte and (fin == ini or peso + self.cuadros[fin][2] <= _TOPE_TANDA):
                peso += self.cuadros[fin][2] + 9
                fin += 1
            tandas.append(self.cuadros[ini:fin])
            ini = fin
        return tandas

    def run(self) -> None:
        try:
            tandas = self._tandas()
            if not tandas:
                return
            with _futuros.ThreadPoolExecutor(_TANDAS_A_LA_VEZ) as hilos:
                bien = list(hilos.map(self._tanda, tandas))
            if not all(bien):
                self.malos = None
        except Exception:     # noqa: BLE001 - sin segunda opinion decide el llamante
            self.malos = None

    def _tanda(self, cuadros: list[tuple[int, int, int]]) -> bool:
        avi, m = self.avi, self.m
        longitudes = [len(cuadros) if i == avi.video else 0 for i in range(len(avi.flujos))]
        hdrl = _parchear_hdrl(avi.hdrl, len(cuadros), longitudes)
        movi_tam = 4 + sum(8 + sz + (sz & 1) for _k, _p, sz in cuadros)
        cc = b"%02ddc" % avi.video
        orden = [_ffmpeg(), "-hide_banner", "-v", "info", "-nostats", "-err_detect", "explode",
                 "-f", "avi", "-i", "pipe:0", "-map", "0:v:0", "-vf", "showinfo=checksum=0",
                 "-f", "null", "-"]
        banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        if self.parar.is_set():
            return False
        proc = subprocess.Popen(orden, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, creationflags=banderas)
        with self._candado:
            self._procs.add(proc)
        vistos: set[int] = set()

        def leer() -> None:
            for linea in proc.stderr:  # type: ignore[union-attr]
                mt = _RE_CUADRO_VISTO.search(linea)
                if mt:
                    vistos.add(int(mt.group(1)))

        lector = threading.Thread(target=leer, daemon=True)
        lector.start()
        try:
            out = proc.stdin
            assert out is not None
            try:
                out.write(b"RIFF" + struct.pack("<I", min(0xFFFFFFF0, 4 + len(hdrl) + 8 + movi_tam)) + b"AVI ")
                out.write(hdrl)
                out.write(b"LIST" + struct.pack("<I", min(0xFFFFFFF0, movi_tam)) + b"movi")
                for _k, pos, sz in cuadros:
                    if self.parar.is_set():
                        break
                    out.write(cc + struct.pack("<I", sz))
                    out.write(m[pos:pos + sz])
                    if sz & 1:
                        out.write(b"\0")
                    self.hechos += 1
            except OSError:
                pass                      # ffmpeg cerro antes de tiempo: lo que no devolvio cuenta como no visto
            finally:
                try:
                    out.close()
                except OSError:
                    pass
            proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            lector.join(timeout=5)
            _cerrar_tuberias(proc)
            with self._candado:
                self._procs.discard(proc)
        if self.parar.is_set():
            return False
        if not vistos:
            return False                  # no decodifico nada: no es una opinion, es que no supo leerlo
        faltan = [k for n, (k, _pos, _sz) in enumerate(cuadros) if n not in vistos]
        with self._candado:
            if self.malos is not None:
                self.malos.update(faltan)
        return True


_SECTOR_TARJETA = 512
_TOLERANCIA_HUECO = 3              # bytes a cero que por casualidad pueden pegarse al hueco
_RE_CEROS = re.compile(b"\\x00{%d,}" % (_SECTOR_TARJETA - 2 * _TOLERANCIA_HUECO))
_BORRADO = b"\xff" * 8
_VECINDAD = 256                    # bytes que se miran a cada lado de una racha de ceros
_MIN_VECINDAD = 32


def _densa(trozo: bytes) -> bool:
    """¿Parece datos comprimidos de una imagen con contenido? (casi no traen ceros)"""
    return len(trozo) >= _MIN_VECINDAD and trozo.count(0) * 8 <= len(trozo)


def _jpeg_con_huecos(datos: bytes, pos_archivo: Optional[int] = None) -> bool:
    """Daño que ningun decodificador delata: un trozo del cuadro perdido y relleno de ceros
    (asi quedan las zonas ilegibles al copiar la tarjeta) o de 0xFF (memoria borrada).
    Ademas el cuadro tiene que acabar en su marca de fin: si la racha se la comio, tambien
    esta dañado.

    Una racha de ceros, sin mas, NO es daño: una escena negra o muy lisa se comprime en
    largas tiras de ceros perfectamente validas. Un hueco de tarjeta se distingue porque
    - mide al menos un sector (512 bytes) y, si se sabe en que posicion del archivo va el
      cuadro (`pos_archivo`), empieza y acaba en limite de sector: es lo que se relleno;
    - a los dos lados tiene datos comprimidos normales (densos, casi sin ceros). En una
      escena negra lo de alrededor tambien son ceros.
    """
    if datos[:2] != b"\xff\xd8":
        return False                       # comienzo raro: que decidan los decodificadores
    fin = len(datos.rstrip(b"\0"))         # las camaras rellenan con ceros tras la marca de fin
    if datos[fin - 2:fin] != b"\xff\xd9":
        return True
    p = 2
    for _ in range(64):                    # cabeceras hasta el comienzo de los datos comprimidos
        if p + 4 > fin or datos[p] != 0xFF:
            return False
        if datos[p + 1] == 0xDA:
            break
        p += 2 + ((datos[p + 2] << 8) | datos[p + 3])
    else:
        return False
    if datos.find(_BORRADO, p, fin) >= 0:
        return True
    p += 2 + ((datos[p + 2] << 8) | datos[p + 3]) if p + 4 <= fin else 0     # tras la cabecera del escaneo
    fin -= 2
    for m in _RE_CEROS.finditer(datos, p, fin):
        a, b = m.span()
        if pos_archivo is not None:
            ini = -(-(pos_archivo + a) // _SECTOR_TARJETA) * _SECTOR_TARJETA     # primer limite de sector
            ult = (pos_archivo + b) // _SECTOR_TARJETA * _SECTOR_TARJETA         # ultimo
            if (ult - ini < _SECTOR_TARJETA or ini - (pos_archivo + a) > _TOLERANCIA_HUECO
                    or (pos_archivo + b) - ult > _TOLERANCIA_HUECO):
                continue
        elif b - a < _SECTOR_TARJETA:
            continue
        if _densa(datos[max(p, a - _VECINDAD):a]) and _densa(datos[b:min(fin, b + _VECINDAD)]):
            return True
    return False


def _escanear_mjpeg(ruta: Path, avi: _Avi, progreso: ProgresoCb = sin_progreso,
                    cancel: Optional[Cancelador] = None) -> Optional[_PlanAvi]:
    """Recorre los cuadros de un AVI MJPEG y juzga cada uno por separado.

    Un cuadro es bueno solo si lo decodifican entero Pillow Y ffmpeg en modo
    estricto (ver _Estricto) y no trae huecos rellenos (_jpeg_con_huecos). Lee del disco por mapeo de memoria (nunca el video
    entero a la vez); las dos comprobaciones corren a la vez y en varios hilos.
    None si no hay cuadros de video.
    """
    if Image is None or avi.video is None:
        return None
    v = avi.video
    nfl = len(avi.flujos)
    tam = ruta.stat().st_size
    if tam < 16:
        return None

    def es_video(cc: bytes) -> bool:
        return cc[2:] in (b"dc", b"db") and int(cc[:2]) == v

    with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        huecos: list[tuple[int, int, int, bool]] = []
        base, _perdidos, cortado = _recorrer_avi(m, avi, tam, cancel, huecos)
        n_base = sum(1 for t in base if es_video(t[0]))
        if n_base == 0:
            return None
        # bytes que ocupa de media un cuadro con lo que lleva intercalado (sonido)
        media = sum(8 + sz for _c, _p, sz in base) / n_base
        cc_video = b"%02ddc" % v
        trozos: list[tuple[bytes, int, int]] = []
        tramos: list[int] = []            # posiciones en `trozos` de tramos ilegibles (tam = n. de cuadros)
        sin_contar = [0]

        def rescatar(a: int, b: int, final: bool) -> None:
            """Aprovecha lo que se pueda de un tramo que el recorrido estricto se salto."""
            pos = a
            while pos + 8 <= b:
                cc = m[pos:pos + 4]
                sz = struct.unpack_from("<I", m, pos + 4)[0]
                if not (_RE_TROZO_TODO.fullmatch(cc) and int(cc[:2]) < nfl) or pos + 8 + sz > b:
                    break
                trozos.append((cc, pos + 8, sz))     # cabecera sana; lo que sigue es lo roto
                pos += 8 + sz
                if sz & 1 and pos < b:
                    pos += 1
            resto = b - pos
            if resto <= 8 or final:
                return                               # al final no hay cuadros: es lo que falta
            n = int(resto / media + 0.5)
            if n == 1 and m[pos + 8:pos + 10] == b"\xff\xd8":
                # solo la cabecera del trozo esta rota: el cuadro se juzga como los demas
                trozos.append((cc_video, pos + 8, resto - 8))
            elif n >= 1:
                tramos.append(len(trozos))
                trozos.append((cc_video, -1, n))
            else:
                sin_contar[0] += resto

        ih = 0
        for i, t in enumerate(base):
            while ih < len(huecos) and huecos[ih][0] == i:
                rescatar(*huecos[ih][1:])
                ih += 1
            trozos.append(t)
        for h in huecos[ih:]:
            rescatar(*h[1:])

        # los tramos ilegibles se cuentan por tamaño; si la cabecera dice cuantos cuadros
        # tiene el video (y no esta cortado), ella manda
        if tramos and not (cortado or avi.truncado) and avi.cuadros_cab:
            hay = sum(1 for t in trozos if t[1] >= 0 and es_video(t[0])) + sum(trozos[i][2] for i in tramos)
            dif = avi.cuadros_cab - hay
            if 0 < dif <= 2 * len(tramos) + 2:
                i = max(tramos, key=lambda k: trozos[k][2])
                trozos[i] = (cc_video, -1, trozos[i][2] + dif)
            elif dif < 0:
                for i in sorted(tramos, key=lambda k: -trozos[k][2]):
                    quita = min(-dif, trozos[i][2] - 1)
                    trozos[i] = (cc_video, -1, trozos[i][2] - quita)
                    dif += quita
        if tramos:
            ancho: list[tuple[bytes, int, int]] = []
            for t in trozos:
                if t[1] < 0:
                    ancho.extend([(cc_video, -1, 0)] * t[2])
                else:
                    ancho.append(t)
            trozos = ancho

        video = [i for i, t in enumerate(trozos) if es_video(t[0])]
        total = len(video)
        sin_datos = {k for k in range(total) if trozos[video[k]][1] < 0 or trozos[video[k]][2] < 16}
        segun_pillow: set[int] = set()
        con_huecos: set[int] = set()
        mensaje = "Revisando el video cuadro a cuadro"

        def malo(k: int) -> int:
            _cc, pos, sz = trozos[video[k]]
            datos = m[pos:pos + sz]
            return (1 if _jpeg_malo(datos) else 0) | (2 if _jpeg_con_huecos(datos, pos) else 0)

        estricto = _Estricto(m, avi, [(k, trozos[video[k]][1], trozos[video[k]][2])
                                      for k in range(total) if k not in sin_datos])
        candidatos = len(estricto.cuadros) or 1
        estricto.start()
        try:
            with _futuros.ThreadPoolExecutor(_HILOS_CUADROS) as hilos:
                for ini in range(0, total, _LOTE_CUADROS):
                    _comprobar(cancel)
                    fin = min(total, ini + _LOTE_CUADROS)
                    lote = [k for k in range(ini, fin) if k not in sin_datos]
                    for k, mal in zip(lote, hilos.map(malo, lote)):
                        if mal & 1:
                            segun_pillow.add(k)
                        if mal & 2:
                            con_huecos.add(k)
                    progreso(0.5 * fin / total + 0.5 * estricto.hechos / candidatos, mensaje)
            while estricto.is_alive():
                _comprobar(cancel)
                estricto.join(timeout=0.1)
                progreso(0.5 + 0.5 * estricto.hechos / candidatos, mensaje)
        finally:
            estricto.detener()            # tambien al cancelar: mata ffmpeg antes de soltar el archivo
            estricto.join()
        segun_ffmpeg = estricto.malos
    # Si Pillow rechaza casi todo no es daño: es un MJPEG que no sabe leer (los hay sin
    # tablas propias). Entonces solo cuenta lo que diga ffmpeg.
    juzgados = max(1, total - len(sin_datos))
    if segun_ffmpeg is not None and 2 * len(segun_pillow) > juzgados:
        segun_pillow = set()
    if 2 * len(con_huecos) > juzgados:
        # igual con los huecos: si "casi todos" los tienen, es que esta camara escribe asi
        con_huecos = set() if segun_ffmpeg is not None else con_huecos
    malos = sorted(sin_datos | segun_pillow | con_huecos | (segun_ffmpeg or set()))
    return _PlanAvi(trozos, video, malos, cortado, sin_contar[0], segun_ffmpeg is not None)


def _racha_larga(cuadros: list[int]) -> int:
    """Cuantos cuadros seguidos tiene la racha mas larga (lista ordenada de numeros de cuadro)."""
    mejor = racha = 0
    previo = None
    for k in cuadros:
        racha = racha + 1 if previo is not None and k == previo + 1 else 1
        mejor = max(mejor, racha)
        previo = k
    return mejor


def _instantes(cuadros: list[int], fps: float) -> list[float]:
    """Segundo en que empieza cada tramo dañado (cuadros a menos de un segundo son un mismo tramo)."""
    res: list[float] = []
    previo = None
    for k in cuadros:
        if previo is None or k - previo > max(1.0, fps):
            res.append(k / fps if fps else 0.0)
        previo = k
    return res


_RE_REPETIDO = re.compile(r"Last message repeated (\d+) times")
_RE_SIN_IMPORTANCIA = re.compile(r"EOI missing|non monotonically increasing dts|deprecated pixel format|"
                                 r"Estimating duration|Could not find codec parameters", re.I)
# Un paquete (cuadro) que el decodificador no pudo dar por bueno. "overread" tambien cuenta:
# en los videos de la Nikon cada "overread 8" resulto ser un cuadro con media imagen en verde.
_RE_CUADRO_MALO = re.compile(r"Error submitting packet to decoder|error while decoding|corrupt|"
                             r"error count:|overread|Invalid data found|concealing|Invalid NAL unit|"
                             r"no frame!|decode_slice_header error|damaged", re.I)
_RE_RECHAZADO = re.compile(r"Error submitting packet to decoder")
_RE_SONIDO = re.compile(r"\[aist#|\[(?:aac|mp3\w*|mp2\w*|pcm_\w+|adpcm\w*|ac3|eac3|opus|vorbis|flac|alac|"
                        r"amr\w*|wma\w*)[ \]@]")


class _ContadorErrores:
    """Clasifica las quejas de ffmpeg mientras decodifica: cuadros dañados, sonido, otras."""

    def __init__(self) -> None:
        self.cuadros = 0          # cuadros de video dañados (aproximado: una queja = un cuadro)
        self.rechazados = 0       # de esos, los que el decodificador no llego a entregar
        self.sonido = 0
        self.otros = 0
        self.momentos: list[float] = []
        self._ultimo = ""         # "" | "cuadro" | "sonido" | "otro"
        self._sueltos = 0         # quejas de cuadro desde el ultimo paquete rechazado

    def __call__(self, linea: str, segundos: float) -> None:
        rep = _RE_REPETIDO.search(linea)
        if rep:
            n = int(rep.group(1))
            if self._ultimo == "cuadro":
                self.cuadros += n
            elif self._ultimo == "sonido":
                self.sonido += n
            return
        if _RE_SIN_IMPORTANCIA.search(linea):
            self._ultimo = ""
            return
        if _RE_SONIDO.search(linea):
            self.sonido += 1
            self._ultimo = "sonido"
            return
        if _RE_CUADRO_MALO.search(linea):
            if _RE_RECHAZADO.search(linea):
                self.rechazados += 1
                if self._sueltos:          # la queja anterior era el porque de este rechazo
                    self._sueltos = 0
                    self._ultimo = "cuadro"
                    return
            else:
                self._sueltos += 1
            self.cuadros += 1
            self._ultimo = "cuadro"
            if len(self.momentos) < 2000:
                self.momentos.append(segundos)
            return
        self.otros += 1
        self._ultimo = "otro"


def _medir_con_ffmpeg(ruta: Path, progreso: ProgresoCb, cancel: Optional[Cancelador],
                      mensaje: str) -> DanoVideo:
    """Decodifica el video entero a la nada y cuenta los paquetes que el decodificador rechaza."""
    info = _info(ruta)
    if not info.legible:
        return DanoVideo()
    cuenta = _ContadorErrores()
    c = _ejecutar(["-v", "error", "-stats_period", "0.1", "-i", str(ruta), "-map", "0:v:0",
                   "-map", "0:a:0?", "-f", "null", "-"],
                  duracion=info.duracion, progreso=progreso, mensaje=mensaje, cancel=cancel, al_error=cuenta)
    fps = info.fps or 0.0
    d = DanoVideo(legible=c.cuadros > 0, fps=fps, ancho=info.ancho, alto=info.alto, esperada=info.duracion)
    d.cuadros_danados = cuenta.cuadros
    d.cuadros_totales = c.cuadros + cuenta.rechazados
    d.duracion = c.tiempo if c.tiempo > 0 else (c.cuadros / fps if fps else 0.0)
    d.sonido_danado = cuenta.sonido
    d.otros_errores = bool(cuenta.otros) or (c.codigo != 0 and not cuenta.cuadros and not cuenta.sonido)
    previo = None
    for t in sorted(cuenta.momentos):
        if previo is None or t - previo > 1.0:
            d.instantes.append(t)
        previo = t
    return d


def _contar_legibles(ruta: Path, cancel: Optional[Cancelador]) -> Optional[int]:
    """Cuadros de video que un reproductor alcanza a LEER del archivo tal como esta
    (sin decodificar: es casi instantaneo). None si no se pudo averiguar."""
    try:
        c = _ejecutar(["-v", "error", "-i", str(ruta), "-map", "0:v:0", "-c", "copy", "-f", "null", "-"],
                      cancel=cancel)
    except OSError:
        return None
    return c.cuadros if c.cuadros > 0 or c.codigo == 0 else 0


def _dano_de_plan(ruta: Path, avi: _Avi, plan: _PlanAvi, cancel: Optional[Cancelador]) -> DanoVideo:
    fl = avi.flujos[avi.video]
    total = len(plan.video)
    d = DanoVideo(legible=True, exacto=True, cuadros_totales=total, cuadros_danados=len(plan.malos),
                  fps=avi.fps, ancho=fl.get("ancho", 0), alto=fl.get("alto", 0),
                  duracion=total / avi.fps, instantes=_instantes(plan.malos, avi.fps))
    d.tramo_largo = _racha_larga(plan.malos) / avi.fps if avi.fps else 0.0
    d.pierde_tramo = _pierde_tramo(plan, avi.fps)
    d.esperada = max(avi.cuadros_cab, total) / avi.fps
    d.otros_errores = plan.sin_contar > 0
    # (un final que el recorrido no entiende solo cuenta como corte si ademas faltan cuadros)
    d.cortado = avi.truncado or (plan.cortado and total < avi.cuadros_cab)
    legibles = _contar_legibles(ruta, cancel)
    if legibles is not None:
        d.reproducible = min(legibles, total) / avi.fps
    # sonido comprimido (MP3...): se decodifica aparte; el sonido sin comprimir no puede "romperse"
    if any(f["tipo"] == b"auds" and f.get("formato", 1) not in (1, 6, 7) for f in avi.flujos):
        cuenta = _ContadorErrores()
        try:
            _ejecutar(["-v", "error", "-i", str(ruta), "-vn", "-map", "0:a:0?", "-f", "null", "-"],
                      cancel=cancel, al_error=cuenta)
        except OSError:
            pass
        d.sonido_danado = cuenta.sonido + cuenta.cuadros + cuenta.otros
    return d


def medir_dano(ruta: Path, progreso: ProgresoCb = sin_progreso,
               cancel: Cancelador | None = None, mensaje: str = "Comprobando el video") -> DanoVideo:
    """Mide el daño de un video: cuantos cuadros tiene, cuantos estan dañados y hacia donde.

    MJPEG en AVI (camaras de fotos): cada cuadro se juzga por separado (Pillow y
    ffmpeg estricto) y el conteo es exacto. Lo demas se decodifica con ffmpeg y se
    cuentan los paquetes que el decodificador rechaza (conteo aproximado, por lo bajo).
    Lanza tipos.Cancelado si se cancela.
    """
    ruta = Path(ruta)
    try:
        if not ruta.is_file() or ruta.stat().st_size == 0:
            return DanoVideo()
    except OSError:
        return DanoVideo()
    _comprobar(cancel)
    if Image is not None and _detectar(ruta) == "AVI":
        try:
            avi = _leer_avi(ruta)
        except (OSError, struct.error, ValueError):
            avi = None
        if avi is not None and avi.mjpeg:
            def cb(f: float, _m: str) -> None:
                progreso(0.97 * f, mensaje)
            try:
                plan = _escanear_mjpeg(ruta, avi, cb, cancel)
            except (OSError, struct.error, ValueError):
                plan = None
            # sin la opinion estricta de ffmpeg (o si casi nada decodifica) el conteo cuadro a
            # cuadro no es de fiar: decide la via general
            if (plan is not None and plan.video and plan.estricto
                    and 2 * len(plan.malos) <= len(plan.video)):
                d = _dano_de_plan(ruta, avi, plan, cancel)
                progreso(1.0, mensaje)
                return d
    return _medir_con_ffmpeg(ruta, progreso, cancel, mensaje)


def _minutos(seg: float) -> str:
    """'25.0 min' (o '12 s' si no llega al minuto)."""
    seg = max(0.0, seg)
    if seg < 59.5:
        return f"{seg:.0f} s" if seg >= 9.5 else f"{seg:.1f} s"
    return f"{seg / 60:.1f} min"


def _mmss(seg: float) -> str:
    seg = max(0, int(seg))
    return f"{seg // 60:02d}:{seg % 60:02d}"


def _porcentaje(parte: int, total: int) -> str:
    p = 100.0 * parte / max(1, total)
    if p < 0.01:
        return "menos del 0.01%"
    return f"{p:.2f}%" if p < 1 else f"{p:.1f}%"


def _punto(texto: str) -> str:
    """Cierra la frase (sin poner punto detras de unos puntos suspensivos)."""
    return texto if texto.endswith(("…", ".")) else texto + "."


def _unos(seg: float) -> str:
    """«2 s», «1.5 s», «3.0 min»: lo que dura un tramo, dicho en corto."""
    if seg >= 59.5:
        return _minutos(seg)
    return f"{seg:.0f} s" if seg >= 9.5 or abs(seg - round(seg)) < 0.05 else f"{seg:.1f} s"


def _hacia(instantes: list[float]) -> str:
    if not instantes:
        return ""
    return " hacia " + ", ".join(_mmss(t) for t in instantes[:3]) + ("…" if len(instantes) > 3 else "")


def describir_dano(d: DanoVideo) -> tuple[str, str]:
    """(estado, detalle en español llano) a partir de lo medido. Nunca OK con un cuadro dañado."""
    buenos = d.cuadros_totales - d.cuadros_danados
    if not d.legible or d.cuadros_totales <= 0 or buenos <= 0:
        return FALLO, "No se puede reproducir: no se encontró ningún cuadro de video en buen estado."
    medidas = f" · {d.ancho}×{d.alto}" if d.ancho and d.alto else ""
    n, total = d.cuadros_danados, d.cuadros_totales
    falta_final = d.cortado or (d.esperada is not None and d.duracion < d.esperada - _tolerancia(d.esperada))
    se_detiene = (d.reproducible is not None and not falta_final
                  and d.reproducible < d.duracion - _tolerancia(d.duracion))
    # cuadros que estan en el archivo pero a los que un reproductor no llega (indice dañado)
    de_mas = 0.0
    if d.reproducible is not None and d.fps and not falta_final:
        de_mas = max(0.0, (d.duracion - d.reproducible) - n / d.fps)
        if de_mas * d.fps < 0.5:
            de_mas = 0.0
    se_salta = (f"unos {de_mas:.0f} s" if de_mas >= 1.0 else "algunos cuadros")
    if not (n or falta_final or se_detiene or de_mas or d.sonido_danado or d.otros_errores):
        return OK, f"{_minutos(d.duracion)}{medidas} · se reproduce completo"

    if d.exacto:
        cuantos = (f"{n:,} de {total:,} cuadros dañados" if n != 1 else f"1 de {total:,} cuadros dañado")
    else:       # con ffmpeg se cuentan los cuadros rechazados; el fallo puede arrastrarse a los siguientes
        cuantos = f"al menos {n:,} de {total:,} cuadros dañados"
    cuantos += f" ({_porcentaje(n, total)})"
    varios = len(d.instantes) != 1
    if d.exacto and d.tramo_largo > 1.0:
        # mas de un segundo seguido no es «un salto breve»: es un trozo de imagen que ya no esta
        veras = (f"se perdieron tramos de imagen (el más largo, de unos {_unos(d.tramo_largo)})" if varios
                 else f"se perdió un tramo de unos {_unos(d.tramo_largo)}") + _hacia(d.instantes)
    elif d.exacto:
        veras = ("verás saltos breves" if varios else "verás un salto breve") + _hacia(d.instantes)
    else:
        veras = ("verás fallos de imagen" if varios else "verás un fallo de imagen") + _hacia(d.instantes)

    partes: list[str] = []
    if falta_final:
        if d.esperada is not None and d.esperada - d.duracion >= 0.05:
            texto = (f"{_minutos(d.duracion)} recuperados de {_minutos(d.esperada)} esperados{medidas}: "
                     "al video le falta el final")
        else:       # cortado, pero su cabecera no dice cuanto deberia durar
            texto = f"{_minutos(d.duracion)} recuperados{medidas}: al video le falta el final"
        if n:
            texto += f"; además, {cuantos}: {veras}"
        partes.append(_punto(texto))
    elif se_detiene:
        # (corto a proposito: tiene que caber en tres renglones de la tabla, cifra incluida)
        texto = (f"{_minutos(d.duracion)} · índice dañado: ahora solo se ven {_minutos(d.reproducible)}; "
                 "al repararlo se verá entero.")
        if n:
            texto += f" {cuantos[0].upper()}{cuantos[1:]}."
        partes.append(texto)
    elif n and (n > 0.02 * total or (d.fps and n / d.fps > 30)):
        seg_buenos = buenos / d.fps if d.fps else d.duracion * buenos / total
        partes.append(_punto(f"{_minutos(seg_buenos)} en buen estado de {_minutos(d.duracion)}{medidas} · "
                             f"{cuantos}: {veras}"))
    elif n:
        partes.append(_punto(f"{_minutos(d.duracion)} · {cuantos}: {veras}"))
        if de_mas:
            partes.append(f"Por un fallo en su índice interno, algunos reproductores se saltan además "
                          f"{se_salta}; al repararlo se recuperan.")
    else:
        texto = f"{_minutos(d.duracion)}{medidas} · la imagen se reproduce entera"
        if de_mas:
            texto += (f", pero por un fallo en su índice interno algunos reproductores se saltan "
                      f"{se_salta}; al repararlo se recuperan")
        elif d.otros_errores and not d.sonido_danado:
            texto += ", pero el archivo tiene datos dañados que no se pudieron contar por cuadros"
        partes.append(texto + ".")
    if d.sonido_danado:
        partes.append("El sonido tiene 1 tramo dañado." if d.sonido_danado == 1
                      else f"El sonido tiene {d.sonido_danado:,} tramos dañados.")
    return PARCIAL, " ".join(partes)


def _pierde_tramo(plan: _PlanAvi, fps: float) -> bool:
    """True si lo dañado es mas que unos pocos cuadros sueltos: un tramo que ni se pudo
    localizar (con el sonido que llevaba dentro), mas de un segundo seguido de imagen,
    o una parte apreciable del video. Entonces sustituir cuadros no lo deja «completo»."""
    if not plan.malos:
        return False
    if plan.sin_contar:
        return True
    total = len(plan.video)
    n = len(plan.malos)
    if n > 0.02 * total or (fps and n / fps > 30):
        return True
    racha = ilegibles = 0             # cuadros dañados seguidos / de ellos, sin datos localizables
    previo = None
    for k in plan.malos:
        seguido = previo is not None and k == previo + 1
        racha = racha + 1 if seguido else 1
        if plan.trozos[plan.video[k]][1] < 0:
            ilegibles = ilegibles + 1 if seguido else 1
        else:
            ilegibles = 0
        if racha > max(1.0, fps) or ilegibles >= 2:
            return True
        previo = k
    return False


def _sustituir_cuadros(ruta: Path, avi: _Avi, plan_c: _PlanAvi, tmp: Path, formato: str,
                       progreso: ProgresoCb, cancel: Optional[Cancelador]) -> Optional[_Cand]:
    """El arreglo de verdad para cuadros sueltos dañados de un AVI MJPEG: se reescribe el
    video poniendo, en lugar de cada cuadro dañado, una copia del anterior bueno. Los demas
    cuadros y el sonido se copian tal cual; el indice se rehace. None si no se pudo."""
    malos = set(plan_c.malos)
    trozos = list(plan_c.trozos)
    ultimo: Optional[tuple[bytes, int, int]] = None
    pendientes: list[int] = []          # dañados del principio: tomaran el primer cuadro bueno
    for k, i in enumerate(plan_c.video):
        if k in malos:
            if ultimo is None:
                pendientes.append(i)
            else:
                trozos[i] = (trozos[i][0], ultimo[1], ultimo[2])
        else:
            ultimo = trozos[i]
            for j in pendientes:
                trozos[j] = (trozos[j][0], ultimo[1], ultimo[2])
            pendientes = []
    if ultimo is None or pendientes:
        return None
    rehecho = tmp / "sustituido.avi"
    rehecho.unlink(missing_ok=True)
    with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        n = _volcar_avi(m, avi, trozos, rehecho, cancel, _sub(progreso, 0.0, 0.35))
    if not n:
        return None
    try:
        inf = _info(rehecho)
        c = _generar(tmp, [["-i", str(rehecho)]], formato, inf.vcodec, inf.acodec, duracion=n / avi.fps,
                     progreso=_sub(progreso, 0.35, 1.0), cancel=cancel)
    finally:
        rehecho.unlink(missing_ok=True)
    if c is None:
        return None
    if c.errores or c.origen_malo or abs(c.cuadros - n) > 1:
        c.ruta.unlink(missing_ok=True)      # no quedo limpio: que decidan las otras tecnicas
        return None
    c.sustituidos = len(malos)
    c.instantes = _instantes(plan_c.malos, avi.fps)
    c.tramo_largo = _racha_larga(plan_c.malos) / avi.fps if avi.fps else 0.0
    if any(fl["tipo"] == b"auds" for fl in avi.flujos) and not c.con_audio:
        c.perdidas.append("video sin sonido")
    return c


# --------------------------------------------------------------------------
# reparacion por tipo de contenedor
# --------------------------------------------------------------------------

@dataclass
class _Plan:
    cand: Optional[_Cand] = None
    esperada: Optional[float] = None      # duracion que deberia tener, si se sabe
    motivo: str = ""                      # por que fallo (para el usuario)
    notas: list[str] = field(default_factory=list)


def _reparar_avi(ruta: Path, tmp: Path, formato: str, progreso: ProgresoCb,
                 cancel: Optional[Cancelador]) -> _Plan:
    plan = _Plan()
    avi = _leer_avi(ruta)
    info = _info(ruta)
    fps = avi.fps if avi else (info.fps or 30.0)
    if avi and avi.cuadros_cab:
        plan.esperada = avi.cuadros_cab / avi.fps
    elif info.duracion and (avi is None or not avi.truncado):
        plan.esperada = info.duracion

    def bien(c: Optional[_Cand]) -> bool:
        return (c is not None and not c.errores and not c.origen_malo and
                (plan.esperada is None or c.duracion >= plan.esperada - _tolerancia(plan.esperada)))

    # 0. MJPEG con cuadros sueltos dañados: cada uno se cambia por el anterior bueno
    if avi and avi.mjpeg and Image is not None:
        try:
            plan_c = _escanear_mjpeg(ruta, avi, _sub(progreso, 0.0, 0.2), cancel)
        except (OSError, struct.error, ValueError):
            plan_c = None
        if (plan_c is not None and plan_c.malos and plan_c.estricto
                and 2 * len(plan_c.malos) <= len(plan_c.video)):
            c = _sustituir_cuadros(ruta, avi, plan_c, tmp, formato, _sub(progreso, 0.2, 0.85), cancel)
            if c is not None:
                # solo sera OK si el resultado, medido de nuevo, no tiene ni un cuadro dañado
                # y se reproduce entero (no se da por bueno sin comprobarlo)
                try:
                    d = medir_dano(c.ruta, _sub(progreso, 0.85, 0.99), cancel, "Comprobando el video reparado")
                    c.medido_sano = d.cuadros_danados == 0 and describir_dano(d)[0] == OK
                except (OSError, struct.error, ValueError):
                    c.medido_sano = False
                c.tramo_perdido = _pierde_tramo(plan_c, avi.fps)
                plan.cand = c
                total = len(plan_c.video)
                cortado = plan_c.cortado or avi.truncado
                plan.esperada = (max(avi.cuadros_cab, total) if cortado else total) / avi.fps
                return plan
        progreso = _sub(progreso, 0.2, 1.0)
    # 1. contenedor integro: remux directo
    if avi and not avi.truncado and avi.con_indice and info.legible:
        plan.cand = _generar(tmp, [["-i", str(ruta)]], formato, info.vcodec, info.acodec,
                             duracion=plan.esperada, progreso=_sub(progreso, 0.0, 0.5), cancel=cancel)
        if bien(plan.cand):
            return plan
    # 2a. reconstruccion propia (solo si cada cuadro es independiente, p. ej. MJPEG)
    if avi and avi.intra:
        progreso(0.5, "Reconstruyendo el índice del video")
        rehecho = tmp / "rehecho.avi"
        rehecho.unlink(missing_ok=True)
        datos = _reconstruir_avi(ruta, rehecho, cancel, avi)
        if datos:
            inf2 = _info(rehecho)
            c = _generar(tmp, [["-i", str(rehecho)]], formato, inf2.vcodec, inf2.acodec,
                         duracion=datos["cuadros"] / fps, progreso=_sub(progreso, 0.52, 0.75), cancel=cancel)
            if c is not None and datos["perdidos"]:
                c.perdidas.append("había un tramo dañado en medio que no se pudo aprovechar")
            if c is not None and info.acodec and not c.con_audio:
                c.perdidas.append("video sin sonido")
            plan.cand = _mejor(plan.cand, c)
            if plan.esperada is None and c is not None and not datos["perdidos"]:
                plan.notas.append("la grabación se había cortado; se aprovechó todo lo que contenía el archivo")
        rehecho.unlink(missing_ok=True)
        if bien(plan.cand) and not plan.cand.perdidas:
            return plan
    # 2b. ffmpeg tolerante sobre el original
    if info.legible and (plan.cand is None or plan.cand.errores or not (avi and avi.intra)):
        c = _generar(tmp, [_TOLERANTE_AVI + ["-i", str(ruta)]], formato, info.vcodec, info.acodec,
                     duracion=plan.esperada or info.duracion, progreso=_sub(progreso, 0.75, 0.9), cancel=cancel)
        if c is not None and info.acodec and not c.con_audio:
            c.perdidas.append("video sin sonido")
        plan.cand = _mejor(plan.cand, c)
    # 2c. ultimo recurso para MJPEG: cuadros JPEG por firma
    if plan.cand is None and (avi is None or avi.mjpeg or info.vcodec in (None, "mjpeg")):
        plan.cand = _cand_jpegs(ruta, tmp, formato, fps, _sub(progreso, 0.9, 1.0), cancel)
    if plan.cand is None:
        plan.motivo = "No se encontró ningún cuadro de video aprovechable en el archivo."
    return plan


def _reparar_mp4(ruta: Path, tmp: Path, formato: str, referencia: Optional[Path],
                 progreso: ProgresoCb, cancel: Optional[Cancelador]) -> _Plan:
    plan = _Plan()
    est = _analizar_mp4(ruta)
    if est.moov is not None:
        info = _info(ruta)
        plan.esperada = info.duracion
        if info.legible:
            if not est.mdat_cortado:
                # 1. integro: remux
                plan.cand = _generar(tmp, [["-i", str(ruta)]], formato, info.vcodec, info.acodec,
                                     duracion=info.duracion, progreso=_sub(progreso, 0.0, 0.5), cancel=cancel)
                if plan.cand is not None and not plan.cand.errores and not plan.cand.origen_malo:
                    return plan
            # 4. datos cortados o dañados: hasta donde haya
            c = _generar(tmp, [_TOLERANTE + ["-i", str(ruta)]], formato, info.vcodec, info.acodec,
                         duracion=info.duracion, progreso=_sub(progreso, 0.5, 1.0), cancel=cancel)
            if c is not None and info.acodec and not c.con_audio:
                c.perdidas.append("video sin sonido")
            plan.cand = _mejor(plan.cand, c)
            if plan.cand is not None:
                if est.mdat_cortado:
                    plan.notas.append("al archivo le falta el final")
                return plan
    # 3. sin moov (o moov inservible): reconstruccion
    ref = None
    aviso_ref = ""
    if referencia is not None:
        try:
            ref = _leer_referencia(Path(referencia))
        except _NoSirve as e:
            aviso_ref = str(e)
    try:
        plan.cand = _reconstruir_sin_moov(ruta, est, tmp, formato, ref, progreso, cancel)
        if plan.cand is None:
            plan.motivo = "Se hallaron cuadros de video pero no se pudieron volver a montar."
        elif aviso_ref:
            plan.cand.avisos.append(aviso_ref)
    except _NoSirve as e:
        plan.motivo = (aviso_ref + " " if aviso_ref else "") + str(e)
    if plan.cand is None:
        # camaras antiguas graban MJPEG dentro de MOV: probar cuadros JPEG sueltos
        c = _cand_jpegs(ruta, tmp, formato, 30.0, _sub(progreso, 0.9, 1.0), cancel)
        if c is not None and c.cuadros >= 10:
            c.avisos.append("Se montaron las imágenes sueltas a 30 cuadros por segundo; la velocidad podría no ser la original.")
            plan.cand = c
    elif plan.esperada is None and not plan.cand.perdidas:
        plan.notas.append("no se conoce la duración original; se aprovechó todo lo que contenía el archivo")
    return plan


def _reparar_generico(ruta: Path, tipo: str, tmp: Path, formato: str, progreso: ProgresoCb,
                      cancel: Optional[Cancelador]) -> _Plan:
    plan = _Plan()
    info = _info(ruta)
    if info.legible:
        plan.esperada = info.duracion
        plan.cand = _generar(tmp, [["-i", str(ruta)]], formato, info.vcodec, info.acodec,
                             duracion=info.duracion, progreso=_sub(progreso, 0.0, 0.5), cancel=cancel)
        ok = (plan.cand is not None and not plan.cand.errores and not plan.cand.origen_malo and
              (plan.esperada is None or plan.cand.duracion >= plan.esperada - _tolerancia(plan.esperada)))
        if not ok:
            c = _generar(tmp, [_TOLERANTE + ["-i", str(ruta)]], formato, info.vcodec, info.acodec,
                         duracion=info.duracion, progreso=_sub(progreso, 0.5, 0.9), cancel=cancel)
            plan.cand = _mejor(plan.cand, c)
        if plan.cand is not None and info.acodec and not plan.cand.con_audio:
            plan.cand.perdidas.append("video sin sonido")
    if plan.cand is None and tipo == "DESCONOCIDO":
        plan.cand = _cand_jpegs(ruta, tmp, formato, 30.0, _sub(progreso, 0.9, 1.0), cancel)
        if plan.cand is not None:
            plan.cand.avisos.append("Se montaron las imágenes sueltas a 30 cuadros por segundo; la velocidad podría no ser la original.")
    if plan.cand is None:
        plan.motivo = ("No se reconoce como video ni se encontró nada aprovechable dentro."
                       if tipo == "DESCONOCIDO" else "El video está demasiado dañado: no se pudo rescatar ningún cuadro.")
    return plan


def _carpeta_temporal(carpeta_salida: Path) -> Path:
    carpeta_salida.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=".reparando_", dir=carpeta_salida))


def _entregar(cand: _Cand, carpeta_salida: Path, nombre: str) -> Path:
    """Mueve el candidato a su nombre definitivo sin pisar nada."""
    for _ in range(20):
        destino = ruta_unica(carpeta_salida, nombre)
        try:
            os.rename(cand.ruta, destino)     # en Windows falla si ya existe: nunca sobrescribe
            return destino
        except FileExistsError:
            continue
    raise OSError("No se pudo dar nombre al archivo de salida.")


def _formato_valido(formato: Optional[str]) -> Optional[str]:
    if formato is None:
        return None
    f = str(formato).strip().upper().lstrip(".")
    return f if f in FORMATOS_SALIDA_VIDEO else ""


# --------------------------------------------------------------------------
# API publica
# --------------------------------------------------------------------------

def reparar_video(ruta: Path, carpeta_salida: Path, formato_salida: str | None = None,
                  referencia: Path | None = None, progreso: ProgresoCb = sin_progreso,
                  cancel: Cancelador | None = None) -> ResultadoArchivo:
    """Repara un video dañado y lo deja, validado, en `carpeta_salida`.

    `formato_salida` None = el mismo formato. `referencia` = video sano de la
    misma camara y ajustes (necesario si al MP4/MOV le falta el 'moov').
    Lanza tipos.Cancelado si se cancela (sin dejar archivos a medias).
    """
    ruta, carpeta_salida = Path(ruta), Path(carpeta_salida)
    if not ruta.is_file() or ruta.stat().st_size == 0:
        return ResultadoArchivo(str(ruta), None, "DESCONOCIDO", FALLO, "El archivo no existe o está vacío.")
    tipo = _detectar(ruta)
    formato = _formato_valido(formato_salida)
    if formato == "":
        return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                f"Formato de salida no admitido. Elige uno de: {', '.join(FORMATOS_SALIDA_VIDEO)}.")
    if formato is None:
        formato = _FORMATO_NATURAL.get(tipo, "MP4")
    inseguro = seguridad.motivo_salida_insegura([ruta], carpeta_salida, misma_carpeta=False)
    if inseguro:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, inseguro)   # ni la carpeta temporal se crea
    _comprobar(cancel)
    progreso(0.0, "Analizando el video")
    tmp = _carpeta_temporal(carpeta_salida)
    try:
        if tipo == "AVI":
            plan = _reparar_avi(ruta, tmp, formato, progreso, cancel)
        elif tipo in _FAMILIA_MP4:
            plan = _reparar_mp4(ruta, tmp, formato, referencia, progreso, cancel)
        else:
            plan = _reparar_generico(ruta, tipo, tmp, formato, progreso, cancel)
        cand = plan.cand
        if cand is None or cand.cuadros <= 0:
            return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                    plan.motivo or "No se pudo rescatar nada de este video.")
        completo = plan.esperada is None or cand.duracion >= plan.esperada - _tolerancia(plan.esperada)
        limpio = completo and not cand.errores and not cand.origen_malo and not cand.perdidas
        # Cuadros sueltos sustituidos: es OK si eso era lo unico malo y el resultado, medido
        # de nuevo, no tiene ni un cuadro dañado y se reproduce entero. Si ademas se perdio
        # un tramo (video cortado, sin sonido...), sigue siendo PARCIAL.
        estado = OK if limpio and (not cand.sustituidos
                                   or (cand.medido_sano and not cand.tramo_perdido)) else PARCIAL
        partes: list[str] = []
        if cand.sustituidos:
            n = cand.sustituidos
            partes.append(_punto(
                ("Se sustituyó 1 cuadro dañado" if n == 1 else f"Se sustituyeron {n:,} cuadros dañados")
                + f" por el cuadro anterior ({_porcentaje(n, cand.cuadros)} del video): ahí la imagen "
                + ("se queda quieta un instante" if cand.tramo_largo <= 1.0
                   else f"se queda quieta unos {_unos(cand.tramo_largo)}" if len(cand.instantes) <= 1
                   else f"se queda quieta (hasta unos {_unos(cand.tramo_largo)})")
                + _hacia(cand.instantes)))
        if estado == OK:
            partes.append(f"Dura {_dur(cand.duracion)} y se reproduce entero." if cand.sustituidos
                          else f"Video reparado y comprobado (dura {_dur(cand.duracion)}).")
        elif cand.sustituidos and limpio and cand.tramo_perdido:
            partes.append(f"Dura {_dur(cand.duracion)} y se reproduce entero, pero ese tramo del "
                          "original se perdió.")
        elif cand.sustituidos and limpio:
            partes.append(f"Dura {_dur(cand.duracion)}, pero al comprobarlo todavía tiene algún fallo.")
        else:
            if plan.esperada is not None and not completo:
                partes.append(f"Se recuperaron {_dur(cand.duracion)} de los {_dur(plan.esperada)} "
                              "que debía durar.")
            else:
                partes.append(f"Se recuperaron {_dur(cand.duracion)} de video.")
            if cand.errores or cand.origen_malo:
                partes.append("El original tiene tramos dañados que pueden verse o escucharse mal.")
        if cand.sustituidos and not cand.avisos:
            partes.append("El resto se copió tal cual, sin recomprimir.")
        for t in cand.perdidas + plan.notas:
            partes.append(t[0].upper() + t[1:] + ".")
        partes += cand.avisos
        destino = _entregar(cand, carpeta_salida, f"{ruta.stem}_reparado{_EXT[formato]}")
        progreso(1.0, "Listo")
        return ResultadoArchivo(str(ruta), destino, formato, estado, " ".join(partes), destino.stat().st_size)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def diagnosticar_video(ruta: Path, progreso: ProgresoCb = sin_progreso,
                       cancel: Cancelador | None = None) -> Diagnostico:
    """Dice si el video esta sano (decodificandolo entero) y, si no, que le pasa.

    Decodificar entero un video grande tarda: `progreso` informa del avance y
    `cancel` permite detenerlo (mata ffmpeg y lanza tipos.Cancelado).
    """
    ruta = Path(ruta)
    if not ruta.is_file() or ruta.stat().st_size == 0:
        return Diagnostico(ruta, "DESCONOCIDO", False, ["El archivo no existe o está vacío."], False, "")
    tipo = _detectar(ruta)
    problemas: list[str] = []
    sugerencia = ""
    reparable = True
    if tipo == "AVI":
        avi = _leer_avi(ruta)
        if avi is None:
            problemas.append("El comienzo del video, donde dice cómo está grabado, está dañado.")
            sugerencia = "Se intentará rescatar las imágenes una a una (posiblemente sin sonido)."
        else:
            if avi.truncado:
                problemas.append("El video está cortado: le falta el final (la grabación no se cerró bien).")
            elif not avi.con_indice:
                problemas.append("Al video le falta el índice (la cámara no terminó de guardarlo).")
            if problemas:
                sugerencia = "Se rehará el índice del video y se recuperará hasta donde haya datos."
    elif tipo in _FAMILIA_MP4:
        est = _analizar_mp4(ruta)
        if est.moov is None:
            problemas.append("Al video le falta la parte que dice cómo está grabado "
                             "(la cámara no terminó de guardarlo).")
            sugerencia = ("Se intentará deducir cómo está grabado a partir de los cuadros, también el "
                          "sonido, con la velocidad supuesta. Con un video sano de la misma cámara y los "
                          "mismos ajustes como archivo de referencia sale exacto.")
        elif est.mdat_cortado:
            problemas.append("El video está cortado: le falta el final.")
            sugerencia = "Se recuperará hasta donde haya datos."
    elif tipo == "DESCONOCIDO":
        problemas.append("No se reconoce como video.")
    if not problemas or tipo == "DESCONOCIDO":
        dano = medir_dano(ruta, progreso, cancel, "Revisando el video")
        if not dano.legible:
            if tipo == "DESCONOCIDO":
                reparable = False
                sugerencia = "No parece un video; si lo era, está demasiado dañado."
            else:
                problemas.append("No se puede abrir el video.")
                sugerencia = "Se intentará rescatar lo que se pueda leer."
        else:
            if tipo == "DESCONOCIDO":
                problemas.clear()
            estado, detalle = describir_dano(dano)
            if estado != OK:
                problemas.append(detalle)
            if problemas and not sugerencia:
                if "índice dañado:" in detalle:
                    # el detalle ya dice que al repararlo se vera entero; lo justo para que quepa
                    sugerencia = ("Cada cuadro dañado se cambia por el anterior."
                                  if dano.exacto and dano.cuadros_danados else "")
                elif "al repararlo se" in detalle:
                    # el detalle ya dice que se gana al repararlo: solo falta lo de los cuadros
                    sugerencia = ("Cada cuadro dañado se cambia por el cuadro anterior."
                                  if dano.exacto and dano.cuadros_danados else "")
                elif dano.exacto and dano.cuadros_danados and estado == PARCIAL:
                    sugerencia = ("Al repararlo, cada cuadro dañado se sustituye por el cuadro anterior bueno "
                                  "y se rehace el índice; el resto del video no se toca.")
                    if dano.pierde_tramo:
                        sugerencia += (" No quedará como nuevo: esa parte de la imagen se perdió y ahí "
                                       "se verá la imagen parada.")
                else:
                    sugerencia = "Se recuperará todo lo que se pueda reproducir."
    sano = not problemas
    if sano:
        reparable = False
        sugerencia = "El video está bien; no necesita reparación."
    return Diagnostico(ruta, tipo, sano, problemas, reparable, sugerencia)


def convertir_video(ruta: Path, carpeta_salida: Path, formato: str,
                    progreso: ProgresoCb = sin_progreso,
                    cancel: Cancelador | None = None) -> ResultadoArchivo:
    """Convierte un video (que se supone sano) a otro formato y valida el resultado."""
    ruta, carpeta_salida = Path(ruta), Path(carpeta_salida)
    if not ruta.is_file() or ruta.stat().st_size == 0:
        return ResultadoArchivo(str(ruta), None, "DESCONOCIDO", FALLO, "El archivo no existe o está vacío.")
    tipo = _detectar(ruta)
    fmt = _formato_valido(formato)
    if not fmt:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                f"Formato de salida no admitido. Elige uno de: {', '.join(FORMATOS_SALIDA_VIDEO)}.")
    inseguro = seguridad.motivo_salida_insegura([ruta], carpeta_salida, misma_carpeta=False)
    if inseguro:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, inseguro)
    _comprobar(cancel)
    progreso(0.0, "Analizando el video")
    info = _info(ruta)
    if not info.legible:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                "No se puede abrir el video. Si está dañado, prueba antes a repararlo.")
    tmp = _carpeta_temporal(carpeta_salida)
    try:
        cand = _generar(tmp, [["-i", str(ruta)]], fmt, info.vcodec, info.acodec, duracion=info.duracion,
                        progreso=progreso, cancel=cancel)
        if cand is None:
            return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                    "No se pudo convertir el video. Si está dañado, prueba antes a repararlo.")
        if info.acodec and not cand.con_audio:
            cand.perdidas.append("video sin sonido")
        completo = info.duracion is None or cand.duracion >= info.duracion - _tolerancia(info.duracion)
        estado = OK if (completo and not cand.errores and not cand.origen_malo and not cand.perdidas) else PARCIAL
        if estado == OK:
            partes = [f"Convertido a {fmt} y comprobado (dura {_dur(cand.duracion)})."]
        else:
            partes = [f"Se convirtieron {_dur(cand.duracion)} de los "
                      f"{_dur(info.duracion or cand.duracion)} que dura el video."
                      if not completo else f"Convertido a {fmt} (dura {_dur(cand.duracion)})."]
            if cand.errores or cand.origen_malo:
                partes.append("El video original tiene tramos dañados que pueden verse o escucharse mal.")
        partes += [t[0].upper() + t[1:] + "." for t in cand.perdidas] + cand.avisos
        destino = _entregar(cand, carpeta_salida, f"{ruta.stem}{_EXT[fmt]}")
        progreso(1.0, "Listo")
        return ResultadoArchivo(str(ruta), destino, fmt, estado, " ".join(partes), destino.stat().st_size)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
