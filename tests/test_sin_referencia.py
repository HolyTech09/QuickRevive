"""MP4/MOV sin 'moov' y SIN video de referencia: se deduce de los propios cuadros como esta
grabado el video (H.264). Los videos se generan con ffmpeg imitando distintos codificadores y
se les quita el final; el resultado se compara cuadro a cuadro con el original.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import imageio_ffmpeg
import pytest

from recuperador.core import adivinar_h264 as ad
from recuperador.core import reparar_video as rv
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelado, Cancelador

FF = imageio_ffmpeg.get_ffmpeg_exe()
X264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
SIN_SEI = ["-bsf:v", "filter_units=remove_types=6"]     # como un celular: sin el texto de opciones de x264


def _crear(salida: Path, tam: str, *codecs: str, dur: float = 4, audio: bool = True) -> Path:
    args = ["-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={tam}:rate=30"]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    r = subprocess.run([FF, "-hide_banner", "-nostdin", *args, "-t", str(dur), *codecs,
                        *(["-c:a", "aac"] if audio else []), str(salida)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return salida


def _sin_final(origen: Path, destino: Path, hasta: int | None = None) -> Path:
    """Copia cortada donde empieza el moov (grabacion que no se cerro), o antes si se pide."""
    est = rv._analizar_mp4(origen)
    assert est.moov is not None and est.moov[0] > est.datos_ini, "el moov deberia estar al final"
    destino.write_bytes(origen.read_bytes()[:hasta or est.moov[0]])
    return destino


def _hashes(ruta: Path) -> list[str]:
    r = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-map", "0:v:0", "-f", "framemd5", "-"],
                       capture_output=True)
    return [l.split(",")[-1].strip() for l in r.stdout.decode().splitlines() if l and not l.startswith("#")]


def _errores(ruta: Path) -> str:
    r = subprocess.run([FF, "-v", "error", "-nostdin", "-i", str(ruta), "-f", "null", "-"], capture_output=True)
    return r.stderr.decode(errors="replace").strip()


def _psnr(a: Path, b: Path) -> float:
    """PSNR medio cuadro a cuadro (por numero de cuadro, no por tiempo)."""
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(a), "-i", str(b), "-lavfi",
                        "[0:v]setpts=N[x];[1:v]setpts=N[y];[x][y]psnr", "-f", "null", "-"], capture_output=True)
    m = re.search(r"average:([\d.]+|inf)", r.stderr.decode(errors="replace"))
    assert m, r.stderr.decode(errors="replace")[-500:]
    return float(m.group(1))


def _md5(ruta: Path) -> str:
    return hashlib.md5(ruta.read_bytes()).hexdigest()


def _tam(ruta: Path) -> tuple[int, int]:
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(ruta)], capture_output=True)
    m = re.search(r"Video: .*?, (\d{2,5})x(\d{2,5})", r.stderr.decode(errors="replace"))
    return int(m.group(1)), int(m.group(2))


def _reparar_y_comprobar(sano: Path, tmp_path: Path) -> tuple:
    roto = _sin_final(sano, tmp_path / "sinfinal.mp4")
    antes = _md5(roto)
    assert not _hashes(roto)                       # ffmpeg solo no puede abrirlo
    r = rv.reparar_video(roto, tmp_path / "out")
    assert _md5(roto) == antes                     # el original no se toca
    return r, roto


# ------------------------------------------------------------------ piezas sueltas

def test_bits_ida_y_vuelta():
    e = ad._Escritor()
    valores = [0, 1, 2, 7, 26, 255, 1000, 65535]
    for v in valores:
        e.ue(v)
    for v in (-26, -2, 0, 3, 12):
        e.se(v)
    e.u(16, 0)                                     # fuerza 00 00 -> prevencion de emulacion
    e.u(8, 1)
    nal = e.nal(0x67)
    assert b"\x00\x00\x03" in nal
    b = ad._Bits(ad._rbsp(nal))
    assert [b.ue() for _ in valores] == valores
    assert [b.se() for _ in range(5)] == [-26, -2, 0, 3, 12]
    assert b.u(16) == 0 and b.u(8) == 1


def test_cabeceras_generadas_las_entiende_ffmpeg(tmp_path):
    a = ad.Ajustes(bits_cuadro=5, poc=0, bits_poc=6, cabac=True, t8x8=True, qp=23, croma=-2,
                   ancho_mb=120, alto_mb=68, ancho=1920, alto=1080, reorden=2, max_refs=4)
    crudo = tmp_path / "solo_cabeceras.h264"
    crudo.write_bytes(b"".join(b"\0\0\0\1" + n for n in a.cabeceras()))
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(crudo), "-c", "copy", "-bsf:v", "trace_headers",
                        "-f", "null", "-"], capture_output=True)
    texto = r.stderr.decode(errors="replace")
    for campo, valor in (("log2_max_frame_num_minus4", 1), ("log2_max_pic_order_cnt_lsb_minus4", 2),
                         ("pic_width_in_mbs_minus1", 119), ("pic_height_in_map_units_minus1", 67),
                         ("frame_crop_bottom_offset", 4), ("entropy_coding_mode_flag", 1),
                         ("pic_init_qp_minus26", -3), ("chroma_qp_index_offset", -2),
                         ("transform_8x8_mode_flag", 1), ("max_num_reorder_frames", 2)):
        assert re.search(rf"{campo}\s+\S+ = {valor}\b", texto), campo


# ------------------------------------------------------------------ casos completos

def test_sin_cuadros_b_sale_identico(tmp_path):
    """El caso tipico de celular (H.264 High, sin cuadros B): los cuadros salen exactos, sin recomprimir."""
    sano = _crear(tmp_path / "sano.mp4", "1280x720", *X264, "-bf", "0", "-g", "30", *SIN_SEI)
    r, _roto = _reparar_y_comprobar(sano, tmp_path)
    assert r.estado == PARCIAL, r.detalle          # nunca Completo: la velocidad se supone
    assert r.salida.suffix == ".mp4" and r.salida.parent == tmp_path / "out"
    assert "recomprimir" not in r.detalle
    assert "30 cuadros por segundo" in r.detalle and "El sonido se rescató" in r.detalle
    assert "1280×720" in r.detalle
    assert _hashes(r.salida) == _hashes(sano)
    assert not _errores(r.salida)
    assert _tam(r.salida) == (1280, 720)


def test_1080p_recorta_el_borde(tmp_path):
    """1080 no es multiplo de 16: se codifica con 1088 y hay que recortar 8 lineas."""
    sano = _crear(tmp_path / "sano.mp4", "1920x1080", *X264, "-bf", "0", "-g", "15", "-crf", "30", dur=2)
    r, _roto = _reparar_y_comprobar(sano, tmp_path)
    assert r.estado == PARCIAL, r.detalle
    assert _tam(r.salida) == (1920, 1080)
    assert _hashes(r.salida) == _hashes(sano)


def test_con_cuadros_b(tmp_path):
    """x264 por defecto: cuadros B, prediccion ponderada, 3 referencias. Se recomprime para
    ordenar los cuadros, asi que se compara la imagen, no los bytes."""
    sano = _crear(tmp_path / "sano.mp4", "640x360", *X264, "-g", "30", *SIN_SEI)
    r, _roto = _reparar_y_comprobar(sano, tmp_path)
    assert r.estado == PARCIAL, r.detalle
    assert len(_hashes(r.salida)) == len(_hashes(sano)) == 120
    assert not _errores(r.salida)
    assert _psnr(sano, r.salida) > 40


def test_varios_cortes_por_cuadro(tmp_path):
    sano = _crear(tmp_path / "sano.mp4", "1280x720", *X264, "-bf", "0", "-g", "30", "-slices", "4", *SIN_SEI)
    r, _roto = _reparar_y_comprobar(sano, tmp_path)
    assert r.estado == PARCIAL, r.detalle
    assert _hashes(r.salida) == _hashes(sano)


def test_cavlc_baseline(tmp_path):
    """Perfil basico (CAVLC): la calidad inicial no cambia la lectura y se deduce por la imagen."""
    sano = _crear(tmp_path / "sano.mp4", "640x480", *X264, "-profile:v", "baseline", "-g", "30", *SIN_SEI)
    r, _roto = _reparar_y_comprobar(sano, tmp_path)
    assert r.estado == PARCIAL, r.detalle
    assert _hashes(r.salida) == _hashes(sano)


def test_sin_sonido_no_se_queja_del_sonido(tmp_path):
    sano = _crear(tmp_path / "sano.mp4", "640x360", *X264, "-bf", "0", "-g", "30", audio=False)
    r, _roto = _reparar_y_comprobar(sano, tmp_path)
    assert r.estado == PARCIAL, r.detalle
    assert "sin sonido" not in r.detalle and "cuadros por segundo" in r.detalle
    assert _hashes(r.salida) == _hashes(sano)


def test_cortado_a_mitad(tmp_path):
    """Grabacion interrumpida a medias (se fue la bateria): sale hasta donde hay datos."""
    sano = _crear(tmp_path / "sano.mp4", "640x360", *X264, "-bf", "0", "-g", "30")
    tam = sano.stat().st_size
    roto = _sin_final(sano, tmp_path / "mitad.mp4", hasta=tam // 2)
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle
    h = _hashes(r.salida)
    assert 30 <= len(h) < 120
    assert h == _hashes(sano)[:len(h)]
    assert not _errores(r.salida)


def test_mov_y_otro_formato_de_salida(tmp_path):
    sano = _crear(tmp_path / "sano.mov", "640x360", *X264, "-bf", "0", "-g", "30")
    roto = _sin_final(sano, tmp_path / "sinfinal.mov")
    r = rv.reparar_video(roto, tmp_path / "out", "MKV")
    assert r.estado == PARCIAL, r.detalle
    assert r.salida.suffix == ".mkv"
    assert _hashes(r.salida) == _hashes(sano)


def test_nunca_sobrescribe(tmp_path):
    sano = _crear(tmp_path / "sano.mp4", "320x240", *X264, "-bf", "0", "-g", "30", dur=2)
    roto = _sin_final(sano, tmp_path / "sinfinal.mp4")
    salida = tmp_path / "out"
    salida.mkdir()
    ocupado = salida / "sinfinal_reparado.mp4"
    ocupado.write_bytes(b"no tocar")
    r = rv.reparar_video(roto, salida)
    assert r.estado == PARCIAL and r.salida.name == "sinfinal_reparado_1.mp4"
    assert ocupado.read_bytes() == b"no tocar"


def test_diagnostico_lo_explica(tmp_path):
    sano = _crear(tmp_path / "sano.mp4", "320x240", *X264, "-bf", "0", dur=2)
    d = rv.diagnosticar_video(_sin_final(sano, tmp_path / "sinfinal.mp4"))
    assert not d.sano and d.reparable
    assert "deducir" in d.sugerencia and "referencia" in d.sugerencia


def test_con_referencia_sigue_siendo_completo(tmp_path):
    """Si hay referencia se usa ella (exacto y con sonido): lo nuevo no estorba."""
    sano = _crear(tmp_path / "sano.mp4", "640x360", *X264, "-bf", "0", "-g", "30")
    ref = _crear(tmp_path / "ref.mp4", "640x360", *X264, "-bf", "0", "-g", "30", dur=2)
    roto = _sin_final(sano, tmp_path / "sinfinal.mp4")
    r = rv.reparar_video(roto, tmp_path / "out", referencia=ref)
    assert r.estado == OK, r.detalle
    assert "deduciendo" not in r.detalle


def test_h265_sin_referencia_pide_referencia(tmp_path):
    if b"libx265" not in subprocess.run([FF, "-hide_banner", "-encoders"], capture_output=True).stdout:
        pytest.skip("este ffmpeg no trae codificador H.265")
    sano = _crear(tmp_path / "sano.mp4", "320x240", "-c:v", "libx265", "-x265-params", "log-level=error",
                  "-tag:v", "hvc1", "-pix_fmt", "yuv420p", dur=2)
    roto = _sin_final(sano, tmp_path / "sinfinal.mp4")
    salida = tmp_path / "out"
    r = rv.reparar_video(roto, salida)
    assert r.estado == FALLO and r.salida is None
    assert "H.265" in r.detalle and "referencia" in r.detalle
    assert not list(salida.iterdir())


def test_cancelar_mientras_deduce(tmp_path):
    sano = _crear(tmp_path / "sano.mp4", "1280x720", *X264, "-bf", "0", "-g", "30", dur=2)
    roto = _sin_final(sano, tmp_path / "sinfinal.mp4")
    cancel = Cancelador()
    vistos = []

    def progreso(f, m):
        vistos.append(m)
        if "Probando ajustes" in m:
            cancel.cancelar()

    salida = tmp_path / "out"
    with pytest.raises(Cancelado):
        rv.reparar_video(roto, salida, progreso=progreso, cancel=cancel)
    assert any("Probando ajustes" in m for m in vistos)
    assert not list(salida.iterdir())


# ------------------------------------------------------------------ sonido sin referencia

def _sonido(ruta: Path) -> tuple[int, int, float] | None:
    """(frecuencia, canales, segundos) del sonido, o None si no tiene."""
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(ruta), "-map", "0:a:0", "-f", "null", "-"],
                       capture_output=True)
    t = r.stderr.decode(errors="replace")
    a = re.search(r"Audio: \w+.*?, (\d+) Hz, (mono|stereo)", t)
    d = re.findall(r"time=(\d+):(\d+):([\d.]+)", t)
    if not a or not d:
        return None
    h, mi, s = d[-1]
    return int(a.group(1)), 1 if a.group(2) == "mono" else 2, int(h) * 3600 + int(mi) * 60 + float(s)


def _nivel(ruta: Path, frecuencia: float) -> float:
    """Cuánto de un tono hay en el sonido (para comprobar que se oye el tono y no ruido)."""
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-i", str(ruta), "-map", "0:a:0", "-af",
                        f"bandpass=f={frecuencia}:width_type=q:w=8,volumedetect", "-f", "null", "-"], capture_output=True)
    m = re.search(r"mean_volume: (-?[\d.]+) dB", r.stderr.decode(errors="replace"))
    return float(m.group(1))


@pytest.mark.parametrize("frecuencia,canales", [(48000, 1), (48000, 2), (44100, 2), (32000, 1)])
def test_sin_referencia_rescata_el_sonido_aac(tmp_path, frecuencia, canales):
    sano = tmp_path / "sano.mp4"
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30",
                        "-f", "lavfi", "-i", f"sine=frequency=1000:sample_rate={frecuencia}", "-t", "6",
                        *X264, *SIN_SEI, "-c:a", "aac", "-ac", str(canales), str(sano)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    res, _ = _reparar_y_comprobar(sano, tmp_path)
    assert res.estado == PARCIAL, res.detalle            # la velocidad se supone: nunca Completo
    assert "sin sonido" not in res.detalle and "El sonido se rescató" in res.detalle, res.detalle
    son = _sonido(res.salida)
    assert son is not None
    assert abs(son[2] - 6) < 0.3, son                   # dura lo que el video: la frecuencia es la buena
    assert son[1] == canales
    assert f"{frecuencia / 1000:g} kHz" in res.detalle
    assert _nivel(res.salida, 1000) > _nivel(res.salida, 3000) + 20   # se oye el tono de 1 kHz, no ruido
    assert len(_hashes(res.salida)) >= 175               # el sonido no se come cuadros de video (180)
    assert not _errores(res.salida)
