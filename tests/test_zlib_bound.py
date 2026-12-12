"""conga_core/safezlib.py: las tramas de mapa del robot no pueden agotar la memoria al descomprimirse.

El protocolo limita la trama comprimida a 1 MiB, pero zlib infla ~1000x: una trama legal de ceros ocupa
~1 GiB al descomprimirla con zlib.decompress() (medido: OOM con 256 MiB). Robots simulados y datos inventados.
"""
import os
import random
import sys
import time
import tracemalloc
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from conga_core import map as cmap
from conga_core.legacy import mapdecode
from conga_core.safezlib import MAX_INFLATED, inflate


def bomb(max_compressed=(1 << 20) - 4096):
    """Trama zlib (cabecera 78 9c) que cabe en el límite de 1 MiB del protocolo y se infla ~1000 veces."""
    c = zlib.compressobj(6)
    out, size, zeros = [], 0, b"\0" * (1 << 20)
    while size < max_compressed:
        d = c.compress(zeros)
        out.append(d)
        size += len(d)
    out.append(c.flush())
    return b"".join(out)


# --- 1. mismo resultado que zlib.decompress en datos normales ---
random.seed(7)
for data in (b"", b"x", bytes(random.getrandbits(8) for _ in range(5000)), b"\0" * 300_000, os.urandom(2000) * 50):
    z = zlib.compress(data)
    assert inflate(z) == zlib.decompress(z) == data
assert inflate(zlib.compress(b"abc") + b"basura al final") == b"abc"      # como zlib.decompress: ignora lo que sobra
print("equivalente a zlib.decompress en datos normales OK")

# --- 2. la bomba (1 MiB legal) se rechaza rápido y sin reservar memoria ---
b = bomb()
assert len(b) <= (1 << 20), len(b)
assert len(zlib.decompressobj().decompress(b, 64 << 20)) == 64 << 20, "la trama de prueba debería inflarse mucho más"
tracemalloc.start()
t0 = time.time()
try:
    inflate(b)
except ValueError as e:
    assert "más de" in str(e), e
else:
    raise AssertionError("la bomba se descomprimió entera")
peak = tracemalloc.get_traced_memory()[1]
tracemalloc.stop()
assert time.time() - t0 < 3, "rechazar la bomba no debe tardar"
assert peak < MAX_INFLATED * 3, f"pico de memoria {peak / 2**20:.0f} MiB"     # medido ~2x el tope; sin tope serían ~1 GiB
print(f"bomba de {len(b) / 2**20:.2f} MiB rechazada en {time.time() - t0:.2f} s, pico {peak / 2**20:.0f} MiB (tope {MAX_INFLATED >> 20} MiB)")

# --- 3. el tope es exacto: limit bytes sí, limit + 1 no ---
z = zlib.compress(b"a" * 1000)
assert len(inflate(z, limit=1000)) == 1000
try:
    inflate(z, limit=999)
except ValueError:
    pass
else:
    raise AssertionError("limit + 1 debería rechazarse")
print("tope exacto OK")

# --- 4. flujos inválidos o truncados: zlib.error, como antes ---
for bad in (zlib.compress(b"hola mundo" * 100)[:-6], b"no es zlib", b"\x78\x9c\x00\x01"):
    try:
        inflate(bad)
    except zlib.error:
        continue
    raise AssertionError(f"debería ser zlib.error: {bad[:12]!r}")
print("truncado / invalido -> zlib.error OK")

# --- 5. los dos puntos de entrada reales (los llaman con `except Exception` y lo registran) ---
for nombre, f in (("legacy decode_map", lambda: mapdecode.decode_map(b)),
                  ("backend nuevo decode_map", lambda: cmap.decode_map(b"\0\0\0\0" + b))):
    try:
        f()
    except MemoryError:
        raise AssertionError(f"{nombre}: MemoryError")
    except ValueError as e:
        assert "más de" in str(e), (nombre, e)
    else:
        raise AssertionError(f"{nombre}: aceptó la bomba")
print("decode_map (legacy y nuevo) rechazan la bomba con ValueError OK")

print("\nTODO OK: descompresión de mapas con tope")
