"""Mapa temporal sin guardar (#12): HA conserva las habitaciones del último mapa guardado y el aviso
del robot, que llega cada ~5 s, sale en el log una sola vez."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import asyncio, tempfile
D = tempfile.mkdtemp()
os.chdir(D)
os.environ.update(DATA_DIR=D, CONGA_MODE="mock", CONGA_BACKEND="new", MQTT_HOST="", ROBOT_DID="123456")
from backend import app as A
from backend.maps import MapStore
from conga_core import jsonstore
from conga_core.config import RobotConfig
from conga_core.legacy.packet import Packet
from conga_core.legacy import mapdecode
from conga_core.legacy.robot import SAVE_ECHO_S, LegacyRobot

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

# --- log: una línea por mapa pendiente, no una por aviso
logs = []
r = LegacyRobot(RobotConfig(), logger=logs.append, host="127.0.0.1", ports={"cmd": 1, "map": 2, "rtc": 3})
r._attach = lambda sock: None
push = lambda: r._handle(None, Packet("DEVICE_MAPID_PUSH_HAS_WAITING_BE_SAVED", b"", device_id=7))
lines = lambda: sum("pendiente de guardar" in l for l in logs)
for _ in range(5):
    push()
check(r.state.pending_map is True and lines() == 1, "un solo aviso en el log")
r.command({"control": "setSaveMap", "isSave": 1})
check(r._map_answered is None, "la respuesta no salió: el próximo aviso cuenta")
push()
check(r.state.pending_map is True and lines() == 2, "sigue pendiente")
# el robot manda un aviso más justo al guardar (visto en un 4090): no vuelve a quedar pendiente
r._send = lambda op, fields: {"result": 0}
r.command({"control": "setSaveMap", "isSave": 1})
push()
check(r.state.pending_map is False and lines() == 2, "aviso cruzado con la respuesta")
r._map_answered -= SAVE_ECHO_S
push()
check(r.state.pending_map is True and lines() == 3, "si insiste, es que sigue pendiente")

# --- al guardarlo cambian el id y el estado, no la rejilla: también es un mapa nuevo para la app
grid = bytearray(800 * 800)
grid[400 * 800 + 400:400 * 800 + 410] = bytes([10]) * 10
frame = {"head": {"map_head_id": 0, "size_x": 800, "size_y": 800, "min_x": -20.0, "min_y": -20.0,
                  "resolution": 0.05}, "grid": bytes(grid), "rooms": [{"id": 10, "name": "room0"}]}
decode, mapdecode.decode_map = mapdecode.decode_map, lambda payload: frame
maps = []
r.on_map = lambda *a: maps.append((r.state.map_head_id, r.state.pending_map))
r._on_map(b""); r._on_map(b"")
check(maps == [(0, True)], "el mismo mapa no se repite")
frame["head"]["map_head_id"] = 5
r._on_map(b"")
r.state.pending_map = False
r._on_map(b""); r._on_map(b"")
check(maps == [(0, True), (5, True), (5, False)], "guardado con la misma rejilla")
frame["rooms"] = [{"id": 10, "name": "Cocina"}]
r._on_map(b""); r._on_map(b"")
check(len(maps) == 4, "habitación renombrada")
mapdecode.decode_map = decode

# --- habitaciones en HA
c = A.ctx
s, SAVED = c.robot.state, 1700000000
room = lambda rid, name: {"id": rid, "name": name, "type": None, "material": None, "named": bool(name)}
HOME = [room(10, "Cocina"), room(11, "Salón")]
published = []
c.mqtt.publish_discovery = lambda: published.append(sorted(c.mqtt._disc_rooms()))
sent = []
c.mqtt._cmd = sent.append
ha = lambda: sorted(c.mqtt._disc_rooms())

def on_map(mid, rooms):                      # llega un mapa del robot
    s.map_head_id = mid
    c.robot.map = {"name": "Casa", "rooms": rooms, "house": {"name": "", "maps": []}}
    c.robot.on_map()

async def legacy():
    A.LEGACY = True
    s.pending_map, s.state = None, "docked"
    on_map(SAVED, HOME)
    check(ha() == [10, 11] and c.house_maps.saved == SAVED, "mapa guardado")
    # se pierde a media limpieza: mapa 0 y sin habitaciones, y el aviso aún tarda en llegar
    s.state = "cleaning"
    n = len(published)
    on_map(0, [])
    check(ha() == [10, 11], "perdido, antes del aviso")
    on_map(0, [room(2, "")])
    check(ha() == [10, 11], "segmento sin nombre")
    on_map(SAVED, [room(2, "")])
    check(ha() == [10, 11], "mismo id, sin habitaciones")
    s.state, s.pending_map = "docked", True
    on_map(0, [room(10, "Temporal")])
    check(ha() == [10, 11], "pendiente de guardar")
    check(len(published) == n, "no se republica el descubrimiento")
    check(c.house_maps.saved == SAVED, "el temporal no cuenta como guardado")
    check(MapStore(c.house_maps.path).saved_map()["id"] == SAVED, "se conserva al reiniciar")
    c.mqtt._clean_rooms([10])
    check(sent == [], "no se limpia por habitaciones con los ids de otro mapa")
    # descartar: vuelve el guardado
    s.pending_map = False
    on_map(SAVED, HOME)
    check(ha() == [10, 11] and A._held_rooms() is None, "descartado")
    c.mqtt._clean_rooms([10])
    check(any(x["control"] == "setRoomClean" for x in sent), "vuelve a poder limpiarse")
    # guardar: pasan a anunciarse las del nuevo
    s.pending_map = True
    on_map(0, [])
    s.pending_map = False
    on_map(SAVED + 1, [room(12, "Despacho")])
    check(ha() == [12] and published[-1] == [12] and c.house_maps.saved == SAVED + 1, "guardado")
    # reiniciar el mapa a propósito: no hay nada que conservar
    command, c.robot.command = c.robot.command, lambda x: {"ok": False, "error": "robot no conectado"}
    await A.post_command({"action": "reset_map"})
    check(c.house_maps.saved == SAVED + 1, "el reinicio no llegó al robot")
    c.robot.command = lambda x: {"result": 0}
    await A.post_command({"action": "reset_map"})
    c.robot.command = command
    on_map(0, [])
    check(ha() == [] and published[-1] == [], "sin mapa tras reiniciarlo")

async def newgen():
    A.LEGACY = False
    s.pending_map, s.state = None, "docked"
    on_map(SAVED, HOME)
    s.state = "mapping"
    on_map(SAVED + 5, [room(10, "")])
    check(ha() == [10, 11], "gen. nueva: creando un mapa")
    s.state, s.pending_map = "docked", True
    on_map(SAVED + 5, [room(20, "Nueva")])
    check(ha() == [10, 11], "gen. nueva: pendiente")
    s.pending_map = False
    c.robot.on_update()                      # deja de avisar sin mandar otro mapa
    check(ha() == [20] and published[-1] == [20], "gen. nueva: guardado")
    s.pending_map = True                     # el 6090 puede avisar sobre su propio mapa activo (#17)
    on_map(SAVED, HOME)
    s.pending_map = None
    on_map(SAVED, HOME)
    s.pending_map = True
    on_map(SAVED, HOME + [room(12, "Baño")])
    check(ha() == [10, 11, 12], "gen. nueva: aviso sobre el mapa activo, sin congelar sus habitaciones")

async def main():
    async with A.lifespan(A.app):
        await legacy()
        await newgen()
asyncio.run(main())

# --- maps.json anterior a este dato: solo se deduce si no hay duda
P = os.path.join(D, "old.json")
m = lambda i: {"id": i, "name": "", "house": "", "alias": ""}
jsonstore.save(P, {"maps": [m(0), m(5)], "deleted": []})
check(MapStore(P).saved_map()["id"] == 5, "un único mapa")
jsonstore.save(P, {"maps": [m(5), m(6)], "deleted": []})
check(MapStore(P).saved_map() is None, "varios: no se adivina")
print(f"ok ({ok} comprobaciones)")
