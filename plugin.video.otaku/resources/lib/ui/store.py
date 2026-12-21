"""store.py - Small JSON files in the addon profile
==================================================
What Otaku remembers per show (like the release picked for it) lives in its own file here, not in Kodi's settings. A setting write rewrites the
whole settings file and makes the service reload every setting, and reads go through the service's
window property cache, which is out of date until that reload has run.

Files are replaced in one step (written to a temporary file first), so a power cut while saving
cannot leave half a file behind.
"""

import json
import os

from resources.lib.ui import control


def _path(name):
    return os.path.join(control.dataPath, name)


def exists(name):
    return os.path.exists(_path(name))


def load(name, default):
    """The stored data, or *default* when there is none or the file is damaged (then of the same type)."""
    try:
        with open(_path(name), encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def save(name, data):
    path = _path(name)
    temp = f'{path}.tmp'
    try:
        os.makedirs(control.dataPath, exist_ok=True)
        with open(temp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'), default=str)
        os.replace(temp, path)
    except OSError as e:
        control.log(f'Not saved: {name}: {e}', 'warning')
