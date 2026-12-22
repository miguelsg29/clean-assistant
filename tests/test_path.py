"""Recorrido del robot (campo 6 del mapa) y lock_device periódico mientras limpia."""
import os, struct, sys, zlib
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import map as cmap
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot


def vi(n):
    out = b""
    while True:
        out += bytes([n & 127 | (128 if n > 127 else 0)]); n >>= 7
        if not n:
            return out


ld = lambda f, b: vi(f << 3 | 2) + vi(len(b)) + b
fl = lambda f, x: vi(f << 3 | 5) + struct.pack("<f", x)
g = bytearray(cmap.GRID_W * cmap.GRID_H)
for y in range(380, 420):
    for x in range(380, 420):
        g[y * cmap.GRID_W + x] = 10


def frame(path=None, robot=(1.0, 2.0)):
    pb = ld(4, ld(1, bytes(g))) + ld(8, fl(3, robot[0]) + fl(4, robot[1]) + fl(5, 0.0))
    if path is not None:
        pb += ld(6, vi(8) + vi(7) + b"".join(ld(2, vi(8) + vi(1) + fl(2, x) + fl(3, y)) for x, y in path))
    return b"sweeper-map/robot/syn_no_cache" + zlib.compress(pb)


P = [(0.0, 0.0), (0.5, 0.5), (1.0, 1.5), (1.0, 2.0)]
assert [tuple(p) for p in cmap.decode_map(frame(P))["path"]] == P
assert cmap.decode_map(frame())["path"] is None
assert cmap._parse_path(b"\x12\xff") == [] and cmap._parse_path(os.urandom(200)) is not None

logs, sent = [], []
r = RealRobot(RobotConfig(), logger=logs.append)
r.command = lambda c: sent.append(c["control"]) or {"result": 0}


def feed(**k):
    m = cmap.decode_map(frame(**k)); path = r._take_path(m)
    assert "path" not in m and "path_raw" not in m, "no viaja a la interfaz"
    r._accumulate_trail(m); r._use_path(m, path)


r.state.state = "cleaning"
feed(path=P)
assert r.trail == [list(p) for p in P] and "4 puntos" in logs[-1], (r.trail, logs)
feed(path=P[:2], robot=(3.0, 3.0))                 # trozo suelto: se queda la traza propia, que sigue
assert r.trail == [list(p) for p in P] + [[3.0, 3.0]]
feed(path=[(9.0, 9.0)] * 9, robot=(3.5, 3.0))      # no acaba donde está el robot
assert r.trail[-1] == [3.5, 3.0] and len(r.trail) == 6
r._path_log = r._path_seen = 0; feed(robot=(4.0, 3.0))
assert "no lo trae" in logs[-1] and r.trail[-1] == [4.0, 3.0]
print("OK el recorrido del robot se usa solo si cuadra")

r.tick(); r.tick(); assert sent == ["lock_device", "get_map"], sent
r._path_ask -= r.PATH_S + 1; r.tick(); assert sent[2:] == ["get_map"], sent
r._watch_ts -= 61; r.tick(); assert sent[3:] == ["lock_device"], sent
r.state.state = "docked"; r.tick(); assert len(sent) == 4
r.state.state, r.link = "cleaning", "cloud"; r.tick(); assert len(sent) == 4, "en cloud ya está la app"
print("OK lock_device cada minuto mientras limpia")
