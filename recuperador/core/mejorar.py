"""Mejorar videos viejos: mas resolucion (1080p / 4K), imagen mas limpia y sonido restaurado.

Reglas de siempre: el original solo se lee, nunca se sobrescribe nada y el resultado solo es
OK si se abrio y decodifico entero sin errores, con la duracion del original y el tamaño pedido.

Dos maneras de agrandar la imagen:
  * "clasico": filtros de ffmpeg. Quita entrelazado, ruido y bloques; agranda con Lanczos y
    enfoca con CAS. No inventa detalle: un 640x480 a 4K se ve limpio, no como grabado en 4K.
  * "ia": red neuronal Real-ESRGAN (core/mejorar_ia.py) que si reconstruye detalle. Necesita el
    modelo en la carpeta `modelos/` y onnxruntime; es mucho mas lenta.
  * "ia_video": RealBasicVSR (core/mejorar_vsr.py), que junta lo que se ve en varios cuadros
    seguidos: recupera rasgos borrosos en un solo cuadro. Unas 11 veces mas lenta que "ia" (×100 la duracion con una GTX 1650).

El sonido (si se pide): quita chasquidos, zumbido grave y ruido de fondo, y deja el volumen
parejo. Si la camara grabo con poca frecuencia (8-16 kHz: sonido apagado, de telefono), le
devuelve agudos aproximados (core/agudos.py): no son los que se perdieron, pero suenan creibles.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional

from . import agudos
from . import reparar_video as rv
from . import seguridad
from .tipos import FALLO, OK, PARCIAL, Cancelador, ProgresoCb, ResultadoArchivo, sin_progreso

RESOLUCIONES = {"igual": 0, "1080p": 1080, "4K": 2160}
METODOS = ("clasico", "ia", "ia_video")
FORMATOS_SALIDA = ("MP4", "MKV")


@dataclass
class OpcionesMejora:
    resolucion: str = "4K"            # "igual" | "1080p" | "4K"
    metodo: str = "clasico"           # "clasico" | "ia" | "ia_video"
    limpiar_imagen: bool = True       # quitar ruido, grano y bloques
    limpiar_sonido: bool = True       # quitar ruido de fondo y chasquidos, igualar volumen
    formato: str = "MP4"
    textura: float = 0.6              # solo IA: detalle fino del agrandado clasico que se devuelve
    inicio: Optional[float] = None    # segundos: mejorar solo un tramo del video (None = desde el principio)
    fin: Optional[float] = None       # segundos (None = hasta el final)


def _mmss(seg: float) -> str:
    seg = max(0, int(round(seg)))
    return f"{seg // 60}:{seg % 60:02d}"


def ajustar_tramo(op: OpcionesMejora, duracion: Optional[float]) -> OpcionesMejora:
    """Deja inicio/fin dentro del video; si el tramo es el video entero (o no tiene sentido), sin tramo."""
    ini = max(0.0, float(op.inicio or 0))
    fin = float(op.fin) if op.fin is not None else None
    if duracion:
        ini = min(ini, duracion)
        fin = None if fin is None or fin >= duracion - 0.05 else fin
    if fin is not None and fin - ini < 0.5:
        raise ValueError("El tramo elegido es demasiado corto (menos de medio segundo).")
    return replace(op, inicio=ini if ini > 0.05 else None, fin=fin)


def args_tramo(op: OpcionesMejora) -> list[str]:
    """Opciones de ffmpeg (antes de -i) para leer solo el tramo pedido."""
    a = []
    if op.inicio:
        a += ["-ss", f"{op.inicio:.3f}"]
    if op.fin is not None:
        a += ["-t", f"{op.fin - (op.inicio or 0):.3f}"]
    return a


@dataclass
class _Video:
    ancho: int
    alto: int
    sar: tuple[int, int]
    fps: Optional[float]
    duracion: Optional[float]
    entrelazado: bool
    acodec: Optional[str]
    frecuencia: int
    canales: int
    vcodec: Optional[str]


def _banderas() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _examinar(ruta: Path, cancel: Optional[Cancelador]) -> Optional[_Video]:
    info = rv._info(ruta)
    if not info.legible or not info.ancho or not info.alto:
        return None
    sar = (1, 1)
    campos = ""
    try:
        r = subprocess.run([rv._ffmpeg(), "-hide_banner", "-nostdin", "-i", str(ruta)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_banderas(), timeout=120)
        linea = re.search(r"Video: .*", r.stderr.decode("utf-8", "replace"))
        linea = linea.group(0) if linea else ""
        m = re.search(r"SAR (\d+):(\d+)", linea)
        if m and int(m.group(1)) > 0 and int(m.group(2)) > 0:
            sar = (int(m.group(1)), int(m.group(2)))
        m = re.search(r"\b(progressive|top first|bottom first|top coded first|bottom coded first)", linea)
        campos = m.group(1) if m else ""
    except (subprocess.TimeoutExpired, OSError):
        pass
    # si el archivo dice como esta grabado, se le cree; si no, se mira la imagen
    entrelazado = (campos != "progressive") if campos else _entrelazado(ruta, cancel)
    return _Video(info.ancho, info.alto, sar, info.fps, info.duracion, entrelazado,
                  info.acodec, info.frecuencia, info.canales, info.vcodec)


def _entrelazado(ruta: Path, cancel: Optional[Cancelador]) -> bool:
    """Mira los primeros cuadros con el detector de ffmpeg (idet): las videocamaras viejas
    graban por campos (entrelazado) y eso hay que deshacerlo antes de agrandar."""
    c = rv._ejecutar(["-v", "info", "-i", str(ruta), "-map", "0:v:0", "-frames:v", "300", "-vf", "idet",
                      "-an", "-f", "null", "-"], cancel=cancel)
    texto = "\n".join(c.errores)
    # ffmpeg puede imprimir el resumen mas de una vez (el primero a veces en ceros): vale el mayor
    cuentas = [tuple(int(x) for x in m) for m in
               re.findall(r"Multi frame detection: TFF:\s*(\d+)\s*BFF:\s*(\d+)\s*Progressive:\s*(\d+)", texto)]
    if not cuentas:
        return False
    tff, bff, prog = max(cuentas, key=sum)
    return tff + bff > max(10, prog)


def tamano_destino(ancho: int, alto: int, sar: tuple[int, int], resolucion: str) -> tuple[int, int]:
    """Tamaño final con pixeles cuadrados y la proporcion de la imagen original.

    La altura manda (1080 o 2160 lineas); si el video es vertical, manda el ancho. Nunca se
    achica: si el video ya es mas grande, se deja como esta."""
    ancho_real = ancho * sar[0] / sar[1]           # pixeles no cuadrados (DV, VHS digitalizado...)
    lado = RESOLUCIONES.get(resolucion, 0)
    if not lado or min(ancho_real, alto) >= lado:
        w, h = ancho_real, alto
    elif ancho_real >= alto:
        w, h = ancho_real * lado / alto, lado
    else:
        w, h = lado, alto * lado / ancho_real
    par = lambda v: max(2, int(round(v / 2)) * 2)
    return par(w), par(h)


def filtros_video(v: _Video, op: OpcionesMejora, destino: tuple[int, int], escalar: bool = True) -> str:
    partes = []
    if v.entrelazado:
        partes.append("bwdif=mode=send_frame:parity=auto:deint=all")
    if op.limpiar_imagen:
        # ruido y grano: mas suave en el tiempo que en el espacio para no dejar estelas
        partes.append("hqdn3d=3:2.5:4:3")
    if escalar:
        w, h = destino
        hd = h >= 720 or w >= 1280
        partes.append(f"scale=w={w}:h={h}:flags=lanczos+accurate_rnd+full_chroma_int:out_range=tv"
                      + (":out_color_matrix=bt709" if hd else ""))
        if (w, h) != (v.ancho, v.alto):
            partes.append("cas=strength=0.45")     # devuelve la nitidez que quita agrandar
    partes += ["setsar=1", "format=yuv420p"]
    return ",".join(partes)


def filtros_audio(v: _Video, op: OpcionesMejora) -> Optional[str]:
    if not v.acodec:
        return None
    if not op.limpiar_sonido:
        return "aresample=48000"
    return ",".join([
        "adeclick",                                # chasquidos y golpes cortos
        "highpass=f=70",                           # zumbido y golpes de viento graves
        "afftdn=nr=14:nf=-35:tn=1",                # ruido de fondo (siseo), siguiendolo en el tiempo
        "dynaudnorm=f=300:g=15:p=0.92:m=12",       # volumen parejo sin bombear
        "aresample=48000",
    ])


def decodificar_en_gpu(v: _Video) -> list[str]:
    """Para videos que la tarjeta grafica sabe abrir: que los descomprima ella (si no puede,
    ffmpeg vuelve solo al procesador)."""
    return ["-hwaccel", "auto"] if v.vcodec in ("h264", "hevc", "mpeg2video", "vp9", "av1") else []


def _codificador_gpu() -> list[str]:
    """Codificador por tarjeta grafica si hay uno que funcione (mucho mas rapido en 4K)."""
    global _GPU
    if _GPU is None:
        _GPU = []
        for nombre, args in (("h264_nvenc", ["-preset", "p6", "-rc", "vbr", "-cq", "19", "-b:v", "0"]),
                             ("h264_amf", ["-quality", "quality", "-rc", "cqp", "-qp_i", "18", "-qp_p", "20"]),
                             ("h264_qsv", ["-global_quality", "20"])):
            try:
                r = subprocess.run([rv._ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                                    "color=c=gray:s=1280x720:d=0.2", "-c:v", nombre, *args, "-f", "null", "-"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                   creationflags=_banderas(), timeout=30)
            except (subprocess.TimeoutExpired, OSError):
                continue
            if r.returncode == 0:
                _GPU = ["-c:v", nombre, *args]
                break
    return list(_GPU)


_GPU: Optional[list[str]] = None


def _args_salida(v: _Video, op: OpcionesMejora, destino: tuple[int, int], usar_gpu: bool) -> list[str]:
    args = []
    gpu = _codificador_gpu() if usar_gpu else []
    if gpu:
        args += gpu + ["-pix_fmt", "yuv420p"]
    else:
        args += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
    if destino[1] >= 720 or destino[0] >= 1280:
        args += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709"]
    args += ["-color_range", "tv"]
    if v.acodec:
        canales = min(2, v.canales or 2)
        args += ["-c:a", "aac", "-b:a", "192k" if canales == 2 else "128k", "-ac", str(canales)]
    if op.formato == "MP4":
        args += ["-movflags", "+faststart"]
    return args


def _resumen(v: _Video, op: OpcionesMejora, destino: tuple[int, int], gpu: bool) -> list[str]:
    hecho = []
    if v.entrelazado:
        hecho.append("se quitaron las rayas del entrelazado")
    if op.limpiar_imagen:
        hecho.append("se limpió el ruido y el grano de la imagen")
    if v.acodec and op.limpiar_sonido:
        hecho.append("se limpió el sonido (ruido de fondo, chasquidos y zumbido) y se igualó el volumen")
    partes = []
    if destino != (v.ancho, v.alto):
        partes.append(f"Agrandado de {v.ancho}×{v.alto} a {destino[0]}×{destino[1]}"
                      + ({"ia": " con inteligencia artificial",
                          "ia_video": " con inteligencia artificial de video (mirando los cuadros vecinos)"
                          }.get(op.metodo, "")
                         + (", conservando la textura del original" if op.metodo != "clasico" and op.textura > 0
                            else "")) + ".")
    elif RESOLUCIONES.get(op.resolucion):
        partes.append(f"Ya era de {v.ancho}×{v.alto}: no se agrandó.")
    if hecho:
        partes.append(hecho[0][0].upper() + "; ".join(hecho)[1:] + ".")
    if v.acodec and op.limpiar_sonido and agudos.hace_falta(v.frecuencia):
        partes.append(f"El sonido original es de {v.frecuencia / 1000:g} kHz (apagado, como de teléfono): se le "
                      "devolvieron agudos aproximados, calculados a partir del resto del sonido; no son los "
                      "que la cámara no grabó, pero suena más natural.")
    if op.metodo == "clasico" and destino[1] > 2 * v.alto:
        partes.append("Ojo: agrandar no inventa detalle; con el modo de inteligencia artificial se ve más nítido.")
    return partes


def mejorar_video(ruta: Path, carpeta_salida: Path, opciones: Optional[OpcionesMejora] = None,
                  progreso: ProgresoCb = sin_progreso, cancel: Optional[Cancelador] = None) -> ResultadoArchivo:
    """Mejora un video (que se supone sano) y deja el resultado, comprobado, en `carpeta_salida`."""
    op = opciones or OpcionesMejora()
    ruta, carpeta_salida = Path(ruta), Path(carpeta_salida)
    if not ruta.is_file() or ruta.stat().st_size == 0:
        return ResultadoArchivo(str(ruta), None, "DESCONOCIDO", FALLO, "El archivo no existe o está vacío.")
    tipo = rv._detectar(ruta)
    formato = str(op.formato or "MP4").upper()
    if formato not in FORMATOS_SALIDA or op.resolucion not in RESOLUCIONES or op.metodo not in METODOS:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, "Opciones de mejora no válidas.")
    inseguro = seguridad.motivo_salida_insegura([ruta], carpeta_salida, misma_carpeta=False)
    if inseguro:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, inseguro)
    rv._comprobar(cancel)
    if tipo == "DESCONOCIDO":
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, "No es un video (o está demasiado dañado).")
    progreso(0.0, "Analizando el video")
    v = _examinar(ruta, cancel)
    if v is None:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                "No se puede abrir el video. Si está dañado, repáralo primero en «Reparar archivos».")
    try:
        op = ajustar_tramo(op, v.duracion)
    except ValueError as e:
        return ResultadoArchivo(str(ruta), None, tipo, FALLO, str(e))
    tramo = None
    if op.inicio or op.fin is not None:
        tramo = (op.inicio or 0.0, op.fin if op.fin is not None else (v.duracion or 0.0))
        v = replace(v, duracion=tramo[1] - tramo[0])
    destino = tamano_destino(v.ancho, v.alto, v.sar, op.resolucion)
    if op.metodo in ("ia", "ia_video"):
        from . import mejorar_ia, mejorar_vsr
        motivo = (mejorar_ia if op.metodo == "ia" else mejorar_vsr).motivo_no_disponible()
        if motivo:
            return ResultadoArchivo(str(ruta), None, tipo, FALLO, motivo)
    tmp = rv._carpeta_temporal(carpeta_salida)
    try:
        salida = tmp / f"mejorado{rv._EXT[formato]}"
        gpu = bool(_codificador_gpu())
        fa = filtros_audio(v, op)
        sonido = None
        if fa and op.limpiar_sonido and agudos.hace_falta(v.frecuencia):
            progreso(0.01, "Devolviendo agudos al sonido")
            wav = tmp / "sonido.wav"
            if agudos.preparar([*args_tramo(op), "-i", str(ruta)], fa, v.frecuencia, min(2, v.canales or 2),
                               wav, cancel):
                sonido = wav
        if op.metodo in ("ia", "ia_video"):
            from . import mejorar_ia
            mejorar_ia.mejorar(ruta, salida, v, op, destino, filtros_video(v, op, destino, escalar=False), fa,
                               _args_salida(v, op, destino, True), rv._sub(progreso, 0.02, 0.85), cancel,
                               sonido=sonido)
        else:
            def pasada(con_gpu: bool):
                args = ["-v", "error", *(decodificar_en_gpu(v) if con_gpu else []), *args_tramo(op), "-i", str(ruta)]
                if sonido:
                    args += ["-i", str(sonido), "-map", "0:v:0", "-map", "1:a:0"]
                elif fa:
                    args += ["-map", "0:v:0", "-map", "0:a:0", "-af", fa]
                else:
                    args += ["-map", "0:v:0"]
                args += ["-vf", filtros_video(v, op, destino), "-sn", "-dn", "-map_metadata", "0",
                         *_args_salida(v, op, destino, con_gpu), str(salida)]
                return rv._ejecutar(args, duracion=v.duracion, progreso=rv._sub(progreso, 0.02, 0.85),
                                    mensaje="Mejorando el video", cancel=cancel, parciales=(salida,))

            c = pasada(gpu)
            if (not salida.exists() or salida.stat().st_size == 0) and gpu:
                # la tarjeta grafica fallo (p. ej. tamaño no admitido): se repite con el procesador
                salida.unlink(missing_ok=True)
                gpu = False
                c = pasada(False)
            if not salida.exists() or salida.stat().st_size == 0:
                detalle = (c.errores[-1] if c.errores else "")[:200]
                return ResultadoArchivo(str(ruta), None, tipo, FALLO,
                                        "No se pudo mejorar el video." + (f" (ffmpeg: {detalle})" if detalle else ""))
        val = rv._validar(salida, rv._sub(progreso, 0.85, 1.0), cancel, "Comprobando el resultado")
        if val.cuadros <= 0:
            return ResultadoArchivo(str(ruta), None, tipo, FALLO, "El resultado no se pudo abrir; no se guardó.")
        completo = v.duracion is None or val.duracion >= v.duracion - rv._tolerancia(v.duracion)
        tam_ok = (val.info.ancho, val.info.alto) == destino
        sonido_ok = not v.acodec or val.info.acodec is not None
        estado = OK if (completo and tam_ok and sonido_ok and not val.errores) else PARCIAL
        partes = _resumen(v, op, destino, gpu)
        if tramo:
            partes.insert(0, f"Solo el tramo de {_mmss(tramo[0])} a {_mmss(tramo[1])}.")
        if estado == OK:
            partes.append(f"Comprobado: se reproduce entero ({rv._dur(val.duracion)}).")
        else:
            if not completo:
                partes.append(f"Solo se pudieron mejorar {rv._dur(val.duracion)} de "
                              f"{rv._dur(v.duracion or 0)}.")
            if not sonido_ok:
                partes.append("El resultado quedó sin sonido.")
            if val.errores:
                partes.append("Al comprobarlo aparecieron fallos: el original puede tener tramos dañados.")
        sufijo = f"_{_mmss(tramo[0])}-{_mmss(tramo[1])}".replace(":", "m") if tramo else ""
        nombre = f"{ruta.stem}_mejorado{sufijo}{rv._EXT[formato]}"
        cand = rv._Cand(salida, val.cuadros, val.duracion, val.errores, val.info.acodec is not None)
        final = rv._entregar(cand, carpeta_salida, nombre)
        progreso(1.0, "Listo")
        return ResultadoArchivo(str(ruta), final, formato, estado, " ".join(partes), final.stat().st_size)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
