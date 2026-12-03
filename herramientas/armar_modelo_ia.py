"""Arma modelos/realesr-general-x4v3-textura.onnx: el modelo de IA con todo lo de alrededor
dentro del mismo grafo, para que la tarjeta grafica haga el trabajo completo de cada cuadro.

    cuadro uint8 (1, alto, ancho, 3)  ─┬─> a decimales, a planos ─> Real-ESRGAN x4 ──────────┐
                                       └─> detalle fino (menos un desenfoque gaussiano) ─>     ├─> suma, recorte ─> uint8 (1, 4·alto, 4·ancho, 3)
                                            agrandado Lanczos x4 × fuerza ─────────────────────┘

Solo hace falta el paquete `onnx` para armarlo (una vez); el programa solo usa onnxruntime.
Uso:  python herramientas/armar_modelo_ia.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

RAIZ = Path(__file__).resolve().parents[1]
BASE = RAIZ / "modelos" / "realesr-general-x4v3.onnx"
SALIDA = RAIZ / "modelos" / "realesr-general-x4v3-textura.onnx"
SIGMA = 6.0          # igual que el desenfoque de la version por procesador (en el tamaño x4)
ESCALA = 4


def _gauss(sigma: float) -> np.ndarray:
    r = int(math.ceil(3 * sigma))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = np.exp(-x * x / (2 * sigma * sigma))
    return (k / k.sum()).astype(np.float32)


def _lanczos_x4(a: int = 3) -> np.ndarray:
    """Nucleo 1D para agrandar x4 con Lanczos mediante una convolucion transpuesta (paso 4,
    relleno 10 a cada lado): el peso k corresponde a la distancia (k - 10 + 0.5)/4 - 0.5 entre el
    pixel de salida y el de entrada, la misma alineacion que un Resize "half_pixel". Cada fase
    (k mod 4) suma 1 para no cambiar el brillo. (El Resize bicubico de ONNX no lo hace DirectML:
    se iria al procesador y seria 15 veces mas lento.)"""
    d = (np.arange(8 * a) - 10 + 0.5) / ESCALA - 0.5
    w = np.sinc(d) * np.sinc(d / a) * (np.abs(d) < a)
    for fase in range(ESCALA):
        w[fase::ESCALA] /= w[fase::ESCALA].sum()
    return w.astype(np.float32)


def armar(base: Path = BASE, salida: Path = SALIDA) -> Path:
    m = onnx.load(str(base))
    g = m.graph
    entrada_ia = g.input[0].name
    salida_ia = g.output[0].name
    # el modelo original queda dentro, con sus nombres prefijados
    for i, n in enumerate(g.node):
        n.name = "ia/" + (n.name or f"n{i}")
        n.input[:] = ["ia/" + i if i else i for i in n.input]
        n.output[:] = ["ia/" + o for o in n.output]
    for t in g.initializer:
        t.name = "ia/" + t.name
    x_ia, y_ia = "ia/" + entrada_ia, "ia/" + salida_ia

    # El desenfoque es lineal: el detalle se saca en el tamaño original (sigma/4, 16 veces menos
    # pixeles y un nucleo 4 veces mas corto) y despues se agranda. Mucho mas rapido en la GPU.
    k = _gauss(SIGMA / ESCALA)
    r = len(k) // 2
    ini = [
        numpy_helper.from_array(np.array(255.0, np.float32), "c255"),
        numpy_helper.from_array(np.array(0.5, np.float32), "c05"),
        numpy_helper.from_array(np.array(0.0, np.float32), "c0"),
        numpy_helper.from_array(np.array(1.0, np.float32), "c1"),
        numpy_helper.from_array(np.array([0, 0, r, r, 0, 0, r, r], np.int64), "relleno"),
        numpy_helper.from_array(np.tile(k.reshape(1, 1, 1, -1), (3, 1, 1, 1)), "k_h"),
        numpy_helper.from_array(np.tile(k.reshape(1, 1, -1, 1), (3, 1, 1, 1)), "k_v"),
        numpy_helper.from_array(np.tile(_lanczos_x4().reshape(1, 1, 1, -1), (3, 1, 1, 1)), "l_h"),
        numpy_helper.from_array(np.tile(_lanczos_x4().reshape(1, 1, -1, 1), (3, 1, 1, 1)), "l_v"),
    ]
    nodos = [
        helper.make_node("Cast", ["cuadro"], ["f"], to=TensorProto.FLOAT),
        helper.make_node("Div", ["f", "c255"], ["f01"]),
        helper.make_node("Transpose", ["f01"], [x_ia], perm=[0, 3, 1, 2]),
        # detalle fino (original menos desenfocado), agrandado como en el modo clasico
        helper.make_node("Pad", [x_ia, "relleno"], ["x_r"], mode="reflect"),
        helper.make_node("Conv", ["x_r", "k_h"], ["b_h"], group=3),
        helper.make_node("Conv", ["b_h", "k_v"], ["borroso"], group=3),
        helper.make_node("Sub", [x_ia, "borroso"], ["detalle_chico"]),
        helper.make_node("ConvTranspose", ["detalle_chico", "l_h"], ["detalle_h"], group=3,
                         strides=[1, ESCALA], pads=[0, 10, 0, 10]),
        helper.make_node("ConvTranspose", ["detalle_h", "l_v"], ["detalle"], group=3,
                         strides=[ESCALA, 1], pads=[10, 0, 10, 0]),
        helper.make_node("Mul", ["detalle", "fuerza"], ["detalle_f"]),
        helper.make_node("Add", [y_ia, "detalle_f"], ["mezcla"]),
        helper.make_node("Clip", ["mezcla", "c0", "c1"], ["recortado"]),
        helper.make_node("Mul", ["recortado", "c255"], ["r255"]),
        helper.make_node("Add", ["r255", "c05"], ["redondeado"]),
        helper.make_node("Transpose", ["redondeado"], ["hwc"], perm=[0, 2, 3, 1]),
        helper.make_node("Cast", ["hwc"], ["grande"], to=TensorProto.UINT8),
    ]
    # el primer bloque (a decimales) va antes que el modelo; el resto, despues
    previos, despues = nodos[:3], nodos[3:]
    todos = previos + list(g.node) + despues
    nuevo = helper.make_graph(
        todos, "realesr_textura",
        [helper.make_tensor_value_info("cuadro", TensorProto.UINT8, [1, "alto", "ancho", 3]),
         helper.make_tensor_value_info("fuerza", TensorProto.FLOAT, [])],
        [helper.make_tensor_value_info("grande", TensorProto.UINT8, [1, "alto4", "ancho4", 3])],
        initializer=list(g.initializer) + ini)
    opset = max([o.version for o in m.opset_import if o.domain in ("", "ai.onnx")] + [13])
    modelo = helper.make_model(nuevo, opset_imports=[helper.make_opsetid("", opset)],
                               producer_name="RecuperadorSD")
    modelo.ir_version = m.ir_version or 8
    onnx.checker.check_model(modelo)
    salida.parent.mkdir(parents=True, exist_ok=True)
    tmp = salida.with_suffix(".tmp")
    onnx.save(modelo, str(tmp))
    tmp.replace(salida)
    return salida


if __name__ == "__main__":
    print(armar(*(Path(a) for a in sys.argv[1:3])))
