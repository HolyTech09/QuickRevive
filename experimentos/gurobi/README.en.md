# Optimization experiments (article 7)

[Español](README.md) · **English**

Code for the experiments in [docs/en/07_optimization_agenda.md](../../docs/en/07_optimization_agenda.md).
The application does **not** depend on anything in this folder.

## E1: reassembling fragmented JPEGs

| File | What it does |
|---|---|
| `tarjeta.py` | Generates synthetic photos (fractal + gradient + grain; 640×480, quality 90, one RST per MCU row, "same camera"), splits them into clusters, fragments with probability `p`, adds decoys (photos without a header) and garbage, and shuffles everything into a "disk". Also the reference contiguous carving and the scoring (bit-for-bit identical photo). |
| `jpeg_rst.py` | Minimal baseline JPEG decoder: decodes ONE standalone restart interval and requires it to fit exactly. |
| `reensamblar.py` | Costs between clusters, the greedy *Parallel Unique Path* heuristic and the exact model (k disjoint paths, cycles eliminated with *lazy* constraints) in Gurobi. |
| `e1.py` | Parameter sweep; writes `resultados/e1.csv`. |
| `e1_app.py` | The same cards with **the application's** greedy algorithm (`recuperador/core/reensamblar_jpeg.py`); writes `resultados/e1_app.csv`. Does not need Gurobi. |

```
pip install gurobipy numpy pillow
python e1.py --fotos 50 --cluster 32768 8192 --p 0 0.1 0.2 0.4 --senuelos 10 --semillas 1 2 3
```

The pip `gurobipy` comes with a limited license (2000 variables and 2000 constraints). Larger
instances need a full license (`gurobi.lic` and the `GRB_LICENSE_FILE` variable); without it,
those rows come out with `error_gurobi`.
