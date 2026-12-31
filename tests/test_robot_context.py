"""RobotContext: el estado de un robot va junto y no se comparte con el de otro (#48)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend.mock import MockRobot
from backend.robot_context import RobotContext


def check(cond, msg):
    assert cond, msg
    print("OK", msg)


tmp1, tmp2 = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
d1, d2 = tmp1.name, tmp2.name
a = RobotContext(robot=MockRobot(), data_dir=d1)
b = RobotContext(robot=MockRobot(), data_dir=d2)

# mismos ficheros de siempre, en la carpeta del contexto
check(a.zones.path == os.path.join(d1, "zones.json") and a.schedules.path == os.path.join(d1, "schedules.json")
      and a.house_maps.path == os.path.join(d1, "maps.json") and a.history.path == os.path.join(d1, "history.json")
      and a.battery_health.path == os.path.join(d1, "battery_health.json")
      and a.sensor_care.path == os.path.join(d1, "sensor_care.json"), "almacenes con sus ficheros de siempre")
check([os.path.basename(p) for p in (a.firstrun_path, a.view_path, a.prefs_path, a.map_cache_path,
                                     a.link_path, a.room_names_path)]
      == ["firstrun.json", "view.json", "prefs.json", "map_cache.json", "link.json", "room_names.json"]
      and os.path.dirname(a.prefs_path) == d1, "ficheros propios de app.py con sus nombres de siempre")

# valores iniciales: los mismos que tenían las variables globales de app.py
check(a.new_map == {"pending": False, "moved": False} and a.clean_trigger == {"ts": 0.0, "rooms": []}
      and a.legacy_sched == {"fired": {}, "last": None}
      and a.ui_prefs == {"map_image_live": False, "map_image_interval": 30, "resend_before_clean": False, "resend_restrictions_before_clean": False,
                         "due_days": 3, "lang": "es", "name": ""}
      and a.session is None and a.last_fault is None and a.last_active_id is None and a.last_disc_sig is None
      and a.mqtt is None and a.room_cache == {} and a.auto_ident == {} and a.loaded_clean_prefs == {},
      "valores iniciales como antes")

# nada mutable compartido entre dos contextos (ni siquiera lo anidado)
for name in ("zones", "schedules", "house_maps", "history", "battery_health", "sensor_care", "new_map",
             "clean_trigger", "legacy_sched", "first_run", "view_settings", "ui_prefs", "loaded_clean_prefs",
             "room_cache", "auto_ident"):
    assert getattr(a, name) is not getattr(b, name), name
assert a.clean_trigger["rooms"] is not b.clean_trigger["rooms"]
assert a.legacy_sched["fired"] is not b.legacy_sched["fired"]
a.new_map["pending"] = True
a.clean_trigger["rooms"].append(3)
a.legacy_sched["fired"]["p1"] = "2026-01-01 10:00"
a.ui_prefs["lang"] = "en"
a.session, a.last_fault, a.last_active_id = {"start": 1}, 501, 7
a.auto_ident["sn"] = "SN-A"
check(b.new_map["pending"] is False and b.clean_trigger["rooms"] == [] and b.legacy_sched["fired"] == {}
      and b.ui_prefs["lang"] == "es" and b.session is None and b.last_fault is None and b.last_active_id is None
      and b.auto_ident == {}, "cambiar un contexto no toca el otro")

# lo que guarda cada uno va a su carpeta
a.zones.add("nogo", [[0, 0], [1, 0], [1, 1]], "Solo A", mapid=1)
a.history.add({"id": 1, "kind": "clean"})
check(len(a.zones.zones) == 1 and b.zones.zones == [] and b.history.entries == [], "datos separados en memoria")
with open(os.path.join(d1, "zones.json"), encoding="utf-8") as f:
    check(json.load(f), "la zona se guarda en la carpeta de A")
check(not os.path.exists(os.path.join(d2, "zones.json")) and not os.path.exists(os.path.join(d2, "history.json")),
      "y no en la de B")
check(len(RobotContext(robot=MockRobot(), data_dir=d1).zones.zones) == 1, "otro contexto sobre la misma carpeta la lee")
tmp1.cleanup()
tmp2.cleanup()
print("OK robot_context")
