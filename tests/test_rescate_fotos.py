"""Rescate de fotos al límite en la recuperación de tarjeta.

- Cruce con sectores ilegibles: PARCIAL con cuánto (KB y %) y a qué altura de la imagen.
- Vista previa incrustada: se guarda aparte (<nombre>_vista.jpg) con su propio resultado.
- Porcentaje de imagen que se ve bien: el mismo número en la recuperación y en la reparación.
- Cabecera dañada: la foto ya no se pierde y se rehace sola con la cabecera de otra foto sana.

Todo con datos fabricados en memoria (rápido); nada toca imagen/ ni recuperado/.
"""
from __future__ import annotations

import ast
import io
import re
import sys
from pathlib import Path

import pytest
from PIL import Image

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from recuperador.core import firmas, recuperacion, reparar_imagen, sistema_archivos  # noqa: E402
from recuperador.core.recuperacion import recuperar  # noqa: E402
from recuperador.core.reparar_imagen import reparar_imagen as reparar  # noqa: E402
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelado, Cancelador  # noqa: E402
from test_recuperacion import (ImagenFat, guardar, hacer_exif, hacer_jpeg, hacer_nef,  # noqa: E402
                               hacer_png, por_nombre)

MARCA = "zona de la tarjeta que no se pudo leer"


# --------------------------------------------------------------------------
# Fábricas
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def mini() -> bytes:
    return hacer_jpeg(5, 160, 120)


@pytest.fixture(scope="module")
def foto(mini) -> bytes:
    """Foto de 640x480 con fecha y miniatura de 160x120 dentro, como las de una cámara."""
    return hacer_jpeg(7, 640, 480, exif=hacer_exif(miniatura=mini))


def segmentos(jpeg: bytes):
    return reparar_imagen._parsear_jpeg(jpeg)


def sin_tablas(jpeg: bytes, solo_huffman: bool = False) -> bytes:
    """La misma foto con las tablas de la cabecera a ceros (un sector ilegible justo ahí).
    Lo de antes (datos de la cámara, miniatura) y los datos de imagen quedan intactos."""
    j = segmentos(jpeg)
    marca = 0xC4 if solo_huffman else 0xDB
    desde = next(a for m, a, _f in j.segs if m == marca)
    return jpeg[:desde] + bytes(j.sos - desde) + jpeg[j.sos:]


def tarjeta(*archivos: bytes) -> tuple[bytes, list[int]]:
    """Tarjeta FAT32 con los archivos seguidos. Devuelve (imagen, posición de cada uno)."""
    v = ImagenFat("FAT32", 20000, spc=2)
    for i, a in enumerate(archivos, 1):
        v.archivo(f"DSCN{i:04d}.JPG" if a[:2] == b"\xff\xd8" else f"DSC_{i:04d}.NEF", a)
    img = v.bytes()
    vol = sistema_archivos.abrir_volumen(img)
    pos, c = [], 3
    for a in archivos:
        pos.append(vol.offset(c))
        c += max(1, -(-len(a) // v.cs))
    for a, p in zip(archivos, pos):
        assert img[p: p + 64] == a[:64]
    return img, pos


def pixeles(datos: bytes) -> bytes:
    with Image.open(io.BytesIO(datos)) as im:
        return im.convert("RGB").tobytes()


def porcentaje(detalle: str, antes: str) -> int:
    m = re.search(re.escape(antes) + r" (\d+)%", detalle)
    assert m, detalle
    return int(m.group(1))


# --------------------------------------------------------------------------
# Cruce con sectores ilegibles
# --------------------------------------------------------------------------

def test_solapes_de_zonas_ilegibles():
    malos = recuperacion._Malos([(10, 11), (20, 20)])
    assert malos.solapes(0, 10 * 512) == []
    assert malos.solapes(10 * 512 + 100, 10 * 512 + 200) == [(10 * 512 + 100, 10 * 512 + 200)]
    assert malos.solapes(0, 1 << 20) == [(10 * 512, 12 * 512), (20 * 512, 21 * 512)]
    assert malos.solapes(11 * 512 + 500, 20 * 512 + 1) == [(11 * 512 + 500, 12 * 512), (20 * 512, 20 * 512 + 1)]
    assert recuperacion._Malos([]).solapes(0, 1 << 20) == []


def test_tramos_malos_en_archivo_partido_se_dan_en_posiciones_del_archivo():
    v = ImagenFat("FAT32", 3000)
    contenido = bytes(range(256)) * 2 * 30                        # 30 clusters de 512
    v.archivo("PARTIDA.JPG", contenido, clusters=list(range(10, 20)) + list(range(50, 70)))
    img = v.bytes()
    vol = sistema_archivos.abrir_volumen(img)
    vista = sistema_archivos.VistaCadena(img, vol, vol.cadena(10))
    assert vista.fragmentos == 2
    sector = vol.offset(52) // 512                                # tercer cluster del 2.º trozo
    malos = recuperacion._Malos([(sector, sector)])
    assert recuperacion._tramos_malos(malos, vista, 0, len(contenido)) == [(12 * 512, 13 * 512)]
    assert recuperacion._tramos_malos(malos, vista, 0, 12 * 512) == []
    # lectura contigua: posiciones relativas al inicio del archivo
    ini = vol.offset(10)
    malos = recuperacion._Malos([(ini // 512 + 3, ini // 512 + 4)])
    assert recuperacion._tramos_malos(malos, img, ini, 5000) == [(3 * 512, 5 * 512)]
    assert recuperacion._toca_malos(malos, img, ini, 5000)


def test_sector_ilegible_dice_cuanto_y_a_que_altura_de_la_foto(tmp_path, foto):
    img, (p,) = tarjeta(foto)
    ruta = guardar(tmp_path, img)
    assert [r.estado for r in recuperar(ruta, tmp_path / "s0")] == [OK]

    # un solo sector hacia la mitad de los datos de imagen
    j = segmentos(foto)
    en_archivo = (len(foto) // 2) // 512 * 512
    informe = {}
    res = recuperar(ruta, tmp_path / "s1", sectores_malos=[(p + en_archivo) // 512], informe=informe)
    r = res[0]
    assert r.estado == PARCIAL and r.salida.read_bytes() == foto
    assert MARCA in r.detalle and "512 bytes" in r.detalle and "menos del 1%" in r.detalle
    altura = porcentaje(r.detalle, "más o menos al")
    esperado = 100 * (en_archivo - j.ini_datos) / (len(foto) - j.ini_datos)
    assert abs(altura - esperado) <= 2 and "de la altura" in r.detalle
    assert informe["en_zonas_ilegibles"] == 1

    # varios sectores seguidos: se suman y se dicen en KB y en porcentaje
    n = len(foto) // 5 // 512
    primero = (p + len(foto) // 3) // 512
    r = recuperar(ruta, tmp_path / "s2", sectores_malos=range(primero, primero + n))[0]
    assert r.estado == PARCIAL
    assert f"{round(n * 512 / 1024)} KB" in r.detalle
    assert abs(porcentaje(r.detalle, ", el") - 100 * n * 512 / len(foto)) <= 1

    # el sector del principio: lo que se avisa es que toca el inicio del archivo
    r = recuperar(ruta, tmp_path / "s3", sectores_malos=[p // 512])[0]
    assert r.estado == PARCIAL and "inicio del archivo" in r.detalle and "de la altura" not in r.detalle


def test_sector_ilegible_en_otros_archivos_dice_en_que_parte(tmp_path):
    png = hacer_png(21, 200, 150)
    nef = hacer_nef(hacer_jpeg(9, 320, 240))
    img, (p_png, p_nef) = tarjeta(png, nef)
    ruta = guardar(tmp_path, img)
    assert [r.estado for r in recuperar(ruta, tmp_path / "s0")] == [OK, OK]
    # PNG: no se sabe la altura, pero sí por dónde del archivo
    r = recuperar(ruta, tmp_path / "s1", sectores_malos=[(p_png + len(png) // 2) // 512])[0]
    assert r.estado == PARCIAL and MARCA in r.detalle
    assert 40 <= porcentaje(r.detalle, "más o menos al") <= 55 and "del archivo" in r.detalle
    # RAW: el daño cae en los datos en bruto (al final), no en su vista previa
    res = recuperar(ruta, tmp_path / "s2", sectores_malos=[(p_nef + len(nef) - 700) // 512])
    r = res[1]
    assert r.tipo == "NEF" and r.estado == PARCIAL and MARCA in r.detalle
    assert "vista previa que el archivo lleva dentro no está en la zona dañada" in r.detalle


# --------------------------------------------------------------------------
# Vista previa incrustada
# --------------------------------------------------------------------------

def test_foto_cortada_guarda_aparte_su_vista_previa(tmp_path, foto, mini):
    sana = hacer_jpeg(1, 640, 480, exif=hacer_exif(miniatura=mini))
    img, _ = tarjeta(sana, foto[: len(foto) // 2])
    informe, entregados = {}, []
    res = recuperar(guardar(tmp_path, img), tmp_path / "sal", informe=informe,
                    al_resultado=entregados.append)
    assert [(r.tipo, r.estado) for r in res] == [("JPG", OK), ("JPG", PARCIAL), ("JPG", PARCIAL)]
    d = por_nombre(res)
    assert set(d) == {"DSCN0001.JPG", "DSCN0002.JPG", "DSCN0002_vista.jpg"}     # la sana no da vista
    principal, vista = d["DSCN0002.JPG"], d["DSCN0002_vista.jpg"]
    assert vista.origen == principal.origen
    assert vista.salida.read_bytes() == mini and vista.tam == len(mini)
    assert "160x120" in vista.detalle and "DSCN0002.JPG" in vista.detalle
    assert "DSCN0002_vista.jpg" in principal.detalle and "160x120" in principal.detalle
    assert informe["vistas_previas"] == 1
    assert sorted(id(r) for r in entregados) == sorted(id(r) for r in res)      # la interfaz se entera de todo


def test_foto_que_no_abre_deja_al_menos_su_vista_previa(tmp_path, foto, mini):
    img, _ = tarjeta(sin_tablas(foto))
    res = recuperar(guardar(tmp_path, img), tmp_path / "sal")
    assert [(r.estado, r.salida.name if r.salida else None) for r in res] == [
        (FALLO, None), (PARCIAL, "DSCN0001_vista.jpg")]
    assert "DSCN0001_vista.jpg" in res[0].detalle
    assert res[1].salida.read_bytes() == mini
    assert sorted(x.name for x in (tmp_path / "sal").iterdir()) == ["DSCN0001_vista.jpg"]


def test_la_vista_previa_no_pisa_archivos_que_ya_estaban(tmp_path, foto):
    sal = tmp_path / "sal"
    sal.mkdir()
    (sal / "DSCN0001_vista.jpg").write_bytes(b"mio")
    img, _ = tarjeta(foto[: len(foto) // 2])
    res = recuperar(guardar(tmp_path, img), sal)
    assert (sal / "DSCN0001_vista.jpg").read_bytes() == b"mio"
    assert res[1].salida.name == "DSCN0001_vista_1.jpg" and res[1].salida.name in res[0].detalle


def test_raw_danado_guarda_aparte_su_vista_previa(tmp_path):
    vista = hacer_jpeg(9, 320, 240)
    nef = hacer_nef(vista)
    img, (p,) = tarjeta(nef)
    res = recuperar(guardar(tmp_path, img), tmp_path / "sal",
                    sectores_malos=[(p + len(nef) - 700) // 512])
    assert [(r.tipo, r.estado) for r in res] == [("NEF", PARCIAL), ("JPG", PARCIAL)]
    assert res[1].salida.name == "DSC_0001_vista.jpg" and res[1].salida.read_bytes() == vista
    assert "DSC_0001_vista.jpg" in res[0].detalle


def test_vista_previa_con_un_hueco_de_ceros_no_se_da_por_buena(mini):
    """Pillow decodifica sin protestar una miniatura con un sector a ceros: no vale como rescate."""
    grande = hacer_jpeg(31, 320, 240)
    medio = len(grande) // 2
    rota = grande[:medio] + bytes(1024) + grande[medio + 1024:]
    assert reparar_imagen._abrir(rota, True) is not None           # Pillow la da por buena
    contenedor = b"II*\x00" + bytes(64) + rota + bytes(32) + mini + bytes(32)
    v = reparar_imagen.vista_previa_incrustada(contenedor)
    assert v is not None and v[1] == (160, 120) and v[0] == mini   # se queda la pequeña, que sí está sana
    solo_rota = b"II*\x00" + bytes(64) + rota + bytes(32)
    assert reparar_imagen.vista_previa_incrustada(solo_rota) is None
    sano = b"II*\x00" + bytes(64) + grande + bytes(32) + mini
    assert reparar_imagen.vista_previa_incrustada(sano)[1] == (320, 240)


def test_modo_efimero_tampoco_deja_vistas(tmp_path, foto):
    img, _ = tarjeta(foto[: len(foto) // 2])
    sal = tmp_path / "sal"
    res = recuperar(guardar(tmp_path, img), sal, _efimero=True)
    assert len(res) == 2 and list(sal.iterdir()) == []


# --------------------------------------------------------------------------
# Porcentaje de imagen que se ve bien
# --------------------------------------------------------------------------

@pytest.mark.parametrize("parte", [0.3, 0.6, 0.85])
def test_foto_cortada_dice_el_mismo_porcentaje_al_recuperar_y_al_reparar(tmp_path, parte):
    entera = hacer_jpeg(12, 640, 480)
    img, _ = tarjeta(hacer_jpeg(13), entera[: int(len(entera) * parte)])
    r = por_nombre(recuperar(guardar(tmp_path, img), tmp_path / "sal"))["DSCN0002.JPG"]
    assert r.estado == PARCIAL
    al_recuperar = porcentaje(r.detalle, "se ve bien el")
    assert abs(al_recuperar - 100 * parte) <= 6                     # filas reales, no un número inventado
    with Image.open(r.salida) as im:                                # y lo que se ve lo confirma
        from PIL import ImageFile
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            im.load()
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = False
        filas = reparar_imagen._filas_reales(im)
    assert abs(al_recuperar - 100 * filas / 480) <= 1
    arreglada = reparar(r.salida, tmp_path / "rep")
    assert arreglada.estado == PARCIAL
    assert porcentaje(arreglada.detalle, "se recuperó el") == al_recuperar


def test_foto_con_ceros_en_medio_dice_cuanto_se_ve_bien(tmp_path, foto):
    medio = (len(foto) // 2) // 512 * 512
    rota = foto[:medio] + bytes(4096) + foto[medio + 4096:]
    img, _ = tarjeta(rota)
    r = recuperar(guardar(tmp_path, img), tmp_path / "sal")[0]
    assert r.estado == PARCIAL and "dañad" in r.detalle
    pct = porcentaje(r.detalle, "se ve bien el")
    assert 40 <= pct <= 50
    q = reparar_imagen.medir_foto(rota, "JPG")
    assert q.estado == PARCIAL and q.porcentaje == pct and q.forma == "danada"


def test_medir_foto_sana_cortada_e_irreconocible():
    sana = hacer_jpeg(3, 320, 240)
    q = reparar_imagen.medir_foto(sana, "JPG")
    assert q.estado == OK and q.porcentaje is None and q.tam == (320, 240)
    q = reparar_imagen.medir_foto(sana[: len(sana) // 2], "JPG")
    assert q.estado == PARCIAL and 40 <= q.porcentaje <= 56 and q.forma == "cortada"
    png = hacer_png(4, 200, 150)
    q = reparar_imagen.medir_foto(png[: len(png) // 2], "PNG")
    assert q.estado == PARCIAL and 40 <= q.porcentaje <= 55
    assert reparar_imagen.medir_foto(b"\xff\xd8\xff\xe0" + bytes(500), "JPG") is None


def test_png_cortado_dice_el_porcentaje(tmp_path):
    png = hacer_png(4, 200, 150)
    # sin sistema de archivos y con otra foto detrás: el PNG acaba donde empieza la siguiente
    crudo = bytes(4096) + png[: (len(png) // 2) // 512 * 512] + hacer_jpeg(3) + bytes(8192)
    res = recuperar(guardar(tmp_path, crudo), tmp_path / "sal")
    r = next(x for x in res if x.tipo == "PNG")
    assert r.estado == PARCIAL and 40 <= porcentaje(r.detalle, "se ve bien el") <= 55


# --------------------------------------------------------------------------
# Cabecera dañada: ya no se pierde la foto, y se rehace con una donante
# --------------------------------------------------------------------------

def test_medida_de_jpeg_con_la_cabecera_rota(foto, mini):
    rota = sin_tablas(foto)
    med = firmas.medir("JPG", rota)
    assert med is not None and not med.fiable and med.detalle == firmas.CABECERA_DANADA
    assert med.tam == med.recorrido == len(foto)        # gana el escaneo de la foto, no el de la miniatura
    # sin cierre: tampoco se pierde
    med = firmas.medir("JPG", rota[:-2] + bytes(2))
    assert med is not None and not med.fiable and med.detalle == firmas.CABECERA_DANADA
    # falsas alarmas: firma de JPEG seguida de basura, o de casi nada
    import random
    assert firmas.medir("JPG", b"\xff\xd8\xff\xe1" + random.Random(1).randbytes(200000)) is None
    assert firmas.medir("JPG", b"\xff\xd8\xff\xe0\x00\x10" + bytes(5000)) is None
    j = segmentos(mini)
    corta = mini[:20] + bytes(j.sos - 20) + mini[j.sos: j.sos + 14] + bytes(range(1, 200)) + b"\xff\xd9"
    assert firmas.medir("JPG", corta) is None           # 200 bytes de datos no son una foto
    assert firmas.medir("JPG", foto).fiable             # y la sana se sigue midiendo como siempre


def test_cabecera_danada_se_rehace_sola_con_otra_foto_de_la_tarjeta(tmp_path, foto):
    antes, despues = hacer_jpeg(1, 640, 480), hacer_jpeg(2, 640, 480)
    img, _ = tarjeta(antes, sin_tablas(foto), despues)
    informe, entregados = {}, []
    res = recuperar(guardar(tmp_path, img), tmp_path / "sal", informe=informe,
                    al_resultado=entregados.append)
    d = por_nombre(res)
    assert set(d) == {"DSCN0001.JPG", "DSCN0002.JPG", "DSCN0002_vista.jpg", "DSCN0003.JPG"}
    assert [r.estado for r in res] == [OK, PARCIAL, PARCIAL, OK]
    r = d["DSCN0002.JPG"]
    assert "otra foto sana de la misma tarjeta" in r.detalle and "640x480" in r.detalle
    assert pixeles(r.salida.read_bytes()) == pixeles(foto)          # la imagen es EXACTAMENTE la original
    assert r.tam == r.salida.stat().st_size
    assert informe["cabeceras_arregladas"] == 1
    # la interfaz nunca vio esa foto como perdida: se le entregó ya arreglada
    assert not [x for x in entregados if x.estado == FALLO]
    assert sorted(id(x) for x in entregados) == sorted(id(x) for x in res)
    assert [x.name for x in (tmp_path / "sal").iterdir() if x.name.startswith("~")] == []


def test_sin_donante_del_mismo_tamano_no_se_inventa_una_foto(tmp_path, foto):
    """La única foto sana es de otro tamaño: prestarle su cabecera daría una imagen falsa."""
    img, _ = tarjeta(hacer_jpeg(1, 160, 120), sin_tablas(foto))
    informe = {}
    res = recuperar(guardar(tmp_path, img), tmp_path / "sal", informe=informe)
    assert [(r.estado, r.salida.name if r.salida else None) for r in res] == [
        (OK, "DSCN0001.JPG"), (FALLO, None), (PARCIAL, "DSCN0002_vista.jpg")]
    assert informe["cabeceras_arregladas"] == 0


def test_cabecera_danada_que_aun_abre_conserva_el_original_y_anade_la_arreglada(tmp_path, foto):
    img, _ = tarjeta(hacer_jpeg(1, 640, 480), sin_tablas(foto, solo_huffman=True))
    res = recuperar(guardar(tmp_path, img), tmp_path / "sal")
    d = por_nombre(res)
    assert {"DSCN0002.JPG", "DSCN0002_arreglada.jpg"} <= set(d)
    original, arreglada = d["DSCN0002.JPG"], d["DSCN0002_arreglada.jpg"]
    assert original.estado == PARCIAL and arreglada.estado == PARCIAL     # nunca OK sin que alguien la mire
    assert "inicio del archivo está dañado" in original.detalle and "cortado" not in original.detalle
    assert "DSCN0002_arreglada.jpg" in original.detalle
    assert original.salida.read_bytes() == sin_tablas(foto, solo_huffman=True)   # el original, tal cual
    assert pixeles(arreglada.salida.read_bytes()) == pixeles(foto)


def test_cancelar_durante_el_arreglo_avisa_de_lo_que_estaba_en_espera(tmp_path, foto):
    img, _ = tarjeta(hacer_jpeg(1, 640, 480), sin_tablas(foto, solo_huffman=True))

    def progreso(_f, mensaje):
        if mensaje.startswith("Probando a arreglar"):
            raise Cancelado()
    entregados = []
    with pytest.raises(Cancelado):
        recuperar(guardar(tmp_path, img), tmp_path / "sal", progreso, al_resultado=entregados.append)
    nombres = {r.salida.name for r in entregados if r.salida}
    assert "DSCN0002.JPG" in nombres and (tmp_path / "sal" / "DSCN0002.JPG").exists()


def test_reparar_cabecera_y_donantes_directamente(foto):
    sana = hacer_jpeg(1, 640, 480)
    donante = reparar_imagen.cabecera_donante(sana)
    assert donante is not None and len(donante[0]) < 2000
    j = segmentos(sana)
    lista = [(donante[0], len(sana) - j.ini_datos)]
    rota = sin_tablas(foto)
    assert reparar_imagen.reparar_cabecera(rota) is None             # sin donante no hay con qué
    arreglo = reparar_imagen.reparar_cabecera(rota, lista)
    assert arreglo is not None and arreglo.origen == "donante" and arreglo.estado == OK
    assert arreglo.tam == (640, 480) and arreglo.con_exif and not arreglo.tablas_propias
    assert pixeles(arreglo.datos) == pixeles(foto)
    # una foto progresiva no sirve de donante; una que no es JPEG, tampoco
    b = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 10, 10)).save(b, "JPEG", progressive=True)
    assert reparar_imagen.cabecera_donante(b.getvalue()) is None
    assert reparar_imagen.cabecera_donante(hacer_png()) is None


# --------------------------------------------------------------------------
# Textos
# --------------------------------------------------------------------------

def _textos(ruta: Path):
    """Cadenas del código que no son documentación interna (las que puede leer la persona)."""
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    internas = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.Module, ast.FunctionDef, ast.ClassDef)) and nodo.body:
            primero = nodo.body[0]
            if isinstance(primero, ast.Expr) and isinstance(primero.value, ast.Constant):
                internas.add(id(primero.value))
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Constant) and isinstance(nodo.value, str) and id(nodo) not in internas:
            if " " in nodo.value:               # claves y formatos de una palabra no son frases
                yield nodo.lineno, nodo.value


def test_textos_de_tu_y_con_acentos():
    """Lo que lee la persona en estos tres módulos: de tú y con acentos."""
    carpeta = RAIZ / "recuperador" / "core"
    de_usted = re.compile(r"\b(usted|pruebe|intente|aporte|revise|elija|compruebe|puede usted)\b", re.I)
    sin_acento = re.compile(
        r"\b(esta dañad\w*|esta cortad\w*|esta complet\w*|esta incomplet\w*|guardo|recupero|rescato|"
        r"tamano|camara|imagenes|ningun|tambien|despues|mas pequeñ\w*|no esta|podra|podria|"
        r"numero|ultimo|indice|aqui|asi|valido|genericos?|informacion|reparacion)\b", re.I)
    for nombre in ("recuperacion.py", "reparar_imagen.py", "firmas.py"):
        for n, texto in _textos(carpeta / nombre):
            donde = f"{nombre}:{n}: {texto}"
            assert not de_usted.search(texto), donde
            assert not sin_acento.search(texto), donde
