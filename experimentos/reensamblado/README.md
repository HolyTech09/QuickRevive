# E2: reunir fotos JPEG en trozos sin marcas de reinicio

**Español** · [English](README.en.md)

Experimento E2 del [artículo 8](../../docs/articulos/08_reensamblado_sin_marcas.md): mide el
método secuencial de la aplicación (`reensamblar_jpeg.Secuencial`) con fotos sin RST.

| Archivo | Qué hace |
|---|---|
| `e2_sin_rst.py` | Arma un «disco» con las fotos en clusters, cortadas con probabilidad `p` por cluster, barajadas por todo el disco y con un 10 % de basura. Cuenta las fotos que salen idénticas, las que salen **distintas** y las que no se cierran. |
| `resultados/e2_sinteticas.csv` | 20 fotos sintéticas (640×480 y 1600×1200), clusters de 32 y 16 KB. |
| `resultados/e2_real.csv` | 10 fotos de la imagen de una tarjeta Nikon (4000×3000, 4:2:2, sin RST), clusters de 32 KB. |

```powershell
python e2_sin_rst.py --sinteticas 20 --cluster 32768 16384 --p 0.05 0.2 --semillas 1 2 --salida resultados/e2_sinteticas.csv
```

```powershell
python e2_sin_rst.py --imagen ..\..\imagen\sd_nikon.img --fotos 10 --p 0.05 0.2 --semillas 1 2 --salida resultados/e2_real.csv
```

**Privacidad.** Las fotos reales solo se leen en memoria de una imagen local que no está en
el repositorio. Al CSV solo van números.

**«Distintas»** cuenta las fotos que el método cierra pero no coinciden con el original. En la
aplicación esas fotos no salen como OK: lo reunido sin RST sale PARCIAL, con un aviso
(artículo 8, §3.4).

## Resultados

| Fotos | Cluster | p | Idénticas (semillas 1 / 2) | Distintas | Sin cerrar | Tiempo |
|---|---|---|---|---|---|---|
| 20 sintéticas | 32 KB | 0,05 | 100 % / 100 % | 0 / 0 | 0 / 0 | 5–8 s |
| 20 sintéticas | 32 KB | 0,2 | 90 % / 95 % | 1 / 0 | 1 / 1 | 16–27 s |
| 20 sintéticas | 16 KB | 0,05 | 100 % / 95 % | 0 / 0 | 0 / 1 | 21–23 s |
| 20 sintéticas | 16 KB | 0,2 | 80 % / 90 % | 2 / 0 | 2 / 2 | 71–74 s |
| 10 reales (Nikon) | 32 KB | 0,05 | 0 % / 10 % | 1 / 0 | 9 / 9 | 222–261 s |
| 10 reales (Nikon) | 32 KB | 0,2 | 0 % / 0 % | 0 / 1 | 10 / 9 | 554–1117 s |

**Lectura.**

- Con las sintéticas, cada foto tiene un contenido distinto y el método reúne entre el 80 y
  el 100 %.
- Con las fotos reales casi nada se cierra. Son disparos seguidos de la misma escena: en el
  primer corte, el cluster de otra foto, en la misma zona de la imagen, sigue igual de bien que
  el bueno, y el camino se va por la otra foto. El rastreo de las 10 fotos lo muestra corte a
  corte. Subir el tope de candidatos de 600 a 5000 solo pasó de 0 % a 10 %.
- Hay fotos «distintas» en los dos grupos. Por eso lo reunido sin RST sale PARCIAL en la
  aplicación (§3.4), y por eso el método secuencial, tal como está, **no resuelve el caso
  real**: solo completa fotos sin dar nada falso por bueno.

