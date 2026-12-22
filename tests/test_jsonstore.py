"""Un fichero de datos a medias (corte de luz) se recupera de su copia, y guardar nunca lo deja a medias."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import json, tempfile
from conga_core import jsonstore
from backend.zones import ZoneStore
from backend.schedules import ScheduleStore
from backend.maps import MapStore
from backend.history import HistoryStore
from backend.battery import BatteryHealth
from backend.sensors import SensorCare

d = tempfile.mkdtemp()
logs = []
P = lambda n: os.path.join(d, n)


def cut(path):
    """Deja el fichero a medias, como un corte de luz mientras se escribía."""
    raw = open(path, encoding="utf-8").read()
    open(path, "w", encoding="utf-8").write(raw[:len(raw) // 2])


SQ = [[0, 0], [1, 0], [1, 1], [0, 1]]
z = ZoneStore(P("zones.json"))
for i in range(3):
    z.add("nogo", SQ, f"Z{i}", mapid=1)
ZoneStore(P("zones.json"))                   # un arranque normal: deja la copia
cut(P("zones.json"))
z = ZoneStore(P("zones.json"))
assert [x["name"] for x in z.zones] == ["Z0", "Z1", "Z2"], z.zones
assert os.path.exists(P("zones.json.corrupt"))
z.add("nogo", SQ, "Z3", mapid=1)
assert len(ZoneStore(P("zones.json")).zones) == 4
print("OK zonas recuperadas y sigue guardando")

# el resto de almacenes, igual
s = ScheduleStore(P("schedules.json")); s.upsert({"name": "Noche", "rooms": []})
m = MapStore(P("maps.json")); m.record_active(5, "Casa"); m.remove(9)
h = HistoryStore(P("history.json")); h.add({"id": 1})
b = BatteryHealth(P("battery.json")); b.data["discharged_pct"] = 250.0; b._save()
c = SensorCare(P("sensors.json")); c.data["seconds"] = 7200.0; c._save(0)
for cls, f in ((ScheduleStore, "schedules.json"), (MapStore, "maps.json"), (HistoryStore, "history.json"),
               (BatteryHealth, "battery.json"), (SensorCare, "sensors.json")):
    cls(P(f)); cut(P(f))
assert ScheduleStore(P("schedules.json")).plans[0]["name"] == "Noche"
m = MapStore(P("maps.json")); assert m.maps[0]["id"] == 5 and 9 in m.deleted
assert HistoryStore(P("history.json")).entries == [{"id": 1}]
assert BatteryHealth(P("battery.json")).data["discharged_pct"] == 250.0
assert SensorCare(P("sensors.json")).data["seconds"] == 7200.0
print("OK horarios, mapas, historial, batería y sensores")

# sin copia: se avisa, se aparta lo dañado y se empieza de cero
open(P("x.json"), "w").write('{"a": [1, 2')
assert jsonstore.load(P("x.json"), {"v": 1}, log=logs.append) == {"v": 1}
assert open(P("x.json.corrupt")).read() == '{"a": [1, 2' and any("no hay copia" in l for l in logs)
open(P("y.json"), "w").write("[1]")          # JSON válido pero de otro tipo
assert jsonstore.load(P("y.json"), {}, log=logs.append) == {}
assert jsonstore.load(P("no.json"), 7) == 7

# un guardado que falla no toca lo que había, y se avisa una sola vez
assert jsonstore.save(P("w.json"), {"a": 1})
logs.clear()
for _ in range(3):
    assert jsonstore.save(P("w.json"), {"a": object()}, log=logs.append) is False
assert json.load(open(P("w.json"))) == {"a": 1} and len(logs) == 1, logs
real = jsonstore.os.replace
def fail(*a): raise OSError("disco lleno")
jsonstore.os.replace = fail
assert jsonstore.save(P("w.json"), {"a": 2}, log=logs.append) is False
jsonstore.os.replace = real
assert json.load(open(P("w.json"))) == {"a": 1}
print("OK sin copia, tipo distinto y guardado fallido")
