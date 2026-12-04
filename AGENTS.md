# Instructions for AI agents · Instrucciones para agentes

For any coding agent working in this repository (Claude Code, Codex, Copilot, Cursor…).
*Para cualquier agente que trabaje en este repositorio. Las reglas valen igual en español.*

## What this is

QuickRevive: a Windows desktop app (Python + pywebview, React UI) that rescues photos and
videos from damaged SD cards, repairs files that do not open, converts them and enhances old
video. Overview: [README.en.md](README.en.md). How each part works and how it was measured:
[docs/en/README.md](docs/en/README.md) (Spanish originals in `docs/articulos/`).

| Path | What |
|---|---|
| `recuperador/core/` | Engine: card imaging (`discos`), file systems (`sistema_archivos`), carving and recovery (`recuperacion`, `firmas`), JPEG reassembly (`reensamblar_jpeg`), JPEG/video repair, enhancement |
| `recuperador/servicio/` | Jobs (recover, repair, convert, enhance) with no window code |
| `recuperador/web/` | pywebview window and the JS bridge (`puente.py`) to the UI |
| `interfaz/` | React + Vite UI (`npm run build` → `recuperador/web/estatico/`) |
| `tests/` | pytest suite; builds synthetic cards and files in memory |
| `experimentos/` | Reproducible experiments behind the numbers in the docs (CSV results only) |
| `empaquetado/` | PyInstaller spec and Inno Setup installer |

## Hard rules

1. **Originals are read-only.** The card, its `.img` copy and the user's files are opened
   only for reading. Never write to a source.
2. **No network.** The app never uploads or downloads anything at runtime. Do not add
   telemetry, update checks, model downloads or any network call.
3. **Never report OK without verifying.** A file is OK only if it fully decodes and nothing
   suggests it is mixed with another file. When in doubt, PARCIAL (partial) with a warning.
   A false OK is worse than a missing file.
4. **No personal data in the repo.** `imagen/`, `recuperado/`, `reparado/`, `*.img` are
   ignored on purpose. Tests and experiments use synthetic data; real card images may be read
   locally, but only numbers go into the repo — never photos, videos, faces or file names
   from a real card.
5. **No secrets** in commits.
6. **Every bug fix gets a test** that fails without the fix.
7. **Claims in the docs must be backed** by code, a test or an experiment CSV. If you change
   behavior or a number, update the doc (Spanish original and its English translation).

## Conventions

- Code, identifiers, comments, UI text and user-facing messages are in **Spanish**. Keep it so.
- Docs: Spanish in `docs/articulos/`, English in `docs/en/`; keep both in step.
- Public texts (README, GitHub About) stay short and plain.

## Commands

```powershell
python -m pip install -r requirements.txt
python -m pytest -q            # full suite, ~8 min
python -m pytest tests/test_reensamblar_jpeg.py -q
python app.py                  # run the app
```

UI: `cd interfaz; npm install; npm run build`.
