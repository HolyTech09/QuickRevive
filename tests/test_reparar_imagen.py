"""Pruebas de reparacion y conversion de fotos.

Cada prueba fabrica una foto con Pillow, la dana de forma controlada y comprueba
el estado, que la salida abre y sus dimensiones.
"""
from __future__ import annotations

import io
import random
import struct
import sys
import zlib
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recuperador.core import reparar_imagen as ri  # noqa: E402
from recuperador.core.reparar_imagen import (  # noqa: E402
    FORMATOS_SALIDA_IMAGEN, convertir_imagen, diagnosticar_imagen, es_imagen, reparar_imagen)
from recuperador.core.tipos import FALLO, OK, PARCIAL  # noqa: E402

W, H = 640, 480


# ---------------------------------------------------------------------------
# Fabricas
# ---------------------------------------------------------------------------
def foto(w: int = W, h: int = H, semilla: int = 7) -> Image.Image:
    """Degradados + ruido (determinista)."""
    vert = Image.linear_gradient("L").resize((w, h))
    horiz = Image.linear_gradient("L").rotate(90).resize((w, h))
    ruido = Image.frombytes("L", (w, h), random.Random(semilla).randbytes(w * h))
    return Image.merge("RGB", (Image.blend(vert, ruido, 0.2), Image.blend(horiz, ruido, 0.2),
                               Image.blend(ImageChops.add(vert, horiz, 2), ruido, 0.3)))


def exif_con_miniatura(mini: bytes, orientacion: int = 6) -> bytes:
    """Bloque EXIF hecho a mano: orientacion + miniatura JPEG en el segundo directorio."""
    def entrada(tag, tipo, valor):
        return struct.pack("<HHI", tag, tipo, 1) + (
            struct.pack("<HH", valor, 0) if tipo == 3 else struct.pack("<I", valor))
    ifd0 = struct.pack("<H", 1) + entrada(0x0112, 3, orientacion) + struct.pack("<I", 26)
    ifd1 = (struct.pack("<H", 3) + entrada(259, 3, 6) + entrada(513, 4, 68)
            + entrada(514, 4, len(mini)) + struct.pack("<I", 0))
    return b"Exif\x00\x00II*\x00" + struct.pack("<I", 8) + ifd0 + ifd1 + mini


def jpg(semilla: int = 7, exif: bool = False, **kw) -> bytes:
    im = foto(semilla=semilla)
    if exif:
        b = io.BytesIO()
        im.resize((160, 120)).save(b, "JPEG", quality=70)
        kw["exif"] = exif_con_miniatura(b.getvalue())
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90, **kw)
    return b.getvalue()


def codificar(fmt: str, im: Image.Image | None = None, **kw) -> bytes:
    b = io.BytesIO()
    (im or foto()).save(b, fmt, **kw)
    return b.getvalue()


@pytest.fixture(scope="module")
def J():
    """Variantes de JPEG sanos, generados una sola vez."""
    return {
        "simple": jpg(),
        "exif": jpg(exif=True),
        "rst": jpg(restart_marker_rows=1),
        "rst_exif": jpg(exif=True, restart_marker_rows=1),
        "prog": jpg(progressive=True),
        "optim": jpg(optimize=True),
        "otra": jpg(semilla=99),
        "otra_rst": jpg(semilla=99, restart_marker_rows=1),
    }


def escribir(tmp_path: Path, nombre: str, datos: bytes) -> Path:
    p = tmp_path / "origen" / nombre
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(datos)
    return p


def abre(ruta: Path) -> Image.Image:
    """Abre en modo estricto (sin tolerar truncados) y decodifica entero."""
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False
    im = Image.open(ruta)
    im.load()
    return im


def comprobar(res, estado, tam=(W, H), tipo="JPG"):
    assert res.estado == estado, res.detalle
    assert res.salida is not None and res.salida.is_file()
    assert res.tipo == tipo
    assert res.tam == res.salida.stat().st_size > 0
    assert res.detalle
    im = abre(res.salida)
    assert im.size == tam
    return im


def iguales(a: Image.Image, b: Image.Image) -> bool:
    return ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None


def sos(d: bytes) -> tuple[int, int]:
    j = ri._parsear_jpeg(d)
    assert j.sos > 0
    return j.sos, j.ini_datos


# ---------------------------------------------------------------------------
# Archivo sano / extension / basura (tecnica 1)
# ---------------------------------------------------------------------------
def test_formatos_de_salida():
    assert FORMATOS_SALIDA_IMAGEN == ["JPG", "PNG", "TIFF", "WEBP", "BMP"]


def test_sano_se_copia_sin_recomprimir(tmp_path, J):
    src = escribir(tmp_path, "a.jpg", J["exif"])
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, OK)
    assert res.salida.read_bytes() == J["exif"]
    assert src.read_bytes() == J["exif"]
    assert res.origen == str(src)


def test_nunca_sobrescribe(tmp_path, J):
    src = escribir(tmp_path, "a.jpg", J["simple"])
    r1 = reparar_imagen(src, tmp_path / "out")
    r2 = reparar_imagen(src, tmp_path / "out")
    r3 = reparar_imagen(src, src.parent)          # misma carpeta que el origen
    assert len({r1.salida, r2.salida, r3.salida, src}) == 4
    assert src.read_bytes() == J["simple"]


def test_extension_equivocada(tmp_path):
    datos = codificar("PNG")
    src = escribir(tmp_path, "foto.jpg", datos)
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, OK, tipo="PNG")
    assert res.salida.suffix == ".png"
    assert res.salida.read_bytes() == datos


def test_basura_al_inicio(tmp_path, J):
    basura = random.Random(1).randbytes(5000)
    src = escribir(tmp_path, "a.jpg", basura + J["exif"])
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, OK)
    assert res.salida.read_bytes() == J["exif"]      # recorte exacto, sin recomprimir


def test_basura_al_inicio_y_al_final(tmp_path, J):
    datos = bytes(700) + b"hola" * 50 + J["simple"] + random.Random(2).randbytes(3000)
    src = escribir(tmp_path, "a.dat", datos)
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, OK)
    assert iguales(im, Image.open(io.BytesIO(J["simple"])))


# ---------------------------------------------------------------------------
# JPEG truncado (tecnica 2)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("variante", ["simple", "rst", "exif"])
def test_jpeg_truncado(tmp_path, J, variante):
    d = J[variante]
    ini = sos(d)[1]
    src = escribir(tmp_path, "t.jpg", d[: ini + (len(d) - ini) // 2])
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL)
    assert "se recuperó el" in res.detalle and "%" in res.detalle
    pct = int(res.detalle.split("se recuperó el ")[1].split("%")[0])
    assert 30 <= pct <= 70
    # la parte de arriba es la foto de verdad
    original = Image.open(io.BytesIO(d)).convert("RGB")
    arriba = (0, 0, W, H // 4)
    dif = ImageChops.difference(im.convert("RGB").crop(arriba), original.crop(arriba))
    assert max(mx for _, mx in dif.getextrema()) < 40
    if variante == "exif":
        assert im.getexif().get(0x0112) == 6         # conserva la orientacion


def test_jpeg_progresivo_truncado(tmp_path, J):
    d = J["prog"]
    src = escribir(tmp_path, "p.jpg", d[: len(d) * 2 // 3])
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, PARCIAL)


# ---------------------------------------------------------------------------
# Cabecera danada (tecnica 3)
# ---------------------------------------------------------------------------
def test_solo_el_comienzo_roto_usa_piezas_propias(tmp_path, J):
    d = J["simple"]
    src = escribir(tmp_path, "c.jpg", bytes(20) + d[20:])     # SOI y JFIF a cero
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, OK)
    assert iguales(im, Image.open(io.BytesIO(d)))


def test_comienzo_roto_con_miniatura_dentro_no_se_confunde(tmp_path, J):
    d = J["exif"]
    src = escribir(tmp_path, "c.jpg", bytes(40) + d[40:])     # la miniatura EXIF sigue entera
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, OK)                                   # la foto grande, no la miniatura
    assert iguales(im, Image.open(io.BytesIO(d)))
    assert diagnosticar_imagen(src).tipo_real == "JPG"


def test_cabecera_a_ceros_con_referencia(tmp_path, J):
    d = J["simple"]
    p_sos, _ = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(p_sos) + d[p_sos:])
    ref = escribir(tmp_path, "ref.jpg", J["otra"])
    res = reparar_imagen(src, tmp_path / "out", referencia=ref)
    im = comprobar(res, OK)
    assert "referencia" in res.detalle
    assert iguales(im, Image.open(io.BytesIO(d)))       # identica a la original
    assert ref.read_bytes() == J["otra"]


def test_cabecera_a_ceros_con_rst_y_referencia(tmp_path, J):
    d = J["rst"]
    p_sos, _ = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(p_sos) + d[p_sos:])
    ref = escribir(tmp_path, "ref.jpg", J["otra_rst"])
    res = reparar_imagen(src, tmp_path / "out", referencia=ref)
    im = comprobar(res, OK)
    assert iguales(im, Image.open(io.BytesIO(d)))


def test_cabecera_a_ceros_sin_referencia_tablas_estandar(tmp_path, J):
    d = J["simple"]
    p_sos, _ = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(p_sos) + d[p_sos:])
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL)                     # dimensiones deducidas: 640x480
    assert "genéricos" in res.detalle
    # con tablas estandar (las que usa Pillow) el contenido sale igual
    assert iguales(im, Image.open(io.BytesIO(d)))


def test_cabecera_a_ceros_con_rst_sin_referencia(tmp_path, J):
    d = J["rst"]
    p_sos, _ = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(p_sos) + d[p_sos:])
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, PARCIAL)


def test_cabecera_y_comienzo_de_datos_perdidos_con_rst(tmp_path, J):
    d = J["rst"]
    _, ini = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(ini + 12000) + d[ini + 12000:])
    ref = escribir(tmp_path, "ref.jpg", J["otra_rst"])
    res = reparar_imagen(src, tmp_path / "out", referencia=ref)
    im = comprobar(res, PARCIAL)
    original = Image.open(io.BytesIO(d)).convert("RGB")
    abajo = (0, H // 2, W, H)                        # la mitad de abajo queda en su sitio
    dif = ImageChops.difference(im.convert("RGB").crop(abajo), original.crop(abajo))
    assert max(mx for _, mx in dif.getextrema()) < 40      # recodificada: casi identica


def test_cabecera_rota_sin_referencia_falla_y_la_pide(tmp_path, J):
    d = J["optim"]                                    # tablas propias, no las estandar
    p_sos, _ = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(p_sos) + d[p_sos:])
    res = reparar_imagen(src, tmp_path / "out")
    assert res.estado in (FALLO, PARCIAL)
    if res.estado == FALLO:
        assert res.salida is None and "referencia" in res.detalle
        assert not list((tmp_path / "out").glob("*"))
    # y con referencia de la misma "camara" si sale
    ref = escribir(tmp_path, "ref.jpg", d)
    res = reparar_imagen(src, tmp_path / "out2", referencia=ref)
    comprobar(res, OK)


def test_sin_cabecera_ni_inicio_ni_rst_es_fallo(tmp_path, J):
    d = J["simple"]
    _, ini = sos(d)
    src = escribir(tmp_path, "c.jpg", bytes(ini + 2000) + d[ini + 2000:])
    res = reparar_imagen(src, tmp_path / "out")
    assert res.estado == FALLO and res.salida is None and res.detalle


# ---------------------------------------------------------------------------
# Corrupcion a mitad del escaneo (tecnica 4)
# ---------------------------------------------------------------------------
def test_ceros_a_mitad_con_rst_resincroniza(tmp_path, J):
    d = bytearray(J["rst"])
    m = len(d) // 2
    d[m: m + 9000] = bytes(9000)                      # se pierden varios RST
    src = escribir(tmp_path, "m.jpg", bytes(d))
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL)
    pct = int(res.detalle.split("se recuperó el ")[1].split("%")[0])
    assert 70 <= pct <= 99
    original = Image.open(io.BytesIO(J["rst"])).convert("RGB")
    for caja in ((0, 0, W, H // 4), (0, H * 3 // 4, W, H)):   # arriba y abajo siguen en su sitio
        dif = ImageChops.difference(im.convert("RGB").crop(caja), original.crop(caja))
        assert max(mx for _, mx in dif.getextrema()) < 40


def test_marcador_invalido_a_mitad_con_rst(tmp_path, J):
    d = bytearray(J["rst"])
    m = len(d) // 2
    d[m: m + 2] = b"\xff\xc4"
    src = escribir(tmp_path, "m.jpg", bytes(d))
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL)
    original = Image.open(io.BytesIO(J["rst"])).convert("RGB")
    caja = (0, H * 3 // 4, W, H)
    dif = ImageChops.difference(im.convert("RGB").crop(caja), original.crop(caja))
    assert max(mx for _, mx in dif.getextrema()) < 40


def test_rst_fuera_de_secuencia(tmp_path, J):
    d = bytearray(J["rst"])
    marcas = [m.start() for m in ri._RE_RST.finditer(bytes(d), sos(bytes(d))[1])]
    a, b = marcas[10], marcas[13]
    del d[a:b]                                         # desaparecen 3 tramos enteros
    src = escribir(tmp_path, "m.jpg", bytes(d))
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL)
    original = Image.open(io.BytesIO(J["rst"])).convert("RGB")
    caja = (0, H * 3 // 4, W, H)
    dif = ImageChops.difference(im.convert("RGB").crop(caja), original.crop(caja))
    assert max(mx for _, mx in dif.getextrema()) < 40


@pytest.mark.parametrize("variante", ["simple", "rst"])
def test_bytes_volteados_a_mitad(tmp_path, J, variante):
    # Ojo: un JPEG no lleva sumas de control. Si los bytes alterados siguen formando un
    # flujo valido, ningun decodificador lo nota. Aqui el dano toca un marcador RST o
    # rompe el flujo, que es lo que si se puede detectar.
    d = bytearray(J[variante])
    m = len(d) // 2
    if variante == "rst":
        m = ri._RE_RST.search(bytes(d), m).start() - 20
    for i in range(m, m + 40):
        d[i] ^= 0x5A
    src = escribir(tmp_path, "v.jpg", bytes(d))
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, PARCIAL)                            # nunca OK con datos alterados
    assert not diagnosticar_imagen(src).sano


# ---------------------------------------------------------------------------
# Vista previa embebida (tecnica 5)
# ---------------------------------------------------------------------------
def test_solo_vista_previa_exif(tmp_path, J):
    d = J["exif"]
    _, ini = sos(d)
    src = escribir(tmp_path, "v.jpg", d[: ini + 40])       # casi nada de la foto grande
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL, tam=(160, 120))
    assert "vista previa de 160x120" in res.detalle
    assert im.getexif().get(0x0112) == 6               # hereda la orientacion de la foto


def raw_falso(vista: bytes) -> bytes:
    """Archivo con estructura TIFF de camara y un JPEG de vista previa dentro."""
    marca = b"NIKON CORPORATION\x00"
    ifd0 = (struct.pack("<H", 2) + struct.pack("<HHII", 271, 2, len(marca), 60)
            + struct.pack("<HHII", 330, 4, 1, 38) + struct.pack("<I", 0))
    sub = struct.pack("<H", 1) + struct.pack("<HHII", 254, 4, 1, 0) + struct.pack("<I", 0)
    cab = b"II*\x00" + struct.pack("<I", 8) + ifd0 + sub
    assert len(cab) == 56
    return cab + bytes(4) + marca + vista + random.Random(5).randbytes(20000)


def test_raw_convertir_da_la_vista_previa(tmp_path):
    vista = codificar("JPEG", foto(320, 240), quality=85)
    src = escribir(tmp_path, "DSC_0001.NEF", raw_falso(vista))
    assert es_imagen(src)
    res = convertir_imagen(src, tmp_path / "out", "JPG")
    comprobar(res, PARCIAL, tam=(320, 240))
    assert "vista previa" in res.detalle
    res = reparar_imagen(src, tmp_path / "out")            # sin conversion: copia tal cual
    assert res.estado == OK and res.tipo == "NEF"
    assert res.salida.read_bytes() == src.read_bytes()


def test_raw_danado_rescata_vista_previa(tmp_path):
    vista = codificar("JPEG", foto(320, 240), quality=85)
    datos = raw_falso(vista)
    src = escribir(tmp_path, "x.nef", bytes(40) + datos[40:])   # directorio destruido
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, PARCIAL, tam=(320, 240))
    assert "Solo se pudo rescatar la vista previa de 320x240" in res.detalle


# ---------------------------------------------------------------------------
# PNG (tecnica 6)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def png():
    return codificar("PNG")


def trozos_png(d: bytes):
    p = 8
    while p < len(d):
        n = struct.unpack_from(">I", d, p)[0]
        yield p, d[p + 4: p + 8], n
        p += 12 + n


def test_png_crc_roto(tmp_path, png):
    d = bytearray(png)
    for p, t, n in trozos_png(png):
        if t in (b"IHDR", b"IDAT"):
            d[p + 8 + n] ^= 0xFF                     # estropear el CRC, no los datos
    src = escribir(tmp_path, "c.png", bytes(d))
    with pytest.raises(Exception):
        abre(src)
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, OK, tipo="PNG")
    assert iguales(im, Image.open(io.BytesIO(png)))
    diag = diagnosticar_imagen(src)
    assert not diag.sano and diag.reparable and diag.tipo_real == "PNG"


def test_png_firma_rota(tmp_path, png):
    src = escribir(tmp_path, "f.png", bytes(8) + png[8:])
    assert es_imagen(src)
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, OK, tipo="PNG")
    assert iguales(im, Image.open(io.BytesIO(png)))


def test_png_sin_iend(tmp_path, png):
    src = escribir(tmp_path, "s.png", png[:-12])
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, OK, tipo="PNG")
    assert iguales(im, Image.open(io.BytesIO(png)))


def test_png_truncado_salva_filas(tmp_path, png):
    src = escribir(tmp_path, "t.png", png[: len(png) // 2])
    res = reparar_imagen(src, tmp_path / "out")
    im = comprobar(res, PARCIAL, tipo="PNG")
    pct = int(res.detalle.split("se recuperó el ")[1].split("%")[0])
    assert 30 <= pct <= 70
    original = Image.open(io.BytesIO(png))
    caja = (0, 0, W, H * pct // 100 - 8)
    assert iguales(im.crop(caja), original.crop(caja))


def test_png_datos_alterados(tmp_path, png):
    d = bytearray(png)
    m = len(d) * 2 // 3
    for i in range(m, m + 64):
        d[i] ^= 0xA5
    src = escribir(tmp_path, "a.png", bytes(d))
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, PARCIAL, tipo="PNG")


def test_png_con_basura_delante(tmp_path, png):
    src = escribir(tmp_path, "b.bin", b"\x01\x02\x03" * 400 + png)
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, OK, tipo="PNG")
    assert res.salida.read_bytes() == png


# ---------------------------------------------------------------------------
# GIF / BMP / TIFF / WEBP (tecnica 7)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fmt,tipo", [("GIF", "GIF"), ("BMP", "BMP"), ("TIFF", "TIFF"),
                                      ("WEBP", "WEBP")])
def test_otros_formatos_sanos(tmp_path, fmt, tipo):
    datos = codificar(fmt)
    src = escribir(tmp_path, "x.bin", datos)
    assert es_imagen(src)
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, OK, tipo=tipo)
    assert res.salida.read_bytes() == datos
    assert res.salida.suffix == ri._EXT[tipo]


@pytest.mark.parametrize("fmt", ["BMP", "GIF", "TIFF"])
def test_otros_formatos_truncados(tmp_path, fmt):
    datos = codificar(fmt)
    src = escribir(tmp_path, "x." + fmt.lower(), datos[: len(datos) * 3 // 5])
    res = reparar_imagen(src, tmp_path / "out")
    comprobar(res, PARCIAL, tipo=fmt)
    assert "%" in res.detalle


def test_webp_truncado_no_inventa_exito(tmp_path):
    datos = codificar("WEBP")
    src = escribir(tmp_path, "x.webp", datos[: len(datos) // 2])
    res = reparar_imagen(src, tmp_path / "out")
    assert res.estado in (PARCIAL, FALLO)
    if res.estado == FALLO:
        assert res.salida is None


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("fmt", FORMATOS_SALIDA_IMAGEN)
def test_convertir_desde_jpg(tmp_path, J, fmt):
    src = escribir(tmp_path, "foto.jpg", J["exif"])
    res = convertir_imagen(src, tmp_path / "out", fmt)
    if fmt == "BMP":                                   # BMP no guarda orientacion: se gira
        im = comprobar(res, OK, tam=(H, W), tipo=fmt)
    elif fmt == "TIFF":                                # Pillow aplica la orientacion al abrir
        im = comprobar(res, OK, tam=(H, W), tipo=fmt)
    else:
        im = comprobar(res, OK, tipo=fmt)
        assert im.getexif().get(0x0112) == 6
    assert im.format == ri._PIL[fmt]
    assert res.salida.suffix == ri._EXT[fmt]


def test_convertir_png_con_transparencia_a_jpg(tmp_path):
    im = foto().convert("RGBA")
    im.putalpha(Image.linear_gradient("L").resize((W, H)))
    src = escribir(tmp_path, "t.png", codificar("PNG", im))
    res = convertir_imagen(src, tmp_path / "out", "jpeg")      # alias y minusculas
    comprobar(res, OK)


def test_convertir_truncado_es_parcial(tmp_path, J):
    d = J["simple"]
    src = escribir(tmp_path, "t.jpg", d[: len(d) // 2])
    res = convertir_imagen(src, tmp_path / "out", "PNG")
    comprobar(res, PARCIAL, tipo="PNG")


def test_formato_no_admitido(tmp_path, J):
    src = escribir(tmp_path, "a.jpg", J["simple"])
    res = reparar_imagen(src, tmp_path / "out", formato_salida="XYZ")
    assert res.estado == FALLO and res.salida is None
    assert not (tmp_path / "out").exists()


# ---------------------------------------------------------------------------
# es_imagen / diagnostico / casos sin remedio
# ---------------------------------------------------------------------------
def test_es_imagen_por_contenido(tmp_path, J):
    assert es_imagen(escribir(tmp_path, "sin_extension", J["simple"]))
    assert es_imagen(escribir(tmp_path, "foto.txt", codificar("PNG")))
    assert es_imagen(escribir(tmp_path, "cortada.dat", J["simple"][:3000]))
    p_sos, _ = sos(J["simple"])
    assert es_imagen(escribir(tmp_path, "sincab.dat", bytes(p_sos) + J["simple"][p_sos:]))
    assert not es_imagen(escribir(tmp_path, "texto.jpg", b"esto no es una foto\n" * 500))
    assert not es_imagen(escribir(tmp_path, "ruido.jpg", random.Random(3).randbytes(200000)))
    assert not es_imagen(escribir(tmp_path, "ceros.jpg", bytes(50000)))
    avi = b"RIFF" + struct.pack("<I", 100000) + b"AVI LIST" + bytes(200) + J["simple"]
    assert not es_imagen(escribir(tmp_path, "video.jpg", avi))
    mp4 = bytes(4) + b"ftypisom" + bytes(100) + J["simple"]
    assert not es_imagen(escribir(tmp_path, "video2.jpg", mp4))
    assert not es_imagen(tmp_path / "no_existe.jpg")


def test_diagnostico(tmp_path, J):
    d = diagnosticar_imagen(escribir(tmp_path, "sana.jpg", J["rst_exif"]))
    assert d.sano and d.tipo_real == "JPG" and d.problemas == [] and not d.reparable

    d = diagnosticar_imagen(escribir(tmp_path, "nombre.png", J["simple"]))
    assert d.sano and d.tipo_real == "JPG" and d.problemas and d.reparable

    d = diagnosticar_imagen(escribir(tmp_path, "cortada.jpg", J["simple"][:60000]))
    assert not d.sano and d.reparable and d.problemas and "%" in d.sugerencia

    p_sos, _ = sos(J["optim"])
    d = diagnosticar_imagen(escribir(tmp_path, "sincab.jpg", bytes(p_sos) + J["optim"][p_sos:]))
    assert not d.sano and d.tipo_real == "JPG" and "referencia" in d.sugerencia

    d = diagnosticar_imagen(escribir(tmp_path, "nada.jpg", b"abc" * 1000))
    assert not d.sano and not d.reparable and d.tipo_real == "DESCONOCIDO" and d.problemas

    d = diagnosticar_imagen(tmp_path / "no_existe.jpg")
    assert not d.sano and not d.reparable
    assert not list((tmp_path / "origen").glob("*_1*"))      # diagnosticar no escribe nada


@pytest.mark.parametrize("datos", [b"", bytes(4096), b"hola mundo " * 300,
                                   random.Random(4).randbytes(50000)])
def test_no_es_foto_es_fallo(tmp_path, datos):
    src = escribir(tmp_path, "x.jpg", datos)
    res = reparar_imagen(src, tmp_path / "out")
    assert res.estado == FALLO and res.salida is None and res.detalle and res.tam == 0
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


def test_archivo_inexistente(tmp_path):
    res = reparar_imagen(tmp_path / "nada.jpg", tmp_path / "out")
    assert res.estado == FALLO and res.salida is None


def test_no_cambia_la_bandera_global_de_pillow(tmp_path, J):
    src = escribir(tmp_path, "t.jpg", J["simple"][:50000])
    reparar_imagen(src, tmp_path / "out")
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


def test_crc_helper_coincide_con_zlib():
    t = ri._trozo_png(b"IEND", b"")
    assert t == b"\x00\x00\x00\x00IEND" + struct.pack(">I", zlib.crc32(b"IEND"))
