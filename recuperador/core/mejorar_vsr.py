"""IA de video: RealBasicVSR (en ONNX), que agranda x4 mirando los cuadros vecinos.

A diferencia del modelo de imagen (mejorar_ia), junta lo que se ve en varios cuadros seguidos:
recupera rasgos que en un solo cuadro estan borrosos. Es unas 11 veces mas lento: 3.2 s por
cuadro de 640×480 a x4 con una GTX 1650 (un minuto de video, mas de hora y media).

Como arrastra informacion hacia atras y hacia adelante en el tiempo, necesita tener en memoria
un tramo de cuadros. El video se procesa por tramos que se solapan unos cuadros por cada lado
(lo solapado se calcula pero no se entrega) para que no se noten las uniones.

Piezas (armadas por herramientas/convertir_realbasicvsr.py), en modelos/realbasicvsr/:
limpiar, spynet (movimiento entre cuadros), paso_atras, paso_adelante y reconstruir.
Nada de red: los modelos tienen que estar ya en la carpeta.
"""
from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Iterable, Iterator, Optional

from .tipos import Cancelado, Cancelador

CARPETA = Path(__file__).resolve().parents[2] / "modelos" / "realbasicvsr"
PIEZAS = ("limpiar", "spynet", "paso_atras", "paso_adelante", "reconstruir")
ESCALA = 4
SOLAPE = 6                 # cuadros de mas a cada lado de un tramo (se calculan y se descartan)
_MEMORIA = 1.5e9           # bytes de memoria (RAM) para guardar el arrastre hacia atras de un tramo
_TESELA = 200              # pixeles por lado al reconstruir (acota la memoria de la tarjeta)
_SOLAPE_TESELA = 8


def motivo_no_disponible() -> str:
    """'' si se puede usar; si no, que falta (texto para el usuario)."""
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return ("La IA de video necesita el paquete onnxruntime (o onnxruntime-directml para usar la "
                "tarjeta gráfica). Instálalo con pip o usa otro modo.")
    faltan = [p for p in PIEZAS if not (CARPETA / f"{p}.onnx").is_file()]
    if faltan:
        return (f"Faltan los modelos de la IA de video en «{CARPETA}» ({', '.join(faltan)}). "
                "Se arman con herramientas/convertir_realbasicvsr.py.")
    return ""


def _sesion(nombre: str):
    import onnxruntime as ort
    ruta = str(CARPETA / f"{nombre}.onnx")
    disponibles = ort.get_available_providers()
    proveedores = [p for p in ("DmlExecutionProvider", "CUDAExecutionProvider") if p in disponibles]
    opciones = ort.SessionOptions()
    if "DmlExecutionProvider" in proveedores:
        opciones.enable_mem_pattern = False
        opciones.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    try:
        return ort.InferenceSession(ruta, opciones, providers=proveedores + ["CPUExecutionProvider"])
    except Exception:
        return ort.InferenceSession(ruta, ort.SessionOptions(), providers=["CPUExecutionProvider"])


def _a_multiplo(n: int) -> int:
    """SPyNet reduce la imagen 5 veces a la mitad: el lado tiene que ser multiplo de 32 (y >= 64)."""
    return max(64, -(-n // 32) * 32)


class Red:
    def __init__(self) -> None:
        self.s = {n: _sesion(n) for n in PIEZAS}

    def _correr(self, nombre: str, **entradas):
        return self.s[nombre].run(None, entradas)[0]

    def _limpiar(self, x):
        import numpy as np
        for _ in range(3):              # como el original: repite mientras siga quitando bastante
            y = self._correr("limpiar", x=x)
            cambio = float(np.abs(y - x).mean()) * 255
            x = y
            if cambio < 5:
                break
        return x

    def _reconstruir(self, limpio, original, atras, adelante, fuerza: float):
        import numpy as np
        h, w = limpio.shape[2:]
        salida = np.empty((h * ESCALA, w * ESCALA, 3), np.uint8)
        t, s = _TESELA, _SOLAPE_TESELA
        for y0 in range(0, h, t):
            for x0 in range(0, w, t):
                y1, x1 = min(h, y0 + t), min(w, x0 + t)
                ya, xa, yb, xb = max(0, y0 - s), max(0, x0 - s), min(h, y1 + s), min(w, x1 + s)

                def corte(a):
                    return np.ascontiguousarray(a[:, :, ya:yb, xa:xb])
                g = self._correr("reconstruir", cuadro=corte(limpio), original=corte(original),
                                 atras=corte(atras), adelante=corte(adelante),
                                 fuerza=np.array(fuerza, np.float32))[0]
                oy, ox = (y0 - ya) * ESCALA, (x0 - xa) * ESCALA
                salida[y0 * ESCALA:y1 * ESCALA, x0 * ESCALA:x1 * ESCALA] = \
                    g[oy:oy + (y1 - y0) * ESCALA, ox:ox + (x1 - x0) * ESCALA]
        return salida

    def tramo(self, cuadros: list, fuerza: float, cancel: Optional[Cancelador] = None) -> list:
        """cuadros: lista de uint8 (alto, ancho, 3) del mismo tamaño -> lista de uint8 x4."""
        import numpy as np

        def revisar():
            if cancel is not None and cancel.cancelado:
                raise Cancelado()
        alto, ancho = cuadros[0].shape[:2]
        H, W = _a_multiplo(alto), _a_multiplo(ancho)

        def preparar(c):
            if (H, W) != (alto, ancho):
                modo = "reflect" if H - alto < alto and W - ancho < ancho else "edge"
                c = np.pad(c, ((0, H - alto), (0, W - ancho), (0, 0)), mode=modo)
            return np.ascontiguousarray(c.transpose(2, 0, 1)[None], np.float32) / 255.0
        originales = [preparar(c) for c in cuadros]
        limpios = []
        for o in originales:
            revisar()
            limpios.append(self._limpiar(o))
        n = len(limpios)
        flujo_cero = np.zeros((1, 2, H, W), np.float32)
        memoria = np.zeros((1, 64, H, W), np.float32)
        atras = [None] * n
        for i in range(n - 1, -1, -1):
            revisar()
            flujo = self._correr("spynet", ref=limpios[i], otro=limpios[i + 1]) if i < n - 1 else flujo_cero
            memoria = self._correr("paso_atras", cuadro=limpios[i], memoria=memoria, flujo=flujo)
            atras[i] = memoria.astype(np.float16)
        memoria = np.zeros((1, 64, H, W), np.float32)
        salida = []
        for i in range(n):
            revisar()
            flujo = self._correr("spynet", ref=limpios[i], otro=limpios[i - 1]) if i > 0 else flujo_cero
            memoria = self._correr("paso_adelante", cuadro=limpios[i], memoria=memoria, flujo=flujo)
            atras_i = atras[i].astype(np.float32)
            atras[i] = None
            g = self._reconstruir(limpios[i], originales[i], atras_i, memoria, fuerza)
            salida.append(np.ascontiguousarray(g[:alto * ESCALA, :ancho * ESCALA]))
        return salida


def _memoria_disponible() -> float:
    """Bytes de RAM para un tramo: la cuarta parte de lo libre, entre 1.5 y 4 GB."""
    try:
        import ctypes

        class _Estado(ctypes.Structure):
            _fields_ = [("largo", ctypes.c_ulong), ("carga", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("total", "libre", "a", "b", "c", "d", "e")]
        e = _Estado()
        e.largo = ctypes.sizeof(_Estado)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(e)):
            return float(min(4e9, max(_MEMORIA, e.libre / 4)))
    except Exception:       # noqa: BLE001 - fuera de Windows, lo prudente
        pass
    return _MEMORIA


def largo_tramo(alto: int, ancho: int) -> int:
    """Cuadros por tramo (sin el solape) segun lo que ocupa el arrastre de cada cuadro.
    Tramos largos = menos cuadros de solape recalculados (con 60, un 20 % de mas)."""
    por_cuadro = 64 * _a_multiplo(alto) * _a_multiplo(ancho) * 2
    return int(max(8, min(60, _memoria_disponible() // por_cuadro - 2 * SOLAPE)))


def agrandar_video(cuadros: Iterable, fuerza: float, cancel: Optional[Cancelador] = None,
                   red: Optional[Red] = None, tramo: Optional[int] = None) -> Iterator:
    """Recibe los cuadros (uint8 alto×ancho×3) en orden y entrega cada uno agrandado x4, en orden.
    Procesa tramos de `tramo` cuadros con SOLAPE de mas por cada lado."""
    red = red or Red()
    it = iter(cuadros)
    buf: deque = deque()      # cuadros desde el indice `base`
    base = 0                  # indice del primer cuadro en buf
    inicio = 0                # primer cuadro aun no entregado
    fin_video = False
    while True:
        if tramo is None and buf:
            tramo = largo_tramo(*buf[0].shape[:2])
        fin = inicio + (tramo or 1)
        while not fin_video and base + len(buf) < fin + SOLAPE:
            try:
                buf.append(next(it))
            except StopIteration:
                fin_video = True
            if tramo is None and buf:
                tramo = largo_tramo(*buf[0].shape[:2])
                fin = inicio + tramo
        total = base + len(buf)
        if inicio >= total:
            return
        fin = min(fin, total)
        desde = max(base, inicio - SOLAPE)
        ventana = list(buf)[desde - base:min(total, fin + SOLAPE) - base]
        hechos = red.tramo(ventana, fuerza, cancel)
        for k in range(inicio, fin):
            yield hechos[k - desde]
        inicio = fin
        while buf and base < inicio - SOLAPE:
            buf.popleft()
            base += 1
