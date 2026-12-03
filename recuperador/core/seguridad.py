"""Comprobacion de la carpeta de salida: nunca se escribe en el medio que se rescata.

Regla del diseno: "todo sale a otra carpeta". Escribir archivos nuevos en la misma
tarjeta dañada puede pisar justo los datos borrados o perdidos que aun se podian
recuperar. Estas funciones solo consultan rutas; no abren ni modifican nada.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

_EXTRAIBLE = 2      # DRIVE_REMOVABLE de Windows


def unidad_de(ruta: Path) -> str:
    """Unidad ("E:") donde esta de verdad `ruta` (resolviendo enlaces), en mayusculas."""
    try:
        real = os.path.realpath(str(ruta))
    except OSError:
        real = os.path.abspath(str(ruta))
    return os.path.splitdrive(real)[0].upper()


def es_extraible(unidad: str) -> bool:
    """True si `unidad` ("E:") es un medio extraible (tarjeta, memoria USB)."""
    if os.name != "nt" or len(unidad) != 2 or unidad[1] != ":":
        return False
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(unidad + "\\") == _EXTRAIBLE
    except Exception:     # noqa: BLE001 - si no se puede saber, no se bloquea
        return False


def _misma_ruta(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))
    except OSError:
        return False


def motivo_salida_insegura(origenes: Iterable[Path], salida: Path,
                           misma_carpeta: bool = True) -> Optional[str]:
    """Texto (para el usuario) de por que no conviene guardar en `salida`, o None.

    - Siempre: la salida esta en la misma tarjeta o memoria extraible que algun
      archivo de origen.
    - Si `misma_carpeta`: la salida es la carpeta donde esta algun origen.
    """
    salida = Path(salida)
    unidad_salida = unidad_de(salida)
    extraible: Optional[bool] = None
    for origen in origenes:
        origen = Path(origen)
        if unidad_salida and unidad_de(origen) == unidad_salida:
            if extraible is None:
                extraible = es_extraible(unidad_salida)
            if extraible:
                return (f"La carpeta de salida está en la misma tarjeta o memoria ({unidad_salida}) que los "
                        "archivos que quieres rescatar. Guardar ahí podría pisar datos que todavía se "
                        "pueden recuperar. Elige una carpeta de tu computadora.")
        if misma_carpeta and _misma_ruta(origen.parent, salida):
            return ("La carpeta de salida es la misma donde están los archivos originales. "
                    "Elige otra carpeta para que los resultados no se mezclen con los originales.")
    return None
