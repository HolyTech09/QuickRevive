"""Pruebas de los hallazgos de la revision adversarial (motores).

Cada prueba reproduce el escenario que reporto un revisor y falla sin su arreglo.
Todo es sintetico y pequeno; nada toca discos reales.
"""
from __future__ import annotations

import errno
import os
import io
import random
import struct
import subprocess
import sys
import time
import tracemalloc
import zlib
from pathlib import Path

import pytest
from PIL import Image

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from recuperador.core import (convertir, diagnostico, discos, firmas, recuperacion,  # noqa: E402
                              reparar_imagen, reparar_video, seguridad, sistema_archivos)
from recuperador.core.firmas import medir  # noqa: E402
from recuperador.core.recuperacion import recuperar  # noqa: E402
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelado, Cancelador, Disco  # noqa: E402
from test_recuperacion import (ImagenFat, _con_mbr, _ffmpeg, guardar, hacer_avi_falso,  # noqa: E402
                               hacer_jpeg, hacer_png, por_nombre)


def crudo_con(*archivos: bytes, cola: int = 64 * 512) -> tuple[bytes, list[int]]:
    """Imagen sin sistema de archivos: cada archivo empieza en un sector. Devuelve (imagen, posiciones)."""
    b = bytearray(random.Random(5).randbytes(1024) + bytes(3072))
    posiciones = []
    for a in archivos:
        posiciones.append(len(b))
        b += a
        b += bytes(-len(b) % 512) + bytes(8 * 512)
    return bytes(b) + bytes(cola), posiciones


def video_real(carpeta: Path, nombre: str, segundos: int, *opciones: str) -> bytes:
    exe = _ffmpeg()
    if exe is None:
        pytest.skip("no hay ffmpeg")
    ruta = carpeta / nombre
    r = subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={segundos}:s=160x120:r=10",
                        *opciones, str(ruta)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("ffmpeg no pudo crear el video de prueba")
    return ruta.read_bytes()


# --------------------------------------------------------------------------
# Fotos: "solo es OK lo que se valido"
# --------------------------------------------------------------------------

def test_foto_con_sectores_a_cero_en_medio_no_es_ok(tmp_path):
    """Un sector ilegible relleno con ceros dentro de la foto: Pillow no protesta, pero no esta completa."""
    foto = hacer_jpeg(11, 640, 480)
    assert len(foto) > 100_000
    medio = (len(foto) // 2) // 512 * 512
    rota = foto[:medio] + bytes(4096) + foto[medio + 4096:]
    media = foto[: len(foto) // 4] + bytes(len(foto) // 2) + foto[len(foto) // 4 + len(foto) // 2:]
    assert len(rota) == len(media) == len(foto)
    imagen, _ = crudo_con(foto, rota, media)
    res = recuperar(guardar(tmp_path, imagen), tmp_path / "sal")
    assert [r.tipo for r in res] == ["JPG", "JPG", "JPG"]
    assert res[0].estado == OK and res[0].salida.read_bytes() == foto
    for r in res[1:]:
        assert r.estado == PARCIAL, r.detalle
        assert "Foto completa" not in r.detalle and "dañad" in r.detalle
        assert r.salida is not None and r.salida.exists()      # se guarda igual, pero sin decir que esta bien


def test_foto_cortada_seguida_de_ceros_no_es_ok_ni_se_lleva_la_tarjeta(tmp_path):
    """Camara apagada a media escritura: foto al 60 % y el resto de la tarjeta vacio."""
    foto = hacer_jpeg(12, 640, 480)
    cortada = foto[: len(foto) * 6 // 10]
    for relleno in (b"\x00", b"\xff"):
        # con sistema de archivos
        v = ImagenFat("FAT32", 20000, spc=2)
        v.archivo("DSCN0001.JPG", hacer_jpeg(13))
        v.archivo("DSCN0002.JPG", cortada)
        datos = bytearray(v.bytes())
        vol = sistema_archivos.abrir_volumen(bytes(datos))
        if relleno != b"\x00":
            fin = vol.offset(v.libre)
            datos[fin:] = relleno * (len(datos) - fin)
        sal = tmp_path / f"fat_{relleno.hex()}"
        d = por_nombre(recuperar(guardar(tmp_path, bytes(datos), f"f{relleno.hex()}.img"), sal))
        r = d["DSCN0002.JPG"]
        assert r.estado == PARCIAL, r.detalle
        assert "Foto completa" not in r.detalle
        assert r.tam <= len(cortada) + 2 * 1024, f"se guardaron {r.tam} bytes de una foto de {len(cortada)}"
        assert r.salida.read_bytes()[: len(cortada)] == cortada
        assert d["DSCN0001.JPG"].estado == OK
        # sin sistema de archivos: foto cortada + 3 MB de espacio libre
        crudo = bytes(4096) + cortada + relleno * (3 << 20)
        sal = tmp_path / f"crudo_{relleno.hex()}"
        res = recuperar(guardar(tmp_path, crudo, f"c{relleno.hex()}.img"), sal)
        assert len(res) == 1 and res[0].estado == PARCIAL, [(x.estado, x.detalle) for x in res]
        assert res[0].tam <= len(cortada) + 1024, res[0].tam


def test_sectores_malos_de_la_copia_impiden_el_ok(tmp_path):
    """Lo que crear_imagen no pudo leer (y relleno con ceros) se cruza con cada archivo."""
    a, b = hacer_png(21, 200, 150), hacer_png(22, 200, 150)
    imagen, (pa, pb) = crudo_con(a, b)
    ruta = guardar(tmp_path, imagen)
    # sin lista de sectores malos: los dos estan bien
    assert [r.estado for r in recuperar(ruta, tmp_path / "s0")] == [OK, OK]
    # un sector ilegible en mitad del segundo (el contenido de la imagen es el mismo)
    malo = (pb + len(b) // 2) // 512
    informe = {}
    res = recuperar(ruta, tmp_path / "s1", sectores_malos=[malo], informe=informe)
    assert [r.estado for r in res] == [OK, PARCIAL]
    assert "no se pudo leer" in res[1].detalle and res[1].salida.exists()
    assert informe["en_zonas_ilegibles"] == 1
    # y tambien leyendo el registro que deja crear_imagen junto a la imagen
    (tmp_path / "tarjeta.img.log").write_text(
        f"origen=x bytes={len(imagen)} sectores_malos=3\n{pa // 512}-{pa // 512 + 1}\n{malo}", encoding="utf-8")
    res = recuperar(ruta, tmp_path / "s2")
    assert [r.estado for r in res] == [PARCIAL, PARCIAL]


def test_tiff_entero_que_pillow_no_sabe_abrir_se_guarda(tmp_path):
    """RAW propietario detectado como TIFF: integro, pero Pillow no lo decodifica. No se borra."""
    datos = random.Random(31).randbytes(6000)
    etiquetas = [(0x0100, 3, 1, 64), (0x0101, 3, 1, 48), (0x0102, 3, 1, 8), (0x0103, 3, 1, 65535),
                 (0x0106, 3, 1, 1), (0x0111, 4, 1, 8 + 2 + 8 * 12 + 4), (0x0115, 3, 1, 1),
                 (0x0117, 4, 1, len(datos))]
    tiff = b"II*\x00" + struct.pack("<I", 8) + struct.pack("<H", len(etiquetas))
    tiff += b"".join(struct.pack("<HHII", *e) for e in etiquetas) + struct.pack("<I", 0) + datos
    assert medir("TIFF", tiff).fiable and medir("TIFF", tiff).tam == len(tiff)
    with pytest.raises(Exception):
        Image.open(io.BytesIO(tiff)).load()
    imagen, _ = crudo_con(tiff)
    res = recuperar(guardar(tmp_path, imagen), tmp_path / "sal")
    assert len(res) == 1 and res[0].tipo == "TIFF"
    assert res[0].estado == PARCIAL, res[0].detalle           # no validado -> nunca OK; integro -> nunca FALLO
    assert res[0].salida is not None and res[0].salida.read_bytes() == tiff
    assert "dañada" not in res[0].detalle


def test_foto_partida_con_hueco_de_ceros_usa_el_indice(tmp_path):
    """Dos trozos separados por espacio a ceros: la lectura seguida 'abre', pero lleva ceros dentro."""
    v = ImagenFat("FAT32", 6000)
    foto = hacer_jpeg(41, 640, 480)
    n = -(-len(foto) // 512)
    mitad = n // 2
    primeros = list(range(10, 10 + mitad))
    resto = list(range(10 + mitad + 48, 10 + mitad + 48 + n - mitad))     # 48 clusters libres (ceros) en medio
    v.archivo("PARTIDA.JPG", foto, clusters=primeros + resto)
    res = recuperar(guardar(tmp_path, v.bytes()), tmp_path / "sal")
    d = por_nombre(res)
    assert set(d) == {"PARTIDA.JPG"}, [(r.tipo, r.origen, r.estado) for r in res]
    r = d["PARTIDA.JPG"]
    assert r.salida.read_bytes() == foto, "se guardo la lectura seguida, con el hueco dentro"
    assert r.estado == OK and "trozos" in r.detalle and r.tam == len(foto)


# --------------------------------------------------------------------------
# Videos
# --------------------------------------------------------------------------

def test_video_con_el_centro_destruido_no_es_ok(tmp_path):
    """Antes bastaba con que se reprodujeran los 3 primeros y los 3 ultimos segundos."""
    avi = video_real(tmp_path, "v.avi", 12, "-c:v", "mjpeg", "-q:v", "3")
    mp4 = video_real(tmp_path, "v.mp4", 12, "-c:v", "libx264", "-g", "5", "-pix_fmt", "yuv420p")

    def machacar(b: bytes) -> bytes:
        a, z = len(b) * 4 // 10, len(b) * 6 // 10
        return b[:a] + bytes(z - a) + b[z:]

    imagen, _ = crudo_con(avi, mp4, machacar(avi), machacar(mp4))
    res = recuperar(guardar(tmp_path, imagen), tmp_path / "sal")
    assert [r.tipo for r in res] == ["AVI", "MP4", "AVI", "MP4"], [(r.tipo, r.origen) for r in res]
    assert res[0].estado == OK and res[1].estado == OK, [(r.estado, r.detalle) for r in res[:2]]
    for r in res[2:]:
        assert r.estado == PARCIAL, (r.tipo, r.detalle)
        assert "completo" not in r.detalle
        assert r.salida is not None and r.salida.exists()


def test_avi_sin_cerrar_se_guarda_entero_y_sin_fotos_falsas(tmp_path):
    """Grabacion no finalizada (tamano RIFF a 0) con un cuadro alineado a sector."""
    dentro = hacer_jpeg(60, 80, 60)
    avi = hacer_avi_falso(dentro, cluster=512, con_avix=False)
    sin_tam = avi[:4] + bytes(4) + avi[8:]
    grande = avi[:4] + struct.pack("<I", 50_000_000) + avi[8:]      # dice ocupar mas de lo que hay
    for nombre, roto in (("sin_tam", sin_tam), ("grande", grande)):
        med = medir("AVI", roto + bytes(4096))
        assert not med.fiable and med.recorrido == len(avi) and med.tam == len(avi), (nombre, med)
        foto = hacer_jpeg(61)
        imagen, _ = crudo_con(roto, foto)
        res = recuperar(guardar(tmp_path, imagen, nombre + ".img"), tmp_path / nombre)
        assert [r.tipo for r in res] == ["AVI", "JPG"], (nombre, [(r.tipo, r.origen) for r in res])
        assert res[0].estado == PARCIAL and res[0].tam == len(avi), (nombre, res[0].tam, len(avi))
        assert res[0].salida.read_bytes() == roto
        assert res[1].salida.read_bytes() == foto            # la unica foto es la de verdad


def test_dos_mp4_pegados_no_se_funden():
    def atomo(tipo: bytes, cuerpo: bytes) -> bytes:
        return struct.pack(">I", 8 + len(cuerpo)) + tipo + cuerpo

    ftyp = atomo(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41")
    moov = atomo(b"moov", atomo(b"mvhd", bytes(100)))
    uno = ftyp + atomo(b"mdat", bytes(4096 - len(ftyp) - len(moov) - 8)) + moov
    dos = ftyp + atomo(b"mdat", bytes(3000 - len(ftyp) - len(moov) - 8)) + moov
    assert len(uno) == 4096 and len(dos) == 3000
    med = medir("MP4", uno + dos)
    assert med.fiable and med.tam == 4096
    # moov al principio (faststart) seguido de otro archivo igual
    rapido = ftyp + moov + atomo(b"mdat", bytes(1000))
    assert medir("MP4", rapido + rapido).tam == len(rapido)


def test_duraciones_en_lenguaje_llano(tmp_path):
    assert reparar_video._dur(3) == "3 segundos"
    assert reparar_video._dur(1) == "1 segundo"
    assert reparar_video._dur(125) == "2 min 05 s"
    avi = tmp_path / "corto.avi"
    video_real(tmp_path, "corto.avi", 3, "-c:v", "mjpeg")
    r = reparar_video.convertir_video(avi, tmp_path / "sal", "MP4")
    assert r.estado == OK, r.detalle
    assert "3 segundos" in r.detalle and "0:03 minutos" not in r.detalle


def test_diagnostico_de_video_se_puede_cancelar_y_avisa_del_avance(tmp_path):
    video_real(tmp_path, "sano.avi", 4, "-c:v", "mjpeg")
    avances = []
    d = diagnostico.diagnosticar(tmp_path / "sano.avi", progreso=lambda f, m: avances.append(f))
    assert d.sano and avances and 0 < max(avances) <= 1.0
    cancel = Cancelador()
    cancel.cancelar()
    with pytest.raises(Cancelado):
        diagnostico.diagnosticar(tmp_path / "sano.avi", cancel=cancel)
    assert diagnostico.diagnosticar(tmp_path / "sano.avi").sano        # el contrato minimo sigue valiendo


def test_referencia_cortada_o_danada_no_tumba_la_reparacion(tmp_path):
    exe = _ffmpeg()
    if exe is None:
        pytest.skip("no hay ffmpeg")
    ref = tmp_path / "ref.mp4"
    r = subprocess.run([exe, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=6:s=160x120:r=10",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(ref)],
                       capture_output=True)
    if r.returncode != 0:
        pytest.skip("ffmpeg no pudo crear la referencia")
    datos = ref.read_bytes()
    assert datos.find(b"moov") < datos.find(b"mdat")
    cortada = tmp_path / "cortada.mp4"
    cortada.write_bytes(datos[: len(datos) // 2])           # indice entero, la mitad de los datos fuera
    try:
        reparar_video._leer_referencia(cortada)
    except reparar_video._NoSirve as e:
        assert "referencia" in str(e)
    # indice con bytes alterados: solo se admite el aviso llano, nunca un error tecnico
    ini, fin = datos.find(b"moov") - 4, datos.find(b"mdat") - 4
    rnd = random.Random(7)
    for i in range(40):
        mutado = bytearray(datos)
        for _ in range(3):
            mutado[rnd.randrange(ini + 8, fin)] = rnd.randrange(256)
        ruta = tmp_path / f"mut{i}.mp4"
        ruta.write_bytes(bytes(mutado))
        try:
            reparar_video._leer_referencia(ruta)
        except reparar_video._NoSirve:
            pass
        ruta.unlink()
    # de punta a punta: video sin indice + referencia cortada -> resultado normal, sin excepcion
    roto = tmp_path / "roto.mp4"
    sin_rapido = tmp_path / "normal.mp4"
    subprocess.run([exe, "-v", "error", "-y", "-i", str(ref), "-c", "copy", str(sin_rapido)], capture_output=True)
    n = sin_rapido.read_bytes()
    roto.write_bytes(n[: n.find(b"moov") - 4])
    res = reparar_video.reparar_video(roto, tmp_path / "sal", referencia=cortada)
    assert res.estado in (OK, PARCIAL, FALLO) and res.detalle


# --------------------------------------------------------------------------
# Zonas que el arranque (dañado) dejaba sin explorar
# --------------------------------------------------------------------------

def _tarjeta_tres_fotos(spc: int = 1) -> tuple[ImagenFat, list[bytes]]:
    v = ImagenFat("FAT32", 9000, spc=spc)
    fotos = [hacer_jpeg(70 + i) for i in range(3)]
    for i, (foto, c) in enumerate(zip(fotos, (10, 4000, 8000))):
        n = -(-len(foto) // v.cs)
        v.archivo(f"DSCN000{i + 1}.JPG", foto, clusters=list(range(c, c + n)))
    return v, fotos


def test_total_de_sectores_recortado_no_deja_la_tarjeta_a_medias(tmp_path):
    v, fotos = _tarjeta_tres_fotos()
    sana = v.bytes()
    assert len(recuperar(guardar(tmp_path, sana, "sana.img"), tmp_path / "s0")) == 3
    rota = bytearray(sana)
    total = struct.unpack_from("<I", rota, 32)[0]
    struct.pack_into("<I", rota, 32, total // 3)             # el arranque dice que la tarjeta es un tercio
    res = recuperar(guardar(tmp_path, bytes(rota), "rota.img"), tmp_path / "s1")
    assert sorted(r.salida.read_bytes() for r in res) == sorted(fotos), [(r.origen, r.estado) for r in res]
    assert all(r.estado == OK for r in res)


def test_particion_mas_corta_que_la_tarjeta(tmp_path):
    v = ImagenFat("FAT32", 3000)
    dentro, fuera = hacer_jpeg(81), hacer_jpeg(82)
    v.archivo("DSCN0001.JPG", dentro)
    disco = _con_mbr(v.bytes()) + bytes(64 * 512) + fuera + bytes(32 * 512)
    res = recuperar(guardar(tmp_path, disco), tmp_path / "sal")
    assert sorted(r.salida.read_bytes() for r in res) == sorted([dentro, fuera])
    assert all(r.estado == OK for r in res)


def test_sectores_reservados_con_un_bit_volteado(tmp_path):
    """La zona de datos queda desplazada medio cluster: nada cae alineado, pero los datos estan intactos."""
    v, fotos = _tarjeta_tres_fotos(spc=8)
    rota = bytearray(v.bytes())
    assert struct.unpack_from("<H", rota, 14)[0] == 32
    struct.pack_into("<H", rota, 14, 33)
    res = recuperar(guardar(tmp_path, bytes(rota)), tmp_path / "sal")
    assert sorted(r.salida.read_bytes() for r in res) == sorted(fotos), [(r.origen, r.estado) for r in res]
    assert all(r.estado == OK for r in res)


def test_copia_de_reserva_del_arranque_corrige_la_geometria(tmp_path):
    v, fotos = _tarjeta_tres_fotos(spc=8)
    sana = bytearray(v.bytes())
    sana[6 * 512: 7 * 512] = sana[0:512]                     # copia de reserva en el sector 6
    bueno = sistema_archivos.abrir_volumen(bytes(sana))
    # (a) reservados volteados en el arranque principal
    rota = bytearray(sana)
    struct.pack_into("<H", rota, 14, 33)
    vol = sistema_archivos.abrir_volumen(bytes(rota))
    assert vol.inicio_datos == bueno.inicio_datos and vol.n_clusters == bueno.n_clusters
    d = por_nombre(recuperar(guardar(tmp_path, bytes(rota), "a.img"), tmp_path / "a"))
    assert set(d) == {"DSCN0001.JPG", "DSCN0002.JPG", "DSCN0003.JPG"}      # con sus nombres: el indice vuelve a servir
    # (b) tamano total recortado en el principal: manda la lectura que abarca mas
    rota = bytearray(sana)
    struct.pack_into("<I", rota, 32, struct.unpack_from("<I", rota, 32)[0] // 3)
    vol = sistema_archivos.abrir_volumen(bytes(rota))
    assert vol.n_clusters == bueno.n_clusters
    # (c) la copia es la dañada: sigue mandando la que casa con los datos
    rota = bytearray(sana)
    struct.pack_into("<H", rota, 6 * 512 + 14, 33)
    assert sistema_archivos.abrir_volumen(bytes(rota)).inicio_datos == bueno.inicio_datos


# --------------------------------------------------------------------------
# Resultados al momento
# --------------------------------------------------------------------------

def test_al_resultado_entrega_lo_guardado_aunque_falle_a_medias(tmp_path, monkeypatch):
    fotos = [hacer_jpeg(90 + i) for i in range(5)]
    imagen, _ = crudo_con(*fotos)
    ruta = guardar(tmp_path, imagen)
    vistos = []
    assert len(recuperar(ruta, tmp_path / "s0", al_resultado=vistos.append)) == 5
    assert [r.estado for r in vistos] == [OK] * 5

    original = recuperacion._escribir
    llamadas = []

    def escribir(*a, **k):
        llamadas.append(1)
        if len(llamadas) == 4:
            raise OSError(errno.ENOSPC, "No space left on device")
        return original(*a, **k)

    monkeypatch.setattr(recuperacion, "_escribir", escribir)
    vistos.clear()
    with pytest.raises(OSError):
        recuperar(ruta, tmp_path / "s1", al_resultado=vistos.append)
    assert len(vistos) == 3
    assert sorted(p.name for p in (tmp_path / "s1").iterdir()) == sorted(r.salida.name for r in vistos)


def test_informe_cuenta_lo_que_el_filtro_dejo_fuera(tmp_path):
    imagen, _ = crudo_con(hacer_jpeg(95), hacer_png(96), hacer_png(97))
    informe = {}
    res = recuperar(guardar(tmp_path, imagen), tmp_path / "sal", tipos=["JPG"], informe=informe)
    assert [r.tipo for r in res] == ["JPG"]
    assert informe["omitidos"] == 2 and informe["omitidos_por_tipo"] == {"PNG": 2}


# --------------------------------------------------------------------------
# PNG con el alto dañado
# --------------------------------------------------------------------------

def test_png_con_un_bit_volteado_en_el_alto_no_se_come_la_memoria(tmp_path):
    im = Image.new("RGB", (2000, 1500))
    px = im.load()
    for y in range(0, 1500, 7):
        for x in range(0, 2000, 11):
            px[x, y] = (x % 256, y % 256, (x + y) % 256)
    b = io.BytesIO()
    im.save(b, "PNG")
    sano = b.getvalue()
    for mascara in (0x10, 0x01):                 # alto 1 050 076 y 67 036 en vez de 1500
        roto = bytearray(sano)
        roto[21] ^= mascara
        src = tmp_path / f"alto_{mascara:02x}.png"
        src.write_bytes(bytes(roto))
        tracemalloc.start()
        t0 = time.monotonic()
        res = reparar_imagen.reparar_imagen(src, tmp_path / "out")
        segundos = time.monotonic() - t0
        _, pico = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert pico < 200 * 1024 * 1024, f"pico de memoria {pico / 1e6:.0f} MB"
        assert segundos < 20
        assert res.estado == OK, res.detalle
        with Image.open(res.salida) as salida:
            assert salida.size == (2000, 1500)
            assert salida.convert("RGB").tobytes() == im.tobytes()


def test_png_que_dice_ser_gigantesco_sin_datos_para_deducirlo_falla_rapido(tmp_path):
    """Alto absurdo y datos cortados: no se reserva memoria para rellenar gigas."""
    fila = b"\x00" + bytes(3 * 4000)
    ihdr = struct.pack(">IIBBBBB", 4000, 2_000_000, 8, 2, 0, 0, 0)
    comprimido = zlib.compress(fila * 50)[:-20]              # flujo sin cerrar

    def trozo(t: bytes, c: bytes) -> bytes:
        return struct.pack(">I", len(c)) + t + c + struct.pack(">I", zlib.crc32(t + c) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + trozo(b"IHDR", ihdr) + trozo(b"IDAT", comprimido)
    src = tmp_path / "gigante.png"
    src.write_bytes(png)
    tracemalloc.start()
    res = reparar_imagen.reparar_imagen(src, tmp_path / "out")
    _, pico = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert pico < 200 * 1024 * 1024, f"pico de memoria {pico / 1e6:.0f} MB"
    assert res.estado == FALLO and res.salida is None and "tamaño" in res.detalle


# --------------------------------------------------------------------------
# discos.py
# --------------------------------------------------------------------------

class _Tarjeta:
    """Disco simulado. `muere_en`: a partir de esa posicion, falla; si `desconecta`, desde la
    primera lectura fallida deja de responder del todo (tambien al reabrirlo)."""

    def __init__(self, datos: bytes, muere_en: int, desconecta: bool) -> None:
        self.datos, self.muere_en, self.desconecta = datos, muere_en, desconecta
        self.muerta = False
        self.pos = 0
        self.lecturas = self.aperturas = 0

    def abrir(self, _disco):
        self.aperturas += 1
        return self

    def seek(self, pos):
        self.pos = pos

    def read(self, n):
        self.lecturas += 1
        if self.muerta or self.pos + n > self.muere_en:
            if self.desconecta:
                self.muerta = True
            raise OSError("device not ready")
        return self.datos[self.pos: self.pos + n]

    def close(self):
        pass


@pytest.mark.skipif(sys.platform != "win32", reason="subst es de Windows")
def test_crear_imagen_no_escribe_en_la_tarjeta_por_otra_letra(tmp_path):
    """Una letra de «subst» que lleva a la tarjeta es la tarjeta: la copia no se guarda ahí."""
    import string
    import subprocess
    usadas = set(os.listdrives()) if hasattr(os, "listdrives") else set()
    libre = next((f"{x}:" for x in reversed(string.ascii_uppercase[3:])
                  if f"{x}:\\" not in usadas and not os.path.exists(f"{x}:\\")), None)
    if libre is None or subprocess.run(["subst", libre, str(tmp_path)], capture_output=True).returncode:
        pytest.skip("no hay letra libre para subst")
    try:
        unidad_real = os.path.splitdrive(str(tmp_path))[0]
        disco = Disco(numero=9, nombre="Tarjeta", tam=1024 * 1024, letras=[unidad_real], removible=True)
        with pytest.raises(ValueError, match="mismo disco"):
            discos.crear_imagen(disco, Path(libre + "\\copia.img"))
        assert not (tmp_path / "copia.img").exists()
    finally:
        subprocess.run(["subst", libre, "/d"], capture_output=True)


def test_crear_imagen_aborta_si_la_tarjeta_se_desconecta(tmp_path, monkeypatch):
    datos = random.Random(3).randbytes(16 * 1024 * 1024)
    tarjeta = _Tarjeta(datos, 4 * 1024 * 1024, desconecta=True)
    monkeypatch.setattr(discos, "_abrir_origen", tarjeta.abrir)
    disco = Disco(numero=9, nombre="Tarjeta", tam=len(datos), letras=["Q:"], removible=True)
    with pytest.raises(OSError) as e:
        discos.crear_imagen(disco, tmp_path / "copia.img")
    assert isinstance(e.value, discos.TarjetaDesconectada)
    assert "desconect" in str(e.value)
    # la copia a medias se conserva para continuarla, pero con su mapa, que dice que no esta terminada
    assert discos.copia_pendiente(tmp_path / "copia.img", len(datos)), "quedo una imagen a medias sin mapa"
    assert not list(tmp_path.glob("*.log"))
    assert tarjeta.aperturas == 2                        # se intento reabrir (solo lectura) antes de rendirse
    assert tarjeta.lecturas < 300, tarjeta.lecturas      # no se insiste miles de veces con una tarjeta ausente


def test_crear_imagen_tarjeta_que_no_responde_desde_el_principio(tmp_path, monkeypatch):
    tarjeta = _Tarjeta(bytes(12 * 1024 * 1024), 0, desconecta=True)
    monkeypatch.setattr(discos, "_abrir_origen", tarjeta.abrir)
    disco = Disco(numero=9, nombre="Tarjeta", tam=12 * 1024 * 1024, letras=[], removible=True)
    with pytest.raises(discos.TarjetaDesconectada):
        discos.crear_imagen(disco, tmp_path / "copia.img")
    assert not (tmp_path / "copia.img").exists()


def test_crear_imagen_zona_muerta_larga_con_tarjeta_viva(tmp_path, monkeypatch):
    """La tarjeta responde, pero todo el final es ilegible: se conserva lo leido, sin eternizarse,
    y el resultado deja claro cuanto falta."""
    mb = 1024 * 1024
    datos = random.Random(4).randbytes(32 * mb)
    tarjeta = _Tarjeta(datos, 4 * mb, desconecta=False)
    monkeypatch.setattr(discos, "_abrir_origen", tarjeta.abrir)
    disco = Disco(numero=9, nombre="Tarjeta", tam=len(datos), letras=[], removible=True)
    r = discos.crear_imagen(disco, tmp_path / "copia.img")
    copia = (tmp_path / "copia.img").read_bytes()
    assert copia[: 4 * mb] == datos[: 4 * mb] and copia[4 * mb:] == bytes(28 * mb)
    assert r["sectores_malos"] == list(range(4 * mb // 512, 32 * mb // 512))
    assert r["bytes_ilegibles"] == 28 * mb
    # sector a sector solo al principio de la zona muerta; despues, a saltos
    assert tarjeta.lecturas < 2048 * (discos._BLOQUES_MUERTOS + 1) + 500, tarjeta.lecturas
    registro = (tmp_path / "copia.img.log").read_text(encoding="utf-8").splitlines()
    assert "sectores_malos=57344" in registro[0]
    assert registro[1:] == [f"{4 * mb // 512}-{32 * mb // 512 - 1}"]       # un tramo, no 57 344 lineas
    # y recuperar() entiende ese registro
    assert recuperacion._leer_registro(tmp_path / "copia.img") == [(4 * mb // 512, 32 * mb // 512 - 1)]


def test_listar_discos_distingue_consulta_fallida_de_lista_vacia(monkeypatch):
    if sys.platform != "win32":
        pytest.skip("solo Windows")

    def falla(_guion):
        raise OSError("PowerShell fallo")

    monkeypatch.setattr(discos, "_powershell", falla)
    with pytest.raises(OSError) as e:
        discos.listar_discos()
    assert "discos" in str(e.value) and "PowerShell" not in str(e.value)
    monkeypatch.setattr(discos, "_powershell", lambda _g: [])
    assert discos.listar_discos() == []


# --------------------------------------------------------------------------
# Nunca escribir en el medio que se rescata
# --------------------------------------------------------------------------

def test_los_motores_no_escriben_en_la_tarjeta_de_origen(tmp_path, monkeypatch):
    dcim = tmp_path / "DCIM"
    dcim.mkdir()
    foto = dcim / "DSCN0001.JPG"
    foto.write_bytes(hacer_jpeg(5))
    video = dcim / "DSCN0002.AVI"
    video.write_bytes(hacer_avi_falso(hacer_jpeg(6, 80, 60), con_avix=False))
    antes = sorted(p.name for p in dcim.iterdir())
    monkeypatch.setattr(seguridad, "es_extraible", lambda unidad: True)     # como si tmp_path fuera la tarjeta
    resultados = [
        reparar_imagen.reparar_imagen(foto, dcim),
        reparar_imagen.reparar_imagen(foto, tmp_path / "otra"),             # otra carpeta, misma tarjeta
        reparar_imagen.convertir_imagen(foto, dcim, "PNG"),
        convertir.convertir(foto, dcim, "PNG"),
        reparar_video.reparar_video(video, dcim),
        reparar_video.convertir_video(video, dcim / "sub", "MP4"),
    ]
    for r in resultados:
        assert r.estado == FALLO and r.salida is None and "misma tarjeta" in r.detalle, r.detalle
    assert sorted(p.name for p in dcim.iterdir()) == antes
    assert not (tmp_path / "otra").exists()
    # en un disco fijo todo sigue como antes
    monkeypatch.setattr(seguridad, "es_extraible", lambda unidad: False)
    assert reparar_imagen.reparar_imagen(foto, tmp_path / "otra").estado == OK
    assert seguridad.motivo_salida_insegura([foto], dcim) is not None           # la interfaz si avisa
    assert seguridad.motivo_salida_insegura([foto], tmp_path / "otra") is None
