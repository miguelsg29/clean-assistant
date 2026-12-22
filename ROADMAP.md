# Clean Assistant — Roadmap

Ideas y trabajo pendiente para seguir mejorando Clean Assistant. Estado de referencia:
**v0.39.0**. (¿Sugerencias? Abre un [issue](https://github.com/miguelsg29/clean-assistant/issues).)

---

## ✅ Ya hecho (para no repetir)

### Robots compatibles (4 backends)
- **Gen. nueva Cecotec** (`new`): 8090 / 4690 / 9090 Ultra / 6090 / 7090 / 7090 IA / 3890 /
  3890 Ultra, reconocidos por su `project_type`. Cada modelo limpia habitaciones como su app
  oficial (orden directa, plan o horario inmediato). *(v0.37)*
- **Conga antiguos 3090 / 3490 / 4090** (`legacy`, experimental): protocolo TCP portado de
  `@agnoc/core`; habitaciones, mapas, horarios, «Ir aquí», mapa nuevo pendiente; probado en vivo en un 4090 real (#12). *(v0.25–v0.38)*
- **Rowenta X-plorer Serie 80** (`robeye`, experimental): API local del robot; mapa, habitaciones,
  limpieza completa y por habitaciones, estado «Volviendo a la base». *(v0.32–v0.34)*
- **Conga sobre Tuya — 8290** (`tuya`, experimental): protocolo Tuya 3.3/3.4 en local con la
  local key; confirmado con un robot real. Modos Bordes/Espiral con la trama de inicio de la
  app; mando manual. Sin mapa. *(v0.35–v0.37)*

### Funciones
- **Mapa real** en vivo con habitaciones, posición, **traza del recorrido**, zoom/pan, girar/espejo
  por mapa; nombres que no se mueven ni se pisan.
- **Limpieza**: iniciar/pausar/reanudar, a base, localizar, por habitaciones y completa;
  succión/agua/mopa/modo, doble pasada, turbo alfombras, tipo de base, frecuencia de vaciado,
  voz+volumen, no molestar, OTA (off por defecto). Se recuerdan los últimos ajustes. *(v0.31.7)*
- **Control manual**: mando de 4 flechas + joystick en el mapa.
- **Habitaciones**: nombre, tipo, suelo, unir/separar, m² por habitación.
- **Zonas** por mapa: prohibida, sin fregona, x2; adopta las de la app oficial.
- **Horarios** por mapa con modo por habitación, sincronizados en ambos sentidos; planes
  sugeridos; ejecutar un plan bajo demanda.
- **Actividad**: historial paginado, habitaciones en orden de limpieza y **estadísticas totales**.
  *(v0.27.0)*
- **Salud de la batería** y **aviso de limpiar los sensores** cada 35 h. *(v0.28–v0.29)*
- **Diccionario de avisos** (códigos oficiales en 9 idiomas) + sensor «Conga Aviso».
- **Independencia de la nube**: suplanta control+OTA+historial; auto-provisión; copia de
  seguridad + «llave de recuperación».
- **Home Assistant (MQTT)**: `vacuum` + sensores + controles + horarios + consumibles; modelo
  real; posición (x/y/ángulo y **x_pct/y_pct** sobre la imagen); habitación actual; mapa como
  geometría y como **imagen PNG** con calibración; **mapa en vivo con intervalo de 5–30 s**;
  botón «Limpiar toda la casa»; **idioma de las entidades**; aviso si se pierde MQTT.
  *(v0.28–v0.36)*
- **Multiidioma**: 9 idiomas (ES/EN/DE/IT/FR/PT/NL/CA/PL); imagen precompilada en GHCR.
- Asistente de primer arranque (DNS + crear mapa).
- **Extras para Home Assistant** ([guía](docs/home-assistant.es.md)): 3 blueprints (limpiar al
  salir todos, avisar cuando necesita ayuda, recordatorio de consumibles), tarjetas de mapa con
  marcador del robot y botones de habitación, y «limpia la cocina» por voz con Assist.
- **Pruebas automáticas en el repositorio** (`tests/`, robots simulados y datos inventados) que se
  ejecutan en la CI en cada push y PR.
- **Reenviar zonas y ajustes antes de limpiar** (opcional) y **marcador del robot que se desliza**
  en el mapa de la web (gracias a @m-l). *(v0.37)*
- **Robustez con la comunidad** *(v0.37–v0.38)*: estado estable con mensajes parciales, nunca
  responder al robot con una identidad de ejemplo, «sin agua» = 0 en el 3890, horarios de la app
  oficial sin reescribir, autodiscovery solo si cambia, aviso de los ajustes que cambia el primer
  arranque.
- **Contraseña opcional** para la web y la API (`UI_PASSWORD`, Docker). *(v0.38.2)*
- **Limpiar una zona dibujada al momento** y **«Limpiar lo que toca»** (también en HA). *(v0.39)*
- **Copias automáticas** e **informe de diagnóstico** sin datos privados. *(v0.39)*
- **Datos a prueba de cortes de luz**: guardado de una vez y recuperación de la copia. *(v0.39)*
- **CI que construye y arranca las dos imágenes** (Docker y add-on). *(v0.39)*

---

## 🧭 Pendiente / próximas mejoras

### Rápidas (poco esfuerzo, buen valor)
- **Más modelos** en el mapa de `project_type` y más Conga sobre Tuya (según los confirmen
  usuarios).
- **Revisión de traducciones** por hablantes nativos.
- **Más blueprints** según lo que pida la comunidad (p. ej. limpiar después de comer).

### Medianas
- **3890: pausa desde el panel y «Crear mapa»** (no responden; falta capturar qué manda la app
  oficial) y el **aviso 522 al terminar la limpieza completa sin mopa** en el 3890 Ultra.
- **Historial de planos** (PR #33 de @D4n1984) y **confirmación de órdenes en `legacy`** (#35),
  pendientes de cambios.
- **Multi-robot en una instalación** (#48, @jguillen-lab), **en curso**: hechos la comprobación del
  número de serie en el login, `MQTT_NODE` y el estado agrupado por robot.
- **Zona dibujada desde HA** (hoy solo en la web) y confirmarla en más modelos.
- **Ir a un punto en la gen. nueva** (hoy «Ir aquí» solo existe en `legacy`).
- **Modos por habitación en la limpieza inmediata** (los botones sueltos usan el modo general).
- **Orden de limpieza de las habitaciones** elegido por el usuario.
- **Fecha estimada de cambio de cada consumible** según el uso real.
- **Nombre del robot escrito a mano para HA** (el de la app de Cecotec no llega en local).
- **Exportar el historial** (CSV) y **el mapa como PNG** desde la web.

### Grandes (más trabajo, muy visibles)
- **DNS integrado en el add-on** (mini-DNS) para no depender de AdGuard/Pi-hole: la mayor
  barrera de instalación. **Aplazado** por ahora.
- **Estadísticas en el tiempo**: m² y tiempo por semana/mes, desgaste de consumibles, miniatura
  del mapa por limpieza.
- **Gestión de mapas avanzada**: guardar, forzar que se rehaga, varios pisos (comandos del
  firmware aún sin exponer).
- **Alta 100% local (SoftAP)**: dar de alta un robot reseteado sin la nube de Cecotec. Falta
  capturar el protocolo de emparejamiento de la app oficial.
- **Más backends**: Ecovacs (#24), ROMY (API HTTP local), línea Conga X-Treme (X100/Y100, plataforma
  aún sin identificar, #29/#32); mapa en el backend `tuya`.
- **Copia nativa de los mapas del 4090 por SSH** (PR #36, en borrador hasta probar la
  restauración en un robot real).

### Robustez / adopción
- **Diagnóstico, segunda parte**: registro en vivo y versión de firmware del robot.
- **Estado «reconectando»** visible cuando el robot se cae.
- **Más pruebas**: un mapa de RobEye inventado (la prueba actual usa una casa real y no se sube) y
  más pruebas de la app completa (horarios, borrado de un mapa concreto).
- **Documentación/ayuda en la app** (tooltips, FAQ).
- **awesome-home-assistant**: enviar el PR a partir del **18-ene-2027** (regla de 6 meses).

### A futuro (nice-to-have)
- Más temas para la web.

---

## Prioridad sugerida

| Prioridad | Ítems |
|---|---|
| **Alta** | Multi-robot (en curso) · pausa y «Crear mapa» del 3890 |
| **Media** | Ir a un punto · Estadísticas en el tiempo · Fecha de consumibles |
| **Baja** | Más pruebas · orden de habitaciones · exportar · nice-to-have |
| **Aplazado** | DNS integrado |
