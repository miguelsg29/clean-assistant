"""Clean Assistant — backend FastAPI.

Expone el robot (real o simulado) como una API REST + WebSocket, y sirve el
frontend. En v0.1 usa el robot simulado (`MockRobot`); el robot real (servidor
TLS+WS que suplanta la nube) se enchufará aquí mismo con la misma interfaz.

Arrancar:  uvicorn backend.app:app --reload
"""
from __future__ import annotations
import asyncio
import datetime
import json
import os
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from conga_core import commands as cmd
from conga_core import map as cmap
from conga_core.config import load_env, save_identity
from backend.mock import MockRobot
from backend.zones import ZoneStore
from backend.schedules import ScheduleStore, suggested_plans, plan_from_order, run_controls, app_order_name
from backend.maps import MapStore
from backend.map_history import MapHistory, atomic_json, valid_map
from backend.history import HistoryStore
from backend.battery import BatteryHealth
from backend.sensors import SensorCare
from backend.mqtt_bridge import MqttBridge
from backend.cloud_stub import LocalCloud
from backend.i18n import VALID_LANGS, t

STATIC = Path(__file__).parent / "static"
env = load_env()


class _Timestamped:
    """Antepone fecha y hora a cada línea del log (petición de @zjuanma, #15)."""
    def __init__(self, stream):
        self._s, self._bol = stream, True

    def write(self, text):
        out = []
        for part in text.splitlines(keepends=True):
            if self._bol:
                out.append(time.strftime("%Y-%m-%d %H:%M:%S "))
            out.append(part)
            self._bol = part.endswith("\n")
        return self._s.write("".join(out))

    def __getattr__(self, name):
        return getattr(self._s, name)


if not isinstance(sys.stdout, _Timestamped):
    sys.stdout = _Timestamped(sys.stdout)


def _apply_host_timezone():
    """En el add-on de HA, aplica al proceso la zona horaria configurada en Home Assistant
    (vía Supervisor). Sin esto, el contenedor suele estar en UTC y la conversión de horarios
    (UTC<->local) no se aplica -> los horarios se disparan con desfase (p. ej. 2 h)."""
    import urllib.request
    tok = os.environ.get("SUPERVISOR_TOKEN")
    if not tok or not hasattr(time, "tzset"):
        return
    for path in ("/supervisor/info", "/core/info", "/info"):
        try:
            req = urllib.request.Request("http://supervisor" + path,
                                         headers={"Authorization": "Bearer " + tok})
            with urllib.request.urlopen(req, timeout=4) as r:
                tz = ((json.load(r).get("data") or {}).get("timezone"))
            if tz:
                os.environ["TZ"] = tz
                time.tzset()
                off = int(datetime.datetime.now().astimezone().utcoffset().total_seconds() // 60)
                # Si tras aplicar la TZ el offset sigue en 0 pero la zona no es UTC, casi seguro
                # falta tzdata en la imagen (Alpine): avísalo, porque los horarios saldrán a
                # destiempo (el reloj del robot se quedaría en UTC).
                if off == 0 and tz not in ("UTC", "Etc/UTC"):
                    print(f"[tz] AVISO: {tz} pero offset=0; ¿falta tzdata? los horarios saldrán a destiempo")
                else:
                    print(f"[tz] zona horaria del host aplicada: {tz} (offset {off:+d} min)")
                return
        except Exception:
            continue


_apply_host_timezone()

# Carpeta de datos persistentes (mapa, zonas, horarios, vista, enlace, identidad).
# Por defecto el directorio actual (desarrollo); en el add-on se apunta a /data.
DATA_DIR = os.environ.get("DATA_DIR", ".")
def _data(name: str) -> str:
    return os.path.join(DATA_DIR, name)

# CONGA_MODE=real -> servidor TLS+WS que habla con tu Conga (necesita datos en .env
# y certificados). Por defecto 'mock': robot simulado, para desarrollar sin robot.
MODE = (env("CONGA_MODE", "mock") or "mock").lower()
# CONGA_BACKEND=legacy -> generación 3irobotix 3xxx/4xxx (Conga 3090/3490/4090…): protocolo
# propio en TCP claro (4010/4030/4050), sin TLS/WebSocket. Por defecto 'new' (8090/9090/4690…).
BACKEND = (env("CONGA_BACKEND", "new") or "new").lower()
LEGACY = MODE == "real" and BACKEND == "legacy"
# CONGA_BACKEND=robeye -> Rowenta X-plorer Serie 80 y demás RobArt «RobEye»: API HTTP local del
# robot (puerto 8080, opción ROBOT_IP). Sin nube que suplantar.
ROBEYE = MODE == "real" and BACKEND == "robeye"
# CONGA_BACKEND=tuya -> robots sobre Tuya (Conga 8290…): protocolo local de Tuya (puerto 6668) con
# la local key del robot (opciones TUYA_DEVICE_ID / TUYA_LOCAL_KEY / TUYA_VERSION). Sin nube.
TUYA = MODE == "real" and BACKEND == "tuya"
# backends a los que CA llama directamente (sin DNS que redirigir ni identidad que aprender)
LOCAL_API = ROBEYE or TUYA
# backends cuyos horarios lanza Clean Assistant a su hora (no el robot)
CA_SCHEDULES = LEGACY or LOCAL_API
BACKEND_NAME = "legacy" if LEGACY else "robeye" if ROBEYE else "tuya" if TUYA else "new"
if MODE == "real":
    from conga_core.config import RobotConfig
    if ROBEYE:
        from conga_core.robeye.robot import RobEyeRobot
        robot = RobEyeRobot(RobotConfig.from_env(), host=(env("ROBOT_IP", "") or "").strip(),
                            names_path=_data("robeye_rooms.json"),
                            subnet_hint=lambda: _server_ip())
    elif TUYA:
        from conga_core.tuya.robot import TuyaRobot
        robot = TuyaRobot(RobotConfig.from_env(), host=(env("ROBOT_IP", "") or "").strip(),
                          dev_id=env("TUYA_DEVICE_ID", "") or "", local_key=env("TUYA_LOCAL_KEY", "") or "",
                          version=env("TUYA_VERSION", "3.3") or "3.3", data_dir=_data("."),
                          subnet_hint=lambda: _server_ip())
    elif LEGACY:
        from conga_core.legacy.robot import LegacyRobot
        robot = LegacyRobot(RobotConfig.from_env())
    else:
        from conga_core.robot import RealRobot
        robot = RealRobot(RobotConfig.from_env())
else:
    robot = MockRobot()

clients: set[WebSocket] = set()
zones = ZoneStore(_data("zones.json"))       # zonas de Clean Assistant (persistentes)
schedules = ScheduleStore(_data("schedules.json"))   # horarios (persistentes)
schedules.project_type = lambda: getattr(getattr(robot, "cfg", None), "project_type", None)
if hasattr(robot, "rooms_meta"):
    robot.rooms_meta = lambda: _rooms_meta()
house_maps = MapStore(_data("maps.json"))    # mapas de la casa vistos (para listar/cambiar)
history = HistoryStore(_data("history.json"))   # registro de actividad (historial de limpiezas)
battery_health = BatteryHealth(_data("battery_health.json"))   # ciclos, consumo, carga y salud
sensor_care = SensorCare(_data("sensor_care.json"))   # aviso de limpiar sensores cada 35 h de trabajo
# seguimiento de un mapeo nuevo en curso: al volver a la base tras mapear -> setSaveMap
_new_map = {"pending": False, "moved": False}
_last_active_id = [None]   # último mapa activo difundido (para no reenviar en cada frame)
_last_disc_sig = [None]   # habitaciones del último descubrimiento MQTT publicado (ver on_map)
_session = [None]          # sesión de limpieza en curso (para el historial)
_clean_trigger = {"ts": 0.0, "rooms": []}   # última orden de limpieza lanzada desde CA
# gen. legacy: horarios que lanza CA a su hora (id del plan -> minuto lanzado; último lanzado)
_legacy_sched = {"fired": {}, "last": None}
_last_fault = [None]       # último faultCode registrado en el historial (para no repetir)

# ------- valores por defecto de PRIMER ARRANQUE (solo instalación nueva) -------
# En una instalación nueva se aplican una vez: actualizaciones automáticas (OTA) desactivadas
# y vaciado del colector "después de cada limpieza". En una instalación EXISTENTE (al
# actualizar) NO se tocan los ajustes del usuario: se marca como hecho sin aplicar nada.
FIRSTRUN_PATH = _data("firstrun.json")
_STATE_FILES = ("link.json", "maps.json", "schedules.json", "zones.json",
                "identity.json", "map_cache.json", "history.json", "view.json")


def _is_fresh_install() -> bool:
    """True si no hay NINGÚN dato previo de Clean Assistant (instalación desde cero)."""
    return not any(os.path.exists(_data(n)) for n in _STATE_FILES)


# [aplicado, hacer(=aplicar defaults al conectar)]: se resuelve en el arranque (lifespan)
_first_run = {"done": os.path.exists(FIRSTRUN_PATH), "apply": False, "notice": False}
try:
    with open(FIRSTRUN_PATH, encoding="utf-8") as _f:
        _first_run["notice"] = bool(json.load(_f).get("notice"))
except Exception:
    pass


def _mark_first_run_done(notice: bool = False):
    """notice=True: se cambiaron ajustes del robot y la interfaz debe avisar UNA vez (#14)."""
    _first_run["done"] = True
    _first_run["apply"] = False
    _first_run["notice"] = notice
    try:
        with open(FIRSTRUN_PATH, "w", encoding="utf-8") as f:
            json.dump({"done": True, "ts": time.time(), "notice": notice}, f)
    except Exception:
        pass


def _apply_first_run_defaults():
    """Aplica los defaults de primer arranque en cuanto el robot conecta, TANTO en local
    COMO en cloud: actualizaciones automáticas (OTA) desactivadas y vaciado tras cada
    limpieza. Las OTA quedan siempre OFF por defecto en ambos modos; el usuario las puede
    activar a mano después (acción «ota»). En cloud el comando se inyecta por la pasarela."""
    if _first_run["done"] or not _first_run["apply"]:
        return
    if not getattr(robot.state, "online", False):
        return                                   # aún sin robot: se reintenta al conectar
    try:
        robot.command(cmd.set_upgrade(False))    # OTA (auto-actualización) desactivada
        robot.state.auto_upgrade = 0
        robot.command(cmd.dust_freq(0))          # vaciar tras cada limpieza
        robot.state.collect_freq = 0
        if robot.state.base_type is None:
            robot.state.base_type = "Colector automático"   # base por defecto del 8090 Ultra
        _save_prefs()
        print("[firstrun] defaults aplicados: OTA off + vaciado tras cada limpieza")
    except Exception:
        _mark_first_run_done()
        return
    _mark_first_run_done(notice=True)         # la interfaz avisa de lo que se ha cambiado


# resuelve el primer arranque al importar (antes de que el robot cree ficheros de estado):
# instalación NUEVA -> aplicar defaults al conectar; instalación EXISTENTE -> no tocar nada.
if not _first_run["done"]:
    if _is_fresh_install():
        _first_run["apply"] = True
        print("[firstrun] instalación nueva: se aplicarán OTA off + vaciado tras cada limpieza")
    else:
        _mark_first_run_done()

# orientación del mapa (giro 0-3 x90° + espejo), persistente en view.json
VIEW_PATH = _data("view.json")


def _load_view() -> dict:
    try:
        with open(VIEW_PATH, encoding="utf-8") as f:
            v = json.load(f)
        return {"rot": int(v.get("rot", 0)) % 4, "flip": 1 if v.get("flip") else 0}
    except Exception:
        # por defecto (instalación nueva) con espejo: el mapa del Conga sale invertido
        # respecto a la casa real, así el usuario no tiene que darle al botón cada vez.
        # El de un RobEye (Rowenta) ya sale como la casa.
        return {"rot": 0, "flip": 0 if ROBEYE else 1}


view_settings = _load_view()


def _save_view():
    try:
        with open(VIEW_PATH, "w", encoding="utf-8") as f:
            json.dump(view_settings, f)
    except Exception:
        pass


# Preferencias locales que el robot NO reenvía en report_data y que además no siempre responde
# al consultarlas (frecuencia de autovaciado, ctrltype 16; tipo de base, ctrltype 17). Se guardan
# aquí para no perderlas al reiniciar/actualizar el add-on: el robot conserva su propio ajuste,
# esto solo conserva lo que mostramos (y sirve de valor por defecto). Si el robot SÍ responde
# get_pref(16) al conectar, ese valor manda y sobrescribe al guardado.
PREFS_PATH = _data("prefs.json")


# preferencias propias de Clean Assistant (no del robot): se aplican al puente MQTT al crearlo
# "lang": idioma de las entidades/opciones que el puente MQTT publica en HA (backend/i18n.py).
# Es el selector de "idioma de entidades" de la Zona de peligro (entityLangSel), NO el selector
# de idioma de la propia interfaz web (langSel, puramente client-side) -- el front llama a
# /api/prefs/lang cuando el usuario lo cambia ahí.
_ui_prefs = {"map_image_live": False, "map_image_interval": 30,
             "resend_before_clean": False, "lang": "es"}
# rango permitido para map_image_interval (ver MqttBridge.map_image_live_s / MAP_IMAGE_LIVE_S):
# por debajo de 5 s se arriesga a saturar MQTT si el robot informa posición muy seguido; por
# encima de 30 s (el valor por defecto de siempre) deja de sentirse "en vivo".
MAP_LIVE_INTERVAL_MIN, MAP_LIVE_INTERVAL_MAX = 5, 30


def _clamp_map_interval(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return 30
    return max(MAP_LIVE_INTERVAL_MIN, min(MAP_LIVE_INTERVAL_MAX, v))

# sombra de "próxima limpieza" (mqtt.prefs: fan/water/mop/mode/twice/turbo_carpet -- ver
# mqtt_bridge.py). Se cargan aquí pero el puente MQTT todavía no existe en este punto del
# arranque (_load_prefs() corre antes de crear `mqtt`), así que se guardan en este dict de paso
# y se vuelcan sobre mqtt.prefs justo después de construirlo, más abajo.
_loaded_clean_prefs = {}
_CLEAN_PREF_KEYS = ("fan", "water", "mop", "mode", "twice", "turbo_carpet")


def _load_prefs():
    try:
        with open(PREFS_PATH, encoding="utf-8") as f:
            p = json.load(f)
    except Exception:
        return
    cf = p.get("collect_freq")
    if cf is not None:
        try:
            robot.state.collect_freq = int(cf)
        except (TypeError, ValueError):
            pass
    if p.get("base_type"):
        robot.state.base_type = p["base_type"]
    if "ota" in p:
        try:
            robot.ota_enforce = 1 if int(p["ota"]) else 0
        except (TypeError, ValueError):
            robot.ota_enforce = 0
        robot.state.auto_upgrade = robot.ota_enforce
    _ui_prefs["map_image_live"] = bool(p.get("map_image_live", False))
    _ui_prefs["map_image_interval"] = _clamp_map_interval(p.get("map_image_interval", 30))
    _ui_prefs["resend_before_clean"] = bool(p.get("resend_before_clean", False))
    _ui_prefs["lang"] = p.get("lang") if p.get("lang") in VALID_LANGS else "es"
    cp = p.get("clean_prefs")
    if isinstance(cp, dict):
        for k in _CLEAN_PREF_KEYS:
            if k in cp:
                _loaded_clean_prefs[k] = cp[k]


def _save_prefs():
    try:
        with open(PREFS_PATH, "w", encoding="utf-8") as f:
            json.dump({"collect_freq": robot.state.collect_freq,
                       "base_type": robot.state.base_type,
                       "ota": getattr(robot, "ota_enforce", 0),
                       "map_image_live": _ui_prefs["map_image_live"],
                       "map_image_interval": _ui_prefs["map_image_interval"],
                       "resend_before_clean": _ui_prefs["resend_before_clean"],
                       "lang": _ui_prefs["lang"],
                       "clean_prefs": {k: mqtt.prefs.get(k) for k in _CLEAN_PREF_KEYS}}, f)
    except Exception:
        pass


# Actualizaciones automáticas (OTA) OFF por defecto: el robot las reactiva al reconectar, así que
# se guarda la preferencia y robot.py la reaplica. Solo cambia si el usuario la activa a mano.
robot.ota_enforce = 0
robot.state.auto_upgrade = 0
_load_prefs()


# caché del último mapa: se muestra al arrancar (aunque el robot esté en la base) y se
# refresca cuando el robot envía uno nuevo (al empezar a limpiar y durante la limpieza).
MAP_CACHE = _data("map_cache.json")
map_history = MapHistory(_data("map_history.json"))
_last_saved_map_id = None


def _save_map():
    global _last_saved_map_id
    m = getattr(robot, "map", None)
    if getattr(robot, "map_empty", False) or not valid_map(m):
        return
    try:
        map_id = getattr(robot.state, "map_head_id", None)
        if m.get("map_head_id") not in (None, map_id):
            return
        changed = map_history.record(map_id, m)
        if not changed and map_id and _last_saved_map_id == map_id and os.path.exists(MAP_CACHE):
            return
        cached = dict(m)
        if type(map_id) is int and map_id > 0:
            cached["map_head_id"] = map_id
        atomic_json(MAP_CACHE, cached)
        _last_saved_map_id = map_id
    except (OSError, ValueError, TypeError) as exc:
        print(f"[map history] could not persist map: {exc}")


def _load_map():
    try:
        with open(MAP_CACHE, encoding="utf-8") as f:
            m = json.load(f)
        if not valid_map(m):
            return None
        # Only migrate caches carrying an explicit ID; older anonymous caches
        # remain displayable without guessing which robot map they belong to.
        try:
            map_history.record(m.get("map_head_id"), m)
        except (OSError, ValueError, TypeError) as exc:
            print(f"[map history] could not retain cached map: {exc}")
        return m
    except Exception:
        return None


def _view_map():
    """Mapa a mostrar: el real del robot; si el robot no tiene mapa (borrados todos),
    un marcador 'sin mapa'; si aún no ha llegado ninguno, el de ejemplo."""
    if robot.map:
        m = dict(robot.map)
        m["trail"] = list(getattr(robot, "trail", None) or [])   # recorrido de la limpieza actual
        return m
    m = cmap.sample_map()
    if getattr(robot, "map_empty", False):
        m["no_map"] = True
        m["name"] = "Sin mapa"
        m["rooms"] = []
    return m


# modo de enlace persistente: "local" (impersonador) o "cloud" (pasarela a la nube real)
LINK_PATH = _data("link.json")


def _load_link():
    try:
        with open(LINK_PATH, encoding="utf-8") as f:
            return "cloud" if json.load(f).get("mode") == "cloud" else "local"
    except Exception:
        return None


def _save_link(mode: str):
    try:
        with open(LINK_PATH, "w", encoding="utf-8") as f:
            json.dump({"mode": mode}, f)
    except Exception:
        pass


def _map_head_id() -> int:
    return getattr(robot.state, "map_head_id", None) or 1700000000


def _active_map():
    """id del mapa activo (None si aún no se conoce), para filtrar horarios por mapa."""
    return getattr(robot.state, "map_head_id", None)


ROOM_NAMES_PATH = _data("room_names.json")
# caché de nombres de habitación POR MAPA: {map_id(str): {room_id(str): nombre}}. Se acumula de cada
# mapa decodificado y se persiste, para resolver los nombres del historial contra el mapa de ESA
# limpieza (no el activo) y no perderlos si el robot reconecta y el mapa no está cargado un instante
# (issue #2, @miajed). Los IDs de habitación se repiten entre mapas, por eso la caché es por mapa.
_room_cache: dict = {}


def _load_room_names():
    global _room_cache
    try:
        with open(ROOM_NAMES_PATH, encoding="utf-8") as f:
            d = json.load(f)
            if isinstance(d, dict):
                _room_cache = d
    except Exception:
        pass


def _save_room_names():
    try:
        with open(ROOM_NAMES_PATH, "w", encoding="utf-8") as f:
            json.dump(_room_cache, f, ensure_ascii=False)
    except Exception:
        pass


def _remember_rooms():
    """Guarda/actualiza en la caché los nombres de las habitaciones del mapa cargado ahora."""
    m = getattr(robot, "map", None)
    mid = getattr(robot.state, "map_head_id", None)
    if not m or not m.get("rooms") or not mid:
        return
    names = {str(r["id"]): r["name"] for r in m["rooms"]
             if r.get("named", True) and r.get("id") is not None and r.get("name")}
    cur = dict(_room_cache.get(str(mid)) or {})
    merged = {**cur, **names}
    if names and merged != cur:
        _room_cache[str(mid)] = merged
        _save_room_names()


def _map_room_names(mid) -> dict:
    """{room_id(int): nombre} conocidos del mapa `mid`, desde la caché persistente."""
    out = {}
    for k, v in (_room_cache.get(str(mid)) or {}).items():
        try:
            out[int(k)] = v
        except (TypeError, ValueError):
            pass
    return out


def _rooms_meta() -> dict:
    m = getattr(robot, "map", None)
    if m and m.get("rooms"):
        # solo habitaciones reales (con nombre); descarta segmentos temporales. Con su categoría
        # y suelo: los horarios los llevan (room_type), y la app del 3890 manda p. ej. 2006 (#14)
        return {r["id"]: {"name": r["name"], "type": r.get("type"), "material": r.get("material")}
                for r in m["rooms"] if r.get("named", True)}
    # mapa no cargado en este instante (p. ej. reconexión): usa los nombres cacheados del mapa activo
    return {rid: {"name": n} for rid, n in _map_room_names(getattr(robot.state, "map_head_id", None)).items()}


_load_room_names()


# ------- registro de actividad (historial de limpiezas) -------
def _match_schedule(ts):
    """Nombre del horario del robot que cuadra con este momento (día+hora ±20 min), o None."""
    if CA_SCHEDULES:   # los horarios los lanza CA (_run_due_schedules_legacy), no el robot
        last = _legacy_sched["last"]
        if last and abs(ts - last["ts"]) <= 20 * 60:
            return last["name"]
        if not ROBEYE:     # robeye: el robot también tiene los suyos (get/schedule), abajo
            return None
    dt = datetime.datetime.fromtimestamp(ts)
    wd_bit = {0: 2, 1: 4, 2: 8, 3: 16, 4: 32, 5: 64, 6: 1}[dt.weekday()]   # bits del robot
    mins = dt.hour * 60 + dt.minute
    for o in getattr(robot, "orders", []) or []:
        if not o.get("enable"):
            continue
        # el robot guarda la hora/días en UTC -> pasar a local para comparar con `mins`
        odt, owd = cmd.robot_to_local(int(o.get("day_time", 0) or 0),
                                      int(o.get("weekday", 0) or 0))
        if not (owd & wd_bit):
            continue
        if abs(odt - mins) <= 20:
            return o.get("order_name") or "App"
    return None


def _track_session():
    """Sigue la sesión de limpieza en curso. Devuelve la entrada si acaba de TERMINAR.
    'volviendo a base' cuenta como activa, y solo se cierra al llegar a la base o tras
    3 min sin actividad -> una limpieza larga con cortes NO genera varias entradas."""
    s = robot.state
    active = s.state in ("cleaning", "paused", "returning")
    if active:
        if _session[0] is None:
            if s.state == "returning":                # no iniciar sesión solo por "volviendo"
                return None
            ts = time.time()
            sched = None if (ts - _clean_trigger["ts"] < 90) else _match_schedule(ts)
            pts, pids = getattr(robot, "planned_rooms", (0.0, [])) or (0.0, [])
            _session[0] = {"start": ts, "rooms": [], "area": 0.0, "time": 0,
                           "type": "programada" if sched else "manual", "sched": sched,
                           "map_id": s.map_head_id, "last_active": ts,
                           # habitaciones pedidas justo antes (por si el robot no informa cuál
                           # limpia: 3890 Ultra, #30)
                           "planned": list(pids) if ts - pts < 120 else []}
        ss = _session[0]
        ss["last_active"] = time.time()
        if s.cleaning_room and int(s.cleaning_room) not in ss["rooms"]:
            ss["rooms"].append(int(s.cleaning_room))      # en el orden en que el robot las limpia
        if s.area and s.area > ss["area"]:
            ss["area"] = s.area
        if s.clean_time and s.clean_time > ss["time"]:
            ss["time"] = s.clean_time
        return None
    if _session[0] is not None:                       # sin actividad: cerrar con debounce
        idle_for = time.time() - _session[0].get("last_active", _session[0]["start"])
        if s.state == "docked" or idle_for > 180:
            entry = _finish_session(_session[0])
            _session[0] = None
            return entry
    return None


def _finish_session(ss):
    dur = ss["time"] or max(0, round((time.time() - ss["start"]) / 60))
    if (ss["area"] or 0) < 0.3 and dur < 1:
        return None                                   # sin datos útiles (aborto): no registrar
    dt = datetime.datetime.fromtimestamp(ss["start"])
    days = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    _remember_rooms()                             # refresca la caché con el mapa cargado ahora
    rooms = list(ss["rooms"]) or list(ss.get("planned") or [])
    mid = ss.get("map_id")
    # resuelve los nombres contra el mapa de ESTA limpieza (no el activo); los IDs se repiten entre
    # mapas, así que usar el mapa activo daría nombres erróneos o "Hab N" si se cambió de mapa/reconectó.
    names = _map_room_names(mid)
    if mid and mid == getattr(robot.state, "map_head_id", None):
        names = {**names, **{rid: mv["name"] for rid, mv in _rooms_meta().items()}}   # mapa activo: en vivo
    map_name = next((m["name"] for m in house_maps.as_list(mid) if m["id"] == mid), None)  # nombre de CA
    entry = {"id": int(ss["start"] * 1000), "kind": "clean",
             "type": ss["type"], "sched": ss.get("sched"),
             "date": dt.strftime("%d/%m/%Y"), "time_hm": dt.strftime("%H:%M"),
             "day": days[dt.weekday()],
             "rooms": [names.get(r) or f"Hab {r}" for r in rooms],
             "room_ids": rooms, "area": round(ss["area"] or 0, 2), "duration": dur,
             "map_id": mid, "map_name": map_name}
    # si un informe de la nube ya había registrado esta limpieza (entrada más pobre, sin
    # habitaciones), lo quitamos: esta entrada local es más completa y la sustituye.
    dupes = [e for e in history.entries if e.get("kind") == "clean"
             and e.get("source") == "nube" and abs(_entry_ts(e) - ss["start"]) < _SAME_CLEAN_S]
    if dupes:
        history.entries = [e for e in history.entries if e not in dupes]
        history._save()
    return history.add(entry)


def _track_faults():
    """Registra en el historial un aviso/error nuevo del robot. Devuelve la entrada si
    acaba de aparecer uno. Ignora los avisos de estación (21xx, normales al cargar)."""
    from conga_core.state import _warn_message
    code = robot.state.fault or 0
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 0
    notable = code and not (2100 <= code <= 2199)     # 5xx consumibles / otros = error
    cur = code if notable else None
    if cur == _last_fault[0]:
        return None
    _last_fault[0] = cur
    if not cur:
        return None
    dt = datetime.datetime.now()
    days = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    msg = _warn_message(cur)
    entry = {"id": int(time.time() * 1000), "kind": "fault", "code": cur,
             "message": msg, "is_error": not (500 <= cur <= 599),
             "date": dt.strftime("%d/%m/%Y"), "time_hm": dt.strftime("%H:%M"),
             "day": days[dt.weekday()]}
    return history.add(entry)


def _entry_ts(e: dict) -> float:
    """Epoch (s) de inicio de una entrada del historial, sacado de su id: las entradas
    LOCALES usan id = start*1000 (milisegundos); las de la NUBE usan id = beginTime (s)."""
    i = e.get("id") or 0
    return i / 1000.0 if i > 1e11 else float(i)


# ventana para considerar que dos entradas son la MISMA limpieza (el robot no solapa
# limpiezas y cada una dura decenas de minutos, así que 10 min es holgado y seguro)
_SAME_CLEAN_S = 600


def _ingest_report(rep: dict):
    """Convierte un informe de limpieza (subido por el robot al cloud_stub) en una entrada
    del historial. Solo los sweeping_img con datos útiles. Devuelve la entrada si es NUEVA."""
    if not rep.get("is_img") or not rep.get("beginTime"):
        return None
    dur = int(rep.get("cleanTime") or 0)
    area = round((rep.get("totalArea") or 0) / 100.0, 2)   # totalArea en centésimas de m²
    if area < 0.3 and dur < 1:
        return None                                        # sin datos útiles (aborto): no registrar
    bt = int(rep["beginTime"])
    # dedup entre fuentes: si el seguimiento LOCAL ya registró esta limpieza (más completo:
    # trae habitaciones y el nombre del horario), NO la dupliques con el informe de la nube.
    if any(e.get("kind") == "clean" and abs(_entry_ts(e) - bt) < _SAME_CLEAN_S
           for e in history.entries):
        return None
    dt = datetime.datetime.fromtimestamp(bt)
    days = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    mid = rep.get("mapId") or None
    map_name = next((m["name"] for m in house_maps.as_list(mid) if m["id"] == mid), None)
    entry = {"id": rep.get("taskId") or int(rep["beginTime"]), "kind": "clean",
             "type": "limpieza", "source": "nube",
             "date": dt.strftime("%d/%m/%Y"), "time_hm": dt.strftime("%H:%M"),
             "day": days[dt.weekday()], "rooms": [], "room_ids": [],
             "area": area, "duration": dur, "map_id": mid, "map_name": map_name}
    return history.add(entry)


# Puente MQTT opcional para Home Assistant (montado sobre el mismo robot). Solo se
# activa si MQTT_HOST está definido; si no, todos sus métodos son no-ops.
mqtt = MqttBridge(robot, schedules, env, _map_head_id, _rooms_meta, persist=_save_prefs)
mqtt.map_image_live = _ui_prefs["map_image_live"]     # mapa en vivo como imagen: OFF por defecto
mqtt.map_image_live_s = _ui_prefs["map_image_interval"]  # intervalo del mapa en vivo, 5-30 s
mqtt.view_provider = lambda: view_settings            # la imagen sale con la misma vista que la UI
mqtt.battery_provider = battery_health.summary
mqtt.sensors_provider = sensor_care.summary
mqtt.sensors_reset = sensor_care.reset
mqtt.lang_provider = lambda: _ui_prefs["lang"]        # idioma de las entidades/opciones en HA
mqtt.prefs.update(_loaded_clean_prefs)                # restaura fan/water/mop/mode/twice/turbo
                                                       # guardados (si no hay nada guardado, se
                                                       # quedan los DEFAULT_* / "Auto" de siempre)


def _state_dict():
    """robot.state + la sombra de "próxima limpieza" (mqtt.prefs), para que la web pueda
    pintar el Modo/Succión/Agua/Mopa realmente activos en vez de asumir los de fábrica."""
    d = robot.state.to_dict()
    d["prefs"] = {k: mqtt.prefs.get(k) for k in _CLEAN_PREF_KEYS}
    d["firstrun_notice"] = _first_run["notice"]
    return d
# mqtt.ha_notify_provider se asigna más abajo, junto a _on_mqtt_connectivity_change (necesita
# _supervisor_post, definida más adelante en este archivo).


def _send_zone_group(group: str):
    """Reenvía al robot la lista COMPLETA del grupo (set_virwall o set_area)."""
    return robot.command(zones.build_command(group, _map_head_id()))


def _resend_zones_and_prefs():
    """Reenvía al robot las zonas (prohibida/sin fregona/limpieza) y la potencia/agua/mopa/modo
    actuales justo antes de arrancar una limpieza. Workaround opcional (resend_before_clean, OFF
    por defecto): un arranque "en frío" del robot a veces parece ignorar zonas y ajustes ya
    guardados hasta que se reenvían de nuevo -- posible fallo de firmware reportado por un
    usuario, no confirmado por el fabricante."""
    if not _ui_prefs.get("resend_before_clean"):
        return
    try:
        _send_zone_group("restricted")   # no-go + no-mopa
        _send_zone_group("cleaning")     # zonas de limpieza (una/dos veces)
        p = mqtt.prefs
        if p.get("fan") in cmd.FAN:
            robot.command(cmd.fan(p["fan"]))
        if p.get("water") in cmd.WATER:
            robot.command(cmd.water(p["water"]))
        if p.get("mop") in cmd.MOP:
            robot.command(cmd.mop(p["mop"]))
        if p.get("mode") in cmd.CLEAN_MODES:
            robot.command(cmd.select_mode(p["mode"]))
        robot.command(cmd.twice(bool(p.get("twice"))))
        robot.command(cmd.carpet_turbo(bool(p.get("turbo_carpet"))))
    except Exception as e:
        print(f"[resend_before_clean] fallo al reenviar zonas/ajustes: {e}")


mqtt.pre_clean_resend = _resend_zones_and_prefs        # reenvío opcional de zonas/ajustes (resend_before_clean)


# ------- acción de la interfaz -> objeto `control` del robot -------
def build(action: str, p: dict):
    if action == "start":        return cmd.start()
    if action == "pause":        return cmd.pause()
    if action == "resume":       return cmd.resume()
    if action == "home":         return cmd.home()
    if action == "cancel_home":  return cmd.cancel_home()
    if action == "locate":       return cmd.locate()
    if action == "direct":       return cmd.direct(p["direction"], p.get("angle", 0))
    if action == "clean_rooms":  return cmd.clean_rooms(p["rooms"], p.get("twice", False))
    if action == "clean_all":    return cmd.start()
    if action == "mode":         return cmd.select_mode(p["value"])
    if action == "fan":          return cmd.fan(p["value"])
    if action == "water":        return cmd.water(p["value"])
    if action == "mop":          return cmd.mop(p["value"])
    if action == "twice":        return cmd.twice(p["value"])
    if action == "carpet_turbo": return cmd.carpet_turbo(p["value"])
    if action == "base_type":    return cmd.base_type(p["value"])
    if action == "dust":         return cmd.dust_action()
    if action == "dust_freq":    return cmd.dust_freq(p["value"])
    if action == "voice":        return cmd.set_voice(p["on"], p["volume"])
    if action == "ota":          return cmd.set_upgrade(p["value"])
    if action == "quiet":        return cmd.set_quiet(p["is_open"], p["begin"], p["end"])
    # mapa nuevo pendiente (noticeSaveMap): guardar como mapa aparte o descartar. Ambas gen. (#17)
    if action == "pending_map":
        robot.state.pending_map = False
        return cmd.save_map(is_save=bool(p["save"]))
    # solo gen. legacy (3xxx/4xxx), como en Congatudo: ir a un punto, reiniciar el mapa y
    # mapa persistente
    if action in ("goto", "reset_map", "persistent_map") and not LEGACY:
        raise ValueError(f"'{action}' solo está disponible en los Conga 3xxx/4xxx (backend legacy)")
    if action == "goto":         return {"control": "legacy_goto", "x": float(p["x"]), "y": float(p["y"])}
    if action == "reset_map":    return {"control": "legacy_reset_map"}
    if action == "persistent_map": return {"control": "legacy_persistent_map", "value": bool(p["value"])}
    raise ValueError(f"acción desconocida: {action}")


def _optimistic_state(action: str, p: dict):
    """Refleja en el estado local los ajustes que el robot NO reenvía en report_data,
    para que la interfaz no revierta el control al valor anterior (voz/OTA/no molestar)."""
    s = robot.state
    if action == "voice":
        vol = p.get("volume")
        s.voice = {"voiceMode": 1 if p.get("on") else 0,
                   "volume": int(vol if vol is not None else (s.voice or {}).get("volume", 10))}
    elif action == "ota":
        s.auto_upgrade = 1 if p.get("value") else 0
        robot.ota_enforce = s.auto_upgrade      # respeta la elección del usuario en reconexiones
        _save_prefs()
    elif action == "dust_freq":
        s.collect_freq = int(p.get("value"))
        _save_prefs()                                # persiste para que no se pierda al actualizar
    elif action == "base_type":
        s.base_type = p.get("value")
        _save_prefs()
    elif action == "quiet":
        s.quiet = {"is_open": 1 if p.get("is_open") else 0,
                   "begin_time": int(p.get("begin", 1320)), "end_time": int(p.get("end", 420))}


async def broadcast():
    msg = json.dumps({"type": "state", "state": _state_dict()})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def broadcast_map():
    # emite si hay mapa real o si el robot se ha quedado sin mapa (no en el arranque sin datos)
    if not robot.map and not getattr(robot, "map_empty", False):
        return
    _remember_rooms()                          # cachea los nombres de habitación de este mapa
    mqtt.publish_map(force=True)               # geometría del mapa por MQTT (cambió el mapa)
    mqtt.publish_map_image()                   # y como imagen (solo si cambió de verdad)
    msg = json.dumps({"type": "map", "map": _view_map()})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def broadcast_pose():
    pose = getattr(robot, "pose", None)
    if not pose:
        return
    mqtt.publish_pose()                       # expone x/y/ángulo por MQTT (floorplans externos)
    mqtt.publish_map()                         # geometría + traza por MQTT (con throttle de 10 s)
    mqtt.publish_map_image()                   # imagen en vivo si está activada (map_image_interval)
    msg = json.dumps({"type": "pose", "pose": pose,
                      "trail": list(getattr(robot, "trail", None) or [])})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


def _zones_payload():
    return zones.for_map(_active_map())   # solo las zonas del mapa activo


async def broadcast_zones():
    msg = json.dumps({"type": "zones", "zones": _zones_payload()})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def broadcast_schedules():
    msg = json.dumps({"type": "schedules", "schedules": schedules.for_map(_active_map())})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def broadcast_view():
    msg = json.dumps({"type": "view", "view": view_settings})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


def _order_to_local(o: dict) -> dict:
    """Copia del horario del robot con la hora/días pasados de UTC a local (para mostrar)."""
    dt, wd = cmd.robot_to_local(int(o.get("day_time", 0) or 0),
                                int(o.get("weekday", 0) or 0))
    oo = dict(o)
    oo["day_time"] = dt
    oo["weekday"] = wd
    return oo


def _robot_orders_payload():
    """Horarios que el robot tiene DEL MAPA ACTIVO. El robot devuelve los de todos los
    mapas (cada uno con su mapid); aquí se muestran solo los del mapa activo, con la hora
    ya convertida a local (el robot la guarda en UTC)."""
    active = _active_map()
    orders = getattr(robot, "orders", []) or []
    if active is not None:
        orders = [o for o in orders if o.get("mapid") == active]
    return [_order_to_local(o) for o in orders]


async def broadcast_orders():
    msg = json.dumps({"type": "orders", "orders": _robot_orders_payload()})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def broadcast_history():
    msg = json.dumps({"type": "history", "history": history.list()})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


def _maps_payload() -> dict:
    aid = getattr(robot.state, "map_head_id", None)
    # si el robot tiene un mapa activo que CA no conoce (y no está borrado), lo re-adopta
    # para que lista y vista no se descuadren del robot.
    if aid is not None and not any(m["id"] == aid for m in house_maps.maps):
        house_maps.record_active(aid, getattr(robot.state, "map_name", None))
    return {"maps": house_maps.as_list(aid), "active": aid}


def _activate_local(mid):
    """Refleja YA en Clean Assistant el mapa `mid` como activo y pide su mapa COMPLETO
    (con zonas de field 9). El robot confirma el cambio después con su report + mapa."""
    robot.state.map_head_id = mid
    m = next((x for x in house_maps.maps if x["id"] == mid), None)
    if m:
        robot.state.map_name = m.get("alias") or m.get("name")
    robot.orders = []                        # el nuevo mapa tiene sus propios horarios
    try:
        robot._diag["orders"] = 0            # forzar re-consulta de getOrder6090 al docked
    except Exception:
        pass

    async def _fetch_full_map():
        await asyncio.sleep(1.5)             # deja que el robot cargue el nuevo mapa
        try:
            uid = robot.cfg.userid
            robot.command(cmd.lock_device(uid))
            robot.command(cmd.get_map())
            robot.command(cmd.get_map_all(mid))
        except Exception:
            pass
    asyncio.create_task(_fetch_full_map())


async def broadcast_maps():
    msg = json.dumps({"type": "maps", **_maps_payload()})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def broadcast_link():
    msg = json.dumps({"type": "link", "mode": getattr(robot, "link", "local")})
    for ws in list(clients):
        try:
            await ws.send_text(msg)
        except Exception:
            clients.discard(ws)


async def _loop():
    while True:
        await asyncio.sleep(2)
        robot.tick()
        await broadcast()
        mqtt.publish_state()
        if sensor_care.update(robot.state):   # horas de trabajo para el aviso de sensores
            mqtt.publish_sensors()
        if CA_SCHEDULES:
            await _run_due_schedules_legacy()


async def _run_due_schedules_legacy():
    """Gen. legacy: CA lanza los horarios a su hora. El robot liga cada horario a un 'plan' de
    habitaciones compartido, que no encaja con los horarios por habitación de CA; así se usa la
    misma limpieza por habitaciones que 'Ejecutar ahora' (validada contra el robot real)."""
    s = robot.state
    if not s.online or s.state in ("cleaning", "paused", "returning", "mapping"):
        return
    now = datetime.datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    wd_bit = {0: 2, 1: 4, 2: 8, 3: 16, 4: 32, 5: 64, 6: 1}[now.weekday()]   # mismos bits que el robot
    mins = now.hour * 60 + now.minute
    for p in schedules.for_map(_active_map()):
        if not p.get("enable", True) or _legacy_sched["fired"].get(p.get("id")) == stamp:
            continue
        try:
            due = cmd._daytime(p.get("time", "")) == mins and cmd._weekday(p.get("days") or []) & wd_bit
        except (ValueError, AttributeError):
            continue
        controls = run_controls(p) if due else []
        if not controls:
            continue
        _legacy_sched["fired"][p.get("id")] = stamp
        _legacy_sched["last"] = {"ts": time.time(), "name": p.get("name") or "Horario"}
        print(f"[horarios] lanzo '{p.get('name')}' (lo ejecuta Clean Assistant, no el robot)")
        _resend_zones_and_prefs()
        for i, c in enumerate(controls):
            robot.command(c)
            if i < len(controls) - 1:
                await asyncio.sleep(0.3)      # potencia/agua antes de limpiar (como schedule_run)
        return                                # uno por minuto: el robot ya está ocupado


# ------- auto-provisión LOCAL de la identidad del robot (sin nube ni datos guardados) -------
# El robot revela su identidad en sus propias peticiones (OTA/historial), que el cloud_stub ya
# recibe: DID (cabecera `id:`/JWT), SN y project_type (cuerpo OTA), factory_id (JWT). La MAC se
# saca de la tabla ARP y el userid se acuña del DID (no es un dato del robot: en local CA es la
# "nube" y le asigna el emparejamiento en el BIND_LIST del login). Así una instalación nueva se
# configura sola con solo redirigir los DNS del robot a Clean Assistant. Ver [[cloud_stub]].
_auto_ident: dict = {}


def _mac_for_ip(ip: str):
    """MAC de una IP de la LAN a partir de la tabla ARP (el robot no manda su MAC). Portable:
    /proc/net/arp en el add-on (Linux) y `arp -a` como reserva (Windows/otros)."""
    if not ip:
        return None
    try:
        with open("/proc/net/arp", encoding="utf-8") as f:
            for line in f.readlines()[1:]:
                c = line.split()
                if len(c) >= 4 and c[0] == ip and c[3] != "00:00:00:00:00:00":
                    return c[3].lower()
    except Exception:
        pass
    try:
        import subprocess
        import re
        out = subprocess.run(["arp", "-a", ip], capture_output=True, text=True, timeout=4).stdout
        m = re.search(r"(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", out or "")
        if m:
            return m.group(0).replace("-", ":").lower()
    except Exception:
        pass
    return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()

    # push inmediato: cuando el robot cambia, retransmitimos a la web Y a Home Assistant.
    def on_update():
        asyncio.run_coroutine_threadsafe(broadcast(), loop)
        mqtt.publish_state()
        mqtt.publish_map_image()              # al acabar de limpiar vuelve a la imagen base
        if battery_health.update(robot.state):  # salud de batería: nueva limpieza/carga registrada
            mqtt.publish_battery()
        _apply_first_run_defaults()           # instalación nueva: OTA off + vaciado tras limpieza
        _ended = _track_session()             # limpieza terminada
        _fault = _track_faults()              # aviso/error nuevo
        if _ended or _fault:
            asyncio.run_coroutine_threadsafe(broadcast_history(), loop)
        # mapeo nuevo: cuando el robot sale a mapear y luego vuelve a la base, guardar el mapa
        if _new_map["pending"]:
            s = getattr(robot.state, "state", None)
            # Guardar SOLO cuando el robot está de verdad en la base (docked/charging), NUNCA con
            # "idle": cada modelo reporta un workMode distinto al volver tras mapear y, si no está
            # reconocido, cae en "idle"; enviar setSaveMap antes de acoplar hace que el robot lo
            # ignore y se pierda el mapa. Keyear en "docked" lo arregla para cualquier modelo
            # (issues #9/#10: 6090 workMode=47, 3890, …).
            if s in ("docked", "charging"):
                if _new_map["moved"]:
                    _new_map["pending"] = False
                    _new_map["moved"] = False
                    try:
                        robot.command(cmd.save_map())     # setSaveMap: conserva el mapa recién creado
                        robot.state.pending_map = False   # responde también a su noticeSaveMap
                        print("[mapa] mapeo completado -> setSaveMap (guardar mapa nuevo)")
                        # espera el id del mapa nuevo para ponerle el nombre que eligió el usuario
                        _new_map["awaiting"] = True
                    except Exception:
                        pass
            elif s not in ("idle", None):             # mapeando/volviendo: el robot está fuera
                _new_map["moved"] = True

    def on_map():
        if getattr(robot, "map_empty", False):     # el robot se ha quedado sin mapa
            try:
                os.remove(MAP_CACHE)               # no recuperar el mapa viejo al reiniciar
            except OSError:
                pass
        else:
            _save_map()            # persiste el último mapa para verlo tras reiniciar
        asyncio.run_coroutine_threadsafe(broadcast_map(), loop)
        # adopta las zonas creadas en la app de Cecotec (campo 9 del mapa) que no tengamos
        if getattr(robot, "map", None):
            asyncio.run_coroutine_threadsafe(_reconcile_robot_zones(), loop)
        # recuerda el mapa ACTIVO (id fiable = map_head_id). El nombre se toma del campo 17
        # SOLO si su id coincide con el activo (campo 17/5 sueltos no son fiables tras cambiar).
        _m = getattr(robot, "map", None) or {}
        _aid = getattr(robot.state, "map_head_id", None)
        _house = _m.get("house") or {}
        _match = next((mm for mm in _house.get("maps", []) if mm.get("id") == _aid), None)
        if _match:                 # campo 17 coherente con el mapa activo -> nombre y casa fiables
            _chg = house_maps.record_active(_aid, _match.get("name"), _house.get("name") or "")
        else:                      # dato de casa no fiable: registra solo id/nombre (campo 5)
            _chg = house_maps.record_active(_aid, _m.get("name"))
        # mapa recién creado: cuando aparece un id NUEVO (no existía al crear), ponle el
        # nombre que eligió el usuario (el nombre que reporta el robot no es fiable).
        if _new_map.get("awaiting") and _aid and _aid not in _new_map.get("known", []):
            house_maps.rename(_aid, _new_map.get("name") or "")
            if _new_map.get("house"):
                _mm = next((x for x in house_maps.maps if x["id"] == _aid), None)
                if _mm:
                    _mm["house"] = _new_map["house"]; house_maps._save()
            _new_map["awaiting"] = False
            _chg = True
        # cachea las habitaciones del mapa activo (para el backup y para restaurarlas si el
        # robot las pierde): id, nombre, tipo de estancia y tipo de suelo.
        if _aid and _m.get("rooms"):
            _rooms = [{"id": r["id"], "name": r.get("name"), "type": r.get("type"),
                       "material": r.get("material")}
                      for r in _m["rooms"] if r.get("named", True) and r.get("id") is not None]
            if _rooms and house_maps.set_rooms(_aid, _rooms):
                _chg = True
        # reenvía SOLO si cambió el mapa activo o la lista (evita parpadeo del "Activo")
        _active_changed = (_aid != _last_active_id[0])
        if _active_changed or _chg:
            _last_active_id[0] = _aid
            asyncio.run_coroutine_threadsafe(broadcast_maps(), loop)
            asyncio.run_coroutine_threadsafe(broadcast_schedules(), loop)   # horarios del nuevo mapa
        if _active_changed:   # al cambiar de mapa activo, refrescar TAMBIÉN zonas y horarios del
            # robot (si no, al crear/activar un mapa se seguían viendo las zonas del anterior).
            asyncio.run_coroutine_threadsafe(broadcast_zones(), loop)
            asyncio.run_coroutine_threadsafe(broadcast_orders(), loop)
        # el mapa trae las habitaciones -> refresca botones HA, pero solo si cambian (el robot manda
        # el mapa cada pocos segundos y se republicaba todo el descubrimiento cada 10 s, #30)
        _sig = (_aid, tuple(sorted((str(r.get("id")), r.get("name") or "")
                                   for r in (getattr(robot, "map", None) or {}).get("rooms") or []
                                   if r.get("named", True))))   # sin los segmentos temporales (#30)
        if _sig != _last_disc_sig[0]:
            _last_disc_sig[0] = _sig
            mqtt.publish_discovery()

    # muestra el mapa guardado de la vez anterior aunque el robot aún no haya enviado uno
    if MODE == "real" and getattr(robot, "map", None) is None:
        cached = _load_map()
        if cached:
            robot.map = dict(cached, _cached=True)
    def on_provision():
        # primer arranque: captura la identidad del robot de la nube y pasa a local
        save_identity(robot.captured)
        robot.cfg.apply_identity(robot.captured)
        print(f"[provision] identidad guardada {robot.captured}; cambiando a modo local")
        robot.set_link("local")
        _save_link("local")
        asyncio.run_coroutine_threadsafe(broadcast_link(), loop)

    def _auto_provision(ident: dict, ip: str):
        """Auto-provisión LOCAL (sin nube): acumula la identidad que el robot revela en sus
        peticiones (via cloud_stub) y, cuando tiene los esenciales (DID + SN), completa MAC
        (ARP) + factory_id (por defecto 1003) + userid (acuñado del DID) y configura CA. Solo
        si aún no hay identidad; no toca instalaciones ya configuradas."""
        if MODE != "real" or LEGACY or LOCAL_API or robot.cfg.configured:
            return
        for k in ("did", "sn", "project_type", "factory_id"):
            if ident.get(k) and not _auto_ident.get(k):
                _auto_ident[k] = ident[k]
        if not _auto_ident.get("did") or not _auto_ident.get("sn"):
            return                              # faltan esenciales; se completa en otra petición
        if ip and not _auto_ident.get("mac"):
            mac = _mac_for_ip(ip)
            if mac:
                _auto_ident["mac"] = mac
        _auto_ident.setdefault("factory_id", "1003")            # estándar Cecotec
        _auto_ident.setdefault("userid", int(_auto_ident["did"]))  # el robot no lo manda: se acuña
        save_identity(_auto_ident)
        robot.cfg.apply_identity(_auto_ident)
        print("[provision-local] identidad aprendida del propio robot (sin nube); paso a local")
        robot.set_link("local")
        _save_link("local")
        asyncio.run_coroutine_threadsafe(broadcast_link(), loop)
        try:
            robot.reconnect()      # re-login con la identidad ya provisionada
        except Exception:
            pass

    # sin identidad configurada -> auto-provisión. Vía preferente: LOCAL, aprendiendo la
    # identidad del propio robot de sus peticiones OTA (_auto_provision, sin nube). Arrancamos
    # en cloud como RESERVA (si solo se redirige tcp-cecotec, se captura del relay); en cuanto
    # llega la OTA al cloud_stub, _auto_provision configura CA y cambia a local por su cuenta.
    # (la gen. legacy no necesita provisión: el robot manda su identidad al registrarse)
    if MODE == "real" and not LEGACY and not LOCAL_API and not robot.cfg.configured:
        robot.link = "cloud"
        print("[provision] primer arranque: aprendo la identidad del robot "
              "(local por OTA; cloud como reserva)")
    else:
        saved_link = _load_link()      # respeta el último modo elegido (local/cloud)
        if saved_link:
            robot.link = saved_link

    robot.on_update = on_update
    robot.on_map = on_map
    robot.on_pose = lambda: asyncio.run_coroutine_threadsafe(broadcast_pose(), loop)
    def on_orders():
        asyncio.run_coroutine_threadsafe(broadcast_orders(), loop)
        # sincroniza CA <-> robot (importa los del robot que falten, sube los de CA que falten).
        # Legacy: los del robot solo se MUESTRAN; los ejecuta el propio robot y, si se importaran,
        # Clean Assistant los lanzaría también (_run_due_schedules_legacy) -> doble limpieza.
        if not CA_SCHEDULES and _reconcile_schedules():
            asyncio.run_coroutine_threadsafe(broadcast_schedules(), loop)
    robot.on_orders = on_orders
    robot.on_provision = on_provision
    try:
        robot.start()
    except Exception as e:
        print(f"[robot] no se pudo arrancar el servidor ({MODE}): {e}")
    # cloud LOCAL: suplanta OTA (para que el robot no dependa de la nube ni actualice firmware)
    # y acepta las subidas de informes de limpieza, que ingerimos en el historial. Requiere
    # redirigir por DNS los dominios de Cecotec a este servidor (ver cloud_stub.py).
    # Solo gen. nueva: la legacy no usa estos servicios TLS (su OTA es HTTP en otros puertos).
    if MODE == "real" and not LEGACY and not LOCAL_API:
        def _on_report(rep):
            if _ingest_report(rep):
                asyncio.run_coroutine_threadsafe(broadcast_history(), loop)
        try:
            LocalCloud(robot.cfg.cert_path, robot.cfg.key_path,
                       on_report=_on_report, on_identity=_auto_provision, logger=print).start()
        except Exception as e:
            print(f"[cloud-local] no se pudo arrancar: {e}")
    mqtt.start()
    print(f"[Clean Assistant] modo={MODE} backend={BACKEND_NAME}")
    task = asyncio.create_task(_loop())
    yield
    task.cancel()
    mqtt.stop()


app = FastAPI(title="Clean Assistant", version="0.38.1", lifespan=lifespan)


@app.get("/api/state")
def get_state():
    return _state_dict()


@app.get("/api/info")
def get_info():
    """Datos para la cabecera/pie de la app: versión real y modelo real del robot (según su
    project_type) — así no quedan hardcodeados en index.html (issue #1, @teosoft0)."""
    try:
        _, model = mqtt._model_names()
    except Exception:
        model = "Conga"
    return {"version": app.version, "model": model,
            "mode": getattr(robot, "link", "local"),
            "backend": BACKEND_NAME,   # la interfaz oculta lo que no aplica
            "map_image_live": mqtt.map_image_live,
            "map_image_interval": mqtt.map_image_live_s,
            "resend_before_clean": _ui_prefs["resend_before_clean"],
            "lang": _ui_prefs["lang"]}


def _supervisor_get(path: str):
    """GET a la API del Supervisor de Home Assistant (solo si corremos como add-on).
    Devuelve el campo `data` o None. Necesita hassio_api: true en config.yaml."""
    import urllib.request
    tok = os.environ.get("SUPERVISOR_TOKEN")
    if not tok:
        return None
    try:
        req = urllib.request.Request("http://supervisor" + path,
                                     headers={"Authorization": "Bearer " + tok})
        with urllib.request.urlopen(req, timeout=4) as r:
            return json.load(r).get("data")
    except Exception:
        return None


def _supervisor_post(path: str, payload: dict) -> bool:
    """POST a la API del Supervisor de Home Assistant. A diferencia de _supervisor_get(), esto
    se usa para llamar a servicios de Home Assistant CORE (p. ej. persistent_notification.*) a
    través del proxy del Supervisor en /core/api/..., lo que requiere `homeassistant_api: true`
    en config.yaml además de `hassio_api: true` (ver MQTT_NOTIF_ID más abajo). Devuelve True si
    la llamada se aceptó (2xx); nunca lanza excepción -- un fallo aquí (p. ej. el permiso no
    concedido todavía porque el usuario no ha reinstalado el add-on tras el cambio) no debe
    tirar abajo el resto de la app."""
    import urllib.request
    tok = os.environ.get("SUPERVISOR_TOKEN")
    if not tok:
        return False
    try:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request("http://supervisor" + path, data=data, method="POST",
                                     headers={"Authorization": "Bearer " + tok,
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=4) as r:
            return 200 <= r.status < 300
    except Exception as e:
        print(f"[HA notify] error llamando a {path}: {e}")
        return False


MQTT_NOTIF_ID = "clean_assistant_mqtt_offline"


def _on_mqtt_connectivity_change(connected: bool):
    """Avisa DIRECTAMENTE en Home Assistant (persistent_notification) cuando la propia conexión
    MQTT de Clean Assistant con el broker se cae o se restablece -- ver
    MqttBridge.ha_notify_provider. Pensado para sustituir a un automatismo de HA que observe la
    entidad de disponibilidad: esta llamada es inmediata (sin esperar al próximo ciclo de
    comprobación de HA) y no depende de que ningún automatismo esté bien configurado."""
    lang = _ui_prefs.get("lang", "es")
    if connected:
        _supervisor_post("/core/api/services/persistent_notification/dismiss",
                          {"notification_id": MQTT_NOTIF_ID})
    else:
        _supervisor_post("/core/api/services/persistent_notification/create", {
            "notification_id": MQTT_NOTIF_ID,
            "title": t(lang, "Clean Assistant: conexión MQTT perdida"),
            "message": t(lang, "Clean Assistant ha perdido la conexión con el broker MQTT. "
                                "Las entidades del robot pueden quedar sin actualizar hasta "
                                "que se restablezca.")})


mqtt.ha_notify_provider = _on_mqtt_connectivity_change  # avisa a HA si la app pierde su propia conexión MQTT


def _host_lan_ip() -> str | None:
    """En el add-on de HA, la IP LAN del HOST (a la que el robot debe llegar vía DNS), no la
    del contenedor Docker (172.30.x.x). Se obtiene del Supervisor; si no, se ignora."""
    data = _supervisor_get("/network/info")
    if not data:
        return None
    best = None
    for itf in data.get("interfaces", []) or []:
        ip4 = (itf.get("ipv4") or {})
        for addr in (ip4.get("address") or []):
            ip = str(addr).split("/")[0]
            if ip.startswith(("172.30.", "127.")):      # docker/loopback: descartar
                continue
            if itf.get("primary"):
                return ip
            best = best or ip
    return best


def _server_ip() -> str | None:
    """IP a la que el robot debe llegar vía DNS. En el add-on de HA = IP del host (Supervisor);
    si no, la IP LAN de la interfaz de salida de esta máquina."""
    hip = _host_lan_ip()
    if hip:
        return hip
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))       # no envía nada; solo elige la interfaz de salida
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


@app.get("/api/setup")
def get_setup():
    """Datos para el asistente de primer arranque: IP a la que redirigir el DNS del robot,
    el hostname a reescribir, si el robot ya conecta, y si es primer arranque (sin mapas)."""
    if LOCAL_API:
        # sin DNS que redirigir: Clean Assistant llama al robot por su IP
        host, dns_hosts = getattr(robot, "host", ""), []
    elif LEGACY:
        # gen. 3xxx/4xxx: un único host para cmd/map/hora (4010/4030/4050). El resto son los que
        # redirige Congatudo para cortar del todo con la nube (OTA, descargas, logs).
        host = "cecotec.das.3irobotix.net"
        dns_hosts = [{"host": host, "role": "control"}]
        dns_hosts += [{"host": h, "role": "ota"} for h in (
            "cecotec.ota.3irobotix.net", "cecotec-upgrade.3irobotix.net", "eu.ota.3irobotics.net",
            "cecotec.download.3irobotix.net", "cecotec-download.3irobotix.net")]
        dns_hosts += [{"host": h, "role": "nube"} for h in (
            "cecotec-das.3irobotix.net", "eu.das.3irobotics.net", "cecotec.log.3irobotix.net",
            "cecotec-log.3irobotix.net", "eu.log.3irobotics.net")]
    else:
        host = getattr(getattr(robot, "cfg", None), "cloud_host", "tcp-cecotec.3irobotix.net")
        # con solo el de CONTROL, Clean Assistant ya manda al robot; los de OTA e HISTORIAL lo
        # hacen 100% local (funciona aunque Cecotec apague sus servidores). das/log NO hacen falta.
        dns_hosts = [
            {"host": host, "role": "control"},
            {"host": "cecotec-ota.3irobotix.net", "role": "ota"},
            {"host": "eu-ota.3irobotix.net", "role": "ota"},
            {"host": "web-eu.3irobotix.net", "role": "historial"},
            {"host": "web-cecotec.3irobotix.net", "role": "historial"},
        ]
    return {"server_ip": _server_ip(), "dns_host": host, "dns_hosts": dns_hosts,
            "robot_online": bool(getattr(robot.state, "online", False)),
            "first_run": not house_maps.maps,
            "mode": getattr(robot, "link", "local")}


@app.get("/api/map")
def get_map():
    return _view_map()


@app.post("/api/command")
async def post_command(payload: dict):
    action = payload.get("action")
    try:
        control = build(action, payload)
    except (KeyError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    if action in ("start", "clean_rooms", "clean_all"):
        _resend_zones_and_prefs()
    result = robot.command(control)
    if action in ("start", "clean_rooms", "clean_all"):   # limpieza lanzada desde CA -> "manual"
        _clean_trigger["ts"] = time.time()
        _clean_trigger["rooms"] = payload.get("rooms", [])
    _optimistic_state(action, payload)
    mqtt.note_web_command(action, payload)
    await broadcast()
    return {"ok": True, "sent": control, "result": result}


@app.get("/api/history")
def get_history():
    from conga_core.state import _warn_message
    # avisos guardados antes de que su código estuviera en el diccionario (p. ej. 560 antes de
    # v0.31.0) se quedaron sin texto: se rellena al servirlos
    return {"history": [dict(h, message=_warn_message(h.get("code")))
                        if h.get("kind") == "fault" and not h.get("message") else h
                        for h in history.list()]}


@app.post("/api/history/clear")
async def clear_history():
    history.clear()
    await broadcast_history()
    return {"ok": True, "history": []}


@app.get("/api/link")
def get_link():
    return {"mode": getattr(robot, "link", "local")}


@app.post("/api/link/set")
async def set_link(payload: dict):
    mode = "cloud" if str(payload.get("mode")).lower() == "cloud" else "local"
    robot.set_link(mode)
    _save_link(mode)
    await broadcast_link()
    return {"ok": True, "mode": mode}


@app.get("/api/view")
def get_view():
    return view_settings


@app.post("/api/view/set")
async def set_view(payload: dict):
    if "rot" in payload:
        view_settings["rot"] = int(payload["rot"]) % 4
    if "flip" in payload:
        view_settings["flip"] = 1 if payload["flip"] else 0
    _save_view()
    await broadcast_view()
    mqtt.publish_map_image()                  # la imagen del mapa sigue la vista de la interfaz
    return {"ok": True, "view": view_settings}


@app.get("/api/battery")
def get_battery():
    """Salud de la batería: ciclos, consumo por m²/min, velocidad de carga y salud estimada."""
    return battery_health.summary()


@app.get("/api/sensors")
def get_sensors():
    """Aviso de limpieza de sensores: horas de trabajo desde el último 'Hecho' (límite 35 h)."""
    return sensor_care.summary()


@app.post("/api/sensors/reset")
def reset_sensors():
    sensor_care.reset()
    mqtt.publish_sensors()
    return {"ok": True, **sensor_care.summary()}


@app.post("/api/prefs/map_image_live")
async def set_map_image_live(payload: dict):
    """Mapa en vivo como imagen por MQTT (robot + recorrido, como mucho cada map_image_interval
    segundos mientras limpia -- ver set_map_image_interval). OFF por defecto: el mapa base (sin
    robot) se publica siempre, solo cuando cambia."""
    _ui_prefs["map_image_live"] = mqtt.map_image_live = bool(payload.get("value"))
    _save_prefs()
    mqtt.publish_map_image(force=True)
    return {"ok": True, "map_image_live": mqtt.map_image_live}


@app.post("/api/prefs/map_image_interval")
async def set_map_image_interval(payload: dict):
    """Intervalo mínimo (5-30 s) entre imágenes EN VIVO del mapa mientras limpia. El robot puede
    disparar un intento de actualización más a menudo (en cada pose que informa, ver
    broadcast_pose()); este valor solo acota cuán seguido se publica de verdad."""
    _ui_prefs["map_image_interval"] = mqtt.map_image_live_s = _clamp_map_interval(payload.get("value"))
    _save_prefs()
    return {"ok": True, "map_image_interval": mqtt.map_image_live_s}


@app.post("/api/firstrun/ack")
async def firstrun_ack():
    """El usuario ya ha visto el aviso de los ajustes cambiados en el primer arranque."""
    _mark_first_run_done(notice=False)
    return {"ok": True}


@app.post("/api/prefs/resend_before_clean")
async def set_resend_before_clean(payload: dict):
    """Workaround opcional: reenvía las zonas y la potencia/agua/mopa/modo actuales al robot justo
    antes de arrancar cualquier limpieza (botón de la app, HA, horario...). OFF por defecto --
    actívalo solo si el robot parece ignorar zonas/ajustes guardados en un arranque "en frío"."""
    _ui_prefs["resend_before_clean"] = bool(payload.get("value"))
    _save_prefs()
    return {"ok": True, "resend_before_clean": _ui_prefs["resend_before_clean"]}


@app.post("/api/prefs/lang")
async def set_lang(payload: dict):
    """Idioma de los nombres de entidad y opciones que el puente MQTT publica en Home
    Assistant (backend/i18n.py). Lo llama el selector de "idioma de entidades" de la Zona de
    peligro (entityLangSel) -- un ajuste aparte del selector de idioma de la propia interfaz
    web (langSel), que es puramente client-side y no pasa por aquí. Si MQTT está activo, se
    vuelve a publicar el descubrimiento al momento, sin esperar a la próxima reconexión."""
    lang = payload.get("value")
    if lang not in VALID_LANGS:
        return {"ok": False, "error": "idioma no soportado", "lang": _ui_prefs["lang"]}
    _ui_prefs["lang"] = lang
    _save_prefs()
    if mqtt.client:
        # no basta con publish_discovery(): HA no refresca el nombre de una entidad MQTT ya
        # registrada solo porque cambie el "name" del discovery -- hay que borrarla y
        # recrearla (ver MqttBridge.republish_with_rename).
        mqtt.republish_with_rename()
    return {"ok": True, "lang": _ui_prefs["lang"]}


@app.get("/api/zones")
def get_zones():
    return {"zones": _zones_payload()}


@app.post("/api/zones/add")
async def zone_add(payload: dict):
    try:
        z = zones.add(payload["kind"], payload["points"], payload.get("name", ""),
                      mapid=_active_map())          # la zona pertenece al mapa activo
    except (KeyError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    _send_zone_group(zones.group_of(z["kind"]))
    await broadcast_zones()
    return {"ok": True, "zone": z, "zones": _zones_payload()}


@app.post("/api/zones/delete")
async def zone_delete(payload: dict):
    zid = payload.get("id")
    z = next((x for x in zones.zones if x["id"] == int(zid)), None)
    zones.delete(zid)
    if z:
        _send_zone_group(zones.group_of(z["kind"]))
    await broadcast_zones()
    return {"ok": True, "zones": _zones_payload()}


@app.post("/api/zones/rename")
async def zone_rename(payload: dict):
    z = zones.rename(payload["id"], payload.get("name", ""))
    if z:
        _send_zone_group(zones.group_of(z["kind"]))   # el nombre viaja en el comando
    await broadcast_zones()
    return {"ok": True, "zones": _zones_payload()}


@app.post("/api/zones/update")
async def zone_update(payload: dict):
    """Mueve una zona: nuevos puntos (metros) -> reenvía el grupo al robot."""
    z = zones.update_points(payload["id"], payload.get("points") or [])
    if z:
        _send_zone_group(zones.group_of(z["kind"]))
    await broadcast_zones()
    return {"ok": True, "zones": _zones_payload()}


# ---- reconciliación: adopta las zonas del robot (mapa, campo 9) que no tengamos ya ----
def _zone_bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _zones_match(a_pts, b_pts, tol=0.25) -> bool:
    """Dos zonas (rectángulos) son la misma si su caja envolvente coincide (± tol m)."""
    if not a_pts or not b_pts:
        return False
    a, b = _zone_bbox(a_pts), _zone_bbox(b_pts)
    return all(abs(a[i] - b[i]) <= tol for i in range(4))


async def _reconcile_robot_zones():
    """Añade a la lista de Clean Assistant las zonas que hay en el robot (creadas en la
    app de Cecotec) y que aún no tenemos, sin duplicar las nuestras."""
    m = getattr(robot, "map", None) or {}
    changed = False
    for z in m.get("stored_zones", []):
        kind = z.get("kind")
        pts = z.get("points_m") or []
        if kind not in ("nogo", "nomop", "clean") or not pts:
            continue
        active = _active_map()
        # dedup contra TODOS los mapas (no solo el activo): al cambiar de mapa el robot puede
        # devolver un instante las paredes del mapa anterior (retardo); si dedujéramos solo
        # por el mapa activo, esas paredes se COPIARÍAN a otros mapas (se "liaban" las zonas).
        if any(zz.get("kind") == kind and _zones_match(pts, zz.get("points", []))
               for zz in zones.zones):
            continue                      # ya la tenemos (en cualquier mapa) -> no re-adoptar
        try:
            zones.add(kind, [(p[0], p[1]) for p in pts], z.get("name") or "", mapid=active)
            changed = True
        except Exception:
            pass
    if changed:
        await broadcast_zones()
    # tras (re)conectar el robot: re-enviar las zonas de CA al robot. Se hace DESPUÉS de
    # adoptar las del robot. Las paredes virtuales (nogo/nomop) el robot SÍ las devuelve
    # (campo 9): solo se re-envían si el robot las PERDIÓ (reinicio) y CA las tiene, así al
    # alternar entre servidores no se acumulan. Las zonas de limpieza (set_area) son
    # write-only (el robot no las devuelve) -> se re-envían siempre que CA tenga alguna.
    if getattr(robot, "reconnected", False):
        robot.reconnected = False
        active = _active_map()
        ca_restricted = any(z.get("mapid") == active and z.get("kind") in ("nogo", "nomop")
                            for z in zones.zones)
        ca_cleaning = any(z.get("mapid") == active and z.get("kind") == "clean"
                          for z in zones.zones)
        robot_restricted = any(z.get("kind") in ("nogo", "nomop")
                               for z in m.get("stored_zones", []))
        if ca_restricted and not robot_restricted:
            _send_zone_group("restricted")
            print("[zonas] paredes virtuales re-enviadas (el robot las había perdido)")
        if ca_cleaning:
            _send_zone_group("cleaning")


# ---- mapas de la casa: listar / cambiar / renombrar (Clean Assistant los va recordando) ----
@app.get("/api/maps")
def get_maps():
    return _maps_payload()


@app.get("/api/maps/history")
def get_map_history():
    """Local decoded-map copies, including maps no longer present on the robot."""
    return map_history.listing()


@app.get("/api/maps/history/{map_id}/{version}")
def get_map_version(map_id: int, version: str):
    snapshot = map_history.get(map_id, version)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Map version not found")
    return snapshot


@app.get("/api/maps/history/{map_id}/{version}/export")
def export_map_version(map_id: int, version: str):
    snapshot = get_map_version(map_id, version)
    return JSONResponse(snapshot, headers={
        "Content-Disposition": f'attachment; filename="map-{map_id}-{snapshot["version"]}.json"'
    })


@app.get("/api/maps/history/{map_id}/{version}/preview.png")
def preview_map_version(map_id: int, version: str):
    from conga_core.mapimage import render_png

    snapshot = get_map_version(map_id, version)
    if not valid_map(snapshot["map"]):
        raise HTTPException(status_code=422, detail="Invalid stored map")
    try:
        image, _ = render_png(snapshot["map"], view=view_settings, live=False)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise HTTPException(status_code=422, detail="Cannot render stored map") from exc
    return Response(image, media_type="image/png")


def _order_key(o):
    # se casa por NOMBRE (por mapa): la hora no entra en la clave para no re-importar/
    # re-empujar el mismo horario si su hora difiere entre robot (UTC) y plan (local).
    return (o.get("order_name") or "").strip().lower()


def _plan_key(p):
    return (p.get("name") or "").strip().lower()


def _reconcile_schedules() -> bool:
    """Descubre horarios nuevos entre Clean Assistant y el robot (mapa activo, que el robot
    aísla por mapa). Casa por NOMBRE: importa a CA los del robot que falten (p. ej. creados
    en la app) y sube al robot los de CA que falten. NO reescribe los que ya existen en
    ambos lados (para no pelear por la hora ni entrar en bucle). Devuelve True si CA cambió."""
    mid = _active_map()
    if mid is None:
        return False
    # SOLO los horarios del robot de este mapa (traen su mapid): evita contaminar al
    # cambiar de mapa si getOrder6090 llega con los del mapa anterior.
    orders = [o for o in (getattr(robot, "orders", []) or [])
              if int(o.get("mapid", 0) or 0) == mid]
    plans = schedules.for_map(mid)
    changed = False
    for p in plans:                    # antes se importaban como «Horario <orderid>» (#30)
        if p.get("orderid") and p.get("name") == f"Horario {p['orderid']}":
            hh, mm = (p.get("time") or "0:00").split(":")
            p["name"] = app_order_name(int(hh) * 60 + int(mm))
            schedules.upsert(p)
            changed = True
    okeys = {_order_key(o) for o in orders}
    pkeys = {_plan_key(p) for p in plans}
    # además del nombre, se casa por número de horario: los de la app oficial pueden llegar SIN
    # order_name y, si no, se importaban y volvían a subir en cada conexión, cambiando el agua y
    # perdiendo su zona (#14, @erepiso)
    oids = {o.get("orderid") for o in orders if o.get("orderid")}
    pids = {cmd._order_id(p) for p in plans}
    for o in orders:                                  # robot -> CA (importar los que falten)
        if _order_key(o) not in pkeys and o.get("orderid") not in pids:
            schedules.upsert(plan_from_order(o, mid))
            changed = True
    for p in plans:                                   # CA -> robot (subir los que falten)
        if _plan_key(p) not in okeys and cmd._order_id(p) not in oids:
            robot.command(schedules.order_command(p, mid, _rooms_meta()))
    return changed


@app.post("/api/maps/select")
async def maps_select(payload: dict):
    """Cambia el mapa activo (selectMapPlan). El robot aísla los horarios por mapa, así
    que al cargar el nuevo se re-consultan y se sincronizan (importar/subir).
    Nota: NO se intenta detectar automáticamente un 'mapa fantasma'. El robot no expone en
    local un id de mapa fiable por frame, y las heurísticas por contenido dan falsos
    positivos (mapas reales de tamaño/escaneo parecido), llegando a ofrecer borrar mapas
    buenos. Los mapas que ya no existan se quitan a mano con la ✕."""
    mid = int(payload["id"])
    robot.command(cmd.select_map(mid))
    _activate_local(mid)                     # refleja el cambio YA + re-pide el mapa completo
    # difunde YA lo que depende del mapa activo -> la interfaz cambia al instante
    await broadcast_maps()
    await broadcast_schedules()
    await broadcast_zones()
    await broadcast_orders()
    return {"ok": True, **_maps_payload()}


@app.post("/api/maps/rename")
async def maps_rename(payload: dict):
    """Renombra un mapa y/o su casa en Clean Assistant (etiquetas locales)."""
    if payload.get("name") is not None:
        house_maps.rename(payload["id"], payload.get("name", ""))
    if payload.get("house") is not None:
        house_maps.set_house(payload["id"], payload.get("house", ""))
    await broadcast_maps()
    return {"ok": True, **_maps_payload()}


def _robot_known_map_ids() -> set:
    """Todos los ids de mapa que conocemos del robot: los recordados por CA, los del
    campo 17 del último mapa, y el mapa activo."""
    ids = {m["id"] for m in house_maps.maps}
    rm = getattr(robot, "map", None) or {}
    for mm in ((rm.get("house") or {}).get("maps") or []):
        if mm.get("id"):
            ids.add(mm["id"])
    aid = getattr(robot.state, "map_head_id", None)
    if aid:
        ids.add(aid)
    return ids


@app.post("/api/maps/create")
async def maps_create(payload: dict):
    """Crea un mapa nuevo: fija nombres (casa+mapa) y arranca el mapeo. El robot
    recorrerá la casa para construirlo.
    Si `wipe` (o es el PRIMER mapa: CA no tiene ninguno), borra antes TODOS los mapas del
    robot para que quede solo el nuevo (evita acumular mapas duplicados)."""
    name = (payload.get("name") or "Mapa nuevo").strip()
    house = (payload.get("house") or name).strip()
    wipe = payload.get("wipe")
    if wipe is None:
        wipe = not house_maps.maps          # por defecto, solo al crear el primer mapa
    if ROBEYE:
        wipe = False                        # el mapa nuevo se añade; los del robot no se tocan
    if wipe:
        ids = _robot_known_map_ids()
        for mid in ids:
            try:
                robot.command(cmd.delete_map(mid))
            except Exception:
                pass
            house_maps.remove(mid)          # tombstone + quita de la lista de CA
            zones.remove_map(mid)
            schedules.remove_map(mid)
        if ids:
            robot.state.map_head_id = None
            robot.state.map_name = None
            robot.orders = []
            print(f"[mapa] limpieza previa: borrados {len(ids)} mapa(s) antes de mapear")
            await asyncio.sleep(1.0)         # deja que el robot procese los borrados

    robot.command(cmd.edit_map_info(house, name))
    robot.command(cmd.start_new_map())
    _new_map["pending"] = True       # al completar el mapeo (volver a base) -> setSaveMap
    _new_map["moved"] = False
    _new_map["awaiting"] = False
    _new_map["name"] = name          # nombre/casa elegidos: se aplican al mapa nuevo al guardarse
    _new_map["house"] = house
    _new_map["known"] = [m["id"] for m in house_maps.maps]   # ids EXISTENTES: el nuevo será otro
    if wipe:
        await broadcast_maps()
        await broadcast_zones()
        await broadcast_schedules()
        await broadcast_orders()
    return {"ok": True, "wiped": bool(wipe)}


@app.post("/api/maps/delete")
async def maps_delete(payload: dict):
    """Borra un mapa (selectMapPlan type=2) y, en Clean Assistant, sus zonas y horarios.
    - Si es el ACTIVO y hay otro mapa: cambia primero a ese otro (el robot NO auto-cambia al
      borrar el activo; se quedaría sin mapa), lo borra y activa el otro cargando sus datos.
    - Si es el ÚLTIMO mapa: se borra y el robot queda sin mapa (empezar de nuevo)."""
    mid = int(payload["id"])
    active = getattr(robot.state, "map_head_id", None)
    others = [m["id"] for m in house_maps.maps if m["id"] != mid]
    target = others[0] if others else None

    if mid == active and target is not None:
        robot.command(cmd.select_map(target))     # 1) cambiar a otro mapa ANTES de borrar
        switched = False
        for _ in range(30):                       # espera hasta ~15s a que el robot confirme
            await asyncio.sleep(0.5)
            if getattr(robot.state, "map_head_id", None) == target:
                switched = True
                break
        robot.command(cmd.delete_map(mid))        # 2) borrar el mapa (ya no activo)
        if not switched:                          # por si el robot quedó sin mapa: re-activa target
            await asyncio.sleep(1.0)
            robot.command(cmd.select_map(target))
        _activate_local(target)                   # 3) activa el otro mapa y carga sus datos
    else:
        robot.command(cmd.delete_map(mid))        # no activo, o el último (robot sin mapa)
        if mid == active:
            robot.state.map_head_id = None
            robot.state.map_name = None
            robot.orders = []

    # borra en Clean Assistant el mapa y SUS zonas y horarios
    house_maps.remove(mid)
    zones.remove_map(mid)
    schedules.remove_map(mid)

    await broadcast_maps()
    await broadcast_zones()
    await broadcast_schedules()
    await broadcast_orders()
    return {"ok": True, **_maps_payload()}


@app.post("/api/maps/wipe")
async def maps_wipe(payload: dict = None):
    """Borra TODOS los mapas del robot y de Clean Assistant (empezar de cero / limpiar
    fantasmas al cambiar de servidor). El robot queda sin mapa; luego se crea uno nuevo."""
    ids = _robot_known_map_ids()
    for mid in ids:
        try:
            robot.command(cmd.delete_map(mid))
        except Exception:
            pass
        house_maps.remove(mid)
        zones.remove_map(mid)
        schedules.remove_map(mid)
    robot.state.map_head_id = None
    robot.state.map_name = None
    robot.orders = []
    if ids:
        print(f"[mapa] borrado total: {len(ids)} mapa(s) del robot y de CA")
    await broadcast_maps()
    await broadcast_zones()
    await broadcast_schedules()
    await broadcast_orders()
    return {"ok": True, "wiped": len(ids)}


@app.post("/api/rooms/merge")
async def rooms_merge(payload: dict):
    """Une habitaciones (mergeRoom). El robot devolverá un mapa nuevo con el cambio."""
    ids = payload.get("rooms") or []
    if len(ids) < 2:
        return {"ok": False, "error": "elige 2 habitaciones"}
    robot.command(cmd.merge_rooms(_map_head_id(), ids))
    return {"ok": True}


@app.post("/api/rooms/split")
async def rooms_split(payload: dict):
    """Separa una habitación con una línea de corte (splitRoom). start/end en metros."""
    robot.command(cmd.split_room(_map_head_id(), int(payload["room"]),
                                 payload["start"], payload["end"]))
    return {"ok": True}


@app.post("/api/room/update")
async def room_update(payload: dict):
    """Cambia nombre y/o tipo de suelo de una habitación (setPlanData6090, lista completa)."""
    m = getattr(robot, "map", None)
    if not m or not m.get("rooms"):
        return {"ok": False, "error": "sin mapa"}
    rid = int(payload["room"])
    new_name = payload.get("name")
    new_material = payload.get("material")
    new_type = payload.get("type")
    rooms = []
    for r in m["rooms"]:
        if not r.get("named", True):
            continue
        name, material = r["name"], (r.get("material") or 1)
        rtype = r.get("type") or 0
        if r["id"] == rid:
            if new_name:
                name = new_name
            if new_material is not None:
                material = new_material
            if new_type is not None:
                rtype = int(new_type)
        rooms.append({"room_id": r["id"], "room_name": name,
                      "room_type": rtype, "material": material})
    robot.command(cmd.set_plan_data(_map_head_id(), rooms))
    # reflejo optimista en el mapa cacheado
    for r in m["rooms"]:
        if r["id"] == rid:
            if new_name:
                r["name"] = new_name
            if new_material is not None:
                r["material"] = cmd._lvl(cmd.MATERIALS, new_material)
            if new_type is not None:
                r["type"] = int(new_type)
    _save_map()
    return {"ok": True}


@app.get("/api/schedules")
def get_schedules():
    return {"schedules": schedules.for_map(_active_map())}


@app.get("/api/schedules/suggested")
def get_suggested_schedules():
    """Planes sugeridos según el mapa (dormitorios / baños / limpieza profunda).
    Se omiten los que ya se añadieron. El nombre que ve/guarda el usuario ya viene TRADUCIDO
    (index.html: renderSuggested()/addSuggested() -- son nombres generados, no datos del
    usuario, así que se tratan como las etiquetas de zona). Comparar solo por nombre ya no
    basta (un plan guardado en inglés no coincidiría con el "Limpieza profunda" en español que
    genera suggested_plans()), así que cada plan añadido desde una sugerencia guarda también
    el id de la sugerencia que lo originó (`from_suggested`); se mantiene además la comparación
    por nombre como red de seguridad para planes guardados antes de este cambio."""
    rooms = (getattr(robot, "map", None) or {}).get("rooms", [])
    existing_plans = schedules.for_map(_active_map())
    added_ids = {p.get("from_suggested") for p in existing_plans if p.get("from_suggested")}
    existing_names = {(p.get("name") or "").lower() for p in existing_plans}
    sug = [s for s in suggested_plans(rooms)
           if s["id"] not in added_ids and s["name"].lower() not in existing_names]
    return {"suggested": sug}


@app.post("/api/schedules/save")
async def schedule_save(payload: dict):
    plan = payload.get("plan") or payload
    plan.setdefault("mapid", _active_map())      # el horario pertenece al mapa activo
    p = schedules.upsert(plan)
    robot.command(schedules.order_command(p, _map_head_id(), _rooms_meta()))
    await broadcast_schedules()
    mqtt.publish_discovery()          # añade/refresca el switch del horario en HA
    return {"ok": True, "plan": p, "schedules": schedules.for_map(_active_map())}


@app.post("/api/schedules/toggle")
async def schedule_toggle(payload: dict):
    p = schedules.toggle(payload["id"], payload.get("enable", True))
    if p:
        robot.command(schedules.order_command(p, _map_head_id(), _rooms_meta()))
        mqtt.reflect_schedule(p)
    await broadcast_schedules()
    return {"ok": True, "schedules": schedules.for_map(_active_map())}


@app.post("/api/schedules/delete")
async def schedule_delete(payload: dict):
    p = schedules.delete(payload["id"])
    if p:
        robot.command(schedules.delete_command(p))
        mqtt.forget_schedule(p["id"])   # retira el switch y el botón "Ejecutar" del horario en HA
    await broadcast_schedules()
    return {"ok": True, "schedules": schedules.for_map(_active_map())}


@app.post("/api/schedules/run")
async def schedule_run(payload: dict):
    """Ejecuta AHORA las habitaciones de un plan guardado, sin esperar a su hora. Útil para
    lanzar un plan desde Home Assistant (botón "Ejecutar …") o por REST."""
    p = next((x for x in schedules.plans if x.get("id") == payload.get("id")), None)
    if not p:
        return {"ok": False, "error": "plan no encontrado"}
    controls = run_controls(p)
    if not controls:
        return {"ok": False, "error": "el plan no tiene habitaciones"}
    _resend_zones_and_prefs()
    for i, c in enumerate(controls):
        robot.command(c)
        if i < len(controls) - 1:
            await asyncio.sleep(0.3)          # deja que potencia/agua/mopa lleguen antes de limpiar
    ids = [r["room"] for r in p.get("rooms", []) if r.get("room") is not None]
    _clean_trigger["ts"] = time.time()        # limpieza lanzada desde CA -> "manual"
    _clean_trigger["rooms"] = ids
    await broadcast()
    return {"ok": True, "plan": p["id"], "rooms": ids}


# ---- horarios REALES guardados en el robot (getOrder6090), incluidos los de la app Cecotec ----
@app.get("/api/robot/orders")
def get_robot_orders():
    return {"orders": _robot_orders_payload()}


@app.post("/api/robot/orders/refresh")
async def refresh_robot_orders():
    robot.query_orders()             # respuesta asíncrona -> llega por WS (broadcast_orders)
    return {"ok": True}


@app.post("/api/robot/orders/toggle")
async def toggle_robot_order(payload: dict):
    """Activa/desactiva un horario guardado en el robot (solo backends que lo permiten: robeye)."""
    if not ROBEYE:
        return {"ok": False, "error": "no disponible en este robot"}
    robot.command({"control": "robot_order_enable", "orderid": int(payload["orderid"]),
                   "enable": bool(payload.get("enable"))})
    await broadcast_orders()
    return {"ok": True}


@app.post("/api/robot/orders/delete")
async def delete_robot_order(payload: dict):
    robot.command(cmd.delete_order(payload["orderid"]))
    robot.query_orders()             # re-consulta para refrescar la lista
    return {"ok": True}


# ---- zonas guardadas en el robot (paredes virtuales del mapa): editar / borrar ----
def _robot_virwall_zones() -> list:
    m = getattr(robot, "map", None) or {}
    return [z for z in m.get("stored_zones", []) if z.get("kind") in ("nogo", "nomop")]


def _push_robot_zones(zlist):
    """Reescribe TODAS las paredes virtuales del robot (set_virwall reemplaza la lista)."""
    zones = [{"points": [tuple(p) for p in z.get("points_m", [])],
              "type": z.get("type") or cmd.VIRWALL_NOGO,
              "name": z.get("name", ""), "id": i + 1}
             for i, z in enumerate(zlist) if z.get("points_m")]
    robot.command(cmd.set_virwall(zones, _map_head_id()))


async def _reflect_robot_zones(zlist):
    """Actualiza el mapa cacheado (stored_zones solo virwall) y avisa a la web."""
    m = getattr(robot, "map", None)
    if m is not None:
        others = [z for z in m.get("stored_zones", []) if z.get("kind") not in ("nogo", "nomop")]
        m["stored_zones"] = zlist + others
        _save_map()
        await broadcast_map()


@app.post("/api/robot/zones/delete")
async def robot_zone_delete(payload: dict):
    idx = int(payload.get("index", -1))
    zs = _robot_virwall_zones()
    if not (0 <= idx < len(zs)):
        return {"ok": False, "error": "índice fuera de rango"}
    remaining = [z for i, z in enumerate(zs) if i != idx]
    _push_robot_zones(remaining)
    await _reflect_robot_zones(remaining)
    return {"ok": True}


@app.post("/api/robot/zones/update")
async def robot_zone_update(payload: dict):
    idx = int(payload.get("index", -1))
    zs = _robot_virwall_zones()
    if not (0 <= idx < len(zs)):
        return {"ok": False, "error": "índice fuera de rango"}
    if payload.get("name") is not None:
        zs[idx]["name"] = str(payload["name"])
    if payload.get("points_m"):
        zs[idx]["points_m"] = [list(p) for p in payload["points_m"]]
    _push_robot_zones(zs)
    await _reflect_robot_zones(zs)
    return {"ok": True}


# ---- reset de consumibles (set_consumables): pone a 0 las horas de uso de una pieza ----
@app.post("/api/consumable/reset")
async def consumable_reset(payload: dict):
    key = payload.get("key")
    if key not in cmd.CONSUMABLE_RESET:
        return {"ok": False, "error": "consumible desconocido"}
    robot.command(cmd.reset_consumable(key))
    # reflejo optimista (horas de uso -> 0) y re-consulta para confirmar
    try:
        cons = dict(getattr(robot.state, "consumables", None) or {})
        cons[key] = 0
        robot.state.consumables = cons
    except Exception:
        pass
    try:
        robot.command(cmd.query("get_consumables", getattr(robot.cfg, "userid", 0)))
    except Exception:
        pass
    await broadcast()
    mqtt.publish_state()
    return {"ok": True}


# ---- exportar / importar la configuración de Clean Assistant (para mover entre servidores) ----
@app.get("/api/config/export")
def config_export():
    """Descarga la configuración de Clean Assistant: mapas (nombres/alias y las HABITACIONES
    de cada mapa: nombre, tipo de estancia y tipo de suelo), zonas (prohibidas, sin fregona
    y de limpieza), horarios y orientación de la vista. Las habitaciones se guardan también
    aquí (además de en el robot) por si quieres pasarlas a otro robot o el robot las pierde."""
    return {"clean_assistant_export": 1, "version": app.version, "exported_at": int(time.time()),
            "maps": house_maps.maps, "deleted": list(house_maps.deleted),
            "zones": zones.zones, "schedules": schedules.plans, "view": view_settings}


@app.post("/api/config/import")
async def config_import(payload: dict):
    """Restaura una configuración exportada (reemplaza la actual). Tras importar, sube al robot
    las zonas y horarios del mapa activo por si el robot (o este servidor) no los tenía."""
    if not payload.get("clean_assistant_export"):
        return {"ok": False, "error": "Archivo no válido (no es una exportación de Clean Assistant)."}
    if isinstance(payload.get("maps"), list):
        house_maps.maps = payload["maps"]
        house_maps.deleted = set(payload.get("deleted", []) or [])
        house_maps._save()
    if isinstance(payload.get("zones"), list):
        zones.zones = payload["zones"]
        zones._save()
    if isinstance(payload.get("schedules"), list):
        schedules.plans = payload["schedules"]
        schedules._save()
    if isinstance(payload.get("view"), dict):
        view_settings["rot"] = int(payload["view"].get("rot", 0)) % 4
        view_settings["flip"] = 1 if payload["view"].get("flip") else 0
        _save_view()
    active = _active_map()                 # sube al robot lo del mapa activo (zonas + horarios)
    if active is not None:
        try:
            _send_zone_group("restricted")
            _send_zone_group("cleaning")
            for p in schedules.for_map(active):
                robot.command(schedules.order_command(p, active, _rooms_meta()))
            # restaura nombres/tipo/suelo de habitación en el robot si las del backup coinciden
            # con las del mapa cargado (mismo robot que las perdió). Distinto robot -> ids no
            # coinciden y no se aplica (los datos quedan guardados igualmente en el backup).
            saved = next((m.get("rooms") for m in house_maps.maps if m["id"] == active), None)
            cur = getattr(robot, "map", None) or {}
            cur_ids = {r["id"] for r in cur.get("rooms", []) if r.get("named", True)}
            if saved and cur_ids:
                rr = [{"room_id": s["id"], "room_name": s.get("name", ""),
                       "room_type": s.get("type") or 0, "material": s.get("material") or 1}
                      for s in saved if s["id"] in cur_ids]
                if rr:
                    robot.command(cmd.set_plan_data(_map_head_id(), rr))
        except Exception:
            pass
    await broadcast_maps()
    await broadcast_zones()
    await broadcast_schedules()
    await broadcast_view()
    return {"ok": True, "maps": len(house_maps.maps),
            "zones": len(zones.zones), "schedules": len(schedules.plans)}


@app.get("/api/identity/export")
def identity_export():
    """Descarga los DATOS DE IDENTIDAD del robot (DID, userid, SN, MAC, factory_id,
    project_type). Es la «llave de recuperación»: con ella Clean Assistant puede volver a
    servir al robot en una instalación NUEVA sin pasar por la nube de Cecotec (en local, CA
    responde al login con estos datos; no los aprende del robot). El JWT NO se incluye: se
    genera solo a partir del DID. Son credenciales del robot: guárdalo en lugar seguro."""
    c = robot.cfg
    if MODE != "real" or not getattr(c, "configured", False):
        return {"ok": False, "error": "Aún no hay una identidad real del robot que exportar."}
    return {"clean_assistant_identity": 1, "version": app.version, "exported_at": int(time.time()),
            "did": c.did, "userid": c.userid, "sn": c.sn, "mac": c.mac,
            "factory_id": c.factory_id, "project_type": c.project_type}


@app.post("/api/identity/import")
async def identity_import(payload: dict):
    """Restaura la identidad del robot desde una exportación (la «llave de recuperación»).
    La guarda en identity.json (que manda sobre la config del add-on) y reconecta el robot
    para que el login use ya la identidad restaurada. Así no hace falta la nube de Cecotec
    para el primer arranque en un servidor nuevo."""
    if not payload.get("clean_assistant_identity"):
        return {"ok": False, "error": "Archivo no válido (no es una identidad de Clean Assistant)."}
    ident = {}
    for k in ("did", "userid"):
        try:
            if payload.get(k) not in (None, "", 0, "0"):
                ident[k] = int(payload[k])
        except (TypeError, ValueError):
            pass
    for k in ("sn", "mac", "factory_id", "project_type"):
        if payload.get(k):
            ident[k] = str(payload[k])
    if not ident.get("did") or not ident.get("userid"):
        return {"ok": False, "error": "La identidad no trae DID/userid válidos."}
    save_identity(ident)
    robot.cfg.apply_identity(ident)
    try:
        robot.reconnect()      # el robot vuelve a hacer login con la identidad restaurada
    except Exception:
        pass
    return {"ok": True, "did": ident["did"], "userid": ident["userid"]}


@app.websocket("/ws")
async def websocket(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    await ws.send_text(json.dumps({"type": "state", "state": _state_dict()}))
    await ws.send_text(json.dumps({"type": "view", "view": view_settings}))
    await ws.send_text(json.dumps({"type": "link", "mode": getattr(robot, "link", "local")}))
    if robot.map or getattr(robot, "map_empty", False):
        await ws.send_text(json.dumps({"type": "map", "map": _view_map()}))
    await ws.send_text(json.dumps({"type": "zones", "zones": _zones_payload()}))
    if schedules.plans:
        await ws.send_text(json.dumps({"type": "schedules", "schedules": schedules.for_map(_active_map())}))
    if getattr(robot, "orders", None):
        await ws.send_text(json.dumps({"type": "orders", "orders": _robot_orders_payload()}))
    if house_maps.maps:
        await ws.send_text(json.dumps({"type": "maps", **_maps_payload()}))
    if history.entries:
        await ws.send_text(json.dumps({"type": "history", "history": history.list()}))
    try:
        while True:
            await ws.receive_text()   # el cliente no envía; solo mantenemos abierto
    except WebSocketDisconnect:
        clients.discard(ws)
    except Exception:
        clients.discard(ws)


# El frontend (estático) se sirve en la raíz. Debe ir DESPUÉS de las rutas /api y /ws.
app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="frontend")
