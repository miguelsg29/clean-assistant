"""«Limpiar lo que toca»: días desde la última limpieza de cada habitación."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import datetime
from backend.due import clamp_days, due_rooms

now = datetime.datetime(2026, 5, 20, 9, 0).timestamp()
at = lambda days, h=12: int((datetime.datetime(2026, 5, 20, h) - datetime.timedelta(days=days)).timestamp() * 1000)
E = lambda days, ids, **k: {"id": at(days), "kind": "clean", "map_id": 1, "room_ids": ids, "duration": 20, **k}
R = {10: {"name": "Sala"}, 11: {"name": "Baño"}, 12: {"name": "Cocina"}}
ids = lambda entries, days=3, m=1: [(r["id"], r["days"]) for r in due_rooms(R, entries, m, days, now)]

assert ids([]) == [(10, None), (11, None), (12, None)]
assert ids([E(3, [10]), E(2, [11]), E(9, [12])]) == [(12, 9), (10, 3)]      # 3 días de calendario: toca
assert ids([E(9, [10, 11, 12]), E(0, [10])]) == [(11, 9), (12, 9)]           # manda la más reciente
assert ids([E(1, [])]) == []                                                 # toda la casa
assert len(ids([E(1, [], duration=2)])) == 3                                 # cortada al empezar: no cuenta
assert len(ids([E(1, [], source="nube")])) == 3                              # no dice qué habitaciones
assert len(ids([E(1, [10, 11, 12], zone=True)])) == 3                        # zona dibujada
assert len(ids([E(1, [10, 11, 12], map_id=2)])) == 3                         # otro mapa
assert len(ids([{"id": at(1), "kind": "fault", "map_id": 1}])) == 3
assert [clamp_days(v) for v in (0, 99, "4", None)] == [1, 30, 4, 3]
print("OK lo que toca")
