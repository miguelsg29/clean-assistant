"""Una limpieza programada que se deja habitaciones (puerta cerrada) lo dice en la Actividad y en HA. Y al
arrancar no se publica «inactivo» en HA antes de saber cómo está el robot."""
import datetime, json, os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
D = tempfile.mkdtemp(); os.chdir(D)
os.environ.update(DATA_DIR=D, CONGA_MODE="mock", MQTT_HOST="", SUPERVISOR_TOKEN="x")
from backend import app as A
from conga_core import commands as cmd
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot

c, s, M = A.ctx, A.ctx.robot.state, 1700000000
s.map_head_id, A.BACKEND_NAME = M, "new"
A._match_schedule = lambda ts: "Profunda"
c.schedules.upsert({"name": "Profunda", "mapid": M, "rooms": [{"room": r} for r in (11, 10, 14, 12)]})
c.schedules.upsert({"name": "Profunda", "id": "otro", "mapid": M + 1, "rooms": [{"room": 99}]})
posts = []
A._supervisor_post = lambda path, p: posts.append((path.rsplit("/", 1)[1], p))


def clean(rooms, battery=85, home=False, sched=True, zone=False):
    """Hace una limpieza por esas habitaciones y devuelve su entrada y lo que se manda a HA."""
    posts.clear(); c.robot.home_ts = 0.0
    c.clean_trigger["ts"] = 0 if sched else time.time()
    s.battery = battery
    for r in rooms or [None]:
        s.state, s.cleaning_room, s.area, s.clean_time = "cleaning", r, 9.0, 12
        A._track_session()
    if zone: c.session["zone"] = True
    if home: c.robot.home_ts = time.time()
    s.state = "docked"
    c.session["start"] -= 1; c.session["start"] += len(c.history.entries) / 1000     # id distinto cada vez
    e = A._track_session(); time.sleep(0.05)
    return e, list(posts)


e, p = clean([14, 12])
assert len(e["skipped"]) == 2 and e["room_ids"] == [14, 12], e
assert p[0][0] == "create" and all(n in p[0][1]["message"] for n in e["skipped"] + ["Profunda"]), p
assert "{" not in p[0][1]["message"]
e, p = clean([11, 10, 14, 12])
assert "skipped" not in e and p == [("dismiss", {"notification_id": "clean_assistant_skipped"})], (e, p)
assert "skipped" not in clean([14], home=True)[0], "lo mandó a la base el usuario"
assert "skipped" not in clean([14], battery=20)[0], "vuelve a recargar"
assert "skipped" not in clean([])[0], "el robot no dice por dónde pasa"
assert "skipped" not in clean([14], zone=True)[0]
e, p = clean([14], sched=False)
assert e["type"] == "manual" and "skipped" not in e and p == [], (e, p)
A.BACKEND_NAME = "legacy"
assert "skipped" not in clean([14])[0]
A.BACKEND_NAME = "new"
c.schedules.upsert({"name": "profunda ", "id": "repetido", "mapid": M, "rooms": [{"room": 10}]})
assert "skipped" not in clean([14])[0], "dos horarios con el mismo nombre: no se sabe cuál es"

# el robot apunta cuándo se le manda volver
r = RealRobot(RobotConfig(did=1, userid=2, sn="TESTSN0000000001"), logger=lambda m: None)
r.command(cmd.pause()); assert r.home_ts == 0
r.command(cmd.home()); assert time.time() - r.home_ts < 5


class Client:
    def __init__(self): self.pubs = []
    def publish(self, t, p, retain=True): self.pubs.append((t, p))


br = c.mqtt; br.client = cl = Client()
for a in ("_dock_last", "_dock_pending"):
    br.__dict__.pop(a, None)
states = lambda: [json.loads(p)["state"] for t, p in cl.pubs if t == br.t_state]
s.state = "unknown"; br.publish_state()
assert states() == [], states()
s.state = "docked"; br.publish_state()
assert states() == ["docked"], states()
s.state = "idle"; br.publish_state()
assert states() == ["docked", "docked"], "el filtro de docked/idle sigue"
print("ok")
