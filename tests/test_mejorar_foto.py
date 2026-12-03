"""Mejorar fotos: clásico e IA, con el original intacto y el resultado comprobado."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from recuperador.core import mejorar as mj
from recuperador.core import mejorar_ia
from recuperador.core.mejorar_foto import mejorar_foto
from recuperador.core.tipos import FALLO, OK


def _foto(ruta: Path, tam=(320, 240), girada: bool = False) -> Path:
    im = Image.new("RGB", tam, (90, 120, 160))
    d = ImageDraw.Draw(im)
    for i in range(0, tam[0], 16):
        d.line([(i, 0), (i, tam[1])], fill=(230, 220, 200), width=2)
    d.ellipse([40, 40, 140, 140], fill=(200, 60, 40))
    if girada:
        exif = Image.Exif()
        exif[0x0112] = 6          # la cámara la guardó acostada
        exif[0x010F] = "NIKON"
        im.save(ruta, quality=90, exif=exif.tobytes())
    else:
        im.save(ruta, quality=90)
    return ruta


def _md5(r: Path) -> str:
    return hashlib.md5(r.read_bytes()).hexdigest()


def test_clasica_a_1080p_respeta_original_y_exif(tmp_path):
    orig = _foto(tmp_path / "vieja.jpg", girada=True)
    antes = _md5(orig)
    r = mejorar_foto(orig, tmp_path / "out", mj.OpcionesMejora(resolucion="1080p"))
    assert r.estado == OK, r.detalle
    assert r.salida.name == "vieja_mejorada.jpg" and r.salida.parent == tmp_path / "out"
    with Image.open(r.salida) as im:
        assert im.size == (1080, 1440)                    # girada como la ve la gente
        ex = im.getexif()
        assert ex.get(0x010F) == "NIKON" and ex.get(0x0112) == 1
    assert "1080×1440" in r.detalle and "Comprobado" in r.detalle
    assert _md5(orig) == antes
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["vieja_mejorada.jpg"]   # sin restos


def test_png_sale_png_y_grande_no_se_agranda(tmp_path):
    orig = tmp_path / "escaneo.png"
    Image.new("RGB", (4000, 3000), (10, 20, 30)).save(orig)
    r = mejorar_foto(orig, tmp_path / "out", mj.OpcionesMejora(resolucion="4K"))
    assert r.estado == OK and r.salida.suffix == ".png"
    with Image.open(r.salida) as im:
        assert im.size == (4000, 3000)
    assert "no se agrandó" in r.detalle


@pytest.mark.skipif(bool(mejorar_ia.motivo_no_disponible()), reason="sin modelo u onnxruntime")
def test_ia_agranda_y_no_pisa(tmp_path):
    orig = _foto(tmp_path / "f.jpg", tam=(200, 150))
    r1 = mejorar_foto(orig, tmp_path / "out", mj.OpcionesMejora(resolucion="1080p", metodo="ia"))
    r2 = mejorar_foto(orig, tmp_path / "out", mj.OpcionesMejora(resolucion="1080p", metodo="ia_video"))
    assert r1.estado == OK and r2.estado == OK, (r1.detalle, r2.detalle)
    assert r1.salida != r2.salida                         # la segunda no pisa a la primera
    with Image.open(r1.salida) as im:
        assert im.size == (1440, 1080)
    assert "inteligencia artificial" in r1.detalle


def test_no_es_foto(tmp_path):
    malo = tmp_path / "x.jpg"
    malo.write_bytes(b"no soy una foto" * 10)
    r = mejorar_foto(malo, tmp_path / "out")
    assert r.estado == FALLO and "No se puede abrir" in r.detalle
