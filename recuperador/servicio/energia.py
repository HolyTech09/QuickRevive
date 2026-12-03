"""Que Windows no suspenda el equipo mientras hay un trabajo largo (una IA de video tarda horas).

La pantalla sí se puede apagar; lo que se impide es la suspensión, que cortaría el trabajo.
SetThreadExecutionState vale para el hilo que la llama: se usa dentro del hilo del trabajo.
"""
from __future__ import annotations

import sys
from contextlib import contextmanager
from typing import Iterator

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _poner(estado: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(estado)))
    except Exception:       # noqa: BLE001 - sin esto el trabajo sigue igual
        return False


@contextmanager
def sin_suspender() -> Iterator[bool]:
    """Mientras dure el bloque, el equipo no se suspende solo. Da True si Windows lo aceptó."""
    activo = _poner(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        yield activo
    finally:
        if activo:
            _poner(ES_CONTINUOUS)
