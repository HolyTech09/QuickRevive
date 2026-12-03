"""Devolver agudos aproximados al sonido grabado con poca frecuencia (8, 11, 16 kHz).

Una cámara que graba a 8 kHz no guarda nada por encima de 4 kHz: las «s», las «f», el brillo de
la voz y el ambiente se pierden y el sonido queda apagado, como de teléfono. Lo perdido no se
puede recuperar; lo que se hace aquí es inventar algo creíble, como hace el AAC+ (SBR): copiar
hacia arriba la octava más alta que sí hay, cuadro a cuadro (unas 5 ms), con la forma que
dice el propio sonido. Donde arriba suena fuerte (consonantes, ruido de ambiente) se copia
fuerte; donde la voz es grave y redonda, casi nada.

Medido con voz sintética de banda ancha llevada a 8 kHz: los agudos inventados siguen al
original (correlación 0.89 de la energía en 4-8 kHz, cuadro a cuadro), mientras que un
excitador armónico (aexciter de ffmpeg) va al revés (-0.78): realza las vocales, no las
consonantes. El nivel se dejó algo bajo (ver _CAIDA_OCT): mejor un poco apagado que chillón.

Trabaja por bloques (no carga el sonido entero en memoria) y deja un WAV de 48 kHz.
"""
from __future__ import annotations

import subprocess
import sys
import wave
from pathlib import Path
from typing import Optional

from .tipos import Cancelador

SALIDA_HZ = 48000
MAXIMA_HZ = 16000      # por encima de esta frecuencia de muestreo ya hay agudos de sobra
_N = 1024              # ventana (a 48 kHz: 21 ms)
_SALTO = _N // 4
# cuánto más baja cada copia (dB por octava) además de la caída propia del sonido. Calibrado con
# videos reales de una Nikon (8 kHz, 8 bits): así 4-8 kHz queda ~11 dB por debajo de 1-4 kHz y
# 8-14 kHz ~20 dB, como en la voz natural; con menos caída el ruido de 8 bits se volvía siseo
_CAIDA_OCT = -12.0
_PEND_MAX = 1.0        # el sonido nunca «sube» hacia arriba
_HASTA = 14000         # hasta dónde se inventa


def hace_falta(frecuencia: Optional[int]) -> bool:
    return bool(frecuencia) and frecuencia <= MAXIMA_HZ


def extender(y, sr: int, nyq_o: float, hasta: float = _HASTA):
    """y: sonido (float32, un canal) a `sr`, con contenido solo hasta `nyq_o`. Devuelve y con agudos."""
    import numpy as np
    n, hop = _N, _SALTO
    w = np.hanning(n).astype(np.float32)
    pad = np.concatenate([np.zeros(n, np.float32), np.asarray(y, np.float32), np.zeros(n, np.float32)])
    cuadros = (len(pad) - n) // hop + 1
    idx = np.arange(n)[None, :] + hop * np.arange(cuadros)[:, None]
    X = np.fft.rfft(pad[idx] * w, axis=1)
    df = sr / n
    b = lambda f: int(round(f / df))           # noqa: E731
    lo, hi, tope = b(nyq_o / 2), b(nyq_o * 0.97), min(b(hasta), X.shape[1])
    fuente = X[:, lo:hi]
    e1 = (np.abs(X[:, b(nyq_o / 4):lo]) ** 2).mean(1) + 1e-12
    e2 = (np.abs(fuente) ** 2).mean(1) + 1e-12
    # cuánto cae el sonido por octava en este cuadro (en amplitud): sigue a las consonantes
    pend = np.clip(np.sqrt(e2 / e1), 0.05, _PEND_MAX)
    centro = (lo + hi) / 2
    Y = X.copy()
    Y[:, hi:] = 0
    k = hi
    while k < tope:
        largo = min(hi - lo, tope - k)
        octavas = np.log2((k + largo / 2) / centro)     # lo lejos que queda la copia de la fuente
        g = pend ** octavas * 10 ** (_CAIDA_OCT * octavas / 20)
        Y[:, k:k + largo] = fuente[:, :largo] * g[:, None]
        k += largo
    trozos = np.fft.irfft(Y, n, axis=1).astype(np.float32) * w
    out = np.zeros(len(pad), np.float32)
    norma = np.zeros(len(pad), np.float32)
    for i in range(cuadros):
        out[i * hop:i * hop + n] += trozos[i]
        norma[i * hop:i * hop + n] += w * w
    return out[n:n + len(y)] / np.maximum(norma[n:n + len(y)], 1e-3)


def preparar(entrada: list[str], filtros: Optional[str], frecuencia: int, canales: int, destino: Path,
             cancel: Optional[Cancelador] = None, ffmpeg: Optional[str] = None) -> bool:
    """Decodifica el sonido (`entrada`: argumentos de ffmpeg hasta -i incluido, con sus filtros),
    le devuelve agudos y lo deja en `destino` (WAV 16 bits, 48 kHz). False si no hay sonido."""
    import numpy as np
    from . import reparar_video as rv
    canales = max(1, min(int(canales or 1), 8))
    cmd = [ffmpeg or rv._ffmpeg(), "-hide_banner", "-nostdin", "-v", "error", *entrada, "-map", "0:a:0"]
    if filtros:
        cmd += ["-af", filtros]
    cmd += ["-ac", str(canales), "-ar", str(SALIDA_HZ), "-f", "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    bloque = SALIDA_HZ * 10                      # 10 s por vez
    margen = 2 * _N                              # contexto a cada lado para que no se noten las uniones
    nyq = frecuencia / 2
    escrito = 0
    try:
        with wave.open(str(destino), "wb") as wav:
            wav.setnchannels(canales)
            wav.setsampwidth(2)
            wav.setframerate(SALIDA_HZ)
            previo = np.zeros((0, canales), np.float32)     # lo ya leído que falta escribir + contexto
            hecho_ini = 0                                    # muestras del principio de `previo` ya escritas
            fin = False
            while not fin:
                if cancel is not None:
                    cancel.comprobar()
                crudo = proc.stdout.read(bloque * canales * 4)
                fin = len(crudo) < bloque * canales * 4
                nuevo = np.frombuffer(crudo[:len(crudo) // (4 * canales) * 4 * canales], np.float32)
                previo = np.concatenate([previo, nuevo.reshape(-1, canales)])
                # se escribe todo menos el margen final (que necesita lo que viene), salvo al acabar
                hasta = len(previo) if fin else len(previo) - margen
                if hasta <= hecho_ini:
                    continue
                ext = np.stack([extender(previo[:, c], SALIDA_HZ, nyq) for c in range(canales)], axis=1)
                parte = np.clip(ext[hecho_ini:hasta], -1.0, 1.0)
                wav.writeframes((parte * 32767).astype("<i2").tobytes())
                escrito += len(parte)
                corte = max(0, hasta - margen)               # se guarda contexto para el bloque siguiente
                previo = previo[corte:]
                hecho_ini = hasta - corte
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    if escrito == 0:
        destino.unlink(missing_ok=True)
        return False
    return True
