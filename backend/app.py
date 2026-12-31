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
import math
import os
import platform
import socket
import sys
import threading
import time
import traceback
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from conga_core import commands as cmd
from conga_core import jsonstore
from conga_core import map as cmap
from conga_core.config import load_env, load_identity, real_mac, real_sn, save_identity
from conga_core.state import BATTERY_FROM_100
from backend.mock import MockRobot
from backend.schedules import suggested_plans, plan_from_order, run_controls, app_order_name
from backend.mqtt_bridge import MqttBridge, main_node
from backend import diag
from backend.backups import Backups
from backend.due import clamp_days, due_rooms, entry_ts as _entry_ts
from backend.robot_context import CurrentRobot, RobotContext
from backend.robots import find_secondaries, robot_folders
from backend.cloud_stub import LocalCloud
from conga_core.server import RobotServer
from backend.i18n import VALID_LANGS, t

STATIC = Path(__file__).parent / "static"
env = load_env()


class _Timestamped:
    """Antepone fecha y hora a cada línea del log (petición de @zjuanma, #15)."""
    def __init__(self, stream):
        self._s, self._bol, self._line = stream, True, ""

    def write(self, text):
        out = []
        for part in text.splitlines(keepends=True):
            if self._bol:
                out.append(time.strftime("%Y-%m-%d %H:%M:%S "))
                self._line = out[-1]
            out.append(part)
            self._line += part
            self._bol = part.endswith("\n")
            if self._bol:                      # línea completa: también al informe de diagnóstico
                diag.log_lines.append(self._line.rstrip("\n")[:1000])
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
        robot = RealRobot(RobotConfig.from_env(data_dir=DATA_DIR))
else:
    robot = MockRobot()

# estado de cada robot: almacenes (zonas, horarios, mapas, historial, batería, sensores), sesión,
# preferencias y puente MQTT. El principal, con sus datos en DATA_DIR, y los que haya en
# DATA_DIR/robots/ (#48, solo gen. nueva). `ctx` es el único que hay o, con varios, el activo en cada
# momento (ver CurrentRobot). Se terminan de preparar al final del módulo, en _init_robot.
contexts = [RobotContext(robot=robot, data_dir=DATA_DIR)]
_mqtt_nodes = {}         # RobotContext.id -> nombre en los topics de los robots que no son el principal
# basta con que haya carpetas: si un robot se queda fuera por tener mal su identidad, seguirá llamando, y
# con un solo robot todo lo que llega se da por suyo
MULTI = MODE == "real" and BACKEND_NAME == "new" and bool(robot_folders(DATA_DIR))
_ignored = []            # RobotConfig de los que se quedan fuera
if MULTI:
    contexts[0].name = str(load_identity(contexts[0].identity_path).get("name") or "").strip()
    if not robot.cfg.configured or robot.cfg.did != int(env("ROBOT_DID", "123456")):
        robot.cfg.auth_jwt = ""      # quién es sale de su identity.json: el JWT del entorno puede ser el de otro
    _secondaries, _ignored = find_secondaries(DATA_DIR, robot.cfg, main_node(env))
    for _s in _secondaries:
        contexts.append(RobotContext(robot=RealRobot(_s.cfg, logger=lambda m, _id=_s.id: print(f"[{_id}] {m}")),
                                     data_dir=_s.cfg.data_dir, id=_s.id, name=_s.name))
        _mqtt_nodes[_s.id] = _s.node
ctx = CurrentRobot() if MULTI else contexts[0]

# ------- valores por defecto de PRIMER ARRANQUE (solo instalación nueva) -------
# En una instalación nueva se aplican una vez: actualizaciones automáticas (OTA) desactivadas
# y vaciado del colector "después de cada limpieza". En una instalación EXISTENTE (al
# actualizar) NO se tocan los ajustes del usuario: se marca como hecho sin aplicar nada.
_STATE_FILES = ("link.json", "maps.json", "schedules.json", "zones.json",
                "identity.json", "map_cache.json", "history.json", "view.json")


def _is_fresh_install() -> bool:
    """True si no hay NINGÚN dato previo de Clean Assistant (instalación desde cero)."""
    return not any(os.path.exists(ctx.data(n)) for n in _STATE_FILES)


def _mark_first_run_done(notice: bool = False):
    """notice=True: se cambiaron ajustes del robot y la interfaz debe avisar UNA vez (#14)."""
    ctx.first_run["done"] = True
    ctx.first_run["apply"] = False
    ctx.first_run["notice"] = notice
    jsonstore.save(ctx.firstrun_path, {"done": True, "ts": time.time(), "notice": notice})


def _apply_first_run_defaults():
    """Aplica los defaults de primer arranque en cuanto el robot conecta, TANTO en local
    COMO en cloud: actualizaciones automáticas (OTA) desactivadas y vaciado tras cada
    limpieza. Las OTA quedan siempre OFF por defecto en ambos modos; el usuario las puede
    activar a mano después (acción «ota»). En cloud el comando se inyecta por la pasarela."""
    if ctx.first_run["done"] or not ctx.first_run["apply"]:
        return
    if not getattr(ctx.robot.state, "online", False):
        return                                   # aún sin robot: se reintenta al conectar
    try:
        ctx.robot.command(cmd.set_upgrade(False))    # OTA (auto-actualización) desactivada
        ctx.robot.state.auto_upgrade = 0
        ctx.robot.command(cmd.dust_freq(0))          # vaciar tras cada limpieza
        ctx.robot.state.collect_freq = 0
        if ctx.robot.state.base_type is None:
            ctx.robot.state.base_type = "Colector automático"   # base por defecto del 8090 Ultra
        _save_prefs()
        print("[firstrun] defaults aplicados: OTA off + vaciado tras cada limpieza")
    except Exception:
        _mark_first_run_done()
        return
    _mark_first_run_done(notice=True)         # la interfaz avisa de lo que se ha cambiado


def _decide_first_run():
    """Instalación NUEVA -> aplicar los defaults al conectar el robot; EXISTENTE -> no tocar nada.
    done: ya resuelto; apply: aplicar los defaults al conectar; notice: avisar en la interfaz."""
    ctx.first_run = {"done": os.path.exists(ctx.firstrun_path), "apply": False, "notice": False}
    ctx.first_run["notice"] = bool(jsonstore.load(ctx.firstrun_path, {}).get("notice"))
    if not ctx.first_run["done"]:
        if _is_fresh_install():
            ctx.first_run["apply"] = True
            print("[firstrun] instalación nueva: se aplicarán OTA off + vaciado tras cada limpieza")
        else:
            _mark_first_run_done()


# orientación del mapa (giro 0-3 x90° + espejo), persistente en view.json


def _load_view() -> dict:
    try:
        v = jsonstore.load(ctx.view_path)
        return {"rot": int(v.get("rot", 0)) % 4, "flip": 1 if v.get("flip") else 0}
    except Exception:
        # por defecto (instalación nueva) con espejo: el mapa del Conga sale invertido
        # respecto a la casa real, así el usuario no tiene que darle al botón cada vez.
        # El de un RobEye (Rowenta) ya sale como la casa.
        return {"rot": 0, "flip": 0 if ROBEYE else 1}


def _save_view():
    jsonstore.save(ctx.view_path, ctx.view_settings)


# Preferencias locales que el robot NO reenvía en report_data y que además no siempre responde
# al consultarlas (frecuencia de autovaciado, ctrltype 16; tipo de base, ctrltype 17). Se guardan
# aquí para no perderlas al reiniciar/actualizar el add-on: el robot conserva su propio ajuste,
# esto solo conserva lo que mostramos (y sirve de valor por defecto). Si el robot SÍ responde
# get_pref(16) al conectar, ese valor manda y sobrescribe al guardado. Fichero: prefs.json.
# Las preferencias propias de Clean Assistant (ctx.ui_prefs) también se guardan ahí.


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
# arranque (_load_prefs() corre antes de crear `mqtt`), así que se guardan en
# ctx.loaded_clean_prefs de paso y se vuelcan sobre mqtt.prefs justo después de construirlo, más abajo.
_CLEAN_PREF_KEYS = ("fan", "water", "mop", "mode", "twice", "turbo_carpet")


def _load_prefs():
    p = jsonstore.load(ctx.prefs_path)
    if not p:
        return
    cf = p.get("collect_freq")
    if cf is not None:
        try:
            ctx.robot.state.collect_freq = int(cf)
        except (TypeError, ValueError):
            pass
    if p.get("base_type"):
        ctx.robot.state.base_type = p["base_type"]
    if "ota" in p:
        try:
            ctx.robot.ota_enforce = 1 if int(p["ota"]) else 0
        except (TypeError, ValueError):
            ctx.robot.ota_enforce = 0
        ctx.robot.state.auto_upgrade = ctx.robot.ota_enforce
    ctx.ui_prefs["map_image_live"] = bool(p.get("map_image_live", False))
    ctx.ui_prefs["map_image_interval"] = _clamp_map_interval(p.get("map_image_interval", 30))
    ctx.ui_prefs["resend_before_clean"] = bool(p.get("resend_before_clean", False))
    # antes era una sola opción: quien la tenía activada sigue reenviando también las zonas
    ctx.ui_prefs["resend_restrictions_before_clean"] = bool(
        p.get("resend_restrictions_before_clean", p.get("resend_before_clean", False)))
    ctx.ui_prefs["due_days"] = clamp_days(p.get("due_days"))
    ctx.ui_prefs["lang"] = p.get("lang") if p.get("lang") in VALID_LANGS else "es"
    ctx.ui_prefs["name"] = str(p.get("name") or "")
    if isinstance(p.get("voice_type"), int):
        ctx.robot.state.voice_type = p["voice_type"]
    cp = p.get("clean_prefs")
    if isinstance(cp, dict):
        for k in _CLEAN_PREF_KEYS:
            if k in cp:
                ctx.loaded_clean_prefs[k] = cp[k]


def _save_prefs():
    jsonstore.save(ctx.prefs_path, {
        "collect_freq": ctx.robot.state.collect_freq,
        "base_type": ctx.robot.state.base_type,
        "ota": getattr(ctx.robot, "ota_enforce", 0),
        "map_image_live": ctx.ui_prefs["map_image_live"],
        "map_image_interval": ctx.ui_prefs["map_image_interval"],
        "resend_before_clean": ctx.ui_prefs["resend_before_clean"],
        "resend_restrictions_before_clean": ctx.ui_prefs["resend_restrictions_before_clean"],
        "due_days": ctx.ui_prefs["due_days"],
        "lang": ctx.ui_prefs["lang"],
        "name": ctx.ui_prefs["name"],
        "voice_type": ctx.robot.state.voice_type,
        "clean_prefs": {k: ctx.mqtt.prefs.get(k) for k in _CLEAN_PREF_KEYS}})


# caché del último mapa: se muestra al arrancar (aunque el robot esté en la base) y se
# refresca cuando el robot envía uno nuevo (al empezar a limpiar y durante la limpieza).
# Fichero: map_cache.json.


def _save_map():
    m = getattr(ctx.robot, "map", None)
    if not m:
        return
    jsonstore.save(ctx.map_cache_path, m)
    ctx.map_changed = time.time()


ARCHIVE_S = 15          # al conectarse, el robot manda el mapa sin sus zonas y enseguida otra vez, completo


def _archive_step():
    """Guarda el plano en el historial cuando lleva un rato sin cambiar."""
    if ctx.map_changed and time.time() - ctx.map_changed >= ARCHIVE_S:
        ctx.map_changed = 0.0
        _archive_map()


def _archive_map():
    """Guarda el plano en el historial, si ha cambiado (ver map_history.py). Durante una limpieza no: la
    rejilla cambia a cada momento y una sola limpieza echaría las versiones anteriores. Se mira al acabar."""
    m, s = getattr(ctx.robot, "map", None), ctx.robot.state
    if (ctx.session is not None or m is None or m is ctx.cached_map or cmap.making_map(s)
            or s.state in ("cleaning", "paused", "returning")):
        return
    try:
        ctx.map_history.record(s.map_head_id, m)
        ctx.map_history.failed = False
    except (OSError, ValueError, TypeError) as e:
        if not ctx.map_history.failed:          # se avisa una vez, no en cada mapa
            ctx.map_history.failed = True
            print(f"[historial de planos] no se pudo guardar el plano: {e}")


def _load_map():
    return jsonstore.load(ctx.map_cache_path)


def _view_map():
    """Mapa a mostrar: el real del robot; si el robot no tiene mapa (borrados todos),
    un marcador 'sin mapa'; si aún no ha llegado ninguno, el de ejemplo."""
    if ctx.robot.map:
        m = dict(ctx.robot.map)
        m["trail"] = list(getattr(ctx.robot, "trail", None) or [])   # recorrido de la limpieza actual
        return m
    m = cmap.sample_map()
    if getattr(ctx.robot, "map_empty", False):
        m["no_map"] = True
        m["name"] = "Sin mapa"
        m["rooms"] = []
    return m


# modo de enlace persistente: "local" (impersonador) o "cloud" (pasarela a la nube real), en link.json


def _load_link():
    d = jsonstore.load(ctx.link_path)
    if d is None:
        return None
    return "cloud" if d.get("mode") == "cloud" else "local"


def _save_link(mode: str):
    jsonstore.save(ctx.link_path, {"mode": mode})


def _map_head_id() -> int:
    return getattr(ctx.robot.state, "map_head_id", None) or 1700000000


def _active_map():
    """id del mapa activo (None si aún no se conoce), para filtrar horarios por mapa."""
    return getattr(ctx.robot.state, "map_head_id", None)


# caché de nombres de habitación POR MAPA (ctx.room_cache, en room_names.json): {map_id(str):
# {room_id(str): nombre}}. Se acumula de cada mapa decodificado y se persiste, para resolver los
# nombres del historial contra el mapa de ESA limpieza (no el activo) y no perderlos si el robot reconecta y el mapa no está cargado un instante
# (issue #2, @miajed). Los IDs de habitación se repiten entre mapas, por eso la caché es por mapa.


def _load_room_names():
    ctx.room_cache = jsonstore.load(ctx.room_names_path, {})


def _save_room_names():
    jsonstore.save(ctx.room_names_path, ctx.room_cache)


def _remember_rooms():
    """Guarda/actualiza en la caché los nombres de las habitaciones del mapa cargado ahora."""
    m = getattr(ctx.robot, "map", None)
    mid = getattr(ctx.robot.state, "map_head_id", None)
    if not m or not m.get("rooms") or not mid:
        return
    names = {str(r["id"]): r["name"] for r in m["rooms"]
             if r.get("named", True) and not r.get("placeholder")
             and r.get("id") is not None and r.get("name")}
    cur = dict(ctx.room_cache.get(str(mid)) or {})
    merged = {**cur, **names}
    if names and merged != cur:
        ctx.room_cache[str(mid)] = merged
        _save_room_names()


def _map_room_names(mid) -> dict:
    """{room_id(int): nombre} conocidos del mapa `mid`, desde la caché persistente."""
    out = {}
    for k, v in (ctx.room_cache.get(str(mid)) or {}).items():
        try:
            out[int(k)] = v
        except (TypeError, ValueError):
            pass
    return out


def _rooms_meta() -> dict:
    m = getattr(ctx.robot, "map", None)
    if m and m.get("rooms"):
        # solo habitaciones reales (con nombre); descarta segmentos temporales. Con su categoría
        # y suelo: los horarios los llevan (room_type), y la app del 3890 manda p. ej. 2006 (#14)
        return {r["id"]: {"name": r["name"], "type": r.get("type"), "material": r.get("material")}
                for r in m["rooms"] if r.get("named", True)}
    # mapa no cargado en este instante (p. ej. reconexión): usa los nombres cacheados del mapa activo
    return {rid: {"name": n} for rid, n in _map_room_names(getattr(ctx.robot.state, "map_head_id", None)).items()}


def _held_rooms() -> dict | None:
    """Habitaciones del último mapa guardado mientras el robot trabaja sobre uno temporal, o None si
    valen las del mapa actual. Si el robot se pierde a media limpieza empieza un mapa sin habitaciones;
    al descartarlo recupera el guardado, así que en HA no deben desaparecer entretanto (#12)."""
    saved = ctx.house_maps.saved_map()
    if not saved or not saved.get("rooms"):
        return None
    s, live = ctx.robot.state, _rooms_meta()
    if LEGACY:
        # el aviso de mapa pendiente llega al ACABAR la limpieza (en un 4090, una hora después de
        # perderse): hasta entonces se nota en que el mapa es el 0 o no tiene habitaciones
        temporary = cmap.making_map(s) or s.map_head_id == 0 or not live
    else:
        temporary = cmap.making_map(s) and (s.map_head_id != saved["id"] or not live)
    if not temporary:
        return None
    return {r["id"]: {"name": r.get("name"), "type": r.get("type"), "material": r.get("material")}
            for r in saved["rooms"]}


def _discovery_rooms() -> dict:
    """Habitaciones que se anuncian en Home Assistant."""
    held = _held_rooms()
    return _rooms_meta() if held is None else held


def _note_saved_map():
    """Recuerda qué mapa guardado está activo (los temporales no cuentan)."""
    s = ctx.robot.state
    if s.map_head_id and not cmap.making_map(s) and _held_rooms() is None:
        ctx.house_maps.note_saved(s.map_head_id)


def _refresh_discovery_rooms():
    """Vuelve a anunciar las habitaciones en HA, solo si cambian: el robot manda el mapa cada pocos
    segundos y se republicaba todo el descubrimiento cada 10 s (#30)."""
    held = _held_rooms()
    mid = ctx.robot.state.map_head_id if held is None else ctx.house_maps.saved_map()["id"]
    sig = (mid, tuple(sorted((str(rid), r.get("name") or "") for rid, r in _discovery_rooms().items())))
    if sig != ctx.last_disc_sig:
        ctx.last_disc_sig = sig
        ctx.mqtt.publish_discovery()


# ------- registro de actividad (historial de limpiezas) -------
def _match_schedule(ts):
    """Nombre del horario del robot que cuadra con este momento (día+hora ±20 min), o None."""
    if CA_SCHEDULES:   # los horarios los lanza CA (_run_due_schedules_legacy), no el robot
        last = ctx.legacy_sched["last"]
        if last and abs(ts - last["ts"]) <= 20 * 60:
            return last["name"]
        if not ROBEYE:     # robeye: el robot también tiene los suyos (get/schedule), abajo
            return None
    dt = datetime.datetime.fromtimestamp(ts)
    wd_bit = {0: 2, 1: 4, 2: 8, 3: 16, 4: 32, 5: 64, 6: 1}[dt.weekday()]   # bits del robot
    mins = dt.hour * 60 + dt.minute
    for o in getattr(ctx.robot, "orders", []) or []:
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
    s = ctx.robot.state
    active = s.state in ("cleaning", "paused", "returning")
    if active:
        if ctx.session is None:
            if s.state == "returning":                # no iniciar sesión solo por "volviendo"
                return None
            if BACKEND_NAME == "new" and s.work_mode == WORKMODE_MANUAL:     # lo mueven con el mando
                return None
            ctx.clean_error = None
            ts = time.time()
            sched = None if (ts - ctx.clean_trigger["ts"] < 90) else _match_schedule(ts)
            pts, pids = getattr(ctx.robot, "planned_rooms", (0.0, [])) or (0.0, [])
            ctx.session = {"start": ts, "rooms": [], "area": 0.0, "time": 0,
                           "type": "programada" if sched else "manual", "sched": sched,
                           "map_id": s.map_head_id, "last_active": ts,
                           # habitaciones pedidas justo antes (por si el robot no informa cuál
                           # limpia: 3890 Ultra, #30)
                           "planned": list(pids) if ts - pts < 120 else [],
                           # zona dibujada en el mapa: no cuenta como limpiar la habitación
                           "zone": bool(ctx.zone_clean and ts - ctx.zone_clean["ts"] < 120),
                           "expected": _schedule_rooms(sched, s.map_head_id)}
        ss = ctx.session
        ss["last_active"] = time.time()
        if s.cleaning_room and int(s.cleaning_room) not in ss["rooms"]:
            ss["rooms"].append(int(s.cleaning_room))      # en el orden en que el robot las limpia
        if s.area and s.area > ss["area"]:
            ss["area"] = s.area
        if s.clean_time and s.clean_time > ss["time"]:
            ss["time"] = s.clean_time
        return None
    if ctx.session is not None:                       # sin actividad: cerrar con debounce
        idle_for = time.time() - ctx.session.get("last_active", ctx.session["start"])
        if s.state == "docked" or idle_for > 180:
            entry = _finish_session(ctx.session)
            if entry and entry["type"] == "programada":
                _notify_skipped(entry)
            ctx.session = None
            ctx.map_changed = time.time()        # durante la limpieza no se ha guardado
            return entry
    return None


def _schedule_rooms(name, mapid) -> list:
    """Habitaciones (ids) del horario `name` de ese mapa, o [] si no se conoce o es ambiguo."""
    if not name or not mapid:
        return []
    found = [p for p in ctx.schedules.for_map(mapid)
             if p.get("enable", True) and (p.get("name") or "").strip().lower() == name.strip().lower()]
    return [int(r["room"]) for r in found[0].get("rooms") or [] if r.get("room")] if len(found) == 1 else []


RECHARGE_PCT = 30


def _skipped_rooms(ss) -> list:
    """Habitaciones del horario por las que el robot no ha pasado (p. ej., una puerta cerrada: no da
    ningún aviso). Solo si el robot informa de la habitación en la que está; no cuenta si lo mandó a la
    base el usuario ni si vuelve con poca batería, que puede ser para recargar y seguir."""
    if BACKEND_NAME != "new" or ss.get("zone") or not ss["rooms"]:
        return []
    if getattr(ctx.robot, "home_ts", 0.0) >= ss["start"]:
        return []
    bat = ctx.robot.state.battery
    if bat is not None and bat < RECHARGE_PCT:
        return []
    return [r for r in ss.get("expected") or [] if r not in ss["rooms"]]


def _finish_session(ss):
    dur = ss["time"] or max(0, round((time.time() - ss["start"]) / 60))
    # sin datos útiles (aborto): no registrar. El tiempo del robot puede ser aún el de la limpieza anterior
    if (ss["area"] or 0) < 0.3 and (dur < 1 or ss.get("last_active", time.time()) - ss["start"] < 60):
        return None
    dt = datetime.datetime.fromtimestamp(ss["start"])
    days = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    _remember_rooms()                             # refresca la caché con el mapa cargado ahora
    rooms = list(ss["rooms"]) or list(ss.get("planned") or [])
    mid = ss.get("map_id")
    # resuelve los nombres contra el mapa de ESTA limpieza (no el activo); los IDs se repiten entre
    # mapas, así que usar el mapa activo daría nombres erróneos o "Hab N" si se cambió de mapa/reconectó.
    names = _map_room_names(mid)
    if mid and mid == getattr(ctx.robot.state, "map_head_id", None):
        names = {**names, **{rid: mv["name"] for rid, mv in _rooms_meta().items()}}   # mapa activo: en vivo
    map_name = next((m["name"] for m in ctx.house_maps.as_list(mid) if m["id"] == mid), None)  # nombre de CA
    entry = {"id": int(ss["start"] * 1000), "kind": "clean",
             "type": ss["type"], "sched": ss.get("sched"),
             "date": dt.strftime("%d/%m/%Y"), "time_hm": dt.strftime("%H:%M"),
             "day": days[dt.weekday()],
             "rooms": [names.get(r) or f"Hab {r}" for r in rooms],
             "room_ids": rooms, "area": round(ss["area"] or 0, 2), "duration": dur,
             "map_id": mid, "map_name": map_name}
    if ss.get("zone"):
        entry["zone"] = True
    skipped = _skipped_rooms(ss)
    if skipped:
        entry["skipped"] = [names.get(r) or f"Hab {r}" for r in skipped]
    # si un informe de la nube ya había registrado esta limpieza (entrada más pobre, sin
    # habitaciones), lo quitamos: esta entrada local es más completa y la sustituye.
    dupes = [e for e in ctx.history.entries if e.get("kind") == "clean"
             and e.get("source") == "nube" and abs(_entry_ts(e) - ss["start"]) < _SAME_CLEAN_S]
    if dupes:
        ctx.history.entries = [e for e in ctx.history.entries if e not in dupes]
        ctx.history._save()
    return ctx.history.add(entry)


def _track_faults():
    """Registra en el historial un aviso/error nuevo del robot. Devuelve la entrada si
    acaba de aparecer uno. Ignora los avisos de estación (21xx, normales al cargar)."""
    from conga_core.state import _warn_message, is_notice
    code = ctx.robot.state.fault or 0
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = 0
    notable = code and not is_notice(code)            # 5xx consumibles / otros = error
    cur = code if notable else None
    if cur == ctx.last_fault:
        return None
    ctx.last_fault = cur
    if not cur:
        return None
    dt = datetime.datetime.now()
    days = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    msg = _warn_message(cur)
    entry = {"id": int(time.time() * 1000), "kind": "fault", "code": cur,
             "message": msg, "is_error": not (500 <= cur <= 599),
             "date": dt.strftime("%d/%m/%Y"), "time_hm": dt.strftime("%H:%M"),
             "day": days[dt.weekday()]}
    return ctx.history.add(entry)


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
           for e in ctx.history.entries):
        return None
    dt = datetime.datetime.fromtimestamp(bt)
    days = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    mid = rep.get("mapId") or None
    map_name = next((m["name"] for m in ctx.house_maps.as_list(mid) if m["id"] == mid), None)
    entry = {"id": rep.get("taskId") or int(rep["beginTime"]), "kind": "clean",
             "type": "limpieza", "source": "nube",
             "date": dt.strftime("%d/%m/%Y"), "time_hm": dt.strftime("%H:%M"),
             "day": days[dt.weekday()], "rooms": [], "room_ids": [],
             "area": area, "duration": dur, "map_id": mid, "map_name": map_name}
    return ctx.history.add(entry)


def _state_dict():
    """robot.state + la sombra de "próxima limpieza" (mqtt.prefs), para que la web pueda
    pintar el Modo/Succión/Agua/Mopa realmente activos en vez de asumir los de fábrica."""
    d = ctx.robot.state.to_dict()
    d["prefs"] = {k: ctx.mqtt.prefs.get(k) for k in _CLEAN_PREF_KEYS}
    z = ctx.zone_clean or {}                 # zona dibujada, o puntos, que se están limpiando
    d["zone_now"] = z.get("points") if z.get("kind") == "clean_zone" else None
    d["points_now"] = z.get("points") if z.get("kind") == "clean_points" else None
    d["last_clean_error"] = ctx.clean_error
    d["firstrun_notice"] = ctx.first_run["notice"]
    if LEGACY:                               # succión/agua que INFORMA el robot (campos 8/12), con respaldo
        from conga_core.legacy.robot import reported_fan_name, reported_water_name
        st = ctx.robot.state
        d["reported"] = {"fan": reported_fan_name(getattr(st, "reported_fan", None)) or d["prefs"].get("fan"),
                         "water": reported_water_name(getattr(st, "reported_water", None)) or d["prefs"].get("water")}
    return d


def _due_rooms() -> list:
    """Habitaciones del mapa activo que llevan ui_prefs["due_days"] días o más sin limpiarse."""
    m = getattr(ctx.robot, "map", None)
    if not m or not m.get("rooms"):
        return []
    return due_rooms(_rooms_meta(), ctx.history.entries, _active_map(), ctx.ui_prefs["due_days"])


def _has_clean_zones() -> bool:
    return any(ctx.zones.group_of(z["kind"]) == "cleaning" for z in ctx.zones.for_map(_active_map()))


ZONE_START_S = 300      # si la limpieza de una zona no arranca en este tiempo, se da por no hecha


def _restore_areas_step():
    """Al acabar de limpiar una zona dibujada, reenvía las zonas de limpieza guardadas: el robot tiene
    una sola lista y la zona de esa limpieza puede haberlas sustituido."""
    z = ctx.zone_clean
    if not z:
        return
    s = ctx.robot.state.state
    if s in ("cleaning", "paused", "returning"):
        z["started"] = True
        return
    if s == "docked" and (z["started"] or time.time() - z["ts"] > ZONE_START_S):
        ctx.zone_clean = None
        if not LEGACY:                       # deja elegido el modo que tenía el usuario
            ctx.robot.command(cmd.select_mode(ctx.mqtt.prefs.get("mode") or "Auto"))
        if not LEGACY and _has_clean_zones():
            _send_zone_group("cleaning")
            print("[zonas] zonas de limpieza guardadas reenviadas tras limpiar una zona suelta")


def _send_zone_group(group: str):
    """Reenvía al robot la lista COMPLETA del grupo (set_virwall o set_area)."""
    return ctx.robot.command(ctx.zones.build_command(group, _map_head_id()))


class PreCleanError(RuntimeError):
    """No se han podido reenviar las zonas prohibidas: mejor no limpiar que entrar en una."""


def _rejected(result) -> str | None:
    """Motivo por el que el robot no ha aceptado una orden, o None si la ha aceptado."""
    if isinstance(result, dict) and (result.get("ok") is False or result.get("result") not in (0, None)):
        return result.get("error") or "el robot ha rechazado la orden"
    return None


def _unsupported(result) -> bool:
    return isinstance(result, dict) and (bool(result.get("unsupported")) or "no soportado" in str(result.get("error")))


def _resend_restrictions():
    """Reenvía las zonas prohibidas y sin fregona del mapa activo: las de Clean Assistant más las que el
    robot tenga y aquí falten (creadas en la app oficial). La lista sustituye a la del robot, así que nunca
    se manda vacía ni sin saber cuáles tiene."""
    mid = _active_map()
    saved = [z for z in ctx.zones.for_map(mid) if z.get("kind") in ("nogo", "nomop")] if mid else []
    if not saved:
        return                       # nada que reenviar: el robot conserva las suyas
    m = ctx.robot.map
    if (not m or m is ctx.cached_map or m.get("map_head_id") not in (None, mid)
            or (LEGACY and "walls" not in getattr(ctx.robot, "_lmap", {"walls": 0}))):
        raise PreCleanError("No se ha empezado a limpiar: aún no se sabe qué zonas prohibidas tiene el robot. "
                            "Prueba otra vez en un momento.")
    merged = [{"points": z["points"], "kind": z["kind"], "name": z.get("name", "")} for z in saved]
    for z in m.get("stored_zones") or []:
        pts = z.get("points_m") or []
        # contra las de TODOS los mapas: al cambiar de mapa, el robot da un instante las del anterior
        if z.get("kind") in ("nogo", "nomop") and len(pts) >= 2 and not any(
                zz.get("kind") == z["kind"] and _zones_match(pts, zz.get("points", [])) for zz in ctx.zones.zones):
            merged.append({"points": pts, "kind": z["kind"], "name": z.get("name", "")})
    result = ctx.robot.command(cmd.set_virwall(
        [{"points": z["points"], "name": z["name"], "id": i,
          "type": cmd.VIRWALL_NOMOP if z["kind"] == "nomop" else cmd.VIRWALL_NOGO}
         for i, z in enumerate(merged, 1)], mid))
    if _unsupported(result):
        print("[reenvío] este robot no admite zonas prohibidas: no se reenvían")
    elif _rejected(result):
        raise PreCleanError("No se ha empezado a limpiar: no se han podido enviar las zonas prohibidas al robot.")
    if _has_clean_zones():           # las de limpieza el robot no las devuelve: si fallan, se limpia igual
        _send_zone_group("cleaning")


def _resend_prefs():
    """Reenvía la potencia, el agua, la mopa, el modo… Lo que el robot no admita se omite."""
    p, failed = ctx.mqtt.prefs, []
    controls = [(key, make(p[key])) for key, options, make in (
        ("fan", cmd.FAN, cmd.fan), ("water", cmd.WATER, cmd.water), ("mop", cmd.MOP, cmd.mop),
        ("mode", cmd.CLEAN_MODES, cmd.select_mode)) if p.get(key) in options]
    controls += [("twice", cmd.twice(bool(p.get("twice")))),
                 ("turbo_carpet", cmd.carpet_turbo(bool(p.get("turbo_carpet"))))]
    for key, control in controls:
        try:
            error = _rejected(ctx.robot.command(control))
        except Exception as e:
            error = str(e)
        if error:
            failed.append(f"{key} ({error})")
    if failed:
        print(f"[reenvío] ajustes que no se han aplicado: {', '.join(failed)}")


def _resend_zones_and_prefs():
    """Antes de arrancar una limpieza, reenvía al robot las zonas prohibidas y los ajustes. Son dos opciones
    independientes, desactivadas de fábrica: algún robot parece ignorarlos en un arranque "en frío" (#27).
    Si fallan las zonas, lanza PreCleanError y no se limpia; si fallan los ajustes, se limpia igual."""
    if ctx.ui_prefs.get("resend_restrictions_before_clean"):
        try:
            _resend_restrictions()
        except PreCleanError as e:
            _note_clean_error(str(e))
            raise
        except Exception as e:
            text = "No se ha empezado a limpiar: no se han podido enviar las zonas prohibidas al robot."
            print(f"[reenvío] {e}")
            _note_clean_error(text)
            raise PreCleanError(text) from e
    if ctx.ui_prefs.get("resend_before_clean"):
        _resend_prefs()


def _note_clean_error(text: str):
    """Se muestra en la cabecera de la web hasta que empiece una limpieza."""
    if ctx.clean_error != text:
        print(f"[limpieza] {text}")
    ctx.clean_error = text


def _clean_zone_control(p: dict) -> dict:
    """Limpiar AHORA una zona dibujada en el mapa (puntos en metros), sin guardarla."""
    if LOCAL_API:
        raise ValueError("este robot no admite limpiar una zona dibujada")
    pts = [(float(x), float(y)) for x, y in p["points"]]
    if not 3 <= len(pts) <= 12 or not all(math.isfinite(v) for pt in pts for v in pt):
        raise ValueError("zona no válida")
    if not _active_map():
        raise ValueError("el robot no tiene un mapa guardado")
    # como la app oficial: antihorario desde arriba a la izquierda, sin nombre y con un ID corto
    if sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) < 0:
        pts.reverse()
    k = min(range(len(pts)), key=lambda i: pts[i][0] - pts[i][1])
    pts = pts[k:] + pts[:k]
    zone = {"points": pts, "type": cmd.AREA_TWICE if p.get("twice") else cmd.AREA_ONE,
            "name": "", "id": 1000 + time.time_ns() // 1_000_000 % 60_000}
    return cmd.set_area([zone], _map_head_id(), top_area_type=3)


AREA_WAIT_S = 6.0       # lo que se espera cada respuesta del robot al preparar una zona
AREA_SETTLE_S = 4.0     # pausa entre la zona y el arranque (la app oficial tarda unos 7 s)
AREA_TRIES = 2          # arranques que se piden, uno cada AREA_WAIT_S, por cada forma de prepararla


async def _until(cond, seconds: float) -> bool:
    end = time.time() + seconds
    while not cond():
        if time.time() > end:
            return False
        await asyncio.sleep(0.1)
    return True


async def _start_zone(control: dict) -> dict:
    """Gen. nueva: elegir el modo Área, mandar la zona, esperar a que el robot la tenga (acuse y
    workMode 35) y arrancarla, comprobando que arranca. NUNCA con start(): limpiaría la casa entera.

    Secuencia de la app oficial con un 8090 (capturas de jul y dic de 2026): 6/4 + get_map(mapa, 5)
    -> workMode 0; get_map(mapa, 2) + set_area -> 35; 6/1 -> 30. El get_map con máscara 2 no es solo
    una lectura: pone el robot en modo Área y carga ESE mapa. Sin él, el robot acusa todo con result 0
    y no se mueve. Si no arranca, se repite partiendo del modo Auto."""
    r = ctx.robot
    mid = control["map_head_id"]
    wm = lambda: r.state.work_mode
    acked = lambda ts: getattr(r, "acks", {}).get("set_area", (0, 0))[0] >= ts
    async with ctx.zone_busy:
        error = "el robot no ha aceptado la zona"
        for way in ("como la app", "desde Auto"):
            if way == "como la app":
                r.command(cmd.select_area_mode())
                await asyncio.sleep(min(1.0, AREA_WAIT_S))
                r.command(cmd.get_map(mid, cmd.MAP_MASK_EDIT))
            else:
                r.command(cmd.select_mode("Auto"))
            await _until(lambda: wm() == 0, AREA_WAIT_S / 2)
            await asyncio.sleep(min(2.0, AREA_WAIT_S))
            before, ts = wm(), time.time()
            r.command(cmd.get_map(mid, cmd.MAP_MASK_AREA))
            r.command(control)
            got = await _until(lambda: acked(ts), AREA_WAIT_S)
            if not await _until(lambda: wm() == cmd.WORKMODE_AREA, AREA_WAIT_S):
                continue
            print(f"[zonas] zona en el robot ({way}, mandada en workMode {before}, {'con' if got else 'sin'} acuse); arrancando")
            await asyncio.sleep(min(AREA_SETTLE_S, AREA_WAIT_S))
            error = "el robot no ha arrancado la zona"
            for i in range(AREA_TRIES):
                if wm() != cmd.WORKMODE_AREA:          # alguien ha mandado otra cosa entretanto
                    break
                res = r.command(cmd.start_area())      # repetirla con la zona en marcha no hace nada
                if isinstance(res, dict) and res.get("ok") is False:
                    break
                await _until(lambda: wm() != cmd.WORKMODE_AREA, AREA_WAIT_S)
                if wm() in (30, 31, 32) or r.state.state in ("cleaning", "paused", "returning"):
                    print(f"[zonas] zona en marcha al intento {i + 1} (workMode {wm()})")
                    return res
            if r.state.state not in ("docked", "idle"):
                break
        print(f"[zonas] {error} (workMode {wm()}, fallo {r.state.fault}, acuse de set_mode: "
              f"{getattr(r, 'acks', {}).get('set_mode')})")
        if r.state.state in ("docked", "idle"):
            r.command(cmd.select_mode(ctx.mqtt.prefs.get("mode") or "Auto"))
        return {"unsupported": True, "error": error}


def _clean_points_control(p: dict) -> dict:
    """Limpiar AHORA alrededor de unos puntos marcados en el mapa (metros)."""
    if LOCAL_API or LEGACY:
        raise ValueError("este robot no admite limpiar por puntos")
    pts = [(float(x), float(y)) for x, y in p["points"]]
    if not 1 <= len(pts) <= 10 or not all(math.isfinite(v) for pt in pts for v in pt):
        raise ValueError("puntos no válidos")
    if not _active_map():
        raise ValueError("el robot no tiene un mapa guardado")
    return cmd.clean_points(pts, _map_head_id())


async def _start_points(control: dict) -> dict:
    """Como la app oficial: get_map(mapa, 3) pone el modo Punto (workMode 14) y la lista de puntos ya
    arranca (7). Se comprueba que arranca; si no, se avisa."""
    r = ctx.robot
    wm = lambda: r.state.work_mode
    async with ctx.zone_busy:
        for _ in range(AREA_TRIES):
            r.command(cmd.get_map(control["mapid"], cmd.MAP_MASK_POINT))
            if not await _until(lambda: wm() == cmd.WORKMODE_POINT, AREA_WAIT_S):
                continue
            await asyncio.sleep(min(AREA_SETTLE_S, AREA_WAIT_S))
            res = r.command(control)
            await _until(lambda: wm() != cmd.WORKMODE_POINT, AREA_WAIT_S)
            if wm() in (7, 9, 12) or r.state.state in ("cleaning", "paused", "returning"):
                print(f"[zonas] limpieza por puntos en marcha (workMode {wm()})")
                return res
        print(f"[zonas] el robot no ha arrancado los puntos (workMode {wm()}, fallo {r.state.fault})")
        r.command(cmd.select_mode(ctx.mqtt.prefs.get("mode") or "Auto"))
        return {"unsupported": True, "error": "el robot no ha arrancado los puntos"}


WORKMODE_MANUAL = 2      # moviéndolo con el mando manual, o parado después de moverlo
MAX_QUIET = 5            # franjas de «No molestar»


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
    if action == "clean_zone":   return _clean_zone_control(p)
    if action == "clean_points": return _clean_points_control(p)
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
    if action == "voice_type":
        if LEGACY or not 0 <= int(p["value"]) <= 20:
            raise ValueError("voz no válida")
        return cmd.voice_type(p["value"])
    if action == "quiet":
        extra = p.get("extra")               # sin él (HA, automatizaciones), las demás franjas se conservan
        return cmd.set_quiet(p["is_open"], p["begin"], p["end"],
                             (ctx.robot.state.quiet_list or [])[1:] if extra is None else extra[:MAX_QUIET - 1])
    # mapa nuevo pendiente (noticeSaveMap): guardar como mapa aparte o descartar. Ambas gen. (#17)
    if action == "pending_map":
        ctx.robot.state.pending_map = False
        return cmd.save_map(is_save=bool(p["save"]))
    # solo gen. legacy (3xxx/4xxx), como en Congatudo: ir a un punto, reiniciar el mapa y
    # mapa persistente
    if action in ("goto", "reset_map", "persistent_map") and not LEGACY:
        raise ValueError(f"'{action}' solo está disponible en los Conga 3xxx/4xxx (backend legacy)")
    if action == "goto":         return {"control": "legacy_goto", "x": float(p["x"]), "y": float(p["y"])}
    if action == "reset_map":    return {"control": "legacy_reset_map"}
    if action == "persistent_map": return {"control": "legacy_persistent_map", "value": bool(p["value"])}
    raise ValueError(f"acción desconocida: {action}")


def _optimistic_state(action: str, p: dict, control: dict | None = None):
    """Refleja en el estado local los ajustes que el robot NO reenvía en report_data,
    para que la interfaz no revierta el control al valor anterior (voz/OTA/no molestar)."""
    s = ctx.robot.state
    if action == "voice":
        vol = p.get("volume")
        s.voice = {"voiceMode": 1 if p.get("on") else 0,
                   "volume": int(vol if vol is not None else (s.voice or {}).get("volume", 10))}
    elif action == "ota":
        s.auto_upgrade = 1 if p.get("value") else 0
        ctx.robot.ota_enforce = s.auto_upgrade      # respeta la elección del usuario en reconexiones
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
        if control and not LEGACY:
            s.quiet_list = [{k: q[k] for k in ("is_open", "begin_time", "end_time")} for q in control["quiet_list"]]
    elif action == "voice_type":
        s.voice_type = int(p["value"])
        _save_prefs()


CALIB_S = 12


async def _calibrate() -> dict:
    """Calibra el robot y espera a que diga que ha terminado (segunda respuesta, ver cmd.calibrate)."""
    r = ctx.robot
    if LEGACY:
        return {"ok": False, "error": "este robot no admite la calibración"}
    if not r.state.online:
        return {"ok": False, "error": "el robot no está conectado"}
    if r.state.charging or r.state.state == "docked":
        return {"ok": False, "error": "saca el robot de la base"}
    if r.state.state != "idle" and r.state.work_mode != WORKMODE_MANUAL:
        return {"ok": False, "error": "el robot está ocupado"}
    r.calib_acks = []
    r.command(cmd.calibrate())
    for _ in range(CALIB_S * 5):
        await asyncio.sleep(0.2)
        bad = [x for x in r.calib_acks if x not in (0, "0") and x is not True]      # ojo: 1 == True
        if bad:
            return {"ok": False, "error": "el robot ha rechazado la calibración"}
        if len(r.calib_acks) >= 2:
            return {"ok": True}
    return {"ok": False, "error": "el robot no ha confirmado la calibración"}


async def broadcast():
    msg = json.dumps({"type": "state", "state": _state_dict()})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


async def broadcast_map():
    # emite si hay mapa real o si el robot se ha quedado sin mapa (no en el arranque sin datos)
    if not ctx.robot.map and not getattr(ctx.robot, "map_empty", False):
        return
    _remember_rooms()                          # cachea los nombres de habitación de este mapa
    ctx.mqtt.publish_map(force=True)               # geometría del mapa por MQTT (cambió el mapa)
    ctx.mqtt.publish_map_image()                   # y como imagen (solo si cambió de verdad)
    msg = json.dumps({"type": "map", "map": _view_map()})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


async def broadcast_pose():
    pose = getattr(ctx.robot, "pose", None)
    if not pose:
        return
    ctx.mqtt.publish_pose()                       # expone x/y/ángulo por MQTT (floorplans externos)
    ctx.mqtt.publish_map()                         # geometría + traza por MQTT (con throttle de 10 s)
    ctx.mqtt.publish_map_image()                   # imagen en vivo si está activada (map_image_interval)
    msg = json.dumps({"type": "pose", "pose": pose,
                      "trail": list(getattr(ctx.robot, "trail", None) or [])})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


def _zones_payload():
    return ctx.zones.for_map(_active_map())   # solo las zonas del mapa activo


async def broadcast_zones():
    msg = json.dumps({"type": "zones", "zones": _zones_payload()})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


async def broadcast_schedules():
    msg = json.dumps({"type": "schedules", "schedules": ctx.schedules.for_map(_active_map())})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


async def broadcast_view():
    msg = json.dumps({"type": "view", "view": ctx.view_settings})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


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
    orders = getattr(ctx.robot, "orders", []) or []
    if active is not None:
        orders = [o for o in orders if o.get("mapid") == active]
    return [_order_to_local(o) for o in orders]


async def broadcast_orders():
    msg = json.dumps({"type": "orders", "orders": _robot_orders_payload()})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


async def broadcast_history():
    msg = json.dumps({"type": "history", "history": ctx.history.list()})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


def _maps_payload() -> dict:
    aid = getattr(ctx.robot.state, "map_head_id", None)
    # si el robot tiene un mapa activo que CA no conoce (y no está borrado), lo re-adopta
    # para que lista y vista no se descuadren del robot.
    if aid is not None and not any(m["id"] == aid for m in ctx.house_maps.maps):
        ctx.house_maps.record_active(aid, getattr(ctx.robot.state, "map_name", None))
    return {"maps": ctx.house_maps.as_list(aid), "active": aid}


def _activate_local(mid):
    """Refleja YA en Clean Assistant el mapa `mid` como activo y pide su mapa COMPLETO
    (con zonas de field 9). El robot confirma el cambio después con su report + mapa."""
    ctx.robot.state.map_head_id = mid
    m = next((x for x in ctx.house_maps.maps if x["id"] == mid), None)
    if m:
        ctx.robot.state.map_name = m.get("alias") or m.get("name")
    ctx.robot.orders = []                        # el nuevo mapa tiene sus propios horarios
    try:
        ctx.robot._diag["orders"] = 0            # forzar re-consulta de getOrder6090 al docked
    except Exception:
        pass

    _request_map(1.5, mid)                       # deja que el robot cargue el nuevo mapa


_tasks: set = set()      # referencia a las tareas sueltas, para que no las recoja el recolector


def _request_map(delay: float, mid=None):
    """Pide al robot su mapa COMPLETO dentro de `delay` segundos (mid: el activo entonces)."""
    async def fetch():
        await asyncio.sleep(delay)
        try:
            ctx.robot.command(cmd.lock_device(ctx.robot.cfg.userid))
            ctx.robot.command(cmd.get_map())
            head = mid or _active_map()
            if head:
                ctx.robot.command(cmd.get_map_all(head))
        except Exception:
            pass
    task = asyncio.create_task(fetch())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def broadcast_maps():
    msg = json.dumps({"type": "maps", **_maps_payload()})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


async def broadcast_link():
    msg = json.dumps({"type": "link", "mode": getattr(ctx.robot, "link", "local")})
    for ws in list(ctx.clients):
        try:
            await ws.send_text(msg)
        except Exception:
            ctx.clients.discard(ws)


LOOP_S = 2


async def _step(name: str, fn):
    """Un paso del bucle. Si falla se registra y el bucle sigue: antes, un solo error lo paraba para
    siempre y dejaban de lanzarse los horarios hasta reiniciar Clean Assistant."""
    try:
        r = fn()
        if asyncio.iscoroutine(r):
            await r
        ctx.loop_errors.pop(name, None)
    except Exception as e:
        if ctx.loop_errors.get(name) != repr(e):       # para no repetirlo cada 2 s
            ctx.loop_errors[name] = repr(e)
            print(f"[bucle] error en «{name}» (sigo): {e!r}")
            print("".join(traceback.format_exception(e)[-4:]).rstrip())


def _sensor_step():
    if ctx.sensor_care.update(ctx.robot.state):      # horas de trabajo para el aviso de sensores
        ctx.mqtt.publish_sensors()
    ctx.mqtt.publish_bag()                           # solo publica si ha cambiado (p. ej. un día más)


async def _loop():
    """Uno por robot: así un navegador lento de uno no retrasa los horarios ni las copias de otro."""
    while True:
        await asyncio.sleep(LOOP_S)
        await _step("robot", lambda: ctx.robot.tick())
        await _step("interfaz", broadcast)
        await _step("mqtt", lambda: ctx.mqtt.publish_state())
        await _step("sensores", _sensor_step)
        if CA_SCHEDULES:
            await _step("horarios", _run_due_schedules_legacy)
        await _step("copias", _backup_step)
        await _step("zonas", _restore_areas_step)
        await _step("planos", _archive_step)


async def _run_due_schedules_legacy():
    """Gen. legacy: CA lanza los horarios a su hora. El robot liga cada horario a un 'plan' de
    habitaciones compartido, que no encaja con los horarios por habitación de CA; así se usa la
    misma limpieza por habitaciones que 'Ejecutar ahora' (validada contra el robot real)."""
    s = ctx.robot.state
    if not s.online or s.state in ("cleaning", "paused", "returning", "mapping"):
        return
    now = datetime.datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    wd_bit = {0: 2, 1: 4, 2: 8, 3: 16, 4: 32, 5: 64, 6: 1}[now.weekday()]   # mismos bits que el robot
    mins = now.hour * 60 + now.minute
    for p in ctx.schedules.for_map(_active_map()):
        if not p.get("enable", True) or ctx.legacy_sched["fired"].get(p.get("id")) == stamp:
            continue
        try:
            due = cmd._daytime(p.get("time", "")) == mins and cmd._weekday(p.get("days") or []) & wd_bit
        except (ValueError, AttributeError):
            continue
        controls = run_controls(p) if due else []
        if not controls:
            continue
        try:
            _resend_zones_and_prefs()
        except PreCleanError:
            return                            # se vuelve a intentar mientras dure este minuto
        ctx.legacy_sched["fired"][p.get("id")] = stamp
        ctx.legacy_sched["last"] = {"ts": time.time(), "name": p.get("name") or "Horario"}
        print(f"[horarios] lanzo '{p.get('name')}' (lo ejecuta Clean Assistant, no el robot)")
        for i, c in enumerate(controls):
            ctx.robot.command(c)
            if i < len(controls) - 1:
                await asyncio.sleep(0.3)      # potencia/agua antes de limpiar (como schedule_run)
        return                                # uno por minuto: el robot ya está ocupado


# ------- auto-provisión LOCAL de la identidad del robot (sin nube ni datos guardados) -------
# El robot revela su identidad en sus propias peticiones (OTA/historial), que el cloud_stub ya
# recibe: DID (cabecera `id:`/JWT), SN y project_type (cuerpo OTA), factory_id (JWT). La MAC se
# saca de la tabla ARP y el userid se acuña del DID (no es un dato del robot: en local CA es la
# "nube" y le asigna el emparejamiento en el BIND_LIST del login). Así una instalación nueva se
# configura sola con solo redirigir los DNS del robot a Clean Assistant. Ver [[cloud_stub]].
# Lo que se va aprendiendo se acumula en ctx.auto_ident.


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
        ctx.mqtt.publish_state()
        ctx.mqtt.publish_map_image()              # al acabar de limpiar vuelve a la imagen base
        if getattr(getattr(ctx.robot, "cfg", None), "project_type", None) in BATTERY_FROM_100:
            ctx.battery_health.use_scale_from_100()
        if ctx.battery_health.update(ctx.robot.state):  # salud de batería: nueva limpieza/carga registrada
            ctx.mqtt.publish_battery()
        if ctx.last_disc_sig is not None:     # guardar o descartar un mapa temporal cambia las habitaciones
            _refresh_discovery_rooms()
        _apply_first_run_defaults()           # instalación nueva: OTA off + vaciado tras limpieza
        _ended = _track_session()             # limpieza terminada
        _fault = _track_faults()              # aviso/error nuevo
        if _ended or _fault:
            asyncio.run_coroutine_threadsafe(broadcast_history(), loop)
        # mapeo nuevo: cuando el robot sale a mapear y luego vuelve a la base, guardar el mapa
        if ctx.new_map["pending"]:
            s = getattr(ctx.robot.state, "state", None)
            # Guardar SOLO cuando el robot está de verdad en la base (docked/charging), NUNCA con
            # "idle": cada modelo reporta un workMode distinto al volver tras mapear y, si no está
            # reconocido, cae en "idle"; enviar setSaveMap antes de acoplar hace que el robot lo
            # ignore y se pierda el mapa. Keyear en "docked" lo arregla para cualquier modelo
            # (issues #9/#10: 6090 workMode=47, 3890, …).
            if s in ("docked", "charging"):
                if ctx.new_map["moved"]:
                    ctx.new_map["pending"] = False
                    ctx.new_map["moved"] = False
                    try:
                        ctx.robot.command(cmd.save_map())     # setSaveMap: conserva el mapa recién creado
                        ctx.robot.state.pending_map = False   # responde también a su noticeSaveMap
                        print("[mapa] mapeo completado -> setSaveMap (guardar mapa nuevo)")
                        # espera el id del mapa nuevo para ponerle el nombre que eligió el usuario
                        ctx.new_map["awaiting"] = True
                    except Exception:
                        pass
            elif s not in ("idle", None):             # mapeando/volviendo: el robot está fuera
                ctx.new_map["moved"] = True

    def on_map():
        if getattr(ctx.robot, "map_empty", False):     # el robot se ha quedado sin mapa
            try:
                os.remove(ctx.map_cache_path)               # no recuperar el mapa viejo al reiniciar
            except OSError:
                pass
        else:
            _save_map()            # persiste el último mapa para verlo tras reiniciar
        asyncio.run_coroutine_threadsafe(broadcast_map(), loop)
        # adopta las zonas creadas en la app de Cecotec (campo 9 del mapa) que no tengamos
        if getattr(ctx.robot, "map", None):
            asyncio.run_coroutine_threadsafe(_reconcile_robot_zones(), loop)
        # recuerda el mapa ACTIVO (id fiable = map_head_id). El nombre se toma del campo 17
        # SOLO si su id coincide con el activo (campo 17/5 sueltos no son fiables tras cambiar).
        _m = getattr(ctx.robot, "map", None) or {}
        _aid = getattr(ctx.robot.state, "map_head_id", None)
        _house = _m.get("house") or {}
        _match = next((mm for mm in _house.get("maps", []) if mm.get("id") == _aid), None)
        if _match:                 # campo 17 coherente con el mapa activo -> nombre y casa fiables
            _chg = ctx.house_maps.record_active(_aid, _match.get("name"), _house.get("name") or "")
        else:                      # dato de casa no fiable: registra solo id/nombre (campo 5)
            _chg = ctx.house_maps.record_active(_aid, _m.get("name"))
        # mapa recién creado: cuando aparece un id NUEVO (no existía al crear), ponle el
        # nombre que eligió el usuario (el nombre que reporta el robot no es fiable).
        if ctx.new_map.get("awaiting") and _aid and _aid not in ctx.new_map.get("known", []):
            ctx.house_maps.rename(_aid, ctx.new_map.get("name") or "")
            if ctx.new_map.get("house"):
                _mm = next((x for x in ctx.house_maps.maps if x["id"] == _aid), None)
                if _mm:
                    _mm["house"] = ctx.new_map["house"]; ctx.house_maps._save()
            ctx.new_map["awaiting"] = False
            _chg = True
        # cachea las habitaciones del mapa activo (para el backup y para restaurarlas si el
        # robot las pierde): id, nombre, tipo de estancia y tipo de suelo.
        if _aid and _m.get("rooms") and not (LEGACY and cmap.making_map(ctx.robot.state)):
            _rooms = [{"id": r["id"], "name": r.get("name"), "type": r.get("type"),
                       "material": r.get("material")}
                      for r in _m["rooms"] if r.get("named", True) and r.get("id") is not None
                      and not r.get("placeholder")]    # sin nombre: no pisan los que se conocían
            if _rooms and ctx.house_maps.set_rooms(_aid, _rooms):
                _chg = True
        # reenvía SOLO si cambió el mapa activo o la lista (evita parpadeo del "Activo")
        _active_changed = (_aid != ctx.last_active_id)
        if _active_changed or _chg:
            ctx.last_active_id = _aid
            asyncio.run_coroutine_threadsafe(broadcast_maps(), loop)
            asyncio.run_coroutine_threadsafe(broadcast_schedules(), loop)   # horarios del nuevo mapa
        if _active_changed:   # al cambiar de mapa activo, refrescar TAMBIÉN zonas y horarios del
            # robot (si no, al crear/activar un mapa se seguían viendo las zonas del anterior).
            asyncio.run_coroutine_threadsafe(broadcast_zones(), loop)
            asyncio.run_coroutine_threadsafe(broadcast_orders(), loop)
        _note_saved_map()
        _refresh_discovery_rooms()            # el mapa trae las habitaciones -> botones de HA

    def on_provision():
        # primer arranque: captura la identidad del robot de la nube y pasa a local
        save_identity(ctx.robot.captured, ctx.identity_path)
        ctx.robot.cfg.apply_identity(ctx.robot.captured)
        print(f"[provision] identidad guardada {ctx.robot.captured}; cambiando a modo local")
        ctx.robot.set_link("local")
        _save_link("local")
        asyncio.run_coroutine_threadsafe(broadcast_link(), loop)

    def _auto_provision(ident: dict, ip: str):
        """Auto-provisión LOCAL (sin nube): acumula la identidad que el robot revela en sus
        peticiones (via cloud_stub) y, cuando tiene los esenciales (DID + SN), completa MAC
        (ARP) + factory_id (por defecto 1003) + userid (acuñado del DID) y configura CA. Solo
        si aún no hay identidad; no toca instalaciones ya configuradas."""
        if MODE != "real" or LEGACY or LOCAL_API or ctx.robot.cfg.configured:
            return
        for k in ("did", "sn", "project_type", "factory_id"):
            if ident.get(k) and not ctx.auto_ident.get(k):
                ctx.auto_ident[k] = ident[k]
        if not ctx.auto_ident.get("did") or not ctx.auto_ident.get("sn"):
            return                              # faltan esenciales; se completa en otra petición
        if ip and not ctx.auto_ident.get("mac"):
            mac = _mac_for_ip(ip)
            if mac:
                ctx.auto_ident["mac"] = mac
        ctx.auto_ident.setdefault("factory_id", "1003")            # estándar Cecotec
        ctx.auto_ident.setdefault("userid", int(ctx.auto_ident["did"]))  # el robot no lo manda: se acuña
        save_identity(ctx.auto_ident, ctx.identity_path)
        ctx.robot.cfg.apply_identity(ctx.auto_ident)
        print("[provision-local] identidad aprendida del propio robot (sin nube); paso a local")
        ctx.robot.set_link("local")
        _save_link("local")
        asyncio.run_coroutine_threadsafe(broadcast_link(), loop)
        try:
            ctx.robot.reconnect()      # re-login con la identidad ya provisionada
        except Exception:
            pass

    def on_orders():
        asyncio.run_coroutine_threadsafe(broadcast_orders(), loop)
        # sincroniza CA <-> robot (importa los del robot que falten, sube los de CA que falten).
        # Legacy: los del robot solo se MUESTRAN; los ejecuta el propio robot y, si se importaran,
        # Clean Assistant los lanzaría también (_run_due_schedules_legacy) -> doble limpieza.
        if not CA_SCHEDULES and _reconcile_schedules():
            asyncio.run_coroutine_threadsafe(broadcast_schedules(), loop)

    def _connect(c: RobotContext):
        """Deja el robot listo para arrancar: su último mapa, su modo de enlace y sus avisos. Los avisos
        llegan desde los hilos del robot, así que cada uno lleva el suyo fijado."""
        # muestra el mapa guardado de la vez anterior aunque el robot aún no haya enviado uno
        if MODE == "real" and getattr(c.robot, "map", None) is None:
            cached = _load_map()
            if cached:
                c.robot.map = c.cached_map = cached
        # sin identidad configurada -> auto-provisión. Vía preferente: LOCAL, aprendiendo la
        # identidad del propio robot de sus peticiones OTA (_auto_provision, sin nube). Arrancamos
        # en cloud como RESERVA (si solo se redirige tcp-cecotec, se captura del relay); en cuanto
        # llega la OTA al cloud_stub, _auto_provision configura CA y cambia a local por su cuenta.
        # (la gen. legacy no necesita provisión: el robot manda su identidad al registrarse; con varios
        # robots no se aprende, podría ser la de otro: hay que importarla)
        if MODE == "real" and not LEGACY and not LOCAL_API and not MULTI and not c.robot.cfg.configured:
            c.robot.link = "cloud"
            print("[provision] primer arranque: aprendo la identidad del robot "
                  "(local por OTA; cloud como reserva)")
        else:
            saved_link = _load_link()      # respeta el último modo elegido (local/cloud)
            if saved_link:
                c.robot.link = saved_link
        c.robot.on_update = _bind(c, on_update)
        c.robot.on_map = _bind(c, on_map)
        c.robot.on_pose = _bind(c, lambda: asyncio.run_coroutine_threadsafe(broadcast_pose(), loop))
        c.robot.on_orders = _bind(c, on_orders)
        if not MULTI:
            c.robot.on_provision = on_provision

    main, robots = contexts[0], [c.robot for c in contexts]
    for c in contexts:
        with c.active():
            _connect(c)
    try:
        if MULTI:              # un solo puerto: cada conexión, al robot que diga ser
            RobotServer(robots, alone=False, ignored=_ignored).start()
        else:
            main.robot.start()
    except Exception as e:
        print(f"[robot] no se pudo arrancar el servidor ({MODE}): {e}")
    # cloud LOCAL: suplanta OTA (para que el robot no dependa de la nube ni actualice firmware)
    # y acepta las subidas de informes de limpieza, que ingerimos en el historial. Requiere
    # redirigir por DNS los dominios de Cecotec a este servidor (ver cloud_stub.py).
    # Solo gen. nueva: la legacy no usa estos servicios TLS (su OTA es HTTP en otros puertos).
    if MODE == "real" and not LEGACY and not LOCAL_API:
        def _on_report(rep, robot):
            with next(c for c in contexts if c.robot is robot).active():
                if _ingest_report(rep):
                    asyncio.run_coroutine_threadsafe(broadcast_history(), loop)
        try:
            LocalCloud(main.robot.cfg.cert_path, main.robot.cfg.key_path, robots,
                       on_report=_on_report, on_identity=_auto_provision, logger=print,
                       alone=not MULTI, ignored=_ignored).start()
        except Exception as e:
            print(f"[cloud-local] no se pudo arrancar: {e}")
    for c in contexts:
        c.mqtt.start()
    print(f"[Clean Assistant] v{app.version} modo={MODE} backend={BACKEND_NAME} "
          f"(hora local UTC{datetime.datetime.now().astimezone().strftime('%z')})")
    if MULTI:
        print(f"[robots] atendidos: el principal{''.join(', ' + c.id for c in contexts[1:])}")
    tasks = []
    for c in contexts:
        with c.active():                     # la tarea se queda con su robot
            tasks.append(asyncio.create_task(_loop()))
    yield
    for task in tasks:
        task.cancel()
    for c in contexts:
        c.mqtt.stop()


app = FastAPI(title="Clean Assistant", version="0.43.3", lifespan=lifespan)

if MULTI:
    from backend.robot_path import RobotPath
    app.add_middleware(RobotPath, contexts=contexts)      # antes que PasswordGate: así queda por dentro

# Contraseña opcional para la interfaz y la API (Docker): ver backend/auth.py. Sin UI_PASSWORD no cambia nada.
_ui_password = env("UI_PASSWORD")
if _ui_password:
    from backend.auth import PasswordGate
    app.add_middleware(PasswordGate, password=_ui_password)
    print("[auth] interfaz y API protegidas con UI_PASSWORD")


@app.get("/api/state")
def get_state():
    return _state_dict()


@app.get("/api/info")
def get_info():
    """Datos para la cabecera/pie de la app: versión real y modelo real del robot (según su
    project_type) — así no quedan hardcodeados en index.html (issue #1, @teosoft0)."""
    try:
        _, model = ctx.mqtt._model_names()
    except Exception:
        model = "Conga"
    return {"version": app.version, "model": model, "name": ctx.ui_prefs["name"],
            "mode": getattr(ctx.robot, "link", "local"),
            "backend": BACKEND_NAME,   # la interfaz oculta lo que no aplica
            "map_image_live": ctx.mqtt.map_image_live,
            "map_image_interval": ctx.mqtt.map_image_live_s,
            "resend_before_clean": ctx.ui_prefs["resend_before_clean"],
            "resend_restrictions_before_clean": ctx.ui_prefs["resend_restrictions_before_clean"],
            "due_days": ctx.ui_prefs["due_days"],
            "lang": ctx.ui_prefs["lang"],
            **({"multi": True} if len(contexts) > 1 else {})}       # la interfaz muestra el selector de robot


if len(contexts) > 1:
    @app.get("/api/robots")
    def get_robots():
        """Los robots de esta instalación, para elegir cuál se maneja: /robots/<id>/ (el principal, sin id)."""
        names = [c.ui_prefs["name"] or c.name or c.mqtt._model_names()[1] for c in contexts]
        if len(set(names)) < len(names):               # si dos se llaman igual, numerados
            names = [f"{n} ({i})" for i, n in enumerate(names, 1)]
        return {"robots": [{"id": c.id, "name": n} for c, n in zip(contexts, names)]}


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
    lang = ctx.ui_prefs.get("lang", "es")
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


def _notify_skipped(entry: dict):
    """Aviso en Home Assistant si una limpieza programada se ha dejado habitaciones; la siguiente que las
    haga todas lo retira. En otro hilo: se llama desde el del robot y la petición puede tardar."""
    if not os.environ.get("SUPERVISOR_TOKEN"):
        return                                   # Docker: queda en la pestaña Actividad
    lang = ctx.ui_prefs.get("lang", "es")
    nid = "clean_assistant_skipped" + (f"_{ctx.id}" if ctx.id else "")
    if entry.get("skipped"):
        what, payload = "create", {
            "notification_id": nid,
            "title": t(lang, "Clean Assistant: habitaciones sin limpiar"),
            "message": t(lang, "«{name}» ha terminado sin limpiar: {rooms}. ¿Había alguna puerta cerrada?")
            .replace("{name}", entry.get("sched") or "").replace("{rooms}", ", ".join(entry["skipped"]))}
    else:
        what, payload = "dismiss", {"notification_id": nid}
    threading.Thread(target=_supervisor_post, daemon=True,
                     args=("/core/api/services/persistent_notification/" + what, payload)).start()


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
        host, dns_hosts = getattr(ctx.robot, "host", ""), []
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
        host = getattr(getattr(ctx.robot, "cfg", None), "cloud_host", "tcp-cecotec.3irobotix.net")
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
            "robot_online": bool(getattr(ctx.robot.state, "online", False)),
            "first_run": not ctx.house_maps.maps,
            "mode": getattr(ctx.robot, "link", "local")}


@app.get("/api/map")
def get_map():
    return _view_map()


@app.post("/api/command")
async def post_command(payload: dict):
    action = payload.get("action")
    if action == "clean_due":                # las habitaciones que tocan, como limpieza normal
        rooms = [r["id"] for r in _due_rooms()]
        if not rooms:
            return {"ok": False, "error": "no hay habitaciones pendientes", "none_due": True}
        action = "clean_rooms"
        payload = {"action": action, "rooms": rooms, "twice": bool(ctx.mqtt.prefs.get("twice"))}
    if action == "calibrate":
        return await _calibrate()
    try:
        control = build(action, payload)
    except (KeyError, ValueError, TypeError) as e:
        return {"ok": False, "error": str(e)}
    if action == "pending_map" and payload.get("save"):
        ctx.backups.make("mapa")             # el mapa nuevo pasa a ser el activo: copia de lo que había
    if action in ("start", "clean_rooms", "clean_all", "clean_zone", "clean_points"):
        try:
            _resend_zones_and_prefs()
        except PreCleanError as e:
            await broadcast()
            return {"ok": False, "code": "pre_clean_failed", "error": str(e)}
    if action in ("clean_zone", "clean_points") and not LEGACY:
        if ctx.zone_busy.locked() or ctx.robot.state.state not in ("docked", "idle"):
            return {"ok": False, "error": "el robot está ocupado"}
        result = await (_start_zone if action == "clean_zone" else _start_points)(control)
    else:
        result = ctx.robot.command(control)
    if isinstance(result, dict) and result.get("unsupported"):
        # el robot no admite este comando: no se refleja como si se hubiera aplicado (ni en el
        # estado local ni en lo publicado en HA), para que la interfaz no muestre un valor que
        # el robot nunca recibió
        return {"ok": False, "error": result.get("error"), "sent": control}
    if action in ("start", "clean_rooms", "clean_all") and _rejected(result):
        return {"ok": False, "code": "command_failed", "error": _rejected(result), "sent": control}
    if action in ("start", "clean_rooms", "clean_all", "clean_zone", "clean_points"):   # lanzada desde CA -> "manual"
        ctx.clean_trigger["ts"] = time.time()
        ctx.clean_trigger["rooms"] = payload.get("rooms", [])
        ctx.zone_clean = {"ts": time.time(), "started": False, "kind": action, "points": [
            [float(x), float(y)] for x, y in payload["points"]]} if action in ("clean_zone", "clean_points") else None
    if action == "pending_map" and payload.get("save"):
        _request_map(3.0)                    # ya no es temporal: volver a leerlo, con sus habitaciones
    if action == "reset_map" and not (isinstance(result, dict) and result.get("ok") is False):
        ctx.house_maps.note_saved(0)         # el robot se queda sin mapa: no hay habitaciones que conservar
    _optimistic_state(action, payload, control)
    ctx.mqtt.note_web_command(action, payload)
    await broadcast()
    return {"ok": True, "sent": control, "result": result}


@app.get("/api/history")
def get_history():
    from conga_core.state import _warn_message
    # avisos guardados antes de que su código estuviera en el diccionario (p. ej. 560 antes de
    # v0.31.0) se quedaron sin texto: se rellena al servirlos
    return {"history": [dict(h, message=_warn_message(h.get("code")))
                        if h.get("kind") == "fault" and not h.get("message") else h
                        for h in ctx.history.list()]}


@app.post("/api/history/clear")
async def clear_history():
    ctx.history.clear()
    await broadcast_history()
    return {"ok": True, "history": []}


@app.get("/api/link")
def get_link():
    return {"mode": getattr(ctx.robot, "link", "local")}


@app.post("/api/link/set")
async def set_link(payload: dict):
    mode = "cloud" if str(payload.get("mode")).lower() == "cloud" else "local"
    ctx.robot.set_link(mode)
    _save_link(mode)
    await broadcast_link()
    return {"ok": True, "mode": mode}


@app.get("/api/view")
def get_view():
    return ctx.view_settings


@app.post("/api/view/set")
async def set_view(payload: dict):
    if "rot" in payload:
        ctx.view_settings["rot"] = int(payload["rot"]) % 4
    if "flip" in payload:
        ctx.view_settings["flip"] = 1 if payload["flip"] else 0
    _save_view()
    await broadcast_view()
    ctx.mqtt.publish_map_image()                  # la imagen del mapa sigue la vista de la interfaz
    return {"ok": True, "view": ctx.view_settings}


@app.get("/api/battery")
def get_battery():
    """Salud de la batería: ciclos, consumo por m²/min, velocidad de carga y salud estimada."""
    return ctx.battery_health.summary()


@app.get("/api/sensors")
def get_sensors():
    """Aviso de limpieza de sensores: horas de trabajo desde el último 'Hecho' (límite 35 h)."""
    return ctx.sensor_care.summary()


@app.post("/api/sensors/reset")
def reset_sensors():
    ctx.sensor_care.reset()
    ctx.mqtt.publish_sensors()
    return {"ok": True, **ctx.sensor_care.summary()}


@app.get("/api/bag")
def get_bag():
    """Recordatorio de cambiar la bolsa de la base: días desde el último cambio y plazo (0 = sin aviso)."""
    return ctx.bag_care.summary()


@app.post("/api/bag/reset")
def reset_bag():
    ctx.bag_care.reset()
    ctx.mqtt.publish_bag()
    return {"ok": True, **ctx.bag_care.summary()}


@app.post("/api/bag/days")
def set_bag_days(payload: dict):
    try:
        ctx.bag_care.set_days(payload.get("value"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "plazo no válido"}
    ctx.mqtt.announce_bag()
    return {"ok": True, **ctx.bag_care.summary()}


@app.post("/api/prefs/name")
def set_name(payload: dict):
    """Nombre del robot en Clean Assistant y en Home Assistant (vacío = el de su modelo)."""
    ctx.ui_prefs["name"] = " ".join(str(payload.get("value") or "").split())[:40]
    _save_prefs()
    if ctx.mqtt.client:
        ctx.mqtt.publish_discovery()
    return {"ok": True, "name": ctx.ui_prefs["name"]}


@app.post("/api/prefs/map_image_live")
async def set_map_image_live(payload: dict):
    """Mapa en vivo como imagen por MQTT (robot + recorrido, como mucho cada map_image_interval
    segundos mientras limpia -- ver set_map_image_interval). OFF por defecto: el mapa base (sin
    robot) se publica siempre, solo cuando cambia."""
    ctx.ui_prefs["map_image_live"] = ctx.mqtt.map_image_live = bool(payload.get("value"))
    _save_prefs()
    ctx.mqtt.publish_map_image(force=True)
    return {"ok": True, "map_image_live": ctx.mqtt.map_image_live}


@app.post("/api/prefs/map_image_interval")
async def set_map_image_interval(payload: dict):
    """Intervalo mínimo (5-30 s) entre imágenes EN VIVO del mapa mientras limpia. El robot puede
    disparar un intento de actualización más a menudo (en cada pose que informa, ver
    broadcast_pose()); este valor solo acota cuán seguido se publica de verdad."""
    ctx.ui_prefs["map_image_interval"] = ctx.mqtt.map_image_live_s = _clamp_map_interval(payload.get("value"))
    _save_prefs()
    return {"ok": True, "map_image_interval": ctx.mqtt.map_image_live_s}


@app.post("/api/firstrun/ack")
async def firstrun_ack():
    """El usuario ya ha visto el aviso de los ajustes cambiados en el primer arranque."""
    _mark_first_run_done(notice=False)
    return {"ok": True}


@app.post("/api/prefs/resend_before_clean")
async def set_resend_before_clean(payload: dict):
    """Reenvía la potencia/agua/mopa/modo al robot justo antes de cada limpieza. OFF por defecto: solo si
    el robot parece ignorar los ajustes guardados en un arranque "en frío"."""
    ctx.ui_prefs["resend_before_clean"] = bool(payload.get("value"))
    _save_prefs()
    return {"ok": True, "resend_before_clean": ctx.ui_prefs["resend_before_clean"]}


@app.post("/api/prefs/resend_restrictions_before_clean")
async def set_resend_restrictions_before_clean(payload: dict):
    """Lo mismo con las zonas prohibidas, sin fregona y de limpieza (ver _resend_restrictions)."""
    ctx.ui_prefs["resend_restrictions_before_clean"] = bool(payload.get("value"))
    ctx.clean_error = None
    _save_prefs()
    return {"ok": True, "resend_restrictions_before_clean": ctx.ui_prefs["resend_restrictions_before_clean"]}


@app.get("/api/rooms/due")
def get_due_rooms():
    """Habitaciones que tocan: las que llevan `days` días o más sin limpiarse (mapa activo)."""
    return {"days": ctx.ui_prefs["due_days"], "rooms": _due_rooms(),
            "map": bool((getattr(ctx.robot, "map", None) or {}).get("rooms"))}


@app.post("/api/prefs/due_days")
async def set_due_days(payload: dict):
    ctx.ui_prefs["due_days"] = clamp_days(payload.get("value"))
    _save_prefs()
    return {"ok": True, **get_due_rooms()}


@app.post("/api/prefs/lang")
async def set_lang(payload: dict):
    """Idioma de los nombres de entidad y opciones que el puente MQTT publica en Home
    Assistant (backend/i18n.py). Lo llama el selector de "idioma de entidades" de la Zona de
    peligro (entityLangSel) -- un ajuste aparte del selector de idioma de la propia interfaz
    web (langSel), que es puramente client-side y no pasa por aquí. Si MQTT está activo, se
    vuelve a publicar el descubrimiento al momento, sin esperar a la próxima reconexión."""
    lang = payload.get("value")
    if lang not in VALID_LANGS:
        return {"ok": False, "error": "idioma no soportado", "lang": ctx.ui_prefs["lang"]}
    ctx.ui_prefs["lang"] = lang
    _save_prefs()
    if ctx.mqtt.client:
        # no basta con publish_discovery(): HA no refresca el nombre de una entidad MQTT ya
        # registrada solo porque cambie el "name" del discovery -- hay que borrarla y
        # recrearla (ver MqttBridge.republish_with_rename).
        ctx.mqtt.republish_with_rename()
    return {"ok": True, "lang": ctx.ui_prefs["lang"]}


@app.get("/api/zones")
def get_zones():
    return {"zones": _zones_payload()}


@app.post("/api/zones/add")
async def zone_add(payload: dict):
    try:
        z = ctx.zones.add(payload["kind"], payload["points"], payload.get("name", ""),
                      mapid=_active_map())          # la zona pertenece al mapa activo
    except (KeyError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    _send_zone_group(ctx.zones.group_of(z["kind"]))
    await broadcast_zones()
    return {"ok": True, "zone": z, "zones": _zones_payload()}


@app.post("/api/zones/delete")
async def zone_delete(payload: dict):
    zid = payload.get("id")
    z = next((x for x in ctx.zones.zones if x["id"] == int(zid)), None)
    ctx.zones.delete(zid)
    if z:
        _send_zone_group(ctx.zones.group_of(z["kind"]))
    await broadcast_zones()
    return {"ok": True, "zones": _zones_payload()}


@app.post("/api/zones/rename")
async def zone_rename(payload: dict):
    z = ctx.zones.rename(payload["id"], payload.get("name", ""))
    if z:
        _send_zone_group(ctx.zones.group_of(z["kind"]))   # el nombre viaja en el comando
    await broadcast_zones()
    return {"ok": True, "zones": _zones_payload()}


@app.post("/api/zones/update")
async def zone_update(payload: dict):
    """Mueve una zona: nuevos puntos (metros) -> reenvía el grupo al robot."""
    z = ctx.zones.update_points(payload["id"], payload.get("points") or [])
    if z:
        _send_zone_group(ctx.zones.group_of(z["kind"]))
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
    m = getattr(ctx.robot, "map", None) or {}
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
               for zz in ctx.zones.zones):
            continue                      # ya la tenemos (en cualquier mapa) -> no re-adoptar
        try:
            ctx.zones.add(kind, [(p[0], p[1]) for p in pts], z.get("name") or "", mapid=active)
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
    if getattr(ctx.robot, "reconnected", False):
        ctx.robot.reconnected = False
        active = _active_map()
        ca_restricted = any(z.get("mapid") == active and z.get("kind") in ("nogo", "nomop")
                            for z in ctx.zones.zones)
        ca_cleaning = any(z.get("mapid") == active and z.get("kind") == "clean"
                          for z in ctx.zones.zones)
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
    return ctx.map_history.listing()


@app.get("/api/maps/history/{map_id}/{version}")
def get_map_version(map_id: int, version: str):
    snapshot = ctx.map_history.get(map_id, version)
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
    try:
        image, _ = render_png(snapshot["map"], view=ctx.view_settings, live=False)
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
    orders = [o for o in (getattr(ctx.robot, "orders", []) or [])
              if int(o.get("mapid", 0) or 0) == mid]
    plans = ctx.schedules.for_map(mid)
    changed = False
    for p in plans:                    # antes se importaban como «Horario <orderid>» (#30)
        if p.get("orderid") and p.get("name") == f"Horario {p['orderid']}":
            hh, mm = (p.get("time") or "0:00").split(":")
            p["name"] = app_order_name(int(hh) * 60 + int(mm))
            ctx.schedules.upsert(p)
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
            ctx.schedules.upsert(plan_from_order(o, mid))
            changed = True
    for p in plans:                                   # CA -> robot (subir los que falten)
        if _plan_key(p) not in okeys and cmd._order_id(p) not in oids:
            ctx.robot.command(ctx.schedules.order_command(p, mid, _rooms_meta()))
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
    ctx.robot.command(cmd.select_map(mid))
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
        ctx.house_maps.rename(payload["id"], payload.get("name", ""))
    if payload.get("house") is not None:
        ctx.house_maps.set_house(payload["id"], payload.get("house", ""))
    await broadcast_maps()
    return {"ok": True, **_maps_payload()}


def _robot_known_map_ids() -> set:
    """Todos los ids de mapa que conocemos del robot: los recordados por CA, los del
    campo 17 del último mapa, y el mapa activo."""
    ids = {m["id"] for m in ctx.house_maps.maps}
    rm = getattr(ctx.robot, "map", None) or {}
    for mm in ((rm.get("house") or {}).get("maps") or []):
        if mm.get("id"):
            ids.add(mm["id"])
    aid = getattr(ctx.robot.state, "map_head_id", None)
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
        wipe = not ctx.house_maps.maps          # por defecto, solo al crear el primer mapa
    if ROBEYE:
        wipe = False                        # el mapa nuevo se añade; los del robot no se tocan
    if wipe:
        ctx.backups.make("borrar")
        ids = _robot_known_map_ids()
        for mid in ids:
            try:
                ctx.robot.command(cmd.delete_map(mid))
            except Exception:
                pass
            ctx.house_maps.remove(mid)          # tombstone + quita de la lista de CA
            ctx.zones.remove_map(mid)
            ctx.schedules.remove_map(mid)
        if ids:
            ctx.robot.state.map_head_id = None
            ctx.robot.state.map_name = None
            ctx.robot.orders = []
            print(f"[mapa] limpieza previa: borrados {len(ids)} mapa(s) antes de mapear")
            await asyncio.sleep(1.0)         # deja que el robot procese los borrados

    ctx.robot.command(cmd.edit_map_info(house, name))
    ctx.robot.command(cmd.start_new_map())
    ctx.new_map["pending"] = True       # al completar el mapeo (volver a base) -> setSaveMap
    ctx.new_map["moved"] = False
    ctx.new_map["awaiting"] = False
    ctx.new_map["name"] = name          # nombre/casa elegidos: se aplican al mapa nuevo al guardarse
    ctx.new_map["house"] = house
    ctx.new_map["known"] = [m["id"] for m in ctx.house_maps.maps]   # ids EXISTENTES: el nuevo será otro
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
    ctx.backups.make("borrar")
    active = getattr(ctx.robot.state, "map_head_id", None)
    others = [m["id"] for m in ctx.house_maps.maps if m["id"] != mid]
    target = others[0] if others else None

    if mid == active and target is not None:
        ctx.robot.command(cmd.select_map(target))     # 1) cambiar a otro mapa ANTES de borrar
        switched = False
        for _ in range(30):                       # espera hasta ~15s a que el robot confirme
            await asyncio.sleep(0.5)
            if getattr(ctx.robot.state, "map_head_id", None) == target:
                switched = True
                break
        ctx.robot.command(cmd.delete_map(mid))        # 2) borrar el mapa (ya no activo)
        if not switched:                          # por si el robot quedó sin mapa: re-activa target
            await asyncio.sleep(1.0)
            ctx.robot.command(cmd.select_map(target))
        _activate_local(target)                   # 3) activa el otro mapa y carga sus datos
    else:
        ctx.robot.command(cmd.delete_map(mid))        # no activo, o el último (robot sin mapa)
        if mid == active:
            ctx.robot.state.map_head_id = None
            ctx.robot.state.map_name = None
            ctx.robot.orders = []

    # borra en Clean Assistant el mapa y SUS zonas y horarios
    ctx.house_maps.remove(mid)
    ctx.zones.remove_map(mid)
    ctx.schedules.remove_map(mid)

    await broadcast_maps()
    await broadcast_zones()
    await broadcast_schedules()
    await broadcast_orders()
    return {"ok": True, **_maps_payload()}


@app.post("/api/maps/wipe")
async def maps_wipe(payload: dict = None):
    """Borra TODOS los mapas del robot y de Clean Assistant (empezar de cero / limpiar
    fantasmas al cambiar de servidor). El robot queda sin mapa; luego se crea uno nuevo."""
    ctx.backups.make("borrar")
    ids = _robot_known_map_ids()
    for mid in ids:
        try:
            ctx.robot.command(cmd.delete_map(mid))
        except Exception:
            pass
        ctx.house_maps.remove(mid)
        ctx.zones.remove_map(mid)
        ctx.schedules.remove_map(mid)
    ctx.robot.state.map_head_id = None
    ctx.robot.state.map_name = None
    ctx.robot.orders = []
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
    ctx.robot.command(cmd.merge_rooms(_map_head_id(), ids))
    return {"ok": True}


@app.post("/api/rooms/split")
async def rooms_split(payload: dict):
    """Separa una habitación con una línea de corte (splitRoom). start/end en metros."""
    ctx.robot.command(cmd.split_room(_map_head_id(), int(payload["room"]),
                                 payload["start"], payload["end"]))
    return {"ok": True}


@app.post("/api/room/update")
async def room_update(payload: dict):
    """Cambia nombre y/o tipo de suelo de una habitación (setPlanData6090, lista completa)."""
    m = getattr(ctx.robot, "map", None)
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
        if r["id"] != rid and r.get("placeholder"):
            name = ""                    # las demás que aún no tienen nombre siguen sin él
        rooms.append({"room_id": r["id"], "room_name": name,
                      "room_type": rtype, "material": material})
    ctx.robot.command(cmd.set_plan_data(_map_head_id(), rooms))
    # reflejo optimista en el mapa cacheado
    for r in m["rooms"]:
        if r["id"] == rid:
            if new_name:
                r["name"] = new_name
                r["named"], r["placeholder"] = True, False
            if new_material is not None:
                r["material"] = cmd._lvl(cmd.MATERIALS, new_material)
            if new_type is not None:
                r["type"] = int(new_type)
    _save_map()
    return {"ok": True}


@app.get("/api/schedules")
def get_schedules():
    return {"schedules": ctx.schedules.for_map(_active_map())}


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
    rooms = (getattr(ctx.robot, "map", None) or {}).get("rooms", [])
    existing_plans = ctx.schedules.for_map(_active_map())
    added_ids = {p.get("from_suggested") for p in existing_plans if p.get("from_suggested")}
    existing_names = {(p.get("name") or "").lower() for p in existing_plans}
    sug = [s for s in suggested_plans(rooms, eco_vacuums=BACKEND_NAME != "legacy")
           if s["id"] not in added_ids and s["name"].lower() not in existing_names]
    return {"suggested": sug}


@app.post("/api/schedules/save")
async def schedule_save(payload: dict):
    plan = payload.get("plan") or payload
    plan.setdefault("mapid", _active_map())      # el horario pertenece al mapa activo
    p = ctx.schedules.upsert(plan)
    ctx.robot.command(ctx.schedules.order_command(p, _map_head_id(), _rooms_meta()))
    await broadcast_schedules()
    ctx.mqtt.publish_discovery()          # añade/refresca el switch del horario en HA
    return {"ok": True, "plan": p, "schedules": ctx.schedules.for_map(_active_map())}


@app.post("/api/schedules/toggle")
async def schedule_toggle(payload: dict):
    p = ctx.schedules.toggle(payload["id"], payload.get("enable", True))
    if p:
        ctx.robot.command(ctx.schedules.order_command(p, _map_head_id(), _rooms_meta()))
        ctx.mqtt.reflect_schedule(p)
    await broadcast_schedules()
    return {"ok": True, "schedules": ctx.schedules.for_map(_active_map())}


@app.post("/api/schedules/delete")
async def schedule_delete(payload: dict):
    p = ctx.schedules.delete(payload["id"])
    if p:
        ctx.robot.command(ctx.schedules.delete_command(p))
        ctx.mqtt.forget_schedule(p["id"])   # retira el switch y el botón "Ejecutar" del horario en HA
    await broadcast_schedules()
    return {"ok": True, "schedules": ctx.schedules.for_map(_active_map())}


@app.post("/api/schedules/run")
async def schedule_run(payload: dict):
    """Ejecuta AHORA las habitaciones de un plan guardado, sin esperar a su hora. Útil para
    lanzar un plan desde Home Assistant (botón "Ejecutar …") o por REST."""
    p = next((x for x in ctx.schedules.plans if x.get("id") == payload.get("id")), None)
    if not p:
        return {"ok": False, "error": "plan no encontrado"}
    controls = run_controls(p)
    if not controls:
        return {"ok": False, "error": "el plan no tiene habitaciones"}
    try:
        _resend_zones_and_prefs()
    except PreCleanError as e:
        await broadcast()
        return {"ok": False, "code": "pre_clean_failed", "error": str(e)}
    result = None
    for i, c in enumerate(controls):
        result = ctx.robot.command(c)
        if i < len(controls) - 1:
            await asyncio.sleep(0.3)          # deja que potencia/agua/mopa lleguen antes de limpiar
    if _rejected(result):                     # la última orden es la de limpiar
        return {"ok": False, "code": "command_failed", "error": _rejected(result)}
    ids = [r["room"] for r in p.get("rooms", []) if r.get("room") is not None]
    ctx.clean_trigger["ts"] = time.time()        # limpieza lanzada desde CA -> "manual"
    ctx.clean_trigger["rooms"] = ids
    await broadcast()
    return {"ok": True, "plan": p["id"], "rooms": ids}


# ---- horarios REALES guardados en el robot (getOrder6090), incluidos los de la app Cecotec ----
@app.get("/api/robot/orders")
def get_robot_orders():
    return {"orders": _robot_orders_payload()}


@app.post("/api/robot/orders/refresh")
async def refresh_robot_orders():
    ctx.robot.query_orders()             # respuesta asíncrona -> llega por WS (broadcast_orders)
    return {"ok": True}


@app.post("/api/robot/orders/toggle")
async def toggle_robot_order(payload: dict):
    """Activa/desactiva un horario guardado en el robot (solo backends que lo permiten: robeye)."""
    if not ROBEYE:
        return {"ok": False, "error": "no disponible en este robot"}
    ctx.robot.command({"control": "robot_order_enable", "orderid": int(payload["orderid"]),
                   "enable": bool(payload.get("enable"))})
    await broadcast_orders()
    return {"ok": True}


@app.post("/api/robot/orders/delete")
async def delete_robot_order(payload: dict):
    ctx.robot.command(cmd.delete_order(payload["orderid"]))
    ctx.robot.query_orders()             # re-consulta para refrescar la lista
    return {"ok": True}


# ---- zonas guardadas en el robot (paredes virtuales del mapa): editar / borrar ----
def _robot_virwall_zones() -> list:
    m = getattr(ctx.robot, "map", None) or {}
    return [z for z in m.get("stored_zones", []) if z.get("kind") in ("nogo", "nomop")]


def _push_robot_zones(zlist):
    """Reescribe TODAS las paredes virtuales del robot (set_virwall reemplaza la lista)."""
    zones = [{"points": [tuple(p) for p in z.get("points_m", [])],
              "type": z.get("type") or cmd.VIRWALL_NOGO,
              "name": z.get("name", ""), "id": i + 1}
             for i, z in enumerate(zlist) if z.get("points_m")]
    ctx.robot.command(cmd.set_virwall(zones, _map_head_id()))


async def _reflect_robot_zones(zlist):
    """Actualiza el mapa cacheado (stored_zones solo virwall) y avisa a la web."""
    m = getattr(ctx.robot, "map", None)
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
    ctx.robot.command(cmd.reset_consumable(key))
    # reflejo optimista (horas de uso -> 0) y re-consulta para confirmar
    try:
        cons = dict(getattr(ctx.robot.state, "consumables", None) or {})
        cons[key] = 0
        ctx.robot.state.consumables = cons
    except Exception:
        pass
    try:
        ctx.robot.command(cmd.query("get_consumables", getattr(ctx.robot.cfg, "userid", 0)))
    except Exception:
        pass
    await broadcast()
    ctx.mqtt.publish_state()
    return {"ok": True}


# ---- exportar / importar la configuración de Clean Assistant (para mover entre servidores) ----
@app.get("/api/config/export")
def config_export():
    """Descarga la configuración de Clean Assistant: mapas (nombres/alias y las HABITACIONES
    de cada mapa: nombre, tipo de estancia y tipo de suelo), zonas (prohibidas, sin fregona
    y de limpieza), horarios y orientación de la vista. Las habitaciones se guardan también
    aquí (además de en el robot) por si quieres pasarlas a otro robot o el robot las pierde."""
    return _config_export(ctx)


def _config_export(c: RobotContext) -> dict:
    return {"clean_assistant_export": 1, "version": app.version, "exported_at": int(time.time()),
            "maps": c.house_maps.maps, "deleted": list(c.house_maps.deleted),
            "zones": c.zones.zones, "schedules": c.schedules.plans, "view": c.view_settings}


@app.post("/api/config/import")
async def config_import(payload: dict):
    """Restaura una configuración exportada (reemplaza la actual). Tras importar, sube al robot
    las zonas y horarios del mapa activo por si el robot (o este servidor) no los tenía."""
    if not payload.get("clean_assistant_export"):
        return {"ok": False, "error": "Archivo no válido (no es una exportación de Clean Assistant)."}
    ctx.backups.make("importar")
    if isinstance(payload.get("maps"), list):
        ctx.house_maps.maps = payload["maps"]
        ctx.house_maps.deleted = set(payload.get("deleted", []) or [])
        ctx.house_maps._save()
    if isinstance(payload.get("zones"), list):
        ctx.zones.zones = payload["zones"]
        ctx.zones._save()
    if isinstance(payload.get("schedules"), list):
        ctx.schedules.plans = payload["schedules"]
        ctx.schedules._save()
    if isinstance(payload.get("view"), dict):
        ctx.view_settings["rot"] = int(payload["view"].get("rot", 0)) % 4
        ctx.view_settings["flip"] = 1 if payload["view"].get("flip") else 0
        _save_view()
    active = _active_map()                 # sube al robot lo del mapa activo (zonas + horarios)
    if active is not None:
        try:
            _send_zone_group("restricted")
            _send_zone_group("cleaning")
            for p in ctx.schedules.for_map(active):
                ctx.robot.command(ctx.schedules.order_command(p, active, _rooms_meta()))
            # restaura nombres/tipo/suelo de habitación en el robot si las del backup coinciden
            # con las del mapa cargado (mismo robot que las perdió). Distinto robot -> ids no
            # coinciden y no se aplica (los datos quedan guardados igualmente en el backup).
            saved = next((m.get("rooms") for m in ctx.house_maps.maps if m["id"] == active), None)
            cur = getattr(ctx.robot, "map", None) or {}
            cur_ids = {r["id"] for r in cur.get("rooms", []) if r.get("named", True)}
            if saved and cur_ids:
                rr = [{"room_id": s["id"], "room_name": s.get("name", ""),
                       "room_type": s.get("type") or 0, "material": s.get("material") or 1}
                      for s in saved if s["id"] in cur_ids]
                if rr:
                    ctx.robot.command(cmd.set_plan_data(_map_head_id(), rr))
        except Exception:
            pass
    await broadcast_maps()
    await broadcast_zones()
    await broadcast_schedules()
    await broadcast_view()
    return {"ok": True, "maps": len(ctx.house_maps.maps),
            "zones": len(ctx.zones.zones), "schedules": len(ctx.schedules.plans)}


# ---- copias automáticas (backend/backups.py) ----
def _backup_step():
    """Copia diaria: se mira una vez por hora."""
    if time.time() - ctx.last_backup_check >= 3600:
        ctx.last_backup_check = time.time()
        if ctx.backups.daily():
            print("[copias] copia diaria de mapas, zonas y horarios hecha")


@app.get("/api/backups")
def get_backups():
    return {"backups": ctx.backups.list()}


@app.post("/api/backups/restore")
async def restore_backup(payload: dict):
    """Restaura una copia automática (igual que importar un archivo exportado)."""
    data = ctx.backups.read(payload.get("name"))
    if data is None:
        return {"ok": False, "error": "copia no encontrada"}
    return await config_import(data)


# ---- informe de diagnóstico, sin datos privados (backend/diag.py) ----
_started = time.time()


def _private_values() -> dict:
    """Valores conocidos que no deben salir en el informe: {valor: marca}. Los de todos los robots,
    porque el registro que lleva es común."""
    out = {}
    for c in contexts:
        with c.active():
            out.update(_private_values_of_robot())
    for cfg in _ignored:                 # el registro nombra también a los que no se atienden
        out.update({str(v): "robot" for v in (cfg.did, cfg.sn, cfg.mac) if v})
    return out


def _private_values_of_robot() -> dict:
    out = {}

    def add(label, *values):
        for v in values:
            if v not in (None, "", 0):
                out[str(v)] = label
    for p in ctx.schedules.plans:
        add("horario", p.get("name"))
    for o in getattr(ctx.robot, "orders", None) or []:
        add("horario", o.get("order_name"))
    for z in ctx.zones.zones + ((getattr(ctx.robot, "map", None) or {}).get("stored_zones") or []):
        add("zona", z.get("name"))
    for m in ctx.house_maps.maps:
        add("mapa", m.get("name"), m.get("alias"), m.get("house"), m.get("house_alias"))
        for r in m.get("rooms") or []:
            add("habitación", r.get("name"))
    for names in ctx.room_cache.values():
        add("habitación", *names.values())
    for r in (getattr(ctx.robot, "map", None) or {}).get("rooms") or []:
        if r.get("named", True) and not r.get("placeholder"):
            add("habitación", r.get("name"))
    s = ctx.robot.state
    add("mapa", s.map_name)
    add("wifi", (s.wifi or {}).get("ssid"))
    c = getattr(ctx.robot, "cfg", None)
    add("robot", *(getattr(c, k, None) for k in ("did", "userid", "sn", "mac", "auth_jwt")))
    add("servidor", env("MQTT_HOST", ""), getattr(ctx.robot, "host", None))
    add("clave", *(env(k, "") for k in ("MQTT_USER", "MQTT_PASS", "MQTT_PASSWORD", "UI_PASSWORD", "TUYA_DEVICE_ID",
                                        "TUYA_LOCAL_KEY", "AUTH_JWT")))
    return out


@app.get("/api/diagnostics")
def get_diagnostics():
    s, m = ctx.robot.state, getattr(ctx.robot, "map", None) or {}
    rooms = m.get("rooms") or []
    unnamed = sum(1 for r in rooms if r.get("placeholder"))
    kinds = [z["kind"] for z in ctx.zones.for_map(_active_map())]
    up = int(time.time() - _started)
    offset = datetime.datetime.now().astimezone().strftime("%z")
    info = {
        "versión": app.version,
        "instalación": "Home Assistant" if os.environ.get("SUPERVISOR_TOKEN") else "Docker / manual",
        "sistema": f"Python {platform.python_version()}, {platform.system()} {platform.machine()}",
        "encendido": f"{up // 3600} h {up % 3600 // 60} min, zona horaria UTC{offset}",
        "robot": f"{get_info()['model']} ({getattr(getattr(ctx.robot, 'cfg', None), 'project_type', '-')})",
        "backend": f"{BACKEND_NAME}, modo {MODE}, enlace {getattr(ctx.robot, 'link', 'local')}",
        "conexión": "conectado" if s.online else "sin conexión",
        "estado": f"{s.state} (workMode {s.work_mode}, batería {s.battery}, fallo {s.fault}, "
                  f"mapa sin guardar: {'sí' if s.pending_map else 'no'})",
        "mapa": (f"{m['bbox'][2]}x{m['bbox'][3]}, {sum(1 for r in rooms if r.get('named', True))} "
                 f"habitaciones ({unnamed} sin nombre), {len(rooms)} segmentos") if m.get("bbox") else "ninguno",
        "mapas guardados": len(ctx.house_maps.maps),
        "zonas": ", ".join(f"{k}: {kinds.count(k)}" for k in sorted(set(kinds))) or "ninguna",
        "horarios": f"{len(ctx.schedules.plans)} en Clean Assistant, "
                    f"{len(getattr(ctx.robot, 'orders', None) or [])} en el robot",
        "MQTT": ("conectado" if getattr(ctx.mqtt, "_mqtt_was_up", False) else "sin conexión")
                if ctx.mqtt.enabled() else "no configurado",
        "errores del bucle": "; ".join(f"{k}: {v}" for k, v in ctx.loop_errors.items()) or "ninguno",
    }
    return {"text": diag.build(info, _private_values())}


@app.get("/api/identity/export")
def identity_export():
    """Descarga los DATOS DE IDENTIDAD del robot (DID, userid, SN, MAC, factory_id,
    project_type). Es la «llave de recuperación»: con ella Clean Assistant puede volver a
    servir al robot en una instalación NUEVA sin pasar por la nube de Cecotec (en local, CA
    responde al login con estos datos; no los aprende del robot). El JWT NO se incluye: se
    genera solo a partir del DID. Son credenciales del robot: guárdalo en lugar seguro."""
    c = ctx.robot.cfg
    if MODE != "real" or not getattr(c, "configured", False):
        return {"ok": False, "error": "Aún no hay una identidad real del robot que exportar."}
    return {"clean_assistant_identity": 1, "version": app.version, "exported_at": int(time.time()),
            "did": c.did, "userid": c.userid, "sn": c.sn, "mac": c.mac,
            "factory_id": c.factory_id, "project_type": c.project_type}


def _is_of_another_robot(ident: dict) -> bool:
    def ids(did, sn, mac):
        return {(k, v) for k, v in (("did", did), ("sn", real_sn(sn)), ("mac", real_mac(mac))) if v}
    me = ctx.robot.cfg
    if me.configured and (ident["did"] != me.did or real_sn(me.sn) and ident.get("sn", me.sn) != me.sn):
        return True
    # tampoco de uno de los que se quedan fuera, salvo en lo que ya era suyo: puede que sobren por repetirlo
    new = ids(ident["did"], ident.get("sn"), ident.get("mac")) - (ids(me.did, me.sn, me.mac) if me.configured else set())
    others = [c.robot.cfg for c in contexts if c.robot is not ctx.robot] + _ignored
    return any(new & ids(o.did, o.sn, o.mac) for o in others)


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
        except (TypeError, ValueError, OverflowError):
            pass
    for k in ("sn", "mac", "factory_id", "project_type"):
        if payload.get(k):
            ident[k] = str(payload[k])
    if not ident.get("did") or not ident.get("userid"):
        return {"ok": False, "error": "La identidad no trae DID/userid válidos."}
    if MULTI and _is_of_another_robot(ident):
        return {"ok": False, "error": "Esa identidad es de otro robot. Con varios robots no se puede cambiar "
                                      "la de uno por la de otro."}
    if MULTI:                 # conserva lo que se le haya añadido (su nombre y su nodo MQTT)
        ident = {**load_identity(ctx.identity_path), **ident}
    save_identity(ident, ctx.identity_path)
    ctx.robot.cfg.apply_identity(ident)
    try:
        ctx.robot.reconnect()      # el robot vuelve a hacer login con la identidad restaurada
    except Exception:
        pass
    return {"ok": True, "did": ident["did"], "userid": ident["userid"]}


@app.websocket("/ws")
async def websocket(ws: WebSocket):
    await ws.accept()
    ctx.clients.add(ws)
    await ws.send_text(json.dumps({"type": "state", "state": _state_dict()}))
    await ws.send_text(json.dumps({"type": "view", "view": ctx.view_settings}))
    await ws.send_text(json.dumps({"type": "link", "mode": getattr(ctx.robot, "link", "local")}))
    if ctx.robot.map or getattr(ctx.robot, "map_empty", False):
        await ws.send_text(json.dumps({"type": "map", "map": _view_map()}))
    await ws.send_text(json.dumps({"type": "zones", "zones": _zones_payload()}))
    if ctx.schedules.plans:
        await ws.send_text(json.dumps({"type": "schedules", "schedules": ctx.schedules.for_map(_active_map())}))
    if getattr(ctx.robot, "orders", None):
        await ws.send_text(json.dumps({"type": "orders", "orders": _robot_orders_payload()}))
    if ctx.house_maps.maps:
        await ws.send_text(json.dumps({"type": "maps", **_maps_payload()}))
    if ctx.history.entries:
        await ws.send_text(json.dumps({"type": "history", "history": ctx.history.list()}))
    try:
        while True:
            await ws.receive_text()   # el cliente no envía; solo mantenemos abierto
    except WebSocketDisconnect:
        ctx.clients.discard(ws)
    except Exception:
        ctx.clients.discard(ws)


def _bind(c: RobotContext, fn):
    """`fn` para llamarla desde otro hilo: con el robot fijado, si hay varios entre los que elegir."""
    return c.bind(fn) if MULTI else fn


def _init_robot(c: RobotContext):
    """Termina de preparar un robot: primer arranque, preferencias guardadas, puente MQTT y copias."""
    bind = partial(_bind, c)                 # para lo que se llama desde los hilos del robot o de MQTT
    c.schedules.project_type = lambda: getattr(getattr(c.robot, "cfg", None), "project_type", None)
    if hasattr(c.robot, "rooms_meta"):
        c.robot.rooms_meta = bind(_rooms_meta)
    _decide_first_run()                      # antes de que el robot cree ficheros de estado
    c.view_settings = _load_view()
    # Actualizaciones automáticas (OTA) OFF por defecto: el robot las reactiva al reconectar, así que
    # se guarda la preferencia y robot.py la reaplica. Solo cambia si el usuario la activa a mano.
    c.robot.ota_enforce = 0
    c.robot.state.auto_upgrade = 0
    _load_prefs()
    _load_room_names()

    # Puente MQTT opcional para Home Assistant (montado sobre el mismo robot). Solo se conecta y
    # publica si MQTT_HOST está definido.
    others = {f"conga_{o.robot.cfg.did}" for o in contexts if o is not c} if MULTI else ()
    c.mqtt = MqttBridge(c.robot, c.schedules, env, bind(_map_head_id), bind(_rooms_meta),
                        persist=bind(_save_prefs), node=_mqtt_nodes.get(c.id), other_uids=others)
    c.mqtt.seed_last_clean(c.history.last_clean())              # m² y tiempo de la última, tras reiniciar
    c.mqtt.held_rooms_provider = bind(_held_rooms)              # con un mapa temporal, las del guardado
    c.mqtt.map_image_live = c.ui_prefs["map_image_live"]        # mapa en vivo como imagen: OFF por defecto
    c.mqtt.map_image_live_s = c.ui_prefs["map_image_interval"]  # intervalo del mapa en vivo, 5-30 s
    c.mqtt.view_provider = lambda: c.view_settings              # la imagen sale con la misma vista que la UI
    c.mqtt.battery_provider = c.battery_health.summary
    c.mqtt.sensors_provider = c.sensor_care.summary
    c.mqtt.sensors_reset = c.sensor_care.reset
    c.mqtt.bag_provider = c.bag_care.summary
    c.mqtt.bag_reset = c.bag_care.reset
    c.mqtt.name_provider = lambda: c.ui_prefs["name"]
    c.mqtt.lang_provider = lambda: c.ui_prefs["lang"]           # idioma de las entidades/opciones en HA
    # restaura fan/water/mop/mode/twice/turbo guardados (si no hay nada guardado, se quedan los
    # DEFAULT_* / "Auto" de siempre)
    c.mqtt.prefs.update(c.loaded_clean_prefs)
    if hasattr(c.robot, "clean_prefs"):
        c.robot.clean_prefs = lambda: c.mqtt.prefs
    c.mqtt.due_provider = bind(lambda: [r["id"] for r in _due_rooms()])   # botón «Limpiar lo que toca» en HA
    c.mqtt.pre_clean_resend = bind(_resend_zones_and_prefs)     # reenvío opcional (resend_before_clean)
    if c is contexts[0]:                     # avisa a HA si se pierde la conexión MQTT: con uno basta
        c.mqtt.ha_notify_provider = bind(_on_mqtt_connectivity_change)
    c.backups = Backups(c.data("backups"), partial(_config_export, c))


for _c in contexts:
    with _c.active():
        _init_robot(_c)
# `robot`, `mqtt` y `backups` quedan también como nombres del módulo, por compatibilidad: son los objetos
# del robot principal (no reasignarlos: cambia sus atributos o crea otro contexto).
mqtt, backups = contexts[0].mqtt, contexts[0].backups


# El frontend (estático) se sirve en la raíz. Debe ir DESPUÉS de las rutas /api y /ws.
app.mount("/", StaticFiles(directory=str(STATIC), html=True), name="frontend")
