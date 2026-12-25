"""Genera conga_core/mapfont.py: letras de los nombres de habitación en la imagen del mapa.

Uso (necesita Pillow; Clean Assistant no): python tools/make_mapfont.py DejaVuSans-Bold.ttf
Cada letra se guarda como alfa de 4 bits; el programa las pinta sin dependencias."""
import base64, os, struct, sys, zlib
from PIL import Image, ImageDraw, ImageFont

SIZE = 30
CHARS = ([chr(c) for c in range(0x20, 0x7F)] + [chr(c) for c in range(0xA1, 0x100) if c != 0xAD]
         + list("ĄąĆćĘęŁłŃńŚśŹźŻżŒœŸ–—’“”…€"))

font = ImageFont.truetype(sys.argv[1], SIZE)
asc, desc = font.getmetrics()
out = bytearray()
for ch in CHARS:
    x0, y0, x1, y1 = font.getbbox(ch)
    w, h = max(0, x1 - x0), max(0, y1 - y0)
    im = Image.new("L", (max(1, w), max(1, h)), 0)
    ImageDraw.Draw(im).text((-x0, -y0), ch, font=font, fill=255)
    px = [(v + 8) // 17 for v in im.tobytes()] if w and h else []
    out += struct.pack(">HBbbBB", ord(ch), round(font.getlength(ch)), x0, y0, w, h)
    px += [0] * (len(px) % 2)
    out += bytes(a << 4 | b for a, b in zip(px[::2], px[1::2]))
b85 = base64.b85encode(zlib.compress(bytes(out), 9)).decode()
dst = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "conga_core", "mapfont.py")
with open(dst, "w", encoding="utf-8") as f:
    f.write('"""Letras para la imagen del mapa. GENERADO por tools/make_mapfont.py: no editar a mano.\n\n'
            'Dibujadas con DejaVu Sans Bold (licencia libre Bitstream Vera / DejaVu, dejavu-fonts.github.io)."""\n'
            f"HEIGHT = {asc + desc}          # alto de línea, en píxeles\n"
            "# por letra: código, avance, x, y, ancho, alto y alfa de 4 bits por píxel (zlib + base85)\nDATA = (\n")
    for i in range(0, len(b85), 110):
        f.write(f"    {b85[i:i + 110]!r}\n")
    f.write(")\n")
print(len(CHARS), "letras,", len(b85), "bytes")
