"""Tras reiniciar, HA sigue mostrando los m² y el tiempo de la última limpieza (no 0): salen del historial."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
D = tempfile.mkdtemp(); os.chdir(D)
os.environ.update(DATA_DIR=D, CONGA_MODE="mock", MQTT_HOST="")
clean = lambda i, area, dur: {"id": i, "kind": "clean", "area": area, "duration": dur, "rooms": [], "room_ids": []}
with open("history.json", "w") as f:
    json.dump({"entries": [clean(1, 40.0, 50), clean(2, 12.5, 18), clean(3, 0, 1), {"id": 4, "kind": "fault"}]}, f)
from backend import app as A
from backend.history import HistoryStore


class Client:
    def __init__(self): self.pubs = {}
    def publish(self, t, p, retain=True): self.pubs[t] = p


br = A.ctx.mqtt; br.client = c = Client(); s = br.robot.state
T = lambda k: c.pubs.get(f"conga/{br.node}/{k}")
s.state, s.area, s.clean_time = "docked", 0, 0
br.publish_state()
assert (T("area"), T("time")) == (12.5, 18), c.pubs      # la de 0 m² y el aviso no cuentan
s.state = "cleaning"; br.publish_state()
assert (T("area"), T("time")) == (0, 0), c.pubs           # limpieza nueva: empieza de cero
s.area, s.clean_time = 3.2, 4; br.publish_state()
s.state, s.area, s.clean_time = "docked", 0, 0; br.publish_state()
assert (T("area"), T("time")) == (3.2, 4), c.pubs
# sin historial, como hasta ahora
br._stat_last = {}; br.seed_last_clean(HistoryStore("vacio.json").last_clean()); br.publish_state()
assert (T("area"), T("time")) == (0, 0), c.pubs
print("ok")
