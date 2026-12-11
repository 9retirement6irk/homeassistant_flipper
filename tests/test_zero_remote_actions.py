"""What the Flipper's buttons do to each kind of entity, and the states it shows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from custom_components.zero_remote.actions import Call, command_for, display_state


@dataclass
class S:
    entity_id: str
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return self.entity_id.split(".")[0]


def cmd(entity_id, state, action, **attrs):
    return command_for(entity_id, S(entity_id, state, attrs), action)


@pytest.mark.parametrize(
    ("entity_id", "state", "attrs", "shown"),
    [
        ("light.a", "on", {"brightness": 128}, "50%"),
        ("light.a", "on", {}, "on"),
        ("light.a", "off", {"brightness": None}, "off"),
        ("fan.a", "on", {"percentage": 33}, "33%"),
        ("cover.a", "open", {"current_position": 40}, "40%"),
        ("cover.a", "open", {"current_position": 100}, "open"),
        ("climate.a", "heat", {"temperature": 21.5}, "heat 21.5"),
        ("climate.a", "off", {"temperature": 21}, "off"),
        ("sensor.t", "21.456", {"unit_of_measurement": "°C"}, "21.5°C"),
        ("sensor.n", "3.0", {}, "3"),
        ("media_player.tv", "playing", {}, "play"),
        ("media_player.tv", "playing", {"volume_level": 0.355}, "play 36%"),
        ("media_player.tv", "idle", {"volume_level": 0.2}, "idle 20%"),
        ("media_player.tv", "paused", {"volume_level": 0.2, "is_volume_muted": True}, "pause mute"),
        ("media_player.tv", "off", {"volume_level": 0.2}, "off"),
        ("scene.movie", "unknown", {}, "run"),
        ("button.b", "2026-12-10T10:00:00", {}, "run"),
        ("script.s", "on", {}, "running"),
        ("switch.s", "unavailable", {}, "n/a"),
        ("switch.s", "unknown", {}, "?"),
    ],
)
def test_display_state(entity_id, state, attrs, shown):
    assert display_state(S(entity_id, state, attrs)) == shown


def test_display_missing_entity():
    assert display_state(None) == "missing"


def test_light_buttons():
    assert cmd("light.a", "on", "ok") == Call("light", "toggle", {"entity_id": "light.a"})
    assert cmd("light.a", "on", "right").data["brightness_step_pct"] == 10
    assert cmd("light.a", "on", "left").data["brightness_step_pct"] == -10


def test_cover_lock_and_media():
    assert cmd("cover.g", "closed", "right").service == "open_cover"
    assert cmd("cover.g", "open", "left").service == "close_cover"
    assert cmd("lock.door", "locked", "ok").service == "unlock"
    assert cmd("lock.door", "unlocked", "ok").service == "lock"
    assert cmd("lock.door", "locked", "left") is None
    assert cmd("media_player.tv", "playing", "right").service == "volume_up"


def test_climate_steps_within_limits():
    call = cmd("climate.a", "heat", "right", temperature=21.5, target_temp_step=0.5, max_temp=21.7)
    assert call == Call("climate", "set_temperature", {"entity_id": "climate.a", "temperature": 21.7})
    assert cmd("climate.a", "heat", "left", temperature=20).data["temperature"] == 19.5
    assert cmd("climate.a", "heat", "left") is None  # no target temperature


def test_run_only_and_read_only():
    assert cmd("scene.movie", "unknown", "ok") == Call("scene", "turn_on", {"entity_id": "scene.movie"})
    assert cmd("scene.movie", "unknown", "left") is None
    assert cmd("button.b", "unknown", "ok").service == "press"
    assert cmd("automation.x", "on", "ok").service == "trigger"
    assert cmd("sensor.t", "20", "ok") is None
    assert cmd("binary_sensor.door", "on", "ok") is None


def test_select_cycles():
    assert cmd("input_select.mode", "a", "ok").data == {"entity_id": "input_select.mode", "cycle": True}
    assert cmd("select.mode", "a", "left").service == "select_previous"


def test_nothing_for_unavailable_missing_or_odd_actions():
    assert cmd("switch.s", "unavailable", "ok") is None
    assert command_for("switch.s", None, "ok") is None
    assert cmd("switch.s", "on", "jump") is None
