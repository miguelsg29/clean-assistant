"""Las conexiones que acepta el servidor legacy llevan TCP keepalive: así un robot que se apaga sin
cerrar la conexión se detecta (online=False) en lugar de quedarse el estado antiguo para siempre."""
import os, socket, sys, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core.config import RobotConfig
from conga_core.legacy import robot as R

PORTS = {"cmd": 15010, "map": 15030, "rtc": 15050}
robot = R.LegacyRobot(RobotConfig(), logger=lambda m: None, host="127.0.0.1", ports=PORTS)
robot.start()

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

client = socket.create_connection(("127.0.0.1", PORTS["cmd"]))
for _ in range(50):                       # el servidor registra la conexión en _kind
    if robot._kind:
        break
    time.sleep(0.1)
check(robot._kind, "el servidor aceptó la conexión")
srv_side = next(iter(robot._kind))
check(srv_side.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE) != 0, "SO_KEEPALIVE activo")
if hasattr(socket, "TCP_KEEPIDLE"):
    g = lambda o: srv_side.getsockopt(socket.IPPROTO_TCP, o)
    check(g(socket.TCP_KEEPIDLE) == R.KEEPALIVE_IDLE_S, "TCP_KEEPIDLE")
    check(g(socket.TCP_KEEPINTVL) == R.KEEPALIVE_INTERVAL_S, "TCP_KEEPINTVL")
    check(g(socket.TCP_KEEPCNT) == R.KEEPALIVE_PROBES, "TCP_KEEPCNT")
client.close()

# un sistema sin esas opciones (o que las rechaza) no debe romper la conexión
class Refuses:
    def setsockopt(self, *a): raise OSError("no soportado")
R._enable_keepalive(Refuses())
check(True, "setsockopt que falla se ignora")
print(f"ok ({ok} comprobaciones)")
