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
    múltiplo de la fila, las filas ya apiladas (alto de las filas x ancho de la imagen).

    Es el bucle caliente de la voraz: todo en variables locales, sin funciones anidadas ni
    escrituras sueltas en arrays de numpy (cada una cuesta lo que diez operaciones)."""
    d = datos + b"\xff\xff\xff\xff"
    nbytes = len(datos)
    nbits = nbytes * 8
    lim = nbytes + 1
    pos = 0
    comp_y = c.comps[0]
    _, hy, vy, tqy, _, _ = comp_y
    plan = []                    # por bloque del MCU: (tabla DC, tabla AC, es Y)
    for (cid, h, v, _tq, td, ta) in c.comps:
        for _b in range(h * v):
            plan.append((c.dc[td], c.ac[ta], cid == comp_y[0]))
    n_y = mcus * hy * vy
    dcs = [0] * n_y
    acs_i: list[int] = []        # (bloque * 64 + k) de los AC de Y
    acs_v: list[int] = []
    by = 0
    for _ in range(mcus):
        for dct, act, es_y in plan:
            q = pos >> 3
            if q > lim:
                raise Invalido("se acabaron los bytes")
            v = dct[((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (8 - (pos & 7)) & 0xFFFF]
            if not v:
                raise Invalido("código Huffman inexistente")
            pos += v >> 8
            s = v & 0xFF
            if s:
                if s > 11:
                    raise Invalido("DC fuera de rango")
                q = pos >> 3
                x = ((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (24 - (pos & 7) - s) & ((1 << s) - 1)
                pos += s
                if es_y:
                    dcs[by] = x if x >= (1 << (s - 1)) else x - (1 << s) + 1
            k = 1
            base = by * 64
            while k < 64:
                q = pos >> 3
                if q > lim:
                    raise Invalido("se acabaron los bytes")
                v = act[((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (8 - (pos & 7)) & 0xFFFF]
                if not v:
                    raise Invalido("código Huffman inexistente")
                pos += v >> 8
                s = v & 15
                if s == 0:
                    if (v & 0xFF) >> 4 == 15:
                        k += 16
                        if k > 63:
                            raise Invalido("ZRL fuera del bloque")
                        continue
                    break
                k += (v & 0xFF) >> 4
                if k > 63:
                    raise Invalido("coeficiente fuera del bloque")
                q = pos >> 3
                x = ((d[q] << 16) | (d[q + 1] << 8) | d[q + 2]) >> (24 - (pos & 7) - s) & ((1 << s) - 1)
                pos += s
                if es_y:
                    acs_i.append(base + k)
                    acs_v.append(x if x >= (1 << (s - 1)) else x - (1 << s) + 1)
                k += 1
            if es_y:
                by += 1
        if pos > nbits:
            raise Invalido("se acabaron los bytes")
    resto = nbits - pos
    if resto < 0 or resto >= 8:
        raise Invalido("no termina en el último byte")
    if resto:
        q = pos >> 3
        if ((d[q] << 8) | d[q + 1]) >> (16 - (pos & 7) - resto) & ((1 << resto) - 1) != (1 << resto) - 1:
            raise Invalido("relleno final distinto de unos")
    bloques_y = np.zeros(n_y * 64)
    if acs_i:
        bloques_y[np.array(acs_i)] = acs_v
    bloques_y = bloques_y.reshape(n_y, 64)
    bloques_y[:, 0] = np.cumsum(dcs)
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
    ini_borde: Optional[tuple] = None   # borde de entrada del primer intervalo entero (_bordes)
    fin_borde: Optional[tuple] = None   # borde de salida del último intervalo entero
    tam_tipico: int = 0
    bytes_fin: int = 0                # bytes útiles del último cluster (hasta FFD9 incluido)


def _bordes(c: Cabecera, f: np.ndarray) -> tuple[tuple, tuple]:
    """(borde de entrada, borde de salida) de un intervalo decodificado. Cada borde es
    (línea de píxeles, medias de los bloques de 8x8 que la tocan): la línea compara píxel a
    píxel; las medias quitan el grano, que en una foto con ruido tapa un empalme falso."""
    if not c.vertical:
        f = f.T
    w = f.shape[1] // 8 * 8
    def blq(banda):
        return banda[:, :w].reshape(banda.shape[0], -1, 8).mean(axis=(0, 2)).astype(np.float32)
    return ((f[0].astype(np.float32), blq(f[:8])), (f[-1].astype(np.float32), blq(f[-8:])))


def _dif(x: tuple, y: tuple) -> tuple[float, float]:
    """(diferencia media de las líneas, diferencia media de los bloques)."""
    v = np.abs(x[1] - y[1])
    return float(np.abs(x[0] - y[0]).mean()), (float(v.mean()), float(np.percentile(v, 90)), float(v.max()))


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
            n.ini_borde = _bordes(c, f0)[0]
        if f1 is not None:
            n.fin_borde = _bordes(c, f1)[1]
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
BLOQUE_MAX = 32.0          # trozo sin marcador: máxima diferencia entre la media de un bloque
                           # y la del de arriba. Sin un número de RST que lo ate a la foto,
                           # la cola de otra foto del mismo tamaño y tablas decodifica «exacto»
                           # (el Huffman se resincroniza) y el grano tapa el salto en la línea
                           # de píxeles; en las medias 8x8 no: en las pruebas las uniones
                           # buenas dan <= 28 (99 %) y las falsas >= 37.
SIN_MARCAS = -1            # clave de `_por_num` para los clusters sin ningún marcador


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
        self.ultimo_bloque = None                      # (media, p90, máx.) del último costo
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
                self._por_num.setdefault(SIN_MARCAS, array("q")).append(k)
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
            if not (0 <= k < len(self._tipo)) or self._tipo[k] == 0:
                self._nodos[clave] = None
            else:
                # un trozo puede empezar a mitad de un intervalo, en clusters sin ningún
                # marcador: entonces el nodo llega hasta el primer cluster con marcadores
                cl = [k]
                while self._tipo[cl[-1]] == 1 and len(cl) <= MAX_PEGADOS and self._libre(cl[-1] + 1):
                    cl.append(cl[-1] + 1)
                if self._tipo[cl[-1]] == 1:
                    self._nodos[clave] = None
                    return None
                datos = b"".join(self.leer(x) for x in cl)
                if b"\xff\xd9" not in datos:
                    n0 = len(cl)
                    while (len(cl) - n0 < MAX_PEGADOS and self._sin_marcas(cl[-1] + 1)):
                        cl.append(cl[-1] + 1)
                    datos += b"".join(self.leer(x) for x in cl[n0:])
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

    def _costo(self, c: Cabecera, a: _Nodo, b: _Nodo, j: int,
               borde: Optional[tuple] = None) -> Optional[float]:
        """Diferencia en los bordes de la unión (menor = encaja mejor). `borde`: el de salida
        del último intervalo entero del camino, para cuando `a` no tiene ninguno entero
        (clusters pequeños o intervalos largos). Un trozo que empieza sin marcador no tiene
        número que lo ate a la foto: sin un borde medible no se acepta."""
        junta = a.cola + b.cabeza
        tip = max(a.tam_tipico, b.tam_tipico)
        if tip and not (tip / 4 <= len(junta) <= tip * 4):
            return None
        self.uniones_probadas += 1
        f = _franja(c, junta, c.mcus_ultimo if b.num_ini == 8 else c.reinicio)
        if f is None:
            return None
        entra, sale = _bordes(c, f)
        lados, bloques = [], []
        previo = a.fin_borde if a.fin_borde is not None else borde
        if previo is not None and previo[0].shape == entra[0].shape:
            x, y = _dif(previo, entra)
            lados.append(x)
            bloques.append(y)
        if b.ini_borde is not None and b.num_ini != 8 and b.ini_borde[0].shape == sale[0].shape:
            x, y = _dif(sale, b.ini_borde)
            lados.append(x)
            bloques.append(y)
        self.ultimo_bloque = max(bloques, key=lambda q: q[2]) if bloques else None
        if self._sin_marcas(j) and (not lados or max(q[2] for q in bloques) > BLOQUE_MAX):
            return None
        v = float(np.mean(lados)) if lados else SIN_BORDES
        return v - (CONTIGUO if j == a.clusters[-1] + 1 else 0.0)

    def _sucesores(self, c: Cabecera, a: _Nodo, n_rst: int, usados: set[int],
                   borde: Optional[tuple] = None) -> list[tuple[float, int]]:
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
            v = self._costo(c, a, b, contiguo, borde)
            if v is not None and v <= ATAJO:
                return [(v, contiguo)]
        salida = []
        for num in (sig, 8, SIN_MARCAS):
            for j in self._cercanos(num, contiguo):
                self.cancel()
                b = admisible(j)
                if b is None:
                    continue
                v = self._costo(c, a, b, j, borde)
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
            estado[i] = [[n], n.n_rst, None, n.fin_borde]
        cerradas: dict[int, list[_Nodo]] = {}
        while estado:
            self.cancel()
            if time.monotonic() - t0 > self.limite_s:
                self.agotado = True
                break
            mejor = None
            for i in list(estado):
                nodos, n_rst, suc, borde = estado[i]
                c = fotos[i].cabecera
                if suc is None:
                    suc = self._sucesores(c, nodos[-1], n_rst, usados, borde)
                    estado[i][2] = suc
                while suc and suc[0][1] in usados:
                    suc.pop(0)
                    if not suc:
                        # quizá el atajo se lo llevó otra foto: se recalcula entero
                        suc = self._sucesores(c, nodos[-1], n_rst, usados, borde)
                        estado[i][2] = suc
                if not suc:
                    del estado[i]            # no se puede seguir: la foto se queda como estaba
                    continue
                if mejor is None or suc[0][0] < mejor[0]:
                    mejor = (suc[0][0], i, suc[0][1])
            if mejor is None:
                break
            _, i, j = mejor
            nodos, n_rst, _, borde = estado[i]
            c = fotos[i].cabecera
            b = self._nodo(c, j)
            nodos.append(b)
            usados.update(b.clusters)
            if b.fin_borde is not None:
                borde = b.fin_borde
            else:                              # el de la unión, que es el último entero
                f = _franja(c, nodos[-2].cola + b.cabeza, c.mcus_ultimo if b.num_ini == 8 else c.reinicio)
                borde = None if f is None else _bordes(c, f)[1]
            estado[i] = [nodos, n_rst + b.n_rst, None, borde]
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



# --------------------------------------------------------------------------
# Decodificador con estado (sin RST): para probar candidatos sin repetir el prefijo
# --------------------------------------------------------------------------

class _DecDC:
    """Decodifica un barrido secuencial sin RST guardando solo lo que hace falta para seguir
    (posición de bit, predictores DC, número de MCU) y los DC de Y de cada bloque, que son
    la imagen a 1/8 (DC·q₀/8 + 128, lo mismo que da libjpeg en modo borrador).

    El prefijo de la foto se decodifica UNA vez; cada candidato solo sus primeros MCU desde
    ese estado. Un candidato falso se delata en las primeras decenas de bloques: sus DC no
    siguen a los de la fila de arriba."""

    def __init__(self, c: Cabecera) -> None:
        self.c = c
        comp_y = c.comps[0]
        self.hy, self.vy = comp_y[1], comp_y[2]
        self.plan = []
        for i, (cid, h, v, _tq, td, ta) in enumerate(c.comps):
            for b in range(h * v):
                self.plan.append((c.dc[td], c.ac[ta], i, b if cid == comp_y[0] else -1))
        self.q0 = float(c.cuant[comp_y[3]][0])
        self.w = c.mcus_fila
        self.filas_mcu = -(-c.alto // (8 * c.vmax))
        self.img = np.full((self.filas_mcu * self.vy, self.w * self.hy), np.nan, dtype=np.float32)
        # estado: bytes sin relleno que quedan por decodificar, bit dentro de ellos, etc.
        self.cola = b""
        self.bit = 0
        self.preds = [0] * len(c.comps)
        self.mcu = 0
        self.ff_al_final = False      # el último byte crudo fue FF (su 00 vendrá después)

    @staticmethod
    def _sin_relleno(raw: bytes, ff_previo: bool) -> tuple[Optional[bytes], bool, bool]:
        """(bytes sin relleno o None si hay un marcador ajeno, termina en FFD9, acaba en FF)."""
        if ff_previo:
            if not raw:
                return b"", False, True
            if raw[0] == 0xD9:
                return b"", True, False
            if raw[0] != 0x00:
                return None, False, False
            raw = raw[1:]
        fin = raw.find(b"\xff\xd9")
        cerrada = fin >= 0
        if cerrada:
            raw = raw[:fin]
        acaba_ff = (not cerrada) and raw.endswith(b"\xff") and (raw.count(b"\xff") - raw.count(b"\xff\x00")) == 1
        if acaba_ff:
            raw = raw[:-1]
        if raw.count(b"\xff") != raw.count(b"\xff\x00"):
            return None, cerrada, False
        return raw.replace(b"\xff\x00", b"\xff"), cerrada, acaba_ff

    def _correr(self, d: bytes, bit: int, preds: list[int], mcu: int, max_mcus: int,
                img: Optional[np.ndarray]):
        """Decodifica MCU enteros desde `bit` mientras quepan en `d`. Devuelve (bit, preds,
        mcu, dcs) con dcs = [(fila, col, valor 1/8)] de Y. Lanza Invalido si no encaja."""
        nbits = len(d) * 8
        dd = d + b"\xff\xff\xff\xff"
        lim = len(d) + 1
        total = self.filas_mcu * self.w
        hy, vy, w, q8 = self.hy, self.vy, self.w, self.q0 / 8.0
        dcs = []
        preds = list(preds)
        hechos = 0
        while mcu < total and hechos < max_mcus:
            pos = bit
            p2 = list(preds)
            nuevos = []
            try:
                for dct, act, ci, by in self.plan:
                    q = pos >> 3
                    if q > lim:
                        raise Invalido("bytes")
                    v = dct[((dd[q] << 16) | (dd[q + 1] << 8) | dd[q + 2]) >> (8 - (pos & 7)) & 0xFFFF]
                    if not v:
                        raise Invalido("código Huffman inexistente")
                    pos += v >> 8
                    s = v & 0xFF
                    if s:
                        if s > 11:
                            raise Invalido("DC fuera de rango")
                        q = pos >> 3
                        x = ((dd[q] << 16) | (dd[q + 1] << 8) | dd[q + 2]) >> (24 - (pos & 7) - s) & ((1 << s) - 1)
                        pos += s
                        p2[ci] += x if x >= (1 << (s - 1)) else x - (1 << s) + 1
                    if by >= 0:
                        fy, cx = divmod(mcu, w)
                        nuevos.append((fy * vy + by // hy, cx * hy + by % hy, p2[ci] * q8 + 128.0))
                    k = 1
                    while k < 64:
                        q = pos >> 3
                        if q > lim:
                            raise Invalido("bytes")
                        v = act[((dd[q] << 16) | (dd[q + 1] << 8) | dd[q + 2]) >> (8 - (pos & 7)) & 0xFFFF]
                        if not v:
                            raise Invalido("código Huffman inexistente")
                        pos += v >> 8
                        s = v & 15
                        if s == 0:
                            if (v & 0xFF) >> 4 == 15:
                                k += 16
                                continue
                            break
                        k += ((v & 0xFF) >> 4) + 1
                        pos += s
                    if k > 64:
                        raise Invalido("coeficiente fuera del bloque")
            except Invalido:
                if pos >= nbits - 64:
                    break                     # se acabaron los bytes a mitad del MCU
                raise
            if pos > nbits:
                break                         # este MCU no cabe entero: se queda para luego
            bit, preds = pos, p2
            mcu += 1
            hechos += 1
            dcs.extend(nuevos)
        if img is not None:
            for r, cx, val in dcs:
                img[r, cx] = val
        return bit, preds, mcu, dcs

    def avanzar(self, raw: bytes) -> bool:
        """Añade bytes crudos del camino y decodifica todo lo que quepa. False si no encajan."""
        sin, cerrada, acaba_ff = self._sin_relleno(raw, self.ff_al_final)
        if sin is None:
            return False
        d = self.cola + sin
        try:
            bit, preds, mcu, _ = self._correr(d, self.bit, self.preds, self.mcu, 1 << 30, self.img)
        except Invalido:
            return False
        self.cola, self.bit = d[bit >> 3:], bit & 7
        self.preds, self.mcu, self.ff_al_final = preds, mcu, acaba_ff
        return True

    def probar(self, raw: bytes, base: float, max_mcus: int) -> Optional[float]:
        """Puntuación de seguir con `raw` (menor = sigue mejor), sin tocar el estado. None si
        no encaja o si los primeros bloques ya no siguen a los de arriba."""
        sin, _cerrada, _ff = self._sin_relleno(raw, self.ff_al_final)
        if sin is None:
            return None
        d = self.cola + sin
        umbral = _umbral(base)
        try:
            # 1) atajo: unos pocos MCU y comparación con la fila de bloques de arriba
            b1, p1, m1, dcs = self._correr(d, self.bit, self.preds, self.mcu, 16, None)
            if not dcs:
                return None
            difs = [abs(v - self.img[r - 1, cx]) for r, cx, v in dcs
                    if r > 0 and not np.isnan(self.img[r - 1, cx])]
            if difs and float(np.mean(difs)) > 2 * umbral:
                return None
            # 2) hasta completar la fila de MCU siguiente, y saltos entre filas de bloques
            _, _, m2, dcs2 = self._correr(d, b1, p1, m1, max_mcus, None)
        except Invalido:
            return None
        todos = dcs + dcs2
        if m2 - self.mcu < min(max_mcus, 4):
            return None
        filas = sorted({r for r, _c, _v in todos})
        nuevo = {}
        for r, cx, v in todos:
            nuevo[(r, cx)] = v
        r0 = max(0, filas[0] - 4)
        r1 = filas[-1]
        sub = self.img[r0: r1 + 1].copy()
        for (r, cx), v in nuevo.items():
            sub[r - r0, cx] = v
        completas = set(i for i in range(len(sub)) if not np.isnan(sub[i]).any())
        primera_nueva = filas[0] - r0
        viejos, nuevos_s = [], []
        for i in sorted(completas):
            if i + 1 in completas:
                (viejos if i + 1 < primera_nueva else nuevos_s).append(float(np.abs(sub[i + 1] - sub[i]).mean()))
        if not nuevos_s:
            return None
        v = max(nuevos_s)
        # un borde natural que ya venía de arriba (un horizonte que se difumina) no es salto
        return v if v <= _umbral(max([base] + viejos)) else None


# --------------------------------------------------------------------------
# Reensamblado secuencial: fotos sin marcas de reinicio (o con trozos sin marcador)
# --------------------------------------------------------------------------
#
# Sin RST, la predicción DC y la posición de bit siguen de un cluster al siguiente: no se
# puede probar una unión suelta. Se hace como Pal, Sencar y Memon (2008): se decodifica el
# prefijo REAL de la foto más el candidato y se mira si la imagen sigue. Para que sea barato
# se usa libjpeg (Pillow) en modo borrador a 1/8: solo los DC, unos 60 ms para 12 MP.
# Un empalme falso hace saltar el nivel de gris en la fila donde empieza (el DC se predice
# mal desde ahí): en las fotos reales de la tarjeta Nikon, de ~5 a ~50 de diferencia media.

SALTO_MIN = 12.0           # diferencia media entre filas que siempre se ve como salto
SALTO_VECES = 4.0          # ... o tantas veces la mediana de la parte buena
FILAS_PRUEBA = 3           # filas de bloques nuevas que se miran al probar un candidato
MAX_SECUENCIALES = 600     # candidatos por corte (los más cercanos)
MAX_CORTES = 64            # cortes por foto, como mucho
INTENTOS = 3               # candidatos que se prueban a fondo en cada corte, de mejor a peor


def _filas(a: np.ndarray) -> int:
    """Filas de bloques decodificadas: libjpeg rellena lo que falta con 128 exacto."""
    nz = np.flatnonzero((a != 128).any(axis=1))
    return int(nz[-1]) + 1 if len(nz) else 0


def _saltos(a: np.ndarray, hasta: int) -> np.ndarray:
    """s[r] = diferencia media entre la fila de bloques r y la r + 1 (hasta `hasta` filas)."""
    b = a[:hasta].astype(np.int16)
    return np.abs(np.diff(b, axis=0)).mean(axis=1) if len(b) > 1 else np.zeros(0)


def _picos(s: np.ndarray, m: int = 2) -> np.ndarray:
    """Cuánto sobresale cada salto de los saltos a `m` filas de distancia. Un borde natural
    (un horizonte) se reparte en varias filas seguidas; un empalme falso deja un pico
    aislado: el DC sale mal justo ahí y lo de después es liso. La fila de MCU donde cae el
    corte queda mitad de cada foto, así que el pico puede ocupar dos saltos seguidos: por
    eso se compara con los de `m` filas más allá (m = alto del MCU a 1/8 + 1). En las fotos
    reales: 2,6 · 45 · 43 · 4,2 en un empalme contra 23 · 28 · 28 · 31 · 23 de un horizonte."""
    n = len(s)
    if n < 2:
        return np.zeros(n)
    idx = np.arange(n)
    antes = s[np.clip(idx - m, 0, n - 1)]
    despues = s[np.clip(idx + m, 0, n - 1)]
    antes = np.where(idx - m >= 0, antes, despues)
    despues = np.where(idx + m < n, despues, antes)
    return s - np.maximum(antes, despues)


def _umbral(base: float) -> float:
    return max(SALTO_VECES * base, base + SALTO_MIN)


EMPALME_VECES = 3.0        # empalmes_sanos: pico máximo, en veces el salto típico de la foto


def empalmes_sanos(datos: bytes, uniones: list[int], ver: Callable[[bytes], Optional[np.ndarray]],
                   vmax: int) -> bool:
    """Segunda opinión sobre una foto reunida: ¿hay un salto en la imagen junto a alguna
    unión? `uniones`: posición en `datos` donde empieza cada trozo; `ver`: luminancia a 1/8
    (solo los DC, modo borrador de libjpeg), donde el grano no tapa nada.

    Que el intervalo de la unión decodifique exacto no basta: con dos fotos del mismo tamaño
    y las mismas tablas, la cola de una seguida del trozo de otra también decodifica (el
    Huffman se resincroniza) y los bordes a los dos lados del intervalo encajan, porque son
    de la misma foto: el salto queda DENTRO del intervalo. La fila de cada unión es hasta
    donde llega la imagen con solo los bytes de antes; ahí no puede haber un pico aislado."""
    if not uniones:
        return True
    a = ver(datos)
    if a is None:
        return True                       # la validación normal ya dirá que no abre
    s = _saltos(a, len(a))
    if len(s) < 3:
        return True
    m = vmax + 1
    p = _picos(s, m)
    base = float(np.median(s))
    u = max(EMPALME_VECES * base, base + SALTO_MIN)     # solo se mira la ventana de la unión
    for o in uniones:
        pre = ver(datos[:o])
        if pre is None:
            continue
        f = _filas(pre)
        if (p[max(0, f - m - 1): f + m] > u).any():
            return False
    return True


class Secuencial:
    """Reúne fotos una a una: busca el primer corte del tramo contiguo y, en cada corte, el
    cluster libre con el que la imagen sigue sin salto. Usa el índice de un Reensamblador."""

    def __init__(self, indice: "Reensamblador", ver: Callable[[bytes], Optional[np.ndarray]],
                 cancel: Optional[Callable[[], None]] = None, limite_s: float = 600.0) -> None:
        self.ix = indice
        self.ver = ver                    # bytes -> luminancia a 1/8 (o None si no abre)
        self.cancel = cancel or (lambda: None)
        self.limite_s = limite_s
        self.decodificaciones = 0
        self.agotado = False
        self.margen = 3
        self._ritmo = 0.0
        self.max_candidatos = MAX_SECUENCIALES

    def _datos(self, cl: list[int], ini_datos: int) -> tuple[bytes, bool]:
        """Bytes del camino, cortados tras el FFD9 (fuera de la cabecera). (bytes, cerrada)."""
        d = b"".join(self.ix.leer(k) for k in cl)
        p = d.find(b"\xff\xd9", ini_datos)
        return (d, False) if p < 0 else (d[: p + 2], True)

    def _mirar(self, cl: list[int], ini_datos: int):
        """(luminancia a 1/8 o None, cerrada). None también si lo decodificado no avanza
        con los bytes: libjpeg se para (y rellena con gris) ante datos que no encajan, y una
        imagen cortada así no da ningún salto que delate el empalme."""
        self.decodificaciones += 1
        d, cerrada = self._datos(cl, ini_datos)
        a = self.ver(d)
        if a is None:
            return None, cerrada
        f = _filas(a)
        if cerrada and f < a.shape[0] - self.margen:
            return None, cerrada
        if not cerrada and self._ritmo and f < 0.6 * self._ritmo * (len(d) - ini_datos) - self.margen:
            return None, cerrada
        return a, cerrada

    def _sano(self, a: np.ndarray, desde: int, base: float) -> bool:
        """¿Ninguna fila completa (a partir de `desde`) da un salto? La última fila de MCU
        (`self.margen` filas a 1/8) puede estar a medias y no se mira."""
        f = _filas(a)
        s = _saltos(a, max(0, f - self.margen))
        return not (_picos(s, self.margen)[max(0, desde):] > _umbral(base)).any()

    def _contiguos(self, k: int, ocupados: set[int]) -> list[int]:
        sig = []
        while len(sig) < 4096 and k not in ocupados and self.ix._libre(k):
            sig.append(k)
            if b"\xff\xd9" in self.ix.leer(k):
                break
            k += 1
        return sig

    def _aprender(self, a: np.ndarray, cl: list[int], ini_datos: int, base: float) -> float:
        """Con una parte buena de al menos 8 filas: mediana de los saltos y filas por byte."""
        f = _filas(a)
        if f > 8:
            s = _saltos(a, f - self.margen)
            base = float(np.median(s)) if len(s) else base
            d, _c = self._datos(cl, ini_datos)
            self._ritmo = f / max(1, len(d) - ini_datos)       # filas por byte de esta foto
        return base

    def _extender(self, cl: list[int], ini_datos: int, ocupados: set[int], base: float, desde: int):
        """Alarga `cl` con los clusters contiguos libres mientras la imagen siga sana.
        Avanza doblando el paso (1, 2, 4… clusters) y, al primer fallo, busca el punto exacto
        por bisección. Al final quita los clusters que no añaden filas: con datos de otra foto
        libjpeg suele pararse sin dejar ningún pico. Devuelve (camino, cerrada, filas, base)."""
        sig = self._contiguos(cl[-1] + 1, ocupados)
        a0, cer0 = self._mirar(cl, ini_datos)
        if a0 is None:
            return list(cl), False, 0, base
        estado = {0: (a0, cer0)}          # contiguos aceptados -> (imagen, cerrada)
        lo, paso, hi = 0, 1, len(sig)
        while lo < hi:
            self.cancel()
            mid = min(hi, lo + paso)
            a, cer = self._mirar(cl + sig[:mid], ini_datos)
            if a is not None and self._sano(a, desde, base):
                lo = mid
                estado[lo] = (a, cer)
                if not self._ritmo:
                    base = self._aprender(a, cl + sig[:lo], ini_datos, base)
                paso *= 2
            else:
                hi = mid - 1
                paso = 1                  # bisección entre lo y el fallo
                while lo < hi:
                    self.cancel()
                    m2 = (lo + hi + 1) // 2
                    a, cer = self._mirar(cl + sig[:m2], ini_datos)
                    if a is not None and self._sano(a, desde, base):
                        lo = m2
                        estado[lo] = (a, cer)
                    else:
                        hi = m2 - 1
                break
        # recorte: cada cluster del final tiene que añadir filas en proporción a sus bytes
        if self._ritmo:
            while lo > 0 and not estado[lo][1]:
                previo = estado.get(lo - 1)
                if previo is None:
                    previo = self._mirar(cl + sig[:lo - 1], ini_datos)
                    estado[lo - 1] = previo
                if previo[0] is None:
                    break
                gano = _filas(estado[lo][0]) - _filas(previo[0])
                if gano >= 0.4 * self._ritmo * len(self.ix.leer(sig[lo - 1])):
                    break
                lo -= 1
        a, cerrada = estado[lo]
        camino = cl + sig[:lo]
        base = self._aprender(a, camino, ini_datos, base)
        return camino, cerrada, _filas(a), base

    def _candidatos(self, t: int, con_rst: bool) -> list[int]:
        claves = [SIN_MARCAS, 8] + (list(range(8)) if con_rst else [])
        cand = []
        for c in claves:
            cand += self.ix._cercanos(c, t)
        # por distancia en el disco; lo de atrás cuenta 1,5 veces (la cámara escribe hacia
        # delante, pero rellena huecos que dejaron fotos borradas)
        cand.sort(key=lambda j: (j - t) if j > t else 1.5 * (t - j))
        return cand[:self.max_candidatos]

    def _probar(self, cl: list[int], j: int, ini_datos: int, ocupados: set[int], bytes_fila: float,
                f0: int, base: float) -> Optional[float]:
        run = [j]
        n = len(self.ix.leer(j))
        while (n < bytes_fila * (FILAS_PRUEBA + 1) and len(run) < 16
               and b"\xff\xd9" not in self.ix.leer(run[-1])
               and run[-1] + 1 not in ocupados and self.ix._libre(run[-1] + 1)):
            run.append(run[-1] + 1)
            n += len(self.ix.leer(run[-1]))
        a, _ = self._mirar(cl + run, ini_datos)
        if a is None:
            return None
        f = _filas(a)
        if f <= f0:
            return None
        s = _saltos(a, max(0, f - self.margen))
        # desde la fila de MCU que el prefijo dejó a medias (ahí empieza el candidato)
        nuevos = _picos(s, self.margen)[max(0, f0 - self.margen - 1): f0 + FILAS_PRUEBA * self.margen]
        if not len(nuevos):
            return None
        v = float(nuevos.max())
        return v if v <= _umbral(base) else None

    def reunir(self, inicio: list[int], ini_datos: int, con_rst: bool,
               usados: set[int], vmax: int = 2, cab: Optional[Cabecera] = None) -> Optional[list[int]]:
        """Camino completo (hasta el FFD9) de la foto que empieza en los clusters `inicio`, o
        None. Los clusters que usa se añaden a `usados` solo si sale entera. `vmax`: alto del
        MCU en bloques (2 con 4:2:0). Con `cab` y sin RST, los candidatos se prueban desde el
        estado del decodificador (`_DecDC`) en vez de decodificar el prefijo cada vez."""
        t0 = time.monotonic()
        self.margen = vmax + 1
        self._ritmo = 0.0
        cl, cerrada, sanas, base = self._extender(list(inicio), ini_datos, usados | set(inicio),
                                                  5.0, 0)
        dec = None
        if cab is not None and not con_rst and not cerrada:
            dec = _DecDC(cab)
            d0, _c = self._datos(cl, ini_datos)
            if not dec.avanzar(d0[ini_datos:]):
                dec = None
        for _ in range(MAX_CORTES):
            if cerrada:
                break
            if time.monotonic() - t0 > self.limite_s:
                self.agotado = True
                return None
            d, _c = self._datos(cl, ini_datos)
            bytes_fila = max(512.0, (len(d) - ini_datos) / max(1, sanas))
            ocupados = usados | set(cl)
            puntos = []
            for j in self._candidatos(cl[-1], con_rst):
                self.cancel()
                if j in ocupados:
                    continue
                if dec is not None:
                    self.decodificaciones += 1
                    faltan = dec.w - dec.mcu % dec.w
                    v = dec.probar(self.ix.leer(j), base, faltan + dec.w)
                else:
                    v = self._probar(cl, j, ini_datos, ocupados, bytes_fila, sanas, base)
                if v is not None:
                    puntos.append((v, j))
            # el mejor puede ser un cluster que empieza bien y luego no sigue (el final de
            # otra foto, con relleno): se prueban unos pocos, de mejor a peor
            base0 = base
            for _v, j in sorted(puntos)[:INTENTOS]:
                cl2, cerrada, sanas2, base = self._extender(cl + [j], ini_datos, ocupados,
                                                            base0, sanas - self.margen - 1)
                if sanas2 > sanas or cerrada:
                    break
            else:
                return None                   # ninguno avanzó: mejor no inventar
            if dec is not None and not cerrada:
                nuevo = b"".join(self.ix.leer(k) for k in cl2[len(cl):])
                if not dec.avanzar(nuevo):
                    dec = None
            cl, sanas = cl2, sanas2
        if not cerrada:
            return None
        usados.update(cl)
        return cl
