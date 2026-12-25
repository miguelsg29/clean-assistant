"""Los robots que hay en DATA_DIR/robots/ (#48): solo se atiende al que se puede distinguir de los demás."""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.update(ROBOT_DID="111", ROBOT_USERID="911", ROBOT_SN="500400000001", ROBOT_MAC="aa:bb:cc:00:00:01",
                  AUTH_JWT="jwt-del-principal", PROJECT_TYPE="MODELO-A", FACTORY_ID="77", LISTEN_PORT="9191")
from backend.robots import find_secondaries, robot_id
from conga_core.config import RobotConfig

SN = "500400000002"
GOOD = {"did": 222, "userid": 922, "sn": SN, "mac": "aa:bb:cc:00:00:02"}


def check(cond, msg):
    assert cond, msg
    print("OK", msg)


def install(robots):
    """Carpeta de datos con esos robots: {carpeta: identity.json (dict o texto)}."""
    d = tempfile.mkdtemp()
    for n, ident in robots.items():
        os.makedirs(os.path.join(d, "robots", n))
        if ident is not None:
            with open(os.path.join(d, "robots", n, "identity.json"), "w", encoding="utf-8") as f:
                f.write(ident if isinstance(ident, str) else json.dumps(ident))
    return d


def find(robots, main=None, node="conga8090"):
    logs = []
    found, ignored = find_secondaries(install(robots), main or RobotConfig.from_env(data_dir=tempfile.mkdtemp()),
                                      node, logs.append)
    assert not logs or len(ignored) >= 1, "de los que no se atienden también se sabe quiénes son"
    return found, logs


check(find_secondaries(tempfile.mkdtemp(), RobotConfig(), "x") == ([], []), "sin carpeta robots/, ninguno")
(s,), logs = find({SN: GOOD})
check((s.cfg.did, s.cfg.userid, s.cfg.sn, s.cfg.mac) == (222, 922, SN, GOOD["mac"]) and s.node == "conga_222"
      and s.id == robot_id(SN) and s.name == "" and s.cfg.listen_port == 9191 and not logs, "un robot bien puesto")
check(s.cfg.auth_jwt == "" and s.cfg.project_type != "MODELO-A" and s.cfg.factory_id != "77"
      and os.path.basename(s.cfg.data_dir) == SN, "no hereda nada de quién es el principal")
(s,), _ = find({SN: {**GOOD, "did": "\x1c222", "userid": " 922 ", "sn": f" {SN} "}}, main=RobotConfig(
    did=111, sn="500400000001", mac="", cert_path="c", key_path="k", cloud_ip="1.2.3.4", cloud_host="h", cloud_port=5))
check((s.cfg.did, s.cfg.userid, s.cfg.sn, s.id) == (222, 922, SN, robot_id(SN)) and (s.cfg.cert_path, s.cfg.key_path) == ("c", "k")
      and (s.cfg.cloud_ip, s.cfg.cloud_host, s.cfg.cloud_port) == ("1.2.3.4", "h", 5), "certificados y nube, los del principal")
d = install({SN: GOOD})
find_secondaries(d, s.cfg, "x", lambda m: None)          # deja la copia .bak
with open(os.path.join(d, "robots", SN, "identity.json"), "w", encoding="utf-8") as f:
    f.write("{roto")
check(len(find_secondaries(d, RobotConfig.from_env(data_dir=tempfile.mkdtemp()), "x", lambda m: None)[0]) == 1,
      "una identidad dañada se recupera de su copia, si la hay")
(s,), _ = find({SN: {**GOOD, "mqtt_node": "conga b/#", "name": " Arriba "}})
check(s.node == "conga_b__" and s.name == "Arriba", "con su nombre y su nodo MQTT")
(s,), _ = find({SN: {k: v for k, v in GOOD.items() if k != "mac"}})
check(s.cfg.mac == "", "la MAC puede faltar: la aprenderá en el login")

other = "500400000003"
for robots, why in (
        ({SN: None}, "identity.json"), ({SN: "{roto"}, "identity.json"), ({SN: "[]"}, "identity.json"),
        ({SN: {}}, "identity.json"), ({SN: {**GOOD, "did": 0}}, "identity.json"), ({SN: {**GOOD, "did": -5}}, "identity.json"),
        ({SN: {**GOOD, "did": 123456}}, "identity.json"), ({SN: {k: v for k, v in GOOD.items() if k != "userid"}}, "identity.json"),
        ({SN: '{"did": 1e309, "userid": 1, "sn": "%s"}' % SN}, "identity.json"), ({SN: {**GOOD, "did": "abc"}}, "identity.json"),
        ({SN: {**GOOD, "did": 222.9}}, "identity.json"), ({SN: {**GOOD, "did": True}}, "identity.json"),
        ({SN: {**GOOD, "userid": 922.5}}, "identity.json"), ({SN: {**GOOD, "userid": True}}, "identity.json"),
        ({SN: {k: v for k, v in GOOD.items() if k != "sn"}}, "identity.json"),
        ({SN: {**GOOD, "userid": 0}}, "identity.json"), ({SN: {**GOOD, "sn": "500400000000"}}, "identity.json"),
        ({other: GOOD}, "no es el de la carpeta"), ({"no vale": GOOD}, "no válido"),
        ({SN: {**GOOD, "did": 111}}, "DID"), ({SN: {**GOOD, "mac": "AA-BB-CC-00-00-01"}}, "MAC"),
        ({SN: {**GOOD, "mqtt_node": "conga8090"}}, "nombre MQTT"), ({"500400000001": {**GOOD, "sn": "500400000001"}}, "SN")):
    found, logs = find(robots)
    assert found == [] and len(logs) == 1 and why in logs[0], (robots, found, logs)
print("OK el que no se puede distinguir se queda fuera, y se avisa")
found, logs = find({SN: GOOD, other: {**GOOD, "sn": other, "did": 333, "mac": ""}, "500400000004": {**GOOD, "sn": "500400000004"}})
check([x.cfg.did for x in found] == [222, 333] and len(logs) == 1 and "DID" in logs[0], "uno mal no impide atender a los demás")
import backend.robots as R
real, R.robot_id = R.robot_id, lambda sn: "aaaaaaaa"
found, logs = find({SN: GOOD, other: {**GOOD, "sn": other, "did": 333, "mac": ""}})
R.robot_id = real
check(len(found) == 1 and "dirección" in logs[0], "ni dos con la misma dirección en la web")
for main in (RobotConfig(), RobotConfig(did=111)):
    found, logs = find({SN: GOOD}, main=main)
    assert found == [] and all("principal" in x for x in logs) and len(logs) == 2
print("OK sin saber quién es el principal no se atiende a otro")

# de los que no se atienden queda quiénes son, para no confundirlos con los demás
def left_out(ident):
    found, ignored = find_secondaries(install({SN: ident}), MAIN, "conga8090", lambda m: None)
    assert not found
    return {"sn": {c.sn for c in ignored if c.sn}, "did": {c.did for c in ignored if c.did}, "mac": {c.mac for c in ignored if c.mac}}


MAIN = RobotConfig.from_env(data_dir=tempfile.mkdtemp())
check(left_out({**GOOD, "mac": MAIN.mac}) == {"sn": {SN}, "did": {222}, "mac": {MAIN.mac}}
      and left_out({**GOOD, "did": 111, "userid": "abc"}) == {"sn": {SN}, "did": {111}, "mac": {GOOD["mac"]}}
      and left_out({**GOOD, "sn": other}) == {"sn": {SN, other}, "did": {222}, "mac": {GOOD["mac"]}}
      and left_out("{roto") == left_out(None) == {"sn": {SN}, "did": set(), "mac": set()},
      "de los que se quedan fuera se devuelve lo que se sepa: SN, DID y MAC")
real_ls, os.listdir = os.listdir, lambda p: (_ for _ in ()).throw(PermissionError(13, "Permiso denegado"))
try:
    names, (found, ignored) = R.robot_folders("x"), find_secondaries("x", MAIN, "y", logs.append)
finally:
    os.listdir = real_ls
d = install({SN: GOOD})
real_isdir, real_isfile = os.path.isdir, os.path.isfile
os.path.isdir = os.path.isfile = lambda p: False          # lo que devuelven sin permiso para mirar
try:
    hidden = R.robot_folders(d)
finally:
    os.path.isdir, os.path.isfile = real_isdir, real_isfile
check(hidden == [SN], "una carpeta que no se deja mirar también cuenta")
check(names and not found and "Permiso denegado" in logs[-1], "no poder leer robots/ no es lo mismo que no tener más robots")

print("TODO OK")
