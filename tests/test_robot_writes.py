"""Lo que se manda al robot no se mezcla: una orden espera a que acabe la respuesta que se esté enviando.
Dos escrituras a la vez en la misma conexión TLS la estropean, y el robot la corta."""
import json
import os
import sys
import tempfile
import threading

os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core import ws
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot

SN = "500400000001"


class Sock:
    """Conexión que se queda escribiendo hasta `go_on` y apunta si alguien escribe mientras tanto."""

    def __init__(self):
        self.busy, self.overlaps, self.sent = threading.Lock(), 0, []
        self.writing, self.go_on = threading.Event(), threading.Event()

    def sendall(self, data):
        if not self.busy.acquire(blocking=False):
            self.overlaps += 1
            return
        try:
            self.writing.set()
            assert self.go_on.wait(5)
            self.sent.append(bytes(data))
        finally:
            self.busy.release()

    def close(self):
        pass


def order_during(reply, sock, name):
    """Manda una orden mientras `reply` está contestando por `sock`."""
    reply.start()
    assert sock.writing.wait(5), f"sin respuesta a {name}"
    order = threading.Thread(target=r.command, args=({"control": "x"},))
    order.start()
    order.join(0.1)                    # tiempo de sobra para pisarla, si no esperase
    sock.go_on.set()
    order.join(5), reply.join(5)
    assert not sock.overlaps and len(sock.sent) == 2, (name, sock.overlaps, len(sock.sent))
    print("OK una orden no pisa la respuesta a", name)


def msg(service, content=None, **kw):
    return json.dumps({"service": "sweeper-robot-center/" + service, "traceId": "1", "content": content, **kw}).encode()


r = RealRobot(RobotConfig(did=111, sn=SN, mac="aa:bb:cc:00:00:01"), logger=lambda m: None)
r._query_startup = lambda: None
r._apply_report = lambda d, query=True: None
REPORT = json.dumps({"data": {"workMode": 0}})
cases = {"libuwsc": b"libuwsc", "login": msg("auth/login", {"sn": SN}), "heart-beat": msg("heart-beat"),
         "informe": msg("device/report_data", REPORT), "otro servicio": msg("device/lo-que-sea", "{}")}
for name, payload in cases.items():
    r._sock = sock = Sock()
    order_during(threading.Thread(target=r._handle_msg, args=(sock, payload)), sock, name)

# ping: la respuesta sale de _handle_conn
frames = iter([(0x9, b"hola"), (None, None)])
r._sock, sock = None, Sock()
ws.read_frame = lambda s: next(frames)
r._handshake = lambda s: True
order_during(threading.Thread(target=r._handle_conn, args=(sock,)), sock, "un ping")

# otra conexión no espera: una vieja que se ha quedado colgada escribiendo no retrasa a la nueva
new, stuck = Sock(), Sock()
new.go_on.set()
t = threading.Thread(target=ws.send, args=(stuck, "x"))
t.start()
assert stuck.writing.wait(5)
reply = threading.Thread(target=r._handle_msg, args=(new, cases["login"]))
reply.start()
reply.join(3)
assert len(new.sent) == 1 and not stuck.sent, "la conexión nueva ha esperado a la vieja"
stuck.go_on.set()
t.join(5)
print("OK una conexión colgada no retrasa a otra")
