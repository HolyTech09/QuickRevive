"""Mejorar videos: agrandar (clasico e IA), limpiar imagen y restaurar sonido.

Los videos se generan con ffmpeg imitando una camara vieja: 320x240, ruido, sonido a 8 kHz con siseo.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import imageio_ffmpeg
import pytest

from recuperador.core import mejorar as mj
from recuperador.core import mejorar_ia
from recuperador.core.tipos import FALLO, OK, Cancelado, Cancelador

FF = imageio_ffmpeg.get_ffmpeg_exe()


def _crear(salida: Path, *extra: str, tam: str = "320x240", dur: float = 2, sonido: bool = True,
           vf: str = "noise=alls=12:allf=t") -> Path:
    args = ["-f", "lavfi", "-i", f"testsrc2=size={tam}:rate=30"]
    if sonido:
        # tono + siseo, a 8 kHz y 8 bits como las camaras de fotos de hace años
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=8000",
                 "-f", "lavfi", "-i", "anoisesrc=color=white:amplitude=0.05:sample_rate=8000",
                 "-filter_complex", "[1:a][2:a]amix=inputs=2[a]", "-map", "0:v", "-map", "[a]",
                 "-c:a", "pcm_u8", "-ac", "1"]
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-v", "error", "-y", *args, "-t", str(dur),
                        "-vf", vf, "-c:v", "mjpeg", "-q:v", "5", *extra, str(salida)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return salida


def _info(ruta: Path) -> dict:
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(ruta)], capture_output=True)
    t = r.stderr.decode(errors="replace")
    v = re.search(r"Video: (\w+).*?, (\d+)x(\d+)", t)
    a = re.search(r"Audio: (\w+).*?, (\d+) Hz", t)
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    return {"vcodec": v.group(1), "tam": (int(v.group(2)), int(v.group(3))),
            "audio": a and (a.group(1), int(a.group(2))), "bt709": "bt709" in t,
            "dur": int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))}


def _errores(ruta: Path) -> str:
    r = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-f", "null", "-"], capture_output=True)
    return r.stderr.decode(errors="replace").strip()


def _md5(ruta: Path) -> str:
    return hashlib.md5(ruta.read_bytes()).hexdigest()


# ------------------------------------------------------------------ tamaño final

@pytest.mark.parametrize("ancho,alto,sar,res,esperado", [
    (640, 480, (1, 1), "4K", (2880, 2160)),
    (640, 480, (1, 1), "1080p", (1440, 1080)),
    (720, 480, (8, 9), "4K", (2880, 2160)),            # DV/VHS: pixeles no cuadrados
    (1920, 1080, (1, 1), "1080p", (1920, 1080)),       # ya es de ese tamaño
    (3840, 2160, (1, 1), "1080p", (3840, 2160)),       # nunca se achica
    (720, 1280, (1, 1), "4K", (2160, 3840)),           # vertical (celular)
    (320, 240, (1, 1), "igual", (320, 240)),
    (854, 480, (1, 1), "1080p", (1922, 1080)),
])
def test_tamano_destino(ancho, alto, sar, res, esperado):
    assert mj.tamano_destino(ancho, alto, sar, res) == esperado


# ------------------------------------------------------------------ modo clasico

def test_clasico_a_1080p_con_sonido_restaurado(tmp_path):
    original = _crear(tmp_path / "viejo.avi")
    antes = _md5(original)
    r = mj.mejorar_video(original, tmp_path / "out", mj.OpcionesMejora(resolucion="1080p"))
    assert r.estado == OK, r.detalle
    assert r.salida.name == "viejo_mejorado.mp4" and r.salida.parent == tmp_path / "out"
    i = _info(r.salida)
    assert i["tam"] == (1440, 1080) and i["vcodec"] == "h264" and i["bt709"]
    assert i["audio"] == ("aac", 48000)
    assert abs(i["dur"] - 2) < 0.2
    assert not _errores(r.salida)
    assert "1440×1080" in r.detalle and "sonido" in r.detalle and "8 kHz" in r.detalle
    assert _md5(original) == antes                         # el original no se toca
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["viejo_mejorado.mp4"]   # sin restos


def test_limpiar_sonido_baja_el_siseo(tmp_path):
    """Con la limpieza, el ruido entre los tonos baja de verdad (se mide)."""
    original = _crear(tmp_path / "viejo.avi", dur=3)
    con = mj.mejorar_video(original, tmp_path / "con", mj.OpcionesMejora(resolucion="igual", limpiar_imagen=False))
    sin = mj.mejorar_video(original, tmp_path / "sin", mj.OpcionesMejora(resolucion="igual", limpiar_imagen=False,
                                                                         limpiar_sonido=False))
    assert con.estado == OK and sin.estado == OK

    def ruido_alto(ruta):  # energia por encima de 2 kHz (el tono es de 440 Hz)
        r = subprocess.run([FF, "-nostdin", "-i", str(ruta), "-af", "highpass=f=2000,highpass=f=2000,volumedetect",
                            "-vn", "-f", "null", "-"], capture_output=True)
        return float(re.search(r"mean_volume: (-?[\d.]+) dB", r.stderr.decode()).group(1))

    assert ruido_alto(con.salida) < ruido_alto(sin.salida) - 6


def test_entrelazado_se_detecta_y_se_quita(tmp_path):
    entrelazado = tmp_path / "dv.mkv"
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=720x576:rate=50", "-t", "2", "-vf", "tinterlace=mode=interleave_top,setfield=tff",
                        "-c:v", "libx264", "-flags", "+ildct+ilme", "-x264-params", "tff=1", str(entrelazado)],
                       capture_output=True)
    assert r.returncode == 0, r.stderr
    assert mj._entrelazado(entrelazado, None)
    progresivo = tmp_path / "prog.avi"
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-t", "2",
                    "-c:v", "mjpeg", str(progresivo)], check=True)
    assert not mj._entrelazado(progresivo, None)
    res = mj.mejorar_video(entrelazado, tmp_path / "out", mj.OpcionesMejora(resolucion="igual"))
    assert res.estado == OK, res.detalle
    assert "entrelazado" in res.detalle


def test_sin_sonido_y_mkv(tmp_path):
    original = _crear(tmp_path / "mudo.avi", sonido=False)
    r = mj.mejorar_video(original, tmp_path / "out", mj.OpcionesMejora(resolucion="igual", formato="MKV"))
    assert r.estado == OK, r.detalle
    assert r.salida.suffix == ".mkv"
    i = _info(r.salida)
    assert i["audio"] is None and i["tam"] == (320, 240)
    assert "sonido" not in r.detalle


def test_nunca_sobrescribe(tmp_path):
    original = _crear(tmp_path / "v.avi", sonido=False, dur=1)
    salida = tmp_path / "out"
    salida.mkdir()
    (salida / "v_mejorado.mp4").write_bytes(b"no tocar")
    r = mj.mejorar_video(original, salida, mj.OpcionesMejora(resolucion="igual"))
    assert r.estado == OK and r.salida.name == "v_mejorado_1.mp4"
    assert (salida / "v_mejorado.mp4").read_bytes() == b"no tocar"


def test_no_video_o_ilegible(tmp_path):
    foto = tmp_path / "nada.bin"
    foto.write_bytes(b"\x00" * 5000)
    r = mj.mejorar_video(foto, tmp_path / "out")
    assert r.estado == FALLO and "video" in r.detalle
    roto = tmp_path / "roto.mp4"
    roto.write_bytes(b"\x00\x00\x00\x18ftypisom" + bytes(4) + b"isommp41" + bytes(3000))
    r = mj.mejorar_video(roto, tmp_path / "out")
    assert r.estado == FALLO and "Reparar" in r.detalle
    r = mj.mejorar_video(foto, tmp_path / "out", mj.OpcionesMejora(resolucion="8K"))
    assert r.estado == FALLO


def test_cancelar_no_deja_nada(tmp_path):
    original = _crear(tmp_path / "v.avi", dur=6)
    cancel = Cancelador()

    def progreso(f, m):
        if f > 0.1:
            cancel.cancelar()

    salida = tmp_path / "out"
    with pytest.raises(Cancelado):
        mj.mejorar_video(original, salida, mj.OpcionesMejora(resolucion="1080p"), progreso, cancel)
    assert not list(salida.iterdir())


# ------------------------------------------------------------------ modo IA

def test_ia_sin_modelo_lo_explica(tmp_path, monkeypatch):
    monkeypatch.setattr(mejorar_ia, "MODELO", tmp_path / "no_existe.onnx")
    original = _crear(tmp_path / "v.avi", sonido=False, dur=1)
    r = mj.mejorar_video(original, tmp_path / "out", mj.OpcionesMejora(metodo="ia"))
    assert r.estado == FALLO and ("modelo" in r.detalle or "onnxruntime" in r.detalle)
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


@pytest.mark.skipif(bool(mejorar_ia.motivo_no_disponible()), reason="sin modelo u onnxruntime")
def test_ia_agranda_y_reconstruye(tmp_path):
    original = _crear(tmp_path / "v.avi", tam="160x120", dur=1)
    r = mj.mejorar_video(original, tmp_path / "out", mj.OpcionesMejora(resolucion="1080p", metodo="ia"))
    assert r.estado == OK, r.detalle
    i = _info(r.salida)
    assert i["tam"] == (1440, 1080) and i["audio"] == ("aac", 48000)
    assert not _errores(r.salida)
    assert "inteligencia artificial" in r.detalle


@pytest.mark.skipif(bool(mejorar_ia.motivo_no_disponible()), reason="sin modelo u onnxruntime")
def test_ia_teselas_no_dejan_juntas(tmp_path):
    """Un cuadro mayor que una tesela da lo mismo que procesarlo de una vez (salvo el borde)."""
    import numpy as np
    sesion = mejorar_ia._sesion()
    rng = np.random.default_rng(1)
    cuadro = (rng.random((200, 260, 3)) * 255).astype(np.uint8)
    entero = mejorar_ia.agrandar_cuadro(sesion, cuadro)
    viejo = mejorar_ia._TESELA
    try:
        mejorar_ia._TESELA = 96
        teselas = mejorar_ia.agrandar_cuadro(sesion, cuadro)
    finally:
        mejorar_ia._TESELA = viejo
    assert entero.shape == teselas.shape == (800, 1040, 3)
    assert np.abs(entero.astype(int) - teselas.astype(int)).mean() < 2.0


@pytest.mark.skipif(bool(mejorar_ia.motivo_no_disponible()), reason="sin modelo u onnxruntime")
def test_ia_devuelve_la_textura_fina():
    """La IA sola alisa una textura fina; con la textura devuelta, el detalle fino vuelve a
    parecerse al del agrandado clasico (y con fuerza 0 no cambia nada)."""
    import numpy as np
    from PIL import Image, ImageFilter
    rng = np.random.default_rng(3)
    # textura fina y de poco contraste, como la tela de una chaqueta oscura
    tela = (70 + rng.normal(0, 10, (96, 128))).clip(0, 255).astype(np.uint8)
    tela = np.asarray(Image.fromarray(tela).filter(ImageFilter.GaussianBlur(0.6)))
    cuadro = np.repeat(tela[:, :, None], 3, axis=2)
    sesion = mejorar_ia._sesion()
    ia = mejorar_ia.agrandar_cuadro(sesion, cuadro)
    con = mejorar_ia.devolver_textura(cuadro, ia, 0.6)
    assert (mejorar_ia.devolver_textura(cuadro, ia, 0.0) == ia).all()

    def fino(a):
        img = Image.fromarray(a[:, :, 0])
        return float(np.abs(np.asarray(img, float) - np.asarray(img.filter(ImageFilter.GaussianBlur(6)), float)).mean())

    assert fino(ia) < 1.0                   # la IA sola la borra
    assert fino(con) > fino(ia) * 3         # y vuelve


@pytest.mark.skipif(bool(mejorar_ia.motivo_no_disponible()) or not mejorar_ia.MODELO_COMPLETO.is_file(),
                    reason="sin el modelo completo")
def test_modelo_completo_da_lo_mismo_que_por_procesador():
    """El modelo con la textura dentro (todo en la tarjeta grafica) da la misma imagen que la IA
    basica + devolver_textura en el procesador."""
    import numpy as np
    from PIL import Image, ImageFilter
    rng = np.random.default_rng(5)
    base = (rng.random((60, 80)) * 255).astype(np.uint8)
    img = np.asarray(Image.fromarray(base).resize((320, 240), Image.BICUBIC).filter(ImageFilter.GaussianBlur(1)))
    cuadro = np.ascontiguousarray(np.stack([img, img[::-1], img[:, ::-1]], axis=2))
    completo = mejorar_ia._sesion()
    basico = mejorar_ia._sesion(completo=False)
    assert mejorar_ia.es_completo(completo) and not mejorar_ia.es_completo(basico)
    gpu = mejorar_ia.agrandar_cuadro(completo, cuadro, 0.6).astype(int)
    cpu = mejorar_ia.devolver_textura(cuadro, mejorar_ia.agrandar_cuadro(basico, cuadro), 0.6).astype(int)
    assert np.abs(gpu - cpu).mean() < 1.0
    sola = mejorar_ia.agrandar_cuadro(basico, cuadro).astype(int)
    assert np.abs(mejorar_ia.agrandar_cuadro(completo, cuadro, 0.0).astype(int) - sola).max() <= 1


def test_modelo_completo_se_puede_rearmar(tmp_path):
    """El modelo completo de la carpeta modelos/ sale de herramientas/armar_modelo_ia.py."""
    pytest.importorskip("onnx")
    if bool(mejorar_ia.motivo_no_disponible()) or not mejorar_ia.MODELO_COMPLETO.is_file():
        pytest.skip("sin modelos")
    import importlib.util
    import numpy as np
    import onnxruntime as ort
    ruta = Path(__file__).resolve().parents[1] / "herramientas" / "armar_modelo_ia.py"
    spec = importlib.util.spec_from_file_location("armar_modelo_ia", ruta)
    armador = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(armador)
    nuevo = armador.armar(mejorar_ia.MODELO, tmp_path / "rearmado.onnx")
    cuadro = (np.random.default_rng(2).random((1, 40, 56, 3)) * 255).astype(np.uint8)
    entrada = {"cuadro": cuadro, "fuerza": np.array(0.6, np.float32)}
    a = ort.InferenceSession(str(nuevo), providers=["CPUExecutionProvider"]).run(None, entrada)[0]
    b = ort.InferenceSession(str(mejorar_ia.MODELO_COMPLETO), providers=["CPUExecutionProvider"]).run(None, entrada)[0]
    assert a.shape == (1, 160, 224, 3) and (a == b).all()


# ------------------------------------------------------------------ IA de video (RealBasicVSR)

from recuperador.core import mejorar_vsr  # noqa: E402

_SIN_VSR = bool(mejorar_vsr.motivo_no_disponible())


def test_ia_video_sin_modelos_lo_explica(tmp_path, monkeypatch):
    monkeypatch.setattr(mejorar_vsr, "CARPETA", tmp_path / "no_existe")
    original = _crear(tmp_path / "v.avi", sonido=False, dur=1)
    r = mj.mejorar_video(original, tmp_path / "out", mj.OpcionesMejora(metodo="ia_video"))
    assert r.estado == FALLO and ("modelos" in r.detalle or "onnxruntime" in r.detalle)
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


class _RedFalsa:
    """Marca cada cuadro con su valor: sirve para ver que los tramos salen completos y en orden."""
    def __init__(self):
        self.ventanas = []

    def tramo(self, cuadros, fuerza, cancel=None):
        self.ventanas.append(len(cuadros))
        return [c.copy() for c in cuadros]


@pytest.mark.parametrize("n,tramo", [(1, 4), (4, 4), (5, 4), (13, 4), (30, 8), (7, 20)])
def test_ia_video_tramos_completos_y_en_orden(n, tramo):
    import numpy as np
    cuadros = [np.full((4, 4, 3), i, np.uint8) for i in range(n)]
    red = _RedFalsa()
    salida = list(mejorar_vsr.agrandar_video(iter(cuadros), 0.6, red=red, tramo=tramo))
    assert [int(c[0, 0, 0]) for c in salida] == list(range(n))
    assert max(red.ventanas) <= tramo + 2 * mejorar_vsr.SOLAPE


@pytest.mark.skipif(_SIN_VSR, reason="sin los modelos de la IA de video")
def test_ia_video_mide_el_movimiento():
    """SPyNet (convertido sin PyTorch) mide bien un desplazamiento conocido."""
    import numpy as np
    from PIL import Image, ImageFilter
    rng = np.random.default_rng(4)
    img = np.asarray(Image.fromarray((rng.random((60, 80, 3)) * 255).astype(np.uint8))
                     .resize((320, 256), Image.BICUBIC).filter(ImageFilter.GaussianBlur(1)))
    x = np.ascontiguousarray(img.transpose(2, 0, 1)[None], np.float32) / 255
    red = mejorar_vsr.Red()
    otro = np.roll(x, (2, 3), axis=(2, 3))          # otro(p) = ref(p - (3, 2))
    f = red._correr("spynet", ref=x, otro=otro)[0][:, 30:-30, 30:-30]
    assert abs(np.median(f[0]) - 3) < 0.2 and abs(np.median(f[1]) - 2) < 0.2


@pytest.mark.skipif(_SIN_VSR, reason="sin los modelos de la IA de video")
def test_ia_video_tramos_casi_igual_que_de_una_vez():
    """Partir en tramos (con solape) da casi lo mismo que procesar todo junto, y un tamaño que no
    es multiplo de 32 sale con el tamaño justo."""
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(6)
    fondo = np.asarray(Image.fromarray((rng.random((20, 30, 3)) * 255).astype(np.uint8))
                       .resize((150, 100), Image.BICUBIC))
    cuadros = [np.ascontiguousarray(np.roll(fondo, i, axis=1)[:70, :90]) for i in range(14)]
    red = mejorar_vsr.Red()
    junto = list(mejorar_vsr.agrandar_video(cuadros, 0.6, red=red, tramo=20))
    partido = list(mejorar_vsr.agrandar_video(cuadros, 0.6, red=red, tramo=4))
    assert len(junto) == len(partido) == 14 and junto[0].shape == (280, 360, 3)
    dif = np.mean([np.abs(a.astype(int) - b.astype(int)).mean() for a, b in zip(junto, partido)])
    assert dif < 2.0, dif
    # reducido a su tamaño, se parece al cuadro ya limpio (no es basura; el limpiador si cambia
    # bastante este ruido de colores artificial)
    chico = np.asarray(Image.fromarray(junto[7]).resize((90, 70), Image.BOX)).astype(int)
    x = np.ascontiguousarray(cuadros[7].transpose(2, 0, 1)[None], np.float32) / 255
    limpio = red._limpiar(np.pad(x, ((0, 0), (0, 0), (0, 26), (0, 6)), mode="reflect"))[0, :, :70, :90]
    assert np.abs(chico - limpio.transpose(1, 2, 0) * 255).mean() < 10


@pytest.mark.skipif(_SIN_VSR, reason="sin los modelos de la IA de video")
def test_ia_video_agranda_con_sonido(tmp_path):
    original = _crear(tmp_path / "v.avi", tam="160x120", dur=1)
    r = mj.mejorar_video(original, tmp_path / "out", mj.OpcionesMejora(resolucion="1080p", metodo="ia_video"))
    assert r.estado == OK, r.detalle
    i = _info(r.salida)
    assert i["tam"] == (1440, 1080) and i["audio"] == ("aac", 48000)
    assert not _errores(r.salida)
    assert "de video" in r.detalle


# ------------------------------------------------------------------ solo un tramo

@pytest.mark.parametrize("metodo", ["clasico", "ia"])
def test_mejorar_solo_un_tramo(tmp_path, metodo):
    if metodo == "ia" and mejorar_ia.motivo_no_disponible():
        pytest.skip("sin modelo u onnxruntime")
    original = _crear(tmp_path / "viejo.avi", tam="160x120", dur=4)
    op = mj.OpcionesMejora(resolucion="1080p", metodo=metodo, inicio=1.0, fin=2.6)
    r = mj.mejorar_video(original, tmp_path / "out", op)
    assert r.estado == OK, r.detalle
    assert r.salida.name == "viejo_mejorado_0m01-0m03.mp4"
    i = _info(r.salida)
    assert abs(i["dur"] - 1.6) < 0.15 and i["audio"] == ("aac", 48000) and i["tam"] == (1440, 1080)
    assert not _errores(r.salida)
    assert r.detalle.startswith("Solo el tramo de 0:01 a 0:03.")


def test_tramo_se_ajusta_al_video():
    op = mj.OpcionesMejora
    assert mj.ajustar_tramo(op(inicio=0, fin=9.0), 9.0) == op()                 # el video entero: sin tramo
    assert mj.ajustar_tramo(op(inicio=2, fin=50), 9.0) == op(inicio=2.0)         # hasta el final
    assert mj.ajustar_tramo(op(fin=3), 9.0) == op(fin=3.0)
    assert mj.args_tramo(op(inicio=2.0, fin=5.0)) == ["-ss", "2.000", "-t", "3.000"]
    assert mj.args_tramo(op()) == []
    with pytest.raises(ValueError):
        mj.ajustar_tramo(op(inicio=4, fin=4.2), 9.0)
