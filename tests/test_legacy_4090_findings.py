"""Hallazgos en un Conga 4090 real (05423): fin de limpieza en workMode 11, aviso 513 y zonas
prohibidas que el robot descarta sin avisar. Robot simulado; ver docs/conga-4090.md."""
import os, sys, threading, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend import i18n
from conga_core import commands as cmd
from conga_core.config import RobotConfig
from conga_core.legacy import robot as LR
from conga_core.state import _is_error_fault, _warn_message

ok = 0
def check(name, cond):
    global ok
    assert cond, f"FALLO: {name}"
    ok += 1

# --- workMode 11: limpieza acabada y cargando en la base ---
check("11 cargando -> docked", LR.legacy_state(0, 11, True, 2101) == "docked")
check("11 sin cargar -> sigue cleaning", LR.legacy_state(0, 11, False, 0) == "cleaning")
check("1 con el bit de carga -> cleaning, como antes", LR.legacy_state(0, 1, True, 0) == "cleaning")
check("volviendo no cambia", LR.legacy_state(0, 10, False, 2102) == "returning")
check("un error manda sobre el 11", LR.legacy_state(1, 11, True, 0) == "error")

r = LR.LegacyRobot(RobotConfig(), logger=lambda m: None)
r._apply_status({3: [11], 4: [116], 5: [1], 6: [0], 7: [2101], 10: [56], 11: [4356]})
check("estado completo: docked", r.state.state == "docked" and r.state.charging)
check("conserva área y tiempo", (r.state.area, r.state.clean_time) == (43.56, 56))

# --- aviso 513 ---
msg = _warn_message(513)
check("513 tiene texto", bool(msg))
check("513 es aviso, no error", not _is_error_fault(513))
for lang in ("en", "pt", "fr", "pl", "de", "it", "nl", "ca"):
    check(f"513 traducido a {lang}", i18n.t(lang, msg) != msg)

# --- zonas prohibidas: el robot responde OK pero solo guarda `cap` ---
def push(n, cap=10, map_answers=True):
    """Usa los _send_recv/_wake reales. Como en _handle, la respuesta del mapa despierta a quien
    espera ANTES de que las zonas nuevas estén en _lmap."""
    logs, sent, stored = [], [], []
    bot = LR.LegacyRobot(RobotConfig(), logger=logs.append)
    bot._lmap = {"head": {"map_head_id": 77}, "walls": {"areas": []}}
    bot._wait_for = lambda cond, timeout: LR.LegacyRobot._wait_for(cond, min(timeout, 1.0))
    def answer(op):
        time.sleep(0.05)
        bot._wake(op.replace("_REQ", "_RSP"))
        if op == "DEVICE_MAPID_GET_GLOBAL_INFO_REQ":
            time.sleep(0.2)
            bot._lmap["walls"] = {"areas": list(stored)}
    def send(op, fields):
        sent.append(op)
        if op == "DEVICE_MAPID_SET_AREA_RESTRICTED_INFO_REQ":
            stored[:] = [{"id": a[1], "points": [(p[1], p[2]) for p in a[4]]}
                         for a in fields[4] if a[4]][:cap]
        if map_answers or op != "DEVICE_MAPID_GET_GLOBAL_INFO_REQ":
            threading.Thread(target=answer, args=(op,), daemon=True).start()
        return {"result": 0}
    bot._send = send
    zones = [{"points": [(i, 0), (i + .5, 0), (i + .5, .5), (i, .5)], "type": cmd.VIRWALL_NOGO,
              "name": "", "id": i + 1} for i in range(n)]
    bot._set_walls(cmd.set_virwall(zones, 77))
    return [m for m in logs if "zonas prohibidas" in m], sent

warn, sent = push(10)
check("10 zonas: sin aviso", not warn)
check("se envían y se relee el mapa", sent == ["DEVICE_MAPID_SET_AREA_RESTRICTED_INFO_REQ",
                                               "DEVICE_MAPID_GET_GLOBAL_INFO_REQ"])
warn, _ = push(11)
check("11 zonas: avisa de que hay 10 de 11", len(warn) == 1 and "10 de 11" in warn[0])
check("un robot sin ese límite no avisa", not push(15, cap=99)[0])
check("sin respuesta del mapa no se afirma nada", not push(11, map_answers=False)[0])
check("borrarlas todas no avisa", not push(0)[0])

print(f"OK legacy 4090 ({ok} comprobaciones)")
