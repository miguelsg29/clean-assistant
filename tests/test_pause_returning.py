"""Pausa que el robot convierte en «volver a la base» (7090 al acabar, #37): se cancela la vuelta."""
import json
import os
import sys
import tempfile
import threading
import time

os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core import commands as cmd
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot
import conga_core.ws as w

sent = []
w.send = lambda s, m, **k: sent.append(json.loads(json.loads(m)["content"]))
cfg = RobotConfig(); cfg.project_type = "CECOTECCRL30V-7003"
r = RealRobot.__new__(RealRobot)
r.cfg = cfg; r.log = lambda *a: None
r._lock = threading.Lock(); r._wlock = threading.Lock(); r._sock = object()
r._oneoff = None; r._prefs = {}; r.rooms_meta = lambda: {}; r.planned_rooms = (0.0, [])
r._last_fault_log = 0; r.trail = []; r._trail_last = None
r._query_startup = lambda: None; r._notify = lambda: None
from conga_core.state import RobotState
r.state = RobotState()

# el 7090 en 10 (acabó las habitaciones) ignora la pausa: se le manda cancelar la vuelta
r._apply_report({"workMode": 10, "chargeStatus": 0, "faultCode": 0})
assert r.state.state == "cleaning"
r.command(cmd.pause())
assert sent == [cmd.cancel_home()], sent
# el 10 llega justo después de la pausa: igual, y una sola vez
r._apply_report({"workMode": 1, "chargeStatus": 0}); sent.clear(); r.command(cmd.pause())
r._apply_report({"workMode": 10, "chargeStatus": 0}); r._apply_report({"workMode": 10, "chargeStatus": 0})
assert sent == [cmd.pause(), cmd.cancel_home()], sent
# si entre medias se reanudó, el 10 es el final normal de la limpieza
r._apply_report({"workMode": 1, "chargeStatus": 0}); r.command(cmd.pause()); r.command(cmd.resume()); sent.clear()
r._apply_report({"workMode": 10, "chargeStatus": 0})
assert sent == [], sent
# ya en la base sigue unos segundos en 10, y otros modelos (6090, #9) usan el 10 limpiando: pausa normal
r._apply_report({"workMode": 10, "chargeStatus": 1}); r.command(cmd.pause())
r.cfg.project_type = "CECOTECCRL30S-1001"; r._pause_ts = 0.0
r._apply_report({"workMode": 10, "chargeStatus": 0}); r.command(cmd.pause())
r._apply_report({"workMode": 10, "chargeStatus": 0})
assert sent == [cmd.pause(), cmd.pause()], sent
r.cfg.project_type = "CECOTECCRL30V-7003"

r._apply_report({"workMode": 1, "chargeStatus": 0}); r.command(cmd.pause())
sent.clear()
r._apply_report({"workMode": 5, "chargeStatus": 0, "faultCode": 0})       # se va a la base
assert sent == [cmd.cancel_home()], sent

# volver a la base pedido a propósito (sin pausa previa): no se cancela
sent.clear(); r._apply_report({"workMode": 1, "chargeStatus": 0})
r.command(cmd.home()); sent.clear()
r._apply_report({"workMode": 5, "chargeStatus": 0})
assert sent == [], sent

# una pausa antigua (más de 15 s) tampoco
r._apply_report({"workMode": 1, "chargeStatus": 0})
r.command(cmd.pause()); r._pause_ts -= 20; sent.clear()
r._apply_report({"workMode": 5, "chargeStatus": 0})
assert sent == [], sent
# limpiando una zona (30) la pausa y el reanudar son los del modo Area; el resto, los de siempre
r._apply_report({"workMode": 30, "chargeStatus": 0}); sent.clear(); r.command(cmd.pause())
r._apply_report({"workMode": 31, "chargeStatus": 0}); r.command(cmd.resume())
assert sent == [cmd.pause_area(), cmd.start_area()], sent
r._apply_report({"workMode": 37, "chargeStatus": 0}); sent.clear(); r.command(cmd.resume())
assert sent == [cmd.resume()], sent
# limpiando puntos (7) hay que repetir la lista, con 2 para pausar y 1 para reanudar
P = cmd.clean_points([(1, 2), (3, 4)], 77)
r.command(P); r._apply_report({"workMode": 7, "chargeStatus": 0}); sent.clear(); r.command(cmd.pause())
r._apply_report({"workMode": 9, "chargeStatus": 0}); r.command(cmd.resume())
assert sent == [dict(P, ctrl_value=2), P], sent
# acuses: hora y resultado; los rechazos salen en el registro
log = []; r.log = log.append
r._parse_ack({"control": "set_area", "result": 0}); r._parse_ack({"control": "set_mode", "result": 3})
assert r.acks["set_area"][1] == 0 and len(log) == 1 and "result=3" in log[0], log
print("OK pausa -> volviendo")
