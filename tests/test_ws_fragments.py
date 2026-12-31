"""El robot parte los mensajes grandes (el mapa tras mucho rato limpiando, getMapAll con muchos mapas) en
varios frames WebSocket: el primero con FIN=0 y los demás de continuación (opcode 0). ws.read_frame debe
juntarlos y devolver el mensaje entero. Antes devolvía solo el primer trozo y el mapa daba
«Error -5 while decompressing data: incomplete or truncated stream» (#52)."""
import os
import socket
import struct
import sys
import threading
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import ws
from conga_core.safezlib import inflate


def frame(payload: bytes, opcode: int, fin: bool, mask=b"\x11\x22\x33\x44") -> bytes:
    """Frame WS como lo manda el robot (cliente): enmascarado."""
    b1 = (0x80 if fin else 0) | opcode
    n = len(payload)
    if n < 126:
        hdr = struct.pack("!BB", b1, 0x80 | n)
    elif n < 65536:
        hdr = struct.pack("!BBH", b1, 0x80 | 126, n)
    else:
        hdr = struct.pack("!BBQ", b1, 0x80 | 127, n)
    return hdr + mask + bytes(payload[i] ^ mask[i % 4] for i in range(n))


def feed(data: bytes):
    a, b = socket.socketpair()
    t = threading.Thread(target=lambda: (a.sendall(data), a.close()))
    t.start()
    return b, t


# un "mapa" grande: cabecera + zlib, partido en tres trozos con un ping en medio
raw = os.urandom(50_000) + b"syn_no_cache" * 2000
msg = b"\x00\x01syn_no_cache" + zlib.compress(raw)
c1, c2, c3 = msg[:1000], msg[1000:30000], msg[30000:]
data = (frame(c1, 0x2, False) + frame(b"hola", 0x9, True) + frame(c2, 0x0, False)
        + frame(c3, 0x0, True) + frame(b'{"service":"heart-beat"}', 0x1, True))
s, t = feed(data)

op, pl = ws.read_frame(s)
assert (op, pl) == (0x9, b"hola"), "el ping entre trozos se devuelve al momento"
op, pl = ws.read_frame(s)
assert op == 0x2, f"el mensaje lleva el opcode del primer trozo, no {op}"
assert pl == msg, f"mensaje incompleto: {len(pl)} de {len(msg)} bytes"
assert inflate(pl[pl.find(b"\x78\x9c"):]) == raw, "el zlib juntado se descomprime entero"
op, pl = ws.read_frame(s)
assert (op, pl) == (0x1, b'{"service":"heart-beat"}'), "el siguiente mensaje sale normal"
assert ws.read_frame(s) == (None, None), "al cerrar devuelve (None, None)"
t.join()
s.close()
print("mensaje fragmentado + ping intercalado OK")

# lo de siempre: mensajes de un solo frame, sin cambios
s, t = feed(frame(b"libuwsc", 0x1, True) + frame(b"x" * 70_000, 0x1, True))
assert ws.read_frame(s) == (0x1, b"libuwsc")
assert ws.read_frame(s) == (0x1, b"x" * 70_000)
assert ws.read_frame(s) == (None, None)
t.join()
s.close()
print("mensajes de un solo frame OK")

# una continuación suelta (sin inicio) se descarta sin romper lo que viene después
s, t = feed(frame(b"suelto", 0x0, True) + frame(b"ok", 0x1, True))
assert ws.read_frame(s) == (0x1, b"ok")
t.join()
s.close()

# conexión cortada a mitad de un mensaje fragmentado: (None, None) y no queda nada a medias
s, t = feed(frame(b"mitad", 0x2, False))
assert ws.read_frame(s) == (None, None)
assert s not in ws._partial
t.join()
s.close()
print("continuación suelta y corte a medias OK")
