"""Estado con mensajes parciales (#30): lo que no viene en el mensaje se conserva."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core.state import RobotState

s = RobotState()
s.update_from_report({"workMode": 1, "chargeStatus": 0, "faultCode": 0, "battary": 150})
assert s.state == "cleaning" and not s.charging and s.battery == 75, s
s.update_from_report({"battary": 140, "cleanSize": 500})          # sin workMode ni chargeStatus
assert s.state == "cleaning" and s.battery == 70 and s.area == 5.0, s
s.update_from_report({"workMode": 0, "chargeStatus": 1, "faultCode": 2105})
assert s.state == "docked" and s.charging and s.fault == 2105, s
s.update_from_report({"workMode": 0})                                # sin chargeStatus: sigue en la base
assert s.state == "docked" and s.charging, s
s.update_from_report({"workMode": 0, "chargeStatus": 0})             # sale de la base
assert s.state == "idle" and not s.charging, s
s.update_from_report({"workMode": 0, "chargeStatus": 0, "faultCode": 999})
assert s.state == "error", s
s.update_from_report({"workMode": 1})                                # sin faultCode: el fallo sigue
assert s.state == "error" and s.fault == 999, s
s.update_from_report({"workMode": 4, "chargeStatus": 0, "faultCode": 0})   # pausa del 3890
assert s.state == "paused", s
print("OK estado parcial")
