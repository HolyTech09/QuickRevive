"""Reensambla fotos JPEG fragmentadas sin el índice de la tarjeta, por su contenido.

Viene del experimento E1 (docs/articulos/07, experimentos/gurobi/): heurística voraz
*Parallel Unique Path* (Pal y Memon) con un costo de unión basado en las marcas de reinicio.

Solo sirve para fotos con marcas de reinicio (RST, segmento DRI), que muchas cámaras ponen.
En cada RST se reinicia la predicción DC, así que la unión «cola del cluster i + cabeza del
cluster j» forma un intervalo de reinicio que se decodifica SOLO, sin el resto del archivo.
Para que j pueda seguir a i:

* el número del primer marcador de j es el siguiente (módulo 8) al último RST de i, o j
  empieza con el fin de imagen (FFD9);
* la unión decodifica EXACTAMENTE los MCU de un intervalo y acaba en el último byte, con
  relleno de unos (la autosincronización de Huffman hace que una unión falsa decodifique
  «sin error» con frecuencia: eso solo no prueba nada);
* el camino entero tiene el número de RST que dice la cabecera.

El costo es la diferencia media de luminancia en los bordes de ese intervalo con sus
vecinos (vertical si cada intervalo son filas enteras de MCU; horizontal si no).

Diferencias con el experimento, para tarjetas reales:
* los costos se calculan bajo demanda, solo para las colas de los caminos abiertos, y el
  cluster contiguo se prueba primero (atajo cuando encaja bien);
* cada foto usa sus propias tablas (cámaras distintas);
* los clusters sin ningún marcador se pegan al anterior en el disco (no se puede saber de
  otra forma dónde van).

Nada de esto marca nada como OK: lo que salga se valida igual que cualquier otra foto.
"""
from __future__ import annotations

import re
import time
from array import array
from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

# --------------------------------------------------------------------------
# Decodificador mínimo de JPEG secuencial (Huffman, 8 bits) por intervalos
# --------------------------------------------------------------------------

_ZIGZAG = np.array([
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27,
    20, 13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58,
    59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63])
_C = np.array([[(np.sqrt(1 / 8) if u == 0 else np.sqrt(2 / 8)) * np.cos((2 * x + 1) * u * np.pi / 16)
                for x in range(8)] for u in range(8)])


class Invalido(Exception):
    pass


def _tabla(bits: list[int], vals: bytes) -> list[int]:
    """Tabla de 16 bits: entrada = (largo << 8) | símbolo; 0 = código inexistente."""
    lut = [0] * 65536
    code = k = 0
    for largo in range(1, 17):
        for _ in range(bits[largo - 1]):
            if k >= len(vals) or code >= (1 << largo):
                raise Invalido("tabla Huffman mal formada")
            v = (largo << 8) | vals[k]
            ini = code << (16 - largo)
            lut[ini: ini + (1 << (16 - largo))] = [v] * (1 << (16 - largo))
            code += 1
            k += 1
        code <<= 1
    return lut


@dataclass
class Cabecera:
    ancho: int = 0
    alto: int = 0
    reinicio: int = 0
    cuant: dict = field(default_factory=dict)
    dc: dict = field(default_factory=dict)
    ac: dict = field(default_factory=dict)
    comps: list = field(default_factory=list)       # (id, h, v, tq, td, ta) en orden de escaneo
    hmax: int = 1
    vmax: int = 1
    inicio_datos: int = 0                           # relativo al SOI
    firma: bytes = b""                              # tablas + geometría: misma «cámara»

    @property
    def mcus_fila(self) -> int:
        return -(-self.ancho // (8 * self.hmax))

    @property
    def total_mcus(self) -> int:
        return self.mcus_fila * -(-self.alto // (8 * self.vmax))

    @property
    def intervalos(self) -> int:
        return -(-self.total_mcus // self.reinicio)

    @property
    def rst_esperados(self) -> int:
        return self.intervalos - 1

    @property
    def mcus_ultimo(self) -> int:
        return self.total_mcus - self.reinicio * (self.intervalos - 1)

    @property
    def vertical(self) -> bool:
        """Cada intervalo son filas enteras de MCU: se comparan bordes de arriba y abajo."""
        return self.reinicio % self.mcus_fila == 0


def leer_cabecera(d) -> Cabecera:
    """Lee las tablas hasta el SOS. `d` admite cortes (bytes, mmap o VistaCadena)."""
    if d[0:2] != b"\xff\xd8":
        raise Invalido("no empieza con SOI")
    c = Cabecera()
    sof: dict[int, tuple] = {}
    firma = []
    p = 2
    while True:
        cab = d[p: p + 4]
        if len(cab) < 4:
            raise Invalido("sin SOS")
        if cab[0] != 0xFF:
            raise Invalido("marcador esperado")
        m = cab[1]
        if m == 0xFF:                    # relleno entre segmentos
            p += 1
            continue
        n = int.from_bytes(cab[2:4], "big")
        if n < 2:
            raise Invalido("segmento mal formado")
        s = d[p + 4: p + 2 + n]
        if len(s) < n - 2:
            raise Invalido("cabecera cortada")
        if m == 0xDB:
            firma.append(bytes(s))
            i = 0
            while i < len(s):
                pq, tq = s[i] >> 4, s[i] & 15
                if pq:
                    raise Invalido("tablas de 16 bits")
                c.cuant[tq] = np.frombuffer(bytes(s[i + 1: i + 65]), np.uint8).astype(np.float64)
                i += 65
        elif m == 0xC4:
            firma.append(bytes(s))
            i = 0
            while i < len(s):
                tc, th = s[i] >> 4, s[i] & 15
                bits = list(s[i + 1: i + 17])
                vals = bytes(s[i + 17: i + 17 + sum(bits)])
                (c.ac if tc else c.dc)[th] = _tabla(bits, vals)
                i += 17 + sum(bits)
        elif m in (0xC0, 0xC1):
            firma.append(bytes(s))
            if s[0] != 8:
                raise Invalido("precisión distinta de 8 bits")
            c.alto = int.from_bytes(s[1:3], "big")
            c.ancho = int.from_bytes(s[3:5], "big")
            for k in range(s[5]):
                cid, hv, tq = s[6 + 3 * k], s[7 + 3 * k], s[8 + 3 * k]
                sof[cid] = (hv >> 4, hv & 15, tq)
        elif 0xC2 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            raise Invalido("solo JPEG secuencial con Huffman")
        elif m == 0xDD:
            firma.append(bytes(s))
            c.reinicio = int.from_bytes(s[:2], "big")
        elif m == 0xDA:
            firma.append(bytes(s))
            if not sof or c.ancho == 0 or c.alto == 0:
                raise Invalido("sin SOF")
            for k in range(s[0]):
                cid, t = s[1 + 2 * k], s[2 + 2 * k]
                if cid not in sof:
                    raise Invalido("componente desconocida")
                h, v, tq = sof[cid]
                if tq not in c.cuant or (t >> 4) not in c.dc or (t & 15) not in c.ac:
                    raise Invalido("faltan tablas")
                c.comps.append((cid, h, v, tq, t >> 4, t & 15))
            if len(c.comps) != len(sof):
                raise Invalido("barrido no entrelazado")
            c.hmax = max(x[1] for x in c.comps)
            c.vmax = max(x[2] for x in c.comps)
            c.inicio_datos = p + 2 + n
            c.firma = b"|".join(firma)
            return c
        p += 2 + n


def quitar_relleno(b: bytes) -> bytes:
    """FF00 -> FF. Cualquier otro marcador dentro del intervalo lo invalida."""
    if b.count(b"\xff") != b.count(b"\xff\x00"):
        raise Invalido("marcador dentro del intervalo")
    return b.replace(b"\xff\x00", b"\xff")


def decodificar_intervalo(c: Cabecera, datos: bytes, mcus: int) -> np.ndarray:
    """Luminancia de un intervalo de reinicio. `datos` va sin el RST final y con el relleno
    de bytes ya quitado. Lanza Invalido si no encaja exacto.

    Devuelve la franja de MCU (alto de un MCU x ancho de `mcus` MCU) o, si `mcus` es un
    múltiplo de la fila, las filas ya apiladas (alto de las filas x ancho de la imagen)."""
    d = datos + b"\xff\xff\xff\xff"
    nbits = len(datos) * 8
    pos = 0

    def leer(n: int) -> int:
        nonlocal pos
        q = pos >> 3
        v = ((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (24 - (pos & 7) - n) & ((1 << n) - 1)
        pos += n
        return v

    def simbolo(lut) -> int:
        nonlocal pos
        q = pos >> 3
        if q > len(datos) + 1:
            raise Invalido("se acabaron los bytes")
        v = lut[((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (8 - (pos & 7)) & 0xFFFF]
        if not v:
            raise Invalido("código Huffman inexistente")
        pos += v >> 8
        return v & 0xFF

    comp_y = c.comps[0]
    _, hy, vy, tqy, _, _ = comp_y
    bloques_y = np.zeros((mcus * hy * vy, 64))
    by = 0
    for _ in range(mcus):
        for (cid, h, v, _tq, td, ta) in c.comps:
            dct, act = c.dc[td], c.ac[ta]
            es_y = cid == comp_y[0]
            for _b in range(h * v):
                s = simbolo(dct)
                if s > 11:
                    raise Invalido("DC fuera de rango")
                if s:
                    x = leer(s)
                    dif = x if x >= (1 << (s - 1)) else x - (1 << s) + 1
                else:
                    dif = 0
                coef = bloques_y[by] if es_y else None
                if es_y:
                    coef[0] = dif     # se acumula después (predicción DC)
                k = 1
                while k < 64:
                    rs = simbolo(act)
                    r, s = rs >> 4, rs & 15
                    if s == 0:
                        if r == 15:
                            k += 16
                            if k > 63:
                                raise Invalido("ZRL fuera del bloque")
                            continue
                        break
                    k += r
                    if k > 63:
                        raise Invalido("coeficiente fuera del bloque")
                    x = leer(s)
                    if es_y:
                        coef[k] = x if x >= (1 << (s - 1)) else x - (1 << s) + 1
                    k += 1
                if es_y:
                    by += 1
        if pos > nbits:
            raise Invalido("se acabaron los bytes")
    resto = nbits - pos
    if resto < 0 or resto >= 8:
        raise Invalido("no termina en el último byte")
    if resto and leer(resto) != (1 << resto) - 1:
        raise Invalido("relleno final distinto de unos")
    bloques_y[:, 0] = np.cumsum(bloques_y[:, 0])
    coef = bloques_y * c.cuant[tqy]                        # aún en zigzag
    nat = np.zeros_like(coef)
    nat[:, _ZIGZAG] = coef
    px = _C.T @ nat.reshape(-1, 8, 8) @ _C + 128
    franja = px.reshape(mcus, vy, hy, 8, 8).transpose(1, 3, 0, 2, 4).reshape(vy * 8, mcus * hy * 8)
    w = c.mcus_fila
    if mcus % w == 0 and mcus > w:
        r = mcus // w
        franja = franja.reshape(vy * 8, r, w * hy * 8).transpose(1, 0, 2).reshape(r * vy * 8, w * hy * 8)
    return np.clip(franja, 0, 255)


def _franja(c: Cabecera, b: bytes, mcus: int) -> Optional[np.ndarray]:
    try:
        return decodificar_intervalo(c, quitar_relleno(b), mcus)
    except (Invalido, IndexError):
        return None


# --------------------------------------------------------------------------
# Nodos: un cluster (más los contiguos sin marcadores que le siguen)
# --------------------------------------------------------------------------

_MARCA = re.compile(rb"\xff[\xd0-\xd7\xd9]")
_AJENO = re.compile(rb"\xff[^\x00\xd0-\xd7\xd9]")     # marcador que no cabe en datos de imagen
_HUECO = re.compile(rb"\xff\xd9")


@dataclass
class _Bruto:
    """Lo que no depende de la cámara: marcadores RST/EOI de un cluster."""
    marcas: list[tuple[int, int]]     # (posición, 0..7 = RSTn, 9 = EOI)


def _escanear(datos: bytes) -> Optional[_Bruto]:
    """None si el cluster no puede ser datos comprimidos de JPEG (o no tiene nada útil)."""
    if not datos or datos.count(datos[:1]) == len(datos):
        return None                      # vacío, ceros o FF: espacio libre, no una foto
    fin = _HUECO.search(datos)
    util = datos if fin is None else datos[: fin.start()]
    if _AJENO.search(util):
        return None
    marcas = [(m.start(), m.group()[1] - 0xD0) for m in _MARCA.finditer(datos, 0, len(util) + 2)]
    if not marcas and len(datos) >= 4096 and b"\xff\x00" not in datos:
        return None                      # datos de imagen sin un solo FF00 en 4 KB: no lo son
    return _Bruto(marcas)


@dataclass
class _Nodo:
    cab: bool
    fin: bool                         # trae el fin de imagen (FFD9)
    clusters: list[int]               # el cluster y los contiguos sin marcadores pegados
    cabeza: bytes = b""               # bytes antes del primer marcador
    num_ini: int = -1                 # número del primer marcador (8 = FFD9)
    cola: bytes = b""                 # bytes después del último RST
    num_fin: int = -1
    n_rst: int = 0                    # marcas RST de la foto dentro del nodo
    ini_borde: Optional[np.ndarray] = None   # borde de entrada del primer intervalo entero
    fin_borde: Optional[np.ndarray] = None   # borde de salida del último intervalo entero
    tam_tipico: int = 0
    bytes_fin: int = 0                # bytes útiles del último cluster (hasta FFD9 incluido)


def _bordes(c: Cabecera, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(borde de entrada, borde de salida) de un intervalo decodificado."""
    if c.vertical:
        return f[0], f[-1]
    return f[:, 0], f[:, -1]


def _analizar(c: Cabecera, datos: bytes, ini: int, es_cab: bool, clusters: list[int],
              tam_cluster: int) -> Optional[_Nodo]:
    marcas = [(m.start(), m.group()[1] - 0xD0) for m in _MARCA.finditer(datos, ini)]
    fin_pos = next((p for p, k in marcas if k == 9), None)
    if fin_pos is not None:
        marcas = [(p, k) for p, k in marcas if p <= fin_pos]
    n = _Nodo(cab=es_cab, fin=fin_pos is not None, clusters=clusters)
    if fin_pos is not None:
        n.bytes_fin = fin_pos + 2 - (len(clusters) - 1) * tam_cluster
    if not marcas:
        if not es_cab:
            return None
        n.cola, n.num_fin = datos[ini:], 7          # el primer RST de la foto es el 0
        return n
    n.cabeza = datos[ini: marcas[0][0]]
    n.num_ini = 8 if marcas[0][1] == 9 else marcas[0][1]
    if es_cab and n.num_ini not in (0, 8):
        return None
    rst = [(p, k) for p, k in marcas if k != 9]
    n.n_rst = len(rst)
    # números seguidos dentro del nodo: si no, no son de una sola foto
    if any((b[1] - a[1]) % 8 != 1 for a, b in zip(rst, rst[1:])):
        return None
    if rst and not n.fin:
        n.cola = datos[rst[-1][0] + 2:]
        n.num_fin = rst[-1][1]
    bordes = ([(ini - 2, -1)] if es_cab else []) + marcas
    enteras = [(bordes[k][0] + 2, bordes[k + 1][0], bordes[k + 1][1] == 9) for k in range(len(bordes) - 1)]
    if enteras:
        def franja(a: int, b: int, ultima: bool):
            return _franja(c, datos[a:b], c.mcus_ultimo if ultima else c.reinicio)
        f0 = franja(*enteras[0])
        f1 = f0 if len(enteras) == 1 else franja(*enteras[-1])
        if f0 is not None:
            n.ini_borde = _bordes(c, f0)[0].astype(np.float32)
        if f1 is not None:
            n.fin_borde = _bordes(c, f1)[1].astype(np.float32)
        n.tam_tipico = int(np.median([b - a for a, b, _ in enteras]))
    return n


# --------------------------------------------------------------------------
# Reensamblado
# --------------------------------------------------------------------------

SIN_BORDES = 50.0          # costo de una unión de la que no se puede medir ningún borde
CONTIGUO = 2.0             # rebaja si j está justo después de i en el disco
ATAJO = 12.0               # el contiguo que encaja con un costo menor no se compara con más
MAX_PEGADOS = 64           # clusters sin marcadores que se pegan a un nodo, como mucho
MAX_CANDIDATOS = 2000      # por cola y número de marcador: los más cercanos en el disco
MAX_CACHE = 3000           # nodos analizados que se guardan (cada uno ~ un cluster)


@dataclass
class Foto:
    """Una foto a reensamblar: su cabecera ya leída y los clusters que forman su inicio."""
    clave: object                     # lo que la persona que llama quiera (para reconocerla)
    cabecera: Cabecera
    inicio: bytes                     # bytes desde el SOI hasta el final de los clusters de inicio
    clusters: list[int]               # clusters del inicio (contiguos)


@dataclass
class Resultado:
    clave: object
    clusters: list[int]               # todos, en orden, desde el inicio
    tam: int                          # bytes hasta el FFD9 incluido
    uniones: int                      # saltos (cambios de sitio en el disco)


class Reensamblador:
    """Parallel Unique Path con costos bajo demanda.

    `leer(cluster)` devuelve los bytes de un cluster. `indexar` recibe los clusters que pueden
    entrar en una foto (ni de un archivo ya bueno ni cabeceras de otros) y se queda solo con
    los que parecen datos comprimidos de JPEG."""

    def __init__(self, leer: Callable[[int], bytes], tam_cluster: int,
                 cancel: Optional[Callable[[], None]] = None,
                 progreso: Optional[Callable[[str], None]] = None,
                 limite_s: float = 600.0) -> None:
        self.leer = leer
        self.cs = tam_cluster
        self.cancel = cancel or (lambda: None)
        self.progreso = progreso or (lambda _m: None)
        self.limite_s = limite_s
        # por cluster: 0 = no candidato, 1 = sin marcadores, 2 + n = primer marcador n (8 = FFD9).
        # Un byte por cluster: una tarjeta formateada puede tener millones de candidatos.
        self._tipo = bytearray()
        self._nodos: dict[tuple[bytes, int], Optional[_Nodo]] = {}
        self._por_num: dict[int, array] = {}           # número del primer marcador -> clusters
        self.uniones_probadas = 0
        self.agotado = False                           # se paró por el límite de tiempo

    # --- índice de clusters candidatos (independiente de la cámara) ---
    def indexar(self, clusters, vistazo: Optional[Callable[[int], bytes]] = None) -> int:
        """`vistazo(k)`, opcional: los primeros bytes del cluster, para descartar rápido lo
        que no es una foto sin leer el cluster entero."""
        for n, k in enumerate(clusters):
            if n & 0xFFF == 0:
                self.cancel()
            if vistazo is not None:
                v = vistazo(k)
                if _AJENO.search(v) and b"\xff\xd9" not in v:
                    continue
            b = _escanear(self.leer(k))
            if b is None:
                continue
            if k >= len(self._tipo):
                self._tipo.extend(bytes(k + 1 - len(self._tipo) + 65536))
            if b.marcas:
                num = b.marcas[0][1]
                num = 8 if num == 9 else num
                self._tipo[k] = 2 + num
                self._por_num.setdefault(num, array("q")).append(k)
            else:
                self._tipo[k] = 1
        for v in self._por_num.values():      # normalmente ya vienen en orden
            if any(a > b for a, b in zip(v, v[1:])):
                v[:] = array("q", sorted(v))
        return sum(len(v) for v in self._por_num.values())

    def _libre(self, k: int) -> bool:
        return 0 <= k < len(self._tipo) and self._tipo[k] != 0

    def _sin_marcas(self, k: int) -> bool:
        return 0 <= k < len(self._tipo) and self._tipo[k] == 1

    def _cercanos(self, num: int, t: int) -> list[int]:
        """Candidatos que empiezan con el marcador `num`, los más cercanos al cluster `t`
        (sobre todo hacia delante: la cámara escribe hacia delante)."""
        arr = self._por_num.get(num)
        if not arr:
            return []
        i = bisect_left(arr, t)
        atras = MAX_CANDIDATOS // 4
        return list(arr[i: i + MAX_CANDIDATOS - atras]) + list(arr[max(0, i - atras): i])

    def _nodo(self, c: Cabecera, k: int) -> Optional[_Nodo]:
        clave = (c.firma, k)
        if clave not in self._nodos:
            if len(self._nodos) >= MAX_CACHE:
                self._nodos.clear()
            if not (0 <= k < len(self._tipo)) or self._tipo[k] < 2:
                self._nodos[clave] = None
            else:
                cl = [k]
                datos = self.leer(k)
                if b"\xff\xd9" not in datos:
                    while (len(cl) <= MAX_PEGADOS and self._sin_marcas(cl[-1] + 1)):
                        cl.append(cl[-1] + 1)
                    datos += b"".join(self.leer(x) for x in cl[1:])
                self._nodos[clave] = _analizar(c, datos, 0, False, cl, self.cs)
        return self._nodos[clave]

    def _nodo_inicio(self, f: Foto) -> Optional[_Nodo]:
        cl = list(f.clusters)
        datos = f.inicio
        if not _MARCA.search(datos, f.cabecera.inicio_datos):
            while len(cl) <= MAX_PEGADOS and self._sin_marcas(cl[-1] + 1):
                cl.append(cl[-1] + 1)
                datos += self.leer(cl[-1])
        return _analizar(f.cabecera, datos, f.cabecera.inicio_datos, True, cl, self.cs)

    def _costo(self, c: Cabecera, a: _Nodo, b: _Nodo, j: int) -> Optional[float]:
        junta = a.cola + b.cabeza
        tip = max(a.tam_tipico, b.tam_tipico)
        if tip and not (tip / 4 <= len(junta) <= tip * 4):
            return None
        self.uniones_probadas += 1
        f = _franja(c, junta, c.mcus_ultimo if b.num_ini == 8 else c.reinicio)
        if f is None:
            return None
        entra, sale = _bordes(c, f)
        lados = []
        if a.fin_borde is not None and a.fin_borde.shape == entra.shape:
            lados.append(float(np.abs(a.fin_borde - entra).mean()))
        if b.ini_borde is not None and b.num_ini != 8 and b.ini_borde.shape == sale.shape:
            lados.append(float(np.abs(sale - b.ini_borde).mean()))
        v = float(np.mean(lados)) if lados else SIN_BORDES
        return v - (CONTIGUO if j == a.clusters[-1] + 1 else 0.0)

    def _sucesores(self, c: Cabecera, a: _Nodo, n_rst: int, usados: set[int]) -> list[tuple[float, int]]:
        """Uniones posibles desde la cola `a`, ordenadas por costo. Si el contiguo encaja con
        un costo bajo, solo ese (atajo)."""
        if a.fin or a.num_fin < 0:
            return []
        sig = (a.num_fin + 1) % 8
        esperados = c.rst_esperados

        def admisible(j: int) -> Optional[_Nodo]:
            if j in usados or not self._libre(j):
                return None
            b = self._nodo(c, j)
            if b is None or b.num_ini not in (sig, 8):
                return None
            total = n_rst + b.n_rst
            if total > esperados or (b.fin and total != esperados):
                return None
            if b.num_ini == 8 and n_rst != esperados:
                return None
            return b

        contiguo = a.clusters[-1] + 1
        b = admisible(contiguo)
        if b is not None:
            v = self._costo(c, a, b, contiguo)
            if v is not None and v <= ATAJO:
                return [(v, contiguo)]
        salida = []
        for num in (sig, 8):
            for j in self._cercanos(num, contiguo):
                self.cancel()
                b = admisible(j)
                if b is None:
                    continue
                v = self._costo(c, a, b, j)
                if v is not None:
                    salida.append((v, j))
        salida.sort()
        return salida

    def reensamblar(self, fotos: list[Foto]) -> list[Resultado]:
        t0 = time.monotonic()
        usados: set[int] = set()
        for f in fotos:
            usados.update(f.clusters)
        estado = {}                        # índice -> [nodos, n_rst, sucesores]
        for i, f in enumerate(fotos):
            n = self._nodo_inicio(f)
            if n is None or n.fin:
                continue
            usados.update(n.clusters)
            estado[i] = [[n], n.n_rst, None]
        cerradas: dict[int, list[_Nodo]] = {}
        while estado:
            self.cancel()
            if time.monotonic() - t0 > self.limite_s:
                self.agotado = True
                break
            mejor = None
            for i in list(estado):
                nodos, n_rst, suc = estado[i]
                c = fotos[i].cabecera
                if suc is None:
                    suc = self._sucesores(c, nodos[-1], n_rst, usados)
                    estado[i][2] = suc
                while suc and suc[0][1] in usados:
                    suc.pop(0)
                    if not suc:
                        # quizá el atajo se lo llevó otra foto: se recalcula entero
                        suc = self._sucesores(c, nodos[-1], n_rst, usados)
                        estado[i][2] = suc
                if not suc:
                    del estado[i]            # no se puede seguir: la foto se queda como estaba
                    continue
                if mejor is None or suc[0][0] < mejor[0]:
                    mejor = (suc[0][0], i, suc[0][1])
            if mejor is None:
                break
            _, i, j = mejor
            nodos, n_rst, _ = estado[i]
            b = self._nodo(fotos[i].cabecera, j)
            nodos.append(b)
            usados.update(b.clusters)
            estado[i] = [nodos, n_rst + b.n_rst, None]
            if b.fin:
                cerradas[i] = nodos
                del estado[i]
            self.progreso(f"{len(cerradas)} fotos reunidas")
        salida = []
        for i, nodos in sorted(cerradas.items()):
            cl = [k for n in nodos for k in n.clusters]
            saltos = sum(1 for a, b in zip(cl, cl[1:]) if b != a + 1)
            tam = (len(cl) - 1) * self.cs + nodos[-1].bytes_fin
            salida.append(Resultado(fotos[i].clave, cl, tam, saltos))
        return salida
