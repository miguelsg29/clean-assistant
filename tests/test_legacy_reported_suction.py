"""Gen. legacy: leer la succión/agua que INFORMA el robot (campos 8 y 12 del status), decodificarla y
exponerla (sensores de HA + /api/state), con el último nivel pedido como respaldo (#63)."""
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
D = tempfile.mkdtemp(); os.chdir(D)
os.environ.update(DATA_DIR=D, CONGA_MODE="mock", CONGA_BACKEND="legacy", MQTT_HOST="")
from backend import app as A
from conga_core.config import RobotConfig
from conga_core.legacy import robot as LR

# --- decodificación: escala del robot -> nombre canónico (commands.FAN / WATER), None si es raro
assert [LR.reported_fan_name(i) for i in (0, 1, 2, 3)] == ["Eco", "Normal", "Turbo", "Off"]
assert LR.reported_fan_name(9) is None and LR.reported_fan_name(None) is None
assert [LR.reported_water_name(i) for i in (10, 11, 12, 13)] == ["Off", "Bajo", "Medio", "Alto"]
assert LR.reported_water_name(99) is None and LR.reported_water_name(None) is None

# --- _apply_status guarda los crudos y lo registra una sola vez
r = LR.LegacyRobot(RobotConfig()); logs = []
r.log = lambda *a, **k: logs.append(" ".join(map(str, a)))
r._update_cleaning_room = lambda: None; r._notify = lambda: None
r._apply_status({3: [1], 8: [2], 12: [11]})
assert (r.state.reported_fan, r.state.reported_water) == (2, 11)
assert any("cleanPreference(8)=2" in l and "waterLevel(12)=11" in l for l in logs)
logs.clear(); r._apply_status({3: [1], 8: [2], 12: [11]}); assert not logs

# --- el puente publica los sensores decodificados, con respaldo, antirrepetición y solo en legacy
br = A.ctx.mqtt; br.robot = r; A.ctx.robot = r


class Client:
    def __init__(self): self.pubs = []
    def publish(self, t, p, retain=True): self.pubs.append((t, p))
    def de(self, suf): return [p for t, p in self.pubs if t.endswith(suf)]


br.client = c = Client(); br.prefs["fan"] = "Normal"; br.prefs["water"] = "Medio"
assert br.legacy, "la prueba asume backend legacy"
r.state.reported_fan, r.state.reported_water = 3, 13          # Máx (etiqueta legacy "Máx") / Alto
br._reported_sent = {}; br._pub_reported()
assert c.de("/reported_fan") == ["Máx"] and c.de("/reported_water") == ["Alto"], c.pubs
c.pubs.clear(); br._pub_reported(); assert not c.pubs, "sin cambios no republica"
r.state.reported_fan, r.state.reported_water = None, 99       # ausente / desconocido -> último pedido
br._reported_sent = {}; c.pubs.clear(); br._pub_reported()
assert c.de("/reported_fan") == ["Normal"] and c.de("/reported_water") == ["Medio"], c.pubs
r.robeye = True; br._reported_sent = {}; c.pubs.clear(); br._pub_reported()
assert not c.pubs, "en robeye (Rowenta) no se publica"
r.robeye = False

# --- al publicar el descubrimiento (broker reiniciado) se reenvía aunque no haya cambiado, y traducido
r.state.reported_fan, r.state.reported_water = 0, 10
br._pub_reported(); c.pubs.clear(); br.publish_discovery()
assert c.de("/reported_fan") == ["Sin succión"] and c.de("/reported_water") == ["Off"], c.pubs
br.lang_provider = lambda: "en"; c.pubs.clear(); br.publish_discovery()
names = [json.loads(p)["name"] for t, p in c.pubs if p and "_reported_" in t and t.endswith("/config")]
assert names == ["Suction (robot)", "Water (robot)"], names
assert c.de("/reported_fan") == ["No suction"], c.de("/reported_fan")

# --- /api/state expone 'reported' decodificado con respaldo
A.LEGACY = True
r.state.reported_fan, r.state.reported_water = 0, None
d = A._state_dict()
assert d["reported"] == {"fan": "Eco", "water": d["prefs"]["water"]}, d["reported"]
print("ok")
