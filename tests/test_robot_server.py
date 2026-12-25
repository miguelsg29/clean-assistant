"""Un solo servidor para varios robots (#48): cada conexión va al robot que dice ser en el login, y cada
petición de OTA o historial, al de su DID o SN. Si no se sabe de quién es, no se responde por otro."""
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ["DATA_DIR"] = TMP
from backend.cloud_stub import LocalCloud
from conga_core import ws
from conga_core.config import RobotConfig, make_synthetic_jwt
from conga_core.robot import RealRobot
from conga_core.server import RobotServer, find_robot

SN_A, MAC_A = "500400000001", "aa:bb:cc:00:00:01"
SN_B, MAC_B = "500400000002", "aa:bb:cc:00:00:02"
SN_X, MAC_X = "500400000009", "aa:bb:cc:00:00:09"
EXAMPLE = RobotConfig()
LOGIN = "sweeper-robot-center/auth/login"


def check(cond, msg):
    assert cond, msg
    print("OK", msg)


def wait(cond, what):
    end = time.time() + 5
    while not cond():
        assert time.time() < end, f"no ocurrió: {what}"
        time.sleep(0.01)


def robot(did, sn, mac, **kw):
    r = RealRobot(RobotConfig(did=did, userid=did, sn=sn, mac=mac, **kw), logger=lambda m: r.logs.append(m))
    r.logs, r.reports = [], []
    r._query_startup = lambda: None          # sin consultas: solo interesa a quién llega cada cosa
    r._apply_report = lambda d, query=True: r.reports.append(d)
    return r


def server(*robots, **kw):
    s = RobotServer(robots, logger=lambda m: s.logs.append(m))
    s.logs = []
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def pair():
    return robot(111, SN_A, MAC_A), robot(222, SN_B, MAC_B)


class Client:
    """Robot simulado: handshake y tramas de verdad sobre `sock`, o sobre un socket local."""

    def __init__(self, srv, sock=None):
        if sock is None:
            sock, other = socket.socketpair()
            timer = threading.Timer(srv.HANDSHAKE_S, srv._cut, args=(other,))
            timer.daemon = True
            timer.start()
            threading.Thread(target=srv._route, args=(other, timer), daemon=True).start()
        self.s = sock
        self.s.settimeout(5)
        self.s.sendall(b"GET / HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: AAAA\r\n\r\n")
        assert b"101" in ws.recv_http_headers(self.s)

    def send(self, data, opcode=0x1):
        ws.send(self.s, data if isinstance(data, bytes) else json.dumps(data), opcode=opcode, mask=True)

    def recv(self):
        """Siguiente mensaje; None si el servidor ha cerrado (si no llega nada, falla)."""
        try:
            op, payload = ws.read_frame(self.s)
        except ConnectionError:
            return None
        return None if op is None or op == 8 else json.loads(payload)

    def login(self, **content):
        self.send({"service": LOGIN, "traceId": "1", "content": json.dumps(content)})
        return self.recv()

    def report(self, n):
        self.send({"service": "sweeper-robot-center/device/report_data", "content": json.dumps({"data": {"n": n}})})
        return self.recv()

    def close(self):
        self.s.close()


def who(resp):
    """(DID, SN) con los que se ha respondido al login."""
    return resp and (int(resp["result"]["id"]), resp["result"]["data"]["SN"])


# ---- a quién señalan los datos
a, b = pair()
same_sn, no_ids = robot(333, SN_A, MAC_X), robot(EXAMPLE.did, EXAMPLE.sn, EXAMPLE.mac)
for ids, expected in (
        ({"sn": SN_A, "mac": MAC_A}, a), ({"sn": SN_B, "mac": MAC_B.upper()}, b), ({"sn": SN_A}, a),
        ({"sn": SN_A, "mac": MAC_X}, a),            # MAC que nadie tiene: manda el SN
        ({"sn": SN_X, "mac": MAC_A}, a),            # SN mal puesto, pero la MAC es la suya
        ({"mac": MAC_B}, b), ({"sn": EXAMPLE.sn, "mac": MAC_B}, b),      # no dice su SN (#14)
        ({"sn": SN_A, "mac": MAC_B}, None),         # se contradicen
        ({"sn": SN_X, "mac": MAC_X}, None), ({"sn": SN_X}, None), ({}, None), ({"sn": None, "mac": 5}, None),
        ({"sn": EXAMPLE.sn, "mac": EXAMPLE.mac}, None),        # los de relleno no señalan a nadie…
        ({"did": 111}, a), ({"did": "222"}, b), ({"did": 111, "sn": SN_A}, a), ({"did": 111, "sn": SN_B}, None),
        ({"did": 111, "jwt_did": 222}, None), ({"did": 111, "jwt_did": 999}, a), ({"jwt_did": 222}, b),
        ({"did": 999}, None), ({"did": 0}, None), ({"did": 123456}, None)):
    got = find_robot([a, b, no_ids], **ids)
    assert got is expected, (ids, got and got.cfg.did)
check(find_robot([a, b, same_sn], sn=SN_A) is None, "SN, MAC y DID señalan a un robot o a ninguno")

# ---- dos robots a la vez por el mismo puerto, con TLS
cert, key = os.path.join(TMP, "c.pem"), os.path.join(TMP, "k.pem")
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", key, "-out", cert, "-days", "2",
                "-nodes", "-subj", "/CN=prueba"], check=True, capture_output=True,
               env=dict(os.environ, MSYS_NO_PATHCONV="1"))
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain(cert, key)
client_tls = ssl.create_default_context()
client_tls.check_hostname, client_tls.verify_mode = False, ssl.CERT_NONE


def listen(srv):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(5)
    threading.Thread(target=srv._accept_loop, args=(s, tls), daemon=True).start()
    return lambda: Client(srv, client_tls.wrap_socket(socket.create_connection(s.getsockname(), timeout=5)))


a, b = pair()
srv = server(a, b)
connect = listen(srv)
cb, ca = connect(), connect()
check(who(cb.login(sn=SN_B, mac=MAC_B)) == (222, SN_B) and who(ca.login(sn=SN_A, mac=MAC_A)) == (111, SN_A),
      "cada robot recibe su identidad")
wait(lambda: a.state.online and b.state.online, "los dos en línea")
ca.report(1), cb.report(2), cb.report(3)
check([d["n"] for d in a.reports] == [1] and [d["n"] for d in b.reports] == [2, 3], "cada informe va a su robot")
a.command({"control": "para_a"}), b.command({"control": "para_b"})
check(json.loads(ca.recv()["content"]) == {"control": "para_a"}
      and json.loads(cb.recv()["content"]) == {"control": "para_b"}, "cada comando llega a su robot")

# ---- uno reconecta: el otro ni se entera, y la conexión vieja no molesta a la nueva
sock_b = b._sock
b.reconnected = False
ca2 = connect()
assert who(ca2.login(sn=SN_A, mac=MAC_A)) == (111, SN_A)
sock_a = a._sock
ca.close()
wait(lambda: any("desconectado" in x for x in a.logs), "el fin de la conexión vieja")
check(a._sock is sock_a and a.state.online and b._sock is sock_b and b.state.online and not b.reconnected,
      "la reconexión de uno no afecta al otro")
ca2.close()
wait(lambda: not a.state.online, "A desconectado")
check(b.state.online and cb.report(4) and len(b.reports) == 3, "si uno se va, el otro sigue")

# ---- robots que no se reconocen: ni respuesta, ni cambios, ni avisos repetidos
state = (a.cfg.sn, a.cfg.mac, b.cfg.sn, b.cfg.mac)
for ids in ({"sn": SN_X, "mac": MAC_X}, {"sn": SN_X}, {"sn": SN_X}, {}, {"sn": EXAMPLE.sn, "mac": EXAMPLE.mac},
            {"sn": SN_A, "mac": MAC_B}):
    c = Client(srv)
    assert c.login(**ids) is None, ids
    c.close()
for content in ("no-json", "[1]", None, 7):
    c = Client(srv)
    c.send({"service": LOGIN, "content": content})
    assert c.recv() is None, content
    c.close()
check(state == (a.cfg.sn, a.cfg.mac, b.cfg.sn, b.cfg.mac) and b._sock is sock_b and a._sock is None
      and sum(SN_X in x for x in srv.logs) == 1 and not any(SN_X in x for x in a.logs + b.logs),
      "a un robot desconocido no se le responde, y se avisa una vez")
srv._unknown_log[SN_X] -= srv.UNKNOWN_LOG_S + 1
rejected = [Client(srv) for _ in range(8)]
threads = [threading.Thread(target=c.login, kwargs={"sn": SN_X}) for c in rejected]
[t.start() for t in threads], [t.join(5) for t in threads], [c.close() for c in rejected]
check(sum(SN_X in x for x in srv.logs) == 2, "pasado un rato se vuelve a avisar, y una sola vez")
c = Client(srv)
assert who(c.login(sn=SN_A, mac=MAC_X)) == (111, SN_A)
c.send({"service": LOGIN, "traceId": "2", "content": json.dumps({"sn": SN_B, "mac": MAC_B})})
check(c.recv() is None and b._sock is sock_b, "una conexión ya asignada no puede pasar a ser de otro")
c.close()

# ---- un robot sin identidad propia no recibe la de ejemplo
c = Client(server(robot(123456, SN_X, MAC_X), b))
check(c.login(sn=SN_X, mac=MAC_X) is None, "sin identidad configurada no se responde")
c = Client(server(a, robot(123456, SN_X, MAC_X)))
check(c.login(sn=SN_X, mac=MAC_A) is None, "ni con la de otro, si sus datos se contradicen")

# ---- antes del login solo se mantiene viva la conexión
a, b = pair()
srv = server(a, b)
c = Client(srv)
c.send(b"libuwsc")
assert ws.read_frame(c.s)[1] == b"libuwsc"
c.send(b"hola", opcode=0x9)
assert ws.read_frame(c.s) == (0xA, b"hola")
c.send({"service": "sweeper-robot-center/device/report_data", "content": json.dumps({"data": {"n": 1}})})
c.send(b"\x78\x9c syn_no_cache auth/login")
c.send(b'{"service": 5}')
assert a._sock is None and b._sock is None
c.send(b'{"service":"sweeper-robot-center\\/auth\\/login","content":{"sn":"%s"}}' % SN_A.encode())
check(who(c.recv()) == (111, SN_A) and not a.reports and not b.reports and a.map is None,
      "lo que llega antes del login no se aplica a nadie")
c.close()
c = Client(srv)
msg = json.dumps({"service": LOGIN, "content": {"sn": SN_B}}).encode()
for opcode, fin, part in ((1, 0, msg[:20]), (0, 0, msg[20:40]), (0, 0x80, msg[40:])):
    c.s.sendall(bytes([opcode | fin, 0x80 | len(part)]) + b"\0\0\0\0" + part)
check(who(c.recv()) == (222, SN_B), "login partido en varios frames")
c.close()

# ---- quien no llega a hacer login se corta, aunque siga mandando cosas
srv = server(a, b, HANDSHAKE_S=0.6)
c, t0 = Client(srv), time.time()
try:
    while time.time() - t0 < 3:             # menos mensajes de los que cortarían por número
        c.send(b"", opcode=0x9)
        if ws.read_frame(c.s)[0] is None:
            break
        time.sleep(0.25)
except ConnectionError:
    pass
assert 0.4 < time.time() - t0 < 2.5, time.time() - t0
c = Client(server(a, b))
try:
    for _ in range(RobotServer.MAX_BEFORE_LOGIN):
        c.send(b"libuwsc")
        assert ws.read_frame(c.s)[1] == b"libuwsc"
    ended = c.recv() is None
except ConnectionError:
    ended = True
check(ended, "sin login se corta: por tiempo o por número de mensajes")
srv = server(a, b, HANDSHAKE_S=0.4)
c = Client(srv)
assert c.login(sn=SN_A, mac=MAC_A)
time.sleep(0.7)
check(c.report(1) and a.state.online, "con el login hecho, el plazo ya no cuenta")
c.close()

# ---- uno en modo nube y el otro en local
a, b = pair()
a.link = "cloud"
cloud, cloud_side = socket.socketpair()
cloud.settimeout(5)
a._connect_cloud = lambda: cloud_side
srv = server(a, b)
ca, cb = Client(srv), Client(srv)
assert who(cb.login(sn=SN_B, mac=MAC_B)) == (222, SN_B)
ca.send({"service": LOGIN, "traceId": "77", "content": json.dumps({"sn": SN_A, "mac": MAC_A})})
got = json.loads(ws.read_frame(cloud)[1])
assert got["traceId"] == "77" and json.loads(got["content"])["sn"] == SN_A
ws.send(cloud, json.dumps({"service": LOGIN, "traceId": "77", "result": {"id": "111"}}))
assert ca.recv()["result"] == {"id": "111"}
ca.send({"service": "heart-beat", "traceId": "78"})
check(json.loads(ws.read_frame(cloud)[1])["traceId"] == "78" and cb.report(1) and len(b.reports) == 1,
      "el login llega a la nube una sola vez, y el otro robot sigue en local")
ca.close(), cb.close()


def no_cloud():
    raise OSError("sin red")


a._connect_cloud = no_cloud
c = Client(srv)
check(who(c.login(sn=SN_A, mac=MAC_A)) == (111, SN_A), "si la nube falla, se le responde en local")
c.close()

# ---- con un solo robot, la conexión es suya desde el principio (como siempre)
a = robot(111, SN_A, MAC_A)
connect = listen(server(a))
c = connect()
wait(lambda: a._sock is not None, "la conexión, sin esperar al login")
check(who(c.login()) == (111, SN_A), "con uno solo se responde aunque no diga su SN")
c.close()


# ---- OTA e historial
def http(cloud_, request):
    mine, other = socket.socketpair()
    mine.settimeout(5)
    threading.Thread(target=cloud_._handle, args=(other, 8006), daemon=True).start()
    mine.sendall(request)
    out = b""
    while chunk := mine.recv(4096):
        out += chunk
    return out


def stub(*robots):
    got = {"reports": [], "ids": [], "logs": []}
    return got, LocalCloud("", "", robots, on_report=lambda rep, r: got["reports"].append((rep["taskId"], r)),
                           on_identity=lambda ident, ip: got["ids"].append(ident), logger=got["logs"].append)


def put(task, did=None, jwt=None):
    head = f"PUT /sweeper-report/robot/sweeping_data?taskId={task} HTTP/1.1\r\n"
    head += f"id: {did}\r\n" if did is not None else ""
    head += f"authorization: {make_synthetic_jwt(jwt, 1003)}\r\n" if jwt else ""
    return head.encode() + b"\r\n\x78\x9c"


def ota(sn, did=None):
    head = "POST /service-publish/open/upgrade/try_upgrade HTTP/1.1\r\n" + (f"id: {did}\r\n" if did else "")
    return head.encode() + b"\r\n" + json.dumps({"username": sn, "projectType": "X"}).encode()


a, b = pair()
got, local = stub(a, b)
mine, other = socket.socketpair()                 # las cabeceras, en dos trozos
t = threading.Thread(target=local._handle, args=(other, 8006), daemon=True)
t.start()
request = put(9, 222)
cut = request.index(b"id:") + 1
mine.sendall(request[:cut])
time.sleep(0.2)
mine.sendall(request[cut:])
t.join(5)
check(got["reports"] == [(9, b)], "una petición que llega en dos trozos también es de su robot")
got["reports"].clear()
got, local = stub(robot(22, SN_X, MAC_X), b)
mine, other = socket.socketpair()                 # y si se corta a medias (id: 22), no es del robot 22
mine.sendall(request[:request.index(b"222") + 2])
mine.shutdown(socket.SHUT_WR)
local._handle(other, 8006)
check(got["reports"] == [], "una petición cortada no se da por buena")
got, local = stub(a, b)
for request in (put(1, 111), put(2, 222), put(3, jwt=222), put(4, 999), put(5),
                put(6, 111, jwt=222), put(7, 111, jwt=111), put(8, 111, jwt=999)):
    assert b'"result":true' in http(local, request)
check(got["reports"] == [(1, a), (2, b), (3, b), (7, a), (8, a)] and sum("no se reconoce" in x for x in got["logs"]) == 3,
      "cada informe de limpieza va a su robot; el de un desconocido no se guarda")
assert all(b"wss://tcp-cecotec" in http(local, ota(sn, did)) for sn, did in ((SN_A, 111), (SN_X, None), (SN_A, 222)))
assert local._robot_for({"sn": SN_B}) is b and local._robot_for({"sn": SN_A, "did": 222}) is None
check(got["ids"] == [], "la OTA se responde siempre, y con varios robots no se aprende ninguna identidad de ella")
got, local = stub(a)
http(local, put(6, 999)), http(local, ota(SN_X, 999)), http(local, put(7, jwt=888))
check(got["reports"] == [(6, a), (7, a)] and [i.get("did") for i in got["ids"]] == [999, 999, 888],
      "con un solo robot, todo es suyo, como siempre")
print("TODO OK")
