"""Los sensores de área/tiempo de HA conservan el último valor de la limpieza cuando el robot pone sus
contadores a 0 al cortarla (parar, volver a la base…), y vuelven a 0 al empezar una limpieza nueva."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend.mock import MockRobot
from backend.schedules import ScheduleStore
from backend.mqtt_bridge import MqttBridge


class FakeClient:
    def __init__(self):
        self.pubs = []

    def publish(self, topic, payload, retain=False):
        self.pubs.append((topic, payload, retain))

    def subscribe(self, sub):
        pass


ENV = {"MQTT_HOST": "localhost", "ROBOT_DID": "999888"}
tmp = os.path.join(tempfile.gettempdir(), "ca_sched_keep_stats.json")
if os.path.exists(tmp):
    os.remove(tmp)

robot = MockRobot()
br = MqttBridge(robot, ScheduleStore(tmp), lambda k, d=None: ENV.get(k, d), lambda: 1700000000, lambda: {})
fake = FakeClient()
br.client = fake
s = robot.state


def published(state, area, clean_time):
    """Publica un estado y devuelve (área, tiempo) que recibe HA."""
    s.state, s.area, s.clean_time = state, area, clean_time
    fake.pubs.clear()
    br.publish_state()
    got = {t.rsplit("/", 1)[1]: p for t, p, _ in fake.pubs if t.startswith(f"conga/{br.node}/")}
    return got.get("area"), got.get("time")


# limpieza en marcha: se publica tal cual
assert published("cleaning", 0.0, 0) == (0.0, 0), "una limpieza nueva empieza en 0"
assert published("cleaning", 12.5, 20) == (12.5, 20)
# se corta: el robot vuelve a 0 al pausar, volver o quedarse en la base -> se mantiene lo último
assert published("paused", 0.0, 0) == (12.5, 20), "la pausa no debe borrar el área/tiempo"
assert published("returning", 0.0, 0) == (12.5, 20)
assert published("docked", 0.0, 0) == (12.5, 20), "en la base se ve la última limpieza"
assert published("idle", 0.0, 0) == (12.5, 20)
# fuera de una limpieza, un valor real > 0 se publica (p. ej. al terminar sin poner a 0)
assert published("docked", 13.0, 21) == (13.0, 21)
# limpieza nueva: arranca en 0 y deja de mostrar la anterior
assert published("cleaning", 0.0, 0) == (0.0, 0), "al empezar otra limpieza vuelve a 0"
assert published("cleaning", 3.2, 4) == (3.2, 4)
assert published("docked", 0.0, 0) == (3.2, 4)
# el mapeo también es una limpieza en curso
assert published("mapping", 0.0, 0) == (0.0, 0)
# sin dato del robot no se publica nada (como antes)
assert published("docked", None, None) == (None, None)

# sin ninguna limpieza vista (p. ej. tras reiniciar el puente) se publica el 0 del robot
br2 = MqttBridge(robot, ScheduleStore(tmp), lambda k, d=None: ENV.get(k, d), lambda: 1700000000, lambda: {})
br2.client = fake
s.state, s.area, s.clean_time = "docked", 0.0, 0
fake.pubs.clear()
br2.publish_state()
assert (f"conga/{br2.node}/area", 0.0, True) in fake.pubs

print("keep last clean stats OK")
