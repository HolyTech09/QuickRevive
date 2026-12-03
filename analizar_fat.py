"""Diagnostico de una imagen FAT32: sector de arranque, comparacion FAT1/FAT2,
y conteo de firmas de archivo al inicio de cada cluster."""
import struct
import sys
from collections import Counter

img = sys.argv[1]
f = open(img, "rb")

mbr = f.read(512)
print("MBR firma:", mbr[510:512].hex())
part_lba = 0
for i in range(4):
    e = mbr[446 + i * 16: 462 + i * 16]
    tipo, lba, nsec = e[4], struct.unpack_from("<I", e, 8)[0], struct.unpack_from("<I", e, 12)[0]
    if tipo:
        print(f"  particion {i}: tipo={tipo:#x} lba={lba} sectores={nsec}")
        if not part_lba:
            part_lba = lba


def leer_bs(lba):
    f.seek(lba * 512)
    b = f.read(512)
    return b, dict(
        bps=struct.unpack_from("<H", b, 11)[0], spc=b[13],
        reservados=struct.unpack_from("<H", b, 14)[0], nfats=b[16],
        total=struct.unpack_from("<I", b, 32)[0], fatsz=struct.unpack_from("<I", b, 36)[0],
        raiz=struct.unpack_from("<I", b, 44)[0], backup=struct.unpack_from("<H", b, 50)[0],
        tipo=b[82:90], firma=b[510:512].hex())


b0, bs = leer_bs(part_lba)
print("Boot sector:", bs)
b6, bs6 = leer_bs(part_lba + 6)
print("Boot backup (sector 6) identico:", b0 == b6, bs6 if b0 != b6 else "")

bps, spc = bs["bps"], bs["spc"]
fat1 = (part_lba + bs["reservados"]) * bps
fatbytes = bs["fatsz"] * bps
f.seek(fat1)
F1 = f.read(fatbytes)
F2 = f.read(fatbytes)
data0 = fat1 + bs["nfats"] * fatbytes
csize = bps * spc
nclus = (bs["total"] - bs["reservados"] - bs["nfats"] * bs["fatsz"]) // spc
print(f"cluster={csize} bytes, clusters={nclus}, data0={data0}")

dif_sect = [i for i in range(bs["fatsz"]) if F1[i * bps:(i + 1) * bps] != F2[i * bps:(i + 1) * bps]]
print(f"FAT1 vs FAT2: {len(dif_sect)} sectores distintos de {bs['fatsz']}", dif_sect[:40])

# diferencias a nivel de entrada, con detalle de bits
n_ent = min(nclus + 2, fatbytes // 4)
E1 = struct.unpack(f"<{n_ent}I", F1[:n_ent * 4])
E2 = struct.unpack(f"<{n_ent}I", F2[:n_ent * 4])
difs = [(i, E1[i], E2[i]) for i in range(n_ent) if E1[i] != E2[i]]
print(f"entradas distintas: {len(difs)}")
bits = Counter(bin(a ^ b).count("1") for _, a, b in difs)
print("  bits distintos por entrada:", dict(bits))
for i, a, b in difs[:25]:
    print(f"  clus {i}: FAT1={a:#010x} FAT2={b:#010x} xor={a ^ b:#010x}")


def salud(E, nombre):
    libres = sum(1 for x in E[2:] if x & 0x0FFFFFFF == 0)
    fin = sum(1 for x in E[2:] if x & 0x0FFFFFFF >= 0x0FFFFFF8)
    invalid = sum(1 for x in E[2:] if 0 < (x & 0x0FFFFFFF) < 0x0FFFFFF0 and (x & 0x0FFFFFFF) >= nclus + 2)
    secuencial = sum(1 for i in range(2, len(E)) if (E[i] & 0x0FFFFFFF) == i + 1)
    # entradas que no son ni libres, ni fin, ni i+1 (saltos = fragmentacion o corrupcion)
    saltos = len(E) - 2 - libres - fin - secuencial
    print(f"{nombre}: libres={libres} fin_cadena={fin} secuenciales={secuencial} saltos={saltos} fuera_de_rango={invalid}")


salud(E1, "FAT1")
salud(E2, "FAT2")

# firmas al inicio de cada cluster
firmas = Counter()
jpgs = []
otros = []
for c in range(2, nclus + 2):
    f.seek(data0 + (c - 2) * csize)
    h = f.read(16)
    if h[:3] == b"\xff\xd8\xff":
        firmas["JPEG"] += 1
        jpgs.append(c)
    elif h[:4] == b"RIFF" and h[8:12] == b"AVI ":
        firmas["AVI"] += 1
        otros.append((c, "AVI", struct.unpack_from("<I", h, 4)[0] + 8))
    elif h[4:8] == b"ftyp":
        firmas["MP4/MOV"] += 1
        otros.append((c, "MP4 " + h[8:12].decode("latin1"), 0))
    elif h[4:8] in (b"moov", b"mdat", b"wide", b"free"):
        firmas["atomo-" + h[4:8].decode()] += 1
        otros.append((c, h[4:8].decode(), struct.unpack_from(">I", h, 0)[0]))
print("Firmas en inicio de cluster:", dict(firmas))
for o in otros:
    print("  ", o)
print("clusters JPEG (primeros 20):", jpgs[:20])
