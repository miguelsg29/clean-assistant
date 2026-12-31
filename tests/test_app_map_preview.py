"""En Cloud + Local, la vista previa de otro mapa que pide la app oficial no se toma por el actual. Y las
actualizaciones automáticas se comprueban en cada conexión y con lo que el robot le dice a la nube."""
import json, os, struct, sys, time, zlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import commands as cmd
from conga_core import map as cmap
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot

UP, DOWN, BIND = "robot->nube", "nube->robot", "sweeper-transmit/transmit/to_bind"
A, B = 1700000001, 1700000002


def vi(n):
    out = b""
    while n > 127:
        out += bytes([n & 127 | 128]); n >>= 7
    return out + bytes([n])


def ld(f, b): return vi(f << 3 | 2) + vi(len(b)) + b


def frame(name, x, w=20):
    g = bytearray(cmap.GRID_W * cmap.GRID_H)
    for y in range(380, 420):
        g[y * cmap.GRID_W + x:y * cmap.GRID_W + x + w] = b"\x0a" * w
    pb = ld(4, ld(1, bytes(g))) + ld(12, vi(8) + vi(10) + ld(2, name.encode()))
    return b"sweeper-map/robot/syn_no_cache" + zlib.compress(pb)


def msg(d): return json.dumps({"tag": BIND, "content": json.dumps(d)}).encode()
def ack(d): return json.dumps({"service": BIND, "content": json.dumps({"data": d})}).encode()
def rooms(): return [x["name"] for x in r.map["rooms"]]


sent, seen = [], []
r = RealRobot(RobotConfig(), logger=lambda m: None)
r.command = lambda c: sent.append(c) or {"result": 0}
r.on_map = lambda: seen.append(rooms())
r.state.map_head_id = A
SALON, TERRAZA = frame("Salon", 300), frame("Terraza", 500)
r._observe(DOWN, msg(cmd.get_map_all(A))); r._observe(UP, SALON)
assert rooms() == ["Salon"] and len(seen) == 1
r._observe(DOWN, msg(cmd.get_map_all(B))); r._observe(UP, TERRAZA)
assert rooms() == ["Salon"] and len(seen) == 1, "la vista previa no es el mapa actual"
r._observe(DOWN, msg(cmd.get_map_all(A))); r._observe(UP, frame("Salon", 300, 24))
assert len(seen) == 2, "el actual se sigue atendiendo"
r._preview = (time.time() - r.PREVIEW_S - 1, B); r._observe(UP, SALON)
assert len(seen) == 3, "pasado el plazo, como siempre"
# si la app cambia de mapa, el nuevo vale aunque el robot aún no haya informado del cambio
r._observe(DOWN, msg(cmd.select_map(B))); r._observe(DOWN, msg(cmd.get_map_all(B))); r._observe(UP, TERRAZA)
assert rooms() == ["Terraza"]
r._selected_map, r.state.map_head_id = None, None
r._observe(DOWN, msg(cmd.get_map_all(A))); r._observe(UP, SALON)
assert rooms() == ["Salon"], "sin saber el mapa activo, como siempre"
for bad in ({"control": "getMapAll"}, {"control": "getMapAll", "maplist": []}, {"control": "getMapAll", "maplist": [3]},
            {"control": "selectMapPlan", "type": 1}):
    r._observe(DOWN, msg(bad))
print("OK vista previa de otro mapa")

OFF = cmd.set_upgrade(False)
sent.clear(); r.ota_enforce = 0; r.state.auto_upgrade = 0
r._observe(UP, ack({"control": "get_device_info", "auto_upgrade": 0})); assert sent == []
r._observe(UP, ack({"control": "get_device_info", "auto_upgrade": 1}))
assert sent == [OFF] and r.state.auto_upgrade == 0
r._observe(DOWN, msg({"control": "get_device_info"})); assert sent == [OFF]
r.ota_enforce = 1; r._observe(UP, ack({"control": "get_device_info", "auto_upgrade": 1}))
assert sent == [OFF] and r.state.auto_upgrade == 1, "si el usuario las quiere, se respetan"

asks = lambda: sum(c == cmd.query("get_upgrade_config", r.cfg.userid) for c in sent)
r.ota_enforce = r.state.auto_upgrade = 0; r.state.collect_freq = 0; sent.clear()
r._diag = {"quiet": 0, "info": 0}                       # así queda en cada conexión
r._query_startup(); assert asks() == 1, "se pregunta aunque ya se crea saberlo"
r._parse_ack({"control": "get_upgrade_config", "auto_upgrade": 1}); assert OFF in sent
r._query_startup(); assert asks() == 1, "ya ha contestado"
r._diag = {"quiet": 0, "info": 0}; sent.clear()
for _ in range(9): r._query_startup()
assert asks() == 4, "si no contesta, no insiste sin fin"
print("OK actualizaciones automáticas")
