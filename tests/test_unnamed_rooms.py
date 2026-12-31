"""Las habitaciones sin nombre de un mapa guardado se listan y se pueden nombrar; los trozos temporales no (#52)."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core.map import build_map, hide_placeholders, GRID_W as W, GRID_H as H
from conga_core.state import RobotState


def mk(cells, rooms):
    """cells: valores de rejilla presentes; rooms: [(id, nombre)]."""
    g = bytearray(W * H)
    for i, v in enumerate(cells):
        for y in range(100, 110):
            for x in range(100 + i * 10, 110 + i * 10):
                g[y * W + x] = v
    return build_map({"grid": g, "rooms": [(i, n, 0, 0) for i, n in rooms], "map_name": "x"})


named = lambda m: {r["id"]: r["name"] for r in m["rooms"] if r["named"]}
assert named(mk([10, 11, 12], [])) == {i: f"Habitación {i}" for i in (10, 11, 12)}      # sin lista de habitaciones
assert named(mk([10, 11], [(10, ""), (11, None)])) == {10: "Habitación 10", 11: "Habitación 11"}
assert named(mk([10, 11, 61], [(10, "Sala"), (11, "Baño")])) == {10: "Sala", 11: "Baño"}  # 61 = Baño limpiado
assert named(mk([10, 11, 12], [(10, "Sala"), (11, "")])) == {10: "Sala", 11: "Habitación 11"}, "12 no lo declara el mapa"
m = mk([10, 60], [])                                     # sin nombres y a medio limpiar: una sola habitación
assert named(m) == {10: "Habitación 10"} and next(r for r in m["rooms"] if r["id"] == 10)["bbox"][2] == 20
assert named(mk([60], [])) == {} or list(named(mk([60], []))) == [10]
print("OK qué cuenta como habitación")

for st in (RobotState(pending_map=True), RobotState(state="mapping"), RobotState(state="cleaning", work_mode=45)):
    assert named(hide_placeholders(mk([10, 11], []), st)) == {}, st
    assert named(hide_placeholders(mk([10], [(10, "Sala")]), st)) == {10: "Sala"}
assert len(named(hide_placeholders(mk([10, 11], []), RobotState(state="docked")))) == 2
print("OK en un mapa temporal no se listan")
