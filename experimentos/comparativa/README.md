# E4: QuickRevive frente a PhotoRec

**Español** · [English](README.en.md)

Pasa las dos herramientas por las mismas imágenes de tarjeta y cuenta lo que sale. PhotoRec
7.2 (TestDisk, [cgsecurity.org](https://www.cgsecurity.org/wiki/PhotoRec)) se ejecuta por
línea de órdenes, solo JPEG, sobre la imagen entera (`partition_none`); no se distribuye con
el repositorio.

| Archivo | Qué hace |
|---|---|
| `e4_photorec.py` | Arma tarjetas FAT32 recién formateadas (arranque y FAT vacíos) con fotos sintéticas cortadas en clusters, barajadas y con un 10 % de basura, y pasa por ellas las dos herramientas. Con `--imagen` mide también una imagen real (solo números). |
| `resultados/e4.csv` | Tarjetas sintéticas: 40 fotos con RST (640×480) o 20 sin RST (640×480 y 1600×1200); clusters de 16 y 32 KB; p = 0, 0,1 y 0,3; semillas 1 y 2. |
| `resultados/e4_real.csv` | La imagen de una tarjeta Nikon (FAT32 sana). |

```powershell
python e4_photorec.py --photorec C:\ruta\photorec_win.exe --fotos 40 --cluster 32768 16384 --p 0 0.1 0.3 --semillas 1 2 --sin-rst --imagen ..\..\imagen\sd_nikon.img --salida resultados/e4.csv
```

**Cómo se cuenta.** Una salida es *idéntica* si su contenido empieza con una foto original
completa. *Distintas* son las salidas que no son ninguna original; entre paréntesis, cuántas de
ellas QuickRevive dio por buenas (OK). `p` es la probabilidad de que una foto salte a otro sitio
del disco entre dos clusters seguidos.

## Resultados (tarjetas sintéticas, dos semillas sumadas)

| Fotos | Cluster | p | QuickRevive: idénticas | QuickRevive: distintas (OK) | QuickRevive: tiempo | PhotoRec: idénticas | PhotoRec: distintas | PhotoRec: tiempo |
|---|---|---|---|---|---|---|---|---|
| Con RST | 16 KB | 0 | 100 % | 0 (0) | 2 s | 100 % | 0 | 2 s |
| Con RST | 16 KB | 0,1 | 100 % | 0 (0) | 5–7 s | 52 % | 0 | 2 s |
| Con RST | 16 KB | 0,3 | 98 % | 2 (1) | 9–10 s | 22 % | 0 | 2 s |
| Con RST | 32 KB | 0 | 100 % | 0 (0) | 2–3 s | 100 % | 0 | 2 s |
| Con RST | 32 KB | 0,1 | 100 % | 0 (0) | 3–4 s | 78 % | 0 | 2 s |
| Con RST | 32 KB | 0,3 | 100 % | 0 (0) | 5 s | 45 % | 0 | 2 s |
| Sin RST | 16 KB | 0 | 100 % | 0 (0) | 2 s | 100 % | 0 | 2 s |
| Sin RST | 16 KB | 0,1 | 98 % | 1 (0) | 38–41 s | 40 % | 0 | 2 s |
| Sin RST | 16 KB | 0,3 | 82 % | 7 (0) | 121–138 s | 22 % | 0 | 2 s |
| Sin RST | 32 KB | 0 | 100 % | 0 (0) | 2 s | 100 % | 0 | 2 s |
| Sin RST | 32 KB | 0,1 | 88 % | 5 (3) | 9–19 s | 45 % | 0 | 2 s |
| Sin RST | 32 KB | 0,3 | 85 % | 6 (1) | 24–36 s | 22 % | 0 | 2 s |

**Tarjeta real** (Nikon, FAT32 sana, `e4_real.csv`): QuickRevive saca 116 JPEG, todos OK, en
44 s; PhotoRec saca 621 JPEG en 15 s. Las 116 fotos de QuickRevive están, byte a byte, entre
las de PhotoRec. No se revisó qué son las otras 505; lo más probable es que sean las vistas
previas que cada foto Nikon lleva dentro, que PhotoRec guarda como archivos aparte.

## Lectura

- **Sin fragmentación** (p = 0) las dos sacan el 100 %. PhotoRec es más rápido.
- **Con fragmentación**, PhotoRec solo saca las fotos que quedaron enteras y seguidas (22–78 %),
  y lo que saca es siempre la foto buena. QuickRevive reúne los trozos por su contenido: 98–100 %
  con RST y 82–98 % sin RST.
- **Fotos mezcladas que salen OK: 5 de 720 fotos.** Todas vienen del tallado contiguo, no
  del reensamblado. Tras la cabecera de una foto venía, seguido, un cluster de otra foto de la
  misma cámara (mismas tablas y tamaño), y el Huffman se resincroniza: el archivo decodifica
  entero. Se probaron cuatro detectores y ninguno separa estos casos de las fotos reales:
  1. Buscar un salto en la imagen en cada frontera de cluster: las fotos reales de la Nikon dan
     picos de hasta 10 veces la base en sus bordes naturales.
  2. El orden de las marcas RST: con dos fotos parecidas, las marcas siguen cuadrando.
  3. Medir cuánto destaca el pico mayor: las fotos reales llegan a 3,7 y las mezclas bajan a 1,1.
  4. Ver si sobran datos antes del fin de la imagen: Pillow no lo distingue.

  Queda como límite conocido (artículo 1, §6). PhotoRec no dio mezclas en estas tarjetas, pero
  tampoco reúne nada de lo que estaba en trozos.
