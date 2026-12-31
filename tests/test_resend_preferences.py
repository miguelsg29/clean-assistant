"""Reenvío antes de limpiar: ajustes y zonas por separado. Las zonas del robot no se pierden, y si las
prohibidas no se pueden enviar no se empieza a limpiar; con los ajustes, se limpia igual."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(CONGA_MODE="mock", MQTT_HOST="", DATA_DIR=tempfile.mkdtemp())
from backend import app as A

run, ctx, bridge = asyncio.run, A.ctx, A.ctx.mqtt
sent, replies = [], {}


def command(control):
    sent.append(control)
    return replies.get(control["control"], {"result": 0})


def kinds():
    return [c["control"] for c in sent]


def options(settings=False, zones=False):
    ctx.ui_prefs.update(resend_before_clean=settings, resend_restrictions_before_clean=zones)
    sent.clear(), replies.clear()


def wall(kind, *pts):
    return {"kind": kind, "points_m": [list(p) for p in pts]}


ctx.robot.command = command
ctx.robot.state.map_head_id, ctx.robot.state.state = 77, "docked"

# las dos opciones se guardan por separado
assert run(A.set_resend_before_clean({"value": True}))["resend_before_clean"] is True
assert A.get_info()["resend_restrictions_before_clean"] is False
assert run(A.set_resend_restrictions_before_clean({"value": True}))["resend_restrictions_before_clean"] is True
ctx.ui_prefs.update(resend_before_clean=False, resend_restrictions_before_clean=False)
A._load_prefs()
assert ctx.ui_prefs["resend_before_clean"] and ctx.ui_prefs["resend_restrictions_before_clean"]
# antes era una sola: quien la tenía activada no se queda sin reenviar las zonas prohibidas
for old, new, want in ((True, None, True), (False, None, False), (True, False, False)):
    prefs = {"resend_before_clean": old, **({} if new is None else {"resend_restrictions_before_clean": new})}
    Path(ctx.prefs_path).write_text(json.dumps(prefs), encoding="utf-8")
    A._load_prefs()
    assert ctx.ui_prefs["resend_restrictions_before_clean"] is want, prefs

ctx.zones.zones = [{"id": 1, "kind": "nogo", "name": "CA", "mapid": 77, "points": [[2, 0], [3, 0]]},
                   {"id": 2, "kind": "clean", "name": "Limpieza", "mapid": 77, "points": [[4, 0], [5, 1]]},
                   {"id": 3, "kind": "nogo", "name": "Otro mapa", "mapid": 88, "points": [[9, 9], [9, 12]]}]
ctx.robot.map = {"rooms": [], "stored_zones": [wall("nogo", (0, 0), (1, 0))]}

options(settings=True)
A._resend_zones_and_prefs()
assert sent and not {"set_area", "set_virwall"} & set(kinds()), "solo ajustes"

options(zones=True)
A._resend_zones_and_prefs()
assert kinds() == ["set_virwall", "set_area"] and len(sent[0]["virwallList"]) == 2, "las de CA y la de la app"

# ni la misma zona dos veces (redondeo, puntos al revés) ni las que el robot aún tenga de otro mapa
ctx.robot.map["stored_zones"] = [wall("nogo", (3.0000001, 0), (2, 0)), wall("nogo", (9, 9), (9, 12))]
options(zones=True)
A._resend_zones_and_prefs()
assert len(sent[0]["virwallList"]) == 1

# «sin fregona» sigue siéndolo
ctx.robot.map["stored_zones"] = [wall("nomop", (6, 6), (7, 6), (7, 7), (6, 7))]
options(zones=True)
A._resend_zones_and_prefs()
assert sorted(w["Type"] for w in sent[0]["virwallList"]) == [200, 301]

# sin zonas en CA no se manda nada: una lista vacía borraría las del robot
saved, ctx.zones.zones = ctx.zones.zones, []
for m in (ctx.robot.map, None):
    ctx.robot.map, kept = m, ctx.robot.map
    options(zones=True)
    assert run(A.post_command({"action": "start"}))["ok"] is True
    assert not {"set_area", "set_virwall"} & set(kinds())
    ctx.robot.map = kept
ctx.zones.zones = saved


def nothing_started(why):
    """Ninguna forma de empezar a limpiar sigue adelante, y la web dice por qué."""
    ctx.schedules.plans = [{"id": "p", "rooms": [{"room": 1}]}]
    starts = {"start": lambda: run(A.post_command({"action": "start"})),
              "clean_rooms": lambda: run(A.post_command({"action": "clean_rooms", "rooms": [1]})),
              "horario": lambda: run(A.schedule_run({"id": "p"}))}
    for name, start in starts.items():
        ctx.clean_error = None
        sent.clear()
        r = start()
        assert r["ok"] is False and r["code"] == "pre_clean_failed", (why, name, r)
        assert set(kinds()) <= {"set_virwall"} and A._state_dict()["last_clean_error"] == r["error"], (why, name)
    for topic, payload in ((bridge.t_cmd, "start"), (bridge.t_cmd, "clean_spot"),
                           (f"conga/{bridge.node}/room_command", "1"), (f"conga/{bridge.node}/plan_run", "p")):
        ctx.clean_error = None
        sent.clear()
        bridge._on_message(None, None, SimpleNamespace(topic=topic, payload=payload.encode(), retain=False))
        assert set(kinds()) <= {"set_virwall"} and ctx.clean_error, (why, topic)
    now = A.datetime.datetime.now()
    ctx.schedules.plans = [{"id": "due", "name": "Toca", "mapid": 77, "time": now.strftime("%H:%M"),
                            "days": ["lun", "mar", "mie", "jue", "vie", "sab", "dom"], "rooms": [{"room": 1}]}]
    ctx.legacy_sched["fired"], ctx.legacy_sched["last"] = {}, None
    sent.clear()
    run(A._run_due_schedules_legacy())
    assert set(kinds()) <= {"set_virwall"} and not ctx.legacy_sched["fired"] and ctx.legacy_sched["last"] is None


good = ctx.robot.map
options(zones=True)
ctx.robot.map = None
nothing_started("sin mapa")
ctx.robot.map = ctx.cached_map = dict(good)
nothing_started("mapa guardado en disco: puede no ser el de ahora")
ctx.robot.map, ctx.cached_map = good, None
replies["set_virwall"] = {"ok": False, "error": "robot no conectado"}
nothing_started("el robot no las acepta")

# un robot que no admite zonas prohibidas limpia igual
for answer in ({"ok": False, "unsupported": True, "error": "x"}, {"ok": False, "error": "'set_virwall' no soportado (tuya)"}):
    replies["set_virwall"] = answer
    assert run(A.post_command({"action": "start"}))["ok"] is True

# los ajustes que no admita (Rowenta, legacy…) no impiden limpiar, ni desde la web ni desde HA
options(settings=True)
replies["set_preference"] = {"ok": False, "error": "'set_preference' no soportado (robeye)"}
assert run(A.post_command({"action": "clean_rooms", "rooms": [1]}))["ok"] is True
assert "setRoomClean" in kinds()
sent.clear()
bridge._on_message(None, None, SimpleNamespace(topic=f"conga/{bridge.node}/room_command", payload=b"1", retain=False))
assert "setRoomClean" in kinds()

# si el robot rechaza la propia orden de limpiar, se dice
options()
replies.update({k: {"ok": False, "error": "robot no conectado"} for k in ("set_mode", "setRoomClean")})
for action in ({"action": "start"}, {"action": "clean_rooms", "rooms": [1]}):
    r = run(A.post_command(action))
    assert r["ok"] is False and r["code"] == "command_failed" and r["error"] == "robot no conectado"

# el aviso desaparece cuando empieza una limpieza
options()
ctx.clean_error, ctx.session = "algo", None
ctx.robot.state.state = "cleaning"
A._track_session()
assert A._state_dict()["last_clean_error"] is None
print("OK reenvío de ajustes y de zonas antes de limpiar")
