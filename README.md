**English** · [Español](README.es.md)

# Clean Assistant

A **local, no-cloud** app to manage the **Cecotec Conga 8090 Ultra** — and other Conga
models on the same **3irobotix** platform (**4690 / 6090 / 7090 / 9090 / 3890** confirmed by
users), Tuya-based Congas such as the **8290** (experimental), and now other brands too: the
**Rowenta X-plorer Serie 80** (experimental). Live map,
per-room cleaning, zones, schedules, history and every
setting, in its own polished web interface, **available in 9 languages** (Spanish, English,
German, Italian, French, Portuguese, Dutch, Catalan, Polish).
In the spirit of Valetudo/Congatudo, but for the 8000 generation (which uses TLS +
WebSocket + JSON + Protobuf, not supported by those projects).

> **Model compatibility:** these Congas use the **3irobotix** platform. Some newer models
> (e.g. the **8290 / Immortal** line) are **Tuya-based**: they're supported by a new
> **experimental `tuya` backend** (no map yet) — see [Tuya-based Congas](#tuya-based-congas-8290--tuya-backend-experimental).
> Older Congas (**3090 / 3490 / 4090 / 5090**) use a different 3irobotix protocol: they're supported
> by an **experimental `legacy` backend** — see [Older Congas](#older-congas-3090--3490--4090--5090--legacy-backend-experimental).
> **Rowenta X-plorer Serie 80** (RobArt RobEye platform): **experimental `robeye` backend** — see
> [Rowenta X-plorer Serie 80](#rowenta-x-plorer-serie-80--robeye-backend-experimental).

> Built on the reverse engineering from the documentation repo:
> [conga_8090_mqtt_bridge](https://github.com/miguelsg29/conga_8090_mqtt_bridge).

![Clean Assistant — live map and controls](panel.png)

## 🔌 100% local — independent of Cecotec's cloud

This is the goal of the project: **your robot keeps working even if Cecotec shuts down
its servers.** Clean Assistant impersonates **all** the services the robot looks for on
the internet, redirecting them via DNS to your server:

- **Control** (port 9090, WSS): commands, map, status, zones and schedules.
- **OTA** (port 8001): on boot, the robot asks "is there new firmware and where are the
  services?". Clean Assistant answers "no update" and hands it a directory pointing back
  to itself. This is the **key** piece of the boot: without it the robot doesn't know
  where to connect. (Also, automatic updates are **disabled by default**, so the robot
  doesn't download firmware on its own.)
- **History** (ports 8002/8006): the robot uploads a report for each cleaning; Clean
  Assistant accepts them and pours them into its **history** (date, time, m², duration).

And best of all: **you don't need the cloud, not even the first time.** On a fresh
install, Clean Assistant **learns the robot's own identity** (serial number, model,
identifier…) from the requests it makes right after booting, gets the MAC from the
network and self-configures. You can also export that identity as a **"recovery key"**
to restore it on another server.

## Home Assistant install (quick)

The recommended way to use Clean Assistant. It opens from HA's sidebar, with no separate
login.

> Since **Home Assistant 2026.2**, "Add-ons" are now called **"Apps"**. I use the new
> term; if your Home Assistant is older, it's exactly the same thing as "Add-ons".

1. **Add this repository** to your Home Assistant. One click:

   [![Add repository to your Home Assistant instance](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fmiguelsg29%2Fclean-assistant)

   Or manually: in Home Assistant, **Settings → Apps → App Store → ⋮ menu (top right) →
   Repositories**, paste `https://github.com/miguelsg29/clean-assistant` and click
   **Add**.
2. **Install "Clean Assistant"** from the App Store (if it doesn't show up, refresh with
   ⋮ → Reload) and open it.
3. **Redirect the robot to Home Assistant** with a DNS server (AdGuard Home, Pi-hole or
   your router). For full independence, make **all** these domains point to the **Home
   Assistant IP**:
   ```
   tcp-cecotec.3irobotix.net     (control)
   cecotec-ota.3irobotix.net     (OTA)
   eu-ota.3irobotix.net          (OTA)
   web-eu.3irobotix.net          (history)
   web-cecotec.3irobotix.net     (history)
   ```
   Then **restart the robot** (power cut) so it reconnects there. *(The first-run wizard
   shows you these instructions with the IP already detected and a live indicator of
   whether the robot connects.)*
4. **Start the app.** You don't need to fill in the robot's IDs: they
   **self-configure** by learning the robot's own identity.
5. Open **Clean Assistant** in the sidebar: you'll see the **real map** and all the
   controls. 🎉
6. *(Optional)* **Entities in Home Assistant (MQTT):** if you have the **Mosquitto
   broker** app, Clean Assistant picks up host/user/password **automatically**. A
   **Conga** device (named after your real model — 8090 Ultra, 4690 Ultra…) will appear
   with vacuum, battery, per-room buttons, selectors, schedules… Only fill in the `MQTT_*` fields by hand if you use a broker external to
   Home Assistant.

## What it offers

A complete app, **verified end to end with a real Conga 8090**, packaged for **Docker**
and as a **Home Assistant app** (add-on/ingress). It includes a **simulated robot** to
develop the interface without a Conga.

### 🗺️ Live map
- Real robot map decoded (zlib + Protobuf) and drawn on canvas, with the **rooms**,
  their names and the **robot's position** in real time (an overlay layer with animated
  movement and a pulsing ring while cleaning).
- **Zoom and pan**: mouse wheel, pinch and drag on mobile, double tap to zoom in, and
  +/−/fit buttons.
- **Rotate and mirror** the map to align it with your home (the mirror is on by
  default). Header with the map name, status and m²/time of the last cleaning.

### 🧹 Cleaning and control
- Start, pause, resume, return to dock, locate.
- Clean **individual rooms** (tap them on the map), a full clean, or **an area you draw** on the
  map, just this once (Zones tab; Congas only).
- **Clean what's due**: the rooms that haven't been cleaned for N days (you choose), from the
  activity log. Also a Home Assistant button.
- Settings: **suction, water and mop**, mode (auto/mopping/edges/spiral), double pass,
  carpet turbo, dock type, dust bin **emptying frequency**, voice and volume, **do not
  disturb**, and automatic updates (OTA).
- **Consumables**: remaining life of brushes, filter and mop, with a button to reset to
  zero when you replace the part.
- Robot warnings and errors in the header (e.g. "Water tank low").
- Optional **resend of settings** and **resend of zones before every clean**, for robots that
  sometimes ignore them on a "cold" start (both off by default). Zones created in the official app
  are kept; if the no-go zones can't be sent, the clean doesn't start.

### 🚪 Rooms
- Name, **room type** (with icon) and **floor type** (wood, tiles, carpet, soft) per
  room, drawn on the map with texture.
- **Merge** and **split** rooms directly on the map.
- **Square metres** per room and total for the house.

### 🚫 Zones
- **No-go**, **no-mop** and **double-pass (x2)** zones: drawn as rectangles on the map,
  moved/resized and sent to the robot (`set_virwall`/`set_area`). Persistent and
  **per map**.
- Automatically adopts the zones created in the official Cecotec app.
- Re-sent to the robot if it loses them after a restart (without accumulating them if
  you control the robot from two servers).

### ⏰ Schedules
- Visual editor: name, time, days, **rooms and per-room mode** (`setOrder6090`).
  Enable/disable, edit and delete. Persistent and **per map**.
- Synced in both directions with the robot (imports the missing ones, including those
  from the official app; uploads Clean Assistant's).
- The robot's clock is set on connect (`set_time`) so schedules **fire at the correct
  time** even after a long time without the cloud (using the Home Assistant time zone).

### 🏠 House maps
- List, **switch**, rename, **create** (remaps the house) and **delete** maps —
  including the active one or the last one (the robot is left with no map to start from
  scratch).
- When you create the **first** map, the robot's previous ones are deleted, avoiding the
  **duplicate/ghost maps** the Conga accumulated with each mapping.
- Zones and schedules are assigned to the **correct map** when you switch.
- **Map history**: Clean Assistant keeps earlier versions of each floor plan (up to ten per
  map, for twenty maps) to view or download, even after the robot loses its map. They are
  for reference: the robot still needs its own map to navigate.

### 📊 Cleaning history
- **Activity** tab: each cleaning (manual/scheduled type, rooms, m², duration, day and
  time) and the robot's warnings/errors.
- If a **scheduled cleaning skips rooms** (a closed door, for example), it says so there and in a Home
  Assistant notification. Only on models that report which room they are in.
- Also fed by the **reports the robot uploads** (ingested without the cloud).

### 🔐 Cloud independence and backup
- Impersonation of **control + OTA + history** to run 100% locally (see above).
- **Local auto-provisioning** of the robot's identity (no cloud, no stored data).
- **Backup**: export/import on one side the **configuration** (maps, zones, schedules)
  and on the other the **robot's identity** ("recovery key") to move or restore on
  another server.
- **Automatic backups** of maps, room names, zones and schedules: one a day, plus one before
  anything that could lose them. Restore them from Settings → Backup.
- **Diagnostic report** (Settings): version, model, status and log without private data, to
  attach to an issue.

### 📱 Home Assistant and mobile
- **MQTT bridge** (autodiscovery): a **Conga** device (shown with your real model:
  8090 Ultra, 4690 Ultra…) with vacuum, battery/area/time, consumables, a button per room,
  selectors for power/water/mop/mode/dock/**emptying frequency**, switches for
  do-not-disturb/voice/OTA/turbo/double-pass, volume, a "Low water" sensor and a switch
  per schedule. Mounted **on top of** the same
  robot (no second server). Activates on its own with HA's broker.
- **The map as an image** (`image` entity **Conga Mapa imagen**), ready for a picture or
  vacuum card, with each room in its own color with its name, and the same orientation as Clean
  Assistant. It's only published when the map changes, so it's very light (~30 KB). Optional **live map** (Settings → House
  maps): robot and path every 5–30 s (you choose) while cleaning. Its attributes include the pixel ↔ meter
  `calibration_points` for interactive map cards. Example:
  ```yaml
  type: picture-entity
  entity: image.conga_conga_mapa_imagen
  show_state: false
  ```
  It also works as the map of [vacuum-card](https://github.com/denysdovhan/vacuum-card)
  (thanks to zjuanma for testing it):
  ```yaml
  type: custom:vacuum-card
  entity: vacuum.conga_conga
  map: image.conga_conga_mapa_imagen
  map_refresh: 30
  ```
- **Ready-made extras** ([guide](docs/home-assistant.md)): one-click **blueprints** (clean when
  everyone leaves, notify when the robot needs help, consumables reminder), **map cards** with a
  robot marker that moves right away, room buttons on the map, and **voice commands** with Assist
  (*"clean the kitchen"*).
- **Battery health** (all models, Settings → Consumables): charge cycles, drain per m² and per
  minute while cleaning, charging speed below/above 80 %, and an **estimated health** that
  compares recent cleanings with the first ones (shown after 10 valid cleanings). Also as Home
  Assistant sensors. Idea by mactron254, in the spirit of Vacuum_Agent.
- **Sensor cleaning reminder** (all models): Clean Assistant counts the robot's working hours and
  reminds you to clean the sensors (cliff, bumper, laser, charging contacts) every **35 h**, like
  the official app of the 3xxx/4xxx generation. "Sensors" row in Settings → Consumables and in
  Home Assistant: **Conga Limpiar sensores** (problem binary sensor, for notifications), the hours
  sensor and a **Conga Sensores limpiados** button to reset it. Idea by mactron254.
- **Touch** interface: draw zones, split/merge rooms and select rooms by hand, without
  the page scrolling.

### 🏡 Showcase: the Conga on a 3D floorplan
What you can build on top of Clean Assistant's MQTT data. **miajed** modeled their house in
Sweet Home 3D and draws the Conga live on it: robot position with room-by-room calibration,
the cleaning trail, and an occlusion mask so the robot "hides" under beds and furniture. All
local, using the `pose`, current room, `map` and `trail` data from Clean Assistant.

<p align="center">
  <img width="640" alt="Conga moving live on a 3D floorplan in Home Assistant (by miajed)" src="https://github.com/user-attachments/assets/b8a71d3e-9205-4bdc-b121-f0382ae867d5" />
  <img width="300" alt="Custom Conga popup in Home Assistant (by miajed)" src="https://github.com/user-attachments/assets/5fd5ebe4-fdfb-4e7a-93da-3d39d6bd9c29" />
</p>

How it's done (Sweet Home 3D, `picture-elements`, calibration, occlusion mask, Mushroom cards):
[miajed's explanation in issue #2](https://github.com/miguelsg29/clean-assistant/issues/2#issuecomment-6414874341).

### 🌍 Languages & easy updates
- Interface **in 9 languages** — Spanish, English, German, Italian, French, Portuguese, Dutch,
  Catalan and Polish. Pick it from the header; it auto-detects your browser language.
- The Home Assistant add-on ships as a **prebuilt image**, so **updates are fast**
  (downloaded, not built on your device) and show a real progress bar.

## Architecture

```
   Conga 8090 Ultra
       │  (DNS: Cecotec domains → this server)
       ▼
┌───────────────────────────────────────────────────────┐
│                Clean Assistant (backend)               │
│   RealRobot   → control TLS+WebSocket (9090)           │
│   cloud_stub  → OTA (8001) + history (8002/8006)       │
│   conga_core  → protocol + state + map (Protobuf)      │
│   backend/app → FastAPI: REST + WebSocket + static     │
│                 + optional MQTT bridge for HA          │
└───────────────────────────┬───────────────────────────┘
                            ▼
              Browser / mobile  ·  Home Assistant (MQTT)
```

The robot connects to Clean Assistant believing it's Cecotec's cloud. `RealRobot`
terminates the TLS 1.2, does the WebSocket handshake and answers login (synthetic JWT),
heartbeat and report_data; `cloud_stub` answers OTA and history. The web interface and
the MQTT bridge are mounted on the same robot. There's a `MockRobot` with the same
interface (`.state`, `command(control)`, `tick()`) to develop without a Conga.

## Getting started (development)

```bash
pip install -r requirements.txt
uvicorn backend.app:app --reload --port 8000   # simulated robot (default CONGA_MODE)
python tests/run.py                             # tests (simulated robots, no real data)
```

Open **http://localhost:8000**: press *Start* and watch the live status (WebSocket).

### Real mode (against your Conga)

1. Copy `.env.example` to `.env` and set `CONGA_MODE=real`. **You don't need to fill in
   the robot's IDs**: they self-configure (see below).
2. Redirect the Cecotec domains (the same as the HA install) via DNS to this machine's
   IP and open ports **9090, 8001, 8002 and 8006**. The certificates are generated on
   their own (openssl, with the SAN of all the domains) if they don't exist.
3. Start it (`uvicorn backend.app:app`) and restart the robot (power cut). In the log
   you'll see `[robot] LOGIN` and the real status in the interface.

**Auto-configuration (first run).** Clean Assistant gets the robot's identity in this
order, without you having to enter anything:

1. **Local, from the robot itself** (preferred, no cloud): learns the DID, serial number
   and model from the requests the robot makes (OTA/history), the MAC from the ARP table,
   and mints the account identifier. Saved in `identity.json`.
2. **Cloud gateway** (fallback): if you only redirect `tcp-cecotec`, it captures the
   identity from the real cloud's login response and switches to local.
3. **Manual / recovery key**: fill in the IDs by hand or import an exported identity.

You can choose the mode in **Settings → Operating mode** (Local / Cloud + Local).

> **Cloud + Local and the official app:** the official app also connects to `tcp-cecotec.3irobotix.net`. If your DNS rewrite applies to the whole network, a phone on your Wi-Fi ends up at Clean Assistant instead of the cloud. Either apply the rewrite **only to the robot's IP** (e.g. AdGuard Home: `||tcp-cecotec.3irobotix.net^$dnsrewrite=<HA_IP>,client=<ROBOT_IP>`), or use the app on mobile data.

## Docker

```bash
cp .env.example .env          # set CONGA_MODE=real
docker compose up -d --build
```

The web ends up at `http://this-host:8000` and the robot's servers at `:9090` (control)
and `:8001/:8002/:8006` (OTA/history). Set your time zone in `TZ` (`.env`, Europe/Madrid by
default) so schedules fire at the right time. The certificates, maps, zones, schedules,
history, identity and view are stored in `./data` (persistent). For an older Conga
(3090 / 3490 / 4090 / 5090) set `CONGA_BACKEND=legacy` in `.env`; it uses ports `4010/4030/4050`.

**Several robots (experimental, Docker only for now, robots that use port 9090):** one installation can drive them all, with
every robot's DNS pointing to the same IP. The first one stays as it is, but it must already be set up (with its
DID and serial number). To add another:

1. Export its identity ("recovery key") from the installation that drives it now (it must include its DID
   and serial number), and stop that installation.
2. Save it as `./data/robots/<SN>/identity.json`, using the robot's serial number as the folder name. To keep its
   maps, zones, schedules and history, copy the rest of its `data` there first.
3. Optionally, add `"name"` (its name in the web interface) and `"mqtt_node"` (its name in the MQTT topics;
   `conga_<DID>` by default) to the file. If it was already in Home Assistant with its own `MQTT_NODE`, use the
   same one. Each robot needs a different one; the first robot's is `conga8090` unless you changed it.
4. Restart. A selector to switch between robots appears at the top. If it doesn't, the `[robots]` lines in the
   log say why.

To go back to just the first one, move the `robots` folder out and restart. One installation per robot
still works too, each with its own `.env`, data folder and **`MQTT_NODE`**; two robots that use port 9090 then
need two host IPs, with each robot's DNS pointing to its own.

**Security:** the web interface and the API have **no authentication by default**. In the Home
Assistant app that's fine (they are only reachable through ingress, with your HA session); with
Docker, port 8000 is published, so anyone who can reach it can drive the robot. Don't expose it to
the internet, and set **`UI_PASSWORD`** in `.env`: the browser then asks for it (any user name) for
the interface, the API and the WebSocket, and state-changing requests are only accepted from the
page itself. It's off unless you set it. Behind a reverse proxy that rewrites `Host`, keep
`X-Forwarded-Host`.

## Home Assistant app (ingress)

This repository **is also a Home Assistant Apps repository** (add-ons; see "Home
Assistant install"). The interface opens from the sidebar (ingress, with the HA
session). The app reads the **time zone** and the host's **LAN IP** from the Supervisor
(for the DNS instructions), picks up HA's **MQTT** broker on its own, and opens the
robot's ports (9090/8001/8002/8006).

The add-on ships as a **prebuilt multi-arch image** (aarch64/amd64), built by GitHub
Actions and published to GHCR on every release. Home Assistant **downloads** it instead of
building it on your device, so **updates are fast and show a real progress bar** — no
on-device compilation.

## Structure

```
clean-assistant/
├── conga_core/           # protocol core (source of truth, shareable)
│   ├── commands.py       # command builders (set_mode, setOrder6090, …)
│   ├── state.py          # RobotState from report_data
│   ├── map.py            # map decoder (zlib + Protobuf)
│   ├── mapimage.py       # map as a PNG image for Home Assistant
│   ├── robot.py          # RealRobot: TLS+WebSocket control server (9090)
│   ├── server.py         # port 9090 when there are several robots
│   ├── ws.py             # WebSocket utilities (handshake, frames)
│   ├── config.py         # robot identity + synthetic JWT
│   ├── jsonstore.py      # data files: atomic writes and recovery
│   ├── legacy/           # Conga 3090 / 3490 / 4090 / 5090 backend (TCP 4010/4030/4050)
│   ├── robeye/           # Rowenta X-plorer Serie 80 backend (local HTTP API)
│   └── tuya/             # Tuya-based Congas backend (local protocol)
├── backend/
│   ├── app.py            # FastAPI: REST + WebSocket + static + orchestration
│   ├── robot_context.py  # everything that belongs to one robot
│   ├── robots.py · robot_path.py                        # several robots: which ones, and which one each request is for
│   ├── cloud_stub.py     # impersonates OTA (8001) and history (8002/8006); auto-provision
│   ├── maps.py · zones.py · schedules.py · history.py   # persistent data, per map
│   ├── battery.py · sensors.py · due.py                 # battery health, sensor reminder, what's due
│   ├── backups.py · diag.py · auth.py                   # backups, diagnostic report, password
│   ├── mqtt_bridge.py    # Home Assistant bridge (autodiscovery), optional
│   ├── i18n.py           # translations of the Home Assistant entities
│   ├── mock.py           # simulated robot
│   └── static/           # frontend (index.html)
├── tests/                # automated tests (python tests/run.py)
├── tools/                # Wi-Fi setup for older Congas, TLS probe
├── docs/ · blueprints/ · assist/   # Home Assistant guide, blueprints and voice sentences
├── requirements.txt
├── Dockerfile            # standalone Docker image
├── docker-compose.yml    # deployment with Compose
├── repository.yaml       # this repo as a HA Apps repository (add-ons)
└── clean_assistant/      # Home Assistant app (add-on/ingress)
    ├── config.yaml · translations/
    ├── DOCS.md · CHANGELOG.md
    ├── Dockerfile
    └── run.sh
```

## Status

**Working and verified end to end with a real Conga 8090 Ultra.** The robot works
**100% locally** (control + OTA + history impersonated) and **self-configures without
the cloud** from the first boot. See [`clean_assistant/CHANGELOG.md`](clean_assistant/CHANGELOG.md)
for what's new in each version.

## Supported robots

Built and verified end to end with a **Conga 8090 Ultra**. Because these robots share the
same cloud stack (3irobotix: TLS + WebSocket + JSON), **other Conga models on that platform
work too**. Confirmed so far:

- **Conga 8090 Ultra** — developed and verified end to end
- **Conga 4690 Ultra** — confirmed by a community user
- **Conga 9090** — confirmed by a community user
- **Conga 7090** — confirmed by community users (`CECOTECCRL30V-7003`; 7090 IA: `CECOTECCRL30V-7004`)
- **Conga 6090** — confirmed by community users (`CECOTECCRL30S-1001`)
- **Conga 3890** — confirmed by community users (`CECOTECCRL20S-1001`; 3890 Ultra: `CECOTECCRL20S-2001`)

Home Assistant shows the real model (from the robot's `project_type`). If you try another
model, please [open an issue](https://github.com/miguelsg29/clean-assistant/issues) with your
`PROJECT_TYPE` and what does/doesn't work — I'll add it so it's recognized by name.

### Older Congas (3090 / 3490 / 4090 / 5090) — `legacy` backend (experimental)

The older 3irobotix generation speaks a **different protocol**: plain TCP on ports
**4010 / 4030 / 4050** with binary frames + Protobuf (the one
[Congatudo](https://github.com/congatudo/Congatudo) / [`@agnoc/core`](https://github.com/congatudo/agnoc)
implement), instead of TLS + WebSocket on 9090. **The model number doesn't tell you the
generation** — e.g. the 4690 uses the new protocol and the 4090 the old one.

Since **v0.25.0** Clean Assistant ships a second backend for it, ported to Python from
`@agnoc/core` and validated against a **real traffic capture of a Conga 4090** (thanks to
[@mactron254](https://github.com/miguelsg29/clean-assistant/issues/12)): our replies, the
live map and the room-cleaning command match the real ones byte for byte. Since **v0.38.2** it
has also been **tested live end to end on a real 4090** by
[@NotasAnte](https://github.com/miguelsg29/clean-assistant/issues/12) (rooms, schedules, no-go
zones, reconnects). It stays **experimental** until more models report in — feedback is very welcome.

**Robot without Wi-Fi?** (new battery, factory reset, or the Cecotec app no longer lets you
in): you don't need the app. [`tools/conga_wifi.py`](tools/conga_wifi.py) gives the robot its
Wi-Fi the way the app does, over the robot's own pairing network, with no cloud or account:
`python tools/conga_wifi.py` (Linux with NetworkManager; `--manual` on any OS if you join the
`CongaLaser_*` network yourself). It needs a **2.4 GHz** network, and the name and password travel
unencrypted over the robot's open network, so do it with nobody around. Details at the top of
the script.

1. In the app's **Configuration**, set **`BACKEND`** to **`legacy`** and restart the app.
2. Point **`cecotec.das.3irobotix.net`** to the **Home Assistant IP** — with your DNS server
   (AdGuard Home, Pi-hole, router) or, if you have root on the robot, in its `/etc/hosts`
   (same method as Congatudo). The robot uses that single host for the three ports. To
   keep it off Cecotec's cloud entirely (no firmware updates), also redirect the other
   domains Congatudo uses; Clean Assistant lists them in **Settings → Network configuration**.
3. **Restart the robot.** No IDs to fill in: the robot identifies itself when it connects.

**Implemented:** status, battery and warnings · live map with rooms, robot position, dock,
cleaning path and virtual walls · start / pause / resume / return to dock / locate ·
suction and water · room cleaning · zone cleaning · virtual walls · manual control ·
voice, quiet hours, carpet boost, double pass · consumables · history · **schedules** ·
rename, merge and split rooms · the robot's maps in the map list · **go to a spot**
(tap the map) · **reset the map** and save or discard the new one · persistent map on/off ·
the robot's Wi-Fi network.

**Schedules work differently here:** that generation ties each schedule to a shared room
*plan* on the robot, which can't express Clean Assistant's per-room schedules. So
**Clean Assistant runs them itself** at their time, with the same room cleaning as "Run now"
(they show up as *Scheduled* in the history). Home Assistant has to be running for them to
fire.

**Good to know:**
- The robot reports dock/station **status codes 21xx** in `fault` (e.g. 2110 when starting,
  2102/2104 while returning, 2103/2104/2105 when docked). They are **not errors**: Clean
  Assistant doesn't treat them as such, and the vacuum keeps its normal state.
- The robot doesn't report which room it is cleaning; Clean Assistant **works it out from its
  position on the map**, and the history lists the rooms from that.
- A robot-side quirk: sending **"go to a spot"** in the middle of a clean and then
  **"return to dock"** can leave the robot searching for the dock for several minutes (about
  15 in one test on a 4090) before it docks by itself.
- **Conga 5090:** room cleaning, no-go zones and a 13-room map confirmed on a real one by @lqtx (#69).
- On a 4090, **the "Eco" level turns the fan off** (only the brushes run), so Clean Assistant calls it
  **"No suction"** on these models. The robot keeps at most **10 no-go zones**.
  Measurements, commands to check your own robot and more quirks:
  [Conga 4090 field notes](docs/conga-4090.md).

**Not yet:** deleting maps. "No-mop" zones don't exist in that
generation. Home Assistant shows it as **"Conga 3xxx/4xxx (legacy)"**.

### Rowenta X-plorer Serie 80 — `robeye` backend (experimental)

Clean Assistant isn't only for Congas anymore. Since **v0.32.0** it also controls the
**Rowenta X-plorer Serie 80** (RobArt **RobEye** platform, the same one behind ROMY robots)
through the robot's own **local HTTP API** on port 8080 — no cloud and no DNS to redirect.
Tested end to end on a real X-plorer Serie 80 (firmware SER80-1.2.3).

1. In the app's **Configuration**, set **`BACKEND`** to **`robeye`**.
2. Optionally set **`ROBOT_IP`** to the robot's IP. If you leave it empty, or the IP changes
   (DHCP), Clean Assistant finds the robot on your network by itself and recognizes it by its
   unique ID.
3. Restart the app. If you used Home Assistant's **ROMY** integration for this robot, you can
   remove it: Clean Assistant replaces it (keep the same entity IDs if automations use them).

**Implemented:** status, battery and warnings · live map with rooms, walls, dock, no-go
zones and robot position · clean the whole house (with the saved map) or selected rooms ·
pause / resume / return to dock · the robot's 4 suction levels · edge mode and deep clean
(double pass) · room names, room type and floor type · **no-go zones** (create, move,
delete) · **maps**: create a new one, switch and delete · **merge and split rooms** · cleaning history with m², time and
rooms (from the robot itself) · Clean Assistant's own schedules · the schedules saved in the
robot (shown, and importable into Clean Assistant) · maintenance counters per part ·
lifetime statistics in Home Assistant (distance, time, area, number of cleanings) · MQTT /
Home Assistant.

**Not yet:** mopping mode (to be checked with the water tank fitted) and creating or editing
the robot's own schedules (they're shown and can be imported).

### Tuya-based Congas (8290…) — `tuya` backend (experimental)

Some newer Congas (the **8290** and the **Eternal Max Ultimate**, confirmed by community users, and others with the Cecotec "ThingClips" app) run on **Tuya**
instead of 3irobotix. Since **v0.35.0** Clean Assistant talks to them **directly on your
network** with Tuya's local protocol (**3.3** and **3.4**, port 6668) — no cloud and no DNS to
redirect. Built from the schema and logs shared by
[@ftorrealbaa](https://github.com/ftorrealbaa) ([#8](https://github.com/miguelsg29/clean-assistant/issues/8))
and **confirmed by them on a real 8290**.

You need the robot's **device ID** and **local key** (a 16-character key Tuya uses to encrypt
local traffic). If the robot is paired with the **Smart Life / Tuya Smart** app, the
[tinytuya wizard](https://github.com/jasonacox/tinytuya#setup-wizard---getting-local-keys)
gets them. With the Cecotec app, see how it was done in
[#8](https://github.com/miguelsg29/clean-assistant/issues/8). Treat the local key like a
password: never post it.

1. In the app's **Configuration**, set **`BACKEND`** to **`tuya`**.
2. Fill in **`TUYA_DEVICE_ID`**, **`TUYA_LOCAL_KEY`** and **`TUYA_VERSION`** (3.3 for both).
3. Optionally set **`ROBOT_IP`**. If you leave it empty, or the IP changes, Clean Assistant looks
   for the robot on your network and recognizes it by its local key.
4. Restart the app.

**Implemented:** status, battery and warnings (the robot's 30 fault codes) · clean the whole
house · pause / resume / return to dock · locate · manual control · suction (Off, Eco,
Normal, Turbo) and water level · modes Auto, Deep clean, Mop only, Edges, Spiral and Square
spiral · carpet boost · do-not-disturb · sound and volume · empty the dock · consumables
(remaining life from the robot, with reset) · lifetime statistics · MQTT / Home Assistant.

**Not yet:** the **map** (the robot only sends it to the Tuya cloud, not over the local
network), and therefore rooms, zones and schedules.

## Support

Clean Assistant is free and 100% local. If it's useful to you, you can support development
(and buying more robots to add support for): ☕ **[ko-fi.com/miguelsg29](https://ko-fi.com/miguelsg29)** — completely optional, and thank you!

### 💛 Supporters

Thank you to everyone who has supported Clean Assistant:

- [@miajed](https://github.com/miajed) — the project's very first supporter ☕
- An anonymous supporter ☕

## License

[MIT](LICENSE). Independent reverse-engineering project for interoperability and personal
use — **not affiliated with, endorsed by, or authorized by Cecotec, 3irobotix, Rowenta /
Groupe SEB, RobArt or Tuya**. "Conga", "Cecotec", "Rowenta" and "X-plorer" are trademarks of their
respective owners. Use at your own risk.
