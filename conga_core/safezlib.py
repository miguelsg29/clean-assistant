"""Descompresión zlib con tope de tamaño.

Las tramas de mapa las manda el robot. El protocolo limita la trama comprimida (1 MiB en la generación
antigua), pero zlib puede inflar ~1000 veces: una trama legal de 1 MiB llenas de ceros se convierte en
~1 GiB al hacer `zlib.decompress()`, y el proceso muere por falta de memoria (medido: OOM con 256 MiB de
límite). Un mapa real descomprimido ocupa unos cientos de KiB; el tope deja mucho margen.
"""
from __future__ import annotations

import zlib

MAX_INFLATED = 32 << 20     # 32 MiB: ~100 veces más que un mapa real


def inflate(data: bytes, limit: int = MAX_INFLATED) -> bytes:
    """Como `zlib.decompress(data)`, pero lanza ValueError si el resultado supera `limit` bytes y
    zlib.error (igual que antes) si el flujo es inválido o está truncado. La memoria queda acotada
    por el tope (el pico medido es ~2x `limit` por cómo crece el búfer de salida), no por lo que
    diga la trama."""
    d = zlib.decompressobj()
    out = d.decompress(data, limit + 1)          # como mucho limit + 1 bytes
    if len(out) > limit:
        raise ValueError(f"zlib: más de {limit} bytes descomprimidos (trama corrupta o maliciosa)")
    if not d.eof:
        raise zlib.error("Error -5 while decompressing data: incomplete or truncated stream")
    return out
