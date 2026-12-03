"""QuickRevive: rescata fotos y videos.

    python app.py              abre la ventana (interfaz web con pywebview)
"""
from __future__ import annotations

import sys
import traceback


def _caja_mensaje(titulo: str, texto: str) -> None:
    """Ventana de aviso de Windows. No depende de pywebview: sirve aunque falte."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texto, titulo, 0x10)      # 0x10 = icono de error
    except Exception:     # noqa: BLE001 - sin Windows o sin escritorio no hay nada mas que hacer
        pass


def _avisar_fallo(texto: str) -> None:
    """Cuenta al usuario por que no se pudo abrir el programa.

    Con consola se escribe ahi. Sin consola (doble clic en Recuperador.bat, que usa
    pythonw) `sys.stderr` no existe y un print se pierde: se muestra una ventana.
    """
    salida = sys.stderr
    if salida is not None:
        try:
            print(texto, file=salida)
            salida.flush()
            return
        except Exception:     # noqa: BLE001
            pass
    _caja_mensaje("QuickRevive no pudo abrirse", texto)


def _abrir() -> int:
    from recuperador.web.app import main as abrir_web
    return abrir_web()


def main() -> int:
    try:
        return _abrir()
    except ImportError as e:
        falta = getattr(e, "name", None) or str(e)
        if str(falta).split(".")[0] == "webview":
            _avisar_fallo("Falta pywebview, la parte del programa que dibuja la ventana.\n\n"
                          "Instálala abriendo una consola y escribiendo:\n"
                          "    python -m pip install pywebview")
        else:
            _avisar_fallo(f"Falta una parte del programa y no se puede abrir ({falta}).\n\n"
                          "Instala lo necesario abriendo una consola en esta carpeta y escribiendo:\n"
                          "    python -m pip install -r requirements.txt\n\n"
                          f"Detalle técnico:\n{traceback.format_exc()}")
        return 1
    except Exception:     # noqa: BLE001 - cualquier fallo al arrancar debe verse, no perderse
        _avisar_fallo("QuickRevive no pudo abrirse por un problema inesperado.\n\n"
                      f"Detalle técnico:\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
