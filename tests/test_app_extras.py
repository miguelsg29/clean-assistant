"""Lo que tenía la app oficial y faltaba: calibrar, varias franjas de «No molestar», voz, nombre y bolsa."""
import asyncio, json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MODE="mock", MQTT_HOST="", DATA_DIR=TMP)
os.chdir(TMP)
import backend.app as A
from backend.bag import BagCare
from conga_core import commands as cmd
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot

W = lambda o, b, e: {"is_open": o, "begin_time": b, "end_time": e}
post = lambda p: asyncio.run(A.post_command(p))

# --- robot real: lee todas las franjas y cuenta las respuestas de la calibración ---
r = RealRobot(RobotConfig(), logger=lambda m: None)
r._parse_ack({"control": "get_quiet", "quiet_count": 2, "quiet_list": [dict(W(1, 1380, 585), quietID=0), dict(W(0, 840, 960), quietID=1)]})
assert r.state.quiet == W(1, 1380, 585) and r.state.quiet_list == [W(1, 1380, 585), W(0, 840, 960)]
r._parse_ack({"control": "get_quiet", "quiet_count": 0, "quiet_list": []})
assert r.state.quiet["is_open"] == 0 and r.state.quiet_list == []
r._parse_ack({"control": "get_quiet"}); assert r.state.quiet_list == []
r._note_ack({"control": "device_ctrl", "ctrltype": 3, "result": 0}); assert not getattr(r, "calib_acks", [])
r._note_ack({"control": "device_ctrl", "ctrltype": 1, "result": 0}); assert r.calib_acks == [0]
# con una sola franja, la orden es la de siempre
assert cmd.set_quiet(True, 10, 20) == {"control": "set_quiet", "quiet_count": 1, "quiet_list": [dict(W(1, 10, 20), quietID=0)]}

rob, sent = A.ctx.robot, []
orig = rob.command
rob.command = lambda c: sent.append(c) or orig(c)

# --- varias franjas ---
assert post({"action": "quiet", "is_open": True, "begin": 1380, "end": 585, "extra": [W(1, 840, 960)]})["ok"]
assert sent[-1]["quiet_count"] == 2 and [q["quietID"] for q in sent[-1]["quiet_list"]] == [0, 1]
assert rob.state.quiet_list == [W(1, 1380, 585), W(1, 840, 960)]
assert post({"action": "quiet", "is_open": False, "begin": 1380, "end": 585})["ok"]        # sin tocar la segunda
assert sent[-1]["quiet_list"][1]["begin_time"] == 840 and rob.state.quiet_list[0]["is_open"] == 0
post({"action": "quiet", "is_open": False, "begin": 1, "end": 2, "extra": []}); assert sent[-1]["quiet_count"] == 1
post({"action": "quiet", "is_open": False, "begin": 1, "end": 2, "extra": [W(1, 3, 4)] * 9}); assert sent[-1]["quiet_count"] == A.MAX_QUIET

# --- desde Home Assistant tampoco se pierden ---
class Msg:
    def __init__(s, t, p): s.topic, s.payload, s.retain = t, p.encode(), False
class Cli:
    def __init__(s): s.pubs = []
    def publish(s, t, p="", retain=False, qos=0): s.pubs.append((t, p))
m = A.ctx.mqtt
m.client, m.robot = Cli(), rob
rob.state.quiet, rob.state.quiet_list = W(1, 1380, 585), [W(1, 1380, 585), W(1, 840, 960)]
m._on_message(None, None, Msg(f"conga/{m.node}/quiet_begin/set", "22:00"))
assert [q["begin_time"] for q in sent[-1]["quiet_list"]] == [1320, 840] and rob.state.quiet_list[0]["begin_time"] == 1320

# --- voz ---
assert post({"action": "voice_type", "value": 3})["ok"] and sent[-1] == {"control": "setVoiceType", "Voice": 3}
assert not post({"action": "voice_type", "value": 99})["ok"]
assert json.load(open(A.ctx.prefs_path, encoding="utf-8"))["voice_type"] == 3

# --- calibrar ---
rob.state.online = True
def calib(acks, state="idle", charging=False, wm=0):
    rob.state.state, rob.state.charging, rob.state.work_mode = state, charging, wm
    n = len(sent)
    def command(c):
        sent.append(c); rob.calib_acks += acks; return {"result": 0}
    rob.command = command
    return post({"action": "calibrate"}), len(sent) - n
A.CALIB_S = 1
assert calib([0, 0]) == ({"ok": True}, 1) and sent[-1] == {"result": 0, "control": "device_ctrl", "ctrltype": 1, "operation": 1}
assert calib([0, 0], "cleaning", wm=2)[0]["ok"], "parado tras moverlo a mano"
for args in (("docked", True), ("cleaning", False, 36), ("paused",)):
    res, n = calib([0, 0], *args); assert not res["ok"] and n == 0, args
assert not calib([0])[0]["ok"] and not calib([1, 0])[0]["ok"]

# --- nombre ---
assert A.set_name({"value": "  Robot   del salón "})["name"] == "Robot del salón" and A.get_info()["name"] == "Robot del salón"
cfg = [json.loads(p) for t, p in m.client.pubs if t.endswith("/config") and p]
assert cfg and all(c["device"]["name"] == "Robot del salón" for c in cfg)
A.ctx.ui_prefs["name"] = ""; A.set_name({"value": "X"}); A.ctx.ui_prefs["name"] = ""; A._load_prefs()
assert A.ctx.ui_prefs["name"] == "X"
m.client.pubs.clear(); A.set_name({"value": ""})
assert all(json.loads(p)["device"]["name"] == m._model_names()[0] for t, p in m.client.pubs if t.endswith("/config") and p)

# --- bolsa ---
p = os.path.join(TMP, "b.json"); b = BagCare(p); D = 86400
assert b.summary() == {"days": 0, "age": 0, "due": False, "changed_ts": None}
b.set_days(60, now=1000); assert not b.summary(1000 + 59 * D)["due"] and b.summary(1000 + 60 * D)["due"]
b.set_days(90, now=5 * D); assert b.summary(1000 + 60 * D)["age"] == 60, "cambiar el plazo no pone el contador a 0"
b.reset(now=2000 + 60 * D); assert BagCare(p).summary(2000 + 61 * D)["age"] == 1
m.client.pubs.clear(); m.announce_bag(); assert not m.client.pubs, "desactivado: nada en Home Assistant"
assert A.set_bag_days({"value": 60})["days"] == 60 and not A.set_bag_days({"value": None})["ok"]
due = [t for t, p in m.client.pubs if "_bag_" in t and p]; assert len(due) == 2, due
n = len(m.client.pubs); m.publish_bag(); assert len(m.client.pubs) == n, "sin cambios no se repite"
A.ctx.bag_care.data["changed_ts"] = 1
m._on_message(None, None, Msg(f"conga/{m.node}/bag/reset", "reset")); assert A.ctx.bag_care.summary()["age"] == 0
A.set_bag_days({"value": 0}); assert [p for t, p in m.client.pubs if "_bag_" in t][-2:] == ["", ""]
print("ok")
