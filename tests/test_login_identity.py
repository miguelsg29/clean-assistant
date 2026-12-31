"""El login dice qué robot es: a otro robot no se le da la identidad del nuestro ni se le deja quitarle
la conexión, y el SN o la MAC que falten se aprenden de él. Robots simulados sobre un socket local."""
import json
import os
import socket
import sys
import tempfile
import threading
import time

TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from conga_core import ws
from conga_core.config import IDENTITY_PATH, RobotConfig, load_identity, real_mac, real_sn, save_identity
from conga_core.robot import RealRobot, cmap

SN_A, MAC_A = "500400000001", "aa:bb:cc:00:00:01"
SN_B, MAC_B = "500400000002", "aa:bb:cc:00:00:02"
EXAMPLE = RobotConfig()


def server(**ids):
    r = RealRobot(RobotConfig(**{"did": 111, "sn": SN_A, "mac": MAC_A, **ids}), logger=lambda m: r.logs.append(m))
    r.logs = []
    r._query_startup = lambda: None      # sin consultas: solo interesa la respuesta al login
    return r


def wait(cond, what):
    end = time.time() + 5
    while not cond():
        assert time.time() < end, f"no ocurrió: {what}"
        time.sleep(0.01)


class Robot:
    """Robot simulado conectado a `srv`, con el handshake y las tramas de verdad."""

    def __init__(self, srv):
        self.s, other = socket.socketpair()
        self.s.settimeout(5)
        self.thread = threading.Thread(target=srv._handle_conn, args=(other,), daemon=True)
        self.thread.start()
        self.s.sendall(b"GET / HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: AAAA\r\n\r\n")
        assert b"101" in ws.recv_http_headers(self.s)

    def send(self, data):
        ws.send(self.s, data if isinstance(data, bytes) else json.dumps(data), mask=True)

    def recv(self):
        """Siguiente mensaje del servidor; None si ha cerrado la conexión (si no llega nada, falla)."""
        try:
            op, payload = ws.read_frame(self.s)
        except ConnectionError:
            return None
        return None if op is None or op == 8 else json.loads(payload)

    def login(self, content):
        self.send({"service": "sweeper-robot-center/auth/login", "traceId": "1",
                   "content": content if isinstance(content, (str, type(None))) else json.dumps(content)})
        return self.recv()

    def close(self):
        self.s.close()
        self.thread.join(5)
        assert not self.thread.is_alive()


def identity(resp):
    d = resp["result"]["data"]
    return resp["result"]["id"], d["SN"], d["MAC"]


def login_once(srv, content):
    rb = Robot(srv)
    resp = rb.login(content)
    rb.close()
    return resp


# --- valores de relleno ---
assert [real_sn(x) for x in (None, "", " ", 0, EXAMPLE.sn, "PON_AQUI_EL_SN_DE_TU_ROBOT")] == [""] * 6
assert [real_sn(x) for x in (True, 1.5, [SN_A], {"sn": SN_A})] == [""] * 4, "solo texto o número"
assert real_sn(500400000001) == SN_A and real_sn(f" {SN_A} ") == SN_A
assert [real_mac(x) for x in (None, "", EXAMPLE.mac, "00:00:00:00:00:00", "no-es-mac")] == [""] * 5
assert real_mac("AA-BB-CC-00-00-01") == MAC_A

# --- nuestro robot: se le responde como siempre ---
a = server()
assert identity(login_once(a, {"sn": SN_A, "mac": MAC_A.upper()})) == ("111", SN_A, MAC_A)
assert not any("otro robot" in x or "aprendido" in x for x in a.logs)

# --- otro robot: no se le responde, se avisa una vez y no se toca nuestra identidad ---
for _ in range(3):
    assert login_once(a, {"sn": SN_B, "mac": MAC_B}) is None
assert login_once(a, {"sn": SN_B}) is None, "sin MAC tampoco"
assert (a.cfg.did, a.cfg.sn, a.cfg.mac) == (111, SN_A, MAC_A)
assert sum("LOGIN de otro robot" in x and SN_B in x for x in a.logs) == 1, "un aviso, no uno por intento"
# la barra escapada es JSON válido: el login es el mismo y tampoco se le responde
rb = Robot(a)
rb.send(b'{"service":"sweeper-robot-center\\/auth\\/login","content":{"sn":"%s"}}' % SN_B.encode())
assert rb.recv() is None
rb.close()
# pasado un rato se vuelve a avisar
a._foreign_log[SN_B] -= a.FOREIGN_LOG_S + 1
assert login_once(a, {"sn": SN_B, "mac": MAC_B}) is None
assert sum("LOGIN de otro robot" in x for x in a.logs) == 2

# --- el otro robot no le quita la conexión al que ya está funcionando ---
a = server()
ra = Robot(a)
assert ra.login({"sn": SN_A, "mac": MAC_A})
wait(lambda: a.state.online, "A en línea")
sock_a = a._sock
a.reconnected, a._got_map = False, True
reports = []
a._apply_report = reports.append
REPORT = {"service": "sweeper-robot-center/device/report_data", "content": json.dumps({"data": {"workMode": 1}})}
ra.send(REPORT)
assert ra.recv()["result"] is True and len(reports) == 1
rb = Robot(a)
rb.send(REPORT)
rb.send(b"\x78\x9c syn_no_cache")             # y un mapa
rb.send(b"libuwsc")                           # mensajes antes de decir quién es
assert ws.read_frame(rb.s)[1] == b"libuwsc"
rb.send({"service": "heart-beat", "traceId": "1"})
assert rb.recv()["service"] == "heart-beat"
assert a._sock is sock_a, "sin un login aceptado no se queda la sesión"
assert len(reports) == 1 and not any("mapa" in x for x in a.logs), "ni cambia el estado del nuestro"
assert rb.login({"sn": SN_B, "mac": MAC_B}) is None
rb.close()
assert a._sock is sock_a and a.state.online is True
assert a.reconnected is False and a._got_map is True, "la sesión del nuestro sigue como estaba"
assert a.command({"control": "x"}) == {"result": 0}
assert json.loads(ra.recv()["content"]) == {"control": "x"}, "los comandos siguen llegando al nuestro"

# --- nuestro robot reconecta antes de que muera su conexión vieja: manda la nueva ---
ra2 = Robot(a)
assert ra2.login({"sn": SN_A, "mac": MAC_A})
sock_a2 = a._sock
assert sock_a2 is not sock_a and a.reconnected is True and a._got_map is False
ra.send({"service": "heart-beat", "traceId": "1"})      # último mensaje rezagado de la vieja
assert ra.recv()["service"] == "heart-beat"
assert a._sock is sock_a2, "la conexión vieja no recupera la sesión"
ra.close()
assert a._sock is sock_a2 and a.state.online is True
ra2.close()
assert a._sock is None and a.state.online is False, "al irse el nuestro sí se marca desconectado"

# --- reconecta mientras se decodifica un mapa de la conexión vieja: ese mapa ya no cuenta ---
decoding, go_on = threading.Event(), threading.Event()


def fake_decode(payload):
    which = payload.split()[-1].decode()
    if which != "nuevo":
        decoding.set()
        assert go_on.wait(5)
    if which == "vacio":
        raise ValueError("mapa vacío")
    return {"name": which, "bbox": [0, 0, 1, 1], "rooms": [], "cells_b64": which, "robot": None}


real_decode, cmap.decode_map = cmap.decode_map, fake_decode
for old in ("viejo", "vacio"):
    decoding.clear()
    go_on.clear()
    a = server()
    ra = Robot(a)
    assert ra.login({"sn": SN_A, "mac": MAC_A})
    ra.send(b"\x78\x9c syn_no_cache " + old.encode())
    assert decoding.wait(5)
    ra2 = Robot(a)
    assert ra2.login({"sn": SN_A, "mac": MAC_A})
    go_on.set()
    ra.close()                                # su hilo ya ha terminado con el mapa
    assert a.map is None and a.map_empty is False and a._got_map is False, old
    ra2.send(b"\x78\x9c syn_no_cache nuevo")
    wait(lambda: a._got_map, "el mapa de la conexión nueva")
    assert a.map["name"] == "nuevo"
    ra2.close()
cmap.decode_map = real_decode

# --- un robot que no hace login (o no dice su SN) sigue funcionando como antes ---
a = server()
rx = Robot(a)
wait(lambda: a._sock is not None, "con la sesión libre, basta con conectarse")
rx.send({"service": "heart-beat", "traceId": "1"})
assert rx.recv()["service"] == "heart-beat"
rx.close()
for content in ({"mac": MAC_B}, {}, "no-json", "[1]", None):
    assert identity(login_once(a, content)) == ("111", SN_A, MAC_A), content

# --- un robot que guardó la identidad de ejemplo (#14) recupera la suya ---
a = server()
assert identity(login_once(a, {"sn": EXAMPLE.sn, "mac": EXAMPLE.mac})) == ("111", SN_A, MAC_A)

# --- SN mal escrito en la configuración, pero la MAC es la suya: se le responde y se avisa ---
a = server(sn="500400000009")
assert identity(login_once(a, {"sn": SN_A, "mac": MAC_A})) == ("111", "500400000009", MAC_A)
assert any("corrige ROBOT_SN" in x and "se le responde" in x for x in a.logs)

# --- SN y MAC sin configurar: se aprenden del login, y desde entonces otro robot no entra ---
for sn, mac in ((EXAMPLE.sn, EXAMPLE.mac), ("PON_AQUI_EL_SN_DE_TU_ROBOT", "00:00:00:00:00:00"), ("", "")):
    a = server(sn=sn, mac=mac)
    assert identity(login_once(a, {"sn": SN_A, "mac": MAC_A})) == ("111", SN_A, MAC_A)
    assert login_once(a, {"sn": SN_B, "mac": MAC_B}) is None
    assert a.cfg.sn == SN_A
assert not os.path.exists(IDENTITY_PATH), "con los IDs puestos a mano no se crea identity.json"

# SN sin configurar, pero la MAC sí: un robot con otra MAC no es el nuestro y no se aprende de él
a = server(sn=EXAMPLE.sn)
assert login_once(a, {"sn": SN_B, "mac": MAC_B}) is None and a.cfg.sn == EXAMPLE.sn
assert identity(login_once(a, {"sn": SN_A, "mac": MAC_A})) == ("111", SN_A, MAC_A)

# un robot que no dice su SN no puede colar su MAC para pasar luego por el nuestro
a = server(mac=EXAMPLE.mac)
assert login_once(a, {"mac": MAC_B}) and a.cfg.mac == EXAMPLE.mac
assert login_once(a, {"sn": SN_B, "mac": MAC_B}) is None

# dos robots a la vez y SN sin configurar: se aprende uno y solo se responde a ese
for _ in range(10):
    a = server(sn=EXAMPLE.sn, mac=EXAMPLE.mac)
    robots, got = [Robot(a), Robot(a)], [None, None]
    start = threading.Barrier(2)

    def go(i, sn, mac):
        start.wait()
        got[i] = robots[i].login({"sn": sn, "mac": mac})

    ts = [threading.Thread(target=go, args=x) for x in ((0, SN_A, MAC_A), (1, SN_B, MAC_B))]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    [rb.close() for rb in robots]
    answered = [identity(x) for x in got if x]
    assert answered in ([("111", SN_A, MAC_A)], [("111", SN_B, MAC_B)]), answered
    assert (got[0] is None) == (a.cfg.sn == SN_B)

# --- con identity.json (auto-provisión sin MAC, p. ej. robot en otra VLAN) lo aprendido se guarda ---
save_identity({"did": 111, "userid": 111, "sn": SN_A, "project_type": "X"})
a = server(mac=EXAMPLE.mac)
assert identity(login_once(a, {"sn": SN_A, "mac": MAC_A})) == ("111", SN_A, MAC_A)
assert load_identity() == {"did": 111, "userid": 111, "sn": SN_A, "project_type": "X", "mac": MAC_A}
# ...pero nunca en el de otro robot
save_identity({"did": 222, "sn": SN_B})
login_once(server(mac=EXAMPLE.mac), {"sn": SN_A, "mac": MAC_A})
assert load_identity() == {"did": 222, "sn": SN_B}
os.remove(IDENTITY_PATH)

# --- sin identidad real no se responde a nadie ni se aprende nada (#14) ---
a = server(did=123456, sn=EXAMPLE.sn, mac=EXAMPLE.mac)
rx = Robot(a)
rx.send({"service": "sweeper-robot-center/auth/login", "content": json.dumps({"sn": SN_A, "mac": MAC_A})})
rx.send(b"libuwsc")
assert ws.read_frame(rx.s)[1] == b"libuwsc", "lo primero que llega es el keepalive: no hubo respuesta al login"
assert a.cfg.sn == EXAMPLE.sn and a.cfg.mac == EXAMPLE.mac
assert any("sin identidad real" in x for x in a.logs)
rx.close()

print("login identity OK")
