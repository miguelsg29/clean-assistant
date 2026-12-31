"""Lectura y escritura de los ficheros JSON de datos (mapas, zonas, horarios, identidad…).

Antes se escribían encima del fichero bueno: un corte de luz a media escritura lo dejaba a medias,
al arrancar se leía como vacío y el siguiente guardado borraba lo que quedara. Aquí:

- `save` escribe en un fichero temporal y lo cambia por el bueno de una vez, así que siempre queda
  entero el anterior o el nuevo.
- `load` guarda una copia (`.bak`) de lo último que se leyó bien. Si el fichero está dañado, lo
  aparta como `.corrupt` y recupera esa copia.
"""
from __future__ import annotations
import json
import os
import shutil
import threading
import time

_lock = threading.Lock()
_failed: set = set()        # ficheros cuyo guardado ya se ha avisado que falla


def _read(path: str, kind):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if kind is not None and not isinstance(data, kind):
        raise ValueError(f"se esperaba {kind.__name__}")
    return data


def _replace(tmp: str, path: str):
    for i in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:         # Windows: otro proceso (antivirus, copia) lo tiene abierto
            if i == 4:
                raise
            time.sleep(0.05)


def _write(path: str, text: str):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    _replace(tmp, path)


def load(path: str, default=None, kind=dict, log=print):
    """Contenido del fichero, o `default` si no existe o no se puede recuperar. `kind`: tipo que
    debe tener (dict por defecto; None = cualquiera)."""
    with _lock:
        if not os.path.exists(path):
            return default
        bak, name = path + ".bak", os.path.basename(path)
        try:
            data = _read(path, kind)
        except OSError as e:
            log(f"[datos] no se puede leer {name}: {e}")
            return default
        except ValueError as e:
            log(f"[datos] {name} está dañado ({e})")
            try:
                shutil.copyfile(path, path + ".corrupt")
            except OSError:
                pass
            try:
                data = _read(bak, kind)
            except (OSError, ValueError):
                log(f"[datos] {name}: no hay copia que recuperar; se empieza de cero "
                    f"(lo dañado queda en {name}.corrupt)")
                return default
            log(f"[datos] {name} recuperado de su copia")
            try:
                shutil.copyfile(bak, path + ".tmp")
                _replace(path + ".tmp", path)
            except OSError:
                pass
            return data
        try:
            shutil.copyfile(path, bak + ".tmp")
            _replace(bak + ".tmp", bak)
        except OSError:
            pass
        return data


def save(path: str, data, indent=None, log=print) -> bool:
    """Guarda `data` de una vez. Devuelve False si no se pudo (se avisa una vez por fichero)."""
    try:
        text = json.dumps(data, ensure_ascii=False, indent=indent)
        with _lock:
            _write(path, text)
    except (OSError, TypeError, ValueError, RuntimeError) as e:
        if path not in _failed:
            _failed.add(path)
            log(f"[datos] no se pudo guardar {os.path.basename(path)}: {e}")
        return False
    _failed.discard(path)
    return True
