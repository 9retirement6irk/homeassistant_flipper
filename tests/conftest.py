"""Lets the protocol and action tests run without Home Assistant installed."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "custom_components" / "zero_remote"

try:
    import homeassistant  # noqa: F401

    HAS_HA = True
    sys.path.insert(0, str(ROOT))
except ImportError:
    HAS_HA = False
    # A bare package, so `from .const import …` works but __init__.py (which needs HA) is not run.
    for name, path in (("custom_components", ROOT / "custom_components"), ("custom_components.zero_remote", PKG)):
        mod = types.ModuleType(name)
        mod.__path__ = [str(path)]
        sys.modules[name] = mod
    for sub in ("const", "protocol", "actions"):
        spec = importlib.util.spec_from_file_location(f"custom_components.zero_remote.{sub}", PKG / f"{sub}.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
