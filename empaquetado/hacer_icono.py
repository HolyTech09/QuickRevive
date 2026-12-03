"""Dibuja el icono de QuickRevive: un cuadro de película con un latido (el video vuelve a la vida),
en la paleta coral de la app. Deja empaquetado/quickrevive.ico (16-256 px), quickrevive.png y
una copia para la interfaz (interfaz/public/quickrevive.png).

    python empaquetado/hacer_icono.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

AQUI = Path(__file__).resolve().parent
FONDO = ((0x2a, 0x1d, 0x1f), (0x6e, 0x2a, 0x35))   # carbón a vino, en diagonal
MARCO = (0xff, 0xf1, 0xea, 255)
LATIDO = (0xff, 0x7a, 0x52, 255)                     # = --acento de la interfaz


def dibujar(t: int) -> Image.Image:
    T = max(t * 4, 512)                     # se dibuja grande y se reduce: bordes suaves
    a, b = FONDO
    degradado = Image.new("RGB", (T, T))
    px = degradado.load()
    for y in range(T):
        for x in range(T):
            k = (x + y) / (2 * T)
            px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))
    mascara = Image.new("L", (T, T), 0)
    ImageDraw.Draw(mascara).rounded_rectangle((0, 0, T - 1, T - 1), radius=int(T * 0.22), fill=255)
    im = Image.new("RGBA", (T, T), (0, 0, 0, 0))
    im.paste(degradado, mask=mascara)
    d = ImageDraw.Draw(im)
    chico = t <= 24                          # en 16-24 px: sin perforaciones y trazos más gruesos
    d.rounded_rectangle((T * 0.18, T * 0.24, T * 0.82, T * 0.76), radius=int(T * 0.07), outline=MARCO,
                        width=int(T * (0.08 if chico else 0.055)))
    if not chico:
        for i in range(5):
            x = T * (0.26 + i * 0.12)
            d.rectangle((x, T * 0.17, x + T * 0.05, T * 0.21), fill=MARCO)
            d.rectangle((x, T * 0.79, x + T * 0.05, T * 0.83), fill=MARCO)
    y = 0.52
    puntos = [(0.12, y), (0.34, y), (0.42, y - 0.16), (0.52, y + 0.20), (0.60, y - 0.30), (0.68, y), (0.88, y)]
    d.line([(x * T, v * T) for x, v in puntos], fill=LATIDO, width=int(T * (0.09 if chico else 0.065)),
           joint="curve")
    return im.resize((t, t), Image.LANCZOS)


if __name__ == "__main__":
    tam = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    grande = dibujar(256)
    grande.save(AQUI / "quickrevive.ico", sizes=[(t, t) for t in tam],
                append_images=[dibujar(t) for t in tam[:-1]])
    grande.save(AQUI / "quickrevive.png")
    dibujar(64).save(AQUI.parent / "interfaz" / "public" / "quickrevive.png")
    print("listo")
