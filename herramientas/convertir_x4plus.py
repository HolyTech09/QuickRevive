"""Convierte RealESRGAN_x4plus.pth (PyTorch) a ONNX sin necesitar PyTorch.

Lee los pesos del .pth con un lector restringido (solo acepta tensores; nunca ejecuta codigo del
archivo) y arma la red RRDBNet (23 bloques RRDB, 64 canales) nodo por nodo.
Uso:  python herramientas/convertir_x4plus.py RUTA/RealESRGAN_x4plus.pth [salida.onnx]
"""
from __future__ import annotations

import pickle
import sys
import zipfile
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

RAIZ = Path(__file__).resolve().parents[1]
SALIDA = RAIZ / "modelos" / "realesr-x4plus.onnx"
_TIPOS = {"FloatStorage": np.float32, "HalfStorage": np.float16}


class _Ignorado:
    """Sustituto inofensivo de cualquier objeto que no sea un tensor (metadatos del archivo)."""
    def __init__(self, *a, **k):
        pass

    def __setstate__(self, estado):
        pass

    def __call__(self, *a, **k):
        return _Ignorado()


class _Pendiente:
    """Tensor cuyo contenido se lee despues (en el formato antiguo los datos van al final)."""
    def __init__(self, almacen, desplazamiento, forma, pasos):
        self.almacen, self.desplazamiento, self.forma, self.pasos = almacen, desplazamiento, forma, pasos

    def leer(self, datos_de) -> np.ndarray:
        tipo, clave = self.almacen
        datos = np.frombuffer(datos_de(clave), tipo)
        if not self.forma:
            return datos[self.desplazamiento].astype(np.float32)
        t = np.lib.stride_tricks.as_strided(
            datos[self.desplazamiento:], self.forma, [p * datos.itemsize for p in self.pasos])
        return np.array(t, np.float32)


def leer_pth(ruta: Path, tolerante: bool = False) -> dict[str, np.ndarray]:
    """Lee los tensores de un .pth (formato zip moderno o el antiguo de antes de PyTorch 1.6)."""
    es_zip = zipfile.is_zipfile(ruta)

    class _Tipo:
        def __init__(self, nombre):
            self.nombre = nombre

    def _tensor(almacen, desplazamiento, forma, pasos, *_):
        return _Pendiente(almacen, desplazamiento, tuple(forma), tuple(pasos))

    class Lector(pickle.Unpickler):
        def find_class(self, modulo, nombre):
            if modulo == "collections" and nombre == "OrderedDict":
                import collections
                return collections.OrderedDict
            if modulo == "torch._utils" and nombre == "_rebuild_tensor_v2":
                return _tensor
            if modulo == "torch._utils" and nombre == "_rebuild_parameter":
                return lambda datos, *_: datos
            if modulo == "torch" and nombre in _TIPOS:
                return _Tipo(nombre)
            if tolerante:
                return _Ignorado
            raise pickle.UnpicklingError(f"objeto no permitido en el modelo: {modulo}.{nombre}")

        def persistent_load(self, pid):
            _, tipo, clave, *_ = pid
            return (_TIPOS[tipo.nombre], clave)

    if es_zip:
        z = zipfile.ZipFile(ruta)
        raiz = z.namelist()[0].split("/")[0]
        with z.open(f"{raiz}/data.pkl") as f:
            estado = Lector(f).load()
        datos_de = lambda clave: z.read(f"{raiz}/data/{clave}")  # noqa: E731
    else:
        # formato antiguo: numero magico, version, info del sistema, el diccionario, la lista de
        # almacenes y despues cada almacen (cantidad de elementos en 8 bytes + los bytes)
        with open(ruta, "rb") as f:
            for _ in range(3):
                Lector(f).load()
            estado = Lector(f).load()
            claves = Lector(f).load()
            crudos = {}
            for clave in claves:
                cantidad = int.from_bytes(f.read(8), "little")
                tipo = next(t for (t, c) in _almacenes(estado) if c == clave)
                crudos[clave] = f.read(cantidad * np.dtype(tipo).itemsize)
        datos_de = crudos.__getitem__
    pesos = dict(estado.get("params_ema") or estado.get("params") or estado.get("state_dict") or estado)
    return {k: v.leer(datos_de) for k, v in pesos.items() if isinstance(v, _Pendiente)}


def _almacenes(estado):
    """Todos los (tipo, clave) de almacen que aparecen en los tensores del diccionario."""
    pila = [estado]
    while pila:
        x = pila.pop()
        if isinstance(x, _Pendiente):
            yield x.almacen
        elif isinstance(x, dict):
            pila.extend(x.values())


def armar(pesos: dict[str, np.ndarray], salida: Path = SALIDA) -> Path:
    nodos, ini = [], []
    cuenta = iter(range(10 ** 6))

    def nuevo(p="t"):
        return f"{p}{next(cuenta)}"

    def conv(x, nombre, lrelu=False):
        w, b = nombre + ".weight", nombre + ".bias"
        if w not in {i.name for i in ini[-4:]}:
            ini.append(numpy_helper.from_array(pesos[w], w))
            ini.append(numpy_helper.from_array(pesos[b], b))
        y = nuevo()
        nodos.append(helper.make_node("Conv", [x, w, b], [y], pads=[1, 1, 1, 1]))
        if lrelu:
            z = nuevo()
            nodos.append(helper.make_node("LeakyRelu", [y], [z], alpha=0.2))
            return z
        return y

    def cat(*xs):
        y = nuevo()
        nodos.append(helper.make_node("Concat", list(xs), [y], axis=1))
        return y

    def residuo(x, r):  # r * 0.2 + x
        a, b = nuevo(), nuevo()
        nodos.append(helper.make_node("Mul", [r, "c02"], [a]))
        nodos.append(helper.make_node("Add", [a, x], [b]))
        return b

    def rdb(x, p):
        x1 = conv(x, p + ".conv1", True)
        x2 = conv(cat(x, x1), p + ".conv2", True)
        x3 = conv(cat(x, x1, x2), p + ".conv3", True)
        x4 = conv(cat(x, x1, x2, x3), p + ".conv4", True)
        x5 = conv(cat(x, x1, x2, x3, x4), p + ".conv5")
        return residuo(x, x5)

    def doble(x):
        y = nuevo()
        nodos.append(helper.make_node("Resize", [x, "", "escala2"], [y], mode="nearest",
                                      nearest_mode="floor", coordinate_transformation_mode="asymmetric"))
        return y

    ini += [numpy_helper.from_array(np.array(0.2, np.float32), "c02"),
            numpy_helper.from_array(np.array([1, 1, 2, 2], np.float32), "escala2")]
    feat = conv("entrada", "conv_first")
    x = feat
    i = 0
    while f"body.{i}.rdb1.conv1.weight" in pesos:
        y = x
        for k in (1, 2, 3):
            y = rdb(y, f"body.{i}.rdb{k}")
        x = residuo(x, y)
        i += 1
    cuerpo = conv(x, "conv_body")
    suma = nuevo()
    nodos.append(helper.make_node("Add", [feat, cuerpo], [suma]))
    f = conv(doble(suma), "conv_up1", True)
    f = conv(doble(f), "conv_up2", True)
    f = conv(f, "conv_hr", True)
    out = conv(f, "conv_last")
    nodos.append(helper.make_node("Identity", [out], ["salida"]))
    g = helper.make_graph(
        nodos, "realesrgan_x4plus",
        [helper.make_tensor_value_info("entrada", TensorProto.FLOAT, [1, 3, "alto", "ancho"])],
        [helper.make_tensor_value_info("salida", TensorProto.FLOAT, [1, 3, "alto4", "ancho4"])],
        initializer=ini)
    m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)], producer_name="RecuperadorSD")
    m.ir_version = 8
    onnx.checker.check_model(m)
    salida.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(m, str(salida))
    return salida


if __name__ == "__main__":
    print(armar(leer_pth(Path(sys.argv[1])), Path(sys.argv[2]) if len(sys.argv) > 2 else SALIDA))
