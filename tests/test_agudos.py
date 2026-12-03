"""Agudos aproximados para el sonido grabado a 8-16 kHz (core/agudos.py) y su uso en Mejorar."""
from __future__ import annotations

import re
import subprocess
import wave
from pathlib import Path

import imageio_ffmpeg
import numpy as np

from recuperador.core import agudos
from recuperador.core import mejorar as mj
from recuperador.core.tipos import OK

FF = imageio_ffmpeg.get_ffmpeg_exe()
SR = 48000


def _pcm(args: list[str]) -> np.ndarray:
    r = subprocess.run([FF, "-v", "error", "-nostdin", *args, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                       capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return np.frombuffer(r.stdout, np.float32)


def _voz(segundos: float = 6) -> np.ndarray:
    """Voz sintética de banda ancha: vocales (armónicos con vibrato) y consonantes (ruido agudo)."""
    t = np.arange(int(SR * segundos)) / SR
    f0 = 160 + 50 * np.sin(2 * np.pi * 0.7 * t)
    fase = 2 * np.pi * np.cumsum(f0) / SR
    vocal = sum(np.sin(k * fase) / k for k in range(1, 60)) * 0.15
    consonante = (np.sin(2 * np.pi * 1.5 * t) > 0.6).astype(float)
    ruido = np.random.default_rng(1).standard_normal(len(t))
    R = np.fft.rfft(ruido)
    R[np.fft.rfftfreq(len(t), 1 / SR) < 3000] = 0
    x = vocal * (1 - consonante) + 0.08 * np.fft.irfft(R, len(t)) * consonante
    return (x / np.abs(x).max() / 1.2).astype(np.float32)


def _a_8k(x: np.ndarray) -> np.ndarray:
    """Como la grabó una cámara a 8 kHz (y vuelta a 48 kHz para comparar)."""
    ocho = subprocess.run([FF, "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
                           "-ar", "8000", "-f", "f32le", "-"], input=x.tobytes(), capture_output=True).stdout
    return np.frombuffer(subprocess.run([FF, "-v", "error", "-f", "f32le", "-ar", "8000", "-ac", "1", "-i", "-",
                                         "-ar", str(SR), "-f", "f32le", "-"], input=ocho,
                                        capture_output=True).stdout, np.float32)


def _espectro(s: np.ndarray, n: int = 2048):
    return np.array([np.abs(np.fft.rfft(s[i:i + n] * np.hanning(n))) ** 2 for i in range(0, len(s) - n, n // 2)])


FR = np.fft.rfftfreq(2048, 1 / SR)


def _banda(S, lo, hi):
    return S[:, (FR > lo) & (FR < hi)].sum(1)


def test_los_agudos_siguen_a_las_consonantes():
    x = _voz()
    apagado = _a_8k(x)
    con = agudos.extender(apagado, SR, 4000)
    So, Sa, Sc = _espectro(x), _espectro(apagado), _espectro(con[:len(x)])
    k = min(len(So), len(Sc))
    orig, inventado = _banda(So[:k], 4200, 8000), _banda(Sc[:k], 4200, 8000)
    # antes no había nada arriba de 4 kHz; ahora hay y va con el original cuadro a cuadro
    assert _banda(Sa[:k], 4200, 8000).sum() < 1e-2 * orig.sum()      # solo la fuga del remuestreo
    assert np.corrcoef(np.log10(orig + 1e-9), np.log10(inventado + 1e-9))[0, 1] > 0.8
    # nunca más fuerte que el sonido real: mejor apagado que chillón
    assert inventado.sum() < orig.sum()
    assert inventado.sum() > 1e-3 * orig.sum()
    # lo que sí se grabó (debajo de 3.8 kHz) no se toca
    assert np.allclose(_banda(Sc[:k], 50, 3800), _banda(Sa[:k], 50, 3800), rtol=0.02)


def test_por_bloques_da_lo_mismo_que_entero(tmp_path):
    src = tmp_path / "ruido8k.wav"
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=c=pink:r=8000:a=0.3:d=23",
                    "-ac", "2", str(src)], check=True)
    assert agudos.preparar(["-i", str(src)], None, 8000, 2, tmp_path / "out.wav")
    with wave.open(str(tmp_path / "out.wav")) as w:
        assert (w.getframerate(), w.getnchannels()) == (SR, 2)
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2).astype(np.float32) / 32767
    assert abs(len(a) / SR - 23) < 0.01
    base = np.frombuffer(subprocess.run([FF, "-v", "error", "-i", str(src), "-ar", str(SR), "-ac", "2", "-f", "f32le",
                                         "-"], capture_output=True).stdout, np.float32).reshape(-1, 2)
    entero = np.clip(agudos.extender(base[:, 1], SR, 4000), -1, 1)
    assert np.abs(entero - a[:len(entero), 1]).max() < 1e-3        # sin costuras entre bloques de 10 s


def test_sin_sonido_no_deja_archivo(tmp_path):
    src = tmp_path / "mudo.mp4"
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=10", "-t", "1",
                    str(src)], check=True)
    assert not agudos.preparar(["-i", str(src)], None, 8000, 1, tmp_path / "out.wav")
    assert not (tmp_path / "out.wav").exists()


def test_solo_hace_falta_con_poca_frecuencia():
    assert agudos.hace_falta(8000) and agudos.hace_falta(11025) and agudos.hace_falta(16000)
    assert not agudos.hace_falta(22050) and not agudos.hace_falta(48000) and not agudos.hace_falta(None)


def _video_8k(ruta: Path, segundos: int = 4) -> Path:
    voz = ruta.with_suffix(".f32")
    voz.write_bytes(_voz(segundos).tobytes())
    r = subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15",
                        "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", str(voz), "-t", str(segundos),
                        "-c:v", "mjpeg", "-q:v", "5", "-c:a", "pcm_u8", "-ar", "8000", str(ruta)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return ruta


def _nivel_agudos(ruta: Path) -> float:
    """Energía de 4.5-8 kHz respecto de 0.3-3.5 kHz, en dB."""
    S = _espectro(_pcm(["-i", str(ruta), "-map", "0:a:0"]))
    return 10 * np.log10(_banda(S, 4500, 8000).sum() / _banda(S, 300, 3500).sum() + 1e-15)


def test_mejorar_devuelve_agudos_al_sonido_de_8k(tmp_path):
    src = _video_8k(tmp_path / "camara.avi")
    r = mj.mejorar_video(src, tmp_path / "out", mj.OpcionesMejora(resolucion="igual", limpiar_imagen=False))
    assert r.estado == OK, r.detalle
    assert "agudos aproximados" in r.detalle and "8 kHz" in r.detalle
    assert _nivel_agudos(Path(r.salida)) > -40
    # sin limpiar el sonido se deja como estaba: sin agudos inventados ni el aviso
    r2 = mj.mejorar_video(src, tmp_path / "out2", mj.OpcionesMejora(resolucion="igual", limpiar_imagen=False,
                                                                        limpiar_sonido=False))
    assert r2.estado == OK and "agudos" not in r2.detalle
    assert _nivel_agudos(Path(r2.salida)) < -50


def test_mejorar_un_tramo_con_agudos_dura_el_tramo(tmp_path):
    src = _video_8k(tmp_path / "camara.avi", 6)
    r = mj.mejorar_video(src, tmp_path / "out", mj.OpcionesMejora(resolucion="igual", limpiar_imagen=False,
                                                                      inicio=1.0, fin=4.0))
    assert r.estado == OK, r.detalle
    t = subprocess.run([FF, "-hide_banner", "-i", str(r.salida), "-map", "0:a:0", "-f", "null", "-"],
                       capture_output=True).stderr.decode(errors="replace")
    h, m, s = re.findall(r"time=(\d+):(\d+):([\d.]+)", t)[-1]
    assert abs(float(s) - 3.0) < 0.15
