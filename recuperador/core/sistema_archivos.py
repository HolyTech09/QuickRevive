"""Lectura tolerante de tablas de particiones y de FAT12/16/32 y exFAT.

Aqui el sistema de archivos solo sirve de PISTA: da el tamano de cluster, donde
empieza el area de datos, las cadenas de clusters y los nombres del directorio.
Nunca se confia en el: la recuperacion se guia por el contenido de los archivos.

Todo trabaja sobre un objeto `datos` de solo lectura que admite `len()` y cortes
`datos[a:b]` (un mmap abierto en modo lectura o unos bytes).

FAT12/16/32: las dos copias del indice (FAT1 y FAT2) se comparan entrada por
entrada y de cada una se toma el valor mas creible (ver `_fusionar_fats`).

exFAT (offsets comprobados con la especificacion de Microsoft, secciones 3.1, 6 y 7):
suma de la region de arranque, mapa de bits de asignacion, bandera NoFatChain
(archivo en un solo tramo: su FAT no vale y no se lee), suma del conjunto de
entradas (SetChecksum), nombres largos, entradas borradas y fechas.
"""
from __future__ import annotations

import struct
import sys
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterator, Optional

SECTOR = 512
_TIPOS_EXTENDIDA = (0x05, 0x0F, 0x85)


@dataclass
class Particion:
    inicio: int          # desplazamiento en bytes dentro de la imagen
    tam: int             # bytes
    esquema: str         # "MBR" | "GPT" | "SIN_TABLA"
    tipo: str = ""       # codigo MBR en hexadecimal o GUID de tipo


@dataclass
class EntradaDir:
    nombre: str          # nombre largo si existe; si no, el corto 8.3
    cluster: int         # primer cluster
    tam: int             # tamano en bytes segun el directorio
    es_directorio: bool = False
    borrada: bool = False
    nombre_corto: str = ""
    # --- campos anadidos (todos con valor por defecto) ---
    contiguo: bool = False                 # exFAT NoFatChain: un solo tramo seguido, sin FAT
    suma_ok: Optional[bool] = None         # exFAT: la suma del conjunto cuadra; None = no aplica (FAT)
    tam_valido: Optional[int] = None       # exFAT ValidDataLength (bytes realmente escritos)
    creado: Optional[datetime] = None      # hora local de la camara, sin zona
    modificado: Optional[datetime] = None
    accedido: Optional[datetime] = None
    desfase_utc: Optional[int] = None      # exFAT: minutos respecto a UTC de `modificado`, si consta


def _fecha_dos(fecha: int, hora: int, centesimas: int = 0) -> Optional[datetime]:
    """Fecha y hora en formato DOS (16 + 16 bits). None si no es una fecha posible.

    Fecha: bits 15-9 ano-1980, 8-5 mes, 4-0 dia. Hora: 15-11 h, 10-5 min, 4-0 seg/2.
    `centesimas` (0-199) anade hasta 1,99 s.
    """
    if fecha == 0:
        return None
    try:
        dt = datetime(1980 + (fecha >> 9), (fecha >> 5) & 15, fecha & 31,
                      hora >> 11, (hora >> 5) & 63, (hora & 31) * 2)
    except ValueError:
        return None
    if 0 < centesimas <= 199:
        dt += timedelta(milliseconds=10 * centesimas)
    return dt


# --------------------------------------------------------------------------
# Particiones
# --------------------------------------------------------------------------

def localizar_particiones(datos) -> list[Particion]:
    """Particiones de la imagen: MBR (con logicas), GPT o "superfloppy" sin tabla.

    Devuelve lista vacia si no se reconoce nada.
    """
    total = len(datos)
    if total < SECTOR:
        return []
    if _parametros(datos, 0, total) is not None:
        # el primer sector ya es el arranque de un volumen: no hay tabla
        return [Particion(0, total, "SIN_TABLA")]
    s0 = datos[0:SECTOR]
    partes: list[Particion] = []
    if s0[510:512] == b"\x55\xaa":
        partes = _leer_mbr(datos, s0, total)
    if not partes:
        partes = _leer_gpt(datos, total)
    return partes


def _leer_mbr(datos, s0: bytes, total: int) -> list[Particion]:
    partes: list[Particion] = []
    for i in range(4):
        e = s0[446 + i * 16: 462 + i * 16]
        tipo = e[4]
        lba, n = struct.unpack_from("<II", e, 8)
        if tipo == 0 or lba == 0:
            continue
        if tipo == 0xEE:
            gpt = _leer_gpt(datos, total)
            if gpt:
                return gpt
            continue
        if tipo in _TIPOS_EXTENDIDA:
            partes.extend(_leer_extendida(datos, lba, total))
            continue
        ini = lba * SECTOR
        if ini >= total:
            continue
        tam = n * SECTOR
        if tam == 0 or ini + tam > total:
            tam = total - ini
        partes.append(Particion(ini, tam, "MBR", f"{tipo:02X}"))
    return partes


def _leer_extendida(datos, lba_base: int, total: int) -> list[Particion]:
    partes: list[Particion] = []
    actual = lba_base
    vistos = set()
    while actual not in vistos and len(vistos) < 64:
        vistos.add(actual)
        s = datos[actual * SECTOR: actual * SECTOR + SECTOR]
        if len(s) < SECTOR or s[510:512] != b"\x55\xaa":
            break
        e1, e2 = s[446:462], s[462:478]
        lba1, n1 = struct.unpack_from("<II", e1, 8)
        if e1[4] and lba1:
            ini = (actual + lba1) * SECTOR
            if ini < total:
                tam = min(n1 * SECTOR, total - ini) or (total - ini)
                partes.append(Particion(ini, tam, "MBR", f"{e1[4]:02X}"))
        lba2 = struct.unpack_from("<I", e2, 8)[0]
        if e2[4] in _TIPOS_EXTENDIDA and lba2:
            actual = lba_base + lba2
        else:
            break
    return partes


def _leer_gpt(datos, total: int) -> list[Particion]:
    for ss in (512, 4096):
        h = datos[ss: ss + 92]
        if len(h) < 92 or h[:8] != b"EFI PART":
            continue
        lba_ent = struct.unpack_from("<Q", h, 72)[0]
        n, tam_ent = struct.unpack_from("<II", h, 80)
        if not (128 <= tam_ent <= 1024):
            continue
        partes: list[Particion] = []
        for i in range(min(n, 256)):
            o = lba_ent * ss + i * tam_ent
            e = datos[o: o + tam_ent]
            if len(e) < 48 or e[:16] == b"\x00" * 16:
                continue
            primero, ultimo = struct.unpack_from("<QQ", e, 32)
            ini = primero * ss
            if primero == 0 or ultimo < primero or ini >= total:
                continue
            tam = min((ultimo - primero + 1) * ss, total - ini)
            partes.append(Particion(ini, tam, "GPT", e[:16].hex()))
        if partes:
            return partes
    return []


# --------------------------------------------------------------------------
# Sector de arranque
# --------------------------------------------------------------------------

def _parametros(datos, base: int, total: int, leer_en: Optional[int] = None) -> Optional[dict]:
    """Interpreta el sector de arranque en `base`. None si no es FAT ni exFAT.

    `leer_en` permite leer el sector de otro sitio (la copia de reserva) pero
    calcular toda la geometria respecto a `base`, que es donde empieza el volumen.
    """
    donde = base if leer_en is None else leer_en
    b = datos[donde: donde + SECTOR]
    if len(b) < SECTOR:
        return None
    if b[3:11] == b"EXFAT   ":
        p = _parametros_exfat(b, base, total)
        if p is not None:
            p["suma_ok"] = _suma_arranque_exfat(datos, donde, p["tam_sector"])
        return p
    if b[3:7] == b"NTFS":
        return None
    bps = struct.unpack_from("<H", b, 11)[0]
    if bps not in (512, 1024, 2048, 4096):
        return None
    spc = b[13]
    if spc == 0 or spc & (spc - 1):
        return None
    res = struct.unpack_from("<H", b, 14)[0]
    nfats = b[16]
    if res == 0 or not (1 <= nfats <= 4):
        return None
    if b[21] != 0xF0 and b[21] < 0xF8:
        return None
    raiz_ent, tot16 = struct.unpack_from("<HH", b, 17)
    fatsz16 = struct.unpack_from("<H", b, 22)[0]
    tot32, fatsz32 = struct.unpack_from("<II", b, 32)
    fatsz = fatsz16 or fatsz32
    if fatsz == 0:
        return None
    disponibles = (total - base) // bps
    sectores = tot16 or tot32
    if sectores == 0 or sectores > disponibles:
        sectores = disponibles          # imagen recortada o campo danado
    raiz_sect = (raiz_ent * 32 + bps - 1) // bps
    datos_sect = res + nfats * fatsz + raiz_sect
    if datos_sect >= sectores:
        return None
    nclus = (sectores - datos_sect) // spc
    if fatsz16 == 0:
        tipo, bits = "FAT32", 32
    elif nclus < 4085:
        tipo, bits = "FAT12", 12
    else:
        tipo, bits = "FAT16", 16
    nclus = min(nclus, fatsz * bps * 8 // bits - 2)
    if nclus < 1:
        return None
    raiz_fija = None
    if tipo != "FAT32":
        raiz_fija = (base + (res + nfats * fatsz) * bps, raiz_ent * 32)
    return dict(
        tipo=tipo, bits=bits, base=base, tam_sector=bps, tam_cluster=bps * spc,
        inicio_datos=base + datos_sect * bps, n_clusters=nclus,
        inicio_fat=base + res * bps, tam_fat=fatsz * bps, n_fats=nfats,
        cluster_raiz=struct.unpack_from("<I", b, 44)[0] if tipo == "FAT32" else 0,
        raiz_fija=raiz_fija, medio=b[21],
    )


def _parametros_exfat(b: bytes, base: int, total: int) -> Optional[dict]:
    fat_off, fat_len, heap_off, nclus, raiz = struct.unpack_from("<IIIII", b, 80)
    bps_bits, spc_bits, nfats = b[108], b[109], b[110]
    if not (9 <= bps_bits <= 12) or spc_bits > 25 or fat_off == 0 or heap_off == 0:
        return None
    bps = 1 << bps_bits
    csize = bps << spc_bits
    inicio_datos = base + heap_off * bps
    if inicio_datos >= total:
        return None
    nclus = min(nclus, (total - inicio_datos) // csize, fat_len * bps // 4 - 2)
    if nclus < 1:
        return None
    return dict(
        tipo="EXFAT", bits=32, base=base, tam_sector=bps, tam_cluster=csize,
        inicio_datos=inicio_datos, n_clusters=nclus,
        inicio_fat=base + fat_off * bps, tam_fat=fat_len * bps, n_fats=max(1, nfats),
        cluster_raiz=raiz, raiz_fija=None, medio=0xF8,
        # VolumeFlags (106) bit 0 = ActiveFat: solo puede ser 1 si hay dos FAT (TexFAT)
        fat_activa=1 if (nfats == 2 and b[106] & 1) else 0,
    )


def _suma_arranque_exfat(datos, donde: int, bps: int) -> Optional[bool]:
    """Comprueba la suma de la region de arranque de exFAT que empieza en `donde`.

    Especificacion, figura 1: suma de 32 bits sobre los 11 primeros sectores sin los
    bytes 106, 107 (VolumeFlags) y 112 (PercentInUse); el sector siguiente la repite.
    None si la region no cabe en la imagen.
    """
    reg = datos[donde: donde + 12 * bps]
    if len(reg) < 12 * bps:
        return None
    s = 0
    for i, x in enumerate(reg[: 11 * bps]):
        if i == 106 or i == 107 or i == 112:
            continue
        s = ((0x80000000 if s & 1 else 0) + (s >> 1) + x) & 0xFFFFFFFF
    return s == struct.unpack_from("<I", reg, 11 * bps)[0]


def _codigo_u32() -> str:
    for cod in ("I", "L"):
        if array(cod).itemsize == 4:
            return cod
    raise RuntimeError("no hay entero de 32 bits en array")


def _cargar_fat(datos, p: dict, copia: int = 0) -> array:
    n = p["n_clusters"] + 2
    ini = p["inicio_fat"] + copia * p["tam_fat"]
    bits = p["bits"]
    if bits == 12:
        crudo = datos[ini: ini + (n * 3 + 1) // 2 + 1]
        crudo += b"\x00" * ((n * 3) // 2 + 2 - len(crudo))
        fat = array("H", bytes(2 * n))
        for i in range(n):
            o = i + i // 2
            v = crudo[o] | (crudo[o + 1] << 8)
            fat[i] = (v >> 4) if i & 1 else (v & 0x0FFF)
        return fat
    ancho = bits // 8
    crudo = datos[ini: ini + n * ancho]
    if len(crudo) < n * ancho:
        crudo += b"\x00" * (n * ancho - len(crudo))
    fat = array("H" if bits == 16 else _codigo_u32())
    fat.frombytes(crudo)
    if sys.byteorder != "little":
        fat.byteswap()
    return fat


def _firma_fuerte(h: bytes) -> bool:
    """¿Estos primeros bytes de un cluster son, sin apenas duda, el INICIO de un archivo?

    Mas exigente que mirar FF D8 FF: dentro de un AVI MJPEG hay cuadros JPEG que caen
    al principio de un cluster por casualidad y no son el inicio de nada.
    """
    if len(h) < 12:
        return False
    if h[:3] == b"\xff\xd8\xff" and h[6:10] in (b"Exif", b"JFIF"):
        return True
    return bytes(h[:4]) in _MAGIAS4 or h[4:8] == b"ftyp"


def _fusionar_fats(datos, p: dict, a: array, b: array) -> tuple[array, frozenset]:
    """Une FAT1 (`a`) y FAT2 (`b`) entrada por entrada. Devuelve (tabla, clusters en disputa).

    Donde las dos copias dicen lo mismo no hay nada que decidir. Si una copia esta
    entera a cero se usa la otra. En cada entrada `c` donde difieren se puntua el
    valor `v` de cada copia y gana el de mas puntos:

      -6  valor imposible (1, o mayor que el ultimo cluster sin ser marca de fin/malo),
          o un cluster que se apunta a si mismo
       0  "libre" o "cluster malo". Libre puntua menos que una cadena a proposito:
          si una copia conserva la cadena y la otra la borro, para recuperar
          interesa la cadena (luego el contenido decide).
      +3  fin de cadena, o un numero de cluster valido; y si es un numero valido:
          +2  es el consecutivo (c+1): las camaras escriben seguido
          +2  ninguna otra entrada (de las que no estan en disputa) apunta ya a v
          -3  otra entrada ya apunta a v (seria un enlace cruzado)
          -3  las dos copias dan v por libre (la cadena saltaria a un hueco)
          -5  el cluster v empieza con la firma clara de OTRO archivo
      -2  a la copia cuyo sector de 512 bytes (el que contiene la entrada) tiene mas
          valores imposibles que el mismo sector de la otra; -6 si tiene 4 o mas de
          diferencia: ese sector entero es basura y no se le cree nada.

    Empate: gana la copia cuyo primer byte es el descriptor de medio correcto y, si
    las dos lo tienen (o ninguna), FAT1, que es la que el sistema escribe primero.
    Aqui no se decodifica nada: los clusters en disputa se devuelven para que la
    recuperacion desconfie de ellos y confirme con el contenido.
    """
    if a == b:
        return a, frozenset()
    if b.count(0) == len(b):
        return a, frozenset()
    if a.count(0) == len(a):
        return b, frozenset()
    bits, fin, n = p["bits"], p["n_clusters"] + 2, len(a)
    masc = 0x0FFFFFFF if bits == 32 else (1 << bits) - 1
    copias = (a, b)
    preferida = 1 if ((b[0] & 0xFF) == p["medio"] and (a[0] & 0xFF) != p["medio"]) else 0
    fus = array(a.typecode, a)
    if preferida:
        fus[0], fus[1] = b[0], b[1]
    disputa = set()
    for i in range(0, n, 4096):
        if a[i: i + 4096] != b[i: i + 4096]:
            for j in range(max(i, 2), min(i + 4096, n)):
                if (a[j] ^ b[j]) & masc:      # en FAT32 los 4 bits altos no cuentan
                    disputa.add(j)
    if not disputa:
        return fus, frozenset()
    cands = set()
    for c in disputa:
        for t in copias:
            v = t[c] & masc
            if 2 <= v < fin:
                cands.add(v)
    apuntado = set()
    if cands:
        for c, v in enumerate(a):
            v &= masc
            if v in cands and c >= 2 and c not in disputa:
                apuntado.add(v)
    fin_cadena, malo = masc - 7, masc - 8

    def clase(v: int) -> str:
        if v == 0:
            return "L"
        if 2 <= v < fin:
            return "S"
        if v >= fin_cadena:
            return "F"
        return "M" if v == malo else "X"

    por_sector = 4096 // bits
    cache: dict[tuple[int, int], int] = {}

    def imposibles(k: int, c: int) -> int:
        s = c // por_sector
        r = cache.get((k, s))
        if r is None:
            t = copias[k]
            r = sum(1 for j in range(max(2, s * por_sector), min(n, (s + 1) * por_sector))
                    if clase(t[j] & masc) == "X")
            cache[(k, s)] = r
        return r

    def puntos(k: int, c: int) -> int:
        v = copias[k][c] & masc
        tipo = clase(v)
        if tipo == "X":
            s = -6
        elif tipo in "LM":
            s = 0
        elif tipo == "F":
            s = 3
        elif v == c:
            s = -6
        else:
            s = 3
            if v == c + 1:
                s += 2
            s += -3 if v in apuntado else 2
            if (a[v] & masc) == 0 and (b[v] & masc) == 0:
                s -= 3
            o = p["inicio_datos"] + (v - 2) * p["tam_cluster"]
            if _firma_fuerte(datos[o: o + 12]):
                s -= 5
        de_mas = imposibles(k, c) - imposibles(1 - k, c)
        if de_mas >= 4:
            s -= 6
        elif de_mas > 0:
            s -= 2
        return s

    for c in disputa:
        pa, pb = puntos(0, c), puntos(1, c)
        if pb > pa or (pb == pa and preferida == 1):
            fus[c] = b[c]
    return fus, frozenset(disputa)


# --------------------------------------------------------------------------
# Volumen
# --------------------------------------------------------------------------

class Volumen:
    """Un volumen FAT12/16/32 o exFAT dentro de la imagen (solo lectura)."""

    def __init__(self, datos, p: dict) -> None:
        self.datos = datos
        self.tipo: str = p["tipo"]
        self.base: int = p["base"]
        self.tam_sector: int = p["tam_sector"]
        self.tam_cluster: int = p["tam_cluster"]
        self.inicio_datos: int = p["inicio_datos"]
        self.n_clusters: int = p["n_clusters"]
        self.fin: int = self.n_clusters + 2          # primer numero de cluster no valido
        self.cluster_raiz: int = p["cluster_raiz"]
        self.raiz_fija: Optional[tuple[int, int]] = p["raiz_fija"]
        self._mascara = 0x0FFFFFFF if self.tipo == "FAT32" else 0xFFFFFFFF
        self._fat_activa: int = p.get("fat_activa", 0)
        # clusters cuya entrada difiere entre FAT1 y FAT2 (se eligio la mas creible,
        # pero conviene confirmar con el contenido)
        self.fat_dudosos: frozenset = frozenset()
        # exFAT: True/False segun cuadre la suma de la region de arranque usada
        self.arranque_ok: Optional[bool] = p.get("suma_ok")
        self._tramos: Optional[tuple[list[int], list[int]]] = None   # exFAT, bajo demanda
        self._mapa: Optional[bytes] = None
        self._mapa_leido = False
        self._apuntado: Optional[bytearray] = None
        if self.tipo == "EXFAT":
            self.fat = _cargar_fat(datos, p, self._fat_activa)
        else:
            self.fat = _cargar_fat(datos, p, 0)
            if p["n_fats"] > 1:
                # solo se comparan las dos primeras copias (mas de dos no se ve en tarjetas)
                self.fat, self.fat_dudosos = _fusionar_fats(datos, p, self.fat, _cargar_fat(datos, p, 1))

    @property
    def fin_datos(self) -> int:
        return self.inicio_datos + self.n_clusters * self.tam_cluster

    def offset(self, cluster: int) -> int:
        """Desplazamiento en la imagen del primer byte del cluster."""
        return self.inicio_datos + (cluster - 2) * self.tam_cluster

    def cluster_de(self, offset: int) -> int:
        return 2 + (offset - self.inicio_datos) // self.tam_cluster

    def _sig_fat(self, cluster: int) -> Optional[int]:
        """Lo que dice la FAT, sin mas."""
        if not (2 <= cluster < self.fin):
            return None
        v = self.fat[cluster] & self._mascara
        return v if 2 <= v < self.fin else None

    def siguiente(self, cluster: int) -> Optional[int]:
        """Cluster que sigue, o None si la cadena acaba o es invalida.

        FAT12/16/32: lo que dice la FAT (ya fusionada). exFAT: si el cluster esta
        dentro de un archivo contiguo (NoFatChain) el siguiente es el consecutivo
        hasta el final del archivo, y la FAT NO se lee; si no, la FAT.
        """
        if self.tipo == "EXFAT":
            t = self._tramo_de(cluster)
            if t is not None:
                return cluster + 1 if cluster + 1 < t[1] else None
        return self._sig_fat(cluster)

    def _cadena_fat(self, cluster: int, max_clusters: int) -> list[int]:
        lista: list[int] = []
        visto: set[int] = set()
        c: Optional[int] = cluster
        while c is not None and 2 <= c < self.fin and c not in visto and len(lista) < max_clusters:
            visto.add(c)
            lista.append(c)
            c = self._sig_fat(c)
        return lista

    # ---- exFAT: archivos contiguos y mapa de bits ----

    def _tramo_de(self, cluster: int) -> Optional[tuple[int, int]]:
        """(primer cluster, primero que ya no) del archivo contiguo que contiene `cluster`."""
        if self._tramos is None:
            self._cargar_tramos()
        inicios, finales = self._tramos
        i = bisect_right(inicios, cluster) - 1
        if i >= 0 and cluster < finales[i]:
            return inicios[i], finales[i]
        return None

    def _cargar_tramos(self) -> None:
        """Lee todos los directorios y anota donde esta cada archivo contiguo (NoFatChain).

        Solo cuentan los conjuntos cuya suma cuadra: con suma mala, el primer cluster
        y el tamano no son de fiar. Mandan los archivos vivos; un archivo borrado solo
        aporta el trozo inicial que sigue libre y que no pisa a un archivo vivo.

        "Vivo" exige ademas que el cluster de directorio donde se hallo este ocupado
        segun el mapa de bits: un directorio de antes de un formateo rapido sigue en
        la zona de datos con sus conjuntos "en uso" y la suma correcta, pero ya no
        manda sobre nada (se trata como un borrado).

        "Libre" lo dice el mapa de bits. Si el mapa no se pudo leer, se mira la FAT:
        un cluster con entrada distinta de cero pertenece a la cadena de otro archivo
        (los contiguos no escriben en la FAT), asi que ahi se corta el tramo.
        """
        self._tramos = ([], [])            # por si algo vuelve a entrar mientras se lee
        cs = self.tam_cluster
        vivos: list[tuple[int, int]] = []
        borrados: list[tuple[int, int]] = []
        try:
            for c_dir, e in self._entradas_exfat():
                if not e.contiguo or not e.suma_ok or e.tam <= 0:
                    continue
                n = -(-e.tam // cs)
                if e.cluster < 2 or e.cluster + n > self.fin:
                    continue
                vigente = not e.borrada and self.asignado(c_dir) is not False
                (vivos if vigente else borrados).append((e.cluster, e.cluster + n))
        except Exception:     # noqa: BLE001 - un directorio roto no debe impedir nada
            pass
        tramos: list[tuple[int, int]] = []
        for ini, fin in sorted(vivos):
            if tramos and ini < tramos[-1][1]:
                continue                    # se pisa con el anterior: se queda el primero
            tramos.append((ini, fin))
        ini_vivos = [t[0] for t in tramos]
        extra: list[tuple[int, int]] = []
        for ini, fin in sorted(borrados):
            if extra and ini < extra[-1][1]:
                continue
            i = bisect_right(ini_vivos, ini) - 1
            if i >= 0 and ini < tramos[i][1]:
                continue                    # empieza dentro de un archivo vivo
            if i + 1 < len(tramos):
                fin = min(fin, tramos[i + 1][0])
            k = ini
            while k < fin and self._libre_para_borrado(k):
                k += 1
            if k > ini:
                extra.append((ini, k))
        tramos = sorted(tramos + extra)
        self._tramos = ([t[0] for t in tramos], [t[1] for t in tramos])

    def _libre_para_borrado(self, cluster: int) -> bool:
        ocupado = self.asignado(cluster)
        if ocupado is None:                 # sin mapa de bits: lo que diga la FAT
            return (self.fat[cluster] & self._mascara) == 0
        return not ocupado

    @property
    def mapa_bits(self) -> Optional[bytes]:
        """Mapa de bits de asignacion de exFAT (bit i = cluster i+2, primero el bit bajo
        del primer byte; 1 = ocupado). None si no es exFAT o no se encuentra."""
        if not self._mapa_leido:
            self._mapa_leido = True
            if self.tipo == "EXFAT":
                try:
                    self._mapa = self._buscar_mapa()
                except Exception:     # noqa: BLE001
                    self._mapa = None
        return self._mapa

    def _buscar_mapa(self) -> Optional[bytes]:
        d, cs = self.datos, self.tam_cluster
        hace_falta = (self.n_clusters + 7) // 8

        def en_bloque(bloque: bytes) -> Optional[bytes]:
            for i in range(0, len(bloque) - 31, 32):
                # 0x81 = mapa de bits en uso; BitmapFlags (+1) bit 0 dice a que FAT acompana
                if bloque[i] != 0x81 or (bloque[i + 1] & 1) != self._fat_activa:
                    continue
                primero, largo = struct.unpack_from("<IQ", bloque, i + 20)
                if not (2 <= primero < self.fin) or largo < hace_falta or largo > 1 << 32:
                    continue
                n = -(-hace_falta // cs)
                cad = self._cadena_fat(primero, n)
                if len(cad) < n:            # FAT danada: el mapa se escribe seguido
                    cad = list(range(primero, min(primero + n, self.fin)))
                mapa = bytes(VistaCadena(d, self, cad)[0:hace_falta])
                k = primero - 2
                if len(mapa) == hace_falta and mapa[k >> 3] >> (k & 7) & 1:
                    return mapa             # el mapa se marca a si mismo como ocupado
            return None

        for c in self._cadena_fat(self.cluster_raiz, 4096):
            m = en_bloque(d[self.offset(c): self.offset(c) + cs])
            if m is not None:
                return m
        # raiz ilegible: la entrada del mapa va entre las primeras de algun cluster
        for c in range(2, self.fin):
            o = self.offset(c)
            if d[o] in (0x81, 0x83, 0x03, 0x82):
                m = en_bloque(d[o: o + 96])
                if m is not None:
                    return m
        return None

    def asignado(self, cluster: int) -> Optional[bool]:
        """¿El indice da este cluster por ocupado? None si no se sabe.

        exFAT: mapa de bits. FAT12/16/32: entrada de la FAT distinta de cero.
        """
        if not (2 <= cluster < self.fin):
            return None
        if self.tipo != "EXFAT":
            return (self.fat[cluster] & self._mascara) != 0
        m = self.mapa_bits
        k = cluster - 2
        if m is None or (k >> 3) >= len(m):
            return None
        return bool(m[k >> 3] >> (k & 7) & 1)

    def clusters_de(self, entrada: EntradaDir) -> list[int]:
        """Clusters del archivo de una entrada de directorio, segun el indice.

        Contiguo (exFAT NoFatChain): tramo directo, sin mirar la FAT. Si no, la
        cadena, cortada en los clusters que pide el tamano. Lista vacia si la
        entrada no apunta a nada valido. Es una pista: hay que validar el contenido.
        """
        n = -(-entrada.tam // self.tam_cluster)
        if n <= 0 or not (2 <= entrada.cluster < self.fin):
            return []
        if entrada.contiguo:
            return list(range(entrada.cluster, min(entrada.cluster + n, self.fin)))
        return self.cadena(entrada.cluster, n)

    def enlace_sospechoso(self, cluster: int) -> Optional[int]:
        """Si el salto que marca la FAT en `cluster` parece un bit volteado, devuelve el
        cluster consecutivo como hipotesis; si no, None. (Solo FAT12/16/32.)

        Se cumple cuando la entrada no dice "el siguiente", difiere de "el siguiente"
        en un solo bit, y el siguiente esta ocupado pero ninguna entrada apunta a el
        (es una cadena huerfana). No se corrige nada: quien llama confirma con el contenido.
        """
        sig = cluster + 1
        if self.tipo == "EXFAT" or not (2 <= cluster and sig < self.fin):
            return None
        x = (self.fat[cluster] & self._mascara) ^ sig
        if x == 0 or x & (x - 1):
            return None
        if (self.fat[sig] & self._mascara) == 0:
            return None
        if self._apuntado is None:
            ap = bytearray(self.fin)
            masc, fin = self._mascara, self.fin
            for i, v in enumerate(self.fat):
                v &= masc
                if i >= 2 and 2 <= v < fin:
                    ap[v] = 1
            self._apuntado = ap
        return None if self._apuntado[sig] else sig

    def _continuaciones(self, cluster: int) -> Iterator[bytes]:
        """Posibles continuaciones de un directorio exFAT tras `cluster`: lo que diga
        la FAT y el cluster consecutivo (directorio contiguo). La suma del conjunto
        dira cual es la buena."""
        vistos: set[int] = set()
        for sig, tope in ((self._sig_fat(cluster), self.tam_cluster),
                          (cluster + 1, max(self.tam_cluster, 19 * 32))):
            if sig is None or not (2 <= sig < self.fin) or sig in vistos:
                continue
            vistos.add(sig)
            o = self.offset(sig)
            yield self.datos[o: min(o + tope, self.fin_datos)]

    def cadena(self, cluster: int, max_clusters: Optional[int] = None) -> list[int]:
        """Cadena de clusters desde `cluster`, protegida contra ciclos.

        En exFAT, un archivo contiguo (NoFatChain) da su tramo seguido sin leer la FAT.
        """
        lista: list[int] = []
        visto: set[int] = set()
        c: Optional[int] = cluster
        while c is not None and 2 <= c < self.fin and c not in visto:
            visto.add(c)
            lista.append(c)
            if max_clusters is not None and len(lista) >= max_clusters:
                break
            c = self.siguiente(c)
        return lista

    def cadena_corregida(self, cluster: int, max_clusters: Optional[int] = None) -> Optional[list[int]]:
        """Como `cadena`, pero donde un enlace parece un bit volteado (`enlace_sospechoso`)
        sigue por el cluster consecutivo. None si la cadena no tiene enlaces sospechosos.
        Es solo otra hipotesis: quien llama la valida con el contenido."""
        lista: list[int] = []
        visto: set[int] = set()
        cambio = False
        c: Optional[int] = cluster
        while c is not None and 2 <= c < self.fin and c not in visto:
            visto.add(c)
            lista.append(c)
            if max_clusters is not None and len(lista) >= max_clusters:
                break
            alt = self.enlace_sospechoso(c)
            if alt is not None:
                cambio = True
                c = alt
            else:
                c = self.siguiente(c)
        return lista if cambio else None

    # ---- directorio ----

    def _entradas_exfat(self, ocupado=None) -> Iterator[tuple[int, EntradaDir]]:
        """(cluster de directorio donde se hallo, entrada) de todo el volumen exFAT."""
        d, cs = self.datos, self.tam_cluster
        for c in range(2, self.fin):
            if ocupado is not None and ocupado[c]:
                continue
            o = self.offset(c)
            if d[o] & 0x7F not in _EXFAT_TIPOS:
                continue
            bloque = d[o: o + cs]
            if _parece_dir_exfat(bloque[:256]):
                for e in _analizar_dir_exfat(bloque, lambda c=c: self._continuaciones(c)):
                    yield c, e

    def entradas(self, ocupado=None) -> Iterator[EntradaDir]:
        """Entradas de directorio halladas en todo el volumen.

        No se sigue el arbol (puede estar roto): se mira cada cluster que no este
        marcado en `ocupado` (secuencia indexable por numero de cluster) y se
        aceptan los que tienen aspecto de directorio.
        """
        d, cs = self.datos, self.tam_cluster
        if self.tipo == "EXFAT":
            for _c, e in self._entradas_exfat(ocupado):
                yield e
            return
        fat32 = self.tipo == "FAT32"
        if self.raiz_fija:
            ini, n = self.raiz_fija
            yield from _analizar_dir_fat(d[ini: ini + n], fat32)
        for c in range(2, self.fin):
            if ocupado is not None and ocupado[c]:
                continue
            o = self.offset(c)
            if d[o] == 0:
                continue
            if _parece_dir_fat(d[o: o + 256]):
                yield from _analizar_dir_fat(d[o: o + cs], fat32)


_MAGIAS4 = frozenset((b"\x89PNG", b"RIFF", b"GIF8", b"II*\x00", b"MM\x00*"))
_TOPE_PUNTUAR = 2_000_000


def _puntuar_geometria(datos, p: dict) -> int:
    """Cuantos clusters, segun la geometria `p`, empiezan con el inicio de una foto,
    un video o una carpeta. La geometria buena acierta; una desplazada, casi nunca."""
    ini, cs, n = p["inicio_datos"], p["tam_cluster"], p["n_clusters"]
    salto = max(1, n // _TOPE_PUNTUAR)
    puntos = 0
    for i in range(0, n, salto):
        o = ini + i * cs
        h = datos[o: o + 8]
        if len(h) < 8:
            break
        if h[0] == 0 and h[4] == 0:
            continue
        if (h[0] == 0xFF and h[1] == 0xD8 and h[2] == 0xFF) or bytes(h[:4]) in _MAGIAS4                 or h[4:8] == b"ftyp" or h == b".       ":
            puntos += 1
    return puntos


def _elegir_parametros(datos, cands: list[dict]) -> list[dict]:
    """Ordena las lecturas del arranque (principal y copias) de mas a menos creible.

    Un bit volteado en el arranque principal puede desplazar toda la zona de datos
    o acortar el volumen; la copia de reserva sirve de segunda opinion.
    """
    # exFAT: una region de arranque cuya suma cuadra esta tal como se escribio;
    # si alguna cuadra, las que no cuadran se descartan.
    buenas = [p for p in cands if p.get("suma_ok")]
    if buenas and len(buenas) < len(cands):
        cands = buenas
    if len(cands) < 2:
        return cands
    grupos: dict[tuple, list[dict]] = {}
    for p in cands:
        grupos.setdefault((p["inicio_datos"], p["tam_cluster"]), []).append(p)
    mejores = []
    for grupo in grupos.values():
        # misma geometria: manda la lectura que abarca mas (un tamano total recortado pierde datos)
        mejores.append(max(grupo, key=lambda p: p["n_clusters"]))
    if len(mejores) > 1:
        puntos = [_puntuar_geometria(datos, p) for p in mejores]
        orden = sorted(range(len(mejores)), key=lambda i: -puntos[i])     # estable: gana la principal
        mejores = [mejores[i] for i in orden]
    return mejores


def abrir_volumen(datos, inicio: int = 0) -> Optional[Volumen]:
    """Abre el volumen que empieza en `inicio`. None si no es FAT/exFAT reconocible
    (entonces la recuperacion trabaja por bloques de 512 bytes).

    El arranque principal se contrasta con su copia de reserva (sector 6 en FAT32,
    sector 12 en exFAT): si no dicen lo mismo, se usa la geometria que casa con los
    datos y, a igual geometria, la que abarca mas. En exFAT manda antes la suma de
    comprobacion de cada region: si una cuadra y la otra no, se usa la que cuadra.
    """
    total = len(datos)
    cands: list[dict] = []
    for desplaz in (0, 6 * SECTOR, 12 * SECTOR, 12 * 1024, 12 * 2048, 12 * 4096):
        p = _parametros(datos, inicio, total, leer_en=inicio + desplaz)
        if p is None:
            continue
        if desplaz and p["tipo"] not in ("FAT32", "EXFAT"):
            continue
        if desplaz > 12 * SECTOR and not (p["tipo"] == "EXFAT" and desplaz == 12 * p["tam_sector"]):
            continue        # copia de reserva de exFAT con sectores de mas de 512 bytes
        if p["inicio_datos"] + p["tam_cluster"] > total:
            continue
        cands.append(p)
    for p in _elegir_parametros(datos, cands):
        try:
            return Volumen(datos, p)
        except (struct.error, IndexError, ValueError):
            continue
    return None


def abrir_volumenes(datos) -> tuple[list[Volumen], list[Particion]]:
    """(volumenes reconocidos, particiones sin sistema de archivos reconocible)."""
    vols: list[Volumen] = []
    otras: list[Particion] = []
    for p in localizar_particiones(datos):
        v = abrir_volumen(datos, p.inicio)
        if v is not None:
            vols.append(v)
        else:
            otras.append(p)
    return vols, otras


# --------------------------------------------------------------------------
# Directorios FAT
# --------------------------------------------------------------------------

_PROHIBIDOS = frozenset(b'"*+,/:;<=>?[\\]|\x7f.') | frozenset(range(0x61, 0x7B))


def _entrada_plausible(e: bytes) -> bool:
    attr = e[11]
    if attr & 0x3F == 0x0F:   # trozo de nombre largo
        return e[26:28] == b"\x00\x00" and e[12] == 0 and (e[0] == 0xE5 or 1 <= (e[0] & 0x3F) <= 20)
    if attr & 0xC0:
        return False
    nombre = e[0:11]
    if nombre in (b".          ", b"..         "):
        return True
    if nombre[0] == 0x20:
        return False
    for i, c in enumerate(nombre):
        if i == 0 and c in (0xE5, 0x05):
            continue
        if c < 0x20 or c in _PROHIBIDOS:
            return False
    return True


def _parece_dir_fat(cab: bytes) -> bool:
    buenos = usados = 0
    for i in range(0, len(cab) - 31, 32):
        e = cab[i: i + 32]
        if e[0] == 0:
            break
        usados += 1
        if _entrada_plausible(e):
            buenos += 1
    return buenos >= 1 and buenos * 2 >= usados


def _suma_corta(nombre11: bytes) -> int:
    s = 0
    for c in nombre11:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xFF
    return s


def _texto_corto(e: bytes, borrada: bool) -> str:
    crudo = bytearray(e[0:11])
    if crudo[0] == 0x05:
        crudo[0] = 0xE5
    if borrada:
        crudo[0] = 0x5F   # '_' en lugar de la primera letra perdida
    base = bytes(crudo[0:8]).decode("cp437", "replace").rstrip()
    ext = bytes(crudo[8:11]).decode("cp437", "replace").rstrip()
    return f"{base}.{ext}" if ext else base


def _analizar_dir_fat(bloque: bytes, fat32: bool) -> Iterator[EntradaDir]:
    lfn: list[bytes] = []     # trozos en orden fisico (el ultimo trozo del nombre va primero)
    suma_lfn = -1
    for i in range(0, len(bloque) - 31, 32):
        e = bloque[i: i + 32]
        p = e[0]
        if p == 0:
            lfn = []
            continue          # tolerante: tras el "fin" puede haber entradas viejas utiles
        attr = e[11]
        if attr & 0x3F == 0x0F:
            if not _entrada_plausible(e):
                lfn = []
                continue
            if p != 0xE5 and p & 0x40:
                lfn = []
            if lfn and e[13] != suma_lfn:
                lfn = []
            suma_lfn = e[13]
            lfn.append(e[1:11] + e[14:26] + e[28:32])
            continue
        if not _entrada_plausible(e) or attr & 0x08:
            lfn = []
            continue
        borrada = p == 0xE5
        corto = _texto_corto(e, borrada)
        if corto in (".", ".."):
            lfn = []
            continue
        largo = ""
        if lfn and (borrada or suma_lfn == _suma_corta(e[0:11])):
            crudo = b"".join(reversed(lfn))
            texto = crudo.decode("utf-16-le", "replace")
            largo = texto.split("\x00", 1)[0].rstrip("￿")
        lfn = []
        alto, bajo = struct.unpack_from("<H", e, 20)[0], struct.unpack_from("<H", e, 26)[0]
        cluster = ((alto << 16) | bajo) if fat32 else bajo
        yield EntradaDir(
            nombre=largo or corto, cluster=cluster, tam=struct.unpack_from("<I", e, 28)[0],
            es_directorio=bool(attr & 0x10), borrada=borrada, nombre_corto=corto,
            creado=_fecha_dos(struct.unpack_from("<H", e, 16)[0], struct.unpack_from("<H", e, 14)[0], e[13]),
            modificado=_fecha_dos(struct.unpack_from("<H", e, 24)[0], struct.unpack_from("<H", e, 22)[0]),
            accedido=_fecha_dos(struct.unpack_from("<H", e, 18)[0], 0),
        )


# --------------------------------------------------------------------------
# Directorios exFAT
# --------------------------------------------------------------------------

# tipos de entrada sin el bit "en uso" (0x80)
_EXFAT_TIPOS = frozenset((0x01, 0x02, 0x03, 0x05, 0x40, 0x41, 0x20, 0x21))


def _parece_dir_exfat(cab: bytes) -> bool:
    pares = 0
    previo = -1
    for i in range(0, len(cab) - 31, 32):
        t = cab[i]
        if t == 0:
            break
        t &= 0x7F
        if t not in _EXFAT_TIPOS:
            return False
        if t == 0x40 and previo == 0x05:
            pares += 1
        if i == 0 and t in (0x01, 0x02, 0x03):
            pares += 1
        previo = t
    return pares >= 1


def _suma_conjunto(crudo) -> int:
    """SetChecksum de un conjunto de entradas (especificacion, figura 2)."""
    s = 0
    for i, x in enumerate(crudo):
        if i == 2 or i == 3:
            continue
        s = ((0x8000 if s & 1 else 0) + (s >> 1) + x) & 0xFFFF
    return s


def _leer_conjunto(buf: bytes, i: int, completo: bool = False):
    """Lee el conjunto Archivo + Flujo + Nombres que empieza en la entrada `i` de `buf`.

    Devuelve (EntradaDir o None, indice de la entrada siguiente, cortado). `cortado`
    es True si el conjunto se sale de `buf` (sigue en otro cluster); con
    `completo=True` no se avisa y se aprovecha lo que haya.

    Offsets (especificacion, tablas 27, 33 y 34):
      Archivo 0x85: +1 SecondaryCount, +2 SetChecksum, +4 atributos, +8/+12/+16 fecha de
        creacion/modificacion/acceso, +20/+21 centesimas, +22/+23/+24 desfase UTC.
      Flujo 0xC0: +1 banderas (bit 0 AllocationPossible, bit 1 NoFatChain), +3 largo del
        nombre, +8 ValidDataLength, +20 FirstCluster, +24 DataLength.
      Nombre 0xC1: +2 treinta bytes UTF-16 (15 letras).
    Al borrar solo se apaga el bit 0x80 del tipo de cada entrada; la suma se
    comprueba como si siguieran encendidos.
    """
    n = len(buf) // 32
    e = buf[i * 32: i * 32 + 32]
    if i + 1 >= n:
        return None, i + 1, not completo
    s = buf[(i + 1) * 32: (i + 2) * 32]
    if s[0] & 0x7F != 0x40:
        return None, i + 1, False
    largo_nombre = s[3]
    hacen_falta = -(-largo_nombre // 15)
    trozos = []
    j = i + 2
    while len(trozos) < hacen_falta:
        if j >= n:
            if not completo:
                return None, j, True
            break
        t = buf[j * 32: j * 32 + 32]
        if t[0] & 0x7F != 0x41:
            break
        trozos.append(t[2:32])
        j += 1
    secundarias = e[1]
    suma_ok = False
    if len(trozos) == hacen_falta and 1 + hacen_falta <= secundarias <= 18:
        if i + 1 + secundarias > n:
            if not completo:
                return None, j, True
        else:
            crudo = bytearray(buf[i * 32: (i + 1 + secundarias) * 32])
            for k in range(0, len(crudo), 32):
                crudo[k] |= 0x80
            suma_ok = _suma_conjunto(crudo) == struct.unpack_from("<H", e, 2)[0]
            if suma_ok:
                j = i + 1 + secundarias
    nombre = b"".join(trozos).decode("utf-16-le", "replace")[:largo_nombre]
    nombre = nombre.split("\x00", 1)[0]
    if not nombre:
        return None, max(j, i + 2), False
    atributos = struct.unpack_from("<H", e, 4)[0]
    t_crea, t_mod, t_acc = struct.unpack_from("<III", e, 8)
    desfase = None
    if e[23] & 0x80:                         # OffsetValid; 7 bits con signo, cuartos de hora
        v = e[23] & 0x7F
        desfase = (v - 128 if v >= 64 else v) * 15
    entrada = EntradaDir(
        nombre=nombre, cluster=struct.unpack_from("<I", s, 20)[0],
        tam=struct.unpack_from("<Q", s, 24)[0],
        es_directorio=bool(atributos & 0x10), borrada=not (e[0] & 0x80), nombre_corto="",
        contiguo=bool(s[1] & 0x02), suma_ok=suma_ok,
        tam_valido=struct.unpack_from("<Q", s, 8)[0],
        creado=_fecha_dos(t_crea >> 16, t_crea & 0xFFFF, e[20]),
        modificado=_fecha_dos(t_mod >> 16, t_mod & 0xFFFF, e[21]),
        accedido=_fecha_dos(t_acc >> 16, t_acc & 0xFFFF),
        desfase_utc=desfase,
    )
    return entrada, max(j, i + 2), False


def _analizar_dir_exfat(bloque: bytes, continuaciones=None) -> Iterator[EntradaDir]:
    """Entradas de un cluster de directorio exFAT.

    `continuaciones` (opcional) devuelve los bloques que podrian seguir a este
    cluster, para completar un conjunto que se corta al final; se queda con la
    continuacion cuya suma cuadra.
    """
    n = len(bloque) // 32
    i = 0
    while i < n:
        if bloque[i * 32] & 0x7F != 0x05:
            i += 1
            continue
        entrada, j, cortado = _leer_conjunto(bloque, i)
        if cortado:
            resto = bloque[i * 32:]
            entrada = None
            for ext in (continuaciones() if continuaciones is not None else ()):
                cand = _leer_conjunto(resto + ext, 0, True)[0]
                if cand is None:
                    continue
                if cand.suma_ok:
                    entrada = cand
                    break
                if entrada is None:
                    entrada = cand
            if entrada is None:
                entrada = _leer_conjunto(bloque, i, True)[0]
            j = i + 1
        if entrada is not None:
            yield entrada
        i = j


# --------------------------------------------------------------------------
# Vista de una cadena de clusters como si fuera un bloque seguido
# --------------------------------------------------------------------------

class VistaCadena:
    """Presenta una cadena de clusters (quiza fragmentada) como bytes contiguos.

    Admite `len()` y cortes `vista[a:b]`, igual que un mmap, sin copiar el archivo.
    """

    def __init__(self, datos, vol: Volumen, clusters: list[int]) -> None:
        self._d = datos
        cs = vol.tam_cluster
        self._ini_logico: list[int] = []
        self._tramos: list[tuple[int, int]] = []     # (offset en la imagen, bytes)
        pos = 0
        for c in clusters:
            o = vol.offset(c)
            if self._tramos and self._tramos[-1][0] + self._tramos[-1][1] == o:
                self._tramos[-1] = (self._tramos[-1][0], self._tramos[-1][1] + cs)
            else:
                self._ini_logico.append(pos)
                self._tramos.append((o, cs))
            pos += cs
        self._tam = pos

    def __len__(self) -> int:
        return self._tam

    @property
    def fragmentos(self) -> int:
        return len(self._tramos)

    def rangos(self) -> list[tuple[int, int]]:
        """Tramos (desplazamiento en la imagen, bytes) que componen la cadena."""
        return list(self._tramos)

    def __getitem__(self, clave):
        if isinstance(clave, int):
            if clave < 0:
                clave += self._tam
            b = self[clave: clave + 1]
            if not b:
                raise IndexError(clave)
            return b[0]
        a, b, paso = clave.indices(self._tam)
        if paso != 1:
            raise ValueError("solo cortes contiguos")
        if a >= b:
            return b""
        i = bisect_right(self._ini_logico, a) - 1
        partes = []
        while a < b and i < len(self._tramos):
            o, n = self._tramos[i]
            dentro = a - self._ini_logico[i]
            k = min(b - a, n - dentro)
            partes.append(self._d[o + dentro: o + dentro + k])
            a += k
            i += 1
        return partes[0] if len(partes) == 1 else b"".join(partes)
