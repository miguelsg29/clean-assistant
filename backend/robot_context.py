"""Estado de UN robot en Clean Assistant.

Lo que antes eran variables globales de backend/app.py (almacenes, sesión de limpieza, mapeo en
curso, preferencias, puente MQTT…) vive aquí, agrupado por robot. Hoy hay un solo robot por
instalación y app.py crea un único contexto (`ctx`) sobre DATA_DIR, con los mismos ficheros de
siempre. Es el primer paso para poder atender varios robots en una instalación (#48): cada uno
tendrá su contexto, con sus datos y su puente MQTT.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional

from backend.battery import BatteryHealth
from backend.due import DAYS_DEFAULT
from backend.history import HistoryStore
from backend.maps import MapStore
from backend.schedules import ScheduleStore
from backend.sensors import SensorCare
from backend.zones import ZoneStore


def _default_ui_prefs() -> dict:
    # preferencias propias de Clean Assistant (no del robot): se aplican al puente MQTT al crearlo.
    # "lang": idioma de las entidades/opciones que el puente MQTT publica en HA (backend/i18n.py).
    # Es el selector de "idioma de entidades" de la Zona de peligro (entityLangSel), NO el selector
    # de idioma de la propia interfaz web (langSel, puramente client-side) -- el front llama a
    # /api/prefs/lang cuando el usuario lo cambia ahí.
    return {"map_image_live": False, "map_image_interval": 30,
            "resend_before_clean": False, "due_days": DAYS_DEFAULT, "lang": "es"}


@dataclass(eq=False)
class RobotContext:
    robot: Any          # RealRobot, LegacyRobot, RobEyeRobot, TuyaRobot o MockRobot
    data_dir: str       # carpeta de sus datos (hoy, DATA_DIR)

    # almacenes persistentes: se crean en __post_init__, cada uno con su fichero en data_dir
    zones: ZoneStore = field(init=False)              # zonas de Clean Assistant
    schedules: ScheduleStore = field(init=False)      # horarios
    house_maps: MapStore = field(init=False)          # mapas de la casa vistos (para listar/cambiar)
    history: HistoryStore = field(init=False)         # registro de actividad (historial de limpiezas)
    battery_health: BatteryHealth = field(init=False)   # ciclos, consumo, carga y salud
    sensor_care: SensorCare = field(init=False)       # aviso de limpiar sensores cada 35 h de trabajo
    # puente MQTT (MqttBridge): lo crea app.py después de cargar las preferencias
    mqtt: Any = None

    # seguimiento de un mapeo nuevo en curso: al volver a la base tras mapear -> setSaveMap
    new_map: dict = field(default_factory=lambda: {"pending": False, "moved": False})
    last_active_id: Any = None      # último mapa activo difundido (para no reenviar en cada frame)
    last_disc_sig: Any = None       # habitaciones del último descubrimiento MQTT publicado (ver on_map)
    session: Optional[dict] = None  # sesión de limpieza en curso (para el historial)
    clean_trigger: dict = field(default_factory=lambda: {"ts": 0.0, "rooms": []})   # última orden de limpieza lanzada desde CA
    # gen. legacy: horarios que lanza CA a su hora (id del plan -> minuto lanzado; último lanzado)
    legacy_sched: dict = field(default_factory=lambda: {"fired": {}, "last": None})
    last_fault: Any = None          # último faultCode registrado en el historial (para no repetir)

    # limpieza de una zona dibujada en curso: al volver a la base se reenvían las zonas guardadas
    zone_clean: Optional[dict] = None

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
        self.history = HistoryStore(self.data("history.json"))
        self.battery_health = BatteryHealth(self.data("battery_health.json"))
        self.sensor_care = SensorCare(self.data("sensor_care.json"))

    def data(self, name: str) -> str:
        return os.path.join(self.data_dir, name)

    # ficheros propios de app.py (los almacenes ya llevan el suyo)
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
