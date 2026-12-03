"""Ayudas pequenas de la aplicacion, sin ventanas (las usa la interfaz web)."""
from __future__ import annotations

import errno
import os
import re
import shutil
from pathlib import Path
from typing import Iterable, Iterator, Optional


from recuperador.core import diagnostico as _diagnostico   # modulo ligero: solo tablas de tipos
from recuperador.core.tipos import FALLO, OK, PARCIAL, Cancelador, ResultadoArchivo

# Lo que el motor reconoce como foto o video sale de SUS tablas (para que un tipo
# nuevo, como AVIF, no se quede fuera del filtro «Fotos» sin que nadie lo note);
# a eso se suman extensiones que solo sirven para clasificar archivos sueltos.
TIPOS_FOTO = set(_diagnostico.FIRMAS_FOTO) | {
    "JPEG", "TIF", "HEIF", "RAF", "ORF", "RW2", "PEF", "SRW", "RAW",
}
TIPOS_VIDEO = set(_diagnostico.FIRMAS_VIDEO) | {
    "M4V", "M2TS", "MPG", "MPEG", "WMV", "FLV", "VOB",
}

TIPOS_SONIDO = set(_diagnostico.FIRMAS_SONIDO) | {"MP3", "AAC", "OGG", "FLAC", "WMA"}

# Listas del contrato (docs/DISENO.md). Se copian aqui para poder llenar los
# selectores sin cargar los motores al abrir la ventana.
FORMATOS_IMAGEN = ["JPG", "PNG", "TIFF", "WEBP", "BMP"]
FORMATOS_VIDEO = ["MP4", "MKV", "AVI", "MOV"]


def clase_de(tipo: str) -> str:
    """'foto', 'video' u 'otro' segun el tipo (extension en mayusculas)."""
    t = (tipo or "").upper().lstrip(".")
    if t in TIPOS_FOTO:
        return "foto"
    if t in TIPOS_VIDEO:
        return "video"
    return "otro"


def clase_de_ruta(ruta: Path) -> str:
    return clase_de(Path(ruta).suffix)


def tipo_llano(tipo: str) -> str:
    """Lo que ve la persona en la columna «Tipo»: Foto, Video o Sonido. Lo que no es
    ninguna de las tres cosas se deja como esta (la extension), y lo desconocido es «?»."""
    t = (tipo or "").upper().lstrip(".")
    if t in TIPOS_FOTO:
        return "Foto"
    if t in TIPOS_VIDEO:
        return "Video"
    if t in TIPOS_SONIDO:
        return "Sonido"
    return "?" if t in ("", "?", "DESCONOCIDO") else t


def tipo_con_extension(tipo: str) -> str:
    """«Foto (JPG)»: la clase y, entre parentesis, el formato. Para el texto de ayuda."""
    llano = tipo_llano(tipo)
    t = (tipo or "").upper().lstrip(".")
    if llano == "?":
        return "No se sabe qué tipo de archivo es"
    return f"{llano} ({t})" if llano != t else t


def tam_legible(n: int) -> str:
    """Tamano en bytes dicho como lo dice la gente: 3.90 GB, 512 KB. A partir de 1 GB
    lleva dos decimales (en un video de 1.5 GB, «2 GB» no dice nada)."""
    n = max(0, int(n or 0))
    if n < 1024:
        return f"{n} B"
    valor = float(n)
    for unidad in ("KB", "MB", "GB", "TB"):
        valor /= 1024.0
        if valor < 1024 or unidad == "TB":
            if unidad in ("GB", "TB"):
                return f"{valor:.2f} {unidad}"
            return f"{valor:.0f} {unidad}" if valor >= 100 else f"{valor:.1f} {unidad}"
    return f"{n} B"


class Estimador:
    """Calcula cuanto falta para terminar a partir del avance (0..1) de los ultimos
    segundos. No da ninguna cifra hasta tener base: al principio, o si el avance se
    para, devuelve None en vez de inventar."""

    BASE = 10.0        # segundos de trabajo antes de atreverse a dar una cifra
    VENTANA = 45.0     # se mira el ritmo de este ultimo rato (las fases no van igual de rapido)
    MIN_TRAMO = 8.0    # segundos minimos entre las dos muestras que se comparan
    MIN_AVANCE = 0.01  # con menos del 1 % hecho no hay ritmo que medir
    RECIENTE = 8.0     # el ritmo de estos ultimos segundos se compara con el de la ventana...
    DISPAR = 2.5       # ...y si difieren mas que esto (en veces), no se da cifra

    def __init__(self) -> None:
        self._muestras: list[tuple[float, float]] = []
        self._inicio: Optional[float] = None

    def reiniciar(self, ahora: float) -> None:
        self._muestras = [(ahora, 0.0)]
        self._inicio = ahora

    def anotar(self, ahora: float, fraccion: float) -> None:
        """Apunta que en el instante `ahora` (segundos) el trabajo va por `fraccion`."""
        f = min(1.0, max(0.0, float(fraccion)))
        if self._inicio is None or (self._muestras and f < self._muestras[-1][1] - 1e-9):
            self.reiniciar(ahora)                  # trabajo nuevo (o la barra volvio atras)
        if self._muestras and ahora - self._muestras[-1][0] < 0.5 and len(self._muestras) > 1:
            self._muestras[-1] = (self._muestras[-1][0], f)     # no guardar cien muestras por segundo
        else:
            self._muestras.append((ahora, f))
        while len(self._muestras) > 2 and ahora - self._muestras[1][0] > self.VENTANA:
            self._muestras.pop(0)

    def restante(self, ahora: float) -> Optional[float]:
        """Segundos que faltan, o None si todavia no hay base para decirlo."""
        if self._inicio is None or len(self._muestras) < 2 or ahora - self._inicio < self.BASE:
            return None
        t1, f1 = self._muestras[-1]
        if f1 < self.MIN_AVANCE or f1 >= 1.0:
            return None
        if ahora - t1 > self.VENTANA:
            return None                            # hace rato que no hay noticias del avance
        t0, f0 = self._muestras[0]
        tramo = ahora - t0
        if tramo < self.MIN_TRAMO or f1 - f0 <= 1e-6:
            return None                            # sin avance en todo este rato: no se sabe
        ritmo = (f1 - f0) / tramo
        # el ritmo tiene que ser parejo: si lo ultimo va mucho mas despacio o mucho mas deprisa
        # que el conjunto (cambio de fase, una zona dañada de la tarjeta), la cuenta saldria
        # disparatada en un sentido o en el otro, y es mejor callar hasta que se asiente
        for t, f in reversed(self._muestras):
            if ahora - t >= self.RECIENTE:
                if t > t0:
                    reciente = (f1 - f) / (ahora - t)
                    if reciente * self.DISPAR < ritmo or reciente > ritmo * self.DISPAR:
                        return None
                break
        return max(0.0, (1.0 - f1) / ritmo)


def texto_restante(segundos: Optional[float]) -> str:
    """«faltan unos 3 min», «falta menos de 1 min»… o "" si no hay estimacion."""
    if segundos is None:
        return ""
    if segundos < 50:
        return "falta menos de 1 min"
    minutos = int(segundos / 60.0 + 0.5)
    if minutos <= 1:
        return "falta alrededor de 1 min"
    if minutos < 90:
        return f"faltan unos {minutos} min"
    horas = int(minutos / 60.0 + 0.5)
    return f"faltan unas {horas} h"


def espacio_libre(carpeta: Path) -> int:
    """Bytes libres en el disco donde esta (o estara) `carpeta`."""
    p = Path(carpeta).absolute()
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def _unir(partes: list[str]) -> str:
    if len(partes) <= 1:
        return "".join(partes)
    return ", ".join(partes[:-1]) + " y " + partes[-1]


_RANGO_ESTADO = {FALLO: 0, PARCIAL: 1, OK: 2}


_RE_AYUDA = re.compile(r"_(vista|arreglada)(_\d+)?$", re.I)


def _es_ayuda(r: ResultadoArchivo) -> bool:
    return r.salida is not None and bool(_RE_AYUDA.search(Path(r.salida).stem))


def _uno_por_archivo(resultados: Iterable[ResultadoArchivo]) -> list[ResultadoArchivo]:
    """Quita de la cuenta los archivos de ayuda. De una foto dañada pueden salir, ademas
    de la foto, su vista previa (`_vista`) o una version con el inicio arreglado
    (`_arreglada`), con el mismo `origen`: son la MISMA foto y no deben contarse como
    fotos de mas. Si la foto no se pudo guardar pero su archivo de ayuda si, cuenta una
    vez, por el archivo de ayuda (una foto parcial, no un fallo)."""
    resultados = list(resultados)
    ayudas: dict[str, ResultadoArchivo] = {}
    for r in resultados:
        if _es_ayuda(r):
            previa = ayudas.get(r.origen)
            if previa is None or _RANGO_ESTADO.get(r.estado, 0) > _RANGO_ESTADO.get(previa.estado, 0):
                ayudas[r.origen] = r
    if not ayudas:
        return resultados
    salida: list[ResultadoArchivo] = []
    con_principal: set[str] = set()
    for r in resultados:
        if _es_ayuda(r):
            continue
        ayuda = ayudas.get(r.origen)
        if ayuda is not None and r.origen not in con_principal:
            con_principal.add(r.origen)
            if _RANGO_ESTADO.get(ayuda.estado, 0) > _RANGO_ESTADO.get(r.estado, 0):
                r = ayuda
        salida.append(r)
    salida.extend(a for origen, a in ayudas.items() if origen not in con_principal)
    return salida


def resumen(resultados: Iterable[ResultadoArchivo], raiz: str = "recuperad") -> str:
    """Frase final: '116 fotos y 7 videos recuperados; 2 parciales'.

    `raiz` es el participio sin terminacion: 'recuperad', 'reparad', 'convertid'.
    """
    resultados = _uno_por_archivo(resultados)
    if not resultados:
        return "No se encontró ningún archivo"
    salvados = [r for r in resultados if r.estado in (OK, PARCIAL)]
    fotos = sum(1 for r in salvados if clase_de(r.tipo) == "foto")
    videos = sum(1 for r in salvados if clase_de(r.tipo) == "video")
    otros = len(salvados) - fotos - videos
    parciales = sum(1 for r in resultados if r.estado == PARCIAL)
    fallos = sum(1 for r in resultados if r.estado == FALLO)

    if not salvados:
        texto = "No se pudo salvar ningún archivo"
    else:
        partes = []
        if fotos:
            partes.append(f"{fotos} foto{'s' if fotos != 1 else ''}")
        if videos:
            partes.append(f"{videos} video{'s' if videos != 1 else ''}")
        if otros:
            partes.append(f"{otros} archivo{'s' if otros != 1 else ''} de otro tipo")
        total = len(salvados)
        genero = "a" if fotos == total else "o"
        if otros and not fotos and not videos:
            # "3 archivos de otro tipo recuperados"
            genero = "o"
        texto = f"{_unir(partes)} {raiz}{genero}{'s' if total != 1 else ''}"
    if parciales:
        texto += f"; {parciales} parcial{'es' if parciales != 1 else ''}"
    if fallos:
        texto += f"; {fallos} no se pud{'ieron' if fallos != 1 else 'o'} salvar"
    return texto


def expandir_rutas(rutas: Iterable[Path], cancel: Optional[Cancelador] = None) -> Iterator[Path]:
    """Da los archivos de `rutas`; las carpetas se recorren enteras."""
    for ruta in rutas:
        ruta = Path(ruta)
        if ruta.is_dir():
            for base, _dirs, nombres in os.walk(ruta):
                if cancel is not None:
                    cancel.comprobar()
                for nombre in sorted(nombres):
                    yield Path(base) / nombre
        elif ruta.is_file():
            yield ruta


# Errores de Windows mas habituales, dichos sin jerga (el texto original, en ingles,
# queda en el detalle tecnico del dialogo)
_WINERROR_LLANO = {
    2: "No se encontró un archivo o carpeta que hacía falta.",
    3: "No se encontró la carpeta indicada. Comprueba que la ruta está bien escrita y que el disco está conectado.",
    5: "Windows no dio permiso para leer o escribir ahí.",
    21: "El disco o la tarjeta no está listo. Comprueba que sigue conectado.",
    32: "Otro programa está usando ese archivo. Ciérralo y vuelve a intentarlo.",
    55: "El disco o la tarjeta dejó de estar disponible. Comprueba que sigue conectado.",
    112: "Se llenó el disco de destino. Libera espacio o elige otra carpeta de salida.",
    123: ("El nombre de la carpeta o del archivo tiene caracteres que Windows no admite "
          '(por ejemplo < > : " | ? *). Elige otra carpeta.'),
    206: "La ruta es demasiado larga para Windows. Elige una carpeta con un nombre más corto.",
    267: "Esa ruta no es una carpeta válida.",
    1117: "El disco o la tarjeta falló al leer o escribir. Puede estar dañado o mal conectado.",
    1167: "El disco o la tarjeta se desconectó.",
}


def mensaje_llano(error: BaseException) -> str:
    """Explica un error inesperado sin jerga."""
    if isinstance(error, ImportError):
        return ("Falta una parte del programa y no se puede hacer este trabajo "
                f"({getattr(error, 'name', None) or error}).")
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return "Se llenó el disco de destino. Libera espacio o elige otra carpeta de salida."
    codigo = getattr(error, "winerror", None)
    if isinstance(error, OSError) and codigo in _WINERROR_LLANO and codigo not in (2, 5):
        texto = _WINERROR_LLANO[codigo]
        return f"{texto}\n{error.filename}" if error.filename else texto
    if isinstance(error, PermissionError):
        return ("Windows no dio permiso para leer o escribir ahí. Si estás leyendo una tarjeta, "
                "cierra el programa y ábrelo de nuevo con «Ejecutar como administrador».")
    if isinstance(error, FileNotFoundError):
        return f"No se encontró un archivo o carpeta que hacía falta: {error.filename or error}"
    if isinstance(error, MemoryError):
        return "El equipo se quedó sin memoria durante el trabajo."
    if isinstance(error, OSError):
        if error.errno is None and codigo is None and str(error).strip():
            return str(error).strip()        # lo lanzo el propio programa, ya en lenguaje llano
        donde = f"\n{error.filename}" if error.filename else ""
        return ("Windows no pudo leer o escribir un archivo o una carpeta. Comprueba que el disco "
                f"sigue conectado y que la carpeta de salida existe.{donde}")
    texto = str(error).strip() or type(error).__name__
    return f"Ocurrió un problema que no esperábamos: {texto}"
