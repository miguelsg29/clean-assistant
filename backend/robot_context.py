"""Estado de UN robot en Clean Assistant.

Lo que antes eran variables globales de backend/app.py (almacenes, sesión de limpieza, mapeo en
curso, preferencias, puente MQTT…) vive aquí, agrupado por robot. Con un solo robot, `ctx` en app.py es
su contexto, sobre DATA_DIR y con los mismos ficheros de siempre.

Con varios (#48), cada uno tiene su contexto y `ctx` es un `CurrentRobot`: el del robot para el que se
está trabajando. Lo fijan la dirección de cada petición web y, en los avisos que llegan desde los hilos
del robot o de MQTT, `RobotContext.bind`. Si nadie lo ha fijado, falla: elegir uno por defecto acabaría
mandando a un robot las órdenes de otro.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import os
import re
import traceback
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Optional

from backend.bag import BagCare
from backend.battery import BatteryHealth
from backend.due import DAYS_DEFAULT
from backend.history import HistoryStore
from backend.map_history import MapHistory
from backend.maps import MapStore
from backend.schedules import ScheduleStore
from backend.sensors import SensorCare
from backend.zones import ZoneStore
from conga_core.config import real_sn


def _default_ui_prefs() -> dict:
    # preferencias propias de Clean Assistant (no del robot): se aplican al puente MQTT al crearlo.
    # "lang": idioma de las entidades/opciones que el puente MQTT publica en HA (backend/i18n.py).
    # Es el selector de "idioma de entidades" de la Zona de peligro (entityLangSel), NO el selector
    # de idioma de la propia interfaz web (langSel, puramente client-side) -- el front llama a
    # /api/prefs/lang cuando el usuario lo cambia ahí.
    return {"map_image_live": False, "map_image_interval": 30,
            "resend_before_clean": False, "resend_restrictions_before_clean": False,
            "due_days": DAYS_DEFAULT, "lang": "es", "name": ""}


def robot_data_dir(base: str, sn) -> str:
    """Carpeta de un robot que no es el principal: <base>/robots/<SN>. El principal sigue en `base`.
    Va por SN porque es lo que se suele saber de un robot desde su primer login; el DID puede llegar después.
    Solo calcula la ruta. El SN lo dice el propio robot, así que se rechaza lo que no pueda ser uno."""
    sn = real_sn(sn)
    if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z_-]{3,63}", sn):
        raise ValueError("SN no válido para una carpeta de datos")
    return os.path.join(base, "robots", sn)


@dataclass(eq=False)
class RobotContext:
    robot: Any          # RealRobot, LegacyRobot, RobEyeRobot, TuyaRobot o MockRobot
    data_dir: str       # carpeta de sus datos (la del principal, DATA_DIR)
    id: str = ""        # su nombre en la web, /robots/<id>/ (el principal no lleva)
    name: str = ""

    # almacenes persistentes: se crean en __post_init__, cada uno con su fichero en data_dir
    zones: ZoneStore = field(init=False)              # zonas de Clean Assistant
    schedules: ScheduleStore = field(init=False)      # horarios
    house_maps: MapStore = field(init=False)          # mapas de la casa vistos (para listar/cambiar)
    map_history: MapHistory = field(init=False)       # versiones anteriores de los planos
    history: HistoryStore = field(init=False)         # registro de actividad (historial de limpiezas)
    battery_health: BatteryHealth = field(init=False)   # ciclos, consumo, carga y salud
    bag_care: BagCare = field(init=False)             # recordatorio de cambiar la bolsa de la base
    sensor_care: SensorCare = field(init=False)       # aviso de limpiar sensores cada 35 h de trabajo
    # puente MQTT (MqttBridge): lo crea app.py después de cargar las preferencias
    mqtt: Any = None
    # copias automáticas (Backups): las crea app.py, con la exportación de este robot
    backups: Any = None
    last_backup_check: float = 0.0       # última vez que se miró si tocaba la copia diaria

    clients: set = field(default_factory=set)           # navegadores conectados a este robot (WebSocket)
    loop_errors: dict = field(default_factory=dict)     # paso del bucle -> último error registrado

    # seguimiento de un mapeo nuevo en curso: al volver a la base tras mapear -> setSaveMap
    new_map: dict = field(default_factory=lambda: {"pending": False, "moved": False})
    cached_map: Any = None          # mapa leído del disco al arrancar, hasta que el robot mande el suyo
    map_changed: float = 0.0        # último cambio del mapa aún sin mirar para el historial (0 = ninguno)
    last_active_id: Any = None      # último mapa activo difundido (para no reenviar en cada frame)
    last_disc_sig: Any = None       # habitaciones del último descubrimiento MQTT publicado (ver on_map)
    session: Optional[dict] = None  # sesión de limpieza en curso (para el historial)
    clean_trigger: dict = field(default_factory=lambda: {"ts": 0.0, "rooms": []})   # última orden de limpieza lanzada desde CA
    # gen. legacy: horarios que lanza CA a su hora (id del plan -> minuto lanzado; último lanzado)
    legacy_sched: dict = field(default_factory=lambda: {"fired": {}, "last": None})
    clean_error: Optional[str] = None    # por qué no se ha empezado la última limpieza pedida
    last_fault: Any = None          # último faultCode registrado en el historial (para no repetir)

    # limpieza de una zona dibujada en curso: al volver a la base se reenvían las zonas guardadas
    zone_clean: Optional[dict] = None
    zone_busy: asyncio.Lock = field(default_factory=asyncio.Lock)   # preparando una zona: solo una a la vez

    first_run: dict = field(default_factory=dict)       # primer arranque: lo resuelve app.py al importar
    view_settings: dict = field(default_factory=dict)   # orientación del mapa (view.json): la carga app.py
    ui_prefs: dict = field(default_factory=_default_ui_prefs)
    # sombra de "próxima limpieza" leída de prefs.json antes de que exista el puente MQTT (ver app.py)
    loaded_clean_prefs: dict = field(default_factory=dict)
    # nombres de habitación POR MAPA: {map_id(str): {room_id(str): nombre}} (room_names.json)
    room_cache: dict = field(default_factory=dict)
    # identidad que el robot va revelando en sus peticiones (auto-provisión local)
    auto_ident: dict = field(default_factory=dict)

    def __post_init__(self):
        self.zones = ZoneStore(self.data("zones.json"))
        self.schedules = ScheduleStore(self.data("schedules.json"))
        self.house_maps = MapStore(self.data("maps.json"))
        self.map_history = MapHistory(self.data("map_history.json"))
        self.history = HistoryStore(self.data("history.json"))
        self.battery_health = BatteryHealth(self.data("battery_health.json"))
        self.sensor_care = SensorCare(self.data("sensor_care.json"))
        self.bag_care = BagCare(self.data("bag_care.json"))

    @contextlib.contextmanager
    def active(self):
        """Dentro, `ctx` es este robot (también en las tareas y corrutinas que se lancen desde ahí)."""
        token = _current.set(self)
        try:
            yield self
        finally:
            _current.reset(token)

    def bind(self, fn):
        """`fn`, pero trabajando siempre para este robot. Para lo que se llama desde otros hilos."""
        if inspect.iscoroutinefunction(fn):
            raise TypeError("bind no vale para corrutinas: se ejecutan después, ya sin su robot")

        @functools.wraps(fn)
        def bound(*args, **kw):
            with self.active():
                return fn(*args, **kw)
        return bound

    def data(self, name: str) -> str:
        return os.path.join(self.data_dir, name)

    # ficheros propios de app.py (los almacenes ya llevan el suyo)
    @property
    def identity_path(self) -> str:
        return self.data("identity.json")

    @property
    def firstrun_path(self) -> str:
        return self.data("firstrun.json")

    @property
    def view_path(self) -> str:
        return self.data("view.json")

    @property
    def prefs_path(self) -> str:
        return self.data("prefs.json")

    @property
    def map_cache_path(self) -> str:
        return self.data("map_cache.json")

    @property
    def link_path(self) -> str:
        return self.data("link.json")

    @property
    def room_names_path(self) -> str:
        return self.data("room_names.json")


_current: ContextVar[RobotContext] = ContextVar("robot")


class MissingRobot(RuntimeError):
    """Se ha usado `ctx` sin saber para qué robot."""
    count = 0


class CurrentRobot:
    """`ctx` cuando hay varios robots: se comporta como el RobotContext activo en cada momento."""

    def __getattr__(self, name):
        return getattr(self._now(), name)

    def __setattr__(self, name, value):
        setattr(self._now(), name, value)

    def _now(self) -> RobotContext:
        c = _current.get(None)
        if c is None:
            MissingRobot.count += 1
            # se escribe aquí: hay quien llama a los avisos del robot dentro de un `except: pass`
            print("[robots] FALLO: no se sabe para qué robot es esto; no se hace\n"
                  + "".join(traceback.format_stack(limit=6)[:-2]).rstrip())
            raise MissingRobot("no se sabe para qué robot es esto")
        return c
