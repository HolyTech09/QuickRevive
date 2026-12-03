"""Convierte RealBasicVSR (mmediting, .pth de PyTorch) a cuatro modelos ONNX, sin PyTorch.

RealBasicVSR mira el video entero: limpia cada cuadro, calcula el movimiento entre cuadros
vecinos (SPyNet) y arrastra informacion hacia atras y hacia adelante en el tiempo antes de
agrandar. Como el arrastre es un bucle sobre los cuadros, se parte en piezas que maneja Python:

    limpiar.onnx      cuadro -> cuadro limpio                      (1, 3, h, w)
    spynet.onnx       (ref, otro) -> movimiento                    (1, 2, h, w)
    paso_atras.onnx   (cuadro, memoria, movimiento) -> memoria     (1, 64, h, w)
    paso_adelante.onnx  igual, con los pesos de la otra direccion
    reconstruir.onnx  (cuadro, memoria atras, memoria adelante) -> cuadro x4

Uso:  python herramientas/convertir_realbasicvsr.py RUTA/realbasicvsr.pth [carpeta_salida]
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

sys.path.insert(0, str(Path(__file__).resolve().parent))
from convertir_x4plus import leer_pth  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]
CARPETA = RAIZ / "modelos" / "realbasicvsr"
F = TensorProto.FLOAT


class Grafo:
    def __init__(self, pesos: dict[str, np.ndarray]):
        self.p, self.nodos, self.ini, self.n = pesos, [], {}, 0

    def t(self) -> str:
        self.n += 1
        return f"t{self.n}"

    def const(self, valor, tipo=np.float32) -> str:
        nombre = f"c{len(self.ini)}"
        self.ini[nombre] = numpy_helper.from_array(np.array(valor, tipo), nombre)
        return nombre

    def op(self, tipo, entradas, **attrs) -> str:
        y = self.t()
        self.nodos.append(helper.make_node(tipo, list(entradas), [y], **attrs))
        return y

    def conv(self, x, clave, k=3) -> str:
        w, b = clave + ".weight", clave + ".bias"
        for c in (w, b):
            if c not in self.ini:
                self.ini[c] = numpy_helper.from_array(self.p[c].astype(np.float32), c)
        r = (k - 1) // 2
        return self.op("Conv", [x, w, b], pads=[r, r, r, r])

    def lrelu(self, x, a=0.1):
        return self.op("LeakyRelu", [x], alpha=a)

    def bloques(self, x, clave):
        """ResidualBlocksWithInputConv: conv de entrada + LeakyReLU + bloques residuales sin BN."""
        y = self.lrelu(self.conv(x, clave + ".main.0"))
        i = 0
        while f"{clave}.main.2.{i}.conv1.weight" in self.p:
            r = self.conv(self.op("Relu", [self.conv(y, f"{clave}.main.2.{i}.conv1")]), f"{clave}.main.2.{i}.conv2")
            y = self.op("Add", [y, r])
            i += 1
        return y

    def deformar(self, x, flujo, relleno="zeros"):
        """flow_warp de mmediting (bilineal, align_corners=True)."""
        forma = self.op("Shape", [x])
        h = self.op("Cast", [self.op("Slice", [forma, self.const([2], np.int64), self.const([3], np.int64)])], to=F)
        w = self.op("Cast", [self.op("Slice", [forma, self.const([3], np.int64), self.const([4], np.int64)])], to=F)
        cero, uno = self.const(0.0), self.const(1.0)
        xs = self.op("Range", [cero, self.op("Squeeze", [w, self.const([0], np.int64)]), uno])
        ys = self.op("Range", [cero, self.op("Squeeze", [h, self.const([0], np.int64)]), uno])
        gx = self.op("Reshape", [xs, self.const([1, 1, -1], np.int64)])
        gy = self.op("Reshape", [ys, self.const([1, -1, 1], np.int64)])
        fx = self.op("Gather", [flujo, self.const(0, np.int64)], axis=1)
        fy = self.op("Gather", [flujo, self.const(1, np.int64)], axis=1)
        dos = self.const(2.0)

        def normal(g, f, n):
            esc = self.op("Div", [dos, self.op("Max", [self.op("Sub", [n, uno]), uno])])
            return self.op("Sub", [self.op("Mul", [self.op("Add", [g, f]), esc]), uno])
        nx = self.op("Unsqueeze", [normal(gx, fx, w), self.const([3], np.int64)])
        ny = self.op("Unsqueeze", [normal(gy, fy, h), self.const([3], np.int64)])
        rejilla = self.op("Concat", [nx, ny], axis=3)
        return self.op("GridSample", [x, rejilla], align_corners=1, mode="bilinear", padding_mode=relleno)

    def guardar(self, entradas, salidas, ruta: Path, nombre: str):
        g = helper.make_graph(self.nodos, nombre, entradas, salidas, initializer=list(self.ini.values()))
        m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 16)], producer_name="RecuperadorSD")
        m.ir_version = 8
        onnx.checker.check_model(m)
        onnx.save(m, str(ruta))


def _v(nombre, canales, tipo=F, forma=None):
    return helper.make_tensor_value_info(nombre, tipo, forma or [1, canales, "alto", "ancho"])


def limpiar(p, ruta):
    g = Grafo(p)
    r = g.conv(g.bloques("x", "image_cleaning.0"), "image_cleaning.1")
    g.nodos.append(helper.make_node("Add", ["x", r], ["y"]))
    g.guardar([_v("x", 3)], [_v("y", 3)], ruta, "limpiar")


def spynet(p, ruta):
    """Entradas ya en un tamaño multiplo de 32 (Python agranda antes y ajusta despues)."""
    g = Grafo(p)
    media = g.const(np.array([0.485, 0.456, 0.406], np.float32).reshape(1, 3, 1, 1))
    desv = g.const(np.array([0.229, 0.224, 0.225], np.float32).reshape(1, 3, 1, 1))
    ref = [g.op("Div", [g.op("Sub", ["ref", media]), desv])]
    otro = [g.op("Div", [g.op("Sub", ["otro", media]), desv])]
    for _ in range(5):
        ref.append(g.op("AveragePool", [ref[-1]], kernel_shape=[2, 2], strides=[2, 2]))
        otro.append(g.op("AveragePool", [otro[-1]], kernel_shape=[2, 2], strides=[2, 2]))
    ref, otro = ref[::-1], otro[::-1]
    # movimiento inicial: ceros del tamaño del nivel mas chico (2 canales)
    flujo = g.op("Mul", [g.op("Slice", [ref[0], g.const([0], np.int64), g.const([2], np.int64),
                                        g.const([1], np.int64)]), g.const(0.0)])
    pre = "basicvsr.spynet.basic_module"
    for nivel in range(6):
        if nivel == 0:
            arriba = flujo
        else:
            arriba = g.op("Mul", [g.op("Resize", [flujo, "", g.const([1, 1, 2, 2])], mode="linear",
                                       coordinate_transformation_mode="align_corners"), g.const(2.0)])
        x = g.op("Concat", [ref[nivel], g.deformar(otro[nivel], arriba, "border"), arriba], axis=1)
        for k in range(5):
            x = g.conv(x, f"{pre}.{nivel}.basic_module.{k}.conv", 7)
            if k < 4:
                x = g.op("Relu", [x])
        flujo = g.op("Add", [arriba, x])
    g.nodos.append(helper.make_node("Identity", [flujo], ["flujo"]))
    g.guardar([_v("ref", 3), _v("otro", 3)], [_v("flujo", 2)], ruta, "spynet")


def paso(p, ruta, clave):
    g = Grafo(p)
    x = g.op("Concat", ["cuadro", g.deformar("memoria", "flujo")], axis=1)
    y = g.bloques(x, clave)
    g.nodos.append(helper.make_node("Identity", [y], ["nueva"]))
    g.guardar([_v("cuadro", 3), _v("memoria", 64), _v("flujo", 2)], [_v("nueva", 64)], ruta, "paso")


def reconstruir(p, ruta):
    """Agranda x4 y, como el modelo de imagen, le devuelve la textura fina del original
    (`fuerza`, 0 = nada). Sale ya en uint8 (1, 4·alto, 4·ancho, 3)."""
    from armar_modelo_ia import ESCALA, SIGMA, _gauss, _lanczos_x4
    g = Grafo(p)
    b = "basicvsr."
    x = g.lrelu(g.conv(g.op("Concat", ["atras", "adelante"], axis=1), b + "fusion", 1))
    x = g.lrelu(g.op("DepthToSpace", [g.conv(x, b + "upsample1.upsample_conv")], blocksize=2, mode="CRD"))
    x = g.lrelu(g.op("DepthToSpace", [g.conv(x, b + "upsample2.upsample_conv")], blocksize=2, mode="CRD"))
    x = g.conv(g.lrelu(g.conv(x, b + "conv_hr")), b + "conv_last")
    base = g.op("Resize", ["cuadro", "", g.const([1, 1, 4, 4])], mode="linear",
                coordinate_transformation_mode="half_pixel")
    y = g.op("Add", [x, base])
    # textura: original menos su desenfoque, agrandado con Lanczos (igual que armar_modelo_ia)
    k = _gauss(SIGMA / ESCALA)
    r = len(k) // 2
    lz = _lanczos_x4()
    rel = g.op("Pad", ["original", g.const([0, 0, r, r, 0, 0, r, r], np.int64)], mode="reflect")
    bor = g.op("Conv", [g.op("Conv", [rel, g.const(np.tile(k.reshape(1, 1, 1, -1), (3, 1, 1, 1)))], group=3),
                        g.const(np.tile(k.reshape(1, 1, -1, 1), (3, 1, 1, 1)))], group=3)
    det = g.op("Sub", ["original", bor])
    det = g.op("ConvTranspose", [det, g.const(np.tile(lz.reshape(1, 1, 1, -1), (3, 1, 1, 1)))], group=3,
               strides=[1, ESCALA], pads=[0, 10, 0, 10])
    det = g.op("ConvTranspose", [det, g.const(np.tile(lz.reshape(1, 1, -1, 1), (3, 1, 1, 1)))], group=3,
               strides=[ESCALA, 1], pads=[10, 0, 10, 0])
    y = g.op("Add", [y, g.op("Mul", [det, "fuerza"])])
    y = g.op("Add", [g.op("Mul", [g.op("Clip", [y, g.const(0.0), g.const(1.0)]), g.const(255.0)]), g.const(0.5)])
    y = g.op("Transpose", [y], perm=[0, 2, 3, 1])
    g.nodos.append(helper.make_node("Cast", [y], ["grande"], to=TensorProto.UINT8))
    g.guardar([_v("cuadro", 3), _v("original", 3), _v("atras", 64), _v("adelante", 64),
               helper.make_tensor_value_info("fuerza", F, [])],
              [helper.make_tensor_value_info("grande", TensorProto.UINT8, [1, "alto4", "ancho4", 3])],
              ruta, "reconstruir")


def convertir(pth: Path, carpeta: Path = CARPETA) -> Path:
    p = leer_pth(pth, tolerante=True)
    # los pesos de inferencia oficiales son los promediados (generator_ema)
    pre = "generator_ema." if any(k.startswith("generator_ema.") for k in p) else "generator."
    p = {k.removeprefix(pre): v for k, v in p.items() if k.startswith(pre)}
    carpeta.mkdir(parents=True, exist_ok=True)
    limpiar(p, carpeta / "limpiar.onnx")
    spynet(p, carpeta / "spynet.onnx")
    paso(p, carpeta / "paso_atras.onnx", "basicvsr.backward_resblocks")
    paso(p, carpeta / "paso_adelante.onnx", "basicvsr.forward_resblocks")
    reconstruir(p, carpeta / "reconstruir.onnx")
    return carpeta


if __name__ == "__main__":
    print(convertir(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else CARPETA))
