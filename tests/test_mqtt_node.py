"""MQTT_NODE: dos instalaciones en el mismo broker no comparten topics; sin definirlo, todo sigue igual."""
import json
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend.mock import MockRobot
from backend.mqtt_bridge import MqttBridge
from backend.schedules import ScheduleStore
from conga_core.config import RobotConfig


class FakeClient:
    def __init__(self):
        self.pubs, self.subs = {}, set()

    def publish(self, topic, payload, retain=False):
        self.pubs[topic] = payload

    def subscribe(self, topic):
        self.subs.add(topic)


def bridge(did="111", **extra):
    env = {"MQTT_HOST": "localhost", "ROBOT_DID": did, **extra}
    store = ScheduleStore(os.path.join(tempfile.mkdtemp(), "schedules.json"))
    br = MqttBridge(MockRobot(), store, lambda k, d=None: env.get(k, d), lambda: 1, lambda: {1: {"name": "Sala"}},
                    log=lambda *a: None)
    br.client = FakeClient()
    br._on_connect(br.client, None, None, 0)       # suscripciones + autodiscovery + estado
    br.publish_state()
    return br


def entities(br):
    """unique_id -> config de cada entidad anunciada en HA."""
    cfgs = [json.loads(p) for t, p in br.client.pubs.items() if t.endswith("/config") and p]
    return {c["unique_id"]: c for c in cfgs}


# sin definir, vacío o en blanco: el nodo, el client_id y las entidades de siempre
for extra in ({}, {"MQTT_NODE": ""}, {"MQTT_NODE": "  "}, {"MQTT_NODE": "conga8090"}):
    br = bridge(**extra)
    assert br.node == "conga8090" and br.t_cmd == "conga/conga8090/command", extra
    assert br._client_id() == "conga_111_ca", extra
    assert "homeassistant/vacuum/conga8090/config" in br.client.pubs, extra
    assert "conga/conga8090/command" in br.client.subs, extra

# el nodo no cambia los unique_id: van con el DID del robot
a, b = bridge("111"), bridge("222", MQTT_NODE="conga_b")
assert len(entities(a)) > 20 and set(entities(a)) == set(entities(bridge("111", MQTT_NODE="otro")))

# dos instalaciones: ni un topic en común, salvo los generales de HA y los vacíos con que cada una
# retira las identidades antiguas (conga_0, conga_123456)
shared = {t for t in set(a.client.pubs) & set(b.client.pubs) if a.client.pubs[t] or b.client.pubs[t]}
assert not shared, shared
shared = {t for t in a.client.subs & b.client.subs if not t.startswith("homeassistant/")}
assert not shared, shared
assert not set(entities(a)) & set(entities(b))
assert "conga/conga8090/" not in json.dumps(entities(b)), "sus entidades no apuntan al otro nodo"
assert "homeassistant/vacuum/conga_b/config" in b.client.pubs

# recién instaladas aún no saben su DID: el client_id no puede coincidir
assert bridge("0")._client_id() != bridge("0", MQTT_NODE="conga_b")._client_id()

# caracteres que romperían el topic
assert bridge(MQTT_NODE=" conga/b+#1 ").node == "conga_b__1"

# --- varios robots en la MISMA instalación (#48): mismo entorno, un puente por robot ---
def robot(did):
    r = MockRobot()
    r.cfg = RobotConfig(did=did)
    r.sent = []
    r.command = lambda control: r.sent.append(control) or {"result": 0}
    return r


def pair(**env):
    """El principal (DID 111) y otro (DID 222), con el entorno del principal."""
    out = []
    for did, kw in ((111, {"other_uids": {"conga_222"}}), (222, {"node": "conga_222", "other_uids": {"conga_111"}})):
        store = ScheduleStore(os.path.join(tempfile.mkdtemp(), "schedules.json"))
        e = {"MQTT_HOST": "localhost", **env}
        br = MqttBridge(robot(did), store, lambda k, d=None, e=e: e.get(k, d), lambda: 1,
                        lambda: {1: {"name": "Sala"}}, log=lambda *a: None, **kw)
        br.client = FakeClient()
        br._on_connect(br.client, None, None, 0)
        out.append(br)
    return out


def message(topic, payload, retain=False):
    return SimpleNamespace(topic=topic, payload=payload.encode(), retain=retain)


# el ROBOT_DID del entorno puede ser el de cualquiera, y el MQTT_NODE es solo del principal
for env in ({}, {"ROBOT_DID": "111"}, {"ROBOT_DID": "222"}, {"ROBOT_DID": "333", "MQTT_NODE": "arriba"}):
    a, b = pair(**env)
    assert (a.node, a.uid) == (env.get("MQTT_NODE", "conga8090"), "conga_111"), env
    assert (b.node, b.uid) == ("conga_222", "conga_222") and a._client_id() != b._client_id(), env
    assert set(entities(b)) and not set(entities(a)) & set(entities(b)), env
    # ninguno borra las entidades del otro; las de identidades antiguas las retira solo el principal
    assert not [t for t in a.client.pubs if "conga_222" in t], env
    assert not [t for t in b.client.pubs if "conga_111" in t or "conga_123456" in t or "conga_0_" in t], env
    assert [t for t in a.client.pubs if "conga_123456" in t], env
assert [t for t in pair(ROBOT_DID="333")[0].client.pubs if "conga_333" in t], "la del entorno, como siempre"

# una orden que el broker tuviera guardada para el dueño anterior del nodo no se le da a un robot añadido
a, b = pair()
for br, node, expected in ((b, "conga_222", 0), (a, "conga8090", 1)):
    br._on_message(None, None, message(f"conga/{node}/command", "pause", retain=True))
    assert len(br.robot.sent) == expected, node
b._on_message(None, None, message("conga/conga_222/command", "pause"))
assert len(b.robot.sent) == 1, "las órdenes normales sí"
b._on_message(None, None, message("homeassistant/button/conga_222_room_9/config", "{}", retain=True))
b._on_message(None, None, message("homeassistant/button/conga_111_room_9/config", "{}", retain=True))
assert b.client.pubs["homeassistant/button/conga_222_room_9/config"] == "", "retira sus habitaciones viejas"
assert "homeassistant/button/conga_111_room_9/config" not in b.client.pubs, "y no las del otro"

print("mqtt node OK")
