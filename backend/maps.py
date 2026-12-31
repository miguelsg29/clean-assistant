"""Registro de mapas de la casa que Clean Assistant va viendo.

El robot NO expone en local la lista completa de casas/mapas — esa lista vive en la
nube de Cecotec. Pero cada frame de mapa trae la casa actual y sus mapas (campo 17).
Clean Assistant los RECUERDA aquí (maps.json) para poder listarlos y cambiar entre los
que ya haya visto (selectMapPlan). `alias` = nombre personalizado en Clean Assistant.
"""
from __future__ import annotations

from conga_core import jsonstore


class MapStore:
    def __init__(self, path: str = "maps.json"):
        self.path = path
        self.maps: list[dict] = []       # {id, name, house, alias}
        self.deleted: set = set()        # ids borrados (para no re-adoptarlos durante transiciones)
        # último mapa GUARDADO que se vio activo (no uno temporal). None = no consta; 0 = el usuario
        # ha reiniciado el mapa y el robot no tiene ninguno
        self.saved: int | None = None
        self._load()

    def _load(self):
        data = jsonstore.load(self.path, {})
        self.maps = data.get("maps") or []
        self.deleted = set(data.get("deleted") or [])
        self.saved = data.get("saved")

    def _save(self):
        jsonstore.save(self.path, {"maps": self.maps, "deleted": list(self.deleted), "saved": self.saved},
                       indent=1)

    def note_saved(self, mid):
        """El mapa guardado `mid` está activo (0 = el robot ya no tiene ninguno)."""
        if mid != self.saved:
            self.saved = mid
            self._save()

    def saved_map(self) -> dict | None:
        """El último mapa guardado, o None si no se sabe cuál es. Con un maps.json anterior a este
        dato solo se deduce si no hay duda (un único mapa; el id 0 es el de los temporales)."""
        if self.saved == 0:
            return None
        known = [m for m in self.maps if m["id"]]
        m = next((x for x in known if x["id"] == self.saved), None)
        return m or (known[0] if len(known) == 1 else None)

    def record(self, house: dict) -> bool:
        """Registra la casa actual y sus mapas (campo 17 del mapa). True si cambió algo."""
        if not house or not house.get("maps"):
            return False
        hname = house.get("name") or ""
        changed = False
        for m in house["maps"]:
            mid = m.get("id")
            if mid is None or mid in self.deleted:   # no re-adoptar un mapa borrado
                continue
            ex = next((x for x in self.maps if x["id"] == mid), None)
            if ex is None:
                self.maps.append({"id": mid, "name": m.get("name") or f"Mapa {mid}",
                                  "house": hname, "alias": ""})
                changed = True
            else:
                if m.get("name") and ex.get("name") != m["name"]:
                    ex["name"] = m["name"]
                    changed = True
                if hname and ex.get("house") != hname:
                    ex["house"] = hname
                    changed = True
        if changed:
            self._save()
        return changed

    def record_active(self, mid, name, house="") -> bool:
        """Registra el mapa ACTIVO (id fiable = map_head_id, nombre = campo 5)."""
        if mid is None or mid in self.deleted:   # no re-adoptar un mapa borrado
            return False
        ex = next((x for x in self.maps if x["id"] == mid), None)
        if ex is None:
            self.maps.append({"id": mid, "name": name or f"Mapa {mid}",
                              "house": house or "", "alias": ""})
            self._save()
            return True
        changed = False
        if name and ex.get("name") != name:
            ex["name"] = name
            changed = True
        if house and ex.get("house") != house:
            ex["house"] = house
            changed = True
        if changed:
            self._save()
        return changed

    def remove(self, mid) -> bool:
        mid = int(mid)
        self.deleted.add(mid)              # tombstone: no volver a adoptarlo en transiciones
        n = len(self.maps)
        self.maps = [x for x in self.maps if x["id"] != mid]
        self._save()
        return len(self.maps) != n

    def readd_allowed(self, mid):
        """Permite volver a registrar un id borrado (p. ej. si se recrea un mapa)."""
        self.deleted.discard(int(mid))

    def set_house(self, mid, house: str) -> dict | None:
        # alias local de la casa: el robot (field 17) NO lo pisa al recargar el mapa
        m = next((x for x in self.maps if x["id"] == int(mid)), None)
        if m is not None:
            m["house_alias"] = (house or "").strip()
            self._save()
        return m

    def rename(self, mid, alias: str) -> dict | None:
        m = next((x for x in self.maps if x["id"] == int(mid)), None)
        if m is not None:
            m["alias"] = (alias or "").strip()
            self._save()
        return m

    def set_rooms(self, mid, rooms: list) -> bool:
        """Cachea las habitaciones de un mapa (id, nombre, tipo de estancia y tipo de suelo).
        Se usa para el backup y para poder RESTAURARLAS si el robot las pierde. Solo guarda
        si cambian (para no reescribir el fichero en cada frame de mapa)."""
        m = next((x for x in self.maps if x["id"] == int(mid)), None)
        if m is None or m.get("rooms") == rooms:
            return False
        m["rooms"] = rooms
        self._save()
        return True

    def as_list(self, active_id=None) -> list[dict]:
        return [{"id": m["id"], "name": m.get("alias") or m.get("name") or f"Mapa {m['id']}",
                 "house": m.get("house_alias") or m.get("house", ""), "active": (m["id"] == active_id)}
                for m in self.maps]
