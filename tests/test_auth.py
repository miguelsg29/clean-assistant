"""backend/auth.py: contraseña opcional (UI_PASSWORD) para la interfaz web y la API.

Se prueba el filtro ASGI con una app ficticia (casos límite, Origin, WebSocket) y la app REAL con UI_PASSWORD
puesta, para comprobar que queda cableado en la API, en los ficheros de la interfaz y en el WebSocket.
"""
import asyncio
import base64
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend.auth import PasswordGate

PW = "s3cr3t: ñandú"      # con ':' y no ASCII: el usuario puede ser cualquiera, la contraseña no se trunca


def basic(pw, user="cualquiera"):
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


def scope(kind, path, method, headers):
    s = {"type": kind, "asgi": {"version": "3.0"}, "path": path, "raw_path": path.encode(), "query_string": b"",
         "headers": [(k.lower().encode(), v.encode("latin-1")) for k, v in headers],
         "server": ("host", 8000), "client": ("10.0.0.9", 5555)}
    if kind == "http":
        s.update(method=method, http_version="1.1", scheme="http")
    else:
        s.update(subprotocols=[], scheme="ws")
    return s


async def http(app, method="GET", path="/", headers=()):
    msgs, first = [], [True]

    async def receive():
        if first[0]:
            first[0] = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.Event().wait()      # como un servidor real: nada más hasta que el cliente cierre
                                          # (Starlette escucha la desconexión en paralelo con la respuesta)

    async def send(m):
        msgs.append(m)
    await app(scope("http", path, method, headers), receive, send)
    start = next(m for m in msgs if m["type"] == "http.response.start")
    return start["status"], dict(start["headers"]), b"".join(m.get("body", b"") for m in msgs if m["type"] == "http.response.body")


async def ws(app, headers=()):
    msgs, queue = [], [{"type": "websocket.connect"}]

    async def receive():
        return queue.pop(0) if queue else {"type": "websocket.disconnect", "code": 1000}

    async def send(m):
        msgs.append(m)
    await app(scope("websocket", "/ws", "GET", headers), receive, send)
    return [m["type"] + (f":{m['code']}" if "code" in m else "") for m in msgs]


async def inner(sc, receive, send):                  # app ficticia: HTTP 200 «ok»; WebSocket: acepta
    if sc["type"] == "http":
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})
    elif sc["type"] == "websocket":
        await receive()
        await send({"type": "websocket.accept"})


async def main():
    gate = PasswordGate(inner, PW, fail_delay=0)

    # --- 1. sin credenciales / mal / bien ---
    st, h, body = await http(gate, path="/")
    assert st == 401 and h[b"www-authenticate"].startswith(b"Basic realm="), (st, h)
    assert PW.encode() not in body
    assert (await http(gate, headers=[("Authorization", basic("otra"))]))[0] == 401
    assert (await http(gate, headers=[("Authorization", basic(PW))]))[:1] == (200,)
    assert (await http(gate, headers=[("Authorization", basic(PW, user=""))]))[0] == 200, "el usuario no importa"
    assert (await http(gate, headers=[("Authorization", basic(PW + "x"))]))[0] == 401
    assert (await http(gate, headers=[("Authorization", basic(PW[:-1]))]))[0] == 401
    print("sin credenciales / mal / bien OK")

    # --- 2. cabeceras raras: 401, nunca una excepción ---
    for bad in ("Basic", "Basic ", "Basic !!!no-base64!!!", "Basic " + base64.b64encode(b"sin-dos-puntos").decode(),
                "Bearer " + PW, "basic", ""):
        assert (await http(gate, headers=[("Authorization", bad)]))[0] == 401, bad
    print("cabeceras mal formadas -> 401 OK")

    # --- 3. /api/info abierto solo en GET y solo esa ruta (healthchecks) ---
    assert (await http(gate, path="/api/info"))[0] == 200
    assert (await http(gate, "POST", "/api/info"))[0] == 401
    assert (await http(gate, path="/api/info/"))[0] == 401 and (await http(gate, path="/api/state"))[0] == 401
    print("/api/info abierto, nada mas OK")

    # --- 4. Origin: una web ajena no puede cambiar nada con las credenciales ya guardadas ---
    ok = [("Authorization", basic(PW)), ("Host", "robot.lan:8000")]
    assert (await http(gate, "POST", "/api/command", ok + [("Origin", "http://robot.lan:8000")]))[0] == 200
    assert (await http(gate, "POST", "/api/command", ok))[0] == 200, "sin Origin (curl) se permite"
    for evil in ("http://evil.example", "null", "http://robot.lan:9999", "http://robot.lan"):
        assert (await http(gate, "POST", "/api/command", ok + [("Origin", evil)]))[0] == 403, evil
    assert (await http(gate, "GET", "/", ok + [("Origin", "http://evil.example")]))[0] == 200, "las lecturas las frena el navegador (SOP)"
    # detrás de un proxy inverso el Host llega reescrito: vale el X-Forwarded-Host si coincide con el Origin
    proxy = [("Authorization", basic(PW)), ("Host", "10.0.0.5:8000"), ("X-Forwarded-Host", "robot.example.com")]
    assert (await http(gate, "POST", "/api/command", proxy + [("Origin", "https://robot.example.com")]))[0] == 200
    assert (await http(gate, "POST", "/api/command", proxy + [("Origin", "https://evil.example")]))[0] == 403
    print("Origin ajeno rechazado en POST OK")

    # --- 5. WebSocket ---
    assert await ws(gate) == ["websocket.close:1008"], "sin credenciales no se acepta"
    assert await ws(gate, ok) == ["websocket.accept"]
    assert await ws(gate, ok + [("Origin", "http://robot.lan:8000")]) == ["websocket.accept"]
    assert await ws(gate, ok + [("Origin", "http://evil.example")]) == ["websocket.close:1008"], "WebSocket entre sitios"
    print("WebSocket OK")

    # --- 6. detalles ---
    try:
        PasswordGate(inner, "")
    except ValueError:
        pass
    else:
        raise AssertionError("una contraseña vacía no debe instalar un filtro que no protege")
    lifespan = []

    async def inner2(sc, r, s):
        lifespan.append(sc["type"])
    await PasswordGate(inner2, PW)({"type": "lifespan"}, None, None)
    assert lifespan == ["lifespan"], "lifespan debe pasar sin tocar"
    print("detalles OK")

    # --- 7. LA APP REAL con UI_PASSWORD: queda cableado en API, interfaz y WebSocket ---
    os.environ["UI_PASSWORD"] = PW
    os.environ["DATA_DIR"] = tempfile.mkdtemp()
    os.environ["CONGA_MODE"] = "mock"
    import backend.app as real
    app = real.app
    cred = [("Authorization", basic(PW))]
    assert (await http(app, path="/api/info"))[0] == 200
    for path in ("/api/state", "/", "/index.html", "/api/zones"):
        assert (await http(app, path=path))[0] == 401, path
        assert (await http(app, path=path, headers=cred))[0] == 200, path
    assert (await http(app, "POST", "/api/command", [("Content-Type", "application/json")]))[0] == 401
    assert (await http(app, "POST", "/api/command", cred + [("Origin", "http://otra.web")]))[0] == 403
    assert await ws(app) == ["websocket.close:1008"]
    assert (await ws(app, cred))[0] == "websocket.accept"
    print("app real protegida (API, interfaz y WebSocket) OK")


asyncio.run(main())

# --- 8. sin UI_PASSWORD no se instala nada: todo sigue abierto como siempre (add-on de HA con ingress) ---
import subprocess
env = {k: v for k, v in os.environ.items() if k != "UI_PASSWORD"}
env.update(DATA_DIR=tempfile.mkdtemp(), CONGA_MODE="mock", MQTT_HOST="")
out = subprocess.run([sys.executable, "-c", "import backend.app as a; print('MIDDLEWARES=%d' % len(a.app.user_middleware))"],
                     cwd=ROOT, env=env, capture_output=True, text=True, timeout=60).stdout
assert "MIDDLEWARES=0" in out, out
print("sin UI_PASSWORD no se instala ningun filtro OK")
print("\nTODO OK: contraseña opcional de la interfaz")
