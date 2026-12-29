# Clean Assistant

*[Español más abajo](#español)*

## English

### Set up a Conga 3890, 4690, 6090, 7090, 8090 or 9090

1. Leave the options as they are and start the app. The robot's IDs fill themselves in.
2. In your DNS server (AdGuard Home, Pi-hole or router), point these domains to the Home Assistant IP:

   ```
   tcp-cecotec.3irobotix.net
   cecotec-ota.3irobotix.net
   eu-ota.3irobotix.net
   web-eu.3irobotix.net
   web-cecotec.3irobotix.net
   ```
3. Turn the robot off and on. Open Clean Assistant in the sidebar: the map appears after a moment.

Other robots need **Robot type** changed first:

| Robot | Robot type | You also need |
|---|---|---|
| Conga 3090, 3490, 4090, 5090 | `legacy` | Point only `cecotec.das.3irobotix.net` to Home Assistant |
| Rowenta X-plorer Serie 80 | `robeye` | Nothing else |
| Conga 8290 (Tuya) | `tuya` | The device ID and the local key |

### Entities in Home Assistant

With the **Mosquitto broker** app installed, the **Conga** device appears on its own. The MQTT options are only for an external broker.

### If something goes wrong

- **The robot doesn't connect:** check the DNS and turn the robot off and on. The **Log** tab must show `[robot] LOGIN`.
- **You lost room names, zones or schedules:** Settings → Backup → **Automatic backups**.
- **To ask for help:** Settings → **Diagnostic report**, and attach it to a [GitHub issue](https://github.com/miguelsg29/clean-assistant/issues). It leaves out private data.

Full guide: [README](https://github.com/miguelsg29/clean-assistant#readme).

## Español

### Poner en marcha un Conga 3890, 4690, 6090, 7090, 8090 o 9090

1. Deja las opciones como están y arranca la app. Los IDs del robot se rellenan solos.
2. En tu servidor DNS (AdGuard Home, Pi-hole o router), apunta estos dominios a la IP de Home Assistant:

   ```
   tcp-cecotec.3irobotix.net
   cecotec-ota.3irobotix.net
   eu-ota.3irobotix.net
   web-eu.3irobotix.net
   web-cecotec.3irobotix.net
   ```
3. Apaga y enciende el robot. Abre Clean Assistant en la barra lateral: el mapa aparece al poco.

Para otros robots, cambia antes el **Tipo de robot**:

| Robot | Tipo de robot | Además necesitas |
|---|---|---|
| Conga 3090, 3490, 4090, 5090 | `legacy` | Apuntar solo `cecotec.das.3irobotix.net` a Home Assistant |
| Rowenta X-plorer Serie 80 | `robeye` | Nada más |
| Conga 8290 (Tuya) | `tuya` | El ID de dispositivo y la local key |

### Entidades en Home Assistant

Con la app **Mosquitto broker** instalada, el dispositivo **Conga** aparece solo. Las opciones de MQTT son solo para un broker externo.

### Si algo falla

- **El robot no conecta:** revisa el DNS y apaga y enciende el robot. En la pestaña **Registro** tiene que salir `[robot] LOGIN`.
- **Has perdido nombres de habitación, zonas u horarios:** Ajustes → Copia de seguridad → **Copias automáticas**.
- **Para pedir ayuda:** Ajustes → **Informe de diagnóstico**, y adjúntalo a un [issue de GitHub](https://github.com/miguelsg29/clean-assistant/issues). No lleva datos privados.

Guía completa: [README](https://github.com/miguelsg29/clean-assistant/blob/main/README.es.md).
