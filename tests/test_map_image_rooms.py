"""Imagen del mapa para HA: cada habitación con su color y su nombre, también tras limpiarla."""
import base64, os, struct, sys, zlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core import mapimage as mi

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

W, H = 120, 60
def make(rooms, fill=lambda x, y: 0):
    cells = bytes(fill(x, y) for y in range(H) for x in range(W))
    return {"name": "Casa", "bbox": [0, 0, W, H], "cells_b64": base64.b64encode(cells).decode(),
            "rooms": [{"id": i, "name": n, "named": bool(n)} for i, n in rooms]}

def pixels(m, **kw):
    png, a = mi.render_png(m, **kw)
    i, raw = 8, b""
    while i < len(png):
        n, tag = struct.unpack(">I4s", png[i:i + 8])
        raw += png[i + 8:i + 8 + n] if tag == b"IDAT" else b""
        i += 12 + n
    raw, st = zlib.decompress(raw), a["width"] * 4 + 1
    return (lambda cx, cy: tuple(raw[(cy * a["scale"]) * st + 1 + cx * a["scale"] * 4:][:4])), raw, a

rgba = lambda c, a=255: tuple(mi._rgba(c, a))
INK = bytes(mi._rgba(mi.INK))
# izquierda: habitación 10; derecha: 11, ya limpiada (61); abajo, lo de fuera (1) y una pared (255)
two = lambda x, y: 1 if y > 50 else 255 if y == 50 else 0 if y < 2 else 10 if x < 60 else 61
px, raw, a = pixels(make([(10, "Cocina"), (11, "Salón"), (61, "")], two))
check(px(2, 4) == rgba(mi.ROOM_COLORS[0]) and px(117, 4) == rgba(mi.ROOM_COLORS[1]), "un color por habitación")
check(px(2, 0)[3] == 0 and px(2, 50) == rgba(mi.WALL) and px(2, 55) == rgba(mi.OUTSIDE, 60), "fondo, pared y fuera")
check(INK in raw, "con nombres")
check(a["width"] == W * a["scale"] and a["calibration_points"][1]["map"]["x"] == a["width"], "calibración")
live, _, _ = pixels(make([(10, "Cocina"), (11, "Salón"), (61, "")], two), live=True)
check(live(2, 4) != px(2, 4) and live(117, 4) == px(117, 4), "limpiando: lo que falta, más claro")

# nombres: ninguno a medias, y nada que rompa el dibujo
for rooms, drawn in (([(10, "Кухня")], False), ([(10, "🛋 Sala")], False), ([(10, "  ")], False),
                     ([(10, "")], False), ([], False), ([(10, "Łazienka Çà Ñ")], True), ([(10, "x" * 300)], False)):
    _, raw, _ = pixels(make(rooms, lambda x, y: 10))
    check((INK in raw) == drawn, f"nombre {rooms}")

# en L: el centro cae fuera; el nombre, dentro
ell = bytes(10 if x < 14 or y < 14 else 0 for y in range(H) for x in range(W))
spots = mi._label_spots(ell, W, H, {10})[10]
check(all(ell[int(y) * W + int(x)] == 10 for _, x, y in spots), "dentro de la habitación")

# dos nombres no se pisan, en ninguna vista
real, boxes = mi._Canvas.stamp, []
mi._Canvas.stamp = lambda self, x, y, mask, *k: boxes.append((x, y, len(mask[0]), len(mask)))
for rot in range(4):
    for flip in (0, 1):
        boxes.clear()
        mi.render_png(make([(10, "Dormitorio grande"), (11, "Dormitorio pequeño"), (12, "WC")],
                           lambda x, y: 10 if x < 70 else 11 if x < 100 else 12), {"rot": rot, "flip": flip})
        b = boxes[::2]
        check(len(b) == 3 and not any(p[0] < q[0] + q[2] and q[0] < p[0] + p[2] and p[1] < q[1] + q[3] and q[1] < p[1] + p[3]
                                      for i, p in enumerate(b) for q in b[:i]), f"sin pisarse {rot}/{flip}")
mi._Canvas.stamp = real
print(f"ok ({ok} comprobaciones)")
