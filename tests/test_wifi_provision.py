"""tools/conga_wifi.py: the packet that gives an older Conga its Wi-Fi without the Cecotec app.

Layout checked against `agnoc wlan` (congatudo/agnoc): 5 little-endian words + SSID (32 B) +
password (48 B) + a trailer word = 104 bytes. No robot, no network beyond a local fake server.
"""
import importlib.util
import os
import socket
import struct
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("conga_wifi", os.path.join(ROOT, "tools", "conga_wifi.py"))
cw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cw)

# --- 1. exact packet ---
pkt = cw.build_packet("MyWiFi", "s3cret pass")
assert len(pkt) == 104, len(pkt)
assert struct.unpack("<5I", pkt[:20]) == (0x51589158, 0, 0x65, 0x54, 0)
assert pkt[20:52] == b"MyWiFi".ljust(32, b"\0")
assert pkt[52:100] == b"s3cret pass".ljust(48, b"\0")
assert struct.unpack("<I", pkt[100:104])[0] == 290826
assert 0x54 == len(pkt) - 20, "the length word must match what follows the header"
print("packet layout OK (104 bytes)")

# --- 2. limits: non-ASCII counts in bytes; nothing silently truncated ---
cw.build_packet("a" * 31, "b" * 47)
for bad in (("", "x"), ("a" * 32, "x"), ("ñ" * 16, "x"), ("ok", "p" * 48), ("ok", "ñ" * 24)):
    try:
        cw.build_packet(*bad)
    except ValueError:
        continue
    raise AssertionError(f"should have been refused: {bad!r}")
cw.build_packet("Wi-Fi ñ", "contraseña")      # UTF-8 within the limits is fine
print("limits OK")

# --- 3. send(): to a local fake robot ---
got = []
srv = socket.socket()
srv.bind(("127.0.0.1", 0))
srv.listen(1)


def serve():
    c, _ = srv.accept()
    buf = b""
    while len(buf) < 104:
        buf += c.recv(4096)
    got.append(buf)
    c.sendall(b"\x58\x91\x58\x51" + b"\0" * 16)   # a header-like reply, as a real robot answers
    c.close()


t = threading.Thread(target=serve, daemon=True)
t.start()
reply = cw.send(pkt, "127.0.0.1", srv.getsockname()[1], timeout=5)
t.join(5)
assert got == [pkt], "the robot must receive exactly the packet"
assert reply.startswith(b"\x58\x91\x58\x51"), reply
print("send OK, reply:", reply.hex())

# no reply is not an error (some firmware just reboots its Wi-Fi)
srv2 = socket.socket()
srv2.bind(("127.0.0.1", 0))
srv2.listen(1)
threading.Thread(target=lambda: (srv2.accept()[0].recv(4096), None), daemon=True).start()
assert cw.send(pkt, "127.0.0.1", srv2.getsockname()[1], timeout=0.5) == b""
print("send without reply OK")

# --- 4. parsing `nmcli -t -f SSID,BSSID,SIGNAL device wifi list` (':' of the BSSID escaped) ---
listing = "\n".join([
    r"HomeNet:00\:11\:22\:33\:44\:55:100",
    r"CongaLaser_0A1B2C:02\:00\:00\:00\:00\:01:100",
    r"CONGA_LASER_9999:AA\:BB\:CC\:DD\:EE\:FF:40",
    r"Neighbour:11\:22\:33\:44\:55\:66:60",
])
nets = cw.parse_networks(listing)
assert nets == [("CongaLaser_0A1B2C", "02:00:00:00:00:01", 100), ("CONGA_LASER_9999", "AA:BB:CC:DD:EE:FF", 40)], nets
assert cw.parse_networks("") == []
print("network listing OK")

# --- 5. the chosen BSSID is pinned when joining (a fake AP with the same name can't be used) ---
calls = []
cw.nm = lambda *a: (calls.append(a), "wlan0:wifi" if a[:3] == ("-t", "-f", "DEVICE,TYPE") else "")[1]
cw.subprocess.run = lambda *a, **k: None
cw.join_robot_network("CongaLaser_0A1B2C", "02:00:00:00:00:01")
add = next(c for c in calls if c[:2] == ("connection", "add"))
assert add[add.index("802-11-wireless.bssid") + 1] == "02:00:00:00:00:01"
assert add[add.index("ipv4.method") + 1] == "manual" and "192.168.5.2/24" in add
assert add[add.index("ipv4.never-default") + 1] == "yes", "must not hijack the default route"
print("BSSID pinned, static address, no default route OK")

print("\nALL OK: Wi-Fi provisioning for older Congas")
