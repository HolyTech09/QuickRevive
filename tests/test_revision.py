"""Pruebas de los hallazgos de la revision final de los motores (firmas, exFAT, copia)."""
from __future__ import annotations

import io
import random
import sys
from pathlib import Path

import pytest
from PIL import Image

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))
if str(RAIZ / "tests") not in sys.path:
    sys.path.insert(0, str(RAIZ / "tests"))

from recuperador.core import sistema_archivos as sa  # noqa: E402
from recuperador.core.recuperacion import recuperar  # noqa: E402
from recuperador.core.tipos import OK  # noqa: E402
from test_exfat import ImagenExfat, conjunto, hacer_jpeg  # noqa: E402


# --------------------------------------------------------------------------
# Foto pequena con la cabecera rota seguida de una foto sana mas grande
# --------------------------------------------------------------------------

def _jpeg(semilla: int, w: int, h: int, com: int = 700) -> bytes:
    rnd = random.Random(semilla)
    im = Image.frombytes("RGB", (w // 8, h // 8), rnd.randbytes((w // 8) * (h // 8) * 3)).resize(
        (w, h), Image.BICUBIC)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    d = b.getvalue()
    return d[:20] + b"\xff\xfe" + (com + 2).to_bytes(2, "big") + b"C" * com + d[20:]


def _al(b: bytes) -> bytes:
    return b + bytes(-len(b) % 512)


def test_cabecera_rota_no_se_traga_la_foto_sana_de_detras(tmp_path):
    a, b, c = _jpeg(1, 320, 240), _jpeg(2, 1600, 1200), _jpeg(3, 640, 480)
    img = bytearray(bytes(4096) + _al(a))
    off_b = len(img)
    img += _al(b)
    off_c = len(img)
    img += _al(c) + bytes(8192)
    img[4096 + 512: 4096 + 1024] = bytes(512)          # sector ilegible en la cabecera de A
    ruta = tmp_path / "t.img"
    ruta.write_bytes(img)
    res = recuperar(ruta, tmp_path / "sal", sectores_malos=[(4096 + 512) // 512])
    por_origen = {r.origen: r for r in res if r.salida is not None}
    sanas = {r.salida.read_bytes(): r for r in res if r.salida is not None and r.estado == OK}
    assert b in sanas, [(r.origen, r.estado, r.detalle[:60]) for r in res]
    assert c in sanas
    # lo que salga de A (si sale algo) no llega mas alla de donde empieza B
    for r in res:
        if r.salida is not None and r.salida.read_bytes() not in (b, c):
            assert r.estado != OK
            assert r.salida.stat().st_size <= off_b - 4096 + 4096, (r.origen, r.detalle)
    assert por_origen and off_c


# --------------------------------------------------------------------------
# exFAT: archivos contiguos borrados o de antes de formatear
# --------------------------------------------------------------------------

def _caso_exfat(borrado_viejo: bool, dir_viejo: bool):
    foto = hacer_jpeg(7, lado=160)
    ncl = -(-len(foto) // 512)
    assert ncl > 8
    frag = list(range(10, 15)) + list(range(60, 60 + ncl - 5))
    v = ImagenExfat(600, raiz=(4, 5))
    v.libre = 10
    if borrado_viejo:
        v.archivo("VIEJA.DAT", bytes([0x55]) * (30 * 512), clusters=list(range(10, 40)), borrado=True)
    v.archivo("NUEVA.JPG", foto, clusters=frag, contiguo=False)
    if dir_viejo:
        # directorio de ANTES de un formateo rapido: sigue en la zona de datos y no cuelga de nada
        cj = conjunto("ANTIGUA.DAT", 10, 30 * 512, True)
        v.datos[(300 - 2) * 512: (300 - 2) * 512 + len(cj)] = cj
    return v, foto, frag


def _comprobar_exfat(tmp_path, img, foto, frag, mapa_esperado: bool):
    ruta = tmp_path / "x.img"
    ruta.write_bytes(img)
    vol = sa.abrir_volumen(bytes(img))
    assert (vol.mapa_bits is not None) == mapa_esperado
    assert vol.cadena(10) == frag
    res = [r for r in recuperar(ruta, tmp_path / "sal") if r.salida is not None
           and r.salida.name.upper().startswith("NUEVA")]
    assert len(res) == 1 and res[0].estado == OK, [(r.salida.name, r.estado, r.detalle) for r in res]
    assert res[0].salida.read_bytes() == foto


def test_exfat_sin_mapa_de_bits_un_borrado_no_pisa_a_un_archivo_vivo(tmp_path):
    v, foto, frag = _caso_exfat(True, False)
    img = v.bytes()
    o = v.off(2)
    img[o: o + 512] = bytes(512)             # el cluster del mapa de bits no se pudo leer
    _comprobar_exfat(tmp_path, img, foto, frag, mapa_esperado=False)


def test_exfat_directorio_de_antes_de_formatear_no_manda(tmp_path):
    v, foto, frag = _caso_exfat(False, True)
    _comprobar_exfat(tmp_path, v.bytes(), foto, frag, mapa_esperado=True)


def test_exfat_borrado_contiguo_sigue_recuperandose_con_mapa(tmp_path):
    """El arreglo no debe impedir lo que ya funcionaba: tramo de un borrado en clusters libres."""
    v = ImagenExfat(600, raiz=(4, 5))
    v.libre = 10
    v.archivo("VIEJA.DAT", bytes([0x55]) * (30 * 512), clusters=list(range(10, 40)), borrado=True)
    vol = sa.abrir_volumen(bytes(v.bytes()))
    assert vol.cadena(10) == list(range(10, 40))


# --------------------------------------------------------------------------
# Tiempo restante al copiar una tarjeta con zonas dañadas (reloj simulado)
# --------------------------------------------------------------------------

def _copia_con_reloj(monkeypatch, tmp_path, malos, mb=20, t_bloque=0.07, t_sector=0.25):
    """Copia un disco simulado donde cada lectura «tarda» lo que se indica. Devuelve
    [(segundo, avance)] con todos los avisos de progreso y el segundo en que acabo."""
    import types
    from recuperador.core import discos
    from test_imagen_fases import DiscoSimulado, _disco

    reloj = types.SimpleNamespace(t=0.0)
    monkeypatch.setattr(discos, "time", types.SimpleNamespace(monotonic=lambda: reloj.t))

    class Lento(DiscoSimulado):
        def leer(self, pos, n):
            reloj.t += t_bloque if n > 4096 else t_sector
            return super().leer(pos, n)

    datos = random.Random(3).randbytes(1024 * 1024) * mb
    avisos: list[tuple[float, float, str]] = []
    res = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=Lento(datos, malos=malos),
                              progreso=lambda f, t: avisos.append((reloj.t, f, t)))
    assert sorted(res["sectores_malos"]) == sorted(malos)
    return avisos, reloj.t


def _estimaciones(avisos, fin):
    """Lo que diria el estimador cada segundo si el trabajo fuera solo la copia:
    [(segundo, faltan de verdad, estimado)]."""
    from recuperador.servicio import utiles
    e = utiles.Estimador()
    e.reiniciar(0.0)
    salida, i = [], 0
    for s in range(1, int(fin)):
        while i < len(avisos) and avisos[i][0] <= s:
            e.anotar(avisos[i][0], avisos[i][1])
            i += 1
        salida.append((s, fin - s, e.restante(float(s))))
    return salida


@pytest.mark.parametrize("malos", [set(range(8000, 8040)) | {2000, 30000},      # 3 zonas, 42 sectores
                                   set(range(5000, 8000)) | {300}],             # una zona muerta de 1.5 MB
                         ids=["sectores sueltos", "zona muerta"])
def test_tiempo_restante_con_zonas_danadas_no_dice_disparates(monkeypatch, tmp_path, malos):
    avisos, fin_copia = _copia_con_reloj(monkeypatch, tmp_path, malos)
    assert fin_copia > 60                                    # las zonas dañadas pesan mucho mas que el resto
    fr = [f for _, f, _ in avisos]
    assert fr == sorted(fr) and fr[-1] == 1.0
    # la barra tiene que moverse tambien mientras se repasan las zonas dañadas (pasos 2 a 4)
    pasos = [f for _, f, t in avisos if "paso 1 de 4" not in t and "terminado" not in t]
    assert pasos and max(pasos) - min(pasos) > 0.3, (min(pasos), max(pasos))
    fallos = []
    for s, verdad, est in _estimaciones(avisos, fin_copia):
        if est is None:
            continue
        if est > 3 * verdad + 45 or est < verdad / 3 - 15:
            fallos.append((s, round(verdad), round(est)))
    assert not fallos, fallos


def test_tiempo_restante_tarjeta_sana_sigue_dando_cifra(monkeypatch, tmp_path):
    avisos, fin_copia = _copia_con_reloj(monkeypatch, tmp_path, set(), mb=40)
    lista = _estimaciones(avisos, fin_copia)
    dichas = [(s, v, e) for s, v, e in lista if e is not None]
    assert len(dichas) > len(lista) // 2
    assert all(v / 2 - 5 <= e <= 2 * v + 5 for s, v, e in dichas), dichas[:5]


# --------------------------------------------------------------------------
# Copia: registro de sectores ilegibles y textos
# --------------------------------------------------------------------------

def test_registro_de_una_copia_anterior_no_confunde(tmp_path):
    from recuperador.core import discos, recuperacion
    from test_imagen_fases import DiscoSimulado, _disco
    datos = random.Random(5).randbytes(1024 * 1024)
    img = tmp_path / "imagen_disco.img"
    discos.crear_imagen(_disco(datos), img, lector=DiscoSimulado(datos, malos={100}))
    viejo = (tmp_path / "imagen_disco.img.log").read_text(encoding="utf-8")
    img.unlink()
    (tmp_path / "imagen_disco.img.map").unlink()
    res = discos.crear_imagen(_disco(datos), img, lector=DiscoSimulado(datos, malos={900, 901}))
    assert res["sectores_malos"] == [900, 901]
    assert recuperacion._leer_registro(img) == [(900, 901)]
    # el registro viejo no se pisa: se aparta con otro nombre
    otros = [p for p in tmp_path.iterdir() if p.name.startswith("imagen_disco.img.log.")]
    assert len(otros) == 1 and otros[0].read_text(encoding="utf-8") == viejo


def test_textos_del_motor_de_copia_de_tu():
    import ast
    import re
    de_usted = re.compile(r"\b(pruebe|elija|el[ií]jalo|compruebe|vuelva|aporte|seleccione|espere|conecte|"
                          r"intente|inténtelo|cierre el|abra el|ábralo|pulse)\b", re.I)
    for nombre in ("discos.py", "recuperacion.py", "seguridad.py", "firmas.py", "sistema_archivos.py",
                   "reparar_imagen.py"):
        arbol = ast.parse((RAIZ / "recuperador" / "core" / nombre).read_text(encoding="utf-8"))
        documentacion = set()
        for n in ast.walk(arbol):
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body:
                primero = n.body[0]
                if isinstance(primero, ast.Expr) and isinstance(primero.value, ast.Constant):
                    documentacion.add(id(primero.value))
        for n in ast.walk(arbol):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in documentacion:
                assert not de_usted.search(n.value), f"trato de usted en {nombre}: {n.value!r}"


def test_disco_de_tamano_cero_se_explica_sin_prefijo_de_error_inesperado(tmp_path):
    import pytest
    from recuperador.core import discos
    from recuperador.core.tipos import Disco
    from recuperador.servicio import utiles
    with pytest.raises(Exception) as e:
        discos.crear_imagen(Disco(numero=7, nombre="Lector", tam=0, letras=[], removible=True),
                            tmp_path / "c.img")
    texto = utiles.mensaje_llano(e.value)
    assert "tamaño cero" in texto and "no esperábamos" not in texto
    assert not (tmp_path / "c.img").exists()


# --------------------------------------------------------------------------
# Recuperacion: fotos que caen en una zona ilegible, archivos de ayuda y avance
# --------------------------------------------------------------------------

def _foto_camara(semilla: int) -> bytes:
    from test_recuperacion import hacer_exif, hacer_jpeg as hj
    return hj(semilla, 640, 480, exif=hacer_exif(miniatura=hj(5, 160, 120)))


def test_fotos_que_empiezan_en_zona_ilegible_dejan_fila(tmp_path):
    import test_rescate_fotos as T
    from recuperador.core.tipos import FALLO
    fotos = [_foto_camara(i) for i in range(1, 30)]
    img, pos = T.tarjeta(*fotos)
    ini = pos[12] // 512
    malos = list(range(ini, ini + 3000))
    cubiertas = [i + 1 for i, p in enumerate(pos) if pos[12] <= p < pos[12] + 3000 * 512]
    assert len(cubiertas) >= 3
    datos = bytearray(img)
    datos[pos[12]: pos[12] + 3000 * 512] = bytes(3000 * 512)      # como queda la copia: ceros
    ruta = tmp_path / "t.img"
    ruta.write_bytes(datos)
    informe: dict = {}
    res = recuperar(ruta, tmp_path / "sal", sectores_malos=malos, informe=informe)
    perdidas = {Path(r.origen).name: r for r in res if r.salida is None and r.estado == FALLO}
    for n in cubiertas:
        nombre = f"DSCN{n:04d}.JPG"
        assert nombre in perdidas, (nombre, sorted(perdidas))
        assert "zona de la tarjeta que no se pudo leer" in perdidas[nombre].detalle
        assert nombre in perdidas[nombre].detalle and perdidas[nombre].tipo == "JPG"
    # las que si salieron no se dan ademas por perdidas
    salvadas = {r.salida.name.upper() for r in res if r.salida is not None}
    assert not (set(perdidas) & salvadas)
    assert informe["perdidos_en_zonas_ilegibles"] == len(perdidas) == len(cubiertas)


def test_sin_zonas_ilegibles_no_se_inventan_perdidas(tmp_path):
    import test_rescate_fotos as T
    img, _pos = T.tarjeta(*[_foto_camara(i) for i in range(1, 6)])
    ruta = tmp_path / "t.img"
    ruta.write_bytes(img)
    res = recuperar(ruta, tmp_path / "sal")
    assert len(res) == 5 and all(r.estado == OK for r in res)


def _tarjeta_con_ayudas(tmp_path):
    import test_rescate_fotos as T
    a, b, c, d, e = (_foto_camara(s) for s in (1, 2, 3, 4, 6))
    img, _pos = T.tarjeta(a, b[: len(b) // 2], T.sin_tablas(c), d, T.sin_tablas(e, solo_huffman=True))
    ruta = tmp_path / "tarjeta.img"
    ruta.write_bytes(img)
    return ruta


def test_el_resumen_no_cuenta_los_archivos_de_ayuda_como_fotos(tmp_path):
    from recuperador.servicio import utiles
    entregados = []
    res = recuperar(_tarjeta_con_ayudas(tmp_path), tmp_path / "sal", al_resultado=entregados.append)
    nombres = [r.salida.name for r in res if r.salida is not None]
    assert any("_vista" in n for n in nombres)                # hay archivos de ayuda de verdad
    assert len(res) > 5
    assert utiles.resumen(res) == "5 fotos recuperadas; 3 parciales"
    # y cada archivo de ayuda llega a la tabla DESPUES de la foto a la que pertenece
    orden = [r.salida.name for r in entregados if r.salida is not None]
    for i, n in enumerate(orden):
        for sufijo in ("_vista", "_arreglada"):
            if sufijo in n:
                foto = n.split(sufijo)[0].upper()
                antes = [x.upper() for x in orden[:i]]
                assert any(x.startswith(foto + ".") for x in antes), (n, orden)
    assert sorted(id(r) for r in entregados) == sorted(id(r) for r in res)


def test_el_avance_de_recuperar_no_retrocede(tmp_path):
    avisos = []
    recuperar(_tarjeta_con_ayudas(tmp_path), tmp_path / "sal", progreso=lambda f, t: avisos.append((f, t)))
    assert any("inicio dañado" in t for _, t in avisos)        # hubo paso final de arreglo
    fr = [f for f, _ in avisos]
    assert fr == sorted(fr), [(round(f, 3), t) for f, t in avisos if "inicio" in t or f >= 0.98]
    assert fr[-1] == 1.0


# --------------------------------------------------------------------------
# Video: un AVI sano con escenas oscuras no esta dañado; un hueco de verdad si
# --------------------------------------------------------------------------

def _avi(salida: Path, filtro: str, *extra: str) -> Path:
    import subprocess
    import imageio_ffmpeg
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", filtro,
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                        "-shortest", "-c:v", "mjpeg", "-q:v", "4", "-c:a", "pcm_s16le", "-ac", "1",
                        *extra, str(salida)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return salida


_OSCURO = ("testsrc2=s=640x480:r=30:d=4,noise=alls=20:allf=t[a];color=black:s=640x480:r=30:d=2[b];"
           "[a][b]concat=n=2:v=1:a=0")


def test_video_sano_con_escena_negra_no_se_da_por_danado(tmp_path):
    from recuperador.core import reparar_video as rv
    from recuperador.core.tipos import OK as BIEN
    ruta = _avi(tmp_path / "oscuro.avi", _OSCURO)
    d = rv.medir_dano(ruta)
    assert d.cuadros_totales == 180
    assert d.cuadros_danados == 0, rv.describir_dano(d)
    assert rv.describir_dano(d)[0] == BIEN
    res = rv.reparar_video(ruta, tmp_path / "sal")
    assert res.estado == BIEN and "sustituy" not in res.detalle, res.detalle


@pytest.mark.parametrize("tablas", [(), ("-huffman", "default")], ids=["tablas propias", "tablas normales"])
def test_hueco_de_un_sector_en_un_cuadro_se_sigue_detectando(tmp_path, tablas):
    from recuperador.core import reparar_video as rv
    from test_dano_video import _trozos_video
    ruta = _avi(tmp_path / "v.avi", _OSCURO, *tablas)
    datos = bytearray(ruta.read_bytes())
    video = _trozos_video(bytes(datos), ruta)
    elegidos = list(range(5, 120, 10))                      # cuadros con imagen (no los negros)
    for k in elegidos:
        pos, tam = video[k]
        a = (pos + tam // 2) // 512 * 512                   # un sector entero, como al copiar la tarjeta
        assert pos + 1024 < a and a + 512 < pos + tam - 1024
        datos[a: a + 512] = bytes(512)
    roto = tmp_path / "roto.avi"
    roto.write_bytes(datos)
    d = rv.medir_dano(roto)
    assert d.cuadros_danados == len(elegidos), (d.cuadros_danados, len(elegidos))
