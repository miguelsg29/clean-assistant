"""En Cloud + Local se atiende lo mismo que en local: mapa sin guardar, estado del 6090 y la pausa del 7090."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import json, time
from conga_core import commands as cmd
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot

sent = []
r = RealRobot(RobotConfig(), logger=lambda m: None)
r.command = lambda c: sent.append(c) or {"result": 0}
UP, DOWN = "robot->nube", "nube->robot"


def msg(service, data):
    return json.dumps({"service": service, "content": json.dumps({"data": data})}).encode()


BIND = "sweeper-transmit/transmit/to_bind"
r._observe(UP, msg(BIND, {"control": "noticeSaveMap", "mapType": 2}))
assert r.state.pending_map is True
r.state.pending_map = False
r._observe(DOWN, msg(BIND, {"control": "noticeSaveMap"}))
assert r.state.pending_map is False, "solo vale lo que dice el robot"
r._observe(UP, msg(BIND, {"control": "status", "workMode": 1, "chargeStatus": 0, "battary": 160}))
assert (r.state.state, r.state.battery) == ("cleaning", 80)
print("OK noticeSaveMap y status")

REPORT = "sweeper-robot-center/device/report_data"
r._pause_ts = time.time()
r._observe(UP, msg(REPORT, {"workMode": 5, "chargeStatus": 0}))
assert sent == [cmd.cancel_home()], sent       # la pausa que acaba «volviendo»; y ninguna consulta propia
sent.clear()
r.state.state = "cleaning"; r._pause_ts = time.time()
r._observe(DOWN, json.dumps({"tag": BIND, "content": json.dumps(cmd.home())}).encode())
r._observe(UP, msg(REPORT, {"workMode": 5, "chargeStatus": 0}))
assert sent == [], "si la app oficial manda a la base, no se cancela"
print("OK pausa")
