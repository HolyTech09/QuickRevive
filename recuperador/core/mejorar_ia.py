"""Agrandar video con inteligencia artificial (Real-ESRGAN General x4v3, en ONNX).

Cadena: ffmpeg decodifica (y desentrelaza / limpia) -> cada cuadro pasa por la red, que lo
agranda x4 reconstruyendo detalle -> ffmpeg lo lleva al tamaño final y lo comprime, con el
sonido del original. Usa la tarjeta grafica si onnxruntime trae DirectML; si no, el procesador.

Nada de red: el modelo tiene que estar ya en la carpeta `modelos/` del programa.
"""
from __future__ import annotations

import subprocess
import sys
import threading
from fractions import Fraction
from pathlib import Path
from typing import Optional

from . import reparar_video as rv
from .tipos import Cancelado, Cancelador, ProgresoCb

MODELO = Path(__file__).resolve().parents[2] / "modelos" / "realesr-general-x4v3.onnx"
# El mismo modelo con la textura y las conversiones dentro (herramientas/armar_modelo_ia.py):
# con el, la tarjeta grafica hace todo el trabajo de cada cuadro.
MODELO_COMPLETO = MODELO.with_name("realesr-general-x4v3-textura.onnx")
ESCALA = 4
_TESELA = 512          # pixeles de entrada por lado y pasada (acota la memoria de la tarjeta)
_SOLAPE = 12


def motivo_no_disponible() -> str:
    """'' si se puede usar; si no, que falta (texto para el usuario)."""
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return ("El modo de inteligencia artificial necesita el paquete onnxruntime (o onnxruntime-directml "
                "para usar la tarjeta gráfica). Instálalo con pip o usa el modo clásico.")
    if not MODELO.is_file():
        return (f"Falta el modelo de inteligencia artificial: copia «{MODELO.name}» en la carpeta "
                f"«{MODELO.parent}» o usa el modo clásico.")
    return ""


def usa_tarjeta_grafica() -> bool:
    try:
        import onnxruntime as ort
    except ImportError:
        return False
    return "DmlExecutionProvider" in ort.get_available_providers() or \
        "CUDAExecutionProvider" in ort.get_available_providers()


def _sesion(completo: bool = True):
    """Sesion de onnxruntime: el modelo completo si esta (y se pide); si no, el basico."""
    import onnxruntime as ort
    ruta = MODELO_COMPLETO if completo and MODELO_COMPLETO.is_file() else MODELO
    opciones = ort.SessionOptions()
    disponibles = ort.get_available_providers()
    proveedores = [p for p in ("DmlExecutionProvider", "CUDAExecutionProvider") if p in disponibles]
    if "DmlExecutionProvider" in proveedores:
        opciones.enable_mem_pattern = False
        opciones.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    proveedores.append("CPUExecutionProvider")
    try:
        return ort.InferenceSession(str(ruta), opciones, providers=proveedores)
    except Exception:
        return ort.InferenceSession(str(ruta), ort.SessionOptions(), providers=["CPUExecutionProvider"])


def es_completo(sesion) -> bool:
    return sesion.get_inputs()[0].type == "tensor(uint8)"


def agrandar_cuadro(sesion, cuadro, fuerza: float = 0.0):
    """cuadro: array (alto, ancho, 3) uint8 RGB -> array (4*alto, 4*ancho, 3) uint8.
    Se procesa por teselas que se solapan un poco para que no se noten las juntas.
    Con el modelo completo, `fuerza` es la textura devuelta (se calcula en la tarjeta grafica);
    con el basico se ignora (ver devolver_textura)."""
    import numpy as np
    alto, ancho = cuadro.shape[:2]
    entrada = sesion.get_inputs()[0].name
    completo = es_completo(sesion)
    salida = np.empty((alto * ESCALA, ancho * ESCALA, 3), np.uint8)
    for y0 in range(0, alto, _TESELA):
        for x0 in range(0, ancho, _TESELA):
            y1, x1 = min(alto, y0 + _TESELA), min(ancho, x0 + _TESELA)
            ya, xa = max(0, y0 - _SOLAPE), max(0, x0 - _SOLAPE)
            yb, xb = min(alto, y1 + _SOLAPE), min(ancho, x1 + _SOLAPE)
            if completo:
                x = np.ascontiguousarray(cuadro[ya:yb, xa:xb][None])
                y = sesion.run(None, {entrada: x, "fuerza": np.array(fuerza, np.float32)})[0][0]
            else:
                trozo = cuadro[ya:yb, xa:xb].astype(np.float32) / 255.0
                x = np.ascontiguousarray(trozo.transpose(2, 0, 1)[None])
                y = sesion.run(None, {entrada: x})[0][0]
                y = (np.clip(y, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8).transpose(1, 2, 0)
            oy, ox = (y0 - ya) * ESCALA, (x0 - xa) * ESCALA
            salida[y0 * ESCALA:y1 * ESCALA, x0 * ESCALA:x1 * ESCALA] = \
                y[oy:oy + (y1 - y0) * ESCALA, ox:ox + (x1 - x0) * ESCALA]
    return salida


TEXTURA = 0.6          # cuanto detalle fino del agrandado clasico se devuelve a la IA (0 = nada)
_RADIO_TEXTURA = 6     # pixeles (en el tamaño x4): lo que es mas fino que esto cuenta como textura


def devolver_textura(cuadro, grande, fuerza: float = TEXTURA):
    """La red alisa la textura fina (tela, piel, pelo). Se toma el agrandado clasico (Lanczos) del
    mismo cuadro, se le queda solo el detalle fino (lo que quita un desenfoque) y se suma a la
    salida de la IA: bordes de la IA y textura del original. `fuerza` 1.0 trae tambien el grano."""
    import numpy as np
    from PIL import Image, ImageFilter
    if fuerza <= 0:
        return grande
    alto, ancho = grande.shape[:2]
    clasico = Image.fromarray(cuadro).resize((ancho, alto), Image.LANCZOS)
    suave = clasico.filter(ImageFilter.GaussianBlur(_RADIO_TEXTURA))
    detalle = np.asarray(clasico, np.int16) - np.asarray(suave, np.int16)
    mezcla = grande.astype(np.int16) + (detalle * fuerza).astype(np.int16)
    return np.clip(mezcla, 0, 255).astype(np.uint8)


def _banderas() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _matar(*procs) -> None:
    for p in procs:
        if p is not None and p.poll() is None:
            p.kill()
    for p in procs:
        if p is not None:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            for tubo in (p.stdin, p.stdout, p.stderr):
                if tubo is not None:
                    try:
                        tubo.close()
                    except OSError:
                        pass


def mejorar(ruta: Path, salida: Path, v, op, destino: tuple[int, int], filtros_previos: str,
            filtros_audio: Optional[str], args_salida: list[str], progreso: ProgresoCb,
            cancel: Optional[Cancelador], sonido: Optional[Path] = None) -> None:
    """Deja en `salida` el video agrandado con IA (sin validar: lo valida quien llama).
    `sonido`: WAV ya preparado (con agudos devueltos) que se usa en vez del sonido del original.
    Lanza Cancelado si se cancela (sin dejar la salida a medias)."""
    import numpy as np
    textura = getattr(op, "textura", TEXTURA)
    de_video = getattr(op, "metodo", "ia") == "ia_video"
    if de_video:
        from . import mejorar_vsr
        red = mejorar_vsr.Red()
        rotulo = "Mejorando con IA de video"
    else:
        sesion = _sesion()
        completo = es_completo(sesion)
        rotulo = "Mejorando con inteligencia artificial"
    ffmpeg = rv._ffmpeg()
    # filtros_previos ya termina en setsar=1,format=yuv420p: se pide RGB y pixeles cuadrados
    w0 = int(round(v.ancho * v.sar[0] / v.sar[1])) // 2 * 2
    previos = filtros_previos.replace("setsar=1,format=yuv420p", f"scale={w0}:{v.alto},setsar=1,format=rgb24")
    ancho, alto = w0, v.alto
    fps = Fraction(v.fps or 30).limit_denominator(1001)
    total = max(1, int(round((v.duracion or 0) * float(fps))))
    dec = enc = None
    errores_enc: list[str] = []
    try:
        from .mejorar import args_tramo, decodificar_en_gpu
        dec = subprocess.Popen([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *decodificar_en_gpu(v),
                                *args_tramo(op), "-i", str(ruta), "-map", "0:v:0",
                                "-vf", previos, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               creationflags=_banderas())
        w4, h4 = ancho * ESCALA, alto * ESCALA
        orden = [ffmpeg, "-hide_banner", "-nostdin", "-n", "-v", "error",
                 "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w4}x{h4}", "-framerate", str(fps), "-i", "pipe:0"]
        if sonido:
            orden += ["-i", str(sonido), "-map", "0:v:0", "-map", "1:a:0", "-shortest"]
        elif filtros_audio:
            orden += [*args_tramo(op), "-i", str(ruta), "-map", "0:v:0", "-map", "1:a:0", "-af", filtros_audio, "-shortest"]
        else:
            orden += ["-map", "0:v:0"]
        hd = destino[1] >= 720 or destino[0] >= 1280
        orden += ["-vf", f"scale={destino[0]}:{destino[1]}:flags=lanczos+accurate_rnd:out_range=tv"
                         + (":out_color_matrix=bt709" if hd else "") + ",setsar=1,format=yuv420p",
                  *args_salida, str(salida)]
        enc = subprocess.Popen(orden, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               creationflags=_banderas())

        def leer_errores() -> None:
            for linea in enc.stderr:
                if len(errores_enc) < 50:
                    errores_enc.append(linea.decode("utf-8", "replace").strip())

        hilo = threading.Thread(target=leer_errores, daemon=True)
        hilo.start()
        n = ancho * alto * 3

        def entrada():
            while True:
                if cancel is not None and cancel.cancelado:
                    raise Cancelado()
                datos = dec.stdout.read(n)
                if len(datos) < n:
                    return
                yield datos

        def por_cuadro():
            previo, grande = None, b""
            for datos in entrada():
                if datos != previo:
                    # ffmpeg repite cuadros para mantener la velocidad: los repetidos no se recalculan
                    cuadro = np.frombuffer(datos, np.uint8).reshape(alto, ancho, 3)
                    if completo:
                        grande = agrandar_cuadro(sesion, cuadro, textura).tobytes()
                    else:
                        grande = devolver_textura(cuadro, agrandar_cuadro(sesion, cuadro), textura).tobytes()
                    previo = datos
                yield grande

        def por_tramos():
            cuadros = (np.frombuffer(d, np.uint8).reshape(alto, ancho, 3) for d in entrada())
            for g in mejorar_vsr.agrandar_video(cuadros, textura, cancel, red):
                yield g.tobytes()

        hechos = 0
        for grande in (por_tramos() if de_video else por_cuadro()):
            try:
                enc.stdin.write(grande)
            except OSError:
                break                                   # el codificador se detuvo: se vera al validar
            hechos += 1
            progreso(min(1.0, hechos / total), f"{rotulo}: cuadro {hechos:,} de unos {total:,}")
        enc.stdin.close()
        enc.wait()
        hilo.join(timeout=5)
        dec.wait(timeout=30)
    except BaseException:
        _matar(dec, enc)
        salida.unlink(missing_ok=True)
        raise
    _matar(dec, enc)
