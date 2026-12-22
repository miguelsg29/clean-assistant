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
GET /api/link, GET /api/map, GET /api/maps, GET /api/robot/orders, GET /api/schedules,
GET /api/schedules/suggested, GET /api/sensors, GET /api/setup, GET /api/state, GET /api/view, GET /api/zones,
POST /api/command, POST /api/config/import, POST /api/consumable/reset, POST /api/firstrun/ack,
POST /api/history/clear, POST /api/identity/import, POST /api/link/set, POST /api/maps/create,
POST /api/maps/delete, POST /api/maps/rename, POST /api/maps/select, POST /api/maps/wipe, POST /api/prefs/lang,
POST /api/prefs/map_image_interval, POST /api/prefs/map_image_live, POST /api/prefs/resend_before_clean,
POST /api/robot/orders/delete, POST /api/robot/orders/refresh, POST /api/robot/orders/toggle,
POST /api/robot/zones/delete, POST /api/robot/zones/update, POST /api/room/update, POST /api/rooms/merge,
POST /api/rooms/split, POST /api/schedules/delete, POST /api/schedules/run, POST /api/schedules/save,
POST /api/schedules/toggle, POST /api/sensors/reset, POST /api/view/set, POST /api/zones/add,
POST /api/zones/delete, POST /api/zones/rename, POST /api/zones/update"""
OLD_MAPS = {"maps": [{"id": 7, "name": "Casa"}], "deleted": []}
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


def run(fase, data):
    env = {k: v for k, v in os.environ.items() if k != "SUPERVISOR_TOKEN"}
    # explícitos, para que no los cambie un .env local
    env.update({"DATA_DIR": data, "CONGA_MODE": "mock", "CONGA_BACKEND": "new", "MQTT_HOST": "", "MQTT_NODE": "",
                "UI_PASSWORD": "", "ROBOT_DID": "123456", "PYTHONIOENCODING": "utf-8"})
    p = subprocess.run([sys.executable, os.path.abspath(__file__), fase], cwd=ROOT, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    print(p.stdout.strip())
    assert p.returncode == 0, p.stderr[-3000:]


if len(sys.argv) > 1:
    from backend import app as A
    {"nueva": fase_nueva, "reinicio": fase_reinicio, "existente": fase_existente}[sys.argv[1]](A, os.environ["DATA_DIR"])
else:
    with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as old:
        run("nueva", data)
        run("reinicio", data)
        with open(os.path.join(old, "maps.json"), "w", encoding="utf-8") as f:
            json.dump(OLD_MAPS, f)
        run("existente", old)
    print("OK app con un robot")
