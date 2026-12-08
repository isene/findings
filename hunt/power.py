"""A search never runs on a laptop's battery."""

from __future__ import annotations

from pathlib import Path

SUPPLIES = Path("/sys/class/power_supply")


def on_battery(root: Path = SUPPLIES) -> bool:
    """True when this machine has a battery and no mains power is on.
    A server has no battery, so it is never on battery."""
    if not root.is_dir():
        return False
    battery = mains = False
    for d in root.iterdir():
        kind = read(d / "type")
        if kind == "Battery":
            battery = True
        elif kind in ("Mains", "USB") and read(d / "online") == "1":
            mains = True
    return battery and not mains


def read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""
