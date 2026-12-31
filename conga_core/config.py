"""Configuración e identidad del robot para el servidor local (RealRobot)."""
from __future__ import annotations
import base64
import json
import os
import re
from dataclasses import dataclass, field

from . import jsonstore

# GUID mágico del handshake WebSocket (RFC 6455) que usa el firmware del robot.
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def load_env(path: str = ".env"):
    """Lector simple de .env; prioridad: variable de entorno > .env > default."""
    env = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")

    def get(key, default=None):
        return os.environ.get(key, env.get(key, default))
    return get


def make_synthetic_jwt(did, factory_id) -> str:
    """JWT con estructura válida, firma FALSA y SIN caducidad. El robot no valida
    la firma (solo necesita code:0 y respuesta bien formada)."""
    def b64url(d):
        return base64.urlsafe_b64encode(d).decode().rstrip("=")
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {"value": json.dumps({"data": {"FACTORY_ID": str(factory_id)},
               "clientType": "ROBOT", "id": str(did), "resetCode": 0}),
               "version": None, "scope": None, "timestamp": None}
    h = b64url(json.dumps(header, separators=(",", ":")).encode())
    p = b64url(json.dumps(payload, separators=(",", ":")).encode())
    return f"{h}.{p}.SYNTHETIC0SIGNATURE0NO0VALIDATION0NEEDED000000000000000000000"


# valores de relleno (.env.example, add-on y los de ejemplo de abajo): no identifican a ningún robot
_PLACEHOLDER_SNS = {"0", "500400000000", "PON_AQUI_EL_SN_DE_TU_ROBOT"}
_PLACEHOLDER_MACS = {"00:00:00:00:00:00", "12:34:56:78:9a:bc"}


def real_sn(value) -> str:
    """El SN si es de un robot de verdad; "" si falta o es uno de los de relleno."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    sn = str(value).strip()
    return "" if sn in _PLACEHOLDER_SNS else sn


def real_mac(value) -> str:
    """La MAC normalizada (aa:bb:cc:dd:ee:ff) si es válida y real; "" si no."""
    mac = str(value or "").strip().lower().replace("-", ":")
    if mac in _PLACEHOLDER_MACS or not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        return ""
    return mac


@dataclass
class RobotConfig:
    """Identificadores de TU Conga (salen del login capturado con el MITM) y
    parámetros del servidor. Los valores por defecto son de EJEMPLO."""
    did: int = 123456
    userid: int = 654321
    sn: str = "500400000000"
    mac: str = "12:34:56:78:9A:BC"
    factory_id: str = "1003"
    project_type: str = "CECOTECCRL350-1001"
    listen_port: int = 9090
    cert_path: str = "cert.pem"
    key_path: str = "key.pem"
    auth_jwt: str = ""     # vacío -> se genera un JWT sintético
    # enlace: "local" (impersonador) o "cloud" (pasarela robot<->nube real, la app oficial funciona)
    link_mode: str = "local"
    cloud_ip: str = "43.158.121.228"          # IP real de tcp-cecotec.3irobotix.net
    cloud_host: str = "tcp-cecotec.3irobotix.net"
    cloud_port: int = 9090
    # carpeta de los datos de ESTE robot (identity.json, oneoff_orders.json)
    data_dir: str = field(default_factory=lambda: os.environ.get("DATA_DIR", "."))

    @property
    def identity_path(self) -> str:
        return os.path.join(self.data_dir, "identity.json")

    @property
    def jwt(self) -> str:
        return self.auth_jwt or make_synthetic_jwt(self.did, self.factory_id)

    @property
    def configured(self) -> bool:
        """True si hay una identidad real (no los ejemplos ni el 0 del add-on)."""
        return self.did not in (0, 123456)

    @classmethod
    def from_env(cls, path: str = ".env", *, data_dir: str | None = None) -> "RobotConfig":
        """`data_dir`: carpeta de la que sale la identidad guardada (por defecto, DATA_DIR). Lo que esa
        identidad no traiga se rellena con el entorno, que describe al robot principal."""
        e = load_env(path)
        cfg = cls(
            did=int(e("ROBOT_DID", "123456")),
            userid=int(e("ROBOT_USERID", "654321")),
            sn=e("ROBOT_SN", "500400000000"),
            mac=e("ROBOT_MAC", "12:34:56:78:9A:BC"),
            factory_id=e("FACTORY_ID", "1003"),
            project_type=e("PROJECT_TYPE", "CECOTECCRL350-1001"),
            listen_port=int(e("LISTEN_PORT", "9090")),
            cert_path=e("CERT_PATH", "cert.pem"),
            key_path=e("KEY_PATH", "key.pem"),
            auth_jwt=(e("AUTH_JWT", "") or "").strip(),
            link_mode=(e("CONGA_LINK", "local") or "local").lower(),
            cloud_ip=e("CLOUD_IP", "43.158.121.228"),
            cloud_host=e("CLOUD_HOST", "tcp-cecotec.3irobotix.net"),
            cloud_port=int(e("CLOUD_PORT", "9090")),
        )
        if data_dir is not None:
            cfg.data_dir = data_dir
        cfg.apply_identity(load_identity(cfg.identity_path))   # identidad capturada de la nube (si existe) manda
        return cfg

    @classmethod
    def for_secondary(cls, ident: dict, data_dir: str, main: "RobotConfig") -> "RobotConfig":
        """Un robot que no es el principal (#48). Quién es sale SOLO de `ident`, su identity.json: el entorno
        describe al principal, y con sus IDs o su JWT este robot recibiría la identidad de otro. Del
        principal toma lo que es del servidor: puerto, certificados y nube."""
        cfg = cls(did=0, userid=0, sn="", mac="", data_dir=data_dir, listen_port=main.listen_port,
                  cert_path=main.cert_path, key_path=main.key_path, cloud_ip=main.cloud_ip,
                  cloud_host=main.cloud_host, cloud_port=main.cloud_port)
        cfg.apply_identity(ident)
        return cfg

    def apply_identity(self, ident: dict):
        """Aplica una identidad capturada (auto-provisión) sobre los IDs del robot."""
        if not ident:
            return
        for k in ("did", "userid"):
            if ident.get(k) is not None:
                setattr(self, k, int(ident[k]))
        for k in ("sn", "mac", "factory_id", "project_type"):
            if ident.get(k):
                setattr(self, k, str(ident[k]))


# Identidad capturada de la nube (auto-provisión). Se guarda en DATA_DIR (en el
# add-on, /data) para que persista y NO haya que volver a la nube en cada arranque.
IDENTITY_PATH = os.path.join(os.environ.get("DATA_DIR", "."), "identity.json")


def load_identity(path: str = IDENTITY_PATH) -> dict:
    return jsonstore.load(path, {})


def save_identity(ident: dict, path: str = IDENTITY_PATH):
    jsonstore.save(path, ident, indent=1)
