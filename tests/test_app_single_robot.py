"""Con un solo robot, agrupar su estado en RobotContext no cambia nada (#48): mismos ficheros en
DATA_DIR, mismo nodo MQTT, misma API, y lo guardado se recupera al reiniciar.

Cada fase importa backend.app en su propio proceso, porque app.py lee DATA_DIR al importarse."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

API = """GET /api/backups, POST /api/backups/restore, GET /api/diagnostics, GET /api/rooms/due,
POST /api/prefs/due_days, GET /api/battery, GET /api/config/export, GET /api/history, GET /api/identity/export, GET /api/info,
GET /api/link, GET /api/map, GET /api/maps, GET /api/maps/history, GET /api/maps/history/{map_id}/{version},
GET /api/maps/history/{map_id}/{version}/export, GET /api/maps/history/{map_id}/{version}/preview.png, GET /api/robot/orders, GET /api/schedules,
GET /api/schedules/suggested, GET /api/sensors, GET /api/setup, GET /api/state, GET /api/view, GET /api/zones,
POST /api/command, POST /api/config/import, POST /api/consumable/reset, POST /api/firstrun/ack,
POST /api/history/clear, POST /api/identity/import, POST /api/link/set, POST /api/maps/create,
POST /api/maps/delete, POST /api/maps/rename, POST /api/maps/select, POST /api/maps/wipe, POST /api/prefs/lang,
POST /api/prefs/map_image_interval, POST /api/prefs/map_image_live, POST /api/prefs/resend_before_clean, POST /api/prefs/resend_restrictions_before_clean,
POST /api/robot/orders/delete, POST /api/robot/orders/refresh, POST /api/robot/orders/toggle,
POST /api/robot/zones/delete, POST /api/robot/zones/update, POST /api/room/update, POST /api/rooms/merge,
POST /api/rooms/split, POST /api/schedules/delete, POST /api/schedules/run, POST /api/schedules/save,
POST /api/schedules/toggle, POST /api/sensors/reset, GET /api/bag, POST /api/bag/reset, POST /api/bag/days, POST /api/prefs/name, POST /api/view/set, POST /api/zones/add,
POST /api/zones/delete, POST /api/zones/rename, POST /api/zones/update"""
OLD_MAPS = {"maps": [{"id": 7, "name": "Casa"}], "deleted": []}
# carpeta de una instalación con un solo robot, con el contenido que dejaba la 0.39.8. Escrito a mano a
# propósito: así se nota también si cambian a la vez la forma de guardar y la de leer
SN = "500400000001"
OLD_ROOMS = [{"id": 1, "name": "Cocina", "type": None, "material": None},
             {"id": 2, "name": "Salón", "type": None, "material": None}]
OLD = {
    "identity.json": {"did": 111, "userid": 911, "sn": SN, "mac": "aa:bb:cc:00:00:01", "factory_id": "1003",
                      "project_type": "CECOTECCRL350-1001"},
    "firstrun.json": {"done": True, "ts": 1760000000.0, "notice": False},
    "link.json": {"mode": "cloud"},
    "view.json": {"rot": 2, "flip": 0},
    "prefs.json": {"collect_freq": 2, "base_type": "Colector automático", "ota": 1, "map_image_live": True,
                   "map_image_interval": 12, "resend_before_clean": True, "due_days": 5, "lang": "pt",
                   "clean_prefs": {"fan": "Turbo", "water": "Alto", "mop": "Fuerte", "mode": "Auto",
                                   "twice": True, "turbo_carpet": False}},
    "room_names.json": {"5": {"1": "Cocina", "2": "Salón"}},
    "maps.json": {"maps": [{"id": 5, "name": "Casa", "house": "", "rooms": OLD_ROOMS}], "deleted": [9], "saved": 5},
    "map_cache.json": {"name": "Casa", "rooms": OLD_ROOMS},
    "zones.json": {"zones": [{"id": 1, "kind": "nogo", "points": [[0, 0], [1, 0], [1, 1]], "name": "Z", "mapid": 5}]},
    "schedules.json": {"plans": [{"id": "p1", "name": "Mañana", "time": "09:00", "days": ["lun", "mie"],
                                  "rooms": [{"room": 1, "fan": "Turbo", "water": "Alto", "mop": "Fuerte"}],
                                  "enable": True, "mapid": 5}]},
    "history.json": {"entries": [{"id": 1760000000000, "kind": "clean", "type": "rooms", "date": "09/10/2025", "time_hm": "08:53",
                                  "rooms": ["Cocina"], "room_ids": [1], "area": 9.5, "duration": 14, "map_id": 5,
                                  "map_name": "Casa"}]},
}
FILES = {"zones.json", "schedules.json", "maps.json", "history.json", "battery_health.json", "sensor_care.json",
         "firstrun.json", "view.json", "prefs.json", "map_cache.json", "link.json", "room_names.json"}


def check(cond, msg):
    assert cond, msg
    print("OK", msg)


def fase_nueva(A, data):
    """Instalación nueva: un solo contexto, los alias de siempre y las mismas rutas."""
    c = A.ctx
    check(os.listdir(data) == [], "importar la app no crea ficheros")
    check(A.robot is c.robot and A.mqtt is c.mqtt, "robot y mqtt siguen siendo los de siempre (= ctx)")
    check(c.data_dir == data and A.DATA_DIR == data, "el contexto usa DATA_DIR")
    check(A.mqtt.robot is c.robot and A.mqtt.schedules is c.schedules, "el puente MQTT va con este robot")
    check(A.mqtt.node == "conga8090" and A.mqtt.t_cmd == "conga/conga8090/command"
          and A.mqtt.uid == "conga_123456", "mismo nodo e identificador MQTT")
    check(A.mqtt.view_provider() is c.view_settings and A.mqtt.lang_provider() == c.ui_prefs["lang"]
          and A.mqtt.battery_provider == c.battery_health.summary and A.mqtt.sensors_provider == c.sensor_care.summary
          and A.mqtt.pre_clean_resend == A._resend_zones_and_prefs, "proveedores del puente sobre este contexto")
    check(c.first_run == {"done": False, "apply": True, "notice": False}, "primer arranque: se aplicarán los defaults")
    check(c.view_settings == {"rot": 0, "flip": 1}, "vista por defecto (con espejo)")
    check((c.robot.ota_enforce, c.robot.state.auto_upgrade) == (0, 0), "actualizaciones del robot, desactivadas")
    api = {f"{','.join(sorted(r.methods))} {r.path}" for r in A.app.routes
           if r.path.startswith("/api/") and getattr(r, "methods", None)}
    check(api == {x.strip() for x in API.split(",")}, f"mismas rutas HTTP ({len(api)})")
    check({r.path for r in A.app.routes if type(r).__name__ == "APIWebSocketRoute"} == {"/ws"}, "mismo WebSocket")

    # cambia y guarda un poco de todo
    asyncio.run(A.set_view({"rot": 1, "flip": 0}))
    asyncio.run(A.set_map_image_live({"value": True}))
    asyncio.run(A.set_lang({"value": "en"}))
    A.mqtt.prefs["fan"] = "Turbo"
    A._save_prefs()
    A._save_link("cloud")
    c.room_cache["5"] = {"1": "Sala"}
    A._save_room_names()
    c.robot.map = {"rooms": [], "name": "Casa"}
    A._save_map()
    c.zones.add("nogo", [[0, 0], [1, 0], [1, 1]], "Z", mapid=5)
    c.schedules.plans.append({"id": "p1", "name": "Mañana"})
    c.schedules._save()
    c.house_maps.record_active(5, "Casa")
    c.history.add({"id": 1, "kind": "clean"})
    A._mark_first_run_done()
    got = set(os.listdir(data))
    check(got <= FILES and {"view.json", "prefs.json", "link.json", "room_names.json", "map_cache.json",
                            "zones.json", "firstrun.json"} <= got, f"mismos ficheros en DATA_DIR: {sorted(got)}")
    check(not os.path.exists(os.path.join(data, "robots")), "sin carpetas nuevas")


def fase_reinicio(A, data):
    """Al reiniciar sobre la misma carpeta se recupera todo."""
    c = A.ctx
    check(c.view_settings == {"rot": 1, "flip": 0}, "vista recuperada")
    check(c.ui_prefs["map_image_live"] is True and A.mqtt.map_image_live is True and c.ui_prefs["lang"] == "en"
          and A.mqtt.lang_provider() == "en", "preferencias de Clean Assistant recuperadas")
    check(A.mqtt.prefs["fan"] == "Turbo", "sombra de próxima limpieza recuperada")
    check(A._load_link() == "cloud", "modo de enlace recuperado")
    check(c.room_cache == {"5": {"1": "Sala"}}, "nombres de habitación recuperados")
    check(A._load_map() == {"rooms": [], "name": "Casa"}, "mapa cacheado recuperado")
    check(len(c.zones.zones) == 1 and c.schedules.plans[-1]["name"] == "Mañana"
          and any(m["id"] == 5 for m in c.house_maps.maps) and len(c.history.entries) == 1, "almacenes recuperados")
    check(c.first_run["done"] is True and c.first_run["apply"] is False, "ya no es instalación nueva")


def fase_existente(A, data):
    """Instalación de antes (sin firstrun.json): no se tocan los ajustes del usuario."""
    with open(os.path.join(data, "maps.json"), encoding="utf-8") as f:
        check(json.load(f) == OLD_MAPS, "sus datos siguen igual")
    check(A.ctx.first_run["done"] is True and A.ctx.first_run["apply"] is False
          and os.path.exists(os.path.join(data, "firstrun.json")), "instalación existente: no se aplican defaults")


def fase_actualizacion(A, data):
    """Una instalación con un solo robot se actualiza y arranca entera: todo sigue como estaba (#48)."""
    def on_disk():
        out = {}
        for n in os.listdir(data):
            if n.endswith(".bak"):               # copia que se hace al leer cada fichero (jsonstore)
                continue
            if n == "backups":                   # carpeta de la copia diaria
                out[n] = len(os.listdir(os.path.join(data, n)))
                continue
            with open(os.path.join(data, n), encoding="utf-8") as f:
                out[n] = json.load(f)
        return out

    c = A.ctx
    r, m = c.robot, c.mqtt
    check(on_disk() == OLD, "importar la app no cambia lo guardado")
    check((r.cfg.did, r.cfg.userid, r.cfg.sn) == (111, 911, SN) and r.cfg.data_dir == data, "la identidad de siempre")
    check((m.node, m.uid, m.t_cmd) == ("conga8090", "conga_111", "conga/conga8090/command"),
          "mismo nodo e identificador MQTT")

    # el arranque completo, sin red: se apunta en qué orden arranca cada cosa y qué se le manda al robot
    order, sent, published, seen = [], [], {}, {}

    class Broker:
        def publish(self, topic, payload=None, retain=False, **_):
            published[topic] = payload

        def loop_stop(self):
            order.append("fin mqtt")

        def disconnect(self):
            pass

    def robot_start():
        order.append("robot")
        seen.update(link=r.link, map=r.map, ready=all((r.on_update, r.on_map, r.on_pose, r.on_orders, r.on_provision)))

    def mqtt_start():
        order.append("mqtt")
        m.client = Broker()

    class Cloud:
        def __init__(self, cert, key, robots, on_report=None, on_identity=None, **_):
            check(robots == [r], "la nube local atiende a este robot")
            seen.update(report=on_report, identity=on_identity)

        def start(self):
            order.append("nube")

    r.start, r.command, m.start = robot_start, lambda x: sent.append(x) or {}, mqtt_start
    A.LocalCloud, A.LOOP_S = Cloud, 0.01

    class Browser:                               # un navegador con la interfaz abierta
        def __init__(self):
            self.got, self.closed = [], asyncio.Event()

        async def accept(self):
            pass

        async def send_text(self, text):
            self.got.append(json.loads(text)["type"])

        async def receive_text(self):
            await self.closed.wait()
            raise A.WebSocketDisconnect()

    async def until(cond, what):
        for _ in range(500):
            if cond():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(f"no ocurrió: {what}")

    async def session():
        async with A.lifespan(A.app):
            check(order == ["robot", "nube", "mqtt"], "arrancan el robot, la nube local y MQTT, en ese orden")
            check(seen["ready"] and seen["link"] == "cloud" and seen["map"] == OLD["map_cache.json"],
                  "al arrancar, el robot ya tiene sus avisos, su modo de enlace y su último mapa")
            check(on_disk() == OLD, "arrancar no cambia lo guardado")

            r.state.online, r.state.state, r.state.map_head_id = True, "docked", 5
            r.on_update()
            r.on_map()
            r.on_pose()
            r.on_orders()
            m.publish_state()
            seen["identity"]({"did": 222, "sn": "500400000002"}, "")
            await until(lambda: len(published) > 20 and "conga/conga8090/state" in published, "publica en MQTT")

            ws = Browser()
            page = asyncio.create_task(A.websocket(ws))
            await until(lambda: ws.got.count("state") > 2, "el navegador recibe el estado")
            check({"state", "view", "link", "map", "zones", "schedules", "maps", "history"} <= set(ws.got),
                  "el navegador recibe todo al abrir y el estado mientras sigue abierto")
            ws.closed.set()
            await page
            n = len(ws.got)
            await A.broadcast()
            check(len(ws.got) == n, "y nada más al cerrarse")

            tick, r.tick = r.tick, lambda: 1 / 0
            await until(lambda: "robot: ZeroDivisionError" in A.get_diagnostics()["text"], "el error, en el diagnóstico")
            r.tick = tick
            await until(lambda: "errores del bucle: ninguno" in A.get_diagnostics()["text"], "el error se quita")
            check(True, "un error del bucle sale en el diagnóstico solo mientras dura")
        check(order[-1] == "fin mqtt", "al parar, se despide de MQTT")

    asyncio.run(session())
    check([(x["control"], x["order"]["order_name"], x["order"]["roomPer"][0]["room_name"]) for x in sent]
          == [("setOrder6090", "Mañana", "Cocina")],
          "al robot solo se le manda el horario que no tenía: no es un primer arranque")
    check(r.cfg.did == 111, "una identidad ajena no cambia la suya")
    topics = {t.split("/")[1] for t in published if t.startswith("conga/")}
    configs = [t for t in published if t.startswith("homeassistant/") and published[t]]   # vacíos: retirados
    check(topics == {"conga8090"} and "homeassistant/vacuum/conga8090/config" in configs
          and all("/conga_111_" in t for t in configs if "/vacuum/" not in t),
          f"en Home Assistant, los mismos nombres ({len(configs)} entidades)")
    names = [json.loads(published[t]).get("name") or "" for t in configs if "/button/" in t]
    check(all(any(x["name"] in n for n in names) for x in OLD_ROOMS), "y un botón por cada habitación")
    check(m.held_rooms_provider == A._held_rooms and m.ha_notify_provider == A._on_mqtt_connectivity_change
          and m.pre_clean_resend == A._resend_zones_and_prefs and m.due_provider() == [2, 1]
          and m.battery_provider == c.battery_health.summary and m.sensors_provider == c.sensor_care.summary
          and m.sensors_reset == c.sensor_care.reset and m.view_provider() == OLD["view.json"]
          and m.lang_provider() == "pt" and (m.map_image_live, m.map_image_live_s) == (True, 12),
          "el puente MQTT conserva todo lo que consulta")
    check({k: m.prefs[k] for k in OLD["prefs.json"]["clean_prefs"]} == OLD["prefs.json"]["clean_prefs"]
          and (r.ota_enforce, r.state.auto_upgrade, r.state.collect_freq) == (1, 1, 2)
          and c.ui_prefs["due_days"] == 5, "ajustes de limpieza, actualizaciones y vaciado recuperados")
    check(r.rooms_meta() == A._rooms_meta() and c.schedules.project_type() == "CECOTECCRL350-1001",
          "el robot y los horarios consultan lo suyo")
    check(A.backups is c.backups and A.mqtt is c.mqtt and A.robot is c.robot, "robot, mqtt y backups, los de siempre")
    now = on_disk()
    check({n: now[n] for n in OLD} == OLD and set(now) <= FILES | {"identity.json", "backups"} and now["backups"] == 1,
          f"después de funcionar, los mismos datos (nuevos: {sorted(set(now) - set(OLD))})")


def fase_sin_identidad(A, data):
    """Instalación nueva con un robot de verdad: empieza en modo nube, para aprender quién es."""
    r, seen = A.ctx.robot, {}

    class Cloud:
        def __init__(self, *_a, on_identity=None, **_):
            seen["identity"] = on_identity

        def start(self):
            pass

    r.start, r.command, A.LocalCloud = lambda: seen.update(link=r.link), lambda x: {}, Cloud

    async def session():
        async with A.lifespan(A.app):
            check(seen["link"] == "cloud", "sin identidad, arranca en modo nube")
            check((r.ota_enforce, r.state.auto_upgrade) == (0, 0), "actualizaciones del robot, desactivadas")
            seen["identity"]({"did": 111, "sn": SN}, "")

    asyncio.run(session())
    with open(os.path.join(data, "identity.json"), encoding="utf-8") as f:
        check(json.load(f)["did"] == 111 and r.cfg.sn == SN and r.link == "local", "la aprende, la guarda y pasa a local")


def run(fase, data, **extra):
    env = {k: v for k, v in os.environ.items() if k != "SUPERVISOR_TOKEN"}
    # explícitos, para que no los cambie un .env local
    env.update({"DATA_DIR": data, "CONGA_MODE": "mock", "CONGA_BACKEND": "new", "MQTT_HOST": "", "MQTT_NODE": "",
                "UI_PASSWORD": "", "CONGA_LINK": "local", "ROBOT_DID": "123456", "PYTHONIOENCODING": "utf-8", **extra})
    p = subprocess.run([sys.executable, os.path.abspath(__file__), fase], cwd=ROOT, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    print(p.stdout.strip())
    assert p.returncode == 0, p.stderr[-3000:]


if len(sys.argv) > 1:
    from backend import app as A
    {"nueva": fase_nueva, "reinicio": fase_reinicio, "existente": fase_existente,
     "actualizacion": fase_actualizacion, "sin_identidad": fase_sin_identidad}[sys.argv[1]](A, os.environ["DATA_DIR"])
else:
    with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as old:
        run("nueva", data)
        run("reinicio", data)
        with open(os.path.join(old, "maps.json"), "w", encoding="utf-8") as f:
            json.dump(OLD_MAPS, f)
        run("existente", old)
    with tempfile.TemporaryDirectory() as data:
        run("sin_identidad", data, CONGA_MODE="real")
    with tempfile.TemporaryDirectory() as data:
        for name, content in OLD.items():
            with open(os.path.join(data, name), "w", encoding="utf-8") as f:
                json.dump(content, f)
        run("actualizacion", data, CONGA_MODE="real", ROBOT_DID="333", ROBOT_SN="500400000003")
    print("OK app con un robot")
