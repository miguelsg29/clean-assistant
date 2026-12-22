"""App: bucle que aguanta errores, zona al momento, lo que toca, copias, habitaciones sin nombre y diagnóstico."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import asyncio, json, tempfile, time
D = tempfile.mkdtemp()
os.chdir(D)
os.environ.update(DATA_DIR=D, CONGA_MODE="mock", CONGA_BACKEND="new", MQTT_HOST="", UI_PASSWORD="clave-larga", ROBOT_DID="123456")
from backend import app as A
from conga_core import commands as cmd
c, run = A.ctx, asyncio.run
sent = []
real = c.robot.command
c.robot.command = lambda x: (sent.append(x), real(x))[1]
kinds = lambda: [x["control"] for x in sent]

# --- bucle
A.LOOP_S = 0.01
calls = {"tick": 0, "mqtt": 0}
def tick():
    calls["tick"] += 1
    raise RuntimeError("fallo de prueba")
old_tick, c.robot.tick = c.robot.tick, tick
old_pub, c.mqtt.publish_state = c.mqtt.publish_state, lambda: calls.__setitem__("mqtt", calls["mqtt"] + 1)
async def few():
    t = asyncio.create_task(A._loop()); await asyncio.sleep(0.4); assert not t.done(); t.cancel()
run(few())
c.robot.tick, c.mqtt.publish_state = old_tick, old_pub
assert calls["tick"] > 3 and calls["mqtt"] > 3, calls
assert sum("fallo de prueba" in l and "error en" in l for l in A.diag.log_lines) == 1, "un aviso, no uno por vuelta"
print("OK el bucle sigue tras un error")

# --- zona dibujada
MID = 1700000000
c.robot.state.map_head_id = MID
SQ = [[0, 0], [2, 0], [2, 1], [0, 1]]
c.zones.add("clean2", SQ, "Alfombra", mapid=MID)
sent.clear(); A.AREA_WAIT_S = 0.3
r = run(A.post_command({"action": "clean_zone", "points": SQ, "twice": True}))
modes = lambda: [(x["type"], x["value"]) for x in sent if x["control"] == "set_mode"]
# modo Área, zona y arrancar ESE modo; con (0, 1) el 8090 vuelve a Auto y limpia toda la casa
# y antes de la zona, get_map con el mapa activo y máscara 2: sin eso el 8090 no arranca
assert kinds() == ["set_mode", "get_map", "get_map", "set_area", "set_mode"] and modes() == [(6, 4), (6, 1)], sent
assert [(x["mapid"], x["mask"]) for x in sent if x["control"] == "get_map"] == [(MID, 5), (MID, 2)], sent
assert c.robot.state.work_mode == 30
assert A._state_dict()["zone_now"] == SQ, "se dibuja mientras limpia"
assert c.robot.state.state == "cleaning"
assert run(A.post_command({"action": "clean_zone", "points": SQ}))["ok"] is False, "ocupado"
z = sent[3]
v = z["virwallList"][0]
assert v["name"] == "" and 0 < v["ID"] < 100000
assert [(float(q["PointX"]), float(q["PointY"])) for q in v["PointList"]] == [(0, 1), (0, 0), (2, 0), (2, 1)], v
rev = A._clean_zone_control({"points": SQ[::-1]})["virwallList"][0]["PointList"]
assert rev == v["PointList"], "da igual en qué sentido se dibuje"
assert r["ok"] and z["control"] == "set_area" and z["area_type"] == 3 and len(z["virwallList"]) == 1, z
assert z["virwallList"][0]["area_type"] == 1 and z["virwallList"][0]["Type"] == cmd.AREA_TWICE
assert len(c.zones.zones) == 1, "no se guarda"
for bad in ({}, {"points": [[0, 0]]}, {"points": "x"}, {"points": [[0, 0], [1, 1], [float("nan"), 2]]}):
    assert run(A.post_command({"action": "clean_zone", **bad}))["ok"] is False, bad
# si el robot no confirma la zona, no se arranca nada
c.robot.state.state, c.robot.state.work_mode, zc = "docked", 0, c.zone_clean
ok_cmd, c.robot.command = c.robot.command, lambda x: (sent.append(x), {"result": 0})[1]
sent.clear(); assert run(A.post_command({"action": "clean_zone", "points": SQ}))["ok"] is False
assert set(modes()) == {(6, 4), (0, 4)} and modes()[-1] == (0, 4), sent
# la tiene (35) pero tarda en arrancar: se insiste SOLO con el arranque de zona
class Slow:
    def __init__(self, n): self.n = n
    def __call__(self, x):
        sent.append(x)
        if x["control"] == "set_mode":
            t = (x["type"], x["value"])
            if t[1] == 4: c.robot.state.work_mode = 35 if t[0] == 6 else 0
            elif t == (6, 1):
                self.n -= 1
                if self.n == 0: c.robot.state.work_mode, c.robot.state.state = 30, "cleaning"
        elif x["control"] == "get_map" and x["mask"] == 5: c.robot.state.work_mode = 0
        elif x["control"] == "set_area": c.robot.state.work_mode = 35
        return {"result": 0}
c.robot.command = Slow(3); sent.clear()
assert run(A.post_command({"action": "clean_zone", "points": SQ}))["ok"] is True
assert modes() == [(6, 4), (6, 1), (6, 1), (0, 4), (6, 1)], sent
# y si no arranca nunca, se dice y se deja el modo del usuario; jamás (0, 1)
c.robot.state.state, c.robot.state.work_mode, c.zone_clean = "docked", 0, None
c.robot.command = Slow(99); sent.clear()
r = run(A.post_command({"action": "clean_zone", "points": SQ}))
assert r["ok"] is False and "arrancado" in r["error"] and c.zone_clean is None, r
assert modes().count((6, 1)) == 2 * A.AREA_TRIES and modes()[-1] == (0, 4) and (0, 1) not in modes(), sent
c.robot.command, c.zone_clean = ok_cmd, zc
sent.clear(); c.robot.state.state = "docked"; A._restore_areas_step()
assert sent == [], "aún no ha salido de la base"
c.robot.state.state = "cleaning"; A._track_session(); A._restore_areas_step()
assert c.session["zone"] is True
c.session["area"], c.session["time"] = 2.0, 5
c.robot.state.state = "docked"; e = A._track_session(); A._restore_areas_step(); A._restore_areas_step()
assert A._state_dict()["zone_now"] is None
assert e["zone"] is True and kinds() == ["set_mode", "set_area"] and sent[1]["area_type"] == 2 and modes() == [(0, 4)], sent
print("OK zona al momento, y se reponen las guardadas")

# un aviso en el mismo milisegundo en que empieza la limpieza no la borra del registro
_ts = 1797962286.379
c.history.add({"id": int(_ts * 1000), "kind": "fault", "code": 525})
e = A._finish_session({"start": _ts, "rooms": [], "area": 5.52, "time": 8, "type": "manual", "zone": True})
assert e and e["zone"] is True and c.history.entries[-1] is e, e
assert c.history.add(dict(e)) is None, "la misma limpieza no se duplica"
print("OK aviso y limpieza a la vez")

# --- limpiar alrededor de puntos
c.zone_clean, c.session = None, None
c.robot.state.state, c.robot.state.work_mode = "docked", 0
sent.clear(); r = run(A.post_command({"action": "clean_points", "points": [[1, 1], [1.5, 5]]}))
assert r["ok"] and kinds() == ["get_map", "set_mult_navigation"], (r, sent)
assert (sent[0]["mapid"], sent[0]["mask"]) == (MID, 3) and c.robot.state.state == "cleaning"
assert sent[1] == {"control": "set_mult_navigation", "ctrl_value": 1, "mapid": MID,
                   "robotRoute": [{"x": 1.0, "y": 1.0}, {"x": 1.5, "y": 5.0}]}, sent
assert A._state_dict()["points_now"] == [[1, 1], [1.5, 5]] and A._state_dict()["zone_now"] is None
c.robot.state.state = "docked"
for bad in ({}, {"points": []}, {"points": [[0, 0]] * 11}, {"points": [[0, float("inf")]]}):
    assert run(A.post_command({"action": "clean_points", **bad}))["ok"] is False, bad
c.robot.command = lambda x: (sent.append(x), {"result": 0})[1]; c.robot.state.work_mode = 0; sent.clear()
assert run(A.post_command({"action": "clean_points", "points": [[1, 1]]}))["ok"] is False
assert "set_mult_navigation" not in kinds() and modes() == [(0, 4)], sent
c.robot.command, c.zone_clean = ok_cmd, None
print("OK limpiar por puntos")

# --- lo que toca
c.robot.map = {"bbox": [0, 0, 30, 20], "rooms": [{"id": 10, "name": "Sala", "named": True}, {"id": 11, "name": "Baño", "named": True},
               {"id": 12, "name": "Habitación 12", "named": True, "placeholder": True}, {"id": 70, "name": "x", "named": False}]}
# ids separados: el historial descarta los repetidos, y en una máquina rápida todo cae en el mismo ms
c.history.add({"id": int(time.time() * 1000) + 1000, "kind": "clean", "map_id": MID, "room_ids": [10], "duration": 20})
assert [x["id"] for x in A.get_due_rooms()["rooms"]] == [11, 12]
sent.clear(); assert run(A.post_command({"action": "clean_due"}))["ok"]
assert sent[-1]["roomsID"] == [11, 12] and c.mqtt.due_provider() == [11, 12]
assert run(A.set_due_days({"value": 99}))["days"] == 30 and json.load(open("prefs.json"))["due_days"] == 30
c.history.add({"id": int(time.time() * 1000) + 2000, "kind": "clean", "map_id": MID, "room_ids": [11, 12], "duration": 20})
sent.clear(); assert run(A.post_command({"action": "clean_due"}))["none_due"] and sent == []
print("OK lo que toca")

# --- nombrar una habitación sin nombre
A._remember_rooms(); assert "12" not in c.room_cache[str(MID)]
c.robot.map["rooms"].append({"id": 13, "name": "Habitación 13", "named": True, "placeholder": True})
sent.clear(); assert run(A.room_update({"room": 12, "name": "Cocina"}))["ok"]
info = {x["roomID"]: x["roomName"] for x in sent[-1]["roomInfo"]}
assert info == {10: "Sala", 11: "Baño", 12: "Cocina", 13: ""}, info
assert next(x for x in c.robot.map["rooms"] if x["id"] == 12)["placeholder"] is False
print("OK nombrar habitaciones")

# --- copias
c.house_maps.record_active(MID, "Casa")
assert A.backups.daily().endswith("-diaria.json") and A.backups.daily() is None, "una al día"
assert A.backups.make("borrar").endswith("-diaria.json"), "sin cambios no se repite"
c.zones.add("nogo", SQ, "Escalera", mapid=MID)
time.sleep(1.1); run(A.post_command({"action": "pending_map", "save": True}))
run(A.maps_wipe())
assert c.zones.zones == [] and c.house_maps.maps == []
lst = A.get_backups()["backups"]
assert lst[0]["reason"] == "mapa" and (lst[0]["zones"], lst[0]["maps"]) == (2, 1), lst
c.robot.state.map_head_id = None
assert run(A.restore_backup({"name": lst[0]["name"]}))["ok"] and len(c.zones.zones) == 2 and c.house_maps.maps[0]["id"] == MID
for bad in ("../zones.json", "x", None, "20260101-000000-diaria.json"):
    assert run(A.restore_backup({"name": bad}))["ok"] is False, bad
for i in range(30):
    c.zones.zones[0]["name"] = f"n{i}"; A.backups.make("diaria", time.time() + i * 60 + 60)
assert sum(n.endswith("-diaria.json") for n in A.backups._names()) == 7
print("OK copias")

# --- diagnóstico
c.zones.zones[1]["name"] = "Escalera de Ana"
print("zona Escalera de Ana en 192.168.1.9 con clave-larga")
t = A.get_diagnostics()["text"]
assert "Ana" not in t and "192.168" not in t and "clave-larga" not in t and "versión: " + A.app.version in t, t
assert "sin nombre" in t
print("OK diagnóstico")
