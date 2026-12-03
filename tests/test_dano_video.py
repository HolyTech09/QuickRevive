"""Pruebas de la medicion del daño en videos (cuantos cuadros, donde) y de su arreglo.

Los videos se generan con ffmpeg y se dañan pisando bytes dentro de cuadros concretos,
para saber de antemano cuantos cuadros tienen que salir dañados.
"""
from __future__ import annotations

import hashlib
import os
import random
import re
import struct
import subprocess
import time
from pathlib import Path

import imageio_ffmpeg
import pytest

from recuperador.core import recuperacion
from recuperador.core import reparar_video as rv
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelado, Cancelador

FF = imageio_ffmpeg.get_ffmpeg_exe()
CUADROS = 600            # 20 s a 30 cuadros por segundo
# los videos rescatados de la tarjeta Nikon (otra carpeta con RECUPERADOR_VIDEOS_REALES)
REALES = Path(os.environ.get("RECUPERADOR_VIDEOS_REALES") or Path(__file__).resolve().parent.parent / "recuperado")


def _crear(salida: Path, *codecs: str, dur: float = CUADROS / 30) -> Path:
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                        "-t", str(dur), *codecs, str(salida)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return salida


def _examinar(ruta: Path) -> dict:
    """Decodifica entero con ffmpeg: errores, huella de cada cuadro, si hay sonido."""
    d = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-map", "0:v:0", "-f", "framemd5", "-"],
                       capture_output=True)
    lineas = [l for l in d.stdout.decode().splitlines() if l and not l.startswith("#")]
    a = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-f", "null", "-"], capture_output=True)
    cab = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(ruta)], capture_output=True).stderr.decode(errors="replace")
    return {"errores": (d.stderr + a.stderr).decode(errors="replace").strip(),
            "hashes": [l.split(",")[-1].strip() for l in lineas], "audio": " Audio: " in cab}


def _trozos_video(datos: bytes, ruta: Path) -> list[tuple[int, int]]:
    """(posicion de los datos, tamaño) de cada cuadro de video de un AVI sano."""
    avi = rv._leer_avi(ruta)
    trozos, perdidos, cortado = rv._recorrer_avi(datos, avi, len(datos), None)
    assert not perdidos and not cortado
    return [(pos, tam) for cc, pos, tam in trozos if cc[2:] == b"dc"]


def _danar(origen: Path, destino: Path, cuadros: list[int], modo: str = "datos") -> Path:
    """Copia de `origen` con esos cuadros (y solo esos) estropeados.

    - "datos": relleno 0xFF en mitad de los datos comprimidos (la imagen no se puede terminar).
    - "inicio": el comienzo del JPEG pisado con basura (ni siquiera abre como imagen).
    - "ceros": la segunda mitad del cuadro a ceros, como una zona de la tarjeta que no se pudo leer
      (los decodificadores no protestan: la imagen sale con la mitad de abajo lisa).
    - "todo": el cuadro entero convertido en basura.
    - "trozo": la etiqueta del trozo cambiada ("00dc" -> "00Dc") y el comienzo del JPEG pisado:
      como en la tarjeta real, donde un bit volteado rompe la estructura del video.
    """
    datos = bytearray(origen.read_bytes())
    video = _trozos_video(bytes(datos), origen)
    assert len(video) == CUADROS
    azar = random.Random(7)
    for k in cuadros:
        pos, tam = video[k]
        if modo == "datos":
            datos[pos + tam // 2: pos + tam // 2 + 64] = b"\xff" * 64
        elif modo == "inicio":
            datos[pos: pos + 64] = azar.randbytes(64)
        elif modo == "ceros":
            datos[pos + tam // 2: pos + tam] = bytes(tam - tam // 2)
        elif modo == "todo":
            datos[pos: pos + tam] = azar.randbytes(tam)
        elif modo == "trozo":
            assert datos[pos - 8: pos - 4] == b"00dc"
            datos[pos - 6] ^= 0x20
            datos[pos: pos + 64] = azar.randbytes(64)
        else:
            raise AssertionError(modo)
    destino.write_bytes(datos)
    return destino


def _md5(ruta: Path) -> str:
    return hashlib.md5(ruta.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def sanos(tmp_path_factory) -> dict:
    d = tmp_path_factory.mktemp("dano")
    return {
        "avi": _crear(d / "sano.avi", "-c:v", "mjpeg", "-q:v", "4", "-c:a", "pcm_s16le", "-ac", "1"),
        "mp4": _crear(d / "sano.mp4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "30", "-c:a", "aac", dur=5),
    }


# ------------------------------------------------------------------ textos (sin video)

def _medido(**cambios) -> rv.DanoVideo:
    base = dict(legible=True, exacto=True, cuadros_totales=45001, cuadros_danados=0, fps=30.0, ancho=640,
                alto=480, duracion=45001 / 30, esperada=45001 / 30, reproducible=45001 / 30)
    base.update(cambios)
    return rv.DanoVideo(**base)


def test_texto_sin_daño_es_ok():
    assert rv.describir_dano(_medido()) == (OK, "25.0 min · 640×480 · se reproduce completo")


def test_texto_pocos_cuadros_dañados():
    d = _medido(cuadros_danados=13, instantes=[192.0, 700.5, 800.0, 900.0])
    assert rv.describir_dano(d) == (
        PARCIAL, "25.0 min · 13 de 45,001 cuadros dañados (0.03%): verás saltos breves hacia 03:12, 11:40, 13:20…")
    d = _medido(cuadros_danados=1, instantes=[23.0])
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL
    assert detalle == "25.0 min · 1 de 45,001 cuadros dañado (menos del 0.01%): verás un salto breve hacia 00:23."


def test_texto_nunca_ok_con_un_cuadro_dañado():
    for n in (1, 2, 50, 5000, 45000):
        estado, detalle = rv.describir_dano(_medido(cuadros_danados=n, instantes=[1.0]))
        assert estado == PARCIAL and f"{n:,} de 45,001" in detalle
        assert "completo" not in detalle


def test_texto_mucho_daño_dice_minutos_buenos_de_minutos_totales():
    estado, detalle = rv.describir_dano(_medido(cuadros_danados=9000, instantes=[60.0, 600.0]))
    assert estado == PARCIAL
    assert detalle.startswith("20.0 min en buen estado de 25.0 min · 640×480 · 9,000 de 45,001 cuadros dañados (20.0%)")


def test_texto_video_cortado_dice_recuperado_de_esperado():
    d = _medido(cuadros_totales=27000, duracion=900.0, reproducible=900.0)
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL
    assert detalle == "15.0 min recuperados de 25.0 min esperados · 640×480: al video le falta el final."
    d.cuadros_danados, d.instantes = 3, [10.0]
    assert "3 de 27,000 cuadros dañados" in rv.describir_dano(d)[1]


def test_texto_indice_dañado_los_reproductores_no_llegan_al_final():
    estado, detalle = rv.describir_dano(_medido(cuadros_danados=22, instantes=[25.0], reproducible=328.0))
    assert estado == PARCIAL
    assert "ahora solo se ven 5.5 min" in detalle and "22 de 45,001 cuadros dañados" in detalle
    # sin un solo cuadro dañado, pero con cuadros a los que un reproductor no llega: tampoco es OK
    estado, detalle = rv.describir_dano(_medido(reproducible=45001 / 30 - 4))
    assert estado == PARCIAL and "se saltan unos 4 s" in detalle


def test_texto_nada_util_es_fallo():
    assert rv.describir_dano(rv.DanoVideo())[0] == FALLO
    assert rv.describir_dano(_medido(cuadros_danados=45001))[0] == FALLO


def test_texto_conteo_aproximado_lo_dice():
    d = _medido(exacto=False, cuadros_totales=150, cuadros_danados=2, duracion=5.0, esperada=5.0,
                reproducible=None, instantes=[2.0])
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL and "al menos 2 de 150 cuadros dañados" in detalle and "hacia 00:02" in detalle


# ------------------------------------------------------------------ AVI MJPEG: conteo exacto

def test_avi_sano(sanos):
    d = rv.medir_dano(sanos["avi"])
    assert d.legible and d.exacto
    assert (d.cuadros_totales, d.cuadros_danados, d.instantes) == (CUADROS, 0, [])
    assert (d.ancho, d.alto) == (320, 240) and abs(d.duracion - 20.0) < 0.01
    assert rv.describir_dano(d) == (OK, "20 s · 320×240 · se reproduce completo")


@pytest.mark.parametrize("modo", ["datos", "inicio", "ceros", "trozo"])
def test_avi_conteo_exacto_de_cuadros_dañados(sanos, tmp_path, modo):
    malos = [10, 250, 251, 500]
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", malos, modo)
    d = rv.medir_dano(roto)
    assert d.exacto and d.cuadros_totales == CUADROS
    assert d.cuadros_danados == len(malos)
    assert [round(t, 2) for t in d.instantes] == [round(10 / 30, 2), round(250 / 30, 2), round(500 / 30, 2)]
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL
    assert detalle.startswith("20 s · 4 de 600 cuadros dañados (0.67%): verás saltos breves hacia 00:00, 00:08, 00:16.")
    # el plan interno señala exactamente esos cuadros
    plan = rv._escanear_mjpeg(roto, rv._leer_avi(roto))
    assert plan.malos == malos and plan.estricto


def test_avi_un_solo_cuadro(sanos, tmp_path):
    roto = _danar(sanos["avi"], tmp_path / "uno.avi", [300])
    d = rv.medir_dano(roto)
    assert (d.cuadros_totales, d.cuadros_danados) == (CUADROS, 1)
    assert rv.describir_dano(d) == (PARCIAL, "20 s · 1 de 600 cuadros dañado (0.17%): verás un salto breve hacia 00:10.")


def test_avi_mucho_daño(sanos, tmp_path):
    roto = _danar(sanos["avi"], tmp_path / "mucho.avi", list(range(100, 250)))
    d = rv.medir_dano(roto)
    assert (d.cuadros_totales, d.cuadros_danados) == (CUADROS, 150)
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL
    assert "15 s en buen estado de 20 s" in detalle and "150 de 600 cuadros dañados (25.0%)" in detalle


def test_avi_todo_dañado_es_fallo(sanos, tmp_path):
    roto = _danar(sanos["avi"], tmp_path / "nada.avi", list(range(CUADROS)), "todo")
    assert rv.describir_dano(rv.medir_dano(roto))[0] == FALLO


def test_avi_cortado(sanos, tmp_path):
    datos = sanos["avi"].read_bytes()
    roto = tmp_path / "cortado.avi"
    roto.write_bytes(datos[:len(datos) * 6 // 10])
    d = rv.medir_dano(roto)
    assert d.cuadros_danados == 0 and 330 <= d.cuadros_totales <= 380
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL
    assert re.match(r"1[12] s recuperados de 20 s esperados · 320×240: al video le falta el final\.", detalle), detalle


def test_no_es_video(tmp_path):
    falso = tmp_path / "nada.avi"
    falso.write_bytes(os.urandom(5000))
    d = rv.medir_dano(falso)
    assert not d.legible and rv.describir_dano(d)[0] == FALLO
    assert not rv.medir_dano(tmp_path / "no_existe.avi").legible


def test_progreso_real_y_cancelacion(sanos, tmp_path, monkeypatch):
    monkeypatch.setattr(rv, "_LOTE_CUADROS", 32)
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", [5, 400])
    avances: list[float] = []
    d = rv.medir_dano(roto, lambda f, m: avances.append(f))
    assert d.cuadros_danados == 2
    assert avances == sorted(avances) and avances[-1] == 1.0 and all(0 <= f <= 1 for f in avances)
    assert sum(1 for f in avances if 0 < f < 1) >= 5          # avanza de verdad, no solo 0 y 1

    ya = Cancelador()
    ya.cancelar()
    with pytest.raises(Cancelado):
        rv.medir_dano(roto, cancel=ya)

    a_medias = Cancelador()
    vistos: list[float] = []

    def cancelar_pronto(f: float, _m: str) -> None:
        vistos.append(f)
        a_medias.cancelar()

    t0 = time.monotonic()
    with pytest.raises(Cancelado):
        rv.medir_dano(roto, cancelar_pronto, a_medias)
    assert len(vistos) == 1 and time.monotonic() - t0 < 10     # se detiene en el acto
    roto.unlink()                                               # nadie se quedo con el archivo abierto


def test_diagnostico_con_cifras(sanos, tmp_path):
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", [10, 250, 251, 500])
    d = rv.diagnosticar_video(roto)
    assert not d.sano and d.reparable
    assert "4 de 600 cuadros dañados" in " ".join(d.problemas)
    assert "cuadro anterior" in d.sugerencia
    assert rv.diagnosticar_video(sanos["avi"]).sano


# ------------------------------------------------------------------ reparacion: cuadro anterior

def test_reparar_sustituye_cada_cuadro_dañado_por_el_anterior(sanos, tmp_path):
    malos = [10, 250, 251, 500]
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", malos)
    antes = _md5(roto)
    avances: list[float] = []
    r = rv.reparar_video(roto, tmp_path / "out", progreso=lambda f, m: avances.append(f))
    assert r.salida is not None and r.salida.suffix == ".avi" and r.tam == r.salida.stat().st_size
    assert "Se sustituyeron 4 cuadros dañados por el cuadro anterior" in r.detalle, r.detalle
    assert "sin recomprimir" in r.detalle
    assert r.estado == OK                # era lo unico malo y el resultado mide 0 dañados; el detalle dice cuantos
    assert avances == sorted(avances) and avances[-1] == 1.0
    assert _md5(roto) == antes           # el original no se toca

    # el resultado ya no tiene ni un cuadro dañado y conserva duracion y numero de cuadros
    d = rv.medir_dano(r.salida)
    assert (d.cuadros_totales, d.cuadros_danados) == (CUADROS, 0)
    assert abs(d.duracion - 20.0) < 0.01
    assert rv.describir_dano(d) == (OK, "20 s · 320×240 · se reproduce completo")
    e, o = _examinar(r.salida), _examinar(sanos["avi"])
    assert not e["errores"] and e["audio"] and len(e["hashes"]) == CUADROS
    # los cuadros buenos son identicos a los originales (no se recomprimio nada)...
    for k in range(CUADROS):
        if k not in malos:
            assert e["hashes"][k] == o["hashes"][k], k
    # ...y cada dañado es una copia del anterior bueno
    assert e["hashes"][10] == o["hashes"][9]
    assert e["hashes"][250] == e["hashes"][251] == o["hashes"][249]
    assert e["hashes"][500] == o["hashes"][499]
    assert not list((tmp_path / "out").glob(".reparando_*"))


def test_reparar_estructura_rota_y_primer_cuadro(sanos, tmp_path):
    """Trozo con la etiqueta rota y daño en el primer cuadro (no hay 'anterior': se usa el siguiente)."""
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", [0, 1, 300], "trozo")
    r = rv.reparar_video(roto, tmp_path / "out")
    assert "Se sustituyeron 3 cuadros dañados por el cuadro anterior" in r.detalle, r.detalle
    d = rv.medir_dano(r.salida)
    assert (d.cuadros_totales, d.cuadros_danados) == (CUADROS, 0)
    e, o = _examinar(r.salida), _examinar(sanos["avi"])
    assert not e["errores"] and len(e["hashes"]) == CUADROS
    assert e["hashes"][0] == e["hashes"][1] == o["hashes"][2] and e["hashes"][300] == o["hashes"][299]


def test_reparar_dañado_a_mp4_decodifica_limpio(sanos, tmp_path):
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", [10, 250, 251, 500])
    r = rv.reparar_video(roto, tmp_path / "out", "MP4")
    assert r.salida.suffix == ".mp4" and "Se sustituyeron 4 cuadros dañados" in r.detalle
    assert "sin recomprimir" not in r.detalle
    e = _examinar(r.salida)
    assert not e["errores"] and e["audio"] and len(e["hashes"]) == CUADROS
    d = rv.medir_dano(r.salida)
    assert d.cuadros_danados == 0 and rv.describir_dano(d)[0] == OK


def test_reparar_avi_sano_sigue_siendo_ok(sanos, tmp_path):
    r = rv.reparar_video(sanos["avi"], tmp_path / "out")
    assert r.estado == OK and "sustituy" not in r.detalle


# ------------------------------------------------------------------ MP4 H.264 (conteo con ffmpeg)

def test_mp4_sano(sanos):
    d = rv.medir_dano(sanos["mp4"])
    assert d.legible and not d.exacto
    assert (d.cuadros_totales, d.cuadros_danados) == (150, 0)
    assert rv.describir_dano(d) == (OK, "5.0 s · 320×240 · se reproduce completo")


def test_mp4_dañado_dice_cuantos(sanos, tmp_path):
    datos = bytearray(sanos["mp4"].read_bytes())
    medio = len(datos) // 2
    datos[medio:medio + 3000] = random.Random(3).randbytes(3000)
    roto = tmp_path / "roto.mp4"
    roto.write_bytes(datos)
    avances: list[float] = []
    d = rv.medir_dano(roto, lambda f, m: avances.append(f))
    assert d.legible and not d.exacto
    assert 1 <= d.cuadros_danados < 100 and 140 <= d.cuadros_totales <= 150
    assert d.instantes and all(0 <= t <= 5.5 for t in d.instantes)
    estado, detalle = rv.describir_dano(d)
    assert estado == PARCIAL
    assert f"al menos {d.cuadros_danados} de {d.cuadros_totales} cuadros dañados" in detalle, detalle
    assert "hacia 00:0" in detalle and "completo" not in detalle
    assert avances and all(0 <= f <= 1 for f in avances)


def test_contador_de_quejas_de_ffmpeg():
    c = rv._ContadorErrores()
    for linea, seg in [
        ("[mjpeg @ 0000] overread 8", 1.0),                       # media imagen en verde: cuenta
        ("[mjpeg @ 0000] dqt: invalid precision", 3.0),
        ("[vist#0:0/mjpeg @ 0000] [dec:mjpeg @ 0000] Error submitting packet to decoder: Invalid data found "
         "when processing input", 3.0),
        ("[h264 @ 0000] error while decoding MB 12 3, bytestream -5", 9.0),
        ("    Last message repeated 2 times", 9.0),
        ("[aist#0:1/aac @ 0000] [dec:aac @ 0000] Error submitting packet to decoder: Invalid data found", 9.5),
        ("[null @ 0000] Application provided invalid, non monotonically increasing dts to muxer", 9.6),
    ]:
        c(linea, seg)
    # overread + rechazo son el mismo cuadro; el de H.264 se repitio dos veces mas
    assert (c.cuadros, c.rechazados, c.sonido) == (4, 1, 1)
    assert c.momentos == [1.0, 9.0]


# ------------------------------------------------------------------ recuperacion de tarjeta

def test_recuperacion_informa_con_cifras(sanos, tmp_path):
    estado, detalle = recuperacion._validar_medio("AVI", sanos["avi"], True, Cancelador())
    assert (estado, detalle) == (OK, "20 s · 320×240 · se reproduce completo")
    roto = _danar(sanos["avi"], tmp_path / "roto.avi", [10, 250, 251, 500])
    avances: list[float] = []
    estado, detalle = recuperacion._validar_medio("AVI", roto, True, Cancelador(), avances.append)
    assert estado == PARCIAL
    assert "4 de 600 cuadros dañados (0.67%)" in detalle and "hacia 00:00, 00:08, 00:16" in detalle
    assert "tramos dañados" not in detalle            # el texto vago de antes
    assert avances and all(0 <= f <= 1 for f in avances)
    estado, detalle = recuperacion._validar_medio("MP4", sanos["mp4"], True, Cancelador())
    assert (estado, detalle) == (OK, "5.0 s · 320×240 · se reproduce completo")
    # entero pero irreproducible: se queda guardado como PARCIAL, nunca se tira
    nada = _danar(sanos["avi"], tmp_path / "nada.avi", list(range(CUADROS)), "todo")
    estado, detalle = recuperacion._validar_medio("AVI", nada, True, Cancelador())
    assert estado == PARCIAL and "repar" in detalle


# ------------------------------------------------------------------ los videos reales de la Nikon

_REALES = ["REC_001160.AVI", "DSCN4037.AVI", "REC_019457.AVI", "DSCN0093.AVI"]


@pytest.mark.lento
@pytest.mark.parametrize("nombre", _REALES)
def test_videos_reales_de_la_tarjeta(nombre):
    ruta = REALES / nombre
    if not ruta.is_file():
        pytest.skip(f"no esta {ruta}")
    megas = ruta.stat().st_size / (1 << 20)
    t0 = time.monotonic()
    d = rv.medir_dano(ruta)
    seg = time.monotonic() - t0
    estado, detalle = rv.describir_dano(d)
    print(f"\n{nombre}: {d.cuadros_danados} de {d.cuadros_totales} cuadros dañados en {seg:.1f} s -> {estado}: {detalle}")
    assert d.legible and d.exacto
    assert seg < max(30.0, megas / 20)                 # 1.5 GB en bastante menos de lo que tardaba ffmpeg solo
    if nombre == "REC_001160.AVI":
        assert d.cuadros_danados == 0 and estado == OK and "se reproduce completo" in detalle
    else:
        assert 0 < d.cuadros_danados < 50
        assert estado == PARCIAL and f"{d.cuadros_danados} de {d.cuadros_totales:,} cuadros dañados" in detalle


@pytest.mark.lento
def test_reparar_video_real_pequeño(tmp_path):
    ruta = REALES / "DSCN4037.AVI"
    if not ruta.is_file():
        pytest.skip(f"no esta {ruta}")
    antes = rv.medir_dano(ruta)
    r = rv.reparar_video(ruta, tmp_path)
    assert f"{antes.cuadros_danados} cuadros dañados por el cuadro anterior" in r.detalle, r.detalle
    d = rv.medir_dano(r.salida)
    assert (d.cuadros_totales, d.cuadros_danados) == (antes.cuadros_totales, 0)
    assert rv.describir_dano(d)[0] == OK
    assert not _examinar(r.salida)["errores"]
