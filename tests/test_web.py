"""Interfaz web (pywebview): el puente con Python, sin abrir ventanas.

La ventana real se prueba aparte (abre una ventana en el escritorio):
    RECUPERADOR_PRUEBA_VENTANA=1 python -m pytest tests/test_web.py -k ventana
"""
from __future__ import annotations

import base64
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

from recuperador.core.tipos import OK
from recuperador.web import puente

RAIZ = Path(__file__).resolve().parents[1]


def _ffmpeg() -> str:
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _video(ruta: Path, dur: float = 2, tam: str = "160x120") -> Path:
    subprocess.run([_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={tam}:rate=30:duration={dur}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-c:v", "mjpeg", "-q:v", "4",
                    "-c:a", "pcm_s16le", str(ruta)], check=True)
    return ruta


class _Api(puente.Api):
    """La Api con los avisos a la ventana guardados en una lista."""
    def __init__(self):
        super().__init__()
        self.eventos: list[dict] = []
        self._ventana = object()

    def _avisar(self, evento):
        self.eventos.append(evento)

    def esperar_fin(self, trabajo: str, limite: float = 120) -> dict:
        t = time.monotonic() + limite
        while time.monotonic() < t:
            for e in self.eventos:
                if e["trabajo"] == trabajo and e["tipo"] in ("fin", "cancelado", "fallo"):
                    return e
            time.sleep(0.05)
        raise AssertionError(f"el trabajo {trabajo} no terminó")


def test_el_puente_no_carga_qt():
    """El programa nuevo no necesita PySide6 (unos 150 MB menos en el instalador)."""
    codigo = ("import sys; import recuperador.web.puente, recuperador.web.app, recuperador.core.vista_previa; "
              "assert 'PySide6' not in sys.modules, 'se cargó Qt'")
    r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_arranque_dice_que_hay_disponible():
    a = _Api().arranque()
    assert set(a) >= {"ia", "ia_video", "tarjeta_grafica", "formatos_imagen", "formatos_video", "ajustes", "administrador"}
    assert a["administrador"] == puente.es_administrador()
    assert "JPG" in a["formatos_imagen"] and "MP4" in a["formatos_video"]


def test_ajustes_se_recuerdan(tmp_path, monkeypatch):
    monkeypatch.setattr(puente, "AJUSTES", tmp_path / "Recuperador" / "ajustes.json")
    api = _Api()
    assert api.guardar_ajuste("mejorar/metodo", "ia") and api.guardar_ajuste("mejorar/salida", "D:\\Mejorados")
    assert _Api().arranque()["ajustes"] == {"mejorar/metodo": "ia", "mejorar/salida": "D:\\Mejorados"}


def test_expandir_carpetas_y_clases(tmp_path):
    (tmp_path / "sub").mkdir()
    Image.new("RGB", (8, 8)).save(tmp_path / "sub" / "a.jpg")
    _video(tmp_path / "b.avi", dur=0.5)
    (tmp_path / "c.txt").write_text("x")
    filas = {f["nombre"]: f for f in _Api().expandir([str(tmp_path)])}
    assert filas["a.jpg"]["clase"] == "foto" and filas["b.avi"]["clase"] == "video" and filas["c.txt"]["clase"] == "otro"
    assert filas["b.avi"]["tam"] > 0 and filas["b.avi"]["tam_legible"]


def test_convertir_avisa_cada_resultado_y_el_final(tmp_path):
    origen = tmp_path / "foto.png"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(origen)
    antes = origen.read_bytes()
    api = _Api()
    r = api.empezar("convertir", {"rutas": [str(origen)], "salida": str(tmp_path / "out"), "formato": "JPG"})
    assert r["ok"]
    fin = api.esperar_fin(r["trabajo"])
    assert fin["tipo"] == "fin" and "1 foto" in fin["resumen"]
    res = [e["resultado"] for e in api.eventos if e["tipo"] == "resultado"]
    assert len(res) == 1 and res[0]["estado"] == OK and res[0]["clase"] == "foto"
    assert Path(res[0]["salida"]).is_file() and Path(res[0]["salida"]).parent == tmp_path / "out"
    assert res[0]["miniatura"].startswith("data:image/jpeg;base64,")
    assert origen.read_bytes() == antes                    # el original sigue ahí, intacto
    assert any(e["tipo"] == "progreso" for e in api.eventos)


def test_no_deja_dos_trabajos_a_la_vez_y_se_puede_cancelar(tmp_path, monkeypatch):
    api = _Api()
    soltar = threading.Event()

    def lento(ctx, rutas, salida, formato):
        while not soltar.is_set():
            ctx.cancel.comprobar()
            time.sleep(0.02)

    monkeypatch.setattr(puente.trabajos, "trabajo_convertir", lento)
    r1 = api.empezar("convertir", {"rutas": [], "salida": str(tmp_path), "formato": "JPG"})
    r2 = api.empezar("mejorar", {"rutas": [], "salida": str(tmp_path), "opciones": {}})
    assert r1["ok"] and not r2["ok"] and "en curso" in r2["mensaje"]
    # revisar archivos es ligero: sí se puede mientras tanto
    assert api.empezar("revisar", {"rutas": []})["ok"]
    assert api.cancelar(r1["trabajo"])
    assert api.esperar_fin(r1["trabajo"])["tipo"] == "cancelado"
    assert api.empezar("mejorar", {"rutas": [], "salida": str(tmp_path), "opciones": {}})["ok"]


def test_dos_clics_a_la_vez_no_lanzan_dos_trabajos(tmp_path, monkeypatch):
    """La comprobación de «trabajo en curso» y el alta del trabajo van en un solo paso."""
    api = _Api()
    soltar = threading.Event()

    def lento(ctx, rutas, salida, formato):
        while not soltar.is_set():
            ctx.cancel.comprobar()
            time.sleep(0.02)

    monkeypatch.setattr(puente.trabajos, "trabajo_convertir", lento)
    preparar = api._preparar

    def preparar_lento(clase, datos):     # abre la ventana entre «¿hay otro?» y «apúntalo»
        r = preparar(clase, datos)
        time.sleep(0.2)
        return r

    monkeypatch.setattr(api, "_preparar", preparar_lento)
    barrera = threading.Barrier(2)
    respuestas: list[dict] = []

    def clic():
        barrera.wait()
        respuestas.append(api.empezar("convertir", {"rutas": [], "salida": str(tmp_path), "formato": "JPG"}))

    hilos = [threading.Thread(target=clic) for _ in range(2)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    try:
        assert sorted(r["ok"] for r in respuestas) == [False, True]
    finally:
        soltar.set()
        for r in respuestas:
            if r["ok"]:
                api.esperar_fin(r["trabajo"])


def test_los_trabajos_terminados_no_se_acumulan(tmp_path):
    api = _Api()
    for _ in range(3):
        r = api.empezar("revisar", {"rutas": []})
        api.esperar_fin(r["trabajo"])
    t = time.monotonic() + 5
    while api._trabajos and time.monotonic() < t:
        time.sleep(0.02)
    assert api._trabajos == {}
    assert not api.cancelar(r["trabajo"])      # ya terminó: no hay nada que cancelar


def test_revisar_manda_el_diagnostico(tmp_path):
    malo = tmp_path / "roto.jpg"
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 120, 200)).save(buf, "JPEG")
    malo.write_bytes(buf.getvalue()[: len(buf.getvalue()) // 2])
    api = _Api()
    r = api.empezar("revisar", {"rutas": [str(malo)]})
    api.esperar_fin(r["trabajo"])
    ruta, diag, error = next(e["dato"] for e in api.eventos if e["tipo"] == "elemento")
    assert ruta == str(malo) and error is None and diag["tipo_real"] == "JPG" and diag["sano"] is False


def test_vista_previa_al_tamano_final(tmp_path):
    video = _video(tmp_path / "v.avi", dur=2)
    api = _Api()
    v = api.vista_previa(str(video), {"resolucion": "1080p", "metodo": "clasico"}, 1.0)
    assert v["ok"] and (v["ancho"], v["alto"]) == (1440, 1080)
    # el original es más chico que la salida: la interfaz sabe que sí se agranda
    assert (v["ancho_original"], v["alto_original"]) == (160, 120)
    for clave in ("antes", "despues"):
        datos = base64.b64decode(v[clave].split(",", 1)[1])
        assert Image.open(io.BytesIO(datos)).size == (1440, 1080)
    assert video.stat().st_size > 0
    malo = api.vista_previa(str(tmp_path / "no_existe.avi"), {"metodo": "clasico"})
    assert not malo["ok"] and malo["mensaje"]


def test_miniatura_e_informacion_de_video(tmp_path):
    video = _video(tmp_path / "v.avi", dur=1)
    api = _Api()
    info = api.info_video(str(video))
    assert (info["ancho"], info["alto"]) == (160, 120) and abs(info["duracion"] - 1) < 0.2
    mini = api.miniatura(str(video), 0.5, 80)
    assert Image.open(io.BytesIO(base64.b64decode(mini.split(",", 1)[1]))).size == (80, 60)


def test_la_interfaz_esta_compilada():
    """El instalador y `python -m recuperador.web.app` necesitan la interfaz ya compilada."""
    index = RAIZ / "recuperador" / "web" / "estatico" / "index.html"
    assert index.is_file(), "compila con: npm --prefix interfaz run build"
    texto = index.read_text(encoding="utf-8")
    assert 'lang="es"' in texto and "./assets/" in texto


@pytest.mark.skipif(os.environ.get("RECUPERADOR_PRUEBA_VENTANA") != "1", reason="abre una ventana en el escritorio")
def test_ventana_real_carga_la_interfaz():
    import webview
    from recuperador.web import app
    visto = {}

    def prueba(v):
        def correr():
            time.sleep(2)
            visto["secciones"] = v.evaluate_js("document.querySelectorAll('.riel button').length")
            visto["api"] = v.evaluate_js("!!(window.pywebview && window.pywebview.api)")
            v.destroy()
        threading.Thread(target=correr, daemon=True).start()

    app.crear(prueba)
    webview.start(gui="edgechromium", private_mode=True)
    assert visto == {"secciones": 4, "api": True}


def test_app_py_abre_la_interfaz_web(monkeypatch):
    import app as lanzador
    from recuperador.web import app as web
    abiertas = []
    monkeypatch.setattr(web, "main", lambda: abiertas.append("web") or 0)
    monkeypatch.setattr(sys, "argv", ["app.py"])
    assert lanzador.main() == 0
    assert abiertas == ["web"]


def test_app_py_no_carga_qt():
    r = subprocess.run([sys.executable, "-c", "import sys, app; assert 'PySide6' not in sys.modules"],
                       cwd=RAIZ, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_fallo_al_arrancar_con_consola_se_escribe_ahi(monkeypatch, capsys):
    import app as lanzador
    cajas = []
    monkeypatch.setattr(lanzador, "_caja_mensaje", lambda titulo, texto: cajas.append(texto))

    def falta():
        raise ImportError("No module named 'webview'", name="webview")
    monkeypatch.setattr(lanzador, "_abrir", falta)
    assert lanzador.main() == 1
    assert "Falta pywebview" in capsys.readouterr().err and not cajas


def test_fallo_inesperado_al_arrancar_se_muestra(monkeypatch):
    import app as lanzador
    cajas = []
    monkeypatch.setattr(lanzador, "_caja_mensaje", lambda titulo, texto: cajas.append(texto))
    monkeypatch.setattr(sys, "stderr", None)                   # asi arranca pythonw

    def explota():
        raise RuntimeError("algo raro al construir la ventana")
    monkeypatch.setattr(lanzador, "_abrir", explota)
    assert lanzador.main() == 1
    assert len(cajas) == 1 and "algo raro al construir la ventana" in cajas[0]

    def falta_otra():
        raise ImportError("No module named 'PIL'", name="PIL")
    monkeypatch.setattr(lanzador, "_abrir", falta_otra)
    assert lanzador.main() == 1
    assert "pip install -r requirements.txt" in cajas[1]


def test_falta_pywebview_lo_explica(monkeypatch):
    import app as lanzador
    cajas = []
    monkeypatch.setattr(lanzador, "_caja_mensaje", lambda titulo, texto: cajas.append(texto))
    monkeypatch.setattr(sys, "stderr", None)

    def falta():
        raise ImportError("No module named 'webview'", name="webview")
    monkeypatch.setattr(lanzador, "_abrir", falta)
    assert lanzador.main() == 1 and "pip install pywebview" in cajas[0]


def test_mientras_trabaja_el_equipo_no_se_suspende(tmp_path, monkeypatch):
    from recuperador.servicio import energia
    estados = []
    monkeypatch.setattr(energia, "_poner", lambda e: estados.append(e) or True)
    api = _Api()
    seguir = threading.Event()

    def lento(ctx, rutas, salida, formato):
        seguir.wait(5)

    monkeypatch.setattr(puente.trabajos, "trabajo_convertir", lento)
    r = api.empezar("convertir", {"rutas": [], "salida": str(tmp_path), "formato": "JPG"})
    time.sleep(0.2)
    assert estados == [energia.ES_CONTINUOUS | energia.ES_SYSTEM_REQUIRED]
    seguir.set()
    api.esperar_fin(r["trabajo"])
    assert estados[-1] == energia.ES_CONTINUOUS          # al terminar, Windows vuelve a lo normal
    estados.clear()
    api.esperar_fin(api.empezar("revisar", {"rutas": []})["trabajo"])
    assert estados == []                                  # revisar es corto: no hace falta


def test_mejorar_solo_un_tramo_desde_la_interfaz(tmp_path):
    video = _video(tmp_path / "v.avi", dur=3)
    api = _Api()
    r = api.empezar("mejorar", {"rutas": [str(video)], "salida": str(tmp_path / "out"),
                                "opciones": {"resolucion": "igual", "metodo": "clasico"},
                                "tramos": {str(video): [1.0, 2.2]}})
    assert api.esperar_fin(r["trabajo"])["tipo"] == "fin"
    res = next(e["resultado"] for e in api.eventos if e["tipo"] == "resultado")
    assert res["estado"] == OK and res["detalle"].startswith("Solo el tramo de 0:01 a 0:02.")
    assert Path(res["salida"]).name == "v_mejorado_0m01-0m02.mp4"


def test_avisa_a_windows_al_terminar_un_trabajo_largo(tmp_path, monkeypatch):
    from recuperador.web import aviso_windows as aw
    al_terminar = aw.al_terminar
    llamadas = []
    monkeypatch.setattr(puente.aviso_windows, "al_terminar", lambda clase, ev, seg: llamadas.append((clase, ev["tipo"])))
    monkeypatch.setattr(puente.trabajos, "trabajo_convertir", lambda ctx, rutas, salida, formato: None)
    api = _Api()
    api.esperar_fin(api.empezar("convertir", {"rutas": [], "salida": str(tmp_path), "formato": "JPG"})["trabajo"])
    api.esperar_fin(api.empezar("revisar", {"rutas": []})["trabajo"])
    time.sleep(0.1)
    assert llamadas == [("convertir", "fin")]            # revisar no avisa

    # la decisión: solo si fue largo y la ventana no está al frente
    avisos = []
    monkeypatch.setattr(aw, "ventana", lambda: 123)
    monkeypatch.setattr(aw, "parpadear", lambda h: True)
    monkeypatch.setattr(aw, "notificar", lambda t, x, problema, hwnd: avisos.append((t, x, problema)) or True)
    monkeypatch.setattr(aw, "al_frente", lambda h: False)
    fin = {"tipo": "fin", "resumen": "2 videos mejorados"}
    assert not al_terminar("mejorar", fin, 5)                       # corto
    assert al_terminar("mejorar", fin, 600)
    assert al_terminar("reparar", {"tipo": "fallo", "mensaje": "Sin espacio"}, 600)
    assert not al_terminar("mejorar", {"tipo": "cancelado"}, 600)   # lo canceló el usuario: ya sabe
    monkeypatch.setattr(aw, "al_frente", lambda h: True)
    assert not al_terminar("mejorar", fin, 600)                     # está mirando la ventana
    assert avisos == [("La mejora de videos terminó", "2 videos mejorados", False),
                      ("La reparación no se pudo terminar", "Sin espacio", True)]


def test_mejorar_fotos_y_su_vista_previa(tmp_path):
    foto = tmp_path / "vieja.jpg"
    Image.new("RGB", (320, 240), (120, 80, 40)).save(foto, quality=90)
    api = _Api()
    v = api.vista_previa(str(foto), {"resolucion": "1080p", "metodo": "clasico"})
    assert v["ok"] and (v["ancho"], v["alto"]) == (1440, 1080) and v["duracion"] == 0
    assert (v["ancho_original"], v["alto_original"]) == (320, 240)
    # una foto que ya llega al tamaño final no se agranda: la interfaz avisa que la IA no actúa
    grande = tmp_path / "grande.jpg"
    Image.new("RGB", (2000, 1200), (120, 80, 40)).save(grande, quality=90)
    g = api.vista_previa(str(grande), {"resolucion": "1080p", "metodo": "clasico"})
    assert g["ok"] and g["ancho_original"] >= g["ancho"] and g["alto_original"] >= g["alto"]
    r = api.empezar("mejorar", {"rutas": [str(foto)], "salida": str(tmp_path / "out"),
                                "opciones": {"resolucion": "1080p", "metodo": "clasico"}})
    assert api.esperar_fin(r["trabajo"])["tipo"] == "fin"
    res = next(e["resultado"] for e in api.eventos if e["tipo"] == "resultado")
    assert res["estado"] == OK and Path(res["salida"]).name == "vieja_mejorada.jpg"
