"""What each Flipper button does to an entity, and how its state is shown.

The Flipper sends "ok", "left" or "right" for the selected entity; this module
turns that into a Home Assistant action. Kept free of Home Assistant imports so
it can be tested on its own; `state` is anything with domain, state and
attributes, like homeassistant.core.State.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class StateLike(Protocol):
    domain: str
    state: str
    attributes: dict[str, Any]


@dataclass
class Call:
    domain: str
    service: str
    data: dict[str, Any] = field(default_factory=dict)


ACTIONS = ("ok", "left", "right")


def _number(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num == int(num) and abs(num) < 1e9:
        return str(int(num))
    return f"{num:.1f}"


def _percent(value: Any) -> str | None:
    try:
        return f"{round(float(value))}%"
    except (TypeError, ValueError):
        return None


def display_state(state: StateLike | None) -> str:
    """A short state for the Flipper's list (the protocol cuts it to 15 chars)."""
    if state is None:
        return "missing"
    value = state.state
    attrs = state.attributes
    domain = state.domain
    if value == "unavailable":
        return "n/a"
    if domain in ("scene", "button", "input_button"):
        return "run"  # their state is just when they last ran
    if value == "unknown":
        return "?"

    if domain == "light" and value == "on":
        brightness = attrs.get("brightness")
        if brightness is not None:
            return _percent(float(brightness) / 255 * 100) or "on"
    elif domain == "fan" and value == "on":
        return _percent(attrs.get("percentage")) or "on"
    elif domain in ("cover", "valve") and value == "open":
        pos = attrs.get("current_position")
        if pos is not None and pos != 100:
            return _percent(pos) or value
    elif domain == "climate":
        target = attrs.get("temperature")
        if target is not None and value != "off":
            return f"{value} {_number(target)}"
    elif domain == "media_player":
        # "play 35%": what it's doing and how loud
        shown = {"playing": "play", "paused": "pause"}.get(value, value)
        if value in ("off", "standby"):
            return shown
        if attrs.get("is_volume_muted"):
            return f"{shown} mute"
        level = attrs.get("volume_level")
        if isinstance(level, (int, float)):
            return f"{shown} {round(level * 100)}%"
        return shown
    elif domain in ("sensor", "input_number"):
        unit = attrs.get("unit_of_measurement") or ""
        return f"{_number(value)}{unit}"
    elif domain == "script":
        return "running" if value == "on" else "run"
    return value


def _toggle(domain: str, entity_id: str) -> Call:
    return Call(domain, "toggle", {"entity_id": entity_id})


def command_for(entity_id: str, state: StateLike | None, action: str) -> Call | None:
    """The call for a button press, or None if the button does nothing here."""
    # Buttons and scenes stay "unknown" until first used, so only skip unavailable
    if state is None or state.state == "unavailable" or action not in ACTIONS:
        return None
    domain = entity_id.split(".", 1)[0]
    target = {"entity_id": entity_id}
    value = state.state
    attrs = state.attributes

    if domain == "light":
        if action == "ok":
            return _toggle(domain, entity_id)
        step = 10 if action == "right" else -10
        return Call("light", "turn_on", {**target, "brightness_step_pct": step})

    if domain in ("switch", "input_boolean", "siren", "humidifier"):
        return _toggle(domain, entity_id) if action == "ok" else None

    if domain == "fan":
        if action == "ok":
            return _toggle(domain, entity_id)
        service = "increase_speed" if action == "right" else "decrease_speed"
        return Call("fan", service, target)

    if domain == "cover":
        services = {"ok": "toggle", "right": "open_cover", "left": "close_cover"}
        return Call("cover", services[action], target)

    if domain == "valve":
        services = {"ok": "toggle", "right": "open_valve", "left": "close_valve"}
        return Call("valve", services[action], target)

    if domain == "lock":
        if action != "ok":
            return None
        return Call("lock", "unlock" if value == "locked" else "lock", target)

    if domain == "scene":
        return Call("scene", "turn_on", target) if action == "ok" else None

    if domain == "script":
        return _toggle(domain, entity_id) if action == "ok" else None

    if domain in ("button", "input_button"):
        return Call(domain, "press", target) if action == "ok" else None

    if domain == "automation":
        services = {"ok": "trigger", "right": "turn_on", "left": "turn_off"}
        return Call("automation", services[action], target)

    if domain == "media_player":
        services = {"ok": "media_play_pause", "right": "volume_up", "left": "volume_down"}
        return Call("media_player", services[action], target)

    if domain == "climate":
        if action == "ok":
            return _toggle(domain, entity_id)
        current = attrs.get("temperature")
        if current is None:
            return None
        step = attrs.get("target_temp_step") or 0.5
        new = float(current) + (step if action == "right" else -step)
        low, high = attrs.get("min_temp"), attrs.get("max_temp")
        if low is not None:
            new = max(new, float(low))
        if high is not None:
            new = min(new, float(high))
        return Call("climate", "set_temperature", {**target, "temperature": round(new, 1)})

    if domain in ("select", "input_select"):
        if action == "left":
            return Call(domain, "select_previous", {**target, "cycle": True})
        return Call(domain, "select_next", {**target, "cycle": True})

    if domain == "input_number":
        if action == "ok":
            return None
        return Call("input_number", "increment" if action == "right" else "decrement", target)

    # sensor, binary_sensor and anything else: read only
    return None
