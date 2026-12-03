# PyInstaller (carpeta, no un solo .exe: abre al instante y el antivirus no lo frena).
#   python -m PyInstaller --noconfirm --distpath build/dist --workpath build/obra empaquetado/Recuperador.spec
# Deja build/dist/QuickRevive/QuickRevive.exe. Antes: npm --prefix interfaz run build
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

RAIZ = Path(SPECPATH).parent
ESTATICO = RAIZ / "recuperador" / "web" / "estatico"
assert (ESTATICO / "index.html").is_file(), "Falta compilar la interfaz: npm --prefix interfaz run build"

datos = [
    (str(ESTATICO), "recuperador/web/estatico"),
    (str(RAIZ / "modelos"), "modelos"),
] + collect_data_files("imageio_ffmpeg", includes=["binaries/*"]) + collect_data_files("webview")

a = Analysis(
    [str(RAIZ / "empaquetado" / "entrada.py")],
    pathex=[str(RAIZ)],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=datos,
    hiddenimports=["clr", "recuperador.web.app"],
    excludes=["PySide6", "shiboken6", "tkinter", "matplotlib", "pytest", "IPython",
              "torch", "scipy", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="QuickRevive", console=False,
          icon=str(RAIZ / "empaquetado" / "quickrevive.ico"), version=str(RAIZ / "empaquetado" / "version.txt"),
          upx=False, uac_admin=True)   # siempre como administrador (leer tarjetas directo)
coll = COLLECT(exe, a.binaries, a.datas, name="QuickRevive", upx=False)
