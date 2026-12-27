"""Servidor al que se conectan los robots de la generación nueva (TLS + WebSocket, puerto 9090).

Todos llegan al mismo puerto y al mismo nombre (tcp-cecotec), así que ni la IP ni la conexión dicen
cuál es cada uno: lo dice el propio robot en su petición de login (`sn` y `mac`). Con un solo robot, la
conexión es suya desde el principio. Con varios (#48), aquí se espera a ese login, se busca de quién es
y se le entrega la conexión; si no se sabe, se corta sin responder: contestar con la identidad de otro
robot haría que algún firmware la guardara en lugar de la suya (#14).
"""
from __future__ import annotations
import json
import os
import socket
import ssl
import subprocess
import threading
import time

from . import ws
from .config import real_mac, real_sn
from .net import enable_keepalive


def _real_did(value) -> str:
    did = str(value or "").strip()
    return "" if did in ("0", "123456") else did        # 123456: el de ejemplo


# dato -> (campo de RobotConfig, cómo se normaliza)
_IDS = {"sn": ("sn", real_sn), "mac": ("mac", real_mac), "did": ("did", _real_did), "jwt_did": ("did", _real_did)}


def find_robot(robots, **ids):
    """El robot al que señalan los datos (`sn`, `mac`, `did`, `jwt_did`) que da de sí mismo. None si no señalan a
    ninguno o si se contradicen (p. ej. el SN de uno con la MAC de otro). Los datos de relleno y los que
    nadie tiene no cuentan: puede ser un robot conocido con uno de ellos mal puesto."""
    found = []
    for name, value in ids.items():
        field, real = _IDS[name]
        value = real(value)
        if value:
            found += [r for r in robots if real(getattr(r.cfg, field)) == value]
    return found[0] if found and all(r is found[0] for r in found) else None


class IgnoredRobot:
    """Un robot que se sabe que está, pero que no se atiende."""

    def __init__(self, cfg):
        self.cfg = cfg


class RobotServer:
    """`robots`: los RealRobot que atiende. El puerto y los certificados son los del primero. `alone`:
    todo lo que llegue es del único que hay; si no, cada conexión tiene que decir de quién es. `ignored`:
    RobotConfig de los que se sabe que están pero no se atienden, para no confundirlos con los demás."""

    def __init__(self, robots, logger=None, alone=None, ignored=()):
        self.robots = list(robots)
        self.known = self.robots + [IgnoredRobot(cfg) for cfg in ignored]
        self.alone = len(self.robots) == 1 if alone is None else alone
        self.cfg = self.robots[0].cfg
        self.log = logger or self.robots[0].log
        self._unknown_log = {}         # {sn: hora} del último aviso de login de un robot sin atender
        self._log_lock = threading.Lock()

    def start(self):
        self._ensure_certs()
        threading.Thread(target=self._serve, daemon=True).start()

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
    # un robot que se apaga justo al conectar) se corta al cumplirse. Con varios robots, el plazo
    # incluye también el login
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
        if self.alone:
            self.robots[0]._handle_conn(tls, timer)      # todo lo que llegue es suyo, y él decide
        else:
            self._route(tls, timer)

    @staticmethod
    def _cut(tls):
        """Corta la conexión por debajo de TLS: la lectura que estuviera esperando termina."""
        try:
            socket.socket.shutdown(tls, socket.SHUT_RDWR)
        except OSError:
            pass

    # ---------------- varios robots: ¿de cuál es esta conexión? ----------------
    MAX_BEFORE_LOGIN = 16      # mensajes que se leen esperando el login
    UNKNOWN_LOG_S = 600

    def _route(self, tls, timer):
        """Espera el login y entrega la conexión a su robot. `timer` la corta si no llega a tiempo."""
        robot = first = None
        try:
            if ws.accept(tls):
                first, login = self._read_login(tls)
                robot = first and self._robot_for(login)
        except Exception as e:
            self.log(f"  [robot] error: {e}")
        finally:
            timer.cancel()
        if robot:
            robot._handle_conn(tls, login=first)
        else:
            tls.close()

    def _read_login(self, tls):
        """Lee hasta el login: ((opcode, mensaje), datos), o (None, None) si se cierra o no llega.
        Mientras, solo se mantiene viva la conexión: hasta saber de quién es, lo demás no se puede
        aplicar a ningún robot."""
        for _ in range(self.MAX_BEFORE_LOGIN):
            opcode, payload = ws.read_frame(tls)
            if opcode is None or opcode == 0x8:
                break
            payload = payload or b""
            if opcode == 0x9:                       # ping -> pong
                ws.send(tls, payload, opcode=0xA)
            elif payload.strip() == b"libuwsc":
                ws.send(tls, b"libuwsc")
            else:
                login = self._login_data(payload)
                if login is not None:
                    return (opcode, payload), login
        return None, None

    @staticmethod
    def _login_data(payload: bytes):
        """Lo que el robot dice de sí mismo en su login ({} si no se entiende); None si no es un login."""
        try:
            msg = json.loads(payload.decode("utf-8"))
            if not msg.get("service", "").endswith("auth/login"):
                return None
        except (ValueError, AttributeError):
            return None
        data = msg.get("content")
        try:
            data = json.loads(data) if isinstance(data, str) else data
        except ValueError:
            pass
        return data if isinstance(data, dict) else {}

    def _robot_for(self, login: dict):
        """El robot que hace ese login, o None (y se avisa) si no se sabe cuál es."""
        robot = find_robot(self.known, sn=login.get("sn"), mac=login.get("mac"))
        if isinstance(robot, IgnoredRobot):
            robot = None
        if robot and robot.cfg.configured:
            return robot
        # un robot rechazado reintenta sin parar: se avisa como mucho cada UNKNOWN_LOG_S
        sn, now = real_sn(login.get("sn")) or "desconocido", time.time()
        with self._log_lock:
            recent = {k: t for k, t in self._unknown_log.items() if now - t < self.UNKNOWN_LOG_S}
            self._unknown_log = {sn: now, **recent}
        if sn not in recent:
            why = ("aún no tiene su identidad configurada, y recibiría la de ejemplo" if robot else
                   "no se reconoce, y recibiría la identidad de otro")
            self.log(f"  [!] LOGIN de un robot (SN {sn}) al que no se responde: {why}")
        return None
