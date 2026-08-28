"""Discovery of locally declared Web Demo scenarios."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml


SCENARIO_FILE = "scenario.yaml"


@dataclass(frozen=True)
class DemoScenario:
    """A server-side T-Box/A-Box binding offered by the Web Demo."""

    id: str
    name: str
    tbox: str
    abox: str


def discover_demo_scenarios(examples_dir: str | Path = "examples") -> list[DemoScenario]:
    """Read valid ``scenario.yaml`` declarations from immediate example folders.

    The A-Box DSN stays in this server-side representation; callers should
    expose only ``id`` and ``name`` to the browser.
    """
    root = Path(examples_dir)
    try:
        directories = sorted(path for path in root.iterdir() if path.is_dir())
    except OSError:
        return []

    scenarios: list[DemoScenario] = []
    for directory in directories:
        raw = _load_scenario(directory / SCENARIO_FILE)
        if raw is None:
            continue
        tbox = _relative_tbox_path(directory, raw.get("tbox"))
        abox = raw.get("abox")
        if tbox is None or not isinstance(abox, str) or not abox.strip():
            continue
        name = raw.get("name")
        display_name = name.strip() if isinstance(name, str) and name.strip() else directory.name
        scenarios.append(
            DemoScenario(id=directory.name, name=display_name, tbox=tbox, abox=abox.strip())
        )
    return scenarios


def _load_scenario(path: Path) -> dict | None:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return raw if isinstance(raw, dict) else None


def _relative_tbox_path(directory: Path, value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        return None
    return str(directory / path)
