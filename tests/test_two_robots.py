"""La app con dos robots (#48): cada uno se conecta, se maneja y guarda lo suyo sin tocar lo del otro.
La app entera en marcha, con robots simulados por TLS, la web, los WebSocket y un broker MQTT de mentira."""
import base64
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
D = tempfile.mkdtemp()
os.chdir(D)
SN_A, MAC_A, SN_B, MAC_B = "500400000001", "aa:bb:cc:00:00:01", "500400000002", "aa:bb:cc:00:00:02"
DB = os.path.join(D, "robots", SN_B)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write(folder, name, data):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
        json.dump(data, f)


ROBOT_PORT, WEB_PORT = free_port(), free_port()
cert, key = os.path.join(D, "c.pem"), os.path.join(D, "k.pem")
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", key, "-out", cert, "-days", "2",
                "-nodes", "-subj", "/CN=prueba", "-addext", "subjectAltName=DNS:*.3irobotix.net"],
               check=True, capture_output=True, env=dict(os.environ, MSYS_NO_PATHCONV="1"))
for k in ("SUPERVISOR_TOKEN", "MQTT_NODE", "CONGA_LINK", "PROJECT_TYPE", "ROBOT_IP"):
    os.environ.pop(k, None)
# el entorno describe al principal, pero manda su identity.json: aquí lleva el DID y el JWT del otro
os.environ.update(DATA_DIR=D, CONGA_MODE="real", CONGA_BACKEND="new", MQTT_HOST="", UI_PASSWORD="clave-larga",
                  ROBOT_DID="222", ROBOT_USERID="1", AUTH_JWT="el-de-B", ROBOT_SN="500400000077", ROBOT_MAC="aa:bb:cc:00:00:77",
                  LISTEN_PORT=str(ROBOT_PORT), CERT_PATH=cert, KEY_PATH=key)
write(D, "identity.json", {"did": 111, "userid": 911, "sn": SN_A, "mac": MAC_A, "project_type": "CECOTECCRL350-1001"})
write(D, "maps.json", {"maps": [{"id": 5, "name": "Casa A"}], "deleted": []})
write(DB, "identity.json", {"did": 222, "userid": 922, "sn": SN_B, "mac": MAC_B, "mqtt_node": "conga_b",
                            "name": "Arriba", "project_type": "CECOTECCRL350-1001"})
write(DB, "maps.json", {"maps": [{"id": 5, "name": "Casa B"}], "deleted": []})
write(DB, "prefs.json", {"lang": "en", "clean_prefs": {"fan": "Turbo"}})
from backend import app as A
from backend.robot_context import CurrentRobot, MissingRobot
from conga_core import ws


def check(cond, msg):
    assert cond, msg
    print("OK", msg)


def wait(cond, what):
    end = time.time() + 10
    while not cond():
        assert time.time() < end, f"no ocurrió: {what}"
        time.sleep(0.02)


a, b = A.contexts
PB = f"/robots/{b.id}"
check(isinstance(A.ctx, CurrentRobot) and (a.robot.cfg.did, b.robot.cfg.did) == (111, 222)
      and (a.robot.cfg.sn, b.robot.cfg.sn, b.robot.cfg.mac) == (SN_A, SN_B, MAC_B)
      and (a.data_dir, b.data_dir) == (D, DB) and A.robot is a.robot and A.mqtt is a.mqtt,
      "el principal, en DATA_DIR; el otro, en robots/<SN>")
check(a.robot.cfg.jwt not in ("el-de-B", b.robot.cfg.jwt) and b.robot.cfg.jwt != "el-de-B", "cada uno, con su JWT")
check(SN_B not in b.id and b.name == "Arriba", "su dirección en la web no revela el SN")
check((a.mqtt.node, a.mqtt.uid) == ("conga8090", "conga_111") and (b.mqtt.node, b.mqtt.uid) == ("conga_b", "conga_222")
      and a.mqtt._client_id() != b.mqtt._client_id(), "nombres MQTT distintos, y el principal con los de siempre")
check(b.ui_prefs["lang"] == "en" and b.mqtt.prefs["fan"] == "Turbo" and a.ui_prefs["lang"] == "es"
      and a.mqtt.prefs["fan"] != "Turbo", "cada uno con sus preferencias")

check((a.mqtt._legacy_cleaned, b.mqtt._legacy_cleaned) == (False, True), "solo el principal retira Congas de versiones viejas")

# sin saber para qué robot es, no se hace nada (y queda en el registro)
try:
    A._state_dict()
    raise AssertionError("ha elegido un robot por su cuenta")
except MissingRobot:
    check(MissingRobot.count == 1 and any("no se sabe para qué robot" in x for x in A.diag.log_lines),
          "sin robot fijado, falla y se registra")
MissingRobot.count = 0


# ---- broker MQTT de mentira: apunta lo que publica cada puente
class FakeMqtt:
    def __init__(self):
        self.out = {}

    def publish(self, topic, payload=None, retain=False, **_):
        self.out[topic] = payload

    def subscribe(self, *_):
        pass


class Msg:
    def __init__(self, topic, payload, retain=False):
        self.topic, self.payload, self.retain = topic, payload.encode(), retain


bridges = {"start": [], "stop": []}
for c in (a, b):
    c.mqtt.client = FakeMqtt()
    c.mqtt.start = lambda c=c: bridges["start"].append(c)
    c.mqtt.stop = lambda c=c: bridges["stop"].append(c)
check(a.mqtt.ha_notify_provider and not b.mqtt.ha_notify_provider, "si se cae el broker, HA avisa una sola vez")

# ---- la app en marcha
import uvicorn

server = uvicorn.Server(uvicorn.Config(A.app, host="127.0.0.1", port=WEB_PORT, log_level="warning"))
clouds = []
A.LocalCloud.start = lambda self: clouds.append(self)     # sin abrir los puertos 8001/8002/8006
A.LOOP_S = 0.1
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
wait(lambda: server.started, "la web")
AUTH = {"Authorization": "Basic " + base64.b64encode(b"x:clave-larga").decode()}


def http(path, body=None, headers=AUTH):
    req = urllib.request.Request(f"http://127.0.0.1:{WEB_PORT}{path}", headers=dict(headers),
                                 data=None if body is None else json.dumps(body).encode() if body else b"")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            data = r.read()
            return r.status, json.loads(data) if "json" in r.headers.get("content-type", "") else data
    except urllib.error.HTTPError as e:
        return e.code, None


class Robot:
    """Robot simulado: TLS, WebSocket y login de verdad."""

    def __init__(self, sn, mac):
        t = ssl.create_default_context()
        t.check_hostname, t.verify_mode = False, ssl.CERT_NONE
        self.s = t.wrap_socket(socket.create_connection(("127.0.0.1", ROBOT_PORT), timeout=10))
        self.s.sendall(b"GET / HTTP/1.1\r\nSec-WebSocket-Key: AAAA\r\n\r\n")
        assert b"101" in ws.recv_http_headers(self.s)
        self.got, self.did = [], None
        self.send("auth/login", {"sn": sn, "mac": mac})
        threading.Thread(target=self._read, daemon=True).start()

    def send(self, service, content):
        ws.send(self.s, json.dumps({"service": "sweeper-robot-center/" + service, "traceId": "1",
                                    "content": json.dumps(content)}), mask=True)

    def report(self, **data):
        self.send("device/report_data", {"data": data})

    def _read(self):
        try:
            while True:
                op, payload = ws.read_frame(self.s)
                if op is None:
                    return
                m = json.loads(payload)
                if m.get("tag") == "sweeper-transmit/to_bind":
                    self.got.append(json.loads(m["content"]))
                elif (m.get("result") or {}).__class__ is dict and m["result"].get("id"):
                    self.did = int(m["result"]["id"])
        except OSError:
            pass

    def kinds(self):
        return [x.get("control") for x in self.got]


class Browser:
    """Un navegador con la interfaz abierta (WebSocket)."""

    def __init__(self, base=""):
        self.s = socket.create_connection(("127.0.0.1", WEB_PORT), timeout=10)
        self.s.sendall((f"GET {base}/ws HTTP/1.1\r\nHost: 127.0.0.1:{WEB_PORT}\r\nUpgrade: websocket\r\n"
                        "Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: "
                        f"{base64.b64encode(b'0' * 16).decode()}\r\nAuthorization: {AUTH['Authorization']}\r\n\r\n").encode())
        self.status = ws.recv_http_headers(self.s).split(b"\r\n")[0]
        self.msgs = []
        if b"101" in self.status:
            threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while True:
                op, payload = ws.read_frame(self.s)
                if op is None or op == 8:
                    return
                if op == 1:
                    self.msgs.append(json.loads(payload))
        except OSError:
            pass

    def last(self, kind, key):
        return next((m[key] for m in reversed(self.msgs) if m["type"] == kind), None)


rb, ra = Robot(SN_B, MAC_B), Robot(SN_A, MAC_A)
wait(lambda: ra.did and rb.did, "los dos logins")
check((ra.did, rb.did) == (111, 222), "los dos entran por el mismo puerto, cada uno con su identidad")
wa, wb = Browser(), Browser(PB)
wait(lambda: len(a.clients) == 1 and len(b.clients) == 1, "un navegador en cada uno")

# ---- estado: lo que dice un robot sale en su web y en su MQTT, y en ningún otro sitio
ra.report(workMode=0, battary=82, chargeStatus=1, map_head_id=5)
rb.report(workMode=0, battary=164, chargeStatus=1, map_head_id=5)
wait(lambda: (a.robot.state.battery, b.robot.state.battery) == (41, 82), "la batería de cada uno")
check(http("/api/state")[1]["battery"] == 41 and http(PB + "/api/state")[1]["battery"] == 82, "la API, por robot")
wait(lambda: (wa.last("state", "state") or {}).get("battery") == 41
     and (wb.last("state", "state") or {}).get("battery") == 82, "el estado en cada navegador")
time.sleep(0.5)
check(all(m["state"]["battery"] != 82 for m in wa.msgs if m["type"] == "state")
      and all(m["state"]["battery"] != 41 for m in wb.msgs if m["type"] == "state"), "un navegador no recibe lo del otro")
states = [json.loads(c.mqtt.client.out[f"conga/{n}/state"]) for c, n in ((a, "conga8090"), (b, "conga_b"))]
check([s["battery_level"] for s in states] == [41, 82], "el estado MQTT, en los topics de cada uno")

# ---- órdenes por la web y por MQTT
ra.got.clear(), rb.got.clear()
assert http(PB + "/api/command", {"action": "fan", "value": "Eco"})[1]["ok"]
wait(lambda: "set_preference" in rb.kinds(), "la orden a B")
a.mqtt._on_message(None, None, Msg("conga/conga8090/command", "pause"))
wait(lambda: ra.kinds(), "la orden a A")
b.mqtt._on_message(None, None, Msg("conga/conga8090/command", "pause"))
time.sleep(0.3)
check("set_preference" not in ra.kinds() and "set_preference" in rb.kinds() and len(ra.kinds()) == 1
      and ra.kinds()[0] not in rb.kinds() and b.mqtt.prefs["fan"] == "Eco" and a.mqtt.prefs["fan"] != "Eco", "cada orden llega solo a su robot")

# ---- datos: los mismos ids de mapa en los dos, sin mezclarse
SQ = [[0, 0], [1, 0], [1, 1]]
http("/api/zones/add", {"kind": "nogo", "points": SQ, "name": "Zona A"})
http(PB + "/api/zones/add", {"kind": "nogo", "points": SQ, "name": "Zona B"})
plan = {"name": "Mañana", "time": "09:00", "days": [1], "rooms": [], "enable": True}
http(PB + "/api/schedules/save", {"plan": plan})
http(PB + "/api/view/set", {"rot": 3, "flip": 0})
check([z["name"] for z in a.zones.zones] == ["Zona A"] and [z["name"] for z in b.zones.zones] == ["Zona B"]
      and not a.schedules.plans and len(b.schedules.plans) == 1 and a.view_settings["rot"] == 0
      and b.view_settings["rot"] == 3 and http("/api/maps")[1]["maps"][0]["name"] == "Casa A"
      and http(PB + "/api/maps")[1]["maps"][0]["name"] == "Casa B", "mapas, zonas, horarios y vista, por separado")
with open(os.path.join(DB, "zones.json"), encoding="utf-8") as f:
    check("Zona B" in f.read(), "y guardados en su carpeta")
check([z["name"] for z in http(PB + "/api/config/export")[1]["zones"]] == ["Zona B"]
      and [z["name"] for z in http("/api/config/export")[1]["zones"]] == ["Zona A"], "exportar, solo lo suyo")
names = [c.backups.make("borrar") for c in (b, a)][::-1]
check([[z["name"] for z in c.backups.read(n)["zones"]] for c, n in zip((a, b), names)] == [["Zona A"], ["Zona B"]]
      and http(PB + "/api/backups")[1]["backups"] != http("/api/backups")[1]["backups"], "las copias, cada una con lo suyo")

# ---- informe de limpieza (historial) e identidad
T0 = int(time.time()) - 5000
rep = {"is_img": True, "beginTime": T0, "cleanTime": 20, "totalArea": 900, "taskId": 9}
clouds[0].on_report(dict(rep), b.robot)
check(len(b.history.entries) == 1 and not a.history.entries, "el informe de limpieza, al historial de su robot")
clouds[0].on_report(dict(rep, beginTime=T0 + 60), a.robot)
check(len(a.history.entries) == 1, "dos limpiezas a la vez no se toman por la misma")
r = http(PB + "/api/identity/import", {"clean_assistant_identity": 1, "did": 111, "userid": 911, "sn": SN_A})[1]
check(r["ok"] is False and b.robot.cfg.did == 222, "a un robot no se le puede poner la identidad de otro")
r = http(PB + "/api/identity/import", {"clean_assistant_identity": 1, "did": 222, "userid": 922, "sn": SN_B, "mac": MAC_A.upper()})[1]
check(r["ok"] is False and b.robot.cfg.mac == MAC_B, "ni su MAC")
r = http(PB + "/api/identity/import", {"clean_assistant_identity": 1, "did": 222, "userid": 923, "sn": SN_B})[1]
with open(os.path.join(DB, "identity.json"), encoding="utf-8") as f:
    saved = json.load(f)
check(r["ok"] and saved["userid"] == 923 and (saved["mqtt_node"], saved["name"]) == ("conga_b", "Arriba"),
      "al restaurar la suya, conserva su nombre y su nodo MQTT")
rb = Robot(SN_B, MAC_B)                       # restaurarla le hace reconectar
wait(lambda: rb.did == 222 and b.robot.state.online, "B de vuelta")

# ---- mapa: cada uno el suyo, también al llegar por el hilo del robot
for c, name in ((a, "Mapa A"), (b, "Mapa B")):
    c.robot.map = {"name": name, "rooms": [{"id": 1, "name": f"Salón {name[-1]}", "named": True}], "bbox": [0, 0, 1, 1],
                   "house": None}
    t = threading.Thread(target=c.robot.on_map)
    t.start(), t.join(5)
wait(lambda: (wa.last("map", "map") or {}).get("name") == "Mapa A"
     and (wb.last("map", "map") or {}).get("name") == "Mapa B", "el mapa en cada navegador")
threads = [threading.Thread(target=f) for c in (a, b) for f in (c.robot.on_update, c.robot.on_pose, c.robot.on_orders)]
[t.start() for t in threads], [t.join(5) for t in threads]
check(a.room_cache == {"5": {"1": "Salón A"}} and b.room_cache == {"5": {"1": "Salón B"}}, "nombres de habitaciones")

# ---- lo que el puente MQTT y el robot piden desde sus hilos, de cada uno
def from_thread(fn):
    out = []
    t = threading.Thread(target=lambda: out.append(fn()))
    t.start(), t.join(5)
    return out[0]


a.robot.state.map_head_id, b.robot.state.map_head_id = 5, 6
a.zones.zones[0]["mapid"], b.zones.zones[0]["mapid"] = 5, 6        # se crearon antes de conocer el mapa
b.ui_prefs["resend_before_clean"] = b.ui_prefs["resend_restrictions_before_clean"] = True
ra.got.clear(), rb.got.clear()
for c, letter, head, rot, lang in ((a, "A", 5, 0, "es"), (b, "B", 6, 3, "en")):
    assert from_thread(c.mqtt._rooms)[1]["name"] == from_thread(c.robot.rooms_meta)[1]["name"] == f"Salón {letter}"
    assert from_thread(c.mqtt._map_head_id) == head and from_thread(c.mqtt.view_provider)["rot"] == rot
    assert from_thread(c.mqtt._lang) == lang and from_thread(c.mqtt.due_provider) == [1]
    c.mqtt.prefs["water"] = {"A": "Off", "B": "Alto"}[letter]
    from_thread(c.mqtt._persist)
    assert c.robot.clean_prefs() is c.mqtt.prefs
    from_thread(c.mqtt.pre_clean_resend)
    with open(c.prefs_path, encoding="utf-8") as f:
        assert json.load(f)["clean_prefs"]["water"] == c.mqtt.prefs["water"], letter
wait(lambda: "set_virwall" in rb.kinds(), "las zonas reenviadas a B")
check("set_virwall" not in ra.kinds(), "habitaciones, vista, idioma, preferencias y reenvío, cada uno los suyos")
b.ui_prefs["resend_before_clean"] = b.ui_prefs["resend_restrictions_before_clean"] = False
# B hace un mapa temporal: sus habitaciones en HA son las del guardado, y las de A no cambian
b.house_maps.set_rooms(5, [{"id": 7, "name": "Buhardilla"}])
b.house_maps.note_saved(5)
b.robot.state.pending_map = True
held = from_thread(b.mqtt.held_rooms_provider)
check(held[7]["name"] == "Buhardilla" and len(held) == 1 and from_thread(a.mqtt.held_rooms_provider) is None,
      "el mapa temporal de uno no afecta a las habitaciones del otro")
b.robot.state.pending_map = False
rb.got.clear()
b.mqtt._on_message(None, None, Msg("conga/conga_b/command", "pause", retain=True))
b.mqtt._on_message(None, None, Msg("conga/conga_b/ota/set", "ON", retain=True))
time.sleep(0.2)
check(not rb.got and not b.robot.state.auto_upgrade, "una orden vieja guardada en el broker no se le da a un robot añadido")

# ---- Home Assistant: ninguno retira las entidades del otro
for c in (a, b):
    c.mqtt.client.out.clear()
    c.mqtt._disc_cache.clear()
    c.mqtt._legacy_cleaned = c is b
    c.mqtt.publish_discovery()
ours = {c.mqtt.uid: c.mqtt.client.out for c in (a, b)}
check(not any("conga_222" in t for t in ours["conga_111"]) and not any("conga_111" in t for t in ours["conga_222"])
      and any("conga_123456" in t for t in ours["conga_111"]) and not any("conga_123456" in t for t in ours["conga_222"]),
      "ninguno toca las entidades del otro, aunque el entorno lleve su DID")
b.mqtt.client.out.clear()
b.mqtt._on_message(None, None, Msg("homeassistant/button/conga_111_room_99/config", "{}"))
check(not b.mqtt.client.out, "ni al barrer habitaciones viejas")

# ---- informe de diagnóstico: el registro es común y no puede contar nada del otro
print(f"limpiando Salón B y Zona B de {SN_B}")
text = http("/api/diagnostics")[1]["text"]
check("Salón B" not in text and "Zona B" not in text and SN_B not in text, "el diagnóstico oculta los datos de todos")

# ---- la web de cada robot
page = http("/")[1]
check(http(PB + "/")[1] == page and http(PB)[1] == page and b"<html" in page.lower(), "la misma interfaz, en su dirección")
def redirect(path):
    s = socket.create_connection(("127.0.0.1", WEB_PORT), timeout=5)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nAuthorization: {AUTH['Authorization']}\r\n\r\n".encode())
    head = s.recv(2000).decode()
    s.close()
    return head


check(f"location: {b.id}/?x=1" in redirect(PB + "?x=1"), "sin la barra final, redirige (también detrás de HA)")
check(http("/robots/otro/api/state")[0] == 404 and http("/robots/otro/")[0] == 404
      and b"403" in Browser("/robots/otro").status, "un robot que no existe no acaba en el principal")
check(http("/api/info", headers={})[0] == 200 and http(PB + "/api/info", headers={})[0] == 401
      and http(PB + "/api/state", headers={})[0] == 401 and http(PB + "/", headers={})[0] == 401
      and http(PB + "/api/command", "", {**AUTH, "Origin": "http://otra.web"})[0] == 403,
      "la contraseña y el origen se exigen igual")

check(http("/api/info")[1]["multi"] is True and http(PB + "/api/robots")[1] == http("/api/robots")[1]
      == {"robots": [{"id": "", "name": "Conga 8090 Ultra"}, {"id": b.id, "name": "Arriba"}]}, "la lista para elegir robot")
b.name = ""
check([r["name"] for r in http("/api/robots")[1]["robots"]] == ["Conga 8090 Ultra (1)", "Conga 8090 Ultra (2)"],
      "dos del mismo modelo sin nombre se distinguen")
wait(lambda: a.last_backup_check and b.last_backup_check, "el bucle de cada robot")

# ---- uno se va: el otro sigue
rb.s.close()
wait(lambda: not b.robot.state.online, "B desconectado")
check(a.robot.state.online and http("/api/state")[1]["online"] and not http(PB + "/api/state")[1]["online"],
      "si uno se desconecta, el otro sigue")
check(MissingRobot.count == 0 and not a.loop_errors and not b.loop_errors, "nada se ha ejecutado sin saber para quién")
server.should_exit = True
thread.join(10)
check(not thread.is_alive() and bridges == {"start": [a, b], "stop": [a, b]}, "se cierra bien, con los dos puentes MQTT")
check(MissingRobot.count == 0, "también al cerrar se sabe para qué robot es cada cosa")

# ---- detrás de un proxy la ruta puede traer su prefijo delante o no
import asyncio
from backend.robot_path import RobotPath


async def target(path, root, kind):
    seen = []

    async def inner(scope, *_):
        seen.append((A.ctx.id, scope["path"]))

    async def send(m):
        seen.append(m.get("status") or m.get("code"))
    await RobotPath(inner, A.contexts)({"type": kind, "path": path, "root_path": root}, None, send)
    return seen[0]


for kind in ("http", "websocket"):
    for pre in ("", "/ingress/abc"):
        got = [asyncio.run(target(pre + p, "/ingress/abc", kind)) for p in (PB + "/ws", "/ws", "/robots/otro/ws")]
        assert got == [(b.id, pre + "/ws"), ("", pre + "/ws"), 404 if kind == "http" else 1008], (kind, pre, got)
print("OK detrás de un proxy, cada petición va también a su robot")
os.chdir(ROOT)
print("TODO OK")
sys.stdout.flush()
os._exit(0)          # quedan hilos de los servidores
