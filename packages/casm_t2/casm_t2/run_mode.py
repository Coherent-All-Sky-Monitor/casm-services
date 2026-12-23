"""The `shadow` and `dumps_enabled` keys of t2d.yaml, read by t2d and t2-inject.

An omitted key takes the value that sends nothing (shadow on, dumps off), and
the service logs that assumption at start. Anything but a YAML boolean is a
configuration error: the string "false" is true in Python.
"""

from __future__ import annotations

SAFE_VALUES = {"shadow": True, "dumps_enabled": False}


def flag(cfg: dict, key: str) -> bool:
    """The boolean `key` of t2d.yaml, or its safe value when omitted."""
    value = cfg.get(key, SAFE_VALUES[key])
    if not isinstance(value, bool):
        raise ValueError(f"{key} in t2d.yaml must be true or false, not {value!r}")
    return value


def assumptions(cfg: dict) -> list[str]:
    """One line for each omitted key, naming the value taken."""
    return [f"{key} is not set in t2d.yaml: assuming {key}: {str(value).lower()}"
            for key, value in SAFE_VALUES.items() if key not in cfg]
