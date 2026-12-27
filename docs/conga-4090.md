# Conga 4090 field notes (`legacy` backend)

[Español](conga-4090.es.md)

Behaviour measured on **a single robot**: a rooted Conga 4090, model **05423**, on 25 and 26 December
2026. Other firmware may differ; the commands to check yours are below. The robot's own program writes
a plain-text log to `/mnt/UDISK/log/`, which is where most of this data comes from.

## Suction

| In Clean Assistant | Level received | Fan | Main brush |
|---|---|---|---|
| No suction (`Eco` in the API) | 0 | **off** (`processSetBlower -1`, PWM 0) | 53 |
| Normal | 1 | 13100 | 53 |
| Turbo | 2 | 15800 | 53 |
| Max (`Off` in the API) | 3 | 21000 | 60 |

- **"No suction" (formerly "Eco") doesn't vacuum**: only the brushes run. Measured over 1047 s of brush time after the robot
  received level 0. The lowest level with suction is Normal.
- **Suction sent before starting wasn't applied.** In 4 out of 4 starts with level 0 sent seconds
  earlier, the robot started at 21000; sending it again while cleaning worked. If it matters, send it a
  few seconds after the start.
- The values live in `/mnt/UDISK/config/controller.ini` and are read when the robot boots.

## Main brush on carpet

When the main brush stalls, the robot stops it and **keeps driving without brushing**:

| Log message | Brush stopped for | Cases |
|---|---|---|
| `getRollBrushSlightOverCurrent` / `getRollBrushMiddleOverCurrent` | 120 s | 77 of 90 |
| `getRollBrushSeriousOverCurrent` | 5-10 s | 20 of 20 |

In the other 13 cases the time differed; the reason wasn't analysed. On one thick rug
it happened once in each of 8 passes, after 1-2 min of accumulated time on it, at brush speeds 30, 45
and 60. Several short passes cover more than a long one.

## No-go zones

- **It keeps 10 at most.** With 11 it answers OK, but the map it returns has 10: the last one is **not
  protected**. Clean Assistant logs a warning. Merge or delete zones to fix it.
- Send them with the robot **still on the dock**. Some sent while it was returning were accepted, but
  on the next run the robot loaded the old ones (seen once).
- They need a saved map.

## States and warnings

- **`workMode` 11 while charging = clean finished, on the dock.** It used to show as "cleaning" until
  the next command: a 58 min clean appeared in Home Assistant as 1 h 44 min.
- **`fault` 513 = couldn't reach the destination** (`EXCEPTION_NAVIGATE_FAILED`), on "go to a spot".
  Both times it matches that log line to the second. It doesn't mean the robot is stuck.
- `{"ok": true}` means the command **was sent**, not that the robot carried it out.
- `lidar_button_bumper = 1` in the log: the laser turret is being pressed, usually under furniture. It
  appeared before both times the robot got stuck under a sofa.

## Commands to check it

With Clean Assistant (replace `HOST:PORT`). **The first one moves the robot**:

```bash
api() { curl -s -X POST "http://HOST:PORT/api/$1" -H 'content-type: application/json' -d "$2"; }

api command '{"action":"goto","x":1.0,"y":0.5}'      # go to a spot (metres, map coordinates)
api command '{"action":"fan","value":"Eco"}'         # suction: Eco, Normal, Turbo, Off (= Max)
api command '{"action":"home"}'                      # return to dock
curl -s http://HOST:PORT/api/state                   # state, work_mode, fault, charging
curl -s http://HOST:PORT/api/map | python3 -c \
  'import json,sys; print(len([z for z in json.load(sys.stdin)["stored_zones"] if z["kind"]=="nogo"]))'
```

On the robot (needs root; read-only):

```bash
cd /mnt/UDISK/log
logs() { zcat $(ls -tr *logfile.txt.gz | tail -5); cat *logfile.temp; }   # the last 5 runs plus the current one
logs | grep -E 'm_last_user_set_params|processSetBlower|setBlowerPwmBattery' | tail -20   # suction
logs | grep -E 'getRollBrush[A-Za-z]+OverCurrent|setRollingSpeed' | tail -20               # brush
logs | grep 'irtual wall list size' | tail -3                                             # zones
logs | grep -oE 'EXCEPTION_[A-Z_]+' | grep -v EXCEPTION_NONE | sort | uniq -c             # failures
```

Automated tests, no robot needed: `python tests/run.py legacy`

## Not verified

- Whether other 4090s (e.g. 05421), 3090s or 3490s share the same levels and zone limit.
- Whether `motion_params.ini` changes the speed: with 0.10 m/s configured, about 0.23 was measured.
