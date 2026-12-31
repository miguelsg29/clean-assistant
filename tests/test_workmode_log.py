"""Un cambio de workMode que no cambia el estado de HA (p. ej. 1 -> 10 al acabar las habitaciones en el
7090) se registra en una línea, para poder distinguir esas fases en los registros (#37)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot

logs = []
r = RealRobot(RobotConfig(), logger=logs.append)
r._apply_report({"workMode": 1, "chargeStatus": 0, "battary": 150})
assert any("estado -> cleaning" in l for l in logs), logs
logs.clear()
r._apply_report({"workMode": 1, "chargeStatus": 0, "battary": 150})
assert not logs, f"sin cambios no se registra nada: {logs}"
r._apply_report({"workMode": 10, "chargeStatus": 0, "battary": 150})
assert any("workMode 1 -> 10 (sigue cleaning)" in l for l in logs), logs
logs.clear()
r._apply_report({"workMode": 10, "chargeStatus": 0, "battary": 150})
r._apply_report({"chargeStatus": 0})            # informe parcial sin workMode
assert not logs, f"repetido o sin workMode no se registra: {logs}"
print("cambio de workMode sin cambio de estado registrado OK")
