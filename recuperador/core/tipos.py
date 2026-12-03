"""Tipos compartidos por todos los motores y la interfaz. NO cambiar firmas."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# progreso(fraccion 0..1, mensaje corto en espanol)
ProgresoCb = Callable[[float, str], None]

OK = "OK"            # recuperado/reparado completo y validado
PARCIAL = "PARCIAL"  # se salvo algo pero con perdida (foto cortada, video sin audio, etc.)
FALLO = "FALLO"      # no se pudo salvar nada util


class Cancelado(Exception):
    """El usuario cancelo la operacion."""


class Cancelador:
    """Bandera de cancelacion segura entre hilos."""

    def __init__(self) -> None:
        self._ev = threading.Event()

    def cancelar(self) -> None:
        self._ev.set()

    @property
    def cancelado(self) -> bool:
        return self._ev.is_set()

    def comprobar(self) -> None:
        if self._ev.is_set():
            raise Cancelado()


@dataclass
class ResultadoArchivo:
    origen: str                    # ruta de entrada, o "cluster 1234" / "offset 0x..." en recuperacion
    salida: Optional[Path]         # archivo escrito (None si FALLO)
    tipo: str                      # extension real en mayusculas: "JPG", "AVI", "MP4", "PNG"...
    estado: str                    # OK | PARCIAL | FALLO
    detalle: str = ""              # explicacion corta en espanol para el usuario
    tam: int = 0                   # bytes escritos


@dataclass
class Diagnostico:
    ruta: Path
    tipo_real: str                 # formato detectado por contenido ("JPG", "MP4", "DESCONOCIDO"...)
    sano: bool                     # True si abre y decodifica completo
    problemas: list[str] = field(default_factory=list)   # en espanol
    reparable: bool = False
    sugerencia: str = ""           # que hara la reparacion / que necesita (p. ej. archivo de referencia)


@dataclass
class Disco:
    numero: int                    # indice de \\.\PhysicalDriveN
    nombre: str
    tam: int                       # bytes
    letras: list[str]              # ["D:"]
    removible: bool
    sistema: bool = False          # True si contiene Windows: la interfaz NO debe ofrecerlo


def sin_progreso(_f: float, _m: str) -> None:
    pass


def ruta_unica(carpeta: Path, nombre: str) -> Path:
    """Ruta dentro de `carpeta` que no existe aun (nunca se sobrescribe nada)."""
    carpeta.mkdir(parents=True, exist_ok=True)
    destino = carpeta / nombre
    base, ext, n = destino.stem, destino.suffix, 1
    while destino.exists():
        destino = carpeta / f"{base}_{n}{ext}"
        n += 1
    return destino
