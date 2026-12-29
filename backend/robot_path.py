"""Qué robot maneja cada petición web cuando hay varios (#48).

Todo lo de un robot (interfaz, API y WebSocket) cuelga de /robots/<id>/; sin ese prefijo es el principal,
como siempre. La interfaz ya calcula sus direcciones a partir de la página en la que está, así que es la
misma para todos.

Es un ASGI puro: el robot queda fijado durante toda la petición, incluidos los WebSocket.
"""
from __future__ import annotations

PREFIX = "/robots/"


class RobotPath:
    def __init__(self, app, contexts):
        self.app = app
        self.main = contexts[0]
        self.by_id = {c.id: c for c in contexts[1:]}

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        c, base = self.main, scope.get("root_path", "").rstrip("/")
        path = scope["path"]
        base = base if base and path.startswith(base + "/") else ""     # `path` puede llevarlo delante o no
        if path.startswith(base + PREFIX):
            robot, slash, rest = path[len(base + PREFIX):].partition("/")
            c = self.by_id.get(robot)
            if c is None:
                return await self._reply(scope, send, 404)
            if not slash:                    # sin la barra final, la interfaz calcularía mal sus direcciones
                # relativa: detrás del ingress de HA hay más ruta delante que aquí no se ve
                query = scope.get("query_string", b"")
                return await self._reply(scope, send, 307, (b"location", robot.encode() + b"/" + (query and b"?" + query)))
            scope = dict(scope, path=f"{base}/{rest}")
            raw, cut = scope.get("raw_path"), (PREFIX + robot).encode()
            if raw:
                scope["raw_path"] = raw.replace(cut, b"", 1) if cut in raw else scope["path"].encode()
        with c.active():
            await self.app(scope, receive, send)

    @staticmethod
    async def _reply(scope, send, status, *headers):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-length", b"0"), *headers]})
        await send({"type": "http.response.body", "body": b""})
