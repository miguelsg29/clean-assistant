"""Mapa de la vivienda: decodificador real + mapa de ejemplo (fallback).

El robot envía el mapa por el servicio `sweeper-map/robot/syn_no_cache` como frame
binario: [cabecera][zlib (78 9c)][Protobuf]. Descomprimido, el Protobuf trae una
rejilla 800x800 (campo 4) con 0=desconocido, 1=pared fina, 255=pared, 10..=celdas
de cada habitación, y la lista de habitaciones (campo 12: id + nombre).

`decode_map(frame)` devuelve una estructura lista para el frontend: la rejilla
recortada a su caja envolvente (base64) + las habitaciones con su centro. Portado del
decodificador probado del repo de documentación (decodificar_mapa.py).
"""
from __future__ import annotations
import base64
import struct

from .safezlib import inflate

GRID_W = 800
GRID_H = 800


# ---------------- decodificador real ----------------
def _read_varint(data, pos):
    result = shift = 0
    while True:
        b = data[pos]
        pos += 1
        result |= (b & 0x7f) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7


def _extract_zlib(frame: bytes) -> bytes:
    pos = frame.find(b"\x78\x9c")
    if pos < 0:
        raise ValueError("frame de mapa sin firma zlib (78 9c)")
    return inflate(frame[pos:])      # con tope (ver safezlib.py)


def _f32(chunk, p):
    return struct.unpack("<f", chunk[p:p + 4])[0]


def _parse_params(chunk) -> dict:
    """Campo 3: w(f2), h(f3), min_x(f4), min_y(f5), max_x(f6), max_y(f7), res(f8)."""
    keymap = {2: "w", 3: "h", 4: "min_x", 5: "min_y", 6: "max_x", 7: "max_y", 8: "res"}
    out = {}
    p = 0
    while p < len(chunk):
        st, p = _read_varint(chunk, p)
        sf, sw = st >> 3, st & 7
        if sw == 0:
            v, p = _read_varint(chunk, p)
            if sf in keymap:
                out[keymap[sf]] = v
        elif sw == 5:
            if sf in keymap:
                out[keymap[sf]] = round(_f32(chunk, p), 4)
            p += 4
        elif sw == 1:
            p += 8
        elif sw == 2:
            sl, p = _read_varint(chunk, p); p += sl
        else:
            break
    return out


def _floats_by_subfield(chunk) -> dict:
    """Devuelve {subcampo: float} de los subcampos wire-type 5 de un sub-mensaje."""
    vals = {}
    p = 0
    while p < len(chunk):
        st, p = _read_varint(chunk, p)
        sf, sw = st >> 3, st & 7
        if sw == 5:
            vals[sf] = round(_f32(chunk, p), 4); p += 4
        elif sw == 0:
            _, p = _read_varint(chunk, p)
        elif sw == 1:
            p += 8
        elif sw == 2:
            sl, p = _read_varint(chunk, p); p += sl
        else:
            break
    return vals


def _parse_pose(chunk) -> dict:
    """Campo 7 = base de carga: x(f1), y(f2), angle(f3) en metros/radianes."""
    v = _floats_by_subfield(chunk)
    return {"x": v.get(1), "y": v.get(2), "angle": v.get(3)}


def _parse_robot(chunk) -> dict:
    """Campo 8 = robot vivo: contador(i1), i2, x(f3), y(f4), angle(f5)."""
    v = _floats_by_subfield(chunk)
    return {"x": v.get(3), "y": v.get(4), "angle": v.get(5)}


def _parse_path(chunk: bytes) -> list:
    """Campo 6: recorrido del robot (si el modelo lo manda). Puntos {…, x, y} con dos float32
    seguidos, en metros. Lo que no cuadre se ignora: el mapa vale igual sin él."""
    pts, p = [], 0
    try:
        while p < len(chunk):
            tag, p = _read_varint(chunk, p)
            wt = tag & 7
            if wt == 2:
                n, p = _read_varint(chunk, p)
                v = _floats_by_subfield(chunk[p:p + n])
                p += n
                xy = [v[k] for k in sorted(v) if isinstance(v[k], float)][:2]
                if len(xy) == 2 and all(abs(c) < 500 for c in xy):
                    pts.append(xy)
            elif wt == 0:
                _, p = _read_varint(chunk, p)
            else:
                p += {1: 8, 5: 4}[wt]
    except (IndexError, KeyError, struct.error):
        pass
    return pts


def _parse_protobuf(pb: bytes) -> dict:
    """Extrae rejilla (4), habitaciones (12), nombre (5), params (3) y pose (7)."""
    pos = 0
    grid = None
    rooms = []
    map_name = None
    params = None
    pose = None
    robot = None
    zones = []
    house = None
    path = path_raw = None
    while pos < len(pb):
        try:
            tag, pos = _read_varint(pb, pos)
        except IndexError:
            break
        fn, wt = tag >> 3, tag & 0x7
        if wt == 0:
            _, pos = _read_varint(pb, pos)
        elif wt == 1:
            pos += 8
        elif wt == 5:
            pos += 4
        elif wt == 2:
            length, pos = _read_varint(pb, pos)
            chunk = pb[pos:pos + length]
            pos += length
            if fn == 4:                                   # rejilla (subcampo 1)
                p = 0
                _, p = _read_varint(chunk, p)
                glen, p = _read_varint(chunk, p)
                grid = chunk[p:p + glen]
            elif fn == 12:                                # habitación {id, nombre, tipo, suelo}
                rid = name = rtype = material = None
                p = 0
                while p < len(chunk):
                    st, p = _read_varint(chunk, p)
                    sf, sw = st >> 3, st & 7
                    if sw == 0:
                        v, p = _read_varint(chunk, p)
                        if sf == 1:
                            rid = v
                        elif sf == 3:                     # roomTypeId (categoría)
                            rtype = v
                        elif sf == 4:                     # roomMaterialId (tipo de suelo)
                            material = v
                    elif sw == 2:
                        sl, p = _read_varint(chunk, p)
                        if sf == 2:
                            name = chunk[p:p + sl].decode("utf-8", "replace")
                        p += sl
                    elif sw == 5:
                        p += 4
                    elif sw == 1:
                        p += 8
                    else:
                        break
                rooms.append((rid, name, rtype, material))
            elif fn == 3:                                 # params (origen, resolución)
                params = _parse_params(chunk)
            elif fn == 6:                                 # recorrido (por confirmar)
                path, path_raw = _parse_path(chunk), chunk
            elif fn == 7:                                 # base de carga (estática)
                pose = _parse_pose(chunk)
            elif fn == 8:                                 # robot vivo (se mueve al limpiar)
                robot = _parse_robot(chunk)
            elif fn == 9:                                 # zona / pared virtual guardada
                zones.append(_parse_zone(chunk))
            elif fn == 17:                                # casa actual + sus mapas
                house = _parse_house(chunk)
            elif fn == 5 and map_name is None:            # nombre del mapa
                p = 0
                while p < len(chunk):
                    st, p = _read_varint(chunk, p)
                    sf, sw = st >> 3, st & 7
                    if sw == 2:
                        sl, p = _read_varint(chunk, p)
                        try:
                            map_name = chunk[p:p + sl].decode("utf-8")
                        except Exception:
                            pass
                        p += sl
                    elif sw == 0:
                        _, p = _read_varint(chunk, p)
                    else:
                        break
        else:
            break
    return {"grid": grid, "rooms": rooms, "map_name": map_name,
            "params": params, "pose": pose, "robot": robot, "zones": zones,
            "house": house, "path": path, "path_raw": path_raw}


def _parse_house(chunk: bytes) -> dict:
    """Campo 17: casa actual y sus mapas. sub1=id casa, sub2=nombre casa,
    sub5 (rep)=mapa {id(1), nombre(2)}."""
    hid = hname = None
    maps = []
    p = 0
    while p < len(chunk):
        st, p = _read_varint(chunk, p)
        sf, sw = st >> 3, st & 7
        if sw == 0:
            v, p = _read_varint(chunk, p)
            if sf == 1:
                hid = v
        elif sw == 2:
            sl, p = _read_varint(chunk, p)
            d = chunk[p:p + sl]
            p += sl
            if sf == 2:
                hname = d.decode("utf-8", "replace")
            elif sf == 5:                                 # un mapa {id, nombre}
                mid = mname = None
                q = 0
                while q < len(d):
                    t2, q = _read_varint(d, q)
                    f2, w2 = t2 >> 3, t2 & 7
                    if w2 == 0:
                        v2, q = _read_varint(d, q)
                        if f2 == 1:
                            mid = v2
                    elif w2 == 2:
                        l2, q = _read_varint(d, q)
                        if f2 == 2:
                            mname = d[q:q + l2].decode("utf-8", "replace")
                        q += l2
                    elif w2 == 5:
                        q += 4
                    elif w2 == 1:
                        q += 8
                    else:
                        break
                if mid is not None:
                    maps.append({"id": mid, "name": mname or ""})
        elif sw == 5:
            p += 4
        elif sw == 1:
            p += 8
        else:
            break
    return {"id": hid, "name": hname, "maps": maps}


def _parse_zone(chunk: bytes) -> dict:
    """Campo 9: zona/pared virtual guardada. sub2=tipo (200 prohibida, 301 sin fregona,
    201 doble pasada), sub4 (rep)=puntos {x(1),y(2)} float32 en metros, sub5=nombre."""
    ztype = None
    name = ""
    pts = []
    p = 0
    while p < len(chunk):
        st, p = _read_varint(chunk, p)
        sf, sw = st >> 3, st & 7
        if sw == 0:
            v, p = _read_varint(chunk, p)
            if sf == 2:
                ztype = v
        elif sw == 5:
            p += 4
        elif sw == 1:
            p += 8
        elif sw == 2:
            sl, p = _read_varint(chunk, p)
            sub = chunk[p:p + sl]
            p += sl
            if sf == 5:
                name = sub.decode("utf-8", "replace")
            elif sf == 4:                                 # un punto (x, y) en metros
                x = y = None
                q = 0
                while q < len(sub):
                    t2, q = _read_varint(sub, q)
                    f2, w2 = t2 >> 3, t2 & 7
                    if w2 == 5:
                        val = struct.unpack("<f", sub[q:q + 4])[0]
                        q += 4
                        if f2 == 1:
                            x = val
                        elif f2 == 2:
                            y = val
                    elif w2 == 0:
                        _, q = _read_varint(sub, q)
                    elif w2 == 1:
                        q += 8
                    elif w2 == 2:
                        ll, q = _read_varint(sub, q)
                        q += ll
                    else:
                        break
                if x is not None and y is not None:
                    pts.append((x, y))
        else:
            break
    return {"type": ztype, "name": name, "points": pts}


def decode_map(frame: bytes) -> dict:
    """Frame binario crudo -> mapa estructurado para el frontend."""
    info = _parse_protobuf(_extract_zlib(frame))
    m = build_map(info)
    m["path"], m["path_raw"] = info["path"], info["path_raw"]      # los retira RealRobot._use_path
    return m


# al limpiar, el firmware marca lo ya limpiado de cada habitación como un segmento sin nombre con
# id + 50 (Dormitorio 10 -> 60, Baño 11 -> 61...): esas celdas siguen siendo de su habitación
CLEANED_OFFSET = 50
FIRST_ROOM = 10          # los ids de habitación van de 10 a 59; de 60 en adelante, lo ya limpiado


def _placeholder(rid, names: dict) -> bool:
    """¿Es una habitación de verdad que el robot tiene SIN nombre? Un mapa recién hecho puede traerlas
    así, y si se descartan el usuario ve las zonas de color pero no puede ni elegirlas ni nombrarlas
    (#52). Vale si el mapa la declara (campo 12) o si ninguna del mapa tiene nombre."""
    if names.get(rid) or not FIRST_ROOM <= rid < FIRST_ROOM + CLEANED_OFFSET:
        return False
    return rid in names or not any(names.values())


def making_map(state) -> bool:
    """El robot está creando un mapa, o tiene uno temporal sin guardar."""
    return bool(state.pending_map or state.state == "mapping" or state.work_mode == 45)


def hide_placeholders(m: dict, state) -> dict:
    """Mientras el robot crea un mapa (o tiene uno temporal sin guardar), sus zonas sin nombre
    cambian a cada momento: no se ofrecen como habitaciones. En un mapa guardado, sí."""
    if making_map(state):
        for r in m["rooms"]:
            if r.get("placeholder"):
                r["named"] = r["placeholder"] = False
    return m


def build_map(info: dict, W: int = GRID_W, H: int = GRID_H) -> dict:
    """Rejilla + habitaciones + poses -> mapa para el frontend. Lo comparten la gen. nueva
    (decode_map) y la legacy (conga_core/legacy), que usan la misma rejilla y valores.
    info: grid, rooms [(id, nombre, tipo, suelo)], map_name, params {min_x, min_y, res},
    pose (base) / robot {x, y, angle} en metros, zones [{type, name, points}], house."""
    grid = info["grid"]
    if not grid or len(grid) < W * H:
        raise ValueError("rejilla de mapa incompleta")
    meta = {rid: (n, t, mat) for rid, n, t, mat in info["rooms"] if rid is not None}
    names = {rid: v[0] for rid, v in meta.items()}

    # caja envolvente + acumuladores por habitación (una sola pasada, saltando filas vacías)
    minx = miny = 10 ** 9
    maxx = maxy = -1
    rp = {}   # id -> [minx,miny,maxx,maxy,count,sumx,sumy]
    for y in range(H):
        row = grid[y * W:(y + 1) * W]
        if not any(row):
            continue
        for x, v in enumerate(row):
            if v == 0:
                continue
            if x < minx: minx = x
            if x > maxx: maxx = x
            if y < miny: miny = y
            if y > maxy: maxy = y
            if v not in (1, 255):                          # celda de habitación
                r = rp.get(v)
                if r is None:
                    r = rp[v] = [x, y, x, y, 0, 0, 0]
                if x < r[0]: r[0] = x
                if y < r[1]: r[1] = y
                if x > r[2]: r[2] = x
                if y > r[3]: r[3] = y
                r[4] += 1; r[5] += x; r[6] += y
    if maxx < 0:
        raise ValueError("mapa vacío")

    w, h = maxx - minx + 1, maxy - miny + 1
    cropped = bytearray(w * h)
    for y in range(miny, maxy + 1):
        src = y * W + minx
        dst = (y - miny) * w
        cropped[dst:dst + w] = grid[src:src + w]

    # centro y caja de cada habitación con nombre contando también su parte ya limpiada; si no, la
    # etiqueta se desplaza (y descentra) a medida que el robot limpia
    acc = dict(rp)
    for rid in {r for r in names if names[r]} | {r for r in range(FIRST_ROOM, FIRST_ROOM + CLEANED_OFFSET)
                                                 if _placeholder(r, names)}:
        c = rp.get(rid + CLEANED_OFFSET)
        if c is None or (rid + CLEANED_OFFSET) in names:
            continue
        r = rp.get(rid)
        acc[rid] = c[:] if r is None else [min(r[0], c[0]), min(r[1], c[1]), max(r[2], c[2]),
                                           max(r[3], c[3]), r[4] + c[4], r[5] + c[5], r[6] + c[6]]

    rooms = []
    for rid in sorted(acc):
        r = acc[rid]
        cnt = r[4]
        mt = meta.get(rid)
        rooms.append({
            "id": rid,
            "name": names.get(rid) or f"Habitación {rid}",
            # named=False -> segmento temporal que el firmware crea al limpiar (sin
            # nombre en el mapa): se pinta el suelo pero NO se lista como habitación.
            # placeholder=True -> habitación real sin nombre: se lista como «Habitación N».
            "named": bool(names.get(rid)) or _placeholder(rid, names),
            "placeholder": _placeholder(rid, names),
            "type": mt[1] if mt else None,        # roomTypeId (categoría)
            # roomMaterialId (tipo de suelo) 1..4; fuera de rango -> None (sin definir)
            "material": (mt[2] if mt and mt[2] in (1, 2, 3, 4) else None),
            "center": [round(r[5] / cnt - minx, 1), round(r[6] / cnt - miny, 1)],
            "bbox": [r[0] - minx, r[1] - miny, r[2] - r[0] + 1, r[3] - r[1] + 1],
        })
    # transformación mundo(metros) <-> rejilla:  celda = (mundo - min) / res
    prm = info.get("params") or {}
    mnx = prm.get("min_x", -20.0)
    mny = prm.get("min_y", -20.0)
    res = prm.get("res") or 0.05

    def _to_cell(pose):
        if pose and pose.get("x") is not None:
            return {"x": round((pose["x"] - mnx) / res - minx, 1),
                    "y": round((pose["y"] - mny) / res - miny, 1),
                    "angle": pose.get("angle")}
        return None

    # campo 8 = robot vivo; campo 7 = base de carga. Si no llega el 8, caemos al 7.
    charger = _to_cell(info.get("pose"))
    robot = _to_cell(info.get("robot")) or charger
    # posición del robot en MUNDO (metros), para acumular la traza del recorrido sin que se
    # desalinee cuando la caja recortada (bbox) cambia entre frames; el frontend la reconvierte
    # a celda con worldToCell (igual que las zonas).
    _rw = info.get("robot") or {}
    robot_world = ({"x": _rw.get("x"), "y": _rw.get("y")}
                   if _rw.get("x") is not None else None)

    # zonas guardadas EN EL ROBOT (campo 9): puntos de metros -> celda recortada.
    _ZKIND = {200: "nogo", 301: "nomop", 201: "clean"}
    stored_zones = []
    for z in info.get("zones", []):
        cells = [[round((mx - mnx) / res - minx, 1), round((my - mny) / res - miny, 1)]
                 for (mx, my) in z.get("points", [])]
        if cells:
            stored_zones.append({"kind": _ZKIND.get(z.get("type"), "otro"),
                                 "type": z.get("type"), "name": z.get("name", ""),
                                 "points": cells,                     # celdas (para dibujar)
                                 "points_m": [list(p) for p in z.get("points", [])]})  # metros (para reeditar)
    return {
        "robot_world": robot_world,
        "name": info["map_name"] or "Interior",
        "grid_size": [W, H],
        "bbox": [minx, miny, w, h],
        "cells_b64": base64.b64encode(bytes(cropped)).decode(),
        "rooms": rooms,
        "robot": robot,
        "charger": charger,
        "stored_zones": stored_zones,     # zonas/paredes virtuales guardadas en el robot
        "house": info.get("house"),       # casa actual + sus mapas (campo 17)

        # origen del mundo para convertir celda(recortada)<->metros en el frontend:
        # metros = (celda_recortada + bbox_min) * res + min
        "world": {"min_x": mnx, "min_y": mny, "res": res},
        "sample": False,
    }


# ---------------- mapa de ejemplo (fallback sin robot / sin mapa aún) ----------------
_ROOMS = [
    (13, "Cocina", "r2", (14, 14, 156, 118)),
    (15, "Salón", "r1", (14, 132, 156, 154)),
    (16, "Pasillo", "r7", (170, 14, 42, 272)),
    (14, "Dormitorio Principal", "r3", (212, 14, 174, 106)),
    (10, "Dormitorio", "r4", (212, 120, 174, 76)),
    (12, "Baño", "r5", (212, 196, 88, 90)),
    (11, "Baño privado", "r6", (300, 196, 86, 90)),
]


def sample_map() -> dict:
    rooms = []
    for rid, name, ck, (x, y, w, h) in _ROOMS:
        rooms.append({"id": rid, "name": name, "color": ck,
                      "rect": [x, y, w, h], "center": [x + w / 2, y + h / 2]})
    return {"map_head_id": 1700000000, "name": "Interior",
            "size": {"w": 400, "h": 300}, "rooms": rooms,
            "robot": {"x": 92, "y": 258, "angle": 0},
            "charger": {"x": 92, "y": 283}, "sample": True}


def room_ids() -> list:
    return [r[0] for r in _ROOMS]


def rooms_meta() -> dict:
    return {rid: {"name": name} for rid, name, _, _ in _ROOMS}
