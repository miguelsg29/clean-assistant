"""Registro de actividad (historial de limpiezas) de Clean Assistant.

Cada entrada resume una sesión de limpieza: tipo (manual/programada), habitaciones,
m² limpiados, duración, fecha/hora y día de la semana. Se persiste en history.json.
"""
from __future__ import annotations

from conga_core import jsonstore


class HistoryStore:
    def __init__(self, path: str = "history.json", cap: int = 300):
        self.path = path
        self.cap = cap
        self.entries: list[dict] = []
        self._load()

    def _load(self):
        data = jsonstore.load(self.path, {}).get("entries")
        self.entries = data if isinstance(data, list) else []

    def _save(self):
        jsonstore.save(self.path, {"entries": self.entries[-self.cap:]}, indent=1)

    def add(self, entry: dict):
        """Añade una entrada. Si ya existe una con el mismo id (p. ej. un informe de la nube
        re-subido), NO la duplica y devuelve None. Devuelve la entrada si se añadió."""
        eid = entry.get("id")
        if eid is not None and any(e.get("id") == eid for e in self.entries):
            return None
        self.entries.append(entry)
        self.entries = self.entries[-self.cap:]
        self._save()
        return entry

    def list(self, limit: int = 120) -> list[dict]:
        return list(reversed(self.entries[-limit:]))     # más recientes primero

    def clear(self):
        self.entries = []
        self._save()
