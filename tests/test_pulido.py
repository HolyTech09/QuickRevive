"""Pulido de textos: trato de tú y acentos en el motor de video, texto corto para el
índice dañado, OK tras sustituir pocos cuadros, tuberías de ffmpeg cerradas, tipo en
llano, tamaños y tiempo restante.

Los videos se fabrican con ffmpeg en tmp_path.
"""
from __future__ import annotations

import gc
import re
import subprocess
import sys
import warnings
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

import imageio_ffmpeg
import pytest

from recuperador.core import reparar_video as rv
from recuperador.core.tipos import FALLO, OK, PARCIAL
from recuperador.servicio import utiles

FF = imageio_ffmpeg.get_ffmpeg_exe()
CUADROS = 600            # 20 s a 30 cuadros por segundo
GB = 1024 ** 3


# --------------------------------------------------------------------------
# 1. Textos: trato de tú, acentos, sin repeticiones
# --------------------------------------------------------------------------

_DE_USTED = re.compile(r"\b(pruebe|elija|el[ií]jalo|compruebe|vuelva|aporte|seleccione|espere|conecte|"
                       r"intente|cierre el|abra el|pulse)\b", re.I)
_SIN_ACENTO = re.compile(r"\b(esta (vac|dañ|cort|bien|grab|demasiado)|vacio|camara|grabacion|indice|"
                         r"imagenes|tambien|termino de|ningun |encontro|recomprimio|reproduccion|"
                         r"duracion|reparacion|intentara|recuperara|podria|habia|ultimo|perdio)", re.I)


def _textos_de(ruta: Path) -> list[str]:
    """Cadenas de texto del archivo que no son documentacion (las que puede ver la persona)."""
    import ast
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    documentacion = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.Module, ast.ClassDef, ast.FunctionDef)) and nodo.body:
            primero = nodo.body[0]
            if isinstance(primero, ast.Expr) and isinstance(primero.value, ast.Constant):
                documentacion.add(id(primero.value))
    return [n.value for n in ast.walk(arbol)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in documentacion]


@pytest.mark.parametrize("archivo", ["core/reparar_video.py", "core/convertir.py", "core/diagnostico.py",
                                     "servicio/trabajos.py", "servicio/utiles.py", "web/puente.py"])
def test_textos_de_tu_y_con_acentos(archivo):
    for texto in _textos_de(RAIZ / "recuperador" / archivo):
        assert not _DE_USTED.search(texto), f"trato de usted en {archivo}: {texto!r}"
        assert not _SIN_ACENTO.search(texto), f"falta un acento en {archivo}: {texto!r}"


def test_mensajes_del_motor_de_video_en_espanol_claro(tmp_path):
    vacio = tmp_path / "vacio.avi"
    vacio.write_bytes(b"")
    assert rv.reparar_video(vacio, tmp_path / "s").detalle == "El archivo no existe o está vacío."
    assert rv.diagnosticar_video(vacio).problemas == ["El archivo no existe o está vacío."]
    algo = tmp_path / "algo.avi"
    algo.write_bytes(b"RIFF" + bytes(64))
    r = rv.convertir_video(algo, tmp_path / "s", "DOCX")
    assert r.estado == FALLO and r.detalle == "Formato de salida no admitido. Elige uno de: MP4, MKV, AVI, MOV."
    r = rv.convertir_video(algo, tmp_path / "s", "MP4")
    assert r.estado == FALLO and "prueba antes a repararlo" in r.detalle and "está dañado" in r.detalle


def _indice_danado() -> rv.DanoVideo:
    """Como los videos largos de la Nikon: 25 min, 22 cuadros dañados y un índice que
    hace que los reproductores se paren a los 5 minutos y medio."""
    return rv.DanoVideo(legible=True, exacto=True, cuadros_totales=45001, cuadros_danados=22, fps=30.0,
                        ancho=640, alto=480, duracion=45001 / 30, esperada=45001 / 30, reproducible=328.0,
                        instantes=[25.0])


def test_indice_danado_dice_la_duracion_una_sola_vez():
    estado, detalle = rv.describir_dano(_indice_danado())
    assert estado == PARCIAL
    assert detalle == ("25.0 min · índice dañado: ahora solo se ven 5.5 min; al repararlo se verá entero. "
                       "22 de 45,001 cuadros dañados (0.05%).")
    assert detalle.count("25.0 min") == 1 and detalle.count("5.5 min") == 1
    # sin cuadros dañados no se inventa ninguna cifra
    d = _indice_danado()
    d.cuadros_danados, d.instantes = 0, []
    assert rv.describir_dano(d) == (
        PARCIAL, "25.0 min · índice dañado: ahora solo se ven 5.5 min; al repararlo se verá entero.")


def test_indice_danado_es_corto():
    """Sin fuentes de por medio: el texto del caso real no pasa de 120 letras (antes, 285)."""
    assert len(rv.describir_dano(_indice_danado())[1]) <= 120


def test_sugerencia_corta_cuando_el_indice_esta_danado(monkeypatch, tmp_path):
    """El diagnostico no repite «al repararlo…»: el detalle ya lo dice."""
    archivo = tmp_path / "v.mkv"
    archivo.write_bytes(bytes([0x1A, 0x45, 0xDF, 0xA3]) + bytes(64))        # firma de MKV
    monkeypatch.setattr(rv, "medir_dano", lambda *a, **k: _indice_danado())
    d = rv.diagnosticar_video(archivo)
    assert not d.sano and d.reparable and len(d.problemas) == 1
    assert d.sugerencia == "Cada cuadro dañado se cambia por el anterior."
    sin_cuadros = _indice_danado()
    sin_cuadros.cuadros_danados, sin_cuadros.instantes = 0, []
    monkeypatch.setattr(rv, "medir_dano", lambda *a, **k: sin_cuadros)
    assert rv.diagnosticar_video(archivo).sugerencia == ""


# --------------------------------------------------------------------------
# 2 y 3. Reparar: OK tras sustituir pocos cuadros; tuberias de ffmpeg cerradas
# --------------------------------------------------------------------------

def _crear_avi(salida: Path) -> Path:
    r = subprocess.run([FF, "-hide_banner", "-nostdin", "-y", "-v", "error",
                        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                        "-t", str(CUADROS / 30), "-c:v", "mjpeg", "-q:v", "4", "-c:a", "pcm_s16le", "-ac", "1",
                        str(salida)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return salida


def _danar(origen: Path, destino: Path, cuadros: list[int]) -> Path:
    """Copia con esos cuadros estropeados por dentro (la estructura del video queda intacta)."""
    datos = bytearray(origen.read_bytes())
    avi = rv._leer_avi(origen)
    trozos, perdidos, cortado = rv._recorrer_avi(bytes(datos), avi, len(datos), None)
    assert not perdidos and not cortado
    video = [(pos, tam) for cc, pos, tam in trozos if cc[2:] == b"dc"]
    assert len(video) == CUADROS
    for k in cuadros:
        pos, tam = video[k]
        datos[pos + tam // 2: pos + tam // 2 + 64] = b"\xff" * 64
    destino.write_bytes(datos)
    return destino


@pytest.fixture(scope="module")
def avi_sano(tmp_path_factory) -> Path:
    return _crear_avi(tmp_path_factory.mktemp("pulido") / "sano.avi")


def test_pocos_cuadros_sustituidos_es_ok_y_lo_dice(avi_sano, tmp_path):
    roto = _danar(avi_sano, tmp_path / "roto.avi", [40, 300, 301])
    assert rv.describir_dano(rv.medir_dano(roto))[0] == PARCIAL        # antes de reparar no esta bien
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == OK, r.detalle
    assert r.detalle.startswith("Se sustituyeron 3 cuadros dañados por el cuadro anterior (0.50% del video)"), r.detalle
    assert "Dura 20 segundos y se reproduce entero." in r.detalle and "sin recomprimir" in r.detalle
    assert "Video reparado" not in r.detalle                            # no se repite lo mismo dos veces
    d = rv.medir_dano(r.salida)                                         # y es verdad: medido de nuevo, 0 dañados
    assert (d.cuadros_totales, d.cuadros_danados) == (CUADROS, 0)
    assert rv.describir_dano(d)[0] == OK

    uno = _danar(avi_sano, tmp_path / "uno.avi", [123])
    r = rv.reparar_video(uno, tmp_path / "out")
    assert r.estado == OK and r.detalle.startswith("Se sustituyó 1 cuadro dañado por el cuadro anterior"), r.detalle


def test_un_tramo_largo_sustituido_sigue_siendo_parcial(avi_sano, tmp_path):
    """Dos segundos seguidos de imagen congelada no son «pocos cuadros»: no se da por completo."""
    roto = _danar(avi_sano, tmp_path / "tramo.avi", list(range(200, 260)))
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL, r.detalle
    assert "Se sustituyeron 60 cuadros dañados" in r.detalle and "ese tramo del original se perdió" in r.detalle


def test_resultado_que_no_mide_limpio_no_es_ok(avi_sano, tmp_path, monkeypatch):
    """Sin la comprobacion del resultado (0 dañados, se reproduce entero) no hay OK."""
    roto = _danar(avi_sano, tmp_path / "roto.avi", [40])
    de_verdad = rv.medir_dano

    def medir(ruta, *a, **k):
        d = de_verdad(ruta, *a, **k)
        if Path(ruta).parent.name.startswith(".reparando_"):
            d.cuadros_danados = 1                       # como si al resultado le quedara un cuadro malo
        return d

    monkeypatch.setattr(rv, "medir_dano", medir)
    r = rv.reparar_video(roto, tmp_path / "out")
    assert r.estado == PARCIAL and "todavía tiene algún fallo" in r.detalle, r.detalle


def test_cuando_se_pierde_un_tramo(avi_sano):
    """La regla que separa «cuadros sueltos» de «un tramo perdido», sin videos."""
    video = list(range(1000))

    def plan(malos, sin_datos=(), sin_contar=0):
        trozos = [(b"00dc", -1 if k in sin_datos else 100 + k, 50) for k in video]
        return rv._PlanAvi(trozos, video, sorted(malos), False, sin_contar)

    assert not rv._pierde_tramo(plan([]), 30.0)
    assert not rv._pierde_tramo(plan([5, 400, 401, 900]), 30.0)            # sueltos
    assert not rv._pierde_tramo(plan([7], sin_datos=[7]), 30.0)            # un cuadro con la etiqueta rota
    assert rv._pierde_tramo(plan([7, 8], sin_datos=[7, 8]), 30.0)          # tramo ilegible (con su sonido)
    assert rv._pierde_tramo(plan([5], sin_contar=4096), 30.0)              # se perdieron datos que no eran imagen
    assert rv._pierde_tramo(plan(range(100, 131)), 2000.0)                 # mas del 2 % del video
    assert rv._pierde_tramo(plan(range(100, 112)), 10.0)                   # mas de un segundo seguido
    assert not rv._pierde_tramo(plan(range(100, 110)), 10.0)


def test_ffmpeg_no_deja_tuberias_abiertas(avi_sano, tmp_path):
    roto = _danar(avi_sano, tmp_path / "roto.avi", [10])
    gc.collect()
    with warnings.catch_warnings(record=True) as avisos_py:
        warnings.simplefilter("always")
        assert rv._contar_legibles(avi_sano, None) == CUADROS
        assert rv.medir_dano(roto).cuadros_danados == 1
        assert rv.diagnosticar_video(avi_sano).sano
        assert rv.reparar_video(roto, tmp_path / "out").salida is not None
        assert rv.convertir_video(avi_sano, tmp_path / "out", "MKV").estado == OK
        gc.collect()
    sin_cerrar = [str(a.message) for a in avisos_py if issubclass(a.category, ResourceWarning)]
    assert not sin_cerrar, sin_cerrar


def test_ffmpeg_cancelado_tampoco_deja_tuberias(avi_sano, tmp_path):
    from recuperador.core.tipos import Cancelado, Cancelador
    cancel = Cancelador()
    gc.collect()
    with warnings.catch_warnings(record=True) as avisos_py:
        warnings.simplefilter("always")
        with pytest.raises(Cancelado):
            rv.convertir_video(avi_sano, tmp_path / "out", "MP4", progreso=lambda f, m: cancel.cancelar(),
                               cancel=cancel)
        gc.collect()
    assert not [a for a in avisos_py if issubclass(a.category, ResourceWarning)]
    assert not list((tmp_path / "out").iterdir())            # y no quedan restos


# --------------------------------------------------------------------------
# 4. Tipo en llano y tamaños
# --------------------------------------------------------------------------

def test_tipo_llano():
    assert [utiles.tipo_llano(t) for t in ("JPG", "nef", ".AVI", "MP4", "WAV", "ZIP", "", "DESCONOCIDO", "?")] == \
        ["Foto", "Foto", "Video", "Video", "Sonido", "ZIP", "?", "?", "?"]
    assert utiles.tipo_con_extension("JPG") == "Foto (JPG)"
    assert utiles.tipo_con_extension("avi") == "Video (AVI)"
    assert utiles.tipo_con_extension("ZIP") == "ZIP"


def test_tamanos_con_dos_decimales_en_gb():
    assert utiles.tam_legible(int(1.59 * GB)) == "1.59 GB"
    assert utiles.tam_legible(int(3.9 * GB)) == "3.90 GB"
    assert utiles.tam_legible(1000204886016) == "931.51 GB"
    assert utiles.tam_legible(3 * 1024 ** 4) == "3.00 TB"
    # por debajo del GB, como antes
    assert utiles.tam_legible(1536) == "1.5 KB" and utiles.tam_legible(5 * 1024 ** 2) == "5.0 MB"
    assert utiles.tam_legible(700 * 1024 ** 2) == "700 MB" and utiles.tam_legible(12) == "12 B"


# --------------------------------------------------------------------------
# 5. Tiempo restante
# --------------------------------------------------------------------------

def test_estimador_no_miente_al_principio():
    e = utiles.Estimador()
    assert e.restante(0.0) is None                           # sin empezar
    e.reiniciar(100.0)
    for t in range(1, 9):                                    # 8 s de trabajo: todavia no hay base
        e.anotar(100.0 + t, t * 0.02)
        assert e.restante(100.0 + t) is None
    e.anotar(112.0, 0.24)                                    # 12 s y un 24 %: 2 % por segundo
    assert e.restante(112.0) == pytest.approx(38.0, abs=1.0)


def test_estimador_sin_avance_no_dice_nada():
    e = utiles.Estimador()
    e.reiniciar(0.0)
    for t in range(1, 30):
        e.anotar(float(t), 0.0)                              # la barra no se ha movido
    assert e.restante(30.0) is None
    e.anotar(31.0, 0.005)                                    # menos del 1 %: no hay ritmo que medir
    assert e.restante(31.0) is None
    for t in range(32, 60):
        e.anotar(float(t), 0.005 + (t - 31) * 0.01)
    assert e.restante(59.5) is not None
    assert e.restante(59.5 + 60) is None                     # un minuto sin noticias: ya no se sabe
    e.anotar(200.0, 1.0)
    assert e.restante(200.0) is None                         # terminado


def test_estimador_sigue_el_ritmo_reciente():
    e = utiles.Estimador()
    e.reiniciar(0.0)
    for t in range(1, 61):                                   # primer minuto rapido: llega al 50 %
        e.anotar(float(t), t / 120)
    for t in range(61, 181):                                 # despues va diez veces mas lento
        e.anotar(float(t), 0.5 + (t - 60) / 1200)
    # quedan 40 puntos a 1/12 de punto por segundo: unos 8 minutos (no los 2 del promedio)
    assert e.restante(180.0) == pytest.approx(480.0, rel=0.1)
    e.anotar(181.0, 0.0)                                     # otro trabajo: se empieza de cero
    assert e.restante(182.0) is None


def test_texto_del_tiempo_restante():
    assert utiles.texto_restante(None) == ""
    assert utiles.texto_restante(20) == "falta menos de 1 min"
    assert utiles.texto_restante(70) == "falta alrededor de 1 min"
    assert utiles.texto_restante(200) == "faltan unos 3 min"
    assert utiles.texto_restante(45 * 60) == "faltan unos 45 min"
    assert utiles.texto_restante(3 * 3600) == "faltan unas 3 h"


