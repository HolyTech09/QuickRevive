"""Mejorar fotos viejas o escaneadas: los mismos pasos que un cuadro de video.

Clásico: quitar ruido (hqdn3d) y agrandar con Lanczos + nitidez (cas), con ffmpeg.
IA: quitar ruido y agrandar x4 con Real-ESRGAN devolviendo la textura del original (el modelo
de mejorar_ia, en la tarjeta gráfica), y llevar al tamaño final. La IA de video no aplica a una
foto sola: se usa la IA de imagen.

El original solo se lee. El resultado se guarda aparte (JPG de calidad 95 con los datos de la
cámara, o PNG si el original era PNG/TIFF/BMP), y es OK solo si se vuelve a abrir entero y con
el tamaño pedido.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from . import mejorar as mj
from . import reparar_video as rv
from . import seguridad
from .tipos import FALLO, OK, Cancelador, ProgresoCb, ResultadoArchivo, sin_progreso

SIN_PERDIDA = {"PNG", "TIFF", "TIF", "BMP"}


def _banderas() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _abrir(ruta: Path, tmp: Path):
    """La foto en RGB, ya girada como la ve la gente (EXIF), y sus datos EXIF (o None)."""
    from PIL import Image, ImageOps
    try:
        im = Image.open(ruta)
        im.load()
    except Exception:       # noqa: BLE001 - formatos que Pillow no abre (HEIC...): ffmpeg
        png = tmp / "entrada.png"
        r = subprocess.run([rv._ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-i", str(ruta),
                            "-frames:v", "1", str(png)], capture_output=True, creationflags=_banderas())
        if r.returncode != 0 or not png.is_file():
            return None, None
        im = Image.open(png)
        im.load()
    exif = im.getexif()
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P"):
        fondo = Image.new("RGB", im.size, (255, 255, 255))      # transparencia: sobre blanco
        im = im.convert("RGBA")
        fondo.paste(im, mask=im.getchannel("A"))
        im = fondo
    else:
        im = im.convert("RGB")
    if exif:
        exif[0x0112] = 1          # ya está girada
    return im, exif


def _filtrar(im, filtros: str, tmp: Path):
    """Pasa la foto por filtros de ffmpeg y la devuelve (Pillow)."""
    from PIL import Image
    if not filtros:
        return im
    entrada, salida = tmp / "f_entrada.png", tmp / "f_salida.png"
    im.save(entrada)
    r = subprocess.run([rv._ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(entrada),
                        "-vf", filtros + ",format=rgb24", "-frames:v", "1", str(salida)],
                       capture_output=True, creationflags=_banderas())
    if r.returncode != 0 or not salida.is_file():
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[-200:] or "ffmpeg no pudo filtrar la foto")
    out = Image.open(salida)
    out.load()
    return out.convert("RGB")


def mejorar_foto(ruta: Path, carpeta_salida: Path, opciones: Optional[mj.OpcionesMejora] = None,
                 progreso: ProgresoCb = sin_progreso, cancel: Optional[Cancelador] = None) -> ResultadoArchivo:
    import numpy as np
    from PIL import Image
    op = opciones or mj.OpcionesMejora()
    ruta, carpeta_salida = Path(ruta), Path(carpeta_salida)
    tipo = ruta.suffix.upper().lstrip(".") or "DESCONOCIDO"
    if not ruta.is_file() or ruta.stat().st_size == 0:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, "El archivo no existe o está vacío.")
    if op.resolucion not in mj.RESOLUCIONES:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, "Opciones de mejora no válidas.")
    inseguro = seguridad.motivo_salida_insegura([ruta], carpeta_salida, misma_carpeta=False)
    if inseguro:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, inseguro)
    ia = op.metodo in ("ia", "ia_video")
    if ia:
        from . import mejorar_ia
        motivo = mejorar_ia.motivo_no_disponible()
        if motivo:
            return ResultadoArchivo(str(ruta), None, tipo, FALLO, motivo)
    tmp = rv._carpeta_temporal(carpeta_salida)
    try:
        progreso(0.0, "Abriendo la foto")
        im, exif = _abrir(ruta, tmp)
        if im is None:
            return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                    "No se puede abrir la foto. Si está dañada, repárala primero en «Reparar archivos».")
        rv._comprobar(cancel)
        ancho, alto = im.size
        destino = mj.tamano_destino(ancho, alto, (1, 1), op.resolucion)
        if destino[0] <= ancho and destino[1] <= alto:   # no se agranda: se queda con su tamaño exacto
            destino = (ancho, alto)
        agrandar = destino[0] > ancho or destino[1] > alto
        limpiar = "hqdn3d=3:2.5:0:0" if op.limpiar_imagen else ""
        if ia and agrandar:
            from . import mejorar_ia
            progreso(0.1, "Limpiando la foto" if limpiar else "Preparando la foto")
            base = _filtrar(im, limpiar, tmp)
            rv._comprobar(cancel)
            progreso(0.25, "La inteligencia artificial está agrandando la foto")
            sesion = mejorar_ia._sesion()
            cuadro = np.asarray(base, np.uint8)
            if mejorar_ia.es_completo(sesion):
                grande = mejorar_ia.agrandar_cuadro(sesion, cuadro, op.textura)
            else:
                grande = mejorar_ia.devolver_textura(cuadro, mejorar_ia.agrandar_cuadro(sesion, cuadro), op.textura)
            rv._comprobar(cancel)
            progreso(0.85, "Llevando al tamaño final")
            final = Image.fromarray(grande).resize(destino, Image.LANCZOS)
        else:
            progreso(0.2, "Mejorando la foto")
            filtros = [limpiar] if limpiar else []
            if agrandar:
                filtros += [f"scale={destino[0]}:{destino[1]}:flags=lanczos+accurate_rnd+full_chroma_int",
                            "cas=0.5"]
            final = _filtrar(im, ",".join(filtros), tmp)
        rv._comprobar(cancel)
        sin_perdida = tipo in SIN_PERDIDA
        ext = ".png" if sin_perdida else ".jpg"
        candidato = tmp / f"mejorada{ext}"
        if sin_perdida:
            final.save(candidato, optimize=True)
        else:
            final.save(candidato, quality=95, subsampling=0, **({"exif": exif.tobytes()} if exif else {}))
        progreso(0.95, "Comprobando el resultado")
        try:
            with Image.open(candidato) as comp:
                comp.load()
                tam_ok = comp.size == destino
        except Exception:   # noqa: BLE001
            return ResultadoArchivo(str(ruta), None, tipo, FALLO, "El resultado no se pudo abrir; no se guardó.")
        partes = []
        if agrandar:
            partes.append(f"Agrandada de {ancho}×{alto} a {destino[0]}×{destino[1]}"
                          + (" con inteligencia artificial, conservando la textura del original" if ia else "")
                          + ".")
        elif mj.RESOLUCIONES.get(op.resolucion):
            partes.append(f"Ya era de {ancho}×{alto}: no se agrandó.")
        if op.limpiar_imagen:
            partes.append("Se limpió el ruido y el grano.")
        if not agrandar and not op.limpiar_imagen:
            partes.append("No había nada que hacer con estas opciones: se guardó una copia.")
        partes.append("Comprobado: se abre entera.")
        nombre = f"{ruta.stem}_mejorada{ext}"
        entregado = rv._entregar(rv._Cand(candidato, 1, 0.0, [], False), carpeta_salida, nombre)
        progreso(1.0, "Listo")
        return ResultadoArchivo(str(ruta), entregado, ext.lstrip(".").upper(),
                                OK if tam_ok else FALLO, " ".join(partes), entregado.stat().st_size)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
