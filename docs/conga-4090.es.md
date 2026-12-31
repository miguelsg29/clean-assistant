# Notas del Conga 4090 (backend `legacy`)

[English](conga-4090.md)

Comportamiento medido en **un solo robot**: un Conga 4090, modelo **05423**, con root, el 25 y 26 de
diciembre de 2026. Otro firmware puede comportarse distinto; más abajo están las órdenes para
comprobarlo en el tuyo. El programa del robot escribe un registro de texto en `/mnt/UDISK/log/`, y de
ahí salen casi todos los datos.

## Succión

| En Clean Assistant | Nivel que recibe | Ventilador | Rodillo |
|---|---|---|---|
| Sin succión (`Eco` en la API) | 0 | **apagado** (`processSetBlower -1`, PWM 0) | 53 |
| Normal | 1 | 13100 | 53 |
| Turbo | 2 | 15800 | 53 |
| Máx (`Off` en la API) | 3 | 21000 | 60 |

- **«Sin succión» (antes «Eco») no aspira**: solo giran los cepillos. Medido durante 1047 s con el rodillo en marcha tras
  recibir el nivel 0. El nivel más bajo que aspira es Normal.
- **La succión enviada antes de arrancar no se aplicó.** En 4 de 4 arranques con el nivel 0 enviado
  segundos antes, el robot empezó a 21000; al reenviarlo ya limpiando, sí hizo caso. Si importa,
  mándala unos segundos después de empezar.
- Los valores están en `/mnt/UDISK/config/controller.ini` y se leen al arrancar el robot.

## Rodillo en alfombra

Cuando el rodillo se frena, el robot lo para y **sigue andando sin cepillar**:

| Aviso en el registro | Rodillo parado | Casos |
|---|---|---|
| `getRollBrushSlightOverCurrent` / `getRollBrushMiddleOverCurrent` | 120 s | 77 de 90 |
| `getRollBrushSeriousOverCurrent` | 5-10 s | 20 de 20 |

En los otros 13 casos el tiempo fue distinto; no se ha analizado por qué.
En una alfombra gruesa pasó una vez en cada una de 8 pasadas, tras 1-2 min acumulados sobre ella,
con giros de 30, 45 y 60. Varias pasadas cortas cubren más que una larga.

## Zonas prohibidas

- **Guarda 10 como mucho.** Con 11 responde OK, pero el mapa que devuelve trae 10: la última queda
  **sin proteger**. Clean Assistant lo avisa en el registro. Solución: unir o borrar zonas.
- Envíalas con el robot **quieto en la base**. Unas enviadas mientras volvía se aceptaron, pero en la
  siguiente salida el robot cargó las antiguas (visto una vez).
- Necesitan un mapa guardado.

## Estados y avisos

- **`workMode` 11 con la carga activa = limpieza acabada y en la base.** Antes se mostraba como
  "limpiando" hasta la siguiente orden: una limpieza de 58 min salió en Home Assistant como 1 h 44 min.
- **`fault` 513 = no pudo llegar al destino** (`EXCEPTION_NAVIGATE_FAILED`), en "ir a un punto". Las
  dos veces coincide al segundo con esa línea del registro. No significa que esté atascado.
- `{"ok": true}` significa que la orden **se envió**, no que el robot la haya cumplido.
- `lidar_button_bumper = 1` en el registro: la torreta del láser está apretada, casi siempre bajo un
  mueble. Salió antes de los dos atascos bajo un sofá.

## Órdenes para comprobarlo

Con Clean Assistant (cambia `HOST:PUERTO`). **La primera mueve el robot**:

```bash
api() { curl -s -X POST "http://HOST:PUERTO/api/$1" -H 'content-type: application/json' -d "$2"; }

api command '{"action":"goto","x":1.0,"y":0.5}'      # ir a un punto (metros, coordenadas del mapa)
api command '{"action":"fan","value":"Eco"}'         # succión: Eco, Normal, Turbo, Off (= Máx)
api command '{"action":"home"}'                      # volver a la base
curl -s http://HOST:PUERTO/api/state                 # state, work_mode, fault, charging
curl -s http://HOST:PUERTO/api/map | python3 -c \
  'import json,sys; print(len([z for z in json.load(sys.stdin)["stored_zones"] if z["kind"]=="nogo"]))'
```

En el robot (necesita root; solo lectura):

```bash
cd /mnt/UDISK/log
logs() { zcat $(ls -tr *logfile.txt.gz | tail -5); cat *logfile.temp; }   # las 5 últimas salidas y la que esté en curso
logs | grep -E 'm_last_user_set_params|processSetBlower|setBlowerPwmBattery' | tail -20   # succión
logs | grep -E 'getRollBrush[A-Za-z]+OverCurrent|setRollingSpeed' | tail -20               # rodillo
logs | grep 'irtual wall list size' | tail -3                                             # zonas
logs | grep -oE 'EXCEPTION_[A-Z_]+' | grep -v EXCEPTION_NONE | sort | uniq -c             # fallos
```

Pruebas automáticas, sin robot: `python tests/run.py legacy`

## Sin comprobar

- Si otros 4090 (p. ej. el 05421), 3090 o 3490 tienen los mismos niveles y el mismo límite de zonas.
- Si `motion_params.ini` cambia la velocidad: con 0,10 m/s configurados se midieron unos 0,23.
