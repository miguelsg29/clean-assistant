"""Recordatorio de cambiar la bolsa de la base de autovaciado. Ni el robot ni la base dicen cómo de
llena está (en la app oficial es solo una página de ayuda), así que son días desde el último cambio.
Desactivado (0 días) mientras el usuario no elija un plazo.

Se guarda en bag_care.json.
"""
from __future__ import annotations
import time

from conga_core import jsonstore

MAX_DAYS = 365


class BagCare:
    def __init__(self, path: str):
        self.path = path
        self.data = {"days": 0, "changed_ts": None}
        self.data.update(jsonstore.load(path, {}))

    def set_days(self, days, now: float | None = None):
        self.data["days"] = max(0, min(MAX_DAYS, int(days)))
        if self.data["days"] and not self.data.get("changed_ts"):
            self.data["changed_ts"] = int(now or time.time())      # se empieza a contar al activarlo
        jsonstore.save(self.path, self.data)

    def reset(self, now: float | None = None):
        self.data["changed_ts"] = int(now or time.time())
        jsonstore.save(self.path, self.data)

    def summary(self, now: float | None = None) -> dict:
        ts, days = self.data.get("changed_ts"), self.data["days"]
        age = max(0, int(((now or time.time()) - ts) // 86400)) if ts else 0
        return {"days": days, "age": age, "due": bool(days) and age >= days, "changed_ts": ts}
