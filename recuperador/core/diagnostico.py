"""Diagnostico de un archivo suelto: decide por CONTENIDO si es foto o video y
pregunta al motor que corresponde. No escribe nada; el archivo solo se lee."""
from __future__ import annotations

from pathlib import Path

from . import firmas
from .tipos import Cancelador, Diagnostico, ProgresoCb, sin_progreso

FOTO, VIDEO, SONIDO, OTRO = "foto", "video", "sonido", "otro"

# Tipos que devuelve firmas.detectar_tipo, repartidos por clase. La interfaz
# (servicio/utiles.py) saca de aqui que es foto y que es video, para no divergir.
FIRMAS_FOTO = frozenset({"JPG", "PNG", "GIF", "BMP", "TIFF", "NEF", "CR2", "ARW", "DNG",
                         "HEIC", "AVIF", "WEBP", "CR3"})
FIRMAS_VIDEO = frozenset({"AVI", "MP4", "MOV", "3GP", "MKV", "WEBM", "MTS", "TS"})
FIRMAS_SONIDO = frozenset({"WAV", "M4A"})
_FIRMA_FOTO, _FIRMA_VIDEO, _FIRMA_SONIDO = FIRMAS_FOTO, FIRMAS_VIDEO, FIRMAS_SONIDO

# Extensiones (solo se usan cuando el contenido no deja claro que es)
_EXT_FOTO = {"jpg", "jpeg", "jpe", "jfif", "mpo", "png", "gif", "bmp", "dib", "tif", "tiff",
             "webp", "heic", "heif", "avif", "nef", "nrw", "cr2", "cr3", "arw", "dng"}
_EXT_VIDEO = {"avi", "mp4", "m4v", "mov", "qt", "3gp", "3g2", "mkv", "webm", "mts", "m2ts",
              "m2t", "ts", "mpg", "mpeg", "vob", "wmv", "asf", "flv"}
_EXT_SONIDO = {"wav", "m4a", "mp3", "aac", "ogg", "flac", "wma"}

# Fotos que se reconocen pero que el motor de fotos no sabe abrir
_FOTO_SIN_MOTOR = {"HEIC", "AVIF", "CR3"}

_CABEZA = 64 * 1024


def clasificar(ruta: Path) -> tuple[str, str]:
    """(clase, tipo) de un archivo: clase es 'foto', 'video', 'sonido' u 'otro';
    tipo es el formato segun su firma ("JPG", "AVI"...) o "" si no tiene firma clara.

    Manda el contenido. La extension solo desempata cuando el comienzo del
    archivo esta destruido y no se reconoce ninguna firma.
    """
    ruta = Path(ruta)
    try:
        with open(ruta, "rb") as f:
            cabeza = f.read(_CABEZA)
    except OSError:
        return OTRO, ""
    if not cabeza:
        return OTRO, ""
    tipo = firmas.detectar_tipo(cabeza)
    if tipo in _FIRMA_FOTO:
        return FOTO, tipo
    if tipo in _FIRMA_VIDEO:
        return VIDEO, tipo
    if tipo in _FIRMA_SONIDO:
        return SONIDO, tipo

    # sin firma clara al principio: firmas mas raras que conoce el motor de video (MPG, FLV, WMV...)
    from . import reparar_video
    if reparar_video.es_video(ruta):
        return VIDEO, ""
    ext = ruta.suffix.lower().lstrip(".")
    if ext in _EXT_VIDEO:
        return VIDEO, ""
    if ext in _EXT_FOTO:
        return FOTO, ""
    if ext in _EXT_SONIDO:
        return SONIDO, ext.upper()
    from . import reparar_imagen
    if reparar_imagen.es_imagen(ruta):       # foto con basura delante o cabecera rota
        return FOTO, ""
    return OTRO, ""


def diagnosticar(ruta: Path, progreso: ProgresoCb = sin_progreso,
                 cancel: Cancelador | None = None) -> Diagnostico:
    """Dice que es de verdad el archivo, si esta sano y que haria la reparacion.

    `progreso` y `cancel` son opcionales: revisar un video largo lo decodifica
    entero y puede tardar; con ellos la interfaz muestra el avance y puede pararlo
    (se lanza tipos.Cancelado).
    """
    ruta = Path(ruta)
    try:
        if not ruta.is_file():
            return Diagnostico(ruta, "DESCONOCIDO", False, ["El archivo no existe."], False, "")
        if ruta.stat().st_size == 0:
            return Diagnostico(ruta, "DESCONOCIDO", False, ["El archivo está vacío (0 bytes)."], False,
                               "No hay nada que rescatar dentro de este archivo.")
    except OSError as e:
        return Diagnostico(ruta, "DESCONOCIDO", False, [f"No se pudo leer el archivo: {e}"], False, "")

    clase, tipo = clasificar(ruta)
    if clase == VIDEO:
        from . import reparar_video
        return reparar_video.diagnosticar_video(ruta, progreso=progreso, cancel=cancel)
    if clase == FOTO:
        if tipo in _FOTO_SIN_MOTOR:
            return Diagnostico(ruta, tipo, False,
                               [f"Es una foto {tipo}; este programa todavía no sabe revisar ese formato."],
                               False, "Ábrela con el programa de tu cámara o teléfono.")
        from . import reparar_imagen
        return reparar_imagen.diagnosticar_imagen(ruta)
    if clase == SONIDO:
        return Diagnostico(ruta, tipo or "DESCONOCIDO", False,
                           ["Es un archivo de sonido; este programa solo repara fotos y videos."],
                           False, "")
    return Diagnostico(ruta, "DESCONOCIDO", False,
                       ["No se reconoce como foto ni como video."], False,
                       "Si era una foto o un video, está demasiado dañado para saberlo.")
