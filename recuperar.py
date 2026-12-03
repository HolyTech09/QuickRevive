"""Recupera fotos (JPEG) y videos (AVI) de una imagen FAT32 con el indice corrupto.

Estrategia: no se confia en el directorio. Se recorre el area de datos cluster por
cluster buscando inicios de archivo por su firma, y el tamano real se calcula
desde el contenido (estructura RIFF en AVI, marcador EOI en JPEG). La FAT se usa
como segunda opinion cuando la lectura contigua no decodifica bien. El directorio
solo aporta nombres cuando el cluster inicial o el tamano coinciden.

Uso: python recuperar.py <imagen.img> <carpeta_salida> [--solo-reporte]
"""
import io
import mmap
import os
import re
import struct
import sys
from collections import Counter

try:
    from PIL import Image, ImageFile
except ImportError:  # sin Pillow no se valida, pero si se extrae
    Image = None

NOMBRE_OK = re.compile(r"^DSCN\d{4}\.(JPG|AVI)$")


class Fat32:
    def __init__(self, ruta):
        self.f = open(ruta, "rb")
        self.m = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ)
        m = self.m
        lba = 0
        for i in range(4):
            e = m[446 + i * 16: 462 + i * 16]
            if e[4]:
                lba = struct.unpack_from("<I", e, 8)[0]
                break
        b = m[lba * 512: lba * 512 + 512]
        self.bps = struct.unpack_from("<H", b, 11)[0]
        self.spc = b[13]
        res = struct.unpack_from("<H", b, 14)[0]
        nfats = b[16]
        total = struct.unpack_from("<I", b, 32)[0]
        fatsz = struct.unpack_from("<I", b, 36)[0]
        self.csize = self.bps * self.spc
        fat1 = (lba + res) * self.bps
        self.data0 = fat1 + nfats * fatsz * self.bps
        self.nclus = (total - res - nfats * fatsz) // self.spc
        self.fin = self.nclus + 2
        self.fat = [x & 0x0FFFFFFF for x in struct.unpack_from(f"<{self.fin}I", m, fat1)]

    def off(self, c):
        return self.data0 + (c - 2) * self.csize

    def cluster(self, c):
        o = self.off(c)
        return self.m[o:o + self.csize]

    def cabeza(self, c, n=16):
        o = self.off(c)
        return self.m[o:o + n]

    def rango(self, c, nclus):
        o = self.off(c)
        return self.m[o:o + nclus * self.csize]

    def cadena(self, c):
        lista, visto = [], set()
        while 2 <= c < self.fin and c not in visto:
            visto.add(c)
            lista.append(c)
            c = self.fat[c]
        return lista


def es_jpeg(h):
    return h[:3] == b"\xff\xd8\xff" and h[6:10] in (b"Exif", b"JFIF")


def es_avi(h):
    return h[:4] == b"RIFF" and h[8:12] == b"AVI "


def tam_avi(fs, c):
    """Bytes totales sumando trozos RIFF consecutivos (AVI + AVIX de OpenDML)."""
    base, limite = fs.off(c), (fs.fin - c) * fs.csize
    pos = trozos = 0
    while pos + 12 <= limite:
        h = fs.m[base + pos: base + pos + 12]
        if h[:4] != b"RIFF" or h[8:12] not in (b"AVI ", b"AVIX"):
            break
        sz = struct.unpack_from("<I", h, 4)[0]
        pos += 8 + sz + (sz & 1)
        trozos += 1
    return min(pos, limite), trozos


def cortar_jpeg(datos):
    fin = datos.rfind(b"\xff\xd9")
    return datos[:fin + 2] if fin > 0 else datos


def jpeg_ok(datos):
    """Decodifica la foto completa. Devuelve (ok, detalle)."""
    if Image is None:
        return True, "sin validar"
    try:
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        im = Image.open(io.BytesIO(datos))
        im.load()
        return True, f"{im.size[0]}x{im.size[1]}"
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:60]


def nombres_del_directorio(fs, ocupados):
    """Lee entradas 8.3 de todo cluster que no sea de foto/video (directorios)."""
    por_cluster, por_tam = {}, {}
    for c in range(2, fs.fin):
        if c in ocupados:
            continue
        d = fs.cluster(c)
        for i in range(0, len(d), 32):
            e = d[i:i + 32]
            if e[0] in (0x00, 0xE5) or e[11] & 0x0F == 0x0F or e[11] & 0x10:
                continue
            nombre = (e[0:8].decode("latin1").rstrip() + "." + e[8:11].decode("latin1").rstrip()).upper()
            clus = (struct.unpack_from("<H", e, 20)[0] << 16) | struct.unpack_from("<H", e, 26)[0]
            tam = struct.unpack_from("<I", e, 28)[0]
            por_cluster.setdefault(clus, nombre)
            por_tam.setdefault(tam, []).append(nombre)
    return por_cluster, por_tam


def main():
    img, salida = sys.argv[1], sys.argv[2]
    solo_reporte = "--solo-reporte" in sys.argv
    fs = Fat32(img)

    # 1) localizar inicios de archivo recorriendo el area de datos
    hallados = []  # (cluster, tipo, bytes_avi)
    c = 2
    while c < fs.fin:
        h = fs.cabeza(c)
        if es_avi(h):
            tam, trozos = tam_avi(fs, c)
            hallados.append((c, "AVI", tam))
            c += max(1, -(-tam // fs.csize))  # salta el video entero
        elif es_jpeg(h):
            hallados.append((c, "JPG", 0))
            c += 1
        else:
            c += 1

    ocupados = set()
    archivos = []
    for i, (c, tipo, tam) in enumerate(hallados):
        sig = hallados[i + 1][0] if i + 1 < len(hallados) else fs.fin
        if tipo == "AVI":
            archivos.append(dict(c=c, tipo=tipo, tam=tam, datos=None, estado="OK", detalle="RIFF completo"))
            ocupados.update(range(c, c + -(-tam // fs.csize)))
            continue
        # JPEG: primero lectura contigua hasta el siguiente archivo
        cad = fs.cadena(c)
        n_contig = min(sig - c, max(len(cad), 1) + 8, 2000)
        datos = cortar_jpeg(bytes(fs.rango(c, n_contig)))
        ok, det = jpeg_ok(datos)
        estado = "OK"
        if not ok:
            alt = cortar_jpeg(b"".join(fs.cluster(x) for x in cad))
            ok2, det2 = jpeg_ok(alt)
            if ok2:
                datos, det, estado = alt, det2 + " (via FAT)", "OK"
            else:
                estado = "DAÑADA"
        archivos.append(dict(c=c, tipo=tipo, tam=len(datos), datos=datos, estado=estado, detalle=det))
        ocupados.update(range(c, c + -(-len(datos) // fs.csize)))

    # 2) nombres originales cuando el directorio aun los conserva
    por_cluster, por_tam = nombres_del_directorio(fs, ocupados)
    usados = set()
    for a in archivos:
        cand = por_cluster.get(a["c"])
        if not (cand and NOMBRE_OK.match(cand)):
            lista = [n for n in por_tam.get(a["tam"], []) if NOMBRE_OK.match(n)]
            cand = lista[0] if len(lista) == 1 else None
        if cand and cand not in usados and cand.endswith(a["tipo"]):
            a["nombre"] = cand
        else:
            a["nombre"] = f"REC_{a['c']:06d}.{a['tipo']}"
        usados.add(a["nombre"])

    # 3) escribir
    if not solo_reporte:
        os.makedirs(salida, exist_ok=True)
        for a in archivos:
            with open(os.path.join(salida, a["nombre"]), "wb") as out:
                if a["datos"] is not None:
                    out.write(a["datos"])
                else:
                    o, restante = fs.off(a["c"]), a["tam"]
                    while restante > 0:
                        n = min(restante, 8 << 20)
                        out.write(fs.m[o:o + n])
                        o += n
                        restante -= n

    for a in archivos:
        print(f"{a['c']:7d} {a['tipo']} {a['tam']:11d}  {a['nombre']:16s} {a['estado']:7s} {a['detalle']}")
    print("TOTAL:", dict(Counter((a["tipo"], a["estado"]) for a in archivos)))


if __name__ == "__main__":
    main()
