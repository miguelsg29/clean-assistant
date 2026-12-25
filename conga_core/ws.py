"""Helpers de bajo nivel para el WebSocket con el robot (RFC 6455).

El robot es el cliente WS (sus frames van enmascarados); nosotros somos el
servidor (respondemos sin máscara). Portado del puente probado.
"""
from __future__ import annotations
import base64
import hashlib
import struct
import threading
import weakref

from .config import WS_MAGIC


def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        c = sock.recv(n - len(buf))
        if not c:
            return buf if buf else None
        buf += c
    return buf


def recv_http_headers(sock):
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = sock.recv(1)
        if not c:
            break
        buf += c
    return buf


def accept(sock) -> bool:
    """Handshake WebSocket con el robot. False si lo que llega no lo es."""
    req = recv_http_headers(sock)
    key = None
    for l in req.split(b"\r\n"):
        if l.lower().startswith(b"sec-websocket-key:"):
            key = l.split(b":", 1)[1].strip().decode()
    if not key:
        return False
    accept = base64.b64encode(
        hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
    sock.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                  "Connection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
    return True


# Mensajes fragmentados a medio recibir, por conexión: sock -> (opcode, [trozos], tamaño)
_partial = weakref.WeakKeyDictionary()
MAX_MESSAGE = 32 * 1024 * 1024     # un mapa real ocupa cientos de KiB; más que esto se descarta


def read_frame(sock):
    """Devuelve el siguiente MENSAJE como (opcode, payload), o (None, None) si se cierra.

    El robot parte los mensajes grandes en varios frames (bit FIN a 0 + frames de continuación,
    opcode 0): p. ej. el mapa tras una hora limpiando o la respuesta de getMapAll con muchos mapas.
    Antes se tomaba el primer trozo como mensaje entero y el mapa daba «Error -5 ... truncated
    stream» (#52). Aquí se juntan los trozos y se devuelve el mensaje completo con el opcode del
    primero. Los frames de control (ping, pong, close) pueden llegar entre trozos: se devuelven
    al momento y el mensaje a medias se sigue juntando en la siguiente llamada."""
    while True:
        fin, opcode, payload = _read_one(sock)
        if opcode is None:
            _partial.pop(sock, None)
            return None, None
        if opcode >= 0x8:                       # control: nunca va fragmentado
            return opcode, payload
        if opcode == 0x0:                       # continuación
            st = _partial.get(sock)
            if st is None:
                continue                        # sin inicio (no debería pasar): se descarta
            op0, chunks, size = st
            chunks.append(payload)
            size += len(payload)
            if size > MAX_MESSAGE:
                _partial.pop(sock, None)
                continue
            if fin:
                _partial.pop(sock, None)
                return op0, b"".join(chunks)
            _partial[sock] = (op0, chunks, size)
            continue
        if fin:                                 # mensaje en un solo frame (lo normal)
            _partial.pop(sock, None)
            return opcode, payload
        _partial[sock] = (opcode, [payload], len(payload))


def _read_one(sock):
    """Lee UN frame: (fin, opcode, payload) o (None, None, None) si se cierra."""
    hdr = recv_exact(sock, 2)
    if not hdr or len(hdr) < 2:
        return None, None, None
    b1, b2 = hdr[0], hdr[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0f
    masked = (b2 & 0x80) != 0
    length = b2 & 0x7f
    if length == 126:
        length = struct.unpack(">H", recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", recv_exact(sock, 8))[0]
    mask = recv_exact(sock, 4) if masked else b""
    payload = recv_exact(sock, length) if length else b""
    if masked and payload:
        payload = bytes(payload[i] ^ mask[i % 4] for i in range(len(payload)))
    return fin, opcode, payload


# Un bloqueo de escritura por conexión: sock -> Lock
_write_locks = weakref.WeakKeyDictionary()
_write_locks_guard = threading.Lock()


def _write_lock(sock):
    with _write_locks_guard:
        return _write_locks.setdefault(sock, threading.Lock())


def send(sock, data, opcode=0x1, mask=False):
    """Envía un frame WS. mask=True cuando actuamos como CLIENTE (hacia la nube).

    Se puede llamar desde varios hilos: una orden (web, HA, un horario) puede coincidir con la respuesta
    a un mensaje del robot, y dos escrituras a la vez en la misma conexión TLS la rompen."""
    import os
    if isinstance(data, str):
        data = data.encode("utf-8")
    b1 = 0x80 | opcode
    length = len(data)
    mbit = 0x80 if mask else 0
    if length < 126:
        header = struct.pack("!BB", b1, length | mbit)
    elif length < 65536:
        header = struct.pack("!BBH", b1, 126 | mbit, length)
    else:
        header = struct.pack("!BBQ", b1, 127 | mbit, length)
    if mask:
        mk = os.urandom(4)
        data = bytes(data[i] ^ mk[i % 4] for i in range(len(data)))
        header += mk
    with _write_lock(sock):
        sock.sendall(header + data)
