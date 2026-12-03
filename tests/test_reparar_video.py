"""Pruebas de reparacion y conversion de video.

Los videos se generan con ffmpeg (testsrc + sine) y se dañan de forma controlada.
"""
from __future__ import annotations

import hashlib
import os
import re
import struct
import subprocess
from pathlib import Path

import imageio_ffmpeg
import pytest

from recuperador.core import reparar_video as rv
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelado, Cancelador, Diagnostico

FF = imageio_ffmpeg.get_ffmpeg_exe()
DUR = 5.0


def _ff(*args: str) -> subprocess.CompletedProcess:
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-y", *args], capture_output=True)
    return r


def _crear(salida: Path, *codecs: str, dur: float = DUR, fuente: str = "testsrc", tono: int = 440,
           audio: bool = True) -> Path:
    args = ["-v", "error", "-f", "lavfi", "-i", f"{fuente}=size=320x240:rate=30"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency={tono}:sample_rate=44100"]
    r = _ff(*args, "-t", str(dur), *codecs, str(salida))
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return salida


def _examinar(ruta: Path) -> dict:
    """Decodifica entero: errores, duracion, cuadros, si hay audio."""
    r = _ff("-i", str(ruta))
    cab = r.stderr.decode(errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", cab)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    d = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-map", "0:v:0", "-f", "framemd5", "-"],
                       capture_output=True)
    lineas = [l for l in d.stdout.decode().splitlines() if l and not l.startswith("#")]
    a = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-f", "null", "-"], capture_output=True)
    v = re.search(r"Video: (\w+)", cab)
    return {"errores": (d.stderr + a.stderr).decode(errors="replace").strip(), "duracion": dur,
            "cuadros": len(lineas), "hashes": [l.split(",")[-1].strip() for l in lineas],
            "audio": " Audio: " in cab, "vcodec": v.group(1) if v else None}


def _atomos(ruta: Path) -> list[tuple[bytes, int, int]]:
    res, p, tam = [], 0, ruta.stat().st_size
    with open(ruta, "rb") as f:
        while p + 8 <= tam:
            f.seek(p)
            t, tipo = struct.unpack(">I4s", f.read(8))
            if t == 1:
                t = struct.unpack(">Q", f.read(8))[0]
            elif t == 0:
                t = tam - p
            res.append((tipo, p, t))
            p += t
    return res


def _sin_moov(origen: Path, destino: Path, extra: int = 0) -> Path:
    """Copia cortada justo donde empieza el moov (grabacion que no se cerro)."""
    pos = [p for tipo, p, _t in _atomos(origen) if tipo == b"moov"][0]
    assert pos > 1000, "el moov deberia estar al final"
    destino.write_bytes(origen.read_bytes()[:pos + extra])
    return destino


def _md5(ruta: Path) -> str:
    return hashlib.md5(ruta.read_bytes()).hexdigest()


# ------------------------------------------------------------------ videos de prueba

@pytest.fixture(scope="session")
def videos(tmp_path_factory) -> dict:
    d = tmp_path_factory.mktemp("videos")
    x264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30"]
    aac = ["-c:a", "aac", "-ac", "2"]
    v = {
        "avi": _crear(d / "sano.avi", "-c:v", "mjpeg", "-q:v", "4", "-c:a", "pcm_s16le", "-ac", "1"),
        "mp4": _crear(d / "sano.mp4", *x264, *aac),
        "mp4_ref": _crear(d / "referencia.mp4", *x264, *aac, dur=3, fuente="testsrc2", tono=880),
        "mp4_sinb": _crear(d / "sinb.mp4", *x264, "-bf", "0", *aac),
        "mp4_sinb_ref": _crear(d / "sinb_ref.mp4", *x264, "-bf", "0", *aac, dur=3, fuente="testsrc2", tono=880),
        "mov": _crear(d / "sano.mov", *x264, "-bf", "0", *aac),
        "mov_ref": _crear(d / "ref.mov", *x264, "-bf", "0", *aac, dur=3, fuente="testsrc2", tono=880),
        "movpcm": _crear(d / "pcm.mov", *x264, "-bf", "0", "-c:a", "pcm_s16le", "-ac", "2"),
        "movpcm_ref": _crear(d / "pcm_ref.mov", *x264, "-bf", "0", "-c:a", "pcm_s16le", "-ac", "2",
                             dur=3, fuente="testsrc2", tono=880),
        "mkv": _crear(d / "sano.mkv", *x264, *aac),
        "rapido": _crear(d / "rapido.mp4", *x264, *aac, "-movflags", "+faststart"),
    }
    v["dir"] = d
    return v


# ------------------------------------------------------------------ deteccion y diagnostico

def test_formatos_salida():
    assert rv.FORMATOS_SALIDA_VIDEO == ["MP4", "MKV", "AVI", "MOV"]


def test_es_video_por_contenido(videos, tmp_path):
    disfrazado = tmp_path / "foto.jpg"
    disfrazado.write_bytes(videos["avi"].read_bytes())
    assert rv.es_video(disfrazado)
    assert rv.es_video(videos["mp4"]) and rv.es_video(videos["mov"]) and rv.es_video(videos["mkv"])
    falso = tmp_path / "texto.mp4"
    falso.write_text("esto no es un video " * 50)
    assert not rv.es_video(falso)
    assert not rv.es_video(tmp_path / "no_existe.avi")


def test_diagnostico_sanos(videos):
    for clave, tipo in (("avi", "AVI"), ("mp4", "MP4"), ("mov", "MOV"), ("mkv", "MKV")):
        d = rv.diagnosticar_video(videos[clave])
        assert isinstance(d, Diagnostico)
        assert d.tipo_real == tipo
        assert d.sano, d.problemas
        assert not d.problemas


def test_diagnostico_dañados(videos, tmp_path):
    datos = videos["avi"].read_bytes()
    cortado = tmp_path / "cortado.avi"
    cortado.write_bytes(datos[:len(datos) * 6 // 10])
    d = rv.diagnosticar_video(cortado)
    assert not d.sano and d.reparable and "cortado" in " ".join(d.problemas)

    sin = _sin_moov(videos["mp4"], tmp_path / "sinmoov.mp4")
    d = rv.diagnosticar_video(sin)
    assert d.tipo_real == "MP4" and not d.sano and d.reparable
    assert "referencia" in d.sugerencia and "deducir" in d.sugerencia

    falso = tmp_path / "nada.bin"
    falso.write_bytes(os.urandom(5000))
    d = rv.diagnosticar_video(falso)
    assert d.tipo_real == "DESCONOCIDO" and not d.sano and not d.reparable


# ------------------------------------------------------------------ AVI

def test_avi_sano_a_mp4_recomprime_y_avisa(videos, tmp_path):
    r = rv.reparar_video(videos["avi"], tmp_path, "MP4")
    assert r.estado == OK, r.detalle
    assert r.salida.suffix == ".mp4" and r.tipo == "MP4" and r.tam == r.salida.stat().st_size
    assert "recomprimió" in r.detalle and "MJPEG" in r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["vcodec"] == "h264"
    assert abs(e["duracion"] - DUR) < 0.3


def test_avi_sano_mismo_formato_es_copia(videos, tmp_path):
    r = rv.reparar_video(videos["avi"], tmp_path)
    assert r.estado == OK and r.salida.suffix == ".avi"
    assert "recomprimió" not in r.detalle
    e, o = _examinar(r.salida), _examinar(videos["avi"])
    assert e["hashes"] == o["hashes"]          # mismos cuadros, sin perdida


def test_avi_truncado_al_60(videos, tmp_path):
    datos = videos["avi"].read_bytes()
    roto = tmp_path / "cortado.avi"
    roto.write_bytes(datos[:len(datos) * 6 // 10])
    antes = _md5(roto)
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle
    assert re.search(r"Se recuperaron \d segundos de los 5 segundos", r.detalle), r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"]
    assert 2.5 <= e["duracion"] <= 3.4, e["duracion"]
    assert e["hashes"] == _examinar(videos["avi"])["hashes"][:e["cuadros"]]
    assert _md5(roto) == antes


def test_avi_sin_idx1(videos, tmp_path):
    datos = videos["avi"].read_bytes()
    pos = datos.rfind(b"idx1")
    assert pos > 0
    roto = tmp_path / "sinindice.avi"
    roto.write_bytes(datos[:pos])
    d = rv.diagnosticar_video(roto)
    assert not d.sano and "índice" in " ".join(d.problemas)
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == OK, r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["cuadros"] == 150
    assert abs(e["duracion"] - DUR) < 0.2


def test_avi_reconstruccion_propia(videos, tmp_path):
    """La reconstruccion hecha a mano (sin ffmpeg) produce un AVI con indice, legible entero."""
    datos = videos["avi"].read_bytes()
    roto = tmp_path / "sinindice.avi"
    roto.write_bytes(datos[:datos.rfind(b"idx1")])
    rehecho = tmp_path / "rehecho.avi"
    info = rv._reconstruir_avi(roto, rehecho)
    assert info == {"cuadros": 150, "perdidos": 0, "cortado": False}
    nuevo = rehecho.read_bytes()
    assert b"idx1" in nuevo and struct.unpack_from("<I", nuevo, 4)[0] == len(nuevo) - 8
    e = _examinar(rehecho)
    assert not e["errores"] and e["cuadros"] == 150 and e["audio"]
    assert e["hashes"] == _examinar(videos["avi"])["hashes"]

    cortado = tmp_path / "cortado.avi"
    cortado.write_bytes(datos[:len(datos) // 2])
    rehecho2 = tmp_path / "rehecho2.avi"
    info = rv._reconstruir_avi(cortado, rehecho2)
    assert 70 <= info["cuadros"] <= 76 and info["cortado"]
    e = _examinar(rehecho2)
    assert not e["errores"] and e["cuadros"] == info["cuadros"]


def test_avi_basura_a_mitad(videos, tmp_path):
    datos = bytearray(videos["avi"].read_bytes())
    medio = len(datos) // 2
    datos[medio:medio + 30000] = os.urandom(30000)
    roto = tmp_path / "basura.avi"
    roto.write_bytes(datos)
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle        # se pierde un tramo: no puede ser OK
    e = _examinar(r.salida)
    assert not e["errores"]
    assert 4.0 <= e["duracion"] <= 5.1


def test_avi_cabecera_destruida_extrae_jpegs(videos, tmp_path):
    datos = bytearray(videos["avi"].read_bytes())
    datos[0:2048] = bytes(2048)
    roto = tmp_path / "sincabecera.avi"
    roto.write_bytes(datos)
    r = rv.reparar_video(roto, tmp_path / "out", "MKV")
    assert r.estado == PARCIAL, r.detalle
    assert "sin sonido" in r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["cuadros"] >= 145 and e["vcodec"] == "mjpeg"


# ------------------------------------------------------------------ MP4 / MOV

def test_mp4_sano_remux(videos, tmp_path):
    r = rv.reparar_video(videos["mp4"], tmp_path, "MKV")
    assert r.estado == OK, r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["cuadros"] == 150
    assert e["hashes"] == _examinar(videos["mp4"])["hashes"]


def test_mp4_sin_moov_con_referencia(videos, tmp_path):
    """Caso principal: grabacion sin cerrar (con cuadros B) + video sano de la misma camara."""
    roto = _sin_moov(videos["mp4"], tmp_path / "sinmoov.mp4")
    antes = _md5(roto)
    assert not _examinar(roto)["cuadros"]            # ffmpeg solo no puede con el
    r = rv.reparar_video(roto, tmp_path / "out", referencia=videos["mp4_ref"])
    assert r.estado == OK, r.detalle
    assert r.salida.suffix == ".mp4"
    e = _examinar(r.salida)
    assert not e["errores"], e["errores"]
    assert e["audio"] and e["vcodec"] == "h264"
    assert e["cuadros"] == 150
    assert abs(e["duracion"] - DUR) < 0.25, e["duracion"]
    assert _md5(roto) == antes


def test_mp4_sin_moov_sin_cuadros_b_no_recomprime(videos, tmp_path):
    """Sin cuadros B el video se copia tal cual: los cuadros salen identicos al original."""
    roto = _sin_moov(videos["mp4_sinb"], tmp_path / "sinmoov.mp4")
    r = rv.reparar_video(roto, tmp_path / "out", referencia=videos["mp4_sinb_ref"])
    assert r.estado == OK, r.detalle
    assert "recomprimir" not in r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"]
    assert e["hashes"] == _examinar(videos["mp4_sinb"])["hashes"]
    assert abs(e["duracion"] - DUR) < 0.25


def test_mp4_moov_truncado_con_referencia(videos, tmp_path):
    """moov al final pero cortado a medias: se trata igual que si no estuviera."""
    roto = _sin_moov(videos["mp4_sinb"], tmp_path / "moovroto.mp4", extra=300)
    r = rv.reparar_video(roto, tmp_path / "out", referencia=videos["mp4_sinb_ref"])
    assert r.estado == OK, r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["cuadros"] == 150


def test_mp4_sin_moov_cortado_a_mitad_con_referencia(videos, tmp_path):
    datos = videos["mp4_sinb"].read_bytes()
    roto = tmp_path / "mitad.mp4"
    roto.write_bytes(datos[:len(datos) // 2])
    r = rv.reparar_video(roto, tmp_path / "out", referencia=videos["mp4_sinb_ref"])
    assert r.estado in (OK, PARCIAL), r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"]
    assert 1.5 <= e["duracion"] <= 3.5
    assert e["hashes"] == _examinar(videos["mp4_sinb"])["hashes"][:e["cuadros"]]


def test_mp4_sin_moov_sin_referencia_ni_video_falla_con_sugerencia(tmp_path):
    """Sin referencia y sin cuadros reconocibles no hay nada que deducir: se pide la referencia.
    (Con cuadros H.264 se deduce: ver test_sin_referencia.py.)"""
    ftyp = struct.pack(">I", 24) + b"ftypisom" + bytes(4) + b"isommp41"
    datos = os.urandom(200_000)
    roto = tmp_path / "sinmoov.mp4"
    roto.write_bytes(ftyp + struct.pack(">I", 8 + len(datos)) + b"mdat" + datos)
    salida = tmp_path / "out"
    r = rv.reparar_video(roto, salida)
    assert r.estado == FALLO and r.salida is None
    assert "misma cámara" in r.detalle and "referencia" in r.detalle
    assert not list(salida.iterdir())             # no deja restos


def test_mov_sin_moov_con_referencia(videos, tmp_path):
    roto = _sin_moov(videos["mov"], tmp_path / "sinmoov.mov")
    r = rv.reparar_video(roto, tmp_path / "out", referencia=videos["mov_ref"])
    assert r.estado == OK, r.detalle
    assert r.salida.suffix == ".mov"
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["cuadros"] == 150
    assert e["hashes"] == _examinar(videos["mov"])["hashes"]


def test_mov_h264_pcm_sin_moov_con_referencia(videos, tmp_path):
    roto = _sin_moov(videos["movpcm"], tmp_path / "sinmoov.mov")
    r = rv.reparar_video(roto, tmp_path / "out", "MP4", referencia=videos["movpcm_ref"])
    assert r.estado == OK, r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["cuadros"] == 150
    assert e["hashes"] == _examinar(videos["movpcm"])["hashes"]


def test_h265_sin_moov_con_referencia(tmp_path):
    if b"libx265" not in _ff("-encoders").stdout:
        pytest.skip("este ffmpeg no trae codificador H.265")
    x265 = ["-c:v", "libx265", "-x265-params", "log-level=error", "-tag:v", "hvc1", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "1"]
    sano = _crear(tmp_path / "sano.mp4", *x265)
    ref = _crear(tmp_path / "ref.mp4", *x265, dur=3, fuente="testsrc2", tono=880)
    roto = _sin_moov(sano, tmp_path / "sinmoov.mp4")
    r = rv.reparar_video(roto, tmp_path / "out", referencia=ref)
    assert r.estado == OK, r.detalle
    assert "recomprimir" in r.detalle            # H.265 siempre se recomprime (limitacion conocida)
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["cuadros"] == 150
    assert abs(e["duracion"] - DUR) < 0.25


def test_referencia_inservible_se_explica(videos, tmp_path):
    roto = _sin_moov(videos["mp4"], tmp_path / "sinmoov.mp4")
    r = rv.reparar_video(roto, tmp_path / "out", referencia=videos["avi"])
    # se dice por que no sirve la referencia y, aun asi, se reconstruye deduciendo los ajustes
    assert "referencia" in r.detalle and "H.264" in r.detalle
    assert r.estado == PARCIAL and r.salida is not None


def test_mp4_moov_al_principio_y_datos_cortados(videos, tmp_path):
    datos = videos["rapido"].read_bytes()
    roto = tmp_path / "cortado.mp4"
    roto.write_bytes(datos[:len(datos) * 6 // 10])
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle
    assert re.search(r"Se recuperaron \d segundos de los 5 segundos", r.detalle), r.detalle
    e = _examinar(r.salida)
    assert 1.5 <= e["duracion"] <= 3.6
    assert e["cuadros"] > 40


def test_mp4_basura_a_mitad(videos, tmp_path):
    datos = bytearray(videos["mp4"].read_bytes())
    medio = len(datos) // 2
    datos[medio:medio + 4000] = os.urandom(4000)
    roto = tmp_path / "basura.mp4"
    roto.write_bytes(datos)
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle        # con tramos dañados nunca se da por bueno
    assert r.salida.exists() and _examinar(r.salida)["cuadros"] > 100


def test_mkv_cortado(videos, tmp_path):
    datos = videos["mkv"].read_bytes()
    roto = tmp_path / "cortado.mkv"
    roto.write_bytes(datos[:len(datos) * 6 // 10])
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle
    e = _examinar(r.salida)
    assert r.salida.suffix == ".mkv" and 1.5 <= e["duracion"] <= 3.6


# ------------------------------------------------------------------ conversion

@pytest.mark.parametrize("clave,formato,vcodec", [
    ("avi", "MKV", "mjpeg"), ("avi", "MP4", "h264"), ("mp4", "MOV", "h264"),
    ("mp4", "AVI", "mpeg4"), ("mkv", "MP4", "h264"),
])
def test_convertir(videos, tmp_path, clave, formato, vcodec):
    avances = []
    r = rv.convertir_video(videos[clave], tmp_path, formato, lambda f, m: avances.append(f))
    assert r.estado == OK, r.detalle
    assert r.tipo == formato and r.salida.suffix == "." + formato.lower()
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and e["vcodec"] == vcodec
    assert abs(e["duracion"] - DUR) < 0.3
    assert avances and avances[-1] == 1.0 and all(0 <= f <= 1 for f in avances)
    assert any(0 < f < 1 for f in avances)        # progreso real, no solo 0 y 1


def test_convertir_no_video_y_formato_malo(videos, tmp_path):
    falso = tmp_path / "nada.avi"
    falso.write_bytes(os.urandom(4000))
    assert rv.convertir_video(falso, tmp_path / "o", "MP4").estado == FALLO
    assert rv.convertir_video(videos["mp4"], tmp_path / "o", "WMV").estado == FALLO
    assert rv.reparar_video(videos["mp4"], tmp_path / "o", "GIF").estado == FALLO


# ------------------------------------------------------------------ reglas duras

def test_nunca_sobrescribe(videos, tmp_path):
    a = rv.convertir_video(videos["mp4"], tmp_path, "MKV")
    b = rv.convertir_video(videos["mp4"], tmp_path, "MKV")
    assert a.salida != b.salida and a.salida.exists() and b.salida.exists()
    # convertir dentro de la misma carpeta del original tampoco lo pisa
    copia = tmp_path / "v.mp4"
    copia.write_bytes(videos["mp4"].read_bytes())
    antes = _md5(copia)
    c = rv.convertir_video(copia, tmp_path, "MP4")
    assert c.estado == OK and c.salida != copia and _md5(copia) == antes
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sano.mkv", "sano_1.mkv", "v.mp4", "v_1.mp4"]


def test_cancelar_antes_no_deja_nada(videos, tmp_path):
    cancel = Cancelador()
    cancel.cancelar()
    salida = tmp_path / "out"
    with pytest.raises(Cancelado):
        rv.convertir_video(videos["avi"], salida, "MP4", cancel=cancel)
    with pytest.raises(Cancelado):
        rv.reparar_video(videos["avi"], salida, "MP4", cancel=cancel)
    assert not salida.exists() or not list(salida.iterdir())


def test_cancelar_a_mitad_mata_y_borra(tmp_path):
    largo = _crear(tmp_path / "largo.avi", "-c:v", "mjpeg", "-q:v", "3", "-c:a", "pcm_s16le", dur=60)
    cancel = Cancelador()
    vistos = []

    def progreso(f, m):
        vistos.append(f)
        if f > 0.02:
            cancel.cancelar()

    salida = tmp_path / "out"
    with pytest.raises(Cancelado):
        rv.convertir_video(largo, salida, "MP4", progreso, cancel)
    assert vistos and max(vistos) < 0.9           # se corto de verdad a mitad
    assert not list(salida.iterdir())             # ni salida parcial ni carpeta temporal
