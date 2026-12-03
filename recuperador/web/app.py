"""Ventana de escritorio de QuickRevive: la interfaz web (recuperador/web/estatico) dentro de
una ventana nativa de Windows (pywebview + WebView2). La lógica es la de siempre, en Python.

    python -m recuperador.web.app            la app
    RECUPERADOR_DEV=1 ...                    usa el servidor de desarrollo de interfaz/ (npm run dev)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .puente import Api

ESTATICO = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2])) / "recuperador" / "web" / "estatico" \
    if getattr(sys, "frozen", False) else Path(__file__).resolve().parent / "estatico"
FONDO = "#171414"


def _registrar_soltar(ventana, api: Api) -> None:
    """Archivos soltados desde el Explorador: el navegador no da la ruta completa, pywebview sí."""
    from webview.dom import DOMEventHandler

    def al_soltar(e) -> None:
        archivos = (e.get("dataTransfer") or {}).get("files") or []
        rutas = [f.get("pywebviewFullPath") for f in archivos if f.get("pywebviewFullPath")]
        if rutas:
            api._avisar({"trabajo": "", "tipo": "soltar", "rutas": rutas})

    ventana.dom.document.events.drop += DOMEventHandler(al_soltar, prevent_default=True, stop_propagation=True)


def _barra_oscura(titulo: str = "QuickRevive") -> None:
    """Barra de título oscura (Windows 10 2004+ / 11), a juego con la interfaz."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = ctypes.windll.user32.FindWindowW(None, titulo)
        si = ctypes.c_int(1)
        for atributo in (20, 19):       # DWMWA_USE_IMMERSIVE_DARK_MODE (y su número viejo)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, atributo, ctypes.byref(si), ctypes.sizeof(si)) == 0:
                break
        color = ctypes.c_int(0x00141417)    # DWMWA_CAPTION_COLOR (0x00BBGGRR) = #171414 (Windows 11)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(color), ctypes.sizeof(color))
    except Exception:           # noqa: BLE001 - es solo estética
        pass


def crear(prueba=None):
    """Crea la ventana. `prueba(ventana)` corre al cargar (lo usan las pruebas automáticas)."""
    import webview
    api = Api()
    dev = os.environ.get("RECUPERADOR_DEV") == "1"
    url = "http://localhost:5173" if dev else str(ESTATICO / "index.html")
    if not dev and not (ESTATICO / "index.html").is_file():
        raise FileNotFoundError(f"Falta la interfaz compilada en {ESTATICO}. Compílala con: npm --prefix interfaz run build")
    ventana = webview.create_window("QuickRevive", url, js_api=api, width=1360, height=860, min_size=(1100, 700),
                                    background_color=FONDO, text_select=False)
    api._poner_ventana(ventana)

    def al_cargar() -> None:
        _barra_oscura()
        try:
            _registrar_soltar(ventana, api)
        except Exception:       # noqa: BLE001 - sin soltar archivos la app sigue sirviendo
            pass
        if prueba is not None:
            prueba(ventana)

    ventana.events.loaded += al_cargar

    def al_cerrar() -> None:
        api.cancelar()          # que ningún trabajo quede escribiendo a medias

    ventana.events.closing += al_cerrar
    return ventana


def main() -> int:
    import webview
    crear()
    webview.start(gui="edgechromium", debug=os.environ.get("RECUPERADOR_DEV") == "1",
                  private_mode=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
