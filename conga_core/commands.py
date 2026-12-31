"""Constructores de comandos del Conga 8090 (confirmados por ingeniería inversa).

Cada función devuelve el objeto `control` que viaja hacia el robot dentro de
`{"tag":"sweeper-transmit/to_bind","content": json.dumps(control)}`.
La especificación completa está en el repo de documentación (Conga8090_Protocolo.md).
"""
from __future__ import annotations
import datetime
import hashlib
import time as _time

# ---------------- escalas (nombre visible -> valor del robot) ----------------
FAN = {"Off": 0, "Eco": 1, "Normal": 2, "Turbo": 3}
WATER = {"Off": 10, "Bajo": 11, "Medio": 12, "Alto": 13}
MOP = {"Off": 0, "Estándar": 1, "Fuerte": 2, "Potente": 3}
CLEAN_MODES = {"Auto": 0, "Limpieza completa": 14, "Fregado": 2, "Bordes": 1,
               "Espiral": 5, "Espiral cuadrada": 15, "Punto": 6}
BASE_TYPES = {"Base de carga": 0, "Colector automático": 1}
MATERIALS = {"Suave": 1, "Azulejos": 2, "Madera": 3, "Alfombra": 4}   # tipo de suelo (roomMaterialId)
WEEKDAY_BITS = {"dom": 1, "lun": 2, "mar": 4, "mie": 8, "jue": 16, "vie": 32, "sab": 64}
# tipos de zona (relativos a cada comando)
VIRWALL_NOGO, VIRWALL_NOMOP = 200, 301   # set_virwall: prohibida / sin fregona
AREA_ONE, AREA_TWICE = 200, 201          # set_area: 1 pasada / doble pasada


def _lvl(table, v):
    """Acepta nombre ('Turbo') o valor numérico directo."""
    return table.get(v, v)


# ---------------- zona horaria de los horarios ----------------
# El robot compara la hora de los horarios (day_time) contra SU RELOJ INTERNO. Como Clean
# Assistant pone ese reloj en hora LOCAL al conectar (set_time con la zona horaria local),
# el day_time también va en hora LOCAL: NO se convierte. Verificado en vivo: un horario
# escrito en UTC no disparaba (era pasado); escrito en local dispara a la hora puesta.
# (Antes se convertía a UTC pensando que el robot guardaba en UTC como la nube; eso solo
# es cierto si el reloj está en UTC, p. ej. un contenedor sin zona horaria configurada.)
# day_time = minutos desde medianoche; weekday = máscara de bits (dom=1, lun=2, ... sab=64).
def tz_offset_min() -> int:
    """Minutos que hay que SUMAR a UTC para obtener la hora local (con horario de verano).
    Se usa para el campo `timezone` de set_time (poner el reloj del robot en hora local)."""
    try:
        off = datetime.datetime.now().astimezone().utcoffset()
        return int(off.total_seconds() // 60) if off else 0
    except Exception:
        return 0


def local_to_robot(day_min: int, weekday: int):
    """day_time va en hora local (el reloj del robot está en local vía set_time): identidad."""
    return int(day_min), int(weekday)


def robot_to_local(day_min: int, weekday: int):
    """day_time del robot ya está en hora local: identidad."""
    return int(day_min), int(weekday)


# ---------------- config sugerida según el tipo de suelo (roomMaterialId) ----------------
# La app oficial propone distinta succión/agua/mopa según el suelo. Regla sensata:
#   Alfombra -> solo aspirar (no se friega);  Madera -> suave y poca agua;
#   Azulejos -> fregado fuerte;               Suave -> normal.
FLOOR_DEFAULTS = {
    4: {"fan": "Turbo",  "water": "Off",   "mop": "Off"},       # Alfombra
    3: {"fan": "Eco",    "water": "Bajo",  "mop": "Estándar"},  # Madera
    2: {"fan": "Turbo",  "water": "Alto",  "mop": "Potente"},   # Azulejos
    1: {"fan": "Normal", "water": "Medio", "mop": "Estándar"},  # Suave
}


def floor_defaults(material) -> dict:
    """Config {fan, water, mop} recomendada para un tipo de suelo (1..4)."""
    try:
        m = int(material or 1)
    except (TypeError, ValueError):
        m = 1
    return dict(FLOOR_DEFAULTS.get(m, FLOOR_DEFAULTS[1]))


# ---------------- limpieza (set_mode) ----------------
def start():        return {"control": "set_mode", "mapid": 0, "type": 0, "value": 1}
def pause():        return {"control": "set_mode", "mapid": 0, "type": 2, "value": 2}
def resume():       return {"control": "set_mode", "mapid": 0, "type": 2, "value": 1}
def home():         return {"control": "set_mode", "mapid": 0, "type": 3, "value": 1}
def cancel_home():  return {"control": "set_mode", "mapid": 0, "type": 3, "value": 0}


def select_mode(name: str):
    """Selecciona el TIPO de limpieza (Auto, Fregado, Bordes, Espiral...)."""
    return {"control": "set_mode", "mapid": 0, "type": CLEAN_MODES[name], "value": 4}


MODE_AREA = 6            # modo «Área»: el que usa la app oficial para limpiar una zona dibujada
WORKMODE_AREA = 35       # el robot tiene una zona seleccionada y espera la orden de arrancar


def select_area_mode():
    return {"control": "set_mode", "mapid": 0, "type": MODE_AREA, "value": 4}


def start_area():
    """Arranca la zona seleccionada. OJO: start() (type 0) vuelve a Auto y limpia la casa entera."""
    return {"control": "set_mode", "mapid": 0, "type": MODE_AREA, "value": 1}


def pause_area():
    return {"control": "set_mode", "mapid": 0, "type": MODE_AREA, "value": 2}


WORKMODE_POINT = 14      # modo Punto elegido, esperando los puntos


def clean_points(points, map_id: int, ctrl: int = 1):
    """Modo «Punto» de la app: limpia unos 2 x 2 m alrededor de cada punto (metros). ctrl: 1 iniciar o
    reanudar, 2 pausar; siempre con la lista entera (captura de la app con un 8090, dic 2026)."""
    return {"control": "set_mult_navigation", "ctrl_value": ctrl, "mapid": int(map_id),
            "robotRoute": [{"x": float(x), "y": float(y)} for x, y in points]}


def direct(direction: int, angle: int = 0):
    return {"control": "set_direct", "direction": int(direction), "angle": angle}


# ---------------- habitaciones ----------------
def clean_rooms(room_ids, twice: bool = False):
    return {"control": "setRoomClean", "ctrlValue": 1,
            "roomsID": list(room_ids), "clean_type": 1 if twice else 0}


def calibrate():
    """Calibración de la app oficial (captura con un 8090, dic 2026): fuera de la base, en un suelo
    plano y sin moverlo. Contesta dos veces: al recibirla y, unos 3 s después, al terminar."""
    return {"result": 0, "control": "device_ctrl", "ctrltype": 1, "operation": 1}


def locate():
    return {"result": 0, "control": "device_ctrl", "ctrltype": 3, "operation": 1}


# ---------------- preferencias (set_preference) ----------------
def set_pref(ctrltype: int, value: int):
    return {"control": "set_preference", "ctrltype": int(ctrltype), "value": int(value)}


def fan(level):     return set_pref(1, _lvl(FAN, level))
def water(level):   return set_pref(2, _lvl(WATER, level))
def mop(level):     return set_pref(15, _lvl(MOP, level))
def twice(on):      return set_pref(3, 1 if on else 0)
def carpet_turbo(on): return set_pref(5, 1 if on else 0)
def base_type(name): return set_pref(17, _lvl(BASE_TYPES, name))


# ---------------- autovaciado / voz / OTA / no molestar ----------------
def dust_action():  return {"control": "set_dust_action", "action": 1}
# frecuencia de autovaciado (set_preference ctrltype 16): -1=Nunca, 0=Después de cada
# limpieza, 30/60/90/120 = cada N minutos. Capturado de la app oficial.
def dust_freq(value): return set_pref(16, int(value))
def get_pref(ctrltype): return {"control": "get_preference", "ctrltype": int(ctrltype), "value": 0}


# reset de consumibles (set_consumables). resetType capturado de la app oficial:
# 1=cepillo central, 2=cepillo lateral, 3=filtro, 4=mopa. Pone las horas de uso a 0.
CONSUMABLE_RESET = {"main_brush": 1, "side_brush": 2, "filter": 3, "dishcloth": 4}


def reset_consumable(which) -> dict:
    rt = CONSUMABLE_RESET.get(which, which)
    return {"control": "set_consumables", "resetType": int(rt)}


def set_voice(voice_on: bool, volume: int):
    return {"control": "set_voice", "voiceMode": 1 if voice_on else 0,
            "volume": max(0, min(10, int(volume)))}


def voice_type(n: int):  return {"control": "setVoiceType", "Voice": int(n)}
def set_upgrade(auto):   return {"control": "set_upgrade_config", "auto_upgrade": 1 if auto else 0}


def set_time(epoch: int | None = None, tz_offset_sec: int | None = None):
    """Ajusta el reloj del robot (set_time). time = epoch UTC; timezone = offset local en
    segundos. El robot reconstruye su reloj LOCAL (UTC+offset) y compara los horarios contra él,
    por eso day_time va en hora LOCAL (ver local_to_robot, que es identidad). Con el offset
    correcto los horarios disparan a su hora; si el offset sale 0 (contenedor en UTC sin tzdata)
    el reloj del robot se queda en UTC y los horarios salen a destiempo."""
    if epoch is None:
        epoch = int(_time.time())
    if tz_offset_sec is None:
        tz_offset_sec = tz_offset_min() * 60
    return {"control": "set_time", "timezone": int(tz_offset_sec), "time": int(epoch)}


def set_quiet(is_open: bool, begin_min: int, end_min: int, extra=None):
    """No molestar. `extra`: las demás franjas ({is_open, begin_time, end_time}); se manda siempre la
    lista entera, así que sin ellas el robot se quedaría solo con la primera."""
    wins = [{"is_open": is_open, "begin_time": begin_min, "end_time": end_min}, *(extra or [])]
    return {"control": "set_quiet", "quiet_count": len(wins),
            "quiet_list": [{"quietID": i, "is_open": 1 if w.get("is_open") else 0,
                            "begin_time": int(w["begin_time"]), "end_time": int(w["end_time"])}
                           for i, w in enumerate(wins)]}


# ---------------- consultas de estado ----------------
def query(name: str, userid: int | None = None):
    d = {"control": name}
    if userid is not None:
        d["userid"] = userid
    return d


# ---------------- control de sesión ----------------
def lock_device(userid: int):
    """La app 'toma el control' del robot. Necesario para que el robot envíe el
    mapa bajo demanda estando en base (la app lo manda antes de get_map)."""
    return {"control": "lock_device", "userid": int(userid)}


# ---------------- mapa ----------------
MAP_MASK_AREA, MAP_MASK_POINT, MAP_MASK_EDIT = 2, 3, 5   # ver get_map


def get_map(map_id: int = 0, mask: int = 1):
    """Pide el estado con el map_head_id (igual que la app oficial). OJO: la máscara también cambia el
    modo del robot: 2 = Área (workMode 35), 3 = Punto (14), 5 = volver a reposo (0)."""
    return {"control": "get_map", "mapid": int(map_id), "type": 0, "mask": mask}


def get_map_all(map_id: int):
    """Pide el mapa binario completo (frame syn_no_cache) por su id."""
    return {"control": "getMapAll", "maplist": [{"map_id": int(map_id)}]}


def select_map(map_id: int, op: int = 1):
    """selectMapPlan: op 1 = activar el mapa, op 2 = borrarlo."""
    return {"control": "selectMapPlan", "mapid": int(map_id), "planid": 0, "type": int(op)}


def delete_map(map_id: int):
    """Borra un mapa de la casa (selectMapPlan type=2)."""
    return select_map(map_id, 2)


def edit_map_info(house_name: str, map_name: str, house_id: int | None = None, map_count: int = 10):
    """Fija los nombres antes de mapear (setEditInfoBeforeHand). House_id nuevo = casa nueva."""
    import time
    return {"control": "setEditInfoBeforeHand", "house_name": house_name,
            "House_id": int(house_id or time.time()), "current_map_name": map_name,
            "map_count": map_count}


def start_new_map():
    """Inicia un mapeo nuevo: el robot recorre la casa y crea el mapa (set_mode type=7)."""
    return {"control": "set_mode", "mapid": 0, "type": 7, "value": 1}


def save_map(replace_id: int = 0, is_save: bool = True):
    """Guarda el mapa recién creado tras completar el mapeo (setSaveMap).
    isSave 1 = conservar, 0 = descartar; replaceMapId 0 = mapa nuevo (no reemplaza)."""
    return {"control": "setSaveMap", "replaceMapId": int(replace_id), "isSave": 1 if is_save else 0}


# ---------------- dividir/unir habitaciones ----------------
def merge_rooms(map_id: int, room_ids):
    """Une dos (o más) habitaciones en una (mergeRoom)."""
    return {"control": "mergeRoom", "mapId": int(map_id),
            "roomsId": [int(r) for r in room_ids]}


def split_room(map_id: int, room_id: int, start, end):
    """Separa una habitación con una línea de corte (splitRoom). start/end en METROS."""
    return {"control": "splitRoom", "mapId": int(map_id), "roomId": int(room_id),
            "startX": float(start[0]), "startY": float(start[1]),
            "endX": float(end[0]), "endY": float(end[1])}


# ---------------- zonas (coords en METROS del mapa) ----------------
def _zone(points, ztype, name, zid, area_type=2):
    return {"PointList": [{"PointX": str(x), "PointY": str(y)} for x, y in points],
            "Type": ztype, "name": name, "Count": len(points), "ID": zid,
            "area_type": area_type}


def set_virwall(zones, map_head_id: int):
    """zones: lista de dicts {points:[(x,y)...], type:200|301, name, id}."""
    vw = [_zone(z["points"], z.get("type", VIRWALL_NOGO), z.get("name", ""),
               z.get("id", 0)) for z in zones]
    return {"control": "set_virwall", "VirwallCount": len(vw), "clean_plan_id": 0,
            "virwallList": vw, "map_head_id": int(map_head_id), "area_type": 2}


def set_area(zones, map_head_id: int, top_area_type: int = 2):
    """Zonas de limpieza: type 200 (1 pasada) o 201 (x2). `top_area_type` 2=guardadas
    (persistentes), 3=limpiar ahora (la zona lleva area_type 2 y 1 respectivamente)."""
    za = 1 if top_area_type == 3 else 2
    vw = [_zone(z["points"], z.get("type", AREA_ONE), z.get("name", ""),
               z.get("id", 0), area_type=za) for z in zones]
    return {"control": "set_area", "VirwallCount": len(vw), "clean_plan_id": 0,
            "virwallList": vw, "map_head_id": int(map_head_id),
            "area_type": top_area_type}


# ---------------- horarios (setOrder6090) ----------------
def _daytime(hhmm: str) -> int:
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def _weekday(days) -> int:
    mask = 0
    for d in days:
        mask |= WEEKDAY_BITS.get(str(d).strip().lower()[:3]
                                 .replace("á", "a").replace("é", "e"), 0)
    return mask


def _order_id(plan) -> int:
    if plan.get("orderid"):
        return int(plan["orderid"])
    h = int(hashlib.md5(str(plan.get("id", plan.get("name", ""))).encode()).hexdigest()[:8], 16)
    return 1700000000 + (h % 89999999)


# modo de limpieza de cada habitación en un horario (cleanmode/sweep_mode). En el 8090 "Auto" es 0;
# en el 3890 la app oficial manda 3 para "Auto" y con 0 el robot espera la mopa (fault 522, #14)
ORDER_CLEANMODE = {"CECOTECCRL20S-1001": 3, "CECOTECCRL20S-2001": 3}   # 2001: 3890 Ultra (#30)
# modelos cuyo horario se manda con la forma EXACTA de su app oficial. En el 3890, aun con agua y
# mopa en Off, el horario de CA hacía saltar el 522 («falta la mopa», #14): llevaba campos que su
# app no manda, entre ellos shake_shift (intensidad de la mopa)
ORDER_APP_SHAPE = ("CECOTECCRL20S-1001", "CECOTECCRL20S-2001")


def build_order(plan, map_head_id, rooms_meta=None, enable=None, project_type=None):
    """plan: {id,name,time,days,rooms:[{room,fan,water,mop,twice}]}."""
    rooms_meta = rooms_meta or {}
    mode = ORDER_CLEANMODE.get(project_type, 0)
    room_per = []
    for r in plan.get("rooms", []):
        rid = int(r["room"])
        meta = rooms_meta.get(rid, {})
        room_per.append({
            "material_type": meta.get("material") or 2,
            "room_id": rid, "sweep_mode": mode, "room_name": meta.get("name", ""),
            "waterlevel": _lvl(WATER, r.get("water", "Medio")),
            "windpower": _lvl(FAN, r.get("fan", "Normal")),
            "carpet": 0, "twiceclean": 1 if r.get("twice") else 0,
            "shake_shift": _lvl(MOP, r.get("mop", "Estándar")),
            "cleanmode": mode, "room_type": meta.get("type") or 0,
        })
    en = plan.get("enable", True) if enable is None else enable
    # la hora/días del plan están en LOCAL; el robot los guarda en UTC (como la nube)
    day_time, weekday = local_to_robot(_daytime(plan.get("time", "0:00")),
                                       _weekday(plan.get("days", [])))
    if project_type in ORDER_APP_SHAPE:
        # igual que el setOrder6090 de la app del 3890 (log Cloud+Local de @Here87, 26-oct)
        room_per = [{"room_id": rp["room_id"], "windpower": rp["windpower"], "isDone": False,
                     "room_material": 0, "sweep_mode": mode, "room_name": rp["room_name"],
                     # «sin agua» es 0 en estos modelos: con 10 el robot pide la mopa (522, #14)
                     "waterlevel": 0 if rp["waterlevel"] == WATER["Off"] else rp["waterlevel"],
                     "carpet": 0, "isExpland": False,
                     "twiceclean": rp["twiceclean"], "isExist": False, "cleanmode": mode,
                     "room_type": rp["room_type"]} for rp in room_per]
        return {"control": "setOrder6090", "order": {
            "arealist": plan.get("arealist") or [], "orderid": _order_id(plan),
            "enable": 1 if en else 0, "repeat": 1,
            "weekday": weekday, "mapid": int(map_head_id), "virwallList": plan.get("virwallList") or [],
            "day_time": day_time, "roomPer": room_per, "order_name": plan.get("name", "Plan")}}
    return {"control": "setOrder6090", "order": {
        "orderid": _order_id(plan), "order_name": plan.get("name", "Plan"),
        "enable": 1 if en else 0, "repeat": 1,
        "weekday": weekday,
        "day_time": day_time,
        "mapid": int(map_head_id), "mapName": "Interior",
        "is_global": 0, "clean_type": 0, "arealist": plan.get("arealist") or [],
        "virwallList": plan.get("virwallList") or [],
        "roomPer": room_per}}


def delete_order(orderid): return {"control": "deleteOrder6090", "orderid": int(orderid)}


# modelos SIN orden directa de limpiar habitación: su app oficial lo hace con un horario que empieza
# YA (setOrder6090 con la hora/día actuales y orderid = epoch). Informe de @mactron254 (#12) sobre la
# app del 3890: setRoomClean/3047 existe pero es código muerto (#14).
ROOMS_AS_ORDER = ("CECOTECCRL20S-1001",)


def immediate_order(room_ids, map_head_id, rooms_meta=None, project_type=None, now=None):
    """Limpieza de habitaciones YA como horario de un solo uso (ver ROOMS_AS_ORDER)."""
    # para el minuto SIGUIENTE: el robot dispara el horario al empezar el minuto, y uno puesto para
    # el minuto en curso ya no salta (3890 de @Here87, #14: enviado a las 12:33:01 para las 12:33)
    now = (now or datetime.datetime.now()) + datetime.timedelta(minutes=1)
    days = ["lun", "mar", "mie", "jue", "vie", "sab", "dom"]
    plan = {"orderid": int(_time.time()), "name": "Clean Assistant",
            "time": f"{now.hour}:{now.minute:02d}", "days": [days[now.weekday()]],
            "rooms": [{"room": int(r), "fan": "Normal", "water": "Off", "mop": "Off"}
                      for r in room_ids]}
    order = build_order(plan, map_head_id, rooms_meta, True, project_type)
    order["order"]["repeat"] = 0
    return order


# modelos en los que setRoomClean funciona «a veces»: su app limpia habitaciones ejecutando un plan
# (setRoomCleanPlan, CMD 224 «ejecutar plan de habitaciones»), que va fino. Captura de @zjuanma con
# el 7090 (#15) + informe de @mactron254 (#12).
ROOMS_AS_PLAN = ("CECOTECCRL30V-7003", "CECOTECCRL30V-7004",   # 7004: Conga 7090 IA (#28, @davidbagar)
                 "CECOTECCRL30S-1001",   # 6090: desde el firmware S3.5.32 setRoomClean vuelve a la base (#31)
                 "CECOTECCRL300-1001",   # 4690: con setRoomClean sale y vuelve a la base, como el 6090 (#72)
                 "CECOTECCRL20S-2001")   # 3890 Ultra: sin mopa no ejecuta el horario inmediato (#30)
# modelos que no arrancan un plan con agua si llevan el depósito de solo polvo: aviso 521 (#72)
PLAN_WATER_NEEDS_TANK = ("CECOTECCRL300-1001",)
DUST_BOX_ONLY = 1            # dustBox_type en dos 4690: 0 sin depósito, 1 solo polvo, 3 con agua


def run_plan(room_ids, map_head_id, rooms_meta=None, twice=False, fan=2, water=10, mop=0,
             project_type=None, scrub=False):
    """Limpieza de habitaciones YA como «ejecutar plan» (ver ROOMS_AS_PLAN). fan/water/mop son
    los valores del robot (los últimos set_preference enviados). `scrub`: modo «Fregado» (solo lo usan
    los modelos de ORDER_APP_SHAPE)."""
    plan = {"orderid": int(_time.time()), "name": "Clean Assistant",
            "rooms": [{"room": int(r), "fan": fan, "water": water, "mop": mop, "twice": twice}
                      for r in room_ids]}
    if project_type in ORDER_APP_SHAPE:
        # igual que el setRoomCleanPlan de la app del 3890 Ultra (log Cloud+Local de @gmontojo, #30):
        # sin id, mapa ni hora. Al fregar manda cleanmode 2 y el agua elegida (13 Alto, 11 Bajo; el robot
        # pasa a workMode 36). En los demás modos el agua va a 0: con otra cosa puede pedir la mopa (522)
        mode = CLEAN_MODES["Fregado"] if scrub else ORDER_CLEANMODE.get(project_type, 0)
        water = _lvl(WATER, water)
        level = water if scrub and water != WATER["Off"] else 0
        rooms_meta = rooms_meta or {}
        return {"control": "setRoomCleanPlan", "order": {
            "arealist": [], "orderid": 0, "enable": 0, "repeat": 0, "weekday": 0, "mapid": 0,
            "virwallList": [], "day_time": 0, "roomPer": [
                {"room_id": int(r), "windpower": _lvl(FAN, fan), "isDone": False, "room_material": 0,
                 "sweep_mode": 0, "room_name": rooms_meta.get(int(r), {}).get("name", ""),
                 "waterlevel": level, "carpet": 0, "isExpland": False, "twiceclean": 1 if twice else 0,
                 "isExist": False, "cleanmode": mode, "room_type": 0} for r in room_ids]}}
    order = build_order(plan, map_head_id, rooms_meta, False, project_type)["order"]
    return {"control": "setRoomCleanPlan", "order": order}


# ---------------- config de habitaciones: nombre, categoría y tipo de suelo ----------------
def set_plan_data(map_head_id, rooms, map_name="Interior"):
    """Guarda la config de habitaciones (setPlanData6090). Reemplazo de lista completa.
    rooms: [{room_id, room_name, room_type, material}]. material acepta nombre
    ('Madera') o número (1-4)."""
    info = [{"roomID": int(r["room_id"]), "roomName": r.get("room_name", ""),
             "roomTypeId": int(r.get("room_type") or 0),
             "roomMaterialId": _lvl(MATERIALS, r.get("material", 1)),
             "cleanStatus": int(r.get("clean_status") or 0)}
            for r in rooms]
    return {"control": "setPlanData6090", "mapid": int(map_head_id),
            "mapName": map_name, "roomInfo": info}
