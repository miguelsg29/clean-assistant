"""Mapa -> imagen PNG (para publicarla por MQTT como entidad `image` de Home Assistant).

Sin dependencias: el PNG se escribe a mano (zlib), como el resto de CA. Parte del mapa que ya
construye `map.build_map` (rejilla recortada en `cells_b64`, habitaciones, base, robot, zonas) y
aplica la MISMA vista que la interfaz (giro `rot` 0..3 y volteo `flip`, ver s2v/v2s en index.html),
para que la imagen salga igual que en Clean Assistant.

Devuelve también la **calibración** píxel <-> metros (3 puntos, formato de
lovelace-xiaomi-vacuum-map-card), para tarjetas de mapa interactivas.
"""
from __future__ import annotations
import base64
import functools
import struct
import zlib

from .map import CLEANED_OFFSET

# La imagen se ve sobre el fondo de la tarjeta de HA, claro u oscuro (fondo transparente): colores que
# se distinguen en los dos. Los de la interfaz (--r1..--r8) cambian con el tema y aquí no se puede.
ROOM_COLORS = ["#9fd8cb", "#f5cf8e", "#a9b8ee", "#b5dd9b", "#f2aca3", "#cfb0e8", "#8fcdea", "#e6d780"]
FLOOR = "#d5dcda"          # suelo sin habitación con nombre (segmentos temporales)
WALL = "#5f6b68"
OUTSIDE = "#93a09c"        # visto por el láser, pero fuera de las habitaciones (casi transparente)
INK = "#171c1b"
ACCENT = "#0e9c86"
ACCENT_DARK = "#096251"
CRITICAL = "#d76a5a"
TRAIL = "#0e9c86"
TARGET_PX = 1200           # lado mayor aproximado de la imagen


def _rgba(hexcolor: str, a: int = 255) -> bytes:
    h = hexcolor.lstrip("#")
    return bytes((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a))


def _mix(hexcolor: str, white: float) -> bytes:
    c = _rgba(hexcolor)
    return bytes(round(v + (255 - v) * white) for v in c[:3]) + c[3:]


def _view_dims(W: int, H: int, rot: int):
    return (H, W) if rot % 2 else (W, H)


def _s2v(cx: float, cy: float, W: int, H: int, rot: int, flip: int):
    """Celda (recortada, continua) -> coordenadas de vista. Igual que s2v() de la interfaz."""
    x = (W - cx) if flip else cx
    y = cy
    if rot == 1:
        return H - y, x
    if rot == 2:
        return W - x, H - y
    if rot == 3:
        return y, W - x
    return x, y


def _v2s_px(vx: int, vy: int, W: int, H: int, rot: int, flip: int):
    """Píxel de vista -> celda de origen (versión entera de v2s() de la interfaz)."""
    if rot == 1:
        x, y = vy, H - 1 - vx
    elif rot == 2:
        x, y = W - 1 - vx, H - 1 - vy
    elif rot == 3:
        x, y = W - 1 - vy, vx
    else:
        x, y = vx, vy
    return (W - 1 - x) if flip else x, y


def _png(width: int, height: int, rgba: bytes) -> bytes:
    stride = width * 4
    raw = b"".join(b"\x00" + rgba[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


class _Canvas:
    def __init__(self, w: int, h: int, base: bytearray):
        self.w, self.h, self.buf = w, h, base

    def dot(self, x: float, y: float, r: float, color: bytes):
        x0, x1 = int(x - r), int(x + r) + 1
        y0, y1 = int(y - r), int(y + r) + 1
        r2 = r * r
        for py in range(max(0, y0), min(self.h, y1)):
            for px in range(max(0, x0), min(self.w, x1)):
                if (px + 0.5 - x) ** 2 + (py + 0.5 - y) ** 2 <= r2:
                    i = (py * self.w + px) * 4
                    self.buf[i:i + 4] = color

    def stamp(self, x: int, y: int, mask: list, color: bytes, opacity: float = 1.0):
        """Pinta `color` a través de una máscara de alfas 0..15."""
        for j, row in enumerate(mask):
            base = ((y + j) * self.w + x) * 4
            for i, v in enumerate(row):
                if not v:
                    continue
                o, a = base + i * 4, v / 15 * opacity
                back = self.buf[o + 3] / 255 * (1 - a)          # el fondo puede ser transparente
                tot = a + back
                self.buf[o:o + 4] = bytes(round((color[k] * a + self.buf[o + k] * back) / tot)
                                          for k in range(3)) + bytes((round(tot * 255),))

    def line(self, a, b, width: float, color: bytes):
        (x0, y0), (x1, y1) = a, b
        n = max(1, int(max(abs(x1 - x0), abs(y1 - y0)) / max(1.0, width / 2)))
        for i in range(n + 1):
            t = i / n
            self.dot(x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, width / 2, color)


@functools.lru_cache(maxsize=1)
def _font() -> dict:
    """{letra: (avance, x, y, ancho, alto, alfas 0..15)}"""
    from . import mapfont
    raw, out, i = zlib.decompress(base64.b85decode(mapfont.DATA)), {}, 0
    while i < len(raw):
        code, adv, x, y, w, h = struct.unpack_from(">HBbbBB", raw, i)
        i += 7
        n = (w * h + 1) // 2
        out[chr(code)] = (adv, x, y, w, h, [v for b in raw[i:i + n] for v in (b >> 4, b & 15)])
        i += n
    return out


def _text_mask(lines: list[str], pad: int):
    """Texto centrado -> (ancho, alto, filas de alfa 0..15), con `pad` píxeles libres alrededor."""
    from .mapfont import HEIGHT
    font = _font()
    widths = [sum(font[c][0] for c in ln) for ln in lines]
    w, h = max(widths) + 2 * pad, HEIGHT * len(lines) + 2 * pad
    rows = [bytearray(w) for _ in range(h)]
    for n, ln in enumerate(lines):
        x = pad + (max(widths) - widths[n]) // 2
        for c in ln:
            adv, gx, gy, gw, gh, px = font[c]
            for j in range(gh):
                row, y0 = rows[pad + n * HEIGHT + gy + j], j * gw
                for i in range(gw):
                    v = px[y0 + i]
                    if v and 0 <= x + gx + i < w:
                        row[x + gx + i] = max(row[x + gx + i], v)
            x += adv
    return w, h, rows


def _grow(rows: list, r: int) -> list:
    """Engorda la máscara `r` píxeles: el halo que separa el texto del fondo."""
    for _ in range(r):
        wide = [bytes(map(max, row, row[1:] + b"\0", b"\0" + row[:-1])) for row in map(bytes, rows)]
        none = bytes(len(wide[0]))
        rows = [bytes(map(max, a, b, c)) for a, b, c in zip(wide, wide[1:] + [none], [none] + wide[:-1])]
    return rows


def _label_spots(cells: bytes, W: int, H: int, ids: set) -> dict:
    """{habitación: [(margen, x, y), ...]}: dónde poner su nombre, empezando por la celda más alejada de
    los bordes. El centro no sirve: en una habitación en L cae fuera de ella."""
    own = [0] * 256
    for i in ids:
        own[i] = i
        if i + CLEANED_OFFSET < 255 and i + CLEANED_OFFSET not in ids:
            own[i + CLEANED_OFFSET] = i
    g = [own[v] for v in cells]
    d = [0] * (W * H)
    for order, side, up in ((range(W * H), -1, -W), (range(W * H - 1, -1, -1), 1, W)):
        for i in order:
            v = g[i]
            if not v:
                continue
            a, b = i + side, i + up
            m = min(d[a] if 0 <= a < W * H and a // W == i // W and g[a] == v else 0,
                    d[b] if 0 <= b < W * H and g[b] == v else 0) + 1
            d[i] = m if side < 0 else min(d[i], m)
    best, spots = {}, {}
    for i, v in enumerate(g):
        if v and d[i] > best.get(v, (0, 0))[0]:
            best[v] = (d[i], i)
    for i, v in enumerate(g):            # alternativas, por si ahí ya hay otro nombre
        if v and i % W % 4 == 0 and i // W % 4 == 0 and d[i] * 2 >= best[v][0]:
            spots.setdefault(v, []).append((d[i], i % W + 0.5, i // W + 0.5))
    return {v: [(m, i % W + 0.5, i // W + 0.5)] + sorted(spots.get(v, []), reverse=True)
            for v, (m, i) in best.items()}


def _draw_labels(cv, rooms: list, spots: dict, to_px, K: int):
    """Nombres de las habitaciones, primero las pequeñas; el que no cabe sin pisar a otro se omite."""
    font, halo, placed = _font(), 3, []
    white, ink = _rgba("#ffffff"), _rgba(INK)
    for r in sorted((r for r in rooms if r["id"] in spots), key=lambda r: spots[r["id"]][0][0]):
        room = spots[r["id"]][0][0]
        name = " ".join("".join(c if c in font else " " for c in str(r.get("name") or "")).split())
        if not name or len(name) < len(" ".join(str(r["name"]).split())):
            continue                     # con letras que no tenemos (p. ej. cirílico): mejor nada que a medias
        lines = [name]
        if " " in name and sum(font[c][0] for c in name) > 2 * room * K:       # no cabe: en dos líneas
            cut = min((i for i, c in enumerate(name) if c == " "), key=lambda i: abs(i - len(name) / 2))
            lines = [name[:cut], name[cut + 1:]]
        w, h, mask = _text_mask(lines, halo + 1)
        if w > cv.w or h > cv.h:
            continue
        for _, cx, cy in spots[r["id"]]:
            x, y = to_px(cx, cy)
            x, y = max(0, min(cv.w - w, int(x - w / 2))), max(0, min(cv.h - h, int(y - h / 2)))
            if not any(x < px + pw and px < x + w and y < py + ph and py < y + h for px, py, pw, ph in placed):
                break
        else:
            continue
        placed.append((x, y, w, h))
        cv.stamp(x, y, _grow(mask, halo), white, 0.75)
        cv.stamp(x, y, mask, ink)


def render_png(m: dict, view: dict | None = None, live: bool = False, trail=None,
               scale: int | None = None):
    """Mapa (dict de build_map) -> (bytes PNG, atributos con calibración).

    live=True añade la posición del robot y el recorrido (`trail`, en metros)."""
    view = view or {}
    rot, flip = int(view.get("rot", 0)) % 4, 1 if view.get("flip") else 0
    bx, by, W, H = m["bbox"]
    cells = base64.b64decode(m["cells_b64"])
    K = scale or max(1, min(6, TARGET_PX // max(W, H, 1)))
    Wv, Hv = _view_dims(W, H, rot)

    lut = [_rgba("#000000", 0)] * 256
    for v in range(2, 255):
        lut[v] = _rgba(FLOOR)
    lut[255] = _rgba(WALL)
    lut[1] = _rgba(OUTSIDE, 60)
    named = [r for r in m.get("rooms") or [] if r.get("named", True)
             and isinstance(r.get("id"), int) and 1 < r["id"] < 255]
    ids = {r["id"] for r in named}
    for i, r in enumerate(named):
        rid, done = r["id"], r["id"] + CLEANED_OFFSET
        color = ROOM_COLORS[i % len(ROOM_COLORS)]
        # mientras limpia, lo que falta va más claro; el resto del tiempo, toda la habitación igual
        lut[rid] = _mix(color, 0.5) if live else _rgba(color)
        if done < 255 and done not in ids:
            lut[done] = _rgba(color)

    rows = []
    for vy in range(Hv):
        px = []
        for vx in range(Wv):
            sx, sy = _v2s_px(vx, vy, W, H, rot, flip)
            px.append(lut[cells[sy * W + sx]] * K)
        row = b"".join(px)
        rows.append(row * K)
    img_w, img_h = Wv * K, Hv * K
    cv = _Canvas(img_w, img_h, bytearray(b"".join(rows)))

    def to_px(cx, cy):
        vx, vy = _s2v(cx, cy, W, H, rot, flip)
        return vx * K, vy * K

    w = m.get("world") or {"min_x": -20.0, "min_y": -20.0, "res": 0.05}

    def world_to_px(wx, wy):
        return to_px((wx - w["min_x"]) / w["res"] - bx, (wy - w["min_y"]) / w["res"] - by)

    _draw_labels(cv, named, _label_spots(cells, W, H, ids), to_px, K)
    for z in m.get("stored_zones") or []:                 # paredes/zonas virtuales del robot
        pts = [to_px(x, y) for x, y in z.get("points") or []]
        if len(pts) == 2:
            cv.line(pts[0], pts[1], max(2, K), _rgba(CRITICAL))
        elif len(pts) > 2:
            for a, b in zip(pts, pts[1:] + pts[:1]):
                cv.line(a, b, max(2, K * 0.75), _rgba(CRITICAL))
    if live and trail:
        tp = [world_to_px(x, y) for x, y in trail]
        for a, b in zip(tp, tp[1:]):
            cv.line(a, b, max(2, K * 0.8), _rgba(TRAIL, 170))
    ch = m.get("charger")
    if ch and ch.get("x") is not None:
        x, y = to_px(ch["x"], ch["y"])
        cv.dot(x, y, K * 3 + 2, _rgba("#ffffff"))
        cv.dot(x, y, K * 3, _rgba(ACCENT))
    rb = m.get("robot")
    if live and rb and rb.get("x") is not None:
        x, y = to_px(rb["x"], rb["y"])
        cv.dot(x, y, K * 4 + 2, _rgba("#ffffff"))
        cv.dot(x, y, K * 4, _rgba(ACCENT_DARK))

    # calibración: 3 esquinas de la rejilla, en metros (mundo) y en píxeles de la imagen
    calib = []
    for cx, cy in ((0, 0), (W, 0), (0, H)):
        wx = (cx + bx) * w["res"] + w["min_x"]
        wy = (cy + by) * w["res"] + w["min_y"]
        px, py = to_px(cx, cy)
        calib.append({"vacuum": {"x": round(wx, 3), "y": round(wy, 3)},
                      "map": {"x": round(px, 1), "y": round(py, 1)}})
    attrs = {"calibration_points": calib, "width": img_w, "height": img_h, "scale": K,
             "rotation": rot * 90, "flip": bool(flip), "live": bool(live),
             "units": "m", "map_name": m.get("name")}
    return _png(img_w, img_h, bytes(cv.buf)), attrs
