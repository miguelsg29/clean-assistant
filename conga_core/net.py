"""Opciones de las conexiones que abren los robots."""
from __future__ import annotations
import socket

# un robot que se apaga o pierde el WiFi no cierra la conexión: sin esto seguiría «conectado» para
# siempre. Con estos valores se nota en alrededor de un minuto.
KEEPALIVE_IDLE_S, KEEPALIVE_INTERVAL_S, KEEPALIVE_PROBES = 30, 10, 3


def enable_keepalive(sock):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        # los nombres cambian según el sistema (macOS: TCP_KEEPALIVE en vez de TCP_KEEPIDLE)
        idle = getattr(socket, "TCP_KEEPIDLE", getattr(socket, "TCP_KEEPALIVE", None))
        for opt, val in ((idle, KEEPALIVE_IDLE_S),
                         (getattr(socket, "TCP_KEEPINTVL", None), KEEPALIVE_INTERVAL_S),
                         (getattr(socket, "TCP_KEEPCNT", None), KEEPALIVE_PROBES)):
            if opt is not None:
                sock.setsockopt(socket.IPPROTO_TCP, opt, val)
    except OSError:
        pass          # sin keepalive el robot sigue funcionando, solo se tarda más en notar su caída
