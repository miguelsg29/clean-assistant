"""Informe de diagnóstico para adjuntar a un aviso en GitHub: versión, modelo, estado y las últimas
líneas del registro, SIN datos privados. Lo que identifica al robot, la red o la casa (DID, número de
serie, MAC, IP, claves, nombres de habitaciones, mapas, zonas y horarios) se sustituye por marcas.
"""
from __future__ import annotations
import re
from collections import deque

LOG_LINES = 400
log_lines: deque = deque(maxlen=LOG_LINES)     # lo llena app.py con cada línea del registro

_JWT = re.compile(r"\beyJ[\w-]+(?:\.[\w-]*)*")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_MAC = re.compile(r"\b[0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5}\b")
_IP = re.compile(r"\b(?!0\.0\.0\.0\b|127\.0\.0\.1\b)\d{1,3}(?:\.\d{1,3}){3}\b")
_HEX = re.compile(r"\b(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{16,}\b")
_LONG = re.compile(r"\d{8,}")
# valores de un JSON o dict impreso en el registro (capturas del modo Cloud + Local)
_ID_KEY = re.compile(r"""(['"](?:sn|did|mac|userid|user_id|deviceid|id|token|auth|key|password|ssid|ip)['"]"""
                     r"""\s*:\s*)(?:"[^"]*"|'[^']*'|[\w.-]+)""", re.I)
_NAME_KEY = re.compile(r"""(['"]\w*name['"]\s*:\s*)(?:"(?:[^"\\]|\\.)*"|'[^']*')""", re.I)
_SN = re.compile(r"\b(SN|MAC|DID)([ =]+)(?!de\b)[\w:-]*\d[\w:-]*")
_MAP_LINE = re.compile(r"(\] mapa: ).+?( \d+x\d+ \()")
_QUOTED_PLAN = re.compile(r"((?:lanzo|plan) )'.*?'")


def redact(text: str, secrets: dict | None = None) -> str:
    """Quita los datos privados. `secrets`: {valor conocido: marca que lo sustituye}."""
    text = _JWT.sub("<jwt>", text)
    # los conocidos, de más largo a más corto (uno puede contener a otro)
    for value in sorted((secrets or {}), key=lambda v: -len(str(v))):
        v = str(value).strip()
        if len(v) >= 3:
            text = re.sub(rf"(?<!\w){re.escape(v)}(?!\w)", lambda _m, r=secrets[value]: f"<{r}>", text)
    text = _NAME_KEY.sub(r'\1"<nombre>"', text)
    text = _ID_KEY.sub(r'\1"<oculto>"', text)
    text = _MAP_LINE.sub(r"\1<mapa>\2", text)
    text = _QUOTED_PLAN.sub(r"\1<horario>", text)
    text = _SN.sub(r"\1\2<oculto>", text)
    text = _EMAIL.sub("<correo>", text)
    text = _MAC.sub("<mac>", text)
    text = _IP.sub("<ip>", text)
    text = _HEX.sub("<clave>", text)
    seen: dict = {}                       # el mismo número largo, la misma marca: se puede seguir

    def num(m):
        return f"<num{seen.setdefault(m.group(0), len(seen) + 1)}>"
    return _LONG.sub(num, text)


def build(info: dict, secrets: dict | None = None, lines=None) -> str:
    """Informe en texto: datos + registro."""
    out = ["Clean Assistant — informe de diagnóstico", ""]
    out += [f"{k}: {v}" for k, v in info.items()]
    out += ["", "--- registro ---"]
    out += list(log_lines if lines is None else lines)
    return redact("\n".join(out), secrets) + "\n"
