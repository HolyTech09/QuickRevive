"""Conversion de formato: decide por CONTENIDO si el archivo es foto o video y
llama al motor que corresponde. El origen solo se lee; nunca se sobrescribe nada."""
from __future__ import annotations

from pathlib import Path

from . import diagnostico
from .tipos import FALLO, Cancelador, ProgresoCb, ResultadoArchivo, sin_progreso

_ALIAS = {"JPEG": "JPG", "TIF": "TIFF"}


def _formatos() -> tuple[list[str], list[str]]:
    from .reparar_imagen import FORMATOS_SALIDA_IMAGEN
    from .reparar_video import FORMATOS_SALIDA_VIDEO
    return list(FORMATOS_SALIDA_IMAGEN), list(FORMATOS_SALIDA_VIDEO)


def es_video(ruta: Path) -> bool:
    """True si el archivo es un video segun su contenido (la extension solo desempata
    cuando el comienzo esta destruido)."""
    return diagnostico.clasificar(Path(ruta))[0] == diagnostico.VIDEO


def convertir(ruta: Path, carpeta_salida: Path, formato: str,
              progreso: ProgresoCb = sin_progreso,
              cancel: Cancelador | None = None) -> ResultadoArchivo:
    """Convierte una foto o un video a `formato` y deja el resultado, validado, en
    `carpeta_salida`. Lanza tipos.Cancelado si se cancela."""
    ruta, carpeta_salida = Path(ruta), Path(carpeta_salida)
    if cancel is not None:
        cancel.comprobar()
    fotos, videos = _formatos()
    fmt = str(formato or "").strip().upper().lstrip(".")
    fmt = _ALIAS.get(fmt, fmt)

    def fallo(tipo: str, motivo: str) -> ResultadoArchivo:
        return ResultadoArchivo(str(ruta), None, tipo or "DESCONOCIDO", FALLO, motivo)

    try:
        if not ruta.is_file() or ruta.stat().st_size == 0:
            return fallo("", "El archivo no existe o está vacío.")
    except OSError as e:
        return fallo("", f"No se pudo leer el archivo: {e}")
    if fmt not in fotos and fmt not in videos:
        return fallo("", f"Formato de salida no admitido: {formato}. "
                         f"Usa uno de: {', '.join(fotos + videos)}.")

    clase, tipo = diagnostico.clasificar(ruta)
    if clase == diagnostico.VIDEO:
        if fmt not in videos:
            return fallo(tipo, f"Es un video: solo se puede convertir a {', '.join(videos)}, no a {fmt}.")
        from . import reparar_video
        return reparar_video.convertir_video(ruta, carpeta_salida, fmt, progreso=progreso, cancel=cancel)
    if clase == diagnostico.FOTO:
        if fmt not in fotos:
            return fallo(tipo, f"Es una foto: solo se puede convertir a {', '.join(fotos)}, no a {fmt}.")
        from . import reparar_imagen
        progreso(0.0, "Convirtiendo la foto")
        res = reparar_imagen.convertir_imagen(ruta, carpeta_salida, fmt)
        if cancel is not None:
            cancel.comprobar()
        progreso(1.0, "Listo")
        return res
    if clase == diagnostico.SONIDO:
        return fallo(tipo, "Es un archivo de sonido; este programa solo convierte fotos y videos.")
    return fallo("", "No se reconoce como foto ni como video, así que no se puede convertir.")
