# E3: separar el video del resto en un `mdat` sin `moov`

**Español** · [English](README.en.md)

Experimento E3 de la agenda del [artículo 7](../../docs/articulos/07_agenda_optimizacion_gurobi.md)
(modelo M3). Compara el recorrido voraz de la aplicación
(`recuperador/core/reparar_video.py`, `_Recorredor.recorrer`) con el camino óptimo por
programación dinámica sobre los **mismos** candidatos (`_Recorredor.nal` y `sigue_bien`).

| Archivo | Qué hace |
|---|---|
| `e3_mdat.py` | Genera videos H.264 + AAC con el ffmpeg de `imageio-ffmpeg` (4 perfiles: con y sin cuadros B, CABAC y CAVLC), mete basura entre muestras y mide las NAL y los cuadros que separa cada método. |
| `resultados/e3.csv` | 4 perfiles × 2 tipos de basura × 0, 5, 20 y 40 bloques × 3 semillas. |

```powershell
python e3_mdat.py --basura 0 5 20 40 --semillas 1 2 3
```

La verdad sale de la tabla de muestras del propio video. La basura son bloques de 4 a 64 KB
entre muestras: **aleatoria**, o **otro video** con los mismos ajustes cortado en un punto
cualquiera (restos de otra grabación en la tarjeta).

## Resultados (media de 12 corridas; entre paréntesis, el peor caso)

| Basura | Bloques | Cuadros propios, voraz | Cuadros propios, PD | NAL ajenas tomadas (voraz / PD) |
|---|---|---|---|---|
| aleatoria | 0–40 | 100 % | 100 % | 0 / 0 |
| otro video | 5 | 99,93 % (99,17) | 100 % (100) | 13,8 / 13,7 |
| otro video | 20 | 99,72 % (98,33) | 100 % (100) | 55,2 / 54,8 |
| otro video | 40 | 99,65 % (97,92) | 100 % (100) | 123,2 / 122,7 |

Las dos tardan milésimas por video de 8 s.

**Lectura.**

- La basura aleatoria no forma NAL plausibles: los dos métodos dan lo mismo.
- Con restos de otro video, la voraz a veces toma una NAL ajena que se sale del bloque y se
  traga el comienzo de un cuadro propio. La PD nunca pierde uno.
- Ninguno de los dos distingue los cuadros del otro video. Son NAL válidas con los mismos
  ajustes; separarlas exige mirar el contenido (decodificar y medir la continuidad), no
  elegir mejor el camino.
- Como camino más corto en un DAG basta la programación dinámica: **no hace falta Gurobi**.
