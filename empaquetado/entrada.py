"""Punto de entrada del ejecutable (QuickRevive.exe). Sin consola: si algo falla al abrir,
lo dice en una ventana de Windows en vez de cerrarse en silencio."""
from __future__ import annotations

import sys
import traceback


def _aviso(texto: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, texto, "QuickRevive no pudo abrirse", 0x10)
    except Exception:       # noqa: BLE001
        pass


def _autoprueba(destino: str) -> int:
    """QuickRevive.exe --autoprueba informe.json: comprueba que el ejecutable trae todo lo que
    necesita (sin abrir ventana). Lo usa la comprobación del empaquetado."""
    import json
    informe = {}
    try:
        import imageio_ffmpeg
        import onnxruntime
        from recuperador.core import mejorar_ia, mejorar_vsr, vista_previa
        from recuperador.web import app
        from recuperador.web.puente import Api
        informe["ffmpeg"] = imageio_ffmpeg.get_ffmpeg_exe()
        informe["ia"] = mejorar_ia.motivo_no_disponible() or "lista"
        informe["ia_video"] = mejorar_vsr.motivo_no_disponible() or "lista"
        informe["proveedores"] = onnxruntime.get_available_providers()
        informe["interfaz"] = (app.ESTATICO / "index.html").is_file()
        informe["arranque"] = sorted(Api().arranque())
        if len(sys.argv) > 3:          # y un trabajo de verdad: vista previa con IA de un video
            v = Api().vista_previa(sys.argv[3], {"metodo": "ia", "resolucion": "1080p"}, 1.0)
            informe["vista_previa"] = {k: v.get(k) for k in ("ok", "ancho", "alto", "tardo", "mensaje")}
        informe["qt"] = "PySide6" in sys.modules
        _ = vista_previa
    except Exception:       # noqa: BLE001
        informe["error"] = traceback.format_exc()
    with open(destino, "w", encoding="utf-8") as f:
        json.dump(informe, f, ensure_ascii=False, indent=1)
    return 0 if "error" not in informe else 1


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--autoprueba":
        return _autoprueba(sys.argv[2])
    try:
        from recuperador.web.app import main as abrir
        return abrir()
    except Exception as e:  # noqa: BLE001
        detalle = "".join(traceback.format_exception(e))[-1500:]
        if "WebView2" in detalle or "EdgeChromium" in detalle:
            _aviso("Falta Microsoft Edge WebView2, que Windows usa para mostrar la ventana.\n\n"
                   "Instálalo desde la página de Microsoft («WebView2 Runtime») y vuelve a abrir el programa.")
        else:
            _aviso(f"Ocurrió un error al abrir el programa:\n\n{e}\n\n{detalle}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
