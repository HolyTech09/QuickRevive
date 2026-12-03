"""Adivinar como esta grabado un video H.264 al que le falta el 'moov', sin video de referencia.

Un MP4/MOV que la camara (o el celular) no termino de guardar conserva los cuadros en el
'mdat', pero los ajustes con que se comprimieron (SPS y PPS: tamaño de la imagen, modo de
compresion, numero de bits de algunos campos...) solo estaban en el 'moov', que se perdio.
Sin ellos ningun reproductor puede abrir los cuadros.

Este modulo los reconstruye en tres pasos:
  1. Lee las cabeceras de los cortes ("slices") de los primeros cuadros y prueba todas las
     combinaciones de ajustes que cambian como se leen: la buena es la que deja todas las
     cabeceras con valores razonables (y, con CABAC, con el relleno de unos que exige la norma).
  2. Con ffmpeg como juez decodifica el primer cuadro con una imagen muy ancha: con los
     ajustes buenos los errores no aparecen hasta donde termina de verdad la primera fila
     de macrobloques, lo que da el ancho; con una imagen muy alta, el alto.
  3. Afina lo que no cambia la lectura (calidad inicial, cuadros de referencia) decodificando
     el primer grupo de cuadros y quedandose con lo que da menos errores.

Solo usa ffmpeg y la biblioteca estandar. No toca archivos: trabaja con bytes en memoria.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
from concurrent import futures as _futuros
from dataclasses import dataclass, replace
from typing import Callable, Iterable, Optional

# --------------------------------------------------------------------------
# bits
# --------------------------------------------------------------------------


class _Fin(Exception):
    """Se acabaron los bits o salio un valor imposible."""


class _Bits:
    __slots__ = ("v", "n", "p")

    def __init__(self, datos: bytes) -> None:
        self.v = int.from_bytes(datos, "big")
        self.n = len(datos) * 8
        self.p = 0

    def u(self, k: int) -> int:
        if k == 0:
            return 0
        if self.p + k > self.n:
            raise _Fin
        r = (self.v >> (self.n - self.p - k)) & ((1 << k) - 1)
        self.p += k
        return r

    def ue(self) -> int:
        z = 0
        while True:
            if self.p >= self.n:
                raise _Fin
            if (self.v >> (self.n - 1 - self.p)) & 1:
                break
            z += 1
            self.p += 1
            if z > 24:
                raise _Fin
        self.p += 1
        return (1 << z) - 1 + self.u(z)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


class _Escritor:
    def __init__(self) -> None:
        self.bits: list[int] = []

    def u(self, k: int, v: int) -> None:
        for i in range(k - 1, -1, -1):
            self.bits.append((v >> i) & 1)

    def ue(self, v: int) -> None:
        v += 1
        k = v.bit_length()
        self.u(k - 1, 0)
        self.u(k, v)

    def se(self, v: int) -> None:
        self.ue(2 * v - 1 if v > 0 else -2 * v)

    def nal(self, cabecera: int) -> bytes:
        bits = self.bits + [1]
        bits += [0] * (-len(bits) % 8)
        crudo = bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))
        # prevencion de emulacion: 00 00 0x (x <= 3) -> 00 00 03 0x
        out = bytearray([cabecera])
        ceros = 0
        for b in crudo:
            if ceros >= 2 and b <= 3:
                out.append(3)
                ceros = 0
            out.append(b)
            ceros = ceros + 1 if b == 0 else 0
        return bytes(out)


def _rbsp(nal: bytes, tope: int = 320) -> bytes:
    """Carga util sin la cabecera de NAL ni los bytes de prevencion de emulacion (solo el principio)."""
    return re.sub(b"\x00\x00\x03", b"\x00\x00", nal[1:tope + 1])


# --------------------------------------------------------------------------
# ajustes y cabeceras de corte
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Ajustes:
    """Lo que hay que saber del SPS/PPS para leer y decodificar los cuadros."""
    bits_cuadro: int = 4           # log2_max_frame_num
    poc: int = 2                   # pic_order_cnt_type (0 o 2)
    bits_poc: int = 0              # log2_max_pic_order_cnt_lsb (si poc == 0)
    cabac: bool = True
    desbloqueo: bool = True        # deblocking_filter_control_present_flag
    pesos_p: bool = False          # weighted_pred_flag
    pesos_b: int = 0               # weighted_bipred_idc
    refs0: int = 1                 # num_ref_idx_l0_default_active
    refs1: int = 1
    t8x8: bool = False             # transform_8x8_mode_flag
    qp: int = 26                   # pic_init_qp
    pps_id: int = 0
    sps_id: int = 0
    ancho_mb: int = 0
    alto_mb: int = 0
    ancho: int = 0                 # tamaño visible (con recorte)
    alto: int = 0
    reorden: int = 0               # cuadros que puede haber que reordenar (hay cuadros B)
    max_refs: int = 16             # max_num_ref_frames
    croma: int = 0                 # chroma_qp_index_offset
    fps: int = 30                  # no se puede deducir: se supone
    rango_completo: bool = False   # brillo de 0 a 255 en vez de 16 a 235 (algunos celulares)

    def sps(self) -> bytes:
        e = _Escritor()
        e.u(8, 100)                # High
        e.u(8, 0)
        e.u(8, 51)                 # nivel 5.1
        e.ue(self.sps_id)
        e.ue(1)                    # 4:2:0
        e.ue(0)
        e.ue(0)                    # 8 bits
        e.u(1, 0)
        e.u(1, 0)                  # sin matrices de escala
        e.ue(self.bits_cuadro - 4)
        e.ue(self.poc)
        if self.poc == 0:
            e.ue(self.bits_poc - 4)
        e.ue(self.max_refs)
        e.u(1, 0)
        e.ue(self.ancho_mb - 1)
        e.ue(self.alto_mb - 1)
        e.u(1, 1)                  # solo cuadros (progresivo)
        e.u(1, 1)                  # direct_8x8_inference
        rec_d = (self.ancho_mb * 16 - self.ancho) if self.ancho else 0
        rec_a = (self.alto_mb * 16 - self.alto) if self.alto else 0
        if rec_d or rec_a:
            e.u(1, 1)
            e.ue(0)
            e.ue(rec_d // 2)
            e.ue(0)
            e.ue(rec_a // 2)
        else:
            e.u(1, 0)
        e.u(1, 1)                  # VUI: rango, velocidad y cuantos cuadros hay que reordenar
        e.u(1, 0)
        e.u(1, 0)
        if self.rango_completo:
            e.u(1, 1)
            e.u(3, 5)
            e.u(1, 1)
            e.u(1, 0)
        else:
            e.u(1, 0)
        e.u(1, 0)
        e.u(1, 1)                  # tiempos (sin ellos ffmpeg numera mal los cuadros al copiar)
        e.u(32, 1)
        e.u(32, 2 * self.fps)
        e.u(1, 1)
        e.u(1, 0)
        e.u(1, 0)
        e.u(1, 0)
        e.u(1, 1)                  # bitstream_restriction
        e.u(1, 1)
        e.ue(0)
        e.ue(0)
        e.ue(16)
        e.ue(16)
        e.ue(self.reorden)
        e.ue(max(self.max_refs, self.reorden))
        return e.nal(0x67)

    def pps(self) -> bytes:
        e = _Escritor()
        e.ue(self.pps_id)
        e.ue(self.sps_id)
        e.u(1, int(self.cabac))
        e.u(1, 0)
        e.ue(0)
        e.ue(self.refs0 - 1)
        e.ue(self.refs1 - 1)
        e.u(1, int(self.pesos_p))
        e.u(2, self.pesos_b)
        e.se(self.qp - 26)
        e.se(0)
        e.se(self.croma)
        e.u(1, int(self.desbloqueo))
        e.u(1, 0)
        e.u(1, 0)
        if self.t8x8:
            e.u(1, 1)
            e.u(1, 0)
            e.se(self.croma)
        return e.nal(0x68)

    def cabeceras(self) -> list[bytes]:
        return [self.sps(), self.pps()]


@dataclass
class _Corte:
    nal: bytes
    tipo: int                     # 1 o 5
    ref: int                      # nal_ref_idc
    rbsp: bytes
    primer_mb: int
    clase: int                    # 0 P, 1 B, 2 I, 3 SP, 4 SI
    pps_id: int
    pos: int                      # bit donde empieza frame_num
    idr: bool


def _cortes(nals: Iterable[bytes]) -> list[_Corte]:
    res = []
    for nal in nals:
        if len(nal) < 4 or nal[0] & 0x80:
            continue
        t = nal[0] & 0x1F
        if t not in (1, 5):
            continue
        rb = _rbsp(nal)
        b = _Bits(rb)
        try:
            primer = b.ue()
            clase = b.ue()
            pps = b.ue()
        except _Fin:
            continue
        if clase > 9 or pps > 255 or primer > 140000:
            continue
        clase %= 5
        if t == 5 and clase not in (2, 4):
            continue
        res.append(_Corte(nal, t, nal[0] >> 5, rb, primer, clase, pps, b.p, t == 5))
    return res


def _leer_corte(c: _Corte, a: Ajustes) -> Optional[tuple[int, int, int]]:
    """Lee la cabecera del corte con esos ajustes. (frame_num, poc_lsb, qp) o None si no cuadra."""
    b = _Bits(c.rbsp)
    b.p = c.pos
    try:
        fn = b.u(a.bits_cuadro)
        if c.idr:
            if fn != 0:
                return None
            if b.ue() > 65535:
                return None
        lsb = b.u(a.bits_poc) if a.poc == 0 else 0
        clase = c.clase
        if clase in (3, 4):
            return None                        # SP/SI: nadie los usa
        n0, n1 = a.refs0, a.refs1
        if clase == 1:
            b.u(1)                             # direct_spatial_mv_pred
        if clase in (0, 1):
            if b.u(1):
                n0 = b.ue() + 1
                if clase == 1:
                    n1 = b.ue() + 1
            if n0 > 32 or n1 > 32:
                return None
            for _lista in range(2 if clase == 1 else 1):
                if b.u(1):
                    for _ in range(33):
                        op = b.ue()
                        if op == 3:
                            break
                        if op > 3:
                            return None
                        if b.ue() > (1 << a.bits_cuadro) + 32:
                            return None
                    else:
                        return None
            if (a.pesos_p and clase == 0) or (a.pesos_b == 1 and clase == 1):
                if b.ue() > 7 or b.ue() > 7:
                    return None
                for n in ((n0, n1) if clase == 1 else (n0,)):
                    for _ in range(n):
                        if b.u(1):
                            if not -128 <= b.se() <= 127 or not -128 <= b.se() <= 127:
                                return None
                        if b.u(1):
                            for _ in range(4):
                                if not -128 <= b.se() <= 127:
                                    return None
        if c.ref:
            if c.idr:
                b.u(2)
            elif b.u(1):
                for _ in range(66):
                    op = b.ue()
                    if op == 0:
                        break
                    if op > 6:
                        return None
                    if op in (1, 2, 3, 6, 4):
                        b.ue()
                    if op == 3:
                        b.ue()
                else:
                    return None
        if a.cabac and clase != 2:
            if b.ue() > 2:
                return None
        qp = a.qp + b.se()
        if not -60 <= qp - a.qp <= 60:
            return None
        if a.desbloqueo:
            d = b.ue()
            if d > 2:
                return None
            if d != 1:
                if not -6 <= b.se() <= 6 or not -6 <= b.se() <= 6:
                    return None
        if a.cabac:
            resto = -b.p % 8
            if b.u(resto) != (1 << resto) - 1:
                return None
        if b.p > b.n - 8:
            return None                        # la cabecera no puede comerse todo el corte
        return fn, lsb, qp
    except _Fin:
        return None


def cabecera_valida(a: Ajustes, nal: bytes) -> bool:
    """La cabecera de este corte se lee bien con estos ajustes? (para no confundir sonido con video)"""
    cs = _cortes([nal])
    return bool(cs) and cs[0].pps_id == a.pps_id and _leer_corte(cs[0], a) is not None


def _puntuar(cortes: list[_Corte], a: Ajustes) -> tuple[int, int]:
    """(cortes que se leen bien, coherencia de frame_num)."""
    bien = 0
    coherencia = 0
    prev = None
    qps = []
    for c in cortes:
        r = _leer_corte(c, a)
        if r is None:
            continue
        bien += 1
        qps.append(r[2])
        if c.primer_mb == 0:
            if prev is not None and not c.idr:
                dif = (r[0] - prev) % (1 << a.bits_cuadro)
                if dif == 1:
                    coherencia += 2
                elif dif == 0:
                    coherencia += 1
                else:
                    coherencia -= 2
            prev = r[0]
    if qps and max(qps) - min(qps) > 40:
        bien //= 2
    return bien, coherencia


def _candidatos(cortes: list[_Corte], cancel=None) -> list[Ajustes]:
    """Ajustes que leen bien todas las cabeceras, ordenados de mas a menos probable."""
    hay_b = any(c.clase == 1 for c in cortes)
    hay_p = any(c.clase == 0 for c in cortes)
    pps_id = max(set(c.pps_id for c in cortes), key=[c.pps_id for c in cortes].count)
    cortes = [c for c in cortes if c.pps_id == pps_id]
    # 1. bits de frame_num: los IDR tienen 0 y en los demas sube de uno en uno
    notas = []
    for n in range(4, 17):
        valores = []
        mal = 0
        for c in cortes:
            b = _Bits(c.rbsp)
            b.p = c.pos
            try:
                v = b.u(n)
            except _Fin:
                mal += 1
                continue
            if c.idr:
                if v:
                    mal += 1
                valores = [0]
            elif c.primer_mb == 0:
                valores.append(v)
        subidas = sum(1 for x, y in zip(valores, valores[1:]) if (y - x) % (1 << n) == 1)
        notas.append((mal, -subidas, n))
    notas.sort()
    bits = [n for _m, _s, n in notas[:3]]
    # 2. todas las combinaciones de lo que cambia la lectura
    pocs = [(2, 0)] + [(0, m) for m in range(4, 17)]
    total = len(cortes)
    vistos: list[tuple[tuple, Ajustes]] = []
    for n in bits:
        for poc, m in pocs:
            if poc == 2 and hay_b:
                continue
            for cabac in (True, False):
                for desb in (True, False):
                    for pp in ((False, True) if hay_p else (False,)):
                        for pb in ((0, 1, 2) if hay_b else (0,)):
                            for r0 in ((1, 2, 3, 4, 5, 6, 8, 16) if (hay_p or hay_b) and (pp or pb == 1) else (1,)):
                                for r1 in ((1, 2) if hay_b and pb == 1 else (1,)):
                                    if cancel is not None:
                                        cancel.comprobar()
                                    a = Ajustes(n, poc, m, cabac, desb, pp, pb, r0, r1, pps_id=pps_id)
                                    bien, coh = _puntuar(cortes, a)
                                    if bien < total * 0.9:
                                        continue
                                    previo = (-bien, not cabac, -coh, not desb, pp, pb, r0, r1, poc != 0, m, n)
                                    vistos.append((previo, a))
    vistos.sort(key=lambda x: x[0])
    return [a for _p, a in vistos]


# --------------------------------------------------------------------------
# ffmpeg como juez
# --------------------------------------------------------------------------

_RE_MB = re.compile(r"(?:error while decoding MB|at|mb) (\d+) (\d+)")


_RE_OCULTOS = re.compile(r"concealing (\d+) DC")


@dataclass
class _Juicio:
    errores: int
    primer_error: Optional[tuple[int, int]]   # (x, y) del primer macrobloque con error
    ocultos: int = 0                          # macrobloques que el decodificador tuvo que inventar


def _decodificar(ffmpeg: str, datos: bytes, extra: Optional[list[str]] = None) -> _Juicio:
    banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    orden = [ffmpeg, "-hide_banner", "-v", "level+info", "-threads", "1", "-f", "h264",
             "-i", "pipe:0", *(extra or []), "-f", "null", "-"]
    try:
        r = subprocess.run(orden, input=datos, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           creationflags=banderas, timeout=120)
    except (subprocess.TimeoutExpired, OSError):
        return _Juicio(10 ** 6, (0, 0))
    errores = []
    ocultos = 0
    for l in r.stderr.decode("utf-8", "replace").splitlines():
        # "corrupt decoded frame" (de ffmpeg, no del decodificador) ya lo cuentan los ocultos
        if "reorder buffer" in l:
            continue
        if l.startswith("[h264 @") and ("[error]" in l or "[warning]" in l or "[fatal]" in l):
            errores.append(l)
        else:
            mt = _RE_OCULTOS.search(l)
            if mt:
                ocultos = max(ocultos, int(mt.group(1)))
    primero = None
    for l in errores:
        mt = _RE_MB.search(l)
        if mt:
            primero = (int(mt.group(1)), int(mt.group(2)))
            break
    if errores and primero is None:
        primero = (0, 0)
    # ffmpeg abre el flujo dos veces (sondeo y decodificacion): cada queja sale repetida
    return _Juicio((len(errores) + 1) // 2, primero, ocultos)


def _flujo(a: Ajustes, nals: list[bytes]) -> bytes:
    return b"".join(b"\0\0\0\1" + n for n in a.cabeceras() + nals)


def _mb_bien(j: _Juicio, ancho_mb: int, alto_mb: int = 2) -> int:
    """Cuantos macrobloques se decodificaron antes del primer error (o antes de que el corte se
    acabara en silencio: lo que falta, ffmpeg lo rellena sin quejarse)."""
    if j.primer_error is None:
        return ancho_mb * alto_mb - j.ocultos
    x, y = j.primer_error
    return y * ancho_mb + x


# Tamaños habituales de camaras y celulares (ancho, alto) en pixeles.
_TAMANOS = [(3840, 2160), (4096, 2160), (2704, 1520), (2704, 2028), (2560, 1440), (1920, 1440),
            (1920, 1080), (1440, 1080), (1280, 960), (1280, 720), (1024, 576), (960, 720), (960, 540),
            (854, 480), (848, 480), (720, 576), (720, 480), (640, 480), (640, 360), (480, 360),
            (480, 270), (352, 288), (320, 240), (320, 180), (176, 144)]


def _visible(mb: int, comunes: Iterable[int]) -> int:
    """Pixeles visibles mas probables para esa cantidad de macrobloques."""
    for v in sorted(set(comunes), reverse=True):
        if mb * 16 - 15 <= v <= mb * 16 and v % 2 == 0:
            return v
    return mb * 16


def _primer_cuadro(cortes: list[_Corte]) -> list[bytes]:
    """Los cortes del primer IDR (con todos sus trozos si va en varios)."""
    for i, c in enumerate(cortes):
        if c.idr and c.primer_mb == 0:
            res = [c.nal]
            for d in cortes[i + 1:]:
                if d.primer_mb == 0:
                    break
                res.append(d.nal)
            return res
    return []


def _grupo(cortes: list[_Corte], max_cuadros: int = 40) -> list[bytes]:
    """El primer IDR y los cuadros que le siguen (hasta max_cuadros)."""
    res = []
    cuadros = 0
    empezado = False
    for c in cortes:
        if not empezado:
            if c.idr and c.primer_mb == 0:
                empezado = True
            else:
                continue
        if c.primer_mb == 0:
            cuadros += 1
            if cuadros > max_cuadros:
                break
        res.append(c.nal)
    return res


class NoSeAdivina(Exception):
    """No se pudo deducir como esta grabado el video."""


@dataclass
class Adivinado:
    ajustes: Ajustes
    cabeceras: list[bytes]
    errores_grupo: int           # errores al decodificar el primer grupo de cuadros (0 = limpio)
    cuadros_grupo: int
    calidad_segura: bool = True  # False: no se pudo comprobar la calidad inicial (imagen quiza mas suave o dura)
    color_seguro: bool = True    # False: no se pudo comprobar el ajuste del color


def adivinar(nals: list[bytes], ffmpeg: str, progreso: Callable[[float, str], None] = lambda f, m: None,
             cancel=None, hilos: int = 6) -> Adivinado:
    """Deduce SPS y PPS de un flujo H.264 (NAL sin prefijo, en orden de decodificacion).

    Lanza NoSeAdivina si no encuentra unos ajustes que decodifiquen sin errores el primer cuadro.
    """
    def comprobar() -> None:
        if cancel is not None:
            cancel.comprobar()

    cortes = _cortes(nals)
    if sum(1 for c in cortes if c.idr) == 0 or len(cortes) < 2:
        raise NoSeAdivina("no hay cuadros completos al principio")
    progreso(0.05, "Deduciendo cómo está grabado el video")
    cands = _candidatos(cortes, cancel)
    if not cands:
        raise NoSeAdivina("las cabeceras de los cuadros no encajan con ningún ajuste conocido")
    if any(c.clase == 1 for c in cortes):
        cands = [replace(a, reorden=4) for a in cands]
    cuadro = _primer_cuadro(cortes)
    ancho_max = 320                                   # macrobloques: 5120 pixeles

    def juzgar(a: Ajustes, nal_list: list[bytes]) -> _Juicio:
        comprobar()
        return _decodificar(ffmpeg, _flujo(a, nal_list))

    with _futuros.ThreadPoolExecutor(max_workers=hilos) as pool:
        # 2a. ajustes de lectura + 8x8 + calidad inicial, con una imagen muy ancha:
        #     cuanto mas lejos llegue sin error, mejor. Se miran como mucho 8 candidatos.
        pruebas = []
        for a in cands[:8]:
            for t8 in (False, True):
                for qp in ((26, 23, 20, 30, 18, 33, 28, 24, 22, 15, 36, 12, 40, 10)
                           if a.cabac else (26,)):
                    pruebas.append(replace(a, t8x8=t8, qp=qp, ancho_mb=ancho_max, alto_mb=2))
        progreso(0.15, "Probando ajustes del video")
        juicios = list(pool.map(lambda a: juzgar(a, cuadro), pruebas))
        puntos = sorted(((_mb_bien(j, ancho_max), -i) for i, j in enumerate(juicios)), reverse=True)
        if puntos[0][0] < 2:
            raise NoSeAdivina("ningún ajuste decodifica el primer cuadro")
        # En imagenes muy lisas un ajuste equivocado puede llegar lejos por casualidad: se prueban
        # los mejores (distintos) hasta que uno de un tamaño con el que el cuadro sale entero.
        finalistas: list[tuple[Ajustes, int]] = []
        vistos = set()
        for llega, menos_i in puntos:
            a = pruebas[-menos_i]
            if llega < 2 or len(finalistas) >= 4:
                break
            # para el primer cuadro (todo I) solo importa lo que cambia la lectura de un corte I
            clave = (a.cabac, a.desbloqueo, a.t8x8, a.qp, a.bits_cuadro, a.poc, a.bits_poc)
            if clave not in vistos:
                vistos.add(clave)
                finalistas.append((a, llega))
        ancho_mb = alto_mb = None
        for mejor, llega in finalistas:
            # afinar la calidad inicial (con CABAC cambia como se lee) alrededor de la mejor
            if mejor.cabac:
                finos = [replace(mejor, qp=q) for q in range(max(0, mejor.qp - 4), min(51, mejor.qp + 4) + 1)]
                fj = list(pool.map(lambda a: juzgar(a, cuadro), finos))
                fp = [(_mb_bien(j, ancho_max), -abs(a.qp - mejor.qp)) for a, j in zip(finos, fj)]
                k = max(range(len(finos)), key=lambda i: fp[i])
                if fp[k][0] >= llega:
                    mejor, llega = finos[k], fp[k][0]
            progreso(0.45, "Buscando el tamaño de la imagen")
            tam = _buscar_tamano(mejor, min(llega, ancho_max), cuadro, pool, juzgar)
            if tam:
                ancho_mb, alto_mb = tam
                break
        if ancho_mb is None:
            raise NoSeAdivina("no se encontró el tamaño de la imagen")
        mejor = replace(mejor, ancho_mb=ancho_mb, alto_mb=alto_mb,
                        ancho=_visible(ancho_mb, [t[0] for t in _TAMANOS] + [t[1] for t in _TAMANOS]),
                        alto=_visible(alto_mb, [t[1] for t in _TAMANOS] + [t[0] for t in _TAMANOS]))
        # 3. con el primer grupo de cuadros: lo que no cambia la lectura de las cabeceras pero si
        #    la de los cuadros (cuantas imagenes de referencia hay por defecto, pesos de los B)
        progreso(0.7, "Comprobando los primeros cuadros")
        grupo = _grupo(cortes)
        cuadros_grupo = sum(1 for c in cortes if c.primer_mb == 0 and c.nal in set(grupo))
        hay_b = any(c.clase == 1 for c in cortes)
        grupos: dict = {}
        for a in [mejor] + cands:
            firma = (a.cabac, a.desbloqueo) + tuple(_leer_corte(c, a) for c in cortes)
            grupos.setdefault(firma, replace(a, t8x8=mejor.t8x8, qp=mejor.qp, ancho_mb=mejor.ancho_mb,
                                             alto_mb=mejor.alto_mb, ancho=mejor.ancho, alto=mejor.alto))
            if len(grupos) >= 4:
                break
        resultados = []
        for a in grupos.values():
            j = juzgar(a, grupo)
            for campo, valores in (("refs0", (1, 2, 3, 4, 5, 6, 8, 16)),
                                   ("refs1", (1, 2, 3) if hay_b else ()),
                                   ("pesos_b", (0, 1) if hay_b else ())):
                if j.errores == 0:
                    break
                prue = [replace(a, **{campo: v}) for v in valores if v != getattr(a, campo)]
                for b, jb in zip(prue, pool.map(lambda x: juzgar(x, grupo), prue)):
                    if jb.errores < j.errores:
                        a, j = b, jb
            resultados.append((j.errores, len(resultados), a))
            if j.errores == 0:
                break
        errores, _i, mejor = min(resultados)
        calidad_segura = True
        if hay_b and mejor.pesos_b == 0:
            # la prediccion ponderada implicita (2) no da errores aunque sobre: se elige la que
            # deja los cuadros B mas parecidos a sus vecinos
            con2 = replace(mejor, pesos_b=2)
            d0, d2 = pool.map(lambda x: _diferencias(ffmpeg, x, grupo), (mejor, con2))
            if d0 and d2 and sum(d2) < sum(d0):
                mejor = con2
        # cuantas imagenes de referencia se guardan: de mas o de menos da errores mas adelante
        progreso(0.8, "Comprobando más cuadros")
        largo = _grupo(cortes, 150)
        prue = [replace(mejor, max_refs=k) for k in range(1, 17)]
        js = list(pool.map(lambda x: juzgar(x, largo), prue))
        k = min(range(len(prue)), key=lambda i: (js[i].errores, i))
        mejor = prue[k]
        errores = js[k].errores
        progreso(0.9, "Afinando la imagen")
        if not mejor.cabac:
            mejor, calidad_segura = _afinar_qp(ffmpeg, mejor, cortes, pool, comprobar)
        croma = _opcion_sei(nals, b"chroma_qp_offset")
        if croma is not None and -12 <= croma <= 12:
            mejor, color_seguro = replace(mejor, croma=croma), True
        else:
            mejor, color_seguro = _afinar_qp(ffmpeg, mejor, cortes, pool, comprobar, plano="u")
        # rango del brillo: en video normal casi nada queda por debajo de 16 ni por encima de 235
        imgs = _cuadros_y(ffmpeg, mejor, cuadro)
        if imgs:
            hist = imgs[0].histogram()
            fuera = (sum(hist[:12]) + sum(hist[244:])) / max(1, sum(hist))
            mejor = replace(mejor, rango_completo=fuera > 0.01)
    progreso(1.0, "Ajustes del video encontrados")
    return Adivinado(mejor, mejor.cabeceras(), errores, cuadros_grupo, calidad_segura, color_seguro)


def _opcion_sei(nals: list[bytes], nombre: bytes) -> Optional[int]:
    """Algunos codificadores (x264 y los programas que lo usan) dejan sus opciones en texto dentro
    de un mensaje SEI: 'chroma_qp_offset=-2 ...'. Si esta, es un dato seguro."""
    patron = re.compile(re.escape(nombre) + rb"=(-?\d+)")
    for n in nals:
        if n and n[0] & 0x1F == 6:
            mt = patron.search(n)
            if mt:
                return int(mt.group(1))
    return None


def _cuadros_y(ffmpeg: str, a: Ajustes, nals: list[bytes], plano: str = "y") -> list:
    """Los cuadros decodificados (un solo plano, sin convertir, a la mitad de tamaño)."""
    from PIL import Image
    banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    w, h = a.ancho_mb * 8, a.alto_mb * 8
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-threads", "1", "-f", "h264", "-i", "pipe:0",
                            "-vf", f"scale={w}:{h},format=yuv444p,extractplanes={plano}", "-f", "rawvideo",
                            "pipe:1"],
                           input=_flujo(replace(a, ancho=0, alto=0), nals), capture_output=True,
                           creationflags=banderas, timeout=300)
    except (subprocess.TimeoutExpired, OSError):
        return []
    return [Image.frombytes("L", (w, h), r.stdout[i * w * h:(i + 1) * w * h])
            for i in range(len(r.stdout) // (w * h))]


def _buscar_tamano(a: Ajustes, x0: int, cuadro: list[bytes], pool, juzgar) -> Optional[tuple[int, int]]:
    """Ancho: donde aparece el primer error en la fila de arriba (con el ancho bueno no hay
    ninguno). Alto: con una imagen muy alta el cuadro se decodifica sin errores y ffmpeg rellena
    ("oculta") los macrobloques que sobran; lo que no rellena es el alto."""
    anchos = [x0] + [w for d in (1, -1, 2, -2, 3, -3) for w in (x0 + d,) if w > 0]
    anchos += [w for w in sorted(set((t[0] + 15) // 16 for t in _TAMANOS)) if w not in anchos]
    altos_max = 300
    for tanda in (anchos[:7], anchos[7:]):
        pruebas = [replace(a, ancho_mb=w, alto_mb=altos_max) for w in tanda]
        for b, j in zip(pruebas, pool.map(lambda x: juzgar(x, cuadro), pruebas)):
            if j.errores or not j.ocultos:
                continue
            hechos = b.ancho_mb * altos_max - j.ocultos
            if hechos <= 0 or hechos % b.ancho_mb:
                continue
            h = hechos // b.ancho_mb
            jj = juzgar(replace(a, ancho_mb=b.ancho_mb, alto_mb=h), cuadro)
            if jj.errores == 0 and jj.ocultos == 0:
                return b.ancho_mb, h
    return None


def _diferencias(ffmpeg: str, a: Ajustes, nals: list[bytes]) -> list[float]:
    """Diferencia media (0-255) entre cada cuadro y el siguiente."""
    from PIL import ImageChops, ImageStat
    imgs = _cuadros_y(ffmpeg, a, nals)
    return [ImageStat.Stat(ImageChops.difference(x, y)).mean[0] for x, y in zip(imgs, imgs[1:])]


def _saturada(img) -> float:
    """Parte de la imagen pegada al negro o al blanco absolutos: en un video normal (brillo de
    16 a 235) casi no hay; con una calidad inicial demasiado alta el decodificador se pasa."""
    hist = img.histogram()
    return (sum(hist[:6]) + sum(hist[250:])) / max(1, sum(hist))


def _saltos(ffmpeg: str, a: Ajustes, nals: list[bytes], claves: list[int], plano: str) -> Optional[float]:
    """Cuanto salta la imagen al llegar a cada cuadro clave, comparado con el cambio normal de
    los cuadros anteriores (media de todos los cuadros clave). None si la imagen sale saturada
    (valor imposible). Lee los cuadros de uno en uno: no guarda el video en memoria."""
    from PIL import Image, ImageChops, ImageStat
    banderas = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    paso = max(2, (a.ancho_mb * 16 + 639) // 640)          # como mucho unos 640 pixeles de ancho
    w, h = a.ancho_mb * 16 // paso, a.alto_mb * 16 // paso
    w, h = w - w % 2, h - h % 2
    proc = subprocess.Popen([ffmpeg, "-hide_banner", "-v", "error", "-threads", "1", "-f", "h264", "-i", "pipe:0",
                             "-vf", f"scale={w}:{h},format=yuv444p,extractplanes={plano}", "-f", "rawvideo",
                             "pipe:1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=banderas)
    escritor = threading.Thread(target=_alimentar, args=(proc, _flujo(replace(a, ancho=0, alto=0), nals)),
                                daemon=True)
    escritor.start()
    difs: list[float] = []
    saturada = 0.0
    previo = None
    try:
        while True:
            datos = proc.stdout.read(w * h)
            if len(datos) < w * h:
                break
            img = Image.frombytes("L", (w, h), datos)
            if plano == "y":
                saturada = max(saturada, _saturada(img))
            if previo is not None:
                difs.append(ImageStat.Stat(ImageChops.difference(previo, img)).mean[0])
            previo = img
    finally:
        proc.stdout.close()
        proc.wait()
        escritor.join(timeout=5)
    if saturada > 0.02:
        return None
    razones = []
    for j in claves:                       # j = numero de cuadro del cuadro clave
        if 4 <= j <= len(difs):
            normal = sum(difs[j - 4:j - 1]) / 3
            razones.append((difs[j - 1] + 0.5) / (normal + 0.5))
    return sum(razones) / len(razones) if razones else None


def _alimentar(proc, datos: bytes) -> None:
    try:
        proc.stdin.write(datos)
    except OSError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass


def _afinar_qp(ffmpeg: str, a: Ajustes, cortes: list[_Corte], pool, comprobar,
               plano: str = "y") -> tuple[Ajustes, bool]:
    """Ajustes que no cambian la lectura, solo la imagen: la calidad inicial sin CABAC (plano "y")
    y el desplazamiento de calidad del color (plano "u"). Con un valor equivocado cada cuadro P
    acumula un poco de error, y al llegar el siguiente cuadro clave (que empieza de cero) la
    imagen da un salto. Se elige el valor con el salto mas pequeño comparado con el movimiento
    normal entre cuadros, de media en todos los cuadros clave de la muestra.
    (False si no hay un segundo cuadro clave o ningun valor destaca.)"""
    campo, defecto, valores = (("qp", 26, list(range(8, 47))) if plano == "y"
                               else ("croma", 0, list(range(-12, 13))))
    claves = [i for i, c in enumerate(cortes) if c.idr and c.primer_mb == 0][:10]
    if len(claves) < 2:
        return replace(a, **{campo: defecto}), False
    fin = claves[-1] + 1
    while fin < len(cortes) and cortes[fin].primer_mb != 0:
        fin += 1
    tramo = cortes[claves[0]:fin]
    numeros = []
    cuadro = -1
    for i, c in enumerate(tramo, claves[0]):
        if c.primer_mb == 0:
            cuadro += 1
        if i in claves[1:]:
            numeros.append(cuadro)
    nals = [c.nal for c in tramo]

    def nota(v: int) -> float:
        comprobar()
        r = _saltos(ffmpeg, replace(a, **{campo: v}), nals, numeros, plano)
        return float("inf") if r is None else r

    # el minimo es estrecho (solo el valor exacto no da salto): se prueban todos
    notas = list(pool.map(nota, valores))
    k = min(range(len(valores)), key=lambda i: notas[i])
    otras = [n for i, n in enumerate(notas) if abs(i - k) > 1]
    # el salto natural (cambio de calidad en cada cuadro clave) es >= 1: se compara lo que sobra
    if notas[k] == float("inf") or (otras and notas[k] - 1 > 0.6 * (min(otras) - 1)):
        # no destaca ninguno: lo mas comun en codificadores de camara (26 y 0)
        return replace(a, **{campo: defecto}), False
    return replace(a, **{campo: valores[k]}), True
