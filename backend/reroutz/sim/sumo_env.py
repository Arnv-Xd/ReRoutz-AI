"""Locating the SUMO installation (pip `eclipse-sumo`, the Windows installer, or SUMO_HOME)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def sumo_home() -> Path:
    env = os.environ.get("SUMO_HOME")
    if env:
        return Path(env)
    try:
        import sumo  # provided by `pip install eclipse-sumo`
        return Path(sumo.SUMO_HOME)
    except ImportError as exc:
        raise RuntimeError(
            "SUMO not found. Install it with `pip install eclipse-sumo` or set SUMO_HOME."
        ) from exc


def binary(name: str) -> str:
    exe = name + (".exe" if sys.platform.startswith("win") else "")
    candidate = sumo_home() / "bin" / exe
    if candidate.is_file():
        return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"SUMO binary '{name}' not found in {sumo_home() / 'bin'} or on PATH")


def tool(script: str) -> Path:
    path = sumo_home() / "tools" / script
    if not path.is_file():
        raise RuntimeError(f"SUMO tool {script} not found at {path}")
    return path
