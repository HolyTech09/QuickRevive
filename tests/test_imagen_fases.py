"""Copia de disco por fases (estilo ddrescue): mapa, reanudacion, lecturas lentas y desconexion.

No se toca ningun disco real: la lectura va por un lector inyectado (`DiscoSimulado`) con
sectores malos, sectores flojos (se leen al n-esimo intento), zonas lentas y desconexion.
"""
from __future__ import annotations

import os
import random
import re
import sys
import threading
import time
from pathlib import Path

import pytest

from recuperador.core import discos, recuperacion
from recuperador.core.tipos import Cancelado, Cancelador, Disco

S = 512
KB = 1024
MB = 1024 * 1024


class DiscoSimulado:
    """Lector de mentira. `malos`: sectores que nunca se leen. `flojos`: {sector: fallos antes
    de dejarse leer}. `lentos`: sectores que solo se leen de uno en uno (una lectura mayor que
    los toque agota el tiempo). `desconecta_tras`: numero de lecturas tras el cual la tarjeta
    deja de responder hasta llamar a reconectar()."""

    def __init__(self, datos: bytes, malos=(), flojos=None, lentos=(), desconecta_tras=None) -> None:
        self.datos = datos
        self.malos, self.flojos, self.lentos = set(malos), dict(flojos or {}), set(lentos)
        self.desconecta_tras = desconecta_tras
        self.conectado = True
        self.lecturas: list[tuple[int, int, bool]] = []      # (pos, n, salio bien)
        self.intentos = self.reaperturas = 0
        self.cerrado = False

    def reconectar(self, desconecta_tras=None) -> None:
        self.conectado, self.cerrado = True, False
        self.desconecta_tras = None if desconecta_tras is None else self.intentos + desconecta_tras

    def leer(self, pos: int, n: int) -> bytes:
        self.intentos += 1
        if self.desconecta_tras is not None and self.intentos > self.desconecta_tras:
            self.conectado, self.desconecta_tras = False, None
        if not self.conectado:
            raise OSError("el dispositivo no está")
        total = len(self.datos)
        # un disco crudo solo admite lecturas alineadas a sector
        assert pos % S == 0 and 0 < n and pos + n <= total, (pos, n)
        assert n % S == 0 or pos + n == total, (pos, n)
        sectores = range(pos // S, (pos + n - 1) // S + 1)
        bien = False
        try:
            if any(s in self.malos for s in sectores):
                raise OSError("sector ilegible")
            for s in sectores:
                if self.flojos.get(s, 0) > 0:
                    self.flojos[s] -= 1
                    raise OSError("sector flojo")
            if n > S and any(s in self.lentos for s in sectores):
                raise discos.LecturaLenta("tardó demasiado")
            bien = True
            return self.datos[pos: pos + n]
        finally:
            self.lecturas.append((pos, n, bien))

    def reabrir(self) -> None:
        self.reaperturas += 1
        if not self.conectado:
            raise OSError("no se pudo abrir")

    def cerrar(self) -> None:
        self.cerrado = True


def _disco(datos: bytes) -> Disco:
    return Disco(numero=9, nombre="Tarjeta de prueba", tam=len(datos), letras=[], removible=True)


def _esperado(datos: bytes, malos) -> bytes:
    e = bytearray(datos)
    for s in malos:
        e[s * S: (s + 1) * S] = bytes(len(e[s * S: (s + 1) * S]))
    return bytes(e)


def _zonas(ruta: Path, estado: str) -> list[tuple[int, int]]:
    return [(a, a + t) for a, t, e in discos.leer_mapa(ruta)["zonas"] if e == estado]


def _sectores(zonas) -> set[int]:
    return {s for a, b in zonas for s in range(a // S, (b + S - 1) // S)}


# --------------------------------------------------------------------------
# Copia completa
# --------------------------------------------------------------------------

def test_disco_sano_copia_identica_con_mapa_terminado(tmp_path):
    datos = random.Random(1).randbytes(3 * MB + 4096)
    sim = DiscoSimulado(datos)
    avisos = []
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", progreso=lambda f, t: avisos.append((f, t)),
                            lector=sim)
    assert (tmp_path / "c.img").read_bytes() == datos
    assert r["bytes"] == len(datos) and r["sectores_malos"] == [] and r["bytes_ilegibles"] == 0
    assert r["bytes_rescatados"] == len(datos) and r["reanudada"] is False
    assert r["mapa"] == tmp_path / "c.img.map"
    mapa = discos.leer_mapa(r["mapa"])
    assert mapa == {"total": len(datos), "estado": "+", "zonas": [(0, len(datos), "+")]}
    assert sim.cerrado
    assert all(n == discos.BLOQUE_COPIA or p + n == len(datos) for p, n, _ in sim.lecturas)
    # el progreso dice el paso y lo rescatado, no retrocede y termina en 1.0
    assert "paso 1 de 4" in avisos[0][1] and "rescatados" in avisos[0][1]
    assert [f for f, _ in avisos] == sorted(f for f, _ in avisos)
    assert avisos[-1][0] == 1.0 and "terminado" in avisos[-1][1] and "ilegibles" not in avisos[-1][1]
    assert not discos.copia_pendiente(tmp_path / "c.img")
    # una copia terminada no se "continua" ni se pisa
    with pytest.raises(FileExistsError):
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=DiscoSimulado(datos))
    assert (tmp_path / "c.img").read_bytes() == datos


def test_sectores_malos_sueltos_y_final_que_no_es_sector_entero(tmp_path):
    datos = random.Random(2).randbytes(2 * MB + 100)          # el ultimo "sector" mide 100 bytes
    ultimo = len(datos) // S
    malos = {0, 5, 700, 701, 702, 2100, 4095, ultimo}
    sim = DiscoSimulado(datos, malos=malos)
    avisos = []
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", progreso=lambda f, t: avisos.append(t),
                            lector=sim)
    assert (tmp_path / "c.img").read_bytes() == _esperado(datos, malos)
    assert r["sectores_malos"] == sorted(malos)
    assert r["bytes_ilegibles"] == 7 * S + 100 and r["bytes_rescatados"] == len(datos) - 7 * S - 100
    # el mapa marca como malos justo esos sectores y todo lo demas como hecho
    assert _sectores(_zonas(r["mapa"], "-")) == malos
    assert _sectores(_zonas(r["mapa"], "+")) | malos == set(range(ultimo + 1))
    assert not _zonas(r["mapa"], "?") and not _zonas(r["mapa"], "*") and not _zonas(r["mapa"], "/")
    assert "ilegibles" in avisos[-1]
    # el registro que lee recuperar() sigue en su formato
    registro = (tmp_path / "c.img.log").read_text(encoding="utf-8").splitlines()
    assert registro[0].endswith(f"bytes={len(datos)} sectores_malos=8")
    assert registro[1:] == ["0", "5", "700-702", "2100", f"4095-{ultimo}"]
    assert recuperacion._leer_registro(tmp_path / "c.img") == [
        (0, 0), (5, 5), (700, 702), (2100, 2100), (4095, ultimo)]


def test_pasan_las_cuatro_fases_en_orden(tmp_path):
    datos = random.Random(3).randbytes(2 * MB)
    sim = DiscoSimulado(datos, malos={1000, 1001, 1010})
    pasos = []

    def progreso(_f, t):
        m = re.search(r"paso (\d) de 4", t)
        if m and (not pasos or pasos[-1] != int(m.group(1))):
            pasos.append(int(m.group(1)))

    antes = discos.time.monotonic
    reloj = [0.0]

    def monotonic():                       # cada consulta "pasa" medio segundo: avisa en cada lectura
        reloj[0] += 0.5
        return reloj[0]

    discos.time.monotonic = monotonic
    try:
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", progreso=progreso, lector=sim)
    finally:
        discos.time.monotonic = antes
    assert pasos == [1, 2, 3, 4]


def test_ante_errores_salta_cada_vez_mas_lejos_y_no_martillea_la_zona_muerta(tmp_path):
    datos = random.Random(4).randbytes(64 * MB)
    muerta = range(8 * MB // S, 40 * MB // S)                 # 32 MB seguidos ilegibles
    sim = DiscoSimulado(datos, malos=muerta)
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    copia = (tmp_path / "c.img").read_bytes()
    assert copia[: 8 * MB] == datos[: 8 * MB] and copia[40 * MB:] == datos[40 * MB:]
    assert copia[8 * MB: 40 * MB] == bytes(32 * MB)
    assert r["sectores_malos"] == list(muerta) and r["bytes_ilegibles"] == 32 * MB
    # primera pasada: los bloques fallidos estan cada vez mas separados (salto que se duplica)
    fallos = []
    for pos, n, bien in sim.lecturas:
        if n < discos.BLOQUE_COPIA or (fallos and pos < fallos[-1]):
            break                                             # acabo la pasada hacia delante
        if not bien:
            fallos.append(pos)
    huecos = [b - a for a, b in zip(fallos, fallos[1:])]
    assert huecos[:4] == [128 * KB, 192 * KB, 320 * KB, 576 * KB], huecos[:6]
    assert max(huecos) <= 64 * KB + 64 * MB // 100 + 64 * KB      # tope: 1 % del disco
    # antes de rematar la zona mala ya se habia leido TODO lo bueno
    primera_fina = next(i for i, (p, n, _b) in enumerate(sim.lecturas) if n <= S and p == 8 * MB)
    leido = sum(n for _p, n, bien in sim.lecturas[:primera_fina] if bien and n > S)
    assert leido == 32 * MB
    # y en total no se insiste sector a sector en los 65 536 sectores muertos
    assert sum(1 for _p, _n, bien in sim.lecturas if not bien) < 1500
    # lo que no se probo uno a uno queda en el mapa como "sin raspar", no como probado
    assert _zonas(r["mapa"], "/") and discos.leer_mapa(r["mapa"])["estado"] == "+"
    assert _sectores(_zonas(r["mapa"], "/")) | _sectores(_zonas(r["mapa"], "-")) == set(muerta)


def test_zona_lenta_se_abandona_en_bloque_y_se_rescata_sector_a_sector(tmp_path):
    datos = random.Random(5).randbytes(4 * MB)
    lentos = set(range(3000, 3300))
    sim = DiscoSimulado(datos, lentos=lentos)
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    assert (tmp_path / "c.img").read_bytes() == datos
    assert r["sectores_malos"] == [] and r["bytes_ilegibles"] == 0
    # cada bloque grande que toca la zona lenta se intento una sola vez (no se repite lo que cuelga)
    grandes = [p for p, n, bien in sim.lecturas if not bien]
    assert len(grandes) == len(set(grandes)) and 1 <= len(grandes) <= 4


def test_reintentos_limitados_rescatan_sectores_flojos(tmp_path):
    datos = random.Random(6).randbytes(1 * MB)
    # bloque + recorte = 2 fallos; el 300 cede al tercer intento, el 900 no cede con un reintento
    r = discos.crear_imagen(_disco(datos), tmp_path / "a.img", lector=DiscoSimulado(datos, flojos={300: 2, 900: 9}))
    assert r["sectores_malos"] == [900]
    assert (tmp_path / "a.img").read_bytes() == _esperado(datos, {900})
    sim = DiscoSimulado(datos, flojos={300: 2, 900: 9})
    r = discos.crear_imagen(_disco(datos), tmp_path / "b.img", lector=sim, reintentos=0)
    assert r["sectores_malos"] == [300, 900]
    sim = DiscoSimulado(datos, flojos={300: 2, 900: 4})
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim, reintentos=3)
    assert r["sectores_malos"] == [] and (tmp_path / "c.img").read_bytes() == datos
    # limitados de verdad: un sector que nunca cede se intenta bloque + recorte + N veces, no mas
    sim = DiscoSimulado(datos, malos={500})
    discos.crear_imagen(_disco(datos), tmp_path / "d.img", lector=sim, reintentos=3)
    assert sum(1 for p, n, _b in sim.lecturas if p == 500 * S and n == S) == 1 + 3


# --------------------------------------------------------------------------
# Mapa
# --------------------------------------------------------------------------

_LINEA_ESTADO = re.compile(r"^0x[0-9A-F]+ +[?*/\-FG+] +\d+$")
_LINEA_ZONA = re.compile(r"^0x[0-9A-F]+ +0x[0-9A-F]+ +[?*/\-+]$")


def _comprobar_formato_ddrescue(ruta: Path, total: int) -> None:
    lineas = [x for x in ruta.read_text(encoding="ascii").splitlines() if x and not x.startswith("#")]
    assert _LINEA_ESTADO.match(lineas[0]), lineas[0]
    pos = 0
    anterior = None
    for linea in lineas[1:]:
        assert _LINEA_ZONA.match(linea), linea
        a, tam, estado = linea.split()
        assert int(a, 16) == pos and int(tam, 16) > 0, "zonas contiguas y sin solaparse"
        assert estado != anterior, "dos zonas vecinas con el mismo estado deben ir fundidas"
        pos, anterior = pos + int(tam, 16), estado
    assert pos == total


def test_mapa_con_formato_de_ddrescue_guardado_periodicamente(tmp_path, monkeypatch):
    monkeypatch.setattr(discos, "_GUARDAR_MAPA_CADA_S", 0.0)       # guardar en cada lectura
    datos = random.Random(7).randbytes(2 * MB)
    sim = DiscoSimulado(datos, malos={64, 70, 1500, 3000})
    ruta = tmp_path / "c.img.map"
    vistos = []
    reemplazos = []
    real = os.replace

    def replace(a, b):
        reemplazos.append((Path(a).name, Path(b).name))
        real(a, b)
        # en cuanto se pone en su sitio, el mapa esta entero y es coherente con lo ya escrito
        _comprobar_formato_ddrescue(ruta, len(datos))
        m = discos.leer_mapa(ruta)
        vistos.append(m["estado"])
        imagen = (tmp_path / "c.img").read_bytes()
        for a, tam, e in m["zonas"]:
            if e == "+":
                assert imagen[a: a + tam] == datos[a: a + tam], "el mapa da por copiado algo que no esta"

    monkeypatch.setattr(discos.os, "replace", replace)
    discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    assert len(vistos) > 30                                        # se guardo muchas veces durante la copia
    assert vistos[0] == "?" and vistos[-1] == "+"
    assert {"?", "*", "/", "-"} <= set(vistos)                     # el mapa dice en que fase va
    assert set(reemplazos) == {("c.img.map.tmp", "c.img.map")}     # siempre temporal -> definitivo
    assert not (tmp_path / "c.img.map.tmp").exists()
    texto = ruta.read_text(encoding="ascii")
    assert texto.startswith("# Mapfile.") and "# current_pos  current_status  current_pass" in texto


def test_si_falla_el_guardado_el_mapa_anterior_queda_intacto(tmp_path, monkeypatch):
    monkeypatch.setattr(discos, "_GUARDAR_MAPA_CADA_S", 0.0)
    datos = random.Random(8).randbytes(1 * MB)
    sim = DiscoSimulado(datos, desconecta_tras=9)
    real = os.replace
    llamadas = []

    def replace(a, b):
        llamadas.append(a)
        if len(llamadas) > 3:
            raise OSError("disco de destino ocupado")
        real(a, b)

    monkeypatch.setattr(discos.os, "replace", replace)
    with pytest.raises(discos.TarjetaDesconectada):
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    assert len(llamadas) > 3
    # quedo el tercer guardado, completo: tres bloques hechos y el resto sin intentar
    assert discos.leer_mapa(tmp_path / "c.img.map")["zonas"] == [
        (0, 3 * 64 * KB, "+"), (3 * 64 * KB, MB - 3 * 64 * KB, "?")]


def test_leer_mapa_escrito_por_ddrescue_y_rechaza_los_incoherentes(tmp_path):
    ruta = tmp_path / "x.map"
    ruta.write_text("# Mapfile. Created by GNU ddrescue version 1.27\n"
                    "# current_pos  current_status  current_pass\n"
                    "0x00120000     ?               1\n"
                    "#      pos        size  status\n"
                    "0x00000000  0x00117000  +\n0x00117000  0x00000200  -\n0x00117200  1024  ?\n",
                    encoding="ascii")
    assert discos.leer_mapa(ruta) == {"total": 0x117200 + 1024, "estado": "?", "zonas": [
        (0, 0x117000, "+"), (0x117000, 0x200, "-"), (0x117200, 1024, "?")]}
    ruta.write_text("0x0 ? 1\n0x0 0x200 +\n0x400 0x200 ?\n", encoding="ascii")      # hueco
    with pytest.raises(ValueError):
        discos.leer_mapa(ruta)
    ruta.write_text("esto no es un mapa\n", encoding="ascii")
    with pytest.raises(ValueError):
        discos.leer_mapa(ruta)


def test_un_mapa_suelto_de_otra_copia_se_aparta_sin_pisarlo(tmp_path):
    datos = random.Random(9).randbytes(256 * KB)
    viejo = "0x0 ? 1\n0x0 0x999 ?\n"
    (tmp_path / "c.img.map").write_text(viejo, encoding="ascii")
    discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=DiscoSimulado(datos))
    assert (tmp_path / "c.img").read_bytes() == datos
    assert (tmp_path / "c.img.map.anterior").read_text(encoding="ascii") == viejo
    assert discos.leer_mapa(tmp_path / "c.img.map")["estado"] == "+"


# --------------------------------------------------------------------------
# Desconexion y reanudacion
# --------------------------------------------------------------------------

def test_desconexion_a_mitad_deja_imagen_y_mapa_para_continuar(tmp_path):
    datos = random.Random(10).randbytes(4 * MB)
    malos = {10, 3000, 3001, 6000}
    sim = DiscoSimulado(datos, malos=malos, desconecta_tras=40)
    with pytest.raises(OSError) as e:
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    assert isinstance(e.value, discos.TarjetaDesconectada)
    assert "desconect" in str(e.value) and "continuar" in str(e.value)
    assert e.value.imagen == tmp_path / "c.img" and e.value.mapa == tmp_path / "c.img.map"
    assert sim.cerrado and sim.reaperturas == 1                    # intento reabrir antes de rendirse
    assert sim.intentos < 40 + 20, sim.intentos                    # no insiste con una tarjeta ausente
    assert not list(tmp_path.glob("*.log"))                        # sin registro: la copia no termino
    # el mapa quedo guardado, sin terminar, y solo da por hecho lo que de verdad esta en la imagen
    _comprobar_formato_ddrescue(tmp_path / "c.img.map", len(datos))
    pendiente = discos.copia_pendiente(tmp_path / "c.img", len(datos))
    assert pendiente and 0 < pendiente["bytes_rescatados"] < len(datos)
    assert pendiente["bytes_pendientes"] == len(datos) - pendiente["bytes_rescatados"]
    hechas = _zonas(tmp_path / "c.img.map", "+")
    imagen = (tmp_path / "c.img").read_bytes()
    assert all(imagen[a:b] == datos[a:b] for a, b in hechas)
    assert _zonas(tmp_path / "c.img.map", "?")

    # se vuelve a conectar: continua, sin releer lo ya rescatado
    sim.reconectar()
    antes = len(sim.lecturas)
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    assert r["reanudada"] is True and r["sectores_malos"] == sorted(malos)
    assert (tmp_path / "c.img").read_bytes() == _esperado(datos, malos)
    for pos, n, _bien in sim.lecturas[antes:]:
        assert not any(a < pos + n and pos < b for a, b in hechas), "releyó una zona ya rescatada"
    assert discos.leer_mapa(tmp_path / "c.img.map")["estado"] == "+"
    assert not discos.copia_pendiente(tmp_path / "c.img")
    assert recuperacion._leer_registro(tmp_path / "c.img") == [(10, 10), (3000, 3001), (6000, 6000)]


@pytest.mark.parametrize("corte", [1, 7, 23, 64, 65, 80, 120, 300, 700])
def test_reanudada_es_identica_byte_a_byte_a_una_copia_sin_interrupcion(tmp_path, corte):
    azar = random.Random(11)
    datos = azar.randbytes(6 * MB)
    malos = set(azar.sample(range(len(datos) // S), 12)) | set(range(5000, 5300)) | {0, len(datos) // S - 1}
    lentos = set(range(9000, 9100))
    seguida = discos.crear_imagen(_disco(datos), tmp_path / "seguida.img",
                                  lector=DiscoSimulado(datos, malos=malos, lentos=lentos))
    referencia = (tmp_path / "seguida.img").read_bytes()
    assert referencia == _esperado(datos, malos)

    sim = DiscoSimulado(datos, malos=malos, lentos=lentos, desconecta_tras=corte)
    cortes = 0
    while True:
        try:
            r = discos.crear_imagen(_disco(datos), tmp_path / "cortada.img", lector=sim)
            break
        except discos.TarjetaDesconectada:
            cortes += 1
            assert cortes < 200
            sim.reconectar(desconecta_tras=corte + 37 * cortes)    # se vuelve a caer, cada vez mas tarde
    assert cortes >= 2
    assert (tmp_path / "cortada.img").read_bytes() == referencia
    assert r["sectores_malos"] == seguida["sectores_malos"] == sorted(malos)
    assert r["bytes_ilegibles"] == seguida["bytes_ilegibles"]
    # los dos mapas dan por rescatado exactamente lo mismo
    assert _zonas(tmp_path / "cortada.img.map", "+") == _zonas(tmp_path / "seguida.img.map", "+")


@pytest.mark.parametrize("corte", [5, 30, 31, 32])
def test_los_fallos_por_desconexion_no_se_apuntan_como_sectores_malos(tmp_path, corte):
    """Disco sano de 32 bloques. Se va a mitad o justo al final (cuando ya no quedan lecturas
    suficientes para sospechar): en ningun caso lo no leido queda como 'ilegible'."""
    datos = random.Random(20).randbytes(2 * MB)
    sim = DiscoSimulado(datos, desconecta_tras=corte)
    if corte == 32:                                    # se fue despues de la ultima lectura: copia completa
        r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
        assert r["sectores_malos"] == []
    else:
        with pytest.raises(discos.TarjetaDesconectada):
            discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
        zonas = discos.leer_mapa(tmp_path / "c.img.map")["zonas"]
        assert zonas == [(0, corte * 64 * KB, "+"), (corte * 64 * KB, (32 - corte) * 64 * KB, "?")]
        assert not list(tmp_path.glob("*.log"))
        sim.reconectar()
        r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
        assert r["reanudada"] and r["sectores_malos"] == []
    assert (tmp_path / "c.img").read_bytes() == datos


def test_tarjeta_que_no_responde_desde_el_principio_no_deja_nada(tmp_path):
    datos = bytes(4 * MB)
    sim = DiscoSimulado(datos, desconecta_tras=0)
    with pytest.raises(discos.TarjetaDesconectada) as e:
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    assert "no responde" in str(e.value) and e.value.imagen is None
    assert list(tmp_path.iterdir()) == []
    assert sim.intentos < 40


def test_zona_muerta_larga_con_tarjeta_viva_no_se_toma_por_desconexion(tmp_path):
    datos = random.Random(12).randbytes(8 * MB)
    muerta = range(0, 6 * MB // S)                                 # el principio entero no se lee
    r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=DiscoSimulado(datos, malos=muerta))
    assert r["sectores_malos"] == list(muerta)
    assert (tmp_path / "c.img").read_bytes()[6 * MB:] == datos[6 * MB:]


def test_no_reanuda_una_copia_de_otro_tamano_ni_si_se_pide_no_reanudar(tmp_path):
    datos = random.Random(13).randbytes(2 * MB)
    sim = DiscoSimulado(datos, desconecta_tras=10)
    with pytest.raises(discos.TarjetaDesconectada):
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=sim)
    imagen, mapa = (tmp_path / "c.img").read_bytes(), (tmp_path / "c.img.map").read_bytes()
    otra = random.Random(14).randbytes(3 * MB)
    otro_lector = DiscoSimulado(otra)
    with pytest.raises(FileExistsError) as e:
        discos.crear_imagen(_disco(otra), tmp_path / "c.img", lector=otro_lector)
    assert "otro tamaño" in str(e.value)
    with pytest.raises(FileExistsError):
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=DiscoSimulado(datos), reanudar=False)
    assert otro_lector.intentos == 0
    assert (tmp_path / "c.img").read_bytes() == imagen and (tmp_path / "c.img.map").read_bytes() == mapa
    assert discos.copia_pendiente(tmp_path / "c.img", len(otra)) is None
    # imagen sin mapa, o con un mapa ilegible: tampoco se toca
    (tmp_path / "c.img.map").write_text("basura", encoding="ascii")
    with pytest.raises(FileExistsError):
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=DiscoSimulado(datos))
    assert (tmp_path / "c.img").read_bytes() == imagen


def test_cancelar_borra_la_copia_nueva_salvo_que_se_pida_conservarla(tmp_path):
    datos = random.Random(15).randbytes(4 * MB)
    malos = {77, 4000}

    def cancelar_tras(n):
        cancel = Cancelador()
        sim = DiscoSimulado(datos, malos=malos)
        leer = sim.leer

        def leer_y_cancelar(pos, tam):
            if sim.intentos + 1 >= n:
                cancel.cancelar()
            return leer(pos, tam)

        sim.leer = leer_y_cancelar
        return cancel, sim

    cancel, sim = cancelar_tras(20)
    with pytest.raises(Cancelado):
        discos.crear_imagen(_disco(datos), tmp_path / "a.img", cancel=cancel, lector=sim)
    assert list(tmp_path.iterdir()) == [] and sim.cerrado

    cancel, sim = cancelar_tras(20)
    with pytest.raises(Cancelado):
        discos.crear_imagen(_disco(datos), tmp_path / "b.img", cancel=cancel, lector=sim,
                            conservar_al_cancelar=True)
    pendiente = discos.copia_pendiente(tmp_path / "b.img", len(datos))
    assert pendiente and pendiente["bytes_rescatados"] == 19 * 64 * KB
    # al continuar, si se cancela otra vez NO se borra lo ya rescatado (aunque no se pida conservar)
    cancel, sim = cancelar_tras(10)
    with pytest.raises(Cancelado):
        discos.crear_imagen(_disco(datos), tmp_path / "b.img", cancel=cancel, lector=sim)
    assert discos.copia_pendiente(tmp_path / "b.img")["bytes_rescatados"] == 29 * 64 * KB
    r = discos.crear_imagen(_disco(datos), tmp_path / "b.img", lector=DiscoSimulado(datos, malos=malos))
    assert r["reanudada"] and (tmp_path / "b.img").read_bytes() == _esperado(datos, malos)


def test_error_del_lector_que_no_es_de_lectura_no_se_traga(tmp_path):
    datos = bytes(1 * MB)

    class Roto(DiscoSimulado):
        def leer(self, pos, n):
            raise RuntimeError("fallo de programa")

    with pytest.raises(RuntimeError):
        discos.crear_imagen(_disco(datos), tmp_path / "c.img", lector=Roto(datos))
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# Lector real: limite de tiempo por lectura (con un manejador de mentira)
# --------------------------------------------------------------------------

class _ArchivoQueSeCuelga:
    """Manejador de mentira: las lecturas en `cuelga` no vuelven hasta que se suelta el cerrojo."""

    def __init__(self, datos: bytes, cuelga: set[int], cerrojo: threading.Event) -> None:
        self.datos, self.cuelga, self.cerrojo = datos, cuelga, cerrojo
        self.pos = 0
        self.cerrado = False

    def seek(self, pos):
        self.pos = pos

    def read(self, n):
        if self.pos in self.cuelga:
            self.cerrojo.wait(20)
            raise OSError("cancelada")
        return self.datos[self.pos: self.pos + n]

    def close(self):
        self.cerrado = True


def test_lector_real_abandona_la_lectura_que_se_cuelga_y_abre_otro_manejador(monkeypatch):
    datos = random.Random(16).randbytes(64 * KB)
    cerrojo = threading.Event()
    abiertos = []

    def abrir(_disco):
        abiertos.append(_ArchivoQueSeCuelga(datos, {4096}, cerrojo))
        return abiertos[-1]

    monkeypatch.setattr(discos, "_abrir_origen", abrir)
    monkeypatch.setattr(discos, "_GRACIA_CANCELAR_S", 0.1)
    lector = discos._LectorDisco(_disco(datos), limite_s=0.2)
    try:
        assert lector.leer(0, 512) == datos[:512]
        t0 = time.monotonic()
        with pytest.raises(discos.LecturaLenta):
            lector.leer(4096, 512)
        assert time.monotonic() - t0 < 5                           # no se quedo esperando al cuelgue
        assert lector.leer(8192, 512) == datos[8192: 8192 + 512]   # sigue leyendo...
        assert len(abiertos) == 2                                  # ...por un manejador nuevo
        lector.reabrir()
        assert len(abiertos) == 3 and lector.leer(512, 512) == datos[512:1024]
    finally:
        cerrojo.set()
        lector.cerrar()
    fin = time.monotonic() + 5
    while time.monotonic() < fin and not all(a.cerrado for a in abiertos):
        time.sleep(0.02)
    assert all(a.cerrado for a in abiertos)                        # tambien el abandonado, al soltarse


def test_crear_imagen_con_el_lector_real_sobrevive_a_una_lectura_colgada(tmp_path, monkeypatch):
    datos = random.Random(17).randbytes(512 * KB)
    cerrojo = threading.Event()
    # se cuelga el bloque de 64 KB que empieza en 128 KB; sector a sector esa zona si se lee
    monkeypatch.setattr(discos, "_abrir_origen", lambda _d: _ArchivoQueSeCuelga(datos, {128 * KB}, cerrojo))
    monkeypatch.setattr(discos, "_GRACIA_CANCELAR_S", 0.05)
    cuelgues = []
    real = discos._LectorDisco.leer

    def leer(self, pos, n):
        try:
            return real(self, pos, n)
        except discos.LecturaLenta:
            cuelgues.append((pos, n))
            if n == S:                       # el primer sector tambien se cuelga: los demas no
                pass
            raise

    monkeypatch.setattr(discos._LectorDisco, "leer", leer)
    try:
        r = discos.crear_imagen(_disco(datos), tmp_path / "c.img", limite_lectura_s=0.15, reintentos=0)
    finally:
        cerrojo.set()
    # solo se pierde el sector cuya lectura se cuelga siempre; el resto del bloque se rescato
    assert r["sectores_malos"] == [128 * KB // S]
    assert (tmp_path / "c.img").read_bytes() == _esperado(datos, {128 * KB // S})
    assert cuelgues == [(128 * KB, 64 * KB), (128 * KB, S)]


@pytest.mark.skipif(sys.platform != "win32", reason="CancelIoEx solo existe en Windows")
def test_windows_suelta_de_verdad_una_lectura_bloqueada():
    """La cancelacion real (CancelIoEx) sobre un manejador de Windows: una tuberia sin datos,
    que es lo mas parecido a un lector atascado que hay sin un disco fisico."""
    r, w = os.pipe()
    tubo = os.fdopen(r, "rb", buffering=0)
    resultado = []

    def leer():
        try:
            resultado.append(tubo.read(512))
        except OSError as e:
            resultado.append(e)

    hilo = threading.Thread(target=leer, daemon=True)
    hilo.start()
    try:
        time.sleep(0.2)
        assert hilo.is_alive(), "la lectura deberia estar bloqueada"
        fin = time.monotonic() + 5
        while hilo.is_alive() and time.monotonic() < fin:
            discos._cancelar_lectura(tubo)
            hilo.join(0.1)
        assert not hilo.is_alive(), "CancelIoEx no solto la lectura"
        assert isinstance(resultado[0], OSError)
    finally:
        os.close(w)
        hilo.join(2)
        tubo.close()
