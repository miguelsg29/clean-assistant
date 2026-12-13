"""El robot legacy no informa de la habitación que limpia: se deduce de la celda bajo su posición."""
import base64, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core.config import RobotConfig
from conga_core.legacy.robot import LegacyRobot

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

# rejilla 4x2: fila 0 = [hab 10, hab 10, hab 10 ya limpiada (60), sin explorar]
#              fila 1 = [hab 11, hab 11, segmento sin nombre (62), pared (255)]
cells = bytes([10, 10, 60, 0,
               11, 11, 62, 255])
r = LegacyRobot(RobotConfig(), logger=lambda m: None, host="127.0.0.1",
                ports={"cmd": 17010, "map": 17030, "rtc": 17050})
r.map = {"cells_b64": base64.b64encode(cells).decode(), "bbox": [0, 0, 4, 2],
         "world": {"min_x": 0.0, "min_y": 0.0, "res": 0.05},
         "rooms": [{"id": 10, "named": True}, {"id": 11, "named": True},
                   {"id": 62, "named": False}]}

def at(cx, cy):                                  # pose del robot en la celda (cx, cy), en metros
    r._on_pose({"x": cx * 0.05, "y": cy * 0.05, "phi": 0.0})
    return r.state.cleaning_room

r.state.state = "cleaning"
check(at(0, 0) == 10, "celda de la habitación 10")
check(at(0, 1) == 11, "celda de la habitación 11")
check(at(2, 0) == 10, "segmento «ya limpiado» 60 = habitación 10")
check(at(2, 1) is None, "segmento sin nombre que no es «ya limpiado»")
check(at(3, 0) is None, "celda sin explorar")
check(at(3, 1) is None, "pared")
check(at(9, 9) is None, "fuera de la rejilla")
check(at(1, 0) == 10, "otra celda de la 10")
for bad in (float("nan"), float("inf")):         # una pose rara no lanza excepción
    r._on_pose({"x": bad, "y": 0.0, "phi": 0.0})
    check(r.state.cleaning_room is None, f"pose {bad}")
r.state.state = "docked"
check(at(0, 0) is None, "fuera de una limpieza no hay habitación")
r.state.state = "cleaning"
r.map = None
r._update_cleaning_room()
check(r.state.cleaning_room is None, "sin mapa no hay habitación")
print(f"ok ({ok} comprobaciones)")
