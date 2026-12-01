"""``.codoc/config.json``: the tracked settings every clone must agree on
(``doc_language``, ``roles``, ``index_exclude``)."""
from __future__ import annotations

import json
from pathlib import Path

from codoc.workspace.layout import CONFIG, atomic_write


class ConfigUnreadable(ValueError):
    """``config.json`` exists but is not a JSON object; nothing is written into it until a person fixes it."""


def config_path(codoc_dir: str | Path) -> Path:
    return Path(codoc_dir) / CONFIG


def _load(codoc_dir: str | Path) -> dict | None:
    """The config, ``{}`` when absent or empty, None when it does not parse."""
    try:
        text = config_path(codoc_dir).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    if not text.strip():
        return {}
    try:
        cfg = json.loads(text)
    except ValueError:
        return None
    return cfg if isinstance(cfg, dict) else None


def read_config(codoc_dir: str | Path) -> dict:
    """The config, ``{}`` when absent or unreadable. Never raises: the daemon and hooks read it every pass."""
    return _load(codoc_dir) or {}


def write_config(codoc_dir: str | Path, **updates) -> dict:
    """Merge ``updates`` into the config and write it.

    An unparseable file (a merge conflict) raises ``ConfigUnreadable`` and is left as it is: overwriting it
    would drop every setting, and quarantining it (``layout.read_json``) would delete a tracked file.
    """
    cfg = _load(codoc_dir)
    if cfg is None:
        raise ConfigUnreadable(f"{config_path(codoc_dir)} is not a JSON object (a merge conflict?); "
                               "fix it before codoc writes a setting into it")
    cfg.update({k: v for k, v in updates.items() if v is not None})
    atomic_write(config_path(codoc_dir), json.dumps(cfg, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return cfg
