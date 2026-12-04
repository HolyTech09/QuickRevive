# Experimentos con optimización (artículo 7)

**Español** · [English](README.en.md)

Código de los experimentos de [docs/articulos/07_agenda_optimizacion_gurobi.md](../../docs/articulos/07_agenda_optimizacion_gurobi.md).
La aplicación **no** depende de nada de esta carpeta.

## E1: reensamblar JPEG fragmentados

| Archivo | Qué hace |
|---|---|
| `tarjeta.py` | Genera fotos sintéticas (fractal + degradado + grano; 640×480, calidad 90, un RST por fila de MCU, «misma cámara»), las parte en clusters, fragmenta con probabilidad `p`, añade señuelos (fotos sin cabecera) y basura, y baraja todo en un «disco». También el carving contiguo de referencia y la puntuación (foto idéntica bit a bit). |
| `jpeg_rst.py` | Decodificador mínimo de JPEG baseline: decodifica UN intervalo de reinicio suelto y exige que encaje exacto. |
| `reensamblar.py` | Costos entre clusters, heurística voraz *Parallel Unique Path* y modelo exacto (k caminos disjuntos, ciclos eliminados con restricciones *lazy*) en Gurobi. |
| `e1.py` | Barrido de parámetros; escribe `resultados/e1.csv`. |
| `e1_app.py` | Las mismas tarjetas con la voraz **de la aplicación** (`recuperador/core/reensamblar_jpeg.py`); escribe `resultados/e1_app.csv`. No necesita Gurobi. |

```
pip install gurobipy numpy pillow
python e1.py --fotos 50 --cluster 32768 8192 --p 0 0.1 0.2 0.4 --senuelos 10 --semillas 1 2 3
```

`gurobipy` de pip trae una licencia limitada (2000 variables y 2000 restricciones). Para
instancias más grandes hace falta una licencia completa (`gurobi.lic` y la variable
`GRB_LICENSE_FILE`); sin ella, esas filas salen con `error_gurobi`.
