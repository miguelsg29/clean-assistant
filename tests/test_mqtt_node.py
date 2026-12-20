"""MQTT_NODE: dos instalaciones en el mismo broker no comparten topics; sin definirlo, todo sigue igual."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend.mock import MockRobot
from backend.mqtt_bridge import MqttBridge
from backend.schedules import ScheduleStore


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

print("mqtt node OK")
