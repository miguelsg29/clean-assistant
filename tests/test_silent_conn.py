"""Una conexión que no dice nada en el 9090 no bloquea al robot, y se corta sola."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import socket, ssl, subprocess, tempfile, threading, time
from conga_core.config import RobotConfig
from conga_core.robot import RealRobot
from conga_core.server import RobotServer
from conga_core import net

d = tempfile.mkdtemp()
cert, key = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", key, "-out", cert, "-days", "2",
                "-nodes", "-subj", "/CN=prueba"], check=True, capture_output=True,
               env=dict(os.environ, MSYS_NO_PATHCONV="1"))
r = RobotServer([RealRobot(RobotConfig(did=111, cert_path=cert, key_path=key), logger=lambda m: None)])
r.HANDSHAKE_S = 1.5
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(cert, key)
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5)
kept = []
r_enable = net.enable_keepalive
import conga_core.server as R
R.enable_keepalive = lambda s: (r_enable(s), kept.append(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)))
threading.Thread(target=r._accept_loop, args=(srv, ctx), daemon=True).start()
addr = srv.getsockname()
cc = ssl.create_default_context(); cc.check_hostname = False; cc.verify_mode = ssl.CERT_NONE


def robot():
    s = cc.wrap_socket(socket.create_connection(addr, timeout=5))
    s.sendall(b"GET / HTTP/1.1\r\nSec-WebSocket-Key: AAAA\r\n\r\n")
    return s


t0 = time.time()
silent = socket.create_connection(addr, timeout=6)        # no manda ni el saludo TLS
half = cc.wrap_socket(socket.create_connection(addr, timeout=6))   # TLS sí, WebSocket no
rb = robot()
assert b"101" in rb.recv(400) and time.time() - t0 < 1.4, "el robot entra sin esperar a las otras"
print("OK el robot conecta con otra conexión muda abierta")
for s, what in ((silent, "sin TLS"), (half, "sin WebSocket")):
    try:
        assert s.recv(10) == b""
    except (ConnectionError, ssl.SSLError):
        pass                                               # también vale: cortada
    assert 1 < time.time() - t0 < 5, what
rb.settimeout(2.0)                                         # la del robot sigue abierta pasado el plazo
try:
    assert rb.recv(10), "se ha cortado la conexión buena"
except (TimeoutError, socket.timeout):
    pass
assert kept and all(kept), "keepalive activo en cada conexión"
print("OK las mudas se cortan, la buena sigue, y todas llevan keepalive")
