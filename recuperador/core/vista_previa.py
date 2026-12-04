"""Vista previa de «Mejorar»: un cuadro del video antes y despues, con el metodo elegido.

Sirve para ver el resultado en segundos antes de lanzar un trabajo que puede durar una hora.
El original solo se lee. Las imagenes salen al tamaño final (para poder verlas al 100 %).
"""
from __future__ import annotations

import base64
import io
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from . import mejorar as mj
from . import reparar_video as rv
from .tipos import Cancelador

_VECINOS = 3            # IA de video: cuadros a cada lado del elegido (mira 7 en total)
_cache: dict = {}
_cerrojo = threading.Lock()


def _crudos(ruta: Path, filtros: str, segundo: float, n: int, ancho: int, alto: int) -> list:
    """n cuadros RGB (alto, ancho, 3) desde `segundo`, pasados por `filtros`."""
    import numpy as np
    r = subprocess.run([rv._ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-ss", f"{max(0.0, segundo):.3f}",
                        "-i", str(ruta), "-map", "0:v:0", "-vf", filtros, "-frames:v", str(n),
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       creationflags=mj._banderas(), timeout=300)
    tam = ancho * alto * 3
    datos = r.stdout
    return [np.frombuffer(datos[i:i + tam], np.uint8).reshape(alto, ancho, 3)
            for i in range(0, len(datos) - tam + 1, tam)]


def _jpeg(imagen, calidad: int = 90) -> str:
    from PIL import Image
    b = io.BytesIO()
    Image.fromarray(imagen).save(b, "JPEG", quality=calidad)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode("ascii")


def _a_tamano(imagen, destino: tuple[int, int], filtro: str = "lanczos"):
    import numpy as np
    from PIL import Image
    if imagen.shape[1] == destino[0] and imagen.shape[0] == destino[1]:
        return imagen
    f = Image.LANCZOS if filtro == "lanczos" else Image.BICUBIC
    return np.asarray(Image.fromarray(imagen).resize(destino, f))


def _sesion_ia():
    with _cerrojo:
        if "ia" not in _cache:
            from . import mejorar_ia
            _cache["ia"] = mejorar_ia._sesion()
        return _cache["ia"]


def _red_video():
    with _cerrojo:
        if "vsr" not in _cache:
            from . import mejorar_vsr
            _cache["vsr"] = mejorar_vsr.Red()
        return _cache["vsr"]


def informacion(ruta: Path) -> Optional[dict]:
    """Datos del video para la interfaz, o None si no se puede abrir."""
    v = mj._examinar(Path(ruta), None)
    if v is None:
        return None
    return {"ancho": v.ancho, "alto": v.alto, "fps": v.fps, "duracion": v.duracion, "codec": v.vcodec,
            "sonido": v.acodec, "frecuencia": v.frecuencia, "entrelazado": v.entrelazado}


def fotograma(ruta: Path, segundo: float = 0.0, ancho: int = 320) -> Optional[str]:
    """Un cuadro chico del video como data URI (para tiras de miniaturas)."""
    r = subprocess.run([rv._ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-ss", f"{max(0.0, segundo):.3f}",
                        "-i", str(ruta), "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={ancho}:-2",
                        "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "pipe:1"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       creationflags=mj._banderas(), timeout=60)
    if not r.stdout:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode("ascii")


def vista_previa_foto(ruta: Path, opciones: mj.OpcionesMejora) -> dict:
    """Lo mismo para una foto: se mejora entera (tarda unos segundos) en una carpeta temporal."""
    import tempfile

    import numpy as np
    from PIL import Image
    from .mejorar_foto import mejorar_foto
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="recuperador_vista_") as d:
        r = mejorar_foto(Path(ruta), Path(d), opciones)
        if r.salida is None:
            raise ValueError(r.detalle)
        with Image.open(r.salida) as im:
            despues = np.asarray(im.convert("RGB"))
        from .mejorar_foto import _abrir
        im, _ = _abrir(Path(ruta), Path(d))
        original = np.asarray(im)
    destino = (despues.shape[1], despues.shape[0])
    return {"antes": _jpeg(_a_tamano(original, destino, "bicubic")), "despues": _jpeg(despues),
            "ancho": destino[0], "alto": destino[1], "segundo": 0.0, "duracion": 0.0,
            "ancho_original": int(original.shape[1]), "alto_original": int(original.shape[0]),
            "tardo": time.monotonic() - t0}


def vista_previa(ruta: Path, opciones: mj.OpcionesMejora, segundo: Optional[float] = None,
                 cancel: Optional[Cancelador] = None) -> dict:
    """{antes, despues (data URI JPEG al tamaño final), ancho, alto, segundo, duracion,
    ancho_original, alto_original, tardo}."""
    t0 = time.monotonic()
    ruta = Path(ruta)
    v = mj._examinar(ruta, cancel)
    if v is None:
        raise ValueError("No se puede abrir el video. Si está dañado, repáralo primero en «Reparar archivos».")
    dur = v.duracion or 0.0
    if segundo is None:
        segundo = dur * 0.4
    segundo = min(max(0.0, segundo), max(0.0, dur - 0.2))
    destino = mj.tamano_destino(v.ancho, v.alto, v.sar, opciones.resolucion)
    w0 = int(round(v.ancho * v.sar[0] / v.sar[1])) // 2 * 2
    # el original tal cual (sin limpiar), con pixeles cuadrados
    crudo = _crudos(ruta, f"scale={w0}:{v.alto},setsar=1,format=rgb24", segundo, 1, w0, v.alto)
    if not crudo:
        raise ValueError("No se pudo leer ese momento del video.")
    antes = _a_tamano(crudo[0], destino, "bicubic")
    previos = mj.filtros_video(v, opciones, destino, escalar=False).replace(
        "setsar=1,format=yuv420p", f"scale={w0}:{v.alto},setsar=1,format=rgb24")
    textura = getattr(opciones, "textura", 0.6)
    if opciones.metodo == "clasico":
        filtros = mj.filtros_video(v, opciones, destino) + ",format=rgb24"
        hecho = _crudos(ruta, filtros, segundo, 1, destino[0], destino[1])
        despues = hecho[0] if hecho else antes
    elif opciones.metodo == "ia":
        from . import mejorar_ia
        cuadro = _crudos(ruta, previos, segundo, 1, w0, v.alto)[0]
        sesion = _sesion_ia()
        if mejorar_ia.es_completo(sesion):
            grande = mejorar_ia.agrandar_cuadro(sesion, cuadro, textura)
        else:
            grande = mejorar_ia.devolver_textura(cuadro, mejorar_ia.agrandar_cuadro(sesion, cuadro), textura)
        despues = _a_tamano(grande, destino)
    else:
        fps = v.fps or 30.0
        desde = max(0.0, segundo - _VECINOS / fps)
        cuadros = _crudos(ruta, previos, desde, 2 * _VECINOS + 1, w0, v.alto)
        if not cuadros:
            raise ValueError("No se pudo leer ese momento del video.")
        centro = min(len(cuadros) - 1, int(round((segundo - desde) * fps)))
        grandes = _red_video().tramo(cuadros, textura, cancel)
        despues = _a_tamano(grandes[centro], destino)
    return {"antes": _jpeg(antes), "despues": _jpeg(despues), "ancho": destino[0], "alto": destino[1],
            "segundo": segundo, "duracion": dur, "ancho_original": w0, "alto_original": int(v.alto),
            "tardo": time.monotonic() - t0}
