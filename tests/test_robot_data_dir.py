"""Datos por robot: cada uno guarda en su carpeta (identidad, horarios inmediatos, copias), y con un solo
robot todo sigue en DATA_DIR (#48)."""
import asyncio
import json
import os
import sys
import tempfile
import time
from functools import partial

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.TemporaryDirectory()
D = os.path.join(TMP.name, "datos")         # la carpeta de siempre (DATA_DIR)
os.makedirs(D)
os.chdir(TMP.name)                          # sin .env
SN_A, SN_B, SN_C = "500400000011", "500400000022", "500400000033"
MAC_A, MAC_B = "aa:bb:cc:00:00:11", "aa:bb:cc:00:00:22"
for k in ("ROBOT_SN", "ROBOT_MAC", "ROBOT_USERID", "PROJECT_TYPE", "FACTORY_ID", "AUTH_JWT", "CONGA_LINK",
          "SUPERVISOR_TOKEN", "MQTT_NODE"):
    os.environ.pop(k, None)
os.environ.update(DATA_DIR=D, CONGA_MODE="real", CONGA_BACKEND="new", MQTT_HOST="", UI_PASSWORD="",
                  ROBOT_DID="123456")
from backend import app as A
from backend.backups import Backups
from backend.mock import MockRobot
from backend.robot_context import RobotContext, robot_data_dir
from conga_core.config import IDENTITY_PATH, RobotConfig, load_identity, save_identity
from conga_core.robot import RealRobot


def check(cond, msg):
    assert cond, msg
    print("OK", msg)


def files(folder):
    """Ficheros de datos de una carpeta y sus subcarpetas (sin las copias .bak de jsonstore)."""
    return sorted(os.path.relpath(os.path.join(r, f), folder).replace(os.sep, "/")
                  for r, _d, fs in os.walk(folder) for f in fs if not f.endswith(".bak"))


def read(*path):
    with open(os.path.join(*path), encoding="utf-8") as f:
        return json.load(f)


# ---- un solo robot: todo en DATA_DIR, como siempre
check(A.ctx.data_dir == A.robot.cfg.data_dir == RobotConfig().data_dir == RobotConfig.from_env().data_dir == D
      and A.ctx.identity_path == A.robot.cfg.identity_path == IDENTITY_PATH == os.path.join(D, "identity.json")
      and A.robot._oneoff_path() == os.path.join(D, "oneoff_orders.json")
      and A.ctx.backups.folder == os.path.join(D, "backups") and A.backups is A.ctx.backups,
      "un solo robot: identidad, horarios inmediatos y copias en DATA_DIR")
check(files(D) == [], "importar la app no crea ficheros ni la carpeta robots/")

# ---- carpeta de los demás robots
check(robot_data_dir(D, SN_A) == os.path.join(D, "robots", SN_A)
      and robot_data_dir(D, int(SN_B)) == os.path.join(D, "robots", SN_B)
      and robot_data_dir(D, "0" + SN_A) != robot_data_dir(D, SN_A), "un robot secundario va en robots/<SN>")
for bad in (None, "", True, 0, "0", "500400000000", "PON_AQUI_EL_SN_DE_TU_ROBOT", "..", "../otro", "a/../../b",
            "/etc/passwd", "C:\\datos", "50040000\\1", "5004 0001", "50040001\n5", "50040001.", ".oculto", "٥٠٠٤٠٠١",
            "5" * 65):
    try:
        path = robot_data_dir(D, bad)
    except ValueError:
        continue
    raise AssertionError(f"SN no válido aceptado: {bad!r} -> {path}")
check(files(D) == [] and not os.path.exists(os.path.join(D, "robots")),
      "un SN no válido se rechaza, y calcular la ruta no crea nada")

# ---- dos robots: cada identidad en su carpeta
da, db = robot_data_dir(D, SN_A), robot_data_dir(D, SN_B)
for folder, did, sn in ((da, 111, SN_A), (db, 222, SN_B)):
    os.makedirs(folder)
    save_identity({"did": did, "userid": did, "sn": sn}, os.path.join(folder, "identity.json"))


def robot(folder):
    r = RealRobot(RobotConfig.from_env(data_dir=folder), logger=lambda *_: None)
    r.sent = []
    r.command = r.sent.append
    return r


ra, rb = robot(da), robot(db)
check((ra.cfg.did, ra.cfg.sn, rb.cfg.did, rb.cfg.sn) == (111, SN_A, 222, SN_B), "cada robot lee su identidad")
check(ra._is_our_robot({"sn": SN_A, "mac": MAC_A}) and rb._is_our_robot({"sn": SN_B, "mac": MAC_B})
      and read(da, "identity.json") == {"did": 111, "userid": 111, "sn": SN_A, "mac": MAC_A}
      and read(db, "identity.json") == {"did": 222, "userid": 222, "sn": SN_B, "mac": MAC_B}
      and robot(da).cfg.mac == MAC_A and robot(db).cfg.mac == MAC_B, "lo que aprende uno no toca al otro")
dc = robot_data_dir(D, SN_C)
os.makedirs(dc)
rc = RealRobot(RobotConfig(did=333, sn=SN_C, data_dir=dc), logger=lambda *_: None)
check(rc._is_our_robot({"sn": SN_C, "mac": "aa:bb:cc:00:00:33"}) and rc.cfg.mac == "aa:bb:cc:00:00:33"
      and files(dc) == [], "con los IDs puestos a mano sigue sin crearse identity.json")

# ---- horarios inmediatos: cada robot retira solo los suyos
ra._remember_oneoff(1001, True)
rb._remember_oneoff(1001, True)             # el mismo número en los dos
rb._remember_oneoff(2002, True)
ra, rb = robot(da), robot(db)               # «reinicio»
ra.orders = [{"orderid": 1001, "repeat": 0}, {"orderid": 2002, "repeat": 0}]
ra._purge_stale_oneoffs()
check(ra.sent == [{"control": "deleteOrder6090", "orderid": 1001}]
      and read(da, "oneoff_orders.json") == [] and read(db, "oneoff_orders.json") == [1001, 2002],
      "cada robot retira solo sus horarios inmediatos")

# ---- copias: carpeta, contenido y turno propios
ca, cb = (RobotContext(robot=MockRobot(), data_dir=x) for x in (da, db))
for c, name in ((ca, "Alfombra A"), (cb, "Alfombra B")):
    c.backups = Backups(c.data("backups"), partial(A._config_export, c))
    c.zones.add("clean", [[0, 0], [1, 0], [1, 1]], name, mapid=1)
na, nb = ca.backups.make("borrar"), cb.backups.make("borrar")
check([z["name"] for z in ca.backups.read(na)["zones"]] == ["Alfombra A"]
      and [z["name"] for z in cb.backups.read(nb)["zones"]] == ["Alfombra B"]
      and os.path.isfile(os.path.join(da, "backups", na)) and os.path.isfile(os.path.join(db, "backups", nb)),
      "cada copia lleva los datos de su robot y va en su carpeta")
ca.last_backup_check = time.time()
check(cb.last_backup_check == 0.0 and ca.zone_busy is not cb.zone_busy, "el turno de las copias y de las zonas, por robot")
check(files(D) == sorted(f"robots/{sn}/{f}" for sn, fs in (
          (SN_A, ["identity.json", "oneoff_orders.json", "zones.json", f"backups/{na}"]),
          (SN_B, ["identity.json", "oneoff_orders.json", "zones.json", f"backups/{nb}"])) for f in fs),
      "nada de los secundarios acaba en la carpeta del principal")

# ---- la app guarda la identidad donde diga su contexto (tres caminos: importar, nube y auto-provisión)
OTHER = os.path.join(TMP.name, "otra")
os.makedirs(OTHER)
A.ctx.data_dir = A.robot.cfg.data_dir = OTHER
before = files(D)
r = asyncio.run(A.identity_import({"clean_assistant_identity": 1, "did": 444, "userid": 445, "sn": SN_C}))
check(r["ok"] and load_identity(A.ctx.identity_path) == {"did": 444, "userid": 445, "sn": SN_C}, "identidad importada")

stub = {}


class FakeCloud:
    def __init__(self, *_a, on_identity=None, **_k):
        stub["on_identity"] = on_identity

    def start(self):
        pass


A.LocalCloud = FakeCloud
A.robot.start = A.robot.reconnect = lambda: None
A._mac_for_ip = lambda ip: None


async def provision():
    async with A.lifespan(A.app):
        A.robot.captured = {"did": 555, "userid": 556, "sn": SN_A}
        A.robot.on_provision()
        first = load_identity(A.ctx.identity_path)
        A.robot.cfg.did = 0                 # como si aún no tuviera identidad
        stub["on_identity"]({"did": "666", "sn": SN_B}, "192.0.2.1")
        return first, load_identity(A.ctx.identity_path)
first, second = asyncio.run(provision())
check(first == {"did": 555, "userid": 556, "sn": SN_A} and (second["did"], second["sn"]) == ("666", SN_B),
      "identidad capturada de la nube y aprendida del robot")
check(files(D) == before and "identity.json" in files(OTHER), "ninguna va a parar a otra carpeta")

# ---- la copia diaria de la app: con los datos y el turno de su contexto
A.ctx.data_dir = A.robot.cfg.data_dir = D
A.ctx.zones.add("clean", [[0, 0], [1, 0], [1, 1]], "Alfombra", mapid=1)
A._backup_step()
turn, lst = A.ctx.last_backup_check, A.get_backups()["backups"]
A._backup_step()
check([z["name"] for z in A.ctx.backups.read(lst[0]["name"])["zones"]] == ["Alfombra"] and len(lst) == 1
      and turn > 0 and A.ctx.last_backup_check == turn
      and os.listdir(os.path.join(D, "backups")) == [lst[0]["name"]], "la copia diaria de la app, en DATA_DIR/backups")

os.chdir(ROOT)
TMP.cleanup()
print("TODO OK")
