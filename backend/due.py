"""«Limpiar lo que toca»: habitaciones que llevan N días o más sin limpiarse, según el registro de
actividad. Cuenta por días de calendario: con 3, lo limpiado el lunes toca el jueves."""
from __future__ import annotations
import datetime
import time

DAYS_MIN, DAYS_MAX, DAYS_DEFAULT = 1, 30, 3
WHOLE_HOUSE_MIN = 10       # una limpieza sin habitaciones cuenta como toda la casa desde estos minutos


def clamp_days(v) -> int:
    try:
        return max(DAYS_MIN, min(DAYS_MAX, int(v)))
    except (TypeError, ValueError):
        return DAYS_DEFAULT


def entry_ts(e: dict) -> float:
    """Epoch (s) de inicio de una entrada del historial, sacado de su id: las entradas
    LOCALES usan id = start*1000 (milisegundos); las de la NUBE usan id = beginTime (s)."""
    i = e.get("id") or 0
    return i / 1000.0 if i > 1e11 else float(i)


def last_cleaned(entries: list, map_id, room_ids) -> dict:
    """{id de habitación: epoch de su última limpieza} en ese mapa."""
    out = {}
    for e in entries:
        if e.get("kind", "clean") != "clean" or e.get("map_id") != map_id or e.get("zone"):
            continue                       # las zonas dibujadas no limpian la habitación entera
        ids = e.get("room_ids") or []
        if not ids:
            # sin habitaciones: toda la casa, salvo los informes de la nube (no dicen cuáles) y las
            # que se cortaron nada más empezar
            if e.get("source") == "nube" or (e.get("duration") or 0) < WHOLE_HOUSE_MIN:
                continue
            ids = room_ids
        ts = entry_ts(e)
        for r in ids:
            out[r] = max(out.get(r, 0), ts)
    return out


def due_rooms(rooms: dict, entries: list, map_id, days: int, now: float | None = None) -> list[dict]:
    """Habitaciones ({id: {name}}) que tocan, primero las que llevan más tiempo (`days` None = no
    consta que se hayan limpiado nunca)."""
    today = datetime.date.fromtimestamp(now or time.time())
    last = last_cleaned(entries, map_id, list(rooms))
    out = []
    for rid, meta in rooms.items():
        ts = last.get(rid)
        ago = (today - datetime.date.fromtimestamp(ts)).days if ts else None
        if ago is None or ago >= days:
            out.append({"id": rid, "name": meta.get("name") or f"Habitación {rid}", "days": ago})
    return sorted(out, key=lambda r: -(r["days"] if r["days"] is not None else 10 ** 6))
