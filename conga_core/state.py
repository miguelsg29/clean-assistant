"""Modelo de estado del robot, derivado del report_data crudo."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Any


# avisos sin importancia fuera de esos rangos: 2006 lo manda un 8090 un segundo al arrancarlo con su botón
# fuera de la base, y sigue como si nada; 2008, al limpiar un punto
NOTICE_FAULTS = {2006, 2008}


def is_notice(code: int) -> bool:
    """faultCode normal del funcionamiento (estación y arranque): ni error ni aviso para el usuario."""
    return 2100 <= code <= 2199 or code in NOTICE_FAULTS


def _is_error_fault(fault) -> bool:
    """faultCode fuera de los avisos normales (ver is_notice) y consumibles (5xx)."""
    try:
        f = int(fault)
    except (TypeError, ValueError):
        return False
    return f != 0 and not is_notice(f) and not (500 <= f <= 599)


# faultCode -> mensaje entendible (en español; el frontend los traduce por su texto). Lista
# capturada de la app de Cecotec del Conga 4690 (issue #6, gracias @teosoft0) + 510 de @serra410.
# 529-605, 2000 y 2114: textos oficiales de las apps 7090/8090/9090 (decompiladas por @mactron254, #12).
WARN_MESSAGES = {
    500: "Láser bloqueado: retira lo que lo obstruya",
    501: "Rueda en el aire: coloca el robot en el suelo",
    502: "Batería baja: carga el robot",
    503: "Coloca el depósito de suciedad y el filtro HEPA",
    504: "Campo magnético fuerte: cambia el robot de sitio",
    505: "Quita obstáculos junto a la base e inténtalo de nuevo",
    506: "Limpia los sensores anticolisión e inténtalo de nuevo",
    507: "Reubicación fallida: elige un recorrido más corto",
    508: "Coloca el robot en el suelo e inícialo",
    509: "Limpia los sensores anticaída y reubica el robot",
    510: "Parachoques atascado o bloqueado",
    511: "No pudo llegar a la base: quita obstáculos alrededor",
    512: "Error al volver a la base",
    513: "No pudo llegar al destino: elige un punto accesible",   # EXCEPTION_NAVIGATE_FAILED (4090)
    514: "Atascado: colócalo en la base de carga",
    515: "Base bloqueada: retira los obstáculos de alrededor",
    516: "Temperatura fuera de rango: espera a que se normalice",
    517: "Actualizando el sistema: inténtalo más tarde",
    518: "Batería baja: espera a que termine de cargar",
    519: "Cepillo central bloqueado: retíralo y límpialo",
    520: "Cepillo lateral bloqueado: quita los obstáculos",
    521: "Coloca bien el depósito de agua",
    522: "Falta la mopa: colócala",
    523: "Revisa el filtro: límpialo y sécalo",
    525: "Depósito de agua bajo",
    526: "La mopa puede necesitar limpieza",
    527: "Depósito de polvo lleno",
    530: "Temperatura de la batería anormal",
    531: "Temperatura de la batería normalizada",
    529: "Instala el depósito de agua 2 en 1 y la mopa",
    533: "Apagado automático: demasiado tiempo en espera",
    534: "Apagado automático: batería por debajo del 15 %",
    550: "Temperatura de la batería anormal",
    551: "Temperatura de la batería normalizada",
    559: "Error al crear el mapa",
    560: "Cepillo lateral anormal: compruébalo y límpialo",
    561: "Sensor de reconocimiento visual anormal",
    562: "Sensor infrarrojo de esquinas anormal",
    563: "Se ha caído el depósito de polvo",
    564: "Se ha caído el depósito de agua 2 en 1",
    565: "Láser bloqueado: retira lo que lo obstruya",
    566: "Se ha caído el depósito de agua",
    567: "Cepillo central: protección por sobrecorriente",
    590: "Estación de autovaciado: acumulación de polvo anormal",
    591: "Estación de autovaciado: acumulación de polvo anormal",
    592: "Estación de autovaciado: acumulación de polvo anormal",
    593: "Estación de autovaciado: acumulación de polvo anormal",
    594: "Estación de autovaciado: acumulación de polvo anormal",
    595: "Estación de autovaciado: acumulación de polvo anormal",
    596: "Estación de autovaciado: acumulación de polvo anormal",
    605: "Agua insuficiente: vibración de la mopa desactivada; añade agua",
    2000: "Vacía el depósito de polvo: lleva mucho tiempo sin limpiarse",
    2003: "Batería demasiado baja para la programación",
    2114: "15 h limpiando sin vaciar: vacía el depósito de polvo",
}


def _warn_message(fault):
    try:
        return WARN_MESSAGES.get(int(fault))
    except (TypeError, ValueError):
        return None


# modelos cuyo `battary` va de 100 (agotada) a 200 (llena), en vez de 0-200. Medido en el 3890 Ultra:
# con la escala 0-200 se apagaba al «50 %» y avisaba de batería baja (502) al «56 %» (#66)
BATTERY_FROM_100 = ("CECOTECCRL20S-2001",)


def battery_pct(raw: int, project_type: str | None = None) -> int:
    pct = raw - 100 if project_type in BATTERY_FROM_100 else int(raw / 2)
    return max(0, min(100, pct))


@dataclass
class RobotState:
    online: bool = False
    state: str = "unknown"          # docked/cleaning/paused/returning/idle/error
    battery: int | None = None      # 0-100 (%)
    charging: bool = False
    fault: int | None = None
    warning: str | None = None      # aviso entendible (p. ej. "Depósito de agua bajo"), o None
    area: float | None = None       # m² limpiados
    clean_time: int | None = None   # minutos
    cleaning_room: int | None = None
    repeat_clean: int | None = None   # repeatClean del report_data: 1 = segunda pasada
    work_mode: int | None = None      # workMode crudo (45 = modo automático de mapa nuevo)
    map_head_id: int | None = None
    map_name: str | None = None
    reported_fan: int | None = None   # campo 8 (cleanPreference) del status: lo que el robot dice
                                      # de la succión (escala del robot, 0-3)
    reported_water: int | None = None # campo 12 (waterLevel) del status, si lo trae
    dust_box: int | None = None       # dustBox_type del report_data: depósito que lleva (ver commands.DUST_BOX_ONLY)
    # ajustes reflejados (lo que sabemos del robot)
    quiet: dict | None = None       # {is_open, begin_time, end_time}: la primera franja
    quiet_list: list | None = None  # todas las franjas (la app oficial permite varias)
    voice_type: int | None = None   # voz/idioma elegido (setVoiceType)
    voice: dict | None = None       # {voiceMode, volume}
    consumables: dict | None = None
    auto_upgrade: int | None = None
    collect_freq: int | None = None   # frecuencia autovaciado: -1=Nunca, 0=tras cada limpieza, N=min
    base_type: str | None = None      # "Base de carga" | "Colector automático" (preferencia local)
    # solo gen. legacy (3xxx/4xxx): mapa nuevo pendiente de guardar, mapa persistente, WiFi
    pending_map: bool | None = None
    persistent_map: bool | None = None
    wifi: dict | None = None          # {ssid, ip}

    def update_from_report(self, data: dict[str, Any], project_type: str | None = None) -> "RobotState":
        """Actualiza desde el `data` de un report_data. El modelo decide la escala de la batería."""
        self.online = True
        # algunos mensajes traen solo parte del estado (p. ej. sin chargeStatus o sin workMode): lo
        # que no viene se conserva. Si no, el estado saltaba de «limpiando»/«en la base» a
        # «inactivo» cada pocos segundos (3890 Ultra en Cloud + Local, #30)
        if "workMode" not in data and "chargeStatus" not in data:
            return self._update_rest(data, project_type)
        mode = data["workMode"] if "workMode" in data else self.work_mode
        if "chargeStatus" in data:
            self.charging = data["chargeStatus"] == 1
        charge = 1 if self.charging else 0
        if "faultCode" in data:
            self.fault = data["faultCode"]
            self.warning = _warn_message(self.fault)
        fault = self.fault
        self.work_mode = mode

        if charge == 1:
            st = "docked"
        elif mode in (5, 47, 32, 27, 38, 12):   # 47: el 6090 vuelve a la base tras mapear (issue #10, @SitoSt);
            # 32/27/38/12: vuelve tras una zona, bordes, fregado o puntos (misma tabla que los Conga 4xxx)
            st = "returning"
        elif mode in (37, 4, 31, 26, 9):   # 4: pausa con el botón físico en el 3890 (#14, @nmantonio);
            # 31/26/9: zona, bordes y puntos en pausa
            st = "paused"
        elif mode == 45:
            # modo automático de mapa nuevo: usa el MISMO workMode para mapear y para la
            # primera limpieza. Si ya está sobre una habitación, está limpiando; si no, mapeando.
            st = "cleaning" if data.get("cleaning_roomId", self.cleaning_room) else "mapping"
        elif mode in (36, 10, 2, 1, 30, 25, 20, 7):   # 10: el 6090 lo usa a mitad de limpieza (issue #9,
            # @Nitrosito); 30/25/20/7: zona, bordes, espiral y puntos
            st = "cleaning"
        else:
            st = "idle"
        if _is_error_fault(fault):
            st = "error"
        self.state = st
        return self._update_rest(data, project_type)

    def _update_rest(self, data: dict[str, Any], project_type: str | None = None) -> "RobotState":
        self.online = True
        bat = data.get("battary")
        if isinstance(bat, int):
            self.battery = battery_pct(bat, project_type)
        cs = data.get("cleanSize")                # cleanSize viene en centésimas de m² (1506 = 15,06 m²)
        if cs is not None:
            self.area = round(cs / 100.0, 2)
        self.clean_time = data.get("cleanTime", self.clean_time)   # cleanTime ya está en minutos
        self.cleaning_room = data.get("cleaning_roomId", self.cleaning_room)
        self.repeat_clean = data.get("repeatClean", self.repeat_clean)
        self.dust_box = data.get("dustBox_type", self.dust_box)
        if data.get("map_head_id"):
            self.map_head_id = data["map_head_id"]
        if data.get("current_map_name"):
            self.map_name = data["current_map_name"]
        return self

    def to_dict(self) -> dict:
        return asdict(self)
