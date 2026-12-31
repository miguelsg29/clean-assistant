"""Conga 3xxx/4xxx: «Eco» apaga el ventilador; se llama «Sin succión» y no se sugiere (#63)."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend.mock import MockRobot
from backend.schedules import ScheduleStore, suggested_plans
from backend.mqtt_bridge import MqttBridge


class FakeClient:
    def __init__(self): self.pubs = []
    def publish(self, topic, payload, retain=False): self.pubs.append((topic, payload, retain))
    def subscribe(self, sub): pass


class Msg:
    def __init__(self, topic, payload): self.topic, self.payload, self.retain = topic, payload.encode(), False


def bridge(backend, lang="es"):
    env = {"MQTT_HOST": "localhost", "CONGA_BACKEND": backend}
    robot = MockRobot()
    store = ScheduleStore(os.path.join(tempfile.mkdtemp(), "s.json"))
    b = MqttBridge(robot, store, lambda k, d=None: env.get(k, d), lambda: 3, lambda: {2: {"name": "Salón"}})
    b.client, b.lang_provider = FakeClient(), lambda: lang
    b.sent = []
    b._cmd = b.sent.append
    b.publish_discovery()
    cfg = [json.loads(p) for t, p, _ in b.client.pubs if t.endswith("_sel_fan/config") and p][0]
    return b, cfg


def last_state(b):
    return [p for t, p, _ in b.client.pubs if t == f"conga/{b.node}/pref/fan"][-1]


b, cfg = bridge("legacy")
assert cfg["options"] == ["Máx", "Sin succión", "Normal", "Turbo", "Eco"], cfg["options"]
for sent in ("Sin succión", "Eco"):           # el nombre nuevo y el de las automatizaciones antiguas
    b.prefs["fan"] = "Normal"; b.sent.clear()
    b._on_message(None, None, Msg(cfg["command_topic"], sent))
    assert b.prefs["fan"] == "Eco" and b.sent[0]["value"] == 1, (sent, b.prefs, b.sent)
    assert last_state(b) == "Sin succión", (sent, last_state(b))
assert bridge("legacy", "en")[1]["options"] == ["Max", "No suction", "Normal", "Turbo", "Eco"]
assert bridge("new")[1]["options"] == ["Off", "Eco", "Normal", "Turbo"]
assert bridge("robeye")[1]["options"] == ["Silencio", "Eco", "Normal", "Turbo"]

rooms = [{"id": 1, "type": 2001, "material": 3}, {"id": 2, "type": 2003, "material": 2}]
fans = lambda plans: {(p["id"], r["room"]): r["fan"] for p in plans for r in p["rooms"]}
new, old = fans(suggested_plans(rooms)), fans(suggested_plans(rooms, eco_vacuums=False))
assert new[("sug_dormitorios", 1)] == new[("sug_profunda", 1)] == "Eco", new
assert old == {k: "Normal" if v == "Eco" else v for k, v in new.items()} and "Eco" not in old.values(), old
print("OK legacy: Eco = Sin succión")
