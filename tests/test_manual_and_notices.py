"""El mando manual y las puestas en marcha canceladas no son limpiezas, 2006 no es un error y el sonido se
vuelve a leer tras un reinicio."""
import os, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
D = tempfile.mkdtemp(); os.chdir(D)
os.environ.update(DATA_DIR=D, CONGA_MODE="mock", MQTT_HOST="")
from backend import app as A
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot
from conga_core.state import RobotState

# --- 2006: ni error, ni en la Actividad; otro código desconocido sí ---
s = RobotState()
for code, state in ((0, "cleaning"), (2006, "cleaning"), (2105, "cleaning"), (2000, "error"), (2007, "error")):
    s.update_from_report({"workMode": 36, "chargeStatus": 0, "faultCode": code}); assert s.state == state, code
c, st = A.ctx, A.ctx.robot.state
for code, seen in ((2006, False), (2105, False), (2007, True)):
    st.fault = code; assert bool(A._track_faults()) == seen, code
st.fault = 0

# --- sesiones ---
A.BACKEND_NAME = "new"


def session(wm, seconds, area=0.0, minutes=0):
    st.state, st.work_mode, st.area, st.clean_time, st.cleaning_room = "cleaning", wm, area, minutes, None
    A._track_session()
    if c.session: c.session["start"] -= seconds
    A._track_session()
    st.state = "docked"
    return A._track_session()


assert session(2, 300, minutes=5) is None and c.session is None, "mando manual"
assert session(36, 5, minutes=2) is None, "cancelada enseguida, con el tiempo de la anterior"
assert session(36, 300, minutes=5), "cinco minutos sin m² sí se registra (hay modelos que no los dan)"
assert session(36, 5, area=1.0, minutes=1), "con superficie, siempre"
A.BACKEND_NAME = "legacy"; assert session(2, 300, minutes=5), "en los demás el 2 no es el mando"

# --- sonido: se pide aunque lo demás ya se sepa, hasta que contesta ---
sent = []
r = RealRobot(RobotConfig(), logger=lambda m: None)
r.command = lambda q: sent.append(q["control"]) or {"result": 0}
r.state.auto_upgrade, r.state.collect_freq = 0, 0
for _ in range(9): r._query_startup()
assert sent.count("get_voice") == 4, "sin respuesta, con límite"
r._diag = {"quiet": 0, "info": 0}; sent.clear()
r._query_startup(); r._parse_ack({"control": "get_voice", "voiceMode": 0, "volume": 7}); r._query_startup()
assert sent.count("get_voice") == 1 and r.state.voice == {"voiceMode": 0, "volume": 7}
print("ok")
