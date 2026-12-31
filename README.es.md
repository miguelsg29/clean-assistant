[English](README.md) · **Español**

# Clean Assistant

Aplicación **local y sin nube** para gestionar el robot aspirador **Cecotec Conga
8090 Ultra** — y otros modelos Conga de la misma plataforma **3irobotix** (**4690 / 6090 /
7090 / 9090 / 3890** confirmados por usuarios), los Conga sobre Tuya como el **8290**
(experimental), y ya también de otras marcas: el **Rowenta X-plorer Serie 80** (experimental). Mapa en vivo, limpieza por
habitaciones, zonas, horarios, historial y todos los ajustes, con una interfaz web propia y
bonita, **disponible en 9 idiomas** (español, inglés, alemán, italiano, francés, portugués,
neerlandés, catalán y polaco). En la línea de Valetudo/Congatudo, pero para la generación
8000 (que usa TLS + WebSocket + JSON + Protobuf, no soportada por aquellos proyectos).

> **Compatibilidad de modelos:** estos Conga usan la plataforma **3irobotix**. Algunos
> modelos nuevos (p. ej. la línea **8290 / Immortal**) son **Tuya**: los soporta un nuevo
> **backend `tuya` experimental** (aún sin mapa) — ver [Conga sobre Tuya](#conga-sobre-tuya-8290--backend-tuya-experimental).
> Los Conga antiguos (**3090 / 3490 / 4090 / 5090**) usan otro protocolo de 3irobotix: los soporta un
> **backend `legacy` experimental** — ver [Conga antiguos](#conga-antiguos-3090--3490--4090--5090--backend-legacy-experimental).
> **Rowenta X-plorer Serie 80** (plataforma RobEye de RobArt): **backend `robeye` experimental** —
> ver [Rowenta X-plorer Serie 80](#rowenta-x-plorer-serie-80--backend-robeye-experimental).

> Se apoya en la ingeniería inversa del repo de documentación:
> [conga_8090_mqtt_bridge](https://github.com/miguelsg29/conga_8090_mqtt_bridge).

![Clean Assistant — mapa en vivo y controles](panel.png)

## 🔌 100% local — independiente de la nube de Cecotec

Este es el objetivo del proyecto: **tu robot sigue funcionando aunque Cecotec apague
sus servidores.** Clean Assistant suplanta **todos** los servicios que el robot busca
en internet, redirigiéndolos por DNS a tu servidor:

- **Control** (puerto 9090, WSS): órdenes, mapa, estado, zonas y horarios.
- **OTA** (puerto 8001): al arrancar, el robot pregunta «¿hay firmware nuevo y dónde
  están los servicios?». Clean Assistant responde «sin actualización» y le da un
  directorio que apunta a sí mismo. Es la pieza **clave** del arranque: sin ella el
  robot no sabe a dónde conectar. (Además, las actualizaciones automáticas quedan
  **desactivadas por defecto**, así el robot no descarga firmware por su cuenta.)
- **Historial** (puertos 8002/8006): el robot sube un informe por cada limpieza;
  Clean Assistant los acepta y los vuelca a su **historial** (fecha, hora, m², duración).

Y lo mejor: **no necesitas la nube ni siquiera la primera vez.** En una instalación
nueva, Clean Assistant **aprende la identidad del propio robot** (número de serie,
modelo, identificador…) de las peticiones que este hace nada más arrancar, obtiene la
MAC de la red y se autoconfigura sola. También puedes exportar esa identidad como
**«llave de recuperación»** para restaurarla en otro servidor.

## Instalación en Home Assistant (rápida)

La forma recomendada de usar Clean Assistant. Se abre desde la barra lateral de HA,
sin login aparte.

> Desde **Home Assistant 2026.2**, los «Add-ons» se llaman ahora **«Apps»**. Uso el
> término nuevo; si tu Home Assistant es anterior, es exactamente lo mismo que «Add-ons».

1. **Añade este repositorio** a tu Home Assistant. Un clic:

   [![Añadir repositorio a tu instancia de Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fmiguelsg29%2Fclean-assistant)

   O a mano: en Home Assistant, **Ajustes → Apps → Tienda de Apps → menú ⋮ (arriba a la
   derecha) → Repositorios**, pega `https://github.com/miguelsg29/clean-assistant` y pulsa
   **Añadir**.
2. **Instala «Clean Assistant»** desde la Tienda de Apps (si no aparece, recarga con ⋮ →
   Recargar) y ábrelo.
3. **Redirige el robot a Home Assistant** con un servidor DNS (AdGuard Home, Pi-hole o
   tu router). Para independencia total, haz que **todos** estos dominios apunten a la
   **IP de Home Assistant**:
   ```
   tcp-cecotec.3irobotix.net     (control)
   cecotec-ota.3irobotix.net     (OTA)
   eu-ota.3irobotix.net          (OTA)
   web-eu.3irobotix.net          (historial)
   web-cecotec.3irobotix.net     (historial)
   ```
   Luego **reinicia el robot** (corte de luz) para que reconecte ahí. *(El asistente de
   primer arranque te muestra estas instrucciones con la IP ya detectada y un indicador
   en vivo de si el robot conecta.)*
4. **Arranca la app.** No hace falta rellenar los IDs del robot: se
   **autoconfiguran** solos aprendiendo la identidad del propio robot.
5. Abre **Clean Assistant** en la barra lateral: verás el **mapa real** y todos los
   controles. 🎉
6. *(Opcional)* **Entidades en Home Assistant (MQTT):** si tienes la app de
   **Mosquitto broker**, Clean Assistant coge host/usuario/contraseña **solos**. Aparecerá el
   dispositivo **Conga** (con el nombre de tu modelo real — 8090 Ultra, 4690 Ultra…) con
   aspiradora, batería, botones por habitación, selectores, horarios… Solo rellena los
   campos `MQTT_*` a mano si usas un broker externo a Home Assistant.

## Qué ofrece

App completa y **verificada de punta a punta con un Conga 8090 real**, empaquetada para
**Docker** y como **app de Home Assistant** (add-on/ingress). Incluye un **robot simulado**
para desarrollar la interfaz sin un Conga.

### 🗺️ Mapa en vivo
- Mapa real del robot decodificado (zlib + Protobuf) y dibujado en canvas, con las
  **habitaciones**, sus nombres y la **posición del robot** en tiempo real (capa
  superpuesta con desplazamiento animado y anillo pulsante mientras limpia).
- **Zoom y desplazamiento**: rueda del ratón, pellizco (pinch) y arrastre en el móvil,
  doble toque para acercar, y botones +/−/ajustar.
- **Girar y reflejar** el mapa para alinearlo con tu casa (el espejo viene activado por
  defecto). Cabecera con nombre del mapa, estado y m²/tiempo de la última limpieza.

### 🧹 Limpieza y control
- Iniciar, pausar, reanudar, volver a la base, localizar.
- Limpiar **habitaciones sueltas** (tócalas en el mapa), la casa completa o **una zona que
  dibujas** en el mapa, solo esa vez (pestaña Zonas; solo Conga).
- **Limpiar lo que toca**: las habitaciones que llevan N días sin limpiarse (los eliges tú), según
  el registro de actividad. También como botón en Home Assistant.
- Ajustes: **succión, agua y mopa**, modo (auto/fregado/bordes/espiral), doble pasada,
  alfombra (carpet turbo), tipo de base, **frecuencia de vaciado** del colector, voz y
  volumen, **no molestar**, y actualizaciones automáticas (OTA).
- **Consumibles**: vida restante de cepillos, filtro y mopa, con botón para poner a cero
  al cambiar la pieza.
- Avisos y errores del robot en la cabecera (p. ej. «Depósito de agua bajo»).
- **Reenvío opcional de ajustes** y **de zonas antes de cada limpieza**, para robots que a veces los
  ignoran al arrancar «en frío» (desactivados por defecto). Se conservan las zonas creadas en la app
  oficial; si las prohibidas no se pueden enviar, no se empieza a limpiar.

### 🚪 Habitaciones
- Nombre, **tipo de estancia** (con icono) y **tipo de suelo** (madera, azulejos,
  alfombra, suave) por habitación, dibujado en el mapa con textura.
- **Unir** y **separar** habitaciones directamente sobre el mapa.
- **Metros cuadrados** por habitación y total de la casa.

### 🚫 Zonas
- **Prohibidas**, **sin fregona** y de **doble pasada (x2)**: se dibujan como
  rectángulos sobre el mapa, se mueven/redimensionan y se envían al robot
  (`set_virwall`/`set_area`). Persistentes y **por mapa**.
- Adopta automáticamente las zonas creadas en la app oficial de Cecotec.
- Se reenvían al robot si este las pierde tras un reinicio (sin acumularlas si controlas
  el robot desde dos servidores).

### ⏰ Horarios
- Editor visual: nombre, hora, días, **habitaciones y modo por habitación**
  (`setOrder6090`). Activar/desactivar, editar y borrar. Persistentes y **por mapa**.
- Se sincronizan en ambos sentidos con el robot (importa los que falten, incluidos los
  de la app oficial; sube los de Clean Assistant).
- El robot se pone en hora al conectar (`set_time`) para que **disparen a la hora
  correcta** aunque lleve tiempo sin nube (con zona horaria de Home Assistant).

### 🏠 Mapas de la casa
- Listar, **cambiar**, renombrar, **crear** (remapea la casa) y **borrar** mapas —
  también el activo o el último (el robot se queda sin mapa para empezar de cero).
- Al crear el **primer** mapa se borran los anteriores del robot, evitando los **mapas
  duplicados/fantasma** que el Conga acumulaba con cada mapeo.
- Zonas y horarios se asignan al **mapa correcto** al cambiar.
- **Historial de planos**: Clean Assistant guarda versiones anteriores de cada plano (hasta
  diez por mapa, de veinte mapas) para verlas o descargarlas, aunque el robot pierda su mapa.
  Son de consulta: para navegar, el robot sigue necesitando su propio mapa.

### 📊 Historial de limpiezas
- Pestaña **Actividad**: cada limpieza (tipo manual/programada, habitaciones, m²,
  duración, día y hora) y los avisos/errores del robot.
- Si una **limpieza programada se deja habitaciones** (una puerta cerrada, por ejemplo), lo dice ahí y con una
  notificación de Home Assistant. Solo en los modelos que informan de la habitación en la que están.
- Se nutre también de los **informes que el robot sube** (ingeridos sin nube).

### 🔐 Independencia de la nube y copia de seguridad
- Suplantación de **control + OTA + historial** para funcionar 100% local (ver arriba).
- **Auto-provisión local** de la identidad del robot (sin nube ni datos guardados).
- **Copia de seguridad**: exporta/importa por un lado la **configuración** (mapas,
  zonas, horarios) y por otro la **identidad del robot** («llave de recuperación») para
  mover o restaurar en otro servidor.
- **Copias automáticas** de mapas, nombres de habitación, zonas y horarios: una al día y otra antes
  de lo que pueda perderlos. Se restauran en Ajustes → Copia de seguridad.
- **Informe de diagnóstico** (Ajustes): versión, modelo, estado y registro sin datos privados, para
  adjuntarlo a un issue.

### 📱 Home Assistant y móvil
- **Puente MQTT** (autodiscovery): dispositivo **Conga** (con tu modelo real: 8090 Ultra,
  4690 Ultra…) con aspiradora, batería/área/tiempo, consumibles, botón por habitación,
  selectores de potencia/agua/mopa/modo/base/**frecuencia de vaciado**, switches de no
  molestar/voz/OTA/turbo/doble pasada, volumen, sensor «Falta agua» y un switch por
  horario. Montado **encima** del mismo robot (sin un segundo servidor). Se activa solo
  con el broker de HA.
- **El mapa como imagen** (entidad `image` **Conga Mapa imagen**), lista para una tarjeta de
  imagen o de aspiradora, con cada habitación de su color y con su nombre, y la misma orientación que Clean
  Assistant. Solo se publica cuando cambia el mapa, así que es muy ligera (~30 KB). **Mapa en vivo** opcional
  (Ajustes → Mapas de la casa): robot y recorrido cada 5–30 s (lo eliges tú) mientras limpia. En sus atributos
  van los `calibration_points` píxel ↔ metros para tarjetas de mapa interactivas. Ejemplo:
  ```yaml
  type: picture-entity
  entity: image.conga_conga_mapa_imagen
  show_state: false
  ```
  También funciona como mapa de [vacuum-card](https://github.com/denysdovhan/vacuum-card)
  (gracias a zjuanma por probarlo):
  ```yaml
  type: custom:vacuum-card
  entity: vacuum.conga_conga
  map: image.conga_conga_mapa_imagen
  map_refresh: 30
  ```
- **Extras listos para usar** ([guía](docs/home-assistant.es.md)): **blueprints** de un clic
  (limpiar cuando salgáis todos, avisar cuando el robot necesita ayuda, recordatorio de
  consumibles), **tarjetas de mapa** con un marcador del robot que se mueve al momento, botones de
  habitación sobre el mapa y **órdenes de voz** con Assist (*«limpia la cocina»*).
- **Salud de la batería** (todos los modelos, Ajustes → Consumibles): ciclos de carga, consumo por
  m² y por minuto al limpiar, velocidad de carga por debajo y por encima del 80 % y una **salud
  estimada** que compara las limpiezas recientes con las primeras (aparece a partir de 10
  limpiezas válidas). También como sensores de Home Assistant. Idea de mactron254, al estilo de
  Vacuum_Agent.
- **Aviso de limpiar los sensores** (todos los modelos): Clean Assistant cuenta las horas de trabajo
  del robot y avisa de limpiar los sensores (precipicio, bumper, láser, contactos de carga) cada
  **35 h**, como la app oficial de la generación 3xxx/4xxx. Fila «Sensores» en Ajustes →
  Consumibles y en Home Assistant: **Conga Limpiar sensores** (binary sensor de problema, para
  notificaciones), el sensor de horas y el botón **Conga Sensores limpiados** para ponerlo a 0.
  Idea de mactron254.
- Interfaz **táctil**: dibujar zonas, separar/unir habitaciones y seleccionar
  habitaciones a dedo, sin que la página haga scroll.

### 🏡 Ejemplo: el Conga sobre un plano 3D
Lo que se puede construir con los datos MQTT de Clean Assistant. **miajed** modeló su casa en
Sweet Home 3D y dibuja el Conga en directo encima: posición del robot calibrada habitación por
habitación, el recorrido de limpieza y una máscara de oclusión para que el robot se "esconda"
bajo camas y muebles. Todo local, con los datos `pose`, habitación actual, `map` y `trail` de
Clean Assistant.

<p align="center">
  <img width="640" alt="El Conga moviéndose en directo sobre un plano 3D en Home Assistant (de miajed)" src="https://github.com/user-attachments/assets/b8a71d3e-9205-4bdc-b121-f0382ae867d5" />
  <img width="300" alt="Ventana del Conga personalizada en Home Assistant (de miajed)" src="https://github.com/user-attachments/assets/5fd5ebe4-fdfb-4e7a-93da-3d39d6bd9c29" />
</p>

Cómo está hecho (Sweet Home 3D, `picture-elements`, calibración, máscara de oclusión, tarjetas
Mushroom): [la explicación de miajed en el issue #2](https://github.com/miguelsg29/clean-assistant/issues/2#issuecomment-6414874341)
(en inglés).

### 🌍 Idiomas y actualizaciones fáciles
- Interfaz **en 9 idiomas** — español, inglés, alemán, italiano, francés, portugués, neerlandés,
  catalán y polaco. Se elige en la cabecera; detecta el idioma del navegador automáticamente.
- El add-on de Home Assistant se distribuye como **imagen precompilada**, así que las
  **actualizaciones son rápidas** (se descargan, no se compilan en tu equipo) y con barra
  de progreso real.

## Arquitectura

```
   Conga 8090 Ultra
       │  (DNS: dominios de Cecotec → este servidor)
       ▼
┌───────────────────────────────────────────────────────┐
│                Clean Assistant (backend)               │
│   RealRobot   → control TLS+WebSocket (9090)           │
│   cloud_stub  → OTA (8001) + historial (8002/8006)     │
│   conga_core  → protocolo + estado + mapa (Protobuf)   │
│   backend/app → FastAPI: REST + WebSocket + estáticos  │
│                 + puente MQTT opcional para HA         │
└───────────────────────────┬───────────────────────────┘
                            ▼
              Navegador / móvil  ·  Home Assistant (MQTT)
```

El robot conecta a Clean Assistant creyendo que es la nube de Cecotec. `RealRobot`
termina el TLS 1.2, hace el handshake WebSocket y responde login (JWT sintético),
heart-beat y report_data; `cloud_stub` responde OTA e historial. La interfaz web y el
puente MQTT se montan sobre el mismo robot. Hay un `MockRobot` con la misma interfaz
(`.state`, `command(control)`, `tick()`) para desarrollar sin un Conga.

## Puesta en marcha (desarrollo)

```bash
pip install -r requirements.txt
uvicorn backend.app:app --reload --port 8000   # robot simulado (CONGA_MODE por defecto)
python tests/run.py                             # pruebas (robots simulados, sin datos reales)
```

Abre **http://localhost:8000**: pulsa *Iniciar* y observa el estado en vivo (WebSocket).

### Modo real (contra tu Conga)

1. Copia `.env.example` a `.env` y pon `CONGA_MODE=real`. **No hace falta rellenar los
   IDs del robot**: se autoconfiguran solos (ver abajo).
2. Redirige por DNS los dominios de Cecotec (los de la instalación en HA) a la IP de
   esta máquina y abre los puertos **9090, 8001, 8002 y 8006**. Los certificados se
   generan solos (openssl, con el SAN de todos los dominios) si no existen.
3. Arranca (`uvicorn backend.app:app`) y reinicia el robot (corte de luz). En el log
   verás `[robot] LOGIN` y el estado real en la interfaz.

**Autoconfiguración (primer arranque).** Clean Assistant obtiene la identidad del robot
en este orden, sin que tengas que meter nada:

1. **Local, del propio robot** (preferente, sin nube): aprende DID, número de serie y
   modelo de las peticiones que el robot hace (OTA/historial), la MAC de la tabla ARP, y
   acuña el identificador de cuenta. Se guarda en `identity.json`.
2. **Pasarela a la nube** (reserva): si solo rediriges `tcp-cecotec`, captura la
   identidad de la respuesta de login de la nube real y pasa a local.
3. **Manual / llave de recuperación**: rellena los IDs a mano o importa una identidad
   exportada.

Puedes elegir el modo en **Ajustes → Modo de funcionamiento** (Local / Cloud + Local).

> **Cloud + Local y la app oficial:** la app oficial también se conecta a `tcp-cecotec.3irobotix.net`. Si tu reescritura DNS vale para toda la red, un móvil conectado a tu WiFi acaba en Clean Assistant en vez de en la nube. Aplica la reescritura **solo a la IP del robot** (p. ej. AdGuard Home: `||tcp-cecotec.3irobotix.net^$dnsrewrite=<IP_HA>,client=<IP_ROBOT>`) o usa la app con datos móviles.

## Docker

```bash
cp .env.example .env          # pon CONGA_MODE=real
docker compose up -d --build
```

La web queda en `http://este-host:8000` y los servidores del robot en `:9090` (control)
y `:8001/:8002/:8006` (OTA/historial). Pon tu zona horaria en `TZ` (`.env`, Europe/Madrid por
defecto) para que los horarios salten a su hora. Los certificados, mapas, zonas, horarios,
historial, identidad y vista se guardan en `./data` (persistente). Para un Conga antiguo
(3090 / 3490 / 4090 / 5090) pon `CONGA_BACKEND=legacy` en el `.env`; usa los puertos `4010/4030/4050`.

**Varios robots (experimental, de momento solo con Docker, robots que usan el puerto 9090):** una instalación puede manejarlos todos,
con el DNS de todos apuntando a la misma IP. El de siempre no cambia, pero tiene que estar ya configurado (con
su DID y su número de serie). Para añadir otro:

1. Exporta su identidad («llave de recuperación») desde la instalación que lo maneja ahora (tiene que llevar su
   DID y su número de serie) y detén esa instalación.
2. Guárdala como `./data/robots/<SN>/identity.json`, con el número de serie del robot como nombre de la
   carpeta. Para conservar sus mapas, zonas, horarios e historial, copia antes ahí el resto de su `data`.
3. Si quieres, añade al fichero `"name"` (cómo se llama en la web) y `"mqtt_node"` (su nombre en los topics MQTT;
   si no, `conga_<DID>`). Si ya estaba en Home Assistant con su propio `MQTT_NODE`, pon ese mismo. Cada robot
   necesita uno distinto; el del robot de siempre es `conga8090` si no lo has cambiado.
4. Reinicia. Arriba aparece un selector para pasar de un robot a otro. Si no sale, el registro dice por qué en
   las líneas `[robots]`.

Para volver a tener solo el de siempre, saca de ahí la carpeta `robots` y reinicia. También vale una
instalación por robot, cada una con su `.env`, su carpeta de datos y su **`MQTT_NODE`**; dos robots que usen el
puerto 9090 necesitan entonces dos IP en el equipo, con el DNS de cada robot apuntando a la suya.

**Seguridad:** la interfaz web y la API **no tienen autenticación por defecto**. En la app de Home
Assistant no hace falta (solo se abren por ingress, con tu sesión de HA); con Docker el puerto 8000
queda publicado, así que cualquiera que llegue a él puede manejar el robot. No lo expongas a internet
y pon **`UI_PASSWORD`** en el `.env`: el navegador la pedirá (con el usuario que quieras) para la
interfaz, la API y el WebSocket, y las órdenes solo se aceptarán desde la propia página. Está
desactivada mientras no la definas. Detrás de un proxy inverso que reescriba `Host`, conserva
`X-Forwarded-Host`.

## App de Home Assistant (ingress)

Este repositorio **es también un repositorio de Apps de Home Assistant** (add-ons; ver
«Instalación en Home Assistant»). La interfaz se abre desde la barra lateral (ingress,
con la sesión de HA). La app lee del Supervisor la **zona horaria** y la **IP LAN**
del host (para las instrucciones de DNS), coge el broker **MQTT** de HA solo, y abre los
puertos del robot (9090/8001/8002/8006).

El add-on se distribuye como **imagen precompilada multi-arquitectura** (aarch64/amd64),
construida por GitHub Actions y publicada en GHCR en cada release. Home Assistant la
**descarga** en vez de compilarla en tu equipo, así que las **actualizaciones son rápidas
y con barra de progreso real** — sin compilar en el dispositivo.

## Estructura

```
clean-assistant/
├── conga_core/           # núcleo del protocolo (fuente de la verdad, compartible)
│   ├── commands.py       # constructores de comandos (set_mode, setOrder6090, …)
│   ├── state.py          # RobotState desde report_data
│   ├── map.py            # decodificador de mapa (zlib + Protobuf)
│   ├── mapimage.py       # mapa como imagen PNG para Home Assistant
│   ├── robot.py          # RealRobot: servidor TLS+WebSocket de control (9090)
│   ├── server.py         # el puerto 9090 cuando hay varios robots
│   ├── ws.py             # utilidades WebSocket (handshake, frames)
│   ├── config.py         # identidad del robot + JWT sintético
│   ├── jsonstore.py      # ficheros de datos: guardado de una vez y recuperación
│   ├── legacy/           # backend Conga 3090 / 3490 / 4090 / 5090 (TCP 4010/4030/4050)
│   ├── robeye/           # backend Rowenta X-plorer Serie 80 (API HTTP local)
│   └── tuya/             # backend Conga sobre Tuya (protocolo local)
├── backend/
│   ├── app.py            # FastAPI: REST + WebSocket + estáticos + orquestación
│   ├── robot_context.py  # todo lo que es de un robot
│   ├── robots.py · robot_path.py                        # varios robots: cuáles hay y a cuál va cada petición
│   ├── cloud_stub.py     # suplanta OTA (8001) e historial (8002/8006); auto-provisión
│   ├── maps.py · zones.py · schedules.py · history.py   # datos persistentes, por mapa
│   ├── battery.py · sensors.py · due.py                 # salud de la batería, aviso de sensores, lo que toca
│   ├── backups.py · diag.py · auth.py                   # copias, informe de diagnóstico, contraseña
│   ├── mqtt_bridge.py    # puente Home Assistant (autodiscovery), opcional
│   ├── i18n.py           # traducciones de las entidades de Home Assistant
│   ├── mock.py           # robot simulado
│   └── static/           # frontend (index.html)
├── tests/                # pruebas automáticas (python tests/run.py)
├── tools/                # Wi-Fi para Conga antiguos, sonda TLS
├── docs/ · blueprints/ · assist/   # guía de Home Assistant, blueprints y frases de voz
├── requirements.txt
├── Dockerfile            # imagen Docker independiente
├── docker-compose.yml    # despliegue con Compose
├── repository.yaml       # este repo como repositorio de Apps de HA (add-ons)
└── clean_assistant/      # app de Home Assistant (add-on/ingress)
    ├── config.yaml · translations/
    ├── DOCS.md · CHANGELOG.md
    ├── Dockerfile
    └── run.sh
```

## Estado

**Funcional y verificada de punta a punta con un Conga 8090 Ultra real.** El robot
funciona **100% en local** (control + OTA + historial suplantados) y se **autoconfigura
sin nube** desde el primer arranque. Consulta [`clean_assistant/CHANGELOG.md`](clean_assistant/CHANGELOG.md)
para las novedades de cada versión.

## Robots compatibles

Desarrollada y verificada de punta a punta con un **Conga 8090 Ultra**. Como estos robots
comparten la misma pila de nube (3irobotix: TLS + WebSocket + JSON), **otros modelos Conga
de esa plataforma también funcionan**. Confirmados hasta ahora:

- **Conga 8090 Ultra** — desarrollada y verificada de punta a punta
- **Conga 4690 Ultra** — confirmado por un usuario de la comunidad
- **Conga 9090** — confirmado por un usuario de la comunidad
- **Conga 7090** — confirmado por usuarios de la comunidad (`CECOTECCRL30V-7003`; 7090 IA: `CECOTECCRL30V-7004`)
- **Conga 6090** — confirmado por usuarios de la comunidad (`CECOTECCRL30S-1001`)
- **Conga 3890** — confirmado por usuarios de la comunidad (`CECOTECCRL20S-1001`; 3890 Ultra: `CECOTECCRL20S-2001`)

Home Assistant muestra el modelo real (según el `project_type` del robot). Si pruebas otro
modelo, [abre un issue](https://github.com/miguelsg29/clean-assistant/issues) con tu
`PROJECT_TYPE` y qué funciona o no — lo añado para que se reconozca por su nombre.

### Conga antiguos (3090 / 3490 / 4090 / 5090) — backend `legacy` (experimental)

La generación antigua de 3irobotix habla **otro protocolo**: TCP en claro en los puertos
**4010 / 4030 / 4050** con tramas binarias + Protobuf (el que implementan
[Congatudo](https://github.com/congatudo/Congatudo) / [`@agnoc/core`](https://github.com/congatudo/agnoc)),
en vez de TLS + WebSocket en el 9090. **El número de modelo no indica la generación**: por
ejemplo, el 4690 usa el protocolo nuevo y el 4090 el antiguo.

Desde la **v0.25.0** Clean Assistant incluye un segundo backend para ella, portado a Python
desde `@agnoc/core` y validado contra una **captura de tráfico real de un Conga 4090** (gracias a
[@mactron254](https://github.com/miguelsg29/clean-assistant/issues/12)): nuestras respuestas, el
mapa en vivo y la orden de limpiar habitaciones coinciden byte a byte con las reales. Desde la
**v0.38.2** además está **probado en vivo de principio a fin en un 4090 real** por
[@NotasAnte](https://github.com/miguelsg29/clean-assistant/issues/12) (habitaciones, horarios, zonas
prohibidas, reconexiones). Sigue como **experimental** hasta que lo prueben más modelos — se agradece
mucho el feedback.

**¿Robot sin Wi-Fi?** (batería nueva, reseteo de fábrica, o la app de Cecotec ya no te deja
entrar): no necesitas la app. [`tools/conga_wifi.py`](tools/conga_wifi.py) le da la Wi-Fi como
lo hace la app, por la red de emparejamiento del propio robot y sin nube ni cuenta:
`python tools/conga_wifi.py` (Linux con NetworkManager; `--manual` en cualquier sistema si te
unes tú a la red `CongaLaser_*`). Hace falta una red de **2,4 GHz**, y el nombre y la contraseña
viajan sin cifrar por la red abierta del robot: hazlo sin nadie cerca. Los detalles están al
principio del script.

1. En la **Configuración** de la app, pon **`BACKEND`** en **`legacy`** y reinicia la app.
2. Apunta **`cecotec.das.3irobotix.net`** a la **IP de Home Assistant**, con tu servidor DNS
   (AdGuard Home, Pi-hole, router) o, si tienes root en el robot, en su `/etc/hosts` (el mismo
   método que Congatudo). El robot usa ese único host para los tres puertos. Para cortar del
   todo con la nube de Cecotec (sin actualizaciones de firmware), redirige también los demás
   dominios que usa Congatudo; Clean Assistant los muestra en **Ajustes → Configuración de red**.
3. **Reinicia el robot.** No hay que rellenar IDs: el robot se identifica al conectar.

**Implementado:** estado, batería y avisos · mapa en vivo con habitaciones, posición del robot,
base, recorrido y paredes virtuales · iniciar / pausar / reanudar / volver a la base / localizar ·
succión y agua · limpieza por habitaciones · limpieza por zonas · paredes virtuales · control
manual · voz, horario silencioso, turbo en alfombras, doble pasada · consumibles · historial ·
**horarios** · renombrar, unir y dividir habitaciones · los mapas del robot en la lista de mapas ·
**ir a un punto** (tocando el mapa) · **reiniciar el mapa** y guardar o descartar el nuevo · mapa
persistente · la red WiFi del robot.

**Los horarios funcionan distinto:** esa generación liga cada horario a un *plan* de
habitaciones compartido en el robot, que no permite los horarios por habitación de Clean
Assistant. Por eso **los ejecuta el propio Clean Assistant** a su hora, con la misma limpieza
por habitaciones que "Ejecutar ahora" (salen como *Programada* en el historial). Home Assistant
tiene que estar encendido para que salten.

**Conviene saber:**
- El robot informa en `fault` de **códigos de estado 21xx** de la base/estación (p. ej., 2110
  al arrancar, 2102/2104 volviendo, 2103/2104/2105 en la base). **No son errores**: Clean
  Assistant no los trata como tales y el robot conserva su estado normal.
- El robot no informa de qué habitación está limpiando; Clean Assistant **la deduce de su
  posición en el mapa**, y el historial lista las habitaciones a partir de eso.
- Una peculiaridad del robot: si mandas **"ir a un punto"** a mitad de una limpieza y después
  **"volver a la base"**, el robot puede pasar varios minutos buscando la base (unos 15 en una
  prueba con un 4090) antes de llegar a ella por sí solo.
- **Conga 5090:** limpieza por habitaciones, zonas prohibidas y un mapa de 13 habitaciones, confirmados en uno real por @lqtx (#69).
- En un 4090, **el nivel "Eco" apaga el ventilador** (solo giran los cepillos), así que Clean
  Assistant lo llama **"Sin succión"** en estos modelos. El robot guarda como mucho
  **10 zonas prohibidas**. Medidas, comandos para comprobarlo en tu robot y más peculiaridades: [Notas del Conga 4090](docs/conga-4090.es.md).

**Aún no:** borrar mapas. Las zonas "sin fregona" no existen en esa
generación. Home Assistant lo muestra como **"Conga 3xxx/4xxx (legacy)"**.

### Rowenta X-plorer Serie 80 — backend `robeye` (experimental)

Clean Assistant ya no es solo para Conga. Desde la **v0.32.0** también controla el **Rowenta
X-plorer Serie 80** (plataforma **RobEye** de RobArt, la misma de los robots ROMY) a través de
la **API HTTP local** del propio robot (puerto 8080): sin nube y sin DNS que redirigir.
Probado de principio a fin con un X-plorer Serie 80 real (firmware SER80-1.2.3).

1. En la **Configuración** de la app, pon **`BACKEND`** en **`robeye`**.
2. Opcional: pon en **`ROBOT_IP`** la IP del robot. Si la dejas vacía, o la IP cambia (DHCP),
   Clean Assistant encuentra el robot solo en tu red y lo reconoce por su identificador.
3. Reinicia la app. Si usabas la integración **ROMY** de Home Assistant para este robot, puedes
   quitarla: Clean Assistant la sustituye (conserva los mismos IDs de entidad si los usan tus
   automatizaciones).

**Implementado:** estado, batería y avisos · mapa en vivo con habitaciones, paredes, base,
zonas prohibidas y posición del robot · limpiar toda la casa (con el mapa guardado) o las
habitaciones elegidas · pausa / continuar / volver a la base · los 4 niveles de succión del
robot · modo bordes y limpieza a fondo (doble pasada) · nombre, tipo y suelo de cada
habitación · **zonas prohibidas** (crear, mover, borrar) · **mapas**: crear uno nuevo, cambiar y
borrar · **unir y dividir habitaciones** · historial con m², tiempo y habitaciones (del propio robot) · horarios de Clean
Assistant · los horarios guardados en el robot (se muestran y se pueden importar) · contadores
de mantenimiento por pieza · estadísticas totales en Home Assistant (distancia, tiempo, área y
número de limpiezas) · MQTT / Home Assistant.

**Todavía no:** modo fregado (pendiente de probar con el depósito de agua puesto) y crear o
editar los horarios propios del robot (se muestran y se pueden importar).

### Conga sobre Tuya (8290…) — backend `tuya` (experimental)

Algunos Conga nuevos (el **8290** y el **Eternal Max Ultimate**, confirmados por usuarios de la comunidad, y otros con la app «ThingClips» de Cecotec) funcionan sobre
**Tuya** en vez de 3irobotix. Desde la **v0.35.0** Clean Assistant habla con ellos
**directamente en tu red** con el protocolo local de Tuya (**3.3** y **3.4**, puerto 6668), sin
nube ni DNS que redirigir. Hecho a partir del esquema y los registros que compartió
[@ftorrealbaa](https://github.com/ftorrealbaa) ([#8](https://github.com/miguelsg29/clean-assistant/issues/8))
y **confirmado por esa misma persona en un 8290 real**.

Necesitas el **ID de dispositivo** y la **local key** del robot (una clave de 16 caracteres con
la que Tuya cifra el tráfico local). Si el robot está emparejado con la app **Smart Life /
Tuya Smart**, el [asistente de tinytuya](https://github.com/jasonacox/tinytuya#setup-wizard---getting-local-keys)
los obtiene. Con la app de Cecotec, mira cómo se hizo en
[#8](https://github.com/miguelsg29/clean-assistant/issues/8). Trata la local key como una
contraseña: no la publiques nunca.

1. En la **Configuración** de la app, pon **`BACKEND`** en **`tuya`**.
2. Rellena **`TUYA_DEVICE_ID`**, **`TUYA_LOCAL_KEY`** y **`TUYA_VERSION`** (3.3 en los dos).
3. Opcionalmente pon **`ROBOT_IP`**. Si lo dejas vacío, o la IP cambia, Clean Assistant busca el
   robot en tu red y lo reconoce por su local key.
4. Reinicia la app.

**Implementado:** estado, batería y avisos (los 30 códigos de fallo del robot) · limpiar toda la
casa · pausa / continuar / volver a la base · localizar · control manual · succión (Off, Eco,
Normal, Turbo) y nivel de agua · modos Auto, Limpieza completa, Fregado, Bordes, Espiral y
Espiral cuadrada · turbo en alfombras · no molestar · sonido y volumen · vaciar la base ·
consumibles (vida restante del propio robot, con reinicio) · estadísticas totales · MQTT / Home
Assistant.

**Todavía no:** el **mapa** (el robot solo lo manda a la nube de Tuya, no por la red local) y,
por tanto, habitaciones, zonas y horarios.

## Apoyar el proyecto

Clean Assistant es gratis y 100% local. Si te resulta útil, puedes apoyar el desarrollo (y
comprar más robots para dar soporte a otros modelos): ☕ **[ko-fi.com/miguelsg29](https://ko-fi.com/miguelsg29)** — totalmente opcional, ¡gracias!

### 💛 Quienes apoyan el proyecto

Gracias a todas las personas que han apoyado Clean Assistant:

- [@miajed](https://github.com/miajed) — el primer apoyo que recibió el proyecto ☕
- Una persona anónima ☕

## Licencia

[MIT](LICENSE). Proyecto independiente de ingeniería inversa para interoperabilidad y uso
personal — **no afiliado, respaldado ni autorizado por Cecotec, 3irobotix, Rowenta / Groupe SEB,
RobArt ni Tuya**. «Conga», «Cecotec», «Rowenta» y «X-plorer» son marcas de sus respectivos
propietarios. Úsalo bajo tu propia responsabilidad.
