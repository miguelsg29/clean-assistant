"""Los robots de una instalación (#48).

El principal es el de siempre: su identidad sale del entorno o de DATA_DIR/identity.json y sus datos van
en DATA_DIR. Los demás se añaden con una carpeta DATA_DIR/robots/<SN>/ que tenga su identity.json (la
misma que se exporta desde la web) y, si se traen de otra instalación, el resto de sus datos.

`identity.json` admite además, solo para ellos, `mqtt_node` (su nombre en los topics; por defecto,
conga_<DID>) y `name` (cómo se llama en la web).
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass

from backend.mqtt_bridge import _safe_id
from backend.robot_context import robot_data_dir
from conga_core.config import RobotConfig, load_identity, real_mac, real_sn


@dataclass
class Secondary:
    cfg: RobotConfig
    id: str             # cómo se le llama en la web (/robots/<id>/); no revela su SN
    node: str           # nombre en los topics MQTT
    name: str


def robot_id(sn: str) -> str:
    return hashlib.sha256(sn.encode()).hexdigest()[:8]


def robot_folders(base: str) -> list[str]:
    folder = os.path.join(base, "robots")
    try:
        # todo lo que no sea un fichero suelto: una carpeta que no se deja mirar también cuenta
        return sorted(n for n in os.listdir(folder) if not os.path.isfile(os.path.join(folder, n)))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as e:                # está, pero no se puede leer: no es lo mismo que no tener más robots
        return [f"({e.strerror or e})"]


def find_secondaries(base: str, main: RobotConfig, main_node: str, log=print):
    """Los robots que hay en <base>/robots/: (los que se atienden, RobotConfig de los que no). El que no se
    pueda distinguir de los demás con seguridad se deja fuera, avisando: atenderlo podría darle a uno la
    identidad o los datos de otro."""
    names = robot_folders(base)
    if names and (not main.configured or not real_sn(main.sn)):
        log("[robots] hay más robots en robots/, pero el principal aún no tiene su identidad (DID y SN) y no "
            "se puede saber cuál es cada uno: impórtala desde la web o ponla en la configuración, y reinicia")
    out: list[Secondary] = []
    ignored = []
    for n in names:
        ident: dict = {}
        try:
            ident = load_identity(os.path.join(base, "robots", n, "identity.json"))
            path = robot_data_dir(base, n)
            why = _why_not(ident, n)
        except ValueError as e:             # la carpeta no se llama como un SN
            why = str(e)
        if not why and not (main.configured and real_sn(main.sn)):
            why = "falta la identidad del principal"
        if not why:
            # lo ya comprobado, no lo que ponga el fichero: podría llevar espacios u otros restos
            checked = {"did": _number(ident["did"]), "userid": _number(ident["userid"]), "sn": n}
            cfg = RobotConfig.for_secondary({**ident, **checked}, path, main)
            new = Secondary(cfg, robot_id(cfg.sn), _safe_id(str(ident.get("mqtt_node") or "").strip())
                            or f"conga_{cfg.did}", str(ident.get("name") or "").strip())
            why = next(filter(None, (_clash(new, o) for o in [Secondary(main, "", main_node, "")] + out)), None)
        if why:
            log(f"[robots] no se atiende al robot de robots/{n}: {why}")
            ignored += [RobotConfig(did=0, sn=n, mac=""),
                        RobotConfig(did=_number(ident.get("did")), sn=ident.get("sn"), mac=ident.get("mac"))]
        else:
            out.append(new)
    return out, ignored


def _number(value) -> int:
    """Un número entero tal cual, o 0: int() convertiría 222.9 o true en el DID de otro robot."""
    text = "" if isinstance(value, bool) else str(value).strip()
    return int(text) if re.fullmatch(r"0{0,99}[0-9]{1,18}", text) else 0


def _why_not(ident: dict, folder: str):
    if _number(ident.get("did")) in (0, 123456) or not _number(ident.get("userid")) or not real_sn(ident.get("sn")):
        return "no tiene un identity.json válido (did, userid y sn)"
    return None if real_sn(ident["sn"]) == folder else "el SN de su identity.json no es el de la carpeta"


def _clash(a: Secondary, b: Secondary):
    """Lo que tienen igual dos robots y tendría que ser distinto."""
    for what, x, y in (("DID", a.cfg.did, b.cfg.did), ("SN", real_sn(a.cfg.sn), real_sn(b.cfg.sn)),
                       ("MAC", real_mac(a.cfg.mac), real_mac(b.cfg.mac)), ("nombre MQTT", a.node, b.node),
                       ("dirección en la web", a.id, b.id)):
        if x and x == y:
            return f"su {what} es también de otro robot"
