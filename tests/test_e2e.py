"""Prueba de extremo a extremo con los motores REALES (sin dobles).

Todo pasa por el puente de la interfaz web (recuperador.web.puente.Api), con los mismos
datos que manda la página: el trabajo corre en su hilo y los resultados llegan como
eventos, igual que en la ventana. Solo falta la ventana en sí.
"""
from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
for p in (str(RAIZ), str(Path(__file__).resolve().parent)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pytest
from PIL import Image

from recuperador.core import convertir as motor_convertir
from recuperador.core import diagnostico as motor_diagnostico
from recuperador.core.tipos import FALLO, OK, PARCIAL
from recuperador.web import puente
from test_recuperacion import ImagenFat, _con_mbr, hacer_exif, hacer_jpeg, hacer_png


# --------------------------------------------------------------------------
# Utilidades
# --------------------------------------------------------------------------

def _ffmpeg() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        pytest.skip("no hay ffmpeg")


def hacer_avi(ruta: Path, segundos: int = 3) -> bytes:
    """AVI MJPEG con sonido, como los de una camara compacta."""
    r = subprocess.run(
        [_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=d={segundos}:s=160x120:r=10",
         "-f", "lavfi", "-i", f"sine=f=440:d={segundos}", "-c:v", "mjpeg", "-q:v", "4",
         "-c:a", "pcm_s16le", str(ruta)], capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    return ruta.read_bytes()


def decodifica_limpio(ruta: Path) -> bool:
    """El video se reproduce entero sin un solo error."""
    r = subprocess.run([_ffmpeg(), "-v", "error", "-i", str(ruta), "-f", "null", "-"], capture_output=True)
    return r.returncode == 0 and not r.stderr.strip()


def foto_grande(semilla: int = 5) -> bytes:
    """JPEG con dibujo (no ruido) para que cortarla deje una parte visible."""
    im = Image.new("RGB", (640, 480))
    px = im.load()
    for y in range(480):
        for x in range(640):
            px[x, y] = ((x * 3 + semilla * 40) % 256, (y * 2) % 256, (x + y) % 256)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=92)
    return b.getvalue()


def md5(ruta: Path) -> str:
    return hashlib.md5(ruta.read_bytes()).hexdigest()


class _Api(puente.Api):
    """La Api con los avisos a la ventana guardados en una lista."""

    def __init__(self):
        super().__init__()
        self.eventos: list[dict] = []

    def _avisar(self, evento):
        self.eventos.append(evento)

    def correr(self, clase: str, datos: dict, limite: float = 180) -> dict:
        """Empieza un trabajo como lo haría la página y espera a que termine."""
        r = self.empezar(clase, datos)
        assert r["ok"], r
        t = time.monotonic() + limite
        while time.monotonic() < t:
            for e in list(self.eventos):
                if e["trabajo"] == r["trabajo"] and e["tipo"] in ("fin", "cancelado", "fallo"):
                    assert e["tipo"] == "fin", e
                    return e
            time.sleep(0.02)
        raise AssertionError(f"el trabajo {r['trabajo']} no terminó")

    def resultados(self, fin: dict) -> list[dict]:
        """Lo que la página pone en la tabla de resultados de ese trabajo."""
        return [dict(e["resultado"], ruta=Path(e["resultado"]["salida"]) if e["resultado"]["salida"] else None)
                for e in self.eventos if e["trabajo"] == fin["trabajo"] and e["tipo"] == "resultado"]


# --------------------------------------------------------------------------
# (a) Recuperar una tarjeta con el indice destrozado
# --------------------------------------------------------------------------

def test_recuperar_tarjeta_con_indice_corrupto(tmp_path):
    fotos = [hacer_jpeg(201, exif=hacer_exif("2026:11:08 10:05:34", hacer_jpeg(200, 16, 12))),
             hacer_jpeg(202, 200, 150), hacer_jpeg(203)]
    png = hacer_png(204)
    avi = hacer_avi(tmp_path / "origen.avi", 2)

    v = ImagenFat("FAT32", 6000, spc=2)
    cadenas = [v.archivo(f"DSCN000{i}.JPG", f) for i, f in enumerate(fotos)]
    v.archivo("DIBUJO.PNG", png)
    v.archivo("DSCN0009.AVI", avi)
    v.fat[cadenas[0][2]] = 5500          # salto falso a una zona vacia
    v.fat[cadenas[1][1]] = cadenas[1][0]  # ciclo
    imagen = tmp_path / "tarjeta.img"
    imagen.write_bytes(_con_mbr(v.bytes(raiz_basura=True)))   # directorio hecho basura
    antes = md5(imagen)
    salida = tmp_path / "recuperado"

    api = _Api()
    fin = api.correr("recuperar", {"origen": {"imagen": str(imagen)}, "salida": str(salida), "filtro": "todo"})
    res = api.resultados(fin)
    assert sorted(r["tipo"] for r in res) == ["AVI", "JPG", "JPG", "JPG", "PNG"], res
    assert all(r["estado"] == OK for r in res), res
    contenidos = sorted(r["ruta"].read_bytes() for r in res)
    assert contenidos == sorted(fotos + [png, avi])            # byte a byte
    video = next(r["ruta"] for r in res if r["tipo"] == "AVI")
    assert decodifica_limpio(video)
    for r in res:
        if r["tipo"] in ("JPG", "PNG"):
            with Image.open(r["ruta"]) as im:
                im.load()
            assert r["miniatura"].startswith("data:image/jpeg;base64,")
    assert "2026-11-08_100534.JPG" in {r["ruta"].name for r in res}   # nombre sacado de la fecha
    assert fin["resumen"].startswith("4 fotos y 1 video recuperados"), fin["resumen"]
    assert md5(imagen) == antes                                # la tarjeta no se toco
    assert sorted(x.name for x in salida.iterdir()) == sorted(r["ruta"].name for r in res)

    # solo fotos: el video se salta entero y no aparecen fotos falsas de dentro del video
    fin2 = api.correr("recuperar", {"origen": {"imagen": str(imagen)}, "salida": str(tmp_path / "solo_fotos"),
                                    "filtro": "fotos"})
    res2 = api.resultados(fin2)
    assert sorted(r["tipo"] for r in res2) == ["JPG", "JPG", "JPG", "PNG"], res2


# --------------------------------------------------------------------------
# (b) Reparar una foto cortada y un AVI cortado
# --------------------------------------------------------------------------

def test_reparar_foto_y_avi_truncados(tmp_path):
    entrada = tmp_path / "danados"
    entrada.mkdir()
    foto = foto_grande()
    avi = hacer_avi(tmp_path / "entero.avi", 3)
    cortada = entrada / "cortada.jpg"
    cortada.write_bytes(foto[: len(foto) * 6 // 10])
    video = entrada / "cortado.avi"
    video.write_bytes(avi[: len(avi) * 6 // 10])
    sana = entrada / "sana.jpg"
    sana.write_bytes(foto)
    sumas = {r: md5(r) for r in (cortada, video, sana)}

    api = _Api()
    archivos = api.expandir([str(entrada)])         # una carpeta entera, como al arrastrarla
    assert len(archivos) == 3
    fin = api.correr("revisar", {"rutas": [a["ruta"] for a in archivos]})
    d = {ruta: diag for ruta, diag, _error in
         (e["dato"] for e in api.eventos if e["trabajo"] == fin["trabajo"] and e["tipo"] == "elemento")}
    assert d[str(cortada)]["tipo_real"] == "JPG" and not d[str(cortada)]["sano"] and d[str(cortada)]["reparable"]
    assert d[str(video)]["tipo_real"] == "AVI" and not d[str(video)]["sano"] and d[str(video)]["reparable"]
    assert d[str(sana)]["sano"]

    salida = tmp_path / "reparado"
    entradas = [{"ruta": r, "tipo": x["tipo_real"]} for r, x in d.items() if not x["sano"]]   # la sana no se toca
    fin = api.correr("reparar", {"entradas": entradas, "salida": str(salida)})
    res = {r["tipo"]: r for r in api.resultados(fin)}
    assert set(res) == {"JPG", "AVI"}, res
    assert res["JPG"]["estado"] == PARCIAL and res["AVI"]["estado"] == PARCIAL, res
    with Image.open(res["JPG"]["ruta"]) as im:
        im.load()
        assert im.size == (640, 480)
    assert decodifica_limpio(res["AVI"]["ruta"])
    assert "Se recuperaron" in res["AVI"]["detalle"]
    assert res["JPG"]["ruta"].parent == salida and res["AVI"]["ruta"].parent == salida
    assert {r: md5(r) for r in sumas} == sumas          # los originales no se tocaron
    assert sorted(x.name for x in entrada.iterdir()) == ["cortada.jpg", "cortado.avi", "sana.jpg"]
    assert not [x for x in salida.iterdir() if x.name.startswith(".")]   # sin temporales


# --------------------------------------------------------------------------
# (c) Convertir una foto y un video
# --------------------------------------------------------------------------

def test_convertir_foto_y_video(tmp_path):
    foto = tmp_path / "foto.jpg"
    foto.write_bytes(foto_grande(3))
    # el video lleva extension de foto a proposito: manda el contenido
    video = tmp_path / "video_mal_nombrado.jpg"
    video.write_bytes(hacer_avi(tmp_path / "v.avi", 2))
    (tmp_path / "v.avi").unlink()
    sumas = {r: md5(r) for r in (foto, video)}
    assert motor_convertir.es_video(video) and not motor_convertir.es_video(foto)
    salida = tmp_path / "convertido"
    api = _Api()

    def convertir_a(formato: str) -> dict:
        fin = api.correr("convertir", {"rutas": [str(foto), str(video)], "salida": str(salida), "formato": formato})
        res = api.resultados(fin)
        assert len(res) == 2
        return {("bien" if r["estado"] != FALLO else "mal"): r for r in res}

    a_png = convertir_a("PNG")
    assert a_png["bien"]["estado"] == OK and a_png["bien"]["tipo"] == "PNG", a_png
    assert a_png["bien"]["ruta"] == salida / "foto.png"
    with Image.open(a_png["bien"]["ruta"]) as im:
        im.load()
        assert im.format == "PNG" and im.size == (640, 480)
    assert "Es un video" in a_png["mal"]["detalle"] and a_png["mal"]["ruta"] is None

    a_mp4 = convertir_a("MP4")
    assert a_mp4["bien"]["estado"] == OK and a_mp4["bien"]["tipo"] == "MP4", a_mp4
    assert a_mp4["bien"]["ruta"] == salida / "video_mal_nombrado.mp4"
    assert a_mp4["bien"]["ruta"].read_bytes()[4:8] == b"ftyp"
    assert decodifica_limpio(a_mp4["bien"]["ruta"])
    assert "Es una foto" in a_mp4["mal"]["detalle"]

    # repetir no sobrescribe: sale con otro nombre
    de_nuevo = convertir_a("PNG")
    assert de_nuevo["bien"]["ruta"] == salida / "foto_1.png"
    assert {r: md5(r) for r in sumas} == sumas
    assert sorted(x.name for x in salida.iterdir()) == ["foto.png", "foto_1.png", "video_mal_nombrado.mp4"]


# --------------------------------------------------------------------------
# Despachadores (sin ventana)
# --------------------------------------------------------------------------

def test_despacho_por_contenido(tmp_path):
    jpg = tmp_path / "a.avi"                      # foto con extension de video
    jpg.write_bytes(hacer_jpeg(301))
    avi = tmp_path / "b.png"                      # video con extension de foto
    hacer_avi(tmp_path / "t.avi", 1)
    avi.write_bytes((tmp_path / "t.avi").read_bytes())
    texto = tmp_path / "notas.txt"
    texto.write_bytes(b"Esto no es una foto ni un video. " * 50)
    vacio = tmp_path / "vacio.jpg"
    vacio.write_bytes(b"")

    assert motor_diagnostico.clasificar(jpg) == ("foto", "JPG")
    assert motor_diagnostico.clasificar(avi) == ("video", "AVI")
    assert motor_diagnostico.clasificar(texto)[0] == "otro"

    d = motor_diagnostico.diagnosticar(jpg)
    assert d.tipo_real == "JPG" and d.sano
    d = motor_diagnostico.diagnosticar(avi)
    assert d.tipo_real == "AVI" and d.sano
    for raro in (texto, vacio, tmp_path / "no_existe.jpg"):
        d = motor_diagnostico.diagnosticar(raro)
        assert d.tipo_real == "DESCONOCIDO" and not d.sano and not d.reparable and d.problemas

    sal = tmp_path / "sal"
    r = motor_convertir.convertir(jpg, sal, "bmp")
    assert r.estado == OK and r.tipo == "BMP" and r.salida.suffix == ".bmp"
    r = motor_convertir.convertir(avi, sal, "mkv")
    assert r.estado == OK and r.tipo == "MKV" and decodifica_limpio(r.salida)
    for ruta, formato in ((texto, "JPG"), (vacio, "JPG"), (jpg, "DOCX"), (jpg, "MP4"), (avi, "PNG")):
        r = motor_convertir.convertir(ruta, sal, formato)
        assert r.estado == FALLO and r.salida is None and r.detalle, (ruta, formato)
    assert sorted(x.name for x in sal.iterdir()) == ["a.bmp", "b.mkv"]

    from recuperador.core.tipos import Cancelado, Cancelador
    c = Cancelador()
    c.cancelar()
    with pytest.raises(Cancelado):
        motor_convertir.convertir(jpg, sal, "PNG", cancel=c)
