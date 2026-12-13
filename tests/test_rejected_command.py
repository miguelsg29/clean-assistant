"""Un comando que el robot no admite no se refleja en el estado local ni en lo publicado en HA."""
import asyncio, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.update({"DATA_DIR": tempfile.mkdtemp(), "MQTT_HOST": ""})
from backend import app as A

ok = 0
def check(c, msg):
    global ok
    assert c, msg
    ok += 1

sent = []
A.robot.command = lambda control: sent.append(control) or {
    "ok": False, "unsupported": True, "error": "'set_preference' no soportado (legacy)"}
before = dict(A.mqtt.prefs)
res = asyncio.run(A.post_command({"action": "mop", "value": "Fuerte"}))
check(sent, "el comando sí llega al robot")
check(res["ok"] is False and "no soportado" in res["error"], res)
check(A.mqtt.prefs == before, f"las preferencias no cambian: {A.mqtt.prefs} vs {before}")

# un comando soportado sigue reflejándose como antes
A.robot.command = lambda control: {"result": 0}
res = asyncio.run(A.post_command({"action": "mop", "value": "Fuerte"}))
check(res["ok"] is True and A.mqtt.prefs["mop"] == "Fuerte", "comando aceptado: se refleja")

# fallo que NO es «no soportado» (p. ej. robot sin conexión): se mantiene el comportamiento
A.robot.command = lambda control: {"ok": False, "error": "robot no conectado"}
res = asyncio.run(A.post_command({"action": "fan", "value": "Turbo"}))
check(res["ok"] is True and A.mqtt.prefs["fan"] == "Turbo", "otros fallos: sin cambios de comportamiento")
print(f"ok ({ok} comprobaciones)")
