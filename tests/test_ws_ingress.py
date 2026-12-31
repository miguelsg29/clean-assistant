"""El WebSocket de la interfaz, con el servidor de verdad y las cabeceras de Home Assistant: el ingress manda el
nombre del usuario en UTF-8, y uvicorn 0.51 cerraba la conexión si llevaba tilde o ñ (v0.39.0)."""
import base64, os, socket, subprocess, sys, tempfile, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = tempfile.mkdtemp()
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); PORT = s.getsockname()[1]
env = dict(os.environ, DATA_DIR=D, CONGA_MODE="mock", BACKEND="new", MQTT_HOST="", UI_PASSWORD="", PYTHONIOENCODING="utf-8")
log = open(os.path.join(D, "log"), "w+", encoding="utf-8")
p = subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.app:app", "--host", "127.0.0.1", "--port", str(PORT)],
                     cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)


def first_message(user: str) -> bytes:
    with socket.create_connection(("127.0.0.1", PORT), 5) as s:
        s.settimeout(10)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"X-Remote-User-Display-Name: {user}\r\nSec-WebSocket-Key: {key}\r\n"
                   "Sec-WebSocket-Version: 13\r\n\r\n").encode("utf-8"))
        got = b""
        while b'"type": "state"' not in got:
            b = s.recv(65536)
            if not b:
                break
            got += b
        return got


try:
    for _ in range(120):
        try:
            socket.create_connection(("127.0.0.1", PORT), 1).close(); break
        except OSError:
            assert p.poll() is None, "el servidor no arranca"
            time.sleep(0.25)
    for user in ("Miguel", "Núñez Ibáñez", "Łukasz"):
        assert b'"type": "state"' in first_message(user), f"el WebSocket no manda el estado con el usuario {user}"
except BaseException:
    log.seek(0); print(log.read()[-3000:])
    raise
finally:
    p.kill(); p.wait(); log.close()
print("OK el WebSocket funciona con nombres de usuario con tildes")
