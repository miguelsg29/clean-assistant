"""Give an older Conga (3xxx/4xxx, e.g. 3090 / 3490 / 4090) its Wi-Fi without the Cecotec app.

The official app ("Conga 4000" ...) needs the manufacturer's cloud even just to pair, and that
login is no longer reliable. The robot itself is paired over its own access point, with no cloud:
when it is in pairing mode it opens an OPEN network called ``CongaLaser_XXXXXX``; a computer that
joins it can send the Wi-Fi name and password to 192.168.5.1:6008 over TCP. This script does
exactly that (same protocol as ``agnoc wlan`` from github.com/congatudo/agnoc, which is where the
packet layout comes from). Standard library only.

Usage (Linux with NetworkManager; run it from a terminal on the computer you will use):

    python tools/conga_wifi.py            # finds the robot's network, joins it, sends, comes back
    python tools/conga_wifi.py --manual   # you already joined CongaLaser_* yourself (any OS)

Before you start:
  * Put the robot in pairing mode. A robot that was just reset (or whose battery was just
    replaced) already is; otherwise hold the Home button until it beeps.
  * The robot only has **2.4 GHz** Wi-Fi: give it a 2.4 GHz network (not a mixed 2.4/5 GHz name
    with band steering).
  * The name and password travel **unencrypted** over the robot's open network: do it with
    nobody around. The script lists the networks it finds (with their BSSID) and asks you to
    pick yours before it sends anything, and it pins that BSSID when it connects, so a fake
    "CongaLaser_*" network can't take your password by mere name.
  * ``--manual``: if your computer doesn't get an address from the robot, give it a static one
    (192.168.5.2/24, no gateway). With NetworkManager the script does this for you; the DHCP of the
    robot's network did not complete reliably on a real 4090.

The password is asked with a hidden prompt (never a command-line argument). Afterwards the robot
reboots its Wi-Fi and joins your network; then follow "Older Congas" in the README.
"""
from __future__ import annotations

import argparse
import getpass
import re
import socket
import struct
import subprocess
import sys
import time

AP_RE = re.compile(r"conga[_ ]?laser", re.I)
HOST, PORT = "192.168.5.1", 6008
HEADER_WORDS = (0x51589158, 0, 0x65, 0x54, 0)   # 0x54 = 84 = length of what follows
TRAILER = 290826
SSID_MAX, PASS_MAX = 31, 47                      # 32 / 48-byte fields, zero-terminated
PROFILE = "conga-provision"


def build_packet(ssid: str, password: str) -> bytes:
    """104 bytes, little-endian: 5-word header + SSID (32 B) + password (48 B) + trailer word."""
    s, p = ssid.encode(), password.encode()
    if not s or len(s) > SSID_MAX:
        raise ValueError(f"the Wi-Fi name must be 1 to {SSID_MAX} bytes")
    if len(p) > PASS_MAX:
        raise ValueError(f"the password can be at most {PASS_MAX} bytes (limit of the robot's protocol)")
    return (struct.pack("<5I", *HEADER_WORDS) + s.ljust(32, b"\0") + p.ljust(48, b"\0")
            + struct.pack("<I", TRAILER))


def send(packet: bytes, host: str = HOST, port: int = PORT, timeout: float = 10.0) -> bytes:
    """Send the packet and return the robot's reply (b"" if it sent none)."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(packet)
        try:
            return sock.recv(256)
        except socket.timeout:
            return b""


# ---------- NetworkManager helpers (Linux) ----------
def nm(*args: str) -> str:
    r = subprocess.run(["nmcli", *args], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"nmcli {' '.join(args)} -> {r.returncode}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def parse_networks(listing: str) -> list[tuple[str, str, int]]:
    """Robot networks in `nmcli -t -f SSID,BSSID,SIGNAL device wifi list`: [(ssid, bssid, signal)]."""
    found = []
    for line in listing.splitlines():
        m = re.match(r"^(.*?):((?:[0-9A-Fa-f]{2}\\:){5}[0-9A-Fa-f]{2}):(\d+)$", line)
        if m and AP_RE.search(m.group(1)):
            found.append((m.group(1), m.group(2).replace("\\:", ":"), int(m.group(3))))
    return sorted(found, key=lambda f: -f[2])


def wifi_device() -> str:
    for line in nm("-t", "-f", "DEVICE,TYPE", "device").splitlines():
        dev, _, kind = line.partition(":")
        if kind == "wifi":
            return dev
    raise RuntimeError("no Wi-Fi interface found")


def active_wifi() -> str | None:
    for line in nm("-t", "-f", "NAME,TYPE", "connection", "show", "--active").splitlines():
        name, _, kind = line.rpartition(":")
        if kind == "802-11-wireless":
            return name
    return None


def pick_robot_network(wait: int = 90) -> tuple[str, str]:
    end = time.time() + wait
    while time.time() < end:
        found = parse_networks(nm("-t", "-f", "SSID,BSSID,SIGNAL", "device", "wifi", "list", "--rescan", "yes"))
        if found:
            for i, (ssid, bssid, signal) in enumerate(found, 1):
                print(f"  {i}) {ssid}  BSSID {bssid}  signal {signal}")
            pick = input("Number of YOUR robot's network (Enter = cancel): ").strip()
            if not pick.isdigit() or not 1 <= int(pick) <= len(found):
                sys.exit("Cancelled: nothing was sent.")
            return found[int(pick) - 1][:2]
        time.sleep(2)
    sys.exit("No CongaLaser_* network found. Is the robot in pairing mode? (hold Home until it beeps)")


def join_robot_network(ssid: str, bssid: str) -> None:
    """Join the robot's open network with a static address (no DHCP) and no default route."""
    subprocess.run(["nmcli", "connection", "delete", PROFILE], capture_output=True)
    nm("connection", "add", "type", "wifi", "ifname", wifi_device(), "con-name", PROFILE, "ssid", ssid,
       "802-11-wireless.bssid", bssid, "connection.autoconnect", "no", "ipv4.method", "manual",
       "ipv4.addresses", "192.168.5.2/24", "ipv4.never-default", "yes", "ipv6.method", "disabled")
    nm("--wait", "30", "connection", "up", PROFILE)


def cleanup(previous: str | None) -> None:
    subprocess.run(["nmcli", "connection", "delete", PROFILE], capture_output=True)
    if previous:
        subprocess.run(["nmcli", "connection", "up", previous], capture_output=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--manual", action="store_true", help="you already joined the robot's network yourself")
    ap.add_argument("--host", default=HOST, help=argparse.SUPPRESS)
    ap.add_argument("--port", type=int, default=PORT, help=argparse.SUPPRESS)
    args = ap.parse_args()

    ssid = input("Name of your 2.4 GHz Wi-Fi: ").strip()
    password = getpass.getpass("Its password (hidden): ")
    try:
        packet = build_packet(ssid, password)
    except ValueError as e:
        sys.exit(str(e))

    if args.manual:
        reply = send(packet, args.host, args.port)
    else:
        previous = active_wifi()
        try:
            robot_ssid, robot_bssid = pick_robot_network()
            print(f"Joining {robot_ssid} ({robot_bssid}) ...")
            join_robot_network(robot_ssid, robot_bssid)
            time.sleep(2)
            reply = send(packet, args.host, args.port)
        except RuntimeError as e:
            sys.exit(str(e))
        finally:
            cleanup(previous)
    print("Robot reply:", reply.hex() if reply else "(none; look at whether it restarts its Wi-Fi)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
