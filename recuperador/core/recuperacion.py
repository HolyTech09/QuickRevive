"""Recupera fotos y videos de una imagen de disco guiandose por el contenido.

Estrategia (generaliza el script recuperar.py que salvo la tarjeta Nikon):
1. Se recorre el area de datos de cluster en cluster (o de sector en sector si
   no hay sistema de archivos reconocible) buscando inicios de archivo por firma.
2. El tamano real se calcula desde el propio archivo (firmas.medir). Cuando es
   fiable se salta el archivo entero: asi un AVI MJPEG no produce fotos falsas.
3. Se lee primero de forma contigua; si la validacion falla, se prueba la cadena
   del indice (FAT) como segunda opinion.
4. El directorio solo aporta nombres cuando el cluster inicial o el tamano casan.
5. Solo se marca OK lo que se pudo decodificar. Nunca se escribe en el origen ni
   se sobrescribe nada en la carpeta de salida.
"""
from __future__ import annotations

import mmap
import os
import re
import subprocess
import threading
import time
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import firmas
from .firmas import EXTENSIONES, Medida, detectar_tipo, medir
from .sistema_archivos import EntradaDir, VistaCadena, Volumen, abrir_volumenes
from .tipos import (FALLO, OK, PARCIAL, Cancelado, Cancelador, ProgresoCb, ResultadoArchivo,
                    ruta_unica, sin_progreso)

try:
    from PIL import Image, ImageFile
except ImportError:      # sin Pillow no se puede validar: nada saldra como OK
    Image = None         # type: ignore[assignment]
    ImageFile = None     # type: ignore[assignment]

TIPOS_RECUPERABLES: list[str] = [
    "JPG", "PNG", "GIF", "BMP", "TIFF", "NEF", "CR2", "ARW", "DNG", "HEIC", "AVIF", "WEBP", "CR3",
    "AVI", "MP4", "MOV", "3GP", "MKV", "WEBM", "MTS", "TS", "WAV", "M4A",
]

_FOTOS_PILLOW = frozenset(("JPG", "PNG", "GIF", "BMP", "WEBP", "TIFF", "AVIF"))
_RAW = frozenset(("NEF", "CR2", "ARW", "DNG"))
_FOTOS_FFMPEG = frozenset(("HEIC",))
_SIN_VALIDADOR = frozenset(("CR3",))
_SOLO_SONIDO = frozenset(("WAV", "M4A"))
_ALIAS = {"JPEG": "JPG", "TIF": "TIFF", "HEIF": "HEIC", "M2TS": "MTS", "3G2": "3GP"}

_SECTOR = 512
_CABECERA = 16384                 # bytes que se miran para afinar el tipo
_BLOQUE_ESCRITURA = 4 << 20
_TOPE_DESCONOCIDO = 4 << 30       # maximo que se guarda de un archivo sin tamano declarado
# maximo para una FOTO cuya medida no es fiable (cortada): nunca "el resto de la tarjeta"
_TOPE_POR_TIPO = {**{t: 64 << 20 for t in ("JPG", "PNG", "GIF", "BMP", "WEBP", "HEIC", "AVIF")},
                  **{t: 512 << 20 for t in ("TIFF", "NEF", "CR2", "ARW", "DNG", "CR3")}}
# fotos de las que Pillow puede no traer decodificador: que no abran no prueba que esten rotas
_DECODIFICADOR_INCIERTO = frozenset(("TIFF", "AVIF"))
_MARCA_ILEGIBLE = "zona de la tarjeta que no se pudo leer"
_FRACCION_BUSQUEDA = 0.2
_FRACCION_GUARDADO = 0.97         # hasta aqui llega guardar y comprobar; el resto, los arreglos finales
_RANGO = {FALLO: 0, PARCIAL: 1, OK: 2}
_PRIMEROS = frozenset((0x89, 0x47, 0x42, 0x49, 0x4D, 0x52, 0x1A))
_ATOMOS_INICIO = (b"ftyp", b"moov", b"mdat", b"wide")
_NO_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CANDADO_PILLOW = threading.Lock()


@dataclass
class _Zona:
    inicio: int                   # primer byte que se explora
    fin: int                      # primer byte que ya no
    paso: int                     # tamano de cluster, o 512 sin sistema de archivos
    vol: Optional[Volumen] = None


@dataclass
class _Hallazgo:
    zona: _Zona
    offset: int
    tipo: str
    medida: Medida

    @property
    def numero(self) -> int:
        """Numero de cluster (o de sector si no hay sistema de archivos)."""
        if self.zona.vol is not None:
            return self.zona.vol.cluster_de(self.offset)
        return self.offset // _SECTOR

    @property
    def origen(self) -> str:
        if self.zona.vol is not None:
            return f"cluster {self.numero}"
        return f"offset 0x{self.offset:X}"


@dataclass
class _Indice:
    por_cluster: dict[int, EntradaDir]
    por_tam: dict[int, list[EntradaDir]]
    sospechosos: frozenset[str] | set[str] = frozenset()


# --------------------------------------------------------------------------
# API publica
# --------------------------------------------------------------------------

def recuperar(imagen: Path, carpeta_salida: Path, progreso: ProgresoCb = sin_progreso,
              cancel: Cancelador | None = None, tipos: list[str] | None = None,
              *, sectores_malos: Optional[Iterable[int]] = None,
              al_resultado: Optional[Callable[[ResultadoArchivo], None]] = None,
              informe: Optional[dict] = None,
              _efimero: bool = False) -> list[ResultadoArchivo]:
    """Extrae de `imagen` todos los archivos reconocibles a `carpeta_salida`.

    `imagen` puede ser un disco completo (MBR/GPT), una particion o datos sin
    sistema de archivos. `tipos` limita lo que se guarda (None = todo lo de
    TIPOS_RECUPERABLES). La imagen se abre solo para lectura.

    Opcionales (solo por nombre):
    - `sectores_malos`: sectores de 512 bytes que no se pudieron leer al copiar la
      tarjeta (lo que devuelve discos.crear_imagen). Si es None se busca el
      registro `<imagen>.log` que deja crear_imagen. Ningun archivo que toque
      una de esas zonas sale como OK.
    - `al_resultado`: se llama con cada ResultadoArchivo en cuanto se produce,
      para que la interfaz sepa lo ya guardado aunque el trabajo se interrumpa.
    - `informe`: diccionario que se rellena con datos del trabajo
      ("omitidos": archivos de otros tipos que no se guardaron por `tipos`,
      "omitidos_por_tipo", "en_zonas_ilegibles", "vistas_previas": vistas previas
      rescatadas de fotos dañadas, "cabeceras_arregladas": fotos cuyo inicio dañado
      se rehizo solo, con sus piezas o con la cabecera de otra foto de la tarjeta,
      "reunidas_por_contenido": fotos JPEG en trozos separados que se reunieron por su
      contenido, sin el indice de la tarjeta (ver reensamblar_jpeg), verificadas (OK),
      "reunidas_sin_confirmar": las reunidas sin marcas de reinicio que confirmen cada
      union (metodo secuencial): salen PARCIAL con un aviso,
      "perdidos_en_zonas_ilegibles": archivos que el indice de la tarjeta nombra pero
      cuyo comienzo cayo en una zona ilegible; salen como FALLO, sin archivo, con
      `origen` = "cluster N/<nombre original>").

    Una foto dañada puede dar mas de un resultado con el mismo `origen`: la foto y,
    aparte, su vista previa (`<nombre>_vista.jpg`) o su version arreglada
    (`<nombre>_arreglada.jpg`).

    `_efimero` es de uso interno (pruebas): cada archivo se escribe, se valida y
    se borra enseguida, para comprobar una imagen grande sin llenar el disco.
    """
    imagen = Path(imagen)
    carpeta_salida = Path(carpeta_salida)
    cancel = cancel or Cancelador()
    quiero = None
    if tipos is not None:
        quiero = {_ALIAS.get(t.upper().lstrip("."), t.upper().lstrip(".")) for t in tipos}
    if not imagen.is_file():
        raise FileNotFoundError(f"No se encuentra la imagen de disco: {imagen}")
    if informe is None:
        informe = {}
    informe.update(omitidos=0, omitidos_por_tipo={}, en_zonas_ilegibles=0,
                   vistas_previas=0, cabeceras_arregladas=0, perdidos_en_zonas_ilegibles=0,
                   reunidas_por_contenido=0, reunidas_sin_confirmar=0)
    if imagen.stat().st_size == 0:
        return []
    if sectores_malos is None:
        malos = _Malos(_leer_registro(imagen))
    else:
        malos = _Malos(_agrupar(sectores_malos))
    with open(imagen, "rb") as f:
        m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            return _recuperar(m, carpeta_salida, progreso, cancel, quiero, _efimero,
                              malos, al_resultado, informe)
        finally:
            try:
                m.close()
            except BufferError:
                pass


# --------------------------------------------------------------------------
# Zonas de la tarjeta que no se pudieron leer al copiarla
# --------------------------------------------------------------------------

def _agrupar(sectores: Iterable[int]) -> list[tuple[int, int]]:
    """Sectores sueltos -> tramos (primero, ultimo) ordenados."""
    tramos: list[tuple[int, int]] = []
    for s in sorted(set(int(x) for x in sectores)):
        if tramos and s == tramos[-1][1] + 1:
            tramos[-1] = (tramos[-1][0], s)
        else:
            tramos.append((s, s))
    return tramos


def _leer_registro(imagen: Path) -> list[tuple[int, int]]:
    """Tramos de sectores ilegibles anotados en `<imagen>.log` (vacio si no hay)."""
    registro = imagen.with_name(imagen.name + ".log")
    tramos: list[tuple[int, int]] = []
    try:
        with open(registro, "r", encoding="utf-8", errors="replace") as f:
            for n, linea in enumerate(f):
                linea = linea.strip()
                if not linea or (n == 0 and "=" in linea):
                    continue
                a, _, b = linea.partition("-")
                try:
                    tramos.append((int(a), int(b) if b else int(a)))
                except ValueError:
                    continue
    except OSError:
        return []
    tramos.sort()
    return tramos


class _Malos:
    """Consulta rapida: ¿este tramo de bytes toca una zona que no se pudo leer?"""

    def __init__(self, tramos: list[tuple[int, int]]) -> None:
        self._ini = [a * _SECTOR for a, _ in tramos]
        self._fin = [(b + 1) * _SECTOR for _, b in tramos]

    def __bool__(self) -> bool:
        return bool(self._ini)

    def toca(self, ini: int, fin: int) -> bool:
        if not self._ini or fin <= ini:
            return False
        i = bisect_right(self._ini, ini) - 1
        if i >= 0 and self._fin[i] > ini:
            return True
        return i + 1 < len(self._ini) and self._ini[i + 1] < fin

    def solapes(self, ini: int, fin: int) -> list[tuple[int, int]]:
        """Trozos (a, b) de [ini, fin) que caen en zonas que no se pudieron leer."""
        res: list[tuple[int, int]] = []
        if not self._ini or fin <= ini:
            return res
        i = max(0, bisect_right(self._ini, ini) - 1)
        while i < len(self._ini) and self._ini[i] < fin:
            a, b = max(ini, self._ini[i]), min(fin, self._fin[i])
            if b > a:
                res.append((a, b))
            i += 1
        return res


class _Donantes:
    """Cabeceras de las fotos JPEG sanas de esta misma tanda, para prestarselas a las
    que tienen la suya dañada (misma camara, mismas tablas) sin que nadie elija nada."""

    _TOPE = 256                    # cabeceras distintas que se guardan (cada una ~1 KB)

    def __init__(self) -> None:
        self._por_cabecera: dict[bytes, list] = {}     # cabecera -> [bytes de datos, [offsets]]

    def __bool__(self) -> bool:
        return bool(self._por_cabecera)

    def anotar(self, m, offset: int, tam: int) -> None:
        try:
            from . import reparar_imagen as ri
            d = ri.cabecera_donante(m[offset: offset + min(tam, 1 << 20)])
        except Exception:     # noqa: BLE001 - un donante menos no es un problema
            return
        if d is None:
            return
        cab, ini_datos = d
        e = self._por_cabecera.get(cab)
        if e is None:
            if len(self._por_cabecera) >= self._TOPE:
                return
            e = self._por_cabecera[cab] = [max(1, tam - ini_datos), []]
        e[1].append(offset)

    def cercanos(self, offset: int, cuantos: int = 6) -> list[tuple[bytes, int]]:
        """Cabeceras distintas, primero la de la foto mas cercana en la tarjeta."""
        orden = sorted(self._por_cabecera.items(),
                       key=lambda par: min(abs(o - offset) for o in par[1][1]))
        return [(cab, e[0]) for cab, e in orden[:cuantos]]


def _recuperar(m, carpeta: Path, progreso: ProgresoCb, cancel: Cancelador,
               quiero: Optional[set[str]], efimero: bool, malos: "_Malos",
               al_resultado, informe: dict) -> list[ResultadoArchivo]:
    zonas = _zonas(m)
    progreso(0.0, "Buscando archivos…")
    hallados = _buscar(m, zonas, progreso, cancel)

    # Red de seguridad: un volumen reconocido en el que no aparece NADA alineado a
    # sus clusters suele tener el arranque dañado (zona de datos desplazada). Se
    # repite la busqueda en esa zona de 512 en 512 bytes, sin fiarse del volumen.
    vacias = [z for z in zonas if z.vol is not None and not any(h.zona is z for h in hallados)]
    if vacias:
        nuevas = [_Zona(z.inicio, z.fin, _SECTOR, None) for z in vacias]
        zonas = [z for z in zonas if z not in vacias] + nuevas
        hallados += _buscar(m, nuevas, progreso, cancel)
        hallados.sort(key=lambda h: h.offset)

    indices: dict[int, _Indice] = {}
    for z in zonas:
        if z.vol is not None:
            cancel.comprobar()
            progreso(_FRACCION_BUSQUEDA, "Leyendo los nombres originales…")
            indices[id(z)] = _leer_indice(z.vol, [h for h in hallados if h.zona is z])

    elegidos = [(i, h) for i, h in enumerate(hallados) if quiero is None or h.tipo in quiero]
    for h in hallados:
        if quiero is not None and h.tipo not in quiero:
            informe["omitidos"] += 1
            informe["omitidos_por_tipo"][h.tipo] = informe["omitidos_por_tipo"].get(h.tipo, 0) + 1
    tams = {i: _tam_contiguo(m, hallados, i, indices.get(id(h.zona))) for i, h in elegidos}
    total_bytes = sum(max(1, t) for t in tams.values()) or 1
    hechos = 0
    usados: set[str] = set()
    # Cada archivo hallado da un bloque: su resultado y, si acaso, los archivos de
    # ayuda que salen de el (vista previa rescatada, version con la cabecera arreglada).
    bloques: list[list[ResultadoArchivo]] = []
    donantes = _Donantes()
    # Fotos JPEG con el inicio dañado: se dejan para el final, cuando ya se conocen
    # todas las fotos sanas de la tarjeta que pueden prestarles la cabecera.
    pendientes: list[tuple[list, _Hallazgo, int, ResultadoArchivo, list]] = []
    # Fotos JPEG con marcas de reinicio que no salieron bien: al final se prueba a reunir
    # sus trozos por el contenido (reensamblar_jpeg), con todo lo ya recuperado apartado.
    por_reunir: list[tuple[list, _Hallazgo, int, ResultadoArchivo, list, object]] = []
    ocupa: dict[int, list] = {}          # id(zona) -> tramos de la tarjeta de archivos OK

    def entregar(r: ResultadoArchivo) -> None:
        if _MARCA_ILEGIBLE in r.detalle:
            informe["en_zonas_ilegibles"] += 1
        if al_resultado is not None:
            al_resultado(r)

    try:
        for n, (i, h) in enumerate(elegidos, 1):
            cancel.comprobar()
            tam = tams[i]
            base = hechos

            def aviso(escrito: int, comprobando: bool = False, parte: Optional[float] = None,
                      _n=n, _base=base, _tam=tam) -> None:
                f = _FRACCION_BUSQUEDA + (_FRACCION_GUARDADO - _FRACCION_BUSQUEDA) * min(
                    1.0, (_base + min(escrito, _tam)) / total_bytes)
                # `parte`: avance real de la comprobacion de un video largo (0..1)
                cuanto = f" ({int(100 * min(1.0, max(0.0, parte)))}%)" if parte is not None else ""
                progreso(f, f"{'Comprobando' if comprobando else 'Guardando'} archivo {_n} de {len(elegidos)}…{cuanto}")

            aviso(0)
            extras: list[ResultadoArchivo] = []
            r = _procesar(m, h, tam, indices.get(id(h.zona)), carpeta, cancel, usados, aviso, efimero,
                          malos, extras, ocupa.setdefault(id(h.zona), []))
            if r is not None:
                informe["vistas_previas"] += len(extras)
                if h.tipo == "JPG" and r.estado == OK:
                    donantes.anotar(m, h.offset, r.tam)
                cab = _cabecera_reunible(m, h) if h.tipo == "JPG" and r.estado != OK else None
                if cab is not None:
                    bloque = []
                    bloques.append(bloque)
                    por_reunir.append((bloque, h, tam, r, extras, cab))
                elif h.tipo == "JPG" and r.estado != OK and _inicio_danado(m, h, tam, r):
                    bloque: list[ResultadoArchivo] = []
                    bloques.append(bloque)
                    pendientes.append((bloque, h, tam, r, extras))
                else:
                    bloques.append([r, *extras])
                    # primero la foto y despues sus archivos de ayuda, como quedan en la lista
                    for x in (r, *extras):
                        entregar(x)
            hechos += max(1, tam)

        if por_reunir:
            _reunir(m, hallados, por_reunir, ocupa, indices, carpeta, usados, efimero, malos,
                    cancel, progreso, informe)
            for bloque, h, tam, r, extras, _cab in por_reunir:
                if bloque:
                    for x in bloque:
                        entregar(x)
                elif _inicio_danado(m, h, tam, r):
                    pendientes.append((bloque, h, tam, r, extras))
                else:
                    bloque.extend([r, *extras])
                    for x in bloque:
                        entregar(x)

        for k, (bloque, h, tam, r, extras) in enumerate(pendientes, 1):
            cancel.comprobar()
            progreso(_FRACCION_GUARDADO + (1 - _FRACCION_GUARDADO) * (k - 1) / len(pendientes),
                     f"Probando a arreglar fotos con el inicio dañado… {k} de {len(pendientes)}")
            nuevos = _arreglar_inicio(m, h, tam, r, extras, donantes, indices.get(id(h.zona)),
                                      carpeta, usados, efimero, malos)
            if nuevos[-1] is not r:
                informe["cabeceras_arregladas"] += 1
            bloque.extend([*nuevos, *extras])
            for x in bloque:
                entregar(x)

        # Archivos que el indice de la tarjeta conoce pero cuyo comienzo cayo en una zona que
        # no se pudo leer: no hay nada que guardar, pero la persona tiene que saber cuales son.
        if malos:
            cancel.comprobar()
            for z in zonas:
                ind = indices.get(id(z))
                if z.vol is None or ind is None:
                    continue
                en_zona = {h.offset for h in hallados if h.zona is z}
                for r in _perdidos(z.vol, ind, en_zona, malos, quiero):
                    informe["perdidos_en_zonas_ilegibles"] += 1
                    bloques.append([r])
                    entregar(r)
    except BaseException:
        # que la interfaz sepa tambien de lo que estaba en espera (cancelacion, disco lleno)
        for bloque, _h, _tam, r, extras in [*pendientes, *(x[:5] for x in por_reunir)]:
            if not bloque:
                bloque.extend([r, *extras])
                try:
                    for x in bloque:
                        entregar(x)
                except Exception:     # noqa: BLE001 - no tapar el error original
                    pass
        raise
    resultados = [r for bloque in bloques for r in bloque]
    bien = sum(1 for bloque in bloques if bloque and bloque[0].estado == OK)
    progreso(1.0, f"Listo: {len(bloques)} archivos encontrados, {bien} completos.")
    return resultados


# --------------------------------------------------------------------------
# Paso 1: localizar inicios de archivo
# --------------------------------------------------------------------------

def _zonas(m) -> list[_Zona]:
    """Zonas a explorar. Entre todas cubren la imagen ENTERA: lo que el arranque o
    la tabla de particiones (quiza dañados) dejan fuera tambien se mira, de 512 en
    512 bytes, para no dar por terminada una tarjeta de la que solo se vio una parte."""
    total = len(m)
    vols, otras = abrir_volumenes(m)
    zonas = [_Zona(v.inicio_datos, min(v.fin_datos, total), v.tam_cluster, v) for v in vols]
    zonas = [z for z in zonas if z.fin > z.inicio]
    if not zonas:
        # nada reconocible: se explora todo de 512 en 512 bytes
        return [_Zona(0, total, _SECTOR, None)]
    for p in otras:
        ini, fin = p.inicio, min(p.inicio + p.tam, total)
        if fin > ini and not any(ini < v.fin_datos and v.base < fin for v in vols):
            zonas.append(_Zona(ini, fin, _SECTOR, None))
    zonas.sort(key=lambda z: z.inicio)
    # huecos: antes, entre y despues de las zonas conocidas
    huecos: list[_Zona] = []
    pos = 0
    for z in zonas:
        ini = -(-pos // _SECTOR) * _SECTOR
        if z.inicio - ini >= _SECTOR:
            huecos.append(_Zona(ini, z.inicio, _SECTOR, None))
        pos = max(pos, z.fin)
    ini = -(-pos // _SECTOR) * _SECTOR
    if total - ini >= _SECTOR:
        huecos.append(_Zona(ini, total, _SECTOR, None))
    zonas += huecos
    zonas.sort(key=lambda z: z.inicio)
    return zonas


def _buscar(m, zonas: list[_Zona], progreso: ProgresoCb, cancel: Cancelador) -> list[_Hallazgo]:
    hallados: list[_Hallazgo] = []
    total = sum(z.fin - z.inicio for z in zonas) or 1
    previo = 0
    vueltas = 0
    for z in zonas:
        o, fin, paso = z.inicio, z.fin, z.paso
        while o < fin:
            vueltas += 1
            if vueltas & 0x3FFF == 0:
                cancel.comprobar()
                progreso(_FRACCION_BUSQUEDA * (previo + o - z.inicio) / total,
                         f"Buscando archivos… {len(hallados)} encontrados")
            h = m[o: o + 12]
            if len(h) < 12:
                break
            b0 = h[0]
            if (b0 == 0xFF and h[1] == 0xD8) or b0 in _PRIMEROS or h[4] == 0x47 \
                    or h[4:8] in _ATOMOS_INICIO:
                tipo = detectar_tipo(m[o: min(o + _CABECERA, fin)])
                if tipo is not None:
                    med = medir(tipo, m, o, fin)
                    if med is not None:
                        hallados.append(_Hallazgo(z, o, tipo, med))
                        # se salta el archivo entero (o, si esta sin cerrar, la parte cuya
                        # estructura se recorrio): lo de dentro no son archivos nuevos
                        salto = med.tam if med.fiable else med.recorrido
                        if salto > 0:
                            o += -(-salto // paso) * paso
                            cancel.comprobar()
                            continue
            o += paso
        previo += fin - z.inicio
    return hallados


def _sin_cola(m, ini: int, tam: int) -> int:
    """Quita del final el relleno de espacio libre (todo ceros o todo 0xFF)."""
    if tam <= 0:
        return tam
    fin = ini + tam
    ultimo = m[fin - 1]
    if ultimo not in (0x00, 0xFF):
        return tam
    relleno = bytes((ultimo,))
    pos = fin
    while pos > ini:
        a = max(ini, pos - _BLOQUE_ESCRITURA)
        resto = m[a:pos].rstrip(relleno)
        if resto:
            pos = a + len(resto)
            break
        pos = a
    util = pos - ini + 2                 # un 0xFF o un cero del final pueden ser del archivo
    return min(tam, -(-util // _SECTOR) * _SECTOR)


def _tam_contiguo(m, hallados: list[_Hallazgo], i: int, indice: Optional[_Indice] = None) -> int:
    """Bytes que se leeran de forma contigua para el hallazgo `i`."""
    h = hallados[i]
    med = h.medida
    if med.fiable:
        return med.tam
    tope = h.zona.fin - h.offset
    if i + 1 < len(hallados) and hallados[i + 1].zona is h.zona:
        tope = hallados[i + 1].offset - h.offset
    tam = min(med.tam, tope) if med.tam > 0 else tope
    if med.recorrido > 0:
        return tam                       # el propio archivo dijo hasta donde llega
    # Medida no fiable ("cortado", sin tamano...): sin tope, `tam` es todo lo que
    # queda de la zona. Se acota con lo que se sepa para no guardar media tarjeta.
    vol = h.zona.vol
    if vol is not None:
        n = len(vol.cadena(h.numero))
        if n > 1:
            tam = min(tam, n * vol.tam_cluster)
    if indice is not None:
        e = indice.por_cluster.get(h.numero)
        if e is not None and 16 <= e.tam <= tam and _nombre_valido(e, h.tipo, indice.sospechosos):
            tam = e.tam
    tam = min(tam, _TOPE_POR_TIPO.get(h.tipo, _TOPE_DESCONOCIDO))
    return _sin_cola(m, h.offset, tam)


# --------------------------------------------------------------------------
# Nombres originales
# --------------------------------------------------------------------------

def _leer_indice(vol: Volumen, hallados: list[_Hallazgo]) -> _Indice:
    ocupado = bytearray(vol.fin)
    cs = vol.tam_cluster
    for h in hallados:
        n = -(-h.medida.tam // cs) if h.medida.fiable else 1
        c = h.numero
        n = max(1, min(n, vol.fin - c))
        ocupado[c: c + n] = b"\x01" * n
    por_cluster: dict[int, EntradaDir] = {}
    por_tam: dict[int, list[EntradaDir]] = {}
    try:
        for e in vol.entradas(ocupado):
            if e.es_directorio or not e.nombre:
                continue
            if e.cluster >= 2:
                previa = por_cluster.get(e.cluster)
                if previa is None or (previa.borrada and not e.borrada):
                    por_cluster[e.cluster] = e
            if e.tam:
                por_tam.setdefault(e.tam, []).append(e)
    except Exception:     # noqa: BLE001 - un directorio roto nunca debe impedir la recuperacion
        pass
    return _Indice(por_cluster, por_tam, _prefijos_sospechosos(por_cluster.values()))


_TIPO_POR_EXTENSION = {ext: tipo for tipo in TIPOS_RECUPERABLES
                       for ext in reversed(EXTENSIONES.get(tipo, (tipo,)))}
_TIPO_POR_EXTENSION.update({t: t for t in TIPOS_RECUPERABLES})


def _perdidos(vol: Volumen, indice: _Indice, hallados: set[int], malos: "_Malos",
              quiero: Optional[set[str]]) -> list[ResultadoArchivo]:
    """Archivos vivos del indice cuyo primer sector cayo en una zona que no se pudo leer
    y de los que, por eso, no se encontro ni el comienzo."""
    res: list[ResultadoArchivo] = []
    for c in sorted(indice.por_cluster):
        e = indice.por_cluster[c]
        if e.borrada or e.tam <= 0 or not (2 <= c < vol.fin):
            continue
        tipo = _TIPO_POR_EXTENSION.get(e.nombre.rpartition(".")[2].upper())
        if tipo is None or (quiero is not None and tipo not in quiero):
            continue
        if not _nombre_valido(e, tipo, indice.sospechosos):
            continue
        off = vol.offset(c)
        if off in hallados or not malos.toca(off, off + _SECTOR):
            continue
        res.append(ResultadoArchivo(
            f"cluster {c}/{e.nombre}", None, tipo, FALLO,
            f"«{e.nombre}» ({_cantidad(e.tam)}) figura en el índice de la tarjeta, pero su comienzo "
            f"estaba en una {_MARCA_ILEGIBLE} y no se pudo recuperar.", 0))
    return res


def _prefijo(nombre: str) -> str:
    m = re.match(r"[A-Z_]+", nombre)
    return m.group(0) if m else ""


def _prefijos_sospechosos(entradas) -> set[str]:
    """Prefijos de nombre corto que parecen otro prefijo muy comun con una letra cambiada.

    Las camaras nombran todo igual (DSCN0001, DSCN0002...). Si aparece un "DQCN"
    suelto entre muchos "DSCN" es un bit volteado en el directorio: no es de fiar.
    """
    cuenta: dict[str, int] = {}
    for e in entradas:
        if e.nombre_corto and e.nombre == e.nombre_corto:
            p = _prefijo(e.nombre)
            if p:
                cuenta[p] = cuenta.get(p, 0) + 1
    malos = set()
    for p, n in cuenta.items():
        if n > 2:
            continue
        for q, k in cuenta.items():
            if k >= 5 and k >= 5 * n and len(q) == len(p) and sum(a != b for a, b in zip(p, q)) == 1:
                malos.add(p)
                break
    return malos


_RE_CORTO = re.compile(r"[A-Z0-9_~\-!#$%&'()@^`{}]{1,8}\.[A-Z0-9]{1,4}")
_RESERVADOS = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def _nombre_valido(e: EntradaDir, tipo: str, sospechosos=frozenset()) -> bool:
    nombre = e.nombre
    if e.nombre_corto and nombre == e.nombre_corto and _prefijo(nombre) in sospechosos:
        return False
    if not nombre or len(nombre) > 200 or nombre != nombre.strip().rstrip("."):
        return False
    if "�" in nombre or any(ord(ch) < 32 or ch in '<>:"/\\|?*' for ch in nombre):
        return False
    base, punto, ext = nombre.rpartition(".")
    if not punto or not base or ext.upper() not in EXTENSIONES.get(tipo, (tipo,)):
        return False
    if base.upper() in _RESERVADOS:
        return False
    if e.nombre_corto and nombre == e.nombre_corto and not _RE_CORTO.fullmatch(nombre):
        return False       # nombre corto con letras imposibles: bits volteados
    return True


def _elegir_nombre(h: _Hallazgo, tam: int, fiable: bool, indice: Optional[_Indice],
                   fecha: Optional[datetime], usados: set[str]) -> str:
    cand: Optional[str] = None
    if indice is not None:
        e = indice.por_cluster.get(h.numero)
        if e is not None and _nombre_valido(e, h.tipo, indice.sospechosos):
            cand = e.nombre
        elif fiable:
            nombres = {e.nombre for e in indice.por_tam.get(tam, [])
                       if _nombre_valido(e, h.tipo, indice.sospechosos)}
            if len(nombres) == 1:
                cand = nombres.pop()
    if cand is None or cand.upper() in usados:
        if fecha is not None:
            cand = f"{fecha:%Y-%m-%d_%H%M%S}.{h.tipo}"
        else:
            cand = f"REC_{h.numero:06d}.{h.tipo}"
    base, punto, ext = cand.rpartition(".")
    n = 1
    while cand.upper() in usados:       # dos fotos del mismo segundo, por ejemplo
        cand = f"{base}_{n}{punto}{ext}"
        n += 1
    usados.add(cand.upper())
    return cand


# --------------------------------------------------------------------------
# Paso 2: extraer, validar y guardar
# --------------------------------------------------------------------------

def _borrar(ruta: Optional[Path]) -> None:
    if ruta is not None:
        try:
            ruta.unlink()
        except OSError:
            pass


def _escribir(fuente, ini: int, tam: int, destino: Path, cancel: Cancelador, aviso=None) -> int:
    """Copia `tam` bytes a un archivo NUEVO, por bloques (nunca todo en memoria)."""
    out = open(destino, "xb")       # 'x': falla si ya existe, jamas sobrescribe
    pos = 0
    try:
        with out:
            while pos < tam:
                cancel.comprobar()
                trozo = fuente[ini + pos: ini + pos + min(_BLOQUE_ESCRITURA, tam - pos)]
                if not trozo:
                    break
                out.write(trozo)
                pos += len(trozo)
                if aviso is not None:
                    aviso(pos)
    except BaseException:
        _borrar(destino)            # no dejar archivos a medias (lo creamos nosotros)
        raise
    return pos


def _candidatos_cadena(m, h: _Hallazgo) -> list:
    """Segunda (y tercera) opinion: el archivo siguiendo la cadena del indice (FAT) y,
    si en ella hay un enlace que parece un bit volteado, la misma cadena corregida."""
    vol = h.zona.vol
    if vol is None:
        return []
    salida = []
    for cad in (vol.cadena(h.numero), vol.cadena_corregida(h.numero)):
        if not cad or len(cad) < 2:
            continue
        vista = VistaCadena(m, vol, cad)
        if vista.fragmentos < 2:
            continue                # la cadena es contigua: es la misma lectura
        med = medir(h.tipo, vista, 0, len(vista))
        if med is None or med.tam <= 0:
            continue
        salida.append((vista, 0, min(med.tam, len(vista)), med.fiable))
    return salida


def _toca_malos(malos: "_Malos", fuente, ini: int, n: int) -> bool:
    """¿Los `n` bytes leidos de `fuente` pasan por una zona que no se pudo leer?"""
    if not malos:
        return False
    if isinstance(fuente, VistaCadena):
        pos = 0
        for o, t in fuente.rangos():
            if pos >= ini + n:
                break
            if pos + t > ini and malos.toca(o, o + t):
                return True
            pos += t
        return False
    return malos.toca(ini, ini + n)


def _tramos_malos(malos: "_Malos", fuente, ini: int, n: int) -> list[tuple[int, int]]:
    """Trozos ilegibles de los `n` bytes leidos, como posiciones DENTRO del archivo."""
    if not malos or n <= 0:
        return []
    if isinstance(fuente, VistaCadena):
        res: list[tuple[int, int]] = []
        pos = 0
        for o, t in fuente.rangos():
            if pos >= ini + n:
                break
            a, b = max(pos, ini), min(pos + t, ini + n)
            if b > a:
                for x, y in malos.solapes(o + (a - pos), o + (b - pos)):
                    res.append((x - o + pos - ini, y - o + pos - ini))
            pos += t
        return res
    return [(a - ini, b - ini) for a, b in malos.solapes(ini, ini + n)]


def _cantidad(n: int) -> str:
    """Bytes en palabras: '512 bytes', '24 KB', '1,5 MB'."""
    if n < 1024:
        return f"{n} bytes"
    if n < 1 << 20:
        return f"{round(n / 1024)} KB"
    return f"{n / (1 << 20):.1f} MB".replace(".", ",")


def _parte_afectada(tipo: str, ruta: Path, tramos: list[tuple[int, int]], escrito: int,
                    ya_medida: bool) -> str:
    """Frase (o "") que dice que parte de la imagen cae en la zona ilegible.

    En un JPEG normal los datos van de arriba abajo, asi que la posicion del daño
    dentro de los datos comprimidos da, mas o menos, la altura a la que empieza.
    `ya_medida`: la comprobacion ya dijo que porcentaje se ve bien; no se repite.
    """
    if not tramos or escrito <= 0:
        return ""
    primero = tramos[0][0]
    try:
        if tipo == "JPG":
            from . import reparar_imagen as ri
            with open(ruta, "rb") as f:
                j = ri._parsear_jpeg(f.read(1 << 20))
            if j.sos < 0 or j.sof is None or j.ini_datos >= escrito:
                return ""
            frase = ""
            if primero < j.ini_datos:
                frase = (" El daño toca el inicio del archivo, donde van los datos de la cámara "
                         "y la descripción de la foto: puede que no abra o que se vea mal entera.")
            en_datos = [a for a, b in tramos if b > j.ini_datos]
            if en_datos and not ya_medida:
                if not j.un_escaneo:
                    frase += (" Como esta foto está guardada por capas, el daño puede notarse en "
                              "toda la imagen (menos detalle o colores raros).")
                else:
                    f0 = (max(en_datos[0], j.ini_datos) - j.ini_datos) / max(1, escrito - j.ini_datos)
                    x = max(0, min(99, round(100 * f0)))
                    if x < 1:
                        frase += " En la imagen, el daño empieza arriba del todo: puede verse mal entera."
                    else:
                        frase += (f" En la imagen, el daño empieza más o menos al {x}% de la altura "
                                  "(contando desde arriba); de ahí hacia abajo puede verse mal.")
            return frase
        if tipo in _RAW or tipo == "TIFF":
            with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                vistas = sorted(firmas.jpegs_embebidos_tiff(mm), key=lambda par: -par[1])
            if not vistas:
                return ""
            o, t = vistas[0]
            if any(a < o + t and b > o for a, b in tramos):
                return " El daño alcanza a la vista previa que el archivo lleva dentro."
            return (" La vista previa que el archivo lleva dentro no está en la zona dañada; "
                    "lo afectado son los datos en bruto de la cámara.")
    except Exception:     # noqa: BLE001 - es solo una estimacion; sin ella el aviso sigue valiendo
        return ""
    x = max(0, min(99, round(100 * primero / escrito)))
    return f" La zona dañada empieza más o menos al {x}% del archivo."


def _texto_ilegible(tipo: str, ruta: Path, tramos: list[tuple[int, int]], escrito: int,
                    previo: str = "") -> str:
    """Aviso de que el archivo pisa zonas que no se pudieron leer, con cifras.

    `previo`: lo que ya dijo la comprobacion si el archivo habia salido PARCIAL."""
    malo = sum(b - a for a, b in tramos)
    pct = 100 * malo / max(1, escrito)
    cuanto = "menos del 1%" if pct < 1 else f"el {min(100, round(pct))}%"
    texto = (f"Parte de este archivo ({_cantidad(malo)}, {cuanto}) estaba en una {_MARCA_ILEGIBLE}: "
             "se guardó, pero puede verse dañado o incompleto.")
    texto += _parte_afectada(tipo, ruta, tramos, escrito, "se ve bien el" in previo)
    return texto + (" " + previo if previo else "")


_CON_VISTA = frozenset(("JPG", "TIFF")) | _RAW       # fotos que suelen llevar otra mas pequeña dentro
_TOPE_ARREGLO = 64 << 20


def _rescatar_vista(ruta: Path, tipo: str):
    """(bytes, (ancho, alto)) de la vista previa incrustada mas grande que si se ve
    entera dentro del archivo recien guardado, o None."""
    try:
        from . import reparar_imagen as ri
        with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            return ri.vista_previa_incrustada(mm, 0 if tipo == "JPG" else None)
    except Exception:     # noqa: BLE001 - sin vista previa no pasa nada: queda el resultado normal
        return None


def _guardar_vista(carpeta: Path, nombre: str, vista, h: _Hallazgo, usados: set[str],
                   efimero: bool, motivo: str) -> Optional[ResultadoArchivo]:
    """Escribe la vista previa en un archivo NUEVO `<nombre>_vista.jpg`, con su resultado."""
    datos, (ancho, alto) = vista
    destino = ruta_unica(carpeta, f"{Path(nombre).stem}_vista.jpg")
    try:
        with open(destino, "xb") as out:        # 'x': jamas sobrescribe
            out.write(datos)
    except OSError:
        _borrar(destino)
        return None
    usados.add(destino.name.upper())
    if efimero:
        _borrar(destino)
    return ResultadoArchivo(
        h.origen, destino, "JPG", PARCIAL,
        f"Vista previa ({ancho}x{alto}) que iba dentro de {nombre}, {motivo}. "
        "Es más pequeña que la foto original, pero se ve entera.", len(datos))


# --------------------------------------------------------------------------
# Fotos en trozos sin indice: reunirlas por su contenido
# --------------------------------------------------------------------------

def _cabecera_reunible(m, h: _Hallazgo):
    """Cabecera leida (reensamblar_jpeg.Cabecera) si la foto se puede intentar reunir por
    su contenido: JPEG secuencial (no progresivo) en un volumen con clusters. Con marcas de
    reinicio se reune con la voraz; sin ellas, con el metodo secuencial."""
    if h.zona.vol is None:
        return None
    from . import reensamblar_jpeg as rj
    try:
        cab = rj.leer_cabecera(m[h.offset: min(h.offset + (1 << 20), h.zona.fin)])
    except (rj.Invalido, IndexError, ValueError):
        return None
    return cab


def _ver_octavo(datos: bytes):
    """Luminancia a 1/8 (modo borrador de libjpeg: solo los DC), tolerando que falte el
    final. None si no se puede decodificar."""
    if Image is None:
        return None
    import io
    import numpy as np
    with _CANDADO_PILLOW:
        previo = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            with Image.open(io.BytesIO(datos)) as im:
                im.draft("L", (max(1, im.width // 8), max(1, im.height // 8)))
                im.load()
                return np.asarray(im.convert("L"))
        except Exception:     # noqa: BLE001 - datos que no encajan: candidato descartado
            return None
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = previo


def _huecos(vol: Volumen, apartados: list[tuple[int, int]]):
    """Clusters del volumen que no estan en ningun tramo `apartados` [c0, c1]."""
    k = 2
    for c0, c1 in sorted(apartados):
        while k < min(c0, vol.fin):
            yield k
            k += 1
        k = max(k, c1 + 1)
    while k < vol.fin:
        yield k
        k += 1


def _reunir(m, hallados: list[_Hallazgo], por_reunir: list, ocupa: dict, indices: dict,
            carpeta: Path, usados: set[str], efimero: bool, malos: "_Malos",
            cancel: Cancelador, progreso: ProgresoCb, informe: dict) -> None:
    """Reune por su contenido las fotos de `por_reunir` que se pueda. A las que salen OK se
    les pone su resultado nuevo en su bloque (y se borra lo que se habia guardado de ellas);
    las demas quedan con el bloque vacio, como estaban."""
    from . import reensamblar_jpeg as rj
    por_zona: dict[int, list] = {}
    for item in por_reunir:
        por_zona.setdefault(id(item[1].zona), []).append(item)
    for lista in por_zona.values():
        z = lista[0][1].zona
        vol = z.vol
        cs = vol.tam_cluster
        total = len(m)
        fotos = []
        for k, (_b, h, _t, _r, _e, cab) in enumerate(lista):
            n = -(-(cab.inicio_datos + 1) // cs)
            fotos.append(rj.Foto(k, cab, bytes(m[h.offset: h.offset + n * cs]),
                                 list(range(h.numero, h.numero + n))))
        apartados = [(h.numero, h.numero) for h in hallados if h.zona is z]
        apartados += [(f.clusters[0], f.clusters[-1]) for f in fotos]
        apartados += [(vol.cluster_de(o), vol.cluster_de(o + max(1, n) - 1))
                      for o, n in ocupa.get(id(z), [])]

        def leer(k: int, _vol=vol, _cs=cs, _total=total) -> bytes:
            if not 2 <= k < _vol.fin:
                return b""
            o = _vol.offset(k)
            return bytes(m[o: min(o + _cs, _total)])

        def vistazo(k: int, _vol=vol, _total=total) -> bytes:
            o = _vol.offset(k)
            return bytes(m[o: min(o + 512, _total)])

        def recorrer(_vol=vol, _apartados=apartados):
            for i, k in enumerate(_huecos(_vol, _apartados)):
                if i & 0x3FFF == 0:
                    progreso(_FRACCION_GUARDADO, "Buscando trozos de fotos separadas… "
                             f"{int(100 * (k - 2) / max(1, _vol.fin - 2))}%")
                yield k

        r = rj.Reensamblador(leer, cs, cancel=cancel.comprobar,
                             progreso=lambda msg: progreso(_FRACCION_GUARDADO,
                                                           f"Reuniendo fotos separadas en trozos… {msg}"))
        if not r.indexar(recorrer(), vistazo):
            continue

        def aplicar(item, clusters: list[int], tam: int, seguro: bool = True, _vol=vol, _z=z) -> bool:
            """Escribe y valida la foto reunida; si sale OK sustituye al resultado de antes.
            `seguro` = False: reunida sin marcas que confirmen cada unión (método secuencial).
            Dos disparos seguidos de la misma escena se empalman sin ningún salto visible,
            así que no hay forma de verificarla: sale PARCIAL, avisando, nunca OK."""
            bloque, h, _tam, r0, extras, cab = item
            uniones = [k * cs for k in range(1, len(clusters)) if clusters[k] != clusters[k - 1] + 1]
            if uniones:
                datos = b"".join(leer(x) for x in clusters)[:tam]
                if not rj.empalmes_sanos(datos, uniones, _ver_octavo, cab.vmax):
                    return False           # una unión deja un salto en la imagen: no se da por buena
            vista = VistaCadena(m, _vol, clusters)
            ruta = ruta_unica(carpeta, f"~rec_{h.numero:08d}.JPG")
            escrito = _escribir(vista, 0, tam, ruta, cancel)
            try:
                estado, detalle, fecha = _validar("JPG", ruta, escrito == tam, cancel)
            except BaseException:
                _borrar(ruta)
                raise
            if estado != OK or (malos and _tramos_malos(malos, vista, 0, escrito)):
                _borrar(ruta)
                return False
            # lo de antes (la foto a medias y su vista previa) ya sobra
            for x in (r0, *extras):
                if x.salida is not None and x.salida != ruta:
                    _borrar(x.salida)
            informe["vistas_previas"] -= len(extras)
            nombre = r0.salida.name if r0.salida is not None else _elegir_nombre(
                h, escrito, True, indices.get(id(_z)), fecha, usados)
            destino = ruta_unica(carpeta, nombre)
            try:
                ruta.rename(destino)
            except OSError:
                destino = ruta
            if efimero:
                _borrar(destino)
            trozos = 1 + sum(1 for a, b in zip(clusters, clusters[1:]) if b != a + 1)
            if not seguro:
                detalle = (f"La foto abre entera, pero estaba en {trozos} trozos separados y se "
                           "reunieron por su contenido, sin marcas que confirmen cada unión. Si en "
                           "la tarjeta había otras fotos de la misma escena, alguna franja puede "
                           "ser de otra foto: revísala.")
                bloque.append(ResultadoArchivo(h.origen, destino, "JPG", PARCIAL, detalle, escrito))
                informe["reunidas_sin_confirmar"] += 1
                return True
            if trozos > 1:
                detalle += (f" Estaba en {trozos} trozos separados y se reunieron por su "
                            "contenido, sin el índice de la tarjeta.")
            else:
                detalle += " Se completó siguiendo su contenido, sin el índice de la tarjeta."
            bloque.append(ResultadoArchivo(h.origen, destino, "JPG", OK, detalle, escrito))
            informe["reunidas_por_contenido"] += 1
            return True

        # 1) con marcas de reinicio: voraz Parallel Unique Path (todas a la vez)
        con_rst = [f for f in fotos if f.cabecera.reinicio > 0]
        tomados: set[int] = set()
        for res in (r.reensamblar(con_rst) if con_rst else []):
            cancel.comprobar()
            if aplicar(lista[res.clave], res.clusters, res.tam):
                tomados.update(res.clusters)
        # 2) las demas (sin RST, o con RST que no salieron): secuencial, una a una, en el
        #    orden de la tarjeta. Lo ya reunido no se vuelve a usar.
        sec = rj.Secuencial(r, _ver_octavo, cancel=cancel.comprobar)
        usados_cl = set(tomados)
        for f in fotos:
            usados_cl.update(f.clusters)
        restantes = [f for f in fotos if not lista[f.clave][0]]
        for k, f in enumerate(sorted(restantes, key=lambda f: f.clusters[0]), 1):
            cancel.comprobar()
            progreso(_FRACCION_GUARDADO, f"Reuniendo fotos separadas en trozos… {k} de {len(restantes)}")
            usados_cl.difference_update(f.clusters)
            cam = sec.reunir(f.clusters, f.cabecera.inicio_datos, f.cabecera.reinicio > 0,
                             usados_cl, f.cabecera.vmax, f.cabecera)
            usados_cl.update(f.clusters)
            if cam is None:
                continue
            d = b"".join(leer(x) for x in cam)
            fin = d.find(b"\xff\xd9", f.cabecera.inicio_datos)
            seguro = all(b == a + 1 for a, b in zip(cam, cam[1:]))
            if fin < 0 or not aplicar(lista[f.clave], cam, fin + 2, seguro):
                usados_cl.difference_update(set(cam) - set(f.clusters))


def _inicio_danado(m, h: _Hallazgo, tam: int, r: ResultadoArchivo) -> bool:
    """¿Es una foto JPEG a la que le falla el inicio (la cabecera) y no los datos?"""
    if tam > _TOPE_ARREGLO:
        return False
    if r.estado == FALLO or h.medida.detalle == firmas.CABECERA_DANADA:
        return True
    try:
        from . import reparar_imagen as ri
        j = ri._parsear_jpeg(m[h.offset: h.offset + min(tam, 1 << 20)])
        return j.sos < 0 or j.sof is None
    except Exception:     # noqa: BLE001
        return False


def _arreglar_inicio(m, h: _Hallazgo, tam: int, r: ResultadoArchivo, extras: list,
                     donantes: "_Donantes", indice: Optional[_Indice], carpeta: Path,
                     usados: set[str], efimero: bool, malos: Optional["_Malos"]
                     ) -> list[ResultadoArchivo]:
    """Rehace la cabecera de una foto con sus propias piezas o con la de otra foto sana
    de la misma tarjeta (la mas cercana primero). Devuelve los resultados que quedan:
    [r] si no se pudo; [arreglada] si la foto no se habia podido guardar; [r, arreglada]
    si ya habia un archivo guardado (que se conserva tal cual, por si se quiere
    reparar a mano con otra referencia).
    """
    try:
        from . import reparar_imagen as ri
        arreglo = ri.reparar_cabecera(bytes(m[h.offset: h.offset + tam]),
                                      donantes.cercanos(h.offset))
    except MemoryError:
        arreglo = None
    except Exception:     # noqa: BLE001 - si el arreglo falla queda el resultado de antes
        arreglo = None
    if arreglo is None:
        return [r]
    fecha = None
    try:
        import io
        _, fecha = _decodificar(io.BytesIO(arreglo.datos), True)
    except Exception:     # noqa: BLE001
        pass
    if r.salida is not None:
        nombre = f"{r.salida.stem}_arreglada.jpg"
    elif extras and extras[0].salida is not None:
        nombre = extras[0].salida.stem.removesuffix("_vista") + "." + h.tipo
    else:
        nombre = _elegir_nombre(h, len(arreglo.datos), False, indice, fecha, usados)
    destino = ruta_unica(carpeta, nombre)
    try:
        with open(destino, "xb") as out:        # 'x': jamas sobrescribe
            out.write(arreglo.datos)
    except OSError:
        _borrar(destino)
        return [r]
    usados.add(destino.name.upper())
    if efimero:
        _borrar(destino)
    if arreglo.origen == "propia":
        detalle = "Tenía el inicio del archivo dañado y se rehízo con sus propias piezas."
    else:
        detalle = ("Tenía el inicio del archivo dañado y se rehízo con el de otra foto sana "
                   "de la misma tarjeta.")
    ancho, alto = arreglo.tam
    if arreglo.estado == OK:
        detalle += f" La imagen ({ancho}x{alto}) abre entera"
        detalle += ("; revisa que el tamaño y los colores sean los de verdad."
                    if not arreglo.tablas_propias else "; revisa que se vea bien.")
    elif arreglo.porcentaje is not None:
        detalle += f" Se ve bien el {arreglo.porcentaje}% de la imagen ({ancho}x{alto})."
    else:
        detalle += f" La imagen ({ancho}x{alto}) abre, pero puede tener zonas dañadas."
    if not arreglo.con_exif:
        detalle += " No se pudo conservar la fecha ni el giro que apuntó la cámara."
    if malos is not None and malos.toca(h.offset, h.offset + tam):
        detalle += f" Parte del archivo estaba en una {_MARCA_ILEGIBLE}."
    nueva = ResultadoArchivo(h.origen, destino, "JPG", PARCIAL, detalle, len(arreglo.datos))
    if r.salida is None:
        if extras and extras[0].salida is not None:
            nueva.detalle += f" También se guardó aparte su vista previa: {extras[0].salida.name}."
        return [nueva]
    r.detalle += f" Se guardó aparte una versión con el inicio arreglado: {destino.name}."
    return [r, nueva]


def _procesar(m, h: _Hallazgo, tam: int, indice: Optional[_Indice], carpeta: Path,
              cancel: Cancelador, usados: set[str], aviso, efimero: bool,
              malos: Optional["_Malos"] = None,
              extras: Optional[list] = None,
              ocupa: Optional[list] = None) -> Optional[ResultadoArchivo]:
    """Guarda y comprueba un hallazgo. Si se pasa `extras`, ahi se añaden los resultados
    de los archivos de ayuda (la vista previa rescatada de una foto que no salio bien).
    Si se pasa `ocupa` y el archivo sale OK, ahi se añaden los tramos (offset, bytes) de
    la tarjeta que ocupa: ya no pueden ser de otra foto."""
    if tam < 16:
        return None
    mejor = None      # (ruta, tam, estado, detalle, fecha, fiable, via_cadena)
    candidatos = [(m, h.offset, tam, h.medida.fiable, False)]
    try:
        while candidatos:
            fuente, ini, n, fiable, via_cadena = candidatos.pop(0)
            ruta = ruta_unica(carpeta, f"~rec_{h.numero:08d}.{h.tipo}")
            escrito = _escribir(fuente, ini, n, ruta, cancel, None if via_cadena else aviso)
            try:
                avance = None
                if not via_cadena:
                    aviso(escrito, True)
                    avance = (lambda parte, _escrito=escrito: aviso(_escrito, True, parte))
                estado, detalle, fecha = _validar(h.tipo, ruta, fiable and escrito == n, cancel, avance)
            except BaseException:
                _borrar(ruta)
                raise
            if estado == PARCIAL and h.medida.detalle == firmas.CABECERA_DANADA:
                # no esta "cortada": lo roto es el principio (lo que el visor mostraria
                # tal cual puede ser incluso la miniatura, no la foto)
                detalle = ("El inicio del archivo está dañado: tal cual, la foto puede no "
                           "abrir bien o verse solo en parte.")
            tramos = _tramos_malos(malos, fuente, ini, escrito) if malos is not None else []
            if tramos and estado != FALLO:
                # lo que habia en esa zona se relleno con ceros al copiar la tarjeta:
                # aunque el archivo abra, no puede darse por completo
                detalle = _texto_ilegible(h.tipo, ruta, tramos, escrito,
                                          detalle if estado == PARCIAL else "")
                estado = PARCIAL
            elif tramos:
                detalle += (f" Parte del archivo ({_cantidad(sum(b - a for a, b in tramos))}) "
                            f"estaba en una {_MARCA_ILEGIBLE}.")
            if mejor is None or _RANGO[estado] > _RANGO[mejor[2]]:
                if mejor is not None:
                    _borrar(mejor[0])
                mejor = (ruta, escrito, estado, detalle, fecha, fiable, via_cadena)
                elegido = (fuente, ini, escrito)
            else:
                _borrar(ruta)
            if mejor[2] == OK:
                break
            if not via_cadena:
                candidatos.extend((*otro, True) for otro in _candidatos_cadena(m, h))
    except BaseException:
        if mejor is not None:
            _borrar(mejor[0])
        raise

    ruta, escrito, estado, detalle, fecha, fiable, via_cadena = mejor
    if ocupa is not None and estado == OK:
        fuente, ini, n = elegido
        ocupa.extend(fuente.rangos() if isinstance(fuente, VistaCadena) else [(ini, n)])
    if via_cadena:
        detalle += " Estaba en trozos separados y se reunieron con el índice de la tarjeta."
    # Foto que no salio bien: se busca dentro la vista previa mas grande que si se vea
    # entera y se guarda aparte. Es mas pequeña, pero es una foto que se puede usar.
    vista = None
    if extras is not None and estado != OK and h.tipo in _CON_VISTA:
        try:
            vista = _rescatar_vista(ruta, h.tipo)
        except BaseException:
            _borrar(ruta)
            raise
    if estado == FALLO:
        _borrar(ruta)
        if vista is not None:
            nombre = _elegir_nombre(h, escrito, fiable, indice, fecha, usados)
            rv = _guardar_vista(carpeta, nombre, vista, h, usados, efimero,
                                "una foto que no se pudo abrir")
            if rv is not None:
                extras.append(rv)
                detalle += (f" Pero se rescató su vista previa ({vista[1][0]}x{vista[1][1]}), "
                            f"más pequeña: {rv.salida.name}.")
        return ResultadoArchivo(h.origen, None, h.tipo, FALLO, detalle, 0)
    nombre = _elegir_nombre(h, escrito, fiable, indice, fecha, usados)
    if vista is not None:
        rv = _guardar_vista(carpeta, nombre, vista, h, usados, efimero,
                            "una foto que salió dañada o incompleta")
        if rv is not None:
            extras.append(rv)
            detalle += (f" Se guardó aparte su vista previa ({vista[1][0]}x{vista[1][1]}), "
                        f"más pequeña pero entera: {rv.salida.name}.")
    destino = ruta_unica(carpeta, nombre)
    try:
        ruta.rename(destino)
    except OSError:
        destino = ruta              # si no se puede renombrar se deja con el nombre provisional
    if efimero:
        _borrar(destino)
    return ResultadoArchivo(h.origen, destino, h.tipo, estado, detalle, escrito)


# --------------------------------------------------------------------------
# Validacion (solo es OK lo que se decodifica)
# --------------------------------------------------------------------------

def _validar(tipo: str, ruta: Path, fiable: bool, cancel: Cancelador,
             avance: Optional[Callable[[float], None]] = None):
    """(estado, detalle en espanol llano, fecha EXIF o None).

    `fiable` dice si la estructura del archivo se vio completa (hasta su cierre).
    Sin eso el resultado nunca pasa de PARCIAL, aunque el decodificador no proteste.
    `avance(0..1)` informa del progreso real al comprobar un video (puede tardar).
    """
    if tipo in _FOTOS_PILLOW:
        return _validar_foto(ruta, tipo, fiable)
    if tipo in _RAW:
        return _validar_raw(ruta, fiable)
    if tipo in _SIN_VALIDADOR:
        return PARCIAL, "Se guardó, pero este programa no sabe abrir este formato para comprobarlo.", None
    return (*_validar_medio(tipo, ruta, fiable, cancel, avance), None)


def _fecha_exif(im) -> Optional[datetime]:
    try:
        ex = im.getexif()
        sub = ex.get_ifd(0x8769)
        for texto in (sub.get(0x9003), sub.get(0x9004), ex.get(0x0132)):
            if not texto:
                continue
            try:
                f = datetime.strptime(str(texto).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S")
            except ValueError:
                continue
            if 1990 <= f.year <= 2100:
                return f
    except Exception:     # noqa: BLE001 - EXIF roto no impide recuperar la foto
        pass
    return None


def _decodificar(origen, tolerante: bool):
    """Decodifica la imagen entera. Devuelve ((ancho, alto), fecha). Lanza si no puede."""
    with _CANDADO_PILLOW:
        previo = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = tolerante
        try:
            with Image.open(origen) as im:
                fecha = _fecha_exif(im)
                tam = im.size
                cuadros = min(getattr(im, "n_frames", 1) or 1, 5000)
                im.load()
                for i in range(1, cuadros):
                    im.seek(i)
                    im.load()
            return tam, fecha
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = previo


def _dano_jpeg(ruta: Path) -> bool:
    """Daño que Pillow no ve: libjpeg decodifica datos comprimidos rotos (o ceros)
    sin lanzar error. Se usa el mismo detector que el motor de reparacion: orden de
    los marcadores de reinicio y una segunda opinion de ffmpeg."""
    try:
        from . import reparar_imagen as ri
        datos = ruta.read_bytes()
        j = ri._parsear_jpeg(datos)
        if j.sos < 0 or j.sof is None:
            ff = ri._ffmpeg_revisar(datos)       # estructura poco comun: solo la segunda opinion
            return bool(ff and ff[0])
        return bool(ri._dano_oculto(datos, j)[0])
    except (OSError, MemoryError):
        return True
    except Exception:     # noqa: BLE001 - un fallo del detector no debe tumbar la recuperacion
        return False


def _porcentaje_bueno(ruta: Path, tipo: str) -> Optional[int]:
    """Porcentaje (1..99) de la imagen que se ve bien, contando filas reales. Es la
    misma medida que usa «Reparar archivos» (reparar_imagen.medir_foto), para que los
    dos digan el mismo numero de la misma foto. None si no se pudo medir."""
    try:
        from . import reparar_imagen as ri
        if tipo not in _FOTOS_PILLOW or ruta.stat().st_size > (256 << 20):
            return None
        q = ri.medir_foto(ruta.read_bytes(), tipo)
        return q.porcentaje if q is not None and q.estado != OK else None
    except (OSError, MemoryError):
        return None
    except Exception:     # noqa: BLE001 - sin la medida queda el aviso general
        return None


def _validar_foto(ruta: Path, tipo: str = "", fiable: bool = True):
    if Image is None:
        return PARCIAL, "Se guardó, pero no se pudo comprobar (falta el componente de imágenes).", None
    try:
        (ancho, alto), fecha = _decodificar(ruta, False)
    except Exception:     # noqa: BLE001
        pass
    else:
        if not fiable:
            return PARCIAL, (f"La foto abre ({ancho}x{alto}), pero el archivo está cortado: "
                             "le falta el final y la parte de abajo puede verse mal."), fecha
        if tipo == "JPG" and _dano_jpeg(ruta):
            pct = _porcentaje_bueno(ruta, tipo)
            if pct is not None:
                return PARCIAL, (f"La foto abre ({ancho}x{alto}), pero tiene datos dañados a la mitad: "
                                 f"se ve bien el {pct}% de la imagen (la parte de arriba); de ahí hacia "
                                 "abajo puede verse con manchas o colores raros. Puedes intentar "
                                 "mejorarla en «Reparar archivos»."), fecha
            return PARCIAL, (f"La foto abre ({ancho}x{alto}), pero tiene datos dañados a la mitad: "
                             "puede verse con manchas o en gris a partir de un punto."), fecha
        return OK, f"Foto completa ({ancho}x{alto}).", fecha
    try:
        (ancho, alto), fecha = _decodificar(ruta, True)
    except Exception:     # noqa: BLE001
        pass
    else:
        pct = _porcentaje_bueno(ruta, tipo)
        if pct is None:
            return PARCIAL, f"La foto abre ({ancho}x{alto}), pero le falta una parte o está dañada.", fecha
        if tipo == "JPG":
            return PARCIAL, (f"La foto abre ({ancho}x{alto}), pero está cortada o dañada: se ve bien el "
                             f"{pct}% de la imagen (la parte de arriba) y el resto queda en gris."), fecha
        return PARCIAL, (f"La foto abre ({ancho}x{alto}), pero está cortada o dañada: se ve bien el "
                         f"{pct}% de la imagen y el resto queda vacío."), fecha
    if fiable and tipo == "TIFF":
        # TIFF entero que Pillow no sabe leer (RAW de camara, compresion propia): no esta
        # roto. Se prueba con la vista previa que lleva dentro y, en todo caso, se guarda.
        return _validar_raw(ruta, True)
    if fiable and tipo in _DECODIFICADOR_INCIERTO:
        return PARCIAL, "Se guardó entero, pero este programa no sabe abrir este formato para comprobarlo.", None
    return FALLO, "Parecía una foto, pero está demasiado dañada y no se puede abrir.", None


def _validar_raw(ruta: Path, fiable: bool):
    """RAW de camara: se decodifica la vista previa JPEG que lleva dentro."""
    if Image is None:
        return PARCIAL, "Se guardó, pero no se pudo comprobar (falta el componente de imágenes).", None
    import io
    fecha = None
    vista_ok = False
    medidas = ""
    try:
        with open(ruta, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            jpegs = sorted(firmas.jpegs_embebidos_tiff(mm), key=lambda par: -par[1])
            for o, t in jpegs[:1]:
                try:
                    (ancho, alto), _ = _decodificar(io.BytesIO(mm[o: o + t]), False)
                    vista_ok, medidas = True, f"{ancho}x{alto}"
                except Exception:     # noqa: BLE001
                    pass
    except (OSError, ValueError):
        pass
    try:
        with Image.open(ruta) as im:
            fecha = _fecha_exif(im)
            if not vista_ok and fiable:
                im.load()
                vista_ok, medidas = True, f"{im.size[0]}x{im.size[1]}"
    except Exception:     # noqa: BLE001
        pass
    if not fiable:
        return PARCIAL, "El archivo RAW está cortado: le falta el final.", fecha
    if vista_ok:
        return OK, (f"Archivo RAW completo; su vista previa interna ({medidas}) se ve bien. "
                    "Los datos en bruto no se pueden comprobar aquí."), fecha
    return PARCIAL, "Archivo RAW guardado entero, pero no se pudo comprobar que se vea bien.", fecha


_ffmpeg_ruta: Optional[str] = None
_ffmpeg_buscado = False


def _ffmpeg() -> Optional[str]:
    global _ffmpeg_ruta, _ffmpeg_buscado
    if not _ffmpeg_buscado:
        _ffmpeg_buscado = True
        try:
            import imageio_ffmpeg
            _ffmpeg_ruta = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:     # noqa: BLE001
            _ffmpeg_ruta = None
    return _ffmpeg_ruta


def _probar_ffmpeg(exe: str, ruta: Path, antes: list[str], despues: list[str],
                   cancel: Cancelador, tope: float = 300.0) -> tuple[bool, str, float]:
    """Decodifica con ffmpeg. Devuelve (se decodifico algo sin fallo, errores, segundos decodificados)."""
    orden = [exe, "-hide_banner", "-nostdin", "-v", "error", "-nostats", "-progress", "pipe:1",
             *antes, "-i", str(ruta), *despues, "-f", "null", "-"]
    try:
        proc = subprocess.Popen(orden, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=_NO_VENTANA)
    except OSError as e:
        return False, str(e), 0.0
    t0 = time.monotonic()
    while True:
        try:
            salida, errores = proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if cancel.cancelado or time.monotonic() - t0 > tope:
                proc.kill()
                proc.communicate()
                cancel.comprobar()
                return False, "tiempo agotado", 0.0
    texto = salida.decode("ascii", "replace")
    cuadros = [int(x) for x in re.findall(r"^frame=\s*(\d+)", texto, re.M)]
    tiempos = [int(x) for x in re.findall(r"^out_time_(?:us|ms)=\s*(\d+)", texto, re.M)]
    avance = (max(cuadros) if cuadros else 0) > 0 or (max(tiempos) if tiempos else 0) > 0
    return (proc.returncode == 0 and avance, errores.decode("utf-8", "replace").strip(),
            (max(tiempos) if tiempos else 0) / 1e6)


def _duracion_declarada(exe: str, ruta: Path) -> Optional[float]:
    """Segundos que el propio archivo dice durar (None si no lo dice)."""
    try:
        r = subprocess.run([exe, "-hide_banner", "-nostdin", "-i", str(ruta)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120,
                           creationflags=_NO_VENTANA)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr.decode("utf-8", "replace"))
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _duracion_llana(seg: float) -> str:
    seg = max(0, int(round(seg)))
    if seg < 60:
        return f"{seg} segundo{'s' if seg != 1 else ''}"
    return f"{seg // 60} min {seg % 60:02d} s"


def _validar_video(ruta: Path, cancel: Cancelador,
                   avance: Optional[Callable[[float], None]] = None) -> Optional[tuple[str, str]]:
    """Mide el daño del video cuadro a cuadro y lo dice con cifras.

    Devuelve None si no se pudo medir (entonces decide la comprobacion general).
    Un video entero pero que no se reproduce se queda en PARCIAL, nunca en FALLO:
    esta guardado completo y puede que la reparacion le saque partido.
    """
    try:
        from . import reparar_video as rv
    except Exception:     # noqa: BLE001 - sin el motor de video se usa la comprobacion general
        return None

    def progreso(f: float, _m: str) -> None:
        if avance is not None:
            avance(f)
    try:
        dano = rv.medir_dano(ruta, progreso, cancel)
    except Cancelado:
        raise
    except Exception:     # noqa: BLE001 - un fallo al medir no debe tumbar la recuperacion
        return None
    if not dano.legible:
        return None
    estado, detalle = rv.describir_dano(dano)
    if estado == OK:
        return OK, detalle
    if estado == FALLO:
        return PARCIAL, ("El video se guardó entero, pero no se reproduce bien. "
                         "Prueba a arreglarlo en «Reparar archivos».")
    return PARCIAL, detalle + " Se arregla en «Reparar archivos»."


def _validar_medio(tipo: str, ruta: Path, fiable: bool, cancel: Cancelador,
                   avance: Optional[Callable[[float], None]] = None) -> tuple[str, str]:
    """Video, sonido o foto HEIC.

    Solo es OK si se decodifico ENTERO, sin un solo error, y dura lo que el propio
    archivo dice durar. Mirar solo el principio y el final dejaba pasar videos con
    un tramo central destruido. En los videos el daño se mide cuadro a cuadro
    (reparar_video.medir_dano) para decir cuanto hay y hacia donde.
    """
    que = "La foto" if tipo in _FOTOS_FFMPEG else ("El sonido" if tipo in _SOLO_SONIDO else "El video")
    exe = _ffmpeg()
    if exe is None:
        return PARCIAL, f"{que} se guardó, pero no se pudo comprobar (falta el componente de video)."
    if tipo in _FOTOS_FFMPEG:
        bien, errores, _ = _probar_ffmpeg(exe, ruta, [], [], cancel)
        if bien and not errores and fiable:
            return OK, "Foto completa (se pudo abrir entera)."
        if bien:
            return PARCIAL, "La foto abre, pero con fallos o le falta una parte."
        return PARCIAL, "Se guardó, pero no se pudo comprobar que la foto se vea."
    if not fiable:
        inicio, _e, _t = _probar_ffmpeg(exe, ruta, [], ["-t", "3"], cancel)
        if inicio:
            return PARCIAL, f"{que} está incompleto: el principio se reproduce, pero le falta una parte."
        return PARCIAL, f"{que} está incompleto y no se reproduce tal cual; prueba a repararlo."
    if tipo not in _SOLO_SONIDO:
        medido = _validar_video(ruta, cancel, avance)
        if medido is not None:
            return medido
    try:
        megas = ruta.stat().st_size / (1 << 20)
    except OSError:
        megas = 0.0
    declarada = _duracion_declarada(exe, ruta)
    bien, errores, visto = _probar_ffmpeg(exe, ruta, [], [], cancel, tope=max(900.0, megas * 3))
    if not bien and not visto:
        return PARCIAL, f"{que} se guardó entero, pero no se reproduce bien; prueba a repararlo."
    if not bien or errores:
        return PARCIAL, (f"{que} se reproduce, pero tiene tramos dañados que se ven o se oyen mal; "
                         "prueba a repararlo.")
    if declarada and visto < declarada - max(0.5, declarada * 0.03):
        return PARCIAL, (f"{que} debería durar {_duracion_llana(declarada)}, pero solo se pueden "
                         f"reproducir {_duracion_llana(visto)}; prueba a repararlo.")
    return OK, f"{que} está completo; se reprodujo entero, de principio a fin, sin fallos."
