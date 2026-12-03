"""E1: costos entre clusters, heurística voraz (Parallel Unique Path) y modelo exacto (Gurobi).

c[i, j] = costo de que el cluster j siga al i dentro de una foto:
  * el número del primer RST de j debe ser el siguiente al último de i (o j trae el fin);
  * los bytes «cola de i + cabeza de j» deben decodificar EXACTO un intervalo (una fila de MCU);
  * costo = diferencia media de luminancia en los dos bordes de esa fila (con la fila de
    arriba, entera en i, y la de abajo, entera en j).
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from typing import Optional

import numpy as np

import jpeg_rst as J

_MARCA = re.compile(rb"\xff[\xd0-\xd7\xd9]")
SIN_FIN = 300.0          # costo de cortar una foto sin llegar al fin de imagen
SUELTO = 0.0             # costo de dejar un cluster sin asignar (con > 0 el modelo «se traga»
                         # clusters de los señuelos: ver el artículo 7, §5)
CONTIGUO = 2.0           # pequeña rebaja si j está justo después de i en el disco


@dataclass
class Nodo:
    cab: bool
    fin: bool                         # trae el fin de imagen (FFD9)
    cabeza: bytes = b""               # bytes antes de la primera marca
    num_ini: int = -1                 # número de la primera marca (8 = FFD9)
    cola: bytes = b""                 # bytes después de la última marca RST
    num_fin: int = -1
    arriba: Optional[np.ndarray] = None   # primera fila de píxeles de la primera franja entera
    abajo: Optional[np.ndarray] = None    # última fila de píxeles de la última franja entera
    tam_tipico: int = 0
    n_rst: int = 0                    # marcas RST de la foto dentro del cluster (hasta el fin)


def _franja(c: J.Cabecera, b: bytes) -> Optional[np.ndarray]:
    try:
        return J.decodificar_intervalo(c, J.quitar_relleno(b))
    except J.Invalido:
        return None


def analizar(c: J.Cabecera, datos: bytes, es_cab: bool) -> Nodo:
    ini = c.inicio_datos if es_cab else 0
    marcas = [(m.start(), m.group()[1] - 0xD0) for m in _MARCA.finditer(datos, ini)]
    # tras FFD9 no hay nada de la foto
    fin_pos = next((p for p, k in marcas if k == 9), None)
    if fin_pos is not None:
        marcas = [(p, k) for p, k in marcas if p <= fin_pos]
    n = Nodo(cab=es_cab, fin=fin_pos is not None)
    if not marcas:
        return n
    n.cabeza = datos[ini: marcas[0][0]]
    n.num_ini = 8 if marcas[0][1] == 9 else marcas[0][1]
    rst = [(p, k) for p, k in marcas if k != 9]
    n.n_rst = len(rst)
    if rst and not n.fin:
        n.cola = datos[rst[-1][0] + 2:]
        n.num_fin = rst[-1][1]
    # franjas enteras: entre dos marcas seguidas (o desde el inicio de datos en la cabecera)
    bordes = ([(ini - 2, -1)] if es_cab else []) + marcas
    enteras = [(bordes[k][0] + 2, bordes[k + 1][0]) for k in range(len(bordes) - 1)]
    if enteras:
        a = _franja(c, datos[enteras[0][0]: enteras[0][1]])
        z = _franja(c, datos[enteras[-1][0]: enteras[-1][1]])
        n.arriba = None if a is None else a[0]
        n.abajo = None if z is None else z[-1]
        n.tam_tipico = int(np.median([b - a for a, b in enteras]))
    return n


def _costo(args) -> list[tuple[int, int, float]]:
    c, nodos, i, candidatos = args
    a = nodos[i]
    salida = []
    for j in candidatos:
        b = nodos[j]
        junta = a.cola + b.cabeza
        tip = max(a.tam_tipico, b.tam_tipico)
        if tip and not (tip / 4 <= len(junta) <= tip * 4):     # sin franja entera, no se filtra
            continue
        f = _franja(c, junta)
        if f is None:
            continue
        lados = []
        if a.abajo is not None:
            lados.append(np.abs(a.abajo - f[0]).mean())
        if b.arriba is not None and b.num_ini != 8:
            lados.append(np.abs(f[-1] - b.arriba).mean())
        salida.append((i, j, float(np.mean(lados)) if lados else 50.0))
    return salida


def costos(c: J.Cabecera, clusters: list[bytes], cabeceras: set[int], hilos: int = 8):
    t0 = time.perf_counter()
    nodos = [analizar(c, d, k in cabeceras) for k, d in enumerate(clusters)]
    tareas = []
    for i, a in enumerate(nodos):
        if a.fin or a.num_fin < 0:
            continue
        sig = (a.num_fin + 1) % 8
        cand = [j for j, b in enumerate(nodos) if j != i and not b.cab and b.num_ini in (sig, 8)]
        if cand:
            tareas.append((c, nodos, i, cand))
    arcos: dict[tuple[int, int], float] = {}
    with ProcessPoolExecutor(hilos) as ex:
        for lista in ex.map(_costo, tareas, chunksize=4):
            for i, j, v in lista:
                arcos[(i, j)] = v - (CONTIGUO if j == i + 1 else 0.0)
    return nodos, arcos, time.perf_counter() - t0


def voraz(nodos, arcos, cabeceras: list[int]) -> list[list[int]]:
    """Parallel Unique Path (Pal y Memon): en cada paso, de todas las fotos abiertas, la
    unión más barata con un cluster libre; la foto que llega al fin se cierra."""
    salientes: dict[int, list[tuple[float, int]]] = {}
    for (i, j), v in arcos.items():
        salientes.setdefault(i, []).append((v, j))
    for lst in salientes.values():
        lst.sort()
    caminos = {h: [h] for h in cabeceras}
    abiertas = {h for h in cabeceras if not nodos[h].fin}
    usados = set(cabeceras)
    while abiertas:
        mejor = None
        for h in abiertas:
            cola = caminos[h][-1]
            for v, j in salientes.get(cola, []):
                if j not in usados:
                    if mejor is None or v < mejor[0]:
                        mejor = (v, h, j)
                    break
        if mejor is None:
            break
        _, h, j = mejor
        caminos[h].append(j)
        usados.add(j)
        if nodos[j].fin:
            abiertas.discard(h)
    return [caminos[h] for h in cabeceras]


def objetivo(nodos, arcos, caminos: list[list[int]]) -> float:
    """Valor de la función objetivo del modelo exacto para unos caminos dados."""
    usados = {k for cam in caminos for k in cam}
    libres = {k for a in arcos for k in a} - usados - {cam[0] for cam in caminos}
    v = SUELTO * len(libres)
    for cam in caminos:
        v += sum(arcos.get((a, b), float("inf")) for a, b in zip(cam, cam[1:]))
        v += 0.0 if nodos[cam[-1]].fin else SIN_FIN
    return v


def exacto(nodos, arcos, cabeceras: list[int], limite_s: float = 120, hilos: int = 8,
           filas: int = 0):
    """k caminos disjuntos desde las cabeceras, mínimo costo total; ciclos fuera por callback.
    Con `filas` > 0, además, un camino que llega al fin debe tener exactamente `filas` franjas
    (filas - 1 marcas RST): si no, se corta ese camino (corte *lazy* de «camino imposible»)."""
    import gurobipy as gp
    from gurobipy import GRB

    cab = set(cabeceras)
    # solo lo alcanzable desde alguna cabecera puede estar en un camino
    salientes: dict[int, list[int]] = {}
    for i, j in arcos:
        salientes.setdefault(i, []).append(j)
    alcanzable, pila = set(cab), list(cab)
    while pila:
        for j in salientes.get(pila.pop(), []):
            if j not in alcanzable:
                alcanzable.add(j)
                pila.append(j)
    arcos = {a: v for a, v in arcos.items() if a[0] in alcanzable}
    F = sorted(alcanzable - cab)
    m = gp.Model("e1")
    m.Params.OutputFlag = 0
    m.Params.LazyConstraints = 1
    m.Params.TimeLimit = limite_s
    m.Params.Threads = hilos
    x = m.addVars(list(arcos), vtype=GRB.BINARY, obj=arcos)
    nodos_cam = F + list(cabeceras)
    fin = m.addVars(nodos_cam, vtype=GRB.BINARY,
                    obj={k: 0.0 if nodos[k].fin else SIN_FIN for k in nodos_cam})
    u = m.addVars(F, vtype=GRB.BINARY, obj=SUELTO) if SUELTO else None
    entra = {k: [] for k in nodos_cam}
    sale = {k: [] for k in nodos_cam}
    for (i, j) in arcos:
        sale[i].append(x[i, j])
        entra[j].append(x[i, j])
    for j in F:
        if u is None:
            m.addConstr(gp.quicksum(entra[j]) <= 1)
        else:
            m.addConstr(gp.quicksum(entra[j]) + u[j] == 1)
        m.addConstr(gp.quicksum(sale[j]) + fin[j] == gp.quicksum(entra[j]))
    for h in cabeceras:
        m.addConstr(gp.quicksum(sale[h]) + fin[h] == 1)

    cortes = [0]

    def ciclos(model, where):
        if where != GRB.Callback.MIPSOL:
            return
        val = model.cbGetSolution(x)
        suc = {i: j for (i, j), v in val.items() if v > 0.5}
        alcanzados = set()
        for h in cabeceras:
            k, cam = h, [h]
            while k in suc and k not in alcanzados:
                alcanzados.add(k)
                k = suc[k]
                cam.append(k)
            alcanzados.add(k)
            if filas and nodos[cam[-1]].fin and len(cam) > 1                     and sum(nodos[c].n_rst for c in cam) != filas - 1:
                model.cbLazy(gp.quicksum(x[a, b] for a, b in zip(cam, cam[1:])) <= len(cam) - 2)
                cortes[0] += 1
        vistos = set(alcanzados)
        for ini in suc:
            if ini in vistos:
                continue
            ciclo, k = [], ini
            while k in suc and k not in vistos:
                vistos.add(k)
                ciclo.append(k)
                k = suc[k]
            if k in ciclo:
                S = ciclo[ciclo.index(k):]
                model.cbLazy(gp.quicksum(x[a, b] for a in S for b in S if (a, b) in x) <= len(S) - 1)
                cortes[0] += 1

    t0 = time.perf_counter()
    m.optimize(ciclos)
    t = time.perf_counter() - t0
    suc = {i: j for (i, j), v in x.items() if v.X > 0.5}
    caminos = []
    for h in cabeceras:
        cam, k = [h], h
        while k in suc and len(cam) < 10_000:
            k = suc[k]
            cam.append(k)
        caminos.append(cam)
    info = {"segundos": t, "gap": m.MIPGap if m.SolCount else None, "estado": m.Status,
            "variables": m.NumVars, "restricciones": m.NumConstrs, "cortes": cortes[0]}
    return caminos, info
