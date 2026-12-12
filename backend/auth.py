"""Contraseña opcional para la interfaz web y la API (instalaciones Docker).

La interfaz y la API no tienen autenticación propia: en la app de Home Assistant solo se abren por
ingress (con la sesión de HA), pero con Docker el puerto 8000 queda publicado y cualquiera que llegue
a él puede manejar el robot. Si defines `UI_PASSWORD` (en `.env` o en el entorno), este filtro lo exige
en TODO (API, WebSocket y ficheros de la interfaz): el navegador pide usuario y contraseña (HTTP Basic;
el usuario puede ser cualquiera). Sin `UI_PASSWORD` no se instala y nada cambia.

Además, con contraseña activada se rechazan las peticiones que cambian algo (y los WebSocket) cuyo
`Origin` no sea el propio servidor: el navegador adjunta solo las credenciales Basic ya guardadas a
peticiones de otros sitios, y así una web ajena no puede mandar órdenes al robot en tu nombre.

Es un ASGI puro (sin dependencias). Excepción: `GET /api/info` (versión y modo) queda abierto para
los healthchecks de Docker/Kubernetes.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
from urllib.parse import urlsplit

OPEN_PATHS = frozenset({"/api/info"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class PasswordGate:
    def __init__(self, app, password: str, open_paths=OPEN_PATHS, fail_delay: float = 0.5):
        if not password:
            raise ValueError("PasswordGate necesita una contraseña")
        self.app = app
        self._pw = password.encode("utf-8")
        self.open_paths = frozenset(open_paths)
        self.fail_delay = fail_delay          # frena un poco la fuerza bruta (una conexión a la vez)

    # ---- comprobaciones ----
    def _password_ok(self, header: bytes | None) -> bool:
        if not header or not header[:6].lower() == b"basic ":
            return False
        try:
            decoded = base64.b64decode(header[6:].strip(), validate=True)
        except (binascii.Error, ValueError):
            return False
        _user, sep, given = decoded.partition(b":")
        return bool(sep) and hmac.compare_digest(given, self._pw)

    @staticmethod
    def _same_origin(headers: dict) -> bool:
        origin = headers.get(b"origin")
        if not origin:
            return True                       # fetch/curl sin Origin (el navegador lo envía en POST y WebSocket)
        try:
            netloc = urlsplit(origin.decode("latin-1")).netloc.lower()
        except ValueError:
            return False
        hosts = {headers.get(b"host", b"").decode("latin-1").lower(),
                 headers.get(b"x-forwarded-host", b"").decode("latin-1").lower()} - {""}
        return netloc in hosts

    # ---- ASGI ----
    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        if kind == "http" and scope.get("method") == "GET" and scope.get("path") in self.open_paths:
            return await self.app(scope, receive, send)
        changes = kind == "websocket" or scope.get("method") not in SAFE_METHODS
        if changes and not self._same_origin(headers):
            return await self._reject(kind, send, 403, b"Origin no permitido")
        if not self._password_ok(headers.get(b"authorization")):
            if self.fail_delay:
                await asyncio.sleep(self.fail_delay)
            return await self._reject(kind, send, 401, b"Se necesita la contrasena (UI_PASSWORD)",
                                      challenge=True)
        return await self.app(scope, receive, send)

    @staticmethod
    async def _reject(kind, send, status, body, challenge=False):
        if kind == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        hdrs = [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store")]
        if challenge:
            hdrs.append((b"www-authenticate", b'Basic realm="Clean Assistant", charset="UTF-8"'))
        await send({"type": "http.response.start", "status": status, "headers": hdrs})
        await send({"type": "http.response.body", "body": body})
