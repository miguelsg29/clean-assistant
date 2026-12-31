"""Copias automáticas de la configuración de Clean Assistant (mapas y habitaciones, zonas, horarios
y vista), en DATA_DIR/backups. Mismo contenido que «Exportar».

Se hace una al día y otra justo antes de lo que puede perder datos (borrar mapas, crear uno desde
cero, guardar un mapa nuevo, importar). El robot puede perder los nombres de las habitaciones o
cambiar de mapa sin avisar: con esto se pueden recuperar sin haber exportado nada a mano.
"""
from __future__ import annotations
import datetime
import json
import os
import re
import time

from conga_core import jsonstore

KEEP_DAILY = 7
KEEP_EVENTS = 10
DAY_S = 24 * 3600
NAME = re.compile(r"\d{8}-\d{6}-(diaria|borrar|mapa|importar)\.json")
_CONTENT = ("maps", "deleted", "zones", "schedules", "view")


class Backups:
    def __init__(self, folder: str, export, log=print):
        self.folder = folder
        self.export = export          # función que devuelve la exportación completa
        self.log = log

    def _names(self) -> list[str]:
        """Copias que hay, de la más nueva a la más vieja."""
        try:
            return sorted((n for n in os.listdir(self.folder) if NAME.fullmatch(n)), reverse=True)
        except OSError:
            return []

    def read(self, name: str) -> dict | None:
        if not NAME.fullmatch(str(name)):       # también evita rutas («../»)
            return None
        try:
            with open(os.path.join(self.folder, name), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def make(self, reason: str, now: float | None = None) -> str | None:
        """Hace una copia. No repite si es igual que la última, ni guarda una vacía."""
        data = self.export()
        if not any(data.get(k) for k in ("maps", "zones", "schedules")):
            return None
        names = self._names()
        last = self.read(names[0]) if names else None
        if last and all(last.get(k) == data.get(k) for k in _CONTENT):
            if reason == "diaria":              # nada nuevo: vuelve a mirar mañana
                try:
                    os.utime(os.path.join(self.folder, names[0]))
                except OSError:
                    pass
            return names[0]
        stamp = datetime.datetime.fromtimestamp(now or time.time()).strftime("%Y%m%d-%H%M%S")
        name = f"{stamp}-{reason}.json"
        try:
            os.makedirs(self.folder, exist_ok=True)
        except OSError as e:
            self.log(f"[copias] no se pudo crear la carpeta: {e}")
            return None
        if not jsonstore.save(os.path.join(self.folder, name), data, indent=1, log=self.log):
            return None
        self._prune()
        return name

    def _prune(self):
        names = self._names()
        daily = [n for n in names if n.endswith("-diaria.json")]
        events = [n for n in names if not n.endswith("-diaria.json")]
        for n in daily[KEEP_DAILY:] + events[KEEP_EVENTS:]:
            try:
                os.remove(os.path.join(self.folder, n))
            except OSError:
                pass

    def daily(self, now: float | None = None) -> str | None:
        """La copia del día, si toca."""
        now = now or time.time()
        times = []
        for n in self._names():
            try:
                times.append(os.path.getmtime(os.path.join(self.folder, n)))
            except OSError:
                pass
        if times and 0 <= now - max(times) < DAY_S:
            return None
        return self.make("diaria", now)

    def list(self) -> list[dict]:
        out = []
        for n in self._names():
            d = self.read(n)
            if d is None:
                continue
            maps = d.get("maps") or []
            when = datetime.datetime.strptime(n[:15], "%Y%m%d-%H%M%S")
            out.append({"name": n, "reason": n[16:-5], "date": when.strftime("%d/%m/%Y"),
                        "time": when.strftime("%H:%M"), "maps": len(maps),
                        "rooms": sum(len(m.get("rooms") or []) for m in maps),
                        "zones": len(d.get("zones") or []), "schedules": len(d.get("schedules") or [])})
        return out
