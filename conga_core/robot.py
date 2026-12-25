"""RealRobot — servidor local que suplanta la nube de Cecotec para el Conga 8090.

Termina el TLS 1.2, hace el handshake WebSocket, responde login/heart-beat, recibe
report_data (→ estado) y envía comandos. Misma interfaz que MockRobot
(`.state`, `command(control)`, `tick()`), así el backend no distingue uno de otro.

Portado del puente MQTT probado (conga_mqtt_bridge.py), encapsulado en una clase.
"""
from __future__ import annotations
import base64
import hashlib
import json
import os
import socket
import ssl
import subprocess
import threading
import time

from . import jsonstore, ws
from . import commands as cmd
from . import map as cmap
from .config import WS_MAGIC, RobotConfig, load_identity, real_mac, real_sn, save_identity
from .net import enable_keepalive
from .state import RobotState, WARN_MESSAGES


def _now_ms() -> str:
    return str(int(time.time() * 1000))


class RealRobot:
    def __init__(self, cfg: RobotConfig, logger=print):
        self.cfg = cfg
        self.state = RobotState()
        self.map = None                # último mapa decodificado (dict del frontend)
        self.map_empty = False         # el robot no tiene mapa (se han borrado todos)
        self.reconnected = False       # acaba de (re)conectar -> re-enviar zonas al cargar mapa
        self.pose = None               # última pose del robot {x, y, angle} (celda recortada)
        self.trail = []                # traza del recorrido de la limpieza actual: [x,y] en METROS
        self._watch_ts = 0.0           # último lock_device mientras limpia
        self._path_log = 0.0           # último aviso del recorrido en el registro
        self._trail_last = None        # último punto de la traza (para el umbral de movimiento)
        self._trail_map = None         # map_head_id de la traza (reinicia al cambiar de mapa)
        self._last_fault_log = 0        # último faultCode ya registrado en el log (para no repetir)
        self._save_notice_ts = 0.0     # último noticeSaveMap: el robot pide guardar un mapa nuevo (#17)
        self.orders = []               # horarios REALES guardados en el robot (getOrder6090)
        self.planned_rooms = (0.0, [])   # (hora, ids) de la última limpieza por habitación pedida
        self.rooms_meta = lambda: {}   # {room_id: {name,type,material}} (app.py lo enlaza al mapa)
        self._oneoff = None            # horario inmediato pendiente de borrar {orderid, ts, started}
        self._prefs = {}               # últimos set_preference enviados {ctrltype: valor}
        self.on_update = None          # callback opcional (estado -> push)
        self.on_map = None             # callback opcional (mapa -> push)
        self.on_pose = None            # callback opcional (solo pose -> push ligero)
        self.on_orders = None          # callback opcional (horarios del robot -> push)
        self.captured = {}             # identidad capturada de la nube (auto-provisión)
        self.on_provision = None       # callback cuando se captura la identidad completa
        # si ya hay identidad, NO auto-provisionar (evita que el modo cloud manual vuelva
        # a local): la auto-provisión es solo para el primer arranque sin configurar.
        self._provisioned = cfg.configured
        self.log = logger
        self.link = getattr(cfg, "link_mode", "local")   # "local" | "cloud" (pasarela a la nube)
        self._sock = None
        self._cloud = None
        self._lock = threading.Lock()
        self._diag = {"quiet": 0, "info": 0}
        self._last_cells = None        # rejilla del último mapa emitido (para detectar cambios)
        self._last_zones = None        # firma de las zonas del último mapa (paredes virtuales)
        self._got_map = False          # ya llegó un mapa real del robot en esta sesión
        self._id_lock = threading.Lock()   # comprobar y aprender la identidad, de un login en un login
        self._foreign_log = {}         # {sn: hora} del último aviso de login de otro robot

    # ---------------- interfaz común (como MockRobot) ----------------
    def start(self):
        self._ensure_certs()
        threading.Thread(target=self._serve, daemon=True).start()

    def command(self, control: dict) -> dict:
        """Envía un objeto `control` al robot (envuelto en to_bind)."""
        self._note_planned(control)
        if control == cmd.pause():
            self._pause_ts = time.time()         # ver _apply_report: pausa que acaba «volviendo»
            if self.state.work_mode == 30:       # limpiando una zona: la pausa es la de ese modo
                control = cmd.pause_area()
            elif self.state.work_mode == 7 and self._points:      # limpiando puntos: ídem
                control = dict(self._points, ctrl_value=2)
            elif self._ignores_pause():
                self.log("  [robot] ya ha acabado las habitaciones e ignoraría la pausa: lo paro")
                control = cmd.cancel_home()
        elif control == cmd.resume() and self.state.work_mode == 31:
            control = cmd.start_area()
        elif control == cmd.resume() and self.state.work_mode == 9 and self._points:
            control = dict(self._points, ctrl_value=1)
        elif control == cmd.resume() or (control.get("control") == "set_mode" and control.get("type") in (0, 3)):
            self._pause_ts = 0.0
        if (control.get("control") == "setRoomClean" and control.get("ctrlValue") == 1
                and self.cfg.project_type in cmd.ROOMS_AS_ORDER and self.state.map_head_id):
            # el horario inmediato va sin agua, pero el 3890 parece comprobar su nivel de agua
            # GENERAL al arrancar (estado con waterlevel 12) y pide la mopa (522, #14): se pone a Off
            if self._prefs.get(2) != cmd.WATER["Off"]:
                self.command(cmd.water("Off"))
                self.log("  [robot] agua general a Off antes de limpiar habitaciones (sin mopa)")
            control = cmd.immediate_order(control.get("roomsID") or [], self.state.map_head_id,
                                          self.rooms_meta(), self.cfg.project_type)
            self._oneoff = {"orderid": control["order"]["orderid"], "ts": time.time(), "started": False}
            self._remember_oneoff(control["order"]["orderid"], True)
            self.log("  [robot] este modelo limpia habitaciones con un horario inmediato (como su app)")
        elif (control.get("control") == "setRoomClean" and control.get("ctrlValue") == 1
                and self.cfg.project_type in cmd.ROOMS_AS_PLAN and self.state.map_head_id):
            p = self._prefs
            control = cmd.run_plan(control.get("roomsID") or [], self.state.map_head_id,
                                   self.rooms_meta(), bool(control.get("clean_type")),
                                   p.get(1, 2), p.get(2, 10), p.get(15, 0), self.cfg.project_type)
            self.log("  [robot] este modelo limpia habitaciones ejecutando un plan (como su app)")
        elif control.get("control") == "set_preference":
            self._prefs[control.get("ctrltype")] = control.get("value")
        with self._lock:
            sock = self._sock
        if not sock:
            return {"ok": False, "error": "robot no conectado"}
        msg = {"tag": "sweeper-transmit/to_bind", "content": json.dumps(control)}
        try:
            ws.send(sock, json.dumps(msg))
            self.log(f"  --> robot: {control.get('control')}")
            return {"result": 0}
        except Exception as e:
            self.log(f"  [!] error enviando al robot: {e}")
            return {"ok": False, "error": str(e)}

    # el robot repite noticeSaveMap cada ~5 s mientras tiene un mapa nuevo sin guardar (#17)
    SAVE_NOTICE_TIMEOUT_S = 30

    def tick(self) -> RobotState:
        # el estado real llega por report_data; aquí solo caduca el aviso de mapa pendiente
        if self.state.pending_map and time.time() - self._save_notice_ts > self.SAVE_NOTICE_TIMEOUT_S:
            self.state.pending_map = False
            self._notify()
        self._cleanup_oneoff()
        self._keep_watching()
        return self.state

    WATCH_S = 60
    PATH_S = 5
    _path_ask = 0.0
    _points = None             # última limpieza por puntos (set_mult_navigation)
    _path_seen = 0.0

    def _keep_watching(self):
        """Mientras limpia o mapea, repite lock_device cada minuto, como la app oficial abierta: con
        ella el robot manda su posición mucho más a menudo que con la petición única del arranque. Y le
        pide el mapa: es en esa respuesta donde viene su recorrido completo (visto en un 8090)."""
        if self.link != "local" or self.state.state not in ("cleaning", "mapping", "returning"):
            self._watch_ts = self._path_ask = 0.0
            return
        if time.time() - self._watch_ts >= self.WATCH_S:
            self._watch_ts = time.time()
            self.command(cmd.lock_device(self.cfg.userid))
        if time.time() - self._path_ask >= self.PATH_S:
            self._path_ask = time.time()
            self.command(cmd.get_map())

    ONEOFF_START_TIMEOUT_S = 300
    PAUSE_TO_RETURN_S = 15

    def _ignores_pause(self) -> bool:
        """El 7090, al acabar las habitaciones, pasa a workMode 10 e ignora la pausa; cancelar la vuelta
        sí lo para, en 1 s (#37, @Nachox07). Solo ese modelo: el 6090 usa el 10 a mitad de limpieza (#9)."""
        return (self.cfg.project_type == "CECOTECCRL30V-7003" and self.state.work_mode == 10
                and self.state.state == "cleaning")

    def _note_planned(self, control: dict):
        """Apunta qué habitaciones se han pedido limpiar (desde CA, HA o la app oficial). Algunos
        modelos (3890 Ultra, #30) no informan cleaning_roomId: sin esto la actividad guardaba la
        limpieza como «toda la casa» y el sensor de habitación actual no cambiaba."""
        c = control.get("control")
        if c == "set_mult_navigation" and control.get("robotRoute"):   # para pausar/reanudar (también si
            self._points = {k: control.get(k) for k in                 # la lanzó la app oficial)
                            ("control", "ctrl_value", "mapid", "robotRoute")}
        ids = []
        if c == "setRoomClean" and control.get("ctrlValue") == 1:
            ids = control.get("roomsID") or []
        elif c == "setRoomCleanPlan":
            ids = [r.get("room_id") for r in ((control.get("order") or {}).get("roomPer") or [])]
        ids = [int(i) for i in ids if i is not None]
        if ids:
            self.planned_rooms = (time.time(), ids)

    # horarios inmediatos que ha creado CA (ROOMS_AS_ORDER), apuntados en disco: si CA se reinicia
    # antes de retirarlos, se quedaban en el robot y podían repetirse cada semana (#30). Solo se
    # borran los apuntados aquí, nunca un horario del usuario.
    ONEOFF_FILE = "oneoff_orders.json"

    def _oneoff_path(self):
        return os.path.join(self.cfg.data_dir, self.ONEOFF_FILE)

    def _remember_oneoff(self, orderid, add: bool):
        try:
            ids = set(jsonstore.load(self._oneoff_path(), [], kind=list, log=self.log))
            (ids.add if add else ids.discard)(int(orderid))
            jsonstore.save(self._oneoff_path(), sorted(ids), log=self.log)
        except Exception as e:
            self.log(f"  [robot] no se pudo apuntar el horario inmediato: {e}")

    def _purge_stale_oneoffs(self):
        ids = set(jsonstore.load(self._oneoff_path(), [], kind=list, log=self.log))
        if not ids:
            return
        current = (self._oneoff or {}).get("orderid")
        for o in self.orders:
            oid = o.get("orderid")
            if oid in ids and oid != current and not o.get("repeat"):
                self.log(f"  [robot] retiro un horario inmediato que quedó de antes ({oid})")
                self.command(cmd.delete_order(oid))
                self._remember_oneoff(oid, False)

    def _cleanup_oneoff(self):
        """Borra el horario inmediato cuando la limpieza termina (o si no arrancó en 5 min), para
        que no se quede en la lista ni se repita."""
        o = self._oneoff
        if not o:
            return
        st = self.state.state
        if st in ("cleaning", "paused", "returning"):
            o["started"] = True
            return
        if o["started"] or time.time() - o["ts"] > self.ONEOFF_START_TIMEOUT_S:
            if not o["started"]:
                self.log("  [robot] la limpieza por habitaciones no arrancó en 5 min; se retira el horario")
            self._oneoff = None
            self.command(cmd.delete_order(o["orderid"]))
            self._remember_oneoff(o["orderid"], False)

    # ---------------- servidor ----------------
    def _ensure_certs(self):
        cp, kp = self.cfg.cert_path, self.cfg.key_path
        if os.path.exists(cp) and os.path.exists(kp) and self._cert_has_san(cp):
            return
        self.log(f"[cert] generando certificados autofirmados (con SAN) en {cp}/{kp}...")
        # El robot VALIDA el hostname del certificado al conectar por TLS a CADA servicio:
        # control (tcp-cecotec), OTA (cecotec-ota/eu-ota) e historial (web-eu/web-cecotec).
        # Con un cert de solo CN=tcp-cecotec, el robot ACEPTA el control pero RECHAZA el OTA
        # (hostname distinto) y se queda en bucle sin poder arrancar. El SAN con comodines
        # cubre todos los subdominios de Cecotec, así el mismo cert vale para todo.
        san = ("subjectAltName=DNS:tcp-cecotec.3irobotix.net,DNS:web-eu.3irobotix.net,"
               "DNS:cecotec-ota.3irobotix.net,DNS:eu-ota.3irobotix.net,"
               "DNS:web-cecotec.3irobotix.net,DNS:*.3irobotix.net,DNS:*.3irobotics.net")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                        "-keyout", kp, "-out", cp, "-days", "3650", "-nodes",
                        "-subj", "/CN=tcp-cecotec.3irobotix.net", "-addext", san],
                       check=True, capture_output=True)

    def _cert_has_san(self, cp):
        """True si el cert ya trae el SAN de Cecotec. Sirve para no regenerar en cada
        arranque, pero SÍ actualizar un cert antiguo que solo tenía CN=tcp-cecotec (sin SAN),
        que hacía que el robot no completara el OTA."""
        try:
            r = subprocess.run(["openssl", "x509", "-in", cp, "-noout", "-ext",
                                "subjectAltName"], capture_output=True, text=True)
            return "3irobotix" in (r.stdout or "")
        except Exception:
            return True    # si no puedo comprobarlo, no regenero (no rompo un cert válido)

    def _serve(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=self.cfg.cert_path, keyfile=self.cfg.key_path)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            ctx.set_ciphers("ALL:@SECLEVEL=0")
        except Exception:
            pass
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", self.cfg.listen_port))
        s.listen(5)
        self.log(f"[robot] servidor escuchando en 0.0.0.0:{self.cfg.listen_port}")
        self._accept_loop(s, ctx)

    def _accept_loop(self, s, ctx):
        while True:
            try:
                raw, addr = s.accept()
            except OSError as e:
                if s.fileno() < 0:           # servidor cerrado
                    return
                self.log(f"  [robot] no se pudo aceptar una conexión: {e}")
                time.sleep(1)
                continue
            self.log(f"[robot] conexión desde {addr[0]}")
            threading.Thread(target=self._start_conn, args=(raw, ctx), daemon=True).start()

    # tiempo para completar TLS + WebSocket. Una conexión que no manda nada (un escáner de puertos,
    # un robot que se apaga justo al conectar) se corta al cumplirse
    HANDSHAKE_S = 20

    def _start_conn(self, raw, ctx):
        """TLS en el hilo de la conexión: antes se hacía en el bucle que las acepta, y una conexión
        que no decía nada dejaba esperando a todas las demás, incluida la del robot."""
        enable_keepalive(raw)
        try:
            tls = ctx.wrap_socket(raw, server_side=True, do_handshake_on_connect=False)
        except Exception as e:
            self.log(f"  [robot] TLS error: {e}")
            raw.close()
            return
        # con temporizador y no con settimeout(): al firmware del robot no le sienta bien un
        # handshake con timeout (se quedaba colgado, ver cloud_stub.py)
        timer = threading.Timer(self.HANDSHAKE_S, self._cut, args=(tls,))
        timer.daemon = True
        timer.start()
        try:
            tls.do_handshake()
        except Exception as e:
            timer.cancel()
            self.log(f"  [robot] TLS error: {e}")
            tls.close()
            return
        self._handle_conn(tls, timer)

    @staticmethod
    def _cut(tls):
        """Corta la conexión por debajo de TLS: la lectura que estuviera esperando termina."""
        try:
            socket.socket.shutdown(tls, socket.SHUT_RDWR)
        except OSError:
            pass

    def _handle_conn(self, tls, timer=None):
        try:
            try:
                ok = self._handshake(tls)
            finally:
                if timer:
                    timer.cancel()
            if not ok:
                tls.close()
                return
            self.log("  [robot] conectado")
            if self.link == "cloud":
                cloud = None
                try:
                    cloud = self._connect_cloud()
                except Exception as e:
                    self.log(f"  [cloud] nube no accesible ({e}); sigo en LOCAL esta sesión")
                if cloud:
                    self._new_session()
                    self._relay_cloud(tls, cloud)   # bloquea hasta cerrar; la app oficial funciona
                    return
                if not self.cfg.configured:
                    # sin identidad real NO se puede hacer de nube: el login iría con el DID de
                    # ejemplo y el robot lo guarda pisando el suyo (#14). Se corta y reintentará.
                    self.log("  [cloud] sin nube y sin identidad del robot: corto la conexión "
                             "(no se responde con una identidad de ejemplo)")
                    try:
                        tls.close()
                    except Exception:
                        pass
                    return
                # si la nube falla, cae al impersonador local (abajo)
            while True:
                self._take_session(tls, only_if_free=True)
                opcode, payload = ws.read_frame(tls)
                if opcode is None or opcode == 0x8:
                    self.log("  [robot] desconectado")
                    break
                if opcode == 0x9:                       # ping -> pong
                    ws.send(tls, payload or b"", opcode=0xA)
                    continue
                if payload and self._handle_msg(tls, payload) is False:
                    break                               # es otro robot: se corta sin responderle
        except Exception as e:
            self.log(f"  [robot] error: {e}")
        finally:
            with self._lock:
                ours = self._sock is tls
                if ours:      # si no (otro robot, conexión vieja), el nuestro sigue conectado
                    self._sock = None
                    self.state.online = False
            if ours:
                self._notify()
            try:
                tls.close()
            except Exception:
                pass

    def _new_session(self):
        """Olvida lo que solo valía para la conexión anterior del robot."""
        self._diag = {"quiet": 0, "info": 0}
        self._got_map = False
        self._last_zones = None
        self.reconnected = True   # tras (re)conectar, CA re-envía las zonas (se pierden al reiniciar)

    def _take_session(self, tls, only_if_free=False):
        """Esta conexión pasa a ser la del robot (la que recibe los comandos). Si ya hay otra, solo la
        sustituye un login aceptado: conectarse no dice quién es, y un segundo robot que llegue al
        mismo puerto dejaría sin conexión al que está funcionando."""
        with self._lock:
            if self._sock is tls or (only_if_free and self._sock is not None):
                return
            self._sock = tls
            self._new_session()     # dentro del bloqueo: ver el mapa en _handle_msg

    # ---------------- ¿es nuestro robot? ----------------
    FOREIGN_LOG_S = 600

    def _is_our_robot(self, login) -> bool:
        """Compara el robot que hace login (`login`: el content de su petición, con sn, mac…) con el
        configurado. Responder a otro le daría la identidad del nuestro, y algún firmware la guarda
        (#14). De paso aprende el SN y la MAC si faltaban."""
        try:
            login = json.loads(login) if isinstance(login, str) else login
        except ValueError:
            login = None
        if not isinstance(login, dict):
            login = {}
        # un SN de relleno cuenta como «no dice su SN»: es lo que manda un robot que guardó la
        # identidad de ejemplo (#14), y hay que responderle para que recupere la suya
        sn, mac = real_sn(login.get("sn")), real_mac(login.get("mac"))
        c = self.cfg
        with self._id_lock:                 # dos robots a la vez: solo uno puede ser el que se aprende
            our_sn, our_mac = real_sn(c.sn), real_mac(c.mac)
            same_mac = bool(mac) and mac == our_mac
            other_mac = bool(mac and our_mac) and mac != our_mac
            if sn and (sn != our_sn if our_sn else other_mac):
                self._warn_other_sn(sn, our_sn, same_mac)
                return same_mac             # misma MAC: es el nuestro, con el SN mal puesto
            learned = {}
            if sn and not our_sn:
                learned["sn"] = sn
            if sn and mac and not our_mac:  # sin SN no se sabe de quién es esa MAC
                learned["mac"] = mac
            if learned:
                self._learn(learned)
        return True

    def _warn_other_sn(self, sn, our_sn, same_mac):
        """Un robot rechazado reintenta sin parar: se avisa como mucho cada FOREIGN_LOG_S."""
        if time.time() - self._foreign_log.get(sn, 0) < self.FOREIGN_LOG_S:
            return
        self._foreign_log[sn] = time.time()
        fix = "corrige ROBOT_SN (si hay un identity.json, manda el SN que tenga)"
        if same_mac:
            self.log(f"  [robot] el robot dice tener el SN {sn}, pero está configurado {our_sn}. Su MAC "
                     f"coincide, así que se le responde; {fix}")
        else:
            self.log(f"  [!] LOGIN de otro robot (SN {sn}; el configurado es {our_sn or 'desconocido'}): no "
                     "se le responde, para no darle la identidad del tuyo. Cada robot necesita su propia "
                     f"instalación. Si este ES tu robot, {fix}")

    def _learn(self, ident: dict):
        """Completa la identidad con lo que el propio robot dice en el login (p. ej. la MAC, que por
        ARP no se ve si está en otra VLAN). Solo se guarda si ya hay un identity.json de este robot:
        con los IDs puestos a mano, crearlo haría que dejaran de mandar los de la configuración."""
        self.cfg.apply_identity(ident)
        self.log(f"  [robot] dato aprendido del propio robot en el login: {ident}")
        saved = load_identity(self.cfg.identity_path)
        if str(saved.get("did")) == str(self.cfg.did):
            save_identity({**saved, **ident}, self.cfg.identity_path)

    # ---------------- modo cloud (pasarela robot <-> nube real) ----------------
    _NOISE = ("heart-beat", "report_data", "info_report", "get_notice_config",
              "get_pets", "stuff/config", "status")

    def _connect_cloud(self):
        raw = socket.create_connection((self.cfg.cloud_ip, self.cfg.cloud_port), timeout=8)
        raw.settimeout(None)
        cctx = ssl.create_default_context()
        cctx.check_hostname = False
        cctx.verify_mode = ssl.CERT_NONE
        try:
            cctx.set_ciphers("ALL:@SECLEVEL=0")
        except Exception:
            pass
        tls = cctx.wrap_socket(raw, server_hostname=self.cfg.cloud_host)
        key = base64.b64encode(os.urandom(16)).decode()
        tls.sendall((f"GET / HTTP/1.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                     f"Host: {self.cfg.cloud_host}:{self.cfg.cloud_port}\r\n\r\n").encode())
        ws.recv_http_headers(tls)
        self.log(f"  [cloud] conectado a la nube real {self.cfg.cloud_ip}")
        return tls

    def _relay_cloud(self, robot_tls, cloud):
        self.log("  [cloud] pasarela robot<->nube ACTIVA (la app oficial funciona)")
        with self._lock:
            self._sock = robot_tls
            self._cloud = cloud
        self.state.online = True
        self._notify()

        def cloud_to_robot():
            try:
                while True:
                    op, pl = ws.read_frame(cloud)
                    if op is None or op == 0x8:
                        break
                    ws.send(robot_tls, pl or b"", opcode=(0xA if op == 0x9 else (op or 0x1)))
                    if pl and op != 0x9:
                        self._observe("nube->robot", pl)
            except Exception:
                pass
            finally:
                for s in (robot_tls, cloud):
                    try: s.close()
                    except Exception: pass

        threading.Thread(target=cloud_to_robot, daemon=True).start()
        try:
            while True:
                op, pl = ws.read_frame(robot_tls)
                if op is None or op == 0x8:
                    break
                ws.send(cloud, pl or b"", opcode=(0xA if op == 0x9 else (op or 0x1)), mask=True)
                if pl and op != 0x9:
                    self._observe("robot->nube", pl)
        except Exception as e:
            self.log(f"  [cloud] fin de pasarela: {e}")
        finally:
            with self._lock:
                if self._sock is robot_tls:
                    self._sock = None
                self._cloud = None
            self.state.online = False
            self._notify()
            for s in (robot_tls, cloud):
                try: s.close()
                except Exception: pass

    def _set_no_map(self, tls=None):
        """El robot ha devuelto un mapa vacío: no tiene mapa (se han borrado todos).
        Limpia la vista para no seguir mostrando el mapa anterior. Con `tls`, solo si esa conexión
        sigue siendo la que está en uso."""
        with self._lock:
            if (tls is not None and self._sock is not tls) or (self.map is None and self.map_empty):
                return
            self.map = None
            self.pose = None
            self.trail = []
            self._trail_last = None
            self.map_empty = True
            self._got_map = True
            self._last_cells = None
            self._last_zones = None
        self.log("  [robot] sin mapa (se han borrado todos)")
        self._notify_map()

    def _observe(self, direction, payload):
        """En modo cloud: alimenta estado/mapa desde el tráfico y registra los
        comandos de la app (para depurar funciones aún no integradas)."""
        if b"\x78\x9c" in payload and (b"syn_no_cache" in payload or b"sweeper-map" in payload):
            try:
                m = cmap.hide_placeholders(cmap.decode_map(payload), self.state)
                path = self._take_path(m)
                self.map = m
                self.map_empty = False
                self.pose = m.get("robot")
                self._accumulate_trail(m)
                self._use_path(m, path)
                zsig = json.dumps(m.get("stored_zones", []), sort_keys=True)
                if m.get("cells_b64") != self._last_cells or zsig != self._last_zones:
                    self._last_cells = m["cells_b64"]
                    self._last_zones = zsig
                    self._notify_map()
                elif self.pose:
                    self._notify_pose()
            except ValueError as e:
                if "vac" in str(e).lower():         # robot sin mapa: limpia la vista
                    self._set_no_map()
            except Exception:
                pass
            return
        try:
            msg = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        service = str(msg.get("service") or msg.get("tag") or "")
        if not self._provisioned and service.endswith("auth/login"):
            self._capture_login(msg.get("result") or {})   # identidad del robot (nube->robot)
        content = msg.get("content")
        try:
            parsed = json.loads(content) if content else {}
        except Exception:
            parsed = {}
        if not isinstance(parsed, dict):
            return
        if service.endswith("device/report_data"):
            d = parsed.get("data", {})
            if isinstance(d, dict):
                try:
                    self._apply_report(d, query=False)
                except Exception:
                    pass
            return
        # acuse del robot ({data:{control,...}}) o comando de la app ({control,...})
        d = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
        ctrl = d.get("control") if isinstance(d, dict) else None
        if direction == "robot->nube" and isinstance(d, dict):
            self._note_ack(d)
        if direction == "nube->robot" and isinstance(d, dict):
            self._note_planned(d)                     # limpieza por habitación lanzada desde la app
            if ctrl == "set_mode" and d.get("type") in (0, 3):
                self._pause_ts = 0.0                  # la app manda limpiar o volver a la base
        if direction == "robot->nube" and ctrl == "status":   # estado del 6090 (ver _handle_msg)
            try:
                self._apply_report(d, query=False)
            except Exception:
                pass
            return
        if direction == "robot->nube" and ctrl == "noticeSaveMap":
            self._parse_ack(d)                        # mapa nuevo sin guardar, como en local
        if not self._provisioned and isinstance(d, dict):
            self._capture({"did": d.get("did"), "userid": d.get("userid")})
        # las consultas (get*) solo valen como RESPUESTA del robot: la petición de la nube (p. ej.
        # getOrder6090 sin "orders") se tomaba como respuesta vacía y los horarios parpadeaban 0/1 (#14)
        is_query = str(ctrl).startswith("get")
        if (direction == "robot->nube" or not is_query) and ctrl in (
                "get_quiet", "get_consumables", "get_upgrade_config",
                "get_voice", "getOrder6090", "get_preference", "set_preference"):
            try:
                self._parse_ack(d)   # no molestar/consumibles/voz/horarios/frecuencia autovaciado
            except Exception:
                pass
        if ctrl and ctrl not in self._NOISE:
            # completo (hasta 4000 caracteres): las capturas de la app oficial sirven para dar
            # soporte a modelos nuevos y a 220 se cortaban justo los horarios/habitaciones (#14)
            extras = {k: v for k, v in d.items() if k != "control"}
            self.log(f"  [cloud][{direction}] {ctrl} "
                     f"{json.dumps(extras, ensure_ascii=False)[:4000]}")

    def _capture_login(self, result):
        """Extrae la identidad del robot de la respuesta de login de la nube."""
        if not isinstance(result, dict):
            return
        data = result.get("data") or {}
        upd = {"did": result.get("id"),
               "sn": data.get("SN") or data.get("USERNAME"),
               "mac": data.get("MAC"),
               "factory_id": data.get("FACTORY_ID"),
               "project_type": data.get("PROJECT_TYPE")}
        bl = data.get("BIND_LIST")
        if bl:
            try:
                upd["userid"] = json.loads(bl)[0]
            except Exception:
                pass
        self._capture(upd)

    def _capture(self, upd):
        """Acumula campos de identidad; cuando están los esenciales, provisiona."""
        changed = False
        for k, v in (upd or {}).items():
            if v in (None, "", 0, "0"):
                continue
            if not self.captured.get(k):
                self.captured[k] = v
                changed = True
        if changed:
            self.log(f"  [provision] identidad capturada: {self.captured}")
        if (not self._provisioned and self.captured.get("did")
                and self.captured.get("userid") and self.on_provision):
            self._provisioned = True
            try:
                self.on_provision()
            except Exception:
                pass

    def set_link(self, mode):
        """Cambia el modo de enlace ('local'/'cloud'); reinicia la conexión del robot."""
        mode = "cloud" if str(mode).lower() == "cloud" else "local"
        if mode == self.link:
            return
        self.link = mode
        self.log(f"  [link] modo -> {mode}; reconectando el robot...")
        with self._lock:
            s, c = self._sock, self._cloud
        for x in (s, c):
            try:
                if x:
                    x.close()   # fuerza al robot a reconectar en el nuevo modo
            except Exception:
                pass

    def reconnect(self):
        """Cierra la conexión actual para forzar al robot a reconectar y volver a hacer
        login. Se usa tras restaurar la identidad importada, para que el nuevo login use
        ya la identidad actualizada (self.cfg)."""
        with self._lock:
            s, c = self._sock, self._cloud
        for x in (s, c):
            try:
                if x:
                    x.close()
            except Exception:
                pass

    def _handshake(self, tls) -> bool:
        req = ws.recv_http_headers(tls)
        key = None
        for l in req.split(b"\r\n"):
            if l.lower().startswith(b"sec-websocket-key:"):
                key = l.split(b":", 1)[1].strip().decode()
        if not key:
            return False
        accept = base64.b64encode(
            hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
        tls.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     "Connection: Upgrade\r\n"
                     f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        return True

    def _notify(self):
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    def _notify_map(self):
        if self.on_map:
            try:
                self.on_map()
            except Exception:
                pass

    def _notify_pose(self):
        if self.on_pose:
            try:
                self.on_pose()
            except Exception:
                pass

    def _accumulate_trail(self, m):
        """Añade la posición del robot (en metros) a la traza del recorrido, solo mientras limpia
        o mapea. Reinicia al cambiar de mapa. Umbral de ~8 cm para no acumular en parado, y tope de
        1000 puntos (submuestrea) para acotar memoria/tráfico."""
        mh = self.state.map_head_id
        if mh != self._trail_map:
            self._trail_map = mh
            self.trail = []
            self._trail_last = None
        rw = (m or {}).get("robot_world")
        if not rw or rw.get("x") is None or self.state.state not in ("cleaning", "mapping"):
            return
        pt = [round(rw["x"], 2), round(rw["y"], 2)]
        last = self._trail_last
        if last is not None and abs(pt[0] - last[0]) + abs(pt[1] - last[1]) < 0.08:
            return
        self.trail.append(pt)
        self._trail_last = pt
        if len(self.trail) > 1000:
            self.trail = self.trail[::2]        # submuestrea: 1 de cada 2 (conserva el último)

    def _take_path(self, m: dict) -> list:
        """Saca del mapa el recorrido que manda el robot. Mientras limpia lo apunta en el registro
        (cada minuto como mucho): aún no se sabe qué modelos lo mandan ni cómo."""
        path, raw = m.pop("path", None) or [], m.pop("path_raw", None)
        now = time.time()
        if raw is not None:
            self._path_seen = now
        if self.state.state in ("cleaning", "mapping") and now - self._path_log > 60 \
                and (raw is not None or now - self._path_seen > 60):
            self._path_log = time.time()
            self.log("  [mapa] recorrido del robot: " + (
                "el mapa no lo trae" if raw is None else
                f"{len(path)} puntos en {len(raw)} bytes, traza propia {len(self.trail)} ({raw[:24].hex()})"))
        return path

    def _use_path(self, m: dict, path: list):
        """Usa el recorrido del robot en vez de la traza propia (un punto cada ~10 s, unidos con
        rectas) si es más completo y acaba donde está el robot; si no, se queda la propia."""
        rw = m.get("robot_world") or {}
        if self.state.state not in ("cleaning", "mapping", "returning") or rw.get("x") is None \
                or len(path) < max(2, len(self.trail)):
            return
        if abs(path[-1][0] - rw["x"]) + abs(path[-1][1] - rw["y"]) > 1.0:
            return
        while len(path) > 1000:
            path = path[::2] + path[-1:]
        self.trail = [[round(x, 2), round(y, 2)] for x, y in path]
        self._trail_last = self.trail[-1]

    def _notify_orders(self):
        if self.on_orders:
            try:
                self.on_orders()
            except Exception:
                pass

    def query_orders(self):
        """Pide al robot la lista REAL de horarios guardados (getOrder6090)."""
        self.command(cmd.query("getOrder6090", self.cfg.userid))

    def _query_startup(self):
        """Pide no molestar / consumibles / OTA / voz (con reintentos)."""
        uid = self.cfg.userid
        # ajusta el reloj del robot una vez por conexión: pone su reloj en hora LOCAL (UTC+offset)
        # para que los horarios (day_time en local) disparen a su hora. Requiere que el contenedor
        # conozca la zona horaria (tzdata + TZ del host); sin ello el offset sería 0 (reloj en UTC)
        # y los horarios saldrían a destiempo.
        if not self._diag.get("time"):
            self._diag["time"] = 1
            self.command(cmd.set_time())
        if self.state.quiet is None and self._diag["quiet"] < 6:
            self._diag["quiet"] += 1
            self.command(cmd.query("get_quiet", uid))
        if self._diag["info"] < 4 and (self.state.auto_upgrade is None
                                       or self.state.collect_freq is None):
            self._diag["info"] += 1
            self.command(cmd.query("get_upgrade_config", uid))
            self.command(cmd.query("get_voice", uid))
            self.command(cmd.get_pref(16))          # frecuencia de autovaciado
        # consumibles: en algunas unidades solo aparecen tras varias peticiones (o tras abrir la
        # app de Cecotec). Se reintenta de forma persistente y espaciada (cada ~20 s, hasta ~30
        # veces) hasta que el robot los envíe, para que salgan sin abrir la app (issue #1, @teosoft0).
        if self.state.consumables is None and self._diag.get("cons", 0) < 30 \
                and (time.time() - self._diag.get("cons_ts", 0)) > 20:
            self._diag["cons"] = self._diag.get("cons", 0) + 1
            self._diag["cons_ts"] = time.time()
            self.command(cmd.query("get_consumables", uid))
        # el robot solo responde a getOrder6090 en reposo -> consultarlo al estar en base
        if (not self.orders and self._diag.get("orders", 0) < 4
                and self.state.state in ("docked", "idle")):
            self._diag["orders"] = self._diag.get("orders", 0) + 1
            self.command(cmd.query("getOrder6090", uid))
        # pedir el mapa guardado al arrancar (la app hace lock_device + get_map + getMapAll)
        # para no depender de que el robot lo empuje al limpiar. map_head_id llega en report_data.
        # lock_device = "tomar el control": sin él el robot no envía el mapa estando en base.
        # Se pide aunque map_head_id sea 0/None: si el robot NO tiene mapa (borrados todos),
        # map_head_id es 0 y aun así hay que pedirlo para recibir el "mapa vacío" y saberlo.
        if not self._got_map and self._diag.get("map", 0) < 8:
            self._diag["map"] = self._diag.get("map", 0) + 1
            self.command(cmd.lock_device(uid))
            self.command(cmd.get_map())
            if self.state.map_head_id:
                self.command(cmd.get_map_all(self.state.map_head_id))

    def _handle_msg(self, tls, payload: bytes):
        """Atiende un mensaje del robot. Devuelve False si hay que cortar (login de otro robot)."""
        if payload.strip() == b"libuwsc":
            ws.send(tls, b"libuwsc")
            return
        # solo la conexión en uso cambia el estado; las demás (otro robot que aún no ha hecho login,
        # una conexión vieja) solo pueden hacer login o mantenerse vivas
        in_use = self._sock is tls
        # Frame de mapa (binario, no JSON): syn_no_cache con zlib comprimido.
        if b"\x78\x9c" in payload and (b"syn_no_cache" in payload
                                       or b"sweeper-map" in payload):
            if not in_use:
                return
            try:
                m = cmap.hide_placeholders(cmap.decode_map(payload), self.state)
                path = self._take_path(m)
                cells = m.get("cells_b64")
                zsig = json.dumps(m.get("stored_zones", []), sort_keys=True)
                with self._lock:
                    # decodificar lleva un rato: si mientras tanto el robot ha reconectado, este mapa es
                    # de la conexión vieja y no debe pisar el de la nueva ni darlo por recibido
                    if self._sock is not tls:
                        return
                    self.map = m
                    self.map_empty = False
                    self._got_map = True
                    self.pose = m.get("robot")
                    self._accumulate_trail(m)
                    self._use_path(m, path)
                    changed = cells != self._last_cells or zsig != self._last_zones
                    self._last_cells = cells
                    self._last_zones = zsig
                if changed:
                    # cambió la rejilla o las zonas guardadas: mapa completo
                    # al limpiar, la rejilla cambia en cada mapa (celdas ya limpiadas) y el firmware
                    # crea segmentos temporales sin nombre: solo se registra si cambia el mapa en sí
                    # (nombre, tamaño o habitaciones con nombre). Antes llenaba el registro (#30)
                    named = sum(1 for r in m["rooms"] if r.get("named", True))
                    msig = (m["name"], m["bbox"][2], m["bbox"][3], named)
                    if msig != getattr(self, "_last_map_log", None):
                        self._last_map_log = msig
                        self.log(f"  [robot] mapa: {m['name']} {m['bbox'][2]}x{m['bbox'][3]} "
                                 f"({named} hab.)")
                    self._notify_map()
                elif self.pose:
                    # misma rejilla y zonas, solo se movió el robot: push ligero de pose
                    self._notify_pose()
            except ValueError as e:
                if "vac" in str(e).lower():         # robot sin mapa (borrados todos): limpia
                    self._set_no_map(tls)
                else:
                    self.log(f"  [!] mapa no decodificado: {e}")
            except Exception as e:
                self.log(f"  [!] mapa no decodificado: {e}")
            return
        try:
            msg = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        service = msg.get("service", "")
        trace = str(msg.get("traceId", ""))
        c = self.cfg

        if service.endswith("auth/login"):
            if not c.configured:
                # nunca responder con la identidad de ejemplo (DID 123456): el robot la guarda en su
                # configuración y pierde la suya (#14, firmware S3.3.10 del 3890)
                self.log("  [robot] LOGIN sin identidad real del robot: no se responde (se espera a "
                         "aprenderla o a que la configures)")
                return
            if not self._is_our_robot(msg.get("content")):
                return False
            self._take_session(tls)
            self.log("  [robot] LOGIN")
            resp = {"code": 0, "traceId": trace,
                    "service": "sweeper-robot-center/auth/login",
                    "result": {"data": {
                        "AUTH": c.jwt, "FACTORY_ID": c.factory_id,
                        "USERNAME": c.sn, "CONNECTION_TYPE": "sweeper",
                        "PROJECT_TYPE": c.project_type, "ROBOT_TYPE": "sweeper",
                        "SN": c.sn, "MAC": c.mac,
                        "BIND_LIST": f"[\"{c.userid}\"]"},
                        "clientType": "ROBOT", "id": str(c.did), "resetCode": 0}}
            ws.send(tls, json.dumps(resp))
            with self._lock:
                if self._sock is tls:
                    self.state.online = True
            # arranca las consultas (mapa, estado, consumibles, horarios…) YA tras el login: algunos
            # modelos (p. ej. 4690) NO envían report_data solos al conectar, así que sin esto no
            # habría estado/mapa/consumibles hasta forzar un cambio de mapa (issue #1, @teosoft0).
            self._query_startup()
            self._notify()
            return

        if service == "heart-beat":
            ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                                     "service": "heart-beat", "result": _now_ms()}))
            return

        if not in_use:
            return

        if service.endswith("device/report_data"):
            try:
                data = json.loads(msg.get("content", "{}")).get("data", {})
                self._apply_report(data)
            except Exception:
                pass
            ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                    "service": "sweeper-robot-center/device/report_data",
                    "result": True}))
            return

        if service.endswith("transmit/to_bind"):
            try:
                data = json.loads(msg.get("content", "{}")).get("data", {})
                if data.get("control") == "status":   # el 6090 manda aquí su estado cada ~5 s, no por report_data
                    self._apply_report(data)
                else:
                    self._parse_ack(data)
            except Exception:
                pass
            ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                    "service": "sweeper-transmit/transmit/to_bind", "result": True}))
            return

        # cualquier otro servicio: acuse genérico
        ws.send(tls, json.dumps({"code": 0, "traceId": trace,
                "service": service.split("?")[0], "result": True}))

    def _apply_report(self, data: dict, query: bool = True):
        """Estado del robot: report_data, o to_bind con control=status (6090). `query=False` (modo
        cloud): sin consultas propias, que las hace la app oficial."""
        prev = self.state.state
        self.state.update_from_report(data)
        # pausa que el robot convierte en «volver a la base»: el 7090, al acabar las habitaciones
        # (workMode 10), ignora la pausa y se va a buscar la base. Lo único que lo para es cancelar
        # la vuelta, así que se envía sola (#37, @Nachox07). Sirve para la web y para HA.
        # Lo mismo si pasa a 10 justo después de la pausa, sin esperar a que vuelva.
        if (((self.state.state == "returning" and prev != "returning") or self._ignores_pause())
                and time.time() - getattr(self, "_pause_ts", 0.0) < self.PAUSE_TO_RETURN_S):
            self._pause_ts = 0.0
            self.log(f"  [robot] la pausa no lo detuvo (workMode {self.state.work_mode}): cancelo la vuelta")
            self.command(cmd.cancel_home())
        if self.state.state != prev:
            wm = data.get("workMode")
            self.log(f"  [robot] estado -> {self.state.state} "
                     f"(workMode={wm} charge={data.get('chargeStatus')} "
                     f"bat {self.state.battery})")
            # traza: al iniciar una limpieza nueva (desde base/inactivo) empieza de cero;
            # reanudar (pausa->limpiando) o volver (a base->limpiando) conserva el recorrido.
            if self.state.state in ("cleaning", "mapping") and prev in ("docked", "idle"):
                self.trail = []
                self._trail_last = None
            # workMode activo no reconocido (sale 'inactivo'): candidato a mapeando/etc.
            if self.state.state == "idle" and wm not in (0, 1, None):
                self.log(f"  [robot] AVISO: workMode={wm} no reconocido -> 'inactivo'. "
                         f"Si estás mapeando o limpiando, apúntalo para mapearlo.")
        elif data.get("workMode") is not None and data.get("workMode") != getattr(self, "_last_wm", None) \
                and getattr(self, "_last_wm", None) is not None:
            # cambio de workMode sin cambio de estado (p. ej. 1 -> 10 al acabar las habitaciones en el
            # 7090): una línea por cambio, para poder distinguir fases que HA ve igual (#37)
            self.log(f"  [robot] workMode {self._last_wm} -> {data.get('workMode')} "
                     f"(sigue {self.state.state})")
        if data.get("workMode") is not None:
            self._last_wm = data.get("workMode")
        # faultCode nuevo: se registra en el log para ir construyendo el diccionario de
        # errores. 0 = sin fallo; 21xx = avisos de estación normales al cargar (se omiten).
        try:
            code = int(data.get("faultCode") or 0)
        except (TypeError, ValueError):
            code = 0
        if code != self._last_fault_log:
            self._last_fault_log = code
            if code and not (2100 <= code <= 2199):
                known = WARN_MESSAGES.get(code)
                if known:
                    self.log(f"  [robot] faultCode={code} ({known})")
                else:
                    self.log(f"  [robot] AVISO: faultCode={code} SIN traducir. Si sabes qué "
                             f"error muestra la app de Cecotec, repórtalo para el diccionario.")
        if query:
            self._query_startup()
        self._notify()

    def _note_ack(self, data: dict):
        """Guarda cuándo contestó el robot a cada orden, y avisa en el registro si la rechazó."""
        ctrl, res = data.get("control"), data.get("result")
        if not ctrl or res is None:
            return
        self.__dict__.setdefault("acks", {})[ctrl] = (time.time(), res)
        if res not in (0, "0", True):
            self.log(f"  [robot] AVISO: respondió result={res} a {ctrl}")

    def _parse_ack(self, data: dict):
        """Respuestas de get_* que traen datos de estado."""
        ctrl = data.get("control")
        self._note_ack(data)
        changed = False
        if ctrl == "get_quiet":
            q = (data.get("quiet_list") or [{}])[0]
            if q:
                self.state.quiet = {"is_open": q.get("is_open", 0),
                                    "begin_time": q.get("begin_time", 1320),
                                    "end_time": q.get("end_time", 420)}
                changed = True
        elif ctrl == "get_consumables":
            self.state.consumables = {k: data.get(k) for k in
                                      ("main_brush", "side_brush", "filter", "dishcloth")}
            changed = True
        elif ctrl == "get_upgrade_config":
            reported = 1 if data.get("auto_upgrade") else 0
            # el robot tiende a REACTIVAR las actualizaciones automáticas al reconectar; si difieren
            # de la preferencia (ota_enforce, la fija app.py; por defecto OFF), se reaplican.
            enforce = getattr(self, "ota_enforce", None)
            if enforce is not None and reported != enforce:
                self.command(cmd.set_upgrade(bool(enforce)))
                self.state.auto_upgrade = enforce
                self.log(f"  [robot] OTA reaplicado a {'ON' if enforce else 'OFF'} "
                         f"(el robot lo había puesto en {'ON' if reported else 'OFF'})")
            else:
                self.state.auto_upgrade = reported
            changed = True
        elif ctrl == "getOrder6090":
            self.orders = data.get("orders", []) or []
            self.log(f"  [robot] horarios guardados en el robot: {len(self.orders)}")
            self._purge_stale_oneoffs()
            self._notify_orders()
        elif ctrl == "get_voice":
            self.state.voice = {"voiceMode": data.get("voiceMode", 1),
                                "volume": data.get("volume", 10)}
            changed = True
        elif ctrl == "noticeSaveMap":
            # mapa nuevo TEMPORAL sin guardar (p. ej. tras perderse en una limpieza corta). Mientras
            # no se responde, el robot trabaja sobre él y los nombres de habitación se desordenan.
            # Lo decide el usuario (Guardar = mapa aparte, NO sustituye al actual; Descartar). #17
            self._save_notice_ts = time.time()
            if not self.state.pending_map:
                self.state.pending_map = True
                self.log(f"  [mapa] el robot tiene un mapa nuevo sin guardar (noticeSaveMap "
                         f"{data.get('mapType')}) -> Guardar o Descartar en el mapa")
                changed = True
        elif ctrl in ("get_preference", "set_preference") and data.get("ctrltype") == 16:
            self.state.collect_freq = data.get("value")   # frecuencia de autovaciado
            changed = True
        if changed:
            self._notify()
