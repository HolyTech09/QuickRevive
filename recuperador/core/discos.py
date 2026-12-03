"""Listar discos y copiar uno, bit a bit, a un archivo de imagen .img.

El disco origen se abre SIEMPRE en modo 'rb' (solo lectura).

La copia se hace por fases, al estilo de GNU ddrescue (docs/INVESTIGACION.md, 1.1):
primero lo facil y al final lo dificil, para no gastar la poca vida de una tarjeta
moribunda en las zonas malas antes de haber salvado las buenas.

  1. copia     bloques grandes; ante un error se salta hacia delante (salto que se
               duplica con cada error seguido), luego se repasa hacia atras y por
               ultimo se barre lo que quedo sin intentar
  2. recorte   cada zona fallida se lee sector a sector desde sus dos bordes hasta
               el primer sector malo
  3. raspado   el interior de las zonas fallidas, sector a sector (con muestreo en
               las zonas muertas largas, para no eternizarse)
  4. reintentos  unas pocas pasadas mas sobre los sectores malos

El estado de cada trozo del disco se guarda en `<salida>.map`, con el formato de
mapa de ddrescue, cada cierto tiempo y de forma atomica. Si existen la imagen y un
mapa sin terminar del mismo tamano de disco, la copia continua donde se quedo.
Lo ilegible queda en ceros en la imagen y se anota en `<salida>.log`.

La lectura va detras de un objeto "lector" (leer / reabrir / cerrar) que se puede
inyectar: asi el motor se prueba con un disco simulado.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from bisect import bisect_right
from pathlib import Path

from .tipos import Cancelado, Cancelador, Disco, ProgresoCb, ruta_unica, sin_progreso

SECTOR = 512
BLOQUE = 1024 * 1024            # se conserva por compatibilidad; tamano maximo de bloque/trozo
BLOQUE_COPIA = 64 * 1024        # bloque de la fase de copia (el de ddrescue)
_BLOQUE_MAX = BLOQUE
_BUSES_EXTRAIBLES = {"USB", "SD", "MMC"}
_NO_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Codigos de Windows que significan "el dispositivo ya no esta":
# 21 no esta listo, 55 ya no esta disponible, 433 no existe, 1167 no conectado
_WINERROR_AUSENTE = frozenset((21, 55, 433, 1167))
_BLOQUES_MUERTOS = 8            # lecturas fallidas seguidas antes de comprobar si la tarjeta sigue ahi
_FALLOS_PARA_SONDEAR = 64       # despues, se vuelve a comprobar cada tantas lecturas fallidas seguidas
_SECTORES_MUERTOS = 64          # sectores malos seguidos antes de dejar de insistir uno a uno en una zona
_TOPE_SECTORES_ZONA = 192       # lecturas que se calcula que costara, como mucho, repasar una zona
_LENTITUD_ZONA_DANADA = 4.0     # veces que tarda una lectura en zona dañada frente a una normal (suposicion)
_LIMITE_LECTURA_S = 5.0         # una lectura que tarda mas se abandona y cuenta como fallida
_GRACIA_CANCELAR_S = 2.0        # espera a que una lectura abandonada devuelva el control
_GUARDAR_MAPA_CADA_S = 30.0
_REINTENTOS = 1

_TEXTO_DESCONECTADA = ("La tarjeta se desconectó (o el lector dejó de responder) durante la copia. "
                       "Lo que ya se había copiado quedó guardado, junto con su mapa, para poder "
                       "continuar la copia sin empezar de cero cuando vuelvas a conectarla.")
_TEXTO_NO_RESPONDE = ("No se pudo leer nada de la tarjeta: no responde. Comprueba que está "
                      "bien conectada (o prueba otro lector) y empieza de nuevo.")

# Estados de un trozo en el mapa (los mismos caracteres que usa ddrescue)
SIN_INTENTAR, SIN_RECORTAR, SIN_RASPAR, MALO, HECHO = "?", "*", "/", "-", "+"
_ESTADOS = SIN_INTENTAR + SIN_RECORTAR + SIN_RASPAR + MALO + HECHO


class TarjetaDesconectada(OSError):
    """El dispositivo dejo de responder a mitad de la copia.

    `imagen` y `mapa` son las rutas de la copia a medias que quedo guardada para
    continuar (None si no quedo nada)."""

    imagen: Path | None = None
    mapa: Path | None = None


class LecturaLenta(OSError):
    """Una lectura tardo mas del limite y se abandono (cuenta como fallida)."""


_PS_DISCOS = r"""
$ErrorActionPreference = 'Stop'
$r = @(Get-Disk | ForEach-Object {
  $d = $_
  $p = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue)
  [pscustomobject]@{
    Numero   = [int]$d.Number
    Nombre   = "$($d.FriendlyName)"
    Tam      = [int64]$d.Size
    Bus      = "$($d.BusType)"
    Arranque = [bool]($d.IsBoot -or $d.IsSystem -or (@($p | Where-Object { $_.IsBoot -or $_.IsSystem }).Count -gt 0))
    Letras   = @($p | Where-Object { $_.DriveLetter } | ForEach-Object { "$($_.DriveLetter):" })
  }
})
ConvertTo-Json -InputObject $r -Depth 4 -Compress
"""

# Plan B (WMI) por si el modulo Storage no esta disponible
_PS_WMI = r"""
$ErrorActionPreference = 'Stop'
$letras = @{}
Get-CimInstance Win32_LogicalDiskToPartition | ForEach-Object {
  if ("$($_.Antecedent.DeviceID)" -match 'Disk #(\d+)') {
    $n = [int]$Matches[1]
    if (-not $letras.ContainsKey($n)) { $letras[$n] = @() }
    $letras[$n] += "$($_.Dependent.DeviceID)"
  }
}
$r = @(Get-CimInstance Win32_DiskDrive | ForEach-Object {
  $n = [int]$_.Index
  [pscustomobject]@{
    Numero   = $n
    Nombre   = "$($_.Model)"
    Tam      = [int64]$_.Size
    Bus      = $(if ("$($_.MediaType)" -match 'Removable' -or "$($_.InterfaceType)" -eq 'USB') { 'USB' } else { "$($_.InterfaceType)" })
    Arranque = $false
    Letras   = @($letras[$n] | Where-Object { $_ })
  }
})
ConvertTo-Json -InputObject $r -Depth 4 -Compress
"""


def _powershell(guion: str) -> list[dict]:
    r = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", guion],
        capture_output=True, timeout=60, creationflags=_NO_VENTANA,
    )
    if r.returncode != 0:
        raise OSError(r.stderr.decode("utf-8", "replace").strip() or "PowerShell fallo")
    texto = r.stdout.decode("utf-8", "replace").strip()
    if not texto:
        return []
    datos = json.loads(texto)
    return [datos] if isinstance(datos, dict) else list(datos)


def _a_discos(filas: list[dict]) -> list[Disco]:
    unidad_windows = (os.environ.get("SystemDrive") or "C:").upper()
    discos = []
    for f in filas:
        letras = f.get("Letras") or []
        if isinstance(letras, str):
            letras = [letras]
        letras = sorted(str(x).upper() for x in letras if x)
        bus = str(f.get("Bus") or "").upper()
        discos.append(Disco(
            numero=int(f.get("Numero", 0)),
            nombre=str(f.get("Nombre") or "").strip() or f"Disco {f.get('Numero', '?')}",
            tam=int(f.get("Tam") or 0),
            letras=letras,
            removible=bus in _BUSES_EXTRAIBLES,
            sistema=bool(f.get("Arranque")) or unidad_windows in letras,
        ))
    discos.sort(key=lambda d: d.numero)
    return discos


def listar_discos() -> list[Disco]:
    """Discos fisicos del equipo. `sistema=True` marca el que contiene Windows.

    Solo consulta datos generales (nombre, tamano, letras): no lee el contenido.
    Devuelve lista vacia SOLO si la consulta funciono y no hay discos. Si no se
    pudo consultar lanza OSError: "no se pudo preguntar" no es "no hay ninguno".
    """
    if os.name != "nt":
        return []
    funciono = False
    motivo: BaseException | None = None
    for guion in (_PS_DISCOS, _PS_WMI):
        try:
            filas = _powershell(guion)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            motivo = e
            continue
        funciono = True
        if filas:
            return _a_discos(filas)
    if funciono:
        return []
    raise OSError("Windows no contestó al preguntarle qué discos hay conectados. "
                  "Pulsa Actualizar para intentarlo otra vez.") from motivo


def _ruta_dispositivo(disco: Disco) -> str:
    return rf"\\.\PhysicalDrive{disco.numero}"


def _abrir_origen(disco: Disco):
    """Abre el disco SOLO para lectura."""
    try:
        return open(_ruta_dispositivo(disco), "rb", buffering=0)
    except PermissionError as e:
        raise PermissionError(
            "No hay permiso para leer el disco. Cierra el programa y ábrelo con "
            "clic derecho → «Ejecutar como administrador»."
        ) from e
    except OSError as e:
        raise OSError(
            f"No se pudo abrir el disco {disco.numero} ({disco.nombre}). "
            "Comprueba que la tarjeta sigue conectada."
        ) from e


def _leer(src, pos: int, n: int) -> bytes:
    src.seek(pos)
    datos = src.read(n)
    if datos is None or len(datos) != n:
        raise OSError(f"lectura corta ({0 if datos is None else len(datos)} de {n})")
    return datos


def _ausente(e: OSError) -> bool:
    return getattr(e, "winerror", None) in _WINERROR_AUSENTE


def _tramos(sectores: list[int]) -> list[str]:
    """Sectores en orden -> lineas "a" o "a-b" (un tramo por linea)."""
    lineas: list[str] = []
    ini = fin = None
    for x in sectores:
        if fin is not None and x == fin + 1:
            fin = x
            continue
        if ini is not None:
            lineas.append(str(ini) if ini == fin else f"{ini}-{fin}")
        ini = fin = x
    if ini is not None:
        lineas.append(str(ini) if ini == fin else f"{ini}-{fin}")
    return lineas


def _tam(n: int) -> str:
    """Tamano en palabras llanas."""
    if n < 1024:
        return f"{n} bytes"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


# --------------------------------------------------------------------------
# Lector: la costura por la que pasa TODA lectura del origen
# --------------------------------------------------------------------------
#
# Cualquier objeto con estos tres metodos sirve como `lector` de crear_imagen:
#   leer(pos, n) -> bytes   exactamente n bytes, o lanza OSError (sector ilegible),
#                           LecturaLenta (tardo demasiado) o TarjetaDesconectada
#   reabrir() -> None       cierra y vuelve a abrir el origen (solo lectura);
#                           lanza OSError si ya no esta
#   cerrar() -> None

def _cancelar_lectura(f) -> bool:
    """Pide a Windows que suelte la lectura que otro hilo tiene bloqueada en `f`."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        import msvcrt
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.CancelIoEx.restype = ctypes.c_int
        return bool(k32.CancelIoEx(ctypes.c_void_p(msvcrt.get_osfhandle(f.fileno())), None))
    except Exception:
        return False


class _Trabajador:
    """Hilo que hace las lecturas de un manejador, para poder ponerles limite de tiempo."""

    def __init__(self, f) -> None:
        self.f = f
        self.pedidos: queue.SimpleQueue = queue.SimpleQueue()
        self.respuestas: queue.SimpleQueue = queue.SimpleQueue()
        threading.Thread(target=self._bucle, name="lector-disco", daemon=True).start()

    def _bucle(self) -> None:
        while True:
            pedido = self.pedidos.get()
            if pedido is None:
                break
            try:
                r = (True, _leer(self.f, *pedido))
            except BaseException as e:      # se entrega al hilo que pidio la lectura
                r = (False, e)
            self.respuestas.put(r)
        try:
            self.f.close()
        except OSError:
            pass

    def soltar(self) -> None:
        """Termina el hilo y cierra el manejador (cuando acabe lo que este haciendo)."""
        self.pedidos.put(None)


class _LectorDisco:
    """Lector real: `_abrir_origen(disco)` (solo lectura) con limite de tiempo por lectura.

    Una lectura bloqueada no se puede interrumpir desde Python, asi que se hace en
    otro hilo. Si pasa del limite se pide a Windows que la cancele (CancelIoEx); si
    aun asi no vuelve, ese manejador se da por perdido y la siguiente lectura abre
    uno nuevo. En los dos casos la lectura cuenta como fallida (LecturaLenta)."""

    def __init__(self, disco: Disco, limite_s: float | None = _LIMITE_LECTURA_S) -> None:
        self._disco = disco
        self._limite = limite_s if limite_s and limite_s > 0 else None
        self._t: _Trabajador | None = _Trabajador(_abrir_origen(disco))

    def leer(self, pos: int, n: int) -> bytes:
        if self._t is None:
            self._t = _Trabajador(_abrir_origen(self._disco))
        t = self._t
        t.pedidos.put((pos, n))
        try:
            bien, valor = t.respuestas.get(timeout=self._limite)
        except queue.Empty:
            _cancelar_lectura(t.f)
            try:
                bien, valor = t.respuestas.get(timeout=_GRACIA_CANCELAR_S)
            except queue.Empty:
                t.soltar()                  # sigue atascado: se abandona ese manejador
                self._t = None
                raise LecturaLenta(f"la lectura en {pos} no terminó en {self._limite:g} s") from None
            if not bien:
                raise LecturaLenta(f"la lectura en {pos} tardó más de {self._limite:g} s") from valor
        if bien:
            return valor
        raise valor

    def reabrir(self) -> None:
        nuevo = _abrir_origen(self._disco)      # solo lectura, como siempre
        if self._t is not None:
            self._t.soltar()
        self._t = _Trabajador(nuevo)

    def cerrar(self) -> None:
        if self._t is not None:
            self._t.soltar()
            self._t = None


# --------------------------------------------------------------------------
# Mapa de la copia (formato de GNU ddrescue)
# --------------------------------------------------------------------------

class _Mapa:
    """Estado de cada trozo del disco: zonas contiguas, sin solaparse, que cubren [0, total)."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.ini = [0]
        self.est = [SIN_INTENTAR]
        self.cuenta = dict.fromkeys(_ESTADOS, 0)
        self.cuenta[SIN_INTENTAR] = total

    def _fin(self, k: int) -> int:
        return self.ini[k + 1] if k + 1 < len(self.ini) else self.total

    def estado(self, pos: int) -> str:
        return self.est[bisect_right(self.ini, pos) - 1]

    def trozos(self, a: int, b: int) -> list[tuple[int, int, str]]:
        """Los tramos (x, y, estado) que cubren [a, b)."""
        r = []
        k = bisect_right(self.ini, a) - 1
        while k < len(self.ini) and self.ini[k] < b:
            r.append((max(self.ini[k], a), min(self._fin(k), b), self.est[k]))
            k += 1
        return r

    def zonas(self, estado: str | None = None) -> list[tuple[int, int]]:
        """Tramos [a, b) en ese estado (foto fija: se puede marcar mientras se recorre)."""
        return [(self.ini[k], self._fin(k)) for k in range(len(self.ini))
                if estado is None or self.est[k] == estado]

    def marcar(self, a: int, b: int, e: str) -> None:
        if b <= a:
            return
        ini, est = self.ini, self.est
        i = bisect_right(ini, a) - 1
        j = bisect_right(ini, b - 1) - 1
        if i == j and est[i] == e:
            return
        for k in range(i, j + 1):
            self.cuenta[est[k]] -= min(self._fin(k), b) - max(ini[k], a)
        self.cuenta[e] += b - a
        fin_j = self._fin(j)
        n_ini, n_est = [], []
        if ini[i] < a:
            n_ini.append(ini[i])
            n_est.append(est[i])
        n_ini.append(a)
        n_est.append(e)
        if b < fin_j:
            n_ini.append(b)
            n_est.append(est[j])
        ini[i:j + 1] = n_ini
        est[i:j + 1] = n_est
        k = max(i - 1, 0)
        tope = min(i + len(n_ini), len(ini) - 1)
        while k < tope:                         # fundir vecinos con el mismo estado
            if est[k] == est[k + 1]:
                del ini[k + 1], est[k + 1]
                tope -= 1
            else:
                k += 1

    def texto(self, pos: int, estado: str, pasada: int, comentario: str = "") -> str:
        lineas = ["# Mapfile. Created by QuickRevive (formato de GNU ddrescue)"]
        if comentario:
            lineas.append(f"# {comentario}")
        lineas.append("# current_pos  current_status  current_pass")
        lineas.append(f"0x{pos:08X}     {estado}               {max(1, pasada)}")
        lineas.append("#      pos        size  status")
        for k in range(len(self.ini)):
            lineas.append(f"0x{self.ini[k]:08X}  0x{self._fin(k) - self.ini[k]:08X}  {self.est[k]}")
        return "\n".join(lineas) + "\n"

    def guardar(self, ruta: Path, pos: int, estado: str, pasada: int, comentario: str = "") -> None:
        """Escribe el mapa de forma atomica: archivo temporal completo y luego se pone en su sitio.
        Si algo falla a medias, el mapa anterior sigue intacto."""
        tmp = ruta.with_name(ruta.name + ".tmp")
        with open(tmp, "w", encoding="ascii", errors="replace", newline="\n") as f:
            f.write(self.texto(pos, estado, pasada, comentario))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, ruta)

    @classmethod
    def cargar(cls, ruta: Path) -> tuple["_Mapa", str]:
        """(mapa, estado general). Lanza ValueError si el archivo no es un mapa coherente."""
        zonas: list[tuple[int, int, str]] = []
        general = None
        with open(ruta, "r", encoding="ascii", errors="replace") as f:
            for linea in f:
                linea = linea.split("#", 1)[0].strip()
                if not linea:
                    continue
                campos = linea.split()
                if general is None:
                    if len(campos) < 2 or len(campos[1]) != 1:
                        raise ValueError("línea de estado del mapa no válida")
                    int(campos[0], 0)
                    general = campos[1]
                    continue
                if len(campos) != 3 or campos[2] not in _ESTADOS:
                    raise ValueError(f"línea del mapa no válida: {linea!r}")
                zonas.append((int(campos[0], 0), int(campos[1], 0), campos[2]))
        if general is None or not zonas:
            raise ValueError("el mapa está vacío")
        pos = 0
        for a, tam, _e in zonas:
            if a != pos or tam <= 0:
                raise ValueError("los trozos del mapa no son contiguos")
            pos += tam
        mapa = cls(pos)
        for a, tam, e in zonas:
            mapa.marcar(a, a + tam, e)
        return mapa, general


def _ruta_mapa(salida: Path) -> Path:
    return salida.with_name(salida.name + ".map")


def leer_mapa(ruta: Path) -> dict:
    """Lee un mapa de copia (el nuestro o uno de ddrescue).

    Devuelve {"total": bytes del disco, "estado": caracter de estado general ("+" = terminada),
    "zonas": [(inicio, tamano, estado), ...]}. Lanza ValueError u OSError si no se puede leer."""
    mapa, general = _Mapa.cargar(Path(ruta))
    return {"total": mapa.total, "estado": general,
            "zonas": [(a, b - a, mapa.estado(a)) for a, b in mapa.zonas()]}


def copia_pendiente(salida: Path, tam_disco: int | None = None) -> dict | None:
    """¿Hay en `salida` una copia a medias que crear_imagen puede continuar?

    Devuelve None si no la hay (no existe, ya termino, el mapa no se entiende o es de un disco
    de otro tamano). Si la hay: {"mapa": Path, "bytes": int, "bytes_rescatados": int,
    "bytes_pendientes": int}."""
    salida = Path(salida)
    ruta = _ruta_mapa(salida)
    try:
        if not salida.is_file() or not ruta.is_file():
            return None
        mapa, general = _Mapa.cargar(ruta)
        if general == HECHO or salida.stat().st_size > mapa.total:
            return None
    except (OSError, ValueError):
        return None
    if tam_disco is not None and mapa.total != tam_disco:
        return None
    hecho = mapa.cuenta[HECHO]
    return {"mapa": ruta, "bytes": mapa.total, "bytes_rescatados": hecho,
            "bytes_pendientes": mapa.total - hecho}


def misma_tarjeta(disco: Disco, salida: Path, *, lector=None, muestras: int = 16) -> bool:
    """¿La copia a medias de `salida` es de ESTA tarjeta? Compara con el disco unos cuantos
    sectores que el mapa da por copiados (el primero, donde va el arranque, y otros repartidos).

    El mapa solo guarda el tamaño; dos tarjetas del mismo modelo miden lo mismo, y continuar la
    copia de una con la otra las mezclaria sin que nadie lo notara. False si algo no coincide o
    si no se pudo comparar nada. Solo lee: ni el disco ni la copia se tocan."""
    salida = Path(salida)
    if copia_pendiente(salida, disco.tam) is None:
        return False
    try:
        mapa, _general = _Mapa.cargar(_ruta_mapa(salida))
    except (OSError, ValueError):
        return False
    hechas = [(a, b) for a, b in mapa.zonas(HECHO) if b - a >= SECTOR]
    if not hechas:
        return False
    puntos = []
    for i in range(muestras):
        a, b = hechas[i * len(hechas) // muestras]
        a = (a + SECTOR - 1) // SECTOR * SECTOR
        n = (b - a) // SECTOR
        if n <= 0:
            continue
        puntos.append(a)
        puntos.append(a + (n // 2) * SECTOR)
    puntos = sorted(set(puntos))
    propio = lector is None
    try:
        if propio:
            lector = _LectorDisco(disco, _LIMITE_LECTURA_S)
    except OSError:
        return False
    comparados = distintos_de_cero = 0
    try:
        with open(salida, "rb") as f:
            for pos in puntos:
                try:
                    del_disco = lector.leer(pos, SECTOR)
                except OSError:
                    continue                    # ese sector se resiste ahora: no dice nada
                f.seek(pos)
                if f.read(SECTOR) != del_disco:
                    return False
                comparados += 1
                distintos_de_cero += any(del_disco)
    except OSError:
        return False
    finally:
        if propio:
            try:
                lector.cerrar()
            except OSError:
                pass
    # sectores vacios iguales no prueban nada: hace falta al menos uno con contenido
    return comparados > 0 and distintos_de_cero > 0


def _marcar_dispersa(f) -> None:
    """Pide a Windows que la imagen sea un archivo disperso: asi escribir cerca del final
    (pasada hacia atras) no obliga a rellenar antes con ceros todo lo anterior. Si el
    sistema de archivos de destino no lo admite, no pasa nada."""
    if os.name != "nt":
        return
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                        ctypes.c_void_p]
        k32.DeviceIoControl.restype = wintypes.BOOL
        n = wintypes.DWORD(0)
        k32.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), 0x900C4, None, 0, None, 0,   # FSCTL_SET_SPARSE
                            ctypes.byref(n), None)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Copia por fases
# --------------------------------------------------------------------------

_FASES = {
    SIN_INTENTAR: (1, "lectura rápida"),
    SIN_RECORTAR: (2, "bordes de las zonas dañadas"),
    SIN_RASPAR: (3, "zonas dañadas, trozo a trozo"),
    MALO: (4, "último intento con lo que no se dejó leer"),
}


class _Copia:
    """Una ejecucion de la copia por fases sobre un mapa (nuevo o reanudado)."""

    def __init__(self, lector, dst, mapa: _Mapa, ruta_mapa: Path, cancel: Cancelador,
                 progreso: ProgresoCb, reintentos: int, comentario: str, reanudada: bool) -> None:
        self.lector, self.dst, self.mapa, self.ruta_mapa = lector, dst, mapa, ruta_mapa
        self.cancel, self.progreso, self.reintentos = cancel, progreso, reintentos
        self.comentario, self.reanudada = comentario, reanudada
        self.total = mapa.total
        self.fase, self.pasada, self.pos = SIN_INTENTAR, 1, 0
        self.fallos = 0                      # lecturas fallidas seguidas
        self.buena: int | None = None        # ultima posicion que se leyo bien
        # marcas de "fallo" hechas desde la ultima lectura buena: (a, b, estado anterior). Si resulta
        # que la tarjeta se habia desconectado, esos fallos no dicen nada del disco y se deshacen.
        self.dudosas: list[tuple[int, int, str]] = []
        self.t0 = time.monotonic()
        self.hecho0 = mapa.cuenta[HECHO]
        self.ultimo_aviso = 0.0
        self.ultimo_guardado = self.t0
        # para repartir la barra segun el TIEMPO que falta (ver fraccion)
        self.bytes_copia = 0                 # bytes intentados en la lectura rapida
        self.lecturas_copia = 0
        self.dur_copia: float | None = None  # lo que duro la lectura rapida (None = sigue en ella)
        self.t_sectores: float | None = None # cuando empezo el repaso sector a sector
        self.n_sectores = 0                  # lecturas de un sector hechas en el repaso
        self.por_reintentar = 0              # sectores que quedan en el ultimo intento
        self.f_max = 0.0

    # ---- lectura -----------------------------------------------------------

    def _probar(self, pos: int) -> bool:
        try:
            n = min(SECTOR, self.total - pos)
            return len(self.lector.leer(pos, n)) == n
        except TarjetaDesconectada:
            return False
        except OSError:
            return False

    def _sigue_ahi(self) -> bool:
        """¿El dispositivo responde? Relee un punto que antes se leyo bien (o, si aun no hay
        ninguno, varios puntos repartidos por el disco) y, si falla, lo reabre y repite."""
        if self.buena is not None:
            puntos = [self.buena]
        else:
            puntos = sorted({(self.total * i // 8) // SECTOR * SECTOR for i in range(8)})
        for vuelta in (0, 1):
            for p in puntos:
                if self._probar(p):
                    self.buena = p
                    return True
            if vuelta == 0:
                try:
                    self.lector.reabrir()
                except OSError:
                    return False
        return False

    def falla(self, a: int, b: int, e: str) -> None:
        """Marca [a, b) con un estado de fallo, recordando lo que habia por si hay que deshacerlo."""
        if b <= a:
            return
        self.dudosas.extend(self.mapa.trozos(a, b))
        self.mapa.marcar(a, b, e)

    def _desconectada(self, causa: BaseException):
        for a, b, e in reversed(self.dudosas):      # fallos por desconexion, no por sectores malos
            self.mapa.marcar(a, b, e)
        self.dudosas.clear()
        self.fallos = 0
        queda = self.reanudada or self.mapa.cuenta[HECHO] > 0
        return TarjetaDesconectada(_TEXTO_DESCONECTADA if queda else _TEXTO_NO_RESPONDE)

    def intenta(self, pos: int, n: int) -> bool:
        """Lee [pos, pos+n) y lo escribe en la imagen. False si no se pudo leer."""
        self.cancel.comprobar()
        self.pos = pos
        if self.fase == SIN_INTENTAR:
            self.bytes_copia += n
            self.lecturas_copia += 1
        else:
            self.n_sectores += 1
        try:
            datos = self.lector.leer(pos, n)
            if datos is None or len(datos) != n:
                raise OSError("lectura corta")
        except TarjetaDesconectada:
            raise
        except OSError as e:
            self.fallos += 1
            toca = (self.fallos == _BLOQUES_MUERTOS or
                    (self.fallos > _BLOQUES_MUERTOS and
                     (self.fallos - _BLOQUES_MUERTOS) % _FALLOS_PARA_SONDEAR == 0))
            if (_ausente(e) or toca) and not self._sigue_ahi():
                raise self._desconectada(e) from e
            return False
        self.dst.seek(pos)
        self.dst.write(datos)
        self.buena = pos // SECTOR * SECTOR
        self.fallos = 0
        self.dudosas.clear()
        return True

    # ---- avisos y mapa -----------------------------------------------------

    def guardar_mapa(self, terminado: bool = False) -> None:
        self.dst.flush()
        try:
            os.fsync(self.dst.fileno())     # lo que el mapa da por copiado tiene que estar en el disco
        except (OSError, ValueError, AttributeError):
            pass
        self.mapa.guardar(self.ruta_mapa, self.total if terminado else self.pos,
                          HECHO if terminado else self.fase, self.pasada, self.comentario)

    def texto(self, terminado: bool = False) -> str:
        c = self.mapa.cuenta
        if terminado:
            t = "Copiando… terminado"
        else:
            paso, nombre = _FASES[self.fase]
            t = f"Copiando… paso {paso} de 4 ({nombre})"
        seg = max(time.monotonic() - self.t0, 1e-6)
        t += f": {c[HECHO] / 1e6:,.0f} de {self.total / 1e6:,.0f} MB rescatados"
        if not terminado:
            t += f" ({(c[HECHO] - self.hecho0) / 1e6 / seg:.1f} MB/s)"
        malo = c[MALO] if not terminado else self.total - c[HECHO]
        if malo:
            t += f", {_tam(malo)} ilegibles"
        dudoso = c[SIN_RECORTAR] + c[SIN_RASPAR]
        if dudoso and not terminado:
            t += f", {_tam(dudoso)} por repasar"
        return t

    def _sectores_por_repasar(self) -> int:
        """Lecturas de un sector que, mas o menos, quedan por hacer en los pasos 2 a 4."""
        m = self.mapa
        if self.fase == MALO:
            return self.por_reintentar
        n = 0
        for estado in (SIN_RECORTAR, SIN_RASPAR):
            for a, b in m.zonas(estado):
                if self.fase == SIN_RASPAR and estado == SIN_RASPAR:
                    if b <= self.pos:
                        continue                # zona muerta que ya se dejo atras
                    a = max(a, self.pos)
                # en una zona grande no se insiste sector a sector: se toman muestras
                n += min((b - a + SECTOR - 1) // SECTOR, _TOPE_SECTORES_ZONA)
        if self.reintentos > 0:
            n += self.reintentos * sum(min((b - a + SECTOR - 1) // SECTOR, _SECTORES_MUERTOS)
                                       for a, b in m.zonas(MALO))
        return n

    def fraccion(self) -> float:
        """Avance (0..1) medido en TIEMPO, no en bytes: lo que se lleva trabajando entre lo que
        se calcula que durara todo. Repasar una zona dañada sector a sector cuesta muchisimo mas
        por byte que la lectura rapida; si la barra contara bytes, llegaria casi al final en el
        paso 1 y luego se quedaria parada. Nunca retrocede: si aparece trabajo nuevo (una zona
        dañada), se queda quieta hasta que el calculo la alcanza."""
        ahora = time.monotonic()
        c = self.mapa.cuenta
        llevamos = ahora - self.t0
        dur = llevamos if self.dur_copia is None else self.dur_copia
        ritmo = self.bytes_copia / dur if self.bytes_copia and dur > 0 else None     # bytes por segundo
        if ritmo is None and self.fase == SIN_INTENTAR:
            return self.f_max
        if self.t_sectores is not None and self.n_sectores >= 8:
            t_sector = (ahora - self.t_sectores) / self.n_sectores
        elif self.lecturas_copia and dur > 0:
            # aun sin medir. En una zona dañada cada lectura cuesta bastante mas que una normal
            # (el lector reintenta por su cuenta), asi que se calcula por lo alto: es preferible
            # que la barra espere a que luego tenga que quedarse parada casi al final
            t_sector = _LENTITUD_ZONA_DANADA * dur / self.lecturas_copia
        else:
            t_sector = 0.05
        falta = self._sectores_por_repasar() * t_sector
        if ritmo:
            falta += c[SIN_INTENTAR] / ritmo
            llevamos += self.hecho0 / ritmo             # copia reanudada: lo de antes tambien cuenta
        if llevamos + falta > 0:
            self.f_max = max(self.f_max, min(llevamos / (llevamos + falta), 0.999))
        return self.f_max

    def tic(self) -> None:
        ahora = time.monotonic()
        if ahora - self.ultimo_aviso >= 0.2:
            self.ultimo_aviso = ahora
            self.progreso(self.fraccion(), self.texto())
        if ahora - self.ultimo_guardado >= _GUARDAR_MAPA_CADA_S:
            self.ultimo_guardado = ahora
            try:
                self.guardar_mapa()
            except OSError:
                pass                        # el mapa anterior sigue valiendo; se reintenta luego

    # ---- fase 1: copia -----------------------------------------------------

    def _pasada_con_saltos(self, adelante: bool) -> None:
        m = self.mapa
        salto_ini = max(BLOQUE_COPIA, self.total // 32768 // BLOQUE_COPIA * BLOQUE_COPIA)
        salto_max = max(salto_ini, self.total // 100 // BLOQUE_COPIA * BLOQUE_COPIA)
        salto = salto_ini
        zonas = m.zonas(SIN_INTENTAR)
        for a, b in (zonas if adelante else reversed(zonas)):
            pos = a if adelante else b
            while a <= pos <= b and (pos < b if adelante else pos > a):
                if adelante:
                    ini, fin = pos, min(b, (pos // BLOQUE_COPIA + 1) * BLOQUE_COPIA)
                else:
                    ini, fin = max(a, (pos - 1) // BLOQUE_COPIA * BLOQUE_COPIA), pos
                if self.intenta(ini, fin - ini):
                    m.marcar(ini, fin, HECHO)
                    avance, salto = fin - ini, salto_ini
                else:
                    self.falla(ini, fin, SIN_RECORTAR)
                    avance, salto = fin - ini + salto, min(salto * 2, salto_max)
                pos = pos + avance if adelante else pos - avance
                self.tic()

    def _barrido(self) -> None:
        """Lo que las pasadas con saltos dejaron sin intentar, ya sin saltar nada. Si los fallos
        se encadenan el bloque crece (hasta 1 MB) para no martillear una zona muerta."""
        m = self.mapa
        tam = BLOQUE_COPIA
        for a, b in m.zonas(SIN_INTENTAR):
            pos = a
            while pos < b:
                fin = min(b, (pos // tam + 1) * tam)
                if self.intenta(pos, fin - pos):
                    m.marcar(pos, fin, HECHO)
                    tam = BLOQUE_COPIA
                else:
                    self.falla(pos, fin, SIN_RECORTAR)
                    tam = min(tam * 2, _BLOQUE_MAX)
                pos = fin
                self.tic()

    # ---- fase 2: recorte ---------------------------------------------------

    def _recorte(self) -> None:
        m = self.mapa
        for a, b in m.zonas(SIN_RECORTAR):
            pos = a
            while pos < b:                              # desde el borde delantero
                fin = min(b, pos + SECTOR)
                bien = self.intenta(pos, fin - pos)
                if bien:
                    m.marcar(pos, fin, HECHO)
                else:
                    self.falla(pos, fin, MALO)
                pos = fin
                self.tic()
                if not bien:
                    break
            tope = b
            while tope > pos:                           # desde el borde trasero
                ini = max(pos, (tope - 1) // SECTOR * SECTOR)
                bien = self.intenta(ini, tope - ini)
                if bien:
                    m.marcar(ini, tope, HECHO)
                else:
                    self.falla(ini, tope, MALO)
                tope = ini
                self.tic()
                if not bien:
                    break
            self.falla(pos, tope, SIN_RASPAR)           # lo de en medio

    # ---- fase 3: raspado ---------------------------------------------------

    def _raspado(self) -> None:
        """Sector a sector. Tras muchos sectores malos seguidos deja de insistir uno a uno: toma
        muestras (principio, medio y final) de trozos cada vez mayores y, si ninguna se lee, deja
        el trozo como 'sin raspar' en el mapa (se cuenta como ilegible, sin fingir que se probo)."""
        m = self.mapa
        for a, b in m.zonas(SIN_RASPAR):
            pos, seguidos, trozo = a, 0, BLOQUE_COPIA
            while pos < b:
                if seguidos < _SECTORES_MUERTOS:
                    fin = min(b, pos + SECTOR)
                    if m.estado(pos) == SIN_RASPAR:
                        if self.intenta(pos, fin - pos):
                            m.marcar(pos, fin, HECHO)
                            seguidos = 0
                        else:
                            self.falla(pos, fin, MALO)
                            seguidos += 1
                        self.tic()
                    pos = fin
                    continue
                fin = min(b, pos + trozo)
                vivo = False
                for s in sorted({pos, (pos + (fin - pos) // 2) // SECTOR * SECTOR,
                                 (fin - 1) // SECTOR * SECTOR}):
                    if s < pos:
                        continue
                    bien = self.intenta(s, min(SECTOR, fin - s))
                    if bien:
                        m.marcar(s, min(s + SECTOR, fin), HECHO)
                    else:
                        self.falla(s, min(s + SECTOR, fin), MALO)
                    self.tic()
                    if bien:
                        vivo = True
                        break
                if vivo:
                    seguidos, trozo = 0, BLOQUE_COPIA   # hay vida: otra vez sector a sector desde pos
                else:
                    pos, trozo = fin, min(trozo * 2, _BLOQUE_MAX)

    # ---- fase 4: reintentos ------------------------------------------------

    def _reintentar(self, adelante: bool) -> None:
        m = self.mapa
        zonas = m.zonas(MALO)
        tope = [min((b - a + SECTOR - 1) // SECTOR, _SECTORES_MUERTOS) for a, b in zonas]
        if not adelante:
            tope.reverse()
        pasadas_despues = max(0, self.reintentos - self.pasada)
        for i, (a, b) in enumerate(zonas if adelante else reversed(zonas)):
            sectores = list(range(a, b, SECTOR))
            seguidos = 0
            for k, s in enumerate(sectores if adelante else reversed(sectores)):
                self.por_reintentar = (max(tope[i] - k, 1) + sum(tope[i + 1:])
                                       + pasadas_despues * sum(tope))
                fin = min(b, s + SECTOR)
                if self.intenta(s, fin - s):
                    m.marcar(s, fin, HECHO)
                    seguidos = 0
                else:
                    seguidos += 1
                self.tic()
                if seguidos >= _SECTORES_MUERTOS:
                    break                               # zona muerta: no se insiste mas en ella
        self.por_reintentar = 0

    def ejecutar(self) -> None:
        self.fase = SIN_INTENTAR
        self.pasada = 1
        self._pasada_con_saltos(adelante=True)
        self.pasada = 2
        self._pasada_con_saltos(adelante=False)
        self.pasada = 3
        self._barrido()
        self.dur_copia = time.monotonic() - self.t0
        self.t_sectores = time.monotonic()
        self.fase, self.pasada = SIN_RECORTAR, 1
        self._recorte()
        self.fase = SIN_RASPAR
        self._raspado()
        self.fase = MALO
        self.por_reintentar = self.reintentos * sum(
            min((b - a + SECTOR - 1) // SECTOR, _SECTORES_MUERTOS) for a, b in self.mapa.zonas(MALO))
        for k in range(max(0, self.reintentos)):
            if not self.mapa.cuenta[MALO]:
                break
            self.pasada = k + 1
            self._reintentar(adelante=(k % 2 == 0))
        # si la copia acaba en plena racha de fallos, puede que no sean sectores malos sino que la
        # tarjeta se fue justo al final: se comprueba antes de dar la copia por terminada
        if self.fallos and not self._sigue_ahi():
            raise self._desconectada(OSError("sin respuesta al terminar"))


def crear_imagen(disco: Disco, salida: Path, progreso: ProgresoCb = sin_progreso,
                 cancel: Cancelador | None = None, *, lector=None, reanudar: bool = True,
                 reintentos: int | None = None, limite_lectura_s: float | None = None,
                 conservar_al_cancelar: bool = False) -> dict:
    """Copia el disco entero a `salida`, por fases (ver la cabecera del modulo).

    Devuelve {"bytes": int, "sectores_malos": list[int], "segundos": float,
    "bytes_ilegibles": int} y ademas "bytes_rescatados", "mapa" (ruta del mapa) y
    "reanudada" (True si continuo una copia anterior). Lo ilegible queda en ceros y
    se anota en `salida`.log (un sector o un tramo "a-b" por linea).

    `salida`.map guarda el estado de la copia (formato de ddrescue). Si `salida` y
    su mapa existen, el mapa no esta terminado y es de un disco del mismo tamano, la
    copia CONTINUA (salvo `reanudar=False`); en cualquier otro caso un `salida` que
    ya existe no se toca (FileExistsError).

    Si la tarjeta deja de responder se lanza TarjetaDesconectada (un OSError) y la
    imagen a medias queda guardada con su mapa para continuar despues (si no se
    habia leido nada, no se deja nada). Si se cancela, la copia a medias se borra,
    salvo que `conservar_al_cancelar=True` o que fuera una copia reanudada (lo ya
    rescatado en ejecuciones anteriores nunca se borra).

    `lector`: objeto con leer(pos, n) / reabrir() / cerrar() que sustituye al disco
    real (pruebas). `reintentos`: pasadas finales sobre los sectores malos.
    `limite_lectura_s`: segundos que se espera a una lectura antes de abandonarla.
    """
    salida = Path(salida)
    cancel = cancel or Cancelador()
    if disco.sistema:
        raise ValueError("Ese es el disco donde está Windows; no se puede copiar desde aquí.")
    if disco.tam <= 0:
        # OSError (no ValueError): es un problema del aparato y el texto ya esta en lenguaje llano
        raise OSError("Windows dice que ese disco o tarjeta tiene tamaño cero, así que no hay nada "
                      "que copiar. Desconéctalo, vuelve a conectarlo y pulsa Actualizar.")
    total = disco.tam
    ruta_mapa = _ruta_mapa(salida)
    mapa: _Mapa | None = None
    if salida.exists():
        if reanudar and copia_pendiente(salida, total) is not None:
            mapa, _general = _Mapa.cargar(ruta_mapa)
        elif reanudar and copia_pendiente(salida) is not None:
            raise FileExistsError("Ya hay una copia a medias con ese nombre, pero es de una tarjeta de otro "
                                  f"tamaño; no se va a tocar: {salida}")
        else:
            raise FileExistsError(f"Ya existe un archivo con ese nombre y no se va a sobrescribir: {salida}")
    reanudada = mapa is not None
    # realpath (como seguridad.py): una unidad de «subst», un enlace o una unión que lleven a la
    # tarjeta cuentan como la tarjeta
    unidad = os.path.splitdrive(os.path.realpath(salida))[0].upper()
    if unidad and unidad in {x.upper() for x in disco.letras}:
        raise ValueError("La copia no se puede guardar en el mismo disco que se quiere rescatar. "
                         "Elige una carpeta de otro disco.")
    salida.parent.mkdir(parents=True, exist_ok=True)
    if reintentos is None:
        reintentos = _REINTENTOS
    if limite_lectura_s is None:
        limite_lectura_s = _LIMITE_LECTURA_S

    t0 = time.monotonic()
    if lector is None:
        lector = _LectorDisco(disco, limite_lectura_s)     # abre el disco SOLO para lectura
    try:
        if mapa is None:
            if ruta_mapa.exists():
                # un mapa suelto de otra copia: se aparta, no se pisa
                os.rename(ruta_mapa, ruta_unica(salida.parent, ruta_mapa.name + ".anterior"))
            mapa = _Mapa(total)
            dst = open(salida, "xb")                        # 'x': nunca sobrescribe
        else:
            dst = open(salida, "r+b")                       # nuestra propia copia a medias
    except BaseException:
        lector.cerrar()
        raise
    _marcar_dispersa(dst)

    comentario = f"QuickRevive: origen={_ruta_dispositivo(disco)} bytes={total}"
    copia = _Copia(lector, dst, mapa, ruta_mapa, cancel, progreso, reintentos, comentario, reanudada)
    completa = False
    conservar = reanudada
    try:
        with dst:
            try:
                copia.ejecutar()
                dst.flush()
                if dst.seek(0, os.SEEK_END) < total:
                    dst.truncate(total)                     # el final ilegible queda en ceros
                completa = True
            except TarjetaDesconectada as e:
                conservar = reanudada or mapa.cuenta[HECHO] > 0
                if conservar:
                    e.imagen, e.mapa = salida, ruta_mapa
                raise
            except Cancelado:
                conservar = reanudada or conservar_al_cancelar
                raise
            finally:
                if completa or conservar:
                    try:
                        copia.guardar_mapa(terminado=completa)
                    except OSError:
                        pass
    finally:
        try:
            lector.cerrar()
        except OSError:
            pass
        if not completa and not conservar:
            # cancelado o error en una copia nueva: no dejar una imagen a medias que parezca buena
            for ruta in (salida, ruta_mapa, ruta_mapa.with_name(ruta_mapa.name + ".tmp")):
                try:
                    ruta.unlink()
                except OSError:
                    pass
    progreso(1.0, copia.texto(terminado=True))
    malos: list[int] = []
    for a, b in mapa.zonas():
        if mapa.estado(a) != HECHO:
            malos.extend(range(a // SECTOR, (b + SECTOR - 1) // SECTOR))
    segundos = time.monotonic() - t0
    try:
        # el registro de ESTA imagen tiene que llamarse <imagen>.log (es el que busca la
        # recuperacion). Si queda uno de una copia anterior con el mismo nombre, se aparta.
        registro = salida.with_name(salida.name + ".log")
        if registro.exists():
            os.rename(registro, ruta_unica(salida.parent, registro.name + ".anterior"))
        with open(registro, "x", encoding="utf-8") as log:
            log.write(f"origen={_ruta_dispositivo(disco)} bytes={total} sectores_malos={len(malos)}\n")
            log.write("\n".join(_tramos(malos)))
    except OSError:
        pass
    return {"bytes": total, "sectores_malos": malos, "segundos": segundos,
            "bytes_ilegibles": total - mapa.cuenta[HECHO], "bytes_rescatados": mapa.cuenta[HECHO],
            "mapa": ruta_mapa, "reanudada": reanudada}


__all__ = ["listar_discos", "crear_imagen", "copia_pendiente", "misma_tarjeta", "leer_mapa", "Cancelado",
           "TarjetaDesconectada", "LecturaLenta"]
