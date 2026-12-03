"""Pruebas de exFAT completo y de la fusion FAT1/FAT2 (sistema_archivos.py).

No hay formateador de exFAT a mano: las imagenes se escriben aqui byte a byte
siguiendo la especificacion de Microsoft
(https://learn.microsoft.com/en-us/windows/win32/fileio/exfat-specification):

  Arranque (tabla 4): +64 PartitionOffset, +72 VolumeLength, +80 FatOffset, +84 FatLength,
    +88 ClusterHeapOffset, +92 ClusterCount, +96 FirstClusterOfRootDirectory, +100 serie,
    +104 revision, +106 VolumeFlags, +108 BytesPerSectorShift, +109 SectorsPerClusterShift,
    +110 NumberOfFats, +112 PercentInUse. Region principal en los sectores 0-11 y copia
    en 12-23; el sector 11 (y 23) repite la suma de los 11 anteriores (figura 1).
  Mapa de bits 0x81 (tabla 20): +1 BitmapFlags, +20 FirstCluster, +24 DataLength.
  Archivo 0x85 (tabla 27): +1 SecondaryCount, +2 SetChecksum, +4 atributos, +8/+12/+16
    fechas, +20/+21 centesimas, +22/+23/+24 desfase UTC.
  Flujo 0xC0 (tabla 33): +1 banderas, +3 NameLength, +4 NameHash, +8 ValidDataLength,
    +20 FirstCluster, +24 DataLength.
  Nombre 0xC1 (tabla 34): +2 FileName (30 bytes).
"""
from __future__ import annotations

import hashlib
import io
import mmap
import random
import struct
import sys
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from recuperador.core import sistema_archivos as sa  # noqa: E402
from recuperador.core.recuperacion import recuperar  # noqa: E402
from recuperador.core.tipos import OK  # noqa: E402

IMAGEN_NIKON = RAIZ / "imagen" / "sd_nikon.img"
FIN = 0xFFFFFFFF


# --------------------------------------------------------------------------
# Constructor de imagenes exFAT
# --------------------------------------------------------------------------

def suma_arranque(sectores: bytes) -> int:
    s = 0
    for i, x in enumerate(sectores):
        if i in (106, 107, 112):
            continue
        s = ((0x80000000 if s & 1 else 0) + (s >> 1) + x) & 0xFFFFFFFF
    return s


def suma_conjunto(entradas: bytes) -> int:
    s = 0
    for i, x in enumerate(entradas):
        if i in (2, 3):
            continue
        s = ((0x8000 if s & 1 else 0) + (s >> 1) + x) & 0xFFFF
    return s


def hash_nombre(nombre: str) -> int:
    s = 0
    for x in nombre.upper().encode("utf-16-le"):
        s = ((0x8000 if s & 1 else 0) + (s >> 1) + x) & 0xFFFF
    return s


def marca(dt: datetime) -> tuple[int, int]:
    """(Timestamp de 32 bits, 10msIncrement) de exFAT."""
    t = ((dt.year - 1980) << 25) | (dt.month << 21) | (dt.day << 16) \
        | (dt.hour << 11) | (dt.minute << 5) | (dt.second // 2)
    return t, (dt.second % 2) * 100 + dt.microsecond // 10000


def conjunto(nombre: str, cluster: int, tam: int, contiguo: bool = True, carpeta: bool = False,
             creado: datetime | None = None, modificado: datetime | None = None,
             desfase: int | None = None, tam_valido: int | None = None) -> bytearray:
    """Conjunto de entradas Archivo + Flujo + Nombres, con su suma correcta."""
    u = nombre.encode("utf-16-le")
    trozos = [u[i: i + 30].ljust(30, b"\x00") for i in range(0, len(u), 30)]
    e = bytearray(32)
    e[0], e[1] = 0x85, 1 + len(trozos)
    struct.pack_into("<H", e, 4, 0x10 if carpeta else 0x20)
    for dt, pos_t, pos_c in ((creado, 8, 20), (modificado, 12, 21)):
        if dt is not None:
            t, c = marca(dt)
            struct.pack_into("<I", e, pos_t, t)
            e[pos_c] = c
    if modificado is not None:
        struct.pack_into("<I", e, 16, marca(modificado)[0])
    if desfase is not None:            # minutos; bit 7 = valido, 7 bits con signo en cuartos de hora
        e[22] = e[23] = e[24] = 0x80 | ((desfase // 15) & 0x7F)
    s = bytearray(32)
    s[0], s[1], s[3] = 0xC0, 0x03 if contiguo else 0x01, len(u) // 2
    struct.pack_into("<H", s, 4, hash_nombre(nombre))
    struct.pack_into("<Q", s, 8, tam if tam_valido is None else tam_valido)
    struct.pack_into("<IQ", s, 20, cluster, tam)
    todo = e + s + b"".join(b"\xc1\x00" + t for t in trozos)
    struct.pack_into("<H", todo, 2, suma_conjunto(todo))
    return todo


def borrar(c: bytearray) -> bytearray:
    """Como borra el sistema: apaga el bit 'en uso' de cada entrada y nada mas."""
    for k in range(0, len(c), 32):
        c[k] &= 0x7F
    return c


class ImagenExfat:
    SECT_FAT = 24

    def __init__(self, n_clusters: int = 400, spc_bits: int = 0, raiz: tuple[int, ...] = (4,)) -> None:
        self.n, self.spc_bits, self.cs = n_clusters, spc_bits, 512 << spc_bits
        self.fat = [0] * (n_clusters + 2)
        self.fat[0], self.fat[1] = 0xFFFFFFF8, FIN
        self.fat_len = -(-(n_clusters + 2) * 4 // 512)
        self.heap = self.SECT_FAT + self.fat_len
        self.datos = bytearray(n_clusters * self.cs)
        self.mapa = bytearray((n_clusters + 7) // 8)
        assert len(self.mapa) <= self.cs
        self.raiz_cl = list(raiz)
        self.dirs: dict[str, tuple[bytearray, list[int]]] = {"": (bytearray(), self.raiz_cl)}
        for cad in ([2], [3], self.raiz_cl):      # mapa de bits, tabla de mayusculas, raiz
            self.enlazar(cad)
            self.ocupar(cad)
        raiz_b = self.dirs[""][0]
        etiqueta = "PRUEBA".encode("utf-16-le")
        raiz_b += (b"\x83" + bytes([len(etiqueta) // 2]) + etiqueta).ljust(32, b"\x00")
        mapa = bytearray(32)
        mapa[0] = 0x81
        struct.pack_into("<IQ", mapa, 20, 2, len(self.mapa))
        mayus = bytearray(32)
        mayus[0] = 0x82
        struct.pack_into("<IQ", mayus, 20, 3, 16)
        raiz_b += mapa + mayus
        self.libre = max(self.raiz_cl) + 1

    def off(self, c: int) -> int:
        """Desplazamiento del cluster dentro de la imagen final."""
        return self.heap * 512 + (c - 2) * self.cs

    def ocupar(self, clusters) -> None:
        for c in clusters:
            self.mapa[(c - 2) >> 3] |= 1 << ((c - 2) & 7)

    def enlazar(self, clusters) -> None:
        for a, b in zip(clusters, list(clusters[1:]) + [FIN]):
            self.fat[a] = b

    def poner(self, contenido: bytes, clusters: list[int] | None = None) -> list[int]:
        n = max(1, -(-len(contenido) // self.cs))
        if clusters is None:
            clusters = list(range(self.libre, self.libre + n))
            self.libre += n
        assert len(clusters) == n and max(clusters) < self.n + 2
        for i, c in enumerate(clusters):
            trozo = contenido[i * self.cs: (i + 1) * self.cs]
            self.datos[(c - 2) * self.cs: (c - 2) * self.cs + len(trozo)] = trozo
        return clusters

    def archivo(self, nombre: str, contenido: bytes, clusters: list[int] | None = None,
                contiguo: bool = True, borrado: bool = False, en: str = "", **kw) -> list[int]:
        cl = self.poner(contenido, clusters)
        if not contiguo:
            self.enlazar(cl)            # un archivo contiguo NO escribe nada en la FAT
        if not borrado:
            self.ocupar(cl)
        c = conjunto(nombre, cl[0], len(contenido), contiguo, **kw)
        self.dirs[en][0].extend(borrar(c) if borrado else c)
        return cl

    def carpeta(self, nombre: str, clusters: list[int], contiguo: bool = True) -> None:
        self.ocupar(clusters)
        if not contiguo:
            self.enlazar(clusters)
        self.dirs[""][0].extend(conjunto(nombre, clusters[0], len(clusters) * self.cs, contiguo, carpeta=True))
        self.dirs[nombre] = (bytearray(), clusters)
        self.libre = max(self.libre, max(clusters) + 1)

    def arranque(self) -> bytes:
        b = bytearray(512)
        b[0:3] = b"\xeb\x76\x90"
        b[3:11] = b"EXFAT   "
        struct.pack_into("<QQIIIIIIHH", b, 64, 0, self.heap + (self.n << self.spc_bits), self.SECT_FAT,
                         self.fat_len, self.heap, self.n, self.raiz_cl[0], 0x12345678, 0x0100, 0)
        b[108], b[109], b[110], b[111], b[112] = 9, self.spc_bits, 1, 0x80, 0xFF
        b[510:512] = b"\x55\xaa"
        extendido = bytes(508) + b"\x00\x00\x55\xaa"
        region = bytes(b) + extendido * 8 + bytes(512) * 2          # 11 sectores
        return region + struct.pack("<I", suma_arranque(region)) * 128

    def bytes(self) -> bytearray:
        datos = bytearray(self.datos)
        datos[0: len(self.mapa)] = self.mapa
        for entradas, clusters in self.dirs.values():
            assert len(entradas) <= len(clusters) * self.cs, "no cabe el directorio"
            for i, c in enumerate(clusters):
                trozo = entradas[i * self.cs: (i + 1) * self.cs]
                datos[(c - 2) * self.cs: (c - 2) * self.cs + len(trozo)] = trozo
        fat = struct.pack(f"<{len(self.fat)}I", *self.fat).ljust(self.fat_len * 512, b"\x00")
        arr = self.arranque()
        return bytearray(arr + arr + fat + bytes(datos))


def abrir(img) -> sa.Volumen:
    vol = sa.abrir_volumen(bytes(img))
    assert vol is not None and vol.tipo == "EXFAT"
    return vol


def por_nombre(vol) -> dict:
    return {e.nombre: e for e in vol.entradas()}


def relleno(letra: bytes, n: int) -> bytes:
    return letra * n


# --------------------------------------------------------------------------
# exFAT: arranque y mapa de bits
# --------------------------------------------------------------------------

def test_exfat_geometria_arranque_y_mapa_de_bits():
    v = ImagenExfat(400, spc_bits=1)
    a = v.archivo("uno.bin", relleno(b"A", 3000))
    img = v.bytes()
    vol = abrir(img)
    assert vol.tam_cluster == 1024 and vol.n_clusters == 400 and vol.cluster_raiz == 4
    assert vol.inicio_datos == v.heap * 512 and vol.offset(a[0]) == v.off(a[0])
    assert vol.arranque_ok is True
    assert vol.mapa_bits == bytes(v.mapa)
    assert all(vol.asignado(c) is True for c in [2, 3, 4] + a)
    assert vol.asignado(a[-1] + 1) is False and vol.asignado(300) is False
    assert vol.asignado(1) is None and vol.asignado(402) is None


def test_exfat_mapa_de_bits_aunque_la_raiz_no_se_pueda_seguir():
    v = ImagenExfat(400)
    v.archivo("uno.bin", relleno(b"A", 600))
    img = v.bytes()
    struct.pack_into("<I", img, 96, 399)            # la raiz apunta a un cluster vacio...
    struct.pack_into("<I", img, 12 * 512 + 96, 399)  # ...en las dos copias del arranque
    vol = abrir(img)
    assert vol.arranque_ok is False
    assert vol.mapa_bits == bytes(v.mapa)


def test_exfat_arranque_principal_danado_usa_la_copia_con_suma_buena():
    v = ImagenExfat(400)
    a = v.archivo("uno.bin", relleno(b"A", 600))
    buena = abrir(v.bytes())
    # bit volteado en ClusterCount: la geometria es la misma pero el volumen "encoge"
    rota = v.bytes()
    struct.pack_into("<I", rota, 92, 400 ^ 0x100)
    vol = abrir(rota)
    assert vol.n_clusters == 400 and vol.arranque_ok is True
    # bit volteado en ClusterHeapOffset: toda la zona de datos se desplazaria
    rota = v.bytes()
    struct.pack_into("<I", rota, 88, v.heap ^ 0x8)
    vol = abrir(rota)
    assert vol.inicio_datos == buena.inicio_datos and vol.arranque_ok is True
    assert vol.cadena(a[0]) == a
    # la copia danada y la principal sana: se queda con la principal
    rota = v.bytes()
    struct.pack_into("<I", rota, 12 * 512 + 88, v.heap ^ 0x8)
    vol = abrir(rota)
    assert vol.inicio_datos == buena.inicio_datos and vol.arranque_ok is True
    # las dos sumas mal (el mismo campo sano): se abre igual, pero se dice
    rota = v.bytes()
    rota[11 * 512] ^= 1
    rota[23 * 512] ^= 1
    vol = abrir(rota)
    assert vol.inicio_datos == buena.inicio_datos and vol.arranque_ok is False


def test_suma_de_arranque_excluye_banderas_y_porcentaje():
    v = ImagenExfat(400)
    img = v.bytes()
    img[106] ^= 0x02        # VolumeFlags.VolumeDirty
    img[112] = 37           # PercentInUse
    assert abrir(img).arranque_ok is True
    img[100] ^= 0x01        # el numero de serie si entra en la suma
    del img[12 * 512: 24 * 512]     # sin copia: no hay segunda opinion
    img[12 * 512: 12 * 512] = bytes(12 * 512)
    assert abrir(img).arranque_ok is False


# --------------------------------------------------------------------------
# exFAT: NoFatChain, cadenas y vistas
# --------------------------------------------------------------------------

def test_exfat_archivo_contiguo_no_sigue_la_fat():
    v = ImagenExfat(400)
    contenido = bytes(random.Random(1).randbytes(5 * 512 - 100))
    a = v.archivo("VIDEO0001.MP4", contenido)
    b = v.archivo("VIDEO0002.MP4", relleno(b"B", 2000))
    # La FAT de un archivo contiguo no vale: aqui trae restos viejos que, de leerse,
    # mandarian a otro sitio, harian un ciclo o cortarian el archivo.
    v.fat[a[0]] = 300
    v.fat[a[1]] = a[0]
    v.fat[a[2]] = FIN
    v.fat[a[4]] = 250           # el ultimo: de seguirse, el archivo no acabaria donde debe
    img = bytes(v.bytes())
    vol = abrir(img)
    e = por_nombre(vol)["VIDEO0001.MP4"]
    assert e.contiguo is True and e.suma_ok is True and not e.borrada
    assert e.cluster == a[0] and e.tam == len(contenido) and e.tam_valido == len(contenido)
    assert vol.cadena(a[0]) == a                       # acaba en su ultimo cluster, no sigue en b
    assert vol.cadena(a[2]) == a[2:]                   # tambien desde la mitad
    assert vol.cadena(a[0], 2) == a[:2]
    assert vol.siguiente(a[1]) == a[2] and vol.siguiente(a[-1]) is None
    assert vol.clusters_de(e) == a
    assert vol.cadena(b[0]) == b
    vista = sa.VistaCadena(img, vol, vol.cadena(a[0]))
    assert vista.fragmentos == 1 and vista[0: len(contenido)] == contenido


def test_exfat_archivo_fragmentado_si_sigue_la_fat():
    v = ImagenExfat(400)
    contenido = bytes(random.Random(2).randbytes(4 * 512))
    cl = [50, 51, 90, 52]
    v.archivo("troceado.avi", contenido, clusters=cl, contiguo=False)
    img = bytes(v.bytes())
    vol = abrir(img)
    e = por_nombre(vol)["troceado.avi"]
    assert e.contiguo is False and e.suma_ok is True
    assert vol.cadena(50) == cl and vol.clusters_de(e) == cl
    vista = sa.VistaCadena(img, vol, vol.cadena(50))
    assert vista.fragmentos == 3 and vista[0: len(contenido)] == contenido


def test_exfat_suma_mala_no_se_usa_para_la_cadena():
    v = ImagenExfat(400)
    a = v.archivo("bueno.jpg", relleno(b"A", 3 * 512))
    b = v.archivo("volteado.jpg", relleno(b"B", 3 * 512))
    img = v.bytes()
    # bit volteado en DataLength de "volteado.jpg" (3 clusters -> 67)
    pos = img.index("volteado.jpg"[:3].encode("utf-16-le"), v.off(4)) - 2 - 32 + 24
    assert struct.unpack_from("<Q", img, pos)[0] == 3 * 512
    struct.pack_into("<Q", img, pos, 3 * 512 ^ 0x8000)
    vol = abrir(img)
    ent = por_nombre(vol)
    assert ent["bueno.jpg"].suma_ok is True
    assert ent["volteado.jpg"].suma_ok is False and ent["volteado.jpg"].tam == 3 * 512 ^ 0x8000
    assert vol.cadena(a[0]) == a
    assert vol.cadena(b[0]) == [b[0]]          # no hay tramo de fiar ni FAT: un solo cluster


# --------------------------------------------------------------------------
# exFAT: nombres largos y conjuntos que cruzan de cluster
# --------------------------------------------------------------------------

def test_exfat_nombres_largos():
    v = ImagenExfat(400, spc_bits=2)
    quince = "123456789012345"                                  # justo una entrada de nombre
    cuarenta = "Cumpleaños de la abuela Concepción 2026.jpg"     # tres entradas
    maximo = "ñ" * 251 + ".jpg"                                  # 255 letras: 17 entradas
    for nombre in ("a", quince, cuarenta, maximo):
        v.archivo(nombre, relleno(b"x", 100))
    ent = por_nombre(abrir(v.bytes()))
    assert set(ent) == {"a", quince, cuarenta, maximo}
    assert all(e.suma_ok and e.contiguo for e in ent.values())


@pytest.mark.parametrize("raiz,contigua", [((4, 5), False), ((4, 30), False)])
def test_exfat_conjunto_que_cruza_de_cluster_en_la_raiz(raiz, contigua):
    # cluster de 512 bytes = 16 entradas; la raiz ya lleva 3 (etiqueta, mapa, mayusculas)
    v = ImagenExfat(400, raiz=raiz)
    nombres = [f"foto{i:02d}.jpg" for i in range(4)]            # 3 entradas cada uno -> 15 usadas
    for n in nombres:
        v.archivo(n, relleno(b"x", 700))
    largo = "Este nombre es largo y se parte entre dos clusters.jpg"   # 2 + 4 entradas
    a = v.archivo(largo, relleno(b"L", 1500))
    v.archivo("despues.jpg", relleno(b"d", 100))
    vol = abrir(v.bytes())
    lista = list(vol.entradas())
    assert [e.nombre for e in lista] == nombres + [largo, "despues.jpg"]      # ni perdidos ni repetidos
    e = lista[4]
    assert e.suma_ok is True and e.cluster == a[0] and e.tam == 1500
    assert vol.cadena(a[0]) == a


def test_exfat_carpeta_contigua_con_conjunto_cruzado():
    v = ImagenExfat(400)
    v.carpeta("DCIM", [10, 11], contiguo=True)       # sin FAT: la continuacion es el consecutivo
    v.fat[10] = 200                                  # resto viejo en la FAT: no debe despistar
    v.libre = 20
    nombres = [f"DSC{i:05d}.JPG" for i in range(5)]  # 3 entradas cada uno -> 15 de 16
    cl = [v.archivo(n, relleno(b"x", 1100), en="DCIM") for n in nombres]
    partido = "DSC_partido_entre_clusters.JPG"       # 2 + 2 entradas
    p = v.archivo(partido, relleno(b"p", 1100), en="DCIM")
    vol = abrir(v.bytes())
    ent = por_nombre(vol)
    assert ent["DCIM"].es_directorio and ent["DCIM"].contiguo and ent["DCIM"].cluster == 10
    assert ent[partido].suma_ok is True and ent[partido].cluster == p[0]
    assert all(ent[n].cluster == c[0] and ent[n].suma_ok for n, c in zip(nombres, cl))
    assert vol.cadena(10) == [10, 11]
    assert len([e for e in vol.entradas() if e.nombre == partido]) == 1


# --------------------------------------------------------------------------
# exFAT: borrados y fechas
# --------------------------------------------------------------------------

def test_exfat_archivo_borrado_contiguo():
    v = ImagenExfat(400)
    vivo = v.archivo("vivo.jpg", relleno(b"V", 1000))
    borrado = v.archivo("borrado.mov", relleno(b"B", 4 * 512), borrado=True)
    img = bytes(v.bytes())
    vol = abrir(img)
    e = por_nombre(vol)["borrado.mov"]
    assert e.borrada is True and e.suma_ok is True and e.contiguo is True
    assert e.cluster == borrado[0] and e.tam == 4 * 512
    assert all(vol.asignado(c) is False for c in borrado)
    assert vol.cadena(borrado[0]) == borrado
    assert vol.clusters_de(e) == borrado
    assert sa.VistaCadena(img, vol, vol.cadena(borrado[0]))[0: e.tam] == relleno(b"B", 4 * 512)
    assert por_nombre(vol)["vivo.jpg"].borrada is False and vol.cadena(vivo[0]) == vivo


def test_exfat_borrado_con_el_espacio_reutilizado():
    v = ImagenExfat(400)
    viejo = v.archivo("viejo.mov", relleno(b"B", 6 * 512), clusters=list(range(100, 106)), borrado=True)
    # un archivo nuevo ocupa parte de lo que dejo libre el borrado
    nuevo = v.archivo("nuevo.jpg", relleno(b"N", 2 * 512), clusters=[103, 104])
    otro = v.archivo("pisa_el_inicio.jpg", relleno(b"P", 512), clusters=[200])
    v.archivo("viejo2.mov", relleno(b"C", 3 * 512), clusters=[200, 201, 202], borrado=True)
    v.ocupar([200])                     # el borrado de viejo2 no libera lo que ahora usa `otro`
    v.poner(relleno(b"P", 512), [200])
    vol = abrir(v.bytes())
    assert vol.cadena(100) == [100, 101, 102]          # el borrado solo llega hasta donde sigue libre
    assert vol.cadena(103) == nuevo
    assert vol.cadena(200) == otro                     # manda el archivo vivo
    assert viejo[0] == 100


def test_exfat_fechas():
    v = ImagenExfat(400)
    crea = datetime(2026, 11, 8, 10, 5, 35, 430000)
    mod = datetime(2026, 11, 8, 10, 6, 2)
    v.archivo("con_fecha.jpg", relleno(b"x", 10), creado=crea, modificado=mod, desfase=-360)
    v.archivo("japon.jpg", relleno(b"x", 10), modificado=mod, desfase=540)
    v.archivo("sin_fecha.jpg", relleno(b"x", 10))
    ent = por_nombre(abrir(v.bytes()))
    e = ent["con_fecha.jpg"]
    assert e.creado == crea and e.modificado == mod and e.accedido == mod
    assert e.desfase_utc == -360 and ent["japon.jpg"].desfase_utc == 540
    s = ent["sin_fecha.jpg"]
    assert s.creado is None and s.modificado is None and s.desfase_utc is None


def test_fecha_dos_rechaza_fechas_imposibles():
    assert sa._fecha_dos(0, 0) is None
    assert sa._fecha_dos((46 << 9) | (13 << 5) | 1, 0) is None          # mes 13
    assert sa._fecha_dos((46 << 9) | (2 << 5) | 30, 0) is None          # 30 de febrero
    assert sa._fecha_dos((46 << 9) | (2 << 5) | 28, 31 << 11) is None   # hora 31
    assert sa._fecha_dos((46 << 9) | (2 << 5) | 28, (23 << 11) | (59 << 5) | 29) \
        == datetime(2026, 2, 28, 23, 59, 58)


# --------------------------------------------------------------------------
# exFAT de punta a punta con recuperar()
# --------------------------------------------------------------------------

def hacer_jpeg(semilla: int, lado: int = 96) -> bytes:
    b = io.BytesIO()
    rnd = random.Random(semilla)
    Image.frombytes("RGB", (lado, lado), rnd.randbytes(lado * lado * 3)).save(b, "JPEG", quality=90)
    return b.getvalue()


def test_exfat_recuperar_con_archivos_contiguos(tmp_path):
    v = ImagenExfat(600, raiz=(4, 5))
    fotos = {"Boda de Lucía 001.jpg": hacer_jpeg(1), "Boda de Lucía 002.jpg": hacer_jpeg(2),
             "DSC00003.JPG": hacer_jpeg(3)}
    for nombre, datos in fotos.items():
        cl = v.archivo(nombre, datos)
        v.fat[cl[0]] = 500                  # restos en la FAT que no deben seguirse
    v.archivo("borrada.jpg", hacer_jpeg(4), borrado=True)
    ruta = tmp_path / "tarjeta.img"
    ruta.write_bytes(v.bytes())
    antes = hashlib.sha1(ruta.read_bytes()).hexdigest()
    res = {r.salida.name: r for r in recuperar(ruta, tmp_path / "sal") if r.salida is not None}
    assert set(res) == set(fotos) | {"borrada.jpg"}
    for nombre, datos in fotos.items():
        assert res[nombre].estado == OK and res[nombre].salida.read_bytes() == datos
    assert res["borrada.jpg"].salida.read_bytes() == hacer_jpeg(4)
    assert hashlib.sha1(ruta.read_bytes()).hexdigest() == antes         # el origen no se toca


# --------------------------------------------------------------------------
# FAT12/16/32: fusion de FAT1 y FAT2
# --------------------------------------------------------------------------

class ImagenFat:
    """Volumen FAT12/16/32 minimo con las dos copias de la FAT por separado."""

    def __init__(self, tipo: str, n_clusters: int) -> None:
        self.tipo, self.n = tipo, n_clusters
        self.bits = {"FAT12": 12, "FAT16": 16, "FAT32": 32}[tipo]
        self.res = 32 if tipo == "FAT32" else 1
        self.raiz_ent = 0 if tipo == "FAT32" else 512
        self.fatsz = -(-((n_clusters + 2) * self.bits) // (8 * 512))
        self.eoc = {12: 0xFFF, 16: 0xFFFF, 32: 0x0FFFFFFF}[self.bits]
        self.fat1 = [0] * (n_clusters + 2)
        self.fat1[0], self.fat1[1] = self.eoc & ~0xFF | 0xF8, self.eoc
        if tipo == "FAT32":
            self.fat1[2] = self.eoc
        self.fat2: list[int] | None = None       # None = igual que la primera
        self.datos = bytearray(n_clusters * 512)
        self.raiz = bytearray()

    @property
    def inicio_datos(self) -> int:
        return (self.res + 2 * self.fatsz + self.raiz_ent * 32 // 512) * 512

    def cadena(self, clusters: list[int], contenido: bytes = b"") -> list[int]:
        for a, b in zip(clusters, clusters[1:] + [self.eoc]):
            self.fat1[a] = b
        for i, c in enumerate(clusters):
            trozo = contenido[i * 512: (i + 1) * 512]
            self.datos[(c - 2) * 512: (c - 2) * 512 + len(trozo)] = trozo
        return clusters

    def separar(self) -> None:
        """A partir de aqui FAT1 y FAT2 se tocan por separado."""
        self.fat2 = list(self.fat1)

    def anotar(self, nombre83: str, cluster: int, tam: int, crudo: dict[int, bytes] | None = None) -> None:
        base, _, ext = nombre83.partition(".")
        e = bytearray(32)
        e[0:11] = base.ljust(8).encode("ascii") + ext.ljust(3).encode("ascii")
        e[11] = 0x20
        struct.pack_into("<H", e, 20, cluster >> 16)
        struct.pack_into("<H", e, 26, cluster & 0xFFFF)
        struct.pack_into("<I", e, 28, tam)
        for pos, valor in (crudo or {}).items():
            e[pos: pos + len(valor)] = valor
        self.raiz += e

    def _empaquetar(self, fat: list[int]) -> bytes:
        if self.bits == 12:
            crudo = bytearray(self.fatsz * 512)
            for i, v in enumerate(fat):
                o = i + i // 2
                if i & 1:
                    crudo[o] |= (v << 4) & 0xF0
                    crudo[o + 1] = v >> 4
                else:
                    crudo[o] = v & 0xFF
                    crudo[o + 1] |= (v >> 8) & 0x0F
            return bytes(crudo)
        return struct.pack(f"<{len(fat)}{'H' if self.bits == 16 else 'I'}", *fat).ljust(self.fatsz * 512, b"\x00")

    def bytes(self) -> bytes:
        b = bytearray(512)
        b[0:3] = b"\xeb\x58\x90"
        b[3:11] = b"MSDOS5.0"
        struct.pack_into("<HBHBH", b, 11, 512, 1, self.res, 2, self.raiz_ent)
        total = self.res + 2 * self.fatsz + self.raiz_ent * 32 // 512 + self.n
        struct.pack_into("<H", b, 19, total if total < 65536 and self.tipo != "FAT32" else 0)
        b[21] = 0xF8
        struct.pack_into("<H", b, 22, 0 if self.tipo == "FAT32" else self.fatsz)
        struct.pack_into("<I", b, 32, total)
        if self.tipo == "FAT32":
            struct.pack_into("<IHHIHH", b, 36, self.fatsz, 0, 0, 2, 1, 6)
        b[510:512] = b"\x55\xaa"
        datos = bytearray(self.datos)
        fija = b""
        if self.tipo == "FAT32":
            datos[0: len(self.raiz)] = self.raiz
        else:
            fija = bytes(self.raiz).ljust(self.raiz_ent * 32, b"\x00")
        f1 = self._empaquetar(self.fat1)
        f2 = self._empaquetar(self.fat2 if self.fat2 is not None else self.fat1)
        return bytes(b) + bytes((self.res - 1) * 512) + f1 + f2 + fija + bytes(datos)


TIPOS_FAT = [("FAT12", 3000), ("FAT16", 5000), ("FAT32", 3000)]


def _con_archivo(tipo: str, n: int) -> tuple[ImagenFat, list[int]]:
    v = ImagenFat(tipo, n)
    cad = v.cadena(list(range(10, 20)), relleno(b"A", 10 * 512))
    v.separar()
    return v, cad


@pytest.mark.parametrize("tipo,n", TIPOS_FAT)
def test_fat_copias_iguales_no_cambia_nada(tipo, n):
    v, cad = _con_archivo(tipo, n)
    vol = sa.abrir_volumen(v.bytes())
    assert vol.tipo == tipo and vol.cadena(10) == cad and vol.fat_dudosos == frozenset()
    assert vol.inicio_datos == v.inicio_datos
    assert vol.asignado(10) is True and vol.asignado(20) is False


@pytest.mark.parametrize("tipo,n", TIPOS_FAT)
@pytest.mark.parametrize("copia_mala", [1, 2])
def test_fat_bit_volteado_en_una_copia_gana_la_otra(tipo, n, copia_mala):
    v, cad = _con_archivo(tipo, n)
    mala = v.fat1 if copia_mala == 1 else v.fat2
    mala[14] = 15 ^ 0x400              # salto falso a una zona vacia
    vol = sa.abrir_volumen(v.bytes())
    assert vol.cadena(10) == cad
    assert vol.fat_dudosos == frozenset({14})


@pytest.mark.parametrize("tipo,n", TIPOS_FAT)
@pytest.mark.parametrize("copia_mala", [1, 2])
def test_fat_cadena_borrada_en_una_copia_se_conserva(tipo, n, copia_mala):
    v, cad = _con_archivo(tipo, n)
    mala = v.fat1 if copia_mala == 1 else v.fat2
    for c in cad:
        mala[c] = 0
    vol = sa.abrir_volumen(v.bytes())
    assert vol.cadena(10) == cad and vol.fat_dudosos == frozenset(cad)


@pytest.mark.parametrize("copia_mala", [1, 2])
def test_fat_copia_entera_a_cero_usa_la_otra(copia_mala):
    v, cad = _con_archivo("FAT16", 5000)
    if copia_mala == 1:
        v.fat1 = [0] * len(v.fat1)
    else:
        v.fat2 = [0] * len(v.fat2)
    vol = sa.abrir_volumen(v.bytes())
    assert vol.cadena(10) == cad and (vol.fat[0] & 0xFF) == 0xF8


@pytest.mark.parametrize("tipo,n", [("FAT16", 5000), ("FAT32", 3000)])
@pytest.mark.parametrize("copia_mala", [1, 2])
def test_fat_sector_de_basura_en_una_copia(tipo, n, copia_mala):
    v = ImagenFat(tipo, n)
    por_sector = 4096 // v.bits
    ini = por_sector                                   # segundo sector de la FAT
    v.cadena(list(range(ini + 20, ini + 60)))          # un archivo dentro de ese sector
    v.cadena([ini - 3, ini - 2, ini - 1, ini, ini + 1])   # y otro que entra en el
    v.separar()
    buena = list(v.fat1)
    mala = v.fat1 if copia_mala == 1 else v.fat2
    rnd = random.Random(7)
    for c in range(ini, ini + por_sector):
        mala[c] = rnd.getrandbits(v.bits) & v.eoc
    vol = sa.abrir_volumen(v.bytes())
    assert list(vol.fat) == buena
    assert vol.cadena(ini + 20) == list(range(ini + 20, ini + 60))


def test_fat_fin_de_cadena_contra_salto_al_inicio_de_otro_archivo():
    v = ImagenFat("FAT16", 5000)
    v.cadena(list(range(10, 15)), relleno(b"A", 5 * 512))
    otro = v.cadena(list(range(15, 18)), b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + relleno(b"J", 1000))
    v.separar()
    v.fat1[14] = 15                    # una copia dice "sigue en el 15"; la otra, "aqui acaba"
    vol = sa.abrir_volumen(v.bytes())
    assert vol.cadena(10) == list(range(10, 15))       # el 15 es el principio de otra foto
    assert vol.cadena(15) == otro and vol.fat_dudosos == frozenset({14})


def test_fat_fin_de_cadena_contra_consecutivo_sin_firma():
    v = ImagenFat("FAT16", 5000)
    v.cadena(list(range(10, 20)), relleno(b"A", 10 * 512))
    v.separar()
    v.fat2[14] = v.eoc                 # una copia corta el archivo por la mitad
    vol = sa.abrir_volumen(v.bytes())
    assert vol.cadena(10) == list(range(10, 20))


def test_fat32_bits_reservados_no_cuentan_como_diferencia():
    v, cad = _con_archivo("FAT32", 3000)
    v.fat2[12] |= 0xF0000000
    vol = sa.abrir_volumen(v.bytes())
    assert vol.cadena(10) == cad and vol.fat_dudosos == frozenset()


@pytest.mark.parametrize("tipo,n", TIPOS_FAT)
def test_enlace_sospechoso_bit_volteado_en_las_dos_copias(tipo, n):
    v = ImagenFat(tipo, n)
    v.cadena(list(range(10, 20)))
    v.cadena([30, 31, 500, 501])       # un salto de verdad: no es sospechoso
    v.fat1[14] = 15 ^ 0x400            # mismo bit volteado en FAT1 y FAT2
    vol = sa.abrir_volumen(v.bytes())
    assert vol.fat_dudosos == frozenset()
    assert vol.cadena(10) == [10, 11, 12, 13, 14, 15 ^ 0x400]
    assert vol.enlace_sospechoso(14) == 15
    assert vol.enlace_sospechoso(13) is None and vol.enlace_sospechoso(31) is None
    assert vol.enlace_sospechoso(19) is None and vol.enlace_sospechoso(n + 1) is None


def test_fat_fechas_en_las_entradas():
    v = ImagenFat("FAT16", 5000)
    v.cadena([10])
    fecha = struct.pack("<H", (46 << 9) | (11 << 5) | 8)                 # 8 nov 2026
    hora = struct.pack("<H", (10 << 11) | (5 << 5) | 17)                 # 10:05:34
    v.anotar("DSCN0001.JPG", 10, 100, {13: b"\x64", 14: hora, 16: fecha, 18: fecha, 22: hora, 24: fecha})
    v.anotar("DSCN0002.JPG", 11, 100)
    v.anotar("DSCN0003.JPG", 12, 100, {24: struct.pack("<H", (46 << 9) | (15 << 5) | 8)})   # mes 15
    ent = {e.nombre: e for e in sa.abrir_volumen(v.bytes()).entradas()}
    e = ent["DSCN0001.JPG"]
    assert e.modificado == datetime(2026, 11, 8, 10, 5, 34)
    assert e.creado == datetime(2026, 11, 8, 10, 5, 35) and e.accedido == datetime(2026, 11, 8)
    assert e.contiguo is False and e.suma_ok is None and e.tam_valido is None
    assert ent["DSCN0002.JPG"].modificado is None and ent["DSCN0003.JPG"].modificado is None


# --------------------------------------------------------------------------
# Regresion: la tarjeta Nikon real debe abrirse igual que antes
# --------------------------------------------------------------------------

def test_regresion_geometria_sd_nikon():
    if not IMAGEN_NIKON.exists():
        pytest.skip("no esta imagen/sd_nikon.img")
    antes = (IMAGEN_NIKON.stat().st_size, IMAGEN_NIKON.stat().st_mtime_ns)
    with open(IMAGEN_NIKON, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        vols, otras = sa.abrir_volumenes(m)
        assert len(vols) == 1 and otras == []
        vol = vols[0]
        assert (vol.tipo, vol.base, vol.tam_sector, vol.tam_cluster, vol.inicio_datos,
                vol.n_clusters, vol.cluster_raiz) == ("FAT32", 4194304, 512, 32768, 8388608, 119040, 2)
        # valor tomado con el codigo anterior a la fusion: las dos copias son iguales
        assert hashlib.sha1(vol.fat.tobytes()).hexdigest() == "910050f8df82a7bc023ffe76a732ed719816b44e"
        assert vol.fat_dudosos == frozenset()
        del vol, vols
    assert (IMAGEN_NIKON.stat().st_size, IMAGEN_NIKON.stat().st_mtime_ns) == antes
