"""Avisos de Windows cuando termina un trabajo largo y la ventana no está al frente:
una notificación (la burbuja del área de notificación, que Windows 10/11 muestra como aviso)
y el botón de la barra de tareas parpadeando hasta que se vuelve a la ventana.

Solo ctypes: sin paquetes extra ni registrar la app. Si algo falla, no pasa nada.
"""
from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes as w

TITULO_VENTANA = "QuickRevive"
MINIMO_SEGUNDOS = 30          # trabajos más cortos no avisan: el usuario sigue mirando


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", w.HICON)]


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("hwnd", w.HWND), ("dwFlags", w.DWORD), ("uCount", w.UINT),
                ("dwTimeout", w.DWORD)]


NIM_ADD, NIM_DELETE = 0, 2
NIF_ICON, NIF_TIP, NIF_INFO = 0x2, 0x4, 0x10
NIIF_INFO, NIIF_WARNING, NIIF_LARGE_ICON = 0x1, 0x2, 0x20
FLASHW_ALL, FLASHW_TIMERNOFG = 0x3, 0xC


def ventana() -> int:
    if sys.platform != "win32":
        return 0
    return ctypes.windll.user32.FindWindowW(None, TITULO_VENTANA) or 0


def al_frente(hwnd: int) -> bool:
    return bool(hwnd) and ctypes.windll.user32.GetForegroundWindow() == hwnd


def _icono() -> int:
    try:
        return ctypes.windll.shell32.ExtractIconW(0, sys.executable, 0) or 0
    except Exception:       # noqa: BLE001
        return 0


def notificar(titulo: str, texto: str, problema: bool = False, hwnd: int = 0, quitar_en: float = 12.0) -> bool:
    """Muestra el aviso; el icono temporal se quita solo después de `quitar_en` segundos."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = hwnd or ventana()
        if not hwnd:
            return False
        icono = _icono()
        d = _NOTIFYICONDATAW()
        d.cbSize = ctypes.sizeof(d)
        d.hWnd, d.uID = hwnd, 0x5EC
        d.uFlags = NIF_ICON | NIF_TIP | NIF_INFO
        d.hIcon = icono
        d.szTip = TITULO_VENTANA
        d.szInfoTitle = titulo[:63]
        d.szInfo = texto[:255]
        d.dwInfoFlags = (NIIF_WARNING if problema else NIIF_INFO) | (NIIF_LARGE_ICON if icono else 0)
        shell = ctypes.windll.shell32
        if not shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(d)):
            return False

        def quitar() -> None:
            shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(d))
        t = threading.Timer(quitar_en, quitar)
        t.daemon = True
        t.start()
        return True
    except Exception:       # noqa: BLE001 - es solo un aviso
        return False


def parpadear(hwnd: int = 0) -> bool:
    """El botón de la barra de tareas parpadea hasta que el usuario vuelve a la ventana."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = hwnd or ventana()
        f = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 0, 0)
        return bool(hwnd) and bool(ctypes.windll.user32.FlashWindowEx(ctypes.byref(f)) or True)
    except Exception:       # noqa: BLE001
        return False


NOMBRES = {"recuperar": "La recuperación", "reparar": "La reparación", "convertir": "La conversión",
           "mejorar": "La mejora de videos"}


def al_terminar(clase: str, evento: dict, segundos: float) -> bool:
    """Decide si avisar (trabajo largo y ventana en segundo plano) y avisa. Devuelve si avisó."""
    if clase not in NOMBRES or segundos < MINIMO_SEGUNDOS:
        return False
    hwnd = ventana()
    if not hwnd or al_frente(hwnd):
        return False
    tipo = evento.get("tipo")
    if tipo == "fin":
        titulo = f"{NOMBRES[clase]} terminó"
        texto = evento.get("resumen") or "Listo. Abre QuickRevive para ver el resultado."
    elif tipo == "fallo":
        titulo = f"{NOMBRES[clase]} no se pudo terminar"
        texto = evento.get("mensaje") or "Abre QuickRevive para ver qué pasó."
    else:
        return False
    parpadear(hwnd)
    return notificar(titulo, texto, problema=tipo == "fallo", hwnd=hwnd)
