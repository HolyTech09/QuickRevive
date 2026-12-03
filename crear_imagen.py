"""Copia bit a bit de un disco (solo lectura) a un archivo .img.
Los sectores ilegibles se rellenan con ceros y se anotan en un .log.

Uso: python crear_imagen.py <numero_disco> <tamano_bytes> <salida.img>
"""
import sys
import time

SECTOR = 512
BLOQUE = 1024 * 1024  # 1 MiB


def main():
    disco, total, salida = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
    origen = rf"\\.\PhysicalDrive{disco}"
    malos = []
    t0 = time.time()
    with open(origen, "rb", buffering=0) as src, open(salida, "wb") as dst:
        pos = 0
        while pos < total:
            n = min(BLOQUE, total - pos)
            try:
                src.seek(pos)
                datos = src.read(n)
                if len(datos) != n:
                    raise OSError(f"lectura corta ({len(datos)} de {n})")
            except OSError:
                # reintento sector por sector para salvar lo mas posible
                partes = []
                for s in range(pos, pos + n, SECTOR):
                    try:
                        src.seek(s)
                        d = src.read(SECTOR)
                        if len(d) != SECTOR:
                            raise OSError("lectura corta")
                    except OSError:
                        d = b"\x00" * SECTOR
                        malos.append(s // SECTOR)
                    partes.append(d)
                datos = b"".join(partes)[:n]
            dst.write(datos)
            pos += n
            if (pos // BLOQUE) % 256 == 0:
                mb = pos / 1e6
                print(f"{mb:8.0f} MB  {mb / (time.time() - t0):5.1f} MB/s  malos={len(malos)}", flush=True)
    with open(salida + ".log", "w") as log:
        log.write(f"origen={origen} bytes={total} sectores_malos={len(malos)}\n")
        log.write("\n".join(map(str, malos)))
    print(f"LISTO {total} bytes en {time.time() - t0:.0f}s, sectores ilegibles: {len(malos)}")


if __name__ == "__main__":
    main()
