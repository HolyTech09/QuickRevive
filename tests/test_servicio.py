"""Logica de la aplicacion sin ventana (recuperador.servicio): resumenes, filtros, mensajes,
tiempo restante y los trabajos de recuperar con una tarjeta simulada.

Antes vivian en las pruebas de la ventana Qt; aqui se prueban con un `ctx` minimo, el
mismo contrato que usa la interfaz web (recuperador.web.puente.ContextoWeb).
"""
from __future__ import annotations

import errno
import random
import sys
import time
import types
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
for _p in (str(RAIZ), str(RAIZ / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from recuperador.core import discos  # noqa: E402
from recuperador.core import recuperacion as recuperacion_real  # noqa: E402
from recuperador.core.tipos import (  # noqa: E402
    FALLO, OK, PARCIAL, Cancelador, Disco, ResultadoArchivo,
)
from recuperador.servicio import trabajos, utiles  # noqa: E402
from test_imagen_fases import DiscoSimulado  # noqa: E402
from test_recuperacion import hacer_jpeg  # noqa: E402
import test_rescate_fotos as T  # noqa: E402


class CtxSimple:
    """El `ctx` que reciben las funciones de recuperador.servicio.trabajos, sin ventana.

    Guarda cada aviso de progreso como (instante, fraccion, texto); `reloj` permite
    medir con un reloj simulado.
    """

    INTERVALO = 0.04  # segundos minimos entre dos avisos de progreso

    def __init__(self, reloj=None) -> None:
        self._reloj = reloj or time.monotonic
        self.cancel = Cancelador()
        self.notas: list[str] = []
        self.avisos: list[tuple[float, float, str]] = []
        self.elementos: list = []
        self.resultados: list[ResultadoArchivo] = []
        self._ultimo = 0.0

    def progreso(self, fraccion: float, mensaje: str) -> None:
        ahora = self._reloj()
        try:
            f = min(1.0, max(0.0, float(fraccion)))
        except (TypeError, ValueError):
            f = 0.0
        if f >= 1.0 or ahora - self._ultimo >= self.INTERVALO:
            self._ultimo = ahora
            self.avisos.append((ahora, f, str(mensaje)))

    def tramo(self, inicio: float, fin: float, prefijo: str = ""):
        def cb(f: float, m: str) -> None:
            try:
                f = min(1.0, max(0.0, float(f)))
            except (TypeError, ValueError):
                f = 0.0
            self.progreso(inicio + (fin - inicio) * f * 0.999, f"{prefijo}{m}")
        return cb

    def emitir(self, objeto) -> None:
        self.elementos.append(objeto)

    def resultado(self, res: ResultadoArchivo) -> None:
        self.resultados.append(res)

    def nota(self, texto: str) -> None:
        self.notas.append(texto)


# --------------------------------------------------------------------------
# Resumen, filtro de tipos y mensajes en español llano
# --------------------------------------------------------------------------

def test_resumen_en_espanol_llano():
    def r(tipo, estado):
        return ResultadoArchivo("x", None if estado == FALLO else Path("a"), tipo, estado)

    lote = [r("JPG", OK)] * 114 + [r("JPG", PARCIAL)] * 2 + [r("AVI", OK)] * 7
    assert utiles.resumen(lote) == "116 fotos y 7 videos recuperados; 2 parciales"
    assert utiles.resumen([r("JPG", OK)], "reparad") == "1 foto reparada"
    assert utiles.resumen([r("MP4", OK), r("JPG", FALLO)], "convertid") == \
        "1 video convertido; 1 no se pudo salvar"
    assert utiles.resumen([r("JPG", FALLO)]) == "No se pudo salvar ningún archivo; 1 no se pudo salvar"
    assert utiles.resumen([]) == "No se encontró ningún archivo"
    assert utiles.tam_legible(1536) == "1.5 KB"


def test_filtro_de_tipos():
    disponibles = ["JPG", "PNG", "AVI", "MP4", "WAV"]
    assert trabajos.tipos_para_filtro("fotos", disponibles) == ["JPG", "PNG"]
    assert trabajos.tipos_para_filtro("videos", disponibles) == ["AVI", "MP4"]
    assert trabajos.tipos_para_filtro("todo", disponibles) is None


def test_todo_tipo_recuperable_cae_en_fotos_o_videos():
    todos = list(recuperacion_real.TIPOS_RECUPERABLES)
    fotos = trabajos.tipos_para_filtro("fotos", todos)
    videos = trabajos.tipos_para_filtro("videos", todos)
    fuera = [t for t in todos if t not in fotos and t not in videos]
    assert sorted(fuera) == sorted(recuperacion_real._SOLO_SONIDO), fuera     # solo el sonido queda fuera
    assert "AVIF" in fotos and not set(fotos) & set(videos)
    assert utiles.clase_de("AVIF") == "foto"
    assert utiles.resumen([ResultadoArchivo("cluster 5", Path("a.avif"), "AVIF", OK)]) == "1 foto recuperada"


@pytest.mark.skipif(sys.platform != "win32", reason="codigos de error de Windows")
def test_mensaje_llano_traduce_errores_de_windows():
    ingles = "The filename, directory name, or volume label syntax is incorrect"
    e = OSError(errno.EINVAL, ingles, r"C:\sal\a<b>?", 123)
    texto = utiles.mensaje_llano(e)
    assert "caracteres que Windows no admite" in texto and "syntax" not in texto and "WinError" not in texto
    e = OSError(errno.ENOENT, "The system cannot find the path specified", r"Q:\nada", 3)
    assert "No se encontró la carpeta" in utiles.mensaje_llano(e)
    assert "cannot find" not in utiles.mensaje_llano(e)
    # un OSError generico de Windows tampoco se pega en ingles
    e = OSError(errno.EIO, "The request could not be performed because of an I/O device error", None, 1117)
    assert "device error" not in utiles.mensaje_llano(e)
    # lo que lanza el propio programa (ya en llano) se respeta
    assert utiles.mensaje_llano(OSError("La tarjeta se desconectó durante la copia.")) == \
        "La tarjeta se desconectó durante la copia."


# --------------------------------------------------------------------------
# Recuperar de una tarjeta simulada
# --------------------------------------------------------------------------

def _tarjeta(n=12):
    img, pos = T.tarjeta(*[hacer_jpeg(i, 640, 480) for i in range(1, n + 1)])
    return img, pos


def _disco(img) -> Disco:
    return Disco(numero=9, nombre="Lector SD", tam=len(img), letras=["Q:"], removible=True)


def test_tras_una_desconexion_la_copia_continua_al_repetir(monkeypatch, tmp_path):
    img, _pos = _tarjeta()
    sim = DiscoSimulado(img, desconecta_tras=40)
    monkeypatch.setattr(discos, "_LectorDisco", lambda disco, limite=None: sim)
    salida = tmp_path / "salida"

    c1 = CtxSimple()
    with pytest.raises(discos.TarjetaDesconectada):
        trabajos.trabajo_recuperar(c1, _disco(img), salida)
    a_medias = salida / "imagen_disco.img"
    assert a_medias.exists() and (salida / "imagen_disco.img.map").exists()
    notas = " ".join(c1.notas)
    assert "imagen_disco.img" in notas and "misma carpeta" in notas, notas

    sim.reconectar()
    antes = sim.intentos
    c2 = CtxSimple()
    trabajos.trabajo_recuperar(c2, _disco(img), salida)
    assert sorted(p.name for p in salida.glob("imagen_disco*.img")) == ["imagen_disco.img"]
    assert a_medias.read_bytes() == img
    assert sim.intentos - antes < len(img) // discos.BLOQUE_COPIA      # no se releyo todo
    notas = " ".join(c2.notas)
    assert "continu" in notas and "imagen_disco.img" in notas, notas
    fotos = [r for r in c2.resultados if r.estado == OK]
    assert len(fotos) == 12


def test_copia_a_medias_de_otra_tarjeta_no_se_mezcla(monkeypatch, tmp_path):
    img, _pos = _tarjeta()
    sim = DiscoSimulado(img, desconecta_tras=40)
    monkeypatch.setattr(discos, "_LectorDisco", lambda disco, limite=None: sim)
    salida = tmp_path / "salida"
    with pytest.raises(discos.TarjetaDesconectada):
        trabajos.trabajo_recuperar(CtxSimple(), _disco(img), salida)
    viejo = (salida / "imagen_disco.img").read_bytes()
    mapa_viejo = (salida / "imagen_disco.img.map").read_bytes()

    otra = bytes(random.Random(9).randbytes(len(img)))       # otra tarjeta del mismo tamaño
    sim2 = DiscoSimulado(otra)
    monkeypatch.setattr(discos, "_LectorDisco", lambda disco, limite=None: sim2)
    c = CtxSimple()
    trabajos.trabajo_recuperar(c, _disco(otra), salida)
    assert (salida / "imagen_disco_1.img").read_bytes() == otra
    assert (salida / "imagen_disco.img").read_bytes() == viejo
    assert (salida / "imagen_disco.img.map").read_bytes() == mapa_viejo
    assert "continu" not in " ".join(c.notas)


def test_la_nota_cuenta_zonas_y_no_sectores(monkeypatch, tmp_path):
    img, pos = _tarjeta()
    malos = set(range(pos[6] // 512 + 20, pos[6] // 512 + 20 + 300)) | {pos[2] // 512 + 9}
    sim = DiscoSimulado(img, malos=malos)
    monkeypatch.setattr(discos, "_LectorDisco", lambda disco, limite=None: sim)
    c = CtxSimple()
    trabajos.trabajo_recuperar(c, _disco(img), tmp_path / "salida")
    notas = " ".join(c.notas)
    assert "2 zonas de la tarjeta no se pudieron leer" in notas, notas
    assert "301 zonas" not in notas
    assert utiles.tam_legible(301 * 512) in notas


def test_la_nota_con_una_sola_zona(monkeypatch, tmp_path):
    img, pos = _tarjeta()
    sim = DiscoSimulado(img, malos={pos[2] // 512 + 9, pos[2] // 512 + 10})
    monkeypatch.setattr(discos, "_LectorDisco", lambda disco, limite=None: sim)
    c = CtxSimple()
    trabajos.trabajo_recuperar(c, _disco(img), tmp_path / "salida")
    assert "1 zona de la tarjeta no se pudo leer" in " ".join(c.notas), c.notas


# --------------------------------------------------------------------------
# Tiempo restante
# --------------------------------------------------------------------------

def test_tiempo_restante_del_trabajo_entero_con_tarjeta_danada(monkeypatch, tmp_path):
    """El Estimador, alimentado con los avisos de un trabajo_recuperar real (copia + busqueda)
    sobre una tarjeta con zonas malas y un reloj simulado, no dice disparates."""
    img, pos = _tarjeta(29)
    s20, s5, s8 = pos[20] // 512, pos[5] // 512, pos[8] // 512
    malos = set(range(s20, s20 + 40)) | {s5 + 100, s8 + 50}
    reloj = types.SimpleNamespace(t=0.0)
    falso = types.SimpleNamespace(monotonic=lambda: reloj.t)
    monkeypatch.setattr(discos, "time", falso)
    monkeypatch.setattr(trabajos, "time", falso)

    class Lento(DiscoSimulado):
        def leer(self, p, n):
            reloj.t += 0.07 if n > 4096 else 0.25
            return super().leer(p, n)

    sim = Lento(img, malos=malos)
    monkeypatch.setattr(discos, "_LectorDisco", lambda disco, limite=None: sim)
    c = CtxSimple(reloj=lambda: reloj.t)
    trabajos.trabajo_recuperar(c, _disco(img), tmp_path / "salida")
    fin = reloj.t                    # la busqueda no mueve el reloj simulado: dura «nada»
    assert fin > 60
    fr = [f for _, f, _ in c.avisos]
    assert fr == sorted(fr), "la barra no puede retroceder"

    e = utiles.Estimador()
    e.reiniciar(0.0)
    i, malas, dichas = 0, [], 0
    for s in range(1, int(fin)):
        while i < len(c.avisos) and c.avisos[i][0] <= s:
            e.anotar(c.avisos[i][0], c.avisos[i][1])
            i += 1
        est, verdad = e.restante(float(s)), fin - s
        if est is None:
            continue
        dichas += 1
        # ni «menos de 1 min» cuando falta mucho mas, ni horas cuando falta un minuto
        if est > 3 * verdad + 45 or est < verdad / 3 - 15:
            malas.append((s, round(verdad), round(est)))
    assert not malas, malas
    assert dichas >= 10, "tiene que seguir dando alguna cifra"


def test_estimador_calla_cuando_el_ritmo_cambia_de_golpe():
    e = utiles.Estimador()
    e.reiniciar(0.0)
    for t in range(1, 21):                       # 20 s a buen ritmo: 2 % por segundo
        e.anotar(float(t), t * 0.02)
    assert e.restante(20.0) == pytest.approx(30.0, rel=0.1)
    for t in range(21, 41):                      # y de pronto casi parado
        e.anotar(float(t), 0.40 + (t - 20) * 0.0002)
    assert e.restante(40.0) is None              # antes: «falta menos de 1 min»
    for t in range(41, 140):
        e.anotar(float(t), 0.404 + (t - 40) * 0.0002)
    # asentado en el ritmo lento, vuelve a dar cifra (y es la del ritmo lento)
    assert e.restante(139.0) == pytest.approx((1 - 0.4238) / 0.0002, rel=0.1)


# --------------------------------------------------------------------------
# Video con un tramo perdido: ni «un instante» ni «saltos breves»
# --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def avi_sano(tmp_path_factory) -> Path:
    from test_dano_video import _crear
    d = tmp_path_factory.mktemp("rev_video")
    return _crear(d / "sano.avi", "-c:v", "mjpeg", "-q:v", "4", "-c:a", "pcm_s16le", "-ac", "1")


def test_tramo_perdido_de_dos_segundos_se_dice_como_es(avi_sano, tmp_path):
    from recuperador.core import reparar_video as rv
    from test_dano_video import _danar
    roto = _danar(avi_sano, tmp_path / "roto.avi", list(range(200, 260)))
    diag = rv.diagnosticar_video(roto)
    texto = " ".join(diag.problemas)
    assert "salto breve" not in texto and "saltos breves" not in texto, texto
    assert "se perdió un tramo" in texto and "2 s" in texto and "00:06" in texto, texto
    res = rv.reparar_video(roto, tmp_path / "sal")
    assert res.estado == PARCIAL
    assert "un instante" not in res.detalle and "quieta unos 2 s" in res.detalle, res.detalle


def test_cuadros_sueltos_siguen_siendo_saltos_breves(avi_sano, tmp_path):
    from recuperador.core import reparar_video as rv
    from test_dano_video import _danar
    roto = _danar(avi_sano, tmp_path / "roto.avi", [10, 300])
    diag = rv.diagnosticar_video(roto)
    assert "verás saltos breves hacia 00:00, 00:10" in " ".join(diag.problemas)
    res = rv.reparar_video(roto, tmp_path / "sal")
    assert res.estado == OK and "se queda quieta un instante hacia 00:00, 00:10" in res.detalle, res.detalle
