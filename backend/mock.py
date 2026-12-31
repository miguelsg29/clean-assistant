"""Robot simulado — permite desarrollar y ver Clean Assistant sin un Conga real.

Implementa la misma interfaz que tendrá el robot real (`command()` + `tick()` +
`.state`), así que el backend no distingue entre mock y robot físico.
"""
from __future__ import annotations
import time
from conga_core.state import RobotState


class MockRobot:
    def __init__(self):
        self.state = RobotState(
            online=True, state="docked", battery=99, charging=True,
            map_head_id=1700000000, map_name="Interior",
            quiet={"is_open": 1, "begin_time": 1350, "end_time": 420},   # 22:30-07:00
            voice={"voiceMode": 1, "volume": 7},
            consumables={"main_brush": 74, "side_brush": 68, "filter": 22, "dishcloth": 81},
            auto_upgrade=0,
        )
        self.on_update = None      # interfaz común con RealRobot (sin uso en el mock)
        self.on_map = None
        self.on_pose = None
        self.on_orders = None
        self.map = None            # el mock no tiene mapa real -> se usa sample_map()
        self.pose = None
        self.orders = []           # el mock no tiene horarios reales del robot
        self.link = "local"        # modo de enlace (sin efecto en el mock)
        self.captured = {}
        self.on_provision = None
        self._provisioned = True    # el mock no auto-provisiona

    def start(self):
        pass                       # el mock no arranca ningún servidor

    def query_orders(self):
        pass                       # el mock no tiene horarios reales que leer

    def set_link(self, mode):
        self.link = "cloud" if str(mode).lower() == "cloud" else "local"

    # --- recibe el objeto `control` ya construido y simula su efecto ---
    def command(self, control: dict) -> dict:
        c = control.get("control")
        st = self.state
        self.__dict__.setdefault("acks", {})[c] = (time.time(), 0)
        if c == "set_mode":
            t, v = control.get("type"), control.get("value")
            if v == 4:
                st.work_mode = 35 if t == 6 else 0     # seleccionar modo, no cambia estado
                self._zone = False
                self._area_map = None
            elif (t, v) == (6, 1):         # zona dibujada: solo si la hay seleccionada
                if st.work_mode == 35 and getattr(self, "_zone", False):
                    st.work_mode = 30
                    self._go("cleaning")
            elif (t, v) == (0, 1) or (t, v) == (2, 1):
                self._go("cleaning")
            elif (t, v) == (2, 2):
                self._go("paused")
            elif (t, v) == (3, 1):
                self._go("returning")
            elif (t, v) == (3, 0):
                self._go("cleaning")
        elif c == "set_area" and control.get("area_type") == 3:
            # solo vale si antes se cargó ese mapa en modo Área (capturas del 8090)
            self._zone = getattr(self, "_area_map", None) == control.get("map_head_id")
            st.work_mode = 35
        elif c == "set_mult_navigation":
            if control["ctrl_value"] == 1 and st.work_mode in (14, 9):
                st.work_mode = 7
                self._go("cleaning")
            elif control["ctrl_value"] == 2 and st.work_mode == 7:
                st.work_mode = 9
                self._go("paused")
        elif c == "get_map" and control.get("mask") in (2, 3, 5):
            st.work_mode = {2: 35, 3: 14, 5: 0}[control["mask"]]
            self._area_map = control["mapid"] if control["mask"] == 2 else None
        elif c == "setRoomClean":
            self._go("cleaning")
        elif c == "set_quiet":
            q = (control.get("quiet_list") or [{}])[0]
            st.quiet = {k: q.get(k) for k in ("is_open", "begin_time", "end_time")}
        elif c == "set_voice":
            st.voice = {"voiceMode": control.get("voiceMode"), "volume": control.get("volume")}
        elif c == "set_upgrade_config":
            st.auto_upgrade = control.get("auto_upgrade")
        # set_preference, set_dust_action, set_virwall, set_area, setOrder6090...
        # se aceptan (result:0) sin efecto visible en el mock.
        return {"result": 0}

    def _go(self, s: str):
        self.state.state = s
        self.state.charging = (s == "docked")

    # --- avance del tiempo (lo llama el backend cada par de segundos) ---
    def tick(self) -> RobotState:
        st = self.state
        if st.state == "cleaning":
            st.charging = False
            if st.battery:
                st.battery = max(0, st.battery - 1)
            st.area = round((st.area or 0) + 0.6, 1)
            st.clean_time = (st.clean_time or 0) + 1
            if st.battery == 0:
                self._go("returning")
        elif st.state == "returning":
            self._go("docked")
        elif st.state == "docked":
            st.charging = True
            if st.battery is not None and st.battery < 100:
                st.battery += 1
            st.area = None
            st.clean_time = None
        return st
